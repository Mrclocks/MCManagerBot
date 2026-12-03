"""Payments: donations and payment requests that an admin sends under a conversation.

Lifecycle:  awaiting_payment -> awaiting_receipt -> pending_review -> paid
                              \\-> rejected (the user may send a new receipt)
            any open state   -> cancelled / expired
Wallets: a donation shows every enabled wallet. Admin-created requests carry ONE wallet snapshot (picked from the
existing wallets or, if allowed, typed by hand).
"""
from __future__ import annotations

import logging
import re
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup, Message

from ..context import AppContext
from ..core import jdate
from ..core.pay_defaults import PREFIX
from ..core.htmlutil import as_html, cut_text, esc, fit_plain, plain, tg_len
from ..core.utils import fmt_usd
from ..ui import ab, kb, send

log = logging.getLogger("mcmanagerbot.payreq")

OPEN = ("awaiting_payment", "awaiting_receipt", "pending_review", "rejected")
TO_PAY = ("awaiting_payment", "awaiting_receipt", "rejected")          # the payer still has something to do
KIND_ICON = {"support": "💳", "donate": "💝"}
KIND_FA = {"support": "درخواست پرداخت", "donate": "دونیت"}
STATUS_FA = {"awaiting_payment": "⏳ منتظر پرداخت", "awaiting_receipt": "📎 منتظر رسید", "pending_review": "🔎 در انتظار تایید",
             "rejected": "❌ رد شده", "paid": "✅ پرداخت‌شده", "cancelled": "🚫 لغو شده", "expired": "⌛️ منقضی"}
MAX_AMOUNT = 100000
_NORM = re.compile(r"\s+")


def prefix(kind: str) -> str:
    return PREFIX[kind]


def t(ctx: AppContext, kind: str, stage: str, **values) -> str:
    """A section's own text for a stage."""
    return ctx.texts.get(f"{PREFIX[kind]}_{stage}", **values)


def btn(ctx: AppContext, kind: str, name: str, callback_data: str, **fmt):
    """A section's own button (`paid`, `cancel`, `resend`)."""
    return ctx.buttons.make(f"{PREFIX[kind]}_{name}", callback_data, **fmt)


# ---- persistence ----------------------------------------------------------------------
async def get(ctx: AppContext, rid: int):
    return await ctx.db.fetchone("SELECT * FROM pay_requests WHERE id=?", (rid,))


async def create(ctx: AppContext, kind: str, user_id: int, amount: float, *, ticket_id: int | None = None,
                 note: str = "", network: str | None = None, address: str | None = None,
                 created_by: int | None = None) -> int:
    now = int(time.time())
    return await ctx.db.execute(
        "INSERT INTO pay_requests(kind, user_id, ticket_id, amount, note, wallet_network, wallet_address, status,"
        " created_by, created_at, updated_at) VALUES(?,?,?,?,?,?,?, 'awaiting_payment', ?,?,?)",
        (kind, user_id, ticket_id, round(amount, 2), note[:2000], network, address, created_by, now, now))


async def transition(ctx: AppContext, rid: int, from_states: tuple[str, ...], to: str, **fields) -> bool:
    """Atomic compare-and-set (two admins pressing at once can't both win)."""
    cols = "".join(f", {k}=?" for k in fields)
    marks = ",".join("?" * len(from_states))
    n = await ctx.db.rowcount(f"UPDATE pay_requests SET status=?, updated_at=?{cols} WHERE id=? AND status IN ({marks})",
                              (to, int(time.time()), *fields.values(), rid, *from_states))
    return n == 1


async def open_count(ctx: AppContext, user_id: int, kind: str) -> int:
    marks = ",".join("?" * len(OPEN))
    return await ctx.db.scalar(f"SELECT COUNT(*) FROM pay_requests WHERE user_id=? AND kind=? AND status IN ({marks})",
                               (user_id, kind, *OPEN), 0)


# ---- wallets ---------------------------------------------------------------------------
async def wallets(ctx: AppContext):
    """Enabled wallets, in their configured order."""
    return await ctx.db.fetchall("SELECT * FROM wallets WHERE enabled=1 ORDER BY sort, id")


def wallet_block(network: str, address: str, label: str = "") -> str:
    return f"<b>{as_html(network)}</b>" + (f" — {as_html(label)}" if label else "") + f"\n<code>{esc(address)}</code>"


async def wallets_html(ctx: AppContext, r) -> str:
    if r["wallet_address"]:
        return wallet_block(r["wallet_network"] or "", r["wallet_address"])
    return "\n\n".join(wallet_block(w["network"], w["address"], w["label"]) for w in await wallets(ctx))


# ---- user-facing request message --------------------------------------------------------
async def request_text(ctx: AppContext, r) -> str:
    """The message the payer sees."""
    return t(ctx, r["kind"], "request", req_id=r["id"], amount=fmt_usd(r["amount"]), note_line_html=note_line(r),
             wallets_html=await wallets_html(ctx, r))


def user_markup(ctx: AppContext, r) -> InlineKeyboardMarkup:
    rid, kind = r["id"], r["kind"]
    last = [ctx.buttons.make("home", "menu:home")]
    if kind == "donate":             # a donation the user just started: back = choose another amount
        last.insert(0, ctx.buttons.make("back", f"pay:back:{rid}"))
    elif r["ticket_id"]:             # a request under a conversation: back = that conversation
        last.insert(0, ctx.buttons.make("back", f"tk:v:{r['ticket_id']}"))
    return kb([btn(ctx, kind, "paid", f"pay:paid:{rid}")], [btn(ctx, kind, "cancel", f"pay:cancel:{rid}")], last)


def after_markup(ctx: AppContext, r, *rows) -> InlineKeyboardMarkup:
    """Buttons under a payment message: `rows`, then the conversation it belongs to (if any) and the main menu."""
    last = [ctx.buttons.make("home", "menu:home")]
    if r["ticket_id"]:
        last.insert(0, ctx.buttons.make("ticket_view", f"tk:v:{r['ticket_id']}"))
    return kb(*rows, last)


def note_line(r) -> str:
    return f"\n📝 بابت: {as_html(r['note'])}" if r["note"] else ""


def pay_button(ctx: AppContext, r):
    return btn(ctx, r["kind"], "pay", f"pay:inv:{r['id']}", amount=fmt_usd(r["amount"]), req_id=r["id"])


async def tell(bot: Bot, ctx: AppContext, r, text: str, *rows, kind: str = "keep", ttl: int | None = None) -> bool:
    """Tell the payer something about a payment. A request under a conversation goes through the conversation: its
    open screen is drawn again (the request's line shows the new status), or it becomes the conversation's ONE
    notification. A donation is a message of its own (`kind`)."""
    from . import tickets                                  # (tickets imports this module)
    row = await tickets.get(ctx, r["ticket_id"]) if r["ticket_id"] else None
    if row is None:
        return await send(bot, r["user_id"], text, after_markup(ctx, r, *rows), kind=kind, ttl=ttl) is not None
    if tickets.USER_LIVE is not None and await tickets.USER_LIVE(bot, ctx, row["id"], r["user_id"]):
        return True
    markup = kb(*rows, [ctx.buttons.make("ticket_view", f"tk:v:{row['id']}"),
                        ctx.buttons.make("ticket_later", f"tk:later:{row['id']}")])
    return await tickets._user_notice(bot, ctx, row, text, markup)


async def notify_request(bot: Bot, ctx: AppContext, r) -> bool:
    """A new request under a conversation: the conversation's notification, with the "pay" button."""
    text = t(ctx, r["kind"], "notify", ticket_id=r["ticket_id"], req_id=r["id"], amount=fmt_usd(r["amount"]),
             note_line_html=note_line(r))
    return await tell(bot, ctx, r, text, [pay_button(ctx, r)])


def status_text(ctx: AppContext, r) -> str:
    """What a payment that can't be paid any more is at (opened from an old button)."""
    if r["status"] == "pending_review":
        return t(ctx, r["kind"], "receipt_received", req_id=r["id"])
    if r["status"] == "paid":
        return t(ctx, r["kind"], "approved", req_id=r["id"], amount=fmt_usd(r["amount"]))
    if r["status"] in ("cancelled", "expired"):
        return t(ctx, r["kind"], r["status"], req_id=r["id"])
    return t(ctx, r["kind"], "gone")


# ---- receipts ---------------------------------------------------------------------------
def receipt_from(msg: Message):
    """(kind, text, file_id, key) of a receipt message, or None if it is not acceptable."""
    if msg.photo:
        p = msg.photo[-1]
        return "photo", msg.caption, p.file_id, "photo:" + p.file_unique_id
    if msg.document and (msg.document.mime_type or "").startswith(("image/", "application/pdf")):
        return "document", msg.caption, msg.document.file_id, "doc:" + msg.document.file_unique_id
    if msg.text and 6 <= len(msg.text.strip()) <= 500 and not msg.text.startswith("/"):
        text = msg.text.strip()
        return "text", text, None, "txt:" + _NORM.sub("", text).lower()
    return None


async def duplicate_of(ctx: AppContext, r) -> str | None:
    if not r["receipt_key"]:
        return None
    other = await ctx.db.fetchone("SELECT id FROM pay_requests WHERE receipt_key=? AND id<>? AND status IN "
                                  "('pending_review','paid') LIMIT 1", (r["receipt_key"], r["id"]))
    return f"پرداخت #{other['id']}" if other else None


# ---- admin cards ---------------------------------------------------------------------------
def review_markup(r) -> InlineKeyboardMarkup:
    """Buttons under a receipt card: decide, or open the details / the conversation it belongs to."""
    rid = r["id"]
    rows = [[ab("✅ تایید", f"prq:ok:{rid}", "success"), ab("❌ رد", f"prq:no:{rid}", "danger")],
            [ab("📜 جزئیات", f"prq:v:{rid}:c"), ab("👤 پروفایل کاربر", f"usr:{r['user_id']}:p{rid}")]]
    if r["ticket_id"]:
        rows.append([ab("🎫 گفتگو", f"tka:v:{r['ticket_id']}:p{rid}")])
    return kb(*rows)


async def card(ctx: AppContext, r, status_line: str = "", limit: int | None = None) -> str:
    u = await ctx.db.fetchone("SELECT first_name, username FROM users WHERE id=?", (r["user_id"],))
    who = esc(u["first_name"] or r["user_id"]) if u else str(r["user_id"])
    if u and u["username"]:
        who += f" (@{esc(u['username'])})"
    wallet = (f"{as_html(r['wallet_network'] or '')} <code>{esc(r['wallet_address'])}</code>" if r["wallet_address"]
              else "ولت‌های دونیت")
    lines = [f"{KIND_ICON[r['kind']]} <b>{KIND_FA[r['kind']]} #{r['id']}</b>  {STATUS_FA[r['status']]}",
             f"👤 {who} — <code>{r['user_id']}</code>", f"💰 مبلغ: <b>{fmt_usd(r['amount'])}</b>", f"👛 {wallet}"]
    if r["note"]:
        lines.append(f"📝 {fit_plain(r['note'], 300)}")
    if r["ticket_id"]:
        lines.append(f"🎫 گفتگو #{r['ticket_id']}")
    lines.append(f"🕒 {jdate.fmt(r['created_at'], ctx.tz)}")
    if r["receipt_kind"] == "text":
        lines.append(f"🧾 رسید: <code>{esc((r['receipt_text'] or '')[:300])}</code>")
    elif r["receipt_kind"]:
        lines.append("🧾 رسید: (تصویر/فایل پیوست)" + (f"\n💬 {esc(r['receipt_text'][:200])}" if r["receipt_text"] else ""))
    dup = await duplicate_of(ctx, r)
    if dup:
        lines.append(f"⚠️ <b>رسید تکراری!</b> مشابه {dup}")
    if r["reject_reason"] and r["status"] == "rejected":
        lines.append(f"دلیل رد: {fit_plain(r['reject_reason'], 300)}")
    if status_line:
        lines += ["", status_line]
    text = "\n".join(lines)
    # `limit`: a caption (photo / file receipt). Cutting the HTML itself could leave a tag open and Telegram would
    # refuse the card, so the receipt would never reach the admins: shorten the visible text instead
    if limit and tg_len(plain(text)) > limit:
        text = esc(cut_text(plain(text), limit))
    return text


async def notify_admins(bot: Bot, ctx: AppContext, rid: int) -> int:
    r = await get(ctx, rid)
    sent = 0
    for admin_id in await ctx.admin_ids("payments"):
        try:
            if r["receipt_kind"] == "photo":
                m = await bot.send_photo(admin_id, r["receipt_file_id"], caption=await card(ctx, r, limit=1000),
                                         reply_markup=review_markup(r))
            elif r["receipt_kind"] == "document":
                m = await bot.send_document(admin_id, r["receipt_file_id"], caption=await card(ctx, r, limit=1000),
                                            reply_markup=review_markup(r))
            else:
                m = await bot.send_message(admin_id, await card(ctx, r), reply_markup=review_markup(r))
        except TelegramAPIError as e:
            log.warning("cannot notify admin %s about payment #%s: %s", admin_id, rid, e)
            continue
        await ctx.db.execute("INSERT OR REPLACE INTO pay_notifs(req_id, admin_id, message_id, is_photo) VALUES(?,?,?,?)",
                             (rid, admin_id, m.message_id, 0 if r["receipt_kind"] == "text" else 1))
        await ctx.cleaner.track(admin_id, m.message_id, "card", req_id=rid)      # stays until decided
        sent += 1
    return sent


async def refresh_cards(bot: Bot, ctx: AppContext, rid: int, status_line: str = "", final: bool = False) -> None:
    r = await get(ctx, rid)
    markup = kb([ab("📜 جزئیات", f"prq:v:{rid}:c")]) if final else review_markup(r)
    for n in await ctx.db.fetchall("SELECT * FROM pay_notifs WHERE req_id=?", (rid,)):
        try:
            if n["is_photo"]:
                await bot.edit_message_caption(chat_id=n["admin_id"], message_id=n["message_id"],
                                               caption=await card(ctx, r, status_line, limit=1000), reply_markup=markup)
            else:
                await bot.edit_message_text(await card(ctx, r, status_line), chat_id=n["admin_id"],
                                            message_id=n["message_id"], reply_markup=markup)
        except TelegramAPIError as e:
            if "not modified" not in str(e):
                log.debug("pay card refresh failed for %s: %s", n["admin_id"], e)
    if final:                                   # decided: the cards go away later (cleanup_hours; 0 = keep)
        await ctx.cleaner.finalize_request(rid)
