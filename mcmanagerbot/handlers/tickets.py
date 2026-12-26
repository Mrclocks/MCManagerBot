"""User side of conversations: feature requests, bug reports and personal messages.

Flow: main menu -> section (its description + the category picker) -> category -> write the message.
A personal message has no categories: main menu -> write the message (or continue the open conversation).
Every step's back button returns to the step before it.

After the first message the conversation's screen is shown: a chat-like transcript; whatever the user sends while it
is open goes into the conversation (their typed message is tidied away, the screen is drawn again). Answers arrive
as ONE notification per conversation (see services/tickets.notify_user) with "👁 show" / "⏰ later"; "📨 my messages"
lists every conversation, unread answers first, and its menu button counts them."""
from __future__ import annotations

import asyncio
import time

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message

from .. import menu
from ..context import AppContext
from ..core.htmlutil import join_fit
from ..core.ticket_defaults import CATEGORIES, PM_CATEGORY, has_categories
from ..services import payreq, tickets
from ..services.tickets import category_html, category_label, t
from ..ui import flash, kb, send, show

router = Router(name="tickets")
_USER_LOCKS: dict[int, asyncio.Lock] = {}


def _user_lock(uid: int) -> asyncio.Lock:
    if len(_USER_LOCKS) > 5000:
        for k in [k for k, lk in _USER_LOCKS.items() if not lk.locked()]:
            _USER_LOCKS.pop(k, None)
    return _USER_LOCKS.setdefault(uid, asyncio.Lock())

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
                              kb(nav, [close_btn(ctx, row["id"])]))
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


async def own_ticket(cb: CallbackQuery, ctx: AppContext, open_only: bool = True):
    row = await tickets.get(ctx, int(cb.data.split(":")[2]))
    if not row or row["user_id"] != cb.from_user.id or (open_only and row["status"] == "closed"):
        await show(cb, ctx.texts.get("ticket_gone"), kb([mine_btn(ctx)], [home_btn(ctx)]))
        return None
    return row


@router.callback_query(F.data.regexp(r"^tk:close:\d+$"))
async def cb_close_ask(cb: CallbackQuery, ctx: AppContext) -> None:
    """🔒 asks first: the button sits next to the ones pressed all the time, a slip must not end the conversation."""
    row = await own_ticket(cb, ctx)
    if not row:
        return
    await show(cb, ctx.texts.get("ticket_close_ask", ticket_id=row["id"]),
               kb([ctx.buttons.make("ticket_close_yes", f"tk:closeok:{row['id']}"),
                   ctx.buttons.make("ticket_close_no", f"tk:v:{row['id']}")]))


@router.callback_query(F.data.regexp(r"^tk:closeok:\d+$"))
async def cb_close(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    row = await own_ticket(cb, ctx)
    if not row:
        return
    await state.clear()
    await tickets.close(cb.bot, ctx, row["id"], cb.from_user.id, by_user=True)
    await show(cb, ctx.texts.get("ticket_user_closed", ticket_id=row["id"]),
               tickets.after_close_markup(ctx, row["kind"], row["id"]))


@router.callback_query(F.data.regexp(r"^tk:later:\d+$"))
async def cb_later(cb: CallbackQuery, ctx: AppContext) -> None:
    """⏰ Later: the notification leaves the chat; the answer waits in "my messages" (counted on its button)."""
    row = await tickets.get(ctx, int(cb.data.split(":")[2]))
    if row and row["user_id"] == cb.from_user.id:
        await tickets.drop_user_notif(cb.bot, ctx, row)
    if cb.message and (not row or row["user_notif"] != cb.message.message_id):
        await ctx.cleaner.remove(cb.bot, cb.from_user.id, [cb.message.message_id])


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
    if await tickets.rate_limited(ctx, uid):          # closing and starting again can't flood the admins' chats
        return None, "ticket_rate"
    return await tickets.create(ctx, uid, kind, cat, tickets.preview_of(msg)), None


@router.message(Conversation.wait)
async def got_message(msg: Message, ctx: AppContext, state: FSMContext, role: str | None) -> None:
    """A message typed in a conversation (or to start one): stored, brought to the admins, and the conversation screen
    is drawn again at the bottom of the chat (the typed message itself is tidied away)."""
    async with _user_lock(msg.from_user.id):     # serialize album/burst messages so one album never opens multiple tickets
        d = await state.get_data()
        if not tickets.valid(d.get("kind", ""), d.get("cat")):
            await state.clear()
            return await show(msg, ctx.texts.get("unknown"), await menu.user_menu(ctx, None, role, msg.from_user.id))
        if not tickets.content_type(msg):
            return await flash(msg, ctx.texts.get("ticket_bad"))
        kind = d["kind"]
        if not await menu.is_enabled(ctx, kind):
            await state.clear()
            return await show(msg, t(ctx, kind, "off"), kb([home_btn(ctx)]))
        if d.get("tid"):                         # the conversation on the screen was closed meanwhile: don't start
            old = await tickets.get(ctx, d["tid"])   # a new one silently - say so (and keep what was typed for a while)
            if old and old["user_id"] == msg.from_user.id and old["status"] == "closed":
                await state.clear()
                await ctx.cleaner.hold(msg.chat.id, msg.message_id, 600)
                return await show(msg, ctx.texts.get("ticket_gone"), tickets.after_close_markup(ctx, kind, old["id"]))
        tid, problem = await target_ticket(msg, ctx, d)
        if problem == "ticket_wait":
            await ctx.cleaner.hold(msg.chat.id, msg.message_id, 600)     # not sent: keep what was typed for a while
            return await flash(msg, ctx.texts.get("ticket_wait"))
        if problem == "ticket_rate":
            await state.clear()
            await ctx.cleaner.hold(msg.chat.id, msg.message_id, 600)     # not sent: keep what was typed for a while
            return await show(msg, ctx.texts.get("ticket_rate", count=ctx.settings.get("ticket_new_per_hour")),
                              kb([mine_btn(ctx)], [home_btn(ctx)]))
        if problem == "too_many":
            await state.clear()
            n = ctx.settings.get("ticket_max_open")
            return await show(msg, t(ctx, kind, "too_many", count=n), kb([mine_btn(ctx)], [home_btn(ctx)]))
        new = d.get("tid") != tid and not await ctx.db.scalar("SELECT 1 FROM ticket_msgs WHERE ticket_id=?", (tid,))
        # persist tid immediately before notifying admins so follow-up album items join the same ticket
        if d.get("tid") != tid:
            await state.update_data(tid=tid)
        await tickets.user_message(msg.bot, ctx, tid, msg)
        row = await tickets.get(ctx, tid)
        banner = t(ctx, kind, "sent", ticket_id=tid, category=category_html(ctx, d["cat"])) if new else None
        await conversation_screen(msg, ctx, row, banner=banner, state=state)


@router.edited_message()
async def on_edit(msg: Message, ctx: AppContext) -> None:
    """A message of a conversation was edited in the chat with the bot (by the user, or an admin's answer)."""
    await tickets.message_edited(msg.bot, ctx, msg)


# ---- "my messages": every conversation in one list (unread answers first) -> its screen ---------------------------
PAGE = 8
USER_IDLE = 900                   # an open screen is redrawn (instead of a notification) this long after the last activity
DOT = {"open": "🕓", "answered": "💬", "closed": "⚪️"}


def ticket_line(ctx: AppContext, row) -> str:
    cat = f" · {category_html(ctx, row['category'])}" if has_categories(row["kind"]) else ""
    return f"{tickets.KIND_ICON[row['kind']]} {tickets.KIND_NAME[row['kind']]} #{row['id']}{cat}"


def status_line(row) -> str:
    return tickets.close_label(row) if row["status"] == "closed" else tickets.USER_STATUS[row["status"]]


async def my_tickets(event, ctx: AppContext, state: FSMContext, page: int = 0) -> None:
    await state.clear()
    uid = event.from_user.id
    total = await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE user_id=?", (uid,), 0)
    if not total:
        return await show(event, ctx.texts.get("my_tickets_empty"), kb([home_btn(ctx)]))
    pages = -(-total // PAGE)
    page = max(0, min(page, pages - 1))
    rows = await ctx.db.fetchall(
        "SELECT t.*, (SELECT COUNT(*) FROM ticket_msgs m WHERE m.ticket_id=t.id AND m.sender='admin' "
        "AND m.id>t.user_seen) AS unread, (SELECT COUNT(*) FROM pay_requests p WHERE p.ticket_id=t.id "
        "AND p.status IN ('awaiting_payment','awaiting_receipt','rejected')) AS to_pay FROM tickets t WHERE t.user_id=? "
        "ORDER BY (unread>0) DESC, (t.status='closed') ASC, t.updated_at DESC, t.id DESC LIMIT ? OFFSET ?",
        (uid, PAGE, page * PAGE))
    buttons = []
    for r in rows:
        mark = f"🔔 {r['unread']}" if r["unread"] else "💳" if r["to_pay"] else DOT[r["status"]]
        cat = f" · {category_label(ctx, r['category'])}" if has_categories(r["kind"]) else ""
        buttons.append([InlineKeyboardButton(text=f"{mark} {tickets.KIND_ICON[r['kind']]} #{r['id']}{cat} · "
                                                  f"{(r['subject'] or '—')[:22]}",
                                             callback_data=f"tk:v:{r['id']}", style="primary" if r["unread"] else None)])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"tk:mp:{page - 1}"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"tk:mp:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([home_btn(ctx)])
    await show(event, ctx.texts.get("my_tickets_title"), kb(*buttons))


@router.callback_query(F.data == "tk:mine")
async def cb_mine(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await my_tickets(cb, ctx, state)


@router.callback_query(F.data.regexp(r"^tk:mp:\d+$"))
async def cb_mine_page(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await my_tickets(cb, ctx, state, int(cb.data.split(":")[2]))


@router.callback_query(F.data.regexp(r"^tk:(mk|ml):"))
async def cb_mine_old(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    """A "my messages" button of an older version (section / category levels): the one list."""
    await my_tickets(cb, ctx, state)


async def render(ctx: AppContext, row, page: int = 0, seen: int | None = None, banner: str | None = None):
    """(text, keyboard) of a user's conversation screen."""
    body, files, page, pages = await tickets.conversation(ctx, row["id"], admin_view=False, page=page, seen=seen)
    rule = "━━━━━━━━━━━━"
    lines = [banner, ""] if banner else []
    lines += [f"<b>{ticket_line(ctx, row)}</b>", status_line(row), rule, body, rule]
    if pages > 1:
        lines.append(f"📄 صفحه‌ی {pages - page} از {pages}")
    if row["status"] != "closed":
        lines.append(ctx.texts.get("ticket_type_hint"))
    buttons = [InlineKeyboardButton(text=f"{icon} {tickets.num(n)}", callback_data=f"tk:f:{rid}")
               for n, rid, icon in files]
    rows = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    pg = []
    if page < pages - 1:
        pg.append(InlineKeyboardButton(text="⬆️ قدیمی‌تر", callback_data=f"tk:vp:{row['id']}:{page + 1}"))
    if page > 0:
        pg.append(InlineKeyboardButton(text="⬇️ جدیدتر", callback_data=f"tk:vp:{row['id']}:{page - 1}"))
    if pg:
        rows.append(pg)
    marks = ",".join("?" * len(payreq.TO_PAY))         # a request still to be paid: its "pay" button is always here
    for r in await ctx.db.fetchall(f"SELECT * FROM pay_requests WHERE ticket_id=? AND status IN ({marks}) ORDER BY id",
                                   (row["id"], *payreq.TO_PAY)):
        rows.append([payreq.pay_button(ctx, r)])
    if row["status"] == "closed":
        rows.append([ctx.buttons.make("ticket_new", f"tk:new:{row['kind']}")])
    rows.append([mine_btn(ctx), home_btn(ctx)])
    if row["status"] != "closed":                 # last, away from the buttons pressed all the time
        rows.append([close_btn(ctx, row["id"])])
    return join_fit([x for x in lines if x is not None]), kb(*rows)


async def conversation_screen(event, ctx: AppContext, row, page: int = 0, banner: str | None = None,
                              state: FSMContext | None = None) -> None:
    """One of the user's own conversations. Opening it reads its answers (the notification goes, or becomes this
    screen); while it is open, whatever the user sends goes into it."""
    uid = event.from_user.id
    seen = row["user_seen"]
    await tickets.mark_seen(ctx, row["id"])
    pressed = event.message.message_id if isinstance(event, CallbackQuery) and event.message else None
    await tickets.drop_user_notif(event.bot, ctx, row, keep=pressed)
    text, markup = await render(ctx, row, page, seen, banner)
    sent = await show(event, text, markup, ticket=row["id"])
    if row["status"] != "closed" and state is not None:
        await state.set_state(Conversation.wait)
        await state.set_data({"kind": row["kind"], "cat": row["category"], "tid": row["id"]})
        if sent is not None:
            ctx.cleaner.user_watch[uid] = (row["id"], sent.message_id, time.time())
    else:
        if state is not None:
            await state.clear()
        ctx.cleaner.user_watch.pop(uid, None)


async def user_live(bot, ctx: AppContext, tid: int, uid: int) -> bool:
    """An answer came (or the conversation changed) while the user has it open: the screen is drawn again as a NEW
    message at the bottom (so Telegram notifies them) and the old one goes - still one message, no notification."""
    w = ctx.cleaner.user_watch.get(uid)
    if not w or w[0] != tid or time.time() - w[2] > USER_IDLE or ctx.cleaner.showing.get(uid) != tid:
        return False
    row = await tickets.get(ctx, tid)
    if not row:
        return False
    text, markup = await render(ctx, row, 0, row["user_seen"])
    sent = await send(bot, uid, text, markup, kind="screen", ticket_id=tid)
    if sent is None:
        ctx.cleaner.user_watch.pop(uid, None)
        return False
    ctx.cleaner.user_watch[uid] = (tid, sent.message_id, w[2])
    await tickets.mark_seen(ctx, tid)
    await tickets.drop_user_notif(bot, ctx, row)
    return True


tickets.USER_LIVE = user_live


@router.callback_query(F.data.regexp(r"^tk:(v|reply):\d+$"))
async def cb_view(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    """Open a conversation (an older "reply" button opens it too: typing on the screen answers)."""
    row = await own_ticket(cb, ctx, open_only=False)
    if row:
        await conversation_screen(cb, ctx, row, state=state)


@router.callback_query(F.data.regexp(r"^tk:vp:\d+:\d+$"))
async def cb_view_page(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, tid, page = cb.data.split(":")
    cb_row = await tickets.get(ctx, int(tid))
    if not cb_row or cb_row["user_id"] != cb.from_user.id:
        return await show(cb, ctx.texts.get("ticket_gone"), kb([mine_btn(ctx)], [home_btn(ctx)]))
    await conversation_screen(cb, ctx, cb_row, int(page), state=state)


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
