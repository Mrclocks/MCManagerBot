"""📥 "Waiting for you": everything this admin can act on, in one list - conversations waiting for an answer and payment
receipts waiting for a decision - oldest first. A conversation or payment opened from here goes back here."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.perms import can
from ...core.utils import fmt_usd
from ...services import payreq
from ...services.tickets import KIND_ICON
from ...ui import ab, kb, show
from .guards import guard

router = guard(Router(name="admin-inbox"))

PAGE = 10


def origin(page: int) -> str:
    """The origin token of the inbox (see origins.py): i<page>."""
    return f"i{page}"


def back_cb(token: str) -> str | None:
    """The inbox page an `i<page>` origin token points to."""
    if token[:1] == "i" and token[1:].isdigit():
        return "adm:in" if token == "i0" else f"adm:in:{token[1:]}"
    return None


async def items(ctx: AppContext, role: str | None) -> list[tuple[int, str, str]]:
    """(waiting since, label, callback) of everything waiting for this admin, oldest first."""
    out = []
    if can(role, "support"):
        rows = await ctx.db.fetchall("SELECT t.id, t.kind, t.subject, t.updated_at, u.first_name, t.user_id FROM tickets t "
                                     "LEFT JOIN users u ON u.id=t.user_id WHERE t.status='open'")
        out += [(r["updated_at"], f"{KIND_ICON[r['kind']]} #{r['id']} • {r['first_name'] or r['user_id']} • "
                                  f"{(r['subject'] or '—')[:25]}", f"tka:v:{r['id']}") for r in rows]
    if can(role, "payments"):
        rows = await ctx.db.fetchall("SELECT p.id, p.kind, p.amount, p.updated_at, u.first_name, p.user_id "
                                     "FROM pay_requests p LEFT JOIN users u ON u.id=p.user_id "
                                     "WHERE p.status='pending_review'")
        out += [(r["updated_at"], f"{payreq.KIND_ICON[r['kind']]} #{r['id']} • {r['first_name'] or r['user_id']} • "
                                  f"{fmt_usd(r['amount'])}", f"prq:v:{r['id']}") for r in rows]
    return sorted(out)


async def count(ctx: AppContext, role: str | None) -> int:
    return len(await items(ctx, role))


async def inbox_screen(event, ctx: AppContext, role: str | None, page: int = 0) -> None:
    found = await items(ctx, role)
    pages = max(1, -(-len(found) // PAGE))
    page = min(max(page, 0), pages - 1)
    here = origin(page)
    rows = [[ab(label, f"{cb}:{here}")] for _, label, cb in found[page * PAGE:(page + 1) * PAGE]]
    nav = []
    if page > 0:
        nav.append(ab("◀️", "adm:in" if page == 1 else f"adm:in:{page - 1}"))
    if page + 1 < pages:
        nav.append(ab("▶️", f"adm:in:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([ab("🔙 بازگشت", "adm:home")])
    text = f"📥 <b>منتظر شما</b> — {len(found)} مورد\n"
    text += ("قدیمی‌ترین مورد بالاست؛ روی هر مورد بزنید." if found else "\n✅ چیزی منتظر شما نیست.")
    await show(event, text, kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:in(:\d+)?$"))
async def cb_inbox(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    parts = cb.data.split(":")
    await inbox_screen(cb, ctx, role, int(parts[2]) if len(parts) > 2 else 0)


@router.message(Command("inbox"))
async def cmd_inbox(msg: Message, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    await state.clear()
    await inbox_screen(msg, ctx, role)
