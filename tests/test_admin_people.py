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
    assert "adm:in" in cbs and "adm:pq:h" in cbs and "adm:stats" in cbs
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
    await h.press(f"usr:{USER}:ban", uid=OWNER)                   # an old "ban" button / a second admin: still banned
    assert await h.ctx.db.scalar("SELECT banned FROM users WHERE id=?", (USER,)) == 1
    await h.press(f"usr:{USER}", uid=OWNER)
    assert f"usr:{USER}:unban" in callbacks(h) and f"usr:{USER}:ban" not in callbacks(h)
    await h.press(f"usr:{USER}:unban", uid=OWNER)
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


async def test_a_payment_reviewer_sees_the_profile_but_cannot_act(h):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'approver', 0)", (APPROVER,))
    await h.say("/start")
    await h.press(f"usr:{USER}:p1", uid=APPROVER)                 # the "👤 profile" button of a receipt card
    assert f"<code>{USER}</code>" in h.screen()[0]
    assert not [c for c in callbacks(h) if c.startswith(f"usr:{USER}:")]
    await h.press(f"usr:{USER}:ban", uid=APPROVER)
    assert await h.ctx.db.scalar("SELECT banned FROM users WHERE id=?", (USER,)) == 0
    await h.press("usr:search", uid=APPROVER)
    assert "آیدی عددی، یوزرنیم" not in h.screen()[0]


async def test_the_configured_owner_replaces_an_old_owner(h, tmp_path):
    from mcmanagerbot.context import set_config_owner
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(7007, 'owner', 0)")
    await set_config_owner(h.ctx, OWNER)                          # (what every start does with OWNER_ID)
    assert await h.ctx.role_of(7007) is None and await h.ctx.role_of(OWNER) == "owner"
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM audit_log WHERE action='owner_revoked' AND detail='7007'") == 1


async def test_an_owner_can_remove_another_owner_but_not_themselves_or_the_configured_one(h):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(7007, 'owner', 0)")
    await h.press("adm:ad:7007", uid=OWNER)
    assert "adm:ad:7007:del" in callbacks(h)
    await h.press(f"adm:ad:{OWNER}", uid=7007)                    # OWNER_ID's owner: untouchable
    assert not [c for c in callbacks(h) if c.startswith(f"adm:ad:{OWNER}:")]
    await h.press(f"adm:ad:{OWNER}:delok", uid=7007)
    assert await h.ctx.role_of(OWNER) == "owner"
    await h.press("adm:ad:7007:delok", uid=7007)                  # nobody removes themselves
    assert await h.ctx.role_of(7007) == "owner"
    await h.press("adm:ad:7007:delok", uid=OWNER)
    assert await h.ctx.role_of(7007) is None


async def test_claim_is_atomic_and_works_for_an_existing_admin(h):
    await h.ctx.db.execute("DELETE FROM admins")
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(5005, 'admin', 0)")
    await h.say("/claim wrong", uid=5005)
    assert await h.ctx.role_of(5005) == "admin"
    await h.say("/claim ۱۲۳", uid=5005)                            # (non-ASCII used to raise in compare_digest)
    await h.say("/claim secret", uid=5005)
    assert await h.ctx.role_of(5005) == "owner"
    await h.say("/claim secret", uid=6006)
    assert await h.ctx.role_of(6006) is None


async def test_adding_an_admin_ignores_odd_digits(h):
    await h.press("adm:adnew", uid=OWNER)
    await h.say("²³", uid=OWNER)                                   # isdigit() is True, int() used to crash
    assert "آیدی معتبر" in str(calls(h, "SendMessage")[-3:])
