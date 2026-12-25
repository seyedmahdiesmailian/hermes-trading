"""E1 — bridge input hygiene: bad requests answer 4xx JSON, never a traceback,
and an unknown order direction is rejected instead of silently becoming a SELL.

The live bridge runs on Windows with the real MetaTrader5 package. Here the
module is loaded from `ops/windows/bridge.py` with a stub `MetaTrader5` in
sys.modules, so every assertion below is about the code that actually ships.
"""
from __future__ import annotations

import importlib.util
import sys
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BRIDGE_SRC = ROOT / "ops" / "windows" / "bridge.py"
TOKEN = "test-bridge-token"


class _Result:
    def __init__(self, retcode=10009, order=555001, volume=0.01, price=2400.0, comment="Done"):
        self.retcode = retcode
        self.order = order
        self.volume = volume
        self.price = price
        self.comment = comment


class _Tick:
    def __init__(self, ask=2400.5, bid=2400.0):
        self.ask = ask
        self.bid = bid
        self.last = bid
        self.volume = 10
        self.time = 1700000000


class _Info:
    balance = 10000.0
    equity = 10050.0
    margin = 0.0
    margin_free = 10000.0
    login = 10382667
    server = "CapitalxtendLLC-MU"
    currency = "USD"


def _make_stub(mt5_calls: dict):
    m = types.ModuleType("MetaTrader5")
    m.TIMEFRAME_M1, m.TIMEFRAME_M5, m.TIMEFRAME_M15, m.TIMEFRAME_M30 = 1, 5, 15, 30
    m.TIMEFRAME_H1, m.TIMEFRAME_H4, m.TIMEFRAME_D1, m.TIMEFRAME_W1 = 60, 240, 1440, 10080
    m.ORDER_TYPE_BUY, m.ORDER_TYPE_SELL = 0, 1
    m.ORDER_TYPE_BUY_LIMIT, m.ORDER_TYPE_SELL_LIMIT = 2, 3
    m.ORDER_TYPE_BUY_STOP, m.ORDER_TYPE_SELL_STOP = 4, 5
    m.TRADE_ACTION_DEAL, m.TRADE_ACTION_SLTP, m.TRADE_ACTION_PENDING = 1, 2, 3
    m.TRADE_ACTION_REMOVE = 4
    m.ORDER_TIME_GTC, m.ORDER_TIME_SPECIFIED = 0, 1
    m.ORDER_FILLING_IOC = 1
    m.TRADE_RETCODE_DONE = 10009
    m._connected = True

    m.last_error = lambda: (1, "stub")

    def terminal_info():
        return object() if m._connected else None

    def initialize():
        mt5_calls["initialize"] += 1
        m._connected = True
        return True

    def order_send(req):
        mt5_calls["order_send"].append(req)
        delay = mt5_calls.get("delay")
        if delay:
            time.sleep(delay)
        return _Result(order=555000 + len(mt5_calls["order_send"]))

    def positions_get(ticket=None, symbol=None):
        if ticket is None:
            return []
        if ticket == 99001:
            p = types.SimpleNamespace(
                ticket=99001, symbol="XAUUSD", type=0, volume=0.02,
                price_open=2400.0, sl=2390.0, tp=2430.0, price_current=2405.0,
                profit=10.0, swap=0.0, comment="hms", time=1700000000,
            )
            return [p]
        return []

    m.terminal_info = terminal_info
    m.initialize = initialize
    m.order_send = order_send
    m.positions_get = positions_get
    m.account_info = lambda: _Info()
    m.symbol_info_tick = lambda symbol: _Tick()
    m.symbol_select = lambda symbol, enable: True
    m.copy_rates_from_pos = lambda symbol, tf, start, count: []
    m.history_deals_get = lambda a, b: []
    m.orders_get = lambda ticket=None: []
    m.shutdown = lambda: None
    return m


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    """Import the real bridge module against the stub MT5 + temp ledger/log."""
    monkeypatch.setenv("HERMES_BRIDGE_TOKEN", TOKEN)
    monkeypatch.setenv("HERMES_BRIDGE_LOG", str(tmp_path / "bridge.log"))
    monkeypatch.setenv("HERMES_IDEM_LEDGER", str(tmp_path / "idem.json"))
    calls = {"order_send": [], "initialize": 0}
    monkeypatch.setitem(sys.modules, "MetaTrader5", _make_stub(calls))
    spec = importlib.util.spec_from_file_location("bridge_under_test_e1", BRIDGE_SRC)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._TEST_CALLS = calls
    return module


def _post(client, path, payload, token=TOKEN):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post(path, json=payload, headers=headers)


def test_health_is_static_and_leaks_no_terminal_state(bridge):
    resp = bridge.app.test_client().get("/health")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True
    assert "mt5_connected" not in body
    assert "mt5" not in str(body).lower().replace("hermes-mt5-bridge", "")


def test_status_requires_token(bridge):
    client = bridge.app.test_client()
    assert client.get("/api/status").status_code == 401
    ok = client.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 200 and ok.get_json()["mt5_connected"] is True


def test_unknown_direction_is_rejected_not_sold(bridge):
    client = bridge.app.test_client()
    resp = _post(client, "/api/order", {"symbol": "XAUUSD", "type": "sideways", "volume": 0.01})
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "invalid_direction"
    assert bridge._TEST_CALLS["order_send"] == [], "a typo must never reach order_send"


@pytest.mark.parametrize("volume", [0, -0.5, 0.001, 999, "abc", None])
def test_volume_bounds(bridge, volume):
    client = bridge.app.test_client()
    resp = _post(client, "/api/order", {"symbol": "XAUUSD", "type": "BUY", "volume": volume})
    assert resp.status_code == 400
    assert bridge._TEST_CALLS["order_send"] == []


def test_sl_on_wrong_side_is_rejected(bridge):
    client = bridge.app.test_client()
    resp = _post(client, "/api/order",
                 {"symbol": "XAUUSD", "type": "BUY", "volume": 0.01, "sl": 2500.0})
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "sl_on_wrong_side_of_price"


def test_comment_is_truncated_to_mt5_limit(bridge):
    client = bridge.app.test_client()
    long_comment = "x" * 80
    resp = _post(client, "/api/order",
                 {"symbol": "XAUUSD", "type": "BUY", "volume": 0.01, "comment": long_comment})
    assert resp.status_code == 200
    assert len(bridge._TEST_CALLS["order_send"][0]["comment"]) == bridge.COMMENT_MAX


@pytest.mark.parametrize("count", [0, -1, 99999999, "many"])
def test_rate_count_is_capped(bridge, count):
    client = bridge.app.test_client()
    for path in ("/api/rates/XAUUSD", "/api/ohlc/XAUUSD"):
        resp = client.get(f"{path}?count={count}", headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 400
        assert resp.get_json()["error"] == "count_out_of_range" or "not_an_int" in resp.get_json()["error"]


def test_missing_ticket_is_a_400_not_a_500(bridge):
    client = bridge.app.test_client()
    for path in ("/api/close", "/api/partial", "/api/modify"):
        resp = _post(client, path, {})
        assert resp.status_code == 400
        assert resp.get_json()["error"] == "ticket_required"


def test_modify_without_sl_or_tp_is_rejected(bridge):
    client = bridge.app.test_client()
    resp = _post(client, "/api/modify", {"ticket": 99001})
    assert resp.status_code == 400


def test_partial_percent_bounds(bridge):
    client = bridge.app.test_client()
    for percent in (0, -5, 140):
        resp = _post(client, "/api/partial", {"ticket": 99001, "percent": percent})
        assert resp.status_code == 400


def test_idempotent_replay_under_concurrency_sends_once(bridge, monkeypatch):
    """Two concurrent retries of one intent must produce ONE order (E1)."""
    monkeypatch.setitem(bridge._TEST_CALLS, "delay", 0.15)
    client = bridge.app.test_client()
    payload = {"symbol": "XAUUSD", "type": "BUY", "volume": 0.01, "comment": "hmsabcdef1234"}
    results = []

    def fire():
        results.append(_post(client, "/api/order", payload).status_code)

    threads = [threading.Thread(target=fire) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results == [200, 200]
    assert len(bridge._TEST_CALLS["order_send"]) == 1, "the key must be sent exactly once"
    tickets = {r.get_json()["ticket"] for r in
               [_post(client, "/api/order", payload)]}
    assert tickets == {555001}, "the replay returns the FIRST broker answer"


def test_bridge_recovers_when_terminal_comes_back(bridge):
    """E1/E2: a terminal that is down must not take the bridge down with it."""
    bridge._mt5_state["last_init"] = 0.0
    bridge.mt5._connected = False
    assert bridge.ensure_mt5() is True
    assert bridge._TEST_CALLS["initialize"] == 1


def test_ensure_mt5_is_throttled(bridge, monkeypatch):
    bridge._mt5_state["last_init"] = time.time()
    bridge.mt5._connected = False

    def boom():
        raise AssertionError("initialize must not be called inside the throttle window")

    monkeypatch.setattr(bridge.mt5, "initialize", boom)
    assert bridge.ensure_mt5() is False
