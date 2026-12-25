"""entry/journal.py — «ژورنال صادق» (FIX_BACKLOG مرحله ۱: A1/A2/A3/A4/A9)

چرا این ماژول جدا است: منطق ثبت ژورنال باید در سه جا یکسان باشد —
دیمن زنده (`entry/hermes.py`)، اسکریپت ترمیم (`scripts/journal_repair_20261225.py`)
و اسکریپت تطبیق روزانه (`scripts/journal_reconcile.py`).
`core/*` قفل است، پس منطق مشترک اینجا و در `entry/` قرار می‌گیرد.

قواعد ثابت این ماژول:
  A1 — منبع حقیقتِ pnl، دیل‌های واقعی بروکر است (profit + swap + commission)
       جمع‌شده روی همه‌ی دیل‌های خروج یک `position_id`، نه `pos.net_profit`
       و نه حجم کهنه‌ی `old_pos.volume`. پنجره‌ی جستجوی دیل ۱ روز نیست.
  A1 — یک پوزیشن = یک ردیف. کلید یکتایی `ticket`+`position_id`؛ ردیف‌های
       قدیمی `trade-<ticket>-part` بعد از نوشتن ردیف اصلی حذف می‌شوند.
  A2 — علت خروج از `deal.comment` و فاصله‌ی قیمت خروج تا SL/TP استنتاج می‌شود،
       نه پیش‌فرض `MANUAL`.
  A3 — ساعت بروکر (UTC+2 در زمستان / UTC+3 در تابستان) در نقطه‌ی نوشتن به UTC
       تبدیل می‌شود تا `opened_at` هرگز از `closed_at` بزرگ‌تر نشود.
  A4 — ردیف‌های `source='history'` (بک‌فیلدِ آشغال) با `is_valid=0` علامت
       می‌خورند و در هیچ تجمیعی شمرده نمی‌شوند.
  A9 — «اندازه‌گیری‌نشده» = `None`، نه صفر. `r_multiple` ناشناخته NULL می‌شود.

این ماژول هیچ I/O شبکه‌ای ندارد و هیچ تصمیم معاملاتی نمی‌گیرد؛ فقط ثبت است.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from core.entities import ExitReason, SetupGrade, Side, Trade

# ── ثابت‌ها ────────────────────────────────────────────────────────────────
#: A1 — پنجره‌ی جستجوی دیل‌های بروکر. مقدار قبلی ۱ روز بود و پوزیشن‌های
#: چندروزه (یا بسته‌شده پس از تعطیلی بازار) از پنجره بیرون می‌افتادند.
DEAL_WINDOW_DAYS = 14

#: تلورانس «نزدیک SL/TP» برای استنتاج علت خروج از هندسه‌ی قیمت (XAUUSD).
PRICE_TOLERANCE = 0.25

#: آفست‌های مجاز ساعت بروکر که به عنوان «اندازه‌گیری معتبر» پذیرفته می‌شوند.
_VALID_OFFSETS = (3600, 2 * 3600, 3 * 3600, 4 * 3600)

#: A3 — ساعت سرور CapitalXtend تابستان UTC+3 و از ۲۰۲۶-۱۱-۰۱ به بعد UTC+2 است
#: (اندازه‌گیری‌شده روی ۲۳۷ ردیف ژورنال در برابر دیل‌های واقعی بروکر).
#: فقط وقتی به کار می‌آید که آفست را نتوان از خود دیل‌ها اندازه گرفت.
_OFFSET_EPOCHS: tuple[tuple[float, int], ...] = (
    (datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp(), 3 * 3600),
)
DEFAULT_BROKER_OFFSET_S = 2 * 3600

#: نشانه‌گذاری متنی ردیف‌های نامعتبر (A4) در ستون `notes`.
NOTE_HISTORY_BACKFILL = "invalid:source=history backfill (junk row, A4)"
NOTE_UNVERIFIED = "invalid:no broker deal for this ticket (A4/A8)"
NOTE_REPAIRED = "repaired:pnl from broker deals"
NOTE_DRY_RUN = "sim:no broker deal (dry_run)"

#: منبع ردیف‌های بک‌فیل‌شده از دیل‌های بروکر (A5/A6 — پوزیشنی که دیمن ندیده است).
#: `source` در ژورنال معمولاً نام استراتژی/پلن است؛ این مقدار نشان می‌دهد ردیف
#: از دیل بروکر ساخته شده و نه از مسیر زنده‌ی معامله.
SOURCE_BACKFILL = "backfill"
NOTE_BACKFILL = "backfilled:from broker deals (position never tracked by daemon)"
NOTE_UNTRACKED = "backfilled:from broker deals (untracked close reconciled)"

#: ستون‌هایی که ردیف ژورنال را می‌سازند (ترتیبش با core/db.py:save_trade یکی است).
TRADE_COLUMNS = (
    "trade_id", "plan_id", "ticket", "symbol", "side", "volume", "entry_price",
    "exit_price", "sl", "tp", "pnl", "exit_reason", "closed_at", "opened_at",
    "grade", "source", "r_multiple", "notes",
)


# ── کمک‌های عددی ───────────────────────────────────────────────────────────
def _f(value: Any, default: float = 0.0) -> float:
    """float مقاوم؛ هر چیز غیرعددی → default (هرگز استثنا در مسیر ثبت)."""
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def deal_net(deal: dict) -> float:
    """سود خالص یک دیل: profit + swap + commission (همان تعریف b210)."""
    return _f(deal.get("profit")) + _f(deal.get("swap")) + _f(deal.get("commission"))


def deal_position_id(deal: dict) -> Optional[int]:
    """شناسه‌ی پوزیشن یک دیل. `position_id` مرجع است؛ order/ticket جایگزین."""
    for key in ("position_id", "position", "order", "ticket"):
        v = deal.get(key)
        if v not in (None, "", 0):
            try:
                return int(v)
            except (TypeError, ValueError):
                continue
    return None


def is_exit_deal(deal: dict) -> bool:
    """دیل خروج؟ (entry=1 یا 3؛ ورودی entry=0 است)."""
    try:
        return int(deal.get("entry", 1)) in (1, 3)
    except (TypeError, ValueError):
        return True


def is_partial_comment(comment: str) -> bool:
    """دیل مربوط به بستن پله‌ای؟ (بریج: `HermesPartial` / `Hermes partial 50%`)."""
    return "partial" in (comment or "").lower()


# ── ساعت بروکر (A3) ────────────────────────────────────────────────────────
def measure_broker_offset(reference_utc: float, broker_ts: float) -> Optional[int]:
    """آفست ساعت بروکر را از یک جفت (زمان UTC معلوم، زمان دیل بروکر) اندازه می‌گیرد.

    فقط آفست‌های ساعت‌کامل ۱ تا ۴ ساعت پذیرفته می‌شوند؛ در غیر این صورت None
    تا جدول تاریخی تصمیم بگیرد. (اگر تأخیر تشخیص بستن بیش از نیم‌ساعت باشد،
    اندازه‌گیری معتبر نیست.)
    """
    if not reference_utc or not broker_ts:
        return None
    raw = _f(reference_utc) - _f(broker_ts)
    if raw <= 0:
        return None
    hours = round(raw / 3600.0)
    offset = int(hours * 3600)
    return offset if offset in _VALID_OFFSETS else None


def offset_for_broker_ts(broker_ts: float, measured: Optional[int] = None) -> int:
    """آفست تبدیل ساعت بروکر به UTC. اول اندازه‌گیری واقعی، بعد جدول تاریخی."""
    if measured in _VALID_OFFSETS:
        return int(measured)
    ts = _f(broker_ts)
    for switch_ts, off in _OFFSET_EPOCHS:
        if ts and ts < switch_ts:
            return off
    return DEFAULT_BROKER_OFFSET_S


def broker_to_utc(broker_ts: float, offset_s: Optional[int] = None) -> float:
    """تبدیل زمان دیل/پوزیشن بروکر به UTC. (A3: نقطه‌ی تبدیل، همین‌جا است.)"""
    ts = _f(broker_ts)
    if ts <= 0:
        return 0.0
    return round(ts - float(offset_for_broker_ts(ts, offset_s)), 3)


# ── تجمیع دیل‌های یک پوزیشن (A1) ───────────────────────────────────────────
@dataclass
class PositionFacts:
    """حقیقتِ بروکری یک پوزیشن: مجموع دیل‌های خروج آن."""

    position_id: int
    net_pnl: float
    closed_volume: float
    exit_price: float
    last_exit_ts: float            # ساعت بروکر (تبدیل‌نشده)
    first_open_ts: float           # ساعت بروکر (تبدیل‌نشده) یا 0
    entry_price: float
    last_exit_comment: str
    exit_deal_count: int
    had_partial: bool

    def opened_at_utc(self, measured_offset: Optional[int] = None) -> Optional[float]:
        if self.first_open_ts <= 0:
            return None
        return broker_to_utc(self.first_open_ts, measured_offset)

    def closed_at_utc(self, measured_offset: Optional[int] = None) -> float:
        return broker_to_utc(self.last_exit_ts, measured_offset)


def deals_for_position(deals: Iterable[dict], position_id: int) -> list[dict]:
    """همه‌ی دیل‌های یک پوزیشن (ورود و خروج)، مرتب بر اساس زمان."""
    out = [d for d in (deals or []) if deal_position_id(d) == int(position_id)]
    return sorted(out, key=lambda d: _f(d.get("time")))


def position_facts(deals: Iterable[dict], position_id: int) -> Optional[PositionFacts]:
    """خلاصه‌ی بروکری یک پوزیشن از دیل‌هایش. بدون دیل خروج → None (نامعلوم).

    A1: pnl = جمع خالص همه‌ی دیل‌های خروج (پله‌ای + نهایی)، نه سود انباشته‌ی
    کل پوزیشن و نه حجم کهنه. حجم = جمع حجم دیل‌های خروج.
    """
    ds = deals_for_position(deals, position_id)
    exits = [d for d in ds if is_exit_deal(d)]
    if not exits:
        return None
    entries = [d for d in ds if not is_exit_deal(d)]
    last_exit = max(exits, key=lambda d: _f(d.get("time")))
    entry_first = min(entries, key=lambda d: _f(d.get("time"))) if entries else None
    return PositionFacts(
        position_id=int(position_id),
        net_pnl=round(sum(deal_net(d) for d in exits), 2),
        closed_volume=round(sum(_f(d.get("volume")) for d in exits), 2),
        exit_price=_f(last_exit.get("price")),
        last_exit_ts=_f(last_exit.get("time")),
        first_open_ts=_f(entry_first.get("time")) if entry_first else 0.0,
        entry_price=_f(entry_first.get("price")) if entry_first else 0.0,
        last_exit_comment=str(last_exit.get("comment") or ""),
        exit_deal_count=len(exits),
        had_partial=any(is_partial_comment(str(d.get("comment") or "")) for d in exits),
    )


# ── علت خروج (A2) ──────────────────────────────────────────────────────────
def derive_exit_reason(
    *,
    comment: str = "",
    exit_price: float = 0.0,
    open_price: float = 0.0,
    is_buy: bool = True,
    sl: float = 0.0,
    tp: float = 0.0,
    net_pnl: float = 0.0,
    tolerance: float = PRICE_TOLERANCE,
) -> ExitReason:
    """استنتاج علت واقعی خروج از کامنت دیل + فاصله‌ی قیمت تا SL/TP.

    برچسب `MANUAL` فقط آخرین گزینه است (وقتی هیچ شاهدی برای SL/TP/پله‌ای
    وجود ندارد) — نه پیش‌فرضِ همه‌ی ردیف‌ها.
    """
    c = (comment or "").lower()
    exit_price = _f(exit_price)
    open_price = _f(open_price)
    sl = _f(sl)
    tp = _f(tp)

    if is_partial_comment(c):
        return ExitReason.PARTIAL_TP

    near_tp = tp > 0 and (
        (is_buy and exit_price >= tp - tolerance)
        or (not is_buy and exit_price <= tp + tolerance)
    )
    near_sl = sl > 0 and (
        (is_buy and exit_price <= sl + tolerance)
        or (not is_buy and exit_price >= sl - tolerance)
    )

    if "[tp" in c or near_tp:
        return ExitReason.TAKE_PROFIT

    if "[sl" in c or near_sl:
        # استاپ خورده: تفکیک بر اساس نتیجه‌ی واقعی پوزیشن.
        if abs(exit_price - open_price) <= tolerance or abs(net_pnl) < 0.01:
            return ExitReason.BREAKEVEN
        if net_pnl > 0.0:
            return ExitReason.TRAILING_STOP
        return ExitReason.STOP_LOSS

    return ExitReason.MANUAL


def r_multiple_from_prices(
    *, entry_price: float, exit_price: float, initial_sl: float, is_buy: bool
) -> Optional[float]:
    """R بر مبنای استاپ اولیه (قرارداد موجود سیستم). ریسک نامعلوم → None (A9)."""
    entry_price = _f(entry_price)
    exit_price = _f(exit_price)
    initial_sl = _f(initial_sl)
    if entry_price <= 0 or exit_price <= 0 or initial_sl <= 0:
        return None
    risk = (entry_price - initial_sl) if is_buy else (initial_sl - entry_price)
    if risk <= 0:
        return None
    move = (exit_price - entry_price) if is_buy else (entry_price - exit_price)
    return round(move / risk, 3)


# ── نوشتن ردیف ژورنال: یک پوزیشن = یک ردیف (A1) ───────────────────────────
def journal_trade_id(ticket: int) -> str:
    """کلید یکتای ردیف ژورنال برای یک پوزیشن."""
    return f"trade-{int(ticket)}"


def write_journal_row(
    con,
    trade,
    *,
    position_id: Optional[int] = None,
    is_valid: Optional[int] = None,
    commit: bool = True,
) -> str:
    """UPSERT یک ردیف ژورنال برای یک پوزیشن و حذف ردیف‌های `-part` قدیمی.

    برخلاف `core/db.py:save_trade` (که ON CONFLICT DO NOTHING دارد و همین باعث
    ماندگاری ردیف‌های تکراری می‌شد) اینجا ردیف موجود به‌روزرسانی می‌شود. نتیجه:
    برای هر `ticket`/`position_id` دقیقاً یک ردیف.

    `is_valid` فقط وقتی نوشته می‌شود که ستونش وجود داشته باشد (اسکیمای قدیمی
    نباید بشکند).
    """
    ticket = int(getattr(trade, "ticket"))
    cols = list(TRADE_COLUMNS)
    vals: list[Any] = [
        trade.trade_id, trade.plan_id, ticket, trade.symbol,
        trade.side.value if hasattr(trade.side, "value") else trade.side,
        trade.volume, trade.entry_price, trade.exit_price, trade.sl, trade.tp,
        trade.pnl, trade.exit_reason.value if hasattr(trade.exit_reason, "value") else trade.exit_reason,
        trade.closed_at, trade.opened_at,
        trade.grade.value if hasattr(trade.grade, "value") else trade.grade,
        trade.source, trade.r_multiple, getattr(trade, "notes", "") or "",
    ]

    if is_valid is not None and has_validity_column(con):
        cols.append("is_valid")
        vals.append(int(is_valid))

    placeholders = ",".join("?" for _ in cols)
    updates = ",".join(f"{c}=excluded.{c}" for c in cols if c != "trade_id")
    con.execute(
        f"INSERT INTO trades ({','.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT(trade_id) DO UPDATE SET {updates}",
        vals,
    )

    # A1 — پاک‌سازی ردیف‌های تکراری همان پوزیشن (پله‌ای‌های قدیمی).
    con.execute(
        "DELETE FROM trades WHERE ticket = ? AND trade_id != ? AND trade_id LIKE '%-part'",
        (ticket, trade.trade_id),
    )
    if commit:
        con.commit()
    return trade.trade_id


def table_columns(con, table: str = "trades") -> set[str]:
    """نام ستون‌های یک جدول (برای سازگاری با اسکیمای قدیمی)."""
    try:
        return {r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
    except Exception:
        return set()


def has_validity_column(con) -> bool:
    """آیا ستون `is_valid` (A4) در جدول trades هست؟"""
    return "is_valid" in table_columns(con)


def ensure_validity_column(con) -> bool:
    """افزودن ستون `is_valid` (A4). idempotent — اگر بود کاری نمی‌کند."""
    if has_validity_column(con):
        return False
    con.execute("ALTER TABLE trades ADD COLUMN is_valid INTEGER NOT NULL DEFAULT 1")
    con.commit()
    return True


def valid_filter_sql(con, alias: str = "") -> str:
    """قطعه‌ی WHERE برای حذف ردیف‌های نامعتبر (A4): `AND is_valid = 1`.

    اگر ستون نباشد رشته‌ی خالی برمی‌گرداند تا کوئری روی اسکیمای قدیمی نشکند.
    """
    if not has_validity_column(con):
        return ""
    p = f"{alias}." if alias else ""
    return f" AND {p}is_valid = 1"


def invalidate_row(con, trade_id: str, note: str, *, commit: bool = True) -> int:
    """علامت‌گذاری یک ردیف به عنوان نامعتبر (A4) با ثبت دلیل در `notes`.

    idempotent: اگر ردیف از قبل نامعتبر و با همان یادداشت باشد، هیچ تغییری
    نمی‌دهد و ۰ برمی‌گرداند.
    """
    ensure_validity_column(con)
    cur = con.execute(
        "UPDATE trades SET is_valid = 0, notes = ? "
        "WHERE trade_id = ? AND (is_valid != 0 OR coalesce(notes, '') != ?)",
        (note, trade_id, note),
    )
    if commit:
        con.commit()
    return cur.rowcount


# ── ثبت رخدادهای «ردیف نوشته نشد» (A8) ─────────────────────────────────────
OPS_DIR = Path(__file__).resolve().parent.parent / "data" / "ops"
PENDING_JOURNAL_LOG = OPS_DIR / "journal_pending.jsonl"


def record_pending_journal(ticket: int, reason: str, extra: Optional[dict] = None) -> None:
    """ثبت این‌که برای یک پوزیشن بسته‌شده ردیف ژورنال نوشته نشد (دیل واقعی نبود).

    A8: به‌جای عدد ساختگی، شکاف را قابل‌مشاهده می‌کنیم. این تابع هرگز استثنا
    پرتاب نمی‌کند — مسیر معاملاتی نباید به‌خاطر ژورنال بخوابد.
    """
    try:
        OPS_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "ts": datetime.now(timezone.utc).timestamp(),
            "iso": datetime.now(timezone.utc).isoformat(),
            "ticket": int(ticket),
            "reason": reason,
        }
        if extra:
            payload.update(extra)
        with PENDING_JOURNAL_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ── بازسازی ردیف ژورنال از دیل‌های بروکر (A5/A6) ────────────────────────────
#: بریج سطح استاپ/تارگتِ لحظه‌ی بستن را در کامنت دیل خروج می‌نویسد:
#: «[sl 4420.08]» یا «[tp 4473.24]». برای پوزیشنی که در حافظه‌ی دیمن نیست
#: (بسته‌شده در زمان خاموشی/ری‌استارت) این تنها شاهد بروکری سطح‌ها است.
_SL_TP_RE = re.compile(r"\[(sl|tp)\s+([0-9]+(?:\.[0-9]+)?)\]")

#: نشان (watermark) مختصاتِ زمانیِ بروکر برای تطبیق پوزیشن‌های بسته‌شده‌ی
#: ردیاب‌نشده. کنار بقیه‌ی state های ops در data/ops/ می‌نشیند.
UNTRACKED_WATERMARK_PATH = OPS_DIR / "journal_untracked_watermark.json"

#: هم‌پوشانی ایمن هنگام خواندن نشان؛ اگر مرزی از دست برود، تطبیق بعدی
#: دوباره همان پوزیشن‌ها را می‌بیند و dedup روی ticket جلوی ردیف دوم را می‌گیرد.
UNTRACKED_OVERLAP_S = 600.0


def sl_tp_from_comment(comment: str) -> tuple[float, float]:
    """استخراج SL/TP از کامنت دیل خروج بروکر. نبودِ نشانه → 0.0 (نامعلوم، نه حدس)."""
    sl = tp = 0.0
    for tag, val in _SL_TP_RE.findall((comment or "").lower()):
        if tag == "sl":
            sl = float(val)
        else:
            tp = float(val)
    return sl, tp


def _row_at(row: Any, idx: int) -> Any:
    """خواندن ستون i-ام از ردیف sqlite3.Row یا tuple."""
    if row is None:
        return None
    try:
        return row[idx]
    except Exception:
        return None


def plan_meta_for_position(con, ticket: int, entry_comment: str = "") -> dict:
    """متادیتای پلن یک تیکت: اول `orders.ticket`، بعد `plan_id` در کامنت ورود.

    خروجی همیشه dict است (مقادیر نامعلوم صفر/خالی، نه استثنا): مسیر ثبت ژورنال
    نباید به‌خاطر متادیتای ناقص بخوابد.
    """
    meta: dict = {"plan_id": "", "grade": None, "source": None,
                  "stop_loss": 0.0, "take_profit": 0.0}
    row = None
    try:
        row = con.execute(
            "SELECT p.plan_id, p.grade, p.source, p.stop_loss, p.take_profit "
            "FROM orders o JOIN plans p ON p.plan_id = o.plan_id "
            "WHERE o.ticket = ? ORDER BY o.created_at DESC LIMIT 1",
            (int(ticket),),
        ).fetchone()
    except Exception:
        row = None
    if row is None:
        comment = (entry_comment or "").strip()
        plan_id = comment[4:] if comment.startswith("hms-") else ""
        if not plan_id:
            return meta
        try:
            row = con.execute(
                "SELECT plan_id, grade, source, stop_loss, take_profit "
                "FROM plans WHERE plan_id = ?", (plan_id,),
            ).fetchone()
        except Exception:
            row = None
    if row is None:
        return meta
    meta["plan_id"] = str(_row_at(row, 0) or "")
    meta["grade"] = _row_at(row, 1)
    meta["source"] = _row_at(row, 2)
    meta["stop_loss"] = _f(_row_at(row, 3))
    meta["take_profit"] = _f(_row_at(row, 4))
    return meta


def journal_row_from_deals(
    con,
    ticket: int,
    deals: Iterable[dict],
    *,
    source: str = SOURCE_BACKFILL,
    notes: Optional[str] = None,
    grade_default: SetupGrade = SetupGrade.C,
    now_ts: Optional[float] = None,
) -> Optional[Trade]:
    """ساخت ردیف ژورنال یک پوزیشنِ بسته‌شده فقط از دیل‌های واقعی بروکر.

    همین یک تابع، مسیر مشترکِ بک‌فیل و تطبیق پوزیشن‌های ردیاب‌نشده است — همان
    قواعد مسیر زنده (`entry/hermes.py:_reconcile_broker_closed_positions`):
      A1 pnl/volume از جمع دیل‌های خروج، A2 علت خروج از کامنت+هندسه‌ی قیمت،
      A3 زمان‌ها به UTC، A9 ریسک نامعلوم ⇒ `r_multiple = None` (نه صفر).
    بدون دیل خروج ⇒ None (هیچ عدد ساختگی ساخته نمی‌شود — A8).
    """
    deals = list(deals or [])
    facts = position_facts(deals, ticket)
    if facts is None:
        return None

    ds = deals_for_position(deals, ticket)
    entries = [d for d in ds if not is_exit_deal(d)]
    first_deal = ds[0] if ds else {}
    first_entry = entries[0] if entries else {}
    now = _f(now_ts if now_ts is not None else time.time())
    # A3: آفست بروکر اگر از فاصله‌ی «تشخیص بستن» قابل اندازه‌گیری بود، وگرنه جدول تاریخی.
    measured = measure_broker_offset(now, facts.last_exit_ts)

    closed_at = facts.closed_at_utc(measured)
    opened_at = facts.opened_at_utc(measured)
    if not opened_at:
        # دیل ورود بیرون از پنجره‌ی دیل‌ها: قدیمی‌ترین دیل موجود، وگرنه لحظه‌ی خروج.
        opened_at = broker_to_utc(_f(first_deal.get("time")), measured) if first_deal else 0.0
    if not opened_at or opened_at > closed_at:
        opened_at = closed_at  # A3: opened_at هرگز از closed_at بزرگ‌تر نباشد

    side_str = str((first_entry or first_deal).get("type") or "BUY").upper()
    side = Side.SELL if side_str.startswith("S") else Side.BUY
    is_buy = side is Side.BUY
    symbol = str((first_entry or first_deal).get("symbol") or "")
    entry_price = facts.entry_price or _f((first_entry or first_deal).get("price"))
    exit_price = facts.exit_price or entry_price
    sl, tp = sl_tp_from_comment(facts.last_exit_comment)

    reason = derive_exit_reason(
        comment=facts.last_exit_comment, exit_price=exit_price,
        open_price=entry_price, is_buy=is_buy, sl=sl, tp=tp,
        net_pnl=facts.net_pnl,
    )

    meta = plan_meta_for_position(
        con, ticket, str((first_entry or first_deal).get("comment") or ""))
    # A9: R فقط با ریسک معلوم. استاپ اولیه = پلن، وگرنه استاپِ سمت ضرر در کامنت
    # دیل (همان شرطی که مسیر زنده اعمال می‌کند). ریسک نامعلوم ⇒ None.
    initial_sl = _f(meta["stop_loss"])
    if initial_sl <= 0 and sl > 0:
        if (is_buy and sl < entry_price) or (not is_buy and sl > entry_price):
            initial_sl = sl
    r_mult = r_multiple_from_prices(
        entry_price=entry_price, exit_price=exit_price,
        initial_sl=initial_sl, is_buy=is_buy,
    )

    grade = grade_default
    if meta["grade"]:
        try:
            grade = SetupGrade(str(meta["grade"]))
        except ValueError:
            grade = grade_default

    note = notes if notes is not None else NOTE_BACKFILL
    if meta["source"]:
        note = f"{note};plan_source={meta['source']}"

    plan_id = meta["plan_id"] or str((first_entry or first_deal).get("comment") or "")
    return Trade(
        trade_id=journal_trade_id(ticket),
        plan_id=plan_id,
        ticket=int(ticket),
        symbol=symbol,
        side=side,
        volume=facts.closed_volume or 0.0,
        entry_price=entry_price,
        exit_price=exit_price,
        sl=sl,
        tp=tp,
        pnl=facts.net_pnl,
        exit_reason=reason,
        opened_at=opened_at,
        closed_at=closed_at,
        grade=grade,
        source=source,
        r_multiple=r_mult,   # A9: None یعنی «اندازه‌گیری‌نشده»
        notes=note,
    )


def _deals_by_position(deals: Iterable[dict]) -> dict[int, list[dict]]:
    """گروه‌بندی دیل‌ها بر اساس position_id."""
    out: dict[int, list[dict]] = {}
    for d in deals or []:
        pid = deal_position_id(d)
        if pid:
            out.setdefault(pid, []).append(d)
    return out


def journaled_tickets(con) -> set[int]:
    """تیکت‌هایی که ردیف ژورنال «کامل» دارند (نه فقط ردیف پله‌ای `-part`).

    اگر برای یک تیکت فقط ردیف `-part` مانده باشد، یعنی بسته‌شدن نهایی هرگز ثبت
    نشده و پوزیشن در عمل «یتیم» است؛ این تابع آن را بی‌ردیف حساب می‌کند تا
    بک‌فیل ردیف کامل را بسازد و `write_journal_row` ردیف `-part` را پاک کند.
    """
    try:
        return {int(r[0]) for r in con.execute(
            "SELECT ticket FROM trades WHERE trade_id NOT LIKE '%-part'").fetchall()}
    except Exception:
        return set()


def orphan_closed_positions(
    con, deals: Iterable[dict], *, skip_tickets: Iterable[int] = (),
    since_ts: float = 0.0,
) -> list[dict]:
    """پوزیشن‌های بسته‌شده‌ی بروکر (دیل خروج دارند) که هیچ ردیف ژورنالی ندارند."""
    known = journaled_tickets(con)
    skip = {int(t) for t in (skip_tickets or ())}
    out: list[dict] = []
    for pid, ds in _deals_by_position(deals).items():
        if pid in known or pid in skip:
            continue
        exits = [d for d in ds if is_exit_deal(d)]
        if not exits:
            continue
        last_ts = max(_f(d.get("time")) for d in exits)
        if last_ts < _f(since_ts):
            continue
        out.append({
            "position_id": pid,
            "last_exit_ts": last_ts,
            "net": round(sum(deal_net(d) for d in exits), 2),
        })
    return sorted(out, key=lambda x: x["last_exit_ts"])


def backfill_orphan_positions(
    con,
    deals: Iterable[dict],
    *,
    dry_run: bool = False,
    source: str = SOURCE_BACKFILL,
    notes: Optional[str] = NOTE_BACKFILL,
    now_ts: Optional[float] = None,
) -> dict:
    """ساخت ردیف ژورنال برای همه‌ی پوزیشن‌های بسته‌شده‌ی بی‌ردیف (idempotent).

    idempotent: کاندیدها از «تیکت‌های بدون ردیف» می‌آیند و نوشتن با
    `write_journal_row` (UPSERT روی `trade-<ticket>`) انجام می‌شود؛ اجرای دوم
    هیچ کاندیدی ندارد ⇒ صفر ردیف.
    """
    deals = list(deals or [])
    cands = orphan_closed_positions(con, deals)
    report: dict = {
        "candidates": len(cands),
        "rows_added": 0,
        "sum_pnl_added": 0.0,
        "tickets": [],
        "skipped": [],
        "details": [],
    }
    for c in cands:
        ticket = c["position_id"]
        trade = journal_row_from_deals(
            con, ticket, deals, source=source, notes=notes, now_ts=now_ts)
        if trade is None:
            report["skipped"].append({"position_id": ticket, "reason": "no exit deal"})
            continue
        report["rows_added"] += 1
        report["sum_pnl_added"] = round(report["sum_pnl_added"] + _f(trade.pnl), 2)
        report["tickets"].append(ticket)
        report["details"].append({
            "ticket": ticket,
            "pnl": trade.pnl,
            "matched_net": c["net"],
            "exit_reason": trade.exit_reason.value,
            "side": trade.side.value,
            "volume": trade.volume,
            "entry_price": trade.entry_price,
            "exit_price": trade.exit_price,
            "sl": trade.sl,
            "tp": trade.tp,
            "opened_at": trade.opened_at,
            "closed_at": trade.closed_at,
            "r_multiple": trade.r_multiple,
            "grade": trade.grade.value,
            "source": trade.source,
            "source_differs_from_broker_net": round(abs(_f(trade.pnl) - c["net"]), 2) > 0.01,
        })
        if not dry_run:
            write_journal_row(con, trade, is_valid=1, commit=True)
    return report


def journal_crosscheck(con, deals: Iterable[dict]) -> dict:
    """تطبیق جمع ژورنال با جمع خالص دیل‌های خروج بروکر (A5).

    هر دو طرف محدود به تیکت‌هایی هستند که «دیل خروج» دارند تا مقایسه هم‌دomain
    باشد: `sum(pnl)` ردیف‌های معتبر ژورنال در برابر جمع خالص دیل‌های خروج همان
    تیکت‌ها. اختلاف باید صفر باشد؛ هر عدد دیگری یعنی ردیف جاافتاده یا pnl غلط.
    """
    deals = list(deals or [])
    by_pos = _deals_by_position(deals)
    broker_net: dict[int, float] = {}
    for pid, ds in by_pos.items():
        exits = [d for d in ds if is_exit_deal(d)]
        if exits:
            broker_net[pid] = round(sum(deal_net(d) for d in exits), 2)

    vf = valid_filter_sql(con)
    rows = con.execute(
        f"SELECT ticket, coalesce(sum(pnl), 0) AS pnl, count(*) AS n "
        f"FROM trades WHERE 1=1{vf} GROUP BY ticket"
    ).fetchall()
    journal_valid = {int(r[0]): round(_f(r[1]), 2) for r in rows}
    multi_row = [int(r[0]) for r in rows if int(r[2]) > 1]

    common = sorted(set(broker_net) & set(journal_valid))
    journal_sum = round(sum(journal_valid[t] for t in common), 2)
    broker_sum = round(sum(broker_net[t] for t in common), 2)
    per_ticket_diff = {
        t: round(journal_valid[t] - broker_net[t], 2)
        for t in common if abs(journal_valid[t] - broker_net[t]) > 0.01
    }
    return {
        "tickets_compared": len(common),
        "journal_valid_sum": journal_sum,
        "broker_net_sum": broker_sum,
        "diff": round(journal_sum - broker_sum, 2),
        "per_ticket_mismatch": per_ticket_diff,
        "duplicate_valid_rows": multi_row,
        "journal_only_tickets": len(set(journal_valid) - set(broker_net)),
        "broker_only_tickets": len(set(broker_net) - set(journal_valid)),
    }


# ── ترمیم نشتی: ثبت پوزیشن‌هایی که دیمن هرگز ردیاب نکرده بود (A6) ───────────
def load_untracked_watermark(path: Optional[Any] = None) -> float:
    """آخرین مختصات زمانیِ بروکر (ساعت بروکر) که تا آن بسته‌شدن‌ها بررسی شده‌اند."""
    p = Path(path) if path else UNTRACKED_WATERMARK_PATH
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return 0.0
    if isinstance(data, dict):
        return _f(data.get("last_exit_ts"))
    return _f(data)


def save_untracked_watermark(ts: float, path: Optional[Any] = None) -> bool:
    """ذخیره‌ی اتمیک نشان (watermark). هرگز استثنا پرتاب نمی‌کند."""
    p = Path(path) if path else UNTRACKED_WATERMARK_PATH
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "last_exit_ts": _f(ts),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
        return True
    except Exception:
        return False


def reconcile_untracked_closed_positions(
    con,
    deals: Optional[Iterable[dict]] = None,
    *,
    get_deals: Optional[Callable[[], Optional[Iterable[dict]]]] = None,
    skip_tickets: Iterable[int] = (),
    since_ts: Optional[float] = None,
    watermark_path: Optional[Any] = None,
    now_ts: Optional[float] = None,
    dry_run: bool = False,
    source: str = SOURCE_BACKFILL,
) -> dict:
    """ثبت ژورنالی پوزیشن‌هایی که بروکر بسته ولی دیمن هرگز ردیابشان نکرده بود.

    ریشه‌ی نشتی A6: `_tracked_positions` در حافظه است؛ پس از ری‌استارت خالی
    می‌شود و `_reconcile_broker_closed_positions()` فقط تیکت‌های ردیاب‌شده را
    ثبت می‌کند. پوزیشن‌هایی که در زمان خاموشی/بین دو ری‌استارت بسته شده‌اند
    برای همیشه از ژورنال جا می‌ماندند («پوزیشن یتیم»).

    این تابع:
      * از نشان ذخیره‌شده در `data/ops/journal_untracked_watermark.json` شروع
        می‌کند (با هم‌پوشانی ایمن `UNTRACKED_OVERLAP_S`)،
      * هر پوزیشنِ دارای دیل خروج که «هیچ ردیف ژورنالی ندارد» را با
        `journal_row_from_deals` (همان قواعد مسیر زنده) ثبت می‌کند،
      * نشان را فقط وقتی جلو می‌برد که دیل‌ها واقعاً خوانده شده باشند.

    برای صدا زدن در هر چرخه‌ی دیمن امن است: idempotent است (dedup روی ticket و
    UPSERT روی `trade-<ticket>`)، هیچ I/O شبکه‌ای خودش انجام نمی‌دهد (دیل‌ها را
    دیمن می‌دهد یا `get_deals`)، و هرگز استثنا پرتاب نمی‌کند.
    """
    report: dict = {
        "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "deals_ok": False,
        "candidates": 0,
        "rows_written": 0,
        "sum_pnl_written": 0.0,
        "tickets": [],
        "skipped": [],
        "watermark_before": 0.0,
        "watermark_after": 0.0,
        "dry_run": bool(dry_run),
        "error": None,
    }
    try:
        wm = _f(since_ts) if since_ts is not None else load_untracked_watermark(watermark_path)
        report["watermark_before"] = wm
        report["watermark_after"] = wm

        if not deals and get_deals is not None:
            try:
                deals = get_deals()
            except Exception as exc:  # noqa: BLE001 — مسیر معاملاتی نباید بخوابد
                report["error"] = f"get_deals: {exc}"
                deals = None
        deals = list(deals or [])
        if not deals:
            return report
        report["deals_ok"] = True

        floor = max(0.0, wm - UNTRACKED_OVERLAP_S) if wm > 0 else 0.0
        cands = orphan_closed_positions(
            con, deals, skip_tickets=skip_tickets, since_ts=floor)
        report["candidates"] = len(cands)

        for c in cands:
            ticket = c["position_id"]
            trade = journal_row_from_deals(
                con, ticket, deals, source=source, notes=NOTE_UNTRACKED,
                now_ts=now_ts)
            if trade is None:
                report["skipped"].append({"position_id": ticket, "reason": "no exit deal"})
                continue
            report["tickets"].append(ticket)
            if dry_run:
                report["rows_written"] += 1
                report["sum_pnl_written"] = round(
                    report["sum_pnl_written"] + _f(trade.pnl), 2)
                continue
            write_journal_row(con, trade, is_valid=1, commit=True)
            report["rows_written"] += 1
            report["sum_pnl_written"] = round(
                report["sum_pnl_written"] + _f(trade.pnl), 2)

        # پیشبرد نشان تا جدیدترین خروجِ دیده‌شده (بر حسب ساعت بروکر).
        newest = 0.0
        for ds in _deals_by_position(deals).values():
            exits = [d for d in ds if is_exit_deal(d)]
            if exits:
                newest = max(newest, max(_f(d.get("time")) for d in exits))
        if not dry_run and newest > wm:
            save_untracked_watermark(newest, watermark_path)
            report["watermark_after"] = newest
    except Exception as exc:  # noqa: BLE001 — این تابع هرگز نباید چرخه‌ی دیمن را بشکند
        report["error"] = f"{type(exc).__name__}: {exc}"
    return report
