"""Admin side of conversations: ONE screen per conversation.

The screen is a single message, edited in place: a header (kind, category, user, status, how long it waits), the
conversation as a chat (newest page; ⬆️ / ⬇️ for older ones), its files on numbered buttons (a file opens under the
screen, one at a time) and the actions. While it is open, whatever the admin sends goes to the user - no "reply"
button, no prompt; a message starting with "!" is an internal note instead. The admin's typed message is removed and
the screen is drawn again at the bottom of the chat, so the chat holds this one screen only. An answer can be taken
back for a few minutes. Sending switches itself off after IDLE_SECONDS without activity (nothing goes to a user by
accident). When the user writes while an admin has the conversation open, that admin's screen is updated in place.

◀️ / ▶️ walk the list the conversation was opened from (the inbox by default). Back buttons return to the screen the
admin came from: the screen carries its origin chain (see origins.py) in its callback data.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Filter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import admin_html, esc, join_fit, plain
from ...core.perms import can
from ...services import payreq, tickets
from ...services.tickets import CAT_NAME, KIND_ICON, KIND_NAME, STATUS_NAMES, ago, num
from ...ui import ab, flash, kb, paged, send, show
from . import origins
from .inbox_ui import KIND_CODE, back_cb as inbox_back, inbox_cb, neighbours, parse_token
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-tickets"), "support")

IDLE_SECONDS = 15 * 60
_OLD_LIST = re.compile(r"^L([fbp])[bmtga]([oac])[hc]\d+$")
_KIND_OF = {"f": "feature", "b": "bug", "p": "pm"}


class Focus(StatesGroup):
    on = State()          # a conversation screen is open: what the admin sends goes to its user


# who has which conversation open right now: ctx.cleaner.watch[admin id] =
# (ticket id, origin, role, screen message id, last activity)


# ---- origins ------------------------------------------------------------------------------------------------
def back_of(origin: str, row) -> str:
    """Where the back button of a conversation screen leads."""
    first, rest = origins.split(origin)
    m = _OLD_LIST.match(first)
    if m:                                                    # a queue list of an older version
        return inbox_cb(m[2], KIND_CODE[_KIND_OF[m[1]]])
    if first[:1] == "u" and first[1:].isdecimal():
        return origins.fit(f"usr:{first[1:]}:tk", rest)
    if first[:1] == "p" and first[1:].isdecimal():
        return origins.fit(f"prq:v:{first[1:]}", rest or "c")
    if first == "q":
        return "adm:sr:last"
    return inbox_back(first) or "adm:in"


def list_of(origin: str) -> tuple[str, str] | None:
    """The inbox list ◀️ / ▶️ walk: the one the screen was opened from; from a card, the "waiting for us" list."""
    first, _ = origins.split(origin)
    p = parse_token(first)
    if p:
        return p[0], p[1]
    m = _OLD_LIST.match(first)
    if m:
        return m[2], KIND_CODE[_KIND_OF[m[1]]]
    return ("o", "a") if first in ("", "c") else None


def view_cb(tid: int, origin: str) -> str:
    return origins.fit(f"tka:v:{tid}", origin)


# ---- the screen -----------------------------------------------------------------------------------------------
async def render(ctx: AppContext, row, viewer: int, role: str | None, origin: str, page: int = 0):
    """(text, keyboard, sending is on) of a conversation screen."""
    tid = row["id"]
    u = await ctx.db.fetchone("SELECT first_name FROM users WHERE id=?", (row["user_id"],))
    name = esc(u["first_name"]) if u and u["first_name"] else "کاربر"
    body, files, page, pages = await tickets.conversation(ctx, tid, admin_view=True, page=page, user_name=name)
    live = row["status"] != "closed"
    cat = "" if row["kind"] == "pm" else f" · {CAT_NAME[row['category']]}"
    when = f" · {ago(row['updated_at'])}" if row["status"] == "open" else ""
    head = [f"{KIND_ICON[row['kind']]} <b>{KIND_NAME[row['kind']]} #{tid}</b>{cat}",
            f"👤 {await tickets.who(ctx, row['user_id'])}",
            f"{STATUS_NAMES[row['status']]}{when}" + (f" · {tickets.close_label(row)}" if row["status"] == "closed" else "")]
    if row["kind"] == "bug":
        head.append(f"🏷 مرحله: {tickets.STAGES.get(row['stage'], '—')}")
    dups = await tickets.duplicates(ctx, tid)
    if dups:
        head.append(f"🔁 {len(dups)} گزارش تکراری: " + "، ".join(f"#{d['id']}" for d in dups[:10]))
    rule = "━━━━━━━━━━━━"
    foot = []
    if pages > 1:
        foot.append(f"📄 صفحه‌ی {pages - page} از {pages}")
    if live:
        foot.append(f"✍️ <i>هرچه بفرستید برای {name} ارسال می‌شود؛ پیامی که با «!» شروع شود یادداشت داخلی است.</i>")
    text = join_fit(head + [rule, body, rule] + foot) if foot else join_fit(head + [rule, body])

    rows = []
    file_buttons = [ab(f"{icon} {num(n)}", origins.fit(f"tka:f:{rid}", origin)) for n, rid, icon in files]
    rows += [file_buttons[i:i + 4] for i in range(0, len(file_buttons), 4)]
    if pages > 1:
        pg = []
        if page < pages - 1:
            pg.append(ab("⬆️ قدیمی‌تر", origins.fit(f"tka:vp:{tid}:{page + 1}", origin)))
        if page > 0:
            pg.append(ab("⬇️ جدیدتر", origins.fit(f"tka:vp:{tid}:{page - 1}", origin)))
        rows.append(pg)
    if row["kind"] == "bug":
        rows.append([ab(f"🏷 مرحله: {tickets.STAGES.get(row['stage'], 'تعیین نشده')}", origins.fit(f"tka:sg:{tid}", origin))])
    own = await tickets.last_own_answer(ctx, tid, viewer)
    if own:
        rows.append([ab("🗑 پس گرفتن پاسخ آخر", origins.fit(f"tka:u:{own['id']}", origin))])
    if live:
        rows.append([ab("⚡️ پاسخ آماده", origins.fit(f"tka:q:{tid}", origin)),
                     ab("✅ بستن", origins.fit(f"tka:cl:{tid}", origin)), ab("⋯ بیشتر", origins.fit(f"tka:mo:{tid}", origin))])
    else:
        rows.append([ab("🔓 بازگشایی", origins.fit(f"tka:o:{tid}", origin)), ab("⋯ بیشتر", origins.fit(f"tka:mo:{tid}", origin))])
    lst = list_of(origin)
    if lst:
        prev_id, next_id = await neighbours(ctx, *lst, row)
        nav = []
        if prev_id:
            nav.append(ab("◀️ قبلی", view_cb(prev_id, origin)))
        nav.append(ab("🔙 صندوق", back_of(origin, row)))
        if next_id:
            nav.append(ab("بعدی ▶️", view_cb(next_id, origin)))
        rows.append(nav)
    else:
        rows.append([ab("🔙 بازگشت", back_of(origin, row)), ab("📥 صندوق", "adm:in")])
    return text, kb(*rows), live and can(role, "support")


async def open_screen(event, ctx: AppContext, state: FSMContext | None, tid: int, role: str | None,
                      origin: str = "c", page: int = 0) -> None:
    """Show a conversation screen and (while it is open) send what the admin types to its user."""
    row = await tickets.get(ctx, tid)
    if not row:
        return await show(event, "این گفتگو پیدا نشد.", kb([ab("🔙 بازگشت", back_of(origin, None))]))
    viewer = event.from_user.id
    pressed = event.message.message_id if isinstance(event, CallbackQuery) and event.message else None
    await tickets.retire_own_card(event.bot, ctx, tid, viewer, keep=pressed)   # opened: the card becomes the screen
    text, markup, sending = await render(ctx, row, viewer, role, origin, page)
    sent = await show(event, text, markup, ticket=tid)
    if state is not None:
        if sending:
            await state.set_state(Focus.on)
            await state.set_data({"tid": tid, "origin": origin, "at": time.time()})
        else:
            await state.clear()
    if sending and sent is not None:
        ctx.cleaner.watch[viewer] = (tid, origin, role, sent.message_id, time.time())
    else:
        ctx.cleaner.watch.pop(viewer, None)


# kept under this name for the screens that link here (payments)
async def detail(event, ctx: AppContext, tid: int, role: str | None = None, origin: str = "c",
                 state: FSMContext | None = None) -> None:
    await open_screen(event, ctx, state, tid, role, origin)


async def live_update(bot, ctx: AppContext, tid: int, admin_id: int) -> bool:
    """The user wrote: if this admin is looking at the conversation right now, redraw their screen in place."""
    w = ctx.cleaner.watch.get(admin_id)
    if not w or w[0] != tid or time.time() - w[4] > IDLE_SECONDS or ctx.cleaner.showing.get(admin_id) != tid:
        return False
    row = await tickets.get(ctx, tid)
    if not row:
        return False
    text, markup, _ = await render(ctx, row, admin_id, w[2], w[1])
    try:
        await bot.edit_message_text(text, chat_id=admin_id, message_id=w[3], reply_markup=markup)
    except TelegramAPIError:
        ctx.cleaner.watch.pop(admin_id, None)
        return False
    return True


tickets.LIVE = live_update


def _tid(data: str) -> int:
    return int(data.split(":")[2])


_ACTION = r"\d+(:\w+)?$"


@router.callback_query(F.data.regexp(r"^tka:(v|r|m|mf):" + _ACTION))
async def cb_view(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    """Open a conversation (older "reply" / "messages" / "files" buttons open it too)."""
    await open_screen(cb, ctx, state, _tid(cb.data), role, origins.of(cb.data))


@router.callback_query(F.data.regexp(r"^tka:(vp|mp):\d+:\d+(:\w+)?$"))
async def cb_page(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    parts = cb.data.split(":")
    page = int(parts[3]) if parts[1] == "vp" else 0
    await open_screen(cb, ctx, state, int(parts[2]), role, parts[4] if len(parts) > 4 else "c", page)


@router.callback_query(F.data.regexp(r"^tka:f:" + _ACTION))
async def cb_file(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    """Open one file of the conversation under its screen; the screen stays as it is."""
    r = await tickets.file_row(ctx, _tid(cb.data))
    if not r:
        return await cb.answer("این فایل پیدا نشد.", show_alert=True)
    ok = await tickets.peek(cb.bot, ctx, r, cb.from_user.id, cb.message.message_id if cb.message else None, True)
    await cb.answer(None if ok else "این فایل دیگر در دسترس نیست.", show_alert=not ok)
    w = ctx.cleaner.watch.get(cb.from_user.id)
    row = await tickets.get(ctx, r["ticket_id"])
    if row and row["status"] != "closed":                   # the button press paused sending: switch it back on
        await state.set_state(Focus.on)
        await state.set_data({"tid": row["id"], "origin": origins.of(cb.data), "at": time.time()})
        if w and w[0] == row["id"]:
            ctx.cleaner.watch[cb.from_user.id] = (*w[:4], time.time())


@router.callback_query(F.data.regexp(r"^tka:u:" + _ACTION))
async def cb_take_back(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    r = await tickets.file_row(ctx, _tid(cb.data))
    if not r or not await tickets.take_back(cb.bot, ctx, r["id"], cb.from_user.id):
        await cb.answer("دیگر نمی‌شود این پاسخ را پس گرفت.", show_alert=True)
        if r:
            await open_screen(cb, ctx, state, r["ticket_id"], role, origins.of(cb.data))
        return
    await cb.answer("🗑 پاسخ از چت کاربر پاک شد.")
    await open_screen(cb, ctx, state, r["ticket_id"], role, origins.of(cb.data))


@router.callback_query(F.data.regexp(r"^tka:mo:" + _ACTION))
async def cb_more(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    """The less used actions of a conversation: payment request, the user's profile, its payments."""
    tid, origin = _tid(cb.data), origins.of(cb.data)
    row = await tickets.get(ctx, tid)
    if not row:
        return await show(cb, "این گفتگو پیدا نشد.", kb([ab("🔙 بازگشت", back_of(origin, None))]))
    lines = [f"{KIND_ICON[row['kind']]} <b>{KIND_NAME[row['kind']]} #{tid}</b> — ⋯ بیشتر"]
    pays = await ctx.db.fetchall("SELECT * FROM pay_requests WHERE ticket_id=? ORDER BY id DESC LIMIT 5", (tid,))
    if pays:
        lines += ["", "<b>💳 درخواست‌های پرداخت این گفتگو:</b>"] + [
            f"• #{p['id']} — {p['amount']:g}$ — {payreq.STATUS_FA[p['status']]}" for p in pays]
    rows = []
    if row["status"] != "closed":
        rows.append([ab("💳 درخواست پرداخت", origins.fit(f"tka:p:{tid}", origin), "primary")])
    if can(role, "users"):
        rows.append([ab("👤 پروفایل کاربر", origins.fit(f"usr:{row['user_id']}", origins.chain(f"t{tid}", origin)))])
    if can(role, "settings"):
        rows.append([ab("📝 افزودن به دانش هوش مصنوعی", origins.fit(f"tka:fq:{tid}", origin))])
    rows.append([ab("🔙 بازگشت", view_cb(tid, origin))])
    await show(cb, "\n".join(lines), kb(*rows))


async def faq_of(ctx: AppContext, tid: int) -> tuple[str, str]:
    """A conversation as a Q/A for the AI: the user's first messages and the admins' answers (text only)."""
    msgs = await ctx.db.fetchall(
        "SELECT sender, COALESCE(NULLIF(body, ''), preview) AS t FROM ticket_msgs WHERE ticket_id=? "
        "AND sender IN ('user', 'admin') ORDER BY id", (tid,))
    question, answer = [], []
    for m in msgs:
        t = (m["t"] or "").strip()
        if not t:
            continue
        if m["sender"] == "user" and not answer:
            question.append(t)
        elif m["sender"] == "admin":
            answer.append(t)
    return "\n".join(question)[:1500], "\n\n".join(answer)[:3000]


@router.callback_query(F.data.regexp(r"^tka:(fq|fqok):" + _ACTION))
async def cb_faq(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    """📝 Turn an answered conversation into an AI note (FAQ): similar questions in groups get this answer."""
    from ...ai import docs
    if not can(role, "settings"):
        return await cb.answer("⛔️ دسترسی ندارید.", show_alert=True)
    tid, origin = _tid(cb.data), origins.of(cb.data)
    question, answer = await faq_of(ctx, tid)
    back = origins.fit(f"tka:mo:{tid}", origin)
    if not question or not answer:
        return await cb.answer("⚠️ این گفتگو هنوز سؤال متنی و جواب متنی از طرف ادمین ندارد.", show_alert=True)
    if cb.data.startswith("tka:fq:"):
        lines = [
            "📝 <b>افزودن به دانش هوش مصنوعی</b>",
            "این سؤال و جواب به یادداشت‌های هوش مصنوعی اضافه می‌شود تا سؤال‌های مشابه در گروه‌ها با همین جواب پاسخ "
            "داده شوند (بعداً از 🧠 ← 📝 یادداشت‌ها قابل ویرایش است). اطلاعات شخصی کاربر را قبلاً حذف کنید.",
            "",
            f"❓ <b>سؤال:</b>\n{esc(question[:700])}",
            "",
            f"✅ <b>جواب:</b>\n{esc(answer[:1500])}",
        ]
        return await show(cb, join_fit(lines, 4000),
                          kb([ab("✅ ثبت شود", origins.fit(f"tka:fqok:{tid}", origin)), ab("↩️ نه", back)]))
    nid = await docs.add_note(ctx, source="", question=question, answer=answer, origin=f"ticket:{tid}",
                              created_by=cb.from_user.id)
    await ctx.audit(cb.from_user.id, "ai_note", f"add #{nid} ticket:{tid}")
    await cb.answer("✅ به یادداشت‌های هوش مصنوعی اضافه شد.", show_alert=True)
    await show(cb, "✅ به یادداشت‌های هوش مصنوعی اضافه شد.", kb([ab("🔙 بازگشت", view_cb(tid, origin))]))


# ---- sending ----------------------------------------------------------------------------------------------------
async def deliver(msg: Message, ctx: AppContext, tid: int) -> bool:
    """Send what the admin typed to the conversation's user (or store it as a note). False if nothing was sent."""
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        await flash(msg, "این گفتگو بسته شده است.")
        return False
    if not tickets.content_type(msg):
        await flash(msg, "⚠️ این نوع پیام قابل ارسال نیست.")
        return False
    if msg.text and msg.text.startswith("!"):
        note = msg.text[1:].strip()
        if not note:
            return False
        html = msg.html_text
        html = html[1:].strip() if html.startswith("!") else esc(note)        # formatting / premium emoji kept
        await tickets.add_msg(ctx, tid, "note", msg.chat.id, msg.message_id, note[:200], admin_id=msg.from_user.id,
                              html=html)
        return True
    if not await tickets.admin_reply(msg.bot, ctx, tid, msg):
        await flash(msg, "❌ ارسال نشد؛ کاربر ربات را بلاک کرده یا در دسترس نیست.")
        return False
    return True


# (registered first: a reply to a card answers THAT conversation, even while another one is open)
class RepliesToCard(Filter):
    """A Telegram reply to one of this admin's conversation cards (or a file above it): {'reply_tid': id}."""

    async def __call__(self, msg: Message, ctx: AppContext) -> bool | dict:
        r = msg.reply_to_message
        if r is None:
            return False
        tid = await ctx.db.scalar("SELECT ticket_id FROM tracked WHERE chat_id=? AND message_id=? AND kind='card' "
                                  "AND ticket_id IS NOT NULL", (msg.chat.id, r.message_id))
        if tid is None:
            tid = await ctx.db.scalar("SELECT ticket_id FROM ticket_notifs WHERE admin_id=? AND message_id=?",
                                      (msg.chat.id, r.message_id))
        return {"reply_tid": tid} if tid else False


@router.message(RepliesToCard())
async def reply_to_card(msg: Message, ctx: AppContext, role: str | None, state: FSMContext, reply_tid: int) -> None:
    """Answering a card with a Telegram reply: sent at once, then the conversation opens (for what comes next)."""
    if await deliver(msg, ctx, reply_tid):
        await flash(msg, f"✅ برای کاربر ارسال شد (#{reply_tid}).", seconds=8)
    await open_screen(msg, ctx, state, reply_tid, role, "c")


@router.message(Focus.on)
async def in_focus(msg: Message, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    d = await state.get_data()
    tid, origin = d.get("tid"), d.get("origin", "c")
    if not tid:
        return await state.clear()
    if time.time() - d.get("at", 0) > IDLE_SECONDS:      # left open too long: don't send, keep what was typed
        await state.clear()
        ctx.cleaner.watch.pop(msg.from_user.id, None)
        await ctx.cleaner.hold(msg.chat.id, msg.message_id, 3600)
        await send(msg.bot, msg.chat.id, f"⏱ ارسال نشد: صفحه‌ی گفتگوی #{tid} بیش از ۱۵ دقیقه بی‌استفاده باز بود.\n"
                   "برای ارسال، گفتگو را دوباره باز کنید و پیام را بفرستید.",
                   kb([ab("💬 باز کردن", view_cb(tid, origin))]), kind="notice", ttl=3600)
        return
    await deliver(msg, ctx, tid)
    await open_screen(msg, ctx, state, tid, role, origin)


# ---- ready answers --------------------------------------------------------------------------------------------
@router.callback_query(F.data.regexp(r"^tka:q:" + _ACTION))
async def cb_ready(cb: CallbackQuery, ctx: AppContext) -> None:
    """The ready answers: one tap sends one (it can be taken back for a few minutes, like any answer)."""
    tid, origin = _tid(cb.data), origins.of(cb.data)
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        return await cb.answer("این گفتگو بسته شده است.", show_alert=True)
    items = await tickets.canned_list(ctx)
    lines = [f"⚡️ <b>پاسخ آماده برای {KIND_NAME[row['kind']]} #{tid}</b>",
             "با زدن هرکدام، همان لحظه برای کاربر ارسال می‌شود (تا ۵ دقیقه قابل پس گرفتن است)."]
    for c in items:
        preview = esc(plain(c["body"]).replace("\n", " ")[:90])
        lines.append(f"\n<b>{esc(c['title'])}</b>\n<i>{preview}</i>")
    if not items:
        lines.append("\n<i>هنوز پاسخ آماده‌ای ثبت نشده.</i>")
    rows = [[ab(c["title"], origins.fit(f"tka:qs:{tid}:{c['id']}", origin))] for c in items]
    rows = paged(rows, cb.data)
    rows.append([ab("✏️ ویرایش پاسخ‌های آماده", "adm:cn")])
    rows.append([ab("🔙 بازگشت", view_cb(tid, origin))])
    await show(cb, join_fit(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^tka:qs:\d+:\d+(:\w+)?$"))
async def cb_ready_send(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    parts = cb.data.split(":")
    tid, cid, origin = int(parts[2]), int(parts[3]), parts[4] if len(parts) > 4 else "c"
    row = await tickets.get(ctx, tid)
    html = await tickets.canned_text(ctx, cid, tid)
    if not row or row["status"] == "closed":
        await cb.answer("این گفتگو بسته شده است.", show_alert=True)
    elif html is None:
        await cb.answer("این پاسخ آماده دیگر وجود ندارد.", show_alert=True)
    elif await tickets.admin_text(cb.bot, ctx, tid, html, cb.from_user.id):
        await cb.answer("✅ برای کاربر ارسال شد.")
    else:
        await cb.answer("❌ ارسال نشد؛ کاربر ربات را بلاک کرده یا در دسترس نیست.", show_alert=True)
    await open_screen(cb, ctx, state, tid, role, origin)


# ---- bug stages ---------------------------------------------------------------------------------------------------
_STAGE_CODE = {"c": "confirmed", "f": "fixing", "x": "fixed", "n": None}


@router.callback_query(F.data.regexp(r"^tka:sg:" + _ACTION))
async def cb_stage_menu(cb: CallbackQuery, ctx: AppContext) -> None:
    tid, origin = _tid(cb.data), origins.of(cb.data)
    row = await tickets.get(ctx, tid)
    if not row or row["kind"] != "bug":
        return await cb.answer("این گفتگو گزارش باگ نیست.", show_alert=True)
    dups = await tickets.duplicates(ctx, tid)
    text = (f"🏷 <b>مرحله‌ی گزارش باگ #{tid}</b>\n"
            "با هر تغییر، به کاربر خبر داده می‌شود."
            + (f"\nبا «✅ رفع شد» به {len(dups)} نفری که همین باگ را گزارش کرده بودند هم خبر داده می‌شود." if dups else "")
            + "\n<i>باگ «تایید شد» یا «در حال رفع» خودکار بسته نمی‌شود.</i>")
    rows = [[ab(("• " if row["stage"] == stage else "") + label, origins.fit(f"tka:ss:{tid}:{code}", origin))]
            for code, stage in _STAGE_CODE.items() if stage for label in [tickets.STAGES[stage]]]
    if row["stage"]:
        rows.append([ab("➖ بدون مرحله", origins.fit(f"tka:ss:{tid}:n", origin))])
    rows.append([ab("🔙 بازگشت", view_cb(tid, origin))])
    await show(cb, text, kb(*rows))


@router.callback_query(F.data.regexp(r"^tka:ss:\d+:[cfxn](:\w+)?$"))
async def cb_stage_set(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    parts = cb.data.split(":")
    tid, stage, origin = int(parts[2]), _STAGE_CODE[parts[3]], parts[4] if len(parts) > 4 else "c"
    told = await tickets.set_stage(cb.bot, ctx, tid, stage, cb.from_user.id)
    if told < 0:
        await cb.answer("تغییری نکرد.")
    elif stage is None:
        await cb.answer("مرحله برداشته شد.")
    else:
        await cb.answer("✅ به کاربر خبر داده شد." + (f" (و {told} گزارش تکراری)" if told else ""))
    await open_screen(cb, ctx, state, tid, role, origin)


# ---- closing ----------------------------------------------------------------------------------------------------
@router.callback_query(F.data.regexp(r"^tka:cl:" + _ACTION))
async def cb_close_menu(cb: CallbackQuery, ctx: AppContext) -> None:
    """How to close: with a ready reason (one tap), solved, a duplicate of another conversation, or rejected."""
    tid, origin = _tid(cb.data), origins.of(cb.data)
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        return await cb.answer("این گفتگو قبلاً بسته شده است.", show_alert=True)
    text = (f"✅ <b>بستن {KIND_NAME[row['kind']]} #{tid}</b> — چطور بسته شود؟\n\n"
            "<b>دلیل‌های آماده</b> (دکمه‌های بالا) با یک لمس می‌بندند و همان متن برای کاربر می‌رود.\n"
            "✅ <b>حل شد</b> — به کاربر خبر داده می‌شود که حل و بسته شد (با «✍️» یک توضیح کوتاه هم می‌رود).\n"
            "🔁 <b>تکراری</b> — به کاربر گفته می‌شود در کدام مورد پیگیری می‌شود.\n"
            "🚫 <b>رد</b> — با دلیلی که می‌نویسید.")
    rows = [[ab(c["title"], origins.fit(f"tka:cr:{tid}:{c['id']}", origin))] for c in await tickets.close_reasons(ctx)]
    rows = paged(rows, cb.data)
    rows += [[ab("✅ حل شد", origins.fit(f"tka:c:{tid}", origin)),
              ab("✍️ حل شد + توضیح", origins.fit(f"tka:cn:{tid}", origin))],
             [ab("🔁 تکراری از …", origins.fit(f"tka:d:{tid}", origin)),
              ab("🚫 رد با دلیل دیگر", origins.fit(f"tka:x:{tid}", origin))],
             [ab("✏️ ویرایش دلیل‌های آماده", "adm:cr")],
             [ab("🔙 بازگشت", view_cb(tid, origin))]]
    await show(cb, text, kb(*rows))


@router.callback_query(F.data.regexp(r"^tka:cr:\d+:\d+(:\w+)?$"))
async def cb_close_ready(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    parts = cb.data.split(":")
    tid, rid, origin = int(parts[2]), int(parts[3]), parts[4] if len(parts) > 4 else "c"
    done = await tickets.close_with_reason(cb.bot, ctx, tid, rid, cb.from_user.id)
    if done is None:
        await cb.answer("این دلیل آماده دیگر وجود ندارد.", show_alert=True)
    elif done:
        await cb.answer("✅ بسته شد و به کاربر خبر داده شد.")
    else:
        await cb.answer("این گفتگو قبلاً بسته شده است.", show_alert=True)
    await open_screen(cb, ctx, state, tid, role, origin)


@router.callback_query(F.data.regexp(r"^tka:cn:" + _ACTION))
async def cb_close_note(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    tid, origin = _tid(cb.data), origins.of(cb.data)
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        return await cb.answer("این گفتگو قبلاً بسته شده است.", show_alert=True)
    await ask(cb, state, "tk_close_note", f"✍️ توضیح کوتاهی که همراه «حل شد» برای کاربر برود را بفرستید (#{tid}).\n"
              "<i>قالب‌بندی و ایموجی پریمیوم حفظ می‌شود.</i>", view_cb(tid, origin), tid=tid, origin=origin)


@on_input("tk_close_note")
async def in_close_note(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    note = admin_html(msg, 500) if (msg.text or "").strip() not in ("", ".") else None
    if not await tickets.close(msg.bot, ctx, d["tid"], msg.from_user.id, note=note):
        await flash(msg, "این گفتگو قبلاً بسته شده است.")
    await open_screen(msg, ctx, state, d["tid"], await ctx.role_of(msg.from_user.id), d.get("origin", "c"))


def remind_at(ctx: AppContext, when: str, now: float | None = None) -> int:
    """The time of a "later" choice: minutes from now, or `am` = the next 9:00 in the bot's time zone."""
    now = time.time() if now is None else now
    if when != "am":
        return int(now) + int(when) * 60
    local = datetime.fromtimestamp(now, ctx.tz)
    nine = local.replace(hour=9, minute=0, second=0, microsecond=0)
    if nine <= local:
        nine += timedelta(days=1)
    return int(nine.timestamp())


def hhmm(ctx: AppContext, ts: int) -> str:
    return datetime.fromtimestamp(ts, ctx.tz).strftime("%H:%M")


def later_markup(ctx: AppContext, tid: int):
    am = remind_at(ctx, "am")
    day = "فردا" if datetime.fromtimestamp(am, ctx.tz).date() != datetime.now(ctx.tz).date() else "امروز"
    return kb([ab("⏰ ۱ ساعت دیگر", f"tka:lt:{tid}:60"), ab("⏰ ۳ ساعت دیگر", f"tka:lt:{tid}:180")],
              [ab(f"🌅 {day} ساعت ۹", f"tka:lt:{tid}:am")],
              [ab("📥 فقط در صندوق (بدون یادآوری)", f"tka:lt:{tid}:0")],
              [ab("↩️ برگرد", f"tka:lb:{tid}")])


@router.callback_query(F.data.regexp(r"^tka:lt:\d+$"))
async def cb_later(cb: CallbackQuery, ctx: AppContext) -> None:
    """⏰ Later: the card's buttons turn into "when should I remind you?"."""
    tid = _tid(cb.data)
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        await tickets.retire_own_card(cb.bot, ctx, tid, cb.from_user.id)
        return await cb.answer("این گفتگو قبلاً بسته شده است.")
    try:
        await cb.message.edit_reply_markup(reply_markup=later_markup(ctx, tid))
        await cb.answer("⏰ کِی یادآوری کنم؟")
    except (TelegramAPIError, AttributeError):  # the card can't be edited: just put it off
        await tickets.retire_own_card(cb.bot, ctx, tid, cb.from_user.id)
        await cb.answer("⏰ در صندوق منتظر می‌ماند.")


@router.callback_query(F.data.regexp(r"^tka:lb:\d+$"))
async def cb_later_back(cb: CallbackQuery, ctx: AppContext) -> None:
    row = await tickets.get(ctx, _tid(cb.data))
    if row:
        try:
            await cb.message.edit_reply_markup(reply_markup=tickets.admin_markup(row))
        except (TelegramAPIError, AttributeError):
            pass
    await cb.answer()


@router.callback_query(F.data.regexp(r"^tka:lt:\d+:(60|180|am|0)$"))
async def cb_later_pick(cb: CallbackQuery, ctx: AppContext) -> None:
    """The card leaves the chat; the conversation waits in the inbox, and comes back as a card at the chosen time
    (unless it is answered, closed or the user writes again first)."""
    tid, when = _tid(cb.data), cb.data.split(":")[3]
    await tickets.retire_own_card(cb.bot, ctx, tid, cb.from_user.id)
    if when == "0":
        return await cb.answer("📥 در صندوق منتظر می‌ماند.")
    due = remind_at(ctx, when)
    await tickets.snooze(ctx, tid, cb.from_user.id, due)
    await cb.answer(f"⏰ ساعت {hhmm(ctx, due)} دوباره یادآوری می‌کنم.")


@router.callback_query(F.data.regexp(r"^tka:d:" + _ACTION))
async def cb_duplicate(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    tid, origin = _tid(cb.data), origins.of(cb.data)
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        return await cb.answer("این گفتگو قبلاً بسته شده است.", show_alert=True)
    await ask(cb, state, "tk_dup", f"🔁 شماره‌ی موردی را که #{tid} تکراریِ آن است بفرستید (مثلاً <code>12</code>).",
              view_cb(tid, origin), tid=tid, origin=origin)


@on_input("tk_dup")
async def in_duplicate(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    tid, origin = d["tid"], d.get("origin", "c")
    raw = (msg.text or "").strip().lstrip("#")
    target = await tickets.get(ctx, int(raw)) if raw.isdecimal() and len(raw) <= 18 else None
    if not target or target["id"] == tid:
        await flash(msg, "⚠️ این شماره پیدا نشد؛ شماره‌ی یک گفتگوی دیگر را بفرستید.")
        return await ask(msg, state, "tk_dup", f"🔁 شماره‌ی موردی را که #{tid} تکراریِ آن است بفرستید.",
                         view_cb(tid, origin), tid=tid, origin=origin)
    if not await tickets.close(msg.bot, ctx, tid, msg.from_user.id, dup_of=target["id"]):
        await flash(msg, "این گفتگو قبلاً بسته شده است.")
    await open_screen(msg, ctx, state, tid, await ctx.role_of(msg.from_user.id), origin)



@router.callback_query(F.data.regexp(r"^tka:c:" + _ACTION))
async def cb_close(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    tid = _tid(cb.data)
    if not await tickets.close(cb.bot, ctx, tid, cb.from_user.id):
        await cb.answer("این گفتگو قبلاً بسته شده است.", show_alert=True)
    await open_screen(cb, ctx, state, tid, role, origins.of(cb.data))


@router.callback_query(F.data.regexp(r"^tka:x:" + _ACTION))
async def cb_reject(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    tid, origin = _tid(cb.data), origins.of(cb.data)
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        return await cb.answer("این گفتگو قبلاً بسته شده است.", show_alert=True)
    await ask(cb, state, "tk_reject", f"🚫 دلیل رد #{tid} را بنویسید (برای کاربر ارسال می‌شود).\n"
              "برای دلیل پیش‌فرض یک نقطه «.» بفرستید.", view_cb(tid, origin), tid=tid, origin=origin)


@on_input("tk_reject")
async def in_reject(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    typed = (msg.text or "").strip()
    reason = "درخواست شما قابل پیگیری نیست." if typed in ("", ".") else admin_html(msg)
    if not await tickets.close(msg.bot, ctx, d["tid"], msg.from_user.id, reason=reason, reject=True):
        await flash(msg, "این گفتگو قبلاً بسته شده است.")
    await open_screen(msg, ctx, state, d["tid"], await ctx.role_of(msg.from_user.id), d.get("origin", "c"))


@router.callback_query(F.data.regexp(r"^tka:o:" + _ACTION))
async def cb_reopen(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    tid = _tid(cb.data)
    if await tickets.reopen(ctx, tid):
        await ctx.audit(cb.from_user.id, "ticket_reopen", f"#{tid}")
    await open_screen(cb, ctx, state, tid, role, origins.of(cb.data))
