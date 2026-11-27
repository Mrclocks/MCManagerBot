from datetime import datetime

from aiogram.types import Chat, Message, Update

from conftest import OWNER, USER
from mcmanagerbot.services import orders
from test_phase3 import setup_shop
from test_phase4 import calls, send_ad, to_awaiting_ad


async def test_selling_needs_only_a_wallet_and_admins_get_the_reason(h):
    await h.ctx.db.execute("INSERT INTO wallets(network, address) VALUES('USDT (BEP20)', '0xABCDEF1234567890ABCDEF')")
    await h.press("ads:start")                                   # no destination yet: still open
    assert "تبلیغات پاسارگارد" in h.screen()[0] and "موقتاً" not in h.screen()[0]
    await h.ctx.db.execute("DELETE FROM wallets")
    await h.press("ads:start")
    assert "موقتاً" in h.screen()[0] and "پیام برای ادمین" not in h.screen()[0]
    await h.press("ads:start", uid=OWNER)
    assert "پیام برای ادمین" in h.screen()[0] and "ولت" in h.screen()[0]


async def test_panel_shows_setup_checklist_until_configured(h):
    await h.say("/admin", uid=OWNER)
    t = h.screen()[0]
    assert "ولت" in t and "/settopic" in t
    await setup_shop(h)
    await h.say("/admin", uid=OWNER)
    assert "برای راه‌اندازی کامل" not in h.screen()[0]


async def test_category_screens_show_values_and_status(h):
    await h.press("adm:c:sell", uid=OWNER)
    t, rows = h.screen()
    assert "ولت‌های فعال: 0" in t and any("تایید پرداخت" in b[0] and "دستی" in b[0] for r in rows for b in r)
    await h.press("adm:st:n:order_ttl_hours", uid=OWNER)
    await h.say("48", uid=OWNER)
    assert h.ctx.settings.get("order_ttl_hours") == 48 and "48" in str(h.screen()[1])
    await h.press("adm:c:pub", uid=OWNER)
    assert "مقصدهای فعال: 0" in h.screen()[0] and any("حالت انتشار" in b[0] for r in h.screen()[1] for b in r)


async def test_back_buttons_lead_to_the_right_category(h):
    for opener, expect in (("adm:pr", "adm:c:sell"), ("adm:wl", "adm:c:sell"), ("adm:dst", "adm:c:pub"),
                           ("adm:ub", "adm:c:look"), ("adm:tx", "adm:c:look"), ("adm:ad", "adm:c:people"),
                           ("adm:usr", "adm:c:people"), ("adm:bk", "adm:c:sys")):
        await h.press(opener, uid=OWNER)
        assert any(b[1] == expect for r in h.screen()[1] for b in r), opener


async def test_manual_publish_mode_flow(h):
    await to_awaiting_ad(h)
    await h.ctx.settings.set("publish_approval", "manual")
    await send_ad(h, "my ad")
    await h.press("ads:go:1")
    assert (await orders.get(h.ctx, 1))["status"] == "ad_review"
    assert not calls(h, "ForwardMessages") or all(d["chat_id"] != -100 for d in calls(h, "ForwardMessages"))
    assert any("برای بررسی" in d.get("text", "") for n, d in h.session.calls if n == "EditMessageText")
    prev = [d for d in calls(h, "ForwardMessages") if d["chat_id"] == OWNER]
    assert prev and prev[0]["from_chat_id"] == USER                 # admin sees the ad itself
    # nothing is published by the scheduler while waiting
    from mcmanagerbot.services import scheduler
    await scheduler.tick(h.bot, h.ctx, now=10 ** 10)
    assert not any(d["chat_id"] == -100 for d in calls(h, "ForwardMessages"))
    await h.press("ord:pub:1", uid=OWNER)
    assert (await orders.get(h.ctx, 1))["status"] == "active"
    assert any(d["chat_id"] == -100 for d in calls(h, "ForwardMessages"))


async def test_manual_mode_reject_asks_user_to_fix(h):
    await to_awaiting_ad(h)
    await h.ctx.settings.set("publish_approval", "manual")
    await send_ad(h, "bad ad")
    await h.press("ads:go:1")
    await h.press("ord:adno:1", uid=OWNER)
    await h.say("متن را کوتاه‌تر کنید", uid=OWNER)
    o = await orders.get(h.ctx, 1)
    assert o["status"] == "awaiting_ad" and await h.ctx.db.scalar("SELECT COUNT(*) FROM ad_sources") == 0
    msg = [d for d in calls(h, "SendMessage") if d["chat_id"] == USER][-1]
    assert "کوتاه‌تر" in msg["text"] and "ads:ad:1" in str(msg["reply_markup"])
    await h.press("ord:pub:1", uid=OWNER)                           # stale button: no effect
    assert (await orders.get(h.ctx, 1))["status"] == "awaiting_ad"


async def test_albums_are_not_throttled_and_keep_order(h):
    await to_awaiting_ad(h)
    await h.press("ads:ad:1")
    await h.ctx.settings.set("throttle_ms", 5000)                   # messages must not be throttled
    for mid in (30, 20, 10):                                        # parts arrive in any order
        msg = Message(message_id=mid, date=datetime.now(), chat=Chat(id=USER, type="private"),
                      from_user=h.user(USER), text=f"part {mid}")
        await h.dp.feed_update(h.bot, Update(update_id=2000 + mid, message=msg))
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ad_sources") == 3
    await h.ctx.settings.set("throttle_ms", 0)
    await h.press("ads:go:1")
    fwd = [d for d in calls(h, "ForwardMessages") if d["chat_id"] == -100][0]
    assert fwd["message_ids"] == [10, 20, 30]


async def test_no_destination_alerts_admins_immediately(h):
    await to_awaiting_ad(h)
    await h.ctx.db.execute("DELETE FROM destinations")
    await send_ad(h, "ad")
    await h.press("ads:go:1")
    assert (await orders.get(h.ctx, 1))["status"] == "ad_ready"
    assert any("مقصد" in d["text"] for d in calls(h, "SendMessage") if d["chat_id"] == OWNER)
