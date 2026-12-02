"""Group management (Rose-like): the bot moderates the groups it is added to.

Every update from a group or supergroup goes only to this router; the private-chat routers never see them."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Router
from aiogram.types import CallbackQuery, Message, TelegramObject

from .common import GROUP_TYPES, bind, groups


def chat_type(event: TelegramObject) -> str | None:
    if isinstance(event, Message):
        return event.chat.type
    if isinstance(event, CallbackQuery):
        return event.message.chat.type if event.message else None
    return None


def in_group(event: TelegramObject) -> bool:
    return chat_type(event) in GROUP_TYPES


def in_private(event: TelegramObject) -> bool:
    return chat_type(event) == "private"


class GroupGate(BaseMiddleware):
    """Only groups the bot manages are served. A group the bot was in before group management existed becomes
    managed as soon as one of the bot's own admins (or anyone, when groups are open) uses a command there."""

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        ctx = data["ctx"]
        bind(ctx)
        if isinstance(event, Message):
            if event.new_chat_members or event.left_chat_member or event.migrate_to_chat_id:
                return await handler(event, data)            # joining / leaving decide for themselves
            chat = event.chat
            if not await groups(ctx).known(chat.id):
                text = (event.text or "").strip()
                if not text[:1] in ("/", "!") or event.from_user is None:
                    return None
                from .greet import allowed_to_add
                role = await ctx.role_of(event.from_user.id)
                if not allowed_to_add(ctx, role):
                    return None
                await groups(ctx).register(chat.id, chat.title or "", event.from_user.id)
        elif isinstance(event, CallbackQuery):
            if event.message is None or not await groups(ctx).known(event.message.chat.id):
                return None
        return await handler(event, data)


def build_group_router() -> Router:
    from . import content, greet, misc, moderation, protect, replies
    root = Router(name="group")
    root.message.filter(in_group)
    root.callback_query.filter(in_group)
    gate = GroupGate()
    root.message.middleware(gate)
    root.callback_query.middleware(gate)
    for mod in (greet, moderation, content, replies, protect, misc):
        root.include_router(mod.router)
    root.include_router(protect.watch)              # last: every message no command took
    return root
