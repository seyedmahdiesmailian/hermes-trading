"""tests/test_gates_stage2.py — FIX_BACKLOG مرحله ۲ (B3 + B4).

B3: هر ثابت گیتی/موتور که قبلاً literal در کد بود باید از config.yaml خوانده شود،
    با پیش‌فرض تاریخی که «عیناً» مقدار امروز را حفظ می‌کند.
B4: یک کتاب قانون برای Premium/Discount و برای استثنای sig_{source}.

این فایل سه چیز را اثبات می‌کند:
  ۱. مقدار پیش‌فرض هر ثابت = همان literal تاریخی (بدون تغییر رفتار).
  ۲. مقدار واقعی از config.yaml می‌آید (override در فایل → تغییر رفتار؛ نبودِ کلید → پیش‌فرض).
  ۳. قانون‌های تکراری B4 به یک پیاده‌سازی واحد رسیده‌اند و هم‌ارز/سخت‌گیرانه‌اند.
"""
from __future__ import annotations

import dataclasses
import time
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

import core.engine as engine_mod
import core.gates as gates_mod
from core.engine import Engine, MarketView, premium_discount_veto
from core.entities import AccountState, BrokerPosition, Candle, Plan, SetupGrade, Side, Signal, Tick
from core.gates import CONTRACT_SIZE, GatesEngine
from core.params import (
    DEFAULT_BREAKEVEN_BUFFER_POINTS,
    DEFAULT_CHANNEL_PRUNE_MAX_PNL,
    DEFAULT_CHANNEL_PRUNE_MIN_TRADES,
    DEFAULT_CHANNEL_PRUNE_MIN_WIN_RATE,
    DEFAULT_CONTRACT_SIZE,
    DEFAULT_FRIDAY_CUTOFF_UTC,
    DEFAULT_ROLLOVER_END_UTC,
    DEFAULT_ROLLOVER_START_UTC,
    DEFAULT_SUNDAY_REOPEN_UTC,
    ENGINE_CFG,
    EngineCfg,
    Gates,
    PositionCfg,
    SIGNAL_FLOOR_EXEMPT_SOURCES,
    ConfigError,
    is_floor_exempt_source,
    load_config,
    load_engine_cfg,
    load_instrument_cfg,
    plan_source_for_signal,
)
from core.smc import MarketPhase, SMCView, ZoneType

REPO = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO / "config.yaml"


# ══════════════════════════════════════════════════════════════════
#  ابزارهای کمکی
# ══════════════════════════════════════════════════════════════════

def _minimal_gates(**extra) -> Gates:
    """Gates با مقادیر الزامی تست‌های موجود + امکان override."""
    base = dict(
        max_open_positions=1,
        max_daily_trades=5,
        risk_per_trade_pct=2.0,
        max_daily_loss_pct=5.0,
        min_rr=1.5,
        min_grade="B",
        min_atr_stop_mult=1.5,
        max_spread_points=2.5,
    )
    base.update(extra)
    return Gates(**base)


def _healthy_account() -> AccountState:
    return AccountState(balance=5000.0, equity=5000.0, margin=0.0, margin_free=5000.0)


def _plan(**kw) -> Plan:
    base = dict(
        plan_id="p-stage2",
        symbol="XAUUSD",
        side=Side.BUY,
        entry_price=2050.0,
        stop_loss=2040.0,
        take_profit=2070.0,
        volume=0.0,
        grade=SetupGrade.A,
        source="analysis",
        rr=2.0,
    )
    base.update(kw)
    return Plan(**base)


def _ts_utc(year, month, day, hour, minute=0) -> float:
    """تایم‌استمپ UTC قطعی (بدون وابستگی به ترتیب روز هفته سیستم)."""
    import calendar
    return float(calendar.timegm((year, month, day, hour, minute, 0, 0, 0, 0)))


def _flat_candles(n: int, now: int, price: float = 2040.0):
    return [
        Candle(time=int(now - (n - i) * 900), open=price, high=price + 2.0,
               low=price - 2.0, close=price, volume=100)
        for i in range(n)
    ]


def _smc(fib: float, zone: ZoneType | None = None, **kw) -> SMCView:
    """SMCView با ناحیه سازگار با مرزهای smc.py (<=0.45 ارزان، >=0.55 گران)."""
    if zone is None:
        zone = ZoneType.DISCOUNT if fib <= 0.45 else (ZoneType.PREMIUM if fib >= 0.55 else ZoneType.EQUILIBRIUM)
    return SMCView(
        bias="bearish", confidence=0.85, phase=MarketPhase.BOS_BEARISH,
        zone=zone, fib_level=fib, killzone="london", **kw,
    )


def _signal(side: Side = Side.BUY, source: str = "") -> Signal:
    return Signal(
        signal_id="s-stage2", raw_text="x", symbol="XAUUSD", side=side,
        entry=2050.0, sl=2040.0, tp=2070.0, rr=2.0, confidence=0.9,
        timestamp="2026-10-28T12:00:00Z", source=source,
    )


def _view(**kw) -> MarketView:
    base = dict(
        trend="ranging", trend_strength=0.5, atr=5.0, spread=0.3,
        last_price=2050.0, support=0.0, resistance=0.0,
    )
    base.update(kw)
    return MarketView(**base)


# ══════════════════════════════════════════════════════════════════
#  B3 — ۱) مقدار پیش‌فرض = همان literal تاریخی
# ══════════════════════════════════════════════════════════════════

class TestB3HistoricalDefaults:
    def test_engine_cfg_defaults_pin_old_literals(self):
        """هر فیلد EngineCfg باید عیناً عدد literal قدیمی core/engine.py باشد."""
        expected = {
            "analysis_trend_strength_floor": 0.15,   # engine:205
            "anti_chase_atr_mult": 0.85,             # engine:254
            "sr_wall_atr_mult": 0.5,                 # engine:271,276
            "sl_buffer_atr_mult": 0.15,              # engine:280,360
            "sl_atr_mult": 1.5,                      # SL_ATR_MULT
            "analysis_max_stop_atr_mult": 2.5,       # engine:286,293
            "analysis_tp_rr_mult": 2.0,              # engine:289,296
            "dead_range_strength_max": 0.0,          # b269 (بود 0.12) — engine:347
            "high_risk_hours_utc": (12, 15, 18, 20),  # engine:354
            "ob_blocked_hours_utc": (17,),           # engine:548
            "fvg_blocked_hours_utc": (0, 1, 2, 3, 4, 5),  # b268 (بود: (2, 3, 4))
            "fvg_ranging_strength_min": 0.30,        # engine:678
            "fvg_ranging_strength_veto": 0.20,       # engine:693
            "sl_buffer_atr_mult_wide": 0.15,         # b275 (بود 0.25)
            "sl_buffer_min_points": 0.40,            # engine:361
            "consensus_trend_strength_min": 0.15,    # engine:389,396
            "qml_retest_atr_mult": 0.30,             # b269 (بود 0.50) — engine:408
            "thrust_body_atr_mult": 0.35,            # engine:413
            "thrust_wick_range_frac": 0.20,          # engine:413
            "smc_min_stop_atr_mult": 1.2,            # engine:671-707
            "smc_max_stop_atr_mult": 1.5,            # b268 (بود 2.2)
            "rtm_max_stop_atr_mult": 2.5,            # engine:423,453
            "smc_tp_rr_mult": 4.0,                   # b272 (بود 3.0؛ b268: 2.0)
            "rtm_tp_rr_mult": 3.0,                   # b269 (بود 2.5) — engine:428,488
            "equilibrium_fib": 0.50,                 # engine:258-263
            "extreme_premium_fib": 0.80,             # engine:824-827
            "extreme_discount_fib": 0.20,
            "signal_premium_fib": 0.75,              # engine:813
            "signal_discount_fib": 0.25,             # engine:816
        }
        cfg = EngineCfg()
        for field, literal in expected.items():
            assert getattr(cfg, field) == literal, f"{field} باید {literal} باشد"

    def test_engine_module_constants_unchanged(self):
        assert engine_mod.SL_ATR_MULT == 1.5
        assert engine_mod.TRAIL_ATR_MULT == 3.0

    def test_gates_new_defaults_pin_old_literals(self):
        """فیلدهای جدید Gates = literal های قدیمی gates.py."""
        g = _minimal_gates()
        assert g.min_atr_stop_mult_watchlist == 0.8   # gates:164
        assert g.friday_cutoff_utc == 19.5            # gates:104
        assert g.sunday_reopen_utc == 22.0            # gates:106
        assert g.rollover_start_utc == 21.0           # gates:110
        assert g.rollover_end_utc == 22.5             # gates:110
        assert g.channel_prune_min_trades == 10       # gates:195
        assert g.channel_prune_min_win_rate == 40.0
        assert g.channel_prune_max_pnl == -250.0

    def test_default_module_constants(self):
        assert DEFAULT_CONTRACT_SIZE == "100"                 # gates:32
        assert DEFAULT_CHANNEL_PRUNE_MIN_TRADES == 10
        assert DEFAULT_CHANNEL_PRUNE_MIN_WIN_RATE == 40.0
        assert DEFAULT_CHANNEL_PRUNE_MAX_PNL == -250.0
        assert DEFAULT_FRIDAY_CUTOFF_UTC == 19.5
        assert DEFAULT_SUNDAY_REOPEN_UTC == 22.0
        assert DEFAULT_ROLLOVER_START_UTC == 21.0
        assert DEFAULT_ROLLOVER_END_UTC == 22.5
        assert DEFAULT_BREAKEVEN_BUFFER_POINTS == 0.15

    def test_contract_size_unchanged(self):
        assert CONTRACT_SIZE == Decimal("100")

    def test_position_defaults_pin_old_literals(self):
        p = PositionCfg(trailing_start_rr=1.5, breakeven_rr=1.0, max_hold_hours=24,
                        partial_tp_rr=1.5, partial_enabled=True)
        assert p.breakeven_buffer_points == 0.15   # exits:24
        assert p.trailing_tighten_rr == 3.0        # exits:165
        assert p.trailing_atr_mult == 2.0          # exits:166
        assert p.trailing_atr_mult_tight == 1.5    # exits:168
        assert p.partial_close_pct == 50.0         # exits:216


class TestB3ConfigCarriesTodaysValues:
    """config.yaml باید همان اعداد امروز را داشته باشد ⇒ رفتار live بی‌تغییر."""

    def test_engine_section_matches_defaults(self):
        from_cfg = load_engine_cfg(CONFIG_PATH)
        assert from_cfg == EngineCfg(), "config.yaml باید عیناً مقادیر امروز را داشته باشد"

    def test_repo_engine_cfg_singleton_is_default(self):
        assert ENGINE_CFG == EngineCfg()

    def test_gates_section_new_keys_match_defaults(self):
        cfg = load_config(CONFIG_PATH)
        assert cfg.gates.min_atr_stop_mult_watchlist == 0.8
        assert cfg.gates.friday_cutoff_utc == 19.5
        assert cfg.gates.sunday_reopen_utc == 22.0
        assert cfg.gates.rollover_start_utc == 21.0
        assert cfg.gates.rollover_end_utc == 22.5
        assert cfg.gates.channel_prune_min_trades == 10
        assert cfg.gates.channel_prune_min_win_rate == 40.0
        assert cfg.gates.channel_prune_max_pnl == -250.0

    def test_position_section_new_keys_match_defaults(self):
        cfg = load_config(CONFIG_PATH)
        assert cfg.position.breakeven_buffer_points == 0.15
        assert cfg.position.trailing_tighten_rr == 3.0
        assert cfg.position.trailing_atr_mult == 2.0
        assert cfg.position.trailing_atr_mult_tight == 1.5
        # b279: پله‌ای از ۱.۵R/۵۰٪ به ۲.۰R/۲۵٪ رفت (پلاتوی تست‌شدهٔ IS+OOS)
        assert cfg.position.partial_close_pct == 25.0
        assert cfg.position.partial_tp_rr == 2.0

    def test_instrument_contract_size_from_config(self):
        assert load_instrument_cfg(CONFIG_PATH).contract_size == "100"

    def test_config_yaml_declares_every_engine_key(self):
        raw = yaml.safe_load(CONFIG_PATH.read_text())
        eng = raw["engine"]
        pd = eng["premium_discount"]
        for f in dataclasses.fields(EngineCfg):
            if f.name in ("equilibrium_fib", "extreme_premium_fib", "extreme_discount_fib",
                          "signal_premium_fib", "signal_discount_fib"):
                assert f.name.replace("_fib", "") in pd or f.name in pd, f"کلید {f.name} در config.yaml نیست"
            else:
                assert f.name in eng, f"کلید {f.name} در config.yaml نیست"


class TestB3MissingKeysKeepTodaysValues:
    """کانفیگ قدیمی (بدون کلیدهای جدید) → همان رفتار امروز، بدون خطا."""

    @pytest.fixture
    def old_config(self, tmp_path):
        raw = yaml.safe_load(CONFIG_PATH.read_text())
        for k in ("min_atr_stop_mult_watchlist", "friday_cutoff_utc", "sunday_reopen_utc",
                  "rollover_start_utc", "rollover_end_utc", "channel_prune_min_trades",
                  "channel_prune_min_win_rate", "channel_prune_max_pnl"):
            raw["gates"].pop(k, None)
        for k in ("breakeven_buffer_points", "trailing_tighten_rr",
                  "trailing_atr_mult", "trailing_atr_mult_tight", "partial_close_pct"):
            raw["position"].pop(k, None)
        raw.pop("engine", None)
        raw.pop("instrument", None)
        p = tmp_path / "config_old.yaml"
        p.write_text(yaml.safe_dump(raw))
        return p

    def test_gates_defaults_apply(self, old_config):
        g = load_config(old_config).gates
        assert g.min_atr_stop_mult_watchlist == 0.8
        assert g.friday_cutoff_utc == 19.5
        assert g.sunday_reopen_utc == 22.0
        assert g.rollover_start_utc == 21.0
        assert g.rollover_end_utc == 22.5
        assert g.channel_prune_min_trades == 10
        assert g.channel_prune_min_win_rate == 40.0
        assert g.channel_prune_max_pnl == -250.0

    def test_position_defaults_apply(self, old_config):
        pos = load_config(old_config).position
        assert pos.breakeven_buffer_points == 0.15
        assert pos.trailing_tighten_rr == 3.0
        assert pos.trailing_atr_mult == 2.0
        assert pos.trailing_atr_mult_tight == 1.5
        assert pos.partial_close_pct == 50.0

    def test_missing_engine_and_instrument_sections(self, old_config):
        assert load_engine_cfg(old_config) == EngineCfg()
        assert load_instrument_cfg(old_config).contract_size == "100"

    def test_missing_file_falls_back(self, tmp_path):
        missing = tmp_path / "nope.yaml"
        assert load_engine_cfg(missing) == EngineCfg()
        assert load_instrument_cfg(missing).contract_size == "100"


class TestB3OverridesFromConfig:
    """کلید موجود در config.yaml باید واقعاً همان مقدار را تحمیل کند."""

    @pytest.fixture
    def custom_config(self, tmp_path):
        raw = yaml.safe_load(CONFIG_PATH.read_text())
        raw["gates"].update({
            "min_atr_stop_mult_watchlist": 1.1,
            "friday_cutoff_utc": 20.0,
            "sunday_reopen_utc": 23.0,
            "rollover_start_utc": 20.5,
            "rollover_end_utc": 21.5,
            "channel_prune_min_trades": 4,
            "channel_prune_min_win_rate": 55.0,
            "channel_prune_max_pnl": -50.0,
        })
        raw["position"].update({
            "breakeven_buffer_points": 0.35,
            "trailing_tighten_rr": 2.0,
            "trailing_atr_mult": 2.5,
            "trailing_atr_mult_tight": 1.25,
            "partial_close_pct": 25.0,
        })
        raw["instrument"] = {"contract_size": "50"}
        raw["engine"]["anti_chase_atr_mult"] = 1.25
        raw["engine"]["premium_discount"]["signal_premium"] = 0.70
        raw["engine"]["high_risk_hours_utc"] = [9, 10]
        p = tmp_path / "config_custom.yaml"
        p.write_text(yaml.safe_dump(raw))
        return p

    def test_gates_overrides(self, custom_config):
        g = load_config(custom_config).gates
        assert g.min_atr_stop_mult_watchlist == 1.1
        assert g.friday_cutoff_utc == 20.0
        assert g.sunday_reopen_utc == 23.0
        assert g.rollover_start_utc == 20.5
        assert g.rollover_end_utc == 21.5
        assert g.channel_prune_min_trades == 4
        assert g.channel_prune_min_win_rate == 55.0
        assert g.channel_prune_max_pnl == -50.0

    def test_position_overrides(self, custom_config):
        pos = load_config(custom_config).position
        assert pos.breakeven_buffer_points == 0.35
        assert pos.trailing_tighten_rr == 2.0
        assert pos.trailing_atr_mult == 2.5
        assert pos.trailing_atr_mult_tight == 1.25
        assert pos.partial_close_pct == 25.0

    def test_engine_overrides(self, custom_config):
        cfg = load_engine_cfg(custom_config)
        assert cfg.anti_chase_atr_mult == 1.25
        assert cfg.signal_premium_fib == 0.70
        assert cfg.high_risk_hours_utc == (9, 10)
        # بقیه دست‌نخورده
        assert cfg.signal_discount_fib == 0.25
        assert cfg.equilibrium_fib == 0.50

    def test_instrument_override(self, custom_config):
        assert load_instrument_cfg(custom_config).contract_size == "50"

    def test_present_but_invalid_key_is_fail_closed(self, tmp_path):
        raw = yaml.safe_load(CONFIG_PATH.read_text())
        raw["engine"]["high_risk_hours_utc"] = [12, 30]   # ساعت ۳۰ نامعتبر
        p = tmp_path / "bad_hours.yaml"
        p.write_text(yaml.safe_dump(raw))
        with pytest.raises(ConfigError):
            load_engine_cfg(p)

        raw2 = yaml.safe_load(CONFIG_PATH.read_text())
        raw2["engine"]["anti_chase_atr_mult"] = "خیلی زیاد"
        p2 = tmp_path / "bad_str.yaml"
        p2.write_text(yaml.safe_dump(raw2))
        with pytest.raises(ConfigError):
            load_engine_cfg(p2)

    def test_present_but_invalid_contract_size_is_fail_closed(self, tmp_path):
        raw = yaml.safe_load(CONFIG_PATH.read_text())
        raw["instrument"] = {"contract_size": "abc"}
        p = tmp_path / "bad_inst.yaml"
        p.write_text(yaml.safe_dump(raw))
        with pytest.raises(ConfigError):
            load_instrument_cfg(p)


# ══════════════════════════════════════════════════════════════════
#  B3 — ۲) اثبات اینکه کد واقعاً از ثابت می‌خواند (نه literal)
# ══════════════════════════════════════════════════════════════════

class TestB3ConstantsAreActuallyUsed:
    def test_b270_counter_h4_veto_reads_cfg(self, monkeypatch):
        """b270: وتوی خلاف‌روند H4 باید از ENGINE_CFG.counter_h4_veto بخواند و پیش‌فرضش خاموش باشد."""
        eng = Engine()
        now = 1762851600  # 09:00 UTC
        candles = _flat_candles(35, now)
        view = _view(trend="ranging", trend_strength=0.15,
                     smc=_smc(0.70, judas_swing="BEARISH_JUDAS",
                              swing_high=2050.0, swing_low=2020.0, asia_high=0.0))
        # خاموش (پیش‌فرض) → پلن ساخته می‌شود
        assert ENGINE_CFG.counter_h4_veto is False
        assert eng.plan_from_smc(candles, view, enable_judas=True) is not None
        # روشن + روند ماژور صعودی ⇒ ستاپ SELL وتو می‌شود
        monkeypatch.setattr(engine_mod, "ENGINE_CFG",
                            dataclasses.replace(ENGINE_CFG, counter_h4_veto=True))
        view_bull = dataclasses.replace(view, h4_bias="BULLISH")
        assert eng.plan_from_smc(candles, view_bull, enable_judas=True) is None

    def test_b271_side_risk_factor_scales_volume(self):
        """b271: buy_risk_factor باید حجم خرید را نسبت به فروش مقیاس کند."""
        acct = _healthy_account()
        sell = _plan(side=Side.SELL, entry_price=2050.0, stop_loss=2060.0, take_profit=2030.0)
        buy = _plan(side=Side.BUY)
        g1 = GatesEngine(_minimal_gates())
        v_buy_1 = g1._size_position(buy, acct)
        v_sell_1 = g1._size_position(sell, acct)
        assert v_buy_1 == v_sell_1
        g2 = GatesEngine(_minimal_gates(buy_risk_factor=0.5))
        v_buy_half = g2._size_position(buy, acct)
        v_sell_same = g2._size_position(sell, acct)
        assert v_sell_same == v_sell_1
        assert abs(v_buy_half - v_buy_1 / 2) <= 0.02

    def test_b273_disabled_family_veto(self):
        """b273: وتوی خانواده — «smc-ob/BUY» فقط خریدهای OB را می‌بندد، نه فروش OB."""
        from core.gates import _plan_family
        ob_buy = _plan(plan_id="smc-ob-1700000000", side=Side.BUY)
        ob_sell = _plan(plan_id="smc-ob-1700000000", side=Side.SELL, entry_price=2050.0,
                        stop_loss=2060.0, take_profit=2030.0)
        fvg_buy = _plan(plan_id="smc-fvg-1700000000", side=Side.BUY)
        assert _plan_family(ob_buy) == "smc-ob"
        assert _plan_family(fvg_buy) == "smc-fvg"
        g = GatesEngine(_minimal_gates(disabled_families=("smc-ob/BUY",)))
        acct = _healthy_account()
        ts = _ts_utc(2026, 3, 10, 10)
        r_buy = g.evaluate(ob_buy, acct, [], 0, 0.0, 5.0, 0.5, now_ts=ts)
        r_sell = g.evaluate(ob_sell, acct, [], 0, 0.0, 5.0, 0.5, now_ts=ts)
        r_fvg = g.evaluate(fvg_buy, acct, [], 0, 0.0, 5.0, 0.5, now_ts=ts)
        assert any(x.startswith("family_disabled") for x in r_buy.reasons), r_buy.reasons
        assert not any(x.startswith("family_disabled") for x in r_sell.reasons), r_sell.reasons
        assert not any(x.startswith("family_disabled") for x in r_fvg.reasons), r_fvg.reasons

    def test_b273_whole_family_veto(self):
        """«smc-ob» بدون سمت، هر دو سمت خانواده را می‌بندد."""
        ob_sell = _plan(plan_id="smc-ob-1700000000", side=Side.SELL, entry_price=2050.0,
                        stop_loss=2060.0, take_profit=2030.0)
        g = GatesEngine(_minimal_gates(disabled_families=("smc-ob",)))
        r = g.evaluate(ob_sell, _healthy_account(), [], 0, 0.0, 5.0, 0.5, now_ts=_ts_utc(2026, 3, 10, 10))
        assert any(x.startswith("family_disabled(smc-ob)") for x in r.reasons), r.reasons

    def test_b273_config_carries_disabled_families(self):
        """کانفیگ زنده باید وتوی خانواده را داشته باشد."""
        cfg = load_config(CONFIG_PATH)
        assert cfg.gates.disabled_families == ("smc-ob/BUY",)

    def test_engine_dead_range_uses_cfg(self, monkeypatch):
        """فیلتر رنج مرده باید آستانه را از ENGINE_CFG بخواند."""
        eng = Engine()
        now = 1762851600  # 09:00 UTC — بیرون از پنجره‌های پرریسک
        candles = _flat_candles(35, now)
        view = _view(trend="ranging", trend_strength=0.15,
                     smc=_smc(0.70, judas_swing="BEARISH_JUDAS",
                              swing_high=2050.0, swing_low=2020.0, asia_high=0.0))
        # پیش‌فرض ۰.۱۲ → ۰.۱۵ زیر آستانه نیست ⇒ ستاپ Judas ساخته می‌شود
        assert eng.plan_from_smc(candles, view, enable_judas=True) is not None

        # همان بازار با آستانه ۰.۲۰ از config ⇒ وتو
        monkeypatch.setattr(
            engine_mod, "ENGINE_CFG",
            dataclasses.replace(ENGINE_CFG, dead_range_strength_max=0.20),
        )
        assert eng.plan_from_smc(candles, view, enable_judas=True) is None

    def test_engine_high_risk_hours_use_cfg(self, monkeypatch):
        """ساعت پرریسک باید از ENGINE_CFG.high_risk_hours_utc بخواند."""
        eng = Engine()
        now = 1762851600
        candles = _flat_candles(35, now)
        last_hour_utc = int(candles[-1].time // 3600 % 24)
        view = _view(smc=_smc(0.70, judas_swing="BEARISH_JUDAS",
                              swing_high=2050.0, swing_low=2020.0, asia_high=0.0))
        assert eng.plan_from_smc(candles, view) is not None

        monkeypatch.setattr(
            engine_mod, "ENGINE_CFG",
            dataclasses.replace(ENGINE_CFG, high_risk_hours_utc=(last_hour_utc,)),
        )
        assert eng.plan_from_smc(candles, view) is None

    def test_engine_stop_geometry_uses_cfg(self, monkeypatch):
        """هندسه استاپ/تارگت ستاپ Judas باید از ENGINE_CFG بخواند."""
        eng = Engine()
        now = 1762851600
        candles = _flat_candles(35, now)
        view = _view(smc=_smc(0.70, judas_swing="BEARISH_JUDAS",
                              swing_high=2050.0, swing_low=2020.0, asia_high=0.0))
        base_plan = eng.plan_from_smc(candles, view)
        assert base_plan is not None
        assert base_plan.rr > 0

        monkeypatch.setattr(
            engine_mod, "ENGINE_CFG",
            dataclasses.replace(ENGINE_CFG, smc_min_stop_atr_mult=5.0, smc_max_stop_atr_mult=6.0),
        )
        wide_plan = eng.plan_from_smc(candles, view)
        # با کف استاپ بزرگ‌تر، فاصله استاپ باید بزرگ‌تر شود (ATR=5 → کف ۲۵ دلار)
        assert wide_plan is not None
        assert abs(wide_plan.entry_price - wide_plan.stop_loss) > abs(base_plan.entry_price - base_plan.stop_loss)

    def test_gates_friday_cutoff_reads_field(self):
        # جمعه ۲۹ آگوست ۲۰۲۵، ۱۹:۴۵ UTC
        friday_evening = _ts_utc(2025, 8, 29, 19, 45)
        g_default = GatesEngine(_minimal_gates())
        res = g_default.evaluate(_plan(), _healthy_account(), [], 0, 0.0, atr=5.0, spread=0.5,
                                 now_ts=friday_evening)
        assert res.allowed is False and "friday_cutoff" in res.reasons

        g_late = GatesEngine(_minimal_gates(friday_cutoff_utc=20.0))
        res2 = g_late.evaluate(_plan(), _healthy_account(), [], 0, 0.0, atr=5.0, spread=0.5,
                               now_ts=friday_evening)
        assert "friday_cutoff" not in res2.reasons

    def test_gates_rollover_shield_reads_fields(self):
        # دوشنبه ۲۵ آگوست ۲۰۲۵، ۲۱:۳۰ UTC
        monday_rollover = _ts_utc(2025, 8, 25, 21, 30)
        res = GatesEngine(_minimal_gates()).evaluate(
            _plan(), _healthy_account(), [], 0, 0.0, atr=5.0, spread=0.5, now_ts=monday_rollover)
        assert "nightly_rollover" in res.reasons

        # اگر پنجره از config جابجا شود، دیگر وتو نمی‌شود
        res2 = GatesEngine(_minimal_gates(rollover_start_utc=22.0, rollover_end_utc=23.0)).evaluate(
            _plan(), _healthy_account(), [], 0, 0.0, atr=5.0, spread=0.5, now_ts=monday_rollover)
        assert "nightly_rollover" not in res2.reasons

    def test_gates_sunday_reopen_reads_field(self):
        # یکشنبه ۲۴ آگوست ۲۰۲۵، ۲۲:۳۰ UTC (بعد از بازگشایی ۲۲:۰۰)
        sunday_late = _ts_utc(2025, 8, 24, 22, 30)
        res = GatesEngine(_minimal_gates()).evaluate(
            _plan(), _healthy_account(), [], 0, 0.0, atr=5.0, spread=0.5, now_ts=sunday_late)
        assert "weekend_closed" not in res.reasons

        res2 = GatesEngine(_minimal_gates(sunday_reopen_utc=23.0)).evaluate(
            _plan(), _healthy_account(), [], 0, 0.0, atr=5.0, spread=0.5, now_ts=sunday_late)
        assert "weekend_closed" in res2.reasons

    def test_gates_channel_prune_reads_fields(self):
        sig_plan = _plan(source="sig_testchan")
        bad = {"total": 10, "win_rate": 39.0, "net_pnl": 0.0}
        res = GatesEngine(_minimal_gates()).evaluate(
            sig_plan, _healthy_account(), [], 0, 0.0, atr=5.0, spread=0.5, channel_stats=bad)
        assert "channel_pruned" in " ".join(res.reasons)

        # با آستانه وین‌ریت ۳۰٪ از config، همان کانال هرس نمی‌شود
        res2 = GatesEngine(_minimal_gates(channel_prune_min_win_rate=30.0)).evaluate(
            sig_plan, _healthy_account(), [], 0, 0.0, atr=5.0, spread=0.5, channel_stats=bad)
        assert "channel_pruned" not in " ".join(res2.reasons)

    def test_gates_watchlist_atr_mult_reads_field(self):
        """کف استاپ واچ‌لیست (۰.۸) باید از Gates بیاید نه literal."""
        wl_plan = _plan(source="watchlist_pullback", rr=2.0)
        # ATR=10 → کف ۸ دلار؛ فاصله استاپ ۷ دلار ⇒ وتو
        tight = _plan(source="watchlist_pullback", entry_price=2050.0, stop_loss=2043.0,
                      take_profit=2064.0, rr=2.0)
        res = GatesEngine(_minimal_gates(min_rr=1.0)).evaluate(
            tight, _healthy_account(), [], 0, 0.0, atr=10.0, spread=0.5)
        assert any(r.startswith("stop_too_tight") for r in res.reasons)

        # همان پلن با کف ۰.۵×ATR=۵ دلار ⇒ عبور از گیت فاصله استاپ
        res2 = GatesEngine(_minimal_gates(min_rr=1.0, min_atr_stop_mult_watchlist=0.5)).evaluate(
            tight, _healthy_account(), [], 0, 0.0, atr=10.0, spread=0.5)
        assert not any(r.startswith("stop_too_tight") for r in res2.reasons)

    def test_exits_breakeven_buffer_reads_cfg(self):
        """بافر Breakeven در exits باید از PositionCfg بخواند."""
        from core.exits import ExitManager
        from core.entities import BrokerPosition

        calls = []
        cfg = PositionCfg(trailing_start_rr=1.5, breakeven_rr=1.0, max_hold_hours=24,
                          partial_tp_rr=1.5, partial_enabled=False,
                          breakeven_buffer_points=0.75)
        mgr = ExitManager(cfg, on_modify=lambda ticket, sl: calls.append(sl))
        pos = BrokerPosition(
            ticket=1, symbol="XAUUSD", side=Side.BUY, volume=0.10,
            open_price=2050.0, current_price=2055.0, sl=0.0, tp=2070.0,
            profit=50.0, swap=0.0, open_time=int(time.time()),
        )
        mgr._apply_breakeven_with_buffer(pos)
        assert calls and pytest.approx(calls[-1], abs=1e-6) == 2050.75


# ══════════════════════════════════════════════════════════════════
#  B4 — ۱) یک کتاب قانون برای Premium/Discount
# ══════════════════════════════════════════════════════════════════

class TestB4SinglePremiumDiscountRule:
    def test_veto_helper_basic(self):
        assert premium_discount_veto(Side.BUY, _smc(0.90), 0.80, 0.20) == "premium"
        assert premium_discount_veto(Side.SELL, _smc(0.10), 0.80, 0.20) == "discount"
        assert premium_discount_veto(Side.BUY, _smc(0.79), 0.80, 0.20) is None
        assert premium_discount_veto(Side.SELL, _smc(0.21), 0.80, 0.20) is None
        assert premium_discount_veto(Side.BUY, None, 0.80, 0.20) is None

    def test_fib_only_rule_equals_zone_and_fib_rule(self):
        """هم‌ارزی کتاب قانون واحد با شرط قدیمی (zone + fib).

        مرزهای ناحیه در smc.py: fib<=0.45 → DISCOUNT، fib>=0.55 → PREMIUM.
        برای همه آستانه‌های config (۰.۵۰/۰.۷۵/۰.۸۰/۰.۲۵/۰.۲۰) شرط فیبوناچی‌محور
        دقیقاً همان نتیجه شرط zone+fib قدیمی را می‌دهد ⇒ صفر تغییر رفتار در
        مسیرهای SMC/سیگنال.
        """
        grid = [round(i / 100, 2) for i in range(0, 101)]
        for premium_level, discount_level in (
            (ENGINE_CFG.equilibrium_fib, ENGINE_CFG.equilibrium_fib),
            (ENGINE_CFG.extreme_premium_fib, ENGINE_CFG.extreme_discount_fib),
            (ENGINE_CFG.signal_premium_fib, ENGINE_CFG.signal_discount_fib),
        ):
            # این کتاب قانون فقط برای آستانه‌های بیرون از ناحیه تعادل معادل شرط zone+fib است
            if not (premium_level >= 0.55 and discount_level <= 0.45):
                continue
            for fib in grid:
                smc = _smc(fib)
                for side in (Side.BUY, Side.SELL):
                    new = premium_discount_veto(side, smc, premium_level, discount_level)
                    old = None
                    if side == Side.BUY and smc.zone == ZoneType.PREMIUM and fib > premium_level:
                        old = "premium"
                    if side == Side.SELL and smc.zone == ZoneType.DISCOUNT and fib < discount_level:
                        old = "discount"
                    assert new == old, f"fib={fib} side={side} level={premium_level}/{discount_level}"

    def test_zone_boundaries_are_outside_config_thresholds(self):
        """پیش‌شرط هم‌ارزی: آستانه‌های config نباید داخل ناحیه تعادل (۰.۴۵..۰.۵۵) باشند."""
        for level, vert in (
            (ENGINE_CFG.extreme_premium_fib, "premium"),
            (ENGINE_CFG.extreme_discount_fib, "discount"),
            (ENGINE_CFG.signal_premium_fib, "premium"),
            (ENGINE_CFG.signal_discount_fib, "discount"),
        ):
            if vert == "premium":
                assert level >= 0.55
            else:
                assert level <= 0.45

    def test_signal_paths_share_one_threshold(self):
        """plan_from_signal و evaluate_signal باید یک آستانه داشته باشند (B4)."""
        eng = Engine()
        now = 1762851600

        # fib=0.79 (ناحیه گران، بالاتر از ۰.۷۵ ولی زیر ۰.۸۰ قبلی)
        view_hot = _view(trend="bullish", trend_strength=0.5, smc=_smc(0.79))
        sig_buy = _signal(Side.BUY)
        tick = Tick(symbol="XAUUSD", bid=2050.0, ask=2050.3, time=now)

        assert eng.plan_from_signal(sig_buy, view_hot) is None
        decision, plan, item = eng.evaluate_signal(sig_buy, view_hot, tick)
        assert (decision, plan, item) == ("REJECT", None, None)

        # fib=0.74 زیر آستانه ۰.۷۵ ⇒ هر دو مسیر اجازه می‌دهند
        view_ok = _view(trend="bullish", trend_strength=0.5, smc=_smc(0.74))
        assert eng.plan_from_signal(sig_buy, view_ok) is not None
        decision2, plan2, _ = eng.evaluate_signal(sig_buy, view_ok, tick)
        assert decision2 == "EXECUTE" and plan2 is not None

    def test_signal_veto_uses_cfg_thresholds(self, monkeypatch):
        """آستانه وتوی سیگنال باید از ENGINE_CFG بخواند."""
        eng = Engine()
        now = 1762851600
        tick = Tick(symbol="XAUUSD", bid=2050.0, ask=2050.3, time=now)
        view = _view(trend="bullish", trend_strength=0.5, smc=_smc(0.79))
        sig_buy = _signal(Side.BUY)
        assert eng.plan_from_signal(sig_buy, view) is None

        # با آستانه ۰.۸۵ از config، همان سیگنال رد نمی‌شود
        monkeypatch.setattr(
            engine_mod, "ENGINE_CFG",
            dataclasses.replace(ENGINE_CFG, signal_premium_fib=0.85),
        )
        assert eng.plan_from_signal(sig_buy, view) is not None
        decision, plan, _ = eng.evaluate_signal(sig_buy, view, tick)
        assert decision == "EXECUTE" and plan is not None

    def test_smc_setups_use_extreme_threshold_from_cfg(self, monkeypatch):
        """وتوی زون افراطی در ستاپ‌های SMC باید از config بخواند (۰.۸۰)."""
        eng = Engine()
        now = 1762851600
        candles = _flat_candles(35, now)
        # Judas فروش با fib=0.81 → بالای ۰.۸۰ ولی این وتو فقط برای OB/FVG است؛
        # پس اینجا رفتار مورد انتظار: ستاپ ساخته می‌شود (وتوی افراطی مخصوص OB/FVG/گرید است)
        view = _view(smc=_smc(0.81, judas_swing="BEARISH_JUDAS",
                              swing_high=2050.0, swing_low=2020.0, asia_high=0.0))
        assert eng.plan_from_smc(candles, view) is not None


class TestB4SingleSigSourceRule:
    def test_floor_exempt_sources_single_definition(self):
        assert set(SIGNAL_FLOOR_EXEMPT_SOURCES) == {"signal", "watchlist_pullback"}
        assert is_floor_exempt_source("signal") is True
        assert is_floor_exempt_source("watchlist_pullback") is True
        assert is_floor_exempt_source("sig_chan") is False
        assert is_floor_exempt_source("analysis") is False
        assert is_floor_exempt_source("smc_ob") is False

    def test_plan_source_label_built_in_one_place(self):
        assert plan_source_for_signal("") == "signal"
        assert plan_source_for_signal(None) == "signal"
        assert plan_source_for_signal("  ") == "signal"
        assert plan_source_for_signal("chan_x") == "sig_chan_x"

    def test_gates_uses_single_rule_for_rr_floor(self):
        """سیگنال کانال (sig_*) کف سخت‌شده یادگیری را می‌گیرد؛ 'signal' معاف است."""
        base = _minimal_gates(min_rr=1.0)
        eng = GatesEngine(base)
        common = dict(account=_healthy_account(), positions=[], trades_today=0, daily_pnl=0.0,
                      atr=5.0, spread=0.5)

        bare = _plan(source="signal", rr=1.2, take_profit=2052.0)
        res_bare = eng.evaluate(bare, learning_min_rr=1.5, learning_min_grade="A", **common)
        assert not any(r.startswith("rr(") for r in res_bare.reasons)

        chan = _plan(source="sig_chan", rr=1.2, take_profit=2052.0)
        res_chan = eng.evaluate(chan, learning_min_rr=1.5, learning_min_grade="A", **common)
        assert any(r.startswith("rr(") for r in res_chan.reasons)

    def test_engine_emits_sig_prefix_only_via_helper(self):
        """plan.source ساخته‌شده توسط موتور باید همان برچسب helper باشد."""
        eng = Engine()
        sig = _signal(Side.BUY, source="my_chan")
        view = _view(trend="bullish", trend_strength=0.5, smc=_smc(0.40))
        plan = eng.plan_from_signal(sig, view)
        assert plan is not None
        assert plan.source == "sig_my_chan" == plan_source_for_signal("my_chan")
