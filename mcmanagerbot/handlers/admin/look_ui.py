"""🎨 Appearance, by section: everything a user sees in one part of the bot - its main-menu button, its texts and its
buttons - on one screen. Texts and buttons that are rarely changed (errors, "switched off", "too many"...) wait under
"⚠️ system messages" so the section screen only shows what is usually edited."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery

from ...context import AppContext
from ...core.buttons import BTN_DEFS
from ...core.texts import TEXT_DEFS
from ...ui import ab, kb, show
from .guards import guard

router = guard(Router(name="admin-look"), "settings")

# section -> (title, main-menu item kind or None, text groups, extra text keys, button groups)
SECTIONS: dict[str, tuple] = {
    "home": ("🏠 خوش‌آمد و عمومی", None, (), ("start", "help", "menu_title", "maintenance", "banned", "menu_gone",
                                             "unknown"), ("nav",)),
    "feature": ("💡 درخواست فیچر", "feature", ("feature",), (), ("cats",)),
    "bug": ("🐞 گزارش باگ", "bug", ("bug",), (), ("cats",)),
    "pm": ("✉️ پیام شخصی", "pm", ("pm",), (), ()),
    "mine": ("📨 گفتگوها و «پیام‌های من»", "mine", ("tickets",), ("my_tickets_title", "my_tickets_empty"),
             ("tickets",)),
    "donate": ("💝 دونیت", "donate", ("pay_dn",), (), ("pay_dn",)),
    "payreq": ("🧾 درخواست پرداخت", None, ("pay_rq",), (), ("pay_rq",)),
    "join": ("📣 عضویت اجباری", None, ("join",), (), ("join",)),
    "group": ("👥 مدیریت گروه", None, ("group",), (), ("group",)),
    "github": ("🐙 اعلان‌های گیت‌هاب", None, ("github",), (), ("github",)),
}
# sections that live in their own part of the panel, not in 🎨 appearance (section -> where "back" leads)
OWN_PLACE = {"group": "adm:gr", "github": "adm:gh"}
_SYSTEM_STAGES = ("_off", "_too_many", "_gone", "_receipt_bad", "_bad_amount", "_cancelled", "_expired")
_SYSTEM_KEYS = {"g_admins_only", "g_need_right", "g_bot_right", "g_protected", "g_no_rules", "g_bots_locked", "maintenance", "banned", "menu_gone", "unknown", "ticket_bad", "ticket_gone", "ticket_wait",
                "my_tickets_empty", "force_join_missing"}


def is_system(key: str) -> bool:
    """A text that is rarely edited: errors, limits, "switched off", "no longer available"..."""
    return key in _SYSTEM_KEYS or key.endswith(_SYSTEM_STAGES)


# the order a user meets a section's messages in
_FLOW = ("intro", "ask_amount", "prompt", "request", "open", "sent", "ask_receipt", "receipt_received", "reply",
         "approved", "closed", "rejected")


def _flow_pos(key: str) -> int:
    stage = key.split("_", 1)[1] if "_" in key else key
    return _FLOW.index(stage) if stage in _FLOW else len(_FLOW)


def section_texts(sec: str) -> list[str]:
    _, _, groups, extra, _ = SECTIONS[sec]
    keys = [k for k in extra if k in TEXT_DEFS]
    grouped = [k for k, d in TEXT_DEFS.items() if d.group in groups and k not in keys]
    return keys + sorted(grouped, key=_flow_pos)                 # sorted() keeps the registered order for equals


def section_buttons(sec: str) -> list[str]:
    groups = SECTIONS[sec][4]
    return [k for k, d in BTN_DEFS.items() if d.group in groups]


def section_of_text(key: str) -> str:
    return next((s for s in SECTIONS if key in section_texts(s)), "home")


def section_of_button(key: str) -> str:
    return next((s for s in SECTIONS if key in section_buttons(s)), "home")


def text_back(key: str) -> str:
    """Where "back" from a text's screen leads: its section (or that section's system messages)."""
    return f"adm:lk:{section_of_text(key)}" + (":s" if is_system(key) else "")


def button_back(key: str) -> str:
    return f"adm:lk:{section_of_button(key)}"


def section_of_group(group: str) -> str:
    """Old "texts / buttons by group" links land on the section that holds that group."""
    return next((s for s, spec in SECTIONS.items() if group in spec[2] or group in spec[4]), "home")


async def look_screen(event, ctx: AppContext) -> None:
    secs = [ab(spec[0], f"adm:lk:{s}") for s, spec in SECTIONS.items() if s not in OWN_PLACE]
    rows = [[ab("🧩 منوی اصلی و زیرمنوها", "adm:menu:0")]]
    rows += [secs[i:i + 2] for i in range(0, len(secs), 2)]
    rows += [[ab("🤖 پروفایل ربات", "adm:bp")], [ab("🔙 بازگشت", "adm:set")]]
    await show(event, "🎨 <b>ظاهر ربات</b>\n"
                      "هر بخش، دکمه‌ی منو، متن‌ها و دکمه‌های همان بخش را یک‌جا دارد.\n"
                      "ایموجی پریمیوم در همه‌ی متن‌ها و دکمه‌ها پشتیبانی می‌شود.\n\n"
                      "🧩 <b>منوی اصلی و زیرمنوها</b> — ترتیب، چیدمان و اضافه/حذف دکمه‌های منو\n"
                      "🤖 <b>پروفایل ربات</b> — نام و توضیحات ربات در تلگرام", kb(*rows))


def _mark(custom: bool) -> str:
    return "✏️ " if custom else ""


async def section_screen(event, ctx: AppContext, sec: str, system: bool = False) -> None:
    title, menu_kind, *_ = SECTIONS[sec]
    texts = [k for k in section_texts(sec) if is_system(k) == system]
    rows = []
    if menu_kind and not system:
        item = await ctx.db.fetchone("SELECT id, title FROM menu_items WHERE kind=? ORDER BY system DESC, id LIMIT 1",
                                     (menu_kind,))
        if item:
            rows.append([ab("🧩 دکمه‌ی منوی اصلی", f"adm:mi:{item['id']}")])
    rows += [[ab(f"{_mark(ctx.texts.is_custom(k))}✍️ {TEXT_DEFS[k].title}", f"adm:tx:{k}")] for k in texts]
    if not system:
        rows += [[ab(f"{_mark(ctx.buttons.is_custom(k))}🔘 {BTN_DEFS[k].title}", f"adm:ub:{k}")]
                 for k in section_buttons(sec)]
        n = sum(is_system(k) for k in section_texts(sec))
        if n:
            rows.append([ab(f"⚠️ پیام‌های سیستمی ({n})", f"adm:lk:{sec}:s")])
    rows.append([ab("🔙 بازگشت", f"adm:lk:{sec}" if system else OWN_PLACE.get(sec, "adm:c:look"))])
    head = f"{title}" + (" — ⚠️ پیام‌های سیستمی" if system else "")
    note = ("پیام‌های خطا، محدودیت و حالت‌های خاص؛ معمولاً نیازی به تغییر ندارند." if system else
            "✍️ = متن پیام  •  🔘 = دکمه  •  ✏️ = ویرایش‌شده")
    await show(event, f"🎨 <b>{head}</b>\n{note}", kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:lk:\w+(:s)?$"))
async def cb_section(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    if parts[2] not in SECTIONS:
        return await look_screen(cb, ctx)
    await section_screen(cb, ctx, parts[2], len(parts) > 3)
