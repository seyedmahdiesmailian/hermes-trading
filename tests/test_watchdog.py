#!/usr/bin/env python3
"""tests/test_watchdog.py — تست‌های واحد نگهبان خودکار متاتریدر ۵ و سرور ویندوز."""
from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest
from adapters.watchdog import RemoteMT5Watchdog, load_watchdog_from_env


class TestRemoteMT5Watchdog:
    def test_init_and_config(self):
        wd = RemoteMT5Watchdog(
            bridge_url="http://192.169.22.102:5050",
            bridge_token="secret",
            win_host="192.169.22.102",
            win_user="Administrator",
            win_pass="password",
        )
        assert wd._bridge_url == "http://192.169.22.102:5050"
        assert wd._win_user == "Administrator"
        assert wd._consecutive_failures == 0

    def test_storm_guard_throttles_revivals(self):
        wd = RemoteMT5Watchdog()
        wd._last_revival_ts = time.time()  # Revival was just now
        ok, msg = wd.revive(force=False)
        assert ok is False
        assert "صبر کنید" in msg

    @patch("urllib.request.urlopen")
    def test_check_health_success(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"ok": true, "balance": 5000.0, "login": 10382667}'
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        wd = RemoteMT5Watchdog()
        res = wd.check_health()
        assert res["ok"] is True
        assert res["status"] == "HEALTHY"
        assert res["balance"] == 5000.0

    @patch("urllib.request.urlopen")
    def test_check_health_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = Exception("Connection refused")

        wd = RemoteMT5Watchdog()
        res = wd.check_health()
        assert res["ok"] is False
        assert res["status"] == "BRIDGE_UNREACHABLE"
        assert wd._consecutive_failures == 1

    def test_load_watchdog_from_env(self):
        wd = load_watchdog_from_env()
        assert wd is not None
        assert wd._win_host == "192.169.22.102"


# ─────────────────────────────────────────────────────────────────────
# C4 — backoff نمایی ۱۰s→۳۰۰s، توقف بعد از ۱۵ شکست، آلارم بحرانی
# ─────────────────────────────────────────────────────────────────────


class TestReviveBackoff:
    def test_backoff_delays_grow_and_cap(self):
        from adapters.watchdog import BACKOFF_MAX_S, BACKOFF_MIN_S

        wd = RemoteMT5Watchdog()
        assert wd.backoff_delay_s() == BACKOFF_MIN_S
        delays = []
        for _ in range(8):
            wd._register_revive_failure()
            delays.append(wd.backoff_delay_s())
        assert delays[0] == 20      # یک شکست → ۲×۱۰
        assert delays[1] == 40
        assert delays[2] == 80
        assert max(delays) == BACKOFF_MAX_S   # سقف ۳۰۰ ثانیه
        assert delays == sorted(delays)       # یکنوا

    def test_backoff_state_is_persisted_across_restart(self, tmp_path):
        state = tmp_path / "watchdog_state.json"
        wd = RemoteMT5Watchdog(state_file=state)
        wd._register_revive_failure()
        wd._register_revive_failure()
        assert state.exists()

        # «ری‌استارت دیمن»: نمونه‌ی تازه با همان فایل وضعیت
        restarted = RemoteMT5Watchdog(state_file=state)
        assert restarted.consecutive_revive_failures == 2
        assert restarted.backoff_delay_s() == 40   # نه ۳۰۰ ثانیه‌ی ثابت قبلی

    def test_suspended_after_max_consecutive_failures(self, tmp_path):
        from adapters.watchdog import MAX_CONSECUTIVE_REVIVE_FAILURES

        alerts = []
        wd = RemoteMT5Watchdog(state_file=tmp_path / "s.json", alert_fn=alerts.append)
        for _ in range(MAX_CONSECUTIVE_REVIVE_FAILURES):
            wd._register_revive_failure()

        assert wd.revive_suspended is True
        assert len(alerts) == 1                      # فقط یک آلارم بحرانی
        assert "بحرانی" in alerts[0]
        assert "متوقف" in alerts[0]

        # دیگر هیچ تلاش احیایی ساخته نمی‌شود
        ok, msg = wd.revive(force=False)
        assert ok is False
        assert "متوقف" in msg
        assert wd.last_revive_throttled is True

    def test_alert_does_not_repeat_and_survives_restart(self, tmp_path):
        from adapters.watchdog import MAX_CONSECUTIVE_REVIVE_FAILURES

        state = tmp_path / "s.json"
        alerts = []
        wd = RemoteMT5Watchdog(state_file=state, alert_fn=alerts.append)
        for _ in range(MAX_CONSECUTIVE_REVIVE_FAILURES + 5):
            wd._register_revive_failure()
        assert len(alerts) == 1

        restarted = RemoteMT5Watchdog(state_file=state, alert_fn=alerts.append)
        assert restarted.revive_suspended is True
        restarted._register_revive_failure()
        assert len(alerts) == 1

    def test_alert_fn_failure_does_not_break_watchdog(self, tmp_path):
        from adapters.watchdog import MAX_CONSECUTIVE_REVIVE_FAILURES

        def boom(_text):
            raise RuntimeError("telegram down")

        wd = RemoteMT5Watchdog(state_file=tmp_path / "s.json", alert_fn=boom)
        for _ in range(MAX_CONSECUTIVE_REVIVE_FAILURES):
            wd._register_revive_failure()
        assert wd.revive_suspended is True   # بدون exception بیرون‌زده

    @patch("urllib.request.urlopen")
    def test_recovery_resets_backoff_and_suspension(self, mock_urlopen, tmp_path):
        from adapters.watchdog import MAX_CONSECUTIVE_REVIVE_FAILURES

        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"ok": true, "balance": 100.0}'
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        wd = RemoteMT5Watchdog(state_file=tmp_path / "s.json")
        for _ in range(MAX_CONSECUTIVE_REVIVE_FAILURES):
            wd._register_revive_failure()
        assert wd.revive_suspended is True

        assert wd.check_health()["ok"] is True
        assert wd.revive_suspended is False
        assert wd.consecutive_revive_failures == 0
        assert wd.backoff_delay_s() == 10

    def test_throttled_revive_is_distinguishable_from_failed_revive(self):
        """مصرف‌کننده باید بتواند «رد شد» را از «تلاش کرد و نشد» جدا کند."""
        wd = RemoteMT5Watchdog()
        wd._last_revival_ts = time.time()
        ok, msg = wd.revive()
        assert ok is False
        assert wd.last_revive_throttled is True
        assert "صبر کنید" in msg
        assert wd.next_revive_wait_s() >= 0

    def test_force_bypasses_backoff_window(self):
        wd = RemoteMT5Watchdog()
        wd._last_revival_ts = time.time()
        assert wd.revive(force=True)[1].find("صبر کنید") == -1  # وارد مسیر واقعی شد


# ─────────────────────────────────────────────────────────────────────
# C5 — شرط SessionId == 1 و احیای مستقیم
# ─────────────────────────────────────────────────────────────────────


class _FakeWinRM:
    """WinRM تقلبی: SessionId دلخواه برمی‌گرداند، بدون هیچ شبکه‌ای."""

    def __init__(self, procs):
        self._procs = procs
        self.session_calls = 0

    def Session(self, *a, **kw):  # noqa: N802
        outer = self

        class _S:
            def run_ps(self, _cmd):
                outer.session_calls += 1
                r = MagicMock()
                import json as _json

                r.std_out = _json.dumps(outer._procs).encode("utf-8")
                return r

        return _S()


def _install_fake_winrm(monkeypatch, procs):
    import sys
    import types

    fake = _FakeWinRM(procs)
    mod = types.ModuleType("winrm")
    mod.Session = fake.Session
    monkeypatch.setitem(sys.modules, "winrm", mod)
    return fake


class TestSessionCheck:
    def test_session_1_is_reported_ok(self, monkeypatch):
        from adapters.watchdog import MT5_SESSION_ID

        _install_fake_winrm(monkeypatch, [
            {"ProcessName": "terminal64", "SessionId": MT5_SESSION_ID},
            {"ProcessName": "python", "SessionId": MT5_SESSION_ID},
        ])
        diag = RemoteMT5Watchdog().diagnose_windows()
        assert diag["ok"] is True
        assert diag["session_ok"] is True
        assert diag["terminal_session_ok"] is True

    def test_session_0_is_not_ok(self, monkeypatch):
        """MT5 فریز در session 0 قبلاً «سالم» به نظر می‌رسید."""
        _install_fake_winrm(monkeypatch, [
            {"ProcessName": "terminal64", "SessionId": 0},
        ])
        diag = RemoteMT5Watchdog().diagnose_windows()
        assert diag["terminal_running"] is True
        assert diag["terminal_session"] == 0
        assert diag["session_ok"] is False
        assert diag["terminal_session_ok"] is False

    def test_no_process_means_no_session_ok(self, monkeypatch):
        _install_fake_winrm(monkeypatch, [])
        diag = RemoteMT5Watchdog().diagnose_windows()
        assert diag["session_ok"] is False
        assert diag["terminal_session"] is None

    def test_ensure_session1_revives_directly_on_session_0(self, monkeypatch):
        _install_fake_winrm(monkeypatch, [{"ProcessName": "terminal64", "SessionId": 0}])
        wd = RemoteMT5Watchdog()
        calls = []

        def fake_revive(force=False):
            calls.append(force)
            return True, "revived"

        wd.revive = fake_revive
        ok, msg = wd.ensure_session1()
        assert ok is True
        assert calls == [False]          # احیای مستقیم، نه انتظار برای ۳ خطای بریج
        assert "session 0" in msg

    def test_ensure_session1_noop_when_already_session_1(self, monkeypatch):
        _install_fake_winrm(monkeypatch, [{"ProcessName": "terminal64", "SessionId": 1}])
        wd = RemoteMT5Watchdog()
        wd.revive = lambda force=False: (_ for _ in ()).throw(AssertionError("revive نباید صدا زده شود"))
        ok, msg = wd.ensure_session1()
        assert ok is True
        assert "session 1" in msg

    def test_ensure_session1_reports_unreachable_winrm(self, monkeypatch):
        import sys
        import types

        class _Boom:
            def __init__(self, *a, **kw):
                raise RuntimeError("WinRM unreachable")

        mod = types.ModuleType("winrm")
        mod.Session = _Boom
        monkeypatch.setitem(sys.modules, "winrm", mod)

        ok, msg = RemoteMT5Watchdog().ensure_session1()
        assert ok is False
        assert "WinRM" in msg
