"""Background loop: ad removal, publish retries, reminders, unpaid-order clean-up, payment re-checks, health, backup.

Every step runs on its own: a failure in one (network, a user who deleted their account...) is logged and the
other steps still run. Removing expired ads - what buyers paid for - runs first."""
from __future__ import annotations

import asyncio
import logging
import time

from aiogram import Bot

from ..context import AppContext
from ..core import jdate
from ..ui import kb, send
from . import health, orders, payments, publisher

log = logging.getLogger("mcmanagerbot.scheduler")
TICK_SECONDS = 30


def renew_markup(ctx: AppContext, oid: int):
    return kb([ctx.buttons.make("renew", f"ads:renew:{oid}")])


async def expire_ads(bot: Bot, ctx: AppContext, now: int) -> None:
    for p in await ctx.db.fetchall("SELECT p.*, o.user_id FROM publications p JOIN orders o ON o.id=p.order_id "
                                   "WHERE p.deleted_at IS NULL AND p.expires_at<=? AND p.delete_attempts<10", (now,)):
        try:
            if await publisher.take_down(bot, ctx, p):
                await orders.transition(ctx, p["order_id"], ("active",), "finished")
                await ctx.audit(None, "expired", f"#{p['order_id']}")
                async with ctx.speak(p["user_id"]):
                    await send(bot, p["user_id"], ctx.texts.get("ads_expired", order_id=p["order_id"]),
                               renew_markup(ctx, p["order_id"]), kind="action", order_id=p["order_id"])
                await ctx.cleaner.finalize_order(p["order_id"])
            elif p["delete_attempts"] + 1 == 10:
                await publisher.notify_admins(
                    bot, ctx, f"❌ حذف تبلیغ سفارش #{p['order_id']} بعد از ۱۰ تلاش ممکن نشد. "
                              "لطفاً دستی از تاپیک حذف کنید و دسترسی «حذف پیام» ربات را بررسی کنید.", important=True)
        except Exception:
            log.exception("expiry of publication %s failed", p["id"])


async def release_stuck(bot: Bot, ctx: AppContext, now: int) -> None:
    """Orders stuck in "publishing" (crash mid-way) go back to the queue."""
    await ctx.db.execute("UPDATE orders SET status='ad_ready', updated_at=? WHERE status='publishing' AND updated_at<?",
                         (now, now - 300))


async def expire_unpaid(bot: Bot, ctx: AppContext, now: int) -> None:
    ttl = ctx.settings.get("order_ttl_hours") * 3600
    states = ("awaiting_payment", "awaiting_receipt", "rejected")
    for o in await ctx.db.fetchall(
            "SELECT id, user_id FROM orders WHERE status IN (?,?,?) AND updated_at<?", (*states, now - ttl)):
        if await orders.transition(ctx, o["id"], states, "expired_unpaid"):
            async with ctx.speak(o["user_id"]):
                await send(bot, o["user_id"], ctx.texts.get("ads_expired_unpaid", order_id=o["id"]),
                           kind="notice", ttl=86400)
            await ctx.cleaner.finalize_order(o["id"])


async def expire_payreqs(bot: Bot, ctx: AppContext, now: int) -> None:
    """Free payments that nobody paid within the allowed time are cancelled (the user is told)."""
    ttl = ctx.settings.get("order_ttl_hours") * 3600
    states = ("awaiting_payment", "awaiting_receipt", "rejected")
    from . import payreq
    for r in await ctx.db.fetchall("SELECT id, user_id, kind FROM pay_requests WHERE status IN (?,?,?) AND updated_at<?",
                                   (*states, now - ttl)):
        if await payreq.transition(ctx, r["id"], states, "expired"):
            async with ctx.speak(r["user_id"]):
                text = payreq.t(ctx, r["kind"], "expired", req_id=r["id"])
            await send(bot, r["user_id"], text, kind="notice", ttl=86400)


async def publish_ready(bot: Bot, ctx: AppContext, now: int) -> None:
    """Retry with back-off: attempt n waits n minutes."""
    for o in await ctx.db.fetchall("SELECT id, attempts, updated_at FROM orders WHERE status='ad_ready' AND attempts<?",
                                   (publisher.MAX_ATTEMPTS,)):
        if now - o["updated_at"] >= o["attempts"] * 60:
            try:
                await publisher.publish(bot, ctx, o["id"])
            except Exception:
                log.exception("publish of #%s crashed", o["id"])


async def reminders(bot: Bot, ctx: AppContext, now: int) -> None:
    lead = ctx.settings.get("reminder_hours") * 3600
    if lead <= 0:
        return
    for p in await ctx.db.fetchall(
            "SELECT p.*, o.user_id FROM publications p JOIN orders o ON o.id=p.order_id "
            "WHERE p.deleted_at IS NULL AND p.reminded=0 AND p.expires_at>? AND p.expires_at<=?", (now, now + lead)):
        await ctx.db.execute("UPDATE publications SET reminded=1 WHERE id=?", (p["id"],))
        hours = max(1, round((p["expires_at"] - now) / 3600))
        async with ctx.speak(p["user_id"]) as lang:
            await send(bot, p["user_id"], ctx.texts.get("ads_reminder", order_id=p["order_id"], hours=hours,
                                                        end=jdate.fmt(p["expires_at"], ctx.tz, lang=lang)),
                       renew_markup(ctx, p["order_id"]), kind="action", order_id=p["order_id"])


async def nudge_ads(bot: Bot, ctx: AppContext, now: int) -> None:
    """Buyers who paid but never sent their ad get one reminder."""
    hours = ctx.settings.get("ad_nudge_hours")
    if not hours:
        return
    for o in await ctx.db.fetchall("SELECT id, user_id FROM orders WHERE status='awaiting_ad' AND nudged=0 "
                                   "AND updated_at<?", (now - hours * 3600,)):
        await ctx.db.execute("UPDATE orders SET nudged=1 WHERE id=?", (o["id"],))
        async with ctx.speak(o["user_id"]):
            await send(bot, o["user_id"], ctx.texts.get("ads_nudge", order_id=o["id"]),
                       kb([ctx.buttons.make("send_ad", f"ads:ad:{o['id']}")]), kind="action", order_id=o["id"])


async def cleanup(bot: Bot, ctx: AppContext, now: int) -> None:
    await ctx.cleaner.sweep(bot, now)


async def daily_backup(bot: Bot, ctx: AppContext, now: int) -> None:
    if not ctx.settings.get("backup_daily") or now - ctx.settings.get("last_backup_ts", 0) < 86400:
        return
    from aiogram.types import BufferedInputFile
    from ..handlers.admin.backup_ui import make_backup_bytes
    await ctx.settings.set("last_backup_ts", now)
    data, name = await make_backup_bytes(ctx)
    for owner in await ctx.admin_ids("backup"):
        try:
            await bot.send_document(owner, BufferedInputFile(data, name), caption="💾 بکاپ روزانه‌ی دیتابیس")
        except Exception as e:  # owner may not have started the bot
            log.warning("backup delivery to %s failed: %s", owner, e)


STEPS = (
    ("expire_ads", expire_ads),
    ("release_stuck", release_stuck),
    ("expire_unpaid", expire_unpaid),
    ("expire_payreqs", expire_payreqs),
    ("publish_ready", publish_ready),
    ("reminders", reminders),
    ("nudge_ads", nudge_ads),
    ("payments", payments.recheck_pending),
    ("cleanup", cleanup),
    ("health", health.periodic),
    ("backup", daily_backup),
)


async def tick(bot: Bot, ctx: AppContext, now: int | None = None) -> None:
    now = now or int(time.time())
    for name, step in STEPS:
        try:
            await step(bot, ctx, now)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("scheduler step %s failed", name)


async def run(bot: Bot, ctx: AppContext) -> None:
    log.info("scheduler started")
    while True:
        try:
            await tick(bot, ctx)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(TICK_SECONDS)
