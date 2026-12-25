"""⚡️ Ready answers: short texts an admin sends to a conversation with one tap (see tickets_ui).
Each has a title (its button) and a text; {name} is the user's name and {ticket_id} the conversation's number."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc, normalize_vars, plain, var_lines
from ...ui import ab, flash, kb, paged, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-canned"), "support")

VARS = {"name": "نام کاربر", "ticket_id": "شماره‌ی گفتگو"}


async def list_screen(event, ctx: AppContext) -> None:
    items = await ctx.db.fetchall("SELECT * FROM canned ORDER BY sort, id")
    rows = [[ab(c["title"], f"adm:cn:{c['id']}")] for c in items]
    rows = paged(rows, "adm:cn")
    rows += [[ab("➕ پاسخ آماده‌ی جدید", "adm:cn:new")], [ab("🔙 بازگشت", "adm:set")]]
    await show(event, "⚡️ <b>پاسخ‌های آماده</b>\n"
                      "متن‌هایی که در صفحه‌ی هر گفتگو با یک کلیک برای کاربر ارسال می‌شوند.\n\n"
                      f"متغیرها:\n{var_lines(VARS)}", kb(*rows))


async def item_screen(event, ctx: AppContext, cid: int) -> None:
    c = await ctx.db.fetchone("SELECT * FROM canned WHERE id=?", (cid,))
    if not c:
        return await list_screen(event, ctx)
    await show(event, f"⚡️ <b>{esc(c['title'])}</b>\n━━━━━━━━━━━━\n{c['body']}",
               kb([ab("✏️ عنوان", f"adm:cn:{cid}:t"), ab("✏️ متن", f"adm:cn:{cid}:b")],
                  [ab("⬆️ بالاتر", f"adm:cn:{cid}:up"), ab("🗑 حذف", f"adm:cn:{cid}:del")],
                  [ab("🔙 بازگشت", "adm:cn")]))


@router.callback_query(F.data == "adm:cn")
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    await list_screen(cb, ctx)


@router.callback_query(F.data == "adm:cn:new")
async def cb_new(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "cn_new_title", "➕ <b>پاسخ آماده‌ی جدید</b> (۱ از ۲)\n"
              "عنوان کوتاه آن را بفرستید؛ روی دکمه نمایش داده می‌شود (مثلاً «🙏 دریافت شد»).", "adm:cn")


@on_input("cn_new_title")
async def in_new_title(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    title = plain(msg.text or "").strip()[:40]
    if not title:
        return await ask(msg, state, "cn_new_title", "⚠️ عنوان را به‌صورت متن بفرستید.", "adm:cn")
    await ask(msg, state, "cn_new_body", f"➕ <b>{esc(title)}</b> (۲ از ۲)\nمتن پاسخ را بفرستید (قالب‌بندی حفظ می‌شود).\n\n"
              f"متغیرها:\n{var_lines(VARS)}", "adm:cn", title=title)


@on_input("cn_new_body")
async def in_new_body(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    if not msg.text:
        return await ask(msg, state, "cn_new_body", "⚠️ متن پاسخ را بفرستید.", "adm:cn", title=d["title"])
    top = await ctx.db.scalar("SELECT MAX(sort) FROM canned", default=0) or 0
    cid = await ctx.db.execute("INSERT INTO canned(title, body, sort) VALUES(?,?,?)",
                               (d["title"], normalize_vars(msg.html_text)[:3000], top + 10))
    await ctx.audit(msg.from_user.id, "canned_add", d["title"])
    await flash(msg, "✅ پاسخ آماده اضافه شد.", seconds=6)
    await item_screen(msg, ctx, cid)


@router.callback_query(F.data.regexp(r"^adm:cn:\d+(:(t|b|up|del|delok))?$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    cid = int(parts[2])
    action = parts[3] if len(parts) > 3 else ""
    c = await ctx.db.fetchone("SELECT * FROM canned WHERE id=?", (cid,))
    if not c:
        return await list_screen(cb, ctx)
    if action == "t":
        return await ask(cb, state, "cn_title", "✏️ عنوان جدید را بفرستید.", f"adm:cn:{cid}", current=esc(c["title"]),
                         id=cid)
    if action == "b":
        return await ask(cb, state, "cn_body", f"✏️ متن جدید را بفرستید.\n\nمتغیرها:\n{var_lines(VARS)}",
                         f"adm:cn:{cid}", current=c["body"], id=cid)
    if action == "up":
        prev = await ctx.db.fetchone("SELECT id, sort FROM canned WHERE sort<? OR (sort=? AND id<?) "
                                     "ORDER BY sort DESC, id DESC LIMIT 1", (c["sort"], c["sort"], cid))
        if prev:
            await ctx.db.batch([("UPDATE canned SET sort=? WHERE id=?", (prev["sort"], cid)),
                                ("UPDATE canned SET sort=? WHERE id=?", (c["sort"], prev["id"]))])
            if prev["sort"] == c["sort"]:
                await ctx.db.execute("UPDATE canned SET sort=sort-1 WHERE id=?", (cid,))
        return await list_screen(cb, ctx)
    if action == "del":
        return await show(cb, f"🗑 «{esc(c['title'])}» حذف شود؟",
                          kb([ab("✅ بله، حذف شود", f"adm:cn:{cid}:delok"), ab("↩️ نه", f"adm:cn:{cid}")]))
    if action == "delok":
        await ctx.db.execute("DELETE FROM canned WHERE id=?", (cid,))
        await ctx.audit(cb.from_user.id, "canned_delete", c["title"])
        return await list_screen(cb, ctx)
    await item_screen(cb, ctx, cid)


@on_input("cn_title")
async def in_title(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    title = plain(msg.text or "").strip()[:40]
    if title:
        await ctx.db.execute("UPDATE canned SET title=? WHERE id=?", (title, d["id"]))
    await item_screen(msg, ctx, d["id"])


@on_input("cn_body")
async def in_body(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    if msg.text:
        await ctx.db.execute("UPDATE canned SET body=? WHERE id=?", (normalize_vars(msg.html_text)[:3000], d["id"]))
    await item_screen(msg, ctx, d["id"])
