"""US Treasury yields: levels, fast rises, curve, alerts only when new."""
import os
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portfolio_stage import rates as RT  # noqa: E402
from portfolio_stage.config import load_config  # noqa: E402

IDX = pd.bdate_range(end="2026-12-01", periods=300)


def flat(v, jump=0.0, days=5):
    x = np.full(len(IDX), v, dtype=float)
    if jump:
        x[-days:] += np.linspace(jump / days, jump, days)
    return pd.Series(x, index=IDX)


class Rates(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()

    def test_calm(self):
        res = RT.analyze({"3M": flat(4.0), "2Y": flat(3.8), "10Y": flat(4.2), "30Y": flat(4.6)}, self.cfg)
        self.assertEqual(res["status"], "ปกติ")
        self.assertEqual(res["tenors"]["10Y"]["chg_5d_bp"], 0)
        self.assertEqual(res["curve"]["10Y-2Y"]["now_bp"], 40)
        self.assertFalse(res["curve"]["10Y-2Y"]["inverted"])
        self.assertEqual(RT.alerts(res, res, self.cfg), [])
        self.assertEqual(RT.alerts(res, None, self.cfg), [])                 # first run: nothing

    def test_fast_rise_and_level(self):
        old = RT.analyze({"2Y": flat(4.9), "10Y": flat(5.1)}, self.cfg)
        new = RT.analyze({"2Y": flat(4.9), "10Y": flat(5.1, jump=0.25)}, self.cfg)
        self.assertEqual(new["tenors"]["10Y"]["chg_5d_bp"], 25)
        self.assertEqual(new["status"], "เฝ้าระวัง")
        self.assertTrue(any("ใน 5 วัน" in w for w in new["status_why"]))
        al = RT.alerts(new, old, self.cfg)
        self.assertTrue(any("ขึ้นเร็ว +25bp ใน 5 วัน" in a for a in al))
        self.assertTrue(any("ขึ้นเหนือ 5.25%" in a for a in al))
        self.assertTrue(any("สูงสุดในรอบ 52 สัปดาห์" in a for a in al))

    def test_inversion_alert(self):
        old = RT.analyze({"2Y": flat(4.0), "10Y": flat(4.2)}, self.cfg)
        new = RT.analyze({"2Y": flat(4.4), "10Y": flat(4.2)}, self.cfg)
        self.assertTrue(new["curve"]["10Y-2Y"]["inverted"])
        self.assertTrue(any("กลับหัว" in a for a in RT.alerts(new, old, self.cfg)))

    def test_summary_and_site(self):
        ser = {"3M": flat(4.0), "2Y": flat(3.8), "10Y": flat(4.2), "30Y": flat(4.6)}
        res = RT.analyze(ser, self.cfg)
        lines = RT.summary_lines(res)
        self.assertIn("Bond yield สหรัฐ", lines[0])
        self.assertIn("10Y 4.20%", lines[1])
        site = RT.site_payload(ser, res)
        self.assertEqual([p[0] for p in site["curves"]["now"]], ["3M", "2Y", "10Y", "30Y"])
        self.assertGreater(len(site["history"]["10Y"]), 200)
        self.assertEqual(RT.summary_lines({}), [])

    def test_morning_message_block(self):
        from portfolio_stage import notify as N
        res = RT.analyze({"2Y": flat(3.8), "10Y": flat(4.2)}, self.cfg)
        meta = {"as_of": "2026-12-02", "total_value": 1000, "positions": 1, "rates": res}
        msg = N.build_message(meta, [("Bond yield", "**10Y** ขึ้นเหนือ 5.25% (เฝ้าระวัง) — ตอนนี้ 5.30%")], {})
        self.assertIn("🏛 Bond yield สหรัฐ", msg)
        self.assertIn("<b>10Y</b> ขึ้นเหนือ", msg)


class TwoYear(unittest.TestCase):
    CSV = ('Date,"1 Mo","3 Mo","2 Yr","10 Yr"\n12/01/2026,4.30,4.21,4.62,5.05\n'
           '11/28/2026,4.29,4.20,4.55,4.92\n11/26/2026,4.28,,4.50,4.90\n')

    def test_parse_treasury(self):
        s = RT.parse_treasury(self.CSV, "2 Yr")
        self.assertEqual(list(s.values), [4.50, 4.55, 4.62])
        self.assertEqual(s.index[-1].strftime("%Y-%m-%d"), "2026-12-01")

    def test_parse_xml(self):
        xml = ('<feed><entry><content><m:properties><d:NEW_DATE m:type="Edm.DateTime">2026-11-28T00:00:00</d:NEW_DATE>'
               '<d:BC_2YEAR m:type="Edm.Double">4.55</d:BC_2YEAR></m:properties></content></entry>'
               '<entry><content><m:properties><d:NEW_DATE m:type="Edm.DateTime">2026-12-01T00:00:00</d:NEW_DATE>'
               '<d:BC_2YEAR m:type="Edm.Double">4.62</d:BC_2YEAR></m:properties></content></entry></feed>')
        s = RT.parse_treasury_xml(xml, "BC_2YEAR")
        self.assertEqual(list(s.values), [4.55, 4.62])

    def test_fallback_order(self):
        from unittest import mock
        good = pd.Series(np.full(300, 4.6), index=IDX)
        with mock.patch.object(RT, "fetch_treasury", side_effect=TimeoutError), \
             mock.patch.object(RT, "fetch_fred", return_value=good), \
             mock.patch("portfolio_stage.data._download", return_value={}):
            out, err = RT.fetch()
        self.assertIn("2Y", out)
        self.assertIn("ใช้ FRED", err["2Y"])
        with mock.patch.object(RT, "fetch_treasury", side_effect=TimeoutError), \
             mock.patch.object(RT, "fetch_fred", side_effect=TimeoutError), \
             mock.patch.object(RT, "_yahoo_one", return_value=None), \
             mock.patch("portfolio_stage.data._download", return_value={}):
            out, err = RT.fetch()
        self.assertNotIn("2Y", out)
        self.assertIn("Treasury TimeoutError", err["2Y"])


class FredApi(unittest.TestCase):
    def test_parse(self):
        js = {"observations": [{"date": "2026-11-28", "value": "3.10"}, {"date": "2026-11-27", "value": "."},
                               {"date": "2026-12-01", "value": "3.18"}]}
        s = RT.parse_fred_api(js)
        self.assertEqual(list(s.values), [3.10, 3.18])

    def test_key_used_then_csv_fallback(self):
        from unittest import mock

        class Resp:
            def __init__(self, code, js=None, text=""):
                self.status_code, self._js, self.text = code, js, text

            def json(self):
                return self._js
        calls = []

        def get(url, **kw):
            calls.append((url, (kw.get("params") or {}).get("api_key")))
            if "api.stlouisfed.org" in url:
                return Resp(200, {"observations": [{"date": "2026-12-01", "value": "3.2"}]})
            return Resp(500)
        with mock.patch.dict(os.environ, {"FRED_API_KEY": "abc"}), mock.patch("requests.get", side_effect=get):
            s = RT.fetch_fred("BAMLH0A0HYM2")
        self.assertEqual(float(s.iloc[-1]), 3.2)
        self.assertEqual(calls[0][1], "abc")
        with mock.patch.dict(os.environ, {"FRED_API_KEY": ""}), mock.patch("requests.get", side_effect=get):
            with self.assertRaises(RuntimeError) as cm:
                RT.fetch_fred("BAMLH0A0HYM2")
        self.assertIn("ไม่มี FRED_API_KEY", str(cm.exception))
        self.assertIn("CSV HTTP 500", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
