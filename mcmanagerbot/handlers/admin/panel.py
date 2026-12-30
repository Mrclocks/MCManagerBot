from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.perms import ROLE_NAMES, can
from ...services import counters, force_join
from ...services.counters import badge
from ...services.tickets import since
from ...ui import ab, kb, show
from .categories import CATEGORIES, visible
from . import nav
from .guards import guard

router = guard(Router(name="admin-panel"))



def queue_button(label: str, count: int, cb: str):
    """A queue button: its counter (and the blue colour) only appear when something is waiting."""
    return ab(label + badge(count), cb, "primary" if count else None)


async def panel_screen(event: Message | CallbackQuery, ctx: AppContext, role: str) -> None:
    """Four doors: the inbox, search + payments, settings + stats. Everything else lives under ⚙️ settings."""
    p = await counters.pending(ctx, role)
    rows = []
    support, payments = can(role, "support"), can(role, "payments")
    if support or payments:
        rows.append([queue_button("📥 صندوق", p.total, "adm:in")])
    row = ([ab("🔎 جستجو", "adm:sr")] if support else []) + (
        [queue_button("💳 پرداخت‌ها", p.payments, "adm:pq:h")] if payments else [])
    if row:
        rows.append(row)
    row = ([ab("⚙️ تنظیمات", "adm:set")] if settings_visible(role) else []) + (
        [ab("📊 آمار", "adm:stats")] if can(role, "stats") else [])
    if row:
        rows.append(row)
    rows += [[ab(f"⭐️ {label}", cb)] for label, cb in await nav.shortcuts(ctx, event.from_user.id, role)]
    rows.append([ab("🏠 منوی کاربر", "menu:home")])

    lines = [f"🛠 <b>پنل مدیریت MrClock</b>  —  {ROLE_NAMES[role]}", ""]
    waiting = p.feature + p.bug + p.pm
    if support and waiting:
        oldest = await ctx.db.scalar("SELECT MIN(updated_at) FROM tickets WHERE status='open'")
        lines.append(f"🔴 <b>{waiting}</b> گفتگو منتظر پاسخ · قدیمی‌ترین: {since(oldest)}")
    if p.payments:
        lines.append(f"💳 <b>{p.payments}</b> پرداخت منتظر تایید")
    if (support and not waiting) and not p.payments:
        lines.append("✅ چیزی منتظر شما نیست.")
    if can(role, "settings") and ctx.settings.get("force_join_enabled") and not force_join.channels(ctx):
        lines += ["", "⚠️ عضویت اجباری روشن است ولی هیچ کانال فعالی ثبت نشده."]
    broken = [c["chat"] for c in force_join.channels(ctx) if c["chat"] in force_join.errors]
    if can(role, "settings") and force_join.active(ctx) and broken:
        lines += ["", f"⚠️ <b>عضویت اجباری کار نمی‌کند:</b> ربات نمی‌تواند عضویت {', '.join(broken)} را بررسی کند؛ "
                      "کاربران بدون بررسی وارد می‌شوند. «⚙️ تنظیمات ← ⚙️ سیستم ← 📣 عضویت اجباری» را ببینید."]
    await show(event, "\n".join(lines).strip(), kb(*rows))


def settings_visible(role: str | None) -> bool:
    return can(role, "support") or any(visible(role, c) for c in CATEGORIES)


async def settings_home(event, ctx: AppContext, role: str | None) -> None:
    """⚙️ Settings: every part of the bot that is set up once and rarely touched."""
    cats = [ab(CATEGORIES[c][0], f"adm:c:{c}") for c in CATEGORIES if visible(role, c)]
    if can(role, "support"):
        cats.append(ab("⚡️ پاسخ‌های آماده", "adm:cn"))
        cats.append(ab("🔒 دلیل‌های بستن", "adm:cr"))
    if can(role, "settings"):
        cats.append(ab("👥 گروه", "adm:gr"))
        cats.append(ab("🐙 گیت‌هاب", "adm:gh"))
        cats.append(ab("🧠 هوش مصنوعی", "adm:ai"))
    rows = [cats[i:i + 2] for i in range(0, len(cats), 2)]
    rows.append([ab("🔙 بازگشت", "adm:home")])
    lines = ["⚙️ <b>تنظیمات</b>", ""]
    lines += [f"<b>{CATEGORIES[c][0]}</b> — {CATEGORIES[c][1].split(chr(10))[0]}" for c in CATEGORIES if visible(role, c)]
    if can(role, "support"):
        lines.append("<b>⚡️ پاسخ‌های آماده</b> — متن‌هایی که با یک کلیک در گفتگو ارسال می‌شوند.")
        lines.append("<b>🔒 دلیل‌های بستن</b> — متن‌هایی که هنگام بستن گفتگو با یک کلیک برای کاربر می‌روند.")
    if can(role, "settings"):
        lines.append("<b>👥 گروه</b> — مدیریت گروه‌ها: اخطار، قفل‌ها، کلمات ممنوع، خوش‌آمد، کپچا و پاسخ‌های سریع.")
        lines.append("<b>🐙 گیت‌هاب</b> — اعلان PR، Issue، Release، Push و CI ریپوها در گروه‌ها.")
        lines.append("<b>🧠 هوش مصنوعی</b> — پاسخ خودکار به سؤال‌های گروه از روی داکیومنت پروژه.")
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:set")
async def cb_settings(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    await settings_home(cb, ctx, role)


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
