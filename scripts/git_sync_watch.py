#!/usr/bin/env python3
"""scripts/git_sync_watch.py — C8: نگهبان پنهان‌شدن `git_sync` (سکوت ۶ هفته‌ای).

ریشه‌ی باگ: `logs/git_sync.log` آخرین خطش ۲۰۲۶-۱۱-۱۱ بود و بعد شش هفته سکوت —
هیچ آلارمی نبود که بگوید sync مرده. `git_sync.sh` وقتی چیزی برای push نباشد
عمداً ساکت است، پس «سکوت» به‌تنهایی گناه نیست؛ گناه وقتی است که **HEAD جلوتر از
آخرین push ثبت‌شده** باشد و لاگ هم ساکت بماند.

نکته: هیچ دستور git اجرا نمی‌شود. HEAD از `.git/HEAD` → ref → فایل ref (یا
packed-refs) خوانده می‌شود؛ فقط فایل‌خوانی، بدون تغییر در مخزن.

کاربرد:
  python3 scripts/git_sync_watch.py            # چاپ JSON + کد خروج 0/1
  python3 scripts/git_sync_watch.py --alert    # علاوه بر آن، آلارم تلگرام با dedup
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
LOG_FILE = BASE / "logs" / "git_sync.log"
STATE_FILE = BASE / "data" / "git_sync_watch_state.json"

# سکوتی که با HEAD جلوتر همراه باشد چند ساعتش «مشکوک» است؟
SILENCE_WARN_H = 24
TAIL_LINES = 400
ALERT_DEDUP_S = 6 * 3600

_ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)")
_PUSH_RC_RE = re.compile(r"push rc=(\d+)")
_PUSH_SHA_RE = re.compile(r"push rc=0\b.*?\s([0-9a-f]{7,40})\s")
_FAIL_PATTERNS = (
    ("no token", "توکن گیت‌هاب در دسترس نبوده (.git_token)"),
    ("detached HEAD", "checkout روی detached HEAD است ⇒ sync رد می‌شود"),
    ("PUSH BLOCKED", "push توسط گیت b45 مسدود شده"),
    ("gate rc=", "گیت تأیید HEAD خراب است ⇒ push بدون تأیید (fail-open)"),
)


# ── خواندن وضعیت ─────────────────────────────────────────────


def read_tail(limit: int = TAIL_LINES) -> list[str]:
    try:
        with LOG_FILE.open("r", encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()[-limit:]
    except OSError:
        return []


def line_ts(line: str) -> float | None:
    m = _ISO_RE.match(line)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def head_sha() -> str | None:
    """SHA کامل HEAD — بدون اجرای git (فقط خواندن .git)."""
    git_dir = BASE / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not head.startswith("ref:"):
        return head.strip() or None  # detached HEAD: خودِ sha
    ref = head.split("ref:", 1)[1].strip()
    loose = git_dir / ref
    if loose.is_file():
        return loose.read_text(encoding="utf-8").strip() or None
    packed = git_dir / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            if line.strip().endswith(" " + ref):
                return line.split()[0]
    return None


def last_pushed_sha(lines: list[str]) -> str | None:
    for line in reversed(lines):
        m = _PUSH_SHA_RE.search(line)
        if m:
            return m.group(1)
    return None


def check() -> dict:
    """ورودی: هیچ. خروجی: دیکشنری verdict با کلیدهای problems/ok/..."""
    lines = read_tail()
    problems: list[str] = []
    now = datetime.now(timezone.utc).timestamp()

    head = head_sha()
    pushed = last_pushed_sha(lines)
    timestamps = [t for t in (line_ts(l) for l in lines) if t]
    last_ts = max(timestamps) if timestamps else None
    log_age_s = int(now - last_ts) if last_ts else None

    if not LOG_FILE.exists():
        problems.append(f"logs/git_sync.log وجود ندارد ({LOG_FILE})")
    elif head is None:
        problems.append("HEAD خوانده نشد — .git قابل خواندن نیست")
    elif head.startswith("ref:") or head == "":
        problems.append("HEAD غیرمنتظره است")
    else:
        if pushed and not head.startswith(pushed) and not pushed.startswith(head):
            silent_h = round((log_age_s or 0) / 3600)
            if log_age_s is None or log_age_s > SILENCE_WARN_H * 3600:
                problems.append(
                    f"HEAD ({head[:7]}) برابر آخرین push ثبت‌شده ({pushed[:7]}) نیست و "
                    f"git_sync.log {silent_h} ساعت ساکت است ⇒ commitها push نشده‌اند"
                )
        elif pushed is None and (log_age_s is None or log_age_s > SILENCE_WARN_H * 3600):
            problems.append("هیچ push موفقی در logs/git_sync.log ثبت نشده است")

    # خطاهای اخیر (۲۴ ساعت گذشته) — با dedup طبیعی روی همان خط‌ها
    recent = [l for l in lines if (line_ts(l) or 0) > now - 24 * 3600]
    for line in recent:
        m = _PUSH_RC_RE.search(line)
        if m and m.group(1) != "0":
            problems.append(f"push ناموفق (rc={m.group(1)}): {line[:160]}")
            continue
        for needle, why in _FAIL_PATTERNS:
            if needle in line:
                problems.append(f"{why}: {line[:160]}")

    # آیا cron هنوز زمان‌بندی sync را دارد؟
    cron_ok = cron_entry_present()
    if cron_ok is False:
        problems.append("در crontab هیچ خطی برای scripts/git_sync.sh نیست ⇒ زمان‌بند حذف شده")

    problems = _collapse(problems)

    return {
        "ok": not problems,
        "problems": problems,
        "head": head,
        "last_pushed_sha": pushed,
        "last_log_ts": last_ts,
        "log_age_s": log_age_s,
        "cron_entry_present": cron_ok,
        "checked_at": now,
    }


def _collapse(problems: list[str]) -> list[str]:
    """تکرار یک الگوی خطا را در یک خط با شمارنده جمع می‌کند."""
    order: list[str] = []
    counts: dict[str, int] = {}
    samples: dict[str, str] = {}
    for p in problems:
        key = p.split(":", 1)[0]
        if key not in counts:
            order.append(key)
            counts[key] = 0
            samples[key] = p
        counts[key] += 1
    out = []
    for key in order:
        n = counts[key]
        out.append(f"{samples[key]} (×{n})" if n > 1 else samples[key])
    return out


def cron_entry_present() -> bool | None:
    """None = نتوانستیم بررسی کنیم (crontab در دسترس نیست)."""
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
    except Exception:  # noqa: BLE001
        return None
    if r.returncode != 0:
        return None
    for line in r.stdout.splitlines():
        s = line.strip()
        if s.startswith("#") or not s:
            continue
        if "git_sync.sh" in s:
            return True
    return False


# ── آلارم (اختیاری، dedup ۶ ساعته) ───────────────────────────


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_state(state: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def alert_if_needed(verdict: dict, send=None) -> bool:
    """آلارم تلگرام فقط وقتی مشکل تازه است/تغییر کرده (dedup ۶ ساعته)."""
    if verdict.get("ok"):
        state = _load_state()
        if state.get("alerted"):
            _save_state({"alerted": False, "last_alert_ts": state.get("last_alert_ts", 0)})
        return False

    state = _load_state()
    now = datetime.now(timezone.utc).timestamp()
    sig = " | ".join(verdict["problems"])
    if state.get("alerted") and state.get("signature") == sig \
            and now - float(state.get("last_alert_ts", 0) or 0) < ALERT_DEDUP_S:
        return False

    if send is None:
        try:
            sys.path.insert(0, str(BASE))
            from notifier.telegram import send_ops as send  # noqa: PLC0415
        except Exception:  # noqa: BLE001
            send = None
    ok = False
    if send is not None:
        try:
            ok = bool(send("🔴 git_sync: " + "\n• ".join([""] + verdict["problems"])))
        except Exception:  # noqa: BLE001
            ok = False
    _save_state({"alerted": True, "signature": sig, "last_alert_ts": now,
                 "last_send_ok": ok})
    return ok


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    verdict = check()
    print(json.dumps(verdict, ensure_ascii=False, indent=2))
    if "--alert" in argv:
        alert_if_needed(verdict)
    return 0 if verdict["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
