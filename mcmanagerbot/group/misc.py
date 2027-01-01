"""Help, ids, admin list, reports and a summary of the group's settings."""
from __future__ import annotations

import time

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import InlineKeyboardMarkup, Message

from ..context import AppContext
from ..core.htmlutil import esc
from ..services.cleaner import Recent
from .common import (MODE_FA, Target, anonymous_admin, PREFIX, forget_admins, groups, human_duration, mention, notice, reply, require,
                     sender_is_admin, target, text)
from .render import Content, deliver
from .texts import html

router = Router(name="group-misc")

HELP_TITLE = "🛡 راهنمای مدیریت گروه"
HELP = """دستورها با <code>/</code> یا <code>!</code> کار می‌کنند. «کاربر» = ریپلای روی پیامش، یا @یوزرنیم، یا آیدی عددی.

👮 <b>مدیریت اعضا</b>
<code>/ban</code> · <code>/tban کاربر 1d</code> · <code>/unban</code> · <code>/kick</code>
<code>/mute</code> · <code>/tmute کاربر 2h</code> · <code>/unmute</code>
پیشوند d (مثل <code>/dban</code>) پیام کاربر را هم پاک می‌کند؛ پیشوند s (مثل <code>/sban</code>) بی‌صدا انجام می‌دهد.
مسدودی با آیدی عددی شخص ثبت می‌شود؛ با عوض کردن یوزرنیم برنمی‌گردد.
<code>/promote</code> · <code>/demote</code> مدیر کردن با دسترسی محدود (دسترسی هر نفر در پنل ربات ← 👥 گروه ← 🛡 مدیران محدود)
<code>/gban</code> · <code>/ungban</code> مسدودی از ربات و همه‌ی گروه‌ها (فقط ادمین‌های ربات)

⚠️ <b>اخطار</b>
<code>/warn کاربر دلیل</code> · <code>/unwarn</code> · <code>/warns</code> · <code>/resetwarns</code>
<code>/setwarnlimit 3</code> · <code>/setwarnmode ban|mute|kick|tban 1d|tmute 2h</code>

🧹 <b>پیام‌ها</b>
<code>/del</code> · <code>/purge</code> (از پیام ریپلای‌شده تا اینجا) · <code>/pin</code> · <code>/unpin</code> · <code>/unpinall</code>

👋 <b>خوش‌آمد و کپچا</b>
<code>/welcome on|off</code> · <code>/setwelcome متن</code> · <code>/resetwelcome</code> · <code>/cleanwelcome on|off</code>
<code>/goodbye on|off</code> · <code>/setgoodbye متن</code> · <code>/cleanservice on|off</code>
<code>/captcha on|off</code> · <code>/captcha 5m</code>

📜 <b>قوانین و پاسخ سریع</b>
<code>/rules</code> · <code>/setrules متن</code> · <code>/clearrules</code>
<code>/save نام متن</code> ← با <code>#نام</code> نمایش داده می‌شود · <code>/filter کلمه پاسخ</code> · <code>/notes</code> · <code>/clear نام</code> · <code>/stop کلمه</code>
دکمه‌ها، حالت ریچ و بقیه‌ی تنظیمات پاسخ‌های سریع از پنل ربات (<code>/admin</code>).

🔐 <b>محافظت</b>
<code>/lock نوع</code> · <code>/unlock نوع</code> · <code>/locks</code> (مثلاً <code>link</code>، <code>forward</code>، <code>channel</code>)
<code>/allowlink @کانال یا دامنه</code> · <code>/rmallowlink</code> · <code>/allowlinks</code> (لینک‌هایی که قفل لینک پاک نمی‌کند)
<code>/addblocklist کلمه</code> · <code>/rmblocklist کلمه</code> · <code>/blocklist</code>
<code>/blocklistmode warn 3</code> (بار سوم اخطار؛ یا <code>mute 3 1d</code>، <code>kick</code>، <code>ban</code>، <code>delete</code>)
<code>/setflood 7|off</code> · <code>/setfloodmode mute|kick|ban</code>
<code>/approve</code> · <code>/unapprove</code> · <code>/approved</code> (کاربر مورد اعتماد: معاف از قفل، کلمه‌ی ممنوع و فلود)

📒 <b>گزارش و کپی تنظیمات</b>
<code>/setlog @کانال</code> (ثبت بن، میوت، اخطار، فلود و … در یک کانال) · <code>/unsetlog</code> · <code>/logchannel</code>
<code>/copysettings آیدی‌گروه</code> (تنظیمات و کلمات ممنوع یک گروه دیگر را اینجا کپی می‌کند)

ℹ️ <b>دیگر</b>
<code>/ask سؤال</code> (یا ریپلای روی سؤال کسی با <code>/ask</code> — پاسخ از داکیومنت پروژه)
<code>/report</code> یا <code>@admin</code> (ریپلای) · <code>/admins</code> · <code>/id</code> · <code>/info</code>
<code>/settings</code> · <code>/admincache</code> (به‌روز کردن فهرست مدیران) · <code>/kickme</code>"""


@router.message(Command("help", "start", prefix=PREFIX))
async def cmd_help(msg: Message, ctx: AppContext) -> None:
    rich = await groups(ctx).get(msg.chat.id, "help_rich")
    content = Content(html=HELP, title=HELP_TITLE, rich=True) if rich else Content(html=f"<b>{HELP_TITLE}</b>\n{HELP}")
    await deliver(msg.bot, ctx, msg.chat.id, content, reply_to=msg.message_id,
                  thread_id=msg.message_thread_id if msg.is_topic_message else None)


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
    await reply(msg, f"👤 کاربر: {mention(uid, name)}\n🆔 <code>{uid}</code>\n📍 وضعیت: {status}\n"
                     f"⚠️ اخطار: {warns}/{await g.get(msg.chat.id, 'warn_limit')}")


@router.message(Command("admins", "adminlist", prefix=PREFIX))
async def cmd_admins(msg: Message, ctx: AppContext) -> None:
    try:
        admins = await msg.bot.get_chat_administrators(msg.chat.id)
    except TelegramAPIError:
        await notice(msg, "⚠️ نتوانستم فهرست مدیران را بگیرم.")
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
    # anyone may refresh their own entry (just promoted); only an admin empties the whole list (no API flood)
    if msg.from_user and msg.sender_chat is None:
        forget_admins(msg.chat.id, msg.from_user.id)
    if await sender_is_admin(msg):
        forget_admins(msg.chat.id)
        await reply(msg, "✅ فهرست مدیران به‌روز شد.")


REPORT_PAUSE = 120                     # seconds between two reports of one person
_reported: dict[tuple, float] = Recent(20000)


def report_allowed(chat_id: int, user_id: int | None, message_id: int) -> bool:
    """A message is reported once; a person can report again only after REPORT_PAUSE (admins are not pinged in
    a loop)."""
    now = time.monotonic()
    if ("m", chat_id, message_id) in _reported:
        return False
    if user_id is not None and now - _reported.get(("u", chat_id, user_id), -1e9) < REPORT_PAUSE:
        return False
    _reported[("m", chat_id, message_id)] = now
    if user_id is not None:
        _reported[("u", chat_id, user_id)] = now
    return True


async def _report(msg: Message, ctx: AppContext) -> None:
    r = msg.reply_to_message
    if r is None or r.forum_topic_created:
        await notice(msg, "⚠️ روی پیامی که می‌خواهید گزارش کنید ریپلای کنید.")
        return
    if await sender_is_admin(msg):
        return
    reporter = msg.from_user.id if msg.from_user and msg.sender_chat is None else None
    if not report_allowed(msg.chat.id, reporter, r.message_id):
        await notice(msg, text("g_report_again"))
        return
    try:
        admins = await msg.bot.get_chat_administrators(msg.chat.id)
    except TelegramAPIError:
        admins = []
    tags = "".join(f'<a href="tg://user?id={a.user.id}">​</a>' for a in admins
                   if not a.user.is_bot and not getattr(a, "is_anonymous", False))
    who = Target.sender(r)
    await reply(r, (text("g_report", who=who) if who else text("g_report", user=html("این پیام"))) + tags)


@router.message(Command("report", prefix=PREFIX))
async def cmd_report(msg: Message, ctx: AppContext) -> None:
    await _report(msg, ctx)


@router.message(F.text.regexp(r"^@admins?\b", flags=2))
async def at_admin(msg: Message, ctx: AppContext) -> None:
    await _report(msg, ctx)


async def settings_link(msg: Message, ctx: AppContext) -> bool:
    """A bot admin gets a button that opens this group's settings in the bot's private chat. An anonymous admin can't
    be identified, so they get the button too: the panel only opens for the bot's own owners / admins."""
    if anonymous_admin(msg):
        if not await ctx.admin_ids("settings"):
            return False
    elif msg.from_user is None or msg.sender_chat is not None or \
            await ctx.role_of(msg.from_user.id) not in ("owner", "admin"):
        return False
    me = await msg.bot.me()
    url = f"https://t.me/{me.username}?start=gs{msg.chat.id}"
    await reply(msg, text("g_settings_link"),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[ctx.buttons.make("g_settings", url=url)]]))
    return True


@router.message(Command("admin", prefix=PREFIX))
async def cmd_admin(msg: Message, ctx: AppContext) -> None:
    if not await settings_link(msg, ctx):
        await cmd_settings(msg, ctx)


@router.message(Command("settings", prefix=PREFIX))
async def cmd_settings(msg: Message, ctx: AppContext) -> None:
    if not await require(msg):
        return
    from .protect import FLOOD_WINDOW, LOCKS
    c = await groups(ctx).conf(msg.chat.id)
    onoff = lambda v: "✅ روشن" if v else "❌ خاموش"  # noqa: E731
    quick = len(await groups(ctx).replies(msg.chat.id))      # without shared replies switched off here
    words = await ctx.db.scalar("SELECT COUNT(*) FROM group_blocklist WHERE chat_id=?", (msg.chat.id,), 0)
    trusted = len(await groups(ctx).approved_ids(msg.chat.id))
    from .content import describe_mode
    warn_time = f" ({human_duration(c['warn_time'])})" if c["warn_time"] else ""
    flood = f"{c['flood_limit']} پیام در {FLOOD_WINDOW} ثانیه ← {MODE_FA[c['flood_mode']]}" if c["flood_limit"] else "❌ خاموش"
    await reply(msg, "\n".join([
        f"⚙️ <b>تنظیمات {esc(msg.chat.title or 'گروه')}</b>", "",
        f"👋 خوش‌آمد: {onoff(c['welcome_on'])} · خداحافظی: {onoff(c['goodbye_on'])}",
        f"🧹 پاک کردن خوش‌آمد قبلی: {onoff(c['clean_welcome'])} · پیام‌های سرویس: {onoff(c['clean_service'])}",
        f"🤖 کپچا: {onoff(c['captcha_on'])} ({human_duration(c['captcha_time'])})"
        + (f" · 🆕 محدودیت عضو جدید: {human_duration(c['newbie_time'])}" if c["newbie_time"] else ""),
        f"⚠️ اخطار: سقف {c['warn_limit']} ← {MODE_FA[c['warn_mode']]}{warn_time}",
        f"🌊 ضد فلود: {flood}",
        f"🔐 قفل‌ها: {'، '.join(LOCKS[k] for k in c['locks'] if k in LOCKS) or 'هیچ'}"
        + (f" · لینک مجاز: {len(c['allowed_links'])}" if c["allowed_links"] else ""),
        f"🚫 کلمات ممنوع: {words} ({describe_mode(c)})",
        f"✅ مورد اعتماد: {trusted} · 🧹 پاک شدن دستورها: "
        + (human_duration(c["clean_commands"]) if c["clean_commands"] else "❌ خاموش"),
        f"⚡️ پاسخ سریع: {quick} · 📜 قوانین: {'دارد' if c['rules'] else 'ندارد'}",
        "", "راهنما: /help"]))


# ---- copying settings from another group -----------------------------------------------------------------------
@router.message(Command("copysettings", "clonesettings", prefix=PREFIX))
async def cmd_copysettings(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    """/copysettings -100123…: this group gets the settings and banned words of another group the bot manages.
    The sender must be an admin (with "change group info") here and an admin of the other group too."""
    from ..core.utils import ascii_digits
    from .common import is_admin
    if not await sender_is_admin(msg, "can_change_info"):
        await notice(msg, "⛔️ فقط مدیرانی که اجازه‌ی «تغییر اطلاعات گروه» دارند می‌توانند تنظیمات را کپی کنند.")
        return
    if msg.from_user is None or msg.sender_chat is not None:
        await notice(msg, "⚠️ مدیر ناشناس نمی‌تواند تنظیمات گروه دیگری را کپی کند؛ با حساب خودتان دستور را بفرستید "
                          "یا از پنل ربات استفاده کنید.")
        return
    raw = ascii_digits((command.args or "").strip())
    if not raw.lstrip("-").isdecimal():
        await notice(msg, "آیدی گروهی که تنظیماتش کپی شود را بنویسید، مثلاً <code>/copysettings -1001234567890</code>\n"
                          "(آیدی هر گروه در پنل ربات ← 👥 گروه‌ها دیده می‌شود.)")
        return
    src = int(raw)
    if src == msg.chat.id:
        await notice(msg, "⚠️ این همان گروه است.")
        return
    if not await groups(ctx).known(src):
        await notice(msg, "⚠️ ربات آن گروه را مدیریت نمی‌کند.")
        return
    if not await is_admin(msg.bot, src, msg.from_user.id):     # nobody may read another group's settings
        await notice(msg, "⚠️ شما باید مدیر آن گروه هم باشید.")
        return
    words = await groups(ctx).copy_settings(src, msg.chat.id)
    title = await ctx.db.scalar("SELECT title FROM groups WHERE chat_id=?", (src,), "") or str(src)
    await ctx.audit(msg.from_user.id, "group_copy", f"{src} -> {msg.chat.id}")
    await reply(msg, f"✅ تنظیمات گروه «<b>{esc(title)}</b>» اینجا کپی شد (قفل‌ها، کپچا، اخطار، فلود، متن‌ها و "
                     f"{words} کلمه‌ی ممنوع).\n<i>کانال گزارش، اخطارها و پاسخ‌های سریع این گروه تغییری نکرد.</i>")
