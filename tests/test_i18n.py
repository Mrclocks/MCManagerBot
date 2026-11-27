import re

from conftest import OWNER, USER
from helpers import PERSIAN, calls, flat, keyboards, sent_to
from mcmanagerbot import commands
from mcmanagerbot.core import i18n
from mcmanagerbot.core.buttons import BTN_DEFS
from mcmanagerbot.core.i18n_en import BTN_EN, COMMANDS_EN, TEXT_EN
from mcmanagerbot.core.texts import TEXT_DEFS
from mcmanagerbot.services import scheduler

FIELD = re.compile(r"\{(\w+)\}")
TAG = re.compile(r"</?\w+[^>]*>")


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


def test_every_button_and_command_is_translated():
    import mcmanagerbot.context  # noqa: F401
    assert set(BTN_EN) == set(BTN_DEFS)
    for key, d in BTN_DEFS.items():
        assert set(FIELD.findall(BTN_EN[key])) == set(FIELD.findall(d.label)), key
        assert not PERSIAN.search(BTN_EN[key]), key
    assert set(COMMANDS_EN) == set(commands.COMMANDS_FA)
    assert not any(PERSIAN.search(v) for v in {**COMMANDS_EN, **commands.ADMIN_EN}.values())
    assert set(i18n.MISC["en"]) == set(i18n.MISC["fa"])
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
    await h.press("tk:new:bug")                                         # an old button can't skip the question
    assert "Please choose your language" in h.screen()[0]
    await h.press("lang:set:en")
    text, rows = h.screen()
    assert text.startswith("Hello") and "MrClock" in text
    labels = [b[0] for b in flat(rows)]
    assert {"💡 Feature request", "🐞 Bug report", "✉️ Personal message", "💝 Donate"} <= set(labels)
    assert await h.ctx.db.scalar("SELECT lang FROM users WHERE id=?", (USER,)) == "en"
    cmd = h.session.last("SetMyCommands")
    assert cmd["scope"]["chat_id"] == USER and cmd["commands"][0]["description"] == "🏠 Main menu"
    await h.say("/start")
    assert h.screen()[0].startswith("Hello")


async def test_admins_are_asked_too_and_get_their_panel_command_in_english(h):
    h.auto_lang = False
    await h.say("/start", uid=OWNER)
    await h.press("lang:set:en", uid=OWNER)
    assert "🛠 Admin panel" in [b[0] for b in flat(h.screen()[1])]
    cmds = h.session.last("SetMyCommands")["commands"]
    assert cmds[-1]["command"] == "admin" and "Admin panel" in cmds[-1]["description"]


async def test_language_can_be_changed_any_time(h):
    await h.ctx.set_lang(USER, "en")
    await h.say("/language")
    assert any(b[0].startswith("✅") and "English" in b[0] for b in flat(h.screen()[1]))
    await h.press("lang:set:fa")
    assert "خوش آمدید" in h.screen()[0]


async def test_maintenance_speaks_telegrams_language_before_a_choice(h):
    h.auto_lang = False
    h.codes[USER] = "en-GB"
    await h.ctx.settings.set("maintenance", True)
    await h.say("/start")
    assert "being updated" in h.screen()[0]


async def test_claim_works_before_a_language_is_chosen(h):
    h.auto_lang = False
    await h.ctx.db.execute("DELETE FROM admins")
    await h.say("/claim secret", uid=5)
    assert await h.ctx.role_of(5) == "owner"


async def test_language_never_leaks_between_users_or_updates(h):
    await h.ctx.set_lang(USER, "en")
    await h.say("/start")
    assert h.screen()[0].startswith("Hello")
    assert i18n.current() == "fa"
    await h.say("/start", uid=OWNER)
    assert "خوش آمدید" in h.screen()[0]


# ------------------------------------------------------------------ the other side speaks its own language ----
async def test_english_user_with_a_persian_admin(h):
    await h.ctx.set_lang(USER, "en")
    await h.press("tk:new:feature")
    assert "Feature request" in h.screen()[0]
    assert [b[0] for b in flat(h.screen()[1])][:3] == ["🤖 Bot", "🔄 Migration", "🎨 Template"]
    await h.press("tk:cat:feature:template")
    await h.say("Dark mode please")
    assert "registered" in h.screen()[0] and "Template" in h.screen()[0]
    card = [d for d in sent_to(h, OWNER) if "#1" in d.get("text", "")][-1]
    assert "درخواست فیچر #1" in card["text"] and "🎨 تمپلیت" in card["text"]     # the admin card stays Persian
    await h.press("tka:r:1", uid=OWNER)
    await h.say("حتماً", uid=OWNER)
    reply = [d for d in sent_to(h, USER) if "reply" in d.get("text", "")][-1]
    assert "Feature request reply" in reply["text"] and "Template" in reply["text"]
    await h.press("tka:c:1", uid=OWNER)
    assert any("was closed" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == USER)


async def test_donation_expiry_reaches_the_user_in_their_language(h):
    await h.ctx.set_lang(USER, "en")
    await h.press("pay:amt:10")
    await h.ctx.db.execute("UPDATE pay_requests SET updated_at=0")
    await scheduler.tick(h.bot, h.ctx)
    assert any("allowed time" in d.get("text", "") for d in sent_to(h, USER))


# ------------------------------------------------------------------ admin side of translations ----
async def test_admin_edits_menu_titles_per_language(h):
    await h.ctx.db.execute("INSERT INTO menu_items(parent_id, kind, title, payload, sort) VALUES(NULL,'text','📘 راهنما','فارسی',50)")
    mid = await h.ctx.db.scalar("SELECT MAX(id) FROM menu_items")
    await h.ctx.set_lang(USER, "en")
    await h.press(f"adm:mi:{mid}:title_en", uid=OWNER)
    await h.say("📘 Guide", uid=OWNER)
    await h.press(f"adm:mi:{mid}:content_en", uid=OWNER)
    await h.say("English text", uid=OWNER)
    await h.say("/start")
    assert "📘 Guide" in [b[0] for b in flat(h.screen()[1])]
    await h.press(f"menu:i:{mid}")
    assert "English" in h.screen()[0]


async def test_admin_edits_texts_and_buttons_separately_for_each_language(h):
    await h.press("adm:tx:start:en:edit", uid=OWNER)
    await h.say("Hi <b>{name}</b>, welcome!", uid=OWNER)
    assert h.ctx.texts.raw("start", "en").startswith("Hi") and "خوش آمدید" in h.ctx.texts.raw("start", "fa")
    await h.press("adm:ub:dn_paid:label_en", uid=OWNER)
    await h.say("💸 Paid!", uid=OWNER)
    assert h.ctx.buttons.label("dn_paid", "en") == "💸 Paid!" and h.ctx.buttons.label("dn_paid", "fa") == "✅ پرداخت کردم"
    assert h.ctx.buttons.style("dn_paid") == "success"
    await h.press("adm:ub:dn_paid:reset", uid=OWNER)
    assert h.ctx.buttons.label("dn_paid", "en") == "✅ I have paid"


async def test_language_button_can_be_hidden(h):
    await h.press("adm:st:t:show_lang_button", uid=OWNER)
    await h.say("/start")
    assert not any(b[1] == "lang:open" for b in flat(h.screen()[1]))


async def test_bot_profile_is_editable_per_language(h):
    await h.press("adm:bp:desc:en", uid=OWNER)
    await h.say("MrClock support: feature requests, bug reports and donations.", uid=OWNER)
    d = h.session.last("SetMyDescription")
    assert d["language_code"] == "en" and d["description"].startswith("MrClock")


async def test_an_english_user_never_sees_persian_in_any_user_screen(h):
    await h.ctx.set_lang(USER, "en")
    await h.say("/start")
    for cmd in ("/help", "/mytickets", "/donate", "/feature"):
        await h.say(cmd)
    queue = [b["callback_data"] for b in keyboards(h.session.calls) if b.get("callback_data")]
    seen, bad = set(), []
    while queue and len(seen) < 80:
        cb = queue.pop(0)
        if cb in seen or cb.startswith(("adm:", "lang:", "tka:", "prq:", "usr:")):
            continue
        seen.add(cb)
        since = len(h.session.calls)
        await h.press(cb)
        for _, d in h.session.calls[since:]:
            if d.get("chat_id") != USER:
                continue
            texts = [d.get("text") or ""] + [b["text"] for b in keyboards([("", d)])]
            bad += [(cb, t) for t in texts if PERSIAN.search(t) and "زبان" not in t]
        queue += [b["callback_data"] for b in keyboards(h.session.calls, since) if b.get("callback_data")]
    assert len(seen) > 8
    assert not bad, bad[:5]
