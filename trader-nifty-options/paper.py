#!/usr/bin/env python3
"""Paper trading ledger and 60-day historical backtester for NIFTY 50 options."""

import datetime

from indicators import analyze_timeframe_indicators, support_resistance
from nse_core import (
    format_inr,
    load_config,
    read_json,
    to_ist,
    utc_now,
    write_json,
)
from smc import analyze_smc

LEDGER_PATH = "trader/paper_ledger.json"


class PaperError(Exception):
    pass


def load_ledger(path=LEDGER_PATH):
    data = read_json(path, default=None)
    if not data:
        return {"paper_only": True, "trades": []}
    data.setdefault("trades", [])
    return data


def resolve_effective_config(config=None, date_str=None):
    """Merge any date-specific daily_overrides (e.g. max_trades_per_day) into config."""
    base = dict(config or load_config())
    if date_str:
        ov = (base.get("daily_overrides") or {}).get(date_str)
        if isinstance(ov, dict):
            base.update(ov)
    return base


def daily_summary(ledger, date_str, config=None):
    cfg = resolve_effective_config(config, date_str)
    day_trades = [t for t in ledger.get("trades", []) if t.get("date") == date_str]
    closed = [t for t in day_trades if t.get("status") == "CLOSED"]
    open_trades = [t for t in day_trades if t.get("status") == "OPEN"]
    realized_pnl = round(sum(float(t.get("pnl_inr") or 0.0) for t in closed), 2)
    target = float(cfg.get("daily_profit_target_inr", 1000))
    max_loss = float(cfg.get("max_daily_loss_inr", 1000))
    max_trades = int(cfg.get("max_trades_per_day", 2))
    return {
        "date": date_str,
        "trades_count": len(day_trades),
        "open_count": len(open_trades),
        "closed_count": len(closed),
        "max_trades_per_day": max_trades,
        "realized_pnl_inr": realized_pnl,
        "daily_profit_target_inr": target,
        "max_daily_loss_inr": max_loss,
        "target_reached": realized_pnl >= target,
        "loss_limit_reached": realized_pnl <= -max_loss,
        "trade_limit_reached": len(day_trades) >= max_trades,
        "day_trades": day_trades,
    }


def can_take_new_trade(ledger, date_str, config=None):
    summ = daily_summary(ledger, date_str, config=config)
    if summ["target_reached"]:
        return False, (
            f"Daily profit target reached ({format_inr(summ['realized_pnl_inr'])} >= "
            f"{format_inr(summ['daily_profit_target_inr'])}); stop trading for {date_str}."
        )
    if summ["loss_limit_reached"]:
        return False, (
            f"Daily loss limit reached ({format_inr(summ['realized_pnl_inr'])} <= "
            f"-{format_inr(summ['max_daily_loss_inr'])}); stop trading for {date_str}."
        )
    if summ["trade_limit_reached"]:
        return False, (
            f"Max trades per day reached ({summ['trades_count']}/{summ['max_trades_per_day']}) for {date_str}."
        )
    if summ["open_count"] > 0:
        return False, f"An open paper trade already exists for {date_str}; close it before opening another."
    return True, "OK"


def enter_paper_trade(
    contract,
    direction,
    entry_price,
    stop_loss,
    target,
    lots,
    lot_size,
    date_str=None,
    time_ist=None,
    ledger_path=LEDGER_PATH,
    config=None,
):
    now_ist = to_ist(utc_now())
    if not date_str:
        date_str = now_ist.date().isoformat()
    if not time_ist:
        time_ist = now_ist.strftime("%Y-%m-%d %H:%M")
    cfg = resolve_effective_config(config, date_str)

    if not cfg.get("paper", True) or cfg.get("allow_live_execution", False):
        raise PaperError("Safety block: paper mode must stay enabled; automatic live execution is prohibited.")

    ledger = load_ledger(ledger_path)
    ok, reason = can_take_new_trade(ledger, date_str, config=cfg)
    if not ok:
        raise PaperError(reason)

    entry_price = float(entry_price)
    stop_loss = float(stop_loss)
    target = float(target)
    if stop_loss <= 0 or entry_price <= 0 or target <= 0:
        raise PaperError("Entry, stop loss, and target must be positive prices.")
    if stop_loss >= entry_price:
        raise PaperError("For buying CALL/PUT options, stop loss must be strictly below entry premium.")
    if target <= entry_price:
        raise PaperError("For buying CALL/PUT options, target must be strictly above entry premium.")

    risk_per_unit = entry_price - stop_loss
    reward_per_unit = target - entry_price
    rr = reward_per_unit / risk_per_unit
    min_rr = float(cfg.get("min_reward_risk", 3.0))
    if rr + 1e-9 < min_rr:
        raise PaperError(f"Reward:Risk {rr:.2f} is below required minimum 1:{min_rr:.1f}.")

    qty = int(lots) * int(lot_size)
    max_planned_loss = round(risk_per_unit * qty, 2)
    est_profit = round(reward_per_unit * qty, 2)
    max_trade_loss_cfg = float(cfg.get("max_loss_per_trade_inr", 500))
    if max_planned_loss > max_trade_loss_cfg + 0.01:
        raise PaperError(
            f"Max planned loss {format_inr(max_planned_loss)} exceeds configured limit {format_inr(max_trade_loss_cfg)}."
        )

    trade_id = f"PAPER-{date_str.replace('-', '')}-{len(ledger['trades']) + 1:03d}"
    trade = {
        "id": trade_id,
        "date": date_str,
        "entry_time_ist": time_ist,
        "contract": contract,
        "direction": direction,
        "lots": int(lots),
        "lot_size": int(lot_size),
        "qty": qty,
        "entry_price": round(entry_price, 2),
        "stop_loss": round(stop_loss, 2),
        "target": round(target, 2),
        "reward_risk": round(rr, 2),
        "max_planned_loss_inr": max_planned_loss,
        "estimated_profit_inr": est_profit,
        "status": "OPEN",
        "exit_price": None,
        "exit_time_ist": None,
        "exit_reason": None,
        "pnl_inr": 0.0,
    }
    ledger["trades"].append(trade)
    write_json(ledger_path, ledger)
    return trade


def exit_paper_trade(
    trade_id,
    exit_price,
    reason="MANUAL_EXIT",
    time_ist=None,
    ledger_path=LEDGER_PATH,
):
    ledger = load_ledger(ledger_path)
    target_trade = None
    for t in ledger["trades"]:
        if (trade_id and t["id"] == trade_id) or (not trade_id and t["status"] == "OPEN"):
            target_trade = t
            if trade_id:
                break
    if not target_trade:
        raise PaperError(f"No matching open paper trade found ({trade_id or 'latest open'}).")
    if target_trade["status"] != "OPEN":
        raise PaperError(f"Trade {target_trade['id']} is already {target_trade['status']}.")

    exit_price = float(exit_price)
    if not time_ist:
        time_ist = to_ist(utc_now()).strftime("%Y-%m-%d %H:%M")

    pnl_inr = round((exit_price - target_trade["entry_price"]) * target_trade["qty"], 2)
    target_trade["status"] = "CLOSED"
    target_trade["exit_price"] = round(exit_price, 2)
    target_trade["exit_time_ist"] = time_ist
    target_trade["exit_reason"] = reason
    target_trade["pnl_inr"] = pnl_inr
    write_json(ledger_path, ledger)
    return target_trade


def run_historical_backtest(
    bars_5m,
    bars_15m,
    bars_1h,
    bars_1d=None,
    bees_5m=None,
    config=None,
    delta_proxy=0.50,
    min_rr=3.0,
    days=60,
    start_date=None,
    end_date=None,
):
    """Replay SMC + EMA 5/26 + RSI + S&R rules across historical 5m/15m sessions.

    Note: Because historical NSE intraday option-chain ticks are unavailable on
    free feeds, option P&L is approximated conservatively from spot points using
    an ATM delta proxy (default 0.50) x lot_size, clearly labeled as a proxy.
    """
    cfg = config or load_config()
    lot_size = int(cfg.get("lot_size", 65))
    max_trades_day = int(cfg.get("max_trades_per_day", 2))
    daily_target_inr = float(cfg.get("daily_profit_target_inr", 1000))
    target_trade_inr = float(cfg.get("target_per_trade_inr") or daily_target_inr)
    max_loss_trade_inr = float(cfg.get("max_loss_per_trade_inr", 300))
    daily_loss_inr = float(cfg.get("max_daily_loss_inr", max_loss_trade_inr * max_trades_day))
    start_hhmm = cfg.get("no_entries_before", "09:30")
    end_hhmm = cfg.get("no_entries_after", "15:00")
    flat_hhmm = cfg.get("flat_by", "15:15")

    if not bars_5m or not bars_15m:
        return {"available": False, "reason": "Insufficient historical 5m/15m bars for backtest."}

    by_date_5m = {}
    for b in bars_5m:
        by_date_5m.setdefault(b["ist_date"], []).append(b)
    dates = sorted(by_date_5m.keys())
    if start_date or end_date:
        dates = [
            d for d in dates
            if (not start_date or d >= start_date) and (not end_date or d <= end_date)
        ]
    elif days and len(dates) > days:
        dates = dates[-days:]

    bees_by_ts = {b["ts"]: b for b in (bees_5m or [])}
    trades = []
    tested_dates = []
    sessions_tested = 0

    for d_idx, d_str in enumerate(dates):
        day_5m = by_date_5m[d_str]
        if len(day_5m) < 20:
            continue
        sessions_tested += 1
        tested_dates.append(d_str)

        # Build prior context up to each bar without lookahead
        hist_15m_base = [b for b in bars_15m if b["ist_date"] < d_str]
        hist_1h_base = [b for b in (bars_1h or []) if b["ist_date"] < d_str]
        day_15m = [b for b in bars_15m if b["ist_date"] == d_str]
        day_1h = [b for b in (bars_1h or []) if b["ist_date"] == d_str]

        sr = support_resistance(
            [b for b in bars_5m if b["ist_date"] <= d_str],
            hist_15m_base + day_15m,
            bars_1d=[b for b in (bars_1d or []) if b["ist_date"] <= d_str],
            current_price=day_5m[0]["open"],
        )
        pdh, pdl = sr.get("pdh"), sr.get("pdl")

        day_trade_count = 0
        day_pnl_inr = 0.0
        active_trade = None
        sl_cooldown_bars = 1 if int(cfg.get("sl_cooldown_min", 0) or 0) > 0 else 0
        cool_left = 0
        last_5m_prefix = [b for b in bars_5m if b["ist_date"] < d_str][-120:]

        for i, b in enumerate(day_5m):
            hhmm = b["ist_str"][11:16]

            # Manage open trade first
            if active_trade is not None:
                hit_exit = None
                if active_trade["direction"] == "CALL":
                    if b["low"] <= active_trade["spot_sl"]:
                        reason = "TRAIL_SL" if active_trade["spot_sl"] >= active_trade["spot_entry"] else "STOP_LOSS"
                        hit_exit = (active_trade["spot_sl"], reason)
                    elif b["high"] >= active_trade["spot_target"]:
                        hit_exit = (active_trade["spot_target"], "TARGET")
                else:
                    if b["high"] >= active_trade["spot_sl"]:
                        reason = "TRAIL_SL" if active_trade["spot_sl"] <= active_trade["spot_entry"] else "STOP_LOSS"
                        hit_exit = (active_trade["spot_sl"], reason)
                    elif b["low"] <= active_trade["spot_target"]:
                        hit_exit = (active_trade["spot_target"], "TARGET")

                if not hit_exit and hhmm >= flat_hhmm:
                    hit_exit = (b["close"], "FLAT_BY_EOD")

                if hit_exit:
                    exit_spot, reason = hit_exit
                    spot_diff = (
                        exit_spot - active_trade["spot_entry"]
                        if active_trade["direction"] == "CALL"
                        else active_trade["spot_entry"] - exit_spot
                    )
                    est_inr = round(spot_diff * delta_proxy * lot_size, 2)
                    active_trade["exit_time"] = b["ist_str"]
                    active_trade["spot_exit"] = round(exit_spot, 2)
                    active_trade["exit_reason"] = reason
                    active_trade["spot_points"] = round(spot_diff, 2)
                    active_trade["est_pnl_inr"] = est_inr
                    trades.append(active_trade)
                    day_pnl_inr += est_inr
                    active_trade = None
                    if reason == "STOP_LOSS" and sl_cooldown_bars > 0:
                        cool_left = sl_cooldown_bars
                else:
                    # Two-stage scalping trail: lock trail_lock_pts at +milestone_step_pts, then trail by trail_gap_pts
                    step_opt = float(cfg.get("milestone_step_pts", 5.0))
                    lock_opt_base = float(cfg.get("trail_lock_pts", 2.5))
                    gap_opt = float(cfg.get("trail_gap_pts", 8.0))
                    fav_opt = (
                        (b["high"] - active_trade["spot_entry"])
                        if active_trade["direction"] == "CALL"
                        else (active_trade["spot_entry"] - b["low"])
                    ) * delta_proxy
                    if fav_opt >= step_opt and delta_proxy > 0:
                        parts_k = int(fav_opt // step_opt)
                        lock_opt = max(lock_opt_base, parts_k * step_opt - gap_opt)
                        lock_spot = lock_opt / delta_proxy
                        if active_trade["direction"] == "CALL":
                            active_trade["spot_sl"] = round(
                                max(active_trade["spot_sl"], active_trade["spot_entry"] + lock_spot), 2
                            )
                        else:
                            active_trade["spot_sl"] = round(
                                min(active_trade["spot_sl"], active_trade["spot_entry"] - lock_spot), 2
                            )
                continue

            if cool_left > 0:
                cool_left -= 1
                continue
            if day_trade_count >= max_trades_day:
                break
            if day_pnl_inr >= daily_target_inr or day_pnl_inr <= -daily_loss_inr:
                break
            if not (start_hhmm <= hhmm <= end_hhmm):
                continue

            # Assemble causal slices up to bar i
            cur_ts = b["ts"]
            cur_5m = last_5m_prefix + day_5m[: i + 1]
            cur_15m = (hist_15m_base[-80:] + [x for x in day_15m if x["ts"] <= cur_ts - 600])
            cur_1h = (hist_1h_base[-60:] + [x for x in day_1h if x["ts"] <= cur_ts - 3300])
            if len(cur_5m) < 30 or len(cur_15m) < 28:
                continue

            cur_bees = [bees_by_ts[x["ts"]] for x in cur_5m if x["ts"] in bees_by_ts]
            ind_5m = analyze_timeframe_indicators(cur_5m, volume_bars=cur_bees if cur_bees else None)
            ind_15m = analyze_timeframe_indicators(cur_15m)
            smc_5m = analyze_smc(cur_5m[-80:], pdh=pdh, pdl=pdl, min_fvg_pts=4.0)
            smc_15m = analyze_smc(cur_15m[-80:], pdh=pdh, pdl=pdl, min_fvg_pts=6.0)

            htf_bull = ind_15m["ema_bias"].startswith("BULLISH") and smc_15m["trend"] == "BULLISH"
            htf_bear = ind_15m["ema_bias"].startswith("BEARISH") and smc_15m["trend"] == "BEARISH"
            if cur_1h and len(cur_1h) >= 20:
                ind_1h = analyze_timeframe_indicators(cur_1h)
                if ind_1h["ema5"] and ind_1h["ema26"]:
                    if ind_1h["ema5"] < ind_1h["ema26"]:
                        htf_bull = False
                    if ind_1h["ema5"] > ind_1h["ema26"]:
                        htf_bear = False

            rsi5 = ind_5m.get("rsi14") or 50.0
            atr5 = ind_5m.get("atr14") or 15.0
            ema5 = ind_5m.get("ema5") or b["close"]
            max_ema5_chase = float(cfg.get("max_ema5_chase_pts", 12.0))
            max_spot_sl = round(max_loss_trade_inr / (delta_proxy * lot_size), 2) if (delta_proxy * lot_size) > 0 else 12.0
            sl_dist = min(max(round(atr5 * 1.1, 2), 6.0), max_spot_sl)
            tgt_by_inr = round(target_trade_inr / (delta_proxy * lot_size), 2) if (delta_proxy * lot_size) > 0 else sl_dist * min_rr
            tgt_dist = max(round(sl_dist * min_rr, 2), tgt_by_inr)
            trade_rr = round(tgt_dist / sl_dist, 2) if sl_dist > 0 else min_rr
            rng5 = max(b["high"] - b["low"], 0.01)
            upper_wick_pct = (b["high"] - max(b["open"], b["close"])) / rng5
            lower_wick_pct = (min(b["open"], b["close"]) - b["low"]) / rng5
            c5_bull = b["close"] > b["open"] and upper_wick_pct <= 0.65
            c5_bear = b["close"] < b["open"] and lower_wick_pct <= 0.65
            vol_r = ind_5m.get("volume_ratio")
            vol_ok = vol_r is None or vol_r >= 0.35

            direction = None
            if cfg.get("scalp_50pct_mode", False):
                if c5_bull and vol_ok and ind_5m["ema_bias"] == "BULLISH" and 50.0 <= rsi5 <= 78.0 and (b["close"] - ema5) <= max_ema5_chase:
                    direction = "CALL"
                elif c5_bear and vol_ok and ind_5m["ema_bias"] == "BEARISH" and 22.0 <= rsi5 < 50.0 and (ema5 - b["close"]) <= max_ema5_chase:
                    direction = "PUT"
            elif (
                htf_bull
                and upper_wick_pct <= 0.70
                and vol_ok
                and ind_5m["ema_bias"] == "BULLISH"
                and 52.0 <= rsi5 <= 72.0
                and (b["close"] - ema5) <= max_ema5_chase
                and (smc_5m["trend"] == "BULLISH" or smc_5m["in_bullish_ob"] or smc_5m["in_bullish_fvg"])
            ):
                direction = "CALL"
            elif (
                htf_bear
                and lower_wick_pct <= 0.70
                and vol_ok
                and ind_5m["ema_bias"] == "BEARISH"
                and 28.0 <= rsi5 <= 48.0
                and (ema5 - b["close"]) <= max_ema5_chase
                and (smc_5m["trend"] == "BEARISH" or smc_5m["in_bearish_ob"] or smc_5m["in_bearish_fvg"])
            ):
                direction = "PUT"

            if not direction:
                continue

            entry_spot = b["close"]
            if direction == "CALL":
                sl_spot = round(entry_spot - sl_dist, 2)
                tgt_spot = round(entry_spot + tgt_dist, 2)
            else:
                sl_spot = round(entry_spot + sl_dist, 2)
                tgt_spot = round(entry_spot - tgt_dist, 2)

            day_trade_count += 1
            active_trade = {
                "date": d_str,
                "entry_time": b["ist_str"],
                "direction": direction,
                "spot_entry": round(entry_spot, 2),
                "spot_sl": sl_spot,
                "spot_target": tgt_spot,
                "rr": trade_rr,
            }

        # Force close if still active at end of day slice
        if active_trade is not None:
            last_b = day_5m[-1]
            spot_diff = (
                last_b["close"] - active_trade["spot_entry"]
                if active_trade["direction"] == "CALL"
                else active_trade["spot_entry"] - last_b["close"]
            )
            est_inr = round(spot_diff * delta_proxy * lot_size, 2)
            active_trade["exit_time"] = last_b["ist_str"]
            active_trade["spot_exit"] = round(last_b["close"], 2)
            active_trade["exit_reason"] = "SESSION_END"
            active_trade["spot_points"] = round(spot_diff, 2)
            active_trade["est_pnl_inr"] = est_inr
            trades.append(active_trade)

    wins = [t for t in trades if t["est_pnl_inr"] > 0]
    losses = [t for t in trades if t["est_pnl_inr"] <= 0]
    targets_hit = sum(1 for t in trades if t["exit_reason"] == "TARGET")
    stops_hit = sum(1 for t in trades if t["exit_reason"] == "STOP_LOSS")
    total_inr = round(sum(t["est_pnl_inr"] for t in trades), 2)
    total_pts = round(sum(t["spot_points"] for t in trades), 2)

    return {
        "available": True,
        "sessions_tested": sessions_tested,
        "total_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round((len(wins) / len(trades)) * 100.0, 1) if trades else 0.0,
        "targets_hit": targets_hit,
        "stops_hit": stops_hit,
        "total_spot_points": total_pts,
        "estimated_pnl_inr": total_inr,
        "lot_size": lot_size,
        "delta_proxy": delta_proxy,
        "min_rr": min_rr,
        "note": (
            f"Historical backtest over {sessions_tested} NSE sessions using spot ^NSEI 5m/15m/1h bars; "
            f"option INR P&L approximated via {delta_proxy:.2f} delta x {lot_size} lot size (1 lot) "
            f"because historical intraday NSE option chain ticks are not in Yahoo data."
        ),
        "session_dates": tested_dates,
        "trades": trades,
        "recent_trades": trades[-10:],
    }
