from __future__ import annotations

import hmac

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from .. import menu
from ..context import AppContext
from ..core import i18n
from ..core.htmlutil import esc
from ..ui import kb, show

router = Router(name="start")
fallback = Router(name="fallback")


async def send_home(event: Message | CallbackQuery, ctx: AppContext, role: str | None) -> None:
    user = event.from_user
    text = ctx.texts.get("start", name=user.full_name)
    await show(event, text, await menu.user_menu(ctx, None, role))


@router.message(Command("start"))
async def cmd_start(msg: Message, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    await state.clear()
    await send_home(msg, ctx, role)


@router.message(Command("cancel"))
async def cmd_cancel(msg: Message, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    await state.clear()
    await send_home(msg, ctx, role)


@router.message(Command("help"))
async def cmd_help(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    await show(msg, ctx.texts.get("help"), kb([ctx.buttons.make("home", "menu:home")]))


@router.message(Command("ads"))
async def cmd_ads(msg: Message, ctx: AppContext, state: FSMContext, role: str | None) -> None:
    from .ads import start_screen
    await state.clear()
    await start_screen(msg, ctx, role)


@router.message(Command("support"))
async def cmd_support(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    from .support import open_flow
    await open_flow(msg, ctx, state, "support")


@router.message(Command("myorders"))
async def cmd_myorders(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    from ..core import jdate
    from ..services.orders import status_name
    await state.clear()
    lang = i18n.current()
    rows = await ctx.db.fetchall("SELECT o.*, p.expires_at FROM orders o LEFT JOIN publications p "
                                 "ON p.order_id=o.id AND p.deleted_at IS NULL WHERE o.user_id=? "
                                 "ORDER BY o.id DESC LIMIT 10", (msg.from_user.id,))
    if not rows:
        await show(msg, ctx.texts.get("my_orders_empty"), kb([ctx.buttons.make("home", "menu:home")]))
        return
    lines, buttons = [ctx.texts.get("my_orders_title"), ""], []
    for o in rows:
        line = i18n.tr("order_line", id=o["id"], days=o["days"], total=f"{o['total']:g}",
                       status=status_name(o["status"]))
        if o["status"] == "active" and o["expires_at"]:
            line += i18n.tr("until", end=jdate.fmt(o["expires_at"], ctx.tz, lang=lang))
        lines.append(line)
        if o["status"] == "awaiting_ad":
            buttons.append([ctx.buttons.make("send_ad", f"ads:ad:{o['id']}")])
        elif o["status"] in ("awaiting_payment", "awaiting_receipt", "rejected"):
            buttons.append([ctx.buttons.make("pay_done", f"ads:inv:{o['id']}").model_copy(
                update={"text": i18n.tr("continue_pay", id=o["id"])})])
    buttons.append([ctx.buttons.make("home", "menu:home")])
    await show(msg, "\n".join(lines), kb(*buttons))


@router.message(Command("claim"))
async def cmd_claim(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    """First-run helper: whoever knows CLAIM_CODE becomes owner (only while no owner exists)."""
    code = ctx.config.claim_code
    has_owner = await ctx.db.scalar("SELECT 1 FROM admins WHERE role='owner' LIMIT 1")
    if not code or has_owner or not command.args or not hmac.compare_digest(command.args.strip(), code):
        return  # silently ignore - don't reveal that the command exists
    import time
    await ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'owner', ?)",
                         (msg.from_user.id, int(time.time())))
    await ctx.audit(msg.from_user.id, "claim_owner")
    await show(msg, "👑 شما به‌عنوان مالک ربات ثبت شدید.\nبرای ورود به پنل: /admin")


@router.callback_query(F.data == "menu:home")
async def cb_home(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    await state.clear()
    await send_home(cb, ctx, role)


@router.callback_query(F.data.startswith("menu:i:"))
async def cb_item(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    await state.clear()
    item_id = int(cb.data.split(":")[2])
    row = await ctx.db.fetchone("SELECT * FROM menu_items WHERE id=? AND enabled=1", (item_id,))
    if not row:
        await cb.answer(i18n.tr("option_gone"), show_alert=True)
        return
    if row["kind"] == "submenu":
        await show(cb, ctx.texts.get("menu_title"), await menu.user_menu(ctx, item_id, role))
    elif row["kind"] == "text":
        back = kb([ctx.buttons.make("back", f"menu:i:{row['parent_id']}" if row["parent_id"] else "menu:home"),
                   ctx.buttons.make("home", "menu:home")])
        text = (row["payload_en"] if i18n.current() == "en" and row["payload_en"] else None) or row["payload"] or "—"
        await show(cb, text, back)


@fallback.message(F.chat.type == "private")
async def any_message(msg: Message, ctx: AppContext, role: str | None) -> None:
    await show(msg, ctx.texts.get("unknown"), await menu.user_menu(ctx, None, role))
