import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portfolio_stage import accumulate as AC, gate_export as GX  # noqa: E402
from portfolio_stage.config import DEFAULTS as BASE  # noqa: E402
import telegram_notify as TN  # noqa: E402

DEFAULTS = {**BASE, "sizing": {**BASE["sizing"], "method": "risk"}}     # the old risk-based rules
TW = BASE                                                              # default: target weight


def row(**kw):
    r = {"p": 450.0, "stop": 426.0, "value": 800.0, "tier": "A",
         "add_gate": {"allowed": True, "extended": None},
         "weekly_levels": {"stop": 422.14},
         "daily_entry": {"signal": "weekly_support", "shown": True}}
    r.update(kw)
    return r


class TestTargetWeight(unittest.TestCase):
    # total $22,000, tier A target 8% = $1,760, held $800 → room $960
    def test_normal_third(self):
        sz = AC.position_size(row(daily_entry={"signal": "first_retest", "shown": True}), 22000, TW)
        self.assertEqual((sz["kind"], sz["limited_by"]), ("normal", "tranche"))
        self.assertAlmostEqual(sz["usd"], 320, delta=0.5)
        self.assertIn("ไม้ 1/3", sz["text"])
        self.assertIn("เป้า 8%", sz["text"])
        self.assertIn("จุดทบทวน $426.00", sz["text"])

    def test_star_half(self):
        sz = AC.position_size(row(daily_entry={"signal": "weekly_support", "shown": True, "grade": "⭐"}), 22000, TW)
        self.assertAlmostEqual(sz["usd"], 480, delta=0.5)
        self.assertEqual(sz["stop"], 422.14)              # weekly stop for a weekly signal
        self.assertTrue(sz["text"].startswith("⭐ ไม้ 1/2"))

    def test_small_sixth(self):
        sz = AC.position_size(row(daily_entry={"signal": "weekly_support", "shown": True, "note": "ติดแนวต้าน"}),
                              22000, TW)
        self.assertAlmostEqual(sz["usd"], 160, delta=0.5)
        self.assertTrue(sz["text"].startswith("ไม้เล็ก 1/6 ~$"))

    def test_full_and_fill(self):
        self.assertEqual(AC.position_size(row(value=1750.0), 22000, TW)["limited_by"], "full")   # $10 left < $20
        sz = AC.position_size(row(value=1700.0), 22000, TW)                                      # $60 × 1/3 = $20? no: 20
        self.assertIn(sz["limited_by"], ("tranche", "fill"))
        self.assertLessEqual(sz["usd"], 60.01)

    def test_stop_does_not_change_size(self):
        a = AC.position_size(row(stop=449.0), 22000, TW)["usd"]
        b = AC.position_size(row(stop=300.0), 22000, TW)["usd"]
        self.assertEqual(a, b)

    def test_none_when_extended(self):
        self.assertIsNone(AC.position_size(row(add_gate={"allowed": True, "extended": {"text": "x"}}), 22000, TW))


class TestSizing(unittest.TestCase):
    def test_risk_based(self):
        sz = AC.position_size(row(), 22000, DEFAULTS)     # 0.25% of 22,000 = $55 risk, weekly stop 422.14
        self.assertAlmostEqual(sz["risk_usd"], 55, delta=0.5)
        self.assertAlmostEqual(sz["usd"], 55 / (450 - 422.14) * 450, delta=1)
        self.assertEqual(sz["limited_by"], "risk")
        self.assertFalse(sz["half"])

    def test_daily_stop_for_daily_signal(self):
        r = row(daily_entry={"signal": "first_retest", "shown": True})
        self.assertEqual(AC.position_size(r, 22000, DEFAULTS)["stop"], 426.0)

    def test_half_when_little_room(self):
        r = row(daily_entry={"signal": "weekly_support", "shown": True, "note": "ติดแนวต้าน"})
        full = AC.position_size(row(), 22000, DEFAULTS)["usd"]
        sz = AC.position_size(r, 22000, DEFAULTS)
        self.assertTrue(sz["half"])
        self.assertAlmostEqual(sz["usd"], full / 2, delta=1)
        self.assertTrue(sz["text"].startswith("ไม้เล็ก"))

    def test_tier_cap(self):
        r = row(stop=449.0, weekly_levels={"stop": 449.0}, tier="C", value=500.0)  # tight stop → huge size
        sz = AC.position_size(r, 22000, DEFAULTS)                                # C cap 3% = $660 − 500 held
        self.assertEqual(sz["limited_by"], "cap")
        self.assertAlmostEqual(sz["usd"], 160, delta=0.5)

    def test_full(self):
        sz = AC.position_size(row(value=2000.0), 22000, DEFAULTS)              # A cap 8% = $1,760 < held
        self.assertEqual((sz["limited_by"], sz["usd"]), ("full", 0.0))

    def test_none_when_not_shown_or_extended(self):
        self.assertIsNone(AC.position_size(row(daily_entry={"signal": None, "shown": False}), 22000, DEFAULTS))
        self.assertIsNone(AC.position_size(row(add_gate={"allowed": True, "extended": {"text": "x"}}),
                                           22000, DEFAULTS))
        self.assertIsNone(AC.position_size(row(), None, DEFAULTS))

    def test_gate_and_alert_line(self):
        r = row()
        r["daily_entry"]["size"] = AC.position_size(r, 22000, DEFAULTS)
        pay = GX.build_payload({"MSFT": r}, "2026-12-05")
        self.assertIn("sz", pay["t"]["MSFT"])
        line = TN.invest_line("MSFT", pay)
        self.assertIn("📏", line)


class TestGroupAndEarnings(unittest.TestCase):
    # total $22,000 · tier A room $960 · 🟢 1/3 = $320
    def norm(self, **kw):
        return row(daily_entry={"signal": "first_retest", "shown": True}, **kw)

    def test_group_cap_limits(self):          # tech cap 18% = $3,960 · group holds $3,800 → $160 left
        sz = AC.position_size(self.norm(group="tech"), 22000, TW, {"group_usd": {"tech": 3800.0}})
        self.assertEqual(sz["limited_by"], "group")
        self.assertAlmostEqual(sz["usd"], 160, delta=0.5)
        self.assertIn("เพดานกลุ่ม tech 18%", sz["text"])

    def test_group_full(self):                # health cap 15% = $3,300 · group holds $3,400
        sz = AC.position_size(self.norm(group="health"), 22000, TW, {"group_usd": {"health": 3400.0}})
        self.assertEqual((sz["limited_by"], sz["usd"]), ("group_full", 0.0))
        self.assertIn("เต็มเพดาน", sz["text"])

    def test_group_room_enough(self):
        sz = AC.position_size(self.norm(group="tech"), 22000, TW, {"group_usd": {"tech": 1000.0}})
        self.assertEqual(sz["limited_by"], "tranche")

    def test_earnings_half_and_warning(self):  # Fri 2026-12-04 → Wed 12-09 = 3 trading days
        sz = AC.position_size(self.norm(earnings_date="2026-12-09"), 22000, TW, {"as_of": "2026-12-04"})
        self.assertAlmostEqual(sz["usd"], 160, delta=0.5)
        self.assertEqual(sz["earnings"], "2026-12-09")
        self.assertTrue(sz["text"].startswith("⚠️ งบออก 9/12 — ไม่ควรเติมก่อนงบ"))
        self.assertIn("ครึ่งไม้", sz["text"])

    def test_earnings_far_or_past(self):
        for d in ("2026-12-20", "2026-12-01"):
            sz = AC.position_size(self.norm(earnings_date=d), 22000, TW, {"as_of": "2026-12-04"})
            self.assertNotIn("earnings", sz)
            self.assertAlmostEqual(sz["usd"], 320, delta=0.5)


class TestWeightAlerts(unittest.TestCase):
    def test_base_total_vs_stocks(self):
        from portfolio_stage import cli
        rows = {"NVDA": {"tier": "A", "value": 1601.0, "weight_pct": 8.2}}
        self.assertEqual(len(cli.weight_alerts(rows, TW)), 1)               # stocks only: 8.2% > 8%
        self.assertEqual(cli.weight_alerts(rows, TW, 21970.0), [])          # whole portfolio: 7.3%


if __name__ == "__main__":
    unittest.main()


class TestRolesAndTakeProfit(unittest.TestCase):
    def _cfg(self):
        from portfolio_stage.config import load_config
        cfg = load_config(os.path.join(os.path.dirname(__file__), "..", "config.yaml"))
        cfg["sizing"]["group_cap_pct"] = {"semi": 20}
        return cfg

    def _row(self, value, role="", **kw):
        r = {"p": 100.0, "value": value, "tier": "A", "group": "semi", "stop": 90.0, "role": role,
             "daily_entry": {"shown": True, "grade": "🟢", "signal": "ema21"}, "add_gate": {"allowed": True}}
        r.update(kw)
        return r

    def test_role_of(self):
        from portfolio_stage.accumulate import role_of
        self.assertEqual(role_of({"role": "core"}), "core")
        self.assertEqual(role_of({"role": "DIV"}), "div")
        self.assertEqual(role_of({"role": ""}), "out")
        self.assertEqual(role_of({}, any_roles=False), "core")

    def test_out_of_plan_never_adds(self):
        from portfolio_stage.accumulate import position_size
        sz = position_size(self._row(100), 10000, self._cfg(), {"any_roles": True, "group_usd": {"semi": 500}})
        self.assertEqual(sz["usd"], 0)
        self.assertIn("tier C/ETF ธีม — ไม่เติม", sz["text"])

    def test_no_roles_means_old_behaviour(self):
        from portfolio_stage.accumulate import position_size
        sz = position_size(self._row(100), 10000, self._cfg(), {"group_usd": {"semi": 500}})
        self.assertGreater(sz["usd"], 0)

    def test_core_first_counts_only_plan_holdings(self):
        from portfolio_stage.accumulate import position_size
        ctx = {"any_roles": True, "group_usd": {"semi": 2100}, "group_plan_usd": {"semi": 300}}
        sz = position_size(self._row(300, "core"), 10000, self._cfg(), ctx)
        self.assertGreater(sz["usd"], 100)            # group over cap overall, core still gets its tranche
        self.assertIn("ขาย tier C/ETF ธีมในกลุ่ม", sz["text"])

    def test_plan_alerts(self):
        from portfolio_stage.cli import plan_alerts
        cfg = self._cfg()
        rows = {"AAA": self._row(1000, "core", sma10w=70.0),
                "ZZZ": self._row(1500, sma10w=100.0, below_sma30w_weeks=2)}
        out = plan_alerts(rows, cfg, 10000, {"ZZZ": {"below_sma30w_weeks": 1}})
        kinds = [k for k, _ in out]
        txt = " ".join(t for _, t in out)
        self.assertIn("Weights", kinds)
        self.assertIn("ZZZ 15.0%", txt)               # out-of-plan named for cutting
        self.assertIn("ขาย 1/4", txt)                   # AAA +43% above the 10-week line
        self.assertIn("tier C/ETF ธีม → ขายตอนเด้ง: ZZZ 2", txt)
        again = plan_alerts(rows, cfg, 10000, rows)     # same state as last run → no repeat take-profit alerts
        self.assertNotIn("Take profit", [k for k, _ in again])


class TestTierOnlyRoles(unittest.TestCase):
    """18 Dec 2026: the meta.csv role column is gone — A = core, B/EC = div, C/ET = out."""

    def test_role_from_tier(self):
        from portfolio_stage.accumulate import role_from_tier, role_of
        self.assertEqual(role_from_tier("A"), "core")
        self.assertEqual(role_from_tier("b"), "div")
        self.assertEqual(role_from_tier("EC"), "div")          # broad ETF (SMH) counts as B
        for t in ("C", "ET", None, ""):
            self.assertIsNone(role_from_tier(t))
            self.assertEqual(role_of({"role": role_from_tier(t)}), "out")


class TestTierAlerts(unittest.TestCase):
    """🧪 suggested-tier change in the morning message (18 Dec 2026)."""

    def test_changes_only(self):
        from portfolio_stage.cli import tier_alerts
        rows = {"AAA": {"tier": "A", "tier_suggested": "B", "tier_suggested_why": "ติดวัฏจักร"},
                "BBB": {"tier": "B", "tier_suggested": "B"},
                "CCC": {"tier": "C", "tier_suggested": "B"},          # new holding, differs → alert
                "DDD": {"tier": "A", "tier_suggested": "A"}}          # new holding, same → quiet
        prev = {"AAA": {"tier_suggested": "A"}, "BBB": {"tier_suggested": "B"}}
        out = tier_alerts(rows, prev)
        txt = " ".join(x for _, x in out)
        self.assertEqual([k for k, _ in out], ["Tier suggestion", "Tier suggestion"])
        self.assertIn("**AAA** tier แนะนำเปลี่ยน A → B (ติดวัฏจักร)", txt)
        self.assertIn("**CCC** tier แนะนำเปลี่ยน – → B", txt)
        self.assertEqual(tier_alerts(rows, {}), [])               # no previous run → no flood
        back = {"AAA": {"tier": "A", "tier_suggested": "A"}}
        self.assertIn("ตรงกับ tier ใน meta.csv แล้ว", tier_alerts(back, {"AAA": {"tier_suggested": "B"}})[0][1])
