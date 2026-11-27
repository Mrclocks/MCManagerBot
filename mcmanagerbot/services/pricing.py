"""Price calculation."""
from __future__ import annotations

from dataclasses import dataclass

from ..context import AppContext


@dataclass(frozen=True)
class Quote:
    days: int
    per_day: float
    discount_percent: float
    total: float


async def packages(ctx: AppContext, only_enabled: bool = True):
    sql = "SELECT * FROM packages " + ("WHERE enabled=1 " if only_enabled else "") + "ORDER BY days"
    return await ctx.db.fetchall(sql)


async def quote(ctx: AppContext, days: int) -> Quote:
    """Total = days x price_per_day, minus the discount of the largest enabled package <= days."""
    per_day = float(ctx.settings.get("price_per_day"))
    disc = await ctx.db.scalar(
        "SELECT discount_percent FROM packages WHERE enabled=1 AND days<=? ORDER BY days DESC LIMIT 1",
        (days,), 0.0)
    total = round(days * per_day * (1 - disc / 100), 2)
    return Quote(days, per_day, float(disc), total)


def valid_days(ctx: AppContext, days: int) -> bool:
    return ctx.settings.get("min_days") <= days <= ctx.settings.get("max_days")
