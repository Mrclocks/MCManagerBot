"""Main-menu rendering and ordering logic (data-driven from the DB)."""
from __future__ import annotations

import re

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .context import AppContext
from .core import i18n
from .core.utils import ascii_digits
from .services.counters import pending_total

MAX_PER_ROW = 4
SYSTEM_CALLBACKS = {"feature": "tk:new:feature", "bug": "tk:new:bug", "pm": "tk:new:pm", "donate": "pay:open:donate"}


# The main buttons of the bot: they can be switched on/off and restyled but never deleted.
DEFAULT_ITEMS = [
    # kind, title (fa), title (en), sort, join_prev, style, enabled
    ("feature", "💡 درخواست فیچر", "💡 Feature request", 10, 0, "primary", 1),
    ("bug", "🐞 گزارش باگ", "🐞 Bug report", 20, 1, "primary", 1),
    ("pm", "✉️ پیام شخصی", "✉️ Personal message", 30, 0, "primary", 1),
    ("donate", "💝 دونیت", "💝 Donate", 40, 1, "success", 1),
]


async def ensure_defaults(ctx: AppContext) -> int:
    """Self-heal: the main buttons always exist and are protected from deletion. Returns how many had to be
    re-created. A button that exists - even switched off, renamed or restyled - is left as configured."""
    created = 0
    for kind, fa, en, sort, join, style, enabled in DEFAULT_ITEMS:
        row = await ctx.db.fetchone("SELECT id FROM menu_items WHERE kind=?", (kind,))
        if row:
            await ctx.db.execute("UPDATE menu_items SET system=1 WHERE kind=?", (kind,))
            continue
        await ctx.db.execute(
            "INSERT INTO menu_items(parent_id, kind, title, title_en, payload, sort, join_prev, style, enabled, system) "
            "VALUES(NULL,?,?,?,'',?,?,?,?,1)", (kind, fa, en, sort, join, style, enabled))
        created += 1
    return created


async def is_enabled(ctx: AppContext, kind: str) -> bool:
    """Is the main-menu button of a section switched on? (a switched-off section refuses stale buttons too)"""
    return bool(await ctx.db.scalar("SELECT 1 FROM menu_items WHERE kind=? AND enabled=1 LIMIT 1", (kind,)))


async def items(ctx: AppContext, parent_id: int | None, only_enabled: bool = True):
    sql = "SELECT * FROM menu_items WHERE parent_id IS ? "
    if only_enabled:
        sql += "AND enabled=1 "
    sql += "ORDER BY sort, id"
    return await ctx.db.fetchall(sql, (parent_id,))


def item_title(row, lang: str | None = None) -> str:
    """Button title in the viewer's language (falls back to the Persian title when no English one is set)."""
    lang = lang or i18n.current()
    return (row["title_en"] if lang == "en" and row["title_en"] else None) or row["title"]


def item_button(row, cb: str | None = None, lang: str | None = None) -> InlineKeyboardButton:
    kw = dict(text=item_title(row, lang), style=row["style"], icon_custom_emoji_id=row["emoji_id"])
    if row["kind"] == "url":
        return InlineKeyboardButton(url=row["payload"], **kw)
    if cb is None:
        cb = SYSTEM_CALLBACKS.get(row["kind"]) or f"menu:i:{row['id']}"
    return InlineKeyboardButton(callback_data=cb, **kw)


def layout(rows, button_fn=item_button) -> list[list[InlineKeyboardButton]]:
    """Group items into keyboard rows using join_prev."""
    out: list[list[InlineKeyboardButton]] = []
    for r in rows:
        btn = button_fn(r)
        if r["join_prev"] and out and len(out[-1]) < MAX_PER_ROW:
            out[-1].append(btn)
        else:
            out.append([btn])
    return out


def pattern_of(rows) -> list[int]:
    """Row sizes of the visible (enabled) buttons, e.g. [1, 2, 1]."""
    return [len(r) for r in layout([r for r in rows if r["enabled"]], lambda r: r["id"])]


def parse_pattern(text: str) -> list[int] | None:
    """'1 2 1' / '1-2-1' / '۱،۲،۱' / '121' -> [1, 2, 1]; None if invalid."""
    t = ascii_digits(text or "").strip()
    parts = [p for p in re.split(r"[\s,\-+/|]+", t) if p]
    if len(parts) == 1 and len(parts[0]) > 1:
        parts = list(parts[0])
    if not parts or not all(p.isdigit() and 1 <= int(p) <= MAX_PER_ROW for p in parts):
        return None
    return [int(p) for p in parts]


async def apply_pattern(ctx: AppContext, parent_id: int | None, sizes: list[int]) -> None:
    """Re-flow the visible buttons (in their current order) into rows of the given sizes.
    Buttons beyond the pattern each get their own row. Hidden buttons keep their own setting."""
    rows = [r for r in await items(ctx, parent_id, only_enabled=False) if r["enabled"]]
    joins, i = [], 0
    for size in sizes:
        for k in range(size):
            if i < len(rows):
                joins.append((0 if k == 0 else 1, rows[i]["id"]))
                i += 1
    joins += [(0, r["id"]) for r in rows[i:]]
    await ctx.db.batch([("UPDATE menu_items SET join_prev=? WHERE id=?", j) for j in joins])


def parent_cb(parent_id: int | None) -> str:
    """Callback that shows the menu a button lives in."""
    return f"menu:i:{parent_id}" if parent_id else "menu:home"


async def user_menu(ctx: AppContext, parent_id: int | None, role: str | None) -> InlineKeyboardMarkup:
    rows = layout(await items(ctx, parent_id))
    if parent_id is None:
        if ctx.settings.get("show_lang_button"):
            rows.append([InlineKeyboardButton(text=i18n.LANG_BUTTON, callback_data="lang:open")])
        if role and ctx.settings.get("show_admin_button"):
            total = await pending_total(ctx, role)
            rows.append([ctx.buttons.make("admin_panel", "adm:home", count=f" ({total})" if total else "")])
    else:
        # back = the menu this sub-menu lives in (not always the main menu)
        grand = await ctx.db.scalar("SELECT parent_id FROM menu_items WHERE id=?", (parent_id,))
        rows.append([ctx.buttons.make("back", parent_cb(grand)), ctx.buttons.make("home", "menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def move(ctx: AppContext, item_id: int, delta: int) -> bool:
    """Swap an item with its neighbour (delta=-1 up, +1 down). Returns True if moved."""
    row = await ctx.db.fetchone("SELECT * FROM menu_items WHERE id=?", (item_id,))
    if not row:
        return False
    siblings = await items(ctx, row["parent_id"], only_enabled=False)
    ids = [s["id"] for s in siblings]
    i = ids.index(item_id)
    j = i + delta
    if not 0 <= j < len(ids):
        return False
    ids[i], ids[j] = ids[j], ids[i]
    await ctx.db.batch([("UPDATE menu_items SET sort=? WHERE id=?", ((n + 1) * 10, iid))
                        for n, iid in enumerate(ids)])
    return True
