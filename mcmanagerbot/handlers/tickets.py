"""User side of conversations: feature requests, bug reports and personal messages.

Flow: main menu -> section (its description + the category picker) -> category -> write the message.
A personal message has no categories: main menu -> write the message (or continue the open conversation).
Every step's back button returns to the step before it."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message

from .. import menu
from ..context import AppContext
from ..core import jdate
from ..core.htmlutil import join_fit
from ..core.ticket_defaults import CATEGORIES, KINDS, PM_CATEGORY, has_categories
from ..services import tickets
from ..services.tickets import category_html, category_label, t
from ..ui import flash, kb, show

router = Router(name="tickets")

# feature requests and bug reports open a new item each time (limited); a personal message continues the open
# conversation of its category
CONTINUES = {"pm"}


class Conversation(StatesGroup):
    wait = State()


def home_btn(ctx: AppContext):
    return ctx.buttons.make("home", "menu:home")


def close_btn(ctx: AppContext, tid: int):
    return ctx.buttons.make("ticket_close", f"tk:close:{tid}")


def mine_btn(ctx: AppContext):
    return ctx.buttons.make("my_tickets", "tk:mine")


async def guard_section(event, ctx: AppContext, state: FSMContext, kind: str) -> bool:
    """False (and the reason shown) when the section is off or the user has too many open items."""
    if not await menu.is_enabled(ctx, kind):
        await state.clear()
        await show(event, t(ctx, kind, "off"), kb([home_btn(ctx)]))
        return False
    if kind not in CONTINUES:
        n = await tickets.open_count(ctx, event.from_user.id, kind)
        if n >= ctx.settings.get("ticket_max_open"):
            await state.clear()
            await show(event, t(ctx, kind, "too_many", count=n), kb([mine_btn(ctx)], [home_btn(ctx)]))
            return False
    return True


async def section(event, ctx: AppContext, state: FSMContext, kind: str) -> None:
    """The section's description and its category picker."""
    await state.clear()
    if not await guard_section(event, ctx, state, kind):
        return
    if not has_categories(kind):                  # personal message: straight to writing
        return await write_step(event, ctx, state, kind, PM_CATEGORY)
    cats = [ctx.buttons.make(f"cat_{c}", f"tk:cat:{kind}:{c}") for c in CATEGORIES]
    await show(event, t(ctx, kind, "intro"), kb(cats, [ctx.buttons.make("back", "menu:home")]))


async def write_step(event, ctx: AppContext, state: FSMContext, kind: str, cat: str) -> None:
    """Ask for the message; a personal message continues its open conversation instead of opening a new one."""
    if has_categories(kind):
        back = ctx.buttons.make("back", f"tk:new:{kind}")
        nav = [back, home_btn(ctx)]
    else:
        nav = [home_btn(ctx)]
    label = category_html(ctx, cat)
    await state.set_state(Conversation.wait)
    if kind in CONTINUES:
        row = await tickets.open_ticket(ctx, event.from_user.id, kind, cat if has_categories(kind) else None)
        if row:
            await state.set_data({"kind": kind, "cat": row["category"], "tid": row["id"]})
            return await show(event, t(ctx, kind, "open", ticket_id=row["id"], category=label),
                              kb([close_btn(ctx, row["id"])], nav))
    await state.set_data({"kind": kind, "cat": cat})
    await show(event, t(ctx, kind, "prompt", category=label), kb(nav))


@router.callback_query(F.data.regexp(r"^tk:new:(feature|bug|pm)$"))
async def cb_new(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await section(cb, ctx, state, cb.data.split(":")[2])


@router.callback_query(F.data.regexp(r"^tk:cat:(feature|bug|pm):(bot|migration|template)$"))
async def cb_category(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, kind, cat = cb.data.split(":")
    if not has_categories(kind):                  # an old category button of a personal message
        return await section(cb, ctx, state, kind)
    if not await guard_section(cb, ctx, state, kind):
        return
    await write_step(cb, ctx, state, kind, cat)


async def own_ticket(cb: CallbackQuery, ctx: AppContext):
    row = await tickets.get(ctx, int(cb.data.split(":")[2]))
    if not row or row["user_id"] != cb.from_user.id or row["status"] == "closed":
        await show(cb, ctx.texts.get("ticket_gone"), kb([mine_btn(ctx)], [home_btn(ctx)]))
        return None
    return row


@router.callback_query(F.data.regexp(r"^tk:reply:\d+$"))
async def cb_reply(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    row = await own_ticket(cb, ctx)
    if not row:
        return
    await state.set_state(Conversation.wait)
    await state.set_data({"kind": row["kind"], "cat": row["category"], "tid": row["id"]})
    await show(cb, ctx.texts.get("ticket_reply_prompt", ticket_id=row["id"]),
               kb([close_btn(ctx, row["id"])], [ctx.buttons.make("back", f"tk:v:{row['id']}"), home_btn(ctx)]))


@router.callback_query(F.data.regexp(r"^tk:close:\d+$"))
async def cb_close(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    row = await own_ticket(cb, ctx)
    if not row:
        return
    await state.clear()
    await tickets.close(cb.bot, ctx, row["id"], cb.from_user.id, by_user=True)
    await show(cb, t(ctx, row["kind"], "closed", ticket_id=row["id"]), tickets.after_close_markup(ctx, row["kind"]))


async def target_ticket(msg: Message, ctx: AppContext, d: dict) -> tuple[int | None, str | None]:
    """(ticket id, problem text key) for a message typed in a conversation; a new item is created when needed."""
    uid, kind, cat = msg.from_user.id, d["kind"], d["cat"]
    row = await tickets.get(ctx, d["tid"]) if d.get("tid") else None
    if row and (row["user_id"] != uid or row["status"] == "closed"):
        row = None
    if row is None and kind in CONTINUES:
        row = await tickets.open_ticket(ctx, uid, kind, cat if has_categories(kind) else None)
    if row is not None:
        if await tickets.unanswered(ctx, row["id"]) >= ctx.settings.get("ticket_max_pending"):
            return None, "ticket_wait"
        return row["id"], None
    if kind not in CONTINUES and await tickets.open_count(ctx, uid, kind) >= ctx.settings.get("ticket_max_open"):
        return None, "too_many"
    return await tickets.create(ctx, uid, kind, cat, tickets.preview_of(msg)), None


@router.message(Conversation.wait)
async def got_message(msg: Message, ctx: AppContext, state: FSMContext, role: str | None) -> None:
    d = await state.get_data()
    if not tickets.valid(d.get("kind", ""), d.get("cat")):
        await state.clear()
        return await show(msg, ctx.texts.get("unknown"), await menu.user_menu(ctx, None, role))
    if not tickets.content_type(msg):
        return await flash(msg, ctx.texts.get("ticket_bad"))
    kind = d["kind"]
    if not await menu.is_enabled(ctx, kind):
        await state.clear()
        return await show(msg, t(ctx, kind, "off"), kb([home_btn(ctx)]))
    tid, problem = await target_ticket(msg, ctx, d)
    if problem == "ticket_wait":
        return await flash(msg, ctx.texts.get("ticket_wait"))
    if problem == "too_many":
        await state.clear()
        n = ctx.settings.get("ticket_max_open")
        return await show(msg, t(ctx, kind, "too_many", count=n), kb([mine_btn(ctx)], [home_btn(ctx)]))
    await tickets.user_message(msg.bot, ctx, tid, msg)
    await state.update_data(tid=tid)              # follow-up messages join the same conversation
    await show(msg, t(ctx, kind, "sent", ticket_id=tid, category=category_html(ctx, d["cat"])),
               kb([close_btn(ctx, tid)], [mine_btn(ctx), home_btn(ctx)]))


# ---- "my messages": kind -> category -> list -> conversation ---------------------------------------------------
PAGE = 8


def ticket_line(ctx: AppContext, row) -> str:
    cat = f"{category_html(ctx, row['category'])} • " if has_categories(row["kind"]) else ""
    return (f"#{row['id']} • {tickets.KIND_ICON[row['kind']]} {tickets.KIND_NAME[row['kind']]} • "
            f"{cat}{tickets.USER_STATUS[row['status']]}")


def short_line(row) -> str:
    """One conversation as a button: status dot, number and what it was about."""
    dot = {"open": "🔴", "answered": "🟢", "closed": "⚪️"}[row["status"]]
    return f"{dot} #{row['id']} • {row['subject'][:28] or '—'}"


async def my_tickets(event, ctx: AppContext, state: FSMContext) -> None:
    """Level 1: the three sections with how many conversations (and how many are waiting for an answer)."""
    await state.clear()
    uid = event.from_user.id
    if not await ctx.db.scalar("SELECT 1 FROM tickets WHERE user_id=? LIMIT 1", (uid,)):
        return await show(event, ctx.texts.get("my_tickets_empty"), kb([home_btn(ctx)]))
    rows = []
    for kind in KINDS:
        n = await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE user_id=? AND kind=?", (uid, kind), 0)
        live = await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE user_id=? AND kind=? AND status<>'closed'",
                                   (uid, kind), 0)
        mark = f" ({n})" if n else ""
        rows.append([InlineKeyboardButton(text=f"{tickets.KIND_ICON[kind]} {tickets.KIND_NAME[kind]}{mark}",
                                          callback_data=f"tk:mk:{kind}", style="primary" if live else None)])
    rows.append([home_btn(ctx)])
    await show(event, ctx.texts.get("my_tickets_title"), kb(*rows))


@router.callback_query(F.data == "tk:mine")
async def cb_mine(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await my_tickets(cb, ctx, state)


@router.callback_query(F.data.regexp(r"^tk:mk:(feature|bug|pm)$"))
async def cb_mine_kind(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    """Level 2: the categories of one section, with counts (a personal message has none: straight to its list)."""
    await state.clear()
    kind = cb.data.split(":")[2]
    uid = cb.from_user.id
    if not has_categories(kind):
        return await mine_list(cb, ctx, kind, "all", 0)
    rows = []
    for cat in CATEGORIES:
        n = await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE user_id=? AND kind=? AND category=?", (uid, kind, cat), 0)
        live = await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE user_id=? AND kind=? AND category=? AND status<>'closed'",
                                   (uid, kind, cat), 0)
        rows.append(InlineKeyboardButton(text=f"{category_label(ctx, cat)}{f' ({n})' if n else ''}",
                                         icon_custom_emoji_id=ctx.buttons.emoji(f"cat_{cat}"),
                                         callback_data=f"tk:ml:{kind}:{cat}:0", style="primary" if live else None))
    await show(cb, ctx.texts.get("mine_kind", kind=f"{tickets.KIND_ICON[kind]} {tickets.KIND_NAME[kind]}"),
               kb(rows, [ctx.buttons.make("back", "tk:mine"), home_btn(ctx)]))


@router.callback_query(F.data.regexp(r"^tk:ml:(feature|bug|pm):(bot|migration|template|all):\d+$"))
async def cb_mine_list(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    _, _, kind, cat, page_s = cb.data.split(":")
    await mine_list(cb, ctx, kind, cat, int(page_s))


def mine_back(kind: str) -> str:
    """Where "back" from a section's list of conversations leads."""
    return f"tk:mk:{kind}" if has_categories(kind) else "tk:mine"


def mine_list_cb(kind: str, cat: str) -> str:
    """The list a conversation belongs to (a personal message: the section itself, which is its list)."""
    return f"tk:ml:{kind}:{cat}:0" if has_categories(kind) else f"tk:mk:{kind}"


async def mine_list(cb: CallbackQuery, ctx: AppContext, kind: str, cat: str, page: int) -> None:
    """Level 3: the conversations of one section + category ("all" = every category), newest first, paged."""
    uid = cb.from_user.id
    where, params = "user_id=? AND kind=?", (uid, kind)
    if cat != "all":
        where, params = where + " AND category=?", (*params, cat)
    total = await ctx.db.scalar(f"SELECT COUNT(*) FROM tickets WHERE {where}", params, 0)
    rows = await ctx.db.fetchall(f"SELECT * FROM tickets WHERE {where} "
                                 "ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?", (*params, PAGE, page * PAGE))
    buttons = [[InlineKeyboardButton(text=short_line(r), callback_data=f"tk:v:{r['id']}")] for r in rows]
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"tk:ml:{kind}:{cat}:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"tk:ml:{kind}:{cat}:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([ctx.buttons.make("back", mine_back(kind)), home_btn(ctx)])
    text = ctx.texts.get("mine_list", kind=f"{tickets.KIND_ICON[kind]} {tickets.KIND_NAME[kind]}",
                         category="📋 همه" if cat == "all" else category_html(ctx, cat), count=total)
    if not rows:
        text += "\n\n" + ctx.texts.get("mine_list_empty")
    await show(cb, text, kb(*buttons))


async def conversation_screen(event, ctx: AppContext, row, page: int = 0) -> None:
    """One of the user's own conversations, chat-like (newest page; older ones with ⬆️), files on numbered buttons."""
    body, files, page, pages = await tickets.conversation(ctx, row["id"], admin_view=False, page=page)
    rule = "━━━━━━━━━━━━"
    lines = [f"<b>{ticket_line(ctx, row)}</b>", jdate.fmt(row["created_at"], ctx.tz), rule, body, rule]
    if pages > 1:
        lines.append(f"📄 صفحه‌ی {pages - page} از {pages}")
    buttons = [InlineKeyboardButton(text=f"{icon} {tickets.num(n)}", callback_data=f"tk:f:{rid}")
               for n, rid, icon in files[-8:]]
    rows = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    pg = []
    if page < pages - 1:
        pg.append(InlineKeyboardButton(text="⬆️ قدیمی‌تر", callback_data=f"tk:vp:{row['id']}:{page + 1}"))
    if page > 0:
        pg.append(InlineKeyboardButton(text="⬇️ جدیدتر", callback_data=f"tk:vp:{row['id']}:{page - 1}"))
    if pg:
        rows.append(pg)
    if row["status"] != "closed":
        rows.append([ctx.buttons.make("ticket_reply", f"tk:reply:{row['id']}"), close_btn(ctx, row["id"])])
    else:
        rows.append([ctx.buttons.make("ticket_new", f"tk:new:{row['kind']}")])
    rows.append([ctx.buttons.make("back", mine_list_cb(row["kind"], row["category"])), home_btn(ctx)])
    await show(event, join_fit(lines), kb(*rows), ticket=row["id"])


@router.callback_query(F.data.regexp(r"^tk:f:\d+$"))
async def cb_file(cb: CallbackQuery, ctx: AppContext) -> None:
    """Open one file of the user's own conversation under its screen."""
    r = await tickets.file_row(ctx, int(cb.data.split(":")[2]))
    row = await tickets.get(ctx, r["ticket_id"]) if r and r["sender"] != "note" else None
    if not row or row["user_id"] != cb.from_user.id:
        return await flash(cb.message, ctx.texts.get("ticket_gone")) if cb.message else None
    ok = await tickets.peek(cb.bot, ctx, r, cb.from_user.id, cb.message.message_id if cb.message else None, False)
    if not ok:
        await cb.answer("این فایل دیگر در دسترس نیست.", show_alert=True)


@router.callback_query(F.data.regexp(r"^tk:v:\d+$"))
async def cb_view(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    row = await tickets.get(ctx, int(cb.data.split(":")[2]))
    if not row or row["user_id"] != cb.from_user.id:
        return await show(cb, ctx.texts.get("ticket_gone"), kb([mine_btn(ctx)], [home_btn(ctx)]))
    await conversation_screen(cb, ctx, row)


@router.callback_query(F.data.regexp(r"^tk:vp:\d+:\d+$"))
async def cb_view_page(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, tid, page = cb.data.split(":")
    row = await tickets.get(ctx, int(tid))
    if not row or row["user_id"] != cb.from_user.id:
        return await show(cb, ctx.texts.get("ticket_gone"), kb([mine_btn(ctx)], [home_btn(ctx)]))
    await conversation_screen(cb, ctx, row, int(page))
