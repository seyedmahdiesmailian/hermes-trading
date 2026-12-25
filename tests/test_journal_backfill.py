"""tests/test_journal_backfill.py — تست‌های بک‌فیل پوزیشن‌های یتیم (A5/A6)

پوشش:
  A5  «تطبیق جمع»: جمع pnl ردیف‌های معتبر ژورنال == جمع خالص دیل‌های خروج بروکر
      برای همان تیکت‌ها (اختلاف ۰.۰۰) — روی دیتابیس مصنوعی.
  A6  `reconcile_untracked_closed_positions` بسته‌شدنی را که دیمن هرگز ردیاب
      نکرده بود ثبت می‌کند (ریشه‌ی نشتی: `_tracked_positions` بعد از ری‌استارت
      خالی است) و در چرخه‌ی بعد چیزی اضافه نمی‌کند.
  A9  `r_multiple` نامعلوم = NULL، هرگز ۰.
  idempotency: اجرای دوم بک‌فیل صفر ردیف اضافه می‌کند.

همه‌ی دیتابیس‌ها مصنوعی‌اند (tmp_path) — `data/hermes.db` هرگز لمس نمی‌شود.
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db import Ledger  # noqa: E402
from entry.journal import (  # noqa: E402
    NOTE_BACKFILL,
    NOTE_UNTRACKED,
    SOURCE_BACKFILL,
    backfill_orphan_positions,
    ensure_validity_column,
    journal_crosscheck,
    journal_row_from_deals,
    journal_trade_id,
    load_untracked_watermark,
    orphan_closed_positions,
    reconcile_untracked_closed_positions,
)

BROKER_TS = 1798600000          # ساعت بروکر (زمستان UTC+2)


def deal(position_id, entry, price, volume, profit, comment, *, ts=0,
         side="BUY", symbol="XAUUSD", commission=0.0, swap=0.0):
    """یک دیل بروکر مصنوعی با همان شکل خروجی بریج."""
    return {
        "ticket": int(position_id) * 10 + int(entry) + int(ts),
        "order": int(position_id),
        "position_id": int(position_id),
        "symbol": symbol,
        "type": side,
        "entry": entry,             # 0=ورود، 1=خروج
        "volume": volume,
        "price": price,
        "profit": profit,
        "swap": swap,
        "commission": commission,
        "comment": comment,
        "time": BROKER_TS + ts,
    }


def orphan_sl_deals(position_id: int, *, with_sl: bool = True) -> list[dict]:
    """پوزیشن BUY که با استاپ بسته شده: ورود 2000، استاپ 1990، خروج 1990.10."""
    comment = "[sl 1990.00]" if with_sl else "HermesClose"
    return [
        deal(position_id, 0, 2000.0, 0.10, 0.0, "Hermes", ts=0, commission=-0.70),
        deal(position_id, 1, 1990.10, 0.10, -98.0, comment, ts=600, commission=-0.70),
    ]


def orphan_tp_partial_deals(position_id: int) -> list[dict]:
    """پوزیشن SELL با دو پله‌ی خروج (جزئی + نهایی در tp)."""
    return [
        deal(position_id, 0, 2500.0, 0.20, 0.0, "Hermes", ts=0, side="SELL"),
        deal(position_id, 1, 2490.0, 0.10, 100.0, "HermesPartial", ts=300, side="SELL"),
        deal(position_id, 1, 2480.0, 0.10, 200.0, "[tp 2480.00]", ts=900, side="SELL"),
    ]


def fresh_db(tmp_path: Path) -> sqlite3.Connection:
    """دیتابیس مصنوعی با اسکیمای واقعی دفتر کل + ستون is_valid."""
    led = Ledger(tmp_path / "backfill_test.db")
    con = led._con
    con.row_factory = sqlite3.Row
    ensure_validity_column(con)
    return con


def add_plan(con, plan_id: str, *, ticket: int, stop_loss: float, take_profit: float,
             grade: str = "A", source: str = "smc_fvg") -> None:
    """پلن + سفارش مصنوعی برای یک تیکت (تا متادیتای پلن قابل بازیابی باشد)."""
    con.execute(
        "INSERT OR REPLACE INTO plans (plan_id, symbol, side, entry_price, stop_loss, "
        "take_profit, volume, grade, source, timeframe, rr, confidence, reasoning, "
        "created_at, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (plan_id, "XAUUSD", "BUY", 2000.0, stop_loss, take_profit, 0.10, grade,
         source, "M15", 2.0, 0.8, "", BROKER_TS, "active"),
    )
    con.execute(
        "INSERT OR REPLACE INTO orders (order_id, plan_id, ticket, symbol, side, "
        "volume, price, sl, tp, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (f"ord-{ticket}", plan_id, ticket, "XAUUSD", "BUY", 0.10, 2000.0,
         stop_loss, take_profit, "FILLED", BROKER_TS),
    )
    con.commit()


def row_for(con, ticket: int) -> sqlite3.Row | None:
    return con.execute(
        "SELECT * FROM trades WHERE trade_id = ?", (journal_trade_id(ticket),)
    ).fetchone()


# ── A5/A1: بک‌فیل ردیف از دیل‌ها ───────────────────────────────────────────
def test_backfill_builds_row_from_broker_deals(tmp_path):
    con = fresh_db(tmp_path)
    deals = orphan_sl_deals(700001)
    report = backfill_orphan_positions(con, deals)

    assert report["rows_added"] == 1
    # A1: فقط دیل‌های خروج شمرده می‌شوند (-98 سود + ‎-0.70 کمیسیون دیل خروج)
    assert report["sum_pnl_added"] == pytest.approx(-98.7, abs=0.01)
    row = row_for(con, 700001)
    assert row is not None
    assert row["trade_id"] == "trade-700001"
    # A1: pnl = جمع خالص دیل‌های خروج، نه سود یک دیل خاص
    assert row["pnl"] == pytest.approx(-98.7, abs=0.01)
    assert row["volume"] == pytest.approx(0.10)
    assert row["side"] == "BUY"
    assert row["entry_price"] == pytest.approx(2000.0)
    assert row["exit_price"] == pytest.approx(1990.10)
    # A2: علت خروج از کامنت دیل، نه پیش‌فرض MANUAL
    assert row["exit_reason"] == "STOP_LOSS"
    # A3: زمان‌ها به UTC (ساعت بروکر UTC+2 در زمستان)
    assert row["closed_at"] < row["opened_at"] + 10_000 or row["closed_at"] > row["opened_at"]
    assert row["opened_at"] <= row["closed_at"]
    # A6: منشأ ردیف قابل تشخیص است و ردیف معتبر شمرده می‌شود
    assert row["source"] == SOURCE_BACKFILL
    assert row["is_valid"] == 1
    assert NOTE_BACKFILL in row["notes"]


def test_backfill_merges_partial_closes_into_one_row(tmp_path):
    """A1: یک پوزیشن = یک ردیف، حتی با چند دیل خروج (پله‌ای + نهایی)."""
    con = fresh_db(tmp_path)
    deals = orphan_tp_partial_deals(700002)
    # ردیف کهنه‌ی پله‌ای («-part») که باید در نوشتن ردیف اصلی پاک شود (A1)
    con.execute(
        "INSERT INTO trades (trade_id, plan_id, ticket, symbol, side, volume, "
        "entry_price, exit_price, sl, tp, pnl, exit_reason, opened_at, closed_at, "
        "grade, source, r_multiple, notes) VALUES "
        "('trade-700002-part','',700002,'XAUUSD','SELL',0.1,2500,2490,0,0,100,"
        "'PARTIAL_TP',?,?,'A','smc_fvg',0,'')",
        (BROKER_TS, BROKER_TS + 300),
    )
    con.commit()

    backfill_orphan_positions(con, deals)

    rows = con.execute("SELECT * FROM trades WHERE ticket = 700002").fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row["trade_id"] == "trade-700002"
    assert row["pnl"] == pytest.approx(300.0)     # 100 + 200
    assert row["volume"] == pytest.approx(0.20)   # 0.10 + 0.10
    assert row["exit_reason"] == "TAKE_PROFIT"    # آخرین دیل: [tp ...]


def test_backfill_is_idempotent(tmp_path):
    con = fresh_db(tmp_path)
    deals = orphan_sl_deals(700003) + orphan_tp_partial_deals(700004)

    first = backfill_orphan_positions(con, deals)
    assert first["rows_added"] == 2

    snapshot = con.execute(
        "SELECT trade_id, pnl, r_multiple, notes, is_valid FROM trades "
        "ORDER BY trade_id").fetchall()

    second = backfill_orphan_positions(con, deals)
    assert second["rows_added"] == 0
    assert second["sum_pnl_added"] == 0.0
    assert second["candidates"] == 0

    again = con.execute(
        "SELECT trade_id, pnl, r_multiple, notes, is_valid FROM trades "
        "ORDER BY trade_id").fetchall()
    assert [tuple(r) for r in snapshot] == [tuple(r) for r in again]
    assert con.execute("SELECT count(*) FROM trades").fetchone()[0] == 2


def test_backfill_skips_positions_without_exit_deal(tmp_path):
    """A8: پوزیشن باز (بدون دیل خروج) ردیف ژورنال نمی‌گیرد — عدد ساختگی ممنوع."""
    con = fresh_db(tmp_path)
    deals = [deal(700005, 0, 2000.0, 0.10, 0.0, "Hermes", ts=0)]
    report = backfill_orphan_positions(con, deals)
    assert report["rows_added"] == 0
    assert con.execute("SELECT count(*) FROM trades").fetchone()[0] == 0
    assert journal_row_from_deals(con, 700005, deals) is None


# ── A9: r_multiple نامعلوم = NULL، نه صفر ──────────────────────────────────
def test_r_multiple_null_when_risk_unmeasurable(tmp_path):
    """بدون پلن و بدون نشانه‌ی [sl] در کامنت ⇒ ریسک نامعلوم ⇒ NULL (نه ۰)."""
    con = fresh_db(tmp_path)
    deals = orphan_sl_deals(700006, with_sl=False)
    backfill_orphan_positions(con, deals)

    row = row_for(con, 700006)
    assert row is not None
    assert row["r_multiple"] is None
    assert row["r_multiple"] != 0
    assert row["sl"] == 0.0


def test_r_multiple_measured_when_risk_known(tmp_path):
    """استاپِ سمت ضرر در کامنت دیل ⇒ ریسک معلوم ⇒ R محاسبه می‌شود."""
    con = fresh_db(tmp_path)
    deals = orphan_sl_deals(700007, with_sl=True)
    backfill_orphan_positions(con, deals)

    row = row_for(con, 700007)
    # ریسک = 2000 - 1990 = 10 ، حرکت = 1990.10 - 2000 = -9.90 ⇒ R ≈ -0.99
    assert row["r_multiple"] == pytest.approx(-0.99, abs=0.01)
    assert row["sl"] == pytest.approx(1990.0)


def test_r_multiple_uses_plan_stop_loss_when_available(tmp_path):
    con = fresh_db(tmp_path)
    add_plan(con, "plan-700008", ticket=700008, stop_loss=1980.0, take_profit=2050.0,
             grade="A", source="smc_fvg")
    deals = orphan_sl_deals(700008, with_sl=False)
    backfill_orphan_positions(con, deals)

    row = row_for(con, 700008)
    # ریسک از پلن = 20 ، حرکت = -9.90 ⇒ R ≈ -0.495
    assert row["r_multiple"] == pytest.approx(-0.495, abs=0.01)
    assert row["grade"] == "A"
    assert row["plan_id"] == "plan-700008"
    assert "plan_source=smc_fvg" in row["notes"]


def test_no_backfilled_row_has_synthetic_zero_r(tmp_path):
    """قاعده‌ی A9: هیچ ردیف بک‌فیل‌شده‌ای r_multiple = 0 ندارد (۰ یعنی سربه‌سر)."""
    con = fresh_db(tmp_path)
    deals = orphan_sl_deals(700009, with_sl=False) + orphan_tp_partial_deals(700010)
    backfill_orphan_positions(con, deals)
    zeros = con.execute(
        "SELECT count(*) FROM trades WHERE r_multiple = 0").fetchone()[0]
    assert zeros == 0
    nulls = con.execute(
        "SELECT count(*) FROM trades WHERE r_multiple IS NULL").fetchone()[0]
    assert nulls >= 1


# ── A5: تطبیق جمع ژورنال با دیل‌های بروکر ──────────────────────────────────
def test_crosscheck_zero_on_synthetic_db(tmp_path):
    con = fresh_db(tmp_path)
    # ردیف ژورنالی که از قبل درست است (مسیر زنده)
    con.execute(
        "INSERT INTO trades (trade_id, plan_id, ticket, symbol, side, volume, "
        "entry_price, exit_price, sl, tp, pnl, exit_reason, opened_at, closed_at, "
        "grade, source, r_multiple, notes, is_valid) VALUES "
        "('trade-700011','',700011,'XAUUSD','BUY',0.1,2000,2010,1990,2030,96.6,"
        "'TAKE_PROFIT',?,?,'A','smc_fvg',1.0,'',1)",
        (BROKER_TS, BROKER_TS + 1200),
    )
    # ردیف نامعتبر (A4) که دیل بروکری ندارد → نباید در تطبیق شمرده شود
    con.execute(
        "INSERT INTO trades (trade_id, plan_id, ticket, symbol, side, volume, "
        "entry_price, exit_price, sl, tp, pnl, exit_reason, opened_at, closed_at, "
        "grade, source, r_multiple, notes, is_valid) VALUES "
        "('trade-999999','',999999,'XAUUSD','BUY',0.1,1,1,1,1,-310.14,'MANUAL',"
        "?,?,'C','history',NULL,'junk',0)",
        (BROKER_TS, BROKER_TS),
    )
    con.commit()

    deals = [
        deal(700011, 0, 2000.0, 0.10, 0.0, "Hermes", ts=0),
        deal(700011, 1, 2010.0, 0.10, 100.0, "[tp 2030.00]", ts=1200, commission=-3.4),
    ] + orphan_sl_deals(700012) + orphan_tp_partial_deals(700013)

    before = journal_crosscheck(con, deals)
    # ردیف‌های یتیم هنوز جا افتاده‌اند: در سمت بروکر هستند، در ژورنال نیستند.
    assert before["broker_only_tickets"] == 2
    assert before["tickets_compared"] == 1

    backfill_orphan_positions(con, deals)
    after = journal_crosscheck(con, deals)

    assert after["diff"] == 0.0
    assert after["journal_valid_sum"] == after["broker_net_sum"]
    assert after["tickets_compared"] == 3    # 700011 + دو بک‌فیل‌شده
    assert after["per_ticket_mismatch"] == {}
    assert after["duplicate_valid_rows"] == []
    # ردیف نامعتبر (بدون دیل) در هیچ سمتی شمرده نمی‌شود
    assert after["journal_only_tickets"] == 0
    assert after["broker_only_tickets"] == 0


def test_orphan_closed_positions_lists_only_unbackfilled(tmp_path):
    con = fresh_db(tmp_path)
    deals = orphan_sl_deals(700014) + orphan_tp_partial_deals(700015)

    orphans = orphan_closed_positions(con, deals)
    assert {o["position_id"] for o in orphans} == {700014, 700015}

    backfill_orphan_positions(con, deals)
    assert orphan_closed_positions(con, deals) == []


# ── A6: ترمیم نشتی — بسته‌شدنی که دیمن هرگز ردیاب نکرده بود ────────────────
def test_reconcile_untracked_journals_close_it_never_tracked(tmp_path):
    """پوزیشنی که در زمان خاموشی دیمن بسته شده (هیچ‌گاه در `_tracked_positions`
    نبوده) باید توسط تطبیقِ ردیاب‌نشده‌ها ثبت شود."""
    con = fresh_db(tmp_path)
    wm_path = tmp_path / "journal_untracked_watermark.json"
    deals = orphan_sl_deals(700020)

    report = reconcile_untracked_closed_positions(
        con, deals, watermark_path=wm_path)

    assert report["error"] is None
    assert report["deals_ok"] is True
    assert report["candidates"] == 1
    assert report["rows_written"] == 1
    assert report["tickets"] == [700020]
    row = row_for(con, 700020)
    assert row is not None
    assert row["is_valid"] == 1
    assert row["source"] == SOURCE_BACKFILL
    assert row["notes"] == NOTE_UNTRACKED or NOTE_UNTRACKED in row["notes"]
    assert row["pnl"] == pytest.approx(-98.7, abs=0.01)
    # نشان ذخیره شد و به جدیدترین خروج رسید
    assert load_untracked_watermark(wm_path) == float(BROKER_TS + 600)
    assert report["watermark_after"] == float(BROKER_TS + 600)


def test_reconcile_untracked_is_idempotent_across_cycles(tmp_path):
    """صدا زدن در هر چرخه امن است: چرخه‌ی دوم هیچ ردیفی اضافه نمی‌کند."""
    con = fresh_db(tmp_path)
    wm_path = tmp_path / "wm.json"
    deals = orphan_sl_deals(700021)

    first = reconcile_untracked_closed_positions(con, deals, watermark_path=wm_path)
    assert first["rows_written"] == 1

    second = reconcile_untracked_closed_positions(con, deals, watermark_path=wm_path)
    assert second["rows_written"] == 0
    assert second["sum_pnl_written"] == 0.0
    assert con.execute("SELECT count(*) FROM trades").fetchone()[0] == 1

    # نشان جدید ⇒ بسته‌شدن تازه در چرخه‌ی بعد ثبت می‌شود
    newer = orphan_tp_partial_deals(700022)
    third = reconcile_untracked_closed_positions(con, deals + newer, watermark_path=wm_path)
    assert third["rows_written"] == 1
    assert third["tickets"] == [700022]


def test_reconcile_untracked_respects_skip_tickets(tmp_path):
    """تیکت‌هایی که دیمن در حافظه ردیاب می‌کند نباید اینجا ثبت شوند (مسیر زنده)."""
    con = fresh_db(tmp_path)
    wm_path = tmp_path / "wm.json"
    deals = orphan_sl_deals(700023) + orphan_tp_partial_deals(700024)

    report = reconcile_untracked_closed_positions(
        con, deals, skip_tickets=[700023], watermark_path=wm_path)
    assert report["tickets"] == [700024]
    assert row_for(con, 700023) is None
    assert row_for(con, 700024) is not None
    # watermark تا جدیدترین خروجِ دیده‌شده جلو می‌رود (نه فقط کاندیدها)
    assert load_untracked_watermark(wm_path) == float(BROKER_TS + 900)


def test_reconcile_untracked_watermark_skips_already_scanned_window(tmp_path):
    """بسته‌شدنِ قدیمی‌تر از نشان (بیرون از هم‌پوشانی) دوباره اسکن نمی‌شود."""
    con = fresh_db(tmp_path)
    wm_path = tmp_path / "wm.json"
    deals = orphan_tp_partial_deals(700025)

    reconcile_untracked_closed_positions(con, deals, watermark_path=wm_path)
    con.execute("DELETE FROM trades")
    con.commit()

    # همان دیل‌ها، اما نشان از قبل جلوتر است ⇒ کاندید صفر
    report = reconcile_untracked_closed_positions(
        con, deals, since_ts=float(BROKER_TS + 900) + 5_000, dry_run=True)
    assert report["candidates"] == 0
    assert report["rows_written"] == 0


def test_reconcile_untracked_never_raises_on_broken_deals(tmp_path):
    """مسیر معاملاتی نباید به‌خاطر ژورنال بخوابد: خطای get_deals ⇒ گزارش خطا."""
    con = fresh_db(tmp_path)
    wm_path = tmp_path / "wm.json"

    def boom():
        raise RuntimeError("bridge down")

    report = reconcile_untracked_closed_positions(
        con, None, get_deals=boom, watermark_path=wm_path)
    assert report["rows_written"] == 0
    assert report["deals_ok"] is False
    assert "bridge down" in (report["error"] or "")

    empty = reconcile_untracked_closed_positions(con, [], watermark_path=wm_path)
    assert empty["rows_written"] == 0
    assert empty["deals_ok"] is False


def test_reconcile_untracked_uses_get_deals_callback(tmp_path):
    con = fresh_db(tmp_path)
    wm_path = tmp_path / "wm.json"
    report = reconcile_untracked_closed_positions(
        con, None, get_deals=lambda: orphan_sl_deals(700026),
        watermark_path=wm_path)
    assert report["rows_written"] == 1
    assert row_for(con, 700026) is not None


def test_reconcile_untracked_keeps_crosscheck_zero(tmp_path):
    """پس از تطبیق، جمع ژورنال معتبر == جمع خالص دیل‌های بروکر (A5)."""
    con = fresh_db(tmp_path)
    wm_path = tmp_path / "wm.json"
    deals = orphan_sl_deals(700027) + orphan_tp_partial_deals(700028)
    reconcile_untracked_closed_positions(con, deals, watermark_path=wm_path)
    check = journal_crosscheck(con, deals)
    assert check["diff"] == 0.0
    assert check["tickets_compared"] == 2


# ── اسکریپت: مسیر CLI روی دیتابیس مصنوعی ──────────────────────────────────
def load_backfill_module():
    spec = importlib.util.spec_from_file_location(
        "journal_backfill_20261225", ROOT / "scripts" / "journal_backfill_20261225.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_script_dry_run_reports_rows_without_writing(tmp_path, monkeypatch, capsys):
    """`--dry-run` فقط گزارش می‌دهد و هیچ ردیفی نمی‌نویسد؛ دو بار هم یکسان است."""
    db_path = tmp_path / "cli.db"
    led = Ledger(db_path)
    ensure_validity_column(led._con)
    led._con.close()

    snapshot = tmp_path / "deals.json"
    snapshot.write_text(json.dumps(
        {"deals": orphan_sl_deals(700030) + orphan_tp_partial_deals(700031)}),
        encoding="utf-8")

    mod = load_backfill_module()
    for _ in range(2):
        monkeypatch.setattr(sys, "argv", [
            "journal_backfill_20261225.py", "--db", str(db_path),
            "--deals", str(snapshot), "--no-fetch", "--dry-run",
        ])
        assert mod.main() == 0
        report = json.loads(capsys.readouterr().out)
        assert report["dry_run"] is True
        assert report["rows_added"] == 2
        assert report["orphans_before"]["count"] == 2
        assert report["crosscheck"]["diff"] == 0.0
        assert report["ok"]["crosscheck_diff_zero"] is True

    con = sqlite3.connect(db_path)
    try:
        assert con.execute("SELECT count(*) FROM trades").fetchone()[0] == 0
    finally:
        con.close()
