"""Editable texts (main menu, title/description apart, copyable {variables}), no separate premium-emoji buttons,
grouped settings, custom donation amount and the thank-you / report flow."""
import re

from conftest import OWNER, USER
from helpers import buttons, callbacks, crawl, sent_to
from mcmanagerbot.handlers.admin.stats_ui import stats_text

EMOJI = [{"type": "custom_emoji", "offset": 0, "length": 2, "custom_emoji_id": "5368324170671202286"}]


async def test_main_menu_text_is_editable_with_premium_emoji(h):
    await h.press("adm:menu:0", uid=OWNER)
    assert "adm:mtx:0" in callbacks(h)
    await h.press("adm:mtx:0", uid=OWNER)
    assert "<code>{name}</code>" in h.screen()[0]                       # the variable is a copyable code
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
    assert "<code>{amount}</code>" in h.screen()[0]


async def test_settings_are_grouped_into_a_screen_per_category(h):
    await h.press("adm:c:sys", uid=OWNER)
    assert "adm:ss:sys" in callbacks(h) and not [c for c in callbacks(h) if c.startswith(("adm:st:t:", "adm:st:n:"))]
    await h.press("adm:ss:sys", uid=OWNER)
    text = h.screen()[0]
    assert "دسترسی و اعلان‌ها" in text and "پاکسازی خودکار" in text and "ضداسپم" in text
    assert "adm:st:t:maintenance" in callbacks(h) and "adm:c:sys" in callbacks(h)
    await h.press("adm:st:n:throttle_ms", uid=OWNER)
    assert any(b[1] == "adm:ss:sys" for b in buttons(h))               # cancel returns to the settings screen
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
