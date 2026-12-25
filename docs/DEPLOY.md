# Hermes Trading — معماری و راه‌اندازی از صفر (Disaster Recovery Playbook)

> اگر این سرور کامل از بین برود، با همین فایل + ریپوی گیت‌هاب + بکاپ ویندوز،
> سیستم روی هر سرور لینوکسی تازه در ~۳۰ دقیقه بالا می‌آید.
> **آخرین راستی‌آزمایی با نصب واقعی: ۲۰۲۶-۱۲-۲۵** (FIX_BACKLOG F2).

## نقشهٔ کل سیستم (۲ ماشین)

```
┌──────────────────────────────┐    HTTP :5050 (Bearer)   ┌──────────────────────────┐
│  لینوکس 192.169.22.103       │ ───────────────────────▶ │  ویندوز 192.169.22.102   │
│  مغز: تحلیل/تصمیم/مدیریت     │                          │  فقط بازوی اجرا:          │
│  /home/ai/hermes-trading     │                          │  MT5 Terminal             │
│                              │                          │  C:\Temp\bridge.py        │
│  ۱. hermes-daemon (systemd)  │                          │  (پورت ۵۰۵۰، waitress)    │
│     = تنها دیمن ترید         │                          └──────────────────────────┘
│     entry/hermes.py          │
│  ۲. سرویس‌های کمکی (systemd)  │
│  ۳. کرون: health/بکاپ/سینک    │
└──────────────┬───────────────┘
               │ HTTPS
        github.com/seyedmahdiesmailian/hermes-trading (خصوصی)
        + بکاپ روزانه: hermes_backup_*.tar.gz + repo.bundle
```

**آدرس‌ها:** مرجع، `config.yaml` (`bridge.url`) و `.env` (`HERMES_WIN_IP`/`HERMES_BRIDGE_URL`)
هستند؛ آن‌ها را از آن دو فایل بخوان نه از این سند (IP ویندوز در S0-1/F3 استاتیک شد).

**دو پروژهٔ جدا (قاطی نشوند):**
1. **دیمن ترید** — `entry/hermes.py`: یک پروسه با دو تایمر؛ ورود هر
   `loop.entry_interval_s` (۳۰۰s) و خروج هر `loop.exit_interval_s` (۱۵s).
2. **سیگنال تلگرام** — `adapters/signals.py` (صف سیگنال، داخل همان دیمن) +
   `forwarder/main.py` (فورواردر، سرویس `hermes-forwarder`).

## اجزای ریپو (واقعی)

| مسیر | نقش |
|---|---|
| `entry/hermes.py` | **تنها دیمن ترید**: بریج → کندل/تیک/اکانت/پوزیشن → سیگنال → موتور → گیت‌ها → سفارش؛ و مدیریت خروج (BE/trail/TP/time-exit) |
| `entry/backtest.py` | بک‌تست (⚠️ با زنده یکسان نیست — FIX_BACKLOG B1) |
| `core/` | دامنهٔ خالص و بی‌I/O: `entities.py`, `params.py`, `gates.py`, `engine.py`, `exits.py`, `db.py`, `smc.py`, `news.py`, `learning.py`, `net_dns.py` |
| `adapters/` | `mt5.py` (کلاینت HTTP بریج)، `signals.py`، `notify.py` (تلگرام + DoH)، `watchdog.py` |
| `notifier/` | `telegram.py` (shim روی `adapters/notify`)، `dashboards.py` (پنل‌های ops) |
| `forwarder/` | فورواردر سیگنال تلگرام (پروژهٔ جدا؛ `main.py`) |
| `scripts/bridge_health_monitor.py` | هر ۵ دقیقه: بریج + سلامت دیمن‌ها → تلگرام |
| `scripts/offsite_backup.py` | بکاپ روزانهٔ کامل به ویندوز |
| `scripts/git_sync.sh` | سینک خودکار شاخهٔ جاری به گیت‌هاب (هرگز master را حدس نمی‌زند) |
| `scripts/autopilot.sh` + `autopilot_digest.py` | بهبود شبانهٔ خودکار (read-only، بدون ترید) |
| `scripts/weekly_report.py` | گزارش هفتگی |
| `scripts/dashboard_bot.py` · `scripts/command_bot.py` | ربات‌های تلگرام ops/فرمان |
| `scripts/system_health.py` | چک سلامت (دستی؛ هنوز زمان‌بندی نشده — FIX_BACKLOG C6) |
| `ops/systemd/` | یونیت‌های مرجع (مرده‌ها در `ops/systemd/dead/`) |
| `ops/cron/crontab.root.txt` | کرون‌تب واقعی (نسخهٔ مرجع) |
| `tests/` | ۱۳۳ تست hermetic — `.venv/bin/python -m pytest tests/ -q` |
| `data/` | state زنده در بکاپ است نه گیت؛ سیاست کامل: `data/README.md` |
| `archive/` | کد قدیمی V1 — فقط مرجع تاریخی، تلهٔ grep (FIX_BACKLOG B9) |

⚠️ **فایل‌هایی که در این سند قبلاً بود و دیگر وجود ندارند** (حذف‌شده در بازنویسی
معماری به «یک پروسه»): `position_daemon.py`, `signal_daemon.py`, `hermes_runtime.py`,
`engines/`, `bridge_client.py`, `scripts/hermes_cron.sh`, `scripts/verify_chain.py`,
`scripts/_deploy_bridge.py`, `scripts/_check_bridge.py`, `database/`.

## ریکاوری روی سرور تازه — مرحله‌به‌مرحله

### ۰. پیش‌نیاز
Ubuntu/Debian با python3.11+. اگر بکاپ ویندوز در دسترس است آن را بردار:
`C:\HermesBackups\hermes_backup_YYYYMMDD_HHMMSS.tar.gz`

### ۱. کد از گیت‌هاب
```bash
git clone https://github.com/seyedmahdiesmailian/hermes-trading.git /home/ai/hermes-trading
cd /home/ai/hermes-trading
```
(اگر گیت‌هاب هم در دسترس نبود: فایل `hermes_repo_*.bundle` کنار همان بکاپ در
`C:\HermesBackups` است — `git clone hermes_repo_*.bundle /home/ai/hermes-trading`)

### ۲. وابستگی‌ها
وابستگی‌ها داخل محیط مجازی نصب می‌شوند تا با PEP 668 و پکیج‌های سیستم تداخل نکنند:
```bash
sudo apt install -y python3-venv
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```
برای خود Bridge روی ویندوز:
```powershell
py -m pip install -r requirements-windows.txt
```

### ۳. رازها (فقط از بکاپ — در گیت‌هاب نیستند!)
آرشیو بکاپ ریشه‌اش `./data` و `./.env` است:
```bash
mkdir -p /tmp/restored && tar -xzf hermes_backup_*.tar.gz -C /tmp/restored
cp /tmp/restored/.env .env
cp -a /tmp/restored/data/* data/
printf '%s' '<توکن گیت‌هاب>' > .git_token && chmod 600 .git_token
```
کلیدهای `.env`: `TELEGRAM_BOT_TOKEN` (ربات ترید/سیگنال)، `TELEGRAM_CHAT_ID`،
`TELEGRAM_SIGNAL_GROUP`، `AUTOPILOT_REPORT_BOT_TOKEN` + `AUTOPILOT_REPORT_CHAT_ID`
(ربات سوم = گزارش‌های سیستم: autopilot، سلامت، بکاپ، واتچ‌داگ — b37)،
`HERMES_BRIDGE_TOKEN`، `HERMES_WIN_IP`/`HERMES_BRIDGE_URL`، `WIN_USER`/`WIN_PASS`،
`HERMES_LAN_IP`، `GIT_TOKEN_FILE`.

⚠️ **`dry_run` از `config.yaml` خوانده می‌شود** (`core/params.py`) — `HERMES_DRY_RUN`
در `.env.example` هست ولی هیچ کدی آن را نمی‌خواند. برای شروع `dry_run: true` بگذار،
بعد از تأیید `false`.

**قاعدهٔ مسیریابی تلگرام (b37):** رویداد ترید (باز/بسته/سیگنال/بایز) → ربات ترید؛
وضعیت سیستم (خطای دایمون، بریج، kill-switch، بکاپ، گزارش autopilot) → ربات سوم.
`send_ops()` در `notifier/telegram.py` تنها نقطهٔ این تفکیک است.

### ۴. سرویس‌ها و کرون
**تنها سرویس ترید `hermes-daemon` است.** کپی از نسخهٔ مرجع:
```bash
mkdir -p ~/.config/systemd/user
cp ops/systemd/hermes-daemon.service \
   ops/systemd/hermes-dashboard.service \
   ops/systemd/hermes-forwarder.service \
   ops/systemd/hermes-webui.service \
   ops/systemd/hermes-gateway.service \
   ops/systemd/omniroute.service ~/.config/systemd/user/
# hermes-command-bot.service در نصب زنده هست ولی آینه‌اش در ops/systemd/ نیست:
# از ~/.config/systemd/user/hermes-command-bot.service خود ماشین کپی کن
systemctl --user daemon-reload
systemctl --user enable --now hermes-daemon hermes-dashboard hermes-command-bot \
  hermes-forwarder hermes-webui hermes-gateway omniroute
crontab ops/cron/crontab.root.txt
loginctl enable-linger $USER   # سرویس‌ها بدون لاگین هم زنده بمانند
```
⚠️ `hermes-position`، `hermes-signal`، `hermes-telegram-listener` و
`hermes-trading(.service/.timer)` **مرده‌اند** (فایل هدف ندارند) و به
`ops/systemd/dead/` منتقل شده‌اند — enable نکنید. `setup.sh` هنوز نام‌های قدیمی را
دارد (FIX_BACKLOG F1).

### ۵. بریج ویندوز (اگر VM ویندوز هم رفته)
روی ویندوز: MT5 را نصب و لاگین کن (اکانت دمو/ریل بروکر) و `HERMES_BRIDGE_TOKEN`
را به‌عنوان متغیر محیطی **System** ست کن (هم‌مقدار با `.env` لینوکس — بدون آن
بریج اصلاً بالا نمی‌آید). بریج روی `:5050` با waitress سرو می‌شود؛ همهٔ endpoint ها
جز `/health` توکن Bearer می‌خواهند.

⚠️ **سورس بریج دیگر در ریپو ترک نمی‌شود** (`scripts/mt5_http_server_v2.py` و
`scripts/_deploy_bridge.py` وجود ندارند؛ تنها نسخهٔ تاریخی:
`archive/v1_legacy/legacy_v1/windows_bridge/bridge.py`). پس فایل زندهٔ
`C:\Temp\bridge.py` را **خودت باید در بکاپ نگه داری** — قبل از هر تغییر یک کپی در
`C:\HermesBackups` بگذار. تست اتصال از لینوکس:
```bash
.venv/bin/python scripts/bridge_health_monitor.py   # یا: curl -H "Authorization: Bearer $HERMES_BRIDGE_TOKEN" http://$HERMES_WIN_IP:5050/health
```

### ۶. آزمون سلامت
```bash
.venv/bin/python -m pytest tests/ -q                # ۱۳۳ تست
.venv/bin/python scripts/system_health.py           # بریج/state/سرویس‌ها
systemctl --user list-units 'hermes-*' 'omniroute*' --all   # باید active باشند
journalctl --user -u hermes-daemon -n 50 --no-pager  # تیک‌های دیمن
```

## گیت‌های ایمنی (چرا سیستم خودکار بی‌خطر است)
- **fail-closed:** خطا در هر گیت (زون/بایاس/بلوک‌وتو/کول‌داون/پوزیشن‌ها) = ترید ممنوع
- **قفل خبر:** ۳۰ دقیقه قبل/بعد رویدادهای مهم USD ترید نمی‌خورد
- **ساعت بازار:** خارج از سشن XAUUSD (Sun 23:00 → Fri 22:00 UTC) ورود ندارد
- **DRY_RUN:** با `dry_run: true` در `config.yaml` همه‌چیز شبیه‌سازی است
- **کپ ریسک:** حجم/تعداد پوزیشن/min-RR در `config.yaml` → `core/gates.py` (پیش‌فرض‌ها در `core/params.py`)
- هیچ تأیید انسانی/دستی در هیچ مسیری وجود ندارد — سیستم ۱۰۰٪ خودکار است

## بکاپ‌ها
- **گیت‌هاب (روزانه خودکار):** کد + تاریخچه + تست (بدون راز، بدون state)
- **ویندوز `C:\HermesBackups` (هر شب 23:45 UTC):** tar.gz کامل شامل `data/`،
  `.env`، `.git_token` + `repo.bundle` (کل تاریخچهٔ git)
- نگه‌دارنده: ۱۴ نسخهٔ اخیر
- ⚠️ بک‌آپ آفشور از ۲۰۲۶-۱۲-۲۳ تا ۲۵ شکست خورده — FIX_BACKLOG C1

## کجا چه چیزی است (خلاصهٔ مکان‌ها)
| مکان | محتوا |
|---|---|
| لینوکس `/home/ai/hermes-trading` | نصب فعال |
| لینوکس `~/.config/systemd/user/` | سرویس‌ها (مرجع در `ops/systemd/`) |
| ویندوز `C:\Temp\bridge.py` | بریج MT5 (پورت ۵۰۵۰) — تنها نسخهٔ زنده |
| ویندوز `C:\HermesBackups` | بکاپ روزانهٔ کامل |
| گیت‌هاب `seyedmahdiesmailian/hermes-trading` | کد + تاریخچه (خصوصی) |
