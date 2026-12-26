"""Locks (content types non-admins may not send), anti-flood, and the watcher every ordinary message goes through."""
from __future__ import annotations

import re
import time
from collections import deque
from functools import lru_cache
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, TelegramObject

from ..context import AppContext
from ..core.htmlutil import esc
from ..core.utils import ascii_digits
from ..services import bans
from ..services.cleaner import Recent
from .common import (MODE_FA, PREFIX, Target, delete, groups, human_duration, is_admin, log, member, notice, punish,
                     reply, reply_list, require, rough_duration, sender_is_admin, target, text)
from .content import blocked_word
from .replies import run as run_replies
from .texts import ACTION, NEXT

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
    "channel": "هویت کانال",
    "story": "استوری",
    "dice": "تاس و ایموجی بازی",
    "paid": "رسانه‌ی پولی",
    "checklist": "چک‌لیست",
}
# how a lock is named in "sending … is not allowed here"
NOTICE_NAME = {"all": "پیام", "inline": "پیام ربات‌های اینلاین", "channel": "پیام با هویت کانال", "mention": "منشن",
               "english": "متن انگلیسی", "link": "لینک"}
ALIASES = {"url": "link", "links": "link", "fwd": "forward", "forwards": "forward", "stickers": "sticker",
           "animation": "gif", "file": "document", "files": "document", "bot": "bots", "music": "audio",
           "photos": "photo", "videos": "video", "voices": "voice", "polls": "poll", "media": "media",
           "لینک": "link", "فوروارد": "forward", "عکس": "photo", "ویدیو": "video", "گیف": "gif",
           "استیکر": "sticker", "ویس": "voice", "فایل": "document", "ربات": "bots", "همه": "all",
           "کانال": "channel", "channels": "channel"}
MEDIA_LOCKS = ("photo", "video", "gif", "sticker", "voice", "videonote", "audio", "document", "story", "paid")
_TLDS = "com|ir|org|net|me|io|xyz|info|ru|cc|gg|shop|site|online|app|dev|co|ly|vip|top|pro|tv|ai|uk|de|fr"
# (no "one or more word characters" before the dot: on a long word without a link that takes quadratic time)
_LINK = re.compile(rf"https?://|www\.|t\.me/|telegram\.me/|telegram\.dog/|\w-*\.(?:{_TLDS})\b", re.I)
_LATIN = re.compile(r"[A-Za-z]{3,}")
_TOKEN = re.compile(r"\S+")
_AT_ADMIN = re.compile(r"^@admins?\b", re.I)
# what a newcomer may not send while newbie_time lasts (plain text only)
NEWBIE_LOCKS = ("link", "forward", "inline", "contact", "location", "poll", "game", "dice", "checklist") + MEDIA_LOCKS


# ---- allowed links (a link lock lets these through) ------------------------------------------------------------------
@lru_cache(maxsize=4096)
def link_key(link: str) -> tuple[str, str]:
    """(host, first path part) of a link, an @username or a t.me link: t.me/s/x and telegram.me/x are t.me/x."""
    s = (link or "").strip().strip("()[]<>«»\"'.,،!؟?:;").lower()
    if s.startswith("@"):
        return "t.me", s[1:]
    s = re.sub(r"^[a-z][a-z0-9+.-]*://", "", s)
    host, _, path = s.partition("/")
    host = host.rsplit("@", 1)[-1].split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    if host in ("telegram.me", "telegram.dog"):
        host = "t.me"
    parts = [p for p in re.split(r"[/?#]", path) if p]
    first = parts[0] if parts else ""
    if host == "t.me" and first == "s" and len(parts) > 1:
        first = parts[1]
    return host, first


def clean_allowed(entry: str) -> str | None:
    """A typed allowed link as stored: t.me/name for Telegram, otherwise the domain. None if it is not a link."""
    host, first = link_key(entry)
    if host == "t.me" and first:
        return f"t.me/{first}"
    if "." in host and re.fullmatch(r"[a-z0-9.-]+", host or "") and not host.startswith("."):
        return host
    return None


def link_allowed(link: str, allowed: list[str]) -> bool:
    host, first = link_key(link)
    for entry in allowed:
        a_host, a_first = link_key(entry)
        if a_host == "t.me" and a_first:
            if host == "t.me" and first == a_first:
                return True
        elif a_host and (host == a_host or host.endswith("." + a_host)):
            return True
    return False


def _entities(msg: Message):
    """(entity, the text it is in) for the text and the caption."""
    for ents, body in ((msg.entities, msg.text), (msg.caption_entities, msg.caption)):
        for e in ents or []:
            yield e, body or ""


def links_in(msg: Message) -> list[str]:
    body = msg.text or msg.caption or ""
    out = [w for w in body.split() if _LINK.search(w)]
    for e, src in _entities(msg):
        if e.type == "text_link" and e.url:
            out.append(e.url)
        elif e.type == "url":
            out.append(e.extract_from(src))
    return out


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
    lines = ["🔐 <b>قفل‌های گروه</b> (🔴 قفل · 🟢 آزاد)"] + [f"{'🔴' if k in locks else '🟢'} {v} — <code>{k}</code>"
                                                         for k, v in LOCKS.items()]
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


# ---- allowed links ----------------------------------------------------------------------------------------
@router.message(Command("allowlink", "addallowlink", prefix=PREFIX))
async def cmd_allowlink(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_delete_messages"):
        return
    entries = [clean_allowed(w) for w in re.split(r"[\s,،]+", command.args or "") if w]
    good = [e for e in entries if e]
    if not good:
        await notice(msg, "⚠️ مثال: <code>/allowlink @MyChannel example.com</code>\n"
                          "با قفل لینک، این لینک‌ها و کانال‌ها پاک نمی‌شوند.")
        return
    g = groups(ctx)
    allowed = list(dict.fromkeys(await g.get(msg.chat.id, "allowed_links") + good))[:100]
    await g.set(msg.chat.id, allowed_links=allowed)
    await reply(msg, "✅ لینک مجاز: " + "، ".join(f"<code>{esc(e)}</code>" for e in good))


@router.message(Command("rmallowlink", "unallowlink", prefix=PREFIX))
async def cmd_rmallowlink(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_delete_messages"):
        return
    gone = {clean_allowed(w) for w in re.split(r"[\s,،]+", command.args or "") if w} - {None}
    g = groups(ctx)
    allowed = await g.get(msg.chat.id, "allowed_links")
    kept = [e for e in allowed if e not in gone]
    await g.set(msg.chat.id, allowed_links=kept)
    await reply(msg, f"✅ {len(allowed) - len(kept)} لینک از فهرست مجاز حذف شد." if len(kept) < len(allowed) else
                "⚠️ این لینک‌ها در فهرست مجاز نبودند. فهرست: /allowlinks")


@router.message(Command("allowlinks", "allowlist", prefix=PREFIX))
async def cmd_allowlinks(msg: Message, ctx: AppContext) -> None:
    allowed = await groups(ctx).get(msg.chat.id, "allowed_links")
    await reply_list(msg, "🔗 <b>لینک‌های مجاز</b>\nافزودن: <code>/allowlink @کانال یا دامنه</code> · "
                          "حذف: <code>/rmallowlink …</code>\n",
                     [f"• <code>{esc(e)}</code>" for e in allowed] or ["<i>(خالی)</i>"])


# ---- trusted members ---------------------------------------------------------------------------------------
@router.message(Command("approve", prefix=PREFIX))
async def cmd_approve(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_restrict_members"):
        return
    t, _ = await target(msg, ctx, command.args)
    if t is None:
        return
    if t.id == msg.bot.id or await is_admin(msg.bot, msg.chat.id, t.id):
        await notice(msg, "🛡 مدیران گروه (و خود ربات) همیشه معاف‌اند؛ نیازی به این کار نیست.")
        return
    await groups(ctx).approve(msg.chat.id, t.id, t.name, msg.from_user.id if msg.from_user else None)
    await reply(msg, text("g_approved", who=t))


@router.message(Command("unapprove", "disapprove", prefix=PREFIX))
async def cmd_unapprove(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_restrict_members"):
        return
    t, _ = await target(msg, ctx, command.args)
    if t is None:
        return
    if await groups(ctx).unapprove(msg.chat.id, t.id):
        await reply(msg, text("g_unapproved", who=t))
    else:
        await notice(msg, f"ℹ️ کاربر {t.handle} در فهرست مورد اعتمادها نبود.")


@router.message(Command("approved", prefix=PREFIX))
async def cmd_approved(msg: Message, ctx: AppContext) -> None:
    if not await require(msg):
        return
    rows = await ctx.db.fetchall("SELECT user_id, name FROM group_approved WHERE chat_id=? ORDER BY ts", (msg.chat.id,))
    if not rows:
        await reply(msg, "ℹ️ هنوز کسی مورد اعتماد نشده. روی پیام کاربر ریپلای کنید: <code>/approve</code>")
        return
    from .common import mention
    await reply_list(msg, "✅ <b>کاربران مورد اعتماد</b> (معاف از قفل‌ها، کلمات ممنوع، فلود و محدودیت عضو جدید)",
                     [f"• {mention(r['user_id'], r['name'] or r['user_id'])}" for r in rows])


# ---- the watcher -------------------------------------------------------------------------------------------
FLOOD_WINDOW = 10                               # seconds
FLOOD_MIN = 3                                   # the smallest flood limit (fewer would punish normal chatting)
_flood: dict[tuple[int, int], deque] = Recent(20000)
_media_groups: dict[tuple[int, str], float] = Recent(10000)


# message numbers run through all topics of a forum, and Telegram has no way to ask which topic a message is in
TOPIC_OF: dict[tuple[int, int], int] = Recent(50000)         # (chat, message) -> its topic (0 = General)


def topic_of(msg: Message) -> int:
    return (msg.message_thread_id or 0) if msg.is_topic_message else 0


def _new_album(chat_id: int, mgid: str | None) -> bool:
    """Count a media album once toward flood limits instead of skipping albums completely."""
    if mgid is None:
        return True
    key = (chat_id, mgid)
    now = time.monotonic()
    if now - _media_groups.get(key, -1e9) < FLOOD_WINDOW:
        return False
    _media_groups[key] = now
    return True


def flooding(chat_id: int, user_id: int, limit: int, now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    key = (chat_id, user_id)
    q = _flood.get(key)
    if q is None:
        q = deque()
    _flood[key] = q
    q.append(now)
    while q and now - q[0] > FLOOD_WINDOW:
        q.popleft()
    if len(q) > limit:
        q.clear()
        return True
    return False


def broken_lock(msg: Message, locks, allowed: list[str] = (), linked: int | None = None) -> str | None:
    """The first lock this message breaks. `allowed`: links / @channels the link and mention locks let through;
    `linked`: the group's own channel (it may always post as itself)."""
    if not locks:
        return None
    if "all" in locks:
        return "all"
    if "channel" in locks and msg.sender_chat is not None and msg.sender_chat.id not in (msg.chat.id, linked):
        return "channel"
    text = msg.text or msg.caption or ""
    ents = None
    for k in locks:
        if k == "text":
            if bool(msg.text) and not re.fullmatch(r"[/!][\w@]+", text.strip()):
                return k
        elif k == "forward" and msg.forward_origin is not None:
            return k
        elif k == "photo" and bool(msg.photo):
            return k
        elif k == "video" and msg.video is not None:
            return k
        elif k == "gif" and msg.animation is not None:
            return k
        elif k == "sticker" and msg.sticker is not None:
            return k
        elif k == "voice" and msg.voice is not None:
            return k
        elif k == "videonote" and msg.video_note is not None:
            return k
        elif k == "audio" and msg.audio is not None:
            return k
        elif k == "document" and msg.document is not None and msg.animation is None:
            return k
        elif k == "poll" and msg.poll is not None:
            return k
        elif k == "contact" and msg.contact is not None:
            return k
        elif k == "location" and (msg.location is not None or msg.venue is not None):
            return k
        elif k == "game" and msg.game is not None:
            return k
        elif k == "story" and msg.story is not None:
            return k
        elif k == "dice" and msg.dice is not None:
            return k
        elif k == "paid" and msg.paid_media is not None:
            return k
        elif k == "checklist" and msg.checklist is not None:
            return k
        elif k == "inline" and msg.via_bot is not None:
            return k
        elif k == "english":
            stripped = re.sub(r"(https?://\S+|@\w+|[/!]\w+)", "", text)
            if allowed:
                stripped = _TOKEN.sub(lambda m: "" if _LINK.search(m.group(0)) and link_allowed(m.group(0), allowed)
                                      else m.group(0), stripped)
            if _LATIN.search(stripped):
                return k
        elif k == "link":
            links = links_in(msg)
            if any(not link_allowed(x, allowed) for x in links) or (not links and bool(_LINK.search(text))):
                return k
        elif k == "mention":
            if ents is None:
                ents = list(_entities(msg))
            # allow @admin / @admins report triggers even when mentions are locked
            if any(e.type == "text_mention" or (e.type == "mention"
                                                and not _AT_ADMIN.match(e.extract_from(src))
                                                and not link_allowed(e.extract_from(src), allowed))
                   for e, src in ents):
                return k
        elif k == "emoji":
            if ents is None:
                ents = list(_entities(msg))
            if any(e.type == "custom_emoji" for e, _ in ents):
                return k
    return None


async def _ban_sender_chat(msg: Message) -> None:
    """Someone writing "as a channel" can't be muted or warned: that channel identity is banned from the group (the
    person behind it is still subject to the group's rules when they write as themselves)."""
    try:
        await msg.bot.ban_chat_sender_chat(msg.chat.id, msg.sender_chat.id)
    except TelegramAPIError as e:
        log.info("cannot ban sender chat %s in %s: %s", msg.sender_chat.id, msg.chat.id, e)


NOTICE_TTL = 60                                 # seconds a "your message was removed" notice stays
_notices: dict[tuple[int, int], int] = Recent(20000)       # (chat, sender) -> their latest notice
_linked: dict[int, tuple[float, int | None]] = Recent(5000)


def _sender_key(msg: Message) -> int:
    return msg.sender_chat.id if msg.sender_chat is not None else (msg.from_user.id if msg.from_user else 0)


async def _drop_notice(msg: Message) -> None:
    old = _notices.pop((msg.chat.id, _sender_key(msg)), None)
    if old:
        await delete(msg.bot, msg.chat.id, old)


async def _notice(msg: Message, ctx: AppContext, html_text: str) -> None:
    """A short public notice about a removed message; it replaces the sender's previous one and goes by itself."""
    await _drop_notice(msg)
    try:
        sent = await msg.bot.send_message(msg.chat.id, html_text,
                                          message_thread_id=msg.message_thread_id if msg.is_topic_message else None)
    except TelegramAPIError as e:
        log.info("notice in %s failed: %s", msg.chat.id, e)
        return
    _notices[(msg.chat.id, _sender_key(msg))] = sent.message_id
    await ctx.cleaner.track(msg.chat.id, sent.message_id, "notice", NOTICE_TTL)


async def linked_chat(bot, chat_id: int) -> int | None:
    """The channel linked to this group (its posts and its admins writing as it are not "someone else's channel")."""
    hit = _linked.get(chat_id)
    if hit and time.monotonic() - hit[0] < 3600:
        return hit[1]
    try:
        linked = getattr(await bot.get_chat(chat_id), "linked_chat_id", None)
    except TelegramAPIError:
        linked = None
    _linked[chat_id] = (time.monotonic(), linked)
    return linked


async def _blocklist_hit(msg: Message, ctx: AppContext, word: str, conf: dict) -> None:
    """The message goes. The member is told (it disappears after a minute); the n-th time within a day the group's
    action follows and the count starts again."""
    await delete(msg.bot, msg.chat.id, msg.message_id)
    mode, limit = conf["blocklist_mode"], max(1, int(conf["bl_strikes"]))
    user = msg.from_user if msg.sender_chat is None else None
    who = Target.sender(msg)
    # someone writing "as a channel" can't be warned, muted or kicked: only banning that channel identity is possible
    counted = mode in NEXT and (user is not None or (msg.sender_chat is not None and mode == "ban"))
    if who is None or not counted:                        # an unknown sender, "only delete", or nothing to apply
        if conf["bl_notice"] and who is not None:
            await _notice(msg, ctx, text("g_bl_notice", who=who, strike="", limit=limit, next=""))
        return
    g = groups(ctx)
    count = await g.strike(msg.chat.id, who.id)
    if count < limit:
        if conf["bl_notice"]:
            await _notice(msg, ctx, text("g_bl_notice", who=who, strike=count, limit=limit, next=NEXT[mode]))
        return
    await g.reset_strikes(msg.chat.id, who.id)
    await _drop_notice(msg)                               # the action message takes its place
    from .modlog import modlog
    if user is None:                                      # a channel identity at the limit: banned from the group
        await _ban_sender_chat(msg)
        await modlog(msg.bot, ctx, msg.chat.id, "blocklist", who, by="ربات", extra=f"🔨 {MODE_FA['ban']}")
        try:
            await msg.bot.send_message(msg.chat.id, text("g_blocklist", who=who, action=ACTION["ban"], duration=""),
                                       message_thread_id=msg.message_thread_id if msg.is_topic_message else None)
        except TelegramAPIError as e:
            log.info("blocklist message failed in %s: %s", msg.chat.id, e)
        return
    t = Target.of(user)
    if mode == "warn":
        from .moderation import give_warn
        await give_warn(msg, ctx, t, f"{limit} بار استفاده از کلمه‌ی ممنوع", None, by="ربات")
        return
    seconds = int(conf["bl_time"]) if mode in ("mute", "ban") else 0
    try:
        await punish(msg.bot, msg.chat.id, user.id, mode, seconds)
    except TelegramAPIError as e:
        log.info("blocklist action failed in %s: %s", msg.chat.id, e)
        return
    await modlog(msg.bot, ctx, msg.chat.id, "blocklist", t, by="ربات", seconds=seconds,
                 reason=f"{limit} بار استفاده از کلمه‌ی ممنوع", extra=f"🔨 {MODE_FA[mode]}")
    try:
        await msg.bot.send_message(msg.chat.id, text("g_blocklist", who=Target.sender(msg), action=ACTION[mode],
                                                     duration=human_duration(seconds) if seconds else ""),
                                   message_thread_id=msg.message_thread_id if msg.is_topic_message else None)
    except TelegramAPIError as e:
        log.info("blocklist message failed in %s: %s", msg.chat.id, e)


SERVICE = ("new_chat_members", "left_chat_member", "migrate_to_chat_id", "migrate_from_chat_id", "pinned_message",
           "new_chat_title", "new_chat_photo", "delete_chat_photo", "group_chat_created", "supergroup_chat_created",
           "forum_topic_created", "forum_topic_edited", "forum_topic_closed", "forum_topic_reopened",
           "video_chat_started", "video_chat_ended", "video_chat_scheduled", "message_auto_delete_timer_changed")


async def guard(msg: Message, ctx: AppContext, edited: bool = False) -> bool:
    """Locks, newcomer limits, blocklist and flood for one message (new or edited), before any command sees it.
    Returns True when the message was removed (nothing else should handle it)."""
    if msg.chat.is_forum and not edited:                 # which topic each message is in (for /purge)
        TOPIC_OF[(msg.chat.id, msg.message_id)] = topic_of(msg)
    if any(getattr(msg, k, None) for k in SERVICE) or msg.is_automatic_forward:
        return False
    g = groups(ctx)
    chat_id = msg.chat.id
    if msg.from_user and msg.sender_chat is None and not edited:
        await g.seen(chat_id, msg.from_user)
    if msg.from_user and msg.sender_chat is None and await bans.globally_banned(ctx, msg.from_user.id) and \
            await bans.remove_from_group(msg.bot, ctx, chat_id, msg.from_user.id):
        await delete(msg.bot, chat_id, msg.message_id)   # banned from the bot and every group (by id): out at once
        return True
    conf = await g.conf(chat_id)
    body = msg.text or msg.caption or ""
    if not conf["locks"] and not conf["flood_limit"] and not conf["newbie_time"] and \
            not (body and await g.words(chat_id)):
        return False                                     # nothing to check: no admin lookup either
    if await sender_is_admin(msg):
        return False
    if msg.from_user and msg.sender_chat is None and await member(msg.bot, chat_id, msg.from_user.id) is None:
        return False                                     # Telegram can't say who this is now: it may be an admin
    uid = msg.from_user.id if msg.from_user and msg.sender_chat is None else None
    if uid is not None and uid in await g.approved_ids(chat_id):
        return False                                     # a trusted member
    locks = conf["locks"]
    linked = None
    if "channel" in locks and msg.sender_chat is not None and msg.sender_chat.id != chat_id:
        linked = await linked_chat(msg.bot, chat_id)
    lock = broken_lock(msg, locks, conf["allowed_links"], linked)
    if lock:
        await delete(msg.bot, chat_id, msg.message_id)
        if conf["lock_notice"]:
            await _notice(msg, ctx, text("g_locked", who=Target.sender(msg),
                                         lock=NOTICE_NAME.get(lock, LOCKS.get(lock, lock))))
        return True
    if uid is not None and conf["newbie_time"]:
        since = await g.joined_at(chat_id, uid)
        left = since + int(conf["newbie_time"]) - int(time.time()) if since else 0
        if left > 0 and broken_lock(msg, NEWBIE_LOCKS, conf["allowed_links"]):
            await delete(msg.bot, chat_id, msg.message_id)
            if conf["lock_notice"]:
                await _notice(msg, ctx, text("g_newbie", who=Target.sender(msg), duration=rough_duration(left)))
            return True
    if body and (word := await blocked_word(ctx, chat_id, body)):
        await _blocklist_hit(msg, ctx, word, conf)
        return True
    if not edited and conf["flood_limit"] and _new_album(chat_id, msg.media_group_id):
        if msg.sender_chat is not None:                  # writing "as a channel" counts too (it used to bypass flood)
            if flooding(chat_id, msg.sender_chat.id, conf["flood_limit"]):
                await delete(msg.bot, chat_id, msg.message_id)
                if conf["flood_mode"] == "ban":
                    await _ban_sender_chat(msg)
                return True
        elif msg.from_user and flooding(chat_id, msg.from_user.id, conf["flood_limit"]):
            await _flood_hit(msg, conf, ctx)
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
    """Every message no command took (already checked by Guard): AI mentions/replies, then quick replies."""
    body = msg.text or msg.caption or ""
    if body and not msg.is_automatic_forward:
        from .ai import handle_passive
        if await handle_passive(msg, ctx):
            return
        await run_replies(msg, ctx, body)


@watch.edited_message()
async def on_edit(msg: Message) -> None:
    """Edited messages are checked by Guard (an edit can't sneak in a link); nothing else to do."""


async def _flood_hit(msg: Message, conf: dict, ctx: AppContext | None = None) -> None:
    user = msg.from_user
    mode = conf["flood_mode"]
    seconds = conf["flood_time"] if mode != "kick" else 0
    await delete(msg.bot, msg.chat.id, msg.message_id)       # goes even where the member can't be restricted
    try:
        await punish(msg.bot, msg.chat.id, user.id, mode, seconds)
    except TelegramAPIError as e:
        log.info("flood action failed in %s: %s", msg.chat.id, e)
        return
    if ctx is not None:
        from .modlog import modlog
        await modlog(msg.bot, ctx, msg.chat.id, "flood", Target.of(user), by="ربات", seconds=seconds,
                     extra=f"🔨 {MODE_FA[mode]}")
    try:
        await msg.bot.send_message(msg.chat.id, text("g_flood", who=Target.of(user),
                                                     action=ACTION[mode],
                                                     duration=human_duration(seconds) if seconds else ""),
                                   message_thread_id=msg.message_thread_id if msg.is_topic_message else None)
    except TelegramAPIError:
        pass
