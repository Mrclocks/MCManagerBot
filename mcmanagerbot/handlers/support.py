"""User side of support tickets and service requests."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from ..context import AppContext
from ..services import tickets
from ..ui import flash, kb, show

router = Router(name="support")


class Support(StatesGroup):
    wait = State()


def home_btn(ctx: AppContext):
    return ctx.buttons.make("home", "menu:home")


def close_btn(ctx: AppContext, tid: int):
    return ctx.buttons.make("ticket_close", f"tk:close:{tid}")


async def service_enabled(ctx: AppContext) -> bool:
    return bool(await ctx.db.scalar("SELECT 1 FROM menu_items WHERE kind='service' AND enabled=1 LIMIT 1"))


async def open_flow(event, ctx: AppContext, state: FSMContext, kind: str) -> None:
    uid = event.from_user.id
    if kind == "service":
        if not await service_enabled(ctx):
            await state.clear()
            return await show(event, ctx.texts.get("service_off"), kb([home_btn(ctx)]))
        n = await tickets.open_count(ctx, uid, "service")
        if n >= ctx.settings.get("service_max_open"):
            await state.clear()
            return await show(event, ctx.texts.get("service_too_many", count=n), kb([home_btn(ctx)]))
        await state.set_state(Support.wait)
        await state.set_data({"kind": "service"})
        return await show(event, ctx.texts.get("service_prompt"), kb([home_btn(ctx)]))
    await state.set_state(Support.wait)
    t = await tickets.open_ticket(ctx, uid, "support")
    if t:
        await state.set_data({"kind": "support", "tid": t["id"]})
        return await show(event, ctx.texts.get("support_open", ticket_id=t["id"]),
                          kb([close_btn(ctx, t["id"])], [home_btn(ctx)]))
    await state.set_data({"kind": "support"})
    await show(event, ctx.texts.get("support_prompt"), kb([home_btn(ctx)]))


@router.callback_query(F.data.regexp(r"^tk:open:(support|service)$"))
async def cb_open(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await open_flow(cb, ctx, state, cb.data.split(":")[2])


async def own_ticket(cb: CallbackQuery, ctx: AppContext):
    t = await tickets.get(ctx, int(cb.data.split(":")[2]))
    if not t or t["user_id"] != cb.from_user.id or t["status"] == "closed":
        await show(cb, ctx.texts.get("support_gone"), kb([home_btn(ctx)]))
        return None
    return t


@router.callback_query(F.data.regexp(r"^tk:reply:\d+$"))
async def cb_reply(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    t = await own_ticket(cb, ctx)
    if not t:
        return
    await state.set_state(Support.wait)
    await state.set_data({"kind": t["kind"], "tid": t["id"]})
    await show(cb, ctx.texts.get("ticket_reply_prompt", ticket_id=t["id"]),
               kb([close_btn(ctx, t["id"])], [home_btn(ctx)]))


@router.callback_query(F.data.regexp(r"^tk:close:\d+$"))
async def cb_close(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    t = await own_ticket(cb, ctx)
    if not t:
        return
    await state.clear()
    await tickets.close(cb.bot, ctx, t["id"], cb.from_user.id, by_user=True)
    key = "support_closed" if t["kind"] == "support" else "service_closed"
    await show(cb, ctx.texts.get(key, ticket_id=t["id"]), kb([home_btn(ctx)]))


@router.message(Support.wait)
async def got_message(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    d = await state.get_data()
    kind = d.get("kind") if d.get("kind") in ("support", "service") else "support"
    if not tickets.content_type(msg):
        return await flash(msg, ctx.texts.get("support_bad"))
    uid = msg.from_user.id
    t = await tickets.get(ctx, d["tid"]) if d.get("tid") else None
    if t and (t["user_id"] != uid or t["status"] == "closed"):
        t = None
    if t is None and kind == "support":
        t = await tickets.open_ticket(ctx, uid, "support")
    if t is not None and await tickets.unanswered(ctx, t["id"]) >= ctx.settings.get("support_max_pending"):
        return await flash(msg, ctx.texts.get("support_wait"))
    if t is None:
        if kind == "service" and await tickets.open_count(ctx, uid, "service") >= ctx.settings.get("service_max_open"):
            await state.clear()
            return await show(msg, ctx.texts.get("service_too_many", count=ctx.settings.get("service_max_open")),
                              kb([home_btn(ctx)]))
        tid = await tickets.create(ctx, uid, kind, tickets.preview_of(msg))
    else:
        tid = t["id"]
    await tickets.user_message(msg.bot, ctx, tid, msg)
    if kind == "service" and not d.get("tid"):
        await state.clear()                       # a service request is ONE message
        return await show(msg, ctx.texts.get("service_sent", ticket_id=tid), kb([home_btn(ctx)]))
    await state.update_data(tid=tid)              # follow-up messages join the same ticket
    key = "support_sent" if kind == "support" else "service_sent"
    await show(msg, ctx.texts.get(key, ticket_id=tid), kb([close_btn(ctx, tid)], [home_btn(ctx)]))
