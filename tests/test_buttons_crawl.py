"""Press EVERY button reachable from /start and /admin and make sure each one has a working handler."""
import re
import time

from aiogram.dispatcher.event.bases import UNHANDLED

from conftest import OWNER, USER
from test_phase3 import setup_shop

# destructive / external-effect buttons are covered by dedicated tests
SKIP = re.compile(r":del$|:delok$|cxok|rmok|:ban$|^bc:go$|:retry:|^ord:ok:|^ord:pub:|^adm:bk:now$|^usr:\d+:msg$"
                  r"|^tka:c:|^tk:close:|^adm:svc:t$")


def keyboards(calls, since):
    out = []
    for name, d in calls[since:]:
        rm = d.get("reply_markup")
        if rm:
            out += [b for row in rm["inline_keyboard"] for b in row]
    return out


async def build_world(h):
    await setup_shop(h)
    db = h.ctx.db
    now = int(time.time())
    await db.execute("INSERT INTO menu_items(parent_id, kind, title, payload, sort) VALUES(NULL,'text','📘 راهنما','<b>x</b>',20)")
    await db.execute("INSERT INTO menu_items(parent_id, kind, title, payload, sort) VALUES(NULL,'url','🔗 سایت','https://example.com',30)")
    sub = await db.execute("INSERT INTO menu_items(parent_id, kind, title, sort) VALUES(NULL,'submenu','📂 بیشتر',40)")
    await db.execute("INSERT INTO menu_items(parent_id, kind, title, payload, sort) VALUES(?, 'text','داخل','y',10)", (sub,))
    await db.execute("INSERT INTO users(id, username, first_name, created_at, last_seen) VALUES(?,?,?,?,?)",
                     (USER, "bob", "Bob", now, now))
    # one order of every interesting kind
    for i, st in enumerate(("pending_review", "awaiting_ad", "ad_review", "ad_ready", "active", "finished",
                            "rejected", "awaiting_payment", "cancelled"), start=1):
        await db.execute(
            "INSERT INTO orders(id, user_id, status, days, per_day, total, destination_id, receipt_kind, receipt_text,"
            " receipt_key, created_at, updated_at) VALUES(?,?,?,?,?,?,1,'text','tx-hash-%d','k%d',?,?)" % (i, i),
            (i, USER, st, 3, 2.0, 6.0, now, now))
    await db.execute("INSERT INTO publications(order_id, chat_id, thread_id, message_ids, mode, published_at, expires_at)"
                     " VALUES(5,-100,5,'[1000]','forward',?,?)", (now, now + 86400))
    await db.execute("INSERT INTO ad_sources(order_id, chat_id, message_id) VALUES(3,?,7)", (USER,))
    # free payments: both menu buttons on, a custom wallet per purpose, a support ticket and requests in every state
    await db.execute("UPDATE menu_items SET enabled=1 WHERE kind IN ('donate','pay_service')")
    await db.execute("INSERT INTO wallets(network, address, scope) VALUES('TRON','TDonateWallet1234567890abcdef','donate')")
    await db.execute("INSERT INTO wallets(network, address, scope) VALUES('Gram','EQService-wallet-address-12345','service')")
    await db.execute("INSERT OR IGNORE INTO tickets(id, user_id, kind, status, subject, created_at, updated_at) "
                     "VALUES(1,?, 'support','open','hi',?,?)", (USER, now, now))
    for i, (kind, st) in enumerate((("donate", "pending_review"), ("service", "awaiting_payment"), ("support", "paid"),
                                    ("donate", "rejected"), ("support", "cancelled")), start=1):
        await db.execute(
            "INSERT INTO pay_requests(id, kind, user_id, ticket_id, amount, note, wallet_network, wallet_address, status,"
            " receipt_kind, receipt_text, receipt_key, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,'text','hash-%d','pk%d',?,?)"
            % (i, i),
            (i, kind, USER, 1 if kind == "support" else None, 5.0, "note", "TRON" if kind == "support" else None,
             "TSupportWallet123456789012345" if kind == "support" else None, st, now, now))
    await db.execute("UPDATE menu_items SET enabled=1 WHERE kind='service'")
    for i, (kind, st) in enumerate((("support", "open"), ("service", "answered"), ("support", "closed")), start=1):
        await db.execute("INSERT OR IGNORE INTO tickets(id, user_id, kind, status, subject, created_at, updated_at) "
                         "VALUES(?,?,?,?,?,?,?)", (i, USER, kind, st, "hello", now, now))
        await db.execute("INSERT INTO ticket_msgs(ticket_id, sender, chat_id, message_id, preview, created_at) "
                         "VALUES(?,'user',?,?,'hi',?)", (i, USER, 40 + i, now))


async def crawl(h, uid, seeds, limit=700):
    seen, queue, pressed = set(), list(seeds), 0
    while queue and pressed < limit:
        cb = queue.pop(0)
        if cb in seen or SKIP.search(cb):
            continue
        seen.add(cb)
        since = len(h.session.calls)
        res = await h.press(cb, uid=uid)
        pressed += 1
        assert res is not UNHANDLED, f"button {cb!r} has no handler"
        for b in keyboards(h.session.calls, since):
            if b.get("callback_data") and b["callback_data"] not in seen:
                queue.append(b["callback_data"])
    return seen


async def test_every_admin_button_has_a_working_handler(h):
    await build_world(h)
    await h.say("/admin", uid=OWNER)
    first = [b["callback_data"] for b in keyboards(h.session.calls, 0) if b.get("callback_data")]
    seen = await crawl(h, OWNER, first)
    # sanity: the crawl really went deep through the whole panel
    for must in ("adm:c:sell", "adm:pr", "adm:wl:1", "adm:dst:1", "adm:menu:0", "adm:ub:back", "adm:tx:start:fa",
                 "adm:ad", "adm:usr", f"usr:{USER}", "adm:ord", "ord:v:1", "ord:v:5", "ord:v:3", "adm:stats",
                 "adm:log", "adm:bk", "adm:bp", "adm:st:tz", "adm:tk", "tka:v:1", "tka:v:3", "adm:arc", "adm:hc",
                 "adm:mlay:0", "adm:c:support"):
        assert must in seen, f"{must} was never reachable from the panel"
    assert len(seen) > 120


async def test_every_user_button_has_a_working_handler(h):
    await build_world(h)
    await h.say("/start", uid=USER)
    first = [b["callback_data"] for b in keyboards(h.session.calls, 0) if b.get("callback_data")]
    seen = await crawl(h, USER, first)
    for must in ("ads:start", "ads:custom", "ads:days:7", "menu:home", "tk:open:support", "tk:open:service"):
        assert must in seen, must
    await h.say("/myorders", uid=USER)
    extra = [b["callback_data"] for b in keyboards(h.session.calls, 0) if b.get("callback_data")]
    await crawl(h, USER, extra)


async def test_every_callback_in_the_code_base_is_handled(h):
    """Static check: every literal callback_data / ab(...) string in the sources matches some registered handler."""
    import pathlib
    import aiogram
    src = "\n".join(p.read_text() for p in pathlib.Path("mcmanagerbot").rglob("*.py"))
    literals = set(re.findall(r'(?:callback_data=|ab\([^"\n]*?,\s*|make\([^"\n]*?,\s*)f?"((?:adm|ord|usr|ads|menu|bc|tka|tk):[^"{]*)', src))
    assert literals
    for lit in sorted(literals):
        probe = lit if not lit.endswith(":") else lit + "1"
        res = await h.press(probe, uid=OWNER)
        assert res is not UNHANDLED, f"{probe!r} is produced by the code but nothing handles it"
