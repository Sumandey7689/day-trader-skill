---
name: trader-exit
description: >-
  Exit Planner (NSE / IST / INR). Sets stop loss and target before entry
  using a minimum 1:3 risk-to-reward ratio (3R default) and 15:15 IST intraday
  flat-by cutoff. Supports INR prices, 5m/15m ATR stops, and opening-range or
  structural stops. Writes trader/plan.json. Use when setting stop loss and
  1:3 target before sizing a trade.
argument-hint: "[--stop atr:1.5|price:X|pct:X] [--target 3R]"
---

# trader-exit (NSE / IST / INR)

Plans stop loss and target **before** entering a trade, enforcing **minimum 1:3 Risk-to-Reward (`3R`)** and **`15:15 IST` flat-by** exit in INR (`₹`).

```bash
python "${CLAUDE_SKILL_DIR}/exit.py" plan --symbol "NIFTY 01DEC26 25900 CE" --entry 120 --stop price:112.5 --target 3R --write
```

## Safety & Rules

- Never widens a stop after entry. Never sets target below `3R` when `min_reward_risk` is `3.0`.
- Educational and paper-trading tooling only; not financial advice.
