"""AI usage tracking, cost calculation, budget caps, and owner alerts."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..core.htmlutil import esc
from ..ui import send
from .providers import Usage

if TYPE_CHECKING:
    from ..context import AppContext

_LAST_NOTIFY: dict[tuple[int, str], float] = {}
NOTIFY_COOLDOWN = 3600


async def _notify_owners(bot, ctx: AppContext, html_text: str) -> None:
    """Send a tracked notice to owners so automatic clean-up and /start wipe remove it."""
    for uid in await ctx.admin_ids("admins"):
        await send(bot, uid, html_text, kind="notice", ttl=86400)


CACHED = 0                           # the "model" of an answer given from the cache: a question, but no model call


def utc_day(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // 86400)


def month_start_day(now: float | None = None) -> int:
    ts = time.time() if now is None else now
    dt = datetime.fromtimestamp(ts, tz=timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return int(dt.timestamp() // 86400)


def compute_cost_usd(usage: Usage, price_in: float | None, price_out: float | None) -> float:
    if price_in is None or price_out is None:
        return 0.0
    return (
        usage.tok_in * price_in
        + (usage.cache_write - usage.cache_write_1h) * price_in * 1.25
        + usage.cache_write_1h * price_in * 2.0          # kept for an hour instead of 5 minutes
        + usage.cache_read * price_in * 0.10
        + usage.tok_out * price_out
    ) / 1_000_000.0


async def today_stats(ctx: AppContext, now: float | None = None) -> dict[str, Any]:
    day = utc_day(now)
    row = await ctx.db.fetchone(
        "SELECT COALESCE(SUM(questions),0) AS q, COALESCE(SUM(tok_in),0) AS ti, "
        "COALESCE(SUM(tok_out),0) AS to_, COALESCE(SUM(cost_micro),0) AS cm "
        "FROM ai_usage WHERE day=?",
        (day,),
    )
    return {
        "questions": int(row["q"]),
        "tok_in": int(row["ti"]),
        "tok_out": int(row["to_"]),
        "cost_usd": row["cm"] / 1_000_000.0,
    }


async def month_stats(ctx: AppContext, now: float | None = None) -> dict[str, Any]:
    start = month_start_day(now)
    row = await ctx.db.fetchone(
        "SELECT COALESCE(SUM(questions),0) AS q, COALESCE(SUM(tok_in),0) AS ti, "
        "COALESCE(SUM(tok_out),0) AS to_, COALESCE(SUM(cost_micro),0) AS cm "
        "FROM ai_usage WHERE day>=?",
        (start,),
    )
    return {
        "questions": int(row["q"]),
        "tok_in": int(row["ti"]),
        "tok_out": int(row["to_"]),
        "cost_usd": row["cm"] / 1_000_000.0,
    }


async def month_by_model(ctx: AppContext, now: float | None = None) -> list[dict[str, Any]]:
    start = month_start_day(now)
    rows = await ctx.db.fetchall(
        "SELECT u.model_id, m.model, m.label, COALESCE(SUM(u.questions),0) AS q, "
        "COALESCE(SUM(u.tok_in),0) AS ti, COALESCE(SUM(u.tok_out),0) AS to_, "
        "COALESCE(SUM(u.cost_micro),0) AS cm "
        "FROM ai_usage u LEFT JOIN ai_models m ON m.id = u.model_id "
        "WHERE u.day>=? AND u.model_id IS NOT 0 GROUP BY u.model_id ORDER BY cm DESC, q DESC",
        (start,),
    )
    return [dict(r) for r in rows]


async def unpriced_today(ctx: AppContext, now: float | None = None) -> int:
    day = utc_day(now)
    val = await ctx.db.scalar(
        "SELECT COALESCE(SUM(u.questions),0) FROM ai_usage u "
        "LEFT JOIN ai_models m ON m.id = u.model_id "
        "WHERE u.day=? AND u.model_id IS NOT 0 AND (m.price_in IS NULL OR m.price_out IS NULL)",
        (day,),
        0,
    )
    return int(val or 0)


async def user_today(ctx: AppContext, chat_id: int, user_id: int, now: float | None = None) -> int:
    day = utc_day(now)
    val = await ctx.db.scalar(
        "SELECT COALESCE(SUM(questions),0) FROM ai_usage WHERE day=? AND chat_id=? AND user_id=?",
        (day, chat_id, user_id),
        0,
    )
    return int(val or 0)


async def check_usd_budget(ctx: AppContext, now: float | None = None) -> bool:
    """Return True if within daily and monthly USD caps."""
    day_cap = float(ctx.settings.get("ai_day_usd") or 0.0)
    month_cap = float(ctx.settings.get("ai_month_usd") or 0.0)
    if day_cap <= 0 or month_cap <= 0:
        return False
    t = await today_stats(ctx, now)
    if t["cost_usd"] >= day_cap:
        return False
    m = await month_stats(ctx, now)
    if m["cost_usd"] >= month_cap:
        return False
    return True


async def check_unpriced_budget(ctx: AppContext, model_row, now: float | None = None) -> bool:
    """Return True if model is priced OR today's unpriced questions are below ai_unpriced_daily."""
    if model_row["price_in"] is not None and model_row["price_out"] is not None:
        return True
    cap = int(ctx.settings.get("ai_unpriced_daily") or 0)
    if cap <= 0:
        return False
    return await unpriced_today(ctx, now) < cap


async def record_usage(
    bot,
    ctx: AppContext,
    *,
    chat_id: int,
    user_id: int,
    model_id: int | None,
    usage: Usage,
    cost_usd: float,
    now: float | None = None,
    count_question: bool = True,
) -> None:
    """Add tokens/cost to today's row. `count_question=False` for calls that are not a member's question (embeddings,
    the unanswered part of a failed attempt)."""
    day = utc_day(now)
    cost_micro = int(round(cost_usd * 1_000_000))
    q = 1 if count_question else 0
    await ctx.db.execute(
        "INSERT INTO ai_usage(day, chat_id, user_id, model_id, questions, tok_in, tok_out, cost_micro) "
        "VALUES(?,?,?,?,?,?,?,?) "
        "ON CONFLICT(day, chat_id, user_id, model_id) DO UPDATE SET "
        "questions = questions + excluded.questions, tok_in = tok_in + excluded.tok_in, "
        "tok_out = tok_out + excluded.tok_out, cost_micro = cost_micro + excluded.cost_micro",
        (day, chat_id, user_id, model_id, q, usage.tok_in, usage.tok_out, cost_micro),
    )

    # Check daily cap warnings (80% and 100%)
    day_cap = float(ctx.settings.get("ai_day_usd") or 0.0)
    if day_cap <= 0 or bot is None:
        return
    t = await today_stats(ctx, now)
    ratio = t["cost_usd"] / day_cap
    warned = ctx.settings.get("ai_warned") or {"day": 0, "level": 0}
    prev_level = warned.get("level", 0) if warned.get("day") == day else 0
    new_level = 100 if ratio >= 1.0 else (80 if ratio >= 0.8 else 0)
    if new_level > prev_level:
        await ctx.settings.set("ai_warned", {"day": day, "level": new_level})
        if new_level == 100:
            await _notify_owners(
                bot, ctx,
                f"⏸ <b>سقف هزینه‌ی روزانه‌ی هوش مصنوعی پر شد</b> (${t['cost_usd']:.2f} از ${day_cap:.2f}).\n"
                "تا فردا (UTC) یا افزایش سقف، پاسخی داده نمی‌شود.",
            )
        else:
            await _notify_owners(
                bot, ctx,
                f"⚠️ <b>۸۰٪ سقف هزینه‌ی روزانه‌ی هوش مصنوعی مصرف شد</b> (${t['cost_usd']:.2f} از ${day_cap:.2f}).",
            )


def _should_notify(ctx: AppContext, kind: str) -> bool:
    now = time.monotonic()
    key = (id(ctx), kind)
    if now - _LAST_NOTIFY.get(key, -1e9) < NOTIFY_COOLDOWN:
        return False
    _LAST_NOTIFY[key] = now
    return True


async def notify_fallback(bot, ctx: AppContext, main_label: str, backup_label: str, reason: str) -> None:
    if bot is None or not _should_notify(ctx, "fallback"):
        return
    await _notify_owners(
        bot, ctx,
        f"🛟 <b>مدل اصلی هوش مصنوعی خطا داد و پشتیبان پاسخ داد</b>\n"
        f"اصلی: {esc(main_label)} ({esc(reason)})\nپشتیبان: {esc(backup_label)}",
    )


async def notify_both_failed(bot, ctx: AppContext, reason: str) -> None:
    if bot is None or not _should_notify(ctx, "failed"):
        return
    await _notify_owners(
        bot, ctx,
        f"❌ <b>پاسخ هوش مصنوعی ناموفق بود</b>\nعلت: {esc(reason)}",
    )
