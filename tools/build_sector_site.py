#!/usr/bin/env python3
"""
Data for the sector-rotation web page (docs/index.html, GitHub Pages) -> docs/data/sectors.json

Universe = config `sectors.etfs` (11 SPDR sectors + SMH) vs SPY. Market data only, nothing from the portfolio.

Per ETF, on daily closes (paths kept for the last `keep_days` trading days):
  rotation    rs_ratio    = 100 x RS / SMA(RS, 50 days)            RS = ETF / SPY   (≈ 10 weeks)
              rs_momentum = 100 x rs_ratio / SMA(rs_ratio, 20 days)                  (≈ 4 weeks)
              quadrant: Leading (≥100, ≥100) · Weakening (≥100, <100) · Lagging (<100, <100) · Improving (<100, ≥100)
  relative    ex_3m / ex_1m = ETF return minus SPY return over 63 / 21 trading days (percentage points)
  cycle       Weinstein stage on weekly closes (same rules as portfolio_stage: 30-week SMA + slope, 2-week confirm)
              + trading days in the stage, price vs the 30-week SMA, and a sub-phase for the cycle view
  returns     1w / 4w / 13w / YTD, absolute and minus SPY
Usage: python tools/build_sector_site.py [--out docs/data/sectors.json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sys
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from portfolio_stage import analysis as A  # noqa: E402
from portfolio_stage.config import load_config  # noqa: E402

ET = ZoneInfo("America/New_York")
RATIO_DAYS, MOM_DAYS, KEEP_DAYS = 50, 20, 130
TH_NAMES = {"XLK": "เทคโนโลยี", "XLV": "สุขภาพ", "XLF": "การเงิน", "XLE": "พลังงาน", "XLI": "อุตสาหกรรม",
            "XLY": "สินค้าฟุ่มเฟือย", "XLP": "สินค้าจำเป็น", "XLU": "สาธารณูปโภค", "XLB": "วัตถุดิบ",
            "XLRE": "อสังหาฯ", "XLC": "สื่อสาร", "SMH": "เซมิคอนดักเตอร์"}
QUAD = {(True, True): "Leading", (True, False): "Weakening", (False, False): "Lagging", (False, True): "Improving"}


def r(x, n=2):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else round(x, n)


def quadrant(ratio, mom):
    if ratio is None or mom is None:
        return None
    return QUAD[(ratio >= 100, mom >= 100)]


def ret(s: pd.Series, n: int):
    s = s.dropna()
    return (float(s.iloc[-1]) / float(s.iloc[-1 - n]) - 1) * 100 if len(s) > n else None


CMF_DAYS = 20


def rotation_series(e: pd.Series, spy: pd.Series) -> pd.DataFrame:
    df = pd.concat([e, spy], axis=1, keys=["e", "s"], sort=True).dropna()
    rs = df["e"] / df["s"]
    ratio = 100 * rs / rs.rolling(RATIO_DAYS).mean()
    mom = 100 * ratio / ratio.rolling(MOM_DAYS).mean()
    ex3 = (df["e"].pct_change(63) - df["s"].pct_change(63)) * 100
    ex1 = (df["e"].pct_change(21) - df["s"].pct_change(21)) * 100
    return pd.DataFrame({"ratio": ratio, "mom": mom, "ex3": ex3, "ex1": ex1})


def cmf(df: pd.DataFrame, n: int = CMF_DAYS) -> pd.Series | None:
    """Chaikin Money Flow: volume-weighted close position inside the day's range, summed over n days.
    +1 = every day closed at the high on volume (buying pressure), −1 = at the low (selling pressure)."""
    if df is None or not {"High", "Low", "Close", "Volume"} <= set(df.columns):
        return None
    d = df[["High", "Low", "Close", "Volume"]].dropna()
    rng = (d["High"] - d["Low"]).where(lambda x: x > 0)
    mfm = (((d["Close"] - d["Low"]) - (d["High"] - d["Close"])) / rng).fillna(0)
    vol = d["Volume"].rolling(n).sum()
    return ((mfm * d["Volume"]).rolling(n).sum() / vol.where(vol > 0)).dropna()


def phase(stage: dict, price: float, days: int | None) -> str | None:
    """Sub-phase for the cycle view: base · early_up · main_up · topping · decline (+ late flags)."""
    s = stage.get("stage")
    if s is None:
        return None
    m30, m10, slope = stage.get("sma30w"), stage.get("sma10w"), stage.get("slope") or 0
    if s == 1:
        return "base"
    if s == 2:
        if days is not None and days <= 30:
            return "early_up"
        if m10 and price < m10:
            return "late_up"
        return "main_up"
    if s == 3:
        return "topping"
    if s == 4:
        return "late_decline" if slope > -1.5 and m10 and price > m10 else "decline"
    return None


def build(prices: dict[str, pd.DataFrame], etfs: dict[str, str], bench: str, cfg: dict,
          now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(ET)
    spy = prices[bench]["Close"]
    fri = A.last_complete_friday(now)
    spy_w = A.weekly_closes(spy, fri)
    last_day = spy.dropna().index[-1]
    year_start = spy[spy.index.year < last_day.year]
    rows = []
    for etf, name in etfs.items():
        df = prices.get(etf)
        row = {"etf": etf, "name": name, "name_th": TH_NAMES.get(etf, name)}
        if df is None or df.empty:
            row["error"] = "ไม่มีข้อมูลราคา"
            rows.append(row)
            continue
        c = df["Close"].dropna()
        ser = rotation_series(c, spy).dropna(subset=["ratio", "mom"]).iloc[-KEEP_DAYS:]
        row["path"] = [[ts.strftime("%Y-%m-%d"), r(v.ratio), r(v.mom), r(v.ex3, 1), r(v.ex1, 1)]
                       for ts, v in ser.iterrows()]
        last = ser.iloc[-1] if len(ser) else None
        row["rs_ratio"], row["rs_momentum"] = (r(last.ratio), r(last.mom)) if last is not None else (None, None)
        row["quadrant"] = quadrant(row["rs_ratio"], row["rs_momentum"])
        if len(ser) > 25:
            row["quadrant_5w_ago"] = quadrant(r(ser.iloc[-26].ratio), r(ser.iloc[-26].mom))
        row["ex_3m"], row["ex_1m"] = (r(last.ex3, 1), r(last.ex1, 1)) if last is not None else (None, None)
        row["price"] = r(c.iloc[-1])
        rets = {}
        for k, n in (("1w", 5), ("4w", 20), ("13w", 63)):
            a, b = ret(c, n), ret(spy, n)
            rets[k] = {"abs": r(a, 1), "ex": r(a - b, 1) if a is not None and b is not None else None}
        if len(year_start):
            y0e, y0s = c[c.index <= year_start.index[-1]], year_start
            if len(y0e):
                a = (float(c.iloc[-1]) / float(y0e.iloc[-1]) - 1) * 100
                b = (float(spy.iloc[-1]) / float(y0s.iloc[-1]) - 1) * 100
                rets["ytd"] = {"abs": r(a, 1), "ex": r(a - b, 1)}
        row["returns"] = rets
        st = A.compute_stage(A.weekly_closes(c, fri), cfg)
        days = A.stage_days(c.index, st.get("stage_start"))
        row["stage"] = st.get("stage")
        row["stage_days"] = days
        row["stage_pending"] = st.get("pending")
        row["sma30w"] = r(st.get("sma30w"))
        row["vs_sma30w_pct"] = r((float(c.iloc[-1]) / st["sma30w"] - 1) * 100, 1) if st.get("sma30w") else None
        row["sma30w_slope"] = r(st.get("slope"))
        row["phase"] = phase(st, float(c.iloc[-1]), days)
        cm = cmf(df)
        if cm is not None and len(cm):
            row["cmf20"] = r(cm.iloc[-1], 3)
            row["cmf20_5d_ago"] = r(cm.iloc[-6], 3) if len(cm) > 5 else None
            row["cmf_path"] = [r(v, 3) for v in cm.iloc[-63:]]
        rows.append(row)
    order = {"Leading": 0, "Improving": 1, "Weakening": 2, "Lagging": 3, None: 4}
    rows.sort(key=lambda x: (order[x.get("quadrant")], -((x.get("returns") or {}).get("4w", {}).get("ex") or -99)))
    spy_rets = {k: r(ret(spy, n), 1) for k, n in (("1w", 5), ("4w", 20), ("13w", 63))}
    return {"generated_at": now.strftime("%Y-%m-%d %H:%M ET"), "data_through": last_day.strftime("%Y-%m-%d"),
            "week_ending": fri.isoformat(), "benchmark": bench, "benchmark_returns": spy_rets,
            "method": {"rs_ratio": f"100 × (ETF/SPY) / SMA{RATIO_DAYS} วัน", "rs_momentum": f"100 × rs_ratio / SMA{MOM_DAYS} วัน",
                       "stage": "Weinstein: SMA 30 สัปดาห์ + ความชัน 4 สัปดาห์, ยืนยัน 2 สัปดาห์",
                       "ex": "ผลตอบแทน ETF ลบ SPY (จุด %)",
                       "cmf": f"Chaikin Money Flow {CMF_DAYS} วัน: ตำแหน่งราคาปิดในกรอบวันนั้น ถ่วงด้วย volume"},
            "rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "data", "sectors.json"))
    a = ap.parse_args()
    cfg = load_config()
    etfs, bench = cfg["sectors"]["etfs"], cfg.get("benchmark", "SPY")
    from portfolio_stage import data as D
    prices = D._download(list(etfs) + [bench], "2y")
    if prices.get(bench) is None:
        print("no benchmark data", file=sys.stderr)
        return 1
    out = build(prices, etfs, bench, cfg)
    if cfg.get("rates", {}).get("enabled", True):            # US Treasury yields block
        try:
            from portfolio_stage import rates as RT
            ys, yerr = RT.fetch()
            out["rates"] = RT.site_payload(ys, RT.analyze(ys, cfg, yerr))
        except Exception as e:
            out["rates"] = {"error": f"{type(e).__name__}: {e}"}
    if cfg.get("credit", {}).get("enabled", True):           # corporate credit spreads block
        try:
            from portfolio_stage import credit as CR
            cs, cerr = CR.fetch()
            spy_close = prices[bench]["Close"]
            out["credit"] = CR.site_payload(cs, CR.analyze(cs, cfg, cerr, spy_close), spy_close)
        except Exception as e:
            out["credit"] = {"error": f"{type(e).__name__}: {e}"}
    try:                                                     # FOMC / CPI dates (Bangkok time)
        from portfolio_stage import macro_calendar as MC
        out["macro"] = MC.site_payload()
    except Exception as e:
        out["macro"] = []
        print(f"macro calendar: {e}", file=sys.stderr)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{a.out}: {len(out['rows'])} ETFs through {out['data_through']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
