"""Quality v2 (claude/scanner-quality-v2.md, 13 ธ.ค. 2026): profitability with owner cash, growth capex 🏗,
net debt / EBITDA, 12 quarter-equivalent consistency, lenders, suggested tier and its state."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from portfolio_stage import quality as Q              # noqa: E402
from portfolio_stage.config import DEFAULTS           # noqa: E402

QP = ["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30"]
YP = ["2025-12-31", "2024-12-31", "2023-12-31", "2022-12-31"]
TECH = {"sector": "Technology", "industry": "Software - Infrastructure"}
B = 1e9


def fin(q: dict, y: dict, qp=QP, yp=YP) -> dict:
    """{line: [values newest first]} for quarters and years → Yahoo-shaped statements (details.py layout)."""
    def part(vals, per):
        out = {"income": {"periods": per}, "balance": {"periods": per}, "cashflow": {"periods": per}}
        for key, v in vals.items():
            kind, line = Q.QLINES[key]
            out[kind][line] = list(v)
        return out
    return {"quarterly": part(q, qp), "annual": part(y, yp)}


GOOG = fin({"rev": [127.577, 119.796, 109.896, 113.829, 102.346], "ni": [26.468, 112.193, 62.578, 34.455, 34.979],
            "opinc": [40.6, 40.8, 39.7, 35.9, 31.2], "ebitda": [50.7, 48.3, 47.5, 43.2, 39.0],
            "ocf": [42.29, 39.069, 45.79, 52.402, 48.414], "capex": [-51.355, -44.924, -35.674, -27.851, -23.953],
            "fcf": [-9.065, -5.855, 10.116, 24.551, 24.461], "sbc": [8.63, 7.957, 6.751, 7.071, 6.368],
            "shares": [12.294] * 5},
           {"rev": [402.8, 350.0, 307.4, 282.8], "ni": [132.2, 100.1, 73.8, 60.0], "fcf": [73.3, 72.8, 69.5, 60.0],
            "sbc": [25.0, 22.8, 22.5, 19.4], "shares": [12.09, 12.21, 12.46, 12.85]})
GOOG_FU = {"rev_growth_q_yoy": 0.246, "total_cash": 265.1 * B, "total_debt": 141.9 * B, "current_ratio": 2.8,
           "forward_pe": 26}


def scale(f: dict, k: float = B) -> dict:
    """Statements above are in billions to stay readable."""
    out = json.loads(json.dumps(f))
    for per in out.values():
        for st in per.values():
            for line, vals in st.items():
                if line != "periods":
                    st[line] = [None if v is None else v * k for v in vals]
    return out


class ProfitabilityAndCapex(unittest.TestCase):
    cfg = DEFAULTS

    def test_goog_growth_capex_on_uses_ocf(self):
        q, why, x = Q.v2(GOOG_FU, scale(GOOG), TECH, self.cfg)
        gc = x["growth_capex"]
        self.assertTrue(gc["on"], gc)
        self.assertAlmostEqual(gc["capex_pct_rev"], 33.9, places=1)
        self.assertGreater(gc["capex_growth_pct"], 30)
        self.assertIn("🏗", x["quality_notes"]["profitability"])
        self.assertIn("OCF−SBC", x["quality_notes"]["profitability"])
        self.assertEqual(q["profitability"], 5.0)            # net margin 50% + OCF−SBC 32%

    def test_tsla_no_revenue_growth_is_off(self):
        f = fin({"rev": [28, 22, 19, 25, 28], "ni": [1.4, 1.2, 0.4, 2.3, 1.4], "opinc": [1.6, 0.9, 0.4, 1.6, 2.7],
                 "ocf": [6.2, 2.5, 2.2, 4.8, 6.3], "capex": [-2.2, -2.4, -1.5, -2.8, -2.2],
                 "fcf": [4.0, 0.1, 0.7, 2.0, 4.1], "sbc": [0.7, 0.6, 0.6, 0.6, 0.6]},
                {"rev": [97.7, 96.8, 81.5, 53.8], "ni": [7.1, 15.0, 12.6, 5.5]})
        _, _, x = Q.v2({"rev_growth_q_yoy": 0.0, "total_cash": 37 * B, "total_debt": 13 * B}, scale(f), TECH, self.cfg)
        self.assertFalse(x["growth_capex"]["on"])
        self.assertIn(3, x["growth_capex"]["fail"])

    def test_nbis_one_off_gain_is_off(self):
        # net income TTM > 0 only because of one sale gain; operating loss → not "profitable growth capex"
        f = fin({"rev": [0.98, 0.58, 0.40, 0.23, 0.15], "ni": [-0.04, -0.19, 0.62, -0.27, -0.12],
                 "opinc": [-0.10, -0.20, -0.25, -0.30, -0.20], "ocf": [-0.27, 2.25, 2.26, 0.83, -0.08],
                 "capex": [-7.3, -5.66, -2.47, -2.06, -0.96], "sbc": [0.06, 0.10, 0.04, 0.02, 0.03]},
                {"rev": [0.53, 0.12, 0.0, 0.0], "ni": [-0.1, -0.6, -0.4, -0.3]})
        _, _, x = Q.v2({"rev_growth_q_yoy": 5.7}, scale(f), {"sector": "Communication Services",
                                                            "industry": "Internet Content & Information"}, self.cfg)
        self.assertFalse(x["growth_capex"]["on"])
        self.assertIn(4, x["growth_capex"]["fail"])

    def test_sbc_missing_still_scores(self):
        f = fin({"rev": [10, 10, 10, 10, 9], "ni": [1, 1, 1, 1, 1], "ocf": [2, 2, 2, 2, 2], "capex": [-1] * 5,
                 "fcf": [1, 1, 1, 1, 1]}, {"rev": [38, 35, 33, 30], "ni": [4, 3, 3, 3]})
        q, _, x = Q.v2({"total_cash": 5 * B, "total_debt": 1 * B}, scale(f), TECH, self.cfg)
        self.assertTrue(x["sbc_missing"])
        self.assertIn("ไม่มีบรรทัด SBC", x["quality_notes"]["profitability"])
        self.assertEqual(q["profitability"], 3.0)            # net 10% → 3 · FCF 10% → 3


class BalanceSheet(unittest.TestCase):
    cfg = DEFAULTS
    PAY = {"sector": "Financial Services", "industry": "Credit Services"}

    def card_network(self, cash, debt, ebitda_q, cr):
        f = fin({"rev": [9.0] * 5, "ni": [4.5] * 5, "ebitda": [ebitda_q] * 5, "fcf": [4.0] * 5, "sbc": [0.2] * 5},
                {"rev": [33, 29, 25, 22], "ni": [15, 13, 11, 10], "ebitda": [20, 17, 15, 13]})
        fu = {"total_cash": cash * B, "total_debt": debt * B, "debt_to_equity": 355.0, "current_ratio": cr}
        return Q.v2(fu, scale(f), self.PAY, self.cfg)

    def test_mastercard_buybacks_not_punished(self):
        q, _, x = self.card_network(10.5, 23.9, 5.5, 1.01)       # D/E 355% (v1 → 0) · net debt / EBITDA 0.6
        self.assertFalse(x["lender"])
        self.assertGreaterEqual(q["balance_sheet"], 4.0)
        self.assertIn("หนี้สุทธิ/EBITDA", x["quality_notes"]["balance_sheet"])

    def test_visa_like_current_ratio_penalty(self):
        q, _, _ = self.card_network(17.0, 25.0, 6.0, 0.9)        # 0.33× → 5, current ratio < 1 → 4.5
        self.assertEqual(q["balance_sheet"], 4.5)

    def test_ebitda_negative_with_net_debt_is_zero(self):
        f = fin({"rev": [1] * 5, "ni": [-0.1] * 5, "ebitda": [-0.05] * 5}, {"rev": [4, 3, 2, 1], "ni": [-1] * 4})
        bs, note, _ = Q.balance_sheet({"total_cash": 1 * B, "total_debt": 3 * B}, Q.periods(scale(f)["quarterly"]),
                                      Q.periods(scale(f)["annual"]), False, self.cfg)
        self.assertEqual(bs, 0.0)

    def test_sofi_is_lender_and_keeps_de(self):
        f = fin({"rev": [1.0, 0.9, 0.8, 0.8, 0.7], "ni": [0.1] * 5, "ocf": [-2] * 5, "fcf": [-2.1] * 5,
                 "sbc": [0.07] * 5}, {"rev": [2.7, 2.1, 1.6, 1.0], "ni": [0.5, 0.1, -0.3, -0.3]})
        q, _, x = Q.v2({"total_cash": 3 * B, "total_debt": 4 * B, "debt_to_equity": 40.0},
                       scale(f), self.PAY, self.cfg)
        self.assertTrue(x["lender"])
        self.assertEqual(q["balance_sheet"], 4.0)                # D/E 40% → 4
        self.assertIn("ปล่อยกู้", x["quality_notes"]["profitability"])
        self.assertIsNone(x["growth_capex"])
        self.assertIsNone(x["fcf_per_share"])


class Consistency(unittest.TestCase):
    cfg = DEFAULTS

    def test_units_and_cyclical(self):
        f = fin({"rev": [10, 9, 8, 7, 8.5], "ni": [1, 1, -1, 1, 1]},
                {"rev": [33, 40, 30, 25], "ni": [3, 4, 2, 1]})
        qs, ys = Q.periods(f["quarterly"]), Q.periods(f["annual"])
        s, info, why = Q.consistency(qs, ys, self.cfg)
        self.assertIsNone(why)
        self.assertEqual(info["basis"], "annual")
        self.assertEqual(info["profit_units"], 15)               # 3 quarters after FY2025 + 3 years × 4
        self.assertTrue(info["cyclical_rev"])                    # FY2025 revenue −17.5%
        self.assertEqual(s, Q.half(2.5 * info["profit_share"] + 2.5 * info["rev_up_share"]))

    def test_too_little_history_is_null(self):
        f = fin({"rev": [1, 1], "ni": [1, 1]}, {"rev": [], "ni": []}, qp=QP[:2], yp=[])
        s, _, why = Q.consistency(Q.periods(f["quarterly"]), [], self.cfg)
        self.assertIsNone(s)
        self.assertIn("needs 6", why)

    def test_half_rounds_up(self):
        self.assertEqual(Q.half(2.25), 2.5)
        self.assertEqual(Q.half(2.2), 2.0)


class SuggestedTierAndState(unittest.TestCase):
    cfg = DEFAULTS

    def test_rules(self):
        self.assertEqual(Q.suggest_tier(90, 30, 0.2, False, False, self.cfg)[0], "A")
        self.assertEqual(Q.suggest_tier(90, 30, 0.2, True, False, self.cfg)[0], "B")      # cyclical
        self.assertEqual(Q.suggest_tier(90, 5, 0.05, False, False, self.cfg)[0], "B")     # cash < 10%
        self.assertEqual(Q.suggest_tier(65, -5, 0.3, False, False, self.cfg)[0], "B")     # growth ≥ 20%
        self.assertEqual(Q.suggest_tier(65, -5, 0.1, False, False, self.cfg)[0], "C")
        self.assertEqual(Q.suggest_tier(85, None, 0.1, False, True, self.cfg)[0], "A")    # lender: no cash rule
        self.assertIsNone(Q.suggest_tier(None, 30, 0.2, False, False, self.cfg)[0])

    def test_mismatch_needs_two_earnings_quarters(self):
        st = {}
        x1 = {"_quarters": [{"period": "2026-06-30", "rev": 1}], "_latest_quarter": "2026-06-30", "growth_capex": None}
        self.assertFalse(Q.update_state(st, "X", x1, "B", "A", self.cfg)["tier_mismatch"])
        self.assertFalse(Q.update_state(st, "X", x1, "B", "A", self.cfg)["tier_mismatch"])   # same quarter again
        x2 = {**x1, "_latest_quarter": "2026-09-30"}
        self.assertTrue(Q.update_state(st, "X", x2, "B", "A", self.cfg)["tier_mismatch"])
        self.assertFalse(Q.update_state(st, "X", x2, "A", "A", self.cfg)["tier_mismatch"])

    def test_growth_capex_review_after_8_quarters(self):
        st = {}
        periods = [f"{y}-{m}" for y in (2025, 2026, 2027) for m in ("03-31", "06-30", "09-30", "12-31")][:9]
        for i, p in enumerate(periods):
            gc = {"on": True, "rev_growth_pct": 20.0}
            qs = [{"period": p, "rev": 100}]
            Q.update_state(st, "G", {"_quarters": qs, "_latest_quarter": p, "growth_capex": gc}, "A", "A", self.cfg)
        self.assertEqual(gc["since"], periods[0])
        self.assertEqual(gc["quarters_on"], 9)
        self.assertTrue(gc["review"])                            # growth 20% now = 20% at the start
        gc = {"on": False}
        Q.update_state(st, "G", {"_quarters": [], "_latest_quarter": "2027-06-30", "growth_capex": gc}, "A", "A",
                       self.cfg)
        self.assertNotIn("G", st["growth_capex"])

    def test_history_is_kept_and_merged(self):
        stored = {"2025-06-30": {"rev": 90.0}, "2025-03-31": {"rev": 85.0}}
        qs = Q.merge_history(stored, scale(GOOG, 1))
        self.assertEqual([r["period"] for r in qs][:2], ["2026-09-30", "2026-06-30"])
        self.assertEqual(qs[-1]["period"], "2025-03-31")
        self.assertEqual(qs[0]["rev"], 127.577)


class Validator(unittest.TestCase):
    def run_validator(self, rows):
        import datetime as dt
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        day = dt.date.today()
        while day.weekday() >= 5:
            day -= dt.timedelta(days=1)
        with tempfile.TemporaryDirectory() as d:
            ohlc = {"as_of": day.isoformat(), "tickers": {t: [[day.isoformat()] + [r["p"]] * 4 + [1]]
                                                          for t, r in list(rows.items()) + [("SPY", {"p": 1})]}}
            with open(os.path.join(d, "ohlc.json"), "w", encoding="utf-8") as f:
                json.dump(ohlc, f)
            with open(os.path.join(d, "portfolio_stage.json"), "w", encoding="utf-8") as f:
                json.dump({"meta": {}, "tickers": rows}, f)
            p = subprocess.run([sys.executable, os.path.join(root, "tools", "validate_output.py"), d],
                               capture_output=True, text=True, encoding="utf-8",
                               env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            return p.returncode, p.stdout

    def test_checks(self):
        ok = {"growth": 4.0, "profitability": 4.5, "consistency": 5.0, "balance_sheet": 4.0, "valuation": 3.0}
        rows = {"MA": {"stage": 2, "stage_days": 5, "p": 500.0, "quality": ok, "quality_pct": 87.5,
                       "quality_v1": {"scores": {**ok, "balance_sheet": 0.0}, "pct": 65.0}},
                "XX": {"stage": 2, "stage_days": 5, "p": 10.0, "quality": ok, "quality_pct": 87.5,
                       "growth_capex": {"on": True, "ni_ttm": -5}}}
        code, out = self.run_validator(rows)
        self.assertEqual(code, 0, out)
        self.assertIn("คะแนนคุณภาพเปลี่ยนแรง MA: v1 65% → v2 87.5%", out)
        self.assertIn("XX: growth_capex.on แต่กำไรสุทธิ", out)
        rows["XX"]["quality"] = {**ok, "profitability": 2.3}
        code, out = self.run_validator(rows)
        self.assertEqual(code, 1)
        self.assertIn("quality.profitability = 2.3", out)


if __name__ == "__main__":
    unittest.main()


class DebtCheck(unittest.TestCase):
    """⚠️ หนี้สูง / ⚠️ หนี้เพิ่ม (master-rules INV-12 ⑤, 16 ธ.ค. 2026) — information only."""

    def run_check(self, q, y, fu=None, lender=False):
        f = fin(q, y)
        return Q.debt_check(fu, Q.periods(f["quarterly"]), Q.periods(f["annual"]), lender, DEFAULTS)

    def test_rising_from_net_cash_annual(self):
        y = {"cash": [3 * B, 4 * B], "debt": [14 * B, 0.7 * B], "ebitda": [2 * B, 1.8 * B]}
        r = self.run_check({}, y, fu={"total_cash": 3 * B, "total_debt": 9 * B})
        self.assertTrue(r["rising"])
        self.assertFalse(r["high"])                      # Yahoo TTM-style total: (9 − 3) / 2 = 3.0
        self.assertEqual(r["basis"], "annual")
        self.assertIn("จากเงินสดมากกว่าหนี้", r["text"])

    def test_net_cash_shrinking_is_not_rising(self):
        y = {"cash": [10 * B, 30 * B], "debt": [1 * B, 1 * B], "ebitda": [2 * B, 2 * B]}
        r = self.run_check({}, y)
        self.assertFalse(r["rising"])
        self.assertFalse(r["high"])
        self.assertIsNone(r["text"])

    def test_high_and_negative_ebitda(self):
        y = {"cash": [1 * B, 1 * B], "debt": [11 * B, 11 * B], "ebitda": [2 * B, 2 * B]}
        r = self.run_check({}, y)
        self.assertTrue(r["high"])
        self.assertFalse(r["rising"])
        self.assertAlmostEqual(r["nd_ebitda"], 5.0)
        y = {"cash": [1 * B], "debt": [5 * B], "ebitda": [-1 * B]}
        r = self.run_check({}, y)
        self.assertTrue(r["high"] and r["ebitda_negative"])
        self.assertIn("EBITDA ติดลบ", r["text"])

    def test_quarterly_basis_when_eight_quarters(self):
        qp = ["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31",
              "2025-09-30", "2025-06-30", "2025-03-31", "2024-12-31"]
        q = {"ebitda": [1 * B] * 8, "cash": [1 * B] * 8, "debt": [9 * B, 8 * B, 7 * B, 6 * B, 4 * B, 4 * B, 4 * B, 4 * B]}
        f = fin(q, {}, qp=qp)
        r = Q.debt_check(None, Q.periods(f["quarterly"]), Q.periods(f["annual"]), False, DEFAULTS)
        self.assertEqual(r["basis"], "quarterly")       # (9−1)/4 = 2.0 now vs (4−1)/4 = 0.75 a year ago
        self.assertTrue(r["rising"])
        self.assertFalse(r["high"])

    def test_lender_and_missing(self):
        self.assertIsNone(self.run_check({}, {"cash": [1 * B], "debt": [5 * B], "ebitda": [1 * B]}, lender=True))
        self.assertIsNone(self.run_check({}, {"cash": [1 * B]}))


class TestCyclicalCheck(unittest.TestCase):
    """Rule ③ + industry (user 18 Dec 2026)."""

    def _qs(self, yoy_by_age):
        """Quarter rows newest first: revenue chosen so YoY (vs 4 quarters back) follows yoy_by_age (newest first)."""
        n = len(yoy_by_age) + 4
        ends = []
        y, q = 2026, 3
        for _ in range(n):
            ends.append(f"{y}-{['03-31', '06-30', '09-30', '12-31'][q - 1]}")
            q -= 1
            if q == 0:
                y, q = y - 1, 4
        rev = [100.0] * n
        for i in range(n - 5, -1, -1):                       # oldest YoY first
            g = yoy_by_age[i] if i < len(yoy_by_age) else 5
            rev[i] = rev[i + 4] * (1 + g / 100)
        return [{"period": e, "rev": r} for e, r in zip(ends, rev)]

    def test_rules(self):
        from portfolio_stage.quality import cyclical_check
        from portfolio_stage.config import load_config
        cfg = load_config(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.yaml"))
        flat = self._qs([5] * 16)
        self.assertFalse(cyclical_check(flat, [], {"industry": "Software - Infrastructure"}, cfg)["on"])
        two = self._qs([5] * 6 + [-12, -11] + [5] * 8)                       # 2 quarters −10%: not enough
        self.assertFalse(cyclical_check(two, [], {}, cfg)["on"])
        three = self._qs([5] * 6 + [-12, -15, -11] + [5] * 7)                # 3 in a row
        self.assertTrue(cyclical_check(three, [], {}, cfg)["on"])
        deep = self._qs([5] * 10 + [-35] + [5] * 5)                          # one deep drop
        self.assertIn("-35%", " ".join(cyclical_check(deep, [], {}, cfg)["why"]))
        ind = cyclical_check(flat, [], {"industry": "Semiconductor Equipment & Materials"}, cfg)
        self.assertTrue(ind["on"])
        self.assertIn("อุตสาหกรรม", ind["why"][0])
