"""Broadcast a message to the users (a copy of an admin-composed message, optional link button): to everyone or only
to those active lately, now or at a chosen time, with live progress and a stop button."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter, TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ...context import AppContext
from ...core import jdate
from ...core.utils import ascii_digits
from ...ui import ab, flash, kb, send, show
from .guards import guard
from .inputs import ask, on_input

log = logging.getLogger("mcmanagerbot.broadcast")
router = guard(Router(name="admin-broadcast"), "broadcast")

PENDING: dict[int, dict] = {}      # admin id -> {"mid": int, "btn": (text, url) | None, "aud": AUDIENCES key}
RUNNING = {"on": False, "cancel": False}
TASKS: set[asyncio.Task] = set()   # a running broadcast is referenced here, so it can't be garbage-collected midway
SEND_DELAY = 0.05                  # ~20 msg/s, below Telegram's ~30/s
BATCH_SIZE = 500
PROGRESS_EVERY = 5.0               # seconds between two progress updates of the status message
AUDIENCES = {"all": ("همه‌ی کاربران", 0), "30": ("فعال در ۳۰ روز اخیر", 30), "7": ("فعال در ۷ روز اخیر", 7)}
AUD_ORDER = ("all", "30", "7")
SCHEDULE_HOURS = (1, 3, 6, 12, 24)
_BTN_URL = re.compile(r"^https?://[^\s<>\"]+\.[^\s<>\"]+$", re.I)


def user_markup(btn) -> InlineKeyboardMarkup | None:
    if not btn:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=btn[0], url=btn[1])]])


def audience_sql(aud: str, now: int | None = None) -> tuple[str, tuple]:
    """WHERE clause (and its values) of the users a broadcast goes to."""
    days = AUDIENCES.get(aud, AUDIENCES["all"])[1]
    where = "banned=0 AND blocked=0 AND last_seen>0"
    if not days:
        return where, ()
    return where + " AND last_seen>=?", ((now or int(time.time())) - days * 86400,)


async def audience_count(ctx: AppContext, aud: str) -> int:
    where, args = audience_sql(aud)
    return await ctx.db.scalar(f"SELECT COUNT(*) FROM users WHERE {where}", args, default=0)


def scheduled(ctx: AppContext) -> dict | None:
    return ctx.settings.get("bc_scheduled") or None


@router.callback_query(F.data.in_({"adm:bc", "adm:bc:new"}))
async def cb_bc(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    if RUNNING["on"]:
        return await cb.answer("یک ارسال همگانی در حال انجام است.", show_alert=True)
    if cb.data == "adm:bc" and (sch := scheduled(ctx)):          # one waits already: show it first
        return await scheduled_screen(cb, ctx, sch)
    await ask(cb, state, "bc_compose", "📢 پیام همگانی را بفرستید (متن، عکس، ویدیو، ... هر چه بخواهید؛ "
              "ایموجی پریمیوم و قالب‌بندی حفظ می‌شود).", "adm:c:people")


async def scheduled_screen(event, ctx: AppContext, sch: dict) -> None:
    n = await audience_count(ctx, sch.get("aud", "all"))
    await show(event, f"⏰ <b>یک ارسال همگانی زمان‌بندی شده است</b>\n"
                      f"زمان: <b>{jdate.fmt(sch['at'], ctx.tz)}</b>\n"
                      f"مخاطب: {AUDIENCES.get(sch.get('aud', 'all'), AUDIENCES['all'])[0]} (اکنون {n} نفر)\n"
                      + ("🔗 با دکمه‌ی لینک\n" if sch.get("btn") else "")
                      + "\n<i>تا آن زمان فقط یک ارسال زمان‌بندی‌شده می‌تواند باشد.</i>",
               kb([ab("🗑 لغو ارسال زمان‌بندی‌شده", "bc:unsch")],
                  [ab("🔙 بازگشت", "adm:c:people")]))


@router.callback_query(F.data == "bc:unsch")
async def cb_unschedule(cb: CallbackQuery, ctx: AppContext) -> None:
    sch = scheduled(ctx)
    if sch:
        await ctx.settings.set("bc_scheduled", None)
        await ctx.cleaner.delete_now(cb.bot, sch["admin"], [sch["mid"]])
        await ctx.audit(cb.from_user.id, "broadcast_unschedule", f"mid={sch['mid']}")
        await cb.answer("🗑 ارسال زمان‌بندی‌شده لغو شد.")
    await show(cb, "📢 ارسال زمان‌بندی‌شده‌ای نیست.", kb([ab("📢 پیام همگانی جدید", "adm:bc:new")],
                                                         [ab("🔙 بازگشت", "adm:c:people")]))


@on_input("bc_compose")
async def in_compose(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    PENDING[msg.from_user.id] = {"mid": msg.message_id, "btn": None, "aud": "all"}
    await ctx.cleaner.hold(msg.chat.id, msg.message_id, 24 * 3600)  # needed until the broadcast is sent
    await preview(msg, ctx)


async def preview(event, ctx: AppContext) -> None:
    """A copy of the message as users will get it, then the screen that sends it."""
    admin = event.from_user.id
    p = PENDING.get(admin)
    if not p:
        return
    try:
        prev = await event.bot.copy_message(admin, admin, p["mid"], reply_markup=user_markup(p["btn"]))
        await ctx.cleaner.track(admin, prev.message_id, "notice", 3600)
    except TelegramAPIError as e:
        p["btn"] = None
        await send(event.bot, admin, f"⚠️ پیش‌نمایش ساخته نشد (لینک یا پیام نامعتبر است): <code>{str(e)[:180]}</code>",
                   kind="notice", ttl=30)
        return
    await send(event.bot, admin, *await confirm_view(ctx, p), kind="screen")


async def confirm_view(ctx: AppContext, p: dict) -> tuple[str, object]:
    n = await audience_count(ctx, p.get("aud", "all"))
    aud = AUDIENCES.get(p.get("aud", "all"), AUDIENCES["all"])[0]
    return (f"👆 پیش‌نمایش پیام.\nمخاطب: <b>{aud}</b> — <b>{n}</b> نفر\nالان ارسال شود یا برای بعد زمان‌بندی شود؟",
            kb([ab("🚀 ارسال الان", "bc:go", "success"), ab("⏰ زمان‌بندی", "bc:sch")],
               [ab(f"👥 مخاطب: {aud}", "bc:aud")],
               [ab("🔗 دکمه‌ی لینک" + (" ✅" if p["btn"] else ""), "bc:btn"), ab("🔄 پیام دیگر", "adm:bc:new")],
               [ab("✖️ انصراف", "adm:c:people")]))


async def confirm_screen(cb: CallbackQuery, ctx: AppContext) -> None:
    p = PENDING.get(cb.from_user.id)
    if not p:
        return await show(cb, "پیامی برای ارسال نیست.", kb([ab("📢 پیام همگانی جدید", "adm:bc:new")],
                                                          [ab("🔙 بازگشت", "adm:c:people")]))
    await show(cb, *await confirm_view(ctx, p))


@router.callback_query(F.data == "bc:aud")
async def cb_audience(cb: CallbackQuery, ctx: AppContext) -> None:
    p = PENDING.get(cb.from_user.id)
    if p:
        p["aud"] = AUD_ORDER[(AUD_ORDER.index(p.get("aud", "all")) + 1) % len(AUD_ORDER)]
    await confirm_screen(cb, ctx)


@router.callback_query(F.data == "bc:back")
async def cb_back(cb: CallbackQuery, ctx: AppContext) -> None:
    await confirm_screen(cb, ctx)


@router.callback_query(F.data == "bc:btn")
async def cb_btn(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "bc_btn", "🔗 متن و لینک دکمه را در دو خط بفرستید:\n<code>متن دکمه\nhttps://example.com</code>\n"
              "(برای حذف دکمه یک نقطه «.» بفرستید)", "bc:back")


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


# ---- scheduling ----------------------------------------------------------------------------------------------------
@router.callback_query(F.data == "bc:sch")
async def cb_schedule(cb: CallbackQuery, ctx: AppContext) -> None:
    if cb.from_user.id not in PENDING:
        return await confirm_screen(cb, ctx)
    hours = [ab(f"{h} ساعت دیگر", f"bc:at:{h}") for h in SCHEDULE_HOURS]
    await show(cb, "⏰ <b>زمان ارسال</b>\nیکی از گزینه‌ها را بزنید یا ساعت دلخواه را بنویسید.",
               kb(hours[:3], hours[3:], [ab("⌨️ ساعت دلخواه (مثلاً 21:30)", "bc:at:typed")], [ab("🔙 بازگشت", "bc:back")]))


def next_time(text: str, tz, now: int | None = None) -> int | None:
    """'21:30' / '۲۱:۳۰' -> the next such moment (today, or tomorrow if it has passed) as unix time."""
    t = ascii_digits((text or "").strip()).replace(".", ":").replace("٫", ":")
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        return None
    base = datetime.fromtimestamp(now or time.time(), tz)
    at = base.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
    if at <= base:
        at += timedelta(days=1)
    return int(at.timestamp())


@router.callback_query(F.data.regexp(r"^bc:at:(\d+|typed)$"))
async def cb_at(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    arg = cb.data.split(":")[2]
    if arg == "typed":
        return await ask(cb, state, "bc_at", f"⌨️ ساعت ارسال را بنویسید (به وقت {ctx.tz.key})، مثلاً <code>21:30</code>.\n"
                         "اگر آن ساعت امروز گذشته باشد، فردا فرستاده می‌شود.", "bc:sch")
    hours = int(arg)
    if hours not in SCHEDULE_HOURS:
        return await confirm_screen(cb, ctx)
    await schedule(cb, ctx, int(time.time()) + hours * 3600)


@on_input("bc_at")
async def in_at(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    at = next_time(msg.text or "", ctx.tz)
    if at is None:
        await flash(msg, "⚠️ ساعت را به شکل <code>21:30</code> بنویسید.")
        p = PENDING.get(msg.from_user.id)
        if p:
            return await send(msg.bot, msg.from_user.id, *await confirm_view(ctx, p), kind="screen")
        return
    await schedule(msg, ctx, at)


async def schedule(event, ctx: AppContext, at: int) -> None:
    admin = event.from_user.id
    p = PENDING.get(admin)
    if not p:
        return await show(event, "پیامی برای ارسال نیست.", kb([ab("🔙 بازگشت", "adm:c:people")]))
    if scheduled(ctx):
        return await scheduled_screen(event, ctx, scheduled(ctx))
    PENDING.pop(admin, None)
    await ctx.settings.set("bc_scheduled", {"admin": admin, "mid": p["mid"], "btn": p["btn"],
                                            "aud": p.get("aud", "all"), "at": at})
    await ctx.cleaner.hold(admin, p["mid"], max(0, at - int(time.time())) + 6 * 3600)   # kept until it is sent
    await ctx.audit(admin, "broadcast_schedule", f"mid={p['mid']} at={at}")
    await show(event, f"⏰ ارسال همگانی برای <b>{jdate.fmt(at, ctx.tz)}</b> زمان‌بندی شد.\n"
                      "گزارش ارسال همین‌جا می‌آید.",
               kb([ab("🗑 لغو ارسال زمان‌بندی‌شده", "bc:unsch")], [ab("🔙 بازگشت", "adm:c:people")]))


async def run_scheduled(bot, ctx: AppContext, now: int) -> bool:
    """Start the scheduled broadcast when its time has come (called by the scheduler). True when it started."""
    sch = scheduled(ctx)
    if not sch or sch["at"] > now or RUNNING["on"]:
        return False
    await ctx.settings.set("bc_scheduled", None)
    p = {"mid": sch["mid"], "btn": tuple(sch["btn"]) if sch.get("btn") else None, "aud": sch.get("aud", "all")}
    status = await send(bot, sch["admin"], "🚀 ارسال همگانی زمان‌بندی‌شده شروع شد...",
                        kb([ab("⛔️ توقف ارسال", "bc:stop")]), kind="keep")
    start(bot, ctx, sch["admin"], p, status.message_id if status else None)
    return True


# ---- sending -------------------------------------------------------------------------------------------------------
def start(bot, ctx: AppContext, admin: int, p: dict, status_id: int | None) -> None:
    RUNNING["on"] = True
    RUNNING["cancel"] = False
    task = asyncio.create_task(run_broadcast(bot, ctx, admin, p, status_id), name="broadcast")
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


@router.callback_query(F.data == "bc:go")
async def cb_go(cb: CallbackQuery, ctx: AppContext) -> None:
    p = PENDING.pop(cb.from_user.id, None)
    if not p:
        return await cb.answer("پیامی برای ارسال نیست.", show_alert=True)
    if RUNNING["on"]:
        return await cb.answer("یک ارسال همگانی در حال انجام است.", show_alert=True)
    shown = await show(cb, "🚀 ارسال شروع شد... پیشرفت و گزارش پایان همین‌جا می‌آید.",
                       kb([ab("⛔️ توقف ارسال", "bc:stop")]))
    await ctx.audit(cb.from_user.id, "broadcast", f"mid={p['mid']} aud={p.get('aud', 'all')}")
    start(cb.bot, ctx, cb.from_user.id, p, shown.message_id if shown else None)


@router.callback_query(F.data == "bc:stop")
async def cb_stop(cb: CallbackQuery, ctx: AppContext) -> None:
    if not RUNNING["on"]:
        return await cb.answer("ارسال همگانی فعالی وجود ندارد.")
    RUNNING["cancel"] = True
    await cb.answer("⛔️ درخواست توقف ثبت شد؛ ارسال تا چند لحظه دیگر متوقف می‌شود.", show_alert=True)


async def _progress(bot, admin: int, status_id: int | None, done: int, total: int, ok: int, blocked: int,
                    failed: int) -> None:
    if status_id is None:
        return
    pct = int(done * 100 / total) if total else 100
    bar = "▓" * (pct // 10) + "░" * (10 - pct // 10)
    try:
        await bot.edit_message_text(f"📤 <b>در حال ارسال همگانی</b>\n{bar} {pct}%\n{done} از {total}\n"
                                    f"موفق: {ok} · بلاک‌کرده: {blocked} · ناموفق: {failed}",
                                    chat_id=admin, message_id=status_id,
                                    reply_markup=kb([ab("⛔️ توقف ارسال", "bc:stop")]))
    except TelegramAPIError:
        pass                                     # the screen was replaced: the final report still comes


async def run_broadcast(bot, ctx: AppContext, admin: int, p: dict, status_id: int | None = None) -> None:
    ok = blocked = failed = 0
    stopped = False
    try:
        markup = user_markup(p["btn"])
        where, args = audience_sql(p.get("aud", "all"))
        total = await ctx.db.scalar(f"SELECT COUNT(*) FROM users WHERE {where}", args, default=0)
        last_id, shown_at = 0, time.monotonic()
        while True:
            users = await ctx.db.fetchall(
                f"SELECT id FROM users WHERE {where} AND id>? ORDER BY id LIMIT ?", (*args, last_id, BATCH_SIZE))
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
                if time.monotonic() - shown_at >= PROGRESS_EVERY:
                    shown_at = time.monotonic()
                    await _progress(bot, admin, status_id, ok + blocked + failed, max(total, ok + blocked + failed),
                                    ok, blocked, failed)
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
    report = f"{head}\nموفق: <b>{ok}</b>\nبلاک‌کرده: {blocked}\nناموفق: {failed}{note}"
    if status_id is not None:
        try:
            await bot.edit_message_text(report, chat_id=admin, message_id=status_id, reply_markup=None)
            await ctx.cleaner.track(admin, status_id, "keep")   # the report stays (no longer a screen to clean up)
            return
        except TelegramAPIError:
            pass
    await send(bot, admin, report, kind="keep")
