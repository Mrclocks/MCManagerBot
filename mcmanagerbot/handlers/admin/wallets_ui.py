"""Wallet addresses shown to buyers."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc
from ...services.chains import CHAINS
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-wallets"), "wallets")    # owner only: payments go to these addresses

PRESETS = {"u": ("USDT (BEP20)", "bsc_usdt"), "r": ("USDT (TRC20)", "tron_usdt"),
           "g": ("Gram", ""), "t": ("TRON (TRX)", "")}


SCOPES = {
    "ads": ("👛 ولت‌های تبلیغات", "آدرس‌هایی که خریدار تبلیغ برای پرداخت می‌بیند."),
    "donate": ("💝 ولت‌های دونیت", "آدرس‌هایی که برای دونیت نمایش داده می‌شود."),
    "service": ("💳 ولت‌های پرداخت خدمات", "آدرس‌هایی که برای پرداخت خدمات نمایش داده می‌شود."),
}


def list_cb(scope: str) -> str:
    return "adm:wl" if scope == "ads" else f"adm:wls:{scope}"


async def screen(event, ctx: AppContext, scope: str = "ads") -> None:
    rows = await ctx.db.fetchall("SELECT * FROM wallets WHERE scope=? ORDER BY sort, id", (scope,))
    title, desc = SCOPES[scope]
    lines = [f"<b>{title}</b>", "", desc + " روی هر مورد بزنید تا ویرایش کنید."]
    if scope == "ads":
        if not rows:
            lines.append("\n⚠️ <i>هیچ ولتی ثبت نشده؛ تا ولت اضافه نکنید خرید ممکن نیست.</i>")
    else:
        active = [w for w in rows if w["enabled"]]
        lines.append("\n" + ("✅ از همین ولت‌ها استفاده می‌شود." if active else
                              "ℹ️ هنوز ولت اختصاصی تنظیم نشده؛ <b>به‌صورت پیش‌فرض از ولت‌های تبلیغات استفاده می‌شود</b>. "
                              "برای شخصی‌سازی یک ولت اضافه کنید."))
    buttons = [[ab(f"{'' if w['enabled'] else '🚫 '}{w['network']} — {w['address'][:6]}…{w['address'][-4:]}",
                   f"adm:wl:{w['id']}")] for w in rows]
    add_cb = "adm:wlnew" if scope == "ads" else f"adm:wlnew:{scope}"
    buttons += [[ab("➕ افزودن ولت", add_cb)], [ab("🔙 بازگشت", "adm:c:sell")]]
    await show(event, "\n".join(lines), kb(*buttons))


@router.callback_query(F.data == "adm:wl")
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    await screen(cb, ctx)


@router.callback_query(F.data.regexp(r"^adm:wls:(donate|service)$"))
async def cb_scope_list(cb: CallbackQuery, ctx: AppContext) -> None:
    await screen(cb, ctx, cb.data.split(":")[2])


async def item_screen(event, ctx: AppContext, wid: int) -> None:
    w = await ctx.db.fetchone("SELECT * FROM wallets WHERE id=?", (wid,))
    if not w:
        return await screen(event, ctx)
    scope = w["scope"]
    text = (f"👛 <b>{esc(w['network'])}</b>\n\nآدرس:\n<code>{esc(w['address'])}</code>\n"
            + (f"توضیح: {esc(w['label'])}\n" if w["label"] else "")
            + (f"\nتایید خودکار پرداخت: {CHAINS.get(w['chain'], '—')}" if scope == "ads" else "")
            + f"\nوضعیت: {'✅ فعال' if w['enabled'] else '🚫 غیرفعال'}")
    await show(event, text, kb(
        [ab("✏️ شبکه", f"adm:wl:{wid}:net"), ab("✏️ آدرس", f"adm:wl:{wid}:addr")],
        [ab("📝 توضیح", f"adm:wl:{wid}:label")]
        + ([ab("🤖 شبکه‌ی تایید خودکار", f"adm:wl:{wid}:chain")] if scope == "ads" else []),
        [ab("⬆️", f"adm:wl:{wid}:up"), ab("⬇️", f"adm:wl:{wid}:down"),
         ab("🚫 غیرفعال" if w["enabled"] else "✅ فعال", f"adm:wl:{wid}:toggle")],
        [ab("🗑 حذف", f"adm:wl:{wid}:del", "danger")], [ab("🔙 بازگشت", list_cb(scope))]))


async def _move(ctx: AppContext, wid: int, delta: int) -> None:
    scope = await ctx.db.scalar("SELECT scope FROM wallets WHERE id=?", (wid,), "ads")
    ids = [r["id"] for r in await ctx.db.fetchall("SELECT id FROM wallets WHERE scope=? ORDER BY sort, id", (scope,))]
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
    elif action == "chain":
        keys = list(CHAINS)
        cur = await ctx.db.scalar("SELECT chain FROM wallets WHERE id=?", (wid,), "")
        await ctx.db.execute("UPDATE wallets SET chain=? WHERE id=?", (keys[(keys.index(cur) + 1) % len(keys)], wid))
    elif action in ("up", "down"):
        await _move(ctx, wid, -1 if action == "up" else 1)
    elif action in ("net", "addr", "label"):
        prompts = {"net": "نام شبکه/ارز را بفرستید (مثلاً USDT (BEP20)).",
                   "addr": "آدرس جدید ولت را بفرستید.", "label": "توضیح کوتاه (یا یک نقطه «.» برای پاک کردن)."}
        return await ask(cb, state, "wl_edit", "✏️ " + prompts[action], back, id=wid, field=action)
    elif action == "del":
        return await show(cb, "🗑 این ولت حذف شود؟",
                          kb([ab("✅ بله", f"adm:wl:{wid}:delok", "danger"), ab("↩️ نه", back)]))
    elif action == "delok":
        scope = await ctx.db.scalar("SELECT scope FROM wallets WHERE id=?", (wid,), "ads")
        await ctx.db.execute("DELETE FROM wallets WHERE id=?", (wid,))
        await ctx.audit(cb.from_user.id, "wallet_del", str(wid))
        return await screen(cb, ctx, scope)
    await item_screen(cb, ctx, wid)


def valid_address(a: str) -> bool:
    return 16 <= len(a) <= 120 and " " not in a and "\n" not in a


@on_input("wl_edit")
async def in_edit(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    val = (msg.text or "").strip()
    col = {"net": "network", "addr": "address", "label": "label"}[d["field"]]
    if d["field"] == "label" and val == ".":
        val = ""
    if (d["field"] == "addr" and not valid_address(val)) or (d["field"] == "net" and not val):
        await flash(msg, "⚠️ مقدار نامعتبر.")
    else:
        await ctx.db.execute(f"UPDATE wallets SET {col}=? WHERE id=?", (val[:200], d["id"]))
        await ctx.audit(msg.from_user.id, "wallet_edit", f"{d['id']}.{col}")
    await item_screen(msg, ctx, d["id"])


@router.callback_query(F.data.regexp(r"^adm:wlnew(:(donate|service))?$"))
async def cb_new(cb: CallbackQuery, ctx: AppContext) -> None:
    scope = cb.data.split(":")[2] if cb.data.count(":") > 1 else "ads"
    sfx = "" if scope == "ads" else f":{scope}"
    await show(cb, "➕ شبکه/ارز ولت را انتخاب کنید:", kb(
        [ab(v[0], f"adm:wlk:{k}{sfx}") for k, v in list(PRESETS.items())[:2]],
        [ab(v[0], f"adm:wlk:{k}{sfx}") for k, v in list(PRESETS.items())[2:]],
        [ab("✏️ شبکه‌ی دیگر", f"adm:wlk:x{sfx}")], [ab("🔙 بازگشت", list_cb(scope))]))


@router.callback_query(F.data.startswith("adm:wlk:"))
async def cb_kind(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    k, scope = parts[2], (parts[3] if len(parts) > 3 else "ads")
    back = list_cb(scope)
    if k in PRESETS:
        await ask(cb, state, "wl_new_addr", f"👛 آدرس ولت <b>{PRESETS[k][0]}</b> را بفرستید.", back,
                  network=PRESETS[k][0], chain=PRESETS[k][1], scope=scope)
    else:
        await ask(cb, state, "wl_new_net", "✏️ نام شبکه/ارز را بفرستید.", back, scope=scope)


@on_input("wl_new_net")
async def in_new_net(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    scope = d.get("scope", "ads")
    net = (msg.text or "").strip()[:40]
    if not net:
        await flash(msg, "⚠️ نام خالی است.")
        return await screen(msg, ctx, scope)
    await ask(msg, state, "wl_new_addr", f"👛 آدرس ولت <b>{esc(net)}</b> را بفرستید.", list_cb(scope),
              network=net, scope=scope)


@on_input("wl_new_addr")
async def in_new_addr(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    scope = d.get("scope", "ads")
    addr = (msg.text or "").strip()
    if not valid_address(addr):
        await flash(msg, "⚠️ آدرس نامعتبر است. دوباره از «➕ افزودن ولت» شروع کنید.")
        return await screen(msg, ctx, scope)
    last = await ctx.db.scalar("SELECT MAX(sort) FROM wallets WHERE scope=?", (scope,), 0)
    wid = await ctx.db.execute("INSERT INTO wallets(network, address, sort, chain, scope) VALUES(?,?,?,?,?)",
                               (d["network"], addr, last + 10, d.get("chain", "") if scope == "ads" else "", scope))
    await ctx.audit(msg.from_user.id, "wallet_add", f"{scope}:{d['network']}")
    await item_screen(msg, ctx, wid)
