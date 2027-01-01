"""The bot joining a group, welcoming / saying goodbye, the join captcha and the rules."""
from __future__ import annotations

import asyncio
import random
import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Chat, ChatMemberUpdated, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..commands import set_for_mod
from ..context import AppContext
from ..core.htmlutil import esc
from ..services import bans
from ..services.cleaner import Recent
from .common import (ANON_ADMIN, Target, MUTED, PREFIX, anonymous_admin, bind, command_html, delete, fill, forget_admins, group_permissions,
                     groups,
                     human_duration, is_admin,
                     log, notice, parse_duration, punish, reply, require, rtl, text)
from .render import Content, deliver, length_problem

router = Router(name="group-greet")


def allowed_to_add(ctx: AppContext, role: str | None) -> bool:
    return bool(ctx.settings.get("groups_open")) or role in ("owner", "admin")


async def responsible_admin(bot: Bot, ctx: AppContext, msg: Message) -> int | None:
    """The bot owner / admin this group is managed for, or None when nobody allowed did it.

    Someone who adds the bot (or uses a command) as an *anonymous admin* is shown by Telegram as @GroupAnonymousBot,
    so their identity is unknown; the group is accepted only when one of the bot's own owners / admins is the creator
    or an admin of that group (Telegram's answer, which nobody can fake)."""
    if ctx.settings.get("groups_open"):
        user = msg.from_user
        return user.id if user is not None and user.id != ANON_ADMIN and msg.sender_chat is None else 0
    user = msg.from_user
    if user is not None and user.id != ANON_ADMIN and msg.sender_chat is None:
        return user.id if allowed_to_add(ctx, await ctx.role_of(user.id)) else None
    if not anonymous_admin(msg) and not (user is not None and user.id == ANON_ADMIN):
        return None                                      # a channel or anything else: never
    for uid in await ctx.admin_ids("settings"):
        if await is_admin(bot, msg.chat.id, uid):
            return uid
    return None


async def tell_owners(bot: Bot, ctx: AppContext, html_text: str) -> None:
    """A note to the bot's owners in private (the bot joined / was refused a group)."""
    for uid in await ctx.admin_ids("admins"):
        try:
            await bot.send_message(uid, html_text)
        except TelegramAPIError:
            pass


_BOT_ADD_LOCKS: dict[int, asyncio.Lock] = {}


def _bot_add_lock(chat_id: int) -> asyncio.Lock:
    if len(_BOT_ADD_LOCKS) > 5000:
        for k in [k for k, lk in _BOT_ADD_LOCKS.items() if not lk.locked()]:
            _BOT_ADD_LOCKS.pop(k, None)
    return _BOT_ADD_LOCKS.setdefault(chat_id, asyncio.Lock())


async def _handle_bot_added(bot: Bot, ctx: AppContext, chat: Chat, who: int | None, adder_id: int | None) -> None:
    """Register or refuse a newly joined group exactly once even if both new_chat_members and my_chat_member fire."""
    async with _bot_add_lock(chat.id):
        if not first_time(chat.id, bot.id, "bot_add"):
            return
        if await groups(ctx).known(chat.id):
            return
        title = esc(chat.title or str(chat.id))
        if who is None:
            try:
                await bot.send_message(chat.id, "⛔️ این ربات فقط گروه‌هایی را مدیریت می‌کند که مدیران ربات اضافه کرده‌اند.")
            except TelegramAPIError:
                pass
            try:
                await bot.leave_chat(chat.id)
            except TelegramAPIError as e:                # still in the group: the next join update must try again
                log.warning("leaving refused group %s failed: %s", chat.id, e)
                forget_recent(chat.id, bot.id, "bot_add")
            await ctx.audit(adder_id, "group_refused", f"{chat.id} {chat.title}")
            await tell_owners(bot, ctx, f"⛔️ یک نفر ربات را به گروه «{title}» اضافه کرد؛ چون مدیر ربات نبود، ربات "
                                        f"خارج شد.\n🆔 <code>{chat.id}</code>")
            return
        await groups(ctx).register(chat.id, chat.title or "", who or None)
        await ctx.audit(who or None, "group_add", f"{chat.id} {chat.title}")
        await tell_owners(bot, ctx, f"👥 ربات به گروه «{title}» اضافه شد و مدیریتش را شروع کرد.\n"
                                    f"🆔 <code>{chat.id}</code> · تنظیمات: /admin ← ⚙️ تنظیمات ← 👥 گروه")
        try:
            from .profiles import intro_hint, intro_markup      # ⚡️ quick setup: a profile in one tap
            from .common import BASIC_HINT, is_basic
            await bot.send_message(chat.id, text("g_intro") + intro_hint()
                                   + (f"\n\n{BASIC_HINT}" if is_basic(chat) else ""), reply_markup=intro_markup())
        except TelegramAPIError as e:
            log.warning("intro in %s failed: %s", chat.id, e)


async def bot_added(msg: Message, ctx: AppContext) -> None:
    who = await responsible_admin(msg.bot, ctx, msg)
    adder = msg.from_user
    await _handle_bot_added(msg.bot, ctx, msg.chat, who, adder.id if adder else None)


JOIN_DEDUP = 120                     # seconds: a join seen twice (service message + member update) counts once
_recent: dict[tuple[int, int, str], float] = Recent(20000)


def first_time(chat_id: int, user_id: int, what: str) -> bool:
    """True the first time this join / leave is seen (both the service message and the member update report it)."""
    now = time.monotonic()
    key = (chat_id, user_id, what)
    if now - _recent.get(key, -1e9) < JOIN_DEDUP:
        return False
    _recent[key] = now
    return True


def forget_recent(chat_id: int, user_id: int, what: str) -> None:
    """Allow a genuine rejoin (e.g. after leaving or failing captcha) to be processed immediately."""
    _recent.pop((chat_id, user_id, what), None)


async def remember_error(ctx: AppContext, chat_id: int, errors: list[str]) -> None:
    """The latest message the bot could not send in a group, for the panel (cleared by the next success)."""
    g = groups(ctx)
    error = errors[0] if errors else ""
    if await g.get(chat_id, "last_error") != error:
        await g.set(chat_id, last_error=error)


async def send_welcome(bot: Bot, ctx: AppContext, chat: Chat, user, thread: int | None) -> None:
    g = groups(ctx)
    conf = await g.conf(chat.id)
    if not conf["welcome_on"]:
        return
    count = None
    if "{count}" in conf["welcome"]:
        try:
            count = await bot.get_chat_member_count(chat.id)
        except TelegramAPIError:
            pass
    errors: list[str] = []
    sent = await deliver(bot, ctx, chat.id, Content(html=rtl(fill(conf["welcome"], user, chat.title or "", count)),
                                                    rich=bool(conf["welcome_rich"])),
                         thread_id=thread, errors=errors, warnings=errors)
    await remember_error(ctx, chat.id, errors)
    if sent is not None and conf["clean_welcome"]:
        await delete(bot, chat.id, conf["last_welcome"])
        await g.set(chat.id, last_welcome=sent.message_id)


async def already_muted(bot: Bot, chat_id: int, user_id: int) -> bool:
    """Someone an admin muted who left and came back: the captcha must not unmute them."""
    try:
        m = await bot.get_chat_member(chat_id, user_id)
    except TelegramAPIError:
        return False
    return m.status == "restricted" and not getattr(m, "can_send_messages", True)


async def start_captcha(bot: Bot, ctx: AppContext, chat: Chat, user, thread: int | None) -> bool:
    """Mute the newcomer until they press the button. False when that is not possible (no welcome is held back)."""
    conf = await groups(ctx).conf(chat.id)
    try:
        await bot.restrict_chat_member(chat.id, user.id, MUTED, use_independent_chat_permissions=True)
    except TelegramAPIError as e:
        log.info("captcha restrict failed in %s: %s", chat.id, e)
        return False
    question, answer, choices = captcha_question()
    line = text("g_captcha", who=Target.of(user), duration=human_duration(conf["captcha_time"]),
                question=question)
    raw = ctx.texts.raw("g_captcha")
    if "{question}" not in raw and "‹question›" not in raw:      # a text edited before the sum existed
        line += f"\n🔢 <b>{esc(question)}</b>"
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=str(c), callback_data=f"gcap:{user.id}:{c}")
                                                    for c in choices]])
    try:
        sent = await bot.send_message(chat.id, line, reply_markup=markup, message_thread_id=thread)
    except TelegramAPIError as e:
        log.warning("captcha in %s failed: %s", chat.id, e)
        await remember_error(ctx, chat.id, [str(getattr(e, "message", e))[:300]])
        # rollback restriction so the user is not silently muted and later kicked without seeing the question
        try:
            await bot.restrict_chat_member(chat.id, user.id, await group_permissions(bot, chat.id),
                                           use_independent_chat_permissions=True)
        except TelegramAPIError:
            pass
        return False
    # the captcha message is never "the previous welcome": a second newcomer can't remove the first one's button
    await ctx.db.execute("INSERT OR REPLACE INTO group_captcha(chat_id, user_id, message_id, deadline, answer) "
                         "VALUES(?,?,?,?,?)",
                         (chat.id, user.id, sent.message_id, int(time.time()) + conf["captcha_time"], answer))
    return True


_RNG = random.SystemRandom()


def captcha_question() -> tuple[str, int, list[int]]:
    """(question, answer, 4 shuffled choices): a small sum, so pressing the only button is no longer enough."""
    a, b = _RNG.randint(1, 9), _RNG.randint(1, 9)
    answer = a + b
    wrong = _RNG.sample([n for n in range(2, 19) if n != answer], 3)
    choices = [answer, *wrong]
    _RNG.shuffle(choices)
    return f"{a} + {b} = ؟", answer, choices


async def member_joined(bot: Bot, ctx: AppContext, chat: Chat, user, adder_id: int | None, thread: int | None) -> None:
    """A person (or a bot) joined: bot lock, captcha, welcome. Called for the service message and the member update;
    only the first of the two does anything."""
    if not first_time(chat.id, user.id, "join"):
        return
    g = groups(ctx)
    conf = await g.conf(chat.id)
    await g.seen(chat.id, user)
    if not user.is_bot and await bans.globally_banned(ctx, user.id) and \
            await bans.remove_from_group(bot, ctx, chat.id, user.id):
        return                                           # banned from the bot and every group: no captcha, no welcome
    adder_admin = adder_id is not None and adder_id != user.id and await is_admin(bot, chat.id, adder_id)
    if not user.is_bot:                                  # the newcomer limits count from now (not for admins' guests)
        await g.joined(chat.id, user.id, None if adder_admin else int(time.time()))
    if user.is_bot:
        if "bots" in conf["locks"] and not adder_admin:
            try:
                await punish(bot, chat.id, user.id, "kick")
                await bot.send_message(chat.id, text("g_bots_locked"), message_thread_id=thread)
            except TelegramAPIError:
                pass
        return
    if conf["captcha_on"] and not adder_admin and not await is_admin(bot, chat.id, user.id) and \
            not await already_muted(bot, chat.id, user.id):
        if await start_captcha(bot, ctx, chat, user, thread):
            return                                       # welcomed after passing the captcha
    await send_welcome(bot, ctx, chat, user, thread)


async def drop_captcha(bot: Bot, ctx: AppContext, chat_id: int, user_id: int) -> None:
    """An admin punished a newcomer who has not answered the captcha yet: the question goes, so pressing its button
    later can't lift the admin's mute."""
    row = await ctx.db.fetchone("SELECT message_id FROM group_captcha WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    if row is not None:
        await ctx.db.execute("DELETE FROM group_captcha WHERE chat_id=? AND user_id=?", (chat_id, user_id))
        await delete(bot, chat_id, row["message_id"])


async def member_left(bot: Bot, ctx: AppContext, chat: Chat, user, thread: int | None = None,
                      removed: bool = False) -> None:
    """Someone is no longer in the group. `removed`: banned or kicked (by the bot or an admin), not left by
    themselves: no goodbye for them."""
    if not first_time(chat.id, user.id, "leave"):
        return
    forget_recent(chat.id, user.id, "join")              # if they rejoin right away, captcha & newcomer limits must run
    row = await ctx.db.fetchone("SELECT message_id FROM group_captcha WHERE chat_id=? AND user_id=?", (chat.id, user.id))
    if row is not None:                                  # left before answering the captcha: its message goes too
        await ctx.db.execute("DELETE FROM group_captcha WHERE chat_id=? AND user_id=?", (chat.id, user.id))
        await delete(bot, chat.id, row["message_id"])
    conf = await groups(ctx).conf(chat.id)
    if conf["goodbye_on"] and not user.is_bot and not removed:
        errors: list[str] = []
        await deliver(bot, ctx, chat.id, Content(html=rtl(fill(conf["goodbye"], user, chat.title or ""))),
                      thread_id=thread, errors=errors)
        if errors:                                       # e.g. a broken text: the panel shows why nothing came
            await remember_error(ctx, chat.id, errors)


@router.message(F.new_chat_members)
async def on_join(msg: Message, ctx: AppContext) -> None:
    g = groups(ctx)
    if any(u.id == msg.bot.id for u in msg.new_chat_members):
        await bot_added(msg, ctx)
        return
    if not await g.known(msg.chat.id):
        return
    if await g.get(msg.chat.id, "clean_service"):
        await delete(msg.bot, msg.chat.id, msg.message_id)
    thread = msg.message_thread_id if msg.is_topic_message else None
    for user in msg.new_chat_members:
        await member_joined(msg.bot, ctx, msg.chat, user, msg.from_user.id if msg.from_user else None, thread)


@router.message(F.left_chat_member)
async def on_leave(msg: Message, ctx: AppContext) -> None:
    g = groups(ctx)
    if msg.left_chat_member.id == msg.bot.id:
        forget_recent(msg.chat.id, msg.bot.id, "bot_add")
        await g.deactivate(msg.chat.id)
        return
    if not await g.known(msg.chat.id):
        return
    if await g.get(msg.chat.id, "clean_service"):
        await delete(msg.bot, msg.chat.id, msg.message_id)
    thread = msg.message_thread_id if msg.is_topic_message else None
    removed = msg.from_user is not None and msg.from_user.id != msg.left_chat_member.id
    await member_left(msg.bot, ctx, msg.chat, msg.left_chat_member, thread=thread, removed=removed)


IN = ("member", "administrator", "creator")


def inside(m) -> bool:
    return m.status in IN or (m.status == "restricted" and getattr(m, "is_member", False))


@router.chat_member()
async def on_member_update(event: ChatMemberUpdated, ctx: AppContext) -> None:
    """Joins and leaves also come as member updates (needed where Telegram hides "X joined" messages)."""
    was, now = inside(event.old_chat_member), inside(event.new_chat_member)
    user = event.new_chat_member.user
    if {event.old_chat_member.status, event.new_chat_member.status} & {"administrator", "creator"}:
        forget_admins(event.chat.id)                    # promoted / demoted: rights count from now, not in 5 minutes
    if user.id == event.bot.id:
        return
    actor = event.from_user                             # the owner changed this admin's rights in Telegram itself:
    if actor is not None and actor.id != event.bot.id and \
            "administrator" in (event.old_chat_member.status, event.new_chat_member.status):
        if await groups(ctx).mod_perms(event.chat.id, user.id) is not None:
            await groups(ctx).remove_mod(event.chat.id, user.id)  # what Telegram says counts from now on
            await set_for_mod(event.bot, event.chat.id, user.id, None)
    await native_action(event, ctx)
    if was == now:
        return
    if now:
        await member_joined(event.bot, ctx, event.chat, user, event.from_user.id if event.from_user else None, None)
    else:
        removed = event.new_chat_member.status == "kicked" or \
            (event.from_user is not None and event.from_user.id != user.id)
        await member_left(event.bot, ctx, event.chat, user, removed=removed)


def muted(m) -> bool:
    return m.status == "restricted" and not getattr(m, "can_send_messages", True)


async def native_action(event: ChatMemberUpdated, ctx: AppContext) -> None:
    """An admin banned, unbanned, muted or unmuted someone in Telegram itself (not with the bot's commands): written
    to the moderation log too, with who did it, so the log has every action and not only the bot's.
    What the bot does itself is logged where it is done (the update then comes from the bot: skipped here)."""
    actor = event.from_user
    if actor is None or actor.id == event.bot.id:
        return
    old, new = event.old_chat_member, event.new_chat_member
    user = new.user
    if actor.id == user.id:                              # joined, left, or a restriction that simply ended
        return
    action = ""
    if new.status == "kicked" and old.status != "kicked":
        action = "ban"
    elif old.status == "kicked" and new.status != "kicked":
        action = "unban"
    elif muted(new) and not muted(old):
        action = "mute"
    elif muted(old) and not muted(new) and new.status not in ("left", "kicked"):
        action = "unmute"
    if not action:
        return
    from .modlog import modlog
    seconds = 0
    until_date = getattr(new, "until_date", None)
    if action in ("ban", "mute") and until_date:
        stamp = until_date.timestamp() if hasattr(until_date, "timestamp") else int(until_date)
        seconds = max(int((stamp - time.time() + 29) // 60), 0) * 60      # to the minute: "2 ساعت", not "7193 ثانیه"
        if seconds > 366 * 86400:                        # Telegram's "forever"
            seconds = 0
    by = "مدیر ناشناس" if actor.id == ANON_ADMIN else Target.of(actor).handle
    await modlog(event.bot, ctx, event.chat.id, action, Target.of(user), by=by, seconds=seconds,
                 extra="📱 از خود تلگرام (نه با دستور ربات)")


@router.my_chat_member()
async def on_bot_rights(event: ChatMemberUpdated, ctx: AppContext) -> None:
    """The bot's own rights in a group changed, or it was added / removed (also where no service message is shown)."""
    if event.chat.type not in ("group", "supergroup"):
        return
    bind(ctx)
    forget_admins(event.chat.id)
    old_st, new_st = event.old_chat_member.status, event.new_chat_member.status
    if new_st in ("left", "kicked"):
        forget_recent(event.chat.id, event.bot.id, "bot_add")
        await groups(ctx).deactivate(event.chat.id)
        return
    # bot added directly (e.g. promoted on join in a large supergroup where new_chat_members may be skipped).
    # A group that just became a supergroup also arrives here (as "added" to the new id), possibly before the
    # migration message: so this is decided a little later, in the background, once the migration had its chance -
    # otherwise the bot would leave (or announce as new) a managed group that only changed its id.
    if old_st in ("left", "kicked") and new_st in ("member", "administrator"):
        task = asyncio.create_task(_bot_added_later(event, ctx), name=f"bot-added-{event.chat.id}")
        _LATER.add(task)
        task.add_done_callback(_LATER.discard)


JOIN_GRACE = 5.0                     # seconds a "bot added" member update waits for a migration message
_LATER: set[asyncio.Task] = set()    # those waiting (referenced so they are not garbage-collected)


async def _bot_added_later(event: ChatMemberUpdated, ctx: AppContext) -> None:
    try:
        await asyncio.sleep(JOIN_GRACE)
        if await groups(ctx).known(event.chat.id):        # migrated meanwhile, or the service message handled it
            return
        try:                                              # refused (and left) meanwhile: nothing more to do or tell
            me = await event.bot.get_chat_member(event.chat.id, event.bot.id)
            if me.status in ("left", "kicked"):
                return
        except TelegramAPIError:
            return
        adder = event.from_user
        who: int | None = None
        if ctx.settings.get("groups_open"):
            who = adder.id if adder and adder.id != ANON_ADMIN else 0
        elif adder and adder.id != ANON_ADMIN:
            who = adder.id if allowed_to_add(ctx, await ctx.role_of(adder.id)) else None
        else:
            for uid in await ctx.admin_ids("settings"):
                if await is_admin(event.bot, event.chat.id, uid):
                    who = uid
                    break
        await _handle_bot_added(event.bot, ctx, event.chat, who, adder.id if adder else None)
    except Exception:
        log.exception("handling the bot being added to %s failed", event.chat.id)


@router.message(F.migrate_to_chat_id)
async def on_migrate(msg: Message, ctx: AppContext) -> None:
    await groups(ctx).migrate(msg.chat.id, msg.migrate_to_chat_id)


@router.callback_query(F.data.regexp(r"^gcap:\d+(:\d+)?$"))
async def cb_captcha(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    uid = int(parts[1])
    picked = int(parts[2]) if len(parts) > 2 else None
    chat = cb.message.chat if cb.message else None
    if chat is None:
        return
    if cb.from_user.id != uid:
        await cb.answer("این دکمه برای عضو جدید است، نه شما. 🙂", show_alert=True)
        return
    row = await ctx.db.fetchone("SELECT * FROM group_captcha WHERE chat_id=? AND user_id=?", (chat.id, uid))
    n = await ctx.db.rowcount("DELETE FROM group_captcha WHERE chat_id=? AND user_id=?", (chat.id, uid))
    if not n:
        await cb.answer("قبلاً تایید شده‌اید.")
        return
    # (a captcha shown before the sums existed has no answer: its single button still works)
    if row is not None and row["answer"] is not None and picked != row["answer"]:
        await cb.answer("❌ جواب درست نبود؛ از گروه حذف شدید. می‌توانید دوباره عضو شوید و امتحان کنید.", show_alert=True)
        forget_recent(chat.id, uid, "join")               # rejoining right away must face a fresh captcha
        first_time(chat.id, uid, "leave")                 # the kick is not a goodbye
        try:
            await punish(cb.bot, chat.id, uid, "kick")
            from .modlog import modlog
            await modlog(cb.bot, ctx, chat.id, "captcha", Target.of(cb.from_user), by="ربات", reason="جواب نادرست کپچا")
        except TelegramAPIError as e:
            log.info("captcha kick failed in %s: %s", chat.id, e)
            forget_recent(chat.id, uid, "leave")
            await _restore_captcha(ctx, row)              # still in the group and muted: the question stays open
            return
        await delete(cb.bot, chat.id, row["message_id"] or cb.message.message_id)
        return
    try:
        await cb.bot.restrict_chat_member(chat.id, uid, await group_permissions(cb.bot, chat.id),
                                          use_independent_chat_permissions=True)
    except TelegramAPIError as e:
        log.warning("captcha release failed in %s: %s", chat.id, e)
        if row is not None:                               # still muted: "welcome" would be a lie, and the button stays
            await _restore_captcha(ctx, row, extra=CAPTCHA_RETRY)
        await cb.answer("⚠️ جواب درست بود ولی تلگرام فعلاً اجازه‌ی باز کردن محدودیت شما را نداد. چند لحظه‌ی دیگر دوباره "
                        "بزنید یا به مدیر گروه خبر دهید.", show_alert=True)
        return
    await cb.answer("✅ خوش آمدید! حالا می‌توانید پیام بدهید.")
    await delete(cb.bot, chat.id, (row["message_id"] if row else None) or cb.message.message_id)
    thread = cb.message.message_thread_id if cb.message.is_topic_message else None
    await send_welcome(cb.bot, ctx, chat, cb.from_user, thread)


CAPTCHA_RETRY = 300                  # seconds until removing someone Telegram refused to remove is tried again
CAPTCHA_TRIES = 12                   # and how many times
_captcha_tries: dict[tuple[int, int], int] = Recent(5000)


async def _restore_captcha(ctx: AppContext, row, extra: int = 0) -> None:
    """The action after a captcha failed: the question is open again (it is taken out first, so that two updates can't
    act on it twice)."""
    await ctx.db.execute("INSERT OR IGNORE INTO group_captcha(chat_id, user_id, message_id, deadline, answer) "
                         "VALUES(?,?,?,?,?)", (row["chat_id"], row["user_id"], row["message_id"],
                                               max(row["deadline"], int(time.time()) + extra), row["answer"]))


async def expire_captchas(bot: Bot, ctx: AppContext, now: int) -> None:
    """New members who never pressed the captcha button are removed (they can join again)."""
    for r in await ctx.db.fetchall("SELECT * FROM group_captcha WHERE deadline<? LIMIT 100",
                                   (now,)):
        await ctx.db.execute("DELETE FROM group_captcha WHERE chat_id=? AND user_id=?", (r["chat_id"], r["user_id"]))
        forget_recent(r["chat_id"], r["user_id"], "join")  # rejoining right away must face a fresh captcha
        first_time(r["chat_id"], r["user_id"], "leave")    # the kick is not a goodbye
        try:
            await punish(bot, r["chat_id"], r["user_id"], "kick")
            from .modlog import modlog
            name = await groups(ctx).name_of(r["chat_id"], r["user_id"]) or str(r["user_id"])
            await modlog(bot, ctx, r["chat_id"], "captcha", Target(r["user_id"], name), by="ربات",
                         reason="کپچا در مهلت زده نشد")
        except TelegramAPIError as e:
            log.info("captcha kick failed in %s: %s", r["chat_id"], e)
            key = (r["chat_id"], r["user_id"])
            _captcha_tries[key] = _captcha_tries.get(key, 0) + 1
            if _captcha_tries[key] < CAPTCHA_TRIES:        # e.g. the bot lost its rights for a while: tried again later
                forget_recent(*key, "leave")
                await _restore_captcha(ctx, r, extra=CAPTCHA_RETRY)
                continue
        _captcha_tries.pop((r["chat_id"], r["user_id"]), None)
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
    if (problem := length_problem(text)):
        await notice(msg, problem)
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
    if (problem := length_problem(text)):
        await notice(msg, problem)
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
                         f"<b>{human_duration(conf['captcha_time'])}</b>\nعضو جدید تا جواب یک جمع ساده را نزند "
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
    errors: list[str] = []
    await deliver(msg.bot, ctx, msg.chat.id, content, reply_to=to,
                  thread_id=msg.message_thread_id if msg.is_topic_message else None, errors=errors, warnings=errors)
    await remember_error(ctx, msg.chat.id, errors)


@router.message(Command("setrules", prefix=PREFIX))
async def cmd_setrules(msg: Message, ctx: AppContext) -> None:
    if not await require(msg, "can_change_info"):
        return
    text = command_html(msg) or (msg.reply_to_message.html_text if msg.reply_to_message and msg.reply_to_message.text else "")
    if not text:
        await notice(msg, "⚠️ متن قوانین را بعد از دستور بنویسید یا روی پیام قوانین ریپلای کنید.")
        return
    if (problem := length_problem(text)):
        await notice(msg, problem)
        return
    await groups(ctx).set(msg.chat.id, rules=text)
    await reply(msg, "✅ قوانین ذخیره شد. همه با /rules می‌بینند.")


@router.message(Command("clearrules", "resetrules", prefix=PREFIX))
async def cmd_clearrules(msg: Message, ctx: AppContext) -> None:
    if not await require(msg, "can_change_info"):
        return
    await groups(ctx).set(msg.chat.id, rules="")
    await reply(msg, "✅ قوانین پاک شد.")
