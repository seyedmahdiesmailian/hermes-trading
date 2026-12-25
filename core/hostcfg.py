""" FIX_BACKLOG F3 — the one place that knows where the Windows/bridge host is.

The Windows VM's address used to be spelled out as a literal in six files
(`config.yaml`, `.env`, `adapters/watchdog.py` ×4, `scripts/system_health.py`,
`notifier/dashboards.py` ×2, plus every script's own `os.getenv(..., 'http://192.169.22.102:5050')`
default). Moving the VM — or even reading the code — meant trusting five
copies of the same IP to still agree.

Precedence, highest first:
  1. `BRIDGE_URL` / `HERMES_BRIDGE_URL` and `WIN_HOST` / `HERMES_WIN_IP` env
     (kept because the .env and the deploy scripts already set them)
  2. `bridge.url` / `bridge.timeout_s` in config.yaml — the documented home
  3. the last-known historical default, defined once below.

No caching: these are called once per loop tick or once per cron run, and a
cached value would be a new way to disagree with config.yaml.
"""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

import yaml

DEFAULT_WIN_HOST = "192.169.22.102"
DEFAULT_BRIDGE_PORT = 5050
DEFAULT_BRIDGE_TIMEOUT_S = 10.0

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.yaml"

_URL_ENV = ("BRIDGE_URL", "HERMES_BRIDGE_URL")
_HOST_ENV = ("WIN_HOST", "HERMES_WIN_IP")


def _bridge_section() -> dict:
    try:
        raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    section = raw.get("bridge") if isinstance(raw, dict) else None
    return section if isinstance(section, dict) else {}


def bridge_url() -> str:
    """Full base URL of the MT5 bridge, e.g. http://192.169.22.102:5050.

    A host override (WIN_HOST / HERMES_WIN_IP) must move the URL too — that is
    the exact drift F3 is about: .env carried the new IP while this function
    kept returning config.yaml's old URL, so half the code went to the new host
    and half to the old one. Host env therefore beats `bridge.url`, and only
    the port is borrowed from the configured URL.
    """
    for key in _URL_ENV:
        value = (os.getenv(key) or "").strip()
        if value:
            return value.rstrip("/")
    for key in _HOST_ENV:
        host = (os.getenv(key) or "").strip()
        if host:
            return f"http://{host}:{_configured_port()}"
    configured = str(_bridge_section().get("url") or "").strip()
    if configured:
        return configured.rstrip("/")
    return f"http://{win_host()}:{DEFAULT_BRIDGE_PORT}"


def _configured_port() -> int:
    """Port from config.yaml's bridge.url, else the historical default."""
    parsed = urlparse(str(_bridge_section().get("url") or ""))
    return parsed.port or DEFAULT_BRIDGE_PORT


def win_host() -> str:
    """Host part only — what WinRM/ICMP/ssh-style helpers need."""
    for key in _HOST_ENV:
        value = (os.getenv(key) or "").strip()
        if value:
            return value
    host = urlparse(str(_bridge_section().get("url") or "")).hostname
    return host or DEFAULT_WIN_HOST


def bridge_timeout(default: float = DEFAULT_BRIDGE_TIMEOUT_S) -> float:
    try:
        return float(_bridge_section().get("timeout_s", default))
    except (TypeError, ValueError):
        return default
