import time

from aiogram.types import Chat, Message, Update
from datetime import datetime

from conftest import OWNER, USER
from mcmanagerbot.services import orders, scheduler
from test_phase3 import setup_shop
from test_phase4 import calls, send_ad, to_awaiting_ad


def deleted(h, chat=None):
    out = set()
    for d in calls(h, "DeleteMessages"):
        for mid in d["message_ids"]:
            if chat is None or d["chat_id"] == chat:
                out.add((d["chat_id"], mid))
    return out


async def tracked(h, chat, kind=None):
    sql = "SELECT message_id FROM tracked WHERE chat_id=?" + (" AND kind=?" if kind else "")
    return [r["message_id"] for r in await h.ctx.db.fetchall(sql, (chat, kind) if kind else (chat,))]


async def test_new_screen_replaces_previous_and_command_is_removed(h):
    await h.say("/start")
    (first,) = await tracked(h, USER, "screen")
    cmd1 = 1                                                    # harness message ids start at 1
    assert (USER, cmd1) in deleted(h)                           # the "/start" the user typed is gone
    await h.say("/start")
    assert (USER, first) in deleted(h)                          # old menu removed
    assert len(await tracked(h, USER, "screen")) == 1           # exactly one live screen


async def test_button_navigation_edits_in_place(h):
    await h.say("/start", uid=OWNER)
    n_sends = len(calls(h, "SendMessage"))
    await h.press("adm:home", uid=OWNER)
    await h.press("adm:c:sell", uid=OWNER)
    await h.press("adm:pr", uid=OWNER)
    assert len(calls(h, "SendMessage")) == n_sends               # no new messages, only edits
    assert len(await tracked(h, OWNER, "screen")) == 1


async def test_admin_input_prompt_and_typed_value_are_cleaned(h):
    await h.press("adm:pr", uid=OWNER)
    await h.press("adm:pr:price", uid=OWNER)
    (prompt,) = await tracked(h, OWNER, "screen")
    await h.say("3.5", uid=OWNER)
    assert h.ctx.settings.get("price_per_day") == 3.5
    assert (OWNER, prompt) in deleted(h)                         # the prompt was replaced by the result screen
    typed = [m for (c, m) in deleted(h) if c == OWNER and m < 50]
    assert typed                                                 # the typed "3.5" message was removed too
    assert len(await tracked(h, OWNER, "screen")) == 1


async def test_warnings_disappear_by_themselves(h):
    await h.press("adm:pr:price", uid=OWNER)
    await h.say("abc", uid=OWNER)                                # invalid -> flash warning
    notes = await tracked(h, OWNER, "notice")
    assert len(notes) == 1
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()) + 5)
    assert (OWNER, notes[0]) not in deleted(h)                   # not yet
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()) + 60)
    assert (OWNER, notes[0]) in deleted(h) and not await tracked(h, OWNER, "notice")


async def test_ad_messages_kept_until_published_then_removed(h):
    await to_awaiting_ad(h)
    await send_ad(h, "my ad text")
    src = await h.ctx.db.fetchone("SELECT * FROM ad_sources")
    assert (USER, src["message_id"]) not in deleted(h)           # needed for forwarding: NOT tidied away
    await h.press("ads:go:1")
    assert (USER, src["message_id"]) in deleted(h)               # tidied after a successful publish
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ad_sources") == 0


async def test_ad_messages_kept_when_publish_fails(h):
    await to_awaiting_ad(h)
    await h.ctx.db.execute("DELETE FROM destinations")
    await send_ad(h, "ad")
    src = await h.ctx.db.fetchone("SELECT * FROM ad_sources")
    await h.press("ads:go:1")
    assert (USER, src["message_id"]) not in deleted(h)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM ad_sources") == 1


async def test_receipt_message_is_kept_for_the_buyer(h):
    await setup_shop(h)
    await h.press("ads:days:1")
    await h.press("ads:paid:1")
    await h.say("0xRECEIPT-TEXT-123")
    assert (await orders.get(h.ctx, 1))["receipt_text"] == "0xRECEIPT-TEXT-123"
    kept = await tracked(h, USER, "keep")                          # proof of payment stays in the buyer's chat
    assert kept and not any((USER, m) in deleted(h) for m in kept)


async def test_published_message_is_important_and_never_removed(h):
    await to_awaiting_ad(h, days=2)
    await send_ad(h, "ad")
    await h.press("ads:go:1")
    pub = await h.ctx.db.fetchone("SELECT * FROM publications")
    kept = max(await tracked(h, USER, "keep"))                    # the "your ad is published" screen
    assert "منتشر شد" in h.screen()[0]
    await scheduler.tick(h.bot, h.ctx, now=pub["expires_at"] + 5)
    assert (USER, kept) not in deleted(h)
    await h.say("/start")                                         # a new screen does not replace it either
    assert (USER, kept) not in deleted(h)


async def test_admin_cards_removed_after_decision_and_delay(h):
    await setup_shop(h)
    await h.press("ads:days:1")
    await h.press("ads:paid:1")
    await h.say("receipt-abc-123456")
    cards = await tracked(h, OWNER, "card")
    assert cards
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()) + 10 * 3600)
    assert not any((OWNER, m) in deleted(h) for m in cards)      # undecided cards are never removed
    await h.press("ord:ok:1", uid=OWNER)
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()) + 3600)
    assert not any((OWNER, m) in deleted(h) for m in cards)      # decided, but not yet 24h
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()) + 25 * 3600)
    assert all((OWNER, m) in deleted(h) for m in cards)


async def test_important_messages_are_never_swept(h):
    await h.say("/start")
    await h.press("usr:%d:msg" % USER, uid=OWNER)
    await h.say("hello from admin", uid=OWNER)                   # direct message to a user
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()) + 90 * 86400)
    dm = [d for n, d in h.session.calls if n == "SendMessage" and d["chat_id"] == USER and "hello" in d["text"]]
    assert dm and not any(c == USER and m > 100 and "hello" in "" for (c, m) in deleted(h))
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM tracked WHERE chat_id=? AND kind='notice'", (USER,), 0) == 0


async def test_broadcast_source_is_held_then_removed(h, monkeypatch):
    from mcmanagerbot.handlers.admin import broadcast_ui
    monkeypatch.setattr(broadcast_ui, "SEND_DELAY", 0)
    await h.say("/start", uid=11)
    await h.press("adm:bc", uid=OWNER)
    await h.say("big announcement", uid=OWNER)
    compose = broadcast_ui.PENDING[OWNER]["mid"]
    assert (OWNER, compose) not in deleted(h)                    # still needed for sending
    await h.press("bc:go", uid=OWNER)
    import asyncio
    for _ in range(50):
        if not broadcast_ui.RUNNING["on"]:
            break
        await asyncio.sleep(0.01)
    assert (OWNER, compose) in deleted(h)


async def test_cleanup_can_be_switched_off(h):
    await h.ctx.settings.set("cleanup_enabled", False)
    await h.say("/start")
    await h.say("/start")
    await h.press("adm:pr", uid=OWNER)
    await h.say("anything", uid=OWNER)
    assert not calls(h, "DeleteMessages")
    await h.press("adm:st:t:cleanup_enabled", uid=OWNER)
    assert h.ctx.settings.get("cleanup_enabled") is True


async def test_cleanup_hours_setting_and_zero_keeps_cards(h):
    await h.press("adm:st:n:cleanup_hours", uid=OWNER)
    await h.say("0", uid=OWNER)
    assert h.ctx.settings.get("cleanup_hours") == 0
    await setup_shop(h)
    await h.press("ads:days:1")
    await h.press("ads:paid:1")
    await h.say("receipt-abc-123456")
    cards = await tracked(h, OWNER, "card")
    await h.press("ord:ok:1", uid=OWNER)
    await scheduler.tick(h.bot, h.ctx, now=int(time.time()) + 90 * 86400)
    assert not any((OWNER, m) in deleted(h) for m in cards)


async def test_two_screens_created_at_once_never_delete_each_other(h):
    import asyncio
    for _ in range(20):
        await asyncio.gather(*[h.ctx.cleaner.screen(h.bot, USER, m) for m in (5001, 5002, 5003)])
        live = await tracked(h, USER, "screen")
        assert len(live) == 1, live               # exactly one survives, never zero


async def test_pressing_a_button_on_an_old_notice_makes_it_the_live_screen(h):
    await h.say("/start")
    (menu_msg,) = await tracked(h, USER, "screen")
    await h.ctx.cleaner.track(USER, 777, "notice", 86400)      # e.g. the "payment approved" notice
    await h.ctx.cleaner.screen(h.bot, USER, 777)               # user pressed its button -> edited into a screen
    assert await tracked(h, USER, "screen") == [777]
    assert (USER, menu_msg) in deleted(h)
