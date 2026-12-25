# FIX BACKLOG — بدهی‌های فنی شناسایی‌شده (بازبینی ۵ آذر/۲۵ دسامبر ۲۰۲۶)

> **قاعده:** هیچ‌کدام از موارد این فایل بدون دستور صریح کاربر اجرا نمی‌شود.
> منبع یافته‌ها: ۴ بازبینی مستقل (کد و معماری، عملیات و زیرساخت، تحلیل عددی DB، ویندوز و امنیت) + رفع اشکال اوتاژ ۲۲–۲۵ دسامبر.
> وضعیت‌ها: `✅ انجام‌شده` | `⬜ باز` | `🟡 نیمه`
> هر آیتم: **شاهد** (فایل/خط یا لاگ) + **کار** + **تست/تأیید**.

---

## مرحله ۰ — چیزهایی که در جریان اوتاژ همین حالا بسته شد

| ID | کار | تأیید |
|---|---|---|
| S0-1 ✅ | IP ویندوز به `192.169.22.102` استاتیک برگشت (DHCP به `.104` رفته بود) | `ip neigh` = همان MAC، بریج ۲۰۰ |
| S0-2 ✅ | MT5 از session 0 به session 1 منتقل شد | لاگ MT5: `authorized on CapitalxtendLLC-MU` + `trading has been enabled` |
| S0-3 ✅ | `core/net_dns.py` (DoH روی IP خام 1.1.1.1) + نصب در `adapters/notify.py` و ربات‌ها | دو پیام تست تلگرام رسید |
| S0-4 ✅ | `scripts/bridge_health_monitor.py`: باگ `NameError: _ops_token/_ops_chat` فیکس شد | مسیر آلارم واقعاً تست شد |
| S0-5 ✅ | **رگرسیون `core/engine.py`** — نسخه‌ی کامیت‌نشده ۷ گارد ریسک را برداشته بود (وتوی زون افراطی، هم‌جهتی `smc.bias`، الزام `entry` داخل OB/FVG، ضد‌تریگر آنی، گارد رنج، وتوی ۰۲–۰۴ UTC، بافر SL). برگردانده شد؛ دیف در `data/patches/engine_loosened_20261225.patch` | `133 passed` |
| S0-6 ✅ | `.env` و `.git/config` از ۶۶۴ به ۶۰۰؛ توکن از URL ریموت حذف شد | `push --dry-run` OK، `api.github.com/user` ۲۰۰ |
| S0-7 ✅ | DNS ویندوز: `Ethernet0` هیچ DNS نداشت → استاتیک `1.1.1.1, 8.8.8.8` | google/tg https = ۲۰۰ |
| S0-8 ✅ | فایروال ویندوز: هر سه پروفایل `DefaultInbound=Block` + اجازه ۵۰۵۰/۵۹۸۵ فقط از `192.169.22.103` (قوانین قبلی به IP قدیمی `192.168.10.18` اشاره می‌کردند) | بریج و WinRM سالم بعد از تغییر |
| S0-9 ✅ | تسک `HermesMT5Guard`: at logon + هر ۵ دقیقه، `terminal64.exe` را زنده می‌کند | تست: یک پروسه |
| S0-10 ✅ | `notifier/telegram.py` (ایمپورت مرده `engines.*`) به shim روی `adapters/notify` بازنویسی شد → آلارم بک‌آپ زنده شد | `[TELEGRAM] 200` |
| S0-11 ✅ | `bridge_health_monitor.py`: fallback `/` (همیشه ۴۰۱) حذف؛ چک دیمن ۲۴ ساعته شد (قبلاً ۲۲–۰۰ UTC خاموش) | اجرا `exit=0` |
| S0-12 ✅ | `C:\Temp\bridge.py.bak_noauth` و `.bak_hist` قرنطینه شد | `C:\HermesBackups\quarantine\` |

---

## مرحله ۱ — ژورنال و صداقت داده (بالاترین اولویت؛ تا این نشود هیچ عددی قابل استناد نیست)

### A1 ✅ P0 — دوباره‌شماری ۹۶.۷٪ سود در ردیف‌های `-part`
- **شاهد:** ۵۵ ردیف `-part` (sum pnl = +۳۸۰۷.۶۸). `sum(pnl)` DB = +۳۹۳۸.۱۳ ⇒ واقعی **+۱۳۰.۴۵**. هر ۵۵ جفت: `exit_price` یکسان، `closed_at` هم‌زمان (میانه ۰.۲۵ دقیقه)، `volume` ردیف اصلی = ۲.۰۰× ردیف part، `pnl/volume` برابر (۱.۰۰۱۵ ± ۰.۰۲۷).
- **کد:** `entry/hermes.py:784-796` فقط `get_history_deals(days=1)`؛ دیل پیدا نمی‌شود ⇒ fallback خطوط **۸۳۴-۸۳۷** که `pnl = old_pos.net_profit` (سود تجمعی کل پوزیشن) و `volume = old_pos.volume` (کهنه) ثبت می‌کند.
- **کار:** (۱) پنجره‌ی دیل > ۱ روز (یا جست‌وجو با `position_id`)، (۲) محاسبه‌ی pnl از دیل‌های واقعی، (۳) dedup بر پایه `ticket`+`position_id`، (۴) پاک‌سازی/اصلاح ۵۵ ردیف تاریخی در DB، (۵) `sum(r_multiple)` هم ۱۰۹.۰۲ → ۲۲.۳۷ باید تصحیح شود.
- **تست:** تست واحد با دیل ساختگی که partial خورده؛ انتظار: یک ردیف به‌ازای هر پوزیشن.

### A2 ✅ P0 — برچسب خروج `MANUAL` (۸۳٪) و مرگ طبقه‌بند
- **شاهد:** dedup: MANUAL ۲۲۵ (۸۳٪)، STOP_LOSS ۳۳ (۱۲٪)، TIME_EXIT ۵، BREAKEVEN ۴، TRAILING ۳، TAKE_PROFIT ۱. در دسامبر **صفر** ردیف STOP_LOSS. ۴۶.۸٪ ردیف‌های MANUAL: `|exit_price − sl| ≤ 0.5` ⇒ در واقع استاپ‌خورده. MANUAL بدون برندگان partial: n=۱۷۳، WR ۴۴.۵٪، −۵۹۶۷، avgR −۰.۳۳.
- **کد:** `entry/hermes.py:832-833` (نه `[tp]`/`[sl]` در کامنت دیل و قیمت خارج از ۰.۲۵) و `:837` (هیچ دیلی پیدا نشد).
- **کار:** تشخیص علت خروج از `deal.comment`/`deal.reason` و فاصله‌ی قیمت به SL/TP؛ MANUAL فقط وقتی واقعاً خروج دستی باشد.

### A3 ✅ P1 — `opened_at > closed_at` در ۵۳٪ ردیف‌ها (۱۷۳ ردیف)
- **علت:** `opened_at` از `pos.open_time` (ساعت سرور بروکر = UTC+2) و `closed_at = time.time()` (UTC). با فرض آفست ۲h همه‌ی ۲۶۴ ردیف غیر-history مدت مثبت می‌دهند (کمینه ۵.۶ دقیقه، میانه ۶۴ دقیقه).
- **کار:** تبدیل `open_time` به UTC در نقطه‌ی نوشتن + مهاجرت ردیف‌های قدیمی.

### A4 ✅ P1 — ۶۲ ردیف `source='history'` (backfill بی‌اطلاعات)
- **شاهد:** همه با `closed_at` یکسان `2026-10-15 14:17:53`، grade C، r=0. جمع آن‌ها −۱۵.۵۲.
- **کار:** حذف از تمام آمارهای گزارش‌ها؛ در صورت امکان حذف/علامت‌دار کردن ردیف‌ها.

### A5 ✅ P1 — ژورنال با تراز حساب نمی‌خواند
- **شاهد:** پرش **+۹۵۷.۷۳** در ۲۰۲۶-۱۱-۰۶ در تراز با **۰ ترید** در ۱۹۲ ساعت شکاف اسنپ‌شات (واریز یا ترید ثبت‌نشده). دسامبر: تراز −۸۱۰ در برابر ژورنال +۱۲۷.۸ (رزیدوال ≈ −۸۳۶). همبستگی تغییر تراز روزانه با PnL ژورنال = **۰.۶۷**.
- **کار:** جاب روزانه‌ی «تراز بروکر ↔ sum(pnl) ژورنال» + آلارم اختلاف بیش از حد آستانه.

### A6 ⬜ P2 — اسکیمای DB
- `trades.initial_sl` وجود ندارد؛ ایندکسی روی `trades.ticket` نیست؛ هر نوشتن commit مستقل (بدون تراکنش)؛ `entry/hermes.py:805` SQL خام روی `self.led._con` با `except: pass`.

### A7 ⬜ P1 — لبه‌ی سیستم اثبات‌نشده (تصمیم استراتژیک، بعد از A1..A3)
- **اعداد (نمای dedup، n=۲۷۱):** WR ۵۳.۱٪، **PF = ۱.۰۱۳**، avgR **+۰.۱۲۳** (CI95 −۰.۰۳۳..+۰.۲۷۹، t=۱.۵۳، p=۰.۱۲۸). تراز واقعی: ۴۹۳۱.۵۸ (Oct 16) → ۵۱۹۸.۲۳ (Dec 25) = **+۵.۴۱٪ در ۷۱ روز** با **max DD −۳۰.۵٪** (۶۵۱۰.۱۵ در Nov 27 → ۴۵۹۷.۶۴ در Dec 16) ⇒ بازده/ریسک ۰.۱۸.
- **تمام سود از ۵۵ معامله‌ی partial-TP است (+۷۲۲۶.۸۸)؛ ۲۱۶ معامله‌ی دیگر −۷۰۹۶.۴۳.** `smc_fvg` بدون آن ۵۵ تا: n=۱۱۲، WR ۳۲٪، avgR **−۰.۴۹۶** (p<۰.۰۰۱).
- **به تفکیک سبک:** smc_fvg n=۱۶۲ +۸۸۷.۱۳ (avgR +۰.۱۴۴) — و فقط SELL: n=۹۴ ⇒ **+۱۶۶۲.۸۸** (WR ۵۹.۶٪) در برابر BUY n=۶۸ ⇒ **−۷۷۵.۷۵** (WR ۴۴.۱٪) | analysis n=۲۹ −۳۹۷.۹۸ (WR ۳۱٪) | smc_ob n=۱۳ −۱۰۷.۵۰ | watchlist_pullback n=۳ −۲۲.۷۷ | rtm_qml n=۲ −۲۱۲.۹۱.
- **کار:** بعد از A1–A3 تحلیل را **دوباره** اجرا کن؛ آن‌وقت درباره‌ی حذف `analysis`/`watchlist_pullback`/`rtm_qml` و محدود کردن `smc_fvg` به SELL تصمیم بگیر (قاعده: قانون با <۲۰ ترید اجرا نشود).

### A8 ⬜ P1 — قاعده‌ی «صفر fallback مصنوعی» (قرض از پروژه‌ی Trade)
- هر جا متریک/قیمت از منبع حقیقت قابل محاسبه نیست، باید **بلند fail** کند با دلیل نام‌دار. جانشین‌کردن یک عدد باورپذیر (pnl کل پوزیشن، حجم کهنه) از نبودِ ردیف بدتر است — همان الگویی که A1 را ساخت.
- **کار:** ممیزی همه‌ی `except`/`or 0`/`getattr(...)` در `entry/`, `core/`, `scripts/` با عدسی `requesting-code-review/references/silent-failures.md`.

### A9 ✅ P2 — قاعده‌ی «متریک ناموجود = `null`، هرگز `0`»
- صفر یعنی «اندازه‌گیری شد صفر»؛ نبودِ مقدار باید در DB و در هر aggregate قابل تشخیص بماند. الان ستون‌های `r_multiple`/`grade`/`pnl` ردیف‌های ناقص با صفر/خالی یکسان می‌شوند.
- **کار:** ستون‌ها nullable + در گزارش‌ها نبود داده صریح شمرده شود نه صفر.

---

## مرحله ۲ — منطق ورود/خروج

### B1 ✅ P0 — `entry/backtest.py` با زنده یکی نیست (بزرگ‌ترین بدهی معماری)
- سیگنال را ۲۴ ساعت در صف نگه می‌دارد (`:122,201`) در برابر ۱۲۰۰ ثانیه‌ی زنده؛ ورود را «لمس قیمت» فرض می‌کند (`:204`)؛ `evaluate_signal` را کامل دور می‌زند.
- تک‌پوزیشن (`:227,313` + `positions=[]`) ⇒ گیت‌های `position_limit`/`max_concurrent_limit`/`positions_unreadable` هرگز اجرا نمی‌شوند (زنده: ۲).
- `spread_fixed=0.11`، `check_news=False`، H1 ساختگی از تجمیع M15، بدون H4/EURUSD/USDJPY ⇒ `usd_bias`/`h4_bias` همیشه NEUTRAL؛ گیت `max_spread_points` بی‌اثر.
- `learning_min_rr`, `learning_min_grade`, `channel_stats`, `weekly_pnl` پاس نمی‌شوند (`:312` vs `hermes.py:492-497`).
- باگ تقدم عملگر: `if A and B or C: continue` (`:490-500`) ⇒ هر ترید با `|pnl| < 2` رد می‌شود.
- کد مرده/شکسته: `COOLDOWN_S=4*3600`، `_on_sim_close` مرده، `_sim_modify(self, ticket, new_sl)` با `exits._modify` (۳–۴ آرگومان) ناسازگار است و فقط با `TypeError` مهارشده کار می‌کند ⇒ `reason` از دست می‌رود.
- **کار:** بازنویسی `backtest.py` به‌عنوان «درایور داده» که فقط `get_candles/get_tick/get_account/get_open_positions/get_history_deals` و `place_order/close/modify` را تقلید می‌کند و **همان حلقه‌ی دیمن** را اجرا می‌کند.

### B2 ✅ P0 — قوانین خروج زنده بیرون `core/exits.py`
- `entry/hermes.py:620-680`: بستن جمعه `>=20:15 UTC`، انتقال استاپ در بلک‌اوت خبری با `buffer=0.15*ATR` (متفاوت با `BREAKEVEN_BUFFER_POINTS=0.15` مطلق)، شبیه‌سازی SL/TP در `dry_run`. بک‌تست هیچ‌کدام را ندارد.
- **کار:** انتقال همه به `core/exits.py` + ساخت `decide_entry(view, state) -> Optional[Plan]` مشترک بین زنده و بک‌تست.

### B3 ✅ P1 — ثابت‌های گیت به‌صورت literal (نقض قانون b233b)
- `core/gates.py:164` (`min_atr_stop_mult_watchlist` = 0.8 نه در `Gates` نه در config)، `:104-111` (۱۹:۳۰ جمعه، ۲۲:۰۰ یکشنبه، رول‌اوور ۲۱–۲۲:۳۰)، `:195` (۱۰ ترید/۴۰٪/−۲۵۰$)، `:32` (`CONTRACT_SIZE="100"`).
- `core/engine.py:254` (`0.85*ATR`), `:347` (`0.12`), `:354` (ساعات ۱۲/۱۵/۱۸/۲۰), `:258-263` (۰.۵۰), `:360` (`0.15*ATR`), `:453` (`0.50/2.5 ATR`), `:671-707` (`1.2/2.2/2.0`), `:824-827` (`0.80/0.20`).
- `core/exits.py:24,165-168,216`؛ `entry/hermes.py:288` (۱۲۰۰s), `:353`, `:670`.
- **کار:** انتقال به `config.yaml` و import کردنشان در هر دو مسیر زنده/بک‌تست.

### B4 ✅ P1 — دو کتاب قانون برای یک مفهوم
- دو رژیم Premium/Discount: `engine.py:256-263` (وتوی سخت ۰.۵۰) در برابر `:662-663` (هیچ) — ریشه‌ی شکست b266.
- بلوک وتوی یکسان با دو آستانه: `:772-775` (۰.۷۵/۰.۲۵) در برابر `:824-827` (۰.۸۰/۰.۲۰).
- استثنای `sig_{source}`: `gates.py:138,146` در برابر `engine.py:791` (فقط `("signal","watchlist_pullback")`).

### B5 ⬜ P1 — اتصال سفارش ↔ پلن با `comment`
- `comment` در MT5 حداکثر ۳۱ کاراکتر؛ `hms-smc-fvg-1798…` بریده می‌شود ⇒ `register_initial_sl` شکست می‌خورد ⇒ R-multiple و بریک‌ایون غلط. هیچ dedup بر پایه‌ی `plan_id` نیست؛ `plan_id` به epoch کندل گره خورده (`engine.py:680,710`) ⇒ تصادم در یک کندل.

### B6 ✅ P1 — `hermes_master.py`: رانر دوم
- متدهای خصوصی `_entry_loop/_exit_loop` را صدا می‌زند و `.env` را دستی پارس می‌کند؛ اگر هم‌زمان با دیمن فعال شود ⇒ سفارش تکراری. سه پارسر مستقل `.env` (`env_loader.py`, `params.py`, `hermes_master.py`).
- **کار:** حذف یا fail-fast اگر دیمن فعال است.

### B7 ⬜ P1 — `core/learning.py` فقط در زنده
- `adapt()` تنها در `hermes.py:271` صدا زده می‌شود؛ جدول `params` بین دو محیط مشترک نیست ⇒ واگرایی دائمی `min_rr`.

### B8 ⬜ P2 — حلقه‌ی خروج با پنجره‌ی متفاوت
- `hermes.py:594`: هر ۱۵s `analyze(candles, tick)` بدون h1/h4/DXY ⇒ پنجره‌ی SMC/fib متفاوت با حلقه‌ی ورود + بازخوانی مکرر JSON اخبار.
- تکرار منطق: `can_open` دو بار (`:295`, `:424`)، کول‌داون دو بار (`:425-431` و `gates.py:88-92`)، `getattr(...,45)` هر دو جا.

### B9 ⬜ P2 — کیفیت کد
- singleton در سطح کلاس (`hermes.py:53,56`) ⇒ state مشترک بین تست‌ها؛ `h0, h1 = self.cfg.analysis.session_hours` بدون اعتبارسنجی (`:303`).
- `adapters/signals.py:28-31`: `MAX_SIGNAL_AGE_SECONDS=15*60`, `MIN_SL_DISTANCE_POINTS=1.0` literal؛ کش `_seen_hashes` فقط در RAM ⇒ dedup بعد از ری‌استارت از دست می‌رود.
- کد مرده: `engine.py:26-27` (`SL_ATR_MULT`, `TRAIL_ATR_MULT`), `entities.py:301` (`GuardDecision` تکراری), `dashboards.py:758-770` (۱۲ alias), `forwarder/login_qr*.py` (۵ اسکریپت مشابه), پوشه‌ی `archive/` با **۱۴۳٬۲۶۷ خط** کد قدیمی (تله‌ی grep).

---

## مرحله ۳ — بک‌آپ، پایش، آلارم

### C1 ✅ P0 — بک‌آپ آفشور ۴ شب شکست خورد
- **شاهد:** `logs/offsite_backup.log`: `2026-12-23 20:15:13 FAILED ... No route to host`، ۱۲-۲۴ هم FAILED؛ آخرین سالم `hermes_backup_20261221_201508.tar.gz`. ۱۲/۲۲، ۲۳، ۲۴، ۲۵ = بدون بک‌آپ. ۱۲-۲۰ هم هیچ رکوردی ندارد.
- `offsite_backup.py:180` فقط `hermes_backup_*.tar.gz` را prune می‌کند نه `hermes_repo_*.bundle` ⇒ رشد بی‌سقف.
- `.env` و `.git_token` داخل همان آرشیو به همان VM ناپایدار کپی می‌شوند (`:84-86`).
- **کار:** اجرای بک‌آپ الان + مقصد دوم غیرویندوزی، prune برای bundle، و ثبت `last_backup_ok` در heartbeat.

### C2 ✅ P0 — هیچ آلارم خارج از باند نیست
- جست‌وجوی `healthchecks|cronitor|deadman|smtp` در کل کد ⇒ صفر. تنها کانال، تلگرامی است که خودش روی همان لینوکس/ISP است ⇒ مرگ لینوکس = سکوت کامل (همان ریشه‌ی «۳ روز بی‌صدا»).
- **راه‌حل پیشنهادی (بدون سرویس بیرونی):** تسک ویندوزی هر ۱۰ دقیقه: تازگی `C:\HermesBackups\hermes_backup_*.tar.gz` (>۲۶ ساعت = آلارم) + heartbeat لینوکس (فایل timestamp یا endpoint کوچک) → ارسال مستقیم با PowerShell به Bot API **با پین IP/DoH** (چون ویندوز هم روی همان ISP است).

### C3 ✅ P1 — یونیت‌ها و سرویس‌ها
- `hermes-daemon.service`: `StartLimitIntervalSec=300`, `StartLimitBurst=5` ⇒ بعد از ۵ کرش سرویس `failed` می‌ماند و کسی نمی‌فهمد ⇒ `Restart=always`, بدون burst.
- `hermes-forwarder`: `Restart=on-failure` ⇒ با exit سالم، مرده می‌ماند ⇒ `Restart=always`.
- `hermes-webui` روی `0.0.0.0:9119` ⇒ `127.0.0.1`.
- ۶ یونیت لینوکس (سه تا اضافی: `hermes-dashboard` قابل ادغام در command_bot).

### C4 ✅ P1 — دیمن روی خرابی بریج بی‌نهایت بی‌اثر loop می‌کند
- `hermes.py:172-182` + `adapters/watchdog.py:122`: گارد ۳۰۰ ثانیه‌ای فقط درون‌پروسه (با ری‌استارت صفر می‌شود)، بدون backoff/توقف/آلارم بحرانی ⇒ revive هر ~۳۰ ثانیه، هر بار تا ۳۵ ثانیه حلقه‌ی ترید را بلاک می‌کند.
- **کار:** backoff نمایی ۱۰s→۳۰۰s؛ بعد از ۱۵ خطای متوالی یک آلارم «بحرانی» و توقف revive تا بازگشت سرویس.

### C5 ✅ P1 — watchdog سشن MT5 را چک نمی‌کند
- `adapters/watchdog.py:91-114` مقدار `SessionId` را می‌خواند ولی هیچ شرطی روی آن ندارد ⇒ MT5 فریز در session 0 تا ۳ خطای متوالی تشخیص داده نمی‌شود.
- **کار:** شرط `SessionId == 1` + revive مستقیم.

### C6 ✅ P1 — `system_health.py` هیچ‌وقت زمان‌بندی نشده
- ابزار خوبی است ولی نه در cron نه timer؛ فقط `docs/HERMES_FULL_SYSTEM_ARCHITECTURE.md:230` ادعا می‌کند بخش پایش است.

### C7 ✅ P1 — لاگ‌ها و چرخش
- بدون logrotate: `dashboard.log` ۱۱.۸MB، `command_bot.log` ۸.۳MB، `bridge_health.log` ۲.۲MB، journal ۴۱۳MB؛ `logs/` ۳۰MB فایل‌های `bXX_*.log` مرده.
- **کار:** `SystemMaxUse=` برای journal + logrotate برای `logs/*.log`.

### C8 ✅ P2 — آلارم‌های خفه
- `scripts/bridge_health_monitor.py:81-82` هر خطای ارسال را می‌خورد ⇒ «آلارم فرستادم» و «نرسید» یکی به نظر می‌رسد. باید شمارش/لاگ شکست ارسال + ثبت در state.
- `logs/git_sync.log` آخرین خط ۲۰۲۶-۱۱-۱۱ (۶ هفته سکوت) و هیچ آلارمی برای شکست `git_sync` نیست.

---

## مرحله ۴ — امنیت

| ID | مورد | شاهد | کار |
|---|---|---|---|
| D1 ⬜ P1 | توکن‌ها در لاگ‌های لینوکس | `logs/master_cron.log` خطوط ۴۹۷، ۴۰۲۶، ۵۴۶۴ و `logs/weekly_report.log:261` توکن را در URL خطای `requests` چاپ کرده‌اند؛ مجوز `rw-rw-r--` | پاک‌سازی لاگ‌ها + **چرخش توکن ربات** |
| D2 ⬜ P1 | پسورد Administrator متن‌ساده | `HKLM:\...\Winlogon` ⇒ `AutoAdminLogon=1`, `DefaultPassword` غیرخالی؛ ACL کلید به `BUILTIN\Users` هم ReadKey می‌دهد؛ کاربر `trade` هم Enabled و عضو Administrators | محدودکردن ACL کلید / حذف `trade` از Administrators (autologon لازم است، پس ریسک با محدودکردن دسترسی RDP کم می‌شود) |
| D3 ✅ P1 | بسته‌ی سکرت روی دسکتاپ ادمین | `C:\Users\Administrator\Desktop\Hermes_Full_Backup_20260813_171201\` شامل `.env` (۲۴٬۹۰۰ بایت)، `auth.json`، `state.db`، `sessions/` | حذف یا رمزگذاری (منتظر تصمیم کاربر) |
| D4 ✅ P1 | فایل‌های نشست تلگرام ۶۴۴ | `~/projects/forwarder-telegram-dockerized/forwarder_session.session` (۳۶KB)، `hermes-trading/hermes_signal_session.session` (۲۸KB)، `forwarded_messages.json` و `logs.txt` هم ۶۶۴ | `chmod 600` (اسکریپت‌های کمکی هم `664`) |
| D5 ⬜ P1 | چرخش اعتبارنامه‌ها | PAT گیت‌هاب حالا از URL ریموت حذف شده اما باید چرخانده شود؛ توکن ربات و توکن بریج در لاگ‌ها لو رفته‌اند | چرخش هر سه |
| D6 ⬜ P2 | حساب MT5 دمو است ولی لاگ می‌گوید `previous successful authorization performed from 51.68.219.35 on 2026.12.25 09:07:53` (بازه‌ی OVH) | لاگ ترمینال MT5 | تأیید کاربر: این IP را می‌شناسد؟ |
| D7 ⬜ P2 | ری‌بوت‌های غیرمنتظره | System log `6008`/`41` در ۱۲/۱۹، ۱۲/۲۱، ۱۲/۲۲ (دو بار)، ۱۲/۲۳ — هر بار MT5 فقط با لوگین کنسول برمی‌گردد | ردیابی دلیل ری‌بوت‌ها (برق/کرنل/هایپروایزر) |

---

## مرحله ۵ — بریج MT5 (سمت ویندوز)

### E1 ✅ P1 — سخت‌سازی اعتبارسنجی و ایمنی
- `bridge.py:303-324`: `direction = req.get('type','BUY').upper()` و سپس `BUY if direction=='BUY' else SELL` ⇒ **هر مقدار ناشناخته به‌جای خطا، SELL می‌فرستد**.
- `volume/sl/tp` هیچ کف/سقفی ندارند (`:304-306`).
- `count = int(request.args.get('count', 100))` در `/api/ohlc` (`:230`) و `/api/rates` (`:250`) **بی‌سقف** ⇒ `count=99999999`.
- `/api/order` (`:301`)، `/api/partial` (`:363`، `int(req['ticket'])`)، `/api/modify` (`:398`)، `/api/close` (`:422`) هیچ `try/except` ندارند ⇒ ۵۰۰ + traceback.
- idempotency: `_idem_check` (`:314`) قبل و `_idem_remember` (`:358`) بعد از `order_send`، قفل فقط دور remember ⇒ دو retry هم‌زمان هر دو سفارش را می‌فرستند (۸ thread). کلید فقط وقتی فعال است که `comment.startswith('hms')`؛ `comment` در `/api/order` برش داده نمی‌شود.
- اتصال MT5 فقط یک‌بار در بوت verify می‌شود (بدون re-init).
- `/health` بدون توکن وضعیت MT5 را افشا می‌کند (توصیه: پاسخ ثابت).
- **نکته‌ی خوب:** auth درست fail-closed است (`hmac.compare_digest`، `if not _expected_token(): exit(1)` در `:536`)، توکن بریج در هیچ فایلی روی ویندوز نیست (فقط system env).

### E2 ✅ P1 — watchdog ویندوز نویزی و بی‌رحم
- `HermesBridgeWatchdog` هر ۲ دقیقه؛ `watchdog.log` = ۲۴۳KB با ۱۶۸۱ خط `BRIDGE DOWN` و بدون rotation.
- `taskkill /f /im pythonw.exe` همه‌ی `pythonw` سیستم را می‌کشد (باید PID-target باشد).
- تسک `HermesBridge` با `ExecutionTimeLimit=PT72H` هر ۳ روز بریج را می‌کشد (بازیابی ≤۲ دقیقه با watchdog، ولی ناخواسته).
- بریج بدون MT5 بالا نمی‌آید (`bridge.py:545` `mt5.initialize()` → `exit(1)`) ⇒ خواب دوگانه.
- بریج روی `C:\Program Files\Python311\pythonw.exe` از `C:\Temp\bridge.py` اجرا می‌شود؛ `C:\Hermes\Bridge\bridge.py` بایت‌به‌بایت همان است (`735591010F3F…`) ولی در Startup هم هست ⇒ ریسک تصادم روی پورت ۵۰۵۰ (بی‌صدا).

---

## مرحله ۶ — زیرساخت، مستندات، خانه‌تکانی

| ID | مورد | شاهد | کار |
|---|---|---|---|
| F1 ✅ P1 | ۵ یونیت مرده در `ops/systemd/` | `hermes-position.service`, `hermes-signal.service`, `hermes-telegram-listener.service`, `hermes-trading.service`, `hermes-trading.timer` — فایل‌های هدف موجود نیستند | **انجام‌شده ۲۰۲۶-۱۲-۲۵:** به `ops/systemd/dead/` منتقل شد (+ `dead/README.md`)؛ `ops/README.md` به‌روز شد. ⚠️ باقی‌مانده: `setup.sh:42-50` هنوز همان دو یونیت حذف‌شده را کپی/enable می‌کند (اسکریپت نصب، خارج از دامنهٔ این آیتم) |
| F2 ✅ P1 | drift مستندات با واقعیت | `README.md` از `position_daemon.py`/`signal_daemon.py`/`hermes_master.py` می‌گوید (هیچ‌کدام نیست)؛ `docs/DEPLOY.md:95-97` می‌گوید `enable hermes-position hermes-signal`؛ `PROGRESS.md:13` از `hermes-position-v2.service` با «۶ روز uptime» | **انجام‌شده ۲۰۲۶-۱۲-۲۵:** هر سه بازنویسی شد از روی نصب زنده (۷ یونیت user: `hermes-daemon`, `hermes-dashboard`, `hermes-command-bot`, `hermes-forwarder`, `hermes-webui`, `hermes-gateway`, `omniroute`) + چیدمان واقعی ریپو. تصحیح شاهد: `hermes_master.py` **وجود دارد** (رانر دوم — بند B6) و `docs/DEPLOY.md` یونیت‌ها را در خط ۹۷ (نه ۹۵-۹۷) نام می‌برد. `PROGRESS.md` بنر «snapshot تاریخی» گرفت |
| F3 ✅ P1 | IP ویندوز در ۶ فایل تکرار شده | `config.yaml:9`، `.env` (`HERMES_WIN_IP`/`HERMES_BRIDGE_URL`)، `adapters/watchdog.py:30,32,176,178`، `scripts/system_health.py:84`، `notifier/dashboards.py:121,667,673` | یک متغیر واحد host + reservation ثابت روی روتر (استاتیک ویندوز انجام شد، روتر نه) |
| F4 ⬜ P2 | `hermes-webui` روی `0.0.0.0` | یونیت خود Hermes | bind به `127.0.0.1` |
| F5 ⬜ P2 | drift مفسر پایتون | `hermes-dashboard` در ops با `.venv/bin/python`، در نصب با `/usr/bin/python3` | یکی‌سازی |
| F6 ⬜ P2 | پیچیدگی بدون سود | `autopilot.sh` + `autopilot_backlog.md` (۳۶۰۰ خط) + `head_verify`/`harvest`/`verify_head.sh` — همه PAUSED | انجماد/حذف |
| F7 ⬜ P2 | god module | `notifier/dashboards.py` (۷۷۰ خط؛ HTTP + systemctl + sqlite + رندر)، `handle_control` (`:753`) no-op | ادغام در `command_bot` یا شکستن |
| F8 ✅ P2 | ۳۵+ فایل گزارش در `docs/*REPORT*.md` | — | **انجام‌شده ۲۰۲۶-۱۲-۲۵:** ۳۴ فایل منسوخ به `docs/archive/` + `docs/archive/README.md` (فهرست + مستندات معتبر). تصحیح شاهد: الگوی `*REPORT*.md` فقط **۱۱** فایل بود نه ۳۵ — بایگانی با معیار «گزارش منسوخ» انجام شد. ۶ سند جاری در `docs/` ماند. هیچ کد/تستی به فایل‌های بایگانی ارجاع نمی‌داد |
| F9 ✅ P2 | heartbeat مرکزی وجود ندارد | — | دیمن هر tick `data/heartbeat.json` بنویسد (`ts`, `bridge_ok`, `last_order_ts`, `last_backup_ok`) و فقط ۳ چیز پایش شود: `/health` بریج، `systemctl is-active`، سن heartbeat |

---

## ترتیب پیشنهادی اجرا (هر مرحله با دستور کاربر)

1. **مرحله ۱ (ژورنال):** A1 → A2 → A3 → A4 → A5. خروجی: عددهای قابل استناد.
2. **مرحله ۲ (خروج/گیت):** B2 (انتقال خروج زنده به `core/exits.py`) → B3 (ثابت‌ها به config) → B1 (بک‌تست = درایور داده) → B5/B6/B4.
3. **مرحله ۳ (پایش):** C1 (بک‌آپ) → C2 (آلارم مستقل) → C3/C4/C5/C7.
4. **مرحله ۴ (امنیت):** D1–D5 (چرخش توکن‌ها + مجوزها + ACL).
5. **مرحله ۵ (بریج):** E1 (اعتبارسنجی/idempotency) → E2.
6. **مرحله ۶ (تمیزکاری):** F1–F9.
7. **تصمیم استراتژیک:** A7 دوباره‌سنجی لبه → حذف/نگه‌داشت سبک‌ها.

### نقاط قوت که باید حفظ شوند (در بازنویسی هم لازم‌اند)
- جداسازی دامنه: `core/{entities,params,gates,exits}` بدون I/O و بدون وابستگی به MT5/تلگرام/SQLite.
- `GatesEngine` بی‌state و fail-closed با دلایل ساخت‌یافته (`positions_unreadable`, `equity_invalid`) و `Decimal` برای حجم.
- `ExitManager` با ورودی تزریقی `on_modify/on_partial` و رچت یک‌طرفه‌ی ترلینگ (تست b258).
- دفتر کل: `plans(status)` + `guard_log` + `watchlist` + `equity_snapshots` ⇒ audit و replay.
- ۱۳۳ تست سبز (~۴۱۶۲ خط تست) شامل قراردادهای b221/b247/b250/b254/b266.
- `core/net_dns.py`، طراحی `offsite_backup.py` (توکن تصادفی per-push، ۴۰۴ به‌جای ۴۰۳، git bundle)، `git_sync.sh` (امتناع از push روی HEAD تأییدنشده).

---

## نتیجهٔ اجرا — ۲۰۲۶-۱۲-۲۵

سوئیت تست در پایان این دور: **۳۰۱ تست سبز** (`pytest tests -q`). همهٔ موارد زیر با اجرای واقعی
تأیید شده‌اند، نه با ادعای کد.

### ژورنال (مرحله ۱ — A1..A5, A9)
`entry/journal.py` + `scripts/journal_repair_20261225.py` (idempotent: اجرای دوم ۰ تغییر) +
`scripts/journal_reconcile.py` (کران روزانه ۰۰:۱۵). بک‌آپ قبل از تغییر:
`data/backups/hermes_pre_journal_repair_20261225_145312.db`.

- ردیف‌ها ۳۲۶ → **۲۷۱** (۵۵ ردیف `-part` در `trades_superseded` ادغام شد).
- `sum(pnl)` همهٔ ردیف‌ها ۳۹۳۸.۱۳ → **−۱۱۵۰.۹۲**؛ فقط معتبرها **−۷۸۰.۸۴** که با
  سود خالص واقعی معاملات بستهٔ ۲۷۱ تیکت در بروکر **صفر اختلاف** دارد.
- `r_multiple` ۱۰۹.۰۱۸ → **۵.۴۴۴**؛ ۸۹ ردیف نامعتبر (`history` + `analysis`) با
  ستون جدید `is_valid=0` علامت خوردند.
- `opened_at > closed_at`: ۱۷۳ ردیف (۵۳.۱٪) → **۰** (آفست ساعت بروکر UTC+3→UTC+2 در نقطهٔ نوشتن).
- `MANUAL`: ۲۲۵ (۸۳٪) → **۲ از ۱۸۲**؛ دلیل از کامنت معامله + فاصله تا SL/TP استنتاج می‌شود.
- **پیدای واقعی (خارج از بک‌لاگ):** ۱۰۰ پوزیشن بسته‌شده در بروکر هیچ ردیف ژورنالی ندارند
  (۳۵ مورد بعد از شروع ژورنال، خالص **+۱۱۰۵.۳۳**) چون `_tracked_positions` بعد از ری‌استارت
  خالی است. ← این تنها عامل باقی‌ماندهٔ A5 است و باید در مرحلهٔ بعد بک‌فیل شود.

### گیت/موتور (مرحله ۲ — B3, B4)
- همهٔ literalهای گیت/موتور به `config.yaml` منتقل و از `core/params.py` ایمپورت شدند؛
  تست تضمین می‌کند `load_engine_cfg(config.yaml) == EngineCfg()` — یعنی **هیچ آستانه‌ای عوض نشد**.
- `premium_discount_veto()` تنها پیاده‌سازی قانون Premium/Discount شد.
- ⚠️ تغییر عمدی رفتار: `evaluate_signal` قبلاً آستانهٔ ۰.۸۰/۰.۲۰ داشت و `plan_from_signal`
  ۰.۷۵/۰.۲۵؛ حالا هر دو یکی هستند (سخت‌گیرانه‌تر). سیگنال با فیب ۰.۷۵–۰.۸۰ که قبلاً در
  `evaluate_signal` رد نمی‌شد، الان رد می‌شود.

### پایش/آپ‌تایم (مرحله ۳ — C1, C3..C8, F9)
- C1: prune هر دو الگو (`.tar.gz` + `.bundle`) + آینهٔ محلی `~/hermes-backups` (۷ نسخه، ۷۰۰/۶۰۰)
  + `data/backup_state.json`. **گپ باقی‌مانده:** مقصد واقعاً آف‌باکس روی این سرور وجود ندارد.
- C3: `hermes-daemon` بدون `StartLimitBurst`، `hermes-forwarder` با `Restart=always`،
  `systemd-analyze --user verify` پاک. (webui عمداً روی `0.0.0.0:9119` ماند — دسترسی LAN واقعی است.)
- C4/C5: watchdog با backoff نمایی ۱۰→۳۰۰s و state پایدار، آلارم CRITICAL بعد از ۱۵ شکست،
  و `ensure_session1()` (چک `SessionId == 1`). `entry/hermes.py:_handle_bridge_error` حالا
  `ensure_session1()` را صدا می‌زند و در دورهٔ backoff پیام تلگرام نمی‌فرستد.
- C6/C7: تایمر ساعتی `hermes-health` و روزانه `hermes-logrotate` (هر دو enable شدند).
  ژورنال systemd این سرور **۷۶۳MB** است و چرخش آن root می‌خواهد (`ops/journald/hermes.conf`).
- C8: `send_telegram()` مقدار bool برمی‌گرداند + شمارندهٔ `alerts_failed`، و
  `scripts/git_sync_watch.py` (بدون اجرای git، فقط خواندن فایل‌های `.git`).
- F9: `scripts/heartbeat.py` + تایمر ۵ دقیقه‌ای → `data/heartbeat.json`؛ آلارم فقط از سومین
  چک بد پشت‌سرهم.

### بریج ویندوز (E1, E2) — زنده روی `C:\Temp\bridge.py`
- E1: `direction` ناشناخته **۴۰۰** (`invalid_direction`، قبلاً هر چیزی غیر از BUY بی‌صدا SELL می‌شد)،
  سقف volume/sl/tp/count/days، `sl`/`tp` در سمت اشتباه قیمت ⇒ ۴۰۰، comment به ۳۱ کاراکتر،
  قفل idempotency روی کل «چک→ارسال→ثبت» (تست هم‌زمانی: دو retry هم‌زمان = یک `order_send`).
- E1: `/health` دیگر وضعیت MT5 را افشا نمی‌کند؛ `/api/status` (با توکن) همان اطلاعات را می‌دهد.
- E1/E2: بریج دیگر وقتی MT5 بالا نیست `exit(1)` نمی‌کند؛ `ensure_mt5()` با throttle ۳۰ ثانیه‌ای خودش وصل می‌شود.
- E2: `bridge_watchdog.ps1` جای `.bat` — ۳ پروب با فاصلهٔ ۲ ثانیه، ری‌استارت فقط روی
  `pythonw` که `bridge.py` اجرا می‌کند (قبلاً `taskkill /im pythonw.exe` همه را می‌کشت)،
  چرخش لاگ در ۱MB. تست واقعی: بریج سالم → خروج در ۰.۵s بی‌لاگ؛ بریج کشته → ترمیم در ~۸s.
- E2: `ExecutionTimeLimit` تسک `HermesBridge` از ۷۲ ساعت به `PT0S`؛ نسخهٔ تکراری
  `C:\Hermes\Bridge\bridge.py` → `bridge.py.stale_20261225`؛ `Start_Hermes_Bridge.bat` از Startup
  بازنشسته شد (تسک `HermesBridge` تنها راه‌انداز است).

### آلارم بیرون‌باند (C2) — زنده
- `scripts/heartbeat_push.py` + `hermes-heartbeat-push.timer` (۵ دقیقه) → `C:\HermesBackups\heartbeat.json`.
- تسک ویندوزی `HermesOuterAlarm` (هر ۱۰ دقیقه، SYSTEM): تازگی heartbeat (۱۵ دقیقه)، تازگی بک‌آپ
  (۲۶ ساعت)، `5050/health`، پروسهٔ `terminal64`. توکن با **DPAPI LocalMachine** ذخیره شده
  (`C:\Hermes\Scripts\bot_token.dpapi`)، ACL فقط SYSTEM+Administrators.
- تست انتها-به-انتها: پیام واقعی تلگرام از ویندوز رفت (`msg_id=54498`)؛ اجرای سالم `quiet` و `rc=0`.

### پیکربندی و مستندات (F1, F2, F3, F8)
- F3: `core/hostcfg.py` تنها جای IP ویندوز است؛ ۱۰ مصرف‌کننده (watchdog، داشبورد، ۵ اسکریپت،
  system_health، bridge_health_monitor، offsite_backup) از آن می‌خوانند. تست، وجود هر literal
  باقی‌مانده در کد زنده را رد می‌کند. اولویت: `BRIDGE_URL`/`HERMES_BRIDGE_URL` > `WIN_HOST`/`HERMES_WIN_IP`
  > `config.yaml: bridge.url` > تنها literal در hostcfg.
- F1/F2/F8: ۵ یونیت مرده به `ops/systemd/dead/`، README/DEPLOY/PROGRESS/ops-README با نصب واقعی
  هم‌تراز شد، ۳۴ گزارش کهنه به `docs/archive/` با ایندکس. `setup.sh` هم اصلاح شد
  (یونیت‌های مرده، `hermes_cron.sh`/`verify_chain.py`/`bridge_client` حذف، `pytest` جای `unittest discover`).
- `ops/systemd/hermes-command-bot.service` (که فقط در نصب زنده بود) به مخزن اضافه شد.

### باز (نیاز به تصمیم کاربر)
- **D5** چرخش اعتبارنامه‌ها: PAT گیت‌هاب، توکن ربات تلگرام، پسورد دمو MT5، پسورد `WIN_PASS`.
- **D2** `DefaultPassword` در `Winlogon` متن‌ساده است و `AutoAdminLogon=1` لازمهٔ session 1 است؛
  BitLocker روی این ویندوز نیست ⇒ ریسک دسترسی فیزیکی پذیرفته‌شده است.
- **D1** توکن‌ها در لاگ‌های لینوکس (پاک‌سازی لاگ‌های قدیمی نیاز به تأیید دارد).
- ~~**B1/B2**~~ ✅ بسته شد (پایین‌تر).
- ~~**بک‌فیل ۳۵ پوزیشن بدون ردیف ژورنال**~~ ✅ بسته شد (پایین‌تر).

---

## نتیجهٔ اجرا — دور دوم (۲۰۲۶-۱۲-۲۵، شب؛ B2، B1، بک‌فیل ژورنال)

### B2 — قوانین خروج زنده به `core/exits.py` (کامیت `36e22b7`)
- سه قاعده از `entry/hermes.py::_exit_loop` به توابع **خالص** منتقل شد:
  `simulate_sl_tp_hit(pos)` (b240)، `friday_close_due(now_ts, cutoff)` (b254)،
  `news_riskfree_sl(pos, news_blocked, already_partialed, buffer)`. حلقهٔ زنده هم
  همان‌ها را صدا می‌زند (هیچ قاعده‌ای دوتایی نماند).
- ۸ عدد جادویی/ثابت به `core/params.py` + `config.yaml` رفت **بدون تغییر مقدار**:
  `position.friday_close_utc=20.25`، `position.news_riskfree_buffer_points=0.20`،
  `engine.signal_valid_window_s=1200`، `watchlist_pullback_tolerance_points=0.50`،
  `ema_trend_setup_min_strength=0.70`، `qml_watchlist_min_atr=0.50`،
  `qml_watchlist_max_atr=2.5`، `watchlist_ttl_s=7200`، `bridge_error_threshold=3`.
- تست: `tests/test_exits_stage.py` (۲۹ تست) + هارنس دیفرنسیال روی ۴۰ هزار ورودی
  تصادفی ⇒ **صفر اختلاف** با کد قبلی.

### B1 — بک‌تست همان کد تصمیم زنده را اجرا می‌کند (کامیت `eab42f6`)
- `core/decide.py` (جدید، خالص، ۴۲۷ خط): `decide_entry(...)` مالک زنجیرهٔ تقدم
  (سیگنال کانال > پولبک واچ‌لیست > SMC > EMA-trend)، هرس بافر سیگنال با پنجرهٔ
  `signal_valid_window_s`، تریگر/ابطال واچ‌لیست، ثبت پیش‌دستانهٔ QML و ورودی‌های
  گیت (سشن/کول‌داون/هم‌زمانی). بدون I/O، بدون بریج، بدون لجر.
- `entry/hermes.py::_entry_loop` الان فقط I/O است؛ `entry/backtest.py` هم
  `decide_entry` + `core.exits` را صدا می‌زند. حذف‌شده‌ها: `_check_sl_tp` خصوصی،
  زنجیرهٔ breakeven/trailing/partial دست‌ساز، قاعدهٔ `ENTRY_WAIT_S` +
  `target_reached_before_entry`، مدل پر شدن با قیمت لیمیت (۱۷.۶٪ ورودها بیرون از
  بازهٔ کندل پر می‌شد!) و `HTF_WINDOW_BARS=600`.
- تست برابری: `tests/test_backtest_parity.py` (۸ تست) — `_entry_loop` واقعی با
  بریج تقلبی و ساعت قفل‌شده روی هر کندل، در برابر `Backtester.run` روی همان کندل‌ها:
  `decided_by`/طرح/جهت/ورود/SL/TP یکسان، خطوط لاگ تصمیم بایت‌به‌بایت یکسان،
  ورودی‌های تصمیم (واچ‌لیست فعال، سیگنال‌های در انتظار) یکسان + یک تست برای هر
  قاعدهٔ خروج + گارد اسکن سورس (قانون b233b: هیچ آستانهٔ literal برنگردد).

### دو اختلاف زنده↔بک‌تست که همین کار رو کرد
1. **b247 (حل شد، سمت زنده):** بک‌تست سیگنال را در صورت لمس TP/SL قبل از ورود باطل
   می‌کرد؛ دیمن هرگز چنین قاعده‌ای نداشت. اندازه‌گیری با حلقهٔ واقعی: دیمن سیگنال را
   اجرا می‌کند ⇒ بک‌تست هم اجرا می‌کند. تست قدیمی که قاعدهٔ فقط-بک‌تستری را pin
   می‌کرد برگشت و دلیلش مستند شد.
2. **عمق کندل‌های تایم‌بالا (باز، تصمیم با کاربر):** دیمن ۱۰۰ H1 / ۵۰ H4 می‌خواهد،
   ولی بک‌تست قدیمی تا ~۱۵۰ H1 از تجمیع ۶۰۰ کندل M15 می‌ساخت ⇒ تاریخچهٔ تایم‌بالای
   عمیق‌تر از آنچه زنده می‌بیند. روی همان ۳۰۰۰ کندل: `H1=100` ⇒ ۵۱ ترید / +۲۴۴.۰۲
   دلار ; `H1=200` ⇒ ۵۲ ترید / +۵۴۳.۲۰. **مقدار زنده عوض نشد**؛ عمق در یک ثابت
   (`core/decide.py::HTF_REQUEST_CANDLES`) است. بالا بردنش تغییر استراتژی است و
   به تفکیک OOS روی پنجره‌های مجزا (قانون اسکیل `trading-backtest-discipline`)
   نیاز دارد، نه به یک برد در نمونه.
- قبل/بعد روی همان ۳۰۰۰ کندل: **قدیم** ۶۳ ترید / +۵۵۹.۴۰ ⇒ **جدید** ۵۱ ترید / +۲۴۴.۰۲
  (ورودها الان روی کندل بعد از پاس خروج انجام می‌شوند، مثل دیمن). یعنی همهٔ عددهای
  سود قبلی — از جمله آن ۳۹۳۸ دلار — روی یک شبیه‌سازی غلط ساخته شده بودند.

### بک‌فیل ژورنال + قطع ریختن (کامیت `1d7328a`)
- ۱۰۰ پوزیشن بستهٔ بروکر که هیچ ردیف ژورنالی نداشتند بازسازی شد (`source='backfill'`،
  `r_multiple` در نبود ریسک = NULL نه صفر). ۱۰۰ ردیف، **+۱۰۴۷.۶۲ دلار**.
- ژورنال الان: ۳۷۱ ردیف، ۲۸۲ معتبر، `sum(pnl) valid = +۲۶۶.۷۸` (قبلاً −۷۸۰.۸۴) و
  برابر با خالص بروکر برای همان تیکت‌ها (اختلاف ۰.۰۰). `orphan_broker_positions: 0`.
- ریشهٔ ریختن: `_tracked_positions` در حافظه بود ⇒ هر بسته‌شدن در زمان خواب دیمن گم
  می‌شد. `entry/journal.py::reconcile_untracked_closed_positions` با watermark
  ماندگار + فراخوانی هر ۵ دقیقه در `_exit_loop`.
- تست: `tests/test_journal_backfill.py` (۱۸ تست).

### صداقت تست: باگ ۱۱ تایی که فقط جمعه‌ها ظاهر می‌شد (کامیت `d835e0b`, `1e2adc9`)
- `GatesEngine.evaluate(now_ts=0)` ساعت دیوار را می‌خواند و گیت `friday_cutoff` را
  روی آن می‌سنجد ⇒ بعد از ۱۹:۳۰ UTC جمعه ۱۱ تست می‌افتاد و بقیهٔ هفته سبز بود.
  ساعت گیت‌ها در تست قفل شد (`tests/_testclock.py`، چهارشنبه ۱۲:۰۰ UTC) — هم در
  pytest (فیکسچر `tests/conftest.py`) و هم در `unittest discover` (که conftest را
  بارگذاری نمی‌کند و `import conftest` هم به conftest ریشهٔ ریپو می‌خورد).
- `data/hermes.db-wal/-shm` از گیت بیرون آمد؛ ردیف‌های تازه فقط در WAL بودند ⇒ قبل از
  کامیت DB، `PRAGMA wal_checkpoint(TRUNCATE)` اجرا شد.

### وضعیت پایانی این دور
- سوئیت: **۳۶۴ تست سبز** (pytest)، `unittest discover`: ۵۱ تست OK، `verify_head`: OK.
- کامیت‌ها: `36e22b7` (B2)، `1d7328a` (بک‌فیل+A6+ساعت تست)، `d835e0b`، `eab42f6` (B1)،
  `1e2adc9`؛ همه روی `origin/arena/01a0bb32-hermes-trading`.
- دیمن با کد جدید ری‌استارت شد (بازار بسته، سشن ۲۲ UTC) و `active` است.
- **باز مانده:** بقیهٔ موارد P1/P2 (A6/A7/A8، B5/B7/B8/B9، D1/D2/D5/D6/D7، F4–F7) و
  تصمیم دربارهٔ `HTF_REQUEST_CANDLES`.
