---
name: trader-scanner
description: >-
  Chart Scanner (NSE / IST). Builds the NIFTY 50 and constituent universe
  (^NSEI, NIFTYBEES.NS, and 49 NIFTY 50 .NS equities), runs daily setup scans
  (20-day breakout, bull flag, MA20 reclaim, oversold RSI, oversold bounce) and
  intraday 09:15-09:30 IST opening-range breakout scans on 5-minute bars, and
  writes trader/watchlist.json. Use when scanning NSE stocks or building a
  NIFTY watchlist.
argument-hint: "[universe | daily | orb] [--at HH:MM]"
---

# trader-scanner (NSE / IST)

Scans NIFTY 50 index, `NIFTYBEES.NS`, and NIFTY 50 constituent `.NS` stocks in **IST (`Asia/Kolkata`)** during **09:15 AM – 03:30 PM IST**.

```bash
python "${CLAUDE_SKILL_DIR}/scan.py" universe
python "${CLAUDE_SKILL_DIR}/scan.py" daily --min-volume 0
python "${CLAUDE_SKILL_DIR}/scan.py" orb --at 10:15
```

## Safety & Rules

- Reports exact count of symbols fetched, scanned, and matched, along with Yahoo Finance delayed timestamp.
- A scan match is a technical filter, not a buy/sell recommendation. Not financial advice. Never executes orders.
