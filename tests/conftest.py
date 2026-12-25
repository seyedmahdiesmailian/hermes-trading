"""tests/conftest.py — Global fixtures for Hermes Trading test suite.

Guarantees 100% isolation so running tests never emits network calls,
Telegram messages, or modifies live databases.
"""
import pytest
from unittest.mock import patch

from _testclock import GATE_TEST_CLOCK_TS, FrozenGateClock  # noqa: F401  (re-export for tests)


# ── ساعت ثابت برای گیت‌ها (رفع تست‌های وابسته به ساعت دیوار) ──────────────
# جزئیات در tests/_testclock.py: گیت friday_cutoff ساعت دیوار را می‌خواند و
# بدون این قفل، تست‌های گیت فقط جمعه‌ها (بعد از ۱۹:۳۰ UTC) می‌افتادند.
@pytest.fixture(autouse=True)
def pin_gate_clock():
    """گیت‌های ریسک نباید رفتارشان به ساعت اجرای تست وابسته باشد."""
    with patch("core.gates.time", FrozenGateClock(GATE_TEST_CLOCK_TS)):
        yield


@pytest.fixture(autouse=True)
def prevent_real_telegram_in_tests():
    """قفل قطعی ارسال پیام تلگرام در حین اجرای تست‌های pytest."""
    with patch("adapters.notify.NotifyAdapter.send", return_value=True):
        yield
