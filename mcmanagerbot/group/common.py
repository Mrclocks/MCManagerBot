"""Shared helpers for group management: who is an admin there, who a command is about, durations, actions."""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import ChatPermissions, Message, User

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..context import AppContext
from ..commands import set_for_mod
from ..core.htmlutil import esc
from ..core.utils import ascii_digits
from .store import DEFAULT_CONF, Groups

log = logging.getLogger("mcmanagerbot.group")

GROUP_TYPES = ("group", "supergroup")
PREFIX = "/!"                                   # commands work as /ban and !ban
ADMIN_TTL = 300                                 # seconds an admin lookup is trusted
ANON_ADMIN = 1087968824                         # @GroupAnonymousBot (an admin posting as the group)

RIGHTS_FA = {
    "can_restrict_members": "محدود کردن اعضا",
    "can_delete_messages": "حذف پیام",
    "can_pin_messages": "سنجاق کردن پیام",
    "can_change_info": "تغییر اطلاعات گروه",
    "can_invite_users": "دعوت کاربران",
    "can_promote_members": "افزودن مدیر",
}


def groups(ctx: AppContext) -> Groups:
    g = ctx.__dict__.get("_groups")
    if g is None:
        g = Groups(ctx)
        ctx.__dict__["_groups"] = g
    return g


# ---- admins ---------------------------------------------------------------------------------------------
_members: dict[tuple[int, int], tuple[float, object]] = {}


def forget_admins(chat_id: int | None = None, user_id: int | None = None) -> None:
    if chat_id is None:
        _members.clear()
    elif user_id is not None:
        _members.pop((chat_id, user_id), None)
    else:
        for k in [k for k in _members if k[0] == chat_id]:
            _members.pop(k, None)


async def member(bot: Bot, chat_id: int, user_id: int):
    key = (chat_id, user_id)
    hit = _members.get(key)
    if hit and time.monotonic() - hit[0] < ADMIN_TTL:
        return hit[1]
    try:
        m = await bot.get_chat_member(chat_id, user_id)
    except TelegramAPIError as e:
        log.debug("get_chat_member %s/%s failed: %s", chat_id, user_id, e)
        return hit[1] if hit else None               # an old answer is better than taking an admin for a member
    if len(_members) > 20000:
        _members.clear()
    _members[key] = (time.monotonic(), m)
    return m


def _has(m, right: str | None) -> bool:
    if m is None:
        return False
    if m.status == "creator":
        return True
    if m.status != "administrator":
        return False
    return right is None or bool(getattr(m, right, False))


async def is_admin(bot: Bot, chat_id: int, user_id: int, right: str | None = None) -> bool:
    return _has(await member(bot, chat_id, user_id), right)


def anonymous_admin(msg: Message) -> bool:
    """The message was sent by an admin "as the group" (anonymous admin)."""
    return msg.sender_chat is not None and msg.sender_chat.id == msg.chat.id


async def sender_is_admin(msg: Message, right: str | None = None) -> bool:
    if anonymous_admin(msg):
        return True
    if msg.from_user is None or msg.sender_chat is not None:
        return False
    return await is_admin(msg.bot, msg.chat.id, msg.from_user.id, right)


_CTX: list = []                                  # the running AppContext (set by the group gate for each update)


def bind(ctx: "AppContext") -> None:
    if not _CTX or _CTX[0] is not ctx:
        _CTX[:] = [ctx]


def text(key: str, **values) -> str:
    from .texts import gtext
    return gtext(_CTX[0], key, **values)


async def notice(msg: Message, body: str) -> None:
    """An error or hint for the person who wrote `msg`: only they see it (ephemeral) when the group allows that,
    otherwise an ordinary reply that disappears after a minute."""
    from .render import Content, deliver
    ctx = _CTX[0]
    private = await groups(ctx).get(msg.chat.id, "private_notices") if await groups(ctx).known(msg.chat.id) else True
    uid = msg.from_user.id if (msg.from_user and msg.sender_chat is None) else None
    sent = await deliver(msg.bot, ctx, msg.chat.id, Content(html=rtl(body)), reply_to=msg.message_id,
                         thread_id=msg.message_thread_id if msg.is_topic_message else None,
                         only_user=uid if private else None)
    if sent is not None and not (private and uid):
        await ctx.cleaner.track(msg.chat.id, sent.message_id, "notice", 60)


# ---- limited admins (/promote) ---------------------------------------------------------------------------
# Telegram has one right for muting and for /approve, /setflood...: what a limited admin may do is decided here and
# chosen per person in the panel (👥 گروه ← 🛡 مدیران محدود). key -> (label, the commands it opens)
MOD_PERMS: dict[str, tuple[str, str]] = {
    "ban": ("🚫 بن و اخراج", "ban dban sban tban unban kick dkick skick"),
    "mute": ("🔇 میوت", "mute dmute smute tmute unmute"),
    "warn": ("⚠️ اخطار", "warn dwarn swarn unwarn rmwarn resetwarns resetwarn"),
    "delete": ("🗑 حذف پیام", "del purge"),
    "pin": ("📌 سنجاق", "pin unpin"),
    "approve": ("✅ مورد اعتماد", "approve unapprove disapprove"),
    "locks": ("🔐 قفل و کلمات ممنوع", "lock unlock allowlink addallowlink rmallowlink unallowlink addblocklist "
                                      "addblacklist rmblocklist unblocklist rmblacklist"),
    "protect": ("🌊 فلود، اخطار و کپچا", "setflood flood setfloodmode floodmode setwarnlimit warnlimit setwarnmode "
                                         "warnmode blocklistmode blacklistmode captcha"),
    "texts": ("✏️ خوش‌آمد، قوانین و پاسخ سریع", "welcome setwelcome resetwelcome goodbye setgoodbye cleanwelcome "
                                               "cleanservice setrules clearrules resetrules save filter clear stop "
                                               "unfilter"),
    "teach": ("🧠 آموزش به هوش مصنوعی", "teach"),
}
NOTHING_TO_GIVE = "⛔️ فقط دسترسی‌هایی را می‌توانید بدهید که خودتان در تلگرام دارید؛ شما هیچ‌کدام را ندارید."
MOD_DEFAULT = tuple(DEFAULT_CONF["mod_default"])               # until the group chooses its own in the panel
# the Telegram rights a limited admin gets for those: right -> the permissions that need it. Never "change info" or
# "add admins": having one of them means the owner gave more in Telegram itself
MOD_RIGHTS = {"can_restrict_members": ("ban", "mute"), "can_delete_messages": ("delete",), "can_pin_messages": ("pin",)}
# what an ordinary admin needs in Telegram for each permission: nobody gives with /promote what they do not have
MOD_NEEDS = {"ban": ("can_restrict_members",), "mute": ("can_restrict_members",), "warn": ("can_restrict_members",),
             "delete": ("can_delete_messages",), "pin": ("can_pin_messages",), "approve": ("can_restrict_members",),
             "locks": ("can_delete_messages",), "protect": ("can_restrict_members", "can_change_info"),
             "texts": ("can_change_info",), "teach": ()}


async def limited_perms(bot: Bot, chat_id: int, user_id: int) -> set[str] | None:
    """The permissions of someone made an admin with /promote (and not given more in Telegram since); else None."""
    if not _CTX:
        return None
    perms = await groups(_CTX[0]).mod_perms(chat_id, user_id)
    if perms is None:
        return None
    m = await member(bot, chat_id, user_id)
    if not _has(m, None) or _has(m, "can_change_info") or _has(m, "can_promote_members"):
        return None
    return perms


async def may(bot: Bot, chat_id: int, user_id: int, right: str, perm: str) -> bool:
    """An admin may do this: a limited one by their permissions, any other by their Telegram right."""
    perms = await limited_perms(bot, chat_id, user_id)
    return perm in perms if perms is not None else await is_admin(bot, chat_id, user_id, right)


async def grantable(bot: Bot, chat_id: int, by_id: int, perms) -> set[str]:
    """Those of `perms` that this admin has themselves, so may give to someone else."""
    m = await member(bot, chat_id, by_id)
    return {p for p in perms if all(_has(m, right) for right in MOD_NEEDS[p])}


async def set_mod_rights(bot: Bot, chat_id: int, user_id: int, perms) -> None:
    """Give a limited admin the Telegram rights their permissions need (only what the bot has itself); None: no longer
    an admin. Raises TelegramAPIError when Telegram refuses."""
    rights = {"can_manage_chat": perms is not None}
    for right, needed_by in MOD_RIGHTS.items():
        rights[right] = bool(set(needed_by) & set(perms or ())) and await is_admin(bot, chat_id, bot.id, right)
    await bot.promote_chat_member(chat_id, user_id, **rights)
    forget_admins(chat_id, user_id)
    await set_mod_menu(bot, chat_id, user_id, perms)


async def set_mod_menu(bot: Bot, chat_id: int, user_id: int, perms) -> None:
    """A limited admin's "/" menu shows what they may do; None: their own menu is removed."""
    allowed = None if perms is None else {c for key in perms for c in MOD_PERMS[key][1].split()}
    await set_for_mod(bot, chat_id, user_id, allowed)


async def default_perms(ctx: "AppContext", chat_id: int) -> set[str]:
    """What someone made a limited admin in this group may do at first."""
    return set(await groups(ctx).get(chat_id, "mod_default")) & MOD_PERMS.keys() or set(MOD_DEFAULT)


async def make_mod(bot: Bot, ctx: "AppContext", chat_id: int, user_id: int, name: str, by_id: int, *,
                   everything: bool = False) -> set[str] | None:
    """/promote or the panel: a limited admin, with the group's default permissions (made one again: those they had).
    `everything`: the bot's owner, who is not held to their own rights in the group. Returns the permissions: empty when
    `by_id` has none to give, None when they are an ordinary admin already. Raises TelegramAPIError."""
    forget_admins(chat_id, user_id)                               # their rights as they are now
    perms = await groups(ctx).mod_perms(chat_id, user_id)
    already = await is_admin(bot, chat_id, user_id)
    if perms is None and already:
        return None
    fresh = not already or not perms                              # (every permission switched off: starts over)
    perms = perms or await default_perms(ctx, chat_id)
    if fresh:
        if not everything:                                        # never more than the giver has themselves
            perms = await grantable(bot, chat_id, by_id, perms)
        if not perms:
            return perms
    await set_mod_rights(bot, chat_id, user_id, perms)
    await groups(ctx).set_mod(chat_id, user_id, name, perms, by_id)
    return perms


async def end_mod(bot: Bot, chat_id: int, user_id: int) -> None:
    """/demote or the panel: no longer an admin. Raises TelegramAPIError when Telegram refuses, unless it also says they
    are no admin (someone who left, or whom the owner already removed, is only taken off the list). When that cannot be
    asked either (network...) the record stays: without it an admin would not be limited any more."""
    try:
        await set_mod_rights(bot, chat_id, user_id, None)
    except TelegramAPIError as refused:
        forget_admins(chat_id, user_id)
        try:
            still = _has(await bot.get_chat_member(chat_id, user_id), None)
        except TelegramBadRequest as e:
            still = not any(s in e.message.lower() for s in ("user not found", "member not found", "participant"))
        except TelegramAPIError:
            still = True
        if still:
            raise refused
        await set_mod_menu(bot, chat_id, user_id, None)
    await groups(_CTX[0]).remove_mod(chat_id, user_id)


async def mod_changed(bot: Bot, chat_id: int, old, new) -> None:
    """The owner changed a limited admin in Telegram itself. No longer an admin, or given "change info" / "add admins":
    not limited any more. A right taken away takes the matching permissions with it. Anything else (a title...) changes
    nothing: dropping the record there would hand them every command their Telegram rights cover."""
    user_id = new.user.id
    perms = await groups(_CTX[0]).mod_perms(chat_id, user_id)
    if perms is None:
        return
    if new.status != "administrator" or _has(new, "can_change_info") or _has(new, "can_promote_members"):
        await groups(_CTX[0]).remove_mod(chat_id, user_id)
        await set_mod_menu(bot, chat_id, user_id, None)
        return
    lost = {p for right, needed_by in MOD_RIGHTS.items()
            if _has(old, right) and not _has(new, right) for p in needed_by}
    if "mute" in lost:                               # enough warnings ban: without that right, no /warn either
        lost.add("warn")
    if perms & lost:
        await groups(_CTX[0]).set_mod(chat_id, user_id, new.user.full_name, perms - lost, None)
        await set_mod_menu(bot, chat_id, user_id, perms - lost)


async def require(msg: Message, right: str | None = None) -> bool:
    """The command may only be used by a group admin (with this right; a limited admin: with this permission). Tells
    the sender if not."""
    perms = None
    if right and msg.from_user and msg.sender_chat is None:
        perms = await limited_perms(msg.bot, msg.chat.id, msg.from_user.id)
    if perms is not None:
        found = _CMD.match(msg.text or msg.caption or "")
        name = found.group(1).lower() if found else ""
        if not any(name in commands.split() for key, (_, commands) in MOD_PERMS.items() if key in perms):
            await notice(msg, text("g_limited"))
            return False
    if perms is not None or await sender_is_admin(msg, right):
        if right and not await is_admin(msg.bot, msg.chat.id, msg.bot.id, right):
            await notice(msg, text("g_bot_right", right=RIGHTS_FA.get(right, right)))
            return False
        return True
    if await sender_is_admin(msg):
        await notice(msg, text("g_need_right", right=RIGHTS_FA.get(right, right)))
    else:
        await notice(msg, text("g_admins_only"))
    return False


# ---- text helpers ----------------------------------------------------------------------------------------
RLM = "\u200f"
_TAG = re.compile(r"<[^>]+>")


def rtl(html_text: str) -> str:
    """Every line whose first letter is Latin (a name such as "Mender") gets an invisible right-to-left mark, so the
    Persian line is shown right-aligned instead of left-aligned."""
    import html as _html
    import unicodedata
    out = []
    for line in (html_text or "").split("\n"):
        first = ""
        for ch in _html.unescape(_TAG.sub("", line)):
            kind = unicodedata.bidirectional(ch)
            if kind in ("L", "R", "AL"):
                first = kind
                break
        out.append(RLM + line if first == "L" and not line.startswith(RLM) else line)
    return "\n".join(out)


def mention(user_id: int, name: str | None) -> str:
    return f'<a href="tg://user?id={user_id}">{esc(name or user_id)}</a>'


def user_mention(user: User) -> str:
    return mention(user.id, user.full_name)


def rough_duration(seconds: int) -> str:
    """A remaining time, rounded up to what people say (25 ساعت, 3 روز, 15 دقیقه)."""
    seconds = max(int(seconds), 1)
    for unit, name in ((86400, "روز"), (3600, "ساعت")):
        if seconds >= 2 * unit:
            return f"{-(-seconds // unit)} {name}"
    if seconds >= 3600:
        return f"{-(-seconds // 3600)} ساعت"
    return f"{-(-seconds // 60)} دقیقه"


# ---- commands (cleaned up after a while when the group wants that) ------------------------------------------
COMMAND_NAMES: set[str] = set()                 # every group command (filled when the group router is built)
_CMD = re.compile(r"^[/!]([A-Za-z0-9_]+)(?:@(\w+))?(?:\s|$)")


async def our_command(msg: Message) -> bool:
    """The message is one of this bot's group commands (not another bot's /start@OtherBot, not "!!!")."""
    m = _CMD.match(msg.text or msg.caption or "")
    if not m or m.group(1).lower() not in COMMAND_NAMES:
        return False
    if m.group(2):
        me = await msg.bot.me()
        return m.group(2).lower() == (me.username or "").lower()
    return True


async def clean_after(msg: Message) -> int:
    """Seconds after which this command and the bot's answer to it are removed (0 = they stay)."""
    if not _CTX or not await our_command(msg) or not await groups(_CTX[0]).known(msg.chat.id):
        return 0
    return int(await groups(_CTX[0]).get(msg.chat.id, "clean_commands") or 0)


async def reply(msg: Message, text: str, **kw) -> Message | None:
    text = rtl(text)
    sent = None
    try:
        sent = await msg.reply(text, **kw)
    except TelegramBadRequest:                      # the message to reply to is already gone
        try:
            thread = msg.message_thread_id if msg.is_topic_message else None      # the same topic, not "General"
            sent = await msg.bot.send_message(msg.chat.id, text, message_thread_id=thread, **kw)
        except TelegramAPIError as e:
            log.warning("cannot send to group %s: %s", msg.chat.id, e)
    except TelegramAPIError as e:
        log.warning("cannot send to group %s: %s", msg.chat.id, e)
    if sent is not None and (ttl := await clean_after(msg)):
        await _CTX[0].cleaner.track(msg.chat.id, sent.message_id, "notice", ttl)
    return sent


async def reply_list(msg: Message, head: str, items: list[str], sep: str = "\n", limit: int = 3500,
                     most: int = 5) -> None:
    """A heading and a list of any length: as many messages as it takes (at most `most`), never cut inside an item."""
    page, sent = head, 0
    for i, item in enumerate(items):
        if len(page) + len(sep) + len(item) > limit and page != head:
            await reply(msg, page)
            sent += 1
            if sent >= most:
                await reply(msg, f"… و {len(items) - i} مورد دیگر (فهرست کامل در پنل ربات)")
                return
            page = item
        else:
            page += ("\n" if page == head else sep) + item
    await reply(msg, page)


async def delete(bot: Bot, chat_id: int, message_id: int | None) -> bool:
    if not message_id:
        return False
    try:
        return bool(await bot.delete_message(chat_id, message_id))
    except TelegramAPIError:
        return False


def fill(template: str, user: User, chat_title: str, count: int | None = None) -> str:
    values = {
        "first": esc(user.first_name or ""),
        "last": esc(user.last_name or ""),
        "fullname": esc(user.full_name),
        "username": f"@{esc(user.username)}" if user.username else user_mention(user),
        "mention": user_mention(user),
        "id": str(user.id),
        "chatname": esc(chat_title or ""),
        "count": str(count) if count is not None else "",
    }
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), template)


def command_html(msg: Message) -> str:
    """The formatted text after the command."""
    html_text = msg.html_text if (msg.text or msg.caption) else ""
    return re.sub(r"^\s*[/!]\S+[ \t]*\n?", "", html_text, count=1).strip()


# ---- matching (quick replies, blocklist) -----------------------------------------------------------------------------
_FA = str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه", "أ": "ا", "إ": "ا", "ٱ": "ا", "ـ": None,
                     "\u200c": " ", "\u200d": None, "\u200e": None, "\u200f": None,
                     "\u064b": None, "\u064c": None, "\u064d": None, "\u064e": None, "\u064f": None,
                     "\u0650": None, "\u0651": None, "\u0652": None})


def normalize(text: str) -> str:
    """For matching: Arabic letters as Persian, no tatweel / diacritics / zero-width marks (a half-space counts as a
    space), Persian digits as ASCII, lower case, single spaces."""
    return " ".join(ascii_digits((text or "").translate(_FA)).lower().split())


def contains_word(needle: str, text: str) -> bool:
    """`needle` (normalized) is in `text` (normalized) as a whole word / phrase."""
    if not needle:
        return False
    return re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", text) is not None


# ---- durations -------------------------------------------------------------------------------------------
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800,
          "ث": 1, "د": 60, "س": 3600, "ر": 86400, "ه": 604800}
_DURATION = re.compile(r"^(\d+)\s*([smhdwثدسره])$", re.I)


def parse_duration(token: str | None) -> int | None:
    """'30m' / '2h' / '1d' / '1w' (also Persian digits) -> seconds; None if it is not a duration."""
    if not token:
        return None
    m = _DURATION.match(ascii_digits(token.strip()))
    if not m:
        return None
    return int(m.group(1)) * _UNITS[m.group(2).lower()]


def human_duration(seconds: int) -> str:
    if not seconds:
        return "همیشه"
    for unit, name in ((604800, "هفته"), (86400, "روز"), (3600, "ساعت"), (60, "دقیقه")):
        if seconds % unit == 0:
            return f"{seconds // unit} {name}"
    return f"{seconds} ثانیه"


def until(seconds: int) -> int | None:
    """Telegram treats less than 30 seconds or more than 366 days as forever."""
    if not seconds or seconds > 366 * 86400:          # (a far larger number is refused by Telegram, not "forever")
        return None
    return int(time.time()) + max(seconds, 35)


# ---- the user a command is about ---------------------------------------------------------------------------
@dataclass
class Target:
    id: int
    name: str
    is_bot: bool = False
    username: str | None = None
    first: str | None = None
    channel: bool = False               # a message sent as a channel

    @classmethod
    def of(cls, user: User) -> "Target":
        return cls(user.id, user.full_name, user.is_bot, user.username, user.first_name)

    @classmethod
    def of_chat(cls, chat) -> "Target":
        return cls(chat.id, chat.title or str(chat.id), False, chat.username, chat.title, channel=True)

    @classmethod
    def sender(cls, msg: Message) -> "Target | None":
        """Who wrote the message: a person, or the channel it was sent as."""
        if msg.sender_chat is not None:
            return cls.of_chat(msg.sender_chat)
        return cls.of(msg.from_user) if msg.from_user else None

    @property
    def mention(self) -> str:
        if self.channel:
            return f'<a href="https://t.me/{esc(self.username)}">{esc(self.name)}</a>' if self.username else \
                f"<b>{esc(self.name)}</b>"
        return mention(self.id, self.name)

    @property
    def handle(self) -> str:
        """@username (Telegram links it), else the name linked to the profile."""
        return f"@{esc(self.username)}" if self.username else self.mention

    def values(self) -> dict:
        """The person shortcodes every group text understands."""
        from ..core.htmlutil import Html
        return {"mention": Html(self.mention), "username": Html(self.handle), "first": self.first or self.name,
                "fullname": self.name, "id": str(self.id)}


async def target(msg: Message, ctx: AppContext, args: str | None) -> tuple[Target | None, str]:
    """Who the command is about: a text-mention, an @username, a numeric id, or the replied-to person.
    A target written right after the command wins over a reply (e.g. replying to a report with `/ban @spammer` bans
    @spammer); someone mentioned later, in the reason, doesn't. Returns (target, the rest of the arguments)."""
    words = (args or "").split(maxsplit=1)
    first, rest = (words[0] if words else ""), (words[1] if len(words) > 1 else "")
    raw = (msg.text or msg.caption or "").encode("utf-16-le")       # entity offsets count UTF-16 units, not characters
    mentions = [e for e in (msg.entities if msg.text else msg.caption_entities) or []
                if e.type == "text_mention" and e.user]

    def mentioned(ent) -> tuple[Target, str]:
        end = (ent.offset + ent.length) * 2
        return Target.of(ent.user), raw[end:].decode("utf-16-le", "ignore").strip() if len(raw) >= end else rest

    for ent in mentions:
        if len(raw[:ent.offset * 2].decode("utf-16-le", "ignore").split()) <= 1:       # only the command is before it
            return mentioned(ent)
    if first.startswith("@") and len(first) > 1:
        found = await groups(ctx).by_username(msg.chat.id, first)
        if found and await _still_theirs(msg, ctx, found[0], first[1:]):
            return Target(found[0], found[1], username=first[1:]), rest
        if found:
            await notice(msg, f"⚠️ یوزرنیم {esc(first)} دیگر مال کسی که می‌شناسم نیست (عوض شده است). روی پیام شخص "
                              "ریپلای کنید یا آیدی عددی‌اش را بفرستید.")
        else:
            await notice(msg, f"⚠️ کاربر {esc(first)} را نمی‌شناسم. روی پیامش ریپلای کنید یا آیدی عددی‌اش را بفرستید.")
        return None, rest
    num = ascii_digits(first)
    if num.isdecimal() and 5 <= len(num) <= 18:
        uid = int(num)
        name, username = await groups(ctx).person(msg.chat.id, uid) or (num, None)
        return Target(uid, name or num, username=username), rest
    r = msg.reply_to_message
    # in a forum every message "replies" to its topic's first service message: that is not a real reply
    if r is not None and r.from_user is not None and r.sender_chat is None and not r.forum_topic_created:
        return Target.of(r.from_user), (args or "").strip()
    if mentions:                                     # "/ban لطفاً <mention>": nobody else could be meant
        return mentioned(mentions[0])
    await notice(msg, "⚠️ روی پیام کاربر ریپلای کنید یا یوزرنیم / آیدی عددی‌اش را بعد از دستور بنویسید.")
    return None, (args or "").strip()


async def _still_theirs(msg: Message, ctx: AppContext, uid: int, username: str) -> bool:
    """The username the bot remembers for `uid` is still theirs: Telegram is asked who `uid` is now. Someone who changed
    their username (and maybe passed the old one on) is not the one meant: the wrong person must not be punished.
    When Telegram can't say (an error), what the bot remembers is used."""
    forget_admins(msg.chat.id, uid)                  # asked now, not from the 5-minute cache
    m = await member(msg.bot, msg.chat.id, uid)
    user = getattr(m, "user", None)
    if user is None or getattr(user, "id", None) != uid:
        return True
    current = getattr(user, "username", None)
    if current is not None and current.lower() == username.lower():
        return True
    if current is None and not getattr(user, "first_name", None):
        return True                                  # an empty answer: nothing to compare
    # stale: forget the old username so it is not offered again
    await ctx.db.execute("UPDATE group_members SET username=? WHERE user_id=?", (current, uid))
    await ctx.db.execute("UPDATE users SET username=? WHERE id=?", (current, uid))
    return False


async def protected(msg: Message, t: Target) -> bool:
    """Admins, the bot itself and the sender can't be punished. Tells the sender."""
    if t.id == msg.bot.id:
        await notice(msg, "😅 نمی‌توانم با خودم این کار را بکنم.")
        return True
    if msg.from_user and t.id == msg.from_user.id and not anonymous_admin(msg):
        await notice(msg, "🤔 نمی‌توانید این کار را روی خودتان انجام دهید.")
        return True
    if t.id == ANON_ADMIN or await is_admin(msg.bot, msg.chat.id, t.id):
        await notice(msg, text("g_protected", who=t))
        return True
    return False


# ---- actions ---------------------------------------------------------------------------------------------
MUTED = ChatPermissions(can_send_messages=False, can_send_audios=False, can_send_documents=False,
                        can_send_photos=False, can_send_videos=False, can_send_video_notes=False,
                        can_send_voice_notes=False, can_send_polls=False, can_send_other_messages=False,
                        can_add_web_page_previews=False)
OPEN = ChatPermissions(can_send_messages=True, can_send_audios=True, can_send_documents=True, can_send_photos=True,
                       can_send_videos=True, can_send_video_notes=True, can_send_voice_notes=True,
                       can_send_polls=True, can_send_other_messages=True, can_add_web_page_previews=True)


async def group_permissions(bot: Bot, chat_id: int) -> ChatPermissions:
    """The group's own default permissions (an unmuted member gets exactly these)."""
    try:
        chat = await bot.get_chat(chat_id)
        if getattr(chat, "permissions", None):
            return chat.permissions
    except TelegramAPIError:
        pass
    return OPEN


async def punish(bot: Bot, chat_id: int, user_id: int, mode: str, seconds: int = 0) -> None:
    """ban / mute / kick. Raises TelegramAPIError when Telegram refuses."""
    if mode == "ban":
        await bot.ban_chat_member(chat_id, user_id, until_date=until(seconds))
    elif mode == "mute":
        await bot.restrict_chat_member(chat_id, user_id, MUTED, until_date=until(seconds),
                                       use_independent_chat_permissions=True)
    elif mode == "kick":
        # removed for a minute: if lifting the ban fails, Telegram lifts it by itself (a kick is never a lasting ban)
        await bot.ban_chat_member(chat_id, user_id, until_date=until(60))
        try:
            await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
        except TelegramAPIError as e:
            log.info("lifting the ban of a kick in %s failed (it ends in a minute): %s", chat_id, e)
    forget_admins(chat_id, user_id)


MODE_FA = {"ban": "مسدود (بن)", "mute": "بی‌صدا (میوت)", "kick": "اخراج (کیک)", "delete": "فقط حذف پیام",
           "warn": "اخطار"}


def is_basic(chat) -> bool:
    """A basic ("normal") group, not a supergroup. `chat`: a Chat (its type says it), or only an id (supergroup ids
    start with -100, basic group ids don't)."""
    if isinstance(chat, int):
        return -10 ** 12 < chat < 0
    return chat.type == "group"


BASIC_HINT = ("ℹ️ این گروه یک <b>گروه معمولی</b> است، نه سوپرگروه. تلگرام فهرست «کاربران حذف‌شده» و «استثناها» و "
              "بی‌صدا کردن (میوت) را فقط در <b>سوپرگروه</b> دارد؛ در گروه معمولی بن فقط کاربر را بیرون می‌کند و میوت "
              "ممکن نیست.\n🔄 تبدیل به سوپرگروه: تنظیمات گروه ← «تاریخچه‌ی گفتگو برای اعضای جدید» را روی "
              "«نمایان» بگذارید (یا گروه را عمومی کنید). تنظیمات ربات خودکار به سوپرگروه منتقل می‌شود.")


def telegram_error(e: TelegramAPIError) -> str:
    text = str(getattr(e, "message", e))
    if "supergroup" in text.lower():
        return BASIC_HINT
    if "not enough rights" in text or "CHAT_ADMIN_REQUIRED" in text or "rights" in text:
        return "⚠️ ربات دسترسی کافی ندارد. ربات را مدیر گروه کنید و دسترسی لازم را بدهید."
    if "user is an administrator" in text or "can't remove chat owner" in text:
        return "🛡 این کاربر مدیر گروه است."
    if "user not found" in text or "PARTICIPANT_ID_INVALID" in text:
        return "⚠️ این کاربر در گروه پیدا نشد."
    return f"⚠️ تلگرام نپذیرفت: <code>{esc(text[:200])}</code>"
