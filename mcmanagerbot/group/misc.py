"""Help, ids, admin list, reports and a summary of the group's settings."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from ..context import AppContext
from ..core.htmlutil import esc
from .common import (MODE_FA, PREFIX, forget_admins, groups, human_duration, mention, reply, require,
                     sender_is_admin, target)

router = Router(name="group-misc")

HELP = """🛡 <b>راهنمای مدیریت گروه</b>
دستورها با <code>/</code> یا <code>!</code> کار می‌کنند. «کاربر» = ریپلای روی پیامش، یا @یوزرنیم، یا آیدی عددی.

👮 <b>مدیریت اعضا</b>
<code>/ban</code> · <code>/tban کاربر 1d</code> · <code>/unban</code> · <code>/kick</code>
<code>/mute</code> · <code>/tmute کاربر 2h</code> · <code>/unmute</code>
پیشوند d (مثل <code>/dban</code>) پیام کاربر را هم پاک می‌کند؛ پیشوند s (مثل <code>/sban</code>) بی‌صدا انجام می‌دهد.

⚠️ <b>اخطار</b>
<code>/warn کاربر دلیل</code> · <code>/unwarn</code> · <code>/warns</code> · <code>/resetwarns</code>
<code>/setwarnlimit 3</code> · <code>/setwarnmode ban|mute|kick|tban 1d|tmute 2h</code>

🧹 <b>پیام‌ها</b>
<code>/del</code> · <code>/purge</code> (از پیام ریپلای‌شده تا اینجا) · <code>/pin</code> · <code>/unpin</code> · <code>/unpinall</code>

👋 <b>خوش‌آمد و کپچا</b>
<code>/welcome on|off</code> · <code>/setwelcome متن</code> · <code>/resetwelcome</code> · <code>/cleanwelcome on|off</code>
<code>/goodbye on|off</code> · <code>/setgoodbye متن</code> · <code>/cleanservice on|off</code>
<code>/captcha on|off</code> · <code>/captcha 5m</code>

📜 <b>قوانین، یادداشت، فیلتر</b>
<code>/rules</code> · <code>/setrules متن</code> · <code>/clearrules</code>
<code>/save نام متن</code> · <code>#نام</code> · <code>/get نام</code> · <code>/notes</code> · <code>/clear نام</code>
<code>/filter کلمه پاسخ</code> · <code>/filters</code> · <code>/stop کلمه</code> · <code>/stopall</code>

🔐 <b>محافظت</b>
<code>/lock نوع</code> · <code>/unlock نوع</code> · <code>/locks</code>
<code>/addblocklist کلمه</code> · <code>/rmblocklist کلمه</code> · <code>/blocklist</code> · <code>/blocklistmode</code>
<code>/setflood 7|off</code> · <code>/setfloodmode mute|kick|ban</code>

ℹ️ <b>دیگر</b>
<code>/report</code> یا <code>@admin</code> (ریپلای) · <code>/admins</code> · <code>/id</code> · <code>/info</code>
<code>/settings</code> · <code>/admincache</code> (به‌روز کردن فهرست مدیران) · <code>/kickme</code>"""


@router.message(Command("help", "start", prefix=PREFIX))
async def cmd_help(msg: Message, ctx: AppContext) -> None:
    await reply(msg, HELP)


@router.message(Command("id", prefix=PREFIX))
async def cmd_id(msg: Message, ctx: AppContext) -> None:
    lines = [f"👥 آیدی گروه: <code>{msg.chat.id}</code>"]
    if msg.from_user and msg.sender_chat is None:
        lines.append(f"👤 آیدی شما: <code>{msg.from_user.id}</code>")
    r = msg.reply_to_message
    if r is not None and r.from_user and not r.forum_topic_created:
        lines.append(f"↩️ آیدی {esc(r.from_user.full_name)}: <code>{r.from_user.id}</code>")
        if r.forward_origin is not None and getattr(r.forward_origin, "sender_user", None):
            u = r.forward_origin.sender_user
            lines.append(f"↪️ فرستنده‌ی اصلی {esc(u.full_name)}: <code>{u.id}</code>")
    await reply(msg, "\n".join(lines))


@router.message(Command("info", prefix=PREFIX))
async def cmd_info(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if command.args or (msg.reply_to_message and not msg.reply_to_message.forum_topic_created):
        t, _ = await target(msg, ctx, command.args)
        if t is None:
            return
        uid, name = t.id, t.name
    elif msg.from_user and msg.sender_chat is None:
        uid, name = msg.from_user.id, msg.from_user.full_name
    else:
        return
    g = groups(ctx)
    status = "—"
    try:
        m = await msg.bot.get_chat_member(msg.chat.id, uid)
        status = {"creator": "👑 سازنده", "administrator": "🛡 مدیر", "member": "👤 عضو", "restricted": "🔇 محدود",
                  "left": "🚶 خارج از گروه", "kicked": "🚫 مسدود"}.get(m.status, m.status)
        name = m.user.full_name or name
    except TelegramAPIError:
        pass
    warns = await g.warn_count(msg.chat.id, uid)
    await reply(msg, f"👤 {mention(uid, name)}\n🆔 <code>{uid}</code>\n📍 وضعیت: {status}\n"
                     f"⚠️ اخطار: {warns}/{await g.get(msg.chat.id, 'warn_limit')}")


@router.message(Command("admins", "adminlist", prefix=PREFIX))
async def cmd_admins(msg: Message, ctx: AppContext) -> None:
    try:
        admins = await msg.bot.get_chat_administrators(msg.chat.id)
    except TelegramAPIError:
        await reply(msg, "⚠️ نتوانستم فهرست مدیران را بگیرم.")
        return
    lines = ["🛡 <b>مدیران گروه</b>"]
    for a in admins:
        if a.user.is_bot:
            continue
        badge = "👑" if a.status == "creator" else "•"
        if getattr(a, "is_anonymous", False):
            lines.append(f"{badge} <i>مدیر ناشناس</i>")
        else:
            lines.append(f"{badge} {esc(a.user.full_name)}")
    await reply(msg, "\n".join(lines))


@router.message(Command("admincache", "reload", prefix=PREFIX))
async def cmd_admincache(msg: Message, ctx: AppContext) -> None:
    forget_admins(msg.chat.id)
    if await sender_is_admin(msg):
        await reply(msg, "✅ فهرست مدیران به‌روز شد.")


async def _report(msg: Message) -> None:
    r = msg.reply_to_message
    if r is None or r.forum_topic_created:
        await reply(msg, "⚠️ روی پیامی که می‌خواهید گزارش کنید ریپلای کنید.")
        return
    if await sender_is_admin(msg):
        return
    try:
        admins = await msg.bot.get_chat_administrators(msg.chat.id)
    except TelegramAPIError:
        admins = []
    tags = "".join(f'<a href="tg://user?id={a.user.id}">​</a>' for a in admins
                   if not a.user.is_bot and not getattr(a, "is_anonymous", False))
    who = esc(r.from_user.full_name) if r.from_user else "این پیام"
    await reply(r, f"🚨 پیام {who} به مدیران گزارش شد.{tags}")


@router.message(Command("report", prefix=PREFIX))
async def cmd_report(msg: Message, ctx: AppContext) -> None:
    await _report(msg)


@router.message(F.text.regexp(r"^@admins?\b", flags=2))
async def at_admin(msg: Message, ctx: AppContext) -> None:
    await _report(msg)


@router.message(Command("settings", prefix=PREFIX))
async def cmd_settings(msg: Message, ctx: AppContext) -> None:
    if not await require(msg):
        return
    from .protect import FLOOD_WINDOW, LOCKS
    c = await groups(ctx).conf(msg.chat.id)
    onoff = lambda v: "✅ روشن" if v else "❌ خاموش"  # noqa: E731
    notes = await ctx.db.scalar("SELECT COUNT(*) FROM group_notes WHERE chat_id=?", (msg.chat.id,), 0)
    filters = await ctx.db.scalar("SELECT COUNT(*) FROM group_filters WHERE chat_id=?", (msg.chat.id,), 0)
    words = await ctx.db.scalar("SELECT COUNT(*) FROM group_blocklist WHERE chat_id=?", (msg.chat.id,), 0)
    warn_time = f" ({human_duration(c['warn_time'])})" if c["warn_time"] else ""
    flood = f"{c['flood_limit']} پیام در {FLOOD_WINDOW} ثانیه ← {MODE_FA[c['flood_mode']]}" if c["flood_limit"] else "❌ خاموش"
    await reply(msg, "\n".join([
        f"⚙️ <b>تنظیمات {esc(msg.chat.title or 'گروه')}</b>", "",
        f"👋 خوش‌آمد: {onoff(c['welcome_on'])} · خداحافظی: {onoff(c['goodbye_on'])}",
        f"🧹 پاک کردن خوش‌آمد قبلی: {onoff(c['clean_welcome'])} · پیام‌های سرویس: {onoff(c['clean_service'])}",
        f"🤖 کپچا: {onoff(c['captcha_on'])} ({human_duration(c['captcha_time'])})",
        f"⚠️ اخطار: سقف {c['warn_limit']} ← {MODE_FA[c['warn_mode']]}{warn_time}",
        f"🌊 ضد فلود: {flood}",
        f"🔐 قفل‌ها: {'، '.join(LOCKS[k] for k in c['locks'] if k in LOCKS) or 'هیچ'}",
        f"🚫 کلمات ممنوع: {words} ({MODE_FA[c['blocklist_mode']]})",
        f"📝 یادداشت: {notes} · 🔁 فیلتر: {filters} · 📜 قوانین: {'دارد' if c['rules'] else 'ندارد'}",
        "", "راهنما: /help"]))
