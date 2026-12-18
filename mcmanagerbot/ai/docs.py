"""GitHub Markdown documentation indexing and section retrieval."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import logging
import re
import time
import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from urllib.parse import quote, urljoin, urlparse, urlunparse

from ..core.textnorm import norm
from ..github.api import GitHubError, aiohttp_transport
from . import repo as local_repo

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger("mcmanagerbot.ai.docs")

MAX_FILES = 300
MAX_WEB_PAGES = 100
MAX_BYTES = 2 * 1024 * 1024          # 2 MB total
WHOLE_DOCS_TOKENS = 60000
SMALL_DOCS_TOKENS = 10000            # send everything when the whole index is small (<=10K tokens)
TOP_SECTIONS = 12
MAX_CONTEXT_TOKENS = 12000           # retrieved snippets per prompt: enough real code/docs for grounded answers
SEARCH_SECTIONS = 6                  # extra sections per model-requested SEARCH
SEARCH_TOKENS = 6000
MAX_SECTION_TOKENS = 1500
SYNC_INTERVAL = 600                  # 10 minutes (GitHub)
SITE_SYNC_INTERVAL = 6 * 3600        # 6 hours (website crawl)
WEB_TIMEOUT = 20.0
WEB_USER_AGENT = "MCManagerBot-DocsIndexer/1.0"

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_SLUG_STRIP_RE = re.compile(r"[^\w\s\u0600-\u06FF\u200c-]", re.UNICODE)
_SKIP_EXTS = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".pdf", ".zip", ".tar", ".gz", ".rar", ".7z", ".exe", ".dmg", ".apk",
    ".mp3", ".mp4", ".wav", ".webm", ".avi", ".mov",
    ".css", ".js", ".mjs", ".map", ".woff", ".woff2", ".ttf", ".eot", ".json", ".xml",
)

_LAST_SCHED_RUN: dict[int, float] = {}
_SYNC_LOCK = asyncio.Lock()


@dataclass
class WebResponse:
    status: int
    content_type: str = "text/html"
    text: str = ""
    final_url: str = ""


async def aiohttp_web_fetch(url: str, timeout: float = WEB_TIMEOUT) -> WebResponse:
    import aiohttp
    try:
        headers = {"User-Agent": WEB_USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/markdown,text/plain,application/xml;q=0.9,*/*;q=0.5"}
        cur = url
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout), trust_env=True) as session:
            for _ in range(4):
                async with session.get(cur, headers=headers, allow_redirects=False) as resp:
                    if resp.status in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                        nxt = urljoin(cur, resp.headers["location"].strip())
                        if not normalize_site_url(nxt):
                            return WebResponse(0, "", "", cur)
                        cur = nxt
                        continue
                    ct = (resp.headers.get("content-type") or "").lower()
                    raw = await resp.content.read(1024 * 1024)
                    return WebResponse(resp.status, ct, raw.decode("utf-8", errors="replace"), cur)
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


async def ensure_fts(db) -> bool:
    """Create the contentless FTS5 virtual table if SQLite was compiled with FTS5. Safe to call repeatedly."""
    try:
        has = await db.scalar("SELECT sqlite_compileoption_used('ENABLE_FTS5')", (), 0)
        if not has:
            return False
        await db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS ai_sections_fts USING fts5(title, body, content='')")
        return True
    except Exception:
        return False


async def _rebuild_fts(db) -> None:
    if not await ensure_fts(db):
        return
    rows = await db.fetchall("SELECT id, title, body FROM ai_sections")
    stmts: list[tuple[str, tuple[Any, ...]]] = [
        ("DROP TABLE IF EXISTS ai_sections_fts", ()),
        ("CREATE VIRTUAL TABLE ai_sections_fts USING fts5(title, body, content='')", ()),
    ]
    for r in rows:
        stmts.append(("INSERT INTO ai_sections_fts(rowid, title, body) VALUES(?,?,?)",
                      (r["id"], norm(r["title"]), norm(r["body"]))))
    await db.batch(stmts)
    await db.vacuum(full=False)


async def clear_docs(ctx: AppContext) -> None:
    """Reset docs config/state to defaults and delete all indexed sections, FTS rows, and local clone."""
    await ctx.ai_db.execute("DELETE FROM ai_sections")
    await ctx.ai_db.execute("DROP TABLE IF EXISTS ai_sections_fts")
    await ctx.ai_db.vacuum(full=True)
    local_repo.clear_local_clone(ctx.config)
    await ctx.settings.set("ai_docs", {"repo": "", "branch": "", "path": "docs", "url": "", "site": "", "include_code": True})
    await ctx.settings.set("ai_docs_state", {"sha": "", "checked": 0, "error": "", "files": 0, "sections": 0, "tokens": 0})


def _match_prefix(path: str, prefix: str) -> bool:
    p = (prefix or "").strip().strip("/")
    if not p:
        return True
    return path == p or path.startswith(p + "/")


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


async def _sync_site_docs(ctx: AppContext, site_url: str, *, force: bool = False) -> dict[str, Any]:
    """Crawl/index a public HTTPS documentation website into `ai_sections`."""
    state = ctx.settings.get("ai_docs_state") or {"sha": "", "checked": 0, "error": "", "files": 0, "sections": 0, "tokens": 0}
    now = int(time.time())
    norm_site = normalize_site_url(site_url)
    if not norm_site:
        state["checked"] = now
        state["error"] = "آدرس سایت معتبر نیست (باید با https:// و دامنه‌ی عمومی باشد)."
        await ctx.settings.set("ai_docs_state", state)
        return state

    parsed = urlparse(norm_site)
    base_netloc = parsed.netloc.lower()
    base_prefix = parsed.path.rstrip("/") if parsed.path and parsed.path != "/" else "/"

    try:
        # Direct Markdown/text file URL
        is_direct_text = parsed.path.lower().endswith((".md", ".mdx", ".txt"))
        sitemap_urls: list[str] = [] if is_direct_text else await _discover_sitemap_urls(norm_site, base_netloc, base_prefix)

        pages_data: dict[str, tuple[str, list[tuple[str, str, str]]]] = {}   # page_url -> (sha, sections)
        total_bytes = 0
        truncated = False

        if sitemap_urls:
            queue = deque(sitemap_urls)
            use_bfs_links = False
        else:
            queue = deque([_clean_page_url(norm_site)])
            use_bfs_links = not is_direct_text

        visited: set[str] = set()
        while queue:
            u = queue.popleft()
            if u in visited:
                continue
            if len(pages_data) >= MAX_WEB_PAGES:
                truncated = True
                break
            visited.add(u)
            resp = await WEB_TRANSPORT(u, WEB_TIMEOUT)
            if not (200 <= resp.status < 300) or not resp.text.strip():
                continue
            final_u = _clean_page_url(resp.final_url or u)
            if not _url_in_scope(final_u, base_netloc, base_prefix):
                continue

            ct = (resp.content_type or "").lower()
            if "markdown" in ct or "text/plain" in ct or final_u.lower().endswith((".md", ".mdx", ".txt")):
                secs = split_markdown(urlparse(final_u).path or final_u, resp.text)
                links: list[str] = []
            elif "html" in ct or not ct:
                secs, links = split_html(final_u, resp.text)
            else:
                continue

            page_bytes = sum(len(b.encode("utf-8")) for _, _, b in secs)
            if total_bytes + page_bytes > MAX_BYTES and pages_data:
                truncated = True
                break
            if secs:
                bsha = hashlib.sha256(resp.text.encode("utf-8", errors="ignore")).hexdigest()[:16]
                pages_data[final_u] = (bsha, secs)
                total_bytes += page_bytes

            if use_bfs_links:
                for lk in links:
                    clk = _clean_page_url(lk)
                    if clk not in visited and _url_in_scope(clk, base_netloc, base_prefix):
                        queue.append(clk)

        if not pages_data:
            state["checked"] = now
            state["error"] = "⚠️ محتوای قابل ایندکس در این آدرس پیدا نشد (یا سایت به درخواست پاسخ نداد)."
            await ctx.settings.set("ai_docs_state", state)
            return state

        existing_rows = await ctx.ai_db.fetchall("SELECT DISTINCT path, blob_sha FROM ai_sections")
        existing = {r["path"]: r["blob_sha"] for r in existing_rows}

        stmts: list[tuple[str, tuple[Any, ...]]] = []
        for old_p in existing:
            if old_p not in pages_data:
                stmts.append(("DELETE FROM ai_sections WHERE path=?", (old_p,)))

        for page_u in sorted(pages_data):
            bsha, secs = pages_data[page_u]
            if not force and existing.get(page_u) == bsha:
                continue
            stmts.append(("DELETE FROM ai_sections WHERE path=?", (page_u,)))
            for anchor, title, body in secs:
                sec_u = f"{page_u}#{anchor}" if anchor else page_u
                stmts.append((
                    "INSERT INTO ai_sections(path, blob_sha, anchor, title, body, url, tokens) VALUES(?,?,?,?,?,?,?)",
                    (page_u, bsha, anchor, title, body, sec_u, est_tokens(body)),
                ))

        if stmts:
            await ctx.ai_db.batch(stmts)
        if stmts or force:
            await _rebuild_fts(ctx.ai_db)

        files_cnt = await ctx.ai_db.scalar("SELECT COUNT(DISTINCT path) FROM ai_sections", (), 0)
        sec_cnt = await ctx.ai_db.scalar("SELECT COUNT(*) FROM ai_sections", (), 0)
        tok_cnt = await ctx.ai_db.scalar("SELECT COALESCE(SUM(tokens), 0) FROM ai_sections", (), 0)
        digest = hashlib.sha256(
            ",".join(f"{u}:{pages_data[u][0]}" for u in sorted(pages_data)).encode()
        ).hexdigest()[:12]

        warn = ""
        if truncated:
            warn = f"⚠️ بخشی از صفحات سایت به‌دلیل محدودیت (حداکثر {MAX_WEB_PAGES} صفحه / ۲ مگابایت) ایندکس نشد."

        new_state = {
            "sha": f"site:{digest}",
            "checked": now,
            "error": warn,
            "files": int(files_cnt or 0),
            "sections": int(sec_cnt or 0),
            "tokens": int(tok_cnt or 0),
        }
        await ctx.settings.set("ai_docs_state", new_state)
        return new_state
    except Exception as e:
        log.exception("ai_docs site sync failed")
        state["checked"] = now
        state["error"] = f"خطا در خواندن سایت داکیومنت: {type(e).__name__}"
        await ctx.settings.set("ai_docs_state", state)
        return state


async def _sync_local_repo_docs(
    ctx: AppContext,
    repo: str,
    branch: str,
    docs_path: str,
    url_tpl: str,
    include_code: bool,
    *,
    force: bool = False,
) -> dict[str, Any] | None:
    """Fast local git clone/pull + offline code & docs indexing + Repo Map generation."""
    state = ctx.settings.get("ai_docs_state") or {"sha": "", "checked": 0, "error": "", "files": 0, "sections": 0, "tokens": 0}
    now = int(time.time())
    token = ctx.github.token() if ctx.github is not None else ""
    res = await local_repo.sync_local_clone(ctx.config, repo, branch, token)
    if res is None:
        return None
    head_sha, resolved_branch = res

    has_sections = bool(await ctx.ai_db.scalar("SELECT 1 FROM ai_sections LIMIT 1", (), 0))
    if not force and has_sections and head_sha == state.get("sha") and local_repo.load_repo_map(ctx.config):
        state["checked"] = now
        await ctx.settings.set("ai_docs_state", state)
        return state

    files = await asyncio.to_thread(local_repo.scan_local_files, ctx.config, docs_path=docs_path, include_code=include_code)
    rmap = await asyncio.to_thread(local_repo.build_repo_map, files)
    local_repo.save_repo_map(ctx.config, rmap)

    existing_rows = await ctx.ai_db.fetchall("SELECT DISTINCT path, blob_sha FROM ai_sections")
    existing = {r["path"]: r["blob_sha"] for r in existing_rows}
    wanted = {p: sha for p, sha, _ in files}

    stmts: list[tuple[str, tuple[Any, ...]]] = []
    for old_p in existing:
        if old_p not in wanted:
            stmts.append(("DELETE FROM ai_sections WHERE path=?", (old_p,)))

    unchanged_paths = [p for p, bsha, _ in files if not force and existing.get(p) == bsha]
    if unchanged_paths:
        placeholders = ",".join("?" for _ in unchanged_paths)
        urows = await ctx.ai_db.fetchall(
            f"SELECT id, path, anchor, url FROM ai_sections WHERE path IN ({placeholders})",
            tuple(unchanged_paths),
        )
        for ur in urows:
            is_doc = local_repo.is_doc_file(ur["path"])
            new_url = section_url(repo, resolved_branch, ur["path"], ur["anchor"], docs_path, url_tpl if is_doc else "")
            if new_url != ur["url"]:
                stmts.append(("UPDATE ai_sections SET url=? WHERE id=?", (new_url, ur["id"])))

    changed_files = [(p, bsha, text) for p, bsha, text in files if force or existing.get(p) != bsha]

    def _split_all(items):
        out = []
        for p, bsha, text in items:
            is_doc = local_repo.is_doc_file(p)
            secs = split_markdown(p, text) if is_doc else local_repo.split_code(p, text)
            out.append((p, bsha, is_doc, secs))
        return out

    if changed_files:
        parsed_files = await asyncio.to_thread(_split_all, changed_files)
        for p, bsha, is_doc, sections in parsed_files:
            stmts.append(("DELETE FROM ai_sections WHERE path=?", (p,)))
            for anchor, title, body in sections:
                url = section_url(repo, resolved_branch, p, anchor, docs_path, url_tpl if is_doc else "")
                stmts.append((
                    "INSERT INTO ai_sections(path, blob_sha, anchor, title, body, url, tokens) VALUES(?,?,?,?,?,?,?)",
                    (p, bsha, anchor, title, body, url, est_tokens(body)),
                ))

    if stmts:
        await ctx.ai_db.batch(stmts)
    if stmts or force:
        await _rebuild_fts(ctx.ai_db)

    files_cnt = await ctx.ai_db.scalar("SELECT COUNT(DISTINCT path) FROM ai_sections", (), 0)
    sec_cnt = await ctx.ai_db.scalar("SELECT COUNT(*) FROM ai_sections", (), 0)
    tok_cnt = await ctx.ai_db.scalar("SELECT COALESCE(SUM(tokens), 0) FROM ai_sections", (), 0)

    warn = ""
    if sec_cnt == 0:
        warn = "⚠️ فایل قابل ایندکس در ریپو پیدا نشد."

    new_state = {
        "sha": head_sha,
        "checked": now,
        "error": warn,
        "files": int(files_cnt or 0),
        "sections": int(sec_cnt or 0),
        "tokens": int(tok_cnt or 0),
    }
    await ctx.settings.set("ai_docs_state", new_state)
    return new_state


async def sync_docs(ctx: AppContext, *, force: bool = False) -> dict[str, Any]:
    """Fetch changed docs/code from local git clone, GitHub API, OR a public docs website (serialized)."""
    async with _SYNC_LOCK:
        return await _sync_docs_unlocked(ctx, force=force)


async def _sync_docs_unlocked(ctx: AppContext, *, force: bool = False) -> dict[str, Any]:
    cfg = ctx.settings.get("ai_docs") or {}
    state = ctx.settings.get("ai_docs_state") or {"sha": "", "checked": 0, "error": "", "files": 0, "sections": 0, "tokens": 0}
    repo = (cfg.get("repo") or "").strip()
    site = (cfg.get("site") or "").strip()
    if not repo:
        if site:
            return await _sync_site_docs(ctx, site, force=force)
        return state
    branch = (cfg.get("branch") or "").strip()
    docs_path = (cfg.get("path") or "").strip().strip("/")
    url_tpl = (cfg.get("url") or "").strip()
    include_code = bool(cfg.get("include_code", True))
    now = int(time.time())

    # Prefer fast local git clone/pull in live mode (skip when tests inject a fake GitHub API transport)
    if ctx.github is not None and ctx.github.client.transport is aiohttp_transport:
        local_res = await _sync_local_repo_docs(ctx, repo, branch, docs_path, url_tpl, include_code, force=force)
        if local_res is not None:
            return local_res

    # Ensure GitHub client has the latest decrypted token
    if ctx.github is None:
        state["checked"] = now
        state["error"] = "سرویس گیت‌هاب در دسترس نیست."
        await ctx.settings.set("ai_docs_state", state)
        return state
    ctx.github.token()
    client = ctx.github.client

    try:
        if not branch:
            info = await client.repo(repo)
            branch = str(info.get("default_branch") or "main")
        br_data, _ = await client.branch(repo, branch)
        head_sha = str((br_data.get("commit") or {}).get("sha") or "")
        if not head_sha:
            raise GitHubError("bad", "missing branch commit sha")

        has_sections = bool(await ctx.ai_db.scalar("SELECT 1 FROM ai_sections LIMIT 1", (), 0))
        if not force and has_sections and head_sha == state.get("sha"):
            state["checked"] = now
            await ctx.settings.set("ai_docs_state", state)
            return state

        tree_data, _ = await client.get(f"/repos/{quote(repo, safe='/')}/git/trees/{quote(head_sha, safe='')}?recursive=1")
        tree = (tree_data or {}).get("tree") or []
        md_files = sorted(
            [
                item for item in tree
                if item.get("type") == "blob"
                and _match_prefix(item.get("path", ""), docs_path)
                and item.get("path", "").lower().endswith((".md", ".mdx"))
            ],
            key=lambda x: x["path"],
        )

        selected = md_files

        existing_rows = await ctx.ai_db.fetchall("SELECT DISTINCT path, blob_sha FROM ai_sections")
        existing = {r["path"]: r["blob_sha"] for r in existing_rows}
        wanted = {item["path"]: item.get("sha", "") for item in selected}

        removed = [p for p in existing if p not in wanted]
        changed = [item for item in selected if existing.get(item["path"]) != item.get("sha", "")]
        unchanged_paths = [item["path"] for item in selected if existing.get(item["path"]) == item.get("sha", "")]

        stmts: list[tuple[str, tuple[Any, ...]]] = []
        for p in removed:
            stmts.append(("DELETE FROM ai_sections WHERE path=?", (p,)))

        # If repo/branch/path/url template changed while blob_sha stayed identical, refresh URLs without re-fetching
        if unchanged_paths:
            placeholders = ",".join("?" for _ in unchanged_paths)
            urows = await ctx.ai_db.fetchall(
                f"SELECT id, path, anchor, url FROM ai_sections WHERE path IN ({placeholders})",
                tuple(unchanged_paths),
            )
            for ur in urows:
                new_url = section_url(repo, branch, ur["path"], ur["anchor"], docs_path, url_tpl)
                if new_url != ur["url"]:
                    stmts.append(("UPDATE ai_sections SET url=? WHERE id=?", (new_url, ur["id"])))

        for item in changed:
            p = item["path"]
            bsha = item.get("sha", "")
            content_data, _ = await client.get(
                f"/repos/{quote(repo, safe='/')}/contents/{quote(p, safe='/')}?ref={quote(head_sha, safe='')}",
                cache=False,
            )
            raw_b64 = (content_data or {}).get("content") or ""
            try:
                raw_text = base64.b64decode(raw_b64).decode("utf-8", errors="replace")
            except Exception:
                raw_text = ""
            sections = split_markdown(p, raw_text)
            stmts.append(("DELETE FROM ai_sections WHERE path=?", (p,)))
            for anchor, title, body in sections:
                url = section_url(repo, branch, p, anchor, docs_path, url_tpl)
                stmts.append((
                    "INSERT INTO ai_sections(path, blob_sha, anchor, title, body, url, tokens) VALUES(?,?,?,?,?,?,?)",
                    (p, bsha, anchor, title, body, url, est_tokens(body)),
                ))

        if stmts:
            await ctx.ai_db.batch(stmts)
        if stmts or force:
            await _rebuild_fts(ctx.ai_db)

        files_cnt = await ctx.ai_db.scalar("SELECT COUNT(DISTINCT path) FROM ai_sections", (), 0)
        sec_cnt = await ctx.ai_db.scalar("SELECT COUNT(*) FROM ai_sections", (), 0)
        tok_cnt = await ctx.ai_db.scalar("SELECT COALESCE(SUM(tokens), 0) FROM ai_sections", (), 0)

        warn = ""
        if sec_cnt == 0:
            warn = "⚠️ فایل Markdown در مسیر انتخاب‌شده پیدا نشد."

        new_state = {
            "sha": head_sha,
            "checked": now,
            "error": warn,
            "files": int(files_cnt or 0),
            "sections": int(sec_cnt or 0),
            "tokens": int(tok_cnt or 0),
        }
        await ctx.settings.set("ai_docs_state", new_state)
        return new_state
    except GitHubError as e:
        state["checked"] = now
        state["error"] = e.fa
        await ctx.settings.set("ai_docs_state", state)
        return state
    except Exception as e:
        log.exception("ai_docs sync failed")
        state["checked"] = now
        state["error"] = f"خطا در به‌روزرسانی داکیومنت: {type(e).__name__}"
        await ctx.settings.set("ai_docs_state", state)
        return state


async def scheduler_step(bot, ctx: AppContext, now: int) -> None:
    """Called by scheduler every tick; runs every 10m for GitHub repos or every 6h for websites."""
    if not ctx.settings.get("ai_on"):
        return
    cfg = ctx.settings.get("ai_docs") or {}
    repo = (cfg.get("repo") or "").strip()
    site = (cfg.get("site") or "").strip()
    if not repo and not site:
        return
    interval = SYNC_INTERVAL if repo else SITE_SYNC_INTERVAL
    key = id(ctx)
    if now - _LAST_SCHED_RUN.get(key, 0) < interval:
        return
    _LAST_SCHED_RUN[key] = now
    await sync_docs(ctx)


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


async def search_sections(ctx: AppContext, query: str, *, exclude: set[int] | None = None,
                          max_sections: int = TOP_SECTIONS, max_tokens: int = MAX_CONTEXT_TOKENS) -> list[dict[str, Any]]:
    """Rank indexed sections for `query` (FTS5 bm25 with keyword fallback), skipping ids in `exclude`."""
    exclude = exclude or set()
    words = _expand_query(query)
    if not words:
        return []
    if await ensure_fts(ctx.ai_db):
        try:
            fts_q = " OR ".join(f'"{w}"' for w in words)
            rows = await ctx.ai_db.fetchall(
                "SELECT s.id, s.path, s.anchor, s.title, s.body, s.url, s.tokens "
                "FROM ai_sections_fts f JOIN ai_sections s ON s.id = f.rowid "
                "WHERE ai_sections_fts MATCH ? ORDER BY bm25(ai_sections_fts, 4.0, 1.0) LIMIT ?",
                (fts_q, (max_sections + len(exclude)) * 3),
            )
            picked = [dict(r) for r in rows if r["id"] not in exclude]
            if picked:
                return _cap_sections(picked, max_sections, max_tokens)
        except Exception:
            log.debug("FTS search failed; using keyword scoring", exc_info=True)

    # Fallback: normalized bilingual keyword scoring across path, title, and body
    all_rows = await ctx.ai_db.fetchall("SELECT id, path, anchor, title, body, url, tokens FROM ai_sections ORDER BY path, id")
    scored: list[tuple[int, int, int, dict[str, Any]]] = []
    for idx, r in enumerate(all_rows):
        if r["id"] in exclude:
            continue
        np = norm(r["path"])
        nt = norm(r["title"])
        nb = norm(r["body"])
        score = sum(np.count(w) * 4 + nt.count(w) * 3 + min(nb.count(w), 5) for w in words)
        if score <= 0:
            continue
        doc_bonus = 1 if local_repo.is_doc_file(r["path"]) else 0
        scored.append((score, doc_bonus, -idx, dict(r)))
    scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    return _cap_sections([item[3] for item in scored], max_sections, max_tokens)


async def retrieve_sections(ctx: AppContext, query: str) -> tuple[list[dict[str, Any]], bool]:
    """Return (sections, is_whole_docs) to include in the prompt (token-budgeted for speed & low cost)."""
    total = int(await ctx.ai_db.scalar("SELECT COALESCE(SUM(tokens), 0) FROM ai_sections", (), 0) or 0)
    if total <= SMALL_DOCS_TOKENS:
        rows = await ctx.ai_db.fetchall("SELECT id, path, anchor, title, body, url, tokens FROM ai_sections ORDER BY path, id")
        return [dict(r) for r in rows], True
    secs = await search_sections(ctx, query)
    if not secs:
        # nothing matched: give the model the project overview (README / docs intro) instead of nothing
        rows = await ctx.ai_db.fetchall(
            "SELECT id, path, anchor, title, body, url, tokens FROM ai_sections "
            "WHERE lower(path) LIKE '%readme%' ORDER BY length(path), id LIMIT ?", (TOP_SECTIONS,))
        secs = _cap_sections([dict(r) for r in rows], 4, MAX_CONTEXT_TOKENS // 2)
    return secs, False


async def read_file_slice(ctx: AppContext, rel_path: str, start_line: int = 1, end_line: int = 100) -> str | None:
    """Read a requested file slice from the local clone (instant), falling back to indexed sections."""
    snippet = local_repo.read_local_slice(ctx.config, rel_path, start_line, end_line)
    if snippet:
        return snippet
    clean = (rel_path or "").strip().lstrip("/")
    rows = await ctx.ai_db.fetchall(
        "SELECT title, body FROM ai_sections WHERE path=? ORDER BY id LIMIT 4",
        (clean,),
    )
    if not rows:
        return None
    return "\n\n".join(r["body"] for r in rows)[:6000]


def format_sections(sections: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        f'<section id="{s["id"]}" path="{s.get("path", "")}" title="{s["title"]}">\n{s["body"]}\n</section>'
        for s in sections
    )
