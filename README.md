# Hermes Trading

سیستم ترید خودکار XAUUSD — مغز روی لینوکس، بازوی اجرا (MT5) روی ویندوز.
**۱۰۰٪ خودکار:** بدون هیچ تأیید دستی.

📖 **راه‌اندازی روی سرور تازه / بازیابی از صفر: [docs/DEPLOY.md](docs/DEPLOY.md)**
📋 **بدهی‌های فنی و وضعیت فعلی: [docs/FIX_BACKLOG.md](docs/FIX_BACKLOG.md)**

## معماری در یک خط

**یک پروسه، یک حلقه، یک حقیقت** — یک دیمن (`entry/hermes.py`) هم ورود را تصمیم
می‌گیرد هم مدیریت خروج را؛ وضعیت حساب/پوزیشن فقط از بروکر (بریج MT5) خوانده
می‌شود؛ SQLite فقط دفتر کل است. جزئیات: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## سریع‌ترین شروع (سرور تازه)
```bash
git clone https://github.com/seyedmahdiesmailian/hermes-trading.git /home/ai/hermes-trading
cd /home/ai/hermes-trading && bash setup.sh   # venv + دپ‌ها + کرون + تست
```
(⚠️ `setup.sh` هنوز نام یونیت‌های قدیمی `hermes-position`/`hermes-signal` را دارد —
مرجع درست سرویس‌ها `docs/DEPLOY.md` بخش ۴ است: فقط `hermes-daemon` + سرویس‌های کمکی.)

## اجرا (نصب واقعی — یک دیمن + کرون)

| واحد / جاب | فایل | نقش |
|---|---|---|
| `hermes-daemon.service` | `entry/hermes.py` | **تنها دیمن ترید**: حلقهٔ ورود (`loop.entry_interval_s`) + حلقهٔ خروج (`loop.exit_interval_s`) |
| `hermes-dashboard.service` | `scripts/dashboard_bot.py` | پنل‌های ops در تلگرام (read-only) |
| `hermes-command-bot.service` | `scripts/command_bot.py` | فرمان‌های تلگرامی |
| `hermes-forwarder.service` | `forwarder/main.py` | فورواردر سیگنال تلگرام |
| `hermes-webui.service` | CLI هرمس (`dashboard :9119`) | داشبورد وب (بخش هرمس، نه ترید) |
| کرون (`ops/cron/crontab.root.txt`) | `scripts/*` | health monitor هر ۵د، autopilot ساعتی، digest، گزارش هفتگی، بکاپ شبانه، `git_sync.sh` هر ۱۵د |

نسخهٔ مرجع یونیت‌ها: `ops/systemd/` (یونیت‌های مرده در `ops/systemd/dead/`).
فهرست زندهٔ نصب: `systemctl --user list-units 'hermes-*' --all`.

## تست
```bash
.venv/bin/python -m pytest tests/ -q          # ۱۳۳ تست
.venv/bin/python scripts/system_health.py     # سلامت بریج/state (فقط خواندن)
```

## ساختار
```
entry/hermes.py             دیمن ترید (ورود + خروج + دفتر کل)
entry/backtest.py           بک‌تست (⚠️ با زنده یکسان نیست — FIX_BACKLOG B1)
core/                       دامنهٔ خالص، بدون I/O:
  entities.py               مدل‌ها (Plan/Signal/Trade/…)
  params.py                 خواندن config.yaml/.env
  gates.py                  گیت‌های ایمنی fail-closed
  engine.py                 تحلیل SMC/fib + ساخت پلن + تصمیم ورود
  exits.py                  مدیریت خروج (BE/trail/TP/time-exit)
  db.py                     دفتر کل SQLite (data/hermes.db)
  smc.py  news.py  learning.py  net_dns.py
adapters/                   لبهٔ I/O:
  mt5.py                    HTTP به بریج MT5 روی ویندوز :5050
  signals.py                صف سیگنال تلگرام
  notify.py                 تلگرام (send_ops/send_trade؛ DoH)
  watchdog.py               زنده‌نگه‌داشتن بریج/سرویس‌ها
notifier/                   telegram.py (shim), dashboards.py
forwarder/                  فورواردر سیگنال (پروژهٔ جدا، main.py)
scripts/                    کرون‌جاب‌ها و ابزارها (health، بکاپ، git_sync، autopilot، ربات‌ها)
ops/systemd/ ops/cron/      نسخهٔ مرجع یونیت‌ها و کرون‌تب
docs/                       DEPLOY.md، ARCHITECTURE.md، FIX_BACKLOG.md (+ docs/archive/)
data/                       state زنده (پلن/ژورنال/یادگیری) — فقط در بکاپ، ترک نمی‌شود
archive/                    کد قدیمی V1 — فقط مرجع تاریخی (تلهٔ grep؛ FIX_BACKLOG B9)
```

## رازها
`.env` هرگز commit نمی‌شود. الگو: `.env.example`. بازیابی از بکاپ ویندوز
(`C:\HermesBackups`) — جزئیات در docs/DEPLOY.md.
