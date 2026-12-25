"""B6: hermes_master must fail fast while hermes-daemon is live (no second runner)."""
from __future__ import annotations

import subprocess

import pytest

import hermes_master


class _Done:
    def __init__(self, out: str) -> None:
        self.stdout = out
        self.stderr = ""
        self.returncode = 0


@pytest.mark.parametrize("state", ["active", "activating", "activating"])
def test_daemon_active_states_detected(monkeypatch, state):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Done(state + "\n"))
    assert hermes_master.daemon_is_active() is True


@pytest.mark.parametrize("state", ["inactive", "failed", "unknown"])
def test_daemon_inactive_states(monkeypatch, state):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Done(state + "\n"))
    assert hermes_master.daemon_is_active() is False


def test_unreadable_state_is_fail_closed(monkeypatch):
    def boom(*a, **k):
        raise OSError("systemctl missing")

    monkeypatch.setattr(subprocess, "run", boom)
    assert hermes_master.daemon_is_active() is True


def test_run_cycle_refuses_while_daemon_active(monkeypatch):
    monkeypatch.setattr(hermes_master, "daemon_is_active", lambda *a, **k: True)

    class _NeverConstructed:
        def __init__(self, *a, **k):
            raise AssertionError("HermesDaemon must not be built while the daemon is live")

    monkeypatch.setattr(hermes_master, "HermesDaemon", _NeverConstructed)
    assert hermes_master.run_cycle() == hermes_master.EXIT_DAEMON_ACTIVE
