"""Premium (custom) emoji survive everywhere a text reaches a user or an admin: categories, reasons, notes, payment
notes, wallets, and the warnings that used to be pop-up alerts (which cannot show them)."""
from conftest import OWNER, USER
from helpers import calls, sent_to
from mcmanagerbot.core.htmlutil import as_html

STAR = [{"type": "custom_emoji", "offset": 0, "length": 1, "custom_emoji_id": "555"}]
TG = '<tg-emoji emoji-id="555">'


def test_stored_values_are_read_as_html_or_escaped():
    assert as_html("a & b") == "a &amp; b" and as_html("x < y") == "x &lt; y"     # older plain values
    assert as_html("a &amp; b") == "a &amp; b" and as_html("<b>x</b>") == "<b>x</b>"
    assert as_html(f"{TG}⭐</tg-emoji> hi") == f"{TG}⭐</tg-emoji> hi"


async def test_a_category_icon_shows_in_the_messages_that_name_it(h):
    await h.ctx.buttons.set_emoji("cat_bot", "777")
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    assert '<tg-emoji emoji-id="777">' in h.screen()[0]                           # the "write your report" title
    await h.say("سلام")
    assert '<tg-emoji emoji-id="777">' in h.screen()[0]                           # "your report was saved"
    await h.press("tka:v:1:c", uid=OWNER)
    await h.say("پاسخ", uid=OWNER)
    reply = [d for d in sent_to(h, USER) if "پاسخ گزارش باگ" in d.get("text", "")][-1]
    assert '<tg-emoji emoji-id="777">' in reply["text"]                           # the answer's header
    await h.press("tk:mk:bug")
    cat = [b for r in calls(h, "EditMessageText")[-1]["reply_markup"]["inline_keyboard"] for b in r][0]
    assert cat["icon_custom_emoji_id"] == "777"                                   # a button gets it as its icon


async def test_reject_reason_and_note_keep_premium_emoji(h):
    await h.press("tk:new:pm")
    await h.say("سلام")
    await h.press("tka:v:1:c", uid=OWNER)
    await h.say("!⭐ یادداشت", uid=OWNER,
                entities=[{"type": "custom_emoji", "offset": 1, "length": 1, "custom_emoji_id": "555"}])
    assert TG in h.screen()[0]
    await h.press("tka:x:1:c", uid=OWNER)
    await h.say("⭐ تکراری است", uid=OWNER, entities=STAR)
    notice = [d for d in sent_to(h, USER) if "رد شد" in d.get("text", "")][-1]
    assert TG in notice["text"] and "تکراری است" in notice["text"]
    assert TG in h.screen()[0]                                                    # the reason on the admin screen


async def test_payment_reject_reason_and_wallet_name_keep_premium_emoji(h):
    wid = await h.ctx.db.scalar("SELECT id FROM wallets ORDER BY sort LIMIT 1")
    await h.press(f"adm:wl:{wid}:net", uid=OWNER)
    await h.say("⭐ USDT", uid=OWNER, entities=STAR)
    await h.press("pay:amt:10")
    assert TG in h.screen()[0]                                                    # the wallets in the donation text
    await h.press("pay:paid:1")
    await h.say("hash-123456789")
    await h.press("prq:no:1", uid=OWNER)
    await h.say("⭐ پیدا نشد", uid=OWNER, entities=STAR)
    notice = [d for d in sent_to(h, USER) if "پیدا نشد" in d.get("text", "")][-1]
    assert TG in notice["text"]


async def test_warnings_are_messages_not_alerts(h):
    await h.press("menu:i:99999")                                                 # a menu button that is gone
    assert not [d for d in calls(h, "AnswerCallbackQuery") if d.get("show_alert")]
    assert h.ctx.texts.get("menu_gone") in calls(h, "SendMessage")[-1]["text"]
    await h.press("pay:amt:99999")                                                # an amount out of bounds
    assert not [d for d in calls(h, "AnswerCallbackQuery") if d.get("show_alert")]
    assert "99999" not in calls(h, "SendMessage")[-1]["text"] and calls(h, "SendMessage")[-1]["chat_id"] == USER
