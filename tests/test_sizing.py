import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portfolio_stage import accumulate as AC, gate_export as GX  # noqa: E402
from portfolio_stage.config import DEFAULTS  # noqa: E402
import telegram_notify as TN  # noqa: E402


def row(**kw):
    r = {"p": 450.0, "stop": 426.0, "value": 800.0, "tier": "A",
         "add_gate": {"allowed": True, "extended": None},
         "weekly_levels": {"stop": 422.14},
         "daily_entry": {"signal": "weekly_support", "shown": True}}
    r.update(kw)
    return r


class TestSizing(unittest.TestCase):
    def test_risk_based(self):
        sz = AC.position_size(row(), 22000, DEFAULTS)     # 0.25% of 22,000 = $55 risk, weekly stop 422.14
        self.assertAlmostEqual(sz["risk_usd"], 55, delta=0.5)
        self.assertAlmostEqual(sz["usd"], 55 / (450 - 422.14) * 450, delta=1)
        self.assertEqual(sz["limited_by"], "risk")
        self.assertFalse(sz["half"])

    def test_daily_stop_for_daily_signal(self):
        r = row(daily_entry={"signal": "first_retest", "shown": True})
        self.assertEqual(AC.position_size(r, 22000, DEFAULTS)["stop"], 426.0)

    def test_half_when_little_room(self):
        r = row(daily_entry={"signal": "weekly_support", "shown": True, "note": "ติดแนวต้าน"})
        full = AC.position_size(row(), 22000, DEFAULTS)["usd"]
        sz = AC.position_size(r, 22000, DEFAULTS)
        self.assertTrue(sz["half"])
        self.assertAlmostEqual(sz["usd"], full / 2, delta=1)
        self.assertTrue(sz["text"].startswith("ไม้เล็ก"))

    def test_tier_cap(self):
        r = row(stop=449.0, weekly_levels={"stop": 449.0}, tier="C", value=500.0)  # tight stop → huge size
        sz = AC.position_size(r, 22000, DEFAULTS)                                # C cap 3% = $660 − 500 held
        self.assertEqual(sz["limited_by"], "cap")
        self.assertAlmostEqual(sz["usd"], 160, delta=0.5)

    def test_full(self):
        sz = AC.position_size(row(value=2000.0), 22000, DEFAULTS)              # A cap 8% = $1,760 < held
        self.assertEqual((sz["limited_by"], sz["usd"]), ("full", 0.0))

    def test_none_when_not_shown_or_extended(self):
        self.assertIsNone(AC.position_size(row(daily_entry={"signal": None, "shown": False}), 22000, DEFAULTS))
        self.assertIsNone(AC.position_size(row(add_gate={"allowed": True, "extended": {"text": "x"}}),
                                           22000, DEFAULTS))
        self.assertIsNone(AC.position_size(row(), None, DEFAULTS))

    def test_gate_and_alert_line(self):
        r = row()
        r["daily_entry"]["size"] = AC.position_size(r, 22000, DEFAULTS)
        pay = GX.build_payload({"MSFT": r}, "2026-12-05")
        self.assertIn("sz", pay["t"]["MSFT"])
        line = TN.invest_line("MSFT", pay)
        self.assertIn("📏", line)


if __name__ == "__main__":
    unittest.main()
