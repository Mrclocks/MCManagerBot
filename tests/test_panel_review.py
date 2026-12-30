import time

from conftest import OWNER

from mcmanagerbot.group import common
from mcmanagerbot.handlers.admin import broadcast_ui, menu_editor
from mcmanagerbot.services.tickets import since


async def _conversation(h):
    await h.say("/start")
    await h.press("tk:new:pm")
    await h.say("سلام")
    return await h.ctx.db.scalar("SELECT id FROM tickets")


async def test_payment_amount_below_a_cent_is_refused(h):
    tid = await _conversation(h)
    await h.ctx.db.execute("INSERT INTO wallets(network, address, sort) VALUES('TON', ?, 1)", ("A" * 30,))
    await h.press(f"tka:p:{tid}", OWNER)
    await h.say("0.001", OWNER)
    assert "نامعتبر" in str(h.session.calls) and "0$" not in h.screen()[0]


def test_menu_links_telegram_would_refuse():
    for bad in ("https://", "http://abc", "tg://", "t.me/", "https://a b.com", "example.com"):
        assert not menu_editor.valid_url(bad), bad
    for good in ("https://t.me/x", "http://example.com/a?b=1", "tg://resolve?domain=x", "t.me/MrClockHub",
                 "https://مثال.ایران/صفحه", "https://1.2.3.4:8080/"):
        assert menu_editor.valid_url(good), good


async def test_media_does_not_wipe_a_menu_text(h):
    from datetime import datetime

    from aiogram.types import Chat, Message, PhotoSize, Update

    i = await h.ctx.db.execute("INSERT INTO menu_items(kind, title, payload, sort) VALUES('text','x','متن قبلی',99)")
    await h.press(f"adm:mi:{i}:content", OWNER)
    photo = Message(message_id=900, date=datetime.now(), chat=Chat(id=OWNER, type="private"), from_user=h.user(OWNER),
                    photo=[PhotoSize(file_id="f", file_unique_id="u", width=1, height=1)])
    await h.dp.feed_update(h.bot, Update(update_id=900, message=photo))
    assert await h.ctx.db.scalar("SELECT payload FROM menu_items WHERE id=?", (i,)) == "متن قبلی"


def test_huge_duration_is_forever():
    assert common.until(common.parse_duration("99999999999w")) is None
    assert common.until(3600) > time.time()


async def test_scheduled_broadcast_marks_itself_running_at_once(h, monkeypatch):
    seen = []

    async def fake_send(*a, **k):
        seen.append(broadcast_ui.RUNNING["on"])

    monkeypatch.setattr(broadcast_ui, "send", fake_send)
    monkeypatch.setattr(broadcast_ui, "start", lambda *a, **k: None)
    await h.ctx.settings.set("bc_scheduled", {"admin": OWNER, "mid": 1, "btn": None, "aud": "all", "at": 1})
    try:
        assert await broadcast_ui.run_scheduled(h.bot, h.ctx, 10)
        assert seen == [True]
    finally:
        broadcast_ui.RUNNING["on"] = False


def test_since_wording():
    assert since(1000, now=1010) == "همین الان"
    assert since(1000, now=1000 + 7200) == "2 ساعت پیش"
