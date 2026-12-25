#!/usr/bin/env python3
"""b38: ops dashboard daemon — the 3rd Telegram bot as an interactive panel.

Polls getUpdates on AUTOPILOT_REPORT_BOT_TOKEN (a token nothing else polls,
so no 409 risk) and serves inline-keyboard panels: system status, autopilot,
backup/health, trades. Read-only: it never touches orders, gates or config.

Access control: only AUTOPILOT_REPORT_CHAT_ID (the owner) is served.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # b66: code location, not a literal
sys.path.insert(0, str(ROOT))
try:  # ISP DNS هایجک api.telegram.org می‌کند → پین به IP واقعی با DoH
    from core.net_dns import install as _install_dns_pin

    _install_dns_pin()
except Exception:  # noqa: BLE001
    pass

from env_loader import load_dotenv  # noqa: E402
load_dotenv(ROOT / '.env')

from notifier import dashboards  # noqa: E402

LOGS_DIR = ROOT / 'logs'

# V2: Get ops_chat from env directly
def _ops_chat():
    return os.getenv('TELEGRAM_CHAT_ID', os.getenv('AUTOPILOT_REPORT_CHAT_ID', ''))

STATE = ROOT / 'data/ops/dashboard_state.json'
PANELS = {'sys': '🖥 سیستم', 'auto': '🤖 اتوپایلوت', 'ops': '💾 بکاپ/سلامت',
          'trade': '📊 ترید', 'home': '🏠 خانه'}


def log(msg: str):
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        line = f'[{time.strftime("%Y-%m-%d %H:%M:%S")}] {msg}'
        print(line, flush=True)
        with (LOGS_DIR / 'dashboard.log').open('a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass


def api(method: str, token: str, params: dict | None = None) -> dict:
    try:
        url = f'https://api.telegram.org/bot{token}/{method}'
        data = urllib.parse.urlencode(params).encode() if params else None
        req = urllib.request.Request(url, data=data, method='POST' if data else 'GET')
        # b38fix: long-poll timeout must exceed the getUpdates 'timeout' param
        # (25s), otherwise every poll dies with a socket read timeout.
        return json.loads(urllib.request.urlopen(req, timeout=40).read().decode())
    except Exception as e:
        log(f'api {method} failed: {e}')
        return {}


def load_offset() -> int:
    try:
        return int(json.loads(STATE.read_text()).get('offset', 0))
    except Exception:
        return 0


def save_offset(off: int):
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({'offset': off}))
    except Exception:
        pass


def send_panel(token: str, chat_id: str, panel: str, msg_id=None):
    text, kb = dashboards.ops_render(panel)
    params = {'chat_id': chat_id, 'text': text, 'parse_mode': 'HTML',
              'reply_markup': json.dumps({'inline_keyboard': kb}, ensure_ascii=False)}
    if msg_id:
        params['message_id'] = msg_id
        r = api('editMessageText', token, params)
        if not r.get('ok'):
            api('sendMessage', token, {k: v for k, v in params.items() if k != 'message_id'})
    else:
        api('sendMessage', token, params)


def main():
    token = os.getenv('AUTOPILOT_REPORT_BOT_TOKEN', '')
    owner = str(_ops_chat())  # WP2: nested chain (was flat default; same on prod .env)
    if not token:
        log('AUTOPILOT_REPORT_BOT_TOKEN missing — exiting')
        return 1
    me = api('getMe', token).get('result', {})
    log(f'ops dashboard started as @{me.get("username", "?")}')
    try:
        api('deleteWebhook', token, {'drop_pending_updates': False})
    except Exception:
        pass
    offset = load_offset()
    while True:
        try:
            r = api('getUpdates', token, {'offset': offset + 1, 'timeout': 25})
            updates = r.get('result') or []
            if not updates:
                continue
            for up in updates:
                offset = max(offset, int(up.get('update_id', 0)))
                cb = up.get('callback_query')
                if cb:
                    qid = cb.get('id', '')
                    chat = str(((cb.get('message') or {}).get('chat') or {}).get('id', ''))
                    mid = (cb.get('message') or {}).get('message_id')
                    if chat != owner:
                        api('answerCallbackQuery', token,
                            {'callback_query_id': qid, 'text': 'دسترسی نیست', 'show_alert': True})
                        continue
                    data = cb.get('data') or ''
                    if data.startswith('ops:'):
                        panel = data[4:]
                    elif data.startswith('tr:'):
                        panel = data[3:]
                    else:
                        panel = data or 'home'
                    if panel.startswith('cfm:'):
                        # b40: confirmed operator action — execute, show result
                        ok, msg = dashboards.handle_control(panel[4:])
                        body, kb = dashboards.ops_render('control')
                        api('editMessageText', token, {
                            'chat_id': chat, 'message_id': mid,
                            'text': f'{msg}\n\n{body}', 'parse_mode': 'HTML',
                            'reply_markup': json.dumps({'inline_keyboard': kb},
                                                       ensure_ascii=False)})
                        api('answerCallbackQuery', token,
                            {'callback_query_id': qid, 'text': '', 'show_alert': True})
                        continue
                    send_panel(token, chat, panel, msg_id=mid)
                    api('answerCallbackQuery', token, {'callback_query_id': qid})
                    continue
                msg = (up.get('message') or up.get('edited_message') or {})
                chat = str((msg.get('chat') or {}).get('id', ''))
                text = (msg.get('text') or '').strip()
                if chat != owner or not text:
                    continue
                if text.startswith('/'):
                    cmd = text.split()[0].lstrip('/').split('@')[0].lower()
                    panel = {'home': 'home', 'start': 'home', 'help': 'home',
                             'plan': 'plan', 'pos': 'pos', 'positions': 'pos',
                             'pnl': 'pnl', 'stats': 'pnl', 'risk': 'risk',
                             'sig': 'sig', 'signals': 'sig', 'watchlist': 'sig:wl',
                             'sys': 'sys', 'system': 'sys', 'ping': 'sys:ping'}.get(cmd, 'home')
                    send_panel(token, chat, panel)
                else:
                    send_panel(token, chat, 'home')
            save_offset(offset)
        except KeyboardInterrupt:
            log('stopped')
            return 0
        except Exception:
            import traceback
            log('loop error: ' + traceback.format_exc().strip().splitlines()[-1])
            time.sleep(5)


if __name__ == '__main__':
    sys.exit(main())
