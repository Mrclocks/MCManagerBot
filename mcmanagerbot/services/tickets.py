"""Conversations: feature requests, bug reports and personal messages - one engine for all three.

Every conversation has a kind (feature / bug / pm) and a category (bot / migration / template), so both the user
and the admins always see what it is about.

* A user message (any type: text, photo, file, voice...) is copied to every admin with the `support` permission,
  together with a header (kind, category, user) and the buttons that act on it (reply, close, reject, payment
  request, history, user profile).
* An admin's answer (any type) is copied to the user with the buttons  ✍️ پاسخ / 🔒 بستن گفتگو.
* Everything is stored (ticket_msgs), so the whole history can be shown again from the admin panel.
* Both sides' messages are "keep" messages: the clean-up never deletes a conversation.
* ONE card per conversation in each admin's chat: the user's messages since the last answer are merged into it and
  the card is edited in place (media is copied above it and the card moves below). When the conversation is
  answered, closed or rejected, its cards are removed from the admins' chats (the history stays in the database
  and in the "details" screen) - no pile of cards, no live stale buttons.
"""
from __future__ import annotations

import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardMarkup, Message, ReplyParameters

from ..context import AppContext
from ..core import jdate
from ..core.htmlutil import esc, plain, strip_icons, strip_premium
from ..core.ticket_defaults import CATEGORIES, KINDS, PM_CATEGORY, text_key
from ..ui import ab, kb, send

log = logging.getLogger("mcmanagerbot.tickets")

KIND_ICON = {"feature": "💡", "bug": "🐞", "pm": "✉️"}
KIND_NAME = {"feature": "درخواست فیچر", "bug": "گزارش باگ", "pm": "پیام شخصی"}
CAT_NAME = {"bot": "🤖 بات", "migration": "🔄 مهاجرت", "template": "🎨 تمپلیت", PM_CATEGORY: "💬 عمومی"}
STATUS_NAMES = {"open": "🔴 منتظر پاسخ", "answered": "🟢 پاسخ داده شده", "closed": "⚪️ بسته"}


def t(ctx: AppContext, kind: str, stage: str, **values) -> str:
    """A section's own text for a stage."""
    return ctx.texts.get(text_key(kind, stage), **values)


def category_label(ctx: AppContext, category: str) -> str:
    """The category as the user sees it: its (editable) button label."""
    if category not in CATEGORIES:
        return plain(CAT_NAME.get(category, category))
    return plain(ctx.buttons.label(f"cat_{category}"))


def valid(kind: str, category: str | None = None) -> bool:
    return kind in KINDS and (category is None or category in CATEGORIES or category == PM_CATEGORY)
CAPTIONED = ("photo", "video", "document", "animation", "audio", "voice")
ACCEPTED = CAPTIONED + ("text", "sticker", "video_note")


def content_type(msg: Message) -> str | None:
    if msg.text:
        return None if msg.text.startswith("/") else "text"
    for ctype in ACCEPTED:
        if getattr(msg, ctype, None):
            return ctype
    return None


LABELS = {"photo": "🖼 عکس", "video": "🎬 ویدیو", "document": "📎 فایل", "animation": "🎞 گیف", "audio": "🎵 صوت",
          "voice": "🎤 ویس", "sticker": "🙂 استیکر", "video_note": "⏺ ویدیو مسیج"}
CARD_LIMIT = 3800


def preview_of(msg: Message) -> str:
    label = LABELS.get(content_type(msg) or "", "")
    body = (msg.text or msg.caption or "").strip().replace("\n", " ")
    return ((label + " " if label else "") + body)[:200] or "—"


def body_of(msg: Message) -> str:
    """The message as one HTML line/paragraph of the merged admin card (label + formatted text)."""
    label = LABELS.get(content_type(msg) or "", "")
    text = msg.html_text if (msg.text or msg.caption) else ""
    return ((label + " " if label and text else label) + text)[:3000] or "—"


# ---- persistence ----------------------------------------------------------------------
async def get(ctx: AppContext, tid: int):
    return await ctx.db.fetchone("SELECT * FROM tickets WHERE id=?", (tid,))


async def open_ticket(ctx: AppContext, user_id: int, kind: str, category: str | None = None):
    """The user's open conversation of a kind (and category; None = any category)."""
    if category is None:
        return await ctx.db.fetchone("SELECT * FROM tickets WHERE user_id=? AND kind=? AND status<>'closed' "
                                     "ORDER BY id DESC LIMIT 1", (user_id, kind))
    return await ctx.db.fetchone("SELECT * FROM tickets WHERE user_id=? AND kind=? AND category=? AND status<>'closed' "
                                 "ORDER BY id DESC LIMIT 1", (user_id, kind, category))


async def open_count(ctx: AppContext, user_id: int, kind: str) -> int:
    return await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE user_id=? AND kind=? AND status<>'closed'",
                               (user_id, kind), 0)


async def create(ctx: AppContext, user_id: int, kind: str, category: str, subject: str, status: str = "open") -> int:
    now = int(time.time())
    return await ctx.db.execute("INSERT INTO tickets(user_id, kind, category, status, subject, created_at, updated_at) "
                                "VALUES(?,?,?,?,?,?,?)", (user_id, kind, category, status, subject[:120], now, now))


def file_of(msg: Message) -> str | None:
    """Telegram file id of the media in a message (largest photo size), None for text."""
    ctype = content_type(msg)
    if ctype in (None, "text"):
        return None
    obj = getattr(msg, ctype)
    return (obj[-1] if ctype == "photo" else obj).file_id


async def add_msg(ctx: AppContext, tid: int, sender: str, chat_id: int, message_id: int, preview: str,
                  admin_id: int | None = None, body: str = "", msg: Message | None = None) -> None:
    """Store a conversation message. With `msg` its type, file and formatted text are kept as well, so the whole
    conversation can be shown again (files included) even after the chat copies are gone."""
    now = int(time.time())
    status = "open" if sender == "user" else "answered"
    ctype = content_type(msg) if msg else None
    html = (msg.html_text if msg and (msg.text or msg.caption) else "")[:3000]
    await ctx.db.batch([
        ("INSERT INTO ticket_msgs(ticket_id, sender, admin_id, chat_id, message_id, preview, body, created_at, "
         "ctype, file_id, html) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
         (tid, sender, admin_id, chat_id, message_id, preview, body, now, ctype, file_of(msg) if msg else None, html)),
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


async def retire_cards(bot: Bot, ctx: AppContext, tid: int) -> None:
    """The conversation was answered / closed: take its cards (and the media copied above them) out of every admin's
    chat. Buttons go first so that a message too old to delete can never leave a live stale button behind."""
    for n in await ctx.db.fetchall("SELECT * FROM ticket_notifs WHERE ticket_id=?", (tid,)):
        try:
            await bot.edit_message_reply_markup(chat_id=n["admin_id"], message_id=n["message_id"], reply_markup=None)
        except TelegramAPIError:
            pass
    await ctx.db.execute("DELETE FROM ticket_notifs WHERE ticket_id=?", (tid,))
    rows = await ctx.db.fetchall("SELECT chat_id, message_id FROM tracked WHERE kind='card' AND ticket_id=?", (tid,))
    by_chat: dict[int, list[int]] = {}
    for r in rows:
        by_chat.setdefault(r["chat_id"], []).append(r["message_id"])
    for chat_id, ids in by_chat.items():
        await ctx.cleaner.delete_now(bot, chat_id, ids)


async def card_text(ctx: AppContext, row) -> str:
    """Header + every user message since the last answer, merged into one message (the newest ones if too long)."""
    last_admin = await ctx.db.scalar("SELECT MAX(id) FROM ticket_msgs WHERE ticket_id=? AND sender='admin'",
                                     (row["id"],), 0)
    msgs = await ctx.db.fetchall("SELECT body, preview FROM ticket_msgs WHERE ticket_id=? AND sender='user' AND id>? "
                                 "ORDER BY id", (row["id"], last_admin))
    header = await admin_header(ctx, row)
    lines = [(m["body"] or esc(m["preview"])) for m in msgs]
    skipped = 0
    while lines and len(header) + sum(len(x) + 2 for x in lines) > CARD_LIMIT:
        lines.pop(0)
        skipped += 1
    out = header
    if skipped:
        out += f"\n\n<i>… {skipped} پیام قبلی (در جزئیات)</i>"
    if lines:
        out += "\n\n" + "\n\n".join(f"▫️ {x}" if len(lines) > 1 else x for x in lines)
    return out


async def _send_or_edit(bot: Bot, chat_id: int, text: str, markup: InlineKeyboardMarkup,
                        edit_id: int | None) -> int | None:
    """Edit the card in place, or send a new one; one plain retry if premium emoji / colours are rejected."""
    for plain_mode in (False, True):
        t = strip_premium(text) if plain_mode else text
        m = strip_icons(markup) if plain_mode else markup
        try:
            if edit_id:
                await bot.edit_message_text(t, chat_id=chat_id, message_id=edit_id, reply_markup=m)
                return edit_id
            return (await bot.send_message(chat_id, t, reply_markup=m)).message_id
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return edit_id
            if plain_mode or edit_id:
                return None                      # (edit failed: the caller sends a fresh card)
        except TelegramAPIError as e:
            log.warning("ticket card to %s failed: %s", chat_id, e)
            return None
    return None


async def deliver_to_admins(bot: Bot, ctx: AppContext, tid: int, msg: Message) -> int:
    row = await get(ctx, tid)
    text = await card_text(ctx, row)
    markup = admin_markup(row)
    media = content_type(msg) != "text" or len(msg.html_text or "") > 3000
    sent = 0
    for admin_id in await ctx.admin_ids("support"):
        old = await ctx.db.fetchone("SELECT message_id FROM ticket_notifs WHERE ticket_id=? AND admin_id=?", (tid, admin_id))
        if media:                                # the original goes above the card; the card then moves below it
            try:
                m = await bot.copy_message(admin_id, msg.chat.id, msg.message_id)
                await ctx.cleaner.track(admin_id, m.message_id, "card", ticket_id=tid)
            except TelegramAPIError as e:
                log.warning("ticket #%s: cannot copy media to %s: %s", tid, admin_id, e)
                continue
            if old:
                await ctx.cleaner.delete_now(bot, admin_id, [old["message_id"]])
                old = None
        mid = await _send_or_edit(bot, admin_id, text, markup, old["message_id"] if old else None)
        if mid is None and old:                  # the old card is gone (deleted by hand): start a new one
            mid = await _send_or_edit(bot, admin_id, text, markup, None)
        if mid is None:
            continue
        await ctx.db.batch([("DELETE FROM ticket_notifs WHERE ticket_id=? AND admin_id=?", (tid, admin_id)),
                            ("INSERT INTO ticket_notifs(ticket_id, admin_id, message_id, is_media) VALUES(?,?,?,0)",
                             (tid, admin_id, mid))])
        await ctx.cleaner.track(admin_id, mid, "card", ticket_id=tid)
        sent += 1
    return sent


async def user_message(bot: Bot, ctx: AppContext, tid: int, msg: Message) -> int:
    """Store a user's message in a ticket and bring it to the admins. Returns how many admins got it."""
    await add_msg(ctx, tid, "user", msg.chat.id, msg.message_id, preview_of(msg), body=body_of(msg), msg=msg)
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
    if header is None:
        header = t(ctx, row["kind"], "reply", ticket_id=tid, category=category_label(ctx, row["category"]))
    markup = user_markup(ctx, tid)
    ids, carrier, _ = await copy_with_header(bot, row["user_id"], msg, header, markup)
    if not carrier:
        return False
    for mid in ids:
        await ctx.cleaner.keep(row["user_id"], mid, tid)
    # the record of the answer is the copy the user got (the admin's typed message is tidied away)
    await add_msg(ctx, tid, "admin", row["user_id"], ids[0], preview_of(msg), admin_id=msg.from_user.id,
                  body=body_of(msg), msg=msg)
    await retire_cards(bot, ctx, tid)                                 # answered: the cards leave the admins' chats
    await ctx.audit(msg.from_user.id, "ticket_reply", f"#{tid}")
    return True


async def admin_message(bot: Bot, ctx: AppContext, user_id: int, category: str, msg: Message) -> int | None:
    """An admin writes to a user first (users panel): it becomes a personal-message conversation the user can answer."""
    tid = await create(ctx, user_id, "pm", category, "پیام مدیریت", status="answered")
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
    await retire_cards(bot, ctx, tid)
    await ctx.audit(by, "ticket_reject" if reject else "ticket_close", f"#{tid}" + (" (user)" if by_user else ""))
    if by_user:
        for admin_id in await ctx.admin_ids("support"):
            await send(bot, admin_id, f"🔒 کاربر {KIND_NAME[row['kind']]} #{tid} ({CAT_NAME[row['category']]}) را بست.",
                       kb([ab("📜 جزئیات", f"tka:v:{tid}:c")]), kind="notice", ttl=6 * 3600)
        return True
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


HISTORY_BUDGET = 3000             # characters of history on one screen (the rest of the screen fits in 4096)


async def history(ctx: AppContext, tid: int, limit: int = 10) -> list[str]:
    rows = await ctx.db.fetchall("SELECT * FROM (SELECT * FROM ticket_msgs WHERE ticket_id=? ORDER BY id DESC LIMIT ?) "
                                 "ORDER BY id", (tid, limit))
    out = []
    for r in rows:
        icon = "👤" if r["sender"] == "user" else "🛡"
        body = r["body"] if r["body"] and len(r["body"]) <= 700 else esc(r["preview"])   # never cut HTML in half
        out.append(f"{icon} <i>{jdate.fmt(r['created_at'], ctx.tz)}</i> — {body}")
    while len(out) > 1 and sum(len(x) + 1 for x in out) > HISTORY_BUDGET:   # whole lines only: HTML stays valid
        out.pop(0)
    return out


# ---- the conversation viewer: a readable transcript + the files ---------------------------------------------------
PAGE_CHARS = 3300
MEDIA_LIMIT = 10


async def _names(ctx: AppContext, rows) -> dict[int, str]:
    out: dict[int, str] = {}
    for aid in {r["admin_id"] for r in rows if r["admin_id"]}:
        u = await ctx.db.fetchone("SELECT first_name FROM users WHERE id=?", (aid,))
        out[aid] = esc(u["first_name"]) if u and u["first_name"] else "مدیریت"
    return out


def _block(ctx: AppContext, r, who: str) -> str:
    """One message of the transcript: who and when, what kind of file, then the text in a quote."""
    head = f"{'👤' if r['sender'] == 'user' else '🛡'} <b>{who}</b> · <i>{jdate.fmt(r['created_at'], ctx.tz)}</i>"
    parts = [head]
    if r["ctype"] in LABELS:
        parts.append(f"{LABELS[r['ctype']]}" + ("" if r["file_id"] else " <i>(فایل در دسترس نیست)</i>"))
    text = r["html"] or ("" if r["ctype"] else esc(r["preview"]))
    if text and len(text) > 1500:
        text = esc(plain(text)[:1500]) + "…"
    if text:
        parts.append(f"<blockquote>{text}</blockquote>")
    return "\n".join(parts)


async def transcript(ctx: AppContext, tid: int, *, admin_view: bool) -> list[str]:
    """The whole conversation as pages of text (oldest first)."""
    rows = await ctx.db.fetchall("SELECT * FROM ticket_msgs WHERE ticket_id=? ORDER BY id", (tid,))
    names = await _names(ctx, rows)
    blocks = []
    for r in rows:
        if r["sender"] == "user":
            who = "کاربر" if admin_view else "شما"
        else:
            who = names.get(r["admin_id"], "مدیریت") if admin_view else "پشتیبانی"
        blocks.append(_block(ctx, r, who))
    pages, cur = [], ""
    for b in blocks:
        if cur and len(cur) + len(b) + 2 > PAGE_CHARS:
            pages.append(cur)
            cur = ""
        cur += ("\n\n" if cur else "") + b
    if cur:
        pages.append(cur)
    return pages


async def media_rows(ctx: AppContext, tid: int):
    return await ctx.db.fetchall(
        "SELECT * FROM (SELECT * FROM ticket_msgs WHERE ticket_id=? AND ctype IS NOT NULL AND ctype<>'text' "
        "ORDER BY id DESC LIMIT ?) ORDER BY id", (tid, MEDIA_LIMIT))


async def send_files(bot: Bot, ctx: AppContext, tid: int, chat_id: int) -> int:
    """Send the conversation's files (newest ones, in order) to `chat_id`, each captioned with who sent it and when.
    Sent from the stored file id, so it works even after the original chat messages were removed."""
    rows = await media_rows(ctx, tid)
    names = await _names(ctx, rows)
    sender_of = {"photo": bot.send_photo, "video": bot.send_video, "document": bot.send_document,
                 "animation": bot.send_animation, "audio": bot.send_audio, "voice": bot.send_voice,
                 "sticker": bot.send_sticker, "video_note": bot.send_video_note}
    sent = 0
    for r in rows:
        who = "👤 کاربر" if r["sender"] == "user" else f"🛡 {names.get(r['admin_id'], 'مدیریت')}"
        caption = f"{who} · {jdate.fmt(r['created_at'], ctx.tz)}" + (f"\n{r['html']}" if r["html"] else "")
        try:
            if r["file_id"]:
                kw = {} if r["ctype"] in ("sticker", "video_note") else {"caption": caption[:1000]}
                m = await sender_of[r["ctype"]](chat_id, r["file_id"], **kw)
            else:                                                    # a conversation from before files were stored
                m = await bot.copy_message(chat_id, r["chat_id"], r["message_id"])
        except TelegramAPIError as e:
            log.info("ticket #%s: cannot show a file to %s: %s", tid, chat_id, e)
            continue
        await ctx.cleaner.track(chat_id, m.message_id, "notice", 3600)
        sent += 1
    return sent
