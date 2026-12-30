"""Knowledge index: GitHub repo (local git clone or API), docs websites, GitHub releases/issues and admin notes,
split into searchable sections (FTS5 + optional embeddings) per *source* — the global docs ('') or a group's own
docs ('g<chat_id>')."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import logging
import re
import socket
import time
import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from urllib.parse import quote, urljoin, urlparse, urlunparse
from urllib.request import getproxies

from ..core.textnorm import norm
from ..github.api import GitHubError
from . import repo as local_repo

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger("mcmanagerbot.ai.docs")

MAX_WEB_PAGES = 100
MAX_BYTES = 2 * 1024 * 1024          # 2 MB total
SMALL_DOCS_TOKENS = 10000            # send everything when the whole index is small (<=10K tokens)
TOP_SECTIONS = 12
MAX_CONTEXT_TOKENS = 12000           # retrieved snippets per prompt: enough real code/docs for grounded answers
SEARCH_SECTIONS = 6                  # extra sections per model-requested SEARCH
SEARCH_TOKENS = 6000
MAX_NOTES = 3                        # admin notes always put in front when they match
MAX_SECTION_TOKENS = 1500
SYNC_INTERVAL = 600                  # 10 minutes (GitHub)
SITE_SYNC_INTERVAL = 6 * 3600        # 6 hours (website crawl)
WEB_TIMEOUT = 20.0
WEB_USER_AGENT = "MCManagerBot-DocsIndexer/1.0"
GH_ISSUE_PAGES = 2                   # closed issues indexed: up to 2 pages x 50 most recently updated
MAX_PAGE_BYTES = 1024 * 1024          # of one web page
CRAWL_PARALLEL = 4                   # pages fetched at the same time
INDEX_RULES = 2                      # raised when which files may be indexed changes: everything is checked again
LOCAL_CLONE = True                   # use a local git clone when git is installed (tests switch it off)

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_SLUG_STRIP_RE = re.compile(r"[^\w\s\u0600-\u06FF\u200c-]", re.UNICODE)
_SKIP_EXTS = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".pdf", ".zip", ".tar", ".gz", ".rar", ".7z", ".exe", ".dmg", ".apk",
    ".mp3", ".mp4", ".wav", ".webm", ".avi", ".mov",
    ".css", ".js", ".mjs", ".map", ".woff", ".woff2", ".ttf", ".eot", ".json", ".xml",
)

DEFAULT_CFG: dict[str, Any] = {"repo": "", "branch": "", "path": "docs", "url": "", "site": "",
                               "include_code": True, "gh_extra": True}
DEFAULT_STATE: dict[str, Any] = {"sha": "", "checked": 0, "error": "", "files": 0, "sections": 0, "tokens": 0}
RESERVED = ("note:", "gh:", "sum:")  # paths that are not repo/site files (kept apart when a repo is re-indexed)

_LAST_SCHED_RUN: dict[tuple[int, str], float] = {}
_LOCKS: dict[str, asyncio.Lock] = {}
_RUNNING: dict[tuple[int, str], asyncio.Task] = {}
_FTS: dict[int, bool] = {}           # id(db) -> FTS5 table known to exist


@dataclass
class WebResponse:
    status: int
    content_type: str = "text/html"
    text: str = ""
    final_url: str = ""


async def host_is_public(host: str) -> bool:
    """Every address the host resolves to is a public one (blocks DNS names that point inside the server's network)."""
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global
    except ValueError:
        pass
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return False
    addrs = {info[4][0] for info in infos}
    return bool(addrs) and all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs)


def _public_connector():
    """A connector that itself refuses inner addresses: the name was checked before, but its answer can change until
    the connection is made. (Behind a proxy the proxy resolves the name, so there is nothing to check here.)"""
    import aiohttp
    from aiohttp.resolver import ThreadedResolver

    if getproxies().get("https"):
        return aiohttp.TCPConnector()

    class PublicResolver(ThreadedResolver):
        async def resolve(self, host, port=0, family=socket.AF_INET):
            hosts = await super().resolve(host, port, family)
            good = [h for h in hosts if ipaddress.ip_address(h["host"].split("%")[0]).is_global]
            if not good:
                raise OSError(None, "not a public address")
            return good

    return aiohttp.TCPConnector(resolver=PublicResolver())


def _decode(raw: bytes, charset: str | None) -> str:
    try:
        return raw.decode(charset or "utf-8", errors="replace")
    except LookupError:                                # a charset Python doesn't know
        return raw.decode("utf-8", errors="replace")


async def read_limited(content, limit: int = MAX_PAGE_BYTES) -> bytes:
    """The body up to `limit` bytes. (`content.read(n)` alone returns whatever has arrived so far: half a page.)"""
    raw = bytearray()
    async for chunk in content.iter_chunked(64 * 1024):
        raw += chunk
        if len(raw) >= limit:
            break
    return bytes(raw[:limit])


async def aiohttp_web_fetch(url: str, timeout: float = WEB_TIMEOUT) -> WebResponse:
    import aiohttp
    try:
        headers = {"User-Agent": WEB_USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/markdown,text/plain,application/xml;q=0.9,*/*;q=0.5"}
        cur = url
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout), trust_env=True,
                                         connector=_public_connector()) as session:
            for _ in range(4):
                host = urlparse(cur).hostname or ""
                if not normalize_site_url(cur) or not await host_is_public(host):
                    return WebResponse(0, "", "", cur)
                async with session.get(cur, headers=headers, allow_redirects=False) as resp:
                    if resp.status in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                        cur = urljoin(cur, resp.headers["location"].strip())
                        continue
                    ct = (resp.headers.get("content-type") or "").lower()
                    raw = await read_limited(resp.content)
                    return WebResponse(resp.status, ct, _decode(raw, resp.charset), cur)
            return WebResponse(0, "", "", cur)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return WebResponse(0, "", "", url)


# Replaceable by tests (never touch the network in tests)
WEB_TRANSPORT: Callable[[str, float], Awaitable[WebResponse]] = aiohttp_web_fetch


def normalize_site_url(raw: str) -> str | None:
    """Validate and normalize a public HTTPS docs website URL (blocks localhost/private IPs)."""
    s = (raw or "").strip()
    if not s:
        return None
    p = urlparse(s)
    if p.scheme != "https" or not p.hostname:
        return None
    host = p.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith((".local", ".internal", ".localhost")):
        return None
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            return None
    except ValueError:
        if "." not in host:
            return None
    path = p.path or "/"
    return urlunparse((p.scheme, p.netloc.lower(), path.rstrip("/") or "/", "", "", ""))


def est_tokens(text: str) -> int:
    return max(1, len(text) // 3) if text else 0


def slugify(heading: str) -> str:
    """GitHub-style anchor slug keeping Persian letters."""
    s = (heading or "").strip().lower()
    s = _SLUG_STRIP_RE.sub("", s)
    s = s.replace(" ", "-")
    return s.strip("-")


def _chunk_body(title: str, anchor: str, body: str) -> list[tuple[str, str, str]]:
    """Split a very long section into ~1500-token chunks."""
    max_chars = MAX_SECTION_TOKENS * 3
    body = body.strip()
    if len(body) <= max_chars:
        return [(anchor, title, body)]
    parts: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for para in body.split("\n\n"):
        p_len = len(para) + 2
        if cur and cur_len + p_len > max_chars:
            parts.append("\n\n".join(cur).strip())
            cur = []
            cur_len = 0
        if len(para) > max_chars:
            for i in range(0, len(para), max_chars):
                parts.append(para[i:i + max_chars].strip())
        else:
            cur.append(para)
            cur_len += p_len
    if cur:
        parts.append("\n\n".join(cur).strip())
    out: list[tuple[str, str, str]] = []
    for idx, chunk in enumerate(parts):
        if chunk:
            t = title if idx == 0 else f"{title} (ادامه)"
            out.append((anchor, t, chunk))
    return out


def split_markdown(path: str, text: str) -> list[tuple[str, str, str]]:
    """Split a Markdown file into (anchor, title, body) sections."""
    stem = PurePosixPath(path).stem or path
    lines = (text or "").replace("\r\n", "\n").split("\n")
    raw_sections: list[tuple[str, str, list[str]]] = []
    cur_title = stem
    cur_anchor = ""
    cur_lines: list[str] = []
    in_fence = False
    fence_char = ""
    slug_counts: dict[str, int] = {}

    for line in lines:
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
            elif marker == fence_char:
                in_fence = False
            cur_lines.append(line)
            continue
        if not in_fence:
            hm = _HEADING_RE.match(line)
            if hm:
                if any(x.strip() for x in cur_lines):
                    raw_sections.append((cur_anchor, cur_title, cur_lines))
                heading = hm.group(2).strip()
                base_slug = slugify(heading)
                if base_slug:
                    count = slug_counts.get(base_slug, 0)
                    slug_counts[base_slug] = count + 1
                    anchor = base_slug if count == 0 else f"{base_slug}-{count}"
                else:
                    anchor = ""
                cur_title = heading
                cur_anchor = anchor
                cur_lines = [line]
                continue
        cur_lines.append(line)

    if any(x.strip() for x in cur_lines):
        raw_sections.append((cur_anchor, cur_title, cur_lines))

    result: list[tuple[str, str, str]] = []
    for anchor, title, slines in raw_sections:
        body = "\n".join(slines).strip()
        if not body:
            continue
        result.extend(_chunk_body(title, anchor, body))
    return result


def valid_url_template(tpl: str) -> bool:
    t = (tpl or "").strip()
    if not t:
        return True
    sample = t.replace("{path}", "guide").replace("{anchor}", "intro").replace("{repo}", "a/b").replace("{branch}", "main")
    p = urlparse(sample)
    return p.scheme == "https" and bool(p.hostname)


def section_url(repo: str, branch: str, path: str, anchor: str, docs_path: str, template: str) -> str:
    tpl = (template or "").strip()
    if tpl and valid_url_template(tpl):
        rel = path
        prefix = (docs_path or "").strip().strip("/")
        if prefix and rel.startswith(prefix + "/"):
            rel = rel[len(prefix) + 1:]
        for ext in (".mdx", ".md"):
            if rel.lower().endswith(ext):
                rel = rel[:-len(ext)]
                break
        url = (tpl.replace("{path}", rel)
                  .replace("{anchor}", anchor)
                  .replace("{repo}", repo)
                  .replace("{branch}", branch))
        if not anchor and url.endswith("#"):
            url = url[:-1]
        if url.startswith("https://"):
            return url
    base = f"https://github.com/{repo}/blob/{branch}/{path}"
    return f"{base}#{anchor}" if anchor else base


# ---- sources: the global docs ('') and a group's own docs ('g<chat_id>') ------------------------------------------
def group_source(chat_id: int) -> str:
    return f"g{int(chat_id)}"


def get_cfg(ctx: AppContext, source: str = "") -> dict[str, Any]:
    raw = ctx.settings.get("ai_docs") if not source else (ctx.settings.get("ai_group_docs") or {}).get(source)
    return {**DEFAULT_CFG, **(raw or {})}


async def set_cfg(ctx: AppContext, source: str, cfg: dict[str, Any]) -> None:
    if not source:
        await ctx.settings.set("ai_docs", cfg)
        return
    allc = dict(ctx.settings.get("ai_group_docs") or {})
    allc[source] = cfg
    await ctx.settings.set("ai_group_docs", allc)


def get_state(ctx: AppContext, source: str = "") -> dict[str, Any]:
    raw = ctx.settings.get("ai_docs_state") if not source else (ctx.settings.get("ai_group_docs_state") or {}).get(source)
    return {**DEFAULT_STATE, **(raw or {})}


async def set_state(ctx: AppContext, source: str, state: dict[str, Any]) -> None:
    if not source:
        await ctx.settings.set("ai_docs_state", state)
        return
    alls = dict(ctx.settings.get("ai_group_docs_state") or {})
    alls[source] = state
    await ctx.settings.set("ai_group_docs_state", alls)


async def mark_stale(ctx: AppContext, source: str = "") -> None:
    """The source's settings changed: the next sync re-checks everything."""
    st = get_state(ctx, source)
    st["sha"] = ""
    await set_state(ctx, source, st)


def is_configured(cfg: dict[str, Any]) -> bool:
    return bool((cfg.get("repo") or "").strip() or (cfg.get("site") or "").strip())


def sources(ctx: AppContext) -> list[str]:
    """Every source with a repo or site configured (the global one first)."""
    out = [""] if is_configured(get_cfg(ctx, "")) else []
    out += [k for k, v in sorted((ctx.settings.get("ai_group_docs") or {}).items()) if is_configured({**DEFAULT_CFG, **v})]
    return out


def answer_source(ctx: AppContext, chat_id: int | None) -> str:
    """The source a chat answers from: the group's own docs when configured and indexed, otherwise the global ones."""
    if chat_id is None:
        return ""
    src = group_source(chat_id)
    if is_configured(get_cfg(ctx, src)) and get_state(ctx, src).get("sections"):
        return src
    return ""


# ---- index storage ---------------------------------------------------------------------------------------------------
async def ensure_fts(db) -> bool:
    """Create the contentless FTS5 virtual table if SQLite was compiled with FTS5 (checked once per database)."""
    key = id(db)
    if key in _FTS:
        return _FTS[key]
    try:
        has = await db.scalar("SELECT sqlite_compileoption_used('ENABLE_FTS5')", (), 0)
        if has:
            await db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS ai_sections_fts USING fts5(title, body, content='')")
        _FTS[key] = bool(has)
    except Exception:
        _FTS[key] = False
    return _FTS[key]


async def _rebuild_fts(db) -> None:
    """Rebuild the search table from scratch and drop vectors / answers of sections that no longer exist."""
    async with db.write_lock():            # two sources at once: neither may replace the table with an older list
        _FTS.pop(id(db), None)
        await db.execute("DELETE FROM ai_vectors WHERE section_id NOT IN (SELECT id FROM ai_sections)")
        if not await ensure_fts(db):
            return
        rows = await db.fetchall("SELECT id, title, body FROM ai_sections")
        inserts = await asyncio.to_thread(_fts_inserts, rows)
        await db.batch([("DROP TABLE IF EXISTS ai_sections_fts", ()),
                        ("CREATE VIRTUAL TABLE ai_sections_fts USING fts5(title, body, content='')", ()), *inserts])
    await db.vacuum(full=False)


def _fts_inserts(rows) -> list[tuple[str, tuple[Any, ...]]]:
    return [("INSERT INTO ai_sections_fts(rowid, title, body) VALUES(?,?,?)",
             (r["id"], norm(r["title"]), norm(r["body"]))) for r in rows]


async def _extend_fts(db) -> None:
    """Add the sections the search table doesn't have yet (one new note must not re-index a whole project). Entries of
    deleted sections match nothing (ids are never reused); the next full rebuild drops them."""
    async with db.write_lock():
        await db.execute("DELETE FROM ai_vectors WHERE section_id NOT IN (SELECT id FROM ai_sections)")
        if not await ensure_fts(db):
            return
        rows = await db.fetchall("SELECT id, title, body FROM ai_sections WHERE id NOT IN "
                                 "(SELECT rowid FROM ai_sections_fts)")
        if rows:
            await db.batch(_fts_inserts(rows))


async def clear_cache(ctx: AppContext, source: str | None = None) -> None:
    if source is None:
        await ctx.ai_db.execute("DELETE FROM ai_cache")
    else:
        await ctx.ai_db.execute("DELETE FROM ai_cache WHERE source=?", (source,))


async def clear_docs(ctx: AppContext, source: str = "") -> None:
    """Reset a source's docs config/state and delete its indexed sections and local clone (admin notes stay)."""
    await _stop_source(ctx, source)
    async with _lock(source):
        await _drop_index(ctx, source)
        if source:
            await _pop_group_settings(ctx, source, ("ai_group_docs", "ai_group_docs_state"))
        else:
            await ctx.settings.set("ai_docs", dict(DEFAULT_CFG))
            await ctx.settings.set("ai_docs_state", dict(DEFAULT_STATE))
        await _index_notes(ctx, source, force=True)
        await _rebuild_fts(ctx.ai_db)
        await ctx.ai_db.vacuum(full=True)


async def _stop_source(ctx: AppContext, source: str) -> None:
    """Cancel a running sync / brief rebuild of this source: it would write back what is being removed."""
    from . import brief
    key = (id(ctx), source)
    tasks = [t for t in (_RUNNING.get(key), brief._RUNNING.get(key))
             if t is not None and not t.done() and t is not asyncio.current_task()]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _drop_index(ctx: AppContext, source: str) -> None:
    from . import brief
    await ctx.ai_db.execute("DELETE FROM ai_sections WHERE source=?", (source,))
    await clear_cache(ctx, source)
    await asyncio.to_thread(local_repo.clear_local_clone, ctx.config, source)
    await brief.clear(ctx, source)


async def _pop_group_settings(ctx: AppContext, source: str, keys: tuple[str, ...], new: str | None = None) -> None:
    """Take a group's entry out of the per-group AI settings (`new`: it goes on under this name)."""
    for key in keys:
        allv = dict(ctx.settings.get(key) or {})
        if source in allv:
            value = allv.pop(source)
            if new is not None:
                allv[new] = value
            await ctx.settings.set(key, allv)


GROUP_SETTINGS = ("ai_group_docs", "ai_group_docs_state", "ai_brief_extra")


async def forget_group(ctx: AppContext, chat_id: int) -> None:
    """A group was removed for good: its own docs, notes, brief and questions go with it."""
    source = group_source(chat_id)
    await _stop_source(ctx, source)
    async with _lock(source):
        await _pop_group_settings(ctx, source, GROUP_SETTINGS)
        await ctx.db.batch([("DELETE FROM ai_notes WHERE source=?", (source,)),
                            ("DELETE FROM ai_log WHERE chat_id=?", (chat_id,)),
                            ("DELETE FROM ai_handoff WHERE chat_id=?", (chat_id,))])
        if ctx.ai_db is not None:
            await _drop_index(ctx, source)
            await _extend_fts(ctx.ai_db)                 # (drops the vectors of the removed sections)


async def move_group(ctx: AppContext, old: int, new: int) -> None:
    """A group became a supergroup (new id): its own docs, notes, brief and usage move with it."""
    src, dst = group_source(old), group_source(new)
    await _stop_source(ctx, src)
    async with _lock(src):
        await _pop_group_settings(ctx, src, GROUP_SETTINGS, new=dst)
        await ctx.db.batch([
            ("UPDATE ai_notes SET source=? WHERE source=?", (dst, src)),
            ("UPDATE ai_log SET chat_id=?, message_id=NULL WHERE chat_id=?", (new, old)),
            ("UPDATE ai_handoff SET chat_id=? WHERE chat_id=?", (new, old)),
            ("UPDATE OR IGNORE ai_usage SET chat_id=? WHERE chat_id=?", (new, old)),
        ])
        if ctx.ai_db is not None:
            await ctx.ai_db.batch([(f"UPDATE OR REPLACE {t} SET source=? WHERE source=?", (dst, src))
                                   for t in ("ai_sections", "ai_file_summaries", "ai_brief")]
                                  + [("DELETE FROM ai_cache WHERE source=?", (src,))])
        await asyncio.to_thread(local_repo.move_local_clone, ctx.config, src, dst)


def _match_prefix(path: str, prefix: str) -> bool:
    p = (prefix or "").strip().strip("/")
    if not p:
        return True
    return path == p or path.startswith(p + "/")


def _in_scope(path: str, scope: str) -> bool:
    if scope == "repo":
        return not path.startswith(RESERVED)
    return path.startswith(scope)


Loaded = dict[str, list[tuple[str, str, str, str]]]          # path -> [(anchor, title, body, url)]


async def _apply_index(ctx: AppContext, source: str, scope: str, wanted: dict[str, str],
                       load: Callable[[list[str]], Awaitable[Loaded]],
                       url_for: Callable[[str, str], str] | None = None, *, force: bool = False) -> int:
    """Bring one part of a source's index (`scope`: "repo" files or a reserved prefix) to `wanted` {path: content sha}.

    Removed paths are deleted, changed ones re-split via `load`, unchanged ones only get their links refreshed.
    Returns the number of index writes (0 = nothing changed)."""
    rows = await ctx.ai_db.fetchall("SELECT DISTINCT path, blob_sha FROM ai_sections WHERE source=?", (source,))
    existing = {r["path"]: r["blob_sha"] for r in rows if _in_scope(r["path"], scope)}
    stmts: list[tuple[str, tuple[Any, ...]]] = [
        ("DELETE FROM ai_sections WHERE source=? AND path=?", (source, p)) for p in existing if p not in wanted
    ]
    unchanged = [p for p, sha in wanted.items() if not force and existing.get(p) == sha]
    if url_for is not None and unchanged:
        for i in range(0, len(unchanged), 500):
            part = unchanged[i:i + 500]
            marks = ",".join("?" for _ in part)
            for ur in await ctx.ai_db.fetchall(
                    f"SELECT id, path, anchor, url FROM ai_sections WHERE source=? AND path IN ({marks})",
                    (source, *part)):
                new_url = url_for(ur["path"], ur["anchor"])
                if new_url != ur["url"]:
                    stmts.append(("UPDATE ai_sections SET url=? WHERE id=?", (new_url, ur["id"])))
    changed = [p for p, sha in wanted.items() if force or existing.get(p) != sha]
    if changed:
        loaded = await load(changed)
        for p in changed:
            secs = loaded.get(p)
            if secs is None:                       # could not be read this time: keep what was indexed
                continue
            stmts.append(("DELETE FROM ai_sections WHERE source=? AND path=?", (source, p)))
            for anchor, title, body, url in secs:
                stmts.append((
                    "INSERT INTO ai_sections(source, path, blob_sha, anchor, title, body, url, tokens) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (source, p, wanted[p], anchor, title, body, url, est_tokens(body)),
                ))
    if stmts:
        await ctx.ai_db.batch(stmts)
    return len(stmts)


def _sha(*parts: Any) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8", errors="ignore")).hexdigest()[:16]


class _SyncError(Exception):
    """A sync that could not read its source (the message is shown to admins)."""


# ---- Website docs indexing (HTML / Markdown / sitemap / BFS) ---------------------------------------------------------
_SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe"}
_CHROME_TAGS = {"nav", "header", "footer", "aside"}
_HEADING_TAGS = {"h1", "h2", "h3", "h4"}
_BLOCK_TAGS = {"p", "div", "li", "tr", "br", "pre", "blockquote", "section", "article", "dt", "dd"}


class _HtmlDocParser(HTMLParser):
    """Extract clean text sections (grouped by h1..h4) and same-site links from an HTML page."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.links: list[str] = []
        self.page_title: str = ""
        self._in_title = False
        self._skip_depth = 0
        self._chrome_depth = 0
        self._main_depth = 0
        self._has_main = False
        self._cur_heading_tag: str | None = None
        self._cur_heading_id: str = ""
        self._cur_heading_parts: list[str] = []
        # Separate buffers for <main>/<article> vs whole body (prefer main if non-empty)
        self._all_events: list[tuple[str, str, str]] = []
        self._main_events: list[tuple[str, str, str]] = []

    def _emit(self, kind: str, text: str, hid: str = "") -> None:
        self._all_events.append((kind, text, hid))
        if self._main_depth > 0:
            self._main_events.append((kind, text, hid))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        a = dict(attrs)
        if t == "a" and a.get("href"):
            href = a["href"].strip()
            if href and not href.startswith(("#", "mailto:", "javascript:", "tel:")):
                self.links.append(urljoin(self.base_url, href))
        if t in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == "title":
            self._in_title = True
            return
        if t in ("main", "article"):
            self._main_depth += 1
            self._has_main = True
        if t in _CHROME_TAGS:
            self._chrome_depth += 1
            return
        if self._chrome_depth > 0:
            return
        if t in _HEADING_TAGS:
            self._cur_heading_tag = t
            self._cur_heading_id = (a.get("id") or "").strip()
            self._cur_heading_parts = []
        elif t in _BLOCK_TAGS:
            self._emit("nl", "\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t == "title":
            self._in_title = False
            return
        if t in ("main", "article") and self._main_depth > 0:
            self._main_depth -= 1
        if t in _CHROME_TAGS and self._chrome_depth > 0:
            self._chrome_depth -= 1
            return
        if self._chrome_depth > 0:
            return
        if self._cur_heading_tag == t:
            heading = re.sub(r"\s+", " ", "".join(self._cur_heading_parts)).strip()
            if heading:
                self._emit("h", heading, self._cur_heading_id)
            self._cur_heading_tag = None
            self._cur_heading_id = ""
            self._cur_heading_parts = []
        elif t in _BLOCK_TAGS:
            self._emit("nl", "\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.page_title += data
            return
        if self._chrome_depth > 0:
            return
        if self._cur_heading_tag is not None:
            self._cur_heading_parts.append(data)
        else:
            self._emit("t", data)


def split_html(page_url: str, html_text: str) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Parse an HTML page into ((anchor, title, body) sections, discovered_links)."""
    parser = _HtmlDocParser(page_url)
    parser.feed(html_text or "")
    parser.close()

    events = parser._main_events if (parser._has_main and any(k in ("t", "h") and v.strip() for k, v, _ in parser._main_events)) else parser._all_events
    default_title = re.sub(r"\s+", " ", parser.page_title).strip() or PurePosixPath(urlparse(page_url).path).stem or page_url

    raw_sections: list[tuple[str, str, list[str]]] = []
    cur_title = default_title
    cur_anchor = ""
    cur_parts: list[str] = []
    slug_counts: dict[str, int] = {}

    def _flush() -> None:
        text = re.sub(r"[ \t]+", " ", "".join(cur_parts))
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if text:
            raw_sections.append((cur_anchor, cur_title, [text]))

    for kind, val, hid in events:
        if kind == "h":
            _flush()
            base_slug = hid or slugify(val)
            if base_slug:
                cnt = slug_counts.get(base_slug, 0)
                slug_counts[base_slug] = cnt + 1
                anchor = base_slug if cnt == 0 else f"{base_slug}-{cnt}"
            else:
                anchor = ""
            cur_title = val
            cur_anchor = anchor
            cur_parts = [val, "\n"]
        elif kind == "nl":
            cur_parts.append("\n")
        else:
            cur_parts.append(val)
    _flush()

    out: list[tuple[str, str, str]] = []
    for anchor, title, parts in raw_sections:
        out.extend(_chunk_body(title, anchor, parts[0]))
    return out, parser.links


def _clean_page_url(url: str) -> str:
    p = urlparse(url)
    path = p.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunparse((p.scheme.lower(), p.netloc.lower(), path, "", "", ""))


def _url_in_scope(url: str, base_netloc: str, base_prefix: str) -> bool:
    p = urlparse(url)
    if p.scheme.lower() != "https" or p.netloc.lower() != base_netloc:
        return False
    path = p.path or "/"
    low = path.lower()
    if any(low.endswith(ext) for ext in _SKIP_EXTS):
        return False
    if base_prefix and base_prefix != "/":
        return path == base_prefix or path.startswith(base_prefix + "/")
    return True


def _parse_sitemap(xml_text: str) -> tuple[list[str], list[str]]:
    """Return (page_urls, sub_sitemap_urls) from a sitemap XML document."""
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        return [], []
    pages: list[str] = []
    subs: list[str] = []
    tag = root.tag.lower()
    if tag.endswith("sitemapindex"):
        for el in root.iter():
            if el.tag.lower().endswith("loc") and el.text:
                subs.append(el.text.strip())
    elif tag.endswith("urlset"):
        for el in root.iter():
            if el.tag.lower().endswith("loc") and el.text:
                pages.append(el.text.strip())
    return pages, subs


async def _discover_sitemap_urls(site_url: str, base_netloc: str, base_prefix: str) -> list[str]:
    origin = f"https://{base_netloc}"
    candidates = [f"{origin}/sitemap.xml"]
    if base_prefix and base_prefix != "/":
        candidates.insert(0, f"{origin}{base_prefix}/sitemap.xml")

    found: list[str] = []
    seen: set[str] = set()
    for sm_url in candidates:
        resp = await WEB_TRANSPORT(sm_url, WEB_TIMEOUT)
        if not (200 <= resp.status < 300) or not resp.text.strip().startswith("<"):
            continue
        pages, subs = _parse_sitemap(resp.text)
        for sub in subs[:5]:
            if urlparse(sub).netloc.lower() != base_netloc:
                continue
            sresp = await WEB_TRANSPORT(sub, WEB_TIMEOUT)
            if 200 <= sresp.status < 300 and sresp.text.strip().startswith("<"):
                sp, _ = _parse_sitemap(sresp.text)
                pages.extend(sp)
        for u in pages:
            cu = _clean_page_url(u)
            if cu not in seen and _url_in_scope(cu, base_netloc, base_prefix):
                seen.add(cu)
                found.append(cu)
        if found:
            break
    return sorted(found)


# ---- the parts of a source ------------------------------------------------------------------------------------------
async def _index_local(ctx: AppContext, source: str, cfg: dict[str, Any], state: dict[str, Any],
                       head_sha: str, branch: str, *, force: bool) -> int:
    repo, docs_path, url_tpl = cfg["repo"].strip(), (cfg.get("path") or "").strip().strip("/"), (cfg.get("url") or "").strip()
    has_rows = bool(await ctx.ai_db.scalar(
        "SELECT 1 FROM ai_sections WHERE source=? AND path NOT LIKE 'note:%' AND path NOT LIKE 'gh:%' LIMIT 1",
        (source,), 0))
    if not force and has_rows and head_sha == state.get("sha") and local_repo.load_repo_map(ctx.config, source):
        return 0
    files = await asyncio.to_thread(
        local_repo.scan_local_files, ctx.config, docs_path=docs_path, include_code=bool(cfg.get("include_code", True)),
        source=source, excludes=local_repo.excludes_of(cfg))
    local_repo.save_repo_map(ctx.config, await asyncio.to_thread(local_repo.build_repo_map, files), source)
    texts = {p: text for p, _, text in files}

    def url_for(path: str, anchor: str) -> str:
        return section_url(repo, branch, path, anchor, docs_path, url_tpl if local_repo.is_doc_file(path) else "")

    def _split(paths: list[str]) -> Loaded:
        out: Loaded = {}
        for p in paths:
            splitter = split_markdown if local_repo.is_doc_file(p) else local_repo.split_code
            out[p] = [(a, t, b, url_for(p, a)) for a, t, b in splitter(p, texts[p])]
        return out

    async def load(paths: list[str]) -> Loaded:
        return await asyncio.to_thread(_split, paths)

    return await _apply_index(ctx, source, "repo", {p: sha for p, sha, _ in files}, load, url_for, force=force)


async def _index_api(ctx: AppContext, source: str, cfg: dict[str, Any], state: dict[str, Any],
                     *, force: bool) -> tuple[str, int]:
    """Markdown files through the GitHub API (when git is not available): docs only, no code and no Repo Map."""
    if ctx.github is None:
        raise _SyncError("سرویس گیت‌هاب در دسترس نیست.")
    repo, branch = cfg["repo"].strip(), (cfg.get("branch") or "").strip()
    docs_path, url_tpl = (cfg.get("path") or "").strip().strip("/"), (cfg.get("url") or "").strip()
    excludes = local_repo.excludes_of(cfg)
    ctx.github.token()
    client = ctx.github.client
    br_data = None
    if not branch:
        try:
            br_data, _ = await client.branch(repo, local_repo.PREFERRED_BRANCH)
            branch = local_repo.PREFERRED_BRANCH
        except GitHubError as e:
            if e.kind != "not_found":
                raise
            info = await client.repo(repo)
            branch = str(info.get("default_branch") or "main")
    if br_data is None:
        br_data, _ = await client.branch(repo, branch)
    head_sha = str((br_data.get("commit") or {}).get("sha") or "")
    if not head_sha:
        raise GitHubError("bad", "missing branch commit sha")
    has_rows = bool(await ctx.ai_db.scalar(
        "SELECT 1 FROM ai_sections WHERE source=? AND path NOT LIKE 'note:%' AND path NOT LIKE 'gh:%' LIMIT 1",
        (source,), 0))
    if not force and has_rows and head_sha == state.get("sha"):
        return head_sha, 0
    tree_data, _ = await client.get(f"/repos/{quote(repo, safe='/')}/git/trees/{quote(head_sha, safe='')}?recursive=1")
    wanted = {
        item["path"]: item.get("sha", "")
        for item in (tree_data or {}).get("tree") or []
        if item.get("type") == "blob" and _match_prefix(item.get("path", ""), docs_path)
        and item.get("path", "").lower().endswith((".md", ".mdx"))
        and not local_repo.matches_any(item.get("path", ""), excludes)
        and not local_repo.is_secret(item.get("path", ""))
    }

    def url_for(path: str, anchor: str) -> str:
        return section_url(repo, branch, path, anchor, docs_path, url_tpl)

    async def load(paths: list[str]) -> Loaded:
        out: Loaded = {}
        for p in paths:
            content_data, _ = await client.get(
                f"/repos/{quote(repo, safe='/')}/contents/{quote(p, safe='/')}?ref={quote(head_sha, safe='')}",
                cache=False,
            )
            try:
                raw_text = base64.b64decode((content_data or {}).get("content") or "").decode("utf-8", errors="replace")
            except Exception:
                raw_text = ""
            out[p] = [(a, t, b, url_for(p, a)) for a, t, b in split_markdown(p, raw_text)]
        return out

    return head_sha, await _apply_index(ctx, source, "repo", wanted, load, url_for, force=force)


async def _index_repo(ctx: AppContext, source: str, cfg: dict[str, Any], state: dict[str, Any],
                      *, force: bool) -> tuple[str, int, str]:
    """Returns (head sha, index writes, warning). Prefers a local git clone (code + Repo Map)."""
    warn = ""
    if LOCAL_CLONE:
        if not local_repo.git_available():
            warn = ("⚠️ git روی سرور نصب نیست؛ فقط فایل‌های Markdown از API گیت‌هاب خوانده شد (بدون کد و نقشه‌ی پروژه). "
                    "برای جواب‌های مسلط به کد git را نصب کنید.")
        else:
            token = ctx.github.token() if ctx.github is not None else ""
            repo, wanted = cfg["repo"].strip(), (cfg.get("branch") or "").strip()
            wanted = wanted or await local_repo.auto_branch(ctx.config, repo, token, source=source)
            res = await local_repo.sync_local_clone(ctx.config, repo, wanted, token, source=source)
            if res is not None:
                head_sha, branch = res
                return head_sha, await _index_local(ctx, source, cfg, state, head_sha, branch, force=force), ""
            old = await local_repo.current_head(ctx.config, repo, wanted, source=source)
            if old is not None:                         # a passing problem: the copy of the last time still answers
                writes = await _index_local(ctx, source, cfg, state, *old, force=force)
                return old[0], writes, ("⚠️ به‌روزرسانی ریپو با git ناموفق بود (دسترسی یا شبکه)؛ فعلاً از آخرین نسخه‌ی "
                                        "خوانده‌شده جواب داده می‌شود و دوباره امتحان می‌شود.")
            warn = ("⚠️ کلون ریپو با git ناموفق بود (دسترسی یا شبکه)؛ فقط فایل‌های Markdown از API گیت‌هاب خوانده شد "
                    "(بدون کد و نقشه‌ی پروژه).")
    local_repo.remove_repo_map(ctx.config, source)        # a map of an older clone would point at missing files
    head_sha, writes = await _index_api(ctx, source, cfg, state, force=force)
    return head_sha, writes, warn


@dataclass
class Crawl:
    pages: dict[str, tuple[str, list[tuple[str, str, str]]]]       # page url -> (content sha, sections)
    truncated: bool = False                                        # cut by the page / size limits
    visited: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)                  # pages the site could not give just now

    def keeps(self, url: str) -> bool:
        """An indexed page this crawl says nothing about: it could not be read now, or only such a page links to it."""
        return url not in self.pages and (url in self.failed or (bool(self.failed) and url not in self.visited))


async def _crawl_site(site_url: str) -> Crawl:
    norm_site = normalize_site_url(site_url)
    if not norm_site:
        raise _SyncError("آدرس سایت معتبر نیست (باید با https:// و دامنه‌ی عمومی باشد).")
    parsed = urlparse(norm_site)
    base_netloc = parsed.netloc.lower()
    base_prefix = parsed.path.rstrip("/") if parsed.path and parsed.path != "/" else "/"
    is_direct_text = parsed.path.lower().endswith((".md", ".mdx", ".txt"))
    sitemap_urls = [] if is_direct_text else await _discover_sitemap_urls(norm_site, base_netloc, base_prefix)
    pages: dict[str, tuple[str, list[tuple[str, str, str]]]] = {}
    total_bytes, truncated = 0, False
    queue = deque(sitemap_urls or [_clean_page_url(norm_site)])
    use_bfs_links = not sitemap_urls and not is_direct_text
    visited: set[str] = set()
    failed: set[str] = set()
    while queue and not truncated:
        batch: list[str] = []
        while queue and len(batch) < min(CRAWL_PARALLEL, max(MAX_WEB_PAGES - len(pages), 1)):
            u = queue.popleft()
            if u not in visited:
                visited.add(u)
                batch.append(u)
        if batch and len(pages) >= MAX_WEB_PAGES:
            truncated = True
            break
        for u, resp in zip(batch, await asyncio.gather(*(WEB_TRANSPORT(u, WEB_TIMEOUT) for u in batch))):
            if resp.status in (0, 408, 425, 429) or resp.status >= 500:
                failed.add(u)
                continue
            if not (200 <= resp.status < 300) or not resp.text.strip():
                continue
            final_u = _clean_page_url(resp.final_url or u)
            if not _url_in_scope(final_u, base_netloc, base_prefix):
                continue
            ct = (resp.content_type or "").lower()
            links: list[str] = []
            if "markdown" in ct or "text/plain" in ct or final_u.lower().endswith((".md", ".mdx", ".txt")):
                secs = split_markdown(urlparse(final_u).path or final_u, resp.text)
            elif "html" in ct or not ct:
                secs, links = split_html(final_u, resp.text)
            else:
                continue
            page_bytes = sum(len(b.encode("utf-8")) for _, _, b in secs)
            if total_bytes + page_bytes > MAX_BYTES and pages:
                truncated = True
                break
            visited.add(final_u)
            if secs:
                pages[final_u] = (_sha(resp.text), secs)
                total_bytes += page_bytes
            if use_bfs_links:
                for lk in links:
                    clk = _clean_page_url(lk)
                    if clk not in visited and _url_in_scope(clk, base_netloc, base_prefix):
                        queue.append(clk)
    if not pages:
        raise _SyncError("⚠️ محتوای قابل ایندکس در این آدرس پیدا نشد (یا سایت به درخواست پاسخ نداد).")
    return Crawl(pages, truncated, visited, failed)


async def _index_site(ctx: AppContext, source: str, site_url: str, *, force: bool) -> tuple[str, int, str]:
    crawl = await _crawl_site(site_url)
    pages = crawl.pages
    base = urlparse(normalize_site_url(site_url) or site_url)
    kept = {r["path"]: r["blob_sha"] for r in await ctx.ai_db.fetchall(
        "SELECT DISTINCT path, blob_sha FROM ai_sections WHERE source=?", (source,))
        if crawl.keeps(r["path"]) and _url_in_scope(r["path"], base.netloc.lower(), base.path.rstrip("/") or "/")}

    async def load(paths: list[str]) -> Loaded:
        return {p: [(a, t, b, f"{p}#{a}" if a else p) for a, t, b in pages[p][1]] for p in paths if p in pages}

    writes = await _apply_index(ctx, source, "repo", {**{u: v[0] for u, v in pages.items()}, **kept}, load, force=force)
    head = "site:" + _sha(*(f"{u}:{pages[u][0]}" for u in sorted(pages)))[:12]
    warn = (f"⚠️ بخشی از صفحات سایت به‌دلیل محدودیت (حداکثر {MAX_WEB_PAGES} صفحه / ۲ مگابایت) ایندکس نشد."
            if crawl.truncated else "")
    if crawl.failed:
        warn = (warn + "\n" if warn else "") + (f"⚠️ {len(crawl.failed)} صفحه‌ی سایت این بار باز نشد؛ نسخه‌ی قبلی‌شان "
                                                 "(اگر بود) در ایندکس ماند.")
    return head, writes, warn


async def _index_github_extra(ctx: AppContext, source: str, repo: str, *, force: bool) -> int:
    """Release notes and closed issues: answers to "is X fixed?" / "what's new in version Y?"."""
    if ctx.github is None:
        return 0
    ctx.github.token()
    client = ctx.github.client
    items: dict[str, tuple[str, list[tuple[str, str, str, str]]]] = {}
    releases, _ = await client.releases(repo, cache=False)
    for r in releases or []:
        if not isinstance(r, dict) or r.get("draft"):
            continue
        tag = str(r.get("tag_name") or "").strip()
        if not tag:
            continue
        name = str(r.get("name") or tag).strip()
        date = str(r.get("published_at") or "")[:10]
        body = f"نسخه {tag} ({date}) — {name}\n{str(r.get('body') or '')[:4000]}"
        items[f"gh:release:{tag}"] = (_sha(name, body), [("", f"📦 نسخه {name}"[:120], body, str(r.get("html_url") or ""))])
    for page in range(1, GH_ISSUE_PAGES + 1):
        issues, _ = await client.issues(repo, page, cache=False)
        if not issues:
            break
        for it in issues:
            if not isinstance(it, dict) or it.get("pull_request") or it.get("state") != "closed":
                continue
            n = int(it.get("number") or 0)
            title = str(it.get("title") or "").strip()
            body = f"Issue #{n} (بسته‌شده): {title}\n{str(it.get('body') or '')[:2500]}"
            items[f"gh:issue:{n}"] = (_sha(title, body), [("", f"🐞 #{n} {title}"[:120], body, str(it.get("html_url") or ""))])
        if len(issues) < 50:
            break

    async def load(paths: list[str]) -> Loaded:
        return {p: items[p][1] for p in paths}

    return await _apply_index(ctx, source, "gh:", {p: v[0] for p, v in items.items()}, load, force=force)


async def _index_notes(ctx: AppContext, source: str, *, force: bool = False) -> int:
    """Admin notes (corrections, FAQ from tickets) live in the main DB; the index holds a searchable copy."""
    rows = await ctx.db.fetchall("SELECT id, question, answer FROM ai_notes WHERE source=?", (source,))
    items = {
        f"note:{r['id']}": (_sha(r["question"], r["answer"]),
                            [("", f"📝 {r['question'][:100]}",
                              f"سؤال: {r['question']}\nجواب درست (تأییدشده توسط مدیر): {r['answer']}", "")])
        for r in rows
    }

    async def load(paths: list[str]) -> Loaded:
        return {p: items[p][1] for p in paths}

    return await _apply_index(ctx, source, "note:", {p: v[0] for p, v in items.items()}, load, force=force)


async def add_note(ctx: AppContext, *, source: str, question: str, answer: str, origin: str,
                   created_by: int | None) -> int:
    """Store an admin-approved Q/A (panel, /teach, a ticket reply) and make it searchable right away."""
    nid = await ctx.db.execute(
        "INSERT INTO ai_notes(source, question, answer, origin, created_by, created_at) VALUES(?,?,?,?,?,?)",
        (source, question.strip()[:1500], answer.strip()[:3000], origin, created_by, int(time.time())))
    await sync_notes(ctx, source)
    return nid


async def _index_summaries(ctx: AppContext, source: str) -> int:
    """The project brief's per-file summaries, searchable in Persian (`sum:<path>`)."""
    from . import brief
    items = await brief.summaries(ctx, source)

    async def load(paths: list[str]) -> Loaded:
        return {p: [("", f"🗺 {p[4:]}", f"خلاصه‌ی فایل `{p[4:]}`:\n{items[p[4:]][1]}", "")] for p in paths}

    return await _apply_index(ctx, source, "sum:", {f"sum:{p}": v[0] for p, v in items.items()}, load)


async def index_summaries(ctx: AppContext, source: str = "") -> None:
    """Re-index the summaries after a brief rebuild (caller holds the source's lock)."""
    if await _index_summaries(ctx, source):
        await _rebuild_fts(ctx.ai_db)
        await clear_cache(ctx, source)


async def sync_notes(ctx: AppContext, source: str = "") -> None:
    """Re-index a source's notes right after one is added, edited or removed."""
    async with _lock(source):
        if await _index_notes(ctx, source):
            await _extend_fts(ctx.ai_db)
            await clear_cache(ctx, source)


# ---- sync orchestration ----------------------------------------------------------------------------------------------
def _lock(source: str) -> asyncio.Lock:
    if source not in _LOCKS:
        _LOCKS[source] = asyncio.Lock()
    return _LOCKS[source]


async def sync_docs(ctx: AppContext, *, force: bool = False, source: str = "") -> dict[str, Any]:
    """Index one source (serialized per source). Returns the new state."""
    async with _lock(source):
        return await _sync_source(ctx, source, force=force)


async def _sync_source(ctx: AppContext, source: str, *, force: bool) -> dict[str, Any]:
    cfg = get_cfg(ctx, source)
    state = get_state(ctx, source)
    repo, site = (cfg.get("repo") or "").strip(), (cfg.get("site") or "").strip()
    if not repo and not site:
        return state
    if state.get("rules") != INDEX_RULES:                # what may be indexed changed: look at every file again
        state["sha"] = ""
    now = int(time.time())
    warns: list[str] = []
    head = state.get("sha") or ""
    writes = 0
    try:
        if repo:
            head, writes, warn = await _index_repo(ctx, source, cfg, state, force=force)
            warns.append(warn)
            if cfg.get("gh_extra", True):
                try:
                    writes += await _index_github_extra(ctx, source, repo, force=force)
                except GitHubError as e:
                    warns.append(f"⚠️ نسخه‌ها و issueهای گیت‌هاب خوانده نشد: {e.fa}")
        else:
            head, writes, warn = await _index_site(ctx, source, site, force=force)
            warns.append(warn)
        writes += await _index_notes(ctx, source, force=force)
        from . import brief, guide
        # with a user guide the code summaries only serve the strong model's second look: not paid for without one
        if ctx.settings.get("ai_strong") or await guide.load(ctx, source) is None:
            warn, _ = await brief.refresh(ctx, source)
            warns.append(warn)
            writes += await _index_summaries(ctx, source)
    except _SyncError as e:
        state.update(checked=now, error=str(e))
        await set_state(ctx, source, state)
        return state
    except GitHubError as e:
        state.update(checked=now, error=e.fa)
        await set_state(ctx, source, state)
        return state
    except Exception as e:
        log.exception("ai docs sync failed (source=%r)", source)
        state.update(checked=now, error=f"خطا در به‌روزرسانی داکیومنت: {type(e).__name__}")
        await set_state(ctx, source, state)
        return state

    if writes or force:
        await _rebuild_fts(ctx.ai_db)
        await clear_cache(ctx, source)
    from . import vectors
    warns.append(await vectors.refresh(ctx, source))

    row = await ctx.ai_db.fetchone(
        "SELECT COUNT(DISTINCT path) AS f, COUNT(*) AS s, COALESCE(SUM(tokens), 0) AS t FROM ai_sections "
        "WHERE source=? AND path NOT LIKE 'note:%' AND path NOT LIKE 'sum:%'", (source,))
    if not row["s"]:
        warns.append("⚠️ فایل یا صفحه‌ی قابل ایندکس پیدا نشد.")
    new_state = {"sha": head, "checked": now, "error": "\n".join(w for w in warns if w),
                 "files": int(row["f"] or 0), "sections": int(row["s"] or 0), "tokens": int(row["t"] or 0), "rules": INDEX_RULES}
    if get_cfg(ctx, source) != cfg:                      # changed meanwhile: this was made with the old settings
        new_state["sha"] = ""
    await set_state(ctx, source, new_state)
    return new_state


def is_running(ctx: AppContext, source: str = "") -> bool:
    task = _RUNNING.get((id(ctx), source))
    return task is not None and not task.done()


def start_sync(ctx: AppContext, source: str = "", *, force: bool = False,
               on_done: Callable[[dict[str, Any]], Awaitable[None]] | None = None) -> bool:
    """Index in the background (a crawl or first clone can take minutes). False if this source is already syncing."""
    key = (id(ctx), source)
    if is_running(ctx, source):
        return False

    async def _run() -> None:
        try:
            st = await sync_docs(ctx, force=force, source=source)
            if on_done is not None:
                await on_done(st)
        except Exception:
            log.exception("background docs sync failed (source=%r)", source)

    task = asyncio.create_task(_run())
    _RUNNING[key] = task
    task.add_done_callback(lambda t: _RUNNING.pop(key, None) if _RUNNING.get(key) is t else None)
    return True


async def wait_syncs() -> None:
    """Wait for every background sync and brief rebuild (shutdown / tests)."""
    from . import brief
    tasks = [t for t in (*_RUNNING.values(), *brief._RUNNING.values()) if not t.done()]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def stop_syncs() -> None:
    """Cancel running background syncs (shutdown: a long crawl must not hold the bot up)."""
    from . import brief
    tasks = [t for t in (*_RUNNING.values(), *brief._RUNNING.values()) if not t.done()]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def scheduler_step(bot, ctx: AppContext, now: int) -> None:
    """Every scheduler tick: start (never await) the syncs that are due — every 10m for repos, 6h for websites."""
    if not ctx.settings.get("ai_on"):
        return
    for source in sources(ctx):
        cfg = get_cfg(ctx, source)
        interval = SYNC_INTERVAL if (cfg.get("repo") or "").strip() else SITE_SYNC_INTERVAL
        key = (id(ctx), source)
        if now - _LAST_SCHED_RUN.get(key, 0) < interval:
            continue
        _LAST_SCHED_RUN[key] = now
        start_sync(ctx, source)


_FA_TO_EN: dict[str, tuple[str, ...]] = {
    "نصب": ("install", "setup", "deploy"),
    "اپدیت": ("update", "upgrade"),
    "آپدیت": ("update", "upgrade"),
    "بروزرسانی": ("update", "upgrade"),
    "بکاپ": ("backup", "restore"),
    "پشتیبان": ("backup", "restore"),
    "بازگردانی": ("restore", "backup"),
    "خطا": ("error", "exception", "fail"),
    "ارور": ("error", "exception", "fail"),
    "باگ": ("bug", "error", "ticket"),
    "اخطار": ("warn", "warning"),
    "مسدود": ("ban", "gban"),
    "بن": ("ban", "gban"),
    "میوت": ("mute", "restrict"),
    "سکوت": ("mute", "quiet"),
    "قفل": ("lock", "unlock"),
    "کپچا": ("captcha",),
    "خوش": ("welcome", "greet"),
    "دونیت": ("donate", "pay", "wallet"),
    "پرداخت": ("pay", "payment", "receipt", "wallet"),
    "ولت": ("wallet",),
    "تیکت": ("ticket", "support"),
    "پشتیبانی": ("support", "ticket"),
    "تنظیم": ("setting", "config", "conf"),
    "تنظیمات": ("settings", "config", "conf"),
    "کانفیگ": ("config", "env", "settings"),
    "گیتهاب": ("github", "repo", "poller"),
    "گیت": ("github", "git", "repo"),
    "ادمین": ("admin", "perm", "role"),
    "مدیر": ("admin", "owner", "role"),
    "مالک": ("owner", "admin"),
    "دسترسی": ("perm", "permission", "right"),
    "حذف": ("delete", "remove", "clean"),
    "پاک": ("clean", "delete", "clear"),
    "پاکسازی": ("clean", "cleaner", "cleanup"),
    "گروه": ("group", "chat"),
    "دستور": ("command", "cmd"),
    "کامند": ("command", "cmd"),
    "پاسخ": ("reply", "answer", "response"),
    "فیلتر": ("filter", "reply", "blocklist"),
    "کلمات": ("blocklist", "word"),
    "فلود": ("flood", "rate"),
    "سرور": ("server", "service", "systemd", "deploy"),
    "سرویس": ("service", "systemd"),
    "دیتابیس": ("db", "database", "sqlite", "migration"),
    "مهاجرت": ("migration", "migrate"),
    "عضویت": ("force_join", "join", "channel"),
    "کانال": ("channel", "log_chat", "force_join"),
    "سقف": ("budget", "cap", "limit"),
    "هزینه": ("cost", "budget", "usd", "price"),
    "مدل": ("model", "provider", "claude"),
    "کلید": ("key", "token", "secret", "crypto"),
    "توکن": ("token", "key", "auth"),
    "داکیومنت": ("docs", "doc", "readme"),
    "راهنما": ("help", "docs", "readme"),
    "فعال": ("enable", "toggle", "on"),
    "غیرفعال": ("disable", "toggle", "off"),
    "روشن": ("enable", "toggle", "on"),
    "خاموش": ("disable", "toggle", "off"),
    "ربات": ("bot", "telegram"),
    "پیام": ("message", "msg", "send"),
    "ارسال": ("send", "broadcast"),
    "همگانی": ("broadcast",),
    "کاربر": ("user", "member"),
    "کاربران": ("users", "member"),
    "عضو": ("member", "join"),
    "دکمه": ("button", "keyboard", "markup"),
    "منو": ("menu", "keyboard"),
    "زبان": ("lang", "language", "i18n"),
    "آمار": ("stats", "statistics"),
    "امار": ("stats", "statistics"),
    "گزارش": ("report", "log", "stats"),
    "لاگ": ("log", "logging"),
    "زمانبندی": ("schedule", "scheduler", "cron"),
    "یادآوری": ("remind", "reminder", "snooze"),
    "اشتراک": ("subscription", "subscribe"),
    "قیمت": ("price", "pricing", "cost"),
    "اجرا": ("run", "start", "main"),
    "راه": ("start", "setup"),
    "پورت": ("port",),
    "پروکسی": ("proxy",),
    "وبهوک": ("webhook",),
    "هوش": ("ai", "model"),
    "مصنوعی": ("ai",),
    "ایندکس": ("index", "sync"),
    "همگام": ("sync",),
    "سینک": ("sync",),
    "اتصال": ("connection", "conn", "connect"),
    "ورود": ("login", "auth"),
    "رمز": ("password", "secret", "key"),
    "متغیر": ("env", "variable", "config"),
    "محیطی": ("env", "environment"),
    "لینک": ("link", "url"),
    "ویرایش": ("edit", "update"),
    "اضافه": ("add", "create"),
    "ساخت": ("create", "build", "new"),
    "جدید": ("new", "create"),
    "لیست": ("list",),
    "فهرست": ("list", "index"),
    "جستجو": ("search", "find"),
    "اخراج": ("kick", "ban"),
    "هشدار": ("warn", "warning"),
    "تایید": ("confirm", "approve", "verify"),
    "پروفایل": ("profile",),
    "تاپیک": ("topic", "thread", "forum"),
}


# Question words / fillers that match almost everything and drown the real keywords in the ranking
_STOPWORDS = frozenset("""
از به با در که را رو این اون آن ان یه یک هست است هستش میشه می شه شد بشه چطور چطوری چجوری چگونه چیه چی چیست چه
کجا کجاست کجای چرا آیا ایا لطفا لطفاً سلام ممنون مرسی من تو ما شما او برای باید کنم کنیم کنه کند کرد کن کرده کردم بود
دارم داره دارد داریم نه بله هم یا اگر اگه ولی اما تا ها های هایی ای رو بر بی تو توی داخل مثلا یعنی خب خوب الان کی چند
the a an is are was be how what where why when which who do does did to of in on for with i my me you it this that
can could should would will please hi hello there and or not
""".split())


def _split_ident(word: str) -> list[str]:
    """Split code identifiers (snake_case / camelCase) into their parts as extra search terms."""
    parts = [p for p in re.split(r"_+", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", word)) if p]
    return [p.lower() for p in parts] if len(parts) > 1 else []


def _expand_query(query: str) -> list[str]:
    raw_words = re.findall(r"[A-Za-z_][A-Za-z0-9_]{1,}", query or "")
    base = [w for w in norm(query).split() if len(w) >= 2 and w not in _STOPWORDS]
    for rw in raw_words:
        base.extend(p for p in _split_ident(rw) if len(p) >= 3)
    out: list[str] = []
    seen: set[str] = set()
    for w in base:
        if w in _STOPWORDS:
            continue
        if w not in seen:
            seen.add(w)
            out.append(w)
        for en in _FA_TO_EN.get(w, ()):
            if en not in seen:
                seen.add(en)
                out.append(en)
    return out[:24]


def _cap_sections(rows: list[dict[str, Any]], max_sections: int = TOP_SECTIONS,
                  max_tokens: int = MAX_CONTEXT_TOKENS) -> list[dict[str, Any]]:
    picked: list[dict[str, Any]] = []
    used = 0
    for r in rows:
        t = int(r.get("tokens") or est_tokens(r.get("body", "")))
        if len(picked) >= max_sections:
            break
        if picked and used + t > max_tokens:
            continue                     # skip a too-big section but keep filling with smaller relevant ones
        picked.append(r)
        used += t
    return picked


_CODE_HINTS = frozenset("""
کد تابع فایل کلاس متد ماژول ارور خطا اکسپشن پایتون اسکریپت دیتابیس جدول متغیر سورس پیاده سازی import def class
function method module error exception traceback python script sql table variable source api code bug
""".split())


def prefers_code(query: str) -> bool:
    """A developer question (identifiers, file names, errors) is answered from code first; others from the docs."""
    q = query or ""
    if re.search(r"[A-Za-z]+_[A-Za-z_]+|[a-z][A-Z][a-z]|\.\w{1,4}\b|Traceback|Error\b", q):
        return True
    return any(w in _CODE_HINTS for w in norm(q).split())


_COLS = "s.id, s.path, s.anchor, s.title, s.body, s.url, s.tokens"


def _source_filter(source: str) -> tuple[str, tuple[Any, ...]]:
    """A group with its own docs also sees the global admin notes."""
    if source:
        return "(s.source=? OR (s.source='' AND s.path LIKE 'note:%'))", (source,)
    return "s.source=''", ()


async def _keyword_rank(ctx: AppContext, words: list[str], source: str, limit: int,
                        notes_only: bool = False) -> list[dict[str, Any]]:
    flt, args = _source_filter(source)
    if notes_only:
        flt += " AND s.path LIKE 'note:%'"
    if await ensure_fts(ctx.ai_db):
        try:
            fts_q = " OR ".join(f'"{w}"' for w in words)
            rows = await ctx.ai_db.fetchall(
                f"SELECT {_COLS} FROM ai_sections_fts f JOIN ai_sections s ON s.id = f.rowid "
                f"WHERE ai_sections_fts MATCH ? AND {flt} ORDER BY bm25(ai_sections_fts, 4.0, 1.0) LIMIT ?",
                (fts_q, *args, limit),
            )
            return [dict(r) for r in rows]
        except Exception:
            log.debug("FTS search failed; using keyword scoring", exc_info=True)
    rows = await ctx.ai_db.fetchall(f"SELECT {_COLS} FROM ai_sections s WHERE {flt} ORDER BY s.path, s.id", args)
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, r in enumerate(rows):
        np, nt, nb = norm(r["path"]), norm(r["title"]), norm(r["body"])
        score = sum(np.count(w) * 4 + nt.count(w) * 3 + min(nb.count(w), 5) for w in words)
        if score > 0:
            scored.append((score, -idx, dict(r)))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [x[2] for x in scored[:limit]]


async def search_sections(ctx: AppContext, query: str, *, source: str = "", exclude: set[int] | None = None,
                          max_sections: int = TOP_SECTIONS, max_tokens: int = MAX_CONTEXT_TOKENS,
                          semantic: bool = False) -> list[dict[str, Any]]:
    """Rank a source's sections for `query`: bm25 (or keyword scoring) fused with embeddings when enabled, with a
    boost for docs or code depending on the kind of question and for admin notes."""
    exclude = exclude or set()
    words = _expand_query(query)
    pool = (max_sections + len(exclude)) * 4
    async def _kw() -> list[dict[str, Any]]:
        return await _keyword_rank(ctx, words, source, pool) if words else []

    async def _sem() -> list[tuple[int, float]]:
        from . import vectors
        return await vectors.search(ctx, query, source, pool) if semantic else []

    kw_rows, sem_hits = await asyncio.gather(_kw(), _sem())       # the query embedding is a network call
    by_id: dict[int, dict[str, Any]] = {r["id"]: r for r in kw_rows}
    score: dict[int, float] = {r["id"]: 1.0 / (60 + i) for i, r in enumerate(kw_rows)}
    if sem_hits:
        for i, (sid, _) in enumerate(sem_hits):
            score[sid] = score.get(sid, 0.0) + 1.0 / (60 + i)
        missing = [sid for sid in score if sid not in by_id]
        if missing:
            marks = ",".join("?" for _ in missing)
            for r in await ctx.ai_db.fetchall(f"SELECT {_COLS} FROM ai_sections s WHERE s.id IN ({marks})", tuple(missing)):
                by_id[r["id"]] = dict(r)
    code_first = prefers_code(query)
    for sid, r in by_id.items():
        if r["path"].startswith("note:"):
            score[sid] = score.get(sid, 0.0) * 1.5
        elif local_repo.is_code_path(r["path"]) == code_first:
            score[sid] = score.get(sid, 0.0) * 1.25
    ranked = [by_id[sid] for sid in sorted(score, key=lambda k: score[k], reverse=True)
              if sid in by_id and sid not in exclude]
    return _cap_sections(ranked, max_sections, max_tokens)


async def retrieve_sections(ctx: AppContext, query: str, source: str = "", *,
                            whole_limit: int = SMALL_DOCS_TOKENS) -> tuple[list[dict[str, Any]], bool]:
    """Return (sections, is_whole_docs) for the prompt: matching admin notes first, then the best sections.

    A source of at most `whole_limit` tokens is sent whole (the brief's file summaries are left out then: the files
    themselves are there)."""
    flt, args = _source_filter(source)
    flt_raw = f"{flt} AND s.path NOT LIKE 'sum:%'"
    total = int(await ctx.ai_db.scalar(f"SELECT COALESCE(SUM(s.tokens), 0) FROM ai_sections s WHERE {flt_raw}",
                                       args, 0) or 0)
    if total <= whole_limit:
        rows = await ctx.ai_db.fetchall(f"SELECT {_COLS} FROM ai_sections s WHERE {flt_raw} "
                                        "ORDER BY s.path LIKE 'note:%' DESC, s.path, s.id", args)     # notes first
        return [dict(r) for r in rows], True
    words = _expand_query(query)
    notes = (await _keyword_rank(ctx, words, source, MAX_NOTES, notes_only=True))[:MAX_NOTES] if words else []
    secs = await search_sections(ctx, query, source=source, exclude={n["id"] for n in notes},
                                 max_sections=TOP_SECTIONS - len(notes), semantic=True)
    if not secs and not notes:
        # nothing matched: give the model the project overview (README / docs intro) instead of nothing
        rows = await ctx.ai_db.fetchall(
            f"SELECT {_COLS} FROM ai_sections s WHERE {flt} AND lower(s.path) LIKE '%readme%' "
            "ORDER BY length(s.path), s.id LIMIT ?", (*args, TOP_SECTIONS))
        secs = _cap_sections([dict(r) for r in rows], 4, MAX_CONTEXT_TOKENS // 2)
    return notes + secs, False


async def read_file_slice(ctx: AppContext, rel_path: str, start_line: int = 1, end_line: int = 100,
                          source: str = "") -> str | None:
    """A file slice from the local clone, falling back to its indexed sections; secrets and excluded files never."""
    excludes = local_repo.excludes_of(get_cfg(ctx, source))
    clean = (rel_path or "").strip().lstrip("/")
    if not local_repo.readable(clean, excludes):
        return None
    snippet = local_repo.read_local_slice(ctx.config, clean, start_line, end_line, source=source, excludes=excludes)
    if snippet:
        return snippet
    rows = await ctx.ai_db.fetchall(
        "SELECT title, body FROM ai_sections WHERE source=? AND path=? ORDER BY id LIMIT 4", (source, clean))
    if not rows:
        return None
    return "\n\n".join(r["body"] for r in rows)[:6000]


async def section_titles(ctx: AppContext, ids: list[int]) -> dict[int, dict[str, Any]]:
    """id -> {title, url, path} for the given sections (buttons, the test screen, the log)."""
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    rows = await ctx.ai_db.fetchall(f"SELECT id, title, url, path FROM ai_sections WHERE id IN ({marks})", tuple(ids))
    return {r["id"]: dict(r) for r in rows}


def format_sections(sections: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        f'<section id="{s["id"]}" path="{s.get("path", "")}" title="{s["title"]}">\n{s["body"]}\n</section>'
        for s in sections
    )
