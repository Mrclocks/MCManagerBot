"""Group management (Rose-like): moderation, warnings, welcome + captcha, locks, quick replies, flood, blocklist, the
panel (👥 گروه) and simple / rich / ephemeral messages."""
from __future__ import annotations

import itertools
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
            user = User(id=uid, is_bot=uid == bot.id, first_name=f"U{uid}")
            if uid == bot.id or admins.get(uid) == "admin":
                return ChatMemberAdministrator.model_construct(
                    status="administrator", user=user, can_restrict_members=True, can_delete_messages=True,
                    can_pin_messages=True, can_change_info=True)
            if admins.get(uid) == "creator":
                return ChatMemberOwner.model_construct(status="creator", user=user)
            return ChatMemberMember.model_construct(status="member", user=user)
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
    from mcmanagerbot.group import protect, replies
    replies._last.clear()
    protect._flood.clear()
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
    assert {"کیر", "کس کش", "تبلیغ", "مادرجنده"} <= words and len(words) == 16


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
    assert "مسدود" in text and "📝 دلیل: spam bot" in text and f"👮 توسط: U{ADMIN}" in text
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
    assert public(h)[-1].startswith('<tg-emoji emoji-id="5">⚡️</tg-emoji> <a href="tg://user?id=4004">U4004</a> — 1/4')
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


async def test_default_blocklist_only_deletes(h):
    await setup_group(h)
    hits = [await say(h, MEMBER, "اینجا تبلیغ نکن"), await say(h, MEMBER, "ای كس‌كش"), await say(h, MEMBER, "KIR")]
    ok = [await say(h, MEMBER, "مادرم سلام رساند"), await say(h, MEMBER, "کونکشی"), await say(h, ADMIN, "تبلیغ مجاز")]
    deleted = [d["message_id"] for d in calls(h, "DeleteMessage")]
    assert hits[0].message_id in deleted and hits[1].message_id in deleted
    assert all(m.message_id not in deleted for m in ok)
    assert not calls(h, "BanChatMember") and not calls(h, "RestrictChatMember")
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM group_warns")
    assert not public(h), "deleting is silent"


async def test_blocklist_can_warn(h):
    await setup_group(h)
    await say(h, ADMIN, "/addblocklist casino")
    await say(h, ADMIN, "/blocklistmode warn")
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
    assert rich["rich_message"]["blocks"][0]["text"] == "Hi Trinity, welcome to Test Group"
    assert calls(h, "DeleteMessage"), "the previous welcome is removed"


async def test_captcha_restricts_and_releases(h):
    await setup_group(h)
    await say(h, ADMIN, "/captcha on")
    await feed(h, gmsg(6006, new_chat_members=[User(id=6006, is_bot=False, first_name="Neo")]))
    r = calls(h, "RestrictChatMember")[-1]
    assert r["user_id"] == 6006 and r["permissions"]["can_send_messages"] is False
    assert last_markup(h)[0]["text"] == "✅ من ربات نیستم"
    await press_group(h, MEMBER, "gcap:6006")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha") == 1
    await press_group(h, 6006, "gcap:6006")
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
    blocks = calls(h, "SendRichMessage")[-1]["rich_message"]["blocks"]
    types = [b["type"] for b in blocks]
    assert types == ["heading", "paragraph", "buttons", "footer"]
    button = blocks[2]["buttons"][0]
    assert button["style"] == "danger" and "start=bug" in button["url"]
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
        assert await db.scalar("SELECT COUNT(*) FROM group_blocklist WHERE chat_id=-5") == 16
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
                   "adm:gqi:", "adm:gqs:", "adm:gqb:", "adm:gqk:"):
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
    await h.say("تبلیغ", uid=OWNER)
    m = await say(h, MEMBER, "تبلیغ")
    assert m.message_id not in [d["message_id"] for d in calls(h, "DeleteMessage")]
    await h.press(f"adm:gb:{GROUP}:resetok", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_blocklist WHERE chat_id=?", (GROUP,)) == 16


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
