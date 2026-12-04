"""Statistics and the activity log."""
from __future__ import annotations

import time

from aiogram import F, Router
from aiogram.types import CallbackQuery

from ...context import AppContext
from ...core import jdate
from ...core.htmlutil import esc
from ...core.utils import fmt_usd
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
async def cb_stats(cb: CallbackQuery, ctx: AppContext) -> None:
    await show(cb, await stats_text(ctx), kb([ab("🔄 بروزرسانی", "adm:stats")], [ab("🔙 بازگشت", "adm:home")]))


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
    await show(cb, "\n".join(lines)[:3900], kb([ab("🔙 بازگشت", "adm:c:sys")]))
