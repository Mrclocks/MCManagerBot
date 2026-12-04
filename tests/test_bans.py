"""Bans: by numeric id or @username, from the bot only or from the bot and every group; a new username never lifts
them; a group's @username target is checked against who that person is now."""
from __future__ import annotations

from aiogram.types import User

from conftest import OWNER, USER
from helpers import callbacks
from test_groups import ADMIN, GROUP, MEMBER, calls, feed, gmsg, public, private_to, say, setup_group

from mcmanagerbot.services import bans

NEWCOMER = 70707


async def test_ban_by_id_before_the_person_ever_came(h):
    await h.press("usr:banask", uid=OWNER)
    await h.say(str(NEWCOMER), uid=OWNER)
    text, _ = h.screen()
    assert str(NEWCOMER) in text and f"usr:{NEWCOMER}:ban" in callbacks(h) and f"usr:{NEWCOMER}:gban" in callbacks(h)
    await h.press(f"usr:{NEWCOMER}:ban", uid=OWNER)
    assert await bans.level_of(h.ctx, NEWCOMER) == bans.BOT
    await h.say("/start", uid=NEWCOMER)
    assert "محدود" in h.screen()[0], "the ban holds when they arrive"
    row = await h.ctx.db.fetchone("SELECT created_at, last_seen, banned FROM users WHERE id=?", (NEWCOMER,))
    assert row["last_seen"] > 0 and row["created_at"] > 0 and row["banned"] == 1


async def test_a_new_username_does_not_lift_the_ban(h):
    await h.say("/start")
    await h.ctx.db.execute("UPDATE users SET username='old_name' WHERE id=?", (USER,))
    await h.say("/ban @old_name", uid=OWNER)
    assert await bans.level_of(h.ctx, USER) == bans.NONE, "a username only opens the profile, to check who it is"
    await h.press(f"usr:{USER}:ban", uid=OWNER)
    assert await bans.level_of(h.ctx, USER) == bans.BOT
    h.ctx.forget_user(USER)
    await h.ctx.db.execute("UPDATE users SET username='brand_new' WHERE id=?", (USER,))
    await h.say("/start")
    assert "محدود" in h.screen()[0]
    await h.say("/unban ۲۰۰۲", uid=OWNER)                          # Persian digits
    assert await bans.level_of(h.ctx, USER) == bans.NONE


async def test_unknown_username_asks_for_the_id(h):
    await h.say("/ban @nobody_here", uid=OWNER)
    texts = [d.get("text", "") for n, d in h.session.calls if n == "SendMessage"]
    assert any("آیدی عددی" in t for t in texts)
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM users WHERE banned<>0")


async def test_admins_cannot_be_banned_and_only_users_admins_can_ban(h):
    await h.say("/ban 1001", uid=OWNER)
    assert await bans.level_of(h.ctx, OWNER) == bans.NONE
    await h.say(f"/ban {NEWCOMER}")                               # an ordinary user: no such command for them
    assert await bans.level_of(h.ctx, NEWCOMER) == bans.NONE


async def test_banned_list(h):
    await h.say("/start")
    await h.say(f"/gban {USER}", uid=OWNER)
    await h.say(f"/ban {NEWCOMER}", uid=OWNER)
    await h.press("usr:banned", uid=OWNER)
    cbs = callbacks(h)
    assert f"usr:{USER}:b" in cbs and f"usr:{NEWCOMER}:b" in cbs
    await h.press(f"usr:{USER}:b", uid=OWNER)
    assert "usr:banned" in callbacks(h) and f"usr:{USER}:unban:b" in callbacks(h)
    stats = await h.ctx.db.scalar("SELECT COUNT(*) FROM users WHERE last_seen>0")
    assert stats == 2, "someone known only by id is not counted as a user (the user and the owner are)"


async def test_global_ban_removes_from_groups_and_keeps_them_out(h):
    await setup_group(h)
    await say(h, MEMBER, "hi")
    await h.say(f"/gban {MEMBER}", uid=OWNER)
    assert any(d["user_id"] == MEMBER and d["chat_id"] == GROUP for d in calls(h, "BanChatMember"))
    n = len(calls(h, "BanChatMember"))
    m = await say(h, MEMBER, "I'm back with a new name")          # unbanned by hand / came back: out again
    assert len(calls(h, "BanChatMember")) == n + 1
    assert m.message_id in [d.get("message_id") for n_, d in h.session.calls if n_ == "DeleteMessage"]
    await feed(h, gmsg(ADMIN, new_chat_members=[User(id=MEMBER, is_bot=False, first_name="Again")]))
    assert len(calls(h, "BanChatMember")) == n + 2, "joining again: banned again, no welcome / captcha"
    await h.say(f"/unban {MEMBER}", uid=OWNER)
    assert [d["user_id"] for d in calls(h, "UnbanChatMember")] == [MEMBER]
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM gban_hits")
    await say(h, MEMBER, "hello")
    assert len(calls(h, "BanChatMember")) == n + 2


async def test_gban_command_in_a_group_is_for_bot_admins_only(h):
    await setup_group(h)
    await say(h, MEMBER, "hi")
    await say(h, ADMIN, f"/gban {MEMBER}")                        # a group admin, not an admin of the bot
    assert await bans.level_of(h.ctx, MEMBER) == bans.NONE and private_to(h, ADMIN)
    await say(h, OWNER, "/gban @user4004")
    assert await bans.level_of(h.ctx, MEMBER) == bans.GLOBAL and "🌐" in public(h)[-1]
    await say(h, OWNER, "/ungban @user4004")
    assert await bans.level_of(h.ctx, MEMBER) == bans.NONE


async def test_group_username_target_must_still_be_that_person(h):
    await setup_group(h)
    hello = await say(h, MEMBER, "hello")                          # the bot learns @user4004 = 4004
    h.session.usernames = {MEMBER: "someone_else"}                 # ... who has since changed it
    n = len(calls(h, "BanChatMember"))
    await say(h, ADMIN, "/ban @user4004")
    assert len(calls(h, "BanChatMember")) == n, "the wrong person must not be banned"
    assert "عوض شده" in private_to(h, ADMIN)[-1]
    await say(h, ADMIN, "/ban", reply_to=hello)                    # by reply (or id) it always works
    assert calls(h, "BanChatMember")[-1]["user_id"] == MEMBER
