import csv
import os
import tempfile
import unittest

import options_shadow as OS


class OldPullbackRowsDropped(unittest.TestCase):
    """17 Dec 2026: the options shadow stats skip 🎯 ข้อ A rows from before ข้อ A restarted (stats_since)."""

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
        rows = [("2026-12-16", "AAA", "A"), ("2026-12-16", "BBB", "B"), ("2026-12-18", "CCC", "A"),
                ("2026-12-18", "DDD", "B")]
        with open(self.path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, ["date", "ticker", "kind", "liquid", "est_pct"])
            w.writeheader()
            for d, t, k in rows:
                w.writerow({"date": d, "ticker": t, "kind": k, "liquid": "True", "est_pct": "10"})

    def tearDown(self):
        os.remove(self.path)

    def test_drop_old_a(self):
        rows = OS._read_csv(self.path)
        self.assertEqual([r["ticker"] for r in OS.drop_old_a(rows, "2026-12-18")], ["BBB", "CCC", "DDD"])
        self.assertEqual(len(OS.drop_old_a(rows, None)), 4)

    def test_stats_a_since(self):
        self.assertEqual(OS.stats(self.path)["signals"], 4)
        st = OS.stats(self.path, a_since="2026-12-18")
        self.assertEqual((st["signals"], st["liquid"]), (3, 3))


if __name__ == "__main__":
    unittest.main()
