"""
MT5 HTTP Bridge Server (Windows) — CANONICAL SOURCE (review-fix 2026-09-17).

This file is the single source of truth for the bridge that exposes
MetaTrader5 via HTTP REST to the Hermes brain (Linux). It used to be a
"reference copy" while the LIVE process ran an out-of-git C:\\Temp\\bridge.py
fork maintained by download→patch→upload scripts — which meant (a) the repo
copy shipped WITHOUT authentication, so anyone cloning and deploying it put
an open trading API on the LAN, and (b) after a Windows VM loss the deploy
script's first step (download the live file) failed and the only repo source
was the unprotected one. Now:

  * AUTH: every endpoint except /health requires
    `Authorization: Bearer $HERMES_BRIDGE_TOKEN` (env, system-level on the
    Windows box). No token configured -> the server refuses to start.
    /health stays open: it leaks no account data and is the liveness probe
    the deploy scripts use from the box itself.
  * PENDING orders: /api/pending (POST place, GET list) and /api/cancel
    (POST) — ported from the b70 patch that used to live only in the live
    fork (scripts/_deploy_pending_bridge.py).
  * SERVE: waitress (production WSGI), not the Flask dev server.
  * DR: scripts/_deploy_bridge.py pushes THIS file from git; there is no
    download-the-live-copy step anymore.

Wire shapes of the pre-existing endpoints are unchanged (pinned
field-for-field by tests/test_b36_bridge_fixtures.py and
tests/test_b44_management_incident.py).
"""
import hmac
import os
import json
import threading
import time

from flask import Flask, request, jsonify
import MetaTrader5 as mt5
import logging
from datetime import datetime

app = Flask(__name__)


# ─── Auth (review-fix 2026-09-17: the repo bridge used to be UNAUTHENTICATED) ──

def _expected_token() -> str | None:
    """Read at request time so a rotated system env needs no code change."""
    return os.getenv('HERMES_BRIDGE_TOKEN')


@app.before_request
def _check_token():
    """Every route except /health requires the Bearer token.

    Fail-closed in BOTH directions: a missing env token rejects requests
    just like a wrong header does — an unconfigured bridge must never
    silently serve open. (The startup block below refuses to even boot
    without a token; this hook is the second net.)
    """
    if request.path == '/health':
        return None
    expected = _expected_token()
    supplied = request.headers.get('Authorization', '')
    ok = bool(expected) and hmac.compare_digest(supplied, f'Bearer {expected}')
    if not ok:
        log.warning('REJECTED %s %s from %s (%s)',
                    request.method, request.path, request.remote_addr,
                    'no token configured' if not expected
                    else 'missing header' if not supplied else 'bad token')
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return None

# Logging
log_file = os.environ.get('HERMES_BRIDGE_LOG', 'C:/Hermes_MT5_Bridge/mt5_http_server.log')
fh = logging.FileHandler(log_file, encoding='utf-8', errors='replace')
fh.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
logging.getLogger().setLevel(logging.INFO)
logging.getLogger().addHandler(fh)
logging.getLogger().addHandler(logging.StreamHandler())
log = logging.getLogger(__name__)

# ─── AUDIT-2026-10-04 (roadmap 4.1) — order idempotency ──────────────────────
# A POST to /api/order whose reply was lost on the LAN is retried by the Linux
# daemon, and the retry used to open a SECOND position, breaching
# MAX_OPEN_POSITIONS=1 on the engine that sent it. The client now derives a key
# from its intent and carries it in `comment` (see bridge_client.py). We record
# the fulfilled key → ticket BEFORE returning, so a replay finds it and gets
# the FIRST answer back instead of a second trade.
#
# Fail-safe direction: if the ledger cannot be written or read, we log and
# PROCEED to order_send. Idempotency is a duplicate guard, not a safety gate —
# refusing to trade because the guard is broken would flip the bridge from
# "redundant" to "single point of failure" and silently stop all trading.
# The count cap below bounds unbounded growth of the ledger file.
_IDEM_LEDGER = os.environ.get('HERMES_IDEM_LEDGER',
                               'C:/Hermes_MT5_Bridge/idem_ledger.json')
_IDEM_LOCK = threading.Lock()
_IDEM_MAX_ENTRIES = 5000


def _idem_load():
    try:
        with open(_IDEM_LEDGER, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.warning('idem ledger unreadable, treating as empty: %s', e)
        return {}


def _idem_save(ledger: dict) -> None:
    try:
        tmp = _IDEM_LEDGER + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(ledger, f)
        os.replace(tmp, _IDEM_LEDGER)
    except Exception as e:
        log.warning('idem ledger write failed (continuing): %s', e)


def _idem_remember(key: str, payload: dict) -> dict:
    """Record key → first answer, then return that answer.

    Called under _IDEM_LOCK only by send_order after order_send succeeded.
    Bounds the ledger by keeping the most recent entries.
    """
    ledger = _idem_load()
    ledger[key] = payload
    if len(ledger) > _IDEM_MAX_ENTRIES:
        for k in list(ledger)[:len(ledger) - _IDEM_MAX_ENTRIES]:
            del ledger[k]
    _idem_save(ledger)
    return payload


def _idem_check(comment: str | None):
    """Return the first answer for this key, or None if it is new.

    The comment on the wire is `hms<hex10>`; the client computes it from the
    full 16-char key, and we index by exactly what arrived, so two requests
    carrying the same comment are the same intent.
    """
    if not comment or not comment.startswith('hms'):
        return None
    with _IDEM_LOCK:
        return _idem_load().get(comment)


def _idem_check_unlocked(comment: str | None):
    """Same lookup for callers that already hold _IDEM_LOCK (E1).

    threading.Lock is not reentrant, so send_order cannot call _idem_check()
    from inside the locked check→send→remember block.
    """
    if not comment or not comment.startswith('hms'):
        return None
    return _idem_load().get(comment)


# ─── Request hygiene (FIX_BACKLOG E1) ─────────────────────────────────────────
# Safety rails for every mutating endpoint. Two rules:
#   1. An unknown enum value is REJECTED, never coerced. `direction` used to
#      be `'BUY' if x == 'BUY' else 'SELL'`, so a typo or an empty string
#      silently sent a SELL order to the broker.
#   2. A bad request answers with JSON + 4xx, never an unhandled exception
#      (which used to return a 500 and a traceback over the wire).
MAX_BARS = int(os.environ.get('HERMES_BRIDGE_MAX_BARS', '50000'))
MAX_DEAL_DAYS = int(os.environ.get('HERMES_BRIDGE_MAX_DEAL_DAYS', '365'))
MAX_VOLUME = float(os.environ.get('HERMES_BRIDGE_MAX_VOLUME', '5.0'))
MIN_VOLUME = 0.01
COMMENT_MAX = 31                       # MT5 truncates comments at 31 chars
VALID_DIRECTIONS = ('BUY', 'SELL')
_MT5_INIT_INTERVAL = 30.0              # seconds between re-init attempts
_mt5_state = {'last_init': 0.0}
_mt5_state_lock = threading.Lock()


class BadRequest(ValueError):
    """A client mistake: answered with HTTP 400 and a stable error code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _int_arg(src, name: str, default: int, lo: int, hi: int) -> int:
    raw = src.get(name, default) if hasattr(src, 'get') else default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise BadRequest(f'{name}_not_an_int')
    if value < lo or value > hi:
        raise BadRequest(f'{name}_out_of_range')
    return value


def _finite(raw, name: str, lo: float, hi: float | None = None) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise BadRequest(f'{name}_not_a_number')
    if value != value or value in (float('inf'), float('-inf')):
        raise BadRequest(f'{name}_not_finite')
    if value < lo or (hi is not None and value > hi):
        raise BadRequest(f'{name}_out_of_range')
    return value


def _direction(raw) -> str:
    value = str(raw if raw is not None else 'BUY').strip().upper()
    if value not in VALID_DIRECTIONS:
        raise BadRequest('invalid_direction')
    return value


def _volume(raw) -> float:
    """Volume must be a number inside [MIN_VOLUME, MAX_VOLUME].

    A missing key falls back to MIN_VOLUME at the call site; an explicit
    `null` or garbage is a 400 — the old `float(req.get('volume', 0.01))`
    crashed with a 500 on `null`, and silently trading 0.01 on a malformed
    size would be the same class of bug.
    """
    return _finite(raw, 'volume', MIN_VOLUME, MAX_VOLUME)


def _comment(raw, default: str = 'Hermes') -> str:
    return str(raw if raw is not None else default).strip()[:COMMENT_MAX] or default


def _ticket(req) -> int:
    if 'ticket' not in req:
        raise BadRequest('ticket_required')
    try:
        value = int(req['ticket'])
    except (TypeError, ValueError):
        raise BadRequest('ticket_not_an_int')
    if value <= 0:
        raise BadRequest('ticket_out_of_range')
    return value


def ensure_mt5() -> bool:
    """Make sure the terminal is initialised; (re)init at most every 30 s.

    The bridge used to call mt5.initialize() once at boot and exit(1) when it
    failed, so a terminal that was down at boot (or crashed later) left the
    bridge dead until the watchdog happened to restart both. Now the bridge
    starts regardless and heals itself when the terminal comes back.
    """
    if mt5.terminal_info() is not None:
        return True
    now = time.time()
    with _mt5_state_lock:
        if now - _mt5_state['last_init'] < _MT5_INIT_INTERVAL:
            return False
        _mt5_state['last_init'] = now
    try:
        ok = mt5.initialize()
    except Exception as e:                      # noqa: BLE001 - MT5 raises anything
        log.warning('mt5.initialize() raised: %s', e)
        return False
    if not ok:
        log.warning('mt5 re-init failed: %s', mt5.last_error())
        return False
    log.info('mt5 re-initialised')
    return mt5.terminal_info() is not None


def _guard(fn):
    """Turn BadRequest into a 400 and anything unexpected into a logged 500."""
    from functools import wraps

    @wraps(fn)
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except BadRequest as e:
            return jsonify({"ok": False, "error": e.code}), 400
        except (KeyError, TypeError, ValueError) as e:
            log.warning('%s bad request: %s', fn.__name__, e)
            return jsonify({"ok": False, "error": f'bad_request:{e}'}), 400
        except Exception as e:                  # noqa: BLE001
            log.exception('%s failed: %s', fn.__name__, e)
            return jsonify({"ok": False, "error": f'internal_error:{type(e).__name__}'}), 500

    return wrapper


TIMEFRAME_MAP = {
    "M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15, "M30": mt5.TIMEFRAME_M30,
    "H1": mt5.TIMEFRAME_H1, "H4": mt5.TIMEFRAME_H4,
    "D1": mt5.TIMEFRAME_D1, "W1": mt5.TIMEFRAME_W1
}

# ─── Core Endpoints ───────────────────────────────────────────────────────────

@app.route('/')
def index():
    return jsonify({"ok": True, "status": "Hermes MT5 Bridge", "time": datetime.utcnow().isoformat()})

@app.route('/health')
def health():
    """Unauthenticated liveness probe — deliberately tells you almost nothing.

    E1: this used to answer `mt5_not_connected` (503) or `mt5_connected: true`,
    handing an unauthenticated caller the state of the trading terminal. It
    now reports only that the HTTP process is up; terminal/broker state moved
    to the token-protected /api/status.
    """
    return jsonify({"ok": True, "service": "hermes-mt5-bridge",
                    "time": datetime.utcnow().isoformat()})


@app.route('/api/status')
@_guard
def status():
    """Authenticated state: terminal connection + account snapshot."""
    connected = ensure_mt5()
    if not connected:
        return jsonify({"ok": False, "error": "mt5_not_connected"}), 503
    info = mt5.account_info()
    if info is None:
        return jsonify({"ok": False, "error": str(mt5.last_error())}), 500
    return jsonify({
        "ok": True,
        "mt5_connected": True,
        "balance": float(info.balance),
        "equity": float(info.equity),
        "login": info.login,
        "server": info.server,
        "currency": info.currency,
    })

@app.route('/api/account')
def get_account():
    if not ensure_mt5():
        return jsonify({"ok": False, "error": "mt5_not_connected"}), 503
    info = mt5.account_info()
    if info is None:
        return jsonify({"ok": False, "error": str(mt5.last_error())}), 500
    return jsonify({
        "ok": True,
        "balance": float(info.balance),
        "equity": float(info.equity),
        "margin": float(info.margin),
        "margin_free": float(info.margin_free),
        "login": info.login,
        "server": info.server,
        "currency": info.currency,
    })

@app.route('/api/tick/<symbol>')
def get_tick(symbol):
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        return jsonify({"ok": False, "error": "symbol_not_found"}), 404
    return jsonify({
        "ok": True,
        "symbol": symbol,
        "ask": float(tick.ask),
        "bid": float(tick.bid),
        "last": float(tick.last),
        "volume": int(tick.volume),
        "time": int(tick.time),
    })

@app.route('/api/positions')
def get_positions():
    symbol = request.args.get('symbol')
    positions = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
    if positions is None:
        return jsonify({"ok": False, "error": str(mt5.last_error())}), 500
    data = []
    for p in positions:
        data.append({
            "ticket": int(p.ticket),
            "symbol": p.symbol,
            "type": "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL",
            "volume": float(p.volume),
            "price_open": float(p.price_open),
            "sl": float(p.sl),
            "tp": float(p.tp),
            "price_current": float(p.price_current),
            "profit": float(p.profit),
            "swap": float(p.swap),
            "comment": p.comment,
            "time": int(p.time),
        })
    return jsonify({"ok": True, "data": data, "count": len(data)})

# ─── Historical OHLC (old endpoint, still used by Linux client) ────────────────

@app.route('/api/ohlc/<symbol>')
@_guard
def get_ohlc(symbol):
    tf_str = request.args.get('timeframe', 'H1')
    count = _int_arg(request.args, 'count', 100, 1, MAX_BARS)
    tf = TIMEFRAME_MAP.get(tf_str, mt5.TIMEFRAME_H1)
    rates = mt5.copy_rates_from_pos(symbol, tf, 0, count)
    if rates is None:
        return jsonify({"ok": False, "error": str(mt5.last_error())}), 500
    data = [{
        "time": int(r['time']),
        "open": float(r['open']),
        "high": float(r['high']),
        "low": float(r['low']),
        "close": float(r['close']),
        "tick_volume": int(r['tick_volume']),
    } for r in rates]
    return jsonify({"ok": True, "data": data, "timeframe": tf_str, "count": len(data)})

# ─── New standard rates endpoint ─────────────────────────────────────────────

@app.route('/api/rates/<symbol>')
@_guard
def get_rates(symbol):
    tf_str = request.args.get('tf', request.args.get('timeframe', 'H1'))
    count = _int_arg(request.args, 'count', 100, 1, MAX_BARS)
    tf = TIMEFRAME_MAP.get(tf_str, mt5.TIMEFRAME_H1)
    rates = mt5.copy_rates_from_pos(symbol, tf, 0, count)
    if rates is None:
        return jsonify({"ok": False, "error": str(mt5.last_error())}), 500
    data = [{
        "time": int(r['time']),
        "open": float(r['open']),
        "high": float(r['high']),
        "low": float(r['low']),
        "close": float(r['close']),
        "tick_volume": int(r['tick_volume']),
    } for r in rates]
    return jsonify({"ok": True, "data": data, "timeframe": tf_str, "count": len(data)})

# ─── History Deals ────────────────────────────────────────────────────────────

@app.route('/api/history/deals')
@_guard
def get_history_deals():
    symbol = request.args.get('symbol')
    days = _int_arg(request.args, 'days', 7, 1, MAX_DEAL_DAYS)
    from datetime import datetime, timedelta
    from_date = datetime.utcnow() - timedelta(days=days)
    deals = mt5.history_deals_get(from_date, datetime.utcnow())
    if deals is None:
        return jsonify({"ok": False, "error": str(mt5.last_error())}), 500
    data = []
    for d in deals:
        if symbol and d.symbol != symbol:
            continue
        data.append({
            "ticket": int(d.ticket),
            "order": int(d.order),
            "position_id": int(getattr(d, "position_id", 0) or 0),
            "entry": int(d.entry),          # 0=IN 1=OUT 2=INOUT
            "symbol": d.symbol,
            "type": "BUY" if d.type == mt5.ORDER_TYPE_BUY else "SELL",
            "volume": float(d.volume),
            "price": float(d.price),
            "profit": float(d.profit),
            "swap": float(d.swap),
            "commission": float(d.commission),
            "time": int(d.time),
            "comment": d.comment,
        })
    return jsonify({"ok": True, "data": data, "count": len(data)})

# ─── Trading Endpoints ────────────────────────────────────────────────────────

@app.route('/api/order', methods=['POST'])
@_guard
def send_order():
    req = request.json or {}
    symbol = str(req.get('symbol', 'XAUUSD'))
    direction = _direction(req.get('type'))          # E1: unknown -> 400, never SELL
    volume = _volume(req['volume'] if 'volume' in req else MIN_VOLUME)
    sl = _finite(req.get('sl'), 'sl', 0.0) if req.get('sl') is not None else 0.0
    tp = _finite(req.get('tp'), 'tp', 0.0) if req.get('tp') is not None else 0.0
    comment = _comment(req.get('comment'), 'Hermes')  # E1: truncated to 31 chars
    deviation = _int_arg(req, 'deviation', 10, 0, 1000)

    if not ensure_mt5():
        return jsonify({"ok": False, "error": "mt5_not_connected"}), 503

    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        return jsonify({"ok": False, "error": "symbol_tick_unavailable"}), 400

    price = tick.ask if direction == 'BUY' else tick.bid
    order_type = mt5.ORDER_TYPE_BUY if direction == 'BUY' else mt5.ORDER_TYPE_SELL

    # E1: a stop on the wrong side of price is a client bug (or a fat finger);
    # the broker rejects it anyway, but the error used to be a generic retcode.
    if sl > 0 and ((direction == 'BUY' and sl >= price) or (direction == 'SELL' and sl <= price)):
        return jsonify({"ok": False, "error": "sl_on_wrong_side_of_price"}), 400
    if tp > 0 and ((direction == 'BUY' and tp <= price) or (direction == 'SELL' and tp >= price)):
        return jsonify({"ok": False, "error": "tp_on_wrong_side_of_price"}), 400

    # AUDIT-2026-10-04 (roadmap 4.1): a retried order carries the same key as
    # its lost first attempt. Replay the original broker answer — one intent,
    # one position, even across network loss.
    # E1: the check, the send AND the remember now happen under the same lock.
    # Before, only the remember was locked, so two concurrent retries of the
    # same key both passed the check and both called order_send.
    with _IDEM_LOCK:
        prior = _idem_check_unlocked(comment)
        if prior is not None:
            log.info('IDEM replay comment=%s ticket=%s', comment, prior.get('ticket'))
            return jsonify(prior), 200

        request_dict = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": volume,
            "type": order_type,
            "price": price,
            "deviation": deviation,
            "magic": req.get('magic', 20260901),
            "comment": comment,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        if sl > 0:
            request_dict["sl"] = sl
        if tp > 0:
            request_dict["tp"] = tp

        result = mt5.order_send(request_dict)
        if result is None:
            return jsonify({"ok": False, "error": str(mt5.last_error())}), 500
        if result.retcode != mt5.TRADE_RETCODE_DONE:
            return jsonify({"ok": False, "error": f"retcode_{result.retcode}", "retcode": result.retcode}), 400

        answer = {"ok": True, "ticket": int(result.order), "volume": float(result.volume),
                  "price": float(result.price), "retcode": int(result.retcode)}

        if comment.startswith('hms'):
            _idem_remember(comment, answer)

    return jsonify(answer), 200

@app.route('/api/partial', methods=['POST'])
@_guard
def partial_close():
    req = request.json or {}
    ticket = _ticket(req)
    percent = _finite(req.get('percent', 50), 'percent', 1.0, 100.0)

    position = mt5.positions_get(ticket=ticket)
    if not position:
        return jsonify({"ok": False, "error": "position_not_found"}), 404
    pos = position[0]

    volume_to_close = round(float(pos.volume) * (percent / 100.0), 2)
    if volume_to_close < 0.01:
        return jsonify({"ok": False, "error": "volume_too_small"}), 400

    tick = mt5.symbol_info_tick(pos.symbol)
    price = tick.bid if pos.type == mt5.ORDER_TYPE_BUY else tick.ask
    close_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY

    request_dict = {
        "action": mt5.TRADE_ACTION_DEAL,
        "position": ticket,
        "symbol": pos.symbol,
        "volume": volume_to_close,
        "type": close_type,
        "price": price,
        "deviation": 50,
        "type_filling": mt5.ORDER_FILLING_IOC,
        "comment": f"Hermes partial {int(percent)}%",
    }
    result = mt5.order_send(request_dict)
    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        return jsonify({"ok": False, "error": f"partial_close_failed_{result.retcode if result else 'none'}"}), 400
    return jsonify({"ok": True, "closed_volume": float(result.volume), "retcode": result.retcode})

@app.route('/api/modify', methods=['POST'])
@_guard
def modify_position():
    req = request.json or {}
    ticket = _ticket(req)
    sl = _finite(req.get('sl'), 'sl', 0.0) if req.get('sl') is not None else None
    tp = _finite(req.get('tp'), 'tp', 0.0) if req.get('tp') is not None else None
    if sl is None and tp is None:
        return jsonify({"ok": False, "error": "sl_or_tp_required"}), 400

    position = mt5.positions_get(ticket=ticket)
    if not position:
        return jsonify({"ok": False, "error": "position_not_found"}), 404
    pos = position[0]

    request_dict = {
        "action": mt5.TRADE_ACTION_SLTP,
        "position": ticket,
        "symbol": pos.symbol,
        "sl": sl if sl is not None else pos.sl,
        "tp": tp if tp is not None else pos.tp,
    }
    result = mt5.order_send(request_dict)
    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        return jsonify({"ok": False, "error": f"modify_failed_{result.retcode if result else 'none'}"}), 400
    return jsonify({"ok": True, "ticket": ticket, "sl": request_dict['sl'], "tp": request_dict['tp']})

@app.route('/api/close', methods=['POST'])
@_guard
def close_position():
    req = request.json or {}
    ticket = _ticket(req)
    position = mt5.positions_get(ticket=ticket)
    if not position:
        return jsonify({"ok": False, "error": "position_not_found"}), 404

    pos = position[0]
    tick = mt5.symbol_info_tick(pos.symbol)
    price = tick.bid if pos.type == mt5.ORDER_TYPE_BUY else tick.ask
    close_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY

    request_dict = {
        "action": mt5.TRADE_ACTION_DEAL,
        "position": ticket,
        "symbol": pos.symbol,
        "volume": float(pos.volume),
        "type": close_type,
        "price": price,
        "deviation": 50,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    result = mt5.order_send(request_dict)
    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        return jsonify({"ok": False, "error": f"close_failed_{result.retcode if result else 'none'}"}), 400
    return jsonify({"ok": True, "ticket": ticket, "price": float(result.price)})

# ─── Pending (limit) orders — b70, ported from the live fork (2026-09-17) ─────

PENDING_TYPES = {2: mt5.ORDER_TYPE_BUY_LIMIT, 3: mt5.ORDER_TYPE_SELL_LIMIT,
                 4: mt5.ORDER_TYPE_BUY_STOP, 5: mt5.ORDER_TYPE_SELL_STOP}


@app.route("/api/pending", methods=["POST"])
def place_pending():
    """Place a pending/limit order. Client maps the returned 'order' to
    'ticket' (bridge_client.send_pending)."""
    import time as _time
    req = request.json or {}
    try:
        otype = PENDING_TYPES.get(int(req.get("type", 2)))
        if otype is None:
            return jsonify({"ok": False,
                            "error": "type must be 2=BUY_LIMIT 3=SELL_LIMIT"}), 400
        symbol = req.get("symbol", "XAUUSD")
        volume = _volume(req["volume"] if "volume" in req else MIN_VOLUME)
        price = _finite(req["price"], "price", 0.0)
        sl = float(req.get("sl", 0) or 0)
        tp = float(req.get("tp", 0) or 0)
        comment = str(req.get("comment", "hermes-sig"))[:27]
        if not mt5.symbol_select(symbol, True):
            return jsonify({"ok": False,
                            "error": "symbol select failed: " + symbol}), 400
        request_dict = {"action": mt5.TRADE_ACTION_PENDING, "symbol": symbol,
                        "volume": volume, "type": otype, "price": price,
                        "sl": sl, "tp": tp, "deviation": 20,
                        "comment": comment,
                        "magic": int(req.get("magic", 778899)),
                        "type_filling": mt5.ORDER_FILLING_IOC}
        exp = float(req.get("expires_in_hours", 0) or 0)
        if exp > 0:
            request_dict["expiration"] = mt5.ORDER_TIME_SPECIFIED
            request_dict["time_expiration"] = int(_time.time() + exp * 3600)
        result = mt5.order_send(request_dict)
        if result is None:
            return jsonify({"ok": False, "error": "order_send None"}), 500
        if result.retcode != mt5.TRADE_RETCODE_DONE:
            return jsonify({"ok": False,
                            "error": f"retcode_{result.retcode} {result.comment}"}), 400
        return jsonify({"ok": True, "order": int(result.order),
                        "price": float(price)})
    except (KeyError, TypeError, ValueError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.route("/api/pending")
def list_pending():
    """Active pending orders. Client maps 'orders' to 'data'."""
    try:
        out = []
        for o in (mt5.orders_get() or []):
            out.append({"ticket": int(o.ticket), "type": int(o.type),
                        "symbol": o.symbol,
                        "volume": float(o.volume_current),
                        "price_open": float(o.price_open),
                        "sl": float(o.sl or 0), "tp": float(o.tp or 0),
                        "comment": str(o.comment or ""),
                        "magic": int(o.magic or 0)})
        return jsonify({"ok": True, "orders": out})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/cancel", methods=["POST"])
def cancel_pending():
    req = request.json or {}
    try:
        ticket = int(req["ticket"])
        if not mt5.orders_get(ticket=ticket):
            # already filled/expired/cancelled at the broker — success, not 404
            return jsonify({"ok": True, "cancelled": False, "gone": True})
        result = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE,
                                 "order": ticket})
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            return jsonify({"ok": False,
                            "error": f"retcode_{getattr(result, 'retcode', '?')}"}), 400
        return jsonify({"ok": True, "cancelled": True})
    except (KeyError, TypeError, ValueError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400


# ─── Run ──────────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    if not _expected_token():
        # review-fix 2026-09-17: refuse to boot an open trading API. The old
        # repo copy had no auth at all; a tokenless start must be a HARD
        # error the operator sees, not a silent open bridge on the LAN.
        log.error("HERMES_BRIDGE_TOKEN is not set — refusing to start. "
                  "Set it as a SYSTEM environment variable on this box "
                  "(same value as the Linux side's .env).")
        exit(1)
    log.info("MT5 Bridge (canonical) starting on port 5050...")
    # E1/E2: the bridge used to exit(1) when the terminal was not up, so a
    # terminal that was down at boot (or crashed) took the bridge with it and
    # the Linux brain saw a dead bridge instead of an honest "mt5_not_connected".
    # Now the HTTP server always starts and ensure_mt5() heals the link.
    if ensure_mt5():
        log.info("MT5 ready. Balance: %s", mt5.account_info().balance)
    else:
        log.error("MT5 init failed at boot: %s — serving anyway, will retry",
                  mt5.last_error())
    try:
        # waitress: production WSGI server. The threaded Flask dev server
        # is single-process debug tooling — the live fork already served
        # via waitress, and the repo copy silently downgraded every deploy
        # to the dev server.
        from waitress import serve
        serve(app, host='0.0.0.0', port=5050, threads=8)
    finally:
        mt5.shutdown()
        log.info("MT5 Bridge shut down.")