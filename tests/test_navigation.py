"""Press every reachable button: each has a handler, back buttons return to the screen they came from, and the colour
rule holds everywhere (confirm = green; back, cancel, reject, delete = red). Also: no PasarGuard branding remains."""
import re
import time

from conftest import OWNER, USER
from helpers import calls, crawl, flat, keyboards
from mcmanagerbot import commands, menu
from mcmanagerbot.core.buttons import BTN_DEFS
from mcmanagerbot.core.texts import TEXT_DEFS

# buttons with outside effects are covered by their own tests
SKIP = re.compile(r":delok|cxok|:ban|^bc:go$|^adm:bk:now$|^adm:fj:onoff$|^tka:[cxo]:|^tk:close(ok)?:|^prq:ok:|:toggle$"
                  r"|^adm:st:t:|^adm:noop$|^adm:ai:rstok$|^adm:ai:ev:run$|^adm:ai:(ntd|evd):\d+:ok$|:sync$")
NO_RESTYLE = re.compile(SKIP.pattern + r"|:style$|:reset$")      # keep the default colours for the colour check
BACK = ("🔙", "↩️", "✖️")
RED = ("🔙", "↩️", "✖️", "❌", "🗑", "⛔️")
GREEN = ("✅",)


async def build_world(h):
    db = h.ctx.db
    now = int(time.time())
    await db.execute("INSERT INTO menu_items(parent_id, kind, title, payload, sort) VALUES(NULL,'text','📘 راهنما','x',50)")
    sub = await db.execute("INSERT INTO menu_items(parent_id, kind, title, sort) VALUES(NULL,'submenu','📂 بیشتر',60)")
    sub2 = await db.execute("INSERT INTO menu_items(parent_id, kind, title, sort) VALUES(?,'submenu','📂 عمیق‌تر',10)", (sub,))
    await db.execute("INSERT INTO menu_items(parent_id, kind, title, payload, sort) VALUES(?,'text','داخل','y',10)", (sub2,))
    await db.execute("INSERT INTO users(id, username, first_name, created_at, last_seen) VALUES(?,?,?,?,?) "
                     "ON CONFLICT(id) DO NOTHING", (USER, "bob", "Bob", now, now))
    for i, (kind, cat, st) in enumerate((("feature", "bot", "open"), ("bug", "migration", "answered"),
                                         ("pm", "template", "closed"), ("pm", "bot", "open")), start=1):
        await db.execute("INSERT INTO tickets(id, user_id, kind, category, status, subject, created_at, updated_at) "
                         "VALUES(?,?,?,?,?,?,?,?)", (i, USER, kind, cat, st, "hello", now, now))
        await db.execute("INSERT INTO ticket_msgs(ticket_id, sender, chat_id, message_id, preview, created_at) "
                         "VALUES(?,'user',?,?,'hi',?)", (i, USER, 40 + i, now))
    for i, (kind, st) in enumerate((("donate", "pending_review"), ("support", "awaiting_payment"),
                                    ("donate", "paid"), ("donate", "rejected")), start=1):
        await db.execute(
            "INSERT INTO pay_requests(id, kind, user_id, ticket_id, amount, status, receipt_kind, receipt_text, "
            "receipt_key, created_at, updated_at) VALUES(?,?,?,?,?,?,'text','hash',?,?,?)",
            (i, kind, USER, 4 if kind == "support" else None, 5.0, st, f"k{i}", now, now))


def check_colours(all_buttons):
    wrong = []
    for b in all_buttons:
        text, style, cb = b["text"], b.get("style"), b.get("callback_data") or ""
        if cb == "adm:noop":
            continue                                  # previews in the button editor
        if text.startswith(RED) and style != "danger":
            wrong.append((text, cb, style))
        if text.startswith(GREEN) and style != "success":
            wrong.append((text, cb, style))
    assert not wrong, wrong[:10]


async def test_every_button_has_a_handler_and_follows_the_colour_rule(h):
    await build_world(h)
    since = len(h.session.calls)
    await h.say("/start", uid=OWNER)
    await h.say("/admin", uid=OWNER)
    seeds = [b["callback_data"] for b in keyboards(h.session.calls, since) if b.get("callback_data")]
    seen = await crawl(h, OWNER, seeds, NO_RESTYLE)
    assert len(seen) > 120
    for prefix in ("tka:v:", "prq:v:", "usr:", "adm:fj:", "adm:wl:", "adm:ub:", "adm:tx:", "adm:mi:", "tk:cat:"):
        assert any(c.startswith(prefix) for c in seen), prefix

    since = len(h.session.calls)
    await h.say("/start")
    seeds = [b["callback_data"] for b in keyboards(h.session.calls, since) if b.get("callback_data")]
    seen = await crawl(h, USER, seeds + ["tk:mine", "tk:v:1", "pay:inv:2"], NO_RESTYLE)
    assert {"tk:new:feature", "tk:new:bug", "tk:new:pm", "pay:open:donate"} <= seen
    check_colours(keyboards(h.session.calls))


async def test_back_returns_to_the_screen_it_came_from(h):
    """Breadth-first walk: for every screen reached by pressing a button on screen P, pressing its back button
    must show P again (screens that just redraw themselves after an action are skipped)."""
    await build_world(h)
    for uid, seeds in ((OWNER, ["adm:home"]), (USER, ["menu:home", "tk:mine"])):
        parents, backs, texts, queue, seen, wrong = {}, {}, {}, list(seeds), set(), []
        while queue and len(seen) < 400:
            cb = queue.pop(0)
            # (a ready close reason closes the conversation at once, so later screens of the walk would be gone;
            # it is tested on its own in test_conversation_screen)
            if cb in seen or SKIP.search(cb) or cb.startswith("tka:cr:"):
                continue
            seen.add(cb)
            since = len(h.session.calls)
            await h.press(cb, uid=uid)
            text, rows = h.screen()
            texts[cb] = text
            labels = [b for b in flat(rows) if b[1] != "adm:noop"]          # previews in the button editor
            back = next((b[1] for b in labels if b[0].startswith(("🔙", "↩️"))), None) or next(
                (b[1] for b in labels if b[0].startswith("✖️")), None)
            backs[cb] = back
            parent = parents.get(cb)
            redrawn = parent is not None and back == backs.get(parent)    # an action that redraws the same screen
            if parent and back and back not in (parent, cb) and not redrawn:
                await h.press(back, uid=uid)                              # does back show the parent screen?
                if h.screen()[0] != texts.get(parent):
                    wrong.append((parent, cb, back))
                await h.press(cb, uid=uid)
            for b in keyboards(h.session.calls, since):
                child = b.get("callback_data")
                if child and child not in seen and child not in parents:
                    parents[child] = cb
                    queue.append(child)
        # pagination / tabs, editor actions that redraw a related screen, toasts (tka:m) and sending a ready answer (it
        # returns to the conversation), and setting a bug stage are not "children"; a donation amount
        # creates a new invoice on every press (its own back chain is checked in test_donate)
        wrong = [w for w in wrong if not w[0].startswith("pay:amt:") and not re.match(r"^(tka:l:|tka:m:|tka:qs:|tka:ss:|pay:back:|adm:cn:\d+:up|adm:cr:\d+:(up|kind)|prq:l:|adm:mi:\d+:(up|down|join|style|noemoji)"
                                                  r"|adm:wl:\d+:(up|down)|adm:ub:\w+:(style|noemoji|reset)"
                                                  r"|adm:tx:\w+:reset$)", w[1])]
        assert not wrong, wrong[:10]


async def test_sub_menu_back_goes_to_its_parent_menu_not_home(h):
    await build_world(h)
    sub = await h.ctx.db.scalar("SELECT id FROM menu_items WHERE title='📂 بیشتر'")
    deep = await h.ctx.db.scalar("SELECT id FROM menu_items WHERE title='📂 عمیق‌تر'")
    await h.press(f"menu:i:{deep}")
    back = [b for b in flat(h.screen()[1]) if b[0].startswith("🔙")][0]
    assert back[1] == f"menu:i:{sub}" and back[2] == "danger"


async def test_input_prompts_cancel_back_to_where_they_were_opened(h):
    await build_world(h)
    await h.press("tka:v:1:iof0", uid=OWNER)
    await h.press("tka:x:1:iof0", uid=OWNER)
    cancel = flat(h.screen()[1])[0]
    assert cancel[0].startswith("✖️") and cancel[1] == "tka:v:1:iof0" and cancel[2] == "danger"
    await h.press(cancel[1], uid=OWNER)
    assert [b[1] for b in flat(h.screen()[1]) if b[0].startswith("🔙")] == ["adm:in:of0"]
    await h.press("tka:v:1:Lfboh0", uid=OWNER)                    # a screen opened from an older version's list
    assert [b[1] for b in flat(h.screen()[1]) if b[0].startswith("🔙")] == ["adm:in:of0"]


async def test_a_profile_opened_from_a_conversation_returns_to_it(h):
    await build_world(h)
    await h.press(f"usr:{USER}:t1", uid=OWNER)
    assert [b[1] for b in flat(h.screen()[1]) if b[0].startswith("🔙")] == ["tka:v:1:c"]
    await h.press(f"usr:{USER}:tk:t1", uid=OWNER)
    assert f"tka:v:1:u{USER}_t1" in [b[1] for b in flat(h.screen()[1])]
    await h.press(f"tka:v:1:u{USER}_t1", uid=OWNER)
    assert [b[1] for b in flat(h.screen()[1]) if b[0].startswith("🔙")] == [f"usr:{USER}:tk:t1"]
    await h.press(f"usr:{USER}:tk:t1", uid=OWNER)                # ... and back again to the profile, then the start
    assert [b[1] for b in flat(h.screen()[1]) if b[0].startswith("🔙")] == [f"usr:{USER}:t1"]


def test_no_pasarguard_branding_in_any_default_text_button_or_command():
    import mcmanagerbot.context  # noqa: F401  (registers all defaults)
    banned = re.compile(r"پاسارگارد|pasar\s*guard|pasar_guard|pasarguardgp", re.I)
    pieces = [d.default for d in TEXT_DEFS.values()]
    pieces += [d.label for d in BTN_DEFS.values()] + [d.title for d in BTN_DEFS.values()]
    pieces += [item[1] for item in menu.DEFAULT_ITEMS] + list(commands.COMMANDS_FA.values())
    assert not [p for p in pieces if banned.search(p)]
    assert any("MrClock" in p for p in pieces)


async def test_no_pasarguard_link_or_name_in_a_fresh_database(h):
    rows = await h.ctx.db.fetchall("SELECT title, payload FROM menu_items")
    blob = str([tuple(r) for r in rows]) + str(h.ctx.settings.get("force_join_channels"))
    assert "Pasar" not in blob and "پاسارگارد" not in blob
    await h.say("/start")
    await h.say("/help")
    assert not [d for d in calls(h, "SendMessage") if "پاسارگارد" in d.get("text", "") or "Pasar" in d.get("text", "")]
