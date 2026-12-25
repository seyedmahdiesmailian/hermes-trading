#!/usr/bin/env python3
"""C2 companion — push a liveness heartbeat from the Linux brain to Windows.

The Windows-side alarm (`ops/windows/hermes_outer_alarm.ps1`) can only report
"not healthy" if it knows what healthy looks like. Once every 5 minutes this
script writes C:\\HermesBackups\\heartbeat.json on the Windows box:

    {"ts": ..., "daemon_active": bool, "bridge_ok": bool, "detail": {...}}

If the Linux host, the trading daemon or this pusher dies, the file goes stale
and the Windows task alarms after 15 minutes. Nothing here touches trading
state: it only reads and reports.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

STATE = ROOT / "data" / "ops" / "heartbeat_push_state.json"
LOG = ROOT / "logs" / "heartbeat_push.log"


def _log(msg: str) -> None:
    line = f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _load_env() -> dict:
    env = dict(os.environ)
    dotenv = ROOT / ".env"
    if dotenv.is_file():
        for line in dotenv.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return env


def _daemon_active() -> bool:
    try:
        done = subprocess.run(["systemctl", "--user", "is-active", "hermes-daemon"],
                              capture_output=True, text=True, timeout=10)
        return (done.stdout or "").strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return False


def _bridge_ok(env: dict) -> bool:
    """Bridge /health over the LAN address, no token needed."""
    host = env.get("HERMES_WIN_IP", "")
    if not host:
        return False
    try:
        import urllib.request

        with urllib.request.urlopen(f"http://{host}:5050/health", timeout=8) as resp:
            return resp.status == 200
    except Exception:
        return False


def build_payload(env: dict) -> dict:
    payload = {
        "ts": int(time.time()),
        "iso": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "daemon_active": _daemon_active(),
        "bridge_ok": _bridge_ok(env),
        "host": "linux-brain",
    }
    central = ROOT / "data" / "heartbeat.json"
    if central.is_file():
        try:
            payload["central"] = json.loads(central.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return payload


def push(payload: dict, env: dict) -> tuple[bool, str]:
    host = env.get("HERMES_WIN_IP", "")
    user = env.get("WIN_USER", "")
    password = env.get("WIN_PASS", "")
    if not (host and user and password):
        return False, "HERMES_WIN_IP / WIN_USER / WIN_PASS missing from .env"
    try:
        import winrm
    except ImportError as exc:  # pragma: no cover
        return False, f"pywinrm missing: {exc}"

    session = winrm.Session(f"http://{host}:5985/wsman", auth=(user, password),
                           transport="ntlm", server_cert_validation="ignore",
                           read_timeout_sec=60)
    blob = json.dumps(payload, ensure_ascii=False)
    # single quotes in PowerShell: double them to stay literal
    ps = (
        "$ErrorActionPreference='Stop';"
        "New-Item -ItemType Directory -Force -Path 'C:\\HermesBackups' | Out-Null;"
        "$p='C:\\HermesBackups\\heartbeat.json';"
        "$tmp=$p + '.tmp';"
        f"Set-Content -Path $tmp -Value '{blob.replace(chr(39), chr(39) * 2)}' -Encoding UTF8;"
        "Move-Item -Path $tmp -Destination $p -Force;"
        "'pushed'"
    )
    done = session.run_ps(ps)
    out = (getattr(done, "std_out", b"") or b"").decode("utf-8", "replace").strip()
    err = (getattr(done, "std_err", b"") or b"").decode("utf-8", "replace").strip()
    return (done.status_code == 0 and "pushed" in out), (err or out)[-200:]


def main() -> int:
    env = _load_env()
    payload = build_payload(env)
    ok, detail = push(payload, env)
    _log(f"push ok={ok} daemon={payload['daemon_active']} bridge={payload['bridge_ok']} :: {detail}")
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({"last_ok": ok, "ts": payload["ts"], "detail": detail},
                                    ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
