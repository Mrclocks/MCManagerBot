"""Wallet addresses shown for donations and offered for payment requests (owner only: the money goes there)."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import admin_html, as_html, esc, plain
from ...ui import ab, flash, kb, paged, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-wallets"), "wallets")

PRESETS = {"u": "USDT (BEP20)", "r": "TRON (TRC20)", "g": "TON", "b": "BTC"}
FIELDS = {"net": "network", "addr": "address", "label": "label"}
PROMPTS = {"net": "نام شبکه/ارز را بفرستید (مثلاً USDT (BEP20)).", "addr": "آدرس جدید ولت را بفرستید.",
           "label": "توضیح کوتاه (یا یک نقطه «.» برای پاک کردن)."}


def valid_address(a: str) -> bool:
    return 16 <= len(a) <= 120 and " " not in a and "\n" not in a


def short(address: str) -> str:
    return f"{address[:6]}…{address[-4:]}"


async def screen(event, ctx: AppContext) -> None:
    rows = await ctx.db.fetchall("SELECT * FROM wallets ORDER BY sort, id")
    lines = ["👛 <b>ولت‌ها</b>", "", "آدرس‌هایی که برای دونیت نمایش داده می‌شود و در درخواست پرداخت قابل انتخاب است. "
             "روی هر مورد بزنید تا ویرایش کنید."]
    if not any(w["enabled"] for w in rows):
        lines.append("\n⚠️ <i>هیچ ولت فعالی نیست؛ تا ولت اضافه نکنید دونیت ممکن نیست.</i>")
    buttons = [[ab(f"{'' if w['enabled'] else '🚫 '}{plain(as_html(w['network']))} — {short(w['address'])}", f"adm:wl:{w['id']}")]
               for w in rows]
    buttons = paged(buttons, "adm:wl")
    buttons += [[ab("➕ افزودن ولت", "adm:wlnew")], [ab("🔙 بازگشت", "adm:c:pay")]]
    await show(event, "\n".join(lines), kb(*buttons))


@router.callback_query(F.data == "adm:wl")
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    await screen(cb, ctx)


async def item_screen(event, ctx: AppContext, wid: int) -> None:
    w = await ctx.db.fetchone("SELECT * FROM wallets WHERE id=?", (wid,))
    if not w:
        return await screen(event, ctx)
    text = (f"👛 <b>{as_html(w['network'])}</b>\n\nآدرس:\n<code>{esc(w['address'])}</code>\n"
            + (f"توضیح: {as_html(w['label'])}\n" if w["label"] else "")
            + f"\nوضعیت: {'✅ فعال' if w['enabled'] else '🚫 غیرفعال'}")
    await show(event, text, kb(
        [ab("✏️ شبکه", f"adm:wl:{wid}:net"), ab("✏️ آدرس", f"adm:wl:{wid}:addr")],
        [ab("📝 توضیح", f"adm:wl:{wid}:label")],
        [ab("⬆️", f"adm:wl:{wid}:up"), ab("⬇️", f"adm:wl:{wid}:down"),
         ab("🚫 غیرفعال" if w["enabled"] else "✅ فعال", f"adm:wl:{wid}:toggle")],
        [ab("🗑 حذف", f"adm:wl:{wid}:del")], [ab("🔙 بازگشت", "adm:wl")]))


async def _move(ctx: AppContext, wid: int, delta: int) -> None:
    ids = [r["id"] for r in await ctx.db.fetchall("SELECT id FROM wallets ORDER BY sort, id")]
    i = ids.index(wid)
    j = i + delta
    if 0 <= j < len(ids):
        ids[i], ids[j] = ids[j], ids[i]
        await ctx.db.batch([("UPDATE wallets SET sort=? WHERE id=?", (n * 10, x)) for n, x in enumerate(ids)])


@router.callback_query(F.data.regexp(r"^adm:wl:\d+(:\w+)?$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    wid, action = int(parts[2]), (parts[3] if len(parts) > 3 else "")
    if not await ctx.db.scalar("SELECT 1 FROM wallets WHERE id=?", (wid,)):
        return await screen(cb, ctx)
    back = f"adm:wl:{wid}"
    if action == "toggle":
        await ctx.db.execute("UPDATE wallets SET enabled=1-enabled WHERE id=?", (wid,))
        await ctx.audit(cb.from_user.id, "wallet_toggle", str(wid))
    elif action in ("up", "down"):
        await _move(ctx, wid, -1 if action == "up" else 1)
    elif action in FIELDS:
        return await ask(cb, state, "wl_edit", "✏️ " + PROMPTS[action], back, id=wid, field=action)
    elif action == "del":
        return await show(cb, "🗑 این ولت حذف شود؟",
                          kb([ab("✅ بله، حذف شود", f"adm:wl:{wid}:delok"), ab("↩️ نه", back)]))
    elif action == "delok":
        await ctx.db.execute("DELETE FROM wallets WHERE id=?", (wid,))
        await ctx.audit(cb.from_user.id, "wallet_del", str(wid))
        return await screen(cb, ctx)
    await item_screen(cb, ctx, wid)


@on_input("wl_edit")
async def in_edit(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    val = (msg.text or "").strip()
    field = d["field"]
    if field == "label" and val == ".":
        val = ""
    elif field in ("net", "label") and val:
        val = admin_html(msg, 100)            # formatting and premium emoji are kept
    if (field == "addr" and not valid_address(val)) or (field == "net" and not val):
        await flash(msg, "⚠️ مقدار نامعتبر.")
    else:
        # the column comes from the fixed FIELDS table, never from the message
        await ctx.db.execute(f"UPDATE wallets SET {FIELDS[field]}=? WHERE id=?", (val[:1000], d["id"]))
        await ctx.audit(msg.from_user.id, "wallet_edit", f"{d['id']}.{FIELDS[field]}")
    await item_screen(msg, ctx, d["id"])


@router.callback_query(F.data == "adm:wlnew")
async def cb_new(cb: CallbackQuery, ctx: AppContext) -> None:
    keys = list(PRESETS)
    await show(cb, "➕ شبکه/ارز ولت را انتخاب کنید:", kb(
        [ab(PRESETS[k], f"adm:wlk:{k}") for k in keys[:2]], [ab(PRESETS[k], f"adm:wlk:{k}") for k in keys[2:]],
        [ab("✏️ شبکه‌ی دیگر", "adm:wlk:x")], [ab("🔙 بازگشت", "adm:wl")]))


@router.callback_query(F.data.startswith("adm:wlk:"))
async def cb_kind(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    k = cb.data.split(":")[2]
    if k in PRESETS:
        await ask(cb, state, "wl_new_addr", f"👛 آدرس ولت <b>{PRESETS[k]}</b> را بفرستید.", "adm:wlnew",
                  network=PRESETS[k])
    else:
        await ask(cb, state, "wl_new_net", "✏️ نام شبکه/ارز را بفرستید.", "adm:wlnew")


@on_input("wl_new_net")
async def in_new_net(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    if not (msg.text or "").strip():
        await flash(msg, "⚠️ نام خالی است.")
        return await screen(msg, ctx)
    net = admin_html(msg, 40)
    await ask(msg, state, "wl_new_addr", f"👛 آدرس ولت <b>{net}</b> را بفرستید.", "adm:wlnew", network=net)


@on_input("wl_new_addr")
async def in_new_addr(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    addr = (msg.text or "").strip()
    if not valid_address(addr):
        await flash(msg, "⚠️ آدرس نامعتبر است. دوباره از «➕ افزودن ولت» شروع کنید.")
        return await screen(msg, ctx)
    last = await ctx.db.scalar("SELECT MAX(sort) FROM wallets", default=0)
    wid = await ctx.db.execute("INSERT INTO wallets(network, address, sort) VALUES(?,?,?)",
                               (d["network"], addr, last + 10))
    await ctx.audit(msg.from_user.id, "wallet_add", d["network"])
    await item_screen(msg, ctx, wid)
