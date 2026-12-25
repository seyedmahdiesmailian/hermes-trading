"""b45 push gate — scripts/head_gate.py is what git_sync.sh actually asks.

Before this, the gate command pointed at `engines/head_verify.py`, a file the
architecture reset deleted: every push logged `b45 gate rc=2 (verifier broken?)
— fail-open push` and went through unverified.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

sys.path.insert(0, str(ROOT / "scripts"))
import head_gate  # noqa: E402

HEAD = "a" * 40


def stamp(tmp_path, verdict="OK", sha=HEAD, age_s=60, tests=301):
    path = tmp_path / "head_verified.json"
    at = datetime.now(timezone.utc) - timedelta(seconds=age_s)
    path.write_text(
        '{"sha": "%s", "verdict": "%s", "at": "%s", "tests": %d}'
        % (sha, verdict, at.isoformat().replace("+00:00", "Z"), tests),
        encoding="utf-8",
    )
    return path


@pytest.fixture()
def gate(tmp_path, monkeypatch):
    monkeypatch.setattr(head_gate, "head_sha", lambda: HEAD)
    monkeypatch.setattr(head_gate, "MAX_AGE_S", 3600)

    def run(verdict="OK", sha=HEAD, age_s=60):
        monkeypatch.setattr(head_gate, "STAMP", stamp(tmp_path, verdict, sha, age_s))
        return head_gate.main()

    return run


def test_fresh_ok_for_this_head_allows_push(gate):
    assert gate(verdict="OK") == 0


def test_fresh_broken_for_this_head_blocks_push(gate):
    assert gate(verdict="BROKEN") == 1


def test_stale_stamp_fails_open(gate):
    assert gate(verdict="BROKEN", age_s=7200) == 0


def test_verdict_for_another_sha_fails_open(gate):
    assert gate(verdict="BROKEN", sha="b" * 40) == 0


def test_missing_stamp_fails_open(tmp_path, monkeypatch):
    monkeypatch.setattr(head_gate, "head_sha", lambda: HEAD)
    monkeypatch.setattr(head_gate, "STAMP", tmp_path / "nope.json")
    assert head_gate.main() == 0


def test_unreadable_stamp_is_rc2(tmp_path, monkeypatch):
    bad = tmp_path / "head_verified.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(head_gate, "STAMP", bad)
    monkeypatch.setattr(head_gate, "head_sha", lambda: HEAD)
    assert head_gate.main() == 2


def test_git_sync_calls_the_gate_that_exists():
    """A gate command pointing at a deleted file is a gate that never ran."""
    text = (ROOT / "scripts" / "git_sync.sh").read_text(encoding="utf-8")
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    assert "engines/head_verify.py" not in code
    assert "scripts/head_gate.py" in code
    assert (ROOT / "scripts" / "head_gate.py").exists()


def test_verify_head_stamp_counts_real_tests():
    text = (ROOT / "scripts" / "verify_head.sh").read_text(encoding="utf-8")
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    assert '"tests": 41' not in code, "hardcoded test count in the stamp"
    assert '"tests": $TESTS' in code
