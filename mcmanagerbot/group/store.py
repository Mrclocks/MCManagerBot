"""Group data: the groups the bot manages, their settings, members seen, warnings, notes, filters, blocklist."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..context import AppContext

# every group setting and its default
DEFAULT_BLOCKLIST = ("کیر", "کیری", "تخمی", "کس کش", "کص کش", "حرومزاده", "حرومی", "جنده", "مادرجنده", "جاکش",
                     "کونکش", "کون", "کسشر", "کسشعر")

DEFAULT_CONF: dict[str, Any] = {
    "welcome_on": False,
    "welcome_rich": False,        # send the welcome as a rich message
    "welcome": "سلام {mention} 👋\nبه <b>{chatname}</b> خوش آمدی!",
    "goodbye_on": False,
    "goodbye": "👋 کاربر {first} از گروه رفت.",
    "clean_welcome": True,        # only the latest welcome stays in the group
    "last_welcome": None,         # message id of the latest welcome
    "clean_service": False,       # delete "X joined / left" service messages
    "rules": "",
    "rules_rich": False,
    "help_rich": False,
    "private_notices": True,      # errors / hints only the sender sees (ephemeral); off = a reply that disappears
    "warn_limit": 4,
    "warn_mode": "ban",           # ban | mute | kick
    "warn_time": 0,               # seconds; 0 = forever (for ban / mute)
    "warn_expire": 0,             # seconds after which a warning stops counting; 0 = never
    "flood_limit": 0,             # messages in FLOOD_WINDOW seconds; 0 = off
    "flood_mode": "mute",         # ban | mute | kick
    "flood_time": 3600,           # seconds of the flood mute / ban; 0 = forever
    "locks": [],
    "captcha_on": False,
    "captcha_time": 180,          # seconds to answer the sum before being removed
    "blocklist_mode": "warn",     # what happens at bl_strikes: delete (nothing more) | warn | mute | kick | ban
    "bl_strikes": 3,              # banned words written this many times (within STRIKE_WINDOW) -> blocklist_mode
    "bl_time": 86400,             # seconds of a blocklist mute / ban; 0 = forever
    "bl_notice": True,            # "your message was removed" in the group (disappears after a minute)
    "lock_notice": True,          # the same for locked content
    "allowed_links": [],          # links / domains / @channels a link lock lets through
    "newbie_time": 0,             # seconds a newcomer may only send plain text; 0 = off
    "clean_commands": 0,          # seconds after which commands and the bot's answers to them are removed; 0 = keep
    "mod_default": ["ban", "delete", "mute", "pin", "warn"],      # what a new limited admin may do (MOD_PERMS)
    "last_error": "",             # the latest message the bot could not send in this group (shown in the panel)
    "log_chat": None,             # channel / group the moderation log is written to (modlog.py); None = no log
    "log_title": "",              # its title when it was set (for the panel)
    "ai_on": False,               # answer questions in this group
    "ai_mention": True,           # @bot question
    "ai_reply": True,             # a reply to one of the bot's AI answers is a follow-up question
    "ai_reply_ask": "all",        # who may use /ask as a reply to someone else's message: "all" | "admins"
    "ai_user_daily": 20,          # questions per member per day (admins unlimited)
    "ai_cooldown": 30,            # seconds between two questions of the same member (admins exempt)
    "ai_vision": True,            # a screenshot with the question is shown to the model (vision models)
    "ai_auto": 0,                 # answer a question nobody replied to after this many seconds (0 = off)
}
STRIKE_WINDOW = 86400             # a strike older than this is forgotten (the count starts again)
CACHE_TTL = 120                   # seconds the blocklist / quick replies of a group are kept in memory
SEEN_EVERY = 6 * 3600             # a member's name is written again at most this often (unless it changed)


# every table that belongs to one group (a group's quick replies with chat_id NULL belong to all groups)
TABLES = ("groups", "group_members", "group_warns", "group_replies", "group_blocklist", "group_captcha",
          "group_reply_off", "group_strikes", "group_approved", "gban_hits", "gh_subs", "gh_msgs", "tracked",
          "ai_answers", "group_mods")
# rows that name a message of the group: a supergroup numbers its messages from 1 again, so after a migration these
# would point at other (newer) messages of the new chat - they are dropped instead of moved
MESSAGE_TABLES = ("tracked", "gh_msgs", "ai_answers")


class Groups:
    """Cached per-group settings (one JSON column per group)."""

    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self._conf: dict[int, dict[str, Any]] = {}
        self._known: set[int] = set()
        self._words: dict[int, tuple[float, list[str]]] = {}
        self._replies: dict[int, tuple[float, list]] = {}
        from ..services.cleaner import Recent
        self._seen: dict[tuple[int, int], tuple[float, str | None, str]] = Recent(50000)
        self._approved: dict[int, tuple[float, set[int]]] = {}
        self._joined: dict[tuple[int, int], int] = Recent(50000)
        self._saving = asyncio.Lock()                 # settings are one JSON column: one read-change-write at a time

    def changed(self, chat_id: int | None = None) -> None:
        """The blocklist or the quick replies changed (None: for every group, e.g. a shared reply)."""
        if chat_id is None:
            self._words.clear()
            self._replies.clear()
            self._approved.clear()
        else:
            self._words.pop(chat_id, None)
            self._replies.pop(chat_id, None)
            self._approved.pop(chat_id, None)

    async def words(self, chat_id: int) -> list[str]:
        hit = self._words.get(chat_id)
        if hit and time.monotonic() - hit[0] < CACHE_TTL:
            return hit[1]
        rows = await self.db.fetchall("SELECT word FROM group_blocklist WHERE chat_id=?", (chat_id,))
        words = [r["word"] for r in rows]
        self._words[chat_id] = (time.monotonic(), words)
        return words

    async def replies(self, chat_id: int) -> list:
        """The enabled quick replies of this group: its own first, then the shared ones it has not switched off."""
        hit = self._replies.get(chat_id)
        if hit and time.monotonic() - hit[0] < CACHE_TTL:
            return hit[1]
        rows = await self.db.fetchall(
            "SELECT * FROM group_replies WHERE enabled=1 AND (chat_id=? OR (chat_id IS NULL AND id NOT IN "
            "(SELECT reply_id FROM group_reply_off WHERE chat_id=?))) ORDER BY chat_id IS NULL, sort, id",
            (chat_id, chat_id))
        self._replies[chat_id] = (time.monotonic(), rows)
        return rows

    @property
    def db(self):
        return self.ctx.db

    async def known(self, chat_id: int) -> bool:
        """The bot manages this group (it is registered and the bot is in it)."""
        if chat_id in self._known:
            return True
        if await self.db.scalar("SELECT 1 FROM groups WHERE chat_id=? AND active=1", (chat_id,)):
            self._known.add(chat_id)
            return True
        return False

    async def register(self, chat_id: int, title: str, added_by: int | None) -> bool:
        """The bot manages this group (again). A group seen for the first time gets the default blocklist; a group the
        bot comes back to keeps everything it had. Returns True for a new group."""
        new = await self.db.scalar("SELECT 1 FROM groups WHERE chat_id=?", (chat_id,)) is None
        await self.db.execute(
            "INSERT INTO groups(chat_id, title, added_by, added_at, active) VALUES(?,?,?,?,1) "
            "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, active=1",
            (chat_id, title or "", added_by, int(time.time())))
        if new:
            await self.db.batch([("INSERT OR IGNORE INTO group_blocklist(chat_id, word) VALUES(?,?)", (chat_id, w))
                                 for w in DEFAULT_BLOCKLIST])
        self._known.add(chat_id)
        return new

    async def deactivate(self, chat_id: int) -> None:
        """The bot left / was removed: the group's settings stay for when it comes back."""
        await self.db.execute("UPDATE groups SET active=0 WHERE chat_id=?", (chat_id,))
        await self.db.execute("DELETE FROM group_captcha WHERE chat_id=?", (chat_id,))
        self._known.discard(chat_id)

    async def reset_blocklist(self, chat_id: int) -> None:
        await self.db.execute("DELETE FROM group_blocklist WHERE chat_id=?", (chat_id,))
        await self.db.batch([("INSERT OR IGNORE INTO group_blocklist(chat_id, word) VALUES(?,?)", (chat_id, w))
                             for w in DEFAULT_BLOCKLIST])
        self.changed(chat_id)

    # settings that belong to one group only and are never copied to another
    OWN_KEYS = ("last_error", "last_welcome", "log_chat", "log_title", "mod_default")

    async def copy_settings(self, src: int, dst: int) -> int:
        """Give group `dst` the settings of group `src`: every setting (texts, locks, captcha, warnings, flood, allowed
        links...) and the banned-word list. Its log channel, warnings, members and quick replies stay its own.
        Returns how many banned words it has now."""
        async with self._saving:
            conf = await self.conf(src)
            mine = await self.conf(dst)
            new = {k: (mine[k] if k in self.OWN_KEYS else v) for k, v in conf.items()}
            # a copy, not the same lists (locks, allowed links): changing one group later must not change the other
            stored = json.loads(json.dumps({k: v for k, v in new.items() if DEFAULT_CONF.get(k, object()) != v}))
            words = [r["word"] for r in await self.db.fetchall("SELECT word FROM group_blocklist WHERE chat_id=?", (src,))]
            await self.db.batch([("UPDATE groups SET conf=? WHERE chat_id=?", (json.dumps(stored, ensure_ascii=False), dst)),
                                 ("DELETE FROM group_blocklist WHERE chat_id=?", (dst,))]
                                + [("INSERT OR IGNORE INTO group_blocklist(chat_id, word) VALUES(?,?)", (dst, w))
                                   for w in words])
            self._conf[dst] = {**DEFAULT_CONF, **stored}
            self.changed(dst)
        from ..services import history                   # (the settings can be taken back; the word list cannot)
        await history.record(self.ctx, f"g:{dst}", mine, new)
        return len(words)

    async def forget(self, chat_id: int) -> None:
        """Remove a group and everything it had, for good."""
        for table in TABLES:
            await self.db.execute(f"DELETE FROM {table} WHERE chat_id=?", (chat_id,))
        await self.db.execute("DELETE FROM setting_history WHERE scope=?", (f"g:{chat_id}",))
        self._known.discard(chat_id)
        self._conf.pop(chat_id, None)
        self._joined.clear()
        self.changed(chat_id)
        from ..ai import docs                            # its own AI docs, notes and brief are kept by source
        await docs.forget_group(self.ctx, chat_id)

    async def migrate(self, old: int, new: int) -> None:
        """A group became a supergroup (new id): everything moves with it atomically."""
        ops = [(f"DELETE FROM {table} WHERE chat_id=?", (old,)) if table in MESSAGE_TABLES else
               (f"UPDATE OR REPLACE {table} SET chat_id=? WHERE chat_id=?", (new, old)) for table in TABLES]
        ops.append(("UPDATE group_captcha SET message_id=NULL WHERE chat_id=?", (new,)))   # same reason
        # the old group's "bot left" update may come first: the new supergroup is still managed
        ops.append(("UPDATE groups SET active=1 WHERE chat_id=?", (new,)))
        ops.append(("UPDATE setting_history SET scope=? WHERE scope=?", (f"g:{new}", f"g:{old}")))
        await self.db.batch(ops)
        self._known.discard(old)
        self._conf.pop(old, None)
        self._conf.pop(new, None)                    # (defaults may have been remembered for it before the move)
        self._joined.clear()
        self.changed(old)
        self.changed(new)
        from ..ai import docs
        await docs.move_group(self.ctx, old, new)

    async def _load(self, chat_id: int) -> dict[str, Any]:
        """The remembered settings themselves (never given out: see `conf`)."""
        if chat_id not in self._conf:
            raw = await self.db.scalar("SELECT conf FROM groups WHERE chat_id=?", (chat_id,), "{}")
            self._conf[chat_id] = {**DEFAULT_CONF, **json.loads(raw or "{}")}
        return self._conf[chat_id]

    async def conf(self, chat_id: int) -> dict[str, Any]:
        """A copy the caller may change (settings are plain values and flat lists: no deep copy for every message)."""
        return {k: list(v) if isinstance(v, list) else v for k, v in (await self._load(chat_id)).items()}

    async def get(self, chat_id: int, key: str) -> Any:
        v = (await self._load(chat_id))[key]
        return list(v) if isinstance(v, list) else v

    async def set(self, chat_id: int, **values: Any) -> None:
        unknown = set(values) - set(DEFAULT_CONF)
        if unknown:
            raise KeyError(f"unknown group settings: {sorted(unknown)}")
        async with self._saving:                         # two changes at once must not undo each other
            conf = await self.conf(chat_id)
            before = {k: conf[k] for k in values}
            conf.update(values)
            stored = {k: v for k, v in conf.items() if DEFAULT_CONF.get(k, object()) != v}
            await self.db.execute("UPDATE groups SET conf=? WHERE chat_id=?",
                                  (json.dumps(stored, ensure_ascii=False), chat_id))
            self._conf[chat_id] = conf
        from ..services import history                   # 📜 a person's change can be taken back
        await history.record(self.ctx, f"g:{chat_id}", before, values)

    # ---- members seen (so @username works for people who are not in the bot's private users) -------------
    async def seen(self, chat_id: int, user) -> None:
        key, now = (chat_id, user.id), time.monotonic()
        last = self._seen.get(key)
        if last and now - last[0] < SEEN_EVERY and last[1] == user.username and last[2] == user.full_name:
            return                                   # nothing new: no write for every message
        self._seen[key] = (now, user.username, user.full_name)
        ops = []
        if user.username:            # a username belongs to one person: whoever had it before no longer does
            ops.append(("UPDATE group_members SET username=NULL WHERE username=? COLLATE NOCASE AND user_id<>?",
                        (user.username, user.id)))
        ops.append((
            "INSERT INTO group_members(chat_id, user_id, username, first_name, last_seen) VALUES(?,?,?,?,?) "
            "ON CONFLICT(chat_id, user_id) DO UPDATE SET username=excluded.username, first_name=excluded.first_name, "
            "last_seen=excluded.last_seen",
            (chat_id, user.id, user.username, user.full_name, int(time.time()))))
        await self.db.batch(ops)

    async def by_username(self, chat_id: int, username: str) -> tuple[int, str] | None:
        username = username.lstrip("@")
        row = await self.db.fetchone("SELECT user_id, first_name FROM group_members WHERE chat_id=? AND "
                                     "username=? COLLATE NOCASE ORDER BY last_seen DESC", (chat_id, username))
        if row is None:
            row = await self.db.fetchone("SELECT id AS user_id, first_name FROM users WHERE username=? COLLATE NOCASE "
                                         "ORDER BY last_seen DESC", (username,))
        return (row["user_id"], row["first_name"] or username) if row else None

    async def name_of(self, chat_id: int, user_id: int) -> str | None:
        found = await self.person(chat_id, user_id)
        return found[0] if found else None

    async def person(self, chat_id: int, user_id: int) -> tuple[str, str | None] | None:
        """(name, username) of someone the bot has seen in this group or in private."""
        row = await self.db.fetchone("SELECT first_name, username FROM group_members WHERE chat_id=? AND user_id=?",
                                     (chat_id, user_id))
        if row is None or not row["first_name"]:
            row = await self.db.fetchone("SELECT first_name, username FROM users WHERE id=?", (user_id,)) or row
        return (row["first_name"] or "", row["username"]) if row else None

    # ---- newcomers --------------------------------------------------------------------------------------
    async def joined(self, chat_id: int, user_id: int, when: int | None) -> None:
        """When this member (last) joined; None = not a newcomer (e.g. added by an admin)."""
        await self.db.execute(
            "INSERT INTO group_members(chat_id, user_id, last_seen, joined_at) VALUES(?,?,?,?) "
            "ON CONFLICT(chat_id, user_id) DO UPDATE SET joined_at=excluded.joined_at",
            (chat_id, user_id, int(time.time()), when))
        self._joined[(chat_id, user_id)] = when or 0

    async def joined_at(self, chat_id: int, user_id: int) -> int:
        """Unix time the member joined (0 = unknown / long ago / added by an admin)."""
        key = (chat_id, user_id)
        if key not in self._joined:
            self._joined[key] = await self.db.scalar(
                "SELECT joined_at FROM group_members WHERE chat_id=? AND user_id=?", key, 0) or 0
        return self._joined[key]

    # ---- trusted members (exempt from locks, blocklist, flood and newcomer limits) ------------------------
    async def approved_ids(self, chat_id: int) -> set[int]:
        hit = self._approved.get(chat_id)
        if hit and time.monotonic() - hit[0] < CACHE_TTL:
            return hit[1]
        ids = {r["user_id"] for r in await self.db.fetchall("SELECT user_id FROM group_approved WHERE chat_id=?",
                                                             (chat_id,))}
        self._approved[chat_id] = (time.monotonic(), ids)
        return ids

    async def approve(self, chat_id: int, user_id: int, name: str, by_id: int | None) -> bool:
        """True when the member was not approved yet."""
        new = user_id not in await self.approved_ids(chat_id)
        await self.db.execute("INSERT INTO group_approved(chat_id, user_id, name, by_id, ts) VALUES(?,?,?,?,?) "
                              "ON CONFLICT(chat_id, user_id) DO UPDATE SET name=excluded.name",
                              (chat_id, user_id, name or "", by_id, int(time.time())))
        self._approved.pop(chat_id, None)
        return new

    async def unapprove(self, chat_id: int, user_id: int) -> bool:
        n = await self.db.rowcount("DELETE FROM group_approved WHERE chat_id=? AND user_id=?", (chat_id, user_id))
        self._approved.pop(chat_id, None)
        return n > 0

    # ---- limited admins (made with /promote; what each may do is in `perms`, see MOD_PERMS) ----------------
    async def mod_perms(self, chat_id: int, user_id: int) -> set[str] | None:
        """What this limited admin may do; None when they are not one."""
        raw = await self.db.scalar("SELECT perms FROM group_mods WHERE chat_id=? AND user_id=?", (chat_id, user_id))
        return None if raw is None else {p for p in raw.split(",") if p}

    async def mods(self, chat_id: int) -> list:
        return await self.db.fetchall("SELECT user_id, name, perms FROM group_mods WHERE chat_id=? ORDER BY ts",
                                      (chat_id,))

    async def set_mod(self, chat_id: int, user_id: int, name: str, perms, by_id: int | None) -> None:
        await self.db.execute(
            "INSERT INTO group_mods(chat_id, user_id, name, perms, by_id, ts) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(chat_id, user_id) DO UPDATE SET name=excluded.name, perms=excluded.perms",
            (chat_id, user_id, name or "", ",".join(sorted(perms)), by_id, int(time.time())))

    async def remove_mod(self, chat_id: int, user_id: int) -> None:
        await self.db.execute("DELETE FROM group_mods WHERE chat_id=? AND user_id=?", (chat_id, user_id))

    # ---- blocklist strikes ---------------------------------------------------------------------------------
    async def strike(self, chat_id: int, user_id: int, now: int | None = None) -> int:
        """One more banned-word message from this member; returns how many within STRIKE_WINDOW (this one included)."""
        now = int(time.time()) if now is None else now
        async with self.db.write_lock():
            row = await self.db.fetchone("SELECT count, ts FROM group_strikes WHERE chat_id=? AND user_id=?",
                                         (chat_id, user_id))
            count = row["count"] + 1 if row and now - row["ts"] < STRIKE_WINDOW else 1
            await self.db.execute("INSERT INTO group_strikes(chat_id, user_id, count, ts) VALUES(?,?,?,?) "
                                  "ON CONFLICT(chat_id, user_id) DO UPDATE SET count=excluded.count, ts=excluded.ts",
                                  (chat_id, user_id, count, now))
            return count

    async def reset_strikes(self, chat_id: int, user_id: int) -> None:
        await self.db.execute("DELETE FROM group_strikes WHERE chat_id=? AND user_id=?", (chat_id, user_id))

    # ---- warnings --------------------------------------------------------------------------------------
    async def _since(self, chat_id: int) -> int:
        """Warnings older than this (unix time) no longer count."""
        expire = await self.get(chat_id, "warn_expire")
        return int(time.time()) - expire if expire else 0

    async def warn(self, chat_id: int, user_id: int, reason: str, by_id: int | None) -> tuple[int, int]:
        since = await self._since(chat_id)
        if since:                                    # expired warnings are gone for good
            await self.db.execute("DELETE FROM group_warns WHERE chat_id=? AND user_id=? AND ts<?",
                                  (chat_id, user_id, since))
        wid = await self.db.execute("INSERT INTO group_warns(chat_id, user_id, reason, by_id, ts) VALUES(?,?,?,?,?)",
                                    (chat_id, user_id, reason, by_id, int(time.time())))
        return wid, await self.warn_count(chat_id, user_id)

    async def warn_count(self, chat_id: int, user_id: int) -> int:
        return await self.db.scalar("SELECT COUNT(*) FROM group_warns WHERE chat_id=? AND user_id=? AND ts>=?",
                                    (chat_id, user_id, await self._since(chat_id)), 0)

    async def warns(self, chat_id: int, user_id: int) -> list:
        return await self.db.fetchall("SELECT id, reason, ts FROM group_warns WHERE chat_id=? AND user_id=? AND ts>=? "
                                      "ORDER BY id", (chat_id, user_id, await self._since(chat_id)))

    async def unwarn_last(self, chat_id: int, user_id: int) -> bool:
        return await self.db.rowcount(
            "DELETE FROM group_warns WHERE id=(SELECT MAX(id) FROM group_warns WHERE chat_id=? AND user_id=? AND ts>=?)",
            (chat_id, user_id, await self._since(chat_id))) > 0

    async def unwarn_id(self, chat_id: int, warn_id: int) -> int | None:
        uid = await self.db.scalar("SELECT user_id FROM group_warns WHERE id=? AND chat_id=?", (warn_id, chat_id))
        if uid is not None:
            await self.db.execute("DELETE FROM group_warns WHERE id=?", (warn_id,))
        return uid

    async def reset_warns(self, chat_id: int, user_id: int) -> int:
        return await self.db.rowcount("DELETE FROM group_warns WHERE chat_id=? AND user_id=?", (chat_id, user_id))
