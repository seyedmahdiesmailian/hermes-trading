"""tests/test_ops_stage3.py — بدهی‌های ops/مانیتورینگ: C1، C3، C6، C7، C8، F9.

هر تست یک ادعای مشخص از docs/FIX_BACKLOG.md را روی فایل واقعی می‌سنجد؛
هیچ شبکه‌ای، هیچ سرویس systemd واقعی و هیچ فایل زنده‌ای در اینجا تغییر نمی‌کند.
"""
from __future__ import annotations

import importlib.util
import json
import stat
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
OPS = ROOT / "ops"
OPS_UNITS = OPS / "systemd"
INSTALLED_UNITS = Path.home() / ".config" / "systemd" / "user"


def _load(relpath: str, name: str):
    """ماژول اسکریپت را بدون آلوده‌کردن sys.path بارگذاری می‌کند."""
    spec = importlib.util.spec_from_file_location(name, ROOT / relpath)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def backup():
    return _load("scripts/offsite_backup.py", "_t_offsite_backup")


@pytest.fixture(scope="module")
def bhm():
    return _load("scripts/bridge_health_monitor.py", "_t_bridge_health_monitor")


@pytest.fixture(scope="module")
def gsw():
    return _load("scripts/git_sync_watch.py", "_t_git_sync_watch")


@pytest.fixture(scope="module")
def hb():
    return _load("scripts/heartbeat.py", "_t_heartbeat")


# ══════════════════════════════════════════════════════════════════════
# C1 — prune باندل‌ها، مقصد دوم محلی، ثبت last_backup_ok در state
# ══════════════════════════════════════════════════════════════════════


class TestC1BackupPruning:
    def test_prune_covers_tar_and_bundle(self, backup):
        """قبلاً فقط hermes_backup_*.tar.gz پاک می‌شد؛ باندل‌ها بی‌سقف رشد می‌کردند."""
        session = MagicMock()
        resp = MagicMock()
        resp.std_out = b"kept 14"
        session.run_ps.return_value = resp

        backup.prune(session)

        cmds = [c.args[0] for c in session.run_ps.call_args_list]
        assert len(cmds) == 2
        assert any("hermes_backup_*.tar.gz" in c for c in cmds)
        assert any("hermes_repo_*.bundle" in c for c in cmds)
        assert all(f"-Skip {backup.KEEP}" in c for c in cmds)

    def test_local_prune_keeps_newest_and_removes_rest(self, backup, tmp_path):
        for i in range(10):
            (tmp_path / f"hermes_backup_2026120{i}_000000.tar.gz").write_bytes(b"x")
            (tmp_path / f"hermes_repo_2026120{i}_000000.bundle").write_bytes(b"y")

        removed_tar = backup._prune_files(tmp_path, backup.TAR_PATTERN, 7)
        removed_bundle = backup._prune_files(tmp_path, backup.BUNDLE_PATTERN, 7)

        assert removed_tar == 3 and removed_bundle == 3
        tars = sorted(p.name for p in tmp_path.glob(backup.TAR_PATTERN))
        assert len(tars) == 7
        assert tars[0].startswith("hermes_backup_20261203")  # قدیمی‌ترها رفتند
        assert len(list(tmp_path.glob(backup.BUNDLE_PATTERN))) == 7

    def test_mirror_local_copies_both_files_with_safe_modes(self, backup, tmp_path, monkeypatch):
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        archive = src_dir / "hermes_backup_20261225_131100.tar.gz"
        bundle = src_dir / "hermes_repo_20261225_131100.bundle"
        archive.write_bytes(b"a" * 32)
        bundle.write_bytes(b"b" * 16)

        dest = tmp_path / "mirror"
        monkeypatch.setenv("HERMES_LOCAL_BACKUP_DIR", str(dest))

        result = backup.mirror_local(archive, bundle)

        assert Path(result) == dest
        assert (dest / archive.name).read_bytes() == b"a" * 32
        assert (dest / bundle.name).read_bytes() == b"b" * 16
        assert stat.S_IMODE((dest / archive.name).stat().st_mode) == 0o600
        assert stat.S_IMODE(dest.stat().st_mode) == 0o700

    def test_mirror_local_prunes_bundles_too(self, backup, tmp_path, monkeypatch):
        dest = tmp_path / "mirror"
        dest.mkdir()
        for i in range(backup.KEEP_LOCAL + 3):
            (dest / f"hermes_repo_2026010{i}_000000.bundle").write_bytes(b"y")
        src = tmp_path / "src"
        src.mkdir()
        archive = src / "hermes_backup_20261225_131100.tar.gz"
        bundle = src / "hermes_repo_20261225_131100.bundle"
        archive.write_bytes(b"a")
        bundle.write_bytes(b"b")

        monkeypatch.setenv("HERMES_LOCAL_BACKUP_DIR", str(dest))
        backup.mirror_local(archive, bundle)

        assert len(list(dest.glob(backup.BUNDLE_PATTERN))) == backup.KEEP_LOCAL

    def test_write_state_records_ok_and_keeps_last_success_ts(self, backup, tmp_path, monkeypatch):
        state_file = tmp_path / "backup_state.json"
        monkeypatch.setattr(backup, "STATE_FILE", state_file)

        first = backup.write_state(True, ts=1000.0)
        assert first["last_backup_ok"] is True
        assert first["last_backup_ts"] == 1000.0
        assert json.loads(state_file.read_text(encoding="utf-8"))["last_backup_ok"] is True

        failed = backup.write_state(False, "No route to host", ts=2000.0)
        assert failed["last_backup_ok"] is False          # آخرین تلاش شکست خورد
        assert failed["last_backup_ts"] == 1000.0         # ولی آخرین موفقیت پاک نشد
        assert failed["last_error"] == "No route to host"
        assert failed["last_attempt_ts"] == 2000.0

    def test_write_state_survives_unwritable_path(self, backup, tmp_path, monkeypatch):
        monkeypatch.setattr(backup, "STATE_FILE", tmp_path / "nope" / "deep" / "s.json")
        # نباید exception بدهد — ثبت وضعیت هرگز نباید بک‌آپ را بکشد
        assert backup.write_state(True, ts=1.0)["last_backup_ok"] is True


# ══════════════════════════════════════════════════════════════════════
# C3 — سخت‌سازی یونیت‌های systemd
# ══════════════════════════════════════════════════════════════════════


class TestC3UnitHardening:
    def _unit(self, name: str) -> str:
        return (OPS_UNITS / name).read_text(encoding="utf-8")

    def _directives(self, name: str) -> list[str]:
        """فقط خطوط مؤثر — کامنت‌ها توضیح تصمیم‌اند، نه کانفیگ."""
        return [l.strip() for l in self._unit(name).splitlines()
                if l.strip() and not l.strip().startswith("#")]

    def test_daemon_has_no_restart_burst_limit(self):
        directives = self._directives("hermes-daemon.service")
        assert not any(d.startswith("StartLimitBurst") for d in directives)
        assert "StartLimitIntervalSec=0" in directives
        assert "Restart=always" in directives

    def test_forwarder_restarts_always(self):
        directives = self._directives("hermes-forwarder.service")
        assert "Restart=always" in directives
        assert not any(d.startswith("Restart=on-failure") for d in directives)
        assert "StartLimitIntervalSec=0" in directives

    def test_webui_binding_decision_is_documented_not_silently_flipped(self):
        """بایندینگ 0.0.0.0 دسترسی LAN کاربر را می‌دهد؛ تصمیمش با کاربر است."""
        txt = self._unit("hermes-webui.service")
        assert "--host 0.0.0.0 --port 9119" in txt
        assert "127.0.0.1" in txt          # جایگزین مستند شده
        assert "LAN" in txt or "dashboard-auth" in txt

    @pytest.mark.parametrize("name", [
        "hermes-daemon.service",
        "hermes-forwarder.service",
        "hermes-webui.service",
    ])
    def test_repo_copy_matches_installed_unit(self, name):
        installed = INSTALLED_UNITS / name
        if not installed.exists():
            pytest.skip(f"{installed} نصب نیست")
        assert installed.read_text(encoding="utf-8") == self._unit(name)


# ══════════════════════════════════════════════════════════════════════
# C6 — زمان‌بندی scripts/system_health.py
# ══════════════════════════════════════════════════════════════════════


class TestC6HealthTimer:
    def test_service_runs_system_health_with_venv_python(self):
        txt = (OPS_UNITS / "hermes-health.service").read_text(encoding="utf-8")
        assert "scripts/system_health.py" in txt
        assert "/home/ai/hermes-trading/.venv/bin/python" in txt
        assert "Type=oneshot" in txt

    def test_timer_is_hourly_and_persistent(self):
        txt = (OPS_UNITS / "hermes-health.timer").read_text(encoding="utf-8")
        assert "OnCalendar=hourly" in txt
        assert "Persistent=true" in txt
        assert "Unit=hermes-health.service" in txt

    def test_units_installed_in_user_dir(self):
        for name in ("hermes-health.service", "hermes-health.timer"):
            assert (INSTALLED_UNITS / name).read_text(encoding="utf-8") == \
                (OPS_UNITS / name).read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════
# C7 — چرخش لاگ + سقف ژورنال
# ══════════════════════════════════════════════════════════════════════


class TestC7Logrotate:
    def test_config_rotates_repo_logs_with_copytruncate(self):
        txt = (OPS / "logrotate" / "hermes-trading").read_text(encoding="utf-8")
        assert "/home/ai/hermes-trading/logs/*.log" in txt
        assert "copytruncate" in txt          # پروسه‌ها fd را باز نگه می‌دارند
        assert "rotate 14" in txt
        assert "compress" in txt
        assert "maxsize" in txt

    def test_installed_copy_is_identical(self):
        installed = Path.home() / ".config" / "logrotate" / "hermes-trading.conf"
        assert installed.read_text(encoding="utf-8") == \
            (OPS / "logrotate" / "hermes-trading").read_text(encoding="utf-8")

    def test_logrotate_timer_units_exist(self):
        svc = (OPS_UNITS / "hermes-logrotate.service").read_text(encoding="utf-8")
        tmr = (OPS_UNITS / "hermes-logrotate.timer").read_text(encoding="utf-8")
        assert "/usr/sbin/logrotate" in svc
        assert "--state" in svc
        assert "OnCalendar=*-*-* 04:00:00" in tmr
        assert "Unit=hermes-logrotate.service" in tmr

    def test_journald_dropin_prepared_for_sudo_install(self):
        txt = (OPS / "journald" / "hermes.conf").read_text(encoding="utf-8")
        assert "[Journal]" in txt
        assert "SystemMaxUse=" in txt


# ══════════════════════════════════════════════════════════════════════
# C8 — شمارش صادقانه‌ی خطای ارسال + نگهبان git_sync
# ══════════════════════════════════════════════════════════════════════


class TestC8AlertSendAccounting:
    def test_send_failure_returns_false_and_is_recorded(self, bhm, monkeypatch):
        monkeypatch.setenv("AUTOPILOT_REPORT_BOT_TOKEN", "tok")
        monkeypatch.setenv("AUTOPILOT_REPORT_CHAT_ID", "123")
        bhm._SEND_RESULTS.clear()

        def boom(*a, **kw):
            raise OSError("network unreachable")

        monkeypatch.setattr(bhm.urllib.request, "urlopen", boom)
        assert bhm.send_telegram("سلام") is False
        assert bhm._SEND_RESULTS == [(False, "network unreachable")]

    def test_send_without_token_is_recorded_as_failure(self, bhm, monkeypatch):
        monkeypatch.setenv("AUTOPILOT_REPORT_BOT_TOKEN", "")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
        bhm._SEND_RESULTS.clear()
        assert bhm.send_telegram("x") is False
        assert bhm._SEND_RESULTS == [(False, "no token")]

    def test_drain_accumulates_counters_into_state(self, bhm):
        bhm._SEND_RESULTS.clear()
        bhm._SEND_RESULTS.extend([(True, ""), (False, "boom"), (False, "timeout")])
        state = {"alerts_failed": 4, "alerts_sent": 1}

        bhm._drain_send_results(state)

        assert state["alerts_failed"] == 6
        assert state["alerts_sent"] == 2
        assert state["last_send_ok"] is False
        assert state["last_send_error"] == "timeout"
        assert "last_send_failed_at" in state
        assert bhm._SEND_RESULTS == []

    def test_healthy_tick_keeps_send_counters_and_daemon_dedup(self, bhm, tmp_path, monkeypatch):
        """قبلاً شاخه‌ی healthy کل state را با یک dict تازه جایگزین می‌کرد."""
        state_file = tmp_path / "bridge_health_state.json"
        state_file.write_text(json.dumps({
            "fails": 5, "alerted": True, "alerts_failed": 7,
            "daemon_alerted_at": 111.0,
        }), encoding="utf-8")
        monkeypatch.setattr(bhm, "STATE_FILE", state_file)
        monkeypatch.setattr(bhm, "LOG_FILE", tmp_path / "bridge_health.log")
        monkeypatch.setattr(bhm, "fetch", lambda url, timeout=5: (True, '{"ok": true}'))
        monkeypatch.setattr(bhm, "_daemon_check", lambda: "")
        monkeypatch.setattr(bhm, "send_telegram", lambda text: True)

        assert bhm.main() == 0

        saved = json.loads(state_file.read_text(encoding="utf-8"))
        assert saved["fails"] == 0 and saved["alerted"] is False
        assert saved["alerts_failed"] == 7
        assert saved["daemon_alerted_at"] == 111.0


class TestC8GitSyncWatch:
    def _setup(self, gsw, tmp_path, monkeypatch, log_lines, head):
        log = tmp_path / "git_sync.log"
        log.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
        monkeypatch.setattr(gsw, "LOG_FILE", log)
        monkeypatch.setattr(gsw, "STATE_FILE", tmp_path / "watch_state.json")
        monkeypatch.setattr(gsw, "head_sha", lambda: head)
        monkeypatch.setattr(gsw, "cron_entry_present", lambda: True)
        return log

    def test_synced_repo_is_ok(self, gsw, tmp_path, monkeypatch):
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._setup(gsw, tmp_path, monkeypatch, [
            f"{now} push rc=0 branch=arena/x abcdef1234 ahead=1 gate=\"\"",
        ], head="abcdef1234" + "0" * 30)

        verdict = gsw.check()
        assert verdict["ok"] is True
        assert verdict["problems"] == []
        assert verdict["last_pushed_sha"] == "abcdef1234"

    def test_unpushed_head_plus_silent_log_is_a_problem(self, gsw, tmp_path, monkeypatch):
        """همان الگوی واقعی: HEAD جلوتر، لاگ ۶ هفته ساکت."""
        self._setup(gsw, tmp_path, monkeypatch, [
            "2026-11-11T09:40:50Z push rc=0 branch=arena/x aaaaaaa ahead=1 gate=\"\"",
        ], head="bbbbbbb" + "0" * 33)

        verdict = gsw.check()
        assert verdict["ok"] is False
        assert any("push نشده" in p for p in verdict["problems"])

    def test_recent_failed_push_is_a_problem(self, gsw, tmp_path, monkeypatch):
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._setup(gsw, tmp_path, monkeypatch, [
            f"{now} push rc=128 branch=arena/x abcdef1234 ahead=1 gate=\"\"",
        ], head="abcdef1234" + "0" * 30)

        verdict = gsw.check()
        assert verdict["ok"] is False
        assert any("rc=128" in p for p in verdict["problems"])

    def test_missing_cron_entry_is_a_problem(self, gsw, tmp_path, monkeypatch):
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._setup(gsw, tmp_path, monkeypatch, [
            f"{now} push rc=0 branch=arena/x abcdef1234 ahead=1 gate=\"\"",
        ], head="abcdef1234" + "0" * 30)
        monkeypatch.setattr(gsw, "cron_entry_present", lambda: False)

        verdict = gsw.check()
        assert verdict["ok"] is False
        assert any("crontab" in p for p in verdict["problems"])

    def test_repeated_problems_are_collapsed(self, gsw, tmp_path, monkeypatch):
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._setup(gsw, tmp_path, monkeypatch, [
            f"{now} b45 gate rc=2 (verifier broken?) — fail-open push",
            f"{now} b45 gate rc=2 (verifier broken?) — fail-open push",
            f"{now} b45 gate rc=2 (verifier broken?) — fail-open push",
            f"{now} push rc=0 branch=arena/x abcdef1234 ahead=1 gate=\"\"",
        ], head="abcdef1234" + "0" * 30)

        verdict = gsw.check()
        assert len(verdict["problems"]) == 1
        assert "×3" in verdict["problems"][0]

    def test_alert_is_deduped(self, gsw, tmp_path, monkeypatch):
        monkeypatch.setattr(gsw, "STATE_FILE", tmp_path / "watch_state.json")
        sent = []
        verdict = {"ok": False, "problems": ["یک مشکل"]}
        assert gsw.alert_if_needed(verdict, send=lambda m: sent.append(m) or True) is True
        assert gsw.alert_if_needed(verdict, send=lambda m: sent.append(m) or True) is False
        assert len(sent) == 1

    def test_head_sha_reads_git_files_without_running_git(self, gsw, tmp_path, monkeypatch):
        git_dir = tmp_path / ".git"
        (git_dir / "refs" / "heads" / "arena").mkdir(parents=True)
        (git_dir / "HEAD").write_text("ref: refs/heads/arena/x\n", encoding="utf-8")
        (git_dir / "refs" / "heads" / "arena" / "x").write_text("cafe1234" * 5 + "\n",
                                                                encoding="utf-8")
        monkeypatch.setattr(gsw, "BASE", tmp_path)
        assert gsw.head_sha() == "cafe1234" * 5


# ══════════════════════════════════════════════════════════════════════
# F9 — ضربان مرکزی
# ══════════════════════════════════════════════════════════════════════


class TestF9HeartbeatUnits:
    def test_service_and_timer_every_5_minutes(self):
        svc = (OPS_UNITS / "hermes-heartbeat.service").read_text(encoding="utf-8")
        tmr = (OPS_UNITS / "hermes-heartbeat.timer").read_text(encoding="utf-8")
        assert "scripts/heartbeat.py" in svc
        assert "OnCalendar=*:0/5" in tmr
        assert "Persistent=true" in tmr
        assert "Unit=hermes-heartbeat.service" in tmr

    def test_units_installed_in_user_dir(self):
        for name in ("hermes-heartbeat.service", "hermes-heartbeat.timer"):
            assert (INSTALLED_UNITS / name).exists()
            assert (INSTALLED_UNITS / name).read_text(encoding="utf-8") == \
                (OPS_UNITS / name).read_text(encoding="utf-8")


class TestF9HeartbeatLogic:
    def test_alert_only_after_more_than_two_consecutive_bad(self, hb):
        state = {"consecutive": {}, "alerted": {}}
        now = 10_000.0
        signals = {"bridge": False, "daemon": True}

        state, alerts, _ = hb.evaluate(signals, state, now)
        assert alerts == []                        # بررسی ۱
        state, alerts, _ = hb.evaluate(signals, state, now + 300)
        assert alerts == []                        # بررسی ۲
        state, alerts, _ = hb.evaluate(signals, state, now + 600)
        assert alerts == ["bridge"]                # بررسی ۳ = «بیش از ۲»
        assert state["consecutive"]["bridge"] == 3

    def test_no_alert_spam_while_still_bad(self, hb):
        state = {"consecutive": {}, "alerted": {}}
        now = 10_000.0
        signals = {"bridge": False}
        for i in range(3):
            state, alerts, _ = hb.evaluate(signals, state, now + i * 300)
        assert alerts == ["bridge"]

        state, alerts, _ = hb.evaluate(signals, state, now + 4 * 300)
        assert alerts == []                        # dedup

        state, alerts, _ = hb.evaluate(signals, state, now + 3 * 300 + hb.REALERT_EVERY_S)
        assert alerts == ["bridge"]                # یادآوری بعد از ۶ ساعت

    def test_recovery_clears_and_reports(self, hb):
        state = {"consecutive": {}, "alerted": {}}
        now = 10_000.0
        for i in range(3):
            state, _, _ = hb.evaluate({"bridge": False}, state, now + i * 300)
        assert "bridge" in state["alerted"]

        state, alerts, recoveries = hb.evaluate({"bridge": True}, state, now + 1000)
        assert alerts == []
        assert recoveries == ["bridge"]
        assert state["alerted"] == {}
        assert state["consecutive"]["bridge"] == 0

    def test_snapshot_has_required_keys_and_ages(self, hb, tmp_path, monkeypatch):
        monkeypatch.setattr(hb, "BACKUP_STATE_FILE", tmp_path / "backup_state.json")
        monkeypatch.setattr(hb, "HEARTBEAT_FILE", tmp_path / "heartbeat.json")
        monkeypatch.setattr(hb, "STATE_FILE", tmp_path / "heartbeat_state.json")
        (tmp_path / "backup_state.json").write_text(json.dumps({
            "last_backup_ts": 1000.0, "last_backup_ok": True,
        }), encoding="utf-8")
        monkeypatch.setattr(hb, "probe_bridge", lambda *a, **k: True)
        monkeypatch.setattr(hb, "probe_daemon", lambda: (True, "active"))
        monkeypatch.setattr(hb, "probe_journal_age", lambda *a, **k: 12)

        snap = hb.collect(now=1000.0 + 3600)

        for key in ("ts", "bridge_ok", "daemon_active", "last_backup_ts",
                    "last_backup_ok", "journal_age_s"):
            assert key in snap
        assert snap["bridge_ok"] is True
        assert snap["daemon_active"] is True
        assert snap["last_backup_ts"] == 1000.0
        assert snap["last_backup_ok"] is True
        assert snap["journal_age_s"] == 12
        assert snap["backup_age_s"] == 3600
        assert snap["ok"] is True

    def test_failed_backup_marks_backup_signal_bad(self, hb, tmp_path, monkeypatch):
        monkeypatch.setattr(hb, "BACKUP_STATE_FILE", tmp_path / "backup_state.json")
        monkeypatch.setattr(hb, "STATE_FILE", tmp_path / "heartbeat_state.json")
        (tmp_path / "backup_state.json").write_text(json.dumps({
            "last_backup_ts": 5000.0, "last_backup_ok": False, "last_error": "No route to host",
        }), encoding="utf-8")
        monkeypatch.setattr(hb, "probe_bridge", lambda *a, **k: True)
        monkeypatch.setattr(hb, "probe_daemon", lambda: (True, "active"))
        monkeypatch.setattr(hb, "probe_journal_age", lambda *a, **k: 5)

        snap = hb.collect(now=6000.0)
        assert snap["signals"]["backup"] is False
        assert snap["ok"] is False

    def test_stale_backup_marks_backup_signal_bad(self, hb, tmp_path, monkeypatch):
        monkeypatch.setattr(hb, "BACKUP_STATE_FILE", tmp_path / "backup_state.json")
        monkeypatch.setattr(hb, "STATE_FILE", tmp_path / "heartbeat_state.json")
        (tmp_path / "backup_state.json").write_text(json.dumps({
            "last_backup_ts": 1000.0, "last_backup_ok": True,
        }), encoding="utf-8")
        monkeypatch.setattr(hb, "probe_bridge", lambda *a, **k: True)
        monkeypatch.setattr(hb, "probe_daemon", lambda: (True, "active"))
        monkeypatch.setattr(hb, "probe_journal_age", lambda *a, **k: 5)

        snap = hb.collect(now=1000.0 + hb.MAX_BACKUP_AGE_S + 1)
        assert snap["signals"]["backup"] is False

    def test_stale_journal_marks_journal_signal_bad(self, hb, tmp_path, monkeypatch):
        monkeypatch.setattr(hb, "BACKUP_STATE_FILE", tmp_path / "missing.json")
        monkeypatch.setattr(hb, "STATE_FILE", tmp_path / "heartbeat_state.json")
        monkeypatch.setattr(hb, "probe_bridge", lambda *a, **k: True)
        monkeypatch.setattr(hb, "probe_daemon", lambda: (True, "active"))
        monkeypatch.setattr(hb, "probe_journal_age", lambda *a, **k: hb.MAX_JOURNAL_AGE_S + 1)

        snap = hb.collect(now=1000.0)
        assert snap["signals"]["journal"] is False

    def test_run_writes_heartbeat_json_and_alerts_on_third_bad_tick(self, hb, tmp_path, monkeypatch):
        hb_file = tmp_path / "heartbeat.json"
        monkeypatch.setattr(hb, "HEARTBEAT_FILE", hb_file)
        monkeypatch.setattr(hb, "STATE_FILE", tmp_path / "heartbeat_state.json")
        monkeypatch.setattr(hb, "BACKUP_STATE_FILE", tmp_path / "missing.json")
        monkeypatch.setattr(hb, "_env_loader", lambda: None)
        monkeypatch.setattr(hb, "probe_bridge", lambda *a, **k: False)
        monkeypatch.setattr(hb, "probe_daemon", lambda: (True, "active"))
        monkeypatch.setattr(hb, "probe_journal_age", lambda *a, **k: 3)

        sent: list[str] = []
        send = lambda msg: sent.append(msg) or True  # noqa: E731

        snap1 = hb.run(send=send, now=10_000.0)
        assert sent == []
        assert hb_file.exists()
        written = json.loads(hb_file.read_text(encoding="utf-8"))
        for key in ("ts", "bridge_ok", "daemon_active", "last_backup_ts",
                    "last_backup_ok", "journal_age_s"):
            assert key in written
        assert written["bridge_ok"] is False
        assert snap1["consecutive"]["bridge"] == 1

        hb.run(send=send, now=10_300.0)
        assert sent == []

        hb.run(send=send, now=10_600.0)
        assert len(sent) == 1
        assert "بریج MT5" in sent[0]
        assert "3" in sent[0]

    def test_run_recovers_and_sends_recovery_message(self, hb, tmp_path, monkeypatch):
        monkeypatch.setattr(hb, "HEARTBEAT_FILE", tmp_path / "heartbeat.json")
        monkeypatch.setattr(hb, "STATE_FILE", tmp_path / "heartbeat_state.json")
        monkeypatch.setattr(hb, "BACKUP_STATE_FILE", tmp_path / "missing.json")
        monkeypatch.setattr(hb, "_env_loader", lambda: None)
        monkeypatch.setattr(hb, "probe_daemon", lambda: (True, "active"))
        monkeypatch.setattr(hb, "probe_journal_age", lambda *a, **k: 3)

        bridge_ok = {"value": False}
        monkeypatch.setattr(hb, "probe_bridge", lambda *a, **k: bridge_ok["value"])
        sent: list[str] = []
        send = lambda msg: sent.append(msg) or True  # noqa: E731

        for i in range(3):
            hb.run(send=send, now=10_000.0 + i * 300)
        assert len(sent) == 1

        bridge_ok["value"] = True
        snap = hb.run(send=send, now=12_000.0)
        assert len(sent) == 2
        assert "بازیابی" in sent[1]
        assert snap["ok"] is True

    def test_alert_send_failure_does_not_crash_heartbeat(self, hb, tmp_path, monkeypatch):
        monkeypatch.setattr(hb, "HEARTBEAT_FILE", tmp_path / "heartbeat.json")
        monkeypatch.setattr(hb, "STATE_FILE", tmp_path / "heartbeat_state.json")
        monkeypatch.setattr(hb, "BACKUP_STATE_FILE", tmp_path / "missing.json")
        monkeypatch.setattr(hb, "_env_loader", lambda: None)
        monkeypatch.setattr(hb, "probe_daemon", lambda: (True, "active"))
        monkeypatch.setattr(hb, "probe_journal_age", lambda *a, **k: 3)
        monkeypatch.setattr(hb, "probe_bridge", lambda *a, **k: False)

        def boom(_msg):
            raise RuntimeError("telegram down")

        for i in range(3):
            snap = hb.run(send=boom, now=10_000.0 + i * 300)
        assert snap["bridge_ok"] is False          # نوشتن heartbeat ادامه داشت
        state = json.loads((tmp_path / "heartbeat_state.json").read_text(encoding="utf-8"))
        assert state["last_alert_send_ok"] is False

    def test_daemon_probe_parses_systemctl_output(self, hb, monkeypatch):
        def fake_run(cmd, **kw):
            assert cmd[:3] == ["systemctl", "--user", "is-active"]
            r = types.SimpleNamespace(stdout="active\n", stderr="", returncode=0)
            return r

        monkeypatch.setattr(hb.subprocess, "run", fake_run)
        assert hb.probe_daemon() == (True, "active")

    def test_probe_failures_are_signals_not_exceptions(self, hb, monkeypatch):
        def boom(*a, **kw):
            raise OSError("no systemd")

        monkeypatch.setattr(hb.subprocess, "run", boom)
        ok, state = hb.probe_daemon()
        assert ok is False
        assert state.startswith("probe-error")
