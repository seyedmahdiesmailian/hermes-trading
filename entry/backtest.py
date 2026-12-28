""" entry/backtest — همان کدِ تصمیمِ دیمن زنده، روی دادهٔ تاریخی (B1)

پیش از B1 این فایل «پیاده‌سازی دوم» استراتژی بود: انتخاب پلن، برخورد SL/TP و
شرط‌های خروج راindependent بازنویسی می‌کرد؛ پس عدد بک‌تست قابل ردیابی به کاری
که دیمن می‌کند نبود.

از B1 به بعد:
  - انتخاب پلن ورود: `core.decide.decide_entry`  ← عیناً همان تابع دیمن
  - خروج: `core.exits` — `ExitManager.manage` + سه قاعدهٔ خالص
    (`simulate_sl_tp_hit`, `friday_close_due`, `news_riskfree_sl`)
  - آستانه‌ها: `core/params.py` (`ENGINE_CFG` / `cfg`) ← هیچ عددی این‌جا نیست
  - تحلیل: `core.engine.Engine` ← همان

تفاوت تنها در «داده» است: دیمن کندل/تیک را از بریج می‌گیرد، بک‌تستر از آرایهٔ
کندل‌های تاریخی می‌سازد (اسپرد ثابت شبیه‌سازی‌شده، سفارش با قیمت بازار).

خروجی: JSON با تمام تریدها + آمار کلی (کلیدها بی‌تغییر).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.decide import (
    DECIDED_BY_NONE,
    HTF_REQUEST_CANDLES,
    decide_entry,
    signal_timestamp,
)
from core.engine import Engine
from core.entities import (
    AccountState,
    BrokerPosition,
    Candle,
    ExitReason,
    Plan,
    SetupGrade,
    Signal,
    Side,
    Tick,
    Trade,
)
from core.exits import (
    ExitManager,
    friday_close_due,
    news_riskfree_sl,
    simulate_sl_tp_hit,
)
from core.gates import GatesEngine
from core.params import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_FRIDAY_WEEKEND_CLOSE_UTC,
    DEFAULT_NEWS_RISKFREE_BUFFER_POINTS,
    load_config,
)

log = logging.getLogger("backtest")


def position_close_params(cfg) -> tuple[float, float]:
    """(friday_close_utc, news_riskfree_buffer_points) از config.position.

    ⚠️ باگ باز در core/params.py (خارج از مالکیت این تغییر): `PositionCfg` این دو
    فیلد را ندارد، در حالی که `entry/hermes.py::_exit_loop` آن‌ها را می‌خواند
    (`self.cfg.position.friday_close_utc`) → AttributeError روی اولین پوزیشن باز.
    این‌جا به همان ثابت‌های `core/params.py` (نه literal) fallback می‌کنیم که
    مقدارشان با config.yaml یکی است (۲۰.۲۵ و ۰.۲۰).
    """
    friday_cut = getattr(cfg.position, "friday_close_utc", None)
    if friday_cut is None:
        friday_cut = DEFAULT_FRIDAY_WEEKEND_CLOSE_UTC
    news_buffer = getattr(cfg.position, "news_riskfree_buffer_points", None)
    if news_buffer is None:
        news_buffer = DEFAULT_NEWS_RISKFREE_BUFFER_POINTS
    return float(friday_cut), float(news_buffer)


# ════════════════════ state شبیه‌ساز ════════════════════

@dataclass
class SimState:
    """وضعیت حساب شبیه‌ساز — معادل آنچه bridge زنده برمی‌گرداند."""
    balance: float = 4931.58
    equity: float = 4931.58

    def apply_pnl(self, pnl: float) -> None:
        self.balance += pnl
        self.equity = self.balance


@dataclass
class OpenTrade:
    """پوزیشن باز شبیه‌ساز — نگاشت به BrokerPosition برای ExitManager."""
    ticket: int
    symbol: str
    side: Side
    volume: float
    open_price: float
    sl: float
    tp: float
    open_time: float        # epoch
    plan_id: str
    entry_rr: float
    initial_sl: float = 0.0
    grade: SetupGrade = SetupGrade.B
    source: str = "analysis"

    def to_broker_position(self, current_price: float) -> BrokerPosition:
        # pnl تقریبی برای لاگ (محاسبه دقیق در close انجام می‌شود)
        direction = 1.0 if self.side == Side.BUY else -1.0
        pnl = direction * (current_price - self.open_price) * self.volume * 100.0
        return BrokerPosition(
            ticket=self.ticket, symbol=self.symbol, side=self.side,
            volume=self.volume, open_price=self.open_price,
            current_price=current_price, sl=self.sl, tp=self.tp,
            profit=pnl, swap=0.0, open_time=self.open_time,
            comment=self.plan_id, initial_sl=self.initial_sl,
        )


@dataclass
class BarInputs:
    """همهٔ «دادهٔ» یک کندل — همان چیزی که دیمن از بریج می‌گیرد."""
    index: int
    now_ts: float
    window: list[Candle]
    tick: Tick
    h1_candles: list[Candle]
    h4_candles: list[Candle]
    view: object   # MarketView


@dataclass
class DecisionRecord:
    """تصمیم ورودِ یک کندل — برای اثبات برابری با دیمن (tests/test_backtest_parity.py)."""
    index: int
    now_ts: float
    decided_by: str = DECIDED_BY_NONE
    plan_id: str = ""
    side: str = ""
    entry: float = 0.0
    sl: float = 0.0
    tp: float = 0.0
    source: str = ""
    logs: list[str] = field(default_factory=list)
    positions_count: int = 0
    last_loss_ts: float = 0.0
    # ورودی‌های تصمیم — برای مقایسهٔ ورودی‌به‌ورودی با مسیر دیمن
    watchlist_in: list = field(default_factory=list)
    pending_in: list = field(default_factory=list)


def _aggregate_candles(m15_candles: list[Candle], seconds: int) -> list[Candle]:
    """تلفیق کندل‌های M15 به کندل تایم‌فریم بالاتر (H1=3600، H4=14400).

    جایگزینِ دادهٔ تایم‌فریم بالای بریج در بک‌تست است؛ موتور و تابع تصمیم
    فرقی بین «کندل از بریج» و «کندل تلفیق‌شده در حافظه» نمی‌بینند.
    """
    if not m15_candles:
        return []
    groups: dict[int, list[Candle]] = {}
    for c in m15_candles:
        h_ts = c.time - (c.time % seconds)
        groups.setdefault(h_ts, []).append(c)

    out: list[Candle] = []
    for h_ts in sorted(groups.keys()):
        group = groups[h_ts]
        out.append(Candle(
            time=h_ts,
            open=group[0].open,
            high=max(c.high for c in group),
            low=min(c.low for c in group),
            close=group[-1].close,
            volume=sum(c.volume for c in group),
        ))
    return out


def _aggregate_h1_candles(m15_candles: list[Candle]) -> list[Candle]:
    """تلفیق کندل‌های M15 به کندل‌های H1 برای تحلیل تایم‌فریم بالاتر در بک‌تست."""
    return _aggregate_candles(m15_candles, 3600)


def _aggregate_h4_candles(m15_candles: list[Candle]) -> list[Candle]:
    """تلفیق کندل‌های M15 به کندل‌های H4 (دیمن این‌ها را از بریج می‌گیرد)."""
    return _aggregate_candles(m15_candles, 14400)


def htf_tail(candles: list[Candle], i: int, seconds: int, count: int) -> list[Candle]:
    """آخرین `count` کندل تایم‌فریم بالاتر تا کندل i.

    همتای `mt5.get_candles(symbol, "H1"/"H4", count)` در دیمن زنده: دیمن ۱۰۰ کندل
    H1 و ۵۰ کندل H4 می‌گیرد (`core/decide.py::HTF_REQUEST_CANDLES`)، پس بک‌تستر
    هم همان تعداد کندل کامل تلفیق‌شده می‌سازد — وگرنه تابع تصمیم در دو مسیر
    ورودی متفاوت می‌بیند.
    """
    cur_ts = candles[i].time
    start_ts = (cur_ts // seconds - (count - 1)) * seconds
    j = i
    while j > 0 and candles[j - 1].time >= start_ts:
        j -= 1
    return _aggregate_candles(candles[j:i + 1], seconds)


# ════════════════════ بک‌تستر ════════════════════

class Backtester:
    """داده‌محور: کندل‌های تاریخی را از همان «تابع تصمیم» دیمن عبور می‌دهد."""

    # اسپرد شبیه‌سازی‌شده (دلار بر اونس) — دیمن آن را از تیک بریج می‌خواند.
    # این عدد «آستانهٔ استراتژی» نیست؛ پارامتر مدل داده است.
    SPREAD_POINTS = 0.11
    # کمیسیون رفت‌وبرگشت بروکر برای هر لات — مدل هزینه، نه آستانه.
    COMMISSION_PER_LOT = 7.0

    def __init__(self, config_path: Path | None = None):
        self.cfg = load_config(config_path or DEFAULT_CONFIG_PATH, bridge_token="")
        self.eng = Engine()
        self.gates = GatesEngine(self.cfg.gates)
        self.state = SimState(balance=self.cfg.backtest_start_balance)
        self.trades: list[Trade] = []
        self.denied: list[dict] = []
        self._ticket_seq = 1000
        # b278: چند پوزیشن همزمان (پریتی با «همزمانی بدون ریسک» دیمن: max_concurrent_positions)
        self._opens: list[OpenTrade] = []
        self._cur_candle_close: float = 0.0
        self._cur_candle_ts: float = 0.0

        # منطق خروج مشترک — on_modify و on_partial در state شبیه‌ساز
        self.exits = ExitManager(
            self.cfg.position,
            on_modify=self._sim_modify,
            on_partial=self._sim_partial,
        )
        self._entry_idx = 0  # جدیدترین اندیس سیگنال پردازش‌شده
        self._last_exit_ts = 0.0  # زمان آخرین خروج — cooldown ورود
        self._last_loss_ts = 0.0  # زمان آخرین ضرر — قفل استراحت (circuit breaker)
        self._last_loss_family = ""  # b276: خانوادهٔ ستاپ آخرین ضرر (قفل خانوادگی)

        # بافر سیگنال‌های کانال (معادل self._pending_signals دیمن)
        self._pending: list[Signal] = []
        # واچ‌لیست شبیه‌ساز (معادل جدول watchlist در دفتر کل)
        self._watchlist: list[dict] = []
        # گزارش تصمیم هر کندل (برای تست برابری با دیمن)
        self.decisions: list[DecisionRecord] = []

        def _on_sim_close(ts: float) -> None:
            self._last_exit_ts = ts

        self._on_sim_close = _on_sim_close

    # ── سازگاری b278: دسترسی تک‌پوزیشنی قدیمی روی لیست پوزیشن‌ها ──
    @property
    def _open(self):
        return self._opens[0] if self._opens else None

    @_open.setter
    def _open(self, ot):
        if ot is None:
            self._opens.clear()
        else:
            self._opens = [ot]

    # ── پیش‌پردازش state ═══════════════════════════════

    def bar_inputs(self, candles: list[Candle], i: int,
                   news_windows: list[tuple[float, float]] | None = None) -> BarInputs:
        """ساخت «دادهٔ» کندل i — معادل چیزی که دیمن از بریج می‌گیرد.

        پنجرهٔ تحلیل = `cfg.analysis.candle_count` کندل (همان تعدادی که دیمن
        درخواست می‌کند)، تیک شبیه‌سازی‌شده با اسپرد ثابت، و H1/H4 تلفیق‌شده از
        همان کندل‌ها. تابع تصمیم تفاوتی بین این داده و دادهٔ بریج نمی‌بیند.
        """
        cur = candles[i]
        now_ts = float(cur.time)
        n_window = int(self.cfg.analysis.candle_count)
        htf = list(self.cfg.analysis.higher_timeframes or [])
        window = candles[max(0, i + 1 - n_window):i + 1]
        tick = Tick(
            symbol=self.cfg.symbol,
            bid=cur.close - self.SPREAD_POINTS / 2,
            ask=cur.close + self.SPREAD_POINTS / 2,
            time=cur.time,
        )
        h1_candles = (
            htf_tail(candles, i, 3600, int(HTF_REQUEST_CANDLES["H1"]))
            if "H1" in htf else []
        )
        h4_candles = (
            htf_tail(candles, i, 14400, int(HTF_REQUEST_CANDLES["H4"]))
            if "H4" in htf else []
        )
        view = self.eng.analyze(
            window, tick, h1_candles=h1_candles, h4_candles=h4_candles,
            check_news=False,
        )
        if news_windows and self._news_active(now_ts, news_windows):
            view = replace(view, news_blackout=True, news_reason="pit_news_window")
        return BarInputs(
            index=i, now_ts=now_ts, window=window, tick=tick,
            h1_candles=h1_candles, h4_candles=h4_candles, view=view,
        )

    def run(self, bars: list[dict], signals: list[Signal],
            news_windows: list[tuple[float, float]] | None = None) -> dict:
        """اجرای کامل شبیه‌ساز.

        bars:         لیست کندل‌های خام ({time, open, high, low, close, tick_volume})
        signals:      سیگنال‌ها مرتب‌شده بر اساس timestamp
        news_windows: بازه‌های بلک‌اوت خبر [(start_ts, end_ts)] — دیمن این را از
                      تقویم اقتصادی می‌گیرد. رفتار بلک‌اوت (وتوی ورود، واچ‌لیست
                      نکردن، ریسک‌فری کردن پوزیشن) همان رفتار زنده است.

        برای هر کندل، دقیقاً همان ترتیب دیمن اجرا می‌شود:
          ۱. `_exit_loop` (SL/TP، جمعه، اخبار، ExitManager)
          ۲. `_entry_loop` → `core.decide.decide_entry` → دروازه → سفارش بازار
        """
        log.info("backtest شروع شد: %d bars, %d signals", len(bars), len(signals))
        candles = self._to_candles(bars)
        news_windows = list(news_windows or [])

        for i in range(60, len(candles)):
            cur = candles[i]
            if len(candles[:i + 1]) < 60:
                continue

            # دادهٔ این کندل (همان چیزی که دیمن از بریج می‌گیرد)
            ctx = self.bar_inputs(candles, i, news_windows)
            now_ts = ctx.now_ts
            tick = ctx.tick
            view = ctx.view
            window = ctx.window

            # ── ۱) خروج (دیمن: _exit_loop اول از همه اجرا می‌شود) ──
            for _ot in list(self._opens):
                self._process_exit(candles, i, now_ts, view=view, ot=_ot)

            # ── ۲) ورود — همان تابع تصمیم زنده ──
            for s in signals:
                if s.signal_id in self._processed:
                    continue
                sig_ts = signal_timestamp(s)
                if sig_ts is not None and sig_ts > now_ts:
                    continue  # هنوز منتشر نشده
                self._processed.add(s.signal_id)
                if s.is_valid:  # همان شرط دیمن (entry/hermes.py::_entry_loop)
                    self._pending.append(s)

            self._wl_prune(now_ts)
            positions = [ot.to_broker_position(cur.close) for ot in self._opens]
            bar_logs: list[str] = []
            active_wl = self._wl_active()
            decision = decide_entry(
                eng=self.eng,
                view=view,
                candles=window,
                tick=tick,
                pending_signals=self._pending,
                active_watchlist=active_wl,
                positions=positions,
                cfg=self.cfg,
                now_ts=now_ts,
                h1_candles=ctx.h1_candles,
                h4_candles=ctx.h4_candles,
                last_loss_ts=self._last_loss_ts,
                consecutive_losses=self._consecutive_losses_today(now_ts),
                last_loss_family=self._last_loss_family,
                log_sink=lambda fmt, args: bar_logs.append(fmt % args),
            )
            expectations = DecisionRecord(
                index=i, now_ts=now_ts, logs=bar_logs,
                positions_count=len(positions),
                last_loss_ts=self._last_loss_ts,
                watchlist_in=sorted((it["item_id"], it["status"]) for it in active_wl),
                pending_in=[s.signal_id for s in self._pending],
            )
            self._apply_decision_effects(decision, now_ts, expectations)
            self.decisions.append(expectations)

            plan = decision.plan
            if plan is None:
                continue

            # ── ۳) دروازهٔ ریسک (fail-closed) — همان GatesEngine زنده ──
            account = AccountState(
                balance=self.state.balance, equity=self.state.equity,
                margin=0.0, margin_free=self.state.equity,
            )
            trades_today = self._trades_today(now_ts)
            today_pnl = self._pnl_today(now_ts)
            outcome = self.gates.evaluate(
                plan, account, positions, trades_today, today_pnl,
                atr=view.atr, spread=view.spread,
                last_loss_ts=self._last_loss_ts,
                now_ts=now_ts,
                last_loss_family=self._last_loss_family,
                weekly_pnl=self._weekly_pnl(now_ts),
                consecutive_losses=self._consecutive_losses_today(now_ts),
            )
            if not outcome.allowed:
                self.denied.append({
                    "signal": plan.plan_id, "reason": "guard",
                    "verdict": outcome.reasons,
                    "timestamp": datetime.fromtimestamp(now_ts, timezone.utc).isoformat(),
                })
                continue

            # ── ۴) اجرا — سفارش بازار در بهترین تیک (خرید: ask، فروش: bid) ──
            fill = tick.ask if plan.side == Side.BUY else tick.bid
            _new_ot = OpenTrade(
                ticket=self._ticket_seq, symbol=plan.symbol, side=plan.side,
                volume=outcome.volume, open_price=fill,
                sl=plan.stop_loss, tp=plan.take_profit,
                open_time=now_ts, plan_id=plan.plan_id, entry_rr=plan.rr,
                initial_sl=plan.stop_loss,
                grade=plan.grade,
                source=plan.source,
            )
            self._opens.append(_new_ot)
            self.exits.register_initial_sl(self._ticket_seq, plan.stop_loss)
            self._ticket_seq += 1
            if decision.executed_watchlist_item is not None:
                self._wl_update(decision.executed_watchlist_item["item_id"], "executed")
            log.info(
                "OPEN  #%d %s vol=%.2f entry=%.2f sl=%.2f tp=%.2f rr=%.2f [%s/%s]",
                _new_ot.ticket, _new_ot.side.value, _new_ot.volume,
                _new_ot.open_price, _new_ot.sl, _new_ot.tp, plan.rr,
                decision.decided_by, plan.source,
            )

        return self._summary()

    def _apply_decision_effects(self, decision, now_ts: float,
                                record: DecisionRecord) -> None:
        """اعمال اثرات جانبی تصمیم (همان کارهایی که دیمن روی لجر انجام می‌دهد)."""
        self._pending = list(decision.pending_signals)
        sig_outcome = decision.signal_outcome
        if sig_outcome is not None:
            if sig_outcome.signal in self._pending:
                self._pending.remove(sig_outcome.signal)
            if sig_outcome.decision == "WATCHLIST" and sig_outcome.watchlist_item:
                self._wl_add(sig_outcome.watchlist_item)
            elif sig_outcome.decision == "REJECT":
                self.denied.append({
                    "signal": sig_outcome.signal.signal_id,
                    "reason": "signal_rejected",
                    "detail": sig_outcome.reject_reason,
                    "timestamp": datetime.fromtimestamp(now_ts, timezone.utc).isoformat(),
                })
        for upd in decision.watchlist_updates:
            self._wl_update(upd["item_id"], upd["status"])
        if decision.proactive_watchlist_item is not None:
            item_id = decision.proactive_watchlist_item["item_id"]
            if self._wl_get(item_id) is None:
                self._wl_add(decision.proactive_watchlist_item)

        plan = decision.plan
        if plan is not None:
            record.decided_by = decision.decided_by
            record.plan_id = plan.plan_id
            record.side = plan.side.value
            record.entry = plan.entry_price
            record.sl = plan.stop_loss
            record.tp = plan.take_profit
            record.source = plan.source

    # ── واچ‌لیست شبیه‌ساز (معادل ledger) ══════════════════════

    def _wl_prune(self, now_ts: float) -> None:
        for item in self._watchlist:
            if item.get("status") == "waiting" and float(item.get("expires_at", 0.0)) <= now_ts:
                item["status"] = "expired"

    def _wl_active(self) -> list[dict]:
        active = [it for it in self._watchlist if it.get("status") == "waiting"]
        active.sort(key=lambda it: float(it.get("added_at", 0.0)))
        return active

    def _wl_get(self, item_id: str) -> dict | None:
        for it in self._watchlist:
            if it.get("item_id") == item_id:
                return it
        return None

    def _wl_add(self, item: dict) -> None:
        existing = self._wl_get(item["item_id"])
        if existing is not None:
            existing.update(item)
        else:
            self._watchlist.append(dict(item))

    def _wl_update(self, item_id: str, status: str) -> None:
        it = self._wl_get(item_id)
        if it is not None:
            it["status"] = status

    @staticmethod
    def _news_active(now_ts: float, news_windows: list[tuple[float, float]]) -> bool:
        return any(float(a) <= now_ts <= float(b) for a, b in news_windows)

    # ── خروج ══════════════════════════════════

    def _process_exit(self, candles: list[Candle], i: int, now_ts: float,
                      view=None, ot: OpenTrade | None = None) -> bool:
        """پردازش خروج پوزیشن باز — همان ترتیب `_exit_loop` دیمن.

        ترتیب زنده (entry/hermes.py::_exit_loop):
          ۱. قیمت لحظه‌ای = Bid برای خرید، Ask برای فروش
          ۲. برخورد SL/TP (قاعدهٔ `simulate_sl_tp_hit`) — در LIVE بروکر، در
             dry_run خود دیمن؛ در بک‌تست با سقف/کف کندل شبیه‌سازی می‌شود
          ۳. جمعهٔ آخر هفته (`friday_close_due`) → TIME_EXIT
          ۴. محافظت خبر (`news_riskfree_sl`) → انتقال استاپ، بدون بستن
          ۵. `ExitManager.manage` (trailing / breakeven / partial / max_hold)
        """
        if ot is None:
            ot = self._opens[0] if self._opens else None
        if ot is None:
            return False
        cur = candles[i]
        self._cur_candle_close = cur.close
        self._cur_candle_ts = now_ts

        # قیمت مرجع خروج = بهترین تیک (Bid برای خرید، Ask برای فروش)
        bid = cur.close - self.SPREAD_POINTS / 2
        ask = cur.close + self.SPREAD_POINTS / 2
        mark = bid if ot.side == Side.BUY else ask
        pos = ot.to_broker_position(mark)

        if view is None:
            past = candles[max(0, i - 200):i + 1]
            t = Tick(symbol=self.cfg.symbol, bid=bid, ask=ask, time=cur.time)
            view = self.eng.analyze(past, t, check_news=False)

        exit_reason: ExitReason | None = None
        exit_price: float = 0.0

        # ۲) برخورد SL/TP
        friday_close_utc, news_buffer_points = position_close_params(self.cfg)
        hit = self._check_sl_tp(cur, ot)
        if hit is not None:
            exit_reason, exit_price = hit
        # ۳) بستن اجباری جمعهٔ آخر هفته
        elif friday_close_due(now_ts, friday_close_utc):
            log.info(
                "خروج قبل از تعطیلی آخر هفته (Friday Weekend Close Protection): ticket=%d",
                ot.ticket,
            )
            exit_reason, exit_price = ExitReason.TIME_EXIT, mark
        else:
            # ۴) محافظت اخبار داغ — استاپ به نقطهٔ ورود امن منتقل می‌شود
            news_sl = news_riskfree_sl(
                pos,
                news_blocked=bool(getattr(view, "news_blackout", False)),
                already_partialed=ot.ticket in self.exits._partial_executed,
                buffer=news_buffer_points,
            )
            if news_sl is not None:
                self._sim_modify(ot.ticket, news_sl)
                log.info(
                    "محافظت اخبار داغ: استاپ پوزیشن #%d به نقطه ورود امن منتقل شد (News Risk-Free)",
                    ot.ticket,
                )
            # ۵) منطق خروج مشترک — همان کدی که دیمن اجرا می‌کند
            decision = self.exits.manage(pos, now_ts, atr=view.atr)
            if decision is not None:
                exit_reason, exit_price = decision

        if exit_reason is None:
            return False

        # ── ثبت ترید بسته‌شده ──
        direction = 1.0 if ot.side == Side.BUY else -1.0
        gross = direction * (exit_price - ot.open_price) * ot.volume * 100.0
        comm = -self.COMMISSION_PER_LOT * ot.volume
        pnl = round(gross + comm, 2)
        self.state.apply_pnl(pnl)
        if pnl < 0:
            self._last_loss_ts = now_ts
            try:
                from core.gates import family_of_id as _fam_of_id
                self._last_loss_family = _fam_of_id(getattr(ot, "plan_id", "") or "")
            except Exception:
                self._last_loss_family = ""

        # هماهنگی خروج با دیمن زنده: در صورت ترلینگ استاپ یا بریک‌اون، دلیل خروج اصلاح شود
        if exit_reason == ExitReason.STOP_LOSS:
            if abs(exit_price - ot.open_price) <= 0.25 or pnl == 0.0:
                exit_reason = ExitReason.BREAKEVEN
            elif pnl > 0.0:
                exit_reason = ExitReason.TRAILING_STOP

        trade = Trade(
            trade_id=f"bt-{ot.ticket}", plan_id=ot.plan_id, ticket=ot.ticket,
            symbol=ot.symbol, side=ot.side, volume=ot.volume,
            entry_price=ot.open_price, exit_price=exit_price,
            sl=ot.sl, tp=ot.tp, pnl=pnl, exit_reason=exit_reason,
            opened_at=ot.open_time, closed_at=now_ts,
            grade=ot.grade,
            source=ot.source,
            r_multiple=self._r_multiple(ot, exit_price),
        )
        self.trades.append(trade)
        self.exits.cleanup_ticket(ot.ticket)
        if ot in self._opens:
            self._opens.remove(ot)
        self._last_exit_ts = now_ts
        log.info("CLOSE #%d pnl=%+.2f reason=%s",
                 trade.ticket, pnl, exit_reason.value)
        return True

    def _check_sl_tp(self, cur: Candle, ot: OpenTrade | None = None) -> tuple[ExitReason, float] | None:
        """برخورد SL/TP در بازهٔ کندل — با «همان قاعدهٔ خالص» دیمن.

        دیمن در dry_run قیمت لحظه‌ای را به `simulate_sl_tp_hit` می‌دهد و در LIVE
        بروکر همین کار را با قیمت واقعی می‌کند. بک‌تستر همان تابع را روی
        اکسترمم‌های کندل (کف و سقف، به ترتیب زمانی محتمل) صدا می‌زند؛ هیچ
        مقایسهٔ SL/TP مستقلی این‌جا نیست. اولویت STOP_LOSS در خود تابع است.
        """
        if ot is None:
            ot = self._opens[0] if self._opens else None
        if ot is None:
            return None
        probes = (cur.low, cur.high) if ot.side == Side.BUY else (cur.high, cur.low)
        for price in probes:
            hit = simulate_sl_tp_hit(ot.to_broker_position(price))
            if hit is not None:
                return hit
        return None

    def _sim_modify(self, ticket: int, new_sl: float) -> None:
        """callback تغییر SL — در دیمن bridge، اینجا state شبیه‌ساز."""
        for ot in self._opens:
            if ot.ticket == ticket:
                ot.sl = new_sl
                return

    def _sim_partial(self, ticket: int, percent: float) -> None:
        """callback بستن پله‌ای در شبیه‌ساز — ثبت سود ۵۰٪ حجم و نصف کردن حجم باز."""
        ot = next((o for o in self._opens if o.ticket == ticket), None)
        if ot is None:
            return
        closed_vol = round(ot.volume * (percent / 100.0), 2)
        if closed_vol <= 0:
            return
        cur_price = self._cur_candle_close if self._cur_candle_close > 0 else ot.open_price
        direction = 1.0 if ot.side == Side.BUY else -1.0
        gross = direction * (cur_price - ot.open_price) * closed_vol * 100.0
        comm = -self.COMMISSION_PER_LOT * closed_vol
        pnl = round(gross + comm, 2)
        self.state.apply_pnl(pnl)
        trade = Trade(
            trade_id=f"bt-{ot.ticket}-part", plan_id=ot.plan_id, ticket=ot.ticket,
            symbol=ot.symbol, side=ot.side, volume=closed_vol,
            entry_price=ot.open_price, exit_price=cur_price,
            sl=ot.sl, tp=ot.tp, pnl=pnl, exit_reason=ExitReason.PARTIAL_TP,
            opened_at=ot.open_time, closed_at=self._cur_candle_ts if self._cur_candle_ts > 0 else ot.open_time,
            grade=ot.grade,
            source=ot.source,
            r_multiple=self._r_multiple(ot, cur_price),
        )
        self.trades.append(trade)
        ot.volume = round(ot.volume - closed_vol, 2)
        log.info("PARTIAL #%d vol=%.2f pnl=%+.2f remaining_vol=%.2f",
                 ot.ticket, closed_vol, pnl, ot.volume)

    # ── کمکی ══════════════════════════════════

    @staticmethod
    def _to_candles(bars: list[dict]) -> list[Candle]:
        out = []
        for b in bars:
            out.append(Candle(
                time=int(b["time"]), open=float(b["open"]), high=float(b["high"]),
                low=float(b["low"]), close=float(b["close"]),
                volume=int(b.get("tick_volume", 0)),
            ))
        out.sort(key=lambda c: c.time)
        return out

    @staticmethod
    def _signal_ts(s: Signal) -> float:
        """زمان سیگنال — همان پارسر دیمن (core/decide.py::signal_timestamp)."""
        ts = signal_timestamp(s)
        return 0.0 if ts is None else ts

    def _trades_today(self, now_ts: float) -> int:
        day = datetime.fromtimestamp(now_ts, timezone.utc).date()
        today_trades = [t for t in self.trades if datetime.fromtimestamp(t.closed_at, timezone.utc).date() == day]
        return len({t.ticket for t in today_trades})

    def _pnl_today(self, now_ts: float) -> float:
        day = datetime.fromtimestamp(now_ts, timezone.utc).date()
        return sum(t.pnl for t in self.trades
                   if datetime.fromtimestamp(t.closed_at, timezone.utc).date() == day)

    def _weekly_pnl(self, now_ts: float) -> float:
        """PnL هفتهٔ جاری از دوشنبه ۰۰:۰۰ UTC — همان تعریف دفتر کل زنده."""
        dt = datetime.fromtimestamp(now_ts, timezone.utc)
        start_of_week = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        start_of_week = start_of_week - timedelta(days=dt.weekday())
        week_ts = start_of_week.timestamp()
        return sum(t.pnl for t in self.trades if t.closed_at >= week_ts)

    def _consecutive_losses_today(self, now_ts: float) -> int:
        day = datetime.fromtimestamp(now_ts, timezone.utc).date()
        today_trades = [t for t in self.trades if datetime.fromtimestamp(t.closed_at, timezone.utc).date() == day]
        streak = 0
        for t in reversed(today_trades):
            if hasattr(t, "exit_reason") and "BREAKEVEN" in str(t.exit_reason) or abs(t.pnl) < 2.0:
                continue
            if t.pnl < 0:
                streak += 1
            elif t.pnl > 0:
                break
        return streak

    @staticmethod
    def _r_multiple(ot: OpenTrade, exit_price: float) -> float:
        ref_sl = ot.initial_sl if ot.initial_sl > 0 else ot.sl
        risk = abs(ot.open_price - ref_sl)
        if risk <= 0:
            return 0.0
        direction = 1.0 if ot.side == Side.BUY else -1.0
        return round(direction * (exit_price - ot.open_price) / risk, 3)

    # ── خروجی ══════════════════════════════════

    def _summary(self) -> dict:
        n = len(self.trades)
        wins = [t for t in self.trades if t.pnl > 0]
        losses = [t for t in self.trades if t.pnl <= 0]
        total_pnl = sum(t.pnl for t in self.trades)

        def avg(ts):
            return sum(getattr(t, "r_multiple", 0) for t in ts) / len(ts) if ts else 0.0

        summary = {
            "config": {
                "symbol": self.cfg.symbol,
                "timeframe": self.cfg.analysis.timeframe,
                "start_balance": self.cfg.backtest_start_balance,
                "min_rr": self.cfg.gates.min_rr,
                "min_grade": self.cfg.gates.min_grade,
                "risk_per_trade_pct": self.cfg.gates.risk_per_trade_pct,
                "max_open_positions": self.cfg.gates.max_open_positions,
                "max_daily_trades": self.cfg.gates.max_daily_trades,
                "max_daily_loss_pct": self.cfg.gates.max_daily_loss_pct,
                "min_atr_stop_mult": self.cfg.gates.min_atr_stop_mult,
                "breakeven_rr": self.cfg.position.breakeven_rr,
                "trailing_start_rr": self.cfg.position.trailing_start_rr,
                "max_hold_hours": self.cfg.position.max_hold_hours,
            },
            "start_balance": self.cfg.backtest_start_balance,
            "end_balance": round(self.state.balance, 2),
            "total_pnl": round(total_pnl, 2),
            "total_trades": n,
            "wins": len(wins), "losses": len(losses),
            "win_rate": round(100.0 * len(wins) / n, 1) if n else 0.0,
            "avg_r": round(avg(self.trades), 3),
            "avg_r_wins": round(avg(wins), 3),
            "avg_r_losses": round(avg(losses), 3),
            "trades": [
                {
                    "signal": t.plan_id,
                    "source": t.source,
                    "grade": t.grade.value if hasattr(t.grade, "value") else str(t.grade),
                    "side": t.side.value if hasattr(t.side, "value") else str(t.side),
                    "entry": t.entry_price, "sl": t.sl, "tp": t.tp,
                    "exit_price": t.exit_price, "pnl": round(t.pnl, 2),
                    "r_multiple": round(t.r_multiple, 3),
                    "exit_reason": t.exit_reason.value if hasattr(t.exit_reason, "value") else str(t.exit_reason),
                    "opened_at": t.opened_at, "closed_at": t.closed_at,
                    "volume": t.volume,
                }
                for t in self.trades
            ],
            "denied_count": len(self.denied),
            "denied": self.denied[:30],
        }
        return summary

    @property
    def _processed(self) -> set:
        """شناسه سیگنال‌های پردازش‌شده (signal_id، نه id object)."""
        if not hasattr(self, "_processed_set"):
            self._processed_set = set()
        return self._processed_set


# ════════════════════ CLI ════════════════════

def main() -> None:
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    ap = argparse.ArgumentParser(description="بک‌تست هرمس — همان کد تصمیم دیمن زنده")
    ap.add_argument("--bars", default="data/bt_m15_fresh.json",
                    help="فایل JSON کندل‌ها")
    ap.add_argument("--signals", default="data/signals/signals_log.json",
                    help="فایل JSON سیگنال‌ها")
    ap.add_argument("--out", default="data/backtest_result.json",
                    help="فایل خروجی نتایج")
    args = ap.parse_args()

    bars = json.loads(Path(args.bars).read_text())
    if isinstance(bars, dict):
        bars = bars.get("rates") or bars.get("data") or bars.get("bars") or []

    # بارگذاری سیگنال‌ها
    raw_sigs = json.loads(Path(args.signals).read_text())
    if isinstance(raw_sigs, dict):
        raw_sigs = raw_sigs.get("data", [])
    signals = _load_signals(raw_sigs)
    log.info("loaded %d signals", len(signals))

    bt = Backtester()
    result = bt.run(bars, signals)

    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2))
    _print_report(result)
    print(f"\nنتایج کامل در {args.out}")


def _load_signals(raw_sigs: list[dict]) -> list[Signal]:
    from adapters.signals import SignalsAdapter
    from pathlib import Path as P
    # reuse parser
    ad = SignalsAdapter(P("data/signals/signals_log.json"), P("/tmp/_bt_state.json"))
    out = []
    for item in raw_sigs:
        sig = ad._parse(item)
        if sig is not None:
            out.append(sig)
    return out


def _print_report(r: dict) -> None:
    print("\n" + "═" * 52)
    print("               گزارش بک‌تست هرمس")
    print("═" * 52)
    print(f"  دوره:        {r['config']['timeframe']} XAUUSD")
    print(f"  تریدها:      {r['total_trades']}")
    print(f"  برنده:       {r['wins']} | بازنده: {r['losses']}")
    print(f"  وین‌ریت:      {r['win_rate']}%")
    print(f"  PnL کل:      {r['total_pnl']:+.2f} USD")
    print(f"  موجودی:      {r['start_balance']:.2f} → {r['end_balance']:.2f}")
    print(f"  میانگین R:   {r['avg_r']:+.3f}")
    print(f"  R برنده:     {r['avg_r_wins']:+.3f} | R بازنده: {r['avg_r_losses']:+.3f}")
    print(f"  رد شده:      {r['denied_count']}")
    print("═" * 52)
    for d in r["denied"][:10]:
        print(f"  🚫 {d['signal']}: {d['reason']} {d.get('verdict','')}")


if __name__ == "__main__":
    main()
