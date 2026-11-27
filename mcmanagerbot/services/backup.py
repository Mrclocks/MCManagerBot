"""Database backups delivered inside Telegram."""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

from ..context import AppContext


async def make_backup_bytes(ctx: AppContext) -> tuple[bytes, str]:
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "backup.db"
        await ctx.db.backup_to(out)
        return out.read_bytes(), f"mcmanagerbot-{time.strftime('%Y%m%d-%H%M')}.db"
