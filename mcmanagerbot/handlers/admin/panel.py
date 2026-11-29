from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.perms import ROLE_NAMES, can
from ...services import counters, force_join
from ...services.counters import badge
from ...ui import ab, kb, show
from .categories import CATEGORIES, visible
from .guards import guard

router = guard(Router(name="admin-panel"))

QUEUES = (("feature", "💡 درخواست فیچر"), ("bug", "🐞 گزارش باگ"), ("pm", "✉️ پیام شخصی"))


def queue_button(label: str, count: int, cb: str):
    """A queue button: its counter (and the blue colour) only appear when something is waiting."""
    return ab(label + badge(count), cb, "primary" if count else None)


async def panel_screen(event: Message | CallbackQuery, ctx: AppContext, role: str) -> None:
    p = await counters.pending(ctx, role)
    rows = []
    if can(role, "support") or can(role, "payments"):
        rows.append([queue_button("📥 منتظر شما", p.total, "adm:in")])      # everything waiting, in one list
    if can(role, "support"):
        rows.append([queue_button(label, getattr(p, kind), f"tka:k:{kind}") for kind, label in QUEUES[:2]])
        rows.append([queue_button(QUEUES[2][1], p.pm, "tka:k:pm")]
                    + ([queue_button("💳 پرداخت‌ها", p.payments, "adm:pq:h")] if can(role, "payments") else []))
    elif can(role, "payments"):
        rows.append([queue_button("💳 پرداخت‌ها", p.payments, "adm:pq:h")])
    cats = [ab(CATEGORIES[c][0], f"adm:c:{c}") for c in CATEGORIES if visible(role, c)]
    rows += [cats[i:i + 2] for i in range(0, len(cats), 2)]
    rows.append(([ab("📊 آمار", "adm:stats")] if can(role, "stats") else []) + [ab("🏠 منوی کاربر", "menu:home")])

    lines = [f"🛠 <b>پنل مدیریت MrClock</b>  —  {ROLE_NAMES[role]}"]
    waiting = [f"• {label}: {getattr(p, kind)}" for kind, label in QUEUES if getattr(p, kind)]
    if p.payments:
        waiting.append(f"• 💳 پرداخت منتظر تایید: {p.payments}")
    if waiting:
        lines += ["", "🔔 <b>منتظر شما:</b>"] + waiting
    if can(role, "settings") and ctx.settings.get("force_join_enabled") and not force_join.channels(ctx):
        lines += ["", "⚠️ عضویت اجباری روشن است ولی هیچ کانال فعالی ثبت نشده."]
    broken = [c["chat"] for c in force_join.channels(ctx) if c["chat"] in force_join.errors]
    if can(role, "settings") and force_join.active(ctx) and broken:
        lines += ["", f"⚠️ <b>عضویت اجباری کار نمی‌کند:</b> ربات نمی‌تواند عضویت {', '.join(broken)} را بررسی کند؛ "
                      "کاربران بدون بررسی وارد می‌شوند. «⚙️ سیستم ← 📣 عضویت اجباری» را ببینید."]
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
