"""Second review of the audit PR: the bugs it found and the features it added (moderation log channel, copying a
group's settings, broadcast audience / schedule / progress, a fuller health page)."""
from __future__ import annotations

import asyncio
import sqlite3
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from aiogram.types import (Chat, ChatMemberAdministrator, ChatMemberLeft, ChatMemberMember, ChatMemberUpdated,
                           Update, User)

from conftest import OWNER
from mcmanagerbot import tools
from mcmanagerbot.github.api import Response
from mcmanagerbot.group import common, greet, modlog, protect
from mcmanagerbot.group.common import groups
from mcmanagerbot.handlers.admin import broadcast_ui
from mcmanagerbot.handlers.admin.stats_ui import build_csv, health_text
from mcmanagerbot.services import scheduler

LOG = -100999          # the log channel
OTHER = -100555        # a second managed group


@pytest.fixture(autouse=True)
def _clean():
    common.forget_admins()
    protect._flood.clear()
    modlog._failed.clear()
    broadcast_ui.PENDING.clear()
    yield
    common.forget_admins()
    protect._flood.clear()
    modlog._failed.clear()
    broadcast_ui.PENDING.clear()


def admin_elsewhere(h, chat_ids: set[int], uids: set[int]):
    """GetChatMember in these other chats: these users (and the bot) are admins there."""
    original = h.session.make_request

    async def make_request(bot, method, timeout=None):
        if type(method).__name__ == "GetChatMember" and method.chat_id in chat_ids:
            h.session.calls.append(("GetChatMember", method.model_dump(exclude_none=True)))
            user = User(id=method.user_id, is_bot=False, first_name="u")
            if method.user_id in uids or method.user_id == bot.id:
                return ChatMemberAdministrator.model_construct(status="administrator", user=user,
                                                               can_change_info=True, can_restrict_members=True)
            return ChatMemberMember.model_construct(status="member", user=user)
        return await original(bot, method, timeout)

    h.session.make_request = make_request


# ---- bug 1: a GitHub list read but not processed is not skipped as "304 unchanged" ----------------------------------
async def test_pr_event_survives_a_rate_error_mid_poll(h):
    from test_github import FULL, FakeGitHub, group_msgs, poll, pr, ready
    fake = FakeGitHub()
    h.ctx.github.client.transport = fake
    fake.pulls = [pr(1, created=1)]
    await ready(h, fake)
    await poll(h)                                   # first poll: remember only
    fake.pulls.append(pr(2, created=5))
    hit = []

    async def flaky(method, url, headers):
        if url.endswith(f"/repos/{FULL}/pulls/2") and not hit:
            hit.append(1)
            return Response(403, {"x-ratelimit-remaining": "0", "x-ratelimit-limit": "5000", "x-ratelimit-reset": "0"},
                            {"message": "API rate limit exceeded"})
        return await fake(method, url, headers)

    h.ctx.github.client.transport = flaky
    await poll(h)                                   # the list is read, then building the PR #2 event fails
    h.ctx.github.client.quota.remaining = 4990
    h.ctx.github.client.quota.reset = 0
    await poll(h)                                   # the list must be read in full again, not taken as "unchanged"
    assert any("PR 2" in d.get("text", "") for d in group_msgs(h))


# ---- bug 2: a daily backup nobody received is retried hourly, not on every scheduler tick ---------------------------
async def test_undelivered_daily_backup_is_retried_after_an_hour_not_every_tick(h):
    original = h.session.make_request

    async def refuse_documents(bot, method, timeout=None):
        if type(method).__name__ == "SendDocument":
            from aiogram.exceptions import TelegramForbiddenError
            h.session.calls.append(("SendDocument", {}))
            raise TelegramForbiddenError(method, "Forbidden: bot was blocked by the user")
        return await original(bot, method, timeout)

    h.session.make_request = refuse_documents
    t0 = 2_000_000
    await scheduler.daily_backup(h.bot, h.ctx, t0)
    await scheduler.daily_backup(h.bot, h.ctx, t0 + 30)
    await scheduler.daily_backup(h.bot, h.ctx, t0 + 1800)
    assert len([n for n, _ in h.session.calls if n == "SendDocument"]) == 1
    await scheduler.daily_backup(h.bot, h.ctx, t0 + scheduler.BACKUP_RETRY + 1)
    assert len([n for n, _ in h.session.calls if n == "SendDocument"]) == 2
    assert not h.ctx.settings.get("last_backup_ok")


# ---- bug 3: a group becoming a supergroup is not refused / left -------------------------------------------------------
async def test_supergroup_migration_member_update_does_not_make_the_bot_leave(h, monkeypatch):
    from test_groups import ADMIN, STRANGER, feed, gmsg, setup_group
    await setup_group(h)
    monkeypatch.setattr(greet, "JOIN_GRACE", 0.05)
    new_id = -100888
    bot_user = User(id=h.bot.id, is_bot=True, first_name="bot")
    upd = ChatMemberUpdated(chat=Chat(id=new_id, type="supergroup", title="Test Group"),
                            from_user=User(id=STRANGER, is_bot=False, first_name="s"), date=datetime.now(),
                            old_chat_member=ChatMemberLeft(user=bot_user), new_chat_member=ChatMemberMember(user=bot_user))
    await h.dp.feed_update(h.bot, Update(update_id=99001, my_chat_member=upd))      # arrives first
    await feed(h, gmsg(ADMIN, migrate_to_chat_id=new_id))                            # then the migration
    await asyncio.sleep(0.15)
    assert not [n for n, _ in h.session.calls if n == "LeaveChat"]
    assert await groups(h.ctx).known(new_id)


async def test_bot_added_by_a_stranger_through_member_update_still_leaves(h, monkeypatch):
    monkeypatch.setattr(greet, "JOIN_GRACE", 0.01)
    bot_user = User(id=h.bot.id, is_bot=True, first_name="bot")
    upd = ChatMemberUpdated(chat=Chat(id=-100444, type="supergroup", title="Spam"),
                            from_user=User(id=7777, is_bot=False, first_name="s"), date=datetime.now(),
                            old_chat_member=ChatMemberLeft(user=bot_user), new_chat_member=ChatMemberMember(user=bot_user))
    await h.dp.feed_update(h.bot, Update(update_id=99002, my_chat_member=upd))
    await asyncio.sleep(0.1)
    assert [d for n, d in h.session.calls if n == "LeaveChat" and d["chat_id"] == -100444]


# ---- bug 5: message ids of the old group are not moved to the new supergroup --------------------------------------
async def test_migration_drops_the_old_groups_tracked_messages(h):
    from test_groups import ADMIN, GROUP, feed, gmsg, setup_group
    await setup_group(h)
    await h.ctx.cleaner.track(GROUP, 12345, "notice", 60)
    await feed(h, gmsg(ADMIN, migrate_to_chat_id=-100888))
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM tracked WHERE chat_id IN (?, -100888)", (GROUP,))


# ---- bug 4: a failed update restores the backup only when the database structure changed -------------------------------
def test_schema_changed_tells_a_migrated_database_from_an_untouched_one(tmp_path):
    db = tmp_path / "live.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE users(id INTEGER)")
    con.execute("PRAGMA user_version=7")
    con.commit()
    con.close()
    backup = tools.backup(tmp_path / "bk", db)
    assert not tools.schema_changed(backup, db)
    con = sqlite3.connect(db)
    con.execute("PRAGMA user_version=8")                 # the new version migrated it
    con.commit()
    con.close()
    assert tools.schema_changed(backup, db)


# ---- 📒 moderation log channel ---------------------------------------------------------------------------------------
async def test_setlog_then_actions_are_written_to_the_log_channel(h):
    from test_groups import ADMIN, GROUP, MEMBER, say, setup_group
    await setup_group(h)
    admin_elsewhere(h, {LOG}, {ADMIN})
    await say(h, ADMIN, f"/setlog {LOG}")
    assert (await groups(h.ctx).conf(GROUP))["log_chat"] == LOG
    target = await say(h, MEMBER, "hello")
    h.session.calls.clear()
    await say(h, ADMIN, "/ban spam", reply_to=target)
    to_log = [d["text"] for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == LOG]
    assert to_log and "بن" in to_log[0] and str(MEMBER) in to_log[0] and "spam" in to_log[0]
    h.session.calls.clear()
    await say(h, ADMIN, "/warn rude", reply_to=target)
    assert [d for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == LOG and "اخطار" in d["text"]]
    await say(h, ADMIN, "/unsetlog")
    assert not (await groups(h.ctx).conf(GROUP))["log_chat"]
    h.session.calls.clear()
    await say(h, ADMIN, "/kick", reply_to=target)
    assert not [d for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == LOG]


async def test_setlog_needs_the_admin_to_be_an_admin_of_the_channel_too(h):
    from test_groups import ADMIN, GROUP, say, setup_group
    await setup_group(h)
    admin_elsewhere(h, {LOG}, set())                      # ADMIN is not an admin of the channel
    await say(h, ADMIN, f"/setlog {LOG}")
    assert not (await groups(h.ctx).conf(GROUP))["log_chat"]


async def test_flood_punishment_is_logged(h):
    from test_groups import GROUP, MEMBER, say, setup_group
    await setup_group(h)
    await groups(h.ctx).set(GROUP, flood_limit=3, log_chat=LOG, log_title="Log")
    for i in range(5):
        await say(h, MEMBER, f"msg {i}")
    assert [d for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == LOG and "فلود" in d["text"]]


async def test_a_broken_log_channel_is_left_alone_for_a_while(h):
    from test_groups import ADMIN, GROUP, MEMBER, say, setup_group
    await setup_group(h)
    await groups(h.ctx).set(GROUP, log_chat=LOG, log_title="Log")
    original = h.session.make_request
    tries = []

    async def refuse_log(bot, method, timeout=None):
        if type(method).__name__ == "SendMessage" and method.chat_id == LOG:
            from aiogram.exceptions import TelegramForbiddenError
            tries.append(1)
            raise TelegramForbiddenError(method, "Forbidden: bot is not a member of the channel chat")
        return await original(bot, method, timeout)

    target = await say(h, MEMBER, "hello")
    h.session.make_request = refuse_log
    await say(h, ADMIN, "/ban", reply_to=target)
    await say(h, ADMIN, "/unban", reply_to=target)
    assert len(tries) == 1                                 # the second entry is not even tried
    assert "کانال گزارش" in (await groups(h.ctx).conf(GROUP))["last_error"]


async def test_log_channel_from_the_panel(h):
    from test_groups import GROUP, setup_group
    await setup_group(h)
    await h.press(f"adm:g:{GROUP}", uid=OWNER)
    assert any(f"adm:glog:{GROUP}" == b.get("callback_data") for b in _buttons(h))
    await h.press(f"adm:glog:{GROUP}:set", uid=OWNER)
    await h.say(str(LOG), uid=OWNER)
    assert (await groups(h.ctx).conf(GROUP))["log_chat"] == LOG
    await h.press(f"adm:glog:{GROUP}:rm", uid=OWNER)
    assert not (await groups(h.ctx).conf(GROUP))["log_chat"]


def _buttons(h):
    for n, d in reversed(h.session.calls):
        if n in ("SendMessage", "EditMessageText") and d.get("reply_markup"):
            return [b for row in d["reply_markup"]["inline_keyboard"] for b in row]
    return []


# ---- 📋 copying a group's settings -----------------------------------------------------------------------------------
async def _second_group(h):
    g = groups(h.ctx)
    await g.register(OTHER, "Other", OWNER)
    await g.set(OTHER, locks=["link", "sticker"], captcha_on=True, warn_limit=2, log_chat=-100321)
    await h.ctx.db.execute("DELETE FROM group_blocklist WHERE chat_id=?", (OTHER,))
    await h.ctx.db.execute("INSERT INTO group_blocklist(chat_id, word) VALUES(?, 'تبلیغات')", (OTHER,))
    g.changed(OTHER)


async def test_copysettings_command_copies_settings_and_words_but_not_the_log_channel(h):
    from test_groups import ADMIN, GROUP, say, setup_group
    await setup_group(h)
    await _second_group(h)
    admin_elsewhere(h, {OTHER}, {ADMIN})
    await say(h, ADMIN, f"/copysettings {OTHER}")
    conf = await groups(h.ctx).conf(GROUP)
    assert conf["locks"] == ["link", "sticker"] and conf["captcha_on"] and conf["warn_limit"] == 2
    assert not conf["log_chat"]
    assert await groups(h.ctx).words(GROUP) == ["تبلیغات"]
    conf["locks"].append("photo")                           # the two groups don't share one list
    await groups(h.ctx).set(GROUP, locks=conf["locks"])
    assert (await groups(h.ctx).conf(OTHER))["locks"] == ["link", "sticker"]


async def test_copysettings_needs_admin_rights_in_the_source_group(h):
    from test_groups import ADMIN, GROUP, say, setup_group
    await setup_group(h)
    await _second_group(h)
    admin_elsewhere(h, {OTHER}, set())
    await say(h, ADMIN, f"/copysettings {OTHER}")
    assert not (await groups(h.ctx).conf(GROUP))["captcha_on"]


async def test_copy_settings_from_the_panel(h):
    from test_groups import GROUP, setup_group
    await setup_group(h)
    await _second_group(h)
    await h.press(f"adm:gcp:{GROUP}", uid=OWNER)
    assert any(b.get("callback_data") == f"adm:gcp:{GROUP}:{OTHER}" for b in _buttons(h))
    await h.press(f"adm:gcp:{GROUP}:{OTHER}", uid=OWNER)
    assert not (await groups(h.ctx).conf(GROUP))["captcha_on"]          # asks first
    await h.press(f"adm:gcp:{GROUP}:{OTHER}:ok", uid=OWNER)
    assert (await groups(h.ctx).conf(GROUP))["captcha_on"]


# ---- 📢 broadcast: audience, schedule, progress ----------------------------------------------------------------------
async def _users(h):
    now = int(time.time())
    for uid, seen in ((11, now), (12, now - 10 * 86400), (13, now - 40 * 86400)):
        await h.ctx.db.execute("INSERT INTO users(id, first_name, created_at, last_seen) VALUES(?,?,?,?) "
                               "ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen", (uid, "u", seen, seen))


async def _wait_broadcast():
    """Until the sending task has ended: RUNNING goes off just before the final report is written."""
    tasks = [t for t in asyncio.all_tasks() if t.get_name() == "broadcast"]
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks), 5)


async def test_broadcast_to_recently_active_users_only(h, monkeypatch):
    monkeypatch.setattr(broadcast_ui, "SEND_DELAY", 0)
    await _users(h)
    await h.press("adm:bc", uid=OWNER)
    await h.say("خبر", uid=OWNER)
    await h.press("bc:aud", uid=OWNER)                        # all -> 30 days
    await h.press("bc:aud", uid=OWNER)                        # 30 -> 7 days
    assert "۷ روز" in h.screen()[0]
    h.session.calls.clear()
    await h.press("bc:go", uid=OWNER)
    await _wait_broadcast()
    targets = {d["chat_id"] for n, d in h.session.calls if n == "CopyMessage"}
    assert 11 in targets and not targets & {12, 13}


async def test_scheduled_broadcast_waits_for_its_time_and_can_be_cancelled(h, monkeypatch):
    monkeypatch.setattr(broadcast_ui, "SEND_DELAY", 0)
    await _users(h)
    await h.press("adm:bc", uid=OWNER)
    await h.say("بعداً", uid=OWNER)
    await h.press("bc:sch", uid=OWNER)
    await h.press("bc:at:3", uid=OWNER)
    sch = h.ctx.settings.get("bc_scheduled")
    assert sch and sch["at"] > time.time() + 3 * 3600 - 60
    h.session.calls.clear()
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()))               # too early
    assert not [n for n, _ in h.session.calls if n == "CopyMessage"]
    await h.press("adm:bc", uid=OWNER)                                     # the waiting one is shown
    assert "زمان‌بندی" in h.screen()[0]
    await scheduler.tick(h.bot, h.ctx, now=sch["at"] + 1)                  # its time
    await _wait_broadcast()
    assert {11, 12, 13} <= {d["chat_id"] for n, d in h.session.calls if n == "CopyMessage"}
    assert not h.ctx.settings.get("bc_scheduled")
    # schedule another and cancel it
    await h.press("adm:bc:new", uid=OWNER)
    await h.say("لغو", uid=OWNER)
    await h.press("bc:sch", uid=OWNER)
    await h.press("bc:at:1", uid=OWNER)
    await h.press("bc:unsch", uid=OWNER)
    assert not h.ctx.settings.get("bc_scheduled")


def test_typed_broadcast_time_is_the_next_such_moment():
    tz = ZoneInfo("Asia/Tehran")
    now = int(datetime(2026, 12, 15, 20, 0, tzinfo=tz).timestamp())
    assert broadcast_ui.next_time("21:30", tz, now) == int(datetime(2026, 12, 15, 21, 30, tzinfo=tz).timestamp())
    assert broadcast_ui.next_time("۰۸:۰۵", tz, now) == int(datetime(2026, 12, 16, 8, 5, tzinfo=tz).timestamp())
    assert broadcast_ui.next_time("25:00", tz, now) is None
    assert broadcast_ui.next_time("فردا", tz, now) is None


async def test_broadcast_progress_is_shown_on_the_status_message(h, monkeypatch):
    monkeypatch.setattr(broadcast_ui, "SEND_DELAY", 0)
    monkeypatch.setattr(broadcast_ui, "PROGRESS_EVERY", 0)
    await _users(h)
    await h.press("adm:bc", uid=OWNER)
    await h.say("خبر", uid=OWNER)
    await h.press("bc:go", uid=OWNER)
    await _wait_broadcast()
    edits = [d["text"] for n, d in h.session.calls if n == "EditMessageText"]
    assert any("در حال ارسال همگانی" in t and "%" in t for t in edits)
    assert "ارسال همگانی تمام شد" in edits[-1]


# ---- health page and CSV ----------------------------------------------------------------------------------------------
async def test_health_page_shows_backup_scheduler_captchas_and_broadcast(h):
    await scheduler.tick(h.bot, h.ctx)
    text = await health_text(h.ctx)
    for part in ("بکاپ روزانه", "زمان‌بند", "کپچاهای در انتظار", "ارسال همگانی"):
        assert part in text


async def test_large_csv_is_sent_compressed(h, monkeypatch):
    from mcmanagerbot.services import backup
    for uid in range(100, 400):
        await h.ctx.db.execute("INSERT INTO users(id, first_name, created_at, last_seen) VALUES(?,?,?,?)",
                               (uid, "کاربر" * 5, 1, 1))
    monkeypatch.setattr(backup, "TG_LIMIT", 4000)
    data, name = await build_csv(h.ctx, "users")
    assert name.endswith(".csv.gz") and data[:2] == b"\x1f\x8b"
    monkeypatch.setattr(backup, "TG_LIMIT", 10)
    data, _ = await build_csv(h.ctx, "users")
    assert data is None


async def test_bot_refused_by_the_service_message_is_not_announced_twice(h, monkeypatch):
    from test_groups import feed, gmsg
    monkeypatch.setattr(greet, "JOIN_GRACE", 0.05)
    original = h.session.make_request
    left: set[int] = set()

    async def track_leaving(bot, method, timeout=None):
        name = type(method).__name__
        if name == "LeaveChat":
            left.add(method.chat_id)
        if name == "GetChatMember" and method.user_id == bot.id and method.chat_id in left:
            h.session.calls.append((name, {}))
            return ChatMemberLeft(user=User(id=bot.id, is_bot=True, first_name="bot"))
        return await original(bot, method, timeout)

    h.session.make_request = track_leaving
    chat = Chat(id=-100777, type="supergroup", title="Test Group")
    bot_user = User(id=h.bot.id, is_bot=True, first_name="bot")
    upd = ChatMemberUpdated(chat=chat, from_user=User(id=7777, is_bot=False, first_name="s"), date=datetime.now(),
                            old_chat_member=ChatMemberLeft(user=bot_user), new_chat_member=ChatMemberMember(user=bot_user))
    await h.dp.feed_update(h.bot, Update(update_id=99003, my_chat_member=upd))
    await feed(h, gmsg(7777, new_chat_members=[bot_user]))                  # refused right away
    left_upd = upd.model_copy(update={"old_chat_member": ChatMemberMember(user=bot_user),
                                      "new_chat_member": ChatMemberLeft(user=bot_user)})
    await h.dp.feed_update(h.bot, Update(update_id=99004, my_chat_member=left_upd))
    await asyncio.sleep(0.15)
    told = [d for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == OWNER and "خارج شد" in d["text"]]
    assert len(told) == 1
