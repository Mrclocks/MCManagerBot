"""Report unexpected errors to the owner (rate-limited) instead of failing silently."""
from __future__ import annotations

import logging
import time
import traceback

from aiogram import Dispatcher
from aiogram.types import ErrorEvent

from .context import AppContext
from .core.htmlutil import esc
from .ui import send

log = logging.getLogger("mcmanagerbot.errors")
_last: dict[str, float] = {}


def install(dp: Dispatcher, ctx: AppContext, bot) -> None:
    @dp.errors()
    async def on_error(event: ErrorEvent) -> bool:
        exc = event.exception
        log.error("unhandled error: %r", exc, exc_info=exc)
        key = type(exc).__name__ + str(exc)[:60]
        if time.time() - _last.get(key, 0) > 600:          # same error: at most every 10 minutes
            if len(_last) > 500:                           # many different errors: forget the old ones
                for k in [k for k, v in _last.items() if time.time() - v > 600]:
                    _last.pop(k, None)
            _last[key] = time.time()
            tb = "".join(traceback.format_exception_only(type(exc), exc)).strip()
            where = traceback.extract_tb(exc.__traceback__)[-1:] if exc.__traceback__ else []
            loc = f"{where[0].filename.split('/')[-1]}:{where[0].lineno}" if where else "?"
            for owner in await ctx.admin_ids("backup"):
                await send(bot, owner,
                           f"🐞 <b>خطای غیرمنتظره</b>\n<code>{esc(tb[:600])}</code>\n📍 {esc(loc)}",
                           kind="keep")
        return True
