"""Safe send/edit helpers with premium-emoji fallback."""
from __future__ import annotations

import asyncio
import logging
import re
from contextvars import ContextVar
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .core.htmlutil import has_premium, markup_has_icons, strip_icons, strip_premium

log = logging.getLogger("mcmanagerbot.ui")

NOT_MODIFIED = "message is not modified"

CLEANER = None   # set by configure(); None = no clean-up (e.g. scripts)
ON_BLOCKED = None  # set by configure(): told about a user who blocked the bot (their cached row is stale)
# set by the admin panel (handlers/admin/nav.py): (event, text, markup) -> (text, markup) of a screen about to be
# shown - the 🧭 path above it, the ↩️ undo button under a change, counting the screens an admin opens
DECORATE = None


def configure(cleaner, on_blocked=None) -> None:
    global CLEANER, ON_BLOCKED
    CLEANER = cleaner
    ON_BLOCKED = on_blocked


def kb(*rows: list[InlineKeyboardButton] | InlineKeyboardButton) -> InlineKeyboardMarkup:
    """kb([a, b], c) -> rows; a bare button becomes its own row."""
    out = [r if isinstance(r, list) else [r] for r in rows if r]
    return InlineKeyboardMarkup(inline_keyboard=out)


# One colour language everywhere: confirming is green; going back, cancelling, rejecting and deleting are red.
CONFIRM_MARKS = ("✅", "✔️", "☑️")
DANGER_MARKS = ("🔙", "↩️", "✖️", "❌", "🚫", "🗑", "⛔️", "🏠")


def auto_style(text: str) -> str | None:
    """The colour a button gets from what it does (its leading emoji)."""
    t = text.lstrip()
    if t.startswith(CONFIRM_MARKS):
        return "success"
    if t.startswith(DANGER_MARKS):
        return "danger"
    return None


def ab(text: str, cb: str, style: str | None = None) -> InlineKeyboardButton:
    """Admin-panel button; without an explicit style it is coloured by its role (see `auto_style`)."""
    return InlineKeyboardButton(text=text, callback_data=cb, style=style or auto_style(text))


# ---- long lists: pages --------------------------------------------------------------------------------------------
# Telegram refuses a keyboard of more than 100 buttons. A page button carries the list's own callback with "~<page>" at
# its end; the middleware takes that off before any handler sees it (split_page), so a list needs no route of its own.
PER_PAGE = 20
_PAGE: ContextVar[int] = ContextVar("page", default=0)
_PAGE_TAG = re.compile(r"~(\d{1,4})$")


def split_page(data: str) -> str:
    """The callback data without its page, which is remembered for `paged` (0 when there is none)."""
    m = _PAGE_TAG.search(data or "")
    _PAGE.set(int(m[1]) if m else 0)
    return data[:m.start()] if m else data


def paged(rows: list[list[InlineKeyboardButton]], cb: str, *, stay: bool = False,
          size: int = PER_PAGE) -> list[list[InlineKeyboardButton]]:
    """The rows of the current page, then ◀️ / ▶️ when there are more. `cb`: the callback that shows the list. `stay`:
    the buttons act on the list itself (e.g. "remove"), so it comes back on the same page."""
    pages = max(1, -(-len(rows) // size))
    page = min(_PAGE.get(), pages - 1)
    if pages == 1:
        return rows
    out = rows[page * size:(page + 1) * size]
    if stay and page:
        out = [[b.model_copy(update={"callback_data": f"{b.callback_data}~{page}"}) if b.callback_data else b
                for b in row] for row in out]
    nav = [ab("◀️", f"{cb}~{page - 1}")] if page else []
    nav.append(ab(f"{page + 1} / {pages}", f"{cb}~{page}"))
    if page + 1 < pages:
        nav.append(ab("▶️", f"{cb}~{page + 1}"))
    return [*out, nav]


async def _with_fallback(call, text: str | None, markup: InlineKeyboardMarkup | None, **kw: Any):
    try:
        return await call(text, markup, **kw)
    except TelegramBadRequest as e:
        if NOT_MODIFIED in str(e):
            return None
        if has_premium(text) or markup_has_icons(markup):
            log.warning("premium emoji rejected (%s) - retrying with plain emoji", e)
            return await call(strip_premium(text) if text else text, strip_icons(markup), **kw)
        raise


async def send(bot: Bot, chat_id: int, text: str, markup: InlineKeyboardMarkup | None = None, *,
               kind: str | None = None, ttl: int | None = None, req_id: int | None = None,
               ticket_id: int | None = None, **kw: Any) -> Message | None:
    """Send a message; never raises for Telegram-side problems (returns None instead), so one unreachable
    user can't break a loop that notifies many people.

    `kind` registers it for automatic clean-up (see services/cleaner.py): "screen", "notice" (+ttl),
    "action" (has a button still to use), "card", "keep" (important, never removed)."""
    async def call(t, m, **k):
        return await bot.send_message(chat_id, t, reply_markup=m, **k)
    sent = None
    for attempt in range(2):
        try:
            sent = await _with_fallback(call, text, markup, **kw)
            break
        except TelegramForbiddenError:
            log.info("user %s blocked the bot", chat_id)
            if CLEANER is not None and chat_id > 0:
                await CLEANER.db.execute("UPDATE users SET blocked=1 WHERE id=?", (chat_id,))
                if ON_BLOCKED is not None:
                    ON_BLOCKED(chat_id)
            return None
        except TelegramRetryAfter as e:
            if attempt == 0 and e.retry_after <= 10:
                await asyncio.sleep(e.retry_after)
                continue
            log.warning("flood limit while sending to %s (retry after %ss)", chat_id, e.retry_after)
            return None
        except TelegramAPIError as e:
            log.warning("cannot send to %s: %s", chat_id, e)
            return None
    if sent is not None and kind and CLEANER is not None:
        if kind == "screen":
            await CLEANER.screen(bot, chat_id, sent.message_id, ticket=ticket_id)
        else:
            await CLEANER.track(chat_id, sent.message_id, kind, ttl, req_id=req_id, ticket_id=ticket_id)
    return sent


async def flash(event: Message, text: str, seconds: int = 15) -> None:
    """A short-lived hint/warning (disappears by itself)."""
    await send(event.bot, event.chat.id, text, kind="notice", ttl=seconds)


async def show(event: Message | CallbackQuery, text: str,
               markup: InlineKeyboardMarkup | None = None, *, ticket: int | None = None, **kw: Any) -> Message | None:
    """Show THE screen: edit in place for callbacks, new message otherwise; older screens are cleaned up.
    `ticket`: the conversation the screen shows (its opened files stay; see Cleaner.screen)."""
    if DECORATE is not None:
        try:
            text, markup = await DECORATE(event, text, markup)
        except Exception:                       # an extra must never cost the screen itself
            log.exception("decorating a screen failed")
    if isinstance(event, CallbackQuery) and event.message and (
            CLEANER is None or await CLEANER.editable(event.message.chat.id, event.message.message_id)):
        msg = event.message

        async def edit(t, m, **k):
            return await msg.edit_text(t, reply_markup=m, **k)
        try:
            await _with_fallback(edit, text, markup, **kw)
            if CLEANER is not None:
                await CLEANER.screen(event.bot, msg.chat.id, msg.message_id, ticket=ticket)
            return msg                      # (an edited message keeps its id)
        except TelegramBadRequest as e:
            # e.g. the message is a photo (receipt card) or too old to edit -> keep it, send a fresh screen
            log.debug("edit failed (%s) - sending new message", e)
            return await send(event.bot, msg.chat.id, text, markup, kind="screen", ticket_id=ticket, **kw)
    if isinstance(event, CallbackQuery):
        # the pressed message is important (support reply, ticket card...): keep it, open a fresh screen
        chat_id = event.message.chat.id if event.message else event.from_user.id
        return await send(event.bot, chat_id, text, markup, kind="screen", ticket_id=ticket, **kw)
    target = event

    async def reply(t, m, **k):
        return await target.answer(t, reply_markup=m, **k)
    sent = None
    for attempt in range(2):
        try:
            sent = await _with_fallback(reply, text, markup, **kw)
            break
        except TelegramForbiddenError:
            log.info("user %s blocked the bot", target.chat.id)
            if CLEANER is not None and target.chat.id > 0:
                await CLEANER.db.execute("UPDATE users SET blocked=1 WHERE id=?", (target.chat.id,))
                if ON_BLOCKED is not None:
                    ON_BLOCKED(target.chat.id)
            return None
        except TelegramRetryAfter as e:
            if attempt == 0 and e.retry_after <= 10:
                await asyncio.sleep(e.retry_after)
                continue
            log.warning("flood limit while replying to %s (retry after %ss)", target.chat.id, e.retry_after)
            return None
        except TelegramAPIError as e:
            log.warning("cannot reply to %s: %s", target.chat.id, e)
            return None
    if sent is not None and CLEANER is not None:
        await CLEANER.screen(target.bot, target.chat.id, sent.message_id, ticket=ticket)
    return sent
