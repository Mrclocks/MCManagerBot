"""Group management (Rose-like): moderation, warnings, welcome + captcha, locks, notes, filters, flood, blocklist."""
from __future__ import annotations

import itertools
import time
from datetime import datetime

import pytest
from aiogram.types import (CallbackQuery, Chat, ChatMemberAdministrator, ChatMemberMember, ChatMemberOwner, Message,
                           MessageEntity, Update, User)

from mcmanagerbot.group import common
from mcmanagerbot.group.protect import _flood

from conftest import OWNER

GROUP = -100777
ADMIN = 3003
MEMBER = 4004
STRANGER = 5005
_ids = itertools.count(1000)


@pytest.fixture(autouse=True)
def _fresh():
    common.forget_admins()
    _flood.clear()
    yield
    common.forget_admins()


def install_admins(h, admins: dict[int, str]):
    """GetChatMember answers: these users are admins ('creator' / 'admin'), the bot is an admin with every right."""
    original = h.session.make_request

    async def make_request(bot, method, timeout=None):
        if type(method).__name__ == "GetChatMember" and method.chat_id == GROUP:
            h.session.calls.append(("GetChatMember", method.model_dump(exclude_none=True)))
            uid = method.user_id
            user = User(id=uid, is_bot=uid == bot.id, first_name=f"U{uid}")
            if uid == bot.id or admins.get(uid) == "admin":
                return ChatMemberAdministrator.model_construct(
                    status="administrator", user=user, can_restrict_members=True, can_delete_messages=True,
                    can_pin_messages=True, can_change_info=True)
            if admins.get(uid) == "creator":
                return ChatMemberOwner.model_construct(status="creator", user=user)
            return ChatMemberMember.model_construct(status="member", user=user)
        return await original(bot, method, timeout)

    h.session.make_request = make_request


def gmsg(uid, text=None, reply_to=None, **kw):
    user = User(id=uid, is_bot=False, first_name=f"U{uid}", username=f"user{uid}")
    return Message(message_id=next(_ids), date=datetime.now(), chat=Chat(id=GROUP, type="supergroup", title="Test Group"),
                   from_user=user, text=text, reply_to_message=reply_to, **kw)


async def feed(h, msg):
    return await h.dp.feed_update(h.bot, Update(update_id=next(_ids), message=msg))


async def say(h, uid, text, reply_to=None, **kw):
    m = gmsg(uid, text, reply_to, **kw)
    await feed(h, m)
    return m


def calls(h, name):
    return [d for n, d in h.session.calls if n == name]


def sent_texts(h):
    return [d.get("text", "") for n, d in h.session.calls if n == "SendMessage"]


async def setup_group(h):
    install_admins(h, {ADMIN: "admin", OWNER: "creator"})
    added = gmsg(OWNER, new_chat_members=[User(id=h.bot.id, is_bot=True, first_name="bot")])
    await feed(h, added)
    h.session.calls.clear()


async def test_bot_added_by_owner_registers_group(h):
    install_admins(h, {})
    await feed(h, gmsg(OWNER, new_chat_members=[User(id=h.bot.id, is_bot=True, first_name="bot")]))
    assert await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=?", (GROUP,))
    assert any("مدیریت" in t for t in sent_texts(h))
    assert not calls(h, "LeaveChat")


async def test_bot_added_by_stranger_leaves(h):
    install_admins(h, {})
    await feed(h, gmsg(STRANGER, new_chat_members=[User(id=h.bot.id, is_bot=True, first_name="bot")]))
    assert calls(h, "LeaveChat")
    assert not await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=?", (GROUP,))


async def test_unknown_group_is_ignored_until_a_bot_admin_uses_a_command(h):
    install_admins(h, {STRANGER: "creator"})
    await say(h, STRANGER, "/help")
    assert not sent_texts(h)
    await say(h, OWNER, "/help")
    assert any("راهنمای مدیریت گروه" in t for t in sent_texts(h))
    assert await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=?", (GROUP,))


async def test_group_messages_never_reach_the_private_menu(h):
    await setup_group(h)
    await say(h, MEMBER, "/start")
    await say(h, MEMBER, "hello")
    texts = sent_texts(h)
    assert all("منوی اصلی" not in t for t in texts)
    assert not await h.ctx.db.scalar("SELECT 1 FROM users WHERE id=?", (MEMBER,))


async def test_ban_needs_a_group_admin(h):
    await setup_group(h)
    target = await say(h, STRANGER, "spam")
    await say(h, MEMBER, "/ban", reply_to=target)
    assert not calls(h, "BanChatMember")
    assert any("فقط برای مدیران" in t for t in sent_texts(h))
    await say(h, ADMIN, "/ban تبلیغ", reply_to=target)
    ban = calls(h, "BanChatMember")[-1]
    assert ban["user_id"] == STRANGER and ban["chat_id"] == GROUP
    assert any("مسدود شد" in t and "تبلیغ" in t for t in sent_texts(h))


async def test_admins_cannot_be_banned(h):
    await setup_group(h)
    target = await say(h, ADMIN, "hi")
    await say(h, OWNER, "!ban", reply_to=target)
    assert not calls(h, "BanChatMember")
    assert any("مدیر گروه است" in t for t in sent_texts(h))


async def test_tmute_by_username(h):
    await setup_group(h)
    await say(h, MEMBER, "hello")                    # the bot learns @user4004
    await say(h, ADMIN, "/tmute @user4004 2h flood")
    r = calls(h, "RestrictChatMember")[-1]
    assert r["user_id"] == MEMBER and r["permissions"]["can_send_messages"] is False
    assert r["until_date"] is not None
    assert any("2 ساعت" in t for t in sent_texts(h))
    await say(h, ADMIN, "/unmute @user4004")
    assert calls(h, "RestrictChatMember")[-1]["permissions"]["can_send_messages"] is True


async def test_tmute_without_duration_asks_for_it(h):
    await setup_group(h)
    target = await say(h, MEMBER, "x")
    await say(h, ADMIN, "/tmute", reply_to=target)
    assert not calls(h, "RestrictChatMember")
    assert any("مدت را بنویسید" in t for t in sent_texts(h))


async def test_warnings_reach_the_limit_and_ban(h):
    await setup_group(h)
    target = await say(h, MEMBER, "x")
    await say(h, ADMIN, "/setwarnlimit 2")
    await say(h, ADMIN, "/warn bad", reply_to=target)
    assert any("(1/2)" in t for t in sent_texts(h))
    assert not calls(h, "BanChatMember")
    await say(h, ADMIN, "/warn again", reply_to=target)
    assert calls(h, "BanChatMember")[-1]["user_id"] == MEMBER
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_warns WHERE user_id=?", (MEMBER,)) == 0


async def test_warn_button_removes_the_warning_admins_only(h):
    await setup_group(h)
    target = await say(h, MEMBER, "x")
    await say(h, ADMIN, "/warn", reply_to=target)
    wid = await h.ctx.db.scalar("SELECT id FROM group_warns")
    base = Message(message_id=9, date=datetime.now(), chat=Chat(id=GROUP, type="supergroup"),
                   from_user=User(id=h.bot.id, is_bot=True, first_name="bot"), text="⚠️ warn")
    for uid in (MEMBER, ADMIN):
        cb = CallbackQuery(id=str(next(_ids)), from_user=User(id=uid, is_bot=False, first_name="u"),
                           chat_instance="c", message=base, data=f"gw:rm:{wid}")
        await h.dp.feed_update(h.bot, Update(update_id=next(_ids), callback_query=cb))
        if uid == MEMBER:
            assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_warns") == 1
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_warns") == 0


async def test_locks_delete_member_messages_but_not_admin_ones(h):
    await setup_group(h)
    await say(h, ADMIN, "/lock link sticker")
    m1 = await say(h, MEMBER, "see https://spam.example")
    m2 = await say(h, ADMIN, "official https://site.example")
    m3 = await say(h, MEMBER, "a normal message")
    deleted = [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert m1.message_id in deleted
    assert m2.message_id not in deleted and m3.message_id not in deleted
    await say(h, ADMIN, "/unlock link")
    m4 = await say(h, MEMBER, "https://ok.example")
    assert m4.message_id not in [d["message_id"] for d in calls(h, "DeleteMessage")]


async def test_notes_and_filters(h):
    await setup_group(h)
    await say(h, ADMIN, "/save rules_link Read the <rules>")
    await say(h, MEMBER, "#rules_link")
    assert sent_texts(h)[-1] == "Read the &lt;rules&gt;"
    await say(h, ADMIN, '/filter "working hours" 9 to 5, {first}!')
    await say(h, MEMBER, "what are the Working Hours?")
    assert sent_texts(h)[-1] == f"9 to 5, U{MEMBER}!"
    n = len(sent_texts(h))
    await say(h, MEMBER, "workinghours")
    assert len(sent_texts(h)) == n                # whole words only
    await say(h, MEMBER, "/filters")
    assert "working hours" in sent_texts(h)[-1]
    await say(h, ADMIN, '/stop "working hours"')
    await say(h, MEMBER, "working hours")
    assert sent_texts(h)[-1].startswith("✅ فیلتر")


async def test_members_cannot_save_notes(h):
    await setup_group(h)
    await say(h, MEMBER, "/save x y")
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM group_notes")


async def test_welcome_and_clean_welcome(h):
    await setup_group(h)
    await say(h, ADMIN, "/setwelcome Hi {first}, welcome to {chatname}")
    joiner = User(id=6006, is_bot=False, first_name="Neo")
    await feed(h, gmsg(6006, new_chat_members=[joiner]))
    assert "Hi Neo, welcome to Test Group" in sent_texts(h)[-1]
    first_id = await h.ctx.db.scalar("SELECT conf FROM groups")
    await feed(h, gmsg(6007, new_chat_members=[User(id=6007, is_bot=False, first_name="Trinity")]))
    assert calls(h, "DeleteMessage"), "the previous welcome is removed"
    assert first_id


async def test_captcha_restricts_and_releases(h):
    await setup_group(h)
    await say(h, ADMIN, "/captcha on")
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="Neo")]))
    r = calls(h, "RestrictChatMember")[-1]
    assert r["user_id"] == 6006 and r["permissions"]["can_send_messages"] is False
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha") == 1
    base = Message(message_id=9, date=datetime.now(), chat=Chat(id=GROUP, type="supergroup"),
                   from_user=User(id=h.bot.id, is_bot=True, first_name="bot"), text="welcome")
    for uid in (MEMBER, 6006):
        cb = CallbackQuery(id=str(next(_ids)), from_user=User(id=uid, is_bot=False, first_name="u"),
                           chat_instance="c", message=base, data="gcap:6006")
        await h.dp.feed_update(h.bot, Update(update_id=next(_ids), callback_query=cb))
        if uid == MEMBER:
            assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha") == 1
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha") == 0
    assert calls(h, "RestrictChatMember")[-1]["permissions"]["can_send_messages"] is True


async def test_captcha_timeout_kicks(h):
    from mcmanagerbot.group.greet import expire_captchas
    await setup_group(h)
    await say(h, ADMIN, "/captcha on")
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="Neo")]))
    await expire_captchas(h.bot, h.ctx, int(time.time()) + 10_000)
    assert calls(h, "BanChatMember")[-1]["user_id"] == 6006
    assert calls(h, "UnbanChatMember")[-1]["user_id"] == 6006
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha") == 0


async def test_flood_mutes(h):
    await setup_group(h)
    await say(h, ADMIN, "/setflood 3")
    for _ in range(4):
        await say(h, MEMBER, "spam")
    r = calls(h, "RestrictChatMember")[-1]
    assert r["user_id"] == MEMBER and r["permissions"]["can_send_messages"] is False


async def test_blocklist_deletes_and_warns(h):
    await setup_group(h)
    await say(h, ADMIN, "/addblocklist casino، بت")
    await say(h, ADMIN, "/blocklistmode warn")
    m = await say(h, MEMBER, "best CASINO here")
    assert m.message_id in [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_warns WHERE user_id=?", (MEMBER,)) == 1
    ok = await say(h, MEMBER, "casinos are a word that is not blocked")
    assert ok.message_id not in [d["message_id"] for d in calls(h, "DeleteMessage")]


async def test_purge_deletes_the_range(h):
    await setup_group(h)
    first = await say(h, MEMBER, "a")
    await say(h, MEMBER, "b")
    cmd = await say(h, ADMIN, "/purge", reply_to=first)
    ids = [i for d in calls(h, "DeleteMessages") for i in d["message_ids"]]
    assert ids == list(range(first.message_id, cmd.message_id + 1))


async def test_text_mention_target(h):
    await setup_group(h)
    text = "/ban Neo"
    ent = MessageEntity(type="text_mention", offset=5, length=3, user=User(id=6006, is_bot=False, first_name="Neo"))
    await say(h, ADMIN, text, entities=[ent])
    assert calls(h, "BanChatMember")[-1]["user_id"] == 6006


async def test_settings_summary_and_rules(h):
    await setup_group(h)
    await say(h, ADMIN, "/setrules 1. be nice")
    await say(h, MEMBER, "/rules")
    assert "be nice" in sent_texts(h)[-1]
    await say(h, ADMIN, "/settings")
    assert "تنظیمات Test Group" in sent_texts(h)[-1]


async def test_group_moves_when_upgraded_to_supergroup(h):
    await setup_group(h)
    await say(h, ADMIN, "/save a b")
    await feed(h, gmsg(ADMIN, migrate_to_chat_id=-100888))
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_notes WHERE chat_id=-100888") == 1
    assert await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=-100888")
