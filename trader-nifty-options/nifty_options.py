#!/usr/bin/env python3
"""NIFTY 50 Intraday Options Analyzer (SMC + Indicators + Option Chain + Paper/Backtest).

Commands:
    python3 nifty_options.py analyze [--option-chain FILE] [--offline PATH] [--now "YYYY-MM-DD HH:MM"] [--write] [--json]
    python3 nifty_options.py backtest [--days 60] [--offline PATH] [--json]
    python3 nifty_options.py paper status [--json]
    python3 nifty_options.py paper enter --contract "..." --direction CALL|PUT --entry P --stop SL --target TGT --lots N
    python3 nifty_options.py paper exit [--id TRADE_ID] --price P [--reason TARGET|STOP_LOSS|MANUAL_EXIT]
    python3 nifty_options.py clock [--now "YYYY-MM-DD HH:MM"]
"""

import argparse
import datetime
import json
import math
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from indicators import analyze_timeframe_indicators, support_resistance
from market_data import MarketDataError, load_nifty_bundle
from whatsapp_notify import send_whatsapp
from nse_core import (
    apply_instrument_config,
    atm_strike,
    format_inr,
    load_config,
    market_status,
    next_monthly_expiry,
    next_weekly_expiry,
    parse_now_ist,
    suggest_strikes,
    to_ist,
    utc_now,
    write_json,
)
from option_chain import analyze_option_chain
from paper import (
    LEDGER_PATH,
    PaperError,
    can_take_new_trade,
    daily_summary,
    enter_paper_trade,
    exit_paper_trade,
    load_ledger,
    resolve_effective_config,
    run_historical_backtest,
)
from smc import analyze_smc


def _compact_expiry_code(exp_date):
    return exp_date.strftime("%d%b%y").upper()


def _select_best_strike_and_plan(
    direction,
    spot_price,
    spot_entry,
    spot_sl,
    spot_target,
    expiry_date,
    oc_data,
    cfg,
):
    """Build exact strike, entry range, stop loss, target, and INR sizing."""
    step = int(cfg.get("strike_step", 50))
    lot_size = int(cfg.get("lot_size", 65))
    min_rr = float(cfg.get("min_reward_risk", 3.0))
    max_loss_trade = float(cfg.get("max_loss_per_trade_inr", 300))
    target_trade = float(cfg.get("target_per_trade_inr") or cfg.get("daily_profit_target_inr", 1000))
    budget_inr = float(cfg.get("budget_inr", 100000))
    cash_buf = float(cfg.get("cash_buffer_pct", 10)) / 100.0
    usable_capital = budget_inr * (1.0 - cash_buf)

    opt_type = "CE" if direction == "CALL" else "PE"
    cands = suggest_strikes(spot_price, direction, step=step)
    chosen_strike = cands["atm"]

    # If live/snapshot option chain is available, pick liquid ATM/ITM strike with ~0.40-0.65 |Delta|
    chosen_contract = None
    if oc_data.get("available"):
        contracts = oc_data.get("contracts") or {}
        ranked = []
        for label in ("atm", "itm", "otm"):
            s = cands[label]
            c = contracts.get(f"{s}_{opt_type}")
            if c and c.get("ltp") and float(c["ltp"]) > 0:
                delta = abs(float(c["delta"])) if c.get("delta") is not None else 0.5
                score = 0 if 0.40 <= delta <= 0.65 else 1
                ranked.append((score, 0 if label == "atm" else 1, s, c))
        if ranked:
            ranked.sort(key=lambda x: (x[0], x[1]))
            chosen_strike = ranked[0][2]
            chosen_contract = ranked[0][3]

    prefix = str(cfg.get("contract_prefix") or "NIFTY").strip().upper()
    contract_name = f"{prefix} {_compact_expiry_code(expiry_date)} {chosen_strike} {opt_type}"

    if chosen_contract and chosen_contract.get("ltp"):
        ltp = float(chosen_contract["ltp"])
        bid = float(chosen_contract["bid"]) if chosen_contract.get("bid") else None
        ask = float(chosen_contract["ask"]) if chosen_contract.get("ask") else None
        entry_low = round(bid if bid and bid > 0 else ltp * 0.99, 2)
        entry_high = round(ask if ask and ask > 0 else ltp * 1.01, 2)
        if entry_high < entry_low:
            entry_low, entry_high = entry_high, entry_low

        # Order-book liquidity guard: reject wide illiquid bid-ask spreads (> 4% of LTP)
        if bid and ask and bid > 0 and ask > bid and ltp > 0 and ((ask - bid) / ltp) > 0.04:
            return {
                "qualified": False,
                "disqualify_reason": (
                    f"Order-book spread too wide on {contract_name}: bid ₹{bid:.2f} / ask ₹{ask:.2f} "
                    f"({((ask - bid) / ltp) * 100:.1f}% > 4.0% max)."
                ),
                "contract": contract_name,
                "strike": chosen_strike,
                "option_type": opt_type,
                "expiry": expiry_date.isoformat(),
                "pricing_mode": "LIVE_OPTION_CHAIN",
            }

        delta_abs = abs(float(chosen_contract["delta"])) if chosen_contract.get("delta") is not None else 0.5
        spot_risk = abs(spot_entry - spot_sl)
        max_opt_risk_unit = math.floor((max_loss_trade / lot_size) * 100.0) / 100.0 if lot_size > 0 else 4.61
        target_opt_unit = round(target_trade / lot_size, 2) if lot_size > 0 else 15.38
        # Option SL derived from spot structural SL * |delta|, capped to fit 1-lot max_loss_per_trade_inr (₹300)
        raw_opt_risk = min(max(round(spot_risk * delta_abs, 2), 2.0), max_opt_risk_unit)
        opt_sl = round(max(1.0, ltp - raw_opt_risk), 2)
        opt_risk = round(ltp - opt_sl, 2)
        opt_target = round(ltp + max(round(opt_risk * min_rr, 2), target_opt_unit), 2)
        rr = round((opt_target - ltp) / opt_risk, 2) if opt_risk > 0 else 0.0

        risk_per_lot = opt_risk * lot_size
        cost_per_lot = ltp * lot_size
        lots_by_risk = int(math.floor(max_loss_trade / risk_per_lot)) if risk_per_lot > 0 else 0
        lots_by_cap = int(math.floor(usable_capital / cost_per_lot)) if cost_per_lot > 0 else 0
        lots = min(lots_by_risk, lots_by_cap)

        if lots <= 0:
            return {
                "qualified": False,
                "disqualify_reason": (
                    f"1 lot ({lot_size} qty) at ₹{opt_risk:.2f} option SL risks "
                    f"{format_inr(risk_per_lot)} > max_loss_per_trade_inr {format_inr(max_loss_trade)}."
                ),
                "contract": contract_name,
                "strike": chosen_strike,
                "option_type": opt_type,
                "expiry": expiry_date.isoformat(),
                "pricing_mode": "LIVE_OPTION_CHAIN",
            }

        qty = lots * lot_size
        max_planned_loss = round(opt_risk * qty, 2)
        est_profit = round((opt_target - ltp) * qty, 2)
        capital_used = round(ltp * qty, 2)

        return {
            "qualified": True,
            "contract": contract_name,
            "strike": chosen_strike,
            "option_type": opt_type,
            "expiry": expiry_date.isoformat(),
            "pricing_mode": "OPTION_CHAIN",
            "entry_range": [entry_low, entry_high],
            "entry_ref": round(ltp, 2),
            "stop_loss": opt_sl,
            "target": opt_target,
            "spot_entry": round(spot_entry, 2),
            "spot_stop_loss": round(spot_sl, 2),
            "spot_target": round(spot_target, 2),
            "reward_risk": rr,
            "lots": lots,
            "lot_size": lot_size,
            "qty": qty,
            "capital_required_inr": capital_used,
            "max_planned_loss_inr": max_planned_loss,
            "estimated_profit_inr": est_profit,
            "greeks": {
                "iv": chosen_contract.get("iv"),
                "delta": chosen_contract.get("delta"),
                "gamma": chosen_contract.get("gamma"),
                "theta": chosen_contract.get("theta"),
                "vega": chosen_contract.get("vega"),
                "oi": chosen_contract.get("oi"),
                "change_oi": chosen_contract.get("change_oi"),
                "greeks_source": chosen_contract.get("greeks_source"),
            },
        }

    # No option chain available -> return spot-level plan ONLY; NEVER fabricate option premiums!
    spot_risk = round(abs(spot_entry - spot_sl), 2)
    spot_reward = round(abs(spot_target - spot_entry), 2)
    rr = round(spot_reward / spot_risk, 2) if spot_risk > 0 else 0.0
    return {
        "qualified": True,
        "contract": contract_name,
        "strike": chosen_strike,
        "option_type": opt_type,
        "expiry": expiry_date.isoformat(),
        "pricing_mode": "SPOT_LEVELS_ONLY (Option Chain Unavailable — No Fabricated Premiums)",
        "entry_range": None,
        "entry_ref": None,
        "stop_loss": None,
        "target": None,
        "spot_entry": round(spot_entry, 2),
        "spot_entry_range": [round(spot_entry - 5.0, 2), round(spot_entry + 5.0, 2)],
        "spot_stop_loss": round(spot_sl, 2),
        "spot_target": round(spot_target, 2),
        "reward_risk": rr,
        "lots": 1,
        "lot_size": lot_size,
        "qty": lot_size,
        "capital_required_inr": None,
        "max_planned_loss_inr": f"Cap at {format_inr(max_loss_trade)} (max {format_inr(max_loss_trade / lot_size)}/unit option SL on 1 lot)",
        "estimated_profit_inr": f">= {format_inr(max_loss_trade * min_rr)} at 1:{min_rr:.0f} R:R if full 1-lot risk used",
        "greeks": None,
    }


def _sr_blocker_reason(direction, ref_prices, sr_maps, tgt_pts, min_rr, spot_risk=None):
    """Return blocker text if nearest S&R obstructs initial 2R/target runway at live spot or closed 5m candle."""
    key, label, op_dir = (
        ("resistances", "Overhead resistance", 1)
        if direction == "CALL"
        else ("supports", "Support", -1)
    )
    min_clearance = min(tgt_pts * 0.85, spot_risk * 2.0) if spot_risk else (tgt_pts * 0.85)
    for px, sr_map in zip(ref_prices, sr_maps):
        levels = (sr_map or {}).get(key) or []
        if not levels:
            continue
        lvl = levels[0]
        dist = (lvl - px) * op_dir
        if 0 < dist < min_clearance:
            spot_target = round(px + tgt_pts * op_dir, 2)
            return f"{label} at {lvl} blocks 1:{min_rr:.0f} R:R target {spot_target} from {px}."
    return None


def evaluate_signal(bundle, oc_data, now_utc, cfg, allow_closed=False):
    """Combine 1h/15m/5m SMC, EMA 5/26, VWAP, RSI, Volume, S&R, Option Chain & Risk Gates."""
    now_ist = to_ist(now_utc)
    date_str = now_ist.date().isoformat()
    eff_cfg = resolve_effective_config(cfg, date_str)
    mkt = market_status(now_utc)

    bars_5m = bundle["bars_5m"]
    bars_15m = bundle["bars_15m"]
    bars_1h = bundle["bars_1h"]
    bars_1d = bundle["bars_1d"]
    bees_5m = bundle["bees_5m"]
    bees_15m = bundle["bees_15m"]

    if len(bars_5m) < 30 or len(bars_15m) < 28:
        return {
            "signal": "HOLD",
            "reason": "Insufficient completed 5m/15m bars for reliable SMC and EMA 26 analysis.",
            "market_status": mkt,
        }

    spot = bundle["spot_price"] or bars_5m[-1]["close"]
    sr = support_resistance(bars_5m, bars_15m, bars_1d=bars_1d, current_price=spot)
    pdh, pdl = sr.get("pdh"), sr.get("pdl")

    ind_5m = analyze_timeframe_indicators(bars_5m[-120:], volume_bars=bees_5m[-120:] if bees_5m else None)
    ind_15m = analyze_timeframe_indicators(bars_15m[-120:], volume_bars=bees_15m[-120:] if bees_15m else None)
    ind_1h = analyze_timeframe_indicators(bars_1h[-120:]) if len(bars_1h) >= 28 else {"available": False}

    smc_5m = analyze_smc(bars_5m[-100:], pdh=pdh, pdl=pdl, min_fvg_pts=4.0)
    smc_15m = analyze_smc(bars_15m[-100:], pdh=pdh, pdl=pdl, min_fvg_pts=6.0)
    smc_1h = analyze_smc(bars_1h[-100:], pdh=pdh, pdl=pdl, min_fvg_pts=10.0) if len(bars_1h) >= 10 else {"available": False, "trend": "NEUTRAL"}

    # Daily paper risk gates
    ledger = load_ledger()
    daily_summ = daily_summary(ledger, date_str, config=eff_cfg)
    can_trade, gate_reason = can_take_new_trade(ledger, date_str, config=eff_cfg)

    # Window check
    hhmm = now_ist.strftime("%H:%M")
    start_w = eff_cfg.get("no_entries_before", "09:30")
    end_w = eff_cfg.get("no_entries_after", "15:00")
    in_window = mkt["open"] and (start_w <= hhmm <= end_w)

    # Confluence scoring (Bullish CALL vs Bearish PUT)
    bull_reasons = []
    bear_reasons = []
    unclear_flags = []

    # 1. Higher timeframe (1h & 15m)
    if ind_1h.get("available"):
        if ind_1h.get("ema5") and ind_1h.get("ema26"):
            if ind_1h["ema5"] > ind_1h["ema26"]:
                bull_reasons.append("1h EMA5 > EMA26 bullish HTF bias")
            elif ind_1h["ema5"] < ind_1h["ema26"]:
                bear_reasons.append("1h EMA5 < EMA26 bearish HTF bias")
        if smc_1h.get("trend") == "BULLISH":
            bull_reasons.append("1h SMC structure BULLISH")
        elif smc_1h.get("trend") == "BEARISH":
            bear_reasons.append("1h SMC structure BEARISH")

    if ind_15m["ema_bias"].startswith("BULLISH"):
        bull_reasons.append(f"15m EMA5/26 {ind_15m['ema_bias']}")
    elif ind_15m["ema_bias"].startswith("BEARISH"):
        bear_reasons.append(f"15m EMA5/26 {ind_15m['ema_bias']}")

    if smc_15m["trend"] == "BULLISH":
        ev = smc_15m.get("latest_event")
        bull_reasons.append(f"15m SMC {ev['type'] if ev else 'BULLISH'}")
    elif smc_15m["trend"] == "BEARISH":
        ev = smc_15m.get("latest_event")
        bear_reasons.append(f"15m SMC {ev['type'] if ev else 'BEARISH'}")

    # 2. 5m execution timeframe (EMA 5/26, VWAP, RSI, SMC triggers)
    if ind_5m["ema_bias"] == "BULLISH":
        bull_reasons.append("5m EMA5 > EMA26 & close > EMA5")
    elif ind_5m["ema_bias"] == "BEARISH":
        bear_reasons.append("5m EMA5 < EMA26 & close < EMA5")

    if ind_5m["ema_cross"] == "BULLISH_CROSS":
        bull_reasons.append("5m fresh EMA5/26 bullish cross")
    elif ind_5m["ema_cross"] == "BEARISH_CROSS":
        bear_reasons.append("5m fresh EMA5/26 bearish cross")

    if ind_5m["vwap_bias"] == "ABOVE":
        bull_reasons.append(f"Price above intraday VWAP ({ind_5m['vwap_source']})")
    elif ind_5m["vwap_bias"] == "BELOW":
        bear_reasons.append(f"Price below intraday VWAP ({ind_5m['vwap_source']})")

    rsi5 = ind_5m.get("rsi14")
    rsi15 = ind_15m.get("rsi14")
    if rsi5 is not None:
        if 52.0 <= rsi5 <= 72.0:
            bull_reasons.append(f"5m RSI(14)={rsi5:.1f} bullish momentum")
        elif 28.0 <= rsi5 <= 48.0:
            bear_reasons.append(f"5m RSI(14)={rsi5:.1f} bearish momentum")
        elif rsi5 > 72.0 or rsi5 < 28.0:
            unclear_flags.append(f"5m RSI(14)={rsi5:.1f} overextended")
        else:
            unclear_flags.append(f"5m RSI(14)={rsi5:.1f} neutral zone (48-52)")

    if smc_5m["trend"] == "BULLISH":
        bull_reasons.append("5m SMC structure BULLISH")
    elif smc_5m["trend"] == "BEARISH":
        bear_reasons.append("5m SMC structure BEARISH")

    if smc_5m["in_bullish_ob"] or smc_5m["in_bullish_fvg"]:
        bull_reasons.append("Price reacting in 5m bullish OB/FVG")
    if smc_5m["in_bearish_ob"] or smc_5m["in_bearish_fvg"]:
        bear_reasons.append("Price reacting in 5m bearish OB/FVG")

    recent_sweeps = smc_5m.get("liquidity_sweeps") or []
    if recent_sweeps:
        last_sw = recent_sweeps[-1]
        if last_sw["direction"] == "BULLISH":
            bull_reasons.append(f"Bullish liquidity sweep below {last_sw['source']} ({last_sw['swept_level']})")
        else:
            bear_reasons.append(f"Bearish liquidity sweep above {last_sw['source']} ({last_sw['swept_level']})")

    # 2b. Candle price action & volume confirmation on closed 5m bar
    last_5m = bars_5m[-1]
    c5_open, c5_close = float(last_5m["open"]), float(last_5m["close"])
    c5_high, c5_low = float(last_5m["high"]), float(last_5m["low"])
    c5_rng = max(c5_high - c5_low, 0.01)
    c5_upper_wick_pct = (c5_high - max(c5_open, c5_close)) / c5_rng
    c5_lower_wick_pct = (min(c5_open, c5_close) - c5_low) / c5_rng
    c5_is_bull = c5_close > c5_open and c5_upper_wick_pct <= 0.65
    c5_is_bear = c5_close < c5_open and c5_lower_wick_pct <= 0.65
    if c5_is_bull:
        bull_reasons.append(f"5m bullish candle ({c5_open:.1f}->{c5_close:.1f})")
    elif c5_is_bear:
        bear_reasons.append(f"5m bearish candle ({c5_open:.1f}->{c5_close:.1f})")

    vol_ratio_5m = ind_5m.get("volume_ratio")
    if vol_ratio_5m is not None and vol_ratio_5m >= 0.9:
        if c5_is_bull:
            bull_reasons.append(f"5m volume expansion ({vol_ratio_5m:.2f}x avg)")
        elif c5_is_bear:
            bear_reasons.append(f"5m volume expansion ({vol_ratio_5m:.2f}x avg)")

    # 3. Option chain order flow (OI & Volume PCR, only if available)
    if oc_data.get("available"):
        if oc_data["pcr_bias"] == "BULLISH":
            bull_reasons.append(f"Option chain PCR(OI)={oc_data['pcr_oi']} bullish")
        elif oc_data["pcr_bias"] == "BEARISH":
            bear_reasons.append(f"Option chain PCR(OI)={oc_data['pcr_oi']} bearish")
        pcr_vol = oc_data.get("pcr_vol")
        if pcr_vol is not None:
            if pcr_vol >= 1.15:
                bull_reasons.append(f"Option order-flow PCR(Vol)={pcr_vol} bullish")
            elif pcr_vol <= 0.85:
                bear_reasons.append(f"Option order-flow PCR(Vol)={pcr_vol} bearish")

    # 4. Determine candidate direction & unclear-market check
    scalp_50 = bool(eff_cfg.get("scalp_50pct_mode", False))
    bull_score = len(bull_reasons)
    bear_score = len(bear_reasons)
    htf_conflict = (
        (ind_15m["ema_bias"].startswith("BULLISH") and smc_15m["trend"] == "BEARISH")
        or (ind_15m["ema_bias"].startswith("BEARISH") and smc_15m["trend"] == "BULLISH")
        or (ind_15m["ema_bias"].startswith("BULLISH") and ind_5m["ema_bias"].startswith("BEARISH"))
        or (ind_15m["ema_bias"].startswith("BEARISH") and ind_5m["ema_bias"].startswith("BULLISH"))
    )
    if ind_1h.get("available") and ind_1h.get("ema5") and ind_1h.get("ema26"):
        if ind_15m["ema_bias"].startswith("BULLISH") and ind_1h["ema5"] < ind_1h["ema26"]:
            htf_conflict = True
        elif ind_15m["ema_bias"].startswith("BEARISH") and ind_1h["ema5"] > ind_1h["ema26"]:
            htf_conflict = True

    candidate_dir = None
    if scalp_50:
        if ind_5m["ema_bias"] == "BULLISH" and rsi5 is not None and 50.0 <= rsi5 <= 78.0 and bull_score >= bear_score:
            candidate_dir = "CALL"
        elif ind_5m["ema_bias"] == "BEARISH" and rsi5 is not None and 22.0 <= rsi5 < 50.0 and bear_score >= bull_score:
            candidate_dir = "PUT"
        else:
            unclear_flags.append(f"5m scalp bias neutral/weak (Bull={bull_score}, Bear={bear_score}, 5m={ind_5m['ema_bias']})")
    elif bull_score >= 4 and bull_score - bear_score >= 3 and not htf_conflict:
        candidate_dir = "CALL"
    elif bear_score >= 4 and bear_score - bull_score >= 3 and not htf_conflict:
        candidate_dir = "PUT"
    else:
        if htf_conflict:
            unclear_flags.append("HTF (15m/1h) and LTF (5m) trend/SMC structure conflict")
        else:
            unclear_flags.append(f"No clear directional edge (Bull score={bull_score}, Bear score={bear_score})")

    # Check market open / risk locks
    blockers = []
    if not in_window and not allow_closed:
        blockers.append(f"Outside NSE intraday entry window ({start_w}-{end_w} IST); status: {mkt['reason']}")
    if not can_trade:
        blockers.append(gate_reason)

    sl_cd_min = int(eff_cfg.get("sl_cooldown_min", 0) or 0)
    if sl_cd_min > 0 and candidate_dir:
        today_closed = [
            t for t in (ledger.get("trades") or [])
            if t.get("date") == date_str and t.get("status") == "CLOSED" and t.get("exit_reason") == "STOP_LOSS"
        ]
        if today_closed:
            last_sl_str = str(today_closed[-1].get("exit_time_ist") or "")
            try:
                last_sl_dt = datetime.datetime.strptime(last_sl_str[:16], "%Y-%m-%d %H:%M")
                mins_since = (now_ist.replace(tzinfo=None) - last_sl_dt).total_seconds() / 60.0
                if 0 <= mins_since < sl_cd_min:
                    blockers.append(
                        f"SL cooldown active ({mins_since:.1f}m / {sl_cd_min}m since last STOP_LOSS); waiting 1 candle."
                    )
            except ValueError:
                pass

    exp_wd = int(eff_cfg.get("expiry_weekday", 1))
    weekly_exp = next_weekly_expiry(now_ist.date(), weekday=exp_wd)
    monthly_exp = next_monthly_expiry(now_ist.date(), weekday=exp_wd)
    min_rr = float(eff_cfg.get("min_reward_risk", 3.0))

    if candidate_dir and rsi5 is not None and not scalp_50:
        if candidate_dir == "CALL" and not (52.0 <= rsi5 <= 72.0):
            blockers.append(f"5m RSI(14)={rsi5:.1f} outside CALL momentum band (52-72).")
        elif candidate_dir == "PUT" and not (28.0 <= rsi5 <= 48.0):
            blockers.append(f"5m RSI(14)={rsi5:.1f} outside PUT momentum band (28-48).")

    if candidate_dir:
        # In 50% scalp mode enforce directional candle; in SMC mode allow pullback candles and only block extreme opposing rejection wicks
        if scalp_50:
            if candidate_dir == "CALL" and not c5_is_bull:
                blockers.append(
                    f"Candle confirmation failed for CALL: closed 5m bar {c5_open:.1f}->{c5_close:.1f} not bullish or heavy upper wick."
                )
            elif candidate_dir == "PUT" and not c5_is_bear:
                blockers.append(
                    f"Candle confirmation failed for PUT: closed 5m bar {c5_open:.1f}->{c5_close:.1f} not bearish or heavy lower wick."
                )
        else:
            if candidate_dir == "CALL" and c5_upper_wick_pct > 0.70:
                blockers.append(f"Heavy upper rejection wick ({c5_upper_wick_pct*100:.0f}%) blocks CALL entry.")
            elif candidate_dir == "PUT" and c5_lower_wick_pct > 0.70:
                blockers.append(f"Heavy lower rejection wick ({c5_lower_wick_pct*100:.0f}%) blocks PUT entry.")
        if vol_ratio_5m is not None and vol_ratio_5m < 0.35:
            blockers.append(f"Volume too thin ({vol_ratio_5m:.2f}x avg < 0.35x minimum).")

    max_ema5_chase = float(eff_cfg.get("max_ema5_chase_pts", 12.0))
    ema5_val = ind_5m.get("ema5")
    if candidate_dir and ema5_val is not None and max_ema5_chase > 0:
        close5 = bars_5m[-1]["close"]
        chase_pts = (close5 - ema5_val) if candidate_dir == "CALL" else (ema5_val - close5)
        if chase_pts > max_ema5_chase:
            blockers.append(
                f"Anti-chase guard: 5m close {close5:.2f} is {chase_pts:.1f} pts extended from EMA5 {ema5_val:.2f} (max {max_ema5_chase:.0f} pts)."
            )

    trade_plan = None
    final_signal = "HOLD"

    if candidate_dir and not blockers:
        atr5 = ind_5m.get("atr14") or 15.0
        lot_size = int(eff_cfg.get("lot_size", 65))
        min_spot_sl = float(eff_cfg.get("min_spot_sl", 6.0))
        max_loss_trade = float(eff_cfg.get("max_loss_per_trade_inr", 300))
        target_trade = float(eff_cfg.get("target_per_trade_inr") or eff_cfg.get("daily_profit_target_inr", 1000))
        max_spot_sl = round(max_loss_trade / (0.50 * lot_size), 2) if lot_size > 0 else 12.0
        target_spot_pts = round(target_trade / (0.50 * lot_size), 2) if lot_size > 0 else 30.77
        spot_entry = bars_5m[-1]["close"]
        if candidate_dir == "CALL":
            sl_dist_cand = min(max(atr5 * 1.1, min_spot_sl), max_spot_sl)
            sl_cand = spot_entry - sl_dist_cand
            if smc_5m.get("swing_lows"):
                sw_low = smc_5m["swing_lows"][-1]["price"] - 2.0
                if min_spot_sl <= (spot_entry - sw_low) <= max_spot_sl:
                    sl_cand = sw_low
            spot_sl = round(sl_cand, 2)
            spot_risk = round(spot_entry - spot_sl, 2)
            tgt_pts = max(round(spot_risk * min_rr, 2), target_spot_pts)
            spot_target = round(spot_entry + tgt_pts, 2)
        else:
            sl_dist_cand = min(max(atr5 * 1.1, min_spot_sl), max_spot_sl)
            sl_cand = spot_entry + sl_dist_cand
            if smc_5m.get("swing_highs"):
                sw_high = smc_5m["swing_highs"][-1]["price"] + 2.0
                if min_spot_sl <= (sw_high - spot_entry) <= max_spot_sl:
                    sl_cand = sw_high
            spot_sl = round(sl_cand, 2)
            spot_risk = round(spot_sl - spot_entry, 2)
            tgt_pts = max(round(spot_risk * min_rr, 2), target_spot_pts)
            spot_target = round(spot_entry - tgt_pts, 2)

        if not scalp_50:
            sr_closed = support_resistance(bars_5m, bars_15m, bars_1d=bars_1d, current_price=spot_entry)
            sr_blk = _sr_blocker_reason(
                candidate_dir, [spot_entry, spot], [sr_closed, sr], tgt_pts, min_rr, spot_risk=spot_risk
            )
            if sr_blk:
                blockers.append(sr_blk)

        if not blockers:
            plan = _select_best_strike_and_plan(
                candidate_dir, spot, spot_entry, spot_sl, spot_target, weekly_exp, oc_data, eff_cfg
            )
            if plan.get("qualified"):
                trade_plan = plan
                final_signal = f"BUY {candidate_dir}"
            else:
                blockers.append(plan["disqualify_reason"])

    return {
        "instrument": eff_cfg.get("instrument", "NIFTY"),
        "instrument_label": eff_cfg.get("instrument_label", "NIFTY 50"),
        "signal": final_signal,
        "candidate_direction": candidate_dir,
        "blockers": blockers,
        "unclear_flags": unclear_flags,
        "bull_reasons": bull_reasons,
        "bear_reasons": bear_reasons,
        "market_status": mkt,
        "daily_summary": daily_summ,
        "expiries": {
            "weekly": weekly_exp.isoformat(),
            "monthly": monthly_exp.isoformat(),
        },
        "suggested_strikes": {
            "atm": atm_strike(spot, int(cfg.get("strike_step", 50))),
            "call": suggest_strikes(spot, "CALL", int(cfg.get("strike_step", 50))),
            "put": suggest_strikes(spot, "PUT", int(cfg.get("strike_step", 50))),
        },
        "indicators": {"5m": ind_5m, "15m": ind_15m, "1h": ind_1h},
        "smc": {"5m": smc_5m, "15m": smc_15m, "1h": smc_1h},
        "support_resistance": sr,
        "option_chain": oc_data,
        "trade_plan": trade_plan,
        "data_provenance": {
            "source": bundle["source"],
            "live_status": bundle["live_status"],
            "quote_timestamp_ist": bundle["quote_timestamp_ist"],
            "spot_price": spot,
            "india_vix": bundle["india_vix"],
            "vix_timestamp_ist": bundle["vix_timestamp_ist"],
        },
    }


def format_report(res, cfg):
    prov = res["data_provenance"]
    mkt = res["market_status"]
    ds = res["daily_summary"]
    inst_label = res.get("instrument_label") or cfg.get("instrument_label") or "NIFTY 50"
    exch_label = cfg.get("market") or "NSE"
    exp_lbl = cfg.get("expiry_label") or "Tue"
    lines = []
    lines.append("=" * 72)
    lines.append(f"{inst_label} INTRADAY OPTIONS ANALYSIS ({exch_label} / IST / PAPER-ONLY)")
    lines.append("=" * 72)
    lines.append(f"Data Source       : {prov['source']}")
    lines.append(f"Data Feed Status  : {prov['live_status']}")
    lines.append(f"Quote Timestamp   : {prov['quote_timestamp_ist']} IST")
    lines.append(f"Market Clock      : {mkt['now_ist']} IST ({mkt['weekday']}) - {mkt['reason']}")
    lines.append(
        f"{inst_label:<18}: {prov['spot_price']} | India VIX: {prov['india_vix'] if prov['india_vix'] is not None else 'UNAVAILABLE'}"
    )
    lines.append(
        f"Expiries ({exp_lbl})    : Weekly {res['expiries']['weekly']} | Monthly {res['expiries']['monthly']} | Lot Size: {cfg['lot_size']}"
    )
    lines.append(
        f"Daily Paper Guard : Trades {ds['trades_count']}/{ds['max_trades_per_day']} | "
        f"Realized P&L {format_inr(ds['realized_pnl_inr'])} / Target {format_inr(ds['daily_profit_target_inr'])}"
    )
    lines.append("-" * 72)

    # Multi-timeframe Indicators
    for tf in ("5m", "15m", "1h"):
        ind = res["indicators"].get(tf) or {}
        if not ind.get("available"):
            continue
        vol = ind.get("volume") or {}
        vol_str = (
            f"{vol['status']} ({vol['ratio']:.2f}x avg)" if vol.get("available") and vol.get("ratio") else vol.get("status", "N/A")
        )
        vwap_str = (
            f"{ind['vwap']} ({ind['vwap_bias']}, {ind['vwap_source']})" if ind.get("vwap") is not None else "UNAVAILABLE (zero volume)"
        )
        lines.append(
            f"[{tf:>3} @ {ind['last_time_ist']}] Close={ind['last_close']} | EMA5={ind['ema5']} EMA26={ind['ema26']} "
            f"({ind['ema_bias']}, cross={ind['ema_cross']}) | RSI14={ind['rsi14']} | VWAP={vwap_str} | Vol={vol_str}"
        )

    sr = res["support_resistance"]
    lines.append(
        f"[S&R Levels] PDH={sr['pdh']} PDL={sr['pdl']} PDC={sr['pdc']} Pivot={sr['pivot']} | "
        f"Supports={sr['supports'][:3]} | Resistances={sr['resistances'][:3]}"
    )

    # SMC Summary
    lines.append("-" * 72)
    lines.append("SMART MONEY CONCEPTS (SMC):")
    for tf in ("1h", "15m", "5m"):
        s = res["smc"].get(tf) or {}
        if not s.get("available"):
            continue
        ev = s.get("latest_event")
        ev_str = f"{ev['type']} @ {ev['broken_level']} ({ev['time']})" if ev else "None"
        obs = s.get("order_blocks") or []
        ob_str = ", ".join(f"{o['type']}[{o['low']}-{o['high']}]" for o in obs[-2:]) if obs else "None"
        fvgs = s.get("fvgs") or []
        fvg_str = ", ".join(f"{f['type']}[{f['low']}-{f['high']}]" for f in fvgs[-2:]) if fvgs else "None"
        sws = s.get("liquidity_sweeps") or []
        sw_str = f"{sws[-1]['type']}@{sws[-1]['swept_level']}({sws[-1]['time']})" if sws else "None"
        lines.append(f"  {tf:>3}: Trend={s['trend']} | Last={ev_str} | OB={ob_str} | FVG={fvg_str} | Sweep={sw_str}")

    # Option Chain Summary
    lines.append("-" * 72)
    oc = res["option_chain"]
    if oc.get("available"):
        lines.append(
            f"OPTION CHAIN ({oc['source']} | {oc['live_status']} | {oc['timestamp_ist']}):"
        )
        lines.append(
            f"  Expiry={oc['expiry']} | PCR(OI)={oc['pcr_oi']} ({oc['pcr_bias']}) | PCR(Vol)={oc['pcr_volume']} | "
            f"MaxPain={oc['max_pain']} | ATM IV={oc['atm_iv']}%"
        )
        lines.append(
            f"  Max CE OI (Resistance): {oc['resistance_oi_strike']} ({oc['resistance_oi']}) | "
            f"Max PE OI (Support): {oc['support_oi_strike']} ({oc['support_oi']})"
        )
    else:
        lines.append(f"OPTION CHAIN: UNAVAILABLE - {oc['reason']}")

    # Signal & Plan
    lines.append("-" * 72)
    lines.append(f"SIGNAL: {res['signal']}")
    if res["bull_reasons"]:
        lines.append("  Bullish Confluence : " + "; ".join(res["bull_reasons"]))
    if res["bear_reasons"]:
        lines.append("  Bearish Confluence : " + "; ".join(res["bear_reasons"]))
    if res["unclear_flags"]:
        lines.append("  Unclear / Caution  : " + "; ".join(res["unclear_flags"]))
    if res["blockers"]:
        lines.append("  Trade Guard Blocks : " + "; ".join(res["blockers"]))

    tp = res.get("trade_plan")
    if tp:
        lines.append("-" * 72)
        lines.append("QUALIFYING TRADE PLAN (Min 1:3 R:R, Paper Mode Only):")
        lines.append(f"  Contract           : {tp['contract']} (Expiry {tp['expiry']})")
        lines.append(f"  Pricing Mode       : {tp['pricing_mode']}")
        if tp["entry_range"]:
            lines.append(f"  Option Entry Range : ₹{tp['entry_range'][0]} - ₹{tp['entry_range'][1]} (Ref LTP ₹{tp['entry_ref']})")
            lines.append(f"  Option Stop Loss   : ₹{tp['stop_loss']}")
            lines.append(f"  Option Target      : ₹{tp['target']} (R:R 1:{tp['reward_risk']:.2f})")
            lines.append(
                f"  Position Size      : {tp['lots']} lot(s) = {tp['qty']} qty (Capital {format_inr(tp['capital_required_inr'])})"
            )
            lines.append(
                f"  Max Planned Loss   : {format_inr(tp['max_planned_loss_inr'])} | "
                f"Estimated Profit: {format_inr(tp['estimated_profit_inr'])}"
            )
        else:
            lines.append(f"  Spot Entry Zone    : {tp['spot_entry_range'][0]} - {tp['spot_entry_range'][1]} (Spot {tp['spot_entry']})")
            lines.append(f"  Spot Stop Loss     : {tp['spot_stop_loss']} | Spot Target: {tp['spot_target']} (R:R 1:{tp['reward_risk']:.2f})")
            lines.append(f"  Suggested Size     : {tp['lots']} lot ({tp['qty']} qty)")
            lines.append(f"  Max Planned Loss   : {tp['max_planned_loss_inr']}")
            lines.append(f"  Estimated Profit   : {tp['estimated_profit_inr']}")
        if tp.get("greeks"):
            g = tp["greeks"]
            lines.append(
                f"  Option Greeks ({g['greeks_source']}): IV={g['iv']}% | Delta={g['delta']} | "
                f"Gamma={g['gamma']} | Theta={g['theta']}/day | Vega={g['vega']}"
            )
    else:
        lines.append(
            f"  Suggested Strikes (reference only): ATM={res['suggested_strikes']['atm']} | "
            f"CE={res['suggested_strikes']['call']} | PE={res['suggested_strikes']['put']}"
        )

    lines.append("=" * 72)
    lines.append("Disclaimer: Educational/paper analysis only. No real orders are executed automatically.")
    return "\n".join(lines)


def _fmt_ist_human(ts_str):
    try:
        dt = datetime.datetime.strptime(str(ts_str)[:16], "%Y-%m-%d %H:%M")
        return dt.strftime("%d %b %Y, %I:%M %p IST").replace(", 0", ", ")
    except Exception:
        return f"{ts_str} IST"


def _ce_pe_badge(direction_or_sig):
    up = str(direction_or_sig).upper()
    if "CALL" in up or up.endswith("CE"):
        return "🟢📈", "CE (CALL)"
    if "PUT" in up or up.endswith("PE"):
        return "🔴📉", "PE (PUT)"
    return "⏸️", "HOLD"


def format_whatsapp_signal(res):
    prov = res["data_provenance"]
    mkt = res["market_status"]
    tp = res.get("trade_plan")
    sig = res["signal"]
    icon, opt_label = _ce_pe_badge(sig)

    inst_label = res.get("instrument_label") or "NIFTY 50"
    lines = [
        f"{icon} *{inst_label} — {('BUY ' + opt_label) if tp else 'HOLD (No Trade)'}*",
        f"Time: {_fmt_ist_human(mkt['now_ist'])}",
        "",
    ]
    if tp:
        lines.append(f"Option Type: *{opt_label}*")
        lines.append(f"Contract: *{tp['contract']}*")
        lines.append(f"Expiry: {tp['expiry']}")
        if tp.get("entry_range"):
            lines.append(f"Entry Zone: ₹{tp['entry_range'][0]:,.2f} – ₹{tp['entry_range'][1]:,.2f}")
            lines.append(f"Stop Loss: ₹{tp['stop_loss']:,.2f}")
            parts = build_10pt_parts(tp["entry_ref"], tp["target"])
            if parts:
                parts_txt = " | ".join(f"₹{p:,.2f}" for p in parts)
                lines.append(f"10-Pt Parts: {parts_txt}")
            lines.append(f"Final Target: ₹{tp['target']:,.2f}")
        else:
            lines.append(f"Spot Entry: {tp['spot_entry']:,.2f}")
            lines.append(f"Spot Stop Loss: {tp['spot_stop_loss']:,.2f}")
            lines.append(f"Spot Target: {tp['spot_target']:,.2f}")
        lines.append(f"Qty: {tp['lots']} Lot ({tp['qty']} Units)")
    else:
        reason = "; ".join(res.get("unclear_flags") or res.get("blockers") or ["No clear edge"])
        lines.append(f"Spot: {prov['spot_price']:,.2f} | India VIX: {prov['india_vix'] if prov['india_vix'] is not None else 'N/A'}")
        lines.append(f"Reason: {reason}")
        lines.append(f"Watch CE: {res['suggested_strikes']['call']['atm']} CE | Watch PE: {res['suggested_strikes']['put']['atm']} PE")

    lines.append("")
    lines.append("Alert only — verify on broker before trading.")
    return "\n".join(lines)


def _bt_contract_label(t, lot_step=50, prefix="NIFTY", expiry_weekday=1):
    if t.get("contract"):
        d_date = datetime.date.fromisoformat(t["date"])
        exp = next_weekly_expiry(d_date, weekday=expiry_weekday)
        return str(t["contract"]), exp.isoformat()
    d_date = datetime.date.fromisoformat(t["date"])
    exp = next_weekly_expiry(d_date, weekday=expiry_weekday)
    strike = atm_strike(t["spot_entry"], lot_step)
    opt = "CE" if t["direction"] == "CALL" else "PE"
    return f"{prefix} {exp.strftime('%d%b%y').upper()} {strike} {opt}", exp.isoformat()


def format_whatsapp_bt_entry(t, lot_size=65):
    contract, exp = _bt_contract_label(t)
    icon, opt_label = _ce_pe_badge(t["direction"])
    risk_pts = round(abs(t["spot_entry"] - t["spot_sl"]), 2)
    reward_pts = round(abs(t["spot_target"] - t["spot_entry"]), 2)
    lines = [
        f"{icon} *NIFTY 50 — BUY {opt_label}*",
        f"Time: {_fmt_ist_human(t['entry_time'])}",
        "",
        f"Option Type: *{opt_label}*",
        f"Strike: *{contract}*",
        f"Expiry: {exp}",
        f"Entry: *{t['spot_entry']:,.2f}*",
        f"Stop Loss: *{t['spot_sl']:,.2f}* (-{risk_pts:.2f} pts)",
        f"Target: *{t['spot_target']:,.2f}* (+{reward_pts:.2f} pts)",
        f"Qty: 1 Lot ({lot_size} Units)",
        "",
        f"Rules: {format_inr(load_config().get('max_loss_per_trade_inr', 1000))} SL | {format_inr(load_config().get('target_per_trade_inr', 3000))} Target | Max {load_config().get('max_trades_per_day', 2)} Trades/Day",
    ]
    return "\n".join(lines)


def format_whatsapp_bt_exit(t, lot_size=65, delta_proxy=0.50):
    contract, _ = _bt_contract_label(t)
    _, opt_label = _ce_pe_badge(t["direction"])
    reason = t["exit_reason"]
    if reason == "STOP_LOSS":
        header = f"🔴🛑 *STOP LOSS HIT — EXIT {opt_label}*"
        action = "Exit now and protect capital."
    elif reason == "TRAIL_SL":
        header = f"🟢🔒 *TRAILING SL HIT — PROFIT LOCKED ({opt_label})*"
        action = "Trailing stop hit after locking gains."
    elif reason == "TARGET":
        header = f"✅🎯 *TARGET HIT — BOOK {opt_label}*"
        action = "Book profit now!"
    else:
        header = f"⏰ *POSITION CLOSED — {opt_label} ({reason})*"
        action = "Session flat-by close."

    pts_sign = "+" if t["spot_points"] >= 0 else ""
    lines = [
        header,
        f"Exit Time: {_fmt_ist_human(t['exit_time'])}",
        "",
        f"Option Type: *{opt_label}*",
        f"Strike: *{contract}*",
        f"Entry: {t['spot_entry']:,.2f} ({t['entry_time'][11:16]} IST)",
        f"Exit ({reason.replace('_', ' ')}): *{t['spot_exit']:,.2f}*",
        f"Points: *{pts_sign}{t['spot_points']:.2f} pts*",
        "",
        f"Action: {action}",
    ]
    return "\n".join(lines)


def format_whatsapp_backtest(bt):
    lines = [
        f"📊 *NIFTY 50 Backtest ({bt.get('sessions_tested', 0)} day)*",
        "",
        f"Total Trades: {bt.get('total_trades', 0)} (Wins: {bt.get('wins', 0)}, Losses: {bt.get('losses', 0)})",
        f"Win Rate: {bt.get('win_rate_pct', 0)}%",
        f"Net Spot Points: {bt.get('total_spot_points', 0):+.2f} pts",
    ]
    trades = bt.get("recent_trades") or []
    if trades:
        lines.append("")
        lines.append("*All Intraday Trades:*")
        for idx, t in enumerate(trades, 1):
            icon, opt_label = _ce_pe_badge(t["direction"])
            lines.append(
                f"{idx}. {icon} *BUY {opt_label}* @ {t['entry_time'][11:16]} IST\n"
                f"   Entry: {t['spot_entry']:,.2f} | SL: {t['spot_sl']:,.2f} | Target: {t['spot_target']:,.2f}\n"
                f"   Exit: {t['exit_time'][11:16]} ({t['exit_reason'].replace('_', ' ')}) @ {t['spot_exit']:,.2f} ({t['spot_points']:+.2f} pts)"
            )
    cfg_r = load_config()
    lines.append("")
    lines.append(f"Rules: Target {format_inr(cfg_r.get('target_per_trade_inr', 3000))} | SL {format_inr(cfg_r.get('max_loss_per_trade_inr', 1000))} | Max {cfg_r.get('max_trades_per_day', 2)} Trades/Day")
    return "\n".join(lines)


def format_whatsapp_paper_exit(closed_tr):
    _, opt_label = _ce_pe_badge(closed_tr["direction"])
    reason = closed_tr["exit_reason"]
    if reason == "STOP_LOSS":
        header = f"🔴🛑 *STOP LOSS HIT — EXIT {opt_label}*"
        action = "Exit now and protect capital."
    elif reason == "TRAIL_SL":
        header = f"🟢🔒 *TRAILING SL HIT — PROFIT LOCKED ({opt_label})*"
        action = "Trailing stop hit after locking gains."
    elif reason == "TARGET":
        header = f"✅🎯 *TARGET HIT — BOOK {opt_label}*"
        action = "Book profit now!"
    else:
        header = f"⏰ *POSITION CLOSED — {opt_label} ({reason})*"
        action = "Session flat-by close."

    opt_pts = round(float(closed_tr["exit_price"]) - float(closed_tr["entry_price"]), 2)
    pts_sign = "+" if opt_pts >= 0 else ""
    lines = [
        header,
        f"Exit Time: {_fmt_ist_human(closed_tr['exit_time_ist'])}",
        "",
        f"Option Type: *{opt_label}*",
        f"Contract: *{closed_tr['contract']}*",
        f"Entry Premium: ₹{closed_tr['entry_price']:,.2f}",
        f"Exit Premium ({reason.replace('_', ' ')}): *₹{closed_tr['exit_price']:,.2f}*",
        f"Option Points: *{pts_sign}₹{opt_pts:.2f}*",
        "",
        f"Action: {action}",
    ]
    return "\n".join(lines)


def build_10pt_parts(entry_price, target_price, step_pts=10.0):
    """Return intermediate +10 pt option target price levels strictly below final target."""
    entry = float(entry_price)
    tgt = float(target_price)
    step = float(step_pts) if float(step_pts) > 0 else 10.0
    parts = []
    lvl = round(entry + step, 2)
    while lvl < tgt - 0.01:
        parts.append(lvl)
        lvl = round(lvl + step, 2)
    return parts


def format_whatsapp_paper_milestone(m_info):
    tr = m_info["trade"]
    _, opt_label = _ce_pe_badge(tr["direction"])
    m_pts = int(m_info["milestone_pts"])
    parts_lbl = ", ".join(f"+{p}" for p in (m_info.get("parts_crossed") or [m_pts]))
    trailed = m_info.get("trailed_to_sl")
    locked = int(m_info.get("locked_pts") or 0)
    if trailed is not None:
        lock_note = "Breakeven" if locked == 0 else f"+{locked} pts locked"
        action_line = f"Action: SL auto-trailed to *₹{trailed:,.2f}* ({lock_note})."
    else:
        action_line = f"Action: Book partial profit or trail SL toward Entry ₹{tr['entry_price']:,.2f}."
    lines = [
        f"✅📈 *PART {m_info['part_index']} HIT ({parts_lbl} pts) — {opt_label}*",
        f"Time: {_fmt_ist_human(m_info['time_ist'])}",
        "",
        f"Option Type: *{opt_label}*",
        f"Contract: *{tr['contract']}*",
        f"Entry Premium: ₹{tr['entry_price']:,.2f}",
        f"Milestone Level: *₹{m_info['milestone_price']:,.2f}* (+{m_pts} pts)",
        f"Current LTP: *₹{m_info['current_ltp']:,.2f}* (+₹{m_info['pts_gain']:.2f} | P&L: +₹{m_info['unrealized_pnl_inr']:,.2f})",
        f"Stop Loss: ₹{tr['stop_loss']:,.2f} | Final Target: ₹{tr['target']:,.2f}",
        "",
        action_line,
    ]
    return "\n".join(lines)


def _extract_open_contract_ltp(open_t, oc_data):
    """Look up current live LTP for an OPEN paper contract from oc_data."""
    if not open_t or not oc_data.get("available"):
        return None
    parts = str(open_t.get("contract") or "").split()
    if len(parts) < 2:
        return None
    # Prevent cross-index lookup (e.g. NIFTY open trade vs SENSEX option chain)
    open_prefix = parts[0].upper()
    oc_scrip = oc_data.get("underlying_scrip")
    if oc_scrip == 13 and open_prefix != "NIFTY":
        return None
    if oc_scrip == 51 and open_prefix != "SENSEX":
        return None
    opt_type = parts[-1].upper()
    try:
        strike = int(float(parts[-2]))
    except ValueError:
        return None
    contract = (oc_data.get("contracts") or {}).get(f"{strike}_{opt_type}")
    if not contract or contract.get("ltp") is None:
        return None
    return float(contract["ltp"])


def check_paper_option_milestones(
    oc_data,
    now_ist,
    step_pts=10.0,
    ledger_path=LEDGER_PATH,
    trail_on_milestone=True,
    trail_lock_pts=None,
    trail_gap_pts=None,
):
    """Detect newly hit option-point milestones on an OPEN option trade and auto-trail SL."""
    ledger = load_ledger(ledger_path)
    open_t = next((t for t in reversed(ledger.get("trades") or []) if t.get("status") == "OPEN"), None)
    cur_ltp = _extract_open_contract_ltp(open_t, oc_data)
    if cur_ltp is None or cur_ltp >= float(open_t["target"]):
        return None

    entry = float(open_t["entry_price"])
    pts_gain = round(cur_ltp - entry, 2)
    step = max(1, int(round(float(step_pts))))
    if pts_gain < step:
        return None

    reached = (int(pts_gain // step)) * step
    last_notified = int(open_t.get("last_milestone_pts", 0) or 0)
    if reached <= last_notified:
        return None

    crossed = list(range(last_notified + step, reached + 1, step))
    open_t["last_milestone_pts"] = reached
    open_t["milestones_hit"] = sorted(set(list(open_t.get("milestones_hit") or []) + crossed))

    prev_sl = float(open_t["stop_loss"])
    trailed_to_sl = None
    if trail_lock_pts is not None:
        gap = float(trail_gap_pts) if trail_gap_pts is not None else float(step)
        locked_pts = round(max(float(trail_lock_pts), reached - gap), 2)
    else:
        locked_pts = reached - step
    if trail_on_milestone:
        new_sl = round(entry + locked_pts, 2)
        if new_sl > prev_sl:
            open_t["stop_loss"] = new_sl
            trailed_to_sl = new_sl

    write_json(ledger_path, ledger)

    qty = int(open_t.get("qty") or (int(open_t.get("lots", 1)) * int(open_t.get("lot_size", 65))))
    return {
        "trade": dict(open_t),
        "current_ltp": round(cur_ltp, 2),
        "time_ist": now_ist.strftime("%Y-%m-%d %H:%M"),
        "pts_gain": pts_gain,
        "milestone_pts": reached,
        "part_index": reached // step,
        "milestone_price": round(entry + reached, 2),
        "parts_crossed": crossed,
        "step_pts": step,
        "unrealized_pnl_inr": round(pts_gain * qty, 2),
        "prev_stop_loss": prev_sl,
        "trailed_to_sl": trailed_to_sl,
        "locked_pts": locked_pts,
    }


def monitor_open_paper_trade(oc_data, now_ist, cfg, ledger_path=LEDGER_PATH):
    """Check if any OPEN paper option trade hit live Option Premium SL, Target, or 15:15 flat-by."""
    ledger = load_ledger(ledger_path)
    open_t = next((t for t in reversed(ledger.get("trades") or []) if t.get("status") == "OPEN"), None)
    cur_ltp = _extract_open_contract_ltp(open_t, oc_data)
    if cur_ltp is None:
        return None, None
    hhmm = now_ist.strftime("%H:%M")
    time_str = now_ist.strftime("%Y-%m-%d %H:%M")
    reason = None
    if cur_ltp <= float(open_t["stop_loss"]):
        reason = "TRAIL_SL" if float(open_t["stop_loss"]) >= float(open_t["entry_price"]) else "STOP_LOSS"
    elif cur_ltp >= float(open_t["target"]):
        reason = "TARGET"
    elif hhmm >= str(cfg.get("flat_by", "15:15")):
        reason = "FLAT_BY_EOD"

    if not reason:
        return None, cur_ltp

    closed = exit_paper_trade(
        open_t["id"],
        cur_ltp,
        reason=reason,
        time_ist=time_str,
        ledger_path=ledger_path,
    )
    return closed, cur_ltp


SPOT_WATCH_PATH = os.path.join("trader", "spot_watch.json")


def _load_spot_watch(path=SPOT_WATCH_PATH):
    if not os.path.isfile(path):
        return {"trades": []}
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) and isinstance(d.get("trades"), list) else {"trades": []}
    except Exception:
        return {"trades": []}


def can_enter_spot_watch(now_ist, cfg, path=SPOT_WATCH_PATH):
    st = _load_spot_watch(path)
    d_str = now_ist.date().isoformat()
    today_trades = [t for t in st["trades"] if t.get("date") == d_str]
    if any(t.get("status") == "OPEN" for t in today_trades):
        return False, "Open spot-watch trade already active"
    max_tr = int(cfg.get("max_trades_per_day", 2))
    if len(today_trades) >= max_tr:
        return False, f"Max daily trades ({max_tr}) reached in spot watch"
    return True, "OK"


def enter_spot_watch(res, now_ist, path=SPOT_WATCH_PATH):
    tp = res.get("trade_plan") or {}
    st = _load_spot_watch(path)
    d_str = now_ist.date().isoformat()
    tr = {
        "id": f"SPOT-{d_str.replace('-', '')}-{len(st['trades']) + 1:03d}",
        "date": d_str,
        "entry_time": now_ist.strftime("%Y-%m-%d %H:%M"),
        "direction": res["candidate_direction"],
        "contract": tp.get("contract"),
        "instrument": res.get("instrument", "NIFTY"),
        "spot_entry": float(tp["spot_entry"]),
        "spot_sl": float(tp["spot_stop_loss"]),
        "spot_target": float(tp["spot_target"]),
        "rr": float(tp.get("reward_risk", 3.0)),
        "status": "OPEN",
        "exit_time": None,
        "spot_exit": None,
        "exit_reason": None,
        "spot_points": 0.0,
    }
    st["trades"].append(tr)
    write_json(path, st)
    return tr


def monitor_spot_watch(bundle, now_ist, cfg, path=SPOT_WATCH_PATH):
    """Check OPEN spot-watch trade against live/latest spot price & bar high/low for SL, Target, or 15:15 exit."""
    st = _load_spot_watch(path)
    open_t = next((t for t in reversed(st["trades"]) if t.get("status") == "OPEN"), None)
    if not open_t:
        return None, False

    spot_now = float(bundle["spot_price"])
    bars_5m = bundle.get("bars_5m") or []
    recent = [b for b in bars_5m if b.get("ist_str", "") >= open_t["entry_time"]]
    hi = max([spot_now] + [float(b["high"]) for b in recent])
    lo = min([spot_now] + [float(b["low"]) for b in recent])

    reason = None
    exit_spot = spot_now
    if open_t["direction"] == "CALL":
        if lo <= float(open_t["spot_sl"]):
            reason, exit_spot = "STOP_LOSS", float(open_t["spot_sl"])
        elif hi >= float(open_t["spot_target"]):
            reason, exit_spot = "TARGET", float(open_t["spot_target"])
    else:
        if hi >= float(open_t["spot_sl"]):
            reason, exit_spot = "STOP_LOSS", float(open_t["spot_sl"])
        elif lo <= float(open_t["spot_target"]):
            reason, exit_spot = "TARGET", float(open_t["spot_target"])

    if not reason and now_ist.strftime("%H:%M") >= str(cfg.get("flat_by", "15:15")):
        reason, exit_spot = "FLAT_BY_EOD", spot_now

    if not reason:
        return None, True

    pts = (
        exit_spot - float(open_t["spot_entry"])
        if open_t["direction"] == "CALL"
        else float(open_t["spot_entry"]) - exit_spot
    )
    open_t["status"] = "CLOSED"
    open_t["exit_time"] = now_ist.strftime("%Y-%m-%d %H:%M")
    open_t["spot_exit"] = round(exit_spot, 2)
    open_t["exit_reason"] = reason
    open_t["spot_points"] = round(pts, 2)
    write_json(path, st)
    return open_t, False


def _parse_date_arg(s):
    if not s:
        return None
    s = str(s).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return s


def format_whatsapp_daily_pnl(d_str, day_trades, cfg):
    d_human = datetime.date.fromisoformat(d_str).strftime("%d %b %Y (%a)")
    day_pts = round(sum(t["spot_points"] for t in day_trades), 2)
    day_pnl = round(sum(t["est_pnl_inr"] for t in day_trades), 2)
    if not day_trades:
        return "\n".join([
            f"📅 *{d_human} — NO TRADE (HOLD)*",
            "",
            "No qualifying CE/PE setup triggered.",
            "Day P&L: *₹0.00* (0.00 pts)",
        ])

    day_icon = "✅" if day_pnl > 0 else ("🔴" if day_pnl < 0 else "➖")
    pnl_sign = "+" if day_pnl > 0 else ""
    lines = [f"{day_icon} *NIFTY 50 — {d_human}*", ""]
    for idx, t in enumerate(day_trades, 1):
        icon, opt_label = _ce_pe_badge(t["direction"])
        contract, _ = _bt_contract_label(t)
        t_pnl_sign = "+" if t["est_pnl_inr"] > 0 else ""
        lines.append(f"{idx}. {icon} *BUY {opt_label}* | {contract}")
        lines.append(f"   Time: {t['entry_time'][11:16]} → {t['exit_time'][11:16]} IST ({t['exit_reason'].replace('_', ' ')})")
        lines.append(f"   Entry: {t['spot_entry']:,.2f} | SL: {t['spot_sl']:,.2f} | Target: {t['spot_target']:,.2f}")
        lines.append(f"   Exit: {t['spot_exit']:,.2f} ({t['spot_points']:+.2f} pts | {t_pnl_sign}{format_inr(t['est_pnl_inr'])})")
    lines.append("")
    lines.append(f"*Day Total:* {day_pts:+.2f} pts | *Day P&L: {pnl_sign}{format_inr(day_pnl)}*")
    return "\n".join(lines)


def format_whatsapp_monthly_total(bt, start_iso, end_iso):
    trades = bt.get("trades") or []
    sessions = bt.get("session_dates") or []
    by_day = {d: [] for d in sessions}
    for t in trades:
        by_day.setdefault(t["date"], []).append(t)

    win_days = sum(1 for d, trs in by_day.items() if sum(x["est_pnl_inr"] for x in trs) > 0)
    loss_days = sum(1 for d, trs in by_day.items() if sum(x["est_pnl_inr"] for x in trs) < 0)
    flat_days = len(by_day) - win_days - loss_days

    total_pnl = float(bt.get("estimated_pnl_inr", 0))
    pnl_sign = "+" if total_pnl > 0 else ""
    header_icon = "🏆📈" if total_pnl > 0 else "📉"
    lines = [
        f"{header_icon} *END OF MONTH BACKTEST P&L*",
        f"Period: {start_iso} to {end_iso}",
        "",
        f"Trading Days: {len(sessions)} (Green: {win_days} | Red: {loss_days} | No-Trade: {flat_days})",
        f"Total Trades: {bt.get('total_trades', 0)} (Wins: {bt.get('wins', 0)} | Losses: {bt.get('losses', 0)})",
        f"Targets Hit: {bt.get('targets_hit', 0)} | SL Hit: {bt.get('stops_hit', 0)} | Win Rate: {bt.get('win_rate_pct', 0)}%",
        f"Net Spot Points: *{bt.get('total_spot_points', 0):+.2f} pts*",
        f"*TOTAL P&L (1 Lot = {bt.get('lot_size', 65)}): {pnl_sign}{format_inr(total_pnl)}*",
        "",
        f"Rules: Target {format_inr(load_config().get('target_per_trade_inr', 3000))} | SL {format_inr(load_config().get('max_loss_per_trade_inr', 1000))} | Max {load_config().get('max_trades_per_day', 2)} Trades/Day (0.50 delta proxy)",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="NIFTY 50 Intraday Options SMC & Risk Engine")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_an = sub.add_parser("analyze", help="Analyze NIFTY 50 5m/15m/1h charts, SMC, indicators & option chain")
    p_an.add_argument("--option-chain", help="Path to NSE/broker option chain JSON or CSV")
    p_an.add_argument("--offline", help="Path to offline market JSON file or folder")
    p_an.add_argument("--now", help='Pin IST clock, e.g. "2026-11-26 10:15"')
    p_an.add_argument("--config", default="trader/config.json")
    p_an.add_argument("--daily-target", type=float, help="Override daily profit target in INR")
    p_an.add_argument("--allow-closed", action="store_true", help="Evaluate signal even when NSE is closed")
    p_an.add_argument("--write", action="store_true", help="Write trader/nifty_signal.json and trader/plan.json")
    p_an.add_argument("--auto-paper", action="store_true", help="Auto-track live option premium Entry/SL/Target in paper ledger")
    p_an.add_argument("--notify-whatsapp", action="store_true", help="Send summary to configured WhatsApp number")
    p_an.add_argument("--notify-on-signal", action="store_true", help="Send WhatsApp notification ONLY on BUY CE/PE Entry or SL/Target Hit")
    p_an.add_argument("--json", action="store_true", help="Output JSON")

    p_bt = sub.add_parser("backtest", help="Run historical backtest on 5m/15m ^NSEI data")
    p_bt.add_argument("--days", type=int, default=60)
    p_bt.add_argument("--start-date", help="Start date YYYY-MM-DD or DD-MM-YYYY")
    p_bt.add_argument("--end-date", help="End date YYYY-MM-DD or DD-MM-YYYY")
    p_bt.add_argument("--from-time", help="Replay/filter trades starting from HH:MM IST (e.g. 09:15)")
    p_bt.add_argument("--to-time", help="Replay/filter trades up to HH:MM IST (e.g. 09:50)")
    p_bt.add_argument("--delta-proxy", type=float, default=0.50)
    p_bt.add_argument("--offline", help="Path to offline market JSON file or folder")
    p_bt.add_argument("--now", help="Pin IST clock")
    p_bt.add_argument("--config", default="trader/config.json")
    p_bt.add_argument("--notify-whatsapp", action="store_true", help="Send clean backtest summary to WhatsApp")
    p_bt.add_argument("--send-trades", action="store_true", help="Also send individual Entry & SL/Target alerts to WhatsApp")
    p_bt.add_argument("--daily-messages", action="store_true", help="Send one WhatsApp message per trading day P&L, then total period P&L")
    p_bt.add_argument("--json", action="store_true")

    p_pap = sub.add_parser("paper", help="Paper trading ledger commands")
    pap_sub = p_pap.add_subparsers(dest="paper_cmd", required=True)
    p_ps = pap_sub.add_parser("status", help="Show paper trading status")
    p_ps.add_argument("--date", help="IST date YYYY-MM-DD")
    p_ps.add_argument("--config", default="trader/config.json")
    p_ps.add_argument("--json", action="store_true")

    p_pe = pap_sub.add_parser("enter", help="Record a paper option trade")
    p_pe.add_argument("--contract", required=True)
    p_pe.add_argument("--direction", required=True, choices=["CALL", "PUT"])
    p_pe.add_argument("--entry", required=True, type=float)
    p_pe.add_argument("--stop", required=True, type=float)
    p_pe.add_argument("--target", required=True, type=float)
    p_pe.add_argument("--lots", type=int, default=1)
    p_pe.add_argument("--date")
    p_pe.add_argument("--time")
    p_pe.add_argument("--config", default="trader/config.json")
    p_pe.add_argument("--json", action="store_true")

    p_px = pap_sub.add_parser("exit", help="Close an open paper trade")
    p_px.add_argument("--id", help="Trade ID (defaults to open trade)")
    p_px.add_argument("--price", required=True, type=float)
    p_px.add_argument("--reason", default="MANUAL_EXIT")
    p_px.add_argument("--time")
    p_px.add_argument("--config", default="trader/config.json")
    p_px.add_argument("--json", action="store_true")

    p_ck = sub.add_parser("clock", help="Show IST clock, NSE session status, and expiries")
    p_ck.add_argument("--now")
    p_ck.add_argument("--json", action="store_true")

    p_mon = sub.add_parser("monitor", help="Fast live option-chain check for any OPEN paper trade")
    p_mon.add_argument("--config", default="trader/config.json")
    p_mon.add_argument("--option-chain", help="Path to option chain snapshot")
    p_mon.add_argument("--notify-on-signal", action="store_true", help="Notify WhatsApp on milestone/SL/Target exit")
    p_mon.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "clock":
        now_utc = parse_now_ist(args.now) if args.now else utc_now()
        now_ist = to_ist(now_utc)
        st = market_status(now_utc)
        st["next_weekly_expiry"] = next_weekly_expiry(now_ist.date()).isoformat()
        st["next_monthly_expiry"] = next_monthly_expiry(now_ist.date()).isoformat()
        if args.json:
            print(json.dumps(st, indent=2))
        else:
            print(f"NSE {'OPEN' if st['open'] else 'CLOSED'} ({st['now_ist']} IST, {st['weekday']}) - {st['reason']}")
            print(f"Next Open: {st.get('next_open')} | Weekly Expiry (Tue): {st['next_weekly_expiry']} | Monthly: {st['next_monthly_expiry']}")
        return 0

    cfg = load_config(getattr(args, "config", "trader/config.json"))
    if getattr(args, "daily_target", None) is not None:
        cfg["daily_profit_target_inr"] = float(args.daily_target)

    if args.cmd == "analyze":
        now_utc = parse_now_ist(args.now) if args.now else utc_now()
        now_ist = to_ist(now_utc)
        cfg = apply_instrument_config(cfg, now_ist.date())
        bundle = load_nifty_bundle(
            now_utc=now_utc,
            offline_path=args.offline,
            symbol=cfg.get("symbol", "^NSEI"),
            volume_proxy_symbol=cfg.get("volume_proxy_symbol"),
        )
        weekly_exp = next_weekly_expiry(now_ist.date(), weekday=int(cfg.get("expiry_weekday", 1)))
        oc_data = analyze_option_chain(
            bundle["spot_price"],
            target_expiry=weekly_exp,
            option_chain_path=args.option_chain,
            now_ist=now_ist,
            risk_free_rate=float(cfg.get("risk_free_rate", 0.065)),
            underlying_scrip=int(cfg.get("dhan_underlying_scrip", 13)),
            underlying_seg=cfg.get("dhan_underlying_seg", "IDX_I"),
        )
        closed_tr, cur_ltp = (None, None)
        milestone_hit = None
        closed_spot, spot_open = (None, False)
        if args.auto_paper:
            closed_tr, cur_ltp = monitor_open_paper_trade(oc_data, now_ist, cfg)
            if not closed_tr and cur_ltp is not None:
                milestone_hit = check_paper_option_milestones(
                    oc_data,
                    now_ist,
                    step_pts=float(cfg.get("milestone_step_pts", 5.0)),
                    trail_lock_pts=cfg.get("trail_lock_pts"),
                    trail_gap_pts=cfg.get("trail_gap_pts"),
                )
            if not closed_tr and cur_ltp is None:
                closed_spot, spot_open = monitor_spot_watch(bundle, now_ist, cfg)
        res = evaluate_signal(bundle, oc_data, now_utc, cfg, allow_closed=args.allow_closed)
        if closed_tr:
            res["auto_paper_exit"] = closed_tr
        if milestone_hit:
            res["auto_paper_milestone"] = milestone_hit
        if closed_spot:
            res["auto_spot_exit"] = closed_spot
        if args.auto_paper and not closed_tr and cur_ltp is None and not closed_spot and not spot_open and res["signal"] in ("BUY CALL", "BUY PUT"):
            tp = res.get("trade_plan") or {}
            if tp.get("entry_ref") is not None and tp.get("stop_loss") is not None and tp.get("target") is not None:
                try:
                    entered_tr = enter_paper_trade(
                        tp["contract"],
                        res["candidate_direction"],
                        tp["entry_ref"],
                        tp["stop_loss"],
                        tp["target"],
                        lots=tp.get("lots", 1),
                        lot_size=tp.get("lot_size", int(cfg.get("lot_size", 65))),
                        date_str=now_ist.date().isoformat(),
                        time_ist=now_ist.strftime("%Y-%m-%d %H:%M"),
                        config=cfg,
                    )
                    res["auto_paper_entry"] = entered_tr
                except PaperError as e:
                    res["auto_paper_error"] = str(e)
            elif tp.get("spot_entry") is not None:
                ok_sw, sw_reason = can_enter_spot_watch(now_ist, cfg)
                if ok_sw:
                    res["auto_spot_entry"] = enter_spot_watch(res, now_ist)
                else:
                    res["auto_spot_error"] = sw_reason
        if args.write:
            write_json("trader/nifty_signal.json", res)
            if res.get("trade_plan") and res["signal"] in ("BUY CALL", "BUY PUT"):
                tp = res["trade_plan"]
                plan_out = {
                    "market": "NSE",
                    "currency": "INR",
                    "symbol": tp["contract"],
                    "direction": res["candidate_direction"],
                    "side": "buy",
                    "date": now_ist.date().isoformat(),
                    "entry": tp["entry_ref"] or tp["spot_entry"],
                    "stop": tp["stop_loss"] or tp["spot_stop_loss"],
                    "target": tp["target"] or tp["spot_target"],
                    "reward_risk": tp["reward_risk"],
                    "lot_size": tp["lot_size"],
                    "lots": tp["lots"],
                    "flat_by": cfg.get("flat_by", "15:15"),
                    "setup": "smc_ema_nifty_options",
                }
                write_json("trader/plan.json", plan_out)
        if args.notify_whatsapp or args.notify_on_signal:
            if closed_tr:
                wp_res = send_whatsapp(format_whatsapp_paper_exit(closed_tr))
                res["whatsapp_status"] = wp_res
            elif milestone_hit:
                wp_res = send_whatsapp(format_whatsapp_paper_milestone(milestone_hit))
                res["whatsapp_status"] = wp_res
            elif closed_spot:
                wp_res = send_whatsapp(format_whatsapp_bt_exit(closed_spot, lot_size=int(cfg.get("lot_size", 65))))
                res["whatsapp_status"] = wp_res
            elif args.notify_whatsapp or (args.notify_on_signal and res["signal"] in ("BUY CALL", "BUY PUT")):
                wp_res = send_whatsapp(format_whatsapp_signal(res))
                res["whatsapp_status"] = wp_res
        if args.json:
            print(json.dumps(res, indent=2, default=str))
        else:
            print(format_report(res, cfg))
            if closed_tr:
                print(f"Auto-Paper EXIT ({closed_tr['exit_reason']}): {closed_tr['contract']} @ ₹{closed_tr['exit_price']}")
            if milestone_hit:
                print(
                    f"Auto-Paper PART {milestone_hit['part_index']} HIT (+{milestone_hit['milestone_pts']} pts): "
                    f"{milestone_hit['trade']['contract']} @ ₹{milestone_hit['current_ltp']}"
                )
            if closed_spot:
                print(f"Auto-Spot EXIT ({closed_spot['exit_reason']}): {closed_spot['contract']} @ Spot {closed_spot['spot_exit']}")
            if res.get("auto_paper_entry"):
                en = res["auto_paper_entry"]
                print(f"Auto-Paper ENTRY: {en['contract']} @ ₹{en['entry_price']} | SL ₹{en['stop_loss']} | Target ₹{en['target']}")
            if res.get("auto_spot_entry"):
                en = res["auto_spot_entry"]
                print(f"Auto-Spot ENTRY: {en['contract']} @ Spot {en['spot_entry']} | SL {en['spot_sl']} | Target {en['spot_target']}")
            if res.get("whatsapp_status"):
                wp_res = res["whatsapp_status"]
                print(f"WhatsApp: {'SENT to ' + str(wp_res.get('recipient')) if wp_res.get('ok') else 'FAILED - ' + str(wp_res.get('error'))}")
        return 0

    if args.cmd == "backtest":
        import time as _time
        now_utc = parse_now_ist(args.now) if args.now else utc_now()
        bundle = load_nifty_bundle(now_utc=now_utc, offline_path=args.offline)
        s_date = _parse_date_arg(args.start_date)
        e_date = _parse_date_arg(args.end_date)
        bt = run_historical_backtest(
            bundle["bars_5m"],
            bundle["bars_15m"],
            bundle["bars_1h"],
            bars_1d=bundle["bars_1d"],
            bees_5m=bundle["bees_5m"],
            config=cfg,
            delta_proxy=args.delta_proxy,
            min_rr=float(cfg.get("min_reward_risk", 3.0)),
            days=args.days,
            start_date=s_date,
            end_date=e_date,
        )
        bt["data_source"] = bundle["source"]
        bt["quote_timestamp_ist"] = bundle["quote_timestamp_ist"]

        if args.from_time or args.to_time:
            t_from = args.from_time or "09:15"
            t_to = args.to_time or "15:30"
            filtered = [
                t for t in (bt.get("trades") or [])
                if t_from <= t["entry_time"][11:16] <= t_to
            ]
            bt["window"] = f"{t_from}-{t_to} IST"
            bt["trades"] = filtered
            bt["recent_trades"] = filtered
            bt["total_trades"] = len(filtered)
            bt["wins"] = sum(1 for t in filtered if t["spot_points"] > 0)
            bt["losses"] = sum(1 for t in filtered if t["spot_points"] <= 0)
            bt["targets_hit"] = sum(1 for t in filtered if t["exit_reason"] == "TARGET")
            bt["stops_hit"] = sum(1 for t in filtered if t["exit_reason"] == "STOP_LOSS")
            bt["win_rate_pct"] = round(100.0 * bt["wins"] / len(filtered), 1) if filtered else 0.0
            bt["total_spot_points"] = round(sum(t["spot_points"] for t in filtered), 2)
            bt["estimated_pnl_inr"] = round(sum(t["est_pnl_inr"] for t in filtered), 2)

        if args.notify_whatsapp:
            if args.daily_messages:
                events = []
                all_trades = bt.get("trades") or []
                by_day = {d: [] for d in (bt.get("session_dates") or [])}
                for t in all_trades:
                    by_day.setdefault(t["date"], []).append(t)
                for d_str in sorted(by_day):
                    r_day = send_whatsapp(format_whatsapp_daily_pnl(d_str, by_day[d_str], cfg))
                    events.append({"event": "DAILY_PNL", "time": d_str, "result": r_day})
                    _time.sleep(0.5)
                s_lbl = s_date or (bt.get("session_dates") or [""])[0]
                e_lbl = e_date or (bt.get("session_dates") or [""])[-1]
                r_mon = send_whatsapp(format_whatsapp_monthly_total(bt, s_lbl, e_lbl))
                events.append({"event": "MONTHLY_TOTAL", "time": f"{s_lbl}..{e_lbl}", "result": r_mon})
                bt["whatsapp_events"] = events
                bt["whatsapp_status"] = events[-1]["result"]
            elif args.from_time or args.to_time or args.send_trades:
                events = []
                for t in (bt.get("trades") or []):
                    r_entry = send_whatsapp(format_whatsapp_bt_entry(t, lot_size=bt.get("lot_size", 65)))
                    events.append({"event": "ENTRY", "time": t["entry_time"], "result": r_entry})
                    _time.sleep(1.0)
                    if not args.to_time or t["exit_time"][11:16] <= args.to_time:
                        r_exit = send_whatsapp(
                            format_whatsapp_bt_exit(
                                t,
                                lot_size=bt.get("lot_size", 65),
                                delta_proxy=bt.get("delta_proxy", 0.50),
                            )
                        )
                        events.append({"event": t["exit_reason"], "time": t["exit_time"], "result": r_exit})
                        _time.sleep(1.0)
                if args.send_trades or not events:
                    r_sum = send_whatsapp(format_whatsapp_backtest(bt))
                    events.append({"event": "SUMMARY", "result": r_sum})
                bt["whatsapp_events"] = events
                bt["whatsapp_status"] = events[-1]["result"]
            else:
                bt["whatsapp_status"] = send_whatsapp(format_whatsapp_backtest(bt))
        if args.json:
            print(json.dumps(bt, indent=2))
        else:
            win_lbl = f" [{bt['window']}]" if bt.get("window") else ""
            print(f"NIFTY 50 Historical Backtest ({bt.get('sessions_tested', 0)} sessions{win_lbl}) | Source: {bt['data_source']}")
            print(
                f"Trades: {bt.get('total_trades', 0)} | Wins: {bt.get('wins', 0)} | Losses: {bt.get('losses', 0)} | "
                f"Win Rate: {bt.get('win_rate_pct', 0)}% | Targets: {bt.get('targets_hit', 0)} | Stops: {bt.get('stops_hit', 0)}"
            )
            print(f"Spot Points: {bt.get('total_spot_points', 0):+.2f} pts | Est. Total P&L (1 lot={bt.get('lot_size')}, delta={bt.get('delta_proxy')}): {format_inr(bt.get('estimated_pnl_inr', 0))} (Target ₹{cfg.get('target_per_trade_inr', 1000):.0f} / SL ₹{cfg.get('max_loss_per_trade_inr', 300):.0f} / Max {cfg.get('max_trades_per_day', 2)} trades/day)")
            if args.daily_messages or args.start_date or args.end_date:
                all_trades = bt.get("trades") or []
                by_day = {d: [] for d in (bt.get("session_dates") or [])}
                for t in all_trades:
                    by_day.setdefault(t["date"], []).append(t)
                for d_str in sorted(by_day):
                    trs = by_day[d_str]
                    d_pts = round(sum(x["spot_points"] for x in trs), 2)
                    d_pnl = round(sum(x["est_pnl_inr"] for x in trs), 2)
                    print(f"  Day {d_str}: Trades {len(trs)} | Spot {d_pts:+.2f} pts | Day P&L {format_inr(d_pnl)}")
                    for t in trs:
                        opt_lbl = "CE" if t["direction"] == "CALL" else "PE"
                        print(f"    -> {t['entry_time'][11:16]} BUY {opt_lbl}: Entry {t['spot_entry']} SL {t['spot_sl']} TGT {t['spot_target']} -> {t['exit_reason']} @ {t['spot_exit']} ({t['exit_time'][11:16]}, {t['spot_points']:+.2f} pts / {format_inr(t['est_pnl_inr'])})")
            else:
                for t in (bt.get("recent_trades") or [])[-10:]:
                    opt_lbl = "CE" if t["direction"] == "CALL" else "PE"
                    print(
                        f"  Trade {t['entry_time']} BUY {opt_lbl} ({t['direction']}): Entry {t['spot_entry']} | SL {t['spot_sl']} | "
                        f"Target {t['spot_target']} (1:{t['rr']}) -> {t['exit_reason']} @ {t['spot_exit']} ({t['exit_time']}) | "
                        f"Spot {t['spot_points']:+.2f} pts"
                    )
            print(f"Note: {bt.get('note')}")
            if args.notify_whatsapp:
                if bt.get("whatsapp_events"):
                    for ev in bt["whatsapp_events"]:
                        r = ev["result"]
                        print(f"WhatsApp [{ev['event']} @ {ev.get('time', '')}]: {'SENT to ' + str(r.get('recipient')) if r.get('ok') else 'FAILED - ' + str(r.get('error'))}")
                else:
                    wp_res = bt["whatsapp_status"]
                    print(f"WhatsApp: {'SENT to ' + str(wp_res.get('recipient')) if wp_res.get('ok') else 'FAILED - ' + str(wp_res.get('error'))}")
        return 0

    if args.cmd == "monitor":
        now_ist = to_ist(utc_now())
        ledger = load_ledger(LEDGER_PATH)
        open_t = next((t for t in reversed(ledger.get("trades") or []) if t.get("status") == "OPEN"), None)
        if not open_t:
            print(json.dumps({"open": False}) if args.json else "No open paper trade.")
            return 0
        weekly_exp = next_weekly_expiry(now_ist.date())
        oc_data = analyze_option_chain(
            None,
            target_expiry=weekly_exp,
            option_chain_path=args.option_chain,
            now_ist=now_ist,
            risk_free_rate=float(cfg.get("risk_free_rate", 0.065)),
        )
        closed_tr, cur_ltp = monitor_open_paper_trade(oc_data, now_ist, cfg)
        milestone_hit = None
        if not closed_tr and cur_ltp is not None:
            milestone_hit = check_paper_option_milestones(
                oc_data,
                now_ist,
                step_pts=float(cfg.get("milestone_step_pts", 5.0)),
                trail_lock_pts=cfg.get("trail_lock_pts"),
                trail_gap_pts=cfg.get("trail_gap_pts"),
            )
        if args.notify_on_signal:
            if closed_tr:
                send_whatsapp(format_whatsapp_paper_exit(closed_tr))
            elif milestone_hit:
                send_whatsapp(format_whatsapp_paper_milestone(milestone_hit))
        if args.json:
            print(json.dumps({"open": closed_tr is None, "ltp": cur_ltp, "exit": closed_tr, "milestone": milestone_hit}, indent=2, default=str))
        elif closed_tr:
            print(f"Auto-Paper EXIT ({closed_tr['exit_reason']}): {closed_tr['contract']} @ ₹{closed_tr['exit_price']}")
        elif milestone_hit:
            print(f"Auto-Paper PART {milestone_hit['part_index']} HIT (+{milestone_hit['milestone_pts']} pts): {open_t['contract']} @ ₹{milestone_hit['current_ltp']}")
        else:
            print(f"Monitor OPEN {open_t['contract']}: LTP ₹{cur_ltp} | Entry ₹{open_t['entry_price']} | SL ₹{open_t['stop_loss']} | Target ₹{open_t['target']}")
        return 0

    if args.cmd == "paper":
        ledger = load_ledger(LEDGER_PATH)
        if args.paper_cmd == "status":
            d_str = args.date or to_ist(utc_now()).date().isoformat()
            summ = daily_summary(ledger, d_str, config=cfg)
            total_pnl = round(sum(float(t.get("pnl_inr") or 0.0) for t in ledger["trades"] if t.get("status") == "CLOSED"), 2)
            out = {"today": summ, "all_time_closed_trades": sum(1 for t in ledger["trades"] if t["status"] == "CLOSED"), "all_time_pnl_inr": total_pnl}
            if args.json:
                print(json.dumps(out, indent=2))
            else:
                print(
                    f"Paper Ledger ({d_str}): Trades {summ['trades_count']}/{summ['max_trades_per_day']} | "
                    f"Today P&L {format_inr(summ['realized_pnl_inr'])} / Target {format_inr(summ['daily_profit_target_inr'])} | "
                    f"All-Time P&L {format_inr(total_pnl)}"
                )
            return 0
        if args.paper_cmd == "enter":
            try:
                tr = enter_paper_trade(
                    args.contract, args.direction, args.entry, args.stop, args.target,
                    lots=args.lots, lot_size=int(cfg.get("lot_size", 65)),
                    date_str=args.date, time_ist=args.time, config=cfg,
                )
                print(json.dumps(tr, indent=2) if args.json else f"PAPER ENTERED {tr['id']}: {tr['contract']} x {tr['qty']} @ ₹{tr['entry_price']} SL ₹{tr['stop_loss']} TGT ₹{tr['target']} (Max Loss {format_inr(tr['max_planned_loss_inr'])})")
                return 0
            except PaperError as e:
                print(f"BLOCKED: {e}", file=sys.stderr)
                return 1
        if args.paper_cmd == "exit":
            try:
                tr = exit_paper_trade(args.id, args.price, reason=args.reason, time_ist=args.time)
                print(json.dumps(tr, indent=2) if args.json else f"PAPER EXITED {tr['id']}: {tr['contract']} @ ₹{tr['exit_price']} ({tr['exit_reason']}) | P&L {format_inr(tr['pnl_inr'])}")
                return 0
            except PaperError as e:
                print(f"ERROR: {e}", file=sys.stderr)
                return 1

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except MarketDataError as e:
        print(f"DATA ERROR: {e}", file=sys.stderr)
        sys.exit(1)
