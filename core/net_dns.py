"""core/net_dns — pin Telegram API hostname to a real IP when ISP DNS is poisoned.

چرا: ISP ایران رکورد A برای api.telegram.org را هایجک می‌کند و IP های بی‌مصرف
(10.10.34.x) برمی‌گرداند؛ نتیجه: هر ارسال تلگرام با ConnectTimeout شکست می‌خورد و
سیستم بی‌صدا از کار می‌افتد (اوتاژ ۲۲–۲۵ دسامبر ۱۱۴۰: هیچ آلارمی نرسید).

راه‌حل: یک بار رکورد A واقعی را با DNS-over-HTTPS روی IP خام (1.1.1.1) می‌گیریم
و socket.getaddrinfo را برای همان هاست‌ها وصله می‌کنیم. اگر DoH هم در دسترس
نبود، لیست IPهای شناخته‌شده‌ی دیتاسنتر تلگرام فالبک است.

استفاده: در ماژول‌های تلگرامی فقط `from core.net_dns import install; install()`
را صدا بزنید (idempotent است و هرگز exception بیرون نمی‌دهد).
خاموش‌کردن اضطراری: HERMES_DNS_PIN=0 در محیط.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
import urllib.request

log = logging.getLogger(__name__)

PINNED_HOSTS = ("api.telegram.org",)
DOH_URL = "https://1.1.1.1/dns-query?name={host}&type=A"
# دیتاسنترهای شناخته‌شده‌ی Bot API — فقط فالبک وقتی DoH جواب نداد
FALLBACK_IPS = {"api.telegram.org": ("149.154.167.220", "149.154.166.110")}
TTL_SEC = 6 * 3600

_lock = threading.Lock()
_cache: dict[str, tuple[tuple[str, ...], float]] = {}
_orig_gai = socket.getaddrinfo
_installed = False


def _is_public(ip: str) -> bool:
    """IP هلث‌شده‌ی ISP را رد کن (10/8, 172.16/12, 192.168/16, 127/8)."""
    try:
        parts = tuple(int(p) for p in ip.split("."))
    except ValueError:
        return False
    if len(parts) != 4:
        return False
    a, b = parts[0], parts[1]
    if a in (10, 127):
        return False
    if a == 172 and 16 <= b <= 31:
        return False
    if a == 192 and b == 168:
        return False
    return True


def _doh_resolve(host: str, timeout: float = 5.0) -> tuple[str, ...]:
    try:
        req = urllib.request.Request(
            DOH_URL.format(host=host), headers={"accept": "application/dns-json"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
        ips = tuple(
            a["data"] for a in data.get("Answer", []) if a.get("type") == 1 and _is_public(a.get("data", ""))
        )
        if ips:
            return ips
        log.warning("dns pin: DoH gave no public IPv4 for %s", host)
    except Exception as e:  # noqa: BLE001 — هرگز نباید بالا را بشکند
        log.warning("dns pin: DoH resolve failed for %s: %s", host, e)
    return FALLBACK_IPS.get(host, ())


def _ips_for(host: str) -> tuple[str, ...]:
    now = time.time()
    hit = _cache.get(host)
    if hit and hit[1] > now:
        return hit[0]
    with _lock:
        hit = _cache.get(host)
        if hit and hit[1] > now:
            return hit[0]
        ips = _doh_resolve(host) or FALLBACK_IPS.get(host, ())
        if ips:
            _cache[host] = (ips, now + TTL_SEC)
            log.info("dns pin: %s -> %s", host, ",".join(ips))
        return ips


def install(hosts: tuple[str, ...] = PINNED_HOSTS) -> None:
    """socket.getaddrinfo را برای هاست‌های تلگرام به IP واقعی وصله کن."""
    global _installed
    if _installed or os.environ.get("HERMES_DNS_PIN", "1") == "0":
        return

    def patched(host, port, family=0, type=0, proto=0, flags=0):  # noqa: A002
        if isinstance(host, str) and host in hosts:
            ips = _ips_for(host)
            if ips:
                out: list = []
                for ip in ips:
                    try:
                        out.extend(_orig_gai(ip, port, socket.AF_INET, type, proto, flags))
                    except OSError:
                        continue
                if out:
                    return out
        return _orig_gai(host, port, family, type, proto, flags)

    socket.getaddrinfo = patched  # type: ignore[assignment]
    _installed = True
    # گرم‌کردن کش تا اولین ارسال تأخیر DoH نگیرد (خطا بی‌اهمیت است)
    threading.Thread(target=lambda: [_ips_for(h) for h in hosts], daemon=True).start()
