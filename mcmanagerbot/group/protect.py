"""Locks (content types non-admins may not send), anti-flood, and the watcher every ordinary message goes through."""
from __future__ import annotations

import re
import time
from collections import deque

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, TelegramObject

from ..context import AppContext
from ..core.htmlutil import esc
from ..core.utils import ascii_digits
from .common import (MODE_FA, PREFIX, Target, delete, groups, human_duration, log, notice, punish, reply, require,
                     sender_is_admin, text)
from .content import blocked_word
from .replies import run as run_replies
from .texts import ACTION, html

router = Router(name="group-protect")      # commands
watch = Router(name="group-watch")         # every other message (must be the last group router)

LOCKS: dict[str, str] = {
    "all": "همه‌ی پیام‌ها",
    "text": "متن",
    "link": "لینک",
    "forward": "فوروارد",
    "photo": "عکس",
    "video": "ویدیو",
    "gif": "گیف",
    "sticker": "استیکر",
    "voice": "ویس",
    "videonote": "ویدیو مسیج",
    "audio": "آهنگ",
    "document": "فایل",
    "poll": "نظرسنجی",
    "contact": "شماره تماس",
    "location": "موقعیت مکانی",
    "game": "بازی",
    "inline": "ربات‌های اینلاین",
    "mention": "منشن (@)",
    "bots": "افزودن ربات",
    "english": "متن انگلیسی",
    "emoji": "ایموجی پریمیوم",
}
ALIASES = {"url": "link", "links": "link", "fwd": "forward", "forwards": "forward", "stickers": "sticker",
           "animation": "gif", "file": "document", "files": "document", "bot": "bots", "music": "audio",
           "photos": "photo", "videos": "video", "voices": "voice", "polls": "poll", "media": "media",
           "لینک": "link", "فوروارد": "forward", "عکس": "photo", "ویدیو": "video", "گیف": "gif",
           "استیکر": "sticker", "ویس": "voice", "فایل": "document", "ربات": "bots", "همه": "all"}
MEDIA_LOCKS = ("photo", "video", "gif", "sticker", "voice", "videonote", "audio", "document")
_LINK = re.compile(r"(https?://|www\.|t\.me/|telegram\.me/|\b[\w-]+\.(com|ir|org|net|me|io|xyz|info)\b)", re.I)
_LATIN = re.compile(r"[A-Za-z]{3,}")


def _parse_locks(args: str | None) -> tuple[list[str], list[str]]:
    good, bad = [], []
    for w in re.split(r"[\s,،]+", (args or "").lower()):
        if not w:
            continue
        w = ALIASES.get(w, w)
        if w == "media":
            good += list(MEDIA_LOCKS)
        elif w in LOCKS:
            good.append(w)
        else:
            bad.append(w)
    return list(dict.fromkeys(good)), bad


def _lock_list() -> str:
    return " ".join(f"<code>{k}</code>" for k in LOCKS) + " <code>media</code>"


@router.message(Command("lock", prefix=PREFIX))
async def cmd_lock(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_delete_messages"):
        return
    good, bad = _parse_locks(command.args)
    if not good:
        await notice(msg, "⚠️ مثال: <code>/lock link sticker forward</code>\nقفل‌ها: " + _lock_list())
        return
    g = groups(ctx)
    locks = list(dict.fromkeys(await g.get(msg.chat.id, "locks") + good))
    await g.set(msg.chat.id, locks=locks)
    text = "🔒 قفل شد: " + "، ".join(LOCKS[k] for k in good)
    if bad:
        text += "\n⚠️ ناشناخته: " + "، ".join(esc(b) for b in bad)
    await reply(msg, text)


@router.message(Command("unlock", prefix=PREFIX))
async def cmd_unlock(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_delete_messages"):
        return
    good, _ = _parse_locks(command.args)
    if not good:
        await notice(msg, "⚠️ مثال: <code>/unlock link</code>\nقفل‌ها: " + _lock_list())
        return
    g = groups(ctx)
    await g.set(msg.chat.id, locks=[k for k in await g.get(msg.chat.id, "locks") if k not in good])
    await reply(msg, "🔓 باز شد: " + "، ".join(LOCKS[k] for k in good))


@router.message(Command("locks", prefix=PREFIX))
async def cmd_locks(msg: Message, ctx: AppContext) -> None:
    locks = await groups(ctx).get(msg.chat.id, "locks")
    lines = ["🔐 <b>قفل‌های گروه</b>"] + [f"{'🔒' if k in locks else '🔓'} {v} — <code>{k}</code>" for k, v in LOCKS.items()]
    lines.append("\n<code>/lock نوع</code> · <code>/unlock نوع</code> (مدیران قفل‌ها را دور می‌زنند)")
    await reply(msg, "\n".join(lines))


@router.message(Command("setflood", "flood", prefix=PREFIX))
async def cmd_setflood(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    g = groups(ctx)
    arg = ascii_digits((command.args or "").strip().lower())
    if not arg:
        conf = await g.conf(msg.chat.id)
        state = f"<b>{conf['flood_limit']}</b> پیام در {FLOOD_WINDOW} ثانیه" if conf["flood_limit"] else "<b>خاموش</b>"
        await reply(msg, f"🌊 ضد فلود: {state} · برخورد: <b>{MODE_FA[conf['flood_mode']]}</b>\n"
                         "تنظیم: <code>/setflood 7</code> · خاموش: <code>/setflood off</code> · "
                         "برخورد: <code>/setfloodmode mute|kick|ban</code>")
        return
    if not await require(msg, "can_restrict_members"):
        return
    if arg in ("off", "0", "no", "خاموش"):
        await g.set(msg.chat.id, flood_limit=0)
        await reply(msg, "✅ ضد فلود خاموش شد.")
        return
    if not arg.isdecimal() or not FLOOD_MIN <= int(arg) <= 50:
        await notice(msg, "⚠️ یک عدد بین ۳ تا ۵۰ بفرستید یا <code>off</code>.")
        return
    await g.set(msg.chat.id, flood_limit=int(arg))
    await reply(msg, f"✅ ضد فلود: بیش از <b>{arg}</b> پیام در {FLOOD_WINDOW} ثانیه ← "
                     f"{MODE_FA[await g.get(msg.chat.id, 'flood_mode')]}")


@router.message(Command("setfloodmode", "floodmode", prefix=PREFIX))
async def cmd_floodmode(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_restrict_members"):
        return
    mode = (command.args or "").strip().lower()
    if mode not in ("ban", "mute", "kick"):
        await notice(msg, "⚠️ <code>/setfloodmode mute</code> یا <code>kick</code> یا <code>ban</code>")
        return
    await groups(ctx).set(msg.chat.id, flood_mode=mode)
    await reply(msg, f"✅ برخورد با فلود: <b>{MODE_FA[mode]}</b>")


# ---- the watcher -------------------------------------------------------------------------------------------
FLOOD_WINDOW = 10                               # seconds
FLOOD_MIN = 3                                   # the smallest flood limit (fewer would punish normal chatting)
_flood: dict[tuple[int, int], deque] = {}


def flooding(chat_id: int, user_id: int, limit: int, now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    q = _flood.setdefault((chat_id, user_id), deque())
    q.append(now)
    while q and now - q[0] > FLOOD_WINDOW:
        q.popleft()
    if len(_flood) > 20000:
        _flood.clear()
    if len(q) > limit:
        q.clear()
        return True
    return False


def broken_lock(msg: Message, locks: list[str]) -> str | None:
    """The first lock this message breaks."""
    if not locks:
        return None
    if "all" in locks:
        return "all"
    text = msg.text or msg.caption or ""
    bare_command = bool(re.fullmatch(r"[/!][\w@]+", text.strip()))   # /rules, !report: not "text" to lock
    checks = {
        "text": bool(msg.text) and not bare_command,
        "forward": msg.forward_origin is not None,
        "photo": bool(msg.photo), "video": msg.video is not None, "gif": msg.animation is not None,
        "sticker": msg.sticker is not None, "voice": msg.voice is not None, "videonote": msg.video_note is not None,
        "audio": msg.audio is not None, "document": msg.document is not None and msg.animation is None,
        "poll": msg.poll is not None, "contact": msg.contact is not None,
        "location": msg.location is not None or msg.venue is not None, "game": msg.game is not None,
        "inline": msg.via_bot is not None,
        "english": bool(_LATIN.search(re.sub(r"(https?://\S+|@\w+|[/!]\w+)", "", text))),
    }
    ents = (msg.entities or []) + (msg.caption_entities or [])
    checks["link"] = any(e.type in ("url", "text_link") for e in ents) or bool(_LINK.search(text))
    checks["mention"] = any(e.type in ("mention", "text_mention") for e in ents)
    checks["emoji"] = any(e.type == "custom_emoji" for e in ents)
    for k in locks:
        if checks.get(k):
            return k
    return None


async def _ban_sender_chat(msg: Message) -> None:
    """Someone writing "as a channel" can't be muted or warned: that channel identity is banned from the group (the
    person behind it is still subject to the group's rules when they write as themselves)."""
    try:
        await msg.bot.ban_chat_sender_chat(msg.chat.id, msg.sender_chat.id)
    except TelegramAPIError as e:
        log.info("cannot ban sender chat %s in %s: %s", msg.sender_chat.id, msg.chat.id, e)


async def _blocklist_hit(msg: Message, ctx: AppContext, word: str, mode: str) -> None:
    await delete(msg.bot, msg.chat.id, msg.message_id)
    user = msg.from_user
    if msg.sender_chat is not None:
        if mode == "ban":
            await _ban_sender_chat(msg)
        return
    if mode == "delete" or user is None:
        return
    t = Target(user.id, user.full_name)
    if mode == "warn":
        from .moderation import give_warn
        await give_warn(msg, ctx, t, f"کلمه‌ی ممنوع: {word}", None)
        return
    try:
        await punish(msg.bot, msg.chat.id, user.id, mode)
        await msg.bot.send_message(msg.chat.id, text("g_blocklist", user=html(t.mention), action=ACTION[mode]))
    except TelegramAPIError as e:
        log.info("blocklist action failed: %s", e)


SERVICE = ("new_chat_members", "left_chat_member", "migrate_to_chat_id", "migrate_from_chat_id", "pinned_message",
           "new_chat_title", "new_chat_photo", "delete_chat_photo", "group_chat_created", "supergroup_chat_created",
           "forum_topic_created", "forum_topic_edited", "forum_topic_closed", "forum_topic_reopened",
           "video_chat_started", "video_chat_ended", "video_chat_scheduled", "message_auto_delete_timer_changed")


async def guard(msg: Message, ctx: AppContext, edited: bool = False) -> bool:
    """Locks, blocklist and flood for one message (new or edited), before any command sees it.
    Returns True when the message was removed (nothing else should handle it)."""
    if any(getattr(msg, k, None) for k in SERVICE) or msg.is_automatic_forward:
        return False
    g = groups(ctx)
    chat_id = msg.chat.id
    if msg.from_user and msg.sender_chat is None and not edited:
        await g.seen(chat_id, msg.from_user)
    conf = await g.conf(chat_id)
    body = msg.text or msg.caption or ""
    if not conf["locks"] and not conf["flood_limit"] and not (body and await g.words(chat_id)):
        return False                                     # nothing to check: no admin lookup either
    if await sender_is_admin(msg):
        return False
    if broken_lock(msg, conf["locks"]):
        await delete(msg.bot, chat_id, msg.message_id)
        return True
    if body and (word := await blocked_word(ctx, chat_id, body)):
        await _blocklist_hit(msg, ctx, word, conf["blocklist_mode"])
        return True
    if not edited and conf["flood_limit"] and msg.media_group_id is None:
        if msg.sender_chat is not None:                  # writing "as a channel" counts too (it used to bypass flood)
            if flooding(chat_id, msg.sender_chat.id, conf["flood_limit"]):
                await delete(msg.bot, chat_id, msg.message_id)
                if conf["flood_mode"] == "ban":
                    await _ban_sender_chat(msg)
                return True
        elif msg.from_user and flooding(chat_id, msg.from_user.id, conf["flood_limit"]):
            await _flood_hit(msg, conf)
            return True
    return False


class Guard(BaseMiddleware):
    """Runs `guard` before every group message handler: a command or "@admin" can't carry a link or a banned word
    past the locks."""

    def __init__(self, edited: bool = False) -> None:
        self.edited = edited

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        if isinstance(event, Message) and await guard(event, data["ctx"], edited=self.edited):
            return None
        return await handler(event, data)


@watch.message()
async def on_message(msg: Message, ctx: AppContext) -> None:
    """Every message no command took (already checked by Guard): quick replies."""
    body = msg.text or msg.caption or ""
    if body and not msg.is_automatic_forward:
        await run_replies(msg, ctx, body)


@watch.edited_message()
async def on_edit(msg: Message) -> None:
    """Edited messages are checked by Guard (an edit can't sneak in a link); nothing else to do."""


async def _flood_hit(msg: Message, conf: dict) -> None:
    user = msg.from_user
    mode = conf["flood_mode"]
    seconds = conf["flood_time"] if mode != "kick" else 0
    try:
        await punish(msg.bot, msg.chat.id, user.id, mode, seconds)
    except TelegramAPIError as e:
        log.info("flood action failed in %s: %s", msg.chat.id, e)
        return
    await delete(msg.bot, msg.chat.id, msg.message_id)
    try:
        await msg.bot.send_message(msg.chat.id, text("g_flood", user=html(Target(user.id, user.full_name).mention),
                                                     action=ACTION[mode],
                                                     duration=human_duration(seconds) if seconds else ""))
    except TelegramAPIError:
        pass
