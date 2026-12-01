"""
US corporate credit spreads — is the bond market getting nervous before the stock market does?

Option-adjusted spreads (OAS, extra yield over Treasuries) from FRED, ICE BofA indices, daily, a day behind:
  HY   BAMLH0A0HYM2   whole high-yield market (the main gauge)
  BB   BAMLH0A1HYBB   best junk          B    BAMLH0A2HYB   middle junk
  CCC  BAMLH0A3HYC    weakest junk       BBB  BAMLC0A4CBBB  lowest investment grade
  AAA  BAMLC0A1CAAAEY AAA effective *yield* (the line in the popular "S&P 500 vs AAA yield" chart) — shown only
                      for reference: it moves mostly with Treasury yields / the Fed, not with credit risk.
Why spreads and not yields: a spread strips out the Treasury part, so it widens only when lenders want more pay for
the risk of the company itself. Stress that stays in CCC is idiosyncratic; stress that reaches BB and BBB is broad.

Per series: last (bp), change over 5 / 21 trading days, 1-year low/high, distance from the 1-year low.
Status (config `credit`, worst wins):
  ปกติ    nothing below triggered
  ตึงตัว   HY widened ≥ widen_21d_bp.HY in a month or ≥ from_low_bp.HY from its 1-year low,
          or the CCC − BB gap widened ≥ gap_widen_21d_bp in a month (stress in the weakest names)
  เตือน    BB or BBB crossed their own thresholds (stress reaching good companies), or HY ≥ the first `levels` entry
  วิกฤต    HY ≥ the last `levels` entry
Divergence flag: SPY within spy_near_high_pct of its 52-week high while HY sits ≥ divergence_from_low_bp above its
1-year low — "stocks haven't priced what credit is pricing".
Alerts only when NEW since the previous run: status change, divergence on/off, BBB at a 1-year wide.
Context, not a forecast. FRED may only carry a few years of ICE history, so everything here uses bp changes and
1-year ranges, not long-run percentiles.
"""
from __future__ import annotations

import math

import pandas as pd

SERIES = {"HY": "BAMLH0A0HYM2", "BB": "BAMLH0A1HYBB", "B": "BAMLH0A2HYB", "CCC": "BAMLH0A3HYC",
          "BBB": "BAMLC0A4CBBB"}
AAA_YIELD = "BAMLC0A1CAAAEY"
ORDER = ["HY", "BB", "B", "CCC", "BBB"]
SEVERITY = ["ปกติ", "ตึงตัว", "เตือน", "วิกฤต"]
ICON = {"ปกติ": "🟢", "ตึงตัว": "🟡", "เตือน": "🟠", "วิกฤต": "🔴"}


def r(x, n=0):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    return int(round(x)) if n == 0 else round(x, n)


# ----------------------------------------------------------------------------- data
def fetch() -> tuple[dict[str, pd.Series], dict[str, str]]:
    """({name: daily series}, {name: error}). Spreads in %, as FRED gives them; "AAA" = yield in %. Never raises."""
    from .rates import fetch_fred
    out, errors = {}, {}
    for name, sid in {**SERIES, "AAA": AAA_YIELD}.items():
        try:
            s = fetch_fred(sid)
            if s is not None and len(s):
                out[name] = s[s.index >= s.index[-1] - pd.Timedelta(days=760)]
            else:
                errors[name] = "FRED ไม่มีข้อมูล"
        except Exception as e:
            errors[name] = f"FRED {e}" if isinstance(e, RuntimeError) else f"FRED {type(e).__name__}"
    return out, errors


# ----------------------------------------------------------------------------- analysis (pure)
def _bp_series(s: pd.Series) -> pd.Series:
    return s.dropna().astype(float) * 100


def _chg(s: pd.Series, n: int):
    return r(float(s.iloc[-1]) - float(s.iloc[-1 - n])) if len(s) > n else None


def _one(s: pd.Series) -> dict:
    y1 = s[s.index > s.index[-1] - pd.Timedelta(days=365)]
    lo, hi, last = float(y1.min()), float(y1.max()), float(s.iloc[-1])
    return {"last_bp": r(last), "as_of": s.index[-1].strftime("%Y-%m-%d"),
            "chg_5d_bp": _chg(s, 5), "chg_21d_bp": _chg(s, 21),
            "low_1y_bp": r(lo), "high_1y_bp": r(hi), "from_low_bp": r(last - lo),
            "wide_1y": bool(len(y1) > 20 and last > float(y1.iloc[:-1].max())),
            "history_days": int(len(s))}


def _hit(x: dict, name: str, cc: dict) -> list[str]:
    """Reasons this spread counts as widening (empty = calm)."""
    why = []
    w, f = (cc.get("widen_21d_bp") or {}).get(name), (cc.get("from_low_bp") or {}).get(name)
    if w is not None and (x.get("chg_21d_bp") or 0) >= w:
        why.append(f"{name} กว้างขึ้น {x['chg_21d_bp']:+d}bp ใน 1 เดือน")
    if f is not None and (x.get("from_low_bp") or 0) >= f:
        why.append(f"{name} ห่างจุดต่ำ 1 ปี {x['from_low_bp']:+d}bp")
    return why


def _spy_from_high(spy: pd.Series | None):
    if spy is None:
        return None
    s = spy.dropna()
    s = s[s.index > s.index[-1] - pd.Timedelta(days=365)] if len(s) else s
    if len(s) < 20:
        return None
    return round((float(s.iloc[-1]) / float(s.max()) - 1) * 100, 1)


def analyze(series: dict[str, pd.Series], cfg: dict, errors: dict | None = None,
            spy: pd.Series | None = None) -> dict:
    cc = cfg["credit"]
    spreads = {}
    for name in ORDER:
        s = series.get(name)
        if s is None or len(s.dropna()) < 2:
            continue
        spreads[name] = _one(_bp_series(s))
    aaa = None
    a = series.get("AAA")
    if a is not None and len(a.dropna()) > 1:
        a = a.dropna()
        aaa = {"last": r(a.iloc[-1], 2), "chg_21d_bp": r((float(a.iloc[-1]) - float(a.iloc[-22])) * 100)
               if len(a) > 21 else None, "as_of": a.index[-1].strftime("%Y-%m-%d")}

    gap = None
    if "CCC" in spreads and "BB" in spreads:
        df = pd.concat([_bp_series(series["CCC"]), _bp_series(series["BB"])], axis=1, keys=["c", "b"]).dropna()
        g = df["c"] - df["b"]
        if len(g) > 1:
            gap = {"now_bp": r(g.iloc[-1]), "m1_bp": r(g.iloc[-22]) if len(g) > 21 else None,
                   "chg_21d_bp": _chg(g, 21)}

    level, why = 0, []
    hy = spreads.get("HY") or {}
    hy_why = _hit(hy, "HY", cc) if hy else []
    if hy_why:
        level, why = max(level, 1), why + hy_why
    if gap and gap.get("chg_21d_bp") is not None and gap["chg_21d_bp"] >= cc["gap_widen_21d_bp"]:
        level = max(level, 1)
        why.append(f"CCC−BB ถ่างออก {gap['chg_21d_bp']:+d}bp ใน 1 เดือน (กระจุกที่บริษัทอ่อนแอ)")
    for name in ("BB", "BBB"):
        if name in spreads:
            w = _hit(spreads[name], name, cc)
            if w:
                level, why = max(level, 2), why + w
    lv = sorted(cc["levels"], key=lambda x: x[0])
    if hy.get("last_bp") is not None:
        for i, (bp, _name) in enumerate(lv):
            if hy["last_bp"] >= bp:
                level = max(level, 2 if i < len(lv) - 1 else 3)
                why.append(f"HY {hy['last_bp']}bp ≥ {bp}bp")
    status = SEVERITY[level] if spreads else None

    spy_gap = _spy_from_high(spy)
    divergence = bool(spy_gap is not None and hy.get("from_low_bp") is not None
                      and spy_gap >= -cc["spy_near_high_pct"] and hy["from_low_bp"] >= cc["divergence_from_low_bp"])
    return {"spreads": spreads, "ccc_bb_gap": gap, "aaa_yield": aaa, "status": status, "status_why": why,
            "divergence": divergence, "spy_from_high_pct": spy_gap,
            "as_of": hy.get("as_of") or next((x["as_of"] for x in spreads.values()), None), "errors": errors or {}}


def alerts(new: dict, old: dict | None, cfg: dict) -> list[str]:
    """Thai alert lines for what changed since the previous run (none on the first run)."""
    if not old or not new.get("spreads") or not old.get("status"):
        return []
    out = []
    a, b = new.get("status"), old.get("status")
    if a and b and a != b:
        worse = SEVERITY.index(a) > SEVERITY.index(b)
        why = f" — {'; '.join(new['status_why'])}" if worse and new.get("status_why") else ""
        out.append(f"**Credit spread** {b} → {a}{why}" + ("" if worse else " (คลายตัวลง)"))
    if new.get("divergence") and not old.get("divergence"):
        hy = new["spreads"].get("HY") or {}
        out.append(f"**หุ้นยังไม่รับรู้ความเสี่ยงจากหุ้นกู้** — SPY ห่างจุดสูงสุด {new['spy_from_high_pct']:+.1f}% "
                   f"แต่ HY กว้างขึ้น {hy.get('from_low_bp', 0):+d}bp จากจุดต่ำ 1 ปี")
    elif old.get("divergence") and not new.get("divergence"):
        out.append("**หุ้นกับหุ้นกู้** กลับมาไปทางเดียวกันแล้ว (ธงสวนทางหายไป)")
    n, o = (new["spreads"].get("BBB") or {}), ((old.get("spreads") or {}).get("BBB") or {})
    if n.get("wide_1y") and not o.get("wide_1y"):
        out.append(f"**BBB** spread กว้างสุดในรอบ 1 ปี {n['last_bp']}bp — หุ้นกู้เกรดลงทุนเริ่มโดน")
    return out


def summary_lines(res: dict) -> list[str]:
    """Short block for the morning message (HTML-safe plain text, no tags except <b>/<i>)."""
    sp = res.get("spreads") or {}
    if not sp or not res.get("status"):
        return []
    head = f"<b>💳 Credit spread</b> {ICON.get(res['status'], '⚪')} {res['status']}"
    if res.get("status_why"):
        head += " · " + "; ".join(res["status_why"][:2])
    sgn = lambda x: "—" if x is None else f"{x:+d}"
    parts = [f"{k} {sp[k]['last_bp']} ({sgn(sp[k]['chg_21d_bp'])})" for k in ("HY", "BB", "CCC", "BBB") if k in sp]
    lines = [head, " · ".join(parts) + "  <i>(bp, เปลี่ยน 1 เดือน)</i>"]
    if res.get("divergence"):
        hy = sp.get("HY") or {}
        lines.append(f"⚠️ หุ้นยังไม่รับรู้: SPY ห่างจุดสูงสุด {res['spy_from_high_pct']:+.1f}% "
                     f"แต่ HY ห่างจุดต่ำ 1 ปี {hy.get('from_low_bp', 0):+d}bp")
    return lines


def site_payload(series: dict[str, pd.Series], res: dict, spy: pd.Series | None = None) -> dict:
    """For the web page: last ~1 year of each spread (bp), AAA yield (%) and SPY closes on the same days."""
    def last_year(s, mult=1.0, nd=0):
        s = s.dropna()
        s = s[s.index > s.index[-1] - pd.Timedelta(days=372)]
        return [[ts.strftime("%Y-%m-%d"), r(v * mult, nd)] for ts, v in s.items()]
    hist = {k: last_year(series[k], 100) for k in ORDER if series.get(k) is not None and len(series[k].dropna())}
    if series.get("AAA") is not None and len(series["AAA"].dropna()):
        hist["AAA"] = last_year(series["AAA"], 1.0, 2)
    if spy is not None and len(spy.dropna()):
        hist["SPY"] = last_year(spy, 1.0, 2)
    return {**res, "history": hist}
