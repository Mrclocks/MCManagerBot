"""Optional semantic search: embeddings of indexed sections (any OpenAI-compatible `/embeddings` model: OpenAI,
Gemini, Ollama, OpenRouter …) fused with bm25 so a Persian question finds English code and docs.

Off until an embedding model is chosen in the AI panel (`ai_embed` = ai_models.id)."""
from __future__ import annotations

import asyncio
import logging
import math
from array import array
from typing import TYPE_CHECKING, Any

from . import budget, crypto, providers
from .providers import ProviderError, Usage

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger("mcmanagerbot.ai.vectors")

EMBED_BATCH = 64
MAX_EMBED_PER_RUN = 3000             # sections embedded per sync (the rest follow on the next syncs)
EMBED_CHARS = 2000                   # text of a section sent for embedding


def enabled(ctx: AppContext) -> bool:
    return bool(ctx.settings.get("ai_embed"))


async def _model(ctx: AppContext) -> tuple[Any, Any, str] | None:
    mid = ctx.settings.get("ai_embed")
    if not mid:
        return None
    m = await ctx.db.fetchone("SELECT * FROM ai_models WHERE id=?", (mid,))
    if m is None:
        return None
    c = await ctx.db.fetchone("SELECT * FROM ai_conns WHERE id=?", (m["conn_id"],))
    if c is None or c["status"] == "rekey":
        return None
    key = crypto.decrypt(ctx.config, c["key_enc"]) if c["key_enc"] else ""
    if key is None:
        return None
    return m, c, key


def _pack(vec: list[float]) -> bytes:
    return array("f", vec).tobytes()


def _unpack(blob: bytes) -> array:
    a = array("f")
    a.frombytes(blob)
    return a


def _normalize(vec: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / n for x in vec]


async def _record(ctx: AppContext, m, tokens: int) -> None:
    usage = Usage(tok_in=tokens, tok_out=0)
    cost = budget.compute_cost_usd(usage, m["price_in"], m["price_out"] if m["price_out"] is not None else 0.0)
    await budget.record_usage(None, ctx, chat_id=0, user_id=0, model_id=m["id"], usage=usage, cost_usd=cost,
                              count_question=False)


async def refresh(ctx: AppContext, source: str) -> str:
    """Embed the source's sections that have no vector for the chosen model yet. Returns a warning or ''."""
    loaded = await _model(ctx)
    if loaded is None:
        return ""
    m, c, key = loaded
    rows = await ctx.ai_db.fetchall(
        "SELECT s.id, s.title, s.body FROM ai_sections s LEFT JOIN ai_vectors v ON v.section_id = s.id "
        "WHERE s.source=? AND (v.section_id IS NULL OR v.model<>?) ORDER BY s.id LIMIT ?",
        (source, m["model"], MAX_EMBED_PER_RUN),
    )
    for i in range(0, len(rows), EMBED_BATCH):
        if not await budget.check_usd_budget(ctx):
            return "⚠️ سقف هزینه پر است؛ ساخت بردارهای جستجوی معنایی متوقف شد."
        part = rows[i:i + EMBED_BATCH]
        try:
            vecs, tokens = await providers.embed(c, m["model"], [f"{r['title']}\n{r['body'][:EMBED_CHARS]}" for r in part],
                                                 api_key=key)
        except ProviderError as e:
            log.warning("embedding failed: %s", e)
            return f"⚠️ ساخت بردارهای جستجوی معنایی ناموفق بود: {e.fa()}"
        await _record(ctx, m, tokens)
        await ctx.ai_db.batch([
            ("INSERT OR REPLACE INTO ai_vectors(section_id, model, vec) VALUES(?,?,?)",
             (r["id"], m["model"], _pack(_normalize(v)))) for r, v in zip(part, vecs)
        ])
    return ""


def _top(qvec: list[float], rows: list[tuple[int, bytes]], k: int) -> list[tuple[int, float]]:
    scored = []
    for sid, blob in rows:
        v = _unpack(blob)
        if len(v) != len(qvec):
            continue
        scored.append((sid, sum(a * b for a, b in zip(qvec, v))))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored[:k]


async def search(ctx: AppContext, query: str, source: str, k: int) -> list[tuple[int, float]]:
    """[(section_id, cosine)] best first; [] when semantic search is off or fails (bm25 still answers)."""
    loaded = await _model(ctx)
    if loaded is None or not (query or "").strip():
        return []
    m, c, key = loaded
    if not await budget.check_usd_budget(ctx):
        return []
    try:
        vecs, tokens = await providers.embed(c, m["model"], [query[:EMBED_CHARS]], api_key=key)
    except ProviderError as e:
        log.warning("query embedding failed: %s", e)
        return []
    await _record(ctx, m, tokens)
    flt = "(s.source=? OR (s.source='' AND s.path LIKE 'note:%'))" if source else "s.source=?"
    rows = await ctx.ai_db.fetchall(
        f"SELECT v.section_id, v.vec FROM ai_vectors v JOIN ai_sections s ON s.id = v.section_id "
        f"WHERE {flt} AND v.model=?", (source, m["model"]))
    pairs = [(r["section_id"], r["vec"]) for r in rows]
    return await asyncio.to_thread(_top, _normalize(vecs[0]), pairs, k)
