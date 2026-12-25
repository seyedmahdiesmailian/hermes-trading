# docs/archive/ — گزارش‌های بایگانی‌شده

بایگانی در ۲۰۲۶-۱۲-۲۵ (آیتم **F8** در `docs/FIX_BACKLOG.md`).
هیچ فایلی حذف نشده — فقط از `docs/` به اینجا منتقل شده. مسیرهای نسبی داخل
همین پوشه همچنان معتبر است (ارجاع‌های بین این گزارش‌ها به همان فایل‌های بایگانی‌شده اشاره می‌کنند).

## چرا بایگانی شدند

همه‌ی این‌ها **گزارش لحظه‌ای** یک فاز یا یک مایل‌استون‌اند و وضعیت‌شان با نصب فعلی
نمی‌خواند: از ماژول‌هایی حرف می‌زنند که دیگر وجود ندارند (`engines/`,
`hermes_runtime.py`, `database/schema.sql`, `brain/`, `position_daemon.py`,
`signal_daemon.py`) یا از سرویس‌هایی که خاموش‌اند
(`hermes-position-v2`, `hermes-signal-v2`). هیچ‌کدام از فایل‌های کد یا تست به آن‌ها
ارجاع نمی‌دهند (تأیید‌شده: grep روی کل ریپو، ۲۰۲۶-۱۲-۲۵).

## مستندات معتبر و جاری (در `docs/` بمانید)

| فایل | نقش |
|---|---|
| `docs/FIX_BACKLOG.md` | **دفتر کار فعلی** — بدهی‌های فنی باز/بسته (اندازه‌گیری‌های ۲۵ دسامبر) |
| `docs/DEPLOY.md` | **مرجع راه‌اندازی/DR** — نصب واقعی: یک `hermes-daemon.service` + کرون |
| `docs/ARCHITECTURE.md` | سند طراحی: «یک پروسه، یک حلقه، یک حقیقت» |
| `docs/HERMES_FULL_SYSTEM_ARCHITECTURE.md` | نقشهٔ کل سیستم (ارجاع‌شده در FIX_BACKLOG C6) |
| `docs/AUTOPILOT.md` | چرخهٔ خودگردان شبانه (`scripts/autopilot.sh`) |
| `docs/PHASE0_MASTER_AUDIT_2026_10_28.md` | آخرین ممیزی کامل پیش از FIX_BACKLOG (snapshot تاریخی) |

⚠️ در آن ممیزی ۲۰۲۶-۱۰-۲۸ آدرس‌ها/وضعیت‌های قدیمی مانده (IP قبل از استاتیک‌شدن،
`hermes-position-v2`). مرجع واقعی آدرس‌ها `FIX_BACKLOG` (S0-1، F3) و `.env` است.

بیرون از `docs/`: `README.md`، `PROGRESS.md`، `ops/README.md`، `ops/systemd/dead/README.md`
هم به‌روز شده‌اند.

## چه چیزی بایگانی شد (۳۴ فایل)

### گزارش‌های «وضعیت/تحویل/راه‌اندازی» V2 (اکتبر ۸–۹) — سیستم V2 هرگز جای V1 را نگرفت
| فایل | موضوع |
|---|---|
| `COMPLETE_STATUS_REPORT.md` | گزارش وضعیت Hermes Trading V2 (۲۰۲۶-۱۰-۰۸) |
| `FINAL_COMPLETE_REPORT.md` | گزارش جامع نهایی سیستم |
| `FINAL_DELIVERY_REPORT.md` | گزارش تحویل نهایی (۲۰۲۶-۱۰-۰۸) |
| `FINAL_SUMMARY.md` | خلاصهٔ تکمیل مهاجرت V1→V2 |
| `LAUNCH_REPORT.md` | اعلام راه‌اندازی V2 (۲۰۲۶-۱۰-08) |
| `PRODUCTION_READY_SYSTEM.md` | «آماده تولید» (فهرست ارجاع به گزارش‌های دیگر) |
| `OPTIMIZATION_REPORT.md` | ارتقای Enterprise |
| `ML_INTEGRATION_REPORT.md` | ادغام ML heuristic (۲۰۲۶-۱۰-۰۹) |
| `DASHBOARD_FIX.md` | فیکس ربات‌های Dashboard/Account |
| `MIGRATION_V1_V2.md` | نگاشت مهاجرت V1→V2 |
| `ARCHITECTURE_V2_DESIGN.md` | طراحی Clean Architecture برای `brain/` (پوشه حذف شد) |
| `SQLITE_REPOSITORY_MAPPING.md` | نقشهٔ Repository روی `database/schema.sql` (پوشه حذف شد) |
| `WP4_SQLITE_STORE.md` | آینهٔ SQLite در `engines/store.py` (پوشه حذف شد) |

### گزارش‌های «فاز صفر» (سپتامبر–اکتبر)
| فایل | موضوع |
|---|---|
| `FAZ0_REPORT.md` | فاز صفر: معماری، ممیزی، نقشه راه |
| `FAZ0_ARCHITECTURE_REPORT.md` | فاز صفر: معماری و ممیزی |
| `FAZ0_FINAL_REPORT.md` | فاز صفر: جمع‌بندی و ادامهٔ مسیر |
| `FAZ0_SYSTEM_AUDIT.md` | شناخت کامل سیستم V1 (۳۱ ماژول) |
| `FAZ0_VERIFICATION_20260919.md` | بازبینی تجربی ۲۰۲۶-۰۹-۱۹ |
| `PHASE_ZERO_ANALYSIS.md` | تحلیل جامع معماری (V1/V2) |
| `PHASE0_REPORT_2026_10_15.md` | بازبینی ۲۰۲۶-۱۰-۱۵ |
| `REAL_STATUS_REPORT_2026_10_15.md` | «وضعیت واقعی» همان روز |
| `FAZ123_FIXES.md` | اصلاحات فاز ۱ تا ۳ |
| `MASTER_ROADMAP_2026_10_15.md` | نقشه راه ۶ فاز (منسوخ؛ نقشهٔ جاری در `ROADMAP.md` ریشه) |
| `PROFIT_ROADMAP.md` | پیشنهادهای سودآوری ۲۰۲۶-۰۹-۱۹ |
| `V1_LOGIC_EXTRACTION.md` | استخراج گیت‌های ایمنی از `legacy_v1/` (حذف شد) |

### گزارش‌های ریزِ فاز ۱/۲ (۲۰۲۶-۱۰-۱۵) — refactor `engines/*` که اکنون `core/*` است
`PHASE1_PLAN.md`, `PHASE1_COMPLETE.md`, `PHASE1_CONTEXT.md`, `PHASE1_LEARNING.md`,
`PHASE1_RISK.md`, `PHASE1_SMC.md`, `PHASE2_INTEGRATION.md`, `PHASE2_WIRING_PLAN.md`,
`PHASE2_1_COMPLETE.md`

### بایگانی‌شده با نام `*REPORT*.md`
`COMPLETE_STATUS_REPORT.md`, `FAZ0_ARCHITECTURE_REPORT.md`, `FAZ0_FINAL_REPORT.md`,
`FAZ0_REPORT.md`, `FINAL_COMPLETE_REPORT.md`, `FINAL_DELIVERY_REPORT.md`,
`LAUNCH_REPORT.md`, `ML_INTEGRATION_REPORT.md`, `OPTIMIZATION_REPORT.md`,
`PHASE0_REPORT_2026_10_15.md`, `REAL_STATUS_REPORT_2026_10_15.md` (۱۱ فایل — نه ۳۵
فایل ادعاشده در F8؛ الگوی `*REPORT*.md` فقط ۱۱ تطبیق داشت، پس بایگانی با معیار
«گزارش منسوخ» انجام شد نه با معیار نام).

## عمداً دست‌نخورده (بیرون از دامنهٔ این آرشیو)

این‌ها در ریشهٔ ریپو هستند و در این آیتم منتقل نشدند:
`ROADMAP.md`، `README_V2.md`، `ANALYSIS_FINAL.md`، `SUMMARY_2026-10-15.md`.
همچنین `archive/` ریشه (کد قدیمی V1، ~۱۴۳ هزار خط) در FIX_BACKLOG B9 ثبت شده و
جداگانه تصمیم‌گیری می‌شود.
