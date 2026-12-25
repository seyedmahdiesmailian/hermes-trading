#!/usr/bin/env python3
"""adapters/watchdog — نگهبان خودکار متاتریدر ۵ و احیای از راه دور سرور ویندوز (Remote MT5 Watchdog).

وظایف اصلی:
۱. پایش سلامت پل ارتباطی لینوکس به ویندوز (HTTP Bridge)
۲. تشخیص قطعی یا فریز متاتریدر ۵ در ویندوز (Process & Session Check via WinRM)
۳. احیای خودکار و بدون دخالت دست MT5 و Bridge در Session 1
۴. اعتبارسنجی اتصال مجدد و ارسال گزارش به تلگرام
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.request
from pathlib import Path
from typing import Optional

from core import hostcfg  # F3: single source for the bridge host

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent

# C4 (بدهی ۲۵ دسامبر): گارد ۳۰۰ ثانیه‌ای قبلی فقط درون‌پروسه بود و با هر
# ری‌استارت صفر می‌شد؛ در خرابی طولانی بریج، دیمن هر چند دقیقه یک revive
# بی‌اثر می‌زد که هر بار تا ۳۵ ثانیه حلقه‌ی ترید را بلاک می‌کرد. الان:
# backoff نمایی ۱۰s→۳۰۰s که در فایل وضعیت ذخیره می‌شود (ری‌استارت آن را صفر
# نمی‌کند) و بعد از ۱۵ شکست متوالی revive کاملاً متوقف و یک آلارم بحرانی
# فرستاده می‌شود تا زمانی که بریج واقعاً سالم برگردد.
BACKOFF_MIN_S = 10
BACKOFF_MAX_S = 300
MAX_CONSECUTIVE_REVIVE_FAILURES = 15

# C5: MT5 باید در session 1 دسکتاپ اجرا شود؛ فریز در session 0 («Authorization
# failed» / نبود تیک) قبلاً فقط با ۳ خطای متوالی بریج دیده می‌شد.
MT5_SESSION_ID = 1

# وضعیت backoff روی دیسک — ری‌استارت دیمن backoff را صفر نمی‌کند.
WATCHDOG_STATE_FILE = ROOT / "data" / "watchdog_state.json"


class RemoteMT5Watchdog:
    """نگهبان خودکار متاتریدر ۵ با اتصال دوگانه HTTP و WinRM."""

    def __init__(
        self,
        bridge_url: str = "",
        bridge_token: str = "",
        win_host: str = "",
        win_user: str = "Administrator",
        win_pass: str = "",
        state_file: Optional[Path] = None,
        alert_fn=None,
    ):
        self._bridge_url = (bridge_url or hostcfg.bridge_url()).rstrip("/")
        self._bridge_token = bridge_token
        self._win_host = win_host or hostcfg.win_host()
        self._win_user = win_user
        self._win_pass = win_pass
        self._last_revival_ts = 0.0
        self._consecutive_failures = 0
        self._consecutive_revive_failures = 0
        self._revive_suspended = False
        self._state_file = Path(state_file) if state_file else None
        self._alert_fn = alert_fn
        # C4: هر مصرف‌کننده (entry/hermes.py) باید بفهمد که revive «رد شد به‌خاطر
        # backoff/توقف» و نه «تلاش کرد و نشد» — این دو پیام یکی نیستند.
        self.last_revive_throttled = False
        self._load_state()

    # ─────────────────────────────────────────────
    # C4: وضعیت پایدار (disk) برای backoff
    # ─────────────────────────────────────────────

    def _load_state(self) -> None:
        if not self._state_file:
            return
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — نبود/خرابی فایل وضعیت = شروع تمیز
            return
        try:
            self._consecutive_revive_failures = int(data.get("consecutive_revive_failures", 0))
            self._last_revival_ts = float(data.get("last_revival_ts", 0.0) or 0.0)
            self._revive_suspended = bool(data.get("revive_suspended", False))
        except (TypeError, ValueError):
            self._consecutive_revive_failures = 0
            self._last_revival_ts = 0.0
            self._revive_suspended = False

    def _persist_state(self) -> None:
        if not self._state_file:
            return
        payload = {
            "consecutive_revive_failures": self._consecutive_revive_failures,
            "last_revival_ts": self._last_revival_ts,
            "revive_suspended": self._revive_suspended,
            "updated_at": time.time(),
        }
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(json.dumps(payload), encoding="utf-8")
        except Exception:  # noqa: BLE001 — نبود state نباید ترید را بخواباند
            log.warning("watchdog: نوشتن فایل وضعیت ناموفق بود (%s)", self._state_file)

    # ─────────────────────────────────────────────
    # C4: backoff و توقف
    # ─────────────────────────────────────────────

    def backoff_delay_s(self) -> int:
        """فاصله‌ی لازم بین دو revive بر اساس شکست‌های متوالی (۱۰s → ۳۰۰s)."""
        delay = BACKOFF_MIN_S * (2 ** min(self._consecutive_revive_failures, 10))
        return int(min(BACKOFF_MAX_S, delay))

    @property
    def revive_suspended(self) -> bool:
        return self._revive_suspended

    @property
    def consecutive_revive_failures(self) -> int:
        return self._consecutive_revive_failures

    def next_revive_wait_s(self) -> int:
        """ثانیه‌ی باقی‌مانده تا اجازه‌ی تلاش بعدی (۰ = همین حالا مجاز)."""
        if self._revive_suspended:
            return -1
        remaining = self.backoff_delay_s() - (time.time() - self._last_revival_ts)
        return max(0, int(remaining))

    def _alert(self, text: str) -> None:
        if not self._alert_fn:
            return
        try:
            self._alert_fn(text)
        except Exception:  # noqa: BLE001 — آلارم خراب نباید watchdog را بکشد
            log.warning("watchdog: ارسال آلارم ناموفق بود")

    def _register_revive_failure(self) -> None:
        self._consecutive_revive_failures += 1
        if self._consecutive_revive_failures >= MAX_CONSECUTIVE_REVIVE_FAILURES \
                and not self._revive_suspended:
            self._revive_suspended = True
            log.critical(
                "RemoteMT5Watchdog: %d شکست متوالی احیا — revive متوقف شد تا بازگشت بریج",
                self._consecutive_revive_failures,
            )
            self._alert(
                f"🚨 <b>بحرانی:</b> احیای خودکار MT5 بعد از "
                f"{self._consecutive_revive_failures} تلاش متوالی ناموفق <b>متوقف شد</b>.\n"
                f"تا زمانی که بریج /health سالم برنگردد تلاش تازه‌ای انجام نمی‌شود — "
                f"ترمینال MT5 روی ویندوز و session 1 را دستی بررسی کنید."
            )
        self._persist_state()

    def _register_recovery(self) -> None:
        """بریج سالم شد → backoff و توقف صفر می‌شوند."""
        changed = bool(self._consecutive_revive_failures) or self._revive_suspended
        self._consecutive_revive_failures = 0
        self._revive_suspended = False
        if changed:
            self._persist_state()

    def check_health(self) -> dict:
        """بررسی سریع سلامت اتصال بریج و اکانت بروکر."""
        t0 = time.time()
        try:
            req = urllib.request.Request(f"{self._bridge_url}/api/account")
            if self._bridge_token:
                req.add_header("Authorization", f"Bearer {self._bridge_token}")
            with urllib.request.urlopen(req, timeout=4) as response:
                data = json.loads(response.read().decode("utf-8"))
                latency = round((time.time() - t0) * 1000, 1)
                if data.get("balance") is not None or data.get("ok"):
                    self._consecutive_failures = 0
                    # C4: بریج سالم شد → backoff و توقف احیا صفر می‌شوند.
                    self._register_recovery()
                    return {
                        "ok": True,
                        "status": "HEALTHY",
                        "latency_ms": latency,
                        "login": data.get("login"),
                        "balance": data.get("balance"),
                    }
                else:
                    return {
                        "ok": False,
                        "status": "TERMINAL_NOT_CONNECTED",
                        "error": data.get("error", "Unknown"),
                    }
        except Exception as e:
            self._consecutive_failures += 1
            return {
                "ok": False,
                "status": "BRIDGE_UNREACHABLE",
                "error": str(e),
                "consecutive_failures": self._consecutive_failures,
            }

    def diagnose_windows(self) -> dict:
        """اتصال از طریق WinRM و استعلام دقیق پروسه‌ها و سشن‌ها."""
        try:
            import winrm

            s = winrm.Session(
                self._win_host,
                auth=(self._win_user, self._win_pass),
                transport="ntlm",
                server_cert_validation="ignore",
                read_timeout_sec=25,
                operation_timeout_sec=15,
            )
            ps_cmd = (
                "Get-Process -Name terminal64, python -ErrorAction SilentlyContinue | "
                "Select-Object Id, ProcessName, SessionId, WorkingSet64 | "
                "ConvertTo-Json -Compress"
            )
            r = s.run_ps(ps_cmd)
            out_str = r.std_out.decode("utf-8", "replace").strip()
            if not out_str:
                return {
                    "ok": True,
                    "processes": [],
                    "terminal_running": False,
                    "python_running": False,
                    # C5: نبود پروسه یعنی session شرط را برآورده نمی‌کند.
                    "terminal_session": None,
                    "terminal_session_ok": False,
                    "python_session": None,
                    "python_session_ok": False,
                    "session_ok": False,
                }

            parsed = json.loads(out_str)
            procs = parsed if isinstance(parsed, list) else [parsed]

            term_procs = [p for p in procs if p.get("ProcessName") == "terminal64"]
            py_procs = [p for p in procs if p.get("ProcessName") == "python"]

            term_session = term_procs[0].get("SessionId") if term_procs else None
            py_session = py_procs[0].get("SessionId") if py_procs else None

            return {
                "ok": True,
                "terminal_running": len(term_procs) > 0,
                "terminal_session": term_session,
                # C5: SessionId را می‌خواندیم ولی هیچ شرطی رویش نبود؛ MT5 فریز در
                # session 0 (بدون دسکتاپ ⇒ بدون تیک/لاگین) «سالم» به نظر می‌رسید.
                "terminal_session_ok": term_session == MT5_SESSION_ID,
                "python_running": len(py_procs) > 0,
                "python_session": py_session,
                "python_session_ok": py_session == MT5_SESSION_ID,
                "session_ok": bool(term_procs) and term_session == MT5_SESSION_ID,
                "processes": procs,
            }
        except Exception as e:
            return {"ok": False, "error": f"WinRM connection failed: {e}"}

    def ensure_session1(self) -> tuple[bool, str]:
        """C5: شرط `SessionId == 1` و احیای مستقیم در صورت نقض آن.

        قبلاً watchdog مقدار SessionId را می‌خواند و دور می‌ریخت؛ MT5 فریز در
        session 0 فقط وقتی دیده می‌شد که بریج ۳ بار متوالی خطا می‌داد. الان خود
        نبودن/غلط بودن session به‌تنهایی trigger احیای مستقیم است.
        """
        diag = self.diagnose_windows()
        if not diag.get("ok"):
            return False, f"WinRM در دسترس نیست: {diag.get('error')}"
        if diag.get("session_ok"):
            return True, f"terminal64 در session {MT5_SESSION_ID} است"
        if not diag.get("terminal_running"):
            reason = "terminal64 اجرا نمی‌شود"
        else:
            reason = (
                f"terminal64 در session {diag.get('terminal_session')} است "
                f"(باید {MT5_SESSION_ID} باشد)"
            )
        log.warning("RemoteMT5Watchdog: %s → احیای مستقیم", reason)
        ok, msg = self.revive()
        return ok, f"{reason} → {msg}"

    def revive(self, force: bool = False) -> tuple[bool, str]:
        """احیای خودکار متاتریدر ۵ و بریج در Session 1 ویندوز."""
        now = time.time()
        self.last_revive_throttled = False

        # C4: بعد از ۱۵ شکست متوالی، احیا کاملاً متوقف است تا بریج سالم برگردد.
        if self._revive_suspended and not force:
            self.last_revive_throttled = True
            return False, (
                f"احیا متوقف شده — {self._consecutive_revive_failures} تلاش متوالی ناموفق؛ "
                f"تا بازگشت سلامت بریج تلاش تازه‌ای انجام نمی‌شود."
            )

        # گارد ضد طوفان با backoff نمایی (۱۰s → ۳۰۰s) — مقدار در دیسک ذخیره
        # می‌شود، پس ری‌استارت دیمن آن را به ۳۰۰ ثانیه‌ی ثابت برنمی‌گرداند.
        delay_s = self.backoff_delay_s()
        if not force and (now - self._last_revival_ts < delay_s):
            wait_s = int(delay_s - (now - self._last_revival_ts))
            self.last_revive_throttled = True
            return False, f"احیا اخیراً انجام شده — لطفاً {wait_s} ثانیه صبر کنید."

        self._last_revival_ts = now
        self._persist_state()
        log.warning("RemoteMT5Watchdog: آغاز عملیات بازیابی و ری‌استارت سرور ویندوز...")

        try:
            import winrm

            s = winrm.Session(
                self._win_host,
                auth=(self._win_user, self._win_pass),
                transport="ntlm",
                server_cert_validation="ignore",
                read_timeout_sec=35,
                operation_timeout_sec=25,
            )

            # ۱. بستن پروسه‌های قفل‌شده
            kill_script = "Stop-Process -Name terminal64, python -Force -ErrorAction SilentlyContinue; 'killed'"
            s.run_ps(kill_script)
            time.sleep(2)

            # ۲. راه‌اندازی مجدد در Session 1 با استفاده از استارت‌آپ ویندوز
            # نکته طلایی: اجرای مستقیم شورت‌کات استارت‌آپ تضمین می‌کند پروسه در سشن ۱ دسکتاپ بالا می‌آید
            start_script = (
                r'Start-Process -FilePath "C:\Users\Administrator\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\Start_Hermes_Bridge.bat"; '
                r'Start-Process -FilePath "C:\Users\Administrator\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\MT5.lnk"; '
                r"'started'"
            )
            r = s.run_ps(start_script)
            log.info("RemoteMT5Watchdog: دستور اجرای مجدد صادر شد: %s", r.std_out.decode("utf-8", "replace").strip())

            # ۳. انتظار برای استارت و لاگین MT5 (حداکثر ۲۰ ثانیه)
            for attempt in range(1, 8):
                time.sleep(3)
                h = self.check_health()
                if h.get("ok"):
                    log.info("RemoteMT5Watchdog: اتصال با موفقیت احیا شد (تلاش %d) — تاخیر: %sms", attempt, h.get("latency_ms"))
                    self._consecutive_failures = 0
                    self._register_recovery()
                    return True, f"احیا موفق بود (تاخیر {h.get('latency_ms')} ms)"

            self._register_revive_failure()
            return False, "پروسه‌ها اجرا شدند اما پاسخ تایید اتصال پس از ۲۰ ثانیه دریافت نشد."
        except Exception as e:
            log.exception("RemoteMT5Watchdog: عملیات احیا با خطا مواجه شد")
            self._register_revive_failure()
            return False, f"خطای سیستمی در احیا: {e}"


def _ops_alert(text: str) -> None:
    """C4: کانال آلارم بحرانی watchdog — همان مسیر ops که بک‌آپ استفاده می‌کند.

    ایمپورت تنبل است تا watchdog در تست/بدون تلگرام هم بی‌طرف بماند.
    """
    from notifier.telegram import send_ops

    send_ops(text)


def load_watchdog_from_env() -> RemoteMT5Watchdog:
    """ساخت نمونه آماده نگهبان با مقادیر .env."""
    env_file = ROOT / ".env"
    token = ""
    win_pass = ""
    # F3: no literal here any more — .env values still win, the last-known
    # host/url live in core/hostcfg.py (and config.yaml bridge.url).
    win_host = hostcfg.win_host()
    win_user = "Administrator"
    bridge_url = hostcfg.bridge_url()

    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip()
                if k == "HERMES_BRIDGE_TOKEN":
                    token = v
                elif k in ("WIN_PASS", "HERMES_WIN_PASS"):
                    win_pass = v
                elif k in ("WIN_IP", "HERMES_WIN_IP"):
                    win_host = v
                elif k in ("WIN_USER", "HERMES_WIN_USER"):
                    win_user = v
                elif k in ("BRIDGE_URL", "HERMES_BRIDGE_URL"):
                    bridge_url = v

    return RemoteMT5Watchdog(
        bridge_url=bridge_url,
        bridge_token=token,
        win_host=win_host,
        win_user=win_user,
        win_pass=win_pass,
        # C4: وضعیت backoff روی دیسک، تا ری‌استارت دیمن آن را صفر نکند.
        state_file=WATCHDOG_STATE_FILE,
        alert_fn=_ops_alert,
    )
