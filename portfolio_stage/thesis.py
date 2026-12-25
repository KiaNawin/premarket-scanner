"""🧭 Why we hold it + ⚖️ which tier C to trim first (user 25 Dec 2026; claude/thesis-draft.md). Information only:
nothing here changes the add gate, the buy points, the sizing or the sell rules.

* thesis  — meta.csv columns `thesis` (why we hold it), `thesis_rev_floor` (revenue growth floor, % YoY),
  `thesis_watch` (what to watch in the news). Checked every run against the data the system already has:
    ก revenue YoY below the floor two quarters running (growth_trend.yoy, newest first)
    ข EPS estimate cut hard (est_sig.sharp_cut) or EPS below the estimate two quarters running
    ค tier A whose quality fell below 80% or whose suggested tier differs two filing rounds (tier_mismatch)
    ง net debt / EBITDA above 3 (not for lenders — they are scored on D/E)
* asym    — upside to the analysts' mean target vs downside to the weekly review point, for tier C, theme ETFs and
  cyclical tier B: r = up / down (higher = more room to rise than to fall).
* trim_order — tier C ranked for trimming while tier C together is over alerts.max_quality_c_pct: least upside per
  unit of downside first (price already above the analysts' mean comes first), then how much of each to sell."""
from __future__ import annotations


def _f(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def check(r: dict, m: dict) -> dict | None:
    text = (m.get("thesis") or "").strip()
    if not text:
        return None
    floor = _f(m.get("thesis_rev_floor"))
    broken = []
    yoy = [_f(x.get("yoy_pct")) for x in ((r.get("growth_trend") or {}).get("yoy") or [])]
    yoy = [x for x in yoy if x is not None]
    if floor is not None and len(yoy) >= 2 and yoy[0] < floor and yoy[1] < floor:
        broken.append({"k": "ก", "why": f"รายได้โต {yoy[1]:.0f}%, {yoy[0]:.0f}% ต่ำกว่าพื้น {floor:g}% 2 ไตรมาส"})
    es = r.get("est_sig") or {}
    hist = ((es.get("beat") or {}).get("history") or [])[:2]
    if es.get("sharp_cut"):
        chg = (es.get("revision") or {}).get("chg_30d_pct")
        broken.append({"k": "ข", "why": "ประมาณการ EPS ถูกตัดแรง" + (f" {chg:+.1f}% ใน 30 วัน" if chg is not None else "")})
    elif len(hist) == 2 and all(h.get("eps_actual") is not None and h.get("eps_est") is not None
                                and h["eps_actual"] < h["eps_est"] for h in hist):
        broken.append({"k": "ข", "why": "งบต่ำกว่าคาด 2 ไตรมาสติด"})
    q = _f(r.get("quality_pct"))
    if r.get("tier") == "A" and ((q is not None and q < 80) or r.get("tier_mismatch")):
        why = f"คุณภาพ {q:g}%" if q is not None and q < 80 else f"tier แนะนำ {r.get('tier_suggested') or '–'} ไม่ตรง 2 รอบงบ"
        broken.append({"k": "ค", "why": why})
    nd = _f((r.get("debt") or {}).get("nd_ebitda"))
    if not r.get("lender") and nd is not None and nd > 3:
        broken.append({"k": "ง", "why": f"หนี้สุทธิ/EBITDA {nd:.1f} เท่า"})
    out = {"text": text, "rev_floor": floor, "watch": (m.get("thesis_watch") or "").strip() or None,
           "broken": broken, "ok": not broken}
    if broken:
        out["line"] = (f"🧭 ผิดทางจากเหตุผลที่ถือ — " + " · ".join(f"{b['k']} {b['why']}" for b in broken)
                       + f" · ถือเพราะ: {text} → ทบทวน" + (" (tier A ไม่บังคับขาย)" if r.get("tier") == "A" else ""))
    return out


def asym(r: dict) -> dict | None:
    tier = r.get("tier")
    if tier not in ("C", "ET") and not (tier == "B" and r.get("cyclical_rev")):
        return None
    p = _f(r.get("p"))
    if not p:
        return None
    stop = _f((r.get("weekly_levels") or {}).get("stop"))
    low = _f((r.get("accumulate") or {}).get("low"))
    tgt = _f((r.get("valuation") or {}).get("target_mean"))
    down = round((stop / p - 1) * 100, 1) if stop else None
    worst = round((low / p - 1) * 100, 1) if low else None
    up = round((tgt / p - 1) * 100, 1) if tgt else None
    ratio = round(up / abs(down), 2) if up is not None and down not in (None, 0) else None
    return {"down_pct": down, "worst_pct": worst, "up_pct": up, "r": ratio, "target": tgt, "review_at": stop}


def trim_order(rows: dict, total: float | None, cap_pct: float) -> dict | None:
    """Tier C ranked for trimming. Sort: r ascending (negative r = price above the analysts' mean comes first);
    no r (no target or no weekly levels) after the rest, biggest first. Amounts: whole positions down the list until
    tier C fits under the cap, the last one partly."""
    if not total:
        return None
    c = [(t, r) for t, r in rows.items() if r.get("tier") == "C"]
    if not c:
        return None
    c_usd = sum(float(r.get("value") or 0) for _, r in c)
    over = c_usd - total * cap_pct / 100

    def key(tr):
        a = tr[1].get("asym") or {}
        return (0, a["r"]) if a.get("r") is not None else (1, -float(tr[1].get("value") or 0))
    need, items = max(over, 0.0), []
    for t, r in sorted(c, key=key):
        a, v = r.get("asym") or {}, float(r.get("value") or 0)
        cut = min(v, need) if need > 0 else 0.0
        need -= cut
        sa = r.get("sell_at") or {}
        items.append({"t": t, "w_pct": round(v / total * 100, 1), "r": a.get("r"), "up_pct": a.get("up_pct"),
                      "down_pct": a.get("down_pct"), "cut_usd": round(cut, 0),
                      "all": bool(cut and cut >= v - 1), "sell_at": sa.get("text")})
    lines = []
    for i, x in enumerate(items, 1):
        rr = "ไม่มีเป้า" if x["r"] is None else f"R {x['r']:g}"
        ud = (f"ขึ้นได้ {x['up_pct']:+.0f}% / ลงได้ {x['down_pct']:+.0f}%"
              if x["up_pct"] is not None and x["down_pct"] is not None else "")
        act = (f"ลด{'ทั้งหมด' if x['all'] else ''} ~${x['cut_usd']:,.0f}" if x["cut_usd"] else "ถือต่อ (ไม่เติม)")
        lines.append(f"{i}. {x['t']} {x['w_pct']:g}% · {rr} {ud} → {act}"
                     + (f" · {x['sell_at']}" if x["cut_usd"] and x["sell_at"] else ""))
    return {"c_pct": round(c_usd / total * 100, 1), "cap_pct": cap_pct, "over_usd": round(max(over, 0.0), 0),
            "order": [x["t"] for x in items], "items": items, "lines": lines,
            "text": (f"tier C รวม {c_usd / total * 100:.1f}% (เพดาน {cap_pct:g}%"
                     + (f", เกิน ~${over:,.0f})" if over > 0 else ")") + " — ลำดับลด (ขึ้นได้น้อยเทียบลงได้ ลดก่อน)")}
