""" core/gates — دروازه‌های امنیت هرمس

هر ورود به بازار از این دروازه می‌گذرد.
هر خطا = DENY. هرگز اجازه عبور نمی‌دهد (fail-closed).

منبع: ExecutionGuard V1 (۴۳۲ خط، ۷۷/۷۷ تست سبز) — منطق منتقل،
ساختار جدید طبق معماری صفر-مبدا (config.yaml + entities).

نکته کلیدی: پوزیشن‌های باز از خود بروکر خوانده می‌شوند (زنده)،
نه از دیتابیس. دیتابیس فقط دفتر کل است.

قرارداد پایدار b221 (Invariant Contract):
«بریج ناخوانا یا خاموش در دروازه ورود رد می‌شود، هرگز توسط یک سیاست مجزای بالادستی تایید نمی‌شود.»
هر دو کانال ورود (سیگنال کانال تلگرام و تحلیل ساختار بازار) منحصراً از GatesEngine عبور می‌کنند.
اگر اطلاعات حساب یا پوزیشن‌ها ناخوانا یا None باشد، با دلایل positions_unreadable یا equity_invalid
به صورت fail-closed مسدود می‌شود تا هیچ تریدی در وضعیت تاریک بروکر باز نشود.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from core.entities import AccountState, BrokerPosition, Plan, SetupGrade, Side
from core.params import (
    Gates,
    INSTRUMENT_CFG,
    DEFAULT_LOSS_COOLDOWN_MINUTES,
    DEFAULT_MAX_CONSECUTIVE_LOSSES,
    DEFAULT_MAX_CONCURRENT_POSITIONS,
    DEFAULT_MIN_ATR_STOP_MULT_SMC,
    DEFAULT_MIN_ATR_STOP_MULT_SIGNAL,
    DEFAULT_MIN_ATR_STOP_MULT_WATCHLIST,
    DEFAULT_FRIDAY_CUTOFF_UTC,
    DEFAULT_SUNDAY_REOPEN_UTC,
    DEFAULT_ROLLOVER_START_UTC,
    DEFAULT_ROLLOVER_END_UTC,
    DEFAULT_CHANNEL_PRUNE_MIN_TRADES,
    DEFAULT_CHANNEL_PRUNE_MIN_WIN_RATE,
    DEFAULT_CHANNEL_PRUNE_MAX_PNL,
    is_floor_exempt_source,
)

log = logging.getLogger(__name__)

# XAUUSD: 1 لات = 100 اونس → 1.0 حرکت قیمت روی 1 لات = $100
# B3: از config.yaml (بخش instrument) خوانده می‌شود، نه literal
# b273: پیشوند plan_id → خانوادهٔ ستاپ (برای وتوی خانواده)
_FAMILY_PREFIXES = (
    "smc-ob", "smc-fvg", "smc-judas", "smc-sweep", "rtm-qml", "rtm-ftr", "wl-exec", "auto", "plan",
)


def family_of_id(plan_id: str) -> str:
    """خانوادهٔ ستاپ از روی plan_id (b273/b276)."""
    pid = plan_id or ""
    for p in _FAMILY_PREFIXES:
        if pid.startswith(p):
            return p
    return "other"


def _plan_family(plan) -> str:
    """خانوادهٔ ستاپ از روی plan_id (b273)."""
    return family_of_id(getattr(plan, "plan_id", "") or "")


CONTRACT_SIZE = Decimal(INSTRUMENT_CFG.contract_size)


@dataclass(frozen=True)
class GuardOutcome:
    """نتیجه دروازه — مجاز / ممنوع + دلایل + حجم نهایی."""
    allowed: bool
    reasons: list[str] = field(default_factory=list)
    volume: float = 0.0
    grade: SetupGrade = SetupGrade.C

    @property
    def verdict(self) -> str:
        return "ALLOW" if self.allowed else "DENY"

    def __repr__(self) -> str:
        v = "✅" if self.allowed else "🚫"
        return f"Guard {v} vol={self.volume:.2f} {self.reasons}"


def cooldown_block(
    gates_cfg, last_loss_ts: float, now_ts: float, consecutive_losses: int = 0,
    last_loss_family: str = "", family: str = ""
) -> tuple[bool, int, float]:
    """b276: تنها منبع حقیقت قفل استراحت پس از استاپ — برای gates و decide.

    خروجی: (فعال؟, دقیقهٔ باقی‌مانده, ضریب ریسک ورود مجدد)
    - `cooldown_after_consecutive`: قفل فقط وقتی باخت‌های متوالی امروز به این عدد برسد
      (۱ = رفتار قبلی: بعد از هر باخت).
    - `cooldown_risk_factor`: ۰ = بستن کامل؛ >۰ = ورود مجدد با ریسک کوچک‌تر (ضریب).
    """
    cd_min = getattr(gates_cfg, "loss_cooldown_minutes", DEFAULT_LOSS_COOLDOWN_MINUTES)
    cooldown_s = cd_min * 60
    active = last_loss_ts > 0 and 0 <= (now_ts - last_loss_ts) < cooldown_s
    # b277: پنجرهٔ ساعتی قفل — خالی = همهٔ ساعات؛ پر = قفل فقط در این ساعات UTC
    cd_hours = tuple(getattr(gates_cfg, "cooldown_hours_utc", ()) or ())
    if active and cd_hours and time.gmtime(now_ts).tm_hour not in cd_hours:
        active = False
    cd_after = int(getattr(gates_cfg, "cooldown_after_consecutive", 1) or 1)
    # معافیت فقط با شمارش معتبر (۰ = نامعلوم → قفل سر جایش می‌ماند، fail-closed)
    if active and 0 < int(consecutive_losses) < cd_after:
        active = False
    # b276: دامنهٔ قفل — «family» یعنی فقط همان خانوادهٔ باخته قفل است (هم‌بستگی درون‌خانواده)
    if active and str(getattr(gates_cfg, "cooldown_scope", "global") or "global") == "family":
        if last_loss_family and family and family != last_loss_family:
            active = False
    if not active:
        return False, 0, 1.0
    rem_m = int(round((cooldown_s - (now_ts - last_loss_ts)) / 60))
    cd_risk = float(getattr(gates_cfg, "cooldown_risk_factor", 0.0) or 0.0)
    if cd_risk > 0.0:
        return True, rem_m, cd_risk
    return True, rem_m, 0.0


class GatesEngine:
    """موتور دروازه — config immutable، بدون state.

    نقش: بررسی یک Plan در برابر وضعیت زنده بازار/حساب/پوزیشن.
    هرگز از دیتابیس نمی‌خواند — همه ورودی‌ها زنده.
    """

    def __init__(self, gates: Gates):
        self._g = gates

    # ── API اصلی ───────────────────────────────────────

    def evaluate(
        self,
        plan: Plan,
        account: AccountState | None,
        positions: list[BrokerPosition] | None,
        trades_today: int,
        daily_pnl: float,
        atr: float,
        spread: float,
        learning_min_rr: float = 0.0,
        learning_min_grade: str = "",
        last_loss_ts: float = 0.0,
        now_ts: float = 0.0,
        last_loss_family: str = "",
        channel_stats: dict | None = None,
        weekly_pnl: float = 0.0,
        consecutive_losses: int = 0,
    ) -> GuardOutcome:
        """ارزیابی کامل plan → مجاز با حجم، یا ممنوع با دلایل.

        همه پارامترها زنده (از bridge). هیچ cached state‌ای نیست.
        """
        reasons: list[str] = []

        # ۰) قفل استراحت پس از استاپ (Loss Cooldown Circuit) — b276: منطق مشترک در cooldown_block
        now = now_ts or time.time()
        cd_on, cd_rem_m, cd_risk = cooldown_block(
            self._g, last_loss_ts, now, consecutive_losses,
            last_loss_family=last_loss_family, family=_plan_family(plan),
        )
        cooldown_factor = cd_risk if cd_risk > 0.0 else 1.0
        if cd_on and cd_risk <= 0.0:
            reasons.append(f"loss_cooldown({cd_rem_m}m_left)")

        # ۰.الف) سقف باخت‌های متوالی روزانه (Consecutive Losses Circuit Breaker)
        max_losses = getattr(self._g, "max_consecutive_losses", DEFAULT_MAX_CONSECUTIVE_LOSSES)
        if consecutive_losses >= max_losses:
            reasons.append(f"consecutive_losses({consecutive_losses}/{max_losses})")

        # ۰.الف.۲) وتوی خانوادهٔ ستاپ (b273): "smc-ob" کل خانواده، "smc-ob/BUY" یک سمت
        disabled = getattr(self._g, "disabled_families", ()) or ()
        if disabled:
            fam = _plan_family(plan)
            side_name = plan.side.value if hasattr(plan.side, "value") else str(plan.side)
            for d in disabled:
                d_fam, _, d_side = d.partition("/")
                if d_fam and d_fam == fam and (not d_side or d_side.upper() == side_name.upper()):
                    reasons.append(f"family_disabled({d})")
                    break

        # ۰.ب) گیت پایان هفته و تعطیلی بروکر (Weekend / Friday Cutoff Gate)
        gm = time.gmtime(now)
        weekday = gm.tm_wday  # 0=Monday, 4=Friday, 5=Saturday, 6=Sunday
        time_decimal = gm.tm_hour + gm.tm_min / 60.0

        friday_cutoff = getattr(self._g, "friday_cutoff_utc", DEFAULT_FRIDAY_CUTOFF_UTC)
        sunday_reopen = getattr(self._g, "sunday_reopen_utc", DEFAULT_SUNDAY_REOPEN_UTC)
        if weekday == 4 and time_decimal >= friday_cutoff:
            reasons.append("friday_cutoff")
        elif weekday == 5 or (weekday == 6 and time_decimal < sunday_reopen):
            reasons.append("weekend_closed")

        # ۰.ج) سپر اسپرد رول‌اوور شبانه بانکی (Rollover Spread Shield: 21:00 - 22:30 UTC)
        rollover_start = getattr(self._g, "rollover_start_utc", DEFAULT_ROLLOVER_START_UTC)
        rollover_end = getattr(self._g, "rollover_end_utc", DEFAULT_ROLLOVER_END_UTC)
        if weekday in (0, 1, 2, 3) and (rollover_start <= time_decimal < rollover_end):
            reasons.append("nightly_rollover")

        # ۰.د) وتوی ساعتی سراسری (b277) — خالی = خاموش
        blocked_hours = tuple(getattr(self._g, "blocked_hours_utc", ()) or ())
        if blocked_hours and gm.tm_hour in blocked_hours:
            reasons.append(f"blocked_hour({gm.tm_hour:02d}Z)")

        # ۱) پوزیشن‌های باز — حقیقت زنده bridge (قرارداد b221: fail-closed)
        if positions is None:
            reasons.append("positions_unreadable")
        else:
            # b250: همزمانی بدون ریسک (Risk-Free Concurrency)
            # پوزیشن‌هایی که استاپ آن‌ها در نقطه ورود یا بهتر قرار دارد ریسک حساب را صفر کرده‌اند
            risky_positions = [p for p in positions if not getattr(p, "is_risk_free", False)]
            max_concurrent = getattr(self._g, "max_concurrent_positions", DEFAULT_MAX_CONCURRENT_POSITIONS)
            if len(risky_positions) >= self._g.max_open_positions:
                reasons.append(f"position_limit({len(risky_positions)}/{self._g.max_open_positions})")
            elif len(positions) >= max_concurrent:
                reasons.append(f"max_concurrent_limit({len(positions)}/{max_concurrent})")

        # ۲) سقف ترید روزانه
        if trades_today >= self._g.max_daily_trades:
            reasons.append(f"daily_trades({trades_today}/{self._g.max_daily_trades})")

        # ۳) ضرر روزانه → توقف کامل
        if account is not None and account.balance > 0:
            max_loss = account.balance * (self._g.max_daily_loss_pct / 100.0)
            if daily_pnl <= -max_loss:
                reasons.append(f"daily_loss({daily_pnl:.2f}<=-{max_loss:.2f})")

        # ۴) حداقل RR (سخت‌ترین: config یا یادگیری)
        # برای سیگنال‌های کانال و واچ‌لیست، کف مصوب config.yaml مبناست تا سیگنال‌های 1:1 معتبر نسوزند
        # B4: این تنها تعریف قاعده است (core.params.is_floor_exempt_source)
        if is_floor_exempt_source(plan.source):
            eff_min_rr = self._g.min_rr
        else:
            eff_min_rr = max(self._g.min_rr, learning_min_rr or 0.0)
        if plan.rr < eff_min_rr:
            reasons.append(f"rr({plan.rr:.2f}<{eff_min_rr:.2f})")

        # ۵) حداقل گرید (سخت‌ترین)
        if is_floor_exempt_source(plan.source):
            eff_min_grade = self._tougher_grade(self._g.min_grade, "")
        else:
            eff_min_grade = self._tougher_grade(self._g.min_grade, learning_min_grade)
        if SetupGrade.rank(plan.grade) < SetupGrade.rank(eff_min_grade):
            reasons.append(f"grade({plan.grade.value}<{eff_min_grade.value})")

        # ۶) فاصله استاپ ≥ ATR × k
        #    پلن‌های تحلیلی، سازمانی و سیگنال‌های تلگرام هر کدام ضریب استاپ واقع‌بینانه دارند
        if atr > 0:
            sl_dist = round(abs(plan.entry_price - plan.stop_loss), 2)
            mult = self._g.min_atr_stop_mult
            if plan.source == "analysis":
                mult = getattr(self._g, "min_atr_stop_mult_analysis",
                               self._g.min_atr_stop_mult)
            elif plan.source.startswith("smc") or plan.source.startswith("rtm") or plan.source.startswith("ict") or plan.source in ("smc_ob", "smc_judas", "smc_fvg", "rtm_qml", "rtm_ftr"):
                mult = getattr(self._g, "min_atr_stop_mult_smc", DEFAULT_MIN_ATR_STOP_MULT_SMC)
            elif plan.source == "watchlist_pullback":
                mult = getattr(self._g, "min_atr_stop_mult_watchlist", DEFAULT_MIN_ATR_STOP_MULT_WATCHLIST)
            elif plan.source in ("signal",) or plan.source.startswith("sig_"):
                sig_mult = getattr(self._g, "min_atr_stop_mult_signal", DEFAULT_MIN_ATR_STOP_MULT_SIGNAL)
                mult = sig_mult if sig_mult > 0 else self._g.min_atr_stop_mult
            min_dist = round(atr * mult, 2)
            if sl_dist < min_dist:
                reasons.append(f"stop_too_tight({sl_dist:.2f}<{min_dist:.2f})")

        # ۷) اسپرد
        if spread > self._g.max_spread_points:
            reasons.append(f"spread({spread:.2f}>{self._g.max_spread_points})")

        # ۸) حساب معتبر (قرارداد b221: fail-closed در حساب نامعتبر یا bridge خاموش)
        if account is None or account.equity <= 0 or account.balance <= 0:
            reasons.append("equity_invalid")

        # ۹) اعتبار هندسه استاپ و تارگت نسبت به جهت ورود (Invalid Stops)
        if (plan.side == Side.BUY and plan.stop_loss >= plan.entry_price) or \
           (plan.side == Side.SELL and plan.stop_loss <= plan.entry_price):
            reasons.append("invalid_stops")
        elif plan.take_profit > 0:
            if (plan.side == Side.BUY and plan.take_profit <= plan.entry_price) or \
               (plan.side == Side.SELL and plan.take_profit >= plan.entry_price):
                reasons.append("invalid_stops")

        # ۱۰) فیلتر کیفیت منبع سیگنال (Channel Scorecard / Auto-Pruning)
        if plan.source.startswith("sig_"):
            ch_stats = channel_stats or {}
            src_total = ch_stats.get("total", 0)
            src_wr = ch_stats.get("win_rate", 50.0)
            src_pnl = ch_stats.get("net_pnl", 0.0)
            prune_min_trades = getattr(self._g, "channel_prune_min_trades", DEFAULT_CHANNEL_PRUNE_MIN_TRADES)
            prune_min_wr = getattr(self._g, "channel_prune_min_win_rate", DEFAULT_CHANNEL_PRUNE_MIN_WIN_RATE)
            prune_max_pnl = getattr(self._g, "channel_prune_max_pnl", DEFAULT_CHANNEL_PRUNE_MAX_PNL)
            if src_total >= prune_min_trades and (src_wr < prune_min_wr or src_pnl < prune_max_pnl):
                reasons.append(f"channel_pruned({plan.source}:{src_wr:.1f}%_pnl={src_pnl:.1f})")

        if reasons:
            log.warning("GUARD DENY %s: %s", plan.plan_id, reasons)
            return GuardOutcome(allowed=False, reasons=reasons)

        # ── مجاز → محاسبه حجم بر اساس ریسک ───────────
        volume = self._size_position(plan, account, daily_pnl=daily_pnl, weekly_pnl=weekly_pnl,
                                     consecutive_losses=consecutive_losses,
                                     cooldown_factor=cooldown_factor)
        if volume <= 0:
            return GuardOutcome(allowed=False, reasons=["size_failed"])

        log.info("GUARD ALLOW %s vol=%.3f", plan.plan_id, volume)
        return GuardOutcome(allowed=True, reasons=["ok"], volume=volume, grade=plan.grade)

    # ── private ───────────────────────────────────────

    def _size_position(
        self, plan: Plan, account: AccountState | None, daily_pnl: float = 0.0, weekly_pnl: float = 0.0,
        consecutive_losses: int = 0, cooldown_factor: float = 1.0
    ) -> float:
        """حجم بر اساس درصد ریسک: risk = equity × risk% / فاصله SL.

        volume_lots = risk_amount / (sl_distance × contract_size)
        """
        try:
            if account is None or account.equity <= 0:
                return 0.0

            # ریسک تطبیقی بر مبنای کیفیت و گرید ستاپ (Dynamic Sizing)
            base_risk = float(self._g.risk_per_trade_pct)
            if plan.grade == SetupGrade.A:
                eff_risk = base_risk           # ۲.۰٪ برای ستاپ‌های ممتاز گرید A
            elif plan.grade == SetupGrade.B:
                eff_risk = base_risk * 0.5     # ۱.۰٪ برای ستاپ‌های استاندارد روند گرید B
            else:
                eff_risk = base_risk * 0.25    # ۰.۵٪ برای سایر موارد

            # b271: ضریب ریسک به‌ازای سمت معامله (خرید/فروش) — تنظیم تجربی از داده
            side_factor = self._g.buy_risk_factor if plan.side == Side.BUY else self._g.sell_risk_factor
            if side_factor != 1.0:
                eff_risk *= side_factor

            # b272: ترمز ریسک پس از باخت‌های متوالی (کاهش دراودان در سری‌های بد)
            ls_after = getattr(self._g, "loss_streak_after", 0)
            if ls_after > 0 and consecutive_losses >= ls_after:
                eff_risk *= getattr(self._g, "loss_streak_factor", 0.5)

            # b276: ورود مجدد در قفل استراحت با ریسک کوچک‌تر (به‌جای بستن کامل)
            if cooldown_factor != 1.0:
                eff_risk *= cooldown_factor

            # مقیاس‌پذیری دفاعی دراودان (DEFCON Drawdown Sizing)
            if account and account.balance > 0 and daily_pnl < 0:
                dd_pct = (abs(daily_pnl) / account.balance) * 100.0
                if dd_pct >= 3.5:
                    eff_risk *= 0.50  # DEFCON 2: کاهش ۵۰٪ ریسک در دراودان بالا
                    log.info("DEFCON 2 فعال شد: دراودان %.2f%% — ریسک به %.2f%% کاهش یافت", dd_pct, eff_risk)
                elif dd_pct >= 2.0:
                    eff_risk *= 0.75  # DEFCON 3: کاهش ۲۵٪ ریسک در دراودان ملایم
                    log.info("DEFCON 3 فعال شد: دراودان %.2f%% — ریسک به %.2f%% کاهش یافت", dd_pct, eff_risk)

            # قفل سود هفتگی و حفظ سرمایه (Weekly Profit Lock)
            # اگر سود هفته جاری به بالای ۸٪ اکوئیتی رسید، ریسک را برای حفظ سود انباشته نصف کن
            if account and account.balance > 0 and weekly_pnl >= account.balance * 0.08:
                eff_risk = min(eff_risk, base_risk * 0.50)
                log.info("قفل سود هفتگی فعال شد: سود هفته %.2f دلار — سقف ریسک به %.2f%% محدود شد", weekly_pnl, eff_risk)

            risk_pct = Decimal(str(eff_risk)) / Decimal("100")
            risk_amount = Decimal(str(account.equity)) * risk_pct
            sl_distance = Decimal(str(abs(plan.entry_price - plan.stop_loss)))
            if sl_distance <= 0:
                return 0.0
            vol_dec = risk_amount / (sl_distance * CONTRACT_SIZE)
            # گرد کردن به ۰.۰۱ (حداقل حجم بروکر)
            vol = float(vol_dec.quantize(Decimal("0.01")))
            max_vol = self._g.max_volume_lots
            if vol > max_vol:
                log.warning("volume %.2f exceeds max_volume_lots %.2f — capping to max", vol, max_vol)
                vol = max_vol
            return max(vol, 0.0)
        except Exception:
            log.exception("size_position failed")
            return 0.0

    @staticmethod
    def _tougher_grade(a: str, b: str) -> SetupGrade:
        """سخت‌ترین گرید برنده — fail-closed."""
        try:
            ga = SetupGrade(a.strip().upper())
        except ValueError:
            ga = SetupGrade.B
        if not b:
            return ga
        try:
            gb = SetupGrade(b.strip().upper())
        except ValueError:
            return ga
        return ga if SetupGrade.rank(ga) >= SetupGrade.rank(gb) else gb
