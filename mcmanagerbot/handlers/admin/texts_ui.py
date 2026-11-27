"""Edit every message text the bot sends."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.texts import GROUPS, TEXT_DEFS
from ...core.htmlutil import esc
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-texts"), "settings")


@router.callback_query(F.data == "adm:tx")
async def cb_groups(cb: CallbackQuery, ctx: AppContext) -> None:
    present = [g for g in GROUPS if any(d.group == g for d in TEXT_DEFS.values())]
    rows = [[ab(GROUPS[g], f"adm:txg:{g}")] for g in present] + [[ab("🔙 بازگشت", "adm:c:look")]]
    await show(cb, "✍️ <b>متن‌های ربات</b>\nمتن همه‌ی پیام‌ها را می‌توانید تغییر دهید؛ "
                   "قالب‌بندی (بولد، لینک، ایموجی پریمیوم) حفظ می‌شود.", kb(*rows))


@router.callback_query(F.data.startswith("adm:txg:"))
async def cb_group(cb: CallbackQuery, ctx: AppContext) -> None:
    g = cb.data.split(":")[2]
    rows = [[ab(("✏️ " if ctx.texts.is_custom(d.key) else "") + d.title, f"adm:tx:{d.key}")]
            for d in TEXT_DEFS.values() if d.group == g]
    rows.append([ab("🔙 بازگشت", "adm:tx")])
    await show(cb, f"{GROUPS.get(g, g)}\nیک متن را انتخاب کنید (✏️ = ویرایش‌شده):", kb(*rows))


async def item_screen(event, ctx: AppContext, key: str) -> None:
    d = TEXT_DEFS[key]
    header = f"✍️ <b>{esc(d.title)}</b>"
    if d.variables:
        header += "\nمتغیرها: " + "، ".join(f"<code>{{{k}}}</code> ({esc(v)})" for k, v in d.variables.items())
    # show the text as the user will see it, separated by a rule
    sample = ctx.texts.get(key, **{k: f"‹{k}›" for k in d.variables})
    body = f"{header}\n\n──────────\n{sample}\n──────────"
    if len(body) > 3800:
        body = f"{header}\n\n(متن طولانی است؛ پیش‌نمایش نمایش داده نمی‌شود.)"
    base = f"adm:tx:{key}"
    rows = [[ab("✏️ ویرایش این متن", f"{base}:edit")]]
    if ctx.texts.is_custom(key):
        rows.append([ab("♻️ بازگشت به پیش‌فرض", f"{base}:reset")])
    rows.append([ab("🔙 بازگشت", f"adm:txg:{d.group}")])
    await show(event, body, kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:tx:\w+(:\w+)?$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    key, action = parts[2], (parts[3] if len(parts) > 3 else "")
    if key not in TEXT_DEFS:
        return await cb_groups(cb, ctx)
    if action == "edit":
        d = TEXT_DEFS[key]
        hint = ("\nمی‌توانید از این متغیرها استفاده کنید: " + " ".join(f"{{{k}}}" for k in d.variables)) if d.variables else ""
        return await ask(cb, state, "tx_edit", f"✏️ متن جدید را بفرستید.{hint}\n"
                         "<i>بولد، ایتالیک، لینک و ایموجی پریمیوم حفظ می‌شود.</i>", f"adm:tx:{key}", key=key)
    if action == "reset":
        await ctx.texts.reset(key)
    await item_screen(cb, ctx, key)


@on_input("tx_edit")
async def in_edit(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    if not (msg.text or "").strip():
        await flash(msg, "⚠️ فقط متن (بدون عکس) بفرستید.")
    else:
        await ctx.texts.set(d["key"], msg.html_text)
        await ctx.audit(msg.from_user.id, "text_edit", d["key"])
    await item_screen(msg, ctx, d["key"])
