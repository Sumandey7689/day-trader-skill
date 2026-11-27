---
name: trader-timemachine
description: >-
  Time Machine (NSE / IST). Replays 10,000 simulated intraday sessions (75
  five-minute bars, 09:15 to 15:30 IST) and runs historical backtests on the
  stock/index's last 60 days of 5-minute bars before risking a rupee. Use when
  replaying a NIFTY 50 / NSE setup or checking Monte Carlo target-first vs
  stop-first odds.
argument-hint: "[run | chart] [--until 15:15]"
---

# trader-timemachine (NSE / IST)

Replays `75`-bar NSE intraday sessions (`09:15–15:30 IST`) 10,000 times from the last 60 days of `5m` Yahoo Finance bars and checks historical hit rates before paper entry.

```bash
python "${CLAUDE_SKILL_DIR}/timemachine.py" run --until 15:15 --write
python "${CLAUDE_SKILL_DIR}/timemachine.py" chart --from
```

## Safety & Rules

- Simulations and historical replays are reality checks, never predictions or guarantees. Not financial advice.
- For full NIFTY 50 options SMC + EMA 5/26 + RSI 60-day backtesting, run `nifty_options.py backtest`.
