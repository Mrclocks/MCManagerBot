"""🛡 Ready-made profiles: a whole set of protection settings in one tap (captcha, flood, locks, warnings, newcomers).

They never touch the banned-word list, the texts (welcome, rules...) or the log channel. Applying one is a single
settings change, so it is in the group's 📜 history and ↩️ takes it back.

A new group's intro message offers them as buttons (group admins only)."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from ..context import AppContext
from .common import groups, is_admin

router = Router(name="group-profiles")

# name -> (title, one-line description, settings)
PROFILES: dict[str, tuple[str, str, dict]] = {
    "open": ("🌱 آزاد", "بدون کپچا، فلود و قفل؛ فقط اخطار. برای گروه‌های کوچک و آشنا.", {
        "captcha_on": False,
        "flood_limit": 0,
        "locks": [],
        "warn_limit": 5, "warn_mode": "mute", "warn_time": 86400,
        "newbie_time": 0,
    }),
    "normal": ("⚖️ معمولی", "کپچا، ضد فلود ملایم، قفل لینک و یک ساعت محدودیت عضو جدید. برای بیشتر گروه‌ها.", {
        "captcha_on": True, "captcha_time": 180,
        "flood_limit": 7, "flood_mode": "mute", "flood_time": 3600,
        "locks": ["link"],
        "warn_limit": 4, "warn_mode": "mute", "warn_time": 86400,
        "newbie_time": 3600,
    }),
    "strict": ("🔒 سخت‌گیر", "کپچای کوتاه، فلود سخت، قفل لینک و فوروارد و ربات و هویت کانال، بن با ۳ اخطار.", {
        "captcha_on": True, "captcha_time": 120,
        "flood_limit": 5, "flood_mode": "mute", "flood_time": 86400,
        "locks": ["link", "forward", "bots", "channel"],
        "warn_limit": 3, "warn_mode": "ban", "warn_time": 0,
        "newbie_time": 86400,
    }),
}


def changes(conf: dict, name: str) -> dict:
    """The settings a profile would change in this group (only those that differ)."""
    return {k: v for k, v in PROFILES[name][2].items() if conf.get(k) != v}


def matching(conf: dict) -> str | None:
    """The profile the group's settings are exactly at, if any."""
    return next((n for n in PROFILES if not changes(conf, n)), None)


async def apply(ctx: AppContext, chat_id: int, name: str) -> int:
    """Put the profile on; returns how many settings changed."""
    new = changes(await groups(ctx).conf(chat_id), name)
    if new:
        await groups(ctx).set(chat_id, **new)
    return len(new)


def intro_markup() -> InlineKeyboardMarkup:
    """Under the new group's intro: pick a profile now (group admins only)."""
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=title, callback_data=f"gp:{n}")
                                                  for n, (title, _, _) in PROFILES.items()]])


def intro_hint() -> str:
    return "\n\n⚡️ <b>راه‌اندازی سریع</b> (فقط مدیران گروه):\n" + "\n".join(
        f"{title} — {desc}" for title, desc, _ in PROFILES.values())


@router.callback_query(F.data.regexp(r"^gp:(open|normal|strict)$"))
async def cb_profile(cb: CallbackQuery, ctx: AppContext) -> None:
    chat_id = cb.message.chat.id if cb.message else 0
    if not await is_admin(cb.bot, chat_id, cb.from_user.id, "can_change_info"):
        await cb.answer("⛔️ فقط مدیران گروه می‌توانند تنظیمات را عوض کنند.", show_alert=True)
        return
    name = cb.data.split(":")[1]
    n = await apply(ctx, chat_id, name)
    await ctx.audit(cb.from_user.id, "group_profile", f"{chat_id} {name}")
    title = PROFILES[name][0]
    await cb.answer(f"✅ پروفایل {title} فعال شد ({n} تغییر).", show_alert=True)
    try:                                   # the choice is made: the buttons go, the message says which one
        await cb.message.edit_text(cb.message.html_text.split("\n\n⚡️")[0] +
                                   f"\n\n✅ پروفایل <b>{title}</b> فعال شد. جزئیات و تغییرها: /settings",
                                   reply_markup=None)
    except TelegramAPIError:
        pass
