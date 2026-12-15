"""One notification per conversation on each side: replaced on every new message (so Telegram notifies), "show"
turns it into the conversation's screen, "later" removes it; closing always says how; open screens update live."""
import time
from datetime import datetime

from aiogram.types import CallbackQuery, Chat, Message, Update, User

from conftest import OWNER, USER
from helpers import button, callbacks, deleted, sent_to
from mcmanagerbot.services import tickets


async def start(h, text="سلام، مشکل دارم"):
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    await h.say(text)
    await h.press("menu:home")                                  # the user left the conversation


async def answer(h, *texts):
    await h.press("tka:v:1:c", uid=OWNER)
    for t in texts:
        await h.say(t, uid=OWNER)
    await h.press("adm:home", uid=OWNER)


async def notifs(h):
    return [r["message_id"] for r in await h.ctx.db.fetchall("SELECT message_id FROM tracked WHERE chat_id=? AND "
                                                             "kind='notif'", (USER,))]


async def press_on(h, data, message_id, uid=USER):
    """Press a button on a given message (the harness presses on message 7 otherwise)."""
    base = Message(message_id=message_id, date=datetime.now(), chat=Chat(id=uid, type="private"),
                   from_user=User(id=99, is_bot=True, first_name="bot"), text="x")
    cb = CallbackQuery(id="cbx", from_user=h.user(uid), chat_instance="c", message=base, data=data)
    await h.dp.feed_update(h.bot, Update(update_id=int(time.time() * 1000) % 10**9, callback_query=cb))


async def test_a_second_answer_replaces_the_notification_and_counts(h):
    await start(h)
    await answer(h, "اولی")
    first = await notifs(h)
    await answer(h, "دومی")
    second = await notifs(h)
    assert len(first) == len(second) == 1 and first != second and first[0] in deleted(h)
    last = [d for d in sent_to(h, USER) if "دومی" in d.get("text", "")][-1]
    assert "اولی" not in last["text"] and "➕ 1 پیام دیگر" in last["text"]       # the newest, and how many more


async def test_show_turns_the_notification_into_the_screen(h):
    await start(h)
    await answer(h, "پاسخ")
    nid = (await notifs(h))[0]
    await press_on(h, "tk:v:1", nid)
    edit = [d for n, d in h.session.calls if n == "EditMessageText" and d.get("chat_id") == USER][-1]
    assert edit["message_id"] == nid and "پاسخ" in edit["text"] and "🆕" in edit["text"]
    assert nid not in deleted(h) and not await notifs(h)
    assert await h.ctx.db.scalar("SELECT user_notif FROM tickets WHERE id=1") is None
    await h.say("ممنون")                                          # typing on the open screen answers
    assert await h.ctx.db.scalar("SELECT status FROM tickets WHERE id=1") == "open"


async def test_later_removes_the_notification_and_the_menu_counts_it(h):
    await start(h)
    await answer(h, "پاسخ")
    nid = (await notifs(h))[0]
    await press_on(h, "tk:later:1", nid)
    assert nid in deleted(h) and not await notifs(h)
    await h.say("/start")
    assert button(h, "tk:mine")[0].endswith("(1)")


async def test_admin_later_removes_the_card_and_the_card_becomes_the_screen(h):
    await start(h)
    card = await h.ctx.db.scalar("SELECT message_id FROM ticket_notifs WHERE admin_id=?", (OWNER,))
    await press_on(h, "tka:lt:1", card, uid=OWNER)                # asks when to remind
    assert card not in deleted(h)
    await press_on(h, "tka:lt:1:0", card, uid=OWNER)
    assert card in deleted(h) and not await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_notifs", default=0)
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    await h.say("دوباره")
    card = await h.ctx.db.scalar("SELECT message_id FROM ticket_notifs WHERE admin_id=?", (OWNER,))
    await press_on(h, "tka:v:2:c", card, uid=OWNER)
    edit = [d for n, d in h.session.calls if n == "EditMessageText" and d.get("chat_id") == OWNER][-1]
    assert edit["message_id"] == card and "#2" in edit["text"] and card not in deleted(h)


async def test_an_open_screen_is_drawn_again_at_the_bottom_instead_of_a_notification(h):
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    await h.say("سلام")                                           # the user stays on the conversation
    await answer(h, "جواب زنده")
    last = [d for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == USER][-1]
    assert "جواب زنده" in last["text"] and "هرچه بفرستید" in last["text"]    # a new screen (Telegram notifies)
    assert not await notifs(h)
    assert len(await h.ctx.db.fetchall("SELECT 1 FROM tracked WHERE chat_id=? AND kind='screen'", (USER,))) == 1


async def test_closing_says_how_with_the_note_and_the_screen_shows_it(h):
    await start(h)
    await h.press("tka:cl:1:c", uid=OWNER)
    assert "tka:cn:1:c" in callbacks(h)
    await h.press("tka:cn:1:c", uid=OWNER)
    await h.say("⭐ در نسخه‌ی ۲.۵ درست شد", uid=OWNER,
                entities=[{"type": "custom_emoji", "offset": 0, "length": 1, "custom_emoji_id": "555"}])
    note = [d for d in sent_to(h, USER) if "حل شد" in d.get("text", "")][-1]
    assert "📝" in note["text"] and '<tg-emoji emoji-id="555">' in note["text"] and len(await notifs(h)) == 1
    await h.press("tk:v:1")
    screen = h.screen()[0]
    assert "✅ حل شد:" in screen and "۲.۵" in screen and "tk:new:bug" in callbacks(h)
    await h.press("tka:v:1:c", uid=OWNER)
    assert "✅ حل شد:" in h.screen()[0]


async def test_a_rejected_conversation_shows_the_reason_to_the_user(h):
    await start(h)
    await h.press("tka:x:1:c", uid=OWNER)
    await h.say("خارج از موضوع", uid=OWNER)
    await h.press("tk:v:1")
    assert "🚫 رد شد: خارج از موضوع" in h.screen()[0]


async def test_a_waiting_notification_is_renewed_silently(h):
    await start(h)
    await answer(h, "پاسخ")
    old = (await notifs(h))[0]
    await h.ctx.db.execute("UPDATE tracked SET created_at=? WHERE kind='notif'", (int(time.time()) - 41 * 3600,))
    await tickets.refresh_cards(h.bot, h.ctx)
    new = await notifs(h)
    assert new and new[0] != old and old in deleted(h)
    last = [d for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == USER][-1]
    assert last["disable_notification"] is True and "پاسخ" in last["text"]


async def test_a_notification_turned_into_another_screen_is_never_deleted_later(h):
    await h.press("tk:new:pm")
    await h.say("سلام")
    await h.press("menu:home")
    await h.press("tka:cl:1:c", uid=OWNER)
    await h.press("tka:c:1:c", uid=OWNER)                          # closed: the notification says so
    nid = await h.ctx.db.scalar("SELECT user_notif FROM tickets WHERE id=1")
    await press_on(h, "tk:new:pm", nid)                           # its "new message" button: it becomes that screen
    await h.press("tka:o:1:c", uid=OWNER)                          # reopened and answered: a new notification ...
    await h.press("tka:v:1:c", uid=OWNER)
    await h.say("باز شد", uid=OWNER)
    assert nid not in deleted(h)                                   # ... and the user's current screen stays


async def test_typing_on_a_conversation_closed_meanwhile_does_not_start_a_new_one(h):
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    await h.say("اول")                                             # the user stays on the screen
    await h.press("tka:cl:1:c", uid=OWNER)
    await h.press("tka:c:1:c", uid=OWNER)
    await h.say("بعدی")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM tickets") == 1
    assert h.ctx.texts.get("ticket_gone") in h.screen()[0] and "tk:new:bug" in callbacks(h)
