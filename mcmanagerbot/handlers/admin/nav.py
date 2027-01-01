"""🧭 Where am I, ⭐️ where do I usually go, ↩️ take that back.

Every panel screen is a route: its callback, its name, the screen above it and who may open it. From that:
- 🧭 the path above a screen (the screens above it, not the screen itself: its own title says that), e.g.
  "⚙️ تنظیمات › 👥 گروه‌ها › Test Group" over a group's warning settings. Only for screens opened with a button;
  a screen drawn after typed input keeps its plain look.
- ⭐️ the screens an admin opens most (last USAGE_DAYS days) come on the panel's first page, once they have been
  opened at least MIN_USES times; only screens their role may open.
- ↩️ the screen drawn right after a settings change gets a button that takes it back (see services/history.py).
"""
from __future__ import annotations

import re
import time

from aiogram.types import CallbackQuery, InlineKeyboardMarkup

from ...context import AppContext
from ...core.htmlutil import esc
from ...core.perms import can
from ...services import history
from ...ui import ab
from .categories import CATEGORIES, SETTINGS, SUB_SCREENS, has_settings, visible

USAGE_DAYS = 30
MIN_USES = 3
SHORTCUTS = 3
CRUMB_MAX = 120
TG_LIMIT = 4096
ON_HOME = {"adm:home", "adm:in", "adm:sr", "adm:pq:h", "adm:set", "adm:stats"}   # already on the first page

# (pattern, label, parent, permission). In label / parent, {cid} is the group of the route; label "{title}" is the
# group's name. A permission "cat:<id>" means "may see that settings category".
_ROUTES: list[tuple[str, str, str | None, str | None]] = [
    ("adm:home", "🛠 پنل", None, None),
    ("adm:set", "⚙️ تنظیمات", "adm:home", None),
    (r"adm:in(:[oac][afbp]\d+)?", "📥 صندوق", "adm:home", None),
    ("adm:pq:h", "💳 پرداخت‌ها", "adm:home", "payments"),
    ("adm:stats", "📊 آمار", "adm:home", "stats"),
    ("adm:cn", "⚡️ پاسخ‌های آماده", "adm:set", "support"),
    ("adm:cr", "🔒 دلیل‌های بستن", "adm:set", "support"),
    ("adm:gr", "👥 گروه‌ها", "adm:set", "settings"),
    ("adm:gh", "🐙 گیت‌هاب", "adm:set", "settings"),
    ("adm:ai", "🧠 هوش مصنوعی", "adm:set", "settings"),
    (r"adm:ai:sw(:(m|b)(:p\d+)?)?", "🔁 تعویض مدل", "adm:ai", "settings"),
    ("adm:ai:cn", "🔌 اتصال‌ها", "adm:ai", "ai_keys"),
    ("adm:ai:cn:new", "➕ اتصال جدید", "adm:ai:cn", "ai_keys"),
    (r"adm:ai:cn:\d+", "🔌 جزئیات اتصال", "adm:ai:cn", "ai_keys"),
    ("adm:ai:kb", "📚 داکیومنت", "adm:ai", "settings"),
    ("adm:ai:kb:repo", "📦 انتخاب ریپو", "adm:ai:kb", "settings"),
    ("adm:ai:rl", "📜 قوانین", "adm:ai", "settings"),
    ("adm:ai:gr", "👥 گروه‌ها", "adm:ai", "settings"),
    (r"adm:ai:\$", "💰 سقف هزینه", "adm:ai", "settings"),
    ("adm:ai:t", "🧪 آزمایش", "adm:ai", "settings"),
    ("adm:lk:group", "✍️ متن‌ها و دکمه‌های گروه", "adm:gr", "settings"),
    ("adm:gq:0", "⚡️ پاسخ‌های سریع مشترک", "adm:gr", "settings"),
    (r"adm:g:(?P<cid>-?\d+)", "{title}", "adm:gr", "settings"),
    (r"adm:gl:(?P<cid>-?\d+)", "🔐 قفل‌ها", "adm:g:{cid}", "settings"),
    (r"adm:gm:(?P<cid>-?\d+)", "🛡 مدیران محدود", "adm:g:{cid}", "settings"),
    (r"adm:gm:(?P<cid>-?\d+):def", "⚙️ دسترسی‌های پیش‌فرض", "adm:gm:{cid}", "settings"),
    (r"adm:gm:(?P<cid>-?\d+):\d+", "دسترسی‌ها", "adm:gm:{cid}", "settings"),
    (r"adm:gk:(?P<cid>-?\d+)", "🔗 لینک‌های مجاز", "adm:gl:{cid}", "settings"),
    (r"adm:gq:(?P<cid>-?\d+)", "⚡️ پاسخ سریع", "adm:g:{cid}", "settings"),
    (r"adm:ga:(?P<cid>-?\d+)", "✅ مورد اعتماد", "adm:g:{cid}", "settings"),
    (r"adm:glog:(?P<cid>-?\d+)", "📒 کانال گزارش", "adm:g:{cid}", "settings"),
    (r"adm:gcp:(?P<cid>-?\d+)", "📋 کپی تنظیمات", "adm:g:{cid}", "settings"),
    (r"adm:ghg:(?P<cid>-?\d+)", "🐙 گیت‌هاب", "adm:g:{cid}", "settings"),
    (r"adm:gy:(?P<cid>-?\d+)(:\d+)?", "📜 تاریخچه", "adm:g:{cid}", "settings"),
    (r"adm:gp:(?P<cid>-?\d+)", "🛡 پروفایل آماده", "adm:g:{cid}", "settings"),
    (r"adm:gt:(?P<cid>-?\d+)", "🧪 آزمایش قوانین", "adm:g:{cid}", "settings"),
]


def _build() -> list[tuple[re.Pattern, str, str | None, str | None]]:
    from .groups_ui import SECTIONS
    routes = list(_ROUTES)
    for sec, (title, _, _) in SECTIONS.items():
        routes.append((rf"adm:g:(?P<cid>-?\d+):{sec}", title, "adm:g:{cid}", "settings"))
    for cat, (title, _, links) in CATEGORIES.items():
        routes.append((rf"adm:c:{cat}", title, "adm:set", f"cat:{cat}"))
        if has_settings(cat):
            routes.append((rf"adm:ss:{cat}", "⚙️ تنظیمات " + title.split(" ", 1)[1], f"adm:c:{cat}", "settings"))
        routes += [(re.escape(cb), label, f"adm:c:{cat}", perm) for perm, label, cb in links]
    for sub, (title, back) in SUB_SCREENS.items():
        routes.append((rf"adm:ss:{sub}", title, back, "settings"))
    return [(re.compile(p), label, parent, perm) for p, label, parent, perm in routes]


_COMPILED: list | None = None


def routes():
    global _COMPILED
    if _COMPILED is None:
        _COMPILED = _build()
    return _COMPILED


def _gs_screen(m) -> str | None:
    from .groups_ui import SECTION_OF
    sec = SECTION_OF.get(m["key"])
    if sec is None:
        return None
    return f"adm:gl:{m['cid']}" if sec == "locks" else f"adm:g:{m['cid']}:{sec}"


# buttons that change something and draw a screen again: the screen they draw
_ACTIONS = [
    (re.compile(r"adm:gs:(?P<cid>-?\d+):(?P<key>\w+):[-+tn]"), _gs_screen),
    (re.compile(r"adm:gl:(?P<cid>-?\d+):\w+"), lambda m: f"adm:gl:{m['cid']}"),
    (re.compile(r"adm:st:t:(?P<key>\w+)"), lambda m: f"adm:ss:{SETTINGS[m['key']][0]}" if m["key"] in SETTINGS else None),
    (re.compile(r"adm:gr:(open|rich)"), lambda m: "adm:gr"),
    (re.compile(r"adm:ai:(tog|pk:(m|b):\d+)"), lambda m: "adm:ai"),
    (re.compile(r"adm:ai:rl:rst"), lambda m: "adm:ai:rl"),
    (re.compile(r"adm:ai:kb:code"), lambda m: "adm:ai:kb"),
    (re.compile(r"adm:undo:\d+:(?P<to>.+)"), lambda m: m["to"]),
]


def find(key: str):
    """(route, match) of a screen's callback, or (None, None)."""
    for route in routes():
        m = route[0].fullmatch(key)
        if m:
            return route, m
    return None, None


def screen_of(data: str) -> str | None:
    """The screen a button shows: itself when it is a screen, or the screen an action draws again."""
    route, _ = find(data)
    if route:
        return data
    for pattern, to in _ACTIONS:
        m = pattern.fullmatch(data)
        if m:
            return to(m)
    return None


async def _title(ctx: AppContext, cid: str) -> str | None:
    t = await ctx.db.scalar("SELECT title FROM groups WHERE chat_id=?", (int(cid),))
    return None if t is None else (t or cid)


async def label_of(ctx: AppContext, key: str, html: bool = True) -> str | None:
    """A screen's name; `html`: escaped for a message text (a button label is not)."""
    route, m = find(key)
    if not route:
        return None
    label = route[1]
    if label == "{title}":
        title = await _title(ctx, m["cid"])
        return None if title is None else "👥 " + (esc(title[:30]) if html else title[:30])
    return label


def allowed(role: str | None, perm: str | None) -> bool:
    if perm is None:
        return role is not None
    if perm.startswith("cat:"):
        return visible(role, perm[4:])
    return can(role, perm)


async def path(ctx: AppContext, key: str) -> list[str]:
    """Names of the screens above `key`, from the top (the panel itself left out)."""
    out: list[str] = []
    route, m = find(key)
    seen = 0
    while route and route[2] and seen < 8:
        seen += 1
        parent = route[2].format(**(m.groupdict() if m else {}))
        if parent == "adm:home":
            break
        label = await label_of(ctx, parent)
        if label is None:
            break
        out.insert(0, label)
        route, m = find(parent)
    return out


# ---- ⭐️ usage ------------------------------------------------------------------------------------------------------
async def count_use(ctx: AppContext, user_id: int, key: str) -> None:
    day = int(time.time() // 86400)
    await ctx.db.batch([("INSERT INTO admin_usage(user_id, key, day, n) VALUES(?,?,?,1) "
                         "ON CONFLICT(user_id, key, day) DO UPDATE SET n=n+1", (user_id, key, day)),
                        ("DELETE FROM admin_usage WHERE user_id=? AND day<?", (user_id, day - 2 * USAGE_DAYS))])


async def shortcuts(ctx: AppContext, user_id: int, role: str | None) -> list[tuple[str, str]]:
    """(label, callback) of the screens this admin opens most, best first."""
    since = int(time.time() // 86400) - USAGE_DAYS
    rows = await ctx.db.fetchall("SELECT key, SUM(n) AS n FROM admin_usage WHERE user_id=? AND day>=? GROUP BY key "
                                 "HAVING SUM(n)>=? ORDER BY SUM(n) DESC, key LIMIT 20", (user_id, since, MIN_USES))
    out: list[tuple[str, str]] = []
    for r in rows:
        key = r["key"]
        route, m = find(key)
        if key in ON_HOME or route is None or not allowed(role, route[3]) or route[0].pattern.startswith("adm:in"):
            continue
        label = await label_of(ctx, key, html=False)
        if label is None:                              # (a group that is gone)
            continue
        if m and "cid" in m.groupdict() and m["cid"] and route[1] != "{title}":
            title = await _title(ctx, m["cid"])
            if title is None:
                continue
            label = f"{label} · {title[:16]}"
        out.append((label, key))
        if len(out) >= SHORTCUTS:
            break
    return out


# ---- the decoration of every screen -------------------------------------------------------------------------------
def _with_undo(markup: InlineKeyboardMarkup | None, hid: int, screen: str | None) -> InlineKeyboardMarkup:
    cb = f"adm:undo:{hid}"
    if screen and len(f"{cb}:{screen}") <= 64:
        cb = f"{cb}:{screen}"
    rows = [list(r) for r in (markup.inline_keyboard if markup else [])]
    button = [ab("⏪ برگردون (تغییر آخر)", cb)]
    rows.insert(max(len(rows) - 1, 0), button)        # just above the back button
    return InlineKeyboardMarkup(inline_keyboard=rows)


def install(ctx: AppContext) -> None:
    """Every screen shown from now on goes through `decorate` (called when the dispatcher is built)."""
    from ... import ui

    async def hook(event, text, markup):
        return await decorate(ctx, event, text, markup)
    ui.DECORATE = hook


async def decorate(ctx: AppContext, event, text: str, markup):
    chat = getattr(getattr(event, "message", None), "chat", None) if isinstance(event, CallbackQuery) else \
        getattr(event, "chat", None)
    if chat is None or chat.type != "private":
        return text, markup
    screen = None
    if isinstance(event, CallbackQuery) and (event.data or "").startswith("adm:"):
        screen = screen_of(event.data)
        if screen:
            if screen == event.data and find(screen)[0]:
                await count_use(ctx, event.from_user.id, screen)
            crumbs = await path(ctx, screen)
            line = " › ".join(crumbs)
            if crumbs and len(line) <= CRUMB_MAX and len(text) + len(line) + 10 <= TG_LIMIT:
                text = f"<i>{line}</i>\n{text}"
    hid = history.LAST.get()
    if hid:
        markup = _with_undo(markup, hid, screen)
    return text, markup
