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
        mult = DEFAULTS["levels"]["weekly"]["near_atr_mult"]          # was 0.5 hard-coded; config is 0.25
        self.assertEqual(w["near"], p - s["hi"] <= mult * w["atr_w"])

    def test_short_history(self):
        self.assertIsNone(A.weekly_levels(weekly_df(years=0.2), DEFAULTS))


class TestNoOverlap(unittest.TestCase):
    """scanner-zone-overlap.md: S2.hi <= S1.lo, S1.hi <= R1.lo, weekly support.hi <= resistance.lo."""

    def check(self, zs, half):
        for a, b in zip(zs, zs[1:]):
            self.assertLessEqual(a["hi"], b["lo"] + 1e-9)
        for z in zs:
            self.assertLessEqual(z["lo"], z["hi"])
            self.assertGreaterEqual(z["hi"] - z["lo"], half - 1e-9)       # nothing narrower than 0.25 ATR

    def test_random_levels_never_overlap(self):
        rng = np.random.default_rng(7)
        for _ in range(400):
            half = float(rng.uniform(0.5, 5))
            cands = [(float(x), "x") for x in rng.uniform(80, 120, int(rng.integers(2, 30)))]
            p = float(rng.uniform(80, 120))
            zs = A.make_zones(cands, half, price=p if rng.random() < 0.5 else None)
            self.check(zs, half)
            sup, res = A.split_zones(zs, p)
            if len(sup) > 1:
                self.assertLessEqual(sup[1]["hi"], sup[0]["lo"] + 1e-9)
            if sup and res:
                self.assertLessEqual(sup[0]["hi"], res[0]["lo"] + 1e-9)

    def test_msft_weekly_case_split_in_middle(self):
        # MSFT 5 ธ.ค.: support 433.42–457.12 vs resistance 451.33–472.61 (weekly ATR 32.09 → half 8.02)
        half = 8.0215
        cands = [(441.44, "swing high week"), (449.10, "swing high week"), (459.35, "swing high week"),
                 (462.0, "swing low week"), (464.59, "SMA30w")]
        zs = A.make_zones(cands, half)
        self.check(zs, half)
        sup, res = A.split_zones(zs, 450.0)
        self.assertLessEqual(sup[0]["hi"], res[0]["lo"])
        self.assertEqual(sup[0].get("note"), "split")
        self.assertTrue(sup[0]["lo"] <= 450.0 <= sup[0]["hi"])

    def test_price_in_overlap_makes_one_flip_zone(self):
        # MRK 5 ธ.ค.: S2 141.24–145.32 overlapped S1 143.81–145.98 with price 144.56 inside both
        half = 1.0815                                                # MRK's real levels that day
        cands = [(138.8, "swing low"), (139.21, "swing low"), (142.32, "swing low"), (142.8, "swing low"),
                 (144.23, "SMA50"), (144.89, "swing low"), (151.9, "swing high"), (153.37, "swing high")]
        zs = A.make_zones(cands, half, price=144.56)
        sup, res = A.split_zones(zs, 144.56)
        self.assertEqual(sup[0].get("note"), "flip")
        self.assertTrue(sup[0]["lo"] <= 144.56 <= sup[0]["hi"])
        self.assertGreater(res[0]["lo"], 150)                       # R1 is the next zone up, not at the price
        cuts = [z["lo"] for z in A.make_zones(cands, half) if z.get("note") == "split"]
        self.assertTrue(any(abs(c - 144.56) < 0.1 for c in cuts))   # splitting would have cut right at the price

    def test_sliver_merges_instead(self):
        zs = A.make_zones([(100, "a"), (101.9, "b"), (103.9, "c")], 1.0)     # 4th box would leave < half
        self.check(zs, 1.0)


class TestRoomToResistance(unittest.TestCase):
    gate = {"allowed": True, "reason": "", "by": "Stage 2"}

    def row(self, res_lo):
        return {"p": 450.0, "weekly_levels": {"near": True, "stop": 417.77,
                                              "resistance": {"lo": res_lo, "hi": res_lo + 18}}}

    def test_pinned_under_resistance_no_star(self):          # MSFT: 4.2 above vs 32.2 risk → 0.13R
        de = AC.daily_entry(self.row(454.23), self.gate)
        self.assertTrue(de["shown"])
        self.assertNotIn("grade", de)
        self.assertIn("ติดแนวต้านรายสัปดาห์", de["note"])
        self.assertAlmostEqual(de["room_r"], 0.13, places=2)

    def test_room_enough_star(self):
        de = AC.daily_entry(self.row(490.0), self.gate)
        self.assertEqual(de["grade"], "⭐")

    def test_rule_off(self):
        self.assertEqual(AC.daily_entry(self.row(454.23), self.gate, min_room_r=0)["grade"], "⭐")


class TestValidatorZones(unittest.TestCase):
    def run_validator(self, rows):
        import json, subprocess, tempfile
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with tempfile.TemporaryDirectory() as d:
            import datetime as dt
            day = dt.date.today()                       # a fixed date goes stale: the validator FAILs old prices
            while day.weekday() >= 5:
                day -= dt.timedelta(days=1)
            d0 = day.isoformat()
            ohlc = {"as_of": d0, "tickers": {t: [[d0] + [r["p"]] * 4 + [1]] for t, r in
                                                       list(rows.items()) + [("SPY", {"p": 1})]}}
            with open(os.path.join(d, "ohlc.json"), "w", encoding="utf-8") as f:
                json.dump(ohlc, f)
            with open(os.path.join(d, "portfolio_stage.json"), "w", encoding="utf-8") as f:
                json.dump({"meta": {}, "tickers": rows}, f)
            p = subprocess.run([sys.executable, os.path.join(root, "tools", "validate_output.py"), d],
                               capture_output=True, text=True, encoding="utf-8",
                               env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            return p.returncode, p.stdout

    def test_overlap_is_warn_reversed_is_fail(self):
        base = {"stage": 2, "stage_days": 10}
        rows = {"MSFT": {**base, "p": 450.0, "weekly_levels": {"support": {"lo": 433.42, "hi": 457.12},
                                                                "resistance": {"lo": 451.33, "hi": 472.61}}},
                "MRK": {**base, "p": 144.56, "level_zones": {"S2": {"lo": 140, "hi": 145.32},
                                                             "S1": {"lo": 143.81, "hi": 146}}},
                "OK": {**base, "p": 10.0, "level_zones": {"S1": {"lo": 9, "hi": 10.2}, "R1": {"lo": 10.2, "hi": 11}}}}
        code, out = self.run_validator(rows)
        self.assertEqual(code, 0)
        self.assertIn("WARN โซนซ้อน MSFT:", out)
        self.assertIn("WARN โซนซ้อน MRK:", out)
        self.assertNotIn("โซนซ้อน OK", out)
        rows["OK"]["level_zones"]["R1"] = {"lo": 11, "hi": 10.5}
        code, out = self.run_validator(rows)
        self.assertEqual(code, 1)
        self.assertIn("FAIL OK: level_zones.R1 lo 11 > hi 10.5", out)

    def test_telegram_line(self):
        from portfolio_stage import notify as N
        v = {"ok": True, "warns": ["WARN โซนซ้อน MSFT: x", "WARN โซนซ้อน ISRG: y", "WARN โซนซ้อน MSFT: z",
                                    "WARN AAA: ประวัติ 100 วัน (<200)"]}
        self.assertEqual(N.zone_warning_line(v), "⚠️ โซนซ้อน 2 ตัว: MSFT, ISRG — ดู validate.txt")
        self.assertIsNone(N.zone_warning_line({"ok": True, "warns": []}))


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
        self.assertIn("⭐ ผ่านเกณฑ์เติม — ใกล้แนวรับรายสัปดาห์", line)
        self.assertIn("โซน week $240.00–245.00", line)


if __name__ == "__main__":
    unittest.main()
