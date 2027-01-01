from __future__ import annotations

import itertools
from datetime import datetime
from pathlib import Path

import pytest_asyncio
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.methods import (EditMessageText, GetMyDescription, GetMyName, GetMyShortDescription,
                             SendMessage, TelegramMethod)
from aiogram.types import (BotDescription, BotName, BotShortDescription, CallbackQuery, Chat, Message,
                           Update, User)

from mcmanagerbot.ai import docs as ai_docs
from mcmanagerbot.config import Config
from mcmanagerbot.context import build_context
from mcmanagerbot.group import greet
from mcmanagerbot.handlers import build_dispatcher
from mcmanagerbot.services import force_join

ai_docs.LOCAL_CLONE = False          # tests index through the fake GitHub API transport, never a real git clone

OWNER = 1001
USER = 2002


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls: list[tuple[str, dict]] = []
        self._ids = itertools.count(100)
        self.reject_premium = False
        self.member_status: dict[int, str] = {}       # channel membership per user (default: a member)

    async def close(self): ...
    async def stream_content(self, *a, **k): ...

    async def make_request(self, bot, method: TelegramMethod, timeout=None):
        data = method.model_dump(exclude_none=True)
        self.calls.append((type(method).__name__, data))
        if self.reject_premium:
            from aiogram.exceptions import TelegramBadRequest
            blob = str(data)
            if "tg-emoji" in blob or "icon_custom_emoji_id" in blob or (
                    getattr(self, "reject_style", False) and "'style'" in blob):
                raise TelegramBadRequest(method, "Bad Request: DOCUMENT_INVALID")
        if isinstance(method, SendMessage) and data.get("chat_id") == getattr(self, "fail_send_to", None):
            from aiogram.exceptions import TelegramBadRequest
            raise TelegramBadRequest(method, "Bad Request: not enough rights to send text messages")
        if isinstance(method, (SendMessage, EditMessageText)) or type(method).__name__ in (
                "SendPhoto", "SendDocument", "SendVideo", "SendAnimation", "SendAudio", "SendVoice", "ForwardMessage",
                "SendRichMessage"):
            chat_id = data.get("chat_id", 0)
            return Message(message_id=next(self._ids), date=datetime.now(),
                           chat=Chat(id=chat_id or 1, type="private"), text=data.get("text", ""))
        if type(method).__name__ == "CopyMessage":
            from aiogram.types import MessageId
            return MessageId(message_id=next(self._ids))
        if type(method).__name__ in ("ForwardMessages", "CopyMessages"):
            from aiogram.types import MessageId
            if getattr(self, "fail_forward", None):
                from aiogram.exceptions import TelegramBadRequest
                raise TelegramBadRequest(method, self.fail_forward)
            return [MessageId(message_id=1000 + i) for i, _ in enumerate(data["message_ids"])]
        if type(method).__name__ == "GetChat":
            from aiogram.types import ChatFullInfo
            if getattr(self, "fail_get_chat", None):
                from aiogram.exceptions import TelegramBadRequest
                raise TelegramBadRequest(method, self.fail_get_chat)
            return ChatFullInfo.model_construct(id=data.get("chat_id"), type="supergroup", title="Archive")
        if type(method).__name__ == "GetMe":
            return User(id=99, is_bot=True, first_name="bot", username="testbot")
        if type(method).__name__ == "GetChatMember":
            from aiogram.types import ChatMemberAdministrator, ChatMemberMember
            if getattr(self, "fail_member", None):
                from aiogram.exceptions import TelegramBadRequest
                raise TelegramBadRequest(method, self.fail_member)
            uid = data.get("user_id")
            if uid == 99:
                return ChatMemberAdministrator.model_construct(status="administrator", user=User(
                    id=99, is_bot=True, first_name="bot"), can_delete_messages=True)
            status = self.member_status.get(uid, "member")
            return ChatMemberMember.model_construct(status=status, user=User(id=uid, is_bot=False, first_name="u"))
        if type(method).__name__ == "GetChatAdministrators":
            return []
        if isinstance(method, GetMyName):
            return BotName(name="TestBot")
        if isinstance(method, GetMyShortDescription):
            return BotShortDescription(short_description="about")
        if isinstance(method, GetMyDescription):
            return BotDescription(description="desc")
        return True

    def last(self, name: str | None = None):
        for n, d in reversed(self.calls):
            if name is None or n == name:
                return d
        return None


class Harness:
    def __init__(self, bot, dp, ctx, session):
        self.bot, self.dp, self.ctx, self.session = bot, dp, ctx, session
        self._uid = itertools.count(1)

    def user(self, uid=USER):
        return User(id=uid, is_bot=False, first_name=f"U{uid}")

    async def say(self, text: str, uid=USER, entities=None):
        msg = Message(message_id=next(self._uid), date=datetime.now(), chat=Chat(id=uid, type="private"),
                      from_user=self.user(uid), text=text, entities=entities)
        return await self.dp.feed_update(self.bot, Update(update_id=next(self._uid), message=msg))

    async def press(self, data: str, uid=USER):
        base = Message(message_id=7, date=datetime.now(), chat=Chat(id=uid, type="private"),
                       from_user=User(id=99, is_bot=True, first_name="bot"), text="x")
        cb = CallbackQuery(id=str(next(self._uid)), from_user=self.user(uid), chat_instance="c",
                           message=base, data=data)
        return await self.dp.feed_update(self.bot, Update(update_id=next(self._uid), callback_query=cb))

    def screen(self):
        """(text, keyboard-as-rows-of-(text, callback, style)) of the last shown screen."""
        for n, d in reversed(self.session.calls):
            if n in ("SendMessage", "EditMessageText"):
                kbd = d.get("reply_markup", {}).get("inline_keyboard", []) if d.get("reply_markup") else []
                return d.get("text", ""), [[(b["text"], b.get("callback_data") or b.get("url"), b.get("style"))
                                            for b in row] for row in kbd]
        return None, []


@pytest_asyncio.fixture
async def h(tmp_path: Path):
    config = Config(bot_token="1:x", owner_id=OWNER, claim_code="secret", db_path=tmp_path / "t.db",
                    backup_dir=tmp_path / "b", timezone="Asia/Tehran", log_level="WARNING")
    ctx = await build_context(config)
    session = FakeSession()
    bot = Bot("1:x", session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML,
                                                                   link_preview_is_disabled=True))
    dp = build_dispatcher(ctx)
    await ctx.settings.set("throttle_ms", 0)
    force_join.forget()
    greet._recent.clear()          # join / "bot added" de-duplication is process-wide: each test starts fresh
    greet.JOIN_GRACE = 0           # "bot added" member updates are decided right away in tests
    yield Harness(bot, dp, ctx, session)
    for task in list(greet._LATER):
        task.cancel()
    force_join.forget()
    greet._recent.clear()
    if ctx.ai_db is not None:
        await ctx.ai_db.close()
    await ctx.db.close()

    def detach(r):  # module-level routers are singletons; free them for the next test
        for sub in r.sub_routers:
            detach(sub)
            sub._parent_router = None
    detach(dp)
