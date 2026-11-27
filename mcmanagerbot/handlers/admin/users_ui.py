"""User directory: search, ban/unban, direct message."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core import jdate
from ...core.htmlutil import esc
from ...core.utils import ascii_digits, fmt_usd
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-users"), "users")


async def home(event, ctx: AppContext) -> None:
    rows = await ctx.db.fetchall("SELECT * FROM users ORDER BY last_seen DESC LIMIT 10")
    buttons = [[ab(f"{'⛔️ ' if u['banned'] else ''}{u['first_name'] or u['id']}"
                   + (f" @{u['username']}" if u["username"] else ""), f"usr:{u['id']}")] for u in rows]
    buttons += [[ab("🔎 جستجو (آیدی / یوزرنیم / نام)", "usr:search")], [ab("🔙 بازگشت", "adm:c:people")]]
    await show(event, "👥 <b>کاربران</b>\nآخرین کاربران فعال:", kb(*buttons))


@router.callback_query(F.data == "adm:usr")
async def cb_home(cb: CallbackQuery, ctx: AppContext) -> None:
    await home(cb, ctx)


@router.callback_query(F.data == "usr:search")
async def cb_search(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "usr_search", "🔎 آیدی عددی، یوزرنیم یا بخشی از نام را بفرستید.", "adm:usr")


@on_input("usr_search")
async def in_search(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    q = ascii_digits((msg.text or "").strip()).lstrip("@")
    if q.isdigit():
        rows = await ctx.db.fetchall("SELECT * FROM users WHERE id=?", (int(q),))
    else:
        rows = await ctx.db.fetchall("SELECT * FROM users WHERE username LIKE ? OR first_name LIKE ? LIMIT 10",
                                     (f"%{q}%", f"%{q}%"))
    if not rows:
        await flash(msg, "چیزی پیدا نشد.")
        return await home(msg, ctx)
    await show(msg, f"نتایج ({len(rows)}):", kb(
        *[[ab(f"{u['first_name'] or u['id']}" + (f" @{u['username']}" if u["username"] else ""), f"usr:{u['id']}")]
          for u in rows], [ab("🔙 بازگشت", "adm:usr")]))


async def detail(event, ctx: AppContext, uid: int) -> None:
    u = await ctx.db.fetchone("SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        return await home(event, ctx)
    n = await ctx.db.scalar("SELECT COUNT(*) FROM orders WHERE user_id=?", (uid,), 0)
    spent = await ctx.db.scalar("SELECT COALESCE(SUM(total),0) FROM orders WHERE user_id=? AND status IN "
                                "('awaiting_ad','ad_review','ad_ready','publishing','active','finished')", (uid,), 0)
    text = (f"👤 <b>{esc(u['first_name'])}</b>" + (f" (@{esc(u['username'])})" if u["username"] else "") +
            f"\nآیدی: <code>{uid}</code>\nعضویت: {jdate.fmt(u['created_at'], ctx.tz)}\n"
            f"آخرین فعالیت: {jdate.fmt(u['last_seen'], ctx.tz)}\nسفارش‌ها: {n}  |  مجموع پرداخت: {fmt_usd(spent)}\n"
            f"وضعیت: {'⛔️ مسدود' if u['banned'] else '✅ عادی'}" + ("  (ربات را بلاک کرده)" if u["blocked"] else ""))
    admin = await ctx.role_of(uid)
    rows = [[ab("📨 ارسال پیام", f"usr:{uid}:msg")]]
    if n:
        rows.append([ab("📥 سفارش‌های کاربر", f"usr:{uid}:ord")])
    if not admin:
        rows.append([ab("✅ رفع مسدودی" if u["banned"] else "⛔️ مسدود کن", f"usr:{uid}:ban", None if u["banned"] else "danger")])
    rows.append([ab("🔙 بازگشت", "adm:usr")])
    await show(event, text, kb(*rows))


@router.callback_query(F.data.regexp(r"^usr:\d+(:\w+)?$"))
async def cb_user(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    uid, action = int(parts[1]), (parts[2] if len(parts) > 2 else "")
    if action == "ban" and not await ctx.role_of(uid):
        await ctx.db.execute("UPDATE users SET banned=1-banned WHERE id=?", (uid,))
        await ctx.audit(cb.from_user.id, "ban_toggle", str(uid))
    elif action == "msg":
        return await ask(cb, state, "usr_msg", "📨 پیام خود را بفرستید (متن، عکس، فایل، ویس...؛ قالب‌بندی حفظ می‌شود).\n"
                         "<i>کاربر می‌تواند با دکمه‌ی «پاسخ» جواب بدهد؛ گفتگو در بخش پشتیبانی ثبت می‌شود.</i>",
                         f"usr:{uid}", uid=uid)
    elif action == "ord":
        rows = await ctx.db.fetchall("SELECT id, days, total, status FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 15", (uid,))
        from ...services.orders import STATUS_NAMES
        return await show(cb, "📥 سفارش‌های کاربر:", kb(
            *[[ab(f"#{o['id']} • {o['days']} روز • {o['total']:g}$ • {STATUS_NAMES.get(o['status'], o['status'])}",
                  f"ord:v:{o['id']}")] for o in rows], [ab("🔙 بازگشت", f"usr:{uid}")]))
    await detail(cb, ctx, uid)


@on_input("usr_msg")
async def in_msg(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    from ...services import tickets
    if not tickets.content_type(msg):
        await flash(msg, "⚠️ این نوع پیام قابل ارسال نیست.")
    else:
        tid = await tickets.admin_message(msg.bot, ctx, d["uid"], msg)
        await flash(msg, f"✅ ارسال شد (تیکت #{tid})." if tid else "❌ ارسال نشد (کاربر ربات را بلاک کرده).")
        await ctx.audit(msg.from_user.id, "dm_user", str(d["uid"]))
    await detail(msg, ctx, d["uid"])
