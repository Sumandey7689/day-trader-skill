# NIFTY 50 Intraday Options & NSE Trading Skills (Antigravity)

> Adapted for the **Indian National Stock Exchange (NSE)** in **IST (`Asia/Kolkata`, UTC+05:30)** from [jakeschincariol/day-trader-skill](https://github.com/jakeschincariol/day-trader-skill).  
> **Educational and paper-trading tooling only — not financial advice.** Never fabricates option premiums, OI, IV, or Greeks, and never auto-executes real brokerage orders.

---

## 1. Key NSE & NIFTY 50 Capabilities

- **Core NIFTY 50 Options Engine (`trader-nifty-options`)**:
  - **IST Clock & NSE Calendar**: Enforces **09:15 AM – 03:30 PM IST** market hours, intraday entry guard (`09:30 – 15:00 IST`), flat-by `15:15 IST`, NSE 2026–2027 trading holidays, and **Tuesday** weekly/monthly NIFTY expiries (with prior-trading-day holiday shifts).
  - **Multi-Timeframe Analysis (`5m`, `15m`, `1h`)**: Aligns `1h` and `15m` higher-timeframe (HTF) structure with `5m` execution triggers.
  - **Smart Money Concepts (SMC)**: Detects fractal Swing Highs/Lows, **BOS** (Break of Structure), **CHOCH** (Change of Character), **Order Blocks** (`BULLISH_OB` / `BEARISH_OB`), **Fair Value Gaps** (`FVG`), and **Liquidity Sweeps**.
  - **Technical Indicators**: `EMA 5`, `EMA 26`, `EMA 20/50`, Wilder `RSI (14)`, `ATR (14)`, intraday `VWAP` (automatically using `NIFTYBEES.NS` as a real-volume proxy when `^NSEI` reports zero index volume), Volume surge ratio, and Support/Resistance (`PDH`, `PDL`, `PDC`, Floor Pivots, Swing clusters).
  - **Option Chain & Greeks**: Analyzes **OI**, **PCR (OI & Volume)**, **Max Pain**, **IV**, and **Black-Scholes-Merton Greeks (`Delta`, `Gamma`, `Theta`, `Vega`)** when supplied with a reliable feed (`--option-chain <file.json|csv>` or `DHAN_CLIENT_ID` + `DHAN_ACCESS_TOKEN`). If unavailable, reports `OPTION CHAIN: UNAVAILABLE` cleanly without inventing numbers.
  - **Actionable Signals (`BUY CALL`, `BUY PUT`, `HOLD`)**: Automatically emits `HOLD` on HTF/LTF conflicts, unclear structure, blocked `1:3` R:R paths, daily target/trade limits reached, or closed-market conditions.
  - **Complete Trade Plan**: Contract symbol, strike (`50`-pt steps), Tuesday expiry, entry range, stop loss, target (**minimum `1:3` risk-to-reward**), estimated profit, max planned loss, and position size in **INR (`₹`)** sized to **65-unit NIFTY lots**.
  - **Risk Guardrails**: Configurable daily profit target (default **`₹1,000`**), max **`2` trades/day**, **`paper: true`**, and **`allow_live_execution: false`**.

---

## 2. Installed Skills Inventory

All **12** skills are present in the repository root and synchronized to both Antigravity discovery paths:
- **Workspace skills**: `e:\nifty\.agents\skills\`
- **Global skills**: `C:\Users\User\.gemini\config\skills\`

| Skill Folder | Role in NSE / NIFTY 50 Workflow | Market / Status |
| :--- | :--- | :--- |
| `trader-nifty-options` | **NEW** — NIFTY 50 multi-TF SMC, EMA/VWAP/RSI/S&R, Option Chain/Greeks, `1:3` R:R paper trader & 60-day backtest | NSE / IST / INR |
| `trader-alerts` | NSE market clock (`09:15–15:30 IST`), `^NSEI` / `.NS` Yahoo quotes, technical price alerts | NSE / IST / INR |
| `trader-scanner` | Builds NIFTY 50 & constituent `.NS` universe (`^NSEI`, `NIFTYBEES.NS`, 49 stocks), daily setups & `09:15–09:30` IST ORB scan | NSE / IST / INR |
| `trader-news` | NSE & NIFTY 50 news/catalyst lookup with IST timestamps & session moves | NSE / IST / INR |
| `trader-entry` | Bar-by-bar 5-minute IST entry timing & `trader/watchlist.json` status monitor | NSE / IST / INR |
| `trader-exit` | Pre-trade `3.0R` stop/target planner with `15:15 IST` flat-by rule | NSE / IST / INR |
| `trader-timemachine` | 10,000-path intraday 5m replay simulator (normalizes Yahoo NSE 5m sessions) | NSE / IST / INR |
| `trader-budget` | INR position sizing against `max_loss_per_trade_inr`, `max_position_pct`, & cash buffer | NSE / IST / INR |
| `trader-risk` | Pre-order gatekeeper enforcing `min_reward_risk: 3.0`, max `2` trades/day, `09:30–15:00` IST window | NSE / IST / INR |
| `trader-broker` | Paper-only ticket formatter (`allow_live_execution: false` lock) | Paper / Safe |
| `trader-analyst` | US SEC EDGAR earnings XBRL reader (for US-listed Indian ADRs e.g. `INFY`, `WIT`, `HDB`, `IBN`) | US SEC EDGAR note |
| `trader-pelosi` | US House Clerk STOCK Act disclosure watcher (US macro context only) | US-only note |

---

## 3. Configuration (`trader/config.json`)

Default settings live in [`trader/config.json`](trader/config.json) (and [`trader-budget/config.example.json`](trader-budget/config.example.json)):

```json
{
  "market": "NSE",
  "timezone": "Asia/Kolkata",
  "currency": "INR",
  "symbol": "^NSEI",
  "volume_proxy_symbol": "NIFTYBEES.NS",
  "vix_symbol": "^INDIAVIX",
  "lot_size": 65,
  "strike_step": 50,
  "budget_inr": 100000,
  "max_loss_per_trade_inr": 500,
  "max_daily_loss_inr": 1000,
  "daily_profit_target_inr": 1000,
  "max_trades_per_day": 2,
  "min_reward_risk": 3.0,
  "no_entries_before": "09:30",
  "no_entries_after": "15:00",
  "flat_by": "15:15",
  "paper": true,
  "allow_live_execution": false
}
```

- **Adjusting daily profit target or lots**: Edit `daily_profit_target_inr` (e.g. `1000` -> `2000`) or `lot_size` (`65`) in `trader/config.json`, or pass `--daily-target 2000` to `nifty_options.py analyze`.
- **Optional broker Option Chain feed**: Set environment variables `DHAN_CLIENT_ID` and `DHAN_ACCESS_TOKEN`, or pass `--option-chain <path.json|csv>` (supports NSE `records.data` JSON, normalized JSON as in `tests/fixtures/nifty_option_chain_sample.json`, or CSV).

---

## 4. Data Sources & No-Fabrication Guarantee

Every report explicitly displays:
1. **Data Source** (e.g., `Yahoo Finance (^NSEI spot, NIFTYBEES.NS volume proxy, ^INDIAVIX)` or supplied option-chain file).
2. **Data Feed Status** (`DELAYED / UNOFFICIAL` vs `OFFLINE TEST FIXTURE` vs authenticated broker feed).
3. **Quote Timestamp in IST**.

Because `https://www.nseindia.com` blocks automated headless requests (`403`/`404`) and Yahoo Finance returns `0` volume on `^NSEI` and no index option chain, the skill:
- Uses `NIFTYBEES.NS` intraday volume as a documented **ETF VWAP/Volume proxy** for NIFTY 50 participation.
- Never invents missing option premiums, OI, IV, or Greeks. Without a supplied/authenticated chain, it prints `OPTION CHAIN: UNAVAILABLE` and keeps spot-based levels transparent.

---

## 5. Setup, Dependencies & Running Tests

### Python Dependencies
Tested on **Python 3.12.6** (Windows 11, UTF-8 console fix enabled in all CLI scripts):
```bash
pip install yfinance pandas numpy scipy requests
```

### CLI Quick Reference
```bash
# 1. Check IST market clock & next Tuesday expiry
python trader-nifty-options/nifty_options.py clock

# 2. Run NIFTY 50 analysis (use --allow-closed outside 09:30-15:00 IST)
python trader-nifty-options/nifty_options.py analyze --allow-closed

# 3. Run NIFTY 50 analysis with a supplied option chain JSON/CSV
python trader-nifty-options/nifty_options.py analyze --option-chain tests/fixtures/nifty_option_chain_sample.json --allow-closed

# 4. Run 60-session historical NIFTY 50 backtest
python trader-nifty-options/nifty_options.py backtest --days 60

# 5. Paper trade ledger workflow
python trader-nifty-options/nifty_options.py paper enter --contract "NIFTY 01DEC26 25900 CE" --direction CALL --entry 120 --stop 112.5 --target 142.5 --lots 1
python trader-nifty-options/nifty_options.py paper status
python trader-nifty-options/nifty_options.py paper exit --price 142.5 --reason TARGET

# 6. Supporting NSE constituent pipeline
python trader-alerts/alerts.py clock
python trader-scanner/scan.py universe
python trader-scanner/scan.py daily --symbols ^NSEI,NIFTYBEES.NS,RELIANCE.NS,HDFCBANK.NS,ICICIBANK.NS --min-volume 0
python trader-entry/entry.py watchlist
python trader-exit/exit.py plan --symbol RELIANCE.NS --side long --entry 1250 --stop price:1240 --target price:1280 --time "10:15 AM" --write trader/plan.json
python trader-timemachine/timemachine.py run --plan trader/plan.json --market NSE --replays 2000 --seed 42
python trader-budget/size.py --plan trader/plan.json --config trader/config.json --write trader/orders.json
python trader-risk/check.py --orders trader/orders.json --config trader/config.json --no-write
```

### Automated Test Suite
Run the active test suite covering `trader-nifty-options`, NSE integration pipeline, repo/skill validation, `trader-analyst`, and `trader-pelosi`:
```bash
python -m unittest discover -s tests -v
```
*(Legacy upstream US-only tests expecting NYSE ET hours and USD fixtures are preserved in `tests/legacy_us/` for reference.)*

---

## 6. Daily Natural-Language Prompt Guide

Once installed in `.agents/skills` and `~/.gemini/config/skills`, you can run your entire NIFTY 50 workflow using plain English prompts in Antigravity:

- **Pre-Market Check (09:00–09:14 IST)**:  
  *"Check the NSE market clock, India VIX, NIFTY 50 overnight catalysts, and list today's Tuesday weekly expiry and ATM strike zone."*
- **Opening Range Scan (09:32–09:45 IST)**:  
  *"Run the NSE ORB scanner across NIFTY 50 constituents (`09:15–09:30 IST` range) and check which index heavyweights triggered."*
- **Intraday NIFTY 50 SMC & Option Setup Check (09:30–15:00 IST)**:  
  *"Analyze NIFTY 50 (`5m`, `15m`, `1h`) with Smart Money Concepts (BOS, CHOCH, OB, FVG, Liquidity Sweeps), EMA 5/26, VWAP, RSI, and option chain from `my_option_chain.json`. Should I BUY CALL, BUY PUT, or HOLD? Show the 1:3 R:R plan in INR."*
- **Risk-Sized Equity / ETF Check**:  
  *"Plan a 3.0R intraday exit for `RELIANCE.NS`, run Time Machine Monte Carlo replay (`NSE`), size it to ₹500 max risk, and verify `trader-risk` passes."*
- **Paper Trade Logging**:  
  *"Log a paper BUY CALL on `NIFTY 01DEC26 25900 CE` at ₹120 with stop ₹112.5 and target ₹142.5 (1 lot = 65), then show my paper P&L vs the ₹1,000 daily profit target."*
- **Post-Market Review (After 15:30 IST)**:  
  *"Run a 60-day historical backtest on NIFTY 50 5m/15m/1h SMC + EMA strategy and summarize paper trading performance today."*

---

## 7. Complete Sample Trading Analysis (Observed Output)

Below is a real run captured on **2026-11-26 at 17:14 IST** using live delayed Yahoo Finance data (`^NSEI`, `NIFTYBEES.NS`, `^INDIAVIX`) paired with the sample option-chain fixture (`tests/fixtures/nifty_option_chain_sample.json`):

```text
========================================================================
NIFTY 50 INTRADAY OPTIONS ANALYSIS (NSE / IST / PAPER-ONLY)
========================================================================
Data Source       : Yahoo Finance (^NSEI spot, NIFTYBEES.NS volume proxy, ^INDIAVIX)
Data Feed Status  : DELAYED / UNOFFICIAL (Yahoo Finance public endpoint; verify on NSE/broker terminal)
Quote Timestamp   : 2026-11-26T15:31:27+05:30 IST
Market Clock      : 2026-11-26 17:14 IST (Thursday) - after NSE close (15:30 IST)
NIFTY 50 Spot     : 25884.5 | India VIX: 16.84
Expiries (Tue)    : Weekly 2026-12-01 | Monthly 2026-12-29 | Lot Size: 65
Daily Paper Guard : Trades 0/2 | Realized P&L ₹0.00 / Target ₹1,000.00
------------------------------------------------------------------------
[ 5m @ 2026-11-26 15:25] Close=25884.5 | EMA5=25892.67 EMA26=25875.2 (BULLISH_WEAK, cross=NONE) | RSI14=52.32 | VWAP=295.02 (ABOVE, proxy_etf) | Vol=LOW_VOLUME (0.76x avg)
[15m @ 2026-11-26 15:15] Close=25884.5 | EMA5=25881.25 EMA26=25854.36 (BULLISH, cross=NONE) | RSI14=53.96 | VWAP=295.02 (ABOVE, proxy_etf) | Vol=LOW_VOLUME (0.49x avg)
[ 1h @ 2026-11-26 15:15] Close=25884.5 | EMA5=25866.41 EMA26=25717.33 (BULLISH, cross=NONE) | RSI14=59.02 | VWAP=UNAVAILABLE (zero volume) | Vol=ZERO_VOLUME
[S&R Levels] PDH=25951.65 PDL=25619.0 PDC=25819.25 Pivot=25796.63 | Supports=[25870.6, 25819.25, 25785.32] | Resistances=[25947.19, 25980.37, 26129.28]
------------------------------------------------------------------------
SMART MONEY CONCEPTS (SMC):
   1h: Trend=BULLISH | Last=BOS_BULLISH @ 25951.65 (2026-11-26 10:15) | OB=BULLISH_OB[25196.0-25270.15], BULLISH_OB[25733.65-25876.0] | FVG=BULLISH_FVG[25466.1-25620.2], BULLISH_FVG[25366.4-25762.2] | Sweep=BEARISH_LIQUIDITY_SWEEP@25951.65(2026-11-26 11:15)
  15m: Trend=BEARISH | Last=CHOCH_BEARISH @ 25865.2 (2026-11-26 13:00) | OB=BULLISH_OB[25717.0-25771.5], BEARISH_OB[25911.0-25949.05] | FVG=BULLISH_FVG[25366.4-25732.35], BULLISH_FVG[25859.25-25887.1] | Sweep=BULLISH_LIQUIDITY_SWEEP@25865.2(2026-11-26 14:30)
   5m: Trend=BEARISH | Last=CHOCH_BEARISH @ 25885.2 (2026-11-26 15:25) | OB=BULLISH_OB[25786.35-25832.3], BEARISH_OB[25885.9-25903.25] | FVG=BULLISH_FVG[25856.15-25870.4], BULLISH_FVG[25879.65-25901.5] | Sweep=None
------------------------------------------------------------------------
OPTION CHAIN (Offline Test Fixture (NSE Option Chain Schema) | OFFLINE TEST FIXTURE | 2026-11-26 15:25:00+05:30):
  Expiry=2026-12-01 | PCR(OI)=0.962 (NEUTRAL) | PCR(Vol)=0.796 | MaxPain=25900 | ATM IV=15.75%
  Max CE OI (Resistance): 26000 (6950000) | Max PE OI (Support): 25800 (5820000)
------------------------------------------------------------------------
SIGNAL: HOLD
  Bullish Confluence : 1h EMA5 > EMA26 bullish HTF bias; 1h SMC structure BULLISH; 15m EMA5/26 BULLISH; Price above intraday VWAP (proxy_etf); 5m RSI(14)=52.3 bullish momentum; Price reacting in 5m bullish OB/FVG
  Bearish Confluence : 15m SMC CHOCH_BEARISH; 5m SMC structure BEARISH; Price reacting in 5m bearish OB/FVG
  Unclear / Caution  : HTF (15m/1h) and LTF (5m) trend/SMC structure conflict
  Suggested Strikes (reference only): ATM=25900 | CE={'itm': 25850, 'atm': 25900, 'otm': 25950} | PE={'itm': 25950, 'atm': 25900, 'otm': 25850}
========================================================================
Disclaimer: Educational/paper analysis only. No real orders are executed automatically.
```

### Observed 60-Session Backtest (`python trader-nifty-options/nifty_options.py backtest --days 60`)
```text
NIFTY 50 Historical Backtest (60 sessions) | Source: Yahoo Finance (^NSEI spot, NIFTYBEES.NS volume proxy, ^INDIAVIX)
Trades: 66 | Wins: 21 | Losses: 45 | Win Rate: 31.8% | Targets: 19 | Stops: 43
Spot Points: 578.51 | Est. Option P&L (1 lot=65, delta=0.5): ₹18,801.54
```
*(Because `min_reward_risk` is `3.0`, a 31.8% win rate produced positive expectancy of `+578.51` NIFTY spot points over 60 sessions; option INR P&L is marked as an estimate at 0.50 delta x 65 lot size since Yahoo Finance does not carry historical NSE intraday option ticks.)*
