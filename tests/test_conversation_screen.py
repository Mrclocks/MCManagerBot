"""The admin's conversation screen: sending by typing, notes, taking an answer back, replying to a card,
live updates, walking the inbox, idle switch-off and the 48-hour card refresh."""
import time
from datetime import datetime

from aiogram.types import Chat, Message, Update

from conftest import OWNER, USER
from helpers import back_of, button, callbacks, calls, deleted, sent_to
from mcmanagerbot.services import tickets


async def send_in(h, kind="bug", cat="bot", text="سلام، مشکل دارم", uid=USER):
    await h.press(f"tk:new:{kind}", uid=uid)
    if kind != "pm":
        await h.press(f"tk:cat:{kind}:{cat}", uid=uid)
    await h.say(text, uid=uid)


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
    copies = (await h.ctx.db.fetchone("SELECT copies FROM ticket_msgs WHERE sender='admin'"))["copies"]
    await h.press(undo[0], uid=OWNER)
    assert all(int(i) in deleted(h) for i in copies.split(","))                 # gone from the user's chat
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
    await send_in(h)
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
    assert last["disable_notification"] is True and "گزارش باگ #1" in last["text"]
    await tickets.refresh_cards(h.bot, h.ctx)                                    # fresh now: nothing to do
    assert await h.ctx.db.scalar("SELECT message_id FROM ticket_notifs WHERE ticket_id=1 AND admin_id=?", (OWNER,)) == new
