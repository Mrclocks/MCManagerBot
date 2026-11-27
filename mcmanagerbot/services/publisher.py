"""Freezing ads (archive snapshot), publishing them into the destination topic and removing them when time is up."""
from __future__ import annotations

import json
import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from ..context import AppContext
from ..core import jdate
from ..core.htmlutil import esc
from ..ui import ab, kb, send
from . import orders

log = logging.getLogger("mcmanagerbot.publisher")

MAX_ATTEMPTS = 5


class AdMissing(Exception):
    """The buyer's ad messages no longer exist (deleted before they were frozen / published)."""


def _is_protected(err: Exception) -> bool:
    s = str(err).lower()
    return "protected" in s or "can't be forwarded" in s or "forwards_restricted" in s


def archive_id(ctx: AppContext) -> int:
    return int(ctx.settings.get("archive_chat_id") or 0)


def is_archive(ctx: AppContext, chat_id: int) -> bool:
    return bool(archive_id(ctx)) and chat_id == archive_id(ctx)


async def _send_messages(bot: Bot, mode: str, chat_id: int, thread_id: int | None, src_chat: int,
                         ids: list[int]) -> tuple[str, list[int]]:
    """Returns (mode actually used, new message ids). Forward falls back to copy for protected content."""
    kw = dict(chat_id=chat_id, from_chat_id=src_chat, message_ids=ids, message_thread_id=thread_id)
    if mode == "forward":
        try:
            res = await bot.forward_messages(**kw)
            return "forward", [m.message_id for m in res]
        except TelegramBadRequest as e:
            if not _is_protected(e):
                raise
            log.info("forward blocked (protected content) - copying instead")
    res = await bot.copy_messages(**kw)
    return "copy", [m.message_id for m in res]


async def notify_admins(bot: Bot, ctx: AppContext, text: str, markup=None, *, important: bool = False,
                        perm: str = "orders") -> None:
    for admin in await ctx.admin_ids(perm):
        await send(bot, admin, text, markup, kind="keep" if important else "notice",
                   ttl=None if important else 86400)


async def snapshot(bot: Bot, ctx: AppContext, order_id: int) -> None:
    """Freeze the ad: forward the buyer's messages into the private archive chat and publish from there later.

    After this, editing or deleting the original messages changes nothing (admins approve exactly what gets
    published), the buyer's chat can be tidied right away, and every ad stays on record in the archive.
    Without an archive (or if it is unreachable) the ad keeps living in the buyer's chat (old behaviour).
    Raises AdMissing if the buyer already deleted the messages."""
    arc = archive_id(ctx)
    src = await ctx.db.fetchall("SELECT * FROM ad_sources WHERE order_id=? ORDER BY message_id", (order_id,))
    if not arc or not src or src[0]["chat_id"] == arc:
        return
    o = await orders.get(ctx, order_id)
    u = await ctx.db.fetchone("SELECT first_name, username FROM users WHERE id=?", (o["user_id"],))
    who = esc(u["first_name"] if u else o["user_id"]) + (f" (@{esc(u['username'])})" if u and u["username"] else "")
    ids = [s["message_id"] for s in src]
    try:
        await bot.send_message(arc, f"🗂 <b>سفارش #{order_id}</b> — {who} — <code>{o['user_id']}</code>\n"
                                    f"⏱ {o['days']} روز — {o['total']:g}$")
        _, new_ids = await _send_messages(bot, "forward", arc, None, src[0]["chat_id"], ids)
    except TelegramAPIError as e:
        log.warning("archive snapshot of #%s failed: %s", order_id, e)
        await notify_admins(bot, ctx, f"⚠️ ذخیره‌ی تبلیغ سفارش #{order_id} در گروه آرشیو ممکن نشد: "
                                      f"<code>{esc(str(e)[:150])}</code>\nتبلیغ از چت کاربر منتشر می‌شود. "
                                      "دسترسی ربات در آرشیو را بررسی کنید (پنل ← انتشار تبلیغ ← آرشیو).",
                            perm="settings")
        return
    if not new_ids:
        raise AdMissing()
    await ctx.db.batch([("DELETE FROM ad_sources WHERE order_id=?", (order_id,))] + [
        ("INSERT INTO ad_sources(order_id, chat_id, message_id) VALUES(?,?,?)", (order_id, arc, m)) for m in new_ids])
    await ctx.cleaner.delete_now(bot, src[0]["chat_id"], ids)      # the buyer's copies are not needed any more


async def drop_sources(bot: Bot, ctx: AppContext, order_id: int) -> None:
    """Forget an order's ad messages; tidy them out of the buyer's chat (the archive keeps its copies)."""
    rows = await ctx.db.fetchall("SELECT chat_id, message_id FROM ad_sources WHERE order_id=?", (order_id,))
    await ctx.db.execute("DELETE FROM ad_sources WHERE order_id=?", (order_id,))
    if rows and not is_archive(ctx, rows[0]["chat_id"]):
        await ctx.cleaner.delete_now(bot, rows[0]["chat_id"], [r["message_id"] for r in rows])


async def ad_missing(bot: Bot, ctx: AppContext, o, from_state: str, notify: bool = True) -> None:
    """The ad vanished: send the order back to "send your ad" and tell the buyer (and admins)."""
    oid = o["id"]
    if not await orders.transition(ctx, oid, (from_state,), "awaiting_ad", attempts=0, last_error=None, nudged=0):
        return
    await ctx.db.execute("DELETE FROM ad_sources WHERE order_id=?", (oid,))
    if notify:
        async with ctx.speak(o["user_id"]):
            await send(bot, o["user_id"], ctx.texts.get("ads_missing", order_id=oid),
                       kb([ctx.buttons.make("send_ad", f"ads:ad:{oid}")]), kind="action", order_id=oid)
    await notify_admins(bot, ctx, f"ℹ️ پیام‌های تبلیغ سفارش #{oid} پیدا نشد؛ از کاربر خواسته شد دوباره بفرستد.")


async def publish(bot: Bot, ctx: AppContext, order_id: int, *, claimed: bool = False, notify_user: bool = True) -> bool:
    """Publish a ready order. Safe against double publishing (atomic claim ad_ready -> publishing);
    `claimed=True` means the caller already moved the order to "publishing"."""
    if not claimed and not await orders.transition(ctx, order_id, ("ad_ready",), "publishing"):
        return False
    o = await orders.get(ctx, order_id)
    dest = None
    if o["destination_id"]:
        dest = await ctx.db.fetchone("SELECT * FROM destinations WHERE id=? AND enabled=1", (o["destination_id"],))
    dest = dest or await ctx.db.fetchone("SELECT * FROM destinations WHERE enabled=1 ORDER BY is_default DESC, id LIMIT 1")
    sources = await ctx.db.fetchall("SELECT * FROM ad_sources WHERE order_id=? ORDER BY message_id", (order_id,))
    try:
        if dest is None:
            raise RuntimeError("هیچ مقصد انتشار فعالی وجود ندارد")
        if not sources:
            raise AdMissing()
        used, ids = await _send_messages(bot, ctx.settings.get("publish_mode"), dest["chat_id"], dest["thread_id"],
                                         sources[0]["chat_id"], [s["message_id"] for s in sources])
        if not ids:                     # Telegram silently skips messages that no longer exist
            raise AdMissing()
    except AdMissing:
        await ad_missing(bot, ctx, o, "publishing", notify=notify_user)
        return False
    except TelegramRetryAfter as e:
        await _fail(bot, ctx, o, f"محدودیت تلگرام؛ {e.retry_after} ثانیه صبر می‌کنیم", soft=True)
        return False
    except (TelegramAPIError, RuntimeError) as e:
        await _fail(bot, ctx, o, str(e))
        return False

    now = int(time.time())
    expires = now + o["days"] * 86400
    await ctx.db.batch([
        ("INSERT INTO publications(order_id, chat_id, thread_id, message_ids, mode, published_at, expires_at)"
         " VALUES(?,?,?,?,?,?,?)", (order_id, dest["chat_id"], dest["thread_id"], json.dumps(ids), used, now, expires)),
        ("UPDATE orders SET status='active', updated_at=?, last_error=NULL WHERE id=?", (now, order_id)),
    ])
    await ctx.audit(None, "published", f"#{order_id} {used} {len(ids)}msg")
    if notify_user:
        async with ctx.speak(o["user_id"]) as lang:
            await send(bot, o["user_id"], ctx.texts.get("ads_published", days=o["days"], order_id=order_id,
                                                        end=jdate.fmt(expires, ctx.tz, lang=lang)), kind="keep")
    await drop_sources(bot, ctx, order_id)
    await ctx.cleaner.finalize_order(order_id)
    for admin in await ctx.admin_ids("orders"):
        await send(bot, admin, f"📣 تبلیغ سفارش #{order_id} منتشر شد ({o['days']} روز، پایان {jdate.fmt(expires, ctx.tz)}).",
                   kb([ab("🗑 حذف زودهنگام", f"ord:rm:{order_id}")]), kind="notice", ttl=86400)
    return True


async def _fail(bot: Bot, ctx: AppContext, o, error: str, soft: bool = False) -> None:
    attempts = o["attempts"] + (0 if soft else 1)
    await ctx.db.execute("UPDATE orders SET status='ad_ready', attempts=?, last_error=?, updated_at=? WHERE id=?",
                         (attempts, error[:300], int(time.time()), o["id"]))
    log.warning("publish of #%s failed (%s/%s): %s", o["id"], attempts, MAX_ATTEMPTS, error)
    if attempts == 1 and not soft:
        async with ctx.speak(o["user_id"]):
            await send(bot, o["user_id"], ctx.texts.get("ads_publish_failed"), kind="notice", ttl=86400)
        await notify_admins(bot, ctx, f"⚠️ انتشار سفارش #{o['id']} انجام نشد: <code>{esc(error[:200])}</code>\n"
                                      "بعد از رفع مشکل ربات خودکار دوباره تلاش می‌کند.")
    if attempts == MAX_ATTEMPTS and not soft:
        await notify_admins(bot, ctx, f"❌ انتشار سفارش #{o['id']} {MAX_ATTEMPTS} بار ناموفق بود.\n"
                                      f"خطا: <code>{esc(error[:200])}</code>\nربات را در گروه ادمین کنید و سپس /admin ← سفارش‌ها.",
                            kb([ab("🔄 تلاش دوباره", f"ord:retry:{o['id']}")]), important=True)


async def take_down(bot: Bot, ctx: AppContext, pub) -> bool:
    """Delete the published messages. Returns True when they are gone."""
    ids = json.loads(pub["message_ids"])
    try:
        await bot.delete_messages(pub["chat_id"], ids)
    except TelegramBadRequest as e:
        if "not found" not in str(e).lower() and "can't be deleted" not in str(e).lower():
            await ctx.db.execute("UPDATE publications SET delete_attempts=delete_attempts+1 WHERE id=?", (pub["id"],))
            log.warning("delete of publication %s failed: %s", pub["id"], e)
            return False
    except (TelegramForbiddenError, TelegramAPIError) as e:
        await ctx.db.execute("UPDATE publications SET delete_attempts=delete_attempts+1 WHERE id=?", (pub["id"],))
        log.warning("delete of publication %s failed: %s", pub["id"], e)
        return False
    await ctx.db.execute("UPDATE publications SET deleted_at=? WHERE id=?", (int(time.time()), pub["id"]))
    return True
