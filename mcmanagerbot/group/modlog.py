"""📒 The moderation log: what admins and the bot's protections do in a group (ban, mute, kick, warnings, flood,
banned words, captcha, purge...) is also written to a channel or group of the admins' choice, so there is a record
after the messages in the group are cleaned up.

In the group: `/setlog -100123…` or `/setlog @channel` (the bot must be able to post there and the admin must be an
admin of it too), `/unsetlog`, `/logchannel`. From the panel: 👥 the group ← 📒 کانال گزارش."""
from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from ..core.htmlutil import esc
from ..core.utils import ascii_digits
from .common import PREFIX, Target, groups, human_duration, is_admin, log, notice, reply, sender_is_admin

if TYPE_CHECKING:
    from ..context import AppContext

router = Router(name="group-modlog")

# action -> its line in the log
ACTIONS = {
    "ban": "🚫 بن", "mute": "🔇 میوت", "kick": "👢 اخراج", "unban": "✅ رفع بن", "unmute": "🔊 رفع میوت",
    "warn": "⚠️ اخطار", "warn_limit": "⛔️ سقف اخطار", "unwarn": "↩️ حذف اخطار", "resetwarns": "♻️ پاک شدن اخطارها",
    "flood": "🌊 فلود", "blocklist": "🔞 کلمه‌ی ممنوع", "captcha": "🤖 کپچا", "purge": "🧹 پاک‌سازی پیام‌ها",
    "gban": "🌐 مسدود سراسری", "pin": "📌 سنجاق",
    "promote": "🛡 مدیر شدن", "demote": "♻️ برداشتن مدیریت",
}
FAIL_PAUSE = 600                     # seconds a log chat that refused a message is left alone
MAX_WAIT = 30                        # the longest pause Telegram may ask for before an entry is given up
_failed: dict[int, float] = {}       # group -> when its log chat last refused (so a broken one isn't hammered)


async def log_chat(ctx: "AppContext", chat_id: int) -> int | None:
    if not await groups(ctx).known(chat_id):
        return None
    return (await groups(ctx).conf(chat_id)).get("log_chat") or None


async def modlog(bot: Bot, ctx: "AppContext", chat_id: int, action: str, who: Target | None = None, *,
                 by: str = "", reason: str = "", seconds: int = 0, extra: str = "") -> bool:
    """Write one entry to the group's log chat, if it has one. Never raises; returns True when it was written."""
    try:
        target = await log_chat(ctx, chat_id)
        if not target or time.monotonic() - _failed.get(chat_id, -1e9) < FAIL_PAUSE:
            return False
        title = await ctx.db.scalar("SELECT title FROM groups WHERE chat_id=?", (chat_id,), "") or str(chat_id)
        lines = [f"{ACTIONS.get(action, esc(action))} · <b>{esc(title)}</b>"]
        if who is not None:
            lines.append(f"👤 {who.handle} (<code>{who.id}</code>)")
        if by:
            lines.append(f"👮 توسط: {by}")
        if seconds:
            lines.append(f"⏳ مدت: {human_duration(seconds)}")
        if reason:
            lines.append(f"📝 دلیل: {esc(reason[:300])}")
        if extra:
            lines.append(extra)
        lines.append(f"#g{abs(chat_id)} #{action}")
        for last in (False, True):
            try:
                await bot.send_message(target, "\n".join(lines), disable_notification=True)
                break
            except (TelegramRetryAfter, TelegramNetworkError, TelegramServerError) as e:
                wait = getattr(e, "retry_after", 1)
                if last or wait > MAX_WAIT:      # a passing problem: this entry is lost, the next one is tried as usual
                    log.warning("moderation log of %s: an entry was not written: %s", chat_id, e)
                    return False
                await asyncio.sleep(wait)
        _failed.pop(chat_id, None)
        return True
    except TelegramAPIError as e:
        _failed[chat_id] = time.monotonic()
        log.warning("moderation log of %s could not be written: %s", chat_id, e)
        try:
            from .greet import remember_error
            await remember_error(ctx, chat_id, [f"کانال گزارش: {str(getattr(e, 'message', e))[:250]}"])
        except Exception:
            pass
        return False
    except Exception:
        log.exception("moderation log of %s failed", chat_id)
        return False


def by_of(msg: Message) -> str:
    """{by}: who did it: the admin's handle, or "مدیر ناشناس" for an anonymous admin."""
    if msg.sender_chat is not None or msg.from_user is None:
        return "مدیر ناشناس"
    return Target.of(msg.from_user).handle


async def resolve_log_chat(bot: Bot, raw: str) -> tuple[int | None, str]:
    """(chat id, title) of a chat written as -100… / @username / t.me/username, or (None, why not)."""
    raw = ascii_digits((raw or "").strip())
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if raw.startswith(prefix):
            raw = "@" + raw[len(prefix):].strip("/")
    if not raw:
        return None, "empty"
    ref: int | str = int(raw) if raw.lstrip("-").isdecimal() else raw
    if isinstance(ref, str) and not ref.startswith("@"):
        return None, "bad"
    try:
        chat = await bot.get_chat(ref)
    except TelegramAPIError:
        return None, "not_found"
    if chat.type not in ("channel", "group", "supergroup"):
        return None, "bad"
    return chat.id, chat.title or str(chat.id)


WHY_FA = {
    "empty": "آیدی کانال را بنویسید، مثلاً <code>/setlog -1001234567890</code> یا <code>/setlog @MyLogChannel</code>.",
    "bad": "⚠️ فقط یک کانال یا گروه می‌تواند کانال گزارش باشد (آیدی عددی یا @یوزرنیم).",
    "not_found": "⚠️ ربات به آن کانال دسترسی ندارد. اول ربات را در کانال ادمین کنید (با اجازه‌ی ارسال پیام).",
    "send": "⚠️ ربات نتوانست در آن کانال پیام بگذارد. ربات را ادمین کانال کنید و اجازه‌ی ارسال پیام بدهید.",
    "same": "⚠️ خود همین گروه نمی‌تواند کانال گزارشش باشد.",
}


async def set_log_chat(bot: Bot, ctx: "AppContext", chat_id: int, raw: str) -> tuple[bool, str]:
    """Check and save a log chat for the group: (done, HTML to show). The bot must be able to post there (a test
    message is sent)."""
    target, why = await resolve_log_chat(bot, raw)
    if target is None:
        return False, WHY_FA[why]
    if target == chat_id:
        return False, WHY_FA["same"]
    title = await ctx.db.scalar("SELECT title FROM groups WHERE chat_id=?", (chat_id,), "") or str(chat_id)
    try:
        await bot.send_message(target, f"📒 از این به بعد گزارش مدیریت گروه «<b>{esc(title)}</b>» اینجا ثبت می‌شود.",
                               disable_notification=True)
    except TelegramAPIError:
        return False, WHY_FA["send"]
    await groups(ctx).set(chat_id, log_chat=target, log_title=why)
    _failed.pop(chat_id, None)
    return True, f"✅ کانال گزارش: <b>{esc(why)}</b> (<code>{target}</code>)"


@router.message(Command("setlog", prefix=PREFIX))
async def cmd_setlog(msg: Message, ctx: "AppContext", command: CommandObject) -> None:
    if not await sender_is_admin(msg, "can_change_info"):
        await notice(msg, "⛔️ فقط مدیرانی که اجازه‌ی «تغییر اطلاعات گروه» دارند می‌توانند کانال گزارش را تعیین کنند.")
        return
    raw = (command.args or "").strip()
    target, why = await resolve_log_chat(msg.bot, raw)
    if target is None:
        await notice(msg, WHY_FA[why])
        return
    # the admin must also be an admin there: nobody can make a group write its log into someone else's channel
    if msg.from_user is None or msg.sender_chat is not None:
        await notice(msg, "⚠️ مدیر ناشناس نمی‌تواند کانال گزارش را تعیین کند؛ با حساب خودتان دستور را بفرستید "
                          "یا از پنل ربات (👥 گروه ← 📒 کانال گزارش) استفاده کنید.")
        return
    if not await is_admin(msg.bot, target, msg.from_user.id):
        await notice(msg, "⚠️ شما باید ادمین همان کانال هم باشید.")
        return
    ok, html_text = await set_log_chat(msg.bot, ctx, msg.chat.id, raw)
    if not ok:
        await notice(msg, html_text)
        return
    await ctx.audit(msg.from_user.id, "group_setting", f"{msg.chat.id} log_chat={target}")
    await reply(msg, html_text)


@router.message(Command("unsetlog", prefix=PREFIX))
async def cmd_unsetlog(msg: Message, ctx: "AppContext") -> None:
    if not await sender_is_admin(msg, "can_change_info"):
        await notice(msg, "⛔️ فقط مدیرانی که اجازه‌ی «تغییر اطلاعات گروه» دارند می‌توانند کانال گزارش را بردارند.")
        return
    if not await log_chat(ctx, msg.chat.id):
        await notice(msg, "ℹ️ این گروه کانال گزارش ندارد.")
        return
    await groups(ctx).set(msg.chat.id, log_chat=None, log_title="")
    await reply(msg, "✅ کانال گزارش برداشته شد؛ دیگر گزارشی ثبت نمی‌شود.")


@router.message(Command("logchannel", "log", prefix=PREFIX))
async def cmd_logchannel(msg: Message, ctx: "AppContext") -> None:
    if not await sender_is_admin(msg):
        return
    conf = await groups(ctx).conf(msg.chat.id)
    if conf.get("log_chat"):
        await reply(msg, f"📒 کانال گزارش: <b>{esc(conf.get('log_title') or '')}</b> (<code>{conf['log_chat']}</code>)\n"
                         "برداشتن: <code>/unsetlog</code>")
    else:
        await reply(msg, "📒 این گروه کانال گزارش ندارد.\nتعیین: <code>/setlog @MyLogChannel</code> "
                         "(ربات و شما باید ادمین آن کانال باشید).")
