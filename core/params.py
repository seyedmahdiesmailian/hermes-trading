""" core/params — خواندن config.yaml + مدیریت knobs یادگیری

یک جا، یک حقیقت: همه پارامترهای ترید از اینجا خوانده می‌شوند.
هیچ پارامتری hardcode در کد نیست.
"""
from __future__ import annotations

import yaml
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


DEFAULT_CONFIG_PATH = Path(__file__).parent.parent / "config.yaml"


class ConfigError(Exception):
    """خطا در پیکربندی — fail-closed."""


# ── پیش‌فرض‌های تاریخی (B3) ────────────────────────────
# قانون b233b: هیچ ثابت گیتی نباید در کد literals باشد. هر عددی که امروز
# رفتار سیستم را تعیین می‌کند از config.yaml خوانده می‌شود؛ اگر کلید نبود
# یا بخش نبود، همین پیش‌فرض تاریخی مقدار امروز را عیناً حفظ می‌کند.
DEFAULT_CONTRACT_SIZE = "100"                 # XAUUSD: 1 لات = 100 اونس
DEFAULT_MIN_ATR_STOP_MULT_ANALYSIS = 1.4
DEFAULT_MIN_ATR_STOP_MULT_SMC = 1.2
DEFAULT_MIN_ATR_STOP_MULT_SIGNAL = 0.0
DEFAULT_MIN_ATR_STOP_MULT_WATCHLIST = 0.8
DEFAULT_MAX_VOLUME_LOTS = 2.0
DEFAULT_LOSS_COOLDOWN_MINUTES = 45
DEFAULT_MAX_CONCURRENT_POSITIONS = 2
DEFAULT_MAX_CONSECUTIVE_LOSSES = 3
DEFAULT_FRIDAY_CUTOFF_UTC = 19.5              # جمعه ۱۹:۳۰ UTC
DEFAULT_SUNDAY_REOPEN_UTC = 22.0              # یکشنبه ۲۲:۰۰ UTC
DEFAULT_ROLLOVER_START_UTC = 21.0             # رول‌اوور شبانه ۲۱:۰۰
DEFAULT_ROLLOVER_END_UTC = 22.5               # تا ۲۲:۳۰
DEFAULT_CHANNEL_PRUNE_MIN_TRADES = 10
DEFAULT_CHANNEL_PRUNE_MIN_WIN_RATE = 40.0
DEFAULT_CHANNEL_PRUNE_MAX_PNL = -250.0
DEFAULT_BREAKEVEN_BUFFER_POINTS = 0.15
DEFAULT_TRAILING_TIGHTEN_RR = 3.0
DEFAULT_TRAILING_ATR_MULT = 2.0
DEFAULT_TRAILING_ATR_MULT_TIGHT = 1.5
DEFAULT_PARTIAL_CLOSE_PCT = 50.0
DEFAULT_TRAIL_TP_RATIO = 0.5  # b272: نسبت فاصلهٔ ترلینگ به فاصلهٔ باقی‌مانده تا TP
# ── B2: ثابت‌های حلقهٔ ورود که در entry/hermes.py به‌صورت literal مانده بودند ──
DEFAULT_SIGNAL_VALID_WINDOW_S = 1200.0          # ۲۰ دقیقه مهلت اعتبار سیگنال کانال
DEFAULT_WATCHLIST_PULLBACK_TOLERANCE_POINTS = 0.50  # تلورانس لمس trigger_price
DEFAULT_EMA_TREND_SETUP_MIN_STRENGTH = 0.70     # کف قدرت روند برای ستاپ EMA
DEFAULT_QML_WATCHLIST_MIN_ATR = 0.50            # کف فاصله تا سطح QML (×ATR)
DEFAULT_QML_WATCHLIST_MAX_ATR = 2.5             # سقف فاصله تا سطح QML (×ATR)
DEFAULT_WATCHLIST_TTL_S = 7200.0                # ۲ ساعت عمر آیتم واچ‌لیست
DEFAULT_BRIDGE_ERROR_THRESHOLD = 3              # تعداد خطای متوالی بریج → احیا
DEFAULT_FRIDAY_WEEKEND_CLOSE_UTC = 20.25        # b254: بستن اجباری قبل از گپ آخر هفته
DEFAULT_NEWS_RISKFREE_BUFFER_POINTS = 0.20      # بافر انتقال استاپ به نقطهٔ سربه‌سر در بلک‌اوت خبر


@dataclass(frozen=True)
class Gates:
    max_open_positions: int
    max_daily_trades: int
    risk_per_trade_pct: float
    max_daily_loss_pct: float
    min_rr: float
    min_grade: str
    min_atr_stop_mult: float
    max_spread_points: float
    min_atr_stop_mult_analysis: float = DEFAULT_MIN_ATR_STOP_MULT_ANALYSIS  # ستاپ تحلیلی = ۱.۵×ATR → کف ۱.۴
    min_atr_stop_mult_smc: float = DEFAULT_MIN_ATR_STOP_MULT_SMC        # ستاپ سازمانی هوشمند SMC/ICT → کف ۱.۲
    min_atr_stop_mult_signal: float = DEFAULT_MIN_ATR_STOP_MULT_SIGNAL  # سیگنال‌های کانال تلگرام → در صورت عدم تنظیم از min_atr_stop_mult استفاده می‌شود
    max_volume_lots: float = DEFAULT_MAX_VOLUME_LOTS                    # حداکثر سقف حجم مجاز هر معامله
    loss_cooldown_minutes: int = DEFAULT_LOSS_COOLDOWN_MINUTES          # توقف معاملاتی پس از هر استاپ (دقیقه)
    max_concurrent_positions: int = DEFAULT_MAX_CONCURRENT_POSITIONS    # سقف کل پوزیشن‌های همزمان (مشروط به ریسک‌فری بودن پوزیشن اول)
    max_consecutive_losses: int = DEFAULT_MAX_CONSECUTIVE_LOSSES        # سقف باخت‌های متوالی روزانه → توقف اضطراری (circuit breaker)
    # B3: ثابت‌های literals که قبلاً در gates.py بودند
    min_atr_stop_mult_watchlist: float = DEFAULT_MIN_ATR_STOP_MULT_WATCHLIST  # کف استاپ واچ‌لیست پولبک
    friday_cutoff_utc: float = DEFAULT_FRIDAY_CUTOFF_UTC                # ساعت قطع جمعه (اعشاری UTC)
    sunday_reopen_utc: float = DEFAULT_SUNDAY_REOPEN_UTC                # ساعت بازگشایی یکشنبه (اعشاری UTC)
    rollover_start_utc: float = DEFAULT_ROLLOVER_START_UTC              # شروع سپر اسپرد رول‌اوور
    rollover_end_utc: float = DEFAULT_ROLLOVER_END_UTC                  # پایان سپر اسپرد رول‌اوور
    channel_prune_min_trades: int = DEFAULT_CHANNEL_PRUNE_MIN_TRADES    # حداقل تعداد ترید کانال برای ارزیابی
    channel_prune_min_win_rate: float = DEFAULT_CHANNEL_PRUNE_MIN_WIN_RATE  # وین‌ریت کمتر از این → هرس کانال
    channel_prune_max_pnl: float = DEFAULT_CHANNEL_PRUNE_MAX_PNL        # سود خالص کمتر از این → هرس کانال
    buy_risk_factor: float = 1.0        # b271: ضریب ریسک سمت خرید (۱ = بدون تغییر)
    sell_risk_factor: float = 1.0       # b271: ضریب ریسک سمت فروش
    loss_streak_after: int = 0          # b272: بعد از این تعداد باخت متوالی ریسک کم می‌شود (۰=خاموش)
    loss_streak_factor: float = 0.5     # b272: ضریب ریسک در حالت ترمز
    cooldown_after_consecutive: int = 1        # b276: قفل استراحت فقط وقتی باخت‌های متوالی به این عدد رسید (۱=رفتار قبلی)
    cooldown_risk_factor: float = 0.0          # b276: ۰=بستن کامل در قفل | >۰=ورود مجدد با این ضریب ریسک
    cooldown_scope: str = "global"             # b276: global = همهٔ ستاپ‌ها | family = فقط خانوادهٔ باخته
    cooldown_hours_utc: tuple[int, ...] = ()    # b277: قفل فقط در این ساعات UTC (خالی = همهٔ ساعات)
    blocked_hours_utc: tuple[int, ...] = ()     # b277: وتوی ساعتی سراسری ورود (خالی = خاموش)
    disabled_families: tuple[str, ...] = ()  # b273: خانواده‌های خاموش ستاپ — "smc-ob" یا "smc-ob/BUY"


@dataclass(frozen=True)
class LearningCfg:
    enabled: bool = True
    min_trades_to_adapt: int = 20
    floor_min_rr: float = 1.0
    floor_min_grade: str = "B"


@dataclass(frozen=True)
class PositionCfg:
    trailing_start_rr: float
    breakeven_rr: float
    max_hold_hours: int
    partial_tp_rr: float
    partial_enabled: bool
    # B3: ثابت‌های literals که قبلاً در core/exits.py بودند
    breakeven_buffer_points: float = DEFAULT_BREAKEVEN_BUFFER_POINTS
    trailing_tighten_rr: float = DEFAULT_TRAILING_TIGHTEN_RR
    trailing_atr_mult: float = DEFAULT_TRAILING_ATR_MULT
    trailing_atr_mult_tight: float = DEFAULT_TRAILING_ATR_MULT_TIGHT
    partial_close_pct: float = DEFAULT_PARTIAL_CLOSE_PCT
    trail_tp_ratio: float = DEFAULT_TRAIL_TP_RATIO  # b272: ضریب فاصلهٔ ترلینگ تا TP (قبلاً literal 0.5)


@dataclass(frozen=True)
class EngineCfg:
    """B3: ثابت‌های موتور تحلیل/ستاپ — قبلاً literals در core/engine.py بودند.

    بخش `engine` در config.yaml. هر کلید گمشده → پیش‌فرض تاریخی (رفتار امروز).
    قانون B4: قانون Premium/Discount یک کتاب قانون است؛ فقط آستانه‌هایش
    برای خانواده‌های مختلف ستاپ در همین بخش تنظیم می‌شوند.
    """
    # ── فیلترهای تحلیل روند-EMA (plan_from_analysis) ──
    analysis_trend_strength_floor: float = 0.15
    anti_chase_atr_mult: float = 0.85
    sr_wall_atr_mult: float = 0.5
    sl_buffer_atr_mult: float = 0.15
    sl_atr_mult: float = 1.5
    analysis_max_stop_atr_mult: float = 2.5
    analysis_tp_rr_mult: float = 2.0
    # ── فیلترهای ستاپ‌های سازمانی SMC/ICT (plan_from_smc) ──
    dead_range_strength_max: float = 0.0  # b269
    high_risk_hours_utc: tuple[int, ...] = (12, 15, 18, 20)
    ob_blocked_hours_utc: tuple[int, ...] = (17,)
    fvg_blocked_hours_utc: tuple[int, ...] = (0, 1, 2, 3, 4, 5)  # b268: سشن آسیا/رول‌اوور
    fvg_ranging_strength_min: float = 0.30
    fvg_ranging_strength_veto: float = 0.20
    sl_buffer_atr_mult_wide: float = 0.15  # b275: بافر استاپ SMC ۰.۲۵→۰.۱۵ ATR (IS ۴۹۸۰→۵۶۴۲)
    sl_buffer_min_points: float = 0.40
    consensus_trend_strength_min: float = 0.15
    counter_h4_veto: bool = False  # b270: وتوی ستاپ SMC خلاف روند ماژور H4
    require_sweep_confirm: bool = False  # b271: فقط ستاپ‌هایی که شکار نقدینگی تأیید شده دارند
    require_h1_align: bool = False  # b271: وتو اگر H1 خلاف جهت پلن باشد
    sweep_reversal_enabled: bool = False  # b271: خانوادهٔ جدید «بازگشت پس از شکار نقدینگی»
    sweep_max_fib_buy: float = 0.5  # b271: سقف فیب برای خرید در ستاپ سوئیپ (زیرش تخفیف مجاز)
    sweep_tp_rr_mult: float = 2.5  # b271: ضریب تارگت خانوادهٔ سوئیپ
    fvg_min_height_atr: float = 0.0  # b271: حداقل ارتفاع گپ FVG بر حسب ATR
    fvg_h1_confluence: bool = True  # b274: فقط گپ FVG هم‌پوشان با گپ H1 هم‌جهت (b271 کلید خاموش بود)
    fvg_min_depth: float = 0.0  # b272: حداقل عمق نفوذ قیمت به داخل گپ (۰..۱ از سمت ورودی)
    qml_retest_atr_mult: float = 0.30  # b269
    thrust_body_atr_mult: float = 0.35
    thrust_wick_range_frac: float = 0.20
    smc_min_stop_atr_mult: float = 1.2
    smc_max_stop_atr_mult: float = 1.5  # b268: سقف استاپ SMC (کوتاه‌تر → R بالاتر)
    rtm_max_stop_atr_mult: float = 2.5
    smc_tp_rr_mult: float = 4.0  # b272: تارگت OB/FVG (b268: ۳.۰ → ۴.۰)
    rtm_tp_rr_mult: float = 3.0  # b269
    tp_mode: str = "rr"          # b275: روش تعیین تارگت — rr | structure | structure_far | atr
    tp_atr_mult: float = 4.0     # b275: ضریب تارگت ATR (فقط در tp_mode="atr")
    struct_tp_min_rr: float = 1.5  # b275: کف RR برای پذیرش تارگت ساختاری (کمتر شد → برگشت به rr_mult)
    struct_tp_max_rr: float = 6.0  # b275: سقف RR تارگت ساختاری (بیشتر شد → برش به این سقف)
    struct_tp_buffer_atr_mult: float = 0.10  # b275: بافر جلوتر از سطح ساختاری (×ATR)
    # ── قانون واحد Premium/Discount (B4) ──
    equilibrium_fib: float = 0.50          # قانون سخت‌گیرانه تحلیل: خرید فقط زیر ۰.۵۰
    extreme_premium_fib: float = 0.80      # وتوی زون افراطی SMC (OB/FVG) + جریمه گرید
    extreme_discount_fib: float = 0.20
    signal_premium_fib: float = 0.75       # وتوی سیگنال (plan_from_signal == evaluate_signal)
    signal_discount_fib: float = 0.25
    # ── B2: ثابت‌های حلقهٔ ورود (قبلاً literal در entry/hermes.py) ──
    signal_valid_window_s: float = DEFAULT_SIGNAL_VALID_WINDOW_S
    watchlist_pullback_tolerance_points: float = DEFAULT_WATCHLIST_PULLBACK_TOLERANCE_POINTS
    ema_trend_setup_min_strength: float = DEFAULT_EMA_TREND_SETUP_MIN_STRENGTH
    qml_watchlist_min_atr: float = DEFAULT_QML_WATCHLIST_MIN_ATR
    qml_watchlist_max_atr: float = DEFAULT_QML_WATCHLIST_MAX_ATR
    watchlist_ttl_s: float = DEFAULT_WATCHLIST_TTL_S
    bridge_error_threshold: int = DEFAULT_BRIDGE_ERROR_THRESHOLD


@dataclass(frozen=True)
class AnalysisCfg:
    timeframe: str
    candle_count: int
    higher_timeframes: list[str]
    session_hours: list[int]


@dataclass(frozen=True)
class LoopCfg:
    entry_interval_s: int
    exit_interval_s: int


@dataclass(frozen=True)
class BridgeCfg:
    url: str
    timeout_s: int
    token: str = ""


@dataclass(frozen=True)
class Config:
    symbol: str
    dry_run: bool
    gates: Gates
    position: PositionCfg
    analysis: AnalysisCfg
    loop: LoopCfg
    bridge: BridgeCfg
    signals_log_path: str
    signals_state_path: str
    notify_enabled: bool
    learning: LearningCfg = field(default_factory=LearningCfg)
    backtest_start_balance: float = 4931.58

    def with_bridge_token(self, token: str) -> "Config":
        """ساخت نسخه با token — از .env خوانده می‌شود."""
        return Config(
            symbol=self.symbol,
            dry_run=self.dry_run,
            gates=self.gates,
            position=self.position,
            analysis=self.analysis,
            loop=self.loop,
            bridge=BridgeCfg(url=self.bridge.url, timeout_s=self.bridge.timeout_s, token=token),
            signals_log_path=self.signals_log_path,
            signals_state_path=self.signals_state_path,
            notify_enabled=self.notify_enabled,
            learning=self.learning,
            backtest_start_balance=self.backtest_start_balance,
        )


def load_config(path: Path = DEFAULT_CONFIG_PATH, bridge_token: str = "") -> Config:
    """خواندن config.yaml → Config immutable.

    fail-closed: هر فیلد گمشده → ConfigError (سیستم Ин ἐκκίνηση نمی‌کند).
    """
    if not path.exists():
        raise ConfigError(f"config.yaml پیدا نشد: {path}")

    raw = yaml.safe_load(path.read_text())
    if not isinstance(raw, dict):
        raise ConfigError("config.yaml باید یک dict باشد")

    try:
        g = raw["gates"]
        gates = Gates(
            max_open_positions=_int(g, "max_open_positions"),
            max_daily_trades=_int(g, "max_daily_trades"),
            risk_per_trade_pct=_float(g, "risk_per_trade_pct"),
            max_daily_loss_pct=_float(g, "max_daily_loss_pct"),
            min_rr=_float(g, "min_rr"),
            min_grade=_str(g, "min_grade"),
            min_atr_stop_mult=_float(g, "min_atr_stop_mult"),
            max_spread_points=_float(g, "max_spread_points"),
            min_atr_stop_mult_analysis=_float(g, "min_atr_stop_mult_analysis") if "min_atr_stop_mult_analysis" in g else DEFAULT_MIN_ATR_STOP_MULT_ANALYSIS,
            min_atr_stop_mult_smc=_float(g, "min_atr_stop_mult_smc") if "min_atr_stop_mult_smc" in g else DEFAULT_MIN_ATR_STOP_MULT_SMC,
            min_atr_stop_mult_signal=_num(g, "min_atr_stop_mult_signal", DEFAULT_MIN_ATR_STOP_MULT_SIGNAL),
            max_volume_lots=_float(g, "max_volume_lots") if "max_volume_lots" in g else DEFAULT_MAX_VOLUME_LOTS,
            loss_cooldown_minutes=_int(g, "loss_cooldown_minutes") if "loss_cooldown_minutes" in g else DEFAULT_LOSS_COOLDOWN_MINUTES,
            max_concurrent_positions=_int(g, "max_concurrent_positions") if "max_concurrent_positions" in g else DEFAULT_MAX_CONCURRENT_POSITIONS,
            max_consecutive_losses=_int(g, "max_consecutive_losses") if "max_consecutive_losses" in g else DEFAULT_MAX_CONSECUTIVE_LOSSES,
            # B3: ثابت‌هایی که قبلاً در core/gates.py به‌صورت literal بودند
            min_atr_stop_mult_watchlist=_num(g, "min_atr_stop_mult_watchlist", DEFAULT_MIN_ATR_STOP_MULT_WATCHLIST),
            friday_cutoff_utc=_num(g, "friday_cutoff_utc", DEFAULT_FRIDAY_CUTOFF_UTC),
            sunday_reopen_utc=_num(g, "sunday_reopen_utc", DEFAULT_SUNDAY_REOPEN_UTC),
            rollover_start_utc=_num(g, "rollover_start_utc", DEFAULT_ROLLOVER_START_UTC),
            rollover_end_utc=_num(g, "rollover_end_utc", DEFAULT_ROLLOVER_END_UTC),
            channel_prune_min_trades=_num_int(g, "channel_prune_min_trades", DEFAULT_CHANNEL_PRUNE_MIN_TRADES),
            channel_prune_min_win_rate=_num(g, "channel_prune_min_win_rate", DEFAULT_CHANNEL_PRUNE_MIN_WIN_RATE),
            channel_prune_max_pnl=_num(g, "channel_prune_max_pnl", DEFAULT_CHANNEL_PRUNE_MAX_PNL),
            buy_risk_factor=_num(g, "buy_risk_factor", 1.0),
            sell_risk_factor=_num(g, "sell_risk_factor", 1.0),
            loss_streak_after=int(_num(g, "loss_streak_after", 0)),
            loss_streak_factor=_num(g, "loss_streak_factor", 0.5),
            cooldown_after_consecutive=int(_num(g, "cooldown_after_consecutive", 1)),
            cooldown_risk_factor=_num(g, "cooldown_risk_factor", 0.0),
            cooldown_scope=_cooldown_scope(g, "global"),
            cooldown_hours_utc=_hours(g, "cooldown_hours_utc", ()),
            blocked_hours_utc=_hours(g, "blocked_hours_utc", ()),
            disabled_families=_names(g, "disabled_families", ()),
            )

        pos = raw["position"]
        position = PositionCfg(
            trailing_start_rr=_float(pos, "trailing_start_rr"),
            breakeven_rr=_float(pos, "breakeven_rr"),
            max_hold_hours=_int(pos, "max_hold_hours"),
            partial_tp_rr=_float(pos, "partial_tp_rr"),
            partial_enabled=bool(pos.get("partial_enabled", False)),
            # B3: ثابت‌هایی که قبلاً در core/exits.py به‌صورت literal بودند
            breakeven_buffer_points=_num(pos, "breakeven_buffer_points", DEFAULT_BREAKEVEN_BUFFER_POINTS),
            trailing_tighten_rr=_num(pos, "trailing_tighten_rr", DEFAULT_TRAILING_TIGHTEN_RR),
            trailing_atr_mult=_num(pos, "trailing_atr_mult", DEFAULT_TRAILING_ATR_MULT),
            trailing_atr_mult_tight=_num(pos, "trailing_atr_mult_tight", DEFAULT_TRAILING_ATR_MULT_TIGHT),
            partial_close_pct=_num(pos, "partial_close_pct", DEFAULT_PARTIAL_CLOSE_PCT),
            trail_tp_ratio=_num(pos, "trail_tp_ratio", DEFAULT_TRAIL_TP_RATIO),
        )

        an = raw["analysis"]
        analysis = AnalysisCfg(
            timeframe=_str(an, "timeframe"),
            candle_count=_int(an, "candle_count"),
            higher_timeframes=list(an.get("higher_timeframes", ["H1", "H4"])),
            session_hours=list(an.get("session_hours", [7, 17])),
        )

        lp = raw["loop"]
        loop = LoopCfg(
            entry_interval_s=_int(lp, "entry_interval_s"),
            exit_interval_s=_int(lp, "exit_interval_s"),
        )

        br = raw["bridge"]
        bridge = BridgeCfg(
            url=_str(br, "url"),
            timeout_s=_int(br, "timeout_s"),
            token=bridge_token,
        )

        sig = raw.get("signals", {})
        learn = raw.get("learning", {})
        floor = learn.get("floor", {})
        learning = LearningCfg(
            enabled=bool(learn.get("enabled", True)),
            min_trades_to_adapt=_int(learn, "min_trades_to_adapt") if "min_trades_to_adapt" in learn else 20,
            floor_min_rr=_float(floor, "min_rr") if "min_rr" in floor else 1.0,
            floor_min_grade=_str(floor, "min_grade") if "min_grade" in floor else "B",
        )

        return Config(
            symbol=_str(raw, "symbol"),
            dry_run=bool(raw.get("dry_run", True)),
            gates=gates,
            position=position,
            analysis=analysis,
            loop=loop,
            bridge=bridge,
            signals_log_path=sig.get("log_path", "data/signals/signals_log.json"),
            signals_state_path=sig.get("state_path", "data/signals/listener_state.json"),
            notify_enabled=bool(raw.get("notify", {}).get("enabled", True)),
            learning=learning,
            backtest_start_balance=float(raw.get("backtest", {}).get("start_balance", 4931.58)),
        )
    except KeyError as e:
        raise ConfigError(f"کلید گمشده در config.yaml: {e}") from e


# ── helper های اعتبارسنجی ─────────────────────────────

def _num(d: dict, key: str, default: float) -> float:
    """عدد اختیاری (می‌تواند صفر یا منفی باشد) — نبودِ کلید → پیش‌فرض تاریخی.

    کلیدِ موجود ولی نامعتبر → ConfigError (fail-closed).
    """
    if key not in d or d[key] is None:
        return default
    v = d[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ConfigError(f"{key} باید عدد باشد، نه {v!r}")
    return float(v)


def _num_int(d: dict, key: str, default: int) -> int:
    """عدد صحیح اختیاری — نبودِ کلید → پیش‌فرض تاریخی."""
    if key not in d or d[key] is None:
        return default
    v = d[key]
    if isinstance(v, bool) or not isinstance(v, int):
        raise ConfigError(f"{key} باید عدد صحیح باشد، نه {v!r}")
    return v


def _names(d: dict, key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """فهرست نام‌های متنی (b273) — نبودِ کلید → پیش‌فرض."""
    if key not in d or d[key] is None:
        return default
    v = d[key]
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, (list, tuple)) or any(not isinstance(x, str) or not x.strip() for x in v):
        raise ConfigError(f"{key} باید فهرست رشته‌های غیرخالی باشد، نه {v!r}")
    return tuple(x.strip() for x in v)


def _hours(d: dict, key: str, default: tuple[int, ...]) -> tuple[int, ...]:
    """فهرست ساعت‌های UTC (عدد صحیح ۰..۲۳) — نبودِ کلید → پیش‌فرض تاریخی."""
    if key not in d or d[key] is None:
        return default
    v = d[key]
    if not isinstance(v, (list, tuple)) or any(isinstance(h, bool) or not isinstance(h, int) or not 0 <= h <= 23 for h in v):
        raise ConfigError(f"{key} باید فهرست ساعت‌های UTC (۰..۲۳) باشد، نه {v!r}")
    return tuple(int(h) for h in v)


def _cooldown_scope(d: dict, default: str) -> str:
    """b276: دامنهٔ قفل استراحت — فقط global یا family."""
    v = d.get("cooldown_scope", default)
    if v not in ("global", "family"):
        raise ConfigError(f"cooldown_scope باید global یا family باشد، نه {v!r}")
    return v


def _tp_mode(d: dict, default: str) -> str:
    """b275: روش تعیین تارگت — فقط 'rr' یا 'structure' (fail-closed روی غلط تایپی)."""
    v = d.get("tp_mode", default)
    if v not in ("rr", "structure", "structure_far", "atr"):
        raise ConfigError(f"tp_mode باید rr|structure|structure_far|atr باشد، نه {v!r}")
    return v


def load_engine_cfg(path: Path = DEFAULT_CONFIG_PATH) -> EngineCfg:
    """خواندن بخش `engine` از config.yaml → EngineCfg.

    fail-open روی «نبود»: اگر فایل یا بخش یا کلید نبود، پیش‌فرض تاریخی برمی‌گردد
    تا رفتار امروز عیناً حفظ شود. کلیدِ موجود ولی نامعتبر → ConfigError.
    """
    defaults = EngineCfg()
    try:
        raw = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError):
        return defaults
    if not isinstance(raw, dict):
        return defaults
    e = raw.get("engine") or {}
    if not isinstance(e, dict):
        return defaults
    pd = e.get("premium_discount") or {}
    if not isinstance(pd, dict):
        raise ConfigError("بخش engine.premium_discount باید dict باشد")
    return EngineCfg(
        analysis_trend_strength_floor=_num(e, "analysis_trend_strength_floor", defaults.analysis_trend_strength_floor),
        anti_chase_atr_mult=_num(e, "anti_chase_atr_mult", defaults.anti_chase_atr_mult),
        sr_wall_atr_mult=_num(e, "sr_wall_atr_mult", defaults.sr_wall_atr_mult),
        sl_buffer_atr_mult=_num(e, "sl_buffer_atr_mult", defaults.sl_buffer_atr_mult),
        sl_atr_mult=_num(e, "sl_atr_mult", defaults.sl_atr_mult),
        analysis_max_stop_atr_mult=_num(e, "analysis_max_stop_atr_mult", defaults.analysis_max_stop_atr_mult),
        analysis_tp_rr_mult=_num(e, "analysis_tp_rr_mult", defaults.analysis_tp_rr_mult),
        dead_range_strength_max=_num(e, "dead_range_strength_max", defaults.dead_range_strength_max),
        high_risk_hours_utc=_hours(e, "high_risk_hours_utc", defaults.high_risk_hours_utc),
        ob_blocked_hours_utc=_hours(e, "ob_blocked_hours_utc", defaults.ob_blocked_hours_utc),
        fvg_blocked_hours_utc=_hours(e, "fvg_blocked_hours_utc", defaults.fvg_blocked_hours_utc),
        fvg_ranging_strength_min=_num(e, "fvg_ranging_strength_min", defaults.fvg_ranging_strength_min),
        fvg_ranging_strength_veto=_num(e, "fvg_ranging_strength_veto", defaults.fvg_ranging_strength_veto),
        sl_buffer_atr_mult_wide=_num(e, "sl_buffer_atr_mult_wide", defaults.sl_buffer_atr_mult_wide),
        sl_buffer_min_points=_num(e, "sl_buffer_min_points", defaults.sl_buffer_min_points),
        consensus_trend_strength_min=_num(e, "consensus_trend_strength_min", defaults.consensus_trend_strength_min),
        counter_h4_veto=bool(e.get("counter_h4_veto", defaults.counter_h4_veto)),
        require_sweep_confirm=bool(e.get("require_sweep_confirm", defaults.require_sweep_confirm)),
        require_h1_align=bool(e.get("require_h1_align", defaults.require_h1_align)),
        sweep_reversal_enabled=bool(e.get("sweep_reversal_enabled", defaults.sweep_reversal_enabled)),
        sweep_max_fib_buy=_num(e, "sweep_max_fib_buy", defaults.sweep_max_fib_buy),
        sweep_tp_rr_mult=_num(e, "sweep_tp_rr_mult", defaults.sweep_tp_rr_mult),
        fvg_min_height_atr=_num(e, "fvg_min_height_atr", defaults.fvg_min_height_atr),
        fvg_h1_confluence=bool(e.get("fvg_h1_confluence", defaults.fvg_h1_confluence)),
        fvg_min_depth=_num(e, "fvg_min_depth", defaults.fvg_min_depth),
        qml_retest_atr_mult=_num(e, "qml_retest_atr_mult", defaults.qml_retest_atr_mult),
        thrust_body_atr_mult=_num(e, "thrust_body_atr_mult", defaults.thrust_body_atr_mult),
        thrust_wick_range_frac=_num(e, "thrust_wick_range_frac", defaults.thrust_wick_range_frac),
        smc_min_stop_atr_mult=_num(e, "smc_min_stop_atr_mult", defaults.smc_min_stop_atr_mult),
        smc_max_stop_atr_mult=_num(e, "smc_max_stop_atr_mult", defaults.smc_max_stop_atr_mult),
        rtm_max_stop_atr_mult=_num(e, "rtm_max_stop_atr_mult", defaults.rtm_max_stop_atr_mult),
        smc_tp_rr_mult=_num(e, "smc_tp_rr_mult", defaults.smc_tp_rr_mult),
        rtm_tp_rr_mult=_num(e, "rtm_tp_rr_mult", defaults.rtm_tp_rr_mult),
        tp_mode=_tp_mode(e, defaults.tp_mode),
        tp_atr_mult=_num(e, "tp_atr_mult", defaults.tp_atr_mult),
        struct_tp_min_rr=_num(e, "struct_tp_min_rr", defaults.struct_tp_min_rr),
        struct_tp_max_rr=_num(e, "struct_tp_max_rr", defaults.struct_tp_max_rr),
        struct_tp_buffer_atr_mult=_num(e, "struct_tp_buffer_atr_mult", defaults.struct_tp_buffer_atr_mult),
        equilibrium_fib=_num(pd, "equilibrium", defaults.equilibrium_fib),
        extreme_premium_fib=_num(pd, "extreme_premium", defaults.extreme_premium_fib),
        extreme_discount_fib=_num(pd, "extreme_discount", defaults.extreme_discount_fib),
        signal_premium_fib=_num(pd, "signal_premium", defaults.signal_premium_fib),
        signal_discount_fib=_num(pd, "signal_discount", defaults.signal_discount_fib),
        # B2: حلقهٔ ورود
        signal_valid_window_s=_num(e, "signal_valid_window_s", defaults.signal_valid_window_s),
        watchlist_pullback_tolerance_points=_num(
            e, "watchlist_pullback_tolerance_points", defaults.watchlist_pullback_tolerance_points),
        ema_trend_setup_min_strength=_num(
            e, "ema_trend_setup_min_strength", defaults.ema_trend_setup_min_strength),
        qml_watchlist_min_atr=_num(e, "qml_watchlist_min_atr", defaults.qml_watchlist_min_atr),
        qml_watchlist_max_atr=_num(e, "qml_watchlist_max_atr", defaults.qml_watchlist_max_atr),
        watchlist_ttl_s=_num(e, "watchlist_ttl_s", defaults.watchlist_ttl_s),
        bridge_error_threshold=_num_int(
            e, "bridge_error_threshold", defaults.bridge_error_threshold),
    )


# تک‌نمونه‌ی بخش engine — در import یک‌بار از config.yaml خوانده می‌شود.
ENGINE_CFG = load_engine_cfg()


@dataclass(frozen=True)
class InstrumentCfg:
    """مشخصات ابزار — B3: قبلاً `CONTRACT_SIZE = Decimal("100")` در core/gates.py."""
    contract_size: str = DEFAULT_CONTRACT_SIZE


def load_instrument_cfg(path: Path = DEFAULT_CONFIG_PATH) -> InstrumentCfg:
    """خواندن بخش `instrument` از config.yaml — نبودِ کلید → پیش‌فرض تاریخی."""
    defaults = InstrumentCfg()
    try:
        raw = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError):
        return defaults
    if not isinstance(raw, dict):
        return defaults
    inst = raw.get("instrument") or {}
    if not isinstance(inst, dict):
        return defaults
    v = inst.get("contract_size", defaults.contract_size)
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ConfigError(f"contract_size باید عدد باشد، نه {v!r}")
    size = str(v).strip()
    try:
        if float(size) <= 0:
            raise ConfigError(f"contract_size باید مثبت باشد، نه {v!r}")
    except ValueError as e:
        raise ConfigError(f"contract_size باید عدد باشد، نه {v!r}") from e
    return InstrumentCfg(contract_size=size)


INSTRUMENT_CFG = load_instrument_cfg()


# ── واژگان منبع پلن (B4: یک کتاب قانون برای استثنای sig_{source}) ──

# منابعی که کف مصوب config.yaml برایشان مبناست (کف سخت‌شده‌ی یادگیری اعمال نمی‌شود)
SIGNAL_FLOOR_EXEMPT_SOURCES: tuple[str, ...] = ("signal", "watchlist_pullback")
WATCHLIST_PULLBACK_SOURCE = "watchlist_pullback"
# پیشوند منبع پلن‌های ساخته‌شده از سیگنال کانال: sig_{channel}
SIGNAL_SOURCE_PREFIX = "sig_"
# منبع سیگنال بدون نام کانال
BARE_SIGNAL_SOURCE = "signal"


def plan_source_for_signal(channel: str | None) -> str:
    """برچسب منبع پلن سیگنال — تنها جایی که sig_{source} ساخته می‌شود (B4)."""
    ch = (channel or "").strip()
    return f"{SIGNAL_SOURCE_PREFIX}{ch}" if ch else BARE_SIGNAL_SOURCE


def is_floor_exempt_source(source: str) -> bool:
    """آیا این منبع از کف سخت‌شده‌ی یادگیری معاف است؟ (B4: تنها تعریف این قاعده)

    توجه: پلن‌های سیگنال کانال (`sig_{channel}`) عمداً معاف نیستند — سخت‌گیرانه‌تر
    است و رفتار امروز سیستم همین است (گیت gates.evaluate).
    """
    return source in SIGNAL_FLOOR_EXEMPT_SOURCES


def _int(d: dict, key: str) -> int:
    v = d[key]
    if not isinstance(v, int) or v <= 0:
        raise ConfigError(f"{key} باید عدد صحیح مثبت باشد، نه {v!r}")
    return v


def _float(d: dict, key: str) -> float:
    v = d[key]
    if not isinstance(v, (int, float)) or v <= 0:
        raise missing_key_error(key, v)
    return float(v)


def _str(d: dict, key: str) -> str:
    v = d[key]
    if not isinstance(v, str) or not v.strip():
        raise ConfigError(f"{key} باید رشته غیرخالی باشد، نه {v!r}")
    return v


def missing_key_error(key: str, v) -> ConfigError:
    return ConfigError(f"{key} باید عدد مثبت باشد، نه {v!r}")
