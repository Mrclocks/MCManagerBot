"""Edit every message text the bot sends. The title line and the description are edited separately; the {variables}
a text understands are shown as tap-to-copy codes. Premium emoji and formatting are kept."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.texts import GROUPS, TEXT_DEFS
from ...core.htmlutil import esc, source_block, typed_html, var_lines
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-texts"), "settings")

PART_NAME = {"head": "تیتر", "body": "توضیحات", "all": "کل متن"}


@router.callback_query(F.data == "adm:tx")
async def cb_groups(cb: CallbackQuery, ctx: AppContext) -> None:
    present = [g for g in GROUPS if any(d.group == g for d in TEXT_DEFS.values())]
    rows = [[ab(GROUPS[g], f"adm:txg:{g}")] for g in present] + [[ab("🔙 بازگشت", "adm:c:look")]]
    await show(cb, "✍️ <b>متن‌های ربات</b>\nمتن همه‌ی پیام‌های ربات را می‌توانید تغییر دهید؛ تیتر و توضیحات هر پیام "
                   "جداگانه ویرایش می‌شود.\nبولد، لینک و ایموجی پریمیوم حفظ می‌شود.\n\n"
                   "<i>متن دکمه‌ها از بخش «دکمه‌ها» ویرایش می‌شود.</i>", kb(*rows))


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
        header += "\n\nمتغیرها (با لمس کپی می‌شوند):\n" + var_lines(d.variables)
    # show the text as the user will see it, separated by a rule
    sample = ctx.texts.get(key, **{k: f"‹{k}›" for k in d.variables})
    body = f"{header}\n\n──────────\n{sample}\n──────────"
    if len(body) > 3800:
        body = f"{header}\n\n(متن طولانی است؛ پیش‌نمایش نمایش داده نمی‌شود.)"
    base = f"adm:tx:{key}"
    _, desc = ctx.texts.parts(key)
    rows = [[ab("✏️ ویرایش تیتر", f"{base}:head"), ab("✏️ ویرایش توضیحات", f"{base}:body")]] if desc else []
    rows.append([ab("📝 ویرایش کل متن", f"{base}:edit")])
    if ctx.texts.is_custom(key):
        rows.append([ab("♻️ بازگشت به پیش‌فرض", f"{base}:reset")])
    rows.append([ab("🔙 بازگشت", f"adm:txg:{d.group}")])
    await show(event, body, kb(*rows))


def edit_prompt(ctx: AppContext, key: str, part: str) -> str:
    """The "send the new text" message: the {variables} come first, as copyable codes."""
    d = TEXT_DEFS[key]
    head, desc = ctx.texts.parts(key)
    lines = [f"✏️ <b>{PART_NAME[part]}</b> — {esc(d.title)}"]
    if d.variables:
        lines += ["", "شورت‌کدها (با لمس کپی می‌شوند و داخل متن کار می‌کنند):", var_lines(d.variables)]
    current = {"head": head, "body": desc}.get(part, ctx.texts.raw(key))
    block = source_block(current)
    if current and len(block) + sum(map(len, lines)) < 3300:
        lines += ["", "📋 متن فعلی (با لمس کپی می‌شود؛ ویرایش کنید و همان را بفرستید):", block]
    lines += ["", "متن جدید را بفرستید.", "<i>بولد، ایتالیک، لینک و ایموجی پریمیوم حفظ می‌شود؛ "
              "کد کپی‌شده‌ی بالا (مثل &lt;b&gt;...&lt;/b&gt;) هم همان قالب‌بندی را می‌سازد.</i>"]
    if part == "head":
        lines.append("<i>فقط خط اول پیام (تیتر) عوض می‌شود.</i>")
    elif part == "body":
        lines.append("<i>تیتر پیام دست‌نخورده می‌ماند.</i>")
    return "\n".join(lines)


async def ask_edit(cb: CallbackQuery, ctx: AppContext, state: FSMContext, key: str, part: str,
                   back: str | None = None, ret: str = "") -> None:
    """Ask for a new text (or only its title / description). `ret` = a menu list to return to afterwards."""
    await ask(cb, state, "tx_edit", edit_prompt(ctx, key, part), back or f"adm:tx:{key}", key=key, part=part, ret=ret)


@router.callback_query(F.data.regexp(r"^adm:tx:\w+(:\w+)?$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    key, action = parts[2], (parts[3] if len(parts) > 3 else "")
    if key not in TEXT_DEFS:
        return await cb_groups(cb, ctx)
    if action in ("edit", "head", "body"):
        return await ask_edit(cb, ctx, state, key, "all" if action == "edit" else action)
    if action == "reset":
        await ctx.texts.reset(key)
    await item_screen(cb, ctx, key)


@on_input("tx_edit")
async def in_edit(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    if not (msg.text or "").strip():
        await flash(msg, "⚠️ فقط متن (بدون عکس) بفرستید.")
    else:
        part = d.get("part", "all")
        if part == "all":
            await ctx.texts.set(d["key"], typed_html(msg))
        else:
            await ctx.texts.set_part(d["key"], part, typed_html(msg))
        await ctx.audit(msg.from_user.id, "text_edit", d["key"])
    if d.get("ret"):                              # opened from the menu editor: go back there
        from .menu_editor import list_screen
        return await list_screen(msg, ctx, int(d["ret"]) or None)
    await item_screen(msg, ctx, d["key"])
