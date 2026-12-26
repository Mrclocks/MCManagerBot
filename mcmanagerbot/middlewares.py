"""Per-update middleware: register user, ban / maintenance gate, forced channel join, throttle, callback ack,
input clean-up."""
from __future__ import annotations

import time
from collections import deque
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message, TelegramObject

from .context import AppContext
from .core import htmlutil
from .services import force_join, history
from .ui import send, show, split_page


DENY_GAP = 60                                    # a banned user hears "you are banned" at most once a minute
RATE_WINDOW = 60                                 # seconds: the window of the per-user message limit (msg_rate_limit)
SEEN_EVERY = 600                                 # the user's row is refreshed at most this often (or when they change)


class CoreMiddleware(BaseMiddleware):
    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self._last: dict[int, float] = {}
        self._denied: dict[int, float] = {}
        self._msgs: dict[int, deque] = {}
        self._slowed: dict[int, float] = {}

    @staticmethod
    def _prune(d: dict[int, float], older_than: float) -> None:
        if len(d) > 5000:                         # keep memory bounded on busy bots
            for k in [k for k, v in d.items() if v < older_than]:
                d.pop(k, None)

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        if isinstance(event, CallbackQuery) and (event.data or "").startswith(("adm:", "tka:")):
            bare = split_page(event.data)            # the page of a long list (see ui.paged)
            if bare != event.data:
                event = event.model_copy(update={"data": bare})
        user = data.get("event_from_user")
        if user is None or user.is_bot:
            return await handler(event, data)
        tokens = history.begin(user.id)              # 📜 whose changes these are (settings history)
        try:
            return await self._handle(handler, event, data, user)
        finally:
            history.end(tokens)

    @staticmethod
    def _join_exempt(event: TelegramObject) -> bool:
        """Updates that must work before the user has joined the channels (the re-check, claiming the bot)."""
        if isinstance(event, CallbackQuery):
            return (event.data or "").startswith("fj:")
        text = (getattr(event, "text", None) or "").strip()
        return text.split("@")[0].split(" ")[0] == "/claim"

    @staticmethod
    def _is_start(event: TelegramObject) -> bool:
        text = (getattr(event, "text", None) or "").strip()
        return isinstance(event, Message) and text.split("@")[0].split(" ")[0] == "/start"

    async def _handle(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                      event: TelegramObject, data: dict[str, Any], user) -> Any:
        chat = data.get("event_chat")
        if chat is not None and chat.type != "private":
            data["ctx"] = self.ctx
            if chat.type in ("group", "supergroup"):     # group management (see group/)
                return await handler(event, data)
            return None                                  # channels: nothing to do
        upd = data.get("event_update")
        is_edit = upd is not None and upd.edited_message is not None

        ctx = self.ctx
        is_new = await self._register(user)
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

        # messages per minute (admins exempt): enforced BEFORE force_join so non-members cannot flood getChatMember
        if role is None and isinstance(event, Message) and not is_edit and self._too_fast(user.id):
            t = time.monotonic()
            if t - self._slowed.get(user.id, -RATE_WINDOW) >= RATE_WINDOW:
                self._slowed[user.id] = t
                self._prune(self._slowed, t - RATE_WINDOW)
                await send(event.bot, event.chat.id, ctx.texts.get("slow_down"), kind="notice", ttl=60)
            return None

        # throttle (admins exempt): enforced BEFORE force_join
        gap = ctx.settings.get("throttle_ms", 600) / 1000
        t = time.monotonic()
        if is_cb:
            if role is None and t - self._last.get(user.id, 0) < gap:
                await self._ack(event)
                return None
            self._last[user.id] = t
            self._prune(self._last, t - 60)

        # forced channel membership (admins exempt): nothing else works until the user has joined
        if role is None and not is_edit and not self._join_exempt(event) and force_join.active(ctx):
            is_start = self._is_start(event)
            if is_start:
                force_join.forget(user.id)                # entering the bot: always ask Telegram again
            chans = await force_join.missing(event.bot, ctx, user.id, force_recheck=is_start)
            if chans:
                if isinstance(event, CallbackQuery):
                    await self._ack(event)
                await show(event, ctx.texts.get("force_join"), force_join.markup(ctx, chans))
                if isinstance(event, Message):
                    await ctx.cleaner.drop_input(event.bot, event.chat.id, event.message_id)
                return None

        try:
            result = await handler(event, data)
            if isinstance(event, Message) and not is_edit:   # the typed message has been handled: tidy it away
                await ctx.cleaner.drop_input(event.bot, event.chat.id, event.message_id)
            return result
        finally:
            if is_cb:
                await self._ack(event)

    async def _register(self, user) -> bool:
        """Create / refresh the user's row; True for a new user. An unchanged user is written at most every
        SEEN_EVERY seconds instead of on every update."""
        t = time.monotonic()
        written = self.ctx.user_rows
        last = written.get(user.id)
        if last and t - last[0] < SEEN_EVERY and last[1] == user.username and last[2] == user.full_name:
            return False
        now = int(time.time())
        async with self.ctx.db.write_lock():
            is_new = await self.ctx.db.scalar("SELECT 1 FROM users WHERE id=?", (user.id,)) is None
            ops = []
            if user.username:            # a username belongs to one person: whoever had it before no longer does
                ops.append(("UPDATE users SET username=NULL WHERE username=? COLLATE NOCASE AND id<>?", (user.username, user.id)))
            ops.append(("INSERT INTO users(id, username, first_name, created_at, last_seen) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET username=excluded.username, "
                        "first_name=excluded.first_name, last_seen=excluded.last_seen, blocked=0, "
                        # someone banned by id before they ever came (last_seen 0) joins now
                        "created_at=CASE WHEN users.last_seen=0 THEN excluded.created_at ELSE users.created_at END",
                        (user.id, user.username, user.full_name, now, now)))
            await self.ctx.db.batch(ops)
        if len(written) > 50000:
            written.clear()
        written[user.id] = (t, user.username, user.full_name)
        return is_new

    def _too_fast(self, user_id: int) -> bool:
        limit = self.ctx.settings.get("msg_rate_limit") or 0
        if limit <= 0:
            return False
        t = time.monotonic()
        q = self._msgs.setdefault(user_id, deque())
        while q and t - q[0] > RATE_WINDOW:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(t)
        if len(self._msgs) > 5000:
            for k in [k for k, v in self._msgs.items() if not v or t - v[-1] > RATE_WINDOW]:
                self._msgs.pop(k, None)
        return False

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
