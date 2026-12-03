"""Database backup delivered to the owner inside Telegram."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.types import BufferedInputFile, CallbackQuery

from ...context import AppContext
from ...services.backup import TOO_LARGE, make_backup_bytes
from ...ui import ab, flash, kb, show
from .guards import guard

router = guard(Router(name="admin-backup"), "backup")


async def screen(event, ctx: AppContext) -> None:
    auto = ctx.settings.get("backup_daily")
    await show(event, "💾 <b>بکاپ</b>\n\nفایل دیتابیس شامل همه‌ی گفتگوها، پرداخت‌ها، کاربران و تنظیمات است. "
                      "آن را جای امن نگه دارید.\n\n"
                      f"ارسال خودکار روزانه به مالک: {'🟢 روشن' if auto else '⚪️ خاموش'}\n\n"
                      "<i>بازگردانی روی سرور: <code>sudo mcmanagerbot restore فایل.db</code></i>",
               kb([ab("💾 بکاپ همین الان", "adm:bk:now")],
                  [ab("⚪️ خاموش کردن ارسال روزانه" if auto else "🟢 روشن کردن ارسال روزانه", "adm:bk:auto")],
                  [ab("🔙 بازگشت", "adm:c:sys")]))


@router.callback_query(F.data == "adm:bk")
async def cb_bk(cb: CallbackQuery, ctx: AppContext) -> None:
    await screen(cb, ctx)


@router.callback_query(F.data == "adm:bk:auto")
async def cb_auto(cb: CallbackQuery, ctx: AppContext) -> None:
    await ctx.settings.toggle("backup_daily")
    await screen(cb, ctx)


@router.callback_query(F.data == "adm:bk:now")
async def cb_now(cb: CallbackQuery, ctx: AppContext) -> None:
    data, name = await make_backup_bytes(ctx)
    if data is None:
        return await flash(cb.message, TOO_LARGE, seconds=30) if cb.message else None
    await cb.bot.send_document(cb.from_user.id, BufferedInputFile(data, name), caption="💾 بکاپ دیتابیس")
    await ctx.audit(cb.from_user.id, "backup_download")
