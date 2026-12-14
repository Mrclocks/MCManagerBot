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


async def captchas(bot: Bot, ctx: AppContext, now: int) -> None:
    from ..group.greet import expire_captchas
    await expire_captchas(bot, ctx, now)


STEPS = (
    ("captchas", captchas),
    ("expire_payreqs", expire_payreqs),
    ("cleanup", cleanup),
    ("refresh_cards", refresh_cards),
    ("autoclose", autoclose),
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
