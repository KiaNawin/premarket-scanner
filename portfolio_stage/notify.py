"""Send the daily alerts to Telegram (same bot and .env as the scanner)."""
from __future__ import annotations

import html
import re

from .report import ALERT_ICONS, ALERT_TH, grouped_alerts


def _md_to_html(text: str) -> str:
    """alerts.md uses **TICKER** for bold — convert to Telegram HTML safely."""
    out = html.escape(text, quote=True)
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    return re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', out)


def build_message(meta: dict, alerts: list[tuple[str, str]], rows: dict, vres: dict | None = None) -> str:
    total = meta.get("total_value")
    top = []
    if vres is not None and not vres.get("ok"):
        from .validate import banner_line
        top = [f"<b>{html.escape(banner_line(vres))}</b>",
               *[f"✗ {html.escape(x)}" for x in (vres.get("fails") or [])[:15]], ""]
    if meta.get("last_bar_complete") is False:
        why = (html.escape(meta["stale_reason"]) if meta.get("stale_reason")
               else "รันตอนตลาดสหรัฐยังเปิด แท่งของวันนี้ยังไม่ครบ")
        top += [f"<b>⚠️ last_bar_complete: false — {why} · ห้ามอัปโหลด รันใหม่ทีหลังด้วย --refresh</b>", ""]
    head = top + [f"<b>📒 พอร์ตลงทุน — {meta['as_of']}</b>",
            f"มูลค่าหุ้น {'—' if total is None else f'${total:,.0f}'} · {meta.get('positions', 0)} ตัว · "
            f"แท่งรายสัปดาห์ถึง {meta.get('weekly_bars_through', '—')}"]
    sm = meta.get("summary") or {}
    if sm.get("total_usd") is not None:
        thb = f" (฿{sm['total_thb']:,.0f})" if sm.get("total_thb") else ""
        cash = (f" + เงินสด ${sm['cash_usd']:,.0f}" if sm.get("cash_usd") else "") + \
               (f" + ทอง ${sm['gold_usd']:,.0f}" if sm.get("gold_usd") else "")
        day = f" · วันนี้ {sm['day_change_usd']:+,.0f} ({sm['day_change_pct']:+.2f}%)" if sm.get("day_change_pct") is not None else ""
        head.append(f"รวม ${sm['total_usd']:,.0f}{thb}{cash}{day}")
    s2 = sum(1 for r in rows.values() if r.get("stage") == 2)
    s4 = sum(1 for r in rows.values() if r.get("stage") == 4)
    ok = sum(1 for r in rows.values() if r.get("flag") == "✅")
    warn = sum(1 for r in rows.values() if r.get("flag") == "⚠️")
    head.append(f"Stage 2: {s2} (✅ {ok} · ⚠️ {warn}) · Stage 4: {s4}")
    try:
        from .rates import summary_lines
        rl = summary_lines(meta.get("rates") or {})
    except Exception:
        rl = []
    if rl:
        head += [""] + rl
    try:
        from .credit import summary_lines as credit_lines
        cl = credit_lines(meta.get("credit") or {})
    except Exception:
        cl = []
    if cl:
        head += ([] if rl else [""]) + cl
    try:
        from .macro_calendar import summary_lines as macro_lines
        ml = macro_lines()
    except Exception:
        ml = []
    if ml:
        head += ([] if (rl or cl) else [""]) + ml
    miss = meta.get("missing_tickers") or {}
    if miss:
        head.append(f"⚠️ ไม่มีข้อมูล {len(miss)} ตัว ({html.escape(', '.join(miss))}) — ยอดรวมและการวิเคราะห์ไม่ครบ")
    lines = head + [""]
    if not alerts:
        lines.append("วันนี้ไม่มีอะไรต้องเช็ก ✅")
    else:
        for kind, items in grouped_alerts(alerts):
            lines.append(f"<b>{ALERT_ICONS.get(kind, '•')} {html.escape(ALERT_TH.get(kind, kind))}</b> ({len(items)})")
            lines += [f"• {_md_to_html(x)}" for x in items]
            lines.append("")
    zl = zone_warning_line(vres)
    if zl:
        lines.append(html.escape(zl))
    if vres is not None and vres.get("ok"):
        lines.append("✅ validate_output.py ผ่าน — อัปโหลดได้")
    lines.append(f"<i>รายละเอียด: output/{meta['as_of']}/summary.md</i>")
    return "\n".join(lines).strip()


def zone_warning_line(vres: dict | None) -> str | None:
    """One line for the zone-overlap WARNs of validate_output.py, e.g. "⚠️ โซนซ้อน 2 ตัว: MSFT, ISRG"."""
    seen: list[str] = []
    for w in (vres or {}).get("warns") or []:
        m = re.match(r"WARN\s+โซนซ้อน\s+([A-Z0-9.\-]+):", w)
        if m and m.group(1) not in seen:
            seen.append(m.group(1))
    if not seen:
        return None
    return f"⚠️ โซนซ้อน {len(seen)} ตัว: {', '.join(seen)} — ดู validate.txt"


def send(text: str, silent: bool = False) -> bool:
    """Telegram link previews are disabled by telegram_notify, so news links stay compact."""
    import telegram_notify as tg          # loads TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID from .env
    return tg.send_telegram(text, silent=silent)


def send_failure(err: str) -> None:
    try:
        send(f"<b>❌ รันพอร์ตไม่สำเร็จ</b>\n<code>{html.escape(err[-1500:])}</code>\n"
             "ดู log: output/portfolio_run.log")
    except Exception:
        pass
