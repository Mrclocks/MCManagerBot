"""FSM storage in the bot's SQLite database: a restart / update no longer forgets what a user was doing
(sending a receipt, writing an ad, talking to support, an admin typing a value...)."""
from __future__ import annotations

import json
from typing import Any, Mapping

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey

from .db import Database


class SQLiteStorage(BaseStorage):
    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _key(key: StorageKey) -> str:
        return ":".join(str(x) for x in (key.bot_id, key.chat_id, key.user_id, key.thread_id or "",
                                         key.business_connection_id or "", key.destiny))

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        value = state.state if isinstance(state, State) else state
        await self.db.execute("INSERT INTO fsm(key, state) VALUES(?, ?) "
                              "ON CONFLICT(key) DO UPDATE SET state=excluded.state", (self._key(key), value))
        await self._gc(key)

    async def get_state(self, key: StorageKey) -> str | None:
        return await self.db.scalar("SELECT state FROM fsm WHERE key=?", (self._key(key),))

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        blob = json.dumps(dict(data), ensure_ascii=False, default=str)
        await self.db.execute("INSERT INTO fsm(key, data) VALUES(?, ?) "
                              "ON CONFLICT(key) DO UPDATE SET data=excluded.data", (self._key(key), blob))
        await self._gc(key)

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        raw = await self.db.scalar("SELECT data FROM fsm WHERE key=?", (self._key(key),))
        try:
            return dict(json.loads(raw)) if raw else {}
        except (ValueError, TypeError):
            return {}

    async def _gc(self, key: StorageKey) -> None:
        await self.db.execute("DELETE FROM fsm WHERE key=? AND state IS NULL AND data IN ('{}', '')", (self._key(key),))

    async def close(self) -> None:
        pass
