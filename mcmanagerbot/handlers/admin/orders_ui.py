"""Order review (approve / reject / change days) and order lists."""
from __future__ import annotations

import time

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc
from ...core.utils import ascii_digits
from ...services import approval, orders, review
from ...services.orders import STATUS_NAMES
from ...ui import ab, flash, kb, send, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-orders"), "orders")

PAGE = 8
GROUPS = {
    "pending": ("🔎 در انتظار تایید", ("pending_review",)),
    "review": ("👀 تبلیغ منتظر بررسی", ("ad_review",)),
    "ad": ("📝 منتظر متن / در صف انتشار", ("awaiting_ad", "ad_ready", "publishing")),
    "active": ("🟢 فعال", ("active",)),
    "unpaid": ("⏳ پرداخت‌نشده", ("awaiting_payment", "awaiting_receipt", "rejected")),
    "done": ("🗂 تاریخچه", ("finished", "cancelled", "expired_unpaid")),
}


def _marks(states) -> str:
    return ",".join("?" * len(states))


async def counts(ctx: AppContext) -> dict[str, int]:
    out = {}
    for g, (_, states) in GROUPS.items():
        out[g] = await ctx.db.scalar(f"SELECT COUNT(*) FROM orders WHERE status IN ({_marks(states)})", states, 0)
    return out


async def home_screen(event, ctx: AppContext) -> None:
    c = await counts(ctx)
    rows = [[ab(f"{label} ({c[g]})", f"ord:l:{g}:0")] for g, (label, _) in GROUPS.items()]
    pq = await ctx.db.scalar("SELECT COUNT(*) FROM pay_requests WHERE status='pending_review'", default=0)
    rows.append([ab(f"💳 پرداخت‌های آزاد (دونیت/خدمات/پشتیبانی){f' — {pq} منتظر' if pq else ''}", "adm:pq")])
    rows.append([ab("🔙 بازگشت", "adm:home")])
    why = await orders.readiness(ctx)
    warn = f"\n\n⚠️ <b>فروش فعال نیست:</b> {why}" if why else ""
    await show(event, f"📥 <b>سفارش‌ها</b>{warn}", kb(*rows))


@router.callback_query(F.data == "adm:ord")
async def cb_home(cb: CallbackQuery, ctx: AppContext) -> None:
    await home_screen(cb, ctx)


@router.callback_query(F.data.startswith("ord:l:"))
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, g, page_s = cb.data.split(":")
    label, states = GROUPS[g]
    page = int(page_s)
    total = await ctx.db.scalar(f"SELECT COUNT(*) FROM orders WHERE status IN ({_marks(states)})", states, 0)
    rows = await ctx.db.fetchall(
        f"SELECT o.*, u.first_name FROM orders o LEFT JOIN users u ON u.id=o.user_id "
        f"WHERE o.status IN ({_marks(states)}) ORDER BY o.id DESC LIMIT ? OFFSET ?", (*states, PAGE, page * PAGE))
    buttons = [[ab(f"#{o['id']} • {o['first_name'] or o['user_id']} • {o['days']} روز • {o['total']:g}$",
                   f"ord:v:{o['id']}")] for o in rows]
    nav = []
    if page > 0:
        nav.append(ab("◀️", f"ord:l:{g}:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(ab("▶️", f"ord:l:{g}:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([ab("🔙 بازگشت", "adm:ord")])
    await show(cb, f"{label} — {total} مورد" + ("" if rows else "\n\n<i>موردی نیست.</i>"), kb(*buttons))


async def detail(event, ctx: AppContext, oid: int) -> None:
    o = await orders.get(ctx, oid)
    if not o:
        return await home_screen(event, ctx)
    text = await review.card(ctx, o, limit=3500)
    rows = []
    if o["status"] == "pending_review":
        rows += [[ab("✅ تایید", f"ord:ok:{oid}", "success"), ab("❌ رد", f"ord:no:{oid}", "danger")],
                 [ab("✏️ تغییر تعداد روز", f"ord:days:{oid}")]]
    if o["receipt_kind"] in ("photo", "document"):
        rows.append([ab("🖼 نمایش رسید", f"ord:rcpt:{oid}")])
    if o["status"] == "ad_review":
        rows += [[ab("📤 انتشار", f"ord:pub:{oid}:{o['ad_rev']}", "success"),
                  ab("✏️ نیاز به اصلاح", f"ord:adno:{oid}", "danger")],
                 [ab("👁 نمایش تبلیغ", f"ord:prev:{oid}")]]
    if o["status"] == "active":
        rows.append([ab("➕ افزودن روز", f"ord:ext:{oid}"), ab("🗑 حذف زودهنگام", f"ord:rm:{oid}", "danger")])
    if o["status"] == "ad_ready":
        rows.append([ab("🔄 انتشار / تلاش دوباره", f"ord:retry:{oid}")])
    if o["status"] in orders.OPEN_STATES + ("awaiting_ad", "ad_review", "ad_ready"):
        rows.append([ab("🚫 لغو سفارش", f"ord:cx:{oid}", "danger")])
    rows.append([ab("🔙 بازگشت", "adm:ord")])
    await show(event, text, kb(*rows))


@router.callback_query(F.data.regexp(r"^ord:v:\d+$"))
async def cb_view(cb: CallbackQuery, ctx: AppContext) -> None:
    await detail(cb, ctx, int(cb.data.split(":")[2]))


@router.callback_query(F.data.regexp(r"^ord:rcpt:\d+$"))
async def cb_receipt(cb: CallbackQuery, ctx: AppContext) -> None:
    o = await orders.get(ctx, int(cb.data.split(":")[2]))
    if o and o["receipt_file_id"]:
        send_fn = cb.bot.send_photo if o["receipt_kind"] == "photo" else cb.bot.send_document
        m = await send_fn(cb.from_user.id, o["receipt_file_id"], caption=f"رسید سفارش #{o['id']}")
        await ctx.cleaner.track(cb.from_user.id, m.message_id, "notice", 3600)


def who(cb_or_msg) -> str:
    return esc(cb_or_msg.from_user.full_name)


@router.callback_query(F.data.regexp(r"^ord:ok:\d+$"))
async def cb_ok(cb: CallbackQuery, ctx: AppContext) -> None:
    oid = int(cb.data.split(":")[2])
    res = await approval.approve(cb.bot, ctx, oid, cb.from_user.id, f"✅ تایید شد — {who(cb)}")
    if res.startswith("dup:"):
        await cb.answer(f"⛔️ این TXID قبلاً پرداخت سفارش #{res[4:]} حساب شده؛ تایید نشد. "
                        "اگر رسید تکراری است، سفارش را رد کنید.", show_alert=True)
    elif res != "ok":
        await cb.answer("این سفارش قبلاً بررسی شده یا دیگر در انتظار تایید نیست.", show_alert=True)
        await review.refresh_cards(cb.bot, ctx, oid, final=True)
    await detail(cb, ctx, oid)


@router.callback_query(F.data.regexp(r"^ord:no:\d+$"))
async def cb_no(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    oid = int(cb.data.split(":")[2])
    o = await orders.get(ctx, oid)
    if not o or o["status"] != "pending_review":
        return await cb.answer("این سفارش دیگر در انتظار تایید نیست.", show_alert=True)
    await ask(cb, state, "ord_reject", f"❌ دلیل رد سفارش #{oid} را بنویسید (به کاربر نمایش داده می‌شود).\n"
              "برای دلیل پیش‌فرض، یک نقطه «.» بفرستید.", f"ord:v:{oid}", oid=oid)


@on_input("ord_reject")
async def in_reject(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    oid = d["oid"]
    reason = (msg.text or "").strip()
    reason = "پرداخت پیدا نشد یا رسید معتبر نیست." if reason in (".", "") else reason[:300]
    if not await orders.transition(ctx, oid, ("pending_review",), "rejected", reject_reason=reason,
                                   decided_by=msg.from_user.id, decided_at=int(time.time())):
        await flash(msg, "این سفارش قبلاً بررسی شده است.")
        return await detail(msg, ctx, oid)
    o = await orders.get(ctx, oid)
    await ctx.audit(msg.from_user.id, "order_reject", f"#{oid}: {reason}")
    async with ctx.speak(o["user_id"]):
        await send(msg.bot, o["user_id"], ctx.texts.get("ads_rejected", order_id=oid, reason=reason),
                   kb([ctx.buttons.make("resend_receipt", f"ads:paid:{oid}")],
                      [ctx.buttons.make("cancel_order", f"ads:cancel:{oid}")]), kind="action", order_id=oid)
    await review.refresh_cards(msg.bot, ctx, oid, f"❌ رد شد — {who(msg)}\nدلیل: {esc(reason)}", final=True)
    await detail(msg, ctx, oid)


@router.callback_query(F.data.regexp(r"^ord:days:\d+$"))
async def cb_days(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    oid = int(cb.data.split(":")[2])
    o = await orders.get(ctx, oid)
    if not o or o["status"] != "pending_review":
        return await cb.answer("این سفارش دیگر در انتظار تایید نیست.", show_alert=True)
    await ask(cb, state, "ord_days", f"✏️ تعداد روز تبلیغ سفارش #{oid} را بفرستید (فعلاً {o['days']} روز).",
              f"ord:v:{oid}", oid=oid)


@on_input("ord_days")
async def in_days(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    t = ascii_digits((msg.text or "").strip())
    if not t.isdigit() or not 1 <= int(t) <= 3650:
        await flash(msg, "⚠️ عدد صحیح معتبر بفرستید.")
    elif await orders.transition(ctx, d["oid"], ("pending_review",), "pending_review", days=int(t)):
        await ctx.audit(msg.from_user.id, "order_days", f"#{d['oid']}={t}")
        await review.refresh_cards(msg.bot, ctx, d["oid"], f"✏️ مدت توسط {who(msg)} به {t} روز تغییر کرد")
    await detail(msg, ctx, d["oid"])


@router.callback_query(F.data.regexp(r"^ord:cx:\d+$"))
async def cb_cancel(cb: CallbackQuery, ctx: AppContext) -> None:
    oid = int(cb.data.split(":")[2])
    await show(cb, f"🚫 سفارش #{oid} لغو شود؟ (به کاربر اطلاع داده می‌شود)",
               kb([ab("✅ بله، لغو کن", f"ord:cxok:{oid}", "danger"), ab("↩️ نه", f"ord:v:{oid}")]))


@router.callback_query(F.data.regexp(r"^ord:cxok:\d+$"))
async def cb_cancel_ok(cb: CallbackQuery, ctx: AppContext) -> None:
    oid = int(cb.data.split(":")[2])
    if await orders.transition(ctx, oid, orders.OPEN_STATES + ("awaiting_ad", "ad_review", "ad_ready"), "cancelled",
                               decided_by=cb.from_user.id, decided_at=int(time.time())):
        o = await orders.get(ctx, oid)
        await ctx.audit(cb.from_user.id, "order_cancel", f"#{oid}")
        from ...services import publisher
        await publisher.drop_sources(cb.bot, ctx, oid)
        async with ctx.speak(o["user_id"]):
            await send(cb.bot, o["user_id"], ctx.texts.get("ads_cancelled", order_id=oid), kind="keep")
        await review.refresh_cards(cb.bot, ctx, oid, f"🚫 لغو شد — {who(cb)}", final=True)
    await detail(cb, ctx, oid)


# ---------------- running ads ----------------
@router.callback_query(F.data.regexp(r"^ord:retry:\d+$"))
async def cb_retry(cb: CallbackQuery, ctx: AppContext) -> None:
    from ...services import publisher
    oid = int(cb.data.split(":")[2])
    await ctx.db.execute("UPDATE orders SET attempts=0 WHERE id=? AND status='ad_ready'", (oid,))
    ok = await publisher.publish(cb.bot, ctx, oid)
    await cb.answer("✅ منتشر شد" if ok else "❌ انتشار ناموفق بود؛ دسترسی‌های ربات در گروه را بررسی کنید.",
                    show_alert=True)
    await detail(cb, ctx, oid)


@router.callback_query(F.data.regexp(r"^ord:rm:\d+$"))
async def cb_rm(cb: CallbackQuery, ctx: AppContext) -> None:
    oid = int(cb.data.split(":")[2])
    await show(cb, f"🗑 تبلیغ سفارش #{oid} همین الان از تاپیک حذف شود؟",
               kb([ab("✅ بله، حذف کن", f"ord:rmok:{oid}", "danger"), ab("↩️ نه", f"ord:v:{oid}")]))


@router.callback_query(F.data.regexp(r"^ord:rmok:\d+$"))
async def cb_rm_ok(cb: CallbackQuery, ctx: AppContext) -> None:
    from ...services import publisher
    oid = int(cb.data.split(":")[2])
    pub = await ctx.db.fetchone("SELECT * FROM publications WHERE order_id=? AND deleted_at IS NULL", (oid,))
    o = await orders.get(ctx, oid)
    if pub and o and o["status"] == "active":
        if await publisher.take_down(cb.bot, ctx, pub):
            await orders.transition(ctx, oid, ("active",), "finished")
            await ctx.audit(cb.from_user.id, "ad_removed", f"#{oid}")
            async with ctx.speak(o["user_id"]):
                await send(cb.bot, o["user_id"], ctx.texts.get("ads_removed", order_id=oid), kind="keep")
        else:
            await cb.answer("❌ حذف ممکن نشد؛ دسترسی «حذف پیام» ربات را بررسی کنید.", show_alert=True)
    await detail(cb, ctx, oid)


@router.callback_query(F.data.regexp(r"^ord:ext:\d+$"))
async def cb_ext(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    oid = int(cb.data.split(":")[2])
    await ask(cb, state, "ord_ext", "➕ چند روز به این تبلیغ اضافه شود؟ (عدد؛ برای کم کردن عدد منفی)",
              f"ord:v:{oid}", oid=oid)


@on_input("ord_ext")
async def in_ext(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    t = ascii_digits((msg.text or "").strip())
    neg = t.startswith("-")
    t = t.lstrip("-")
    if not t.isdigit() or not 1 <= int(t) <= 3650:
        await flash(msg, "⚠️ عدد صحیح معتبر بفرستید.")
    else:
        delta = (-1 if neg else 1) * int(t) * 86400
        n = await ctx.db.rowcount("UPDATE publications SET expires_at=expires_at+?, reminded=0 "
                                  "WHERE order_id=? AND deleted_at IS NULL", (delta, d["oid"]))
        if n:
            await ctx.audit(msg.from_user.id, "ad_extend", f"#{d['oid']} {t}d{'-' if neg else '+'}")
            o = await orders.get(ctx, d["oid"])
            pub = await ctx.db.fetchone("SELECT expires_at FROM publications WHERE order_id=? AND deleted_at IS NULL",
                                        (d["oid"],))
            if o and pub:
                from ...core import i18n, jdate
                async with ctx.speak(o["user_id"]) as lang:
                    change = i18n.tr("change_down" if neg else "change_up", n=t)
                    await send(msg.bot, o["user_id"], ctx.texts.get("ads_extended", order_id=d["oid"], change=change,
                                                                    end=jdate.fmt(pub["expires_at"], ctx.tz, lang=lang)),
                               kind="keep")
    await detail(msg, ctx, d["oid"])


# ---------------- manual publishing: admin reviews the ad itself ----------------
@router.callback_query(F.data.regexp(r"^ord:prev:\d+$"))
async def cb_prev(cb: CallbackQuery, ctx: AppContext) -> None:
    oid = int(cb.data.split(":")[2])
    src = await ctx.db.fetchall("SELECT * FROM ad_sources WHERE order_id=? ORDER BY message_id", (oid,))
    if src:
        for m in await cb.bot.forward_messages(cb.from_user.id, src[0]["chat_id"], [x["message_id"] for x in src]):
            await ctx.cleaner.track(cb.from_user.id, m.message_id, "notice", 3600)


@router.callback_query(F.data.regexp(r"^ord:pub:\d+(:\d+)?$"))
async def cb_pub(cb: CallbackQuery, ctx: AppContext) -> None:
    from ...services import publisher
    parts = cb.data.split(":")
    oid = int(parts[2])
    o = await orders.get(ctx, oid)
    if o and len(parts) > 3 and int(parts[3]) != o["ad_rev"]:
        return await cb.answer("✏️ کاربر بعد از این پیش‌نمایش تبلیغ را ویرایش کرده؛ نسخه‌ی جدید برایتان ارسال شده است.",
                               show_alert=True)
    if not await orders.transition(ctx, oid, ("ad_review",), "ad_ready"):
        await cb.answer("این تبلیغ قبلاً بررسی شده است.", show_alert=True)
        return await detail(cb, ctx, oid)
    await ctx.audit(cb.from_user.id, "ad_approve", f"#{oid}")
    await ctx.cleaner.finalize_order(oid)
    ok = await publisher.publish(cb.bot, ctx, oid)
    note = "✅ منتشر شد" if ok else "⚠️ انتشار فعلاً انجام نشد؛ ربات خودکار دوباره تلاش می‌کند"
    await show(cb, f"{note} — سفارش #{oid} ({who(cb)})", kb([ab("📥 سفارش", f"ord:v:{oid}")]))


@router.callback_query(F.data.regexp(r"^ord:adno:\d+$"))
async def cb_adno(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    oid = int(cb.data.split(":")[2])
    o = await orders.get(ctx, oid)
    if not o or o["status"] != "ad_review":
        return await cb.answer("این تبلیغ دیگر در انتظار بررسی نیست.", show_alert=True)
    await ask(cb, state, "ord_adno", f"✏️ دلیل/اصلاح لازم برای تبلیغ سفارش #{oid} را بنویسید (برای کاربر ارسال می‌شود).",
              f"ord:v:{oid}", oid=oid)


@on_input("ord_adno")
async def in_adno(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    oid = d["oid"]
    reason = (msg.text or "").strip()[:300] or "لطفاً تبلیغ را اصلاح کنید."
    if await orders.transition(ctx, oid, ("ad_review",), "awaiting_ad"):
        o = await orders.get(ctx, oid)
        from ...services import publisher
        await publisher.drop_sources(msg.bot, ctx, oid)
        await ctx.audit(msg.from_user.id, "ad_reject", f"#{oid}: {reason}")
        async with ctx.speak(o["user_id"]):
            await send(msg.bot, o["user_id"], ctx.texts.get("ads_ad_rejected", order_id=oid, reason=reason),
                       kb([ctx.buttons.make("send_ad", f"ads:ad:{oid}")]), kind="action", order_id=oid)
        await ctx.cleaner.finalize_order(oid)
    await detail(msg, ctx, oid)
