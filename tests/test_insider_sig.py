"""Insider buys/sells: cluster + CEO/CFO buy signal, sell cluster, alerts only when new (13 ธ.ค.)."""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portfolio_stage import insider_sig as IS  # noqa: E402
from portfolio_stage.config import load_config  # noqa: E402

AS_OF = dt.date.today()


def day(n):
    return (AS_OF - dt.timedelta(days=n)).isoformat()


def tr(n, who, pos, kind, value):
    return {"date": day(n), "insider": who, "position": pos, "type": kind, "shares": 100.0, "value": value}


class InsiderSig(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()

    def test_cluster_buy(self):
        ins = {"trades_6m": [tr(3, "A", "Director", "buy", 50_000), tr(5, "B", "Officer", "buy", 40_000),
                             tr(4, "A", "Director", "buy", 10_000)]}
        s = IS.signal(ins, AS_OF, self.cfg)
        self.assertTrue(s["buy_signal"])
        self.assertEqual(s["buyers"], 2)                 # same person twice = one buyer
        self.assertEqual(s["buy_value"], 100_000)
        self.assertEqual(s["last_buy"], day(3))

    def test_single_ceo_buy_threshold(self):
        big = IS.signal({"trades_6m": [tr(2, "C", "Chief Executive Officer", "buy", 150_000)]}, AS_OF, self.cfg)
        small = IS.signal({"trades_6m": [tr(2, "C", "Chief Executive Officer", "buy", 50_000)]}, AS_OF, self.cfg)
        director = IS.signal({"trades_6m": [tr(2, "D", "Director", "buy", 500_000)]}, AS_OF, self.cfg)
        self.assertTrue(big["buy_signal"])
        self.assertIn("CEO", big["text"])
        self.assertFalse(small["buy_signal"])
        self.assertFalse(director["buy_signal"])          # one director alone is not a cluster

    def test_window_and_sells(self):
        ins = {"trades_6m": [tr(40, "A", "Director", "buy", 1e6), tr(45, "B", "Director", "buy", 1e6),
                             tr(1, "X", "Officer", "sell", 1e6), tr(2, "Y", "Director", "sell", 2e6),
                             tr(3, "Z", "Chief Financial Officer", "sell", 3e6)]}
        s = IS.signal(ins, AS_OF, self.cfg)
        self.assertFalse(s["buy_signal"])                 # buys older than 30 days don't count
        self.assertEqual(s["buyers"], 0)
        self.assertTrue(s["sell_cluster"])
        self.assertEqual(s["sell_value"], 6_000_000)

    def test_old_cache_uses_transactions(self):
        ins = {"transactions": [dict(tr(2, "A", "Director", "buy", 1), text="Purchase"),
                                dict(tr(2, "B", "Director", "buy", 1), text="Purchase"),
                                dict(tr(2, "C", "Director", "other", 1), text="Stock Award")]}
        s = IS.signal(ins, AS_OF, self.cfg)
        self.assertTrue(s["buy_signal"])
        self.assertIsNone(IS.signal(None, AS_OF, self.cfg))

    def test_alert_only_when_new(self):
        ins = {"trades_6m": [tr(3, "A", "Director", "buy", 50_000), tr(5, "B", "Chief Financial Officer", "buy", 40_000)]}
        sig = IS.signal(ins, AS_OF, self.cfg)
        rows = {"FPS": {"insider_sig": sig}, "XYZ": {"insider_sig": None}}
        first = IS.alerts(rows, {})
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0][0], "Insider buy")
        self.assertIn("**FPS**", first[0][1])
        self.assertEqual(IS.alerts(rows, {"FPS": {"insider_sig": sig}}), [])          # same buy → no repeat
        newer = dict(sig, last_buy=day(1))
        self.assertEqual(len(IS.alerts({"FPS": {"insider_sig": newer}}, {"FPS": {"insider_sig": sig}})), 1)


if __name__ == "__main__":
    unittest.main()
