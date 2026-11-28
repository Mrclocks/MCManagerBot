from conftest import OWNER
from helpers import callbacks
from mcmanagerbot import menu

MAIN = {"feature", "bug", "pm", "donate", "mine"}


async def main_items(h):
    return await h.ctx.db.fetchall("SELECT * FROM menu_items WHERE system=1")


async def test_all_main_buttons_are_protected_from_deletion(h):
    rows = await main_items(h)
    assert {r["kind"] for r in rows} == MAIN
    for r in rows:
        await h.press(f"adm:mi:{r['id']}", uid=OWNER)
        assert f"adm:mi:{r['id']}:del" not in callbacks(h), r["title"]   # no delete button at all
        assert "🔒" in h.screen()[0]
        await h.press(f"adm:mi:{r['id']}:del", uid=OWNER)                # even a hand-made press is refused
        await h.press(f"adm:mi:{r['id']}:delok", uid=OWNER)
    assert len(await main_items(h)) == len(rows)


async def test_main_buttons_can_still_be_switched_off_and_on_and_edited(h):
    r = await h.ctx.db.fetchone("SELECT id FROM menu_items WHERE kind='pm'")
    await h.press(f"adm:mi:{r['id']}:toggle", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT enabled FROM menu_items WHERE id=?", (r["id"],)))["enabled"] == 0
    await h.press(f"adm:mi:{r['id']}:toggle", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT enabled FROM menu_items WHERE id=?", (r["id"],)))["enabled"] == 1
    await h.press(f"adm:mi:{r['id']}:title", uid=OWNER)
    await h.say("📨 دایرکت", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT title FROM menu_items WHERE id=?", (r["id"],)))["title"] == "📨 دایرکت"


async def test_custom_buttons_are_still_deletable(h):
    await h.ctx.db.execute("INSERT INTO menu_items(kind, title, payload, sort) VALUES('text','mine','x',99)")
    mid = await h.ctx.db.scalar("SELECT MAX(id) FROM menu_items")
    await h.press(f"adm:mi:{mid}:delok", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM menu_items WHERE id=?", (mid,), 0) == 0


async def test_missing_main_buttons_come_back_and_edited_ones_are_left_alone(h):
    await h.ctx.db.execute("DELETE FROM menu_items WHERE kind IN ('bug','donate')")
    assert await menu.ensure_defaults(h.ctx) == 2
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM menu_items WHERE kind='bug' AND system=1") == 1
    await h.ctx.db.execute("UPDATE menu_items SET enabled=0, title='x' WHERE kind='feature'")
    assert await menu.ensure_defaults(h.ctx) == 0
    r = await h.ctx.db.fetchone("SELECT enabled, title FROM menu_items WHERE kind='feature'")
    assert (r["enabled"], r["title"]) == (0, "x")
