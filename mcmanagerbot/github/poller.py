"""Polling GitHub and announcing what changed in the connected groups.

Each poll reads the lists the connections need (pull requests, issues, releases, branches, Actions runs, the
repository itself), compares them with what was seen last time and turns every difference into an event:

* the first look at a list only remembers it (nothing old is announced);
* an item the bot never saw counts as new only if it was created / merged / closed after the newest change of the
  previous poll (GitHub's own clock, so the server's clock doesn't matter);
* after a downtime the missed events are sent, at most MAX_BURST per connection and the rest in one summary.

Requests go one after another with ETag (an unchanged list costs no quota)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import LinkPreviewOptions

from ..core.htmlutil import Html, esc
from ..core.secret import Box, SecretError, load_key
from ..group.render import Btn, Content, deliver, length_problem
from ..ui import send
from .api import API, Client, GitHubError
from .events import (EVENTS, EXTRA_URL, Event, first_line, is_bot, md_plain, person, render_text, short_duration,
                     template_of, values_of)
from .store import conf_of, kinds_wanted, quiet_now, wants

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger("mcmanagerbot.github")

LOOP_SECONDS = 10                 # how often the loop looks for a repository that is due
IDLE_AFTER = 6 * 3600             # a repository without events for this long is polled less often
IDLE_FACTOR, IDLE_MAX = 3, 600
MAX_PAGES = 3                     # pages of 50 read when many items changed since the last poll
MAX_BURST = 8                     # messages per connection per poll; the rest become one summary
PUSH_SETTLE = 300                 # a branch that keeps moving is announced at the latest after this long
STAR_MARKS = (10, 25, 50, 100, 250, 500, 750, 1000, 1500, 2000, 2500, 3000, 4000, 5000, 7500, 10000)
ITEMS_KEEP = 180 * 86400          # remembered states of items not seen for this long are forgotten
MSGS_KEEP = 120 * 86400
FAIL = ("failure", "timed_out", "startup_failure")
RESULT_FA = {"failure": "ناموفق", "timed_out": "ناموفق (زمان تمام شد)", "startup_failure": "ناموفق (اجرا شروع نشد)"}
REASON_FA = {"completed": "حل شد ✅", "not_planned": "برنامه‌ای برایش نیست", "duplicate": "تکراری"}
_PR_MERGE = re.compile(r"^Merge pull request #\d+ from ")


def iso(ts: str | None) -> str:
    return ts or ""


def gh_time(ts: str | None) -> int:
    if not ts:
        return 0
    s = ts.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M:%S %z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            dt = datetime.strptime(s, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return 0


def reached_mark(stars: int) -> int:
    """The highest milestone at or below `stars` (0 below the first one)."""
    best = 0
    for m in STAR_MARKS:
        if m <= stars:
            best = m
    if stars >= 10000:
        best = stars // 10000 * 10000
    return best


class GitHubService:
    def __init__(self, ctx: "AppContext"):
        self.ctx = ctx
        self.client = Client()
        self._box: Box | None = None
        self.last_loop = 0
        self.running: set[int] = set()          # repositories being polled right now

    async def close(self) -> None:
        await self.client.close()

    # ---- the token -----------------------------------------------------------------------------------------------
    def box(self) -> Box:
        if self._box is None:
            cfg = self.ctx.config
            self._box = Box(load_key(getattr(cfg, "secret_key", None), cfg.db_path.parent / "secret.key"))
        return self._box

    def token(self) -> str:
        """The token in clear ("" when none is saved or it can't be read with this server's key)."""
        sealed = self.ctx.settings.get("gh_token") or ""
        if not sealed:
            return ""
        try:
            return self.box().open(sealed)
        except SecretError:
            return ""

    def token_unreadable(self) -> bool:
        return bool(self.ctx.settings.get("gh_token")) and not self.token()

    def sync_client(self) -> None:
        tok = self.token()
        if tok != self.client.token:
            self.client.token = tok
            self.client.forget_cache()

    async def save_token(self, token: str, info: dict) -> None:
        await self.ctx.settings.set("gh_token", self.box().seal(token))
        await self.ctx.settings.set("gh_token_info", info)
        await self.ctx.settings.set("gh_alerts", {})
        await self.ctx.settings.set("gh_paused", False)
        self.sync_client()

    async def drop_token(self) -> None:
        await self.ctx.settings.set("gh_token", "")
        await self.ctx.settings.set("gh_token_info", {})
        self.sync_client()

    @staticmethod
    def mask(token: str) -> str:
        return (token[:11] + "…" + token[-4:]) if len(token) > 18 else "…" + token[-4:]

    async def check_token(self, token: str) -> dict:
        """Who the token belongs to (raises GitHubError when GitHub refuses it)."""
        probe = Client(token=token, transport=self.client.transport)
        try:
            me = await probe.me()
        finally:
            await probe.close()
        self.client.quota = probe.quota
        return {"login": me.get("login", ""), "expires": probe.token_expires, "checked": int(time.time()),
                "masked": self.mask(token)}

    # ---- repositories --------------------------------------------------------------------------------------------
    async def add_repo(self, full_name: str, by: int | None) -> dict:
        """Look the repository up and remember it (the first poll only remembers what is there already)."""
        self.sync_client()
        if not self.client.token:
            raise GitHubError("auth", "no token")
        data = await self.client.repo(full_name)
        now = int(time.time())
        await self.ctx.db.execute(
            "INSERT INTO gh_repos(id, full_name, html_url, private, default_branch, stars, added_by, added_at) "
            "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET full_name=excluded.full_name, "
            "html_url=excluded.html_url, private=excluded.private, default_branch=excluded.default_branch, "
            "stars=excluded.stars, last_error=''",
            (data["id"], data["full_name"], data.get("html_url", ""), int(bool(data.get("private"))),
             data.get("default_branch") or "main", int(data.get("stargazers_count") or 0), by, now))
        return data

    async def remove_repo(self, rid: int) -> None:
        await self.ctx.db.execute("DELETE FROM gh_repos WHERE id=?", (rid,))

    # ---- the loop ------------------------------------------------------------------------------------------------
    def interval(self, repo_row, now: int) -> int:
        base = max(30, int(self.ctx.settings.get("gh_interval") or 60))
        try:
            if json.loads(repo_row["state"] or "{}").get("push:pending"):
                return base                         # a push is settling: announce promptly instead of waiting idle interval
        except (ValueError, TypeError):
            pass
        if repo_row["last_change"] and now - repo_row["last_change"] > IDLE_AFTER:
            return min(max(base, base * IDLE_FACTOR), max(base, IDLE_MAX))
        return base

    async def due(self, now: int) -> list:
        rows = await self.ctx.db.fetchall(
            "SELECT r.* FROM gh_repos r WHERE EXISTS (SELECT 1 FROM gh_subs s JOIN groups g ON g.chat_id=s.chat_id "
            "WHERE s.repo_id=r.id AND s.enabled=1 AND g.active=1) ORDER BY r.last_poll")
        return [r for r in rows if now - r["last_poll"] >= self.interval(r, now)]

    async def tick(self, bot: Bot, now: int | None = None) -> None:
        now = now or int(time.time())
        self.last_loop = now
        self.sync_client()
        await self.watch_token(bot, now)
        if not self.client.token or self.ctx.settings.get("gh_paused"):
            return
        for row in await self.due(now):
            if self.client.waiting(now) or self.ctx.settings.get("gh_paused"):
                break
            try:
                await self.poll(bot, row["id"])
            except Exception:                       # one broken repository must not hold up the others
                log.exception("github %s: poll failed", row["full_name"])
        await self.prune(now)

    async def run(self, bot: Bot) -> None:
        log.info("github poller started")
        while True:
            try:
                await self.tick(bot)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("github poll failed")
            await asyncio.sleep(LOOP_SECONDS)

    async def prune(self, now: int) -> None:
        if now - self.ctx.settings.get("gh_pruned", 0) < 86400:
            return
        await self.ctx.settings.set("gh_pruned", now)
        await self.ctx.db.execute("DELETE FROM gh_items WHERE ts<? AND kind IN ('pr','issue','release')",
                                  (now - ITEMS_KEEP,))
        await self.ctx.db.execute("DELETE FROM gh_msgs WHERE ts<?", (now - MSGS_KEEP,))

    # ---- telling the owner -----------------------------------------------------------------------------------------
    async def alert(self, bot: Bot, key: str, text: str) -> None:
        """Tell the owners once (until the cause is fixed and the alert is cleared)."""
        alerts = self.ctx.settings.get("gh_alerts") or {}
        if key in alerts:
            return
        alerts[key] = int(time.time())
        await self.ctx.settings.set("gh_alerts", alerts)
        for uid in await self.ctx.admin_ids("github_token"):
            await send(bot, uid, text, kind="notice", ttl=3 * 86400)

    async def clear_alert(self, key: str) -> None:
        alerts = self.ctx.settings.get("gh_alerts") or {}
        if key in alerts:
            alerts.pop(key)
            await self.ctx.settings.set("gh_alerts", alerts)

    async def watch_token(self, bot: Bot, now: int) -> None:
        if self.token_unreadable():
            await self.alert(bot, "unreadable", "🐙 <b>توکن گیت‌هاب خوانده نمی‌شود</b>\n"
                             "کلید رمز این سرور با کلیدی که توکن با آن ذخیره شده یکی نیست (مثلاً دیتابیس روی سرور دیگری "
                             "بازگردانی شده). از «⚙️ تنظیمات ← 🐙 گیت‌هاب ← 🔑 توکن» توکن را دوباره ثبت کنید.")
            return
        exp = (self.ctx.settings.get("gh_token_info") or {}).get("expires") or self.client.token_expires
        when = gh_time(exp) if exp else 0
        if when and 0 < when - now <= 7 * 86400:
            days = max(1, (when - now) // 86400)
            await self.alert(bot, f"expiring:{exp}", f"🐙 <b>توکن گیت‌هاب تا {days} روز دیگر منقضی می‌شود.</b>\n"
                             "در گیت‌هاب توکن تازه بسازید و از «⚙️ تنظیمات ← 🐙 گیت‌هاب ← 🔑 توکن» ثبتش کنید، "
                             "وگرنه اعلان‌های گروه‌ها قطع می‌شود.")

    async def on_error(self, bot: Bot, row, e: GitHubError) -> None:
        await self.ctx.db.execute("UPDATE gh_repos SET last_error=? WHERE id=?", (e.fa, row["id"]))
        if e.kind == "auth":
            await self.ctx.settings.set("gh_paused", True)
            await self.alert(bot, "auth", "🐙 <b>گیت‌هاب توکن را نپذیرفت</b> (نامعتبر، باطل‌شده یا منقضی).\n"
                             "اعلان‌های گیت‌هاب در گروه‌ها متوقف شد. از «⚙️ تنظیمات ← 🐙 گیت‌هاب ← 🔑 توکن» "
                             "توکن تازه ثبت کنید.")
        elif e.kind in ("not_found", "forbidden"):
            await self.alert(bot, f"repo:{row['id']}", f"🐙 <b>ریپوی {esc(row['full_name'])} در دسترس نیست</b>\n"
                             f"{e.fa}. اعلان‌های این ریپو تا برگشتن دسترسی ارسال نمی‌شود.")
        else:
            log.info("github %s: %s", row["full_name"], e)

    # ---- one poll ------------------------------------------------------------------------------------------------
    async def poll(self, bot: Bot, rid: int) -> int:
        """Poll one repository now; returns the number of events found."""
        if rid in self.running:
            return 0
        self.running.add(rid)
        try:
            return await self._poll(bot, rid)
        finally:
            self.running.discard(rid)

    async def subs_of(self, rid: int) -> list[tuple[Any, dict]]:
        rows = await self.ctx.db.fetchall(
            "SELECT s.* FROM gh_subs s JOIN groups g ON g.chat_id=s.chat_id WHERE s.repo_id=? AND s.enabled=1 "
            "AND g.active=1 ORDER BY s.id", (rid,))
        return [(r, conf_of(r)) for r in rows]

    async def _poll(self, bot: Bot, rid: int) -> int:
        row = await self.ctx.db.fetchone("SELECT * FROM gh_repos WHERE id=?", (rid,))
        if row is None:
            return 0
        self.sync_client()
        if not self.client.token:
            return 0
        now = int(time.time())
        subs = await self.subs_of(rid)
        kinds = kinds_wanted([c for _, c in subs])
        state = json.loads(row["state"] or "{}")
        for k in ("pr", "issue", "release", "ci", "push", "star"):      # a list nobody wants any more is forgotten,
            if k not in kinds and not (k == "pr" and "push" in kinds):  # so switching it on again starts fresh
                # (pull requests are still read for pushes: a push that only merges a PR is recognised by them)
                for key in [x for x in state if x.split(":")[0] == k]:
                    state.pop(key)
        events: list[Event] = []
        repo: dict | None = None
        finished = json.dumps(state)          # the state as of the last step that finished (and was remembered)
        try:
            meta, _ = await self.client.repo_by_id(rid)
            full = meta.get("full_name") or row["full_name"]
            await self.ctx.db.execute(
                "UPDATE gh_repos SET full_name=?, html_url=?, private=?, default_branch=?, stars=? WHERE id=?",
                (full, meta.get("html_url") or row["html_url"], int(bool(meta.get("private"))),
                 meta.get("default_branch") or row["default_branch"], int(meta.get("stargazers_count") or 0), rid))
            repo = {"id": rid, "full": full, "url": meta.get("html_url") or f"https://github.com/{full}",
                    "default_branch": meta.get("default_branch") or row["default_branch"]}
            if "star" in kinds:
                events += self.stars(repo, state, int(meta.get("stargazers_count") or 0))
                finished = json.dumps(state)
            if "pr" in kinds or "push" in kinds:
                events += await self.pulls(repo, state, emit="pr" in kinds)
                finished = json.dumps(state)
            if "issue" in kinds:
                events += await self.issues(repo, state)
                finished = json.dumps(state)
            if "release" in kinds:
                events += await self.releases(repo, state)
                finished = json.dumps(state)
            if "push" in kinds:
                branches = {b for _, c in subs if "push" in c["events"] for b in self._branch_patterns(c, repo)}
                events += await self.pushes(repo, state, branches, now)
                finished = json.dumps(state)
            if "ci" in kinds:
                events += await self.runs(repo, state)
                finished = json.dumps(state)
        except GitHubError as e:
            # a list read before the error may not have been processed: read it in full next time (not "304")
            self.client.forget_cache(f"{API}/repos/{repo['full'] if repo else row['full_name']}/")
            await self.ctx.db.execute("UPDATE gh_repos SET state=?, last_poll=? WHERE id=?",
                                      (json.dumps(state), now, rid))
            await self.on_error(bot, row, e)
            if events and repo is not None:             # what was found before the error is still announced
                await self.dispatch(bot, row, repo, subs, events)
            return len(events)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.client.forget_cache(f"{API}/repos/{repo['full'] if repo else row['full_name']}/")
            # (its turn is over: the next try comes after the normal interval, not on every loop)
            await self.ctx.db.execute("UPDATE gh_repos SET state=?, last_poll=?, last_error=? WHERE id=?",
                                      (finished, now, "خطای داخلی هنگام بررسی (جزئیات در لاگ سرور)", rid))
            if events and repo is not None:         # already remembered as seen: announced now or never
                await self.dispatch(bot, row, repo, subs, events)
            raise
        await self.ctx.db.execute("UPDATE gh_repos SET state=?, last_poll=?, last_error='' WHERE id=?",
                                  (json.dumps(state), now, rid))
        await self.clear_alert(f"repo:{rid}")
        if self.ctx.settings.get("gh_paused"):            # the token works again (e.g. "check now" after fixing it)
            await self.ctx.settings.set("gh_paused", False)
            await self.clear_alert("auth")
        if events:
            await self.ctx.db.execute("UPDATE gh_repos SET last_change=? WHERE id=?", (now, rid))
            await self.dispatch(bot, row, repo, subs, events)
        elif not row["last_change"]:
            await self.ctx.db.execute("UPDATE gh_repos SET last_change=? WHERE id=?", (now, rid))
        return len(events)

    @staticmethod
    def _branch_patterns(conf: dict, repo: dict) -> list[str]:
        return conf["branches"] or [repo["default_branch"]]

    # ---- item states -----------------------------------------------------------------------------------------------
    async def _states(self, rid: int, kind: str) -> dict[str, str]:
        rows = await self.ctx.db.fetchall("SELECT key, state FROM gh_items WHERE repo_id=? AND kind=?", (rid, kind))
        return {r["key"]: r["state"] for r in rows}

    async def _remember(self, rid: int, kind: str, changes: dict[str, str]) -> None:
        if not changes:
            return
        now = int(time.time())
        await self.ctx.db.batch([("INSERT INTO gh_items(repo_id, kind, key, state, ts) VALUES(?,?,?,?,?) "
                                  "ON CONFLICT(repo_id, kind, key) DO UPDATE SET state=excluded.state, ts=excluded.ts",
                                  (rid, kind, k, v, now)) for k, v in changes.items()])

    async def _list(self, fetch, cursor: str | None) -> tuple[list[dict], bool]:
        """Newest-updated first; more pages only while everything on a page changed since `cursor`.
        Returns (items, any_page_changed)."""
        items: list[dict] = []
        any_changed = False
        for page in range(1, MAX_PAGES + 1):
            body, changed = await fetch(page)
            any_changed |= changed
            body = body or []
            items += body
            if not changed and page == 1 and cursor:
                return items, False
            if not cursor or len(body) < 50 or iso(body[-1].get("updated_at")) <= cursor:
                break
        return items, any_changed

    # ---- pull requests ---------------------------------------------------------------------------------------------
    @staticmethod
    def pr_state(pr: dict) -> str:
        if pr.get("merged_at"):
            return "merged"
        if pr.get("state") == "closed":
            return "closed"
        return "draft" if pr.get("draft") else "open"

    async def pulls(self, repo: dict, state: dict, *, emit: bool) -> list[Event]:
        cursor = state.get("pr:cursor")
        items, changed = await self._list(lambda p: self.client.pulls(repo["full"], p), cursor)
        if not changed and cursor:
            return []
        known = await self._states(repo["id"], "pr")
        merge_shas = state.get("push:merged", [])
        changes, events = {}, []
        for pr in sorted(items, key=lambda x: iso(x.get("updated_at"))):
            key, now_state = str(pr["number"]), self.pr_state(pr)
            prev = known.get(key)
            if now_state == "draft" and prev in ("open", "redraft"):
                now_state = "redraft"               # was ready already (announced): ready again is not news
            if now_state == "merged" and pr.get("merge_commit_sha") and pr["merge_commit_sha"] not in merge_shas:
                merge_shas.append(pr["merge_commit_sha"])
            if prev == now_state:
                continue
            changes[key] = now_state
            if not cursor or not emit:
                continue
            kinds: list[str] = []
            if prev is None:
                if iso(pr.get("created_at")) > cursor:
                    kinds.append("pr_opened")
                if now_state == "merged" and iso(pr.get("merged_at")) > cursor:
                    kinds.append("pr_merged")
                elif now_state == "closed" and iso(pr.get("closed_at")) > cursor:
                    kinds.append("pr_closed")
            elif now_state == "merged":
                kinds.append("pr_merged")
            elif now_state == "closed":
                kinds.append("pr_closed")
            elif prev in ("closed", "merged"):
                kinds.append("pr_reopened")
            elif prev == "draft" and now_state == "open":
                kinds.append("pr_ready")
            for k in kinds:
                events.append(await self.pr_event(repo, pr, k))
        if items:
            newest = max(iso(x.get("updated_at")) for x in items)
            state["pr:cursor"] = max(cursor or "", newest)
        elif not cursor:
            state["pr:cursor"] = "1970-01-01T00:00:00Z"
        state["push:merged"] = merge_shas[-60:]
        await self._remember(repo["id"], "pr", changes)
        return events

    async def pr_event(self, repo: dict, pr: dict, key: str) -> Event:
        detail = pr
        if key != "pr_reopened":
            try:
                detail = await self.client.pull(repo["full"], pr["number"])
            except GitHubError as e:
                if e.kind in ("auth", "rate"):
                    raise
        closed_by = None
        if key == "pr_closed":
            try:
                closed_by = (await self.client.issue(repo["full"], pr["number"])).get("closed_by")
            except GitHubError as e:
                if e.kind in ("auth", "rate"):
                    raise
        author = (pr.get("user") or {})
        merged_by = detail.get("merged_by") or {}
        labels = tuple(l.get("name", "") for l in pr.get("labels") or [])
        values = {"number": pr["number"], "title": pr.get("title") or "", "author": person(self.ctx, author.get("login")),
                  "head": (pr.get("head") or {}).get("ref", ""), "base": (pr.get("base") or {}).get("ref", ""),
                  "labels": "، ".join(labels), "body": md_plain(pr.get("body"), 350),
                  "draft": "پیش‌نویس (Draft)" if pr.get("draft") else "",
                  "additions": detail.get("additions", ""), "deletions": detail.get("deletions", ""),
                  "files": detail.get("changed_files", ""), "commits": detail.get("commits", ""),
                  "merged_by": person(self.ctx, merged_by.get("login")),
                  "closed_by": person(self.ctx, (closed_by or {}).get("login"))}
        if key == "pr_ready":
            values["draft"] = ""
        when = {"pr_merged": pr.get("merged_at"), "pr_closed": pr.get("closed_at")}.get(key) or pr.get("updated_at")
        people = (author.get("login", ""), merged_by.get("login", "")) if key == "pr_merged" else (author.get("login", ""),)
        return Event(key, repo["id"], repo["full"], repo["url"], pr.get("html_url", ""), values,
                     item=f"pr:{pr['number']}", when=iso(when), branch=values["base"], labels=labels,
                     people=tuple(p for p in people if p), bot=is_bot(author), draft=bool(pr.get("draft")),
                     links={"files_url": f"{pr.get('html_url', '')}/files"})

    # ---- issues ----------------------------------------------------------------------------------------------------
    async def issues(self, repo: dict, state: dict) -> list[Event]:
        cursor = state.get("issue:cursor")
        items, changed = await self._list(lambda p: self.client.issues(repo["full"], p), cursor)
        if not changed and cursor:
            return []
        known = await self._states(repo["id"], "issue")
        changes, events = {}, []
        for it in sorted(items, key=lambda x: iso(x.get("updated_at"))):
            if "pull_request" in it:             # the issues list also has the pull requests
                continue
            key, now_state = str(it["number"]), it.get("state", "open")
            prev = known.get(key)
            if prev == now_state:
                continue
            changes[key] = now_state
            if not cursor:
                continue
            kind = None
            if prev is None:
                if iso(it.get("created_at")) > cursor:
                    kind = "issue_opened"
                elif now_state == "closed" and iso(it.get("closed_at")) > cursor:
                    kind = "issue_closed"
            elif now_state == "closed":
                kind = "issue_closed"
            elif prev == "closed":
                kind = "issue_reopened"
            if kind == "issue_opened" and now_state == "closed":
                events.append(await self.issue_event(repo, it, "issue_opened"))
                kind = "issue_closed"
            if kind:
                events.append(await self.issue_event(repo, it, kind))
        if items:
            state["issue:cursor"] = max(cursor or "", max(iso(x.get("updated_at")) for x in items))
        elif not cursor:
            state["issue:cursor"] = "1970-01-01T00:00:00Z"
        await self._remember(repo["id"], "issue", changes)
        return events

    async def issue_event(self, repo: dict, it: dict, key: str) -> Event:
        closed_by = it.get("closed_by")
        if key == "issue_closed" and closed_by is None:
            try:
                closed_by = (await self.client.issue(repo["full"], it["number"])).get("closed_by")
            except GitHubError as e:
                if e.kind in ("auth", "rate"):
                    raise
        author = it.get("user") or {}
        labels = tuple(l.get("name", "") for l in it.get("labels") or [])
        values = {"number": it["number"], "title": it.get("title") or "", "author": person(self.ctx, author.get("login")),
                  "labels": "، ".join(labels), "body": md_plain(it.get("body"), 350),
                  "closed_by": person(self.ctx, (closed_by or {}).get("login")),
                  "reason": REASON_FA.get(it.get("state_reason") or "completed", "")}
        when = it.get("closed_at") if key == "issue_closed" else (it.get("created_at") if key == "issue_opened"
                                                                    else it.get("updated_at"))
        return Event(key, repo["id"], repo["full"], repo["url"], it.get("html_url", ""), values,
                     item=f"issue:{it['number']}", when=iso(when), labels=labels,
                     people=tuple(p for p in (author.get("login"),) if p), bot=is_bot(author))

    # ---- releases --------------------------------------------------------------------------------------------------
    @staticmethod
    def release_state(r: dict) -> str:
        """What is remembered of a release: when it was published, its tag and whether it is a pre-release."""
        return f"{iso(r.get('published_at'))}|{r.get('tag_name') or ''}|{1 if r.get('prerelease') else 0}"

    async def releases(self, repo: dict, state: dict) -> list[Event]:
        """New releases, and a known one that was published again (a rolling "dev" / "nightly" release whose tag
        moved) or promoted from pre-release to a stable release."""
        cursor = state.get("release:cursor")
        body, changed = await self.client.releases(repo["full"])
        if not changed and cursor:
            return []
        known = await self._states(repo["id"], "release")
        changes, events = {}, []
        published = [r for r in body or [] if not r.get("draft") and r.get("published_at")]
        for r in sorted(published, key=lambda x: iso(x.get("published_at"))):
            key, now_state = str(r["id"]), self.release_state(r)
            prev = known.get(key)
            if prev == now_state:
                continue
            changes[key] = now_state
            if not cursor:
                continue
            promoted = False
            if prev is None:
                if iso(r.get("published_at")) <= cursor:
                    continue
            else:
                if prev.count("|") != 2:                  # remembered by an older version: only updated,
                    if iso(r.get("published_at")) <= cursor:  # unless it was published again since then
                        continue
                    events.append(self.release_event(repo, r))
                    continue
                p_pub, p_tag, p_pre = prev.split("|")
                if p_pub != iso(r.get("published_at")) or p_tag != (r.get("tag_name") or ""):
                    pass                                  # published again / its tag moved: announced again
                elif p_pre == "1" and not r.get("prerelease"):
                    promoted = True
                else:
                    continue                              # e.g. a stable release marked pre-release: not news
            events.append(self.release_event(repo, r, promoted=promoted))
        if published:
            state["release:cursor"] = max(cursor or "", max(iso(r.get("published_at")) for r in published))
        elif not cursor:
            state["release:cursor"] = "1970-01-01T00:00:00Z"
        await self._remember(repo["id"], "release", changes)
        return events

    async def recent_releases(self, full: str, limit: int = 5) -> list[dict]:
        """The newest published releases (for sending one by hand)."""
        self.sync_client()
        body, _ = await self.client.releases(full, cache=False)
        published = [r for r in body or [] if not r.get("draft") and r.get("published_at")]
        return sorted(published, key=lambda r: iso(r.get("published_at")), reverse=True)[:limit]

    def release_event(self, repo: dict, r: dict, *, promoted: bool = False) -> Event:
        author = r.get("author") or {}
        bot = is_bot(author)
        links = []
        for a in (r.get("assets") or [])[:6]:
            if a.get("name") and a.get("browser_download_url"):
                size = int(a.get("size") or 0)
                mb = f" ({size / 1048576:.1f}MB)" if size >= 1048576 else ""
                links.append(f'<a href="{esc(a["browser_download_url"])}">{esc(a["name"])}</a>{mb}')
        more = len(r.get("assets") or []) - len(links)
        assets = " · ".join(links) + (f" · … و {more} فایل دیگر" if more > 0 else "")
        values = {"name": r.get("name") or r.get("tag_name") or "", "tag": r.get("tag_name") or "",
                  "author": "" if bot else person(self.ctx, author.get("login")),
                  "notes": md_plain(r.get("body"), 700), "assets": Html(assets),
                  "prerelease": "پیش‌انتشار (Pre-release)" if r.get("prerelease") else "",
                  "promoted": "از پیش‌انتشار به نسخه‌ی پایدار ارتقا یافت" if promoted else ""}
        return Event("release", repo["id"], repo["full"], repo["url"], r.get("html_url", ""), values,
                     when=iso(r.get("published_at")), people=(author.get("login", ""),), bot=bot,
                     prerelease=bool(r.get("prerelease")))

    # ---- pushes ----------------------------------------------------------------------------------------------------
    async def pushes(self, repo: dict, state: dict, patterns: set[str], now: int) -> list[Event]:
        import fnmatch
        complete = True                         # `heads` has every branch (a missing one was deleted)
        gone: set[str] = set()
        if any(ch in p for p in patterns for ch in "*?["):
            all_branches: list[dict] = []
            complete = True
            for page in range(1, 6):
                body, _ = await self.client.branches(repo["full"], page=page)
                page_items = body or []
                all_branches += page_items
                if len(page_items) < 100:
                    break
            else:
                complete = False
            heads = {b["name"]: (b.get("commit") or {}).get("sha", "") for b in all_branches}
        else:                                   # exact names: each is read on its own (any number of branches)
            heads, gone = {}, set()
            for name in sorted(patterns):
                try:
                    b, _ = await self.client.branch(repo["full"], name)
                    heads[name] = (b.get("commit") or {}).get("sha", "")
                except GitHubError as e:
                    if e.kind != "not_found":
                        raise
                    gone.add(name)
            complete = False
        watched = {n: sha for n, sha in heads.items() if any(fnmatch.fnmatchcase(n, p) for p in patterns)}
        known = await self._states(repo["id"], "branch")
        first = "push:seen" not in state
        pending: dict = state.get("push:pending", {})
        events: list[Event] = []
        changes: dict[str, str] = {}
        for name, sha in watched.items():
            old = known.get(name)
            if old is None or first:
                changes[name] = sha                 # a branch seen for the first time: just remembered
                continue
            if sha == old:
                pending.pop(name, None)
                continue
            p = pending.get(name)
            if p is None:
                pending[name] = {"head": sha, "at": now}
                continue
            if p["head"] != sha and now - p["at"] < PUSH_SETTLE:
                p["head"] = sha                     # still moving: wait one more poll
                continue
            ev = await self.push_event(repo, name, old, sha, state.get("push:merged", []))
            pending.pop(name, None)
            changes[name] = sha
            if ev is not None:
                events.append(ev)
        if complete:
            gone = {n for n in known if n not in heads}
        for name in [n for n in known if n in gone]:                           # deleted branches
            await self.ctx.db.execute("DELETE FROM gh_items WHERE repo_id=? AND kind='branch' AND key=?",
                                      (repo["id"], name))
            pending.pop(name, None)
        state["push:pending"] = {k: v for k, v in pending.items() if k in watched}
        state["push:seen"] = 1
        await self._remember(repo["id"], "branch", changes)
        return events

    async def push_event(self, repo: dict, branch: str, old: str, new: str, merge_shas: list[str]) -> Event | None:
        forced = False
        try:
            cmp = await self.client.compare(repo["full"], old, new)
            commits = cmp.get("commits") or []
            total = int(cmp.get("total_commits") or len(commits))
            forced = cmp.get("status") in ("diverged", "behind")
            url = cmp.get("html_url") or f"{repo['url']}/compare/{old[:12]}...{new[:12]}"
        except GitHubError as e:
            if e.kind != "not_found":
                raise
            commits = [await self.client.commit(repo["full"], new)]        # the old head is gone: history rewritten
            total, forced, url = 1, True, f"{repo['url']}/commit/{new}"
        if not commits:
            return None
        msgs = [first_line((c.get("commit") or {}).get("message"), 200) for c in commits]
        from_pr = commits[-1].get("sha") in merge_shas or bool(_PR_MERGE.search(msgs[-1]))
        shown = [c for c in commits if len(c.get("parents") or []) < 2] or commits
        lines = []
        for c in shown[-8:][::-1]:
            sha = c.get("sha", "")
            login = (c.get("author") or {}).get("login")
            who = person(self.ctx, login) if login else esc(((c.get("commit") or {}).get("author") or {}).get("name", ""))
            msg = esc(first_line((c.get("commit") or {}).get("message"), 90))
            lines.append(f'• <a href="{esc(c.get("html_url") or "")}"><code>{sha[:7]}</code></a> {msg}'
                         + (f" — {who}" if who else ""))
        if len(shown) > 8 or total > len(commits):
            lines.append(f"<i>… و {max(total, len(shown)) - min(8, len(shown))} کامیت دیگر</i>")
        last = commits[-1]
        author = last.get("author") or {}
        everyone = {(c.get("author") or {}).get("login", "") for c in commits} - {""}
        bots = all(is_bot(c.get("author")) for c in commits if c.get("author")) and any(c.get("author") for c in commits)
        values = {"branch": branch, "count": total, "commit_list": Html("\n".join(lines)),
                  "author": person(self.ctx, author.get("login")) if author.get("login") else "",
                  "forced": "Force push: تاریخچه‌ی برانچ بازنویسی شد" if forced else ""}
        return Event("push", repo["id"], repo["full"], repo["url"], url, values,
                     when=iso(((last.get("commit") or {}).get("committer") or {}).get("date")), branch=branch,
                     people=tuple(sorted(everyone)), bot=bots, from_pr=from_pr)

    # ---- Actions runs ----------------------------------------------------------------------------------------------
    async def runs(self, repo: dict, state: dict) -> list[Event]:
        seen: dict | None = state.get("ci:seen")           # run id -> attempt, of the runs in the last list
        body, changed = await self.client.runs(repo["full"])
        runs = sorted((body or {}).get("workflow_runs") or [],
                      key=lambda r: (r.get("updated_at") or "", r.get("id", 0)))
        if not changed and seen is not None:
            return []
        known = await self._states(repo["id"], "wf")
        changes, events = {}, []
        floor = min((int(k) for k in seen), default=0) if seen else 0
        for r in runs:
            attempt = int(r.get("run_attempt") or 1)
            if seen is not None and (seen.get(str(r["id"]), 0) >= attempt or r["id"] < floor):
                continue                            # already handled (or older than anything in the last list)
            conclusion = r.get("conclusion")
            if conclusion not in FAIL and conclusion != "success":
                continue                            # cancelled / skipped / neutral don't change anything
            key = f"{r.get('workflow_id')}|{r.get('head_branch')}"
            prev = changes.get(key, known.get(key))
            changes[key] = "fail" if conclusion in FAIL else "ok"
            if seen is None:
                continue
            kind = "ci_failed" if conclusion in FAIL else ("ci_fixed" if prev == "fail" else None)
            if kind is None:
                continue
            actor = r.get("triggering_actor") or r.get("actor") or {}
            head = r.get("head_commit") or {}
            took = gh_time(r.get("updated_at")) - gh_time(r.get("run_started_at") or r.get("created_at"))
            values = {"workflow": r.get("name") or "workflow", "branch": r.get("head_branch") or "",
                      "commit": first_line(head.get("message"), 100), "sha": (r.get("head_sha") or "")[:7],
                      "actor": person(self.ctx, actor.get("login")), "duration": short_duration(took) if took > 0 else "",
                      "result": RESULT_FA.get(conclusion, "ناموفق")}
            events.append(Event(kind, repo["id"], repo["full"], repo["url"], r.get("html_url", ""), values,
                                when=iso(r.get("updated_at")), branch=r.get("head_branch"),
                                people=(actor.get("login", ""),), bot=is_bot(actor)))
        state["ci:seen"] = {str(r["id"]): int(r.get("run_attempt") or 1) for r in runs} or (seen or {})
        await self._remember(repo["id"], "wf", changes)
        return events

    # ---- stars -----------------------------------------------------------------------------------------------------
    def stars(self, repo: dict, state: dict, stars: int) -> list[Event]:
        mark = state.get("star:mark")
        reached = reached_mark(stars)
        state["star:mark"] = max(mark or 0, reached)
        if mark is None or reached <= mark:
            return []
        return [Event("star", repo["id"], repo["full"], repo["url"], repo["url"], {"stars": stars},
                      when=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))]

    # ---- sending ---------------------------------------------------------------------------------------------------
    async def dispatch(self, bot: Bot, row, repo: dict, subs: list[tuple[Any, dict]], events: list[Event]) -> None:
        events = sorted(events, key=lambda e: e.when)
        hour = datetime.now(self.ctx.tz).hour
        for srow, conf in subs:
            mine = [(ev, lvl) for ev in events if (lvl := wants(conf, ev, repo["default_branch"]))]
            if not mine:
                continue
            extra = 0
            if len(mine) > MAX_BURST:                     # keep the releases and the newest events; the rest
                extra = len(mine) - (MAX_BURST - 1)       # (the oldest) become one summary
                order = sorted(range(len(mine)), key=lambda i: (mine[i][0].key == "release", i), reverse=True)
                keep = set(order[:MAX_BURST - 1])
                mine = [x for i, x in enumerate(mine) if i in keep]
            try:
                for ev, lvl in mine:
                    await self.send_event(bot, srow, conf, ev, silent=lvl == "silent" or quiet_now(conf, hour))
                if extra:
                    await self.send_more(bot, srow, conf, repo, extra, silent=True)
            except Exception:                        # one broken connection must not hold up the others
                log.exception("github %s: sending to %s failed", repo["full"], srow["chat_id"])

    def content(self, conf: dict, ev: Event) -> Content:
        key = "pr_opened" if ev.key == "pr_ready" else ev.key
        values = values_of(ev)
        text = render_text(template_of(self.ctx, key, conf), values)
        if length_problem(text):                    # too long for Telegram: without the long parts (this group only)
            text = render_text(template_of(self.ctx, key, conf), {**values, "body": "", "notes": "", "commit_list": "",
                                                                          "assets": ""})
        buttons: list[Btn] = []
        if conf["buttons"]:
            for i, bkey in enumerate(EVENTS[key].buttons):
                url = ev.links.get(EXTRA_URL[bkey]) if bkey in EXTRA_URL else ev.url
                if url:
                    buttons.append(Btn(text=self.ctx.buttons.label(bkey), kind="url", value=url,
                                       style=self.ctx.buttons.style(bkey), emoji=self.ctx.buttons.emoji(bkey),
                                       join=i > 0))
        title, body = "", text
        if conf["rich"]:
            title, _, body = text.partition("\n")
            body = body.strip("\n")
        return Content(html=body, buttons=buttons, rich=bool(conf["rich"]), title=title,
                       popup_prefix=f"gh:p:{ev.repo_id}")

    async def send_event(self, bot: Bot, srow, conf: dict, ev: Event, *, silent: bool = False,
                         test: bool = False) -> tuple[bool, str]:
        """Send one event to a connection's group. Returns (sent, Telegram's answer when it was not)."""
        c = self.content(conf, ev)
        if test:
            c.html = "🧪 <i>پیام آزمایشی (۱۰ دقیقه بعد پاک می‌شود)</i>\n\n" + c.html
        chat, thread = srow["chat_id"], srow["thread_id"]
        first = None
        if ev.item and not test:
            first = await self.ctx.db.fetchone("SELECT message_id FROM gh_msgs WHERE sub_id=? AND item=?",
                                               (srow["id"], ev.item))
        reply_to = first["message_id"] if first and conf["mode"] in ("reply", "edit") else None
        replace_first = False
        if first and conf["mode"] == "edit" and not c.rich:
            if await self._edit(bot, chat, first["message_id"], c):
                await self._sent(srow["id"], ok=True)
                await self.clear_alert(f"send:{srow['id']}")
                return True, ""
            replace_first = True                    # the first message is gone (or can't be edited): use the new one
        errors: list[str] = []
        sent = await deliver(bot, self.ctx, chat, c, reply_to=reply_to,
                             thread_id=thread, errors=errors, silent=silent)
        if sent is None:
            await self._sent(srow["id"], ok=False, error=errors[0] if errors else "ارسال نشد")
            if not test:
                await self.alert(bot, f"send:{srow['id']}",
                                 f"🐙 <b>اعلان گیت‌هاب در گروه فرستاده نشد</b> ({esc(ev.repo)})\n"
                                 f"پاسخ تلگرام: <code>{esc(errors[0] if errors else '—')}</code>\n"
                                 + ("بعد از رفع مشکل، نسخه‌ی جا مانده را از صفحه‌ی اتصال ← «🚀 ارسال Release» بفرستید."
                                    if ev.key == "release" else "دسترسی ربات در گروه و تاپیک را بررسی کنید."))
            return False, errors[0] if errors else ""
        message_id = getattr(sent, "message_id", None)
        if test:
            if message_id:
                await self.ctx.cleaner.track(chat, message_id, "notice", 600)
            return True, ""
        await self._sent(srow["id"], ok=True)
        await self.clear_alert(f"send:{srow['id']}")
        if ev.item and (first is None or replace_first) and message_id:   # later events reply to / edit this one
            await self.ctx.db.execute(
                "INSERT INTO gh_msgs(sub_id, item, chat_id, message_id, ts) VALUES(?,?,?,?,?) "
                "ON CONFLICT(sub_id, item) DO UPDATE SET message_id=excluded.message_id, ts=excluded.ts",
                (srow["id"], ev.item, chat, message_id, int(time.time())))
        if ev.key == "release" and conf["pin_release"] and message_id:
            try:
                await bot.pin_chat_message(chat, message_id, disable_notification=True)
            except TelegramAPIError as e:
                await self.ctx.db.execute("UPDATE gh_subs SET last_error=? WHERE id=?",
                                          (f"سنجاق نشد: {getattr(e, 'message', e)}"[:300], srow["id"]))
        return True, ""

    async def _edit(self, bot: Bot, chat: int, message_id: int, c: Content) -> bool:
        from ..group.render import simple_markup
        markup = simple_markup(c.buttons, c.popup_prefix)
        try:
            await bot.edit_message_text(c.html, chat_id=chat, message_id=message_id, reply_markup=markup,
                                        link_preview_options=LinkPreviewOptions(is_disabled=True))
            return True
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return True
            log.info("edit in %s failed (%s): sending a reply instead", chat, e)
            return False
        except TelegramAPIError:
            return False

    async def send_more(self, bot: Bot, srow, conf: dict, repo: dict, count: int, *, silent: bool) -> None:
        text = render_text(self.ctx.texts.raw("gh_more"), {"repo": repo["full"], "repo_url": repo["url"],
                                                            "count": count})
        buttons = [Btn(text=self.ctx.buttons.label("gh_btn_repo"), kind="url", value=repo["url"],
                       style=self.ctx.buttons.style("gh_btn_repo"), emoji=self.ctx.buttons.emoji("gh_btn_repo"))] \
            if conf["buttons"] else []
        await deliver(bot, self.ctx, srow["chat_id"], Content(html=text, buttons=buttons), thread_id=srow["thread_id"],
                      silent=silent)

    async def _sent(self, sid: int, *, ok: bool, error: str = "") -> None:
        if ok:
            await self.ctx.db.execute("UPDATE gh_subs SET last_sent=?, sent_count=sent_count+1, last_error='' "
                                      "WHERE id=?", (int(time.time()), sid))
        else:
            await self.ctx.db.execute("UPDATE gh_subs SET last_error=? WHERE id=?", (error[:300], sid))

