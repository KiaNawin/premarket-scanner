"""🧭 thesis check + ⚖️ tier C trim order (user 25 Dec 2026)."""
import unittest

from portfolio_stage import thesis as TH

M = {"thesis": "ยา GLP-1", "thesis_rev_floor": "15", "thesis_watch": "ราคายา"}


def row(**kw):
    r = {"tier": "A", "p": 100.0, "quality_pct": 95.0, "growth_trend": {"yoy": [{"yoy_pct": 30}, {"yoy_pct": 40}]},
         "est_sig": {"sharp_cut": False, "beat": {"history": [{"eps_actual": 2, "eps_est": 1}]}}, "debt": {"nd_ebitda": 0.5}}
    r.update(kw)
    return r


class Check(unittest.TestCase):
    def test_no_thesis_no_check(self):
        self.assertIsNone(TH.check(row(), {}))

    def test_ok(self):
        th = TH.check(row(), M)
        self.assertTrue(th["ok"])
        self.assertEqual(th["rev_floor"], 15.0)

    def test_revenue_below_floor_two_quarters(self):
        th = TH.check(row(growth_trend={"yoy": [{"yoy_pct": 12}, {"yoy_pct": 13}, {"yoy_pct": 40}]}), M)
        self.assertEqual([b["k"] for b in th["broken"]], ["ก"])
        self.assertIn("ทบทวน", th["line"])
        self.assertIn("ไม่บังคับขาย", th["line"])

    def test_one_quarter_below_is_fine(self):
        self.assertTrue(TH.check(row(growth_trend={"yoy": [{"yoy_pct": 12}, {"yoy_pct": 20}]}), M)["ok"])

    def test_estimates_misses_quality_debt(self):
        r = row(est_sig={"sharp_cut": False, "beat": {"history": [{"eps_actual": 1, "eps_est": 2},
                                                                 {"eps_actual": 1, "eps_est": 1.5}]}},
                quality_pct=75.0, debt={"nd_ebitda": 3.5})
        self.assertEqual([b["k"] for b in TH.check(r, M)["broken"]], ["ข", "ค", "ง"])

    def test_lender_skips_debt(self):
        self.assertTrue(TH.check(row(lender=True, debt={"nd_ebitda": 9}), M)["ok"])


class Asym(unittest.TestCase):
    def test_tier_c(self):
        a = TH.asym({"tier": "C", "p": 100, "weekly_levels": {"stop": 90}, "accumulate": {"low": 70},
                     "valuation": {"target_mean": 120}})
        self.assertEqual((a["down_pct"], a["worst_pct"], a["up_pct"], a["r"]), (-10.0, -30.0, 20.0, 2.0))

    def test_tier_a_none(self):
        self.assertIsNone(TH.asym({"tier": "A", "p": 100}))


class TrimOrder(unittest.TestCase):
    def test_order_and_amounts(self):
        rows = {
            "AX": {"tier": "C", "value": 300, "asym": {"r": 2.0, "up_pct": 17, "down_pct": -9}},
            "RB": {"tier": "C", "value": 240, "asym": {"r": -1.15, "up_pct": -12, "down_pct": -10},
                   "sell_at": {"text": "ขายได้ที่ราคาตอนนี้"}},
            "TS": {"tier": "C", "value": 300, "asym": {"r": 0.2, "up_pct": 3, "down_pct": -13}},
            "NV": {"tier": "A", "value": 5000},
        }
        to = TH.trim_order(rows, 10000, 7.0)           # tier C 8.4% → over $140
        self.assertEqual(to["order"], ["RB", "TS", "AX"])
        self.assertEqual([x["cut_usd"] for x in to["items"]], [140, 0, 0])
        self.assertIn("ขายได้ที่ราคาตอนนี้", to["lines"][0])

    def test_under_cap_holds(self):
        to = TH.trim_order({"C1": {"tier": "C", "value": 100, "asym": {"r": 1}}}, 10000, 7.0)
        self.assertEqual(to["over_usd"], 0)
        self.assertIn("ถือต่อ", to["lines"][0])


if __name__ == "__main__":
    unittest.main()
