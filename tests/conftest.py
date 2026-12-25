"""tests/conftest.py — Global fixtures for Hermes Trading test suite.

Guarantees 100% isolation so running tests never emits network calls,
Telegram messages, or modifies live databases.
"""
import calendar
import time as _real_time

import pytest
from unittest.mock import patch


# ── ساعت ثابت برای گیت‌ها (رفع تست‌های وابسته به ساعت دیوار) ──────────────
# `GatesEngine.evaluate(now_ts=0)` ساعت دیوار را می‌خواند و گیت `friday_cutoff`
# را روی آن ارزیابی می‌کند. نتیجه: هر تستی که now_ts نمی‌دهد، جمعه بعد از
# ۱۹:۳۰ UTC شکست می‌خورد و بقیهٔ روزها سبز است — یعنی یک باگ ۱۱ تایی که
# فقط جمعه‌ها ظاهر می‌شد. اینجا ساعت را برای ماژول گیت‌ها به چهارشنبهٔ
# ۲۰۲۶-۱۲-۲۳ ساعت ۱۲:۰۰ UTC قفل می‌کنیم؛ هر تستی که رفتار جمعه/شنبه/یکشنبه را
# می‌سنجد باید now_ts را صریح بدهد (و می‌دهد).
GATE_TEST_CLOCK_TS = calendar.timegm((2026, 12, 23, 12, 0, 0))  # Wednesday 12:00 UTC


class _FrozenGateClock:
    """شبه‌ماژول `time`: فقط `time()` قفل است، بقیه (gmtime, strftime...) واقعی."""

    def __init__(self, fixed_ts: float) -> None:
        self._fixed_ts = fixed_ts

    def time(self) -> float:
        return self._fixed_ts

    def __getattr__(self, name):  # pragma: no cover - pass-through
        return getattr(_real_time, name)


@pytest.fixture(autouse=True)
def pin_gate_clock():
    """گیت‌های ریسک نباید رفتارشان به ساعت اجرای تست وابسته باشد."""
    with patch("core.gates.time", _FrozenGateClock(GATE_TEST_CLOCK_TS)):
        yield


@pytest.fixture(autouse=True)
def prevent_real_telegram_in_tests():
    """قفل قطعی ارسال پیام تلگرام در حین اجرای تست‌های pytest."""
    with patch("adapters.notify.NotifyAdapter.send", return_value=True):
        yield
