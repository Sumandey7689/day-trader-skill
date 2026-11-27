---
name: trader-entry
description: >-
  Entry Timer (NSE / IST). Watches 5-minute or 15-minute NSE bars in IST
  (09:15 AM to 03:30 PM) for opening-range breakouts or level triggers on
  ^NSEI and NSE equities, ensuring only completed closed bars trigger. Writes
  trader/entry.json. Use when timing a bar-by-bar intraday entry.
argument-hint: "[SYMBOL] [--interval 5m|15m] [--setup orb|level]"
---

# trader-entry (NSE / IST)

Confirms intraday entries strictly on **completed** `5m` or `15m` bars in **IST** (`09:30–15:00` default entry window). For full NIFTY 50 CALL/PUT SMC + Indicator + Option Chain analysis, pair with `/trader-nifty-options`.

```bash
python "${CLAUDE_SKILL_DIR}/entry.py" check ^NSEI --interval 5m --write
python "${CLAUDE_SKILL_DIR}/entry.py" check ^NSEI --interval 15m --setup level --level 25950
```

## Safety & Rules

- Never counts an unclosed live candle. Yahoo data is delayed/unofficial.
- Education and paper-trading tooling only, not financial advice; never places real orders.
