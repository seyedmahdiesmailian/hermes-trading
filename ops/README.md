# ops/ — سرویس‌ها و کرون واقعی سیستم

این پوشه آینهٔ تنظیمات **واقعی و در حال اجرا** است که پروژه به آن وابسته است.
قبلاً فقط ۳ سرویس در repo بود ولی سیستم ۹ سرویس اجرا می‌کرد — باعث می‌شد ابزارها
«همه‌چیز سبز» بگویند در حالی که بخشی از زنجیره خارج از دید بود.
**راستی‌آزمایی آخر با نصب زنده: ۲۰۲۶-۱۲-۲۵** (FIX_BACKLOG F1/F2).

## systemd/ — یونیت‌های زنده (آینهٔ `~/.config/systemd/user/`)

| یونیت | ExecStart | نقش |
|---|---|---|
| `hermes-daemon.service` | `.venv/bin/python entry/hermes.py` | **تنها دیمن ترید** (ورود ۳۰۰s + خروج ۱۵s) |
| `hermes-dashboard.service` | `scripts/dashboard_bot.py` | پنل‌های ops در تلگرام (read-only) |
| `hermes-forwarder.service` | `forwarder/main.py` | فورواردر سیگنال تلگرام |
| `hermes-gateway.service` | CLI هرمس — `gateway run` | گیت‌وی پیام‌رسان هرمس |
| `hermes-webui.service` | CLI هرمس — `dashboard :9119` | داشبورد وب |
| `omniroute.service` | `omniroute serve` | روتر LLM |

هر ۶ تا الان **active/running** هستند
(`systemctl --user list-units 'hermes-*' 'omniroute*' --all`).

⚠️ **`hermes-command-bot.service`** (`scripts/command_bot.py`) هم در نصب زنده فعال
است ولی آینه‌اش در این پوشه **نیست** — از `~/.config/systemd/user/` کپی شود.
⚠️ در نصب زنده `hermes-dashboard` با `/usr/bin/python3` اجرا می‌شود و آینهٔ ops با
`.venv/bin/python` (drift — FIX_BACKLOG F5).

## systemd/dead/ — ۵ یونیت مرده (F1، ۲۰۲۶-۱۲-۲۵)

`hermes-position.service`، `hermes-signal.service`،
`hermes-telegram-listener.service`، `hermes-trading.service`،
`hermes-trading.timer` — فایل هدف‌شان (`position_daemon.py`, `signal_daemon.py`,
`telegram_signal_listener.py`, `scripts/hermes_cron.sh`) در ریپو وجود ندارد و
هیچ‌جا enable نشده‌اند. جزئیات: `systemd/dead/README.md`.

`systemd/retired/` نسخه‌های قدیمی‌تر (`hermes-position-v2.service`،
`hermes-signal-v2.service`، …) را نگه می‌دارد — آن‌ها هم مرده‌اند.

## cron/crontab.root.txt — کرون واقعی

`bridge_health_monitor.py` هر ۵د، `autopilot.sh` ساعتی، `autopilot_digest.py`
۰۲:۰۰، `weekly_report.py` جمعه‌ها، `offsite_backup.py` ۲۳:۴۵ UTC،
`git_sync.sh` هر ۱۵د.

⚠️ **چرخهٔ ترید در کرون نیست** — دیمن `hermes-daemon` انجامش می‌دهد.
`cron/crontab.backup.txt` نسخهٔ قدیمی‌تر است و `scripts/hermes_cron.sh` را صدا
می‌زند که دیگر وجود ندارد؛ مرجع فقط `crontab.root.txt` است.

دقت: مسیرها مطلق `/home/ai/hermes-trading` هستند (این ماشین). برای DR جای مسیر
را عوض کن.
