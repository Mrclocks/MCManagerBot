from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from . import __version__
from .config import load_config
from .context import build_context
from .handlers import build_dispatcher
from . import commands, errors
from .services import scheduler

log = logging.getLogger("mcmanagerbot")


def make_bot(token: str) -> Bot:
    return Bot(token, default=DefaultBotProperties(
        parse_mode=ParseMode.HTML, link_preview_is_disabled=True))


async def main() -> None:
    config = load_config()
    logging.basicConfig(level=config.log_level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ctx = await build_context(config)
    bot = make_bot(config.bot_token)
    dp = build_dispatcher(ctx)

    errors.install(dp, ctx, bot)
    me = await bot.get_me()
    log.info("MCManagerBot %s started as @%s", __version__, me.username)
    try:
        await commands.apply_defaults(bot)
        for admin_id in await ctx.admin_ids():
            await commands.set_for_admin(bot, admin_id)
    except Exception:
        log.exception("could not set the command menu")
    from .handlers.admin import broadcast_ui
    await broadcast_ui.offer_resume(bot, ctx)         # a broadcast the last shutdown interrupted
    sched = asyncio.create_task(scheduler.run(bot, ctx), name="scheduler")
    gh = asyncio.create_task(ctx.github.run(bot), name="github")
    try:
        await dp.start_polling(bot, ctx=ctx, allowed_updates=dp.resolve_used_update_types())
    finally:
        sched.cancel()
        gh.cancel()
        await asyncio.gather(sched, gh, return_exceptions=True)
        await scheduler.stop()
        await broadcast_ui.stop()
        if ctx.github is not None:
            await ctx.github.close()
        from .ai import docs as ai_docs, providers as ai_providers
        await ai_docs.stop_syncs()
        await ai_providers.close_clients()
        await bot.session.close()
        if ctx.ai_db is not None:
            await ctx.ai_db.close()
        await ctx.db.close()


def run() -> None:
    try:
        asyncio.run(main())
    except KeyboardInterrupt:               # (a SystemExit carries a configuration error: it must be seen)
        pass


if __name__ == "__main__":
    run()
