"""User directory: search, profile, conversations, ban/unban, direct message.

A profile can be opened from the list, from a search, from a conversation or from a payment; its back button
returns there. The origin chain (see origins.py) travels as the last part of the callback data; none = the list.
"""
from __future__ import annotations

import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core import jdate
from ...core.htmlutil import esc
from ...core.perms import can
from ...core.ticket_defaults import PM_CATEGORY
from ...core.utils import ascii_digits, fmt_usd
from ...services import tickets
from ...services.tickets import CAT_NAME, KIND_ICON, STATUS_NAMES
from ...ui import ab, flash, kb, show
from . import origins
from .guards import Perm, guard
from .inputs import ask, on_input

# any admin role reaches this router; everything in it needs "users", except viewing a profile, which reviewers of
# payments ("payments") may do too: the "👤 profile" button of a receipt card
router = guard(Router(name="admin-users"))
USERS = Perm("users")

# "ban" / "unban" say what to do (a toggle pressed on an old screen, or by two admins at once, did the opposite)
ACTIONS = ("ban", "unban", "msg", "tk")
_ORIGIN = re.compile(r"^(s|[tp]\d+)(_\w+)?$")


def profile_cb(uid: int, origin: str = "", action: str = "") -> str:
    return origins.fit(f"usr:{uid}" + (f":{action}" if action else ""), origin)


def back_of(origin: str) -> str:
    first, rest = origins.split(origin)
    if first == "s":
        return "usr:search"
    if first[:1] == "t" and first[1:].isdecimal():
        return origins.fit(f"tka:v:{first[1:]}", rest or "c")
    if first[:1] == "p" and first[1:].isdecimal():
        return origins.fit(f"prq:v:{first[1:]}", rest or "c")
    return "adm:usr"


async def home(event, ctx: AppContext) -> None:
    rows = await ctx.db.fetchall("SELECT * FROM users ORDER BY last_seen DESC LIMIT 10")
    buttons = [[ab(f"{'⛔️ ' if u['banned'] else ''}{u['first_name'] or u['id']}"
                   + (f" @{u['username']}" if u["username"] else ""), f"usr:{u['id']}")] for u in rows]
    buttons += [[ab("🔎 جستجو (آیدی / یوزرنیم / نام)", "usr:search")], [ab("🔙 بازگشت", "adm:c:people")]]
    await show(event, "👥 <b>کاربران</b>\nآخرین کاربران فعال:", kb(*buttons))


@router.callback_query(F.data == "adm:usr", USERS)
async def cb_home(cb: CallbackQuery, ctx: AppContext) -> None:
    await home(cb, ctx)


@router.callback_query(F.data == "usr:search", USERS)
async def cb_search(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "usr_search", "🔎 آیدی عددی، یوزرنیم یا بخشی از نام را بفرستید.", "adm:usr")


@on_input("usr_search", perm="users")
async def in_search(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    q = ascii_digits((msg.text or "").strip()).lstrip("@")
    if q.isdecimal() and len(q) <= 18:
        rows = await ctx.db.fetchall("SELECT * FROM users WHERE id=?", (int(q),))
    else:
        rows = await ctx.db.fetchall("SELECT * FROM users WHERE username LIKE ? OR first_name LIKE ? LIMIT 10",
                                     (f"%{q}%", f"%{q}%"))
    if not rows:
        await flash(msg, "چیزی پیدا نشد.")
        return await home(msg, ctx)
    await show(msg, f"نتایج ({len(rows)}):", kb(
        *[[ab(f"{u['first_name'] or u['id']}" + (f" @{u['username']}" if u["username"] else ""), profile_cb(u["id"], "s"))]
          for u in rows], [ab("🔙 بازگشت", "usr:search")]))


async def detail(event, ctx: AppContext, uid: int, origin: str = "", manage: bool = True) -> None:
    """A user's profile; `manage` = with the buttons that act on them (people with the "users" permission)."""
    u = await ctx.db.fetchone("SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        return await show(event, "این کاربر پیدا نشد.", kb([ab("🔙 بازگشت", back_of(origin))]))
    n = await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE user_id=?", (uid,), 0)
    paid = await ctx.db.scalar("SELECT COALESCE(SUM(amount),0) FROM pay_requests WHERE user_id=? AND status='paid'",
                               (uid,), 0)
    text = (f"👤 <b>{esc(u['first_name'])}</b>" + (f" (@{esc(u['username'])})" if u["username"] else "") +
            f"\nآیدی: <code>{uid}</code>\nعضویت: {jdate.fmt(u['created_at'], ctx.tz)}\n"
            f"آخرین فعالیت: {jdate.fmt(u['last_seen'], ctx.tz)}\nگفتگوها: {n}  |  مجموع پرداخت تاییدشده: {fmt_usd(paid)}\n"
            f"وضعیت: {'⛔️ مسدود' if u['banned'] else '✅ عادی'}" + ("  (ربات را بلاک کرده)" if u["blocked"] else ""))
    rows = []
    if manage:
        rows.append([ab("📨 ارسال پیام", profile_cb(uid, origin, "msg"))])
        if n:
            rows.append([ab(f"🎫 گفتگوهای کاربر ({n})", profile_cb(uid, origin, "tk"))])
        if not await ctx.role_of(uid):
            rows.append([ab("✅ رفع مسدودی", profile_cb(uid, origin, "unban")) if u["banned"] else
                         ab("⛔️ مسدود کن", profile_cb(uid, origin, "ban"))])
    rows.append([ab("🔙 بازگشت", back_of(origin))])
    await show(event, text, kb(*rows))


async def user_tickets(event, ctx: AppContext, uid: int, origin: str) -> None:
    rows = await ctx.db.fetchall("SELECT * FROM tickets WHERE user_id=? ORDER BY updated_at DESC, id DESC LIMIT 15", (uid,))
    await show(event, "🎫 گفتگوهای کاربر:", kb(
        *[[ab(f"{KIND_ICON[t['kind']]} #{t['id']} • {CAT_NAME[t['category']]} • {STATUS_NAMES[t['status']]}",
              origins.fit(f"tka:v:{t['id']}", origins.chain(f"u{uid}", origin)))] for t in rows],
        [ab("🔙 بازگشت", profile_cb(uid, origin))]))


def parse(data: str) -> tuple[int, str, str]:
    """usr:<uid>[:<action>][:<origin>] -> (uid, action, origin)."""
    parts = data.split(":")[1:]
    uid, rest = int(parts[0]), parts[1:]
    action = rest.pop(0) if rest and rest[0] in ACTIONS else ""
    origin = rest[0] if rest and _ORIGIN.match(rest[0]) else ""
    return uid, action, origin


@router.callback_query(F.data.regexp(r"^usr:\d+(:\w+){0,2}$"))
async def cb_user(cb: CallbackQuery, ctx: AppContext, state: FSMContext, role: str | None) -> None:
    uid, action, origin = parse(cb.data)
    if not can(role, "users"):
        if action or not can(role, "payments"):
            return await cb.answer("⛔️ دسترسی این بخش را ندارید.", show_alert=True)
        return await detail(cb, ctx, uid, origin, manage=False)          # a payment reviewer: the profile only
    if action in ("ban", "unban") and not await ctx.role_of(uid):
        banned = 1 if action == "ban" else 0
        if await ctx.db.rowcount("UPDATE users SET banned=? WHERE id=? AND banned<>?", (banned, uid, banned)):
            await ctx.audit(cb.from_user.id, action, str(uid))
    elif action == "msg":
        return await ask_message(cb, state, uid, PM_CATEGORY, origin, back=profile_cb(uid, origin))
    elif action == "tk":
        return await user_tickets(cb, ctx, uid, origin)
    await detail(cb, ctx, uid, origin)


@router.callback_query(F.data.regexp(r"^usrm:\d+:(bot|migration|template)(:\w+)?$"), USERS)
async def cb_msg_category(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    uid, cat = int(parts[1]), parts[2]
    origin = parts[3] if len(parts) > 3 and _ORIGIN.match(parts[3]) else ""
    await ask_message(cb, state, uid, cat, origin, back=profile_cb(uid, origin))


async def ask_message(cb: CallbackQuery, state: FSMContext, uid: int, cat: str, origin: str, back: str) -> None:
    """An admin writes to a user first; it is filed as a personal message (no category to pick)."""
    await ask(cb, state, "usr_msg", "📨 پیام خود را بفرستید.\n"
              "متن، عکس، فایل، ویس... قالب‌بندی حفظ می‌شود.\n"
              "<i>کاربر می‌تواند با دکمه‌ی «پاسخ» جواب بدهد؛ گفتگو در «پیام‌های شخصی» ثبت می‌شود.</i>",
              back, uid=uid, cat=cat, origin=origin)


@on_input("usr_msg", perm="users")
async def in_msg(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    if not tickets.content_type(msg):
        await flash(msg, "⚠️ این نوع پیام قابل ارسال نیست.")
    else:
        tid = await tickets.admin_message(msg.bot, ctx, d["uid"], d.get("cat", PM_CATEGORY), msg)
        await flash(msg, f"✅ ارسال شد (گفتگوی #{tid})." if tid else "❌ ارسال نشد (کاربر ربات را بلاک کرده).")
        await ctx.audit(msg.from_user.id, "dm_user", str(d["uid"]))
    await detail(msg, ctx, d["uid"], d.get("origin", ""))
