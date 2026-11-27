---
name: trader-alerts
description: >-
  Price Alerts (NSE / IST). Watches NIFTY 50, NIFTYBEES.NS, NSE equities, and
  plan levels in IST (09:15 AM to 03:30 PM) with 2026 NSE holidays. Turns the
  trade plan into stop, target, and flat-by-close alerts, fetches delayed
  Yahoo Finance quotes, and writes trader/prices.json. Paper trading mode only.
  Use when the user asks "is NSE open", "check NIFTY price", "set a stop or
  target alert", or right after planning a NIFTY trade.
argument-hint: "[clock | quote ^NSEI | add --from-plan | check]"
---

# trader-alerts (NSE / IST)

Price Alerts watches NSE market hours (`09:15–15:30 IST`), 2026 NSE holidays, and price levels (`^NSEI`, `NIFTYBEES.NS`, `.NS` equities). An alert is information only—never an automatic trade order.

```bash
python "${CLAUDE_SKILL_DIR}/alerts.py" clock
python "${CLAUDE_SKILL_DIR}/alerts.py" quote ^NSEI NIFTYBEES.NS --write
python "${CLAUDE_SKILL_DIR}/alerts.py" add --from-plan
python "${CLAUDE_SKILL_DIR}/alerts.py" check
```

## Safety & Data Notes

- Quotes come from Yahoo Finance (`query2`/`query1`), which are free, delayed, and unofficial. Always display source and timestamp.
- Education and paper-trading tooling only; not financial advice. No real orders are placed.
