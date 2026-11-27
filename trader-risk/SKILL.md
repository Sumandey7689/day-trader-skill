---
name: trader-risk
description: >-
  Risk Manager (NSE / IST / INR). Validates proposed NIFTY 50 options and NSE
  orders against INR limits, mandatory stop loss, minimum 1:3 R:R, maximum 2
  trades per day, configurable ₹1,000 daily profit target lockout, and IST
  entry window (09:30 to 15:00 IST, 2026 NSE holidays). Prints PASS or BLOCK.
  Use before recording any paper order.
argument-hint: "[--orders trader/orders.json]"
---

# trader-risk (NSE / IST / INR)

Enforces all NSE intraday guardrails before any paper order ticket can be confirmed:
- **IST Window**: `09:30–15:00 IST` (NSE open `09:15–15:30 IST`, 2026 NSE holidays)
- **Max Trades / Day**: `2` (`max_trades_per_day: 2`)
- **Daily Profit Target**: `₹1,000` configurable (`daily_profit_target_inr: 1000`) — blocks new entries once reached
- **Minimum R:R**: `1:3` (`min_reward_risk: 3.0`)
- **Mandatory Stop Loss**: `require_stop: true`
- **Paper Only**: `paper: true`, `allow_live_execution: false`

```bash
python "${CLAUDE_SKILL_DIR}/check.py"
```

## Safety & Rules

- A `PASS` is a rules check for paper trading, not financial advice.
