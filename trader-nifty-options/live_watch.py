#!/usr/bin/env python3
"""Continuous NSE NIFTY 50 Intraday Watcher (09:15 AM to 03:15 PM IST).

Runs standalone in a terminal or via Windows Task Scheduler:
- Checks every 5 minutes (configurable via --interval) between 09:15 and 15:15 IST
- Uses live DhanHQ v2 Option Chain if configured in trader/dhan.json / env vars,
  or falls back cleanly to ^NSEI spot SL/Target monitoring
- Sends clean BUY CE / BUY PE Entry, SL Hit, Target Hit, and EOD WhatsApp alerts
  to all configured numbers in trader/whatsapp.json
- Strictly paper/notification mode only; never executes real broker orders
"""

import argparse
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from market_data import MarketDataError, load_nifty_bundle
from nifty_options import (
    can_enter_spot_watch,
    check_paper_option_milestones,
    enter_spot_watch,
    evaluate_signal,
    format_whatsapp_bt_exit,
    format_whatsapp_paper_exit,
    format_whatsapp_paper_milestone,
    format_whatsapp_signal,
    monitor_open_paper_trade,
    monitor_spot_watch,
)
from nse_core import apply_instrument_config, format_inr, load_config, next_weekly_expiry, to_ist, trading_day, utc_now
from option_chain import _get_dhan_credentials, analyze_option_chain
from paper import LEDGER_PATH, PaperError, daily_summary, enter_paper_trade, load_ledger, resolve_effective_config
from whatsapp_notify import send_whatsapp


def run_tick(cfg, dry_run=False, send_morning=False):
    """Run one watch cycle and return (status_label, should_continue)."""
    now_utc = utc_now()
    now_ist = to_ist(now_utc)
    cfg = apply_instrument_config(cfg, now_ist.date())
    cfg = resolve_effective_config(cfg, now_ist.date().isoformat())
    inst_label = cfg.get("instrument_label", "NIFTY 50")
    exp_wd = int(cfg.get("expiry_weekday", 1))
    hhmm = now_ist.strftime("%H:%M")
    is_td, td_reason = trading_day(now_ist.date())

    if not is_td:
        print(f"[{hhmm} IST] Market closed today ({td_reason}). Exiting watch.")
        return "HOLIDAY_OR_WEEKEND", False

    if hhmm < "09:15":
        print(f"[{hhmm} IST] Waiting for 09:15 AM {cfg.get('market', 'NSE')} open...")
        return "PRE_OPEN", True

    try:
        bundle = load_nifty_bundle(
            now_utc=now_utc,
            symbol=cfg.get("symbol", "^NSEI"),
            volume_proxy_symbol=cfg.get("volume_proxy_symbol"),
        )
    except MarketDataError as e:
        print(f"[{hhmm} IST] Market data temporary error: {e}")
        return "DATA_RETRY", True

    weekly_exp = next_weekly_expiry(now_ist.date(), weekday=exp_wd)
    oc_data = analyze_option_chain(
        bundle["spot_price"],
        target_expiry=weekly_exp,
        now_ist=now_ist,
        risk_free_rate=float(cfg.get("risk_free_rate", 0.065)),
        underlying_scrip=int(cfg.get("dhan_underlying_scrip", 13)),
        underlying_seg=cfg.get("dhan_underlying_seg", "IDX_I"),
    )

    if send_morning:
        cid, tok = _get_dhan_credentials()
        feed_note = f"Live DhanHQ {inst_label} CE/PE Feed ACTIVE" if (cid and tok and oc_data.get("available")) else "Yahoo Spot Mode (No active Dhan Data API feed)"
        msg = (
            f"🔔 *{inst_label} MARKET OPEN ({now_ist.strftime('%d %b %Y, %a')})*\n\n"
            f"Spot: {bundle['spot_price']:,.2f} | India VIX: {bundle['india_vix'] or 'N/A'}\n"
            f"Weekly Expiry ({cfg.get('expiry_label', 'Tue')}): {weekly_exp.isoformat()} | Lot Size: {cfg.get('lot_size')}\n"
            f"Option Feed: {feed_note}\n"
            f"Active Window: {cfg.get('no_entries_before', '10:00')} – {cfg.get('no_entries_after', '15:00')} IST\n"
            f"Rules: SL {format_inr(cfg.get('max_loss_per_trade_inr', 200))} | Target {format_inr(cfg.get('target_per_trade_inr', 800))} | Max {cfg.get('max_trades_per_day', 25)} Trades/Day"
        )
        print(f"[{hhmm} IST] Morning open briefing ({inst_label}) -> WhatsApp")
        if not dry_run:
            send_whatsapp(msg)

    # 1. Monitor any open position for SL, Target, 10-pt partial milestones, or 15:15 EOD exit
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
    closed_spot, spot_open = (None, False)
    if not closed_tr and cur_ltp is None:
        closed_spot, spot_open = monitor_spot_watch(bundle, now_ist, cfg)

    if closed_tr:
        print(f"[{hhmm} IST] Option EXIT ({closed_tr['exit_reason']}): {closed_tr['contract']} @ ₹{closed_tr['exit_price']}")
        if not dry_run:
            send_whatsapp(format_whatsapp_paper_exit(closed_tr))
    elif milestone_hit:
        print(
            f"[{hhmm} IST] Option PART {milestone_hit['part_index']} HIT (+{milestone_hit['milestone_pts']} pts): "
            f"{milestone_hit['trade']['contract']} @ ₹{milestone_hit['current_ltp']}"
        )
        if not dry_run:
            send_whatsapp(format_whatsapp_paper_milestone(milestone_hit))
    elif closed_spot:
        print(f"[{hhmm} IST] Spot EXIT ({closed_spot['exit_reason']}): {closed_spot['contract']} @ {closed_spot['spot_exit']}")
        if not dry_run:
            send_whatsapp(format_whatsapp_bt_exit(closed_spot, lot_size=int(cfg.get("lot_size", 65))))

    # 2. Check if past 15:15 IST flat-by cutoff -> send EOD summary & stop cleanly
    flat_hhmm = str(cfg.get("flat_by", "15:15"))
    if hhmm >= flat_hhmm:
        d_str = now_ist.date().isoformat()
        ledger = load_ledger(LEDGER_PATH)
        summ = daily_summary(ledger, d_str, config=cfg)
        eod_msg = (
            f"🏁 *{inst_label} SESSION COMPLETE ({now_ist.strftime('%d %b %Y, %I:%M %p IST')})*\n\n"
            f"Closing Spot: {bundle['spot_price']:,.2f}\n"
            f"Paper Trades Today: {summ['trades_count']}/{summ['max_trades_per_day']}\n"
            f"Today Paper P&L: {format_inr(summ['realized_pnl_inr'])}\n\n"
            f"Session closed (15:15 IST flat-by rule)."
        )
        print(f"[{hhmm} IST] Reached {flat_hhmm} IST cutoff. Sending EOD summary and stopping.")
        if not dry_run:
            send_whatsapp(eod_msg)
        return "EOD_DONE", False

    # 3. Evaluate new Entry signals (respecting no_entries_before..no_entries_after in cfg)
    res = evaluate_signal(bundle, oc_data, now_utc, cfg, allow_closed=False)
    sig = res["signal"]
    print(f"[{hhmm} IST] [{inst_label}] Spot={bundle['spot_price']:.2f} | Signal={sig}")

    if not closed_tr and cur_ltp is None and not closed_spot and not spot_open and sig in ("BUY CALL", "BUY PUT"):
        tp = res.get("trade_plan") or {}
        entered_ok = False
        if tp.get("entry_ref") is not None and tp.get("stop_loss") is not None and tp.get("target") is not None:
            try:
                enter_paper_trade(
                    tp["contract"], res["candidate_direction"],
                    tp["entry_ref"], tp["stop_loss"], tp["target"],
                    lots=tp.get("lots", 1), lot_size=tp.get("lot_size", int(cfg.get("lot_size", 65))),
                    date_str=now_ist.date().isoformat(), time_ist=now_ist.strftime("%Y-%m-%d %H:%M"), config=cfg,
                )
                entered_ok = True
            except PaperError as e:
                print(f"[{hhmm} IST] Paper entry blocked: {e}")
        elif tp.get("spot_entry") is not None:
            ok_sw, _ = can_enter_spot_watch(now_ist, cfg)
            if ok_sw:
                enter_spot_watch(res, now_ist)
                entered_ok = True

        if entered_ok and not dry_run:
            send_whatsapp(format_whatsapp_signal(res))

    return sig, True


def main(argv=None):
    ap = argparse.ArgumentParser(description="Continuous NSE NIFTY 50 Watch (09:15 to 15:15 IST)")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--interval", type=int, default=180, help="Check interval in seconds (default 180 = 3 min)")
    ap.add_argument("--once", action="store_true", help="Run a single check and exit")
    ap.add_argument("--daemon", action="store_true", help="Run continuously across Mon-Fri trading days (sleep off-hours/weekends/holidays)")
    ap.add_argument("--dry-run", action="store_true", help="Do not send WhatsApp messages")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    now_boot = apply_instrument_config(cfg, to_ist(utc_now()).date())
    print("=================================================================")
    print("AUTO-SCHEDULE LIVE WATCH: MON/TUE/FRI=NIFTY | WED/THU=SENSEX (PAPER)")
    print(f"Today: {now_boot['instrument_label']} ({now_boot['market']}, Lot {now_boot['lot_size']}, Step {now_boot['strike_step']}, Exp {now_boot['expiry_label']})")
    print(f"Rules: Start {cfg.get('no_entries_before')} | SL {format_inr(cfg.get('max_loss_per_trade_inr'))} | Target {format_inr(cfg.get('target_per_trade_inr'))} | Max {cfg.get('max_trades_per_day')} trades/day")
    print("Press Ctrl+C anytime to stop.")
    print("=================================================================")

    sent_morning_date = None
    done_eod_date = None
    logged_idle_state = None
    while True:
        now_ist = to_ist(utc_now())
        d_str = now_ist.date().isoformat()
        hhmm = now_ist.strftime("%H:%M")
        eff_cfg = resolve_effective_config(cfg, d_str)
        flat_hhmm = str(eff_cfg.get("flat_by", "15:15"))

        if args.daemon:
            is_td, td_reason = trading_day(now_ist.date())
            if not is_td:
                state = ("OFF_DAY", d_str)
                if logged_idle_state != state:
                    print(f"[{hhmm} IST] {d_str} closed ({td_reason}); daemon sleeping.")
                    logged_idle_state = state
                time.sleep(600)
                continue
            if hhmm < "09:15":
                state = ("PRE_OPEN", d_str)
                if logged_idle_state != state:
                    print(f"[{hhmm} IST] Pre-open; waiting for 09:15 IST market open.")
                    logged_idle_state = state
                secs_to_open = max(10, int((now_ist.replace(hour=9, minute=15, second=0, microsecond=0) - now_ist).total_seconds()))
                time.sleep(min(300, secs_to_open))
                continue
            if done_eod_date == d_str:
                state = ("POST_CLOSE", d_str)
                if logged_idle_state != state:
                    print(f"[{hhmm} IST] {d_str} EOD complete; daemon sleeping until next trading day.")
                    logged_idle_state = state
                time.sleep(600)
                continue

        logged_idle_state = None
        send_morning_now = (sent_morning_date != d_str) and ("09:15" <= hhmm < flat_hhmm)
        try:
            status, cont = run_tick(cfg, dry_run=args.dry_run, send_morning=send_morning_now)
            if send_morning_now and status not in ("HOLIDAY_OR_WEEKEND", "DATA_RETRY"):
                sent_morning_date = d_str
            if status == "EOD_DONE":
                done_eod_date = d_str
        except Exception as e:
            print(f"[ERROR] Unexpected error during tick: {e}", file=sys.stderr)
            cont = True

        if args.once or (not args.daemon and not cont):
            break
        has_open = any(t.get("status") == "OPEN" for t in (load_ledger(LEDGER_PATH).get("trades") or []))
        sleep_s = 10 if has_open else max(30, args.interval)
        time.sleep(sleep_s)

    return 0


if __name__ == "__main__":
    sys.exit(main())
