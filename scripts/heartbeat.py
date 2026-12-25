#!/usr/bin/env python3
"""scripts/heartbeat.py — F9: ضربان مرکزی (هر ۵ دقیقه، systemd user timer).

چرا: هیچ فایل وضعیت واحدی نبود که «الان سیستم سالم است؟» را جواب بدهد؛ هر
اسکریپت تعریف خودش از سلامت را داشت و هیچ‌کدام `last_backup_ok` را نمی‌دیدند.

این اسکریپت هر ۵ دقیقه `data/heartbeat.json` را می‌نویسد:

    {"ts": ..., "bridge_ok": bool, "daemon_active": bool,
     "last_backup_ts": float|null, "last_backup_ok": bool|null,
     "journal_age_s": int|null, ...}

و **فقط** وقتی آلارم می‌فرستد که یک سیگنال بیش از ۲ بررسی متوالی (یعنی از
بررسی سوم به بعد) بد بوده باشد. پیام به همان مسیر ops تلگرام می‌رود
(`notifier.telegram.send_ops`). dedup: تا وقتی همان سیگنال بد است، حداکثر
هر ۶ ساعت یک یادآوری، و یک پیام بازگشت وقتی سالم شد.

اجرا: python3 scripts/heartbeat.py            (برای تست دستی)
      systemctl --user start hermes-heartbeat.service
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from core import hostcfg  # noqa: E402  (F3: single source for the bridge address)

HEARTBEAT_FILE = BASE / "data" / "heartbeat.json"
STATE_FILE = BASE / "data" / "heartbeat_state.json"
BACKUP_STATE_FILE = BASE / "data" / "backup_state.json"

# «بیش از ۲ بررسی متوالی بد» ⇒ آلارم از بررسی سوم به بعد.
ALERT_AFTER_CONSECUTIVE = 3
REALERT_EVERY_S = 6 * 3600

BRIDGE_TIMEOUT_S = 5
DAEMON_PROBE_TIMEOUT_S = 10
JOURNAL_PROBE_TIMEOUT_S = 15

# آستانه‌ها
MAX_BACKUP_AGE_S = 26 * 3600        # بک‌آپ روزانه ۲۳:۴۵ UTC ⇒ ۲۶ ساعت = عقب‌افتاده
MAX_JOURNAL_AGE_S = 6 * 3600        # سکوت ژورنال یعنی journald مرده

SIGNAL_LABELS = {
    "bridge": "بریج MT5 (/health)",
    "daemon": "دیمن تریدینگ (hermes-daemon)",
    "backup": "بک‌آپ آفشور",
    "journal": "ژورنال systemd",
}


def _env_loader():
    """همان الگوی بقیه‌ی اسکریپت‌های ops: خواندن مستقیم .env (بدون engines.config)."""
    env_file = BASE / ".env"
    try:
        with env_file.open(encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    except OSError:
        pass


def _user_env() -> dict:
    env = dict(os.environ)
    if not env.get("XDG_RUNTIME_DIR"):
        env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    return env


# ── پروب‌ها ──────────────────────────────────────────────────


def probe_bridge(timeout: int = BRIDGE_TIMEOUT_S) -> bool:
    """بریج روی ویندوز: فقط ۲۰۰ + متن health. خطای شبکه = False (نه exception)."""
    url = hostcfg.bridge_url()
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=timeout) as r:
            body = r.read(800).decode("utf-8", "replace").lower()
        return "ok" in body or "true" in body
    except Exception:  # noqa: BLE001 — نبود بریج = سیگنال False، نه سقوط
        return False


def probe_daemon() -> tuple[bool, str]:
    """`systemctl --user is-active hermes-daemon` → (active?, state-text)."""
    try:
        r = subprocess.run(
            ["systemctl", "--user", "is-active", "hermes-daemon"],
            capture_output=True, text=True, timeout=DAEMON_PROBE_TIMEOUT_S,
            env=_user_env(),
        )
        state = (r.stdout or "").strip() or (r.stderr or "").strip()[:60] or "unknown"
        return state == "active", state
    except Exception as e:  # noqa: BLE001
        return False, f"probe-error: {str(e)[:60]}"


def probe_journal_age(now: float | None = None) -> int | None:
    """سن (ثانیه) آخرین رکورد ژورنال؛ None اگر قابل خواندن نبود."""
    now = now or time.time()
    try:
        r = subprocess.run(
            ["journalctl", "-n", "1", "--output=json", "--no-pager"],
            capture_output=True, text=True, timeout=JOURNAL_PROBE_TIMEOUT_S,
            env=_user_env(),
        )
        out = (r.stdout or "").strip()
        if r.returncode == 0 and out:
            payload = json.loads(out.splitlines()[-1])
            last_ts = int(payload["__REALTIME_TIMESTAMP"]) / 1_000_000
            return int(max(0.0, now - last_ts))
    except Exception:  # noqa: BLE001 — fallback به mtime فایل‌های ژورنال
        pass
    newest = None
    try:
        for d in Path("/var/log/journal").glob("*"):
            for f in d.glob("*.journal"):
                try:
                    mtime = f.stat().st_mtime
                except OSError:
                    continue
                newest = mtime if newest is None else max(newest, mtime)
    except OSError:
        pass
    if newest is None:
        return None
    return int(max(0.0, now - newest))


def read_backup_state() -> tuple[float | None, bool | None]:
    """(last_backup_ts آخرین موفق, last_backup_ok آخرین تلاش) از backup_state.json.

    اگر فایل نبود، تاریخ از آینه‌ی محلی (~/hermes-backups) حدس زده می‌شود؛
    `last_backup_ok` در آن حالت None می‌ماند = «نمی‌دانیم».
    """
    try:
        data = json.loads(BACKUP_STATE_FILE.read_text(encoding="utf-8"))
        ts = data.get("last_backup_ts")
        ok = data.get("last_backup_ok")
        return (float(ts) if ts else None, bool(ok) if ok is not None else None)
    except Exception:  # noqa: BLE001 — نبود/خرابی state = نامعلوم
        pass

    mirror = Path(os.getenv("HERMES_LOCAL_BACKUP_DIR", "")) if os.getenv("HERMES_LOCAL_BACKUP_DIR") \
        else Path.home() / "hermes-backups"
    newest = None
    try:
        for f in mirror.glob("hermes_backup_*.tar.gz"):
            try:
                mtime = f.stat().st_mtime
            except OSError:
                continue
            newest = mtime if newest is None else max(newest, mtime)
    except OSError:
        pass
    return (newest, None)


# ── وضعیت و ارزیابی ──────────────────────────────────────────


def _load_state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("consecutive", {})
            data.setdefault("alerted", {})
            return data
    except Exception:  # noqa: BLE001
        pass
    return {"consecutive": {}, "alerted": {}}


def _save_json(path: Path, payload: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        print(f"[heartbeat] نوشتن {path} ناموفق: {e}", file=sys.stderr)


def evaluate(signals: dict[str, bool], state: dict, now: float) -> tuple[dict, list[str], list[str]]:
    """شمارش متوالی + تصمیم آلارم/بازیابی. خروجی: (state, alerts, recoveries)."""
    consecutive = dict(state.get("consecutive") or {})
    alerted = dict(state.get("alerted") or {})
    alerts: list[str] = []
    recoveries: list[str] = []

    for sig, good in signals.items():
        if good:
            consecutive[sig] = 0
            if sig in alerted:
                alerted.pop(sig, None)
                recoveries.append(sig)
            continue

        consecutive[sig] = int(consecutive.get(sig, 0)) + 1
        if consecutive[sig] < ALERT_AFTER_CONSECUTIVE:
            continue
        last_alert = float(alerted.get(sig, 0) or 0)
        if not last_alert or (now - last_alert) >= REALERT_EVERY_S:
            alerts.append(sig)
            alerted[sig] = now

    new_state = dict(state)
    new_state["consecutive"] = consecutive
    new_state["alerted"] = alerted
    return new_state, alerts, recoveries


def build_message(alerts: list[str], recoveries: list[str], snapshot: dict) -> str:
    parts = []
    if alerts:
        worse = "\n".join(
            f"• {SIGNAL_LABELS.get(s, s)} — {snapshot.get('consecutive', {}).get(s, '?')} بررسی متوالی ناموفق"
            for s in alerts
        )
        parts.append(f"🔴 <b>ضربان هرمس:</b>\n{worse}")
    if recoveries:
        better = "\n".join(f"• {SIGNAL_LABELS.get(s, s)}" for s in recoveries)
        parts.append(f"✅ <b>بازیابی:</b>\n{better}")
    if alerts:
        parts.append(
            f"⏱ {datetime.now(timezone.utc).strftime('%H:%M UTC')} | "
            f"heartbeat: data/heartbeat.json"
        )
    return "\n\n".join(parts)


def collect(now: float | None = None) -> dict:
    """یک شات از همه‌ی سیگنال‌ها — همان چیزی که در heartbeat.json می‌نشیند."""
    now = now or time.time()
    daemon_active, daemon_state = probe_daemon()
    bridge_ok = probe_bridge()
    last_backup_ts, last_backup_ok = read_backup_state()
    journal_age = probe_journal_age(now)

    state = _load_state()
    first_seen = float(state.get("first_seen_ts") or now)
    state["first_seen_ts"] = first_seen

    # اگر هیچ تاریخ بک‌آپی نداریم، سن را از اولین heartbeat حساب می‌کنیم تا
    # «نمی‌دانیم» تا ابد سکوت نکند ولی بلافاصله هم آلارم ندهد.
    backup_ref = last_backup_ts if last_backup_ts else first_seen
    backup_age_s = int(max(0.0, now - backup_ref))
    backup_ok = True
    if last_backup_ok is False:
        backup_ok = False
    if backup_age_s > MAX_BACKUP_AGE_S:
        backup_ok = False

    journal_ok = True if journal_age is None else journal_age <= MAX_JOURNAL_AGE_S

    snapshot = {
        "ts": now,
        "iso": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bridge_ok": bool(bridge_ok),
        "daemon_active": bool(daemon_active),
        "daemon_state": daemon_state,
        "last_backup_ts": last_backup_ts,
        "last_backup_ok": last_backup_ok,
        "backup_age_s": backup_age_s,
        "journal_age_s": journal_age,
        "ok": bool(bridge_ok and daemon_active and backup_ok and journal_ok),
        "signals": {
            "bridge": bool(bridge_ok),
            "daemon": bool(daemon_active),
            "backup": bool(backup_ok),
            "journal": bool(journal_ok),
        },
    }
    return snapshot


def run(send=None, now: float | None = None) -> dict:
    """یک تیک کامل: پروب → تصمیم → نوشتن heartbeat.json → آلارم در صورت لزوم."""
    now = now or time.time()
    _env_loader()
    snapshot = collect(now)
    state = _load_state()
    state.setdefault("first_seen_ts", now)
    state, alerts, recoveries = evaluate(snapshot["signals"], state, now)

    state["last_run_ts"] = now
    state["last_ok"] = snapshot["ok"]
    snapshot["consecutive"] = state["consecutive"]

    if alerts or recoveries:
        message = build_message(alerts, recoveries, snapshot)
        sent = False
        if send is None:
            try:
                from notifier.telegram import send_ops as send  # noqa: PLC0415
            except Exception as e:  # noqa: BLE001
                print(f"[heartbeat] مسیر آلارم در دسترس نیست: {e}", file=sys.stderr)
        if send is not None:
            try:
                sent = bool(send(message))
            except Exception as e:  # noqa: BLE001
                print(f"[heartbeat] ارسال آلارم ناموفق: {e}", file=sys.stderr)
        state["last_alert_send_ok"] = sent
        state["last_alert_ts"] = now
        snapshot["alerted"] = alerts
        snapshot["recovered"] = recoveries

    _save_json(HEARTBEAT_FILE, snapshot)
    _save_json(STATE_FILE, state)
    return snapshot


def main() -> int:
    snapshot = run()
    print(json.dumps(snapshot, ensure_ascii=False))
    return 0 if snapshot["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
