"""Finding the model a setting points at, together with its connection and API key (answers, the project brief and
semantic search all start here)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import crypto

if TYPE_CHECKING:
    from ..context import AppContext


async def load(ctx: AppContext, model_id: int | None) -> tuple[Any, Any]:
    """(model row, connection row), or (None, None) when either no longer exists."""
    m = await ctx.db.fetchone("SELECT * FROM ai_models WHERE id=?", (model_id,)) if model_id else None
    c = await ctx.db.fetchone("SELECT * FROM ai_conns WHERE id=?", (m["conn_id"],)) if m is not None else None
    return (m, c) if c is not None else (None, None)


async def key_of(ctx: AppContext, conn_row) -> str | None:
    """Decrypted API key ('' if none needed), or None if it can't be used (then marked for re-entry)."""
    if conn_row["status"] == "rekey":
        return None
    if not conn_row["key_enc"]:
        return ""
    plain = crypto.decrypt(ctx.config, conn_row["key_enc"])
    if plain is None:
        await ctx.db.execute("UPDATE ai_conns SET status='rekey', last_error=? WHERE id=?",
                             ("کلید قابل خواندن نیست؛ دوباره وارد کنید.", conn_row["id"]))
    return plain


async def usable(ctx: AppContext, model_id: int | None) -> tuple[Any, Any, str] | None:
    """(model row, connection row, API key) when the model can be called right now."""
    m, c = await load(ctx, model_id)
    key = await key_of(ctx, c) if c is not None else None
    return (m, c, key) if key is not None else None
