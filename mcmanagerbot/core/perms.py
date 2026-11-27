"""Roles and permissions."""
from __future__ import annotations

ROLE_NAMES = {"owner": "👑 مالک", "admin": "🛡 ادمین", "approver": "✅ تاییدکننده"}

# permission -> roles allowed
_PERMS: dict[str, set[str]] = {
    "orders": {"owner", "admin", "approver"},   # approve / reject orders
    "stats": {"owner", "admin", "approver"},
    "settings": {"owner", "admin"},             # prices, wallets, menu, texts...
    "users": {"owner", "admin"},                # ban / unban
    "broadcast": {"owner", "admin"},
    "support": {"owner", "admin"},              # answer support tickets / service requests
    "wallets": {"owner"},                       # payment addresses: owner only (money goes there)
    "admins": {"owner"},                        # manage admins
    "backup": {"owner"},
}


def can(role: str | None, perm: str) -> bool:
    return role is not None and role in _PERMS.get(perm, set())
