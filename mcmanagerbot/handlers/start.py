from __future__ import annotations

import hmac
import re
import time

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .. import menu
from ..context import AppContext
from ..core.htmlutil import esc
from ..core.perms import can
from ..services import force_join
from ..ui import ab, flash, kb, send, show
from . import pay, tickets

router = Router(name="start")
fallback = Router(name="fallback")


async def send_home(event: Message | CallbackQuery, ctx: AppContext, role: str | None) -> None:
    user = event.from_user
    text = ctx.texts.get("start", name=user.full_name)
    sent = await show(event, text, await menu.user_menu(ctx, None, role, user.id))
    if sent is not None:                 # the main menu is a clean slate: everything before it is removed
        await ctx.cleaner.wipe(event.bot, sent.chat.id, sent.message_id)


@router.message(Command("start"))
async def cmd_start(msg: Message, ctx: AppContext, role: str | None, state: FSMContext,
                    command: CommandObject) -> None:
    await state.clear()
    arg = (command.args or "").strip()
    if arg in ("feature", "bug", "pm"):              # deep links, e.g. from a group's quick reply buttons
        return await tickets.section(msg, ctx, state, arg)
    if arg == "support":                             # deep link from AI "✉️ پشتیبانی" button
        return await tickets.section(msg, ctx, state, "pm")
    if re.fullmatch(r"aiq\d+", arg):                 # ✉️ support under "not found": the question comes along
        await tickets.section(msg, ctx, state, "pm")
        row = await ctx.db.fetchone("SELECT question FROM ai_handoff WHERE id=? AND user_id=?",
                                    (int(arg[3:]), msg.from_user.id))
        if row:
            await send(msg.bot, msg.chat.id,
                       "🤖 سؤالی که ربات جوابش را پیدا نکرد:\n<blockquote>" + esc(row["question"]) + "</blockquote>\n"
                       "با دکمه‌ی زیر کپی کنید و برای پشتیبانی بفرستید (یا کامل‌ترش کنید).",
                       InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                           text="📋 کپی سؤال", copy_text=CopyTextButton(text=row["question"][:256]))]]),
                       kind="notice", ttl=3600)
        return
    if re.fullmatch(r"gs-?\d+", arg) and can(role, "settings"):   # "⚙️ group settings" from /admin in a group
        from .admin.groups_ui import group_screen
        return await group_screen(msg, ctx, int(arg[2:]))
    await send_home(msg, ctx, role)


@router.message(Command("cancel"))
async def cmd_cancel(msg: Message, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    await state.clear()
    await send_home(msg, ctx, role)


@router.message(Command("help"))
async def cmd_help(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    await show(msg, ctx.texts.get("help"), kb([ctx.buttons.make("my_tickets", "tk:mine")],
                                              [ctx.buttons.make("home", "menu:home")]))


# section commands live here: this router runs first, so a command always wins over a half-typed message
@router.message(Command("feature", "bug", "pm"))
async def cmd_section(msg: Message, ctx: AppContext, state: FSMContext, command: CommandObject) -> None:
    await tickets.section(msg, ctx, state, command.command.lower())


@router.message(Command("mytickets"))
async def cmd_mine(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    await tickets.my_tickets(msg, ctx, state)


@router.message(Command("donate"))
async def cmd_donate(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    await pay.open_donate(msg, ctx, state)


@router.message(Command("claim"))
async def cmd_claim(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    """First-run helper: whoever knows CLAIM_CODE becomes owner (only while no owner exists)."""
    code = ctx.config.claim_code
    if not code or not command.args or not hmac.compare_digest(command.args.strip().encode(), code.encode()):
        return  # silently ignore - don't reveal that the command exists
    async with ctx.db.write_lock():              # two claims at once: only the first one wins
        if await ctx.db.scalar("SELECT 1 FROM admins WHERE role='owner' LIMIT 1"):
            return
        # (the claimer may already be an admin: their row becomes the owner's instead of a duplicate)
        await ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'owner', ?) "
                             "ON CONFLICT(user_id) DO UPDATE SET role='owner'", (msg.from_user.id, int(time.time())))
    await ctx.audit(msg.from_user.id, "claim_owner")
    from .. import commands
    await commands.set_for_admin(msg.bot, msg.from_user.id)
    await show(msg, "👑 شما به‌عنوان مالک ربات ثبت شدید.\nبرای ورود به پنل: /admin", kb([ab("🛠 پنل مدیریت", "adm:home")]))


@router.callback_query(F.data == "menu:home")
async def cb_home(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    await state.clear()
    await send_home(cb, ctx, role)


@router.callback_query(F.data.regexp(r"^menu:i:\d+$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    await state.clear()
    item_id = int(cb.data.split(":")[2])
    row = await ctx.db.fetchone("SELECT * FROM menu_items WHERE id=? AND enabled=1", (item_id,))
    if not row:
        await cb.answer()
        return await flash(cb.message, ctx.texts.get("menu_gone")) if cb.message else None
    if row["kind"] == "submenu":
        # a sub-menu may carry its own text above its buttons; otherwise the shared sub-menu text is used
        await show(cb, row["payload"] or ctx.texts.get("menu_title"),
                   await menu.user_menu(ctx, item_id, role, cb.from_user.id))
    elif row["kind"] == "text":
        back = kb([ctx.buttons.make("back", menu.parent_cb(row["parent_id"])), ctx.buttons.make("home", "menu:home")])
        text = row["payload"] or "—"
        await show(cb, text, back)


@router.callback_query(F.data == "fj:check")
async def cb_joined(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    """"I've joined": check again (no cached "not a member" answers exist) and open the menu when it is true."""
    force_join.forget(cb.from_user.id)
    chans = await force_join.missing(cb.bot, ctx, cb.from_user.id, force_recheck=True) if role is None else []
    if chans:
        return await show(cb, ctx.texts.get("force_join_missing") + "\n\n" + ctx.texts.get("force_join"),
                          force_join.markup(ctx, chans))
    await state.clear()
    await send_home(cb, ctx, role)


@fallback.message(F.chat.type == "private")
async def any_message(msg: Message, ctx: AppContext, role: str | None) -> None:
    await show(msg, ctx.texts.get("unknown"), await menu.user_menu(ctx, None, role, msg.from_user.id))
