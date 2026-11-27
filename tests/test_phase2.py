from datetime import datetime

from aiogram.types import Chat, Message, Update

from conftest import OWNER, USER
from mcmanagerbot.core.utils import fmt_usd, parse_number
from mcmanagerbot.services import pricing


def test_number_parsing():
    assert parse_number("۱۲٫۵") == 12.5 and parse_number("2,5") == 2.5 and parse_number("abc") is None
    assert parse_number("-1") is None
    assert fmt_usd(12.0) == "12$" and fmt_usd(2.50) == "2.5$"


async def test_quote_uses_best_package_discount(h):
    await h.ctx.settings.set("price_per_day", 2.0)
    assert (await pricing.quote(h.ctx, 1)).total == 2.0            # no discount for 1 day
    q = await pricing.quote(h.ctx, 7)                             # package 7d = -10%
    assert q.discount_percent == 10 and q.total == 12.6
    assert (await pricing.quote(h.ctx, 10)).total == 18.0          # 10d uses the 7d tier: 20*0.9
    assert (await pricing.quote(h.ctx, 30)).total == 48.0          # -20%
    await h.ctx.db.execute("UPDATE packages SET enabled=0 WHERE days=30")
    assert (await pricing.quote(h.ctx, 30)).total == 54.0          # falls back to the 7d tier


async def test_price_and_limits_editing(h):
    await h.press("adm:pr:price", uid=OWNER)
    await h.say("۳٫۵", uid=OWNER)
    assert h.ctx.settings.get("price_per_day") == 3.5
    await h.press("adm:pr:limits", uid=OWNER)
    await h.say("2 40", uid=OWNER)
    assert (h.ctx.settings.get("min_days"), h.ctx.settings.get("max_days")) == (2, 40)
    await h.press("adm:pr:price", uid=OWNER)
    await h.say("-5", uid=OWNER)
    assert h.ctx.settings.get("price_per_day") == 3.5       # rejected


async def test_package_crud(h):
    await h.press("adm:pknew", uid=OWNER)
    await h.say("14 15", uid=OWNER)
    p = await h.ctx.db.fetchone("SELECT * FROM packages WHERE days=14")
    assert p["discount_percent"] == 15
    await h.press("adm:pknew", uid=OWNER)
    await h.say("14", uid=OWNER)                              # duplicate rejected
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM packages WHERE days=14") == 1
    await h.press(f"adm:pk:{p['id']}:del", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM packages WHERE days=14") == 0


async def test_wallet_add_edit_move_delete(h):
    await h.press("adm:wlk:u", uid=OWNER)
    await h.say("0x" + "a" * 40, uid=OWNER)
    await h.press("adm:wlk:x", uid=OWNER)
    await h.say("Litecoin", uid=OWNER)
    await h.say("ltc1q" + "b" * 30, uid=OWNER)
    rows = await h.ctx.db.fetchall("SELECT * FROM wallets ORDER BY sort")
    assert [r["network"] for r in rows] == ["USDT (BEP20)", "Litecoin"]
    second = rows[1]["id"]
    await h.press(f"adm:wl:{second}:up", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT network FROM wallets ORDER BY sort"))["network"] == "Litecoin"
    await h.press(f"adm:wl:{second}:addr", uid=OWNER)
    await h.say("short", uid=OWNER)                           # invalid address rejected
    assert (await h.ctx.db.fetchone("SELECT address FROM wallets WHERE id=?", (second,)))["address"].startswith("ltc1q")
    await h.press(f"adm:wl:{second}:delok", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM wallets") == 1


async def test_settopic_registers_topic_for_admin_only(h):
    async def settopic(uid, thread=77):
        msg = Message(message_id=5, date=datetime.now(), chat=Chat(id=-100500, type="supergroup", title="PG"),
                      from_user=h.user(uid), text="/settopic", message_thread_id=thread, is_topic_message=True,
                      entities=[{"type": "bot_command", "offset": 0, "length": 9}])
        await h.dp.feed_update(h.bot, Update(update_id=9, message=msg))

    await settopic(USER)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM destinations") == 0
    await settopic(OWNER)
    d = await h.ctx.db.fetchone("SELECT * FROM destinations")
    assert (d["chat_id"], d["thread_id"], d["is_default"]) == (-100500, 77, 1)
    await settopic(OWNER)                                      # idempotent
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM destinations") == 1
    await settopic(OWNER, thread=88)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM destinations") == 2
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM destinations WHERE is_default=1") == 1


async def test_destination_test_message(h):
    await h.ctx.db.execute("INSERT INTO destinations(name, chat_id, thread_id, is_default) VALUES('g', -1, 5, 1)")
    await h.press("adm:dst:1:test", uid=OWNER)
    sent = [d for n, d in h.session.calls if n == "SendMessage" and d.get("chat_id") == -1]
    assert sent and sent[0]["message_thread_id"] == 5
    assert h.session.last("DeleteMessage")["chat_id"] == -1
