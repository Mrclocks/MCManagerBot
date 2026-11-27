"""Edit label / colour / premium-emoji icon of every inline button the bot uses."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core import i18n
from ...core.buttons import BTN_DEFS, GROUPS, STYLE_ICON, STYLE_NAME, next_style
from ...core.htmlutil import esc, first_custom_emoji
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-buttons"), "settings")


@router.callback_query(F.data == "adm:ub")
async def cb_groups(cb: CallbackQuery, ctx: AppContext) -> None:
    present = [g for g in GROUPS if any(d.group == g for d in BTN_DEFS.values())]
    rows = [[ab(GROUPS[g], f"adm:ubg:{g}")] for g in present]
    rows.append([ab("🔙 بازگشت", "adm:c:look")])
    await show(cb, "🔘 <b>دکمه‌های ربات</b>\nمتن، رنگ و ایموجی پریمیوم هر دکمه‌ای را که ربات روی پیام‌ها می‌گذارد "
                   "تغییر دهید.\n\n<i>تلگرام فقط ۴ حالت رنگ می‌دهد: پیش‌فرض، آبی، سبز، قرمز.</i>", kb(*rows))


@router.callback_query(F.data.startswith("adm:ubg:"))
async def cb_group(cb: CallbackQuery, ctx: AppContext) -> None:
    g = cb.data.split(":")[2]
    rows = []
    for d in BTN_DEFS.values():
        if d.group != g:
            continue
        mark = "✏️ " if ctx.buttons.is_custom(d.key) else ""
        rows.append([ab(f"{mark}{d.title}", f"adm:ub:{d.key}")])
    rows.append([ab("🔙 بازگشت", "adm:ub")])
    await show(cb, f"{GROUPS.get(g, g)}\nیک دکمه را انتخاب کنید (✏️ = شخصی‌سازی شده):", kb(*rows))


async def item_screen(event, ctx: AppContext, key: str) -> None:
    d = BTN_DEFS[key]
    b = ctx.buttons
    text = (f"🔘 <b>{esc(d.title)}</b>\n"
            f"🇮🇷 متن فارسی: {esc(b.label(key, 'fa'))}\n"
            f"🇬🇧 متن انگلیسی: {esc(b.label(key, 'en'))}\n"
            f"رنگ: {STYLE_ICON[b.style(key)]} {STYLE_NAME[b.style(key)]}\n"
            f"ایموجی پریمیوم: {'✅' if b.emoji(key) else '—'}\n\n"
            "پیش‌نمایش دکمه 👇")
    base = f"adm:ub:{key}"
    with i18n.lang_ctx("fa"):
        preview_fa = b.make(key, "adm:noop")
    with i18n.lang_ctx("en"):
        preview_en = b.make(key, "adm:noop")
    rows = [
        [preview_fa, preview_en],
        [ab("✏️ متن فارسی", f"{base}:label"), ab("🇬🇧 متن انگلیسی", f"{base}:label_en")],
        [ab(f"🎨 رنگ: {STYLE_ICON[b.style(key)]}", f"{base}:style")],
        [ab("✨ ایموجی پریمیوم", f"{base}:emoji")] + ([ab("🧹 حذف ایموجی", f"{base}:noemoji")] if b.emoji(key) else []),
    ]
    if b.is_custom(key):
        rows.append([ab("♻️ بازگشت به پیش‌فرض", f"{base}:reset")])
    rows.append([ab("🔙 بازگشت", f"adm:ubg:{d.group}")])
    await show(event, text, kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ub:\w+$|^adm:ub:\w+:\w+$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    key, action = parts[2], (parts[3] if len(parts) > 3 else "")
    if key not in BTN_DEFS:
        return await cb_groups(cb, ctx)
    back = f"adm:ub:{key}"
    if action == "style":
        await ctx.buttons.set_style(key, next_style(ctx.buttons.style(key)))
    elif action == "noemoji":
        await ctx.buttons.set_emoji(key, None)
    elif action == "reset":
        await ctx.buttons.reset(key)
    elif action in ("label", "label_en"):
        lang = "en" if action == "label_en" else "fa"
        return await ask(cb, state, "ub_label", f"✏️ متن جدید دکمه ({'انگلیسی' if lang == 'en' else 'فارسی'}) را بفرستید.\n"
                         "<i>اگر ایموجی پریمیوم هم بگذارید به‌عنوان آیکون ثبت می‌شود (آیکون برای هر دو زبان مشترک است).</i>",
                         back, key=key, lang=lang)
    elif action == "emoji":
        return await ask(cb, state, "ub_emoji", "✨ یک پیام حاوی ایموجی پریمیوم بفرستید.", back, key=key)
    await item_screen(cb, ctx, key)


@on_input("ub_label")
async def in_label(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    text = (msg.text or "").strip()
    emo = first_custom_emoji(msg)
    if emo:
        text = text.replace(emo[1], "", 1).strip()
        await ctx.buttons.set_emoji(d["key"], emo[0])
    if text:
        await ctx.buttons.set_label(d["key"], text[:60], d.get("lang", "fa"))
    else:
        await flash(msg, "⚠️ متن خالی است.")
    await item_screen(msg, ctx, d["key"])


@on_input("ub_emoji")
async def in_emoji(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    emo = first_custom_emoji(msg)
    if emo:
        await ctx.buttons.set_emoji(d["key"], emo[0])
    else:
        await flash(msg, "⚠️ ایموجی پریمیوم پیدا نشد.")
    await item_screen(msg, ctx, d["key"])
