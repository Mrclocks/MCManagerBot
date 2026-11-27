"""Shared approval step (used by admins' buttons and by automatic verification)."""
from __future__ import annotations

import time

from aiogram import Bot

from ..context import AppContext
from ..ui import kb, send
from . import orders, review


async def approve(bot: Bot, ctx: AppContext, oid: int, by: int | None, label: str) -> str:
    """Returns "ok", "state" (not pending any more) or "dup:<order id>" (its transaction already paid another order)."""
    o = await orders.get(ctx, oid)
    if not o or o["status"] != "pending_review":
        return "state"
    owner = await orders.claim_txid(ctx, oid, o["txid"])
    if owner:
        return f"dup:{owner}"
    ok = await orders.transition(ctx, oid, ("pending_review",), "awaiting_ad",
                                 decided_by=by or 0, decided_at=int(time.time()))
    if not ok:
        await orders.release_txid(ctx, oid)
        return "state"
    await ctx.audit(by, "order_approve", f"#{oid}" + ("" if by else " (auto)"))
    async with ctx.speak(o["user_id"]):
        await send(bot, o["user_id"], ctx.texts.get("ads_approved", order_id=oid, days=o["days"]),
                   kb([ctx.buttons.make("send_ad", f"ads:ad:{oid}")]), kind="action", order_id=oid)
    await review.refresh_cards(bot, ctx, oid, label, final=True)
    return "ok"
