"""Shortcodes in every form, and a payment request as part of its conversation: one notification with a "pay"
button, its line in the conversation with a live status, the "pay" button under the conversation while unpaid, and
every outcome (approved / rejected / cancelled / expired) told through the conversation."""
import time

from conftest import OWNER, USER
from helpers import back_of, callbacks, sent_to
from mcmanagerbot.services import scheduler


async def request(h, amount="25", note="نصب ربات"):
    await h.press("tk:new:pm")
    await h.say("هزینه‌ی نصب چقدر است؟")
    await h.press("menu:home")                                   # the user left: things arrive as notifications
    await h.press("tka:p:1:c", uid=OWNER)
    await h.say(amount, uid=OWNER)
    wallet = [c for c in callbacks(h) if c.startswith("prq:w:")][0]
    await h.press(wallet, uid=OWNER)
    await h.say(note, uid=OWNER)


def to_user(h, needle):
    return [d for d in sent_to(h, USER) if needle in d.get("text", "")]


def cbs(d):
    return [b["callback_data"] for r in d["reply_markup"]["inline_keyboard"] for b in r]


async def test_shortcodes_copied_from_the_preview_work_and_are_saved_as_shortcodes(h):
    await h.ctx.texts.set("rq_request", "💳 #‹req_id› — ‹amount›‹note_line_html›\n\n‹wallets_html›")   # an old save
    await request(h)
    await h.press("pay:inv:1")
    text = h.screen()[0]
    assert "‹" not in text and "#1 — 25$" in text and "نصب ربات" in text and "<code>" in text
    await h.press("adm:tx:rq_request:edit", uid=OWNER)
    await h.say("💳 #‹req_id› {amount} {amonut}", uid=OWNER)
    assert h.ctx.texts.raw("rq_request") == "💳 #{req_id} {amount} {amonut}"
    warn = [d for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == OWNER][-2]["text"]
    assert "{amonut}" in warn and "{amount}" not in warn                      # the typo is pointed out


async def test_a_request_is_the_conversations_notification_with_a_pay_button(h):
    await request(h)
    note = to_user(h, "درخواست پرداخت")[-1]
    assert "25$" in note["text"] and "نصب ربات" in note["text"] and "#1" in note["text"]
    assert cbs(note) == ["pay:inv:1", "tk:v:1", "tk:later:1"]
    assert await h.ctx.db.scalar("SELECT user_notif FROM tickets WHERE id=1")
    await h.press("tk:v:1")                                      # in the conversation: its line and the button
    assert "💳 <b>درخواست پرداخت #1</b> · 25$ · ⏳ منتظر پرداخت" in h.screen()[0] and "pay:inv:1" in callbacks(h)
    await h.press("pay:inv:1")
    assert back_of(h) == "tk:v:1"
    await h.press("tk:mine")
    assert [c for c in callbacks(h) if c.startswith("tk:v:")] and "💳" in [b[0] for r in h.screen()[1] for b in r][0]


async def test_receipt_review_and_approval_go_through_the_conversation(h):
    await request(h)
    await h.press("pay:paid:1")
    await h.say("tron-hash-123456")
    assert "tk:v:1" in cbs(to_user(h, "دریافت شد")[-1])           # "receipt received" leads back to the conversation
    await h.press("pay:inv:1")                                    # an old "pay" button: it says where it is at
    assert "دریافت شد" in h.screen()[0]
    await h.press("tk:v:1")
    assert "🔎 در انتظار تایید" in h.screen()[0] and "pay:inv:1" not in callbacks(h)
    await h.press("menu:home")
    await h.press("prq:ok:1", uid=OWNER)
    thanks = to_user(h, "تایید شد")[-1]
    assert cbs(thanks) == ["tk:v:1", "tk:later:1"]                # the conversation's notification, not a stray message
    await h.press("tk:v:1")
    assert "✅ پرداخت‌شده" in h.screen()[0]


async def test_rejection_and_admin_cancel_go_through_the_conversation(h):
    await request(h)
    await h.press("pay:paid:1")
    await h.say("tron-hash-123456")
    await h.press("menu:home")
    await h.press("prq:no:1", uid=OWNER)
    await h.say("پیدا نشد", uid=OWNER)
    rejected = to_user(h, "تایید نشد")[-1]
    assert cbs(rejected) == ["pay:paid:1", "pay:cancel:1", "tk:v:1", "tk:later:1"]
    await h.press("tk:v:1")
    assert "❌ رد شده" in h.screen()[0] and "pay:inv:1" in callbacks(h)      # it can be paid again
    await h.press("menu:home")
    await h.press("prq:cxok:1", uid=OWNER)
    assert cbs(to_user(h, "لغو شد")[-1]) == ["tk:v:1", "tk:later:1"]


async def test_an_expired_request_is_told_through_the_conversation(h):
    await request(h)
    await scheduler.expire_payreqs(h.bot, h.ctx, int(time.time()) + 30 * 86400)
    assert cbs(to_user(h, "مهلت")[-1]) == ["tk:v:1", "tk:later:1"]
    await h.press("tk:v:1")
    assert "⌛️ منقضی" in h.screen()[0] and "pay:inv:1" not in callbacks(h)
