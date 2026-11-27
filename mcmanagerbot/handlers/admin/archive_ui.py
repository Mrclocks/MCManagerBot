"""Archive chat (private group/channel where every ad is frozen before review/publishing) + health check screen."""
from __future__ import annotations

import re

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc
from ...core.perms import can
from ...services import health
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-archive"), "settings")
group_router = Router(name="admin-setarchive")      # /setarchive is typed inside the group

HELP = ("🗄 <b>گروه / کانال آرشیو</b>\n\n"
        "هر تبلیغ پس از تایید کاربر ابتدا در این گروه/کانال خصوصی ذخیره (فریز) می‌شود و از همان‌جا منتشر می‌شود:\n"
        "• اگر کاربر بعداً پیامش را ویرایش یا پاک کند، چیزی تغییر نمی‌کند (همان چیزی منتشر می‌شود که ادمین دید)\n"
        "• چت کاربر بلافاصله تمیز می‌شود\n"
        "• سابقه‌ی همه‌ی تبلیغ‌ها با شماره سفارش نگه داشته می‌شود\n\n"
        "<b>راه‌اندازی:</b> یک گروه یا کانال خصوصی بسازید، ربات را ادمین کنید (ارسال پیام) و سپس "
        "داخل گروه <code>/setarchive</code> بزنید، یا از دکمه‌ی «تنظیم» یک پیام از کانال فوروارد کنید / آیدی عددی بفرستید.")


async def screen(event, ctx: AppContext) -> None:
    arc = int(ctx.settings.get("archive_chat_id") or 0)
    lines = [HELP, ""]
    if arc:
        problem = await health.chat_problem(event.bot, arc, need_delete=False)
        lines.append(f"📌 آرشیو فعلی: <b>{esc(ctx.settings.get('archive_title') or arc)}</b> (<code>{arc}</code>)")
        lines.append("وضعیت: " + (f"⚠️ {problem}" if problem else "✅ آماده"))
    else:
        lines.append("📌 آرشیو: <i>تنظیم نشده</i> (تبلیغ از چت خود کاربر منتشر می‌شود)")
    rows = [[ab("✏️ تنظیم / تغییر آرشیو", "adm:arc:set")]]
    if arc:
        rows.append([ab("🧪 ارسال پیام تست", "adm:arc:test"), ab("🗑 حذف آرشیو", "adm:arc:del", "danger")])
    rows.append([ab("🔙 بازگشت", "adm:c:pub")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:arc")
async def cb_screen(cb: CallbackQuery, ctx: AppContext) -> None:
    await screen(cb, ctx)


@router.callback_query(F.data == "adm:arc:set")
async def cb_set(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "arc_set", "🗄 یکی از این‌ها را بفرستید:\n"
              "• یک پیام <b>فورواردشده از کانال</b> آرشیو\n• آیدی عددی گروه/کانال (مثل <code>-1001234567890</code>)\n"
              "• یوزرنیم (مثل <code>@my_archive</code>)\n\n"
              "<i>برای گروه خصوصی ساده‌تر است داخل همان گروه <code>/setarchive</code> بزنید.</i>", "adm:arc")


async def save_archive(ctx: AppContext, bot, chat_id: int, title: str, by: int) -> str | None:
    """Validate and store; returns a problem text or None."""
    problem = await health.chat_problem(bot, chat_id, need_delete=False)
    if problem:
        return problem
    try:
        m = await bot.send_message(chat_id, "🗄 این چت به‌عنوان آرشیو تبلیغات ربات ثبت شد.")
        await bot.delete_message(chat_id, m.message_id)
    except TelegramAPIError as e:
        return f"ارسال پیام ممکن نشد ({esc(str(e))[:80]})"
    await ctx.settings.set("archive_chat_id", chat_id)
    await ctx.settings.set("archive_title", title[:80])
    await ctx.audit(by, "archive_set", f"{chat_id} {title}")
    await health.run(bot, ctx, notify=False)
    return None


_USERNAME = re.compile(r"^(?:@|https?://t\.me/|t\.me/)([A-Za-z0-9_]{4,})/?$")


@on_input("arc_set")
async def in_set(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    chat_id, title = None, ""
    origin = msg.forward_origin
    if origin is not None and getattr(origin, "chat", None) is not None:
        chat_id, title = origin.chat.id, origin.chat.title or ""
    elif origin is not None and getattr(origin, "sender_chat", None) is not None:
        chat_id, title = origin.sender_chat.id, origin.sender_chat.title or ""
    else:
        t = (msg.text or "").strip()
        m = _USERNAME.match(t)
        if re.fullmatch(r"-?\d{5,}", t):
            chat_id = int(t)
        elif m:
            try:
                chat = await msg.bot.get_chat("@" + m.group(1))
                chat_id, title = chat.id, chat.title or m.group(1)
            except TelegramAPIError as e:
                return await _bad(msg, ctx, f"چت پیدا نشد ({esc(str(e))[:80]})")
    if chat_id is None or chat_id > 0:
        return await _bad(msg, ctx, "گروه/کانال معتبری پیدا نشد.")
    if not title:
        try:
            title = (await msg.bot.get_chat(chat_id)).title or str(chat_id)
        except TelegramAPIError:
            title = str(chat_id)
    problem = await save_archive(ctx, msg.bot, chat_id, title, msg.from_user.id)
    if problem:
        return await _bad(msg, ctx, problem)
    await flash(msg, "✅ آرشیو ثبت شد.", seconds=8)
    await screen(msg, ctx)


async def _bad(msg: Message, ctx: AppContext, why: str) -> None:
    await flash(msg, f"⚠️ {why}")
    await screen(msg, ctx)


@router.callback_query(F.data == "adm:arc:test")
async def cb_test(cb: CallbackQuery, ctx: AppContext) -> None:
    arc = int(ctx.settings.get("archive_chat_id") or 0)
    if not arc:
        return await screen(cb, ctx)
    try:
        m = await cb.bot.send_message(arc, "🧪 پیام تست ربات تبلیغات")
        await cb.bot.delete_message(arc, m.message_id)
        await cb.answer("✅ ارسال و حذف موفق بود.", show_alert=True)
    except TelegramAPIError as e:
        await cb.answer(f"❌ {str(e)[:150]}", show_alert=True)


@router.callback_query(F.data == "adm:arc:del")
async def cb_del(cb: CallbackQuery, ctx: AppContext) -> None:
    await show(cb, "🗑 آرشیو حذف شود؟ (تبلیغ‌ها دوباره از چت کاربر منتشر می‌شوند؛ پیام‌های داخل آرشیو دست نمی‌خورند)",
               kb([ab("✅ بله", "adm:arc:delok", "danger"), ab("↩️ نه", "adm:arc")]))


@router.callback_query(F.data == "adm:arc:delok")
async def cb_del_ok(cb: CallbackQuery, ctx: AppContext) -> None:
    await ctx.settings.set("archive_chat_id", 0)
    await ctx.settings.set("archive_title", "")
    await ctx.audit(cb.from_user.id, "archive_del")
    await screen(cb, ctx)


@group_router.message(Command("setarchive"), F.chat.type.in_({"supergroup", "group"}))
async def cmd_setarchive(msg: Message, ctx: AppContext, role: str | None) -> None:
    if not can(role, "settings"):
        return
    problem = await save_archive(ctx, msg.bot, msg.chat.id, msg.chat.title or str(msg.chat.id), msg.from_user.id)
    m = await msg.reply("✅ این گروه به‌عنوان آرشیو تبلیغات ثبت شد." if not problem else f"⚠️ {problem}")
    await ctx.cleaner.track(msg.chat.id, m.message_id, "notice", 20)


# ---------------- health check ----------------
@router.callback_query(F.data == "adm:hc")
async def cb_health(cb: CallbackQuery, ctx: AppContext) -> None:
    report = await health.run(cb.bot, ctx, notify=False)
    lines = ["🩺 <b>بررسی دسترسی‌های ربات</b>", ""]
    lines += [f"{'⚠️' if p else '✅'} {esc(label)}" + (f": {p}" if p else "") for label, p in report] or \
             ["<i>هنوز مقصدی ثبت نشده.</i>"]
    hours = ctx.settings.get("health_check_hours")
    lines += ["", f"بررسی خودکار: {'هر ' + str(hours) + ' ساعت' if hours else 'خاموش'} "
                  "(در صورت بروز مشکل به ادمین‌ها خبر داده می‌شود)"]
    await show(cb, "\n".join(lines), kb([ab("🔄 بررسی دوباره", "adm:hc")], [ab("🔙 بازگشت", "adm:c:pub")]))
