from aiogram import Dispatcher, Router
from aiogram.fsm.storage.base import BaseStorage

from . import pay, start, tickets
from .admin import build_admin_router


def register(dp: Dispatcher) -> None:
    from ..group import build_group_router, in_private
    dp.include_router(build_group_router())   # groups and supergroups only
    private = Router(name="private")          # everything else is the private chat with the bot
    for observer in (private.message, private.edited_message, private.callback_query):
        observer.filter(in_private)
    private.include_router(start.router)      # commands first: they must win over FSM input
    private.include_router(build_admin_router())
    private.include_router(tickets.router)
    private.include_router(pay.router)
    private.include_router(start.fallback)    # catch-all, always last
    dp.include_router(private)


def build_dispatcher(ctx, storage: BaseStorage | None = None) -> Dispatcher:
    """The complete dispatcher (used by the bot and by the tests). FSM state lives in SQLite by default,
    so a restart/update never forgets what a user was in the middle of."""
    from ..fsm_storage import SQLiteStorage
    from ..middlewares import CoreMiddleware
    dp = Dispatcher(storage=storage or SQLiteStorage(ctx.db))
    dp["ctx"] = ctx
    mw = CoreMiddleware(ctx)
    dp.message.outer_middleware(mw)
    dp.edited_message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)
    register(dp)
    from .admin import nav
    nav.install(ctx)
    return dp
