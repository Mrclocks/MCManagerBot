"""Group management (Rose-like): moderation, warnings, welcome + captcha, locks, quick replies, flood, blocklist, the
panel (👥 گروه) and simple / rich / ephemeral messages."""
from __future__ import annotations

import itertools
import re
import time
from datetime import datetime

import pytest
from aiogram.types import (CallbackQuery, Chat, ChatMemberAdministrator, ChatMemberMember, ChatMemberOwner, Message,
                           MessageEntity, Update, User)

from mcmanagerbot.group import common
from mcmanagerbot.group.protect import _flood

from conftest import OWNER, USER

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
            user = User(id=uid, is_bot=uid == bot.id, first_name=f"U{uid}",
                        username=getattr(h.session, "usernames", {}).get(uid, f"user{uid}"))
            if uid == bot.id or admins.get(uid) == "admin":
                return ChatMemberAdministrator.model_construct(
                    status="administrator", user=user, can_restrict_members=True, can_delete_messages=True,
                    can_pin_messages=True, can_change_info=True)
            if admins.get(uid) == "creator":
                return ChatMemberOwner.model_construct(status="creator", user=user)
            return ChatMemberMember.model_construct(status="member", user=user)
        if type(method).__name__ == "GetChatAdministrators" and method.chat_id == GROUP:
            h.session.calls.append(("GetChatAdministrators", {}))
            return [ChatMemberOwner.model_construct(status="creator", user=User(id=u, is_bot=False, first_name=f"U{u}"))
                    if r == "creator" else ChatMemberAdministrator.model_construct(
                        status="administrator", user=User(id=u, is_bot=False, first_name=f"U{u}"))
                    for u, r in admins.items()]
        if type(method).__name__ == "SendRichMessage":
            data = method.model_dump(exclude_none=True)
            h.session.calls.append(("SendRichMessage", data))
            if getattr(h.session, "reject_rich", False):
                from aiogram.exceptions import TelegramBadRequest
                raise TelegramBadRequest(method, "Bad Request: RICH_MESSAGE_INVALID")
            return Message(message_id=next(_ids), date=datetime.now(), chat=Chat(id=data["chat_id"], type="supergroup"))
        if type(method).__name__ == "SendMessage" and method.ephemeral_message_parameters and \
                getattr(h.session, "reject_ephemeral", False):
            from aiogram.exceptions import TelegramBadRequest
            h.session.calls.append(("SendMessage(rejected)", method.model_dump(exclude_none=True)))
            raise TelegramBadRequest(method, "Bad Request: EPHEMERAL_NOT_ALLOWED")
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


def public(h):
    """Texts everyone in the group sees (not ephemeral)."""
    return [d.get("text", "") for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == GROUP
            and not d.get("ephemeral_message_parameters")]


def private_to(h, uid):
    """Ephemeral texts only `uid` sees."""
    return [d.get("text", "") for n, d in h.session.calls if n == "SendMessage"
            and (d.get("ephemeral_message_parameters") or {}).get("receiver_user_id") == uid]


def last_markup(h):
    for n, d in reversed(h.session.calls):
        if n in ("SendMessage", "SendPhoto") and d.get("reply_markup"):
            return [b for row in d["reply_markup"]["inline_keyboard"] for b in row]
    return []


@pytest.fixture(autouse=True)
def _fresh_memory():
    """Cooldowns, flood counters and the admin cache live in memory; every test starts clean."""
    from mcmanagerbot.group import greet, protect, replies
    replies._last.clear()
    greet._recent.clear()
    from mcmanagerbot.group import misc
    misc._reported.clear()
    protect._flood.clear()
    protect._notices.clear()
    protect._linked.clear()
    from mcmanagerbot.services import bans
    bans.forget()
    yield


async def setup_group(h):
    install_admins(h, {ADMIN: "admin", OWNER: "creator"})
    added = gmsg(OWNER, new_chat_members=[User(id=h.bot.id, is_bot=True, first_name="bot")])
    await feed(h, added)
    h.session.calls.clear()


async def press_group(h, uid, data):
    base = Message(message_id=9, date=datetime.now(), chat=Chat(id=GROUP, type="supergroup"),
                   from_user=User(id=h.bot.id, is_bot=True, first_name="bot"), text="x")
    cb = CallbackQuery(id=str(next(_ids)), from_user=User(id=uid, is_bot=False, first_name="u"),
                       chat_instance="c", message=base, data=data)
    return await h.dp.feed_update(h.bot, Update(update_id=next(_ids), callback_query=cb))


# ---- joining a group -------------------------------------------------------------------------------------------
async def test_bot_added_by_owner_registers_group_with_default_blocklist(h):
    install_admins(h, {})
    await feed(h, gmsg(OWNER, new_chat_members=[User(id=h.bot.id, is_bot=True, first_name="bot")]))
    assert await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=? AND active=1", (GROUP,))
    assert any("مدیریت این گروه با من است" in t for t in sent_texts(h))
    assert not calls(h, "LeaveChat")
    words = {r["word"] for r in await h.ctx.db.fetchall("SELECT word FROM group_blocklist WHERE chat_id=?", (GROUP,))}
    assert {"کیر", "کس کش", "مادرجنده"} <= words and not {"مادر", "تبلیغ"} & words and len(words) == 14


async def test_bot_added_by_stranger_leaves(h):
    install_admins(h, {})
    await feed(h, gmsg(STRANGER, new_chat_members=[User(id=h.bot.id, is_bot=True, first_name="bot")]))
    assert calls(h, "LeaveChat")
    assert not await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=?", (GROUP,))


async def test_removed_bot_keeps_the_settings_for_when_it_comes_back(h):
    await setup_group(h)
    await say(h, ADMIN, "/setwarnlimit 7")
    await feed(h, gmsg(OWNER, left_chat_member=User(id=h.bot.id, is_bot=True, first_name="bot")))
    h.session.calls.clear()
    await say(h, MEMBER, "#باگ")
    assert not sent_texts(h), "an inactive group is not served"
    await feed(h, gmsg(OWNER, new_chat_members=[User(id=h.bot.id, is_bot=True, first_name="bot")]))
    assert await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=? AND active=1", (GROUP,))
    from mcmanagerbot.group.common import groups
    assert await groups(h.ctx).get(GROUP, "warn_limit") == 7


async def test_unknown_group_is_ignored_until_a_bot_admin_uses_a_command(h):
    install_admins(h, {STRANGER: "creator"})
    await say(h, STRANGER, "/help")
    assert not sent_texts(h)
    await say(h, OWNER, "/help")
    assert any("دستورها با" in t for t in sent_texts(h))
    assert await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=?", (GROUP,))


async def test_group_messages_never_reach_the_private_menu(h):
    await setup_group(h)
    await say(h, MEMBER, "/start")
    await say(h, MEMBER, "hello")
    assert all("منوی اصلی" not in t for t in sent_texts(h))
    assert not await h.ctx.db.scalar("SELECT 1 FROM users WHERE id=?", (MEMBER,))


# ---- moderation, messages only the sender sees ------------------------------------------------------------------
async def test_ban_needs_a_group_admin_and_the_refusal_is_private(h):
    await setup_group(h)
    target = await say(h, STRANGER, "spam")
    await say(h, MEMBER, "/ban", reply_to=target)
    assert not calls(h, "BanChatMember")
    assert any("فقط برای <b>مدیران گروه</b>" in t for t in private_to(h, MEMBER))
    assert not public(h)
    await say(h, ADMIN, "/ban spam bot", reply_to=target)
    ban = calls(h, "BanChatMember")[-1]
    assert ban["user_id"] == STRANGER and ban["chat_id"] == GROUP
    text = public(h)[-1]
    assert "مسدود" in text and "📝 دلیل: spam bot" in text and f"👮 توسط: @user{ADMIN}" in text
    assert "⏳ مدت" not in text, "the duration line is left out for a permanent ban"


async def test_private_notice_falls_back_to_a_message_that_disappears(h):
    await setup_group(h)
    h.session.reject_ephemeral = True
    await say(h, MEMBER, "/ban")
    assert any(n == "SendMessage(rejected)" for n, _ in h.session.calls)
    assert any("مدیران گروه" in t for t in public(h))
    row = await h.ctx.db.fetchone("SELECT kind, delete_after FROM tracked WHERE chat_id=? ORDER BY rowid DESC LIMIT 1",
                                  (GROUP,))
    assert row["kind"] == "notice" and row["delete_after"]


async def test_private_notices_can_be_switched_off(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await groups(h.ctx).set(GROUP, private_notices=False)
    await say(h, MEMBER, "/ban")
    assert not private_to(h, MEMBER) and any("مدیران گروه" in t for t in public(h))


async def test_admins_cannot_be_banned(h):
    await setup_group(h)
    target = await say(h, ADMIN, "hi")
    await say(h, OWNER, "!ban", reply_to=target)
    assert not calls(h, "BanChatMember")
    assert any("مدیر گروه است" in t for t in private_to(h, OWNER))


async def test_tmute_by_username(h):
    await setup_group(h)
    await say(h, MEMBER, "hello")                    # the bot learns @user4004
    await say(h, ADMIN, "/tmute @user4004 2h flood")
    r = calls(h, "RestrictChatMember")[-1]
    assert r["user_id"] == MEMBER and r["permissions"]["can_send_messages"] is False
    assert r["until_date"] is not None
    assert any("⏳ مدت: 2 ساعت" in t for t in public(h))
    await say(h, ADMIN, "/unmute @user4004")
    assert calls(h, "RestrictChatMember")[-1]["permissions"]["can_send_messages"] is True


async def test_tmute_without_duration_asks_for_it(h):
    await setup_group(h)
    target = await say(h, MEMBER, "x")
    await say(h, ADMIN, "/tmute", reply_to=target)
    assert not calls(h, "RestrictChatMember")
    assert any("مدت را بنویسید" in t for t in private_to(h, ADMIN))


async def test_four_warnings_ban_by_default(h):
    await setup_group(h)
    target = await say(h, MEMBER, "x")
    for i in range(1, 4):
        await say(h, ADMIN, "/warn", reply_to=target)
        assert f"({i} از 4)" in public(h)[-1]
        assert "دلیل" not in public(h)[-1]
        assert last_markup(h)[0]["text"] == "❌ حذف اخطار" and last_markup(h)[0]["style"] == "danger"
    assert not calls(h, "BanChatMember")
    await say(h, ADMIN, "/warn again", reply_to=target)
    assert calls(h, "BanChatMember")[-1]["user_id"] == MEMBER
    assert "سقف <b>4 اخطار</b>" in public(h)[-1] and "از گروه مسدود شد" in public(h)[-1]
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_warns WHERE user_id=?", (MEMBER,)) == 0


async def test_warn_texts_and_button_are_editable(h):
    await setup_group(h)
    await h.ctx.texts.set("g_warn", '<tg-emoji emoji-id="5">⚡️</tg-emoji> {user} — {count}/{limit}\n🧾 {reason}')
    await h.ctx.buttons.set_label("g_unwarn", "بخشش")
    target = await say(h, MEMBER, "x")
    await say(h, ADMIN, "/warn", reply_to=target)
    assert public(h)[-1].startswith('\u200f<tg-emoji emoji-id="5">⚡️</tg-emoji> @user4004 — 1/4'), \
        "a line starting with a Latin name gets a right-to-left mark"
    assert "🧾" not in public(h)[-1]
    assert last_markup(h)[0]["text"] == "بخشش"


async def test_warn_button_removes_the_warning_admins_only(h):
    await setup_group(h)
    target = await say(h, MEMBER, "x")
    await say(h, ADMIN, "/warn", reply_to=target)
    wid = await h.ctx.db.scalar("SELECT id FROM group_warns")
    await press_group(h, MEMBER, f"gw:rm:{wid}")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_warns") == 1
    await press_group(h, ADMIN, f"gw:rm:{wid}")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_warns") == 0


# ---- protection ---------------------------------------------------------------------------------------------------
async def test_locks_delete_member_messages_but_not_admin_ones(h):
    await setup_group(h)
    await say(h, ADMIN, "/lock link sticker")
    m1 = await say(h, MEMBER, "see https://spam.example")
    m2 = await say(h, ADMIN, "official https://site.example")
    m3 = await say(h, MEMBER, "a normal message")
    deleted = [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert m1.message_id in deleted
    assert m2.message_id not in deleted and m3.message_id not in deleted


async def test_default_blocklist_deletes_tells_by_username_and_warns_the_third_time(h):
    await setup_group(h)
    hits = [await say(h, MEMBER, "اینجا حرومی نکن"), await say(h, MEMBER, "ای كس‌كش")]
    ok = [await say(h, MEMBER, "مادرم سلام رساند"), await say(h, MEMBER, "کونکشی"), await say(h, ADMIN, "حرومی مجاز")]
    deleted = [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert all(m.message_id in deleted for m in hits)
    assert all(m.message_id not in deleted for m in ok)
    notices = public(h)
    assert len(notices) == 2 and all("@user4004" in t and "کلمه‌ی ممنوع" in t for t in notices)
    assert "دفعه‌ی 1 از 3" in notices[0] and "دفعه‌ی 2 از 3" in notices[1] and "اخطار" in notices[1]
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM group_warns")
    # the previous notice of the same person is replaced, not stacked
    first_notice = [d for n, d in h.session.calls if n == "SendMessage"][0]
    assert len(calls(h, "DeleteMessage")) == 3          # 2 messages + the first notice
    await say(h, MEMBER, "حرومی")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_warns WHERE user_id=?", (MEMBER,)) == 1
    assert "اخطار" in public(h)[-1] and "3 بار" in public(h)[-1]
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM group_strikes"), "the count starts again"
    assert first_notice


async def test_blocklist_strikes_expire_after_a_day(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    g = groups(h.ctx)
    assert await g.strike(GROUP, MEMBER, now=1000) == 1
    assert await g.strike(GROUP, MEMBER, now=2000) == 2
    assert await g.strike(GROUP, MEMBER, now=2000 + 86400) == 1


async def test_blocklist_only_delete_and_mute_modes(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await say(h, ADMIN, "/blocklistmode delete")
    await say(h, MEMBER, "حرومی")
    assert "دفعه" not in public(h)[-1] and "کلمه‌ی ممنوع" in public(h)[-1]
    await groups(h.ctx).set(GROUP, bl_notice=False)
    n = len(public(h))
    await say(h, MEMBER, "حرومی")
    assert len(public(h)) == n, "no notice when it is switched off"
    await say(h, ADMIN, "/blocklistmode mute 2 1h")
    conf = await groups(h.ctx).conf(GROUP)
    assert (conf["blocklist_mode"], conf["bl_strikes"], conf["bl_time"]) == ("mute", 2, 3600)
    await say(h, MEMBER, "حرومی")
    assert not calls(h, "RestrictChatMember")
    await say(h, MEMBER, "حرومی")
    r = calls(h, "RestrictChatMember")[-1]
    assert r["user_id"] == MEMBER and r["permissions"]["can_send_messages"] is False and r.get("until_date")
    assert "بی‌صدا" in public(h)[-1] and "@user4004" in public(h)[-1]


async def test_blocklist_can_warn(h):
    await setup_group(h)
    await say(h, ADMIN, "/addblocklist casino")
    await say(h, ADMIN, "/blocklistmode warn 1")
    m = await say(h, MEMBER, "best CASINO here")
    assert m.message_id in [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_warns WHERE user_id=?", (MEMBER,)) == 1


async def test_flood_mutes_for_the_configured_time(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await groups(h.ctx).set(GROUP, flood_limit=3, flood_time=600)
    for _ in range(4):
        await say(h, MEMBER, "spam")
    r = calls(h, "RestrictChatMember")[-1]
    assert r["user_id"] == MEMBER and r["permissions"]["can_send_messages"] is False
    assert "10 دقیقه" in public(h)[-1]


# ---- welcome / captcha (both off by default) ----------------------------------------------------------------------
async def test_welcome_and_captcha_are_off_by_default(h):
    await setup_group(h)
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="Neo")]))
    assert not sent_texts(h) and not calls(h, "RestrictChatMember")


async def test_welcome_simple_and_rich(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await say(h, ADMIN, "/setwelcome Hi {first}, welcome to {chatname}")
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="Neo")]))
    assert "Hi Neo, welcome to Test Group" in public(h)[-1]
    await groups(h.ctx).set(GROUP, welcome_rich=True)
    await feed(h, gmsg(6007, new_chat_members=[User(id=6007, is_bot=False, first_name="Trinity")]))
    rich = calls(h, "SendRichMessage")[-1]
    assert rich["rich_message"]["blocks"][0]["text"] == "\u200fHi Trinity, welcome to Test Group"
    assert calls(h, "DeleteMessage"), "the previous welcome is removed"


async def test_captcha_restricts_and_releases(h):
    await setup_group(h)
    await say(h, ADMIN, "/captcha on")
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="Neo")]))
    r = calls(h, "RestrictChatMember")[-1]
    assert r["user_id"] == 6006 and r["permissions"]["can_send_messages"] is False
    answer = await h.ctx.db.scalar("SELECT answer FROM group_captcha")
    choices = [b["callback_data"] for b in last_markup(h)]
    assert len(choices) == 4 and f"gcap:6006:{answer}" in choices          # a sum to solve, not a single button
    await press_group(h, MEMBER, f"gcap:6006:{answer}")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha") == 1
    await press_group(h, 6006, f"gcap:6006:{answer}")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha") == 0
    assert calls(h, "RestrictChatMember")[-1]["permissions"]["can_send_messages"] is True


async def test_a_wrong_captcha_answer_removes_the_newcomer(h):
    await setup_group(h)
    await say(h, ADMIN, "/captcha on")
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="Neo")]))
    answer = await h.ctx.db.scalar("SELECT answer FROM group_captcha")
    wrong = next(b["callback_data"] for b in last_markup(h) if b["callback_data"] != f"gcap:6006:{answer}")
    await press_group(h, 6006, wrong)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha") == 0
    assert calls(h, "BanChatMember")[-1]["user_id"] == 6006 and calls(h, "UnbanChatMember")[-1]["user_id"] == 6006
    assert calls(h, "RestrictChatMember")[-1]["permissions"]["can_send_messages"] is False   # never released


async def test_captcha_timeout_kicks(h):
    from mcmanagerbot.group.greet import expire_captchas
    await setup_group(h)
    await say(h, ADMIN, "/captcha on")
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="Neo")]))
    await expire_captchas(h.bot, h.ctx, int(time.time()) + 10_000)
    assert calls(h, "BanChatMember")[-1]["user_id"] == 6006
    assert calls(h, "UnbanChatMember")[-1]["user_id"] == 6006


# ---- quick replies -------------------------------------------------------------------------------------------------
async def test_default_quick_replies(h):
    await setup_group(h)
    expected = {"#باگ": ("danger", "start=bug"), "#درخواست": ("success", "start=feature"),
                "#شخصی": ("primary", "start=pm"), "#قوانین": ("danger", "https://t.me/MrClock_Chat/150")}
    for trigger, (style, url) in expected.items():
        m = await say(h, MEMBER, trigger)
        d = calls(h, "SendMessage")[-1]
        btn = d["reply_markup"]["inline_keyboard"][0][0]
        assert btn["style"] == style and url in btn["url"], trigger
        assert d["reply_parameters"]["message_id"] == m.message_id
    assert "گزارش باگ" in sent_texts(h)[0]


async def test_quick_reply_matching_and_cooldown(h):
    await setup_group(h)
    n = len(sent_texts(h))
    await say(h, MEMBER, "#باگها")                     # another word
    await say(h, MEMBER, "سلام #باگ")                  # not at the start
    assert len(sent_texts(h)) == n
    await say(h, MEMBER, "#باگ لطفا کمک")
    assert len(sent_texts(h)) == n + 1
    await say(h, MEMBER, "#باگ")                        # 30 s cooldown
    assert len(sent_texts(h)) == n + 1


async def test_quick_reply_answers_the_replied_message(h):
    await setup_group(h)
    question = await say(h, MEMBER, "ربات کار نمی‌کنه")
    await say(h, ADMIN, "#باگ", reply_to=question)
    assert calls(h, "SendMessage")[-1]["reply_parameters"]["message_id"] == question.message_id


async def test_rich_quick_reply_and_fallback(h):
    await setup_group(h)
    rid = await h.ctx.db.scalar("SELECT id FROM group_replies WHERE triggers='#باگ'")
    await h.ctx.db.execute("UPDATE group_replies SET rich=1, title='🐞 گزارش', footer='MrClock', cooldown=0 WHERE id=?",
                           (rid,))
    await say(h, MEMBER, "#باگ")
    sent = calls(h, "SendRichMessage")[-1]
    blocks = sent["rich_message"]["blocks"]
    assert [b["type"] for b in blocks] == ["heading", "paragraph", "buttons", "footer"] and not sent.get("reply_markup")
    button = blocks[2]["buttons"][0]
    assert button["style"] == "danger" and "start=bug" in button["url"] and blocks[2]["align"] == "center"
    await h.ctx.db.execute("UPDATE group_replies SET align='none' WHERE id=?", (rid,))
    common.groups(h.ctx).changed()
    await say(h, MEMBER, "#باگ")
    blocks = calls(h, "SendRichMessage")[-1]["rich_message"]["blocks"]
    assert blocks[2]["type"] == "buttons" and "align" not in blocks[2], "experimental: a row without an alignment"
    h.session.reject_rich = True
    await say(h, MEMBER, "#باگ")
    d = calls(h, "SendMessage")[-1]
    assert d["text"].startswith("<b>🐞 گزارش</b>") and d["reply_markup"]["inline_keyboard"][0][0]["style"] == "danger"
    await h.ctx.settings.set("group_rich", False)
    n = len(calls(h, "SendRichMessage"))
    await say(h, MEMBER, "#باگ")
    assert len(calls(h, "SendRichMessage")) == n, "the main switch turns every rich message into a simple one"


async def test_popup_button(h):
    from mcmanagerbot.group.render import Btn
    import json
    await setup_group(h)
    rid = await h.ctx.db.scalar("SELECT id FROM group_replies WHERE triggers='#شخصی'")
    await h.ctx.db.execute("UPDATE group_replies SET buttons=? WHERE id=?",
                           (json.dumps([Btn("راهنما", kind="popup", value="فقط در پیوی").dump()]), rid))
    await press_group(h, MEMBER, f"gq:p:{rid}:0")
    ans = calls(h, "AnswerCallbackQuery")[-1]
    assert ans["text"] == "فقط در پیوی" and ans["show_alert"] is True


async def test_save_and_filter_create_quick_replies(h):
    await setup_group(h)
    await say(h, ADMIN, "/save rules_link Read the <rules>")
    await say(h, MEMBER, "#rules_link")
    assert sent_texts(h)[-1] == "Read the &lt;rules&gt;"
    await say(h, ADMIN, '/filter "working hours" 9 to 5, {first}!')
    await say(h, MEMBER, "what are the Working Hours?")
    assert sent_texts(h)[-1] == f"9 to 5, U{MEMBER}!"
    await say(h, MEMBER, "/save x y")
    assert not await h.ctx.db.scalar("SELECT 1 FROM group_replies WHERE triggers='#x'")
    await say(h, ADMIN, '/stop "working hours"')
    assert not await h.ctx.db.scalar("SELECT 1 FROM group_replies WHERE triggers='working hours'")


# ---- the rest ------------------------------------------------------------------------------------------------------
async def test_purge_deletes_the_range(h):
    await setup_group(h)
    first = await say(h, MEMBER, "a")
    await say(h, MEMBER, "b")
    cmd = await say(h, ADMIN, "/purge", reply_to=first)
    ids = [i for d in calls(h, "DeleteMessages") for i in d["message_ids"]]
    assert ids == list(range(first.message_id, cmd.message_id + 1))


async def test_text_mention_target(h):
    await setup_group(h)
    ent = MessageEntity(type="text_mention", offset=5, length=3, user=User(id=6006, is_bot=False, first_name="Neo"))
    await say(h, ADMIN, "/ban Neo", entities=[ent])
    assert calls(h, "BanChatMember")[-1]["user_id"] == 6006


async def test_rules_simple_and_rich(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await say(h, MEMBER, "/rules")
    assert any("قانونی" in t for t in private_to(h, MEMBER))
    await say(h, ADMIN, "/setrules 1. be nice")
    await say(h, MEMBER, "/rules")
    assert "قوانین Test Group" in public(h)[-1] and "be nice" in public(h)[-1]
    await groups(h.ctx).set(GROUP, rules_rich=True)
    await say(h, MEMBER, "/rules")
    blocks = calls(h, "SendRichMessage")[-1]["rich_message"]["blocks"]
    assert blocks[0]["type"] == "heading"


async def test_group_moves_when_upgraded_to_supergroup(h):
    await setup_group(h)
    await say(h, ADMIN, "/save a b")
    await feed(h, gmsg(ADMIN, migrate_to_chat_id=-100888))
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_replies WHERE chat_id=-100888") == 1
    assert await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=-100888")


async def test_admin_in_group_gives_bot_admins_a_settings_link(h):
    await setup_group(h)
    await say(h, OWNER, "/admin")
    btn = last_markup(h)[0]
    assert btn["url"] == f"https://t.me/testbot?start=gs{GROUP}"
    await say(h, ADMIN, "/admin")                     # a group admin who is not a bot admin gets the summary
    assert "تنظیمات Test Group" in public(h)[-1]


async def test_old_notes_and_filters_become_quick_replies(tmp_path):
    from mcmanagerbot import migrations
    from mcmanagerbot.db import Database
    db = Database(tmp_path / "m.db")
    saved = migrations.MIGRATIONS
    try:
        migrations_10 = saved[:10]
        import mcmanagerbot.db as dbmod
        dbmod.MIGRATIONS = migrations_10
        await db.connect()
        await db.execute("INSERT INTO groups(chat_id, title, added_at) VALUES(-5, 'g', 0)")
        await db.execute("INSERT INTO group_notes(chat_id, name, html) VALUES(-5, 'link', 'L')")
        await db.execute("INSERT INTO group_filters(chat_id, keyword, html) VALUES(-5, 'hi', 'H')")
        dbmod.MIGRATIONS = saved
        await db.migrate()
        rows = await db.fetchall("SELECT triggers, match, html FROM group_replies WHERE chat_id=-5 ORDER BY id")
        assert [tuple(r) for r in rows] == [("#link", "start", "L"), ("hi", "contains", "H")]
        assert await db.scalar("SELECT COUNT(*) FROM group_blocklist WHERE chat_id=-5") == 15
        assert await db.scalar("SELECT COUNT(*) FROM group_replies WHERE chat_id IS NULL") == 4
    finally:
        import mcmanagerbot.db as dbmod
        dbmod.MIGRATIONS = saved
        await db.close()


# ---- the panel (👥 گروه) -------------------------------------------------------------------------------------------
def panel_buttons(h):
    return [b for row in h.screen()[1] for b in row]


async def test_settings_home_has_the_group_button_for_admins_only(h):
    await h.press("adm:set", uid=OWNER)
    assert any(cb == "adm:gr" for _, cb, _ in panel_buttons(h))
    await h.press("adm:gr", uid=USER)
    assert "گروه‌های من" not in (h.screen()[0] or "")


async def test_panel_lists_groups_and_every_button_works(h):
    from helpers import crawl
    import re
    await setup_group(h)
    await h.press("adm:gr", uid=OWNER)
    assert any(cb == f"adm:g:{GROUP}" for _, cb, _ in panel_buttons(h))
    skip = re.compile(r":delok$|:resetok$|:pv$")
    seen = await crawl(h, OWNER, [f"adm:g:{GROUP}", "adm:gq:0"], skip, limit=400)
    for prefix in (f"adm:gs:{GROUP}:warn_limit", f"adm:gl:{GROUP}", f"adm:ge:{GROUP}:welcome", f"adm:gb:{GROUP}:add",
                   f"adm:g:{GROUP}:ai", "adm:gqi:", "adm:gqs:", "adm:gqb:", "adm:gqk:",
                   f"adm:gp:{GROUP}:strict:ok", f"adm:gt:{GROUP}:m", f"adm:gy:{GROUP}", "adm:undo:"):
        assert any(c.startswith(prefix) for c in seen), prefix
    assert await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=?", (GROUP,)), "nothing was deleted"


async def test_stepper_changes_the_warn_limit(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await h.press(f"adm:g:{GROUP}:wr", uid=OWNER)
    texts = [t for t, _, _ in panel_buttons(h)]
    assert "⚠️ تعداد اخطار: 4" in texts, texts
    await h.press(f"adm:gs:{GROUP}:warn_limit:+", uid=OWNER)
    await h.press(f"adm:gs:{GROUP}:warn_limit:+", uid=OWNER)
    await h.press(f"adm:gs:{GROUP}:warn_limit:-", uid=OWNER)
    assert await groups(h.ctx).get(GROUP, "warn_limit") == 5
    await h.press(f"adm:gs:{GROUP}:warn_mode:t", uid=OWNER)
    assert await groups(h.ctx).get(GROUP, "warn_mode") != "ban"
    await h.press(f"adm:gs:{GROUP}:warn_limit:n", uid=OWNER)
    await h.say("12", uid=OWNER)
    assert await groups(h.ctx).get(GROUP, "warn_limit") == 12
    await h.press(f"adm:gs:{GROUP}:warn_limit:n", uid=OWNER)
    await h.say("9999", uid=OWNER)
    assert await groups(h.ctx).get(GROUP, "warn_limit") == 12, "out of range is refused"


async def test_a_bot_admin_without_the_settings_right_cannot_change_groups(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await h.press(f"adm:gs:{GROUP}:warn_limit:+", uid=USER)
    assert await groups(h.ctx).get(GROUP, "warn_limit") == 4


async def test_lock_grid_and_welcome_text_from_the_panel(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await h.press(f"adm:gl:{GROUP}:link", uid=OWNER)
    assert "link" in await groups(h.ctx).get(GROUP, "locks")
    await h.press(f"adm:gl:{GROUP}:link", uid=OWNER)
    assert "link" not in await groups(h.ctx).get(GROUP, "locks")
    await h.press(f"adm:ge:{GROUP}:welcome", uid=OWNER)
    from helpers import prompt_text
    assert "{first}" in prompt_text(h) and "{chatname}" in prompt_text(h), "the shortcodes are listed"
    await h.say("🌹 خوش اومدی {first}", uid=OWNER)
    assert await groups(h.ctx).get(GROUP, "welcome") == "🌹 خوش اومدی {first}"
    await h.press(f"adm:gs:{GROUP}:welcome_on:t", uid=OWNER)
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="Neo")]))
    assert "🌹 خوش اومدی Neo" in public(h)[-1]


async def test_blocklist_from_the_panel(h):
    await setup_group(h)
    await h.press(f"adm:gb:{GROUP}:add", uid=OWNER)
    await h.say("قمار، شرط بندی", uid=OWNER)
    words = {r["word"] for r in await h.ctx.db.fetchall("SELECT word FROM group_blocklist WHERE chat_id=?", (GROUP,))}
    assert {"قمار", "شرط بندی"} <= words
    await h.press(f"adm:gb:{GROUP}:rm", uid=OWNER)
    await h.say("حرومی", uid=OWNER)
    m = await say(h, MEMBER, "حرومی")
    assert m.message_id not in [d["message_id"] for d in calls(h, "DeleteMessage")]
    await h.press(f"adm:gb:{GROUP}:resetok", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_blocklist WHERE chat_id=?", (GROUP,)) == 14


async def test_create_a_quick_reply_with_a_coloured_button(h):
    await setup_group(h)
    await h.press(f"adm:gq:{GROUP}:new", uid=OWNER)
    await h.say("#کمک\nراهنما", uid=OWNER)
    await h.say("📚 راهنمای گروه اینجاست", uid=OWNER)
    rid = await h.ctx.db.scalar("SELECT id FROM group_replies WHERE chat_id=?", (GROUP,))
    assert rid
    await h.press(f"adm:gqk:{rid}:new", uid=OWNER)
    await h.say("📖 راهنما", uid=OWNER)
    await h.say("@MrClockHub", uid=OWNER)
    await h.press(f"adm:gqk:{rid}:0:style", uid=OWNER)
    await say(h, MEMBER, "راهنما")
    d = calls(h, "SendMessage")[-1]
    assert d["text"] == "📚 راهنمای گروه اینجاست"
    btn = d["reply_markup"]["inline_keyboard"][0][0]
    assert btn["url"] == "https://t.me/MrClockHub" and btn["text"] == "📖 راهنما" and btn.get("style")
    await h.press(f"adm:gqs:{rid}:rich:t", uid=OWNER)
    await say(h, MEMBER, "#کمک")
    assert not calls(h, "SendRichMessage"), "30 s anti-spam pause by default"
    from mcmanagerbot.group import replies
    replies._last.clear()
    await say(h, MEMBER, "#کمک")
    assert calls(h, "SendRichMessage"), "switched to rich"


async def test_invalid_button_link_is_refused(h):
    await setup_group(h)
    rid = await h.ctx.db.scalar("SELECT id FROM group_replies WHERE triggers='#باگ'")
    await h.press(f"adm:gqk:{rid}:new", uid=OWNER)
    await h.say("x", uid=OWNER)
    await h.say("javascript:alert(1)", uid=OWNER)
    assert "⚠️" in h.screen()[0]
    import json
    btns = json.loads(await h.ctx.db.scalar("SELECT buttons FROM group_replies WHERE id=?", (rid,)))
    assert len(btns) == 1


async def test_start_deep_links(h):
    await setup_group(h)
    await h.say(f"/start gs{GROUP}", uid=OWNER)
    assert "Test Group" in h.screen()[0]
    await h.say(f"/start gs{GROUP}", uid=USER)
    assert "Test Group" not in (h.screen()[0] or "")
    await h.say("/start bug", uid=USER)
    assert any("tk:new:bug" == cb or "باگ" in t for t, cb, _ in panel_buttons(h)) or "باگ" in h.screen()[0]


# ---- fixes from the review -----------------------------------------------------------------------------------------
async def test_commands_and_at_admin_cannot_carry_what_is_locked_or_blocked(h):
    await setup_group(h)
    await say(h, ADMIN, "/lock link")
    bad = [await say(h, MEMBER, "/rules https://spam.example"), await say(h, MEMBER, "@admin https://spam.example"),
           await say(h, MEMBER, "/id حرومی"), await say(h, MEMBER, "!notes کیر")]
    deleted = [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert all(m.message_id in deleted for m in bad)
    assert not any("گزارش شد" in t for t in public(h)), "a removed message is not reported"
    await say(h, ADMIN, "/lock text")
    ok = await say(h, MEMBER, "/rules")
    assert ok.message_id not in [d["message_id"] for d in calls(h, "DeleteMessage")], "a bare command is not 'text'"


async def test_edited_message_is_checked(h):
    await setup_group(h)
    m = gmsg(MEMBER, "سلام")
    await feed(h, m)
    edited = m.model_copy(update={"text": "حرومی کانال من", "edit_date": int(time.time())})
    await h.dp.feed_update(h.bot, Update(update_id=next(_ids), edited_message=edited))
    assert m.message_id in [d["message_id"] for d in calls(h, "DeleteMessage")]
    n = len(sent_texts(h))
    fine = m.model_copy(update={"text": "#باگ", "edit_date": int(time.time())})
    await h.dp.feed_update(h.bot, Update(update_id=next(_ids), edited_message=fine))
    assert len(sent_texts(h)) == n, "an edit doesn't trigger quick replies"


async def test_blocklist_spelling_tricks(h):
    from mcmanagerbot.group.content import blocked_in
    words = ["کیر", "کس کش", "مادر", "ass"]
    for t in ("کیررررر", "ک ی ر", "ک.ی.ر", "کسکش", "کـــیر", "a s s"):
        assert blocked_in(words, t), t
    for t in ("مادرم", "کیری‌ها", "من و تو", "as I said", "classic"):
        assert not blocked_in(words, t), t


async def test_two_newcomers_keep_their_captcha_buttons(h):
    await setup_group(h)
    await say(h, ADMIN, "/captcha on")
    await say(h, ADMIN, "/welcome on")
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="A")]))
    first = await h.ctx.db.scalar("SELECT message_id FROM group_captcha WHERE user_id=6006")
    await feed(h, gmsg(6007, new_chat_members=[User(id=6007, is_bot=False, first_name="B")]))
    assert first not in [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert not any("خوش آمدی" in t for t in public(h)), "the welcome waits for the captcha"
    base = Message(message_id=first, date=datetime.now(), chat=Chat(id=GROUP, type="supergroup", title="Test Group"),
                   from_user=User(id=h.bot.id, is_bot=True, first_name="bot"), text="x")
    answer = await h.ctx.db.scalar("SELECT answer FROM group_captcha WHERE user_id=6006")
    cb = CallbackQuery(id="1", from_user=User(id=6006, is_bot=False, first_name="A"), chat_instance="c", message=base,
                       data=f"gcap:6006:{answer}")
    await h.dp.feed_update(h.bot, Update(update_id=next(_ids), callback_query=cb))
    assert first in [d["message_id"] for d in calls(h, "DeleteMessage")], "the answered captcha goes"
    assert "خوش آمدی" in public(h)[-1] and "A" in public(h)[-1]


async def test_captcha_message_goes_when_the_newcomer_leaves(h):
    await setup_group(h)
    await say(h, ADMIN, "/captcha on")
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="A")]))
    mid = await h.ctx.db.scalar("SELECT message_id FROM group_captcha WHERE user_id=6006")
    await feed(h, gmsg(6006, left_chat_member=User(id=6006, is_bot=False, first_name="A")))
    assert mid in [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha")


async def test_muted_member_coming_back_is_not_unmuted_by_the_captcha(h):
    from aiogram.types import ChatMemberRestricted
    await setup_group(h)
    await say(h, ADMIN, "/captcha on")
    inner = h.session.make_request

    async def make_request(bot, method, timeout=None):
        if type(method).__name__ == "GetChatMember" and method.user_id == 6006:
            return ChatMemberRestricted.model_construct(status="restricted", user=User(id=6006, is_bot=False,
                                                        first_name="A"), is_member=True, can_send_messages=False)
        return await inner(bot, method, timeout)
    h.session.make_request = make_request
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="A")]))
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha")
    assert not calls(h, "RestrictChatMember")


async def test_join_seen_as_member_update_counts_once(h):
    from aiogram.types import ChatMemberLeft, ChatMemberMember, ChatMemberUpdated
    await setup_group(h)
    await say(h, ADMIN, "/welcome on")
    user = User(id=6006, is_bot=False, first_name="Neo")
    upd = ChatMemberUpdated(chat=Chat(id=GROUP, type="supergroup", title="Test Group"), from_user=user,
                            date=datetime.now(), old_chat_member=ChatMemberLeft(user=user),
                            new_chat_member=ChatMemberMember(user=user))
    await h.dp.feed_update(h.bot, Update(update_id=next(_ids), chat_member=upd))
    await feed(h, gmsg(6006, new_chat_members=[user]))
    assert sum("Neo" in t for t in public(h)) == 1
    assert "chat_member" in h.dp.resolve_used_update_types()


async def test_only_sender_reply_pauses_per_person_and_failures_show_in_panel(h):
    await setup_group(h)
    rid = await h.ctx.db.scalar("SELECT id FROM group_replies WHERE triggers='#باگ'")
    await h.ctx.db.execute("UPDATE group_replies SET only_sender=1 WHERE id=?", (rid,))
    from mcmanagerbot.group.common import groups
    groups(h.ctx).changed()
    await say(h, MEMBER, "#باگ")
    await say(h, STRANGER, "#باگ")
    assert private_to(h, MEMBER) and private_to(h, STRANGER)
    await say(h, MEMBER, "#باگ")
    assert len(private_to(h, MEMBER)) == 1
    # a reply Telegram refuses: no pause starts, the error is shown in the panel
    rid2 = await h.ctx.db.scalar("SELECT id FROM group_replies WHERE triggers='#شخصی'")
    inner = h.session.make_request

    async def make_request(bot, method, timeout=None):
        if type(method).__name__ == "SendMessage" and "پیام شخصی" in (method.text or ""):
            from aiogram.exceptions import TelegramForbiddenError
            raise TelegramForbiddenError(method, "Forbidden: CHAT_WRITE_FORBIDDEN")
        return await inner(bot, method, timeout)
    h.session.make_request = make_request
    await say(h, MEMBER, "#شخصی")
    assert "CHAT_WRITE_FORBIDDEN" in await h.ctx.db.scalar("SELECT last_error FROM group_replies WHERE id=?", (rid2,))
    await h.press(f"adm:gqi:{rid2}", uid=OWNER)
    assert "فرستاده نشد" in h.screen()[0]
    h.session.make_request = inner
    await say(h, MEMBER, "#شخصی")
    assert await h.ctx.db.scalar("SELECT last_error FROM group_replies WHERE id=?", (rid2,)) == ""


async def test_shared_reply_can_be_switched_off_in_one_group(h):
    await setup_group(h)
    rid = await h.ctx.db.scalar("SELECT id FROM group_replies WHERE triggers='#قوانین'")
    await h.press(f"adm:gq:{GROUP}", uid=OWNER)
    assert any(cb == f"adm:gqo:{GROUP}:{rid}" for _, cb, _ in panel_buttons(h))
    await h.press(f"adm:gqo:{GROUP}:{rid}", uid=OWNER)
    n = len(sent_texts(h))
    await say(h, MEMBER, "#قوانین")
    assert len(sent_texts(h)) == n
    await h.press(f"adm:gqo:{GROUP}:{rid}", uid=OWNER)
    await say(h, MEMBER, "#قوانین")
    assert len(sent_texts(h)) == n + 1


async def test_popup_of_another_group_is_not_shown(h):
    import json
    from mcmanagerbot.group.render import Btn
    await setup_group(h)
    rid = await h.ctx.db.execute("INSERT INTO group_replies(chat_id, triggers, html, buttons) VALUES(-100999, 'x', 'y', ?)",
                                 (json.dumps([Btn("s", kind="popup", value="secret").dump()]),))
    await press_group(h, MEMBER, f"gq:p:{rid}:0")
    assert calls(h, "AnswerCallbackQuery")[-1]["text"] == "—"


async def test_long_text_is_refused_not_cut(h):
    await setup_group(h)
    await h.press(f"adm:gq:{GROUP}:new", uid=OWNER)
    await h.say("#long", uid=OWNER)
    await h.say("<b>" + "ا" * 4500 + "</b>", uid=OWNER)
    assert not await h.ctx.db.scalar("SELECT 1 FROM group_replies WHERE triggers='#long'")
    from helpers import prompt_text
    assert "طولانی" in prompt_text(h)
    await say(h, ADMIN, "/setrules " + "x" * 4500)
    assert any("طولانی" in t for t in private_to(h, ADMIN))


async def test_text_only_edit_keeps_the_photo(h):
    await setup_group(h)
    rid = await h.ctx.db.execute("INSERT INTO group_replies(chat_id, triggers, html, ctype, file_id) "
                                 "VALUES(?, '#p', 'old', 'photo', 'PHOTO1')", (GROUP,))
    await h.press(f"adm:gqe:{rid}:body", uid=OWNER)
    await h.say("new caption", uid=OWNER)
    row = await h.ctx.db.fetchone("SELECT html, ctype, file_id FROM group_replies WHERE id=?", (rid,))
    assert tuple(row) == ("new caption", "photo", "PHOTO1")


async def test_rich_mention_links_to_the_person(h):
    from mcmanagerbot.group.render import to_rich
    parts = to_rich('سلام <a href="tg://user?id=5">Neo</a>')
    assert parts[1].type == "text_mention" and parts[1].user.id == 5


async def test_warnings_expire(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await groups(h.ctx).set(GROUP, warn_expire=86400)
    target = await say(h, MEMBER, "x")
    await say(h, ADMIN, "/warn", reply_to=target)
    await h.ctx.db.execute("UPDATE group_warns SET ts=ts-90000")
    await say(h, ADMIN, "/warn", reply_to=target)
    assert "(1 از 4)" in public(h)[-1]


async def test_lift_button_on_the_warn_limit_message(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await groups(h.ctx).set(GROUP, warn_limit=1)
    target = await say(h, MEMBER, "x")
    await say(h, ADMIN, "/warn", reply_to=target)
    btn = last_markup(h)[0]
    assert btn["text"] == "🔓 رفع محدودیت" and btn["callback_data"] == f"gw:up:{MEMBER}:ban"
    await press_group(h, MEMBER, btn["callback_data"])
    assert not calls(h, "UnbanChatMember")
    await press_group(h, ADMIN, btn["callback_data"])
    assert calls(h, "UnbanChatMember")[-1]["user_id"] == MEMBER


async def test_report_once_and_not_in_a_loop(h):
    await setup_group(h)
    bad = await say(h, STRANGER, "spam")
    other = await say(h, STRANGER, "spam 2")
    await say(h, MEMBER, "/report", reply_to=bad)
    await say(h, USER, "/report", reply_to=bad)
    await say(h, MEMBER, "/report", reply_to=other)
    assert sum("گزارش شد" in t for t in public(h)) == 1
    assert private_to(h, USER) and private_to(h, MEMBER)


async def test_button_in_an_unmanaged_group_is_answered(h):
    install_admins(h, {})
    await press_group(h, MEMBER, "gw:rm:1")
    assert calls(h, "AnswerCallbackQuery")


async def test_member_name_is_not_written_for_every_message(h):
    await setup_group(h)
    writes = []
    db = h.ctx.db
    original = db.batch

    async def batch(statements, *a, **k):
        statements = list(statements)
        if any("INSERT INTO group_members" in sql for sql, _ in statements):
            writes.append(statements)
        return await original(statements, *a, **k)
    db.batch = batch
    for _ in range(5):
        await say(h, MEMBER, "hi")
    assert len(writes) == 1


async def test_a_username_that_changed_hands_finds_its_new_owner(h):
    """@name used to belong to someone else: /ban @name must not hit them (it used to pick the old holder)."""
    await setup_group(h)
    g = common.groups(h.ctx)
    await g.seen(GROUP, User(id=7001, is_bot=False, first_name="Old", username="shared"))
    await g.seen(GROUP, User(id=7002, is_bot=False, first_name="New", username="Shared"))
    assert (await g.by_username(GROUP, "@shared"))[0] == 7002
    assert await h.ctx.db.scalar("SELECT username FROM group_members WHERE user_id=7001") is None


# ---- owner as anonymous admin, right-to-left, command menu, roles -------------------------------------------------
def anon_msg(**kw):
    return Message(message_id=next(_ids), date=datetime.now(),
                   chat=Chat(id=GROUP, type="supergroup", title="Test Group"),
                   from_user=User(id=1087968824, is_bot=True, first_name="Group", username="GroupAnonymousBot"),
                   sender_chat=Chat(id=GROUP, type="supergroup", title="Test Group"), **kw)


async def test_owner_adding_the_bot_as_anonymous_admin_is_accepted(h):
    install_admins(h, {OWNER: "creator"})
    await feed(h, anon_msg(new_chat_members=[User(id=h.bot.id, is_bot=True, first_name="bot")]))
    assert not calls(h, "LeaveChat")
    assert await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=? AND active=1", (GROUP,))
    assert any("اضافه شد" in d.get("text", "") for d in calls(h, "SendMessage") if d["chat_id"] == OWNER)


async def test_anonymous_admin_of_a_group_without_bot_admins_is_refused(h):
    install_admins(h, {STRANGER: "creator"})
    await feed(h, anon_msg(new_chat_members=[User(id=h.bot.id, is_bot=True, first_name="bot")]))
    assert calls(h, "LeaveChat")
    assert any("خارج شد" in d.get("text", "") for d in calls(h, "SendMessage") if d["chat_id"] == OWNER)


async def test_anonymous_admin_registers_an_old_group_and_gets_the_panel_link(h):
    install_admins(h, {OWNER: "creator"})
    await feed(h, anon_msg(text="/admin", entities=[MessageEntity(type="bot_command", offset=0, length=6)]))
    assert await h.ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=?", (GROUP,))
    assert last_markup(h)[0]["url"] == f"https://t.me/testbot?start=gs{GROUP}"


async def test_group_texts_read_right_to_left(h):
    from mcmanagerbot.group.texts import TEXT_DEFS_GROUP
    for d in TEXT_DEFS_GROUP:
        first = d.default.lstrip()
        assert not re.match(r"^\W*\{(user|admin|first|mention)\}", first), d.key


async def test_command_menu_only_for_group_admins(h):
    from mcmanagerbot import commands
    await commands.apply_defaults(h.bot)
    deleted = [d["scope"]["type"] for d in calls(h, "DeleteMyCommands")]
    assert {"all_group_chats", "default"} <= set(deleted)
    scopes = {d["scope"]["type"] for d in calls(h, "SetMyCommands")}
    assert "all_chat_administrators" in scopes and "all_private_chats" in scopes
    assert "default" not in scopes and "all_group_chats" not in scopes


async def test_demoted_admin_cannot_finish_an_open_input(h):
    await setup_group(h)
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'admin', 0)", (USER,))
    await h.press(f"adm:gs:{GROUP}:warn_limit:n", uid=USER)
    await h.ctx.db.execute("UPDATE admins SET role='approver' WHERE user_id=?", (USER,))
    await h.say("9", uid=USER)
    from mcmanagerbot.group.common import groups
    assert await groups(h.ctx).get(GROUP, "warn_limit") == 4


async def test_every_input_has_a_permission():
    from mcmanagerbot import handlers
    assert handlers                   # importing it registers every input
    from mcmanagerbot.handlers.admin import inputs
    for action in inputs.HANDLERS:
        inputs.perm_of(action)


async def test_rich_is_off_by_default_and_switched_per_section(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM group_replies WHERE rich=1")
    conf = await groups(h.ctx).conf(GROUP)
    assert not conf["welcome_rich"] and not conf["rules_rich"] and not conf["help_rich"]
    await say(h, MEMBER, "#باگ")
    assert not calls(h, "SendRichMessage")
    await h.press("adm:gqa:0:1", uid=OWNER)                      # all shared replies rich
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_replies WHERE chat_id IS NULL AND rich=0") == 0
    await say(h, MEMBER, "#درخواست")
    assert calls(h, "SendRichMessage")
    await h.press("adm:gqa:0:0", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_replies WHERE rich=1") == 0


async def test_refused_rich_message_is_reported_in_the_panel(h):
    await setup_group(h)
    rid = await h.ctx.db.scalar("SELECT id FROM group_replies WHERE triggers='#باگ'")
    await h.press(f"adm:gqs:{rid}:rich:t", uid=OWNER)
    h.session.reject_rich = True
    await say(h, MEMBER, "#باگ")
    assert calls(h, "SendMessage")[-1]["reply_markup"]["inline_keyboard"][0][0]["style"] == "danger"
    assert "ریچ" in await h.ctx.db.scalar("SELECT last_error FROM group_replies WHERE id=?", (rid,))
    await h.press(f"adm:gqi:{rid}", uid=OWNER)
    assert "RICH_MESSAGE_INVALID" in h.screen()[0]


async def test_steppers_keep_their_label_on_its_own_row(h):
    await setup_group(h)
    for screen in (f"adm:g:{GROUP}:wr", f"adm:gqi:{await h.ctx.db.scalar('SELECT MIN(id) FROM group_replies')}"):
        await h.press(screen, uid=OWNER)
        rows = h.screen()[1]
        for i, row in enumerate(rows):
            if any(t == "➖" for t, _, _ in row):
                assert [(t, s) for t, _, s in row] == [("➖", "danger"), ("➕", "success")]
                assert len(rows[i - 1]) == 1, "the label is alone above ➖ / ➕"


def test_preview_never_cuts_html_in_half():
    from mcmanagerbot.core.htmlutil import preview
    short = "<b>سلام</b>"
    assert preview(short, 100) == short
    long = "<b>" + "x" * 300 + "</b>"
    out = preview(long, 50)
    assert "<b>" not in out and out.endswith("…") and len(out) <= 51


def test_flood_limit_steps_skip_too_small_limits():
    from mcmanagerbot.handlers.admin.groups_ui import step
    assert step("flood_limit", 0, 1) == 3
    assert step("flood_limit", 3, -1) == 0
    assert step("flood_limit", 3, 1) == 4


async def test_text_mention_target_after_emoji_keeps_the_reason(h):
    from aiogram.types import MessageEntity, User
    text = "/warn 😀 Ali spam here"
    # "😀" is two UTF-16 units: the mention "Ali" starts at UTF-16 offset 9
    ent = MessageEntity(type="text_mention", offset=9, length=3, user=User(id=777001, is_bot=False, first_name="Ali"))
    msg = gmsg(OWNER, text, entities=[ent])
    t, rest = await common.target(msg, h.ctx, "😀 Ali spam here")
    assert t.id == 777001 and rest == "spam here"


# ---- notices, allowed links, channel identity, newcomers, trusted members, command clean-up -----------------------
async def test_lock_notice_names_the_user_and_can_be_switched_off(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await say(h, ADMIN, "/lock forward")
    h.session.calls.clear()
    fwd = await say(h, MEMBER, "hi", forward_origin={"type": "hidden_user", "date": datetime.now(),
                                                      "sender_user_name": "x"})
    assert fwd.message_id in [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert "@user4004" in public(h)[-1] and "فوروارد" in public(h)[-1]
    tracked = await h.ctx.db.fetchone("SELECT delete_after FROM tracked WHERE chat_id=? ORDER BY created_at DESC LIMIT 1",
                                      (GROUP,))
    assert tracked and tracked["delete_after"] - time.time() <= 61, "the notice goes after a minute"
    await groups(h.ctx).set(GROUP, lock_notice=False)
    n = len(public(h))
    await say(h, MEMBER, "hi", forward_origin={"type": "hidden_user", "date": datetime.now(), "sender_user_name": "x"})
    assert len(public(h)) == n


async def test_allowed_links_pass_the_link_and_mention_locks(h):
    await setup_group(h)
    await say(h, ADMIN, "/lock link mention")
    await say(h, ADMIN, "/allowlink @MyChannel example.com")
    ok = [await say(h, MEMBER, "join t.me/MyChannel please"), await say(h, MEMBER, "https://shop.example.com/x"),
          await say(h, MEMBER, "see @mychannel", entities=[MessageEntity(type="mention", offset=4, length=10)]),
          await say(h, MEMBER, "https://telegram.me/s/MyChannel/5")]
    bad = [await say(h, MEMBER, "https://evil.com"), await say(h, MEMBER, "t.me/MyChannel and t.me/Other"),
           await say(h, MEMBER, "see @other", entities=[MessageEntity(type="mention", offset=4, length=6)]),
           await say(h, MEMBER, "click", entities=[MessageEntity(type="text_link", offset=0, length=5,
                                                                 url="https://notexample.com")]),
           await say(h, MEMBER, "https://example.com.evil.io")]
    deleted = [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert all(m.message_id not in deleted for m in ok)
    assert all(m.message_id in deleted for m in bad)
    await say(h, ADMIN, "/rmallowlink example.com")
    m = await say(h, MEMBER, "https://shop.example.com/x")
    assert m.message_id in [d["message_id"] for d in calls(h, "DeleteMessage")]


async def test_channel_identity_lock_spares_the_linked_channel(h):
    from mcmanagerbot.group import protect
    await setup_group(h)
    await say(h, ADMIN, "/lock channel")
    protect._linked[GROUP] = (time.monotonic(), -1009)
    other = gmsg(MEMBER, "ad", sender_chat=Chat(id=-1008, type="channel", title="Ads", username="adsch"))
    own = gmsg(MEMBER, "news", sender_chat=Chat(id=-1009, type="channel", title="Ours"))
    await feed(h, other)
    await feed(h, own)
    deleted = [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert other.message_id in deleted and own.message_id not in deleted
    assert "@adsch" in public(h)[-1] and "هویت کانال" in public(h)[-1]


async def test_newcomers_may_only_send_plain_text_for_a_while(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await groups(h.ctx).set(GROUP, newbie_time=86400)
    newbie = User(id=6006, is_bot=False, first_name="Neo", username="neo")
    await feed(h, gmsg(6006, new_chat_members=[newbie]))
    text_ok = await say(h, 6006, "سلام به همه")
    link = await say(h, 6006, "https://spam.example")
    deleted = [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert text_ok.message_id not in deleted and link.message_id in deleted
    assert "عضو جدید" in public(h)[-1] and "24 ساعت" in public(h)[-1]
    # an old member and someone an admin added are not newcomers
    old = await say(h, MEMBER, "https://site.example")
    await feed(h, gmsg(ADMIN, new_chat_members=[User(id=7007, is_bot=False, first_name="Guest")]))
    guest = await say(h, 7007, "https://site.example")
    deleted = [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert old.message_id not in deleted and guest.message_id not in deleted
    # the time is over
    await groups(h.ctx).joined(GROUP, 6006, int(time.time()) - 90000)
    later = await say(h, 6006, "https://ok.example")
    assert later.message_id not in [d["message_id"] for d in calls(h, "DeleteMessage")]


async def test_trusted_members_skip_the_checks(h):
    await setup_group(h)
    target = gmsg(MEMBER, "hello")
    await say(h, MEMBER, "/approve", reply_to=target)
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM group_approved"), "members can't approve"
    await say(h, ADMIN, "/approve", reply_to=target)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_approved WHERE user_id=?", (MEMBER,)) == 1
    assert "مورد اعتماد" in public(h)[-1]
    m = await say(h, MEMBER, "حرومی")
    assert m.message_id not in [d["message_id"] for d in calls(h, "DeleteMessage")]
    await say(h, ADMIN, "/approve", reply_to=gmsg(ADMIN, "x"))
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_approved") == 1, "admins need no approval"
    await say(h, ADMIN, "/unapprove", reply_to=target)
    m = await say(h, MEMBER, "حرومی")
    assert m.message_id in [d["message_id"] for d in calls(h, "DeleteMessage")]


async def test_commands_and_answers_are_cleaned_up_when_wanted(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    cmd = await say(h, MEMBER, "/warns")
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM tracked WHERE chat_id=? AND message_id=?",
                                     (GROUP, cmd.message_id)), "off by default"
    await groups(h.ctx).set(GROUP, clean_commands=300)
    cmd = await say(h, MEMBER, "/warns")
    answer = [d for n, d in h.session.calls if n == "SendMessage"][-1]
    rows = await h.ctx.db.fetchall("SELECT message_id, delete_after FROM tracked WHERE chat_id=?", (GROUP,))
    ids = {r["message_id"]: r["delete_after"] for r in rows}
    assert cmd.message_id in ids and 290 < ids[cmd.message_id] - time.time() <= 301
    assert len(ids) >= 2, "the bot's answer goes too"
    chat = await say(h, MEMBER, "!!! wow")
    assert chat.message_id not in {r["message_id"] for r in await h.ctx.db.fetchall("SELECT message_id FROM tracked")}
    assert answer


async def test_new_settings_in_the_panel(h):
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await h.press(f"adm:g:{GROUP}:bl", uid=OWNER)
    text, rows = h.screen()
    labels = [b[0] for row in rows for b in row]
    assert any("پیام هشدار" in x for x in labels) and any("تعداد دفعات" in x for x in labels)
    assert not any("مدت مجازات" in x for x in labels), "no duration for a warning"
    await h.press(f"adm:gs:{GROUP}:blocklist_mode:t", uid=OWNER)          # warn -> mute
    labels = [b[0] for row in h.screen()[1] for b in row]
    assert any("مدت مجازات" in x for x in labels)
    await h.press(f"adm:gs:{GROUP}:lock_notice:t", uid=OWNER)
    assert await groups(h.ctx).get(GROUP, "lock_notice") is False
    assert "قفل‌ها" in h.screen()[0]
    await h.press(f"adm:gk:{GROUP}:add", uid=OWNER)
    await h.say("@MyChannel https://Example.com/page nonsense", uid=OWNER)
    assert await groups(h.ctx).get(GROUP, "allowed_links") == ["t.me/mychannel", "example.com"]
    await h.press(f"adm:gk:{GROUP}:x:0", uid=OWNER)
    assert await groups(h.ctx).get(GROUP, "allowed_links") == ["example.com"]
    await h.press(f"adm:ga:{GROUP}:add", uid=OWNER)
    await h.say("4004", uid=OWNER)
    assert MEMBER in await groups(h.ctx).approved_ids(GROUP)
    await h.press(f"adm:ga:{GROUP}:x:{MEMBER}", uid=OWNER)
    assert MEMBER not in await groups(h.ctx).approved_ids(GROUP)
    await h.press(f"adm:gs:{GROUP}:newbie_time:+", uid=OWNER)
    assert await groups(h.ctx).get(GROUP, "newbie_time") == 3600


async def test_every_group_text_names_people_the_same_way_and_has_the_person_shortcodes(h):
    await setup_group(h)
    await h.ctx.texts.set("g_warn", "{user} | {mention} | {username} | {first} | {fullname} | {id}")
    await say(h, ADMIN, "/warn", reply_to=gmsg(MEMBER, "x"))
    assert public(h)[-1] == ('\u200f@user4004 | <a href="tg://user?id=4004">U4004</a> | @user4004 | U4004 | U4004 | 4004')
    # someone without a username: the name linked to the profile
    nameless = Message(message_id=next(_ids), date=datetime.now(), chat=Chat(id=GROUP, type="supergroup"),
                       from_user=User(id=8008, is_bot=False, first_name="Sara"), text="x")
    await say(h, ADMIN, "/ban", reply_to=nameless)
    assert '<a href="tg://user?id=8008">Sara</a>' in public(h)[-1] and "@user3003" in public(h)[-1]
    from mcmanagerbot.core.texts import TEXT_DEFS
    for key in ("g_warn", "g_ban", "g_flood", "g_captcha", "g_bl_notice", "g_locked", "g_report"):
        assert {"user", "username", "mention", "first", "fullname", "id"} <= set(TEXT_DEFS[key].variables), key


async def test_writing_as_a_channel_does_not_bypass_flood_or_the_blocklist(h):
    """Messages sent "as a channel" (sender_chat) used to skip the flood check and every punishment."""
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await groups(h.ctx).set(GROUP, flood_limit=3, flood_mode="ban")
    channel = Chat(id=-100555, type="channel", title="Spam channel")
    for _ in range(4):
        await say(h, MEMBER, "spam", sender_chat=channel)
    assert calls(h, "BanChatSenderChat")[-1]["sender_chat_id"] == -100555
    assert not calls(h, "RestrictChatMember") and not calls(h, "BanChatMember")   # the person is not touched


async def test_odd_digits_are_not_a_user_id(h, caplog):
    """'²' passes str.isdigit() but int() refuses it; a huge number does not fit SQLite: neither may crash /ban."""
    await setup_group(h)
    for arg in ("²²²²²", "9" * 30):
        await say(h, ADMIN, f"/ban {arg}")
        await say(h, ADMIN, f"/warnlimit {arg}")
        await say(h, ADMIN, f"/flood {arg}")
    assert not calls(h, "BanChatMember")
    assert not [r for r in caplog.records if r.name == "mcmanagerbot.errors"]


def test_rich_buttons_right_and_left_as_seen_in_a_right_to_left_message():
    from mcmanagerbot.group.render import Btn, rich_buttons
    align = {a: rich_buttons([Btn("x")], "gq:p:1", a)[0].align for a in ("right", "left", "center", "none")}
    assert align == {"right": "left", "left": "right", "center": "center", "none": None}


def test_a_rich_title_with_premium_emoji_is_a_bold_line_not_a_heading():
    from mcmanagerbot.group.render import Content, rich_message
    plain_title = rich_message(Content(html="x", rich=True, title="مراجعه به ربات")).blocks[0]
    assert plain_title.type == "heading"
    block = rich_message(Content(html="x", rich=True,
                                 title='<tg-emoji emoji-id="5">🤖</tg-emoji> مراجعه به ربات')).blocks[0]
    assert block.type == "paragraph" and block.text.type == "bold"
    assert block.text.text[0].custom_emoji_id == "5"
