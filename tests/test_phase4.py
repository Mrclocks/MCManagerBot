import json
from datetime import datetime

from aiogram.types import Chat, Message, Update

from conftest import OWNER, USER
from mcmanagerbot.services import orders, scheduler
from test_phase3 import setup_shop

DAY = 86400


async def to_awaiting_ad(h, days=3):
    await setup_shop(h)
    await h.press(f"ads:days:{days}")
    await h.press("ads:paid:1")
    await h.say("receipt-abc-123456")
    await h.press("ord:ok:1", uid=OWNER)


async def send_ad(h, *texts):
    await h.press("ads:ad:1")
    for t in texts:
        await h.say(t)


def topic_deletes(h):
    return [d for d in calls(h, "DeleteMessages") if d["chat_id"] == -100]


def calls(h, name):
    return [d for n, d in h.session.calls if n == name]


async def test_publish_forwards_exactly_and_schedules_deletion(h):
    await to_awaiting_ad(h)
    await send_ad(h, "تبلیغ من ⭐️", "پیام دوم")
    assert "2" in h.screen()[0]
    await h.press("ads:go:1")
    fwd = calls(h, "ForwardMessages")
    assert len(fwd) == 1 and not calls(h, "CopyMessages")           # default = exact forward (premium emoji safe)
    assert fwd[0]["chat_id"] == -100 and fwd[0]["message_thread_id"] == 5
    assert fwd[0]["from_chat_id"] == USER and len(fwd[0]["message_ids"]) == 2
    o = await orders.get(h.ctx, 1)
    pub = await h.ctx.db.fetchone("SELECT * FROM publications")
    assert o["status"] == "active" and pub["mode"] == "forward"
    assert pub["expires_at"] - pub["published_at"] == 3 * DAY and json.loads(pub["message_ids"]) == [1000, 1001]
    text = h.screen()[0]                                               # the screen itself becomes the record
    assert "منتشر شد" in text and "140" in text


async def test_copy_mode_and_protected_fallback(h):
    await to_awaiting_ad(h)
    await h.ctx.settings.set("publish_mode", "copy")
    await send_ad(h, "x ad")
    await h.press("ads:go:1")
    assert calls(h, "CopyMessages") and not calls(h, "ForwardMessages")

    h.session.calls.clear()
    await h.ctx.db.execute("DELETE FROM publications")
    await h.ctx.db.execute("INSERT INTO ad_sources(order_id, chat_id, message_id) VALUES(1, ?, 77)", (USER,))
    await h.ctx.db.execute("UPDATE orders SET status='ad_ready' WHERE id=1")
    await h.ctx.settings.set("publish_mode", "forward")
    h.session.fail_forward = "Bad Request: CHAT_FORWARDS_RESTRICTED protected content"
    from mcmanagerbot.services import publisher
    h.session.fail_forward = None
    # protected content on forward -> falls back to copy
    class P(Exception): ...
    orig = h.bot.forward_messages
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import ForwardMessages

    async def boom(**kw):
        raise TelegramBadRequest(ForwardMessages(**kw), "Bad Request: message can't be forwarded (protected)")
    h.bot.forward_messages = boom
    assert await publisher.publish(h.bot, h.ctx, 1)
    assert (await h.ctx.db.fetchone("SELECT mode FROM publications"))["mode"] == "copy"


async def test_expiry_deletes_and_notifies_with_renew(h):
    await to_awaiting_ad(h, days=1)
    await send_ad(h, "ad")
    await h.press("ads:go:1")
    pub = await h.ctx.db.fetchone("SELECT * FROM publications")
    await scheduler.tick(h.bot, h.ctx, now=pub["published_at"] + 100)
    assert not topic_deletes(h)                                     # still running
    await scheduler.tick(h.bot, h.ctx, now=pub["expires_at"] + 1)
    dele = topic_deletes(h)
    assert dele and dele[0]["chat_id"] == -100 and dele[0]["message_ids"] == [1000]
    assert (await orders.get(h.ctx, 1))["status"] == "finished"
    msg = [d for d in calls(h, "SendMessage") if d["chat_id"] == USER][-1]
    assert "به پایان رسید" in msg["text"]
    assert any(b["callback_data"] == "ads:renew:1" for r in msg["reply_markup"]["inline_keyboard"] for b in r)
    n = len(topic_deletes(h))
    await scheduler.tick(h.bot, h.ctx, now=pub["expires_at"] + 100)  # not deleted twice
    assert len(topic_deletes(h)) == n


async def test_reminder_sent_once(h):
    await to_awaiting_ad(h, days=1)
    await send_ad(h, "ad")
    await h.press("ads:go:1")
    pub = await h.ctx.db.fetchone("SELECT * FROM publications")
    t = pub["expires_at"] - 6 * 3600
    await scheduler.tick(h.bot, h.ctx, now=t)
    await scheduler.tick(h.bot, h.ctx, now=t + 30)
    rem = [d for d in calls(h, "SendMessage") if d["chat_id"] == USER and "به پایان می‌رسد" in d["text"]]
    assert len(rem) == 1


async def test_unpaid_orders_expire(h):
    await setup_shop(h)
    await h.press("ads:days:1")
    o = await orders.get(h.ctx, 1)
    await scheduler.tick(h.bot, h.ctx, now=o["updated_at"] + 23 * 3600)
    assert (await orders.get(h.ctx, 1))["status"] == "awaiting_payment"
    await scheduler.tick(h.bot, h.ctx, now=o["updated_at"] + 25 * 3600)
    assert (await orders.get(h.ctx, 1))["status"] == "expired_unpaid"


async def test_publish_failure_retries_then_alerts_admin(h):
    await to_awaiting_ad(h)
    await send_ad(h, "ad")
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import ForwardMessages

    async def boom(**kw):
        raise TelegramBadRequest(ForwardMessages(**kw), "Bad Request: chat not found")
    h.bot.forward_messages = boom
    await h.press("ads:go:1")
    o = await orders.get(h.ctx, 1)
    assert o["status"] == "ad_ready" and o["attempts"] == 1 and "chat not found" in o["last_error"]
    assert any("مشکل" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == USER)
    t = o["updated_at"]
    for i in range(2, 6):
        t += 600
        await scheduler.tick(h.bot, h.ctx, now=t)
    o = await orders.get(h.ctx, 1)
    assert o["attempts"] == 5
    assert any("5 بار" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == OWNER)
    n = len(calls(h, "SendMessage"))
    await scheduler.tick(h.bot, h.ctx, now=t + 3600)                # gives up automatically
    assert len(calls(h, "SendMessage")) == n


async def test_content_validation_limits_and_reset(h):
    await to_awaiting_ad(h)
    await h.ctx.settings.set("max_ad_messages", 2)
    await h.press("ads:ad:1")
    await h.say("/start")                                           # leaving the flow
    await h.press("ads:ad:1")
    await h.say("one")
    await h.say("two")
    await h.say("three")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ad_sources") == 2
    await h.press("ads:reset:1")
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ad_sources") == 0
    await h.press("ads:go:1")                                       # nothing to publish
    assert (await orders.get(h.ctx, 1))["status"] == "awaiting_ad"


async def test_admin_early_removal_and_extension(h):
    await to_awaiting_ad(h, days=2)
    await send_ad(h, "ad")
    await h.press("ads:go:1")
    before = (await h.ctx.db.fetchone("SELECT expires_at FROM publications"))["expires_at"]
    await h.press("ord:ext:1", uid=OWNER)
    await h.say("3", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT expires_at FROM publications"))["expires_at"] == before + 3 * DAY
    await h.press("ord:rmok:1", uid=OWNER)
    assert topic_deletes(h)
    assert (await orders.get(h.ctx, 1))["status"] == "finished"
    assert any("توسط مدیریت" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == USER)


async def test_renew_creates_new_order(h):
    await to_awaiting_ad(h, days=7)
    await h.ctx.db.execute("UPDATE orders SET status='finished' WHERE id=1")
    await h.press("ads:renew:1")
    o = await orders.get(h.ctx, 2)
    assert o["days"] == 7 and o["status"] == "awaiting_payment"
