"""
Accumulation tracker for stocks that have been falling (weekly; idea from a Thai investor's RKLB post):
"last support = weekly EMA200; wait until selling is exhausted (weekly RSI < 30), no new low, a dull sideways
base = Stage 1 -> accumulate; weekly breakout then a pullback that holds (higher low) -> add; Stage 2 -> full".

Weekly OHLC through the last complete Friday. Per holding (`accumulate` in portfolio_stage.json):
  ema200w, dist_ema200w_pct, near_ema200w      weekly EMA200 = the last support (needs 200 weeks); distance
                                               measured from the latest daily close
  rsi_w, rsi_w_min                             weekly RSI14 now and its low over `oversold_lookback_weeks`
  peak, peak_week                              highest weekly high of the last `low_lookback_weeks` (decline start)
  low, low_week, weeks_since_low, drawdown_pct lowest weekly low since that peak
  base_high, base_low, base_width_pct          range of the weeks after that low (the Stage 1 base)
  breakout_week, higher_low                    first weekly close above base_high, and a pullback low that held
  state  falling   still making lows, or selling not exhausted yet (no weekly RSI < 30)      -> wait
         base      exhausted + no new low for >= min_base_weeks + base no wider than max   -> start accumulating
         breakout  weekly close above the base, pullback held above the base low, and price still
                   within breakout_hold_pct of the base high (else: failed breakout, back to base)  -> add
         stage2    weekly Stage 2 (our Weinstein engine)                                   -> full position
         shallow   fell less than min_drawdown_pct from the 52-week peak (not a deep decline)
Rules, not advice; every threshold is in config.yaml (`accumulate:`).
"""
from __future__ import annotations

import datetime as dt

import pandas as pd

from . import analysis as A

LABELS = {"falling": "ยังลง — รอก่อน (แรงขายยังไม่หมด / ทำจุดต่ำใหม่)",
          "base": "ทำฐาน (Stage 1) — เริ่มสะสม",
          "breakout": "ทะลุฐาน + ยก low — เติม",
          "stage2": "Stage 2 — ถือเต็มขนาด",
          "shallow": "ย่อตื้น — ไม่ได้ลงลึก ไม่ต้องสะสมใหม่"}


def weekly_ohlc(df: pd.DataFrame, through: dt.date) -> pd.DataFrame:
    d = df.dropna(subset=["Close"])
    d = d[d.index.date <= through]
    if d.empty:
        return d
    w = d.resample("W-FRI").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()
    return w[w.index.date <= through]


def _rsi_series(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / dn)


MACD_TEXT = {"cross_up": "📈 MACD รายสัปดาห์ตัดขึ้น",
             "cross_down": "📉 MACD รายสัปดาห์ตัดลง",
             "weak_rising": "📉 แรงส่งรายสัปดาห์อ่อน แต่กำลังฟื้น",
             "weak": "📉 แรงส่งรายสัปดาห์อ่อนลง",
             "fading": "แรงส่งรายสัปดาห์เริ่มแผ่ว",
             "strong": "แรงส่งรายสัปดาห์ดี"}
MACD_SHOW = ("cross_up", "cross_down", "weak_rising", "weak")     # states worth a word in messages


def weekly_macd(df: pd.DataFrame, fri: dt.date, cfg: dict) -> tuple[dict | None, str | None]:
    """Weekly MACD (12/26/9 on completed weeks through `fri`) — INFORMATION ONLY, never changes add_gate or sizing.
    It says whether the weekly momentum inside the trend is turning: the histogram (MACD − signal) and its direction.
    state: cross_up (histogram turned positive this week) · cross_down (turned negative) · weak_rising (negative but
    less negative than last week) · weak (negative and falling) · fading (positive but shrinking) · strong."""
    mc = cfg.get("macd_w") or {}
    if not mc.get("enabled", True):
        return None, "macd_w.enabled: false"
    fast, slow, sig = mc.get("fast", 12), mc.get("slow", 26), mc.get("signal", 9)
    w = weekly_ohlc(df, fri)
    need = mc.get("min_weeks", slow + sig)
    if len(w) < need:
        return None, f"needs {need} weekly bars, have {len(w)}"
    c = w["Close"]
    macd = c.ewm(span=fast, adjust=False).mean() - c.ewm(span=slow, adjust=False).mean()
    signal = macd.ewm(span=sig, adjust=False).mean()
    hist = macd - signal
    h, hp = float(hist.iloc[-1]), float(hist.iloc[-2])
    if h > 0 >= hp:
        state = "cross_up"
    elif h < 0 <= hp:
        state = "cross_down"
    elif h < 0:
        state = "weak_rising" if h > hp else "weak"
    else:
        state = "fading" if h < hp else "strong"
    return {"week": w.index[-1].strftime("%Y-%m-%d"), "macd": A.r2(float(macd.iloc[-1]), 4),
            "signal": A.r2(float(signal.iloc[-1]), 4), "hist": A.r2(h, 4), "hist_prev": A.r2(hp, 4),
            "state": state, "text": MACD_TEXT[state]}, None


def macd_alert_lines(rows: dict, prev_rows: dict | None) -> list[str]:
    """One line per direction for weekly MACD crosses that are new since the previous run (none on the first run)."""
    ups, downs = [], []
    for t, r in sorted(rows.items()):
        new = (r.get("macd_w") or {})
        old = ((prev_rows or {}).get(t) or {}).get("macd_w") or {}
        if not old or not new or new.get("week") == old.get("week"):
            continue                                   # first run with the field, or the same week as before
        if new.get("state") == "cross_up":
            ups.append(t)
        elif new.get("state") == "cross_down":
            downs.append(t)
    out = []
    if ups:
        out.append("📈 MACD รายสัปดาห์ตัดขึ้น: " + ", ".join(f"**{t}**" for t in ups) + " (ข้อมูลประกอบ ไม่เปลี่ยนเกณฑ์เติม)")
    if downs:
        out.append("📉 MACD รายสัปดาห์ตัดลง: " + ", ".join(f"**{t}**" for t in downs) + " (ข้อมูลประกอบ ไม่เปลี่ยนเกณฑ์เติม)")
    return out


def evaluate(df: pd.DataFrame, fri: dt.date, stage: int | None, cfg: dict) -> tuple[dict, str | None]:
    ac = cfg["accumulate"]
    w = weekly_ohlc(df, fri)
    n = len(w)
    if n < ac["min_weeks"]:
        return {"state": None}, f"needs {ac['min_weeks']} weekly bars, have {n}"
    c, h, lo = w["Close"], w["High"], w["Low"]
    out = {"weeks": n, "price_w": A.round_px(c.iloc[-1])}
    last = float(df["Close"].dropna().iloc[-1])                         # latest price, not last Friday's close
    if n >= 200:
        ema = c.ewm(span=200, adjust=False).mean().iloc[-1]
        out["ema200w"] = A.round_px(ema)
        out["dist_ema200w_pct"] = A.r2((last / ema - 1) * 100)
        out["near_ema200w"] = abs(out["dist_ema200w_pct"]) <= ac["near_ema_pct"]
    else:
        out.update(ema200w=None, dist_ema200w_pct=None, near_ema200w=None)
    rs = _rsi_series(c)
    out["rsi_w"] = A.r2(rs.iloc[-1], 1) if pd.notna(rs.iloc[-1]) else None
    recent_rsi = rs.iloc[-ac["oversold_lookback_weeks"]:]
    out["rsi_w_min"] = A.r2(recent_rsi.min(), 1) if recent_rsi.notna().any() else None
    ov = recent_rsi[recent_rsi < ac["oversold_rsi"]]
    out["oversold_week"] = ov.index[-1].strftime("%Y-%m-%d") if len(ov) else None

    win = w.iloc[-ac["low_lookback_weeks"]:]
    pk = win["High"].idxmax()                                           # the current decline starts at the peak
    leg = w.loc[pk:]
    li = leg["Low"].idxmin()                                            # ... and its lowest week so far
    pos = w.index.get_loc(li)
    peak = float(w.at[pk, "High"])
    out["peak"], out["peak_week"] = A.round_px(peak), pk.strftime("%Y-%m-%d")
    out["low"], out["low_week"] = A.round_px(w["Low"].iloc[pos]), li.strftime("%Y-%m-%d")
    out["weeks_since_low"] = n - 1 - pos
    drop = (1 - w["Low"].iloc[pos] / peak) * 100                        # how deep the fall from the peak is
    out["drawdown_pct"] = A.r2(-drop)

    base = w.iloc[pos + 1:]                                             # the weeks after the low
    bo_week, higher_low = None, None
    if len(base) >= ac["min_base_weeks"]:
        core = base.iloc[:ac["min_base_weeks"]]                         # first weeks after the low define the box
        bh, bl = float(core["High"].max()), float(min(core["Low"].min(), w["Low"].iloc[pos]))
        out["base_high"], out["base_low"] = A.round_px(bh), A.round_px(bl)
        out["base_width_pct"] = A.r2((bh / bl - 1) * 100)
        after = base.iloc[ac["min_base_weeks"]:]
        brk = after[after["Close"] > bh]
        if len(brk):
            bo_week = brk.index[0]
            post = w.loc[bo_week:].iloc[1:]
            if len(post):                                # retest: dipped back under the breakout week's high
                pull = float(post["Low"].min())          # without losing the base low
                higher_low = bool(pull > bl and pull < float(w.loc[bo_week, "High"]))
                out["pullback_low"] = A.round_px(pull)
    else:
        out.update(base_high=None, base_low=None, base_width_pct=None)
    out["breakout_week"] = bo_week.strftime("%Y-%m-%d") if bo_week is not None else None
    out["higher_low"] = higher_low

    exhausted = out["oversold_week"] is not None or (ac["ema_counts_as_exhausted"] and bool(out.get("near_ema200w")))
    fell = drop >= ac["min_drawdown_pct"]
    if stage == 2:
        state = "stage2"
    elif not fell:
        state = "shallow"
    elif (bo_week is not None and higher_low
          and c.iloc[-1] >= out["base_high"] * (1 - ac["breakout_hold_pct"] / 100)):
        state = "breakout"
    elif (exhausted and out["weeks_since_low"] >= ac["min_base_weeks"]
          and (out.get("base_width_pct") or 999) <= ac["max_base_width_pct"]):
        state = "base"
    else:
        state = "falling"
    out["state"], out["label"] = state, LABELS[state]
    why = []
    if bo_week is not None and state != "breakout" and state != "stage2":
        why.append(f"ทะลุฐานสัปดาห์ {out['breakout_week']} ไม่สำเร็จ: กลับเข้าฐาน")
    if state == "falling":
        if out["weeks_since_low"] < ac["min_base_weeks"]:
            why.append(f"ทำจุดต่ำใหม่เมื่อ {out['weeks_since_low']} สัปดาห์ก่อน")
        if not exhausted:
            why.append(f"RSI รายสัปดาห์ยังไม่เคยต่ำกว่า {ac['oversold_rsi']} (ต่ำสุด {out['rsi_w_min']})")
        if (out.get("base_width_pct") or 0) > ac["max_base_width_pct"]:
            why.append(f"กรอบราคา {out['base_width_pct']:.0f}% ยังกว้างเกิน")
    out["why"] = "; ".join(why) or None
    return out, None


def alert_text(t: str, new: dict, old: dict | None) -> str | None:
    """One line when the state changes (none on the first run or when unchanged)."""
    if not old or not old.get("state") or old.get("state") == new.get("state") or not new.get("state"):
        return None
    extra = []
    if new.get("ema200w"):
        extra.append(f"{new['dist_ema200w_pct']:+.0f}% จาก EMA200 รายสัปดาห์ ${new['ema200w']:,.2f}")
    if new.get("rsi_w") is not None:
        extra.append(f"RSI รายสัปดาห์ {new['rsi_w']:.0f}")
    return f"**{t}** {old['state']} → **{new['state']}**: {LABELS[new['state']]}" + (f" ({', '.join(extra)})" if extra else "")


def add_gate(stage: int | None, acc: dict | None) -> dict:
    """Weekly view decides WHETHER adding is allowed; daily signals (first_retest / base_tight) only say WHEN."""
    state = (acc or {}).get("state")
    if stage == 2:
        return {"allowed": True, "by": "Stage 2 รายสัปดาห์", "reason": None}
    if state == "breakout":
        return {"allowed": True, "by": "สะสม: ทะลุฐาน + ยก low", "reason": None}
    if state == "base":
        return {"allowed": True, "by": "สะสม: ทำฐาน (Stage 1) — เติมทีละน้อย", "reason": None}
    if state == "falling":
        reason = "รายสัปดาห์: ยังลงอยู่ — " + ((acc or {}).get("why") or "รอให้ทำฐาน")
    elif stage == 3:
        reason = "Stage 3 รายสัปดาห์ (ทำยอด) — ไม่เติม"
    elif stage == 4:
        reason = "Stage 4 รายสัปดาห์ (ขาลง) — รอให้ทำฐาน"
    elif stage == 1:
        reason = "Stage 1 รายสัปดาห์ ยังไม่ยืนยันว่าเป็นฐาน"
    elif stage is None and state is None:
        reason = "ข้อมูลรายสัปดาห์ไม่พอ"
    else:
        reason = f"Stage {stage} รายสัปดาห์, สะสม: {state}"
    return {"allowed": False, "by": None, "reason": reason}


def extension(px, ema21, atr, sma10w, cfg: dict) -> dict | None:
    """Price stretched far above its supports: adding is still allowed, but the timing is poor (wait for a pullback).
    Returns {"atr_above_ema21", "pct_above_sma10w", "text"} or None."""
    ec = cfg.get("extended") or {}
    try:
        px = float(px)
    except (TypeError, ValueError):
        return None
    k = (px - float(ema21)) / float(atr) if ema21 and atr else None
    pct = (px / float(sma10w) - 1) * 100 if sma10w else None
    hit = []
    if k is not None and k > ec.get("max_atr_above_ema21", 2.0):
        hit.append(f"เหนือ EMA21 {k:.1f}×ATR")
    if pct is not None and pct > ec.get("max_pct_above_sma10w", 10.0):
        hit.append(f"เหนือ SMA10w {pct:.0f}%")
    if not hit:
        return None
    return {"atr_above_ema21": None if k is None else round(k, 2), "pct_above_sma10w": None if pct is None else round(pct, 1),
            "text": "ราคายืด " + ", ".join(hit) + " — รอย่อ"}


def daily_entry(r: dict, gate: dict, min_room_r: float = 1.0) -> dict:
    """The holding's buy-point signal, shown only when the weekly gate allows it and price isn't stretched.
    Signals: daily first_retest / base_tight, or price at a WEEKLY support zone (weekly_support).
    weekly_zone = True when price sits at a weekly support zone; with a shown signal that is the best add (grade ⭐):
    the stop goes just under a level many weeks of buyers defended, so the loss if wrong is small —
    but only if there is room to the next weekly resistance (≥ min_room_r × that risk); otherwise no ⭐ and a note."""
    wk = r.get("weekly_levels") or {}
    near_w = bool(wk.get("near"))
    sig = ("first_retest" if r.get("first_retest") else
           "base_tight" if (r.get("base_tight") or {}).get("ok") else
           "weekly_support" if near_w else None)
    ext = gate.get("extended")
    shown = bool(sig and gate["allowed"] and not ext)
    hidden = (gate["reason"] if sig and not gate["allowed"] else ext["text"] if sig and ext else None)
    out = {"signal": sig, "shown": shown, "hidden_reason": hidden, "weekly_zone": near_w}
    if shown and near_w:
        room = weekly_room(r)
        if room is not None and room["room_r"] < min_room_r:
            out["note"] = (f"ติดแนวต้านรายสัปดาห์ ${room['res_lo']:,.2f} (ห่าง {room['room_pct']:.1f}%) — "
                           f"กำไรถึงแนวต้าน {room['room_r']:.1f}R น้อยกว่าที่เสี่ยง")
        else:
            out["grade"] = "⭐"
        if room is not None:
            out["room_r"] = round(room["room_r"], 2)
    return out


def _f(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def entry_plan(r: dict, cfg: dict) -> dict | None:
    """ไม่ไล่ราคา — รอย่อ (user 24 Dec 2026, claude/no-chase-rule.md): every long-term add is a LIMIT at a support,
    never a buy-stop above yesterday's high. Called after daily_entry, level_zones, ema21 and atr are known.
      buy_at   = top of the weekly support zone for a weekly-zone (⭐/weekly_support) entry, else top of daily S1
                 (or EMA21 when that is higher and still under price) · price already inside/under the zone → price now
      chase    = price has run away from that support: (a) > max_atr_above_zone × ATR above the zone top, or
                 (b) > max_atr_above_ema21 × ATR above EMA21, or (c) room to the daily R1 < min_room_r_daily × R
    A chase hides today's buy point (shown False → 🟡 รอย่อ) but keeps the plan, so the size is still computed for
    when price comes back. Returns the plan (also stored as daily_entry["entry"]) or None (rule off / no buy point)."""
    ec = (cfg or {}).get("entry") or {}
    de = r.get("daily_entry")
    if de and de.get("mode") == "weekly":       # แบบผสม: the weekly plan already set the limit (weekly_entry)
        return de.get("entry")
    if not ec.get("no_chase", True) or not de or not de.get("shown"):
        return None
    p, atr, e21 = _f(r.get("p")), _f(r.get("atr")), _f(r.get("ema21"))
    if not p or p <= 0:
        return None
    wk, lz = r.get("weekly_levels") or {}, r.get("level_zones") or {}
    weekly = bool(de.get("weekly_zone") or de.get("signal") == "weekly_support") and wk.get("support")
    zone = wk.get("support") if weekly else lz.get("S1")
    hi = _f((zone or {}).get("hi"))
    if hi is None:
        return None
    where = "แนวรับรายสัปดาห์" if weekly else "แนวรับรายวัน"
    buy = hi
    if not weekly and e21 is not None and hi < e21 < p:
        buy, where = e21, "EMA21"
    now = p <= buy
    if now:
        buy = p
    why = []
    if not now and atr:
        k = (p - buy) / atr
        if k > float(ec.get("max_atr_above_zone", 0.5)):
            why.append(f"เหนือ{where} {k:.1f}×ATR")
    if not now and atr and e21 is not None and (p - e21) / atr > float(ec.get("max_atr_above_ema21", 1.0)):
        why.append(f"เหนือ EMA21 {(p - e21) / atr:.1f}×ATR")
    r1, stop = _f((lz.get("R1") or {}).get("lo")), _f(r.get("stop"))
    if r1 is not None and r1 > p and stop is not None and stop < p:
        room = (r1 - p) / (p - stop)
        if room < float(ec.get("min_room_r_daily", 0.5)):
            why.append(f"ใกล้แนวต้านรายวัน ${r1:,.2f} ({room:.1f}R)")
    if why and now:                              # in the zone but right under resistance → bid the zone's middle
        lo = _f((zone or {}).get("lo"))
        if lo is not None and lo < p:
            buy, now = (lo + min(hi, p)) / 2, False
    out = {"buy_at": round(buy, 2), "at_market": now, "zone": where, "chase": bool(why),
           "why": " · ".join(why) or None}
    out["text"] = ("ซื้อได้ที่ราคาตอนนี้ (อยู่ในโซน" + where + ")" if now else
                   f"ตั้งซื้อที่ ${buy:,.2f} ({where}, รอย่อ)")
    if why:
        out["text"] = f"ราคาวิ่งไปแล้ว ({out['why']}) — ไม่ไล่ราคา · {out['text']}"
        de["shown"] = False
        de["hidden_reason"] = out["text"]
    de["entry"] = out
    return out


def _dm(d) -> str:
    import datetime as _dt
    d = _dt.date.fromisoformat(str(d)[:10])
    return f"{d.day}/{d.month}"


def weekly_plan(dec: dict | None, gate: dict | None) -> dict:
    """แบบผสม (user 25 Dec 2026; claude/entry-backtest-2026-12-20.md round 2): the add is decided ONCE A WEEK on the
    close of the last completed week, and its limit stays good all of the next week (Mon–Fri).
      dec = {"fri", "close", "wk_support": {lo, hi} | None, "wk_near", "sma10w", "sma30w"} — all as of that Friday
      no plan when the gate does not allow adds or price was stretched that Friday (gate.extended)
      in the weekly support zone at the close (near and close ≤ zone top) → limit = zone top, buy now  · ⭐ 1/2
      otherwise limit = the higher of the weekly support top below the close (⭐ 1/2) and the 10-week line below the
      close when it is at/above the 30-week line (🟢 1/3) — bought the first day the low reaches it
    Returns {"lim", "kind", "where", "in_zone", "fri", "valid_to"} or {"none": reason}."""
    import datetime as _dt
    g = gate or {}
    if not g.get("allowed"):
        return {"none": g.get("reason") or "ยังไม่ผ่านเกณฑ์เติม"}
    if g.get("extended"):
        return {"none": g["extended"].get("text") or "ราคายืด — รอย่อ"}
    if not dec or not _f(dec.get("close")):
        return {"none": "ข้อมูลสัปดาห์ที่แล้วไม่พอ"}
    c = _f(dec["close"])
    hi = _f((dec.get("wk_support") or {}).get("hi"))
    s10, s30 = _f(dec.get("sma10w")), _f(dec.get("sma30w"))
    fri = _dt.date.fromisoformat(str(dec["fri"])[:10])
    base = {"fri": fri.isoformat(), "valid_to": (fri + _dt.timedelta(days=7)).isoformat()}
    if dec.get("wk_near") and hi is not None and c <= hi:
        return {**base, "lim": round(hi, 2), "kind": "star", "where": "แนวรับรายสัปดาห์", "in_zone": True}
    levels = []
    if hi is not None and hi < c:
        levels.append((hi, "star", "แนวรับรายสัปดาห์"))
    if s10 is not None and s30 is not None and s10 >= s30 and s10 < c:
        levels.append((s10, "normal", "เส้น 10 สัปดาห์"))
    if not levels:
        return {"none": "ไม่มีแนวรับรายสัปดาห์หรือเส้น 10 สัปดาห์ใต้ราคา — รอแผนสัปดาห์หน้า"}
    lim, kind, where = max(levels, key=lambda x: x[0])
    return {**base, "lim": round(lim, 2), "kind": kind, "where": where, "in_zone": False}


def weekly_entry(r: dict, plan: dict | None, low_since: float | None = None, bought_on: str | None = None) -> dict:
    """daily_entry for the weekly mode (entry.mode: weekly). Same keys as daily_entry so labels, sizing, INVEST_GATE
    and the no-chase stats keep working:
      price at/below the week's limit → shown (buy at the price now; ⭐ when the limit is the weekly zone)
      above it → not shown, entry.chase True (= waiting at the limit: size still computed, "รอย่อ:")
      already bought this week (a BUY in trades.csv since Monday) → no more adds until the next plan (Saturday)
    low_since = lowest low since the plan week began (information: plan.touched)."""
    wk = r.get("weekly_levels") or {}
    out = {"mode": "weekly", "signal": None, "shown": False, "hidden_reason": None, "weekly_zone": bool(wk.get("near"))}
    if not plan or plan.get("none") or not plan.get("lim"):
        out["hidden_reason"] = (plan or {}).get("none")
        return out
    lim, where, to = float(plan["lim"]), plan["where"], _dm(plan["valid_to"])
    out["signal"] = "weekly_support" if plan["kind"] == "star" else "sma10w"
    out["plan"] = dict(plan, touched=bool(low_since is not None and low_since <= lim))
    if plan["kind"] == "star":
        out["grade"] = "⭐"
    if bought_on:
        txt = f"ซื้อแล้วสัปดาห์นี้ ({_dm(bought_on)}) — ไม้ถัดไปรอแผนวันเสาร์"
        out["hidden_reason"] = txt
        out["entry"] = {"buy_at": round(lim, 2), "limit": round(lim, 2), "at_market": False, "zone": where,
                        "chase": False, "done": True, "why": None, "valid_to": plan["valid_to"], "text": txt}
        return out
    p = _f(r.get("p"))
    now = p is not None and p <= lim
    out["shown"] = now
    e = {"buy_at": round(p if now else lim, 2), "limit": round(lim, 2), "at_market": now, "zone": where,
         "chase": not now, "why": None if now else "รอราคาลงมาถึงราคาตั้งซื้อของสัปดาห์", "valid_to": plan["valid_to"]}
    e["text"] = (f"ซื้อได้ที่ราคาตอนนี้ (ไม่เกินราคาตั้งซื้อ ${lim:,.2f} ที่{where} · แผนถึงศุกร์ {to})" if now else
                 f"ตั้งซื้อที่ ${lim:,.2f} ({where}, รอย่อ · ตั้งค้างได้ถึงศุกร์ {to})")
    if not now:
        out["hidden_reason"] = e["text"]
    out["entry"] = e
    return out


def sell_plan(r: dict, cfg: dict) -> dict | None:
    """Price to sell at when a sell is due (Weights ก, trend broken ค, trimming tier C) — the mirror of entry_plan:
    sell into a bounce, not into a drop. sell_at = the nearer of the daily R1 bottom and EMA21 that is above price;
    price already at/over R1 → sell now · price fallen > sell_crash_atr_below_ema21 × ATR under EMA21 → "just fell
    hard, don't sell today". ข (stretched, weekly RSI hot) is a sale into strength and sells at the price now —
    callers decide which rule applies. Returns {sell_at, now, crash, text} or None."""
    ec = (cfg or {}).get("entry") or {}
    if not ec.get("no_chase", True):
        return None
    p, atr, e21 = _f(r.get("p")), _f(r.get("atr")), _f(r.get("ema21"))
    if not p or p <= 0:
        return None
    r1 = _f(((r.get("level_zones") or {}).get("R1") or {}).get("lo"))
    cands = [x for x in (r1, e21) if x is not None and x > p]
    crash = bool(atr and e21 is not None and (e21 - p) / atr > float(ec.get("sell_crash_atr_below_ema21", 1.5)))
    if r1 is not None and p >= r1:
        tgt, now = p, True
    elif cands:
        tgt, now = min(cands), False
        cap = float(ec.get("max_sell_atr_above", 2.0))
        if atr and tgt > p + cap * atr:            # far resistance: a realistic bounce, not a full retrace
            tgt = p + cap * atr
    else:
        tgt, now = p, True
    if now and not crash:
        text = "ขายได้ที่ราคาตอนนี้"
    else:
        lab = ("EMA21" if e21 is not None and abs(tgt - e21) < 1e-9 else
               "แนวต้านรายวัน" if r1 is not None and abs(tgt - r1) < 1e-9 else f"เด้ง {ec.get('max_sell_atr_above', 2.0):g}×ATR")
        text = (("ราคาเพิ่งร่วงแรง — ไม่ขายวันนี้ · " if crash else "") +
                (f"ตั้งขายที่ ${tgt:,.2f} ({lab}, ขายตอนเด้ง)" if not now else "รอเด้งก่อนขาย"))
    return {"sell_at": round(tgt, 2), "now": now and not crash, "crash": crash, "text": text}


def no_chase_track(rows: dict, state: dict, as_of: str, bar_complete: bool, total_usd: float, cfg: dict) -> dict:
    """ไม่ไล่ราคา — ตัววัด (claude/no-chase-rule.md ข้อ 4). Updates `state` in place (cache/no_chase_state.json):
      open[T] = a chase seen (buy_at, close, since) → filled when a later bar's low ≤ buy_at, missed after
                `track_days` bars without it (missed % = close then vs close when it started)
      wait[T] = first date a buy-allowed holding had no buy point shown (chase, no signal or stretched) —
                reset when a buy point shows again
    Counts each new completed bar once (state.last). Returns meta.no_chase = {filled, missed, open, missed_avg_pct,
    waiting_long: [tier A waiting ≥ wait_weeks with weight < half the target], text}."""
    ec = (cfg or {}).get("entry") or {}
    days, wk = int(ec.get("track_days", 20)), float(ec.get("wait_weeks", 6))
    caps = ((cfg or {}).get("sizing") or {}).get("tier_cap_pct") or {}
    st_open, st_wait, done = state.setdefault("open", {}), state.setdefault("wait", {}), state.setdefault("done", [])
    new_bar = bar_complete and state.get("last") != as_of
    for t, r in rows.items():
        nc = r.get("_nc") or {}
        de, g = r.get("daily_entry") or {}, r.get("add_gate") or {}
        e = de.get("entry") or {}
        if new_bar:
            o, closed = st_open.get(t), False
            if o:
                o["bars"] = o.get("bars", 0) + 1
                low = nc.get("low")
                if low is not None and low <= o["buy_at"]:
                    done.append({"t": t, "since": o["since"], "buy_at": o["buy_at"], "filled": True, "bars": o["bars"],
                                 "on": as_of})
                    st_open.pop(t)
                    closed = True
                elif o["bars"] >= days:
                    chg = (r["p"] / o["close"] - 1) * 100 if r.get("p") and o.get("close") else None
                    done.append({"t": t, "since": o["since"], "buy_at": o["buy_at"], "filled": False, "bars": o["bars"],
                                 "chg_pct": None if chg is None else round(chg, 2), "on": as_of})
                    st_open.pop(t)
                    closed = True
            if e.get("chase") and t not in st_open and not closed:
                st_open[t] = {"since": as_of, "buy_at": e["buy_at"], "close": r.get("p"), "bars": 0}
        if g.get("allowed") and not de.get("shown"):
            st_wait.setdefault(t, as_of)
        else:
            st_wait.pop(t, None)
    for t in [t for t in st_open if t not in rows]:
        st_open.pop(t)
    for t in [t for t in st_wait if t not in rows]:
        st_wait.pop(t)
    if new_bar:
        state["last"] = as_of
    del done[:-200]
    fil = [d for d in done if d["filled"]]
    mis = [d for d in done if not d["filled"]]
    avg = round(sum(d["chg_pct"] for d in mis if d.get("chg_pct") is not None) / max(1, len(mis)), 2) if mis else None
    import datetime as _dt
    today = _dt.date.fromisoformat(as_of)
    long = []
    for t, since in st_wait.items():
        r = rows.get(t) or {}
        if r.get("tier") != "A" or not total_usd:
            continue
        weeks = (today - _dt.date.fromisoformat(since)).days / 7
        w, cap = (r.get("value") or 0) / total_usd * 100, float(caps.get("A", 8.0))
        if weeks >= wk and w < cap / 2:
            long.append({"t": t, "weeks": round(weeks, 1), "weight_pct": round(w, 2), "target_pct": cap})
    long.sort(key=lambda x: -x["weeks"])
    txt = (f"ไม่ไล่ราคา: ได้ราคา {len(fil)}/{len(fil) + len(mis)} ครั้ง · พลาด (ราคาไม่ย่อใน {days} วัน) {len(mis)} ครั้ง"
           + (f" เฉลี่ย {avg:+.1f}%" if avg is not None else "") + f" · กำลังรอ {len(st_open)} ตัว")
    if not done:
        txt = f"ไม่ไล่ราคา: เริ่มเก็บสถิติแล้ว · กำลังรอ {len(st_open)} ตัว (ยังไม่มีไม้ที่ครบ {days} วัน)"
    return {"filled": len(fil), "missed": len(mis), "open": len(st_open), "missed_avg_pct": avg,
            "waiting_long": long, "text": txt,
            "waiting_long_text": [f"{x['t']} รอย่อมา {x['weeks']:g} สัปดาห์ ราคาไม่ย่อ (น้ำหนัก {x['weight_pct']:g}% "
                                  f"จากเป้า {x['target_pct']:g}%) — ทบทวนว่าจะคงกฎรอย่อหรือไม่" for x in long]}


def weekly_room(r: dict) -> dict | None:
    """Distance from price to the bottom of the next weekly resistance zone, in units of the weekly-zone risk
    (price − weekly stop). None when there is no resistance above, no stop or no price."""
    wk = r.get("weekly_levels") or {}
    res, stop, p = wk.get("resistance"), wk.get("stop"), r.get("p")
    if not res or stop is None or p is None or p <= stop:
        return None
    return {"res_lo": res["lo"], "room_pct": (res["lo"] / p - 1) * 100, "room_r": (res["lo"] - p) / (p - stop)}


def position_size(r: dict, total_usd: float | None, cfg: dict, ctx: dict | None = None) -> dict | None:
    """How much to add when a buy point is shown (daily_entry.shown). config.yaml → sizing.method:
      "target_weight" (default, long-term portfolio): each stock has a target weight = its tier's % of the portfolio
         (stocks + cash + gold). An add buys a tranche of the room left to that target: ⭐ 1/2, 🟢 1/3,
         ไม้เล็ก (little room to the weekly resistance) 1/6. The stop is only a review point (จุดทบทวน), not a size input.
      "risk": lose at most risk_pct of the portfolio if the stop hits (half size when ไม้เล็ก), capped by the tier %.
    Stop = the weekly-zone stop for a weekly_support signal, otherwise the daily stop.
    Returns None when nothing is shown or the inputs are missing."""
    sc = cfg.get("sizing") or {}
    if sc.get("method", "target_weight") == "target_weight":
        return _size_target_weight(r, total_usd, sc, ctx or {})
    de, g = r.get("daily_entry") or {}, r.get("add_gate") or {}
    p = r.get("p")
    if not sc.get("enabled", True) or not de.get("shown") or not g.get("allowed") or g.get("extended"):
        return None
    if not total_usd or p is None or p <= 0:
        return None
    wk = r.get("weekly_levels") or {}
    stop = wk.get("stop") if de.get("signal") == "weekly_support" and wk.get("stop") else r.get("stop")
    if stop is None or stop >= p:
        return None
    rps = p - float(stop)
    risk_usd = total_usd * float(sc.get("risk_pct", 0.25)) / 100
    half = bool(de.get("note")) and float(sc.get("low_room_mult", 0.5)) < 1
    usd = risk_usd / rps * p * (float(sc.get("low_room_mult", 0.5)) if half else 1.0)
    caps = sc.get("tier_cap_pct") or {}
    cap_pct = caps.get(r.get("tier") or "", sc.get("default_cap_pct", 5.0))
    room_usd = total_usd * float(cap_pct) / 100 - (r.get("value") or 0)
    limited = "risk"
    if room_usd <= 0:
        usd, limited = 0.0, "full"
    elif usd > room_usd:
        usd, limited = room_usd, "cap"
    out = {"usd": round(usd, 2), "shares": round(usd / p, 2), "stop": round(float(stop), 2),
           "risk_usd": round(usd / p * rps, 2), "risk_pct_px": round(rps / p * 100, 1),
           "cap_pct": float(cap_pct), "limited_by": limited, "half": half}
    out["text"] = size_text(out)
    return out


def role_of(r: dict, any_roles: bool = True) -> str:
    """core / div / out for sizing and the take-profit rules. Since 18 Dec 2026 the row's "role" is derived from the
    tier (role_from_tier — the meta.csv role column is no longer used): A = core, B/EC = div, C/ET = out.
    No roles set anywhere (any_roles False) → every holding counts as core; a blank role → out."""
    if not any_roles:
        return "core"
    role = (r.get("role") or "").strip().lower()
    return role if role in ("core", "div") else "out"


def role_from_tier(tier: str | None) -> str | None:
    """Tier-only portfolio (user 18 Dec 2026): A → core (add, never forced to sell), B and broad ETFs (EC, e.g. SMH)
    → div (add, halve on a broken weekly trend), C and theme ETFs (ET) → out (no adds, first to cut when a group is
    over its cap, sell on the bounce when the weekly trend breaks)."""
    t = (tier or "").strip().upper()
    return {"A": "core", "B": "div", "EC": "div"}.get(t)


def _biz_days(a, b) -> int:
    """Weekdays from date a (excluded) to date b (included); negative when b is before a."""
    import numpy as np
    return int(np.busday_count(a, b)) + (1 if np.is_busday(b) else 0) if b >= a else -1


def _size_target_weight(r: dict, total_usd: float | None, sc: dict, ctx: dict | None = None) -> dict | None:
    """ctx: {"group_usd": {group: value held}, "as_of": "YYYY-MM-DD"} — for the group cap and the earnings rule."""
    ctx = ctx or {}
    de, g = r.get("daily_entry") or {}, r.get("add_gate") or {}
    p = r.get("p")
    plan = de.get("entry") or {}
    waiting = bool(plan.get("chase"))           # ไม่ไล่ราคา: no buy today, size kept for when price comes back
    if not sc.get("enabled", True) or not (de.get("shown") or waiting) or not g.get("allowed") or g.get("extended"):
        return None
    if not total_usd or p is None or p <= 0:
        return None
    if plan.get("buy_at"):                      # shares at the limit price, not at today's close
        p = float(plan["buy_at"])
    caps = sc.get("tier_cap_pct") or {}
    target = float(caps.get(r.get("tier") or "", sc.get("default_cap_pct", 5.0)))
    held = float(r.get("value") or 0)
    room = total_usd * target / 100 - held
    tr = sc.get("tranche") or {}
    star, small = de.get("grade") == "⭐", bool(de.get("note"))
    kind = "star" if star else "small" if small else "normal"
    frac = float(tr.get(kind, {"star": 0.5, "normal": 1 / 3, "small": 1 / 6}[kind]))
    wk = r.get("weekly_levels") or {}
    stop = wk.get("stop") if de.get("signal") == "weekly_support" and wk.get("stop") else r.get("stop")
    stop = float(stop) if stop is not None and stop < p else None
    min_usd = float(sc.get("min_usd", 20))
    earn = None                                # earnings within N trading days → warn + half size
    ed, as_of = r.get("earnings_date"), ctx.get("as_of")
    if ed and as_of:
        try:
            import datetime as _dt
            d0, d1 = _dt.date.fromisoformat(str(as_of)[:10]), _dt.date.fromisoformat(str(ed)[:10])
            n = _biz_days(d0, d1)
            if 0 <= n <= int(sc.get("earnings_days", 5)):
                earn = d1.isoformat()
        except (TypeError, ValueError):
            pass
    if room < min_usd:
        usd, limited = 0.0, "full"
    else:
        usd = room * frac
        limited = "tranche"
        if earn:
            usd *= float(sc.get("earnings_mult", 0.5))
        if usd < min_usd:                      # tiny tranche → just fill what's left
            usd, limited = (room, "fill") if not earn else (usd, "tranche")
    role = role_of(r, bool(ctx.get("any_roles")))
    if role == "out" and usd > 0:
        usd, limited = 0.0, "out_of_plan"
    gcaps, grp = sc.get("group_cap_pct") or {}, r.get("group")
    gcap = gcaps.get(grp) if grp else None
    groom = None
    if gcap is not None and usd > 0:          # group cap: the whole business group stays under its % of the portfolio
        base = ctx.get("group_plan_usd") if role != "out" and ctx.get("group_plan_usd") is not None else ctx.get("group_usd")
        groom = total_usd * float(gcap) / 100 - float((base or {}).get(grp, held))
        if groom < min_usd:
            usd, limited = 0.0, "group_full"
        elif usd > groom:
            usd, limited = groom, "group"
    swap = 0.0                                # A/B first: room taken from tier C/ETF holdings → sell those alongside
    if gcap is not None and usd > 0 and role != "out" and ctx.get("group_plan_usd") is not None:
        swap = float((ctx.get("group_usd") or {}).get(grp, held)) + usd - total_usd * float(gcap) / 100
    out = {"method": "target_weight", "usd": round(usd, 2), "shares": round(usd / p, 2), "kind": kind,
           "fraction": round(frac, 3), "target_pct": target, "cap_pct": target,
           "weight_pct": round(held / total_usd * 100, 2), "room_usd": round(max(room, 0.0), 2),
           "stop": round(stop, 2) if stop is not None else None,
           "risk_pct_px": round((p - stop) / p * 100, 1) if stop is not None else None,
           "risk_usd": round(usd / p * (p - stop), 2) if stop is not None else None,
           "limited_by": limited, "half": kind == "small"}
    if earn:
        out["earnings"] = earn
    if gcap is not None:
        out.update({"group": grp, "group_cap_pct": float(gcap),
                    "group_room_usd": round(max(groom, 0.0), 2) if groom is not None else None})
    if swap >= min_usd:
        out["swap_usd"] = round(min(swap, usd), 2)
    if plan.get("text"):
        out["buy_at"], out["waiting"], out["entry_text"] = plan.get("buy_at"), waiting, plan["text"]
    out["text"] = size_text(out)
    return out


_FRAC_TH = {"star": "1/2", "normal": "1/3", "small": "1/6"}


def size_text(sz: dict) -> str:
    """One Thai line, e.g. "⭐ ไม้ 1/2 ~$443 (0.98 หุ้น) · น้ำหนัก 3.6% → เป้า 8% · จุดทบทวน $422.14 (−6.2%)"."""
    if sz.get("method") == "target_weight":
        if sz["limited_by"] == "full":
            return f"ถึงน้ำหนักเป้า {sz['target_pct']:g}% ของพอร์ตแล้ว — ไม่เติม"
        if sz["limited_by"] == "out_of_plan":
            return "tier C/ETF ธีม — ไม่เติม (ลดตอนเด้งตามแผนพอร์ต)"
        if sz["limited_by"] == "group_full":
            return f"กลุ่ม {sz.get('group')} เต็มเพดาน {sz.get('group_cap_pct', 0):g}% ของพอร์ตแล้ว — ไม่เติม"
        head = {"star": "⭐ ", "small": "", "normal": ""}[sz["kind"]]
        word = "ไม้เล็ก" if sz["kind"] == "small" else "ไม้"          # "ไม้เล็ก 1/6", not "ไม้เล็ก ไม้ 1/6"
        part = "ไม้สุดท้าย" if sz["limited_by"] == "fill" else f"{word} {_FRAC_TH[sz['kind']]}"
        rv = (f" · จุดทบทวน ${sz['stop']:,.2f} (−{sz['risk_pct_px']:g}%)" if sz.get("stop") is not None else "")
        if sz.get("earnings"):
            part += " ครึ่งไม้"
        if sz["limited_by"] == "group":
            part += f" (ชนเพดานกลุ่ม {sz.get('group')} {sz.get('group_cap_pct', 0):g}%)"
        warn = ""
        if sz.get("earnings"):
            d = sz["earnings"]
            warn = f"⚠️ งบออก {int(d[8:10])}/{int(d[5:7])} — ไม่ควรเติมก่อนงบ ถ้าเติม: "
        sw = (f" · กลุ่ม {sz.get('group')} เกินเพดาน: ขาย tier C/ETF ธีมในกลุ่ม ~${sz['swap_usd']:,.0f} คู่กัน"
              if sz.get("swap_usd") else "")
        pre = ("รอย่อ: " if sz.get("waiting") else "")
        at = ""
        if sz.get("buy_at") is not None:
            at = (" · ซื้อได้ที่ราคาตอนนี้" if "ราคาตอนนี้" in (sz.get("entry_text") or "")
                  else f" · ตั้งซื้อที่ ${sz['buy_at']:,.2f}")
        return (f"{warn}{pre}{head}{part} ~${sz['usd']:,.0f} ({sz['shares']:g} หุ้น){at} · "
                f"น้ำหนัก {sz['weight_pct']:g}% → เป้า {sz['target_pct']:g}%{rv}{sw}")
    if sz["limited_by"] == "full":
        return f"เต็มเพดาน {sz['cap_pct']:g}% ของพอร์ตแล้ว — ไม่เติม"
    head = "ไม้เล็ก " if sz["half"] else ""
    cap = f" (ชนเพดาน {sz['cap_pct']:g}%)" if sz["limited_by"] == "cap" else ""
    return (f"{head}~${sz['usd']:,.0f} ({sz['shares']:g} หุ้น){cap} · "
            f"ถ้าหลุด stop ${sz['stop']:,.2f} เสีย ~${sz['risk_usd']:,.0f}")
