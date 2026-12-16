"""ข้อ A — pullback-to-support signal, dedup with Scanner B, Thai alert text."""
import datetime as dt
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pullback_scanner as PB  # noqa: E402
import run_cycle  # noqa: E402
import telegram_notify as TG  # noqa: E402

ET = ZoneInfo("America/New_York")
DAY = dt.date(2026, 11, 13)


def daily_uptrend(n=80, start=50.0, step=0.4):
    idx = pd.bdate_range(end=DAY - dt.timedelta(days=1), periods=n)
    c = start + step * np.arange(n)
    return pd.DataFrame({"Open": c - 0.2, "High": c + 0.6, "Low": c - 0.6, "Close": c, "Volume": 1e6}, index=idx)


def bars_5m(path, start="09:30"):
    """path = list of (high, low, close) per 5-min bar from 09:30."""
    t0 = dt.datetime.combine(DAY, dt.time.fromisoformat(start), ET)
    idx = [t0 + dt.timedelta(minutes=5 * i) for i in range(len(path))]
    h, l, c = zip(*path)
    o = [path[0][2]] + list(c[:-1])
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": 1e5}, index=pd.DatetimeIndex(idx))


def cfg():
    c = dict(PB.DEFAULTS)
    c.update(risk_per_trade_usd=100, max_position_usd=10000)
    return c


class Levels(unittest.TestCase):
    def test_levels_below_close(self):
        lv = PB.daily_levels(daily_uptrend(), DAY, retest=70.0)
        self.assertLess(lv["levels"]["ema9"], lv["y_close"])
        self.assertLess(lv["levels"]["ema21"], lv["levels"]["ema9"])
        self.assertEqual(lv["levels"]["retest"], 70.0)
        self.assertNotIn("retest", PB.daily_levels(daily_uptrend(), DAY, retest=500)["levels"])


class Trigger(unittest.TestCase):
    def setUp(self):
        self.d = daily_uptrend()
        self.lv = PB.daily_levels(self.d, DAY)
        self.e9, self.atr = self.lv["levels"]["ema9"], self.lv["atr14"]

    def path(self, dip_close_below=0.0):
        e = self.e9
        return [(e + 2.0, e + 1.2, e + 1.5),             # 09:30 open above support
                (e + 1.6, e + 0.6, e + 0.8),             # 09:35 pulling back
                (e + 0.9, e + 0.05, e + 0.3),            # 09:40 touches EMA9
                (e + 0.5, e - 0.1, e + 0.2 - dip_close_below),   # 09:45 holds
                (e + 0.9, e + 0.2, e + 0.8),             # 09:50 closes above 09:45 high -> trigger (ends 09:55)
                (e + 1.2, e + 0.7, e + 1.0)]

    def test_signal(self):
        trig = PB.find_trigger(bars_5m(self.path()), self.e9, self.atr, cfg())
        self.assertIsNotNone(trig)
        self.assertEqual(trig["bar_et"], "09:50")
        self.assertEqual(trig["signal_time_et"], "2026-11-13 09:54")
        self.assertAlmostEqual(trig["pullback_low"], self.e9 - 0.1, places=6)

    def test_broken_support_no_signal(self):
        trig = PB.find_trigger(bars_5m(self.path(dip_close_below=0.6 * self.atr + 0.3)), self.e9, self.atr, cfg())
        self.assertIsNone(trig)

    def test_no_touch_no_signal(self):
        e = self.e9 + 3 * self.atr
        p = [(e + 1, e, e + .5), (e + 1.5, e + .4, e + 1.4), (e + 2, e + 1.2, e + 1.9)]
        self.assertIsNone(PB.find_trigger(bars_5m(p), self.e9, self.atr, cfg()))

    def test_forming_bar_ignored(self):
        now = dt.datetime.combine(DAY, dt.time(9, 52), ET)        # 09:50 bar still forming
        self.assertEqual(len(PB.closed_5m(bars_5m(self.path()), DAY, now)), 4)

    def test_evaluate_plan_and_alert_text(self):
        info = {"ticker": "AAA", "ret_3m": 45.0, "ret_rank_top_pct": 3, "base_tight": {"ok": True}}
        now = dt.datetime.combine(DAY, dt.time(10, 5), ET)
        r = PB.evaluate(info, self.d, bars_5m(self.path()), DAY, now, cfg())
        self.assertTrue(r["signal"], r)
        self.assertEqual(r["level_name"], "ema9")
        p = r["plan"]
        self.assertAlmostEqual(p["stop"], round(self.e9 - 0.1, 4), places=3)
        self.assertEqual(set(p["targets"]), {"1R", "2R", "3R"})
        msg = TG.build_alert([], "10:05", pullbacks=[r])
        self.assertIn("🎯 ข้อ A ย่อลงแนวรับ", msg)
        self.assertIn("แนวรับ EMA9", msg)
        self.assertIn("ฐานแน่น", msg)

    def test_stopped_out_not_alerted(self):
        p = self.path() + [(self.e9 + 0.3, self.e9 - 0.4, self.e9 - 0.3)]
        info = {"ticker": "AAA"}
        now = dt.datetime.combine(DAY, dt.time(10, 30), ET)
        r = PB.evaluate(info, self.d, bars_5m(p), DAY, now, cfg())
        self.assertFalse(r["signal"])
        self.assertEqual(r["status"], "STOPPED")


class Watchlist(unittest.TestCase):
    def test_load_and_age(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "momentum.json")
            with open(src, "w") as f:
                json.dump({"as_of": "2026-11-12", "leaders": [{"ticker": "AAA"}],
                           "strong": [{"ticker": "AAA"}, {"ticker": "BBB", "secret": 1}]}, f)
            PB.export_watchlist(src, dt.date(2026, 11, 12), tmp)
            rows, as_of = PB.load_watchlist(DAY, cfg(), tmp)
            self.assertEqual([r["ticker"] for r in rows], ["AAA", "BBB"])
            self.assertNotIn("secret", rows[1])
            self.assertEqual(as_of, "2026-11-12")
            rows, _ = PB.load_watchlist(dt.date(2026, 11, 20), cfg(), tmp)          # too old
            self.assertEqual(rows, [])


class Dedup(unittest.TestCase):
    """One message per stock per day across Scanner B and ข้อ A."""

    def run_send(self, tmp, rep, pb):
        args = types.SimpleNamespace(state_dir=tmp, dry_run=False)
        sent = []
        held = {"ok": True, "sig": "first_retest"}                     # held + 🟢 → still alerts with sound
        gate = {"as_of": "2026-11-13", "t": {t: held for t in ("XYZ", "QQQ")}}
        with mock.patch.object(run_cycle.tg, "send_telegram", side_effect=lambda m, silent: sent.append(m) or True), \
             mock.patch.object(run_cycle.tg, "load_invest_gate", return_value=gate), \
             mock.patch.object(run_cycle.trade_journal, "record_alerts"), \
             mock.patch("options_shadow.record_alerts"):
            run_cycle.send_new_alerts(rep, DAY, args, pb)
        return sent

    def b(self, t):
        return {"ticker": t, "signal": True, "entry_price": 10.0, "signal_time_et": "2026-11-13 10:10",
                "yesterday_high": 9.8, "premarket_high": 9.9, "hod_before_signal": 9.95, "atr14": 0.5}

    def a(self, t):
        return {"ticker": t, "signal": True, "entry_price": 20.0, "signal_time_et": "2026-11-13 10:14",
                "level_name": "ema21", "level": 19.5, "touch_et": "10:00", "prev_bar_high": 19.9,
                "plan": PB.make_plan(20.0, 19.4, cfg())}

    def test_same_run_one_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            sent = self.run_send(tmp, {"evaluated": [self.b("XYZ")]}, {"evaluated": [self.a("XYZ"), self.a("QQQ")]})
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0].count("<b>XYZ</b>"), 1)
            self.assertIn("ย่อลงแนวรับด้วย", sent[0])
            self.assertIn("<b>QQQ</b>", sent[0])

    def test_later_signal_recorded_not_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_send(tmp, {"evaluated": [self.b("XYZ")]}, None)
            sent = self.run_send(tmp, None, {"evaluated": [self.a("XYZ")]})
            self.assertEqual(sent, [])
            self.assertIn("XYZ", run_cycle.read_pb_alerted(tmp, DAY))
            sent = self.run_send(tmp, None, {"evaluated": [self.a("XYZ")]})       # no repeat either
            self.assertEqual(sent, [])


class PortfolioOnly(Dedup):
    """17 Dec 2026: swing signals of stocks not held (or held but not ⭐/🟢) are recorded, not sent."""

    def test_not_held_recorded_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            sent = self.run_send(tmp, {"evaluated": [self.b("ZZZ")]}, None)
            self.assertEqual(sent, [])
            self.assertIn("ZZZ", run_cycle.read_alerted(tmp, DAY))       # still journaled for the EOD scoring

    def test_add_point_rules(self):
        tg = run_cycle.tg
        gate = {"t": {"A": {"ok": True, "wk": "1–2"}, "B": {"ok": True, "sig": "x", "ext": "ยืด"},
                      "C": {"ok": True}, "D": {"ok": False, "sig": "x"}}}
        self.assertEqual([t for t in "ABCDE" if tg.is_portfolio_add(t, gate)], ["A"])
        self.assertFalse(tg.is_portfolio_add("A", None))


class PortfolioUniverse(unittest.TestCase):
    """17 Dec 2026: ข้อ A watches only the held stocks (INVEST_GATE), stats start fresh at stats_since."""
    NOW = dt.datetime(2026, 12, 18, 11, 0, tzinfo=ET)

    def run_pb(self, universe, gate_raw):
        c = cfg()
        c["universe"] = universe
        seen = []
        fetcher = lambda tickers: (seen.append(list(tickers)) or {})
        with mock.patch.object(PB, "load_config", return_value=c), \
                mock.patch.object(PB, "load_watchlist", return_value=([{"ticker": "MOM"}], "2026-12-17")) as lw, \
                mock.patch.dict(os.environ, {TG.GATE_ENV: gate_raw or ""}):
            out = PB.run(DAY, now=self.NOW, fetcher=fetcher,
                         caps_fetcher=lambda t: self.fail("market-cap filter must be skipped for the portfolio"))
        return out, seen, lw

    def test_portfolio_uses_held_only(self):
        gate = json.dumps({"as_of": "2026-12-17", "t": {"ZZH": {}, "AAA": {}}})
        out, seen, lw = self.run_pb("portfolio", gate)
        lw.assert_not_called()
        self.assertEqual(seen, [["AAA", "ZZH"]])
        self.assertEqual([e["ticker"] for e in out["evaluated"]], ["AAA", "ZZH"])
        self.assertEqual((out["as_of"], out["watch"], out["error"]), ("2026-12-17", 2, None))

    def test_empty_gate_is_error(self):
        for raw in (None, json.dumps({"as_of": "2026-12-17", "t": {}})):
            out, seen, lw = self.run_pb("portfolio", raw)
            self.assertEqual(out["error"], "ไม่มีรายชื่อหุ้นในพอร์ต (INVEST_GATE ว่าง)")
            self.assertEqual((out["evaluated"], seen), ([], []))
            lw.assert_not_called()

    def test_stale_gate_is_error(self):
        for as_of in ("2026-11-08", None):                       # DAY = 13 Nov -> 5 days old / missing date
            gate = {"t": {"AAA": {}}}
            if as_of:
                gate["as_of"] = as_of
            out, seen, lw = self.run_pb("portfolio", json.dumps(gate))
            self.assertIn("รายชื่อหุ้นในพอร์ตเก่าเกินไป", out["error"])
            self.assertEqual((out["evaluated"], seen), ([], []))

    def test_gate_four_days_old_ok(self):
        out, seen, lw = self.run_pb("portfolio", json.dumps({"as_of": "2026-11-09", "t": {"AAA": {}}}))
        self.assertIsNone(out["error"])
        self.assertEqual(seen, [["AAA"]])

    def test_momentum_unchanged(self):
        c = cfg()
        c["universe"] = "momentum"
        c["min_market_cap"] = 0
        with mock.patch.object(PB, "load_config", return_value=c), \
                mock.patch.object(PB, "load_watchlist", return_value=([{"ticker": "MOM"}], "2026-12-17")):
            out = PB.run(DAY, now=self.NOW, fetcher=lambda t: {})
        self.assertEqual([e["ticker"] for e in out["evaluated"]], ["MOM"])
        self.assertEqual(PB.DEFAULTS["universe"], "momentum")
        self.assertIsNone(PB.DEFAULTS["stats_since"])

    def test_stats_since_ignores_older_rows(self):
        import trade_journal
        rows = [{"date": d, "ticker": "AAA", "result_r": r, "pnl_usd": r * 100, "exit_reason": "stop"}
                for d, r in (("2026-12-16", "-1"), ("2026-12-17", "-1"), ("2026-12-18", "2"), ("2026-12-19", "1"))]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.csv")
            trade_journal._write_trades(rows, path)
            self.assertEqual(trade_journal.stats(path)["trades"], 4)
            st = trade_journal.stats(path, since="2026-12-18")
            self.assertEqual((st["trades"], st["total_r"], st["since"]), (2, 3.0, "2026-12-18"))
            self.assertEqual(trade_journal.stats(path, since="2027-01-01"), {"trades": 0})


class GapList(unittest.TestCase):
    """One gap list per day from 09:00 ET; resend + delete the old one only on a new ticker or new news."""

    def payload(self, *rows):
        return {"scan_time_et": "09:00", "scan_date": "2026-11-13", "criteria": {}, "results": [
            {"ticker": t, "price": 10.0, "gap_pct": 5.0, "premarket_volume": 100000, "catalyst": c} for t, c in rows]}

    def post(self, tmp, payload, hm, ids=(11,)):
        args = types.SimpleNamespace(state_dir=tmp, dry_run=False)
        start = dt.datetime.combine(DAY, dt.time(*hm), run_cycle.ET)
        sent, deleted = [], []
        gate = {"as_of": "2026-11-13", "t": {"HELD": {"ok": True}}}
        with mock.patch.object(run_cycle.tg, "send_telegram_ids",
                               side_effect=lambda m, silent: sent.append(m) or list(ids)), \
             mock.patch.object(run_cycle.tg, "delete_messages", side_effect=lambda x: deleted.extend(x) or True), \
             mock.patch.object(run_cycle.tg, "load_invest_gate", return_value=gate):
            run_cycle.post_gap_report(payload, None, DAY, start, "A+B", args)
        return sent, deleted

    def test_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = self.payload(("AAA", None), ("HELD", None))
            self.assertEqual(self.post(tmp, p1, (8, 30)), ([], []))                 # before 09:00: nothing
            sent, deleted = self.post(tmp, p1, (9, 0))
            self.assertEqual(len(sent), 1)
            self.assertLess(sent[0].index("📌 <b>HELD</b>"), sent[0].index("<b>AAA</b>"))   # holdings first
            self.assertEqual(deleted, [])
            self.assertEqual(self.post(tmp, self.payload(("AAA", None)), (9, 30)), ([], []))  # dropped only
            sent, deleted = self.post(tmp, self.payload(("AAA", "FDA approval"), ("HELD", None)), (10, 0), ids=(12,))
            self.assertIn("ข่าวใหม่ AAA", sent[0])
            self.assertEqual(deleted, [11])
            sent, deleted = self.post(tmp, self.payload(("AAA", "FDA"), ("NEW", None)), (10, 30), ids=(13,))
            self.assertIn("ตัวใหม่ NEW", sent[0])
            self.assertEqual(deleted, [12])

    def test_week_end(self):
        self.assertTrue(run_cycle.last_trading_day_of_week(dt.date(2026, 12, 11)))      # Friday
        self.assertFalse(run_cycle.last_trading_day_of_week(dt.date(2026, 12, 10)))
        self.assertTrue(run_cycle.last_trading_day_of_week(dt.date(2026, 11, 27)))     # Fri half day
        self.assertTrue(run_cycle.last_trading_day_of_week(dt.date(2026, 12, 24)))     # Thu before Christmas


class AlertWindow(unittest.TestCase):
    """--alert: full check 10:00–11:30, ข้อ A only 09:50–10:00 and 11:30–15:40 (13:10 on early-close days)."""

    def route(self, day, hm):
        now = dt.datetime.combine(day, dt.time.fromisoformat(hm), ET)
        calls = []
        with mock.patch.object(run_cycle, "run_alert", side_effect=lambda n, a: calls.append("full") or 0), \
             mock.patch.object(run_cycle, "run_pullback_only", side_effect=lambda n, a: calls.append("pb") or 0), \
             mock.patch.object(run_cycle.dt, "datetime", wraps=dt.datetime) as m, \
             mock.patch.object(sys, "argv", ["run_cycle.py", "--alert"]):
            m.now.return_value = now
            run_cycle.main()
        return calls[0] if calls else None

    def test_routes(self):
        d = dt.date(2026, 12, 2)
        self.assertEqual(self.route(d, "09:40"), None)
        self.assertEqual(self.route(d, "09:55"), "pb")
        self.assertEqual(self.route(d, "10:30"), "full")
        self.assertEqual(self.route(d, "13:05"), "pb")
        self.assertEqual(self.route(d, "15:35"), "pb")
        self.assertEqual(self.route(d, "15:50"), None)
        self.assertEqual(self.route(dt.date(2026, 12, 24), "13:20"), None)     # early close 13:00
        self.assertEqual(self.route(dt.date(2026, 12, 24), "12:55"), "pb")


if __name__ == "__main__":
    unittest.main()
