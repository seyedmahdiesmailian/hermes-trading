""" core/engine — موتور جامع تحلیل و تصمیم هرمس (Hybrid Classical + SMC/ICT + News)

این موتور «مغز متفکر» سیستم معاملاتی است:
۱. تحلیل روند و نوسان (EMA20/50 + ATR14 + Swings)
۲. تحلیل پیشرفته سبک هوشمند (SMC/ICT: Order Blocks, FVG, Liquidity Sweeps, Premium/Discount)
۳. فیلتر اخبار داغ اقتصادی (High-Impact News Blackout via NewsGuard)
۴. تاییدیه سشن‌های نقدینگی فعال (London & New York Killzones)
۵. گریدبندی دقیق ستاپ‌های تحلیلی و سیگنال‌های تلگرام (Grades A / B / C / D)
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from core.entities import Candle, Plan, SetupGrade, Side, Signal, Tick
from core.news import NewsGuard
from core.params import ENGINE_CFG, plan_source_for_signal
from core.smc import SMCAnalyzer, SMCView, ZoneType

log = logging.getLogger(__name__)

# ── پارامترهای هندسه استاپ و تارگت ────────────────────────
# B3: از config.yaml (بخش engine) خوانده می‌شوند، نه literal
SL_ATR_MULT = ENGINE_CFG.sl_atr_mult           # فاصله استاپ لاس = ۱.۵ × ATR
TRAIL_ATR_MULT = 3.0                           # (کد مرده — B9) فاصله ترلینگ استاپ = ۳.۰ × ATR


def premium_discount_veto(
    side: Side,
    smc: Optional[SMCView],
    premium_level: float,
    discount_level: float,
) -> Optional[str]:
    """B4 — تنها کتاب قانون Premium/Discount در کل سیستم.

    «خرید در ناحیه گران ممنوع، فروش در ناحیه ارزان ممنوع.»
    خروجی: "premium" | "discount" | None (بدون وتو).

    آستانه‌ها per-family از config.yaml می‌آیند:
      • قانون تحلیل روند-EMA: equilibrium_fib (۰.۵۰)
      • وتوی زون افراطی SMC/سیگنال: extreme_*/signal_*
    چون مرزهای ناحیه در smc.py (۰.۴۵/۰.۵۵) داخل همه‌ی این آستانه‌ها هستند،
    شرط «zone == PREMIUM» برای آستانه‌های ≥۰.۵۵ و «zone == DISCOUNT» برای
    آستانه‌های ≤۰.۴۵ همیشه با شرط فیبوناچی معادل است؛ پس یک تابع فیبوناچی‌محور
    برای همه‌ی مسیرها کافی است (تست هم‌ارزی: tests/test_gates_stage2.py).
    """
    if smc is None:
        return None
    fib = smc.fib_level
    if side == Side.BUY and fib > premium_level:
        return "premium"
    if side == Side.SELL and fib < discount_level:
        return "discount"
    return None


@dataclass(frozen=True)
class MarketView:
    """تصویر جامع و چندبعدی از وضعیت فعلی بازار."""
    trend: str                  # "bullish" | "bearish" | "ranging"
    trend_strength: float       # 0.0 .. 1.0
    atr: float                  # نوسان فعلی ATR(14)
    spread: float
    last_price: float
    support: float
    resistance: float
    rsi: float = 50.0           # مقدار فعلی RSI(14)
    divergence: Optional[str] = None  # نوع واگرایی (BULLISH_REGULAR, BEARISH_REGULAR, ...)
    div_strength: float = 0.0   # قدرت واگرایی 0.0 .. 1.0
    usd_bias: str = "NEUTRAL"   # وضعیت شاخص دلار: "BULLISH" | "BEARISH" | "NEUTRAL"
    h4_bias: str = "NEUTRAL"    # وضعیت روند ماژور ۴ ساعته: "BULLISH" | "BEARISH" | "NEUTRAL"
    smc: Optional[SMCView] = None
    news_blackout: bool = False
    news_reason: str = ""
    notes: str = ""

    @property
    def is_trending(self) -> bool:
        return self.trend != "ranging" and self.trend_strength >= 0.40


class Engine:
    """موتور تحلیل تکنیکال، SMC و ساخت Plan معاملاتی."""

    def __init__(self, news_guard: Optional[NewsGuard] = None):
        self.smc = SMCAnalyzer()
        self.news = news_guard or NewsGuard()

    # ── تحلیل جامع بازار ─────────────────────────────────

    @staticmethod
    def calculate_usd_bias(
        eur_candles: Optional[list[Candle]] = None,
        jpy_candles: Optional[list[Candle]] = None,
    ) -> str:
        """سنجش وضعیت بین‌بازاری شاخص دلار (DXY Proxy) بر مبنای EURUSD و USDJPY."""
        if not eur_candles or len(eur_candles) < 20 or not jpy_candles or len(jpy_candles) < 20:
            return "NEUTRAL"
        try:
            eur_closes = [c.close for c in eur_candles[-20:]]
            jpy_closes = [c.close for c in jpy_candles[-20:]]
            eur_e20 = _ema(eur_closes, 20)
            jpy_e20 = _ema(jpy_closes, 20)
            eur_last = eur_closes[-1]
            jpy_last = jpy_closes[-1]

            # EURUSD نزولی (زیر EMA20) و USDJPY صعودی (بالای EMA20) -> دلار قوی
            if eur_last < eur_e20 and jpy_last > jpy_e20:
                return "BULLISH"
            # EURUSD صعودی (بالای EMA20) و USDJPY نزولی (زیر EMA20) -> دلار ضعیف
            elif eur_last > eur_e20 and jpy_last < jpy_e20:
                return "BEARISH"
            return "NEUTRAL"
        except Exception:
            return "NEUTRAL"

    def analyze(
        self,
        candles: list[Candle],
        tick: Tick,
        h1_candles: Optional[list[Candle]] = None,
        check_news: bool = True,
        eur_candles: Optional[list[Candle]] = None,
        jpy_candles: Optional[list[Candle]] = None,
        h4_candles: Optional[list[Candle]] = None,
    ) -> MarketView:
        """تحلیل کامل بازار از داده‌های کندل، تیک و تقویم اقتصادی."""
        if len(candles) < 30:
            return MarketView(
                trend="ranging", trend_strength=0.0, atr=0.0,
                spread=tick.spread, last_price=tick.mid,
                support=0.0, resistance=0.0,
                notes="insufficient_candles",
            )

        closes = [c.close for c in candles]
        highs = [c.high for c in candles]
        lows = [c.low for c in candles]

        # ۱. روند تکنیکال: شیب و تقاطع EMA سریع vs کند
        ema_fast = _ema(closes, 20)
        ema_slow = _ema(closes, 50)
        last_close = closes[-1]

        if ema_fast > ema_slow and last_close > ema_slow:
            trend = "bullish"
        elif ema_fast < ema_slow and last_close < ema_slow:
            trend = "bearish"
        else:
            trend = "ranging"

        # قدرت روند
        span = max(ema_slow, 1.0)
        strength = min(1.0, abs(ema_fast - ema_slow) / (span * 0.005))

        # نوسان ATR (14)
        atr = _atr(candles, 14)

        # سطوح حمایت و مقاومت کلاسیک
        support = min(lows[-50:]) if len(lows) >= 50 else min(lows)
        resistance = max(highs[-50:]) if len(highs) >= 50 else max(highs)

        # ۲. تحلیل ساختار هوشمند SMC/ICT
        smc_view = self.smc.analyze(candles, h1_candles)

        # ۳. محاسبه RSI و واگرایی مومنتوم (RSI Divergence)
        rsi_series = _rsi_series(closes, period=14)
        current_rsi = round(rsi_series[-1], 2) if rsi_series else 50.0
        div_type, div_strength = detect_rsi_divergence(highs, lows, rsi_series, window=30)

        # ۴. بررسی وضعیت اخبار داغ اقتصادی
        news_blackout = False
        news_reason = ""
        if check_news:
            news_blackout, news_reason = self.news.is_blackout()

        # ۵. وضعیت بین‌بازاری شاخص دلار (DXY Proxy)
        usd_bias = self.calculate_usd_bias(eur_candles, jpy_candles)

        # ۶. روند ماژور تایم‌فریم ۴ ساعته (H4 Macro Trend)
        h4_bias = "NEUTRAL"
        if h4_candles and len(h4_candles) >= 20:
            h4_closes = [c.close for c in h4_candles]
            h4_e20 = _ema(h4_closes, 20)
            h4_e50 = _ema(h4_closes, 50)
            if h4_closes[-1] > h4_e20 > h4_e50:
                h4_bias = "BULLISH"
            elif h4_closes[-1] < h4_e20 < h4_e50:
                h4_bias = "BEARISH"

        notes = f"ema20={ema_fast:.2f} ema50={ema_slow:.2f} rsi={current_rsi:.1f} div={div_type or 'none'} usd={usd_bias} h4={h4_bias} smc_bias={smc_view.bias} kz={smc_view.killzone}"

        return MarketView(
            trend=trend,
            trend_strength=round(strength, 3),
            atr=round(atr, 2),
            spread=tick.spread,
            last_price=tick.mid,
            support=round(support, 2),
            resistance=round(resistance, 2),
            rsi=current_rsi,
            divergence=div_type,
            div_strength=div_strength,
            usd_bias=usd_bias,
            h4_bias=h4_bias,
            smc=smc_view,
            news_blackout=news_blackout,
            news_reason=news_reason,
            notes=notes,
        )

    # ── ساخت Plan از تحلیل خودکار (Hybrid Trend + SMC) ───

    def plan_from_analysis(
        self,
        candles: list[Candle],
        view: MarketView,
        timeframe: str = "M15",
        h1_candles: Optional[list[Candle]] = None,
        h4_candles: Optional[list[Candle]] = None,
    ) -> Optional[Plan]:
        """ساخت پلن ورود بر مبنای تلفیق ستاپ روند-EMA و تاییدیه SMC/ICT."""
        # فیلتر ۱: مسدود بودن در زمان اخبار داغ
        if view.news_blackout:
            log.info("تحلیل خودکار رد شد: %s", view.news_reason)
            return None

        if len(candles) < 60 or view.atr <= 0:
            return None

        # b248: فیلتر کف قدرت روند — وتوی ورود در فاز رنج بدون روند
        trend_floor = ENGINE_CFG.analysis_trend_strength_floor
        if view.trend_strength < trend_floor:
            log.info("تحلیل خودکار رد شد: قدرت روند ضعیف است (%.2f < %.2f) — بازار در فاز رنج", view.trend_strength, trend_floor)
            return None

        closes = [c.close for c in candles[-60:]]
        e20 = _ema(closes, 20)
        e50 = _ema(closes, 50)
        last = closes[-1]

        # تشخیص جهت اولیه از EMA
        if last > e20 > e50:
            side = Side.BUY
        elif last < e20 < e50:
            side = Side.SELL
        else:
            return None

        # فیلتر ۲: هماهنگی با روند تایم‌فریم بالاتر (H1 Trend Filter)
        if h1_candles and len(h1_candles) >= 30:
            h1_closes = [c.close for c in h1_candles]
            h1_e20 = _ema(h1_closes, 20)
            h1_e50 = _ema(h1_closes, 50)
            e20_prev = _ema(h1_closes[:-3], 20)
            is_h1_bull = (h1_closes[-1] > max(h1_e20, h1_e50) and h1_e20 >= e20_prev) or (h1_closes[-1] > h1_e20 > h1_e50)
            is_h1_bear = (h1_closes[-1] < min(h1_e20, h1_e50) and h1_e20 <= e20_prev) or (h1_closes[-1] < h1_e20 < h1_e50)
            if side == Side.SELL and is_h1_bull:
                log.info("تحلیل خودکار رد شد: فروش در M15 در تضاد با روند صعودی قدرتمند H1")
                return None
            if side == Side.BUY and is_h1_bear:
                log.info("تحلیل خودکار رد شد: خرید در M15 در تضاد با روند نزولی قدرتمند H1")
                return None

        # فیلتر روند ماژور ۴ ساعته (H4 Macro Trend Filter)
        if h4_candles and len(h4_candles) >= 20:
            h4_closes = [c.close for c in h4_candles]
            h4_e20 = _ema(h4_closes, 20)
            h4_e50 = _ema(h4_closes, 50)
            if side == Side.SELL and h4_closes[-1] > h4_e20 > h4_e50:
                log.info("تحلیل خودکار رد شد: فروش در M15 در تضاد با روند صعودی ماژور H4")
                return None
            if side == Side.BUY and h4_closes[-1] < h4_e20 < h4_e50:
                log.info("تحلیل خودکار رد شد: خرید در M15 در تضاد با روند نزولی ماژور H4")
                return None

        # فیلتر ۲: عدم تعقیب قیمت امتدادیافته (Anti-Chasing Mean Reversion Filter)
        dist_to_mean = abs(last - e20)
        anti_chase = ENGINE_CFG.anti_chase_atr_mult * view.atr
        if dist_to_mean > anti_chase:
            log.info("تحلیل خودکار رد شد: قیمت امتداد یافته (فاصله از EMA20: %.2f > ATR %.2f) — در انتظار پولبک", dist_to_mean, anti_chase)
            return None

        # فیلتر ۳: قانون طلایی اسمارت مانی (SMC Strict Premium/Discount Rule)
        # B4: همان کتاب قانون واحد — این مسیر سخت‌گیرانه‌ترین آستانه (equilibrium) را دارد
        if view.smc is not None:
            pd_veto = premium_discount_veto(
                side, view.smc, ENGINE_CFG.equilibrium_fib, ENGINE_CFG.equilibrium_fib
            )
            if pd_veto == "premium":
                log.info("تحلیل رد شد: خرید در ناحیه گران (Premium fib=%.2f > %.2f) خلاف اصول نقدینگی SMC", view.smc.fib_level, ENGINE_CFG.equilibrium_fib)
                return None
            if pd_veto == "discount":
                log.info("تحلیل رد شد: فروش در ناحیه ارزان (Discount fib=%.2f < %.2f) خلاف اصول نقدینگی SMC", view.smc.fib_level, ENGINE_CFG.equilibrium_fib)
                return None

        entry = view.last_price

        # فیلتر ۴: سد حمایت و مقاومت کلیدی (جلوگیری از ورود مستقیم به دیواره حمایت/مقاومت متراکم)
        sr_wall = view.atr * ENGINE_CFG.sr_wall_atr_mult
        if side == Side.SELL and view.support > 0:
            dist_to_sup = entry - view.support
            if 0 < dist_to_sup < sr_wall:
                log.info("تحلیل خودکار رد شد: قیمت در آستانه برخورد به کف حمایت (%.2f) است — فاصله: %.2f", view.support, dist_to_sup)
                return None
        if side == Side.BUY and view.resistance > 0:
            dist_to_res = view.resistance - entry
            if 0 < dist_to_res < sr_wall:
                log.info("تحلیل خودکار رد شد: قیمت در آستانه برخورد به سقف مقاومت (%.2f) است — فاصله: %.2f", view.resistance, dist_to_res)
                return None
        recent_window = candles[-10:]
        buffer = round(view.atr * ENGINE_CFG.sl_buffer_atr_mult, 2)

        # استاپ‌لاس ساختاری پشت پیووت سوینگ ۱۰ کندل اخیر با کف ایمنی ۱.۵ برابر ATR
        max_stop_dist = view.atr * ENGINE_CFG.analysis_max_stop_atr_mult
        if side == Side.BUY:
            swing_low = min(c.low for c in recent_window)
            sl = min(swing_low - buffer, entry - view.atr * SL_ATR_MULT)
            if (entry - sl) > max_stop_dist:
                sl = entry - max_stop_dist
            sl = round(sl, 2)
            tp = round(entry + abs(entry - sl) * ENGINE_CFG.analysis_tp_rr_mult, 2)
        else:
            swing_high = max(c.high for c in recent_window)
            sl = max(swing_high + buffer, entry + view.atr * SL_ATR_MULT)
            if (sl - entry) > max_stop_dist:
                sl = entry + max_stop_dist
            sl = round(sl, 2)
            tp = round(entry - abs(sl - entry) * ENGINE_CFG.analysis_tp_rr_mult, 2)

        if entry <= 0 or sl <= 0:
            return None

        # ارزیابی گرید کیفی ستاپ بر اساس همگرایی فاکتورها (Confluence)
        grade = self._grade_analysis_setup(side, view)
        if grade in (SetupGrade.C, SetupGrade.D):
            # ستاپ‌های ضعیف اجازه عبور ندارند
            return None

        rr = round(abs(entry - tp) / max(0.1, abs(entry - sl)), 2)

        reasoning = (
            f"trend={view.trend} str={view.trend_strength:.2f} atr={view.atr:.2f} "
            f"zone={view.smc.zone.value if view.smc else 'N/A'} "
            f"kz={view.smc.killzone if view.smc else 'N/A'}"
        )

        return Plan(
            plan_id=f"auto-{int(candles[-1].time)}",
            symbol="XAUUSD",
            side=side,
            entry_price=round(entry, 2),
            stop_loss=round(sl, 2),
            take_profit=tp,
            volume=0.0,  # توسط دروازه ریسک تعیین می‌شود
            grade=grade,
            source="analysis",
            timeframe=timeframe,
            rr=rr,
            confidence=view.smc.confidence if view.smc else 0.6,
            reasoning=reasoning,
        )

    # ── ساخت Plan از ستاپ‌های سازمانی SMC/ICT (Grade A+) ──

    def plan_from_smc(
        self,
        candles: list[Candle],
        view: MarketView,
        h1_candles: Optional[list[Candle]] = None,
        timeframe: str = "M15",
        h4_candles: Optional[list[Candle]] = None,
        enable_judas: bool = True,
    ) -> Optional[Plan]:
        """پوشش نازک: هستهٔ ساخت پلن + دروازه‌های اختیاری رژیم/تأیید (b270/b271)."""
        plan = self._plan_from_smc_core(candles, view, h1_candles, timeframe, h4_candles, enable_judas)
        if plan is None:
            return plan

        # b271: تأیید شکار نقدینگی (Liquidity Sweep) هم‌جهت با پلن
        if ENGINE_CFG.require_sweep_confirm:
            sw = getattr(getattr(view, "smc", None), "sweep", None)
            want = "LOW" if plan.side == Side.BUY else "HIGH"
            if sw is None or not sw.swept or sw.side != want:
                log.info("ستاپ SMC رد شد: تأیید شکار نقدینگی موجود نیست (side=%s)", plan.side.value)
                return None

        # b271: هم‌جهتی با روند H1
        if ENGINE_CFG.require_h1_align:
            h1b = _h1_bias(h1_candles)
            if (plan.side == Side.BUY and h1b == "BEARISH") or (plan.side == Side.SELL and h1b == "BULLISH"):
                log.info("ستاپ SMC رد شد: خلاف روند H1 (side=%s h1=%s)", plan.side.value, h1b)
                return None

        if not ENGINE_CFG.counter_h4_veto:
            return plan
        bias = getattr(view, "h4_bias", "NEUTRAL")
        if bias == "NEUTRAL" and h4_candles and len(h4_candles) >= 20:
            cl = [c.close for c in h4_candles]
            e20, e50 = _ema(cl, 20), _ema(cl, 50)
            if cl[-1] > e20 > e50:
                bias = "BULLISH"
            elif cl[-1] < e20 < e50:
                bias = "BEARISH"
        if (plan.side == Side.BUY and bias == "BEARISH") or (plan.side == Side.SELL and bias == "BULLISH"):
            log.info("ستاپ SMC رد شد: خلاف روند ماژور H4 (side=%s h4=%s)", plan.side.value, bias)
            return None
        return plan

    def _plan_from_smc_core(
        self,
        candles: list[Candle],
        view: MarketView,
        h1_candles: Optional[list[Candle]] = None,
        timeframe: str = "M15",
        h4_candles: Optional[list[Candle]] = None,
        enable_judas: bool = True,
    ) -> Optional[Plan]:
        """ساخت ستاپ‌های اختصاصی و سازمانی پرایس‌اکشن هوشمند SMC/ICT (گرید A+)."""
        if view.news_blackout or not view.smc or len(candles) < 30:
            return None

        # فیلتر فاز رنج مرده (Dead Range Filter): وتوی ورود ستاپ‌های خودکار در رنج‌های فلت بدون جهت
        if view.trend == "ranging" and view.trend_strength < ENGINE_CFG.dead_range_strength_max:
            log.info("ستاپ SMC رد شد: بازار در فاز رنج مرده یا شتاب ضعیف (str=%.2f < %.2f)", view.trend_strength, ENGINE_CFG.dead_range_strength_max)
            return None

        # فیلتر ساعات پرریسک نوسانی و اخبار کلان (12, 15, 18, 20 UTC)
        if candles[-1].time > 100000000:
            t_utc = int(candles[-1].time // 3600 % 24)
            if t_utc in ENGINE_CFG.high_risk_hours_utc:
                log.info("ستاپ SMC رد شد: ساعت پرریسک اقتصادی یا افت نقدینگی (%02d:00 UTC)", t_utc)
                return None

        entry = view.last_price
        smc = view.smc
        buffer = round(view.atr * ENGINE_CFG.sl_buffer_atr_mult, 2)
        sl_buf_buy = max(round(view.atr * ENGINE_CFG.sl_buffer_atr_mult_wide, 2), ENGINE_CFG.sl_buffer_min_points)
        sl_buf_sell = max(round(view.atr * ENGINE_CFG.sl_buffer_atr_mult_wide, 2), ENGINE_CFG.sl_buffer_min_points) + round(view.spread, 2)

        # هماهنگی با روند کلان تایم‌فریم بالاتر (H1 Trend Filter)
        h1_bias = "NEUTRAL"
        if h1_candles and len(h1_candles) >= 30:
            h1_closes = [c.close for c in h1_candles]
            h1_e20 = _ema(h1_closes, 20)
            h1_e50 = _ema(h1_closes, 50)
            e20_prev = _ema(h1_closes[:-3], 20)
            if (h1_closes[-1] > max(h1_e20, h1_e50) and h1_e20 >= e20_prev) or (h1_closes[-1] > h1_e20 > h1_e50):
                h1_bias = "BULLISH"
            elif (h1_closes[-1] < min(h1_e20, h1_e50) and h1_e20 <= e20_prev) or (h1_closes[-1] < h1_e20 < h1_e50):
                h1_bias = "BEARISH"

        h4_bias = view.h4_bias if hasattr(view, "h4_bias") else "NEUTRAL"
        if h4_bias == "NEUTRAL" and h4_candles and len(h4_candles) >= 20:
            h4_closes = [c.close for c in h4_candles]
            h4_e20 = _ema(h4_closes, 20)
            h4_e50 = _ema(h4_closes, 50)
            if h4_closes[-1] > h4_e20 > h4_e50:
                h4_bias = "BULLISH"
            elif h4_closes[-1] < h4_e20 < h4_e50:
                h4_bias = "BEARISH"

        # اجماع جهت‌نمای چندگانه (Multi-Timeframe Trend Consensus)
        consensus_str = ENGINE_CFG.consensus_trend_strength_min
        bullish_signals = (
            (1 if view.trend == "bullish" else 0) +
            (1 if view.trend_strength >= consensus_str and view.trend == "bullish" else 0) +
            (1 if (smc.bias == "bullish" or getattr(smc, "trend", "") == "bullish") else 0) +
            (1 if h1_bias == "BULLISH" else 0) +
            (1 if h4_bias == "BULLISH" else 0)
        )
        bearish_signals = (
            (1 if view.trend == "bearish" else 0) +
            (1 if view.trend_strength >= consensus_str and view.trend == "bearish" else 0) +
            (1 if (smc.bias == "bearish" or getattr(smc, "trend", "") == "bearish") else 0) +
            (1 if h1_bias == "BEARISH" else 0) +
            (1 if h4_bias == "BEARISH" else 0)
        )

        is_overall_bullish = bullish_signals >= 2 and bearish_signals == 0
        is_overall_bearish = bearish_signals >= 2 and bullish_signals == 0

        # ── ۱. ستاپ فوق‌العاده بازگشتی RTM Quasimodo (QML - گرید ممتاز ۶۸٪ وین‌ریت) ──
        if smc.qml is not None:
            qml = smc.qml
            retesting_qml = abs(entry - qml.level) <= view.atr * ENGINE_CFG.qml_retest_atr_mult
            last_c = candles[-1]
            c_range = max(0.01, last_c.high - last_c.low)
            upper_wick = last_c.high - max(last_c.open, last_c.close)
            lower_wick = min(last_c.open, last_c.close) - last_c.low
            is_bullish_thrust = (last_c.close > last_c.open) and ((last_c.close - last_c.open) > view.atr * ENGINE_CFG.thrust_body_atr_mult) and (upper_wick < c_range * ENGINE_CFG.thrust_wick_range_frac)
            is_bearish_thrust = (last_c.close < last_c.open) and ((last_c.open - last_c.close) > view.atr * ENGINE_CFG.thrust_body_atr_mult) and (lower_wick < c_range * ENGINE_CFG.thrust_wick_range_frac)

            if qml.qml_type == "BEARISH_QML" and retesting_qml:
                if is_bullish_thrust:
                    log.info("ستاپ QML رد شد: کندل نفوذ صعودی قدرتمند بدون شادو ریجکشن در شانه چپ")
                elif is_overall_bullish or h1_bias == "BULLISH":
                    log.info("ستاپ QML رد شد: فروش در تضاد با اجماع صعودی قدرتمند بازار")
                else:
                    min_stop = round(view.atr * ENGINE_CFG.smc_min_stop_atr_mult, 2)
                    max_stop = round(view.atr * ENGINE_CFG.rtm_max_stop_atr_mult, 2)
                    sl = round(qml.invalidation + sl_buf_sell, 2)
                    if (sl - entry) < min_stop:
                        sl = round(entry + min_stop, 2)
                    if (sl - entry) <= max_stop:
                        tp = round(min(qml.target, entry - (sl - entry) * ENGINE_CFG.rtm_tp_rr_mult), 2)
                        rr = round(abs(entry - tp) / max(0.1, abs(sl - entry)), 2)
                        return Plan(
                            plan_id=f"rtm-qml-{int(candles[-1].time)}",
                            symbol="XAUUSD",
                            side=Side.SELL,
                            entry_price=round(entry, 2),
                            stop_loss=sl,
                            take_profit=tp,
                            volume=0.0,
                            grade=SetupGrade.A,
                            source="rtm_qml",
                            timeframe=timeframe,
                            rr=rr,
                            confidence=0.94,
                            reasoning=f"RTM Quasimodo (QML) Bearish: پولبک به شانه چپ {qml.level:,.2f} پس از شکار سقف {qml.invalidation:,.2f}",
                        )

            elif qml.qml_type == "BULLISH_QML" and retesting_qml:
                if is_bearish_thrust:
                    log.info("ستاپ QML رد شد: کندل ریزش سنگین نزولی بدون شادو ریجکشن در شانه چپ")
                elif is_overall_bearish or h1_bias == "BEARISH":
                    log.info("ستاپ QML رد شد: خرید در تضاد با اجماع نزولی قدرتمند بازار")
                else:
                    min_stop = round(view.atr * ENGINE_CFG.smc_min_stop_atr_mult, 2)
                    max_stop = round(view.atr * ENGINE_CFG.rtm_max_stop_atr_mult, 2)
                    sl = round(qml.invalidation - sl_buf_buy, 2)
                    if (entry - sl) < min_stop:
                        sl = round(entry - min_stop, 2)
                    if (entry - sl) <= max_stop:
                        tp = round(max(qml.target, entry + (entry - sl) * ENGINE_CFG.rtm_tp_rr_mult), 2)
                        rr = round(abs(tp - entry) / max(0.1, abs(entry - sl)), 2)
                        return Plan(
                            plan_id=f"rtm-qml-{int(candles[-1].time)}",
                            symbol="XAUUSD",
                            side=Side.BUY,
                            entry_price=round(entry, 2),
                            stop_loss=sl,
                            take_profit=tp,
                            volume=0.0,
                            grade=SetupGrade.A,
                            source="rtm_qml",
                            timeframe=timeframe,
                            rr=rr,
                            confidence=0.94,
                            reasoning=f"RTM Quasimodo (QML) Bullish: پولبک به شانه چپ {qml.level:,.2f} پس از شکار کف {qml.invalidation:,.2f}",
                        )

        # ── ۲. ستاپ شکار نقدینگی سشن آسیا (Judas Swing) ──
        if enable_judas and smc.judas_swing == "BEARISH_JUDAS":
            if is_overall_bullish or h1_bias == "BULLISH":
                log.info("ستاپ SMC رد شد: فروش Judas در تضاد با روند صعودی قدرتمند H1")
            else:
                sweep_ref = max(candles[-1].high, smc.asia_high) if smc.asia_high > 0 else smc.swing_high
                sl = round(sweep_ref + buffer, 2)
                min_stop = round(view.atr * ENGINE_CFG.smc_min_stop_atr_mult, 2)
                max_stop = round(view.atr * ENGINE_CFG.smc_max_stop_atr_mult, 2)
                if (sl - entry) < min_stop:
                    sl = round(entry + min_stop, 2)
                if (sl - entry) <= max_stop:
                    tp = _pick_tp(Side.SELL, entry, sl, ENGINE_CFG.rtm_tp_rr_mult, view, smc)
                    rr = round(abs(entry - tp) / max(0.1, abs(sl - entry)), 2)
                    return Plan(
                        plan_id=f"smc-judas-{int(candles[-1].time)}",
                        symbol="XAUUSD",
                        side=Side.SELL,
                        entry_price=round(entry, 2),
                        stop_loss=sl,
                        take_profit=tp,
                        volume=0.0,
                        grade=SetupGrade.A,
                        source="smc_judas",
                        timeframe=timeframe,
                        rr=rr,
                        confidence=0.92,
                        reasoning=f"Judas Swing: شکار سقف آسیا ({smc.asia_high or smc.swing_high}) در آغاز لندن و برگشت نزولی",
                    )

        elif enable_judas and smc.judas_swing == "BULLISH_JUDAS":
            if is_overall_bearish or h1_bias == "BEARISH":
                log.info("ستاپ SMC رد شد: خرید Judas در تضاد با روند نزولی قدرتمند H1")
            else:
                sweep_ref = min(candles[-1].low, smc.asia_low) if smc.asia_low > 0 else smc.swing_low
                sl = round(sweep_ref - buffer, 2)
                min_stop = round(view.atr * ENGINE_CFG.smc_min_stop_atr_mult, 2)
                max_stop = round(view.atr * ENGINE_CFG.smc_max_stop_atr_mult, 2)
                if (entry - sl) < min_stop:
                    sl = round(entry - min_stop, 2)
                if (entry - sl) <= max_stop:
                    tp = _pick_tp(Side.BUY, entry, sl, ENGINE_CFG.rtm_tp_rr_mult, view, smc)
                    rr = round(abs(tp - entry) / max(0.1, abs(entry - sl)), 2)
                    return Plan(
                        plan_id=f"smc-judas-{int(candles[-1].time)}",
                        symbol="XAUUSD",
                        side=Side.BUY,
                        entry_price=round(entry, 2),
                        stop_loss=sl,
                        take_profit=tp,
                        volume=0.0,
                        grade=SetupGrade.A,
                        source="smc_judas",
                        timeframe=timeframe,
                        rr=rr,
                        confidence=0.92,
                        reasoning=f"Judas Swing: شکار کف آسیا ({smc.asia_low or smc.swing_low}) در آغاز لندن و برگشت صعودی",
                    )

        # ── ۲. ستاپ برخورد به اردر بلاک میتیگیت‌نشده (Order Block Mitigation) ──
        unmitigated_obs = [ob for ob in smc.unmitigated_obs if not ob.mitigated]
        if unmitigated_obs:
            last_c = candles[-1]
            n_candles = len(candles)
            for ob in unmitigated_obs[::-1]:
                # اردر بلاک نباید در کندل جاری یا بلافاصله قبل از آن تشکیل شده باشد
                if ob.bar_index + 1 >= n_candles - 1:
                    continue

                # فیلتر ساعات کم‌حجم لندن فیکس / بعدازظهر نیویورک برای Order Block (ساعت ۱۷ UTC)
                if candles[-1].time > 100000000:
                    t_utc = int(candles[-1].time // 3600 % 24)
                    if t_utc in ENGINE_CFG.ob_blocked_hours_utc:
                        continue

                allow_buy_ob = (is_overall_bullish or (view.trend == "bullish" and h1_bias != "BEARISH")) or smc.zone == ZoneType.DISCOUNT
                allow_sell_ob = (is_overall_bearish or (view.trend == "bearish" and h1_bias != "BULLISH")) or smc.zone == ZoneType.PREMIUM

                if ob.ob_type.value == "BULLISH" and allow_buy_ob:
                    if is_overall_bearish or h1_bias == "BEARISH" or smc.bias == "bearish":
                        log.info("ستاپ SMC رد شد: خرید Order Block در تضاد با روند نزولی بازار")
                        continue
                    if premium_discount_veto(
                        Side.BUY, smc, ENGINE_CFG.extreme_premium_fib, ENGINE_CFG.extreme_discount_fib
                    ) == "premium":
                        log.info("ستاپ SMC رد شد: خرید Order Block در سقف رنج (Fib %.2f) پرریسک است", smc.fib_level)
                        continue
                    if (ob.bottom - buffer <= entry <= ob.top + buffer) and last_c.low <= ob.top and last_c.close >= ob.midpoint:
                        min_stop = round(view.atr * ENGINE_CFG.smc_min_stop_atr_mult, 2)
                        max_stop = round(view.atr * ENGINE_CFG.smc_max_stop_atr_mult, 2)
                        sl = round(ob.bottom - sl_buf_buy, 2)
                        if (entry - sl) < min_stop:
                            sl = round(entry - min_stop, 2)
                        if (entry - sl) <= max_stop:
                            tp = _pick_tp(Side.BUY, entry, sl, ENGINE_CFG.smc_tp_rr_mult, view, smc)
                            rr = round(abs(tp - entry) / max(0.1, abs(entry - sl)), 2)
                            return Plan(
                                plan_id=f"smc-ob-{int(candles[-1].time)}",
                                symbol="XAUUSD",
                                side=Side.BUY,
                                entry_price=round(entry, 2),
                                stop_loss=sl,
                                take_profit=tp,
                                volume=0.0,
                                grade=SetupGrade.A,
                                source="smc_ob",
                                timeframe=timeframe,
                                rr=rr,
                                confidence=0.88,
                                reasoning=f"Bullish Order Block در روند صعودی ({ob.bottom}-{ob.top})",
                            )

                elif ob.ob_type.value == "BEARISH" and allow_sell_ob:
                    if is_overall_bullish or h1_bias == "BULLISH" or smc.bias == "bullish":
                        log.info("ستاپ SMC رد شد: فروش Order Block در تضاد با روند صعودی بازار")
                        continue
                    if premium_discount_veto(
                        Side.SELL, smc, ENGINE_CFG.extreme_premium_fib, ENGINE_CFG.extreme_discount_fib
                    ) == "discount":
                        log.info("ستاپ SMC رد شد: فروش Order Block در کف رنج (Fib %.2f) پرریسک است", smc.fib_level)
                        continue
                    if (ob.bottom - buffer <= entry <= ob.top + buffer) and last_c.high >= ob.bottom and last_c.close <= ob.midpoint:
                        min_stop = round(view.atr * ENGINE_CFG.smc_min_stop_atr_mult, 2)
                        max_stop = round(view.atr * ENGINE_CFG.smc_max_stop_atr_mult, 2)
                        sl = round(ob.top + sl_buf_sell, 2)
                        if (sl - entry) < min_stop:
                            sl = round(entry + min_stop, 2)
                        if (sl - entry) <= max_stop:
                            tp = _pick_tp(Side.SELL, entry, sl, ENGINE_CFG.smc_tp_rr_mult, view, smc)
                            rr = round(abs(entry - tp) / max(0.1, abs(sl - entry)), 2)
                            return Plan(
                                plan_id=f"smc-ob-{int(candles[-1].time)}",
                                symbol="XAUUSD",
                                side=Side.SELL,
                                entry_price=round(entry, 2),
                                stop_loss=sl,
                                take_profit=tp,
                                volume=0.0,
                                grade=SetupGrade.A,
                                source="smc_ob",
                                timeframe=timeframe,
                                rr=rr,
                                confidence=0.88,
                                reasoning=f"Bearish Order Block در ناحیه گران ({ob.bottom}-{ob.top})",
                            )

        # ── ۴. ستاپ شکست ساختار و ادامه روند RTM (Failure to Return - FTR) ──
        if smc.unmitigated_ftrs:
            last_c = candles[-1]
            for ftr in smc.unmitigated_ftrs[::-1]:
                if ftr.ftr_type == "DEMAND_FTR" and smc.zone == ZoneType.DISCOUNT:
                    if last_c.low <= ftr.base_top and last_c.close >= ftr.base_bottom:
                        if h1_bias != "BEARISH":
                            min_stop = round(view.atr * ENGINE_CFG.smc_min_stop_atr_mult, 2)
                            max_stop = round(view.atr * ENGINE_CFG.smc_max_stop_atr_mult, 2)
                            sl = round(ftr.base_bottom - sl_buf_buy, 2)
                            if (entry - sl) < min_stop:
                                sl = round(entry - min_stop, 2)
                            if (entry - sl) <= max_stop:
                                tp = _pick_tp(Side.BUY, entry, sl, ENGINE_CFG.rtm_tp_rr_mult, view, smc)
                                rr = round(abs(tp - entry) / max(0.1, abs(entry - sl)), 2)
                                return Plan(
                                    plan_id=f"rtm-ftr-{int(candles[-1].time)}",
                                    symbol="XAUUSD",
                                    side=Side.BUY,
                                    entry_price=round(entry, 2),
                                    stop_loss=sl,
                                    take_profit=tp,
                                    volume=0.0,
                                    grade=SetupGrade.A,
                                    source="rtm_ftr",
                                    timeframe=timeframe,
                                    rr=rr,
                                    confidence=0.90,
                                    reasoning=f"RTM Demand FTR: تست بیس پس از شکست سطح {ftr.broken_level:,.2f}",
                                )

                elif ftr.ftr_type == "SUPPLY_FTR" and smc.zone == ZoneType.PREMIUM:
                    if last_c.high >= ftr.base_bottom and last_c.close <= ftr.base_top:
                        if h1_bias != "BULLISH":
                            min_stop = round(view.atr * ENGINE_CFG.smc_min_stop_atr_mult, 2)
                            max_stop = round(view.atr * ENGINE_CFG.smc_max_stop_atr_mult, 2)
                            sl = round(ftr.base_top + sl_buf_sell, 2)
                            if (sl - entry) < min_stop:
                                sl = round(entry + min_stop, 2)
                            if (sl - entry) <= max_stop:
                                tp = _pick_tp(Side.SELL, entry, sl, ENGINE_CFG.rtm_tp_rr_mult, view, smc)
                                rr = round(abs(entry - tp) / max(0.1, abs(sl - entry)), 2)
                                return Plan(
                                    plan_id=f"rtm-ftr-{int(candles[-1].time)}",
                                    symbol="XAUUSD",
                                    side=Side.SELL,
                                    entry_price=round(entry, 2),
                                    stop_loss=sl,
                                    take_profit=tp,
                                    volume=0.0,
                                    grade=SetupGrade.A,
                                    source="rtm_ftr",
                                    timeframe=timeframe,
                                    rr=rr,
                                    confidence=0.90,
                                    reasoning=f"RTM Supply FTR: تست بیس پس از شکست سطح {ftr.broken_level:,.2f}",
                                )

        # ── ۵. ستاپ برخورد به شکاف ارزش منصفانه (Fair Value Gap - FVG Retest) ──
        unfilled_fvgs = [f for f in smc.unfilled_fvgs if not f.filled]
        if unfilled_fvgs and (view.trend != "ranging" or is_overall_bullish or is_overall_bearish or view.trend_strength >= ENGINE_CFG.fvg_ranging_strength_min):
            # فیلتر ساعات کم‌حجم و رنج نوسانی آسیا برای FVG ادامه‌دهنده (ساعات ۰۲، ۰۳، ۰۴ UTC)
            if candles[-1].time > 100000000:
                t_utc = int(candles[-1].time // 3600 % 24)
                if t_utc in ENGINE_CFG.fvg_blocked_hours_utc:
                    return None

            last_c = candles[-1]
            n_candles = len(candles)
            for fvg in unfilled_fvgs[::-1]:
                # شکاف نباید در کندل جاری یا بلافاصله قبل از آن تشکیل شده باشد (جلوگیری از ورود زودهنگام روی کندل ضربه‌ای)
                if fvg.bar_index + 1 >= n_candles - 1:
                    continue

                # در فاز رنج، شتاب روند باید حداقل ۰.۲۰ باشد تا مانع گیرافتادن در تله‌های نقدینگی شود
                if view.trend == "ranging" and view.trend_strength < ENGINE_CFG.fvg_ranging_strength_veto:
                    continue

                allow_buy_fvg = (is_overall_bullish or (view.is_trending and view.trend == "bullish" and h1_bias != "BEARISH")) or smc.zone == ZoneType.DISCOUNT
                allow_sell_fvg = (is_overall_bearish or (view.is_trending and view.trend == "bearish" and h1_bias != "BULLISH")) or smc.zone == ZoneType.PREMIUM

                if fvg.fvg_type.value == "BULLISH" and allow_buy_fvg:
                    # b271: فیلتر کیفیت گپ — حداقل ارتفاع و هم‌گرایی H1
                    if (fvg.top - fvg.bottom) < view.atr * ENGINE_CFG.fvg_min_height_atr:
                        log.info("ستاپ FVG رد شد: ارتفاع گپ کمتر از %.2f×ATR", ENGINE_CFG.fvg_min_height_atr)
                        continue
                    if ENGINE_CFG.fvg_h1_confluence and not _zone_overlaps(
                            _h1_fvg_zones(h1_candles), "BULLISH", fvg.bottom, fvg.top):
                        log.info("ستاپ FVG رد شد: بدون هم‌گرایی گپ H1")
                        continue
                    if is_overall_bearish or h1_bias == "BEARISH" or view.trend == "bearish" or smc.bias == "bearish":
                        log.info("ستاپ SMC رد شد: خرید FVG در تضاد با روند نزولی بازار")
                        continue
                    if premium_discount_veto(
                        Side.BUY, smc, ENGINE_CFG.extreme_premium_fib, ENGINE_CFG.extreme_discount_fib
                    ) == "premium":
                        log.info("ستاپ SMC رد شد: خرید FVG در سقف رنج (Fib %.2f) پرریسک است", smc.fib_level)
                        continue
                    # b272: ورود فقط با نفوذ به عمق مشخصی از گپ (ورود با تخفیف بیشتر، استاپ کوتاه‌تر)
                    if ENGINE_CFG.fvg_min_depth > 0 and last_c.low > fvg.top - ENGINE_CFG.fvg_min_depth * (fvg.top - fvg.bottom):
                        log.info("ستاپ FVG رد شد: نفوذ قیمت به عمق %.0f%% گپ نرسید", 100 * ENGINE_CFG.fvg_min_depth)
                        continue
                    # b247: Consequent Encroachment 50% و ورود در مجاورت گپ بدون تعقیب قیمت در اوج
                    if (fvg.bottom <= entry <= fvg.top + buffer) and last_c.low <= fvg.top and last_c.close >= fvg.midpoint:
                        min_stop = round(view.atr * ENGINE_CFG.smc_min_stop_atr_mult, 2)
                        max_stop = round(view.atr * ENGINE_CFG.smc_max_stop_atr_mult, 2)
                        sl = round(fvg.bottom - sl_buf_buy, 2)
                        if (entry - sl) < min_stop:
                            sl = round(entry - min_stop, 2)
                        if (entry - sl) <= max_stop:
                            tp = _pick_tp(Side.BUY, entry, sl, ENGINE_CFG.smc_tp_rr_mult, view, smc)
                            rr = round(abs(tp - entry) / max(0.1, abs(entry - sl)), 2)
                            return Plan(
                                plan_id=f"smc-fvg-{int(candles[-1].time)}",
                                symbol="XAUUSD",
                                side=Side.BUY,
                                entry_price=round(entry, 2),
                                stop_loss=sl,
                                take_profit=tp,
                                volume=0.0,
                                grade=SetupGrade.A,
                                source="smc_fvg",
                                timeframe=timeframe,
                                rr=rr,
                                confidence=0.90,
                                reasoning=f"SMC Bullish FVG Continuation: تست عدم تعادل نقدینگی [{fvg.bottom:,.2f} - {fvg.top:,.2f}]",
                            )

                elif fvg.fvg_type.value == "BEARISH" and allow_sell_fvg:
                    # b271: فیلتر کیفیت گپ — حداقل ارتفاع و هم‌گرایی H1
                    if (fvg.top - fvg.bottom) < view.atr * ENGINE_CFG.fvg_min_height_atr:
                        log.info("ستاپ FVG رد شد: ارتفاع گپ کمتر از %.2f×ATR", ENGINE_CFG.fvg_min_height_atr)
                        continue
                    if ENGINE_CFG.fvg_h1_confluence and not _zone_overlaps(
                            _h1_fvg_zones(h1_candles), "BEARISH", fvg.bottom, fvg.top):
                        log.info("ستاپ FVG رد شد: بدون هم‌گرایی گپ H1")
                        continue
                    if is_overall_bullish or h1_bias == "BULLISH" or view.trend == "bullish" or smc.bias == "bullish":
                        log.info("ستاپ SMC رد شد: فروش FVG در تضاد با روند صعودی بازار")
                        continue
                    if premium_discount_veto(
                        Side.SELL, smc, ENGINE_CFG.extreme_premium_fib, ENGINE_CFG.extreme_discount_fib
                    ) == "discount":
                        log.info("ستاپ SMC رد شد: فروش FVG در کف رنج (Fib %.2f) پرریسک است", smc.fib_level)
                        continue
                    # b272: ورود فروش فقط با نفوذ به عمق مشخصی از گپ از لبهٔ پایین
                    if ENGINE_CFG.fvg_min_depth > 0 and last_c.high < fvg.bottom + ENGINE_CFG.fvg_min_depth * (fvg.top - fvg.bottom):
                        log.info("ستاپ FVG رد شد: نفوذ قیمت به عمق %.0f%% گپ نرسید", 100 * ENGINE_CFG.fvg_min_depth)
                        continue
                    # b247: Consequent Encroachment 50% و ورود در مجاورت گپ بدون تعقیب قیمت در کف
                    if (fvg.bottom - buffer <= entry <= fvg.top) and last_c.high >= fvg.bottom and last_c.close <= fvg.midpoint:
                        min_stop = round(view.atr * ENGINE_CFG.smc_min_stop_atr_mult, 2)
                        max_stop = round(view.atr * ENGINE_CFG.smc_max_stop_atr_mult, 2)
                        sl = round(fvg.top + sl_buf_sell, 2)
                        if (sl - entry) < min_stop:
                            sl = round(entry + min_stop, 2)
                        if (sl - entry) <= max_stop:
                            tp = _pick_tp(Side.SELL, entry, sl, ENGINE_CFG.smc_tp_rr_mult, view, smc)
                            rr = round(abs(entry - tp) / max(0.1, abs(sl - entry)), 2)
                            zone_desc = "پرمیوم" if smc.zone == ZoneType.PREMIUM else "تعادلی"
                            return Plan(
                                plan_id=f"smc-fvg-{int(candles[-1].time)}",
                                symbol="XAUUSD",
                                side=Side.SELL,
                                entry_price=round(entry, 2),
                                stop_loss=sl,
                                take_profit=tp,
                                volume=0.0,
                                grade=SetupGrade.A,
                                source="smc_fvg",
                                timeframe=timeframe,
                                rr=rr,
                                confidence=0.90,
                                reasoning=f"SMC Bearish FVG: تست عدم تعادل نقدینگی [{fvg.bottom:,.2f} - {fvg.top:,.2f}] در محدوده {zone_desc}",
                            )

        # ── ۵. خانوادهٔ جدید (b271): بازگشت پس از شکار نقدینگی (Liquidity Sweep Reversal) ──
        if ENGINE_CFG.sweep_reversal_enabled:
            sw = getattr(smc, "sweep", None)
            if sw is not None and getattr(sw, "swept", False) and sw.level > 0:
                sw_min_stop = round(view.atr * ENGINE_CFG.smc_min_stop_atr_mult, 2)
                sw_max_stop = round(view.atr * ENGINE_CFG.smc_max_stop_atr_mult, 2)
                sw_fib = ENGINE_CFG.sweep_max_fib_buy
                if (sw.side == "LOW" and smc.fib_level <= sw_fib and h1_bias != "BEARISH"
                        and not (is_overall_bearish and view.trend_strength >= 0.5)):
                    sl = round(min(candles[-1].low, sw.level) - sl_buf_buy, 2)
                    if (entry - sl) < sw_min_stop:
                        sl = round(entry - sw_min_stop, 2)
                    if (entry - sl) <= sw_max_stop:
                        tp = _pick_tp(Side.BUY, entry, sl, ENGINE_CFG.sweep_tp_rr_mult, view, smc)
                        rr = round(abs(tp - entry) / max(0.1, abs(entry - sl)), 2)
                        return Plan(
                            plan_id=f"smc-sweep-{int(candles[-1].time)}",
                            symbol="XAUUSD",
                            side=Side.BUY,
                            entry_price=round(entry, 2),
                            stop_loss=sl,
                            take_profit=tp,
                            volume=0.0,
                            grade=SetupGrade.B,
                            source="smc_sweep",
                            timeframe=timeframe,
                            rr=rr,
                            confidence=0.72,
                            reasoning=f"SMC Liquidity Sweep Reversal: شکار کف {sw.level:,.2f} و بازگشت قیمت در ناحیهٔ تخفیف (Fib {smc.fib_level:.2f})",
                        )
                elif (sw.side == "HIGH" and smc.fib_level >= (1.0 - sw_fib) and h1_bias != "BULLISH"
                        and not (is_overall_bullish and view.trend_strength >= 0.5)):
                    sl = round(max(candles[-1].high, sw.level) + sl_buf_sell, 2)
                    if (sl - entry) < sw_min_stop:
                        sl = round(entry + sw_min_stop, 2)
                    if (sl - entry) <= sw_max_stop:
                        tp = _pick_tp(Side.SELL, entry, sl, ENGINE_CFG.sweep_tp_rr_mult, view, smc)
                        rr = round(abs(entry - tp) / max(0.1, abs(sl - entry)), 2)
                        return Plan(
                            plan_id=f"smc-sweep-{int(candles[-1].time)}",
                            symbol="XAUUSD",
                            side=Side.SELL,
                            entry_price=round(entry, 2),
                            stop_loss=sl,
                            take_profit=tp,
                            volume=0.0,
                            grade=SetupGrade.B,
                            source="smc_sweep",
                            timeframe=timeframe,
                            rr=rr,
                            confidence=0.72,
                            reasoning=f"SMC Liquidity Sweep Reversal: شکار سقف {sw.level:,.2f} و بازگشت قیمت در ناحیهٔ پرمیوم (Fib {smc.fib_level:.2f})",
                        )

        return None

    # ── ساخت Plan از سیگنال تلگرام با فیلتر هوشمند ─────────

    def plan_from_signal(
        self,
        sig: Signal,
        view: MarketView,
        timeframe: str = "M15"
    ) -> Optional[Plan]:
        """اعتبارسنجی چندمرحله‌ای سیگنال تلگرام و تطبیق با واقعیت بازار."""
        if not sig.is_valid:
            log.info("سیگنال نامعتبر متنی: %s", sig.signal_id)
            return None

        # فیلتر ۱: اعتبارسنجی زنده قیمت جاری نسبت به SL و TP (ابطال سیگنال‌های سوخته)
        if sig.side == Side.BUY:
            if view.last_price <= sig.sl:
                log.info("سیگنال رد شد: قیمت بازار (%.2f) به استاپ‌لاس (%.2f) رسیده", view.last_price, sig.sl)
                return None
            if sig.tp > 0 and view.last_price >= sig.tp:
                log.info("سیگنال رد شد: قیمت بازار (%.2f) به تارگت (%.2f) رسیده", view.last_price, sig.tp)
                return None
        else:
            if view.last_price >= sig.sl:
                log.info("سیگنال رد شد: قیمت بازار (%.2f) به استاپ‌لاس (%.2f) رسیده", view.last_price, sig.sl)
                return None
            if sig.tp > 0 and view.last_price <= sig.tp:
                log.info("سیگنال رد شد: قیمت بازار (%.2f) به تارگت (%.2f) رسیده", view.last_price, sig.tp)
                return None

        # فیلتر ۲: وتوی اخبار داغ اقتصادی
        if view.news_blackout:
            log.warning("سیگنال رد شد به دلیل انتشار خبر داغ: %s", view.news_reason)
            return None

        # فیلتر ۳: وتوی سیگنال خلاف روند ماژور بازار
        if view.is_trending:
            if sig.side == Side.BUY and view.trend == "bearish":
                log.info("سیگنال خرید در روند نزولی قوی رد شد (Counter-trend)")
                return None
            if sig.side == Side.SELL and view.trend == "bullish":
                log.info("سیگنال فروش در روند صعودی قوی رد شد (Counter-trend)")
                return None

        # فیلتر ۴: وتوی تله نقدینگی خرد (Retail Trap Protection)
        # B4: کتاب قانون واحد — این آستانه همان آستانه evaluate_signal است (۰.۷۵/۰.۲۵)
        if view.smc is not None:
            pd_veto = premium_discount_veto(
                sig.side, view.smc, ENGINE_CFG.signal_premium_fib, ENGINE_CFG.signal_discount_fib
            )
            if pd_veto == "premium":
                log.info("سیگنال خرید در سقف قیمت (Extreme Premium) وتو شد")
                return None
            if pd_veto == "discount":
                log.info("سیگنال فروش در کف قیمت (Extreme Discount) وتو شد")
                return None

        rr = sig.rr if sig.rr > 0 else _calc_rr(sig)
        grade = self._grade_signal(sig, view)

        return Plan(
            plan_id=f"plan-{sig.signal_id}",
            symbol=sig.symbol,
            side=sig.side,
            entry_price=sig.entry,
            stop_loss=sig.sl,
            take_profit=sig.tp,
            volume=0.0,
            grade=grade,
            source=plan_source_for_signal(getattr(sig, "source", "")),
            timeframe=timeframe,
            rr=round(rr, 3),
            confidence=sig.confidence,
            reasoning=f"sig_conf={sig.confidence:.2f} trend={view.trend} zone={view.smc.zone.value if view.smc else 'N/A'}",
        )

    def evaluate_signal(
        self,
        sig: Signal,
        view: MarketView,
        tick: Tick,
        timeframe: str = "M15"
    ) -> tuple[str, Optional[Plan], Optional[dict]]:
        """تصمیم‌گیری سه‌حالته تریدر حرفه‌ای درباره سیگنال:
        ۱. EXECUTE: اجرای فوری
        ۲. WATCHLIST: نگهداری در واچ‌لیست تا پولبک به قیمت بهینه یا رفع خبر داغ
        ۳. REJECT: رد قطعی (خلاف روند یا تله نقدینگی)
        """
        if not sig.is_valid:
            return "REJECT", None, None

        # فیلتر وتوی خلاف روند کلان -> رد قطعی
        if view.is_trending:
            if sig.side == Side.BUY and view.trend == "bearish":
                log.info("سیگنال رد شد: خرید در روند نزولی قوی")
                return "REJECT", None, None
            if sig.side == Side.SELL and view.trend == "bullish":
                log.info("سیگنال رد شد: فروش در روند صعودی قوی")
                return "REJECT", None, None

        # فیلتر تله نقدینگی سقف و کف -> رد قطعی
        # B4: کتاب قانون واحد — قبلاً ۰.۸۰/۰.۲۰ بود و با plan_from_signal (۰.۷۵/۰.۲۵) ناسازگار؛
        # اکنون هر دو یک آستانه دارند (سخت‌گیرانه‌تر: ۰.۷۵/۰.۲۵).
        if view.smc is not None:
            pd_veto = premium_discount_veto(
                sig.side, view.smc, ENGINE_CFG.signal_premium_fib, ENGINE_CFG.signal_discount_fib
            )
            if pd_veto == "premium":
                log.info("سیگنال رد شد: خرید در سقف قیمت")
                return "REJECT", None, None
            if pd_veto == "discount":
                log.info("سیگنال رد شد: فروش در کف قیمت")
                return "REJECT", None, None

        now_ts = time.time()
        cur_price = tick.mid

        # اعتبارسنجی زنده: آیا سیگنال قبلاً استاپ خورده یا به تارگت رسیده است؟ (ابطال فوری)
        if sig.side == Side.BUY:
            if cur_price <= sig.sl:
                log.info("سیگنال رد شد: قیمت بازار (%.2f) به استاپ لاس (%.2f) رسیده یا از آن گذشته", cur_price, sig.sl)
                return "REJECT", None, None
            if sig.tp > 0 and cur_price >= sig.tp:
                log.info("سیگنال رد شد: قیمت بازار (%.2f) به تارگت (%.2f) رسیده است", cur_price, sig.tp)
                return "REJECT", None, None
        else:
            if cur_price >= sig.sl:
                log.info("سیگنال رد شد: قیمت بازار (%.2f) به استاپ لاس (%.2f) رسیده یا از آن گذشته", cur_price, sig.sl)
                return "REJECT", None, None
            if sig.tp > 0 and cur_price <= sig.tp:
                log.info("سیگنال رد شد: قیمت بازار (%.2f) به تارگت (%.2f) رسیده است", cur_price, sig.tp)
                return "REJECT", None, None

        # اگر در زمان خبر داغ باشیم -> نگهداری در واچ‌لیست تا رفع خبر!
        if view.news_blackout:
            item = {
                "item_id": f"wl-{sig.signal_id}",
                "signal_id": sig.signal_id,
                "symbol": sig.symbol,
                "side": sig.side.value,
                "entry_price": sig.entry,
                "trigger_price": sig.entry,
                "sl": sig.sl,
                "tp": sig.tp,
                "added_at": now_ts,
                "expires_at": now_ts + 7200.0,
                "status": "waiting",
                "reason": f"در انتظار رفع خبر: {view.news_reason}",
            }
            return "WATCHLIST", None, item

        # بررسی فاصله قیمت لحظه‌ای بازار با قیمت ورود سیگنال
        cur_price = tick.mid
        has_run = (sig.side == Side.BUY and cur_price > sig.entry + 1.5) or \
                  (sig.side == Side.SELL and cur_price < sig.entry - 1.5)

        if has_run:
            item = {
                "item_id": f"wl-{sig.signal_id}",
                "signal_id": sig.signal_id,
                "symbol": sig.symbol,
                "side": sig.side.value,
                "entry_price": sig.entry,
                "trigger_price": sig.entry,
                "sl": sig.sl,
                "tp": sig.tp,
                "added_at": now_ts,
                "expires_at": now_ts + 7200.0,
                "status": "waiting",
                "reason": f"قیمت امتداد یافته ({cur_price:,.2f}) — در انتظار پولبک به {sig.entry:,.2f}",
            }
            return "WATCHLIST", None, item

        # اجرای فوری!
        plan = self.plan_from_signal(sig, view, timeframe)
        if plan is not None:
            return "EXECUTE", plan, None

        return "REJECT", None, None

    # ── سیستم نمره‌دهی ستاپ‌ها (Grading Matrix) ────────────

    @staticmethod
    def _grade_analysis_setup(side: Side, view: MarketView) -> SetupGrade:
        """نمره‌دهی ستاپ تحلیلی بر مبنای همگرایی تکنیکال و SMC."""
        # پایه هماهنگی روند EMA سریع و کند تأییدشده در بک‌تست = 0.65 (گرید B پایه)
        score = 0.65

        # پاداش قدرت شیب روند
        if view.trend_strength >= 0.20:
            score += 0.10

        if view.smc is not None:
            # همگرایی مستقیم با دیدگاه سازمانی SMC
            if (side == Side.BUY and view.smc.bias == "bullish") or \
               (side == Side.SELL and view.smc.bias == "bearish"):
                score += 0.15

            # پاداش ناحیه بهینه ورود (Discount برای خرید / Premium برای فروش)
            if (side == Side.BUY and view.smc.zone == ZoneType.DISCOUNT) or \
               (side == Side.SELL and view.smc.zone == ZoneType.PREMIUM):
                score += 0.10

            # پاداش ستاپ شکار نقدینگی آسیا (Judas Swing) یا ورود بهینه OTE
            if view.smc.judas_swing is not None:
                score += 0.15
            if view.smc.is_ote:
                score += 0.10

            # جریمه سنگین تله نقدینگی: خرید در سقف یا فروش در کف
            # B4: همان کتاب قانون واحد (آستانه زون افراطی)
            if premium_discount_veto(
                side, view.smc, ENGINE_CFG.extreme_premium_fib, ENGINE_CFG.extreme_discount_fib
            ) is not None:
                score -= 0.30

        # پاداش همگرایی واگرایی مومنتوم (RSI Divergence)
        if view.divergence is not None:
            if (side == Side.BUY and view.divergence in ("BULLISH_REGULAR", "BULLISH_HIDDEN")) or \
               (side == Side.SELL and view.divergence in ("BEARISH_REGULAR", "BEARISH_HIDDEN")):
                score += 0.20  # ارتقا مستقیم به گرید A
            elif (side == Side.BUY and view.divergence == "BEARISH_REGULAR") or \
                 (side == Side.SELL and view.divergence == "BULLISH_REGULAR"):
                score -= 0.25  # جریمه ورود در انتهای روند (تله اگزاست مومنتوم)

        # پاداش همبستگی بین‌بازاری شاخص دلار (DXY / USD Proxy)
        if view.usd_bias != "NEUTRAL":
            if (side == Side.BUY and view.usd_bias == "BEARISH") or \
               (side == Side.SELL and view.usd_bias == "BULLISH"):
                score += 0.15
            elif (side == Side.BUY and view.usd_bias == "BULLISH") or \
                 (side == Side.SELL and view.usd_bias == "BEARISH"):
                score -= 0.20

        # پاداش همگرایی کلان تایم‌فریم ۴ ساعته (H4 Macro Trend Confluence)
        if hasattr(view, "h4_bias") and view.h4_bias != "NEUTRAL":
            if (side == Side.BUY and view.h4_bias == "BULLISH") or \
               (side == Side.SELL and view.h4_bias == "BEARISH"):
                score += 0.15  # تاییدیه قوی هم‌راستایی کلان H4 + H1 + M15
            elif (side == Side.BUY and view.h4_bias == "BEARISH") or \
                 (side == Side.SELL and view.h4_bias == "BULLISH"):
                score -= 0.20  # جریمه تقابل با روند ماژور ۴ ساعته

        if score >= 0.85:
            return SetupGrade.A
        if score >= 0.60:
            return SetupGrade.B
        if score >= 0.40:
            return SetupGrade.C
        return SetupGrade.D

    @staticmethod
    def _grade_signal(sig: Signal, view: MarketView) -> SetupGrade:
        """گریدبندی کیفیت سیگنال تلگرام با تایید چندبعدی (DXY Proxy + RSI Divergence)."""
        score = 0.50  # امتیاز پایه برای سیگنال‌های معتبر کانال‌های تاییدشده
        score += min(1.0, sig.confidence) * 0.20
        sig_rr = sig.rr if sig.rr > 0 else _calc_rr(sig)
        score += min(1.0, sig_rr / 1.5) * 0.15

        if view.is_trending:
            aligned = (sig.side == Side.BUY and view.trend == "bullish") or \
                      (sig.side == Side.SELL and view.trend == "bearish")
            score += 0.15 if aligned else 0.0

        if view.smc is not None:
            if (sig.side == Side.BUY and view.smc.zone == ZoneType.DISCOUNT) or \
               (sig.side == Side.SELL and view.smc.zone == ZoneType.PREMIUM):
                score += 0.10

        # پاداش همبستگی بین‌بازاری شاخص دلار (DXY / USD Proxy)
        if view.usd_bias != "NEUTRAL":
            if (sig.side == Side.BUY and view.usd_bias == "BEARISH") or \
               (sig.side == Side.SELL and view.usd_bias == "BULLISH"):
                score += 0.15  # تاییدیه قوی همبستگی دلار و طلا
            elif (sig.side == Side.BUY and view.usd_bias == "BULLISH") or \
                 (sig.side == Side.SELL and view.usd_bias == "BEARISH"):
                score -= 0.20  # تله نقدینگی ناشی از تقابل با جهت کلان دلار

        # پاداش همگرایی واگرایی مومنتوم (RSI Divergence)
        if view.divergence is not None:
            if (sig.side == Side.BUY and view.divergence in ("BULLISH_REGULAR", "BULLISH_HIDDEN")) or \
               (sig.side == Side.SELL and view.divergence in ("BEARISH_REGULAR", "BEARISH_HIDDEN")):
                score += 0.15
            elif (sig.side == Side.BUY and view.divergence == "BEARISH_REGULAR") or \
                 (sig.side == Side.SELL and view.divergence == "BULLISH_REGULAR"):
                score -= 0.20

        # پاداش همگرایی کلان تایم‌فریم ۴ ساعته (H4 Macro Trend Confluence)
        if hasattr(view, "h4_bias") and view.h4_bias != "NEUTRAL":
            if (sig.side == Side.BUY and view.h4_bias == "BULLISH") or \
               (sig.side == Side.SELL and view.h4_bias == "BEARISH"):
                score += 0.15  # تایید هم‌راستایی سیگنال با روند ماژور ۴ ساعته
            elif (sig.side == Side.BUY and view.h4_bias == "BEARISH") or \
                 (sig.side == Side.SELL and view.h4_bias == "BULLISH"):
                score -= 0.20  # جریمه سیگنال خلاف روند ماژور ۴ ساعته

        if score >= 0.80:
            return SetupGrade.A
        if score >= 0.60:
            return SetupGrade.B
        if score >= 0.40:
            return SetupGrade.C
        return SetupGrade.D


# ── توابع کمکی محاسباتی (Pure Functions) ─────────────────

def _ema(values: list[float], period: int) -> float:
    """محاسبه Exponential Moving Average روی سری داده."""
    if not values:
        return 0.0
    k = 2.0 / (period + 1)
    ema = values[0]
    for v in values[1:]:
        ema = v * k + ema * (1 - k)
    return ema


def _pick_tp(
    side: Side,
    entry: float,
    sl: float,
    rr_mult: float,
    view: "MarketView",
    smc_obj: Optional[object] = None,
) -> float:
    """b275: انتخاب تارگت — «R ثابت» یا «سطح ساختاری جلوی مسیر».

    tp_mode == "rr" (پیش‌فرض): entry ± ریسک × rr_mult
    tp_mode == "structure": نزدیک‌ترین سطح ساختار جلوی مسیر (مقاومت/سوئینگ بالا برای خرید،
    حمایت/سوئینگ پایین برای فروش) منهای/به‌علاوهٔ بافر. اگر RR حاصل از کف
    struct_tp_min_rr کمتر بود → برگشت به rr_mult؛ اگر از سقف struct_tp_max_rr بیشتر بود → برش.
    """
    risk = abs(entry - sl)
    if risk <= 0:
        return round(entry + risk * rr_mult, 2)
    rr_tp = entry + risk * rr_mult if side is Side.BUY else entry - risk * rr_mult
    mode = ENGINE_CFG.tp_mode
    if mode == "rr":
        return round(rr_tp, 2)

    if mode == "atr":
        # b275: تارگت بر مبنای نوسان — entry ± ATR × tp_atr_mult
        dist = view.atr * ENGINE_CFG.tp_atr_mult
        target = entry + dist if side is Side.BUY else entry - dist
        rr = abs(target - entry) / risk
        if rr < ENGINE_CFG.struct_tp_min_rr:
            return round(rr_tp, 2)
        if rr > ENGINE_CFG.struct_tp_max_rr:
            target = entry + risk * ENGINE_CFG.struct_tp_max_rr if side is Side.BUY else entry - risk * ENGINE_CFG.struct_tp_max_rr
        return round(target, 2)

    buf = view.atr * ENGINE_CFG.struct_tp_buffer_atr_mult
    swing = getattr(smc_obj, "swing_high", 0.0) if (smc_obj is not None and side is Side.BUY) else (
        getattr(smc_obj, "swing_low", 0.0) if smc_obj is not None else 0.0
    )
    if side is Side.BUY:
        levels = [lvl for lvl in (view.resistance, swing) if lvl and lvl - buf > entry]
        target = min(levels) - buf if levels else None
    else:
        levels = [lvl for lvl in (view.support, swing) if lvl and lvl + buf < entry]
        target = max(levels) + buf if levels else None
    if target is None:
        return round(rr_tp, 2)

    if mode == "structure_far":
        # b275: فقط اگر سطح ساختاری دورتر از تارگت R باشد (TP را بلندتر می‌کند، هرگز کوتاه‌تر نه)
        target = max(target, rr_tp) if side is Side.BUY else min(target, rr_tp)

    rr = abs(target - entry) / risk
    if rr < ENGINE_CFG.struct_tp_min_rr:
        return round(rr_tp, 2)
    if rr > ENGINE_CFG.struct_tp_max_rr:
        target = entry + risk * ENGINE_CFG.struct_tp_max_rr if side is Side.BUY else entry - risk * ENGINE_CFG.struct_tp_max_rr
    return round(target, 2)


def _h1_fvg_zones(h1_candles: Optional[list[Candle]], lookback: int = 40) -> list[tuple[float, float, str]]:
    """گپ‌های ارزش منصفانهٔ H1 در N کندل آخر: [(top, bottom, جهت)] — b271 (هم‌گرایی چند تایم‌فریمی)."""
    if not h1_candles or len(h1_candles) < 3:
        return []
    cs = h1_candles[-lookback:]
    zones: list[tuple[float, float, str]] = []
    for i in range(2, len(cs)):
        a, c = cs[i - 2], cs[i]
        if c.low > a.high:
            zones.append((c.low, a.high, "BULLISH"))
        elif c.high < a.low:
            zones.append((a.low, c.high, "BEARISH"))
    return zones


def _zone_overlaps(zones: list[tuple[float, float, str]], direction: str, bottom: float, top: float) -> bool:
    """آیا گپ M15 با یکی از گپ‌های H1 هم‌جهت هم‌پوشانی دارد؟"""
    for zt, zb, zd in zones:
        if zd == direction and zb <= top and zt >= bottom:
            return True
    return False


def _h1_bias(h1_candles: Optional[list[Candle]]) -> str:
    """جهت روند H1 — همان قاعدهٔ استفاده‌شده در هستهٔ ساخت ستاپ (b271، فقط برای دروازه‌ها)."""
    if not h1_candles or len(h1_candles) < 30:
        return "NEUTRAL"
    cl = [c.close for c in h1_candles]
    e20, e50 = _ema(cl, 20), _ema(cl, 50)
    e20_prev = _ema(cl[:-3], 20)
    if (cl[-1] > max(e20, e50) and e20 >= e20_prev) or (cl[-1] > e20 > e50):
        return "BULLISH"
    if (cl[-1] < min(e20, e50) and e20 <= e20_prev) or (cl[-1] < e20 < e50):
        return "BEARISH"
    return "NEUTRAL"


def _atr(candles: list[Candle], period: int = 14) -> float:
    """محاسبه نوسان واقعی بازار (Average True Range)."""
    if len(candles) < 2:
        return 0.0
    trs = []
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        tr = max(
            c.high - c.low,
            abs(c.high - p.close),
            abs(c.low - p.close),
        )
        trs.append(tr)
    n = min(period, len(trs))
    return sum(trs[-n:]) / n if n > 0 else 0.0


def _calc_rr(sig: Signal) -> float:
    """محاسبه دقیق نسبت سود به زیان (Risk-to-Reward Ratio)."""
    if sig.tp <= 0 or sig.entry <= 0:
        return 0.0
    sl_dist = abs(sig.entry - sig.sl)
    tp_dist = abs(sig.tp - sig.entry)
    return tp_dist / sl_dist if sl_dist > 0 else 0.0


def _rsi_series(closes: list[float], period: int = 14) -> list[float]:
    """محاسبه اندیکاتور Relative Strength Index با فرمول Wilder."""
    if len(closes) < period + 1:
        return [50.0] * len(closes)

    gains = []
    losses = []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(0.0, diff))
        losses.append(max(0.0, -diff))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    rsi = [50.0] * period
    if avg_loss == 0:
        rsi.append(100.0)
    else:
        rs = avg_gain / avg_loss
        rsi.append(100.0 - (100.0 / (1.0 + rs)))

    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss == 0:
            rsi.append(100.0)
        else:
            rs = avg_gain / avg_loss
            rsi.append(100.0 - (100.0 / (1.0 + rs)))

    return rsi


def detect_rsi_divergence(
    highs: list[float],
    lows: list[float],
    rsi: list[float],
    window: int = 30
) -> tuple[Optional[str], float]:
    """تشخیص واگرایی‌های معمولی و مخفی در قیمت و RSI."""
    n = len(highs)
    if n < window or len(rsi) < window:
        return None, 0.0

    start_idx = max(0, n - window)

    # سوئینگ‌های سقف
    swing_highs = []
    for i in range(start_idx + 1, n - 1):
        if highs[i] > highs[i - 1] and highs[i] > highs[i + 1]:
            swing_highs.append((i, highs[i], rsi[i]))

    # سوئینگ‌های کف
    swing_lows = []
    for i in range(start_idx + 1, n - 1):
        if lows[i] < lows[i - 1] and lows[i] < lows[i + 1]:
            swing_lows.append((i, lows[i], rsi[i]))

    def _check_bearish() -> tuple[Optional[str], float]:
        if len(swing_highs) >= 2:
            _, prev_high, prev_rsi = swing_highs[-2]
            _, last_high, last_rsi = swing_highs[-1]
            if last_high > prev_high and last_rsi < prev_rsi and prev_rsi > 50:
                strength = round((prev_rsi - last_rsi) / 10.0, 2)
                return "BEARISH_REGULAR", min(1.0, max(0.2, strength))
            if last_high < prev_high and last_rsi > prev_rsi:
                strength = round((last_rsi - prev_rsi) / 10.0, 2)
                return "BEARISH_HIDDEN", min(1.0, max(0.2, strength))
        return None, 0.0

    def _check_bullish() -> tuple[Optional[str], float]:
        if len(swing_lows) >= 2:
            _, prev_low, prev_rsi = swing_lows[-2]
            _, last_low, last_rsi = swing_lows[-1]
            if last_low < prev_low and last_rsi > prev_rsi and prev_rsi < 50:
                strength = round((last_rsi - prev_rsi) / 10.0, 2)
                return "BULLISH_REGULAR", min(1.0, max(0.2, strength))
            if last_low > prev_low and last_rsi < prev_rsi:
                strength = round((prev_rsi - last_rsi) / 10.0, 2)
                return "BULLISH_HIDDEN", min(1.0, max(0.2, strength))
        return None, 0.0

    last_high_idx = swing_highs[-1][0] if len(swing_highs) >= 2 else -1
    last_low_idx = swing_lows[-1][0] if len(swing_lows) >= 2 else -1

    if last_low_idx > last_high_idx:
        res, strength = _check_bullish()
        if res is not None:
            return res, strength
        return _check_bearish()
    else:
        res, strength = _check_bearish()
        if res is not None:
            return res, strength
        return _check_bullish()
