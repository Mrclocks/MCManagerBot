"""Telegram command list (the "Menu" button next to the input field), in Persian and English."""
from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat, BotCommandScopeDefault,
                           MenuButtonCommands)

from .core.i18n_en import COMMANDS_EN

log = logging.getLogger("mcmanagerbot.commands")

COMMANDS_FA = {
    "start": "🏠 منوی اصلی ربات",
    "feature": "💡 درخواست فیچر",
    "bug": "🐞 گزارش باگ",
    "pm": "✉️ پیام شخصی به MrClock",
    "donate": "💝 دونیت",
    "mytickets": "📨 پیام‌های من و وضعیت آن‌ها",
    "help": "❓ راهنمای استفاده از ربات",
    "language": "🌐 تغییر زبان",
    "cancel": "✖️ لغو عملیات جاری و بازگشت به منو",
}
ADMIN_FA = {"admin": "🛠 پنل مدیریت (پیام‌ها، پرداخت‌ها، تنظیمات)"}
ADMIN_EN = {"admin": "🛠 Admin panel (messages, payments, settings)"}


def _cmds(table: dict[str, str]) -> list[BotCommand]:
    return [BotCommand(command=c, description=d) for c, d in table.items()]


def user_commands(lang: str) -> list[BotCommand]:
    return _cmds(COMMANDS_EN if lang == "en" else COMMANDS_FA)


def admin_commands(lang: str) -> list[BotCommand]:
    return _cmds({**(COMMANDS_EN if lang == "en" else COMMANDS_FA), **(ADMIN_EN if lang == "en" else ADMIN_FA)})


async def apply_defaults(bot: Bot) -> None:
    """Defaults for everyone: Persian, and English for Telegram clients in English. Plus the 'Menu' button."""
    for scope in (BotCommandScopeDefault(), BotCommandScopeAllPrivateChats()):
        await bot.set_my_commands(user_commands("fa"), scope=scope)
        await bot.set_my_commands(user_commands("en"), scope=scope, language_code="en")
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())


async def set_for_user(bot: Bot, user_id: int, lang: str, is_admin: bool = False) -> None:
    """This person's own command list, in the language they chose (admins also get /admin)."""
    cmds = admin_commands(lang) if is_admin else user_commands(lang)
    try:
        await bot.set_my_commands(cmds, scope=BotCommandScopeChat(chat_id=user_id))
    except TelegramAPIError as e:      # the person may not have started the bot yet
        log.debug("cannot set commands for %s: %s", user_id, e)


async def set_for_admin(bot: Bot, user_id: int, lang: str = "fa") -> None:
    await set_for_user(bot, user_id, lang, True)


async def reset_for_user(bot: Bot, user_id: int, lang: str = "fa") -> None:
    """An admin was removed: back to the ordinary command list."""
    await set_for_user(bot, user_id, lang, False)
