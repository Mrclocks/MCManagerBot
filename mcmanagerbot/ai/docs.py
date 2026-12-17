"""GitHub Markdown documentation indexing and section retrieval."""
from __future__ import annotations

import base64
import logging
import re
import time
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlparse

from ..core.textnorm import norm
from ..github.api import GitHubError

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger("mcmanagerbot.ai.docs")

MAX_FILES = 300
MAX_BYTES = 2 * 1024 * 1024          # 2 MB total
WHOLE_DOCS_TOKENS = 60000
TOP_SECTIONS = 8
MAX_SECTION_TOKENS = 1500
SYNC_INTERVAL = 600                  # 10 minutes

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_SLUG_STRIP_RE = re.compile(r"[^\w\s\u0600-\u06FF\u200c-]", re.UNICODE)

_LAST_SCHED_RUN: dict[int, float] = {}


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
    """Create the FTS5 virtual table if SQLite was compiled with FTS5. Safe to call repeatedly."""
    try:
        has = await db.scalar("SELECT sqlite_compileoption_used('ENABLE_FTS5')", (), 0)
        if not has:
            return False
        await db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS ai_sections_fts USING fts5(title, body)")
        return True
    except Exception:
        return False


async def _rebuild_fts(db) -> None:
    if not await ensure_fts(db):
        return
    rows = await db.fetchall("SELECT id, title, body FROM ai_sections")
    stmts: list[tuple[str, tuple[Any, ...]]] = [("DELETE FROM ai_sections_fts", ())]
    for r in rows:
        stmts.append(("INSERT INTO ai_sections_fts(rowid, title, body) VALUES(?,?,?)",
                      (r["id"], norm(r["title"]), norm(r["body"]))))
    await db.batch(stmts)


async def clear_docs(ctx: AppContext) -> None:
    """Reset docs config/state to defaults and delete all indexed sections (and FTS rows)."""
    await ctx.db.execute("DELETE FROM ai_sections")
    if await ensure_fts(ctx.db):
        await ctx.db.execute("DELETE FROM ai_sections_fts")
    await ctx.settings.set("ai_docs", {"repo": "", "branch": "", "path": "docs", "url": ""})
    await ctx.settings.set("ai_docs_state", {"sha": "", "checked": 0, "error": "", "files": 0, "sections": 0, "tokens": 0})


def _match_prefix(path: str, prefix: str) -> bool:
    p = (prefix or "").strip().strip("/")
    if not p:
        return True
    return path == p or path.startswith(p + "/")


async def sync_docs(ctx: AppContext, *, force: bool = False) -> dict[str, Any]:
    """Fetch changed Markdown files from GitHub and update `ai_sections` + `ai_docs_state`."""
    cfg = ctx.settings.get("ai_docs") or {}
    state = ctx.settings.get("ai_docs_state") or {"sha": "", "checked": 0, "error": "", "files": 0, "sections": 0, "tokens": 0}
    repo = (cfg.get("repo") or "").strip()
    if not repo:
        return state
    branch = (cfg.get("branch") or "").strip()
    docs_path = (cfg.get("path") or "").strip().strip("/")
    url_tpl = (cfg.get("url") or "").strip()
    now = int(time.time())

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

        if not force and head_sha == state.get("sha"):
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

        selected: list[dict] = []
        total_bytes = 0
        truncated = False
        for item in md_files:
            sz = int(item.get("size") or 0)
            if len(selected) >= MAX_FILES or (total_bytes + sz > MAX_BYTES and selected):
                truncated = True
                break
            selected.append(item)
            total_bytes += sz

        existing_rows = await ctx.db.fetchall("SELECT DISTINCT path, blob_sha FROM ai_sections")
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
            urows = await ctx.db.fetchall(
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
            await ctx.db.batch(stmts)
        if stmts or force:
            await _rebuild_fts(ctx.db)

        files_cnt = await ctx.db.scalar("SELECT COUNT(DISTINCT path) FROM ai_sections", (), 0)
        sec_cnt = await ctx.db.scalar("SELECT COUNT(*) FROM ai_sections", (), 0)
        tok_cnt = await ctx.db.scalar("SELECT COALESCE(SUM(tokens), 0) FROM ai_sections", (), 0)

        warn = ""
        if truncated:
            warn = "⚠️ بخشی از فایل‌های داکیومنت به‌دلیل محدودیت (حداکثر ۳۰۰ فایل / ۲ مگابایت) ایندکس نشد."
        elif sec_cnt == 0:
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
    """Called by scheduler every tick; runs at most once every 10 minutes when AI is on and a repo is set."""
    if not ctx.settings.get("ai_on"):
        return
    cfg = ctx.settings.get("ai_docs") or {}
    if not (cfg.get("repo") or "").strip():
        return
    key = id(ctx)
    if now - _LAST_SCHED_RUN.get(key, 0) < SYNC_INTERVAL:
        return
    _LAST_SCHED_RUN[key] = now
    await sync_docs(ctx)


async def retrieve_sections(ctx: AppContext, query: str) -> tuple[list[dict[str, Any]], bool]:
    """Return (sections, is_whole_docs) to include in the prompt."""
    total = int(await ctx.db.scalar("SELECT COALESCE(SUM(tokens), 0) FROM ai_sections", (), 0) or 0)
    if total <= WHOLE_DOCS_TOKENS:
        rows = await ctx.db.fetchall("SELECT id, path, anchor, title, body, url, tokens FROM ai_sections ORDER BY path, id")
        return [dict(r) for r in rows], True

    words = [w for w in norm(query).split() if len(w) >= 2]
    if words and await ensure_fts(ctx.db):
        try:
            fts_q = " OR ".join(f'"{w}"' for w in words[:12])
            rows = await ctx.db.fetchall(
                "SELECT s.id, s.path, s.anchor, s.title, s.body, s.url, s.tokens "
                "FROM ai_sections_fts f JOIN ai_sections s ON s.id = f.rowid "
                "WHERE ai_sections_fts MATCH ? ORDER BY bm25(ai_sections_fts) LIMIT ?",
                (fts_q, TOP_SECTIONS),
            )
            if rows:
                return [dict(r) for r in rows], False
        except Exception:
            pass

    # Fallback: normalized keyword scoring in Python
    all_rows = await ctx.db.fetchall("SELECT id, path, anchor, title, body, url, tokens FROM ai_sections ORDER BY path, id")
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, r in enumerate(all_rows):
        nt = norm(r["title"])
        nb = norm(r["body"])
        score = sum(nt.count(w) * 3 + nb.count(w) for w in words) if words else 0
        scored.append((score, -idx, dict(r)))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [item[2] for item in scored[:TOP_SECTIONS]], False


def format_sections(sections: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        f'<section id="{s["id"]}" title="{s["title"]}">\n{s["body"]}\n</section>'
        for s in sections
    )
