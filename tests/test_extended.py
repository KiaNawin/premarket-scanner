"""'Allowed to add, but wait for a pullback' when price is stretched above its supports."""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portfolio_stage import accumulate as AC  # noqa: E402
from portfolio_stage import gate_export as GE  # noqa: E402
from portfolio_stage.config import load_config  # noqa: E402
import telegram_notify as TG  # noqa: E402


class Extended(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()

    def test_thresholds(self):
        self.assertIsNone(AC.extension(105, 100, 4, 100, self.cfg))                 # 1.25 ATR, 5 %
        e = AC.extension(110, 100, 4, 100, self.cfg)                                # 2.5 ATR
        self.assertIn("EMA21 2.5×ATR", e["text"])
        e = AC.extension(112, 110, 10, 100, self.cfg)                               # 0.2 ATR but +12 % vs SMA10w
        self.assertIn("SMA10w 12%", e["text"])
        self.assertIsNone(AC.extension(None, 100, 4, 100, self.cfg))

    def test_daily_signal_hidden_and_alert_line(self):
        gate = AC.add_gate(2, None)
        gate["extended"] = AC.extension(110, 100, 4, 100, self.cfg)
        de = AC.daily_entry({"base_tight": {"ok": True}}, gate)
        self.assertFalse(de["shown"])
        self.assertIn("รอย่อ", de["hidden_reason"])
        p = GE.build_payload({"NVDA": {"tier": "A", "stage": 2, "add_gate": gate, "daily_entry": de}}, "2026-12-03")
        self.assertIn("ext", p["t"]["NVDA"])
        self.assertNotIn("sig", p["t"]["NVDA"])
        line = TG.invest_line("NVDA", p, today=dt.date(2026, 12, 3))
        self.assertIn("⏳ ผ่านเกณฑ์เติม แต่ราคายืด — รอย่อ", line)
        self.assertNotIn("✅", line)

    def test_not_extended_unchanged(self):
        gate = AC.add_gate(2, None)
        gate["extended"] = None
        p = GE.build_payload({"X": {"stage": 2, "add_gate": gate, "daily_entry": AC.daily_entry({}, gate)}}, "2026-12-03")
        self.assertIn("🟡 ผ่านเกณฑ์เติม — ยังไม่มีจุดเติม", TG.invest_line("X", p, today=dt.date(2026, 12, 3)))


if __name__ == "__main__":
    unittest.main()
