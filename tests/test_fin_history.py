"""Webull history (portfolio_stage/fin_history.py + tools/webull_fin_fetch.py): conversion, the three guards, merge
precedence, the stale-fetch alert, and the fetch script with a fake SDK."""
import datetime as dt
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from portfolio_stage import fin_history as FH  # noqa: E402
from portfolio_stage import quality as Q  # noqa: E402
from portfolio_stage.config import load_config  # noqa: E402

CFG = load_config(os.path.join(ROOT, "config.yaml"))
QUARTER_ENDS = ["03-31", "06-30", "09-30", "12-31"]


def quarters(n, last_year=2026, last_q=3):
    """n quarter-end dates, newest first."""
    out, y, q = [], last_year, last_q
    for _ in range(n):
        out.append(f"{y}-{QUARTER_ENDS[q - 1]}")
        q -= 1
        if q == 0:
            y, q = y - 1, 4
    return out


def wb_rows(dates, rev=lambda i: 100.0 - i, cur="USD", end_shift_days=3):
    """Webull-style statements; end_date a few days off the month end like real 52/53-week quarters."""
    inc, cf, bs = [], [], []
    for i, p in enumerate(dates):
        e = (dt.date.fromisoformat(p) + dt.timedelta(days=end_shift_days)).isoformat()
        base = {"end_date": e, "currency": cur, "fiscal_year": int(p[:4]), "fiscal_period": 1}
        inc.append({**base, "total_revenue": str(rev(i)), "net_income": "10", "op_income": "15"})
        cf.append({**base, "cfo": "20", "capex": "-5", "dna": "2"})
        bs.append({**base, "cash_st_invest": "50", "total_debt": "30", "total_equity": "200",
                   "common_shares_out": "1000", "total_cur_assets": "80", "total_cur_liab": "40"})
    return {"income": inc, "cashflow": cf, "balance_sheet": bs, "fetched_at": "x"}


def yahoo_fin(dates, rev=lambda i: 100.0 - i, debt=30.0, years=None):
    q = {"income": {"periods": dates, "revenue": [rev(i) for i in range(len(dates))],
                    "net_income": [10.0] * len(dates), "operating_income": [15.0] * len(dates)},
         "cashflow": {"periods": dates, "operating_cf": [20.0] * len(dates), "capex": [-5.0] * len(dates),
                      "sbc": [1.0] * len(dates)},
         "balance": {"periods": dates, "total_debt": [debt] * len(dates), "cash": [50.0] * len(dates)}}
    a = {"income": {"periods": [y for y, _ in (years or [])], "revenue": [v for _, v in (years or [])]}}
    return {"quarterly": q, "annual": a}


class TestConvert(unittest.TestCase):
    def test_month_end_snaps_to_nearest(self):
        self.assertEqual(FH.month_end("2026-09-03"), "2026-08-31")   # MU's 52/53-week quarter
        self.assertEqual(FH.month_end("2026-09-27"), "2026-09-30")   # ASML
        self.assertEqual(FH.month_end("2026-06-30"), "2026-06-30")

    def test_second_currency_rows_dropped_and_lines_derived(self):
        raw = wb_rows(quarters(6), cur="EUR")
        dup = wb_rows(quarters(2), cur="USD")
        for k in ("income", "cashflow", "balance_sheet"):
            raw[k] += dup[k]
        cur, rows = FH.convert(raw)
        self.assertEqual(cur, "EUR")
        self.assertEqual(len(rows), 6)
        r = rows["2026-09-30"]
        self.assertEqual(r["fcf"], 15.0)       # cfo + capex (capex negative)
        self.assertEqual(r["ebitda"], 17.0)    # op income + D&A
        self.assertNotIn("sbc", r)             # Webull has no SBC line

    def test_empty(self):
        self.assertEqual(FH.convert({}), (None, {}))


class TestHistoryGuards(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def put(self, t, raw):
        with open(os.path.join(self.dir, f"{t}.json"), "w", encoding="utf-8") as f:
            json.dump(raw, f)

    def hist(self, t, fin):
        return FH.history(t, Q.periods(fin["quarterly"]), CFG, self.dir, Q.periods(fin["annual"]))

    def test_no_file(self):
        self.assertEqual(FH.history("NONE", [], CFG, self.dir), ({}, None))

    def test_disagreeing_line_dropped(self):
        self.put("AAA", wb_rows(quarters(20)))
        fin = yahoo_fin(quarters(5), debt=40.0)              # Webull debt 30 vs Yahoo 40 → 25% apart
        rows, info = self.hist("AAA", fin)
        self.assertEqual(len(rows), 20)
        self.assertIn("debt", info["dropped"])
        self.assertTrue(all("debt" not in r for r in rows.values()))
        self.assertIn("rev", rows["2022-06-30"])

    def test_newer_webull_quarter_waits_for_yahoo(self):
        self.put("AAA", wb_rows(quarters(20)))
        fin = yahoo_fin(quarters(5, last_q=2))               # Yahoo hasn't got 2026-09 yet
        rows, _ = self.hist("AAA", fin)
        self.assertNotIn("2026-09-30", rows)
        self.assertIn("2026-06-30", rows)

    def test_no_yahoo_quarters_means_no_webull(self):
        self.put("AAA", wb_rows(quarters(20)))
        rows, info = FH.history("AAA", [], CFG, self.dir)
        self.assertEqual(rows, {})
        self.assertEqual(info["quarters"], 0)

    def test_restated_years_cut(self):
        dates = quarters(20)
        # Webull: from 2024 on the business is half the size (spin-off restated); before that, the old company.
        self.put("WDCX", wb_rows(dates, rev=lambda i: 50.0 if dates[i] >= "2024-03-31" else 100.0))
        years = [("2025-12-31", 200.0), ("2024-12-31", 200.0), ("2023-12-31", 200.0)]   # Yahoo: restated → 4×50
        fin = yahoo_fin(quarters(5), rev=lambda i: 50.0, years=years)
        rows, info = self.hist("WDCX", fin)
        self.assertEqual(info["restated_cut"], "2023-12-31")      # 4×100 = 400 vs 200 → cut there and older
        self.assertTrue(all(p > "2023-12-31" for p in rows))
        self.assertEqual(min(rows), "2024-03-31")

    def test_disabled(self):
        self.put("AAA", wb_rows(quarters(20)))
        cfg = {**CFG, "quality_scores": {**CFG["quality_scores"], "fin_history": {"enabled": False}}}
        self.assertEqual(FH.history("AAA", [], cfg, self.dir), ({}, None))

    def test_quarterly_consistency_with_webull(self):
        self.put("AAA", wb_rows(quarters(20)))
        fin = yahoo_fin(quarters(5))
        rows, _ = self.hist("AAA", fin)
        _, _, x_y = Q.v2(None, fin, {}, CFG, None)
        _, _, x_w = Q.v2(None, fin, {}, CFG, rows)
        self.assertNotEqual(x_y["consistency_basis"], "quarterly")
        self.assertEqual(x_w["consistency_basis"], "quarterly")


class TestCombineAndAlert(unittest.TestCase):
    def test_stored_yahoo_quarters_win(self):
        out = FH.combine({"2025-06-30": {"rev": 1.0, "ni": None}}, {"2025-06-30": {"rev": 2.0, "ni": 3.0},
                                                                   "2024-06-30": {"rev": 4.0}})
        self.assertEqual(out["2025-06-30"], {"rev": 1.0, "ni": 3.0})
        self.assertEqual(out["2024-06-30"], {"rev": 4.0})

    def test_status_alert(self):
        now = dt.datetime.now(dt.timezone.utc)
        iso = lambda d: (now - dt.timedelta(days=d)).isoformat()
        self.assertIsNone(FH.status_alert(None, CFG, now))                                  # never set up
        self.assertIsNone(FH.status_alert({"last_ok": iso(3)}, CFG, now))
        msg = FH.status_alert({"last_ok": iso(20), "last_error": "IP_NOT_ALLOWED"}, CFG, now)
        self.assertIn("20 วัน", msg)
        self.assertIn("IP", msg)
        self.assertIn("ยังไม่เคยสำเร็จ", FH.status_alert({"last_error": "x"}, CFG, now))


class TestFetchScript(unittest.TestCase):
    """tools/webull_fin_fetch.py with a fake Webull SDK — no network."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.root, "output", "2026-01-02"))
        rows = {"AAA": {"tier": "A"}, "BBB": {"tier": "B"}, "ETF": {"tier": "ET"}}
        with open(os.path.join(self.root, "output", "2026-01-02", "portfolio_stage.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"tickers": rows}, f)
        with open(os.path.join(self.root, ".env"), "w", encoding="utf-8") as f:
            f.write("WEBULL_APP_KEY=k\nWEBULL_APP_SECRET=s\n")
        spec = importlib.util.spec_from_file_location("wff", os.path.join(ROOT, "tools", "webull_fin_fetch.py"))
        self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)
        self.m.ROOT, self.m.OUT = self.root, os.path.join(self.root, "cache", "fin_history")
        self.m.STATUS = os.path.join(self.m.OUT, "_status.json")
        self.saved = {k: sys.modules.get(k) for k in self.fake_modules()}
        sys.modules.update(self.fake_modules())
        for k in ("WEBULL_APP_KEY", "WEBULL_APP_SECRET"):
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        for k in ("WEBULL_APP_KEY", "WEBULL_APP_SECRET"):
            os.environ.pop(k, None)
        shutil.rmtree(self.root, ignore_errors=True)

    @staticmethod
    def fake_modules():
        body = wb_rows(quarters(3))

        class Resp:
            def __init__(self, code, data):
                self.status_code, self._d = code, data

            def json(self):
                return self._d

        class Fund:
            def _g(self, t, st):
                return Resp(404, {}) if t == "BBB" else Resp(200, body[st])

            def get_financials_income(self, t, c, type=None, count=None):
                return self._g(t, "income")

            def get_financials_cashflow(self, t, c, type=None, count=None):
                return self._g(t, "cashflow")

            def get_financials_balance_sheet(self, t, c, type=None, count=None):
                return self._g(t, "balance_sheet")

        class ApiClient:
            def __init__(self, *a, **k):
                pass

            def set_file_logger(self, **k):
                pass

        class DataClient:
            def __init__(self, c):
                self.fundamentals = Fund()

        cat = types.SimpleNamespace(US_STOCK=types.SimpleNamespace(name="US_STOCK"))
        mods = {n: types.ModuleType(n) for n in ("webull", "webull.core", "webull.core.client", "webull.data",
                                                 "webull.data.common", "webull.data.common.category",
                                                 "webull.data.data_client")}
        mods["webull.core.client"].ApiClient = ApiClient
        mods["webull.data.common.category"].Category = cat
        mods["webull.data.data_client"].DataClient = DataClient
        return mods

    def test_fetch_skips_etf_keeps_going_and_skips_fresh(self):
        self.assertEqual(self.m.main([]), 0)
        out = self.m.OUT
        self.assertTrue(os.path.exists(os.path.join(out, "AAA.json")))
        self.assertFalse(os.path.exists(os.path.join(out, "BBB.json")))
        self.assertFalse(os.path.exists(os.path.join(out, "ETF.json")))
        with open(self.m.STATUS, encoding="utf-8") as f:
            st = json.load(f)
        self.assertEqual(st["last_ok_count"], 1)
        self.assertIn("BBB", st["last_failed"])
        self.assertTrue(self.m.is_fresh(os.path.join(out, "AAA.json")))
        self.assertEqual(self.m.main([]), 0)         # AAA fresh → only BBB is tried again

    def test_missing_key_writes_status_and_exits_zero(self):
        os.remove(os.path.join(self.root, ".env"))
        self.assertEqual(self.m.main([]), 0)
        with open(self.m.STATUS, encoding="utf-8") as f:
            self.assertIn("WEBULL_APP_KEY", json.load(f)["last_error"])


if __name__ == "__main__":
    unittest.main()
