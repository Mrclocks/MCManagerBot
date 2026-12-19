"""Repositories, connections (a repository → a group) and their settings."""
from __future__ import annotations

import copy
import fnmatch
import json
import time
from typing import TYPE_CHECKING, Any

from .events import DEFAULT_EVENTS, EVENTS, Event

if TYPE_CHECKING:
    from ..context import AppContext

MODES = ("reply", "edit", "new")
MODE_FA = {"reply": "ریپلای روی پیام اول", "edit": "ویرایش همان پیام", "new": "پیام جدید"}

# every setting of a connection and its default
SUB_DEFAULTS: dict[str, Any] = {
    "events": dict(DEFAULT_EVENTS),   # event -> "on" | "silent" (missing = off)
    "mode": "reply",                  # later events of a PR / issue: reply to its first message | edit it | new message
    "rich": False,                    # send as a rich message
    "buttons": True,                  # link buttons under the message
    "pin_release": False,             # pin a new release
    "quiet": None,                    # [from_hour, to_hour]: messages in these hours are silent
    "branches": [],                   # push / CI: these branches (empty = the default branch); PRs: their base branch
    "labels": [],                     # PR / issue: "bug" = only with this label, "!wip" = never with this label
    "ignore_bots": True,              # leave out what bots do (dependabot, renovate...)
    "ignore_people": [],              # GitHub logins left out
    "skip_drafts": True,              # a draft PR is announced when it becomes ready for review
    "prerelease": True,               # releases: True = all · False = stable only · "only" = pre-releases only
    "skip_pr_push": True,             # leave out pushes that only merge a pull request (the PR is announced already)
    "tpl": {},                        # event -> this connection's own text
}


def conf_of(row) -> dict[str, Any]:
    raw = json.loads(row["conf"] or "{}") if row is not None else {}
    conf = copy.deepcopy(SUB_DEFAULTS)
    conf.update({k: v for k, v in raw.items() if k in SUB_DEFAULTS})
    conf["events"] = {k: v for k, v in (conf.get("events") or {}).items() if k in EVENTS and v in ("on", "silent")}
    return conf


async def save_conf(ctx: "AppContext", sid: int, conf: dict[str, Any]) -> None:
    clean = {k: v for k, v in conf.items() if k in SUB_DEFAULTS}
    await ctx.db.execute("UPDATE gh_subs SET conf=? WHERE id=?", (json.dumps(clean, ensure_ascii=False), sid))


async def sub(ctx: "AppContext", sid: int):
    return await ctx.db.fetchone("SELECT * FROM gh_subs WHERE id=?", (sid,))


async def repo(ctx: "AppContext", rid: int):
    return await ctx.db.fetchone("SELECT * FROM gh_repos WHERE id=?", (rid,))


async def create_sub(ctx: "AppContext", repo_id: int, chat_id: int, by: int | None) -> int:
    existing = await ctx.db.scalar("SELECT id FROM gh_subs WHERE repo_id=? AND chat_id=? ORDER BY id LIMIT 1",
                                   (repo_id, chat_id))
    if existing:
        return existing
    sid = await ctx.db.execute(
        "INSERT INTO gh_subs(repo_id, chat_id, conf, enabled, created_by, created_at) VALUES(?,?,?,1,?,?)",
        (repo_id, chat_id, json.dumps({"events": dict(DEFAULT_EVENTS)}), by, int(time.time())))
    return sid


def kinds_wanted(confs: list[dict]) -> set[str]:
    """What has to be polled for these connections (pr / issue / release / push / ci / star)."""
    return {EVENTS[e].kind for c in confs for e in c["events"]}


# ---- does this connection want this event? ----------------------------------------------------------------------
def _match(patterns: list[str], name: str | None) -> bool:
    return bool(name) and any(fnmatch.fnmatchcase(name, p) for p in patterns)


def watched_branch(conf: dict, branch: str | None, default_branch: str) -> bool:
    patterns = conf["branches"]
    return _match(patterns, branch) if patterns else branch == default_branch


def wants(conf: dict, ev: Event, default_branch: str) -> str | None:
    """"on" / "silent" when this connection announces the event, else None."""
    key = "pr_opened" if ev.key == "pr_ready" else ev.key
    level = conf["events"].get(key)
    if level is None:
        return None
    kind = EVENTS[key].kind
    if ev.key == "pr_ready" and not conf["skip_drafts"]:
        return None                       # the draft was announced when it was opened
    if key == "pr_opened" and ev.draft and conf["skip_drafts"]:
        return None
    if kind in ("push", "ci") and not watched_branch(conf, ev.branch, default_branch):
        return None
    if kind == "pr" and conf["branches"] and not _match(conf["branches"], ev.branch):
        return None
    if kind in ("pr", "issue") and conf["labels"]:
        have = {x.lower() for x in ev.labels}
        need = [x.lower() for x in conf["labels"] if not x.startswith("!")]
        never = [x[1:].lower() for x in conf["labels"] if x.startswith("!")]
        if never and have & set(never):
            return None
        if need and not have & set(need):
            return None
    if conf["ignore_bots"] and ev.bot and kind not in ("release", "star"):
        return None                       # a release published by CI (github-actions) is still a release
    ignored = {p.lower() for p in conf["ignore_people"]}
    if ignored and any(p.lower() in ignored for p in ev.people if p):
        return None
    if key == "release" and ev.prerelease and conf["prerelease"] is False:
        return None
    if key == "release" and not ev.prerelease and conf["prerelease"] == "only":
        return None
    if key == "push" and ev.from_pr and conf["skip_pr_push"]:
        return None
    return level


def quiet_now(conf: dict, hour: int) -> bool:
    q = conf.get("quiet")
    if not q or len(q) != 2:
        return False
    a, b = int(q[0]) % 24, int(q[1]) % 24
    if a == b:
        return False
    return a <= hour < b if a < b else (hour >= a or hour < b)
