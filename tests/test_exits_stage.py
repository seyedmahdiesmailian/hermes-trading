"""tests/test_exits_stage.py — B2: قواعد خروج خالص در core/exits.py

سه قاعده‌ای که قبلاً inline در `entry/hermes.py::_exit_loop` بودند و بک‌تستر
نمی‌توانست شبیه‌سازی‌شان کند:
  ۱. شبیه‌سازی برخورد SL/TP در dry_run (b240) → `simulate_sl_tp_hit`
  ۲. بستن اجباری جمعه قبل از تعطیلی آخر هفته (b254) → `friday_close_due`
  ۳. انتقال استاپ به نقطه ورود امن در بلک‌اوت خبر → `news_riskfree_sl`

این تست‌ها رفتار *امروز* را پین می‌کنند تا استخراج تابع‌ها هیچ تغییری در خروج
زنده ایجاد نکند.
"""
import calendar
import time

from core import exits
from core.entities import BrokerPosition, ExitReason, Side


# ── helper ها ────────────────────────────────────────────

def _utc(y: int, mo: int, d: int, h: int, mi: int = 0) -> float:
    """ساخت timestamp از وقت UTC (بدون هیچ وابستگی به تایم‌زون محلی)."""
    return float(calendar.timegm((y, mo, d, h, mi, 0)))


def _pos(
    side: Side,
    open_price: float,
    current_price: float,
    sl: float = 0.0,
    tp: float = 0.0,
) -> BrokerPosition:
    return BrokerPosition(
        ticket=1,
        symbol="XAUUSD",
        side=side,
        volume=0.10,
        open_price=open_price,
        current_price=current_price,
        sl=sl,
        tp=tp,
        profit=0.0,
        swap=0.0,
        open_time=0,
    )


# ── ۱) شبیه‌سازی برخورد SL/TP در dry_run (b240) ─────────

class TestSimulateSlTpHit:
    def test_buy_stop_loss_hit(self):
        pos = _pos(Side.BUY, 2000.0, 1999.50, sl=2000.0, tp=2020.0)
        assert exits.simulate_sl_tp_hit(pos) == (ExitReason.STOP_LOSS, 2000.0)

    def test_buy_stop_loss_exact_touch(self):
        pos = _pos(Side.BUY, 2000.0, 2000.0, sl=2000.0, tp=2020.0)
        assert exits.simulate_sl_tp_hit(pos) == (ExitReason.STOP_LOSS, 2000.0)

    def test_buy_take_profit_hit(self):
        pos = _pos(Side.BUY, 2000.0, 2020.50, sl=1990.0, tp=2020.0)
        assert exits.simulate_sl_tp_hit(pos) == (ExitReason.TAKE_PROFIT, 2020.0)

    def test_sell_stop_loss_hit(self):
        pos = _pos(Side.SELL, 2000.0, 2000.50, sl=2000.0, tp=1980.0)
        assert exits.simulate_sl_tp_hit(pos) == (ExitReason.STOP_LOSS, 2000.0)

    def test_sell_take_profit_hit(self):
        pos = _pos(Side.SELL, 2000.0, 1979.50, sl=2010.0, tp=1980.0)
        assert exits.simulate_sl_tp_hit(pos) == (ExitReason.TAKE_PROFIT, 1980.0)

    def test_no_hit_when_price_inside_range(self):
        buy = _pos(Side.BUY, 2000.0, 2005.0, sl=1995.0, tp=2020.0)
        sell = _pos(Side.SELL, 2000.0, 1995.0, sl=2010.0, tp=1980.0)
        assert exits.simulate_sl_tp_hit(buy) is None
        assert exits.simulate_sl_tp_hit(sell) is None

    def test_zero_sl_and_zero_tp_never_hit(self):
        pos = _pos(Side.BUY, 2000.0, 1900.0, sl=0.0, tp=0.0)
        assert exits.simulate_sl_tp_hit(pos) is None

    def test_stop_loss_has_priority_over_take_profit(self):
        # فروش با استاپ ۲۰۰۰ و تارگت ۲۰۱۰؛ قیمت ۲۰۱۰ → هر دو برخورد می‌کنند.
        pos = _pos(Side.SELL, 2000.0, 2010.0, sl=2000.0, tp=2010.0)
        assert exits.simulate_sl_tp_hit(pos) == (ExitReason.STOP_LOSS, 2000.0)


# ── ۲) بستن اجباری جمعه (b254) ───────────────────────────

class TestFridayCloseDue:
    # ۲۰۲۶-۰۸-۱۴ جمعه است؛ ۲۰۲۶-۰۸-۱۳ پنجشنبه.
    def test_friday_2014_utc_not_due(self):
        ts = _utc(2026, 8, 14, 20, 14)
        assert time.gmtime(ts).tm_wday == 4, "این تاریخ باید جمعه باشد"
        assert exits.friday_close_due(ts) is False

    def test_friday_2015_utc_due(self):
        ts = _utc(2026, 8, 14, 20, 15)
        assert time.gmtime(ts).tm_wday == 4
        assert exits.friday_close_due(ts) is True

    def test_friday_later_utc_due(self):
        assert exits.friday_close_due(_utc(2026, 8, 14, 23, 59)) is True

    def test_other_weekdays_not_due(self):
        # پنجشنبه ۲۰:۱۵ UTC — نباید بسته شود
        thu = _utc(2026, 8, 13, 20, 15)
        assert time.gmtime(thu).tm_wday == 3
        assert exits.friday_close_due(thu) is False
        # دوشنبه ۲۱:۰۰ UTC — نباید بسته شود
        mon = _utc(2026, 8, 10, 21, 0)
        assert time.gmtime(mon).tm_wday == 0
        assert exits.friday_close_due(mon) is False

    def test_cutoff_is_parameterised(self):
        ts = _utc(2026, 8, 14, 20, 15)
        assert exits.friday_close_due(ts, 21.0) is False
        assert exits.friday_close_due(ts, 20.25) is True

    def test_uses_utc_not_local_time(self):
        # ۲۰:۱۵ UTC در هر تایم‌زونی که باشد باید true بدهد.
        ts = float(_utc(2026, 8, 14, 20, 15))
        assert exits.friday_close_due(ts) == exits.friday_close_due(ts, 20.25)
        assert exits.friday_close_due(ts) is True


# ── ۳) محافظت ریسک‌فری در بلک‌اوت خبر ────────────────────

class TestNewsRiskfreeSl:
    def test_buy_in_profit_moves_stop_to_entry_plus_buffer(self):
        pos = _pos(Side.BUY, 2000.0, 2001.0, sl=1990.0)
        assert exits.news_riskfree_sl(pos, news_blocked=True, already_partialed=False) == 2000.2

    def test_buy_not_in_profit_no_move(self):
        pos = _pos(Side.BUY, 2000.0, 2000.10, sl=1990.0)
        assert exits.news_riskfree_sl(pos, True, False) is None

    def test_buy_exactly_at_buffer_no_move(self):
        # شرط اصلی «>» است، نه «>=»
        pos = _pos(Side.BUY, 2000.0, 2000.20, sl=1990.0)
        assert exits.news_riskfree_sl(pos, True, False) is None

    def test_buy_stop_already_better_no_move(self):
        pos = _pos(Side.BUY, 2000.0, 2005.0, sl=2003.0)
        assert exits.news_riskfree_sl(pos, True, False) is None

    def test_buy_zero_stop_moves(self):
        pos = _pos(Side.BUY, 2000.0, 2001.0, sl=0.0)
        assert exits.news_riskfree_sl(pos, True, False) == 2000.2

    def test_sell_in_profit_moves_stop_to_entry_minus_buffer(self):
        pos = _pos(Side.SELL, 2000.0, 1999.0, sl=2010.0)
        assert exits.news_riskfree_sl(pos, True, False) == 1999.8

    def test_sell_zero_stop_moves(self):
        pos = _pos(Side.SELL, 2000.0, 1999.0, sl=0.0)
        assert exits.news_riskfree_sl(pos, True, False) == 1999.8

    def test_sell_not_in_profit_no_move(self):
        pos = _pos(Side.SELL, 2000.0, 1999.90, sl=2010.0)
        assert exits.news_riskfree_sl(pos, True, False) is None

    def test_sell_stop_already_better_no_move(self):
        pos = _pos(Side.SELL, 2000.0, 1995.0, sl=1997.0)
        assert exits.news_riskfree_sl(pos, True, False) is None

    def test_already_partialed_no_move(self):
        buy = _pos(Side.BUY, 2000.0, 2005.0, sl=1990.0)
        sell = _pos(Side.SELL, 2000.0, 1995.0, sl=2010.0)
        assert exits.news_riskfree_sl(buy, True, True) is None
        assert exits.news_riskfree_sl(sell, True, True) is None

    def test_no_news_blackout_no_move(self):
        buy = _pos(Side.BUY, 2000.0, 2005.0, sl=1990.0)
        sell = _pos(Side.SELL, 2000.0, 1995.0, sl=2010.0)
        assert exits.news_riskfree_sl(buy, False, False) is None
        assert exits.news_riskfree_sl(sell, False, False) is None

    def test_buffer_is_parameterised(self):
        pos = _pos(Side.BUY, 2000.0, 2001.0, sl=1990.0)
        assert exits.news_riskfree_sl(pos, True, False, buffer=0.15) == 2000.15


# ── ۴) پین کردن عددهای تاریخی (جلوگیری از drift پیکربندی) ─

class TestHistoricalConstants:
    def test_friday_close_cutoff_equals_historical_literal(self):
        # عدد تاریخی inline در entry/hermes.py: 20.25 (۲۰:۱۵ UTC)
        assert exits.DEFAULT_FRIDAY_CLOSE_UTC == 20.25

    def test_news_riskfree_buffer_equals_historical_literal(self):
        # عدد تاریخی inline در entry/hermes.py: 0.20 دلار بر اونس
        assert exits.DEFAULT_NEWS_RISKFREE_BUFFER_POINTS == 0.20

    def test_defaults_are_wired_into_the_pure_functions(self):
        # پیش‌فرض تابع‌ها باید همان عددهای تاریخی باشند
        friday = _utc(2026, 8, 14, 20, 15)
        assert exits.friday_close_due(friday) is True
        assert exits.friday_close_due(_utc(2026, 8, 14, 20, 14)) is False

        pos = _pos(Side.BUY, 2000.0, 2001.0, sl=1990.0)
        assert exits.news_riskfree_sl(pos, True, False) == round(2000.0 + 0.20, 2)
