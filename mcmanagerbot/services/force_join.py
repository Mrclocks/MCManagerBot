"""Forced channel membership: users must be members of every enabled channel before they can use the bot.

Membership is checked with getChatMember (the bot must be an admin of the channel). A positive answer is cached
for a few minutes so menus stay fast. When the bot cannot check a channel at all (it was removed, the channel was
deleted...), users are let through instead of being locked out, and the owners are warned (at most once an hour).

Short-lived problems (network, Telegram's own errors, flood limits) are retried once and only reported when they
keep happening; an error about one user never marks the channel as broken."""
from __future__ import annotations

import asyncio
import logging
import re
import time

from aiogram import Bot
from aiogram.exceptions import (TelegramAPIError, TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter,
                                TelegramServerError)
from aiogram.types import InlineKeyboardMarkup

from ..context import AppContext
from ..core.htmlutil import esc
from ..ui import ab, kb, send

log = logging.getLogger("mcmanagerbot.force_join")

JOINED = {"member", "administrator", "creator"}
MEMBER_TTL = 60                  # seconds a positive membership answer is trusted (/start always re-checks)
ERROR_RETRY = 60                 # seconds to back off a broken channel on ordinary updates (/start re-checks)
ALERT_GAP = 3600                 # at most one "cannot check the channel" warning per channel and hour
CACHE_LIMIT = 50000
TRANSIENT = (TelegramNetworkError, TelegramServerError, TelegramRetryAfter)
TRANSIENT_LIMIT = 5              # short-lived failures in a row before the owners hear about them...
TRANSIENT_SPAN = 60              # ...and only when they have gone on this long (one blip fails many users at once)
RETRY_PAUSE = 1                  # seconds before the one retry (a longer flood wait is not waited for)

_members: dict[tuple[int, str], float] = {}
_alerts: dict[str, float] = {}
_error_at: dict[str, float] = {}
_failures: dict[str, tuple[int, float]] = {}  # channel -> (short-lived failures in a row, when the first one was)
# channel -> the last error of a membership check (cleared by the next successful check). While a channel has one,
# its members are NOT checked (users are let in), so the admin panel shows it until it is fixed.
errors: dict[str, str] = {}
_USERNAME = re.compile(r"^@?([A-Za-z][A-Za-z0-9_]{3,31})$")
_LINK = re.compile(r"^(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z][A-Za-z0-9_]{3,31})/?$")


def parse_chat(text: str) -> str | None:
    """'@name' / 'name' / 't.me/name' / '-100123' -> the chat reference getChatMember accepts; None if invalid."""
    t = (text or "").strip()
    if re.fullmatch(r"-100\d{5,}", t):
        return t
    m = _USERNAME.match(t) or _LINK.match(t)
    return f"@{m.group(1)}" if m else None


def valid_link(url: str) -> bool:
    for prefix in ("https://t.me/", "http://t.me/", "https://telegram.me/"):
        if url.startswith(prefix):
            rest = url[len(prefix):]
            return bool(rest) and not any(ch.isspace() for ch in rest)
    return False


def channels(ctx: AppContext, only_enabled: bool = True) -> list[dict]:
    items = ctx.settings.get("force_join_channels") or []
    return [c for c in items if c.get("enabled", True) or not only_enabled]


def active(ctx: AppContext) -> bool:
    return bool(ctx.settings.get("force_join_enabled")) and bool(channels(ctx))


def forget(user_id: int | None = None) -> None:
    """Drop cached answers (all of them, or one user's) - e.g. after the channel list changed."""
    if user_id is None:
        _members.clear()
        _alerts.clear()
        _error_at.clear()
        _failures.clear()
        errors.clear()
        return
    for key in [k for k in _members if k[0] == user_id]:
        _members.pop(key, None)


_alert_msgs: dict[tuple[int, str], int] = {}     # (owner id, chat) -> message id of the last warning


async def _alert_owners(bot: Bot, ctx: AppContext, chat: str, error: str, *, transient: bool = False) -> None:
    now = time.monotonic()
    if now - _alerts.get(chat, -ALERT_GAP) < ALERT_GAP:
        return
    _alerts[chat] = now
    for owner in await ctx.admin_ids("settings"):
        key = (owner, chat)
        if key in _alert_msgs:                         # one warning per owner per channel
            await ctx.cleaner.delete_now(bot, owner, [_alert_msgs.pop(key)])
        advice = ("ارتباط سرور با تلگرام مرتب قطع می‌شود؛ شبکه‌ی سرور را بررسی کنید." if transient else
                  "ربات را ادمین کانال کنید.")
        sent = await send(bot, owner, f"⚠️ <b>عضویت اجباری:</b> ربات نمی‌تواند عضویت کانال <code>{esc(chat)}</code> را بررسی کند "
                               f"(<code>{esc(error[:150])}</code>).\nتا رفع مشکل، کاربران بدون بررسی وارد می‌شوند. "
                               f"{advice}", kb([ab("📣 تنظیمات عضویت اجباری", "adm:fj")]),
                   kind="notice", ttl=6 * 3600)
        if sent is not None:
            _alert_msgs[key] = sent.message_id


async def status(bot: Bot, chat: str, user_id: int) -> str:
    """The user's membership status in a channel as Telegram reports it (raises TelegramAPIError)."""
    try:
        member = await bot.get_chat_member(chat, user_id)
    except TelegramBadRequest as e:
        reason = str(e).lower()
        if "participant_id_invalid" not in reason and "member not found" not in reason:
            raise
        # usually "not in the channel" - but only believed when the bot can really check there
        me = await bot.get_chat_member(chat, bot.id)
        if me.status not in ("administrator", "creator"):
            raise
        return "left"
    if member.status == "restricted":
        return "member" if getattr(member, "is_member", False) else "left"
    return member.status


async def is_member(bot: Bot, ctx: AppContext, user_id: int, chat: str, *, force_recheck: bool = False) -> bool:
    key = (user_id, chat)
    now = time.monotonic()
    if _members.get(key, 0) > now:
        return True
    if not force_recheck and chat in errors and now - _error_at.get(chat, 0) < ERROR_RETRY:
        return True                                   # back off broken channel checks on ordinary updates
    try:
        try:
            st = await status(bot, chat, user_id)
        except TRANSIENT as e:
            pause = max(RETRY_PAUSE, getattr(e, "retry_after", 0))
            if pause > 3:
                raise
            await asyncio.sleep(pause)
            st = await status(bot, chat, user_id)
    except TRANSIENT as e:                            # the setup is fine: let this one in, don't cry wolf
        log.warning("cannot check membership of %s in %s for now: %s", user_id, chat, e)
        count, first = _failures.get(chat, (0, now))
        _failures[chat] = (count + 1, first)
        if count + 1 >= TRANSIENT_LIMIT and now - first >= TRANSIENT_SPAN:
            errors[chat] = str(e)
            _error_at[chat] = now
            await _alert_owners(bot, ctx, chat, str(e), transient=True)
        return True
    except TelegramAPIError as e:
        reason = str(e).lower()
        if "user not found" in reason or "user_id_invalid" in reason:
            log.info("membership of %s in %s unknown: %s", user_id, chat, e)
            return True                               # about this user only: the channel works
        log.warning("cannot check membership of %s in %s: %s", user_id, chat, e)
        errors[chat] = str(e)
        _error_at[chat] = now
        await _alert_owners(bot, ctx, chat, str(e))
        return True                                   # fail open: a broken setup must not lock every user out
    _failures.pop(chat, None)
    errors.pop(chat, None)
    _error_at.pop(chat, None)
    joined = st in JOINED
    if joined:
        if len(_members) > CACHE_LIMIT:
            _members.clear()
        _members[key] = now + MEMBER_TTL
    return joined


async def missing(bot: Bot, ctx: AppContext, user_id: int, *, force_recheck: bool = False) -> list[dict]:
    """The enabled channels this user has not joined yet."""
    if not active(ctx):
        return []
    return [c for c in channels(ctx) if not await is_member(bot, ctx, user_id, c["chat"], force_recheck=force_recheck)]


def markup(ctx: AppContext, chans: list[dict]) -> InlineKeyboardMarkup:
    rows = [[ctx.buttons.make("force_join_open", url=c["url"], title=c.get("title") or c["chat"])]
            for c in chans if c.get("url")]
    rows.append([ctx.buttons.make("force_join_check", "fj:check")])
    return kb(*rows)
