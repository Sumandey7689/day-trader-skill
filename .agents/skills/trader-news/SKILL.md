---
name: trader-news
description: >-
  News Monitor (NSE / IST). Tracks Yahoo Finance India headlines and daily
  price moves for ^NSEI, NIFTYBEES.NS, and NSE watchlist tickers in IST. Flags
  RBI/SEBI/NSE/FII/DII/earnings catalysts and price moves >= 1.5%. Use when the
  user asks for NIFTY 50 news, Indian market catalysts, or pre-market briefing.
argument-hint: "[--tickers ^NSEI RELIANCE.NS]"
---

# trader-news (NSE / IST)

Monitors headlines and daily % moves for Indian NSE tickers (`^NSEI`, `NIFTYBEES.NS`, `.NS` constituents) in **IST**. Skips US SEC EDGAR automatically for Indian tickers.

```bash
python "${CLAUDE_SKILL_DIR}/news.py" --tickers ^NSEI RELIANCE.NS HDFCBANK.NS --hours 48
```

## Safety & Rules

- Headlines are leads, not facts; verify source and link before acting.
- Education and tooling only, not financial advice. Never executes orders.
