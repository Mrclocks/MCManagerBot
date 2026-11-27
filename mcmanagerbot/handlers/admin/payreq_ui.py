"""Admin side of free payments: review receipts, lists, and creating a payment request from a support ticket."""
from __future__ import annotations

import time

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.perms import can
from ...core.utils import fmt_usd, parse_number
from ...services import payreq, tickets
from ...ui import ab, flash, kb, send, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-payreq"), "orders")               # review + lists (also approvers)
create_router = guard(Router(name="admin-payreq-create"), "support")  # sending a request from a ticket

PAGE = 8
GROUPS = {
    "pending": ("🔎 در انتظار تایید", ("pending_review",)),
    "open": ("⏳ در انتظار پرداخت کاربر", ("awaiting_payment", "awaiting_receipt", "rejected")),
    "done": ("🗂 تاریخچه", ("paid", "cancelled", "expired")),
}


def _marks(states) -> str:
    return ",".join("?" * len(states))


async def counts(ctx: AppContext) -> dict[str, int]:
    return {g: await ctx.db.scalar(f"SELECT COUNT(*) FROM pay_requests WHERE status IN ({_marks(st)})", st, 0)
            for g, (_, st) in GROUPS.items()}


# ----------------------------------------------------------------------------- lists
async def home(event, ctx: AppContext) -> None:
    c = await counts(ctx)
    rows = [[ab(f"{label} ({c[g]})", f"prq:l:{g}:0")] for g, (label, _) in GROUPS.items()]
    rows.append([ab("🔙 بازگشت", "adm:ord")])
    await show(event, "💳 <b>پرداخت‌های آزاد</b>\nدونیت، پرداخت خدمات و درخواست‌های پرداختی که از پشتیبانی فرستاده‌اید.",
               kb(*rows))


@router.callback_query(F.data == "adm:pq")
async def cb_home(cb: CallbackQuery, ctx: AppContext) -> None:
    await home(cb, ctx)


@router.callback_query(F.data.regexp(r"^prq:l:\w+:\d+$"))
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, g, page_s = cb.data.split(":")
    if g not in GROUPS:
        return await home(cb, ctx)
    label, states = GROUPS[g]
    page = int(page_s)
    total = await ctx.db.scalar(f"SELECT COUNT(*) FROM pay_requests WHERE status IN ({_marks(states)})", states, 0)
    rows = await ctx.db.fetchall(
        f"SELECT p.*, u.first_name FROM pay_requests p LEFT JOIN users u ON u.id=p.user_id "
        f"WHERE p.status IN ({_marks(states)}) ORDER BY p.id DESC LIMIT ? OFFSET ?", (*states, PAGE, page * PAGE))
    buttons = [[ab(f"{payreq.KIND_ICON[p['kind']]} #{p['id']} • {p['first_name'] or p['user_id']} • {fmt_usd(p['amount'])}",
                   f"prq:v:{p['id']}")] for p in rows]
    nav = []
    if page > 0:
        nav.append(ab("◀️", f"prq:l:{g}:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(ab("▶️", f"prq:l:{g}:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([ab("🔙 بازگشت", "adm:pq")])
    await show(cb, f"{label} — {total} مورد" + ("" if rows else "\n\n<i>موردی نیست.</i>"), kb(*buttons))


async def detail(event, ctx: AppContext, rid: int) -> None:
    r = await payreq.get(ctx, rid)
    if not r:
        return await home(event, ctx)
    rows = []
    if r["status"] == "pending_review":
        rows.append([ab("✅ تایید", f"prq:ok:{rid}", "success"), ab("❌ رد", f"prq:no:{rid}", "danger")])
    if r["receipt_kind"] in ("photo", "document"):
        rows.append([ab("🖼 نمایش رسید", f"prq:rcpt:{rid}")])
    if r["status"] in payreq.OPEN:
        rows.append([ab("🚫 لغو درخواست", f"prq:cx:{rid}", "danger")])
    if r["ticket_id"]:
        rows.append([ab("🎫 تیکت", f"tka:v:{r['ticket_id']}")])
    rows.append([ab("🔙 بازگشت", "adm:pq")])
    await show(event, await payreq.card(ctx, r, limit=3500), kb(*rows))


@router.callback_query(F.data.regexp(r"^prq:v:\d+$"))
async def cb_view(cb: CallbackQuery, ctx: AppContext) -> None:
    await detail(cb, ctx, int(cb.data.split(":")[2]))


@router.callback_query(F.data.regexp(r"^prq:rcpt:\d+$"))
async def cb_receipt(cb: CallbackQuery, ctx: AppContext) -> None:
    r = await payreq.get(ctx, int(cb.data.split(":")[2]))
    if r and r["receipt_file_id"]:
        fn = cb.bot.send_photo if r["receipt_kind"] == "photo" else cb.bot.send_document
        m = await fn(cb.from_user.id, r["receipt_file_id"], caption=f"رسید #{r['id']}")
        await ctx.cleaner.track(cb.from_user.id, m.message_id, "notice", 3600)


# ----------------------------------------------------------------------------- decisions
def by(event) -> str:
    from ...core.htmlutil import esc
    return esc(event.from_user.full_name)


@router.callback_query(F.data.regexp(r"^prq:ok:\d+$"))
async def cb_ok(cb: CallbackQuery, ctx: AppContext) -> None:
    rid = int(cb.data.split(":")[2])
    if not await payreq.transition(ctx, rid, ("pending_review",), "paid", decided_by=cb.from_user.id,
                                   decided_at=int(time.time())):
        await cb.answer("این پرداخت قبلاً بررسی شده یا دیگر در انتظار تایید نیست.", show_alert=True)
        await payreq.refresh_cards(cb.bot, ctx, rid, final=True)
        return await detail(cb, ctx, rid)
    r = await payreq.get(ctx, rid)
    await ctx.audit(cb.from_user.id, "payreq_approve", f"#{rid} {r['kind']} {r['amount']}")
    async with ctx.speak(r["user_id"]):
        text = payreq.t(ctx, r["kind"], "approved", req_id=rid)
    await send(cb.bot, r["user_id"], text, kind="keep")
    await payreq.refresh_cards(cb.bot, ctx, rid, f"✅ تایید شد — {by(cb)}", final=True)
    await detail(cb, ctx, rid)


@router.callback_query(F.data.regexp(r"^prq:no:\d+$"))
async def cb_no(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    rid = int(cb.data.split(":")[2])
    r = await payreq.get(ctx, rid)
    if not r or r["status"] != "pending_review":
        return await cb.answer("این پرداخت دیگر در انتظار تایید نیست.", show_alert=True)
    await ask(cb, state, "pq_reject", f"❌ دلیل رد پرداخت #{rid} را بنویسید (برای کاربر ارسال می‌شود).\n"
              "برای دلیل پیش‌فرض یک نقطه «.» بفرستید.", f"prq:v:{rid}", rid=rid)


@on_input("pq_reject")
async def in_reject(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    rid = d["rid"]
    reason = (msg.text or "").strip()
    reason = "پرداخت پیدا نشد یا رسید معتبر نیست." if reason in (".", "") else reason[:300]
    if not await payreq.transition(ctx, rid, ("pending_review",), "rejected", reject_reason=reason,
                                   decided_by=msg.from_user.id, decided_at=int(time.time())):
        await flash(msg, "این پرداخت قبلاً بررسی شده است.")
        return await detail(msg, ctx, rid)
    r = await payreq.get(ctx, rid)
    await ctx.audit(msg.from_user.id, "payreq_reject", f"#{rid}: {reason}")
    async with ctx.speak(r["user_id"]):
        text = payreq.t(ctx, r["kind"], "rejected", req_id=rid, reason=reason)
        markup = kb([payreq.btn(ctx, r["kind"], "resend", f"pay:paid:{rid}")],
                    [payreq.btn(ctx, r["kind"], "cancel", f"pay:cancel:{rid}")])
    await send(msg.bot, r["user_id"], text, markup, kind="action")
    await payreq.refresh_cards(msg.bot, ctx, rid, f"❌ رد شد — {by(msg)}", final=True)
    await detail(msg, ctx, rid)


@router.callback_query(F.data.regexp(r"^prq:cx:\d+$"))
async def cb_cancel(cb: CallbackQuery, ctx: AppContext) -> None:
    rid = int(cb.data.split(":")[2])
    await show(cb, f"🚫 درخواست پرداخت #{rid} لغو شود؟ (به کاربر اطلاع داده می‌شود)",
               kb([ab("✅ بله، لغو کن", f"prq:cxok:{rid}", "danger"), ab("↩️ نه", f"prq:v:{rid}")]))


@router.callback_query(F.data.regexp(r"^prq:cxok:\d+$"))
async def cb_cancel_ok(cb: CallbackQuery, ctx: AppContext) -> None:
    rid = int(cb.data.split(":")[2])
    if await payreq.transition(ctx, rid, payreq.OPEN, "cancelled", decided_by=cb.from_user.id,
                               decided_at=int(time.time())):
        r = await payreq.get(ctx, rid)
        await ctx.audit(cb.from_user.id, "payreq_cancel", f"#{rid}")
        async with ctx.speak(r["user_id"]):
            text = payreq.t(ctx, r["kind"], "cancelled", req_id=rid)
        await send(cb.bot, r["user_id"], text, kind="notice", ttl=86400)
        await payreq.refresh_cards(cb.bot, ctx, rid, f"🚫 لغو شد — {by(cb)}", final=True)
    await detail(cb, ctx, rid)


# ----------------------------------------------------------------------------- create from a support ticket
def manual_allowed(ctx: AppContext, role: str | None) -> bool:
    return can(role, "wallets") or bool(ctx.settings.get("manual_wallet_admins"))


@create_router.callback_query(F.data.regexp(r"^tka:p:\d+$"))
async def cb_start(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    tid = int(cb.data.split(":")[2])
    t = await tickets.get(ctx, tid)
    if not t or t["status"] == "closed":
        return await cb.answer("این تیکت بسته شده است.", show_alert=True)
    if not await payreq.all_wallets(ctx) and not manual_allowed(ctx, await ctx.role_of(cb.from_user.id)):
        return await cb.answer("هیچ ولت فعالی ثبت نشده است (پنل ← فروش و پرداخت).", show_alert=True)
    await ask(cb, state, "pq_amount", f"💳 <b>درخواست پرداخت برای تیکت #{tid}</b>\n\n"
              "مبلغ را به <b>دلار</b> بفرستید (مثلاً <code>25</code> یا <code>12.5</code>).", f"tka:v:{tid}", tid=tid)


@on_input("pq_amount")
async def in_amount(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    tid = d["tid"]
    v = parse_number(msg.text)
    if v is None or not 0 < v <= payreq.MAX_AMOUNT:
        await flash(msg, f"⚠️ مبلغ نامعتبر (بین 0.01 تا {payreq.MAX_AMOUNT}).")
        return await ask(msg, state, "pq_amount", "💳 مبلغ را به دلار بفرستید.", f"tka:v:{tid}", tid=tid)
    cents = int(round(v * 100))
    role = await ctx.role_of(msg.from_user.id)
    wallets = await payreq.all_wallets(ctx)
    rows = [[ab(f"{w['network']} — {w['address'][:6]}…{w['address'][-4:]}", f"prq:w:{tid}:{cents}:{w['id']}")]
            for w in wallets]
    if manual_allowed(ctx, role):
        rows.append([ab("✍️ وارد کردن آدرس دستی", f"prq:m:{tid}:{cents}")])
    rows.append([ab("🔙 انصراف", f"tka:v:{tid}")])
    extra = "" if wallets else "\n\n⚠️ <i>ولتی ثبت نشده؛ آدرس را دستی وارد کنید.</i>"
    await show(msg, f"💳 مبلغ: <b>{fmt_usd(cents / 100)}</b>\nولت پرداخت را انتخاب کنید:{extra}", kb(*rows))


@create_router.callback_query(F.data.regexp(r"^prq:w:\d+:\d+:\d+$"))
async def cb_wallet(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, tid, cents, wid = cb.data.split(":")
    w = await ctx.db.fetchone("SELECT * FROM wallets WHERE id=? AND enabled=1", (int(wid),))
    if not w:
        return await cb.answer("این ولت دیگر فعال نیست.", show_alert=True)
    await ask(cb, state, "pq_note", "📝 توضیح کوتاه برای کاربر بنویسید (بابت چه چیزی؟) یا یک نقطه «.» بفرستید.",
              f"tka:v:{tid}", tid=int(tid), cents=int(cents), network=w["network"], address=w["address"])


@create_router.callback_query(F.data.regexp(r"^prq:m:\d+:\d+$"))
async def cb_manual(cb: CallbackQuery, ctx: AppContext, state: FSMContext, role: str | None) -> None:
    if not manual_allowed(ctx, role):
        return await cb.answer("فقط مالک (یا ادمین‌هایی که مالک اجازه داده) می‌توانند آدرس دستی وارد کنند.",
                               show_alert=True)
    _, _, tid, cents = cb.data.split(":")
    await ask(cb, state, "pq_man_net", "✍️ نام شبکه/ارز را بفرستید (مثلاً <code>USDT (TRC20)</code>).",
              f"tka:v:{tid}", tid=int(tid), cents=int(cents))


@on_input("pq_man_net")
async def in_man_net(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    net = (msg.text or "").strip()[:40]
    if not net:
        await flash(msg, "⚠️ نام خالی است.")
        return await ask(msg, state, "pq_man_net", "✍️ نام شبکه/ارز را بفرستید.", f"tka:v:{d['tid']}", tid=d["tid"],
                         cents=d["cents"])
    await ask(msg, state, "pq_man_addr", f"✍️ آدرس ولت <b>{net}</b> را بفرستید.", f"tka:v:{d['tid']}",
              tid=d["tid"], cents=d["cents"], network=net)


@on_input("pq_man_addr")
async def in_man_addr(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    from .wallets_ui import valid_address
    addr = (msg.text or "").strip()
    if not valid_address(addr):
        await flash(msg, "⚠️ آدرس نامعتبر است.")
        return await ask(msg, state, "pq_man_addr", f"✍️ آدرس ولت {d['network']} را بفرستید.", f"tka:v:{d['tid']}",
                         tid=d["tid"], cents=d["cents"], network=d["network"])
    await ask(msg, state, "pq_note", "📝 توضیح کوتاه برای کاربر بنویسید (بابت چه چیزی؟) یا یک نقطه «.» بفرستید.",
              f"tka:v:{d['tid']}", tid=d["tid"], cents=d["cents"], network=d["network"], address=addr)


@on_input("pq_note")
async def in_note(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    note = (msg.text or "").strip()
    note = "" if note in (".", "") else note[:200]
    tid = d["tid"]
    t = await tickets.get(ctx, tid)
    if not t or t["status"] == "closed":
        await flash(msg, "این تیکت بسته شده است.")
    else:
        rid = await payreq.create(ctx, "support", t["user_id"], d["cents"] / 100, ticket_id=tid, note=note,
                                  network=d["network"], address=d["address"], created_by=msg.from_user.id)
        async with ctx.speak(t["user_id"]):
            r = await payreq.get(ctx, rid)
            text, markup = await payreq.request_text(ctx, r), payreq.user_markup(ctx, r)
        sent = await send(msg.bot, t["user_id"], text, markup, kind="action", ticket_id=tid)
        if sent is None:
            await payreq.transition(ctx, rid, ("awaiting_payment",), "cancelled")
            await flash(msg, "❌ ارسال نشد؛ کاربر ربات را بلاک کرده یا در دسترس نیست.")
        else:
            await tickets.add_msg(ctx, tid, "admin", t["user_id"], sent.message_id,
                                  f"💳 درخواست پرداخت {fmt_usd(d['cents'] / 100)}", admin_id=msg.from_user.id)
            await ctx.audit(msg.from_user.id, "payreq_create", f"#{rid} ticket #{tid} {d['cents'] / 100}$")
            await flash(msg, f"✅ درخواست پرداخت #{rid} برای کاربر ارسال شد.", seconds=8)
    from .tickets_ui import detail as ticket_detail
    await ticket_detail(msg, ctx, tid, await ctx.role_of(msg.from_user.id))
