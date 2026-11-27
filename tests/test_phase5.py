import asyncio

from conftest import OWNER, USER
from mcmanagerbot.handlers.admin import broadcast_ui
from mcmanagerbot.services import scheduler
from mcmanagerbot.handlers.admin.stats_ui import stats_text
from test_phase3 import setup_shop

APPROVER = 4004


def calls(h, name):
    return [d for n, d in h.session.calls if n == name]


async def test_stats_revenue_and_counts(h):
    await setup_shop(h)
    await h.press("ads:days:7")
    await h.press("ads:paid:1")
    await h.say("receipt-123456")
    await h.press("ord:ok:1", uid=OWNER)
    txt = await stats_text(h.ctx)
    assert "کل: <b>12.6$</b>" in txt and "منتظر متن تبلیغ: 1" in txt
    await h.press("adm:stats", uid=OWNER)
    assert "آمار" in h.screen()[0]


async def test_roles_see_only_their_sections(h):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'approver', 0)", (APPROVER,))
    await h.say("/admin", uid=APPROVER)
    cbs = [b[1] for r in h.screen()[1] for b in r]
    assert "adm:ord" in cbs and "adm:stats" in cbs
    assert not any(c.startswith("adm:c:") for c in cbs)            # approver: only orders & stats
    await h.press("adm:bk", uid=APPROVER)
    await h.press("adm:bc", uid=APPROVER)
    await h.press("adm:c:sys", uid=APPROVER)
    assert not calls(h, "SendDocument")
    await h.say("/admin", uid=OWNER)
    await h.press("adm:c:people", uid=OWNER)
    assert {"adm:usr", "adm:ad", "adm:bc"} <= {b[1] for r in h.screen()[1] for b in r}
    await h.press("adm:c:sys", uid=OWNER)
    assert {"adm:bk", "adm:log", "adm:st:tz"} <= {b[1] for r in h.screen()[1] for b in r}
    # a plain admin (no "admins"/"backup" permission) does not see those entries
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(5005, 'admin', 0)")
    await h.press("adm:c:people", uid=5005)
    cb2 = {b[1] for r in h.screen()[1] for b in r}
    assert "adm:ad" not in cb2 and "adm:usr" in cb2
    await h.press("adm:c:sys", uid=5005)
    assert "adm:bk" not in {b[1] for r in h.screen()[1] for b in r}


async def test_user_search_and_ban(h):
    await h.say("/start")                      # registers USER
    await h.press("adm:usr", uid=OWNER)
    await h.press("usr:search", uid=OWNER)
    await h.say("U2002", uid=OWNER)
    assert f"usr:{USER}" in str(h.screen()[1])
    await h.press(f"usr:{USER}:ban", uid=OWNER)
    await h.say("/start")
    assert "محدود" in h.screen()[0]
    await h.press(f"usr:{USER}:ban", uid=OWNER)
    await h.say("/start")
    assert "خوش آمدید" in h.screen()[0]
    # admins cannot be banned
    await h.press(f"usr:{OWNER}:ban", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT banned FROM users WHERE id=?", (OWNER,), 0) == 0


async def test_direct_message_to_user(h):
    await h.say("/start")
    await h.press(f"usr:{USER}:msg", uid=OWNER)
    await h.say("<سلام> از ادمین", uid=OWNER)
    assert any(d["chat_id"] == USER and "سلام" in d["text"] for d in calls(h, "SendMessage"))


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
