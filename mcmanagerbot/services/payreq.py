"""Free payments: donations, service payments and payment requests that an admin sends from a support ticket.

Lifecycle:  awaiting_payment -> awaiting_receipt -> pending_review -> paid
                              \\-> rejected (the user may send a new receipt)
            any open state   -> cancelled / expired
Wallets: user-started payments use the wallets of their scope (donate / service); when that scope has no enabled
wallet they fall back to the ads wallets (the default). Admin-created requests carry ONE wallet snapshot (picked
from the existing wallets or, if allowed, typed by hand).
"""
from __future__ import annotations

import logging
import re
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup, Message

from ..context import AppContext
from ..core import i18n, jdate
from ..core.pay_defaults import PREFIX
from ..core.htmlutil import esc
from ..core.utils import fmt_usd
from ..ui import ab, kb

log = logging.getLogger("mcmanagerbot.payreq")

OPEN = ("awaiting_payment", "awaiting_receipt", "pending_review", "rejected")
KIND_ICON = {"support": "💳", "donate": "💝", "service": "🛎"}
KIND_FA = {"support": "درخواست پرداخت", "donate": "دونیت", "service": "پرداخت خدمات"}
STATUS_FA = {"awaiting_payment": "⏳ منتظر پرداخت", "awaiting_receipt": "📎 منتظر رسید", "pending_review": "🔎 در انتظار تایید",
             "rejected": "❌ رد شده", "paid": "✅ پرداخت‌شده", "cancelled": "🚫 لغو شده", "expired": "⌛️ منقضی"}
MAX_AMOUNT = 100000
_NORM = re.compile(r"\s+")


def prefix(kind: str) -> str:
    return PREFIX[kind]


def t(ctx: AppContext, kind: str, stage: str, **values) -> str:
    """A section's own text for a stage (call inside `ctx.speak(user)` when writing to another user)."""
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
        (kind, user_id, ticket_id, round(amount, 2), note[:300], network, address, created_by, now, now))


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
async def wallets_for(ctx: AppContext, kind: str):
    """Wallets a user-started payment shows: its own scope, else the ads wallets (the default)."""
    if kind in ("donate", "service"):
        own = await ctx.db.fetchall("SELECT * FROM wallets WHERE enabled=1 AND scope=? ORDER BY sort, id", (kind,))
        if own:
            return own
    return await ctx.db.fetchall("SELECT * FROM wallets WHERE enabled=1 AND scope='ads' ORDER BY sort, id")


async def all_wallets(ctx: AppContext):
    """Every enabled wallet of every scope, without duplicates (for an admin to choose from)."""
    seen, out = set(), []
    for w in await ctx.db.fetchall("SELECT * FROM wallets WHERE enabled=1 ORDER BY scope='ads' DESC, scope, sort, id"):
        key = (w["network"], w["address"])
        if key not in seen:
            seen.add(key)
            out.append(w)
    return out


def wallet_block(network: str, address: str, label: str = "") -> str:
    return f"<b>{esc(network)}</b>" + (f" — {esc(label)}" if label else "") + f"\n<code>{esc(address)}</code>"


async def wallets_html(ctx: AppContext, r) -> str:
    if r["wallet_address"]:
        return wallet_block(r["wallet_network"] or "", r["wallet_address"])
    return "\n\n".join(wallet_block(w["network"], w["address"], w["label"]) for w in await wallets_for(ctx, r["kind"]))


def ready_for(wallets) -> bool:
    return bool(wallets)


# ---- user-facing request message --------------------------------------------------------
async def request_text(ctx: AppContext, r) -> str:
    """The message the payer sees (call inside `ctx.speak(user)` for another user)."""
    note = i18n.tr("note_line", note=esc(r["note"])) if r["note"] else ""
    return t(ctx, r["kind"], "request", req_id=r["id"], amount=fmt_usd(r["amount"]), note_line_html=note,
             wallets_html=await wallets_html(ctx, r))


def user_markup(ctx: AppContext, r) -> InlineKeyboardMarkup:
    rid, kind = r["id"], r["kind"]
    return kb([btn(ctx, kind, "paid", f"pay:paid:{rid}")], [btn(ctx, kind, "cancel", f"pay:cancel:{rid}")])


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
    if other:
        return f"پرداخت آزاد #{other['id']}"
    order = await ctx.db.fetchone("SELECT id FROM orders WHERE receipt_key=? AND status NOT IN ('rejected','cancelled',"
                                  "'expired_unpaid') LIMIT 1", (r["receipt_key"],))
    return f"سفارش تبلیغ #{order['id']}" if order else None


# ---- admin cards ---------------------------------------------------------------------------
def review_markup(rid: int) -> InlineKeyboardMarkup:
    return kb([ab("✅ تایید", f"prq:ok:{rid}", "success"), ab("❌ رد", f"prq:no:{rid}", "danger")])


async def card(ctx: AppContext, r, status_line: str = "", limit: int | None = None) -> str:
    u = await ctx.db.fetchone("SELECT first_name, username FROM users WHERE id=?", (r["user_id"],))
    who = esc(u["first_name"] or r["user_id"]) if u else str(r["user_id"])
    if u and u["username"]:
        who += f" (@{esc(u['username'])})"
    wallet = (f"{esc(r['wallet_network'] or '')} <code>{esc(r['wallet_address'])}</code>" if r["wallet_address"]
              else "ولت‌های پیش‌فرض این بخش")
    lines = [f"{KIND_ICON[r['kind']]} <b>{KIND_FA[r['kind']]} #{r['id']}</b>  {STATUS_FA[r['status']]}",
             f"👤 {who} — <code>{r['user_id']}</code>", f"💰 مبلغ: <b>{fmt_usd(r['amount'])}</b>", f"👛 {wallet}"]
    if r["note"]:
        lines.append(f"📝 {esc(r['note'])}")
    if r["ticket_id"]:
        lines.append(f"🎫 تیکت #{r['ticket_id']}")
    lines.append(f"🕒 {jdate.fmt(r['created_at'], ctx.tz)}")
    if r["receipt_kind"] == "text":
        lines.append(f"🧾 رسید: <code>{esc((r['receipt_text'] or '')[:300])}</code>")
    elif r["receipt_kind"]:
        lines.append("🧾 رسید: (تصویر/فایل پیوست)" + (f"\n💬 {esc(r['receipt_text'][:200])}" if r["receipt_text"] else ""))
    dup = await duplicate_of(ctx, r)
    if dup:
        lines.append(f"⚠️ <b>رسید تکراری!</b> مشابه {dup}")
    if r["reject_reason"] and r["status"] == "rejected":
        lines.append(f"دلیل رد: {esc(r['reject_reason'])}")
    if status_line:
        lines += ["", status_line]
    text = "\n".join(lines)
    return text[:limit] if limit else text


async def notify_admins(bot: Bot, ctx: AppContext, rid: int) -> int:
    r = await get(ctx, rid)
    sent = 0
    for admin_id in await ctx.admin_ids("orders"):
        try:
            if r["receipt_kind"] == "photo":
                m = await bot.send_photo(admin_id, r["receipt_file_id"], caption=await card(ctx, r, limit=1000),
                                         reply_markup=review_markup(rid))
            elif r["receipt_kind"] == "document":
                m = await bot.send_document(admin_id, r["receipt_file_id"], caption=await card(ctx, r, limit=1000),
                                            reply_markup=review_markup(rid))
            else:
                m = await bot.send_message(admin_id, await card(ctx, r), reply_markup=review_markup(rid))
        except TelegramAPIError as e:
            log.warning("cannot notify admin %s about payment #%s: %s", admin_id, rid, e)
            continue
        await ctx.db.execute("INSERT OR REPLACE INTO pay_notifs(req_id, admin_id, message_id, is_photo) VALUES(?,?,?,?)",
                             (rid, admin_id, m.message_id, 0 if r["receipt_kind"] == "text" else 1))
        await ctx.cleaner.track(admin_id, m.message_id, "card")      # stays until decided
        sent += 1
    return sent


async def refresh_cards(bot: Bot, ctx: AppContext, rid: int, status_line: str = "", final: bool = False) -> None:
    r = await get(ctx, rid)
    markup = None if final else review_markup(rid)
    hours = ctx.settings.get("cleanup_hours")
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
        if final and hours and hours > 0:       # decided: the card goes away later (0 = keep forever)
            await ctx.cleaner.track(n["admin_id"], n["message_id"], "notice", ttl=hours * 3600)
