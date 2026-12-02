"""Edit label / colour / premium-emoji icon of every inline button the bot uses."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.buttons import BTN_DEFS, STYLE_ICON, STYLE_NAME, next_style
from ...core.htmlutil import esc, icon_html, normalize_vars, split_icon, var_lines
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input
from .look_ui import button_back, look_screen, section_of_group, section_screen

router = guard(Router(name="admin-buttons"), "settings")


@router.callback_query(F.data == "adm:ub")
async def cb_groups(cb: CallbackQuery, ctx: AppContext) -> None:
    """Buttons are organised by section in 🎨 appearance."""
    await look_screen(cb, ctx)


@router.callback_query(F.data.startswith("adm:ubg:"))
async def cb_group(cb: CallbackQuery, ctx: AppContext) -> None:
    await section_screen(cb, ctx, section_of_group(cb.data.split(":")[2]))


async def item_screen(event, ctx: AppContext, key: str) -> None:
    d = BTN_DEFS[key]
    b = ctx.buttons
    text = (f"🔘 <b>{esc(d.title)}</b>\n"
            f"متن: {esc(b.label(key))}\n"
            f"رنگ: {STYLE_ICON[b.style(key)]} {STYLE_NAME[b.style(key)]}\n"
            "\n"
            "پیش‌نمایش دکمه 👇")
    base = f"adm:ub:{key}"
    rows = [
        [b.make(key, "adm:noop")],
        [ab("✏️ متن دکمه", f"{base}:label")],
        [ab(f"🎨 رنگ: {STYLE_ICON[b.style(key)]}", f"{base}:style")],
    ]
    if b.is_custom(key):
        rows.append([ab("♻️ بازگشت به پیش‌فرض", f"{base}:reset")])
    rows.append([ab("🔙 بازگشت", button_back(key))])
    await show(event, text, kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ub:\w+$|^adm:ub:\w+:\w+$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    key, action = parts[2], (parts[3] if len(parts) > 3 else "")
    if key not in BTN_DEFS:
        return await cb_groups(cb, ctx)
    back = f"adm:ub:{key}"
    if action == "style":
        await ctx.buttons.set_style(key, next_style(ctx.buttons.style(key)))
    elif action == "reset":
        await ctx.buttons.reset(key)
    elif action == "label":
        d = BTN_DEFS[key]
        codes = ("\n\nشورت‌کدها (با لمس کپی می‌شوند):\n" + var_lines(d.variables)) if d.variables else ""
        return await ask(cb, state, "ub_label", f"✏️ متن جدید دکمه را بفرستید.{codes}\n\n"
                         "<i>ایموجی پریمیوم داخل متن به‌عنوان آیکون دکمه ثبت می‌شود "
                         "(بدون ایموجی پریمیوم، آیکون قبلی برداشته می‌شود).</i>\n\n"
                         "👇 متن فعلی دکمه در پیام زیر است.", back,
                         current=icon_html(ctx.buttons.label(key), ctx.buttons.emoji(key)), key=key)
    await item_screen(cb, ctx, key)


@on_input("ub_label")
async def in_label(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    text, emoji_id = split_icon(msg)
    if text:
        await ctx.buttons.set_label(d["key"], normalize_vars(text)[:60])
        await ctx.buttons.set_emoji(d["key"], emoji_id)
    else:
        await flash(msg, "⚠️ متن خالی است.")
    await item_screen(msg, ctx, d["key"])
