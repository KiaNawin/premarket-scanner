"""Sector-rotation web page data (tools/build_sector_site.py)."""
import datetime as dt
import os
import sys
import unittest

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build_sector_site as B  # noqa: E402
from portfolio_stage.config import load_config  # noqa: E402

IDX = pd.bdate_range(end="2026-11-30", periods=400)


def px(drift, seed):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(drift, .01, len(IDX))))
    return pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1e6}, index=IDX)


class Build(unittest.TestCase):
    def test_build(self):
        cfg = load_config()
        prices = {"SPY": px(.0004, 1), "XLK": px(.0012, 2), "XLE": px(-.0008, 3)}
        out = B.build(prices, {"XLK": "Technology", "XLE": "Energy", "XLU": "Utilities"}, "SPY", cfg,
                      now=dt.datetime(2026, 11, 30, 18, 0, tzinfo=B.ET))
        rows = {r["etf"]: r for r in out["rows"]}
        self.assertEqual(out["data_through"], "2026-11-30")
        self.assertEqual(rows["XLU"]["error"], "ไม่มีข้อมูลราคา")
        k = rows["XLK"]
        self.assertEqual(len(k["path"]), B.KEEP_DAYS)
        self.assertEqual(len(k["path"][0]), 5)
        self.assertIn(k["quadrant"], B.QUAD.values())
        self.assertEqual(k["quadrant"], B.quadrant(k["rs_ratio"], k["rs_momentum"]))
        self.assertGreater(k["returns"]["13w"]["ex"], rows["XLE"]["returns"]["13w"]["ex"])
        self.assertIn(k["stage"], (1, 2, 3, 4))
        self.assertEqual(k["name_th"], "เทคโนโลยี")

    def test_quadrant(self):
        self.assertEqual(B.quadrant(101, 99), "Weakening")
        self.assertEqual(B.quadrant(99, 101), "Improving")
        self.assertIsNone(B.quadrant(None, 100))


if __name__ == "__main__":
    unittest.main()
