"""
📈 Earnings vs estimates + analyst EPS revisions (Yahoo) — information only (master-rules INV-20).

Nothing here changes the add gate, the entry, the size or a sell rule. Two parts:
  * beat record  — the last `beat_quarters` reported quarters: reported EPS vs the estimate (Yahoo earnings dates,
                   the same cached rows the "this week's earnings" section reads)
  * revisions    — how the consensus EPS for the current and next fiscal year moved over 30 / 90 days
                   (Yahoo epsTrend) and how many analysts raised / cut it over 30 days (Yahoo epsRevisions)
direction: "up" when next-year EPS (current year if no next) rose >= up_pct in 30 days and raises >= cuts,
           "down" when it fell >= down_pct or cuts > raises with a falling estimate, else "flat".
           Changes use |old| as the base, so a loss that narrows counts as a raise.
Revenue surprise is not offered by Yahoo for past quarters, so only the EPS surprise is shown.
"""
from __future__ import annotations

import datetime as dt
import os

from . import data as D

DEFAULTS = {"enabled": True, "beat_quarters": 4, "up_pct": 2.0, "down_pct": 2.0, "sharp_cut_pct": 5.0}
PERIOD_NEXT, PERIOD_CUR = "+1y", "0y"


def _num(x):
    try:
        x = float(x)
        return None if x != x else x
    except (TypeError, ValueError):
        return None


def _col(row: dict, *names):
    """case-insensitive column lookup (Yahoo spells downLast7Days / downLast30days inconsistently)"""
    low = {str(k).lower(): v for k, v in row.items()}
    for n in names:
        if n.lower() in low:
            return _num(low[n.lower()])
    return None


def _frame(df) -> dict:
    """DataFrame indexed by period ('0q', '+1q', '0y', '+1y') -> {period: {col: value}}"""
    out = {}
    try:
        if df is None or not len(df):
            return out
        for idx, r in df.iterrows():
            out[str(idx)] = {str(k): (v if isinstance(v, str) else _num(v)) for k, v in r.items()}
    except Exception:  # noqa: BLE001
        return {}
    return out


def fetch(ticker: str, cfg: dict, as_of: dt.date, ticker_obj=None) -> dict:
    """{trend: {period: {...}}, revisions: {period: {...}}, error} — cached per run day."""
    path = os.path.join(cfg["paths"]["cache"], "estimates", as_of.isoformat(), f"{ticker}.json")
    hit = D.cache_json(path)
    if hit is not None:
        return hit
    hit = {"fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(), "trend": {}, "revisions": {}, "error": None}
    try:
        import yfinance as yf
        t = ticker_obj or yf.Ticker(ticker)
        hit["trend"] = _frame(t.eps_trend)
        hit["revisions"] = _frame(t.eps_revisions)
    except Exception as e:  # noqa: BLE001
        hit["error"] = f"{type(e).__name__}: {e}"[:200]
    D.save_json(path, hit)
    return hit


def _chg(now, old):
    if now is None or old is None or old == 0:
        return None
    return round((now - old) / abs(old) * 100, 1)


def beat_record(earn_rows: list[dict], as_of: dt.date, n: int) -> dict | None:
    done = []
    for r in earn_rows or []:
        try:
            d = dt.date.fromisoformat(r["date"])
        except (KeyError, TypeError, ValueError):
            continue
        if d <= as_of and r.get("eps_actual") is not None and r.get("eps_est") is not None:
            s = r.get("surprise_pct")
            if s is None and r["eps_est"]:
                s = (r["eps_actual"] - r["eps_est"]) / abs(r["eps_est"]) * 100
            done.append({"date": r["date"], "eps_est": r["eps_est"], "eps_actual": r["eps_actual"],
                         "surprise_pct": None if s is None else round(float(s), 1)})
    done = sorted(done, key=lambda x: x["date"], reverse=True)[:n]
    if not done:
        return None
    sp = [x["surprise_pct"] for x in done if x["surprise_pct"] is not None]
    return {"quarters": len(done), "beats": sum(1 for x in done if x["eps_actual"] > x["eps_est"]),
            "avg_surprise_pct": round(sum(sp) / len(sp), 1) if sp else None,
            "last": done[0], "history": done}


def revisions(est: dict) -> dict | None:
    tr, rv = est.get("trend") or {}, est.get("revisions") or {}
    per = PERIOD_NEXT if PERIOD_NEXT in tr else (PERIOD_CUR if PERIOD_CUR in tr else None)
    if per is None:
        return None
    row = tr[per]
    now = _col(row, "current")
    d30, d90 = _col(row, "30daysAgo"), _col(row, "90daysAgo")
    rr = rv.get(per) or {}
    return {"period": per, "eps_now": now, "eps_30d": d30, "eps_90d": d90,
            "chg_30d_pct": _chg(now, d30), "chg_90d_pct": _chg(now, d90),
            "up_30d": _col(rr, "upLast30days"), "down_30d": _col(rr, "downLast30days", "downLast30Days")}


def signal(earn_rows: list[dict], est: dict, as_of: dt.date, cfg: dict) -> dict | None:
    c = {**DEFAULTS, **(cfg.get("estimates") or {})}
    br = beat_record(earn_rows, as_of, int(c["beat_quarters"]))
    rv = revisions(est or {})
    if br is None and rv is None:
        return None
    direction, sharp = None, False
    if rv is not None and rv["chg_30d_pct"] is not None:
        ch, up, dn = rv["chg_30d_pct"], rv["up_30d"] or 0, rv["down_30d"] or 0
        if ch <= -c["down_pct"] or (dn > up and ch < 0):
            direction = "down"
        elif ch >= c["up_pct"] and up >= dn:
            direction = "up"
        else:
            direction = "flat"
        sharp = ch <= -c["sharp_cut_pct"]
    miss_last = bool(br and br["last"]["eps_actual"] < br["last"]["eps_est"])
    parts = []
    if br:
        s = f"งบ {br['quarters']} ไตรมาสล่าสุด EPS ชนะคาด {br['beats']}/{br['quarters']}"
        if br["avg_surprise_pct"] is not None:
            s += f" (เฉลี่ย {br['avg_surprise_pct']:+.1f}%"
            ls = br["last"]["surprise_pct"]
            s += f", ล่าสุด {ls:+.1f}%)" if ls is not None else ")"
        parts.append(s)
    if rv and rv["chg_30d_pct"] is not None:
        name = "ปีหน้า" if rv["period"] == PERIOD_NEXT else "ปีนี้"
        s = f"ประมาณการ EPS {name} {rv['chg_30d_pct']:+.1f}% ใน 30 วัน"
        if rv["chg_90d_pct"] is not None:
            s += f" / {rv['chg_90d_pct']:+.1f}% ใน 90 วัน"
        if rv["up_30d"] is not None or rv["down_30d"] is not None:
            s += f" (ปรับขึ้น {int(rv['up_30d'] or 0)} · ลง {int(rv['down_30d'] or 0)})"
        parts.append(s)
    icon = {"up": "📈", "down": "📉", "flat": "➖"}.get(direction, "")
    return {"beat": br, "revision": rv, "direction": direction, "sharp_cut": sharp, "miss_last": miss_last,
            "error": (est or {}).get("error"),
            "text": (icon + " " if icon else "") + " · ".join(parts) if parts else None}


def watch_lines(rows: dict) -> list[str]:
    """Saturday lines: estimate cut sharply, or the last quarter missed (held stocks, tier first)."""
    out = []
    order = {"A": 0, "B": 1, "EC": 2, "C": 3, "ET": 4}
    for t, r in sorted(rows.items(), key=lambda kv: (order.get(kv[1].get("tier") or "", 9), kv[0])):
        s = r.get("est_sig") or {}
        why = []
        if s.get("sharp_cut"):
            why.append(f"ประมาณการ EPS ถูกปรับลง {s['revision']['chg_30d_pct']:+.1f}% ใน 30 วัน")
        if s.get("miss_last"):
            ls = s["beat"]["last"]
            why.append(f"งบล่าสุด ({ls['date']}) EPS ต่ำกว่าคาด {ls['surprise_pct']:+.1f}%"
                       if ls.get("surprise_pct") is not None else f"งบล่าสุด ({ls['date']}) EPS ต่ำกว่าคาด")
        if why:
            out.append(f"{t} ({r.get('tier') or '-'}) " + " · ".join(why))
    return out
