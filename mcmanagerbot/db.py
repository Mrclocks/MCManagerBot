"""Tiny async SQLite wrapper with versioned migrations."""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Sequence

import aiosqlite

from .migrations import MIGRATIONS


class Database:
    def __init__(
        self,
        path: str | Path,
        *,
        migrations: Sequence[str] | None = None,
        incremental_vacuum: bool = False,
    ):
        self.path = str(path)
        self._custom_migrations: Sequence[str] | None = migrations
        self._incremental_vacuum = incremental_vacuum
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        self._section = asyncio.Lock()

    async def connect(self) -> None:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        if self._incremental_vacuum and self.path != ":memory:":
            await self._conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
            await self._conn.execute("PRAGMA synchronous=NORMAL")
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.execute("PRAGMA busy_timeout=5000")
        await self.migrate()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    @property
    def _migrations(self) -> Sequence[str]:
        # read the module-level list lazily so the main DB always migrates to the current schema
        return MIGRATIONS if self._custom_migrations is None else self._custom_migrations

    @property
    def conn(self) -> aiosqlite.Connection:
        assert self._conn is not None, "database not connected"
        return self._conn

    async def migrate(self) -> None:
        reclaim = False
        async with self._lock:
            cur = await self.conn.execute("PRAGMA user_version")
            current = (await cur.fetchone())[0]
            if current >= len(self._migrations):
                return
            # table rebuilds (DROP + RENAME) must not fire ON DELETE CASCADE: the documented SQLite
            # procedure is to switch foreign keys off (outside a transaction) and verify afterwards
            await self.conn.commit()
            await self.conn.execute("PRAGMA foreign_keys=OFF")
            try:
                for version, script in enumerate(self._migrations, start=1):
                    if version <= current:
                        continue
                    await self.conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version={version};\nCOMMIT;")
                    if "DROP TABLE" in script.upper():
                        reclaim = True
                cur = await self.conn.execute("PRAGMA foreign_key_check")
                bad = await cur.fetchall()
                if bad:
                    raise RuntimeError(f"foreign key check failed after migration: {list(map(tuple, bad))[:5]}")
            finally:
                if self.conn.in_transaction:
                    await self.conn.rollback()
                await self.conn.execute("PRAGMA foreign_keys=ON")
        if reclaim:
            await self.vacuum(full=True)

    async def vacuum(self, *, full: bool = False) -> None:
        """Reclaim freed pages back to the OS (full VACUUM or incremental free-page trim)."""
        async with self._lock:
            await self.conn.commit()
            if full:
                await self.conn.execute("VACUUM")
            elif self._incremental_vacuum:
                # the pragma frees one page per step: run it to the end, or the open statement locks the tables
                cur = await self.conn.execute("PRAGMA incremental_vacuum(4000)")
                await cur.fetchall()
                await cur.close()
            if self.path != ":memory:":
                await self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def write_lock(self) -> asyncio.Lock:
        """A critical section for read-then-write sequences that must not interleave (the per-statement
        lock alone does not cover several statements)."""
        return self._section

    async def _write(self, sql: str, params: Sequence[Any]) -> aiosqlite.Cursor:
        """One committed statement (the caller holds the lock). A failed or cancelled one is rolled back, so no open
        transaction is left behind for the next statement to commit."""
        try:
            cur = await self.conn.execute(sql, params)
            await self.conn.commit()
            return cur
        except BaseException:
            await self.conn.rollback()
            raise

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        async with self._lock:
            cur = await self._write(sql, params)
            return cur.lastrowid or 0

    async def rowcount(self, sql: str, params: Sequence[Any] = ()) -> int:
        async with self._lock:
            cur = await self._write(sql, params)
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
            except BaseException:                  # (a cancelled batch too: half of it must not be committed later)
                await self.conn.rollback()
                raise

    async def fetchone(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        async with self._lock:
            cur = await self.conn.execute(sql, params)
            row = await cur.fetchone()
            await cur.close()            # an unfinished statement keeps a read lock (VACUUM / DROP would fail)
            return row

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
