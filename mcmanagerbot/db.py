"""Tiny async SQLite wrapper with versioned migrations."""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Sequence

import aiosqlite

from .migrations import MIGRATIONS


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        self._section = asyncio.Lock()

    async def connect(self) -> None:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.execute("PRAGMA busy_timeout=5000")
        await self.migrate()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        assert self._conn is not None, "database not connected"
        return self._conn

    async def migrate(self) -> None:
        async with self._lock:
            cur = await self.conn.execute("PRAGMA user_version")
            current = (await cur.fetchone())[0]
            if current >= len(MIGRATIONS):
                return
            # table rebuilds (DROP + RENAME) must not fire ON DELETE CASCADE: the documented SQLite
            # procedure is to switch foreign keys off (outside a transaction) and verify afterwards
            await self.conn.commit()
            await self.conn.execute("PRAGMA foreign_keys=OFF")
            try:
                for version, script in enumerate(MIGRATIONS, start=1):
                    if version <= current:
                        continue
                    await self.conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version={version};\nCOMMIT;")
                cur = await self.conn.execute("PRAGMA foreign_key_check")
                bad = await cur.fetchall()
                if bad:
                    raise RuntimeError(f"foreign key check failed after migration: {list(map(tuple, bad))[:5]}")
            finally:
                if self.conn.in_transaction:
                    await self.conn.rollback()
                await self.conn.execute("PRAGMA foreign_keys=ON")

    def write_lock(self) -> asyncio.Lock:
        """A critical section for read-then-write sequences that must not interleave (the per-statement
        lock alone does not cover several statements)."""
        return self._section

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        async with self._lock:
            cur = await self.conn.execute(sql, params)
            await self.conn.commit()
            return cur.lastrowid or 0

    async def rowcount(self, sql: str, params: Sequence[Any] = ()) -> int:
        async with self._lock:
            cur = await self.conn.execute(sql, params)
            await self.conn.commit()
            return cur.rowcount

    async def batch(self, statements: Iterable[tuple[str, Sequence[Any]]]) -> list[int]:
        """Run several statements atomically; returns each statement's lastrowid (0 when it inserted nothing)."""
        async with self._lock:
            try:
                ids = []
                for sql, params in statements:
                    cur = await self.conn.execute(sql, params)
                    ids.append(cur.lastrowid or 0)
                await self.conn.commit()
                return ids
            except Exception:
                await self.conn.rollback()
                raise

    async def fetchone(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        async with self._lock:
            cur = await self.conn.execute(sql, params)
            return await cur.fetchone()

    async def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        async with self._lock:
            cur = await self.conn.execute(sql, params)
            return list(await cur.fetchall())

    async def scalar(self, sql: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        row = await self.fetchone(sql, params)
        return default if row is None or row[0] is None else row[0]

    async def backup_to(self, dest: str | Path) -> None:
        """Consistent online backup using SQLite's backup API. A file database is read through a connection of its
        own (WAL: a reader never blocks the bot), so the bot keeps answering while a large backup is made."""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        target = await aiosqlite.connect(str(dest))
        try:
            if self.path == ":memory:":
                async with self._lock:
                    await self.conn.backup(target)
            else:
                source = await aiosqlite.connect(self.path)
                try:
                    await source.execute("PRAGMA busy_timeout=5000")
                    await source.backup(target)
                finally:
                    await source.close()
        finally:
            await target.close()
