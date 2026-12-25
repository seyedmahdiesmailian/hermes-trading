# ops/systemd/dead/ — یونیت‌های مرده (آرشیو، فعال نکنید)

این ۵ یونیت از مسیر مرجع `ops/systemd/` به اینجا منتقل شدند (F1 در `docs/FIX_BACKLOG.md`،
۲۵ دسامبر ۲۰۲۶) چون **فایل هدف‌شان در ریپو وجود ندارد** — اجرای آن‌ها بلافاصله
`203/EXEC` می‌دهد:

| یونیت | هدف اعلام‌شده | وضعیت واقعی |
|---|---|---|
| `hermes-position.service` | `position_daemon.py` | فایل نیست؛ کارش در `hermes-daemon.service` (`entry/hermes.py`) ادغام شد |
| `hermes-signal.service` | `signal_daemon.py` | فایل نیست؛ `adapters/signals.py` داخل همان دیمن |
| `hermes-telegram-listener.service` | `telegram_signal_listener.py` | فایل نیست؛ فورواردر سیگنال `hermes-forwarder.service` است |
| `hermes-trading.service` | `scripts/hermes_cron.sh` | فایل نیست؛ چرخهٔ ترید فقط `hermes-daemon.service` است |
| `hermes-trading.timer` | `hermes-trading.service` (هر ۱۵ دقیقه) | تایمر مرده؛ زمان‌بندی‌های واقعی = `ops/cron/crontab.root.txt` |

اینها **هیچ‌جا enable نشده‌اند**: `~/.config/systemd/user/` و
`default.target.wants/` هیچ‌کدام از این ۵ نام را ندارند (تأیید‌شده ۲۰۲۶-۱۲-۲۵).

پوشهٔ `../retired/` نسخه‌های قدیمی‌تر همین ایده‌ها را دارد
(`hermes-position-v2.service`, `hermes-signal-v2.service`, ...) — آن‌ها هم مرده‌اند.

⚠️ `setup.sh` خطوط ۴۲–۵۰ هنوز `ops/systemd/hermes-position.service` و
`hermes-signal.service` را کپی و enable می‌کند؛ آن اسکریپت باید به
`hermes-daemon` + `hermes-dashboard` + `hermes-command-bot` به‌روز شود.
