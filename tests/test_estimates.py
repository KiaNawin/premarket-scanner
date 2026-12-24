import datetime as dt
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from portfolio_stage import estimates as ES  # noqa: E402

AS_OF = dt.date(2026, 12, 24)
CFG = {"estimates": dict(ES.DEFAULTS), "paths": {"cache": tempfile.mkdtemp()}}


def rows(*q):
    """(date, est, actual, surprise) -> earnings rows like events.earnings_rows"""
    return [{"date": d, "when": "", "eps_est": e, "eps_actual": a, "surprise_pct": s} for d, e, a, s in q]


def est(cur, d30, d90, up=None, down=None, period="+1y"):
    rv = {} if up is None and down is None else {period: {"upLast30days": up, "downLast30Days": down}}
    return {"trend": {period: {"current": cur, "7daysAgo": cur, "30daysAgo": d30, "60daysAgo": d30, "90daysAgo": d90}},
            "revisions": rv, "error": None}


class TestEstimates(unittest.TestCase):
    def test_beat_record_counts_last_four_reported_only(self):
        r = rows(("2027-01-28", 1.2, None, None),          # upcoming — ignored
                 ("2026-10-29", 1.0, 1.1, 10.0), ("2026-07-30", 0.9, 0.95, 5.6),
                 ("2026-04-30", 0.8, 0.78, -2.5), ("2026-01-29", 0.7, 0.75, 7.1), ("2025-10-30", 0.6, 0.7, 16.7))
        b = ES.beat_record(r, AS_OF, 4)
        self.assertEqual((b["quarters"], b["beats"]), (4, 3))
        self.assertEqual(b["last"]["date"], "2026-10-29")
        self.assertAlmostEqual(b["avg_surprise_pct"], 5.0, places=1)

    def test_surprise_computed_when_missing(self):
        b = ES.beat_record(rows(("2026-10-29", 2.0, 2.2, None)), AS_OF, 4)
        self.assertEqual(b["last"]["surprise_pct"], 10.0)

    def test_direction_up_down_flat(self):
        r = rows(("2026-10-29", 1.0, 1.1, 10.0))
        self.assertEqual(ES.signal(r, est(5.3, 5.0, 4.8, up=10, down=1), AS_OF, CFG)["direction"], "up")
        s = ES.signal(r, est(4.6, 5.0, 5.2, up=1, down=9), AS_OF, CFG)
        self.assertEqual(s["direction"], "down")
        self.assertTrue(s["sharp_cut"])                     # -8% in 30 days
        self.assertEqual(ES.signal(r, est(5.05, 5.0, 5.0, up=2, down=2), AS_OF, CFG)["direction"], "flat")
        # small fall but more cuts than raises -> down, not sharp
        s = ES.signal(r, est(4.95, 5.0, 5.0, up=1, down=4), AS_OF, CFG)
        self.assertEqual((s["direction"], s["sharp_cut"]), ("down", False))

    def test_negative_eps_narrowing_loss_counts_as_raise(self):
        s = ES.signal([], est(-0.5, -1.0, -1.2), AS_OF, CFG)
        self.assertEqual(s["revision"]["chg_30d_pct"], 50.0)
        self.assertEqual(s["direction"], "up")

    def test_current_year_fallback_and_thai_text(self):
        s = ES.signal(rows(("2026-10-29", 1.0, 0.9, -10.0)), est(3.0, 3.0, 3.1, period="0y"), AS_OF, CFG)
        self.assertEqual(s["revision"]["period"], "0y")
        self.assertTrue(s["miss_last"])
        self.assertIn("ชนะคาด 0/1", s["text"])
        self.assertIn("ประมาณการ EPS ปีนี้", s["text"])

    def test_nothing_available(self):
        self.assertIsNone(ES.signal([], {"trend": {}, "revisions": {}}, AS_OF, CFG))

    def test_watch_lines(self):
        r = rows(("2026-10-29", 1.0, 0.9, -10.0))
        data = {"AAA": {"tier": "B", "est_sig": ES.signal(r, est(5.0, 5.0, 5.0), AS_OF, CFG)},
                "BBB": {"tier": "A", "est_sig": ES.signal(rows(("2026-10-29", 1.0, 1.1, 10.0)),
                                                         est(4.0, 5.0, 5.0, up=0, down=8), AS_OF, CFG)},
                "CCC": {"tier": "A", "est_sig": None}}
        lines = ES.watch_lines(data)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("BBB (A)"))     # tier A first
        self.assertIn("-20.0%", lines[0])
        self.assertIn("ต่ำกว่าคาด", lines[1])

    def test_frame_and_column_case(self):
        import pandas as pd
        df = pd.DataFrame({"upLast30days": [3], "downLast30Days": [1]}, index=["+1y"])
        f = ES._frame(df)
        self.assertEqual(ES._col(f["+1y"], "downLast30days"), 1)


if __name__ == "__main__":
    unittest.main()
