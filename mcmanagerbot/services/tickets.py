"""Conversations: feature requests, bug reports and personal messages - one engine for all three.

Every conversation has a kind (feature / bug / pm) and a category (bot / migration / template), so both the user
and the admins always see what it is about.

* A user message (any type: text, photo, file, voice...) is copied to every admin with the `support` permission,
  together with a header (kind, category, user) and the buttons that act on it (reply, close, reject, payment
  request, history, user profile).
* An admin's answer (any type) is copied to the user with the buttons  ✍️ پاسخ / 🔒 بستن گفتگو.
* Everything is stored (ticket_msgs), so the whole history can be shown again from the admin panel.
* Both sides' messages are "keep" messages: the clean-up never deletes a conversation.
* Only the newest admin card of a ticket keeps its buttons; older ones are stripped (no pile of live buttons).
"""
from __future__ import annotations

import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardMarkup, Message, ReplyParameters

from ..context import AppContext
from ..core import i18n, jdate
from ..core.htmlutil import esc, plain, strip_icons, strip_premium
from ..core.ticket_defaults import CATEGORIES, KINDS, text_key
from ..ui import ab, kb, send

log = logging.getLogger("mcmanagerbot.tickets")

KIND_ICON = {"feature": "💡", "bug": "🐞", "pm": "✉️"}
KIND_NAME = {"feature": "درخواست فیچر", "bug": "گزارش باگ", "pm": "پیام شخصی"}
CAT_NAME = {"bot": "🤖 بات", "migration": "🔄 مهاجرت", "template": "🎨 تمپلیت"}
STATUS_NAMES = {"open": "🔴 منتظر پاسخ", "answered": "🟢 پاسخ داده شده", "closed": "⚪️ بسته"}


def t(ctx: AppContext, kind: str, stage: str, **values) -> str:
    """A section's own text for a stage (call inside `ctx.speak(user)` when writing to another user)."""
    return ctx.texts.get(text_key(kind, stage), **values)


def category_label(ctx: AppContext, category: str) -> str:
    """The category as the user sees it: its (editable) button label, in the current language."""
    return plain(ctx.buttons.label(f"cat_{category}"))


def valid(kind: str, category: str | None = None) -> bool:
    return kind in KINDS and (category is None or category in CATEGORIES)
CAPTIONED = ("photo", "video", "document", "animation", "audio", "voice")
ACCEPTED = CAPTIONED + ("text", "sticker", "video_note")


def content_type(msg: Message) -> str | None:
    if msg.text:
        return None if msg.text.startswith("/") else "text"
    for ctype in ACCEPTED:
        if getattr(msg, ctype, None):
            return ctype
    return None


def preview_of(msg: Message) -> str:
    ctype = content_type(msg)
    label = {"photo": "🖼 عکس", "video": "🎬 ویدیو", "document": "📎 فایل", "animation": "🎞 گیف", "audio": "🎵 صوت",
             "voice": "🎤 ویس", "sticker": "🙂 استیکر", "video_note": "⏺ ویدیو مسیج"}.get(ctype or "", "")
    body = (msg.text or msg.caption or "").strip().replace("\n", " ")
    return ((label + " " if label else "") + body)[:200] or "—"


# ---- persistence ----------------------------------------------------------------------
async def get(ctx: AppContext, tid: int):
    return await ctx.db.fetchone("SELECT * FROM tickets WHERE id=?", (tid,))


async def open_ticket(ctx: AppContext, user_id: int, kind: str, category: str):
    return await ctx.db.fetchone("SELECT * FROM tickets WHERE user_id=? AND kind=? AND category=? AND status<>'closed' "
                                 "ORDER BY id DESC LIMIT 1", (user_id, kind, category))


async def open_count(ctx: AppContext, user_id: int, kind: str) -> int:
    return await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE user_id=? AND kind=? AND status<>'closed'",
                               (user_id, kind), 0)


async def create(ctx: AppContext, user_id: int, kind: str, category: str, subject: str, status: str = "open") -> int:
    now = int(time.time())
    return await ctx.db.execute("INSERT INTO tickets(user_id, kind, category, status, subject, created_at, updated_at) "
                                "VALUES(?,?,?,?,?,?,?)", (user_id, kind, category, status, subject[:120], now, now))


async def add_msg(ctx: AppContext, tid: int, sender: str, chat_id: int, message_id: int, preview: str,
                  admin_id: int | None = None) -> None:
    now = int(time.time())
    status = "open" if sender == "user" else "answered"
    await ctx.db.batch([
        ("INSERT INTO ticket_msgs(ticket_id, sender, admin_id, chat_id, message_id, preview, created_at) "
         "VALUES(?,?,?,?,?,?,?)", (tid, sender, admin_id, chat_id, message_id, preview, now)),
        ("UPDATE tickets SET status=?, updated_at=? WHERE id=? AND status<>'closed'", (status, now, tid)),
    ])


async def unanswered(ctx: AppContext, tid: int) -> int:
    """User messages since the last admin answer (flood control)."""
    last_admin = await ctx.db.scalar("SELECT MAX(id) FROM ticket_msgs WHERE ticket_id=? AND sender='admin'", (tid,), 0)
    return await ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs WHERE ticket_id=? AND sender='user' AND id>?",
                               (tid, last_admin), 0)


# ---- rendering ------------------------------------------------------------------------
def admin_markup(row) -> InlineKeyboardMarkup:
    """Buttons under a conversation card in an admin's chat: everything an admin can do with it."""
    tid = row["id"]
    return kb([ab("✉️ پاسخ", f"tka:r:{tid}", "success"), ab("🔒 بستن", f"tka:c:{tid}"),
               ab("🚫 رد", f"tka:x:{tid}", "danger")],
              [ab("💳 درخواست پرداخت", f"tka:p:{tid}", "primary"), ab("📜 جزئیات و تاریخچه", f"tka:v:{tid}:c")],
              [ab("👤 پروفایل کاربر", f"usr:{row['user_id']}:t{tid}")])


def user_markup(ctx: AppContext, tid: int) -> InlineKeyboardMarkup:
    """Buttons under an answer in the user's chat."""
    return kb([ctx.buttons.make("ticket_reply", f"tk:reply:{tid}"), ctx.buttons.make("ticket_close", f"tk:close:{tid}")],
              [ctx.buttons.make("my_tickets", "tk:mine"), ctx.buttons.make("home", "menu:home")])


def after_close_markup(ctx: AppContext, kind: str) -> InlineKeyboardMarkup:
    """Buttons under a "closed / declined" notice: start a new one of the same kind, or go home."""
    return kb([ctx.buttons.make("ticket_new", f"tk:new:{kind}")], [ctx.buttons.make("home", "menu:home")])


async def who(ctx: AppContext, user_id: int) -> str:
    u = await ctx.db.fetchone("SELECT first_name, username FROM users WHERE id=?", (user_id,))
    name = esc(u["first_name"] or user_id) if u else str(user_id)
    if u and u["username"]:
        name += f" (@{esc(u['username'])})"
    return f"{name} — <code>{user_id}</code>"


async def admin_header(ctx: AppContext, row) -> str:
    n = await ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs WHERE ticket_id=? AND sender='user'", (row["id"],), 0)
    return (f"{KIND_ICON[row['kind']]} <b>{KIND_NAME[row['kind']]} #{row['id']}</b>  {STATUS_NAMES[row['status']]}\n"
            f"🗂 دسته: <b>{CAT_NAME[row['category']]}</b>\n"
            f"👤 {await who(ctx, row['user_id'])}\n💬 پیام {n} کاربر")


async def copy_with_header(bot: Bot, chat_id: int, msg: Message, header: str,
                           markup: InlineKeyboardMarkup | None) -> tuple[list[int], int | None, bool]:
    """Deliver `msg` (any type) to `chat_id` with an HTML header and buttons.
    Returns (all new message ids, id of the message carrying the buttons, carrier-is-media)."""
    ctype = content_type(msg)
    body = msg.html_text if (msg.text or msg.caption) else ""

    async def attempt(plain: bool):
        h = strip_premium(header) if plain else header
        b = strip_premium(body) if plain else body
        m = strip_icons(markup) if plain else markup
        if ctype == "text" and len(h) + len(b) < 4000:
            sent = await bot.send_message(chat_id, f"{h}\n\n{b}", reply_markup=m)
            return [sent.message_id], sent.message_id, False
        if ctype in CAPTIONED and len(h) + len(b) < 1000:
            r = await bot.copy_message(chat_id, msg.chat.id, msg.message_id,
                                       caption=f"{h}\n\n{b}" if b else h, reply_markup=m)
            return [r.message_id], r.message_id, True
        # long texts / stickers / video notes: the original as is, then the header card under it
        r = await bot.copy_message(chat_id, msg.chat.id, msg.message_id)
        card = await bot.send_message(chat_id, f"{h}\n👆", reply_markup=m,
                                      reply_parameters=ReplyParameters(message_id=r.message_id,
                                                                                       allow_sending_without_reply=True))
        return [r.message_id, card.message_id], card.message_id, False

    try:
        try:
            return await attempt(False)
        except TelegramBadRequest as e:      # premium emoji / button colours rejected: retry plain
            log.info("delivery with premium parts rejected (%s) - plain retry", e)
            return await attempt(True)
    except TelegramForbiddenError:
        return [], None, False
    except TelegramAPIError as e:
        log.warning("ticket delivery to %s failed: %s", chat_id, e)
        return [], None, False


async def strip_cards(bot: Bot, ctx: AppContext, tid: int) -> None:
    """Remove the buttons of every admin card of a ticket (a newer card or the ticket's end replaces them)."""
    for n in await ctx.db.fetchall("SELECT * FROM ticket_notifs WHERE ticket_id=?", (tid,)):
        try:
            await bot.edit_message_reply_markup(chat_id=n["admin_id"], message_id=n["message_id"], reply_markup=None)
        except TelegramAPIError:
            pass
    await ctx.db.execute("DELETE FROM ticket_notifs WHERE ticket_id=?", (tid,))


async def deliver_to_admins(bot: Bot, ctx: AppContext, tid: int, msg: Message) -> int:
    row = await get(ctx, tid)
    await strip_cards(bot, ctx, tid)
    header = await admin_header(ctx, row)
    sent = 0
    for admin_id in await ctx.admin_ids("support"):
        ids, carrier, media = await copy_with_header(bot, admin_id, msg, header, admin_markup(row))
        if not carrier:
            continue
        for mid in ids:
            await ctx.cleaner.track(admin_id, mid, "card", ticket_id=tid)
        await ctx.db.execute("INSERT OR REPLACE INTO ticket_notifs(ticket_id, admin_id, message_id, is_media) "
                             "VALUES(?,?,?,?)", (tid, admin_id, carrier, int(media)))
        sent += 1
    return sent


async def user_message(bot: Bot, ctx: AppContext, tid: int, msg: Message) -> int:
    """Store a user's message in a ticket and bring it to the admins. Returns how many admins got it."""
    await add_msg(ctx, tid, "user", msg.chat.id, msg.message_id, preview_of(msg))
    await ctx.cleaner.keep(msg.chat.id, msg.message_id, tid)          # the user's own copy stays in their chat
    n = await deliver_to_admins(bot, ctx, tid, msg)
    if not n:
        log.warning("ticket #%s: no admin could be reached", tid)
    return n


async def admin_reply(bot: Bot, ctx: AppContext, tid: int, msg: Message, header: str | None = None) -> bool:
    """Copy an admin's answer to the ticket's user. False if the user can't be reached."""
    row = await get(ctx, tid)
    if not row:
        return False
    async with ctx.speak(row["user_id"]):
        if header is None:
            header = t(ctx, row["kind"], "reply", ticket_id=tid, category=category_label(ctx, row["category"]))
        markup = user_markup(ctx, tid)
    ids, carrier, _ = await copy_with_header(bot, row["user_id"], msg, header, markup)
    if not carrier:
        return False
    for mid in ids:
        await ctx.cleaner.keep(row["user_id"], mid, tid)
    await add_msg(ctx, tid, "admin", msg.chat.id, msg.message_id, preview_of(msg), admin_id=msg.from_user.id)
    await ctx.cleaner.keep(msg.chat.id, msg.message_id, tid)          # the admin's answer stays on record
    await ctx.audit(msg.from_user.id, "ticket_reply", f"#{tid}")
    return True


async def admin_message(bot: Bot, ctx: AppContext, user_id: int, category: str, msg: Message) -> int | None:
    """An admin writes to a user first (users panel): it becomes a personal-message conversation the user can answer."""
    tid = await create(ctx, user_id, "pm", category, "پیام مدیریت", status="answered")
    async with ctx.speak(user_id):
        header = ctx.texts.get("admin_message") + f" — #{tid}"
    if await admin_reply(bot, ctx, tid, msg, header=header):
        return tid
    await ctx.db.execute("DELETE FROM tickets WHERE id=?", (tid,))
    return None


async def close(bot: Bot, ctx: AppContext, tid: int, by: int | None, *, reason: str | None = None,
                reject: bool = False, by_user: bool = False) -> bool:
    n = await ctx.db.rowcount("UPDATE tickets SET status='closed', updated_at=?, closed_by=?, close_note=? "
                              "WHERE id=? AND status<>'closed'", (int(time.time()), by, reason, tid))
    if not n:
        return False
    row = await get(ctx, tid)
    await strip_cards(bot, ctx, tid)
    await ctx.audit(by, "ticket_reject" if reject else "ticket_close", f"#{tid}" + (" (user)" if by_user else ""))
    if by_user:
        for admin_id in await ctx.admin_ids("support"):
            await send(bot, admin_id, f"🔒 کاربر {KIND_NAME[row['kind']]} #{tid} ({CAT_NAME[row['category']]}) را بست.",
                       kb([ab("📜 جزئیات", f"tka:v:{tid}:c")]), kind="notice", ttl=6 * 3600)
        return True
    async with ctx.speak(row["user_id"]):
        if reject:
            text = t(ctx, row["kind"], "rejected", ticket_id=tid, reason=reason or "—")
        else:
            text = t(ctx, row["kind"], "closed", ticket_id=tid)
        markup = after_close_markup(ctx, row["kind"])
    await send(bot, row["user_id"], text, markup, kind="keep", ticket_id=tid)
    return True


async def reopen(ctx: AppContext, tid: int) -> bool:
    return bool(await ctx.db.rowcount("UPDATE tickets SET status='open', updated_at=?, closed_by=NULL, close_note=NULL "
                                      "WHERE id=? AND status='closed'", (int(time.time()), tid)))


def status_label(status: str) -> str:
    """Status in the current user's language."""
    return i18n.tr(f"status_{status}")


async def history(ctx: AppContext, tid: int, limit: int = 10, lang: str = "fa") -> list[str]:
    rows = await ctx.db.fetchall("SELECT * FROM (SELECT * FROM ticket_msgs WHERE ticket_id=? ORDER BY id DESC LIMIT ?) "
                                 "ORDER BY id", (tid, limit))
    out = []
    for r in rows:
        icon = "👤" if r["sender"] == "user" else "🛡"
        out.append(f"{icon} <i>{jdate.fmt(r['created_at'], ctx.tz, lang=lang)}</i> — {esc(r['preview'])}")
    return out
