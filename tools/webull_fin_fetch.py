"""ดึงงบการเงินรายไตรมาสย้อนหลัง (สูงสุด 20 ไตรมาส) จาก Webull OpenAPI → cache/fin_history/<TICKER>.json

รันด้วย Python ของ venv แยก (SDK ของ Webull ต้องใช้ protobuf/grpcio ที่อาจชนกับ yfinance):
    C:\\Users\\nawin\\webull-venv\\Scripts\\python tools\\webull_fin_fetch.py            # ตัวที่ดึงเกิน 7 วันแล้ว
    C:\\Users\\nawin\\webull-venv\\Scripts\\python tools\\webull_fin_fetch.py --force    # ดึงใหม่ทุกตัว
    C:\\Users\\nawin\\webull-venv\\Scripts\\python tools\\webull_fin_fetch.py MU TSM     # เฉพาะตัวที่ระบุ

- รายชื่อหุ้น = หุ้นใน output/<วันล่าสุด>/portfolio_stage.json ที่ไม่ใช่ ETF (tier EC/ET)
- เก็บงบดิบของ Webull (income / cashflow / balance_sheet) ไม่แปลงอะไร — portfolio_stage เป็นคนแปลงเอง
- key อ่านจาก .env (WEBULL_APP_KEY / WEBULL_APP_SECRET / WEBULL_REGION ค่าเริ่มต้น th) · ไม่พิมพ์ key ออกจอ
- อ่านอย่างเดียว ไม่ส่งคำสั่งซื้อขาย · ผลสถานะอยู่ที่ cache/fin_history/_status.json
- จบด้วย exit 0 เสมอ (ถ้าดึงไม่ได้ ระบบหลักยังรันต่อด้วยข้อมูลเดิม + Yahoo)
"""
from __future__ import annotations

import datetime as dt
import glob
import json
import logging
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "cache", "fin_history")
STATUS = os.path.join(OUT, "_status.json")
MAX_AGE_DAYS = 7
COUNT = 20
STATEMENTS = ("income", "cashflow", "balance_sheet")
SKIP_TIERS = {"EC", "ET"}


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def load_env() -> None:
    path = os.path.join(ROOT, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k.lower().startswith("export "):
                k = k[7:].strip()
            os.environ.setdefault(k, v.strip().strip('"').strip("'"))


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path: str, obj) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def tickers_from_output() -> list[str]:
    days = sorted(d for d in glob.glob(os.path.join(ROOT, "output", "????-??-??"))
                  if os.path.exists(os.path.join(d, "portfolio_stage.json")))
    if not days:
        return []
    data = read_json(os.path.join(days[-1], "portfolio_stage.json"), {}) or {}
    rows = data.get("tickers") or {}
    return sorted(t for t, r in rows.items() if (r or {}).get("tier") not in SKIP_TIERS)


def is_fresh(path: str) -> bool:
    d = read_json(path)
    if not d or not d.get("fetched_at"):
        return False
    try:
        age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(d["fetched_at"])
    except ValueError:
        return False
    return age.days < MAX_AGE_DAYS


def save_status(**kw) -> None:
    st = read_json(STATUS, {}) or {}
    st.update(kw)
    write_json(STATUS, st)


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):          # Windows: ไทย/✓ ลงไฟล์ log ที่ .bat redirect ได้
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    force = "--force" in argv
    wanted = [a.upper() for a in argv if not a.startswith("--")]
    os.makedirs(OUT, exist_ok=True)
    tickers = wanted or tickers_from_output()
    todo = [t for t in tickers if force or wanted or not is_fresh(os.path.join(OUT, f"{t}.json"))]
    print(f"[webull] หุ้น {len(tickers)} ตัว · ต้องดึง {len(todo)} ตัว")
    if not todo:
        save_status(last_run=now(), last_note="ข้อมูลยังใหม่ ไม่ต้องดึง")
        return 0

    load_env()
    key, secret = os.environ.get("WEBULL_APP_KEY"), os.environ.get("WEBULL_APP_SECRET")
    region = (os.environ.get("WEBULL_REGION") or "th").lower()
    if not key or not secret:
        msg = "ไม่เจอ WEBULL_APP_KEY / WEBULL_APP_SECRET ใน .env"
        print(f"[webull] ✗ {msg}")
        save_status(last_run=now(), last_error=msg, last_error_at=now())
        return 0
    try:
        from webull.core.client import ApiClient
        from webull.data.common.category import Category
        from webull.data.data_client import DataClient
    except ImportError:
        msg = "ยังไม่ได้ลง webull-openapi-python-sdk ใน venv นี้"
        print(f"[webull] ✗ {msg}")
        save_status(last_run=now(), last_error=msg, last_error_at=now())
        return 0

    try:
        client = ApiClient(key, secret, region, token_check_duration_seconds=60)
        # SDK พิมพ์ request ทั้งก้อนลงจอตอน error และเขียน webull_data_sdk.log ในโฟลเดอร์ที่รัน → ส่งไปไฟล์ใน cache แทน
        client.set_file_logger(path=os.path.join(OUT, "webull_sdk.log"), log_level=logging.WARNING, when="D",
                               backup_count=14)
        fn = DataClient(client).fundamentals
    except Exception as e:  # noqa: BLE001
        msg = f"{type(e).__name__}: {e}"
        hint = " (IP บ้านเปลี่ยน — แก้ IP ที่อนุญาตในหน้าจัดการ API ของ Webull)" if "IP_NOT_ALLOWED" in msg else ""
        print(f"[webull] ✗ เชื่อมต่อไม่ได้: {msg[:200]}{hint}")
        save_status(last_run=now(), last_error=("IP_NOT_ALLOWED" if hint else msg[:300]), last_error_at=now())
        return 0

    calls = {"income": fn.get_financials_income, "cashflow": fn.get_financials_cashflow,
             "balance_sheet": fn.get_financials_balance_sheet}
    ok, failed = [], {}
    for t in todo:
        rec = {"v": 1, "source": "webull", "region": region, "fetched_at": now()}
        err = None
        for st in STATEMENTS:
            try:
                res = calls[st](t, Category.US_STOCK.name, type="QUARTERLY", count=COUNT)
                body = res.json() if res.status_code == 200 else None
                if res.status_code != 200:
                    err = f"{st} HTTP {res.status_code}"
            except Exception as e:  # noqa: BLE001
                body, err = None, f"{st} {type(e).__name__}: {str(e)[:150]}"
            rec[st] = body if isinstance(body, list) else []
            time.sleep(0.4)
        if rec["income"]:
            write_json(os.path.join(OUT, f"{t}.json"), rec)
            ok.append(t)
            print(f"[webull] ✓ {t}: {len(rec['income'])}/{len(rec['cashflow'])}/{len(rec['balance_sheet'])} ไตรมาส"
                  + (f" (บางส่วนพลาด: {err})" if err else ""))
        else:
            failed[t] = err or "ไม่มีงบ"
            print(f"[webull] ✗ {t}: {failed[t]}")
    st = {"last_run": now(), "last_ok_count": len(ok), "last_failed": failed}
    if ok:
        st.update(last_ok=now(), last_error=None)
    else:
        st.update(last_error="ดึงไม่ได้สักตัว", last_error_at=now())
    save_status(**st)
    print(f"[webull] สำเร็จ {len(ok)}/{len(todo)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
