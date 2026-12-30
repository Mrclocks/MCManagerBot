"""Generic "ask the admin for a value" mechanism built on one FSM state."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...ui import ab, flash, kb, send, show
from ...core.perms import can
from .guards import Perm


class Input(StatesGroup):
    wait = State()


InputHandler = Callable[[Message, AppContext, dict[str, Any], FSMContext], Awaitable[None]]
HANDLERS: dict[str, InputHandler] = {}

router = Router(name="admin-inputs")
router.message.filter(Perm())


PERMS: dict[str, str | None] = {}
_FROM_ROUTER = object()


def on_input(action: str, perm: Any = _FROM_ROUTER):
    """Register the handler of a typed value. `perm`: the permission needed to submit it (by default the one of the
    module's guarded router), checked again when the value arrives: someone whose role was changed or removed while
    a question was open can't answer it any more."""
    def deco(fn: InputHandler) -> InputHandler:
        HANDLERS[action] = fn
        if perm is not _FROM_ROUTER:
            PERMS[action] = perm
        return fn
    return deco


def perm_of(action: str) -> str | None:
    if action in PERMS:
        return PERMS[action]
    import sys
    fn = HANDLERS[action]
    router = getattr(sys.modules.get(fn.__module__), "router", None)
    if router is None or not hasattr(router, "required_perm"):
        raise LookupError(f"input {action!r} has no known permission")
    return router.required_perm


async def ask(event: Message | CallbackQuery, state: FSMContext, action: str, prompt: str,
              back_cb: str, *, current: str | None = None, **data: Any) -> None:
    """Show `prompt` and wait for the admin's next message; `back_cb` cancels.

    `current` (HTML): the value being changed, sent right under the prompt as an ordinary formatted message, so it
    can be copied (long-press -> Copy keeps bold, links and premium emoji), changed and sent back. It is removed as
    soon as the input is answered or cancelled."""
    await state.set_state(Input.wait)
    await state.set_data({"action": action, "back": back_cb, **data})
    await show(event, prompt, kb(ab("✖️ انصراف", back_cb)))
    if current and current.strip():
        chat_id = event.from_user.id
        sent = await send(event.bot, chat_id, current, kind="notice", ttl=3600)
        if sent is not None:
            await state.update_data(preview=sent.message_id)


async def drop_preview(bot, ctx: AppContext, chat_id: int, data: dict[str, Any]) -> None:
    """Remove the "current value" message of a finished or cancelled input."""
    if data.get("preview"):
        await ctx.cleaner.delete_now(bot, chat_id, [data["preview"]])


@router.message(Input.wait)
async def got_input(msg: Message, ctx: AppContext, role: str | None, state: FSMContext) -> None:
    if role is None:
        await state.clear()
        return
    data = await state.get_data()
    action = data.get("action", "")
    handler = HANDLERS.get(action)
    await state.clear()
    await drop_preview(msg.bot, ctx, msg.chat.id, data)
    if handler is None:
        return
    try:
        perm = perm_of(action)
    except LookupError:
        return                                    # never run an input whose permission is unknown
    if perm is not None and not can(role, perm):
        return
    try:
        await handler(msg, ctx, data, state)
    except Exception:
        # the typed value (it may be a key) must not stay in the chat; the owner is told by the error handler
        await ctx.cleaner.drop_input(msg.bot, msg.chat.id, msg.message_id)
        await flash(msg, "⚠️ ذخیره نشد (خطای داخلی). از همان دکمه دوباره امتحان کنید.")
        raise
