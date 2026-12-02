"""The bot joining a group, welcoming / saying goodbye, the join captcha and the rules."""
from __future__ import annotations

import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from ..context import AppContext
from .common import (MUTED, PREFIX, command_html, delete, fill, group_permissions, groups, human_duration, is_admin,
                     log, notice, parse_duration, punish, reply, require, text, user_mention)
from .render import Content, deliver
from .texts import html

router = Router(name="group-greet")


def allowed_to_add(ctx: AppContext, role: str | None) -> bool:
    return bool(ctx.settings.get("groups_open")) or role in ("owner", "admin")


async def bot_added(msg: Message, ctx: AppContext) -> None:
    adder = msg.from_user
    role = await ctx.role_of(adder.id) if adder else None
    if not allowed_to_add(ctx, role):
        try:
            await msg.bot.send_message(msg.chat.id, "⛔️ این ربات فقط گروه‌هایی را مدیریت می‌کند که مدیران ربات اضافه کرده‌اند.")
            await msg.bot.leave_chat(msg.chat.id)
        except TelegramAPIError:
            pass
        return
    await groups(ctx).register(msg.chat.id, msg.chat.title or "", adder.id if adder else None)
    await ctx.audit(adder.id if adder else None, "group_add", f"{msg.chat.id} {msg.chat.title}")
    try:
        await msg.bot.send_message(msg.chat.id, text("g_intro"))
    except TelegramAPIError as e:
        log.warning("intro in %s failed: %s", msg.chat.id, e)


async def _welcome(msg: Message, ctx: AppContext, user, captcha: bool) -> None:
    g = groups(ctx)
    conf = await g.conf(msg.chat.id)
    if not conf["welcome_on"] and not captcha:
        return
    count = None
    if conf["welcome_on"] and "{count}" in conf["welcome"]:
        try:
            count = await msg.bot.get_chat_member_count(msg.chat.id)
        except TelegramAPIError:
            pass
    body = fill(conf["welcome"], user, msg.chat.title or "", count) if conf["welcome_on"] else ""
    thread = msg.message_thread_id if msg.is_topic_message else None
    if captcha:                          # the captcha button is answered and edited: always a simple message
        line = text("g_captcha", user=html(user_mention(user)), duration=human_duration(conf["captcha_time"]))
        markup = InlineKeyboardMarkup(inline_keyboard=[[ctx.buttons.make("g_captcha", f"gcap:{user.id}")]])
        try:
            sent = await msg.bot.send_message(msg.chat.id, "\n\n".join(x for x in (body, line) if x), reply_markup=markup,
                                              message_thread_id=thread)
        except TelegramAPIError as e:
            log.warning("captcha in %s failed: %s", msg.chat.id, e)
            return
    else:
        sent = await deliver(msg.bot, ctx, msg.chat.id, Content(html=body, rich=conf["welcome_rich"]), thread_id=thread)
        if sent is None:
            return
    if conf["clean_welcome"]:
        await delete(msg.bot, msg.chat.id, conf["last_welcome"])
        await g.set(msg.chat.id, last_welcome=sent.message_id)
    if captcha:
        await ctx.db.execute("INSERT OR REPLACE INTO group_captcha(chat_id, user_id, message_id, deadline) "
                             "VALUES(?,?,?,?)", (msg.chat.id, user.id, sent.message_id,
                                                 int(time.time()) + conf["captcha_time"]))


@router.message(F.new_chat_members)
async def on_join(msg: Message, ctx: AppContext) -> None:
    g = groups(ctx)
    if any(u.id == msg.bot.id for u in msg.new_chat_members):
        await bot_added(msg, ctx)
        return
    if not await g.known(msg.chat.id):
        return
    conf = await g.conf(msg.chat.id)
    if conf["clean_service"]:
        await delete(msg.bot, msg.chat.id, msg.message_id)
    adder_admin = msg.from_user is not None and await is_admin(msg.bot, msg.chat.id, msg.from_user.id)
    for user in msg.new_chat_members:
        await g.seen(msg.chat.id, user)
        if user.is_bot:
            if "bots" in conf["locks"] and not adder_admin:
                try:
                    await punish(msg.bot, msg.chat.id, user.id, "kick")
                    await msg.bot.send_message(msg.chat.id, text("g_bots_locked"))
                except TelegramAPIError:
                    pass
            continue
        captcha = conf["captcha_on"] and not adder_admin
        if captcha:
            try:
                await msg.bot.restrict_chat_member(msg.chat.id, user.id, MUTED, use_independent_chat_permissions=True)
            except TelegramAPIError as e:
                log.info("captcha restrict failed in %s: %s", msg.chat.id, e)
                captcha = False
        await _welcome(msg, ctx, user, captcha)


@router.message(F.left_chat_member)
async def on_leave(msg: Message, ctx: AppContext) -> None:
    g = groups(ctx)
    if msg.left_chat_member.id == msg.bot.id:
        await g.deactivate(msg.chat.id)
        return
    if not await g.known(msg.chat.id):
        return
    conf = await g.conf(msg.chat.id)
    if conf["clean_service"]:
        await delete(msg.bot, msg.chat.id, msg.message_id)
    await ctx.db.execute("DELETE FROM group_captcha WHERE chat_id=? AND user_id=?",
                         (msg.chat.id, msg.left_chat_member.id))
    if conf["goodbye_on"] and not msg.left_chat_member.is_bot:
        try:
            await msg.bot.send_message(msg.chat.id, fill(conf["goodbye"], msg.left_chat_member, msg.chat.title or ""))
        except TelegramAPIError:
            pass


@router.message(F.migrate_to_chat_id)
async def on_migrate(msg: Message, ctx: AppContext) -> None:
    await groups(ctx).migrate(msg.chat.id, msg.migrate_to_chat_id)


@router.callback_query(F.data.startswith("gcap:"))
async def cb_captcha(cb: CallbackQuery, ctx: AppContext) -> None:
    uid = int(cb.data.split(":")[1])
    chat_id = cb.message.chat.id if cb.message else 0
    if cb.from_user.id != uid:
        await cb.answer("این دکمه برای عضو جدید است، نه شما. 🙂", show_alert=True)
        return
    n = await ctx.db.rowcount("DELETE FROM group_captcha WHERE chat_id=? AND user_id=?", (chat_id, uid))
    if not n:
        await cb.answer("قبلاً تایید شده‌اید.")
        return
    try:
        await cb.bot.restrict_chat_member(chat_id, uid, await group_permissions(cb.bot, chat_id),
                                          use_independent_chat_permissions=True)
    except TelegramAPIError as e:
        log.warning("captcha release failed in %s: %s", chat_id, e)
    await cb.answer("✅ خوش آمدید! حالا می‌توانید پیام بدهید.")
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        pass


async def expire_captchas(bot: Bot, ctx: AppContext, now: int) -> None:
    """New members who never pressed the captcha button are removed (they can join again)."""
    for r in await ctx.db.fetchall("SELECT chat_id, user_id, message_id FROM group_captcha WHERE deadline<? LIMIT 100",
                                   (now,)):
        await ctx.db.execute("DELETE FROM group_captcha WHERE chat_id=? AND user_id=?", (r["chat_id"], r["user_id"]))
        try:
            await punish(bot, r["chat_id"], r["user_id"], "kick")
        except TelegramAPIError as e:
            log.info("captcha kick failed in %s: %s", r["chat_id"], e)
        await delete(bot, r["chat_id"], r["message_id"])


# ---- settings commands -------------------------------------------------------------------------------------
ON = ("on", "yes", "روشن", "1", "true")
OFF = ("off", "no", "خاموش", "0", "false")


async def _switch(msg: Message, ctx: AppContext, args: str | None, key: str, title: str) -> bool | None:
    """on/off argument -> saved; no argument -> shows the current state. Returns the new value or None."""
    arg = (args or "").strip().lower()
    if arg in ON or arg in OFF:
        await groups(ctx).set(msg.chat.id, **{key: arg in ON})
        await reply(msg, f"✅ {title}: <b>{'روشن' if arg in ON else 'خاموش'}</b>")
        return arg in ON
    cur = await groups(ctx).get(msg.chat.id, key)
    await reply(msg, f"{title}: <b>{'روشن' if cur else 'خاموش'}</b>\nبرای تغییر: <code>on</code> یا <code>off</code> را بعد از دستور بنویسید.")
    return None


SHORTCODES = ("\n\n<i>شورت‌کدها:</i> <code>{first}</code> <code>{last}</code> <code>{fullname}</code> "
              "<code>{username}</code> <code>{mention}</code> <code>{id}</code> <code>{chatname}</code> <code>{count}</code>")


@router.message(Command("welcome", prefix=PREFIX))
async def cmd_welcome(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    if (command.args or "").strip():
        await _switch(msg, ctx, command.args, "welcome_on", "👋 خوش‌آمدگویی")
        return
    conf = await groups(ctx).conf(msg.chat.id)
    await reply(msg, f"👋 خوش‌آمدگویی: <b>{'روشن' if conf['welcome_on'] else 'خاموش'}</b> · "
                     f"پاک کردن خوش‌آمد قبلی: <b>{'روشن' if conf['clean_welcome'] else 'خاموش'}</b>\n"
                     f"متن فعلی:\n\n{conf['welcome']}\n\n"
                     "تغییر متن: <code>/setwelcome متن</code> · روشن/خاموش: <code>/welcome on|off</code>" + SHORTCODES)


@router.message(Command("setwelcome", prefix=PREFIX))
async def cmd_setwelcome(msg: Message, ctx: AppContext) -> None:
    if not await require(msg, "can_change_info"):
        return
    text = command_html(msg) or (msg.reply_to_message.html_text if msg.reply_to_message and msg.reply_to_message.text else "")
    if not text:
        await notice(msg, "⚠️ متن خوش‌آمد را بعد از دستور بنویسید (یا روی یک پیام ریپلای کنید)." + SHORTCODES)
        return
    await groups(ctx).set(msg.chat.id, welcome=text, welcome_on=True)
    await reply(msg, "✅ متن خوش‌آمد ذخیره شد و خوش‌آمدگویی روشن است.")


@router.message(Command("resetwelcome", prefix=PREFIX))
async def cmd_resetwelcome(msg: Message, ctx: AppContext) -> None:
    if not await require(msg, "can_change_info"):
        return
    from .store import DEFAULT_CONF
    await groups(ctx).set(msg.chat.id, welcome=DEFAULT_CONF["welcome"])
    await reply(msg, "✅ متن خوش‌آمد به حالت پیش‌فرض برگشت.")


@router.message(Command("goodbye", prefix=PREFIX))
async def cmd_goodbye(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    if (command.args or "").strip():
        await _switch(msg, ctx, command.args, "goodbye_on", "👋 پیام خداحافظی")
        return
    conf = await groups(ctx).conf(msg.chat.id)
    await reply(msg, f"👋 پیام خداحافظی: <b>{'روشن' if conf['goodbye_on'] else 'خاموش'}</b>\nمتن فعلی:\n\n"
                     f"{conf['goodbye']}\n\nتغییر متن: <code>/setgoodbye متن</code> · روشن/خاموش: "
                     "<code>/goodbye on|off</code>" + SHORTCODES)


@router.message(Command("setgoodbye", prefix=PREFIX))
async def cmd_setgoodbye(msg: Message, ctx: AppContext) -> None:
    if not await require(msg, "can_change_info"):
        return
    text = command_html(msg)
    if not text:
        await notice(msg, "⚠️ متن خداحافظی را بعد از دستور بنویسید." + SHORTCODES)
        return
    await groups(ctx).set(msg.chat.id, goodbye=text, goodbye_on=True)
    await reply(msg, "✅ متن خداحافظی ذخیره شد و روشن است.")


@router.message(Command("cleanwelcome", prefix=PREFIX))
async def cmd_cleanwelcome(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if await require(msg, "can_change_info"):
        await _switch(msg, ctx, command.args, "clean_welcome", "🧹 پاک کردن خوش‌آمد قبلی")


@router.message(Command("cleanservice", prefix=PREFIX))
async def cmd_cleanservice(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if await require(msg, "can_change_info"):
        await _switch(msg, ctx, command.args, "clean_service", "🧹 حذف پیام‌های «عضو شد / رفت»")


@router.message(Command("captcha", prefix=PREFIX))
async def cmd_captcha(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_restrict_members"):
        return
    parts = (command.args or "").split()
    if parts and (secs := parse_duration(parts[0])):
        if not 30 <= secs <= 86400:
            await notice(msg, "⚠️ مهلت کپچا باید بین ۳۰ ثانیه و ۱ روز باشد.")
            return
        await groups(ctx).set(msg.chat.id, captcha_time=secs)
        await reply(msg, f"✅ مهلت کپچا: <b>{human_duration(secs)}</b>")
        return
    if not parts:
        conf = await groups(ctx).conf(msg.chat.id)
        await reply(msg, f"🤖 کپچای ورود: <b>{'روشن' if conf['captcha_on'] else 'خاموش'}</b> · مهلت: "
                         f"<b>{human_duration(conf['captcha_time'])}</b>\nعضو جدید تا دکمه‌ی «من ربات نیستم» را نزند "
                         "نمی‌تواند پیام بدهد و بعد از مهلت حذف می‌شود.\n"
                         "<code>/captcha on|off</code> · مهلت: <code>/captcha 5m</code>")
        return
    await _switch(msg, ctx, command.args, "captcha_on", "🤖 کپچای ورود")


# ---- rules -------------------------------------------------------------------------------------------------
@router.message(Command("rules", prefix=PREFIX))
async def cmd_rules(msg: Message, ctx: AppContext) -> None:
    await send_rules(msg, ctx)


async def send_rules(msg: Message, ctx: AppContext) -> None:
    conf = await groups(ctx).conf(msg.chat.id)
    if not conf["rules"]:
        await notice(msg, text("g_no_rules"))
        return
    head = text("g_rules_head", chatname=msg.chat.title or "")
    r = msg.reply_to_message
    to = r.message_id if r is not None and not r.forum_topic_created else msg.message_id
    content = Content(html=conf["rules"], title=head, rich=True) if conf["rules_rich"] else \
        Content(html=f"{head}\n\n{conf['rules']}")
    await deliver(msg.bot, ctx, msg.chat.id, content, reply_to=to,
                  thread_id=msg.message_thread_id if msg.is_topic_message else None)


@router.message(Command("setrules", prefix=PREFIX))
async def cmd_setrules(msg: Message, ctx: AppContext) -> None:
    if not await require(msg, "can_change_info"):
        return
    text = command_html(msg) or (msg.reply_to_message.html_text if msg.reply_to_message and msg.reply_to_message.text else "")
    if not text:
        await notice(msg, "⚠️ متن قوانین را بعد از دستور بنویسید یا روی پیام قوانین ریپلای کنید.")
        return
    await groups(ctx).set(msg.chat.id, rules=text)
    await reply(msg, "✅ قوانین ذخیره شد. همه با /rules می‌بینند.")


@router.message(Command("clearrules", "resetrules", prefix=PREFIX))
async def cmd_clearrules(msg: Message, ctx: AppContext) -> None:
    if not await require(msg, "can_change_info"):
        return
    await groups(ctx).set(msg.chat.id, rules="")
    await reply(msg, "✅ قوانین پاک شد.")
