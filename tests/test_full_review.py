"""Regressions of the full review: numbers, slow patterns, moderation targets, AI secrets and limits, GitHub isolation,
background steps, conversations, broadcasts that survive a restart, long lists, maintenance tools."""
from __future__ import annotations

import asyncio
import itertools
import sqlite3
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.types import Chat, Message, Update

from conftest import OWNER, USER
from helpers import buttons, callbacks, calls, deleted, sent_to
from mcmanagerbot import config, tools
from mcmanagerbot.ai import budget, docs, providers, repo
from mcmanagerbot.core.utils import like, parse_number
from mcmanagerbot.github.api import Client, Response
from mcmanagerbot.group import content, protect
from mcmanagerbot.group.common import groups
from mcmanagerbot.handlers.admin import broadcast_ui
from mcmanagerbot.services import scheduler, tickets
from test_groups import ADMIN, GROUP, MEMBER, STRANGER, gmsg, public, say, setup_group

_ids = itertools.count(900_000)


def fail_on(h, name, error, when=lambda d: True):
    """The fake Telegram refuses this method (when `when(data)` holds)."""
    original = h.session.make_request

    async def make_request(bot, method, timeout=None):
        if type(method).__name__ == name and when(method.model_dump(exclude_none=True)):
            h.session.calls.append((name + "(failed)", method.model_dump(exclude_none=True)))
            raise error(method)
        return await original(bot, method, timeout)
    h.session.make_request = make_request


# ---- numbers and patterns ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, value", [("1,500", 1500), ("۱٬۵۰۰", 1500), ("1,500.5", 1500.5), ("12,5", 12.5),
                                         ("0,125", 0.125), ("۱۲٫۵", 12.5), ("1,234,567", 1234567), ("x", None),
                                         ("-3", None), ("nan", None)])
def test_a_comma_before_three_digits_groups_thousands(text, value):
    assert parse_number(text) == value


@pytest.mark.parametrize("unit", ["a", "a.", "a-", "کا", "a_", "@a"])
def test_no_message_can_keep_the_bot_busy(unit):
    text = (unit * 4096)[:4096]
    msg = gmsg(MEMBER, text)
    t = time.perf_counter()
    protect.broken_lock(msg, set(protect.LOCKS), [])
    protect.links_in(msg)
    content.blocked_in(["کس کش", "حرومزاده", "spam"], text)
    assert time.perf_counter() - t < 1


def test_like_takes_typed_text_literally():
    db = sqlite3.connect(":memory:")
    hit = lambda text, q: db.execute("SELECT ? LIKE ? ESCAPE '\\'", (text, like(q))).fetchone()[0]      # noqa: E731
    assert hit("50% off", "50%") and not hit("500 off", "50%") and hit("a_b", "a_b") and not hit("axb", "a_b")
    assert hit("a\\b", "a\\b")


# ---- groups ----------------------------------------------------------------------------------------------------------
async def test_kick_is_a_short_ban_so_a_failed_unban_is_not_a_permanent_one(h):
    await setup_group(h)
    fail_on(h, "UnbanChatMember", lambda m: TelegramBadRequest(m, "Bad Request: no"))
    await say(h, ADMIN, "/kick", reply_to=gmsg(MEMBER, "hi"))
    ban = calls(h, "BanChatMember")[-1]
    assert ban["user_id"] == MEMBER and ban.get("until_date"), "without an end the member would stay banned"


async def test_someone_mentioned_in_the_reason_is_not_the_target(h):
    await setup_group(h)
    await say(h, STRANGER, "salam")
    await say(h, ADMIN, f"/ban @user{MEMBER}", reply_to=None)          # unknown username: nothing happens
    assert not calls(h, "BanChatMember")
    await say(h, ADMIN, f"/ban آزار دادن @user{STRANGER}", reply_to=gmsg(MEMBER, "x"))
    assert calls(h, "BanChatMember")[-1]["user_id"] == MEMBER


async def test_two_settings_changed_at_once_are_both_kept(h):
    await setup_group(h)
    g = groups(h.ctx)
    await asyncio.gather(g.set(GROUP, warn_limit=7), g.set(GROUP, flood_limit=9))
    conf = await g.conf(GROUP)
    assert conf["warn_limit"] == 7 and conf["flood_limit"] == 9


async def test_stopall_asks_first(h):
    await setup_group(h)
    await h.ctx.db.execute("INSERT INTO group_replies(chat_id, triggers, html) VALUES(?, '#x', 'y')", (GROUP,))
    count = lambda: h.ctx.db.scalar("SELECT COUNT(*) FROM group_replies WHERE chat_id=?", (GROUP,), 0)      # noqa: E731
    await say(h, ADMIN, "/stopall")
    assert await count() == 1 and any("/stopall yes" in t for t in public(h))
    await say(h, ADMIN, "/stopall yes")
    assert await count() == 0


async def test_long_group_lists_fit_in_one_message(h):
    await setup_group(h)
    await h.ctx.db.batch([("INSERT INTO group_blocklist(chat_id, word) VALUES(?,?)", (GROUP, f"کلمه-شماره-{i}-{'x' * 30}"))
                          for i in range(400)])
    groups(h.ctx).changed(GROUP)
    await say(h, ADMIN, "/blocklist")
    sent = [d for d in calls(h, "SendMessage") if "کلمه-شماره" in d["text"]]
    assert sent and all(len(d["text"]) <= 4096 for d in sent)


# ---- AI --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path, secret", [(".env", True), ("deploy/.env.production", True), ("keys/id_rsa", True),
                                          (".env.example", False), ("README.md", False)])
def test_files_that_hold_keys_are_never_indexed(path, secret):
    assert repo.is_secret(path) is secret


async def test_the_git_token_is_never_on_the_command_line(monkeypatch):
    seen = {}

    async def spawn(*cmd, env=None, **_):
        seen.update(cmd=cmd, env=env)

        async def communicate():
            return b"", b""
        return SimpleNamespace(communicate=communicate, returncode=0, kill=lambda: None)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    await repo._run_git(["fetch"], token="ghp_secret")
    assert "ghp_secret" not in " ".join(seen["cmd"]) and "ghp_secret" in seen["env"].values()


async def test_a_page_that_arrives_in_pieces_is_read_whole():
    class Content:
        async def iter_chunked(self, _):
            for _i in range(5):
                yield b"abc"
    assert await docs.read_limited(Content(), 100) == b"abc" * 5
    assert len(await docs.read_limited(Content(), 7)) == 7


def test_a_page_the_site_could_not_give_now_stays_indexed():
    crawl = docs.Crawl(pages={"https://a/x": ("sha", [])}, visited={"https://a/x", "https://a/y", "https://a/gone"},
                       failed={"https://a/y"})
    assert crawl.keeps("https://a/y") and not crawl.keeps("https://a/x") and not crawl.keeps("https://a/gone")
    assert crawl.keeps("https://a/only-linked-from-y")


def test_a_cache_kept_for_an_hour_costs_more():
    five, hour = (budget.compute_cost_usd(providers.Usage(0, 0, cache_write=1_000_000, cache_write_1h=n), 1.0, 5.0)
                  for n in (0, 1_000_000))
    assert five == pytest.approx(1.25) and hour == pytest.approx(2.0)


async def test_a_groups_ai_data_moves_with_it_and_goes_with_it(h):
    new = GROUP - 1
    await docs.add_note(h.ctx, source=docs.group_source(GROUP), question="q", answer="a", origin="t", created_by=1)
    count = lambda c: h.ctx.db.scalar("SELECT COUNT(*) FROM ai_notes WHERE source=?", (docs.group_source(c),), 0)      # noqa: E731
    await docs.move_group(h.ctx, GROUP, new)
    assert await count(GROUP) == 0 and await count(new) == 1
    await docs.forget_group(h.ctx, new)
    assert await count(new) == 0


# ---- GitHub ----------------------------------------------------------------------------------------------------------
async def test_one_broken_repository_does_not_stop_the_others(h, monkeypatch):
    gh = h.ctx.github
    polled = []

    async def due(now):
        return [{"id": 1, "full_name": "a/broken"}, {"id": 2, "full_name": "a/fine"}]

    async def poll(bot, rid):
        polled.append(rid)
        if rid == 1:
            raise RuntimeError("unexpected answer")
        return 0

    async def nothing(*_):
        pass
    for name, fn in (("due", due), ("poll", poll), ("watch_token", nothing), ("prune", nothing),
                     ("sync_client", lambda: None)):
        monkeypatch.setattr(gh, name, fn)
    gh.client.token = "t"
    await gh.tick(h.bot)
    assert polled == [1, 2]


async def test_a_second_secondary_limit_pauses_the_client_again():
    async def limited(method, url, headers):
        return Response(403, {"x-ratelimit-remaining": "10"}, {"message": "You have exceeded a secondary rate limit"})
    c = Client(token="t", transport=limited)
    c.quota.paused_until = int(time.time()) - 500                 # an old pause that is long over
    with pytest.raises(Exception):
        await c.get("/user")
    assert c.waiting() > 30


# ---- scheduler / database / configuration -------------------------------------------------------------------------------
async def test_a_slow_ai_answer_does_not_hold_up_the_scheduler(h, monkeypatch):
    from mcmanagerbot.group import ai as group_ai
    started, gate = [], asyncio.Event()

    async def slow(bot, ctx, now_m=None):
        started.append(1)
        await gate.wait()
    monkeypatch.setattr(group_ai, "answer_unanswered", slow)
    await asyncio.wait_for(scheduler.ai_unanswered(h.bot, h.ctx, 0), 1)
    await asyncio.sleep(0)
    await scheduler.ai_unanswered(h.bot, h.ctx, 0)                # the first round is still running: no second one
    await asyncio.sleep(0)
    assert started == [1]
    await scheduler.stop()
    assert not scheduler.BACKGROUND


async def test_a_failed_statement_leaves_no_transaction_behind(h):
    db = h.ctx.db
    with pytest.raises(sqlite3.IntegrityError):
        await db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'admin', 0)", (OWNER,))
    assert not db.conn.in_transaction


async def test_a_cancelled_batch_is_not_half_saved(h, monkeypatch):
    db = h.ctx.db
    real = db.conn.execute

    async def execute(sql, params=()):
        if params == ("second",):
            raise asyncio.CancelledError
        return await real(sql, params)
    monkeypatch.setattr(db.conn, "execute", execute)
    with pytest.raises(asyncio.CancelledError):
        await db.batch([("INSERT INTO settings(key, value) VALUES(?, '1')", ("first",)),
                        ("INSERT INTO settings(key, value) VALUES(?, '1')", ("second",))])
    monkeypatch.undo()
    await db.execute("INSERT INTO settings(key, value) VALUES('later', '1')")
    assert await db.scalar("SELECT 1 FROM settings WHERE key='first'") is None


def test_a_mistyped_timezone_or_log_level_does_not_stop_the_bot(tmp_path, monkeypatch):
    for k, v in {"BOT_TOKEN": "1:x", "TZ_NAME": "Tehran/Asia", "LOG_LEVEL": "loud", "DATA_DIR": str(tmp_path)}.items():
        monkeypatch.setenv(k, v)
    c = config.load_config(tmp_path / "none")
    assert c.timezone == "Asia/Tehran" and c.log_level == "INFO"


async def test_a_message_telegram_could_not_delete_now_is_tried_again_later(h):
    now = int(time.time())
    await h.ctx.cleaner.track(USER, 555, "notice", -1)
    fail_on(h, "DeleteMessages", lambda m: TelegramNetworkError(m, "down"))
    for _ in range(12):
        await h.ctx.cleaner.sweep(h.bot, now)
    row = await h.ctx.db.fetchone("SELECT attempts, delete_after FROM tracked WHERE message_id=555")
    assert row["attempts"] == 1 and row["delete_after"] >= now + 60


async def test_stripping_old_messages_stops_when_telegram_asks_to_wait(h):
    old = int(time.time()) - 5 * 86400
    for mid in (1, 2, 3):
        await h.ctx.cleaner.track(USER, mid, "screen", 10)
    await h.ctx.db.execute("UPDATE tracked SET created_at=?, delete_after=? WHERE chat_id=?", (old, old, USER))
    fail_on(h, "EditMessageReplyMarkup", lambda m: TelegramRetryAfter(m, "slow down", 30))
    await h.ctx.cleaner.sweep(h.bot)
    assert len(calls(h, "EditMessageReplyMarkup(failed)")) == 1
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM tracked WHERE chat_id=?", (USER,)) == 3


def test_the_copy_before_a_restore_has_what_was_only_in_the_wal(tmp_path):
    db, bak = tmp_path / "m.db", tmp_path / "bak.db"
    for p in (db, bak):
        con = sqlite3.connect(p)
        con.execute("CREATE TABLE users(id INTEGER)")
        con.commit()
        con.close()
    live = sqlite3.connect(db)
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("INSERT INTO users VALUES(42)")
    live.commit()                                                  # (still open: the row is in the -wal file only)
    tools.restore(bak, db)
    before = sqlite3.connect(tmp_path / "m.db.before-restore")
    assert before.execute("SELECT id FROM users").fetchall() == [(42,)]
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM users").fetchone() == (0,)
    live.close()


# ---- conversations -----------------------------------------------------------------------------------------------------
async def ticket(h, *, uid=USER, status="open", at=None, kind="pm"):
    tid = await tickets.create(h.ctx, uid, kind, "general", "s", status=status)
    if at is not None:
        await h.ctx.db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (at, tid))
    return tid


async def test_every_file_of_the_page_has_a_button(h):
    await h.say("/start")
    tid = await ticket(h)
    for i in range(12):
        await h.ctx.db.execute("INSERT INTO ticket_msgs(ticket_id, sender, chat_id, message_id, preview, body, created_at, "
                               "ctype, file_id, html) VALUES(?, 'user', ?, ?, 'p', 'b', ?, 'photo', 'f', '')",
                               (tid, USER, i + 1, i))
    await h.press(f"tka:v:{tid}:c", uid=OWNER)
    assert sum(c.startswith("tka:f:") for c in callbacks(h)) == 12
    await h.press(f"tk:v:{tid}")
    assert sum(c.startswith("tk:f:") for c in callbacks(h)) == 12


async def test_previous_and_next_walk_the_list_in_its_order(h):
    from mcmanagerbot.handlers.admin.inbox_ui import items, neighbours
    a, b, c = [await ticket(h, at=at) for at in (100, 300, 200)]
    await ticket(h, status="closed", at=150)
    row = await tickets.get(h.ctx, c)
    assert await neighbours(h.ctx, "o", "a", row) == (a, b)
    assert await neighbours(h.ctx, "o", "p", await tickets.get(h.ctx, a)) == (None, c)
    assert await neighbours(h.ctx, "a", "a", row) == (None, None)
    assert [x[1] for x in await items(h.ctx, "owner", limit=2)] == [f"tka:v:{a}", f"tka:v:{c}"]


async def test_an_edited_message_changes_the_conversation(h):
    await h.ctx.settings.set("cleanup_inputs", False)              # the typed message stays, so it can be edited
    await h.press("tk:new:pm")
    msg = Message(message_id=next(_ids), date=datetime.now(), chat=Chat(id=USER, type="private"), from_user=h.user(),
                  text="متن قدیم")
    await h.dp.feed_update(h.bot, Update(update_id=next(_ids), message=msg))
    sent = len(calls(h, "SendMessage"))
    edited = msg.model_copy(update={"text": "متن تازه", "edit_date": int(time.time())})
    await h.dp.feed_update(h.bot, Update(update_id=next(_ids), edited_message=edited))
    assert await h.ctx.db.scalar("SELECT html FROM ticket_msgs") == "متن تازه"
    card = calls(h, "EditMessageText")[-1]
    assert card["chat_id"] == OWNER and "متن تازه" in card["text"]
    assert len(calls(h, "SendMessage")) == sent, "an edit notifies nobody again"


async def test_conversations_waiting_for_their_last_day_do_not_block_the_others(h):
    now = int(time.time())
    for _ in range(100):
        await ticket(h, status="answered", at=now - 30 * 86400)
    await h.ctx.db.execute("UPDATE tickets SET reminded_at=?", (now - 60,))
    late = await ticket(h, status="answered", at=now - 30 * 86400)
    await tickets.autoclose(h.bot, h.ctx, now)
    assert (await tickets.get(h.ctx, late))["reminded_at"] == now


# ---- panel -------------------------------------------------------------------------------------------------------------
async def test_long_lists_have_pages_and_every_item_is_reachable(h):
    await h.ctx.db.batch([("INSERT INTO groups(chat_id, title, added_at) VALUES(?,?,0)", (-1000 - i, f"g{i:03}"))
                          for i in range(130)])
    seen, page, n = set(), "adm:gr", 0
    while page:
        await h.press(page, uid=OWNER)
        cbs = callbacks(h)
        assert len(cbs) <= 100, "Telegram refuses a larger keyboard"
        seen |= {c for c in cbs if c.startswith("adm:g:-")}
        n += 1
        page = next((c for t, c, _ in buttons(h) if t == "▶️"), None)
    assert len(seen) == 130 and n == 7
    await h.press("adm:gr~999", uid=OWNER)                          # a page that is gone: the last one
    assert any(c.startswith("adm:g:-") for c in callbacks(h))


async def test_a_double_tap_removes_one_item_only(h):
    await setup_group(h)
    await groups(h.ctx).set(GROUP, allowed_links=["a.com", "b.com", "c.com"])
    await h.press(f"adm:gk:{GROUP}", uid=OWNER)
    remove = callbacks(h)[0]
    await h.press(remove, uid=OWNER)
    await h.press(remove, uid=OWNER)
    assert await groups(h.ctx).get(GROUP, "allowed_links") == ["b.com", "c.com"]


async def test_a_forced_channel_button_never_hits_another_channel(h):
    chans = [{"chat": f"@c{i}", "url": "https://t.me/x", "title": f"c{i}", "enabled": True} for i in range(2)]
    await h.ctx.settings.set("force_join_channels", chans)
    await h.press("adm:fj", uid=OWNER)
    await h.press(callbacks(h)[0], uid=OWNER)
    await h.press(next(c for c in callbacks(h) if ":del:" in c), uid=OWNER)
    yes = next(c for c in callbacks(h) if ":delok:" in c)
    await h.press(yes, uid=OWNER)
    await h.press(yes, uid=OWNER)
    assert [c["chat"] for c in h.ctx.settings.get("force_join_channels")] == ["@c1"]


async def test_a_removed_admin_keeps_no_open_input(h):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'admin', 0)", (ADMIN,))
    await h.press("adm:cn:new", uid=ADMIN)
    count = lambda: h.ctx.db.scalar("SELECT COUNT(*) FROM fsm WHERE key LIKE ?", (f"%:{ADMIN}:%",), 0)      # noqa: E731
    assert await count() == 1
    await h.press(f"adm:ad:{ADMIN}:delok", uid=OWNER)
    assert await count() == 0


async def test_a_backup_telegram_refuses_is_reported(h):
    fail_on(h, "SendDocument", lambda m: TelegramNetworkError(m, "down"))
    await h.press("adm:bk:now", uid=OWNER)
    assert "بکاپ فرستاده نشد" in sent_to(h, OWNER)[-1]["text"]


# ---- broadcast -----------------------------------------------------------------------------------------------------------
@pytest.fixture
async def audience(h, monkeypatch):
    monkeypatch.setattr(broadcast_ui, "SEND_DELAY", 0)
    broadcast_ui.RUNNING.update(on=False, cancel=False)
    await h.ctx.db.batch([("INSERT INTO users(id, first_name, created_at, last_seen) VALUES(?, 'u', 1, 1)", (i,))
                          for i in range(11, 21)])
    yield h
    await broadcast_ui.stop()


async def finished():
    for _ in range(200):
        if not broadcast_ui.TASKS:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the broadcast did not finish")


async def test_an_interrupted_broadcast_goes_on_where_it_was(audience):
    h, gate = audience, asyncio.Event()
    original = h.session.make_request

    async def make_request(bot, method, timeout=None):
        if type(method).__name__ == "CopyMessage" and method.chat_id == 15 and not gate.is_set():
            await asyncio.sleep(60)
        return await original(bot, method, timeout)
    h.session.make_request = make_request
    broadcast_ui.start(h.bot, h.ctx, OWNER, {"mid": 5, "btn": None, "aud": "all"}, None)
    await asyncio.sleep(0.1)
    await broadcast_ui.stop()                                      # the bot shuts down
    assert h.ctx.settings.get("bc_running")["last_id"] == 14 and not broadcast_ui.RUNNING["on"]
    gate.set()
    await broadcast_ui.offer_resume(h.bot, h.ctx)
    assert "bc:res" in callbacks(h)
    await asyncio.gather(h.press("bc:res", uid=OWNER), h.press("bc:res", uid=OWNER))      # a double tap
    await finished()
    assert sorted(d["chat_id"] for d in calls(h, "CopyMessage") if d["chat_id"] in range(11, 21)) == list(range(11, 21))
    assert h.ctx.settings.get("bc_running") is None and "تمام شد" in h.screen()[0]


async def test_a_broadcast_that_crashes_does_not_say_it_is_done(audience, monkeypatch):
    h = audience

    def broken(_btn):
        raise RuntimeError("boom")
    monkeypatch.setattr(broadcast_ui, "user_markup", broken)
    broadcast_ui.start(h.bot, h.ctx, OWNER, {"mid": 5, "btn": None, "aud": "all"}, None)
    await finished()
    assert "نیمه‌کاره" in h.screen()[0] and "✅" not in h.screen()[0] and "bc:res" in callbacks(h)
    await h.press("bc:drop", uid=OWNER)
    assert h.ctx.settings.get("bc_running") is None and 5 in deleted(h)


async def test_a_new_broadcast_does_not_lose_an_unfinished_one(audience):
    h = audience
    old = {"admin": OWNER, "p": {"mid": 5, "btn": ["b", "https://t.me/x"], "aud": "all"}, "last_id": 18, "ok": 8,
           "blocked": 0, "failed": 0}
    await h.ctx.settings.set("bc_running", old)
    broadcast_ui.start(h.bot, h.ctx, OWNER, {"mid": 6, "btn": None, "aud": "all"}, None)
    await finished()
    assert h.ctx.settings.get("bc_running") == old and "bc:res" in callbacks(h)
    h.session.calls.clear()
    await h.press("bc:res", uid=OWNER)
    await finished()
    sent = [d for d in calls(h, "CopyMessage")]
    assert [d["chat_id"] for d in sent if d["chat_id"] in range(11, 21)] == [19, 20] and {d["message_id"] for d in sent} == {5}
    assert h.ctx.settings.get("bc_running") is None


async def test_purge_in_a_forum_says_when_old_messages_had_to_stay(h):
    await setup_group(h)
    protect.TOPIC_OF.clear()
    first = gmsg(MEMBER, "old")
    for _ in range(20):
        gmsg(MEMBER, "sent while the bot did not listen")
    cmd = gmsg(ADMIN, "/purge", first)
    cmd = cmd.model_copy(update={"chat": Chat(id=GROUP, type="supergroup", title="g", is_forum=True)})
    await h.dp.feed_update(h.bot, Update(update_id=next(_ids), message=cmd))
    assert calls(h, "DeleteMessages")[-1]["message_ids"] == [first.message_id, cmd.message_id]
    assert "کدام تاپیک" in public(h)[-1]
