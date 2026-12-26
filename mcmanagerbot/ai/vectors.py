"""Optional semantic search: embeddings of indexed sections (any OpenAI-compatible `/embeddings` model: OpenAI,
Gemini, Ollama, OpenRouter …) fused with bm25 so a Persian question finds English code and docs.

Off until an embedding model is chosen in the AI panel (`ai_embed` = ai_models.id)."""
from __future__ import annotations

import asyncio
import heapq
import logging
import math
from array import array
from operator import mul
from typing import TYPE_CHECKING, Any

from . import budget, models, providers
from .providers import ProviderError, Usage
from ..services.cleaner import Recent

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger("mcmanagerbot.ai.vectors")

EMBED_BATCH = 64
MAX_EMBED_PER_RUN = 3000             # sections embedded per sync (the rest follow on the next syncs)
EMBED_CHARS = 2000                   # text of a section sent for embedding


def enabled(ctx: AppContext) -> bool:
    return bool(ctx.settings.get("ai_embed"))


async def _model(ctx: AppContext) -> tuple[Any, Any, str] | None:
    return await models.usable(ctx, ctx.settings.get("ai_embed"))


async def _affordable(ctx: AppContext, m) -> bool:
    """Within the money caps; a model whose input price is unknown only while the daily cap of such models lasts."""
    return await budget.check_usd_budget(ctx) and \
        (m["price_in"] is not None or await budget.check_unpriced_budget(ctx, m))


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
        if not await _affordable(ctx, m):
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


def _slow_dot(a, b) -> float:
    return sum(map(mul, a, b))


_dot = getattr(math, "sumprod", _slow_dot)      # Python 3.12+: several times faster

# the vectors of the latest searched sources, unpacked, so that a question doesn't read them all from disk again
MAX_CACHED = 6000                    # a bigger index is read for each search (its vectors would fill the memory)
_CACHE: dict[tuple[int, str, str], tuple[tuple[int, int], list[tuple[int, array]]]] = Recent(2)


def _top(qvec: list[float], rows: list[tuple[int, array | bytes]], k: int) -> list[tuple[int, float]]:
    scored = []
    for sid, v in rows:
        if isinstance(v, bytes):
            v = _unpack(v)
        if len(v) == len(qvec):
            scored.append((sid, _dot(qvec, v)))
    return heapq.nlargest(k, scored, key=lambda x: x[1])


async def search(ctx: AppContext, query: str, source: str, k: int) -> list[tuple[int, float]]:
    """[(section_id, cosine)] best first; [] when semantic search is off or fails (bm25 still answers)."""
    loaded = await _model(ctx)
    if loaded is None or not (query or "").strip():
        return []
    m, c, key = loaded
    if not await _affordable(ctx, m):
        return []
    try:
        vecs, tokens = await providers.embed(c, m["model"], [query[:EMBED_CHARS]], api_key=key)
    except ProviderError as e:
        log.warning("query embedding failed: %s", e)
        return []
    await _record(ctx, m, tokens)
    flt = "(s.source=? OR (s.source='' AND s.path LIKE 'note:%'))" if source else "s.source=?"
    where = f"FROM ai_vectors v JOIN ai_sections s ON s.id = v.section_id WHERE {flt} AND v.model=?"
    args = (source, m["model"])
    state = await ctx.ai_db.fetchone(f"SELECT COUNT(*) AS n, COALESCE(MAX(v.section_id), 0) AS top {where}", args)
    now, key = (state["n"], state["top"]), (id(ctx.ai_db), *args)       # (ids only grow: any change shows in these)
    hit = _CACHE.get(key)
    if hit is not None and hit[0] == now:
        pairs = hit[1]
    else:
        pairs = [(r["section_id"], r["vec"]) for r in await ctx.ai_db.fetchall(f"SELECT v.section_id, v.vec {where}", args)]
        if len(pairs) <= MAX_CACHED:
            pairs = [(sid, _unpack(blob)) for sid, blob in pairs]
            _CACHE[key] = (now, pairs)
    return await asyncio.to_thread(_top, _normalize(vecs[0]), pairs, k)
