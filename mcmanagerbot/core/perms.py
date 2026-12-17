"""Roles and permissions."""
from __future__ import annotations

ROLE_NAMES = {"owner": "👑 مالک", "admin": "🛡 ادمین", "approver": "✅ تاییدکننده"}

# permission -> roles allowed
_PERMS: dict[str, set[str]] = {
    "payments": {"owner", "admin", "approver"},  # approve / reject donation and payment receipts
    "stats": {"owner", "admin", "approver"},
    "settings": {"owner", "admin"},             # menu, texts, buttons, forced join, limits...
    "users": {"owner", "admin"},                # ban / unban
    "broadcast": {"owner", "admin"},
    "support": {"owner", "admin"},              # answer feature requests, bug reports and personal messages
    "wallets": {"owner"},                       # payment addresses: owner only (money goes there)
    "admins": {"owner"},                        # manage admins
    "backup": {"owner"},
    "github_token": {"owner"},                  # the GitHub token (it can read private repositories)
    "ai_keys": {"owner"},                       # AI provider connections, API keys, model prices, money caps
}


def can(role: str | None, perm: str) -> bool:
    return role is not None and role in _PERMS.get(perm, set())
