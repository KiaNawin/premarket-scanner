#!/usr/bin/env python3
"""
Scheduler for both scanners + Telegram reporting.

Schedule (New York time, US trading days only):
  Scanner A  (pre-market gappers)   08:30, 09:00, 09:30 … 14:00   — every 30 min
  Scanner B  (Trend-join Long)      08:35, 09:05, 09:35 … 14:35   — 5 min after each A run,
                                                                     last run before 15:00
  After every Scanner B run, one Telegram message with both sections:
      [Scanner A: Pre-market Gappers] …  [Scanner B: Trend-join Long Hits] …

Modes
  python run_cycle.py --loop        # keep running; fires every slot on time (always-on PC / VPS)
  python run_cycle.py --once        # run the slot that matches "now" (for cron / GitHub Actions)
  python run_cycle.py --slot 10:00  # run a given slot right now (testing)
  add --dry-run to print the Telegram message instead of sending it

Times are New York time, so US daylight-saving changes are handled automatically.
In Bangkok: 08:30 ET = 19:30 (Mar–Nov) / 20:30 (Nov–Mar); 15:00 ET = 02:00 / 03:00.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import tempfile
import time
import traceback
from zoneinfo import ZoneInfo

import strategy_scanner as B
import telegram_notify as tg
import trade_journal
import trade_plan

ET = ZoneInfo("America/New_York")

A_START, A_END = dt.time(8, 30), dt.time(14, 0)   # Scanner A window
B_END = dt.time(15, 0)                              # Scanner B runs until 15:00
B_DELAY = dt.timedelta(minutes=5)
ALERT_START, ALERT_END = dt.time(10, 0), dt.time(11, 30)   # fast 5-min Scanner B checks (--alert)
GAP_FIRST = dt.time(9, 0)                                   # the day's one gap list: first full slot from 09:00 ET (30 min before the open)
PB_START = dt.time(9, 50)                                   # ข้อ A pullback checks start (first signal bar ends 09:45)
PB_END = dt.time(15, 40)                                    # last ข้อ A check (last signal bar ends 15:30, config end_et)
STEP = dt.timedelta(minutes=30)

# NYSE calendar (NYSE Group announcement of 2025-12-23; update yearly: nyse.com/markets/hours-calendars)
NYSE_HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
    "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
    "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
    "2028-01-17", "2028-02-21", "2028-04-14", "2028-05-29", "2028-06-19", "2028-07-04",
    "2028-09-04", "2028-11-23", "2028-12-25",
}
# 1:00 pm ET early closings
NYSE_EARLY_CLOSE = {"2026-11-27", "2026-12-24", "2027-11-26", "2028-07-03", "2028-11-24"}
REGULAR_CLOSE, EARLY_CLOSE = dt.time(16, 0), dt.time(13, 0)


def is_trading_day(d: dt.date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in NYSE_HOLIDAYS


def market_close(d: dt.date) -> dt.time:
    """16:00 ET, or 13:00 on NYSE early-close days (day after Thanksgiving, Christmas Eve, ...)."""
    return EARLY_CLOSE if d.isoformat() in NYSE_EARLY_CLOSE else REGULAR_CLOSE


def windows(d: dt.date) -> tuple[dt.time, dt.time]:
    """(last Scanner A slot, Scanner B cut-off): 14:00 / 15:00 normally; on early-close days A stops an hour
    before the close and B at the close."""
    close = dt.datetime.combine(d, market_close(d))
    return min(A_END, (close - dt.timedelta(hours=1)).time()), min(B_END, close.time())


def slots_for(day: dt.date) -> list[tuple[dt.datetime, str]]:
    """[(slot_start_ET, kind)] where kind 'A+B' = run A then B 5 min later, 'B' = strategy only."""
    out = []
    a_end, b_end = windows(day)
    t = dt.datetime.combine(day, A_START, ET)
    while True:
        if t.time() <= a_end:
            out.append((t, "A+B"))
        elif (t + B_DELAY).time() < b_end:
            out.append((t, "B"))
        else:
            break
        t += STEP
    return out


def slot_for_now(now: dt.datetime) -> tuple[dt.datetime, str] | None:
    """Slot whose 30-min window contains `now` (tolerates late cron starts)."""
    for start, kind in slots_for(now.date()):
        if start <= now < start + STEP:
            return start, kind
    return None


# --------------------------------------------------------------------------- #
# One cycle
# --------------------------------------------------------------------------- #
def _sleep_until(target: dt.datetime) -> None:
    while (left := (target - dt.datetime.now(ET)).total_seconds()) > 0:
        time.sleep(min(left, 60))


def _today_scan_file(scan_dir: str, day: dt.date) -> str | None:
    p = os.path.join(scan_dir, f"premarket_scan_{day.isoformat()}.json")
    return p if os.path.exists(p) else None


def _alerted_path(state_dir: str, day: dt.date) -> str:
    return os.path.join(state_dir, f"alerted_{day.isoformat()}.txt")


def read_alerted(state_dir: str, day: dt.date) -> set[str]:
    try:
        with open(_alerted_path(state_dir, day), encoding="utf-8") as f:
            return {ln.strip() for ln in f if ln.strip()}
    except OSError:
        return set()


def add_alerted(state_dir: str, day: dt.date, tickers: list[str]) -> None:
    os.makedirs(state_dir, exist_ok=True)
    with open(_alerted_path(state_dir, day), "a", encoding="utf-8") as f:   # one ticker per line (git union-merge)
        for t in tickers:
            f.write(t + "\n")


def _pb_path(state_dir: str, day: dt.date) -> str:
    return os.path.join(state_dir, f"pullback_{day.isoformat()}.txt")


def read_pb_alerted(state_dir: str, day: dt.date) -> set[str]:
    try:
        with open(_pb_path(state_dir, day), encoding="utf-8") as f:
            return {ln.strip() for ln in f if ln.strip()}
    except OSError:
        return set()


def add_pb_alerted(state_dir: str, day: dt.date, tickers: list[str]) -> None:
    os.makedirs(state_dir, exist_ok=True)
    with open(_pb_path(state_dir, day), "a", encoding="utf-8") as f:
        for t in tickers:
            f.write(t + "\n")


def check_pullbacks(day: dt.date, now: dt.datetime) -> dict | None:
    """ข้อ A: pullback-to-support check on the momentum list. None before 09:50 ET or on error."""
    if now.time() < PB_START:
        return None
    try:
        import pullback_scanner
        res = pullback_scanner.run(day, now)
        print(f"Pullback check: {res['watch']} watched, "
              f"{sum(1 for r in res['evaluated'] if r['signal'])} signals"
              + (f" ({res['error']})" if res.get("error") else ""), file=sys.stderr)
        return res
    except Exception:
        traceback.print_exc()
        return None


def send_new_alerts(rep: dict | None, day: dt.date, args, pb: dict | None = None) -> list[str]:
    """One loud Telegram alert for entries not alerted before today — Scanner B (🚨) and ข้อ A (🎯).

    One message per stock per day: if a stock fires both signals in the same run they share one block;
    if it already alerted earlier today on the other signal, the new one is only recorded (no message).
    Returns the tickers alerted or recorded."""
    done_b = read_alerted(args.state_dir, day)
    done_a = read_pb_alerted(args.state_dir, day)
    new_b = [r for r in (rep or {}).get("evaluated", []) if r.get("signal") and r["ticker"] not in done_b]
    new_a = [r for r in (pb or {}).get("evaluated", []) if r.get("signal") and r["ticker"] not in done_a]
    if not new_b and not new_a:
        return []
    cfg = trade_plan.load_config()
    for r in new_b:
        r["plan"] = trade_plan.make_plan(r, cfg)
        r["swing_plan"] = trade_plan.make_swing_plan(r, cfg)
    b_tickers = {r["ticker"] for r in new_b}
    a_by = {r["ticker"]: r for r in new_a}
    gate = tg.load_invest_gate()
    send_b = [r for r in new_b if r["ticker"] not in done_a]
    send_a = [r for r in new_a if r["ticker"] not in done_b and r["ticker"] not in b_tickers]
    # 17 Dec 2026: swing signals are recorded only (journal, EOD scoring, options shadow) — the loud message goes
    # out only for stocks held in the Dime portfolio that are at a long-term add point (⭐/🟢).
    backend = [r["ticker"] for r in send_b + send_a if not tg.is_portfolio_add(r["ticker"], gate)]
    send_b = [r for r in send_b if tg.is_portfolio_add(r["ticker"], gate)]
    send_a = [r for r in send_a if tg.is_portfolio_add(r["ticker"], gate)]
    paired = {r["ticker"]: a_by[r["ticker"]] for r in send_b if r["ticker"] in a_by}
    quiet = [r["ticker"] for r in new_b if r["ticker"] in done_a] + \
            [r["ticker"] for r in new_a if r["ticker"] in done_b]
    delivered = True
    if send_b or send_a:
        msg = tg.build_alert(send_b, rep.get("scan_time_et") if rep else (pb or {}).get("check_time_et"),
                             pullbacks=send_a, paired=paired, gate=gate)
        if args.dry_run:
            print("----- ALERT (sound on) -----\n" + msg)
        else:
            delivered = tg.send_telegram(msg, silent=False)
    if not delivered:                              # not delivered → try again next run (record only the rest)
        failed = {r["ticker"] for r in send_b + send_a}
        new_b = [r for r in new_b if r["ticker"] not in failed]
        new_a = [r for r in new_a if r["ticker"] not in failed]
    at = dt.datetime.now(ET).strftime("%H:%M")
    if new_b:
        add_alerted(args.state_dir, day, [r["ticker"] for r in new_b])
        try:                                       # freeze the plan for the end-of-day scorecard
            trade_journal.record_alerts(day, new_b, at)
        except Exception:
            traceback.print_exc()
    if new_a:
        add_pb_alerted(args.state_dir, day, [r["ticker"] for r in new_a])
        try:
            import pullback_scanner
            trade_journal.record_alerts(day, new_a, at, signals_dir=pullback_scanner.SIGNALS_DIR)
        except Exception:
            traceback.print_exc()
    if (new_b or new_a) and not args.dry_run:     # 🧾 options shadow test: after the alert, so it never delays it
        try:
            import options_shadow
            options_shadow.record_alerts(day, new_b, "B")
            options_shadow.record_alerts(day, new_a, "A")
        except Exception:
            traceback.print_exc()
    tickers = [r["ticker"] for r in new_b] + [r["ticker"] for r in new_a]
    if quiet:
        print(f"Already alerted today on the other signal (recorded, no message): {', '.join(quiet)}", file=sys.stderr)
    if backend:
        print(f"Swing-only signals (recorded, no message): {', '.join(backend)}", file=sys.stderr)
    print(f"Alerted/recorded new entries: {', '.join(tickers)}", file=sys.stderr)
    return tickers


def _results_by_ticker(path: str | None) -> dict[str, dict]:
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return {r["ticker"]: r for r in json.load(f).get("results", [])}
    except (OSError, ValueError, KeyError):
        return {}


def pullback_end(d: dt.date) -> dt.time:
    """Last 5-min ข้อ A check: 15:40 ET, or 10 min after the close on early-close days."""
    close = dt.datetime.combine(d, market_close(d)) + dt.timedelta(minutes=10)
    return min(PB_END, close.time())


def _gap_state_path(state_dir: str, day: dt.date) -> str:
    return os.path.join(state_dir, f"gapmsg_{day.isoformat()}.json")


def post_gap_report(a_payload: dict | None, a_note: str | None, day: dt.date, start: dt.datetime, kind: str,
                    args) -> str | None:
    """One gap list per day (user 17 Dec 2026), instead of a full report every 30 min:
    - nothing before GAP_FIRST (09:00 ET) and nothing from B-only slots (Scanner A stops at 14:00)
    - first full slot from 09:00 → send the list (silent) and remember its message ids
    - later slots → only if a new ticker appeared or a listed one got news: send the new list, delete the old one
    Scanner B / ข้อ A results are no longer in this message (they stay in scans/, signals/ and the EOD scoring).
    Returns the text sent (or that would be sent with --dry-run), None when nothing was sent."""
    if kind != "A+B" or a_payload is None or start.time() < GAP_FIRST:
        return None
    path = _gap_state_path(args.state_dir, day)
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = None
    sig = tg.gap_signature(a_payload)
    update = None
    if st is not None:
        added, news = tg.gap_changes(st.get("sig") or {}, sig)
        if not added and not news:
            print("Gap list: no new ticker or news — nothing sent.", file=sys.stderr)
            return None
        update = (added, news)
    msg = tg.build_gap_message(a_payload, a_note, tg.load_invest_gate(), update)
    if args.dry_run:
        print("----- GAP LIST (silent) -----\n" + msg)
        return msg
    ids = tg.send_telegram_ids(msg, silent=True)
    if ids is None:
        return None                                 # not delivered → try again next slot (state unchanged)
    if st and st.get("ids"):
        tg.delete_messages(st["ids"])
    os.makedirs(args.state_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"ids": ids, "sig": sig, "at": start.strftime("%H:%M")}, f)
    return msg


def run_pullback_only(now: dt.datetime, args) -> int:
    """5-min check outside the Scanner B alert window: ข้อ A pullbacks only (no Scanner A refresh).
    Same one-message-per-stock-per-day rule as the full alert check."""
    day = now.date()
    pb = check_pullbacks(day, now)
    sent = send_new_alerts(None, day, args, pb)
    n = sum(1 for r in (pb or {}).get("evaluated", []) if r.get("signal"))
    print(f"Pullback check {now:%H:%M} ET: {n} signals today, {len(sent)} new.")
    return 0


def run_alert(now: dt.datetime, args) -> int:
    """Fast check every 5 min: refresh Scanner A (no news), run Scanner B, alert only on NEW signals.

    Refreshing Scanner A matters: a stock that starts gapping (or reaches the pre-market volume
    bar) between the 30-min reports would otherwise not be checked until the next report.
    """
    day = now.date()
    official = _today_scan_file(args.scan_dir, day)       # latest 30-min report (has news)
    a_path = None
    if not args.no_refresh:
        try:
            import premarket_scanner as A
            tmp = tempfile.mkdtemp(prefix="alert_scan_")
            a_path, payload = A.run_scan(outdir=tmp, fetch_catalysts=False)
            print(f"Fresh Scanner A: {payload.get('count', 0)} gappers", file=sys.stderr)
        except Exception:
            traceback.print_exc()
            a_path = None
    if not a_path:
        a_path = official
    if not a_path:
        print("No Scanner A results yet today — checking pullbacks only.")
        send_new_alerts(None, day, args, check_pullbacks(day, now))
        return 0

    rep, _ = B.run_strategy(a_path, outdir=args.signal_dir)

    # news: reuse the 30-min report's catalyst, else look it up — only for entries about to be alerted
    known = _results_by_ticker(official)
    done = read_alerted(args.state_dir, day)
    for r in rep.get("evaluated", []):
        if not r.get("signal") or r["ticker"] in done:
            continue
        cat = (known.get(r["ticker"]) or {}).get("catalyst")
        if not cat:
            try:
                import premarket_scanner as A
                cat = A.get_catalyst(r["ticker"], day, os.environ.get("BENZINGA_API_KEY"))["catalyst"]
            except Exception:
                cat = None
        r["catalyst"] = cat

    pb = check_pullbacks(day, now)
    sent = send_new_alerts(rep, day, args, pb)
    print(f"Alert check {now:%H:%M} ET: {rep.get('valid_count', 0)} valid, {len(sent)} new.")
    return 0


def _fetch_minutes(tickers: list[str]) -> dict:
    import yf_utils
    return yf_utils.download(tickers, period="5d", interval="1m", prepost=False)


def last_trading_day_of_week(day: dt.date) -> bool:
    """True when no later trading day falls in the same Mon–Sun week (Friday, or Thursday before a Friday holiday)."""
    d = day + dt.timedelta(days=1)
    while d.weekday() < 5:
        if is_trading_day(d):
            return False
        d += dt.timedelta(days=1)
    return True


def run_eod(day: dt.date, args) -> int:
    """After the close: replay today's alerts with their plans, update history/trades.csv, send summary."""
    scored = trade_journal.score_day(day, _fetch_minutes)
    st = trade_journal.stats()
    swing = None
    try:                                           # shadow swing plan on the same alerts (multi-day)
        import swing_journal
        swing = swing_journal.sync(day, swing_journal.yahoo_minutes_for_day, swing_journal.yahoo_daily)
        swing["compare"] = swing_journal.compare()
    except Exception:
        traceback.print_exc()
    pbres = None
    try:                                           # ข้อ A pullback alerts, scored the same way, separate history
        import pullback_scanner as PBS
        pb_scored = trade_journal.score_day(day, _fetch_minutes, signals_dir=PBS.SIGNALS_DIR,
                                            trades_csv=PBS.TRADES_CSV)
        pbres = {"scored": pb_scored, "stats": trade_journal.stats(PBS.TRADES_CSV, since=PBS.load_config().get("stats_since"))}
    except Exception:
        traceback.print_exc()
    optres = None
    try:                                           # 🧾 options shadow test on the same alerts
        import options_shadow
        opt_new = options_shadow.score_day(day, {"B": scored or [], "A": (pbres or {}).get("scored") or []})
        try:
            import pullback_scanner as PBS
            a_since = PBS.load_config().get("stats_since")
        except Exception:
            a_since = None
        optres = {"scored": opt_new, "stats": options_shadow.stats(a_since=a_since), "a_since": a_since}
    except Exception:
        traceback.print_exc()
    # 17 Dec 2026: no message every night — one shadow-test summary on the last trading day of the week
    if not last_trading_day_of_week(day) and not getattr(args, "force_weekly", False):
        print(f"EOD {day}: scored and saved — weekly summary goes out on the week's last trading day.")
        return 0
    monday = day - dt.timedelta(days=day.weekday())
    week = lambda rows: [{k: (None if v == "" else v) for k, v in r.items()} for r in rows     # CSV "" → None
                         if monday.isoformat() <= str(r.get("date", "")) <= day.isoformat()]
    w_scored = week(trade_journal._read_trades())
    w_pb = None
    if pbres is not None:
        import pullback_scanner as PBS
        since = PBS.load_config().get("stats_since") or ""
        w_pb = {"scored": [r for r in week(trade_journal._read_trades(PBS.TRADES_CSV))
                           if str(r.get("date", "")) >= since], "stats": pbres["stats"]}
    w_opt = None
    if optres is not None:
        import options_shadow
        w_opt = {"scored": week(options_shadow.drop_old_a(options_shadow._dedupe(
                     options_shadow._read_csv(options_shadow.TRADES_CSV)), optres.get("a_since"))),
                 "stats": optres["stats"]}
    w_swing = {"compare": swing["compare"], "new": [], "events": []} if swing and swing.get("compare") else None
    msg = tg.build_eod_message(day.isoformat(), w_scored, st, w_swing, pullback=w_pb, options=w_opt,
                               week_from=monday.isoformat())
    if args.dry_run:
        print("----- WEEKLY SHADOW SUMMARY (silent) -----\n" + msg)
    else:
        tg.send_telegram(msg, silent=True)         # arrives ~04:20 Bangkok time Saturday, so no sound
    print(f"EOD {day}: {len(scored)} alerts scored, {st.get('trades', 0)} trades in history.")
    return 0


def run_cycle(start: dt.datetime, kind: str, args) -> str:
    day = start.date()
    a_payload = a_note = b_report = b_note = None
    a_path = None
    print(f"\n=== {day} slot {start:%H:%M} ET ({kind}) ===", file=sys.stderr)

    # ---- Scanner A
    if kind == "A+B":
        try:
            import premarket_scanner as A
            tickers = args.tickers.split(",") if args.tickers else None
            a_path, a_payload = A.run_scan(tickers=tickers, outdir=args.scan_dir)
        except Exception as e:
            traceback.print_exc()
            a_note = f"Scanner A failed: {e}"
    if a_payload is None:                                   # B-only slot, or A failed
        a_path = _today_scan_file(args.scan_dir, day)
        if a_path:
            with open(a_path, encoding="utf-8") as f:
                a_payload = json.load(f)
            a_note = (a_note + " — showing last successful scan") if a_note else "latest scan (Scanner A finished at 14:00)"

    # ---- Scanner B, 5 minutes after the A slot (no wait for manual --slot test runs)
    if not getattr(args, "no_wait", False):
        print(f"Waiting until {start + B_DELAY:%H:%M} ET to run Scanner B…", file=sys.stderr)
        _sleep_until(start + B_DELAY)
    if a_path:
        try:
            b_report, _ = B.run_strategy(a_path, outdir=args.signal_dir)
            B.write_watchlist([r["ticker"] for r in a_payload.get("results", [])], day, args.watchlist_dir)
        except Exception as e:
            traceback.print_exc()
            b_note = f"Scanner B failed: {e}"
    else:
        b_note = "No Scanner A results today, nothing to check."

    pb = check_pullbacks(day, dt.datetime.now(ET))
    try:
        send_new_alerts(b_report, day, args, pb)
    except Exception:
        traceback.print_exc()
    if b_note:
        print(b_note, file=sys.stderr)
    msg = post_gap_report(a_payload, a_note, day, start, kind, args)
    return msg or ""


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def read_last_slot(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def write_last_slot(path: str, key: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(key + "\n")


def parse_slot(text: str) -> tuple[int, int]:
    """Accept '10:00', '10', '1000', '10.00', '9:30', ' 10 : 30 '."""
    s = text.strip().replace(" ", "").replace(".", ":")
    if ":" in s:
        h, m = s.split(":", 1)
    elif len(s) in (3, 4) and s.isdigit():
        h, m = s[:-2], s[-2:]
    else:
        h, m = s, "0"
    h, m = int(h), int(m or 0)
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(text)
    return h, m


def next_slot(after: dt.datetime) -> tuple[dt.datetime, str]:
    d = after.date()
    while True:
        if is_trading_day(d):
            for start, kind in slots_for(d):
                if start >= after:
                    return start, kind
        d += dt.timedelta(days=1)


def main() -> int:
    ap = argparse.ArgumentParser(description="Run both scanners on schedule and report to Telegram")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--loop", action="store_true", help="Run forever, firing every slot")
    mode.add_argument("--once", action="store_true", help="Run the slot matching the current time, then exit")
    mode.add_argument("--slot", help="Run this slot now, e.g. 10:00 (testing)")
    mode.add_argument("--show-schedule", action="store_true")
    mode.add_argument("--eod", action="store_true",
                      help="After the close: score today's alerts, update history/trades.csv, send daily summary")
    mode.add_argument("--alert", action="store_true",
                      help="5-min check: Scanner B + ข้อ A 10:00–11:30 ET, ข้อ A only 09:50–10:00 and 11:30–15:40; Telegram only for NEW entries")
    ap.add_argument("--dry-run", action="store_true", help="Print the Telegram message instead of sending")
    ap.add_argument("--tickers", help="Limit Scanner A to these tickers (testing)")
    ap.add_argument("--scan-dir", default="scans")
    ap.add_argument("--signal-dir", default="signals")
    ap.add_argument("--watchlist-dir", default="watchlists")
    ap.add_argument("--state-dir", default="state")
    ap.add_argument("--date", help="--eod: score this date (YYYY-MM-DD) instead of today")
    ap.add_argument("--weekly", dest="force_weekly", action="store_true",
                    help="--eod: send the weekly shadow-test summary even if this is not the week's last trading day")
    ap.add_argument("--no-refresh", action="store_true",
                    help="--alert: don't re-run Scanner A, just re-check the last 30-min report's tickers")
    ap.add_argument("--force", action="store_true", help="--alert: run the full check even outside 10:00–11:30 ET / non-trading days")
    ap.add_argument("--state-file", default=os.path.join("state", "last_slot.txt"),
                    help="Remembers the last completed slot so repeated triggers don't send twice")
    args = ap.parse_args()

    now = dt.datetime.now(ET)

    if args.show_schedule:
        bkk = ZoneInfo("Asia/Bangkok")
        for s, k in slots_for(now.date()):
            b_at = s + B_DELAY
            a_txt = f"A {s:%H:%M}" if k == "A+B" else "       "
            print(f"{a_txt}  B {b_at:%H:%M} ET   (Bangkok: B {b_at.astimezone(bkk):%H:%M})")
        return 0

    if args.slot:
        try:
            h, m = parse_slot(args.slot)
        except ValueError:
            print(f"Invalid --slot '{args.slot}'. Use HH:MM, e.g. 10:00", file=sys.stderr)
            return 2
        start = dt.datetime.combine(now.date(), dt.time(h, m), ET)
        kind = dict((s.time(), k) for s, k in slots_for(now.date())).get(start.time(), "A+B")
        if not is_trading_day(now.date()):
            print(f"⚠ {now:%A %Y-%m-%d} is not a US trading day (New York time {now:%H:%M}) — "
                  f"there are no bars for today, so expect 0 results. Telegram delivery is still tested.",
                  file=sys.stderr)
        args.no_wait = True
        run_cycle(min(start, now), kind, args)
        return 0

    if args.eod:
        day = dt.date.fromisoformat(args.date) if args.date else now.date()
        if not args.date and not args.force:
            if not is_trading_day(day):
                print(f"{day} is not a US trading day — nothing to do.")
                return 0
            if now.time() < market_close(day):
                print(f"{now:%H:%M} ET — the market hasn't closed yet (closes {market_close(day):%H:%M}). "
                      "Use --force to run anyway.")
                return 0
        return run_eod(day, args)

    if args.alert:
        if not args.force:
            if not is_trading_day(now.date()):
                print(f"{now.date()} is not a US trading day — nothing to do.")
                return 0
            t = now.time()
            if ALERT_START <= t <= ALERT_END:
                return run_alert(now, args)
            if PB_START <= t <= pullback_end(now.date()):          # before 10:00 and after 11:30: ข้อ A only
                return run_pullback_only(now, args)
            print(f"{now:%H:%M} ET is outside the {PB_START:%H:%M}–{pullback_end(now.date()):%H:%M} alert window — nothing to do.")
            return 0
        return run_alert(now, args)

    if args.once:
        if not is_trading_day(now.date()):
            print(f"{now.date()} is not a US trading day — nothing to do.")
            return 0
        slot = slot_for_now(now)
        if not slot:
            print(f"{now:%H:%M} ET is outside the 08:30–15:00 schedule — nothing to do.")
            return 0
        key = slot[0].strftime("%Y-%m-%d %H:%M")
        if read_last_slot(args.state_file) == key:
            print(f"Slot {key} ET already done — skipping duplicate trigger.")
            return 0
        run_cycle(*slot, args)
        write_last_slot(args.state_file, key)
        return 0

    # --loop
    print("Scheduler started (New York time). Ctrl+C to stop.", file=sys.stderr)
    while True:
        start, kind = next_slot(dt.datetime.now(ET) - dt.timedelta(seconds=30))
        print(f"Next run: {start:%Y-%m-%d %H:%M} ET ({kind})", file=sys.stderr)
        _sleep_until(start)
        try:
            run_cycle(start, kind, args)
        except Exception:
            traceback.print_exc()
        time.sleep(31)   # don't re-pick the same slot


if __name__ == "__main__":
    sys.exit(main())
