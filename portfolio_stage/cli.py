"""
python -m portfolio_stage run                         analyse every holding -> output/YYYY-MM-DD/
python -m portfolio_stage momentum                    whole-market momentum scan only (momentum.md)
python -m portfolio_stage bootstrap dime_values.csv   first time only: OPENING rows from Dime values
python -m portfolio_stage ingest slips/               read Dime slips -> append to portfolio/trades.csv
python -m portfolio_stage reconcile dime_values.csv   compare ledger value vs the Dime app (>2% -> alert)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from zoneinfo import ZoneInfo

from . import accumulate as AC
from . import analysis as A
from . import data as D
from . import insider_sig as IS
from . import fin_history as FH
from . import ledger as L
from .config import load_config, load_dotenv

ET = ZoneInfo("America/New_York")


def _now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def is_trading_day(d: dt.date) -> bool:
    try:
        from run_cycle import NYSE_HOLIDAYS             # same holiday list as the scanner
    except Exception:
        NYSE_HOLIDAYS = set()
    return d.weekday() < 5 and d.isoformat() not in NYSE_HOLIDAYS


def market_close(d: dt.date) -> dt.time:
    try:
        from run_cycle import market_close as mc                    # 13:00 on NYSE early-close days
        return mc(d)
    except Exception:
        return dt.time(16, 0)


def expected_session(now_et: dt.datetime) -> dt.date | None:
    """The latest closed session whose daily bar should exist: today after the close (16:00 ET, 13:00 on early-close
    days) on a trading day; the previous trading day before 09:30 or on a non-trading day. None while open."""
    d = now_et.date()
    if is_trading_day(d):
        if now_et.time() >= market_close(d):
            return d
        if now_et.time() >= dt.time(9, 30):
            return None
    d -= dt.timedelta(days=1)
    while not is_trading_day(d):
        d -= dt.timedelta(days=1)
    return d


def _last_bar_date(df) -> dt.date | None:
    if df is None or not len(df):
        return None
    return df.dropna(subset=["Close"]).index[-1].date()


def last_bar_complete(now_et: dt.datetime, data_through: dt.date | None = None) -> bool:
    """True when the latest bar in the data belongs to a session that has closed: any time after 16:00 ET or on a
    non-trading day, and before 16:00 on a trading day only if the data has no bar for today yet (pre-market run
    -> yesterday's bar is final). A bar dated today before 16:00 is still forming -> False."""
    if not is_trading_day(now_et.date()) or now_et.time() >= market_close(now_et.date()):
        return True
    return data_through is not None and data_through < now_et.date()


def _last_completed_close(df, now_et: dt.datetime) -> tuple[float, dt.date]:
    """Latest *finished* daily close (ignores today's bar while the market is still open)."""
    last = df.index[-1].date()
    if last == now_et.date() and now_et.time() < market_close(last) and len(df) > 1:
        return float(df["Close"].iloc[-2]), df.index[-2].date()
    return float(df["Close"].iloc[-1]), last


# ============================================================================ bootstrap
def cmd_bootstrap(args, cfg) -> int:
    values = L.read_values_csv(args.values_csv)
    if not values:
        print(f"ไม่พบข้อมูลใน {args.values_csv} (ต้องมีคอลัมน์ ticker, value_usd)")
        return 1
    trades = L.read_trades(cfg["paths"]["trades"])
    opened = set(L.opening_datetimes(trades))
    todo = {t: v for t, v in values.items() if t not in opened}
    if not todo:
        print("ทุก ticker มีรายการ OPENING แล้ว — bootstrap ทำได้ครั้งเดียว (trades.csv แก้ย้อนหลังไม่ได้)")
        return 0
    now = _now_et()
    prices, missing = D.fetch_daily(list(todo), cfg, now.date(), refresh=args.refresh)
    rows, report = [], []
    for t, v in todo.items():
        df = prices.get(D.to_yahoo(t))
        if df is None:
            report.append(f"  ✗ {t:<6} ${v:>12,.2f}  ข้าม — {missing.get(D.to_yahoo(t), 'no data')}")
            continue
        px, d = _last_completed_close(df, now)
        shares = v / px
        rows.append({"datetime": dt.datetime.combine(d, dt.time(16, 0), ET).isoformat(timespec="seconds"),
                     "ticker": t, "side": "OPENING", "shares": round(shares, 6), "price": px, "fee": 0,
                     "source_file": os.path.basename(args.values_csv)})
        report.append(f"  ✓ {t:<6} ${v:>12,.2f} ÷ ${px:,.2f} (close {d}) = {shares:,.6f} sh")
    written = L.append_trades(cfg["paths"]["trades"], rows)
    new_meta = L.ensure_meta(cfg["paths"]["meta"], [r["ticker"] for r in rows])
    print("\n".join(report))
    print(f"\nบันทึก OPENING {len(written)} รายการ → {cfg['paths']['trades']}")
    if len(written) < len(todo):
        print(f"ดึงราคาไม่ได้ {len(todo) - len(written)} ตัว — แก้ ticker ใน {args.values_csv} แล้วรัน bootstrap ซ้ำได้ "
              "(ตัวที่บันทึกแล้วจะไม่ถูกซ้ำ)")
    if new_meta:
        print(f"เพิ่ม {len(new_meta)} ticker ใน {cfg['paths']['meta']} — กรอกคอลัมน์ group และ quality ด้วย")
    print("หมายเหตุ: ต้นทุนของรายการ OPENING = ราคาปิดวันนั้น (Dime ไม่ให้ต้นทุนจริง) กำไร/ขาดทุนจึงนับจากวันนี้")
    return 0


# ============================================================================ ingest
def cmd_ingest(args, cfg) -> int:
    from . import slips as S
    if not os.path.isdir(args.folder):
        print(f"ไม่พบโฟลเดอร์ {args.folder}")
        return 1
    s = S.ingest(args.folder, cfg, dry_run=args.dry_run)
    S.print_summary(s, args.dry_run)
    return 0


# ============================================================================ reconcile
def cmd_reconcile(args, cfg) -> int:
    app = L.read_values_csv(args.values_csv)
    pos = L.holdings(L.read_trades(cfg["paths"]["trades"]))
    now = _now_et()
    tickers = sorted(set(app) | set(pos))
    prices, missing = D.fetch_daily(tickers, cfg, now.date(), refresh=args.refresh)
    tol = cfg["reconcile"]["tolerance_pct"]
    lines, flagged = [], 0
    for t in tickers:
        df = prices.get(D.to_yahoo(t))
        px = float(df["Close"].iloc[-1]) if df is not None else None
        sh = pos[t].shares if t in pos else 0.0
        calc = sh * px if px is not None else None
        appv = app.get(t)
        if px is None:
            status, diff = f"⚠️ no price ({missing.get(D.to_yahoo(t), '')})", None
        elif appv is None:
            status, diff = "⚠️ in trades.csv but not in the app (sold without a SELL slip?)", None
        elif sh <= L.EPS:
            status, diff = "⚠️ in the app but not in trades.csv (missing BUY slip?)", None
        else:
            diff = (calc - appv) / appv * 100
            status = "✅" if abs(diff) <= tol else (
                "⚠️ off by more than {:g}% — ".format(tol) + ("app is higher: missing BUY slip / stock dividend / split?"
                                                          if diff < 0 else "app is lower: missing SELL slip / reverse split?"))
        flagged += status != "✅"
        lines.append((t, sh, px, calc, appv, diff, status))
    out_dir = os.path.join(cfg["paths"]["output"], now.date().isoformat())
    os.makedirs(out_dir, exist_ok=True)
    md = [f"# Reconcile — {now:%Y-%m-%d %H:%M} ET", "",
          f"Shares from trades.csv × latest Yahoo price vs values in {os.path.basename(args.values_csv)} "
          f"(tolerance ±{tol:g}%)", "", "| Ticker | Shares | Price | Calculated | In app | Diff | Status |",
          "|---|---:|---:|---:|---:|---:|---|"]
    for t, sh, px, calc, appv, diff, status in lines:
        f = lambda x, d=2: "—" if x is None else f"${x:,.{d}f}"
        md.append(f"| {t} | {sh:,.6f} | {f(px)} | {f(calc)} | {f(appv)} | "
                  f"{'—' if diff is None else f'{diff:+.2f}%'} | {status} |")
    md += ["", "Yahoo's price and the time you copied the app values can differ slightly — copy values after the close."]
    path = os.path.join(out_dir, "reconcile.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(md) + "\n")
    print("\n".join(md[4:]))
    print(f"\n{'ตรงกันทุกตัว' if not flagged else f'ต้องตรวจ {flagged} ตัว'} · บันทึกที่ {path}")
    return 0


# ============================================================================ run
def cmd_run(args, cfg) -> int:
    from . import fundamentals as F
    from . import quality as Q
    from . import report as R
    from . import swing as SW
    from . import universe as U
    from . import validate as V
    now = _now_et()
    as_of = now.date()
    trades = L.read_trades(cfg["paths"]["trades"])
    if not trades:
        print(f"ยังไม่มี {cfg['paths']['trades']} — รัน: python -m portfolio_stage bootstrap dime_values.csv")
        return 1
    cost_basis = L.read_cost_basis(cfg["paths"]["cost_basis"])          # real Dime cost replaces the
    trades = L.apply_cost_basis(trades, cost_basis)                       # 28 Oct snapshot price
    pos = L.holdings(trades)
    held = {t: p for t, p in pos.items() if p.shares > L.EPS}
    L.ensure_meta(cfg["paths"]["meta"], list(held))
    if L.ensure_cost_basis(cfg["paths"]["cost_basis"], list(held)):
        print(f"เพิ่มหุ้นใน {cfg['paths']['cost_basis']} — กรอกต้นทุนเฉลี่ยจริงต่อหุ้น (USD) จาก Dime ในคอลัมน์ avg_cost")
    no_cost = sorted(t for t in held if t not in cost_basis)
    meta = L.read_meta(cfg["paths"]["meta"])
    bench = cfg["benchmark"]
    prices, missing = D.fetch_daily(list(held) + [bench], cfg, as_of, refresh=args.refresh)
    expected = expected_session(now)
    stale_reason = None
    for attempt in range(cfg["data"]["stale_retries"] + 1):         # Yahoo sometimes posts the daily bar late
        got = _last_bar_date(prices.get(bench))
        if got is None or expected is None or got >= expected:
            break
        if attempt == cfg["data"]["stale_retries"]:
            stale_reason = (f"Yahoo has no {expected} bar yet (latest {got}) — prices are from the previous session")
            break
        wait = cfg["data"]["stale_wait_seconds"]
        print(f"⏳ Yahoo ยังไม่มีแท่งวันที่ {expected} (ล่าสุด {got}) — รอ {wait} วินาทีแล้วดึงใหม่ "
              f"({attempt + 1}/{cfg['data']['stale_retries']})")
        __import__("time").sleep(wait)
        prices, missing = D.fetch_daily(list(held) + [bench], cfg, as_of, refresh=True)
    patched: list[str] = []
    if stale_reason:                                                # Yahoo's quote has the closed session already
        bq, bq_err = D.fetch_quotes(list(held) + [bench], extra_fields="regularMarketOpen,regularMarketDayHigh,"
                                                                        "regularMarketDayLow,regularMarketVolume")
        for t in list(held) + [bench]:
            ysym = D.to_yahoo(t)
            new_df = D.bar_from_quote(prices.get(ysym), bq.get(ysym), expected)
            if new_df is not None:
                prices[ysym] = new_df
                patched.append(t)
        if bench in patched:
            stale_reason = None
            print(f"🩹 ใช้ราคาปิดจาก quote ของ Yahoo แทนแท่งรายวันที่ยังไม่มา: {len(patched)} ตัว ({expected})")
    spy = prices.get(bench)
    fri = A.last_complete_friday(now)
    spy_w = A.weekly_closes(spy["Close"], fri) if spy is not None else None
    quotes, q_err = D.fetch_quotes(list(held))
    etf_q = set(cfg["etf_qualities"])
    rsc = cfg["rs_score"]
    bar_complete = last_bar_complete(now, _last_bar_date(spy)) and stale_reason is None
    ures = None
    if getattr(args, "no_universe", False) or not cfg["universe"]["enabled"]:
        rank_why = "universe scan skipped (--no-universe)"
    else:
        print("สแกนหุ้นทั้งตลาดหาโมเมนตัม (ใช้เวลาสักครู่)…")
        ures = U.scan(cfg, as_of, now, bar_complete, refresh=args.refresh)
        rank_why = f"universe scan failed: {ures['error']}" if ures["error"] else None

    rows, rel_ret, sector_by_ticker = {}, {}, {}
    q_state_path = os.path.join(cfg["paths"]["cache"], "quality_state.json")
    q_state = D.cache_json(q_state_path) or {}                     # quarters seen, 🏗 streaks, suggested tiers
    fh_dir = os.path.join(cfg["paths"]["cache"], "fin_history")     # tools/webull_fin_fetch.py writes here
    from . import details as DT
    from . import rdcf as RD
    from . import sectors as SC
    weekly_mode = ((cfg.get("entry") or {}).get("mode") or "daily") == "weekly"
    last_buy = {}                                      # ticker → date of the latest BUY (ET date from trades.csv)
    for tr in trades:
        if (tr.get("side") or "").upper() == "BUY" and tr.get("ticker"):
            d = (tr.get("datetime") or "")[:10]
            last_buy[tr["ticker"]] = max(d, last_buy.get(tr["ticker"], ""))
    for t, p in held.items():
        yt = D.to_yahoo(t)
        m = meta.get(t, {})
        tier = m.get("quality") or None                    # letter A/B/C/EC/ET from meta.csv
        r = {"shares": round(p.shares, 6), "avg_cost": A.r2(p.avg_cost, 4),
             "cost_source": "dime" if t in cost_basis else "opening snapshot", "group": m.get("group") or None,
             "role": AC.role_from_tier(tier),           # tier-only (18 Dec): A core / B·EC div / C·ET out — meta role unused
             "tier": tier, "levels": {k: None for k in R.LEVEL_KEYS},
             "quality": None, **{k: None for k in SW.FIELDS}, "ret_rank_top_pct": None,
             "valuation": None, "pe": None, "forward_pe": None, "ps": None,
             "quality_pct": None, "profile": None, "margins": None, "insider": None, "insider_sig": None, "financials": None,
             "accumulate": None, "add_gate": None, "daily_entry": None, "macd_w": None,
             "null_reasons": {}}
        nr = r["null_reasons"]
        df = prices.get(yt)
        if df is None:
            nr["all"] = missing.get(yt, "no price data")
            rows[t] = r
            continue
        lv = A.levels(df, cfg)
        px = A.round_px(lv["p"])                            # = last close in ohlc.json
        n = len(df)
        r["history_days"] = n
        r["history_label"] = f"history {n}d" if n < 200 else None
        lag = int(__import__("numpy").busday_count(df.index[-1].date(), as_of))
        if lag > cfg["data"]["stale_days"]:
            r["stale"] = f"แท่งล่าสุด {df.index[-1].date()} (เก่า {lag} วันทำการ)"
        w = A.weekly_closes(df["Close"], fri)
        st = A.compute_stage(w, cfg)
        rs, rs_note = A.mansfield_rs(w, spy_w, cfg) if spy_w is not None else (None, f"benchmark {bench} missing")
        days = A.stage_days(df.index, st["stage_start"])
        r3, r3n = A.ret_vs(df["Close"], spy["Close"], cfg["rs"]["ret_3m_days"]) if spy is not None else (None, "no SPY")
        r6, r6n = A.ret_vs(df["Close"], spy["Close"], cfg["rs"]["ret_6m_days"]) if spy is not None else (None, "no SPY")
        rel_ret[t] = A.weighted_rel_return(df["Close"], spy["Close"], rsc["windows_days"], rsc["weights"]) \
            if spy is not None else None
        tt = A.minervini(df, rs, cfg)
        acc, acc_why = AC.evaluate(df, fri, st["stage"], cfg)
        r["accumulate"] = acc if acc.get("state") else None
        if acc_why:
            nr["accumulate"] = acc_why
        r["macd_w"], mw_why = AC.weekly_macd(df, fri, cfg)          # information only (not part of add_gate)
        if mw_why:
            nr["macd_w"] = mw_why
        pc = D.prev_close(df, as_of)
        day_chg = None
        if df.index[-1].date() == as_of and pc:          # session started: the gap is today's open vs prior close
            o = A._f(df["Open"].iloc[-1])
            gap, live_err = ((o / pc - 1) * 100 if o else None), (None if o else "no open price")
            r["gap_basis"] = "open"
            day_chg = (float(df["Close"].iloc[-1]) / pc - 1) * 100
        else:                                             # before the open: latest pre-market trade
            live, live_err = D.latest_trade_today(quotes.get(yt), as_of) if not q_err else (None, q_err)
            gap = (live / pc - 1) * 100 if live and pc else None
            r["gap_basis"] = "pre-market"
        r["day_change_pct"] = A.r2(day_chg)
        sw, sw_why = SW.compute(SW.closed_bars(df, now, bar_complete))
        if sw.get("gaps_open"):                      # intraday price may already be back inside a gap -> filling
            sw["gaps_open"] = [g for g in sw["gaps_open"] if g["top"] < px]
        r.update(sw)
        nr.update(sw_why)
        r["ret_rank_top_pct"] = SW.top_pct(SW.momentum_score(sw), ures["scores"]) if ures else None
        if r["ret_rank_top_pct"] is None:
            if not ures or ures["error"] or not ures["scores"]:
                nr["ret_rank_top_pct"] = rank_why if not ures or ures["error"] else "universe scan returned no stocks"
            else:
                nr["ret_rank_top_pct"] = "needs ret_1m, ret_3m and ret_6m — " + (
                    sw_why.get("ret_6m") or sw_why.get("ret_3m") or sw_why.get("ret_1m") or "missing")
        r["add_gate"] = AC.add_gate(None if st["stage"] is None else int(st["stage"]), r["accumulate"])
        week_dec = _week_decision(df, fri, st, cfg) if weekly_mode else None
        if r["add_gate"]["allowed"]:                  # allowed, but stretched far above support -> wait for a pullback
            r["add_gate"]["extended"] = (week_dec or {}).get("extended") if weekly_mode else \
                AC.extension(px, r.get("ema21"), lv["atr"], st["sma10w"], cfg)
        if weekly_mode:                               # แบบผสม: the whole add decision is as of the last week's close
            r["add_gate"]["week_end"] = (week_dec or {}).get("week_end")
        wl = A.weekly_levels(df, cfg)
        r["weekly_levels"] = None if wl is None else {
            "support": _zone(wl["support"]), "resistance": _zone(wl["resistance"]), "near": wl["near"],
            "in_zone": wl["in_zone"], "dist_pct": A.r2(wl.get("dist_pct"), 1), "stop": A.r2(wl.get("stop"), 4),
            "risk_pct": A.r2(wl.get("risk_pct"), 1), "atr_w": A.r2(wl["atr_w"], 4)}
        if wl is None:
            nr["weekly_levels"] = "weekly history too short"
        r["p"] = px                                   # daily_entry needs it for the room to weekly resistance
        if weekly_mode:                               # แบบผสม: weekly limit, good Mon–Fri (entry.mode: weekly)
            nxt = df[df.index.date > fri]
            low_since = float(nxt["Low"].min()) if len(nxt) and nxt["Low"].notna().any() else None
            b = last_buy.get(t)
            bought = b if b and b >= (fri + dt.timedelta(days=3)).isoformat() else None
            r["daily_entry"] = AC.weekly_entry(r, AC.weekly_plan(week_dec, r["add_gate"]), low_since, bought)
        else:
            r["daily_entry"] = AC.daily_entry(r, r["add_gate"],
                                              (cfg["levels"].get("weekly") or {}).get("min_room_r", 1.0))
        sup, res = lv["supports"], lv["resistances"]
        sz, rz = lv["support_zones"], lv["resistance_zones"]
        r["levels"] = {"S1": A.r2(sup[0]) if sup else None, "S2": A.r2(sup[1]) if len(sup) > 1 else None,
                       "R1": A.r2(res[0]) if res else None, "TP1": A.r2(lv["target"])}
        r["level_zones"] = {**{k: _zone(z) for k, z in (("S1", sz[0] if sz else None),       # S1/S2/R1 above are
                                                      ("S2", sz[1] if len(sz) > 1 else None),  # these zones' mids
                                                      ("R1", rz[0] if rz else None))},
                            "in_zone": lv["in_zone"]}
        for k, why in (("S1", "no support level below price"), ("S2", "only one support level below price"),
                       ("R1", "no resistance above price (at/near highs)"), ("TP1", lv["_reasons"].get("target"))):
            if r["levels"][k] is None:
                nr[f"levels.{k}"] = why or "not available"
        r.update({
            "p": px, "value": A.r2(p.shares * px), "hi": A.r2(lv["hi"], 4), "lo": A.r2(lv["lo"], 4),
            "m50": A.r2(lv["m50"], 4), "m200": A.r2(lv["m200"], 4), "rsi": A.r2(lv["rsi"], 1),
            "atr": A.r2(lv["atr"], 4), "stage": None if st["stage"] is None else int(st["stage"]),
            "below_sma30w_weeks": st.get("below_sma30w_weeks"),
            "stage_days": days,
            "stage_since_data_start": st.get("since_data_start"), "stage_pending": st.get("pending"),
            "slope": A.r2(st["slope"]), "sma10w": A.r2(st["sma10w"], 4), "sma30w": A.r2(st["sma30w"], 4),
            "flag": A.stage_flag(st, px, rs, days, cfg), "trend_label": A.trend_label(px, st["sma10w"], st["sma30w"]),
            "tt_score": tt["tt_score"], "tt_available": tt["tt_available"], "tt_checks": tt["tt_checks"],
            "rs_mansfield": A.r2(rs, 4), "ret3m_vs_spy": A.r2(r3), "ret6m_vs_spy": A.r2(r6),
            "support": A.r2(lv["support"], 4), "resistance": A.r2(lv["resistance"], 4), "stop": A.r2(lv["stop"], 4),
            "stop_basis": lv["stop_basis"],
            "target": A.r2(lv["target"], 4), "target_basis": lv["target_basis"], "rr": A.r2(lv["rr"]),
            "gap_pct": A.r2(gap), "unrealized_pct": A.r2((px / p.avg_cost - 1) * 100) if p.avg_cost else None,
        })
        nr.update(lv["_reasons"])
        AC.entry_plan(r, cfg)                     # ไม่ไล่ราคา: buy at a support (limit), hide the buy when price ran
        try:                                      # last bar's low for the no-chase fill check (popped before output)
            r["_nc"] = {"low": float(df["Low"].iloc[-1])}
        except Exception:
            r["_nc"] = {}
        r["sell_at"] = AC.sell_plan(r, cfg)       # where a sell (ก/ค/tier C trim) should be placed — into a bounce
        if st["stage"] is None:
            nr["stage"] = st["reason"]
        if rs is None or rs_note:
            nr["rs_mansfield"] = rs_note
        if r3 is None:
            nr["ret3m_vs_spy"] = r3n
        if r6 is None:
            nr["ret6m_vs_spy"] = r6n
        if rel_ret[t] is None:
            nr["rs_score"] = "no SPY data" if spy is None else f"needs > {rsc['windows_days'][0]} days of history"
        if gap is None:
            nr["gap_pct"] = live_err or "no previous close"

        fkeys = ("earnings_date", "mcap", "rev_growth", "ni", "fcf", "shares_chg")
        fu = None
        vkeys = ("valuation", "pe", "forward_pe", "ps", "quality_pct", "profile", "margins", "insider", "financials")
        if args.no_fundamentals:
            for k in fkeys + ("quality",) + vkeys:
                nr[k] = "skipped (--no-fundamentals)"
        elif tier in etf_q:
            for k in fkeys + ("quality",) + vkeys:
                nr[k] = f"ETF (tier {tier}) — no company fundamentals"
            nr["rdcf"] = f"ETF (tier {tier}) — no company cash flows"
        else:
            e = F.earnings(yt, cfg, as_of)
            r.update(earnings_date=e["earnings_date"], earnings_soon=e["earnings_soon"])
            if e["reason"]:
                nr["earnings_date"] = e["reason"]
            fu = F.fundamentals(yt, cfg)
            r.update({k: fu.get(k) for k in ("mcap", "rev_growth", "rev_growth_q_yoy", "ni", "fcf", "shares_chg")})
            nr.update({k: v for k, v in fu.get("reasons", {}).items() if r.get(k) is None})
            an = F.analyst(yt, cfg, as_of)
            up = A.r2((an["target_mean"] / px - 1) * 100) if an.get("target_mean") and px else None
            label, lwhy = F.value_label(up, an.get("analysts"), cfg)
            r["valuation"] = {"target_mean": A.r2(an.get("target_mean")), "target_low": A.r2(an.get("target_low")),
                              "target_high": A.r2(an.get("target_high")),
                              "analysts": int(an["analysts"]) if an.get("analysts") else None,
                              "recommendation": an.get("recommendation"), "upside_pct": up, "label": label}
            if lwhy:
                nr["valuation.label"] = lwhy if not an.get("error") else f"Yahoo info failed: {an['error']}"
            r.update(pe=A.r2(an.get("pe"), 1), forward_pe=A.r2(an.get("forward_pe"), 1), ps=A.r2(an.get("ps"), 1))
            for k in ("pe", "forward_pe", "ps"):
                if r[k] is None:
                    nr[k] = {"pe": "no trailing P/E (loss-making or not provided)", "forward_pe": "no forward P/E",
                             "ps": "no price/sales from Yahoo"}[k]
            det = DT.details(yt, cfg, as_of)               # detail page: profile, margins, statements, insider
            r.update(profile=det["profile"], margins=det["margins"], financials=det["financials"],
                     insider=det["insider"])
            r["insider_sig"] = IS.signal(det["insider"], as_of, cfg)      # 👔 information only
            if det.get("errors"):
                nr["details"] = "; ".join(f"{k}: {v}" for k, v in det["errors"].items())[:300]
            q1, _ = Q.scores(fu, cfg)                      # v1, kept one month for comparison
            r["quality_v1"] = {"scores": q1, "pct": Q.pct_of(q1)}
            stored = (q_state.get("quarters") or {}).get(t)
            fin = det["financials"] or {}
            try:                                           # older quarters from Webull (never breaks the run)
                wq, r["fin_history"] = FH.history(t, Q.periods(fin.get("quarterly")), cfg, fh_dir,
                                                  Q.periods(fin.get("annual")))
            except Exception as e:  # noqa: BLE001
                wq, r["fin_history"] = {}, None
                nr["fin_history"] = f"{type(e).__name__}: {e}"[:200]
            qs, qwhy, qx = Q.v2(fu, det["financials"], det["profile"], cfg,
                                FH.combine(stored, wq) if wq else stored)
            qx["_quarters"] = Q.merge_history(stored, det["financials"])   # state keeps Yahoo's quarters only
            nr.update({f"quality.{k}": v for k, v in qwhy.items()})
            if all(v is not None for v in qs.values()):
                r["quality"] = qs
            else:                 # quality is all 5 numbers or null — partial scores kept separately
                r["quality_partial"] = qs
                nr["quality"] = "incomplete: " + ", ".join(k for k, v in qs.items() if v is None)
            r["quality_pct"] = Q.pct_of(qs)
            if r["quality_pct"] is None:
                nr["quality_pct"] = "needs all four business scores"
            r.update({k: v for k, v in qx.items() if not k.startswith("_")})
            r["tier_suggested"], r["tier_suggested_why"] = Q.suggest_tier(
                r["quality_pct"], qx["_cash_margin_pct"], qx["_rev_growth"], qx["cyclical_rev"], qx["lender"], cfg,
                qx.get("cyclical_why"))
            if r["tier_suggested"] is None:
                nr["tier_suggested"] = "needs quality_pct"
            r.update(Q.update_state(q_state, t, qx, r["tier_suggested"], tier, cfg))
            pc, fc = (fu or {}).get("currency") or "USD", (fu or {}).get("financial_currency") or "USD"
            r["rdcf"], why = RD.reverse_dcf(det["financials"], px, r.get("mcap"), tier, cfg, r.get("rev_growth_q_yoy"),
                                            fx=RD.fx_rate(pc, fc), fin_ccy=fc)
            if why:
                nr["rdcf"] = why
            sector_by_ticker[t] = SC.sector_of(det["profile"], tier, cfg)
        # ---- this week's earnings & big news
        r["events"] = {"earnings": [], "news": [], "move_1w": None, "errors": []}
        ev = r["events"]
        if len(df) > 5:
            ev["move_1w"] = A.r2((px / float(df["Close"].iloc[-6]) - 1) * 100)
        skip_etf = tier in etf_q and not cfg["events"]["include_etfs"]
        if not args.no_fundamentals and not skip_etf:
            from . import events as EV
            ev["earnings"], e_err = EV.earnings_events(yt, cfg, as_of)
            if not ev["earnings"] and r.get("earnings_date"):           # fall back to the calendar date
                d = dt.date.fromisoformat(r["earnings_date"])
                lo, hi = EV.week_window(as_of, cfg["events"]["earnings_ahead_days"])
                if lo <= d <= hi:
                    ev["earnings"] = [{"date": r["earnings_date"], "when": "", "eps_est": None, "eps_actual": None,
                                       "surprise_pct": None, "reported": d < as_of}]
            name = (fu or {}).get("name")
            ev["news"], n_err = EV.big_news(yt, name, cfg, as_of)
            ev["errors"] = [e for e in (e_err if not ev["earnings"] else None, n_err) if e]
            if (cfg.get("estimates") or {}).get("enabled", True):          # 📈 information only (INV-20)
                from . import estimates as ES
                try:
                    r["est_sig"] = ES.signal(EV.earnings_rows(yt, cfg, as_of)["rows"], ES.fetch(yt, cfg, as_of),
                                             as_of, cfg)
                    if r["est_sig"] is None:
                        nr["est_sig"] = "Yahoo has no earnings history or EPS trend for this stock"
                except Exception as e:  # noqa: BLE001
                    r["est_sig"] = None
                    nr["est_sig"] = f"{type(e).__name__}: {e}"[:200]
        rows[t] = r

    if q_state:
        D.save_json(q_state_path, q_state)
    scores = A.percentile_scores(rel_ret)
    for t, r in rows.items():
        r["rs_score"] = scores.get(t)
        nr = r["null_reasons"]
        for k in R.KEYS:                          # any remaining null gets a reason
            if k in ("levels", "quality", "earnings_soon", "gaps_open", "first_retest", "valuation", "profile", "margins",
                     "insider", "insider_sig", "est_sig", "financials", "accumulate", "add_gate", "daily_entry", "macd_w", "rdcf",
                     "quality_v1", "growth_capex", "growth_trend", "fcf_per_share", "debt", "quality_notes", "tier_suggested",
                     "tier_mismatch", "lender", "cyclical_rev", "cyclical_why", "consistency_basis", "fin_history") or "all" in nr:
                continue
            if r.get(k) is None and k not in nr:
                n = r.get("history_days") or 0
                nr[k] = f"not computable with {n} days of history" if n < 252 else "not available"

    total = sum(r.get("value") or 0 for r in rows.values())
    for r in rows.values():
        r["weight_pct"] = A.r2(r["value"] / total * 100) if r.get("value") and total else None

    spy_gap = None
    if spy is not None and len(spy) > 1 and spy.index[-1].date() == as_of:
        spy_gap = A.r2((float(spy["Open"].iloc[-1]) / float(spy["Close"].iloc[-2]) - 1) * 100)
    alerts = build_alerts(rows, held, meta, missing, cfg, R.previous_run(cfg["paths"]["output"], as_of.isoformat()),
                          as_of, spy_gap)
    out_dir = os.path.join(cfg["paths"]["output"], as_of.isoformat())
    miss_reasons = {t: missing[D.to_yahoo(t)] for t in held if D.to_yahoo(t) in missing}
    if bench in missing:
        miss_reasons[bench] = missing[bench]
    meta_out = {"as_of": as_of.isoformat(),
                "spy_price": A.round_px(spy["Close"].iloc[-1]) if spy is not None else None,
                "missing_tickers": sorted(miss_reasons),
                "missing_reasons": miss_reasons,
                "generated_at_et": now.isoformat(timespec="seconds"),
                "weekly_bars_through": fri.isoformat(), "benchmark": bench,
                "total_value": A.r2(total), "positions": len(rows)}
    if q_err:
        meta_out["quote_error"] = q_err
    meta_out["cost_basis"] = {"from_dime": len(held) - len(no_cost), "snapshot_only": no_cost,
                              "note": "avg_cost = real Dime cost when set in portfolio/cost_basis.csv, otherwise the "
                                      "price on the ledger's opening date"}
    try:                                                   # header card: totals, cash, FX, value history
        from . import summary as SM
        closed = [t for t in L.holdings(trades, include_closed=True) if t not in held]
        hist_prices = dict(prices)
        if closed:
            hist_prices.update(D.fetch_daily(closed, cfg, as_of, refresh=args.refresh)[0])
        fx_t = cfg["portfolio"]["fx_ticker"]
        fx_df = D.fetch_daily([fx_t], cfg, as_of, refresh=args.refresh)[0].get(D.to_yahoo(fx_t))
        meta_out["summary"], meta_out["history"] = SM.build(rows, held, trades, hist_prices, fx_df, cfg, as_of)
    except Exception as e:
        import traceback
        traceback.print_exc()
        meta_out["summary"] = {"null_reasons": {"all": f"summary failed: {type(e).__name__}: {e}"}}
    sz_total = (meta_out.get("summary") or {}).get("total_usd") or total   # stocks + cash + gold
    grp_usd = {}
    for r in rows.values():
        if r.get("group"):
            grp_usd[r["group"]] = grp_usd.get(r["group"], 0.0) + float(r.get("value") or 0)
    any_roles = any(r.get("role") for r in rows.values())  # meta.csv role column: core / div / blank = out of plan
    plan_usd = {}                                         # core + diversifier holdings per group (core-first cap)
    for t, r in rows.items():
        if r.get("group") and AC.role_of(r, any_roles) != "out":
            plan_usd[r["group"]] = plan_usd.get(r["group"], 0.0) + float(r.get("value") or 0)
    sz_ctx = {"group_usd": grp_usd, "group_plan_usd": plan_usd if any_roles else None, "any_roles": any_roles,
              "as_of": as_of.isoformat()}
    if sz_total != total:                                 # weight alerts on the same base as sizing (whole portfolio)
        alerts = [a for a in alerts if a[0] != "Weights"] + weight_alerts(rows, cfg, sz_total)
    alerts += plan_alerts(rows, cfg, sz_total, (R.previous_run(cfg["paths"]["output"], as_of.isoformat())[1] or {}))
    alerts += IS.alerts(rows, (R.previous_run(cfg["paths"]["output"], as_of.isoformat())[1] or {}))
    alerts += tier_alerts(rows, (R.previous_run(cfg["paths"]["output"], as_of.isoformat())[1] or {}))
    fh_alert = FH.status_alert(FH.status(fh_dir), cfg)    # Webull history fetch failing (home IP changed?)
    if fh_alert:
        alerts.append(("Missing data", fh_alert))
    nc_path = os.path.join(cfg["paths"]["cache"], "no_chase_state.json")   # ไม่ไล่ราคา: fills vs misses
    try:
        nc_state = D.cache_json(nc_path) or {}
        meta_out["no_chase"] = AC.no_chase_track(rows, nc_state, as_of.isoformat(), bar_complete, sz_total, cfg)
        D.save_json(nc_path, nc_state)
    except Exception as e:
        meta_out["no_chase"] = {"error": f"{type(e).__name__}: {e}"}
    for r in rows.values():
        r.pop("_nc", None)
    try:                                                  # 📈 Saturday lines: estimate cut sharply / last quarter missed
        from . import estimates as ES
        meta_out["estimates_watch"] = ES.watch_lines(rows)
    except Exception as e:  # noqa: BLE001
        meta_out["estimates_watch"] = [f"error: {type(e).__name__}: {e}"]
    try:                                                  # 🧭 why we hold it + ⚖️ tier C trim order (information only)
        from . import thesis as TH
        prev_rows = R.previous_run(cfg["paths"]["output"], as_of.isoformat())[1] or {}
        for t, r in rows.items():
            r["asym"] = TH.asym(r)
            th = TH.check(r, meta.get(t, {}))
            if th:
                r["thesis"] = th
        alerts += thesis_alerts(rows, prev_rows)
        cap_c = cfg["alerts"]["max_quality_c_pct"]
        meta_out["trim_order_c"] = TH.trim_order(rows, sz_total, cap_c)
        prev_c = [r for r in prev_rows.values() if r.get("tier") == "C"]
        old_to = (TH.trim_order(prev_rows, sz_total, cap_c)
                  if prev_c and all("asym" in r for r in prev_c) else None)   # older runs had no asym → no alert
        new_to = meta_out["trim_order_c"]
        if new_to and new_to["over_usd"] > 0:            # the ⚖️ tier C line lists names in trim order with amounts
            seq = " → ".join(f"{x['t']} ~${x['cut_usd']:,.0f}" + (" (ขายได้เลย)" if (rows[x['t']].get('sell_at') or {}).get('now')
                             else f" (ตั้งขาย ${rows[x['t']]['sell_at']['sell_at']:,.2f})" if rows[x['t']].get('sell_at') else "")
                             for x in new_to["items"] if x["cut_usd"])
            alerts = [(k, (x.split(":")[0] + f" — ลดตามลำดับ: {seq}") if k == "Weights" and x.startswith("Quality C รวม") else x)
                      for k, x in alerts]
        if old_to and new_to and new_to["over_usd"] > 0 and old_to["order"] != new_to["order"]:
            alerts.append(("Trim order", f"ลำดับลด tier C เปลี่ยน: {' → '.join(old_to['order'])} ⇒ "
                                         f"{' → '.join(new_to['order'])} (ตามขึ้นได้/ลงได้ล่าสุด · คุณตัดสิน)"))
    except Exception as e:  # noqa: BLE001
        meta_out["trim_order_c"] = {"error": f"{type(e).__name__}: {e}"}
    for t, r in rows.items():                             # how much to add at a shown buy point
        sz = AC.position_size(r, sz_total, cfg, sz_ctx)
        if sz and r.get("daily_entry") is not None:
            r["daily_entry"]["size"] = sz
            alerts = [(k, x + f" · 📏 {sz['text']}") if k == "Weekly support" and x.startswith(f"**{t}**") else (k, x)
                      for k, x in alerts]
    if cfg["sectors"]["enabled"]:                         # weekly sector rotation (price-based)
        try:
            etf_px = D.fetch_daily(list(cfg["sectors"]["etfs"]), cfg, as_of, refresh=args.refresh)[0]
            meta_out["sectors"] = SC.build(etf_px, spy, fri, rows, sector_by_ticker, cfg)
        except Exception as e:
            import traceback
            traceback.print_exc()
            meta_out["sectors"] = {"error": f"{type(e).__name__}: {e}"}
    if cfg["rates"]["enabled"]:                           # US Treasury yields: context + alerts on fast rises
        try:
            from . import rates as RT
            yser, yerr = RT.fetch()
            meta_out["rates"] = RT.analyze(yser, cfg, yerr)
            old_rates = R.previous_meta(cfg["paths"]["output"], as_of.isoformat()).get("rates")
            alerts = [("Bond yield", x) for x in RT.alerts(meta_out["rates"], old_rates, cfg)] + alerts
        except Exception as e:
            import traceback
            traceback.print_exc()
            meta_out["rates"] = {"error": f"{type(e).__name__}: {e}"}
    if cfg["credit"]["enabled"]:                          # corporate credit spreads: is credit pricing risk first?
        try:
            from . import credit as CR
            cser, cerr = CR.fetch()
            meta_out["credit"] = CR.analyze(cser, cfg, cerr, spy["Close"] if spy is not None else None)
            old_credit = R.previous_meta(cfg["paths"]["output"], as_of.isoformat()).get("credit")
            alerts = [("Credit spread", x) for x in CR.alerts(meta_out["credit"], old_credit, cfg)] + alerts
        except Exception as e:
            import traceback
            traceback.print_exc()
            meta_out["credit"] = {"error": f"{type(e).__name__}: {e}"}
    meta_out["last_bar_complete"] = bar_complete
    if patched:
        meta_out["bar_from_quote"] = sorted(patched)
    meta_out["data_through"] = _last_bar_date(spy).isoformat() if _last_bar_date(spy) else None
    if stale_reason:
        meta_out["stale_reason"] = stale_reason
    if ures is not None:
        meta_out["universe"] = {"definition": ures["definition"], "funnel": ures["funnel"], "error": ures["error"],
                                "seconds": ures.get("seconds")}
    intraday = not meta_out["last_bar_complete"]
    R.write_outputs(out_dir, meta_out, rows, alerts, cfg)
    frames = {t: prices.get(D.to_yahoo(t)) for t in held}
    frames[bench] = spy                                      # SPY always (missing -> validator fails, as it should)
    R.write_ohlc(out_dir, as_of.isoformat(), frames, cfg["ohlc"]["days"])
    R.write_holdings_csv(V._abs(cfg["validator"]["holdings_csv"]), held, meta)
    if ures is not None:
        U.write_report(out_dir, as_of.isoformat(), ures)
        print(f"✓ โมเมนตัม: {len(ures['leaders'])} ตัวผ่านเกณฑ์จาก {ures['funnel'].get('ranked', 0)} หุ้น "
              f"→ momentum.md" if not ures["error"] else f"⚠️ สแกนทั้งตลาดไม่สำเร็จ: {ures['error']}")
    print(f"✓ {len(rows)} positions · total ${total:,.0f} · {len(alerts)} alerts → {out_dir}")
    if stale_reason:
        print(f"⚠️ last_bar_complete: false — {stale_reason} · ห้ามอัปโหลด ให้รันใหม่ภายหลัง: "
              "python -m portfolio_stage run --refresh")
    elif intraday:
        print(f"⚠️ last_bar_complete: false — ตลาดสหรัฐยังเปิดอยู่ ({now:%Y-%m-%d %H:%M} ET) แท่งวันนี้ยังไม่จบ "
              "ราคาเป็นราคาระหว่างวัน · ห้ามอัปโหลด ให้รันใหม่หลังตลาดปิด (หลัง 05:00 น. เวลาไทย)")
    if miss_reasons:
        print(f"⚠️ ดึงข้อมูลไม่ได้: " + "; ".join(f"{t} ({why})" for t, why in miss_reasons.items()))

    # ---- validate (criteria live in tools/validate_output.py — not changed here)
    vres = V.run(out_dir, cfg)
    if not vres["ok"]:
        V.mark_alerts(out_dir, vres)
    V.print_result(vres)

    # ---- long-term "add gate" -> GitHub secret, so intraday alerts can label a signal as a long-term add too
    gate_note = None
    if vres["ok"] and meta_out["last_bar_complete"] and not stale_reason:
        from . import gate_export as GX
        try:
            gate_ok, gate_note = GX.push(GX.build_payload(rows, as_of.isoformat(),
                                                          GX.settings(cfg)["earnings_days"]), cfg, out_dir)
        except Exception as e:                                # never let this break the daily run
            gate_note = f"⚠️ ป้ายลงทุนยาว: error {type(e).__name__}: {e}"
        print(gate_note)

    if getattr(args, "telegram", False):
        from . import notify as N
        tcfg = cfg.get("telegram", {})
        if alerts or not vres["ok"] or tcfg.get("send_when_no_alerts", True):
            focus = None
            if tcfg.get("focus", True):                     # slim layout (notify.focus_alerts), 17 Dec 2026
                prev_name, _ = R.previous_run(cfg["paths"]["output"], as_of.isoformat())
                prev_alerts = None
                if prev_name:
                    try:
                        with open(os.path.join(cfg["paths"]["output"], prev_name, "alerts.json"), encoding="utf-8") as f:
                            prev_alerts = json.load(f)
                    except (OSError, ValueError):
                        prev_alerts = None
                focus = {"prev_alerts": prev_alerts, "prev_as_of": prev_name}
            msg = N.build_message(meta_out, alerts, rows, vres, focus=focus)
            if gate_note:
                import html as _html
                msg += "\n" + _html.escape(gate_note)
            sent = N.send(msg, silent=tcfg.get("silent", False))
            print("✓ ส่ง Telegram แล้ว" if sent else "✗ ส่ง Telegram ไม่สำเร็จ — เช็ก TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID ใน .env")
            if ures is not None and tcfg.get("momentum", False):      # swing watch list: backend only since 17 Dec
                N.send(U.telegram_text(as_of.isoformat(), ures, cfg["momentum"]["telegram_rows"]),
                       silent=tcfg.get("silent", False))
            sec = meta_out.get("sectors") or {}
            sent_path = os.path.join(cfg["paths"]["cache"], "sectors_sent.txt")
            last_sent = ""
            if os.path.exists(sent_path):
                with open(sent_path, encoding="utf-8") as f:
                    last_sent = f.read().strip()
            if sec.get("rows") and sec["week_ending"] != last_sent:          # once per week
                if N.send(SC.telegram_text(sec, cfg["sectors"].get("site_url")), silent=tcfg.get("silent", False)):
                    os.makedirs(os.path.dirname(sent_path), exist_ok=True)
                    with open(sent_path, "w", encoding="utf-8") as f:
                        f.write(sec["week_ending"])
    return 0 if vres["ok"] else VALIDATION_FAILED


VALIDATION_FAILED = 3


def cmd_momentum(args, cfg) -> int:
    """Whole-market momentum scan only -> output/<date>/momentum.md (+ Telegram with --telegram)."""
    from . import universe as U
    now = _now_et()
    res = U.scan(cfg, now.date(), now, last_bar_complete(now), refresh=args.refresh)
    out_dir = os.path.join(cfg["paths"]["output"], now.date().isoformat())
    U.write_report(out_dir, now.date().isoformat(), res)
    if res["error"]:
        print(f"⚠️ สแกนไม่สำเร็จ: {res['error']}")
    else:
        print(f"✓ {len(res['leaders'])} ตัวผ่านเกณฑ์จาก {res['funnel'].get('ranked', 0)} หุ้น "
              f"({res.get('seconds')} วินาที) → {os.path.join(out_dir, 'momentum.md')}")
    if args.telegram:
        from . import notify as N
        N.send(U.telegram_text(now.date().isoformat(), res, cfg["momentum"]["telegram_rows"]))
    return 1 if res["error"] else 0


TH_MONTHS = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
WHEN_TH = {"before open": "ก่อนตลาดเปิด", "after close": "หลังตลาดปิด", "time TBD": "ยังไม่ระบุเวลา"}


def short_date(iso: str | None) -> str:
    try:
        d = dt.date.fromisoformat(iso)
        return f"{d.day} {TH_MONTHS[d.month - 1]}"
    except (TypeError, ValueError):
        return ""


def _px(x) -> str:
    return f"${x:,.2f}"


def _week_decision(df, fri: dt.date, st: dict, cfg: dict) -> dict | None:
    """แบบผสม: inputs of the weekly add decision as of the last completed week's close (bars through `fri`) —
    the close, the stretch check (EMA21/ATR that day, 10-week line), the weekly support zone and 10/30-week lines.
    st = compute_stage on weekly closes through fri (already the Friday values)."""
    from . import swing as SW
    dfw = df[df.index.date <= fri]
    if len(dfw) < 60:
        return None
    lv = A.levels(dfw, cfg)
    px = A.round_px(lv["p"])
    sw, _ = SW.compute(dfw)
    wl = A.weekly_levels(dfw, cfg) or {}
    return {"fri": fri.isoformat(), "week_end": dfw.index[-1].date().isoformat(), "close": px,
            "extended": AC.extension(px, sw.get("ema21"), lv["atr"], st.get("sma10w"), cfg),
            "wk_support": wl.get("support"), "wk_near": bool(wl.get("near")),
            "sma10w": st.get("sma10w"), "sma30w": st.get("sma30w")}


def _zone(z: dict | None) -> dict | None:
    """Zone for JSON: {lo, hi, n, src} (+ note "split" when an edge was cut at the middle of an overlap)."""
    if not z:
        return None
    out = {"lo": A.r2(z["lo"]), "hi": A.r2(z["hi"]), "n": z["n"], "src": list(z["src"])}
    if z.get("note"):
        out["note"] = z["note"]
    return out


def _zr(z: dict | None) -> str:
    return f"${z['lo']:,.2f}–{z['hi']:,.2f}" if z else "—"


def weekly_event(t: str, r: dict, old: dict) -> str | None:
    """New since last run: price reached a weekly support zone while adding is allowed."""
    wk, ow = r.get("weekly_levels") or {}, old.get("weekly_levels") or {}
    de, g = r.get("daily_entry") or {}, r.get("add_gate") or {}
    if not wk.get("near") or ow.get("near") or not g.get("allowed") or g.get("extended"):
        return None
    z = wk["support"]
    src = " + ".join(z.get("src") or [])
    where = "อยู่ในโซน" if wk.get("in_zone") else f"เหนือโซน {wk.get('dist_pct') or 0:.1f}%"
    risk = (f" · ถ้าหลุดโซน stop ~{_px(wk['stop'])} ({-(wk['risk_pct'] or 0):.1f}%)"
            if wk.get("stop") and wk.get("risk_pct") is not None else "")
    star = (" ⭐ + จังหวะรายวัน" if de.get("grade") == "⭐" and de.get("signal") in ("first_retest", "base_tight")
            and de.get("shown") else "")
    room = f" · ⚠️ {de['note']}" if de.get("note") else ""
    return (f"**{t}** ใกล้แนวรับรายสัปดาห์ {_zr(z)} ({src}{', ' + str(z['n']) + ' จุด' if z.get('n', 1) > 1 else ''})"
            f" — {where}{risk}{star}{room}")


def news_key(n: dict) -> str:
    import re
    return n.get("url") or re.sub(r"\W+", "", (n.get("title") or "").lower())[:60]


def new_earnings_event(e: dict, old_up: set, old_done: set, as_of: dt.date | None) -> bool:
    """Earnings lines only when something changed: newly in the window, newly reported, or reporting next session."""
    d = e.get("date")
    if e.get("reported"):
        return d not in old_done
    if d not in old_up:
        return True
    if as_of and d:
        nxt = as_of + dt.timedelta(days=1)
        while not is_trading_day(nxt):
            nxt += dt.timedelta(days=1)
        return dt.date.fromisoformat(d) <= nxt              # reminder: reports in the coming session
    return False


def level_events(r: dict, old: dict, cfg: dict) -> list[str]:
    """Support/resistance alerts per level, only for what changed since the previous run:
      broke S1 (vs last run's S1)  ·  broke out over R1  ·  reached TP1
      newly within near_atr_mult x ATR of today's S1 / R1 (wasn't near last run)."""
    k = cfg["levels"]["near_atr_mult"]
    p, a = r.get("p"), r.get("atr")
    lv, olv = r.get("levels") or {}, old.get("levels") or {}
    lz, olz = r.get("level_zones") or {}, old.get("level_zones") or {}
    op, oa = old.get("p"), old.get("atr")

    def edge(zones, lvls, key, side):                 # zone bottom/top; a plain level for older runs
        z = zones.get(key)
        return z[side] if z else lvls.get(key)
    if p is None:
        return []
    out, crossed = [], set()
    if op is not None:
        s1, r1, tp = edge(olz, olv, "S1", "lo"), edge(olz, olv, "R1", "hi"), olv.get("TP1")
        if s1 is not None and op >= s1 > p:
            nxt = f" → แนวรับถัดไป S1 {_zr(lz.get('S1')) if lz.get('S1') else _px(lv['S1'])}" if lv.get("S1") else " → ไม่มีแนวรับด้านล่าง"
            out.append(f"หลุดโซนแนวรับ S1 {_zr(olz['S1']) if olz.get('S1') else _px(s1)} (ตอนนี้ {_px(p)}){nxt}")
            crossed.add("S1")
        if r1 is not None and op <= r1 < p:
            nxt = lv.get("R1") or lv.get("TP1")
            hit_tp = tp is not None and tp == r1
            out.append(f"ทะลุโซนแนวต้าน R1 {_zr(olz['R1']) if olz.get('R1') else _px(r1)}{' = TP1' if hit_tp else ''} (ตอนนี้ {_px(p)})"
                       + (f" → ถัดไป {_px(nxt)}" if nxt else ""))
            crossed.add("R1")
            if hit_tp:
                crossed.add("TP1")
        if tp is not None and "TP1" not in crossed and op < tp <= p:
            out.append(f"ใกล้แนวต้านรายวัน {_px(tp)} (ตอนนี้ {_px(p)}) — ยังไม่ควรเติมเพิ่ม (ไม่ใช่สัญญาณขาย)")
            crossed.add("TP1")

    def near(px, zones, lvls, key, atr):
        z = zones.get(key)
        lo, hi = (z["lo"], z["hi"]) if z else (lvls.get(key), lvls.get(key))
        return None not in (px, lo, atr) and atr > 0 and lo - k * atr <= px <= hi + k * atr

    for key, word in (("S1", "แนวรับ"), ("R1", "แนวต้าน")):
        if key in crossed or not near(p, lz, lv, key, a) or near(op, olz, olv, key, oa):
            continue
        z = lz.get(key)
        if z and z["lo"] <= p <= z["hi"]:
            out.append(f"อยู่ในโซน{word} {key} {_zr(z)}")
        else:
            e = (z["hi"] if key == "S1" else z["lo"]) if z else lv.get(key)
            out.append(f"ใกล้{word} {key} {_zr(z) if z else _px(e)} — ห่าง {abs(p - e) / p * 100:.1f}% "
                       f"({abs(p - e) / a:.1f}×ATR)")
    return out


def build_alerts(rows, held, meta, missing, cfg, prev, as_of: dt.date | None = None,
                 spy_gap: float | None = None) -> list[tuple[str, str]]:
    """Alerts only for what is new since the previous run (news, earnings, levels); gaps measured vs SPY's gap."""
    ac = cfg["alerts"]
    prev_date, prev_rows = prev
    out = []
    for t, why in missing.items():
        out.append(("Missing data", f"**{t}** ไม่มีข้อมูลราคา — {why}"))
    for t, p in held.items():
        for w in p.warnings:
            out.append(("Portfolio data", f"**{t}** {w}"))
        m = meta.get(t, {})
        if not m.get("group") or m.get("quality") not in cfg["qualities"] or m.get("group") not in cfg["groups"]:
            out.append(("Portfolio data", f"**{t}** group/quality ใน meta.csv ว่างหรือไม่ถูกต้อง "
                                          f"(group={m.get('group') or '-'}, quality={m.get('quality') or '-'})"))
    for t, r in rows.items():
        p = r.get("p")
        if r.get("stale"):
            out.append(("Missing data", f"**{t}** ข้อมูลเก่า: {r['stale']}"))
        old = (prev_rows or {}).get(t) or {}
        if old.get("stage") is not None and r.get("stage") is not None and old["stage"] != r["stage"]:
            out.append(("Stage change", f"**{t}** S{old['stage']} → S{r['stage']} (เทียบ {prev_date})"))
        stop_hit = p is not None and old.get("stop") is not None and p < old["stop"]
        if stop_hit:
            out.append(("Stop broken", f"**{t}** ${p:,.2f} ต่ำกว่า stop เดิม ${old['stop']:,.2f}"))
        from .accumulate import alert_text
        acc_line = alert_text(t, r.get("accumulate") or {}, old.get("accumulate"))
        if acc_line:
            out.append(("Accumulation", acc_line))
        wev = weekly_event(t, r, old)
        if wev:
            out.append(("Weekly support", wev))
        out += [("Support/resistance", f"**{t}** {x}") for x in level_events(r, old, cfg)
                if not (stop_hit and x.startswith("หลุดโซนแนวรับ"))]          # the stop line already says it
        mkt = spy_gap or 0.0
        if r.get("gap_pct") is not None and abs(r["gap_pct"] - mkt) >= ac["gap_pct"]:
            if r.get("gap_basis") == "open":
                day = f", ปิด {r['day_change_pct']:+.1f}%" if r.get("day_change_pct") is not None else ""
                out.append(("Gap", f"**{t}** gap {r['gap_pct']:+.1f}% ตอนเปิด (SPY {mkt:+.1f}%{day})"))
            else:
                out.append(("Gap", f"**{t}** {r['gap_pct']:+.1f}% ก่อนตลาดเปิด เทียบราคาปิดเมื่อวาน"))
        ev = r.get("events") or {}
        old_ev = old.get("events") or {}
        old_up = {e.get("date") for e in old_ev.get("earnings", []) if not e.get("reported")}
        old_done = {e.get("date") for e in old_ev.get("earnings", []) if e.get("reported")}
        for e in ev.get("earnings", []):
            when = f" ({WHEN_TH.get(e['when'], e['when'])})" if e.get("when") else ""
            if not new_earnings_event(e, old_up, old_done, as_of):
                continue
            if e.get("reported"):
                eps = ""
                if e.get("eps_actual") is not None:
                    eps = f" · EPS {e['eps_actual']:g}" + (f" vs คาด {e['eps_est']:g}" if e.get("eps_est") is not None else "") \
                          + (f" ({e['surprise_pct']:+.1f}%)" if e.get("surprise_pct") is not None else "")
                out.append(("Earnings this week", f"**{t}** ประกาศงบแล้ว {short_date(e['date'])}{when}{eps}"))
            else:
                est = f" · คาด EPS {e['eps_est']:g}" if e.get("eps_est") is not None else ""
                out.append(("Earnings this week", f"**{t}** ประกาศงบ {short_date(e['date'])}{when}{est}"))
        seen = {news_key(n) for n in old_ev.get("news", [])}
        for n in ev.get("news", []):
            if news_key(n) in seen:                       # already sent in the previous run
                continue
            title = n["title"].replace("[", "(").replace("]", ")")
            head = f"[{title}]({n['url']})" if n.get("url") else title
            src = ", ".join(x for x in (n.get("publisher"), short_date(n.get("date"))) if x)
            out.append(("Big news this week", f"**{t}** {head}" + (f" — {src}" if src else "")))
        mv, omv = ev.get("move_1w"), old_ev.get("move_1w")
        flagged_before = omv is not None and abs(omv) >= cfg["events"]["move_pct"] and not old_ev.get("news") \
            and (omv > 0) == ((mv or 0) > 0)
        if mv is not None and abs(mv) >= cfg["events"]["move_pct"] and not ev.get("news") and not flagged_before:
            out.append(("Big news this week", f"**{t}** {mv:+.1f}% ใน 5 วัน — ไม่เจอข่าวที่เกี่ยวข้อง"))
        for e in ev.get("errors", []):
            out.append(("Missing data", f"**{t}** ดึงข่าว/งบไม่ได้: {e}"))
    from .accumulate import macd_alert_lines
    out += [("Weekly momentum", x) for x in macd_alert_lines(rows, prev_rows)]
    return out + weight_alerts(rows, cfg)


def plan_alerts(rows, cfg, total: float, prev_rows: dict) -> list[tuple[str, str]]:
    """Long-term portfolio housekeeping (config.yaml → take_profit, sizing.group_cap_pct; meta.csv → role):
      Weights:     a business group over its cap → name the out-of-plan holdings to cut first
      Take profit: ข price stretched far above the 10-week line / weekly RSI hot → trim 1/4 (new since last run)
                   ค weekly close under the 30-week line N weeks in a row → trend broken (new since last run)
    (ก, a stock over its tier cap, is the Weights alert of weight_alerts.)"""
    from . import accumulate as AC
    out, tp = [], cfg.get("take_profit") or {}
    if not total:
        return out
    any_roles = any(r.get("role") for r in rows.values())
    gcaps = (cfg.get("sizing") or {}).get("group_cap_pct") or {}
    groups: dict[str, list] = {}
    for t, r in rows.items():
        if r.get("group"):
            groups.setdefault(r["group"], []).append((t, float(r.get("value") or 0)))
    for g, items in groups.items():
        cap = gcaps.get(g)
        gv = sum(v for _, v in items)
        if cap is None or gv / total * 100 <= cap:
            continue
        cut = sorted([(t, v) for t, v in items if AC.role_of(rows[t], any_roles) == "out"], key=lambda x: -x[1])
        over = gv - total * cap / 100
        def _at(t):
            sa = rows[t].get("sell_at") or {}
            return "" if not sa else " (ขายได้เลย)" if sa.get("now") else f" (ตั้งขาย ${sa['sell_at']:,.2f})"
        names = ", ".join(f"{t} {v / total * 100:.1f}%{_at(t)}" for t, v in cut[:6]) or ("ไม่มี tier C/ETF ธีม — ลดตัวที่ถือเกินเป้า" if any_roles
                                                                    else "ใส่ tier ใน meta.csv เพื่อให้ระบุตัวที่ควรลด")
        out.append(("Weights", f"กลุ่ม **{g}** {gv / total * 100:.1f}% เกินเพดาน {cap:g}% (~${over:,.0f}) — "
                               f"ลด tier C/ETF ธีมก่อน (ขายตอนเด้ง): {names}"))
    ext_pct, rsi_max = float(tp.get("extended_pct_above_sma10w", 25)), float(tp.get("rsi_w_max", 80))
    trim, nb = float(tp.get("extended_trim", 0.25)), int(tp.get("below_sma30w_weeks", 2))

    def hot(r):
        p, m10 = r.get("p"), r.get("sma10w")
        e = (p / m10 - 1) * 100 if p and m10 else None
        rw = (r.get("accumulate") or {}).get("rsi_w")
        return e, rw, (e is not None and e >= ext_pct) or (rw is not None and rw >= rsi_max)

    broke: dict[str, list[str]] = {"out": [], "div": [], "core": []}
    for t, r in rows.items():
        old = prev_rows.get(t) or {}
        e, rw, now = hot(r)
        if now and not hot(old)[2]:
            why = " · ".join(x for x in (f"ห่างเส้น 10 สัปดาห์ +{e:.0f}%" if e is not None and e >= ext_pct else "",
                                         f"RSI รายสัปดาห์ {rw:.0f}" if rw is not None and rw >= rsi_max else "") if x)
            out.append(("Take profit", f"**{t}** ราคายืดมาก ({why}) — พิจารณาขาย 1/4 (~${(r.get('value') or 0) * trim:,.0f}) "
                                       f"แล้วรอซื้อคืนตอนย่อ"))
        b, ob = r.get("below_sma30w_weeks") or 0, old.get("below_sma30w_weeks") or 0
        if b >= nb > ob:
            sa, rl = r.get("sell_at") or {}, AC.role_of(r, any_roles)
            at = ("" if rl == "core" or not sa else " ขายได้เลย" if sa.get("now") else f" ตั้งขาย ${sa['sell_at']:,.2f}")
            broke[rl].append(f"{t} {b}{at}")
    head = f"ปิดต่ำกว่าเส้น 30 สัปดาห์ ≥{nb} สัปดาห์ (ตัวเลข = จำนวนสัปดาห์)"
    for role, act in (("out", "tier C/ETF ธีม → ขายตอนเด้ง"), ("div", "tier B/ETF กระจาย → ลดครึ่งตอนเด้ง"),
                      ("core", "tier A → ไม่บังคับขาย ทบทวนงบ/เหตุผลที่ถือ")):
        if broke[role]:
            out.append(("Take profit", f"แนวโน้มรายสัปดาห์เสีย · {act}: {', '.join(broke[role])} — {head}"))
    return out


def thesis_alerts(rows: dict, prev_rows: dict) -> list[tuple[str, str]]:
    """🧭 Morning line when a holding newly breaks its thesis (meta.csv thesis columns; thesis.check), once per new
    reason vs the previous run. No previous run → nothing (avoids a first-day flood; the Saturday summary lists all)."""
    out = []
    if not prev_rows:
        return out
    for t, r in sorted(rows.items()):
        th = r.get("thesis") or {}
        now = {b["k"] for b in th.get("broken") or []}
        was = {b["k"] for b in ((prev_rows.get(t) or {}).get("thesis") or {}).get("broken") or []}
        if now - was:
            out.append(("Thesis", f"**{t}** {th['line']}"))
    return out


def tier_alerts(rows: dict, prev_rows: dict) -> list[tuple[str, str]]:
    """🧪 Morning line when the suggested tier changes (user 18 Dec 2026: tiers now decide adds/sells, so a new quarter
    that moves the suggestion should show the same morning — the user decides; the system never edits meta.csv).
    Fires once per change vs the previous run; a holding new since the last run fires only if it differs from its
    meta.csv tier. No previous run at all → nothing (avoids a first-day flood)."""
    out = []
    if not prev_rows:
        return out
    for t, r in sorted(rows.items()):
        s, cur = r.get("tier_suggested"), r.get("tier")
        if not s:
            continue
        old_row = prev_rows.get(t)
        old = (old_row or {}).get("tier_suggested")
        if old == s or (old_row is None and s == cur):
            continue
        why = f" ({r['tier_suggested_why']})" if r.get("tier_suggested_why") else ""
        tail = ("ตรงกับ tier ใน meta.csv แล้ว" if s == cur else
                f"tier ใน meta.csv = {cur or '–'} · ถ้าจะเปลี่ยน สั่งในแชทโปรเจค (tier กำหนดการเติม/ลด/ขาย)")
        out.append(("Tier suggestion", f"**{t}** tier แนะนำเปลี่ยน {old or '–'} → {s}{why} — {tail}"))
    return out


def weight_alerts(rows, cfg, total: float | None = None) -> list[tuple[str, str]]:
    """Over-weight alerts: each stock vs its tier cap, tier C together vs max_quality_c_pct.
    total = the portfolio the % is of (stocks + cash + gold, as sizing uses); None = weight_pct (stocks only)."""
    ac, out = cfg["alerts"], []
    w = (lambda r: (r.get("value") or 0) / total * 100) if total else (lambda r: r.get("weight_pct") or 0)
    for t, r in rows.items():
        cap = ((cfg.get("sizing") or {}).get("tier_cap_pct") or {}).get(r.get("tier") or "", ac["max_weight_pct"])
        if w(r) > cap:
            ex = f" — ขายส่วนเกิน ~${(r.get('value') or 0) - total * cap / 100:,.0f}" if total else ""
            sa = (r.get("sell_at") or {}).get("text")
            out.append(("Weights", f"**{t}** {w(r):.1f}% (เกิน {cap:g}%){ex}" + (f" · {sa}" if sa and ex else "")))
    c_total = sum(w(r) for r in rows.values() if r.get("tier") == "C")
    if c_total > ac["max_quality_c_pct"]:
        names = ", ".join(t for t, r in rows.items() if r.get("tier") == "C")
        out.append(("Weights", f"Quality C รวม {c_total:.1f}% (เกิน {ac['max_quality_c_pct']:g}%): {names}"))
    return out


# ============================================================================ main
def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):     # emoji/Thai safe even when Task Scheduler redirects to a log
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    load_dotenv()
    ap = argparse.ArgumentParser(prog="python -m portfolio_stage", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="path to config.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="analyse holdings")
    p.add_argument("--refresh", action="store_true", help="ignore today's price cache")
    p.add_argument("--no-fundamentals", action="store_true", help="skip earnings/fundamentals lookups")
    p.add_argument("--telegram", action="store_true", help="also send the alerts to Telegram")
    p.add_argument("--no-universe", action="store_true", help="skip the whole-market momentum scan")
    p = sub.add_parser("momentum", help="whole-market momentum scan only")
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--telegram", action="store_true")
    book_help = ("which ledger: invest (default, portfolio/trades.csv) or trade (real-money swing trades, "
                 "portfolio/trade_book/trades.csv — never mixed into the investment run)")
    p = sub.add_parser("bootstrap", help="first-time OPENING rows from dime_values.csv")
    p.add_argument("values_csv")
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--book", choices=["invest", "trade"], default="invest", help=book_help)
    p = sub.add_parser("ingest", help="read Dime slips into trades.csv")
    p.add_argument("folder")
    p.add_argument("--dry-run", action="store_true", help="read and validate only; write/move nothing")
    p.add_argument("--book", choices=["invest", "trade"], default="invest", help=book_help)
    p = sub.add_parser("reconcile", help="compare ledger value with the Dime app")
    p.add_argument("values_csv")
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--book", choices=["invest", "trade"], default="invest", help=book_help)
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    if getattr(args, "book", "invest") == "trade":
        cfg["paths"].update(cfg["books"]["trade"])
        print(f"บัญชีเทรด: {cfg['paths']['trades']}")
    fn = {"run": cmd_run, "momentum": cmd_momentum, "bootstrap": cmd_bootstrap, "ingest": cmd_ingest, "reconcile": cmd_reconcile}[args.cmd]
    if args.cmd == "run" and args.telegram:
        try:
            rc = fn(args, cfg)
        except Exception:
            import traceback
            err = traceback.format_exc()
            print(err, file=sys.stderr)
            from . import notify as N
            N.send_failure(err)
            return 1
        if rc and rc != VALIDATION_FAILED:          # validation failures were already sent with the ⛔ banner
            from . import notify as N
            N.send_failure(f"run exited with code {rc} (e.g. portfolio/trades.csv does not exist yet)")
        return rc
    return fn(args, cfg)
