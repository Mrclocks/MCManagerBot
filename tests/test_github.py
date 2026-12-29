"""GitHub notifications: the token is stored encrypted, repositories are polled against a fake GitHub API, what
changed is announced in the connected group with the connection's events / filters / texts / mode, and every panel
screen has a handler, a working back button and the colour rule."""
from __future__ import annotations

import hashlib
import json
import re
import stat
import time
from urllib.parse import parse_qs, urlparse

import pytest

from conftest import OWNER, USER
from helpers import back_of, buttons, calls, callbacks, crawl, flat, keyboards
from mcmanagerbot.core.secret import Box, SecretError, load_key
from mcmanagerbot.github.api import Client, GitHubError, Response
from mcmanagerbot.github.events import EVENTS, md_plain, render_text
from mcmanagerbot.github.poller import reached_mark
from mcmanagerbot.github.store import conf_of, quiet_now, save_conf
from mcmanagerbot.group.common import bind, groups
from mcmanagerbot.handlers.admin.github_ui import parse_repo, parse_topic

GROUP = -100555
ADMIN = 3003
TOKEN = "github_pat_" + "A" * 40
RID = 4242
FULL = "acme/app"


def t(minute: int) -> str:
    return f"2026-12-05T10:{minute:02d}:00Z"


class FakeGitHub:
    """Enough of the GitHub REST API for the poller, with ETag / 304 like the real one."""

    def __init__(self):
        self.token = TOKEN
        self.repo = {"id": RID, "full_name": FULL, "html_url": f"https://github.com/{FULL}", "private": False,
                     "default_branch": "main", "stargazers_count": 3}
        self.pulls: list[dict] = []
        self.details: dict[int, dict] = {}
        self.issues: list[dict] = []
        self.closed_by: dict[int, dict] = {}
        self.releases: list[dict] = []
        self.branches: dict[str, str] = {"main": "s0"}
        self.compares: dict[tuple[str, str], dict] = {}
        self.commits: dict[str, dict] = {}
        self.runs: list[dict] = []
        self.requests: list[str] = []
        self.fail: int | None = None

    def body(self, path: str, query: dict):
        base = f"/repos/{FULL}"
        if path == "/user":
            return {"login": "octocat"}
        if path in (base, f"/repositories/{RID}"):
            return self.repo
        if path == f"{base}/pulls":
            items = sorted(self.pulls, key=lambda p: p["updated_at"], reverse=True)
            page = int(query.get("page", ["1"])[0])
            return items[(page - 1) * 50:page * 50]
        if m := re.fullmatch(rf"{base}/pulls/(\d+)", path):
            pr = next(p for p in self.pulls if p["number"] == int(m[1]))
            return {**pr, **self.details.get(pr["number"], {"additions": 10, "deletions": 2, "changed_files": 3,
                                                             "commits": 1})}
        if path == f"{base}/issues":
            return sorted(self.issues, key=lambda p: p["updated_at"], reverse=True)
        if m := re.fullmatch(rf"{base}/issues/(\d+)", path):
            return {"number": int(m[1]), "closed_by": self.closed_by.get(int(m[1]))}
        if path == f"{base}/releases":
            return sorted(self.releases, key=lambda r: r["published_at"] or "", reverse=True)
        if path == f"{base}/branches":
            return [{"name": n, "commit": {"sha": s}} for n, s in self.branches.items()]
        if m := re.fullmatch(rf"{base}/branches/(.+)", path):
            sha = self.branches.get(m[1])
            return {"name": m[1], "commit": {"sha": sha}} if sha else None
        if m := re.fullmatch(rf"{base}/compare/(.+)\.\.\.(.+)", path):
            return self.compares.get((m[1], m[2]))
        if m := re.fullmatch(rf"{base}/commits/(.+)", path):
            return self.commits.get(m[1])
        if path == f"{base}/actions/runs":
            return {"workflow_runs": sorted(self.runs, key=lambda r: r["id"], reverse=True)}
        return None

    async def __call__(self, method: str, url: str, headers: dict) -> Response:
        u = urlparse(url)
        self.requests.append(u.path)
        h = {"x-ratelimit-remaining": "4990", "x-ratelimit-limit": "5000", "x-ratelimit-reset": str(int(time.time()) + 3600)}
        if headers.get("Authorization") != f"Bearer {self.token}":
            return Response(401, h, {"message": "Bad credentials"})
        if self.fail:
            return Response(self.fail, h, {"message": "nope"})
        body = self.body(u.path, parse_qs(u.query))
        if body is None:
            return Response(404, h, {"message": "Not Found"})
        etag = '"' + hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest() + '"'
        if headers.get("If-None-Match") == etag:
            return Response(304, h, None)
        return Response(200, {**h, "etag": etag}, body)


def pr(number, state="open", *, created=1, updated=None, merged=None, closed=None, draft=False, labels=(),
       login="alice", base="main", user_type="User"):
    return {"number": number, "title": f"PR {number}", "state": state, "draft": draft,
            "created_at": t(created), "updated_at": t(updated or created), "merged_at": merged and t(merged),
            "closed_at": closed and t(closed), "merge_commit_sha": f"m{number}" if merged else None,
            "html_url": f"https://github.com/{FULL}/pull/{number}", "body": "<!-- template -->Adds **dark** mode",
            "user": {"login": login, "type": user_type}, "labels": [{"name": n} for n in labels],
            "head": {"ref": f"feat-{number}"}, "base": {"ref": base}}


@pytest.fixture
def fake(h):
    fake = FakeGitHub()
    h.ctx.github.client.transport = fake
    return fake


async def ready(h, fake, *, events=None, **conf):
    """A token, the repository, the group and a connection between them; returns the connection's id."""
    bind(h.ctx)
    await groups(h.ctx).register(GROUP, "Dev Group", OWNER)
    await h.ctx.github.save_token(TOKEN, {"login": "octocat", "masked": "x"})
    await h.ctx.github.add_repo(FULL, OWNER)
    from mcmanagerbot.github.store import create_sub, sub
    sid = await create_sub(h.ctx, RID, GROUP, OWNER)
    c = conf_of(await sub(h.ctx, sid))
    if events is not None:
        c["events"] = events
    c.update(conf)
    await save_conf(h.ctx, sid, c)
    return sid


async def poll(h):
    h.session.calls.clear()
    return await h.ctx.github.poll(h.bot, RID)


def group_msgs(h):
    return [d for n, d in h.session.calls if n in ("SendMessage", "EditMessageText") and d.get("chat_id") == GROUP]


# ---- the token -------------------------------------------------------------------------------------------------------
def test_secret_box_round_trip_and_tamper(tmp_path):
    key_file = tmp_path / "secret.key"
    box = Box(load_key(None, key_file))
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    sealed = box.seal(TOKEN)
    assert TOKEN not in sealed and box.open(sealed) == TOKEN
    assert Box(load_key(None, key_file)).open(sealed) == TOKEN           # the same key file next time
    with pytest.raises(SecretError):
        Box(load_key("another secret", key_file)).open(sealed)
    broken = sealed[:-6] + ("A" if sealed[-6] != "A" else "B") + sealed[-5:]
    with pytest.raises(SecretError):
        box.open(broken)
    assert box.seal(TOKEN) != sealed                                     # a fresh nonce every time


async def test_owner_saves_the_token_it_is_encrypted_and_the_message_is_deleted(h, fake):
    await h.press("adm:ght:set", uid=OWNER)
    await h.say(TOKEN, uid=OWNER)
    stored = await h.ctx.db.scalar("SELECT value FROM settings WHERE key='gh_token'")
    assert stored and TOKEN not in stored and TOKEN[-8:] not in stored
    assert h.ctx.github.token() == TOKEN
    assert any(n in ("DeleteMessage", "DeleteMessages") for n, _ in h.session.calls)
    text = h.screen()[0]
    assert "octocat" in text and TOKEN not in text
    backup = (await h.ctx.db.fetchall("SELECT * FROM settings"))
    assert TOKEN not in str([tuple(r) for r in backup])                 # a DB backup does not carry the token


async def test_a_refused_token_is_not_saved(h, fake):
    fake.token = "something-else"
    await h.press("adm:ght:set", uid=OWNER)
    await h.say(TOKEN, uid=OWNER)
    assert not h.ctx.settings.get("gh_token")
    assert any("نامعتبر" in d.get("text", "") for n, d in h.session.calls if n == "SendMessage")


async def test_only_the_owner_manages_the_token(h, fake):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'admin', 0)", (ADMIN,))
    await h.press("adm:gh", uid=ADMIN)
    assert "adm:ght" not in callbacks(h) and "adm:ghr" in callbacks(h)
    since = len(h.session.calls)
    await h.press("adm:ght:set", uid=ADMIN)
    assert not [d for n, d in h.session.calls[since:] if "توکن گیت‌هاب را بفرستید" in d.get("text", "")]
    await h.press("adm:gh", uid=OWNER)
    assert "adm:ght" in callbacks(h)


# ---- polling --------------------------------------------------------------------------------------------------------------
async def test_first_poll_only_remembers_then_a_new_pr_is_announced_with_its_link(h, fake):
    fake.pulls = [pr(1, created=1), pr(2, "closed", created=2, merged=3)]
    await ready(h, fake)
    await poll(h)
    assert group_msgs(h) == []                                          # nothing old is announced
    fake.pulls.append(pr(3, created=10))
    await poll(h)
    [m] = group_msgs(h)
    assert "PR 3" in m["text"] and "Pull Request جدید" in m["text"] and "dark" in m["text"]
    assert "template" not in m["text"]                                   # the markdown comment is dropped
    assert "➕ 10" in m["text"]                                         # details of the PR (additions...)
    urls = [b.get("url") for b in flat(m["reply_markup"]["inline_keyboard"])]
    assert f"https://github.com/{FULL}/pull/3" in urls and f"https://github.com/{FULL}/pull/3/files" in urls
    await poll(h)
    assert group_msgs(h) == []                                          # unchanged: nothing again


async def test_merge_replies_to_the_first_message_edit_mode_edits_it(h, fake):
    fake.pulls = []
    sid = await ready(h, fake)
    await poll(h)
    fake.pulls = [pr(5, created=10)]
    await poll(h)
    first = group_msgs(h)[0]
    first_id = await h.ctx.db.scalar("SELECT message_id FROM gh_msgs WHERE sub_id=? AND item='pr:5'", (sid,))
    assert first_id
    fake.pulls = [pr(5, "closed", created=10, updated=12, merged=12)]
    await poll(h)
    [m] = group_msgs(h)
    assert "مرج شد" in m["text"] and m["reply_parameters"]["message_id"] == first_id
    assert first["text"] != m["text"]

    c = conf_of(await h.ctx.db.fetchone("SELECT * FROM gh_subs WHERE id=?", (sid,)))
    c["mode"] = "edit"
    c["events"]["pr_reopened"] = "on"
    await save_conf(h.ctx, sid, c)
    fake.pulls = [pr(5, "open", created=10, updated=14)]
    await poll(h)
    edits = [d for n, d in h.session.calls if n == "EditMessageText" and d.get("chat_id") == GROUP]
    assert edits and edits[0]["message_id"] == first_id and "دوباره باز شد" in edits[0]["text"]


async def test_an_old_pr_that_changes_is_not_new_but_its_merge_is_announced(h, fake):
    fake.pulls = [pr(i, created=1) for i in range(1, 3)]
    await ready(h, fake)
    await poll(h)
    # an old PR the bot never saw (it was beyond the first page) is commented on, then merged
    fake.pulls.append(pr(9, created=0, updated=20))
    await poll(h)
    assert group_msgs(h) == []
    fake.pulls[-1] = pr(9, "closed", created=0, updated=25, merged=25)
    await poll(h)
    assert [m for m in group_msgs(h) if "مرج شد" in m["text"]]


async def test_drafts_bots_labels_and_branches_filter(h, fake):
    fake.pulls = []
    sid = await ready(h, fake, labels=["bug", "!wip"])
    await poll(h)
    fake.pulls = [pr(1, created=10, draft=True, labels=["bug"]),
                  pr(2, created=11, labels=["bug"], login="dependabot[bot]", user_type="Bot"),
                  pr(3, created=12, labels=["bug", "wip"]),
                  pr(4, created=13, labels=["docs"]),
                  pr(5, created=14, labels=["Bug"])]
    await poll(h)
    texts = [m["text"] for m in group_msgs(h)]
    assert len(texts) == 1 and "PR 5" in texts[0]
    fake.pulls[0] = pr(1, created=10, updated=20, labels=["bug"])               # the draft is ready for review
    await poll(h)
    [m] = group_msgs(h)
    assert "PR 1" in m["text"] and "پیش‌نویس" not in m["text"]
    c = conf_of(await h.ctx.db.fetchone("SELECT * FROM gh_subs WHERE id=?", (sid,)))
    c.update(labels=[], branches=["release/*"])
    await save_conf(h.ctx, sid, c)
    fake.pulls += [pr(6, created=30, base="main"), pr(7, created=31, base="release/1.0")]
    await poll(h)
    assert [("PR 7" in m["text"]) for m in group_msgs(h)] == [True]


async def test_issues_opened_and_closed_with_reason(h, fake):
    sid = await ready(h, fake, events={"issue_opened": "on", "issue_closed": "silent"})
    await poll(h)
    fake.issues = [{"number": 8, "title": "Crash", "state": "open", "created_at": t(10), "updated_at": t(10),
                    "html_url": "https://github.com/acme/app/issues/8", "user": {"login": "bob"}, "labels": [],
                    "body": "it crashes"},
                   {"number": 9, "title": "a PR", "pull_request": {}, "state": "open", "created_at": t(10),
                    "updated_at": t(10), "user": {"login": "bob"}}]
    await poll(h)
    [m] = group_msgs(h)
    assert "Crash" in m["text"] and "it crashes" in m["text"] and not m.get("disable_notification")
    fake.issues[0] = {**fake.issues[0], "state": "closed", "state_reason": "not_planned", "closed_at": t(15),
                      "updated_at": t(15)}
    fake.closed_by[8] = {"login": "carol"}
    await poll(h)
    [m] = group_msgs(h)
    assert "برنامه‌ای برایش نیست" in m["text"] and "carol" in m["text"] and m["disable_notification"] is True
    assert await h.ctx.db.scalar("SELECT sent_count FROM gh_subs WHERE id=?", (sid,)) == 2


async def test_release_prerelease_filter_and_pin(h, fake):
    await ready(h, fake, events={"release": "on"}, prerelease=False, pin_release=True)
    await poll(h)
    rel = {"id": 1, "name": "v1.0", "tag_name": "v1.0", "draft": False, "prerelease": False, "published_at": t(10),
           "html_url": "https://github.com/acme/app/releases/tag/v1.0", "author": {"login": "alice"},
           "body": "## Changes\n- [x] dark mode\n- fixes"}
    fake.releases = [{**rel, "id": 2, "name": "v1.1-rc", "tag_name": "v1.1-rc", "prerelease": True,
                      "published_at": t(9)}, rel]
    await poll(h)
    [m] = group_msgs(h)
    assert "v1.0" in m["text"] and "☑️ dark mode" in m["text"] and "##" not in m["text"]
    assert calls(h, "PinChatMessage")
    await poll(h)
    assert group_msgs(h) == []


async def test_pushes_are_grouped_and_pr_merges_are_left_out(h, fake):
    await ready(h, fake, events={"push": "on", "pr_merged": "on"})
    fake.branches = {"main": "s0", "dev": "d0"}
    await poll(h)
    commit = lambda sha, msg, parents=1: {"sha": sha, "html_url": f"https://github.com/acme/app/commit/{sha}",
                                          "commit": {"message": msg, "committer": {"date": t(20)}},
                                          "author": {"login": "alice"}, "parents": [{}] * parents}
    fake.branches = {"main": "s1", "dev": "d1"}                          # dev is not watched (default: main only)
    await poll(h)
    assert group_msgs(h) == []                                           # main moved: wait for it to settle
    fake.branches["main"] = "s2"
    fake.compares[("s0", "s2")] = {"status": "ahead", "total_commits": 2, "html_url": "https://github.com/c",
                                   "commits": [commit("s1", "Fix login"), commit("s2", "Docs")]}
    await poll(h)
    assert group_msgs(h) == []                                           # still moving
    await poll(h)
    [m] = group_msgs(h)
    assert "2 کامیت جدید" in m["text"] and "Fix login" in m["text"] and "Docs" in m["text"]
    assert "Force" not in m["text"]

    fake.pulls = [pr(7, "closed", created=30, updated=31, merged=31)]
    fake.branches["main"] = "m7"
    fake.compares[("s2", "m7")] = {"status": "ahead", "total_commits": 1, "commits": [commit("m7", "Add x (#7)")]}
    await poll(h)
    await poll(h)
    texts = [m["text"] for m in group_msgs(h)]
    assert not [x for x in texts if "کامیت جدید" in x]                   # the PR merge is not announced twice


async def test_a_force_push_says_so(h, fake):
    await ready(h, fake, events={"push": "on"})
    await poll(h)
    fake.branches["main"] = "x9"
    fake.commits["x9"] = {"sha": "x9", "html_url": "u", "commit": {"message": "Rewrite", "committer": {"date": t(5)}},
                          "author": {"login": "alice"}, "parents": [{}]}
    await poll(h)
    await poll(h)
    [m] = group_msgs(h)
    assert "Force push" in m["text"] and "Rewrite" in m["text"]


async def test_ci_failure_and_recovery(h, fake):
    await ready(h, fake, events={"ci_failed": "on", "ci_fixed": "on"})
    run = lambda i, c, branch="main": {"id": i, "workflow_id": 1, "name": "Tests", "head_branch": branch,
                                        "conclusion": c, "html_url": f"https://github.com/acme/app/actions/runs/{i}",
                                        "head_sha": "abcdef123", "head_commit": {"message": "Fix\n\nlong"},
                                        "actor": {"login": "alice"}, "run_started_at": t(1), "updated_at": t(4)}
    fake.runs = [run(1, "success")]
    await poll(h)
    fake.runs += [run(2, "failure"), run(3, "failure", "feature")]
    await poll(h)
    [m] = group_msgs(h)
    assert "CI ناموفق" in m["text"] and "Tests" in m["text"] and "3 دقیقه" in m["text"]
    fake.runs += [run(4, "cancelled"), run(5, "success")]
    await poll(h)
    [m] = group_msgs(h)
    assert "دوباره سبز" in m["text"]
    fake.runs += [run(6, "success")]
    await poll(h)
    assert group_msgs(h) == []


async def test_star_milestones(h, fake):
    await ready(h, fake, events={"star": "on"})
    fake.repo["stargazers_count"] = 12
    await poll(h)
    assert group_msgs(h) == []
    fake.repo["stargazers_count"] = 24
    await poll(h)
    assert group_msgs(h) == []
    fake.repo["stargazers_count"] = 26
    await poll(h)
    [m] = group_msgs(h)
    assert "26" in m["text"]
    assert reached_mark(26) == 25 and reached_mark(23456) == 20000


async def test_many_events_at_once_end_in_one_summary(h, fake):
    await ready(h, fake)
    await poll(h)
    fake.pulls = [pr(i, created=10 + i) for i in range(1, 13)]
    await poll(h)
    msgs = group_msgs(h)
    assert len(msgs) == 8 and "و <b>5</b> رویداد دیگر" in msgs[-1]["text"]
    assert "PR 12" in msgs[-2]["text"] and not any("PR 1<" in m["text"] or "PR 5<" in m["text"] for m in msgs)


async def test_topic_quiet_hours_rich_and_own_text(h, fake):
    sid = await ready(h, fake)
    await h.ctx.db.execute("UPDATE gh_subs SET thread_id=77 WHERE id=?", (sid,))
    c = conf_of(await h.ctx.db.fetchone("SELECT * FROM gh_subs WHERE id=?", (sid,)))
    c["tpl"]["pr_opened"] = '<tg-emoji emoji-id="5368324170671202286">🔥</tg-emoji> {title}\n🏷 {labels}\nby {author}'
    hour = __import__("datetime").datetime.now(h.ctx.tz).hour
    c["quiet"] = [hour, (hour + 1) % 24]
    await save_conf(h.ctx, sid, c)
    await poll(h)
    fake.pulls = [pr(1, created=10)]
    await poll(h)
    [m] = group_msgs(h)
    assert m["message_thread_id"] == 77 and m["disable_notification"] is True
    assert "tg-emoji" in m["text"] and "🏷" not in m["text"] and "PR 1" in m["text"]
    assert quiet_now({"quiet": [23, 8]}, 2) and not quiet_now({"quiet": [23, 8]}, 12)


async def test_a_refused_token_pauses_polling_and_tells_the_owner_once(h, fake):
    await ready(h, fake)
    await poll(h)
    fake.token = "rotated"
    await poll(h)
    assert h.ctx.settings.get("gh_paused") is True
    alerts = [d for n, d in h.session.calls if n == "SendMessage" and d["chat_id"] == OWNER]
    assert len(alerts) == 1 and "نپذیرفت" in alerts[0]["text"]
    h.session.calls.clear()
    await h.ctx.github.tick(h.bot, int(time.time()) + 3600)
    assert not [n for n, _ in h.session.calls if n == "SendMessage"] and len(fake.requests) > 0
    fake.token = TOKEN
    await h.ctx.github.save_token(TOKEN, {"login": "octocat"})
    assert h.ctx.settings.get("gh_paused") is False


async def test_lost_repository_is_reported_and_nothing_breaks(h, fake):
    await ready(h, fake)
    await poll(h)
    fake.fail = 404
    await poll(h)
    row = await h.ctx.db.fetchone("SELECT last_error FROM gh_repos WHERE id=?", (RID,))
    assert "پیدا نشد" in row["last_error"]
    assert [d for n, d in h.session.calls if n == "SendMessage" and d["chat_id"] == OWNER]
    fake.fail = None
    await poll(h)
    assert not (await h.ctx.db.fetchone("SELECT last_error FROM gh_repos WHERE id=?", (RID,)))["last_error"]


async def test_a_group_that_is_removed_takes_its_connections_with_it(h, fake):
    sid = await ready(h, fake)
    await groups(h.ctx).forget(GROUP)
    assert await h.ctx.db.scalar("SELECT 1 FROM gh_subs WHERE id=?", (sid,)) is None


async def test_conditional_requests_cost_nothing_and_quota_is_followed(fake):
    client = Client(token=TOKEN, transport=fake)
    body, changed = await client.pulls(FULL)
    assert changed
    body2, changed = await client.pulls(FULL)
    assert not changed and body2 == body
    assert client.quota.remaining == 4990
    client.quota.remaining, client.quota.reset = 0, int(time.time()) + 100
    with pytest.raises(GitHubError) as e:
        await client.pulls(FULL)
    assert e.value.kind == "rate"


# ---- text helpers ---------------------------------------------------------------------------------------------------------
def test_lines_without_a_value_are_left_out():
    out = render_text("A {x}\n🏷 {labels}\n\n<blockquote>{body}</blockquote>\nEnd", {"x": "1", "labels": "", "body": ""})
    assert out.replace("\u200f", "") == "A 1\n\nEnd"
    assert render_text("{title}", {"title": "<b>x</b> & y"}).replace("\u200f", "") == "&lt;b&gt;x&lt;/b&gt; &amp; y"


def test_markdown_becomes_short_plain_text():
    assert md_plain("<!-- t -->## Title\n![img](u) [link](http://x) **bold**", 100) == "Title\n link bold"
    assert md_plain("x" * 50, 10).endswith("…")


def test_parsing_repository_and_topic_inputs():
    assert parse_repo("https://github.com/acme/app.git") == "acme/app"
    assert parse_repo("github.com/acme/app/pull/3") == "acme/app"
    assert parse_repo("acme/my.app") == "acme/my.app"
    assert parse_repo("not a repo") is None
    assert parse_topic("https://t.me/c/123456/77/890") == 77
    assert parse_topic("https://t.me/c/123456/77") == 77
    assert parse_topic("۴۵") == 45 and parse_topic("hello") is None


# ---- the panel --------------------------------------------------------------------------------------------------------------
async def test_panel_connects_a_repository_from_the_group_screen(h, fake):
    bind(h.ctx)
    await groups(h.ctx).register(GROUP, "Dev Group", OWNER)
    await h.ctx.github.save_token(TOKEN, {"login": "octocat", "masked": "x"})
    await h.press(f"adm:g:{GROUP}", uid=OWNER)
    assert f"adm:ghg:{GROUP}" in callbacks(h)
    await h.press(f"adm:ghg:{GROUP}:new", uid=OWNER)
    await h.say("https://github.com/acme/app", uid=OWNER)
    sid = await h.ctx.db.scalar("SELECT id FROM gh_subs WHERE chat_id=? AND repo_id=?", (GROUP, RID))
    assert sid and f"adm:ghs:{sid}:g:test" in callbacks(h)
    assert back_of(h) == f"adm:ghg:{GROUP}"
    await h.press(f"adm:ghe:{sid}:g:push", uid=OWNER)
    assert conf_of(await h.ctx.db.fetchone("SELECT * FROM gh_subs WHERE id=?", (sid,)))["events"]["push"] == "on"
    await h.press(f"adm:ghe:{sid}:g:push", uid=OWNER)
    assert conf_of(await h.ctx.db.fetchone("SELECT * FROM gh_subs WHERE id=?", (sid,)))["events"]["push"] == "silent"
    await h.press(f"adm:ghf:{sid}:g:branches", uid=OWNER)
    await h.say("main، release/*", uid=OWNER)
    assert conf_of(await h.ctx.db.fetchone("SELECT * FROM gh_subs WHERE id=?", (sid,)))["branches"] == ["main", "release/*"]
    h.session.calls.clear()
    await h.press(f"adm:ghs:{sid}:g:test", uid=OWNER)
    [m] = group_msgs(h)
    assert "پیام آزمایشی" in m["text"]
    await h.press(f"adm:ghm:{sid}:g:pr_opened:edit", uid=OWNER)
    await h.say("🔥 {title} {oops}", uid=OWNER)
    c = conf_of(await h.ctx.db.fetchone("SELECT * FROM gh_subs WHERE id=?", (sid,)))
    assert c["tpl"]["pr_opened"] == "🔥 {title} {oops}"
    assert any("oops" in d.get("text", "") for n, d in h.session.calls if n == "SendMessage")


async def test_every_github_button_works_goes_back_and_follows_the_colours(h, fake):
    from test_navigation import check_colours
    sid = await ready(h, fake)
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'admin', 0)", (ADMIN,))
    await h.ctx.settings.set("gh_people", {"octocat": "@octo"})
    await groups(h.ctx).register(GROUP - 1, "Other Group", OWNER)         # a group the repository can still join
    skip = re.compile(r":delok$|^adm:noop$")
    seen = await crawl(h, OWNER, ["adm:gh", f"adm:ghg:{GROUP}"], skip, limit=500)
    for prefix in ("adm:ght", "adm:ghr:", "adm:ghl", "adm:ghs:", "adm:ghe:", "adm:ghf:", "adm:ghm:", "adm:ghp",
                   "adm:lk:github", "adm:ghn:"):
        assert any(c.startswith(prefix) for c in seen), prefix
    check_colours(keyboards(h.session.calls))
    # back from each part of a connection returns to where it was opened
    for origin, parent in (("a", "adm:ghl"), ("r", f"adm:ghr:{RID}"), ("g", f"adm:ghg:{GROUP}")):
        await h.press(f"adm:ghs:{sid}:{origin}", uid=OWNER)
        assert back_of(h) == parent
        for part in ("ghe", "ghf", "ghm"):
            await h.press(f"adm:{part}:{sid}:{origin}", uid=OWNER)
            assert back_of(h) == f"adm:ghs:{sid}:{origin}"
    await h.press(f"adm:ghm:{sid}:a:release", uid=OWNER)
    assert back_of(h) == f"adm:ghm:{sid}:a"
    # someone who is not an admin sees nothing
    since = len(h.session.calls)
    await h.press("adm:gh", uid=USER)
    assert not [d for n, d in h.session.calls[since:] if "گیت‌هاب" in d.get("text", "")]
    assert all(e.label for e in EVENTS.values())
    assert buttons(h) is not None


async def test_back_always_returns_to_the_screen_it_came_from(h, fake):
    """The same walk as test_navigation, over the GitHub screens with a repository, a connection and a second group."""
    await ready(h, fake)
    await groups(h.ctx).register(GROUP - 1, "Other Group", OWNER)
    skip = re.compile(r":delok$|^adm:noop$|^adm:lk:|^adm:tx:|^adm:ub:|^adm:g:|^adm:set$")
    parents, backs, texts, queue, seen, wrong = {}, {}, {}, ["adm:gh"], set(), []
    while queue and len(seen) < 300:
        cb = queue.pop(0)
        if cb in seen or skip.search(cb):
            continue
        seen.add(cb)
        since = len(h.session.calls)
        await h.press(cb, uid=OWNER)
        text, rows = h.screen()
        texts[cb] = text
        labels = flat(rows)
        back = next((b[1] for b in labels if b[0].startswith(("🔙", "↩️"))), None) or next(
            (b[1] for b in labels if b[0].startswith("✖️")), None)
        backs[cb] = back
        parent = parents.get(cb)
        redrawn = parent is not None and back == backs.get(parent)
        # (a child that is its parent's own back button, or that a "connect" button opened, isn't a way forward)
        if parent and back and back not in (parent, cb) and not redrawn and cb != backs.get(parent) \
                and not parent.startswith("adm:ghn:"):
            await h.press(back, uid=OWNER)
            if h.screen()[0] != texts.get(parent):
                wrong.append((parent, cb, back))
            await h.press(cb, uid=OWNER)
        for b in keyboards(h.session.calls, since):
            child = b.get("callback_data")
            if child and child not in seen and child not in parents:
                parents[child] = cb
                queue.append(child)
    # toggles and steppers redraw their own screen with a changed label (not children)
    wrong = [w for w in wrong if not re.search(r":(mode|rich|buttons|pin|enabled|test|iv:[-+]|bots|drafts|pre|prpush"
                                               r"|_all|_none|pv|reset|chk|poll)$|^adm:ghe:\d+:\w:\w+$", w[1])]
    assert len(seen) > 40
    assert not wrong, wrong[:10]


async def test_a_rerun_that_passes_counts_as_fixed(h, fake):
    await ready(h, fake, events={"ci_failed": "on", "ci_fixed": "on"})
    run = {"id": 1, "run_attempt": 1, "workflow_id": 1, "name": "Tests", "head_branch": "main", "conclusion": "success",
           "html_url": "u", "head_sha": "abc", "head_commit": {"message": "x"}, "actor": {"login": "a"},
           "run_started_at": t(1), "updated_at": t(2)}
    fake.runs = [run]
    await poll(h)
    fake.runs = [run, {**run, "id": 2, "conclusion": "failure", "updated_at": t(5)}]
    await poll(h)
    assert "ناموفق" in group_msgs(h)[0]["text"]
    fake.runs = [run, {**run, "id": 2, "run_attempt": 2, "conclusion": "success", "updated_at": t(9)}]
    await poll(h)
    [m] = group_msgs(h)
    assert "دوباره سبز" in m["text"]


async def test_branch_patterns_watch_matching_branches(h, fake):
    await ready(h, fake, events={"push": "on"}, branches=["release/*"])
    fake.branches = {"main": "a", "release/1": "b"}
    await poll(h)
    fake.branches = {"main": "a2", "release/1": "b2"}
    fake.compares[("b", "b2")] = {"status": "ahead", "total_commits": 1, "commits": [
        {"sha": "b2", "html_url": "u", "commit": {"message": "Hotfix", "committer": {"date": t(3)}},
         "author": {"login": "alice"}, "parents": [{}]}]}
    await poll(h)
    await poll(h)
    [m] = group_msgs(h)
    assert "Hotfix" in m["text"] and "release/1" in m["text"]


async def test_a_long_text_is_shortened_for_one_group_only(h, fake):
    from mcmanagerbot.github.events import sample
    sid = await ready(h, fake)
    conf = conf_of(await h.ctx.db.fetchone("SELECT * FROM gh_subs WHERE id=?", (sid,)))
    ev = sample(h.ctx, "pr_opened", FULL)
    ev.values["body"] = "x" * 5000
    c = h.ctx.github.content(conf, ev)
    assert "xxxx" not in c.html
    assert ev.values["body"] == "x" * 5000                               # the next group still gets the whole event


async def test_a_pr_made_draft_again_is_not_announced_as_new_twice(h, fake):
    fake.pulls = []
    await ready(h, fake)
    await poll(h)
    fake.pulls = [pr(8, created=10)]
    await poll(h)
    assert len(group_msgs(h)) == 1
    fake.pulls = [pr(8, created=10, updated=11, draft=True)]
    await poll(h)
    fake.pulls = [pr(8, created=10, updated=12)]
    await poll(h)
    assert group_msgs(h) == []
    fake.pulls = [pr(9, created=13, draft=True)]                         # a real draft is announced when ready
    await poll(h)
    assert group_msgs(h) == []
    fake.pulls = [pr(9, created=13, updated=14)]
    await poll(h)
    [m] = group_msgs(h)
    assert "PR 9" in m["text"]


async def test_a_deleted_watched_branch_is_forgotten(h, fake):
    await ready(h, fake, events={"push": "on"}, branches=["main", "dev"])
    fake.branches = {"main": "a", "dev": "d0"}
    await poll(h)
    del fake.branches["dev"]
    await poll(h)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM gh_items WHERE repo_id=? AND kind='branch' AND key='dev'",
                                 (RID,)) == 0
    fake.branches["dev"] = "d9"                                          # made again: remembered, not a force push
    await poll(h)
    await poll(h)
    assert group_msgs(h) == []


async def test_edit_mode_uses_the_new_message_when_the_first_is_gone(h, fake):
    from aiogram.exceptions import TelegramBadRequest
    sid = await ready(h, fake, mode="edit", events={"pr_opened": "on", "pr_merged": "on", "pr_closed": "on",
                                                     "pr_reopened": "on"})
    fake.pulls = []
    await poll(h)
    fake.pulls = [pr(5, created=10)]
    await poll(h)
    first_id = await h.ctx.db.scalar("SELECT message_id FROM gh_msgs WHERE sub_id=? AND item='pr:5'", (sid,))

    async def no_edit(*a, **k):
        raise TelegramBadRequest(method=None, message="message to edit not found")
    h.bot.edit_message_text = no_edit
    fake.pulls = [pr(5, "closed", created=10, updated=11, closed=11)]
    await poll(h)
    new_id = await h.ctx.db.scalar("SELECT message_id FROM gh_msgs WHERE sub_id=? AND item='pr:5'", (sid,))
    assert new_id and new_id != first_id


def release(rid, tag, minute, *, pre=False, login="github-actions[bot]", user_type="Bot", assets=()):
    return {"id": rid, "name": tag, "tag_name": tag, "draft": False, "prerelease": pre, "published_at": t(minute),
            "html_url": f"https://github.com/{FULL}/releases/tag/{tag}", "author": {"login": login, "type": user_type},
            "body": "notes", "assets": [{"name": n, "browser_download_url": f"https://github.com/{FULL}/d/{n}",
                                         "size": 3 * 1048576} for n in assets]}


async def test_dev_release_by_ci_bot_is_announced_with_its_files(h, fake):
    await ready(h, fake, events={"release": "on", "pr_opened": "on"})      # ignore_bots is on by default
    await poll(h)
    fake.releases = [release(1, "v2.0-dev.1", 10, pre=True, assets=("app.apk", "app.zip"))]
    fake.pulls = [pr(5, created=11, login="dependabot[bot]", user_type="Bot")]
    await poll(h)
    [m] = group_msgs(h)                                                  # the bot's PR is still left out
    assert "v2.0-dev.1" in m["text"] and "پیش‌انتشار" in m["text"]
    assert "app.apk" in m["text"] and "3.0MB" in m["text"] and "github-actions" not in m["text"]


async def test_rolling_dev_release_republished_and_promotion_are_announced(h, fake):
    await ready(h, fake, events={"release": "on"})
    fake.releases = [release(1, "dev", 5, pre=True)]
    await poll(h)                                                        # first look: only remembered
    assert group_msgs(h) == []
    fake.releases = [release(1, "dev", 20, pre=True)]                    # the same release published again
    await poll(h)
    assert len(group_msgs(h)) == 1
    fake.releases = [{**release(1, "dev", 20, pre=True), "body": "edited notes"}]   # only edited: not news
    await poll(h)
    assert group_msgs(h) == []
    fake.releases = [release(1, "dev", 20, pre=False)]                   # promoted to a stable release
    await poll(h)
    [m] = group_msgs(h)
    assert "پایدار" in m["text"] and "پیش‌انتشار (Pre-release)" not in m["text"]
    fake.releases = [release(1, "dev", 20, pre=True)]                    # marked pre-release again: silent
    await poll(h)
    assert group_msgs(h) == []


async def test_release_filter_only_prereleases_and_old_states(h, fake):
    sid = await ready(h, fake, events={"release": "on"}, prerelease="only")
    fake.releases = [release(1, "v1.0", 5)]
    await poll(h)
    await h.ctx.db.execute("UPDATE gh_items SET state='published' WHERE kind='release'")   # an older version's state
    fake.releases = [release(1, "v1.0", 5), release(2, "v1.1", 20), release(3, "v1.2-dev", 21, pre=True)]
    await poll(h)
    [m] = group_msgs(h)
    assert "v1.2-dev" in m["text"]
    assert await h.ctx.db.scalar("SELECT state FROM gh_items WHERE kind='release' AND key='1'") == f"{t(5)}|v1.0|0"

    await h.press(f"adm:ghf:{sid}:a", uid=OWNER)
    await h.press(f"adm:ghf:{sid}:a:pre", uid=OWNER)
    assert conf_of(await h.ctx.db.fetchone("SELECT * FROM gh_subs WHERE id=?", (sid,)))["prerelease"] is True
    await h.press(f"adm:ghf:{sid}:a:pre", uid=OWNER)
    assert conf_of(await h.ctx.db.fetchone("SELECT * FROM gh_subs WHERE id=?", (sid,)))["prerelease"] is False


async def test_an_old_state_published_again_and_a_failed_send_can_be_sent_by_hand(h, fake):
    sid = await ready(h, fake, events={"release": "on"})
    fake.releases = [release(1, "v1.0", 5)]
    await poll(h)
    await h.ctx.db.execute("UPDATE gh_items SET state='published' WHERE kind='release'")   # an older version's state
    fake.releases = [release(1, "v1.0", 20)]
    await poll(h)
    assert len(group_msgs(h)) == 1

    h.session.fail_send_to = GROUP
    fake.releases.append(release(2, "v1.1", 30))
    await poll(h)
    assert "send:%d" % sid in h.ctx.settings.get("gh_alerts")
    h.session.fail_send_to = None
    await h.press(f"adm:ghrl:{sid}:a", uid=OWNER)
    assert f"adm:ghrl:{sid}:a:2" in callbacks(h)
    h.session.calls.clear()
    await h.press(f"adm:ghrl:{sid}:a:2", uid=OWNER)
    assert "v1.1" in group_msgs(h)[0]["text"]
    assert "send:%d" % sid not in h.ctx.settings.get("gh_alerts")


async def test_reading_the_lists_elsewhere_does_not_hide_them_from_the_poller(h, fake):
    from mcmanagerbot.ai import docs
    await ready(h, fake, events={"release": "on", "issue_opened": "on"})
    fake.releases = [release(1, "v1.0", 5)]
    await poll(h)
    fake.releases = [release(1, "v1.0", 5), release(2, "v1.1", 20)]
    fake.issues = [{"number": 7, "title": "bug seven", "state": "open", "created_at": t(21), "updated_at": t(21),
                    "html_url": f"https://github.com/{FULL}/issues/7", "user": {"login": "someone"}}]
    await docs._index_github_extra(h.ctx, "", FULL, force=False)      # the AI's sync reads them first
    await h.ctx.github.recent_releases(FULL)                          # and so does "send a release"
    await poll(h)
    texts = " ".join(m["text"] for m in group_msgs(h))
    assert "v1.1" in texts and "bug seven" in texts


async def test_a_step_that_fails_is_read_again_and_loses_nothing(h, fake, monkeypatch):
    await ready(h, fake, events={"release": "on"})
    fake.releases = [release(1, "v1.0", 5)]
    await poll(h)
    fake.releases.append(release(2, "v1.1", 20))
    remember = h.ctx.github._remember

    async def locked(*args):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(h.ctx.github, "_remember", locked)
    with pytest.raises(RuntimeError):
        await poll(h)
    monkeypatch.setattr(h.ctx.github, "_remember", remember)
    await poll(h)
    [m] = group_msgs(h)
    assert "v1.1" in m["text"]
