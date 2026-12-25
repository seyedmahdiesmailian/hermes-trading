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
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from core.entities import ExitReason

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
