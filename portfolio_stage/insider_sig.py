"""
Insider buying/selling per holding (`insider_sig`) — INFORMATION ONLY (ผู้ใช้สั่ง 13 ธ.ค.): never changes
add_gate, the INV-07 labels or sizing.

Why buys matter more than sells: insiders sell for many reasons (tax on stock pay, diversification, pre-set
10b5-1 plans — Yahoo does not say which), but an open-market purchase with their own money has one reason.
So only buys raise a morning alert; sells are summarised in the Saturday message.

Input is the `insider` block of details.py (Yahoo via yfinance, refreshed weekly): `trades_6m` (every buy/sell of
the last 6 months, newer fetches) or, for older caches, the latest `transactions`.

  insider_sig  {window_days, buyers, buy_value, buyer_list: [{name, position, value, last}], exec_buyers: [...],
                last_buy, sellers, sell_value, last_sell, buy_signal, sell_cluster, why, text}

  buy_signal   ≥ cluster_buyers different insiders bought within window_days, or a CEO/CFO bought ≥ exec_buy_usd
  sell_cluster ≥ sell_cluster_sellers different insiders sold within window_days (Saturday summary only)
"""
from __future__ import annotations

import datetime as dt

EXEC_WORDS = ("chief executive", "chief financial", "ceo", "cfo")


def _short_role(position: str | None) -> str:
    p = (position or "").lower()
    if "chief executive" in p or p.strip() == "ceo":
        return "CEO"
    if "chief financial" in p or p.strip() == "cfo":
        return "CFO"
    if "director" in p:
        return "กรรมการ"
    return "ผู้บริหาร"


def _is_exec(position: str | None) -> bool:
    p = f" {(position or '').lower()} "
    return any(w in p for w in ("chief executive", "chief financial", " ceo ", " cfo "))


def _money(v: float) -> str:
    v = abs(v or 0)
    if v >= 1e9:
        return f"${v / 1e9:.1f}B"
    if v >= 1e6:
        return f"${v / 1e6:.1f}M"
    if v >= 1e3:
        return f"${v / 1e3:.0f}k"
    return f"${v:.0f}"


def _dmy(iso: str | None) -> str:
    try:
        d = dt.date.fromisoformat(iso)
        return f"{d.day}/{d.month}"
    except (TypeError, ValueError):
        return "—"


def signal(ins: dict | None, as_of: dt.date, cfg: dict) -> dict | None:
    """Window stats + flags for one ticker, or None when Yahoo gave no insider data."""
    c = cfg.get("insider") or {}
    if not ins or not c.get("enabled", True):
        return None
    trades = ins.get("trades_6m")
    if trades is None:
        trades = [t for t in (ins.get("transactions") or []) if t.get("type") in ("buy", "sell")]
    win = int(c.get("window_days", 30))
    since = as_of - dt.timedelta(days=win)
    people: dict[str, dict[str, dict]] = {"buy": {}, "sell": {}}
    for t in trades:
        try:
            d = dt.date.fromisoformat(t.get("date") or "")
        except ValueError:
            continue
        if not (since < d <= as_of) or t.get("type") not in people:
            continue
        name = (t.get("insider") or "?").strip()
        p = people[t["type"]].setdefault(name, {"name": name, "position": t.get("position"), "value": 0.0, "last": None})
        p["value"] += float(t.get("value") or 0)
        if p["last"] is None or d.isoformat() > p["last"]:
            p["last"] = d.isoformat()
    buyers = sorted(people["buy"].values(), key=lambda x: -x["value"])
    sellers = sorted(people["sell"].values(), key=lambda x: -x["value"])
    exec_min = float(c.get("exec_buy_usd", 100_000))
    execs = [b for b in buyers if _is_exec(b["position"]) and b["value"] >= exec_min]
    n_cluster, n_sell = int(c.get("cluster_buyers", 2)), int(c.get("sell_cluster_sellers", 3))
    buy_signal = len(buyers) >= n_cluster or bool(execs)
    sell_cluster = len(sellers) >= n_sell
    bv, sv = sum(b["value"] for b in buyers), sum(s["value"] for s in sellers)
    last_buy = max((b["last"] for b in buyers), default=None)
    last_sell = max((s["last"] for s in sellers), default=None)
    roles = sorted({_short_role(b["position"]) for b in buyers if _short_role(b["position"]) in ("CEO", "CFO")})
    why = []
    if len(buyers) >= n_cluster:
        why.append(f"{len(buyers)} คนซื้อ")
    if execs:
        why.append(", ".join(f"{_short_role(e['position'])} ซื้อ {_money(e['value'])}" for e in execs))
    text = (f"👔 {win} วัน: ซื้อ {len(buyers)} คน" + (f" {_money(bv)}" if buyers else "")
            + (f" (มี {', '.join(roles)})" if roles else "")
            + f" · ขาย {len(sellers)} คน" + (f" {_money(sv)}" if sellers else ""))
    return {"window_days": win, "buyers": len(buyers), "buy_value": round(bv), "last_buy": last_buy,
            "buyer_list": [{**b, "value": round(b["value"])} for b in buyers[:6]],
            "exec_buyers": [e["name"] for e in execs],
            "sellers": len(sellers), "sell_value": round(sv), "last_sell": last_sell,
            "buy_signal": buy_signal, "sell_cluster": sell_cluster, "why": " · ".join(why) or None, "text": text}


def alerts(rows: dict, prev_rows: dict) -> list[tuple[str, str]]:
    """Morning alert for a buy signal that is new since the previous run (new signal, or a newer buy date)."""
    out = []
    for t, r in sorted(rows.items()):
        s = r.get("insider_sig") or {}
        if not s.get("buy_signal"):
            continue
        old = (prev_rows.get(t) or {}).get("insider_sig") or {}
        if old.get("buy_signal") and old.get("last_buy") == s.get("last_buy"):
            continue
        who = ", ".join(f"{_short_role(b['position'])} {_money(b['value'])}" for b in s["buyer_list"][:4])
        out.append(("Insider buy", f"**{t}** ผู้บริหาร/กรรมการซื้อในตลาด {s['buyers']} คน ใน {s['window_days']} วัน "
                                   f"รวม {_money(s['buy_value'])} ({who}) · ล่าสุด {_dmy(s['last_buy'])}"
                                   f" — ข้อมูลประกอบ ไม่เปลี่ยนเกณฑ์เติม"))
    return out
