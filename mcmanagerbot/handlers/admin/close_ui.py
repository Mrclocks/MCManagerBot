"""🔒 Ready reasons for closing a conversation (see tickets_ui): the button, the text the user is told, and whether it
counts as solved or rejected. {name} is the user's name and {ticket_id} the conversation's number."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc, normalize_vars, plain, var_lines
from ...services import tickets
from ...ui import ab, flash, kb, paged, show
from .canned_ui import VARS
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-close-reasons"), "support")

KIND_FA = {"solved": "✅ حل شد", "rejected": "🚫 رد شد"}
BODY_LIMIT = 500


async def list_screen(event, ctx: AppContext) -> None:
    rows = [[ab(c["title"], f"adm:cr:{c['id']}")] for c in await tickets.close_reasons(ctx)]
    rows = paged(rows, "adm:cr")
    rows += [[ab("➕ دلیل آماده‌ی جدید", "adm:cr:new")], [ab("🔙 بازگشت", "adm:set")]]
    await show(event, "🔒 <b>دلیل‌های آماده‌ی بستن</b>\n"
                      "در صفحه‌ی «✅ بستن» هر گفتگو، با یک کلیک می‌بندند و متنشان برای کاربر ارسال می‌شود.\n\n"
                      f"متغیرها:\n{var_lines(VARS)}", kb(*rows))


async def item_screen(event, ctx: AppContext, rid: int) -> None:
    c = await ctx.db.fetchone("SELECT * FROM close_reasons WHERE id=?", (rid,))
    if not c:
        return await list_screen(event, ctx)
    await show(event, f"🔒 <b>{esc(c['title'])}</b>\nنوع بستن: {KIND_FA.get(c['kind'], c['kind'])}\n"
                      f"━━━━━━━━━━━━\n{c['body']}",
               kb([ab("✏️ عنوان", f"adm:cr:{rid}:t"), ab("✏️ متن", f"adm:cr:{rid}:b")],
                  [ab(f"نوع: {KIND_FA.get(c['kind'], c['kind'])}", f"adm:cr:{rid}:kind")],
                  [ab("⬆️ بالاتر", f"adm:cr:{rid}:up"), ab("🗑 حذف", f"adm:cr:{rid}:del")],
                  [ab("🔙 بازگشت", "adm:cr")]))


@router.callback_query(F.data == "adm:cr")
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    await list_screen(cb, ctx)


@router.callback_query(F.data == "adm:cr:new")
async def cb_new(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "cr_new_title", "➕ <b>دلیل آماده‌ی جدید</b> (۱ از ۲)\n"
              "عنوان کوتاه آن را بفرستید؛ روی دکمه نمایش داده می‌شود.", "adm:cr")


@on_input("cr_new_title")
async def in_new_title(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    title = plain(msg.text or "").strip()[:40]
    if not title:
        return await ask(msg, state, "cr_new_title", "⚠️ عنوان را به‌صورت متن بفرستید.", "adm:cr")
    await ask(msg, state, "cr_new_body", f"➕ <b>{esc(title)}</b> (۲ از ۲)\nمتنی که برای کاربر می‌رود را بفرستید.\n"
              "<i>برای همان متن عنوان، یک نقطه «.» بفرستید.</i>", "adm:cr", title=title)


@on_input("cr_new_body")
async def in_new_body(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    if not msg.text:
        return await ask(msg, state, "cr_new_body", "⚠️ متن را بفرستید.", "adm:cr", title=d["title"])
    body = esc(d["title"]) if msg.text.strip() == "." else normalize_vars(msg.html_text)
    if len(plain(body)) > BODY_LIMIT:
        return await ask(msg, state, "cr_new_body", f"⚠️ متن طولانی است (حداکثر {BODY_LIMIT} کاراکتر).", "adm:cr",
                         title=d["title"])
    top = await ctx.db.scalar("SELECT MAX(sort) FROM close_reasons", default=0) or 0
    rid = await ctx.db.execute("INSERT INTO close_reasons(title, body, sort) VALUES(?,?,?)",
                               (d["title"], body, top + 10))
    await ctx.audit(msg.from_user.id, "close_reason_add", d["title"])
    await flash(msg, "✅ اضافه شد. نوع بستن (حل شد / رد شد) را بررسی کنید.", seconds=8)
    await item_screen(msg, ctx, rid)


@router.callback_query(F.data.regexp(r"^adm:cr:\d+(:(t|b|kind|up|del|delok))?$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    rid = int(parts[2])
    action = parts[3] if len(parts) > 3 else ""
    c = await ctx.db.fetchone("SELECT * FROM close_reasons WHERE id=?", (rid,))
    if not c:
        return await list_screen(cb, ctx)
    if action == "t":
        return await ask(cb, state, "cr_title", "✏️ عنوان جدید را بفرستید.", f"adm:cr:{rid}", current=esc(c["title"]),
                         id=rid)
    if action == "b":
        return await ask(cb, state, "cr_body", "✏️ متن جدید را بفرستید.", f"adm:cr:{rid}", current=c["body"], id=rid)
    if action == "kind":
        await ctx.db.execute("UPDATE close_reasons SET kind=? WHERE id=?",
                             ("solved" if c["kind"] == "rejected" else "rejected", rid))
        await ctx.audit(cb.from_user.id, "close_reason_edit", c["title"])
    if action == "up":
        items = [r["id"] for r in await tickets.close_reasons(ctx)]
        i = items.index(rid)
        if i:
            items[i - 1], items[i] = items[i], items[i - 1]
            await ctx.db.batch([("UPDATE close_reasons SET sort=? WHERE id=?", ((n + 1) * 10, x))
                                for n, x in enumerate(items)])
        return await list_screen(cb, ctx)
    if action == "del":
        return await show(cb, f"🗑 «{esc(c['title'])}» حذف شود؟",
                          kb([ab("✅ بله، حذف شود", f"adm:cr:{rid}:delok"), ab("↩️ نه", f"adm:cr:{rid}")]))
    if action == "delok":
        await ctx.db.execute("DELETE FROM close_reasons WHERE id=?", (rid,))
        await ctx.audit(cb.from_user.id, "close_reason_delete", c["title"])
        return await list_screen(cb, ctx)
    await item_screen(cb, ctx, rid)


@on_input("cr_title")
async def in_title(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    title = plain(msg.text or "").strip()[:40]
    if title:
        await ctx.db.execute("UPDATE close_reasons SET title=? WHERE id=?", (title, d["id"]))
    await item_screen(msg, ctx, d["id"])


@on_input("cr_body")
async def in_body(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    body = normalize_vars(msg.html_text) if msg.text else ""
    if len(plain(body)) > BODY_LIMIT:
        await flash(msg, f"⚠️ متن طولانی است (حداکثر {BODY_LIMIT} کاراکتر).")
    elif body:
        await ctx.db.execute("UPDATE close_reasons SET body=? WHERE id=?", (body, d["id"]))
    await item_screen(msg, ctx, d["id"])
