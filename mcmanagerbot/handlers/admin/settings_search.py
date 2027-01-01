"""🔎 Finding a setting by name: the panel search also looks through every setting of the bot and of the groups, the
settings categories and their screens, the locks and every editable text and button. A group setting found while
several groups are managed asks which group first."""
from __future__ import annotations

from dataclasses import dataclass

from aiogram import F, Router
from aiogram.types import CallbackQuery

from ...context import AppContext
from ...core.buttons import BTN_DEFS
from ...core.htmlutil import esc
from ...core.textnorm import norm
from ...core.texts import TEXT_DEFS
from ...ui import ab, kb, paged, show
from .categories import CATEGORIES, SETTING_META, SETTINGS
from .guards import guard
from .nav import allowed

router = guard(Router(name="admin-settings-search"), "settings")
LIMIT = 8


@dataclass(frozen=True)
class Entry:
    label: str          # the button
    where: str          # where it lives (shown after the label)
    words: str          # what a query is matched against (normalized)
    target: str         # the screen; "{cid}" = a group chosen when needed
    perm: str | None


def _short(label: str) -> str:
    return label.split(" — ")[0][:40]


def _build() -> list[Entry]:
    from ...group.protect import LOCKS
    from .groups_ui import EDITABLE, SECTIONS, SPEC
    out: list[Entry] = []

    def add(label, where, words, target, perm):
        out.append(Entry(_short(label), where, norm(f"{label} {where} {words}"), target, perm))

    for cat, (title, desc, links) in CATEGORIES.items():
        add(title, "⚙️ تنظیمات", desc, f"adm:c:{cat}", f"cat:{cat}")
        for perm, label, cb in links:
            add(label, title, "", cb, perm)
    for key, (cat, _, label, _) in SETTINGS.items():
        sub, short, help_ = SETTING_META[key]
        where = CATEGORIES[cat][0] if cat in CATEGORIES else "🔧 پیشرفته"
        add(short, where, f"{label} {help_}", f"adm:ss:{cat}", "settings")
    for sec, (title, keys, desc) in SECTIONS.items():
        add(title, "👥 گروه", desc, "adm:g:{cid}:" + sec, "settings")
        for key in keys:
            _, label, _, help_ = SPEC[key]
            add(label, title, help_, "adm:g:{cid}:" + sec, "settings")
    add("🔐 قفل‌ها", "👥 گروه", "قفل lock " + " ".join(LOCKS.values()), "adm:gl:{cid}", "settings")
    for key, name in LOCKS.items():
        add(f"🔐 قفل {name}", "👥 گروه › 🔐 قفل‌ها", key, "adm:gl:{cid}", "settings")
    add("🔗 لینک‌های مجاز", "👥 گروه › 🔐 قفل‌ها", "لینک مجاز allowed link", "adm:gk:{cid}", "settings")
    for key, (label, sec, _) in EDITABLE.items():
        add(label, SECTIONS[sec][0], "متن", "adm:g:{cid}:" + sec, "settings")
    for label, words, target in (
            ("⚡️ پاسخ سریع گروه", "پاسخ خودکار فیلتر filter note", "adm:gq:{cid}"),
            ("⚡️ پاسخ‌های سریع مشترک", "پاسخ خودکار همه‌ی گروه‌ها", "adm:gq:0"),
            ("✅ مورد اعتماد", "approve معاف", "adm:ga:{cid}"),
            ("🛡 مدیران محدود", "promote دسترسی ادمین", "adm:gm:{cid}"),
            ("⚙️ دسترسی‌های پیش‌فرض مدیران", "promote دسترسی ادمین دیفالت default", "adm:gm:{cid}:def"),
            ("📒 کانال گزارش", "لاگ log مدیریت", "adm:glog:{cid}"),
            ("📋 کپی تنظیمات", "copy clone", "adm:gcp:{cid}"),
            ("🛡 پروفایل آماده", "راه‌اندازی سریع آزاد معمولی سخت‌گیر profile", "adm:gp:{cid}"),
            ("🧪 آزمایش قوانین", "تست test", "adm:gt:{cid}"),
            ("📜 تاریخچه‌ی تنظیمات", "history undo برگرداندن", "adm:gy:{cid}"),
            ("🐙 گیت‌هاب گروه", "github", "adm:ghg:{cid}")):
        add(label, "👥 گروه", words, target, "settings")
    add("👥 گروه‌ها", "⚙️ تنظیمات", "گروه group", "adm:gr", "settings")
    add("🐙 گیت‌هاب", "⚙️ تنظیمات", "github repo", "adm:gh", "settings")
    add("🧠 هوش مصنوعی", "⚙️ تنظیمات", "هوش مصنوعی AI مدل کلید api claude gemini سقف هزینه داکیومنت قوانین", "adm:ai", "settings")
    add("🔁 تعویض مدل هوش مصنوعی", "🧠 هوش مصنوعی", "AI مدل claude gemini openai پشتیبان اصلی", "adm:ai:sw", "settings")
    add("🔌 اتصال‌های هوش مصنوعی", "🧠 هوش مصنوعی", "AI کلید api claude gemini openai deepseek ollama", "adm:ai:cn", "ai_keys")
    add("📚 داکیومنت هوش مصنوعی", "🧠 هوش مصنوعی", "AI داکیومنت docs github", "adm:ai:kb", "settings")
    add("📜 قوانین هوش مصنوعی", "🧠 هوش مصنوعی", "AI قوانین rules", "adm:ai:rl", "settings")
    add("💰 سقف هزینه‌ی هوش مصنوعی", "🧠 هوش مصنوعی", "AI سقف هزینه بودجه budget قیمت", "adm:ai:$", "settings")
    add("⚡️ پاسخ‌های آماده", "⚙️ تنظیمات", "canned پاسخ آماده", "adm:cn", "support")
    add("🔒 دلیل‌های آماده‌ی بستن", "⚙️ تنظیمات", "close بستن تیکت دلیل رد حل شد", "adm:cr", "support")
    for key, d in TEXT_DEFS.items():
        add(f"✍️ {d.title}", "🎨 ظاهر › ✍️ متن‌ها", key, f"adm:tx:{key}", "settings")
    for key, d in BTN_DEFS.items():
        add(f"🔘 {d.title}", "🎨 ظاهر › 🔘 دکمه‌ها", f"{d.label} {key}", f"adm:ub:{key}", "settings")
    return out


_INDEX: list[Entry] | None = None


def index() -> list[Entry]:
    global _INDEX
    if _INDEX is None:
        _INDEX = _build()
    return _INDEX


def find(query: str, role: str | None) -> list[tuple[int, Entry]]:
    """(index position, entry) of the settings matching every word of the query; names before explanations."""
    words = norm(query).split()
    if not words or (len(words) == 1 and (words[0].isdecimal() or len(words[0]) < 2)):
        return []
    hits = []
    for i, e in enumerate(index()):
        if allowed(role, e.perm) and all(w in e.words for w in words):
            in_name = all(w in norm(e.label) for w in words)
            hits.append((0 if in_name else 1, i, e))
    hits.sort(key=lambda x: (x[0], x[1]))
    seen, out = set(), []
    for _, i, e in hits:                       # one button per screen and name
        if (e.label, e.target) not in seen:
            seen.add((e.label, e.target))
            out.append((i, e))
    return out[:LIMIT]


async def result_buttons(ctx: AppContext, query: str, role: str | None) -> list:
    """Buttons of the settings found; a group setting goes straight to the group when there is only one."""
    found = find(query, role)
    if not found:
        return []
    gids = [r["chat_id"] for r in await ctx.db.fetchall("SELECT chat_id FROM groups ORDER BY active DESC, title")]
    rows = []
    for i, e in found:
        if "{cid}" in e.target:
            if not gids:
                continue
            target = e.target.format(cid=gids[0]) if len(gids) == 1 else f"adm:sgp:{i}"
        else:
            target = e.target
        rows.append([ab(f"⚙️ {e.label} · {e.where}"[:60], target)])
    return rows


@router.callback_query(F.data.regexp(r"^adm:sgp:\d+$"))
async def cb_pick_group(cb: CallbackQuery, ctx: AppContext) -> None:
    """Which group? (a group setting found by the search, with several groups managed)"""
    i = int(cb.data.split(":")[2])
    entries = index()
    if i >= len(entries) or "{cid}" not in entries[i].target:
        return await cb.answer()
    e = entries[i]
    rows = [[ab(f"{'🟢' if g['active'] else '⚪️'} {g['title'] or g['chat_id']}", e.target.format(cid=g["chat_id"]))]
            for g in await ctx.db.fetchall("SELECT chat_id, title, active FROM groups ORDER BY active DESC, title")]
    rows = paged(rows, f"adm:sgp:{i}")
    rows.append([ab("🔙 بازگشت", "adm:sr:last")])
    await show(cb, f"⚙️ <b>{esc(e.label)}</b>\nبرای کدام گروه؟", kb(*rows))
