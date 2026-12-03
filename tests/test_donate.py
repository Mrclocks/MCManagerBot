"""Donations and payment requests sent under a conversation: wallets, receipts, review, expiry, limits."""
from conftest import OWNER, USER
from helpers import back_of, buttons, calls, callbacks, sent_to
from mcmanagerbot.services import scheduler

BEP20 = "0x3c900ac7f94398aBA69B5B7f32D69F423A93E1CC"
TRON = "TERWpbu5oN6td694YcQZCEJvxoz5Ecm6n3"


async def req(h, rid=1):
    return await h.ctx.db.fetchone("SELECT * FROM pay_requests WHERE id=?", (rid,))


async def test_default_wallets_are_the_mrclock_addresses(h):
    rows = await h.ctx.db.fetchall("SELECT network, address, enabled FROM wallets ORDER BY sort")
    assert [(r["network"], r["address"], r["enabled"]) for r in rows] == [
        ("USDT (BEP20)", BEP20, 1), ("TRON (TRC20)", TRON, 1)]


async def test_donate_end_to_end(h):
    await h.press("pay:open:donate")
    assert "دونیت" in h.screen()[0] and back_of(h) == "menu:home"
    assert {"pay:amt:5", "pay:amt:10", "pay:amt:25", "pay:amt:50"} <= set(callbacks(h))
    await h.say("12.5")
    text = h.screen()[0]
    assert "12.5$" in text and BEP20 in text and TRON in text
    assert {"pay:paid:1", "pay:cancel:1", "pay:back:1", "menu:home"} == set(callbacks(h))
    await h.press("pay:paid:1")
    assert back_of(h) == "pay:inv:1"                               # back from the receipt step = the invoice
    await h.say("0x" + "a" * 64)
    assert any("دریافت شد" in d.get("text", "") for d in sent_to(h, USER))
    assert (await req(h))["status"] == "pending_review"
    card = [d for d in sent_to(h, OWNER) if "دونیت #1" in d.get("text", "")][-1]
    cbs = [[b["callback_data"] for b in row] for row in card["reply_markup"]["inline_keyboard"]]
    assert cbs == [["prq:ok:1", "prq:no:1"], ["prq:v:1:c", f"usr:{USER}:p1"]]
    styles = [b.get("style") for b in card["reply_markup"]["inline_keyboard"][0]]
    assert styles == ["success", "danger"]                        # approve green, reject red
    await h.press("prq:ok:1", uid=OWNER)
    assert (await req(h))["status"] == "paid"
    thanks = [d for d in sent_to(h, USER) if "ممنون از حمایت" in d.get("text", "")]
    assert thanks and thanks[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "menu:home"
    await h.press("prq:ok:1", uid=OWNER)                          # a second press never pays twice
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM audit_log WHERE action='payreq_approve'") == 1


async def test_wallet_shortcode_works_in_an_edited_text(h):
    """An admin copies the shortcode by tapping it (it is pasted as code) and the text has other braces too."""
    await h.ctx.texts.set("dn_request", "💝 #{req_id} — {amount} {گزینه}\n<code>{wallets_html}</code>\n{ ok }")
    await h.press("pay:open:donate")
    await h.say("12.5")
    text = h.screen()[0]
    assert BEP20 in text and TRON in text and "{wallets_html}" not in text and "12.5$" in text
    assert "<code><b>" not in text                               # the wallet block is not put inside <code>


async def test_amount_rules_and_open_limit(h):
    await h.ctx.settings.set("pay_min_amount", 5)
    await h.press("pay:open:donate")
    await h.say("2")
    assert "مبلغ معتبر" in calls(h, "SendMessage")[-1]["text"]
    await h.say("abc")
    await h.say("-3")
    assert not await req(h)
    for _ in range(3):
        await h.press("pay:amt:10")
    await h.press("pay:open:donate")                              # unpaid donations can be continued from here
    assert [c for c in callbacks(h) if c.startswith("pay:inv:")] == ["pay:inv:3", "pay:inv:2", "pay:inv:1"]
    await h.press("pay:amt:10")
    assert "در انتظار دارید" in h.screen()[0] and "pay:inv:1" in callbacks(h)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM pay_requests") == 3


async def test_donate_without_wallets_or_switched_off(h):
    await h.ctx.db.execute("UPDATE wallets SET enabled=0")
    await h.press("pay:open:donate")
    assert "غیرفعال" in h.screen()[0]
    await h.ctx.db.execute("UPDATE wallets SET enabled=1")
    await h.ctx.db.execute("UPDATE menu_items SET enabled=0 WHERE kind='donate'")
    await h.press("pay:amt:10")                                   # an old button is refused too
    assert "غیرفعال" in h.screen()[0] and not await req(h)


async def test_reject_then_resend_and_cancel(h):
    await h.press("pay:amt:10")
    await h.press("pay:paid:1")
    await h.say("hash-123456")
    await h.press("prq:no:1", uid=OWNER)
    await h.say("پیدا نشد", uid=OWNER)
    assert (await req(h))["status"] == "rejected"
    notice = [d for d in sent_to(h, USER) if "تایید نشد" in d.get("text", "")][-1]
    assert {b["callback_data"] for row in notice["reply_markup"]["inline_keyboard"] for b in row} == {
        "pay:paid:1", "pay:cancel:1", "menu:home"}
    await h.press("pay:paid:1")
    await h.say("hash-654321")
    assert (await req(h))["status"] == "pending_review"
    await h.press("pay:amt:5")
    await h.press("pay:cancel:2")
    assert (await req(h, 2))["status"] == "cancelled"


async def test_receipt_is_never_attached_to_someone_elses_payment(h):
    await h.press("pay:amt:10", uid=3003)
    await h.press("pay:paid:1")                                   # not mine
    await h.say("hash-123456")
    assert (await req(h))["status"] == "awaiting_payment"


async def test_duplicate_receipt_is_flagged(h):
    for uid in (USER, 3003):
        await h.press("pay:amt:10", uid=uid)
    await h.press("pay:paid:1")
    await h.say("same-hash-1")
    await h.press("pay:paid:2", uid=3003)
    await h.say("same-hash-1", uid=3003)
    card = [d for d in sent_to(h, OWNER) if "دونیت #2" in d.get("text", "")][-1]
    assert "رسید تکراری" in card["text"]


async def test_unpaid_payments_expire_and_the_user_is_told(h):
    await h.press("pay:amt:10")
    await h.ctx.db.execute("UPDATE pay_requests SET updated_at=0")
    await scheduler.tick(h.bot, h.ctx)
    assert (await req(h))["status"] == "expired"
    assert any("منقضی" in d.get("text", "") or "مهلت" in d.get("text", "") for d in sent_to(h, USER))


async def test_admin_sends_a_payment_request_under_a_conversation(h):
    await h.press("tk:new:pm")
    await h.say("هزینه‌ی نصب چقدر است؟")
    await h.press("tka:p:1:c", uid=OWNER)
    await h.say("25", uid=OWNER)
    wallets = [b for b in buttons(h) if b[1].startswith("prq:w:")]
    assert len(wallets) == 2 and back_of(h) == "tka:p:1:c"
    await h.press(wallets[1][1], uid=OWNER)
    await h.say("نصب ربات", uid=OWNER)
    r = await req(h)
    assert (r["kind"], r["ticket_id"], r["amount"], r["wallet_address"]) == ("support", 1, 25.0, TRON)
    last = [d for d in sent_to(h, USER) if "درخواست پرداخت #1" in d.get("text", "")][-1]
    screen = last["text"]                                         # the user is on the conversation: it is redrawn
    assert "نصب ربات" in screen and "منتظر پرداخت" in screen and "هرچه بفرستید" in screen
    assert "pay:inv:1" in str(last["reply_markup"])               # the "pay" button stays under the conversation
    await h.press("pay:inv:1")
    assert "نصب ربات" in h.screen()[0] and TRON in h.screen()[0] and back_of(h) == "tk:v:1"
    await h.press("pay:paid:1")
    await h.say("tron-hash-1234")
    card = [d for d in sent_to(h, OWNER) if "درخواست پرداخت #1" in d.get("text", "")][-1]
    assert "tka:v:1:p1" in str(card["reply_markup"])              # the card links back to its conversation


async def test_manual_wallet_address_is_owner_only(h):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(5005, 'admin', 0)")
    await h.press("tk:new:pm")
    await h.say("سلام")
    await h.press("tka:p:1", uid=5005)
    await h.say("10", uid=5005)
    assert not any(b[1].startswith("prq:m:") for b in buttons(h))
    await h.press("prq:m:1:1000", uid=5005)
    assert not await req(h)
    await h.ctx.settings.set("manual_wallet_admins", True)         # the old setting no longer opens it to admins
    await h.press("prq:m:1:1000:c", uid=5005)
    await h.say("TON", uid=5005)
    await h.say("UQ-custom-ton-address-1234567", uid=5005)
    await h.say(".", uid=5005)
    assert not await req(h)
    # an admin who was owner when they started typing (or any forged state) can't send it either
    await h.press("prq:m:1:1000:c", uid=OWNER)
    await h.say("TON", uid=OWNER)
    await h.say("UQ-custom-ton-address-1234567", uid=OWNER)
    await h.ctx.db.execute("UPDATE admins SET role='admin' WHERE user_id=?", (OWNER,))
    await h.say(".", uid=OWNER)
    assert not await req(h)
    await h.ctx.db.execute("UPDATE admins SET role='owner' WHERE user_id=?", (OWNER,))
    await h.press("prq:m:1:1000:c", uid=OWNER)                     # the owner can
    await h.say("TON", uid=OWNER)
    await h.say("UQ-custom-ton-address-1234567", uid=OWNER)
    await h.say(".", uid=OWNER)
    assert (await req(h))["wallet_address"] == "UQ-custom-ton-address-1234567"


async def test_admin_lists_and_back_buttons(h):
    await h.press("pay:amt:10")
    await h.press("pay:paid:1")
    await h.say("hash-111111")
    await h.press("adm:pq:h", uid=OWNER)
    assert back_of(h) == "adm:home"
    await h.press("adm:pq", uid=OWNER)
    assert back_of(h) == "adm:home"
    await h.press("prq:l:pending:0:h", uid=OWNER)
    assert "prq:v:1:lph0" in callbacks(h) and back_of(h) == "adm:pq:h"
    await h.press("prq:v:1:lph0", uid=OWNER)
    assert back_of(h) == "prq:l:pending:0:h"
    await h.press("prq:cx:1:lph0", uid=OWNER)
    await h.press("prq:cxok:1:lph0", uid=OWNER)
    assert (await req(h))["status"] == "cancelled" and back_of(h) == "prq:l:pending:0:h"


async def test_pending_payments_show_on_the_panel_badge(h):
    await h.press("pay:amt:10")
    await h.press("pay:paid:1")
    await h.say("hash-222222")
    await h.say("/admin", uid=OWNER)
    assert any(b[0] == "💳 پرداخت‌ها (1)" for b in buttons(h))
    await h.press("prq:ok:1", uid=OWNER)
    await h.say("/admin", uid=OWNER)
    assert any(b[0] == "💳 پرداخت‌ها" for b in buttons(h))


async def test_wallets_are_owner_only_and_editable(h):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(5005, 'admin', 0)")
    await h.press("adm:wl", uid=5005)
    assert not any(d.get("chat_id") == 5005 for d in calls(h, "EditMessageText"))
    await h.press("adm:wlnew", uid=OWNER)
    await h.press("adm:wlk:g", uid=OWNER)
    await h.say("UQ-ton-wallet-address-123456", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM wallets") == 3
    await h.press("adm:wl:1:toggle", uid=OWNER)
    await h.press("pay:amt:10")
    assert BEP20 not in h.screen()[0] and TRON in h.screen()[0]


async def test_invoice_back_returns_to_the_amount_picker_and_drops_the_unpaid_invoice(h):
    await h.press("pay:open:donate")
    picker = h.screen()[0]
    await h.press("pay:amt:10")
    assert back_of(h) == "pay:back:1"
    await h.press("pay:paid:1")
    await h.press(back_of(h))                                     # receipt step -> the invoice
    assert "10$" in h.screen()[0] and back_of(h) == "pay:back:1"
    await h.press("pay:back:1")                                   # invoice -> the amount picker
    assert h.screen()[0] == picker
    assert (await req(h))["status"] == "awaiting_receipt"        # "I have paid" was pressed: never dropped
    await h.press("pay:amt:5")
    await h.press("pay:back:2")                                   # an invoice nobody paid is dropped
    assert h.screen()[0] == picker and (await req(h, 2))["status"] == "cancelled"
