from __future__ import annotations

from aiogram import BaseMiddleware, Router
from aiogram.filters import Filter

from ...core.perms import can


class Perm(Filter):
    """Passes when the caller's role has permission `perm` (any admin role if None)."""

    def __init__(self, perm: str | None = None):
        self.perm = perm

    async def __call__(self, event, role: str | None = None) -> bool:
        if role is None:
            return False
        return True if self.perm is None else can(role, self.perm)


class ClearState(BaseMiddleware):
    """Inner middleware: a matched admin button press abandons a pending text input."""

    async def __call__(self, handler, event, data):
        state = data.get("state")
        if state is not None:
            pending = await state.get_data()
            await state.clear()
            ctx = data.get("ctx")
            if pending.get("preview") and ctx is not None:          # the "current value" message of the input
                await ctx.cleaner.delete_now(event.bot, event.from_user.id, [pending["preview"]])
        return await handler(event, data)


def guard(router: Router, perm: str | None = None) -> Router:
    router.required_perm = perm                   # also checked when a typed value arrives (see inputs.got_input)
    router.message.filter(Perm(perm))
    router.callback_query.filter(Perm(perm))
    router.callback_query.middleware(ClearState())
    return router
