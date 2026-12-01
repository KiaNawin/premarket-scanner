"""
US Treasury yields — how fast and how high yields are moving, for the morning message and the web page.

Tenors (daily closes):
  3M  ^IRX   (Yahoo, 13-week bill)      5Y  ^FVX   (Yahoo)
  2Y  treasury.gov daily par yield curve -> FRED DGS2 -> Yahoo 2YY=F (first that answers)
  10Y ^TNX (Yahoo)   30Y ^TYX (Yahoo)
Per tenor: last level, change in basis points over 1 / 5 / 21 trading days, 52-week high/low and where today sits.
Curve: 10Y − 2Y and 10Y − 3M now, 1 month ago, 1 year ago (inverted = below 0).
Alerts (config `rates`), only for what is NEW since the previous run:
  * 10Y up at least jump_5d_bp in 5 days, or jump_21d_bp in a month (fast rises are what hurts stocks most)
  * 10Y crosses a level in `levels` (default 4.5 % watch, 5.0 % high)
  * 10Y or 30Y at a new 52-week high
  * 10Y−2Y curve turns inverted, or turns positive again after an inversion
This is market context from yields alone, not a forecast.
"""
from __future__ import annotations

import io
import math

import pandas as pd

YAHOO = {"3M": "^IRX", "5Y": "^FVX", "10Y": "^TNX", "30Y": "^TYX"}
FRED = {"2Y": "DGS2"}
ORDER = ["3M", "2Y", "5Y", "10Y", "30Y"]
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
FRED_API = "https://api.stlouisfed.org/fred/series/observations"   # official API; needs FRED_API_KEY (free)
TREASURY_BASE = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
TREASURY_URLS = [                                    # tried in order; the site has changed formats before
    TREASURY_BASE + "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}",
    TREASURY_BASE + "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv",
    TREASURY_BASE + "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&submit=time+series+1",
    TREASURY_BASE + "pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={year}",
]
TREASURY_XML_TAG = {"2Y": "BC_2YEAR"}
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/124.0 Safari/537.36", "Accept": "text/csv,application/xml,text/html,*/*"}
TREASURY_COL = {"2Y": "2 Yr"}
YAHOO_FALLBACK = {"2Y": "2YY=F"}                    # CBOT 2-year yield futures, last resort


def r(x, n=2):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) else round(x, n)


# ----------------------------------------------------------------------------- data
def parse_treasury(text: str, col: str) -> pd.Series:
    """Treasury daily par yield curve CSV -> series for one column (e.g. "2 Yr")."""
    df = pd.read_csv(io.StringIO(text))
    s = pd.to_numeric(df[col], errors="coerce")
    s.index = pd.to_datetime(df["Date"], format="%m/%d/%Y", errors="coerce")
    return s[s.index.notna()].dropna().sort_index()


def parse_treasury_xml(text: str, tag: str) -> pd.Series:
    """Treasury XML (Atom) feed -> series for one field (e.g. BC_2YEAR)."""
    import re
    dates, vals = [], []
    for entry in text.split("<entry")[1:]:
        d = re.search(r"NEW_DATE[^>]*>([0-9-]{10})", entry)
        v = re.search(rf"{tag}[^>]*>([0-9.]+)<", entry)
        if d and v:
            dates.append(d.group(1))
            vals.append(float(v.group(1)))
    return pd.Series(vals, index=pd.to_datetime(dates), dtype=float).sort_index()


def fetch_treasury(tenor: str, years: int = 2, timeout: int = 40) -> pd.Series:
    """Official daily closes from treasury.gov (same day, after ~18:00 ET). Raises with every URL's failure."""
    import datetime as _dt
    import requests
    this = _dt.date.today().year
    fails = []
    for url in TREASURY_URLS:
        try:
            parts = []
            for y in range(this - years + 1, this + 1):
                resp = requests.get(url.format(year=y), timeout=timeout, headers=HTTP_HEADERS)
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}")
                parts.append(parse_treasury_xml(resp.text, TREASURY_XML_TAG[tenor]) if "/xml" in url
                             else parse_treasury(resp.text, TREASURY_COL[tenor]))
            s = pd.concat(parts).sort_index()
            s = s[~s.index.duplicated(keep="last")]
            if len(s) > 30:
                return s
            fails.append("ว่าง")
        except Exception as e:
            fails.append(str(e) if isinstance(e, RuntimeError) else type(e).__name__)
    raise RuntimeError("/".join(fails))


def parse_fred_api(js: dict) -> pd.Series:
    """FRED API JSON (observations) -> series; "." = missing."""
    obs = js.get("observations") or []
    s = pd.Series({pd.Timestamp(o["date"]): o.get("value") for o in obs if o.get("date")}, dtype=object)
    return pd.to_numeric(s, errors="coerce").dropna().sort_index()


def fetch_fred(sid: str, timeout: int = 40, days: int = 800) -> pd.Series | None:
    """FRED series: the official API when FRED_API_KEY is set (env or .env), else the public CSV.
    Raises RuntimeError naming each route that failed."""
    import datetime as _dt
    import os
    import requests
    fails = []
    key = (os.environ.get("FRED_API_KEY") or "").strip()
    if key:
        try:
            resp = requests.get(FRED_API, timeout=timeout, headers=HTTP_HEADERS, params={
                "series_id": sid, "api_key": key, "file_type": "json",
                "observation_start": (_dt.date.today() - _dt.timedelta(days=days)).isoformat()})
            if resp.status_code != 200:
                raise RuntimeError(f"API HTTP {resp.status_code}")
            s = parse_fred_api(resp.json())
            if len(s):
                return s
            fails.append("API ว่าง")
        except Exception as e:
            fails.append(str(e) if isinstance(e, RuntimeError) else f"API {type(e).__name__}")
    else:
        fails.append("ไม่มี FRED_API_KEY")
    try:
        resp = requests.get(FRED_URL.format(sid=sid), timeout=timeout, headers=HTTP_HEADERS)
        if resp.status_code != 200:
            raise RuntimeError(f"CSV HTTP {resp.status_code}")
        df = pd.read_csv(io.StringIO(resp.text))
        df.columns = ["date", "v"]
        s = pd.to_numeric(df["v"], errors="coerce")
        s.index = pd.to_datetime(df["date"])
        return s.dropna()
    except Exception as e:
        fails.append(str(e) if isinstance(e, RuntimeError) else f"CSV {type(e).__name__}")
    raise RuntimeError(" / ".join(fails))


def fetch(period: str = "2y") -> tuple[dict[str, pd.Series], dict[str, str]]:
    """({tenor: daily yield in %}, {tenor: error}). Never raises."""
    out, errors = {}, {}
    try:
        from . import data as D
        px = D._download(list(YAHOO.values()), period)
        for tenor, sym in YAHOO.items():
            df = px.get(sym)
            if df is None or df.empty:
                errors[tenor] = "Yahoo ไม่มีข้อมูล"
                continue
            s = df["Close"].dropna()
            if len(s) and s.median() > 20:          # old ×10 quoting
                s = s / 10
            out[tenor] = s
    except Exception as e:
        errors["yahoo"] = f"{type(e).__name__}: {e}"
    for tenor, sid in FRED.items():                  # 2Y: treasury.gov -> FRED -> Yahoo futures
        tried = []
        for name, get in (("Treasury", lambda: fetch_treasury(tenor)),
                          ("FRED", lambda: fetch_fred(sid)),
                          ("Yahoo", lambda: _yahoo_one(YAHOO_FALLBACK[tenor], period))):
            try:
                s = get()
                if s is not None and len(s) > 30:
                    out[tenor] = s[s.index >= s.index[-1] - pd.Timedelta(days=760)]
                    if tried:
                        errors[tenor] = f"ใช้ {name} ({'; '.join(tried)})"
                    break
                tried.append(f"{name} ว่าง")
            except Exception as e:
                tried.append(f"{name} {e}" if isinstance(e, RuntimeError) else f"{name} {type(e).__name__}")
        else:
            errors[tenor] = "; ".join(tried)
    return out, errors


def _yahoo_one(sym: str, period: str) -> pd.Series | None:
    from . import data as D
    df = D._download([sym], period).get(sym)
    if df is None or df.empty:
        return None
    s = df["Close"].dropna()
    return s / 10 if len(s) and s.median() > 20 else s


# ----------------------------------------------------------------------------- analysis (pure)
def _bp(s: pd.Series, n: int):
    return r((float(s.iloc[-1]) - float(s.iloc[-1 - n])) * 100, 0) if len(s) > n else None


def _spread(a: pd.Series | None, b: pd.Series | None) -> pd.Series | None:
    if a is None or b is None:
        return None
    df = pd.concat([a, b], axis=1, keys=["a", "b"]).dropna()
    return (df["a"] - df["b"]) if len(df) else None


def analyze(series: dict[str, pd.Series], cfg: dict, errors: dict | None = None) -> dict:
    rc = cfg["rates"]
    tenors = {}
    for t in ORDER:
        s = series.get(t)
        if s is None or len(s) < 2:
            continue
        s = s.dropna()
        y1 = s[s.index > s.index[-1] - pd.Timedelta(days=365)]
        hi, lo = float(y1.max()), float(y1.min())
        tenors[t] = {"last": r(s.iloc[-1]), "as_of": s.index[-1].strftime("%Y-%m-%d"),
                     "chg_1d_bp": _bp(s, 1), "chg_5d_bp": _bp(s, 5), "chg_21d_bp": _bp(s, 21),
                     "high_52w": r(hi), "low_52w": r(lo),
                     "range_pct": r((float(s.iloc[-1]) - lo) / (hi - lo) * 100, 0) if hi > lo else None,
                     "new_high_52w": bool(len(y1) > 20 and float(s.iloc[-1]) > float(y1.iloc[:-1].max()))}
    curve = {}
    for name, (a, b) in {"10Y-2Y": ("10Y", "2Y"), "10Y-3M": ("10Y", "3M")}.items():
        sp = _spread(series.get(a), series.get(b))
        if sp is None or len(sp) < 2:
            continue
        ago = lambda n: r(sp.iloc[-1 - n] * 100, 0) if len(sp) > n else None
        curve[name] = {"now_bp": r(sp.iloc[-1] * 100, 0), "m1_bp": ago(21), "y1_bp": ago(252),
                       "inverted": bool(sp.iloc[-1] < 0)}
    ten = tenors.get("10Y") or {}
    status, why = "ปกติ", []
    lv = sorted(rc["levels"], key=lambda x: x[0])
    for level, name in lv:
        if ten.get("last") is not None and ten["last"] >= level:
            status = name
    if ten.get("chg_5d_bp") is not None and ten["chg_5d_bp"] >= rc["jump_5d_bp"]:
        why.append(f"10Y ขึ้น {ten['chg_5d_bp']:+.0f}bp ใน 5 วัน")
    if ten.get("chg_21d_bp") is not None and ten["chg_21d_bp"] >= rc["jump_21d_bp"]:
        why.append(f"10Y ขึ้น {ten['chg_21d_bp']:+.0f}bp ใน 1 เดือน")
    if why and status == "ปกติ":
        status = "ขึ้นเร็ว"
    return {"tenors": tenors, "curve": curve, "status": status, "status_why": why,
            "as_of": ten.get("as_of"), "errors": errors or {}}


def alerts(new: dict, old: dict | None, cfg: dict) -> list[str]:
    """Thai alert lines for what changed since the previous run (none on the first run)."""
    if not old or not new.get("tenors"):
        return []
    rc = cfg["rates"]
    out = []
    t, ot = new["tenors"].get("10Y") or {}, (old.get("tenors") or {}).get("10Y") or {}
    if t.get("last") is None:
        return out
    now, before = t["last"], ot.get("last")
    for k, bp in (("chg_5d_bp", rc["jump_5d_bp"]), ("chg_21d_bp", rc["jump_21d_bp"])):
        win = "5 วัน" if k == "chg_5d_bp" else "1 เดือน"
        if (t.get(k) or 0) >= bp and (ot.get(k) or 0) < bp:
            out.append(f"**10Y** ขึ้นเร็ว {t[k]:+.0f}bp ใน {win} (ตอนนี้ {now:.2f}%) — ระวังหุ้นเติบโต/มูลค่าสูง")
    if before is not None:
        for level, name in rc["levels"]:
            if before < level <= now:
                out.append(f"**10Y** ขึ้นเหนือ {level:.2f}% ({name}) — ตอนนี้ {now:.2f}%")
            elif now < level <= before:
                out.append(f"**10Y** ลงต่ำกว่า {level:.2f}% อีกครั้ง — ตอนนี้ {now:.2f}%")
    for tenor in ("10Y", "30Y"):
        n, o = new["tenors"].get(tenor) or {}, (old.get("tenors") or {}).get(tenor) or {}
        if n.get("new_high_52w") and not o.get("new_high_52w"):
            out.append(f"**{tenor}** สูงสุดในรอบ 52 สัปดาห์ {n['last']:.2f}%")
    c, oc = new["curve"].get("10Y-2Y") or {}, (old.get("curve") or {}).get("10Y-2Y") or {}
    if c and oc and c.get("inverted") != oc.get("inverted"):
        out.append(f"**10Y−2Y** {'กลับหัว (inverted)' if c['inverted'] else 'กลับมาเป็นบวก'} "
                   f"{c['now_bp']:+.0f}bp")
    return out


def summary_lines(res: dict) -> list[str]:
    """Short block for the morning message (HTML-safe plain text, no tags except <b>)."""
    ts = res.get("tenors") or {}
    if not ts:
        return []
    icon = {"ปกติ": "🟢", "ขึ้นเร็ว": "🟡"}.get(res["status"], "🟠" if res["status"] != "สูง" else "🔴")
    head = f"<b>🏛 Bond yield สหรัฐ</b> {icon} {res['status']}" + (f" · {'; '.join(res['status_why'])}" if res["status_why"] else "")
    sgn = lambda x: "—" if x is None else f"{x:+.0f}"
    parts = [f"{t} {ts[t]['last']:.2f}% ({sgn(ts[t]['chg_5d_bp'])})" for t in ORDER if t in ts]
    lines = [head, " · ".join(parts) + "  <i>(bp 5 วัน)</i>"]
    c = (res.get("curve") or {}).get("10Y-2Y")
    if c:
        lines.append(f"10Y−2Y {c['now_bp']:+.0f}bp" + (" (กลับหัว)" if c["inverted"] else "")
                     + (f" · เดือนก่อน {c['m1_bp']:+.0f}bp" if c.get("m1_bp") is not None else ""))
    return lines


def site_payload(series: dict[str, pd.Series], res: dict) -> dict:
    """For the web page: last ~1 year of each tenor (daily) + today's curve vs 1 month / 1 year ago."""
    hist = {}
    for t in ORDER:
        s = series.get(t)
        if s is None or not len(s):
            continue
        s = s.dropna()
        s = s[s.index > s.index[-1] - pd.Timedelta(days=372)]
        hist[t] = [[ts.strftime("%Y-%m-%d"), r(v)] for ts, v in s.items()]

    def curve_at(days_back: int):
        pts = []
        for t in ORDER:
            s = series.get(t)
            if s is None or not len(s):
                continue
            s = s.dropna()
            cut = s[s.index <= s.index[-1] - pd.Timedelta(days=days_back)]
            if len(cut):
                pts.append([t, r(cut.iloc[-1])])
        return pts
    return {**res, "history": hist, "curves": {"now": curve_at(0), "m1": curve_at(30), "y1": curve_at(365)}}
