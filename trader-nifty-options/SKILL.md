---
name: trader-nifty-options
description: >-
  NIFTY 50 Intraday Options Analyzer & Paper Trader (NSE / IST). Performs
  multi-timeframe (5m, 15m, 1h) Smart Money Concepts (BOS, CHOCH, Order Blocks,
  Fair Value Gaps, Liquidity Sweeps), technical indicator analysis (EMA 5,
  EMA 26, VWAP, RSI 14, Volume, Support & Resistance), and Option Chain analysis
  (OI, PCR, IV, Delta, Gamma, Theta, Vega when reliable feed is provided).
  Generates BUY CALL, BUY PUT, or HOLD signals with suggested strike price,
  Tuesday weekly expiry, entry range, stop loss, target (minimum 1:3 R:R), INR
  position sizing (65-unit NIFTY lots), max 2 trades/day, and configurable
  ₹1,000 daily profit target. Paper trading and historical backtesting only;
  never fabricates market prices, premiums, or Greeks, and never auto-executes
  real trades. Use when the user asks to analyze NIFTY 50, check CALL/PUT
  options, run SMC analysis, backtest NIFTY, or check paper trades.
argument-hint: "[analyze | backtest | paper status | clock] [--option-chain FILE]"
---

# trader-nifty-options

NIFTY 50 intraday options analysis and paper-trading skill adapted for the **Indian NSE market** in **IST (`Asia/Kolkata`, UTC+05:30)** during **09:15 AM – 03:30 PM IST**.

## Commands

```bash
python "${CLAUDE_SKILL_DIR}/nifty_options.py" clock
python "${CLAUDE_SKILL_DIR}/nifty_options.py" analyze --write
python "${CLAUDE_SKILL_DIR}/nifty_options.py" analyze --allow-closed
python "${CLAUDE_SKILL_DIR}/nifty_options.py" analyze --option-chain path/to/option_chain.json --write
python "${CLAUDE_SKILL_DIR}/nifty_options.py" backtest --days 60
python "${CLAUDE_SKILL_DIR}/nifty_options.py" paper status
python "${CLAUDE_SKILL_DIR}/nifty_options.py" paper enter --contract "NIFTY 01DEC26 25900 CE" --direction CALL --entry 120 --stop 112.5 --target 142.5 --lots 1
python "${CLAUDE_SKILL_DIR}/nifty_options.py" paper exit --price 142.5 --reason TARGET
```

## Strategy & Guardrails

1. **Multi-Timeframe Confirmation**: Aligns `1h` & `15m` HTF structure/EMAs with `5m` execution bars.
2. **Smart Money Concepts (SMC)**: Detects Swing Highs/Lows, BOS, CHOCH, unmitigated Order Blocks, Fair Value Gaps (FVG), and Liquidity Sweeps.
3. **Indicators**: EMA 5, EMA 26, intraday VWAP (via `NIFTYBEES.NS` volume proxy when `^NSEI` reports zero volume), Wilder RSI (14), Volume surge, and Support/Resistance (PDH/PDL/PDC, Floor Pivots, Swing clusters).
4. **Option Chain & Greeks**: Analyzes OI, PCR, Max Pain, IV, Delta, Gamma, Theta, and Vega **only** when reliable option-chain data is supplied (`--option-chain FILE` or `DHAN_CLIENT_ID`/`DHAN_ACCESS_TOKEN`). Never fabricates premiums or Greeks.
5. **Signals**: Emits `BUY CALL`, `BUY PUT`, or `HOLD`. Automatically holds during unclear/choppy/conflicting conditions or outside `09:30–15:00 IST`.
6. **Risk & Money Management (INR)**:
   - Minimum **1:3 Risk-to-Reward (`min_reward_risk: 3.0`)**.
   - Maximum **2 trades per day (`max_trades_per_day: 2`)**.
   - Configurable **daily profit target (`daily_profit_target_inr: 1000`)**.
   - **65 units/lot** (`lot_size: 65`, configurable), **Tuesday weekly expiry** (holiday-adjusted).
   - **Paper trading & historical backtesting only** (`paper: true`, `allow_live_execution: false`).

## Safety & Data Provenance

- Always display the exact **Data Source**, **IST Timestamp**, and **Live vs Delayed** status.
- Never fabricate market prices, option premiums, OI, IV, or Greeks.
- Educational and paper-trading tooling only, not financial advice. Never executes real orders automatically.
