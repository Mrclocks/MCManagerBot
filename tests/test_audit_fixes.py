"""Regression tests for security, logic, concurrency and UX fixes from the full code audit."""
from datetime import datetime
import time

import pytest
from aiogram.types import Chat, ChatMemberLeft, ChatMemberMember, ChatMemberUpdated, Update, User

from conftest import OWNER, USER
from helpers import back_of, calls, callbacks
from mcmanagerbot.core.htmlutil import esc_attr, is_tg_html, strip_blockquote
from mcmanagerbot.core.utils import parse_number
from mcmanagerbot.github.poller import gh_time
from mcmanagerbot.group import common, greet, protect
from mcmanagerbot.group.common import rough_duration
from mcmanagerbot.handlers.admin.stats_ui import _csv_safe, build_csv
from mcmanagerbot.services import force_join, tickets


@pytest.fixture(autouse=True)
def _clean_group_caches():
    common.forget_admins()
    protect._flood.clear()
    protect._media_groups.clear()
    greet._recent.clear()
    yield
    common.forget_admins()
    protect._flood.clear()
    protect._media_groups.clear()
    greet._recent.clear()


def test_parse_number_keeps_decimal_commas_and_rejects_non_finite():
    assert parse_number("0,125") == 0.125
    assert parse_number("1,500") == parse_number("۱٬۵۰۰") == 1500      # three digits after a comma: thousands
    assert parse_number("12,5") == 12.5
    assert parse_number("۱۲٫۵") == 12.5
    assert parse_number("12.5") == 12.5
    assert parse_number("1,000,000") == 1_000_000
    assert parse_number("1,500.50") == 1500.5
    assert parse_number("1,50,000") is None
    assert parse_number("inf") is None
    assert parse_number("nan") is None
    assert parse_number("-5") is None


def test_csv_formula_injection_is_neutralized():
    for evil in ("=CMD|' /C calc'!A0", "+1+1", "-2+3", "@SUM(1,2)", " =HYPERLINK()", "\t=1", "\r=1"):
        safe = _csv_safe(evil)
        assert isinstance(safe, str) and safe.startswith("'")
    assert _csv_safe("Ali") == "Ali"
    assert _csv_safe(12345) == 12345


def test_strip_blockquote_and_esc_attr():
    nested = "<blockquote>نقل قول</blockquote> متن <b>مهم</b>"
    cleaned = strip_blockquote(nested)
    assert "blockquote" not in cleaned
    assert is_tg_html(f"<blockquote>{cleaned}</blockquote>")
    assert "&quot;" in esc_attr('a"b')


def test_gh_time_handles_utc_and_numeric_offset():
    assert gh_time("2026-12-31T00:00:00Z") > 0
    assert gh_time("2026-12-31 00:00:00 UTC") == gh_time("2026-12-31T00:00:00Z")
    assert gh_time("2026-12-31 00:00:00 +0000") == gh_time("2026-12-31T00:00:00Z")


def test_rough_duration_exact_hour_and_valid_link():
    assert rough_duration(3600) == "1 ساعت"
    assert force_join.valid_link("https://t.me/MrClockHub") is True
    assert force_join.valid_link("https://t.me/") is False
    assert force_join.valid_link("https://t.me/a b") is False


async def test_bug_autoclose_handles_null_stage(h):
    old_ts = int(time.time()) - 10 * 86400
    tid_null = await tickets.create(h.ctx, USER, "bug", "bot", "باگ بدون استیج", status="answered")
    tid_fix = await tickets.create(h.ctx, USER, "bug", "bot", "باگ در حال رفع", status="answered")
    await h.ctx.db.execute("UPDATE tickets SET updated_at=? WHERE id IN (?,?)", (old_ts, tid_null, tid_fix))
    await h.ctx.db.execute("UPDATE tickets SET stage='fixing' WHERE id=?", (tid_fix,))
    await tickets.autoclose(h.bot, h.ctx)
    r_null = await tickets.get(h.ctx, tid_null)
    r_fix = await tickets.get(h.ctx, tid_fix)
    assert r_null["reminded_at"] is not None
    assert r_fix["reminded_at"] is None


async def test_rate_limit_blocks_non_member_flood_before_force_join(h):
    h.session.member_status[USER] = "left"
    await h.ctx.settings.set("msg_rate_limit", 3)
    for _ in range(7):
        await h.say("سلام")
    checks = [d for d in calls(h, "GetChatMember") if d.get("user_id") == USER]
    assert len(checks) <= 3


async def test_captcha_cannot_be_bypassed_by_wrong_answer_and_rejoin(h):
    from test_groups import ADMIN, feed, gmsg, last_markup, press_group, say, setup_group
    await setup_group(h)
    await say(h, ADMIN, "/captcha on")
    newcomer = User(id=7777, is_bot=False, first_name="Spammer")
    await feed(h, gmsg(7777, new_chat_members=[newcomer]))
    ans = await h.ctx.db.scalar("SELECT answer FROM group_captcha WHERE user_id=7777")
    wrong = next(b["callback_data"] for b in last_markup(h) if b["callback_data"] != f"gcap:7777:{ans}")
    await press_group(h, 7777, wrong)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha WHERE user_id=7777") == 0
    await feed(h, gmsg(7777, new_chat_members=[newcomer]))
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM group_captcha WHERE user_id=7777") == 1


async def test_explicit_username_beats_replied_reporter(h):
    from test_groups import ADMIN, GROUP, MEMBER, say, setup_group
    await setup_group(h)
    await h.ctx.db.execute(
        "INSERT INTO group_members(chat_id, user_id, username, first_name, last_seen) VALUES(?,?,?,?,?)",
        (GROUP, 8888, "user8888", "Spammer", 100),
    )
    report_msg = await say(h, MEMBER, "این یارو اسپمره")
    # Admin replies to reporter and writes /ban @user8888 -> must ban 8888, NOT reporter (MEMBER)
    await say(h, ADMIN, "/ban @user8888", reply_to=report_msg)
    banned = [d["user_id"] for d in calls(h, "BanChatMember")]
    assert 8888 in banned and MEMBER not in banned


async def test_bot_added_by_both_service_and_my_chat_member_registers_once(h):
    from test_groups import GROUP, feed, gmsg, install_admins
    install_admins(h, {})
    bot_user = User(id=h.bot.id, is_bot=True, first_name="bot")
    owner_user = User(id=OWNER, is_bot=False, first_name="Owner")
    chat = Chat(id=GROUP, type="supergroup", title="Test Group")
    upd = ChatMemberUpdated(
        chat=chat, from_user=owner_user, date=datetime.now(),
        old_chat_member=ChatMemberLeft(user=bot_user),
        new_chat_member=ChatMemberMember(user=bot_user),
    )
    await h.dp.feed_update(h.bot, Update(update_id=9001, my_chat_member=upd))
    await feed(h, gmsg(OWNER, new_chat_members=[bot_user]))
    owner_msgs = [d for d in calls(h, "SendMessage") if d.get("chat_id") == OWNER and "اضافه شد" in d.get("text", "")]
    assert len(owner_msgs) == 1
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM audit_log WHERE action='group_add'") == 1


async def test_channel_flood_respects_flood_mode(h):
    from test_groups import GROUP, MEMBER, say, setup_group
    from mcmanagerbot.group.common import groups
    await setup_group(h)
    await groups(h.ctx).set(GROUP, flood_limit=3, flood_mode="mute")
    ch = Chat(id=-100555, type="channel", title="News")
    for _ in range(4):
        await say(h, MEMBER, "hi", sender_chat=ch)
    assert calls(h, "DeleteMessage")
    assert not calls(h, "BanChatSenderChat")


async def test_health_and_csv_export_with_safe_back_and_formula_neutralization(h):
    await h.ctx.db.execute(
        "INSERT INTO users(id, username, first_name, created_at, last_seen) VALUES(9090, '=evil', '+BadName', 100, 200)")
    data, _ = await build_csv(h.ctx, "users")
    text_csv = data.decode("utf-8-sig")
    assert "'=evil" in text_csv and "'+BadName" in text_csv
    await h.say("/health", uid=OWNER)
    assert "سلامت سیستم" in h.screen()[0]
    await h.press("adm:csv", uid=OWNER)
    assert {"adm:csv:pay", "adm:csv:users"} <= set(callbacks(h))
    assert back_of(h) == "adm:stats"
    before = len(calls(h, "SendDocument"))
    await h.press("adm:csv:pay", uid=OWNER)
    assert len(calls(h, "SendDocument")) == before + 1
    assert back_of(h) == "adm:csv"
