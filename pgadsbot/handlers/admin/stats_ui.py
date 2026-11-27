"""Statistics and the activity log."""
from __future__ import annotations

import time

from aiogram import F, Router
from aiogram.types import CallbackQuery

from ...context import AppContext
from ...core import jdate
from ...core.htmlutil import esc
from ...core.utils import fmt_usd
from ...ui import ab, kb, show
from .guards import guard

router = guard(Router(name="admin-stats"), "stats")
log_router = guard(Router(name="admin-log"), "backup")     # owner only

PAID = "('awaiting_ad','ad_review','ad_ready','publishing','active','finished')"


async def stats_text(ctx: AppContext, now: int | None = None) -> str:
    db = ctx.db
    now = now or int(time.time())
    q = db.scalar
    users = await q("SELECT COUNT(*) FROM users", default=0)
    new24 = await q("SELECT COUNT(*) FROM users WHERE created_at>?", (now - 86400,), 0)
    new7 = await q("SELECT COUNT(*) FROM users WHERE created_at>?", (now - 7 * 86400,), 0)
    blocked = await q("SELECT COUNT(*) FROM users WHERE blocked=1", default=0)
    rev = {}
    for label, secs in (("today", 86400), ("7d", 7 * 86400), ("30d", 30 * 86400), ("all", None)):
        sql = f"SELECT COALESCE(SUM(total),0) FROM orders WHERE status IN {PAID}"
        params: tuple = ()
        if secs:
            sql += " AND decided_at>?"
            params = (now - secs,)
        rev[label] = await q(sql, params, 0)
    cnt = {s: await q("SELECT COUNT(*) FROM orders WHERE status=?", (s,), 0) for s in
           ("pending_review", "awaiting_ad", "active", "finished", "rejected", "cancelled")}
    paid_n = await q(f"SELECT COUNT(*) FROM orders WHERE status IN {PAID}", default=0)
    return "\n".join([
        "📊 <b>آمار</b>", "",
        f"👥 کاربران: <b>{users}</b>  (امروز +{new24}، هفته +{new7}، مسدودکننده‌ی ربات: {blocked})", "",
        "💰 <b>درآمد</b> (سفارش‌های تاییدشده)",
        f"• ۲۴ ساعت اخیر: {fmt_usd(rev['today'])}", f"• ۷ روز: {fmt_usd(rev['7d'])}",
        f"• ۳۰ روز: {fmt_usd(rev['30d'])}", f"• کل: <b>{fmt_usd(rev['all'])}</b>  ({paid_n} سفارش)", "",
        "📥 <b>سفارش‌ها</b>",
        f"• در انتظار تایید: {cnt['pending_review']}", f"• منتظر متن تبلیغ: {cnt['awaiting_ad']}",
        f"• 🟢 فعال: {cnt['active']}", f"• 🏁 پایان‌یافته: {cnt['finished']}",
        f"• رد شده: {cnt['rejected']}  |  لغو شده: {cnt['cancelled']}"])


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
