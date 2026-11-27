"""Queue sizes shown to admins as badges: feature requests, bug reports and personal messages waiting for an
answer, and payment receipts waiting for a decision. A badge is only shown when its count is above zero."""
from __future__ import annotations

from dataclasses import dataclass

from ..core.perms import can

KINDS = ("feature", "bug", "pm")


@dataclass(frozen=True, slots=True)
class Pending:
    feature: int = 0
    bug: int = 0
    pm: int = 0
    payments: int = 0

    @property
    def total(self) -> int:
        return self.feature + self.bug + self.pm + self.payments


def badge(n: int) -> str:
    """' (3)' for a positive count, nothing otherwise."""
    return f" ({n})" if n > 0 else ""


async def open_by_kind(ctx) -> dict[str, int]:
    rows = await ctx.db.fetchall("SELECT kind, COUNT(*) AS n FROM tickets WHERE status='open' GROUP BY kind")
    found = {r["kind"]: r["n"] for r in rows}
    return {k: found.get(k, 0) for k in KINDS}


async def open_by_category(ctx, kind: str) -> dict[str, int]:
    rows = await ctx.db.fetchall("SELECT category, COUNT(*) AS n FROM tickets WHERE status='open' AND kind=? "
                                 "GROUP BY category", (kind,))
    return {r["category"]: r["n"] for r in rows}


async def pending(ctx, role: str | None) -> Pending:
    """What this admin can act on (an approver sees no conversations, a support admin sees them)."""
    tickets = await open_by_kind(ctx) if can(role, "support") else {}
    payments = (await ctx.db.scalar("SELECT COUNT(*) FROM pay_requests WHERE status='pending_review'", default=0)
                if can(role, "payments") else 0)
    return Pending(feature=tickets.get("feature", 0), bug=tickets.get("bug", 0), pm=tickets.get("pm", 0),
                   payments=payments)


async def pending_total(ctx, role: str | None) -> int:
    return (await pending(ctx, role)).total
