"""Roles, statistics, user directory, broadcast and backups."""
import asyncio

from conftest import OWNER, USER
from helpers import calls, callbacks
from mcmanagerbot.handlers.admin import broadcast_ui
from mcmanagerbot.handlers.admin.stats_ui import stats_text
from mcmanagerbot.services import scheduler

APPROVER = 4004


async def test_stats_count_conversations_and_donations(h):
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    await h.say("باگ")
    await h.press("pay:amt:10")
    await h.press("pay:paid:1")
    await h.say("hash-123456")
    await h.press("prq:ok:1", uid=OWNER)
    txt = await stats_text(h.ctx)
    assert "🐞 گزارش باگ: 1 / 0 / 0" in txt and "کل: 10$" in txt
    await h.press("adm:stats", uid=OWNER)
    assert "آمار" in h.screen()[0]


async def test_roles_see_only_their_sections(h):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'approver', 0)", (APPROVER,))
    await h.say("/admin", uid=APPROVER)
    cbs = callbacks(h)
    assert "adm:pq:h" in cbs and "adm:stats" in cbs and "adm:c:pay" in cbs
    assert not {"adm:c:sys", "adm:c:look", "adm:c:people", "adm:c:join", "tka:k:bug"} & set(cbs)
    await h.press("adm:bk", uid=APPROVER)
    await h.press("adm:bc", uid=APPROVER)
    await h.press("adm:c:sys", uid=APPROVER)
    assert not calls(h, "SendDocument")
    await h.press("adm:c:people", uid=OWNER)
    assert {"adm:usr", "adm:ad", "adm:bc"} <= set(callbacks(h))
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(5005, 'admin', 0)")
    await h.press("adm:c:people", uid=5005)
    assert "adm:ad" not in callbacks(h) and "adm:usr" in callbacks(h)
    await h.press("adm:c:sys", uid=5005)
    assert "adm:bk" not in callbacks(h)


async def test_user_search_and_ban(h):
    await h.say("/start")
    await h.press("adm:usr", uid=OWNER)
    await h.press("usr:search", uid=OWNER)
    await h.say("U2002", uid=OWNER)
    assert f"usr:{USER}:s" in callbacks(h)
    await h.press(f"usr:{USER}:s", uid=OWNER)
    assert "usr:search" in callbacks(h)                           # back = the search it came from
    await h.press(f"usr:{USER}:ban:s", uid=OWNER)
    await h.say("/start")
    assert "محدود" in h.screen()[0]
    await h.press(f"usr:{USER}:ban", uid=OWNER)
    await h.say("/start")
    assert "خوش آمدید" in h.screen()[0]
    await h.press(f"usr:{OWNER}:ban", uid=OWNER)                  # admins cannot be banned
    assert await h.ctx.db.scalar("SELECT banned FROM users WHERE id=?", (OWNER,), 0) == 0


async def test_broadcast_copy_to_all_and_marks_blocked(h, monkeypatch):
    monkeypatch.setattr(broadcast_ui, "SEND_DELAY", 0)
    for uid in (11, 12, 13):
        await h.say("/start", uid=uid)
    await h.ctx.db.execute("UPDATE users SET banned=1 WHERE id=13")
    await h.press("adm:bc", uid=OWNER)
    await h.say("اطلاعیه مهم", uid=OWNER)
    await h.press("bc:go", uid=OWNER)
    for _ in range(50):
        if not broadcast_ui.RUNNING["on"]:
            break
        await asyncio.sleep(0.01)
    targets = {d["chat_id"] for d in calls(h, "CopyMessage")}
    assert {11, 12} <= targets and 13 not in targets
    assert "ارسال همگانی تمام شد" in h.screen()[0]


async def test_daily_backup_sent_once_to_owner(h):
    await scheduler.tick(h.bot, h.ctx, now=1_000_000)
    docs = calls(h, "SendDocument")
    assert len(docs) == 1 and docs[0]["chat_id"] == OWNER
    await scheduler.tick(h.bot, h.ctx, now=1_000_000 + 3600)
    assert len(calls(h, "SendDocument")) == 1
    await scheduler.tick(h.bot, h.ctx, now=1_000_000 + 86401)
    assert len(calls(h, "SendDocument")) == 2


async def test_manual_backup_and_audit_log(h):
    await h.press("adm:bk:now", uid=OWNER)
    assert calls(h, "SendDocument")
    await h.press("adm:log", uid=OWNER)
    assert "backup_download" in h.screen()[0]
