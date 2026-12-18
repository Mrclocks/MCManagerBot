"""Application context shared by all handlers."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import Config
from .core import pay_defaults, ticket_defaults  # noqa: F401  (register default texts/buttons)
from .group import texts as _group_texts  # noqa: F401  (register the group texts/buttons)
from .github import events as _github_events  # noqa: F401  (register the GitHub texts/buttons)
from .core.buttons import Buttons
from .core.settings import Settings
from .core.texts import Texts
from .migrations import AI_INDEX_MIGRATIONS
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
    # user id -> (monotonic time, username, full name) of the last write of their row (see CoreMiddleware._register)
    user_rows: dict = field(default_factory=dict)
    github: Any = None        # GitHubService (github/poller.py)
    ai_db: Database = None    # separate rebuildable AI docs/code index cache (ai_index.db)
    started_at: int = field(default_factory=lambda: int(time.time()))

    def forget_user(self, user_id: int) -> None:
        """The user's row changed elsewhere (e.g. marked as having blocked the bot): write it on their next update."""
        self.user_rows.pop(user_id, None)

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
    ai_db_path: str | Path = ":memory:" if str(config.db_path) == ":memory:" else Path(config.db_path).parent / "ai_index.db"
    ai_db = Database(ai_db_path, migrations=AI_INDEX_MIGRATIONS, incremental_vacuum=True)
    await ai_db.connect()
    settings = Settings(db)
    ctx = AppContext(config, db, settings, Texts(db), Buttons(db), Cleaner(db, settings), ai_db=ai_db)
    ui.configure(ctx.cleaner, ctx.forget_user)
    from .github.poller import GitHubService
    ctx.github = GitHubService(ctx)
    await ctx.settings.load()
    await ctx.texts.load()
    await ctx.buttons.load()
    from . import menu
    await menu.ensure_defaults(ctx)           # the main menu buttons always exist (they can't be deleted)
    if config.owner_id:
        await set_config_owner(ctx, config.owner_id)
    return ctx


async def set_config_owner(ctx: AppContext, owner_id: int) -> None:
    """OWNER_ID in the configuration decides who the owner is: changing it hands the bot over, and the previous owner
    (e.g. a lost or stolen account) loses every right instead of staying owner for good."""
    now = int(time.time())
    old = [r["user_id"] for r in await ctx.db.fetchall(
        "SELECT user_id FROM admins WHERE role='owner' AND user_id<>?", (owner_id,))]
    await ctx.db.batch(
        [("DELETE FROM admins WHERE role='owner' AND user_id<>?", (owner_id,)),
         ("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'owner', ?) "
          "ON CONFLICT(user_id) DO UPDATE SET role='owner'", (owner_id, now))]
        + [("INSERT INTO audit_log(ts, user_id, action, detail) VALUES(?,?,?,?)", (now, None, "owner_revoked", str(uid)))
           for uid in old])
    for uid in old:
        log.warning("user %s is no longer an owner (OWNER_ID is %s)", uid, owner_id)
