"""v5 output format (tickers/meta, ohlc.json with SPY, quality 0-5, rs_score) and the validator hook."""
import argparse
import csv
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

from portfolio_stage import analysis as A
from portfolio_stage import cli
from portfolio_stage import data as D
from portfolio_stage import ledger as L
from portfolio_stage import quality as Q
from tests.test_ledger_slips import cfg_for

PASS_SCRIPT = "import sys\nprint('PASS all checks', sys.argv[1:])\nsys.exit(0)\n"
FAIL_SCRIPT = "import sys\nprint('[OK] spy present')\nprint('[FAIL] freshness: last bar too old')\nsys.exit(1)\n"


def fake_prices(seed, n=760, start=100.0, drift=0.0008):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=n)
    c = start * np.exp(np.cumsum(rng.normal(drift, 0.015, n)))
    return pd.DataFrame({"Open": c * 0.998, "High": c * 1.01, "Low": c * 0.99, "Close": c,
                         "Volume": rng.integers(1e5, 1e6, n)}, index=idx)


class OutputFormat(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = cfg_for(self.tmp)
        for k in ("quality_scores", "rs_score", "ohlc", "validator", "telegram", "data"):
            self.cfg[k] = dict(self.cfg[k])
        self.cfg["data"]["stale_wait_seconds"] = 0
        self.script = os.path.join(self.tmp, "tools", "validate_output.py")
        self.cfg["validator"].update(script=self.script, holdings_csv=os.path.join(self.tmp, "holdings.csv"))
        L.append_trades(self.cfg["paths"]["trades"], [
            {"datetime": "2026-01-02T21:30:00+07:00", "ticker": t, "side": "BUY", "shares": s, "price": 10, "fee": 0}
            for t, s in (("NVDA", 3), ("CRWD", 2), ("BRK.B", 1))])
        os.makedirs(os.path.dirname(self.cfg["paths"]["meta"]), exist_ok=True)
        with open(self.cfg["paths"]["meta"], "w", encoding="utf-8") as f:
            f.write("ticker,group,quality\nNVDA,semi,A\nCRWD,cyber,B\nBRK.B,fin,A\n")
        self.prices = {"NVDA": fake_prices(1, drift=0.002), "CRWD": fake_prices(2), "BRK-B": fake_prices(3, drift=-0.0005),
                       "SPY": fake_prices(4, start=500)}

    def tearDown(self):
        shutil.rmtree(self.tmp)

    @staticmethod
    def _read(out, name):
        with open(os.path.join(out, name), encoding="utf-8") as f:
            return json.load(f) if name.endswith(".json") else f.read()

    @staticmethod
    def fake_universe(n=40):
        u = {}
        for i in range(n):
            df = fake_prices(100 + i, drift=-0.001 + i * 0.0002)
            df["Volume"] = df["Volume"] * 20
            u[f"U{i:02d}"] = df
        return u

    analyst = {}
    details_by = {}

    def detail(self, yt):
        base = {"profile": {"long_name": yt + " Inc", "sector": "Technology", "industry": "Software"},
                "margins": {"fcf_margin_pct": 20.0}, "financials": {"quarterly": {}, "annual": {}},
                "insider": {"transactions": [], "buys_6m": 0, "sells_6m": 0, "net_shares_6m": 0, "net_value_6m": 0},
                "errors": {}}
        return {**base, **self.details_by.get(yt, {})}

    def _run(self, script=PASS_SCRIPT, drop=(), fundamentals=False, universe=True, args_extra=None):
        if script is not None:
            os.makedirs(os.path.dirname(self.script), exist_ok=True)
            with open(self.script, "w", encoding="utf-8") as f:     # Thai text: not cp1252 on Windows
                f.write(script)
        prices = {k: v for k, v in self.prices.items() if k not in drop}
        missing = {k: "not found on Yahoo" for k in drop}
        args = argparse.Namespace(refresh=False, no_fundamentals=not fundamentals, telegram=False,
                                  no_universe=not universe, **(args_extra or {}))
        uni = self.fake_universe()
        uni.update({k: v for k, v in prices.items() if k != "SPY"})

        def fetch(tickers, cfg, as_of, refresh=False, downloader=None):
            if cfg["paths"]["cache"].endswith("universe"):
                return {t: uni[t] for t in tickers if t in uni}, {}
            if "XLK" in tickers:
                return {t: fake_prices(200 + i, start=100, drift=0.0004 * (i - 6)) for i, t in enumerate(tickers)}, {}
            if tickers == ["THB=X"]:
                fx = fake_prices(7, start=33.0, drift=0.0)
                return {"THB=X": fx}, {}
            return prices, missing
        from portfolio_stage import universe as U
        full = {"rev_growth": 0.3, "ni": 20, "rev_ttm": 100, "ni_quarters": [1, 2, 3, 4], "total_cash": 9,
                "total_debt": 1, "forward_pe": 40, "reasons": {}}
        partial = {"rev_growth": 0.1, "reasons": {}}                    # Yahoo gave almost nothing
        from portfolio_stage import events as EV
        from portfolio_stage import fundamentals as F
        with mock.patch.object(D, "fetch_daily", side_effect=fetch), \
                mock.patch.object(U, "load_universe", return_value=sorted(uni)), \
                mock.patch.object(U, "quote_prefilter", side_effect=lambda syms, *a, **k: syms), \
                mock.patch.object(D, "fetch_quotes", return_value=({}, None)), \
                mock.patch.object(F, "earnings", return_value={"earnings_date": None, "earnings_soon": False,
                                                               "reason": "none"}), \
                mock.patch.object(F, "fundamentals", side_effect=lambda yt, cfg: partial if yt == "CRWD" else full), \
                mock.patch.object(EV, "earnings_events", return_value=([], None)), \
                mock.patch.object(F, "analyst", side_effect=lambda yt, cfg, d: self.analyst.get(yt, {})), \
                mock.patch("portfolio_stage.details.details", side_effect=lambda yt, cfg, d: self.detail(yt)), \
                mock.patch.object(EV, "big_news", return_value=([], None)), \
                mock.patch("portfolio_stage.rates.fetch", return_value=({}, {"test": "offline"})), \
                mock.patch("portfolio_stage.credit.fetch", return_value=({}, {"test": "offline"})):
            rc = cli.cmd_run(args, self.cfg)
        out = os.path.join(self.cfg["paths"]["output"], cli._now_et().date().isoformat())
        doc, ohlc, alerts = (self._read(out, n) for n in ("portfolio_stage.json", "ohlc.json", "alerts.md"))
        return rc, out, doc, ohlc, alerts

    def test_json_layout_and_p_matches_ohlc(self):
        rc, out, doc, ohlc, alerts = self._run()
        self.assertEqual(rc, 0)
        self.assertEqual(set(doc), {"meta", "tickers"})
        self.assertEqual(doc["meta"]["missing_tickers"], [])
        self.assertIsInstance(doc["meta"]["spy_price"], float)
        self.assertEqual(set(doc["tickers"]), {"NVDA", "CRWD", "BRK-B"})
        for t, r in doc["tickers"].items():
            self.assertEqual(list(r)[:13], ["p", "value", "stage", "stage_days", "flag", "m50", "m200", "rsi",
                                            "hi", "lo", "rs_score", "levels", "quality"])
            self.assertIsInstance(r["stage"], int)
            self.assertIn(r["stage"], (1, 2, 3, 4))
            self.assertEqual(set(r["levels"]), {"S1", "S2", "R1", "TP1"})
            self.assertIsNone(r["quality"])                                   # --no-fundamentals
            self.assertTrue(1 <= r["rs_score"] <= 99)
            last = ohlc["tickers"][t][-1]
            self.assertEqual(r["p"], last[4])                                   # p == last ohlc close
            self.assertAlmostEqual(r["value"], round(r["shares"] * r["p"], 2))
        self.assertGreater(doc["tickers"]["NVDA"]["rs_score"], doc["tickers"]["BRK-B"]["rs_score"])
        self.assertIn("SPY", ohlc["tickers"])
        self.assertEqual(doc["meta"]["spy_price"], ohlc["tickers"]["SPY"][-1][4])
        self.assertEqual(len(ohlc["tickers"]["SPY"]), 500)
        row = ohlc["tickers"]["NVDA"][-1]
        self.assertEqual(len(row), 6)
        self.assertRegex(row[0], r"^\d{4}-\d{2}-\d{2}$")
        self.assertIsInstance(row[5], int)
        self.assertNotIn("ห้ามอัปโหลด", alerts)
        with open(self.cfg["validator"]["holdings_csv"], encoding="utf-8") as f:
            h = list(csv.DictReader(f))
        self.assertEqual({x["ticker"] for x in h}, {"NVDA", "CRWD", "BRK-B"})
        self.assertEqual(list(h[0]), ["ticker", "shares", "group", "quality"])
        self.assertIn("PASS", self._read(out, "validate.txt"))

    def test_ohlc_dates_are_strings_oldest_first(self):
        df = self.prices["SPY"]
        shuffled = pd.concat([df.iloc[::-1], df.iloc[-1:]])          # reversed + a duplicated last day
        from portfolio_stage import report as R
        rows = R.ohlc_rows(shuffled, 500)
        dates = [r[0] for r in rows]
        self.assertTrue(all(isinstance(x, str) and len(x) == 10 and x[4] == x[7] == "-" for x in dates))
        self.assertEqual(dates, sorted(dates))
        self.assertEqual(len(dates), len(set(dates)))
        self.assertEqual(dates[-1], df.index[-1].strftime("%Y-%m-%d"))
        self.assertEqual(len(rows), 500)

    def _real_validator(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "validate_output.py")
        if not os.path.exists(path):
            self.skipTest("tools/validate_output.py not present")
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_real_validator_passes_no_fundamentals(self):
        rc, out, doc, ohlc, alerts = self._run(self._real_validator())
        self.assertEqual(rc, 0, self._read(out, "validate.txt"))
        self.assertIn("อัปโหลดได้", self._read(out, "validate.txt"))

    def test_real_validator_passes_with_quality_and_etf(self):
        fin = statements_fixture()                                     # quality v2 reads the statements
        self.details_by = {"NVDA": {"financials": fin}, "BRK-B": {"financials": fin}}
        with open(self.cfg["paths"]["meta"], "a", encoding="utf-8") as f:
            f.write("SPYM,def,EC\n")                                    # an ETF holding
        L.append_trades(self.cfg["paths"]["trades"], [{"datetime": "2026-01-02T21:31:00+07:00", "ticker": "SPYM",
                                                        "side": "BUY", "shares": 1, "price": 10, "fee": 0}])
        self.prices["SPYM"] = fake_prices(9, start=70)
        rc, out, doc, ohlc, alerts = self._run(self._real_validator(), fundamentals=True)
        self.assertEqual(rc, 0, self._read(out, "validate.txt"))
        tk = doc["tickers"]
        self.assertEqual(set(tk["NVDA"]["quality"]), set(Q.FIELDS))
        self.assertTrue(all(0 <= v <= 5 for v in tk["NVDA"]["quality"].values()))
        self.assertIsNone(tk["CRWD"]["quality"])                             # incomplete -> null, never partial nulls
        self.assertEqual(tk["CRWD"]["quality_partial"]["growth"], 3.0)
        self.assertIn("incomplete", tk["CRWD"]["null_reasons"]["quality"])
        self.assertIsNone(tk["SPYM"]["quality"])                             # ETF

    def test_real_validator_fails_when_ticker_missing(self):
        rc, out, doc, ohlc, alerts = self._run(self._real_validator(), drop=("BRK-B",))
        self.assertEqual(rc, cli.VALIDATION_FAILED)
        first = alerts.splitlines()[0]
        self.assertIn("ห้ามอัปโหลด", first)
        self.assertIn("FAIL ขาด ['BRK-B']", alerts)

    def test_tiny_ohlc_glitch_clamped_big_one_kept(self):
        from portfolio_stage import report as R
        idx = pd.to_datetime(["2026-10-27", "2026-10-28"])
        df = pd.DataFrame({"Open": [10.0, 10.0], "High": [10.02, 10.0], "Low": [9.9, 9.0],
                           "Close": [10.03, 12.0], "Volume": [1, 1]}, index=idx)
        rows = R.ohlc_rows(df, 500)
        self.assertEqual(rows[0][2], 10.03)            # high raised to the close (0.1% glitch)
        self.assertEqual(rows[1][2], 10.0)             # 20% inconsistency left for the validator

    def test_validator_fail_puts_banner_first(self):
        rc, out, doc, ohlc, alerts = self._run(FAIL_SCRIPT)
        self.assertEqual(rc, cli.VALIDATION_FAILED)
        first = alerts.splitlines()[0]
        self.assertIn("ห้ามอัปโหลด", first)
        self.assertIn("[FAIL] freshness: last bar too old", alerts)
        self.assertNotIn("[OK] spy present", alerts.split("## Validation FAIL")[1].split("\n\n")[0])

    def test_missing_validator_script_blocks_upload(self):
        rc, out, doc, ohlc, alerts = self._run(script=None)
        self.assertEqual(rc, cli.VALIDATION_FAILED)
        self.assertIn("ห้ามอัปโหลด", alerts.splitlines()[0])
        self.assertIn("not found", alerts.splitlines()[0])

    def test_missing_ticker_listed_and_spy_always_in_ohlc(self):
        rc, out, doc, ohlc, alerts = self._run(drop=("BRK-B",))
        self.assertEqual(doc["meta"]["missing_tickers"], ["BRK-B"])
        self.assertIsNone(doc["tickers"]["BRK-B"]["p"])
        self.assertIn("SPY", ohlc["tickers"])

    def test_previous_run_old_and_new_layout(self):
        from portfolio_stage import report as R
        root = os.path.join(self.tmp, "out")
        for day, doc in (("2026-10-01", {"meta": {}, "NVDA": {"stage": 2}}),
                         ("2026-10-02", {"meta": {}, "tickers": {"NVDA": {"stage": 3}}})):
            os.makedirs(os.path.join(root, day))
            with open(os.path.join(root, day, "portfolio_stage.json"), "w") as f:
                json.dump(doc, f)
        self.assertEqual(R.previous_run(root, "2026-10-02"), ("2026-10-01", {"NVDA": {"stage": 2}}))
        self.assertEqual(R.previous_run(root, "2026-10-03"), ("2026-10-02", {"NVDA": {"stage": 3}}))


class SwingAndMomentum(unittest.TestCase):
    def setUp(self):
        self.t = OutputFormat("test_json_layout_and_p_matches_ohlc")
        self.t.setUp()

    def tearDown(self):
        self.t.tearDown()

    def test_swing_fields_types_and_real_validator(self):
        rc, out, doc, ohlc, alerts = self.t._run(self.t._real_validator())
        self.assertEqual(rc, 0, self.t._read(out, "validate.txt"))
        for t, r in doc["tickers"].items():
            for k in ("ema9", "ema21", "prev_high", "prev_low2", "ret_1m", "ret_3m", "ret_6m"):
                self.assertIsInstance(r[k], float, (t, k))
            self.assertTrue(1 <= r["ret_rank_top_pct"] <= 100)
            self.assertEqual(set(r["avwap"]), {"value", "anchor_date"})
            self.assertEqual(set(r["base_tight"]), {"hl", "contr", "reclaim", "ok"})
            self.assertIsInstance(r["gaps_open"], list)
            self.assertLessEqual(r["prev_low2"], r["prev_high"])
            for g in r["gaps_open"]:
                self.assertTrue(g["bot"] < g["top"] < r["p"])
        self.assertIn("universe", doc["meta"])
        mom = self.t._read(out, "momentum.json")
        self.assertIsNone(mom["error"])
        for x in mom["leaders"]:
            self.assertEqual(x["stage"], 2)
            self.assertLessEqual(x["ret_rank_top_pct"], 10)
            self.assertTrue((x["base_tight"] or {}).get("ok") or x["first_retest"])
            self.assertTrue(any(v is not None and v >= 30 for v in (x["ret_1m"], x["ret_3m"], x["ret_6m"])))
            self.assertGreaterEqual(x["adv20_musd"], 20)
        self.assertIn("# Momentum leaders", self.t._read(out, "momentum.md"))

    def test_no_universe_gives_reason(self):
        rc, out, doc, *_ = self.t._run(universe=False)
        r = doc["tickers"]["NVDA"]
        self.assertIsNone(r["ret_rank_top_pct"])
        self.assertIn("skipped", r["null_reasons"]["ret_rank_top_pct"])
        self.assertIsNotNone(r["ema9"])                                   # swing fields still computed

    def test_validator_rejects_bad_swing_values(self):
        rc, out, doc, *_ = self.t._run(self.t._real_validator())
        bad = doc["tickers"]["NVDA"]
        bad["prev_low2"] = bad["prev_high"] + 1
        bad["gaps_open"] = [{"bot": 1.0, "top": bad["p"] + 5, "date": "2026-10-01"}]
        bad["ema9"] = "12.3"
        with open(os.path.join(out, "portfolio_stage.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f)
        import subprocess, sys
        p = subprocess.run([sys.executable, self.t.script, out, self.t.cfg["validator"]["holdings_csv"]],
                           capture_output=True, text=True, encoding="utf-8",
                           env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1"))  # as validate.py does
        self.assertEqual(p.returncode, 1)
        for frag in ("prev_low2", "gap ผิดรูป", "ema9 ต้องเป็นตัวเลข"):
            self.assertIn(frag, p.stdout)

    def test_closed_bars_drops_forming_bar(self):
        from portfolio_stage import swing as SW
        df = fake_prices(1, n=30)
        now = cli.dt.datetime.combine(df.index[-1].date(), cli.dt.time(11, 0), tzinfo=cli.ET)
        self.assertEqual(len(SW.closed_bars(df, now, bar_complete=False)), 29)
        self.assertEqual(len(SW.closed_bars(df, now, bar_complete=True)), 30)


class AlertNoise(unittest.TestCase):
    """Alerts repeat only when something changed since the previous run."""
    def setUp(self):
        from portfolio_stage.config import load_config
        self.cfg = load_config()
        self.day = cli.dt.date(2026, 10, 30)            # Friday

    def alerts(self, r, old=None, spy_gap=None):
        rows = {"AAA": {"p": 100, "atr": 2, "levels": {}, **r}}
        prev = ("2026-10-29", {"AAA": old} if old else {})
        return cli.build_alerts(rows, {"AAA": L.Position("AAA")}, {"AAA": {"group": "tech", "quality": "A"}}, {},
                                self.cfg, prev, self.day, spy_gap)

    def kinds(self, al):
        return [k for k, _ in al]

    def test_news_only_once(self):
        n = {"title": "AAA beats earnings", "url": "https://x/1", "publisher": "Z", "date": "2026-10-29"}
        self.assertIn("Big news this week", self.kinds(self.alerts({"events": {"news": [n]}})))
        old = {"events": {"news": [n]}}
        self.assertNotIn("Big news this week", self.kinds(self.alerts({"events": {"news": [n]}}, old)))

    def test_earnings_only_when_new_reported_or_next_session(self):
        up = {"date": "2026-11-05", "when": "", "reported": False, "eps_est": None}
        self.assertIn("Earnings this week", self.kinds(self.alerts({"events": {"earnings": [up]}})))     # new
        old = {"events": {"earnings": [up]}}
        self.assertNotIn("Earnings this week", self.kinds(self.alerts({"events": {"earnings": [up]}}, old)))
        monday = dict(up, date="2026-11-02")                                                         # next session
        self.assertIn("Earnings this week", self.kinds(self.alerts({"events": {"earnings": [monday]}},
                                                                   {"events": {"earnings": [monday]}})))
        done = dict(up, date="2026-10-29", reported=True, eps_actual=1.0)
        self.assertIn("Earnings this week", self.kinds(self.alerts({"events": {"earnings": [done]}},
                                                                   {"events": {"earnings": [dict(done, reported=False)]}})))
        self.assertNotIn("Earnings this week", self.kinds(self.alerts({"events": {"earnings": [done]}},
                                                                      {"events": {"earnings": [done]}})))

    def test_gap_is_open_vs_close_and_relative_to_spy(self):
        r = {"gap_pct": -6.0, "gap_basis": "open", "day_change_pct": -9.0}
        al = self.alerts(r, spy_gap=-0.5)
        self.assertIn("gap -6.0% ตอนเปิด (SPY -0.5%, ปิด -9.0%)", al[0][1])
        self.assertEqual(self.alerts(r, spy_gap=-3.0), [])                     # market-wide gap: only 3% excess

    def test_stop_broken_hides_duplicate_support_break(self):
        old = {"p": 101, "atr": 2, "stop": 99, "levels": {"S1": 100}}
        al = self.alerts({"p": 98, "levels": {"S1": 95}}, old)
        self.assertEqual(self.kinds(al), ["Stop broken"])

    def test_no_news_move_flagged_once(self):
        r = {"events": {"move_1w": -12.0, "news": []}}
        self.assertEqual(len(self.alerts(r)), 1)
        self.assertEqual(self.alerts(r, {"events": {"move_1w": -8.0, "news": []}}), [])

    def test_headline_filters(self):
        from portfolio_stage import events as E
        keep = ["Applied Materials Q4 earnings beat, guidance raised", "Amazon Reports Third Quarter Results"]
        drop = ["Impinj (PI) Q3 Earnings and Revenues Beat Estimates",                  # other company
                "AAOI's CATV Business Gains Momentum: Can It Beat LITE and COHR?",     # question
                "Applied Materials vs. Taiwan Semiconductor: Comparing Revenue Growth",
                "Amazon (AMZN) Q3 2026 Earnings Call Transcript",
                "Axon Enterprise (AXON) Reports Next Week: Wall Street Expects Earnings Growth"]
        names = {"Applied": ("AMAT", "Applied Materials, Inc."), "Amazon": ("AMZN", "Amazon.com, Inc."),
                 "Impinj": ("AAOI", "Applied Optoelectronics, Inc."), "AAOI'": ("AAOI", "Applied Optoelectronics"),
                 "Axon": ("AXON", "Axon Enterprise, Inc.")}
        ok = lambda t: (lambda tk, nm: E.about_stock(t, tk, nm) and E.is_big(t, self.cfg)[0])(
            *next(v for k, v in names.items() if t.startswith(k)))
        for t in keep:
            self.assertTrue(ok(t), t)
        for t in drop:
            self.assertFalse(ok(t), t)


class GapBelowPrice(unittest.TestCase):
    def test_gap_above_intraday_price_is_dropped(self):          # WM 2026-11-06: validator FAIL
        t = OutputFormat("test_json_layout_and_p_matches_ohlc")
        t.setUp()
        try:
            df = t.prices["NVDA"]
            i = len(df) - 2                                          # gap up on the last closed day ...
            df.iloc[i:, df.columns.get_loc("Low")] = df["High"].iloc[i - 1] * 1.05
            df.iloc[i:, df.columns.get_loc("Close")] = df["High"].iloc[i - 1] * 1.08
            df.iloc[i:, df.columns.get_loc("High")] = df["High"].iloc[i - 1] * 1.10
            df.iloc[-1, df.columns.get_loc("Close")] = df["High"].iloc[i - 1]   # ... today trades back into it
            df.iloc[-1, df.columns.get_loc("Low")] = df["High"].iloc[i - 1] * 0.99
            rc, out, doc, *_ = t._run(t._real_validator())
            r = doc["tickers"]["NVDA"]
            self.assertTrue(all(g["top"] < r["p"] for g in r["gaps_open"]))
            self.assertNotIn("gap ผิดรูป", t._read(out, "validate.txt"))
        finally:
            t.tearDown()


class StaleBar(unittest.TestCase):
    def test_expected_session(self):
        f = lambda *a: cli.expected_session(cli.dt.datetime(*a, tzinfo=cli.ET))
        self.assertEqual(f(2026, 11, 4, 20, 33), cli.dt.date(2026, 11, 4))   # Wed after the close
        self.assertIsNone(f(2026, 11, 4, 11, 0))                             # session still open
        self.assertEqual(f(2026, 11, 5, 1, 18), cli.dt.date(2026, 11, 4))    # pre-market -> yesterday's bar
        self.assertEqual(f(2026, 11, 7, 12, 0), cli.dt.date(2026, 11, 6))    # Saturday -> Friday
        self.assertEqual(f(2026, 11, 26, 18, 0), cli.dt.date(2026, 11, 25))  # Thanksgiving -> Wednesday

    def test_missing_todays_bar_is_retried_then_blocks_upload(self):
        t = OutputFormat("test_json_layout_and_p_matches_ohlc")
        t.setUp()
        try:
            last = t.prices["SPY"].index[-1]
            evening = cli.dt.datetime.combine(last.date() + cli.dt.timedelta(days=1), cli.dt.time(20, 30),
                                              tzinfo=cli.ET)
            while not cli.is_trading_day(evening.date()):
                evening += cli.dt.timedelta(days=1)
            import contextlib
            import io
            buf = io.StringIO()
            with mock.patch.object(cli, "_now_et", return_value=evening), contextlib.redirect_stdout(buf):
                rc, out, doc, *_ = t._run()
            self.assertEqual(buf.getvalue().count("⏳"), t.cfg["data"]["stale_retries"])   # waited and re-downloaded
            self.assertIn("ห้ามอัปโหลด", buf.getvalue())
            m = doc["meta"]
            self.assertIs(m["last_bar_complete"], False)
            self.assertIn("no " + evening.date().isoformat() + " bar", m["stale_reason"])
            self.assertEqual(m["data_through"], last.date().isoformat())
        finally:
            t.tearDown()


class LastBarComplete(unittest.TestCase):
    def test_rule(self):
        et = cli.ET
        d = cli.dt.date
        f = lambda y, mo, dd, h, mi, data=d(2026, 10, 29): cli.last_bar_complete(
            cli.dt.datetime(y, mo, dd, h, mi, tzinfo=et), data)
        self.assertFalse(f(2026, 10, 29, 15, 31))     # Thu, market open, Yahoo already shows today's bar
        self.assertTrue(f(2026, 10, 29, 15, 31, d(2026, 10, 28)))   # open, but no bar for today yet -> Wed is final
        self.assertTrue(f(2026, 11, 5, 1, 18, d(2026, 11, 4)))      # pre-market run (the 2026-11-05 case)
        self.assertFalse(f(2026, 10, 29, 8, 0, None))                # no data at all -> not complete
        self.assertTrue(f(2026, 10, 29, 16, 0))       # at the close
        self.assertTrue(f(2026, 10, 29, 19, 0))       # after the close (07:00 Bangkok next day)
        self.assertTrue(f(2026, 10, 31, 12, 0))       # Saturday
        self.assertTrue(f(2026, 11, 26, 12, 0))       # Thanksgiving holiday

    def test_meta_always_has_field(self):
        t = OutputFormat("test_json_layout_and_p_matches_ohlc")
        t.setUp()
        try:
            for when, want in ((cli.dt.datetime(2026, 10, 29, 15, 31, tzinfo=cli.ET), False),
                               (cli.dt.datetime(2026, 10, 29, 19, 0, tzinfo=cli.ET), True)):
                with mock.patch.object(cli, "_now_et", return_value=when):
                    rc, out, doc, *_ = t._run()
                self.assertIs(doc["meta"]["last_bar_complete"], want)
        finally:
            t.tearDown()


class LevelAlerts(unittest.TestCase):
    cfg = {"levels": {"near_atr_mult": 0.5}}

    def ev(self, p, levels, old=None, atr=2.0):
        return cli.level_events({"p": p, "atr": atr, "levels": levels}, old or {}, self.cfg)

    def test_broke_support_names_next_level(self):
        old = {"p": 101, "atr": 2, "levels": {"S1": 100, "S2": 95, "R1": 110, "TP1": 110}}
        out = self.ev(98, {"S1": 95, "S2": 90, "R1": 100, "TP1": 100}, old)
        self.assertEqual(len(out), 1)
        self.assertIn("หลุดโซนแนวรับ S1 $100.00", out[0])
        self.assertIn("แนวรับถัดไป S1 $95.00", out[0])

    def test_breakout_equal_to_tp1_is_one_alert(self):
        old = {"p": 108, "atr": 2, "levels": {"S1": 100, "S2": 95, "R1": 110, "TP1": 110}}
        out = self.ev(112, {"S1": 110, "S2": 100, "R1": 120, "TP1": 120}, old)
        self.assertEqual(len(out), 1)
        self.assertIn("ทะลุโซนแนวต้าน R1 $110.00 = TP1", out[0])

    def test_tp1_above_r1(self):
        old = {"p": 118, "atr": 2, "levels": {"S1": 110, "S2": 100, "R1": None, "TP1": 120}}
        out = self.ev(121, {"S1": 110, "S2": 100, "R1": None, "TP1": 127}, old)
        self.assertTrue(any("ใกล้แนวต้านรายวัน $120.00" in x and "ไม่ใช่สัญญาณขาย" in x for x in out))
        self.assertFalse(any("ขายทำกำไร" in x for x in out))

    def test_approach_only_when_new(self):
        lv = {"S1": 99.5, "S2": 95, "R1": 120, "TP1": 120}
        self.assertTrue(any("ใกล้แนวรับ S1" in x for x in self.ev(100, lv)))          # first run
        old = {"p": 100.2, "atr": 2, "levels": lv}
        self.assertEqual(self.ev(100, lv, old), [])                                            # already near
        far = {"p": 105, "atr": 2, "levels": lv}
        self.assertTrue(any("ใกล้แนวรับ S1" in x for x in self.ev(100, lv, far)))     # newly near

    def test_quiet_in_the_middle(self):
        lv = {"S1": 90, "S2": 85, "R1": 110, "TP1": 110}
        self.assertEqual(self.ev(100, lv, {"p": 101, "atr": 2, "levels": lv}), [])


def statements_fixture(rev_q=(30, 28, 26, 25, 24), ni_q=(6, 5, 5, 4, 4), rev_y=(100, 80, 64, 50), ni_y=(18, 14, 10, 8)):
    """Yahoo-shaped statements: 5 quarters (newest first) + 4 fiscal years, the last fiscal year ending before the
    3 newest quarters (like real data)."""
    qp = ["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30"]
    yp = ["2025-12-31", "2024-12-31", "2023-12-31", "2022-12-31"]
    q = {"income": {"periods": qp, "revenue": list(rev_q), "net_income": list(ni_q), "ebitda": [x * 1.5 for x in ni_q]},
         "cashflow": {"periods": qp, "operating_cf": [x * 1.2 for x in ni_q], "capex": [-1] * 5,
                      "fcf": [x * 1.2 - 1 for x in ni_q], "sbc": [0.5] * 5},
         "balance": {"periods": qp, "cash": [9] * 5, "total_debt": [1] * 5, "shares": [10] * 5}}
    a = {"income": {"periods": yp, "revenue": list(rev_y), "net_income": list(ni_y)},
         "cashflow": {"periods": yp, "operating_cf": [x * 1.2 for x in ni_y], "capex": [-4] * 4,
                      "fcf": [x * 1.2 - 4 for x in ni_y], "sbc": [2] * 4},
         "balance": {"periods": yp, "cash": [9] * 4, "total_debt": [1] * 4, "shares": [10] * 4}}
    return {"quarterly": q, "annual": a}


class QualityAndRS(unittest.TestCase):
    cfg = {"quality_scores": {"growth_pct": [0, 5, 10, 20, 40], "net_margin_pct": [-10, 0, 5, 15, 25],
                              "debt_to_equity": [25, 50, 100, 150, 250], "pe": [15, 20, 30, 45, 70],
                              "ev_to_sales": [2, 4, 8, 15, 30]}}

    def test_scores_range_and_reasons(self):
        fu = {"rev_growth": 0.25, "ni": 30, "rev_ttm": 100, "ni_quarters": [5, 6, -1, 7, 8, 9, 3, 2],
              "total_cash": 50, "total_debt": 10, "forward_pe": 35}
        s, why = Q.scores(fu, self.cfg)
        self.assertEqual(s, {"growth": 4.0, "profitability": 5.0, "consistency": 4.5, "balance_sheet": 5.0,
                             "valuation": 2.0})
        self.assertEqual(why, {})
        s, why = Q.scores({"rev_growth": -0.1, "trailing_pe": -5, "ev_to_sales": 40}, self.cfg)
        self.assertEqual(s["growth"], 0.0)
        self.assertEqual(s["valuation"], 0.0)
        self.assertIsNone(s["consistency"])
        self.assertIn("consistency", why)
        for v in s.values():
            self.assertTrue(v is None or 0 <= v <= 5)

    def test_percentile(self):
        s = A.percentile_scores({"a": 0.5, "b": 0.1, "c": -0.2, "d": None})
        self.assertIsNone(s["d"])
        self.assertTrue(s["a"] > s["b"] > s["c"])
        self.assertTrue(all(1 <= v <= 99 for v in s.values() if v is not None))


if __name__ == "__main__":
    unittest.main()
