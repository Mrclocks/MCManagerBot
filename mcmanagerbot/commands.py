"""Telegram command list (the "Menu" button next to the input field)."""
from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (BotCommand, BotCommandScopeAllChatAdministrators, BotCommandScopeAllGroupChats,
                           BotCommandScopeAllPrivateChats, BotCommandScopeChat, BotCommandScopeChatMember,
                           BotCommandScopeDefault,
                           MenuButtonCommands)

log = logging.getLogger("mcmanagerbot.commands")

COMMANDS_FA = {
    "start": "🏠 منوی اصلی ربات",
    "feature": "💡 درخواست فیچر",
    "bug": "🐞 گزارش باگ",
    "pm": "✉️ پیام شخصی به MrClock",
    "donate": "💝 دونیت",
    "mytickets": "📨 پیام‌های من و وضعیت آن‌ها",
    "help": "❓ راهنمای استفاده از ربات",
    "cancel": "✖️ لغو عملیات جاری و بازگشت به منو",
}
# groups: commands members can use (not listed for them) and the list the group's admins see
GROUP_FA = {
    "ask": "🧠 سؤال از داکیومنت (یا ریپلای روی سؤال کسی)",
    "rules": "📜 قوانین گروه",
    "notes": "⚡️ پاسخ‌های سریع",
    "warns": "⚠️ اخطارهای من / کاربر",
    "report": "🚨 گزارش پیام به مدیران (ریپلای)",
    "id": "🆔 آیدی",
    "help": "❓ راهنمای دستورهای گروه",
}
GROUP_ADMIN_FA = {
    "ban": "🚫 مسدود کردن (ریپلای / یوزرنیم)",
    "tban": "⏳ مسدود موقت، مثلاً 1d",
    "unban": "✅ رفع مسدودی",
    "mute": "🔇 بی‌صدا کردن",
    "tmute": "⏳ بی‌صدا موقت، مثلاً 2h",
    "unmute": "🔊 رفع بی‌صدایی",
    "kick": "👢 اخراج",
    "promote": "🛡 مدیر کردن با دسترسی محدود (ریپلای)",
    "demote": "♻️ برداشتن مدیریت (ریپلای)",
    "warn": "⚠️ اخطار",
    "unwarn": "↩️ حذف آخرین اخطار",
    "del": "🗑 حذف پیام (ریپلای)",
    "purge": "🧹 حذف پیام‌ها از ریپلای تا اینجا",
    "pin": "📌 سنجاق (ریپلای)",
    "lock": "🔒 قفل نوع پیام",
    "unlock": "🔓 باز کردن قفل",
    "approve": "✅ کاربر مورد اعتماد (معاف از قفل‌ها)",
    "unapprove": "♻️ برداشتن مورد اعتماد",
    "settings": "⚙️ تنظیمات گروه",
    "setlog": "📒 کانال گزارش مدیریت (@کانال)",
    "copysettings": "📋 کپی تنظیمات از گروه دیگر (آیدی)",
    **GROUP_FA,
}
# in a limited admin's menu when their permissions open them (not in the ordinary admins' list)
GROUP_MOD_FA = {
    "unpin": "📌 برداشتن سنجاق",
    "addblocklist": "🔞 افزودن کلمه‌ی ممنوع",
    "rmblocklist": "🔞 حذف کلمه‌ی ممنوع",
    "allowlink": "🔗 لینک مجاز",
    "setflood": "🌊 تنظیم ضد فلود",
    "captcha": "🤖 کپچا (on / off)",
    "setwarnlimit": "⚠️ سقف اخطار",
    "setwelcome": "👋 متن خوش‌آمد",
    "setrules": "📜 متن قوانین",
    "save": "⚡️ ساخت پاسخ سریع (#نام)",
    "filter": "⚡️ ساخت پاسخ خودکار برای کلمه",
    "teach": "🧠 تصحیح جواب هوش مصنوعی (ریپلای)",
}
ADMIN_FA = {"admin": "🛠 پنل مدیریت (پیام‌ها، پرداخت‌ها، تنظیمات)", "inbox": "📥 صندوق گفتگوها و پرداخت‌های منتظر"}


def _cmds(table: dict[str, str]) -> list[BotCommand]:
    return [BotCommand(command=c, description=d) for c, d in table.items()]


def user_commands() -> list[BotCommand]:
    return _cmds(COMMANDS_FA)


def admin_commands() -> list[BotCommand]:
    return _cmds({**COMMANDS_FA, **ADMIN_FA})


async def set_for_mod(bot: Bot, chat_id: int, user_id: int, allowed: set[str] | None) -> None:
    """A limited admin's own "/" list in that group: only the commands in `allowed`, besides what every member has.
    None: their own list is removed (what the group shows its admins / members applies again)."""
    scope = BotCommandScopeChatMember(chat_id=chat_id, user_id=user_id)
    try:
        if allowed is None:
            await bot.delete_my_commands(scope=scope)
            return
        table = {**GROUP_ADMIN_FA, **GROUP_MOD_FA}
        table = {name: d for name, d in table.items() if name in allowed or name in GROUP_FA or name == "settings"}
        await bot.set_my_commands(_cmds(table), scope=scope)
    except TelegramAPIError as e:      # only the menu: the permissions themselves are checked at each command
        log.warning("cannot set the commands of %s in %s: %s", user_id, chat_id, e)


async def apply_defaults(bot: Bot) -> None:
    """Defaults for everyone, plus the 'Menu' button."""
    await bot.set_my_commands(user_commands(), scope=BotCommandScopeAllPrivateChats())
    # in groups only the group's admins get a command list: ordinary members see none (the default scope is what
    # Telegram falls back to for them, so it must be empty too)
    for scope in (BotCommandScopeAllGroupChats(), BotCommandScopeDefault()):
        await bot.delete_my_commands(scope=scope)
    await bot.set_my_commands(_cmds(GROUP_ADMIN_FA), scope=BotCommandScopeAllChatAdministrators())
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())


async def set_for_user(bot: Bot, user_id: int, is_admin: bool = False) -> None:
    """This person's own command list (admins also get /admin)."""
    cmds = admin_commands() if is_admin else user_commands()
    try:
        await bot.set_my_commands(cmds, scope=BotCommandScopeChat(chat_id=user_id))
    except TelegramAPIError as e:      # the person may not have started the bot yet
        log.debug("cannot set commands for %s: %s", user_id, e)


async def set_for_admin(bot: Bot, user_id: int) -> None:
    await set_for_user(bot, user_id, True)


async def reset_for_user(bot: Bot, user_id: int) -> None:
    """An admin was removed: back to the ordinary command list."""
    await set_for_user(bot, user_id, False)
