"""Automatic chat clean-up with importance levels.

Every message the bot tracks has a kind:
  * screen  - the ONE interactive screen of a chat; showing a new screen removes the previous one.
  * notice  - short-lived information (warnings, "new user", ...); removed after its own lifetime.
  * action  - a message with a button the user still has to use (a payment request, "send a new receipt"...).
              Never removed by time; it turns into the screen when its button is used.
  * card    - admin payment cards; removed `cleanup_hours` after the payment is decided.
              Conversation cards are never removed (they are the history) - only their buttons go.
  * keep    - important records that are NEVER removed or overwritten: replies, receipts, the user's own
              messages in a conversation, error reports, broadcast reports...
  * hold    - a user/admin message that must survive input clean-up for a while (e.g. a broadcast draft).
  * notif   - the ONE notification of a conversation in a user's chat ("an answer came" + preview). It is replaced
              by the next one, survives the main menu and is never removed by time; pressing it turns it into the
              conversation's screen.
  * peek    - a file of a conversation opened under the conversation's screen. Only one at a time; it goes as soon
              as the chat shows a screen of something else (another conversation, a list, the menu...).
Messages the user types are removed once handled unless they are protected (hold / keep).

Telegram lets a bot delete messages in a private chat only during the first 48 hours. Older messages
can't be deleted, so instead of failing silently their buttons are stripped (stale buttons never linger)
and notice lifetimes are capped below that window.
"""
from __future__ import annotations

import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter

from ..db import Database

log = logging.getLogger("mcmanagerbot.cleaner")

MAX_ATTEMPTS = 10
DELETE_WINDOW = 47 * 3600          # a little under Telegram's 48h limit for private chats
KINDS = ("screen", "notice", "action", "card", "keep", "hold", "peek", "notif")


class Recent(dict):
    """A dict that keeps only its `cap` most recently set keys (per-chat state held in memory for live screens:
    without a cap it would grow with every chat the bot ever saw)."""

    def __init__(self, cap: int = 5000):
        super().__init__()
        self.cap = cap

    def __setitem__(self, key, value) -> None:
        super().pop(key, None)                   # re-inserted: now the newest
        super().__setitem__(key, value)
        while len(self) > self.cap:
            super().pop(next(iter(self)))


class Cleaner:
    def __init__(self, db: Database, settings):
        self.db = db
        self.settings = settings
        self.showing: dict[int, int | None] = Recent()     # chat -> conversation its current screen belongs to (None: other)
        self.watch: dict[int, tuple] = Recent()            # admin -> the conversation screen open in their chat (tickets_ui)
        self.user_watch: dict[int, tuple] = Recent()       # user -> (conversation, its screen message, last activity)

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("cleanup_enabled"))

    @staticmethod
    def _too_old(chat_id: int, created_at: int, now: int) -> bool:
        """Private-chat messages older than the window can no longer be deleted by the bot."""
        return chat_id > 0 and created_at > 0 and now - created_at >= DELETE_WINDOW

    # ---- registration ---------------------------------------------------------------
    async def track(self, chat_id: int, message_id: int, kind: str, ttl: int | None = None,
                    req_id: int | None = None, ticket_id: int | None = None) -> None:
        now = int(time.time())
        if kind == "notice" and ttl is not None and chat_id > 0:
            ttl = min(int(ttl), DELETE_WINDOW)
        if kind in ("keep", "action", "notif"):
            ttl = None
        after = now + int(ttl) if ttl is not None else None
        await self.db.execute(
            "INSERT INTO tracked(chat_id, message_id, kind, req_id, ticket_id, delete_after, created_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(chat_id, message_id) DO UPDATE SET kind=excluded.kind, "
            "req_id=excluded.req_id, ticket_id=excluded.ticket_id, delete_after=excluded.delete_after, attempts=0",
            (chat_id, message_id, kind, req_id, ticket_id, after, now))

    async def keep(self, chat_id: int, message_id: int, ticket_id: int | None = None) -> None:
        """Mark a message as important: never deleted, never overwritten by a new screen."""
        await self.track(chat_id, message_id, "keep", ticket_id=ticket_id)

    async def kind_of(self, chat_id: int, message_id: int):
        return await self.db.fetchone("SELECT kind, ticket_id FROM tracked WHERE chat_id=? AND message_id=?",
                                      (chat_id, message_id))

    async def editable(self, chat_id: int, message_id: int) -> bool:
        """May a callback on this message replace its content with a new screen?"""
        row = await self.kind_of(chat_id, message_id)
        if row is None:
            return True
        return row["kind"] != "keep"          # (a conversation card / notification becomes the conversation's screen)

    async def screen(self, bot: Bot, chat_id: int, message_id: int, ticket: int | None = None) -> None:
        """`message_id` is now the chat's active screen: remove every OLDER screen.

        Ordering is by row id (re-inserted each time), so two screens created at the same moment
        can never delete each other - the newest one always survives.
        `ticket`: the conversation this screen shows; files opened under another conversation's screen go."""
        self.showing[chat_id] = ticket
        await self.drop_peeks(bot, chat_id, keep_ticket=ticket)
        now = int(time.time())
        old = await self.db.fetchone("SELECT created_at FROM tracked WHERE chat_id=? AND message_id=?",
                                     (chat_id, message_id))
        created = old["created_at"] if old and old["created_at"] else now
        await self.db.batch([
            ("DELETE FROM tracked WHERE chat_id=? AND message_id=?", (chat_id, message_id)),
            ("INSERT INTO tracked(chat_id, message_id, kind, created_at) VALUES(?,?,'screen',?)",
             (chat_id, message_id, created)),
        ])
        if not self.enabled:
            return
        rows = await self.db.fetchall(
            "SELECT message_id, created_at FROM tracked WHERE chat_id=? AND kind='screen' AND id < "
            "(SELECT id FROM tracked WHERE chat_id=? AND message_id=?)", (chat_id, chat_id, message_id))
        fresh = [r["message_id"] for r in rows if not self._too_old(chat_id, r["created_at"], now)]
        stale = [r["message_id"] for r in rows if self._too_old(chat_id, r["created_at"], now)]
        if fresh:
            await self._delete(bot, chat_id, fresh)
        if stale:
            await self._strip(bot, chat_id, stale)

    async def wipe(self, bot: Bot, chat_id: int, current_id: int) -> None:
        """Back at the main menu: remove EVERYTHING the bot tracked in this chat before `current_id` (old screens, notices,
        conversation cards, replies, the user's own conversation messages...). The history stays in the database.
        Only messages still waiting for a button press (`action`, e.g. an unpaid invoice) and drafts (`hold`) survive."""
        if not self.enabled:
            return
        now = int(time.time())
        rows = await self.db.fetchall(
            "SELECT message_id, created_at FROM tracked WHERE chat_id=? AND message_id<>? AND kind IN "
            "('screen','notice','card','keep','peek')", (chat_id, current_id))
        fresh = [r["message_id"] for r in rows if not self._too_old(chat_id, r["created_at"], now)]
        stale = [r["message_id"] for r in rows if self._too_old(chat_id, r["created_at"], now)]
        if fresh:
            await self._delete(bot, chat_id, fresh)
        if stale:
            await self._strip(bot, chat_id, stale)

    async def remove(self, bot: Bot, chat_id: int, ids: list[int]) -> None:
        """Remove messages that were replaced (a conversation's old card / notification), whatever the clean-up
        setting: deleted when Telegram still allows it, otherwise their buttons are taken off."""
        ids = [i for i in ids if i]
        if not ids:
            return
        now = int(time.time())
        marks = ",".join("?" * len(ids))
        rows = await self.db.fetchall(f"SELECT message_id, created_at FROM tracked WHERE chat_id=? AND message_id IN ({marks})",
                                      (chat_id, *ids))
        stale = [r["message_id"] for r in rows if self._too_old(chat_id, r["created_at"], now)]
        fresh = [i for i in ids if i not in stale]
        if fresh:
            await self._delete(bot, chat_id, fresh)
        if stale:
            await self._strip(bot, chat_id, stale)

    async def drop_peeks(self, bot: Bot, chat_id: int, keep_ticket: int | None = None) -> None:
        """Remove the opened conversation files of a chat (except those of `keep_ticket`)."""
        rows = await self.db.fetchall("SELECT message_id, ticket_id FROM tracked WHERE chat_id=? AND kind='peek'", (chat_id,))
        ids = [r["message_id"] for r in rows if keep_ticket is None or r["ticket_id"] != keep_ticket]
        if ids:
            await self._delete(bot, chat_id, ids)

    async def hold(self, chat_id: int, message_id: int, ttl: int = 6 * 3600) -> None:
        """Protect a user/admin message from input clean-up; it is deleted after `ttl` seconds."""
        await self.track(chat_id, message_id, "hold", ttl)

    async def is_protected(self, chat_id: int, message_id: int) -> bool:
        return bool(await self.db.scalar(
            "SELECT 1 FROM tracked WHERE chat_id=? AND message_id=? AND kind IN ('hold','keep')", (chat_id, message_id)))

    # ---- deletion -------------------------------------------------------------------
    async def drop_input(self, bot: Bot, chat_id: int, message_id: int) -> None:
        if (self.enabled and self.settings.get("cleanup_inputs", True)
                and not await self.is_protected(chat_id, message_id)):
            await self._delete(bot, chat_id, [message_id], tracked=False)

    async def delete_now(self, bot: Bot, chat_id: int, ids: list[int]) -> None:
        """Delete messages that are no longer needed (e.g. a broadcast draft after sending)."""
        if self.enabled and ids:
            await self._delete(bot, chat_id, ids)

    async def _delete(self, bot: Bot, chat_id: int, ids: list[int], tracked: bool = True) -> bool:
        ok = True
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            try:
                await bot.delete_messages(chat_id, chunk)       # missing/old messages are skipped by Telegram
            except (TelegramRetryAfter, TelegramNetworkError):
                ok = False
                if tracked:
                    await self._later(chat_id, chunk)             # keep rows; the sweeper retries
                continue
            except TelegramAPIError as e:
                log.debug("delete in %s failed (%s) - giving up on %s", chat_id, e, chunk)
            if tracked:
                await self._forget(chat_id, chunk)
        return ok

    async def _strip(self, bot: Bot, chat_id: int, ids: list[int]) -> None:
        """Too old to delete: remove the buttons so nothing stale can be pressed, then forget them. Once Telegram asks
        to wait (or can't be reached) the rest is left for the sweeper."""
        for i, mid in enumerate(ids):
            try:
                await bot.edit_message_reply_markup(chat_id=chat_id, message_id=mid, reply_markup=None)
            except (TelegramRetryAfter, TelegramNetworkError):
                return await self._later(chat_id, ids[i:])
            except TelegramAPIError:
                pass
            await self._forget(chat_id, [mid])

    async def _later(self, chat_id: int, ids: list[int]) -> None:
        """Try these again after a growing pause (1, 2, 4... minutes, at most an hour): a short outage must not make
        the bot forget messages it still has to remove."""
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            await self.db.execute(f"UPDATE tracked SET delete_after=?+MIN(3600, 60 << attempts), attempts=attempts+1 "
                                  f"WHERE chat_id=? AND message_id IN ({marks})", (int(time.time()), chat_id, *chunk))

    async def _forget(self, chat_id: int, ids: list[int]) -> None:
        marks = ",".join("?" * len(ids))
        await self.db.execute(f"DELETE FROM tracked WHERE chat_id=? AND message_id IN ({marks})", (chat_id, *ids))

    async def finalize_request(self, req_id: int) -> None:
        """A payment was decided: its admin cards get a deletion time (0 hours = keep them)."""
        hours = self.settings.get("cleanup_hours")
        if hours and hours > 0:
            await self.db.execute("UPDATE tracked SET delete_after=? WHERE req_id=? AND kind='card'",
                                  (int(time.time()) + hours * 3600, req_id))

    async def sweep(self, bot: Bot, now: int | None = None) -> None:
        if not self.enabled:
            return
        now = now or int(time.time())
        rows = await self.db.fetchall(
            "SELECT chat_id, message_id, created_at FROM tracked WHERE delete_after IS NOT NULL AND delete_after<=? "
            "AND kind NOT IN ('keep','action') LIMIT 500", (now,))
        fresh: dict[int, list[int]] = {}
        stale: dict[int, list[int]] = {}
        for r in rows:
            target = stale if self._too_old(r["chat_id"], r["created_at"], now) else fresh
            target.setdefault(r["chat_id"], []).append(r["message_id"])
        for chat_id, ids in fresh.items():
            await self._delete(bot, chat_id, ids)
        for chat_id, ids in stale.items():
            await self._strip(bot, chat_id, ids)
        await self.db.execute("DELETE FROM tracked WHERE attempts>=?", (MAX_ATTEMPTS,))
        # screens/actions nobody will ever touch again: forget rows older than 30 days (table stays small).
        # 'keep' rows stay forever: they also stop a later button press from overwriting the message.
        await self.db.execute("DELETE FROM tracked WHERE kind IN ('screen','action') AND created_at>0 "
                              "AND created_at<?", (now - 30 * 86400,))
