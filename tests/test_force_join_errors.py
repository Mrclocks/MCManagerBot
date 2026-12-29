"""A passing hiccup is not a broken channel; an error about one user is not either."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import GetChatMember

from mcmanagerbot.services import force_join

CHAT = "@MrClockHub"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(force_join, "RETRY_PAUSE", 0)
    monkeypatch.setattr(force_join, "TRANSIENT_SPAN", 0)
    force_join.forget()
    yield
    force_join.forget()


def answers(monkeypatch, *results):
    queue = list(results)

    async def status(bot, chat, user_id):
        r = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(r, str):
            return r
        raise r(GetChatMember(chat_id=chat, user_id=user_id))

    monkeypatch.setattr(force_join, "status", status)


def net(method):
    return TelegramNetworkError(method, "Request timeout error")


def bad(text):
    return lambda method: TelegramBadRequest(method, text)


async def test_one_network_hiccup_is_retried(h, monkeypatch):
    answers(monkeypatch, net, "left")
    assert await force_join.is_member(h.bot, h.ctx, 5, CHAT) is False
    assert not force_join.errors


async def test_only_a_lasting_network_problem_is_reported(h, monkeypatch):
    answers(monkeypatch, net)
    h.session.calls.clear()
    for uid in range(force_join.TRANSIENT_LIMIT - 1):
        assert await force_join.is_member(h.bot, h.ctx, uid, CHAT) is True
    assert not force_join.errors and not h.session.calls
    await force_join.is_member(h.bot, h.ctx, 99, CHAT)
    assert CHAT in force_join.errors


async def test_one_blip_that_fails_many_users_is_not_reported(h, monkeypatch):
    monkeypatch.setattr(force_join, "TRANSIENT_SPAN", 60)
    answers(monkeypatch, net)
    for uid in range(force_join.TRANSIENT_LIMIT * 3):
        await force_join.is_member(h.bot, h.ctx, uid, CHAT)
    assert not force_join.errors


def telegram(monkeypatch, h, *, bot_is_admin, error="Bad Request: PARTICIPANT_ID_INVALID"):
    async def get_chat_member(chat, user_id):
        if user_id == h.bot.id:
            return SimpleNamespace(status="administrator" if bot_is_admin else "left")
        raise TelegramBadRequest(GetChatMember(chat_id=chat, user_id=user_id), error)

    monkeypatch.setattr(h.bot, "get_chat_member", get_chat_member, raising=False)


async def test_not_in_the_channel_is_believed_when_the_bot_is_its_admin(h, monkeypatch):
    telegram(monkeypatch, h, bot_is_admin=True)
    assert await force_join.status(h.bot, CHAT, 5) == "left"
    assert await force_join.is_member(h.bot, h.ctx, 5, CHAT) is False and not force_join.errors


async def test_a_bot_that_lost_its_rights_locks_nobody_out_and_is_reported(h, monkeypatch):
    telegram(monkeypatch, h, bot_is_admin=False)
    assert await force_join.is_member(h.bot, h.ctx, 5, CHAT) is True
    assert CHAT in force_join.errors


async def test_an_error_about_one_user_does_not_mark_the_channel(h, monkeypatch):
    answers(monkeypatch, bad("Bad Request: user not found"))
    assert await force_join.is_member(h.bot, h.ctx, 6, CHAT) is True
    assert not force_join.errors
    answers(monkeypatch, bad("Bad Request: member list is inaccessible"))
    assert await force_join.is_member(h.bot, h.ctx, 7, CHAT) is True
    assert CHAT in force_join.errors
