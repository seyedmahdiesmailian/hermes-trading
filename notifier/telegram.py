#!/usr/bin/env python3
"""notifier/telegram — پل سازگاری (shim) روی adapters/notify.

ریشه‌ی بازنویسی (اوتاژ ۲۲–۲۵ دسامبر): این ماژول از `engines.paths` و
`engines.config` ایمپورت می‌کرد که در معماری V2 حذف شده‌اند. هر مصرف‌کننده‌ای
(مثل scripts/offsite_backup.py:215) با ModuleNotFoundError می‌مرد و چون داخل
`except Exception: pass` بود، آلارم شکست بک‌آپ هرگز به کاربر نرسید.
الان همه‌چیز روی NotifyAdapter سوار است که پین DNS تلگرام (core.net_dns) را
هم نصب می‌کند.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_BASE = Path(__file__).resolve().parent.parent
if str(_BASE) not in sys.path:
    sys.path.insert(0, str(_BASE))

from adapters.notify import NotifyAdapter  # noqa: E402


def _ops_token() -> str:
    return os.getenv('AUTOPILOT_REPORT_BOT_TOKEN', '') or os.getenv('TELEGRAM_BOT_TOKEN', '')


def _ops_chat() -> str:
    return os.getenv('AUTOPILOT_REPORT_CHAT_ID', '') or os.getenv('TELEGRAM_CHAT_ID', '')


def _tg_token() -> str:
    return os.getenv('TELEGRAM_BOT_TOKEN', '')


def _tg_chat() -> str:
    return os.getenv('TELEGRAM_CHAT_ID', '')


def _send(message: str, token: str | None, chat: str | None = None) -> bool:
    token = token or ''
    chat = chat or _tg_chat()
    if not token or not chat:
        print('[TELEGRAM SKIP] token/chat not set')
        return False
    ok = NotifyAdapter(token, chat).send(message)
    print(f'[TELEGRAM] {"200" if ok else "FAIL"}')
    return ok


def send_telegram(message: str) -> bool:
    return _send(message, _tg_token())


def send_ops(message: str) -> bool:
    """آلارم سیستم/عملیات (بک‌آپ، سلامت، watchdog) از ربات ops."""
    return _send(message, _ops_token(), chat=_ops_chat())
