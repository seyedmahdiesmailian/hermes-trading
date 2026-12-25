#!/usr/bin/env python3
"""scripts/journal_repair_20261225.py — ترمیم ژورنال (FIX_BACKLOG مرحله ۱)

چه چیزی را درست می‌کند؟
  A1  ردیف‌های «-part» + ردیف اصلی برای یک پوزیشن → یک ردیف. `pnl` هر ردیف =
      جمع خالص دیل‌های واقعی خروج همان `position_id`. (پیش‌تر `pnl` ردیف اصلی
      سود انباشته‌ی کل پوزیشن بود و ردیف پله‌ای هم همان سود را جدا می‌نوشت →
      دوبرابر‌شماری.)
  A2  `exit_reason` از کامنت دیل + فاصله‌ی قیمت تا SL/TP استنتاج می‌شود؛
      `MANUAL` فقط وقتی هیچ شاهدی نیست.
  A3  `opened_at`/`closed_at` به UTC تبدیل می‌شوند (ساعت بروکر UTC+2/+3).
  A4  ردیف‌های `source='history'` و ردیف‌هایی که هیچ دیل بروکری ندارند با
      `is_valid=0` علامت می‌خورند و دیگر در تجمیع‌ها شمرده نمی‌شوند.
  A9  `pnl`/`r_multiple`/`grade` از نظر اسکیما nullable می‌شوند؛ `r_multiple`
      نامعلوم NULL می‌ماند (نه صفر).

ایمنی:
  * قبل از هر تغییری با `sqlite3` backup API یک کپی در `data/backups/` می‌گیرد.
  * idempotent است: اجرای دوباره هیچ تغییری ایجاد نمی‌کند.
  * ردیف‌های حذف‌شده در جدول `trades_superseded` بایگانی می‌شوند (داده گم نمی‌شود).
  * منبع حقیقت = دیل‌های بروکر. اگر بریج در دسترس نباشد، از اسنپ‌شات
    `data/ops/broker_deals_20261225.json` استفاده می‌کند.

اجرا:
    .venv/bin/python scripts/journal_repair_20261225.py --dry-run
    .venv/bin/python scripts/journal_repair_20261225.py
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from entry.journal import (  # noqa: E402
    NOTE_HISTORY_BACKFILL,
    NOTE_REPAIRED,
    NOTE_UNVERIFIED,
    SOURCE_BACKFILL,
    broker_to_utc,
    derive_exit_reason,
    measure_broker_offset,
    offset_for_broker_ts,
    position_facts,
    r_multiple_from_prices,
)

DB_PATH = ROOT / "data" / "hermes.db"
BACKUP_DIR = ROOT / "data" / "backups"
OPS_DIR = ROOT / "data" / "ops"
DEALS_SNAPSHOT = OPS_DIR / "broker_deals_20261225.json"
REPORT_PATH = OPS_DIR / "journal_repair_20261225.json"

#: ستون‌های جدول trades بعد از بازسازی (A9: pnl/r_multiple/grade بدون NOT NULL)
TRADES_DDL = """
CREATE TABLE {name} (
    trade_id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    ticket INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    volume REAL NOT NULL,
    entry_price REAL NOT NULL,
    exit_price REAL NOT NULL,
    sl REAL NOT NULL,
    tp REAL NOT NULL,
    pnl REAL,
    exit_reason TEXT NOT NULL,
    opened_at REAL NOT NULL,
    closed_at REAL NOT NULL,
    grade TEXT,
    source TEXT NOT NULL DEFAULT 'signal',
    r_multiple REAL,
    notes TEXT DEFAULT '',
    trade_payload TEXT,
    is_valid INTEGER NOT NULL DEFAULT 1
)
"""

COLS = (
    "trade_id, plan_id, ticket, symbol, side, volume, entry_price, exit_price, "
    "sl, tp, pnl, exit_reason, opened_at, closed_at, grade, source, r_multiple, "
    "notes, trade_payload, is_valid"
)


# ── کمکی‌ها ────────────────────────────────────────────────────────────────
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def backup_db(db_path: Path) -> Path:
    """کپی ایمن دیتابیس با sqlite3 backup API (معادل `.backup`)."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = BACKUP_DIR / f"hermes_pre_journal_repair_{stamp}.db"
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def load_deals(snapshot: Path, allow_fetch: bool) -> list[dict]:
    """دیل‌های بروکر: اول اسنپ‌شات، بعد (در صورت اجازه) دریافت زنده از بریج."""
    if snapshot.exists():
        data = json.loads(snapshot.read_text(encoding="utf-8"))
        return data.get("deals", data) if isinstance(data, dict) else data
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
    return deals


def plan_stop_loss(con, ticket: int, plan_id: str) -> float:
    """استاپ اولیه‌ی پلن: از orders.ticket و در نبود آن از خود plan_id."""
    row = con.execute(
        "SELECT p.plan_id, p.stop_loss FROM orders o JOIN plans p ON p.plan_id = o.plan_id "
        "WHERE o.ticket = ? ORDER BY o.created_at DESC LIMIT 1",
        (ticket,),
    ).fetchone()
    if row and row["stop_loss"]:
        return float(row["stop_loss"])
    if plan_id:
        row = con.execute(
            "SELECT stop_loss FROM plans WHERE plan_id = ?", (plan_id,)
        ).fetchone()
        if row and row["stop_loss"]:
            return float(row["stop_loss"])
    return 0.0


def plan_grade_source(con, ticket: int, plan_id: str) -> tuple[str, str] | None:
    row = con.execute(
        "SELECT p.grade, p.source FROM orders o JOIN plans p ON p.plan_id = o.plan_id "
        "WHERE o.ticket = ? ORDER BY o.created_at DESC LIMIT 1",
        (ticket,),
    ).fetchone()
    if row:
        return str(row["grade"]), str(row["source"])
    if plan_id:
        row = con.execute(
            "SELECT grade, source FROM plans WHERE plan_id = ?", (plan_id,)
        ).fetchone()
        if row:
            return str(row["grade"]), str(row["source"])
    return None


# ── اسکیما ─────────────────────────────────────────────────────────────────
def schema_step(con) -> dict:
    """AFزودن is_valid و nullable کردن pnl/r_multiple/grade. idempotent."""
    info = {r[1]: r for r in con.execute("PRAGMA table_info(trades)").fetchall()}
    changed = {"added_is_valid": False, "rebuilt_trades": False}

    if "is_valid" not in info:
        con.execute("ALTER TABLE trades ADD COLUMN is_valid INTEGER NOT NULL DEFAULT 1")
        con.commit()
        changed["added_is_valid"] = True
        info = {r[1]: r for r in con.execute("PRAGMA table_info(trades)").fetchall()}

    # A9: pnl/grade باید NULL بپذیرند (r_multiple از قبل NOT NULL نبود)
    need_rebuild = info["pnl"][3] == 1 or info["grade"][3] == 1
    if info["r_multiple"][3] == 1:
        need_rebuild = True
    if need_rebuild:
        con.execute("PRAGMA foreign_keys=OFF")
        con.execute("BEGIN IMMEDIATE")
        con.execute("DROP TABLE IF EXISTS trades_new")
        con.execute(TRADES_DDL.format(name="trades_new"))
        con.execute(f"INSERT INTO trades_new ({COLS}) SELECT {COLS} FROM trades")
        con.execute("DROP TABLE trades")
        con.execute("ALTER TABLE trades_new RENAME TO trades")
        con.commit()
        changed["rebuilt_trades"] = True

    # بایگانی ردیف‌های حذف‌شده (داده گم نشود)
    con.execute(
        """CREATE TABLE IF NOT EXISTS trades_superseded (
               trade_id TEXT PRIMARY KEY, ticket INTEGER, trade_payload TEXT,
               pnl REAL, exit_reason TEXT, notes TEXT, archived_at REAL
           )"""
    )
    con.commit()
    return changed


# ── گزارش ──────────────────────────────────────────────────────────────────
def snapshot_metrics(con) -> dict:
    def one(sql, *args):
        return con.execute(sql, args).fetchone()[0]

    has_valid = "is_valid" in {r[1] for r in con.execute("PRAGMA table_info(trades)")}
    vf = " AND is_valid = 1" if has_valid else ""
    return {
        "rows": one("SELECT count(*) FROM trades"),
        "rows_valid": one(f"SELECT count(*) FROM trades WHERE 1=1{vf}"),
        "distinct_tickets": one("SELECT count(DISTINCT ticket) FROM trades"),
        "partial_rows": one("SELECT count(*) FROM trades WHERE trade_id LIKE '%-part'"),
        "history_rows": one("SELECT count(*) FROM trades WHERE source = 'history'"),
        "sum_pnl_all": round(one("SELECT coalesce(sum(pnl),0) FROM trades") or 0.0, 2),
        "sum_pnl_valid": round(one(f"SELECT coalesce(sum(pnl),0) FROM trades WHERE 1=1{vf}") or 0.0, 2),
        "sum_r_all": round(one("SELECT coalesce(sum(r_multiple),0) FROM trades") or 0.0, 3),
        "sum_r_valid": round(one(f"SELECT coalesce(sum(r_multiple),0) FROM trades WHERE 1=1{vf}") or 0.0, 3),
        "null_r_valid": one(f"SELECT count(*) FROM trades WHERE r_multiple IS NULL{vf}"),
        "opened_after_closed_all": one(
            "SELECT count(*) FROM trades WHERE opened_at > closed_at"),
        "opened_after_closed_valid": one(
            f"SELECT count(*) FROM trades WHERE opened_at > closed_at{vf}"),
        "negative_duration_valid": one(
            f"SELECT count(*) FROM trades WHERE closed_at > 0 AND opened_at > 0 AND closed_at - opened_at <= 0{vf}"),
        "reasons": {
            r[0]: r[1] for r in con.execute(
                f"SELECT exit_reason, count(*) FROM trades WHERE 1=1{vf} GROUP BY exit_reason ORDER BY 2 DESC"
            ).fetchall()
        },
    }


# ── ترمیم ──────────────────────────────────────────────────────────────────
def repair(con, deals: list[dict], *, dry_run: bool) -> dict:
    rows = con.execute("SELECT * FROM trades ORDER BY ticket, closed_at").fetchall()
    by_ticket: dict[int, list] = {}
    for r in rows:
        by_ticket.setdefault(int(r["ticket"]), []).append(r)

    known_cols = set(rows[0].keys()) if rows else set()
    stats = {"updated": 0, "unchanged": 0, "merged_deleted": 0, "invalidated": 0,
             "newly_invalidated": 0, "opened_at_fixed": 0, "details": []}

    for ticket, group in by_ticket.items():
        # ردیف مرجع: trade-<ticket> اگر بود، وگرنه اولین ردیف گروه
        canonical = next((r for r in group if r["trade_id"] == f"trade-{ticket}"), group[0])
        facts = position_facts(deals, ticket)
        new: dict = {"trade_id": f"trade-{ticket}"}

        if canonical["source"] == "history":
            # ── A4: بک‌فیلد آشغال. زمان‌ها دست‌نخورده می‌مانند (opened==closed) و
            # ردیف برای همیشه از تجمیع‌ها بیرون می‌رود.
            # A9: r_multiple هرگز اندازه‌گیری نشده بود (۰ ساختگی) → NULL.
            # grade دست‌نخورده می‌ماند چون reader قدیمی core/db.py مقدار NULL را
            # با SetupGrade(None) می‌خواند و می‌شکند (اصلاحش کار stage 2 است).
            new.update(trade_id=canonical["trade_id"], is_valid=0,
                       r_multiple=None, notes=NOTE_HISTORY_BACKFILL)
        elif canonical["source"] == SOURCE_BACKFILL:
            # ── A6: ردیف‌های بک‌فیل با همان تابع مشترک `journal_row_from_deals`
            # از دیل‌های بروکر ساخته شده‌اند (pnl/علت خروج/R یکسان با مسیر زنده).
            # بازنویسی‌شان از این مسیر فقط notes (منشأ بک‌فیل) و r_multiple
            # اندازه‌گیری‌شده را از دست می‌داد، چون اینجا استاپ اولیه فقط از
            # جدول پلن می‌آید. پس دست‌نخورده می‌مانند.
            new.update(trade_id=canonical["trade_id"])
        elif facts is None:
            # ── A4/A8: هیچ دیل بروکری برای این تیکت نیست → pnl قابل تأیید نیست.
            new.update(trade_id=canonical["trade_id"], is_valid=0,
                       r_multiple=None, notes=NOTE_UNVERIFIED)
        else:
            # ── A1/A2/A3: مقادیر درست از دیل‌های واقعی همان position_id
            measured = measure_broker_offset(canonical["closed_at"], facts.last_exit_ts)
            opened_at = facts.opened_at_utc(measured) or broker_to_utc(
                canonical["opened_at"], measured)
            closed_at = facts.closed_at_utc(measured)
            entry_price = facts.entry_price or canonical["entry_price"]
            exit_price = facts.exit_price or canonical["exit_price"]
            is_buy = str(canonical["side"]).upper() == "BUY"
            reason = derive_exit_reason(
                comment=facts.last_exit_comment, exit_price=exit_price,
                open_price=entry_price, is_buy=is_buy,
                sl=canonical["sl"], tp=canonical["tp"], net_pnl=facts.net_pnl,
            )
            # A9: R فقط با ریسک معلوم؛ وگرنه NULL
            initial_sl = plan_stop_loss(con, ticket, canonical["plan_id"] or "")
            r_mult = r_multiple_from_prices(
                entry_price=entry_price, exit_price=exit_price,
                initial_sl=initial_sl, is_buy=is_buy,
            )
            grade, source = canonical["grade"], canonical["source"]
            meta = plan_grade_source(con, ticket, canonical["plan_id"] or "")
            if meta and meta[0] and meta[1]:
                grade, source = meta
            new.update(
                pnl=facts.net_pnl,
                volume=facts.closed_volume or canonical["volume"],
                entry_price=entry_price,
                exit_price=exit_price,
                exit_reason=reason.value,
                opened_at=opened_at,
                closed_at=closed_at,
                r_multiple=r_mult,
                grade=grade,
                source=source,
                notes=NOTE_REPAIRED,
                is_valid=1,
            )

        # ── ردیف‌های اضافه‌ی همان پوزیشن → بایگانی و حذف (A1) ──────────────
        for extra in group:
            if extra["trade_id"] == canonical["trade_id"]:
                continue
            stats["merged_deleted"] += 1
            if not dry_run:
                con.execute(
                    "INSERT OR REPLACE INTO trades_superseded "
                    "(trade_id, ticket, trade_payload, pnl, exit_reason, notes, archived_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (extra["trade_id"], ticket, extra["trade_payload"], extra["pnl"],
                     extra["exit_reason"], "superseded by " + new["trade_id"],
                     time.time()),
                )
                con.execute("DELETE FROM trades WHERE trade_id = ?", (extra["trade_id"],))

        # آیا تغییری لازم است؟ (idempotency)
        changed = canonical["trade_id"] != new["trade_id"] or any(
            canonical[k] != v for k, v in new.items() if k in known_cols
        )
        if "is_valid" in new and "is_valid" not in known_cols:
            changed = True  # ستون تازه اضافه شده؛ ردیف باید مقدار بگیرد
        if not changed:
            stats["unchanged"] += 1
            continue

        stats["updated"] += 1
        if "is_valid" in new and new["is_valid"] == 0:
            stats["invalidated"] += 1
            if canonical["trade_id"] != new["trade_id"] or known_cols and (
                "is_valid" not in known_cols or canonical["is_valid"] != 0
            ):
                stats["newly_invalidated"] += 1
        if "opened_at" in new and abs(canonical["opened_at"] - new["opened_at"]) > 1e-6:
            stats["opened_at_fixed"] += 1

        if not dry_run:
            upd_cols = [k for k in new if k != "trade_id"]
            if upd_cols:
                con.execute(
                    f"UPDATE trades SET {', '.join(f'{k}=?' for k in upd_cols)} "
                    f"WHERE trade_id = ?",
                    [new[k] for k in upd_cols] + [canonical["trade_id"]],
                )
            if new["trade_id"] != canonical["trade_id"]:
                con.execute(
                    "UPDATE trades SET trade_id = ? WHERE trade_id = ?",
                    (new["trade_id"], canonical["trade_id"]),
                )
        stats["details"].append({"ticket": ticket, "before_pnl": canonical["pnl"],
                                 "after_pnl": new.get("pnl", canonical["pnl"]),
                                 "reason": new.get("exit_reason", canonical["exit_reason"])})

    if not dry_run:
        con.commit()
    return stats


def orphan_broker_positions(con, deals: list[dict]) -> dict:
    """پوزیشن‌های بسته‌شده‌ی بروکر که هیچ ردیفی در ژورنال ندارند (شاهد A5/A6).

    این‌ها معمولاً پوزیشن‌هایی هستند که دیمن آن‌ها را ندیده (ری‌استارت/قطعی
    بریج) و در تطبیق هم ثبت نشده‌اند. اسکریپت ترمیم آن‌ها را «نمی‌سازد»
    (سطح کار مرحله ۱ نیست) اما تعداد و سود خالصشان را گزارش می‌کند تا شکاف
    حساب معلوم باشد.
    """
    journaled = {int(r[0]) for r in con.execute("SELECT ticket FROM trades").fetchall()}
    by_pos: dict[int, list] = {}
    for d in deals:
        try:
            pid = int(d.get("position_id") or 0)
        except (TypeError, ValueError):
            continue
        if pid:
            by_pos.setdefault(pid, []).append(d)
    first_journal_ts = con.execute(
        "SELECT min(opened_at) FROM trades WHERE source != 'history'").fetchone()[0] or 0.0

    missing = []
    for pid, ds in by_pos.items():
        if pid in journaled:
            continue
        exits = [d for d in ds if int(d.get("entry", 1) or 0) in (1, 3)]
        if not exits:
            continue
        last_ts = max(float(d.get("time") or 0) for d in exits)
        missing.append({
            "position_id": pid,
            "net": round(sum(
                float(d.get("profit") or 0) + float(d.get("swap") or 0)
                + float(d.get("commission") or 0) for d in exits), 2),
            "last_exit_ts": last_ts,
            "after_journal_start": last_ts >= first_journal_ts,
        })
    return {
        "count": len(missing),
        "count_after_journal_start": sum(1 for m in missing if m["after_journal_start"]),
        "net_after_journal_start": round(
            sum(m["net"] for m in missing if m["after_journal_start"]), 2),
        "net_all": round(sum(m["net"] for m in missing), 2),
        "journal_start_ts": first_journal_ts,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="ترمیم ژورنال هرمس (مرحله ۱ بک‌لاگ)")
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--deals", default=str(DEALS_SNAPSHOT))
    ap.add_argument("--no-fetch", action="store_true", help="اجازه‌ی دریافت زنده از بریج نده")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--report", default=str(REPORT_PATH))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"دیتابیس پیدا نشد: {db_path}")
        return 1

    deals = load_deals(Path(args.deals), allow_fetch=not args.no_fetch)
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row

    before = snapshot_metrics(con)

    if args.dry_run:
        info = {r[1]: r for r in con.execute("PRAGMA table_info(trades)").fetchall()}
        schema_changed = {"added_is_valid": "is_valid" not in info,
                          "rebuilt_trades": info["pnl"][3] == 1 or info["grade"][3] == 1}
        stats = repair(con, deals, dry_run=True)
        after = None
        backup_path = None
    else:
        backup_path = backup_db(db_path)
        schema_changed = schema_step(con)
        stats = repair(con, deals, dry_run=False)
        after = snapshot_metrics(con)

    orphans = orphan_broker_positions(con, deals)

    report = {
        "ran_at": now_iso(),
        "dry_run": bool(args.dry_run),
        "db": str(db_path),
        "backup": str(backup_path) if backup_path else None,
        "deals_loaded": len(deals),
        "deals_source": str(args.deals),
        "schema": schema_changed,
        "stats": {k: v for k, v in stats.items() if k != "details"},
        "before": before,
        "after": after,
        "orphan_broker_positions": orphans,
    }
    if not args.dry_run:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        # جزئیات تغییرات برای رهگیری
        Path(str(args.report).replace(".json", "_details.json")).write_text(
            json.dumps(stats["details"], ensure_ascii=False, indent=1), encoding="utf-8")

    if not args.quiet:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
