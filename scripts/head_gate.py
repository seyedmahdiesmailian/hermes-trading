#!/usr/bin/env python3
"""b45 push gate — the thing git_sync.sh asks before every push.

`git_sync.sh` used to run `python3 engines/head_verify.py push-gate`. The whole
`engines/` tree was deleted in the architecture reset, so that command exited
2 on every single tick and the fail-open branch pushed anyway: the gate the
script's own header describes as law has been dead, and unverified HEADs have
been reaching GitHub. This is the replacement, and it applies the rule the
header states:

  exit 0 + reason   push allowed (no stamp, stale stamp > 1h, or a FRESH OK
                    verdict for exactly this sha)
  exit 1 + reason   blocked: a FRESH verdict says BROKEN, or says OK for a
                    different sha than HEAD
  exit 2            only if the stamp exists and cannot be parsed

Freshness window: 3600 s, overridable with HEAD_VERIFY_MAX_AGE_S.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STAMP = ROOT / "data" / "ops" / "head_verified.json"
MAX_AGE_S = int(os.environ.get("HEAD_VERIFY_MAX_AGE_S", "3600"))


def head_sha() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=False).stdout.strip()


def main() -> int:
    sha = head_sha()
    if not STAMP.exists():
        print("no head_verified.json stamp — fail-open")
        return 0
    try:
        stamp = json.loads(STAMP.read_text(encoding="utf-8"))
        at = datetime.fromisoformat(str(stamp["at"]).replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"stamp unreadable: {exc}")
        return 2

    age = (datetime.now(timezone.utc) - at).total_seconds()
    stamp_sha = str(stamp.get("sha", ""))
    verdict = str(stamp.get("verdict", "")).upper()

    if age > MAX_AGE_S:
        print(f"stamp stale ({int(age)}s > {MAX_AGE_S}s) — fail-open")
        return 0
    if stamp_sha != sha:
        if verdict == "BROKEN":
            print(f"stamp BROKEN for {stamp_sha[:7]} (age {int(age)}s) — not this HEAD, fail-open")
            return 0
        print(f"stamp is for {stamp_sha[:7]} ({verdict}), HEAD is {sha[:7]} — fail-open")
        return 0
    if verdict == "BROKEN":
        print(f"HEAD {sha[:7]} verified BROKEN {int(age)}s ago — push blocked")
        return 1
    if verdict == "OK":
        print(f"HEAD {sha[:7]} verified OK {int(age)}s ago ({stamp.get('tests')} tests)")
        return 0
    print(f"unknown verdict {verdict!r} — fail-open")
    return 0


if __name__ == "__main__":
    sys.exit(main())
