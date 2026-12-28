import datetime
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOPT_DIR = os.path.join(ROOT, "trader-nifty-options")
if NOPT_DIR not in sys.path:
    sys.path.insert(0, NOPT_DIR)

import indicators
import nifty_options
import nse_core
import option_chain
import paper
import smc


def _make_bars(closes, start_ist="2026-11-26 09:15", step_min=5, base_vol=10000):
    dt = datetime.datetime.strptime(start_ist, "%Y-%m-%d %H:%M")
    bars = []
    for i, c in enumerate(closes):
        cur = dt + datetime.timedelta(minutes=step_min * i)
        o = closes[i - 1] if i > 0 else c - 4.0
        h = max(o, c) + 6.0
        l = min(o, c) - 6.0
        bars.append({
            "ts": int(nse_core.ts_of(nse_core.ist_to_utc(cur))),
            "ist_dt": cur,
            "ist_date": cur.date().isoformat(),
            "ist_str": cur.strftime("%Y-%m-%d %H:%M"),
            "open": float(o),
            "high": float(h),
            "low": float(l),
            "close": float(c),
            "volume": float(base_vol + (i % 5) * 1500) if base_vol else 0.0,
        })
    return bars


class TestNSECalendarAndIST(unittest.TestCase):
    def test_ist_offset_and_market_hours(self):
        utc_open = nse_core.parse_now_ist("2026-11-26 09:15")
        self.assertEqual(utc_open, datetime.datetime(2026, 11, 26, 3, 45))
        self.assertTrue(nse_core.market_status(utc_open)["open"])
        utc_close = nse_core.parse_now_ist("2026-11-26 15:30")
        self.assertFalse(nse_core.market_status(utc_close)["open"])

    def test_nse_holidays_and_tuesday_expiry_adjustment(self):
        # 2026-11-24 was Tuesday Guru Nanak Dev Jayanti (NSE holiday) -> expiry shifts to Monday Nov 23
        self.assertFalse(nse_core.trading_day(datetime.date(2026, 11, 24))[0])
        self.assertEqual(nse_core.next_weekly_expiry(datetime.date(2026, 11, 23)), datetime.date(2026, 11, 23))
        # Thursday Nov 26 -> next Tuesday Dec 1
        self.assertEqual(nse_core.next_weekly_expiry(datetime.date(2026, 11, 26)), datetime.date(2026, 12, 1))
        # Monthly expiry Dec 2026 -> last Tuesday Dec 29
        self.assertEqual(nse_core.next_monthly_expiry(datetime.date(2026, 11, 26)), datetime.date(2026, 12, 29))

    def test_strike_selection_and_inr_format(self):
        self.assertEqual(nse_core.atm_strike(25884.5), 25900)
        self.assertEqual(nse_core.suggest_strikes(25884.5, "CALL"), {"itm": 25850, "atm": 25900, "otm": 25950})
        self.assertEqual(nse_core.suggest_strikes(25884.5, "PUT"), {"itm": 25950, "atm": 25900, "otm": 25850})
        self.assertEqual(nse_core.format_inr(100000), "₹1,00,000.00")


class TestIndicatorsAndSMC(unittest.TestCase):
    def test_ema_rsi_vwap_zero_vol_guard(self):
        closes = [25700 + i * 5 for i in range(40)]
        bars = _make_bars(closes, base_vol=10000)
        ind = indicators.analyze_timeframe_indicators(bars)
        self.assertGreater(ind["ema5"], ind["ema26"])
        self.assertEqual(ind["ema_bias"], "BULLISH")
        self.assertGreater(ind["rsi14"], 70.0)
        self.assertEqual(ind["vwap_source"], "direct")
        self.assertEqual(ind["vwap_bias"], "ABOVE")

        # Zero volume bars must NOT fabricate VWAP
        zero_bars = _make_bars(closes, base_vol=0)
        ind_z = indicators.analyze_timeframe_indicators(zero_bars)
        self.assertIsNone(ind_z["vwap"])
        self.assertEqual(ind_z["vwap_bias"], "UNAVAILABLE")

    def test_smc_bos_choch_fvg_ob_sweep(self):
        # Construct downtrend swing then reversal bullish CHOCH + FVG + OB + liquidity sweep
        closes = [
            25900, 25880, 25860, 25840, 25855, 25870,  # swing low @ 25840
            25850, 25830, 25810, 25825, 25845,         # swing high @ 25870, BOS bearish below 25840
            25820, 25800, 25835, 25880, 25915, 25940,  # strong bullish displacement -> CHOCH bullish
        ]
        bars = _make_bars(closes)
        # Inject an explicit bullish FVG and bearish wick sweep on bars
        bars[-3]["high"] = 25845.0
        bars[-1]["low"] = 25860.0
        res = smc.analyze_smc(bars, pdh=25950.0, pdl=25805.0, min_fvg_pts=4.0)
        self.assertTrue(res["available"])
        self.assertEqual(res["trend"], "BULLISH")
        types = [e["type"] for e in res["events"]]
        self.assertTrue(any("BOS" in t or "CHOCH" in t for t in types))
        self.assertGreater(len(res["order_blocks"]), 0)
        self.assertGreater(len(res["fvgs"]), 0)


class TestOptionChainAndNoFabrication(unittest.TestCase):
    def test_no_fabrication_when_missing(self):
        oc = option_chain.analyze_option_chain(25884.5, target_expiry=datetime.date(2026, 12, 1))
        self.assertFalse(oc["available"])
        self.assertIn("No option premiums", oc["reason"])
        self.assertEqual(oc["contracts"], {})

    def test_offline_option_chain_pcr_oi_bsm_greeks(self):
        fx = os.path.join(ROOT, "tests", "fixtures", "nifty_option_chain_sample.json")
        oc = option_chain.analyze_option_chain(
            25884.5,
            target_expiry=datetime.date(2026, 12, 1),
            option_chain_path=fx,
            now_ist=datetime.datetime(2026, 11, 26, 15, 25),
        )
        self.assertTrue(oc["available"])
        self.assertEqual(oc["resistance_oi_strike"], 26000)
        self.assertEqual(oc["support_oi_strike"], 25800)
        self.assertGreater(oc["pcr_oi"], 0.9)
        c25900 = oc["contracts"]["25900_CE"]
        self.assertEqual(c25900["ltp"], 128.0)
        self.assertGreater(c25900["delta"], 0.35)
        self.assertLess(c25900["delta"], 0.65)
        self.assertGreater(c25900["gamma"], 0.0)
        self.assertLess(c25900["theta"], 0.0)
        self.assertGreater(c25900["vega"], 0.0)
        self.assertEqual(c25900["greeks_source"], "BSM_FROM_FEED_IV")

    def test_totp_and_jwt_expiry_helpers(self):
        import base64 as _b64
        # RFC 6238 SHA1 test vector ("12345678901234567890" base32 = GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ)
        self.assertEqual(option_chain._compute_totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", ts=59), "287082")
        payload = _b64.urlsafe_b64encode(b'{"exp":1800000000}').decode().rstrip("=")
        self.assertEqual(option_chain._jwt_expiry_epoch(f"hdr.{payload}.sig"), 1800000000.0)
        self.assertIsNone(option_chain._jwt_expiry_epoch("bad"))


class TestSignalPaperAndLimits(unittest.TestCase):
    def test_paper_ledger_limits_1_to_3_rr_2_trades_and_1000_target(self):
        with tempfile.TemporaryDirectory() as td:
            led_path = os.path.join(td, "paper_ledger.json")
            cfg = dict(nse_core.DEFAULT_CONFIG)
            cfg.update({"daily_profit_target_inr": 1000, "max_trades_per_day": 2, "max_loss_per_trade_inr": 500, "lot_size": 65})

            # Reject R:R < 1:3
            with self.assertRaises(paper.PaperError):
                paper.enter_paper_trade(
                    "NIFTY 01DEC26 25900 CE", "CALL", 120.0, 113.0, 134.0,
                    lots=1, lot_size=65, date_str="2026-11-26", ledger_path=led_path, config=cfg
                )

            # Accept 1:3 R:R within ₹500 max loss (65 * 7 = ₹455 <= ₹500)
            t1 = paper.enter_paper_trade(
                "NIFTY 01DEC26 25900 CE", "CALL", 120.0, 113.0, 141.0,
                lots=1, lot_size=65, date_str="2026-11-26", ledger_path=led_path, config=cfg
            )
            self.assertEqual(t1["reward_risk"], 3.0)
            self.assertEqual(t1["max_planned_loss_inr"], 455.0)
            self.assertEqual(t1["estimated_profit_inr"], 1365.0)

            # Close at target -> realized P&L ₹1,365 >= ₹1,000 daily target -> blocks 2nd trade!
            closed1 = paper.exit_paper_trade(t1["id"], 141.0, reason="TARGET", ledger_path=led_path)
            self.assertEqual(closed1["pnl_inr"], 1365.0)
            with self.assertRaises(paper.PaperError):
                paper.enter_paper_trade(
                    "NIFTY 01DEC26 25900 CE", "CALL", 120.0, 113.0, 141.0,
                    lots=1, lot_size=65, date_str="2026-11-26", ledger_path=led_path, config=cfg
                )

            # Next day: test max 2 trades/day when 2 small losses occur
            t2 = paper.enter_paper_trade(
                "NIFTY 01DEC26 25900 PE", "PUT", 130.0, 123.0, 151.0,
                lots=1, lot_size=65, date_str="2026-11-27", ledger_path=led_path, config=cfg
            )
            paper.exit_paper_trade(t2["id"], 123.0, reason="STOP_LOSS", ledger_path=led_path)
            t3 = paper.enter_paper_trade(
                "NIFTY 01DEC26 25900 PE", "PUT", 125.0, 118.0, 146.0,
                lots=1, lot_size=65, date_str="2026-11-27", ledger_path=led_path, config=cfg
            )
            paper.exit_paper_trade(t3["id"], 126.0, reason="MANUAL_EXIT", ledger_path=led_path)
            with self.assertRaises(paper.PaperError):
                paper.enter_paper_trade(
                    "NIFTY 01DEC26 25900 CE", "CALL", 120.0, 113.0, 141.0,
                    lots=1, lot_size=65, date_str="2026-11-27", ledger_path=led_path, config=cfg
                )

    def test_analyze_and_backtest_with_synthetic_bullish_bundle(self):
        # Create steady uptrend across 22 sessions so 5m/15m/1h align cleanly
        all_5m, all_15m, all_1h = [], [], []
        base_price = 25000.0
        for d_off in range(22):
            d = datetime.date(2026, 11, 2) + datetime.timedelta(days=d_off)
            if not nse_core.trading_day(d)[0]:
                continue
            closes_5m = [base_price + i * 1.2 for i in range(75)]
            all_5m.extend(_make_bars(closes_5m, start_ist=f"{d.isoformat()} 09:15", step_min=5, base_vol=12000))
            closes_15m = [base_price + i * 3.6 for i in range(25)]
            all_15m.extend(_make_bars(closes_15m, start_ist=f"{d.isoformat()} 09:15", step_min=15, base_vol=36000))
            closes_1h = [base_price + i * 14.0 for i in range(7)]
            all_1h.extend(_make_bars(closes_1h, start_ist=f"{d.isoformat()} 09:15", step_min=60, base_vol=120000))
            base_price += 80.0

        last_dt = all_5m[-1]["ist_dt"] + datetime.timedelta(minutes=5)
        now_utc = nse_core.ist_to_utc(last_dt.replace(hour=11, minute=30))
        bundle = {
            "source": "Synthetic Offline Uptrend Fixture",
            "live_status": "OFFLINE TEST",
            "quote_timestamp_ist": all_5m[-1]["ist_str"] + "+05:30",
            "spot_price": all_5m[-1]["close"],
            "india_vix": 15.0,
            "vix_timestamp_ist": all_5m[-1]["ist_str"] + "+05:30",
            "bars_5m": all_5m,
            "bars_15m": all_15m,
            "bars_1h": all_1h,
            "bars_1d": [],
            "bees_5m": all_5m,
            "bees_15m": all_15m,
            "meta_5m": {},
        }
        oc_empty = option_chain.analyze_option_chain(bundle["spot_price"])
        res = nifty_options.evaluate_signal(bundle, oc_empty, now_utc, nse_core.DEFAULT_CONFIG, allow_closed=True)
        self.assertIn(res["signal"], ("BUY CALL", "HOLD"))
        bt = paper.run_historical_backtest(all_5m, all_15m, all_1h, bees_5m=all_5m, config=nse_core.DEFAULT_CONFIG)
        self.assertTrue(bt["available"])
        self.assertGreater(bt["sessions_tested"], 5)

    def test_monitor_open_paper_trade_option_premium_target_and_sl(self):
        with tempfile.TemporaryDirectory() as td:
            led_path = os.path.join(td, "paper_ledger.json")
            cfg = dict(nse_core.DEFAULT_CONFIG)
            cfg.update({"max_loss_per_trade_inr": 300, "target_per_trade_inr": 1000, "daily_profit_target_inr": 1000, "lot_size": 65})
            paper.enter_paper_trade(
                "NIFTY 01DEC26 25900 CE", "CALL", 128.0, 123.39, 143.39,
                lots=1, lot_size=65, date_str="2026-11-27", time_ist="2026-11-27 10:15",
                ledger_path=led_path, config=cfg,
            )
            oc_hit = {"available": True, "contracts": {"25900_CE": {"ltp": 144.0}}}
            now_ist = datetime.datetime(2026, 11, 27, 10, 35)
            closed, ltp = nifty_options.monitor_open_paper_trade(oc_hit, now_ist, cfg, ledger_path=led_path)
            self.assertIsNotNone(closed)
            self.assertEqual(ltp, 144.0)
            self.assertEqual(closed["exit_reason"], "TARGET")
            self.assertEqual(closed["exit_price"], 144.0)
            msg = nifty_options.format_whatsapp_paper_exit(closed)
            self.assertIn("CE (CALL)", msg)
            self.assertIn("₹128.00", msg)
            self.assertIn("₹144.00", msg)
            self.assertNotIn("Max Risk", msg)
            self.assertNotIn("Est. P&L", msg)

    def test_monitor_spot_watch_sl_hit_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            sw_path = os.path.join(td, "spot_watch.json")
            cfg = dict(nse_core.DEFAULT_CONFIG)
            now_entry = datetime.datetime(2026, 11, 27, 10, 15)
            fake_res = {
                "candidate_direction": "CALL",
                "trade_plan": {
                    "contract": "NIFTY 01DEC26 25900 CE",
                    "spot_entry": 25880.0,
                    "spot_stop_loss": 25850.0,
                    "spot_target": 25970.0,
                    "reward_risk": 3.0,
                },
            }
            tr = nifty_options.enter_spot_watch(fake_res, now_entry, path=sw_path)
            self.assertEqual(tr["status"], "OPEN")
            bundle_sl = {
                "spot_price": 25848.0,
                "bars_5m": [{"ist_str": "2026-11-27 10:25", "high": 25870.0, "low": 25845.0}],
            }
            closed, is_open = nifty_options.monitor_spot_watch(bundle_sl, datetime.datetime(2026, 11, 27, 10, 25), cfg, path=sw_path)
            self.assertIsNotNone(closed)
            self.assertFalse(is_open)
            self.assertEqual(closed["exit_reason"], "STOP_LOSS")
            self.assertEqual(closed["spot_exit"], 25850.0)
            msg = nifty_options.format_whatsapp_bt_exit(closed)
            self.assertIn("STOP LOSS HIT", msg)
            self.assertIn("CE (CALL)", msg)

    def test_check_paper_option_milestones_every_10_pts(self):
        with tempfile.TemporaryDirectory() as td:
            led_path = os.path.join(td, "paper_ledger.json")
            cfg = dict(nse_core.DEFAULT_CONFIG)
            cfg.update({"max_loss_per_trade_inr": 1000, "target_per_trade_inr": 3000, "daily_profit_target_inr": 3000, "lot_size": 65})
            paper.enter_paper_trade(
                "NIFTY 01DEC26 25650 PE", "PUT", 144.60, 130.82, 190.75,
                lots=1, lot_size=65, date_str="2026-11-27", time_ist="2026-11-27 14:54",
                ledger_path=led_path, config=cfg,
            )
            now_ist = datetime.datetime(2026, 11, 27, 15, 0)
            self.assertEqual(nifty_options.build_10pt_parts(144.60, 190.75), [154.60, 164.60, 174.60, 184.60])

            # +5 pts -> below 10-pt part
            self.assertIsNone(nifty_options.check_paper_option_milestones(
                {"available": True, "contracts": {"25650_PE": {"ltp": 149.60}}}, now_ist, ledger_path=led_path
            ))

            # +11 pts -> hits Part 1 (+10 pts) once and auto-trails SL to breakeven (entry 144.60)
            m1 = nifty_options.check_paper_option_milestones(
                {"available": True, "contracts": {"25650_PE": {"ltp": 155.60}}}, now_ist, ledger_path=led_path
            )
            self.assertIsNotNone(m1)
            self.assertEqual(m1["milestone_pts"], 10)
            self.assertEqual(m1["part_index"], 1)
            self.assertEqual(m1["trailed_to_sl"], 144.60)
            msg1 = nifty_options.format_whatsapp_paper_milestone(m1)
            self.assertIn("PART 1 HIT", msg1)
            self.assertIn("154.60", msg1)
            self.assertIn("auto-trailed", msg1)

            # Repeat at +12 pts -> no duplicate alert
            self.assertIsNone(nifty_options.check_paper_option_milestones(
                {"available": True, "contracts": {"25650_PE": {"ltp": 156.60}}}, now_ist, ledger_path=led_path
            ))

            # +23 pts -> hits Part 2 (+20 pts) and locks +10 pts (SL -> 154.60)
            m2 = nifty_options.check_paper_option_milestones(
                {"available": True, "contracts": {"25650_PE": {"ltp": 167.60}}}, now_ist, ledger_path=led_path
            )
            self.assertIsNotNone(m2)
            self.assertEqual(m2["milestone_pts"], 20)
            self.assertEqual(m2["parts_crossed"], [20])
            self.assertEqual(m2["trailed_to_sl"], 154.60)

            # Pullback to 154.00 triggers TRAIL_SL exit locking profit instead of STOP_LOSS
            closed_trail, _ = nifty_options.monitor_open_paper_trade(
                {"available": True, "contracts": {"25650_PE": {"ltp": 154.00}}}, now_ist, cfg, ledger_path=led_path
            )
            self.assertIsNotNone(closed_trail)
            self.assertEqual(closed_trail["exit_reason"], "TRAIL_SL")
            self.assertGreater(closed_trail["pnl_inr"], 0.0)
            self.assertIn("TRAILING SL HIT", nifty_options.format_whatsapp_paper_exit(closed_trail))

            # Re-open a fresh trade on next day to verify Target still overrides milestones
            paper.enter_paper_trade(
                "NIFTY 01DEC26 25650 PE", "PUT", 144.60, 130.82, 190.75,
                lots=1, lot_size=65, date_str="2026-11-28", time_ist="2026-11-28 10:15",
                ledger_path=led_path, config=cfg,
            )

            # Final target hit (>=190.75) -> handled by exit, not partial milestone
            self.assertIsNone(nifty_options.check_paper_option_milestones(
                {"available": True, "contracts": {"25650_PE": {"ltp": 191.00}}}, now_ist, ledger_path=led_path
            ))

            # Two-stage scalping trail: +5 pts locks +2.5 pts immediately, +15 pts locks +7.0 pts (8-pt runner gap)
            ms1 = nifty_options.check_paper_option_milestones(
                {"available": True, "contracts": {"25650_PE": {"ltp": 150.10}}},
                now_ist,
                step_pts=5.0,
                ledger_path=led_path,
                trail_lock_pts=2.5,
                trail_gap_pts=8.0,
            )
            self.assertIsNotNone(ms1)
            self.assertEqual(ms1["trailed_to_sl"], 147.10)
            ms3 = nifty_options.check_paper_option_milestones(
                {"available": True, "contracts": {"25650_PE": {"ltp": 160.20}}},
                now_ist,
                step_pts=5.0,
                ledger_path=led_path,
                trail_lock_pts=2.5,
                trail_gap_pts=8.0,
            )
            self.assertIsNotNone(ms3)
            self.assertEqual(ms3["trailed_to_sl"], 151.60)

    def test_daily_overrides_and_overextended_rsi_and_sr_closed_candle_guards(self):
        with tempfile.TemporaryDirectory() as td:
            led_path = os.path.join(td, "paper_ledger.json")
            cfg = dict(nse_core.DEFAULT_CONFIG)
            cfg["daily_overrides"] = {
                "2026-12-02": {"max_trades_per_day": 8, "max_daily_loss_inr": 4500}
            }
            eff_today = paper.resolve_effective_config(cfg, "2026-12-02")
            eff_tomorrow = paper.resolve_effective_config(cfg, "2026-12-03")
            self.assertEqual(eff_today["max_trades_per_day"], 8)
            self.assertEqual(eff_today["max_daily_loss_inr"], 4500)
            self.assertEqual(eff_tomorrow["max_trades_per_day"], 25)
            self.assertEqual(eff_tomorrow["max_daily_loss_inr"], 1000)

            # Build sharp downtrend so 5m RSI < 28 (overextended PUT) -> blocked
            closes_dn = [26100.0 - i * 14.0 for i in range(60)]
            bars_5m = _make_bars(closes_dn, start_ist="2026-11-26 09:15", step_min=5, base_vol=12000)
            bars_15m = _make_bars([26100.0 - i * 25.0 for i in range(40)], start_ist="2026-11-25 09:15", step_min=15, base_vol=30000)
            bars_1h = _make_bars([26200.0 - i * 40.0 for i in range(32)], start_ist="2026-11-20 09:15", step_min=60, base_vol=90000)
            now_utc = nse_core.ist_to_utc(bars_5m[-1]["ist_dt"] + datetime.timedelta(minutes=5))
            bundle = {
                "source": "Synthetic Overextended Downtrend",
                "live_status": "OFFLINE TEST",
                "quote_timestamp_ist": bars_5m[-1]["ist_str"] + "+05:30",
                "spot_price": bars_5m[-1]["close"] - 10.0,
                "india_vix": 16.0,
                "vix_timestamp_ist": bars_5m[-1]["ist_str"] + "+05:30",
                "bars_5m": bars_5m,
                "bars_15m": bars_15m,
                "bars_1h": bars_1h,
                "bars_1d": [],
                "bees_5m": bars_5m,
                "bees_15m": bars_15m,
                "meta_5m": {},
            }
            oc_empty = {"available": False, "contracts": {}}
            res = nifty_options.evaluate_signal(bundle, oc_empty, now_utc, eff_today, allow_closed=True)
            self.assertEqual(res["signal"], "HOLD")
            if res["candidate_direction"] == "PUT":
                self.assertTrue(any("RSI" in b or "Support" in b for b in res["blockers"]))

            # Closed-candle S&R helper blocks PUT if closed 5m candle sits just above support
            sr_live = {"supports": [], "resistances": [25556.65]}
            sr_closed = {"supports": [25556.65], "resistances": []}
            blk = nifty_options._sr_blocker_reason(
                "PUT", [25561.50, 25548.40], [sr_closed, sr_live], tgt_pts=40.0, min_rr=3.0
            )
            self.assertIsNotNone(blk)
            self.assertIn("25556.65", blk)

            # With ₹3,000 target (~92.3 pts), 2R clearance (30 pts for 15-pt risk) allows 35-pt runway & blocks 15-pt runway
            sr_clear = {"supports": [], "resistances": [26035.0]}
            sr_near = {"supports": [], "resistances": [26015.0]}
            self.assertIsNone(
                nifty_options._sr_blocker_reason(
                    "CALL", [26000.0], [sr_clear], tgt_pts=92.31, min_rr=3.0, spot_risk=15.0
                )
            )
            self.assertIsNotNone(
                nifty_options._sr_blocker_reason(
                    "CALL", [26000.0], [sr_near], tgt_pts=92.31, min_rr=3.0, spot_risk=15.0
                )
            )


if __name__ == "__main__":
    unittest.main()
