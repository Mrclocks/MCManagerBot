"""Where ads are published: groups + topics."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc
from ...core.perms import can
from ...ui import ab, kb, show
from .guards import guard

router = guard(Router(name="admin-destinations"), "settings")
# /settopic is typed inside the group, so it needs its own (group-capable) router
group_router = Router(name="admin-settopic")


async def screen(event, ctx: AppContext) -> None:
    rows = await ctx.db.fetchall("SELECT * FROM destinations ORDER BY id")
    lines = ["📍 <b>مقصد انتشار تبلیغات</b>", "",
             "برای ثبت مقصد: ربات را ادمین گروه کنید (با دسترسی ارسال و حذف پیام) و داخل <b>همان تاپیک</b> "
             "دستور <code>/settopic</code> را بفرستید."]
    if not rows:
        lines.append("\n⚠️ <i>هنوز مقصدی ثبت نشده.</i>")
    buttons = [[ab(f"{'⭐️ ' if r['is_default'] else ''}{'' if r['enabled'] else '🚫 '}{r['name']}",
                   f"adm:dst:{r['id']}")] for r in rows]
    buttons.append([ab("🔙 بازگشت", "adm:c:pub")])
    await show(event, "\n".join(lines), kb(*buttons))


@router.callback_query(F.data == "adm:dst")
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    await screen(cb, ctx)


async def health(bot, row) -> str:
    """Can the bot post and delete there?"""
    try:
        me = await bot.me()
        m = await bot.get_chat_member(row["chat_id"], me.id)
    except TelegramAPIError as e:
        return f"❌ دسترسی به گروه ممکن نیست ({esc(str(e))[:80]})"
    if m.status == "creator":
        return "✅ ربات مالک گروه است"
    if m.status != "administrator":
        return "⚠️ ربات ادمین گروه نیست"
    problems = []
    if getattr(m, "can_delete_messages", False) is not True:
        problems.append("دسترسی «حذف پیام»")
    if getattr(m, "can_manage_topics", None) is False and row["thread_id"]:
        pass  # posting into an existing topic does not need this
    return "✅ دسترسی‌ها کامل است" if not problems else "⚠️ نیاز به: " + "، ".join(problems)


async def item_screen(event, ctx: AppContext, did: int) -> None:
    r = await ctx.db.fetchone("SELECT * FROM destinations WHERE id=?", (did,))
    if not r:
        return await screen(event, ctx)
    status = await health(event.bot, r)
    text = (f"📍 <b>{esc(r['name'])}</b>\nگروه: <code>{r['chat_id']}</code>\n"
            f"تاپیک: <code>{r['thread_id'] or 'General'}</code>\n"
            f"وضعیت: {'✅ فعال' if r['enabled'] else '🚫 غیرفعال'}"
            f"{'  ⭐️ پیش‌فرض' if r['is_default'] else ''}\n\nبررسی ربات: {status}")
    await show(event, text, kb(
        [ab("🧪 ارسال پیام تست", f"adm:dst:{did}:test")],
        [ab("⭐️ پیش‌فرض کن", f"adm:dst:{did}:default"),
         ab("🚫 غیرفعال" if r["enabled"] else "✅ فعال", f"adm:dst:{did}:toggle")],
        [ab("🗑 حذف", f"adm:dst:{did}:del", "danger")], [ab("🔙 بازگشت", "adm:dst")]))


@router.callback_query(F.data.regexp(r"^adm:dst:\d+(:\w+)?$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    did, action = int(parts[2]), (parts[3] if len(parts) > 3 else "")
    r = await ctx.db.fetchone("SELECT * FROM destinations WHERE id=?", (did,))
    if not r:
        return await screen(cb, ctx)
    if action == "toggle":
        await ctx.db.execute("UPDATE destinations SET enabled=1-enabled WHERE id=?", (did,))
    elif action == "default":
        await ctx.db.batch([("UPDATE destinations SET is_default=0", ()),
                            ("UPDATE destinations SET is_default=1, enabled=1 WHERE id=?", (did,))])
    elif action == "test":
        try:
            sent = await cb.bot.send_message(r["chat_id"], "🧪 پیام تست ربات تبلیغات (چند ثانیه‌ی دیگر پاک می‌شود)",
                                             message_thread_id=r["thread_id"])
            await cb.bot.delete_message(r["chat_id"], sent.message_id)
            await cb.answer("✅ ارسال و حذف موفق بود.", show_alert=True)
        except TelegramAPIError as e:
            await cb.answer(f"❌ {str(e)[:150]}", show_alert=True)
        return
    elif action == "del":
        return await show(cb, "🗑 این مقصد حذف شود؟",
                          kb([ab("✅ بله", f"adm:dst:{did}:delok", "danger"), ab("↩️ نه", f"adm:dst:{did}")]))
    elif action == "delok":
        await ctx.db.execute("DELETE FROM destinations WHERE id=?", (did,))
        if r["is_default"]:
            await ctx.db.execute("UPDATE destinations SET is_default=1 WHERE id=(SELECT MIN(id) FROM destinations)")
        return await screen(cb, ctx)
    await item_screen(cb, ctx, did)


@group_router.message(Command("settopic"), F.chat.type.in_({"supergroup", "group"}))
async def cmd_settopic(msg: Message, ctx: AppContext, role: str | None) -> None:
    if not can(role, "settings"):
        return
    thread = msg.message_thread_id if msg.is_topic_message else None
    title = msg.chat.title or str(msg.chat.id)
    name = f"{title} / تاپیک {thread}" if thread else title
    existing = await ctx.db.fetchone("SELECT id FROM destinations WHERE chat_id=? AND thread_id IS ?",
                                     (msg.chat.id, thread))
    async def say(text: str) -> None:
        m = await msg.reply(text)
        await ctx.cleaner.track(msg.chat.id, m.message_id, "notice", 20)
        await ctx.cleaner.drop_input(msg.bot, msg.chat.id, msg.message_id)   # remove the /settopic command too

    if existing:
        await say("این تاپیک از قبل ثبت شده است ✅")
        return
    first = await ctx.db.scalar("SELECT COUNT(*) FROM destinations", default=0) == 0
    await ctx.db.execute("INSERT INTO destinations(name, chat_id, thread_id, is_default) VALUES(?,?,?,?)",
                         (name, msg.chat.id, thread, 1 if first else 0))
    await ctx.audit(msg.from_user.id, "destination_add", name)
    await say("✅ این تاپیک به‌عنوان مقصد انتشار تبلیغات ثبت شد.\nجزئیات و تست: /admin ← 📤 انتشار تبلیغ")
