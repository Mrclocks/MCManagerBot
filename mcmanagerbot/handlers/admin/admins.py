"""Manage admins (owner only)."""
from __future__ import annotations

import re
import time

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc
from ...core.perms import ROLE_NAMES
from ...core.utils import ascii_digits
from ... import commands
from ...ui import ab, flash, kb, paged, send, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-admins"), "admins")

ROLE_HELP = ("👑 مالک: دسترسی کامل\n🛡 ادمین: همه‌چیز به‌جز مدیریت ادمین‌ها و بکاپ\n"
             "✅ تاییدکننده: فقط تایید/رد رسیدهای پرداخت و دیدن آمار")


async def label_of(ctx: AppContext, uid: int) -> str:
    u = await ctx.db.fetchone("SELECT first_name, username FROM users WHERE id=?", (uid,))
    if not u:
        return str(uid)
    return f"{u['first_name'] or uid}" + (f" (@{u['username']})" if u["username"] else "")


async def list_screen(event, ctx: AppContext) -> None:
    rows = await ctx.db.fetchall("SELECT user_id, role FROM admins ORDER BY role='owner' DESC, added_at")
    buttons = [[ab(f"{ROLE_NAMES[r['role']]}  {await label_of(ctx, r['user_id'])}", f"adm:ad:{r['user_id']}")]
               for r in rows]
    buttons = paged(buttons, "adm:ad")
    buttons += [[ab("➕ افزودن ادمین", "adm:adnew")], [ab("🔙 بازگشت", "adm:c:people")]]
    await show(event, f"👮 <b>ادمین‌ها</b>\n\n{ROLE_HELP}", kb(*buttons))


@router.callback_query(F.data == "adm:ad")
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    await list_screen(cb, ctx)


def editable(ctx: AppContext, viewer: int, uid: int, role: str) -> bool:
    """May `viewer` (an owner) change / remove this admin? Any admin; another owner too, except the one set in the
    configuration (OWNER_ID) - and nobody can remove themselves (so an owner always remains)."""
    if role != "owner":
        return True
    return uid != viewer and uid != ctx.config.owner_id


async def detail_screen(event, ctx: AppContext, uid: int) -> None:
    row = await ctx.db.fetchone("SELECT * FROM admins WHERE user_id=?", (uid,))
    if not row:
        return await list_screen(event, ctx)
    rows = []
    if editable(ctx, event.from_user.id, uid, row["role"]):
        for role in ("admin", "approver"):
            if role != row["role"]:
                rows.append([ab(f"تبدیل به {ROLE_NAMES[role]}", f"adm:ad:{uid}:role:{role}")])
        rows.append([ab("🗑 حذف از ادمین‌ها", f"adm:ad:{uid}:del", "danger")])
    rows.append([ab("🔙 بازگشت", "adm:ad")])
    await show(event, f"👤 <b>{esc(await label_of(ctx, uid))}</b>\nآیدی: <code>{uid}</code>\n"
                      f"نقش: {ROLE_NAMES[row['role']]}", kb(*rows))


async def forget_open_work(bot, ctx: AppContext, uid: int) -> None:
    """The role changed: a question or conversation they had open belongs to the old one."""
    await ctx.db.batch([("DELETE FROM fsm WHERE key LIKE ?", (f"{bot.id}:{uid}:{uid}:%",)),
                        ("DELETE FROM ticket_snooze WHERE admin_id=?", (uid,))])
    ctx.cleaner.watch.pop(uid, None)


@router.callback_query(F.data.regexp(r"^adm:ad:\d+"))
async def cb_detail(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    uid = int(parts[2])
    row = await ctx.db.fetchone("SELECT role FROM admins WHERE user_id=?", (uid,))
    if row and editable(ctx, cb.from_user.id, uid, row["role"]) and len(parts) > 3:
        if parts[3] == "role" and len(parts) > 4 and parts[4] in ("admin", "approver"):
            await ctx.db.execute("UPDATE admins SET role=? WHERE user_id=?", (parts[4], uid))
            await ctx.audit(cb.from_user.id, "admin_role", f"{uid}={parts[4]}")
            await forget_open_work(cb.bot, ctx, uid)
        elif parts[3] == "del":
            await show(cb, "🗑 این ادمین حذف شود؟",
                       kb([ab("✅ بله، حذف شود", f"adm:ad:{uid}:delok"), ab("↩️ نه", f"adm:ad:{uid}")]))
            return
        elif parts[3] == "delok":
            await ctx.db.execute("DELETE FROM admins WHERE user_id=?", (uid,))
            await ctx.audit(cb.from_user.id, "admin_del", str(uid))
            await commands.reset_for_user(cb.bot, uid)
            await forget_open_work(cb.bot, ctx, uid)
            return await list_screen(cb, ctx)
    await detail_screen(cb, ctx, uid)


@router.callback_query(F.data == "adm:adnew")
async def cb_new(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "ad_new", "➕ آیدی عددی کاربر را بفرستید، یا یک پیام از او فوروارد کنید.\n"
              "<i>(آیدی عددی را از @userinfobot می‌شود گرفت. کاربر باید یک‌بار ربات را استارت کرده باشد.)</i>",
              "adm:ad")


@on_input("ad_new")
async def in_new(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    uid = None
    origin = msg.forward_origin
    if origin is not None and getattr(origin, "sender_user", None):
        uid = origin.sender_user.id
    elif re.fullmatch(r"-?[0-9]{1,20}", typed := ascii_digits((msg.text or "").strip())):
        uid = int(typed)                         # (isdigit() also accepts "²", which int() refuses)
    if not uid or uid <= 0:
        await flash(msg, "⚠️ آیدی معتبر پیدا نشد (اگر کاربر فورواردش را مخفی کرده، آیدی عددی بفرستید).")
        return await list_screen(msg, ctx)
    if await ctx.role_of(uid):
        await flash(msg, "این کاربر از قبل ادمین است.")
        return await detail_screen(msg, ctx, uid)
    await show(msg, f"نقش «{esc(await label_of(ctx, uid))}» (<code>{uid}</code>) چه باشد؟\n\n{ROLE_HELP}",
               kb([ab(ROLE_NAMES["admin"], f"adm:adadd:{uid}:admin"), ab(ROLE_NAMES["approver"], f"adm:adadd:{uid}:approver")],
                  [ab("✖️ انصراف", "adm:ad")]))


@router.callback_query(F.data.regexp(r"^adm:adadd:\d+:(admin|approver)$"))
async def cb_add(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, uid_s, role = cb.data.split(":")
    uid = int(uid_s)
    if role not in ("admin", "approver") or await ctx.role_of(uid):
        return await list_screen(cb, ctx)
    await ctx.db.execute("INSERT INTO admins(user_id, role, added_by, added_at) VALUES(?,?,?,?)",
                         (uid, role, cb.from_user.id, int(time.time())))
    await ctx.audit(cb.from_user.id, "admin_add", f"{uid}={role}")
    await commands.set_for_admin(cb.bot, uid)
    await send(cb.bot, uid, f"🎉 شما به‌عنوان {ROLE_NAMES[role]} به ربات اضافه شدید.\nبرای ورود به پنل: /admin",
               kind="keep")
    await detail_screen(cb, ctx, uid)
