"""📥 The inbox: every conversation in one list, plus the payment receipts waiting for a decision.

Two rows of tabs: the status (🔴 waiting for us / 🟡 waiting for the user / ⚪️ closed) and the kind (all / 💡 / 🐞 / ✉️).
"Waiting for us" lists the oldest first (who has waited longest is on top); the others the newest first.
Each row says what it is, who sent it, its category and how long it has been waiting, so no other level is needed.
A conversation or payment opened from here comes back here (origin token i<status><kind><page>, see origins.py), and
the conversation screen walks the same list with ◀️ / ▶️.
"""
from __future__ import annotations

import re
from datetime import datetime

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc
from ...core.perms import can
from ...core.utils import fmt_usd, like
from ...services import payreq, tickets
from ...services.counters import badge
from ...services.tickets import CAT_NAME, KIND_ICON, STAGES, ago
from ...ui import ab, kb, show
from .guards import Perm, guard
from .inputs import ask, on_input

router = guard(Router(name="admin-inbox"))

PAGE = 10
STATUSES = {"o": ("🔴 منتظر ما", "open"), "a": ("🟡 منتظر کاربر", "answered"), "c": ("⚪️ بسته", "closed")}
KINDS = {"a": ("📋 همه", None), "f": ("💡", "feature"), "b": ("🐞", "bug"), "p": ("✉️", "pm")}
KIND_CODE = {v[1]: k for k, v in KINDS.items() if v[1]}
_TOKEN = re.compile(r"^i([oac])([afbp])(\d+)$")


def inbox_cb(g: str = "o", k: str = "a", page: int = 0) -> str:
    return "adm:in" if (g, k, page) == ("o", "a", 0) else f"adm:in:{g}{k}{page}"


def origin(g: str = "o", k: str = "a", page: int = 0) -> str:
    """The origin token of an inbox page (see origins.py)."""
    return f"i{g}{k}{page}"


def parse_token(token: str) -> tuple[str, str, int] | None:
    """(status, kind, page) of an inbox origin token; an old `i<page>` token is the default list."""
    m = _TOKEN.match(token or "")
    if m:
        return m[1], m[2], int(m[3])
    if token[:1] == "i" and token[1:].isdecimal():
        return "o", "a", int(token[1:])
    return None


def back_cb(token: str) -> str | None:
    """The inbox page an `i...` origin token points to."""
    p = parse_token(token)
    return inbox_cb(*p) if p else None


def _where(g: str, k: str) -> tuple[str, tuple]:
    sql, params = "t.status=?", (STATUSES[g][1],)
    if KINDS[k][1]:
        sql, params = sql + " AND t.kind=?", (*params, KINDS[k][1])
    return sql, params


async def neighbours(ctx: AppContext, g: str, k: str, row) -> tuple[int | None, int | None]:
    """(previous, next) conversation around `row` in one list, for ◀️ / ▶️ of the conversation screen. A conversation
    that isn't in the list (any more) is followed by the list's first one."""
    where, params = _where(g, k)
    sql = f"SELECT t.id FROM tickets t WHERE {where}"
    fwd, back = ("ASC", "DESC") if g == "o" else ("DESC", "ASC")
    if row["status"] != STATUSES[g][1] or KINDS[k][1] not in (None, row["kind"]):
        return None, await ctx.db.scalar(f"{sql} ORDER BY t.updated_at {fwd}, t.id {fwd} LIMIT 1", params)
    here = (row["updated_at"], row["id"])
    after, before = (">", "<") if g == "o" else ("<", ">")
    return (await ctx.db.scalar(f"{sql} AND (t.updated_at, t.id) {before} (?, ?) ORDER BY t.updated_at {back}, t.id {back} "
                                "LIMIT 1", (*params, *here)),
            await ctx.db.scalar(f"{sql} AND (t.updated_at, t.id) {after} (?, ?) ORDER BY t.updated_at {fwd}, t.id {fwd} "
                                "LIMIT 1", (*params, *here)))


async def items(ctx: AppContext, role: str | None, g: str = "o", k: str = "a",
                uid: int | None = None, limit: int = -1) -> list[tuple[str, str]]:
    """(label, callback without origin) of one list, in order (the first `limit`). With `uid`, a conversation that admin put off with a
    reminder shows ⏰ and the time."""
    out: list[tuple[int, str, str]] = []
    order = "ASC" if g == "o" else "DESC"
    if can(role, "support"):
        later = await tickets.snoozed(ctx, uid) if uid else {}
        where, params = _where(g, k)
        rows = await ctx.db.fetchall(f"SELECT t.*, u.first_name FROM tickets t LEFT JOIN users u ON u.id=t.user_id "
                                     f"WHERE {where} ORDER BY t.updated_at {order}, t.id {order} LIMIT ?",
                                     (*params, limit))
        for r in rows:
            cat = "" if r["kind"] == "pm" else " · " + CAT_NAME[r["category"]].split(" ", 1)[0]
            if r["stage"]:
                cat += " · " + STAGES[r["stage"]].split(" ", 1)[0]
            if r["id"] in later:
                cat += " · ⏰ " + datetime.fromtimestamp(later[r["id"]], ctx.tz).strftime("%H:%M")
            label = f"{KIND_ICON[r['kind']]} #{r['id']} · {(r['first_name'] or str(r['user_id']))[:18]}{cat} · {ago(r['updated_at'])}"
            out.append((r["updated_at"], label, f"tka:v:{r['id']}"))
    if can(role, "payments") and g == "o" and k == "a":
        rows = await ctx.db.fetchall("SELECT p.id, p.kind, p.amount, p.updated_at, u.first_name, p.user_id "
                                     "FROM pay_requests p LEFT JOIN users u ON u.id=p.user_id "
                                     f"WHERE p.status='pending_review' ORDER BY p.updated_at {order}, p.id {order} LIMIT ?",
                                     (limit,))
        out += [(r["updated_at"], f"{payreq.KIND_ICON[r['kind']]} #{r['id']} · {(r['first_name'] or str(r['user_id']))[:18]} · "
                                  f"{fmt_usd(r['amount'])} · {ago(r['updated_at'])}", f"prq:v:{r['id']}") for r in rows]
    out.sort(key=lambda x: x[0], reverse=(g != "o"))
    return [(label, cb) for _, label, cb in (out if limit < 0 else out[:limit])]


async def _count(ctx: AppContext, role: str | None, g: str, k: str) -> int:
    n = 0
    if can(role, "support"):
        where, params = _where(g, k)
        n += await ctx.db.scalar(f"SELECT COUNT(*) FROM tickets t WHERE {where}", params, 0)
    if can(role, "payments") and g == "o" and k == "a":
        n += await ctx.db.scalar("SELECT COUNT(*) FROM pay_requests WHERE status='pending_review'", default=0)
    return n


async def inbox_screen(event, ctx: AppContext, role: str | None, g: str = "o", k: str = "a", page: int = 0) -> None:
    support = can(role, "support")
    if not support:                                   # an approver: only payments wait for them
        g, k = "o", "a"
    total = await _count(ctx, role, g, k)
    pages = max(1, -(-total // PAGE))
    page = min(max(page, 0), pages - 1)
    found = await items(ctx, role, g, k, uid=event.from_user.id, limit=(page + 1) * PAGE)
    here = origin(g, k, page)
    rows = []
    if support:
        rows.append([ab(("• " if x == g else "") + label + badge(await _count(ctx, role, x, k)), inbox_cb(x, k))
                     for x, (label, _) in STATUSES.items()])
        rows.append([ab(("• " if x == k else "") + label + badge(await _count(ctx, role, g, x)), inbox_cb(g, x))
                     for x, (label, _) in KINDS.items()])
    rows += [[ab(label, f"{cb}:{here}")] for label, cb in found[page * PAGE:]]
    nav = []
    if page > 0:
        nav.append(ab("◀️", inbox_cb(g, k, page - 1)))
    if page + 1 < pages:
        nav.append(ab("▶️", inbox_cb(g, k, page + 1)))
    if nav:
        rows.append(nav)
    rows.append([ab("🔙 بازگشت", "adm:home")])
    title = STATUSES[g][0] + ("" if k == "a" else " · " + KINDS[k][0])
    text = f"📥 <b>صندوق</b> — {title}: {total}\n"
    if not total:
        text += "\n✅ چیزی منتظر شما نیست." if g == "o" else "\n<i>موردی نیست.</i>"
    elif g == "o":
        text += "<i>هر کس بیشتر منتظر مانده، بالاتر است.</i>"
    await show(event, text, kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:in(:([oac][afbp])?\d+)?$"))
async def cb_inbox(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    parts = cb.data.split(":")
    if len(parts) < 3:
        return await inbox_screen(cb, ctx, role)
    p = parse_token("i" + parts[2])
    await inbox_screen(cb, ctx, role, *p)


@router.callback_query(F.data.regexp(r"^tka:k:(feature|bug|pm)(:c)?$"))
async def cb_old_queue(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    """A queue button of an older version: the inbox filtered to that kind."""
    await inbox_screen(cb, ctx, role, "o", KIND_CODE[cb.data.split(":")[2]])


@router.callback_query(F.data.regexp(r"^tka:l:(feature|bug|pm):\w+:([oac]):\d+:[hc]$"))
async def cb_old_list(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    parts = cb.data.split(":")
    await inbox_screen(cb, ctx, role, parts[4], KIND_CODE[parts[2]])


# ---- 🔎 search ---------------------------------------------------------------------------------------------------
SEARCH_LIMIT = 20
_DOT = {"open": "🔴", "answered": "🟡", "closed": "⚪️"}
LAST_SEARCH: dict[int, str] = {}           # admin -> their last query (the back button of a result returns to it)
SEARCH_PROMPT = ("🔎 <b>جستجو در گفتگوها و تنظیمات</b>\n"
                 "یکی از این‌ها را بفرستید:\n"
                 "• شماره‌ی گفتگو: <code>42</code> یا <code>#42</code>\n"
                 "• کاربر: <code>@username</code>، آیدی عددی یا نام\n"
                 "• هر کلمه‌ای از متن پیام‌ها\n"
                 "• نام یک تنظیم، مثلاً <code>کپچا</code>، <code>فلود</code> یا <code>حالت تعمیر</code>")


async def search(ctx: AppContext, query: str) -> list:
    """Conversations matching a number, a user (@username, id or name) or a word of their messages; newest first."""
    q = query.strip()
    found: dict[int, object] = {}
    base = "SELECT t.*, u.first_name FROM tickets t LEFT JOIN users u ON u.id=t.user_id "

    def add(rows):
        for r in rows:
            found.setdefault(r["id"], r)
    num = q.lstrip("#")
    if num.isdecimal() and len(num) <= 18:
        add(await ctx.db.fetchall(base + "WHERE t.id=?", (int(num),)))
        add(await ctx.db.fetchall(base + "WHERE t.user_id=? ORDER BY t.updated_at DESC LIMIT ?", (int(num), SEARCH_LIMIT)))
    elif q.startswith("@") and len(q) > 1:
        add(await ctx.db.fetchall(base + "WHERE lower(u.username)=lower(?) ORDER BY t.updated_at DESC LIMIT ?",
                                  (q[1:], SEARCH_LIMIT)))
    if not found and q and not q.startswith("@"):
        pattern = like(q)
        add(await ctx.db.fetchall(base + "WHERE u.first_name LIKE ? ESCAPE '\\' OR t.subject LIKE ? ESCAPE '\\' OR t.id IN "
                                  "(SELECT ticket_id FROM ticket_msgs WHERE preview LIKE ? ESCAPE '\\' "
                                  "OR html LIKE ? ESCAPE '\\') "
                                  "ORDER BY t.updated_at DESC LIMIT ?", (*[pattern] * 4, SEARCH_LIMIT)))
    return sorted(found.values(), key=lambda r: (r["updated_at"], r["id"]), reverse=True)[:SEARCH_LIMIT]


async def results_screen(event, ctx: AppContext, query: str) -> None:
    from .settings_search import result_buttons
    rows = await search(ctx, query)
    found = await result_buttons(ctx, query, await ctx.role_of(event.from_user.id))
    buttons = [[ab(f"{_DOT[r['status']]} {KIND_ICON[r['kind']]} #{r['id']} · {(r['first_name'] or str(r['user_id']))[:18]}"
                   + ("" if r["kind"] == "pm" else " · " + CAT_NAME[r["category"]].split(" ", 1)[0])
                   + f" · {ago(r['updated_at'])}", f"tka:v:{r['id']}:q")] for r in rows]
    buttons += found
    buttons += [[ab("🔎 جستجوی دیگر", "adm:sr")], [ab("🔙 بازگشت", "adm:home")]]
    head = f"🔎 نتیجه‌ی «{esc(query[:40])}»: {len(rows)} گفتگو" + (f" · {len(found)} تنظیم ⚙️" if found else "")
    await show(event, head + ("" if rows or found else "\n\n<i>چیزی پیدا نشد.</i>"), kb(*buttons))


@router.callback_query(F.data.in_({"adm:sr", "adm:sr:last"}), Perm("support"))
async def cb_search(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    last = LAST_SEARCH.get(cb.from_user.id)
    if cb.data == "adm:sr:last" and last:
        return await results_screen(cb, ctx, last)
    await ask(cb, state, "tk_search", SEARCH_PROMPT, "adm:home")


@on_input("tk_search", perm="support")
async def in_search(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    query = (msg.text or "").strip()[:100]
    if not query:
        return await ask(msg, state, "tk_search", SEARCH_PROMPT, "adm:home")
    LAST_SEARCH[msg.from_user.id] = query
    await results_screen(msg, ctx, query)


@router.message(Command("inbox"))
async def cmd_inbox(msg: Message, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    await state.clear()
    await inbox_screen(msg, ctx, role)
