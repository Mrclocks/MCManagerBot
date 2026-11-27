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

from mcmanagerbot.config import Config
from mcmanagerbot.context import build_context
from mcmanagerbot.handlers import build_dispatcher
from mcmanagerbot.services import force_join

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
        if isinstance(method, (SendMessage, EditMessageText)) or type(method).__name__ in (
                "SendPhoto", "SendDocument", "SendVideo", "SendAnimation", "SendAudio", "SendVoice", "ForwardMessage"):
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
        self.auto_lang = True
        self.codes: dict[int, str] = {}       # telegram language_code per user (tests of the first visit)
        self._seeded: set[int] = set()

    def user(self, uid=USER):
        return User(id=uid, is_bot=False, first_name=f"U{uid}", language_code=self.codes.get(uid))

    async def _seed(self, uid):
        """Existing-user behaviour: pre-select Persian so most tests skip the first-visit language question."""
        if self.auto_lang and uid not in self._seeded:
            self._seeded.add(uid)
            await self.ctx.db.execute(
                "INSERT INTO users(id, first_name, created_at, last_seen, lang) VALUES(?,?,?,?,'fa') "
                "ON CONFLICT(id) DO UPDATE SET lang=COALESCE(lang,'fa')", (uid, f"U{uid}", 1, 1))

    async def say(self, text: str, uid=USER, entities=None):
        await self._seed(uid)
        msg = Message(message_id=next(self._uid), date=datetime.now(), chat=Chat(id=uid, type="private"),
                      from_user=self.user(uid), text=text, entities=entities)
        return await self.dp.feed_update(self.bot, Update(update_id=next(self._uid), message=msg))

    async def press(self, data: str, uid=USER):
        await self._seed(uid)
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
    yield Harness(bot, dp, ctx, session)
    force_join.forget()
    await ctx.db.close()

    def detach(r):  # module-level routers are singletons; free them for the next test
        for sub in r.sub_routers:
            detach(sub)
            sub._parent_router = None
    detach(dp)
