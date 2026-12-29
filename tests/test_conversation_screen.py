"""The admin's conversation screen: sending by typing, notes, taking an answer back, replying to a card,
live updates, walking the inbox, idle switch-off and the 48-hour card refresh."""
import time
from datetime import datetime

from aiogram.types import Chat, Message, Update

from conftest import OWNER, USER
from helpers import back_of, button, callbacks, calls, deleted, sent_to
from mcmanagerbot.services import tickets


async def send_in(h, kind="bug", cat="bot", text="سلام، مشکل دارم", uid=USER, leave=True):
    """The user writes; then (by default) leaves the conversation, so answers reach them as a notification."""
    await h.press(f"tk:new:{kind}", uid=uid)
    if kind != "pm":
        await h.press(f"tk:cat:{kind}:{cat}", uid=uid)
    await h.say(text, uid=uid)
    if leave:
        await h.press("menu:home", uid=uid)


async def status(h, tid=1):
    return await h.ctx.db.scalar("SELECT status FROM tickets WHERE id=?", (tid,))


async def test_typing_on_an_open_screen_answers_the_user_and_redraws_the_screen(h):
    await send_in(h)
    await h.press("tka:v:1:c", uid=OWNER)
    text = h.screen()[0]
    assert "هرچه بفرستید برای" in text and "🔴 منتظر ما" in text and "سلام، مشکل دارم" in text
    assert not [c for c in callbacks(h) if c.startswith("tka:r:")]               # no reply button: just type
    await h.say("نسخه‌تان چند است؟", uid=OWNER)
    assert any("نسخه‌تان چند است؟" in d.get("text", "") for d in sent_to(h, USER))
    assert await status(h) == "answered"
    text = h.screen()[0]
    assert "🟡 منتظر کاربر" in text and "🛡" in text and "نسخه‌تان چند است؟" in text
    await h.say("و یک پیام دیگر", uid=OWNER)                                      # still open: goes too
    assert any("و یک پیام دیگر" in d.get("text", "") for d in sent_to(h, USER))


async def test_a_note_stays_with_the_admins(h):
    await send_in(h)
    await h.press("tka:v:1:c", uid=OWNER)
    n = len(sent_to(h, USER))
    await h.say("!این تکراری است، رفع شده", uid=OWNER)
    assert len(sent_to(h, USER)) == n                                            # nothing reached the user
    assert await status(h) == "open"                                             # and nothing changed for them
    assert "📝" in h.screen()[0] and "این تکراری است، رفع شده" in h.screen()[0]
    await h.press("tk:v:1")                                                      # the user's own view has no notes
    assert "تکراری" not in h.screen()[0]


async def test_an_answer_can_be_taken_back_for_a_few_minutes(h):
    await send_in(h)
    await h.press("tka:v:1:c", uid=OWNER)
    await h.say("پاسخ اشتباهی", uid=OWNER)
    undo = [c for c in callbacks(h) if c.startswith("tka:u:")]
    assert len(undo) == 1 and button(h, undo[0])[0].startswith("🗑")
    notif = await h.ctx.db.scalar("SELECT user_notif FROM tickets WHERE id=1")
    assert notif
    await h.press(undo[0], uid=OWNER)
    assert notif in deleted(h)                                                   # its notification left the user's chat
    assert await h.ctx.db.scalar("SELECT user_notif FROM tickets WHERE id=1") is None
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs WHERE sender='admin'", default=0)
    assert await status(h) == "open" and "پاسخ اشتباهی" not in h.screen()[0]
    assert not [c for c in callbacks(h) if c.startswith("tka:u:")]
    await h.say("پاسخ درست", uid=OWNER)                                         # too late after the time limit
    await h.ctx.db.execute("UPDATE ticket_msgs SET created_at=created_at-3600 WHERE sender='admin'")
    await h.press("tka:v:1:c", uid=OWNER)
    assert not [c for c in callbacks(h) if c.startswith("tka:u:")]


async def test_replying_to_a_card_answers_that_conversation(h):
    await send_in(h, text="اولی")
    await send_in(h, kind="feature", text="دومی", uid=3003)
    await h.press("tka:v:2:c", uid=OWNER)                                        # another conversation is open
    card = await h.ctx.db.scalar("SELECT message_id FROM ticket_notifs WHERE ticket_id=1 AND admin_id=?", (OWNER,))
    reply_to = Message(message_id=card, date=datetime.now(), chat=Chat(id=OWNER, type="private"),
                       from_user=h.user(99), text="card")
    msg = Message(message_id=900, date=datetime.now(), chat=Chat(id=OWNER, type="private"), from_user=h.user(OWNER),
                  text="جواب کارت", reply_to_message=reply_to)
    await h.dp.feed_update(h.bot, Update(update_id=9000, message=msg))
    assert any("جواب کارت" in d.get("text", "") for d in sent_to(h, USER))       # the card's user got it ...
    assert not any("جواب کارت" in d.get("text", "") for d in sent_to(h, 3003))  # ... not the open one's
    assert await status(h, 1) == "answered" and await status(h, 2) == "open"
    assert "#1" in h.screen()[0]                                                 # and that conversation opens


async def test_the_open_screen_is_updated_live_instead_of_a_new_card(h):
    await send_in(h, leave=False)
    await h.press("tka:v:1:c", uid=OWNER)
    cards = len([d for d in sent_to(h, OWNER) if "💬 پیام" in d.get("text", "")])
    await h.say("یک چیز دیگر")
    edit = [d for n, d in h.session.calls if n == "EditMessageText" and d.get("chat_id") == OWNER][-1]
    assert "یک چیز دیگر" in edit["text"] and "هرچه بفرستید" in edit["text"]
    assert len([d for d in sent_to(h, OWNER) if "💬 پیام" in d.get("text", "")]) == cards
    await h.press("adm:in", uid=OWNER)                                           # left it: a card again
    await h.say("و باز هم")
    assert [d for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == OWNER
            and "و باز هم" in d.get("text", "")]


async def test_previous_and_next_walk_the_inbox(h):
    for uid in (3001, 3002, 3003):
        await send_in(h, text=f"از {uid}", uid=uid)
    await h.ctx.db.execute("UPDATE tickets SET updated_at=id")
    await h.press("tka:v:2:ioa0", uid=OWNER)
    assert button(h, "tka:v:1:ioa0")[0] == "◀️ قبلی" and button(h, "tka:v:3:ioa0")[0] == "بعدی ▶️"
    assert back_of(h) == "adm:in"
    await h.say("پاسخ", uid=OWNER)                                               # answered: it left the list
    assert button(h, "tka:v:1:ioa0")[0] == "بعدی ▶️"                             # next = the oldest still waiting
    await h.press(f"usr:{3002}:t2", uid=OWNER)                                   # from elsewhere: no walking
    await h.press(f"tka:v:2:u3002_t2", uid=OWNER)
    assert not [b for b in callbacks(h) if b.startswith("tka:v:")] and back_of(h).startswith("usr:3002")


async def test_sending_switches_itself_off_after_a_long_pause(h):
    await send_in(h)
    await h.press("tka:v:1:c", uid=OWNER)
    key = await h.ctx.db.fetchone("SELECT key, data FROM fsm WHERE key LIKE ?", (f"%{OWNER}%",))
    await h.ctx.db.execute("UPDATE fsm SET data=replace(data, '\"at\": ', '\"at\": -') WHERE key=?", (key["key"],))
    n = len(sent_to(h, USER))
    await h.say("پیامی که دیر فرستاده شد", uid=OWNER)
    assert len(sent_to(h, USER)) == n and await status(h) == "open"
    assert "ارسال نشد" in calls(h, "SendMessage")[-1]["text"]


async def test_the_more_screen_holds_payment_request_and_profile(h):
    await send_in(h)
    await h.press("tka:v:1:c", uid=OWNER)
    await h.press("tka:mo:1:c", uid=OWNER)
    assert {"tka:p:1:c", f"usr:{USER}:t1_c"} <= set(callbacks(h)) and back_of(h) == "tka:v:1:c"


async def test_a_waiting_card_is_renewed_before_it_becomes_too_old_to_delete(h):
    await send_in(h)
    old = await h.ctx.db.scalar("SELECT message_id FROM ticket_notifs WHERE ticket_id=1 AND admin_id=?", (OWNER,))
    await h.ctx.db.execute("UPDATE tracked SET created_at=? WHERE kind='card'", (int(time.time()) - 41 * 3600,))
    await tickets.refresh_cards(h.bot, h.ctx)
    new = await h.ctx.db.scalar("SELECT message_id FROM ticket_notifs WHERE ticket_id=1 AND admin_id=?", (OWNER,))
    assert new != old and old in deleted(h)
    last = [d for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == OWNER][-1]
    assert last["disable_notification"] is True and "گزارش باگ جدید #1" in last["text"]
    await tickets.refresh_cards(h.bot, h.ctx)                                    # fresh now: nothing to do
    assert await h.ctx.db.scalar("SELECT message_id FROM ticket_notifs WHERE ticket_id=1 AND admin_id=?", (OWNER,)) == new


# ---- phase 2: one close button, ready answers, search ---------------------------------------------------------------
async def test_one_close_button_offers_solved_duplicate_and_reject(h):
    await send_in(h, text="اول")
    await send_in(h, text="همان مشکل", uid=3003)
    await h.press("tka:v:2:c", uid=OWNER)
    assert "tka:cl:2:c" in callbacks(h) and not {"tka:c:2:c", "tka:x:2:c"} & set(callbacks(h))
    await h.press("tka:cl:2:c", uid=OWNER)
    assert {"tka:c:2:c", "tka:d:2:c", "tka:x:2:c"} <= set(callbacks(h)) and back_of(h) == "tka:v:2:c"
    await h.press("tka:d:2:c", uid=OWNER)
    await h.say("#999", uid=OWNER)                                               # unknown: asked again
    assert await status(h, 2) == "open" and "پیدا نشد" in calls(h, "SendMessage")[-2]["text"]
    await h.say("1", uid=OWNER)
    row = await h.ctx.db.fetchone("SELECT status, close_note FROM tickets WHERE id=2")
    assert (row["status"], row["close_note"]) == ("closed", "تکراری از #1")
    note = [d for d in sent_to(h, 3003) if "🔁" in d.get("text", "")][-1]
    assert "#2" in note["text"] and "#1" in note["text"]
    assert "تکراری از #1" in h.screen()[0] and "tka:o:2:c" in callbacks(h)
    await h.press("tka:cl:1:c", uid=OWNER)
    await h.press("tka:c:1:c", uid=OWNER)                                        # solved
    assert await status(h, 1) == "closed"
    closed = [d for d in sent_to(h, USER) if "حل شد" in d.get("text", "")][-1]
    assert {"tk:v:1", "tk:new:bug", "menu:home"} == {b["callback_data"] for r in closed["reply_markup"]["inline_keyboard"]
                                                     for b in r}


async def test_a_conversation_is_closed_with_a_ready_reason(h):
    await send_in(h, text="اول")
    await send_in(h, text="دوم", uid=3003)
    ids = {r["title"]: r["id"] for r in await tickets.close_reasons(h.ctx)}
    off, done = ids["❌ غیر مرتبط با پروژه های کلاک"], ids["✅ مشکل حل شد"]
    await h.press("tka:cl:1:c", uid=OWNER)
    assert {f"tka:cr:1:{off}:c", f"tka:cr:1:{done}:c", "adm:cr"} <= set(callbacks(h))
    await h.press(f"tka:cr:1:{off}:c", uid=OWNER)
    row = await h.ctx.db.fetchone("SELECT status, close_kind FROM tickets WHERE id=1")
    assert (row["status"], row["close_kind"]) == ("closed", "rejected")
    assert any("غیر مرتبط با پروژه های کلاک" in d.get("text", "") for d in sent_to(h, USER))
    await h.press(f"tka:cr:2:{done}:c", uid=OWNER)
    row = await h.ctx.db.fetchone("SELECT status, close_kind FROM tickets WHERE id=2")
    assert (row["status"], row["close_kind"]) == ("closed", "solved")
    assert any("مشکل حل شد" in d.get("text", "") for d in sent_to(h, 3003))


async def test_ready_close_reasons_can_be_edited(h):
    await h.press("adm:cr", uid=OWNER)
    await h.press("adm:cr:new", uid=OWNER)
    await h.say("🕐 بی‌پاسخ", uid=OWNER)
    await h.say(".", uid=OWNER)
    rid = await h.ctx.db.scalar("SELECT id FROM close_reasons WHERE title='🕐 بی‌پاسخ'")
    await h.press(f"adm:cr:{rid}:kind", uid=OWNER)
    await h.press(f"adm:cr:{rid}:b", uid=OWNER)
    await h.say("جوابی نیامد", uid=OWNER)
    await h.press(f"adm:cr:{rid}:up", uid=OWNER)
    items = await tickets.close_reasons(h.ctx)
    assert [r["id"] for r in items][1] == rid and items[1]["kind"] == "rejected" and items[1]["body"] == "جوابی نیامد"
    await h.press(f"adm:cr:{rid}:del", uid=OWNER)
    await h.press(f"adm:cr:{rid}:delok", uid=OWNER)
    assert len(await tickets.close_reasons(h.ctx)) == 2


async def test_a_ready_answer_is_sent_with_one_tap_and_can_be_taken_back(h):
    await send_in(h)
    await h.press("tka:v:1:c", uid=OWNER)
    await h.press("tka:q:1:c", uid=OWNER)
    ready = [c for c in callbacks(h) if c.startswith("tka:qs:1:")]
    assert len(ready) == 4 and back_of(h) == "tka:v:1:c" and "adm:cn" in callbacks(h)
    await h.press(ready[0], uid=OWNER)                                           # 🙏 received: "سلام {name} عزیز ..."
    answer = [d for d in sent_to(h, USER) if "پیامتان رسید" in d.get("text", "")][-1]
    assert f"U{USER} عزیز" in answer["text"] and "پاسخ گزارش باگ" in answer["text"]       # the notification
    assert {"tk:v:1", "tk:later:1"} == {b["callback_data"] for r in answer["reply_markup"]["inline_keyboard"] for b in r}
    assert await status(h) == "answered" and "پیامتان رسید" in h.screen()[0]
    undo = [c for c in callbacks(h) if c.startswith("tka:u:")]
    await h.press(undo[0], uid=OWNER)
    assert await status(h) == "open" and not await h.ctx.db.scalar("SELECT user_notif FROM tickets WHERE id=1")


async def test_ready_answers_are_managed_from_settings(h):
    await h.press("adm:set", uid=OWNER)
    await h.press("adm:cn", uid=OWNER)
    before = len([c for c in callbacks(h) if c.startswith("adm:cn:") and c[7:].isdigit()])
    await h.press("adm:cn:new", uid=OWNER)
    await h.say("🕐 کمی صبر", uid=OWNER)
    await h.say("{name} جان، تا آخر روز خبر می‌دهیم.", uid=OWNER,
                entities=[{"type": "bold", "offset": 0, "length": 6}])
    cid = await h.ctx.db.scalar("SELECT id FROM canned WHERE title='🕐 کمی صبر'")
    assert "<b>{name}</b>" in await h.ctx.db.scalar("SELECT body FROM canned WHERE id=?", (cid,))
    await h.press(f"adm:cn:{cid}:up", uid=OWNER)
    order = [c for c in callbacks(h) if c.startswith("adm:cn:") and c[7:].isdigit()]
    assert len(order) == before + 1 and order[-2] == f"adm:cn:{cid}"
    await h.press(f"adm:cn:{cid}:del", uid=OWNER)
    await h.press(f"adm:cn:{cid}:delok", uid=OWNER)
    assert not await h.ctx.db.scalar("SELECT 1 FROM canned WHERE id=?", (cid,))


async def test_search_finds_by_number_user_and_text(h):
    await send_in(h, text="خطای اتصال به سرور")
    await send_in(h, kind="feature", text="خروجی اکسل", uid=3003)
    await h.ctx.db.execute("UPDATE users SET username='sara' WHERE id=3003")
    for query, expected in (("#1", ["tka:v:1:q"]), ("@sara", ["tka:v:2:q"]), (str(USER), ["tka:v:1:q"]),
                            ("اکسل", ["tka:v:2:q"]), (f"U{USER}", ["tka:v:1:q"]), ("نیست", [])):
        await h.press("adm:sr", uid=OWNER)
        await h.say(query, uid=OWNER)
        assert [c for c in callbacks(h) if c.startswith("tka:v:")] == expected, query
    await h.press("adm:sr", uid=OWNER)
    await h.say("اتصال", uid=OWNER)
    await h.press("tka:v:1:q", uid=OWNER)
    assert back_of(h) == "adm:sr:last"
    await h.press("adm:sr:last", uid=OWNER)                                      # back to the same results
    assert "tka:v:1:q" in callbacks(h) and "اتصال" in h.screen()[0]


# ---- phase 3: bug stages, duplicates told about the fix, automatic close ---------------------------------------------
async def test_bug_stages_tell_the_user_and_the_fix_reaches_every_duplicate(h):
    await send_in(h, text="خطای اتصال")
    await send_in(h, text="من هم همین خطا", uid=3003)
    await send_in(h, text="باز هم همین", uid=3004)
    for dup in (2, 3):
        await h.press(f"tka:d:{dup}:c", uid=OWNER)
        await h.say("1", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT dup_of FROM tickets WHERE id=2"))["dup_of"] == 1
    await h.press("tka:v:1:c", uid=OWNER)
    assert "🏷 مرحله: —" in h.screen()[0] and "🔁 2 گزارش تکراری: #2، #3" in h.screen()[0]
    await h.press("tka:sg:1:c", uid=OWNER)
    assert {"tka:ss:1:c:c", "tka:ss:1:f:c", "tka:ss:1:x:c"} <= set(callbacks(h)) and back_of(h) == "tka:v:1:c"
    await h.press("tka:ss:1:f:c", uid=OWNER)
    assert any("در حال رفع" in d.get("text", "") for d in sent_to(h, USER))
    assert not any("در حال رفع" in d.get("text", "") for d in sent_to(h, 3003))   # duplicates wait for the fix
    assert "🏷 مرحله: 🛠 در حال رفع" in h.screen()[0] and await status(h) == "answered"
    await h.press("adm:in:aa0", uid=OWNER)
    assert "🛠" in button(h, "tka:v:1:iaa0")[0]
    await h.press("tka:ss:1:x:c", uid=OWNER)
    assert any("رفع شد" in d.get("text", "") for d in sent_to(h, USER))
    for uid, tid in ((3003, 2), (3004, 3)):
        told = [d for d in sent_to(h, uid) if "رفع شد" in d.get("text", "")]
        assert told and f"#{tid}" in told[-1]["text"]
    await h.press("tka:ss:1:x:c", uid=OWNER)                                     # the same stage again: nothing sent
    assert len([d for d in sent_to(h, 3003) if "رفع شد" in d.get("text", "")]) == 1


async def test_a_conversation_left_by_the_user_is_reminded_then_closed(h):
    await send_in(h, kind="feature", text="ایده")
    await send_in(h, text="باگ در حال رفع", uid=3003)
    await h.press("tka:v:1:c", uid=OWNER)
    await h.say("چه نسخه‌ای؟", uid=OWNER)
    await h.press("tka:ss:2:f:c", uid=OWNER)
    now = int(time.time()) + 4 * 86400                                           # four days later
    await tickets.autoclose(h.bot, h.ctx, now)
    assert any("منتظر پاسخ شماست" in d.get("text", "") for d in sent_to(h, USER))
    assert not any("منتظر پاسخ شماست" in d.get("text", "") for d in sent_to(h, 3003))   # a bug being fixed waits
    await tickets.autoclose(h.bot, h.ctx, now + 3600)                            # not yet a day after the reminder
    assert await status(h) == "answered"
    await tickets.autoclose(h.bot, h.ctx, now + 86400)
    assert await status(h) == "closed" and await status(h, 2) == "answered"
    assert any("پاسخی نیامد بسته شد" in d.get("text", "") for d in sent_to(h, USER))
    assert len(await h.ctx.db.fetchall("SELECT 1 FROM tracked WHERE chat_id=? AND kind='notif'", (USER,))) == 1


async def test_an_answer_from_the_user_cancels_the_reminder_and_zero_switches_it_off(h):
    await send_in(h, kind="feature", text="ایده")
    await h.press("tka:v:1:c", uid=OWNER)
    await h.say("چه نسخه‌ای؟", uid=OWNER)
    now = int(time.time()) + 4 * 86400
    await tickets.autoclose(h.bot, h.ctx, now)
    await h.press("tk:reply:1")
    await h.say("نسخه ۲")                                                        # the user answered
    assert (await h.ctx.db.fetchone("SELECT reminded_at FROM tickets WHERE id=1"))["reminded_at"] is None
    await tickets.autoclose(h.bot, h.ctx, now + 86400)
    assert await status(h) == "open"
    await h.ctx.settings.set("ticket_autoclose_days", 0)
    await h.ctx.db.execute("UPDATE tickets SET status='answered', updated_at=0")
    await tickets.autoclose(h.bot, h.ctx, now + 10 * 86400)
    assert await status(h) == "answered"
