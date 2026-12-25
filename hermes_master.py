#!/usr/bin/env python3
"""Hermes Master — single-cycle runner for the active trading daemon.

Executes one full cycle of the active trading daemon (bridge fetch, market analysis,
SMC structure check, news guard, gates evaluation, orders/ledger sync, and position exit management).

B6: this is a SECOND runner. Calling it while hermes-daemon.service is live means
two processes trading the same account -> duplicate orders. It now fails fast
(exit code 2) unless the daemon unit is stopped, and it reads .env through the
shared loader instead of a private parser.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import subprocess
import sys

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from adapters.mt5 import BridgeError  # noqa: E402
from entry.hermes import HermesDaemon  # noqa: E402
from env_loader import load_dotenv  # noqa: E402

DAEMON_UNIT = "hermes-daemon"
EXIT_DAEMON_ACTIVE = 2


def daemon_is_active(unit: str = DAEMON_UNIT) -> bool:
    """True when the systemd user unit is active (or systemctl cannot be asked).

    Fail-closed on purpose: if we cannot prove the daemon is stopped, a manual
    cycle must not run — an unreadable state is not permission to double-trade.
    """
    try:
        done = subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logging.error("hermes_master: cannot query %s state (%s) — refusing to run", unit, exc)
        return True
    state = (done.stdout or "").strip()
    return state in ("active", "activating", "reloading")


def run_cycle() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    load_dotenv(_ROOT / ".env")
    token = os.environ.get("HERMES_BRIDGE_TOKEN", "")

    if daemon_is_active():
        logging.error(
            "hermes_master: %s.service is active — a manual cycle would duplicate its "
            "orders. Stop it first (systemctl --user stop %s) and run again.",
            DAEMON_UNIT, DAEMON_UNIT,
        )
        return EXIT_DAEMON_ACTIVE

    daemon = HermesDaemon(bridge_token=token)
    try:
        daemon._entry_loop()
        daemon._exit_loop()
        return 0
    except BridgeError as e:
        logging.warning("hermes_master: bridge unavailable: %s", e)
        return 0
    finally:
        daemon.close()


if __name__ == "__main__":
    sys.exit(run_cycle())
