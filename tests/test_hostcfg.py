"""F3 — the Windows/bridge address has exactly one home (core/hostcfg.py)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import hostcfg  # noqa: E402


@pytest.fixture()
def clean_env(monkeypatch):
    for key in ("BRIDGE_URL", "HERMES_BRIDGE_URL", "WIN_HOST", "HERMES_WIN_IP"):
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def test_config_yaml_is_the_documented_home(clean_env):
    assert hostcfg.bridge_url().startswith("http://")
    assert hostcfg.win_host() in hostcfg.bridge_url()


def test_env_override_wins(clean_env):
    clean_env.setenv("HERMES_WIN_IP", "10.1.2.3")
    assert hostcfg.win_host() == "10.1.2.3"
    assert hostcfg.bridge_url() == "http://10.1.2.3:5050"


def test_explicit_url_override_wins(clean_env):
    clean_env.setenv("HERMES_BRIDGE_URL", "http://bridge.internal:5050/")
    assert hostcfg.bridge_url() == "http://bridge.internal:5050"


def test_win_host_over_hermes_win_ip(clean_env):
    clean_env.setenv("HERMES_WIN_IP", "10.0.0.1")
    clean_env.setenv("WIN_HOST", "10.0.0.9")
    assert hostcfg.win_host() == "10.0.0.9"


def test_missing_config_falls_back_to_the_single_literal(clean_env, tmp_path, monkeypatch):
    monkeypatch.setattr(hostcfg, "CONFIG_PATH", tmp_path / "nope.yaml")
    assert hostcfg.win_host() == hostcfg.DEFAULT_WIN_HOST
    assert hostcfg.bridge_url() == f"http://{hostcfg.DEFAULT_WIN_HOST}:{hostcfg.DEFAULT_BRIDGE_PORT}"
    assert hostcfg.bridge_timeout() == hostcfg.DEFAULT_BRIDGE_TIMEOUT_S


def test_no_stale_literal_outside_hostcfg():
    """Every live module must ask hostcfg instead of spelling the IP out."""
    allow = {"core/hostcfg.py", "config.yaml", ".env", ".env.example"}
    hits = []
    for pattern in ("*.py", "*.yaml", "*.sh"):
        for path in ROOT.rglob(pattern):
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith((".venv/", "archive/", "tests/", "logs/", "data/")):
                continue
            if rel in allow:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if "192.169.22.102" in text:
                hits.append(rel)
    assert hits == [], f"hardcoded Windows host still present in: {hits}"


def test_consumers_resolve_through_hostcfg():
    """A .env override must reach the real call sites (watchdog, monitor, scripts)."""
    script = (
        "import sys; sys.path.insert(0, r'%s')\n"
        "from adapters.watchdog import RemoteMT5Watchdog\n"
        "wd = RemoteMT5Watchdog()\n"
        "print(wd._bridge_url, wd._win_host)\n" % ROOT
    )
    env = {"HERMES_BRIDGE_URL": "http://10.9.9.9:5050", "HERMES_WIN_IP": "10.9.9.9",
           "PATH": "/usr/bin:/bin"}
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                         env=env, cwd=ROOT)
    assert out.returncode == 0, out.stderr
    assert "http://10.9.9.9:5050 10.9.9.9" in out.stdout
