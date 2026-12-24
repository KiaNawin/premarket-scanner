"""แบบผสม (user 25 Dec 2026): weekly decision on last week's close, limit good all next week."""
import unittest

from portfolio_stage import accumulate as AC
from portfolio_stage.config import DEFAULTS

OK = {"allowed": True, "reason": None}
SIZING = dict(DEFAULTS["sizing"])


def dec(**kw):
    d = {"fri": "2026-12-19", "close": 110.0, "wk_support": {"lo": 98.0, "hi": 100.0}, "wk_near": False,
         "sma10w": 104.0, "sma30w": 95.0}
    d.update(kw)
    return d


def row(p, **kw):
    r = {"p": p, "atr": 3.0, "stop": 96.0, "tier": "A", "value": 500.0, "group": None,
         "weekly_levels": {"support": {"lo": 98.0, "hi": 100.0}, "near": False, "stop": 95.0}, "add_gate": dict(OK)}
    r.update(kw)
    return r


class WeeklyPlan(unittest.TestCase):
    def test_ten_week_line_above_weekly_zone(self):
        pl = AC.weekly_plan(dec(), OK)
        self.assertEqual((pl["lim"], pl["kind"], pl["where"]), (104.0, "normal", "เส้น 10 สัปดาห์"))
        self.assertEqual(pl["valid_to"], "2026-12-26")

    def test_weekly_zone_when_ten_week_under_thirty(self):
        pl = AC.weekly_plan(dec(sma10w=94.0), OK)
        self.assertEqual((pl["lim"], pl["kind"]), (100.0, "star"))

    def test_in_zone_buys_now(self):
        pl = AC.weekly_plan(dec(close=99.5, wk_near=True), OK)
        self.assertTrue(pl["in_zone"])
        self.assertEqual((pl["lim"], pl["kind"]), (100.0, "star"))

    def test_no_plan_when_gate_closed_or_stretched(self):
        self.assertIn("none", AC.weekly_plan(dec(), {"allowed": False, "reason": "Stage 4"}))
        self.assertIn("none", AC.weekly_plan(dec(), {"allowed": True, "extended": {"text": "ราคายืด"}}))

    def test_no_level_below(self):
        pl = AC.weekly_plan(dec(close=90.0, wk_support=None, sma10w=94.0), OK)
        self.assertIn("none", pl)


class WeeklyEntry(unittest.TestCase):
    def test_waiting_above_limit_keeps_size_at_limit(self):
        r = row(108.0)
        r["daily_entry"] = AC.weekly_entry(r, AC.weekly_plan(dec(), OK), low_since=106.0)
        de = r["daily_entry"]
        self.assertFalse(de["shown"])
        self.assertTrue(de["entry"]["chase"])
        self.assertEqual(de["entry"]["buy_at"], 104.0)
        self.assertIn("ตั้งซื้อที่ $104.00", de["entry"]["text"])
        self.assertIn("ถึงศุกร์ 26/12", de["entry"]["text"])
        self.assertFalse(de["plan"]["touched"])
        sz = AC.position_size(r, 10000.0, {"sizing": SIZING})
        self.assertTrue(sz["waiting"])
        self.assertEqual(sz["kind"], "normal")
        self.assertTrue(sz["text"].startswith("รอย่อ:"))

    def test_price_at_limit_is_a_buy_now(self):
        r = row(99.0)
        de = AC.weekly_entry(r, AC.weekly_plan(dec(sma10w=94.0), OK), low_since=98.5)
        self.assertTrue(de["shown"])
        self.assertEqual(de["grade"], "⭐")
        self.assertEqual(de["signal"], "weekly_support")
        self.assertTrue(de["entry"]["at_market"])
        self.assertIn("ซื้อได้ที่ราคาตอนนี้", de["entry"]["text"])
        self.assertTrue(de["plan"]["touched"])

    def test_bought_this_week_waits_for_next_plan(self):
        r = row(99.0)
        r["daily_entry"] = AC.weekly_entry(r, AC.weekly_plan(dec(sma10w=94.0), OK), bought_on="2026-12-22")
        self.assertFalse(r["daily_entry"]["shown"])
        self.assertIn("ซื้อแล้วสัปดาห์นี้", r["daily_entry"]["hidden_reason"])
        self.assertIsNone(AC.position_size(r, 10000.0, {"sizing": SIZING}))

    def test_no_plan_passes_reason(self):
        r = row(99.0, add_gate={"allowed": False, "reason": "Stage 4 รายสัปดาห์"})
        de = AC.weekly_entry(r, AC.weekly_plan(dec(), r["add_gate"]))
        self.assertFalse(de["shown"])
        self.assertEqual(de["hidden_reason"], "Stage 4 รายสัปดาห์")
        self.assertNotIn("entry", de)

    def test_entry_plan_leaves_weekly_alone(self):
        r = row(108.0)
        r["daily_entry"] = AC.weekly_entry(r, AC.weekly_plan(dec(), OK))
        before = dict(r["daily_entry"]["entry"])
        self.assertEqual(AC.entry_plan(r, {"entry": DEFAULTS["entry"]}), before)


if __name__ == "__main__":
    unittest.main()
