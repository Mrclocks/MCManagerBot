"""Database backups delivered inside Telegram."""
from __future__ import annotations

import asyncio
import gzip
import tempfile
import time
from pathlib import Path

from ..context import AppContext

TG_LIMIT = 49 * 1024 * 1024        # a bot may send files up to 50 MB
TOO_LARGE = ("⚠️ دیتابیس بزرگ‌تر از حد ارسال فایل در تلگرام (۵۰ مگابایت) است؛ بکاپ را روی سرور بگیرید: "
             "<code>sudo mcmanagerbot backup</code> (بکاپ خودکار روزانه‌ی سرور هم در /var/lib/mcmanagerbot/backups است).")


def _gzip(path: Path) -> bytes:
    return gzip.compress(path.read_bytes(), compresslevel=6)


async def make_backup_bytes(ctx: AppContext) -> tuple[bytes | None, str]:
    """(file content, file name) of a consistent copy of the database; compressed (.db.gz) when it would be too large
    for Telegram, and None when even that is too large."""
    name = f"mcmanagerbot-{time.strftime('%Y%m%d-%H%M')}.db"
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "backup.db"
        await ctx.db.backup_to(out)
        if out.stat().st_size <= TG_LIMIT:
            return await asyncio.to_thread(out.read_bytes), name
        data = await asyncio.to_thread(_gzip, out)
        return (data, name + ".gz") if len(data) <= TG_LIMIT else (None, name)
