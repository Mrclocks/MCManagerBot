from aiogram import Dispatcher
from aiogram.fsm.storage.base import BaseStorage

from . import ads, lang, pay, start, support
from .admin import build_admin_router


def register(dp: Dispatcher) -> None:
    dp.include_router(lang.router)      # language choice: before everything else
    dp.include_router(start.router)     # commands first: they must win over FSM input
    dp.include_router(build_admin_router())
    dp.include_router(support.router)
    dp.include_router(pay.router)
    dp.include_router(ads.router)
    dp.include_router(start.fallback)   # catch-all, always last


def build_dispatcher(ctx, storage: BaseStorage | None = None) -> Dispatcher:
    """The complete dispatcher (used by the bot and by the tests). FSM state lives in SQLite by default,
    so a restart/update never forgets what a user was in the middle of."""
    from ..fsm_storage import SQLiteStorage
    from ..middlewares import CoreMiddleware
    dp = Dispatcher(storage=storage or SQLiteStorage(ctx.db))
    mw = CoreMiddleware(ctx)
    dp.message.outer_middleware(mw)
    dp.edited_message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)
    register(dp)
    return dp
