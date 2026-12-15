"""A small GitHub REST client for polling: conditional requests (ETag; an unchanged answer is 304 and costs nothing
from the hourly quota), the rate limit followed from the response headers, requests one after another (never a burst),
and every problem turned into one exception type the poller understands."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from urllib.parse import quote

log = logging.getLogger("mcmanagerbot.github")

API = "https://api.github.com"
USER_AGENT = "MCManagerBot (Telegram group notifications)"
TIMEOUT = 20
ETAG_CACHE = 500                     # remembered answers (one per polled URL)


class GitHubError(Exception):
    """kind: auth (token invalid / expired) · forbidden (no access) · not_found · rate (quota used up) ·
    network · server · bad (anything else)."""

    def __init__(self, kind: str, message: str = "", status: int = 0, retry_at: int = 0):
        super().__init__(message or kind)
        self.kind, self.status, self.retry_at = kind, status, retry_at

    @property
    def fa(self) -> str:
        return {
            "auth": "توکن نامعتبر یا منقضی است",
            "forbidden": "توکن به این ریپو دسترسی ندارد",
            "not_found": "ریپو پیدا نشد یا توکن به آن دسترسی ندارد",
            "rate": "سهمیه‌ی API گیت‌هاب موقتاً تمام شده",
            "network": "اتصال به گیت‌هاب برقرار نشد",
            "server": "گیت‌هاب موقتاً جواب نداد",
        }.get(self.kind, "خطای گیت‌هاب") + (f" ({self.status})" if self.status else "")


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: Any


# (method, url, headers) -> Response. The default sends real requests (aiohttp); tests put a fake one in its place.
Transport = Callable[[str, str, dict[str, str]], Awaitable[Response]]


async def aiohttp_transport(method: str, url: str, headers: dict[str, str]) -> Response:
    import aiohttp
    try:
        # trust_env: a server that reaches the internet through HTTPS_PROXY (set in the configuration) uses it here too
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT), trust_env=True) as session:
            async with session.request(method, url, headers=headers, allow_redirects=True) as resp:
                raw = await resp.read()
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = None
                return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, body)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
        raise GitHubError("network", type(e).__name__) from e


@dataclass
class Quota:
    limit: int = 0
    remaining: int = -1               # -1: not known yet
    reset: int = 0
    paused_until: int = 0             # a secondary limit / Retry-After asked us to wait


@dataclass
class Client:
    token: str = ""
    transport: Transport = aiohttp_transport
    quota: Quota = field(default_factory=Quota)
    token_expires: str = ""          # "2026-12-31 00:00:00 UTC" from the response header (fine-grained / expiring)
    _etags: dict[str, tuple[str, Any]] = field(default_factory=dict)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _session: Any = field(default=None, init=False, repr=False)

    def forget_cache(self, prefix: str | None = None) -> None:
        """Forget remembered answers (all, or those whose URL starts with `prefix`): the next read gets a full answer
        instead of "304 unchanged", so a list whose processing failed midway is processed again."""
        if prefix is None:
            self._etags.clear()
            return
        for url in [u for u in self._etags if u.startswith(prefix)]:
            self._etags.pop(url, None)

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _send(self, method: str, url: str, headers: dict[str, str]) -> Response:
        if self.transport is not aiohttp_transport:
            return await self.transport(method, url, headers)
        import aiohttp
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT), trust_env=True)
        try:
            async with self._session.request(method, url, headers=headers, allow_redirects=True) as resp:
                raw = await resp.read()
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = None
                return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, body)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            raise GitHubError("network", type(e).__name__) from e

    def waiting(self, now: int | None = None) -> int:
        """Seconds to wait before the next request (0 = go)."""
        now = now or int(time.time())
        until = self.quota.paused_until
        if self.quota.remaining == 0 and self.quota.reset > now:
            until = max(until, self.quota.reset)
        return max(0, until - now)

    async def get(self, path: str, *, cache: bool = True) -> tuple[Any, bool]:
        """(json body, changed). With `cache`, an unchanged answer is (the remembered body, False)."""
        url = path if path.startswith("http") else API + path
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": USER_AGENT}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        cached = self._etags.get(url) if cache else None
        if cached:
            headers["If-None-Match"] = cached[0]
        wait = self.waiting()
        if wait:
            raise GitHubError("rate", retry_at=int(time.time()) + wait)
        async with self._lock:                     # one request at a time (GitHub asks clients not to burst)
            resp = await self._send("GET", url, headers)
        self._note(resp)
        if resp.status == 304 and cached:
            return cached[1], False
        if 200 <= resp.status < 300:
            etag = resp.headers.get("etag")
            if cache and etag:
                if len(self._etags) >= ETAG_CACHE:
                    self._etags.pop(next(iter(self._etags)))
                self._etags[url] = (etag, resp.body)
            return resp.body, True
        raise self._error(resp)

    def _note(self, resp: Response) -> None:
        h = resp.headers
        try:
            if "x-ratelimit-remaining" in h:
                self.quota.remaining = int(h["x-ratelimit-remaining"])
                self.quota.limit = int(h.get("x-ratelimit-limit", self.quota.limit) or 0)
                self.quota.reset = int(h.get("x-ratelimit-reset", 0) or 0)
            if "retry-after" in h:
                self.quota.paused_until = int(time.time()) + min(3600, int(h["retry-after"]))
        except ValueError:
            pass
        if h.get("github-authentication-token-expiration"):
            self.token_expires = h["github-authentication-token-expiration"]

    def _error(self, resp: Response) -> GitHubError:
        msg = ""
        if isinstance(resp.body, dict):
            msg = str(resp.body.get("message") or "")[:200]
        s = resp.status
        if s == 401:
            return GitHubError("auth", msg, s)
        if s in (403, 429) and (self.quota.remaining == 0 or "rate limit" in msg.lower() or "retry-after" in resp.headers):
            if not self.quota.paused_until and self.quota.remaining != 0:
                self.quota.paused_until = int(time.time()) + 60      # a secondary limit without Retry-After
            return GitHubError("rate", msg, s, retry_at=max(self.quota.paused_until, self.quota.reset))
        if s == 403:
            return GitHubError("forbidden", msg, s)
        if s in (404, 410):
            return GitHubError("not_found", msg, s)
        if s >= 500:
            return GitHubError("server", msg, s)
        return GitHubError("bad", msg, s)

    # ---- endpoints --------------------------------------------------------------------------------------------
    async def me(self) -> dict:
        return (await self.get("/user", cache=False))[0]

    async def repo(self, full_name: str) -> dict:
        return (await self.get(f"/repos/{quote(full_name, safe='/')}", cache=False))[0]

    async def repo_by_id(self, repo_id: int) -> tuple[dict, bool]:
        return await self.get(f"/repositories/{int(repo_id)}")

    async def pulls(self, full: str, page: int = 1) -> tuple[list, bool]:
        return await self.get(f"/repos/{full}/pulls?state=all&sort=updated&direction=desc&per_page=50&page={page}")

    async def pull(self, full: str, number: int) -> dict:
        return (await self.get(f"/repos/{full}/pulls/{int(number)}", cache=False))[0]

    async def issues(self, full: str, page: int = 1) -> tuple[list, bool]:
        return await self.get(f"/repos/{full}/issues?state=all&sort=updated&direction=desc&per_page=50&page={page}")

    async def issue(self, full: str, number: int) -> dict:
        return (await self.get(f"/repos/{full}/issues/{int(number)}", cache=False))[0]

    async def releases(self, full: str) -> tuple[list, bool]:
        return await self.get(f"/repos/{full}/releases?per_page=20")

    async def branch(self, full: str, name: str) -> tuple[dict, bool]:
        return await self.get(f"/repos/{full}/branches/{quote(name, safe='')}")

    async def branches(self, full: str, page: int = 1) -> tuple[list, bool]:
        q = f"per_page=100&page={page}" if page > 1 else "per_page=100"
        return await self.get(f"/repos/{full}/branches?{q}")

    async def compare(self, full: str, base: str, head: str) -> dict:
        return (await self.get(f"/repos/{full}/compare/{quote(base, safe='')}...{quote(head, safe='')}",
                               cache=False))[0]

    async def commit(self, full: str, sha: str) -> dict:
        return (await self.get(f"/repos/{full}/commits/{quote(sha, safe='')}", cache=False))[0]

    async def runs(self, full: str) -> tuple[dict, bool]:
        return await self.get(f"/repos/{full}/actions/runs?status=completed&per_page=30")
