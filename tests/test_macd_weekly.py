"""Weekly MACD (information only, 7 ธ.ค.): states, alert lines, 🏦 line."""
import datetime as dt
import json
import os
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from portfolio_stage import accumulate as AC                      # noqa: E402
from portfolio_stage import gate_export as GX                     # noqa: E402
from portfolio_stage.config import DEFAULTS                       # noqa: E402
import telegram_notify as TG                                      # noqa: E402


def daily(closes_weekly):
    """Daily bars (5 per week) that close each Friday at the given weekly closes."""
    days = pd.bdate_range("2025-01-06", periods=5 * len(closes_weekly))
    c = np.repeat(np.asarray(closes_weekly, dtype=float), 5)
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": 1e6}, index=days)


class TestWeeklyMacd(unittest.TestCase):
    cfg = DEFAULTS

    def state(self, weekly):
        df = daily(weekly)
        out, why = AC.weekly_macd(df, df.index[-1].date(), self.cfg)
        self.assertIsNone(why)
        return out

    def test_uptrend_strong_then_fading(self):
        up = list(np.linspace(50, 150, 60))
        self.assertIn(self.state(up)["state"], ("strong", "fading"))
        self.assertGreater(self.state(up)["macd"], 0)

    def test_pullback_is_weak(self):
        w = list(np.linspace(50, 150, 50)) + list(np.linspace(150, 120, 8))
        out = self.state(w)
        self.assertLess(out["hist"], 0)
        self.assertIn(out["state"], ("weak", "cross_down"))

    def test_turn_up_after_pullback(self):
        base = list(np.linspace(50, 150, 50)) + list(np.linspace(150, 120, 8))
        seen = []
        for k in range(1, 12):
            seen.append(self.state(base + list(np.linspace(122, 122 + 4 * k, k)))["state"])
        self.assertIn("weak_rising", seen)                      # histogram negative but rising first …
        self.assertIn("cross_up", seen)                         # … then turns positive
        self.assertLess(seen.index("weak_rising"), seen.index("cross_up"))

    def test_short_history(self):
        df = daily(list(range(20)))
        out, why = AC.weekly_macd(df, df.index[-1].date(), self.cfg)
        self.assertIsNone(out)
        self.assertIn("needs 35", why)

    def test_disabled(self):
        df = daily(list(np.linspace(50, 150, 60)))
        out, why = AC.weekly_macd(df, df.index[-1].date(), {"macd_w": {"enabled": False}})
        self.assertIsNone(out)


class TestMacdMessages(unittest.TestCase):
    def test_alert_only_on_new_week_cross(self):
        new = {"A": {"macd_w": {"week": "2026-12-11", "state": "cross_up"}},
               "B": {"macd_w": {"week": "2026-12-11", "state": "cross_down"}},
               "C": {"macd_w": {"week": "2026-12-04", "state": "cross_up"}},     # same week as before -> no repeat
               "D": {"macd_w": {"week": "2026-12-11", "state": "weak"}}}
        old = {"A": {"macd_w": {"week": "2026-12-04", "state": "weak_rising"}},
               "B": {"macd_w": {"week": "2026-12-04", "state": "fading"}},
               "C": {"macd_w": {"week": "2026-12-04", "state": "cross_up"}},
               "D": {"macd_w": {"week": "2026-12-04", "state": "weak"}}}
        lines = AC.macd_alert_lines(new, old)
        self.assertEqual(len(lines), 2)
        self.assertIn("ตัดขึ้น: **A**", lines[0])
        self.assertIn("ตัดลง: **B**", lines[1])
        self.assertEqual(AC.macd_alert_lines(new, {}), [])               # first run with the field: quiet

    def test_invest_line_shows_note_but_keeps_label(self):
        rows = {"RBRK": {"tier": "B", "stage": 2, "add_gate": {"allowed": True, "by": "Stage 2 รายสัปดาห์"},
                         "daily_entry": {"signal": None, "shown": False},
                         "weekly_levels": {"near": False, "support": {"lo": 99.22, "hi": 106.78}},
                         "macd_w": {"state": "weak_rising", "text": AC.MACD_TEXT["weak_rising"]}},
                "PANW": {"tier": "A", "stage": 2, "add_gate": {"allowed": True, "by": "Stage 2 รายสัปดาห์"},
                         "daily_entry": {"signal": None, "shown": False},
                         "macd_w": {"state": "strong", "text": AC.MACD_TEXT["strong"]}}}
        gate = TG.load_invest_gate(json.dumps(GX.build_payload(rows, "2026-12-07")))
        s = TG.invest_line("RBRK", gate, dt.date(2026, 12, 7))
        self.assertIn("🟡 ผ่านเกณฑ์เติม", s)
        self.assertIn("📉 แรงส่งรายสัปดาห์อ่อน แต่กำลังฟื้น", s)
        self.assertNotIn("mw", gate["t"]["PANW"])                        # "strong" is not worth a word


if __name__ == "__main__":
    unittest.main()
