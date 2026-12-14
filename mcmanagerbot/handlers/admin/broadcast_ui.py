"""Broadcast a message to all users (copy of an admin-composed message, optional link button)."""
from __future__ import annotations

import asyncio
import logging
import re

from aiogram import F, Router
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter, TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ...context import AppContext
from ...ui import ab, flash, kb, send, show
from .guards import guard
from .inputs import ask, on_input

log = logging.getLogger("mcmanagerbot.broadcast")
router = guard(Router(name="admin-broadcast"), "broadcast")

PENDING: dict[int, dict] = {}      # admin id -> {"mid": int, "btn": (text, url) | None}
RUNNING = {"on": False, "cancel": False}
TASKS: set[asyncio.Task] = set()   # a running broadcast is referenced here, so it can't be garbage-collected midway
SEND_DELAY = 0.05                  # ~20 msg/s, below Telegram's ~30/s
BATCH_SIZE = 500
_BTN_URL = re.compile(r"^https?://[^\s<>\"]+\.[^\s<>\"]+$", re.I)


def user_markup(btn) -> InlineKeyboardMarkup | None:
    if not btn:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=btn[0], url=btn[1])]])


@router.callback_query(F.data == "adm:bc")
async def cb_bc(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    if RUNNING["on"]:
        return await cb.answer("یک ارسال همگانی در حال انجام است.", show_alert=True)
    await ask(cb, state, "bc_compose", "📢 پیام همگانی را بفرستید (متن، عکس، ویدیو، ... هر چه بخواهید؛ "
              "ایموجی پریمیوم و قالب‌بندی حفظ می‌شود).", "adm:c:people")


@on_input("bc_compose")
async def in_compose(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    PENDING[msg.from_user.id] = {"mid": msg.message_id, "btn": None}
    await ctx.cleaner.hold(msg.chat.id, msg.message_id, 24 * 3600)  # needed until the broadcast is sent
    await preview(msg, ctx)


async def preview(event, ctx: AppContext) -> None:
    admin = event.from_user.id
    p = PENDING.get(admin)
    if not p:
        return
    n = await ctx.db.scalar("SELECT COUNT(*) FROM users WHERE banned=0 AND blocked=0 AND last_seen>0", default=0)
    try:
        prev = await event.bot.copy_message(admin, admin, p["mid"], reply_markup=user_markup(p["btn"]))
        await ctx.cleaner.track(admin, prev.message_id, "notice", 3600)
    except TelegramAPIError as e:
        p["btn"] = None
        await send(event.bot, admin, f"⚠️ پیش‌نمایش ساخته نشد (لینک یا پیام نامعتبر است): <code>{str(e)[:180]}</code>",
                   kind="notice", ttl=30)
        return
    await send(event.bot, admin, f"👆 پیش‌نمایش پیام. به <b>{n}</b> کاربر ارسال شود؟", kb(
        [ab("🚀 ارسال به همه", "bc:go", "success")],
        [ab("🔗 دکمه‌ی لینک" + (" ✅" if p["btn"] else ""), "bc:btn"), ab("🔄 پیام دیگر", "adm:bc")],
        [ab("✖️ انصراف", "adm:c:people")]), kind="screen")


@router.callback_query(F.data == "bc:btn")
async def cb_btn(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "bc_btn", "🔗 متن و لینک دکمه را در دو خط بفرستید:\n<code>متن دکمه\nhttps://example.com</code>\n"
              "(برای حذف دکمه یک نقطه «.» بفرستید)", "adm:c:people")


@on_input("bc_btn")
async def in_btn(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    t = (msg.text or "").strip()
    p = PENDING.get(msg.from_user.id)
    if p is None:
        return
    if t == ".":
        p["btn"] = None
    else:
        lines = [x.strip() for x in t.split("\n") if x.strip()]
        url = ("https://" + lines[1]) if len(lines) == 2 and lines[1].startswith("t.me/") else (lines[1] if len(lines) == 2 else "")
        if len(lines) == 2 and _BTN_URL.match(url):
            p["btn"] = (lines[0][:60], url)
        else:
            await flash(msg, "⚠️ قالب نادرست. دو خط: متن دکمه و یک لینک معتبر (بدون فاصله).")
    await preview(msg, ctx)


@router.callback_query(F.data == "bc:go")
async def cb_go(cb: CallbackQuery, ctx: AppContext) -> None:
    p = PENDING.pop(cb.from_user.id, None)
    if not p:
        return await cb.answer("پیامی برای ارسال نیست.", show_alert=True)
    if RUNNING["on"]:
        return await cb.answer("یک ارسال همگانی در حال انجام است.", show_alert=True)
    RUNNING["on"] = True
    RUNNING["cancel"] = False
    await show(cb, "🚀 ارسال شروع شد... گزارش پایان همین‌جا می‌آید.", kb([ab("⛔️ توقف ارسال", "bc:stop")]))
    await ctx.audit(cb.from_user.id, "broadcast", f"mid={p['mid']}")
    task = asyncio.create_task(run_broadcast(cb.bot, ctx, cb.from_user.id, p), name="broadcast")
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


@router.callback_query(F.data == "bc:stop")
async def cb_stop(cb: CallbackQuery, ctx: AppContext) -> None:
    if not RUNNING["on"]:
        return await cb.answer("ارسال همگانی فعالی وجود ندارد.")
    RUNNING["cancel"] = True
    await cb.answer("⛔️ درخواست توقف ثبت شد؛ ارسال تا چند لحظه دیگر متوقف می‌شود.", show_alert=True)


async def run_broadcast(bot, ctx: AppContext, admin: int, p: dict) -> None:
    ok = blocked = failed = 0
    stopped = False
    try:
        markup = user_markup(p["btn"])
        last_id = 0
        while True:
            users = await ctx.db.fetchall(
                "SELECT id FROM users WHERE banned=0 AND blocked=0 AND last_seen>0 AND id>? ORDER BY id LIMIT ?",
                (last_id, BATCH_SIZE))
            if not users:
                break
            for u in users:
                if RUNNING["cancel"]:
                    stopped = True
                    break
                last_id = u["id"]
                for attempt in range(3):
                    try:
                        await bot.copy_message(u["id"], admin, p["mid"], reply_markup=markup)
                        ok += 1
                        break
                    except TelegramRetryAfter as e:
                        if attempt == 2:                 # still limited after three tries: count it as failed
                            failed += 1
                            break
                        await asyncio.sleep(e.retry_after + 1)
                    except TelegramForbiddenError:
                        blocked += 1
                        await ctx.db.execute("UPDATE users SET blocked=1 WHERE id=?", (u["id"],))
                        ctx.forget_user(u["id"])
                        break
                    except TelegramAPIError:
                        failed += 1
                        break
                await asyncio.sleep(SEND_DELAY)
            if stopped:
                break
    except Exception:
        log.exception("broadcast crashed")
    finally:
        RUNNING["on"] = False
        RUNNING["cancel"] = False
    await ctx.cleaner.delete_now(bot, admin, [p["mid"]])
    note = "\n⚠️ پیام اصلی دیگر در دسترس نبود (پاک شده؟)." if not ok and failed else ""
    head = "⛔️ ارسال همگانی متوقف شد." if stopped else "✅ ارسال همگانی تمام شد."
    await send(bot, admin, f"{head}\nموفق: <b>{ok}</b>\nبلاک‌کرده: {blocked}\nناموفق: {failed}{note}",
               kind="keep")
