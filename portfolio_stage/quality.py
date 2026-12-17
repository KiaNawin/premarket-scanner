"""
Quality scores 0–5 (half points) from Yahoo fundamentals — only for what Yahoo provides; a score whose inputs are
missing stays null with the reason. Every cut-off lives in config.yaml → quality_scores. INFORMATION ONLY: nothing
here changes add_gate, daily_entry, the INV-07 labels, sizing or take-profit rules, and the user's tier in
portfolio/meta.csv is never changed (tier_suggested is a suggestion).

v2 (13 Dec 2026, claude/scanner-quality-v2.md) — `quality`:
  growth         revenue growth: TTM vs prior TTM (8 quarters) → latest quarter YoY → latest fiscal year YoY
  profitability  average of (a) net margin TTM and (b) owner cash margin TTM, both on the net-margin ladder:
                 (b) = (FCF − SBC) / revenue, or (OCF − SBC) / revenue while the company passes all 5 "growth capex 🏗"
                 checks (heavy, fast-growing capex funded by a profitable business). No SBC line → FCF/OCF alone
                 (`sbc_missing`). Banks / lenders (`lender`) and no cash-flow lines → (a) only.
  consistency    2.5 × share of periods with net income > 0 + 2.5 × share of periods with revenue up year on year,
                 over 12 quarter-equivalents: quarters after the latest fiscal year count 1, fiscal years count 4
                 (`consistency_basis` "annual" when years are used — Yahoo serves ~5 quarters; the run also stores
                 every quarter it sees, so the quarterly basis fills in over time). A period with revenue down ≥ 10%
                 YoY → `cyclical_rev`.
  balance_sheet  cash ≥ debt → 5 (cash ≥ 2× debt or no debt) else 4 · otherwise net debt / EBITDA TTM
                 (≤ 0.5 → 5 … > 4 → 0; EBITDA ≤ 0 → 0) · lenders keep debt-to-equity · current ratio < 1 → −0.5
  valuation      unchanged: forward P/E, else trailing P/E, else EV/Sales (cheaper = higher) — not in quality_pct
Extra fields: growth_capex, debt (⚠️ หนี้สูง / หนี้เพิ่ม, see debt_check), lender, cyclical_rev, consistency_basis, growth_trend, fcf_per_share, quality_notes,
tier_suggested / tier_mismatch (see suggest_tier). v1 (`scores`) is kept for `quality_v1` for one month.
"""
from __future__ import annotations

import datetime as dt
import math

FIELDS = ("growth", "profitability", "consistency", "balance_sheet", "valuation")
BUSINESS = ("growth", "profitability", "consistency", "balance_sheet")


def _ladder(x: float, steps: list[float], higher_is_better: bool = True) -> float:
    """steps = 5 ascending cut-offs -> score 0..5."""
    n = sum(1 for s in steps if x >= s) if higher_is_better else sum(1 for s in steps if x <= s)
    return float(n)


def half(x: float) -> float:
    """Nearest half point, halves rounded up (2.25 → 2.5)."""
    return math.floor(x * 2 + 0.5) / 2


def pct_of(q: dict | None) -> float | None:
    """quality_pct = four business scores (valuation excluded) / 20 × 100."""
    if not q or any(q.get(k) is None for k in BUSINESS):
        return None
    return round(sum(q[k] for k in BUSINESS) / 20 * 100, 1)


# ------------------------------------------------------------------------------------------------------------- v1
def scores(fu: dict | None, cfg: dict) -> tuple[dict, dict]:
    """Version 1 (until 13 Dec 2026) — kept as `quality_v1` for comparison."""
    q = cfg["quality_scores"]
    out = {k: None for k in FIELDS}
    why: dict[str, str] = {}
    if not fu:
        return out, {k: "no fundamentals" for k in FIELDS}

    g = fu.get("rev_growth") if fu.get("rev_growth") is not None else fu.get("rev_growth_q_yoy")
    if g is not None:
        out["growth"] = _ladder(g * 100, q["growth_pct"])
    else:
        why["growth"] = "no revenue growth from Yahoo"

    if fu.get("ni") is not None and fu.get("rev_ttm"):
        out["profitability"] = _ladder(fu["ni"] / fu["rev_ttm"] * 100, q["net_margin_pct"])
    else:
        why["profitability"] = "needs 4 quarters of revenue and net income"

    nq = fu.get("ni_quarters") or []
    if len(nq) >= 4:
        out["consistency"] = round(sum(1 for x in nq if x > 0) / len(nq) * 10) / 2      # nearest 0.5
    else:
        why["consistency"] = f"needs >= 4 quarters of net income; Yahoo has {len(nq)}"

    cash, debt, de, cr = fu.get("total_cash"), fu.get("total_debt"), fu.get("debt_to_equity"), fu.get("current_ratio")
    bs = None
    if cash is not None and debt is not None and cash >= debt:
        bs = 5.0 if debt == 0 or cash >= 2 * debt else 4.0
    elif de is not None:
        bs = _ladder(de, q["debt_to_equity"], higher_is_better=False)
    if bs is not None:
        if cr is not None and cr < 1:
            bs = max(0.0, bs - 0.5)
        out["balance_sheet"] = bs
    else:
        why["balance_sheet"] = "no cash/debt or debt-to-equity from Yahoo"

    out["valuation"], vwhy = _valuation(fu, q)
    if vwhy:
        why["valuation"] = vwhy
    return out, why


def _valuation(fu: dict, q: dict) -> tuple[float | None, str | None]:
    pe = fu.get("forward_pe") if (fu.get("forward_pe") or 0) > 0 else (
        fu.get("trailing_pe") if (fu.get("trailing_pe") or 0) > 0 else None)
    if pe is not None:
        return _ladder(pe, q["pe"], higher_is_better=False), None
    if fu.get("ev_to_sales") is not None and fu["ev_to_sales"] > 0:
        return _ladder(fu["ev_to_sales"], q["ev_to_sales"], higher_is_better=False), None
    return None, "no positive P/E or EV/Sales (loss-making with no sales multiple?)"


# ------------------------------------------------------------------------------------------- statement helpers
QLINES = {"rev": ("income", "revenue"), "ni": ("income", "net_income"), "ebitda": ("income", "ebitda"),
          "opinc": ("income", "operating_income"),
          "ocf": ("cashflow", "operating_cf"), "capex": ("cashflow", "capex"), "fcf": ("cashflow", "fcf"),
          "sbc": ("cashflow", "sbc"), "shares": ("balance", "shares"), "cash": ("balance", "cash"),
          "debt": ("balance", "total_debt"), "equity": ("balance", "equity"),
          "cur_assets": ("balance", "current_assets"), "cur_liab": ("balance", "current_liabilities")}


def _date(s: str) -> dt.date:
    return dt.date.fromisoformat(str(s)[:10])


def periods(fin_part: dict | None) -> list[dict]:
    """{income|balance|cashflow: {periods, line: [...]}} → [{period, rev, ni, …}] newest first (one row per period)."""
    rows: dict[str, dict] = {}
    for key, (kind, line) in QLINES.items():
        st = (fin_part or {}).get(kind) or {}
        for p, v in zip(st.get("periods") or [], st.get(line) or []):
            rows.setdefault(p, {"period": p})
            if v is not None:
                rows[p][key] = v
    return [rows[p] for p in sorted(rows, reverse=True)]


def merge_history(stored: dict | None, fin: dict | None, keep: int = 16) -> list[dict]:
    """Stored quarters (state) + Yahoo's quarters → newest first, Yahoo's numbers win. Keeps `keep` quarters."""
    rows = {p: {**r, "period": p} for p, r in (stored or {}).items()}
    for r in periods((fin or {}).get("quarterly")):
        rows.setdefault(r["period"], {"period": r["period"]}).update(r)
    return [rows[p] for p in sorted(rows, reverse=True)][:keep]


def _consecutive(rows: list[dict]) -> bool:
    return all(60 <= (_date(a["period"]) - _date(b["period"])).days <= 120 for a, b in zip(rows, rows[1:]))


def ttm(qs: list[dict], key: str, start: int = 0) -> float | None:
    """Sum of 4 consecutive quarters starting at `start` (0 = latest), or None."""
    w = qs[start:start + 4]
    if len(w) < 4 or any(r.get(key) is None for r in w) or not _consecutive(w):
        return None
    return float(sum(r[key] for r in w))


def year_ago(qs: list[dict], i: int) -> dict | None:
    """The quarter ~1 year before qs[i]."""
    d0 = _date(qs[i]["period"])
    return next((r for r in qs[i + 1:] if 340 <= (d0 - _date(r["period"])).days <= 390), None)


def _growth(new, old) -> float | None:
    if new is None or old is None or old <= 0:
        return None
    return new / old - 1


def quarter_yoy(qs: list[dict], key: str = "rev", n: int = 5) -> list[dict]:
    """YoY growth of `key` for up to n latest quarters that have a year-ago quarter."""
    out = []
    for i, r in enumerate(qs):
        if len(out) >= n:
            break
        ya = year_ago(qs, i)
        g = _growth(r.get(key), (ya or {}).get(key))
        if g is not None:
            out.append({"period": r["period"], "yoy_pct": round(g * 100, 1)})
    return out


# ------------------------------------------------------------------------------------------------------------ v2
def is_lender(profile: dict | None, ys: list[dict], qs: list[dict], cfg: dict) -> bool:
    """Banks / lenders: debt is their raw material, EBITDA and FCF don't mean what they mean elsewhere.
    Bank / mortgage industries always; 'Credit Services' only when Yahoo has no EBITDA line (SoFi yes, Visa/MA no)."""
    lc = (cfg["quality_scores"].get("lender") or {})
    p = profile or {}
    if (p.get("sector") or "") not in lc.get("sectors", ["Financial Services"]):
        return False
    ind = (p.get("industry") or "").lower()
    if any(w in ind for w in lc.get("industry_words", ["bank", "mortgage"])):
        return True
    no_ebitda = not any(r.get("ebitda") is not None for r in qs + ys)
    return no_ebitda and any(w in ind for w in lc.get("industry_words_if_no_ebitda", ["credit services"]))


def _pick(qs, ys, key, start=0):
    """TTM from quarters, else the latest fiscal year. → (value, 'ttm'|'fy'|None)."""
    v = ttm(qs, key, start)
    if v is not None:
        return v, "ttm"
    if start == 0 and ys and ys[0].get(key) is not None:
        return float(ys[0][key]), "fy"
    return None, None


def rev_growth(fu: dict | None, qs: list[dict], ys: list[dict]) -> tuple[float | None, str | None]:
    """Fraction (0.12 = +12%) and the basis, best first."""
    fu = fu or {}
    if fu.get("rev_growth") is not None:
        return float(fu["rev_growth"]), "TTM เทียบ TTM ก่อน"
    g = _growth(ttm(qs, "rev"), ttm(qs, "rev", 4))
    if g is not None:
        return g, "TTM เทียบ TTM ก่อน"
    if fu.get("rev_growth_q_yoy") is not None:
        return float(fu["rev_growth_q_yoy"]), "ไตรมาสล่าสุดเทียบปีก่อน"
    yy = quarter_yoy(qs, "rev", 1)
    if yy:
        return yy[0]["yoy_pct"] / 100, "ไตรมาสล่าสุดเทียบปีก่อน"
    if len(ys) >= 2:
        g = _growth(ys[0].get("rev"), ys[1].get("rev"))
        if g is not None:
            return g, "ปีงบล่าสุดเทียบปีก่อน"
    return None, None


def growth_capex(qs, ys, rev_g: float | None, cfg: dict) -> dict | None:
    """The 5 'growth capex 🏗' checks on the latest 4 quarters (fiscal year when quarters are incomplete)."""
    gc = cfg["quality_scores"]["growth_capex"]
    rev, _ = _pick(qs, ys, "rev")
    capex, basis = _pick(qs, ys, "capex")
    ni, _ = _pick(qs, ys, "ni")
    opinc, _ = _pick(qs, ys, "opinc")
    ocf, _ = _pick(qs, ys, "ocf")
    sbc, _ = _pick(qs, ys, "sbc")
    if not rev or rev <= 0 or capex is None or ocf is None:
        return None
    capex = abs(capex)
    prev = ttm(qs, "capex", 4)
    if prev is None:                      # latest quarter vs the same quarter a year ago, else fiscal years
        ya = year_ago(qs, 0) if qs else None
        cg = _growth(abs(qs[0]["capex"]), abs(ya["capex"])) if qs and ya and qs[0].get("capex") is not None \
            and ya.get("capex") is not None else None
        if cg is None and len(ys) >= 2 and ys[0].get("capex") is not None and ys[1].get("capex") is not None:
            cg = _growth(abs(ys[0]["capex"]), abs(ys[1]["capex"]))
    else:
        cg = _growth(capex, abs(prev))
    ocf_sbc = (ocf - (sbc or 0.0)) / rev * 100
    vals = {"capex_pct_rev": round(capex / rev * 100, 1),
            "capex_growth_pct": round(cg * 100, 1) if cg is not None else None,
            "rev_growth_pct": round(rev_g * 100, 1) if rev_g is not None else None,
            "ni_ttm": round(ni) if ni is not None else None,
            "opinc_ttm": round(opinc) if opinc is not None else None,
            "ocf_sbc_margin_pct": round(ocf_sbc, 1), "sbc_missing": sbc is None, "basis": basis}
    fail = []
    if vals["capex_pct_rev"] < gc["min_capex_pct_rev"]:
        fail.append(1)
    if vals["capex_growth_pct"] is None or vals["capex_growth_pct"] < gc["min_capex_growth_pct"]:
        fail.append(2)
    if vals["rev_growth_pct"] is None or vals["rev_growth_pct"] < gc["min_rev_growth_pct"]:
        fail.append(3)
    if ni is None or ni <= 0 or (opinc is not None and opinc <= 0):     # one-off gains don't count (NBIS)
        fail.append(4)
    if ocf_sbc < gc["min_ocf_sbc_margin_pct"]:
        fail.append(5)
    return {"on": not fail, **vals, "fail": fail}


def consistency(qs: list[dict], ys: list[dict], cfg: dict) -> tuple[float | None, dict, str | None]:
    """Score from 12 quarter-equivalents (quarters after the last fiscal year = 1, fiscal years = 4)."""
    cc = cfg["quality_scores"]["consistency"]
    target, need = cc.get("quarter_equivalents", 12), cc.get("min_units", 6)
    fy_end = _date(ys[0]["period"]) if ys else None

    def window(q_items, y_items):
        units, total = [], 0
        for v in q_items:
            if total >= target:
                break
            units.append((v, 1))
            total += 1
        for v in y_items:
            if total >= target:
                break
            units.append((v, 4))
            total += 4
        return units, total

    only_q = len([r for r in qs if r.get("ni") is not None]) >= target
    if only_q:
        q_ni = [r["ni"] > 0 for r in qs if r.get("ni") is not None]
        y_ni = []
    else:
        q_ni = [r["ni"] > 0 for r in qs if r.get("ni") is not None and (fy_end is None or _date(r["period"]) > fy_end)]
        y_ni = [r["ni"] > 0 for r in ys if r.get("ni") is not None]
    yo = quarter_yoy(qs, "rev", 16)
    if len(yo) >= target:
        q_rev, y_rev = [x["yoy_pct"] for x in yo], []
    else:
        q_rev = [x["yoy_pct"] for x in yo if fy_end is None or _date(x["period"]) > fy_end]
        y_rev = []
        for a, b in zip(ys, ys[1:]):
            g = _growth(a.get("rev"), b.get("rev"))
            if g is not None:
                y_rev.append(round(g * 100, 1))
    pu, pt = window(q_ni, y_ni)
    ru, rt = window(q_rev, y_rev)
    basis = "quarterly" if only_q and len(yo) >= target else "annual"
    info = {"profit_units": pt, "rev_units": rt, "basis": basis,
            "profit_share": round(sum(w for ok, w in pu if ok) / pt, 2) if pt else None,
            "rev_up_share": round(sum(w for g, w in ru if g > 0) / rt, 2) if rt else None,
            "cyclical_rev": any(g <= -cc.get("cyclical_drop_pct", 10.0) for g, _ in ru)}
    if pt < need or rt < need:
        return None, info, (f"needs {need} quarter-equivalents of net income and revenue YoY "
                            f"(has {pt} and {rt}; Yahoo: {len(qs)} quarters, {len(ys)} years)")
    score = half(2.5 * info["profit_share"] + 2.5 * info["rev_up_share"])
    return score, info, None


def balance_sheet(fu: dict | None, qs, ys, lender: bool, cfg: dict) -> tuple[float | None, str | None, str | None]:
    """→ (score, Thai note, reason if None)."""
    q = cfg["quality_scores"]
    fu = fu or {}
    last = qs[0] if qs else (ys[0] if ys else {})
    cash = fu.get("total_cash") if fu.get("total_cash") is not None else last.get("cash")
    debt = fu.get("total_debt") if fu.get("total_debt") is not None else last.get("debt")
    cr = fu.get("current_ratio")
    if cr is None and last.get("cur_assets") and last.get("cur_liab"):
        cr = last["cur_assets"] / last["cur_liab"]
    de = fu.get("debt_to_equity")
    if de is None and debt is not None and last.get("equity") and last["equity"] > 0:
        de = debt / last["equity"] * 100
    bs, note = None, None
    if cash is not None and debt is not None and cash >= debt:
        bs = 5.0 if debt == 0 or cash >= 2 * debt else 4.0
        note = "เงินสดมากกว่าหนี้"
    elif lender:
        if de is not None:
            bs, note = _ladder(de, q["debt_to_equity"], higher_is_better=False), f"ธุรกิจปล่อยกู้: D/E {de:.0f}%"
    elif cash is not None and debt is not None:
        ebitda, _ = _pick(qs, ys, "ebitda")
        if ebitda is None:
            if de is not None:
                bs, note = _ladder(de, q["debt_to_equity"], higher_is_better=False), f"ไม่มี EBITDA ใช้ D/E {de:.0f}%"
        elif ebitda <= 0:
            bs, note = 0.0, "EBITDA ติดลบ และเงินสดน้อยกว่าหนี้"
        else:
            nd = (debt - cash) / ebitda
            bs = _ladder(nd, q["net_debt_ebitda"], higher_is_better=False)
            note = f"หนี้สุทธิ/EBITDA {nd:.1f} เท่า"
    if bs is None:
        return None, None, "no cash/debt (or EBITDA / debt-to-equity) from Yahoo"
    if cr is not None and cr < 1:
        bs = max(0.0, bs - 0.5)
        note += f" · current ratio {cr:.2f} (−0.5)"
    return bs, note, None


def _nd(cash, debt, ebitda):
    """Net debt / EBITDA, or None (missing numbers or EBITDA ≤ 0). Net cash gives a negative number."""
    if cash is None or debt is None or ebitda is None or ebitda <= 0:
        return None
    return (debt - cash) / ebitda


def debt_check(fu: dict | None, qs, ys, lender: bool, cfg: dict) -> dict | None:
    """⚠️ หนี้สูง / ⚠️ หนี้เพิ่ม (master-rules INV-12 ⑤, 16 Dec 2026) — information only, never blocks adding or forces a sale.
    high:   net debt / EBITDA > debt.high_x, or EBITDA ≤ 0 while debt > cash
    rising: net debt / EBITDA now > 0 and up ≥ debt.rising_x within a year (a year ago counted as ≥ 0) — latest quarter vs the quarter a year before (TTM
            EBITDA, needs 8 quarters) else the latest fiscal year vs the one before
    nd_ebitda is on the same basis as the balance-sheet score (Yahoo cash/debt, TTM or fiscal-year EBITDA), so the core
    criterion ⑤ (≤ debt.core_max_x) reads the number shown in quality_notes. Lenders → None (they use D/E)."""
    if lender:
        return None
    dc = (cfg.get("quality_scores") or {}).get("debt") or {}
    high_x, rise_x = float(dc.get("high_x", 4)), float(dc.get("rising_x", 1.0))
    fu = fu or {}
    last = qs[0] if qs else (ys[0] if ys else {})
    cash = fu.get("total_cash") if fu.get("total_cash") is not None else last.get("cash")
    debt = fu.get("total_debt") if fu.get("total_debt") is not None else last.get("debt")
    ebitda, _ = _pick(qs, ys, "ebitda")
    if cash is None or debt is None or ebitda is None:
        return None
    nd = _nd(cash, debt, ebitda)
    neg = ebitda <= 0 and debt > cash
    now = prev = None
    basis = None
    ya = year_ago(qs, 0) if qs else None
    if ya is not None:
        i = qs.index(ya)
        now = _nd(qs[0].get("cash"), qs[0].get("debt"), ttm(qs, "ebitda", 0))
        prev = _nd(ya.get("cash"), ya.get("debt"), ttm(qs, "ebitda", i))
        basis = "quarterly" if now is not None and prev is not None else None
    if basis is None and len(ys) >= 2:
        now = _nd(ys[0].get("cash"), ys[0].get("debt"), ys[0].get("ebitda"))
        prev = _nd(ys[1].get("cash"), ys[1].get("debt"), ys[1].get("ebitda"))
        basis = "annual" if now is not None and prev is not None else None
    high = bool(neg or (nd is not None and nd > high_x))
    rising = bool(basis and now > 0 and now - max(prev, 0.0) >= rise_x)   # net cash shrinking alone is not debt
    parts = []
    if high:
        parts.append("⚠️ หนี้สูง: " + ("EBITDA ติดลบ แต่หนี้มากกว่าเงินสด" if neg else f"หนี้สุทธิ/EBITDA {nd:.1f} เท่า"))
    if rising:
        was = "จากเงินสดมากกว่าหนี้ → หนี้สุทธิ/EBITDA " if prev <= 0 else f"หนี้สุทธิ/EBITDA {prev:.1f} → "
        parts.append(f"⚠️ หนี้เพิ่ม: {was}{now:.1f} เท่า ใน 1 ปี"
                     + (" (งบรายปี)" if basis == "annual" else ""))
    return {"nd_ebitda": round(nd, 2) if nd is not None else None, "ebitda_negative": neg,
            "nd_ebitda_prev": round(prev, 2) if basis else None, "nd_ebitda_now": round(now, 2) if basis else None,
            "basis": basis, "high": high, "rising": rising, "text": " · ".join(parts) or None}


def fcf_per_share(qs, ys, fu: dict | None, cfg: dict) -> dict | None:
    """Owner FCF (FCF − SBC) per share, latest 4 quarters vs the 4 before (fiscal years when quarters run short)."""
    fu = fu or {}

    def owner(fcf, sbc):
        return None if fcf is None else fcf - (sbc or 0.0)
    now = prev = None
    if ttm(qs, "fcf", 4) is not None and qs[0].get("shares") and len(qs) > 4 and qs[4].get("shares"):
        now = owner(ttm(qs, "fcf"), ttm(qs, "sbc")) / qs[0]["shares"]
        prev = owner(ttm(qs, "fcf", 4), ttm(qs, "sbc", 4)) / qs[4]["shares"]
        sh_new, sh_old, basis, sbc_missing = qs[0]["shares"], qs[4]["shares"], "ttm", ttm(qs, "sbc") is None
    elif len(ys) >= 2 and all(y.get("fcf") is not None and y.get("shares") for y in ys[:2]):
        now = owner(ys[0]["fcf"], ys[0].get("sbc")) / ys[0]["shares"]
        prev = owner(ys[1]["fcf"], ys[1].get("sbc")) / ys[1]["shares"]
        sh_new, sh_old, basis, sbc_missing = ys[0]["shares"], ys[1]["shares"], "fy", ys[0].get("sbc") is None
    else:
        return None
    sh_chg = fu.get("shares_chg") if fu.get("shares_chg") is not None else sh_new / sh_old - 1
    chg = (now / prev - 1) * 100 if prev and prev > 0 else None
    return {"per_share": round(now, 2), "prev": round(prev, 2), "chg_pct": round(chg, 1) if chg is not None else None,
            "shares_chg_pct": round(sh_chg * 100, 1), "basis": basis, "sbc_missing": sbc_missing,
            "dilution": sh_chg * 100 >= cfg["quality_scores"].get("dilution_pct", 3.0)}


def growth_trend(qs, cfg) -> dict:
    """YoY revenue growth of the 5 latest quarters + accelerating / decelerating / steady."""
    pts = cfg["quality_scores"].get("trend_pts", 5.0)
    yo = quarter_yoy(qs, "rev", 5)
    out = {"yoy": yo, "label": None}
    if len(yo) < 5:
        out["note"] = f"ต้องมีอัตราโตเทียบปีก่อน 5 ไตรมาส (มี {len(yo)}) — ระบบเก็บงบรายไตรมาสสะสมทุกรอบ"
        return out
    recent = (yo[0]["yoy_pct"] + yo[1]["yoy_pct"]) / 2
    before = sum(x["yoy_pct"] for x in yo[2:5]) / 3
    out["label"] = "accelerating" if recent >= before + pts else "decelerating" if recent <= before - pts else "steady"
    return out


def v2(fu: dict | None, fin: dict | None, profile: dict | None, cfg: dict,
       history: dict | None = None) -> tuple[dict, dict, dict]:
    """→ (quality {5 fields}, why {field: reason}, extra fields for the row)."""
    q = cfg["quality_scores"]
    out = {k: None for k in FIELDS}
    why: dict[str, str] = {}
    notes: dict[str, str] = {}
    qs = merge_history(history, fin)
    ys = periods((fin or {}).get("annual"))
    cyc = cyclical_check(merge_history(history, fin, keep=24), ys, profile, cfg)   # longer window, own copy
    lender = is_lender(profile, ys, qs, cfg)

    g, gbasis = rev_growth(fu, qs, ys)
    if g is not None:
        out["growth"] = _ladder(g * 100, q["growth_pct"])
        notes["growth"] = f"รายได้โต {g * 100:.1f}% ({gbasis})"
    else:
        why["growth"] = "no revenue growth from Yahoo or the statements"

    gc = None if lender else growth_capex(qs, ys, g, cfg)
    rev, rbasis = _pick(qs, ys, "rev")
    if rev is None and (fu or {}).get("rev_ttm"):
        rev, rbasis = float(fu["rev_ttm"]), "ttm"
    ni, _ = _pick(qs, ys, "ni")
    if ni is None and (fu or {}).get("ni") is not None:
        ni = float(fu["ni"])
    cash_margin, sbc_missing = None, False
    if rev and rev > 0 and ni is not None:
        a = _ladder(ni / rev * 100, q["net_margin_pct"])
        b = None
        if not lender:
            sbc, _ = _pick(qs, ys, "sbc")
            sbc_missing = sbc is None
            if gc and gc["on"]:
                base, _ = _pick(qs, ys, "ocf")
                label = "OCF−SBC" if not sbc_missing else "OCF"
            else:
                base, _ = _pick(qs, ys, "fcf")
                if base is None:
                    o, c = _pick(qs, ys, "ocf")[0], _pick(qs, ys, "capex")[0]
                    base = o + c if o is not None and c is not None else None
                label = "FCF−SBC" if not sbc_missing else "FCF"
            if base is not None:
                cash_margin = (base - (sbc or 0.0)) / rev * 100
                b = _ladder(cash_margin, q["net_margin_pct"])
        if b is None:
            out["profitability"] = a
            notes["profitability"] = (f"margin สุทธิ {ni / rev * 100:.0f}%"
                                      + (" (ธุรกิจปล่อยกู้ ใช้กำไรสุทธิอย่างเดียว)" if lender else " (ไม่มีงบกระแสเงินสด)"))
        else:
            out["profitability"] = half((a + b) / 2)
            notes["profitability"] = (f"เฉลี่ย margin สุทธิ {ni / rev * 100:.0f}% กับ {label} {cash_margin:.0f}%"
                                      + (" (🏗 ลงทุนขยาย)" if gc and gc["on"] else "")
                                      + (" · ไม่มีบรรทัด SBC" if sbc_missing else ""))
    else:
        why["profitability"] = "needs 4 quarters (or a fiscal year) of revenue and net income"

    c, cinfo, cwhy = consistency(qs, ys, cfg)
    if c is not None:
        out["consistency"] = c
        notes["consistency"] = (f"กำไรบวก {cinfo['profit_share'] * 100:.0f}% · รายได้โต {cinfo['rev_up_share'] * 100:.0f}% "
                                f"ของช่วง {cinfo['profit_units']} ไตรมาส"
                                + (" (ใช้งบรายปีช่วย)" if cinfo["basis"] == "annual" else "")
                                + (f" · ⚠️ วัฏจักร ({cyc['why'][0]})" if cyc["on"] else ""))
    else:
        why["consistency"] = cwhy

    bs, bnote, bwhy = balance_sheet(fu, qs, ys, lender, cfg)
    if bs is not None:
        out["balance_sheet"], notes["balance_sheet"] = bs, bnote
    else:
        why["balance_sheet"] = bwhy

    if fu:
        out["valuation"], vwhy = _valuation(fu, q)
        if vwhy:
            why["valuation"] = vwhy
    else:
        why["valuation"] = "no fundamentals"

    extra = {"growth_capex": gc, "lender": lender, "cyclical_rev": cyc["on"], "cyclical_why": cyc["why"],
             "consistency_basis": cinfo.get("basis") if c is not None else None,
             "growth_trend": growth_trend(qs, cfg),
             "fcf_per_share": None if lender else fcf_per_share(qs, ys, fu, cfg),
             "debt": debt_check(fu, qs, ys, lender, cfg),
             "quality_notes": notes, "sbc_missing": sbc_missing,
             "_cash_margin_pct": round(cash_margin, 1) if cash_margin is not None else None,
             "_rev_growth": g, "_latest_quarter": qs[0]["period"] if qs else None, "_quarters": qs}
    return out, why, extra


def cyclical_check(qs_long: list[dict], ys: list[dict], profile: dict | None, cfg: dict) -> dict:
    """Cyclical revenue (user chose rule ③ + industry, 18 Dec 2026) — feeds tier_suggested only (A needs not cyclical):
      quarterly: revenue down ≥ drop_pct YoY for ≥ consec_quarters quarters in a row, or down ≥ deep_drop_pct once,
                 over up to window_quarters quarters of YoY (Yahoo + Webull history)
      annual:    only when fewer than min_quarters YoY quarters exist — a fiscal year down ≥ drop_pct
      industry:  Yahoo industry in `industries` (equipment, heavy machinery, storage, power producers, autos, commodities)
    Leaves on its own once the drop rolls out of the window (industry never leaves)."""
    cc = cfg["quality_scores"].get("cyclical") or {}
    drop, deep = float(cc.get("drop_pct", 10)), float(cc.get("deep_drop_pct", 30))
    consec, win = int(cc.get("consec_quarters", 3)), int(cc.get("window_quarters", 20))
    yo = [x for x in quarter_yoy(qs_long, "rev", win) if x.get("yoy_pct") is not None]
    why, run, best, worst = [], 0, 0, None
    for x in yo:
        run = run + 1 if x["yoy_pct"] <= -drop else 0
        best = max(best, run)
        if worst is None or x["yoy_pct"] < worst["yoy_pct"]:
            worst = x
    if best >= consec:
        why.append(f"รายได้หด ≥{drop:g}% ติดกัน {best} ไตรมาส")
    if worst is not None and worst["yoy_pct"] <= -deep:
        why.append(f"รายได้หด {worst['yoy_pct']:.0f}% ({worst['period'][:7]})")
    if len(yo) < int(cc.get("min_quarters", 12)):
        for a, b in zip(ys[:6], ys[1:6]):
            g = _growth(a.get("rev"), b.get("rev"))
            if g is not None and g * 100 <= -drop:
                why.append(f"รายได้ปีงบ {str(a['period'])[:4]} หด {g * 100:.0f}%")
                break
    ind = (profile or {}).get("industry")
    if ind and ind in set(cc.get("industries") or []):
        why.append(f"อุตสาหกรรม {ind}")
    return {"on": bool(why), "why": why, "quarters": len(yo)}


def suggest_tier(pct: float | None, cash_margin_pct: float | None, rev_g: float | None, cyclical: bool | None,
                 lender: bool, cfg: dict, cyclical_why: list | None = None) -> tuple[str | None, str | None]:
    """A / B / C from the data (information only) + a short Thai reason."""
    ts = cfg["quality_scores"]["tier_suggest"]
    if pct is None:
        return None, None
    cm = "" if cash_margin_pct is None else f" · เงินสดหลังหัก SBC {cash_margin_pct:.0f}%"
    if pct >= ts["a_min_pct"] and not cyclical and (lender or (cash_margin_pct or -1e9) >= ts["a_min_cash_margin_pct"]):
        return "A", f"คุณภาพ {pct:g}%{cm}"
    if pct >= ts["b_min_pct"] and (lender or (cash_margin_pct or -1e9) > 0
                                   or (rev_g is not None and rev_g * 100 >= ts["b_min_rev_growth_pct"])):
        why = []
        if pct >= ts["a_min_pct"] and cyclical:
            why.append("วัฏจักร" + (f": {cyclical_why[0]}" if cyclical_why else ""))
        elif pct >= ts["a_min_pct"]:
            why.append(f"เงินสดหลังหัก SBC ไม่ถึง {ts['a_min_cash_margin_pct']:g}%")
        return "B", f"คุณภาพ {pct:g}%{cm}" + (f" · {why[0]}" if why else "")
    return "C", f"คุณภาพ {pct:g}%{cm}"


# ---------------------------------------------------------------------------------------------------------- state
def update_state(state: dict, ticker: str, extra: dict, suggested: str | None, user_tier: str | None,
                 cfg: dict) -> dict:
    """Store quarters, 🏗 streak and suggested tier per earnings quarter. Returns fields to add to the row."""
    qs = extra.get("_quarters") or []
    state.setdefault("quarters", {})[ticker] = {r["period"]: {k: v for k, v in r.items() if k != "period"}
                                               for r in qs[:16]}
    latest = extra.get("_latest_quarter")
    out = {}
    gc = extra.get("growth_capex")
    gst = state.setdefault("growth_capex", {})
    if gc and gc["on"] and latest:
        s = gst.get(ticker) or {"since": latest, "quarters": [], "start_growth_pct": gc.get("rev_growth_pct")}
        if latest not in s["quarters"]:
            s["quarters"].append(latest)
        gst[ticker] = s
        gc["since"], gc["quarters_on"] = s["since"], len(s["quarters"])
        yo = quarter_yoy(qs, "rev", 1)
        now = yo[0]["yoy_pct"] if yo else gc.get("rev_growth_pct")
        need = cfg["quality_scores"]["growth_capex"].get("review_after_quarters", 8)
        gc["review"] = bool(len(s["quarters"]) >= need and now is not None and s.get("start_growth_pct") is not None
                            and now <= s["start_growth_pct"])
    elif gc is not None:
        gst.pop(ticker, None)
        gc.update(since=None, quarters_on=0, review=False)
    tst = state.setdefault("tier", {}).setdefault(ticker, {})
    if latest and suggested:
        tst[latest] = suggested
        for p in sorted(tst)[:-4]:
            del tst[p]
    last2 = [tst[p] for p in sorted(tst)[-2:]]
    out["tier_mismatch"] = bool(user_tier in ("A", "B", "C") and len(last2) == 2
                                and all(s != user_tier for s in last2))
    return out
