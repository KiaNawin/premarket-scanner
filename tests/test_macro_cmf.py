import datetime as dt
import os
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portfolio_stage import macro_calendar as MC  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import build_sector_site as B  # noqa: E402

BKK = MC.BKK


class TestMacro(unittest.TestCase):
    def test_bangkok_times(self):
        # CPI 10 Dec 2026 08:30 EST -> 20:30 Bangkok; FOMC 9 Dec 14:00 EST -> 02:00 Bangkok on 10 Dec
        ev = {e["kind"]: e for e in MC.upcoming(dt.datetime(2026, 12, 8, 5, 30, tzinfo=BKK), 7)}
        self.assertIn("พฤ. 10 ธ.ค. 20:30", ev["CPI"]["when_th"])
        self.assertIn("พฤ. 10 ธ.ค. 02:00", ev["FOMC"]["when_th"])
        # summer: CPI 14 Jul 2027 08:30 EDT -> 19:30
        self.assertIn("19:30", MC.th_when(next(e["at"] for e in MC.events() if e["at"].month == 7 and e["kind"] == "CPI")))

    def test_summary_lines(self):
        far = MC.summary_lines(dt.datetime(2026, 12, 4, 5, 30, tzinfo=BKK))
        self.assertEqual(len(far), 1)
        self.assertIn("อีก 6 วัน", far[0])
        near = MC.summary_lines(dt.datetime(2026, 12, 9, 5, 30, tzinfo=BKK))
        self.assertIn("พรุ่งนี้", near[0])
        self.assertIn("ใกล้ประกาศ", near[1])
        stale = MC.summary_lines(dt.datetime(2029, 1, 1, tzinfo=BKK))
        self.assertIn("อัปเดต", stale[0])

    def test_site_payload_sorted(self):
        p = MC.site_payload(dt.datetime(2026, 12, 4, tzinfo=BKK))
        self.assertEqual(len(p), 4)
        self.assertEqual([x["date"] for x in p], sorted(x["date"] for x in p))


class TestCMF(unittest.TestCase):
    def frame(self, close_pos):
        n = 40
        lo, hi = np.full(n, 99.0), np.full(n, 101.0)
        return pd.DataFrame({"High": hi, "Low": lo, "Close": lo + 2 * close_pos, "Volume": np.full(n, 1e6)},
                            index=pd.bdate_range("2026-01-01", periods=n))

    def test_extremes(self):
        self.assertAlmostEqual(B.cmf(self.frame(1.0)).iloc[-1], 1.0)
        self.assertAlmostEqual(B.cmf(self.frame(0.0)).iloc[-1], -1.0)
        self.assertAlmostEqual(B.cmf(self.frame(0.5)).iloc[-1], 0.0)

    def test_missing_columns(self):
        self.assertIsNone(B.cmf(pd.DataFrame({"Close": [1, 2]})))


if __name__ == "__main__":
    unittest.main()
