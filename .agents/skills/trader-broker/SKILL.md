---
name: trader-broker
description: >-
  Paper Order Ticket & Decision Log (INR / IST). Renders approved paper order
  tickets in INR, records explicit user yes/no confirmations, logs paper fills
  in trader/portfolio.json and trader/state/broker.json, and builds 15:15 IST
  flatten tickets. Strictly paper trading only; never auto-executes real
  trades. Use after trader-risk passes a proposed paper order.
argument-hint: "[show | approve | fill | flatten | log]"
---

# trader-broker (Paper Trading Only / INR / IST)

Manages **paper-trading tickets** and fill logs in **INR (`₹`)** and **IST (`+05:30`)**. Real broker auto-execution is **disabled** (`paper: true`, `allow_live_execution: false`).

```bash
python "${CLAUDE_SKILL_DIR}/ticket.py" show
python "${CLAUDE_SKILL_DIR}/ticket.py" approve --index 1 --reply "yes"
python "${CLAUDE_SKILL_DIR}/ticket.py" log
```

## Safety & Rules

- Paper trading & historical backtesting only. Never automatically executes real trades.
- Education and tooling only, not financial advice.
