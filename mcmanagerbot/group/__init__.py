"""Group management (Rose-like): the bot moderates the groups it is added to.

Every update from a group or supergroup goes only to this router; the private-chat routers never see them."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, ChatMemberUpdated, Message, TelegramObject

from aiogram.filters import Command

from .common import COMMAND_NAMES, GROUP_TYPES, bind, clean_after, groups


def chat_type(event: TelegramObject) -> str | None:
    if isinstance(event, (Message, ChatMemberUpdated)):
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
        if isinstance(event, ChatMemberUpdated):
            if not await groups(ctx).known(event.chat.id):
                return None
        elif isinstance(event, Message) and data.get("event_update") is not None and \
                data["event_update"].edited_message is event:
            if not await groups(ctx).known(event.chat.id):
                return None
        elif isinstance(event, Message):
            if event.new_chat_members or event.left_chat_member or event.migrate_to_chat_id:
                return await handler(event, data)            # joining / leaving decide for themselves
            chat = event.chat
            if not await groups(ctx).known(chat.id):
                text = (event.text or "").strip()
                if not text[:1] in ("/", "!") or event.from_user is None:
                    return None
                from .greet import responsible_admin
                who = await responsible_admin(event.bot, ctx, event)
                if who is None:
                    return None
                await groups(ctx).register(chat.id, chat.title or "", who or None)
        elif isinstance(event, CallbackQuery):
            if event.message is None or not await groups(ctx).known(event.message.chat.id):
                try:                                  # don't leave the button spinning
                    await event.answer("⛔️ ربات این گروه را مدیریت نمی‌کند.")
                except TelegramAPIError:
                    pass
                return None
        return await handler(event, data)


def build_group_router() -> Router:
    from . import ai, content, greet, misc, moderation, modlog, profiles, protect, replies
    root = Router(name="group")
    root.message.filter(in_group)
    root.edited_message.filter(in_group)
    root.callback_query.filter(in_group)
    root.chat_member.filter(lambda e: e.chat.type in GROUP_TYPES)
    root.message_reaction.filter(lambda e: e.chat.type in GROUP_TYPES)      # 👍/👎 on AI answers
    gate = GroupGate()
    for observer in (root.message, root.edited_message, root.callback_query, root.chat_member):
        observer.middleware(gate)
    root.message.middleware(protect.Guard())           # after the gate: locks / blocklist / flood before commands
    root.edited_message.middleware(protect.Guard(edited=True))
    root.message.middleware(CleanCommands())
    for mod in (greet, moderation, modlog, profiles, content, replies, protect, ai, misc):
        root.include_router(mod.router)
    root.include_router(protect.watch)              # last: every message no command took
    COMMAND_NAMES.update(command_names(root))
    return root


def command_names(router: Router) -> set[str]:
    """Every command a group router answers (for cleaning commands up)."""
    names: set[str] = set()
    for handler in router.message.handlers:
        for f in handler.filters or []:
            if isinstance(f.callback, Command):
                names |= {c.lower() for c in f.callback.commands if isinstance(c, str)}
    for sub in router.sub_routers:
        names |= command_names(sub)
    return names


class CleanCommands(BaseMiddleware):
    """A group that cleans up commands: the command message goes after the group's time (the bot's answer is
    tracked where it is sent)."""

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        result = await handler(event, data)
        if isinstance(event, Message) and (ttl := await clean_after(event)):
            await data["ctx"].cleaner.track(event.chat.id, event.message_id, "notice", ttl)
        return result
