"""Gold holdings in the portfolio total."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portfolio_stage import summary as S  # noqa: E402


class Gold(unittest.TestCase):
    def test_read_and_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "gold.csv")
            with open(p, "w", encoding="utf-8") as f:
                f.write("account,grams,cost,cost_currency,as_of,note\n"
                        "Dime MTS-GOLD,7.6639,1016.17,USD,2026-12-02,\nMeGold,4.26057,20000,THB,2026-12-02,DCA\n")
            items = S.read_gold(p)
        self.assertEqual(len(items), 2)
        val, cost, rows, probs = S.gold_value(items, 3617.22, 33.88)
        self.assertAlmostEqual(rows[0]["usd"], 891.3, delta=0.5)          # Dime shows 891.28
        self.assertAlmostEqual(rows[1]["thb"], 16769.6, delta=60)         # MeGold shows 16,769.60
        self.assertAlmostEqual(cost, 1016.17 + 20000 / 33.88, delta=0.05)
        self.assertEqual(probs, [])
        self.assertEqual(S.gold_value([], 3617, 33.88), (None, None, [], []))
        self.assertEqual(S.read_gold(os.path.join("nope", "gold.csv")), [])


if __name__ == "__main__":
    unittest.main()
