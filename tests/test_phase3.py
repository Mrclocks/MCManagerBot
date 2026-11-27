from datetime import datetime

from aiogram.types import Chat, Message, PhotoSize, Update

from conftest import OWNER, USER
from mcmanagerbot.core import jdate
from mcmanagerbot.services import orders

ADMIN2 = 3003


def test_jalali():
    assert jdate.g2j(2026, 11, 19) == (1405, 8, 28)
    assert jdate.g2j(2025, 3, 21) == (1404, 1, 1)
    assert jdate.g2j(2024, 3, 20) == (1403, 1, 1)


async def setup_shop(h):
    await h.ctx.db.execute("INSERT INTO wallets(network, address) VALUES('USDT (BEP20)', '0xABCDEF1234567890ABCDEF')")
    await h.ctx.db.execute("INSERT INTO destinations(name, chat_id, thread_id, is_default) VALUES('g', -100, 5, 1)")
    await h.ctx.settings.set("price_per_day", 2.0)


def all_text(h):
    return " ".join(str(d) for n, d in h.session.calls)


async def test_ads_unavailable_until_configured(h):
    await h.press("ads:start")
    assert "موقتاً" in h.screen()[0]
    await setup_shop(h)
    await h.press("ads:start")
    text, rows = h.screen()
    assert "تبلیغات پاسارگارد" in text
    labels = [b[0] for r in rows for b in r]
    assert any("7 روز" in l and "12.6$" in l for l in labels) and any("مدت دلخواه" in l for l in labels)


async def test_full_flow_approve(h):
    await setup_shop(h)
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'approver', 0)", (ADMIN2,))
    await h.press("ads:days:7")
    text, rows = h.screen()
    assert "12.6$" in text and "0xABCDEF1234567890ABCDEF" in text and "<code>" in text
    oid = 1
    await h.press(f"ads:paid:{oid}")
    assert "رسید" in h.screen()[0]
    await h.say("0xTXHASH1234567890")
    o = await orders.get(h.ctx, oid)
    assert o["status"] == "pending_review" and o["receipt_kind"] == "text"
    cards = [d for n, d in h.session.calls if n == "SendMessage" and d["chat_id"] in (OWNER, ADMIN2)]
    assert {d["chat_id"] for d in cards} == {OWNER, ADMIN2}
    assert "0xTXHASH1234567890" in cards[0]["text"] and "7 روز" in cards[0]["text"]
    cbs = [b["callback_data"] for r in cards[0]["reply_markup"]["inline_keyboard"] for b in r]
    assert f"ord:ok:{oid}" in cbs and f"ord:no:{oid}" in cbs

    await h.press(f"ord:ok:{oid}", uid=ADMIN2)
    assert (await orders.get(h.ctx, oid))["status"] == "awaiting_ad"
    msgs = [d for n, d in h.session.calls if n == "SendMessage" and d["chat_id"] == USER]
    assert "پرداخت شما تایید شد" in msgs[-1]["text"]
    assert any(b["callback_data"] == f"ads:ad:{oid}" for r in msgs[-1]["reply_markup"]["inline_keyboard"] for b in r)
    # cards of both admins got edited & lost their buttons
    edits = [d for n, d in h.session.calls if n == "EditMessageText" and "تایید شد" in d.get("text", "")]
    assert {d["chat_id"] for d in edits} >= {OWNER, ADMIN2}
    # a second admin pressing approve again is a no-op
    await h.press(f"ord:ok:{oid}", uid=OWNER)
    assert (await orders.get(h.ctx, oid))["decided_by"] == ADMIN2


async def test_reject_then_resend(h):
    await setup_shop(h)
    await h.press("ads:days:3")
    await h.press("ads:paid:1")
    await h.say("not-a-hash-but-ok")
    await h.press("ord:no:1", uid=OWNER)
    await h.say("مبلغ کم است", uid=OWNER)
    o = await orders.get(h.ctx, 1)
    assert o["status"] == "rejected" and o["reject_reason"] == "مبلغ کم است"
    msg = [d for n, d in h.session.calls if n == "SendMessage" and d["chat_id"] == USER][-1]
    assert "مبلغ کم است" in msg["text"]
    await h.press("ads:paid:1")                       # user re-sends
    await h.say("second-receipt-123")
    assert (await orders.get(h.ctx, 1))["status"] == "pending_review"


async def test_admin_changes_days(h):
    await setup_shop(h)
    await h.press("ads:days:3")
    await h.press("ads:paid:1")
    await h.say("receipt-abc-123")
    await h.press("ord:days:1", uid=OWNER)
    await h.say("۵", uid=OWNER)
    assert (await orders.get(h.ctx, 1))["days"] == 5


async def test_photo_receipt_and_duplicate_warning(h):
    await setup_shop(h)
    for oid in (1, 2):
        await h.press("ads:days:1")
        await h.press(f"ads:paid:{oid}")
        msg = Message(message_id=50 + oid, date=datetime.now(), chat=Chat(id=USER, type="private"),
                      from_user=h.user(USER), photo=[PhotoSize(file_id="F1", file_unique_id="UNIQ", width=1, height=1)])
        await h.dp.feed_update(h.bot, Update(update_id=900 + oid, message=msg))
    photos = [d for n, d in h.session.calls if n == "SendPhoto"]
    assert len(photos) == 2 and "رسید تکراری" in photos[1]["caption"] and "رسید تکراری" not in photos[0]["caption"]


async def test_custom_days_and_limits(h):
    await setup_shop(h)
    await h.press("ads:custom")
    await h.say("999")
    assert "بین" in h.screen()[0]
    await h.say("10")
    assert "10 روز" in h.screen()[0]
    # open-order limit
    await h.ctx.settings.set("max_open_orders", 1)
    await h.press("ads:days:1")
    assert "سفارش باز" in h.screen()[0]


async def test_cancel_and_foreign_order(h):
    await setup_shop(h)
    await h.press("ads:days:1")
    await h.press("ads:cancel:1", uid=9999)           # someone else's order
    assert (await orders.get(h.ctx, 1))["status"] == "awaiting_payment"
    await h.press("ads:cancel:1")
    assert (await orders.get(h.ctx, 1))["status"] == "cancelled"


async def test_receipt_rejects_garbage(h):
    await setup_shop(h)
    await h.press("ads:days:1")
    await h.press("ads:paid:1")
    await h.say("hi")                                  # too short
    assert (await orders.get(h.ctx, 1))["status"] == "awaiting_receipt"
    assert "فقط متن" in h.screen()[0]


async def test_admin_order_lists(h):
    await setup_shop(h)
    await h.press("ads:days:1")
    await h.press("ads:paid:1")
    await h.say("receipt-xyz-999")
    await h.press("adm:ord", uid=OWNER)
    assert "(1)" in str(h.screen()[1])
    await h.press("ord:l:pending:0", uid=OWNER)
    assert "#1" in str(h.screen()[1])
    await h.press("ord:v:1", uid=OWNER)
    assert "ord:ok:1" in str(h.screen()[1])
    await h.press("ord:cxok:1", uid=OWNER)
    assert (await orders.get(h.ctx, 1))["status"] == "cancelled"
