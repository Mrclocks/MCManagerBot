"""Application context shared by all handlers."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from .config import Config
from .core import pay_defaults, ticket_defaults  # noqa: F401  (register default texts/buttons)
from contextlib import asynccontextmanager

from .core import i18n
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
    _langs: dict = field(default_factory=dict)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.settings.get("timezone") or self.config.timezone)

    # ---- languages ----------------------------------------------------------
    async def get_lang(self, user_id: int) -> str | None:
        """The language the user explicitly chose, or None if they haven't picked one yet."""
        lang = self._langs.get(user_id)
        if lang is None:
            lang = await self.db.scalar("SELECT lang FROM users WHERE id=?", (user_id,))
            if lang in i18n.LANGS:
                if len(self._langs) > 20000:
                    self._langs.clear()
                self._langs[user_id] = lang
            else:
                lang = None
        return lang

    async def lang_of(self, user_id: int) -> str:
        """Language to use when writing to a user (Persian if they never chose)."""
        return i18n.norm(await self.get_lang(user_id))

    async def set_lang(self, user_id: int, lang: str) -> None:
        lang = i18n.norm(lang)
        await self.db.execute("UPDATE users SET lang=? WHERE id=?", (lang, user_id))
        self._langs[user_id] = lang

    @asynccontextmanager
    async def speak(self, user_id: int):
        """Everything inside speaks `user_id`'s language (use when writing to a user other than the current one)."""
        lang = await self.lang_of(user_id)
        with i18n.lang_ctx(lang):
            yield lang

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
