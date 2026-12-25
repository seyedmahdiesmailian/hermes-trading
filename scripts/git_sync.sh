#!/usr/bin/env bash
# b34: auto-sync the checked-out branch to GitHub (private repo). Safe to run
# anytime: pushes only when local is ahead; never force, never touches remote
# history. The protected branch is never inferred or hardcoded here.
#
# b45: NEVER push an UNVERIFIED HEAD. 43c5f52 and 920ed0d shipped commits
# that a clean checkout could not run (untracked module / tests staged
# without their source fixes) — cron pushed them anyway, GitHub inherited
# the breakage, and a restore-from-remote would have restored a dead tree.
# Since b50, scripts/verify_head.sh runs the FULL suite inside HEAD and
# stamps data/ops/head_verified.json; this script asks that stamp before
# every push (scripts/head_gate.py). That gate command pointed at
# engines/head_verify.py after engines/ was deleted, so it exited 2 on every
# tick and the fail-open branch pushed anyway — the gate is only a gate while
# the file it names exists (tests/test_head_gate.py pins that).
#
# Fail-open by design on a MISSING or STALE (>1h) stamp: a dead verifier
# must not freeze pushes forever — backups depend on this cron. But a FRESH
# verdict is law: BROKEN, or OK-for-a-different-sha, blocks the push and
# says so loudly in the log. The reason is always logged, so "verified good"
# and "pushed unverified" are never the same line (b49 posture).
set -u
# b66: derive the repo root from THIS script's own location instead of the
# old `cd /home/ai/hermes-trading` literal — a relocated repo or a second
# checkout used to silently sync the OLD tree while reporting success. The
# bootstrap layer (crontab) is the only place the install path is written.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
cd "$REPO_ROOT" || exit 1

# b45 gate: the interpreter that owns the venv (the repo's own python), so the
# gate cannot fail on a system python missing a dependency.
PY="$REPO_ROOT/.venv/bin/python3"
[ -x "$PY" ] || PY="python3"

# b61: GIT_TOKEN_FILE is a documented .env.example key that NOTHING read —
# git_sync hardcoded `cat .git_token`, so a fresh server was handed a knob
# that does nothing (stale deploy contract). Now honored: source .env with
# the same set -a pattern as hermes_cron.sh, and keep .git_token as the
# default so behaviour is IDENTICAL when the key is unset (the b45
# end-to-end test runs this script in a throwaway repo with no .env).
if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

# Nothing to push? Stay silent (the gate must not spam on idle ticks).
# Resolve the branch from THIS checkout. Never compare or push against
# a fixed protected branch: an Arena/deployment checkout may intentionally
# be on a feature branch, and silently redirecting it is unsafe.
BRANCH=$(git symbolic-ref --quiet --short HEAD 2>/dev/null) || {
  echo "$(date -u +%FT%TZ) detached HEAD — refusing branch sync" >> logs/git_sync.log
  exit 1
}
[ -n "$BRANCH" ] || {
  echo "$(date -u +%FT%TZ) empty branch name — refusing branch sync" >> logs/git_sync.log
  exit 1
}
REMOTE_REF="origin/$BRANCH"
if git show-ref --verify --quiet "refs/remotes/$REMOTE_REF"; then
  AHEAD=$(git rev-list --count "$REMOTE_REF..HEAD" 2>/dev/null || echo "?")
else
  # A new branch has no remote-tracking ref yet; it is not an idle tick.
  AHEAD="?"
fi
if [ "$AHEAD" = "0" ]; then
  exit 0
fi

GATE=$(timeout 30 "$PY" scripts/head_gate.py 2>/dev/null)
GATE_RC=$?
case "$GATE_RC" in
  0) : ;;                              # push allowed (reason in $GATE)
  1) # blocked — loud in the log; the ops page already came from
     # verify_head.sh itself (one writer, one voice — b40 convention), so
     # git_sync must not re-page every 15 min on the same broken HEAD.
     echo "$(date -u +%FT%TZ) PUSH BLOCKED by b45 gate: $GATE" >> logs/git_sync.log
     exit 0
     ;;
  *) # gate itself broken (timeout/crash): fail-open, but say so
     echo "$(date -u +%FT%TZ) b45 gate rc=$GATE_RC (verifier broken?) — fail-open push" >> logs/git_sync.log
     ;;
esac

TOK=$(cat "${GIT_TOKEN_FILE:-.git_token}" 2>/dev/null) || { echo "$(date -u +%FT%TZ) no token"; exit 1; }
git -c credential.helper='!f() { echo "username=x-access-token"; echo "password='"$TOK"'"; }; f' \
    push origin "$BRANCH" >> logs/git_sync.log 2>&1
rc=$?
echo "$(date -u +%FT%TZ) push rc=$rc branch=$BRANCH $(git rev-parse --short HEAD) ahead=$AHEAD gate=\"$GATE\"" >> logs/git_sync.log
exit $rc
