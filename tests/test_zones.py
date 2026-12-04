import os
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portfolio_stage import analysis as A, accumulate as AC  # noqa: E402
from portfolio_stage.config import DEFAULTS  # noqa: E402
import telegram_notify as TN  # noqa: E402


class TestZones(unittest.TestCase):
    def test_merge_overlapping(self):
        zs = A.make_zones([(100, "a"), (101, "b"), (110, "c")], 1.0)
        self.assertEqual(len(zs), 2)
        self.assertEqual((zs[0]["lo"], zs[0]["hi"], zs[0]["n"]), (99, 102, 2))

    def test_price_inside_zone_is_support(self):
        zs = A.make_zones([(255.7, "a"), (258.08, "b"), (259.49, "c"), (270, "d")], 2.5)
        sup, res = A.split_zones(zs, 258.78)
        self.assertEqual(len(sup), 1)                 # AMZN example: three lines → one zone
        self.assertTrue(sup[0]["lo"] <= 258.78 <= sup[0]["hi"])
        self.assertEqual(res[0]["src"], ["d"])


def weekly_df(base=100.0, years=4, seed=3):
    idx = pd.bdate_range(end="2026-12-03", periods=int(252 * years))
    rng = np.random.default_rng(seed)
    c = base * np.exp(np.cumsum(rng.normal(0.0005, 0.015, len(idx))))
    return pd.DataFrame({"High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": 1e6}, index=idx)


class TestWeekly(unittest.TestCase):
    def test_weekly_levels_shape(self):
        df = weekly_df()
        w = A.weekly_levels(df, DEFAULTS)
        self.assertIsNotNone(w)
        p = float(df["Close"].iloc[-1])
        if w["support"]:
            self.assertLessEqual(w["support"]["lo"], p)
            self.assertLess(w["stop"], w["support"]["lo"])
        if w["resistance"]:
            self.assertGreater(w["resistance"]["lo"], p)

    def test_near_flag(self):
        df = weekly_df()
        w = A.weekly_levels(df, DEFAULTS)
        s = w["support"]
        p = float(df["Close"].iloc[-1])
        self.assertEqual(w["near"], p - s["hi"] <= 0.5 * w["atr_w"])

    def test_short_history(self):
        self.assertIsNone(A.weekly_levels(weekly_df(years=0.2), DEFAULTS))


class TestEntry(unittest.TestCase):
    gate = {"allowed": True, "reason": "", "by": "Stage 2"}

    def test_weekly_support_alone_is_a_signal(self):
        de = AC.daily_entry({"weekly_levels": {"near": True}}, self.gate)
        self.assertEqual((de["signal"], de["shown"], de["grade"]), ("weekly_support", True, "⭐"))

    def test_daily_signal_plus_weekly_is_star(self):
        de = AC.daily_entry({"first_retest": {"level": 1}, "weekly_levels": {"near": True}}, self.gate)
        self.assertEqual((de["signal"], de["grade"]), ("first_retest", "⭐"))

    def test_gate_blocks(self):
        de = AC.daily_entry({"weekly_levels": {"near": True}}, {"allowed": False, "reason": "Stage 4"})
        self.assertFalse(de["shown"])
        self.assertNotIn("grade", de)

    def test_no_weekly(self):
        de = AC.daily_entry({}, self.gate)
        self.assertEqual((de["signal"], de["shown"], de["weekly_zone"]), (None, False, False))

    def test_invest_line_star(self):
        gate = {"as_of": "2026-12-03", "t": {"AMZN": {"ok": 1, "st": 2, "tier": "A", "why": "Stage 2", "wk": "240.00–245.00"}}}
        line = TN.invest_line("AMZN", gate, today=__import__("datetime").date(2026, 12, 4))
        self.assertIn("⭐ เติมได้ — ใกล้แนวรับรายสัปดาห์", line)
        self.assertIn("โซน week $240.00–245.00", line)


if __name__ == "__main__":
    unittest.main()
