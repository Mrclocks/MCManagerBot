"""Prices & discount packages."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.utils import ascii_digits, fmt_num, fmt_usd, parse_number
from ...services import pricing
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-pricing"), "settings")


async def screen(event, ctx: AppContext) -> None:
    s = ctx.settings
    lines = ["💰 <b>قیمت‌ها</b>", "",
             f"قیمت هر روز: <b>{fmt_usd(s.get('price_per_day'))}</b>",
             f"حداقل مدت: {s.get('min_days')} روز  |  حداکثر: {s.get('max_days')} روز", "",
             "📦 <b>پکیج‌ها و تخفیف</b> (دکمه‌های سریع انتخاب مدت برای کاربر):"]
    rows = []
    for p in await pricing.packages(ctx, only_enabled=False):
        q = await pricing.quote(ctx, p["days"])
        mark = "" if p["enabled"] else "🚫 "
        d = f" (−{fmt_num(p['discount_percent'])}٪)" if p["discount_percent"] else ""
        rows.append([ab(f"{mark}{p['days']} روز{d} = {fmt_usd(q.total)}", f"adm:pk:{p['id']}")])
    if not rows:
        lines.append("<i>پکیجی ثبت نشده؛ کاربر باید تعداد روز را تایپ کند.</i>")
    rows += [[ab("➕ پکیج جدید", "adm:pknew")],
             [ab("💲 قیمت روزانه", "adm:pr:price"), ab("📏 حداقل/حداکثر روز", "adm:pr:limits")],
             [ab("🔙 بازگشت", "adm:c:sell")]]
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:pr")
async def cb_pr(cb: CallbackQuery, ctx: AppContext) -> None:
    await screen(cb, ctx)


@router.callback_query(F.data == "adm:pr:price")
async def cb_price(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "pr_price", "💲 قیمت <b>هر روز</b> را به دلار بفرستید (مثلاً <code>2.5</code>).", "adm:pr")


@on_input("pr_price")
async def in_price(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    v = parse_number(msg.text)
    if v is None or v <= 0 or v > 100000:
        await flash(msg, "⚠️ عدد معتبر (بزرگ‌تر از صفر) بفرستید.")
    else:
        await ctx.settings.set("price_per_day", round(v, 4))
        await ctx.audit(msg.from_user.id, "price", fmt_num(v))
    await screen(msg, ctx)


@router.callback_query(F.data == "adm:pr:limits")
async def cb_limits(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "pr_limits", "📏 حداقل و حداکثر مدت (روز) را با فاصله بفرستید، مثلاً: <code>1 90</code>",
              "adm:pr")


@on_input("pr_limits")
async def in_limits(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    parts = ascii_digits(msg.text or "").split()
    if len(parts) == 2 and all(p.isdigit() for p in parts) and 1 <= int(parts[0]) <= int(parts[1]) <= 3650:
        await ctx.settings.set("min_days", int(parts[0]))
        await ctx.settings.set("max_days", int(parts[1]))
    else:
        await flash(msg, "⚠️ دو عدد معتبر بفرستید، مثلاً 1 90")
    await screen(msg, ctx)


async def pk_screen(event, ctx: AppContext, pid: int) -> None:
    p = await ctx.db.fetchone("SELECT * FROM packages WHERE id=?", (pid,))
    if not p:
        return await screen(event, ctx)
    q = await pricing.quote(ctx, p["days"])
    text = (f"📦 <b>پکیج {p['days']} روزه</b>\nتخفیف: {fmt_num(p['discount_percent'])}٪\n"
            f"قیمت نهایی: {fmt_usd(q.total)}\nوضعیت: {'✅ فعال' if p['enabled'] else '🚫 غیرفعال'}")
    await show(event, text, kb(
        [ab("🏷 تغییر تخفیف", f"adm:pk:{pid}:disc"), ab("🚫 غیرفعال کن" if p["enabled"] else "✅ فعال کن", f"adm:pk:{pid}:toggle")],
        [ab("🗑 حذف", f"adm:pk:{pid}:del", "danger")], [ab("🔙 بازگشت", "adm:pr")]))


@router.callback_query(F.data.regexp(r"^adm:pk:\d+(:\w+)?$"))
async def cb_pk(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    pid, action = int(parts[2]), (parts[3] if len(parts) > 3 else "")
    if action == "toggle":
        await ctx.db.execute("UPDATE packages SET enabled=1-enabled WHERE id=?", (pid,))
    elif action == "disc":
        return await ask(cb, state, "pk_disc", "🏷 درصد تخفیف را بفرستید (۰ تا ۹۰).", f"adm:pk:{pid}", id=pid)
    elif action == "del":
        await ctx.db.execute("DELETE FROM packages WHERE id=?", (pid,))
        return await screen(cb, ctx)
    await pk_screen(cb, ctx, pid)


@on_input("pk_disc")
async def in_disc(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    v = parse_number(msg.text)
    if v is None or v > 90:
        await flash(msg, "⚠️ عددی بین ۰ تا ۹۰ بفرستید.")
    else:
        await ctx.db.execute("UPDATE packages SET discount_percent=? WHERE id=?", (v, d["id"]))
    await pk_screen(msg, ctx, d["id"])


@router.callback_query(F.data == "adm:pknew")
async def cb_pknew(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "pk_new", "➕ تعداد روز و درصد تخفیف را با فاصله بفرستید.\nمثال: <code>14 15</code> "
              "(پکیج ۱۴ روزه با ۱۵٪ تخفیف). برای بدون تخفیف فقط <code>14</code>.", "adm:pr")


@on_input("pk_new")
async def in_pknew(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    parts = (msg.text or "").split()
    days = int(ascii_digits(parts[0])) if parts and ascii_digits(parts[0]).isdigit() else 0
    disc = parse_number(parts[1]) if len(parts) > 1 else 0.0
    if not 1 <= days <= 3650 or disc is None or disc > 90:
        await flash(msg, "⚠️ ورودی نامعتبر.")
    elif await ctx.db.scalar("SELECT 1 FROM packages WHERE days=?", (days,)):
        await flash(msg, "⚠️ پکیجی با این تعداد روز وجود دارد.")
    else:
        await ctx.db.execute("INSERT INTO packages(days, discount_percent) VALUES(?,?)", (days, disc))
    await screen(msg, ctx)
