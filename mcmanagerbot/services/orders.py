"""Order persistence & state machine.

awaiting_payment -> awaiting_receipt -> pending_review -> awaiting_ad -> (phase 4) scheduled/active -> finished
                                     \\-> rejected (user may re-send a receipt)
any open state   -> cancelled / expired_unpaid
"""
from __future__ import annotations

import time

from ..context import AppContext

OPEN_STATES = ("awaiting_payment", "awaiting_receipt", "pending_review", "rejected")

STATUS_NAMES = {
    "awaiting_payment": "⏳ منتظر پرداخت",
    "awaiting_receipt": "📎 منتظر رسید",
    "pending_review": "🔎 در انتظار تایید",
    "ad_review": "👀 بررسی تبلیغ توسط ادمین",
    "rejected": "❌ رد شده",
    "awaiting_ad": "📝 منتظر متن تبلیغ",
    "ad_ready": "🕓 آماده‌ی انتشار",
    "publishing": "📤 در حال انتشار",
    "active": "🟢 در حال نمایش",
    "finished": "🏁 پایان‌یافته",
    "cancelled": "🚫 لغو شده",
    "expired_unpaid": "⌛️ منقضی (پرداخت‌نشده)",
}


# states in which an order "owns" its amount / its transaction
UNPAID_STATES = ("awaiting_payment", "awaiting_receipt", "pending_review", "rejected")
PAID_STATES = ("awaiting_ad", "ad_review", "ad_ready", "publishing", "active", "finished")


async def unique_total(ctx: AppContext, base: float, now: int) -> float:
    """The smallest `base + n cents` no other recent unpaid order uses, so a transfer identifies its order and
    one buyer can't claim another buyer's (public) transaction."""
    if not ctx.settings.get("unique_amount"):
        return base
    marks = ",".join("?" * len(UNPAID_STATES))
    taken = {round(r["total"], 2) for r in await ctx.db.fetchall(
        f"SELECT total FROM orders WHERE status IN ({marks}) AND created_at>?", (*UNPAID_STATES, now - 3 * 86400))}
    for cents in range(0, 100):
        t = round(base + cents / 100, 2)
        if t not in taken:
            return t
    return base


def status_name(status: str, lang: str | None = None) -> str:
    """Status label for BUYERS in their language (admin screens use STATUS_NAMES, Persian)."""
    from ..core import i18n
    from ..core.i18n_en import STATUS_EN
    lang = lang or i18n.current()
    return (STATUS_EN.get(status) if lang == "en" else None) or STATUS_NAMES.get(status, status)


async def create(ctx: AppContext, user_id: int, q) -> int:
    now = int(time.time())
    dest = await ctx.db.scalar("SELECT id FROM destinations WHERE enabled=1 ORDER BY is_default DESC, id LIMIT 1")
    async with ctx.db.write_lock():   # two buyers at the same moment must not get the same amount
        total = await unique_total(ctx, q.total, now)
        return await ctx.db.execute(
            "INSERT INTO orders(user_id, status, days, per_day, discount_percent, total, destination_id,"
            " created_at, updated_at) VALUES(?, 'awaiting_payment', ?, ?, ?, ?, ?, ?, ?)",
            (user_id, q.days, q.per_day, q.discount_percent, total, dest, now, now))


async def txid_conflict(ctx: AppContext, oid: int, txid: str | None) -> int | None:
    """Another order that already used (or is being reviewed with) this transaction hash."""
    if not txid:
        return None
    used = await ctx.db.scalar("SELECT order_id FROM used_txids WHERE txid=? AND order_id<>?", (txid, oid))
    if used:
        return used
    marks = ",".join("?" * len(PAID_STATES + ("pending_review",)))
    return await ctx.db.scalar(
        f"SELECT id FROM orders WHERE txid=? AND id<>? AND status IN ({marks}) ORDER BY id LIMIT 1",
        (txid, oid, *PAID_STATES, "pending_review"))


async def claim_txid(ctx: AppContext, oid: int, txid: str | None) -> int | None:
    """Atomically reserve a hash for an approved order. Returns the order that owns it if not ours."""
    if not txid:
        return None
    await ctx.db.execute("INSERT OR IGNORE INTO used_txids(txid, order_id, at) VALUES(?,?,?)",
                         (txid, oid, int(time.time())))
    owner = await ctx.db.scalar("SELECT order_id FROM used_txids WHERE txid=?", (txid,))
    return None if owner == oid else owner


async def release_txid(ctx: AppContext, oid: int) -> None:
    await ctx.db.execute("DELETE FROM used_txids WHERE order_id=?", (oid,))


async def get(ctx: AppContext, order_id: int):
    return await ctx.db.fetchone("SELECT * FROM orders WHERE id=?", (order_id,))


async def transition(ctx: AppContext, order_id: int, from_states: tuple[str, ...], to: str, **fields) -> bool:
    """Atomic compare-and-set status change. Returns False if the order was not in `from_states`."""
    cols = "".join(f", {k}=?" for k in fields)
    marks = ",".join("?" * len(from_states))
    n = await ctx.db.rowcount(
        f"UPDATE orders SET status=?, updated_at=?{cols} WHERE id=? AND status IN ({marks})",
        (to, int(time.time()), *fields.values(), order_id, *from_states))
    return n == 1


async def open_count(ctx: AppContext, user_id: int) -> int:
    marks = ",".join("?" * len(OPEN_STATES))
    return await ctx.db.scalar(
        f"SELECT COUNT(*) FROM orders WHERE user_id=? AND status IN ({marks})", (user_id, *OPEN_STATES), 0)


async def readiness(ctx: AppContext) -> str | None:
    """None if selling is possible, else the reason. Selling needs a wallet to show to the buyer;
    a missing publish destination does not block sales (it is reported to admins separately)."""
    if not await ctx.db.scalar("SELECT 1 FROM wallets WHERE enabled=1 AND scope='ads' LIMIT 1"):
        return "هیچ ولت فعالی ثبت نشده (پنل ← فروش و پرداخت ← ولت‌ها)"
    return None


async def setup_issues(ctx: AppContext) -> list[str]:
    """Everything an admin still has to configure (shown on top of the admin panel)."""
    issues = []
    if not await ctx.db.scalar("SELECT 1 FROM wallets WHERE enabled=1 AND scope='ads' LIMIT 1"):
        issues.append("یک <b>ولت</b> اضافه کنید (فروش و پرداخت ← ولت‌ها) — بدون آن کاربر نمی‌تواند خرید کند")
    if not await ctx.db.scalar("SELECT 1 FROM destinations WHERE enabled=1 LIMIT 1"):
        issues.append("<b>مقصد انتشار</b> را ثبت کنید: ربات را ادمین گروه کنید و داخل تاپیک <code>/settopic</code> بزنید")
    from .health import known_problems
    issues += [f"🩺 {p}" for p in known_problems(ctx)]
    return issues
