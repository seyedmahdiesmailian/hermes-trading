""" core/exits — سیستم پیشرفته و هوشمند مدیریت پوزیشن و خروج (Dynamic Position Management)

منطق یکپارچه خروج مشترک بین دیمن زنده و بک‌تستر:
۱. خروج زمانی (Time Exit): بستن پوزیشن‌های راکد پس از ۲۴ ساعت
۲. سیو سود پله‌ای (Partial Take-Profit): بستن ۵۰٪ حجم در تارگت اولیه (مثلاً ۱.۵R یا ۲R)
۳. نقطه ورود محافظت‌شده (Breakeven + Buffer): جابجایی استاپ به ورود + بافر اسپرد و کمیسیون (+0.15 پیپ)
۴. ترلینگ استاپ چندمرحله‌ای (Multi-Stage ATR Trailing):
   - مرحله ۱ (۰ تا ۱.۵R): ترلینگ ملایم (۲.۵ × ATR) جهت تنفس مارکت در پولبک‌ها
   - مرحله ۲ (۱.۵R تا ۳.۰R): قفل سود بالای ورود + ترلینگ استاندارد (۲.۰ × ATR)
   - مرحله ۳ (بالای ۳.۰R): ترلینگ فشرده (۱.۵ × ATR) جهت صید حداکثر رالی‌های پرقدرت طلا
"""
from __future__ import annotations

import logging
import time
from typing import Callable, Optional, Set

from core.entities import BrokerPosition, ExitReason
from core.params import (
    PositionCfg,
    DEFAULT_BREAKEVEN_BUFFER_POINTS,
    DEFAULT_TRAILING_TIGHTEN_RR,
    DEFAULT_TRAILING_ATR_MULT,
    DEFAULT_TRAILING_ATR_MULT_TIGHT,
    DEFAULT_PARTIAL_CLOSE_PCT,
    DEFAULT_TRAIL_TP_RATIO,
)

log = logging.getLogger(__name__)

# بافر اسپرد و کمیسیون برای خروج در نقطه سر‌به‌سر (دلار بر اونس)
# B3: مقدار واقعی از config.yaml → position.breakeven_buffer_points خوانده می‌شود؛
# این ثابت فقط نام پیش‌فرض تاریخی را برای مصرف‌کنندگان قدیمی نگه می‌دارد.
BREAKEVEN_BUFFER_POINTS = DEFAULT_BREAKEVEN_BUFFER_POINTS

# ── B2: قواعد خروج خالص (Pure Exit Rules) ───────────────
# سه قاعده‌ای که تا امروز به‌صورت inline در `entry/hermes.py::_exit_loop` بودند.
# چون در دیمن بودند، بک‌تستر نمی‌توانست آن‌ها را شبیه‌سازی کند و هر عدد بک‌تست
# غیرقابل‌راستی‌آزمایی بود. این توابع عمداً خالص (pure) هستند: هیچ I/O، هیچ لاگ،
# هیچ import از adapter/entry — فقط داده‌ی پوزیشن می‌گیرند و تصمیم برمی‌گردانند.
# دیمن بعد از گرفتن تصمیم، خودش لاگ/نوتیفای/بستن را انجام می‌دهد.
#
# B2: دو عدد جادویی قبلی (۲۰:۱۵ UTC و ۰.۲۰) از core/params.py می‌آیند، نه از
# کد. کلیدهای config.yaml: position.friday_close_utc / position.news_riskfree_buffer_points
# (parent: params.py ثابت‌ها را با نام DEFAULT_FRIDAY_WEEKEND_CLOSE_UTC /
#  DEFAULT_NEWS_RISKFREE_BUFFER_POINTS تعریف کرده — بدون fallback محلی، چون
#  قانون b233b می‌گوید هیچ literal دومی برای همین عدد وجود نداشته باشد.)
from core.params import (
    DEFAULT_FRIDAY_WEEKEND_CLOSE_UTC as DEFAULT_FRIDAY_CLOSE_UTC,
    DEFAULT_NEWS_RISKFREE_BUFFER_POINTS,
)


def simulate_sl_tp_hit(pos: BrokerPosition) -> Optional[tuple[ExitReason, float]]:
    """شبیه‌سازی برخورد SL/TP برای حالت dry_run (b240).

    در حالت LIVE بروکر خودش استاپ/تارگت را اجرا می‌کند؛ در dry_run بروکری وجود
    ندارد و دیمن باید خودش پوزیشن را در برخورد با SL یا TP ببندد.

    خروجی:
      (ExitReason.STOP_LOSS, pos.sl)     اگر قیمت جاری به استاپ رسیده باشد
      (ExitReason.TAKE_PROFIT, pos.tp)   اگر قیمت جاری به تارگت رسیده باشد
      None                                در غیر این صورت

    قواعد (عیناً رفتار inline قبلی):
      - استاپ فقط وقتی معتبر است که `pos.sl > 0` باشد؛ تارگت وقتی `pos.tp > 0`.
      - خرید: استاپ با `current <= sl`، تارگت با `current >= tp`.
      - فروش: استاپ با `current >= sl`، تارگت با `current <= tp`.
      - اولویت با استاپ است: اگر هر دو همزمان برخورد کنند، STOP_LOSS برمی‌گردد.

    این تابع خالص است و هیچ چیزی درباره dry_run نمی‌داند — گارد `dry_run` وظیفه‌ی
    فراخوان است.
    """
    if pos.sl > 0:
        if pos.is_buy and pos.current_price <= pos.sl:
            return ExitReason.STOP_LOSS, pos.sl
        if not pos.is_buy and pos.current_price >= pos.sl:
            return ExitReason.STOP_LOSS, pos.sl

    if pos.tp > 0:
        if pos.is_buy and pos.current_price >= pos.tp:
            return ExitReason.TAKE_PROFIT, pos.tp
        if not pos.is_buy and pos.current_price <= pos.tp:
            return ExitReason.TAKE_PROFIT, pos.tp

    return None


def friday_close_due(
    now_ts: float, cutoff_hour_utc: float = DEFAULT_FRIDAY_CLOSE_UTC
) -> bool:
    """آیا وقت بستن اجباری پوزیشن‌ها قبل از تعطیلی آخر هفته است؟ (b254)

    بروکر جمعه شب می‌بندد و طلا می‌تواند ۲۰ تا ۵۰ دلار گپ آخر هفته بزند؛ پس هر
    پوزیشن باز در روز جمعه از ساعت `cutoff_hour_utc` (اعشاری، UTC) به بعد باید با
    `ExitReason.TIME_EXIT` بسته شود.

    محاسبه دقیقاً همان فرمول inline قبلی است: `time.gmtime` (نه وقت محلی) و
    `tm_hour + tm_min/60.0` به‌عنوان ساعت اعشاری UTC. روز جمعه `tm_wday == 4`.

    پارامتر `cutoff_hour_utc` پیش‌فرضش از `core/params.py` می‌آید
    (`position.friday_close_utc`، مقدار تاریخی ۲۰.۲۵ = ۲۰:۱۵ UTC).
    """
    gm = time.gmtime(now_ts)
    return gm.tm_wday == 4 and (gm.tm_hour + gm.tm_min / 60.0) >= cutoff_hour_utc


def news_riskfree_sl(
    pos: BrokerPosition,
    news_blocked: bool,
    already_partialed: bool,
    buffer: float = DEFAULT_NEWS_RISKFREE_BUFFER_POINTS,
) -> Optional[float]:
    """استاپ‌لاس ایمن‌شده در برابر اسپایک خبر (News Risk-Free Protection).

    وقتی بلک‌اوت خبر فعال است (`view.news_blackout`) و پوزیشن هنوز بستن پله‌ای
    نداشته، پوزیشنِ در سود استاپش به نقطه ورود ± بافر منتقل می‌شود تا اسپایک
    ۲۰ تا ۴۰ نقطه‌ای خبر، سود شناور را پاک نکند.

    خروجی:
      float  → استاپ‌لاس جدید (گرد‌شده تا ۲ رقم اعشار) که باید به بروکر ارسال شود
      None   → استاپ نباید حرکت کند

    قواعد (عیناً رفتار inline قبلی):
      - `news_blocked` نادرست یا `already_partialed` درست → بدون تغییر (None).
      - خرید: فقط وقتی `current_price > open_price + buffer`، و فقط اگر استاپ
        فعلی از `round(open_price + buffer, 2)` بهتر (بزرگ‌تر) نباشد.
      - فروش: فقط وقتی `current_price < open_price - buffer`، و فقط اگر استاپ
        فعلی صفر باشد یا از `round(open_price - buffer, 2)` بهتر (کوچک‌تر) نباشد.

    این تابع خالص است: هیچ تماسی با بروکر و هیچ ارسال نوتیفای ندارد.
    """
    if not news_blocked or already_partialed:
        return None

    if pos.is_buy:
        if pos.current_price > pos.open_price + buffer:
            be_sl = round(pos.open_price + buffer, 2)
            if pos.sl < be_sl:
                return be_sl
        return None

    if pos.current_price < pos.open_price - buffer:
        be_sl = round(pos.open_price - buffer, 2)
        if pos.sl == 0 or pos.sl > be_sl:
            return be_sl
    return None


class ExitManager:
    """مدیریت هوشمند و چندمرحله‌ای پوزیشن‌های باز."""

    def __init__(
        self,
        pos_cfg: PositionCfg,
        on_modify: Optional[Callable[..., None]] = None,
        on_partial: Optional[Callable[..., None]] = None,
    ):
        self._cfg = pos_cfg
        self._on_modify = on_modify
        self._on_partial = on_partial
        # ثبت تیکت‌هایی که بستن پله‌ای روی آنها انجام شده
        self._partial_executed: Set[int] = set()
        # ثبت استاپ‌لاس اولیه برای هر تیکت جهت محاسبه دقیق R-Multiple بعد از بریک‌اون
        self._initial_sl: dict[int, float] = {}

    def register_initial_sl(self, ticket: int, sl: float) -> None:
        """ثبت استاپ‌لاس اولیه برای یک تیکت جهت استفاده در محاسبات R-Multiple."""
        if sl > 0 and ticket not in self._initial_sl:
            self._initial_sl[ticket] = float(sl)

    def cleanup_ticket(self, ticket: int) -> None:
        """پاکسازی وضعیت ذخیره‌شده تیکت پس از بسته شدن کامل."""
        self._initial_sl.pop(ticket, None)
        self._partial_executed.discard(ticket)

    # ── API مدیریت پوزیشن ─────────────────────────────────

    def manage(
        self,
        pos: BrokerPosition,
        now_ts: Optional[float] = None,
        atr: float = 0.0,
        atr_sl_mult: float = 1.5,
        atr_trail_mult: float = 2.5,
        swing_sl: float = 0.0,
    ) -> Optional[tuple[ExitReason, float]]:
        """ارزیابی گام‌به‌گام پوزیشن باز جهت بستن کامل، بستن پله‌ای یا تعدیل استاپ.

        خروجی:
          (ExitReason, exit_price) -> بستن کامل پوزیشن
          None -> پوزیشن حفظ یا اصلاح شد
        """
        if now_ts is None:
            now_ts = time.time()

        # ۱) خروج زمانی (Time-Based Exit)
        if pos.open_time > 0:
            age_hours = (now_ts - pos.open_time) / 3600.0
            if age_hours >= self._cfg.max_hold_hours:
                log.info("time exit triggered: ticket=%d age=%.1fh", pos.ticket, age_hours)
                return ExitReason.TIME_EXIT, pos.current_price

        # ثبت استاپ‌لاس اولیه برای هر تیکت
        if pos.ticket not in self._initial_sl:
            if pos.initial_sl > 0:
                self._initial_sl[pos.ticket] = pos.initial_sl
            elif (pos.is_buy and 0 < pos.sl < pos.open_price) or (not pos.is_buy and pos.sl > pos.open_price):
                self._initial_sl[pos.ticket] = pos.sl

        # محاسبه میزان سود/زیان فعلی بر مبنای ضریب ریسک اولیه (R-Multiple)
        init_sl = self._initial_sl.get(pos.ticket, pos.initial_sl if pos.initial_sl > 0 else pos.sl)
        if init_sl > 0:
            if pos.is_buy:
                risk = pos.open_price - init_sl
                r_mult = round((pos.current_price - pos.open_price) / risk, 3) if risk > 0 else pos.r_multiple
            else:
                risk = init_sl - pos.open_price
                r_mult = round((pos.open_price - pos.current_price) / risk, 3) if risk > 0 else pos.r_multiple
        else:
            r_mult = pos.r_multiple

        # اگر پلن بدون TP باشد (تحلیل خودکار با ترلینگ استاپ)
        if pos.tp <= 0 and atr > 0:
            sl_dist = atr * atr_sl_mult
            if sl_dist > 0:
                direction = 1.0 if pos.is_buy else -1.0
                r_achieved = (direction * (pos.current_price - pos.open_price)) / sl_dist
            else:
                r_achieved = 0.0

            # ۱.الف) بستن پله‌ای در پلن‌های بدون TP
            if self._cfg.partial_enabled and r_achieved >= self._cfg.partial_tp_rr:
                self._trigger_partial_if_needed(pos)

            # ۱.ب) ترلینگ چندمرحله‌ای بر مبنای ATR و سوئینگ ساختاری
            self._manage_dynamic_atr_trail(pos, r_achieved, atr, swing_sl=swing_sl)
            return None

        # ── پلن‌های دارای TP و SL (سیگنال کانال / واچ‌لیست) ──
        # ۲) بستن پله‌ای (Partial Take-Profit) بر مبنای R-Multiple واقعی
        if self._cfg.partial_enabled and r_mult >= self._cfg.partial_tp_rr:
            self._trigger_partial_if_needed(pos)

        # ۳ و ۴) مدیریت استاپ: ترلینگ استاپ یا انتقال به نقطه ورود (Breakeven)
        if pos.tp > 0 and pos.sl > 0 and r_mult >= self._cfg.trailing_start_rr:
            new_sl = self._trail_sl_with_tp(pos)
            # b251: پشتیبانی از تریلینگ ساختاری سوئینگ در صورت سود بالاتر
            if swing_sl > 0:
                if pos.is_buy and swing_sl < pos.current_price:
                    if new_sl is not None:
                        new_sl = max(new_sl, swing_sl)
                    elif swing_sl > pos.sl:
                        new_sl = swing_sl
                elif not pos.is_buy and swing_sl > pos.current_price:
                    if new_sl is not None:
                        new_sl = min(new_sl, swing_sl)
                    elif pos.sl == 0 or swing_sl < pos.sl:
                        new_sl = swing_sl

            if new_sl is not None and new_sl > 0:
                self._modify(pos, new_sl, reason="trailing")
            else:
                self._apply_breakeven_with_buffer(pos)
        elif r_mult >= self._cfg.breakeven_rr:
            self._apply_breakeven_with_buffer(pos)

        return None

    # ── ترلینگ چندمرحله‌ای ATR و ساختاری (Multi-Stage Trailing) ─

    def _manage_dynamic_atr_trail(
        self, pos: BrokerPosition, r_achieved: float, atr: float, swing_sl: float = 0.0
    ) -> None:
        """ترلینگ داینامیک و پلکانی در رالی‌های بزرگ طلا با پشتیبانی از استاپ ساختاری سوئینگ."""
        be_rr = self._cfg.breakeven_rr
        trail_rr = self._cfg.trailing_start_rr

        if r_achieved < be_rr:
            return  # هنوز در مرحله ابتدایی شکل‌گیری روند هستیم

        # مرحله اول سود (بین breakeven_rr و trailing_start_rr): صرفاً انتقال به نقطه ورود امن
        if r_achieved < trail_rr:
            self._apply_breakeven_with_buffer(pos)
            return

        # مرحله دوم و سوم سود (رسیدن به حد ترلینگ): ترلینگ با تضمین راچت بالای نقطه ورود
        tighten_rr = getattr(self._cfg, "trailing_tighten_rr", DEFAULT_TRAILING_TIGHTEN_RR)
        if r_achieved < tighten_rr:
            trail_dist = atr * getattr(self._cfg, "trailing_atr_mult", DEFAULT_TRAILING_ATR_MULT)  # ترلینگ استاندارد
        else:
            trail_dist = atr * getattr(self._cfg, "trailing_atr_mult_tight", DEFAULT_TRAILING_ATR_MULT_TIGHT)  # ترلینگ فشرده برای صید سقف/کف

        buffer = getattr(self._cfg, "breakeven_buffer_points", DEFAULT_BREAKEVEN_BUFFER_POINTS)
        if pos.is_buy:
            new_sl = round(pos.current_price - trail_dist, 2)
            # b251: اگر استاپ ساختاری سوئینگ معتبر باشد، استاپ را به بالاترین سطح ایمن ارتقا بده
            if swing_sl > 0 and swing_sl < pos.current_price:
                new_sl = max(new_sl, swing_sl)
            target_be = round(pos.open_price + buffer, 2)
            if new_sl < target_be and target_be < pos.current_price:
                new_sl = target_be
            if new_sl > pos.sl and new_sl < pos.current_price:
                self._modify(pos, new_sl, reason="trailing")
        else:
            new_sl = round(pos.current_price + trail_dist, 2)
            # b251: اگر استاپ ساختاری سوئینگ معتبر باشد، استاپ را به پایین‌ترین سطح ایمن ارتقا بده
            if swing_sl > 0 and swing_sl > pos.current_price:
                new_sl = min(new_sl, swing_sl)
            target_be = round(pos.open_price - buffer, 2)
            if new_sl > target_be and target_be > pos.current_price:
                new_sl = target_be
            if (pos.sl == 0 or new_sl < pos.sl) and new_sl > pos.current_price:
                self._modify(pos, new_sl, reason="trailing")

    # ── جابجایی استاپ به نقطه ورود + بافر ──────────────────

    def _apply_breakeven_with_buffer(self, pos: BrokerPosition) -> None:
        """انتقال استاپ به نقطه ورود به علاوه بافر پوشش کمیسیون."""
        buffer = getattr(self._cfg, "breakeven_buffer_points", DEFAULT_BREAKEVEN_BUFFER_POINTS)
        if pos.is_buy:
            target_be = round(pos.open_price + buffer, 2)
            # استاپ فقط به سمت سود می‌تواند حرکت کند و نباید از قیمت جاری بالاتر برود
            if target_be > pos.sl and target_be < pos.current_price:
                self._modify(pos, target_be, reason="breakeven")
        else:
            target_be = round(pos.open_price - buffer, 2)
            if (pos.sl == 0 or target_be < pos.sl) and target_be > pos.current_price:
                self._modify(pos, target_be, reason="breakeven")

    # ── بستن پله‌ای (Partial Close Execution) ─────────────

    def _trigger_partial_if_needed(self, pos: BrokerPosition) -> None:
        """اجرای سیو سود پله‌ای دقیقا یک‌بار برای هر پوزیشن."""
        if pos.ticket in self._partial_executed:
            return

        if self._on_partial is not None:
            pct = getattr(self._cfg, "partial_close_pct", DEFAULT_PARTIAL_CLOSE_PCT)
            log.info("partial close triggered for ticket=%d (%.0f%% volume)", pos.ticket, pct)
            self._on_partial(pos.ticket, pct)
            self._partial_executed.add(pos.ticket)

    # ── متدهای کمکی ──────────────────────────────────────

    def _modify(self, pos: BrokerPosition, new_sl: float, reason: str = "modify") -> None:
        """اعمال SL جدید با استفاده از کال‌بک ثبت‌شده."""
        rounded_sl = round(new_sl, 2)
        if round(pos.sl, 2) == rounded_sl:
            return  # عدم تغییر — جلوگیری از درخواست تکراری به بروکر

        # راچت یک‌طرفه قطعی (Trailing Ratchet Invariant):
        # استاپ در معامله خرید فقط به سمت بالا و در معامله فروش فقط به سمت پایین حرکت می‌کند
        if pos.is_buy:
            if pos.sl > 0 and rounded_sl <= pos.sl:
                return  # استاپ خرید هرگز عقب‌گرد نمی‌کند
            if rounded_sl >= pos.current_price:
                return  # استاپ نمی‌تواند بالاتر از قیمت فعلی باشد
        else:
            if pos.sl > 0 and rounded_sl >= pos.sl:
                return  # استاپ فروش هرگز عقب‌گرد نمی‌کند
            if rounded_sl <= pos.current_price:
                return  # استاپ نمی‌تواند پایین‌تر از قیمت فعلی باشد
        if self._on_modify is not None:
            try:
                self._on_modify(pos.ticket, rounded_sl, pos.tp, reason=reason)
            except TypeError:
                try:
                    self._on_modify(pos.ticket, rounded_sl, pos.tp)
                except TypeError:
                    self._on_modify(pos.ticket, rounded_sl)

    def _trail_sl_with_tp(self, pos: BrokerPosition) -> float | None:
        """محاسبه ترلینگ استاپ برای پلن‌های تارگت‌دار."""
        ratio = getattr(self._cfg, "trail_tp_ratio", DEFAULT_TRAIL_TP_RATIO)  # b272: قبلاً literal 0.5 بود
        dist = abs(pos.tp - pos.current_price) * ratio
        if dist <= 0:
            return None

        buffer = getattr(self._cfg, "breakeven_buffer_points", DEFAULT_BREAKEVEN_BUFFER_POINTS)
        if pos.is_buy:
            new_sl = pos.current_price - dist
            # تضمین اینکه استاپ ترلینگ هرگز عقب‌تر از Breakeven+buffer نرود
            target_be = pos.open_price + buffer
            if new_sl < target_be and target_be < pos.current_price:
                new_sl = target_be
            if new_sl > pos.sl and new_sl < pos.current_price:
                return round(new_sl, 2)
        else:
            new_sl = pos.current_price + dist
            target_be = pos.open_price - buffer
            if new_sl > target_be and target_be > pos.current_price:
                new_sl = target_be
            if (pos.sl == 0 or new_sl < pos.sl) and new_sl > pos.current_price:
                return round(new_sl, 2)

        return None
