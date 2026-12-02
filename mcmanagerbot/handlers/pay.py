"""User side of payments: donate, and paying a request an admin sent under a conversation."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from .. import menu
from ..context import AppContext
from ..core.utils import fmt_usd, parse_number
from ..services import payreq
from ..ui import ab, flash, kb, send, show

router = Router(name="pay")

DONATE_PRESETS = (5, 10, 25, 50)
MAX_OPEN = 3


class Pay(StatesGroup):
    amount = State()
    receipt = State()


def home_row(ctx: AppContext):
    return [ctx.buttons.make("home", "menu:home")]


def bounds(ctx: AppContext) -> tuple[int, int]:
    return ctx.settings.get("pay_min_amount"), payreq.MAX_AMOUNT


async def donate_ready(ctx: AppContext) -> bool:
    return await menu.is_enabled(ctx, "donate") and bool(await payreq.wallets(ctx))


async def open_donate(event, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    uid = event.from_user.id
    if not await donate_ready(ctx):
        return await show(event, payreq.t(ctx, "donate", "off"), kb(home_row(ctx)))
    lo, _ = bounds(ctx)
    rows = await continue_rows(ctx, uid)         # a donation left unpaid can always be continued (or cancelled)
    buttons = [ctx.buttons.make("dn_amount", f"pay:amt:{a}", amount=fmt_usd(a)) for a in DONATE_PRESETS if a >= lo]
    rows += [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([ctx.buttons.make("dn_custom", "pay:custom")])
    rows.append([ctx.buttons.make("back", "menu:home")])
    await state.set_state(Pay.amount)
    await state.set_data({"kind": "donate"})
    await show(event, payreq.t(ctx, "donate", "intro", min=lo), kb(*rows))


async def continue_rows(ctx: AppContext, uid: int) -> list:
    """One "continue donation #n" button per donation of this user that is still to be paid."""
    marks = ",".join("?" * len(payreq.TO_PAY))
    unpaid = await ctx.db.fetchall(f"SELECT * FROM pay_requests WHERE user_id=? AND kind='donate' AND status IN ({marks}) "
                                   "ORDER BY id DESC", (uid, *payreq.TO_PAY))
    return [[ctx.buttons.make("dn_continue", f"pay:inv:{r['id']}", req_id=r["id"], amount=fmt_usd(r["amount"]))]
            for r in unpaid]


async def too_many(event, ctx: AppContext) -> None:
    await show(event, payreq.t(ctx, "donate", "too_many", count=MAX_OPEN),
               kb(*await continue_rows(ctx, event.from_user.id), home_row(ctx)))


@router.callback_query(F.data == "pay:open:donate")
async def cb_open(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await open_donate(cb, ctx, state)


@router.callback_query(F.data == "pay:custom")
async def cb_custom(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    """"Custom amount": the next message the user types is the donation amount."""
    if not await donate_ready(ctx):
        await state.clear()
        return await show(cb, payreq.t(ctx, "donate", "off"), kb(home_row(ctx)))
    lo, hi = bounds(ctx)
    await state.set_state(Pay.amount)
    await state.set_data({"kind": "donate"})
    await show(cb, payreq.t(ctx, "donate", "ask_amount", min=lo, max=hi),
               kb([ctx.buttons.make("back", "pay:open:donate"), ctx.buttons.make("home", "menu:home")]))


@router.callback_query(F.data.regexp(r"^pay:amt:\d+$"))
async def cb_preset(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    """Quick donate amounts. Works even without conversation state (a stale button after a restart)."""
    amount = float(cb.data.split(":")[2])
    lo, hi = bounds(ctx)
    if not await donate_ready(ctx):
        await state.clear()
        return await show(cb, payreq.t(ctx, "donate", "off"), kb(home_row(ctx)))
    if not lo <= amount <= hi:
        return await flash(cb.message, payreq.t(ctx, "donate", "bad_amount", min=lo, max=hi)) if cb.message else None
    if await payreq.open_count(ctx, cb.from_user.id, "donate") >= MAX_OPEN:
        await state.clear()
        return await too_many(cb, ctx)
    await state.clear()
    await make_request(cb, ctx, "donate", amount, "")


@router.message(Pay.amount)
async def got_amount(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    v = parse_number(msg.text)
    lo, hi = bounds(ctx)
    if v is None or not lo <= v <= hi:
        return await flash(msg, payreq.t(ctx, "donate", "bad_amount", min=lo, max=hi))
    if not await donate_ready(ctx):
        await state.clear()
        return await show(msg, payreq.t(ctx, "donate", "off"), kb(home_row(ctx)))
    if await payreq.open_count(ctx, msg.from_user.id, "donate") >= MAX_OPEN:
        await state.clear()
        return await too_many(msg, ctx)
    await state.clear()
    await make_request(msg, ctx, "donate", v, "")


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
    if r and r["status"] in payreq.TO_PAY:
        await show_request(cb, ctx, rid)
    elif r:                                      # already paid / under review / cancelled: say which
        await show(cb, payreq.status_text(ctx, r), payreq.after_markup(ctx, r))


@router.callback_query(F.data.regexp(r"^pay:back:\d+$"))
async def cb_back(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    """Back from a donation invoice to the amount picker; the unpaid invoice is dropped (it was never paid)."""
    rid = int(cb.data.split(":")[2])
    r = await own(cb, ctx, rid)
    if not r:
        return
    if r["kind"] == "donate":
        await payreq.transition(ctx, rid, ("awaiting_payment",), "cancelled")
    await open_donate(cb, ctx, state)


@router.callback_query(F.data.regexp(r"^pay:paid:\d+$"))
async def cb_paid(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    rid = int(cb.data.split(":")[2])
    r = await own(cb, ctx, rid)
    if not r:
        return
    if not await payreq.transition(ctx, rid, payreq.TO_PAY, "awaiting_receipt"):
        return await show(cb, payreq.status_text(ctx, r), payreq.after_markup(ctx, r))
    await state.set_state(Pay.receipt)
    await state.set_data({"rid": rid})
    await show(cb, payreq.t(ctx, r["kind"], "ask_receipt"),
               kb([ctx.buttons.make("back", f"pay:inv:{rid}"), payreq.btn(ctx, r["kind"], "cancel", f"pay:cancel:{rid}")]))


@router.callback_query(F.data.regexp(r"^pay:cancel:\d+$"))
async def cb_cancel(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    rid = int(cb.data.split(":")[2])
    r = await own(cb, ctx, rid)
    if not r:
        return
    await payreq.transition(ctx, rid, payreq.TO_PAY, "cancelled")
    r = await payreq.get(ctx, rid)
    await show(cb, payreq.status_text(ctx, r), payreq.after_markup(ctx, r))


@router.message(Pay.receipt)
async def got_receipt(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    rid = (await state.get_data()).get("rid")
    cur = await payreq.get(ctx, rid) if rid else None
    if cur is None or cur["user_id"] != msg.from_user.id:         # never attach a receipt to someone else's payment
        await state.clear()
        return await show(msg, payreq.t(ctx, cur["kind"] if cur else "support", "gone"), kb(home_row(ctx)))
    got = payreq.receipt_from(msg)
    if got is None:
        return await flash(msg, payreq.t(ctx, cur["kind"], "receipt_bad"))
    kind, text, file_id, key = got
    ok = await payreq.transition(ctx, rid, ("awaiting_receipt",), "pending_review", receipt_kind=kind,
                                 receipt_text=text, receipt_file_id=file_id, receipt_key=key)
    await state.clear()
    r = await payreq.get(ctx, rid)
    if not ok:
        return await show(msg, payreq.status_text(ctx, r), payreq.after_markup(ctx, r))
    await show(msg, payreq.t(ctx, r["kind"], "receipt_received", req_id=rid), payreq.after_markup(ctx, r))
    if not await payreq.notify_admins(msg.bot, ctx, rid):
        for owner in await ctx.admin_ids("admins"):
            await send(msg.bot, owner, f"⚠️ پرداخت #{rid} رسید دارد ولی ارسال به ادمین‌ها ممکن نشد.",
                       kb([ab("💳 بررسی پرداخت", f"prq:v:{rid}:c")]), kind="keep")
