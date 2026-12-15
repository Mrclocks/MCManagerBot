"""Feature requests, bug reports and personal messages: categories, delivery to admins, replies, counters."""
from datetime import datetime

from aiogram.types import Chat, Message, PhotoSize, Update

from conftest import OWNER, USER
from helpers import back_of, button, buttons, calls, callbacks, flat, sent_to

APPROVER = 4004


async def send_in(h, kind, cat, text="سلام، مشکل دارم", uid=USER):
    await h.press(f"tk:new:{kind}", uid=uid)
    if kind != "pm":                                         # a personal message has no category picker
        await h.press(f"tk:cat:{kind}:{cat}", uid=uid)
    await h.say(text, uid=uid)


async def ticket(h, tid=1):
    return await h.ctx.db.fetchone("SELECT * FROM tickets WHERE id=?", (tid,))


async def test_feature_and_bug_ask_for_one_of_the_three_categories(h):
    for kind in ("feature", "bug"):
        await h.press(f"tk:new:{kind}")
        cats = [b for b in buttons(h) if b[1].startswith("tk:cat:")]
        assert [b[0] for b in cats] == ["🤖 بات", "🔄 مهاجرت", "🎨 تمپلیت"]
        assert [b[1] for b in cats] == [f"tk:cat:{kind}:bot", f"tk:cat:{kind}:migration", f"tk:cat:{kind}:template"]
        assert back_of(h) == "menu:home"                     # back from the picker = the main menu


async def test_feature_request_is_stored_with_its_category_and_reaches_the_admin(h):
    await h.press("tk:new:feature")
    await h.press("tk:cat:feature:migration")
    text = h.screen()[0]
    assert "درخواست فیچر" in text and "مهاجرت" in text
    assert back_of(h) == "tk:new:feature"                    # back from the prompt = the category picker
    await h.say("لطفاً خروجی JSON اضافه کنید")
    t = await ticket(h)
    assert (t["kind"], t["category"], t["status"]) == ("feature", "migration", "open")
    screen = h.screen()[0]                                   # "saved" on top of the conversation screen
    assert "ثبت شد" in screen and "#1" in screen and "مهاجرت" in screen and "JSON" in screen
    assert {"tk:close:1", "tk:mine", "menu:home"} <= set(callbacks(h))
    card = [d for d in sent_to(h, OWNER) if "درخواست فیچر جدید #1" in d.get("text", "")][-1]
    assert "🔄 مهاجرت" in card["text"] and "JSON" in card["text"] and f"از U{USER}" in card["text"]
    cbs = {b["callback_data"] for row in card["reply_markup"]["inline_keyboard"] for b in row}
    assert {"tka:v:1:c", "tka:lt:1", "tka:q:1:c", "tka:cl:1:c"} == cbs  # show (and answer), later, ready answer, close


async def test_follow_up_messages_join_the_same_item_and_a_new_request_opens_a_new_one(h):
    await send_in(h, "bug", "bot", "اولین پیام")
    await h.say("جزئیات بیشتر")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM tickets") == 1
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs WHERE ticket_id=1") == 2
    await send_in(h, "bug", "template", "یک باگ دیگر")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM tickets") == 2
    assert (await ticket(h, 2))["category"] == "template"


async def test_personal_message_has_no_category_and_continues_the_open_conversation(h):
    await h.press("tk:new:pm")
    assert "پیام خود را بنویسید" in h.screen()[0]
    assert not any(c.startswith("tk:cat:") for c in callbacks(h))                       # straight to writing
    await h.say("سلام")
    assert "#1" in h.screen()[0]
    await h.press("menu:home")
    await h.press("tk:new:pm")
    assert "باز است" in h.screen()[0] and "tk:close:1" in callbacks(h)
    await h.say("ادامه‌ی گفتگو")
    rows = await h.ctx.db.fetchall("SELECT id, category FROM tickets ORDER BY id")
    assert [(r["id"], r["category"]) for r in rows] == [(1, "general")]
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs WHERE ticket_id=1") == 2
    await h.press("tk:cat:pm:bot")                           # an old category button joins the same conversation
    assert "باز است" in h.screen()[0] and "tk:close:1" in callbacks(h)


async def test_personal_messages_without_categories_in_my_messages_and_admin_queue(h):
    await send_in(h, "pm", None, "سلام")
    await h.press("tk:mine")
    assert "tk:v:1" in callbacks(h)                                   # one list for every section
    await h.press("tk:v:1")
    assert "tk:mine" in callbacks(h)
    await h.press("adm:in:op0", uid=OWNER)
    assert "tka:v:1:iop0" in callbacks(h) and back_of(h) == "adm:home"
    await h.press("tka:v:1:iop0", uid=OWNER)
    assert back_of(h) == "adm:in:op0"


async def test_open_limit_and_flood_limit(h):
    await h.ctx.settings.set("ticket_max_open", 2)
    await h.ctx.settings.set("ticket_max_pending", 2)
    await send_in(h, "feature", "bot", "یک")
    await send_in(h, "feature", "bot", "دو")
    await h.say("سه")                                              # second unanswered message in ticket #2
    await h.say("چهار")                                            # third: refused until an admin answers
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs WHERE ticket_id=2") == 2
    assert "صبر کنید" in calls(h, "SendMessage")[-1]["text"]
    await h.press("tk:new:feature")
    assert "2 درخواست فیچر باز" in h.screen()[0] and "tk:mine" in callbacks(h)
    await h.press("tk:cat:feature:bot")                           # a stale category button is refused too
    assert "2 درخواست فیچر باز" in h.screen()[0]


async def test_admin_reply_close_reject_and_reopen(h):
    await send_in(h, "bug", "migration", "دکمه کار نمی‌کند")
    await h.press("menu:home")                                     # the user left: answers come as a notification
    await h.press("tka:r:1", uid=OWNER)
    await h.say("درست شد ✅", uid=OWNER)
    reply = [d for d in sent_to(h, USER) if "پاسخ گزارش باگ" in d.get("text", "")][-1]
    assert "درست شد" in reply["text"] and "مهاجرت" in reply["text"]
    cbs = {b["callback_data"] for row in reply["reply_markup"]["inline_keyboard"] for b in row}
    assert {"tk:v:1", "tk:later:1"} == cbs
    assert (await ticket(h))["status"] == "answered"

    await h.press("tk:v:1")                                        # the user opens it and answers back
    await h.say("ممنون")
    assert (await ticket(h))["status"] == "open"
    await h.press("menu:home")

    await h.press("tka:x:1", uid=OWNER)
    await h.say("تکراری است", uid=OWNER)
    t = await ticket(h)
    assert t["status"] == "closed" and t["close_note"] == "تکراری است"
    notice = [d for d in sent_to(h, USER) if "رد شد" in d.get("text", "")][-1]
    assert "تکراری است" in notice["text"]
    cbs = {b["callback_data"] for row in notice["reply_markup"]["inline_keyboard"] for b in row}
    assert cbs == {"tk:v:1", "tk:new:bug", "menu:home"}
    await h.press("tka:o:1", uid=OWNER)
    assert (await ticket(h))["status"] == "open"


async def test_user_closes_and_admins_are_told_with_a_details_button(h):
    await send_in(h, "pm", "template")
    await h.press("tk:close:1")                                    # asks first
    assert (await ticket(h))["status"] == "open" and "بسته شود؟" in h.screen()[0]
    assert {"tk:closeok:1", "tk:v:1"} == set(callbacks(h))
    await h.press("tk:closeok:1")
    assert (await ticket(h))["status"] == "closed"
    assert "tk:new:pm" in callbacks(h)
    note = [d for d in sent_to(h, OWNER) if "را بست" in d.get("text", "")][-1]
    assert note["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "tka:v:1:c"
    await h.say("پیام بعد از بستن")                                 # the conversation is over: back to the menu
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM tickets") == 1 and "tk:new:pm" in callbacks(h)


async def test_photo_is_copied_to_the_admin_with_its_header(h):
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    msg = Message(message_id=50, date=datetime.now(), chat=Chat(id=USER, type="private"), from_user=h.user(),
                  photo=[PhotoSize(file_id="p", file_unique_id="u", width=1, height=1)], caption="اسکرین")
    await h.dp.feed_update(h.bot, Update(update_id=500, message=msg))
    card = [d for d in sent_to(h, OWNER) if "گزارش باگ جدید #1" in d.get("text", "")][-1]
    assert "🖼 عکس" in card["text"] and "اسکرین" in card["text"]    # the card names the file, with its caption
    await h.press("tka:v:1:c", uid=OWNER)
    assert [c for c in callbacks(h) if c.startswith("tka:f:")]       # ... and it opens from the conversation


async def test_admin_counters_show_only_when_something_is_waiting(h):
    await h.say("/admin", uid=OWNER)
    assert button(h, "adm:in")[0] == "📥 صندوق" and button(h, "adm:in")[2] is None
    await h.say("/start", uid=OWNER)
    assert button(h, "adm:home")[0] == "🛠 پنل مدیریت"
    await send_in(h, "feature", "bot")
    await send_in(h, "feature", "template", "دومی")
    await send_in(h, "pm", "migration")
    await h.say("/admin", uid=OWNER)
    assert button(h, "adm:in")[0] == "📥 صندوق (3)" and button(h, "adm:in")[2] == "primary"
    await h.say("/start", uid=OWNER)
    assert button(h, "adm:home")[0] == "🛠 پنل مدیریت (3)"
    await h.press("adm:in", uid=OWNER)                            # status tabs, kind tabs - each with its counter
    tabs = h.screen()[1][:2]
    assert [b[0] for b in tabs[0]] == ["• 🔴 منتظر ما (3)", "🟡 منتظر کاربر", "⚪️ بسته"]
    assert [b[0] for b in tabs[1]] == ["• 📋 همه (3)", "💡 (2)", "🐞", "✉️ (1)"]
    labels = {b[1]: b[0] for b in buttons(h)}
    assert sum(c.startswith("tka:v:") for c in labels) == 3
    await h.press("adm:in:of0", uid=OWNER)
    assert sum(b[1].startswith("tka:v:") for b in buttons(h)) == 2 and "• 💡 (2)" in [b[0] for b in buttons(h)]
    await h.press("tka:v:1:iof0", uid=OWNER)                     # answered -> leaves the counter
    await h.say("ok", uid=OWNER)
    await h.say("/admin", uid=OWNER)
    assert button(h, "adm:in")[0] == "📥 صندوق (2)"
    await h.press("adm:in:af0", uid=OWNER)
    assert [b[1] for b in buttons(h) if b[1].startswith("tka:v:")] == ["tka:v:1:iaf0"]


async def test_inbox_rows_say_what_who_category_and_how_long(h):
    await send_in(h, "feature", "bot", "f-bot")
    await send_in(h, "bug", "bot", "b-bot")
    await send_in(h, "feature", "template", "f-tpl")
    await send_in(h, "pm", None, "pm")
    await h.ctx.db.execute("UPDATE tickets SET updated_at=updated_at-7200 WHERE id=1")
    await h.press("adm:in", uid=OWNER)
    rows = {b[1]: b[0] for b in buttons(h) if b[1].startswith("tka:v:")}
    assert list(rows) == ["tka:v:1:ioa0", "tka:v:2:ioa0", "tka:v:3:ioa0", "tka:v:4:ioa0"]   # oldest first
    assert rows["tka:v:1:ioa0"] == f"💡 #1 · U{USER} · 🤖 · 2 ساعت"
    assert rows["tka:v:3:ioa0"].startswith(f"💡 #3 · U{USER} · 🎨 · ")
    assert rows["tka:v:4:ioa0"].startswith(f"✉️ #4 · U{USER} · ")                             # no category
    await h.press("adm:in:ob0", uid=OWNER)
    assert [b[1] for b in buttons(h) if b[1].startswith("tka:v:")] == ["tka:v:2:iob0"]
    await h.press("tka:v:3:ioa0", uid=OWNER)
    assert "🎨 تمپلیت" in h.screen()[0] and back_of(h) == "adm:in"
    await h.press("tka:k:feature", uid=OWNER)                     # a queue button of an older version
    assert [b[1] for b in buttons(h) if b[1].startswith("tka:v:")] == ["tka:v:1:iof0", "tka:v:3:iof0"]


async def test_admin_direct_message_becomes_a_personal_conversation(h):
    await h.say("/start")
    await h.press(f"usr:{USER}:msg", uid=OWNER)
    assert "پیام خود را بفرستید" in h.screen()[0]                  # no category to pick
    await h.say("سلام از MrClock", uid=OWNER)
    t = await ticket(h)
    assert (t["kind"], t["category"], t["status"]) == ("pm", "general", "answered")
    assert any("سلام از MrClock" in d.get("text", "") for d in sent_to(h, USER))


async def test_my_tickets_lists_and_opens_own_conversations_only(h):
    await send_in(h, "bug", "bot", "مال من")
    await send_in(h, "pm", "bot", "مال دیگری", uid=3003)
    await h.say("/mytickets")
    assert [b[1] for b in buttons(h)] == ["tk:v:1", "menu:home"]
    assert button(h, "tk:v:1")[0] == "🕓 🐞 #1 · 🤖 بات · مال من"
    await h.press("tk:v:1")
    assert "مال من" in h.screen()[0] and "tk:mine" in callbacks(h)
    await h.press("tk:v:2")                                       # someone else's: refused
    assert "بسته شده" in h.screen()[0]
    await h.press("tk:close:2")
    await h.press("tk:closeok:2")
    assert (await ticket(h, 2))["status"] == "open"


async def test_approver_cannot_answer_conversations(h):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'approver', 0)", (APPROVER,))
    await send_in(h, "bug", "bot")
    assert not sent_to(h, APPROVER)
    await h.press("tka:r:1", uid=APPROVER)
    await h.say("نباید برسد", uid=APPROVER)
    assert (await ticket(h))["status"] == "open"
    await h.say("/admin", uid=APPROVER)
    assert "adm:pq:h" in callbacks(h)
    await h.press("adm:in", uid=APPROVER)                        # no conversations, no tabs
    assert not [c for c in callbacks(h) if c.startswith(("tka:", "adm:in:"))]


async def test_switched_off_section_refuses_even_old_buttons(h):
    await h.ctx.db.execute("UPDATE menu_items SET enabled=0 WHERE kind='bug'")
    await h.say("/start")
    assert "tk:new:bug" not in [b[1] for b in flat(h.screen()[1])]
    await h.press("tk:cat:bug:bot")
    assert "غیرفعال" in h.screen()[0]
    await h.say("/bug")
    assert "غیرفعال" in h.screen()[0]


async def test_hostile_text_is_escaped_for_the_admin(h):
    await send_in(h, "feature", "bot", "<b>x</b> & <script>")
    await h.press("tka:v:1:c", uid=OWNER)
    assert "&lt;script&gt;" in h.screen()[0] and "<script>" not in h.screen()[0]


async def test_inbox_lists_everything_waiting_oldest_first_and_comes_back(h):
    await h.say("/inbox", uid=OWNER)
    assert "چیزی منتظر شما نیست" in h.screen()[0]
    await send_in(h, "bug", "bot", "اول")
    await send_in(h, "pm", None, "دوم", uid=3003)
    await h.ctx.db.execute("UPDATE tickets SET updated_at=id")          # #1 is the older one
    await h.press("pay:amt:10")
    await h.press("pay:paid:1")
    await h.say("hash-222222")
    await h.ctx.db.execute("UPDATE pay_requests SET updated_at=99999999999")
    await h.say("/admin", uid=OWNER)
    assert button(h, "adm:in")[0] == "📥 صندوق (3)"
    await h.press("adm:in", uid=OWNER)
    items = [b[1] for b in buttons(h) if b[1].startswith(("tka:v:", "prq:v:"))]
    assert items == ["tka:v:1:ioa0", "tka:v:2:ioa0", "prq:v:1:ioa0"] and back_of(h) == "adm:home"
    await h.press("tka:v:1:ioa0", uid=OWNER)
    assert back_of(h) == "adm:in"
    await h.press("prq:v:1:ioa0", uid=OWNER)
    assert back_of(h) == "adm:in"
    await h.press("prq:v:1:i0", uid=OWNER)                            # an inbox button of an older version
    assert back_of(h) == "adm:in"
    await h.press("tka:v:1:ioa0", uid=OWNER)                          # answered: it leaves the inbox
    await h.say("ok", uid=OWNER)
    await h.press("adm:in", uid=OWNER)
    assert "tka:v:1:ioa0" not in callbacks(h)


async def test_approver_inbox_has_only_payments(h):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'approver', 0)", (APPROVER,))
    await send_in(h, "bug", "bot")
    await h.press("pay:amt:10")
    await h.press("pay:paid:1")
    await h.say("hash-333333")
    await h.press("adm:in", uid=APPROVER)
    assert [b[1] for b in buttons(h) if not b[0].startswith("🔙")] == ["prq:v:1:ioa0"]


async def test_history_keeps_formatting_and_never_cuts_html(h):
    await h.press("tk:new:pm")
    await h.say("سلام دنیا", entities=[{"type": "bold", "offset": 0, "length": 4}])
    await h.press("tk:v:1")
    assert "<b>سلام</b> دنیا" in h.screen()[0]
    for i in range(12):                                            # far more history than one screen holds
        await h.ctx.db.execute("INSERT INTO ticket_msgs(ticket_id, sender, chat_id, message_id, preview, body, "
                               "created_at) VALUES(1,'user',1,?,?,?,0)", (500 + i, "x", "<b>" + "ب" * 600 + "</b>"))
    await h.press("tka:v:1", uid=OWNER)
    text = h.screen()[0]
    assert len(text) <= 4000 and text.count("<b>") == text.count("</b>")


async def test_close_is_the_last_row_and_no_goes_back_to_the_conversation(h):
    await send_in(h, "pm", "template")
    await h.press("tk:v:1")
    assert callbacks(h)[-1] == "tk:close:1"
    await h.press("tk:close:1")
    await h.press("tk:v:1")
    assert (await ticket(h))["status"] == "open" and callbacks(h)[-1] == "tk:close:1"
