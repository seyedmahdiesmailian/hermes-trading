"""tests/_testclock.py — ساعت قفل‌شدهٔ گیت‌ها برای تست‌ها.

چرا وجود دارد: `GatesEngine.evaluate(now_ts=0)` وقتی `now_ts` داده نشود ساعت
دیوار را می‌خواند و گیت `friday_cutoff` را روی آن ارزیابی می‌کند؛ نتیجه این بود
که یک دسته تست فقط جمعه‌ها بعد از ۱۹:۳۰ UTC می‌افتادند و بقیهٔ هفته سبز بودند.
یک ساعت ثابت برای تست‌ها این وابستگی را حذف می‌کند.

این ماژول عمداً داخل `tests/` است (نه ریشهٔ ریپو) و هیچ چیزی از `conftest`
import نمی‌کند: `unittest discover -s tests` فایل‌های conftest را بارگذاری
نمی‌کند و `import conftest` از ریشهٔ ریپو به conftest دیگری می‌خورد.
"""
from __future__ import annotations

import calendar
import time as _real_time

#: چهارشنبه ۲۰۲۶-۱۲-۲۳ ساعت ۱۲:۰۰ UTC — وسط هفته، وسط سشن، بیرون از هر پنجرهٔ
#: تعطیل/بلک‌اوت. هر تستی که رفتار جمعه/آخر هفته را می‌سنجد باید `now_ts` را
#: صریح بدهد، نه اینکه به ساعت واقعی تکیه کند.
GATE_TEST_CLOCK_TS: float = calendar.timegm((2026, 12, 23, 12, 0, 0))


class FrozenGateClock:
    """شبه‌ماژول `time`: فقط `time()` قفل است، بقیه (gmtime، strftime…) واقعی."""

    def __init__(self, fixed_ts: float = GATE_TEST_CLOCK_TS) -> None:
        self._fixed_ts = fixed_ts

    def time(self) -> float:
        return self._fixed_ts

    def __getattr__(self, name):  # pragma: no cover - pass-through
        return getattr(_real_time, name)


# سازگاری با نام قبلی که در conftest استفاده می‌شد
_FrozenGateClock = FrozenGateClock


def pin_gates_clock() -> tuple[object, object]:
    """ساعت `core.gates` را قفل می‌کند و (ماژول، مقدار قبلی) را برمی‌گرداند."""
    import core.gates as gates_mod

    previous = gates_mod.time
    gates_mod.time = FrozenGateClock()
    return gates_mod, previous
