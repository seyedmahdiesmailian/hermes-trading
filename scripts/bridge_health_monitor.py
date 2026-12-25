#!/usr/bin/env python3
"""Bridge health watchdog (cron */5).

- Logs one line per run to logs/bridge_health.log (no stdout print: cron
  redirects stdout into the same file → duplicate lines).
- Alerts Telegram once after 3 consecutive failures, and once on recovery.
  State kept in data/bridge_health_state.json. Silent while healthy.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent  # b66: code location, not a literal
sys.path.insert(0, str(BASE))

from core import hostcfg  # noqa: E402  (F3: single source for the bridge address)
try:  # ISP DNS هایجک api.telegram.org می‌کند → پین به IP واقعی با DoH
    from core.net_dns import install as _install_dns_pin

    _install_dns_pin()
except Exception:  # noqa: BLE001
    pass

# V2: Load config directly from .env instead of engines.config
def _load_env():
    env_file = BASE / '.env'
    if not env_file.exists():
        return
    with open(env_file) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, val = line.split('=', 1)
            os.environ[key.strip()] = val.strip()

_load_env()

LOG_FILE = BASE / 'logs' / 'bridge_health.log'
STATE_FILE = BASE / 'data' / 'bridge_health_state.json'
FAIL_THRESHOLD = 3


def bridge_urls() -> tuple[str, str]:
    """V2: Get bridge URL from env."""
    url = hostcfg.bridge_url()
    return f"{url}/health", f"{url}/"


def _env():
    """V2: Get ops token and chat from env."""
    return os.getenv('TELEGRAM_BOT_TOKEN', ''), os.getenv('TELEGRAM_CHAT_ID', '')


def _ops_token() -> str:
    """توکن ربات ops — V2 refactor ایمپورت engines.config را حذف کرد ولی این دو
    تابع جا مانده بودند؛ نتیجه: هر آلارم قطعی بریج با NameError می‌مرد و
    اوتاژ ۲۲–۲۵ دسامبر بی‌صدا ماند."""
    return os.getenv('AUTOPILOT_REPORT_BOT_TOKEN', '') or os.getenv('TELEGRAM_BOT_TOKEN', '')


def _ops_chat() -> str:
    return os.getenv('AUTOPILOT_REPORT_CHAT_ID', '') or os.getenv('TELEGRAM_CHAT_ID', '')


def log(msg: str):
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    line = f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    with LOG_FILE.open('a', encoding='utf-8') as f:
        f.write(line + '\n')


def fetch(url: str, timeout=5) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return True, r.read(800).decode('utf-8', 'replace')
    except Exception as e:
        return False, str(e)


def send_telegram(text: str) -> bool:
    """C8: خروجی bool برگرداند — «فرستادم» و «نرسید» نباید یکی به نظر برسند.

    خطای ارسال در state ثبت می‌شود (`alerts_failed`, `last_send_error`) و در
    لاگ هم صریح می‌آید، ولی هیچ‌وقت باعث حلقه‌ی آلارم نمی‌شود.
    """
    token = _ops_token()
    chat = _ops_chat()
    if not token:
        _record_send(False, 'no token')
        return False
    try:
        data = urllib.parse.urlencode({
            'chat_id': chat, 'text': text,
            'disable_web_page_preview': 'true',
        }).encode()
        urllib.request.urlopen(
            urllib.request.Request(f'https://api.telegram.org/bot{token}/sendMessage', data=data),
            timeout=10)
        _record_send(True)
        return True
    except Exception as e:  # noqa: BLE001 — never loop alerts on send failure
        log(f'ALERT SEND FAILED: {str(e)[:200]}')
        _record_send(False, str(e))
        return False


# C8: نتیجه‌ی هر تلاش ارسال در همین اجرا — main() آن را در state ذخیره می‌کند.
_SEND_RESULTS: list[tuple[bool, str]] = []


def _record_send(ok: bool, error: str = '') -> None:
    _SEND_RESULTS.append((ok, error[:200]))


def _drain_send_results(state: dict) -> None:
    """شمارنده‌های ارسال را روی state محاسبه‌ی مجدد می‌کند (persist در state)."""
    if not _SEND_RESULTS:
        return
    sent = sum(1 for ok, _ in _SEND_RESULTS if ok)
    failed = [(e or 'unknown') for ok, e in _SEND_RESULTS if not ok]
    state['alerts_sent'] = int(state.get('alerts_sent', 0)) + sent
    state['alerts_failed'] = int(state.get('alerts_failed', 0)) + len(failed)
    state['last_send_ok'] = not failed
    if failed:
        state['last_send_error'] = failed[-1]
        state['last_send_failed_at'] = datetime.now(timezone.utc).timestamp()
    elif sent:
        state['last_send_error'] = ''
    _SEND_RESULTS.clear()


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding='utf-8'))
    except Exception:
        return {'fails': 0, 'alerted': False}


def _save_state(s: dict):
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(s), encoding='utf-8')
    except Exception:
        pass


def _daemon_check() -> str | None:
    """b31: who watches the watchdog? Returns alert text if the real trading
    daemon (hermes-daemon.service — one process, one loop) is not active."""
    import os
    import subprocess
    env = dict(os.environ)
    if not os.environ.get('XDG_RUNTIME_DIR'):
        env['XDG_RUNTIME_DIR'] = f"/run/user/{os.getuid()}"
    try:
        r = subprocess.run(['systemctl', '--user', 'is-active', 'hermes-daemon'],
                           capture_output=True, text=True, timeout=10, env=env)
        state = r.stdout.strip()
        if state != 'active':
            return f'hermes-daemon.service = {state or "?"} (دایمون تریدینگ بالا نیست)'
    except Exception as e:
        return f'بررسی systemctl ناموفق: {e}'
    return None


def _market_open() -> bool:
    """True when UTC hour is inside config.yaml session_hours. Fail-open on
    config error (dedup already caps alert spam at once/6h)."""
    yaml = None
    try:
        import yaml
    except ImportError:
        return True
    try:
        cfg = yaml.safe_load((BASE / 'config.yaml').read_text()) or {}
        sh = (cfg.get('analysis', {}) or {}).get('session_hours', [7, 17])
        h = datetime.now(timezone.utc).hour
        return sh[0] <= h < sh[1]
    except Exception:
        return True


def main():
    _env()
    _SEND_RESULTS.clear()
    health_url, root_url = bridge_urls()
    ok, text = fetch(health_url)
    healthy = ok and ('true' in text.lower() or 'ok' in text.lower())
    # fallback قدیمی به '/' حذف شد: آن مسیر همیشه 401 است و متن 'Hermes' ندارد،
    # پس فقط لاگ ویندوز را با «REJECTED GET /» آلوده می‌کرد و آلارم واقعی را در
    # نویز گم می‌کرد.

    st = _load_state()
    now_ts = datetime.now(timezone.utc).timestamp()
    st['last_run_ts'] = now_ts
    if healthy:
        log('Bridge health OK')
        if st.get('alerted'):
            send_telegram('✅ بریج MT5 برگشت (health OK)')
        # keep daemon_alerted_at (b31) and C8 send counters — dedup window and
        # delivery accounting must survive healthy ticks
        st['fails'] = 0
        st['alerted'] = False
    else:
        st['fails'] = int(st.get('fails', 0)) + 1
        log(f'Bridge BAD ({st["fails"]}x consecutive) health={text[:150]}')
        if st['fails'] >= FAIL_THRESHOLD and not st.get('alerted'):
            send_telegram(f'⚠️ بریج MT5 قطع است ({st["fails"]} بررسی متوالی ناموفق)\n{datetime.now(timezone.utc).strftime("%H:%M UTC")}\nبررسی: ترمینال MT5 روی ویندوز / C:\\Temp\\bridge.py')
            st['alerted'] = True
    _drain_send_results(st)
    _save_state(st)

    # b31: daemon liveness — ۲۴ ساعته (قبلاً فقط داخل ساعات بازار بود، پس مرگ
    # دایمون ۲۲–۰۰ UTC بی‌صدا می‌ماند). dedup ۶ ساعته جلوی اسپم را می‌گیرد.
    problem = _daemon_check()
    last_alert = float(st.get('daemon_alerted_at', 0) or 0)
    if problem and (now_ts - last_alert) > 6 * 3600:
        send_telegram(f'🔴 دایمون هرمس: {problem}\n{datetime.now(timezone.utc).strftime("%H:%M UTC")}')
        st['daemon_alerted_at'] = now_ts
        log(f'Daemon alert: {problem}')
        _drain_send_results(st)
        _save_state(st)

    return 0 if healthy else 1


if __name__ == '__main__':
    raise SystemExit(main())
