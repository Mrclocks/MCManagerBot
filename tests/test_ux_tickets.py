"""⏰ "Later" on an admin's card asks when to remind; the card comes back at that time unless the conversation was
answered, closed or the user wrote again first."""
from datetime import datetime

from conftest import OWNER
from helpers import deleted, sent_to
from mcmanagerbot.handlers.admin.tickets_ui import remind_at
from mcmanagerbot.services import scheduler
from test_notifications import press_on, start


async def card_of(h):
    return await h.ctx.db.scalar("SELECT message_id FROM ticket_notifs WHERE admin_id=?", (OWNER,))


def markup_edits(h):
    return [d for n, d in h.session.calls if n == "EditMessageReplyMarkup"]


async def snooze(h, when):
    card = await card_of(h)
    await press_on(h, "tka:lt:1", card, uid=OWNER)
    cbs = [b["callback_data"] for row in markup_edits(h)[-1]["reply_markup"]["inline_keyboard"] for b in row]
    assert cbs == ["tka:lt:1:60", "tka:lt:1:180", "tka:lt:1:am", "tka:lt:1:0", "tka:lb:1"]
    await press_on(h, f"tka:lt:1:{when}", card, uid=OWNER)
    assert card in deleted(h)
    return await h.ctx.db.scalar("SELECT due FROM ticket_snooze WHERE ticket_id=1 AND admin_id=?", (OWNER,))


async def test_the_card_comes_back_when_the_reminder_is_due(h):
    await start(h)
    due = await snooze(h, "60")
    assert due and not await card_of(h)
    await h.press("adm:in", uid=OWNER)
    assert "⏰" in str(h.screen()[1])                    # the inbox shows it is put off
    before = len(sent_to(h, OWNER))
    await scheduler.tick(h.bot, h.ctx, due - 10)
    assert len(sent_to(h, OWNER)) == before                     # not yet
    await scheduler.tick(h.bot, h.ctx, due + 1)
    assert await card_of(h) and "#1" in sent_to(h, OWNER)[-1]["text"]
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_snooze", default=0)


async def test_no_reminder_after_an_answer_and_a_new_user_message_cancels_it(h):
    await start(h)
    due = await snooze(h, "180")
    await h.press("tk:v:1")
    await h.say("یک پیام دیگر")                                  # everyone gets the card now anyway
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_snooze", default=0)
    await snooze(h, "60")
    await h.press("tka:v:1:c", uid=OWNER)
    await h.say("پاسخ", uid=OWNER)
    assert not await h.ctx.db.scalar("SELECT COUNT(*) FROM ticket_snooze", default=0)
    before = len(sent_to(h, OWNER))
    await scheduler.tick(h.bot, h.ctx, due + 1)
    assert not [d for d in sent_to(h, OWNER)[before:] if "#1" in d.get("text", "")]


async def test_back_restores_the_card_buttons_and_nine_am_is_the_next_nine(h):
    await start(h)
    card = await card_of(h)
    await press_on(h, "tka:lt:1", card, uid=OWNER)
    await press_on(h, "tka:lb:1", card, uid=OWNER)
    cbs = [b["callback_data"] for row in markup_edits(h)[-1]["reply_markup"]["inline_keyboard"] for b in row]
    assert cbs == ["tka:v:1:c", "tka:lt:1", "tka:q:1:c", "tka:cl:1:c"]
    tz = h.ctx.tz
    for hour in (2, 8, 9, 15):
        now = datetime(2026, 3, 10, hour, 30, tzinfo=tz).timestamp()
        at = datetime.fromtimestamp(remind_at(h.ctx, "am", now), tz)
        assert (at.hour, at.minute) == (9, 0) and 0 < at.timestamp() - now <= 86400
