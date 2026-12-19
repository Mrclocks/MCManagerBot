"""What can be announced in a group (the events), their default texts and buttons (editable in the panel, premium emoji
kept), and how one event becomes a message.

A line of a text whose shortcode has no value is left out, so "🏷 {labels}" only appears when the item has labels and
"📝 پیش‌نویس" only for a draft."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..core.buttons import BtnDef, GROUPS as BTN_GROUPS, register as register_buttons
from ..core.htmlutil import Html, cut_text, esc, fill, is_tg_html, plain
from ..core.texts import GROUPS as TEXT_GROUPS, TextDef, register as register_texts

if TYPE_CHECKING:
    from ..context import AppContext

TEXT_GROUPS["github"] = "🐙 گیت‌هاب"
BTN_GROUPS["github"] = "🐙 گیت‌هاب"


@dataclass(frozen=True)
class EventDef:
    key: str
    label: str            # in the panel
    kind: str             # pr | issue | release | push | ci | star (what is polled for it)
    help: str
    buttons: tuple[str, ...]   # BtnDef keys: (main link, optional second link)


EVENTS: dict[str, EventDef] = {e.key: e for e in (
    EventDef("pr_opened", "🟢 PR جدید", "pr", "یک Pull Request باز شد (یا از پیش‌نویس درآمد و آماده‌ی بررسی شد).",
             ("gh_btn_pr", "gh_btn_files")),
    EventDef("pr_merged", "🟣 PR مرج شد", "pr", "یک Pull Request مرج شد.", ("gh_btn_pr",)),
    EventDef("pr_closed", "🔴 PR بدون مرج بسته شد", "pr", "یک Pull Request بدون مرج بسته شد.", ("gh_btn_pr",)),
    EventDef("pr_reopened", "🔄 PR دوباره باز شد", "pr", "یک Pull Request بسته‌شده دوباره باز شد.", ("gh_btn_pr",)),
    EventDef("issue_opened", "🐞 Issue جدید", "issue", "یک Issue باز شد.", ("gh_btn_issue",)),
    EventDef("issue_closed", "☑️ Issue بسته شد", "issue", "یک Issue بسته شد (حل شد / برنامه‌ای برایش نیست).",
             ("gh_btn_issue",)),
    EventDef("issue_reopened", "🔄 Issue دوباره باز شد", "issue", "یک Issue بسته‌شده دوباره باز شد.",
             ("gh_btn_issue",)),
    EventDef("release", "🚀 Release", "release", "نسخه‌ی تازه منتشر شد.", ("gh_btn_release",)),
    EventDef("push", "📌 Push (کامیت جدید)", "push",
             "کامیت‌های تازه روی برانچ‌های انتخابی (پیش‌فرض: فقط برانچ اصلی). push‌های پشت‌سرهم یک پیام می‌شوند.",
             ("gh_btn_compare",)),
    EventDef("ci_failed", "💥 CI ناموفق", "ci", "یک اجرای GitHub Actions شکست خورد.", ("gh_btn_run",)),
    EventDef("ci_fixed", "💚 CI دوباره سبز شد", "ci", "workflowی که شکست خورده بود دوباره موفق شد.", ("gh_btn_run",)),
    EventDef("star", "⭐️ ستاره‌ها", "star", "ریپو به عددهای رُند ستاره رسید (۱۰، ۵۰، ۱۰۰، ۵۰۰، ۱۰۰۰ و …).",
             ("gh_btn_repo",)),
)}
KINDS = ("pr", "issue", "release", "push", "ci", "star")
DEFAULT_EVENTS = {"pr_opened": "on", "pr_merged": "on", "release": "on"}

# ---- shortcodes --------------------------------------------------------------------------------------------
COMMON = {"repo": "نام ریپو (owner/name)", "repo_url": "لینک ریپو", "url": "لینک همین مورد"}
PR = {"number": "شماره", "title": "عنوان", "author": "سازنده (یوزرنیم تلگرام اگر ثبت شده، وگرنه لینک گیت‌هاب)",
      "head": "برانچ مبدأ", "base": "برانچ مقصد", "labels": "لیبل‌ها", "body": "توضیحات (کوتاه‌شده)",
      "draft": "«پیش‌نویس» (فقط برای PR پیش‌نویس)", "additions": "خطوط اضافه‌شده", "deletions": "خطوط حذف‌شده",
      "files": "تعداد فایل‌های تغییرکرده", "commits": "تعداد کامیت‌ها"}
ISSUE = {"number": "شماره", "title": "عنوان", "author": "سازنده", "labels": "لیبل‌ها", "body": "توضیحات (کوتاه‌شده)"}
VARS: dict[str, dict[str, str]] = {
    "pr_opened": {**COMMON, **PR},
    "pr_merged": {**COMMON, **PR, "merged_by": "کسی که مرج کرد"},
    "pr_closed": {**COMMON, **PR, "closed_by": "کسی که بست"},
    "pr_reopened": {**COMMON, **PR},
    "issue_opened": {**COMMON, **ISSUE},
    "issue_closed": {**COMMON, **ISSUE, "closed_by": "کسی که بست", "reason": "علت (حل شد / برنامه‌ای برایش نیست / تکراری)"},
    "issue_reopened": {**COMMON, **ISSUE},
    "release": {**COMMON, "name": "نام نسخه", "tag": "تگ", "author": "منتشرکننده", "notes": "یادداشت انتشار (کوتاه‌شده)",
                "prerelease": "«پیش‌انتشار» (فقط برای Pre-release)",
                "promoted": "«ارتقا به نسخه‌ی پایدار» (فقط وقتی یک پیش‌انتشار پایدار شد)",
                "assets": "فایل‌های نسخه (لینک دانلود)"},
    "push": {**COMMON, "branch": "برانچ", "count": "تعداد کامیت‌ها", "commit_list": "فهرست کامیت‌ها",
             "author": "نویسنده‌ی آخرین کامیت", "forced": "هشدار Force push (فقط وقتی تاریخچه بازنویسی شده)"},
    "ci_failed": {**COMMON, "workflow": "نام workflow", "branch": "برانچ", "commit": "پیام کامیت", "sha": "شناسه‌ی کوتاه کامیت",
                  "actor": "کسی که اجرا را راه انداخت", "duration": "مدت اجرا", "result": "نتیجه (ناموفق / زمان تمام شد …)"},
    "ci_fixed": {**COMMON, "workflow": "نام workflow", "branch": "برانچ", "commit": "پیام کامیت", "sha": "شناسه‌ی کوتاه کامیت",
                 "actor": "کسی که اجرا را راه انداخت", "duration": "مدت اجرا"},
    "star": {**COMMON, "stars": "تعداد ستاره‌ها"},
}

_REPO = '<a href="{repo_url}">{repo}</a>'
_DEFS = [
    TextDef("gh_pr_opened", "github", "🟢 PR جدید",
            f"🟢 <b>Pull Request جدید</b> در {_REPO}\n\n"
            "<b>#{number} {title}</b>\n📝 {draft}\n👤 {author} · 🌿 <code>{head}</code> ← <code>{base}</code>\n"
            "➕ {additions} ➖ {deletions} · 📄 {files} فایل\n🏷 {labels}\n\n<blockquote expandable>{body}</blockquote>",
            VARS["pr_opened"]),
    TextDef("gh_pr_merged", "github", "🟣 PR مرج شد",
            f"🟣 <b>Pull Request مرج شد</b> در {_REPO}\n\n"
            "<b>#{number} {title}</b>\n👤 {author}\n🔀 مرج توسط {merged_by}\n🌿 <code>{head}</code> ← <code>{base}</code>\n"
            "➕ {additions} ➖ {deletions} · 📄 {files} فایل", VARS["pr_merged"]),
    TextDef("gh_pr_closed", "github", "🔴 PR بدون مرج بسته شد",
            f"🔴 <b>Pull Request بدون مرج بسته شد</b> در {_REPO}\n\n"
            "<b>#{number} {title}</b>\n👤 {author}\n🚪 بسته شد توسط {closed_by}", VARS["pr_closed"]),
    TextDef("gh_pr_reopened", "github", "🔄 PR دوباره باز شد",
            f"🔄 <b>Pull Request دوباره باز شد</b> در {_REPO}\n\n<b>#{{number}} {{title}}</b>\n👤 {{author}}",
            VARS["pr_reopened"]),
    TextDef("gh_issue_opened", "github", "🐞 Issue جدید",
            f"🐞 <b>Issue جدید</b> در {_REPO}\n\n<b>#{{number}} {{title}}</b>\n👤 {{author}}\n🏷 {{labels}}\n\n"
            "<blockquote expandable>{body}</blockquote>", VARS["issue_opened"]),
    TextDef("gh_issue_closed", "github", "☑️ Issue بسته شد",
            f"☑️ <b>Issue بسته شد</b> در {_REPO}\n\n<b>#{{number}} {{title}}</b>\n📌 {{reason}}\n🚪 بسته شد توسط {{closed_by}}",
            VARS["issue_closed"]),
    TextDef("gh_issue_reopened", "github", "🔄 Issue دوباره باز شد",
            f"🔄 <b>Issue دوباره باز شد</b> در {_REPO}\n\n<b>#{{number}} {{title}}</b>\n👤 {{author}}",
            VARS["issue_reopened"]),
    TextDef("gh_release", "github", "🚀 Release",
            f"🚀 <b>نسخه‌ی جدید: {{name}}</b>\n📦 {_REPO} · 🏷 <code>{{tag}}</code>\n🧪 {{prerelease}}\n⬆️ {{promoted}}\n"
            "👤 {author}\n📎 {assets}\n\n<blockquote expandable>{notes}</blockquote>", VARS["release"]),
    TextDef("gh_push", "github", "📌 Push (کامیت جدید)",
            f"📌 <b>{{count}} کامیت جدید</b> در {_REPO} · 🌿 <code>{{branch}}</code>\n⚠️ {{forced}}\n\n{{commit_list}}",
            VARS["push"]),
    TextDef("gh_ci_failed", "github", "💥 CI ناموفق",
            f"💥 <b>CI {{result}}</b> در {_REPO}\n\n⚙️ {{workflow}} · 🌿 <code>{{branch}}</code>\n"
            "💬 {commit} (<code>{sha}</code>)\n👤 {actor}\n⏱ {duration}", VARS["ci_failed"]),
    TextDef("gh_ci_fixed", "github", "💚 CI دوباره سبز شد",
            f"💚 <b>CI دوباره سبز شد</b> در {_REPO}\n\n⚙️ {{workflow}} · 🌿 <code>{{branch}}</code>\n"
            "💬 {commit} (<code>{sha}</code>)\n👤 {actor}\n⏱ {duration}", VARS["ci_fixed"]),
    TextDef("gh_star", "github", "⭐️ ستاره‌ها", f"⭐️ {_REPO} به <b>{{stars}}</b> ستاره رسید! 🎉", VARS["star"]),
    TextDef("gh_more", "github", "خلاصه‌ی رویدادهای زیاد (بعد از قطعی یا وقتی رویدادها یک‌جا می‌رسند)",
            f"📦 و <b>{{count}}</b> رویداد دیگر در {_REPO}", {"repo": COMMON["repo"], "repo_url": COMMON["repo_url"],
                                                              "count": "تعداد رویدادهایی که جدا فرستاده نشدند"}),
]
register_texts(*_DEFS)

register_buttons(
    BtnDef("gh_btn_pr", "github", "زیر پیام PR: مشاهده", "🔗 مشاهده PR", "primary"),
    BtnDef("gh_btn_files", "github", "زیر پیام PR جدید: فایل‌های تغییرکرده", "📄 تغییرات"),
    BtnDef("gh_btn_issue", "github", "زیر پیام Issue: مشاهده", "🔗 مشاهده Issue", "primary"),
    BtnDef("gh_btn_release", "github", "زیر پیام Release: مشاهده", "📦 مشاهده نسخه", "success"),
    BtnDef("gh_btn_compare", "github", "زیر پیام Push: مقایسه‌ی تغییرات", "🔁 مقایسه‌ی تغییرات", "primary"),
    BtnDef("gh_btn_run", "github", "زیر پیام CI: جزئیات اجرا", "🔎 جزئیات اجرا", "primary"),
    BtnDef("gh_btn_repo", "github", "زیر پیام ستاره‌ها و خلاصه: مشاهده‌ی ریپو", "📁 مشاهده‌ی ریپو"),
)
EXTRA_URL = {"gh_btn_files": "files_url"}      # a second button's link (the main one uses the item's url)


# ---- one event -------------------------------------------------------------------------------------------------
@dataclass
class Event:
    key: str
    repo_id: int
    repo: str                          # full name
    repo_url: str
    url: str
    values: dict[str, Any] = field(default_factory=dict)
    item: str | None = None            # "pr:12" / "issue:5": later events of the same item reply to its first message
    when: str = ""                     # GitHub time (ISO): the order events are sent in
    branch: str | None = None          # push / ci: the branch · pr: the base branch
    labels: tuple[str, ...] = ()
    people: tuple[str, ...] = ()       # logins of the people the event is about (author, actor)
    bot: bool = False                  # made by a bot (dependabot, renovate, github-actions...)
    draft: bool = False
    ready: bool = False                # a draft became ready for review
    prerelease: bool = False
    from_pr: bool = False              # push: the commits came from merging a pull request
    links: dict[str, str] = field(default_factory=dict)    # extra button links (files_url)


_VAR = re.compile(r"\{(\w+)\}|‹(\w+)›")


def render_text(template: str, values: dict[str, Any]) -> str:
    """The template with its values. A line whose shortcode has an empty value is left out (and an empty line left
    over from that is not doubled). Plain str values are escaped; Html values go in as they are."""
    lines: list[str] = []
    for line in template.split("\n"):
        names = {a or b for a, b in _VAR.findall(line)}
        if any(n in values and (values[n] is None or values[n] == "") for n in names):
            continue
        if not line.strip() and lines and not lines[-1].strip():
            continue
        lines.append(line)
    while lines and not lines[-1].strip():
        lines.pop()
    raw_out = fill("\n".join(lines), **{k: ("" if v is None else v) for k, v in values.items()})
    # if dropping an empty-var line broke a multiline custom HTML tag, fall back safely to full template fill
    if "<" in raw_out and not is_tg_html(raw_out):
        full_out = fill(template, **{k: ("" if v is None else v) for k, v in values.items()})
        raw_out = full_out if ("<" not in full_out or is_tg_html(full_out)) else esc(plain(raw_out))
    from ..group.common import rtl
    return rtl(raw_out)


def template_of(ctx: "AppContext", key: str, conf: dict | None = None) -> str:
    """The group's own text for this event if it has one, else the shared one (🐙 ← ✍️ متن‌ها و دکمه‌ها)."""
    own = (conf or {}).get("tpl", {}).get(key)
    return own or ctx.texts.raw(f"gh_{key}")


def values_of(ev: Event) -> dict[str, Any]:
    return {"repo": ev.repo, "repo_url": ev.repo_url, "url": ev.url, **ev.values}


# ---- helpers for the values ------------------------------------------------------------------------------------
def person(ctx: "AppContext", login: str | None) -> Html:
    """A GitHub user as the group sees them: their Telegram @username when it is set in 👤 people, else a link to
    their GitHub profile."""
    if not login:
        return Html("")
    tg = (ctx.settings.get("gh_people") or {}).get(login.lower())
    if tg:
        return Html(esc(tg))
    return Html(f'<a href="https://github.com/{esc(login)}">{esc(login)}</a>')


def is_bot(user: dict | None) -> bool:
    if not user:
        return False
    login = str(user.get("login") or "")
    return user.get("type") == "Bot" or login.endswith("[bot]")


_COMMENT = re.compile(r"<!--.*?-->", re.S)
_IMG = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_HEAD = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_EMPH = re.compile(r"(\*\*|__)(.+?)\1")
_CHECK = re.compile(r"^(\s*)[-*]\s+\[( |x|X)\]\s*", re.M)
_BULLET = re.compile(r"^(\s*)[-*+]\s+", re.M)


def md_plain(text: str | None, limit: int) -> str:
    """GitHub markdown (a PR / issue body, release notes) as short plain text: comments (templates), images and
    markup removed, links reduced to their text, at most `limit` characters."""
    if not text:
        return ""
    t = _COMMENT.sub("", text.replace("\r\n", "\n"))
    t = _IMG.sub("", t)
    t = _LINK.sub(r"\1", t)
    t = _TAG.sub("", t)
    t = _HEAD.sub("", t)
    t = _EMPH.sub(r"\2", t)
    t = _CHECK.sub(lambda m: m.group(1) + ("☑️ " if m.group(2).strip() else "▫️ "), t)
    t = _BULLET.sub(r"\1• ", t)
    t = t.replace("`", "")
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return cut_text(t, limit) if t else ""


def short_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} ثانیه"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m} دقیقه" + (f" و {s} ثانیه" if s and m < 10 else "")
    h, m = divmod(m, 60)
    return f"{h} ساعت" + (f" و {m} دقیقه" if m else "")


def first_line(text: str | None, limit: int = 120) -> str:
    return cut_text((text or "").strip().split("\n", 1)[0], limit)


# ---- a sample of every event (preview / test message) ------------------------------------------------------------
def sample(ctx: "AppContext", key: str, repo: str = "octocat/hello-world") -> Event:
    url = f"https://github.com/{repo}"
    who = person(ctx, "octocat")
    pr = {"number": 42, "title": "افزودن حالت تاریک", "author": who, "head": "feature/dark-mode", "base": "main",
          "labels": "enhancement، ui", "body": "این PR حالت تاریک را به تنظیمات اضافه می‌کند.", "draft": "",
          "additions": 120, "deletions": 8, "files": 6, "commits": 3}
    issue = {"number": 17, "title": "دکمه‌ی ذخیره کار نمی‌کند", "author": who, "labels": "bug",
             "body": "بعد از زدن دکمه‌ی ذخیره هیچ اتفاقی نمی‌افتد."}
    commits = Html(f'• <a href="{url}/commit/a1b2c3d"><code>a1b2c3d</code></a> رفع خطای ورود — {who}\n'
                   f'• <a href="{url}/commit/e4f5a6b"><code>e4f5a6b</code></a> به‌روزرسانی مستندات — {who}')
    ci = {"workflow": "Tests", "branch": "main", "commit": "رفع خطای ورود", "sha": "a1b2c3d", "actor": who,
          "duration": "۳ دقیقه", "result": "ناموفق"}
    values = {
        "pr_opened": pr, "pr_merged": {**pr, "merged_by": who}, "pr_closed": {**pr, "closed_by": who},
        "pr_reopened": pr, "issue_opened": issue, "issue_closed": {**issue, "closed_by": who, "reason": "حل شد ✅"},
        "issue_reopened": issue,
        "release": {"name": "v1.4.0", "tag": "v1.4.0", "author": who, "prerelease": "", "promoted": "",
                    "assets": Html(f'<a href="{url}/releases/download/v1.4.0/app.zip">app.zip</a> (4.2MB)'),
                    "notes": "• حالت تاریک\n• رفع چند باگ"},
        "push": {"branch": "main", "count": 2, "commit_list": commits, "author": who, "forced": ""},
        "ci_failed": ci, "ci_fixed": {k: v for k, v in ci.items() if k != "result"},
        "star": {"stars": 100},
    }[key]
    item_url = {"pr": f"{url}/pull/42", "issue": f"{url}/issues/17", "release": f"{url}/releases/tag/v1.4.0",
                "push": f"{url}/compare/a1b2c3d...e4f5a6b", "ci": f"{url}/actions", "star": url}[EVENTS[key].kind]
    return Event(key, 0, repo, url, item_url, dict(values), links={"files_url": f"{url}/pull/42/files"})
