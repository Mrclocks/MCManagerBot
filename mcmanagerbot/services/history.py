"""📜 Settings history and ↩️ undo.

Every change an admin makes to a group's settings (from the panel or with a command in the group) or to the bot's
own settings screens is written here: which keys, the values before and after, who and when. Quick presses of the
same buttons (➕ ➕ ➕) within COALESCE seconds are one entry, so one ↩️ takes all of them back. The newest KEEP
entries of each group (and of the bot) are kept.

`ACTOR` is the person whose update is being handled (set by the middleware); a change made with no actor (the
scheduler, the bot itself) is not recorded. `LAST` is the entry the current update made: the screen drawn after it
gets a ↩️ button (see handlers/admin/nav.py)."""
from __future__ import annotations

import json
import time
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..context import AppContext

ACTOR: ContextVar[int | None] = ContextVar("settings_actor", default=None)
LAST: ContextVar[int | None] = ContextVar("settings_last_change", default=None)
_QUIET: ContextVar[bool] = ContextVar("settings_quiet", default=False)
COALESCE = 60
KEEP = 100
NOT_RECORDED = {"last_error", "last_welcome"}     # the bot's own bookkeeping, not a choice


def begin(user_id: int | None):
    """A new update: who it is from; no change made yet."""
    return ACTOR.set(user_id), LAST.set(None)


def end(tokens) -> None:
    ACTOR.reset(tokens[0])
    LAST.reset(tokens[1])


def _dump(v: dict) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


async def record(ctx: AppContext, scope: str, old: dict[str, Any], new: dict[str, Any],
                 by: int | None = None) -> int | None:
    """Write a change (only the keys whose value really changed). Returns the entry's id (None: nothing recorded)."""
    by = ACTOR.get() if by is None else by
    if by is None or _QUIET.get():
        return None
    keys = sorted(k for k in new if k not in NOT_RECORDED and old.get(k) != new[k])
    if not keys:
        return None
    # (a JSON round trip: lists are copied, not shared with the live settings)
    old = json.loads(_dump({k: old.get(k) for k in keys}))
    new = json.loads(_dump({k: new[k] for k in keys}))
    now = int(time.time())
    last = await ctx.db.fetchone("SELECT * FROM setting_history WHERE scope=? ORDER BY id DESC LIMIT 1", (scope,))
    if (last and not last["undone"] and last["by"] == by and now - last["ts"] <= COALESCE
            and sorted(json.loads(last["new"])) == keys):
        first = json.loads(last["old"])
        if first == new:                                   # pressed back to where it started: nothing changed
            await ctx.db.execute("DELETE FROM setting_history WHERE id=?", (last["id"],))
            LAST.set(None)
            return None
        await ctx.db.execute("UPDATE setting_history SET new=?, ts=? WHERE id=?", (_dump(new), now, last["id"]))
        hid = last["id"]
    else:
        hid = await ctx.db.execute("INSERT INTO setting_history(scope, old, new, by, ts) VALUES(?,?,?,?,?)",
                                  (scope, _dump(old), _dump(new), by, now))
        await ctx.db.execute("DELETE FROM setting_history WHERE scope=? AND id<=(SELECT id FROM setting_history "
                             "WHERE scope=? ORDER BY id DESC LIMIT 1 OFFSET ?)", (scope, scope, KEEP))
    LAST.set(hid)
    return hid


async def set_bot(ctx: AppContext, key: str, value: Any) -> None:
    """Change one of the bot's settings from an admin screen (recorded, so it can be taken back)."""
    old = ctx.settings.get(key)
    await ctx.settings.set(key, value)
    await record(ctx, "bot", {key: old}, {key: value})


async def current(ctx: AppContext, scope: str, keys) -> dict[str, Any]:
    if scope == "bot":
        return {k: ctx.settings.get(k) for k in keys}
    from ..group.common import groups
    conf = await groups(ctx).conf(int(scope[2:]))
    return {k: conf.get(k) for k in keys}


async def _apply(ctx: AppContext, scope: str, values: dict[str, Any]) -> None:
    tok = _QUIET.set(True)                                 # taking a change back is not a new change
    try:
        if scope == "bot":
            for k, v in values.items():
                await ctx.settings.set(k, v)
        else:
            from ..group.common import groups
            from ..group.store import DEFAULT_CONF
            await groups(ctx).set(int(scope[2:]), **{k: v for k, v in values.items() if k in DEFAULT_CONF})
    finally:
        _QUIET.reset(tok)


async def undo(ctx: AppContext, hid: int, by: int) -> tuple[bool, str]:
    """Take one entry back. Refused when it was already taken back, or when a key was changed again since (the newer
    change would be lost silently): the newer one is taken back first."""
    row = await ctx.db.fetchone("SELECT * FROM setting_history WHERE id=?", (hid,))
    if not row:
        return False, "این تغییر دیگر در تاریخچه نیست."
    if row["undone"]:
        return False, "این تغییر قبلاً برگردانده شده."
    if row["scope"].startswith("g:"):
        if not await ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=?", (int(row["scope"][2:]),)):
            return False, "این گروه دیگر ثبت نیست."
    old, new = json.loads(row["old"]), json.loads(row["new"])
    now = await current(ctx, row["scope"], new)
    if json.loads(_dump(now)) != new:
        return False, "این تنظیم بعد از آن دوباره تغییر کرده؛ اول تغییر جدیدتر را برگردانید."
    await _apply(ctx, row["scope"], old)
    await ctx.db.execute("UPDATE setting_history SET undone=1 WHERE id=?", (hid,))
    await ctx.audit(by, "setting_undo", f"{row['scope']} {', '.join(sorted(old))}")
    return True, "↩️ برگردانده شد."


async def entries(ctx: AppContext, scope: str, limit: int = 15, offset: int = 0) -> list:
    return await ctx.db.fetchall("SELECT * FROM setting_history WHERE scope=? ORDER BY id DESC LIMIT ? OFFSET ?",
                                 (scope, limit, offset))
