"""General settings, bot profile, premium-emoji id tool."""
from __future__ import annotations

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import all_custom_emoji, esc
from ...core.utils import ascii_digits
from .categories import SETTINGS, cat_screen
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-settings"), "settings")


def back_cat(key: str) -> str:
    return f"adm:c:{SETTINGS[key][0]}"


@router.callback_query(F.data == "adm:st")
async def cb_st(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    await cat_screen(cb, ctx, role, "sys")


@router.callback_query(F.data.startswith("adm:st:t:"))
async def cb_toggle(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    key = cb.data.split(":")[3]
    spec = SETTINGS.get(key)
    if spec and spec[1] == "toggle":
        await ctx.settings.toggle(key)
    elif spec and spec[1] == "cycle":
        opts = list(spec[3])
        cur = ctx.settings.get(key)
        await ctx.settings.set(key, opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else opts[0])
    else:
        return
    await ctx.audit(cb.from_user.id, "setting", f"{key}={ctx.settings.get(key)}")
    await cat_screen(cb, ctx, role, spec[0])


@router.callback_query(F.data.startswith("adm:st:n:"))
async def cb_num(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    key = cb.data.split(":")[3]
    if key not in SETTINGS:
        return
    _, _, label, (lo, hi) = SETTINGS[key]
    await ask(cb, state, "st_num", f"{label}\nمقدار فعلی: <b>{ctx.settings.get(key)}</b>\n\n"
              f"عدد جدید را بفرستید ({lo} تا {hi}).", back_cat(key), key=key)


@on_input("st_num")
async def in_num(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    role = await ctx.role_of(msg.from_user.id)
    _, _, _, (lo, hi) = SETTINGS[d["key"]]
    t = ascii_digits((msg.text or "").strip())
    if t.isdigit() and lo <= int(t) <= hi:
        await ctx.settings.set(d["key"], int(t))
        await ctx.audit(msg.from_user.id, "setting", f"{d['key']}={t}")
    else:
        await flash(msg, f"⚠️ یک عدد بین {lo} تا {hi} بفرستید.")
    await cat_screen(msg, ctx, role, SETTINGS[d["key"]][0])


@router.callback_query(F.data == "adm:st:tz")
async def cb_tz(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "st_tz", f"🕒 منطقه‌ی زمانی فعلی: <code>{esc(ctx.tz.key)}</code>\n"
              "نام منطقه‌ی جدید را بفرستید، مثلاً <code>Asia/Tehran</code>.", "adm:c:sys")


@on_input("st_tz")
async def in_tz(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    name = (msg.text or "").strip()
    try:
        ZoneInfo(name)
        await ctx.settings.set("timezone", name)
    except (ZoneInfoNotFoundError, ValueError):
        await flash(msg, "⚠️ منطقه‌ی زمانی نامعتبر است (مثال: Asia/Tehran).")
    await cat_screen(msg, ctx, await ctx.role_of(msg.from_user.id), "sys")


# ---------------- bot profile (per language: Telegram shows each client its own) ----------------
async def profile_screen(event, ctx: AppContext) -> None:
    bot = event.bot
    lines = ["🤖 <b>پروفایل ربات</b>", "<i>تلگرام به هر کاربر نسخه‌ی زبان خودش را نشان می‌دهد.</i>"]
    for code, label in (("fa", "🇮🇷 پیش‌فرض / فارسی"), ("en", "🇬🇧 English")):
        lc = code if code != "fa" else None
        name = (await bot.get_my_name(language_code=lc)).name
        about = (await bot.get_my_short_description(language_code=lc)).short_description
        desc = (await bot.get_my_description(language_code=lc)).description
        lines += ["", f"<b>{label}</b>", f"نام: {esc(name) or '—'}", f"درباره (About): {esc(about) or '—'}",
                  f"توضیحات (Description): {esc(desc) or '—'}"]
    await show(event, "\n".join(lines), kb(
        [ab("✏️ نام", "adm:bp:name"), ab("🇬🇧 Name", "adm:bp:name:en")],
        [ab("✏️ درباره", "adm:bp:about"), ab("🇬🇧 About", "adm:bp:about:en")],
        [ab("✏️ توضیحات", "adm:bp:desc"), ab("🇬🇧 Description", "adm:bp:desc:en")],
        [ab("🔙 بازگشت", "adm:c:look")]))


@router.callback_query(F.data == "adm:bp")
async def cb_bp(cb: CallbackQuery, ctx: AppContext) -> None:
    await profile_screen(cb, ctx)


_LIMITS = {"name": 64, "about": 120, "desc": 512}


@router.callback_query(F.data.regexp(r"^adm:bp:(name|about|desc)(:en)?$"))
async def cb_bp_edit(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    field, lang = parts[2], ("en" if len(parts) > 3 else "fa")
    await ask(cb, state, "bp_edit", f"✏️ مقدار جدید ({'انگلیسی' if lang == 'en' else 'فارسی/پیش‌فرض'}) را بفرستید "
              f"(حداکثر {_LIMITS[field]} نویسه).\nبرای پاک کردن، یک نقطه «.» بفرستید.", "adm:bp", field=field, lang=lang)


@on_input("bp_edit")
async def in_bp(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    val = (msg.text or "").strip()
    val = "" if val == "." else val
    lc = "en" if d.get("lang") == "en" else None
    if len(val) > _LIMITS[d["field"]]:
        await flash(msg, "⚠️ متن بلندتر از حد مجاز است.")
    else:
        try:
            bot = msg.bot
            if d["field"] == "name":
                await bot.set_my_name(val, language_code=lc)
            elif d["field"] == "about":
                await bot.set_my_short_description(val, language_code=lc)
            else:
                await bot.set_my_description(val, language_code=lc)
        except TelegramBadRequest as e:
            await flash(msg, f"⚠️ تلگرام نپذیرفت: {esc(e.message)}")
    await profile_screen(msg, ctx)


# ---------------- premium emoji tool ----------------
@router.callback_query(F.data == "adm:emo")
async def cb_emo(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "emo_tool", "✨ هر پیامی که ایموجی پریمیوم دارد بفرستید تا شناسه‌ی آن‌ها را بدهم.",
              "adm:c:look")


@on_input("emo_tool")
async def in_emo(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    found = all_custom_emoji(msg)
    result = ("\n".join(f"{ch} → <code>{eid}</code>" for eid, ch in found) if found
              else "ایموجی پریمیوم پیدا نشد.")
    await ask(msg, state, "emo_tool", f"{result}\n\nپیام دیگری بفرستید یا انصراف بزنید.", "adm:c:look")
