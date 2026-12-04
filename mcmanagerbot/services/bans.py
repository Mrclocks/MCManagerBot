"""Banning people from the bot, and optionally from every group the bot manages.

A ban is always kept by the person's numeric Telegram id, never by their username: changing the username (or
creating a new one) does not lift it. An @username is only used to find the id, from what the bot has seen.

users.banned:  0 = not banned  ·  1 = banned from the bot  ·  2 = banned from the bot and from every managed group
(a "global" ban: whoever is banned that way is removed from a group as soon as they join it or write in it).
The groups a global ban removed someone from are remembered (gban_hits), so lifting it unbans them only there and
never undoes a group's own ban.
"""
from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from ..core.utils import ascii_digits

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger("mcmanagerbot.bans")

NONE, BOT, GLOBAL = 0, 1, 2
LEVEL_FA = {NONE: "✅ عادی", BOT: "⛔️ مسدود از ربات", GLOBAL: "🌐 مسدود از ربات و همه‌ی گروه‌ها"}
MAX_ID = 10 ** 16
_USERNAME = re.compile(r"^(?:https?://)?(?:t\.me/|telegram\.me/)?@?([A-Za-z][A-Za-z0-9_]{3,31})/?$", re.I)


def parse_id(text: str) -> int | None:
    """A numeric Telegram user id (Persian digits too); None when the text is not one."""
    t = ascii_digits((text or "").strip())
    if t.isdecimal() and 0 < int(t) < MAX_ID:
        return int(t)
    return None


def parse_username(text: str) -> str | None:
    """@name, name or t.me/name -> name (Telegram's username rules); None when the text is not one."""
    m = _USERNAME.match((text or "").strip())
    return m.group(1) if m and not m.group(1).isdecimal() else None


async def find(ctx: "AppContext", text: str) -> tuple[int | None, str]:
    """Who `text` (a numeric id or an @username) is. Returns (id, "") or (None, why not)."""
    uid = parse_id(text)
    if uid is not None:
        return uid, ""
    name = parse_username(text)
    if name is None:
        return None, "⚠️ یک آیدی عددی (مثلاً <code>123456789</code>) یا یک یوزرنیم (مثلاً <code>@name</code>) بفرستید."
    row = await ctx.db.fetchone("SELECT id, last_seen AS ts FROM users WHERE username=? COLLATE NOCASE "
                                "UNION ALL SELECT user_id, last_seen FROM group_members WHERE username=? COLLATE NOCASE "
                                "ORDER BY ts DESC LIMIT 1", (name, name))
    if row is None:
        return None, (f"⚠️ کاربر @{name} را نمی‌شناسم (هنوز نه ربات را استارت کرده و نه در گروه‌ها دیده شده).\n"
                      "تلگرام به ربات‌ها اجازه نمی‌دهد یوزرنیم یک شخص را به آیدی تبدیل کنند؛ آیدی عددی‌اش را بفرستید.")
    return row[0], ""


async def level_of(ctx: "AppContext", uid: int) -> int:
    return int(await ctx.db.scalar("SELECT banned FROM users WHERE id=?", (uid,), 0) or 0)


# ---- global bans (cached: checked for every group message) ------------------------------------------------------
_GLOBAL: dict[int, set[int]] = {}               # id(ctx) -> the globally banned ids


async def _global(ctx: "AppContext") -> set[int]:
    ids = _GLOBAL.get(id(ctx))
    if ids is None:
        ids = {r[0] for r in await ctx.db.fetchall("SELECT id FROM users WHERE banned=?", (GLOBAL,))}
        _GLOBAL[id(ctx)] = ids
    return ids


async def globally_banned(ctx: "AppContext", uid: int) -> bool:
    return uid in await _global(ctx)


def forget(ctx: "AppContext | None" = None) -> None:
    if ctx is None:
        _GLOBAL.clear()
    else:
        _GLOBAL.pop(id(ctx), None)


async def remove_from_group(bot: Bot, ctx: "AppContext", chat_id: int, uid: int) -> bool:
    """Ban a globally banned person in one group (not its admins). True when Telegram took it."""
    from ..group.common import is_admin
    if await is_admin(bot, chat_id, uid):
        return False
    try:
        await bot.ban_chat_member(chat_id, uid)
    except TelegramAPIError as e:
        log.info("global ban of %s in %s failed: %s", uid, chat_id, e)
        return False
    await ctx.db.execute("INSERT OR IGNORE INTO gban_hits(user_id, chat_id, ts) VALUES(?,?,?)",
                         (uid, chat_id, int(time.time())))
    return True


async def set_level(bot: Bot, ctx: "AppContext", uid: int, level: int, by_id: int | None) -> tuple[bool, int]:
    """Ban (1 / 2) or unban (0) someone; someone the bot has never seen is remembered by id, so the ban holds when they
    arrive. Returns (changed, in how many groups they were banned / unbanned now). Bot admins can't be banned."""
    if level not in LEVEL_FA:
        raise ValueError(level)
    if level and await ctx.role_of(uid):
        return False, 0
    old = await level_of(ctx, uid)
    if old == level:
        return False, 0
    now = int(time.time())
    # last_seen 0 marks someone who has not used the bot yet (see CoreMiddleware._register)
    await ctx.db.execute("INSERT INTO users(id, first_name, banned, created_at, last_seen) VALUES(?, '', ?, ?, 0) "
                         "ON CONFLICT(id) DO UPDATE SET banned=excluded.banned", (uid, level, now))
    forget(ctx)
    ctx.forget_user(uid)
    await ctx.audit(by_id, {NONE: "unban", BOT: "ban", GLOBAL: "gban"}[level], str(uid))
    groups_done = 0
    if level == GLOBAL:
        for row in await ctx.db.fetchall("SELECT chat_id FROM groups WHERE active=1"):
            groups_done += await remove_from_group(bot, ctx, row[0], uid)
    elif old == GLOBAL:                          # lifted: only where the global ban did it
        for row in await ctx.db.fetchall("SELECT chat_id FROM gban_hits WHERE user_id=?", (uid,)):
            try:
                await bot.unban_chat_member(row[0], uid, only_if_banned=True)
                groups_done += 1
            except TelegramAPIError as e:
                log.info("lifting the global ban of %s in %s failed: %s", uid, row[0], e)
        await ctx.db.execute("DELETE FROM gban_hits WHERE user_id=?", (uid,))
    return True, groups_done
