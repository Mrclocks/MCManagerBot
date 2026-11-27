"""Verify receipts on-chain and (optionally) approve automatically."""
from __future__ import annotations

import time

from aiogram import Bot

from ..context import AppContext
from . import approval, chains, orders, review

MODES = {"manual": "✋ دستی", "semi": "🤝 نیمه‌خودکار (نتیجه‌ی بلاکچین روی کارت ادمین)", "auto": "🤖 خودکار"}
EXACT_EPS = 0.005


async def _check_wallets(ctx: AppContext, found, need: float, since: int):
    """Try every candidate chain / wallet. Returns the most meaningful verdict, or None if no wallet can be checked.
    Priority: ok / pending / error (stop) > fail (wrong wallet, amount...) > not found on any chain."""
    fail = not_found = None
    checked = False
    for chain, txid in chains.candidates(found):
        for w in await ctx.db.fetchall("SELECT * FROM wallets WHERE enabled=1 AND scope='ads' AND chain=?", (chain,)):
            checked = True
            verdict = await chains.verify(chain, txid, w["address"], need, since)
            if verdict.status == "pending" and not verdict.found:
                not_found = verdict                       # maybe it lives on the other chain
            elif verdict.status in ("ok", "pending", "error"):
                return verdict
            else:
                fail = verdict                            # e.g. not sent to THIS wallet: try the others
    if not checked:
        return None
    return fail or not_found


async def verify_order(bot: Bot, ctx: AppContext, oid: int) -> None:
    mode = ctx.settings.get("payment_mode")
    o = await orders.get(ctx, oid)
    if mode == "manual" or not o or o["status"] != "pending_review":
        return
    found = chains.find_txid(o["receipt_text"] or "")
    if not found:
        return
    now = int(time.time())
    other = await orders.txid_conflict(ctx, oid, found[1].removeprefix("0x"))
    if other:
        verdict = chains.Verdict("fail", f"این تراکنش قبلاً برای سفارش #{other} ثبت شده است")
    else:
        tol = ctx.settings.get("pay_tolerance_percent") / 100
        exact = bool(ctx.settings.get("unique_amount"))
        need = round(o["total"] * (1 - tol), 6)
        verdict = await _check_wallets(ctx, found, need, o["created_at"])
        if verdict is None:
            return
        if verdict.status == "ok" and exact and abs(verdict.amount - o["total"]) > EXACT_EPS:
            # with unique amounts the cents identify the order: a different amount may be someone else's payment
            verdict = chains.Verdict("check", f"پرداخت {verdict.amount:g} است ولی مبلغ دقیق این سفارش "
                                              f"{o['total']:g} است؛ بررسی دستی لازم است", verdict.amount)
    await ctx.db.execute("UPDATE orders SET verify_status=?, verify_note=?, verify_at=? WHERE id=?",
                         (verdict.status, verdict.note, now, oid))
    if verdict.status == "ok" and mode == "auto":
        if await approval.approve(bot, ctx, oid, None, f"🤖 تایید خودکار — {verdict.note}") == "ok":
            return
    await review.refresh_cards(bot, ctx, oid)


async def recheck_pending(bot: Bot, ctx: AppContext, now: int) -> None:
    """Re-verify receipts that were not final yet (unconfirmed / RPC error) for up to 2 hours."""
    for o in await ctx.db.fetchall(
            "SELECT id FROM orders WHERE status='pending_review' AND verify_status IN ('pending','error') "
            "AND verify_at<=? AND updated_at>?", (now - 60, now - 7200)):
        await verify_order(bot, ctx, o["id"])
