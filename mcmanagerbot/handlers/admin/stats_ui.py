"""Statistics and the activity log."""
from __future__ import annotations

import csv
import io
import shutil
import time
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from ... import __version__
from ...context import AppContext
from ...core import jdate
from ...core.htmlutil import esc, join_fit
from ...core.perms import can
from ...core.utils import fmt_usd
from ...services import force_join
from ...services.tickets import KIND_ICON, KIND_NAME
from ...ui import ab, kb, show
from .guards import guard

router = guard(Router(name="admin-stats"), "stats")
log_router = guard(Router(name="admin-log"), "backup")     # owner only

async def stats_text(ctx: AppContext, now: int | None = None) -> str:
    db = ctx.db
    now = now or int(time.time())
    q = db.scalar
    users = await q("SELECT COUNT(*) FROM users WHERE last_seen>0", default=0)
    new24 = await q("SELECT COUNT(*) FROM users WHERE created_at>? AND last_seen>0", (now - 86400,), 0)
    new7 = await q("SELECT COUNT(*) FROM users WHERE created_at>? AND last_seen>0", (now - 7 * 86400,), 0)
    blocked = await q("SELECT COUNT(*) FROM users WHERE blocked=1", default=0)
    lines = ["📊 <b>آمار</b>", "",
             f"👥 کاربران: <b>{users}</b>  (امروز +{new24}، هفته +{new7}، مسدودکننده‌ی ربات: {blocked})", "",
             "📨 <b>گفتگوها</b> (منتظر پاسخ / پاسخ‌داده / بسته)"]
    counts = {(r["kind"], r["status"]): r["n"] for r in await db.fetchall(
        "SELECT kind, status, COUNT(*) AS n FROM tickets GROUP BY kind, status")}
    for kind, name in KIND_NAME.items():
        o, a, c = (counts.get((kind, st), 0) for st in ("open", "answered", "closed"))
        lines.append(f"• {KIND_ICON[kind]} {name}: {o} / {a} / {c}")
    for kind, title in (("donate", "💝 <b>دونیت</b> (تاییدشده)"), ("support", "💳 <b>درخواست‌های پرداخت</b> (تاییدشده)")):
        lines += ["", title]
        for label, secs in (("۲۴ ساعت اخیر", 86400), ("۷ روز", 7 * 86400), ("۳۰ روز", 30 * 86400), ("کل", None)):
            sql, params = "SELECT COALESCE(SUM(amount),0), COUNT(*) FROM pay_requests WHERE status='paid' AND kind=?", (kind,)
            if secs:
                sql, params = sql + " AND decided_at>?", (*params, now - secs)
            row = await db.fetchone(sql, params)
            lines.append(f"• {label}: {fmt_usd(row[0])} ({row[1]} مورد)")
        if kind == "donate":
            donors = await q("SELECT COUNT(DISTINCT user_id) FROM pay_requests WHERE status='paid' AND kind='donate'",
                             default=0)
            lines.append(f"• 🙏 تعداد حامیان: {donors}")
    pending = await q("SELECT COUNT(*) FROM pay_requests WHERE status='pending_review'", default=0)
    lines.append(f"• 🔎 در انتظار تایید: {pending}")
    return "\n".join(lines)


@router.callback_query(F.data == "adm:stats")
async def cb_stats(cb: CallbackQuery, ctx: AppContext, role: str | None = None) -> None:
    rows = [[ab("🔄 بروزرسانی", "adm:stats")]]
    if can(role, "backup"):
        rows.append([ab("📥 خروجی CSV", "adm:csv")])
    rows.append([ab("🔙 بازگشت", "adm:home")])
    await show(cb, await stats_text(ctx), kb(*rows))


@log_router.callback_query(F.data == "adm:csv")
async def cb_csv_menu(cb: CallbackQuery, ctx: AppContext) -> None:
    await show(cb, "📥 <b>خروجی CSV (سازگار با اکسل و فارسی)</b>\nکدام گزارش را می‌خواهید؟",
               kb([ab("💳 گزارش پرداخت‌ها", "adm:csv:pay"), ab("👥 گزارش کاربران", "adm:csv:users")],
                  [ab("🔙 بازگشت", "adm:stats")]))


_CSV_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(val: object) -> object:
    """Neutralize spreadsheet formula injection (Excel / Calc) on user-controlled strings."""
    if isinstance(val, str):
        s = val.lstrip(" ")
        if s and s[0] in _CSV_FORMULA:
            return "'" + val
    return val


CSV_PAGE = 5000                     # rows read from the database at a time


async def _pages(ctx: AppContext, sql: str):
    """The rows of `sql` (… WHERE id>? ORDER BY id LIMIT ?) page by page, so a large table is never read at once."""
    last = -1
    while True:
        rows = await ctx.db.fetchall(sql, (last, CSV_PAGE))
        if not rows:
            return
        for r in rows:
            yield r
        last = rows[-1]["id"]
        if len(rows) < CSV_PAGE:
            return


async def build_csv(ctx: AppContext, kind: str) -> tuple[bytes | None, str]:
    """(file, name) of the report; gzip-compressed (.csv.gz) when it would be too large for Telegram, None when even
    that is too large."""
    import asyncio
    import gzip
    from ...services.backup import TG_LIMIT
    buf = io.StringIO()
    w = csv.writer(buf)
    stamp = time.strftime("%Y%m%d-%H%M")
    if kind == "pay":
        name = f"payments-{stamp}.csv"
        w.writerow(["id", "kind", "user_id", "amount_usd", "status", "network", "ticket_id", "created_at", "decided_at"])
        async for r in _pages(ctx, "SELECT * FROM pay_requests WHERE id>? ORDER BY id LIMIT ?"):
            w.writerow([_csv_safe(x) for x in (
                r["id"], r["kind"], r["user_id"], r["amount"], r["status"], r["wallet_network"] or "",
                r["ticket_id"] or "", jdate.fmt(r["created_at"], ctx.tz),
                jdate.fmt(r["decided_at"], ctx.tz) if r["decided_at"] else "",
            )])
    else:
        name = f"users-{stamp}.csv"
        w.writerow(["id", "username", "first_name", "banned", "blocked", "created_at", "last_seen"])
        async for r in _pages(ctx, "SELECT * FROM users WHERE id>? ORDER BY id LIMIT ?"):
            w.writerow([_csv_safe(x) for x in (
                r["id"], r["username"] or "", r["first_name"], r["banned"], r["blocked"],
                jdate.fmt(r["created_at"], ctx.tz) if r["created_at"] else "",
                jdate.fmt(r["last_seen"], ctx.tz) if r["last_seen"] else "",
            )])
    data = buf.getvalue().encode("utf-8-sig")
    if len(data) <= TG_LIMIT:
        return data, name
    packed = await asyncio.to_thread(gzip.compress, data, 6)
    return (packed, name + ".gz") if len(packed) <= TG_LIMIT else (None, name)


@log_router.callback_query(F.data.regexp(r"^adm:csv:(pay|users)$"))
async def cb_csv_download(cb: CallbackQuery, ctx: AppContext) -> None:
    kind = cb.data.split(":")[2]
    data, name = await build_csv(ctx, kind)
    back = kb([ab("🔙 بازگشت", "adm:csv")])
    if data is None:
        return await show(cb, "⚠️ این گزارش حتی فشرده‌شده هم از حد ارسال فایل در تلگرام (۵۰ مگابایت) بزرگ‌تر است.",
                          back)
    await cb.bot.send_document(cb.from_user.id, BufferedInputFile(data, name),
                               caption="📥 خروجی CSV پرداخت‌ها" if kind == "pay" else "📥 خروجی CSV کاربران")
    await ctx.audit(cb.from_user.id, f"csv_{kind}")
    await show(cb, ("✅ فایل گزارش پرداخت‌ها ارسال شد." if kind == "pay" else "✅ فایل گزارش کاربران ارسال شد.")
               + ("\n<i>فایل بزرگ بود و فشرده (.gz) ارسال شد.</i>" if name.endswith(".gz") else ""), back)


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n:.1f} GB"


def _fmt_uptime(seconds: int) -> str:
    s = max(0, int(seconds))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, _ = divmod(s, 60)
    parts = []
    if d:
        parts.append(f"{d} روز")
    if h:
        parts.append(f"{h} ساعت")
    parts.append(f"{m} دقیقه")
    return " و ".join(parts)


async def health_text(ctx: AppContext) -> str:
    now = int(time.time())
    db_path = Path(ctx.db.path)
    if ctx.db.path != ":memory:" and db_path.exists():
        db_size = _fmt_bytes(db_path.stat().st_size)
        usage = shutil.disk_usage(db_path.parent)
        used_pct = int(usage.used * 100 / usage.total) if usage.total else 0
        disk_line = f"💾 دیسک: {_fmt_bytes(usage.free)} آزاد ({used_pct}% پر)"
    else:
        db_size, disk_line = "memory", "💾 دیسک: —"
    groups_active = await ctx.db.scalar("SELECT COUNT(*) FROM groups WHERE active=1", default=0)
    tracked_n = await ctx.db.scalar("SELECT COUNT(*) FROM tracked", default=0)
    fsm_n = await ctx.db.scalar("SELECT COUNT(*) FROM fsm", default=0)
    gh_line = "🐙 گیت‌هاب: غیرفعال"
    if ctx.github is not None and ctx.github.token():
        q = ctx.github.client.quota
        q_str = f"{q.remaining}/{q.limit}" if q.limit else "—"
        gh_line = f"🐙 گیت‌هاب: {'⏸ متوقف' if ctx.settings.get('gh_paused') else '🟢 فعال'} · سهمیه API: {q_str}"
    fj_err = len(force_join.errors)
    from ...services import scheduler
    from .broadcast_ui import RUNNING, scheduled

    def ago(ts: int) -> str:
        return f"{_fmt_uptime(now - ts)} پیش" if ts else "هنوز نه"

    if ctx.github is not None and ctx.github.token():
        repo_errors = await ctx.db.scalar("SELECT COUNT(*) FROM gh_repos WHERE last_error<>''", default=0)
        gh_line += f"\n   آخرین بررسی: {ago(ctx.github.last_loop)}" + (f" · ⚠️ {repo_errors} ریپو با خطا" if repo_errors else "")
    backup_line = ("💾 بکاپ روزانه: خاموش" if not ctx.settings.get("backup_daily")
                   else f"💾 آخرین بکاپ روزانه: {ago(ctx.settings.get('last_backup_ok', 0))}")
    tick = scheduler.LAST_TICK["at"]
    tick_line = f"⏲ زمان‌بند: {'✅' if tick and now - tick < 5 * scheduler.TICK_SECONDS else '⚠️'} آخرین اجرا {ago(tick)}"
    captchas = await ctx.db.scalar("SELECT COUNT(*) FROM group_captcha", default=0)
    sch = scheduled(ctx)
    bc_line = ("📢 ارسال همگانی: 🚀 در حال ارسال" if RUNNING["on"] else
               f"📢 ارسال همگانی زمان‌بندی‌شده: {jdate.fmt(sch['at'], ctx.tz)}" if sch else "📢 ارسال همگانی: —")
    lines = [
        f"🩺 <b>سلامت سیستم</b>  (v{esc(__version__)})", "",
        f"⏱ آپتایم: <b>{_fmt_uptime(now - ctx.started_at)}</b>",
        f"🗄 حجم دیتابیس: <b>{db_size}</b>",
        disk_line,
        f"👥 گروه‌های فعال: <b>{groups_active}</b> · پیام‌های ردیابی‌شده: {tracked_n} · FSM فعال: {fsm_n}",
        f"🤖 کپچاهای در انتظار: {captchas}",
        backup_line,
        tick_line,
        bc_line,
        gh_line,
        f"📣 خطای عضویت اجباری: {'⚠️ ' + str(fj_err) if fj_err else '✅ ندارد'}",
    ]
    return "\n".join(lines)


@log_router.callback_query(F.data == "adm:health")
async def cb_health(cb: CallbackQuery, ctx: AppContext) -> None:
    await show(cb, await health_text(ctx), kb([ab("🔄 بروزرسانی", "adm:health")], [ab("🔙 بازگشت", "adm:c:sys")]))


@log_router.message(Command("health"))
async def cmd_health(msg: Message, ctx: AppContext) -> None:
    await show(msg, await health_text(ctx), kb([ab("🔄 بروزرسانی", "adm:health")], [ab("🔙 بازگشت", "adm:c:sys")]))


@log_router.callback_query(F.data == "adm:log")
async def cb_log(cb: CallbackQuery, ctx: AppContext) -> None:
    rows = await ctx.db.fetchall(
        "SELECT a.*, u.first_name FROM audit_log a LEFT JOIN users u ON u.id=a.user_id ORDER BY a.id DESC LIMIT 25")
    lines = ["📜 <b>لاگ فعالیت (۲۵ مورد آخر)</b>", ""]
    for r in rows:
        who = esc(r["first_name"] or r["user_id"]) if r["user_id"] else "سیستم"
        lines.append(f"{jdate.fmt(r['ts'], ctx.tz)} • {who} • <code>{esc(r['action'])}</code> {esc(r['detail'])}")
    if not rows:
        lines.append("<i>خالی است.</i>")
    await show(cb, join_fit(lines, 3900), kb([ab("🔙 بازگشت", "adm:c:sys")]))
