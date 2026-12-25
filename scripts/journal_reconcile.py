#!/usr/bin/env python3
"""scripts/journal_reconcile.py — تطبیق روزانه‌ی ژورنال با حساب بروکر (A5)

چه کاری می‌کند؟
  برای هر روز UTC:
      balance_delta = تغییر «موجودی» حساب (از equity_snapshots دیمن)
      journal_pnl   = sum(pnl) ردیف‌های معتبر ژورنال (is_valid = 1)
      gap           = balance_delta - journal_pnl
  اگر |gap| از آستانه بیشتر باشد، هشدار داده می‌شود (تلگرام ops + فایل در
  data/ops/). شکاف یعنی یکی از این‌ها:
      * پوزیشنی در بروکر بسته شده که در ژورنال ردیفی ندارد،
      * برداشت/واریز یا جریمه/کمیسیون خارج از معاملات،
      * ردیف ژورنال با pnl اشتباه (همان چیزی که در ترمیم ۲۰۲۶۱۲۲۵ درست شد).

اگر اسنپ‌شات دیل‌های بروکر (`data/ops/broker_deals_20261225.json`) موجود باشد،
`deals_pnl` هر روز هم محاسبه می‌شود تا معلوم شود شکاف از «ژورنال ناقص» است یا
«جریان نقدی حساب».

غیرمرگبار (non-fatal) است: هر خطایی لاگ می‌شود، خروجی در data/ops/ می‌نشیند و
خروج با کد ۰ انجام می‌شود تا هیچ زنجیره‌ی cron/مانیتورینگی نشکند.

اجرا (پیشنهاد: روزی یک‌بار، ۰۰:۱۵ UTC):
    .venv/bin/python scripts/journal_reconcile.py --days 30

cron (اختیار کاربر):
    15 0 * * * cd /home/ai/hermes-trading && .venv/bin/python scripts/journal_reconcile.py >> logs/journal_reconcile.log 2>&1
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from entry.journal import broker_to_utc, has_validity_column  # noqa: E402

DB_PATH = ROOT / "data" / "hermes.db"
OPS_DIR = ROOT / "data" / "ops"
DEALS_SNAPSHOT = OPS_DIR / "broker_deals_20261225.json"
STATE_PATH = OPS_DIR / "journal_reconcile_state.json"
HISTORY_PATH = OPS_DIR / "journal_reconcile_history.jsonl"
DEFAULT_THRESHOLD = 25.0


def day_bounds(day: datetime) -> tuple[float, float]:
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def balance_at(con, ts: float) -> float | None:
    """آخرین موجودی حساب پیش از لحظه‌ی ts (از equity_snapshots دیمن)."""
    row = con.execute(
        "SELECT balance FROM equity_snapshots WHERE ts < ? ORDER BY ts DESC LIMIT 1", (ts,)
    ).fetchone()
    return float(row[0]) if row and row[0] is not None else None


def snapshots_in(con, start: float, end: float) -> int:
    row = con.execute(
        "SELECT count(*) FROM equity_snapshots WHERE ts >= ? AND ts < ?", (start, end)
    ).fetchone()
    return int(row[0]) if row else 0


def journal_pnl_for_day(con, start: float, end: float) -> tuple[float, int]:
    """sum(pnl) و تعداد ردیف‌های «معتبر» ژورنال در یک روز UTC (A4)."""
    vf = " AND is_valid = 1" if has_validity_column(con) else " AND source != 'history'"
    row = con.execute(
        f"SELECT coalesce(sum(pnl), 0), count(*) FROM trades "
        f"WHERE closed_at >= ? AND closed_at < ?{vf}",
        (start, end),
    ).fetchone()
    return (round(float(row[0] or 0.0), 2), int(row[1] or 0))


def deals_pnl_by_day(deals: list[dict]) -> dict[str, float]:
    """سود خالص دیل‌های خروج بروکر به تفکیک روز UTC (ساعت بروکر → UTC)."""
    out: dict[str, float] = {}
    for d in deals or []:
        try:
            if int(d.get("entry", 1) or 0) not in (1, 3):
                continue
            ts = broker_to_utc(float(d.get("time") or 0))
        except (TypeError, ValueError):
            continue
        if ts <= 0:
            continue
        key = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
        net = (float(d.get("profit") or 0) + float(d.get("swap") or 0)
               + float(d.get("commission") or 0))
        out[key] = round(out.get(key, 0.0) + net, 2)
    return out


def load_deals() -> list[dict]:
    if not DEALS_SNAPSHOT.exists():
        return []
    try:
        data = json.loads(DEALS_SNAPSHOT.read_text(encoding="utf-8"))
        return data.get("deals", data) if isinstance(data, dict) else data
    except Exception:
        return []


def notify_ops(message: str, *, enabled: bool = True) -> bool:
    """ارسال هشدار با همان مسیر notifier/telegram.py که اسکریپت‌های ops استفاده
    می‌کنند. هرگز استثنا پرتاب نمی‌کند."""
    if not enabled:
        return False
    try:
        try:
            from core.net_dns import install as _install_dns_pin  # type: ignore

            _install_dns_pin()
        except Exception:
            pass
        from env_loader import load_dotenv

        load_dotenv(ROOT / ".env")
        from notifier.telegram import send_ops

        return bool(send_ops(message))
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] ارسال هشدار تلگرام ناموفق بود (غیرمرگبار): {exc}")
        return False


def reconcile(db_path: Path, days: int, threshold: float, *,
              today: datetime | None = None) -> dict:
    """محاسبه‌ی تطبیق روزانه. خروجی: دیکشنری گزارش (بدون ارسال هشدار)."""
    today = today or datetime.now(timezone.utc)
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        deals_by_day = deals_pnl_by_day(load_deals())
        rows = []
        for i in range(days, -1, -1):
            day = (today - timedelta(days=i)).replace(
                hour=0, minute=0, second=0, microsecond=0)
            start, end = day_bounds(day)
            b_start = balance_at(con, start)
            # امروز نیمه‌کاره است: انتهای بازه = آخرین اسنپ‌شات موجود
            b_end = balance_at(con, float("inf") if i == 0 else end)
            journal_pnl, n_trades = journal_pnl_for_day(con, start, end)
            snaps = snapshots_in(con, start, end)
            if b_start is None or b_end is None:
                balance_delta = None
                gap = None
                deals_pnl = None
            else:
                balance_delta = round(b_end - b_start, 2)
                gap = round(balance_delta - journal_pnl, 2)
                deals_pnl = deals_by_day.get(day.strftime("%Y-%m-%d"))
            rows.append({
                "date": day.strftime("%Y-%m-%d"),
                "partial_day": bool(i == 0),
                "balance_start": b_start,
                "balance_end": b_end,
                "balance_delta": balance_delta,
                "journal_pnl": journal_pnl,
                "journal_trades": n_trades,
                "deals_pnl": deals_pnl,
                "gap": gap,
                "gap_vs_deals": (round(balance_delta - deals_pnl, 2)
                                 if (balance_delta is not None and deals_pnl is not None)
                                 else None),
                "snapshots": snaps,
                "ok": bool(gap is not None and abs(gap) <= threshold),
            })
    finally:
        con.close()

    alerts = [
        r for r in rows
        if r["gap"] is not None and abs(r["gap"]) > threshold and not r["partial_day"]
    ]
    return {
        "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "db": str(db_path),
        "days": days,
        "threshold": threshold,
        "rows": rows,
        "alerts": alerts,
        "total_gap": round(sum(r["gap"] or 0.0 for r in rows if r["gap"] is not None), 2),
        "total_journal_pnl": round(sum(r["journal_pnl"] for r in rows), 2),
    }


def load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: dict) -> None:
    try:
        OPS_DIR.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=1),
                              encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] ذخیره‌ی state ناموفق بود: {exc}")


def format_alerts(alerts: list[dict], threshold: float) -> str:
    lines = [f"⚠️ *تطبیق ژورنال با حساب — {len(alerts)} روز شکاف دارد*",
             f"(آستانه: ${threshold:g})", ""]
    for r in alerts[:10]:
        lines.append(
            f"• {r['date']}: موجودی {r['balance_delta']:+.2f} در برابر ژورنال "
            f"{r['journal_pnl']:+.2f} ({r['journal_trades']} معامله) → شکاف {r['gap']:+.2f}"
            + (f" | دیل‌های بروکر {r['deals_pnl']:+.2f}" if r["deals_pnl"] is not None else "")
        )
    if len(alerts) > 10:
        lines.append(f"… و {len(alerts) - 10} روز دیگر (جزئیات در data/ops/)")
    lines.append("")
    lines.append("شکاف = یا ردیف ژورنال جا افتاده، یا برداشت/واریز خارج از معاملات.")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="تطبیق روزانه‌ی ژورنال با موجودی حساب")
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    ap.add_argument("--no-alert", action="store_true", help="هیچ پیامی به تلگرام نفرست")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"[error] دیتابیس پیدا نشد: {db_path}")
        return 1

    try:
        report = reconcile(db_path, args.days, args.threshold)
    except Exception as exc:  # noqa: BLE001 — غیرمرگبار
        print(f"[error] تطبیق ناموفق بود (غیرمرگبار): {exc}")
        return 0

    state = load_state()
    alerted = state.setdefault("alerted", {})
    fresh = [
        a for a in report["alerts"]
        if alerted.get(a["date"]) != round(a["gap"], 2)
    ]
    report["alerts_new"] = len(fresh)
    report["alert_sent"] = False

    if fresh:
        msg = format_alerts(fresh, args.threshold)
        sent = notify_ops(msg, enabled=not args.no_alert)
        report["alert_sent"] = sent
        # فقط وقتی هشدار واقعاً ارسال شد، در state ثبت می‌شود؛ وگرنه در اجرای
        # بعدی (مثلاً وقتی تلگرام برمی‌گردد) دوباره تلاش می‌شود.
        if sent:
            for a in fresh:
                alerted[a["date"]] = round(a["gap"], 2)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    OPS_DIR.mkdir(parents=True, exist_ok=True)
    out = OPS_DIR / f"journal_reconcile_{stamp}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    with HISTORY_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "ran_at": report["ran_at"], "alerts": len(report["alerts"]),
            "alerts_new": report["alerts_new"], "threshold": report["threshold"],
            "total_gap": report["total_gap"],
            "days": [{k: r[k] for k in ("date", "balance_delta", "journal_pnl", "gap")}
                     for r in report["rows"] if r["gap"] is not None],
        }, ensure_ascii=False) + "\n")
    state["last_run"] = report["ran_at"]
    save_state(state)

    if not args.quiet:
        print(f"تطبیق {args.days} روز — شکاف کل: {report['total_gap']:+.2f}$ | "
              f"روزهای مشکوک: {len(report['alerts'])} (جدید: {report['alerts_new']}) | "
              f"هشدار ارسال شد: {report['alert_sent']}")
        for r in report["rows"]:
            if r["gap"] is None:
                continue
            flag = "  " if r["ok"] else "!!"
            print(f"{flag} {r['date']}  balanceΔ={r['balance_delta']:>9.2f}  "
                  f"journal={r['journal_pnl']:>9.2f}  gap={r['gap']:>9.2f}  "
                  f"trades={r['journal_trades']:<3} snaps={r['snapshots']}")
        print(f"→ گزارش: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
