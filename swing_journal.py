"""
Shadow test of a swing plan on the same Trend-join Long alerts (The Investmin's 4 steps), next to the
regular intraday plan in history/trades.csv — so the two can be compared on identical signals.

Per alert (settings: "swing" in trade_config.json):
  entry   the alert's entry price
  stop    lowest Low of the last 2 five-minute candles up to the signal (>= 0.5 % below entry)
  sell    1/3 at 3R, 1/3 at 5R; the last 1/3 exits on the first daily close below EMA9
          (EMA9 exit applies once the 3R partial is taken; before that only the stop or the time limit)
  time    still open after max_days trading days -> exit at that day's close
Variants (swing.variants), each alert is replayed once per variant. Rows store the rule id, so letters can be
reassigned in trade_config.json without touching history; ids no longer listed are kept but not compared:
  orig     as above (the stop stays where it started)                       — retired 2026-11-02
  be3r     once 3R is sold, the stop on the rest moves up to the entry price  (A) — retired 2026-12-01
  be3r_d1  be3r + sell everything at the signal day's close unless 3R was hit that day   (B) — retired 2026-12-01
  half2r   the alert's own stop and size (same as the intraday plan); sell 1/2 at 2R and move the stop to the
           entry; the rest until a daily close below EMA9; no 2R on the signal day -> out at the close  (C)
           = the intraday plan until 2R, then half of it keeps running
Per-variant keys in trade_config.json: stop_from ("plan"), partials, be_after, day1_exit_unless.
Replay
  signal day      1-minute bars after the signal (stop first when stop and target touch in the same minute)
  following days  daily bars: open below the stop -> filled at the open; otherwise stop first, then targets
                  (filled at the open on a gap above the target), then the EMA9 close and time checks
Rows live in history/swing_trades.csv (one per alert, updated every evening until closed).
Back-test of rules on Yahoo prices: no slippage or fees.
"""
from __future__ import annotations

import csv
import datetime as dt
import glob
import os
from zoneinfo import ZoneInfo

import trade_journal as TJ
import trade_plan as TP

ET = ZoneInfo("America/New_York")
BASE = os.path.dirname(os.path.abspath(__file__))
SWING_CSV = os.path.join(BASE, "history", "swing_trades.csv")
COLUMNS = ["date", "ticker", "variant", "signal_time_et", "entry", "stop", "risk_per_share", "stop_pct", "low_5m",
           "target_3r", "target_5r", "shares", "risk_usd", "status", "remaining", "legs", "realized_r",
           "exit_reason", "exit_date", "days_held", "last_checked", "last_close", "result_r", "pnl_usd",
           "open_r", "mfe_r", "active_stop", "note"]


def _num(x):
    try:
        x = float(x)
        return None if x != x else x
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------------------- csv
def read_rows(path: str = SWING_CSV) -> list[dict]:
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except OSError:
        return []
    for r in rows:
        r["variant"] = LEGACY_IDS.get(r.get("variant") or "", r.get("variant"))   # older letter-named rows
    return rows


def write_rows(rows: list[dict], path: str = SWING_CSV) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rows = sorted(rows, key=lambda r: (r.get("date", ""), r.get("signal_time_et") or "", r.get("ticker", ""),
                                       r.get("variant") or ""))
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in COLUMNS})


# ----------------------------------------------------------------------------- variants
LEGACY_IDS = {"": "orig", "A": "orig", "B": "be3r"}       # how rows were named before rule ids (until 2026-11-02)


def variants(cfg: dict) -> list[dict]:
    """[{name (display letter), id (stored in rows), label, be_after, day1_exit_unless}]"""
    vs = cfg["swing"].get("variants") or [{"name": "A", "id": "orig", "label": "3R/5R + EMA9"}]
    return [{**v, "id": v.get("id") or v["name"]} for v in vs]


def _variant(r: dict, cfg: dict) -> dict:
    vid = r.get("variant") or "orig"
    return next((v for v in variants(cfg) if v["id"] == vid), {"name": vid, "id": vid})


def variant_name(r: dict, cfg: dict) -> str:
    return _variant(r, cfg).get("name", r.get("variant"))


def _stop(r: dict) -> float:
    a = _num(r.get("active_stop"))
    return a if a is not None else float(r["stop"])


def _at_be(r: dict) -> bool:
    a = _num(r.get("active_stop"))
    return a is not None and abs(a - float(r["entry"])) < 1e-9


def _after_fill(r: dict, label: str, cfg: dict) -> None:
    """Variant B: once `be_after` (3R) is sold, the stop on the rest moves to the entry price."""
    if _variant(r, cfg).get("be_after") == label:
        r["active_stop"] = float(r["entry"])


# ----------------------------------------------------------------------------- state helpers
def _legs(r: dict) -> list[str]:
    return [x for x in str(r.get("legs") or "").split(";") if x]


def _sell(r: dict, frac: float, price: float, label: str, when: str) -> None:
    """Sell `frac` of the original position at `price`; R is added to realized_r."""
    frac = min(frac, float(r["remaining"]))
    if frac <= 1e-9:
        return
    risk = float(r["risk_per_share"])
    r["realized_r"] = round(float(r.get("realized_r") or 0) + frac * (price - float(r["entry"])) / risk, 4)
    r["remaining"] = round(float(r["remaining"]) - frac, 4)
    r["legs"] = ";".join(_legs(r) + [f"{label}@{price:.4g}:{when}"])


def _close_out(r: dict, price: float, reason: str, day: str) -> None:
    _sell(r, float(r["remaining"]), price, reason, day)
    r.update(status="closed", exit_reason=reason, exit_date=day, remaining=0.0)
    r["result_r"] = round(float(r["realized_r"]), 2)
    r["pnl_usd"] = round(float(r["result_r"]) * float(r["risk_per_share"]) * float(r["shares"] or 0), 2)
    r["open_r"] = None


def _partials(r: dict, cfg: dict) -> list:
    return _variant(r, cfg).get("partials") or cfg["swing"]["partials"]


def _partial_targets(r: dict, cfg: dict) -> list[tuple[str, float, float]]:
    risk, entry = float(r["risk_per_share"]), float(r["entry"])
    done = {x.split("@")[0] for x in _legs(r)}
    return [(f"{n:g}R", entry + n * risk, f) for n, f in _partials(r, cfg) if f"{n:g}R" not in done]


def _plan_from_alert(sig: dict, cfg: dict) -> dict | None:
    """stop_from = "plan": the alert's own frozen stop and size (identical to the intraday plan)."""
    entry, stop = _num(sig.get("entry")), _num(sig.get("stop"))
    if not entry or stop is None or stop >= entry:
        return None
    risk_ps = entry - stop
    shares = _num(sig.get("shares"))
    if shares is None:
        shares = int(cfg["risk_per_trade_usd"] // risk_ps)
    return {"entry": round(entry, 4), "stop": round(stop, 4), "risk_per_share": round(risk_ps, 4),
            "stop_pct": round(risk_ps / entry * 100, 2), "low_5m": _num(sig.get("low_5m")), "shares": int(shares),
            "risk_usd": round(int(shares) * risk_ps, 2)}


def _partial_taken(r: dict) -> bool:
    return any(x.split("@")[0].endswith("R") for x in _legs(r))


def _mark(r: dict, close: float, high: float | None = None) -> None:
    risk, entry = float(r["risk_per_share"]), float(r["entry"])
    r["last_close"] = round(close, 4)
    if r["status"] == "open":
        r["open_r"] = round(float(r["realized_r"] or 0) + float(r["remaining"]) * (close - entry) / risk, 2)
    if high is not None:
        prev = _num(r.get("mfe_r"))
        r["mfe_r"] = round(max(prev if prev is not None else -99.0, (high - entry) / risk), 2)


# ----------------------------------------------------------------------------- replay
def open_trade(sig: dict, minute, cfg: dict, variant: str = "orig") -> dict:
    """New row from a frozen alert + that day's 1-minute bars (replays the signal day)."""
    sc = cfg["swing"]
    r = {"date": sig["date"], "ticker": sig["ticker"], "variant": variant, "signal_time_et": sig.get("signal_time_et"),
         "status": "skip"}
    if _variant(r, cfg).get("stop_from") == "plan":
        plan = _plan_from_alert(sig, cfg)
        if not plan:
            r["note"] = "alert has no frozen plan stop"
            return r
    else:
        low = _num(sig.get("low_5m"))
        if low is None:
            low = TP.low_before_signal(minute, sig.get("signal_time_et"), sc["stop_candles"], sc["candle_minutes"])
        plan = TP.make_swing_plan({"entry": sig.get("entry"), "low_5m": low}, cfg)
        if not plan:
            r["note"] = "no 1-minute data around the signal (stop not computable)"
            return r
    tg = {f"{n:g}R": round(plan["entry"] + n * plan["risk_per_share"], 4) for n, _ in _partials(r, cfg)}
    r.update(entry=plan["entry"], stop=plan["stop"], risk_per_share=plan["risk_per_share"], stop_pct=plan["stop_pct"],
             low_5m=plan.get("low_5m"), target_3r=tg.get("3R"), target_5r=tg.get("5R"),
             shares=plan["shares"], risk_usd=plan["risk_usd"], status="open", remaining=1.0, legs="",
             realized_r=0.0, days_held=0, last_checked=sig["date"])
    if "3R" not in tg and "5R" not in tg:
        r["note"] = "targets " + " ".join(f"{k}={v:g}" for k, v in tg.items())
    if minute is None or getattr(minute, "empty", True):
        r.update(status="skip", note="no 1-minute bars for the signal day (retried next evening)")
        return r
    m = minute.copy()
    m.index = m.index.tz_convert(ET) if m.index.tz is not None else m.index.tz_localize(ET)
    day = dt.date.fromisoformat(sig["date"])
    m = m[(m.index.date == day) & (m.index.time >= TJ.RTH_OPEN) & (m.index.time < TJ.RTH_CLOSE)].dropna(subset=["Close"])
    sig_t = dt.datetime.strptime(sig["signal_time_et"], "%Y-%m-%d %H:%M").replace(tzinfo=ET)
    after = m[m.index > sig_t]
    for ts, bar in after.iterrows():
        hi, lo = float(bar["High"]), float(bar["Low"])
        stop = _stop(r)                                  # a breakeven move applies from the next minute on
        if lo <= stop:
            _close_out(r, stop, "stop (BE)" if _at_be(r) else "stop", f"{sig['date']} {ts:%H:%M}")
            break
        for label, px, frac in _partial_targets(r, cfg):
            if hi >= px:
                _sell(r, frac, px, label, f"{sig['date']} {ts:%H:%M}")
                _after_fill(r, label, cfg)
    need = _variant(r, cfg).get("day1_exit_unless")       # e.g. B: no 3R on the signal day -> out at the close
    if need and r["status"] == "open" and len(after) and need not in {x.split("@")[0] for x in _legs(r)}:
        _close_out(r, float(after["Close"].iloc[-1]), f"day-1 close (no {need})", sig["date"])
    if r["status"] == "closed":
        r["exit_date"] = sig["date"]
    if len(after):
        _mark(r, float(after["Close"].iloc[-1]), float(after["High"].max()))
    return r


def step_day(r: dict, d: str, o: float, h: float, l: float, c: float, ema: float | None, cfg: dict) -> None:
    """Apply one later daily bar to an open row."""
    if r["status"] != "open":
        return
    stop, be = _stop(r), _at_be(r)                      # stop as it stood at the open
    r["days_held"] = int(r.get("days_held") or 0) + 1
    if o <= stop:
        _close_out(r, o, "stop (BE, gap)" if be else "stop (gap)", d)
    elif l <= stop:
        _close_out(r, stop, "stop (BE)" if be else "stop", d)
    else:
        for label, px, frac in _partial_targets(r, cfg):
            if o >= px:
                _sell(r, frac, o, label, d)
            elif h >= px:
                _sell(r, frac, px, label, d)
            else:
                continue
            _after_fill(r, label, cfg)                   # daily bars: a new breakeven stop counts from tomorrow
        if r["status"] == "open" and float(r["remaining"]) > 1e-9:
            if _partial_taken(r) and ema is not None and c < ema:
                _close_out(r, c, f"close < EMA{cfg['swing']['trail_ema']}", d)
            elif r["days_held"] >= cfg["swing"]["max_days"]:
                _close_out(r, c, "time", d)
    r["last_checked"] = d
    _mark(r, c, h)


def advance(r: dict, daily, cfg: dict, through: dt.date) -> None:
    """Feed every daily bar after last_checked up to `through` (catches up after missed evenings)."""
    if r.get("status") != "open" or daily is None or getattr(daily, "empty", True):
        return
    d = daily.dropna(subset=["Close"]).copy()
    idx = d.index.tz_convert(ET) if getattr(d.index, "tz", None) is not None else d.index
    d.index = [x.date() for x in idx]
    ema = d["Close"].ewm(span=cfg["swing"]["trail_ema"], adjust=False).mean()
    last = dt.date.fromisoformat(str(r["last_checked"])[:10])
    for day in d.index:
        if last < day <= through:
            b = d.loc[day]
            step_day(r, day.isoformat(), float(b["Open"]), float(b["High"]), float(b["Low"]), float(b["Close"]),
                     float(ema.loc[day]), cfg)
            if r["status"] != "open":
                break


# ----------------------------------------------------------------------------- daily sync
def sync(day: dt.date, fetch_minutes_for_day, fetch_daily, cfg: dict | None = None,
         signals_dir: str = TJ.SIGNALS_DIR, path: str = SWING_CSV) -> dict:
    """Open rows for every alert since swing.start_date that has none yet (back-fill), then advance all open
    rows through `day`. fetch_minutes_for_day(tickers, date) / fetch_daily(tickers) -> {ticker: DataFrame}.
    Returns {"new": [...], "events": [...], "open": n}."""
    cfg = cfg or TP.load_config()
    sc = cfg["swing"]
    start = sc.get("start_date") or "0000"
    retry_from = (day - dt.timedelta(days=28)).isoformat()          # Yahoo keeps 1-minute bars ~30 days
    rows = [r for r in read_rows(path) if not (r.get("status") == "skip" and r.get("date", "") >= retry_from)]
    have = {(r["date"], r["ticker"], r["variant"]) for r in rows}
    names = [v["id"] for v in variants(cfg)]
    new = []
    for f in sorted(glob.glob(os.path.join(signals_dir, "*.jsonl"))):
        d = os.path.basename(f)[:10]
        if d < start or d > day.isoformat():
            continue
        todo = [(s, v) for s in TJ.load_signals(dt.date.fromisoformat(d), signals_dir) for v in names
                if (d, s["ticker"], v) not in have]
        if not todo:
            continue
        mins = fetch_minutes_for_day(sorted({s["ticker"] for s, _ in todo}), dt.date.fromisoformat(d))
        for s, v in todo:
            r = open_trade(s, mins.get(s["ticker"]), cfg, v)
            rows.append(r)
            new.append(r)
    key = lambda r: (r["date"], r["ticker"], r["variant"])
    before = {key(r): (r.get("status"), r.get("legs")) for r in rows}
    open_rows = [r for r in rows if r.get("status") == "open" and r["variant"] in names]   # retired ids stay frozen
    if open_rows:
        daily = fetch_daily(sorted({r["ticker"] for r in open_rows}))
        for r in open_rows:
            advance(r, daily.get(r["ticker"]), cfg, day)
    new_keys = {key(r) for r in new}
    events = [r for r in rows if key(r) not in new_keys and before[key(r)] != (r.get("status"), r.get("legs"))]
    for r in new + events:
        r["variant_name"] = variant_name(r, cfg)                   # display letter for the Telegram summary
    write_rows(rows, path)
    return {"new": new, "events": events, "open": sum(1 for r in rows if r.get("status") == "open")}


# ----------------------------------------------------------------------------- comparison
def _block(vals):
    if not vals:
        return {"n": 0}
    return {"n": len(vals), "win": sum(v > 0 for v in vals) / len(vals), "avg": sum(vals) / len(vals),
            "total": sum(vals)}


def compare(path: str = SWING_CSV, trades_csv: str = TJ.TRADES_CSV, cfg: dict | None = None) -> dict:
    """Every variant and the intraday plan, on the same alerts (those that have a row for every variant)."""
    cfg = cfg or TP.load_config()
    names = [v["id"] for v in variants(cfg)]
    rows = [r for r in read_rows(path) if r.get("status") in ("open", "closed")]
    by = {}
    for r in rows:
        by.setdefault((r["date"], r["ticker"]), {})[r["variant"]] = r
    keys = {k for k, vs in by.items() if all(n in vs for n in names)}
    out = {"variants": {}, "since": min((k[0] for k in keys), default=None), "alerts": len(keys)}
    for v in variants(cfg):
        rs = [by[k][v["id"]] for k in keys]
        closed = [r for r in rs if r["status"] == "closed"]
        opened = [r for r in rs if r["status"] == "open"]
        out["variants"][v["name"]] = {
            "label": v.get("label", v["name"]),
            "closed": _block([float(r["result_r"]) for r in closed]),
            "open": {"n": len(opened), "open_r": sum(_num(r.get("open_r")) or 0 for r in opened)},
            "all_marked": _block([float(r["result_r"]) if r["status"] == "closed" else (_num(r.get("open_r")) or 0)
                                  for r in rs])}
    intra = [r for r in TJ._read_trades(trades_csv) if (r.get("date"), r.get("ticker")) in keys
             and _num(r.get("result_r")) is not None]
    out["intraday_same"] = _block([float(r["result_r"]) for r in intra])
    return out


# ----------------------------------------------------------------------------- data (Yahoo, raw prices)
def yahoo_minutes_for_day(tickers: list[str], day: dt.date) -> dict:
    import yf_utils
    return yf_utils.download(tickers, start=day.isoformat(), end=(day + dt.timedelta(days=1)).isoformat(),
                             interval="1m", prepost=False)


def yahoo_daily(tickers: list[str]) -> dict:
    import yf_utils
    return yf_utils.download(tickers, period="6mo", interval="1d")
