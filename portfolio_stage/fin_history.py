"""Older quarters from Webull (cache/fin_history/<T>.json, written by tools/webull_fin_fetch.py).

Yahoo stays the main source: Webull only fills quarters Yahoo doesn't have, and a line is used only when both
sources agree on the quarters they share (median difference ≤ `max_diff_pct`). That keeps one definition per line
inside each calculation — e.g. SoFi's revenue is defined ~11% differently at Webull, so it is not used for SoFi.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import os
import statistics
from collections import Counter

from .config import ROOT

DIR = os.path.join(ROOT, "cache", "fin_history")
LINES = ("rev", "ni", "opinc", "ebitda", "ocf", "capex", "fcf", "shares", "cash", "debt", "equity",
         "cur_assets", "cur_liab")


def month_end(s: str) -> str:
    """Nearest month end — Yahoo's period labels (MU's 2026-09-03 quarter is Yahoo's 2026-08-31)."""
    d = dt.date.fromisoformat(str(s)[:10])
    this = d.replace(day=calendar.monthrange(d.year, d.month)[1])
    prev = d.replace(day=1) - dt.timedelta(days=1)
    return (this if (this - d).days <= (d - prev).days else prev).isoformat()


def _num(r: dict, *keys):
    for k in keys:
        v = r.get(k)
        if v not in (None, ""):
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    return None


def convert(raw: dict | None) -> tuple[str | None, dict[str, dict]]:
    """Raw Webull statements → (currency, {period: {rev, ni, …}}). Rows in a second currency (ASML lists some
    quarters in both EUR and USD) are dropped: the currency most rows use wins."""
    raw = raw or {}
    inc, cf, bs = raw.get("income") or [], raw.get("cashflow") or [], raw.get("balance_sheet") or []
    if not inc:
        return None, {}
    cur = Counter(r.get("currency") for r in inc).most_common(1)[0][0]
    rows: dict[str, dict] = {}

    def put(body, fn):
        for r in body:
            if r.get("currency") != cur or not r.get("end_date"):
                continue
            fn(rows.setdefault(month_end(r["end_date"]), {}), r)

    put(inc, lambda o, r: o.update(rev=_num(r, "total_revenue", "revenue"), ni=_num(r, "net_income"),
                                   opinc=_num(r, "op_income"), _dna_i=_num(r, "dna")))
    put(cf, lambda o, r: o.update(ocf=_num(r, "cfo"), capex=_num(r, "capex"), _dna=_num(r, "dna")))
    put(bs, lambda o, r: o.update(shares=_num(r, "common_shares_out"),
                                  cash=_num(r, "cash_st_invest", "cash_equiv", "cash"),
                                  debt=_num(r, "total_debt"), equity=_num(r, "total_sh_equity", "total_equity"),
                                  cur_assets=_num(r, "total_cur_assets"), cur_liab=_num(r, "total_cur_liab")))
    for o in rows.values():
        dna = o.pop("_dna", None)
        dna_i = o.pop("_dna_i", None)
        dna = dna if dna is not None else dna_i
        if o.get("opinc") is not None and dna is not None:
            o["ebitda"] = o["opinc"] + dna
        if o.get("ocf") is not None and o.get("capex") is not None:
            o["fcf"] = o["ocf"] + o["capex"]          # Webull capex is negative, like Yahoo's
        for k in [k for k, v in o.items() if v is None]:
            del o[k]
    return cur, rows


def agreement(wb: dict[str, dict], yahoo_rows: list[dict]) -> dict[str, float]:
    """Median |Webull − Yahoo| / |Yahoo| in % per line, over the quarters both have."""
    y = {r["period"]: r for r in yahoo_rows}
    out = {}
    for k in LINES:
        ds = [abs(wb[p][k] - y[p][k]) / abs(y[p][k]) * 100 for p in wb if p in y
              and wb[p].get(k) is not None and y[p].get(k) not in (None, 0)]
        if ds:
            out[k] = round(statistics.median(ds), 1)
    return out


def restated_before(wb: dict[str, dict], yahoo_years: list[dict], limit: float) -> tuple[str | None, list]:
    """Spin-offs and sales restate history (WDC/SanDisk, AppLovin's apps): Webull's older quarters can then be a
    different company from Yahoo's fiscal years. Check each fiscal year (newest first): the 4 Webull quarters ending
    there must add up to Yahoo's annual revenue within `limit` %. → (cut date: drop Webull quarters on or before it,
    [(fiscal year, diff %)])."""
    ps = sorted(wb, reverse=True)
    checked = []
    for y in yahoo_years:
        if y.get("rev") in (None, 0):
            continue
        fy = dt.date.fromisoformat(y["period"][:10])
        start = next((i for i, p in enumerate(ps) if abs((dt.date.fromisoformat(p) - fy).days) <= 20), None)
        if start is None:
            continue
        w4 = ps[start:start + 4]
        gaps = [(dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days for a, b in zip(w4, w4[1:])]
        if len(w4) < 4 or any(wb[p].get("rev") is None for p in w4) or not all(60 <= g <= 120 for g in gaps):
            continue
        diff = round((sum(wb[p]["rev"] for p in w4) / y["rev"] - 1) * 100, 1)
        checked.append((y["period"][:10], diff))
        if abs(diff) > limit:
            return w4[0], checked
    return None, checked


def load(ticker: str, folder: str = DIR) -> dict | None:
    try:
        with open(os.path.join(folder, f"{ticker}.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def history(ticker: str, yahoo_rows: list[dict], cfg: dict, folder: str = DIR,
            yahoo_years: list[dict] | None = None) -> tuple[dict, dict | None]:
    """→ ({period: row} usable as stored history, info for the output row or None when there is no Webull file).
    Webull only fills quarters up to Yahoo's newest one (a quarter Webull has first waits for Yahoo).
    Lines that disagree with Yahoo by more than max_diff_pct are left out; so is a line with no overlap to check
    when Yahoo has that line (can't confirm it means the same thing)."""
    fc = (cfg.get("quality_scores") or {}).get("fin_history") or {}
    if fc.get("enabled", True) is False:
        return {}, None
    raw = load(ticker, folder)
    if not raw:
        return {}, None
    cur, wb = convert(raw)
    if not wb:
        return {}, {"source": "webull", "quarters": 0, "note": "Webull ไม่มีงบของตัวนี้"}
    limit = float(fc.get("max_diff_pct", 3.0))
    newest = max((r["period"] for r in yahoo_rows), default=None)
    if newest is None:                       # nothing from Yahoo to anchor the latest quarter on
        return {}, {"source": "webull", "quarters": 0, "note": "Yahoo ไม่มีงบรายไตรมาส จึงไม่ใช้ Webull เติม"}
    wb = {p: r for p, r in wb.items() if p <= newest}   # the latest quarter always comes from Yahoo
    cut, years = restated_before(wb, yahoo_years or [], limit)
    if cut:
        wb = {p: r for p, r in wb.items() if p > cut}
    ag = agreement(wb, yahoo_rows)
    y_has = {k for r in yahoo_rows for k, v in r.items() if v is not None and k in LINES}
    dropped = sorted({k for k, v in ag.items() if v > limit} | {k for k in y_has - set(ag)})
    keep = [k for k in LINES if k not in dropped]
    rows = {}
    for p, r in wb.items():
        row = {k: r[k] for k in keep if r.get(k) is not None}
        if row:
            rows[p] = row
    info = {"source": "webull", "currency": cur, "quarters": len(rows),
            "oldest": min(rows) if rows else None, "fetched_at": raw.get("fetched_at"),
            "dropped": dropped, "diff_pct": {k: ag[k] for k in dropped if k in ag},
            "restated_cut": cut, "fy_check": years}
    return rows, info


def combine(stored: dict | None, webull: dict | None) -> dict:
    """Stored quarters (from earlier Yahoo runs) win over Webull, line by line."""
    out = {p: dict(r) for p, r in (webull or {}).items()}
    for p, r in (stored or {}).items():
        out.setdefault(p, {}).update({k: v for k, v in r.items() if v is not None and k != "period"})
    return out


def status(folder: str = DIR) -> dict | None:
    try:
        with open(os.path.join(folder, "_status.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def status_alert(st: dict | None, cfg: dict, now: dt.datetime | None = None) -> str | None:
    """Morning ❓ line when Webull hasn't been fetched successfully for `stale_days` (None if never set up)."""
    fc = (cfg.get("quality_scores") or {}).get("fin_history") or {}
    if not st or fc.get("enabled", True) is False:
        return None
    now = now or dt.datetime.now(dt.timezone.utc)

    def age(key):
        try:
            return (now - dt.datetime.fromisoformat(st[key])).days if st.get(key) else None
        except ValueError:
            return None

    ok_age, limit = age("last_ok"), int(fc.get("stale_days", 14))
    if ok_age is not None and ok_age < limit:
        return None
    if ok_age is None and not st.get("last_error"):
        return None
    err = str(st.get("last_error") or "")
    why = ("IP บ้านเปลี่ยน — แก้ IP ที่อนุญาตในหน้าจัดการ API ของ Webull" if "IP_NOT_ALLOWED" in err
           else (err[:120] or "ไม่ทราบสาเหตุ — ดู cache/fin_history/_status.json"))
    since = f"ไม่สำเร็จมา {ok_age} วัน" if ok_age is not None else "ยังไม่เคยสำเร็จ"
    return f"Webull ดึงงบย้อนหลังไม่ได้ ({since}): {why} · คะแนนคุณภาพยังใช้ข้อมูลเดิม + Yahoo"
