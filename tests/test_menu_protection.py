from conftest import OWNER, USER
from mcmanagerbot import menu

MAIN = {"ads": None, "support": None, "service": None}
URLS = ("https://t.me/Pasar_Guard", "https://t.me/PasarGuardGP")


async def main_items(h):
    return await h.ctx.db.fetchall("SELECT * FROM menu_items WHERE system=1")


async def test_all_main_buttons_are_protected_from_deletion(h):
    rows = await main_items(h)
    kinds = {r["kind"] for r in rows}
    assert {"ads", "support", "service"} <= kinds and {r["payload"] for r in rows if r["kind"] == "url"} == set(URLS)
    for r in rows:
        await h.press(f"adm:mi:{r['id']}", uid=OWNER)
        buttons = [b[1] for row in h.screen()[1] for b in row]
        assert f"adm:mi:{r['id']}:del" not in buttons, r["title"]        # no delete button at all
        assert "🔒" in h.screen()[0]
        await h.press(f"adm:mi:{r['id']}:del", uid=OWNER)                # even a hand-made press is refused
        await h.press(f"adm:mi:{r['id']}:delok", uid=OWNER)
    assert len(await main_items(h)) == len(rows)


async def test_main_buttons_can_still_be_switched_off_and_on_and_edited(h):
    r = await h.ctx.db.fetchone("SELECT id FROM menu_items WHERE kind='support'")
    await h.press(f"adm:mi:{r['id']}:toggle", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT enabled FROM menu_items WHERE id=?", (r["id"],)))["enabled"] == 0
    await h.press(f"adm:mi:{r['id']}:toggle", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT enabled FROM menu_items WHERE id=?", (r["id"],)))["enabled"] == 1
    await h.press(f"adm:mi:{r['id']}:title", uid=OWNER)
    await h.say("🆘 کمک", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT title FROM menu_items WHERE id=?", (r["id"],)))["title"] == "🆘 کمک"


async def test_custom_buttons_are_still_deletable(h):
    await h.ctx.db.execute("INSERT INTO menu_items(kind, title, payload, sort) VALUES('text','mine','x',99)")
    mid = await h.ctx.db.scalar("SELECT MAX(id) FROM menu_items")
    await h.press(f"adm:mi:{mid}:delok", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM menu_items WHERE id=?", (mid,), 0) == 0


async def test_missing_main_buttons_come_back_and_edited_ones_are_left_alone(h):
    await h.ctx.db.execute("PRAGMA foreign_keys=OFF")
    await h.ctx.db.execute("DELETE FROM menu_items WHERE kind IN ('support','service')")     # e.g. deleted by an old version
    assert await menu.ensure_defaults(h.ctx) == 2
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM menu_items WHERE kind='support' AND system=1") == 1
    # an admin repointed the channel button: it must not be duplicated on the next start
    await h.ctx.db.execute("UPDATE menu_items SET payload='https://t.me/other' WHERE payload=?", (URLS[0],))
    assert await menu.ensure_defaults(h.ctx) == 0
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM menu_items WHERE kind='url'") == 2
    # a switched-off + renamed main button is left exactly as configured
    await h.ctx.db.execute("UPDATE menu_items SET enabled=0, title='x' WHERE kind='ads'")
    assert await menu.ensure_defaults(h.ctx) == 0
    r = await h.ctx.db.fetchone("SELECT enabled, title FROM menu_items WHERE kind='ads'")
    assert (r["enabled"], r["title"]) == (0, "x")


async def test_old_databases_get_their_buttons_protected_by_the_migration(tmp_path):
    import sqlite3
    from mcmanagerbot import migrations
    from mcmanagerbot.db import Database
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    for i, sql in enumerate(migrations.MIGRATIONS[:9], 1):
        con.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version={i};\nCOMMIT;")
    assert con.execute("SELECT COUNT(*) FROM menu_items WHERE kind='url' AND system=1").fetchone()[0] == 0
    con.close()
    db = Database(path)
    await db.connect()
    try:
        assert await db.scalar("SELECT COUNT(*) FROM menu_items WHERE kind='url' AND system=1") == 2
        assert await db.scalar("SELECT COUNT(*) FROM menu_items WHERE system=1") == 7
    finally:
        await db.close()
