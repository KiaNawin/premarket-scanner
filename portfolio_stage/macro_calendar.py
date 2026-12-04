"""
US macro calendar — FOMC rate decisions and CPI releases, shown in Bangkok time.

Sources (update once a year, or when the Fed/BLS reschedules):
  FOMC  federalreserve.gov — revised 2027 schedule announced 2026-11-12 (Oct 26-27 2027 meeting has no policy
        decision, Dec 7-8 moved to Nov 16-17). Statement 14:00 ET on the second day, press conference 14:30 ET.
  CPI   bls.gov/schedule/news_release/cpi.htm — 08:30 ET.
Dates are ET calendar days; times are converted with zoneinfo so EDT/EST is handled automatically.
When every date is in the past, summary_lines() says so, so a stale table is noticed instead of going quiet.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
BKK = ZoneInfo("Asia/Bangkok")

# FOMC decision days (second day of the meeting)
FOMC = ["2026-12-09",
        "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-11-17",
        "2028-01-26"]
# CPI release day -> reference month
CPI = {"2026-12-10": "พ.ย. 2026", "2027-01-13": "ธ.ค. 2026", "2027-02-11": "ม.ค. 2027", "2027-03-10": "ก.พ. 2027",
       "2027-04-13": "มี.ค. 2027", "2027-05-12": "เม.ย. 2027", "2027-06-10": "พ.ค. 2027", "2027-07-14": "มิ.ย. 2027",
       "2027-08-11": "ก.ค. 2027", "2027-09-14": "ส.ค. 2027", "2027-10-14": "ก.ย. 2027", "2027-11-10": "ต.ค. 2027",
       "2027-12-10": "พ.ย. 2027"}

TH_MON = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
TH_DOW = ["จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส.", "อา."]


def events() -> list[dict]:
    """All events, sorted: {kind, label, at (aware ET datetime)}."""
    out = []
    for d in FOMC:
        y, m, dd = map(int, d.split("-"))
        out.append({"kind": "FOMC", "label": "FOMC ประกาศดอกเบี้ย",
                    "at": dt.datetime(y, m, dd, 14, 0, tzinfo=ET)})
    for d, ref in CPI.items():
        y, m, dd = map(int, d.split("-"))
        out.append({"kind": "CPI", "label": f"CPI เดือน {ref}", "at": dt.datetime(y, m, dd, 8, 30, tzinfo=ET)})
    return sorted(out, key=lambda e: e["at"])


def th_when(at: dt.datetime) -> str:
    b = at.astimezone(BKK)
    return f"{TH_DOW[b.weekday()]} {b.day} {TH_MON[b.month - 1]} {b:%H:%M} น."


def upcoming(now: dt.datetime | None = None, days: int = 7) -> list[dict]:
    """Events from now to now+days, each with Bangkok text and whole days to go (by Bangkok calendar date)."""
    now = (now or dt.datetime.now(BKK)).astimezone(BKK)
    out = []
    for e in events():
        if now <= e["at"] <= now + dt.timedelta(days=days):
            dleft = (e["at"].astimezone(BKK).date() - now.date()).days
            out.append({**e, "when_th": th_when(e["at"]), "days_left": dleft})
    return out


def _next(kind: str, now: dt.datetime) -> dict | None:
    return next((e for e in events() if e["kind"] == kind and e["at"] >= now), None)


def summary_lines(now: dt.datetime | None = None, warn_days: int = 2) -> list[str]:
    """Morning-message block. Always one line with the next FOMC and CPI; a caution line if one is ≤ warn_days away."""
    now = (now or dt.datetime.now(BKK)).astimezone(BKK)
    nxt = [e for e in (_next("CPI", now), _next("FOMC", now)) if e]
    if not nxt:
        return ["<b>📅 ปฏิทิน FOMC/CPI</b> ไม่มีวันในตารางแล้ว — อัปเดต portfolio_stage/macro_calendar.py"]
    parts = []
    near = []
    for e in sorted(nxt, key=lambda e: e["at"]):
        dleft = (e["at"].astimezone(BKK).date() - now.date()).days
        tag = "คืนนี้" if dleft == 0 else "พรุ่งนี้" if dleft == 1 else f"อีก {dleft} วัน"
        parts.append(f"{e['label']} {th_when(e['at'])} ({tag})")
        if dleft <= warn_days:
            near.append(e["kind"])
    lines = ["<b>📅 ข่าวใหญ่</b> " + " · ".join(parts) + "  <i>(เวลาไทย)</i>"]
    if near:
        lines.append(f"⚠️ ใกล้ประกาศ {' + '.join(near)} — ราคามักแกว่งแรงรอบประกาศ ถ้าจะเติมหุ้น รอดูหลังประกาศได้")
    return lines


def site_payload(now: dt.datetime | None = None, n: int = 4) -> list[dict]:
    now = (now or dt.datetime.now(BKK)).astimezone(BKK)
    return [{"kind": e["kind"], "label": e["label"], "when_th": th_when(e["at"]),
             "date": e["at"].astimezone(BKK).strftime("%Y-%m-%d"),
             "days_left": (e["at"].astimezone(BKK).date() - now.date()).days}
            for e in events() if e["at"] >= now][:n]
