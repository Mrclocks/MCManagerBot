"""Group data: the groups the bot manages, their settings, members seen, warnings, notes, filters, blocklist."""
from __future__ import annotations

import copy
import json
import time
from typing import Any

from ..context import AppContext

# every group setting and its default
DEFAULT_CONF: dict[str, Any] = {
    "welcome_on": True,
    "welcome": "سلام {mention} 👋\nبه <b>{chatname}</b> خوش آمدی!",
    "goodbye_on": False,
    "goodbye": "{first} از گروه رفت. 👋",
    "clean_welcome": True,        # only the latest welcome stays in the group
    "last_welcome": None,         # message id of the latest welcome
    "clean_service": False,       # delete "X joined / left" service messages
    "rules": "",
    "warn_limit": 3,
    "warn_mode": "ban",           # ban | mute | kick
    "warn_time": 0,               # seconds; 0 = forever (for ban / mute)
    "flood_limit": 0,             # messages in FLOOD_WINDOW seconds; 0 = off
    "flood_mode": "mute",         # ban | mute | kick
    "locks": [],
    "captcha_on": False,
    "captcha_time": 300,          # seconds to press the button before being removed
    "blocklist_mode": "delete",   # delete | warn | mute | ban
}


class Groups:
    """Cached per-group settings (one JSON column per group)."""

    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self._conf: dict[int, dict[str, Any]] = {}
        self._known: set[int] = set()

    @property
    def db(self):
        return self.ctx.db

    async def known(self, chat_id: int) -> bool:
        if chat_id in self._known:
            return True
        if await self.db.scalar("SELECT 1 FROM groups WHERE chat_id=?", (chat_id,)):
            self._known.add(chat_id)
            return True
        return False

    async def register(self, chat_id: int, title: str, added_by: int | None) -> None:
        await self.db.execute(
            "INSERT INTO groups(chat_id, title, added_by, added_at) VALUES(?,?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title",
            (chat_id, title or "", added_by, int(time.time())))
        self._known.add(chat_id)

    async def forget(self, chat_id: int) -> None:
        for table in ("groups", "group_members", "group_warns", "group_notes", "group_filters", "group_blocklist",
                      "group_captcha"):
            await self.db.execute(f"DELETE FROM {table} WHERE chat_id=?", (chat_id,))
        self._known.discard(chat_id)
        self._conf.pop(chat_id, None)

    async def migrate(self, old: int, new: int) -> None:
        """A group became a supergroup (new id): everything moves with it."""
        for table in ("groups", "group_members", "group_warns", "group_notes", "group_filters", "group_blocklist",
                      "group_captcha"):
            await self.db.execute(f"UPDATE OR REPLACE {table} SET chat_id=? WHERE chat_id=?", (new, old))
        self._known.discard(old)
        self._conf.pop(old, None)

    async def conf(self, chat_id: int) -> dict[str, Any]:
        if chat_id not in self._conf:
            raw = await self.db.scalar("SELECT conf FROM groups WHERE chat_id=?", (chat_id,), "{}")
            self._conf[chat_id] = {**DEFAULT_CONF, **json.loads(raw or "{}")}
        return copy.deepcopy(self._conf[chat_id])

    async def get(self, chat_id: int, key: str) -> Any:
        return (await self.conf(chat_id))[key]

    async def set(self, chat_id: int, **values: Any) -> None:
        conf = await self.conf(chat_id)
        conf.update(values)
        stored = {k: v for k, v in conf.items() if DEFAULT_CONF.get(k, object()) != v}
        await self.db.execute("UPDATE groups SET conf=? WHERE chat_id=?", (json.dumps(stored, ensure_ascii=False), chat_id))
        self._conf[chat_id] = conf

    # ---- members seen (so @username works for people who are not in the bot's private users) -------------
    async def seen(self, chat_id: int, user) -> None:
        await self.db.execute(
            "INSERT INTO group_members(chat_id, user_id, username, first_name, last_seen) VALUES(?,?,?,?,?) "
            "ON CONFLICT(chat_id, user_id) DO UPDATE SET username=excluded.username, first_name=excluded.first_name, "
            "last_seen=excluded.last_seen",
            (chat_id, user.id, user.username, user.full_name, int(time.time())))

    async def by_username(self, chat_id: int, username: str) -> tuple[int, str] | None:
        username = username.lstrip("@")
        row = await self.db.fetchone("SELECT user_id, first_name FROM group_members WHERE chat_id=? AND "
                                     "username=? COLLATE NOCASE ORDER BY last_seen DESC", (chat_id, username))
        if row is None:
            row = await self.db.fetchone("SELECT id AS user_id, first_name FROM users WHERE username=? COLLATE NOCASE",
                                         (username,))
        return (row["user_id"], row["first_name"] or username) if row else None

    async def name_of(self, chat_id: int, user_id: int) -> str | None:
        row = await self.db.fetchone("SELECT first_name FROM group_members WHERE chat_id=? AND user_id=?", (chat_id, user_id))
        if row is None:
            row = await self.db.fetchone("SELECT first_name FROM users WHERE id=?", (user_id,))
        return row["first_name"] if row else None

    # ---- warnings --------------------------------------------------------------------------------------
    async def warn(self, chat_id: int, user_id: int, reason: str, by_id: int | None) -> tuple[int, int]:
        wid = await self.db.execute("INSERT INTO group_warns(chat_id, user_id, reason, by_id, ts) VALUES(?,?,?,?,?)",
                                    (chat_id, user_id, reason, by_id, int(time.time())))
        return wid, await self.warn_count(chat_id, user_id)

    async def warn_count(self, chat_id: int, user_id: int) -> int:
        return await self.db.scalar("SELECT COUNT(*) FROM group_warns WHERE chat_id=? AND user_id=?", (chat_id, user_id), 0)

    async def warns(self, chat_id: int, user_id: int) -> list:
        return await self.db.fetchall("SELECT id, reason, ts FROM group_warns WHERE chat_id=? AND user_id=? ORDER BY id",
                                      (chat_id, user_id))

    async def unwarn_last(self, chat_id: int, user_id: int) -> bool:
        return await self.db.rowcount(
            "DELETE FROM group_warns WHERE id=(SELECT MAX(id) FROM group_warns WHERE chat_id=? AND user_id=?)",
            (chat_id, user_id)) > 0

    async def unwarn_id(self, chat_id: int, warn_id: int) -> int | None:
        uid = await self.db.scalar("SELECT user_id FROM group_warns WHERE id=? AND chat_id=?", (warn_id, chat_id))
        if uid is not None:
            await self.db.execute("DELETE FROM group_warns WHERE id=?", (warn_id,))
        return uid

    async def reset_warns(self, chat_id: int, user_id: int) -> int:
        return await self.db.rowcount("DELETE FROM group_warns WHERE chat_id=? AND user_id=?", (chat_id, user_id))
