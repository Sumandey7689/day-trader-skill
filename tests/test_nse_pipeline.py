import datetime
import json
import os
import unittest

from _load import load, ROOT

alerts = load("trader-alerts", "alerts")
scan = load("trader-scanner", "scan")
entry = load("trader-entry", "entry")
exit_mod = load("trader-exit", "exit")
size = load("trader-budget", "size")
check = load("trader-risk", "check")
ticket = load("trader-broker", "ticket")


class TestNSEPipelineIntegration(unittest.TestCase):
    def test_alerts_nse_clock_and_holidays(self):
        utc = alerts.parse_now("2026-11-26 10:15", market="NSE")
        st = alerts.market_status(utc, market="NSE")
        self.assertTrue(st["open"])
        self.assertEqual(st["opens"], "09:15")
        self.assertEqual(st["closes"], "15:30")
        # NSE holiday: 2026-11-24
        hol = alerts.market_status(alerts.parse_now("2026-11-24 10:15", market="NSE"), market="NSE")
        self.assertFalse(hol["open"])
        self.assertIn("NSE holiday", hol["reason"])

    def test_scanner_nse_nifty50_universe(self):
        self.assertGreaterEqual(len(scan.NSE_NIFTY50), 50)
        syms = [s for s, _ in scan.NSE_NIFTY50]
        self.assertIn("^NSEI", syms)
        self.assertIn("NIFTYBEES.NS", syms)
        self.assertIn("RELIANCE.NS", syms)

    def test_budget_and_risk_nifty_options_1_to_3_rr(self):
        with open(os.path.join(ROOT, "trader", "config.json"), encoding="utf-8") as fh:
            cfg = json.load(fh)
        plan = {
            "symbol": "NIFTY 01DEC26 25900 CE",
            "side": "buy",
            "date": "2026-11-26",
            "entry": 128.0,
            "stop": 113.0,
            "target": 173.0,
            "lot_size": 65,
            "setup": "smc_ema_nifty_options",
            "flat_by": "15:15",
        }
        sizing = size.size_trade(plan, cfg, today="2026-11-26")
        self.assertIsNone(sizing["refusal"])
        self.assertEqual(sizing["qty"], 65)  # 1 lot * 65; 15 * 65 = ₹975 <= ₹1,000 max loss
        self.assertEqual(sizing["lots"], 1)
        self.assertEqual(sizing["max_loss"], 975.0)
        self.assertEqual(sizing["reward_risk"], 3.0)

        order = size.bracket_order(sizing)
        self.assertIsNotNone(order)

        now_utc = check.parse_now("2026-11-26 10:30", market="NSE")
        res = check.check([order], cfg, now=now_utc, today="2026-11-26")
        self.assertEqual(res["pass"], 1)
        self.assertEqual(res["block"], 0)

        # Reject order with R:R < 3.0 (risk=15, reward=12 -> 0.80R < 3.0R)
        bad_order = dict(order, take_profit_limit_price="140.00")
        res_bad = check.check([bad_order], cfg, now=now_utc, today="2026-11-26")
        self.assertEqual(res_bad["block"], 1)
        self.assertIn("reward:risk", " ".join(res_bad["results"][0]["reasons"]))

        # Reject when daily loss limit (₹1,000) would be exceeded
        state_loss = {
            "orders": [
                {"symbol": "NIFTY 01DEC26 25850 CE", "side": "buy", "status": "placed", "date": "2026-11-26", "max_loss": 300, "kind": "entry"},
                {"symbol": "NIFTY 01DEC26 25950 PE", "side": "buy", "status": "placed", "date": "2026-11-26", "max_loss": 300, "kind": "entry"},
            ]
        }
        res_loss = check.check([order], cfg, state=state_loss, now=now_utc, today="2026-11-26")
        self.assertEqual(res_loss["block"], 1)
        self.assertIn("daily loss:", " ".join(res_loss["results"][0]["reasons"]))

        # Reject 6th trade when max_trades_per_day (5) reached today (with daily loss room)
        state_5 = {
            "orders": [
                {"symbol": f"NIFTY 01DEC26 258{i}0 CE", "side": "buy", "status": "placed", "date": "2026-11-26", "max_loss": 0, "kind": "entry"}
                for i in range(5)
            ]
        }
        res_lim = check.check([order], cfg, state=state_5, now=now_utc, today="2026-11-26")
        self.assertEqual(res_lim["block"], 1)
        self.assertIn("trades:", " ".join(res_lim["results"][0]["reasons"]))


if __name__ == "__main__":
    unittest.main()
