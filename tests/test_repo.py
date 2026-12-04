import json
import os
import re
import unittest

from _load import ROOT

SKILLS = [
    "trader-nifty-options",
    "trader-scanner",
    "trader-news",
    "trader-entry",
    "trader-exit",
    "trader-timemachine",
    "trader-risk",
    "trader-budget",
    "trader-broker",
    "trader-alerts",
    "trader-analyst",
    "trader-pelosi",
]
ORDER_PATH = [
    "trader-nifty-options",
    "trader-scanner",
    "trader-entry",
    "trader-exit",
    "trader-timemachine",
    "trader-budget",
    "trader-risk",
    "trader-broker",
    "trader-alerts",
]


def frontmatter(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return (m.group(1) if m else ""), text


class Repo(unittest.TestCase):
    def test_twelve_skill_folders_exist_and_are_installed(self):
        found = sorted(
            d for d in os.listdir(ROOT)
            if os.path.isfile(os.path.join(ROOT, d, "SKILL.md"))
        )
        self.assertEqual(found, sorted(SKILLS))

        ws_skills = os.path.join(ROOT, ".agents", "skills")
        global_skills = os.path.expanduser(os.path.join("~", ".gemini", "config", "skills"))
        for base in (ws_skills, global_skills):
            for s in SKILLS:
                self.assertTrue(
                    os.path.isfile(os.path.join(base, s, "SKILL.md")),
                    f"Missing installed SKILL.md for {s} in {base}",
                )

    def test_frontmatter_name_and_description(self):
        for s in SKILLS:
            fm, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            self.assertIn("name: %s\n" % s, fm + "\n", s)
            self.assertRegex(fm, r"description: ", s)
            self.assertGreater(len(fm), 150, "%s description is too thin" % s)

    def test_order_path_skills_carry_safety_notice(self):
        for s in ORDER_PATH:
            _, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            low = " ".join(text.lower().split())
            self.assertIn("not financial advice", low, s)

    def test_nse_nifty50_config_defaults(self):
        for path in (
            os.path.join(ROOT, "trader", "config.json"),
            os.path.join(ROOT, "trader-budget", "config.example.json"),
        ):
            with open(path, encoding="utf-8") as fh:
                cfg = json.load(fh)
            self.assertEqual(cfg["market"], "NSE")
            self.assertEqual(cfg["timezone"], "Asia/Kolkata")
            self.assertEqual(cfg["currency"], "INR")
            self.assertEqual(cfg["daily_profit_target_inr"], 3000)
            self.assertEqual(cfg["target_per_trade_inr"], 3000)
            self.assertEqual(cfg["max_loss_per_trade_inr"], 1000)
            self.assertEqual(cfg["max_daily_loss_inr"], 1000)
            self.assertEqual(cfg["no_entries_before"], "10:00")
            self.assertEqual(cfg["max_trades_per_day"], 5)
            self.assertEqual(cfg["min_reward_risk"], 3.0)
            self.assertEqual(cfg["lot_size"], 65)
            self.assertIs(cfg["paper"], True)
            self.assertIs(cfg["allow_live_execution"], False)


if __name__ == "__main__":
    unittest.main()
