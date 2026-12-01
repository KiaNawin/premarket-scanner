"""Corporate credit spreads: status levels, CCC−BB gap, divergence vs SPY, alerts only when new."""
import os
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portfolio_stage import credit as CR  # noqa: E402
from portfolio_stage.config import load_config  # noqa: E402

IDX = pd.bdate_range(end="2026-12-01", periods=300)


def flat(v, jump=0.0, days=21):
    """Spread in % (as FRED gives it); `jump` in % spread evenly over the last `days`."""
    x = np.full(len(IDX), v, dtype=float)
    if jump:
        x[-days:] += np.linspace(jump / days, jump, days)
    return pd.Series(x, index=IDX)


def calm():
    return {"HY": flat(3.0), "BB": flat(1.8), "B": flat(3.0), "CCC": flat(8.0), "BBB": flat(1.0), "AAA": flat(4.8)}


class Credit(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()

    def test_calm(self):
        res = CR.analyze(calm(), self.cfg, spy=flat(700))
        self.assertEqual(res["status"], "ปกติ")
        self.assertEqual(res["spreads"]["HY"]["last_bp"], 300)
        self.assertEqual(res["ccc_bb_gap"]["now_bp"], 620)
        self.assertEqual(res["aaa_yield"]["last"], 4.8)
        self.assertFalse(res["divergence"])
        self.assertEqual(CR.alerts(res, res, self.cfg), [])
        self.assertEqual(CR.alerts(res, None, self.cfg), [])                 # first run: nothing

    def test_ccc_only_is_tight_not_warning(self):
        s = calm()
        s["CCC"] = flat(8.0, jump=2.0)                                       # +200bp in the weakest names only
        res = CR.analyze(s, self.cfg)
        self.assertEqual(res["status"], "ตึงตัว")
        self.assertTrue(any("CCC−BB" in w for w in res["status_why"]))

    def test_spreading_to_bb_and_bbb_is_warning(self):
        s = calm()
        s["HY"], s["BB"], s["BBB"] = flat(3.0, 0.6), flat(1.8, 0.5), flat(1.0, 0.3)
        old = CR.analyze(calm(), self.cfg)
        new = CR.analyze(s, self.cfg)
        self.assertEqual(new["status"], "เตือน")
        al = CR.alerts(new, old, self.cfg)
        self.assertTrue(any("ปกติ → เตือน" in a for a in al))
        self.assertTrue(any("BBB" in a and "1 ปี" in a for a in al))
        back = CR.alerts(old, new, self.cfg)
        self.assertTrue(any("คลายตัวลง" in a for a in back))

    def test_hy_level_crisis(self):
        s = calm()
        s["HY"] = flat(7.5)
        self.assertEqual(CR.analyze(s, self.cfg)["status"], "วิกฤต")
        s["HY"] = flat(5.5)
        self.assertEqual(CR.analyze(s, self.cfg)["status"], "เตือน")

    def test_divergence(self):
        s = calm()
        s["HY"] = flat(3.0, 0.9)                                             # +90bp, SPY still at its high
        old = CR.analyze(calm(), self.cfg, spy=flat(700))
        new = CR.analyze(s, self.cfg, spy=flat(700))
        self.assertTrue(new["divergence"])
        self.assertTrue(any("หุ้นยังไม่รับรู้" in a for a in CR.alerts(new, old, self.cfg)))
        down = CR.analyze(s, self.cfg, spy=flat(700, -100))                  # SPY already -14 %: no flag
        self.assertFalse(down["divergence"])

    def test_summary_site_and_message(self):
        res = CR.analyze(calm(), self.cfg, spy=flat(700))
        lines = CR.summary_lines(res)
        self.assertIn("Credit spread", lines[0])
        self.assertIn("HY 300 (+0)", lines[1])
        site = CR.site_payload(calm(), res, flat(700))
        self.assertGreater(len(site["history"]["HY"]), 200)
        self.assertEqual(site["history"]["HY"][-1][1], 300)
        self.assertIn("SPY", site["history"])
        self.assertEqual(CR.summary_lines({}), [])
        from portfolio_stage import notify as N
        msg = N.build_message({"as_of": "2026-12-02", "total_value": 1000, "positions": 1, "credit": res}, [], {})
        self.assertIn("💳 Credit spread", msg)

    def test_missing_series(self):
        res = CR.analyze({"HY": flat(3.0)}, self.cfg, {"BB": "FRED HTTPError"})
        self.assertEqual(res["status"], "ปกติ")
        self.assertIsNone(res["ccc_bb_gap"])
        self.assertEqual(CR.analyze({}, self.cfg)["status"], None)


if __name__ == "__main__":
    unittest.main()
