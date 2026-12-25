"""tests/test_journal_stage1.py — تست‌های «صداقت ژورنال» (FIX_BACKLOG مرحله ۱)

پوشش:
  A1  یک پوزیشن = یک ردیف؛ pnl از جمع دیل‌های واقعی (پله‌ای + نهایی)
  A2  برچسب علت خروج از کامنت دیل + هندسه‌ی قیمت (نه پیش‌فرض MANUAL)
  A3  opened_at/closed_at به UTC
  A4  ردیف‌های source='history' هرگز در تجمیع‌ها شمرده نمی‌شوند
  A9  مقدار اندازه‌گیری‌نشده NULL است، نه صفر
"""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db import Ledger  # noqa: E402
from core.entities import (  # noqa: E402
    BrokerPosition,
    ExitReason,
    SetupGrade,
    Side,
    Trade,
)
from core.exits import ExitManager  # noqa: E402
from core.params import PositionCfg  # noqa: E402
from entry.hermes import HermesDaemon  # noqa: E402
from entry.journal import (  # noqa: E402
    DEAL_WINDOW_DAYS,
    NOTE_HISTORY_BACKFILL,
    NOTE_REPAIRED,
    NOTE_UNVERIFIED,
    broker_to_utc,
    derive_exit_reason,
    ensure_validity_column,
    has_validity_column,
    invalidate_row,
    journal_trade_id,
    measure_broker_offset,
    offset_for_broker_ts,
    position_facts,
    r_multiple_from_prices,
    valid_filter_sql,
    write_journal_row,
)


# ── داده‌ی مصنوعی ──────────────────────────────────────────────────────────
TICKET = 555001
OPEN_BROKER_TS = 1796000000          # ساعت بروکر (UTC+3 → UTC-3h)
BROKER_OFFSET = 3 * 3600


def deal(entry, price, volume, profit, comment, *, position_id=TICKET,
         ts=None, swap=0.0, commission=0.0, dtype="BUY"):
    return {
        "ticket": int(position_id) * 10 + int(entry),
        "order": int(position_id),
        "position_id": int(position_id),
        "symbol": "XAUUSD",
        "type": dtype,
        "entry": entry,          # 0=ورود، 1=خروج
        "volume": volume,
        "price": price,
        "profit": profit,
        "swap": swap,
        "commission": commission,
        "comment": comment,
        "time": OPEN_BROKER_TS + (ts if ts is not None else 0),
    }


def partial_close_deals() -> list[dict]:
    """یک پوزیشن BUY با دو پله‌ی بستن: ۵۰٪ در +۱۰ و ۵۰٪ نهایی با استاپ.

    دیل‌ها عمداً به‌هم‌ریخته‌اند تا مرتب‌سازی هم تست شود.
    """
    return [
        deal(1, 2010.0, 0.05, 50.0, "HermesPartial", ts=600, commission=-0.35),
        deal(0, 2000.0, 0.10, 0.0, "hms-smc-fvg-1", ts=0, commission=-0.70),
        deal(1, 2005.0, 0.05, -25.0, "[sl 2004.90]", ts=1200, commission=-0.35),
    ]


def make_ledger(tmpdir: str) -> Ledger:
    return Ledger(Path(tmpdir) / "test.db")


def save_trade_minimal(led: Ledger, *, trade_id: str, ticket: int = TICKET,
                       pnl: float | None = 10.0, source: str = "smc_fvg",
                       opened_at: float = 1796000000.0,
                       closed_at: float = 1796001000.0,
                       r_multiple: float | None = 1.0) -> None:
    led._con.execute(
        "INSERT OR REPLACE INTO trades (trade_id, plan_id, ticket, symbol, side, volume, "
        "entry_price, exit_price, sl, tp, pnl, exit_reason, opened_at, closed_at, grade, "
        "source, r_multiple, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (trade_id, "", ticket, "XAUUSD", "BUY", 0.1, 2000.0, 2010.0, 1990.0, 2030.0,
         pnl, ExitReason.STOP_LOSS.value, opened_at, closed_at, SetupGrade.A.value,
         source, r_multiple, ""),
    )
    led._con.commit()


def make_daemon(led: Ledger, deals: list[dict], *, dry_run: bool = False,
                open_time: float = OPEN_BROKER_TS) -> MagicMock:
    daemon = MagicMock(spec=HermesDaemon)
    daemon.cfg = MagicMock()
    daemon.cfg.symbol = "XAUUSD"
    daemon.dry_run = dry_run
    daemon.led = led
    daemon.notify = MagicMock()
    daemon._last_loss_time = 0.0
    cfg = PositionCfg(trailing_start_rr=1.5, breakeven_rr=1.0, max_hold_hours=24,
                      partial_tp_rr=1.5, partial_enabled=True)
    daemon.exits = ExitManager(cfg)
    daemon.exits.register_initial_sl(TICKET, 1990.0)
    daemon.mt5 = MagicMock()
    daemon.mt5.get_history_deals.return_value = deals
    daemon.mt5.get_open_positions.return_value = []
    daemon._tracked_positions = {
        TICKET: BrokerPosition(
            ticket=TICKET, symbol="XAUUSD", side=Side.BUY, volume=0.10,
            open_price=2000.0, current_price=2005.0, sl=2004.90, tp=2030.0,
            profit=-25.0, swap=0.0, commission=-0.70, open_time=open_time,
            comment="hms-smc-fvg-1",
        )
    }
    return daemon


def _new_exits(cfg):
    """(حذف شد) — ExitManager مستقیم در make_daemon ساخته می‌شود."""
    return ExitManager(cfg)


# ── A1: یک پوزیشن = یک ردیف، pnl از دیل‌های واقعی ─────────────────────────
class TestA1OneRowPerPosition(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.led = make_ledger(self._tmp.name)

    def tearDown(self):
        self.led.close()
        self._tmp.cleanup()

    def test_position_facts_sums_partial_and_final_deals(self):
        facts = position_facts(partial_close_deals(), TICKET)
        self.assertIsNotNone(facts)
        # 50.0-0.35 + (-25.0-0.35) = 24.30  (نه سود انباشته‌ی کل پوزیشن)
        self.assertAlmostEqual(facts.net_pnl, 24.30, places=2)
        self.assertAlmostEqual(facts.closed_volume, 0.10, places=4)
        self.assertTrue(facts.had_partial)
        self.assertEqual(facts.exit_deal_count, 2)
        self.assertAlmostEqual(facts.exit_price, 2005.0, places=2)
        self.assertAlmostEqual(facts.entry_price, 2000.0, places=2)
        self.assertEqual(facts.last_exit_comment, "[sl 2004.90]")

    def test_unknown_position_has_no_facts(self):
        self.assertIsNone(position_facts(partial_close_deals(), 999999))

    def test_reconcile_writes_exactly_one_row_per_position(self):
        daemon = make_daemon(self.led, partial_close_deals())
        HermesDaemon._reconcile_broker_closed_positions(daemon, [TICKET])
        # اجرای دوباره‌ی تطبیق (مثلاً پولینگ بعدی) نباید ردیف دوم بسازد
        daemon._tracked_positions = make_daemon(
            self.led, partial_close_deals())._tracked_positions
        HermesDaemon._reconcile_broker_closed_positions(daemon, [TICKET])

        rows = self.led._con.execute(
            "SELECT trade_id, pnl, volume, exit_reason FROM trades").fetchall()
        self.assertEqual(len(rows), 1, "برای یک پوزیشن باید دقیقاً یک ردیف باشد")
        row = rows[0]
        self.assertEqual(row["trade_id"], journal_trade_id(TICKET))
        self.assertNotIn("-part", row["trade_id"])
        self.assertAlmostEqual(row["pnl"], 24.30, places=2)
        self.assertAlmostEqual(row["volume"], 0.10, places=4)
        # A2: استاپ زیر entry → ضرر واقعی پوزیشن؟ اینجا net مثبت است و
        # قیمت خروج بالای entry → تریلینگ استاپ
        self.assertEqual(row["exit_reason"], ExitReason.TRAILING_STOP.value)

    def test_partial_then_final_reuses_one_row(self):
        """ردیف پله‌ای و ردیف نهایی روی همان trade_id می‌نشینند (UPSERT)."""
        facts = position_facts(partial_close_deals(), TICKET)
        base = dict(
            plan_id="hms-smc-fvg-1", ticket=TICKET, symbol="XAUUSD", side=Side.BUY,
            entry_price=2000.0, sl=2004.90, tp=2030.0, grade=SetupGrade.A,
            source="smc_fvg",
        )
        partial = Trade(
            trade_id=journal_trade_id(TICKET), volume=0.05, exit_price=2010.0,
            pnl=49.65, exit_reason=ExitReason.PARTIAL_TP,
            opened_at=broker_to_utc(OPEN_BROKER_TS), closed_at=broker_to_utc(OPEN_BROKER_TS + 600),
            r_multiple=0.66, **base,
        )
        write_journal_row(self.led._con, partial)
        self.assertEqual(
            self.led._con.execute("SELECT count(*) FROM trades").fetchone()[0], 1)

        final = Trade(
            trade_id=journal_trade_id(TICKET), volume=facts.closed_volume,
            exit_price=facts.exit_price, pnl=facts.net_pnl,
            exit_reason=ExitReason.PARTIAL_TP if facts.had_partial else ExitReason.MANUAL,
            opened_at=facts.opened_at_utc(BROKER_OFFSET),
            closed_at=facts.closed_at_utc(BROKER_OFFSET),
            r_multiple=0.24, **base,
        )
        write_journal_row(self.led._con, final)
        rows = self.led._con.execute(
            "SELECT trade_id, pnl, volume FROM trades").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["pnl"], 24.30, places=2)
        self.assertAlmostEqual(rows[0]["volume"], 0.10, places=4)

    def test_no_deal_means_no_fabricated_row(self):
        """بدون دیل واقعی، سود ساختگی (net_profit با حجم کهنه) نوشته نمی‌شود."""
        daemon = make_daemon(self.led, [])           # بریج دیل نمی‌دهد
        with patch("entry.hermes._journal_pending_record") as pending:
            HermesDaemon._reconcile_broker_closed_positions(daemon, [TICKET])
        self.assertEqual(
            self.led._con.execute("SELECT count(*) FROM trades").fetchone()[0], 0)
        daemon.notify.trade_closed.assert_not_called()
        # A8: نبودِ دیل باید ثبت شود (نه اینکه ردیف ساختگی نوشته شود)
        pending.assert_called_once()

    def test_deal_window_is_wider_than_one_day(self):
        self.assertGreater(DEAL_WINDOW_DAYS, 1)
        daemon = make_daemon(self.led, partial_close_deals())
        HermesDaemon._reconcile_broker_closed_positions(daemon, [TICKET])
        args, kwargs = daemon.mt5.get_history_deals.call_args
        days = kwargs.get("days", args[0] if args else None)
        self.assertEqual(days, DEAL_WINDOW_DAYS)


# ── A2: برچسب علت خروج ────────────────────────────────────────────────────
class TestA2ExitReasonLabelling(unittest.TestCase):
    def test_sl_comment_losing_is_stop_loss(self):
        self.assertEqual(
            derive_exit_reason(comment="[sl 1990.00]", exit_price=1990.0,
                               open_price=2000.0, is_buy=True, sl=1990.0,
                               tp=2030.0, net_pnl=-104.0),
            ExitReason.STOP_LOSS)

    def test_sl_comment_in_profit_is_trailing(self):
        self.assertEqual(
            derive_exit_reason(comment="[sl 2010.00]", exit_price=2010.0,
                               open_price=2000.0, is_buy=True, sl=2010.0,
                               tp=2030.0, net_pnl=95.0),
            ExitReason.TRAILING_STOP)

    def test_sl_at_entry_is_breakeven(self):
        self.assertEqual(
            derive_exit_reason(comment="[sl 2000.00]", exit_price=2000.0,
                               open_price=2000.0, is_buy=True, sl=2000.0,
                               tp=2030.0, net_pnl=-0.7),
            ExitReason.BREAKEVEN)

    def test_tp_comment_is_take_profit(self):
        self.assertEqual(
            derive_exit_reason(comment="[tp 2030.00]", exit_price=2030.0,
                               open_price=2000.0, is_buy=True, sl=1990.0,
                               tp=2030.0, net_pnl=290.0),
            ExitReason.TAKE_PROFIT)

    def test_partial_comment_is_partial_tp(self):
        self.assertEqual(
            derive_exit_reason(comment="HermesPartial", exit_price=2010.0,
                               open_price=2000.0, is_buy=True, sl=1990.0,
                               tp=2030.0, net_pnl=49.0),
            ExitReason.PARTIAL_TP)

    def test_geometry_only_without_comment(self):
        """کامنت خالی ولی قیمت روی TP/SL → همان‌جا استنتاج می‌شود."""
        self.assertEqual(
            derive_exit_reason(comment="", exit_price=2030.10, open_price=2000.0,
                               is_buy=True, sl=1990.0, tp=2030.0, net_pnl=290.0),
            ExitReason.TAKE_PROFIT)
        self.assertEqual(
            derive_exit_reason(comment="", exit_price=1989.90, open_price=2000.0,
                               is_buy=True, sl=1990.0, tp=2030.0, net_pnl=-104.0),
            ExitReason.STOP_LOSS)

    def test_sell_side_geometry(self):
        self.assertEqual(
            derive_exit_reason(comment="", exit_price=1970.0, open_price=2000.0,
                               is_buy=False, sl=2010.0, tp=1970.0, net_pnl=280.0),
            ExitReason.TAKE_PROFIT)
        self.assertEqual(
            derive_exit_reason(comment="", exit_price=2010.0, open_price=2000.0,
                               is_buy=False, sl=2010.0, tp=1970.0, net_pnl=-104.0),
            ExitReason.STOP_LOSS)

    def test_manual_only_as_last_resort(self):
        self.assertEqual(
            derive_exit_reason(comment="Hermes", exit_price=2005.0,
                               open_price=2000.0, is_buy=True, sl=1990.0,
                               tp=2030.0, net_pnl=45.0),
            ExitReason.MANUAL)


# ── A3: زمان‌ها به UTC ─────────────────────────────────────────────────────
class TestA3OpenedAtUtc(unittest.TestCase):
    def test_offset_table_by_season(self):
        # تا ۲۰۲۶-۱۱-۰۱ ساعت سرور UTC+3 و بعد از آن UTC+2 است
        summer = datetime(2026, 7, 15, tzinfo=timezone.utc).timestamp()
        winter = datetime(2026, 12, 15, tzinfo=timezone.utc).timestamp()
        self.assertEqual(offset_for_broker_ts(summer), 3 * 3600)
        self.assertEqual(offset_for_broker_ts(winter), 2 * 3600)

    def test_broker_to_utc_shifts_back(self):
        ts = 1796000000.0
        converted = broker_to_utc(ts)
        self.assertLess(converted, ts)
        self.assertIn(ts - converted, (2 * 3600, 3 * 3600))

    def test_zero_ts_stays_zero(self):
        self.assertEqual(broker_to_utc(0), 0.0)

    def test_measure_offset_from_known_pair(self):
        now = 1796002000.0
        self.assertEqual(measure_broker_offset(now, now - 3 * 3600), 3 * 3600)
        self.assertEqual(measure_broker_offset(now, now - 7200), 7200)
        # اختلاف بی‌ربط → None (جدول تصمیم می‌گیرد)
        self.assertIsNone(measure_broker_offset(now, now - 19800))

    def test_journal_row_times_are_utc_and_positive_duration(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        led = make_ledger(tmp.name)
        self.addCleanup(led.close)
        daemon = make_daemon(led, partial_close_deals())
        HermesDaemon._reconcile_broker_closed_positions(daemon, [TICKET])
        row = led._con.execute(
            "SELECT opened_at, closed_at FROM trades WHERE ticket = ?",
            (TICKET,)).fetchone()
        self.assertIsNotNone(row)
        self.assertLess(row["opened_at"], row["closed_at"])
        self.assertGreater(row["closed_at"] - row["opened_at"], 0)
        # opened_at همان زمان باز شدن دیل ورود است، منهای آفست بروکر
        expected_open = OPEN_BROKER_TS - BROKER_OFFSET
        self.assertAlmostEqual(row["opened_at"], expected_open, delta=4 * 3600)

    def test_position_facts_opened_at_utc(self):
        facts = position_facts(partial_close_deals(), TICKET)
        self.assertAlmostEqual(
            facts.opened_at_utc(BROKER_OFFSET), OPEN_BROKER_TS - BROKER_OFFSET, places=1)
        self.assertAlmostEqual(
            facts.closed_at_utc(BROKER_OFFSET), OPEN_BROKER_TS + 1200 - BROKER_OFFSET,
            places=1)
        self.assertGreater(facts.closed_at_utc(BROKER_OFFSET),
                           facts.opened_at_utc(BROKER_OFFSET))


# ── A4: ردیف‌های source='history' هرگز شمرده نشوند ────────────────────────
class TestA4HistoryRowsExcluded(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.led = make_ledger(self._tmp.name)

    def tearDown(self):
        self.led.close()
        self._tmp.cleanup()

    def test_is_valid_column_is_added_and_detected(self):
        con = self.led._con
        self.assertFalse(has_validity_column(con))
        self.assertTrue(ensure_validity_column(con))
        self.assertTrue(has_validity_column(con))
        # دوباره: idempotent
        self.assertFalse(ensure_validity_column(con))

    def test_history_rows_are_excluded_from_valid_totals(self):
        con = self.led._con
        ensure_validity_column(con)
        save_trade_minimal(self.led, trade_id="trade-1", ticket=1, pnl=100.0)
        save_trade_minimal(self.led, trade_id="trade-2", ticket=2, pnl=-40.0)
        save_trade_minimal(self.led, trade_id="hist-1", ticket=3, pnl=70.84,
                           source="history")
        save_trade_minimal(self.led, trade_id="hist-2", ticket=4, pnl=-102.88,
                           source="history")
        con.execute("UPDATE trades SET source = 'history' WHERE trade_id LIKE 'hist-%'")
        con.commit()

        # علامت‌گذاری ردیف‌های تاریخچه (همان کاری که اسکریپت ترمیم می‌کند)
        con.execute(
            "UPDATE trades SET is_valid = 0, notes = ? WHERE source = 'history'",
            (NOTE_HISTORY_BACKFILL,))
        con.commit()

        valid_sql = valid_filter_sql(con)
        total_all = con.execute("SELECT sum(pnl) FROM trades").fetchone()[0]
        total_valid = con.execute(
            f"SELECT sum(pnl) FROM trades WHERE 1=1{valid_sql}").fetchone()[0]
        count_valid = con.execute(
            f"SELECT count(*) FROM trades WHERE 1=1{valid_sql}").fetchone()[0]
        self.assertAlmostEqual(total_all, 100.0 - 40.0 + 70.84 - 102.88, places=2)
        self.assertAlmostEqual(total_valid, 60.0, places=2)
        self.assertEqual(count_valid, 2)

    def test_invalidate_row_is_idempotent(self):
        con = self.led._con
        ensure_validity_column(con)
        save_trade_minimal(self.led, trade_id="trade-9", ticket=9, pnl=5.0)
        self.assertEqual(invalidate_row(con, "trade-9", NOTE_UNVERIFIED), 1)
        self.assertEqual(
            con.execute("SELECT is_valid FROM trades WHERE trade_id='trade-9'").fetchone()[0], 0)
        # بار دوم: ردیفی برای تغییر نیست
        self.assertEqual(invalidate_row(con, "trade-9", NOTE_UNVERIFIED), 0)
        self.assertEqual(invalidate_row(con, "trade-404", NOTE_UNVERIFIED), 0)

    def test_history_rows_excluded_by_reconcile_job(self):
        """اسکریپت تطبیق فقط ردیف‌های معتبر را در sum(pnl) می‌آورد."""
        spec = importlib.util.spec_from_file_location(
            "journal_reconcile", ROOT / "scripts" / "journal_reconcile.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        con = self.led._con
        ensure_validity_column(con)
        day = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc).timestamp()
        save_trade_minimal(self.led, trade_id="trade-50", ticket=50, pnl=42.0,
                           opened_at=day - 3600, closed_at=day)
        save_trade_minimal(self.led, trade_id="hist-50", ticket=51, pnl=999.0,
                           source="history", opened_at=day - 3600, closed_at=day)
        con.commit()
        invalidate_row(con, "hist-50", NOTE_HISTORY_BACKFILL)

        start = datetime(2026, 11, 10, tzinfo=timezone.utc).timestamp()
        pnl, n = mod.journal_pnl_for_day(con, start, start + 86400)
        self.assertEqual(n, 1)
        self.assertAlmostEqual(pnl, 42.0, places=2)

        # بدون ستون is_valid هم باید source='history' حذف شود
        con.execute("ALTER TABLE trades DROP COLUMN is_valid")
        con.commit()
        self.assertFalse(has_validity_column(con))
        pnl2, n2 = mod.journal_pnl_for_day(con, start, start + 86400)
        self.assertEqual(n2, 1)
        self.assertAlmostEqual(pnl2, 42.0, places=2)


# ── A9: مقدار اندازه‌گیری‌نشده NULL است، نه صفر ─────────────────────────────
class TestA9NullNotZero(unittest.TestCase):
    def test_r_multiple_unknown_is_none(self):
        self.assertIsNone(r_multiple_from_prices(
            entry_price=2000.0, exit_price=2010.0, initial_sl=0.0, is_buy=True))
        self.assertIsNone(r_multiple_from_prices(
            entry_price=2000.0, exit_price=2010.0, initial_sl=2000.0, is_buy=True))
        # استاپ سمت اشتباه → ریسک تعریف‌نشده
        self.assertIsNone(r_multiple_from_prices(
            entry_price=2000.0, exit_price=2010.0, initial_sl=2050.0, is_buy=True))

    def test_r_multiple_known(self):
        self.assertAlmostEqual(r_multiple_from_prices(
            entry_price=2000.0, exit_price=2020.0, initial_sl=1990.0, is_buy=True), 2.0)
        self.assertAlmostEqual(r_multiple_from_prices(
            entry_price=2000.0, exit_price=1980.0, initial_sl=2010.0, is_buy=False), 2.0)

    def test_unknown_r_is_stored_as_null_not_zero(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        led = make_ledger(tmp.name)
        self.addCleanup(led.close)
        # هیچ استاپ اولیه‌ای ثبت نشده → R نامعلوم
        daemon = make_daemon(led, partial_close_deals())
        daemon.exits._initial_sl.clear()
        HermesDaemon._reconcile_broker_closed_positions(daemon, [TICKET])
        row = led._con.execute(
            "SELECT r_multiple FROM trades WHERE ticket = ?", (TICKET,)).fetchone()
        self.assertIsNotNone(row)
        self.assertIsNone(row["r_multiple"], "R نامعلوم باید NULL باشد نه 0")

    def test_notes_mark_simulated_rows(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        led = make_ledger(tmp.name)
        self.addCleanup(led.close)
        daemon = make_daemon(led, [], dry_run=True)   # شبیه‌ساز: دیل بروکر ندارد
        with patch("entry.hermes._journal_pending_record"):
            HermesDaemon._reconcile_broker_closed_positions(daemon, [TICKET])
        row = led._con.execute(
            "SELECT notes, pnl FROM trades WHERE ticket = ?", (TICKET,)).fetchone()
        self.assertIsNotNone(row)
        self.assertIn("sim", row["notes"].lower())
        # در شبیه‌سازی pnl از net_profit پوزیشن می‌آید: -25.0 + 0 - 0.70 کمسیون
        self.assertAlmostEqual(row["pnl"], -25.70, places=2)


if __name__ == "__main__":
    unittest.main()
