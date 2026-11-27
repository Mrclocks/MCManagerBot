"""Per-update middleware: register user, ban / maintenance gate, language, forced channel join, throttle, callback ack,
input clean-up."""
from __future__ import annotations

import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message, TelegramObject

from .context import AppContext
from .core import htmlutil, i18n
from .services import force_join
from .ui import send, show


DENY_GAP = 60                                    # a banned user hears "you are banned" at most once a minute


class CoreMiddleware(BaseMiddleware):
    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self._last: dict[int, float] = {}
        self._denied: dict[int, float] = {}

    @staticmethod
    def _prune(d: dict[int, float], older_than: float) -> None:
        if len(d) > 5000:                         # keep memory bounded on busy bots
            for k in [k for k, v in d.items() if v < older_than]:
                d.pop(k, None)

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        user = data.get("event_from_user")
        if user is None or user.is_bot:
            return await handler(event, data)
        # everything for this update speaks the user's language (a guess from Telegram until they choose one)
        chosen = await self.ctx.get_lang(user.id)
        with i18n.lang_ctx(chosen or i18n.detect(user.language_code)):
            data["lang_chosen"] = chosen
            return await self._handle(handler, event, data, user)

    @staticmethod
    def _lang_exempt(event: TelegramObject) -> bool:
        """Updates that must work before a language has been chosen."""
        if isinstance(event, CallbackQuery):
            return (event.data or "").startswith("lang:")
        text = (getattr(event, "text", None) or "").strip()
        return text.split("@")[0].split(" ")[0] in ("/claim", "/language")

    @staticmethod
    def _join_exempt(event: TelegramObject) -> bool:
        """Updates that must work before the user has joined the channels (language choice, the re-check)."""
        if isinstance(event, CallbackQuery):
            return (event.data or "").startswith(("lang:", "fj:"))
        text = (getattr(event, "text", None) or "").strip()
        return text.split("@")[0].split(" ")[0] in ("/claim", "/language")

    async def _handle(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                      event: TelegramObject, data: dict[str, Any], user) -> Any:
        chat = data.get("event_chat")
        if chat is not None and chat.type != "private":
            return None                                  # the bot only talks in private chats
        upd = data.get("event_update")
        is_edit = upd is not None and upd.edited_message is not None

        ctx = self.ctx
        now = int(time.time())
        is_new = await ctx.db.scalar("SELECT 1 FROM users WHERE id=?", (user.id,)) is None
        await ctx.db.execute(
            "INSERT INTO users(id, username, first_name, created_at, last_seen) VALUES(?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET username=excluded.username, "
            "first_name=excluded.first_name, last_seen=excluded.last_seen, blocked=0",
            (user.id, user.username, user.full_name, now, now),
        )
        role = await ctx.role_of(user.id)
        if is_new and ctx.settings.get("notify_new_user"):
            for owner in await ctx.admin_ids("admins"):
                await send(event.bot, owner, f"👤 کاربر جدید: {htmlutil.esc(user.full_name)}"
                           + (f" (@{user.username})" if user.username else "") + f"\n<code>{user.id}</code>",
                           kind="notice", ttl=86400)
        data["ctx"] = ctx
        data["role"] = role
        is_cb = isinstance(event, CallbackQuery)

        if role is None:
            banned = await ctx.db.scalar("SELECT banned FROM users WHERE id=?", (user.id,), 0)
            if banned or ctx.settings.get("maintenance"):
                if is_edit:
                    return None
                if isinstance(event, CallbackQuery):
                    await self._ack(event)
                t = time.monotonic()
                key = user.id * 2 + (1 if banned else 0)
                if t - self._denied.get(key, -DENY_GAP) >= DENY_GAP:      # no reply flood for spammers
                    self._denied[key] = t
                    self._prune(self._denied, t - DENY_GAP)
                    await self._deny(event, ctx.texts.get("banned" if banned else "maintenance"))
                return None

        # first visit: ask for the language BEFORE showing anything else (the menu opens afterwards)
        private = chat is None or chat.type == "private"
        if data["lang_chosen"] is None and private and not is_edit and not self._lang_exempt(event):
            from .handlers.lang import picker
            if isinstance(event, CallbackQuery):
                await self._ack(event)
            await picker(event, ctx)
            if isinstance(event, Message):
                await ctx.cleaner.drop_input(event.bot, event.chat.id, event.message_id)
            return None

        # forced channel membership (admins exempt): nothing else works until the user has joined
        if role is None and not is_edit and not self._join_exempt(event) and force_join.active(ctx):
            chans = await force_join.missing(event.bot, ctx, user.id)
            if chans:
                if isinstance(event, CallbackQuery):
                    await self._ack(event)
                await show(event, ctx.texts.get("force_join"), force_join.markup(ctx, chans))
                if isinstance(event, Message):
                    await ctx.cleaner.drop_input(event.bot, event.chat.id, event.message_id)
                return None

        # throttle (admins exempt)
        gap = ctx.settings.get("throttle_ms", 600) / 1000
        t = time.monotonic()
        if is_cb:
            if role is None and t - self._last.get(user.id, 0) < gap:
                await self._ack(event)
                return None
            self._last[user.id] = t
            self._prune(self._last, t - 60)

        try:
            result = await handler(event, data)
            if isinstance(event, Message) and not is_edit:   # the typed message has been handled: tidy it away
                await ctx.cleaner.drop_input(event.bot, event.chat.id, event.message_id)
            return result
        finally:
            if is_cb:
                await self._ack(event)

    @staticmethod
    async def _ack(cb: CallbackQuery, text: str | None = None) -> None:
        try:
            await cb.answer(text)
        except TelegramBadRequest:
            pass  # already answered by the handler

    async def _deny(self, event: TelegramObject, text: str) -> None:
        if isinstance(event, CallbackQuery):
            await self._ack(event)
            if event.message:
                await send(event.bot, event.message.chat.id, text)
        elif isinstance(event, Message):
            await send(event.bot, event.chat.id, text)
