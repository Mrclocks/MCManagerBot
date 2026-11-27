"""Admin side of support tickets and service requests."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc
from ...core.perms import can
from ...services import tickets
from ...services.tickets import KIND_ICON, KIND_NAME, STATUS_NAMES
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-tickets"), "support")

PAGE = 8
GROUPS = {"open": ("🔴 منتظر پاسخ", "open"), "answered": ("🟢 پاسخ داده شده", "answered"),
          "closed": ("⚪️ بسته‌شده", "closed")}


async def counts(ctx: AppContext) -> dict[str, int]:
    return {g: await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE status=?", (st,), 0)
            for g, (_, st) in GROUPS.items()}


async def home(event, ctx: AppContext) -> None:
    c = await counts(ctx)
    rows = [[ab(f"{label} ({c[g]})", f"tka:l:{g}:0")] for g, (label, _) in GROUPS.items()]
    rows.append([ab("🔙 بازگشت", "adm:c:support")])
    await show(event, "🎫 <b>پشتیبانی و درخواست‌ها</b>\n\n"
                      "پیام‌های کاربران همان لحظه با دکمه‌ی «پاسخ» برای شما ارسال می‌شود؛ اینجا همه‌ی تیکت‌ها را "
                      "می‌بینید.", kb(*rows))


@router.callback_query(F.data == "adm:tk")
async def cb_home(cb: CallbackQuery, ctx: AppContext) -> None:
    await home(cb, ctx)


@router.callback_query(F.data.regexp(r"^tka:l:\w+(:\d+)?$"))
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    g = parts[2]
    if g not in GROUPS:
        return await home(cb, ctx)
    page = int(parts[3]) if len(parts) > 3 else 0
    label, st = GROUPS[g]
    total = await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE status=?", (st,), 0)
    rows = await ctx.db.fetchall(
        "SELECT t.*, u.first_name FROM tickets t LEFT JOIN users u ON u.id=t.user_id WHERE t.status=? "
        "ORDER BY t.updated_at DESC LIMIT ? OFFSET ?", (st, PAGE, page * PAGE))
    buttons = [[ab(f"{KIND_ICON[t['kind']]} #{t['id']} • {t['first_name'] or t['user_id']} • {t['subject'][:25]}",
                   f"tka:v:{t['id']}")] for t in rows]
    nav = []
    if page > 0:
        nav.append(ab("◀️", f"tka:l:{g}:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(ab("▶️", f"tka:l:{g}:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([ab("🔙 بازگشت", "adm:tk")])
    await show(cb, f"{label} — {total} مورد" + ("" if rows else "\n\n<i>موردی نیست.</i>"), kb(*buttons))


async def detail(event, ctx: AppContext, tid: int, role: str | None = None) -> None:
    t = await tickets.get(ctx, tid)
    if not t:
        return await home(event, ctx)
    lines = [f"{KIND_ICON[t['kind']]} <b>{KIND_NAME[t['kind']]} #{tid}</b>  {STATUS_NAMES[t['status']]}",
             f"👤 {await tickets.who(ctx, t['user_id'])}"]
    if t["close_note"]:
        lines.append(f"📝 دلیل بستن: {esc(t['close_note'])}")
    hist = await tickets.history(ctx, tid)
    lines += ["", "<b>آخرین پیام‌ها:</b>"] + (hist or ["—"])
    from ...services import payreq
    pays = await ctx.db.fetchall("SELECT * FROM pay_requests WHERE ticket_id=? ORDER BY id DESC LIMIT 5", (tid,))
    if pays:
        lines += ["", "<b>💳 درخواست‌های پرداخت این تیکت:</b>"] + [
            f"• #{p['id']} — {p['amount']:g}$ — {payreq.STATUS_FA[p['status']]}" for p in pays]
    rows = []
    if t["status"] != "closed":
        first = [ab("✉️ پاسخ", f"tka:r:{tid}", "success"), ab("🔒 بستن", f"tka:c:{tid}")]
        if t["kind"] == "support":
            first.append(ab("🚫 رد", f"tka:x:{tid}", "danger"))
        rows.append(first)
        rows.append([ab("💳 درخواست پرداخت", f"tka:p:{tid}", "primary")])
    else:
        rows.append([ab("🔓 بازگشایی", f"tka:o:{tid}")])
    rows.append([ab("📨 نمایش کامل پیام‌ها", f"tka:m:{tid}")])
    if role is None or can(role, "users"):
        rows.append([ab("👤 پروفایل کاربر", f"usr:{t['user_id']}")])
    rows.append([ab("🔙 بازگشت", "adm:tk")])
    await show(event, "\n".join(lines)[:4000], kb(*rows))


@router.callback_query(F.data.regexp(r"^tka:v:\d+$"))
async def cb_view(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    await detail(cb, ctx, int(cb.data.split(":")[2]), role)


@router.callback_query(F.data.regexp(r"^tka:m:\d+$"))
async def cb_messages(cb: CallbackQuery, ctx: AppContext) -> None:
    """Re-send the last messages of the conversation (user's and admins') to this admin."""
    tid = int(cb.data.split(":")[2])
    rows = await ctx.db.fetchall("SELECT * FROM (SELECT * FROM ticket_msgs WHERE ticket_id=? ORDER BY id DESC LIMIT 10) "
                                 "ORDER BY id", (tid,))
    if not rows:
        return await cb.answer("پیامی ثبت نشده.", show_alert=True)
    for r in rows:
        try:
            m = await cb.bot.copy_message(cb.from_user.id, r["chat_id"], r["message_id"])
            await ctx.cleaner.track(cb.from_user.id, m.message_id, "notice", 3600)
        except TelegramAPIError:
            pass
    await cb.answer("👆 پیام‌ها ارسال شد (پیام‌های پاک‌شده نمایش داده نمی‌شوند).")


@router.callback_query(F.data.regexp(r"^tka:r:\d+$"))
async def cb_reply(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    tid = int(cb.data.split(":")[2])
    t = await tickets.get(ctx, tid)
    if not t or t["status"] == "closed":
        return await cb.answer("این تیکت بسته شده است.", show_alert=True)
    await ask(cb, state, "tk_reply", f"✉️ پاسخ خود به {KIND_NAME[t['kind']]} #{tid} را بفرستید.\n"
              "<i>متن، عکس، فایل، ویس... هر چه بفرستید عیناً برای کاربر ارسال می‌شود.</i>", f"tka:v:{tid}", tid=tid)


@on_input("tk_reply")
async def in_reply(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    tid = d["tid"]
    t = await tickets.get(ctx, tid)
    if not t or t["status"] == "closed":
        await flash(msg, "این تیکت بسته شده است.")
    elif not tickets.content_type(msg):
        await flash(msg, "⚠️ این نوع پیام قابل ارسال نیست.")
        return await ask(msg, state, "tk_reply", f"✉️ پاسخ تیکت #{tid} را بفرستید.", f"tka:v:{tid}", tid=tid)
    elif await tickets.admin_reply(msg.bot, ctx, tid, msg):
        await flash(msg, f"✅ پاسخ برای کاربر ارسال شد (#{tid}).", seconds=8)
    else:
        await flash(msg, "❌ ارسال نشد؛ کاربر ربات را بلاک کرده یا در دسترس نیست.")
    await detail(msg, ctx, tid, await ctx.role_of(msg.from_user.id))


@router.callback_query(F.data.regexp(r"^tka:c:\d+$"))
async def cb_close(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    tid = int(cb.data.split(":")[2])
    if not await tickets.close(cb.bot, ctx, tid, cb.from_user.id):
        await cb.answer("این تیکت قبلاً بسته شده است.", show_alert=True)
    await detail(cb, ctx, tid, role)


@router.callback_query(F.data.regexp(r"^tka:x:\d+$"))
async def cb_reject(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    tid = int(cb.data.split(":")[2])
    t = await tickets.get(ctx, tid)
    if not t or t["status"] == "closed":
        return await cb.answer("این تیکت قبلاً بسته شده است.", show_alert=True)
    await ask(cb, state, "tk_reject", f"🚫 دلیل رد تیکت #{tid} را بنویسید (برای کاربر ارسال می‌شود).\n"
              "برای دلیل پیش‌فرض یک نقطه «.» بفرستید.", f"tka:v:{tid}", tid=tid)


@on_input("tk_reject")
async def in_reject(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    reason = (msg.text or "").strip()
    reason = "درخواست شما قابل پیگیری نیست." if reason in ("", ".") else reason[:300]
    if not await tickets.close(msg.bot, ctx, d["tid"], msg.from_user.id, reason=reason, reject=True):
        await flash(msg, "این تیکت قبلاً بسته شده است.")
    await detail(msg, ctx, d["tid"], await ctx.role_of(msg.from_user.id))


@router.callback_query(F.data.regexp(r"^tka:o:\d+$"))
async def cb_reopen(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    tid = int(cb.data.split(":")[2])
    if await tickets.reopen(ctx, tid):
        await ctx.audit(cb.from_user.id, "ticket_reopen", f"#{tid}")
    await detail(cb, ctx, tid, role)


@router.callback_query(F.data == "adm:svc:t")
async def cb_service_toggle(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    """Switch the 'service request' button of the main menu on/off."""
    from .categories import cat_screen
    if not can(role, "settings"):
        return await cb.answer("فقط ادمین‌های تنظیمات.", show_alert=True)
    await ctx.db.execute("UPDATE menu_items SET enabled=1-enabled WHERE kind='service'")
    await ctx.audit(cb.from_user.id, "service_toggle")
    await cat_screen(cb, ctx, role, "support")
