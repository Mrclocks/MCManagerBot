"""Admin side of payments: review receipts, lists, and creating a payment request under a conversation."""
from __future__ import annotations

import time

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import Html, admin_html, as_html, esc
from ...core.perms import can
from ...core.utils import fmt_usd, parse_number
from ...services import payreq, tickets
from ...ui import ab, flash, kb, show
from . import origins
from .inbox_ui import back_cb as inbox_back
from .guards import guard
from .inputs import ask, on_input
from .tickets_ui import detail as ticket_detail
from .wallets_ui import valid_address

router = guard(Router(name="admin-payreq"), "payments")             # review + lists (also approvers)
create_router = guard(Router(name="admin-payreq-create"), "support")  # sending a request under a conversation

PAGE = 8
GROUPS = {
    "pending": ("🔎 در انتظار تایید", ("pending_review",)),
    "open": ("⏳ در انتظار پرداخت کاربر", ("awaiting_payment", "awaiting_receipt", "rejected")),
    "done": ("🗂 تاریخچه", ("paid", "cancelled", "expired")),
}
GROUP_CODE = {"pending": "p", "open": "o", "done": "d"}
_GROUP_OF = {v: k for k, v in GROUP_CODE.items()}


def _marks(states) -> str:
    return ",".join("?" * len(states))


async def counts(ctx: AppContext) -> dict[str, int]:
    return {g: await ctx.db.scalar(f"SELECT COUNT(*) FROM pay_requests WHERE status IN ({_marks(st)})", st, 0)
            for g, (_, st) in GROUPS.items()}


def home_cb(came_from: str) -> str:
    return "adm:pq:h" if came_from == "h" else "adm:pq"


def back_of(origin: str) -> str:
    """Back target of a payment's detail screen: where it was opened from, else the pending list."""
    first, rest = origins.split(origin)
    if len(first) >= 4 and first[0] == "l" and first[1] in _GROUP_OF and first[2] in "hc" and first[3:].isdecimal():
        return f"prq:l:{_GROUP_OF[first[1]]}:{first[3:]}:{first[2]}"
    if first[:1] == "t" and first[1:].isdecimal():
        return origins.fit(f"tka:v:{first[1:]}", rest or "c")
    if first[:1] == "u" and first[1:].isdecimal():
        return origins.fit(f"usr:{first[1:]}", rest)
    if first[:1] == "i" and inbox_back(first):
        return inbox_back(first)
    return "prq:l:pending:0:c"


# ----------------------------------------------------------------------------- lists
async def home(event, ctx: AppContext, came_from: str = "c") -> None:
    c = await counts(ctx)
    rows = [[ab(f"{label} ({c[g]})", f"prq:l:{g}:0:{came_from}")] for g, (label, _) in GROUPS.items()]
    rows.append([ab("🔙 بازگشت", "adm:home")])
    await show(event, "💳 <b>پرداخت‌ها</b>\nدونیت‌ها و درخواست‌های پرداختی که زیر گفتگوها فرستاده‌اید.", kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:pq(:h)?$"))
async def cb_home(cb: CallbackQuery, ctx: AppContext) -> None:
    await home(cb, ctx, "h" if cb.data.endswith(":h") else "c")


@router.callback_query(F.data.regexp(r"^prq:l:(pending|open|done):\d+:[hc]$"))
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, g, page_s, came_from = cb.data.split(":")
    label, states = GROUPS[g]
    page = int(page_s)
    total = await ctx.db.scalar(f"SELECT COUNT(*) FROM pay_requests WHERE status IN ({_marks(states)})", states, 0)
    rows = await ctx.db.fetchall(
        f"SELECT p.*, u.first_name FROM pay_requests p LEFT JOIN users u ON u.id=p.user_id "
        f"WHERE p.status IN ({_marks(states)}) ORDER BY p.id DESC LIMIT ? OFFSET ?", (*states, PAGE, page * PAGE))
    origin = f"l{GROUP_CODE[g]}{came_from}{page}"
    buttons = [[ab(f"{payreq.KIND_ICON[p['kind']]} #{p['id']} • {p['first_name'] or p['user_id']} • {fmt_usd(p['amount'])}",
                   f"prq:v:{p['id']}:{origin}")] for p in rows]
    nav = []
    if page > 0:
        nav.append(ab("◀️", f"prq:l:{g}:{page - 1}:{came_from}"))
    if (page + 1) * PAGE < total:
        nav.append(ab("▶️", f"prq:l:{g}:{page + 1}:{came_from}"))
    if nav:
        buttons.append(nav)
    buttons.append([ab("🔙 بازگشت", home_cb(came_from))])
    await show(cb, f"{label} — {total} مورد" + ("" if rows else "\n\n<i>موردی نیست.</i>"), kb(*buttons))


async def detail(event, ctx: AppContext, rid: int, origin: str = "c") -> None:
    r = await payreq.get(ctx, rid)
    if not r:
        return await show(event, "این پرداخت پیدا نشد.", kb([ab("🔙 بازگشت", back_of(origin))]))
    rows = []
    if r["status"] == "pending_review":
        rows.append([ab("✅ تایید", origins.fit(f"prq:ok:{rid}", origin), "success"),
                     ab("❌ رد", origins.fit(f"prq:no:{rid}", origin), "danger")])
    if r["receipt_kind"] in ("photo", "document"):
        rows.append([ab("🖼 نمایش رسید", f"prq:rcpt:{rid}")])
    if r["status"] in payreq.OPEN:
        rows.append([ab("🚫 لغو درخواست", origins.fit(f"prq:cx:{rid}", origin))])
    here = origins.chain(f"p{rid}", origin)
    if r["ticket_id"]:
        rows.append([ab("🎫 گفتگو", origins.fit(f"tka:v:{r['ticket_id']}", here))])
    rows.append([ab("👤 پروفایل کاربر", origins.fit(f"usr:{r['user_id']}", here))])
    rows.append([ab("🔙 بازگشت", back_of(origin))])
    await show(event, await payreq.card(ctx, r, limit=3500), kb(*rows))


@router.callback_query(F.data.regexp(r"^prq:v:\d+(:\w+)?$"))
async def cb_view(cb: CallbackQuery, ctx: AppContext) -> None:
    await detail(cb, ctx, int(cb.data.split(":")[2]), origins.of(cb.data))


@router.callback_query(F.data.regexp(r"^prq:rcpt:\d+$"))
async def cb_receipt(cb: CallbackQuery, ctx: AppContext) -> None:
    r = await payreq.get(ctx, int(cb.data.split(":")[2]))
    if r and r["receipt_file_id"]:
        fn = cb.bot.send_photo if r["receipt_kind"] == "photo" else cb.bot.send_document
        m = await fn(cb.from_user.id, r["receipt_file_id"], caption=f"رسید #{r['id']}")
        await ctx.cleaner.track(cb.from_user.id, m.message_id, "notice", 3600)


# ----------------------------------------------------------------------------- decisions
def by(event) -> str:
    return esc(event.from_user.full_name)


@router.callback_query(F.data.regexp(r"^prq:ok:\d+(:\w+)?$"))
async def cb_ok(cb: CallbackQuery, ctx: AppContext) -> None:
    rid, origin = int(cb.data.split(":")[2]), origins.of(cb.data)
    if not await payreq.transition(ctx, rid, ("pending_review",), "paid", decided_by=cb.from_user.id,
                                   decided_at=int(time.time())):
        await cb.answer("این پرداخت قبلاً بررسی شده یا دیگر در انتظار تایید نیست.", show_alert=True)
        return await detail(cb, ctx, rid, origin)
    r = await payreq.get(ctx, rid)
    await ctx.audit(cb.from_user.id, "payreq_approve", f"#{rid} {r['kind']} {r['amount']}")
    text = payreq.t(ctx, r["kind"], "approved", req_id=rid, amount=fmt_usd(r["amount"]))
    await payreq.tell(cb.bot, ctx, r, text)                             # thank-you message to the user
    # the approved amount is now part of the bot's report (📊 آمار)
    total = await ctx.db.scalar("SELECT COALESCE(SUM(amount),0) FROM pay_requests WHERE status='paid' AND kind=?",
                                (r["kind"],), 0)
    status = f"✅ تایید شد — {by(cb)}\n📊 به گزارش اضافه شد؛ مجموع {payreq.KIND_FA[r['kind']]} تاییدشده: {fmt_usd(total)}"
    await payreq.refresh_cards(cb.bot, ctx, rid, status, final=True)
    await detail(cb, ctx, rid, origin)


@router.callback_query(F.data.regexp(r"^prq:no:\d+(:\w+)?$"))
async def cb_no(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    rid, origin = int(cb.data.split(":")[2]), origins.of(cb.data)
    r = await payreq.get(ctx, rid)
    if not r or r["status"] != "pending_review":
        return await cb.answer("این پرداخت دیگر در انتظار تایید نیست.", show_alert=True)
    await ask(cb, state, "pq_reject", f"❌ دلیل رد پرداخت #{rid} را بنویسید (برای کاربر ارسال می‌شود).\n"
              "برای دلیل پیش‌فرض یک نقطه «.» بفرستید.", origins.fit(f"prq:v:{rid}", origin), rid=rid, origin=origin)


@on_input("pq_reject")
async def in_reject(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    rid, origin = d["rid"], d.get("origin", "c")
    typed = (msg.text or "").strip()
    reason = "پرداخت پیدا نشد یا رسید معتبر نیست." if typed in (".", "") else admin_html(msg)
    if not await payreq.transition(ctx, rid, ("pending_review",), "rejected", reject_reason=reason,
                                   decided_by=msg.from_user.id, decided_at=int(time.time())):
        await flash(msg, "این پرداخت قبلاً بررسی شده است.")
        return await detail(msg, ctx, rid, origin)
    r = await payreq.get(ctx, rid)
    await ctx.audit(msg.from_user.id, "payreq_reject", f"#{rid}: {reason}")
    text = payreq.t(ctx, r["kind"], "rejected", req_id=rid, reason=Html(as_html(reason)))
    await payreq.tell(msg.bot, ctx, r, text, [payreq.btn(ctx, r["kind"], "resend", f"pay:paid:{rid}")],
                      [payreq.btn(ctx, r["kind"], "cancel", f"pay:cancel:{rid}")], kind="action")
    await payreq.refresh_cards(msg.bot, ctx, rid, f"❌ رد شد — {by(msg)}", final=True)
    await detail(msg, ctx, rid, origin)


@router.callback_query(F.data.regexp(r"^prq:cx:\d+(:\w+)?$"))
async def cb_cancel(cb: CallbackQuery, ctx: AppContext) -> None:
    rid, origin = int(cb.data.split(":")[2]), origins.of(cb.data)
    await show(cb, f"🚫 درخواست پرداخت #{rid} لغو شود؟ (به کاربر اطلاع داده می‌شود)",
               kb([ab("✅ بله، لغو کن", origins.fit(f"prq:cxok:{rid}", origin)), ab("↩️ نه", origins.fit(f"prq:v:{rid}", origin))]))


@router.callback_query(F.data.regexp(r"^prq:cxok:\d+(:\w+)?$"))
async def cb_cancel_ok(cb: CallbackQuery, ctx: AppContext) -> None:
    rid, origin = int(cb.data.split(":")[2]), origins.of(cb.data)
    if await payreq.transition(ctx, rid, payreq.OPEN, "cancelled", decided_by=cb.from_user.id,
                               decided_at=int(time.time())):
        r = await payreq.get(ctx, rid)
        await ctx.audit(cb.from_user.id, "payreq_cancel", f"#{rid}")
        text = payreq.t(ctx, r["kind"], "cancelled", req_id=rid)
        await payreq.tell(cb.bot, ctx, r, text, kind="notice", ttl=86400)
        await payreq.refresh_cards(cb.bot, ctx, rid, f"🚫 لغو شد — {by(cb)}", final=True)
    await detail(cb, ctx, rid, origin)


# ----------------------------------------------------------------------------- create under a conversation
def manual_allowed(ctx: AppContext, role: str | None) -> bool:
    """A wallet address typed by hand decides where the user's money goes: only the owner (who manages the wallets)
    may do that; admins pick one of the owner's wallets."""
    return can(role, "wallets")


def ticket_back(d: dict) -> str:
    return origins.fit(f"tka:v:{d['tid']}", d.get("origin", "c"))


NOTE_PROMPT = "📝 توضیح کوتاه برای کاربر بنویسید (بابت چه چیزی؟) یا یک نقطه «.» بفرستید."


@create_router.callback_query(F.data.regexp(r"^tka:p:\d+(:\w+)?$"))
async def cb_start(cb: CallbackQuery, ctx: AppContext, state: FSMContext, role: str | None) -> None:
    tid, origin = int(cb.data.split(":")[2]), origins.of(cb.data)
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        return await cb.answer("این گفتگو بسته شده است.", show_alert=True)
    if not await payreq.wallets(ctx) and not manual_allowed(ctx, role):
        return await cb.answer("هیچ ولت فعالی ثبت نشده است (پنل ← دونیت و پرداخت ← ولت‌ها).", show_alert=True)
    await ask(cb, state, "pq_amount", f"💳 <b>درخواست پرداخت برای گفتگوی #{tid}</b>\n\n"
              "مبلغ را به <b>دلار</b> بفرستید (مثلاً <code>25</code> یا <code>12.5</code>).",
              origins.fit(f"tka:v:{tid}", origin), tid=tid, origin=origin)


@on_input("pq_amount", perm="support")
async def in_amount(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    tid, origin = d["tid"], d.get("origin", "c")
    v = parse_number(msg.text)
    if v is None or not 0.01 <= v <= payreq.MAX_AMOUNT:        # (less than a cent would ask for 0$)
        await flash(msg, f"⚠️ مبلغ نامعتبر (بین 0.01 تا {payreq.MAX_AMOUNT}).")
        return await ask(msg, state, "pq_amount", "💳 مبلغ را به دلار بفرستید.", ticket_back(d), tid=tid, origin=origin)
    cents = int(round(v * 100))
    role = await ctx.role_of(msg.from_user.id)
    wallets = await payreq.wallets(ctx)
    rows = [[ab(f"{w['network']} — {w['address'][:6]}…{w['address'][-4:]}", origins.fit(f"prq:w:{tid}:{cents}:{w['id']}", origin))]
            for w in wallets]
    if manual_allowed(ctx, role):
        rows.append([ab("✍️ وارد کردن آدرس دستی", origins.fit(f"prq:m:{tid}:{cents}", origin))])
    rows.append([ab("🔙 بازگشت", origins.fit(f"tka:p:{tid}", origin)), ab("✖️ انصراف", ticket_back(d))])
    extra = "" if wallets else "\n\n⚠️ <i>ولتی ثبت نشده؛ آدرس را دستی وارد کنید.</i>"
    await show(msg, f"💳 مبلغ: <b>{fmt_usd(cents / 100)}</b>\nولت پرداخت را انتخاب کنید:{extra}", kb(*rows))


@create_router.callback_query(F.data.regexp(r"^prq:w:\d+:\d+:\d+(:\w+)?$"))
async def cb_wallet(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    tid, cents, wid = int(parts[2]), int(parts[3]), int(parts[4])
    origin = parts[5] if len(parts) > 5 else "c"
    w = await ctx.db.fetchone("SELECT * FROM wallets WHERE id=? AND enabled=1", (wid,))
    if not w:
        return await cb.answer("این ولت دیگر فعال نیست.", show_alert=True)
    await ask(cb, state, "pq_note", NOTE_PROMPT, origins.fit(f"tka:v:{tid}", origin), tid=tid, cents=cents, origin=origin,
              network=w["network"], address=w["address"])


@create_router.callback_query(F.data.regexp(r"^prq:m:\d+:\d+(:\w+)?$"))
async def cb_manual(cb: CallbackQuery, ctx: AppContext, state: FSMContext, role: str | None) -> None:
    if not manual_allowed(ctx, role):
        return await cb.answer("فقط مالک می‌تواند آدرس ولت دستی وارد کند.", show_alert=True)
    parts = cb.data.split(":")
    tid, cents = int(parts[2]), int(parts[3])
    origin = parts[4] if len(parts) > 4 else "c"
    await ask(cb, state, "pq_man_net", "✍️ نام شبکه/ارز را بفرستید (مثلاً <code>USDT (TRC20)</code>).",
              origins.fit(f"tka:v:{tid}", origin), tid=tid, cents=cents, origin=origin)


@on_input("pq_man_net", perm="wallets")
async def in_man_net(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    keep = {"tid": d["tid"], "cents": d["cents"], "origin": d.get("origin", "c")}
    net = (msg.text or "").strip()[:40]
    if not net:
        await flash(msg, "⚠️ نام خالی است.")
        return await ask(msg, state, "pq_man_net", "✍️ نام شبکه/ارز را بفرستید.", ticket_back(d), **keep)
    await ask(msg, state, "pq_man_addr", f"✍️ آدرس ولت <b>{esc(net)}</b> را بفرستید.", ticket_back(d),
              network=net, **keep)


@on_input("pq_man_addr", perm="wallets")
async def in_man_addr(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    keep = {"tid": d["tid"], "cents": d["cents"], "origin": d.get("origin", "c"), "network": d["network"]}
    addr = (msg.text or "").strip()
    if not valid_address(addr):
        await flash(msg, "⚠️ آدرس نامعتبر است.")
        return await ask(msg, state, "pq_man_addr", f"✍️ آدرس ولت {esc(d['network'])} را بفرستید.", ticket_back(d),
                         **keep)
    await ask(msg, state, "pq_note", NOTE_PROMPT, ticket_back(d), address=addr, **keep)


@on_input("pq_note", perm="support")
async def in_note(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    typed = (msg.text or "").strip()
    note = "" if typed in (".", "") else admin_html(msg, 200)
    tid = d["tid"]
    row = await tickets.get(ctx, tid)
    if not row or row["status"] == "closed":
        await flash(msg, "این گفتگو بسته شده است.")
    else:
        await send_request(msg, ctx, row, d, note)
    await ticket_detail(msg, ctx, tid, await ctx.role_of(msg.from_user.id), d.get("origin", "c"), state)


async def send_request(msg: Message, ctx: AppContext, row, d: dict, note: str) -> None:
    tid, amount = row["id"], d["cents"] / 100
    # checked again here (not only when the "type an address" button was pressed): an address that is not one of the
    # owner's enabled wallets is accepted only from the owner, whatever the conversation state says
    known = await ctx.db.scalar("SELECT 1 FROM wallets WHERE enabled=1 AND address=?", (d.get("address"),))
    if not known and not manual_allowed(ctx, await ctx.role_of(msg.from_user.id)):
        return await flash(msg, "⛔️ فقط مالک می‌تواند آدرس ولت دستی وارد کند.")
    rid = await payreq.create(ctx, "support", row["user_id"], amount, ticket_id=tid, note=note,
                              network=d["network"], address=d["address"], created_by=msg.from_user.id)
    # the request is part of the conversation (its line shows it with its live status) and reaches the user as the
    # conversation's notification, with a "pay" button (also under the conversation's screen while it is unpaid)
    await tickets.add_msg(ctx, tid, "admin", msg.chat.id, 0, f"💳 درخواست پرداخت {fmt_usd(amount)}",
                          admin_id=msg.from_user.id, req_id=rid)
    if not await payreq.notify_request(msg.bot, ctx, await payreq.get(ctx, rid)):
        await payreq.transition(ctx, rid, ("awaiting_payment",), "cancelled")
        await ctx.db.execute("DELETE FROM ticket_msgs WHERE req_id=?", (rid,))
        # (the status follows the remaining messages: a user message that arrived meanwhile keeps it "open")
        await ctx.db.execute("UPDATE tickets SET status=? WHERE id=? AND status<>'closed'",
                             (await tickets.status_from_messages(ctx, tid), tid))
        return await flash(msg, "❌ ارسال نشد؛ کاربر ربات را بلاک کرده یا در دسترس نیست.")
    await tickets.retire_cards(msg.bot, ctx, tid)                    # answered: the cards leave the admins' chats
    await ctx.audit(msg.from_user.id, "payreq_create", f"#{rid} ticket #{tid} {amount}$")
    await flash(msg, f"✅ درخواست پرداخت #{rid} برای کاربر ارسال شد.", seconds=8)
