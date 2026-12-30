"""Editable texts (main menu, title/description apart, copyable {variables}), no separate premium-emoji buttons,
grouped settings, custom donation amount and the thank-you / report flow."""
import re

from conftest import OWNER, USER
from helpers import button, buttons, calls, callbacks, crawl, deleted, prompt_text, sent_to

deleted_ids = deleted
from mcmanagerbot.handlers.admin.stats_ui import stats_text

EMOJI = [{"type": "custom_emoji", "offset": 0, "length": 2, "custom_emoji_id": "5368324170671202286"}]


async def test_main_menu_text_is_editable_with_premium_emoji(h):
    await h.press("adm:menu:0", uid=OWNER)
    assert "adm:mtx:0" in callbacks(h)
    await h.press("adm:mtx:0", uid=OWNER)
    assert "<code>{name}</code>" in prompt_text(h)                      # the variable is a copyable code
    assert h.screen()[0] == h.ctx.texts.raw("start")                    # the current text, as it is, to copy
    await h.say("⭐️ خوش آمدی {name}\nتوضیح تازه", uid=OWNER, entities=EMOJI)
    assert "tg-emoji" in h.ctx.texts.raw("start") and "توضیح تازه" in h.ctx.texts.raw("start")
    assert "adm:mtx:0" in callbacks(h)                                  # back on the menu editor


async def test_title_and_description_are_edited_apart(h):
    head, body = h.ctx.texts.parts("help")
    assert "راهنما" in head and "/feature" in body
    await h.press("adm:tx:help:head", uid=OWNER)
    await h.say("❓ <b>کمک</b>", uid=OWNER)
    assert h.ctx.texts.parts("help")[1] == body and "کمک" in h.ctx.texts.parts("help")[0]
    await h.press("adm:tx:help:body", uid=OWNER)
    await h.say("فقط /start", uid=OWNER)
    new_head, new_body = h.ctx.texts.parts("help")
    assert new_head == h.ctx.texts.parts("help")[0] and "کمک" in new_head and new_body == "فقط /start"


async def test_edit_prompt_sends_the_current_text_formatted_and_removes_it_afterwards(h):
    current = '❓ <b>راهنما</b>\n\n<tg-emoji emoji-id="5368324170671202286">🔥</tg-emoji> متن {x}'
    await h.ctx.texts.set("help", current)
    await h.press("adm:tx:help:edit", uid=OWNER)
    preview = [d for n, d in h.session.calls if n == "SendMessage"][-1]
    assert preview["text"] == current and not preview.get("reply_markup")     # formatted, as the user sees it
    assert "پیام زیر" in prompt_text(h) and "&lt;" not in prompt_text(h)
    pid = await preview_id(h)
    await h.say("❓ تازه", uid=OWNER, entities=[{"type": "bold", "offset": 2, "length": 4}])
    assert h.ctx.texts.raw("help") == "❓ <b>تازه</b>"
    assert pid in deleted(h)                                              # the preview is gone
    await h.ctx.texts.set("help", "تیتر\n\n<b>توضیح</b>")
    await h.press("adm:tx:help:body", uid=OWNER)                          # only the part being edited
    assert h.screen()[0] == "<b>توضیح</b>"
    pid = await preview_id(h)
    await h.press("adm:tx:help", uid=OWNER)                               # cancelling removes it too
    assert pid in deleted(h)


async def preview_id(h):
    return await h.ctx.db.scalar("SELECT MAX(message_id) FROM tracked WHERE chat_id=? AND kind='notice'", (OWNER,))


async def test_pasted_html_source_still_works(h):
    await h.press("adm:tx:help:edit", uid=OWNER)
    await h.say("a < b و <b>باز", uid=OWNER)                           # not valid HTML: taken as plain text
    assert h.ctx.texts.raw("help") == "a &lt; b و &lt;b&gt;باز"
    await h.press("adm:tx:help:edit", uid=OWNER)
    await h.say("<b>A & B</b> -> &lt;ok&gt;", uid=OWNER)
    assert h.ctx.texts.raw("help") == "<b>A &amp; B</b> -&gt; &lt;ok&gt;"


async def test_menu_text_edit_shows_the_current_text(h):
    sub = await h.ctx.db.execute("INSERT INTO menu_items(parent_id, kind, title, payload, sort) "
                                 "VALUES(NULL,'submenu','📂 بیشتر','<i>قبلی</i>',60)")
    await h.press(f"adm:mi:{sub}:content", uid=OWNER)
    assert h.screen()[0] == "<i>قبلی</i>" and "پیام زیر" in prompt_text(h)
    await h.say("جدید", uid=OWNER, entities=[{"type": "italic", "offset": 0, "length": 4}])
    assert await h.ctx.db.scalar("SELECT payload FROM menu_items WHERE id=?", (sub,)) == "<i>جدید</i>"


async def test_submenu_has_its_own_text(h):
    sub = await h.ctx.db.execute("INSERT INTO menu_items(parent_id, kind, title, sort) VALUES(NULL,'submenu','📂 بیشتر',60)")
    await h.press(f"adm:mi:{sub}:content", uid=OWNER)
    await h.say("متن اختصاصی", uid=OWNER)
    await h.press(f"menu:i:{sub}")
    assert h.screen()[0] == "متن اختصاصی"


async def test_no_premium_emoji_buttons_anywhere(h):
    seen = await crawl(h, OWNER, ["adm:home"], re.compile(r":delok|cxok|:ban|^bc:go$|^adm:bk:now$|^adm:fj:onoff$|:toggle$"
                                                         r"|^adm:st:t:|^adm:noop$|:style$|:reset$"))
    assert not [c for c in seen if re.search(r":emoji$|:noemoji$|^adm:emo$", c)]
    for cb in ("adm:c:look", "adm:ub:back", "adm:mi:1"):
        await h.press(cb, uid=OWNER)
        assert not [b for b in buttons(h) if "ایموجی" in b[0]], cb


async def test_label_without_premium_emoji_clears_the_icon(h):
    await h.press("adm:ub:cat_bot:label", uid=OWNER)
    await h.say("⭐️ ربات", uid=OWNER, entities=EMOJI)
    assert h.ctx.buttons.emoji("cat_bot")
    await h.press("adm:ub:cat_bot:label", uid=OWNER)
    await h.say("🤖 بات", uid=OWNER)
    assert h.ctx.buttons.emoji("cat_bot") is None and h.ctx.buttons.label("cat_bot") == "🤖 بات"


async def test_button_label_prompt_shows_copyable_variables(h):
    await h.press("adm:ub:dn_amount:label", uid=OWNER)
    assert "<code>{amount}</code>" in prompt_text(h) and h.screen()[0] == "💲 {amount}"   # + the current label to copy


async def test_settings_are_grouped_into_a_screen_per_category(h):
    await h.press("adm:c:sys", uid=OWNER)
    assert "adm:ss:sys" in callbacks(h) and not [c for c in callbacks(h) if c.startswith(("adm:st:t:", "adm:st:n:"))]
    await h.press("adm:ss:sys", uid=OWNER)
    text = h.screen()[0]
    assert "دسترسی و اعلان‌ها" in text and "محدودیت گفتگوها" in text and "ضداسپم" not in text
    assert "adm:st:t:maintenance" in callbacks(h) and "adm:c:sys" in callbacks(h)
    await h.press("adm:c:sys", uid=OWNER)
    assert "adm:ss:adv" in callbacks(h)                              # rarely changed settings: 🔧 advanced
    await h.press("adm:ss:adv", uid=OWNER)
    assert "پاکسازی خودکار" in h.screen()[0] and "ضداسپم" in h.screen()[0]
    assert any(b[1] == "adm:c:sys" and b[0].startswith("🔙") for b in buttons(h))
    await h.press("adm:st:n:throttle_ms", uid=OWNER)
    assert any(b[1] == "adm:ss:adv" for b in buttons(h))               # cancel returns to the settings screen
    await h.say("500", uid=OWNER)
    assert h.ctx.settings.get("throttle_ms") == 500 and "adm:st:n:throttle_ms" in callbacks(h)


async def test_custom_donation_amount_thanks_and_report(h):
    await h.press("pay:open:donate")
    assert "pay:custom" in callbacks(h)
    await h.press("pay:custom")
    assert "pay:open:donate" in callbacks(h)
    await h.say("37.5")
    assert "37.5$" in h.screen()[0]
    await h.press("pay:paid:1")
    await h.say("0x" + "b" * 64)
    assert [d for d in sent_to(h, OWNER) if "دونیت #1" in d.get("text", "")]          # admin is told
    await h.press("prq:ok:1", uid=OWNER)
    thanks = [d for d in sent_to(h, USER) if "ممنون از حمایت" in d.get("text", "")]
    assert thanks and "37.5$" in thanks[-1]["text"]                                     # thank-you with the amount
    txt = await stats_text(h.ctx)
    assert "💝 <b>دونیت</b>" in txt and "کل: 37.5$ (1 مورد)" in txt and "تعداد حامیان: 1" in txt
    assert any("به گزارش اضافه شد" in d.get("text", "") for d in sent_to(h, OWNER))


# ---------------------------------------------------------------- merged admin card / clean chats / my messages
async def _cards(h):
    return [(n, d) for n, d in h.session.calls
            if n in ("SendMessage", "EditMessageText") and d.get("chat_id") == OWNER and "درخواست فیچر" in d.get("text", "")
            and "#1" in d.get("text", "")]


async def test_several_messages_of_one_conversation_share_one_admin_card(h):
    await h.press("tk:new:feature")
    await h.press("tk:cat:feature:bot")
    for text in ("اولی", "دومی", "سومی"):
        await h.say(text)
    cards = await _cards(h)
    assert [n for n, _ in cards] == ["SendMessage"] * 3          # a new card each time: Telegram notifies ...
    assert len(await h.ctx.db.fetchall("SELECT 1 FROM tracked WHERE kind='card' AND chat_id=?", (OWNER,))) == 1
    last = cards[-1][1]["text"]                                   # ... and the one before it goes
    assert "سومی" in last and "اولی" not in last and "➕ 2 پیام دیگر" in last and "ریپلای" in last
    cbs = [b["callback_data"] for r in cards[-1][1]["reply_markup"]["inline_keyboard"] for b in r]
    assert cbs == ["tka:v:1:c", "tka:lt:1", "tka:q:1:c", "tka:cl:1:c"]


async def test_answering_removes_the_card_and_the_next_message_starts_a_fresh_one(h):
    await h.press("tk:new:feature")
    await h.press("tk:cat:feature:bot")
    await h.say("پیام قبلی")
    await h.press("tka:v:1:c", uid=OWNER)                          # opening it takes the card away
    deleted = [d for n, d in h.session.calls if n == "DeleteMessages" and d.get("chat_id") == OWNER]
    assert deleted                                                                 # the card left the admin's chat
    await h.say("پاسخ", uid=OWNER)
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_notifs", default=0)
    await h.press("adm:home", uid=OWNER)                           # the admin left the conversation
    await h.say("پیام جدید")
    n, d = (await _cards(h))[-1]
    assert n == "SendMessage" and "پیام جدید" in d["text"] and "پیام قبلی" not in d["text"]


async def test_a_file_is_named_on_the_card_and_opens_from_the_conversation(h):
    from datetime import datetime
    from aiogram.types import Chat, Message, PhotoSize, Update
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    await h.say("توضیح")
    msg = Message(message_id=60, date=datetime.now(), chat=Chat(id=USER, type="private"), from_user=h.user(),
                  photo=[PhotoSize(file_id="p", file_unique_id="u", width=1, height=1)], caption="عکس باگ")
    await h.dp.feed_update(h.bot, Update(update_id=900, message=msg))
    assert not [d for n, d in h.session.calls if n == "CopyMessage" and d.get("chat_id") == OWNER]   # no copies
    card = [d for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == OWNER and "گزارش باگ #1" in d.get("text", "")]
    assert "🖼 عکس عکس باگ" in card[-1]["text"] and "➕ 1 پیام دیگر" in card[-1]["text"]
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_notifs", default=0) == 1


async def test_my_messages_is_one_list_with_unread_answers_first_and_counted_on_the_menu(h):
    await h.say("/start")
    assert "tk:mine" in callbacks(h)
    await h.press("tk:new:feature")
    await h.press("tk:cat:feature:template")
    await h.say("اولی")
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    await h.say("دومی")
    await h.press("menu:home")
    await h.press("tka:v:1:c", uid=OWNER)
    await h.say("پاسخ اولی", uid=OWNER)
    await h.say("/start")
    assert button(h, "tk:mine")[0].endswith("(1)") and button(h, "tk:mine")[2] == "primary"   # one unread conversation
    await h.press("tk:mine")
    items = [b for b in buttons(h) if b[1].startswith("tk:v:")]
    assert [b[1] for b in items] == ["tk:v:1", "tk:v:2"] and items[0][0].startswith("🔔 1") and items[0][2] == "primary"
    await h.press("tk:v:1")
    assert "🆕" in h.screen()[0]                                  # the new answer is marked once
    await h.say("/start")
    assert not button(h, "tk:mine")[0].endswith(")")
    await h.press("tk:mk:feature")                                # an older "my messages" button
    assert "tk:v:1" in callbacks(h)


async def test_typed_messages_are_tidied_and_the_main_menu_wipes_the_rest(h):
    await h.press("tk:new:feature")
    await h.press("tk:cat:feature:bot")
    await h.say("چطوری")
    await h.say("خوبی")
    typed = [i for n, d in h.session.calls if n == "DeleteMessages" and d.get("chat_id") == USER
             for i in d["message_ids"]]
    assert len(typed) >= 2                                                     # the conversation screen shows them
    assert "چطوری" in h.screen()[0] and "خوبی" in h.screen()[0]
    await h.press("menu:home")
    left = await h.ctx.db.fetchall("SELECT kind FROM tracked WHERE chat_id=?", (USER,))
    assert [r["kind"] for r in left] == ["screen"]                              # only the new main menu remains
    # admin: the conversation card goes when the admin returns to the main menu
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM tracked WHERE chat_id=? AND kind='card'", (OWNER,), 0)
    await h.say("/start", uid=OWNER)
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM tracked WHERE chat_id=? AND kind='card'", (OWNER,), 0)


async def test_appearance_is_organised_by_section(h):
    await h.press("adm:c:look", uid=OWNER)
    cbs = callbacks(h)
    assert cbs[0] == "adm:menu:0" and {"adm:lk:home", "adm:lk:feature", "adm:lk:donate", "adm:bp"} <= set(cbs)
    await h.press("adm:lk:donate", uid=OWNER)
    cbs = callbacks(h)
    menu_item = await h.ctx.db.scalar("SELECT id FROM menu_items WHERE kind='donate'")
    assert cbs[0] == f"adm:mi:{menu_item}"                               # the section's main-menu button
    texts = [c for c in cbs if c.startswith("adm:tx:")]
    assert texts[:3] == ["adm:tx:dn_intro", "adm:tx:dn_ask_amount", "adm:tx:dn_request"]   # in the user's order
    assert "adm:tx:dn_off" not in cbs and "adm:ub:dn_paid" in cbs and "adm:lk:donate:s" in cbs
    await h.press("adm:lk:donate:s", uid=OWNER)                         # rarely edited: system messages
    assert "adm:tx:dn_off" in callbacks(h) and "adm:tx:dn_intro" not in callbacks(h)
    await h.press("adm:tx:dn_off", uid=OWNER)
    assert [b for b in buttons(h) if b[0].startswith("🔙")][0][1] == "adm:lk:donate:s"
    await h.press("adm:ub:dn_paid", uid=OWNER)
    assert [b for b in buttons(h) if b[0].startswith("🔙")][0][1] == "adm:lk:donate"
    await h.press("adm:tx", uid=OWNER)                                 # old entry points land on the new screens
    assert "adm:lk:feature" in callbacks(h)
    await h.press("adm:txg:pay_dn", uid=OWNER)
    assert "adm:tx:dn_intro" in callbacks(h)


async def test_premium_icon_is_cut_at_its_own_position(h):
    await h.press("adm:ub:home:label", uid=OWNER)
    # "⭐ خانه ⭐": only the second star is a premium emoji - the first one stays in the label
    await h.say("⭐ خانه ⭐", uid=OWNER,
                entities=[{"type": "custom_emoji", "offset": 7, "length": 1, "custom_emoji_id": "777"}])
    assert h.ctx.buttons.label("home") == "⭐ خانه" and h.ctx.buttons.emoji("home") == "777"
    await h.press("adm:ub:home:label", uid=OWNER)                     # the current label, icon included, to copy
    assert h.screen()[0] == '<tg-emoji emoji-id="777">⭐️</tg-emoji> ⭐ خانه'


async def test_conversation_screen_shows_everything_including_files_after_the_chat_was_wiped(h):
    from datetime import datetime
    from aiogram.types import Chat, Message, PhotoSize, Update
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    msg = Message(message_id=70, date=datetime.now(), chat=Chat(id=USER, type="private"), from_user=h.user(),
                  photo=[PhotoSize(file_id="PHOTO1", file_unique_id="u1", width=1, height=1)], caption="تاریخ‌ها شمسی باشه")
    await h.dp.feed_update(h.bot, Update(update_id=950, message=msg))
    await h.press("tka:v:1:c", uid=OWNER)
    await h.say("موافقم", uid=OWNER)
    await h.press("menu:home")                                  # the user's chat is wiped: no copies left anywhere
    await h.say("/start", uid=OWNER)
    await h.press("tka:v:1:c", uid=OWNER)
    shown = h.screen()[0]
    assert "<blockquote>🖼 عکس ①\nتاریخ‌ها شمسی باشه</blockquote>" in shown
    assert "موافقم" in shown and "🛡" in shown and "👤" in shown
    file_cb = [c for c in callbacks(h) if c.startswith("tka:f:")]
    assert len(file_cb) == 1 and button(h, file_cb[0])[0] == "🖼 ①"
    n_before = len(calls(h, "SendPhoto"))
    await h.press(file_cb[0], uid=OWNER)                        # the picture opens under the screen ...
    photos = calls(h, "SendPhoto")[n_before:]
    assert photos and photos[-1]["photo"] == "PHOTO1" and photos[-1]["chat_id"] == OWNER
    assert photos[-1]["reply_parameters"]["message_id"]
    peek = await h.ctx.db.scalar("SELECT message_id FROM tracked WHERE kind='peek' AND chat_id=?", (OWNER,))
    assert peek
    await h.press(file_cb[0], uid=OWNER)                        # ... one at a time
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM tracked WHERE kind='peek' AND chat_id=?", (OWNER,)) == 1
    assert peek in deleted_ids(h)
    await h.press("adm:in", uid=OWNER)                          # leaving the conversation takes the file away
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM tracked WHERE kind='peek' AND chat_id=?", (OWNER,), 0)


async def test_user_sees_the_same_transcript_with_paging(h):
    await h.ctx.settings.set("ticket_max_pending", 20)
    await h.press("tk:new:pm")
    await h.press("tk:cat:pm:bot")
    for i in range(14):
        await h.say(f"پیام شماره {i} " + "الف" * 400)
    await h.press("tk:v:1")
    text = h.screen()[0]
    assert "صفحه‌ی" in text and "شما" in text and "tk:vp:1:1" in callbacks(h)   # the newest page, ⬆️ for older ones
    assert "پیام شماره 13 " in text and "پیام شماره 0 " not in text
    assert text.count("👤 <b>شما</b>") == 1                     # one heading for a run of messages
    pages = int(text.rsplit("از ", 1)[1].split("\n")[0])
    await h.press(f"tk:vp:1:{pages - 1}")
    assert "پیام شماره 0 " in h.screen()[0] and f"tk:vp:1:{pages - 2}" in callbacks(h)
    assert f"tk:vp:1:{pages}" not in callbacks(h)
