import datetime as dt
import json
import unittest
from unittest import mock

import telegram_notify as TG
from portfolio_stage import gate_export as GX

ROWS = {
    "RBRK": {"tier": "B", "stage": 2, "add_gate": {"allowed": True, "by": "weekly Stage 2", "reason": None},
             "daily_entry": {"signal": "first_retest", "shown": True}, "earnings_date": "2026-11-30"},
    "NVDA": {"tier": "A", "stage": 4, "add_gate": {"allowed": False, "by": None,
                                                    "reason": "weekly: still falling — new low 0 week(s) ago"},
             "daily_entry": {"signal": "first_retest", "shown": False, "hidden_reason": "gate"},
             "earnings_date": "2027-02-25"},
}


class TestPayload(unittest.TestCase):
    def test_build(self):
        p = GX.build_payload(ROWS, "2026-11-30", 7)
        self.assertEqual(p["as_of"], "2026-11-30")
        r, n = p["t"]["RBRK"], p["t"]["NVDA"]
        self.assertEqual((r["tier"], r["st"], r["ok"], r["sig"], r["earn"]), ("B", 2, 1, "first_retest", "2026-11-30"))
        self.assertEqual(n["ok"], 0)
        self.assertNotIn("sig", n)            # hidden daily signals are not passed on
        self.assertNotIn("earn", n)           # earnings far away
        self.assertTrue(n["why"].startswith("weekly: still falling"))

    def test_push_without_gh(self):
        with mock.patch("shutil.which", return_value=None):
            ok, note = GX.push({"v": 1, "as_of": "2026-11-30", "t": {}}, {"gate_export": {"enabled": True}})
        self.assertFalse(ok)
        self.assertIn("gh", note)

    def test_push_uses_stdin_not_args(self):
        payload = GX.build_payload(ROWS, "2026-11-30")
        with mock.patch("shutil.which", return_value="/usr/bin/gh"), \
             mock.patch("subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            ok, note = GX.push(payload, {"gate_export": {"enabled": True}})
        self.assertTrue(ok)
        args, kw = run.call_args
        self.assertEqual(args[0][1:], ["secret", "set", "INVEST_GATE", "--repo", "KiaNawin/premarket-scanner"])
        self.assertNotIn("RBRK", " ".join(args[0]))      # value goes on stdin, never on the command line
        self.assertEqual(json.loads(kw["input"])["t"]["RBRK"]["ok"], 1)
        self.assertIn("RBRK", note)


    def test_off_by_default(self):
        with mock.patch("subprocess.run") as run:
            ok, note = GX.push({"v": 1, "as_of": "2026-11-30", "t": {}}, {})
        self.assertFalse(ok)
        run.assert_not_called()


class TestAlertLine(unittest.TestCase):
    def setUp(self):
        self.gate = TG.load_invest_gate(json.dumps(GX.build_payload(ROWS, "2026-11-30")))

    def test_allowed_with_earnings(self):
        s = TG.invest_line("RBRK", self.gate, dt.date(2026, 11, 30))
        self.assertIn("🟢 ผ่านเกณฑ์เติม — มีจุดเติมรายวัน", s)
        self.assertIn("tier B", s)
        self.assertIn("retest ครั้งแรก", s)
        self.assertIn("งบออก 30 พ.ย.", s)

    def test_allowed_without_daily_signal_waits(self):
        # RBRK 7 ธ.ค.: Stage 2 but no daily entry, 12% above the weekly support → must not read like "buy now"
        rows = {"RBRK": {"tier": "B", "stage": 2, "add_gate": {"allowed": True, "by": "Stage 2 รายสัปดาห์"},
                         "daily_entry": {"signal": None, "shown": False},
                         "weekly_levels": {"near": False, "support": {"lo": 99.22, "hi": 106.78}}}}
        gate = TG.load_invest_gate(json.dumps(GX.build_payload(rows, "2026-12-07")))
        s = TG.invest_line("RBRK", gate, dt.date(2026, 12, 7))
        self.assertIn("🟡 ผ่านเกณฑ์เติม — ยังไม่มีจุดเติม รอย่อ", s)
        self.assertIn("แนวรับรายสัปดาห์ $99.22–106.78", s)
        self.assertNotIn("✅", s)

    def test_blocked_and_not_held(self):
        self.assertIn("🔴 ยังไม่ผ่านเกณฑ์เติม", TG.invest_line("NVDA", self.gate, dt.date(2026, 11, 30)))
        self.assertIn("ไม่ได้ถืออยู่", TG.invest_line("AMAT", self.gate, dt.date(2026, 11, 30)))

    def test_stale_and_missing(self):
        self.assertIn("เก่า 6 วัน", TG.invest_line("RBRK", self.gate, dt.date(2026, 12, 6)))
        self.assertIsNone(TG.invest_line("RBRK", None))
        self.assertIsNone(TG.load_invest_gate("not json"))
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(TG.load_invest_gate())

    def test_alert_message(self):
        r = {"ticker": "RBRK", "entry_price": 110.0, "signal_time_et": "2026-11-30 10:55", "gap_pct": 1.0}
        msg = TG.build_alert([r], "10:55", gate=self.gate)
        self.assertIn(TG.TRADE_TAG, msg)
        self.assertIn("🏦 ลงทุนยาว: 🟢 ผ่านเกณฑ์เติม", msg)
        self.assertNotIn("🏦", TG.build_alert([r], "10:55"))          # no secret -> unchanged message


if __name__ == "__main__":
    unittest.main()
