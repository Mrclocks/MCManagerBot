"""Key/value settings stored as JSON, cached in memory."""
from __future__ import annotations

import json
from typing import Any

from ..db import Database

DEFAULTS: dict[str, Any] = {
    "maintenance": False,        # bot closed for non-admins
    "notify_new_user": False,    # tell owner about each new user
    "show_lang_button": True,    # "🌐 Language / زبان" button at the bottom of the main menu
    "show_admin_button": True,   # show "🛠 پنل مدیریت" on the admins' main menu
    "throttle_ms": 400,          # min gap between actions of one user
    "price_per_day": 1.0,        # USD
    "min_days": 1,
    "max_days": 90,
    "order_ttl_hours": 24,       # unpaid orders expire after this
    "max_open_orders": 3,        # per user: unpaid / unreviewed orders at the same time
    "reminder_hours": 12,        # remind the user this long before the ad ends
    "max_ad_messages": 10,       # messages per ad (an album counts each photo)
    "backup_daily": True,        # send a DB backup to the owner every day
    "last_backup_ts": 0,
    "payment_mode": "manual",    # manual | semi | auto  (on-chain verification of USDT TXIDs)
    "pay_tolerance_percent": 1,  # accept payments up to this % below the price (exchange fees)
    "publish_approval": "auto",  # auto: publish right after the buyer confirms | manual: an admin approves each ad first
    "cleanup_enabled": True,     # automatic chat clean-up (see services/cleaner.py)
    "cleanup_hours": 24,         # admin order cards are removed this long after the order is decided (0 = keep)
    "pay_min_amount": 1,         # USD: smallest amount for donations / service payments
    "manual_wallet_admins": False,  # may support admins type a wallet address by hand in a payment request?
    "publish_mode": "forward",   # how ads are posted: "forward" (exact, keeps premium emoji) | "copy"
    "cleanup_inputs": True,      # remove the messages users/admins type once they are handled
    "unique_amount": True,       # give every open order a unique amount (+ a few cents) so a payment can't be
                                 # claimed by someone else; auto mode then requires the exact amount
    "archive_chat_id": 0,        # private group/channel where ads are frozen (snapshotted) before review/publishing
    "archive_title": "",
    "health_check_hours": 6,     # check the bot's rights in destinations/archive every N hours (0 = off)
    "health_last_ts": 0,
    "health_state": {},          # last known problem per chat (alerts only when something changes)
    "support_max_pending": 5,    # user messages allowed in a ticket before an admin answers
    "service_max_open": 3,       # open service requests per user
    "ad_nudge_hours": 24,        # remind buyers who paid but never sent their ad (0 = off)
}


class Settings:
    def __init__(self, db: Database):
        self.db = db
        self._cache: dict[str, Any] = {}

    async def load(self) -> None:
        rows = await self.db.fetchall("SELECT key, value FROM settings")
        self._cache = {r["key"]: json.loads(r["value"]) for r in rows}

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._cache:
            return self._cache[key]
        return DEFAULTS.get(key, default)

    async def set(self, key: str, value: Any) -> None:
        await self.db.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self._cache[key] = value

    async def toggle(self, key: str) -> bool:
        new = not bool(self.get(key))
        await self.set(key, new)
        return new
