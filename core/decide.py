"""core/decide — تصمیم ورودِ مشترکِ دیمن زنده و بک‌تستر (B1)

پیش از این، انتخاب پلن ورود دو پیاده‌سازی داشت: یکی داخل
`entry/hermes.py::_entry_loop` و یکی داخل `entry/backtest.py::run`. هر عدد
بک‌تست، عددِ سیستمی بود که دیمن اجرا نمی‌کرد.

این ماژول «یک» تابع تصمیم دارد: `decide_entry`. دیمن زنده و بک‌تستر هر دو
همان را صدا می‌زنند؛ تفاوت‌شان فقط در «داده‌ای» است که تزریق می‌کنند
(بریج زنده در برابر کندل‌های تاریخی).

قواعد این ماژول:
  ۱. خالص است (pure): هیچ I/O، هیچ بریج، هیچ لجر، هیچ نوتیفای، هیچ
     `time.time()` داخلی. زمان از پارامتر `now_ts` می‌آید، و هر چیزی که
     تصمیم را تغییر می‌دهد داده است.
  ۲. هیچ آستانه‌ای را بازنویسی نمی‌کند: همه از `core/params.py`
     (`ENGINE_CFG` و `cfg`) خوانده می‌شوند (قانون b233b).
  ۳. ترتیب شاخه‌ها، شرایط و رشته‌های لاگ عیناً همان چیزی است که در
     `_entry_loop` دیمن بود؛ لاگ‌ها از طریق `log_sink` بیرون داده می‌شوند تا
     خط لاگ دیمن بی‌تغییر بماند.

ترتیب تصمیم (همان ترتیب زنده):
  ۱. سیگنال‌های در صف کانال (بافر pending) → EXECUTE / WATCHLIST / REJECT
  ۲. آیتم‌های فعال واچ‌لیست → پولبک (pullback) یا ابطال/تارگت
  ۳. ستاپ خودکار SMC/ICT (`plan_from_smc`, enable_judas=False)
  ۴. ستاپ روند-EMA (`plan_from_analysis`)، فقط در روند استثنایی
  ۵. ثبت پیش‌دستانه ستاپ QML در واچ‌لیست (Proactive SMC Watchlist)

گیت‌های همراهِ تصمیم (خالص): سقف همزمانی/ریسک‌فری، سشن معاملاتی، کول‌داون
پس از ضرر. آنچه I/O است (لجر، نوتیفای، بریج، سفارش) در دیمن می‌ماند.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional

from core.engine import Engine, MarketView
from core.gates import cooldown_block
from core.entities import (
    BrokerPosition,
    Candle,
    Plan,
    SetupGrade,
    Side,
    Signal,
    Tick,
)
from core.params import (
    DEFAULT_LOSS_COOLDOWN_MINUTES,
    DEFAULT_MAX_CONCURRENT_POSITIONS,
    ENGINE_CFG,
    Config,
    EngineCfg,
)

# برچسب «چرا این پلن برنده شد» — همان چیزی که گزارش/تست‌ها روی آن assert می‌کنند.
DECIDED_BY_SIGNAL = "signal"
DECIDED_BY_WATCHLIST = "watchlist"
DECIDED_BY_SMC = "smc"
DECIDED_BY_EMA_TREND = "ema_trend"
DECIDED_BY_NONE = "none"

# سه حالت evaluate_signal (core/engine.py)
SIGNAL_EXECUTE = "EXECUTE"
SIGNAL_WATCHLIST = "WATCHLIST"
SIGNAL_REJECT = "REJECT"

# شکل درخواست کندل تایم‌فریم بالاتر از بریج (تعداد کندل) — «داده»، نه آستانهٔ
# استراتژی. دیمن همین تعداد را از بریج می‌گیرد و بک‌تستر هم همان تعداد کندل
# تلفیق‌شده می‌سازد (entry/backtest.py::htf_tail) تا ورودی دو مسیر یکی باشد.
HTF_REQUEST_CANDLES = {"H1": 100, "H4": 50}

# دلیل پیش‌فرض رد سیگنال، عیناً همان رشتهٔ دیمن
DEFAULT_SIGNAL_REJECT_REASON = "رد بر اساس فیلترهای ریسک"

# نوع callback لاگ: (format_string, args) — دیمن `log.info(fmt, *args)` می‌دهد.
LogSink = Callable[[str, tuple], None]


def signal_timestamp(sig: Signal) -> Optional[float]:
    """زمان ISO سیگنال → epoch ثانیه (UTC). None اگر پارس نشود.

    همان پارس دیمن: `Z` به `+00:00` تبدیل می‌شود و `fromisoformat` استفاده
    می‌شود. هیچ `time.time()` در کار نیست.
    """
    try:
        return datetime.fromisoformat(sig.timestamp.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def valid_pending_signals(
    pending: list[Signal], now_ts: float, cfg: EngineCfg = ENGINE_CFG
) -> list[Signal]:
    """پاکسازی سیگنال‌های منقضی‌شده از بافر انتظار (مهلت: `signal_valid_window_s`).

    عیناً منطق دیمن: اگر زمان سیگنال پارس نشود، سن ۰ فرض می‌شود (سیگنال
    حفظ می‌شود) — یعنی خطای پارس باعث حذف سیگنال نمی‌شود.
    """
    out: list[Signal] = []
    for s in pending:
        ts = signal_timestamp(s)
        age = 0.0 if ts is None else now_ts - ts
        if age <= cfg.signal_valid_window_s:
            out.append(s)
    return out


@dataclass
class SignalOutcome:
    """نتیجهٔ سیگنال کانالی که حلقهٔ تصمیم را بست (EXECUTE/WATCHLIST/REJECT)."""
    signal: Signal
    decision: str                                   # EXECUTE | WATCHLIST | REJECT
    plan: Optional[Plan] = None                     # فقط برای EXECUTE
    watchlist_item: Optional[dict] = None           # فقط برای WATCHLIST
    reject_reason: Optional[str] = None             # فقط برای REJECT
    waiting_for_capacity: bool = False              # EXECUTE ولی ظرفیت باز نیست


@dataclass
class EntryDecision:
    """خروجی `decide_entry` — هم تصمیم، هم کارهایی که فراخوان باید انجام دهد."""
    plan: Optional[Plan] = None
    decided_by: str = DECIDED_BY_NONE
    reason: str = ""

    # بافر سیگنال‌ها بعد از هرس انقضا — فراخوان باید همین را ذخیره کند
    pending_signals: list[Signal] = field(default_factory=list)
    # سیگنال(های) EXECUTE که ظرفیت باز نبود: لاگ شد، در بافر ماند
    waiting_signals: list[Signal] = field(default_factory=list)
    # سیگنالی که تصمیم را بست (باید از بافر حذف و نوتیفای شود)
    signal_outcome: Optional[SignalOutcome] = None

    # آیتم واچ‌لیستی که پولبک زد و اجرا شد
    executed_watchlist_item: Optional[dict] = None
    # تغییر وضعیت آیتم‌های واچ‌لیست: [{'item_id':..., 'status': 'target_reached'|'invalidated'}]
    watchlist_updates: list[dict] = field(default_factory=list)
    # ستاپ QML پیش‌دستانه — فراخوان فقط اگر item_id در لجر نبود اضافه کند
    proactive_watchlist_item: Optional[dict] = None
    proactive_qml_distance: float = 0.0

    # گیت‌های همراه تصمیم
    can_open: bool = False
    auto_allowed: bool = False
    session_h_utc: int = 0
    cooldown_remaining_min: int = 0


def _signal_watchlist_item_for_replay(item: dict, now_ts: float) -> dict:
    """نرمال‌سازی زمان آیتم واچ‌لیستِ ساخته‌شده در `evaluate_signal`.

    `Engine.evaluate_signal` آیتم واچ‌لیست را با `time.time()` مهر می‌زند (خارج
    از محدودهٔ مالکیت B1). برای اینکه تصمیم «تابع داده» بماند، `added_at` به
    `now_ts` و `expires_at` با همان اختلاف (TTL موتور) بازنویسی می‌شود:
    `expires_at - added_at` دست‌نخورده می‌ماند، پس هیچ آستانه‌ای بازنویسی
    نمی‌شود و اختلاف با رفتار زنده کمتر از یک ثانیه است.
    """
    out = dict(item)
    ttl = float(out.get("expires_at", 0.0)) - float(out.get("added_at", 0.0))
    out["added_at"] = now_ts
    if ttl > 0:
        out["expires_at"] = now_ts + ttl
    return out


def swing_risk_free_concurrency(positions: list[BrokerPosition]) -> list[BrokerPosition]:
    """پوزیشن‌های در معرض ریسک (ریسک‌فری‌شده‌ها کنار گذاشته می‌شوند)."""
    return [p for p in positions if not getattr(p, "is_risk_free", False)]


def decide_entry(
    *,
    eng: Engine,
    view: MarketView,
    candles: list[Candle],
    tick: Tick,
    pending_signals: list[Signal],
    active_watchlist: list[dict],
    positions: list[BrokerPosition],
    cfg: Config,
    now_ts: float,
    h1_candles: Optional[list[Candle]] = None,
    h4_candles: Optional[list[Candle]] = None,
    last_loss_ts: float = 0.0,
    consecutive_losses: int = 0,
    last_loss_family: str = "",
    engine_cfg: EngineCfg = ENGINE_CFG,
    log_sink: Optional[LogSink] = None,
) -> EntryDecision:
    """تصمیم ورود — همان تصمیمی که دیمن زنده هر ۵ دقیقه می‌گیرد.

    ورودی‌ها همه «داده» هستند: تصویر تحلیل بازار، کندل‌ها و تایم‌فریم‌های
    بالاتر، تیک، صف سیگنال‌های کانال، واچ‌لیست فعال، خلاصهٔ پوزیشن‌های باز،
    پیکربندی (`cfg` / `ENGINE_CFG`) و زمان جاری. `eng` فقط ماشین‌حسابِ
    استراتژی است (`Engine` هیچ I/O ندارد).

    خروجی: `EntryDecision` — پلن برنده به‌همراه «چرا» (`decided_by`)، به‌علاوه
    کارهایی که فراخوان باید انجام دهد (حذف سیگنال از بافر، ثبت/به‌روزرسانی
    واچ‌لیست).

    `log_sink` اگر داده شود، عیناً همان خطوط لاگی که دیمن می‌نوشت را در همان
    نقاط و با همان ترتیب می‌گیرد؛ هیچ اثری روی تصمیم ندارد.
    """
    def _log(fmt: str, *args) -> None:
        if log_sink is not None:
            log_sink(fmt, args)

    d = EntryDecision()

    # ── ۱) بافر سیگنال کانال — هرس سیگنال‌های منقضی‌شده ──
    pending = valid_pending_signals(pending_signals, now_ts, engine_cfg)
    d.pending_signals = pending

    # ── ۲) ظرفیت: پوزیشن‌های در معرض ریسک و سقف همزمانی (Risk-Free Concurrency) ──
    max_concurrent = getattr(
        cfg.gates, "max_concurrent_positions", DEFAULT_MAX_CONCURRENT_POSITIONS
    )
    risky_positions = swing_risk_free_concurrency(positions)
    can_open = (
        len(risky_positions) < cfg.gates.max_open_positions
        and len(positions) < max_concurrent
    )
    d.can_open = can_open

    # ── ۳) سشن معاملاتی برای تحلیل خودکار (UTC) ──
    #    سیگنال‌های کانال معاف هستند — صادرکننده زمانشان را تعیین کرده.
    h_utc = time.gmtime(now_ts).tm_hour
    h0, h1 = cfg.analysis.session_hours
    auto_allowed = h0 <= h_utc < h1
    d.session_h_utc = h_utc
    if not auto_allowed:
        _log(
            "سشن بسته: %02d UTC خارج بازه [%d,%d) — تحلیل خودکار ممنوع",
            h_utc, h0, h1,
        )

    plan: Optional[Plan] = None
    consumed_sig: Optional[Signal] = None

    # ── ۴) اولویت اول: سیگنال‌های بافر کانال تلگرام ──
    for sig in pending:
        decision, plan_cand, wl_item = eng.evaluate_signal(
            sig, view, tick, cfg.analysis.timeframe
        )
        if decision == SIGNAL_EXECUTE and plan_cand is not None:
            if can_open:
                plan = plan_cand
                consumed_sig = sig
                d.signal_outcome = SignalOutcome(
                    signal=sig, decision=SIGNAL_EXECUTE, plan=plan_cand
                )
                _log("سیگنال کانال تایید شد و آماده اجراست: %s", sig.signal_id)
                break
            else:
                d.waiting_signals.append(sig)
                _log(
                    "سیگنال معتبر %s در انتظار بسته/ریسک‌فری شدن پوزیشن باز باقی می‌ماند",
                    sig.signal_id,
                )
        elif decision == SIGNAL_WATCHLIST and wl_item is not None:
            consumed_sig = sig
            norm_item = _signal_watchlist_item_for_replay(wl_item, now_ts)
            d.signal_outcome = SignalOutcome(
                signal=sig, decision=SIGNAL_WATCHLIST, watchlist_item=norm_item
            )
            _log("سیگنال به واچ‌لیست رفت: %s — %s", sig.signal_id, norm_item.get("reason"))
            break
        elif decision == SIGNAL_REJECT:
            consumed_sig = sig
            reason_str = (
                wl_item.get("reason", DEFAULT_SIGNAL_REJECT_REASON)
                if wl_item
                else DEFAULT_SIGNAL_REJECT_REASON
            )
            d.signal_outcome = SignalOutcome(
                signal=sig, decision=SIGNAL_REJECT, reject_reason=reason_str
            )
            _log("سیگنال کانال رد شد: %s — %s", sig.signal_id, reason_str)
            break

    if plan is not None:
        d.decided_by = DECIDED_BY_SIGNAL
        d.reason = f"channel signal {consumed_sig.signal_id if consumed_sig else ''}"

    # ── ۵) اگر پلنی از سیگنال‌های جدید نیامده، واچ‌لیست‌های گذشته را چک کن ──
    if plan is None:
        tol = engine_cfg.watchlist_pullback_tolerance_points
        for item in active_watchlist:
            side = Side(item["side"])
            # چک کردن آیا قیمت به ناحیه پولبک رسیده است
            reached = (
                side == Side.BUY
                and tick.ask <= item["trigger_price"] + tol
                and tick.ask >= item["sl"]
            ) or (
                side == Side.SELL
                and tick.bid >= item["trigger_price"] - tol
                and tick.bid <= item["sl"]
            )

            if reached and not view.news_blackout:
                if item.get("tp", 0.0) > 0:
                    rr = round(
                        abs(item["tp"] - tick.mid) / max(0.1, abs(tick.mid - item["sl"])), 2
                    )
                else:
                    rr = 0.0
                plan = Plan(
                    plan_id=f"wl-exec-{item['signal_id']}",
                    symbol=item["symbol"],
                    side=side,
                    entry_price=tick.mid,
                    stop_loss=item["sl"],
                    take_profit=item["tp"],
                    volume=0.0,
                    grade=SetupGrade.A,
                    source="watchlist_pullback",
                    timeframe=cfg.analysis.timeframe,
                    rr=rr,
                    confidence=0.85,
                    reasoning=f"واچ‌لیست پولبک فعال شد: {item['reason']}",
                )
                d.executed_watchlist_item = item
                d.decided_by = DECIDED_BY_WATCHLIST
                d.reason = f"watchlist pullback {item['item_id']}"
                _log("سیگنال واچ‌لیست پولبک زد و تبدیل به پلن شد: %s", plan.plan_id)
                break

            # چک کردن آیا استاپ لاس یا تارگت قبل از پولبک لمس شده و باطل شده
            target_hit = (
                side == Side.BUY and item["tp"] > 0 and tick.ask >= item["tp"]
            ) or (
                side == Side.SELL and item["tp"] > 0 and tick.bid <= item["tp"]
            )
            sl_hit = (
                side == Side.BUY and item["sl"] > 0 and tick.bid <= item["sl"]
            ) or (
                side == Side.SELL and item["sl"] > 0 and tick.ask >= item["sl"]
            )
            if target_hit:
                d.watchlist_updates.append(
                    {"item_id": item["item_id"], "status": "target_reached"}
                )
                _log("سیگنال واچ‌لیست به تارگت رسید و بسته شد: %s", item["item_id"])
            elif sl_hit:
                d.watchlist_updates.append(
                    {"item_id": item["item_id"], "status": "invalidated"}
                )
                _log("سیگنال واچ‌لیست ابطال شد (لمس SL): %s", item["item_id"])

    # ── ۶) کول‌داون پس از ضرر (Loss Cooldown Circuit Breaker) ──
    # b276: منطق مشترک با gates در cooldown_block — معافیت‌ها (باخت متوالی / ریسک کوچک‌تر) یک‌جا
    can_open_auto = (
        len(risky_positions) < cfg.gates.max_open_positions
        and len(positions) < max_concurrent
    )
    cd_on, cd_rem_m, cd_risk = cooldown_block(cfg.gates, last_loss_ts, now_ts, consecutive_losses)
    if cd_on and str(getattr(cfg.gates, "cooldown_scope", "global") or "global") == "family":
        # b276: دامنهٔ خانوادگی — تحلیل ادامه دارد، دروازهٔ ریسک پلن هم‌خانواده را رد می‌کند
        d.cooldown_remaining_min = cd_rem_m
        _log(
            "کول‌داون خانوادگی فعال است (%d دقیقه) — خانوادهٔ %s قفل، بقیه آزاد",
            cd_rem_m, last_loss_family or "?",
        )
    elif cd_on:
        d.cooldown_remaining_min = cd_rem_m
        if cd_risk <= 0.0:
            _log(
                "کول‌داون فعال است (%d دقیقه باقی‌مانده) — تحلیل و ورود خودکار متوقف شد",
                cd_rem_m,
            )
            auto_allowed = False
        else:
            _log(
                "کول‌داون فعال است (%d دقیقه) — ورود مجدد با ضریب ریسک %.2f مجاز است",
                cd_rem_m,
                cd_risk,
            )
    d.auto_allowed = auto_allowed

    # ── ۷) ستاپ‌های خودکار: SMC/ICT سپس روند-EMA ──
    if plan is None and can_open_auto and auto_allowed:
        # ۱) اولویت نخست: ستاپ سازمانی هوشمند SMC/ICT (گرید A+)
        plan = eng.plan_from_smc(
            candles, view, h1_candles, cfg.analysis.timeframe,
            h4_candles=h4_candles, enable_judas=False,
        )
        if plan is not None:
            d.decided_by = DECIDED_BY_SMC
            d.reason = f"smc setup {plan.plan_id}"
            _log(
                "تحلیل خودکار: ستاپ سازمانی SMC %s (%s) تشخیص داده شد",
                plan.side.value, plan.reasoning,
            )

        # ۲) اولویت دوم: ستاپ تاییدشده روند EMA (فقط در روندهای استثنایی و پرقدرت)
        if (
            plan is None
            and view.is_trending
            and view.trend_strength >= engine_cfg.ema_trend_setup_min_strength
        ):
            plan = eng.plan_from_analysis(
                candles, view, cfg.analysis.timeframe,
                h1_candles=h1_candles, h4_candles=h4_candles,
            )
            if plan is not None:
                d.decided_by = DECIDED_BY_EMA_TREND
                d.reason = f"ema trend setup {plan.plan_id}"
                _log("تحلیل خودکار: ستاپ روند-EMA %s تشخیص داده شد", plan.side.value)

    # ── ۸) b254: ثبت پیش‌دستانه ستاپ QML در واچ‌لیست (Proactive SMC Watchlist) ──
    if plan is None and view.smc and view.smc.qml and not view.news_blackout and auto_allowed:
        qml = view.smc.qml
        dist_to_qml = abs(tick.mid - qml.level)
        if (
            view.atr * engine_cfg.qml_watchlist_min_atr
            < dist_to_qml
            <= view.atr * engine_cfg.qml_watchlist_max_atr
        ):
            qml_side = Side.SELL if qml.qml_type == "BEARISH_QML" else Side.BUY
            item_id = f"wl-qml-{int(candles[-1].time)}"
            d.proactive_qml_distance = dist_to_qml
            d.proactive_watchlist_item = {
                "item_id": item_id,
                "signal_id": item_id,
                "symbol": cfg.symbol,
                "side": qml_side.value,
                "entry_price": qml.level,
                "trigger_price": qml.level,
                "sl": qml.invalidation,
                "tp": qml.target,
                "added_at": now_ts,
                "expires_at": now_ts + engine_cfg.watchlist_ttl_s,
                "status": "waiting",
                "reason": f"SMC QML Proactive: پولبک به شانه چپ {qml.level:,.2f}",
            }

    d.plan = plan
    if plan is None and d.decided_by == DECIDED_BY_NONE:
        d.reason = "no setup"
    return d
