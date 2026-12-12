import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portfolio_stage import rdcf as RD  # noqa: E402
from portfolio_stage.config import DEFAULTS  # noqa: E402

B = 1e9


def fin(fcf_q=(25, 25, 25, 25), sbc_q=(5, 5, 5, 5), rev_a=(400, 350, 300, 250), fcf_a=(100, 90, 80, 70),
        sbc_a=(20, 18, 16, 14), cash=50, debt=30):
    s = lambda xs: [None if x is None else x * B for x in xs]
    return {"quarterly": {"cashflow": {"fcf": s(fcf_q), "sbc": s(sbc_q) if sbc_q else None},
                          "balance": {"cash": s([cash]), "total_debt": s([debt]), "shares": [1e9]},
                          "income": {"revenue": s([100, 100, 100, 100])}},
            "annual": {"cashflow": {"fcf": s(fcf_a), "sbc": s(sbc_a) if sbc_a else None},
                       "income": {"revenue": s(rev_a)}}}


class TestRDCF(unittest.TestCase):
    def test_roundtrip(self):
        # value a business at 12% growth, then check the solver finds 12% back
        r, tg, n = 0.09, 0.03, 10
        target = RD.model_value(80 * B, 0.12, r, tg, n)
        g, why = RD.implied_growth(80 * B, target, r, tg, n)
        self.assertIsNone(why)
        self.assertAlmostEqual(g, 0.12, places=4)

    def test_owner_fcf_and_tier_rate(self):
        ev = RD.model_value(80 * B, 0.10, 0.09, 0.03, 10)
        mcap = ev - 30 * B + 50 * B                         # EV = mcap + debt − cash
        d, why = RD.reverse_dcf(fin(), 100.0, mcap, "A", DEFAULTS)
        self.assertIsNone(why)
        self.assertEqual((d["kind"], d["owner_fcf"], d["rate_pct"]), ("fcf", 80 * B, 9.0))
        self.assertAlmostEqual(d["implied_growth_pct"], 10.0, places=1)
        lo, hi = d["implied_range_pct"]
        self.assertLess(lo, d["implied_growth_pct"])
        self.assertGreater(hi, d["implied_growth_pct"])
        self.assertEqual(d["hist_basis"], "รายได้ย้อนหลัง 3 ปี")
        self.assertAlmostEqual(d["hist_growth_pct"], ((400 / 250) ** (1 / 3) - 1) * 100, places=1)
        self.assertEqual(d["verdict"], "cheap")             # 10% vs ~17% achieved
        self.assertIn("🟢 ตลาดคาดต่ำกว่าที่ทำได้", d["text"])
        self.assertEqual(RD.reverse_dcf(fin(), 100.0, mcap, "C", DEFAULTS)[0]["rate_pct"], 11.0)

    def test_no_sbc_no_result(self):
        d, why = RD.reverse_dcf(fin(sbc_q=None, sbc_a=None), 100.0, 2000 * B, "A", DEFAULTS)
        self.assertIsNone(d)
        self.assertIn("SBC", why)

    def test_annual_pair_when_quarter_missing(self):
        d, _ = RD.reverse_dcf(fin(sbc_q=(5, None, 5, 5)), 100.0, 2000 * B, "A", DEFAULTS)
        self.assertEqual((d["basis"], d["fcf_ttm"], d["sbc_ttm"]), ("งบปีล่าสุด", 100 * B, 20 * B))

    def test_revenue_fallback(self):
        d, _ = RD.reverse_dcf(fin(sbc_q=(30, 30, 30, 30)), 100.0, 2000 * B, "B", DEFAULTS)
        self.assertEqual(d["kind"], "revenue")
        self.assertEqual(d["base"], 400 * B * 0.15)
        self.assertIn("ใช้รายได้แทน", d["text"])

    def test_fx(self):
        ev = RD.model_value(80 * B, 0.10, 0.09, 0.03, 10)
        mcap_local = ev - 30 * B + 50 * B
        d, _ = RD.reverse_dcf(fin(), 100.0, mcap_local / 32, "A", DEFAULTS, fx=32.0, fin_ccy="TWD")
        self.assertAlmostEqual(d["implied_growth_pct"], 10.0, places=1)
        self.assertEqual(d["currency"], "TWD")
        self.assertEqual(RD.reverse_dcf(fin(), 100.0, 1e12, "A", DEFAULTS, fx=None, fin_ccy="TWD")[0], None)

    def test_currency_mismatch_guard(self):
        # TWD statements, USD market cap, no FX applied → EV ≤ 0 → no result instead of "growth > 150%"
        d, why = RD.reverse_dcf(fin(cash=5000, debt=10), 100.0, 1000 * B, "A", DEFAULTS)
        self.assertIsNone(d)
        self.assertIn("EV ≤ 0", why)

    def test_cyclical(self):
        self.assertFalse(RD._cyclical([100, 80, 60, 40]))         # steady grower (newest first)
        self.assertTrue(RD._cyclical([100, -20, 60, 40]))         # went negative
        self.assertTrue(RD._cyclical([100, 30, 90, 40]))          # fell to under half an earlier year

    def test_fx_same_currency(self):
        self.assertEqual(RD.fx_rate("USD", "USD"), 1.0)


if __name__ == "__main__":
    unittest.main()
