"""Ban, mute, kick, warnings, deleting and pinning messages."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from ..context import AppContext
from ..core.htmlutil import esc, plain
from .common import (ANON_ADMIN, BASIC_HINT, MOD_DEFAULT, MOD_PERMS, MODE_FA, PREFIX, delete, end_mod, forget_admins, grantable, may, set_mod_rights, is_basic, group_permissions, groups, human_duration, is_admin, notice,
                     parse_duration, protected, punish, reply, reply_list, require, target, telegram_error, text, Target)
from .modlog import by_of, modlog
from .texts import ACTION, html

router = Router(name="group-moderation")


def admin_name(msg: Message) -> str:
    """{admin}: the admin as everyone else is named (@username, else the linked name); "" for an anonymous admin."""
    return "" if msg.from_user is None or msg.sender_chat else html(Target.of(msg.from_user).handle)


async def _act(msg: Message, ctx: AppContext, command: CommandObject, mode: str, timed: bool) -> None:
    if not await require(msg, "can_restrict_members"):
        return
    t, rest = await target(msg, ctx, command.args)
    if t is None or await protected(msg, t):
        return
    seconds = 0
    if timed:
        parts = rest.split(maxsplit=1)
        seconds = parse_duration(parts[0] if parts else None) or 0
        if not seconds:
            await notice(msg, "⚠️ مدت را بنویسید، مثلاً <code>30m</code>، <code>2h</code>، <code>1d</code> یا <code>1w</code>.")
            return
        rest = parts[1] if len(parts) > 1 else ""
    if mode == "mute" and is_basic(msg.chat):        # Telegram can't restrict anyone in a basic group
        await notice(msg, BASIC_HINT)
        return
    try:
        await punish(msg.bot, msg.chat.id, t.id, mode, seconds)
    except TelegramAPIError as e:
        await notice(msg, telegram_error(e))
        return
    if mode == "mute":
        from .greet import drop_captcha
        await drop_captcha(msg.bot, ctx, msg.chat.id, t.id)
    # the message goes only once the action is done: a refused ban doesn't cost the evidence
    if command.command.startswith("d") and msg.reply_to_message and not msg.reply_to_message.forum_topic_created:
        await delete(msg.bot, msg.chat.id, msg.reply_to_message.message_id)
    await modlog(msg.bot, ctx, msg.chat.id, mode, t, by=by_of(msg), reason=rest, seconds=seconds)
    if mode == "ban" and is_basic(msg.chat):        # removed, but a basic group keeps no list of banned users
        await notice(msg, BASIC_HINT)
    if command.command.startswith("s"):                                 # sban / smute / skick: silently
        await delete(msg.bot, msg.chat.id, msg.message_id)
        return
    await reply(msg, text(f"g_{mode}", who=t, duration=human_duration(seconds) if seconds else "",
                          reason=rest, admin=admin_name(msg)))


@router.message(Command("ban", "dban", "sban", prefix=PREFIX))
async def cmd_ban(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    await _act(msg, ctx, command, "ban", False)


@router.message(Command("tban", prefix=PREFIX))
async def cmd_tban(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    await _act(msg, ctx, command, "ban", True)


@router.message(Command("mute", "dmute", "smute", prefix=PREFIX))
async def cmd_mute(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    await _act(msg, ctx, command, "mute", False)


@router.message(Command("tmute", prefix=PREFIX))
async def cmd_tmute(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    await _act(msg, ctx, command, "mute", True)


@router.message(Command("kick", "dkick", "skick", prefix=PREFIX))
async def cmd_kick(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    await _act(msg, ctx, command, "kick", False)


@router.message(Command("kickme", prefix=PREFIX))
async def cmd_kickme(msg: Message, ctx: AppContext) -> None:
    if msg.from_user is None or msg.sender_chat is not None:
        return
    if await is_admin(msg.bot, msg.chat.id, msg.from_user.id):
        await notice(msg, "🛡 مدیرها نمی‌توانند خودشان را اخراج کنند.")
        return
    try:
        await punish(msg.bot, msg.chat.id, msg.from_user.id, "kick")
    except TelegramAPIError as e:
        await notice(msg, telegram_error(e))
        return
    await modlog(msg.bot, ctx, msg.chat.id, "kick", Target.of(msg.from_user), by="خودش (/kickme)")
    await reply(msg, text("g_kickme", who=Target.of(msg.from_user)))


@router.message(Command("unban", prefix=PREFIX))
async def cmd_unban(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_restrict_members"):
        return
    t, _ = await target(msg, ctx, command.args)
    if t is None:
        return
    try:
        await msg.bot.unban_chat_member(msg.chat.id, t.id, only_if_banned=True)
    except TelegramAPIError as e:
        await notice(msg, telegram_error(e))
        return
    await modlog(msg.bot, ctx, msg.chat.id, "unban", t, by=by_of(msg))
    await reply(msg, text("g_unban", who=t))


@router.message(Command("unmute", prefix=PREFIX))
async def cmd_unmute(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_restrict_members"):
        return
    t, _ = await target(msg, ctx, command.args)
    if t is None:
        return
    if is_basic(msg.chat):
        await notice(msg, BASIC_HINT)
        return
    try:
        await msg.bot.restrict_chat_member(msg.chat.id, t.id, await group_permissions(msg.bot, msg.chat.id),
                                           use_independent_chat_permissions=True)
    except TelegramAPIError as e:
        await notice(msg, telegram_error(e))
        return
    await modlog(msg.bot, ctx, msg.chat.id, "unmute", t, by=by_of(msg))
    await reply(msg, text("g_unmute", who=t))


# ---- global ban (the bot's own admins: from the bot and every group it manages) ----------------------------------
@router.message(Command("gban", "ungban", prefix=PREFIX))
async def cmd_gban(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    from ..core.perms import can
    from ..services import bans
    uid = msg.from_user.id if msg.from_user and msg.sender_chat is None else None
    if uid is None or not can(await ctx.role_of(uid), "users"):
        await notice(msg, "⛔️ این دستور فقط برای ادمین‌های خود ربات است (مسدودی از ربات و همه‌ی گروه‌ها).")
        return
    t, _ = await target(msg, ctx, command.args)
    if t is None:
        return
    lift = command.command == "ungban"
    if lift and await bans.level_of(ctx, t.id) != bans.GLOBAL:
        await notice(msg, f"ℹ️ کاربر {t.handle} مسدود سراسری نیست.")
        return
    if not lift:
        if t.id == msg.bot.id or t.id == uid or t.id == ANON_ADMIN or await ctx.role_of(t.id):
            await notice(msg, "🛡 ادمین‌های ربات و خود ربات را نمی‌توان مسدود کرد.")
            return
        r = msg.reply_to_message                         # their message goes (not a report someone else wrote)
        if r is not None and r.from_user is not None and r.from_user.id == t.id and not r.forum_topic_created:
            await delete(msg.bot, msg.chat.id, r.message_id)
    changed, n = await bans.set_level(msg.bot, ctx, t.id, bans.NONE if lift else bans.GLOBAL, uid)
    if not changed:
        await notice(msg, f"ℹ️ کاربر {t.handle} از قبل مسدود سراسری است.")
        return
    await modlog(msg.bot, ctx, msg.chat.id, "unban" if lift else "gban", t, by=by_of(msg),
                 extra="🌐 سراسری (ربات و همه‌ی گروه‌ها)")
    await reply(msg, (f"✅ مسدودی سراسری {t.handle} برداشته شد" if lift else
                      f"🌐 {t.handle} از ربات و همه‌ی گروه‌ها مسدود شد") + (f" ({n} گروه)." if n else "."))


# ---- warnings ------------------------------------------------------------------------------------------
def _unwarn_kb(ctx: AppContext, warn_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[ctx.buttons.make("g_unwarn", f"gw:rm:{warn_id}")]])


async def give_warn(msg: Message, ctx: AppContext, t: Target, reason: str, by_id: int | None,
                    *, silent: bool = False, by: str | None = None) -> None:
    """Warn someone; at the limit, the group's warn action is applied and the warnings start over.
    `by`: who warned, for the moderation log (default: the sender of `msg`)."""
    g = groups(ctx)
    conf = await g.conf(msg.chat.id)
    wid, count = await g.warn(msg.chat.id, t.id, reason, by_id)
    limit = conf["warn_limit"]
    by = by_of(msg) if by is None else by
    await modlog(msg.bot, ctx, msg.chat.id, "warn", t, by=by, reason=reason, extra=f"🔢 {count}/{limit}")
    if count >= limit:
        mode, seconds = conf["warn_mode"], conf["warn_time"]
        try:
            await punish(msg.bot, msg.chat.id, t.id, mode, seconds if mode != "kick" else 0)
        except TelegramAPIError as e:
            await notice(msg, f"⚠️ کاربر {t.handle} به سقف {limit} اخطار رسید ولی: {telegram_error(e)}")
            return
        await g.reset_warns(msg.chat.id, t.id)
        if mode == "mute":
            from .greet import drop_captcha
            await drop_captcha(msg.bot, ctx, msg.chat.id, t.id)
        await modlog(msg.bot, ctx, msg.chat.id, "warn_limit", t, by="ربات",
                     seconds=seconds if mode != "kick" else 0, extra=f"🔨 {MODE_FA[mode]}")
        if silent:
            return
        lift = None
        if mode in ("ban", "mute"):                  # an admin can take it back with one tap
            lift = InlineKeyboardMarkup(inline_keyboard=[[ctx.buttons.make("g_unpunish", f"gw:up:{t.id}:{mode}")]])
        await reply(msg, text("g_warn_limit", who=t, limit=limit, action=ACTION[mode],
                              duration=human_duration(seconds) if seconds and mode != "kick" else "", reason=reason),
                    reply_markup=lift)
        return
    if silent:
        return
    await reply(msg, text("g_warn", who=t, count=count, limit=limit, reason=reason),
                reply_markup=_unwarn_kb(ctx, wid))


@router.message(Command("warn", "dwarn", "swarn", prefix=PREFIX))
async def cmd_warn(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_restrict_members"):
        return
    t, rest = await target(msg, ctx, command.args)
    if t is None or await protected(msg, t):
        return
    r = msg.reply_to_message
    if command.command in ("dwarn", "swarn") and r is not None and not r.forum_topic_created:
        await delete(msg.bot, msg.chat.id, r.message_id)
    silent = command.command == "swarn"
    if silent:
        await delete(msg.bot, msg.chat.id, msg.message_id)
    await give_warn(msg, ctx, t, rest, msg.from_user.id if msg.from_user else None, silent=silent)


async def _known(ctx: AppContext, chat_id: int, uid: int) -> Target:
    """Someone known only by id (a button): named as the bot last saw them in this group."""
    name, username = await groups(ctx).person(chat_id, uid) or (str(uid), None)
    return Target(uid, name or str(uid), username=username)


@router.callback_query(F.data.regexp(r"^gw:rm:\d+$"))
async def cb_unwarn(cb: CallbackQuery, ctx: AppContext) -> None:
    chat_id = cb.message.chat.id if cb.message else 0
    if not await may(cb.bot, chat_id, cb.from_user.id, "can_restrict_members", "warn"):
        await cb.answer("⛔️ فقط مدیران گروه می‌توانند اخطار را حذف کنند.", show_alert=True)
        return
    uid = await groups(ctx).unwarn_id(chat_id, int(cb.data.split(":")[2]))
    await cb.answer("✅ اخطار حذف شد." if uid else "این اخطار قبلاً حذف شده است.")
    if uid is not None:
        await modlog(cb.bot, ctx, chat_id, "unwarn", await _known(ctx, chat_id, uid),
                     by=Target.of(cb.from_user).handle)
        try:
            await cb.message.edit_text(f"{cb.message.html_text}\n\n" + text("g_warn_removed", admin=html(Target.of(cb.from_user).handle)))
        except TelegramAPIError:
            pass


@router.callback_query(F.data.regexp(r"^gw:up:\d+:(ban|mute)$"))
async def cb_unpunish(cb: CallbackQuery, ctx: AppContext) -> None:
    chat_id = cb.message.chat.id if cb.message else 0
    _, _, uid, mode = cb.data.split(":")
    if not await may(cb.bot, chat_id, cb.from_user.id, "can_restrict_members", mode):
        await cb.answer("⛔️ فقط مدیران گروه می‌توانند محدودیت را بردارند.", show_alert=True)
        return
    uid = int(uid)
    try:
        if mode == "ban":
            await cb.bot.unban_chat_member(chat_id, uid, only_if_banned=True)
        else:
            await cb.bot.restrict_chat_member(chat_id, uid, await group_permissions(cb.bot, chat_id),
                                              use_independent_chat_permissions=True)
    except TelegramAPIError as e:
        await cb.answer(plain(telegram_error(e))[:200], show_alert=True)
        return
    await cb.answer("✅ انجام شد.")
    await modlog(cb.bot, ctx, chat_id, "unban" if mode == "ban" else "unmute", await _known(ctx, chat_id, uid),
                 by=Target.of(cb.from_user).handle)
    try:
        await cb.message.edit_text(f"{cb.message.html_text}\n\n" + text("g_unpunished", admin=html(Target.of(cb.from_user).handle)))
    except TelegramAPIError:
        pass


@router.message(Command("unwarn", "rmwarn", prefix=PREFIX))
async def cmd_unwarn(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_restrict_members"):
        return
    t, _ = await target(msg, ctx, command.args)
    if t is None:
        return
    g = groups(ctx)
    if await g.unwarn_last(msg.chat.id, t.id):
        await modlog(msg.bot, ctx, msg.chat.id, "unwarn", t, by=by_of(msg))
        await reply(msg, text("g_unwarn", who=t, count=await g.warn_count(msg.chat.id, t.id),
                              limit=await g.get(msg.chat.id, "warn_limit")))
    else:
        await reply(msg, text("g_no_warns", who=t))


@router.message(Command("resetwarns", "resetwarn", prefix=PREFIX))
async def cmd_resetwarns(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_restrict_members"):
        return
    t, _ = await target(msg, ctx, command.args)
    if t is None:
        return
    n = await groups(ctx).reset_warns(msg.chat.id, t.id)
    if n:
        await modlog(msg.bot, ctx, msg.chat.id, "resetwarns", t, by=by_of(msg))
    await reply(msg, text("g_resetwarns" if n else "g_no_warns", who=t))


@router.message(Command("warns", prefix=PREFIX))
async def cmd_warns(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if command.args or (msg.reply_to_message and not msg.reply_to_message.forum_topic_created):
        t, _ = await target(msg, ctx, command.args)
        if t is None:
            return
    elif msg.from_user and msg.sender_chat is None:
        t = Target.of(msg.from_user)
    else:
        return
    g = groups(ctx)
    rows = await g.warns(msg.chat.id, t.id)
    limit = await g.get(msg.chat.id, "warn_limit")
    if not rows:
        await reply(msg, text("g_no_warns", who=t))
        return
    lines = [f"⚠️ اخطارهای کاربر {t.handle}: {len(rows)}/{limit}"]
    lines += [f"{i}. {esc(r['reason']) or '<i>بدون دلیل</i>'}" for i, r in enumerate(rows, 1)]
    await reply_list(msg, lines[0], lines[1:])


@router.message(Command("setwarnlimit", "warnlimit", prefix=PREFIX))
async def cmd_warnlimit(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    from ..core.utils import ascii_digits
    arg = ascii_digits((command.args or "").strip())
    if not arg.isdecimal() or not 1 <= int(arg) <= 100:
        cur = await groups(ctx).get(msg.chat.id, "warn_limit")
        await reply(msg, f"سقف اخطار فعلی: <b>{cur}</b>\nبرای تغییر: <code>/setwarnlimit 3</code> (۱ تا ۱۰۰)")
        return
    await groups(ctx).set(msg.chat.id, warn_limit=int(arg))
    await reply(msg, f"✅ سقف اخطار روی <b>{arg}</b> تنظیم شد.")


@router.message(Command("setwarnmode", "warnmode", prefix=PREFIX))
async def cmd_warnmode(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    parts = (command.args or "").lower().split()
    mode = parts[0] if parts else ""
    if mode not in ("ban", "mute", "kick", "tban", "tmute"):
        conf = await groups(ctx).conf(msg.chat.id)
        await reply(msg, f"عمل فعلی در سقف اخطار: <b>{MODE_FA[conf['warn_mode']]}</b>"
                         + (f" ({human_duration(conf['warn_time'])})" if conf['warn_time'] else "")
                         + "\nبرای تغییر: <code>/setwarnmode ban</code> یا <code>mute</code> یا <code>kick</code> "
                           "یا <code>tban 1d</code> یا <code>tmute 2h</code>")
        return
    seconds = 0
    if mode.startswith("t"):
        seconds = parse_duration(parts[1] if len(parts) > 1 else None) or 0
        if not seconds:
            await notice(msg, "⚠️ مدت را هم بنویسید، مثلاً <code>/setwarnmode tmute 2h</code>")
            return
        mode = mode[1:]
    await groups(ctx).set(msg.chat.id, warn_mode=mode, warn_time=seconds)
    await reply(msg, f"✅ در سقف اخطار، کاربر {MODE_FA[mode]} می‌شود"
                     + (f" به مدت {human_duration(seconds)}" if seconds else "") + ".")


# ---- messages ----------------------------------------------------------------------------------------------
@router.message(Command("del", prefix=PREFIX))
async def cmd_del(msg: Message, ctx: AppContext) -> None:
    if not await require(msg, "can_delete_messages"):
        return
    if msg.reply_to_message is None or msg.reply_to_message.forum_topic_created:
        await notice(msg, "⚠️ روی پیامی که باید حذف شود ریپلای کنید.")
        return
    await delete(msg.bot, msg.chat.id, msg.reply_to_message.message_id)
    await delete(msg.bot, msg.chat.id, msg.message_id)


@router.message(Command("purge", prefix=PREFIX))
async def cmd_purge(msg: Message, ctx: AppContext) -> None:
    """Delete every message from the replied-to one up to the command."""
    if not await require(msg, "can_delete_messages"):
        return
    if msg.reply_to_message is None or msg.reply_to_message.forum_topic_created:
        await notice(msg, "⚠️ روی اولین پیامی که باید پاک شود ریپلای کنید؛ همه‌ی پیام‌ها از آن تا این دستور حذف می‌شوند.")
        return
    first, last = msg.reply_to_message.message_id, msg.message_id
    if last - first > 1000:
        await notice(msg, "⚠️ حداکثر ۱۰۰۰ پیام را می‌توان یک‌جا پاک کرد.")
        return
    ids = list(range(first, last + 1))
    unknown = 0
    if msg.chat.is_forum:                            # the other topics' messages lie between them: they must stay
        from .protect import TOPIC_OF, topic_of
        here = topic_of(msg)
        unknown = sum((msg.chat.id, i) not in TOPIC_OF for i in ids[1:-1])     # sent before the bot's last start
        ids = [i for i in ids if i in (first, last) or TOPIC_OF.get((msg.chat.id, i)) == here]
    done = 0
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        try:
            await msg.bot.delete_messages(msg.chat.id, chunk)
            done += len(chunk)
        except TelegramAPIError as e:
            await notice(msg, telegram_error(e))
            return
    await modlog(msg.bot, ctx, msg.chat.id, "purge", by=by_of(msg), extra=f"🗑 {max(done - 1, 0)} پیام")
    try:
        # (a few numbers are always unknown: deleted messages and the bot's own ones)
        note = ("\n<i>پیام‌هایی که پیش از آخرین روشن شدن ربات فرستاده شده‌اند ماندند، چون معلوم نیست مال کدام تاپیک‌اند.</i>"
                if unknown > 5 and unknown >= len(ids) else "")
        sent = await msg.bot.send_message(msg.chat.id, text("g_purged", count=max(done - 1, 0)) + note,
                                          message_thread_id=msg.message_thread_id if msg.is_topic_message else None)
        await ctx.cleaner.track(msg.chat.id, sent.message_id, "notice", 30)
    except TelegramAPIError:
        pass


@router.message(Command("pin", prefix=PREFIX))
async def cmd_pin(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_pin_messages"):
        return
    if msg.reply_to_message is None or msg.reply_to_message.forum_topic_created:
        await notice(msg, "⚠️ روی پیامی که باید سنجاق شود ریپلای کنید.")
        return
    loud = (command.args or "").strip().lower() in ("loud", "notify", "اعلان")
    try:
        await msg.bot.pin_chat_message(msg.chat.id, msg.reply_to_message.message_id, disable_notification=not loud)
    except TelegramAPIError as e:
        await notice(msg, telegram_error(e))
        return
    await modlog(msg.bot, ctx, msg.chat.id, "pin", by=by_of(msg))


@router.message(Command("unpin", prefix=PREFIX))
async def cmd_unpin(msg: Message, ctx: AppContext) -> None:
    if not await require(msg, "can_pin_messages"):
        return
    try:
        if msg.reply_to_message and not msg.reply_to_message.forum_topic_created:
            await msg.bot.unpin_chat_message(msg.chat.id, message_id=msg.reply_to_message.message_id)
        else:
            await msg.bot.unpin_chat_message(msg.chat.id)
        await reply(msg, "📌 سنجاق برداشته شد.")
    except TelegramAPIError as e:
        await notice(msg, telegram_error(e))


@router.message(Command("unpinall", prefix=PREFIX))
async def cmd_unpinall(msg: Message, ctx: AppContext) -> None:
    if not await require(msg, "can_pin_messages"):
        return
    try:
        await msg.bot.unpin_all_chat_messages(msg.chat.id)
        await reply(msg, "📌 همه‌ی سنجاق‌ها برداشته شد.")
    except TelegramAPIError as e:
        await notice(msg, telegram_error(e))


# ---- limited admins ----------------------------------------------------------------------------------------
async def _promoter(msg: Message, ctx: AppContext, args: str | None) -> Target | None:
    """The person /promote or /demote is about, if the sender may use it (an admin who may add admins)."""
    if msg.sender_chat is not None or msg.from_user is None:      # an anonymous admin's rights are unknown
        await notice(msg, "⚠️ این دستور را با حساب خودتان بفرستید، نه به‌صورت مدیر ناشناس.")
        return None
    if not await require(msg, "can_promote_members"):
        return None
    t, _ = await target(msg, ctx, args)
    if t is None:
        return None
    if t.channel or t.is_bot or t.id in (msg.bot.id, msg.from_user.id):
        await notice(msg, "⚠️ این دستور فقط برای یک عضو دیگر گروه (نه ربات یا کانال) است.")
        return None
    forget_admins(msg.chat.id, t.id)                              # their rights as they are now
    return t


@router.message(Command("promote", prefix=PREFIX))
async def cmd_promote(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    t = await _promoter(msg, ctx, command.args)
    if t is None:
        return
    perms = await groups(ctx).mod_perms(msg.chat.id, t.id)
    already = await is_admin(msg.bot, msg.chat.id, t.id)
    if perms is None and already:
        await notice(msg, f"ℹ️ کاربر {t.handle} از قبل مدیر است؛ دسترسی او تغییری نکرد.")
        return
    perms = set(MOD_DEFAULT) if perms is None else perms          # promoted again: their chosen permissions stay
    if not already:                                               # never more than the sender has themselves
        perms = await grantable(msg.bot, msg.chat.id, msg.from_user.id, perms)
        if not perms:
            await notice(msg, "⛔️ فقط دسترسی‌هایی را می‌توانید بدهید که خودتان در تلگرام دارید؛ شما هیچ‌کدام را ندارید.")
            return
    try:
        await set_mod_rights(msg.bot, msg.chat.id, t.id, perms)
    except TelegramAPIError as e:
        await notice(msg, telegram_error(e))
        return
    await groups(ctx).set_mod(msg.chat.id, t.id, t.name, perms, msg.from_user.id)
    await modlog(msg.bot, ctx, msg.chat.id, "promote", t, by=by_of(msg))
    may_do = "، ".join(label for key, (label, _) in MOD_PERMS.items() if key in perms) or "هیچ"
    await reply(msg, text("g_promoted", who=t, perms=may_do))


@router.message(Command("demote", prefix=PREFIX))
async def cmd_demote(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    t = await _promoter(msg, ctx, command.args)
    if t is None:
        return
    if await groups(ctx).mod_perms(msg.chat.id, t.id) is None:
        await notice(msg, "ℹ️ این شخص با /promote مدیر نشده است؛ از تنظیمات خود گروه در تلگرام تغییرش دهید.")
        return
    try:
        await end_mod(msg.bot, msg.chat.id, t.id)
    except TelegramAPIError as e:
        await notice(msg, telegram_error(e))
        return
    await modlog(msg.bot, ctx, msg.chat.id, "demote", t, by=by_of(msg))
    await reply(msg, text("g_demoted", who=t))
