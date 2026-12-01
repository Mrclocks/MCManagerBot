"""Admin side of conversations: queues per kind (feature / bug / pm) and category, details, replies, closing.

Back buttons return to the screen the admin came from: the detail screen carries its origin chain (see origins.py)
in its callback data. A queue list remembers whether it was opened from the panel (h) or the 📨 category (c).
"""
from __future__ import annotations

import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc, join_fit
from ...core.perms import can
from ...core.ticket_defaults import CATEGORIES, PM_CATEGORY, has_categories
from ...services import payreq, tickets
from ...services.counters import badge
from ...services.tickets import CAT_NAME, KIND_ICON, KIND_NAME, STATUS_NAMES
from ...ui import ab, flash, kb, show
from . import origins
from .inbox_ui import back_cb as inbox_back
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-tickets"), "support")

PAGE = 8
KIND_CODE = {"feature": "f", "bug": "b", "pm": "p"}
CAT_CODE = {"bot": "b", "migration": "m", "template": "t", PM_CATEGORY: "g", "all": "a"}
GROUPS = {"o": ("🔴 منتظر پاسخ", "open"), "a": ("🟢 پاسخ داده شده", "answered"), "c": ("⚪️ بسته‌شده", "closed")}
_KIND_OF = {v: k for k, v in KIND_CODE.items()}
_CAT_OF = {v: k for k, v in CAT_CODE.items()}
_LIST_ORIGIN = re.compile(r"^L([fbp])([bmtga])([oac])([hc])(\d+)$")


# ---- origins ------------------------------------------------------------------------------------------------
def kind_cb(kind: str, came_from: str = "h") -> str:
    return f"tka:k:{kind}" + (":c" if came_from == "c" else "")


def list_cb(kind: str, cat: str, group: str, page: int, came_from: str) -> str:
    return f"tka:l:{kind}:{cat}:{group}:{page}:{came_from}"


def list_origin(kind: str, cat: str, group: str, page: int, came_from: str) -> str:
    return f"L{KIND_CODE[kind]}{CAT_CODE[cat]}{group}{came_from}{page}"


def back_of(origin: str, row) -> str:
    """Where the back button of a conversation's detail screen leads."""
    first, rest = origins.split(origin)
    m = _LIST_ORIGIN.match(first)
    if m:
        return list_cb(_KIND_OF[m[1]], _CAT_OF[m[2]], m[3], int(m[5]), m[4])
    if first[:1] == "u" and first[1:].isdigit():
        return origins.fit(f"usr:{first[1:]}:tk", rest)
    if first[:1] == "p" and first[1:].isdigit():
        return origins.fit(f"prq:v:{first[1:]}", rest or "c")
    if first[:1] == "i" and first[1:].isdigit():
        return inbox_back(first)
    return kind_cb(row["kind"]) if row else "adm:home"


# ---- queues ---------------------------------------------------------------------------------------------------
async def kind_screen(event, ctx: AppContext, kind: str, came_from: str = "h") -> None:
    """One queue (e.g. bug reports): it opens straight on the conversations waiting for an answer, every category;
    the categories are tabs on the list."""
    await list_screen(event, ctx, kind, "all", "o", 0, came_from)


@router.callback_query(F.data.regexp(r"^tka:k:(feature|bug|pm)(:c)?$"))
async def cb_kind(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    await kind_screen(cb, ctx, parts[2], "c" if len(parts) > 3 else "h")


def _where(kind: str, cat: str, status: str) -> tuple[str, tuple]:
    sql, params = "t.kind=? AND t.status=?", (kind, status)
    if cat != "all":
        sql, params = sql + " AND t.category=?", (*params, cat)
    return sql, params


async def list_screen(event, ctx: AppContext, kind: str, cat: str, group: str, page: int, came_from: str) -> None:
    where, params = _where(kind, cat, GROUPS[group][1])
    total = await ctx.db.scalar(f"SELECT COUNT(*) FROM tickets t WHERE {where}", params, 0)
    rows = await ctx.db.fetchall(
        f"SELECT t.*, u.first_name FROM tickets t LEFT JOIN users u ON u.id=t.user_id WHERE {where} "
        "ORDER BY t.updated_at DESC, t.id DESC LIMIT ? OFFSET ?", (*params, PAGE, page * PAGE))
    origin = list_origin(kind, cat, group, page, came_from)
    tabs = []
    for g, (label, _) in GROUPS.items():
        w, p = _where(kind, cat, GROUPS[g][1])
        n = await ctx.db.scalar(f"SELECT COUNT(*) FROM tickets t WHERE {w}", p, 0)
        tabs.append(ab(("• " if g == group else "") + label.split(" ", 1)[0] + badge(n), list_cb(kind, cat, g, 0, came_from)))
    buttons = [tabs]
    if has_categories(kind):                       # category tabs, with the count of the current status tab
        cat_tabs = []
        for c in ("all", *CATEGORIES):
            w, p = _where(kind, c, GROUPS[group][1])
            n = await ctx.db.scalar(f"SELECT COUNT(*) FROM tickets t WHERE {w}", p, 0)
            icon = "📋" if c == "all" else CAT_NAME[c].split(" ", 1)[0]
            cat_tabs.append(ab(("• " if c == cat else "") + icon + badge(n), list_cb(kind, c, group, 0, came_from)))
        buttons.append(cat_tabs)
    buttons += [[ab(f"#{r['id']} • {CAT_NAME[r['category']].split(' ', 1)[0]} • {r['first_name'] or r['user_id']} • "
                    f"{r['subject'][:25]}", f"tka:v:{r['id']}:{origin}")] for r in rows]
    nav = []
    if page > 0:
        nav.append(ab("◀️", list_cb(kind, cat, group, page - 1, came_from)))
    if (page + 1) * PAGE < total:
        nav.append(ab("▶️", list_cb(kind, cat, group, page + 1, came_from)))
    if nav:
        buttons.append(nav)
    buttons.append([ab("🔙 بازگشت", "adm:home")])
    title = f"{KIND_ICON[kind]} <b>{KIND_NAME[kind]}</b>"
    if has_categories(kind):
        title += " — " + ("همه‌ی دسته‌ها" if cat == "all" else CAT_NAME[cat])
        title += "\n<i>ردیف دوم: دسته‌بندی (📋 همه، 🤖 بات، 🔄 مهاجرت، 🎨 تمپلیت)</i>"
    await show(event, f"{title}\n{GROUPS[group][0]}: {total} مورد"
               + ("" if rows else "\n\n<i>موردی نیست.</i>"), kb(*buttons))


@router.callback_query(F.data.regexp(r"^tka:l:(feature|bug|pm):(bot|migration|template|all):[oac]:\d+:[hc]$"))
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, kind, cat, group, page, came_from = cb.data.split(":")
    await list_screen(cb, ctx, kind, cat, group, int(page), came_from)


# ---- one conversation -------------------------------------------------------------------------------------------
async def detail(event, ctx: AppContext, tid: int, role: str | None = None, origin: str = "c") -> None:
    row = await tickets.get(ctx, tid)
    if not row:
        return await show(event, "این گفتگو پیدا نشد.", kb([ab("🔙 بازگشت", back_of(origin, None))]))
    lines = [f"{KIND_ICON[row['kind']]} <b>{KIND_NAME[row['kind']]} #{tid}</b>  {STATUS_NAMES[row['status']]}",
             f"🗂 دسته: <b>{CAT_NAME[row['category']]}</b>",
             f"👤 {await tickets.who(ctx, row['user_id'])}"]
    if row["close_note"]:
        lines.append(f"📝 دلیل: {esc(row['close_note'])}")
    lines += ["", "<b>آخرین پیام‌ها:</b>"] + (await tickets.history(ctx, tid) or ["—"])
    pays = await ctx.db.fetchall("SELECT * FROM pay_requests WHERE ticket_id=? ORDER BY id DESC LIMIT 5", (tid,))
    if pays:
        lines += ["", "<b>💳 درخواست‌های پرداخت این گفتگو:</b>"] + [
            f"• #{p['id']} — {p['amount']:g}$ — {payreq.STATUS_FA[p['status']]}" for p in pays]
    o = origin
    rows = []
    if row["status"] != "closed":
        rows.append([ab("✉️ پاسخ", origins.fit(f"tka:r:{tid}", o), "success"), ab("🔒 بستن", origins.fit(f"tka:c:{tid}", o)),
                     ab("🚫 رد", origins.fit(f"tka:x:{tid}", o), "danger")])
        rows.append([ab("💳 درخواست پرداخت", origins.fit(f"tka:p:{tid}", o), "primary")])
    else:
        rows.append([ab("🔓 بازگشایی", origins.fit(f"tka:o:{tid}", o))])
    rows.append([ab("📨 نمایش کامل گفتگو", origins.fit(f"tka:m:{tid}", o))])
    if role is None or can(role, "users"):
        rows.append([ab("👤 پروفایل کاربر", origins.fit(f"usr:{row['user_id']}", origins.chain(f"t{tid}", origin)))])
    rows.append([ab("🔙 بازگشت", back_of(origin, row))])
    await show(event, join_fit(lines), kb(*rows))


_ACTION = r"\d+(:\w+)?$"


@router.callback_query(F.data.regexp(r"^tka:v:" + _ACTION))
async def cb_view(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    await detail(cb, ctx, int(cb.data.split(":")[2]), role, origins.of(cb.data))


async def viewer(event, ctx: AppContext, tid: int, page: int | None, origin: str) -> None:
    """The whole conversation as a readable transcript (page by page, newest page first)."""
    row = await tickets.get(ctx, tid)
    if not row:
        return await show(event, "این گفتگو پیدا نشد.", kb([ab("🔙 بازگشت", back_of(origin, None))]))
    pages = await tickets.transcript(ctx, tid, admin_view=True) or ["<i>پیامی ثبت نشده.</i>"]
    page = len(pages) - 1 if page is None else max(0, min(page, len(pages) - 1))
    media = await tickets.media_rows(ctx, tid)
    head = (f"{KIND_ICON[row['kind']]} <b>{KIND_NAME[row['kind']]} #{tid}</b> · {CAT_NAME[row['category']]} · "
            f"{STATUS_NAMES[row['status']]}\n👤 {await tickets.who(ctx, row['user_id'])}")
    foot = f"📄 صفحه‌ی {page + 1} از {len(pages)}" + (f" · 🖼 {len(media)} فایل" if media else "")
    rule = "━━━━━━━━━━━━"
    nav = []
    if page > 0:
        nav.append(ab("◀️ قدیمی‌تر", origins.fit(f"tka:mp:{tid}:{page - 1}", origin)))
    if page < len(pages) - 1:
        nav.append(ab("جدیدتر ▶️", origins.fit(f"tka:mp:{tid}:{page + 1}", origin)))
    rows = [nav] if nav else []
    if media:
        rows.append([ab(f"🖼 ارسال فایل‌ها ({len(media)})", origins.fit(f"tka:mf:{tid}", origin))])
    rows.append([ab("🔙 بازگشت", origins.fit(f"tka:v:{tid}", origin))])
    await show(event, f"{head}\n{rule}\n\n{pages[page]}\n\n{rule}\n{foot}", kb(*rows))


@router.callback_query(F.data.regexp(r"^tka:m:" + _ACTION))
async def cb_messages(cb: CallbackQuery, ctx: AppContext) -> None:
    """Open the conversation viewer; the files of the conversation are sent right away (below the transcript)."""
    tid, origin = int(cb.data.split(":")[2]), origins.of(cb.data)
    await viewer(cb, ctx, tid, None, origin)
    await tickets.send_files(cb.bot, ctx, tid, cb.from_user.id)


@router.callback_query(F.data.regexp(r"^tka:mp:\d+:\d+(:\w+)?$"))
async def cb_messages_page(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    await viewer(cb, ctx, int(parts[2]), int(parts[3]), parts[4] if len(parts) > 4 else "c")


@router.callback_query(F.data.regexp(r"^tka:mf:" + _ACTION))
async def cb_files(cb: CallbackQuery, ctx: AppContext) -> None:
    """Send the conversation's files again."""
    n = await tickets.send_files(cb.bot, ctx, int(cb.data.split(":")[2]), cb.from_user.id)
    await cb.answer("👇 فایل‌ها ارسال شد." if n else "فایلی برای نمایش نیست.")


@router.callback_query(F.data.regexp(r"^tka:r:" + _ACTION))
async def cb_reply(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    tid, origin = int(cb.data.split(":")[2]), origins.of(cb.data)
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        return await cb.answer("این گفتگو بسته شده است.", show_alert=True)
    await ask(cb, state, "tk_reply", f"✉️ پاسخ خود به {KIND_NAME[row['kind']]} #{tid} ({CAT_NAME[row['category']]}) "
              "را بفرستید.\n<i>متن، عکس، فایل، ویس... هر چه بفرستید عیناً برای کاربر ارسال می‌شود.</i>",
              origins.fit(f"tka:v:{tid}", origin), tid=tid, origin=origin)


@on_input("tk_reply")
async def in_reply(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    tid, origin = d["tid"], d.get("origin", "c")
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        await flash(msg, "این گفتگو بسته شده است.")
    elif not tickets.content_type(msg):
        await flash(msg, "⚠️ این نوع پیام قابل ارسال نیست.")
        return await ask(msg, state, "tk_reply", f"✉️ پاسخ گفتگوی #{tid} را بفرستید.", origins.fit(f"tka:v:{tid}", origin),
                         tid=tid, origin=origin)
    elif await tickets.admin_reply(msg.bot, ctx, tid, msg):
        await flash(msg, f"✅ پاسخ برای کاربر ارسال شد (#{tid}).", seconds=8)
    else:
        await flash(msg, "❌ ارسال نشد؛ کاربر ربات را بلاک کرده یا در دسترس نیست.")
    await detail(msg, ctx, tid, await ctx.role_of(msg.from_user.id), origin)


@router.callback_query(F.data.regexp(r"^tka:c:" + _ACTION))
async def cb_close(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    tid = int(cb.data.split(":")[2])
    if not await tickets.close(cb.bot, ctx, tid, cb.from_user.id):
        await cb.answer("این گفتگو قبلاً بسته شده است.", show_alert=True)
    await detail(cb, ctx, tid, role, origins.of(cb.data))


@router.callback_query(F.data.regexp(r"^tka:x:" + _ACTION))
async def cb_reject(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    tid, origin = int(cb.data.split(":")[2]), origins.of(cb.data)
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        return await cb.answer("این گفتگو قبلاً بسته شده است.", show_alert=True)
    await ask(cb, state, "tk_reject", f"🚫 دلیل رد #{tid} را بنویسید (برای کاربر ارسال می‌شود).\n"
              "برای دلیل پیش‌فرض یک نقطه «.» بفرستید.", origins.fit(f"tka:v:{tid}", origin), tid=tid, origin=origin)


@on_input("tk_reject")
async def in_reject(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    reason = (msg.text or "").strip()
    reason = "درخواست شما قابل پیگیری نیست." if reason in ("", ".") else reason[:300]
    if not await tickets.close(msg.bot, ctx, d["tid"], msg.from_user.id, reason=reason, reject=True):
        await flash(msg, "این گفتگو قبلاً بسته شده است.")
    await detail(msg, ctx, d["tid"], await ctx.role_of(msg.from_user.id), d.get("origin", "c"))


@router.callback_query(F.data.regexp(r"^tka:o:" + _ACTION))
async def cb_reopen(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    tid = int(cb.data.split(":")[2])
    if await tickets.reopen(ctx, tid):
        await ctx.audit(cb.from_user.id, "ticket_reopen", f"#{tid}")
    await detail(cb, ctx, tid, role, origins.of(cb.data))

