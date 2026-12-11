#!/usr/bin/env python3
"""Paper-trading bot for the pump.fun replay harness (agent-fun/replay/v2).

Reads hello / batch / done lines on stdin and answers every batch with one
reply line holding its orders.  Pure paper trading: no network, no wallet,
no real funds.  Deterministic: same input stream, same orders, byte for byte.

Idea, in one breath: most fresh pump.fun coins die within minutes, and the
fees (about 1.25% a side plus a fixed tx fee) punish churn, so this bot is
picky.  It only buys a coin that already shows broad, sustained buying --
many distinct buyers, buy volume well ahead of sell volume, price climbing
off its first prints but not yet vertical, and enough real SOL reserve that
a sensible order fits under the 1%-of-reserve order cap.  Positions are
small (never more than a few percent of the 10 SOL bankroll, never more
than five at once) and every exit rule is written before the entry is:
hard stop, take-profit, trailing stop off the peak, and a time stop so a
dead coin cannot squat in a slot.  A quota governor loosens the entry bar
late in the window if fewer than twenty distinct coins have round-tripped,
because the guardrail ranks a bot that misses that bar below every bot
that meets it -- but it loosens size downward at the same time, so the
quota trades are the cheapest ones the bot makes.
"""

import json
import math
import sys
from collections import deque

LAMPORTS = 1_000_000_000

# --- risk knobs -----------------------------------------------------------
MAX_POSITIONS = 5            # harness cap; also our own
BASE_SIZE = int(0.65 * LAMPORTS)   # normal ticket, lamports (reserve cap binds first)
QUOTA_SIZE = int(0.06 * LAMPORTS)  # late quota-filling ticket
MIN_TICKET = int(0.021 * LAMPORTS)  # safely above the 0.01 SOL round-trip bar
RESERVE_BPS_USE = 88         # stay under the 100 bps-of-real-reserve cap
STOP_LOSS = -0.18            # hard stop vs entry mark
TAKE_PROFIT = 0.55           # bank it
TRAIL_ARM = 0.28             # trailing stop arms once up this much
TRAIL_GIVEBACK = 0.16        # ...and fires on this fall from the peak
TIME_STOP_SLOTS = 2600       # ~17 minutes: no progress, no position
MAX_HOLD_SLOTS = 7000        # ~47 minutes: out regardless
SLIPPAGE_BPS = 900           # generous: a failed tx still costs a fee


class Coin:
    __slots__ = (
        "mint", "created_slot", "creator", "first_price", "price", "peak",
        "real_quote", "trades", "buys", "sells", "buy_vol", "sell_vol",
        "buyers", "sellers", "last_slot", "recent", "creator_sold",
        "big_sell_slot", "complete",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.created_slot = slot
        self.creator = None
        self.first_price = None
        self.price = None
        self.peak = None
        self.real_quote = 0
        self.trades = 0
        self.buys = 0
        self.sells = 0
        self.buy_vol = 0
        self.sell_vol = 0
        self.buyers = set()
        self.sellers = set()
        self.last_slot = slot
        self.recent = deque(maxlen=40)  # (slot, is_buy, sol_amount, price)
        self.creator_sold = False
        self.big_sell_slot = -10**9
        self.complete = False

    def note_price(self, price, real_quote, slot):
        if price and price > 0:
            if self.first_price is None:
                self.first_price = price
            self.price = price
            if self.peak is None or price > self.peak:
                self.peak = price
        if real_quote:
            self.real_quote = real_quote
        self.last_slot = max(self.last_slot, slot)


def price_of(virtual_quote, virtual_token):
    try:
        q = int(virtual_quote)
        t = int(virtual_token)
    except (TypeError, ValueError):
        return None
    if q <= 0 or t <= 0:
        return None
    return q / t


class Bot:
    def __init__(self):
        self.coins = {}
        self.positions = {}       # mint -> dict(entry_slot, entry_price, peak)
        self.pending = {}         # client_id -> (mint, side, slot)
        self.pending_mints = set()
        self.traded = set()       # mints we have ever bought (round-trip count)
        self.exited = set()       # never rebuy: fresh coins, fresh chances
        self.counter = 0
        self.first_slot = None
        self.cash = 10 * LAMPORTS

    # -- bookkeeping -------------------------------------------------------
    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    def on_event(self, ev, batch_slot):
        kind = ev.get("event")
        mint = ev.get("mint")
        if not mint:
            return
        slot = int(ev.get("slot") or batch_slot)
        c = self.coin(mint, slot)
        if kind == "CreateEvent":
            c.created_slot = slot
            c.creator = ev.get("creator") or ev.get("user")
            c.note_price(price_of(ev.get("virtual_quote_reserves"),
                                  ev.get("virtual_token_reserves")), 0, slot)
        elif kind == "CompleteEvent":
            c.complete = True
            c.last_slot = slot
        elif kind == "TradeEvent":
            p = price_of(ev.get("virtual_quote_reserves"),
                         ev.get("virtual_token_reserves"))
            try:
                sol = int(ev.get("sol_amount") or 0)
                real = int(ev.get("real_quote_reserves") or 0)
            except ValueError:
                sol, real = 0, 0
            is_buy = bool(ev.get("is_buy"))
            user = ev.get("user")
            c.trades += 1
            if is_buy:
                c.buys += 1
                c.buy_vol += sol
                if user:
                    c.buyers.add(user)
            else:
                c.sells += 1
                c.sell_vol += sol
                if user:
                    c.sellers.add(user)
                if c.creator and user == c.creator:
                    c.creator_sold = True
                if sol >= int(0.8 * LAMPORTS):
                    c.big_sell_slot = slot
            c.recent.append((slot, is_buy, sol, p))
            c.note_price(p, real, slot)

    def on_fill(self, fill):
        cid = fill.get("client_id")
        pend = self.pending.pop(cid, None)
        if pend:
            self.pending_mints.discard(pend[0])
        mint = fill.get("mint")
        if fill.get("status") == "filled" and fill.get("side") == "buy" and mint:
            self.traded.add(mint)

    def sync_account(self, account, slot):
        if not isinstance(account, dict):
            return
        try:
            self.cash = int(account.get("cash_lamports") or self.cash)
        except ValueError:
            pass
        held = {}
        for pos in account.get("positions") or []:
            mint = pos.get("mint")
            try:
                amount = int(pos.get("token_amount") or 0)
                cost = int(pos.get("cost_lamports") or 0)
            except ValueError:
                continue
            if mint and amount > 0:
                held[mint] = (amount, cost)
        # Drop positions the harness no longer shows; register new ones with
        # the current mark as a stand-in entry price if we somehow missed it.
        for mint in list(self.positions):
            if mint not in held and mint not in self.pending_mints:
                del self.positions[mint]
                self.exited.add(mint)
        for mint, (amount, cost) in held.items():
            if mint not in self.positions:
                c = self.coins.get(mint)
                mark = c.price if c else None
                self.positions[mint] = {
                    "entry_slot": slot,
                    "entry_price": mark,
                    "peak": mark,
                    "amount": amount,
                    "cost": cost,
                }
                self.traded.add(mint)
            else:
                self.positions[mint]["amount"] = amount
                self.positions[mint]["cost"] = cost

    # -- exits -------------------------------------------------------------
    def exit_orders(self, slot):
        orders = []
        for mint in sorted(self.positions):
            if mint in self.pending_mints:
                continue
            pos = self.positions[mint]
            c = self.coins.get(mint)
            if c is None or not c.price or not pos["entry_price"]:
                continue
            if pos["peak"] is None or c.price > pos["peak"]:
                pos["peak"] = c.price
            gain = c.price / pos["entry_price"] - 1.0
            held = slot - pos["entry_slot"]
            reason = None
            if gain <= STOP_LOSS:
                reason = "stop"
            elif gain >= TAKE_PROFIT:
                reason = "target"
            elif (pos["peak"] / pos["entry_price"] - 1.0 >= TRAIL_ARM
                  and c.price <= pos["peak"] * (1.0 - TRAIL_GIVEBACK)):
                reason = "trail"
            elif held >= MAX_HOLD_SLOTS:
                reason = "maxhold"
            elif held >= TIME_STOP_SLOTS and gain < 0.10:
                reason = "timestop"
            elif c.complete:
                reason = "complete"
            if reason and pos["amount"] > 0:
                self.counter += 1
                cid = "s%d-%s" % (self.counter, reason)
                orders.append({
                    "side": "sell",
                    "client_id": cid,
                    "mint": mint,
                    "token_amount": str(pos["amount"]),
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                self.pending[cid] = (mint, "sell", slot)
                self.pending_mints.add(mint)
        return orders

    # -- entries -----------------------------------------------------------
    def urgency(self, slot):
        """0 early, 1 late: how badly the 20-coin guardrail needs feeding."""
        if self.first_slot is None:
            return 0.0
        elapsed = slot - self.first_slot
        # Six hours is roughly 54k slots; start worrying a third of the way
        # in if the distinct-coin count is behind a straight-line pace.
        pace_needed = 20.0 * min(1.0, elapsed / 48000.0)
        shortfall = pace_needed - len(self.traded)
        if elapsed < 6000 or shortfall <= 0:
            return 0.0
        return min(1.0, shortfall / 8.0 + (0.35 if elapsed > 30000 else 0.0))

    def score(self, c, slot, urgency):
        """Return (score, ticket_lamports) or None if the coin is not buyable."""
        if c.complete or c.creator_sold or not c.price or not c.first_price:
            return None
        age = slot - c.created_slot
        min_age = int(25 - 18 * urgency)
        max_age = int(6000 + 9000 * urgency)
        if age < min_age or age > max_age:
            return None
        if slot - c.last_slot > 900:      # gone quiet: momentum is over
            return None
        if slot - c.big_sell_slot < 120:  # someone just dumped; stand aside
            return None
        # Dev-window lessons: the first bar (86 trips, +0.065 SOL) beat a
        # stricter/tighter variant (-0.042) and a looser-exit one (-0.294),
        # so the bar stays and only the ticket grew, reserve cap permitting.
        min_buyers = max(4, int(round(9 - 5 * urgency)))
        if len(c.buyers) < min_buyers or c.trades < min_buyers + 3:
            return None
        ratio = c.buy_vol / max(1, c.sell_vol)
        if ratio < 1.9 - 0.8 * urgency:
            return None
        run = c.price / c.first_price - 1.0
        if run < 0.22 - 0.16 * urgency or run > 3.2:
            return None
        # Recent tape: the last handful of trades should still lean buy and
        # the price should not already be rolling over from its peak.
        recent = list(c.recent)[-14:]
        r_buy = sum(s for _, b, s, _ in recent if b)
        r_sell = sum(s for _, b, s, _ in recent if not b)
        if r_buy < 1.15 * max(1, r_sell):
            return None
        if c.peak and c.price < c.peak * 0.86:
            return None
        cap = c.real_quote * RESERVE_BPS_USE // 10000
        want = BASE_SIZE if urgency < 0.5 else QUOTA_SIZE
        ticket = min(want, cap, self.cash // 4)
        # The reserve cap, not BASE_SIZE, bound every dev ticket, and tiny
        # tickets pay the fixed tx fee at the worst rate.  Demand enough
        # depth for a real ticket unless the quota governor is desperate.
        floor = MIN_TICKET if urgency > 0.5 else int(0.15 * LAMPORTS)
        if ticket < floor:
            return None
        breadth = math.log1p(len(c.buyers))
        flow = math.log1p(ratio)
        climb = math.log1p(max(0.0, run))
        depth = math.log1p(c.real_quote / LAMPORTS)
        fresh = 1.0 / (1.0 + age / 2500.0)
        value = 2.1 * breadth + 1.6 * flow + 1.1 * climb + 0.7 * depth + fresh
        return value, ticket

    def entry_orders(self, slot, room):
        if room <= 0:
            return []
        urgency = self.urgency(slot)
        ranked = []
        for mint, c in self.coins.items():
            if mint in self.positions or mint in self.pending_mints:
                continue
            if mint in self.exited or mint in self.traded:
                continue
            got = self.score(c, slot, urgency)
            if got:
                ranked.append((got[0], mint, got[1]))
        ranked.sort(key=lambda row: (-row[0], row[1]))
        orders = []
        for _value, mint, ticket in ranked[:room]:
            c = self.coins[mint]
            self.counter += 1
            cid = "b%d" % self.counter
            orders.append({
                "side": "buy",
                "client_id": cid,
                "mint": mint,
                "quote_lamports": str(int(ticket)),
                "max_slippage_bps": SLIPPAGE_BPS,
            })
            self.pending[cid] = (mint, "buy", slot)
            self.pending_mints.add(mint)
            self.positions[mint] = {
                "entry_slot": slot,
                "entry_price": c.price,
                "peak": c.price,
                "amount": 0,
                "cost": int(ticket),
            }
        return orders

    # -- main loop ---------------------------------------------------------
    def prune(self, slot):
        # Forget dead coins we do not hold so memory stays flat over 6 hours.
        if len(self.coins) < 4000:
            return
        for mint in list(self.coins):
            c = self.coins[mint]
            if mint not in self.positions and slot - c.last_slot > 20000:
                del self.coins[mint]

    def handle_batch(self, msg):
        slot = int(msg.get("slot") or 0)
        if self.first_slot is None:
            self.first_slot = slot
        for ev in msg.get("events") or []:
            self.on_event(ev, slot)
        for mark in msg.get("marks") or []:
            mint = mark.get("mint")
            if mint:
                c = self.coin(mint, slot)
                try:
                    real = int(mark.get("real_quote_reserves") or 0)
                except ValueError:
                    real = 0
                c.note_price(price_of(mark.get("virtual_quote_reserves"),
                                      mark.get("virtual_token_reserves")),
                             real, slot)
        for fill in msg.get("fills") or []:
            self.on_fill(fill)
        self.sync_account(msg.get("account"), slot)
        # Expire pending orders the harness never reported (failed quietly).
        for cid, (mint, _side, sent) in list(self.pending.items()):
            if slot - sent > 400:
                del self.pending[cid]
                self.pending_mints.discard(mint)
                pos = self.positions.get(mint)
                if pos and pos["amount"] == 0:
                    del self.positions[mint]
        orders = self.exit_orders(slot)
        open_count = len([m for m in self.positions])
        room = min(MAX_POSITIONS - open_count, 16 - len(orders))
        if room > 0:
            orders.extend(self.entry_orders(slot, room))
        self.prune(slot)
        return {"type": "reply", "seq": msg.get("seq"), "orders": orders[:16]}


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            try:
                bot.cash = int((msg.get("capital") or {}).get("lamports")
                               or bot.cash)
            except ValueError:
                pass
        elif kind == "batch":
            reply = bot.handle_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
