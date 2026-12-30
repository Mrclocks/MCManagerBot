"""Key/value settings stored as JSON, cached in memory."""
from __future__ import annotations

import copy
import json
from typing import Any

from ..db import Database

DEFAULTS: dict[str, Any] = {
    "maintenance": False,        # bot closed for non-admins
    "notify_new_user": False,    # tell owner about each new user
    "show_admin_button": True,   # show "🛠 پنل مدیریت" on the admins' main menu
    "groups_open": False,        # may anyone add the bot to their group (False: only the bot's owner / admins)
    "group_rich": True,          # rich messages allowed in groups (off: everything is sent as a simple message)
    "throttle_ms": 400,          # min gap between actions of one user
    "msg_rate_limit": 30,        # messages one user may send per minute (admins exempt); more are ignored
    "ticket_new_per_hour": 6,    # new conversations one user may start per hour (closing + reopening can't flood admins)
    "backup_daily": True,        # send a DB backup to the owner every day
    "last_backup_ts": 0,
    "last_backup_ok": 0,         # when a daily backup last reached an owner (health page)
    "bc_scheduled": None,        # a broadcast waiting for its time: {admin, mid, btn, aud, at}
    "bc_running": None,          # progress of the broadcast being sent (to continue it after a restart)
    "cleanup_enabled": True,     # automatic chat clean-up (see services/cleaner.py)
    "cleanup_hours": 24,         # decided payment cards are removed from the admins' chat after this (0 = keep)
    "cleanup_inputs": True,      # remove the messages users/admins type once they are handled
    "pay_min_amount": 1,         # USD: smallest donation
    "pay_ttl_hours": 24,         # unpaid donations / payment requests expire after this
    "ticket_max_pending": 5,     # user messages allowed in a conversation before an admin answers
    "ticket_max_open": 3,        # open feature requests / bug reports per user (each)
    "ticket_autoclose_days": 3,  # a conversation waiting for the user this long gets a reminder, a day later it closes (0 = off)
    # GitHub notifications in groups (see github/)
    "gh_token": "",              # the token, encrypted (core/secret.py)
    "gh_token_info": {},         # login, expiry, masked form, when it was checked
    "gh_interval": 60,           # seconds between two polls of a repository
    "gh_people": {},             # GitHub login (lower case) -> Telegram @username, for {author} and the like
    "gh_paused": False,          # GitHub refused the token: polling waits for a new one
    "gh_alerts": {},             # alerts the owner was already given (token expiring, repository lost...)
    "gh_pruned": 0,
    # forced channel membership: users must join every enabled channel before using the bot
    "force_join_enabled": True,
    "force_join_channels": [{"chat": "@MrClockHub", "url": "https://t.me/MrClockHub", "title": "MrClock Hub",
                             "enabled": True}],
    # AI answers from project docs (see ai/)
    "ai_on": False,
    "ai_main": None,            # ai_models.id
    "ai_backup": None,          # ai_models.id
    "ai_strong": None,          # ai_models.id: second try when the answer is not found (optional)
    "ai_embed": None,           # ai_models.id: embedding model for semantic search (optional)
    "ai_brief_model": None,     # ai_models.id: writes the project brief (default: strong, then main model)
    "ai_guide": True,           # answer from the user guide pages alone, when the source has enough of them
    "ai_brief_on": True,        # put the project brief (built once from the whole code) in every prompt
    "ai_brief_extra": {},       # admin addendum to the brief, per source ("_" = global)
    "ai_effort": "low",         # Claude thinking effort for the main / backup model
    "ai_effort_strong": "high", # ... and for the strong model
    "ai_rules": "",             # owner/admin free-text rules ("" = built-in default text)
    "ai_day_usd": 1.0,          # daily cap, USD (0 = no AI at all)
    "ai_month_usd": 10.0,
    "ai_docs": {"repo": "", "branch": "", "path": "docs", "url": "", "site": "", "include_code": True},
    "ai_docs_state": {"sha": "", "checked": 0, "error": "", "files": 0, "sections": 0, "tokens": 0},
    "ai_warned": {"day": 0, "level": 0},
    "ai_unpriced_daily": 200,   # questions/day (all groups) for models without a known price
}


class Settings:
    def __init__(self, db: Database):
        self.db = db
        self._cache: dict[str, Any] = {}

    async def load(self) -> None:
        rows = await self.db.fetchall("SELECT key, value FROM settings")
        self._cache = {r["key"]: json.loads(r["value"]) for r in rows}

    def get(self, key: str, default: Any = None) -> Any:
        # a copy, so a caller that edits a list/dict value can never change the cache or the defaults by accident
        if key in self._cache:
            return copy.deepcopy(self._cache[key])
        return copy.deepcopy(DEFAULTS.get(key, default))

    async def set(self, key: str, value: Any) -> None:
        await self.db.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self._cache[key] = copy.deepcopy(value)

    async def toggle(self, key: str) -> bool:
        new = not bool(self.get(key))
        await self.set(key, new)
        return new
