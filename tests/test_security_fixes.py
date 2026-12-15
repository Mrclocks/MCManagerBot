"""Regression tests of the security review: rate limits, receipts / files whose HTML must never be cut, an answer
that could not be delivered, usernames that changed hands."""
from datetime import datetime

from aiogram.types import Chat, Message, MessageEntity, PhotoSize, Update, User

from conftest import OWNER, USER
from helpers import calls
from mcmanagerbot.core.htmlutil import is_tg_html, plain, tg_len
from mcmanagerbot.services import payreq, tickets


async def test_a_message_flood_is_ignored_and_the_sender_told_once(h):
    await h.ctx.settings.set("msg_rate_limit", 5)
    for _ in range(9):
        await h.say("/help")
    helps = [d for d in calls(h, "SendMessage") + calls(h, "EditMessageText") if "راهنما" in d.get("text", "")]
    slow = [d for d in calls(h, "SendMessage") if "پشت‌سرهم" in d.get("text", "")]
    assert len(helps) == 5 and len(slow) == 1
    await h.say("/help", uid=OWNER)                                # admins are exempt
    for _ in range(8):
        await h.say("/help", uid=OWNER)
    assert not [d for d in calls(h, "SendMessage") if d.get("chat_id") == OWNER and "پشت‌سرهم" in d.get("text", "")]


async def test_closing_and_reopening_cannot_flood_the_admins(h):
    await h.ctx.settings.set("ticket_new_per_hour", 2)
    for i in (1, 2):
        await h.press("tk:new:feature")
        await h.press("tk:cat:feature:bot")
        await h.say(f"ایده {i}")
        await h.press(f"tk:closeok:{i}")
    await h.press("tk:new:feature")
    await h.press("tk:cat:feature:bot")
    await h.say("ایده ۳")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM tickets") == 2
    assert "2 گفتگوی تازه" in calls(h, "SendMessage")[-1]["text"] + str(calls(h, "EditMessageText")[-1:])


async def test_a_conversation_an_admin_started_does_not_count_as_the_users(h):
    await h.ctx.settings.set("ticket_new_per_hour", 1)
    await h.say("/start")
    await tickets.admin_message(h.bot, h.ctx, USER, "general", Message(
        message_id=5, date=datetime.now(), chat=Chat(id=OWNER, type="private"), from_user=User(id=OWNER, is_bot=False,
                                                                                           first_name="o"), text="سلام"))
    assert await tickets.created_recently(h.ctx, USER) == 0


async def test_a_long_formatted_caption_still_shows_the_file(h):
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    caption = "متن طولانی " * 150                                   # ~1650 characters, all bold
    msg = Message(message_id=50, date=datetime.now(), chat=Chat(id=USER, type="private"), from_user=h.user(),
                  photo=[PhotoSize(file_id="p", file_unique_id="u", width=1, height=1)], caption=caption,
                  caption_entities=[MessageEntity(type="bold", offset=0, length=tg_len(caption))])
    await h.dp.feed_update(h.bot, Update(update_id=500, message=msg))
    rid = await h.ctx.db.scalar("SELECT id FROM ticket_msgs WHERE ctype='photo'")
    stored = await h.ctx.db.scalar("SELECT html FROM ticket_msgs WHERE id=?", (rid,))
    assert is_tg_html(stored)                                      # stored whole, never cut inside a tag
    await h.press(f"tka:f:{rid}:c", uid=OWNER)
    sent = calls(h, "SendPhoto")[-1]["caption"]
    assert tg_len(plain(sent)) <= 1024                             # Telegram's caption limit
    assert "<" not in sent or is_tg_html(sent)                     # and no tag left open


async def test_a_receipt_card_with_a_long_formatted_note_reaches_the_admins(h):
    await h.say("/start")
    note = '<tg-emoji emoji-id="5368324170671202286">⭐️</tg-emoji>' * 250
    rid = await payreq.create(h.ctx, "support", USER, 10, note=note, network="TON", address="UQ-x")
    await h.ctx.db.execute("UPDATE pay_requests SET status='pending_review', receipt_kind='photo', receipt_file_id='f' "
                           "WHERE id=?", (rid,))
    r = await payreq.get(h.ctx, rid)
    text = await payreq.card(h.ctx, r, limit=1000)
    assert tg_len(plain(text)) <= 1000
    assert "<" not in text.replace("<b>", "").replace("</b>", "").replace("<code>", "").replace("</code>", "") \
        or is_tg_html(text)
    assert await payreq.notify_admins(h.bot, h.ctx, rid) >= 1


async def test_an_undelivered_answer_takes_out_only_itself(h, monkeypatch):
    await h.press("tk:new:pm")
    await h.say("سلام")
    before = tickets.notify_user

    async def blocked(bot, ctx, tid, **kw):                        # meanwhile the user writes, then can't be reached
        await tickets.add_msg(ctx, tid, "user", USER, 77, "جدید")
        return False
    monkeypatch.setattr(tickets, "notify_user", blocked)
    ok = await tickets.admin_text(h.bot, h.ctx, 1, "پاسخ", OWNER)
    monkeypatch.setattr(tickets, "notify_user", before)
    assert not ok
    rows = await h.ctx.db.fetchall("SELECT sender, preview FROM ticket_msgs WHERE ticket_id=1 ORDER BY id")
    assert [r["sender"] for r in rows] == ["user", "user"] and rows[-1]["preview"] == "جدید"
    assert (await h.ctx.db.fetchone("SELECT status FROM tickets WHERE id=1"))["status"] == "open"


async def test_a_username_belongs_to_its_newest_holder(h):
    async def say_as(uid, username):
        msg = Message(message_id=1, date=datetime.now(), chat=Chat(id=uid, type="private"),
                      from_user=User(id=uid, is_bot=False, first_name="x", username=username), text="/help")
        await h.dp.feed_update(h.bot, Update(update_id=uid, message=msg))
    await say_as(8001, "taken")
    await say_as(8002, "Taken")
    assert await h.ctx.db.scalar("SELECT username FROM users WHERE id=8001") is None
    assert await h.ctx.db.scalar("SELECT username FROM users WHERE id=8002") == "Taken"


def test_a_long_single_line_is_cut_without_breaking_an_entity():
    from mcmanagerbot.core.htmlutil import join_fit, preview
    line = "<b>" + "a &amp; b " * 900 + "</b>"
    for limit in range(3990, 4001):
        for out in (join_fit([line], limit), preview(line, limit)):
            assert "&" not in out.replace("&amp;", "") and tg_len(plain(out)) <= limit


def test_in_memory_screen_state_is_bounded():
    from mcmanagerbot.services.cleaner import Recent
    d = Recent(cap=3)
    for i in range(10):
        d[i] = i
    d[8] = "again"                                    # setting a key again makes it the newest
    d[10] = 10
    assert list(d) == [9, 8, 10] and d[8] == "again"


def test_payment_request_inputs_need_the_permission_of_the_screen_that_asks_them():
    """Sending a request under a conversation is "support"; typing a wallet address by hand is the owner's ("wallets")."""
    import importlib
    import pkgutil
    import mcmanagerbot.handlers.admin as admin
    for m in pkgutil.iter_modules(admin.__path__):
        importlib.import_module(f"mcmanagerbot.handlers.admin.{m.name}")
    from mcmanagerbot.handlers.admin.inputs import HANDLERS, perm_of
    assert {a: perm_of(a) for a in ("pq_amount", "pq_note", "pq_man_net", "pq_man_addr", "pq_reject")} == {
        "pq_amount": "support", "pq_note": "support", "pq_man_net": "wallets", "pq_man_addr": "wallets",
        "pq_reject": "payments"}
    for action in HANDLERS:                                         # every input has a known permission
        perm_of(action)
