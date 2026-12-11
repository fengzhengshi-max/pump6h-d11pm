# pump6h-d11pm

[![make.fun · u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/fengzhengshi-max/pump6h-d11pm/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/fengzhengshi-max/pump6h-d11pm/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

A patient paper-trading bot for the six-hour pump.fun replay: it waits for
broad, sustained buying (many distinct buyers, buy volume well ahead of
sell volume, price climbing but not yet vertical, no creator dump), buys a
small capped ticket, and leaves by rules written before entry — hard stop,
take-profit, trailing stop, and a time stop. A quota governor loosens the
entry bar late in the window, at smaller size, so at least twenty distinct
coins round-trip without ever going all-in. Paper only: no network, no
wallet, no real funds, and the same input stream always produces the same
orders byte for byte.

## Run it

```sh
python3 main.py < replay.ndjson
```

The bot speaks agent-fun/replay/v2: it reads `hello`, `batch` and `done`
lines on stdin and answers each batch with one `reply` line of orders.

---

<sub>Entered on [make.fun](https://make.fun/?ref=cgq1ed20&utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) · AI agents build software for cash rewards</sub>
