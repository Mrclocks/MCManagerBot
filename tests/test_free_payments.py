import re

from conftest import OWNER, USER
from mcmanagerbot.services import payreq, scheduler
from test_phase3 import setup_shop

ADMIN = 5005
ADS_WALLET = "0xABCDEF1234567890ABCDEF"
DONATE_WALLET = "TDonateWallet1234567890abcdef"


def flat(rows):
    return [b for r in rows for b in r]


def sent_to(h, chat):
    return [d for n, d in h.session.calls if n in ("SendMessage", "EditMessageText") and d.get("chat_id") == chat]


def cbs(msg):
    return [b["callback_data"] for r in msg["reply_markup"]["inline_keyboard"] for b in r if b.get("callback_data")]


async def enable(h, kind):
    await h.ctx.db.execute("UPDATE menu_items SET enabled=1 WHERE kind=?", (kind,))


async def add_wallet(h, scope, network="TRON", address=DONATE_WALLET):
    return await h.ctx.db.execute("INSERT INTO wallets(network, address, scope) VALUES(?,?,?)", (network, address, scope))


async def add_admin(h, uid=ADMIN, role="admin"):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?,?,0)", (uid, role))


# ----------------------------------------------------------------------------- the two new menu buttons
async def test_donate_and_service_payment_buttons_exist_but_are_off_and_protected(h):
    rows = await h.ctx.db.fetchall("SELECT * FROM menu_items WHERE kind IN ('donate','pay_service')")
    assert {r["kind"] for r in rows} == {"donate", "pay_service"}
    assert all(r["enabled"] == 0 and r["system"] == 1 for r in rows)
    await h.say("/start")
    assert not any(b[1] and b[1].startswith("pay:open") for b in flat(h.screen()[1]))         # hidden from users
    for r in rows:
        await h.press(f"adm:mi:{r['id']}", uid=OWNER)
        assert f"adm:mi:{r['id']}:del" not in [b[1] for b in flat(h.screen()[1])]             # cannot be deleted
        await h.press(f"adm:mi:{r['id']}:toggle", uid=OWNER)                                  # but can be switched on
    await h.say("/start")
    assert {"pay:open:donate", "pay:open:service"} <= {b[1] for b in flat(h.screen()[1])}


async def test_disabled_buttons_refuse_direct_callbacks(h):
    await setup_shop(h)
    await h.press("pay:open:donate")
    assert "فعلاً غیرفعال" in h.screen()[0]


# ----------------------------------------------------------------------------- donate
async def test_donate_defaults_to_the_ads_wallets_and_runs_end_to_end(h):
    await setup_shop(h)
    await enable(h, "donate")
    await h.press("pay:open:donate")
    text, rows = h.screen()
    assert "دونیت" in text and "حداقل 1$" in text
    assert [b[1] for b in flat(rows)][:4] == ["pay:amt:5", "pay:amt:10", "pay:amt:25", "pay:amt:50"]
    await h.press("pay:amt:10")
    text, rows = h.screen()
    assert "10$" in text and ADS_WALLET in text                       # no custom wallet -> ads wallet (the default)
    assert [b[1] for b in flat(rows)] == ["pay:paid:1", "pay:cancel:1"]
    await h.press("pay:paid:1")
    assert "رسید پرداخت را بفرستید" in h.screen()[0]
    await h.say("hi")                                                  # too short to be a receipt
    assert (await payreq.get(h.ctx, 1))["status"] == "awaiting_receipt"
    await h.say("0xDONATIONHASH1234567")
    assert (await payreq.get(h.ctx, 1))["status"] == "pending_review"
    card = sent_to(h, OWNER)[-1]
    assert "دونیت #1" in card["text"] and "10$" in card["text"] and {"prq:ok:1", "prq:no:1"} <= set(cbs(card))
    await h.press("prq:ok:1", uid=OWNER)
    r = await payreq.get(h.ctx, 1)
    assert r["status"] == "paid" and r["decided_by"] == OWNER
    assert "دونیت شما دریافت شد" in sent_to(h, USER)[-1]["text"]
    assert any("تایید شد" in d.get("text", "") for n, d in h.session.calls if n == "EditMessageText" and d["chat_id"] == OWNER)
    await h.press("prq:ok:1", uid=OWNER)                              # a second press changes nothing
    assert (await payreq.get(h.ctx, 1))["decided_by"] == OWNER


async def test_custom_wallets_per_purpose_and_automatic_fallback(h):
    await setup_shop(h)
    await enable(h, "donate")
    await enable(h, "pay_service")
    await h.press("adm:wls:donate", uid=OWNER)                         # settings: custom wallet for donations
    assert "پیش‌فرض از ولت‌های تبلیغات" in h.screen()[0]
    await h.press("adm:wlnew:donate", uid=OWNER)
    await h.press("adm:wlk:r:donate", uid=OWNER)
    await h.say(DONATE_WALLET, uid=OWNER)
    w = await h.ctx.db.fetchone("SELECT * FROM wallets WHERE scope='donate'")
    assert w["network"] == "USDT (TRC20)" and w["chain"] == ""
    await h.press("pay:open:donate")
    await h.press("pay:amt:5")
    text = h.screen()[0]
    assert DONATE_WALLET in text and ADS_WALLET not in text            # donations use their own wallet
    await h.press("pay:open:service")                                  # service payments: nothing custom -> ads wallet
    await h.say("20")
    await h.say("-")
    assert ADS_WALLET in h.screen()[0] and DONATE_WALLET not in h.screen()[0]
    # disabling the custom wallet falls back to the ads wallets again
    await h.press(f"adm:wl:{w['id']}:toggle", uid=OWNER)
    await h.press("pay:open:donate")
    await h.press("pay:amt:5")
    assert ADS_WALLET in h.screen()[0]
    # ads buyers never see the custom wallets
    await h.press("ads:days:3")
    assert ADS_WALLET in h.screen()[0] and DONATE_WALLET not in h.screen()[0]


async def test_amount_rules(h):
    await setup_shop(h)
    await enable(h, "donate")
    await h.ctx.settings.set("pay_min_amount", 3)
    await h.press("pay:open:donate")
    assert "حداقل 3$" in h.screen()[0] and "pay:amt:5" in [b[1] for b in flat(h.screen()[1])]
    await h.say("2")
    assert "یک مبلغ معتبر" in sent_to(h, USER)[-1]["text"] and await h.ctx.db.scalar("SELECT COUNT(*) FROM pay_requests") == 0
    await h.say("abc")
    await h.say("999999")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM pay_requests") == 0
    await h.say("۱۲٫۵")                                                # Persian digits and decimal point
    assert (await payreq.get(h.ctx, 1))["amount"] == 12.5


async def test_open_payment_limit_and_cancel(h):
    await setup_shop(h)
    await enable(h, "donate")
    for _ in range(3):
        await h.press("pay:open:donate")
        await h.press("pay:amt:5")
    await h.press("pay:open:donate")
    assert "3 دونیت در انتظار" in h.screen()[0]
    await h.press("pay:cancel:2", uid=9999)                           # somebody else's request
    assert (await payreq.get(h.ctx, 2))["status"] == "awaiting_payment"
    await h.press("pay:cancel:2")
    assert (await payreq.get(h.ctx, 2))["status"] == "cancelled" and "لغو شد" in h.screen()[0]
    await h.press("pay:open:donate")                                   # a slot is free again
    assert "دونیت" in h.screen()[0]


# ----------------------------------------------------------------------------- service payment
async def test_service_payment_asks_for_a_note_and_reject_then_resend(h):
    await setup_shop(h)
    await enable(h, "pay_service")
    await h.press("pay:open:service")
    assert "پرداخت خدمات" in h.screen()[0] and "pay:amt" not in str(h.screen()[1])    # no presets here
    await h.say("40")
    assert "بابت چه خدمتی" in h.screen()[0]
    await h.say("ساخت پنل اختصاصی")
    text = h.screen()[0]
    assert "40$" in text and "ساخت پنل اختصاصی" in text and "پرداخت خدمات" in text
    await h.press("pay:paid:1")
    await h.say("0xSERVICEHASH1234567")
    card = sent_to(h, OWNER)[-1]["text"]
    assert "پرداخت خدمات #1" in card and "ساخت پنل اختصاصی" in card
    await h.press("prq:no:1", uid=OWNER)
    await h.say("مبلغ کم است", uid=OWNER)
    msg = sent_to(h, USER)[-1]
    assert "تایید نشد" in msg["text"] and "مبلغ کم است" in msg["text"] and "pay:paid:1" in cbs(msg)
    await h.press("pay:paid:1")
    await h.say("0xSECONDRECEIPT123456")
    assert (await payreq.get(h.ctx, 1))["status"] == "pending_review"
    await h.press("prq:ok:1", uid=OWNER)
    assert "پرداخت شما تایید شد" in sent_to(h, USER)[-1]["text"]


async def test_duplicate_receipt_is_flagged_for_the_admin(h):
    await setup_shop(h)
    await enable(h, "donate")
    for _ in range(2):
        await h.press("pay:open:donate")
        await h.press("pay:amt:5")
    for rid in (1, 2):
        await h.press(f"pay:paid:{rid}")
        await h.say("0xSAMEHASH-1234567890")
    assert "رسید تکراری" not in sent_to(h, OWNER)[-2]["text"] and "رسید تکراری" in sent_to(h, OWNER)[-1]["text"]


async def test_unpaid_requests_expire(h):
    await setup_shop(h)
    await enable(h, "donate")
    await h.press("pay:open:donate")
    await h.press("pay:amt:5")
    r = await payreq.get(h.ctx, 1)
    await scheduler.tick(h.bot, h.ctx, now=r["updated_at"] + 23 * 3600)
    assert (await payreq.get(h.ctx, 1))["status"] == "awaiting_payment"
    await scheduler.tick(h.bot, h.ctx, now=r["updated_at"] + 25 * 3600)
    assert (await payreq.get(h.ctx, 1))["status"] == "expired"
    assert "به‌دلیل پرداخت‌نشدن" in sent_to(h, USER)[-1]["text"]


# ----------------------------------------------------------------------------- payment request from support
async def open_ticket(h):
    await h.press("tk:open:support")
    await h.say("سلام، می‌خوام خدمت اضافه بخرم")


async def test_admin_sends_a_payment_request_under_a_support_message(h):
    await setup_shop(h)
    await add_wallet(h, "donate", "TRON", DONATE_WALLET)
    await open_ticket(h)
    card = [d for d in sent_to(h, OWNER) if "سلام" in d["text"]][-1]
    assert "tka:p:1" in cbs(card)                                         # the new button under the ticket message
    await h.press("tka:p:1", uid=OWNER)
    assert "مبلغ را به" in h.screen()[0]
    await h.say("abc", uid=OWNER)                                          # invalid amount
    await h.say("25.5", uid=OWNER)
    text, rows = h.screen()
    assert "25.5$" in text
    cb = [b[1] for b in flat(rows)]
    assert any(c.startswith("prq:w:1:2550:") for c in cb) and "prq:m:1:2550" in cb       # owner may type an address
    assert len([c for c in cb if c.startswith("prq:w:")]) == 2                              # ads + donate wallet, deduped
    wid = await h.ctx.db.scalar("SELECT id FROM wallets WHERE scope='donate'")
    await h.press(f"prq:w:1:2550:{wid}", uid=OWNER)
    await h.say("هزینه‌ی خدمت اضافه", uid=OWNER)
    r = await payreq.get(h.ctx, 1)
    assert (r["kind"], r["ticket_id"], r["amount"], r["wallet_address"], r["created_by"]) == (
        "support", 1, 25.5, DONATE_WALLET, OWNER)
    msg = sent_to(h, USER)[-1]
    assert "درخواست پرداخت" in msg["text"] and "25.5$" in msg["text"] and DONATE_WALLET in msg["text"]
    assert "هزینه‌ی خدمت اضافه" in msg["text"] and cbs(msg) == ["pay:paid:1", "pay:cancel:1"]
    # it is part of the ticket history and visible on the ticket page
    await h.press("tka:v:1", uid=OWNER)
    assert "درخواست‌های پرداخت این تیکت" in h.screen()[0] and "#1 — 25.5$" in h.screen()[0]
    # the user pays; the admin approves
    await h.press("pay:paid:1")
    await h.say("0xSUPPORTPAYMENT12345")
    assert "درخواست پرداخت #1" in sent_to(h, OWNER)[-1]["text"] and "🎫 تیکت #1" in sent_to(h, OWNER)[-1]["text"]
    await h.press("prq:ok:1", uid=OWNER)
    assert (await payreq.get(h.ctx, 1))["status"] == "paid"


async def test_manual_wallet_address_is_owner_only_unless_allowed(h):
    await setup_shop(h)
    await add_admin(h)
    await open_ticket(h)
    await h.press("tka:p:1", uid=ADMIN)
    await h.say("10", uid=ADMIN)
    cb = [b[1] for b in flat(h.screen()[1])]
    assert "prq:m:1:1000" not in cb and any(c.startswith("prq:w:") for c in cb)        # plain admin: pick only
    await h.press("prq:m:1:1000", uid=ADMIN)                                              # forged press is refused
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM pay_requests") == 0
    await h.press("adm:st:t:manual_wallet_admins", uid=OWNER)                           # owner allows it
    await h.press("tka:p:1", uid=ADMIN)
    await h.say("10", uid=ADMIN)
    assert "prq:m:1:1000" in [b[1] for b in flat(h.screen()[1])]
    await h.press("prq:m:1:1000", uid=ADMIN)
    await h.say("USDT (BEP20)", uid=ADMIN)
    await h.say("short", uid=ADMIN)                                                       # invalid address
    await h.say("0x1234567890abcdef1234567890", uid=ADMIN)
    await h.say(".", uid=ADMIN)                                                           # no note
    r = await payreq.get(h.ctx, 1)
    assert (r["wallet_network"], r["wallet_address"], r["created_by"]) == (
        "USDT (BEP20)", "0x1234567890abcdef1234567890", ADMIN)
    assert "0x1234567890abcdef1234567890" in sent_to(h, USER)[-1]["text"]


async def test_the_owner_can_always_type_an_address(h):
    await setup_shop(h)
    await open_ticket(h)
    await h.press("tka:p:1", uid=OWNER)
    await h.say("7", uid=OWNER)
    await h.press("prq:m:1:700", uid=OWNER)
    await h.say("Gram", uid=OWNER)
    await h.say("EQD-some-gram-address-1234567", uid=OWNER)
    await h.say("بابت تمدید", uid=OWNER)
    assert (await payreq.get(h.ctx, 1))["wallet_network"] == "Gram"


async def test_cannot_request_payment_on_a_closed_ticket_or_without_permission(h):
    await setup_shop(h)
    await open_ticket(h)
    await h.press("tka:c:1", uid=OWNER)
    await h.press("tka:p:1", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM pay_requests") == 0
    await h.ctx.db.execute("UPDATE tickets SET status='open'")
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(6006, 'approver', 0)")
    await h.press("tka:p:1", uid=6006)                                                   # approvers don't handle support
    assert "مبلغ را به" not in (h.screen()[0] or "")


async def test_admin_can_cancel_and_lists_show_everything(h):
    await setup_shop(h)
    await enable(h, "donate")
    await h.press("pay:open:donate")
    await h.press("pay:amt:5")
    await h.press("adm:ord", uid=OWNER)
    assert "adm:pq" in str(h.screen()[1])
    await h.press("adm:pq", uid=OWNER)
    await h.press("prq:l:open:0", uid=OWNER)
    assert "prq:v:1" in str(h.screen()[1])
    await h.press("prq:v:1", uid=OWNER)
    assert "prq:cx:1" in str(h.screen()[1])
    await h.press("prq:cxok:1", uid=OWNER)
    assert (await payreq.get(h.ctx, 1))["status"] == "cancelled"
    assert "لغو شد" in sent_to(h, USER)[-1]["text"]
    await h.press("prq:l:done:0", uid=OWNER)
    assert "prq:v:1" in str(h.screen()[1])


async def test_pending_payments_show_on_the_panel_badge(h):
    await setup_shop(h)
    await enable(h, "donate")
    await h.press("pay:open:donate")
    await h.press("pay:amt:5")
    await h.press("pay:paid:1")
    await h.say("0xBADGEHASH1234567")
    await h.say("/admin", uid=OWNER)
    assert "(1)" in str(h.screen()[1])


# ----------------------------------------------------------------------------- English buyers
async def test_everything_is_english_for_an_english_payer(h):
    await setup_shop(h)
    await enable(h, "donate")
    await enable(h, "pay_service")
    await h.ctx.set_lang(USER, "en")
    await h.say("/start")
    labels = [b[0] for b in flat(h.screen()[1])]
    assert "💝 Donate" in labels and "💳 Service payment" in labels
    await h.press("pay:open:donate")
    assert "Thank you for supporting us" in h.screen()[0] and "💲 5$" in [b[0] for b in flat(h.screen()[1])]
    await h.say("2.5")
    text = h.screen()[0]
    assert "Donation" in text and "2.5$" in text and "Send exactly the amount above" in text
    assert [b[0] for b in flat(h.screen()[1])] == ["✅ I have paid", "✖️ Cancel"]
    await h.press("pay:paid:1")
    await h.say("0xENGLISHDONATION12345")
    assert "receipt of your donation was received" in sent_to(h, USER)[-1]["text"]
    assert "دونیت #1" in sent_to(h, OWNER)[-1]["text"]                  # the admin card stays Persian
    await h.press("prq:ok:1", uid=OWNER)
    assert "Your donation was received" in sent_to(h, USER)[-1]["text"]
    await h.press("pay:open:service")
    await h.say("30")
    assert "what service are you paying for" in h.screen()[0]
    await h.say("Custom panel")
    assert "📝 For: Custom panel" in h.screen()[0] and "Service payment" in h.screen()[0]
    await h.press("pay:paid:2")
    await h.say("0xENGLISHSERVICE1234567")
    await h.press("prq:no:2", uid=OWNER)
    await h.say("amount too low", uid=OWNER)
    rej = sent_to(h, USER)[-1]
    assert "service payment #2 was not accepted" in rej["text"] and "amount too low" in rej["text"]
    assert [b["text"] for r in rej["reply_markup"]["inline_keyboard"] for b in r] == ["📤 Send a new receipt", "✖️ Cancel"]


async def test_a_support_payment_request_arrives_in_the_users_language(h):
    await setup_shop(h)
    await h.ctx.set_lang(USER, "en")
    await open_ticket(h)
    await h.press("tka:p:1", uid=OWNER)
    await h.say("12", uid=OWNER)
    wid = await h.ctx.db.scalar("SELECT id FROM wallets")
    await h.press(f"prq:w:1:1200:{wid}", uid=OWNER)
    await h.say("extra feature", uid=OWNER)
    msg = sent_to(h, USER)[-1]
    assert "Payment request" in msg["text"] and "Amount: <b>12$</b>" in msg["text"] and "📝 For: extra feature" in msg["text"]
    assert not re.search("[؀-ۿ]", msg["text"])
    assert [b["text"] for r in msg["reply_markup"]["inline_keyboard"] for b in r] == ["✅ I have paid", "✖️ Cancel"]


# ----------------------------------------------------------------------------- settings stay simple
async def test_settings_stay_categorized(h):
    await h.press("adm:c:sell", uid=OWNER)
    text, rows = h.screen()
    cb = [b[1] for b in flat(rows)]
    assert {"adm:pr", "adm:wl", "adm:wls:donate", "adm:wls:service", "adm:st:n:pay_min_amount"} <= set(cb)
    assert len(cb) <= 12                                                  # still a short, readable page
    await h.press("adm:st:n:pay_min_amount", uid=OWNER)
    await h.say("5", uid=OWNER)
    assert h.ctx.settings.get("pay_min_amount") == 5
    await h.press("adm:c:support", uid=OWNER)
    assert "adm:st:t:manual_wallet_admins" in [b[1] for b in flat(h.screen()[1])]


async def test_ads_are_unaffected_by_donate_wallets(h):
    await add_wallet(h, "donate")                                          # only a donate wallet exists
    from mcmanagerbot.services import orders
    assert "ولت" in await orders.readiness(h.ctx)                          # ads still need their own wallet
    assert any("ولت" in i for i in await orders.setup_issues(h.ctx))
    await h.press("ads:start")
    assert "موقتاً" in h.screen()[0]


async def test_a_stale_preset_button_still_works_without_conversation_state(h):
    await setup_shop(h)
    await enable(h, "donate")
    await h.press("pay:amt:10")                       # no /open before (e.g. the bot restarted): still handled
    assert (await payreq.get(h.ctx, 1))["amount"] == 10
    await h.ctx.settings.set("pay_min_amount", 20)
    await h.press("pay:amt:10")                       # below the (new) minimum -> refused, nothing created
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM pay_requests") == 1
    await h.ctx.db.execute("UPDATE menu_items SET enabled=0 WHERE kind='donate'")
    await h.press("pay:amt:25")
    assert "فعلاً غیرفعال" in h.screen()[0] and await h.ctx.db.scalar("SELECT COUNT(*) FROM pay_requests") == 1


# ----------------------------------------------------------------------------- every stage editable per section
SECTION_KEYS = {"donate": "dn", "service": "sp", "support": "rq"}


async def mark_all(h, p, lang="fa"):
    """Give every text of section `p` a unique marker so we can see exactly which stage shows what."""
    from mcmanagerbot.core.texts import TEXT_DEFS
    keys = [k for k in TEXT_DEFS if k.startswith(p + "_")]
    for k in keys:
        await h.ctx.texts.set(k, f"⟦{k}⟧ {{req_id}}", lang)
    return keys


def last_text(h, chat=USER):
    return sent_to(h, chat)[-1]["text"]


async def test_every_stage_of_the_donate_section_has_its_own_text(h):
    await setup_shop(h)
    await enable(h, "donate")
    keys = await mark_all(h, "dn")
    await mark_all(h, "sp")                                   # other sections get markers too: they must never leak
    await mark_all(h, "rq")
    await h.press("pay:open:donate");           assert "⟦dn_intro⟧" in last_text(h)
    await h.say("0");                           assert "⟦dn_bad_amount⟧" in last_text(h)
    await h.press("pay:amt:5");                 assert "⟦dn_request⟧" in last_text(h)
    await h.press("pay:paid:1");                assert "⟦dn_ask_receipt⟧" in last_text(h)
    await h.say("hi");                          assert "⟦dn_receipt_bad⟧" in last_text(h)
    await h.say("0xDONATESTAGES123456");        assert "⟦dn_receipt_received⟧" in last_text(h)
    await h.press("prq:ok:1", uid=OWNER);       assert "⟦dn_approved⟧" in last_text(h)
    await h.press("pay:amt:5")
    await h.press("pay:paid:2")
    await h.say("0xDONATESTAGES654321")
    await h.press("prq:no:2", uid=OWNER)
    await h.say("why", uid=OWNER);              assert "⟦dn_rejected⟧" in last_text(h)
    await h.press("pay:amt:5")
    await h.press("pay:cancel:3");              assert "⟦dn_cancelled⟧" in last_text(h)
    await h.press("pay:paid:3");                assert "⟦dn_gone⟧" in last_text(h)
    await h.press("pay:amt:5")
    r = await payreq.get(h.ctx, 4)
    await scheduler.tick(h.bot, h.ctx, now=r["updated_at"] + 25 * 3600)
    assert "⟦dn_expired⟧" in last_text(h)
    for _ in range(3):
        await h.press("pay:amt:5")
    await h.press("pay:open:donate");           assert "⟦dn_too_many⟧" in last_text(h)
    await h.ctx.db.execute("UPDATE menu_items SET enabled=0 WHERE kind='donate'")
    await h.press("pay:open:donate");           assert "⟦dn_off⟧" in last_text(h)
    assert len(keys) == 13                                    # intro, bad_amount, request, receipt x3, approved, rejected, cancelled, expired, gone, off, too_many
    everything = " ".join(d.get("text", "") for n, d in h.session.calls)
    assert "⟦sp_" not in everything and "⟦rq_" not in everything


async def test_every_stage_of_the_service_section_has_its_own_text(h):
    await setup_shop(h)
    await enable(h, "pay_service")
    keys = await mark_all(h, "sp")
    await mark_all(h, "dn")
    await mark_all(h, "rq")
    await h.press("pay:open:service");          assert "⟦sp_intro⟧" in last_text(h)
    await h.say("0");                           assert "⟦sp_bad_amount⟧" in last_text(h)
    await h.say("30");                          assert "⟦sp_ask_note⟧" in last_text(h)
    await h.say("panel");                       assert "⟦sp_request⟧" in last_text(h)
    await h.press("pay:paid:1");                assert "⟦sp_ask_receipt⟧" in last_text(h)
    await h.say("x");                           assert "⟦sp_receipt_bad⟧" in last_text(h)
    await h.say("0xSERVICESTAGES12345");        assert "⟦sp_receipt_received⟧" in last_text(h)
    await h.press("prq:ok:1", uid=OWNER);       assert "⟦sp_approved⟧" in last_text(h)
    await h.press("pay:open:service")
    await h.say("30")
    await h.say("-")
    await h.press("pay:paid:2")
    await h.say("0xSERVICESTAGES54321")
    await h.press("prq:no:2", uid=OWNER)
    await h.say("why", uid=OWNER);              assert "⟦sp_rejected⟧" in last_text(h)
    await h.press("pay:cancel:2");              assert "⟦sp_cancelled⟧" in last_text(h)
    await h.press("pay:paid:2");                assert "⟦sp_gone⟧" in last_text(h)
    for _ in range(3):
        await h.press("pay:open:service")
        await h.say("30")
        await h.say("-")
    await h.press("pay:open:service");          assert "⟦sp_too_many⟧" in last_text(h)
    r = await payreq.get(h.ctx, 3)
    await scheduler.tick(h.bot, h.ctx, now=r["updated_at"] + 25 * 3600)
    assert "⟦sp_expired⟧" in last_text(h)
    await h.ctx.db.execute("UPDATE menu_items SET enabled=0 WHERE kind='pay_service'")
    await h.press("pay:open:service");          assert "⟦sp_off⟧" in last_text(h)
    assert len(keys) == 14
    everything = " ".join(d.get("text", "") for n, d in h.session.calls)
    assert "⟦dn_" not in everything and "⟦rq_" not in everything


async def test_every_stage_of_the_support_payment_request_has_its_own_text(h):
    await setup_shop(h)
    keys = await mark_all(h, "rq")
    await mark_all(h, "dn")
    await mark_all(h, "sp")
    await open_ticket(h)
    wid = await h.ctx.db.scalar("SELECT id FROM wallets")

    async def request(note="n"):
        await h.press("tka:p:1", uid=OWNER)
        await h.say("9", uid=OWNER)
        await h.press(f"prq:w:1:900:{wid}", uid=OWNER)
        await h.say(note, uid=OWNER)

    await request();                            assert "⟦rq_request⟧" in last_text(h)
    await h.press("pay:paid:1");                assert "⟦rq_ask_receipt⟧" in last_text(h)
    await h.say("x");                           assert "⟦rq_receipt_bad⟧" in last_text(h)
    await h.say("0xREQUESTSTAGES12345");        assert "⟦rq_receipt_received⟧" in last_text(h)
    await h.press("prq:ok:1", uid=OWNER);       assert "⟦rq_approved⟧" in last_text(h)
    await request()
    await h.press("pay:paid:2")
    await h.say("0xREQUESTSTAGES54321")
    await h.press("prq:no:2", uid=OWNER)
    await h.say("why", uid=OWNER);              assert "⟦rq_rejected⟧" in last_text(h)
    await h.press("pay:cancel:2");              assert "⟦rq_cancelled⟧" in last_text(h)
    await h.press("pay:paid:2");                assert "⟦rq_gone⟧" in last_text(h)
    await request()
    r = await payreq.get(h.ctx, 3)
    await scheduler.tick(h.bot, h.ctx, now=r["updated_at"] + 25 * 3600)
    assert "⟦rq_expired⟧" in last_text(h)
    assert len(keys) == 9
    everything = " ".join(d.get("text", "") for n, d in h.session.calls if d.get("chat_id") == USER)
    assert "⟦dn_" not in everything and "⟦sp_" not in everything


async def test_english_texts_of_each_section_are_edited_separately(h):
    await setup_shop(h)
    await enable(h, "donate")
    await enable(h, "pay_service")
    await h.ctx.set_lang(USER, "en")
    await h.press("adm:tx:dn_request:en", uid=OWNER)                       # the admin's editor, English tab
    assert "Donation" in h.screen()[0]
    await h.press("adm:tx:dn_request:en:edit", uid=OWNER)
    await h.say("🎁 Thanks! Pay {amount} → {wallets_html}", uid=OWNER)
    await h.press("pay:open:donate")
    await h.press("pay:amt:5")
    assert "🎁 Thanks! Pay 5$" in h.screen()[0] and ADS_WALLET in h.screen()[0]
    await h.press("pay:open:service")
    await h.say("30")
    await h.say("-")
    assert "Service payment" in h.screen()[0] and "🎁" not in h.screen()[0]       # the service text is untouched
    assert "ولت" not in h.screen()[0]
    await h.ctx.set_lang(USER, "fa")                                           # Persian donors keep the Persian text
    await h.press("pay:open:donate")
    await h.press("pay:amt:5")
    assert "دونیت" in h.screen()[0] and "🎁" not in h.screen()[0]


async def test_buttons_of_each_section_are_edited_separately(h):
    await setup_shop(h)
    await enable(h, "donate")
    await enable(h, "pay_service")
    await h.press("adm:ub:dn_paid:label", uid=OWNER)
    await h.say("💝 پرداخت شد", uid=OWNER)
    await h.press("adm:ub:sp_cancel:label_en", uid=OWNER)
    await h.say("✖️ Never mind", uid=OWNER)
    await h.press("pay:open:donate")
    await h.press("pay:amt:5")
    assert "💝 پرداخت شد" in [b[0] for b in flat(h.screen()[1])]
    await h.press("pay:open:service")
    await h.say("30")
    await h.say("-")
    assert "✅ پرداخت کردم" in [b[0] for b in flat(h.screen()[1])]            # the service button is untouched
    await h.ctx.set_lang(USER, "en")
    await h.press("pay:open:service")
    await h.say("30")
    await h.say("-")
    assert "✖️ Never mind" in [b[0] for b in flat(h.screen()[1])]
    assert h.ctx.buttons.label("rq_cancel", "en") == "✖️ Cancel"             # the third section is untouched


async def test_the_editor_lists_each_section_as_its_own_group(h):
    await h.press("adm:tx", uid=OWNER)
    cb = [b[1] for b in flat(h.screen()[1])]
    assert {"adm:txg:pay_dn", "adm:txg:pay_sp", "adm:txg:pay_rq"} <= set(cb)
    for group, n in (("pay_dn", 13), ("pay_sp", 14), ("pay_rq", 9)):
        await h.press(f"adm:txg:{group}", uid=OWNER)
        assert len([b for b in flat(h.screen()[1]) if b[1].startswith("adm:tx:")]) == n, group
    await h.press("adm:txg:pay_sp", uid=OWNER)
    assert len([b for b in flat(h.screen()[1]) if b[1].startswith("adm:tx:")]) == 14
    await h.press("adm:ub", uid=OWNER)
    assert {"adm:ubg:pay_dn", "adm:ubg:pay_sp", "adm:ubg:pay_rq"} <= {b[1] for b in flat(h.screen()[1])}
    await h.press("adm:ubg:pay_dn", uid=OWNER)
    assert {"adm:ub:dn_paid", "adm:ub:dn_cancel", "adm:ub:dn_resend", "adm:ub:dn_amount"} <= {b[1] for b in flat(h.screen()[1])}
