"""Background loop: expiry of unpaid payments, chat clean-up, re-sending waiting conversation cards before they
become too old to delete, reminding / closing conversations the user left, and the daily backup.

Every step runs on its own: a failure in one (network, a user who deleted their account...) is logged and the
other steps still run."""
from __future__ import annotations

import asyncio
import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile

from ..context import AppContext
from ..ui import send
from . import payreq, tickets
from .backup import TOO_LARGE, make_backup_bytes

log = logging.getLogger("mcmanagerbot.scheduler")
TICK_SECONDS = 30
BACKUP_RETRY = 3600                 # seconds before a daily backup nobody received is tried again
UNPAID = ("awaiting_payment", "awaiting_receipt", "rejected")


async def expire_payreqs(bot: Bot, ctx: AppContext, now: int) -> None:
    """Payments nobody paid within the allowed time are cancelled (the user is told)."""
    ttl = ctx.settings.get("pay_ttl_hours") * 3600
    for r in await ctx.db.fetchall("SELECT id, user_id, kind FROM pay_requests WHERE status IN (?,?,?) AND updated_at<? "
                                   "ORDER BY id LIMIT 200", (*UNPAID, now - ttl)):
        if await payreq.transition(ctx, r["id"], UNPAID, "expired"):
            text = payreq.t(ctx, r["kind"], "expired", req_id=r["id"])
            await payreq.tell(bot, ctx, await payreq.get(ctx, r["id"]), text, kind="notice", ttl=86400)


async def cleanup(bot: Bot, ctx: AppContext, now: int) -> None:
    await ctx.cleaner.sweep(bot, now)


async def refresh_cards(bot: Bot, ctx: AppContext, now: int) -> None:
    await tickets.refresh_cards(bot, ctx, now)


async def autoclose(bot: Bot, ctx: AppContext, now: int) -> None:
    await tickets.autoclose(bot, ctx, now)


async def daily_backup(bot: Bot, ctx: AppContext, now: int) -> None:
    if not ctx.settings.get("backup_daily") or now - ctx.settings.get("last_backup_ts", 0) < 86400:
        return
    owners = await ctx.admin_ids("backup")
    if not owners:
        return
    # until it is delivered, the next try is in an hour (not on every tick: a full database copy every 30 seconds,
    # e.g. while no owner has started the bot or the copy itself fails, would load the server for nothing)
    await ctx.settings.set("last_backup_ts", now - 86400 + BACKUP_RETRY)
    data, name = await make_backup_bytes(ctx)
    delivered = False
    for owner in owners:
        if data is None:
            if await send(bot, owner, TOO_LARGE, kind="notice", ttl=86400) is not None:
                delivered = True
            continue
        try:
            await bot.send_document(owner, BufferedInputFile(data, name), caption="💾 بکاپ روزانه‌ی دیتابیس")
            delivered = True
        except TelegramAPIError as e:  # the owner may not have started the bot
            log.warning("backup delivery to %s failed: %s", owner, e)
    if delivered:
        await ctx.settings.set("last_backup_ts", now)
        await ctx.settings.set("last_backup_ok", int(time.time()))


async def snoozed(bot: Bot, ctx: AppContext, now: int) -> None:
    await tickets.wake_snoozed(bot, ctx, now)


async def captchas(bot: Bot, ctx: AppContext, now: int) -> None:
    from ..group.greet import expire_captchas
    await expire_captchas(bot, ctx, now)


async def scheduled_broadcast(bot: Bot, ctx: AppContext, now: int) -> None:
    from ..handlers.admin.broadcast_ui import run_scheduled
    await run_scheduled(bot, ctx, now)


async def ai_docs(bot: Bot, ctx: AppContext, now: int) -> None:
    from ..ai.docs import scheduler_step
    await scheduler_step(bot, ctx, now)          # starts background syncs; never waits for a crawl


async def ai_unanswered(bot: Bot, ctx: AppContext, now: int) -> None:
    """In the background: a slow model must not delay the captchas, the clean-up and the other steps."""
    from ..group.ai import answer_unanswered
    if any(t.get_name() == "ai_unanswered" for t in BACKGROUND):          # the last round is still answering
        return
    task = asyncio.create_task(answer_unanswered(bot, ctx), name="ai_unanswered")
    BACKGROUND.add(task)
    task.add_done_callback(_finished)


BACKGROUND: set[asyncio.Task] = set()


def _finished(task: asyncio.Task) -> None:
    BACKGROUND.discard(task)
    if not task.cancelled() and task.exception() is not None:
        log.error("scheduler step %s failed", task.get_name(), exc_info=task.exception())


async def stop() -> None:
    """Shutdown: nothing started in the background may outlive the database."""
    tasks = list(BACKGROUND)
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


STEPS = (
    ("captchas", captchas),
    ("expire_payreqs", expire_payreqs),
    ("cleanup", cleanup),
    ("refresh_cards", refresh_cards),
    ("autoclose", autoclose),
    ("snoozed", snoozed),
    ("backup", daily_backup),
    ("broadcast", scheduled_broadcast),
    ("ai_docs", ai_docs),
    ("ai_unanswered", ai_unanswered),
)
LAST_TICK = {"at": 0}                # when the scheduler last ran (the health page shows it)


async def tick(bot: Bot, ctx: AppContext, now: int | None = None) -> None:
    now = now or int(time.time())
    LAST_TICK["at"] = int(time.time())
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
