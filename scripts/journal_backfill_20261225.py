#!/usr/bin/env python3
"""scripts/journal_backfill_20261225.py — بک‌فیل پوزیشن‌های «یتیم» ژورنال (A5/A6)

چه چیزی را درست می‌کند؟
  گزارش ترمیم ۲۰۲۶۱۲۲۵ نشان داد ۱۰۰ پوزیشن در بروکر بسته شده‌اند ولی هیچ ردیفی
  در ژورنال ندارند؛ ۳۵ تای آن‌ها بعد از شروع ژورنال بسته شده‌اند با سود خالص
  جمعاً +۱۱۰۵.۳۳ دلار که ژورنال آن را نشان نمی‌داد. علت: `_tracked_positions`
  در دیمن حافظه‌ای است؛ پس از ری‌استارت خالی می‌شود و
  `_reconcile_broker_closed_positions()` فقط تیکت‌های ردیاب‌شده را ثبت می‌کند.

این اسکریپت برای هر پوزیشنِ بسته‌شده‌ی بی‌ردیف، ردیف ژورنال را **فقط از
دیل‌های واقعی بروکر** بازسازی می‌کند:
  * منطق مشترک با مسیر زنده در `entry/journal.py:journal_row_from_deals`
    (همان A1/A2/A3/A9) — هیچ استنتاج دومی ساخته نمی‌شود.
  * `source = 'backfill'` تا ردیف بک‌فیل از ردیف مسیر زنده قابل تشخیص باشد
    (منبع استراتژیِ پلن در `notes` به‌صورت `plan_source=...` می‌ماند).
  * `is_valid = 1` و dedup روی `ticket` با همان `journal_trade_id` → `trade-<ticket>`.
  * `r_multiple` تنها وقتی ریسک قابل اندازه‌گیری است؛ وگرنه NULL (قاعده‌ی A9).

ایمنی:
  * قبل از هر تغییری با sqlite3 backup API کپی در `data/backups/` می‌گیرد.
  * idempotent: اجرای دوم صفر ردیف اضافه می‌کند (کاندیدها از تیکت‌های بی‌ردیف
    می‌آیند و نوشتن UPSERT است).
  * در پایان «تطبیق جمع» را چاپ می‌کند: جمع pnl ردیف‌های معتبر در برابر جمع خالص
    دیل‌های خروج همان تیکت‌ها؛ اختلاف باید ۰.۰۰ باشد.
  * هر ردیف در تراکنش کوتاه خودش نوشته می‌شود (دیمن زنده روی همان دیتابیس است).

اجرا:
    .venv/bin/python scripts/journal_backfill_20261225.py --dry-run
    .venv/bin/python scripts/journal_backfill_20261225.py
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from entry.journal import (  # noqa: E402
    SOURCE_BACKFILL,
    backfill_orphan_positions,
    ensure_validity_column,
    has_validity_column,
    journal_crosscheck,
    orphan_closed_positions,
)

DB_PATH = ROOT / "data" / "hermes.db"
BACKUP_DIR = ROOT / "data" / "backups"
OPS_DIR = ROOT / "data" / "ops"
DEALS_SNAPSHOT = OPS_DIR / "broker_deals_20261225.json"
REPORT_PATH = OPS_DIR / "journal_backfill_20261225.json"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def backup_db(db_path: Path) -> Path:
    """کپی ایمن دیتابیس با sqlite3 backup API (معادل `.backup`)."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = BACKUP_DIR / f"hermes_pre_journal_backfill_{stamp}.db"
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def load_deals(snapshot: Path, allow_fetch: bool, force_fetch: bool = False) -> tuple[list[dict], str]:
    """دیل‌های بروکر: اول اسنپ‌شات، بعد (در صورت اجازه) دریافت زنده از بریج."""
    if snapshot.exists() and not force_fetch:
        data = json.loads(snapshot.read_text(encoding="utf-8"))
        deals = data.get("deals", data) if isinstance(data, dict) else data
        return deals, f"snapshot:{snapshot}"
    if not allow_fetch:
        raise SystemExit(f"اسنپ‌شات دیل پیدا نشد: {snapshot} (و --no-fetch داده شده)")
    from core.params import load_config
    from adapters.mt5 import Mt5Adapter

    cfg = load_config()
    token = ""
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("HERMES_BRIDGE_TOKEN="):
                token = line.split("=", 1)[1].strip()
    mt5 = Mt5Adapter(cfg.bridge.url, token, cfg.bridge.timeout_s, dry_run=False)
    deals = mt5.get_history_deals(days=200, symbol=cfg.symbol)
    OPS_DIR.mkdir(parents=True, exist_ok=True)
    snapshot.write_text(
        json.dumps({"fetched_at": now_iso(), "days": 200, "symbol": cfg.symbol,
                    "deals": deals}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    return deals, "bridge:live"


def journal_metrics(con) -> dict:
    """اندازه‌های ژورنال (فقط خواندنی)."""
    vf = " AND is_valid = 1" if has_validity_column(con) else ""

    def one(sql: str, *args):
        row = con.execute(sql, args).fetchone()
        return row[0] if row else 0

    return {
        "rows": int(one("SELECT count(*) FROM trades")),
        "rows_valid": int(one(f"SELECT count(*) FROM trades WHERE 1=1{vf}")),
        "distinct_tickets": int(one("SELECT count(DISTINCT ticket) FROM trades")),
        "backfill_rows": int(one("SELECT count(*) FROM trades WHERE source = ?", SOURCE_BACKFILL)),
        "sum_pnl_all": round(float(one("SELECT coalesce(sum(pnl),0) FROM trades") or 0.0), 2),
        "sum_pnl_valid": round(float(one(f"SELECT coalesce(sum(pnl),0) FROM trades WHERE 1=1{vf}") or 0.0), 2),
        "null_r_valid": int(one(f"SELECT count(*) FROM trades WHERE r_multiple IS NULL{vf}")),
        "opened_after_closed_valid": int(one(
            f"SELECT count(*) FROM trades WHERE opened_at > closed_at{vf}")),
    }


def orphans_report(con, deals: list[dict]) -> dict:
    """وضعیت پوزیشن‌های یتیم (بدون ردیف ژورنال) پیش/پس از بک‌فیل.

    `after_journal_start` با دو مبنای زمانی گزارش می‌شود: مقایسه‌ی خام
    (ساعت بروکر در برابر UTC — همان تعریفی که گزارش ترمیم استفاده کرد) و مقایسه‌ی
    درست (ساعت دیل تبدیل‌شده به UTC). عدد اول برای مقایسه‌ی سیب‌به‌سیب با گزارش
    قبلی است.
    """
    from entry.journal import broker_to_utc

    journal_start = con.execute(
        "SELECT min(opened_at) FROM trades WHERE source != 'history'").fetchone()[0] or 0.0
    orph = orphan_closed_positions(con, deals)
    raw_after = [o for o in orph if o["last_exit_ts"] >= journal_start]
    utc_after = [o for o in orph if broker_to_utc(o["last_exit_ts"]) >= journal_start]
    return {
        "count": len(orph),
        "count_after_journal_start": len(raw_after),
        "net_after_journal_start": round(sum(o["net"] for o in raw_after), 2),
        "count_after_journal_start_utc": len(utc_after),
        "net_after_journal_start_utc": round(sum(o["net"] for o in utc_after), 2),
        "net_all": round(sum(o["net"] for o in orph), 2),
        "journal_start_ts": journal_start,
        "remaining": [
            {"position_id": o["position_id"], "last_exit_ts": o["last_exit_ts"],
             "net": o["net"]}
            for o in orph
        ],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="بک‌فیل ردیف‌های ژورنال از دیل‌های بروکر (A5/A6)")
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--deals", default=str(DEALS_SNAPSHOT))
    ap.add_argument("--no-fetch", action="store_true", help="اجازه‌ی دریافت زنده از بریج نده")
    ap.add_argument("--fetch", action="store_true", help="دیل‌ها را زنده از بریج بگیر (نه اسنپ‌شات)")
    ap.add_argument("--dry-run", action="store_true", help="هیچ ردیفی نوشته نشود")
    ap.add_argument("--report", default=str(REPORT_PATH))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"دیتابیس پیدا نشد: {db_path}")
        return 1

    deals, deals_source = load_deals(
        Path(args.deals), allow_fetch=not args.no_fetch, force_fetch=args.fetch)

    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row

    before = journal_metrics(con)
    orphans_before = orphans_report(con, deals)

    backup_path = None
    if not args.dry_run:
        backup_path = backup_db(db_path)
        ensure_validity_column(con)

    stats = backfill_orphan_positions(con, deals, dry_run=args.dry_run)

    after = journal_metrics(con)
    orphans_after = orphans_report(con, deals)
    crosscheck = journal_crosscheck(con, deals)

    report = {
        "ran_at": now_iso(),
        "dry_run": bool(args.dry_run),
        "db": str(db_path),
        "backup": str(backup_path) if backup_path else None,
        "deals_loaded": len(deals),
        "deals_source": deals_source,
        "before": before,
        "rows_added": stats["rows_added"],
        "sum_pnl_added": stats["sum_pnl_added"],
        "after": after,
        "orphans_before": {k: v for k, v in orphans_before.items() if k != "remaining"},
        "orphans_after": orphans_after,
        "crosscheck": crosscheck,
        "skipped": stats["skipped"],
        "tickets_added": stats["tickets"],
        "ok": {
            "crosscheck_diff_zero": abs(crosscheck["diff"]) <= 0.01,
            "no_duplicate_valid_rows": not crosscheck["duplicate_valid_rows"],
            "no_orphans_remaining": orphans_after["count"] == 0,
            "rows_match_sum": abs(
                round(after["sum_pnl_valid"] - before["sum_pnl_valid"], 2)
                - stats["sum_pnl_added"]) <= 0.01 if not args.dry_run else True,
        },
    }

    if not args.dry_run:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        Path(str(args.report).replace(".json", "_details.json")).write_text(
            json.dumps(stats["details"], ensure_ascii=False, indent=1), encoding="utf-8")

    if not args.quiet:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
