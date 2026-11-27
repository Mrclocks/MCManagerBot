"""Periodic check of the bot's rights in the publish destinations and the archive, so admins hear about a
problem (bot removed, delete right taken away...) BEFORE an ad fails to publish or to be removed."""
from __future__ import annotations

import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from ..context import AppContext
from ..core.htmlutil import esc
from ..ui import send

log = logging.getLogger("mcmanagerbot.health")


async def chat_problem(bot: Bot, chat_id: int, *, need_delete: bool) -> str | None:
    """None if the bot can work in the chat, else a short human description of what is missing."""
    try:
        me = await bot.me()
        chat = await bot.get_chat(chat_id)
        m = await bot.get_chat_member(chat_id, me.id)
    except TelegramAPIError as e:
        return f"دسترسی به چت ممکن نیست ({esc(str(e))[:80]})"
    if m.status == "creator":
        return None
    if m.status != "administrator":
        return "ربات ادمین نیست"
    missing = []
    if getattr(chat, "type", "") == "channel" and getattr(m, "can_post_messages", False) is not True:
        missing.append("ارسال پیام")
    if need_delete and getattr(m, "can_delete_messages", False) is not True:
        missing.append("حذف پیام")
    return ("نیاز به دسترسی: " + "، ".join(missing)) if missing else None


async def targets(ctx: AppContext) -> list[tuple[str, str, int, bool]]:
    """(key, label, chat_id, need_delete) of every chat the bot must be able to work in."""
    out = [(f"dst:{r['id']}", f"مقصد «{r['name']}»", r["chat_id"], True)
           for r in await ctx.db.fetchall("SELECT * FROM destinations WHERE enabled=1")]
    arc = int(ctx.settings.get("archive_chat_id") or 0)
    if arc:
        out.append(("archive", f"آرشیو «{ctx.settings.get('archive_title') or arc}»", arc, False))
    return out


async def run(bot: Bot, ctx: AppContext, *, notify: bool = True) -> list[tuple[str, str | None]]:
    """Check every target now; alert admins about new problems and recoveries. Returns (label, problem)."""
    old: dict = dict(ctx.settings.get("health_state") or {})
    new: dict = {}
    report, alerts, fixed = [], [], []
    for key, label, chat_id, need_delete in await targets(ctx):
        problem = await chat_problem(bot, chat_id, need_delete=need_delete)
        new[key] = {"label": label, "problem": problem or ""}
        report.append((label, problem))
        before = (old.get(key) or {}).get("problem", "")
        if problem and problem != before:
            alerts.append(f"• {esc(label)}: {problem}")
        elif not problem and before:
            fixed.append(f"• {esc(label)}")
    await ctx.settings.set("health_state", new)
    await ctx.settings.set("health_last_ts", int(time.time()))
    if notify and (alerts or fixed):
        text = ""
        if alerts:
            text += "🩺 <b>مشکل در دسترسی ربات</b>\n" + "\n".join(alerts) + \
                    "\n\nتا رفع مشکل ممکن است تبلیغ‌ها منتشر یا حذف نشوند. (پنل ← انتشار تبلیغ)"
        if fixed:
            text += ("\n\n" if text else "") + "✅ <b>مشکل دسترسی برطرف شد</b>\n" + "\n".join(fixed)
        for admin in await ctx.admin_ids("settings"):
            await send(bot, admin, text, kind="keep" if alerts else "notice", ttl=None if alerts else 86400)
    return report


async def periodic(bot: Bot, ctx: AppContext, now: int) -> None:
    hours = ctx.settings.get("health_check_hours")
    if not hours or now - ctx.settings.get("health_last_ts", 0) < hours * 3600:
        return
    await run(bot, ctx)


def known_problems(ctx: AppContext) -> list[str]:
    """Problems found by the last check (shown on top of the admin panel)."""
    return [f"{esc(v['label'])}: {v['problem']}" for v in (ctx.settings.get("health_state") or {}).values()
            if isinstance(v, dict) and v.get("problem")]
