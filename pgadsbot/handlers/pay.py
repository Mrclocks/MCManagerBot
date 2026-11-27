"""User side of free payments: donate, service payment, and paying a request an admin sent from support."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from ..context import AppContext
from ..core.htmlutil import plain
from ..core.utils import fmt_usd, parse_number
from ..services import payreq
from ..ui import flash, kb, show

router = Router(name="pay")

MENU_KIND = {"donate": "donate", "service": "pay_service"}      # payment kind -> menu_items.kind
DONATE_PRESETS = (5, 10, 25, 50)
MAX_OPEN = 3


class Pay(StatesGroup):
    amount = State()
    note = State()
    receipt = State()


def home_row(ctx: AppContext):
    return [ctx.buttons.make("home", "menu:home")]


def bounds(ctx: AppContext) -> tuple[int, int]:
    return ctx.settings.get("pay_min_amount"), payreq.MAX_AMOUNT


async def enabled(ctx: AppContext, kind: str) -> bool:
    return bool(await ctx.db.scalar("SELECT 1 FROM menu_items WHERE kind=? AND enabled=1 LIMIT 1", (MENU_KIND[kind],)))


@router.callback_query(F.data.regexp(r"^pay:open:(donate|service)$"))
async def cb_open(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    kind = cb.data.split(":")[2]
    uid = cb.from_user.id
    if not await enabled(ctx, kind) or not await payreq.wallets_for(ctx, kind):
        return await show(cb, payreq.t(ctx, kind, "off"), kb(home_row(ctx)))
    n = await payreq.open_count(ctx, uid, kind)
    if n >= MAX_OPEN:
        return await show(cb, payreq.t(ctx, kind, "too_many", count=n), kb(home_row(ctx)))
    lo, _ = bounds(ctx)
    rows = []
    if kind == "donate":
        buttons = [ctx.buttons.make("dn_amount", f"pay:amt:{a}", amount=fmt_usd(a)) for a in DONATE_PRESETS if a >= lo]
        rows += [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append(home_row(ctx))
    await state.set_state(Pay.amount)
    await state.set_data({"kind": kind})
    await show(cb, payreq.t(ctx, kind, "intro", min=lo), kb(*rows))


@router.callback_query(F.data.regexp(r"^pay:amt:\d+$"))
async def cb_preset(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    """Quick donate amounts. Works even without conversation state (a stale button after a restart)."""
    amount = float(cb.data.split(":")[2])
    lo, hi = bounds(ctx)
    if not await enabled(ctx, "donate") or not await payreq.wallets_for(ctx, "donate"):
        await state.clear()
        return await show(cb, payreq.t(ctx, "donate", "off"), kb(home_row(ctx)))
    if not lo <= amount <= hi:
        return await cb.answer(plain(payreq.t(ctx, "donate", "bad_amount", min=lo, max=hi)), show_alert=True)
    if await payreq.open_count(ctx, cb.from_user.id, "donate") >= MAX_OPEN:
        await state.clear()
        return await show(cb, payreq.t(ctx, "donate", "too_many", count=MAX_OPEN), kb(home_row(ctx)))
    await state.clear()
    await make_request(cb, ctx, "donate", amount, "")


@router.message(Pay.amount)
async def got_amount(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    kind = (await state.get_data()).get("kind", "donate")
    v = parse_number(msg.text)
    lo, hi = bounds(ctx)
    if v is None or not lo <= v <= hi:
        return await flash(msg, payreq.t(ctx, kind, "bad_amount", min=lo, max=hi))
    await after_amount(msg, ctx, state, kind, v)


async def after_amount(event, ctx: AppContext, state: FSMContext, kind: str, amount: float) -> None:
    if kind == "service":                                   # ask what it is for
        await state.set_state(Pay.note)
        await state.set_data({"kind": kind, "amount": amount})
        return await show(event, payreq.t(ctx, "service", "ask_note"), kb(home_row(ctx)))
    await state.clear()
    await make_request(event, ctx, kind, amount, "")


@router.message(Pay.note)
async def got_note(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    d = await state.get_data()
    note = (msg.text or "").strip()
    if not note:
        return await flash(msg, payreq.t(ctx, "service", "ask_note"))
    await state.clear()
    await make_request(msg, ctx, d["kind"], d["amount"], "" if note == "-" else note[:200])


async def make_request(event, ctx: AppContext, kind: str, amount: float, note: str) -> None:
    rid = await payreq.create(ctx, kind, event.from_user.id, amount, note=note)
    await show_request(event, ctx, rid)


async def show_request(event, ctx: AppContext, rid: int) -> None:
    r = await payreq.get(ctx, rid)
    await show(event, await payreq.request_text(ctx, r), payreq.user_markup(ctx, r))


async def own(cb: CallbackQuery, ctx: AppContext, rid: int):
    r = await payreq.get(ctx, rid)
    if not r or r["user_id"] != cb.from_user.id:
        await show(cb, payreq.t(ctx, r["kind"] if r else "support", "gone"), kb(home_row(ctx)))
        return None
    return r


@router.callback_query(F.data.regexp(r"^pay:inv:\d+$"))
async def cb_invoice(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    rid = int(cb.data.split(":")[2])
    r = await own(cb, ctx, rid)
    if r and r["status"] in ("awaiting_payment", "awaiting_receipt", "rejected"):
        await show_request(cb, ctx, rid)
    elif r:
        await show(cb, payreq.t(ctx, r["kind"], "gone"), kb(home_row(ctx)))


@router.callback_query(F.data.regexp(r"^pay:paid:\d+$"))
async def cb_paid(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    rid = int(cb.data.split(":")[2])
    r = await own(cb, ctx, rid)
    if not r:
        return
    if not await payreq.transition(ctx, rid, ("awaiting_payment", "awaiting_receipt", "rejected"), "awaiting_receipt"):
        return await show(cb, payreq.t(ctx, r["kind"], "gone"), kb(home_row(ctx)))
    await state.set_state(Pay.receipt)
    await state.set_data({"rid": rid})
    await show(cb, payreq.t(ctx, r["kind"], "ask_receipt"),
               kb([ctx.buttons.make("back", f"pay:inv:{rid}")], [payreq.btn(ctx, r["kind"], "cancel", f"pay:cancel:{rid}")]))


@router.callback_query(F.data.regexp(r"^pay:cancel:\d+$"))
async def cb_cancel(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    rid = int(cb.data.split(":")[2])
    r = await own(cb, ctx, rid)
    if not r:
        return
    await payreq.transition(ctx, rid, ("awaiting_payment", "awaiting_receipt", "rejected"), "cancelled")
    r = await payreq.get(ctx, rid)
    stage = "cancelled" if r["status"] == "cancelled" else "gone"
    await show(cb, payreq.t(ctx, r["kind"], stage, req_id=rid), kb(home_row(ctx)))


@router.message(Pay.receipt)
async def got_receipt(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    rid = (await state.get_data()).get("rid")
    cur = await payreq.get(ctx, rid) if rid else None
    got = payreq.receipt_from(msg)
    if got is None or cur is None:
        return await flash(msg, payreq.t(ctx, cur["kind"] if cur else "support", "receipt_bad"))
    kind, text, file_id, key = got
    ok = await payreq.transition(ctx, rid, ("awaiting_receipt",), "pending_review", receipt_kind=kind,
                                 receipt_text=text, receipt_file_id=file_id, receipt_key=key)
    await state.clear()
    r = await payreq.get(ctx, rid)
    if not ok or not r or r["user_id"] != msg.from_user.id:
        return await show(msg, payreq.t(ctx, cur["kind"], "gone"), kb(home_row(ctx)))
    await show(msg, payreq.t(ctx, r["kind"], "receipt_received", req_id=rid), kb(home_row(ctx)))
    if not await payreq.notify_admins(msg.bot, ctx, rid):
        for owner in await ctx.admin_ids("admins"):
            await msg.bot.send_message(owner, f"⚠️ پرداخت #{rid} رسید دارد ولی ارسال به ادمین‌ها ممکن نشد. "
                                              "/admin ← 📥 سفارش‌ها ← 💳 پرداخت‌ها")
