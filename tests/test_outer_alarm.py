"""C2: outer (Windows-side) alarm artefacts — the alarm must work when Linux is dead."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PS1 = ROOT / "ops" / "windows" / "hermes_outer_alarm.ps1"


def test_ps1_exists_and_watches_the_three_failure_modes():
    text = PS1.read_text(encoding="utf-8")
    for key in ("heartbeat", "backup", "bridge", "mt5"):
        assert f'checks["{key}"]' in text, f"missing check: {key}"
    assert "heartbeat.json" in text
    assert "5050/health" in text


def test_ps1_carries_no_secret_literal():
    text = PS1.read_text(encoding="utf-8")
    assert not re.search(r"\d{8,12}:[A-Za-z0-9_-]{30,}", text), "bot token must never be in the script"
    assert "bot_token.dpapi" in text, "token must be read from the DPAPI file"


def test_ps1_has_resend_throttle_and_recovery_notice():
    text = PS1.read_text(encoding="utf-8")
    assert "ResendAfter" in text
    assert "recovered" in text.lower()


def test_push_timer_units_exist():
    svc = (ROOT / "ops" / "systemd" / "hermes-heartbeat-push.service").read_text(encoding="utf-8")
    tmr = (ROOT / "ops" / "systemd" / "hermes-heartbeat-push.timer").read_text(encoding="utf-8")
    assert "scripts/heartbeat_push.py" in svc
    assert "OnUnitActiveSec=5min" in tmr


def test_build_payload_shape(monkeypatch):
    import scripts.heartbeat_push as hp

    monkeypatch.setattr(hp, "_daemon_active", lambda: True)
    monkeypatch.setattr(hp, "_bridge_ok", lambda env: True)
    payload = hp.build_payload({"HERMES_WIN_IP": "192.0.2.1"})
    assert payload["daemon_active"] is True
    assert payload["bridge_ok"] is True
    assert isinstance(payload["ts"], int) and payload["ts"] > 0
