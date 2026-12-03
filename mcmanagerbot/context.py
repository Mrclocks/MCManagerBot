"""Application context shared by all handlers."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from .config import Config
from .core import pay_defaults, ticket_defaults  # noqa: F401  (register default texts/buttons)
from .group import texts as _group_texts  # noqa: F401  (register the group texts/buttons)
from .core.buttons import Buttons
from .core.settings import Settings
from .core.texts import Texts
from .services.cleaner import Cleaner
from . import ui
from .db import Database

log = logging.getLogger("mcmanagerbot")


@dataclass
class AppContext:
    config: Config
    db: Database
    settings: Settings
    texts: Texts
    buttons: Buttons
    cleaner: Cleaner

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.settings.get("timezone") or self.config.timezone)

    # ---- roles --------------------------------------------------------------
    async def role_of(self, user_id: int) -> str | None:
        row = await self.db.fetchone("SELECT role FROM admins WHERE user_id=?", (user_id,))
        return row["role"] if row else None

    async def admin_ids(self, perm: str | None = None) -> list[int]:
        from .core.perms import can
        rows = await self.db.fetchall("SELECT user_id, role FROM admins")
        return [r["user_id"] for r in rows if perm is None or can(r["role"], perm)]

    async def audit(self, user_id: int | None, action: str, detail: str = "") -> None:
        await self.db.execute(
            "INSERT INTO audit_log(ts, user_id, action, detail) VALUES(?,?,?,?)",
            (int(time.time()), user_id, action, detail[:500]),
        )


async def build_context(config: Config) -> AppContext:
    db = Database(config.db_path)
    await db.connect()
    settings = Settings(db)
    ctx = AppContext(config, db, settings, Texts(db), Buttons(db), Cleaner(db, settings))
    ui.configure(ctx.cleaner)
    await ctx.settings.load()
    await ctx.texts.load()
    await ctx.buttons.load()
    from . import menu
    await menu.ensure_defaults(ctx)           # the main menu buttons always exist (they can't be deleted)
    if config.owner_id:
        await db.execute(
            "INSERT INTO admins(user_id, role, added_at) VALUES(?, 'owner', ?) "
            "ON CONFLICT(user_id) DO UPDATE SET role='owner'",
            (config.owner_id, int(time.time())),
        )
    return ctx
