"""Ad purchase flow for users: duration -> invoice -> receipt (phase 3) -> ad content (phase 4)."""
from __future__ import annotations

import asyncio
import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from ..context import AppContext
from ..core import jdate
from ..core import i18n
from ..core.htmlutil import esc, plain
from ..core.utils import ascii_digits, fmt_num, fmt_usd
from ..services import chains, orders, payments, pricing, publisher, review
from ..ui import flash, kb, send, show

router = Router(name="ads")
_locks: dict[int, asyncio.Lock] = {}


class Ads(StatesGroup):
    custom_days = State()
    receipt = State()
    content = State()       # phase 4


def home_row(ctx: AppContext):
    return [ctx.buttons.make("home", "menu:home")]


async def start_screen(event, ctx: AppContext, role: str | None = None) -> None:
    why = await orders.readiness(ctx)
    if why:
        hint = f"\n\n<i>(پیام برای ادمین: {why})</i>" if role else ""
        await show(event, ctx.texts.get("ads_unavailable") + hint, kb(home_row(ctx)))
        return
    s = ctx.settings
    rows, row = [], []
    for p in await pricing.packages(ctx):
        if not pricing.valid_days(ctx, p["days"]):
            continue
        q = await pricing.quote(ctx, p["days"])
        row.append(ctx.buttons.make("pkg", f"ads:days:{p['days']}", days=p["days"], price=fmt_usd(q.total)))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([ctx.buttons.make("custom_days", "ads:custom")])
    rows.append(home_row(ctx))
    text = ctx.texts.get("ads_intro", per_day=fmt_usd(s.get("price_per_day")),
                         min_days=s.get("min_days"), max_days=s.get("max_days"))
    await show(event, text, kb(*rows))


@router.callback_query(F.data == "ads:start")
async def cb_start(cb: CallbackQuery, ctx: AppContext, state: FSMContext, role: str | None = None) -> None:
    await state.clear()
    await start_screen(cb, ctx, role)


@router.callback_query(F.data == "ads:custom")
async def cb_custom(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await state.set_state(Ads.custom_days)
    await show(cb, ctx.texts.get("ads_custom_prompt", min_days=ctx.settings.get("min_days"),
                                 max_days=ctx.settings.get("max_days")),
               kb([ctx.buttons.make("back", "ads:start")]))


@router.message(Ads.custom_days)
async def got_custom_days(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    t = ascii_digits((msg.text or "").strip())
    if not t.isdigit() or not pricing.valid_days(ctx, int(t)):
        await flash(msg, ctx.texts.get("ads_bad_days", min_days=ctx.settings.get("min_days"),
                                       max_days=ctx.settings.get("max_days")))
        return
    await state.clear()
    await create_order(msg, ctx, int(t))


@router.callback_query(F.data.startswith("ads:days:"))
async def cb_days(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    days = int(cb.data.split(":")[2])
    if not pricing.valid_days(ctx, days):
        return await start_screen(cb, ctx)
    await create_order(cb, ctx, days)


async def create_order(event, ctx: AppContext, days: int) -> None:
    user = event.from_user
    if await orders.readiness(ctx):
        return await show(event, ctx.texts.get("ads_unavailable"), kb(home_row(ctx)))
    open_n = await orders.open_count(ctx, user.id)
    if open_n >= ctx.settings.get("max_open_orders"):
        return await show(event, ctx.texts.get("ads_too_many", count=open_n), kb(home_row(ctx)))
    q = await pricing.quote(ctx, days)
    oid = await orders.create(ctx, user.id, q)
    await invoice(event, ctx, oid)


async def invoice(event, ctx: AppContext, oid: int) -> None:
    o = await orders.get(ctx, oid)
    wallets = await ctx.db.fetchall("SELECT * FROM wallets WHERE enabled=1 AND scope='ads' ORDER BY sort, id")
    wallets_html = "\n\n".join(
        f"<b>{esc(w['network'])}</b>" + (f" — {esc(w['label'])}" if w["label"] else "")
        + f"\n<code>{esc(w['address'])}</code>" for w in wallets)
    disc = i18n.tr("discount_line", pct=fmt_num(o["discount_percent"])) if o["discount_percent"] else ""
    text = ctx.texts.get("ads_invoice", order_id=oid, days=o["days"], total=fmt_usd(o["total"]),
                         per_day=fmt_usd(o["per_day"]), discount_line_html=disc, wallets_html=wallets_html)
    if ctx.settings.get("unique_amount") and round(o["total"] * 100) % 10:
        text += "\n\n" + ctx.texts.get("ads_exact_amount")
    await show(event, text, kb([ctx.buttons.make("pay_done", f"ads:paid:{oid}")],
                               [ctx.buttons.make("cancel_order", f"ads:cancel:{oid}")]))


@router.callback_query(F.data.regexp(r"^ads:inv:\d+$"))
async def cb_invoice(cb: CallbackQuery, ctx: AppContext) -> None:
    oid = int(cb.data.split(":")[2])
    o = await own_order(cb, ctx, oid)
    if o and o["status"] in ("awaiting_payment", "awaiting_receipt", "rejected"):
        await invoice(cb, ctx, oid)


async def own_order(cb: CallbackQuery, ctx: AppContext, oid: int):
    o = await orders.get(ctx, oid)
    if not o or o["user_id"] != cb.from_user.id:
        await show(cb, ctx.texts.get("ads_order_gone"), kb(home_row(ctx)))
        return None
    return o


@router.callback_query(F.data.regexp(r"^ads:paid:\d+$"))
async def cb_paid(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    oid = int(cb.data.split(":")[2])
    if not await own_order(cb, ctx, oid):
        return
    if not await orders.transition(ctx, oid, ("awaiting_payment", "awaiting_receipt", "rejected"),
                                   "awaiting_receipt"):
        return await show(cb, ctx.texts.get("ads_order_gone"), kb(home_row(ctx)))
    await state.set_state(Ads.receipt)
    await state.set_data({"oid": oid})
    await show(cb, ctx.texts.get("ads_ask_receipt"),
               kb([ctx.buttons.make("back", f"ads:inv:{oid}")], [ctx.buttons.make("cancel_order", f"ads:cancel:{oid}")]))


@router.callback_query(F.data.regexp(r"^ads:cancel:\d+$"))
async def cb_cancel(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    oid = int(cb.data.split(":")[2])
    o = await own_order(cb, ctx, oid)
    if not o:
        return
    if o["status"] == "pending_review":         # the buyer probably paid already: ask before cancelling
        return await show(cb, ctx.texts.get("ads_cancel_confirm", order_id=oid),
                          kb([ctx.buttons.make("confirm_cancel", f"ads:cxok:{oid}")], home_row(ctx)))
    await _cancel(cb, ctx, state, oid)


@router.callback_query(F.data.regexp(r"^ads:cxok:\d+$"))
async def cb_cancel_ok(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    oid = int(cb.data.split(":")[2])
    if await own_order(cb, ctx, oid):
        await _cancel(cb, ctx, state, oid)


async def _cancel(cb: CallbackQuery, ctx: AppContext, state: FSMContext, oid: int) -> None:
    await state.clear()
    if await orders.transition(ctx, oid, orders.OPEN_STATES, "cancelled"):
        await review.refresh_cards(cb.bot, ctx, oid, "🚫 توسط کاربر لغو شد", final=True)
    await show(cb, ctx.texts.get("ads_cancelled", order_id=oid), kb(home_row(ctx)))


_NORM = re.compile(r"\s+")


@router.message(Ads.receipt)
async def got_receipt(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    oid = (await state.get_data()).get("oid")
    kind = text = file_id = key = None
    if msg.photo:
        kind, file_id, key = "photo", msg.photo[-1].file_id, "photo:" + msg.photo[-1].file_unique_id
        text = msg.caption
    elif msg.document and (msg.document.mime_type or "").startswith(("image/", "application/pdf")):
        kind, file_id, key = "document", msg.document.file_id, "doc:" + msg.document.file_unique_id
        text = msg.caption
    elif msg.text and 6 <= len(msg.text.strip()) <= 500 and not msg.text.startswith("/"):
        kind, text = "text", msg.text.strip()
        key = "txt:" + _NORM.sub("", text).lower()
    if not kind or oid is None:
        await flash(msg, ctx.texts.get("ads_receipt_bad"))
        return
    ok = await orders.transition(ctx, oid, ("awaiting_receipt",), "pending_review", receipt_kind=kind,
                                 receipt_text=text, receipt_file_id=file_id, receipt_key=key,
                                 txid=chains.bare_txid(text or ""), verify_status=None, verify_note=None)
    await state.clear()
    if not ok:
        await show(msg, ctx.texts.get("ads_order_gone"), kb(home_row(ctx)))
        return
    await ctx.cleaner.keep(msg.chat.id, msg.message_id)   # the buyer keeps their own receipt in the chat
    await show(msg, ctx.texts.get("ads_receipt_received", order_id=oid), kb(home_row(ctx)))
    if not await review.notify_admins(msg.bot, ctx, oid):
        for owner in await ctx.admin_ids("admins"):   # nobody reachable: tell the owner
            await send(msg.bot, owner, f"⚠️ سفارش #{oid} رسید دارد ولی ارسال به ادمین‌ها ممکن نشد. /admin ← سفارش‌ها",
                       kind="keep")
    await payments.verify_order(msg.bot, ctx, oid)    # no-op unless on-chain verification is enabled


# ======================= phase 4: ad content =======================
CONTENT_TYPES = ("text", "photo", "video", "animation", "document")


def content_markup(ctx: AppContext, oid: int):
    return kb([ctx.buttons.make("confirm_ad", f"ads:go:{oid}")],
              [ctx.buttons.make("reset_ad", f"ads:reset:{oid}")])


@router.callback_query(F.data.regexp(r"^ads:ad:\d+$"))
async def cb_ad(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    oid = int(cb.data.split(":")[2])
    o = await own_order(cb, ctx, oid)
    if not o:
        return
    if o["status"] != "awaiting_ad":
        return await show(cb, ctx.texts.get("ads_order_gone"), kb(home_row(ctx)))
    await state.set_state(Ads.content)
    await state.set_data({"oid": oid})
    have = await ctx.db.scalar("SELECT COUNT(*) FROM ad_sources WHERE order_id=?", (oid,), 0)
    text = ctx.texts.get("ads_send_content", days=o["days"], order_id=oid)
    await show(cb, text, content_markup(ctx, oid) if have else kb(home_row(ctx)))


def _accepted(msg: Message) -> bool:
    if msg.text and not msg.text.startswith("/"):
        return True
    return bool(msg.photo or msg.video or msg.animation or msg.document)


@router.message(Ads.content)
async def got_content(msg: Message, ctx: AppContext, state: FSMContext) -> None:
    oid = (await state.get_data()).get("oid")
    o = await orders.get(ctx, oid) if oid else None
    if not o or o["user_id"] != msg.from_user.id or o["status"] != "awaiting_ad":
        await state.clear()
        await show(msg, ctx.texts.get("ads_order_gone"), kb(home_row(ctx)))
        return
    if not _accepted(msg):
        await flash(msg, ctx.texts.get("ads_content_bad"))
        return
    # an album arrives as several messages at the same time: serialize them per order
    async with _locks.setdefault(oid, asyncio.Lock()):
        count = await ctx.db.scalar("SELECT COUNT(*) FROM ad_sources WHERE order_id=?", (oid,), 0)
        limit = ctx.settings.get("max_ad_messages")
        if count >= limit:
            await flash(msg, ctx.texts.get("ads_content_limit", max=limit))
            return
        await ctx.db.execute("INSERT INTO ad_sources(order_id, chat_id, message_id) VALUES(?,?,?)",
                             (oid, msg.chat.id, msg.message_id))
        count += 1
        # keep a single control message up to date
        data = await state.get_data()
        panel_id = data.get("panel")
        text = ctx.texts.get("ads_content_received", count=count)
        if panel_id:
            try:
                await msg.bot.edit_message_text(text, chat_id=msg.chat.id, message_id=panel_id,
                                                reply_markup=content_markup(ctx, oid))
                return
            except Exception:
                pass
        sent = await show(msg, text, content_markup(ctx, oid))
        await state.update_data(panel=sent.message_id)


@router.callback_query(F.data.regexp(r"^ads:reset:\d+$"))
async def cb_reset(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    oid = int(cb.data.split(":")[2])
    o = await own_order(cb, ctx, oid)
    if not o or o["status"] != "awaiting_ad":
        return
    await publisher.drop_sources(cb.bot, ctx, oid)
    await state.set_state(Ads.content)
    await state.set_data({"oid": oid})
    await show(cb, ctx.texts.get("ads_send_content", days=o["days"], order_id=oid), kb(home_row(ctx)))


@router.callback_query(F.data.regexp(r"^ads:go:\d+$"))
async def cb_go(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    oid = int(cb.data.split(":")[2])
    o = await own_order(cb, ctx, oid)
    if not o:
        return
    if not await ctx.db.scalar("SELECT 1 FROM ad_sources WHERE order_id=? LIMIT 1", (oid,)):
        return await cb.answer(plain(ctx.texts.get("ads_content_empty")).lstrip("⚠️ "), show_alert=True)
    manual = ctx.settings.get("publish_approval") == "manual"
    # ONE atomic step straight into the target state: the scheduler only picks up "ad_ready", so an ad that
    # needs an admin's review can never be published by accident in between
    target = "ad_review" if manual else "publishing"
    if not await orders.transition(ctx, oid, ("awaiting_ad",), target):
        return  # double click / already handled: keep the current screen untouched
    await state.clear()
    _locks.pop(oid, None)
    await show(cb, "⏳ ...")
    try:
        await publisher.snapshot(cb.bot, ctx, oid)          # freeze the ad in the archive (if configured)
    except publisher.AdMissing:
        await publisher.ad_missing(cb.bot, ctx, o, target, notify=False)
        return await show(cb, ctx.texts.get("ads_missing", order_id=oid),
                          kb([ctx.buttons.make("send_ad", f"ads:ad:{oid}")]))
    if manual:
        await show(cb, ctx.texts.get("ads_in_review"), kb(home_row(ctx)))
        if not await review.notify_ad(cb.bot, ctx, oid):
            for owner in await ctx.admin_ids("admins"):
                await send(cb.bot, owner, f"⚠️ تبلیغ سفارش #{oid} منتظر بررسی است ولی ارسال به ادمین‌ها ممکن نشد.",
                           kind="keep")
        return
    if await publisher.publish(cb.bot, ctx, oid, claimed=True, notify_user=False):
        pub = await ctx.db.fetchone("SELECT expires_at FROM publications WHERE order_id=? ORDER BY id DESC", (oid,))
        sent = await show(cb, ctx.texts.get("ads_published", days=o["days"], order_id=oid,
                                            end=jdate.fmt(pub["expires_at"], ctx.tz, lang=i18n.current())), kb(home_row(ctx)))
        if sent:
            await ctx.cleaner.keep(sent.chat.id, sent.message_id)   # an important record: never cleaned up
        return
    o = await orders.get(ctx, oid)
    if o["status"] == "awaiting_ad":                            # the ad messages were deleted meanwhile
        return await show(cb, ctx.texts.get("ads_missing", order_id=oid),
                          kb([ctx.buttons.make("send_ad", f"ads:ad:{oid}")]))
    await show(cb, ctx.texts.get("ads_queued", order_id=oid), kb(home_row(ctx)))


@router.edited_message()
async def ad_edited(msg: Message, ctx: AppContext) -> None:
    """Without an archive the ad lives in the buyer's chat and forwarding publishes its CURRENT content.
    If the buyer edits it while an admin is reviewing it, the review starts over with the new version
    (buttons of the old preview stop working)."""
    row = await ctx.db.fetchone("SELECT order_id FROM ad_sources WHERE chat_id=? AND message_id=?",
                                (msg.chat.id, msg.message_id))
    if not row:
        return
    o = await orders.get(ctx, row["order_id"])
    if not o or o["status"] != "ad_review":
        return
    await ctx.db.execute("UPDATE orders SET ad_rev=ad_rev+1 WHERE id=?", (o["id"],))
    await review.notify_ad(msg.bot, ctx, o["id"], edited=True)


@router.callback_query(F.data.regexp(r"^ads:renew:\d+$"))
async def cb_renew(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    o = await own_order(cb, ctx, int(cb.data.split(":")[2]))
    if o:
        await create_order(cb, ctx, o["days"])
