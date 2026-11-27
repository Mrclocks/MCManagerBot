from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.perms import ROLE_NAMES, can
from ...services import orders
from ...ui import ab, kb, show
from .categories import CATEGORIES, visible
from .guards import guard

router = guard(Router(name="admin-panel"))


async def panel_screen(event: Message | CallbackQuery, ctx: AppContext, role: str) -> None:
    pending = await ctx.db.scalar("SELECT (SELECT COUNT(*) FROM orders WHERE status IN ('pending_review','ad_review'))"
                                  " + (SELECT COUNT(*) FROM pay_requests WHERE status='pending_review')", default=0)
    rows = []
    top = []
    if can(role, "orders"):
        top.append(ab("📥 سفارش‌ها" + (f" ({pending})" if pending else ""), "adm:ord", "primary" if pending else None))
    if can(role, "support"):
        tk = await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE status='open'", default=0)
        top.append(ab("🎫 پشتیبانی" + (f" ({tk})" if tk else ""), "adm:tk", "primary" if tk else None))
    if can(role, "stats"):
        top.append(ab("📊 آمار", "adm:stats"))
    if top:
        rows.append(top)
    cats = [ab(CATEGORIES[c][0], f"adm:c:{c}") for c in CATEGORIES if visible(role, c)]
    rows += [cats[i:i + 2] for i in range(0, len(cats), 2)]
    rows.append([ab("🏠 منوی کاربر", "menu:home")])

    lines = [f"🛠 <b>پنل مدیریت</b>  —  {ROLE_NAMES[role]}"]
    issues = await orders.setup_issues(ctx) if can(role, "settings") else []
    if issues:
        lines += ["", "⚠️ <b>برای راه‌اندازی کامل:</b>"] + [f"• {i}" for i in issues]
    elif can(role, "orders") and pending:
        lines += ["", f"🔔 {pending} مورد منتظر بررسی شماست."]
    await show(event, "\n".join(lines), kb(*rows))


@router.message(Command("admin"))
async def cmd_admin(msg: Message, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    await state.clear()
    if role:
        await panel_screen(msg, ctx, role)


@router.callback_query(F.data == "adm:home")
async def cb_home(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    await panel_screen(cb, ctx, role)


@router.callback_query(F.data == "adm:noop")
async def cb_noop(cb: CallbackQuery) -> None:
    pass
