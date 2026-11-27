"""Language selection: asked on the very first visit (before the menu), changeable later with /language."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message

from .. import commands
from ..context import AppContext
from ..core import i18n
from ..services import force_join
from ..ui import kb, show
from .start import send_home

router = Router(name="lang")

PICK_TEXT = "🌐 <b>Please choose your language</b>\nلطفاً زبان خود را انتخاب کنید"


async def picker(event: Message | CallbackQuery, ctx: AppContext, chosen: str | None = None) -> None:
    buttons = [[InlineKeyboardButton(text=("✅ " if code == chosen else "") + name, callback_data=f"lang:set:{code}")
                for code, name in i18n.LANGS.items()]]
    if chosen:                                   # changing the language later: allow going back
        buttons.append([ctx.buttons.make("home", "menu:home")])
    await show(event, PICK_TEXT, kb(*buttons))


@router.message(Command("language"))
async def cmd_language(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    await picker(msg, ctx, await ctx.get_lang(msg.from_user.id))


@router.callback_query(F.data == "lang:open")
async def cb_open(cb: CallbackQuery, ctx: AppContext) -> None:
    await picker(cb, ctx, await ctx.get_lang(cb.from_user.id))


@router.callback_query(F.data.regexp(r"^lang:set:[a-z]{2}$"))
async def cb_set(cb: CallbackQuery, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    code = cb.data.split(":")[2]
    if code not in i18n.LANGS:
        return
    await state.clear()
    await ctx.set_lang(cb.from_user.id, code)
    with i18n.lang_ctx(code):                    # everything below already speaks the new language
        await commands.set_for_user(cb.bot, cb.from_user.id, code, role is not None)
        chans = await force_join.missing(cb.bot, ctx, cb.from_user.id) if role is None else []
        if chans:                                # the language is set; the channel comes before the menu
            return await show(cb, ctx.texts.get("force_join"), force_join.markup(ctx, chans))
        await send_home(cb, ctx, role)           # main menu in the chosen language
