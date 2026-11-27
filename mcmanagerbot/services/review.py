"""Admin review cards for orders (sent to every admin who may approve)."""
from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from aiogram.types import InlineKeyboardMarkup

from ..context import AppContext
from ..core import jdate
from ..core.htmlutil import esc
from ..core.utils import fmt_num, fmt_usd
from ..ui import ab, kb
from .orders import STATUS_NAMES

log = logging.getLogger("mcmanagerbot.review")


def review_markup(oid: int) -> InlineKeyboardMarkup:
    return kb([ab("✅ تایید", f"ord:ok:{oid}", "success"), ab("❌ رد", f"ord:no:{oid}", "danger")],
              [ab("✏️ تغییر تعداد روز", f"ord:days:{oid}")])


async def card(ctx: AppContext, o, status_line: str = "", with_receipt: bool = True, limit: int | None = None) -> str:
    u = await ctx.db.fetchone("SELECT * FROM users WHERE id=?", (o["user_id"],))
    who = esc(u["first_name"] or o["user_id"]) if u else str(o["user_id"])
    if u and u["username"]:
        who += f" (@{esc(u['username'])})"
    lines = [f"📥 <b>سفارش #{o['id']}</b>  {STATUS_NAMES.get(o['status'], o['status'])}",
             f"👤 {who} — <code>{o['user_id']}</code>",
             f"⏱ مدت: <b>{o['days']} روز</b>",
             f"💰 مبلغ: <b>{fmt_usd(o['total'])}</b>"
             + (f" (تخفیف {fmt_num(o['discount_percent'])}٪)" if o["discount_percent"] else ""),
             f"🕒 ثبت: {jdate.fmt(o['created_at'], ctx.tz)}"]
    if with_receipt and o["receipt_kind"]:
        if o["receipt_kind"] == "text":
            lines.append(f"🧾 رسید: <code>{esc((o['receipt_text'] or '')[:300])}</code>")
        else:
            lines.append("🧾 رسید: (تصویر/فایل پیوست)"
                         + (f"\n💬 {esc(o['receipt_text'][:200])}" if o["receipt_text"] else ""))
    if o["verify_note"]:
        icon = {"ok": "✅", "fail": "❌", "pending": "⏳", "error": "⚠️", "check": "🔎"}.get(o["verify_status"], "ℹ️")
        lines.append(f"🔗 بلاکچین: {icon} {esc(o['verify_note'].lstrip('✅ '))}")
    if o["txid"]:
        from .orders import txid_conflict
        other = await txid_conflict(ctx, o["id"], o["txid"])
        if other:
            lines.append(f"⛔️ <b>این TXID قبلاً در سفارش #{other} ثبت شده!</b>")
    if o["receipt_key"]:
        dup = await ctx.db.fetchone(
            "SELECT id FROM orders WHERE receipt_key=? AND id<>? AND status NOT IN ('rejected','cancelled') LIMIT 1",
            (o["receipt_key"], o["id"]))
        if dup:
            lines.append(f"⚠️ <b>رسید تکراری!</b> مشابه سفارش #{dup['id']}")
    if status_line:
        lines += ["", status_line]
    text = "\n".join(lines)
    return text[:limit] if limit else text


async def notify_admins(bot: Bot, ctx: AppContext, order_id: int) -> int:
    o = await ctx.db.fetchone("SELECT * FROM orders WHERE id=?", (order_id,))
    sent = 0
    for admin_id in await ctx.admin_ids("orders"):
        try:
            if o["receipt_kind"] == "photo":
                m = await bot.send_photo(admin_id, o["receipt_file_id"], caption=await card(ctx, o, limit=1000),
                                         reply_markup=review_markup(order_id))
            elif o["receipt_kind"] == "document":
                m = await bot.send_document(admin_id, o["receipt_file_id"], caption=await card(ctx, o, limit=1000),
                                            reply_markup=review_markup(order_id))
            else:
                m = await bot.send_message(admin_id, await card(ctx, o), reply_markup=review_markup(order_id))
        except (TelegramForbiddenError, TelegramAPIError) as e:
            log.warning("cannot notify admin %s: %s", admin_id, e)
            continue
        await ctx.db.execute(
            "INSERT OR REPLACE INTO order_notifs(order_id, admin_id, message_id, is_photo) VALUES(?,?,?,?)",
            (order_id, admin_id, m.message_id, 0 if o["receipt_kind"] == "text" else 1))
        await ctx.cleaner.track(admin_id, m.message_id, "card", None, order_id)
        sent += 1
    return sent


def ad_markup(oid: int, rev: int = 0) -> InlineKeyboardMarkup:
    return kb([ab("📤 انتشار", f"ord:pub:{oid}:{rev}", "success"), ab("✏️ نیاز به اصلاح", f"ord:adno:{oid}", "danger")])


async def notify_ad(bot: Bot, ctx: AppContext, order_id: int, edited: bool = False) -> int:
    """Manual publish mode: show every admin the buyer's ad with publish / reject buttons."""
    o = await ctx.db.fetchone("SELECT * FROM orders WHERE id=?", (order_id,))
    src = await ctx.db.fetchall("SELECT * FROM ad_sources WHERE order_id=? ORDER BY message_id", (order_id,))
    head = ((f"✏️ <b>کاربر تبلیغ سفارش #{order_id} را ویرایش کرد</b> — نسخه‌ی جدید بالا 👆\n"
             "دکمه‌های پیش‌نمایش قبلی دیگر کار نمی‌کنند.\n") if edited else
            f"👀 <b>تبلیغ سفارش #{order_id}</b> منتظر بررسی است\n") + \
        f"⏱ مدت: {o['days']} روز — {fmt_usd(o['total'])}\nپیام‌های تبلیغ در بالا ارسال شده‌اند 👆"
    sent = 0
    for admin_id in await ctx.admin_ids("orders"):
        try:
            if src:
                for m in await bot.forward_messages(admin_id, src[0]["chat_id"], [s["message_id"] for s in src]):
                    await ctx.cleaner.track(admin_id, m.message_id, "card", None, order_id)
            m = await bot.send_message(admin_id, head, reply_markup=ad_markup(order_id, o["ad_rev"]))
            await ctx.cleaner.track(admin_id, m.message_id, "card", None, order_id)
            sent += 1
        except TelegramAPIError as e:
            log.warning("cannot send ad preview to admin %s: %s", admin_id, e)
    return sent


async def refresh_cards(bot: Bot, ctx: AppContext, order_id: int, status_line: str = "", final: bool = False) -> None:
    """Re-render the card on every admin's chat; drop the buttons once the order is decided."""
    o = await ctx.db.fetchone("SELECT * FROM orders WHERE id=?", (order_id,))
    if final:
        await ctx.cleaner.finalize_order(order_id)
    markup = None if final else review_markup(order_id)
    for n in await ctx.db.fetchall("SELECT * FROM order_notifs WHERE order_id=?", (order_id,)):
        try:
            if n["is_photo"]:
                await bot.edit_message_caption(chat_id=n["admin_id"], message_id=n["message_id"],
                                               caption=await card(ctx, o, status_line, limit=1000), reply_markup=markup)
            else:
                await bot.edit_message_text(await card(ctx, o, status_line), chat_id=n["admin_id"],
                                            message_id=n["message_id"], reply_markup=markup)
        except TelegramAPIError as e:
            if "not modified" not in str(e):
                log.debug("card refresh failed for %s: %s", n["admin_id"], e)
