---
name: trader-budget
description: >-
  Budget Manager (INR / NIFTY Lots). Sizes positions in INR (₹) using
  budget_inr, max_loss_per_trade_inr (default ₹500), cash buffer, and NIFTY 50
  lot_size (default 65 units). Enforces minimum 1:3 risk-to-reward and writes
  proposed paper orders to trader/orders.json. Use when sizing NIFTY 50 option
  lots or calculating max planned loss and estimated profit in INR.
argument-hint: "[--budget 100000] [--write]"
---

# trader-budget (INR / NIFTY Lots)

Calculates exact NIFTY 50 option position size in **INR (`₹`)** and **65-unit lots** (`lot_size: 65` configurable), capped by `max_loss_per_trade_inr`, cash buffer, and `min_reward_risk: 3.0`.

```bash
python "${CLAUDE_SKILL_DIR}/size.py" --write
```

## Safety & Rules

- Paper proposals only (`paper: true`, `allow_live_execution: false`). Not financial advice. Never executes orders.
- Refuses setups that fail `min_reward_risk: 3.0` or exceed 1-lot max loss.
