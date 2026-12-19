"""Bans and mutes as Telegram shows them: actions admins take in Telegram itself reach the moderation log (with who
did them), a removed member gets no goodbye, a basic group (no "removed users" / "exceptions" lists, no muting) is
explained, and a few moderation fixes (a refused /dban keeps the message, a mute outlasts a pending captcha)."""
from __future__ import annotations

import itertools
from datetime import datetime, timedelta

import pytest
from aiogram.types import (Chat, ChatMemberBanned, ChatMemberLeft, ChatMemberMember, ChatMemberRestricted,
                           ChatMemberUpdated, Message, Update, User)

from conftest import OWNER
from mcmanagerbot.group import common
from mcmanagerbot.group.common import groups

LOG = -100999
_ids = itertools.count(50000)


@pytest.fixture(autouse=True)
def _clean():
    from mcmanagerbot.group import greet
    common.forget_admins()
    greet._recent.clear()


def _user(uid, name="Neo"):
    return User(id=uid, is_bot=False, first_name=name, username=f"user{uid}")


def _restricted(user, can_send=False, until=None):
    return ChatMemberRestricted(
        status="restricted", user=user, is_member=True, can_send_messages=can_send, can_send_audios=can_send,
        can_send_documents=can_send, can_send_photos=can_send, can_send_videos=can_send,
        can_send_video_notes=can_send, can_send_voice_notes=can_send, can_send_polls=can_send,
        can_send_other_messages=can_send, can_add_web_page_previews=can_send, can_change_info=False,
        can_invite_users=False, can_pin_messages=False, can_manage_topics=False, can_react_to_messages=can_send,
        can_edit_tag=False,
        until_date=until or datetime.fromtimestamp(0))


async def _member_update(h, actor, old, new):
    from test_groups import GROUP
    upd = ChatMemberUpdated(chat=Chat(id=GROUP, type="supergroup", title="Test Group"), from_user=actor,
                            date=datetime.now(), old_chat_member=old, new_chat_member=new)
    await h.dp.feed_update(h.bot, Update(update_id=next(_ids), chat_member=upd))


def _log(h):
    return [d["text"] for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == LOG]


async def test_a_ban_in_telegram_itself_is_logged_with_the_admin(h):
    from test_groups import ADMIN, GROUP, setup_group
    await setup_group(h)
    await groups(h.ctx).set(GROUP, log_chat=LOG, log_title="Log")
    neo = _user(6006)
    await _member_update(h, _user(ADMIN, "Boss"), ChatMemberMember(user=neo),
                         ChatMemberBanned(user=neo, until_date=datetime.fromtimestamp(0)))
    log = _log(h)
    assert len(log) == 1 and "بن" in log[0] and f"@user{ADMIN}" in log[0] and "تلگرام" in log[0]
    assert "6006" in log[0]


async def test_a_mute_and_unmute_in_telegram_itself_are_logged(h):
    from test_groups import ADMIN, GROUP, setup_group
    await setup_group(h)
    await groups(h.ctx).set(GROUP, log_chat=LOG, log_title="Log")
    neo, boss = _user(6006), _user(ADMIN, "Boss")
    await _member_update(h, boss, ChatMemberMember(user=neo),
                         _restricted(neo, until=datetime.now() + timedelta(hours=2, seconds=30)))
    await _member_update(h, boss, _restricted(neo), ChatMemberMember(user=neo))
    log = _log(h)
    assert len(log) == 2
    assert "میوت" in log[0] and "2 ساعت" in log[0]
    assert "رفع میوت" in log[1]


async def test_the_bots_own_actions_are_not_logged_twice(h):
    from test_groups import ADMIN, GROUP, MEMBER, say, setup_group
    await setup_group(h)
    await groups(h.ctx).set(GROUP, log_chat=LOG, log_title="Log")
    target = await say(h, MEMBER, "spam")
    await say(h, ADMIN, "/ban", reply_to=target)
    assert len(_log(h)) == 1                       # the command logged it
    member = _user(MEMBER)
    bot = User(id=h.bot.id, is_bot=True, first_name="bot")
    await _member_update(h, bot, ChatMemberMember(user=member),
                         ChatMemberBanned(user=member, until_date=datetime.fromtimestamp(0)))
    assert len(_log(h)) == 1                       # Telegram's echo of the bot's own ban is not a second entry


async def test_a_banned_member_gets_no_goodbye(h):
    from test_groups import ADMIN, GROUP, public, say, setup_group
    await setup_group(h)
    await say(h, ADMIN, "/goodbye on")
    await say(h, ADMIN, "/setgoodbye Bye {first}")
    h.session.calls.clear()
    neo = _user(6006)
    await _member_update(h, _user(ADMIN, "Boss"), ChatMemberMember(user=neo),
                         ChatMemberBanned(user=neo, until_date=datetime.fromtimestamp(0)))
    assert not any("Bye" in t for t in public(h))
    # someone who leaves by themselves is still seen off
    trin = _user(7007, "Trinity")
    await _member_update(h, trin, ChatMemberMember(user=trin), ChatMemberLeft(user=trin))
    assert any("Bye Trinity" in t for t in public(h))


async def test_a_member_removed_by_an_admin_service_message_gets_no_goodbye(h):
    from test_groups import ADMIN, gmsg, feed, public, say, setup_group
    await setup_group(h)
    await say(h, ADMIN, "/goodbye on")
    await say(h, ADMIN, "/setgoodbye Bye {first}")
    h.session.calls.clear()
    await feed(h, gmsg(ADMIN, left_chat_member=_user(6006)))
    assert not any("Bye" in t for t in public(h))


def _basic_msg(uid, text, reply_to=None):
    return Message(message_id=next(_ids), date=datetime.now(), chat=Chat(id=-4777, type="group", title="Basic"),
                   from_user=User(id=uid, is_bot=False, first_name=f"U{uid}", username=f"user{uid}"),
                   text=text, reply_to_message=reply_to)


async def test_a_basic_group_explains_why_mute_and_the_ban_list_are_missing(h):
    from test_groups import ADMIN, calls, feed, install_admins
    from mcmanagerbot.group import common as c
    install_admins(h, {ADMIN: "admin", OWNER: "creator"})
    original = h.session.make_request

    async def basic(bot, method, timeout=None):            # answer GetChatMember for the basic group as well
        if type(method).__name__ == "GetChatMember" and method.chat_id == -4777:
            method = method.model_copy(update={"chat_id": -100777})
        return await original(bot, method, timeout)

    h.session.make_request = basic
    await groups(h.ctx).register(-4777, "Basic", OWNER)
    target = _basic_msg(6006, "hello")
    await feed(h, target)
    h.session.calls.clear()
    await feed(h, _basic_msg(ADMIN, "/mute", reply_to=target))
    assert not calls(h, "RestrictChatMember")
    assert any("سوپرگروه" in d.get("text", "") for d in calls(h, "SendMessage"))
    h.session.calls.clear()
    await feed(h, _basic_msg(ADMIN, "/ban", reply_to=target))
    assert calls(h, "BanChatMember")
    assert any("سوپرگروه" in d.get("text", "") for d in calls(h, "SendMessage"))
    assert c.is_basic(-4777) and not c.is_basic(-1001234567890)


async def test_a_refused_dban_keeps_the_message(h):
    from test_groups import ADMIN, MEMBER, calls, say, setup_group
    from aiogram.exceptions import TelegramBadRequest
    await setup_group(h)
    target = await say(h, MEMBER, "evidence")
    original = h.session.make_request

    async def refuse(bot, method, timeout=None):
        if type(method).__name__ == "BanChatMember":
            raise TelegramBadRequest(method, "Bad Request: not enough rights to restrict/unrestrict chat member")
        return await original(bot, method, timeout)

    h.session.make_request = refuse
    h.session.calls.clear()
    await say(h, ADMIN, "/dban", reply_to=target)
    assert not [d for d in calls(h, "DeleteMessage") if d.get("message_id") == target.message_id]


async def test_a_mute_outlasts_a_pending_captcha(h):
    from test_groups import ADMIN, calls, feed, gmsg, press_group, say, setup_group
    await setup_group(h)
    await say(h, ADMIN, "/captcha on")
    await feed(h, gmsg(60066, new_chat_members=[User(id=60066, is_bot=False, first_name="Neo")]))
    answer = await h.ctx.db.scalar("SELECT answer FROM group_captcha")
    await say(h, ADMIN, "/mute 60066")
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha")
    await press_group(h, 60066, f"gcap:60066:{answer}")
    assert calls(h, "RestrictChatMember")[-1]["permissions"]["can_send_messages"] is False
