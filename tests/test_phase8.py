"""Review fixes + new features: txid de-duplication, unique amounts, race-free review, archive snapshot,
edit detection, missing ads, resilient scheduler, 48h-aware clean-up, persistent FSM, support / service tickets,
default menu & layout, health checks, permissions."""
import sqlite3
import time
from datetime import datetime

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Chat, Message, Update, User

from conftest import OWNER, USER
from mcmanagerbot.db import Database
from mcmanagerbot.migrations import MIGRATIONS
from mcmanagerbot.services import chains, health, orders, scheduler
from test_phase3 import setup_shop
from test_phase4 import calls, send_ad, to_awaiting_ad
from test_phase6 import TX, bsc_http, prepare

ADMIN2 = 3003
ARCHIVE = -2000


def flat(rows):
    return [b for r in rows for b in r]


async def feed(h, msg=None, edited=None):
    return await h.dp.feed_update(h.bot, Update(update_id=next(h._uid), message=msg, edited_message=edited))


def text_msg(h, text, uid=USER, mid=None, chat_id=None, chat_type="private"):
    return Message(message_id=mid or next(h._uid), date=datetime.now(), text=text,
                   chat=Chat(id=chat_id or uid, type=chat_type, title="G" if chat_type != "private" else None),
                   from_user=User(id=uid, is_bot=False, first_name=f"U{uid}"))


# ---------------------------------------------------------------- payments ----
async def test_same_txid_cannot_pay_two_orders(h):
    await prepare(h, "auto", bsc_http())
    await h.say("0x" + TX)
    assert (await orders.get(h.ctx, 1))["status"] == "awaiting_ad"
    await h.press("ads:days:7")
    await h.press("ads:paid:2")
    o2 = await orders.get(h.ctx, 2)
    chains.HTTP = bsc_http(amount=o2["total"])
    await h.say("paid: " + TX.upper() + " thanks")            # same hash, other spelling
    o2 = await orders.get(h.ctx, 2)
    assert o2["status"] == "pending_review" and o2["verify_status"] == "fail" and "#1" in o2["verify_note"]
    card = [d for n, d in h.session.calls if n in ("SendMessage", "EditMessageText") and d.get("chat_id") == OWNER][-1]
    assert "TXID" in card["text"] and "#1" in card["text"]


async def test_manual_approval_of_a_reused_txid_is_blocked(h):
    await prepare(h, "manual", bsc_http())
    await h.say("0x" + TX)
    await h.press("ord:ok:1", uid=OWNER)
    await h.press("ads:days:7")
    await h.press("ads:paid:2")
    await h.say("0x" + TX)
    await h.press("ord:ok:2", uid=OWNER)
    assert (await orders.get(h.ctx, 2))["status"] == "pending_review"
    alert = [d for n, d in h.session.calls if n == "AnswerCallbackQuery" and d.get("text")][-1]["text"]
    assert "#1" in alert


async def test_unique_amounts_and_exact_match(h):
    await setup_shop(h)
    await h.press("ads:days:7")
    await h.press("ads:days:7", uid=OWNER)
    t1, t2 = (await orders.get(h.ctx, 1))["total"], (await orders.get(h.ctx, 2))["total"]
    assert t1 == 12.6 and t2 == 12.61                         # the second buyer gets a different amount
    await h.press("ads:inv:2", uid=OWNER)
    assert "12.61" in h.screen()[0] and "سنت" in h.screen()[0]
    # someone else's payment (12.60) can't auto-approve order #2
    await h.ctx.db.execute("UPDATE wallets SET address=?, chain='bsc_usdt'", ("0xABCDEF1234567890ABCDEF1234567890ABCDEF12",))
    await h.ctx.settings.set("payment_mode", "auto")
    chains.HTTP = bsc_http(amount=12.6)
    await h.press("ads:paid:2", uid=OWNER)
    await h.say("0x" + TX, uid=OWNER)
    o = await orders.get(h.ctx, 2)
    assert o["status"] == "pending_review" and o["verify_status"] == "check"


async def test_bare_bsc_hash_is_checked_on_bsc_too(h):
    await prepare(h, "auto", bsc_http())                      # only a BEP20 wallet exists
    await h.say(TX)                                           # no 0x prefix -> looked like TRON before
    assert (await orders.get(h.ctx, 1))["status"] == "awaiting_ad"


# ---------------------------------------------------------- publishing flow ----
async def test_manual_review_goes_straight_to_review_and_scheduler_never_publishes(h):
    await to_awaiting_ad(h)
    await h.ctx.settings.set("publish_approval", "manual")
    await send_ad(h, "ad")
    await h.press("ads:go:1")
    assert (await orders.get(h.ctx, 1))["status"] == "ad_review"
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()) + 3600)
    assert (await orders.get(h.ctx, 1))["status"] == "ad_review"
    assert not [d for d in calls(h, "ForwardMessages") if d["chat_id"] == -100]


async def test_archive_snapshot_freezes_the_ad_and_cleans_the_buyer_chat(h):
    await to_awaiting_ad(h)
    await h.ctx.settings.set("archive_chat_id", ARCHIVE)
    await send_ad(h, "ad one", "ad two")
    src = [r["message_id"] for r in await h.ctx.db.fetchall("SELECT message_id FROM ad_sources")]
    await h.press("ads:go:1")
    fwd = calls(h, "ForwardMessages")
    assert fwd[0]["chat_id"] == ARCHIVE and fwd[0]["from_chat_id"] == USER and fwd[0]["message_ids"] == src
    assert fwd[1]["chat_id"] == -100 and fwd[1]["from_chat_id"] == ARCHIVE      # published FROM the archive
    deleted = {m for d in calls(h, "DeleteMessages") if d["chat_id"] == USER for m in d["message_ids"]}
    assert set(src) <= deleted                                                  # buyer chat tidied
    assert not [d for d in calls(h, "DeleteMessages") if d["chat_id"] == ARCHIVE]   # archive keeps its copies
    assert (await orders.get(h.ctx, 1))["status"] == "active"


async def test_archive_unreachable_falls_back_to_buyer_chat(h):
    await to_awaiting_ad(h)
    await h.ctx.settings.set("archive_chat_id", ARCHIVE)
    await send_ad(h, "ad")
    orig = h.session.make_request

    async def failing(bot, method, timeout=None):
        if getattr(method, "chat_id", None) == ARCHIVE:
            raise TelegramBadRequest(method, "chat not found")
        return await orig(bot, method, timeout)
    h.session.make_request = failing
    await h.press("ads:go:1")
    assert (await orders.get(h.ctx, 1))["status"] == "active"
    assert any("آرشیو" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == OWNER)


async def test_edit_during_review_restarts_review(h):
    await to_awaiting_ad(h)
    await h.ctx.settings.set("publish_approval", "manual")
    await h.press("ads:ad:1")
    m = text_msg(h, "original ad")
    await feed(h, msg=m)
    await h.press("ads:go:1")
    await feed(h, edited=text_msg(h, "EDITED ad", mid=m.message_id))
    o = await orders.get(h.ctx, 1)
    assert o["ad_rev"] == 1
    assert any("ویرایش" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == OWNER)
    await h.press("ord:pub:1:0", uid=OWNER)                   # stale preview button
    assert (await orders.get(h.ctx, 1))["status"] == "ad_review"
    await h.press("ord:pub:1:1", uid=OWNER)                   # the new version
    assert (await orders.get(h.ctx, 1))["status"] == "active"


async def test_deleted_ad_messages_send_order_back_to_the_buyer(h):
    await to_awaiting_ad(h)
    await send_ad(h, "ad")
    orig = h.session.make_request

    async def empty_forward(bot, method, timeout=None):
        if type(method).__name__ == "ForwardMessages":
            return []
        return await orig(bot, method, timeout)
    h.session.make_request = empty_forward
    await h.press("ads:go:1")
    o = await orders.get(h.ctx, 1)
    assert o["status"] == "awaiting_ad" and not await h.ctx.db.fetchone("SELECT 1 FROM publications")
    text, rows = h.screen()
    assert "پیدا نشد" in text and any(b[1] == "ads:ad:1" for b in flat(rows))


# --------------------------------------------------------------- scheduler ----
async def test_one_failing_step_does_not_stop_ad_removal(h, monkeypatch):
    await to_awaiting_ad(h, days=1)
    await send_ad(h, "ad")
    await h.press("ads:go:1")

    async def boom(*a, **k):
        raise RuntimeError("backup disk full")
    monkeypatch.setattr(scheduler, "STEPS", tuple((n, boom if n in ("backup", "cleanup") else f)
                                                  for n, f in scheduler.STEPS))
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()) + 2 * 86400)
    assert (await orders.get(h.ctx, 1))["status"] == "finished"


async def test_send_never_raises_for_unreachable_users(h):
    from mcmanagerbot.ui import send
    orig = h.session.make_request

    async def gone(bot, method, timeout=None):
        if type(method).__name__ == "SendMessage" and method.chat_id == 777:
            raise TelegramBadRequest(method, "chat not found")
        return await orig(bot, method, timeout)
    h.session.make_request = gone
    assert await send(h.bot, 777, "hi") is None


async def test_awaiting_ad_nudge_once(h):
    await to_awaiting_ad(h)
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()) + 25 * 3600)
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()) + 50 * 3600)
    nudges = [d for d in calls(h, "SendMessage") if d["chat_id"] == USER and "هنوز تبلیغ" in d["text"]]
    assert len(nudges) == 1


# ---------------------------------------------------------------- clean-up ----
async def test_notice_lifetime_capped_and_old_screens_stripped_not_deleted(h):
    c = h.ctx.cleaner
    await c.track(USER, 500, "notice", ttl=7 * 86400)
    row = await h.ctx.db.fetchone("SELECT * FROM tracked WHERE message_id=500")
    assert row["delete_after"] - row["created_at"] <= 47 * 3600
    old = int(time.time()) - 3 * 86400
    await h.ctx.db.execute("INSERT INTO tracked(chat_id, message_id, kind, created_at) VALUES(?,?,'screen',?)",
                           (USER, 600, old))
    await h.say("/start")
    stripped = [d for d in calls(h, "EditMessageReplyMarkup") if d["chat_id"] == USER]
    assert any(d["message_id"] == 600 for d in stripped)
    assert not any(600 in d["message_ids"] for d in calls(h, "DeleteMessages"))


async def test_kept_messages_are_not_overwritten_by_button_presses(h):
    await h.ctx.cleaner.keep(USER, 7)                           # the harness presses buttons on message 7
    n_edits = len(calls(h, "EditMessageText"))
    await h.press("menu:home")
    assert len(calls(h, "EditMessageText")) == n_edits         # sent a fresh screen instead of editing it


async def test_inputs_cleanup_can_be_switched_off(h):
    await h.ctx.settings.set("cleanup_inputs", False)
    await h.say("/start")
    assert not [d for d in calls(h, "DeleteMessages") if 1 in d["message_ids"]]


# ---------------------------------------------------------------- FSM storage ----
async def test_state_survives_a_restart(h):
    from mcmanagerbot.handlers import build_dispatcher
    await setup_shop(h)
    await h.press("ads:days:1")
    await h.press("ads:paid:1")                                 # now waiting for the receipt
    def detach(r):
        for sub in r.sub_routers:
            detach(sub)
            sub._parent_router = None
    detach(h.dp)                                                # the old process is gone...
    dp2 = build_dispatcher(h.ctx)                               # ..."restart": a brand-new dispatcher
    h.dp = dp2
    try:
        await h.say("receipt-after-restart-1")
        assert (await orders.get(h.ctx, 1))["status"] == "pending_review"
    finally:
        detach(dp2)


# ---------------------------------------------------------------- menu ----
async def test_default_main_menu_and_layout(h):
    await h.say("/start")
    rows = h.screen()[1]
    assert [b[0] for b in rows[0]] == ["📢 تبلیغات پاسارگارد"]               # service request is off by default
    assert [(b[0], b[1]) for b in rows[1]] == [("📣 کانال پاسارگارد", "https://t.me/Pasar_Guard"),
                                               ("💬 گروه پاسارگارد", "https://t.me/PasarGuardGP")]
    assert rows[2][0][1] == "tk:open:support" and rows[2][0][2] == "danger"
    await h.press("adm:svc:t", uid=OWNER)                       # switch "service request" on
    await h.say("/start")
    assert [b[1] for b in h.screen()[1][0]] == ["ads:start", "tk:open:service"]   # right next to ads
    await h.press("adm:mlay:0", uid=OWNER)
    await h.say("1 1 2", uid=OWNER)
    await h.say("/start")
    assert [len(r) for r in h.screen()[1]] == [1, 1, 2, 1, 1]      # + the language button row
    await h.press("adm:mlay:0", uid=OWNER)
    await h.say("۲،۳", uid=OWNER)                               # Persian digits and separators
    await h.say("/start")
    assert [len(r) for r in h.screen()[1]] == [2, 3, 1]


async def test_menu_buttons_fully_editable(h):
    sid = await h.ctx.db.scalar("SELECT id FROM menu_items WHERE kind='support'")
    await h.press(f"adm:mi:{sid}:title", uid=OWNER)
    await h.say("📞 تماس با ما", uid=OWNER)
    await h.press(f"adm:mi:{sid}:style", uid=OWNER)
    cid = await h.ctx.db.scalar("SELECT id FROM menu_items WHERE payload LIKE '%Pasar_Guard'")
    await h.press(f"adm:mi:{cid}:content", uid=OWNER)
    await h.say("t.me/NewChannel", uid=OWNER)
    r = await h.ctx.db.fetchone("SELECT * FROM menu_items WHERE id=?", (sid,))
    assert r["title"] == "📞 تماس با ما" and r["style"] is None             # danger -> next = default
    assert await h.ctx.db.scalar("SELECT payload FROM menu_items WHERE id=?", (cid,)) == "https://t.me/NewChannel"


# ---------------------------------------------------------------- support ----
async def test_support_conversation_end_to_end(h):
    await h.press("tk:open:support")
    assert "پشتیبانی" in h.screen()[0]
    await h.say("سلام، مشکل پرداخت دارم")
    t = await h.ctx.db.fetchone("SELECT * FROM tickets")
    assert t["kind"] == "support" and t["status"] == "open"
    card = [d for d in calls(h, "SendMessage") if d["chat_id"] == OWNER][-1]
    assert "مشکل پرداخت" in card["text"] and "#1" in card["text"]
    cbs = [b["callback_data"] for r in card["reply_markup"]["inline_keyboard"] for b in r]
    assert {"tka:r:1", "tka:c:1", "tka:x:1"} <= set(cbs)
    await h.say("یک توضیح دیگر")                                # follow-up joins the same ticket
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM tickets") == 1
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs WHERE sender='user'") == 2
    # the user's messages stay in their chat
    assert len([1 for r in await h.ctx.db.fetchall("SELECT * FROM tracked WHERE chat_id=? AND kind='keep'", (USER,))]) >= 2

    await h.press("tka:r:1", uid=OWNER)
    await h.say("بررسی شد، مشکل حل شد ✅", uid=OWNER)
    reply = [d for d in calls(h, "SendMessage") if d["chat_id"] == USER][-1]
    assert "پاسخ پشتیبانی" in reply["text"] and "حل شد" in reply["text"]
    assert [b["callback_data"] for r in reply["reply_markup"]["inline_keyboard"] for b in r] == ["tk:reply:1", "tk:close:1"]
    assert (await h.ctx.db.fetchone("SELECT status FROM tickets"))["status"] == "answered"

    await h.press("tk:reply:1")
    await h.say("ممنون")
    assert (await h.ctx.db.fetchone("SELECT status FROM tickets"))["status"] == "open"
    await h.press("tka:c:1", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT status FROM tickets"))["status"] == "closed"
    assert any("بسته شد" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == USER)
    await h.press("tk:reply:1")                                 # closed: can't reply any more
    assert "بسته" in h.screen()[0]


async def test_support_reject_with_reason_and_flood_limit(h):
    await h.ctx.settings.set("support_max_pending", 2)
    await h.press("tk:open:support")
    await h.say("پیام ۱")
    await h.say("پیام ۲")
    await h.say("پیام ۳")                                      # over the limit before an answer
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs") == 2
    await h.press("tka:x:1", uid=OWNER)
    await h.say("اسپم", uid=OWNER)
    t = await h.ctx.db.fetchone("SELECT * FROM tickets")
    assert t["status"] == "closed" and t["close_note"] == "اسپم"
    assert any("رد" in d["text"] and "اسپم" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == USER)


async def test_support_photo_is_copied_with_header(h):
    from aiogram.types import PhotoSize
    await h.press("tk:open:support")
    m = Message(message_id=next(h._uid), date=datetime.now(), chat=Chat(id=USER, type="private"),
                from_user=User(id=USER, is_bot=False, first_name="U"), caption="اسکرین خطا",
                photo=[PhotoSize(file_id="p", file_unique_id="pu", width=1, height=1)])
    await feed(h, msg=m)
    cp = [d for n, d in h.session.calls if n == "CopyMessage" and d["chat_id"] == OWNER][-1]
    assert cp["from_chat_id"] == USER and "اسکرین خطا" in cp["caption"] and "#1" in cp["caption"]


async def test_service_request_flow(h):
    await h.press("tk:open:service")
    assert "غیرفعال" in h.screen()[0]                        # off by default
    await h.ctx.db.execute("UPDATE menu_items SET enabled=1 WHERE kind='service'")
    await h.press("tk:open:service")
    await h.say("طراحی لوگو می‌خواهم")
    t = await h.ctx.db.fetchone("SELECT * FROM tickets")
    assert t["kind"] == "service"
    card = [d for d in calls(h, "SendMessage") if d["chat_id"] == OWNER][-1]
    cbs = [b["callback_data"] for r in card["reply_markup"]["inline_keyboard"] for b in r]
    assert "tka:r:1" in cbs and "tka:c:1" in cbs and "tka:x:1" not in cbs   # reply + close
    await h.say("یک پیام اضافه")                               # ONE message per request: not attached
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs") == 1
    await h.press("tka:r:1", uid=OWNER)
    await h.say("قیمت ۵۰ دلار", uid=OWNER)
    assert any("درخواست خدمات" in d["text"] and "۵۰" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == USER)


async def test_admin_direct_message_becomes_a_ticket(h):
    await h.say("/start")
    await h.press(f"usr:{USER}:msg", uid=OWNER)
    await h.say("سلام از مدیریت", uid=OWNER)
    t = await h.ctx.db.fetchone("SELECT * FROM tickets")
    assert t and t["status"] == "answered"
    dm = [d for d in calls(h, "SendMessage") if d["chat_id"] == USER][-1]
    assert "مدیریت" in dm["text"] and "tk:reply:" in str(dm["reply_markup"])


async def test_approver_cannot_answer_tickets_or_touch_wallets(h):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'approver', 0)", (ADMIN2,))
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(4004, 'admin', 0)")
    n = len(h.session.calls)
    await h.press("adm:tk", uid=ADMIN2)
    await h.press("adm:wl", uid=4004)                          # a normal admin can't change payment addresses
    assert not [d for nm, d in h.session.calls[n:] if nm == "EditMessageText"]


# ---------------------------------------------------------------- health / archive ----
async def test_health_alerts_once_and_on_recovery(h):
    await setup_shop(h)
    orig = h.session.make_request
    state = {"bad": True}

    async def member(bot, method, timeout=None):
        if type(method).__name__ == "GetChatMember" and state["bad"]:
            from aiogram.types import ChatMemberMember
            return ChatMemberMember(user=User(id=99, is_bot=True, first_name="b"))
        return await orig(bot, method, timeout)
    h.session.make_request = member
    await health.run(h.bot, h.ctx)
    await health.run(h.bot, h.ctx)
    alerts = [d for d in calls(h, "SendMessage") if d["chat_id"] == OWNER and "مشکل در دسترسی" in d["text"]]
    assert len(alerts) == 1
    await h.press("adm:home", uid=OWNER)
    assert "ادمین نیست" in h.screen()[0]                       # shown on top of the panel too
    state["bad"] = False
    await health.run(h.bot, h.ctx)
    assert any("برطرف شد" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == OWNER)


async def test_set_archive_by_id_and_by_group_command(h):
    await h.press("adm:arc:set", uid=OWNER)
    await h.say(str(ARCHIVE * 1000), uid=OWNER)
    assert h.ctx.settings.get("archive_chat_id") == ARCHIVE * 1000
    m = text_msg(h, "/setarchive", uid=OWNER, chat_id=-555, chat_type="supergroup")
    await feed(h, msg=m)
    assert h.ctx.settings.get("archive_chat_id") == -555
    await h.press("adm:arc:delok", uid=OWNER)
    assert h.ctx.settings.get("archive_chat_id") == 0


async def test_banned_user_is_answered_at_most_once_a_minute(h):
    await h.say("/start")
    await h.ctx.db.execute("UPDATE users SET banned=1 WHERE id=?", (USER,))
    n = len(calls(h, "SendMessage"))
    for _ in range(5):
        await h.say("spam")
    assert len(calls(h, "SendMessage")) == n + 1


# ---------------------------------------------------------------- migration ----
async def test_upgrade_from_v7_keeps_submenus_and_custom_buttons(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    for v, script in enumerate(MIGRATIONS[:7], start=1):
        con.executescript(f"BEGIN;\n{script}\nPRAGMA user_version={v};\nCOMMIT;")
    con.execute("INSERT INTO menu_items(id, parent_id, kind, title, sort) VALUES(50, NULL, 'submenu', 'More', 20)")
    con.execute("INSERT INTO menu_items(id, parent_id, kind, title, payload, sort) VALUES(51, 50, 'text', 'Inner', 'x', 10)")
    con.commit()
    con.close()
    db = Database(path)
    await db.connect()
    try:
        assert await db.scalar("PRAGMA user_version") == len(MIGRATIONS)
        assert await db.scalar("SELECT parent_id FROM menu_items WHERE id=51") == 50      # no cascade on rebuild
        kinds = [r["kind"] for r in await db.fetchall("SELECT kind FROM menu_items WHERE parent_id IS NULL ORDER BY sort, id")]
        assert kinds == ["ads", "service", "url", "url", "support", "pay_service", "donate", "submenu"]   # defaults right under ads
        await db.execute("DELETE FROM menu_items WHERE id=50")                            # FKs are back on
        assert await db.scalar("SELECT COUNT(*) FROM menu_items WHERE id=51") == 0
    finally:
        await db.close()
