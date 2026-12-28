"""B1: تست برابری دیمن ↔ بک‌تستر روی کندل‌های واقعی.

هدف: اثبات این‌که «تصمیم» در دو مسیر یکی است، نه این‌که هر دو اجرا می‌شوند.

  - مسیر دیمن: `entry/hermes.py::_entry_loop` واقعی، با بریج/نوتیفای/سیگنال
    قلابی و لجر در حافظه (`Ledger(":memory:")`)، ساعت فریز‌شده روی زمان کندل.
  - مسیر بک‌تستر: `entry/backtest.py::Backtester.run` روی همان کندل‌ها.

هر دو مسیر همان کندل‌ها، همان تیک، همان کانفیگ، همان موتور و همان ساعت را
می‌بینند؛ پس اگر تصمیم‌ها (و لاگ‌ها) یکی نباشند، یعنی جایی نسخهٔ دومی از
استراتژی باقی مانده است.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from core.db import Ledger
from core.engine import Engine
from core.entities import (
    AccountState,
    BrokerPosition,
    ExitReason,
    Order,
    OrderStatus,
    Signal,
    Side,
    Tick,
)
from core.exits import (
    ExitManager,
    friday_close_due,
    news_riskfree_sl,
    simulate_sl_tp_hit,
)
from core.gates import GatesEngine
from core.params import DEFAULT_CONFIG_PATH, load_config
from entry.backtest import (
    Backtester,
    OpenTrade,
    htf_tail,
    position_close_params,
)

REPO = Path(__file__).resolve().parent.parent
DATA = REPO / "data" / "bt_m15_fresh.json"


# ══════════════════════ دادهٔ طلایی ══════════════════════

def golden_bars(start: int = 0, count: int = 400) -> list[dict]:
    """برش قطعی از کندل‌های واقعی M15 — دادهٔ تحقیق، در ریپو track شده."""
    assert DATA.exists(), f"دادهٔ تحقیق گم شده: {DATA}"
    bars = json.loads(DATA.read_text())[start:start + count]
    assert len(bars) == count
    return bars


def make_signal(sig_id: str, side: Side, entry: float, sl: float, tp: float,
                ts_iso: str) -> Signal:
    return Signal(
        signal_id=sig_id, raw_text=f"{side.value} XAUUSD @ {entry}", symbol="XAUUSD",
        side=side, entry=entry, sl=sl, tp=tp, rr=2.0, confidence=0.85,
        timestamp=ts_iso, source="test_channel",
    )


# ══════════════════════ هارنس دیمن ══════════════════════

class _FakeMt5:
    """بریج قلابی — همان داده‌ای را می‌دهد که بک‌تستر از کندل‌ها می‌سازد."""

    def __init__(self, harness: "DaemonHarness"):
        self.h = harness

    def get_candles(self, symbol: str, timeframe: str, count: int):
        if symbol != self.h.cfg.symbol:
            # دادهٔ بین‌بازاری (EURUSD/USDJPY) در این تست نیست → دیمن None می‌گیرد
            raise RuntimeError(f"no intermarket feed for {symbol}")
        i = self.h.index
        candles = self.h.candles
        if timeframe == self.h.cfg.analysis.timeframe:
            return candles[max(0, i + 1 - count):i + 1]
        if timeframe == "H1":
            return htf_tail(candles, i, 3600, count)
        if timeframe == "H4":
            return htf_tail(candles, i, 14400, count)
        raise RuntimeError(f"unexpected timeframe {timeframe}")

    def get_tick(self, symbol: str):
        cur = self.h.candles[self.h.index]
        spread = Backtester.SPREAD_POINTS
        return Tick(symbol=symbol, bid=cur.close - spread / 2,
                    ask=cur.close + spread / 2, time=cur.time)

    def get_account(self):
        bal = self.h.balance
        return AccountState(balance=bal, equity=bal, margin=0.0, margin_free=bal)

    def get_open_positions(self, symbol: str):
        return []

    def get_history_deals(self, days: int = 1, symbol: str = ""):
        return []

    def place_order(self, order_id: str, symbol: str, side: Side, volume: float,
                    sl: float, tp: float):
        return Order(
            order_id=order_id, plan_id="", ticket=1, symbol=symbol, side=side,
            volume=volume, price=self.get_tick(symbol).ask if side == Side.BUY
            else self.get_tick(symbol).bid,
            sl=sl, tp=tp, status=OrderStatus.FILLED, created_at=self.h.now_ts,
        )

    def modify_position(self, *a, **k):
        return True


class _FakeNotify:
    """نوتیفای قلابی — فقط ثبت می‌کند."""

    def __init__(self):
        self.calls: list[tuple] = []

    def __getattr__(self, name):
        def _rec(*args, **kwargs):
            self.calls.append((name, args, kwargs))
        return _rec


class _FakeSignals:
    """آداپتور سیگنال قلابی — همان سیگنال‌هایی که بک‌تستر می‌بیند."""

    def __init__(self, signals: list[Signal], harness: "DaemonHarness"):
        self._signals = list(signals)
        self._h = harness
        self._seen: set[str] = set()

    def read_new(self, current_price: float = 0.0):
        from core.decide import signal_timestamp
        out = []
        for s in self._signals:
            if s.signal_id in self._seen:
                continue
            ts = signal_timestamp(s)
            if ts is not None and ts > self._h.now_ts:
                continue
            self._seen.add(s.signal_id)
            out.append(s)
        return out


class _FakeLearner:
    def adapt(self, led):
        return None


class DaemonHarness:
    """دیمن واقعی با زیرساخت قلابی — برای اجرای `_entry_loop` روی کندل تاریخ."""

    def __init__(self, bars: list[dict], signals: list[Signal]):
        import entry.hermes as hermes

        self.hermes = hermes
        self.cfg = load_config(DEFAULT_CONFIG_PATH, bridge_token="")
        self.candles = Backtester()._to_candles(bars)
        self.index = 0
        self.now_ts = float(self.candles[0].time)
        self.balance = self.cfg.backtest_start_balance

        d = hermes.HermesDaemon.__new__(hermes.HermesDaemon)
        d.cfg = self.cfg
        d.dry_run = True
        d.mt5 = _FakeMt5(self)
        d.notify = _FakeNotify()
        d.signals = _FakeSignals(signals, self)
        d.learner = _FakeLearner()
        d.led = Ledger(Path(":memory:"))
        d.eng = Engine()
        d.gates = GatesEngine(self.cfg.gates)
        d.exits = ExitManager(self.cfg.position)
        d._pending_signals = []
        d._last_loss_time = 0.0
        d._last_atr = 0.0
        d._exit_loop = lambda: None  # مسیر خروج در تست‌های خروج جدا سنجیده می‌شود
        self.daemon = d

        self.decisions: dict[int, object] = {}
        self.logs: dict[int, list[str]] = {}
        self.inputs: dict[int, dict] = {}
        self._capture = True

    # ── اجرا ──────────────────────────────────────────

    def step(self, i: int):
        """یک پاس `_entry_loop` روی کندل i با ساعت فریز‌شده."""
        import core.decide as decide_mod

        self.index = i
        self.now_ts = float(self.candles[i].time)
        real_time = self.hermes.time.time
        recorded = {}

        def _frozen():
            return self.now_ts

        original_decide = self.hermes.decide_entry

        def _recording_decide(**kwargs):
            captured: list[str] = []
            orig_sink = kwargs.get("log_sink")

            def sink(fmt, args):
                captured.append(fmt % args)
                if orig_sink is not None:
                    orig_sink(fmt, args)

            kwargs["log_sink"] = sink
            recorded["wl_in"] = sorted(
                (it["item_id"], it["status"]) for it in kwargs["active_watchlist"]
            )
            recorded["pending_in"] = [s.signal_id for s in kwargs["pending_signals"]]
            result = original_decide(**kwargs)
            recorded["decision"] = result
            recorded["logs"] = captured
            return result

        self.hermes.time.time = _frozen
        # ماژول time مشترک است؛ core.decide/core.db هم ساعت فریز را می‌بینند
        try:
            self.hermes.decide_entry = _recording_decide
            self.daemon._entry_loop()
        finally:
            self.hermes.decide_entry = original_decide
            self.hermes.time.time = real_time

        self.decisions[i] = recorded.get("decision")
        self.logs[i] = recorded.get("logs", [])
        self.inputs[i] = {
            "wl": recorded.get("wl_in", []),
            "pending": recorded.get("pending_in", []),
        }
        assert decide_mod is not None
        return recorded.get("decision")

    # ── وضعیت مشترک برای مقایسه ────────────────────────

    def active_watchlist(self) -> list[tuple[str, str]]:
        items = self.daemon.led.get_active_watchlist(self.cfg.symbol)
        return sorted((it["item_id"], it["status"]) for it in items)

    def pending_count(self) -> int:
        return len(self.daemon._pending_signals)


# ══════════════════════ ۱) برابری تصمیم ورود ══════════════════════

def test_entry_decision_parity_daemon_vs_backtest():
    """تصمیم ورود و لاگ‌های دیمن و بک‌تستر روی یک سری کندل واقعی یکی است.

    هر دو مسیر از کندل ۶۰ تا آخر اجرا می‌شوند؛ برای هر کندل که بک‌تستر در آن
    پوزیشن باز ندارد (پس هر دو مسیر پوزیشن خالی می‌بینند) عیناً مقایسه می‌شود:
    «چه کسی برنده شد»، پلن (ورود/استاپ/تارگت/سورس)، لاگ‌ها، بافر سیگنال و
    وضعیت واچ‌لیست.
    """
    # b268: با تارگت ۳R و BE ۱.۳R پوزیشن‌ها طولانی‌تر باز می‌مانند؛ این پنجره
    # از دادهٔ طلایی ۱۶۲ کندل قابل‌مقایسه دارد (پنجرهٔ ۰ فقط ۲۵تا داشت)
    bars = golden_bars(1200, 400)
    signals: list[Signal] = []
    bt = Backtester()
    bt.run(bars, signals)

    harness = DaemonHarness(bars, signals)
    compared = 0
    plan_bars = 0
    for i in range(60, len(bt._to_candles(bars))):
        # کپی مستقل از تصمیم بک‌تستر (بک‌تستر قبلاً کل سری را اجرا کرده)
        rec = bt.decisions[i - 60]
        assert rec.index == i
        if rec.positions_count > 0 or rec.last_loss_ts > 0.0:
            continue  # دیمن قلابی پوزیشن باز ندارد → مقایسه معتبر نیست
        dm = harness.step(i)
        assert dm is not None, f"دیمن در کندل {i} تصمیمی نگرفت"
        assert dm.decided_by == rec.decided_by, (
            f"کندل {i}: برنده در دیمن {dm.decided_by} ولی در بک‌تستر {rec.decided_by}"
        )
        assert rec.logs == harness.logs[i], (
            f"کندل {i}: لاگ‌های تصمیم یکسان نیست\n"
            f"  backtest={rec.logs}\n  daemon  ={harness.logs[i]}"
        )
        if dm.plan is not None:
            plan_bars += 1
            assert (dm.plan.plan_id, dm.plan.side, dm.plan.entry_price,
                    dm.plan.stop_loss, dm.plan.take_profit, dm.plan.source) == (
                rec.plan_id, Side(rec.side), rec.entry, rec.sl, rec.tp, rec.source)
        assert harness.inputs[i]["wl"] == rec.watchlist_in, (
            f"کندل {i}: ورودی واچ‌لیست دو مسیر یکی نیست\n"
            f"  backtest={rec.watchlist_in}\n  daemon  ={harness.inputs[i]['wl']}"
        )
        assert harness.inputs[i]["pending"] == rec.pending_in, (
            f"کندل {i}: بافر سیگنال دو مسیر یکی نیست\n"
            f"  backtest={rec.pending_in}\n  daemon  ={harness.inputs[i]['pending']}"
        )
        compared += 1

    assert compared > 100, f"مقایسهٔ کافی انجام نشد: {compared}"
    assert plan_bars > 0, "هیچ کندلی پلن واقعی نداشت — تست بی‌محتوا می‌شد"


def test_entry_decision_parity_with_channel_signal():
    """سیگنال کانال: تصمیم مشترک روی سیگنال واقعی (ورود بازار، نه پلن جدید)."""
    bars = golden_bars(0, 200)
    ts = bars[70]["time"]

    def iso(t: float) -> str:
        from datetime import datetime, timezone
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # سیگنالی که قیمت بازار از آن عبور نکرده و اعتبارسنجی را رد می‌کند
    sig = make_signal(
        "sig-parity-buy", Side.BUY,
        entry=float(bars[70]["close"]), sl=float(bars[70]["close"]) - 6.0,
        tp=float(bars[70]["close"]) + 12.0, ts_iso=iso(ts),
    )
    assert sig.is_valid

    bt = Backtester()
    bt.run(bars, [sig])
    rec = next(r for r in bt.decisions if r.index >= 70)

    harness = DaemonHarness(bars, [sig])
    dm = None
    for i in range(60, 200):
        cur = bt.decisions[i - 60]
        if i >= 70 and cur.positions_count == 0 and cur.last_loss_ts == 0.0:
            dm = harness.step(i)
            assert dm.decided_by == cur.decided_by, (
                f"کندل {i}: دیمن {dm.decided_by} ≠ بک‌تستر {cur.decided_by}"
            )
            assert cur.logs == harness.logs[i]
        else:
            harness.step(i)
    assert dm is not None and rec is not None


# ══════════════════════ ۴) اختلاف تاریخی b247: قاعدهٔ «فقط بک‌تستری» ═══════════

def test_b247_signal_rule_parity_spike_through_tp():
    """b247: بک‌تستر قدیم سیگنالی را که TP آن قبل از ورود لمس شده بود باطل می‌کرد
    (`target_reached_before_entry`) — قاعده‌ای که دیمن زنده هرگز نداشت. B1 آن نسخهٔ
    دوم را حذف کرد. این تست روی همان کندل‌های اختلاف، برابری را pin می‌کند:
    دیمن واقعی و بک‌تستر هر دو سیگنال را در کندل ۶۰ اجرا می‌کنند.
    """
    base_ts = 1793268000.0
    sig = Signal(
        signal_id="sig-b247-tp-first", raw_text="BUY", symbol="XAUUSD",
        side=Side.BUY, entry=2010.0, sl=1990.0, tp=2030.0,
        rr=2.0, confidence=0.85, timestamp="2026-10-29T10:00:00Z",
    )
    bars = [{"time": base_ts - (60 - i) * 900, "open": 2000.0, "high": 2002.0,
             "low": 1998.0, "close": 2000.0, "tick_volume": 100} for i in range(60)]
    bars.append({"time": base_ts, "open": 2000.0, "high": 2002.0, "low": 1998.0,
                 "close": 2000.0, "tick_volume": 100})
    bars.append({"time": base_ts + 900, "open": 2020.0, "high": 2035.0, "low": 2015.0,
                 "close": 2030.0, "tick_volume": 100})   # تارگت بدون لمس ورود
    bars.append({"time": base_ts + 1800, "open": 2015.0, "high": 2015.0, "low": 2005.0,
                 "close": 2010.0, "tick_volume": 100})

    bt = Backtester()
    bt.run(bars, [sig])
    assert [d.get("reason") for d in bt.denied].count("target_reached_before_entry") == 0
    bt_first = next(d for d in bt.decisions if d.decided_by != "none")

    harness = DaemonHarness(bars, [sig])
    for i in range(60, len(bars)):
        harness.step(i)
    dm_first_bar = min(i for i, d in harness.decisions.items()
                       if d is not None and d.decided_by != "none")
    dm_first = harness.decisions[dm_first_bar]

    assert bt_first.decided_by == dm_first.decided_by == "signal"
    assert bt_first.plan_id == dm_first.plan.plan_id == "plan-sig-b247-tp-first"
    assert (bt_first.side, bt_first.entry, bt_first.sl, bt_first.tp) == (
        dm_first.plan.side.value, dm_first.plan.entry_price,
        dm_first.plan.stop_loss, dm_first.plan.take_profit,
    )
    assert len([t for t in bt.trades if t.plan_id == "plan-sig-b247-tp-first"]) == 1
    assert [n for n, _a, _k in harness.daemon.notify.calls].count("trade_opened") >= 1


# ══════════════════════ ۵) قاعده‌های خروج ══════════════════════

def _open_position(bt: Backtester, *, side: Side = Side.BUY, open_price: float,
                   sl: float, tp: float, open_time: float) -> OpenTrade:
    ot = OpenTrade(
        ticket=900, symbol=bt.cfg.symbol, side=side, volume=0.10,
        open_price=open_price, sl=sl, tp=tp, open_time=open_time,
        plan_id="parity-pos", entry_rr=2.0, initial_sl=sl,
    )
    bt._open = ot
    bt.exits.register_initial_sl(ot.ticket, sl)
    return ot


def _flat_bars(start_ts: float, count: int = 70, price: float = 2000.0) -> list[dict]:
    return [
        {"time": start_ts + i * 900, "open": price, "high": price + 0.4,
         "low": price - 0.4, "close": price, "tick_volume": 100}
        for i in range(count)
    ]


def test_exit_friday_close_parity():
    """بستن جمعهٔ آخر هفته — همان قاعده‌ای که فقط در دیمن بود (`friday_close_due`)."""
    from datetime import datetime, timezone

    # جمعه ۲۰۲۶-۰۱-۰۲ — سری ۷۰ کندلی (۱۷.۵ ساعت) که آخرین کندلش ۲۰:۳۰ UTC جمعه است
    friday_2030 = datetime(2026, 1, 2, 20, 30, tzinfo=timezone.utc).timestamp()
    friday_start = friday_2030 - 69 * 900
    assert datetime.fromtimestamp(friday_start, timezone.utc).weekday() == 4
    bars = _flat_bars(friday_start, 70)
    friday_close_utc, _ = position_close_params(Backtester().cfg)

    bt = Backtester()
    # پوزیشن سودده با استاپ/تارگت دور (هیچ برخوردی رخ نمی‌دهد)
    _open_position(bt, open_price=2000.0, sl=1990.0, tp=2100.0, open_time=friday_start)
    bt.run(bars, [])

    # اولین کندلی که قاعدهٔ جمعه را فعال می‌کند (۲۰:۱۵ UTC، نه ۲۰:۳۰)
    due_idx = next(i for i, b in enumerate(bars)
                   if friday_close_due(float(b["time"]), friday_close_utc))
    due_bar = bars[due_idx]
    assert friday_close_due(float(due_bar["time"]), friday_close_utc) is True
    assert due_idx == len(bars) - 2, "قاعده باید در ۲۰:۱۵ (۲ کندل آخر) فعال شود"
    assert len(bt.trades) == 1
    trade = bt.trades[0]
    assert trade.exit_reason == ExitReason.TIME_EXIT
    # قیمت خروج = Bid کندل همان لحظه (کمیسیون/اسپرد مدل هزینه‌اند، نه آستانه)
    expected = due_bar["close"] - Backtester.SPREAD_POINTS / 2
    assert trade.exit_price == pytest.approx(expected, abs=1e-9)
    assert trade.closed_at == float(due_bar["time"])


def test_exit_news_riskfree_parity():
    """محافظت اخبار — استاپ به سربه‌سر منتقل می‌شود و پوزیشن بسته نمی‌شود."""
    from datetime import datetime, timezone

    start = datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc).timestamp()
    bars = _flat_bars(start, 70, price=2005.0)
    _, buffer = position_close_params(Backtester().cfg)
    window = (start + 69 * 900, start + 69 * 900 + 900)

    bt = Backtester()
    _open_position(bt, open_price=2000.0, sl=1990.0, tp=2100.0, open_time=start)
    # ۱) قاعدهٔ خالص روی همان پوزیشن (استاپ اولیه ۱۹۹۰، قیمت ۲۰۰۴.۹۴۵ در سود)
    pos = BrokerPosition(
        ticket=900, symbol=bt.cfg.symbol, side=Side.BUY, volume=0.10,
        open_price=2000.0, current_price=bars[-1]["close"] - Backtester.SPREAD_POINTS / 2,
        sl=1990.0, tp=2100.0, profit=4.94, swap=0.0, open_time=start,
        comment="parity-pos", initial_sl=1990.0,
    )
    expected_sl = news_riskfree_sl(pos, news_blocked=True, already_partialed=False,
                                  buffer=buffer)
    assert expected_sl == pytest.approx(2000.0 + buffer)

    bt.run(bars, [], news_windows=[window])
    ot = bt._open

    # ۲) بک‌تستر همان کار را کرد: استاپ جابه‌جا شد و پوزیشن باز است
    assert ot is not None, "پوزیشن نباید در بلک‌اوت خبر بسته شود"
    assert ot.sl == pytest.approx(expected_sl)
    assert [t for t in bt.trades if t.exit_reason == ExitReason.TIME_EXIT] == []
    # ۳) بعد از بستن پله‌ای، همین قاعده دست‌نخورده می‌ماند
    assert news_riskfree_sl(pos, news_blocked=True, already_partialed=True,
                            buffer=buffer) is None
    # ۴) بدون بلک‌اوت خبر هیچ تغییری نکنیم
    assert news_riskfree_sl(pos, news_blocked=False, already_partialed=False,
                            buffer=buffer) is None


def test_exit_dry_run_sl_tp_parity():
    """برخورد SL/TP (شبیه‌سازی dry_run دیمن) — با همان تابع خالص."""
    from datetime import datetime, timezone

    start = datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc).timestamp()

    # ── الف) کندلی که کف آن استاپ را می‌زند ──
    bars = _flat_bars(start, 70, price=2000.0)
    bars[-1] = {"time": bars[-1]["time"], "open": 2000.0, "high": 2001.0,
                "low": 1988.0, "close": 1995.0, "tick_volume": 100}
    bt = Backtester()
    ot = _open_position(bt, open_price=2000.0, sl=1990.0, tp=2100.0, open_time=start)
    bt.run(bars, [])

    pos = ot.to_broker_position(bars[-1]["low"])
    expected = simulate_sl_tp_hit(pos)
    assert expected == (ExitReason.STOP_LOSS, 1990.0)
    assert bt.trades, "بک‌تستر باید پوزیشن را ببندد"
    assert bt.trades[0].exit_reason == ExitReason.STOP_LOSS
    assert bt.trades[0].exit_price == pytest.approx(expected[1])

    # ── ب) کندلی که هم استاپ و هم تارگت را می‌زند → اولویت STOP_LOSS ──
    bars2 = _flat_bars(start, 70, price=2000.0)
    bars2[-1] = {"time": bars2[-1]["time"], "open": 2000.0, "high": 2105.0,
                 "low": 1985.0, "close": 2050.0, "tick_volume": 100}
    bt2 = Backtester()
    ot2 = _open_position(bt2, open_price=2000.0, sl=1990.0, tp=2100.0, open_time=start)
    bt2.run(bars2, [])
    both = simulate_sl_tp_hit(ot2.to_broker_position(1985.0))
    assert both == (ExitReason.STOP_LOSS, 1990.0)  # اولویت استاپ در تابع خالص
    assert bt2.trades[0].exit_reason == ExitReason.STOP_LOSS
    assert bt2.trades[0].exit_price == pytest.approx(1990.0)

    # ── ج) کندلی که فقط تارگت را می‌زند ──
    bars3 = _flat_bars(start, 70, price=2000.0)
    bars3[-1] = {"time": bars3[-1]["time"], "open": 2000.0, "high": 2104.0,
                 "low": 1999.0, "close": 2100.0, "tick_volume": 100}
    bt3 = Backtester()
    ot3 = _open_position(bt3, open_price=2000.0, sl=1990.0, tp=2100.0, open_time=start)
    bt3.run(bars3, [])
    hit_tp = simulate_sl_tp_hit(ot3.to_broker_position(bars3[-1]["high"]))
    assert hit_tp == (ExitReason.TAKE_PROFIT, 2100.0)
    assert bt3.trades[0].exit_reason == ExitReason.TAKE_PROFIT
    assert bt3.trades[0].exit_price == pytest.approx(2100.0)


# ══════════════════════ ۳) اولویت انتخاب پلن ══════════════════════

class _StubEngine:
    """موتور قلابی — فقط برای اثبات ترتیب اولویت (سیگنال > واچ‌لیست > SMC > EMA)."""

    def __init__(self, signal_result=None, smc_plan=None, ema_plan=None):
        self.signal_result = signal_result
        self.smc_plan = smc_plan
        self.ema_plan = ema_plan
        self.smc_called = 0
        self.ema_called = 0

    def evaluate_signal(self, *a, **k):
        return self.signal_result or ("REJECT", None, None)

    def plan_from_smc(self, *a, **k):
        self.smc_called += 1
        return self.smc_plan

    def plan_from_analysis(self, *a, **k):
        self.ema_called += 1
        return self.ema_plan


def _plan(plan_id: str, source: str):
    from core.entities import Plan, SetupGrade
    return Plan(
        plan_id=plan_id, symbol="XAUUSD", side=Side.BUY, entry_price=2000.0,
        stop_loss=1990.0, take_profit=2020.0, volume=0.1, grade=SetupGrade.A,
        source=source, timeframe="M15", rr=2.0, confidence=0.9, reasoning="test",
    )


def _in_session_index(candles, start: int = 100) -> int:
    """اولین کندل داخل سشن معاملاتی (Mon–Thu، ۰۳:۰۰–۱۸:۰۰ UTC) — نه جمعه، نه آخر هفته."""
    from datetime import datetime, timezone

    for i in range(start, len(candles)):
        d = datetime.fromtimestamp(candles[i].time, timezone.utc)
        if d.weekday() <= 3 and 3 <= d.hour <= 18:
            return i
    raise AssertionError("کندل داخل سشن پیدا نشد")


def test_priority_order_signal_beats_watchlist_beats_smc_beats_ema():
    """ترتیب اولویت همان ترتیب دیمن است — روی کندل واقعی، با موتور کنترل‌شده."""
    from core.decide import decide_entry

    bars = golden_bars(0, 400)
    bt = Backtester()
    candles = bt._to_candles(bars)
    idx = _in_session_index(candles)
    ctx = bt.bar_inputs(candles, idx)
    from datetime import datetime, timezone
    now_iso = datetime.fromtimestamp(ctx.now_ts, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    sig = make_signal("sig-prio", Side.BUY, ctx.tick.mid - 0.3,
                      ctx.tick.mid - 8.0, ctx.tick.mid + 16.0, now_iso)
    wl_item = {
        "item_id": "wl-prio", "signal_id": "sig-prio", "symbol": "XAUUSD",
        "side": "BUY", "entry_price": ctx.tick.mid - 0.2,
        "trigger_price": ctx.tick.mid - 0.2, "sl": ctx.tick.mid - 8.0,
        "tp": ctx.tick.mid + 16.0, "added_at": ctx.now_ts - 60.0,
        "expires_at": ctx.now_ts + 3600.0, "status": "waiting", "reason": "test",
    }

    def call(eng, pending, wl):
        return decide_entry(
            eng=eng, view=ctx.view, candles=ctx.window, tick=ctx.tick,
            pending_signals=pending, active_watchlist=wl, positions=[],
            cfg=bt.cfg, now_ts=ctx.now_ts, h1_candles=ctx.h1_candles,
            h4_candles=ctx.h4_candles, last_loss_ts=0.0,
        )

    smc = _plan("smc-1", "smc_fvg")
    ema = _plan("ema-1", "analysis")

    # ۱) SMC زودتر از EMA می‌آید (و EMA اصلاً صدا زده نمی‌شود)
    eng = _StubEngine(smc_plan=smc, ema_plan=ema)
    d = call(eng, [], [])
    assert d.decided_by == "smc" and d.plan.plan_id == "smc-1"
    assert eng.smc_called == 1 and eng.ema_called == 0

    # ۲) واچ‌لیست فعال، SMC را کنار می‌زند
    eng = _StubEngine(smc_plan=smc, ema_plan=ema)
    d = call(eng, [], [wl_item])
    assert d.decided_by == "watchlist", f"واچ‌لیست باید برنده شود: {d.decided_by}"
    assert d.executed_watchlist_item is not None
    assert eng.smc_called == 0

    # ۳) سیگنال EXECUTE بر همه مقدم است
    eng = _StubEngine(
        signal_result=("EXECUTE", _plan("sig-plan", "sig_test"), None),
        smc_plan=smc, ema_plan=ema,
    )
    d = call(eng, [sig], [wl_item])
    assert d.decided_by == "signal" and d.plan.plan_id == "sig-plan"
    assert eng.smc_called == 0 and eng.ema_called == 0


def test_no_private_strategy_copy_in_backtest():
    """قانون b233b: بک‌تستر نباید نسخهٔ دوم آستانه‌ها/قاعده‌ها را داشته باشد."""
    src = (REPO / "entry" / "backtest.py").read_text()
    # آستانه‌هایی که قبلاً در بک‌تستر کپی بودند
    for literal in ("0.70", "24 * 3600", "45 * 60", "self.eng.plan_from_smc(candles[:i",
                    "= 1.5", "= 2.0"):
        assert literal not in src, f"عدد/کد استراتژی در بک‌تستر کپی شده: {literal}"
    # و باید از ماژول‌های مشترک استفاده کند
    assert "from core.decide import" in src
    assert "decide_entry(" in src
    assert "from core.exits import" in src
    for fn in ("simulate_sl_tp_hit(", "friday_close_due(", "news_riskfree_sl(",
               "self.exits.manage("):
        assert fn in src, f"بک‌تستر قاعدهٔ خروج مشترک را صدا نمی‌زند: {fn}"
    # هیچ منطق مستقل برخورد SL/TP نمانده باشد
    assert "cur.low <= " not in src and "cur.high >= " not in src
