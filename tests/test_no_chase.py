"""ไม่ไล่ราคา — รอย่อ (user 24 Dec 2026): long-term adds are limits at a support; sells go into a bounce."""
import unittest

from portfolio_stage import accumulate as AC
from portfolio_stage.config import DEFAULTS

CFG = {"entry": dict(DEFAULTS["entry"])}


def row(**kw):
    r = {"p": 673.37, "atr": 12.15, "ema21": 658.04, "stop": 653.13,
         "level_zones": {"S1": {"lo": 665.27, "hi": 671.35}, "R1": {"lo": 678.95, "hi": 685.2}},
         "weekly_levels": {"support": {"lo": 593.24, "hi": 607.29}, "near": False},
         "daily_entry": {"signal": "first_retest", "shown": True, "weekly_zone": False}}
    r.update(kw)
    return r


class EntryPlan(unittest.TestCase):
    def test_ma_example_waits_at_s1(self):
        r = row()
        e = AC.entry_plan(r, CFG)
        self.assertTrue(e["chase"])
        self.assertEqual(e["buy_at"], 671.35)
        self.assertFalse(r["daily_entry"]["shown"])
        self.assertIn("ตั้งซื้อที่ $671.35", r["daily_entry"]["hidden_reason"])

    def test_inside_s1_no_chase_buys_now(self):
        r = row(p=668.0, ema21=664.0, level_zones={"S1": {"lo": 665.27, "hi": 671.35}, "R1": {"lo": 690.0, "hi": 695.0}})
        e = AC.entry_plan(r, CFG)
        self.assertFalse(e["chase"])
        self.assertTrue(e["at_market"])
        self.assertIn("ซื้อได้ที่ราคาตอนนี้", e["text"])
        self.assertTrue(r["daily_entry"]["shown"])

    def test_weekly_zone_uses_weekly_top(self):
        r = row(p=1329.23, atr=36.4, ema21=1330.0, stop=1232.7,
                level_zones={"S1": {"lo": 1310.9, "hi": 1336.5}, "R1": None},
                weekly_levels={"support": {"lo": 1269.14, "hi": 1312.97}, "near": True},
                daily_entry={"signal": "weekly_support", "shown": True, "weekly_zone": True, "grade": "⭐"})
        e = AC.entry_plan(r, CFG)
        self.assertEqual(e["buy_at"], 1312.97)
        self.assertFalse(e["chase"])

    def test_no_r1_skips_room_check(self):
        r = row(p=672.0, ema21=668.0, level_zones={"S1": {"lo": 665.27, "hi": 671.35}, "R1": None})
        self.assertFalse(AC.entry_plan(r, CFG)["chase"])

    def test_rule_off(self):
        r = row()
        self.assertIsNone(AC.entry_plan(r, {"entry": {"no_chase": False}}))
        self.assertTrue(r["daily_entry"]["shown"])

    def test_no_buy_stop_wording(self):
        r = row()
        AC.entry_plan(r, CFG)
        self.assertNotIn("ทะลุ", r["daily_entry"]["entry"]["text"])

    def test_size_kept_while_waiting_at_limit_price(self):
        r = row(tier="A", value=271.69, group="steady", add_gate={"allowed": True, "extended": None})
        AC.entry_plan(r, CFG)
        cfg = {"sizing": dict(DEFAULTS["sizing"], group_cap_pct={})}
        sz = AC.position_size(r, 23_000.0, cfg, {"as_of": "2026-12-24"})
        self.assertIsNotNone(sz)
        self.assertTrue(sz["waiting"])
        self.assertEqual(sz["shares"], round(sz["usd"] / 671.35, 2))
        self.assertTrue(sz["text"].startswith("รอย่อ: "))
        self.assertIn("ตั้งซื้อที่ $671.35", sz["text"])


class SellPlan(unittest.TestCase):
    def test_sell_into_bounce_at_nearer_level(self):
        sa = AC.sell_plan({"p": 100.0, "atr": 3.0, "ema21": 102.0,
                           "level_zones": {"R1": {"lo": 104.0, "hi": 105.0}}}, CFG)
        self.assertEqual(sa["sell_at"], 102.0)
        self.assertFalse(sa["now"])

    def test_at_resistance_sells_now(self):
        sa = AC.sell_plan({"p": 104.5, "atr": 3.0, "ema21": 100.0,
                           "level_zones": {"R1": {"lo": 104.0, "hi": 105.0}}}, CFG)
        self.assertTrue(sa["now"])

    def test_crash_waits(self):
        sa = AC.sell_plan({"p": 90.0, "atr": 3.0, "ema21": 100.0,
                           "level_zones": {"R1": {"lo": 104.0, "hi": 105.0}}}, CFG)
        self.assertTrue(sa["crash"])
        self.assertFalse(sa["now"])
        self.assertIn("ไม่ขายวันนี้", sa["text"])

    def test_far_resistance_capped(self):
        sa = AC.sell_plan({"p": 100.0, "atr": 2.0, "ema21": 99.0,
                           "level_zones": {"R1": {"lo": 120.0, "hi": 121.0}}}, CFG)
        self.assertEqual(sa["sell_at"], 104.0)


if __name__ == "__main__":
    unittest.main()


class Track(unittest.TestCase):
    def _rows(self, chase=True, low=100.0, p=101.0, shown=False, tier="A", value=100.0):
        e = {"chase": chase, "buy_at": 99.0} if chase else {}
        return {"X": {"p": p, "tier": tier, "value": value, "_nc": {"low": low},
                      "add_gate": {"allowed": True}, "daily_entry": {"shown": shown, "entry": e}}}

    def test_open_then_filled(self):
        st = {}
        AC.no_chase_track(self._rows(), st, "2026-12-23", True, 10_000, CFG)
        self.assertIn("X", st["open"])
        m = AC.no_chase_track(self._rows(low=98.5), st, "2026-12-24", True, 10_000, CFG)
        self.assertEqual(m["filled"], 1)
        self.assertNotIn("X", st["open"])

    def test_same_bar_counted_once(self):
        st = {}
        AC.no_chase_track(self._rows(), st, "2026-12-23", True, 10_000, CFG)
        AC.no_chase_track(self._rows(), st, "2026-12-23", True, 10_000, CFG)
        self.assertEqual(st["open"]["X"]["bars"], 0)

    def test_missed_after_track_days(self):
        st, cfg = {}, {"entry": dict(DEFAULTS["entry"], track_days=2)}
        AC.no_chase_track(self._rows(p=100.0), st, "2026-12-21", True, 10_000, cfg)
        AC.no_chase_track(self._rows(p=104.0), st, "2026-12-22", True, 10_000, cfg)
        m = AC.no_chase_track(self._rows(p=110.0), st, "2026-12-23", True, 10_000, cfg)
        self.assertEqual(m["missed"], 1)
        self.assertEqual(st["done"][0]["chg_pct"], 10.0)

    def test_tier_a_waiting_long(self):
        st = {"wait": {"X": "2026-11-01"}}
        m = AC.no_chase_track(self._rows(chase=False), st, "2026-12-24", True, 10_000, CFG)
        self.assertEqual(m["waiting_long"][0]["t"], "X")
        self.assertIn("รอย่อมา", m["waiting_long_text"][0])

    def test_wait_reset_when_buy_shows(self):
        st = {"wait": {"X": "2026-11-01"}}
        AC.no_chase_track(self._rows(chase=False, shown=True), st, "2026-12-24", True, 10_000, CFG)
        self.assertNotIn("X", st["wait"])
