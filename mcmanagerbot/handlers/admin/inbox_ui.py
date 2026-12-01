"""📥 The inbox: every conversation in one list, plus the payment receipts waiting for a decision.

Two rows of tabs: the status (🔴 waiting for us / 🟡 waiting for the user / ⚪️ closed) and the kind (all / 💡 / 🐞 / ✉️).
"Waiting for us" lists the oldest first (who has waited longest is on top); the others the newest first.
Each row says what it is, who sent it, its category and how long it has been waiting, so no other level is needed.
A conversation or payment opened from here comes back here (origin token i<status><kind><page>, see origins.py), and
the conversation screen walks the same list with ◀️ / ▶️.
"""
from __future__ import annotations

import re

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.perms import can
from ...core.utils import fmt_usd
from ...services import payreq
from ...services.counters import badge
from ...services.tickets import CAT_NAME, KIND_ICON, ago
from ...ui import ab, kb, show
from .guards import guard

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
    if token[:1] == "i" and token[1:].isdigit():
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


async def ticket_ids(ctx: AppContext, g: str, k: str) -> list[int]:
    """The conversations of one list, in the list's order (used by ◀️ / ▶️ of the conversation screen)."""
    where, params = _where(g, k)
    order = "ASC" if g == "o" else "DESC"
    rows = await ctx.db.fetchall(f"SELECT t.id FROM tickets t WHERE {where} ORDER BY t.updated_at {order}, t.id {order}",
                                 params)
    return [r["id"] for r in rows]


async def items(ctx: AppContext, role: str | None, g: str = "o", k: str = "a") -> list[tuple[str, str]]:
    """(label, callback without origin) of one list, in order."""
    out: list[tuple[int, str, str]] = []
    if can(role, "support"):
        where, params = _where(g, k)
        rows = await ctx.db.fetchall(f"SELECT t.*, u.first_name FROM tickets t LEFT JOIN users u ON u.id=t.user_id "
                                     f"WHERE {where}", params)
        for r in rows:
            cat = "" if r["kind"] == "pm" else " · " + CAT_NAME[r["category"]].split(" ", 1)[0]
            label = f"{KIND_ICON[r['kind']]} #{r['id']} · {(r['first_name'] or str(r['user_id']))[:18]}{cat} · {ago(r['updated_at'])}"
            out.append((r["updated_at"], label, f"tka:v:{r['id']}"))
    if can(role, "payments") and g == "o" and k == "a":
        rows = await ctx.db.fetchall("SELECT p.id, p.kind, p.amount, p.updated_at, u.first_name, p.user_id "
                                     "FROM pay_requests p LEFT JOIN users u ON u.id=p.user_id "
                                     "WHERE p.status='pending_review'")
        out += [(r["updated_at"], f"{payreq.KIND_ICON[r['kind']]} #{r['id']} · {(r['first_name'] or str(r['user_id']))[:18]} · "
                                  f"{fmt_usd(r['amount'])} · {ago(r['updated_at'])}", f"prq:v:{r['id']}") for r in rows]
    out.sort(key=lambda x: x[0], reverse=(g != "o"))
    return [(label, cb) for _, label, cb in out]


async def count(ctx: AppContext, role: str | None) -> int:
    return len(await items(ctx, role))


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
    found = await items(ctx, role, g, k)
    pages = max(1, -(-len(found) // PAGE))
    page = min(max(page, 0), pages - 1)
    here = origin(g, k, page)
    rows = []
    if support:
        rows.append([ab(("• " if x == g else "") + label + badge(await _count(ctx, role, x, k)), inbox_cb(x, k))
                     for x, (label, _) in STATUSES.items()])
        rows.append([ab(("• " if x == k else "") + label + badge(await _count(ctx, role, g, x)), inbox_cb(g, x))
                     for x, (label, _) in KINDS.items()])
    rows += [[ab(label, f"{cb}:{here}")] for label, cb in found[page * PAGE:(page + 1) * PAGE]]
    nav = []
    if page > 0:
        nav.append(ab("◀️", inbox_cb(g, k, page - 1)))
    if page + 1 < pages:
        nav.append(ab("▶️", inbox_cb(g, k, page + 1)))
    if nav:
        rows.append(nav)
    rows.append([ab("🔙 بازگشت", "adm:home")])
    title = STATUSES[g][0] + ("" if k == "a" else " · " + KINDS[k][0])
    text = f"📥 <b>صندوق</b> — {title}: {len(found)}\n"
    if not found:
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


@router.message(Command("inbox"))
async def cmd_inbox(msg: Message, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    await state.clear()
    await inbox_screen(msg, ctx, role)
