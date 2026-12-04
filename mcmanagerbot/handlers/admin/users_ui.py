"""User directory: search, profile, conversations, ban/unban (from the bot, or from the bot and every group), direct
message. A ban is kept by numeric id (see services/bans.py): a new username does not lift it.

A profile can be opened from the list, from a search, from a conversation or from a payment; its back button
returns there. The origin chain (see origins.py) travels as the last part of the callback data; none = the list.
"""
from __future__ import annotations

import re

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core import jdate
from ...core.htmlutil import esc
from ...core.perms import can
from ...core.ticket_defaults import PM_CATEGORY
from ...core.utils import ascii_digits, fmt_usd
from ...services import bans, tickets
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
ACTIONS = ("ban", "gban", "unban", "msg", "tk")
LEVEL_OF = {"ban": bans.BOT, "gban": bans.GLOBAL, "unban": bans.NONE}
_ORIGIN = re.compile(r"^(s|b|[tp]\d+)(_\w+)?$")


def profile_cb(uid: int, origin: str = "", action: str = "") -> str:
    return origins.fit(f"usr:{uid}" + (f":{action}" if action else ""), origin)


def back_of(origin: str) -> str:
    first, rest = origins.split(origin)
    if first == "s":
        return "usr:search"
    if first == "b":
        return "usr:banned"
    if first[:1] == "t" and first[1:].isdecimal():
        return origins.fit(f"tka:v:{first[1:]}", rest or "c")
    if first[:1] == "p" and first[1:].isdecimal():
        return origins.fit(f"prq:v:{first[1:]}", rest or "c")
    return "adm:usr"


async def home(event, ctx: AppContext) -> None:
    rows = await ctx.db.fetchall("SELECT * FROM users ORDER BY last_seen DESC LIMIT 10")
    buttons = [[ab(f"{'⛔️ ' if u['banned'] else ''}{u['first_name'] or u['id']}"
                   + (f" @{u['username']}" if u["username"] else ""), f"usr:{u['id']}")] for u in rows]
    n_banned = await ctx.db.scalar("SELECT COUNT(*) FROM users WHERE banned<>0", default=0)
    buttons += [[ab("🔎 جستجو (آیدی / یوزرنیم / نام)", "usr:search")],
                [ab("⛔️ مسدود کردن با آیدی یا یوزرنیم", "usr:banask")],
                [ab(f"📛 مسدودها ({n_banned})", "usr:banned", "primary" if n_banned else None)],
                [ab("🔙 بازگشت", "adm:c:people")]]
    await show(event, "👥 <b>کاربران</b>\nآخرین کاربران فعال:", kb(*buttons))


@router.callback_query(F.data == "usr:banask", USERS)
async def cb_ban_ask(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "usr_ban", "⛔️ <b>مسدود کردن</b>\n"
              "آیدی عددی یا یوزرنیم شخص را بفرستید (مثلاً <code>123456789</code> یا <code>@name</code>).\n"
              "پروفایلش باز می‌شود تا ببینید همان شخص است و نوع مسدودی را انتخاب کنید.\n\n"
              "<i>مسدودی با آیدی عددی ثبت می‌شود: با عوض کردن یوزرنیم برطرف نمی‌شود. کسی که هنوز ربات را استارت نکرده "
              "هم با آیدی عددی مسدود می‌شود.</i>", "adm:usr")


@on_input("usr_ban", perm="users")
async def in_ban(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    uid, why = await bans.find(ctx, msg.text or "")
    if uid is None:
        await flash(msg, why, 30)
        return await home(msg, ctx)
    await detail(msg, ctx, uid)


@router.callback_query(F.data == "usr:banned", USERS)
async def cb_banned(cb: CallbackQuery, ctx: AppContext) -> None:
    await banned_list(cb, ctx)


async def banned_list(event, ctx: AppContext) -> None:
    rows = await ctx.db.fetchall("SELECT * FROM users WHERE banned<>0 ORDER BY banned DESC, last_seen DESC LIMIT 40")
    total = await ctx.db.scalar("SELECT COUNT(*) FROM users WHERE banned<>0", default=0)
    text = (f"📛 <b>کاربران مسدود</b> ({total})\n🌐 = از ربات و همه‌ی گروه‌ها · ⛔️ = فقط از ربات"
            + (f"\n<i>{len(rows)} مورد اخیر نشان داده شده؛ بقیه را با جستجو پیدا کنید.</i>" if total > len(rows) else ""))
    if not rows:
        text = "📛 <b>کاربران مسدود</b>\nکسی مسدود نیست."
    await show(event, text, kb(
        *[[ab(f"{'🌐' if u['banned'] == bans.GLOBAL else '⛔️'} {u['first_name'] or u['id']}"
              + (f" @{u['username']}" if u["username"] else ""), profile_cb(u["id"], "b"), "primary")] for u in rows],
        [ab("🔙 بازگشت", "adm:usr")]))


@router.callback_query(F.data == "adm:usr", USERS)
async def cb_home(cb: CallbackQuery, ctx: AppContext) -> None:
    await home(cb, ctx)


@router.callback_query(F.data == "usr:search", USERS)
async def cb_search(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "usr_search", "🔎 آیدی عددی، یوزرنیم یا بخشی از نام را بفرستید.", "adm:usr")


@on_input("usr_search", perm="users")
async def in_search(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    q = ascii_digits((msg.text or "").strip()).lstrip("@")
    if not q:
        return await home(msg, ctx)
    if bans.parse_id(q) is not None:
        rows = await ctx.db.fetchall("SELECT * FROM users WHERE id=?", (int(q),))
    else:
        q = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")      # typed text, not a LIKE pattern
        rows = await ctx.db.fetchall("SELECT * FROM users WHERE username LIKE ? ESCAPE '\\' "
                                     "OR first_name LIKE ? ESCAPE '\\' ORDER BY last_seen DESC LIMIT 10",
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
    if not u or not u["last_seen"]:                  # never used the bot (or only banned by id before they came)
        return await unknown_detail(event, ctx, uid, origin, manage, u["banned"] if u else 0)
    n = await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE user_id=?", (uid,), 0)
    paid = await ctx.db.scalar("SELECT COALESCE(SUM(amount),0) FROM pay_requests WHERE user_id=? AND status='paid'",
                               (uid,), 0)
    text = (f"👤 <b>{esc(u['first_name'])}</b>" + (f" (@{esc(u['username'])})" if u["username"] else "") +
            f"\nآیدی: <code>{uid}</code>\nعضویت: {jdate.fmt(u['created_at'], ctx.tz)}\n"
            f"آخرین فعالیت: {jdate.fmt(u['last_seen'], ctx.tz)}\nگفتگوها: {n}  |  مجموع پرداخت تاییدشده: {fmt_usd(paid)}\n"
            f"وضعیت: {bans.LEVEL_FA.get(u['banned'], '⛔️ مسدود')}" + ("  (ربات را بلاک کرده)" if u["blocked"] else ""))
    rows = []
    if manage:
        rows.append([ab("📨 ارسال پیام", profile_cb(uid, origin, "msg"))])
        if n:
            rows.append([ab(f"🎫 گفتگوهای کاربر ({n})", profile_cb(uid, origin, "tk"))])
        rows += await ban_rows(ctx, uid, u["banned"], origin)
    rows.append([ab("🔙 بازگشت", back_of(origin))])
    await show(event, text, kb(*rows))


async def ban_rows(ctx: AppContext, uid: int, level: int, origin: str) -> list:
    """The ban buttons for the level the person is at (bot admins can't be banned)."""
    if await ctx.role_of(uid):
        return []
    rows = []
    if level != bans.BOT:
        rows.append([ab("⛔️ مسدود فقط از ربات", profile_cb(uid, origin, "ban"))])
    if level != bans.GLOBAL:
        rows.append([ab("🌐 مسدود از ربات و همه‌ی گروه‌ها", profile_cb(uid, origin, "gban"), "danger")])
    if level:
        rows.append([ab("✅ رفع مسدودی", profile_cb(uid, origin, "unban"))])
    return rows


async def unknown_detail(event, ctx: AppContext, uid: int, origin: str, manage: bool, level: int) -> None:
    """Someone the bot knows only by id: they can still be banned, so the ban holds when they arrive."""
    seen = await ctx.db.fetchone("SELECT first_name, username FROM group_members WHERE user_id=? "
                                 "ORDER BY last_seen DESC LIMIT 1", (uid,))
    name = (seen["first_name"] if seen else "") or "کاربر ناشناس"
    text = (f"👤 <b>{esc(name)}</b>" + (f" (@{esc(seen['username'])})" if seen and seen["username"] else "")
            + f"\nآیدی: <code>{uid}</code>\n"
            + ("<i>هنوز ربات را استارت نکرده؛ فقط در گروه‌ها دیده شده.</i>" if seen else
               "<i>ربات این شخص را هنوز ندیده است. مطمئن شوید آیدی درست است.</i>")
            + f"\nوضعیت: {bans.LEVEL_FA.get(level, '⛔️ مسدود')}")
    rows = await ban_rows(ctx, uid, level, origin) if manage else []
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
    if action in LEVEL_OF:
        if uid == cb.bot.id or await ctx.role_of(uid):
            return await cb.answer("🛡 ادمین‌های ربات را نمی‌توان مسدود کرد.", show_alert=True)
        changed, n = await bans.set_level(cb.bot, ctx, uid, LEVEL_OF[action], cb.from_user.id)
        if changed and n:
            await cb.answer(f"✅ انجام شد؛ در {n} گروه هم اعمال شد.")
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


# ---- /ban /gban /unban in the private chat (admins with the "users" permission) ------------------------------------
@router.message(Command("ban", "gban", "unban"), USERS)
async def cmd_ban(msg: Message, ctx: AppContext, command: CommandObject, state: FSMContext) -> None:
    """/ban <id>: from the bot · /gban <id>: from the bot and every group · /unban <id>: lift it; the profile is shown
    afterwards. With an @username nothing happens yet: the bot only knows who had that username when it last saw
    them, so the profile is opened to check it is the right person and the action is a button there."""
    await state.clear()
    if not (command.args or "").strip():
        await flash(msg, f"⚠️ مثال: <code>/{command.command} 123456789</code> یا <code>/{command.command} @name</code>", 30)
        return
    uid, why = await bans.find(ctx, command.args)
    if uid is None:
        await flash(msg, why, 30)
        return
    if bans.parse_id(command.args) is None:
        await flash(msg, "👇 پروفایل صاحب این یوزرنیم (از آخرین باری که دیده شده). اگر همان شخص است، با دکمه‌ها "
                         "مسدودش کنید.", 30)
    elif uid == msg.bot.id or await ctx.role_of(uid):
        await flash(msg, "🛡 ادمین‌های ربات را نمی‌توان مسدود کرد.")
    else:
        changed, n = await bans.set_level(msg.bot, ctx, uid, LEVEL_OF[command.command], msg.from_user.id)
        what = {"ban": "از ربات مسدود شد", "gban": "از ربات و همه‌ی گروه‌ها مسدود شد", "unban": "رفع مسدودی شد"}
        await flash(msg, (f"✅ <code>{uid}</code> {what[command.command]}" + (f" ({n} گروه)." if n else ".")) if changed
                    else "ℹ️ وضعیتش از قبل همین بود.")
    await detail(msg, ctx, uid)
