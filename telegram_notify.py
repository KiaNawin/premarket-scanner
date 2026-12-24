#!/usr/bin/env python3
"""
Telegram reporting for both scanners.

Message format (one message per scheduled cycle, split automatically if > 4096 chars):

    [Scanner A: Pre-market Gappers]
    <list of gappers>

    [Scanner B: Trend-join Long Hits]
    <trade setups>

Env vars:
    TELEGRAM_BOT_TOKEN   token from @BotFather
    TELEGRAM_CHAT_ID     your chat id (or a group/channel id)

Quick test:
    python telegram_notify.py --test
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import sys
import time

import requests

def load_dotenv(path: str | None = None) -> None:
    """Load KEY=VALUE lines from a .env file next to this script (real env vars take priority)."""
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and v and not os.environ.get(k):
                os.environ[k] = v


load_dotenv()

HEADER_A = "[Scanner A: หุ้น gap ก่อนตลาดเปิด]"
HEADER_B = "[Scanner B: Trend-join Long — สัญญาณทะลุ]"
HEADER_PB = "[ข้อ A: ย่อลงแนวรับ — หุ้นโมเมนตัม]"
TG_LIMIT = 4096
MAX_A_ROWS = 30

_FAIL_LABELS = {
    "price_above_yesterday_high": "< high เมื่อวาน",
    "yesterday_close_above_sma": "< SMA200",
    "price_above_premarket_high": "< high ก่อนเปิด",
    "price_above_high_of_day": "< high ของวัน",
}
_LEVEL_TH = {"ema9": "EMA9", "ema21": "EMA21", "retest": "แนวเดิม (retest)"}
_EXIT_TH = {"stop": "โดน stop", "close": "ปิดตอนตลาดปิด"}


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=False)


def _money(x) -> str:
    if x is None:
        return "—"
    return f"${x:,.3f}" if abs(x) < 10 else f"${x:,.2f}"     # 3 decimals under $10 so small stops stay visible


def _vol(v) -> str:
    if v is None:
        return "n/a"
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f}M"
    if v >= 1_000:
        return f"{v / 1_000:.0f}K"
    return str(v)


def _cap(c) -> str:
    if not c:
        return "n/a"
    return f"${c / 1e12:.2f}T" if c >= 1e12 else f"${c / 1e9:.1f}B" if c >= 1e9 else f"${c / 1e6:.0f}M"


def _exit_th(reason: str) -> str:
    reason = str(reason)
    if reason.startswith("target"):
        return "ถึงเป้า " + reason.split(" ", 1)[-1]
    return _EXIT_TH.get(reason, reason)


# --------------------------------------------------------------------------- #
# Section builders
# --------------------------------------------------------------------------- #
def section_a(payload: dict | None, note: str | None = None, held: set | None = None) -> str:
    """held = tickers in the Dime portfolio (from INVEST_GATE) → marked 📌 and listed first."""
    held = held or set()
    lines = [HEADER_A]
    if payload is None:
        lines.append(_e(note or "วันนี้ยังไม่มีผลสแกนก่อนตลาดเปิด"))
        return "\n".join(lines)

    c = payload.get("criteria", {})
    lines.append(f"🕒 สแกน {payload.get('scan_time_et', '?')} ET · {payload.get('scan_date', '')}"
                 + (f" · {_e(note)}" if note else ""))
    lines.append(f"เกณฑ์: gap &gt;{c.get('min_gap_pct', 5):g}% · ราคา &gt;${c.get('min_price', 3):g} · "
                 f"vol ก่อนเปิด &gt;{_vol(c.get('min_premarket_volume', 50000))}"
                 + (f" · มูลค่าตลาด ≥{_cap(c['min_market_cap'])}" if c.get("min_market_cap") else ""))
    f = payload.get("funnel") or {}
    if f:
        steps = [f"{f.get('universe', 0):,} ตัว"]
        if f.get("prefilter") is not None:
            steps.append(f"ขึ้น≥4%: {f['prefilter']}")
        steps += [f"gap&gt;{c.get('min_gap_pct', 5):g}%: {f.get('gap', 0)}", f"ราคา&gt;${c.get('min_price', 3):g}: {f.get('gap_price', 0)}"]
        if f.get("mcap") is not None:
            steps.append(f"≥{_cap(c.get('min_market_cap'))}: {f['mcap']}")
        if f.get("volume_source") != "unavailable":
            steps.append(f"vol ก่อนเปิด: {f.get('passed', 0)}")
        lines.append("🔎 " + " → ".join(steps))
        if f.get("volume_source") == "unavailable":
            lines.append("⚠️ ไม่มีข้อมูล vol ก่อนเปิด — รายชื่อด้านล่างยังไม่ได้กรองด้วย volume")
        elif f.get("volume_source") == "nasdaq":
            lines.append("ℹ️ vol ก่อนเปิดจาก Nasdaq (Yahoo ไม่มีข้อมูล)")
    results = payload.get("results", [])
    if not results:
        lines.append("ไม่มีหุ้นผ่านเกณฑ์")
        return "\n".join(lines)

    lines.append("")
    results = sorted(results, key=lambda r: r["ticker"] not in held)          # stable: holdings first
    for i, r in enumerate(results[:MAX_A_ROWS], 1):
        lines.append(f"{i}. {'📌 ' if r['ticker'] in held else ''}<b>{_e(r['ticker'])}</b> {_money(r.get('price'))} "
                     f"<b>{r.get('gap_pct', 0):+.2f}%</b> · vol ก่อนเปิด {_vol(r.get('premarket_volume'))}"
                     + (f" · {_cap(r['market_cap'])}" if r.get("market_cap") else ""))
        if r.get("catalyst"):
            lines.append(f"   📰 {_e(r['catalyst'])}")
    if len(results) > MAX_A_ROWS:
        lines.append(f"…และอีก {len(results) - MAX_A_ROWS} ตัว (ดูในไฟล์ JSON)")
    return "\n".join(lines)


def _plan_lines(p: dict) -> list[str]:
    tg = " · ".join(f"{k} {_money(v)}" for k, v in p["targets"].items())
    out = [f"   🛑 Stop {_money(p['stop'])} (−{_money(p['risk_per_share'])}, {p['stop_pct']:.1f}%) · 🎯 {tg}"]
    size = f"   📦 {p['shares']:,} หุ้น ≈ ${p['position_usd']:,.0f} · เสี่ยง ${p['risk_usd']:,.0f}"
    if p.get("size_capped"):
        size += " (จำกัดตามขนาดสูงสุด)"
    out.append(size)
    if p.get("wide_stop"):
        out.append("   ⚠️ Stop กว้าง — ควรลดขนาด")
    return out


def setup_lines(r: dict) -> list[str]:
    """Trade-setup block for one valid Trend-join Long entry (with trade plan if r['plan'] is set)."""
    sig_t = (r.get("signal_time_et") or "")[-5:]
    out = [f"✅ <b>{_e(r['ticker'])}</b> — เข้าซื้อ (ทะลุ) {_money(r.get('entry_price'))} เวลา {sig_t} ET"]
    p = r.get("plan")
    if p:
        out += _plan_lines(p)
        out.append(f"   จุดทะลุ {_money(p['breakout_level'])} ({_e(p['breakout_name'])})"
                   + (f" · ATR {_money(p['atr14'])}" if p.get("atr14") else "")
                   + f" · Gap {r.get('gap_pct') or 0:+.2f}%"
                   + (f" · มูลค่า {_cap(r['market_cap'])}" if r.get("market_cap") else ""))
    else:
        out += [
            f"   High เมื่อวาน {_money(r.get('yesterday_high'))} · High ก่อนเปิด {_money(r.get('premarket_high'))} · "
            f"High ของวัน {_money(r.get('hod_before_signal'))} · SMA200 {_money(r.get('sma200'))}",
            f"   ล่าสุด {_money(r.get('last_price'))} · Gap {r.get('gap_pct') or 0:+.2f}%",
        ]
    sp = r.get("swing_plan")
    if sp and p and (p.get("targets") or {}).get("2R"):
        out.append(f"   🧪 ทดสอบเงา: stop/ขนาดเดียวกับแผนนี้ · ถึง 2R {_money(p['targets']['2R'])} ขายครึ่ง แล้วเลื่อน stop ไปทุน "
                   "· ที่เหลือถือจนปิดต่ำกว่า EMA9")
    if r.get("catalyst"):
        out.append(f"   📰 {_e(r['catalyst'])}")
    return out


def pullback_lines(r: dict, header: bool = True) -> list[str]:
    """Block for one ข้อ A signal: momentum stock pulled back to support, 5-min close over the previous high."""
    p = r.get("plan") or {}
    lvl = _LEVEL_TH.get(r.get("level_name"), r.get("level_name"))
    also = [_LEVEL_TH.get(x, x) for x in r.get("also_levels") or []]
    sig_t = r.get("entry_et") or (r.get("signal_time_et") or "")[-5:]
    out = []
    if header:
        out.append(f"🎯 <b>{_e(r['ticker'])}</b> — เข้าซื้อ (ย่อลงแนวรับ) {_money(r.get('entry_price'))} เวลา {sig_t} ET")
    else:
        out.append(f"   🎯 ย่อลงแนวรับด้วย: เข้า {_money(r.get('entry_price'))} เวลา {sig_t} ET")
    out.append(f"   แนวรับ {_e(lvl)} {_money(r.get('level'))}" + (f" (+{', '.join(also)})" if also else "")
               + f" · ย่อมาแตะ {r.get('touch_et', '?')} · แท่ง 5 นาทีปิดเหนือ high แท่งก่อน {_money(r.get('prev_bar_high'))}")
    if p:
        out += _plan_lines(p)
    bits = []
    if r.get("ret_3m") is not None:
        bits.append(f"3 เดือน {r['ret_3m']:+.0f}%")
    if r.get("rank"):
        bits.append(f"top {r['rank']}%")
    bits.append({"base": "ฐานแน่น", "retest": "retest ครั้งแรก"}.get(r.get("setup"), "ยังไม่มี setup รายวัน"))
    if r.get("atr14"):
        bits.append(f"ATR {_money(r['atr14'])}")
    if r.get("market_cap"):
        bits.append(f"มูลค่า {_cap(r['market_cap'])}")
    out.append("   " + " · ".join(bits))
    if r.get("last_price") is not None and r.get("entry_price") and abs(r["last_price"] - r["entry_price"]) > 1e-9:
        out.append(f"   ราคาล่าสุด {_money(r['last_price'])} ({r.get('last_bar_et', '')} ET)")
    return out


def section_pb(pb: dict | None) -> str:
    """Short status of ข้อ A for the silent 30-min report."""
    lines = [HEADER_PB]
    if not pb:
        return ""
    if pb.get("error"):
        lines.append(f"⚠️ {_e(pb['error'])}")
        return "\n".join(lines)
    ev = pb.get("evaluated", [])
    sig = [r for r in ev if r.get("signal")]
    near = [r for r in ev if not r.get("signal") and r.get("near_now")]
    lines.append(f"🕒 เช็ก {pb.get('check_time_et', '?')} ET · เฝ้า {pb.get('watch', 0)} ตัว "
                 f"(รายชื่อ {pb.get('as_of')}) · สัญญาณวันนี้ {len(sig)}")
    for r in sig:
        lines.append(f"🎯 {_e(r['ticker'])} {_money(r.get('entry_price'))} @ {r.get('entry_et') or (r.get('signal_time_et') or '')[-5:]} "
                     f"แนวรับ {_e(_LEVEL_TH.get(r.get('level_name'), r.get('level_name')))}")
    if near:
        parts = [f"{_e(r['ticker'])} ({_e(_LEVEL_TH.get(r['nearest']['name'], r['nearest']['name']))} "
                 f"{_money(r['nearest']['level'])})" for r in near[:15]]
        lines.append("ใกล้แนวรับตอนนี้: " + "; ".join(parts))
    return "\n".join(lines)


def _signed_money(x) -> str:
    return "—" if x is None else (f"+${x:,.0f}" if x >= 0 else f"−${-x:,.0f}")


def swing_section(sw: dict | None) -> list[str]:
    """Shadow swing variants vs the intraday plan, on the same alerts."""
    if not sw:
        return []
    out = ["", "<b>🧪 ทดสอบเงา (สวิงแบบผสม) — แผนวันเดียวจนถึง 2R แล้วขายครึ่ง ที่เหลือ stop ทุน ถือจนปิดต่ำกว่า EMA9</b>"]
    seen, news = set(), []
    for r in sw.get("new", []):                                                     # one line per new alert
        if (r["date"], r["ticker"]) not in seen:
            seen.add((r["date"], r["ticker"]))
            news.append(r)
    for r in news:
        if r.get("status") == "skip":
            out.append(f"   ❔ {_e(r['ticker'])} {r['date'][5:]} — {_e(r.get('note'))}")
            continue
        out.append(f"   ➕ {_e(r['ticker'])} {r['date'][5:]} stop {_money(_f(r['stop']))} ({_f(r['stop_pct']):.1f}%)")
    for r in sw.get("events", []):
        last = (str(r.get("legs") or "").split(";") or [""])[-1].split("@")[0]
        state = (f"ปิดแล้ว ({_e(r.get('exit_reason'))}) → <b>{float(r['result_r']):+.2f}R</b>" if r.get("status") == "closed"
                 else f"ถึง {_e(last)} · ยังถือ {float(r.get('open_r') or 0):+.2f}R")
        out.append(f"   🔔 {_e(r.get('variant_name') or r.get('variant'))} {_e(r['ticker'])} ({r['date'][5:]}) {state}")
    c = sw.get("compare") or {}
    blk = lambda b: (f"{b['n']} ไม้ · ชนะ {b['win']:.0%} · เฉลี่ย {b['avg']:+.2f}R · รวม <b>{b['total']:+.2f}R</b>"
                     if b.get("n") else "ยังไม่มีไม้")
    if c.get("variants"):
        out.append(f"สัญญาณชุดเดียวกัน {c.get('alerts', 0)} ครั้ง ตั้งแต่ {c.get('since')} (ไม้ที่ยังถือคิดที่ราคาปิด):")
        for name, v in c["variants"].items():
            out.append(f"   {name} {_e(v['label'])}: {blk(v['all_marked'])} · ยังถือ {v['open']['n']}")
        out.append(f"   แผนวันเดียว (2R / ปิดตลาด): {blk(c['intraday_same'])}")
        out.append("<i>ทดสอบเงาเท่านั้น — แผน 🚨 ยังเหมือนเดิม</i>")
    return out


def _scored_lines(scored: list[dict]) -> list[str]:
    out = []
    for r in scored:
        if r.get("result_r") is None:
            out.append(f"❔ <b>{_e(r['ticker'])}</b> — {_e(r.get('exit_reason'))}")
            continue
        reason = str(r["exit_reason"])
        icon = "🎯" if reason.startswith("target") else "🛑" if reason == "stop" else "⏹"
        what = (f"{_exit_th(reason)} {r['exit_time_et']}" if reason != "close"
                else f"ปิดตลาด {_money(_f(r['exit_price']))}")
        out.append(f"{icon} <b>{_e(r['ticker'])}</b> {_money(_f(r['entry']))} → {what} · "
                   f"<b>{float(r['result_r']):+.2f}R</b> ({_signed_money(_f(r['pnl_usd']))})"
                   + (" · เคยถึง 1R" if str(r.get("hit_1r")) in ("True", "true") and not reason.startswith("target") else ""))
    return out


def _stats_lines(st: dict, title: str) -> list[str]:
    if not st.get("trades"):
        return []
    out = [f"<b>{title} ({st['trades']} ไม้ ตั้งแต่ {st['since']})</b>",
           f"ชนะ {st['win_rate']:.0%} · เฉลี่ย {st['avg_r']:+.2f}R · รวม {st['total_r']:+.2f}R ({_signed_money(st['total_pnl'])})",
           f"ไม้ชนะเฉลี่ย {st['avg_win_r']:+.2f}R · ไม้แพ้เฉลี่ย {st['avg_loss_r']:+.2f}R · "
           + (f"Profit factor {st['profit_factor']:.2f}" if st.get("profit_factor") else "Profit factor —")
           + f" · Drawdown สูงสุด {st['max_dd_r']:.2f}R",
           f"ออก: 🎯 ถึงเป้า {st['exits']['target']} · 🛑 stop {st['exits']['stop']} · ⏹ ปิดตลาด {st['exits']['close']}"]
    if st["trades"] > st["last_n"] or st["trades"] >= 5:
        l = st["last"]
        out.append(f"{st['last_n']} ไม้ล่าสุด: ชนะ {l['win_rate']:.0%} · เฉลี่ย {l['avg_r']:+.2f}R")
    if st["trades"] < 30:
        out.append(f"<i>ตัวอย่างยังน้อย ({st['trades']} ไม้) — ควรตัดสินหลัง ~30 ไม้ขึ้นไป</i>")
    return out


def pullback_eod_section(pb: dict | None, period: str = "วันนี้", detail: bool = True) -> list[str]:
    if not pb or (not pb.get("scored") and not (pb.get("stats") or {}).get("trades")):
        return []
    out = ["", f"<b>🎯 ข้อ A ย่อลงแนวรับ — {period}</b>"]
    scored = pb.get("scored") or []
    done = [r for r in scored if r.get("result_r") is not None]
    if scored:
        day_r = sum(float(r["result_r"]) for r in done)
        out.append(f"สัญญาณ{period} {len(scored)} · ผล{period} <b>{day_r:+.2f}R</b>")
        if detail:
            out += _scored_lines(scored)
    else:
        out.append(f"{period}ไม่มีสัญญาณ")
    sl = _stats_lines(pb.get("stats") or {}, "📈 ข้อ A ทั้งหมด")
    if sl:
        out += [""] + sl
    return out


def options_eod_section(opt: dict | None, detail: bool = True) -> list[str]:
    """🧾 Options shadow test: call bought at the ask vs the stock plan, in R (premium = 1R)."""
    if not opt or (not opt.get("scored") and not (opt.get("stats") or {}).get("signals")):
        return []
    out = ["", "<b>🧾 ออปชันเงา — ถ้าซื้อ call แทนหุ้น (ใช้ค่า premium = 1R)</b>"]
    for r in (opt.get("scored") or []) if detail else []:
        tag = "🚨" if r.get("kind") == "B" else "🎯"
        if r.get("ask") in (None, "", 0) or r.get("est_pct") is None:
            out.append(f"   ❔ {tag} {_e(r['ticker'])} — {_e(r.get('note') or 'ไม่มีข้อมูล')}")
            continue
        exp = str(r.get("expiry") or "")[5:]
        q = r.get("quality")
        liq = ("" if r.get("liquid") in (True, "True") else
               " ⚠️ราคา Yahoo ไม่น่าเชื่อ (OI ทั้งรุ่นสูง)" if q == "bad_quote" else " ⚠️สภาพคล่องต่ำ")
        close = (f" · ถือถึงปิดจริง {float(r['close_pct']):+.0f}%" if r.get("close_pct") not in (None, "") else "")
        stock_r = r.get("stock_r")
        out.append(f"   {tag} {_e(r['ticker'])} call {float(r['strike']):g} หมดอายุ {exp} ซื้อ {_money(float(r['ask']))}: "
                   f"ประมาณ <b>{float(r['est_pct']):+.0f}%</b>{close}"
                   + (f" · หุ้น {float(stock_r):+.2f}R" if stock_r not in (None, "") else "") + liq)
    st = opt.get("stats") or {}
    qc = st.get("quality") or {}
    if qc:
        out.append(f"คุณภาพราคา (ตั้งแต่ 2 ธ.ค.): ใช้ได้ {qc.get('ok', 0)} · ราคา Yahoo ไม่น่าเชื่อ {qc.get('bad_quote', 0)} · "
                   f"สภาพคล่องต่ำจริง {qc.get('thin', 0)}")
    if st.get("liquid"):
        b = lambda x: (f"{x['n']} ไม้ · ชนะ {x['win']:.0%} · เฉลี่ย {x['avg']:+.2f}R · รวม <b>{x['total']:+.2f}R</b>"
                       if x.get("n") else "ยังไม่มีข้อมูล")
        out.append(f"รวม {st['liquid']} ไม้ที่สภาพคล่องพอ (ตั้งแต่ {st['since']}):")
        out.append(f"   ออปชัน (ประมาณ ณ จุดออกของแผนหุ้น): {b(st['est_r'])}")
        out.append(f"   ออปชัน (ถือถึงปิด ราคาจริง): {b(st['close_r'])}")
        out.append(f"   หุ้นตามแผนเดิม: {b(st['stock_r'])}")
    out.append("<i>ทดสอบเงาเท่านั้น · ค่าประมาณใช้ Black-Scholes กับ IV ตอนเข้า (ไม่รวม IV ที่ลดลง) · "
               "ราคาออปชัน Yahoo อาจช้า ~15 นาที</i>")
    return out


def build_eod_message(day: str, scored: list[dict], st: dict, swing: dict | None = None,
                      pullback: dict | None = None, options: dict | None = None, week_from: str | None = None) -> str:
    """Summary of the alerts replayed with the plan, plus all-time stats. week_from set → the weekly shadow-test
    summary (sent on the last trading day of the week instead of a message every night)."""
    period = "สัปดาห์นี้" if week_from else "วันนี้"
    title = (f"🧪 สรุปทดสอบเงารายสัปดาห์ {week_from} ถึง {day} — Trend-join Long 🚨" if week_from
             else f"📊 สรุปประจำวัน {day} — Trend-join Long 🚨")
    lines = [f"<b>{title}</b>"]
    if week_from:
        lines.append("<i>หุ้นเล่นรอบ/ทดสอบเงา ไม่แจ้งระหว่างวันแล้ว — เก็บผลหลังบ้าน สรุปสัปดาห์ละครั้ง</i>")
    done = [r for r in scored if r.get("result_r") is not None]
    if not scored:
        lines.append(f"{period}ไม่มีสัญญาณ")
    else:
        day_r = sum(float(r["result_r"]) for r in done)
        day_usd = sum(float(r["pnl_usd"] or 0) for r in done)
        lines.append(f"สัญญาณ{period} {len(scored)} · ผล{period} <b>{day_r:+.2f}R</b> ({_signed_money(day_usd)})")
        if not week_from:                          # weekly: totals only, the trades stay in history/*.csv
            lines.append("")
            lines += _scored_lines(scored)
    sl = _stats_lines(st, "📈 สถิติทั้งหมด")
    if sl:
        lines += [""] + sl
    lines.append("<i>จำลองตามกติกาสัญญาณ: ออกที่ stop / เป้า / ปิดตลาด ไม่รวม slippage และค่าธรรมเนียม</i>")
    lines += pullback_eod_section(pullback, period, detail=not week_from)
    lines += options_eod_section(options, detail=not week_from)
    lines += swing_section(swing)
    return "\n".join(lines)


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


ALERT_HEADER = "🚨 Trend-join Long — สัญญาณเข้าใหม่"
PB_ALERT_HEADER = "🎯 ข้อ A ย่อลงแนวรับ — สัญญาณเข้าใหม่"
TRADE_TAG = "⚡ เล่นรอบ (แผนนี้ = บัญชีเทรด: stop / ขายที่เป้า หรือตอนปิด)"
GATE_ENV = "INVEST_GATE"
GATE_MAX_AGE_DAYS = 4
_TH_MONTHS = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
_SIG_TH = {"first_retest": "retest ครั้งแรก", "base_tight": "ฐานแน่น", "weekly_support": "แนวรับรายสัปดาห์",
           "sma10w": "เส้น 10 สัปดาห์"}


def load_invest_gate(raw: str | None = None) -> dict | None:
    """Long-term add gate pushed every morning from the home PC (GitHub secret INVEST_GATE).
    None when not configured or unreadable — the alert then shows no 🏦 line."""
    raw = os.environ.get(GATE_ENV) if raw is None else raw
    if not raw:
        return None
    try:
        g = json.loads(raw)
        return g if isinstance(g, dict) and isinstance(g.get("t"), dict) else None
    except ValueError:
        return None


def _th_date(iso: str) -> str:
    try:
        d = dt.date.fromisoformat(iso)
        return f"{d.day} {_TH_MONTHS[d.month - 1]}"
    except (TypeError, ValueError):
        return str(iso)


def invest_line(ticker: str, gate: dict | None, today: dt.date | None = None) -> str | None:
    """One line telling whether this trade signal is also a long-term add for the Dime portfolio."""
    if not gate:
        return None
    as_of = gate.get("as_of", "")
    src = f"รายชื่อ {_th_date(as_of)}"
    try:
        age = ((today or dt.date.today()) - dt.date.fromisoformat(as_of)).days
        if age > GATE_MAX_AGE_DAYS:
            src += f" ⚠️ เก่า {age} วัน"
    except (TypeError, ValueError):
        pass
    g = gate["t"].get(ticker)
    if g is None:
        return f"   🏦 ลงทุนยาว: ไม่ได้ถืออยู่ในพอร์ต — นับเป็นเล่นรอบเท่านั้น ({src})"
    bits = [b for b in (f"tier {g['tier']}" if g.get("tier") else None,
                        f"Stage {g['st']}" if g.get("st") is not None else None) if b]
    # INV-07 labels: ⭐ / 🟢 / ⏳ / 🟡 / 🔴 — "ผ่านเกณฑ์เติม" (weekly) is not "add now"; the daily timing decides that.
    wait = f"แนวรับรายสัปดาห์ ${_e(g['ws'])}" if g.get("ws") else None
    if g.get("ok") and g.get("ext"):
        head = "⏳ ผ่านเกณฑ์เติม แต่ราคายืด — รอย่อ"
        if g.get("why"):
            bits.append(_e(g["why"]))
        bits.append(_e(g["ext"]))
        if wait:
            bits.append(wait)
    elif g.get("ok") and (g.get("wk") or g.get("sig")):
        head = "⭐ ผ่านเกณฑ์เติม — ใกล้แนวรับรายสัปดาห์" if g.get("wk") else "🟢 ผ่านเกณฑ์เติม — มีจุดเติมรายวัน"
        if g.get("why"):
            bits.append(_e(g["why"]))
        if g.get("wk"):
            bits.append(f"โซน week ${_e(g['wk'])}")
        if g.get("sig"):
            bits.append("จังหวะรายวัน: " + _SIG_TH.get(g["sig"], _e(g["sig"])))
        if g.get("sz"):
            bits.append("📏 " + _e(g["sz"]))
    elif g.get("ok"):
        head = "🟡 ผ่านเกณฑ์เติม — ยังไม่มีจุดเติม รอย่อ"
        if g.get("why"):
            bits.append(_e(g["why"]))
        if wait:
            bits.append(wait)
    else:
        head = "🔴 ยังไม่ผ่านเกณฑ์เติม"
        if g.get("why"):
            bits.append(_e(g["why"]))
    if g.get("mw"):
        bits.append(_e(g["mw"]))                     # weekly MACD: information only, never changes the label
    line = f"   🏦 ลงทุนยาว: {head} — " + " · ".join(bits) + f" ({src})"
    if g.get("earn"):
        line += f"\n   📅 งบออก {_th_date(g['earn'])} — ถ้าจะถือข้ามคืน/เก็บยาว ระวังราคากระโดดหลังงบ"
    return line


def _with_gate(block: list[str], ticker: str, gate: dict | None) -> list[str]:
    line = invest_line(ticker, gate)
    return block + [line] if line else block


def build_alert(new_entries: list[dict], scan_time_et: str | None = None, pullbacks: list[dict] | None = None,
                paired: dict | None = None, gate: dict | None = None) -> str:
    """Short, loud message for signals that appeared for the first time today.
    new_entries = Scanner B rows, pullbacks = ข้อ A rows, paired = {ticker: ข้อ A row} for stocks that fired
    both in the same check (shown inside the 🚨 block so each stock gets one message).
    gate = load_invest_gate() result; adds a 🏦 long-term line per stock (message only — never stored)."""
    pullbacks, paired = pullbacks or [], paired or {}
    lines = []
    if new_entries:
        title = ALERT_HEADER + ("" if len(new_entries) == 1 else f" ×{len(new_entries)}")
        lines.append(f"<b>{title}</b>" + (f"  (เช็กเวลา {scan_time_et} ET)" if scan_time_et else ""))
        lines.append(TRADE_TAG)
        for r in new_entries:
            block = setup_lines(r)
            if r["ticker"] in paired:
                block += pullback_lines(paired[r["ticker"]], header=False)
            lines += [""] + _with_gate(block, r["ticker"], gate)
    if pullbacks:
        if lines:
            lines.append("")
        title = PB_ALERT_HEADER + ("" if len(pullbacks) == 1 else f" ×{len(pullbacks)}")
        lines.append(f"<b>{title}</b>" + (f"  (เช็กเวลา {scan_time_et} ET)" if scan_time_et and not new_entries else ""))
        if not new_entries:
            lines.append(TRADE_TAG)
        for r in pullbacks:
            lines += [""] + _with_gate(pullback_lines(r), r["ticker"], gate)
    return "\n".join(lines)


def held_tickers(gate: dict | None) -> set:
    """Tickers in the Dime portfolio according to INVEST_GATE (empty when not configured)."""
    return set((gate or {}).get("t") or {})


def is_portfolio_add(ticker: str, gate: dict | None) -> bool:
    """True when the stock is held AND today is a long-term add point (INV-07 ⭐ or 🟢, not extended).
    Only these trade signals still alert with sound (user 17 Dec 2026: swing trades are recorded, not sent)."""
    g = ((gate or {}).get("t") or {}).get(ticker)
    return bool(g and g.get("ok") and not g.get("ext") and (g.get("wk") or g.get("sig")))


def gap_signature(payload: dict | None) -> dict:
    """{ticker: has_news} of the rows shown in the gap list — what decides whether an update is worth sending."""
    return {r["ticker"]: bool(r.get("catalyst")) for r in ((payload or {}).get("results") or [])[:MAX_A_ROWS]}


def gap_changes(old: dict, new: dict) -> tuple[list[str], list[str]]:
    """(new tickers, tickers that got news since the last message). Tickers that dropped off are not a reason."""
    added = [t for t in new if t not in old]
    news = [t for t in new if t in old and new[t] and not old[t]]
    return added, news


def build_gap_message(payload: dict | None, note: str | None = None, gate: dict | None = None,
                      update: tuple[list[str], list[str]] | None = None) -> str:
    """The one pre-open gap list of the day; update=(added, news) puts a 🔄 line on top (the old message is deleted)."""
    head = []
    if update:
        added, news = update
        bits = ([f"ตัวใหม่ {', '.join(added)}"] if added else []) + ([f"ข่าวใหม่ {', '.join(news)}"] if news else [])
        head = [f"🔄 <b>อัปเดต</b> — {_e(' · '.join(bits))} (ข้อความเก่าลบแล้ว)", ""]
    return "\n".join(head) + section_a(payload, note, held_tickers(gate))


def section_b(rep: dict | None, note: str | None = None) -> str:
    lines = [HEADER_B]
    if rep is None:
        lines.append(_e(note or "สแกนกลยุทธ์ไม่ได้ทำงาน"))
        return "\n".join(lines)

    valid = [r for r in rep.get("evaluated", []) if r.get("signal")]
    others = [r for r in rep.get("evaluated", []) if not r.get("signal")]
    lines.append(f"🕒 สแกน {rep.get('scan_time_et', '?')} ET · เข้าได้ {len(valid)} / {rep.get('candidates', 0)} ตัว"
                 + (f" · {_e(note)}" if note else ""))

    if valid:
        for r in valid:
            lines += [""] + setup_lines(r)
    else:
        lines.append("ยังไม่มีสัญญาณเข้า")

    if others:
        parts = []
        for r in others:
            st = r.get("status")
            if st == "WAITING":
                why = "รอ 10:00" if "10:00" in (r.get("reason") or "") else "รอ"
            elif st == "SHORT_HISTORY":
                why = f"ข้อมูล {r.get('history_days', '?')} วัน ต้องมี 200 วันสำหรับ SMA"
            elif st == "NO_DATA":
                why = "ไม่มีข้อมูลราคา"
            else:
                fails = [lab for k, lab in _FAIL_LABELS.items() if not (r.get("checks_now") or {}).get(k, True)]
                why = ", ".join(fails) or "ยังไม่มีแท่งปิดที่ผ่าน"
            parts.append(f"{_e(r['ticker'])} ({_e(why)})")
        lines += ["", "กำลังเฝ้า: " + "; ".join(parts)]
    return "\n".join(lines)


def build_message(a_payload: dict | None, b_report: dict | None,
                  a_note: str | None = None, b_note: str | None = None, pb: dict | None = None) -> str:
    msg = section_a(a_payload, a_note) + "\n\n" + section_b(b_report, b_note)
    pbs = section_pb(pb)
    return msg + ("\n\n" + pbs if pbs else "")


# --------------------------------------------------------------------------- #
# Sending
# --------------------------------------------------------------------------- #
def split_message(text: str, limit: int = TG_LIMIT) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:                       # pathological single long line
            chunks.append(line[:limit]); line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            chunks.append(cur.rstrip("\n")); cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur.rstrip("\n"))
    return chunks


def send_telegram(text: str, token: str | None = None, chat_id: str | None = None, retries: int = 3,
                  silent: bool = False) -> bool:
    """silent=True delivers without a notification sound (used for the routine 30-min report)."""
    return send_telegram_ids(text, token, chat_id, retries, silent) is not None


def delete_messages(ids: list, token: str | None = None, chat_id: str | None = None) -> bool:
    """Delete earlier bot messages (Telegram allows it for 48 h). Never raises; False if any delete failed."""
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id or not ids:
        return not ids
    ok = True
    for mid in ids:
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/deleteMessage",
                              json={"chat_id": chat_id, "message_id": int(mid)}, timeout=20)
            ok = ok and r.ok
            if not r.ok:
                print(f"Telegram delete {mid}: {r.status_code} {r.text}", file=sys.stderr)
        except (requests.RequestException, ValueError) as e:
            print(f"Telegram delete {mid} failed: {e}", file=sys.stderr)
            ok = False
    return ok


def send_telegram_ids(text: str, token: str | None = None, chat_id: str | None = None, retries: int = 3,
                      silent: bool = False) -> list[int] | None:
    """Send (split into chunks if long) and return the message ids, or None if any chunk failed."""
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set — printing instead:\n" + text, file=sys.stderr)
        return None
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    ok, ids = True, []
    for chunk in split_message(text):
        for attempt in range(1, retries + 1):
            try:
                r = requests.post(url, json={"chat_id": chat_id, "text": chunk, "parse_mode": "HTML",
                                             "disable_web_page_preview": True,
                                             "disable_notification": silent}, timeout=20)
                if r.status_code == 429:                       # rate limited
                    time.sleep(int(r.json().get("parameters", {}).get("retry_after", 3)))
                    continue
                if r.ok:
                    try:
                        mid = ((r.json() or {}).get("result") or {}).get("message_id")
                    except (ValueError, AttributeError):
                        mid = None
                    if mid is not None:
                        ids.append(mid)
                    break
                print(f"Telegram error {r.status_code}: {r.text}", file=sys.stderr)
            except requests.RequestException as e:
                print(f"Telegram send failed (attempt {attempt}): {e}", file=sys.stderr)
            time.sleep(2 * attempt)
        else:
            ok = False
    return ids if ok else None


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Telegram notifier for the scanners")
    ap.add_argument("--test", action="store_true", help="Send a test message to check token/chat id")
    args = ap.parse_args()
    if args.test:
        sent = send_telegram("✅ เชื่อมต่อบอทสแกนเนอร์แล้ว\n\n" + HEADER_A + "\n(test)\n\n" + HEADER_B + "\n(test)")
        print("Sent." if sent else "Not sent — check TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.")
        sys.exit(0 if sent else 1)
    ap.print_help()
