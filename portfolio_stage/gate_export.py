"""
Send the weekly "add gate" of every holding to GitHub as a repository secret (INVEST_GATE), so the
intraday alerts on GitHub can say whether a signal is also a long-term add — without putting your
holdings in the public repo.

Runs at the end of `python -m portfolio_stage run` (only when the last bar is complete and the
validator passed) when config.yaml has `gate_export: {enabled: true}`. Needs the GitHub CLI on this computer, logged in once:
    gh auth login
The secret is written with `gh secret set INVEST_GATE --repo <repo>` (value passed on stdin, never
printed). Secrets are not readable from outside and GitHub masks them in workflow logs.

Payload (compact JSON):
    {"v": 1, "as_of": "2026-11-30",
     "t": {"RBRK": {"tier": "B", "st": 2, "ok": 1, "why": "weekly Stage 2", "sig": "first_retest",
                    "ws": "99.22–106.78", "earn": "2026-11-30"}, ...}}
    wk = weekly support zone when the stock is ⭐ there now · ws = weekly support zone to wait for otherwise
    mw = weekly MACD note (information only, e.g. "📉 แรงส่งรายสัปดาห์อ่อน แต่กำลังฟื้น")
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess

DEFAULTS = {"enabled": False,                     # turned on in config.yaml (tests never push)
            "repo": "KiaNawin/premarket-scanner", "secret": "INVEST_GATE",
            "earnings_days": 7, "timeout_seconds": 60}


def settings(cfg: dict) -> dict:
    out = dict(DEFAULTS)
    out.update(cfg.get("gate_export") or {})
    return out


def _short(text, limit: int = 60) -> str | None:
    if not text:
        return None
    text = str(text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_payload(rows: dict, as_of: str, earnings_days: int = 7) -> dict:
    """rows = {ticker: row} as written to portfolio_stage.json."""
    day = dt.date.fromisoformat(as_of)
    out = {}
    for t, r in sorted(rows.items()):
        g = r.get("add_gate") or {}
        de = r.get("daily_entry") or {}
        item = {"tier": r.get("tier") or None,
                "st": r.get("stage"),
                "ok": 1 if g.get("allowed") else 0,
                "why": _short(g.get("by") if g.get("allowed") else g.get("reason"))}
        if g.get("allowed") and g.get("extended"):
            item["ext"] = _short(g["extended"]["text"])
        if de.get("signal") and de.get("shown"):
            item["sig"] = de["signal"]
        wk = r.get("weekly_levels") or {}
        if g.get("allowed") and wk.get("support"):
            z = wk["support"]
            zone = f"{z['lo']:,.2f}–{z['hi']:,.2f}"
            if wk.get("near") and de.get("grade") == "⭐":
                item["wk"] = zone                     # ⭐ at the weekly support now
            else:
                item["ws"] = zone                     # where a long-term add would be worth waiting for
        mw = r.get("macd_w") or {}
        if mw.get("state") in ("cross_up", "cross_down", "weak_rising", "weak"):
            item["mw"] = mw.get("text")                   # weekly MACD — information only
        if de.get("shown") and (de.get("size") or {}).get("text"):
            item["sz"] = _short(de["size"]["text"], 80)
        ed = r.get("earnings_date")
        if ed:
            try:
                d = dt.date.fromisoformat(str(ed)[:10])
                if 0 <= (d - day).days <= earnings_days:
                    item["earn"] = d.isoformat()
            except ValueError:
                pass
        out[t] = {k: v for k, v in item.items() if v is not None}
    return {"v": 1, "as_of": as_of, "t": out}


def push(payload: dict, cfg: dict, out_dir: str | None = None) -> tuple[bool, str]:
    """Write the secret with the GitHub CLI. Returns (ok, note in Thai for the log / Telegram)."""
    s = settings(cfg)
    if not s["enabled"]:
        return False, "ป้ายลงทุนยาว: ปิดอยู่ (gate_export.enabled: false)"
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if out_dir:                                   # local copy for checking (output/ is never committed)
        try:
            with open(os.path.join(out_dir, "invest_gate.json"), "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1)
        except OSError:
            pass
    gh = shutil.which("gh")
    if not gh:
        return False, "⚠️ ป้ายลงทุนยาว: ไม่พบคำสั่ง gh บนคอม — ติดตั้ง GitHub CLI แล้วรัน gh auth login"
    try:
        p = subprocess.run([gh, "secret", "set", s["secret"], "--repo", s["repo"]], input=body,
                           text=True, encoding="utf-8", capture_output=True, timeout=s["timeout_seconds"])
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"⚠️ ป้ายลงทุนยาว: ส่งขึ้น GitHub ไม่สำเร็จ ({type(e).__name__})"
    if p.returncode != 0:
        err = (p.stderr or p.stdout or "").strip().splitlines()
        return False, f"⚠️ ป้ายลงทุนยาว: ส่งขึ้น GitHub ไม่สำเร็จ — {(err[-1] if err else 'gh error')[:150]}"
    ok = sorted(t for t, v in payload["t"].items() if v.get("ok"))
    return True, (f"🏦 ป้ายลงทุนยาวส่งขึ้น GitHub แล้ว ({payload['as_of']}) · ผ่านเกณฑ์เติม {len(ok)}/{len(payload['t'])} ตัว"
                  + (f": {', '.join(ok)}" if ok else ""))
