import re
from datetime import datetime

import pytest
from aiogram.types import Chat, Message, Update

from conftest import OWNER, USER
from mcmanagerbot import commands
from mcmanagerbot.core import i18n
from mcmanagerbot.core.buttons import BTN_DEFS
from mcmanagerbot.core.i18n_en import BTN_EN, COMMANDS_EN, STATUS_EN, TEXT_EN
from mcmanagerbot.core.texts import TEXT_DEFS
from mcmanagerbot.services import orders, scheduler
from test_phase3 import setup_shop
from test_phase4 import calls, send_ad, to_awaiting_ad

PERSIAN = re.compile("[؀-ۿ]")
FIELD = re.compile(r"\{(\w+)\}")
TAG = re.compile(r"</?\w+[^>]*>")


def flat(rows):
    return [b for r in rows for b in r]


def sent_to(h, chat):
    return [d for n, d in h.session.calls if n in ("SendMessage", "EditMessageText") and d.get("chat_id") == chat]


# ------------------------------------------------------------------ completeness ----
def test_every_text_has_an_exact_english_twin():
    import mcmanagerbot.context  # noqa: F401  (registers all defaults)
    assert set(TEXT_EN) == set(TEXT_DEFS), set(TEXT_DEFS) ^ set(TEXT_EN)
    for key, d in TEXT_DEFS.items():
        en = TEXT_EN[key]
        assert set(FIELD.findall(en)) == set(FIELD.findall(d.default)), f"{key}: placeholders differ"
        assert sorted(TAG.findall(en)) == sorted(TAG.findall(d.default)), f"{key}: HTML tags differ"
        assert not PERSIAN.search(en), f"{key}: Persian left in the English text"
        assert en.strip() and en != d.default


def test_every_button_status_and_command_is_translated():
    import mcmanagerbot.context  # noqa: F401
    assert set(BTN_EN) == set(BTN_DEFS)
    for key, d in BTN_DEFS.items():
        assert set(FIELD.findall(BTN_EN[key])) == set(FIELD.findall(d.label)), key
        assert not PERSIAN.search(BTN_EN[key]), key
    assert set(STATUS_EN) == set(orders.STATUS_NAMES)
    assert set(COMMANDS_EN) | {"language"} == set(commands.COMMANDS_FA)
    assert not any(PERSIAN.search(v) for v in {**commands.COMMANDS_EN, **commands.ADMIN_EN, **commands.GROUP_EN}.values())
    for lang in ("fa", "en"):
        assert set(i18n.MISC[lang]) == set(i18n.MISC["fa"])
    for key in i18n.MISC["fa"]:
        assert set(FIELD.findall(i18n.MISC["en"][key])) == set(FIELD.findall(i18n.MISC["fa"][key])), key
    assert not any(PERSIAN.search(v) for v in i18n.MISC["en"].values())


# ------------------------------------------------------------------ first visit ----
async def test_first_visit_asks_language_before_the_menu_then_opens_it_in_that_language(h):
    h.auto_lang = False
    await h.say("/start")
    text, rows = h.screen()
    assert "Please choose your language" in text and "لطفاً زبان خود را انتخاب کنید" in text
    assert [b[1] for b in flat(rows)] == ["lang:set:fa", "lang:set:en"]
    assert not any(b[1] == "ads:start" for b in flat(rows))            # no menu yet
    assert await h.ctx.db.scalar("SELECT lang FROM users WHERE id=?", (USER,)) is None

    await h.press("ads:start")                                          # an old button can't skip the question
    assert "Please choose your language" in h.screen()[0]
    await h.say("hello")                                                # nor can random text
    assert "Please choose your language" in h.screen()[0]

    await h.press("lang:set:en")
    text, rows = h.screen()
    assert text.startswith("Hello") and "Welcome to the PasarGuard ads bot" in text
    labels = [b[0] for b in flat(rows)]
    assert "📢 PasarGuard Ads" in labels and "🆘 Support" in labels and "🌐 Language / زبان" in labels
    assert not any(PERSIAN.search(l) for l in labels if "زبان" not in l)
    assert await h.ctx.db.scalar("SELECT lang FROM users WHERE id=?", (USER,)) == "en"
    cmd = h.session.last("SetMyCommands")                               # the chat's command menu is English too
    assert cmd["scope"]["chat_id"] == USER and cmd["commands"][0]["description"] == "🏠 Main menu"

    await h.say("/start")                                               # no question the second time
    assert h.screen()[0].startswith("Hello")


async def test_persian_choice_opens_the_persian_menu(h):
    h.auto_lang = False
    await h.say("/start")
    await h.press("lang:set:fa")
    text, rows = h.screen()
    assert "خوش آمدید" in text and any("تبلیغات پاسارگارد" in b[0] for b in flat(rows))
    assert h.session.last("SetMyCommands")["commands"][0]["description"] == "🏠 منوی اصلی ربات"


async def test_admins_are_asked_too_and_get_their_panel_command_in_english(h):
    h.auto_lang = False
    await h.say("/start", uid=OWNER)
    assert "Please choose your language" in h.screen()[0]
    await h.press("lang:set:en", uid=OWNER)
    labels = [b[0] for b in flat(h.screen()[1])]
    assert "🛠 Admin panel" in labels
    cmds = h.session.last("SetMyCommands")["commands"]
    assert cmds[-1]["command"] == "admin" and "Admin panel" in cmds[-1]["description"]


async def test_language_can_be_changed_any_time(h):
    await h.ctx.set_lang(USER, "en")
    await h.say("/language")
    text, rows = h.screen()
    assert any(b[0].startswith("✅") and "English" in b[0] for b in flat(rows))
    await h.press("lang:set:fa")
    assert "خوش آمدید" in h.screen()[0]
    await h.press("lang:open")
    await h.press("lang:set:en")
    assert h.screen()[0].startswith("Hello")


async def test_existing_users_keep_persian_after_the_upgrade(tmp_path):
    import sqlite3
    from mcmanagerbot import migrations
    from mcmanagerbot.db import Database
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    for i, sql in enumerate(migrations.MIGRATIONS[:8], 1):
        con.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version={i};\nCOMMIT;")
    con.execute("INSERT INTO users(id, first_name, created_at, last_seen) VALUES(7,'old',1,1)")
    con.execute("INSERT INTO texts(key, value) VALUES('start','custom {name}')")
    con.commit()
    con.close()
    db = Database(path)
    await db.connect()
    assert await db.scalar("SELECT lang FROM users WHERE id=7") == "fa"
    assert (await db.fetchone("SELECT key, lang, value FROM texts"))["lang"] == "fa"   # custom texts stay Persian
    assert await db.scalar("SELECT title_en FROM menu_items WHERE kind='support'") == "🆘 Support"
    await db.close()


async def test_blocked_users_and_maintenance_speak_telegrams_language_before_a_choice(h):
    h.auto_lang = False
    h.codes[USER] = "en-GB"
    await h.ctx.settings.set("maintenance", True)
    await h.say("/start")
    assert "being updated" in h.screen()[0]
    h.codes[2003] = "fa"                                              # another user, Telegram in Persian
    await h.say("/start", uid=2003)
    assert "بروزرسانی" in h.screen()[0]


async def test_claim_and_group_commands_work_before_a_language_is_chosen(h):
    h.auto_lang = False
    await h.ctx.db.execute("DELETE FROM admins")
    await h.say("/claim secret", uid=5)
    assert await h.ctx.role_of(5) == "owner"                          # not blocked by the language question
    msg = Message(message_id=5, date=datetime.now(), chat=Chat(id=-100500, type="supergroup", title="PG"),
                  from_user=h.user(5), text="/settopic", message_thread_id=9, is_topic_message=True,
                  entities=[{"type": "bot_command", "offset": 0, "length": 9}])
    await h.dp.feed_update(h.bot, Update(update_id=99, message=msg))
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM destinations") == 1   # groups never get the picker
    assert not [d for d in calls(h, "SendMessage") if d["chat_id"] == -100500 and "language" in d["text"]]


# ------------------------------------------------------------------ the whole flow in English ----
async def test_english_buyer_sees_english_everywhere_while_the_admin_stays_persian(h):
    await setup_shop(h)
    await h.ctx.set_lang(USER, "en")
    await h.press("ads:start")
    text, rows = h.screen()
    assert "PasarGuard Ads" in text and "Price per day" in text
    labels = [b[0] for b in flat(rows)]
    assert any(l.startswith("🗓 7 days — 12.6$") for l in labels) and "✏️ Custom duration" in labels
    assert "🏠 Main menu" in labels

    await h.press("ads:days:7")
    text, rows = h.screen()
    assert "Order #1" in text and "Duration: <b>7 days</b>" in text and "Amount to pay" in text
    assert "0xABCDEF1234567890ABCDEF" in text
    assert [b[0] for b in flat(rows)] == ["✅ I have paid", "✖️ Cancel order"]

    await h.press("ads:paid:1")
    assert "Send your payment receipt" in h.screen()[0]
    await h.say("hi")
    assert "Please send only a text" in h.screen()[0]
    await h.say("0xTXHASH1234567890")
    assert "receipt was received" in sent_to(h, USER)[-1]["text"]

    card = [d for d in sent_to(h, OWNER)][-1]["text"]                 # the admin card is Persian
    assert "سفارش #1" in card and "receipt" not in card.lower()

    await h.press("ord:ok:1", uid=OWNER)                              # Persian admin -> English buyer
    msg = sent_to(h, USER)[-1]
    assert "Your payment was approved" in msg["text"]
    assert flat(msg["reply_markup"]["inline_keyboard"])[0]["text"] == "📝 Send my ad"

    await send_ad(h, "my ad")
    assert "message(s) received" in h.screen()[0]
    assert [b[0] for b in flat(h.screen()[1])] == ["✅ Confirm and publish", "🗑 Clear and start over"]
    await h.press("ads:go:1")
    pub = [d for d in sent_to(h, USER) if "has been published" in d["text"]][-1]["text"]
    assert re.search(r"Ends: \d{4}-\d{2}-\d{2} \d{2}:\d{2}", pub) and "7 days" in pub

    await h.say("/myorders")
    text = h.screen()[0]
    assert "Your orders" in text and "#1 • 7 days • 12.6$ • 🟢 Running (until " in text
    await h.say("/help")
    assert "Buy an ad" in h.screen()[0]


async def test_notifications_follow_each_buyers_own_language(h):
    await to_awaiting_ad(h, days=1)                                   # USER (fa) buys; approved in Persian
    approved_fa = [d for d in sent_to(h, USER) if "پرداخت شما تایید شد" in d["text"]]
    assert approved_fa
    # a second buyer in English
    await h.ctx.set_lang(3003, "en")
    await h.ctx.db.execute("INSERT OR IGNORE INTO users(id, first_name, created_at, last_seen, lang) VALUES(3003,'E',1,1,'en')")
    await h.press("ads:days:3", uid=3003)
    await h.press("ads:paid:2", uid=3003)
    await h.say("0xENGLISH-RECEIPT-99", uid=3003)
    await h.press("ord:no:2", uid=OWNER)
    await h.say("amount too low", uid=OWNER)                          # admin rejects -> English notice
    rej = sent_to(h, 3003)[-1]
    assert "was not accepted" in rej["text"] and "amount too low" in rej["text"]
    assert [b["text"] for r in rej["reply_markup"]["inline_keyboard"] for b in r] == ["📤 Send a new receipt", "✖️ Cancel order"]
    # the Persian buyer is unaffected
    assert any("تایید شد" in d["text"] for d in sent_to(h, USER))


async def test_scheduler_messages_reminder_expiry_and_unpaid_in_english(h):
    await to_awaiting_ad(h, days=1)
    await h.ctx.set_lang(USER, "en")
    await send_ad(h, "ad")
    await h.press("ads:go:1")
    pub = await h.ctx.db.fetchone("SELECT * FROM publications")
    await scheduler.tick(h.bot, h.ctx, now=pub["expires_at"] - 6 * 3600)
    rem = [d for d in sent_to(h, USER) if "ends in about" in d["text"]][-1]
    assert re.search(r"\(\d{4}-\d{2}-\d{2} \d{2}:\d{2}\)", rem["text"])
    assert flat(rem["reply_markup"]["inline_keyboard"])[0]["text"] == "🔁 Renew ad"
    await scheduler.tick(h.bot, h.ctx, now=pub["expires_at"] + 5)
    assert any("is over and it was removed" in d["text"] for d in sent_to(h, USER))
    # unpaid order expiry
    await h.press("ads:days:3")
    o = await orders.get(h.ctx, 2)
    await scheduler.tick(h.bot, h.ctx, now=o["updated_at"] + 25 * 3600)
    assert any("wasn't paid within the allowed time" in d["text"] for d in sent_to(h, USER))


async def test_support_in_english_with_a_persian_admin(h):
    await h.ctx.set_lang(USER, "en")
    await h.press("tk:open:support")
    assert "Write your message" in h.screen()[0]
    await h.say("My payment is stuck")
    assert "reached support" in h.screen()[0]
    card = [d for d in calls(h, "SendMessage") if d["chat_id"] == OWNER][-1]
    assert "My payment is stuck" in card["text"] and PERSIAN.search(card["text"])      # admin side Persian
    await h.press("tka:r:1", uid=OWNER)
    await h.say("Fixed it ✅", uid=OWNER)
    reply = [d for d in calls(h, "SendMessage") if d["chat_id"] == USER][-1]
    assert "Support reply" in reply["text"] and "Fixed it" in reply["text"]
    assert [b["text"] for r in reply["reply_markup"]["inline_keyboard"] for b in r] == ["✍️ Reply", "✅ Close ticket"]
    await h.press("tka:c:1", uid=OWNER)
    assert any("was closed" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == USER)


async def test_language_never_leaks_between_users_or_updates(h):
    await h.ctx.set_lang(USER, "en")
    await h.say("/start")
    assert h.screen()[0].startswith("Hello")
    assert i18n.current() == "fa"                                      # context var restored after the update
    await h.say("/start", uid=OWNER)
    assert "خوش آمدید" in h.screen()[0]


# ------------------------------------------------------------------ admin side of translations ----
async def test_admin_edits_menu_titles_per_language(h):
    await h.ctx.db.execute("INSERT INTO menu_items(parent_id, kind, title, payload, sort) VALUES(NULL,'text','📘 راهنما','فارسی',50)")
    mid = await h.ctx.db.scalar("SELECT MAX(id) FROM menu_items")
    await h.ctx.set_lang(USER, "en")
    await h.say("/start")
    assert "📘 راهنما" in [b[0] for b in flat(h.screen()[1])]           # no English title yet -> Persian shown
    await h.press(f"adm:mi:{mid}:title_en", uid=OWNER)
    await h.say("📘 Guide", uid=OWNER)
    await h.press(f"adm:mi:{mid}:content_en", uid=OWNER)
    await h.say("<b>English</b> text", uid=OWNER)
    await h.say("/start")
    assert "📘 Guide" in [b[0] for b in flat(h.screen()[1])]
    await h.press(f"menu:i:{mid}")
    assert "English" in h.screen()[0]
    await h.ctx.set_lang(USER, "fa")
    await h.say("/start")
    assert "📘 راهنما" in [b[0] for b in flat(h.screen()[1])]
    await h.press(f"menu:i:{mid}")
    assert "فارسی" in h.screen()[0]
    await h.press(f"adm:mi:{mid}:title_en", uid=OWNER)                 # "." clears it again
    await h.say(".", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT title_en FROM menu_items WHERE id=?", (mid,)) is None


async def test_admin_edits_texts_and_buttons_separately_for_each_language(h):
    await h.press("adm:tx:start:en", uid=OWNER)
    assert "Welcome to the PasarGuard ads bot" in h.screen()[0]
    await h.press("adm:tx:start:en:edit", uid=OWNER)
    await h.say("Hi <b>{name}</b>, welcome!", uid=OWNER)
    assert h.ctx.texts.raw("start", "en").startswith("Hi") and "خوش آمدید" in h.ctx.texts.raw("start", "fa")
    await h.ctx.set_lang(USER, "en")
    await h.say("/start")
    assert h.screen()[0].startswith("Hi") and "welcome" in h.screen()[0]
    await h.ctx.set_lang(USER, "fa")
    await h.say("/start")
    assert "خوش آمدید" in h.screen()[0]
    await h.press("adm:tx:start:en:reset", uid=OWNER)
    assert h.ctx.texts.raw("start", "en").startswith("Hello")

    await h.press("adm:ub:pay_done:label_en", uid=OWNER)
    await h.say("💸 Paid!", uid=OWNER)
    assert h.ctx.buttons.label("pay_done", "en") == "💸 Paid!" and h.ctx.buttons.label("pay_done", "fa") == "✅ پرداخت کردم"
    await h.press("adm:ub:pay_done:label", uid=OWNER)
    await h.say("✅ پرداخت شد", uid=OWNER)
    assert h.ctx.buttons.label("pay_done", "fa") == "✅ پرداخت شد" and h.ctx.buttons.label("pay_done", "en") == "💸 Paid!"
    assert h.ctx.buttons.style("pay_done") == "success"               # editing labels keeps the colour
    await h.press("adm:ub:pay_done:reset", uid=OWNER)
    assert h.ctx.buttons.label("pay_done", "en") == "✅ I have paid"


async def test_language_button_can_be_hidden(h):
    await h.press("adm:st:t:show_lang_button", uid=OWNER)
    await h.say("/start")
    assert not any(b[1] == "lang:open" for b in flat(h.screen()[1]))


async def test_bot_profile_is_editable_per_language(h):
    await h.press("adm:bp", uid=OWNER)
    assert "English" in h.screen()[0] and "پیش‌فرض" in h.screen()[0]
    await h.press("adm:bp:desc:en", uid=OWNER)
    await h.say("Buy ad placements in the PasarGuard topic.", uid=OWNER)
    d = h.session.last("SetMyDescription")
    assert d["language_code"] == "en" and d["description"].startswith("Buy ad")
    await h.press("adm:bp:name", uid=OWNER)
    await h.say("ربات تبلیغات", uid=OWNER)
    assert "language_code" not in h.session.last("SetMyName")        # default (Persian) version


async def test_an_english_user_never_sees_persian_in_any_user_screen(h):
    """Crawl every button an ordinary English user can reach and check that no screen/button shows Persian
    (except the deliberately bilingual language picker and Persian-only data such as admin messages)."""
    from test_buttons_crawl import SKIP, build_world, keyboards
    await build_world(h)
    await h.ctx.set_lang(USER, "en")
    await h.ctx.db.execute("UPDATE menu_items SET title_en=title WHERE title_en IS NULL AND kind='text'")
    await h.ctx.db.execute("UPDATE menu_items SET title_en='Inside', payload_en='inside' WHERE title='داخل'")
    await h.ctx.db.execute("UPDATE menu_items SET title_en='📘 Guide', payload_en='<b>x</b>' WHERE title='📘 راهنما'")
    await h.ctx.db.execute("UPDATE menu_items SET title_en='🔗 Site' WHERE title='🔗 سایت'")
    await h.ctx.db.execute("UPDATE menu_items SET title_en='📂 More' WHERE title='📂 بیشتر'")
    await h.ctx.settings.set("service_enabled", True)
    seen, queue, bad = set(), [], []
    await h.say("/start")
    for cmd in ("/help", "/myorders", "/ads", "/support"):
        await h.say(cmd)

    def collect(since):
        texts = []
        for name, d in h.session.calls[since:]:
            if d.get("chat_id") != USER:
                continue
            if d.get("text"):
                texts.append(d["text"])
            for b in flat([[x for x in row] for row in (d.get("reply_markup") or {}).get("inline_keyboard", [])]):
                texts.append(b["text"])
        return texts

    start = len(h.session.calls)
    queue = [b["callback_data"] for b in keyboards(h.session.calls, 0) if b.get("callback_data") and
             not str(b.get("callback_data")).startswith("adm:")]
    for t in collect(0):
        if PERSIAN.search(t) and "زبان" not in t:
            bad.append(t)
    while queue and len(seen) < 120:
        cb = queue.pop(0)
        if cb in seen or SKIP.search(cb) or cb.startswith(("adm:", "lang:", "ord:", "tka:")):
            continue
        seen.add(cb)
        since = len(h.session.calls)
        await h.press(cb)
        for t in collect(since):
            if PERSIAN.search(t) and "زبان" not in t:
                bad.append((cb, t))
        queue += [b["callback_data"] for b in keyboards(h.session.calls, since) if b.get("callback_data")]
    assert len(seen) > 8
    assert not bad, bad[:5]
