"""
Reverse DCF — "what growth is the current price already paying for?"

Instead of guessing a fair value, fix the price and solve for the growth rate that makes a plain DCF equal to it:
  base B   = owner free cash flow, trailing 12 months = Free Cash Flow − Stock Based Compensation (Yahoo cash-flow
             statement, last 4 quarters; latest fiscal year if the quarters are incomplete). Real reported numbers only.
             If B ≤ 0 (loss-making / SBC-heavy), fall back to revenue TTM × fallback_fcf_margin_pct and solve for
             *revenue* growth instead — clearly labelled as an assumption.
  target   = enterprise value = market cap + debt − cash (latest quarterly balance sheet); market cap (not price ×
             statement shares) so ADRs (TSM: 1 ADR = 5 shares) come out right. Foreign filers (TSM TWD, ASML EUR,
             SKHY KRW) report in their own currency: the market cap is converted at today's FX rate first.
  model    = B grows at g for `years` years, then at `terminal_growth_pct` forever; discounted at the tier's rate
  implied  = the g where model value = target (bisection), plus the range at rate ± 1 point
  compare  = revenue growth actually achieved (annual CAGR over up to 3 years, else latest-quarter YoY)
             implied ≤ achieved − gap → "ตลาดคาดต่ำกว่าที่ทำได้" · within ±gap → "ใกล้เคียงที่ทำได้" · above → "ตลาดคาดสูงกว่า"
  cyclical = annual FCF that turned negative, or fell to under half of an earlier year → a warning: one year's cash
             flow is not a base. Steady growers (FCF rising every year) are not flagged.
All settings in config.yaml → rdcf. ETFs are skipped.
"""
from __future__ import annotations


def _sum4(vals):
    v = [x for x in (vals or [])[:4] if x is not None]
    return sum(v) if len(v) == 4 else None


def _first(vals):
    return next((x for x in (vals or []) if x is not None), None)


def model_value(base: float, g: float, r: float, tg: float, years: int) -> float:
    """PV of base growing at g for `years`, then at tg forever, discounted at r."""
    pv, cf = 0.0, base
    for t in range(1, years + 1):
        cf *= 1 + g
        pv += cf / (1 + r) ** t
    tv = cf * (1 + tg) / (r - tg)
    return pv + tv / (1 + r) ** years


def implied_growth(base: float, target: float, r: float, tg: float, years: int,
                   lo: float = -0.5, hi: float = 1.5) -> tuple[float | None, str | None]:
    """g that makes model_value == target. Returns (g, None) or (None, 'below'/'above') when out of range."""
    if base <= 0 or target <= 0 or r <= tg:
        return None, "bad"
    if model_value(base, lo, r, tg, years) > target:
        return None, "below"
    if model_value(base, hi, r, tg, years) < target:
        return None, "above"
    for _ in range(80):
        mid = (lo + hi) / 2
        if model_value(base, mid, r, tg, years) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2, None


def _cagr(newest_first: list, n: int = 3) -> tuple[float | None, int]:
    v = [x for x in (newest_first or []) if x is not None]
    k = min(n, len(v) - 1)
    if k < 1 or v[k] <= 0 or v[0] <= 0:
        return None, 0
    return (v[0] / v[k]) ** (1 / k) - 1, k


def _cyclical(annual_fcf: list) -> bool:
    v = [x for x in (annual_fcf or [])[:4] if x is not None][::-1]          # oldest → newest
    if len(v) < 3:
        return False
    if min(v) <= 0 < max(v):
        return True
    return any(v[j] < 0.5 * max(v[:j]) for j in range(1, len(v)))          # a year fell to < half an earlier one


def fx_rate(frm: str, to: str) -> float | None:
    """Units of `to` per 1 `frm` from Yahoo (e.g. USD→TWD ≈ 32). None on failure."""
    if not frm or not to or frm == to:
        return 1.0
    try:
        import yfinance as yf
        px = yf.Ticker(f"{frm}{to}=X").fast_info["last_price"]
        return float(px) if px and px > 0 else None
    except Exception:
        return None


def reverse_dcf(fin: dict | None, price: float | None, mcap: float | None, tier: str | None,
                cfg: dict, rev_q_yoy: float | None = None, fx: float = 1.0,
                fin_ccy: str | None = None) -> tuple[dict | None, str | None]:
    """Returns (result, reason_if_none). rev_q_yoy is a fraction (0.19 = +19%), as Yahoo gives it."""
    rc = cfg.get("rdcf") or {}
    if not rc.get("enabled", True):
        return None, "disabled in config"
    if not fin or not price:
        return None, "no financial statements"
    rates = rc.get("discount_rate_pct") or {}
    rate = float(rates.get(tier or "", rc.get("default_rate_pct", 10.0)))
    tg = float(rc.get("terminal_growth_pct", 3.0)) / 100
    years = int(rc.get("years", 10))
    q, a = fin.get("quarterly") or {}, fin.get("annual") or {}
    qcf, acf = q.get("cashflow") or {}, a.get("cashflow") or {}
    qb, qi, ai = q.get("balance") or {}, q.get("income") or {}, a.get("income") or {}

    # FCF and SBC from the same periods: last 4 quarters, else the latest fiscal year (both lines present)
    fcf, sbc, basis = _sum4(qcf.get("fcf")), _sum4(qcf.get("sbc")), "TTM 4 ไตรมาส"
    if fcf is None or sbc is None:
        af, asb = (acf.get("fcf") or [None])[0], (acf.get("sbc") or [None])[0]
        if af is not None and (asb is not None or fcf is None):
            fcf, sbc, basis = af, asb, "งบปีล่าสุด"
    if fcf is None:
        return None, "no free-cash-flow line in the cash-flow statement"
    if sbc is None:
        if rc.get("require_sbc", True):
            return None, "Yahoo has no stock-based-compensation (SBC) line for this company"
        sbc = 0.0
    if not fx:
        return None, f"statements in {fin_ccy}: FX rate unavailable"
    cap = mcap if mcap else None
    if cap is None:
        shares = _first(qb.get("shares"))
        if not shares or fx != 1.0:
            return None, "no market cap"
        cap = price * shares
    cash, debt = _first(qb.get("cash")) or 0.0, _first(qb.get("total_debt")) or 0.0
    ev = cap * fx + debt - cash
    if ev <= 0:          # net cash bigger than the whole market cap: almost always statements in another currency
        return None, (f"EV ≤ 0 — statements look like a different currency than the price ({fin_ccy or '?'})")
    owner = fcf - sbc
    rev_ttm = _sum4(qi.get("revenue")) or _first(ai.get("revenue"))

    kind, base = "fcf", owner
    if owner <= 0:
        m = float(rc.get("fallback_fcf_margin_pct", 15.0))
        if not rev_ttm or rev_ttm <= 0:
            return None, "owner FCF ≤ 0 and no revenue for the fallback"
        kind, base = "revenue", rev_ttm * m / 100

    g, why = implied_growth(base, ev, rate / 100, tg, years)
    g_lo, _ = implied_growth(base, ev, (rate - 1) / 100, tg, years)     # lower rate → less growth needed
    g_hi, _ = implied_growth(base, ev, (rate + 1) / 100, tg, years)

    hist, k = _cagr(ai.get("revenue"), 3)
    hist_basis = f"รายได้ย้อนหลัง {k} ปี" if hist is not None else None
    if hist is None and rev_q_yoy is not None:
        hist, hist_basis = float(rev_q_yoy), "รายได้ไตรมาสล่าสุดเทียบปีก่อน"     # Yahoo gives a fraction

    gap = float(rc.get("verdict_gap_pts", 5.0)) / 100
    verdict = None
    if g is not None and hist is not None:
        verdict = ("cheap" if g <= hist - gap else "rich" if g >= hist + gap else "fair")
    elif why == "below" and hist is not None:
        verdict = "cheap"
    elif why == "above":
        verdict = "rich"

    pct = lambda x: round(x * 100, 1) if x is not None else None
    out = {"kind": kind, "basis": basis, "fcf_ttm": round(fcf), "sbc_ttm": round(sbc), "owner_fcf": round(owner),
           "sbc_pct_of_fcf": round(sbc / fcf * 100, 1) if fcf > 0 else None,
           "base": round(base), "ev": round(ev), "net_cash": round(cash - debt),
           "rate_pct": rate, "terminal_pct": tg * 100, "years": years,
           "fallback_margin_pct": float(rc.get("fallback_fcf_margin_pct", 15.0)) if kind == "revenue" else None,
           "implied_growth_pct": pct(g), "implied_range_pct": [pct(g_lo), pct(g_hi)], "out_of_range": why,
           "hist_growth_pct": pct(hist), "hist_basis": hist_basis, "verdict": verdict,
           "cyclical": _cyclical(acf.get("fcf")), "currency": fin_ccy if fx != 1.0 else None}
    out["text"] = rdcf_text(out)
    return out, None


_VERDICT = {"cheap": "🟢 ตลาดคาดต่ำกว่าที่ทำได้", "fair": "⚪ ใกล้เคียงที่ทำได้", "rich": "🟠 ตลาดคาดสูงกว่าที่ทำได้"}


def rdcf_text(d: dict) -> str:
    """One Thai line for the card / Saturday message."""
    what = "กระแสเงินสด (หัก SBC)" if d["kind"] == "fcf" else f"รายได้ (สมมติ margin {d['fallback_margin_pct']:g}%)"
    if d["implied_growth_pct"] is not None:
        lo, hi = d["implied_range_pct"]
        rng = f" (ช่วง {lo:g}–{hi:g}%)" if lo is not None and hi is not None else ""
        core = f"ราคานี้ = ตลาดคาด{what} โต ~{d['implied_growth_pct']:g}%/ปี {d['years']} ปี{rng}"
    elif d["out_of_range"] == "below":
        core = f"ราคานี้ = ตลาดคาด{what} หดตัวเกิน 50%/ปี"
    else:
        core = f"ราคานี้ = ตลาดคาด{what} โตเกิน 150%/ปี"
    hist = (f" · {d['hist_basis']} โต {d['hist_growth_pct']:g}%/ปี" if d.get("hist_growth_pct") is not None else "")
    v = f" → {_VERDICT[d['verdict']]}" if d.get("verdict") else ""
    notes = []
    if d["kind"] == "revenue":
        notes.append("ยังไม่มีกระแสเงินสดหลังหัก SBC — ใช้รายได้แทน")
    if d.get("cyclical"):
        notes.append("กระแสเงินสดแกว่งตามวัฏจักร — ตีความระวัง")
    if d.get("sbc_pct_of_fcf") is not None and d["sbc_pct_of_fcf"] >= 30:
        notes.append(f"SBC = {d['sbc_pct_of_fcf']:g}% ของ FCF")
    tail = f" ⚠️ {' · '.join(notes)}" if notes else ""
    return f"{core}{hist}{v} · คิดลด {d['rate_pct']:g}%{tail}"
