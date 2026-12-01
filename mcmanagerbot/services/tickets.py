"""Conversations: feature requests, bug reports and personal messages - one engine for all three.

Every conversation has a kind (feature / bug / pm) and a category (bot / migration / template), so both the user
and the admins always see what it is about.

* A user message (any type: text, photo, file, voice...) reaches every admin with the `support` permission as ONE
  short card per conversation (kind, category, user, the messages since the last answer) with "open" / close /
  reject. Replying to the card (Telegram reply) answers the user straight away.
* The conversation itself is ONE screen (see `render`): a chat-like transcript, its files on numbered buttons;
  whatever the admin types while it is open goes to the user (handlers/admin/tickets_ui.py).
* An admin's answer (any type) is copied to the user with the buttons  ✍️ پاسخ / 🔒 بستن گفتگو.
* Everything is stored (ticket_msgs), so the whole history can be shown again from the admin panel.
* Both sides' messages are "keep" messages: the clean-up never deletes a conversation.
* ONE card per conversation in each admin's chat: the user's messages since the last answer are merged into it and
  the card is edited in place (media is copied above it and the card moves below). When the conversation is
  answered, closed or rejected, its cards are removed from the admins' chats (the history stays in the database
  and in the conversation screen) - no pile of cards, no live stale buttons. A card still waiting is re-sent
  silently before Telegram's 48-hour deletion limit (`refresh_cards`), so it can always be cleaned away.
"""
from __future__ import annotations

import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardMarkup, Message, ReplyParameters

from ..context import AppContext
from ..core import jdate
from ..core.htmlutil import Html, as_html, esc, fill, icon_html, plain, strip_icons, strip_premium
from ..core.ticket_defaults import CATEGORIES, KINDS, PM_CATEGORY, text_key
from ..ui import ab, kb, send

log = logging.getLogger("mcmanagerbot.tickets")

KIND_ICON = {"feature": "💡", "bug": "🐞", "pm": "✉️"}
KIND_NAME = {"feature": "درخواست فیچر", "bug": "گزارش باگ", "pm": "پیام شخصی"}
CAT_NAME = {"bot": "🤖 بات", "migration": "🔄 مهاجرت", "template": "🎨 تمپلیت", PM_CATEGORY: "💬 عمومی"}
STATUS_NAMES = {"open": "🔴 منتظر ما", "answered": "🟡 منتظر کاربر", "closed": "⚪️ بسته"}         # admin side
USER_STATUS = {"open": "🕓 در انتظار پاسخ", "answered": "💬 پاسخ داده شد", "closed": "⚪️ بسته"}     # user side

# set by the admin conversation screen: (bot, ctx, ticket id, admin id) -> True when that admin has the conversation
# open right now and its screen was updated in place (no card is needed then)
LIVE = None


def t(ctx: AppContext, kind: str, stage: str, **values) -> str:
    """A section's own text for a stage."""
    return ctx.texts.get(text_key(kind, stage), **values)


def category_label(ctx: AppContext, category: str) -> str:
    """The category as the user sees it on a button: its (editable) button label, as plain text."""
    if category not in CATEGORIES:
        return plain(CAT_NAME.get(category, category))
    return plain(ctx.buttons.label(f"cat_{category}"))


def category_html(ctx: AppContext, category: str) -> Html:
    """The category inside a message: its button label with the button's premium icon in front."""
    if category not in CATEGORIES:
        return Html(esc(category_label(ctx, category)))
    return Html(icon_html(category_label(ctx, category), ctx.buttons.emoji(f"cat_{category}")))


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
                  admin_id: int | None = None, body: str = "", msg: Message | None = None,
                  copies: list[int] | None = None, html: str | None = None) -> None:
    """Store a conversation message. With `msg` its type, file and formatted text are kept as well, so the whole
    conversation can be shown again (files included) even after the chat copies are gone.
    sender 'note' = an internal note of an admin: never sent, does not change the status."""
    now = int(time.time())
    ctype = content_type(msg) if msg else None
    if html is None:
        html = msg.html_text if msg and (msg.text or msg.caption) else ""
    ops = [("INSERT INTO ticket_msgs(ticket_id, sender, admin_id, chat_id, message_id, preview, body, created_at, "
            "ctype, file_id, html, copies) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, sender, admin_id, chat_id, message_id, preview, body, now, ctype, file_of(msg) if msg else None,
             html[:3000], ",".join(map(str, copies or []))))]
    if sender != "note":
        ops.append(("UPDATE tickets SET status=?, updated_at=?, reminded_at=NULL WHERE id=? AND status<>'closed'",
                    ("open" if sender == "user" else "answered", now, tid)))
    await ctx.db.batch(ops)


async def unanswered(ctx: AppContext, tid: int) -> int:
    """User messages since the last admin answer (flood control)."""
    last_admin = await ctx.db.scalar("SELECT MAX(id) FROM ticket_msgs WHERE ticket_id=? AND sender='admin'", (tid,), 0)
    return await ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs WHERE ticket_id=? AND sender='user' AND id>?",
                               (tid, last_admin), 0)


# ---- rendering ------------------------------------------------------------------------
def admin_markup(row) -> InlineKeyboardMarkup:
    """Buttons under a conversation card in an admin's chat: everything an admin can do with it."""
    tid = row["id"]
    return kb([ab("💬 باز کردن و پاسخ", f"tka:v:{tid}:c", "success")],
              [ab("⚡️ پاسخ آماده", f"tka:q:{tid}:c"), ab("✅ بستن", f"tka:cl:{tid}:c")])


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
            f"👤 {await who(ctx, row['user_id'])}\n💬 پیام {n} کاربر\n"
            f"<i>↩️ روی همین پیام ریپلای کنید تا پاسخ برای کاربر برود.</i>")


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
        if LIVE is not None and await LIVE(bot, ctx, tid, admin_id):   # watching it right now: updated in place
            sent += 1
            continue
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
        header = t(ctx, row["kind"], "reply", ticket_id=tid, category=category_html(ctx, row["category"]))
    markup = user_markup(ctx, tid)
    ids, carrier, _ = await copy_with_header(bot, row["user_id"], msg, header, markup)
    if not carrier:
        return False
    for mid in ids:
        await ctx.cleaner.keep(row["user_id"], mid, tid)
    # the record of the answer is the copy the user got (the admin's typed message is tidied away)
    await add_msg(ctx, tid, "admin", row["user_id"], ids[0], preview_of(msg), admin_id=msg.from_user.id,
                  body=body_of(msg), msg=msg, copies=ids)
    await retire_cards(bot, ctx, tid)                                 # answered: the cards leave the admins' chats
    await ctx.audit(msg.from_user.id, "ticket_reply", f"#{tid}")
    return True


async def admin_text(bot: Bot, ctx: AppContext, tid: int, html: str, admin_id: int) -> bool:
    """Send a ready-made HTML text (a ⚡️ ready answer) as an admin's answer. False if the user can't be reached."""
    row = await get(ctx, tid)
    if not row:
        return False
    header = t(ctx, row["kind"], "reply", ticket_id=tid, category=category_html(ctx, row["category"]))
    sent = await send(bot, row["user_id"], f"{header}\n\n{html}", user_markup(ctx, tid), kind="keep", ticket_id=tid)
    if sent is None:
        return False
    preview = plain(html).replace("\n", " ")[:200]
    await add_msg(ctx, tid, "admin", row["user_id"], sent.message_id, preview, admin_id=admin_id, body=html[:3000],
                  html=html, copies=[sent.message_id])
    await retire_cards(bot, ctx, tid)
    await ctx.audit(admin_id, "ticket_reply", f"#{tid} (ready answer)")
    return True


# ---- ready answers (⚡️) ---------------------------------------------------------------------------------------
async def canned_list(ctx: AppContext):
    return await ctx.db.fetchall("SELECT * FROM canned ORDER BY sort, id")


async def canned_text(ctx: AppContext, cid: int, tid: int) -> str | None:
    """A ready answer with its {name} / {ticket_id} filled in for this conversation."""
    c = await ctx.db.fetchone("SELECT body FROM canned WHERE id=?", (cid,))
    row = await get(ctx, tid)
    if not c or not row:
        return None
    u = await ctx.db.fetchone("SELECT first_name FROM users WHERE id=?", (row["user_id"],))
    return fill(c["body"], name=(u["first_name"] if u and u["first_name"] else ""), ticket_id=tid)


async def admin_message(bot: Bot, ctx: AppContext, user_id: int, category: str, msg: Message) -> int | None:
    """An admin writes to a user first (users panel): it becomes a personal-message conversation the user can answer."""
    tid = await create(ctx, user_id, "pm", category, "پیام مدیریت", status="answered")
    header = ctx.texts.get("admin_message") + f" — #{tid}"
    if await admin_reply(bot, ctx, tid, msg, header=header):
        return tid
    await ctx.db.execute("DELETE FROM tickets WHERE id=?", (tid,))
    return None


async def close(bot: Bot, ctx: AppContext, tid: int, by: int | None, *, reason: str | None = None,
                reject: bool = False, by_user: bool = False, dup_of: int | None = None, auto: bool = False) -> bool:
    """Close a conversation: solved (default), rejected with a reason, a duplicate of another one, or automatically
    (`auto`: the user did not answer)."""
    if dup_of:
        reason = f"تکراری از #{dup_of}"
    elif auto:
        reason = "بسته شدن خودکار (پاسخی از کاربر نیامد)"
    n = await ctx.db.rowcount("UPDATE tickets SET status='closed', updated_at=?, closed_by=?, close_note=?, dup_of=? "
                              "WHERE id=? AND status<>'closed'", (int(time.time()), by, reason, dup_of, tid))
    if not n:
        return False
    row = await get(ctx, tid)
    await retire_cards(bot, ctx, tid)
    action = "ticket_duplicate" if dup_of else "ticket_autoclose" if auto else "ticket_reject" if reject else "ticket_close"
    await ctx.audit(by, action, f"#{tid}" + (f" -> #{dup_of}" if dup_of else "") + (" (user)" if by_user else ""))
    if by_user:
        for admin_id in await ctx.admin_ids("support"):
            await send(bot, admin_id, f"🔒 کاربر {KIND_NAME[row['kind']]} #{tid} ({CAT_NAME[row['category']]}) را بست.",
                       kb([ab("💬 باز کردن", f"tka:v:{tid}:c")]), kind="notice", ttl=6 * 3600)
        return True
    if dup_of:
        text = t(ctx, row["kind"], "duplicate", ticket_id=tid, dup_id=dup_of)
    elif auto:
        text = ctx.texts.get("ticket_autoclosed", ticket_id=tid)
    elif reject:
        text = t(ctx, row["kind"], "rejected", ticket_id=tid, reason=Html(as_html(reason) or "—"))
    else:
        text = t(ctx, row["kind"], "closed", ticket_id=tid)
    markup = after_close_markup(ctx, row["kind"])
    await send(bot, row["user_id"], text, markup, kind="keep", ticket_id=tid)
    return True


async def reopen(ctx: AppContext, tid: int) -> bool:
    return bool(await ctx.db.rowcount("UPDATE tickets SET status='open', updated_at=?, closed_by=NULL, close_note=NULL "
                                      "WHERE id=? AND status='closed'", (int(time.time()), tid)))


# ---- the conversation screen: a chat-like transcript, its files on numbered buttons --------------------------------
PAGE_CHARS = 2900                 # transcript characters on one screen (header + footer fit in Telegram's 4096)
LONG_TEXT = 1200                  # a longer message is cut (its full text is in the stored file/message)
FOLD_TEXT = 300                   # a longer message is shown folded (tap to expand)
CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
UNDO_SECONDS = 300                # an admin can take an answer back during this time


def num(n: int) -> str:
    """①, ②... for file numbers (plain numbers after 20)."""
    return CIRCLED[n - 1] if 1 <= n <= len(CIRCLED) else f"({n})"


def ago(ts: int, now: int | None = None) -> str:
    """'5 دقیقه' / '2 ساعت' / '3 روز' since `ts`."""
    s = max(0, (now or int(time.time())) - int(ts))
    if s < 60:
        return "همین الان"
    if s < 3600:
        return f"{s // 60} دقیقه"
    if s < 86400:
        return f"{s // 3600} ساعت"
    return f"{s // 86400} روز"


def stamp(ts: int, tz, now: int | None = None) -> str:
    """Time of a message: only the clock for today, the date too for older ones."""
    full = jdate.fmt(ts, tz)
    return full.split(" ")[1] if full.split(" ")[0] == jdate.fmt(now or time.time(), tz, with_time=False) else full


async def _names(ctx: AppContext, rows) -> dict[int, str]:
    out: dict[int, str] = {}
    for aid in {r["admin_id"] for r in rows if r["admin_id"]}:
        u = await ctx.db.fetchone("SELECT first_name FROM users WHERE id=?", (aid,))
        out[aid] = esc(u["first_name"]) if u and u["first_name"] else "مدیریت"
    return out


def _quote(text: str) -> str:
    if len(plain(text)) > LONG_TEXT:          # (premium emoji tags make the HTML much longer than what is seen)
        text = esc(plain(text)[:LONG_TEXT]) + "…"
    tag = "blockquote expandable" if len(plain(text)) > FOLD_TEXT or text.count("\n") > 4 else "blockquote"
    return f"<{tag}>{text}</blockquote>"


def _block(ctx: AppContext, r, who: str, file_no: int | None, now: int) -> str:
    """One message: who and when, its file (with its number), then its text in a quote."""
    icon = {"user": "👤", "admin": "🛡", "note": "📝"}[r["sender"]]
    parts = [f"{icon} <b>{who}</b> · <i>{stamp(r['created_at'], ctx.tz, now)}</i>"]
    if r["ctype"] in LABELS:
        parts.append(f"{LABELS[r['ctype']]} {num(file_no)}" if file_no else
                     f"{LABELS[r['ctype']]} <i>(فایل در دسترس نیست)</i>")
    text = r["html"] or ("" if r["ctype"] else esc(r["preview"]))
    if text:
        parts.append(_quote(text))
    return "\n".join(parts)


async def conversation(ctx: AppContext, tid: int, *, admin_view: bool, page: int = 0,
                       user_name: str = "کاربر") -> tuple[str, list[tuple[int, int, str]], int, int]:
    """One page of the conversation, as (text, [(file number, message row id, label)], page, page count).
    Page 0 is the newest; the messages of a page are in chat order (oldest at the top). Internal notes only for admins."""
    rows = await ctx.db.fetchall("SELECT * FROM ticket_msgs WHERE ticket_id=? ORDER BY id", (tid,))
    if not admin_view:
        rows = [r for r in rows if r["sender"] != "note"]
    names = await _names(ctx, rows)
    now = int(time.time())
    blocks: list[tuple[str, tuple[int, int, str] | None]] = []
    n_files = 0
    for r in rows:
        file_no = None
        if r["ctype"] in LABELS and (r["file_id"] or r["message_id"]):
            n_files += 1
            file_no = n_files
        if r["sender"] == "user":
            who = user_name if admin_view else "شما"
        elif r["sender"] == "note":
            who = f"یادداشت {names.get(r['admin_id'], 'مدیریت')} <i>(فقط مدیران)</i>"
        else:
            who = names.get(r["admin_id"], "مدیریت") if admin_view else "پشتیبانی"
        blocks.append((_block(ctx, r, who, file_no, now),
                       (file_no, r["id"], LABELS[r["ctype"]].split(" ")[0]) if file_no else None))
    pages: list[list] = []                       # newest page first
    cur: list = []
    size = 0
    for b in reversed(blocks):
        if cur and size + len(b[0]) + 2 > PAGE_CHARS:
            pages.append(cur)
            cur, size = [], 0
        cur.insert(0, b)
        size += len(b[0]) + 2
    if cur:
        pages.append(cur)
    if not pages:
        return "<i>پیامی ثبت نشده.</i>", [], 0, 1
    page = max(0, min(page, len(pages) - 1))
    chosen = pages[page]
    return "\n\n".join(b[0] for b in chosen), [b[1] for b in chosen if b[1]], page, len(pages)


async def file_row(ctx: AppContext, row_id: int):
    return await ctx.db.fetchone("SELECT * FROM ticket_msgs WHERE id=?", (row_id,))


async def peek(bot: Bot, ctx: AppContext, r, chat_id: int, under: int | None, admin_view: bool) -> bool:
    """Show one file of a conversation in `chat_id`, under its screen (`under`); the file shown before goes."""
    await ctx.cleaner.drop_peeks(bot, chat_id)
    names = await _names(ctx, [r])
    if r["sender"] == "user":
        who = "👤 کاربر" if admin_view else "👤 شما"
    else:
        who = f"🛡 {names.get(r['admin_id'], 'مدیریت')}" if admin_view else "🛡 پشتیبانی"
    caption = f"{who} · {jdate.fmt(r['created_at'], ctx.tz)}" + (f"\n{r['html']}" if r["html"] else "")
    sender_of = {"photo": bot.send_photo, "video": bot.send_video, "document": bot.send_document,
                 "animation": bot.send_animation, "audio": bot.send_audio, "voice": bot.send_voice,
                 "sticker": bot.send_sticker, "video_note": bot.send_video_note}
    reply = ReplyParameters(message_id=under, allow_sending_without_reply=True) if under else None
    try:
        if r["file_id"]:
            kw = {} if r["ctype"] in ("sticker", "video_note") else {"caption": caption[:1000]}
            m = await sender_of[r["ctype"]](chat_id, r["file_id"], reply_parameters=reply, **kw)
            mid = m.message_id
        else:                                                    # stored before files were kept: copy the original
            mid = (await bot.copy_message(chat_id, r["chat_id"], r["message_id"], reply_parameters=reply)).message_id
    except TelegramAPIError as e:
        log.info("ticket #%s: cannot show a file to %s: %s", r["ticket_id"], chat_id, e)
        return False
    await ctx.cleaner.track(chat_id, mid, "peek", 6 * 3600, ticket_id=r["ticket_id"])
    return True


async def last_own_answer(ctx: AppContext, tid: int, admin_id: int):
    """The admin's latest answer if it can still be taken back: recent, and nothing came after it (notes aside)."""
    r = await ctx.db.fetchone("SELECT * FROM ticket_msgs WHERE ticket_id=? AND sender<>'note' ORDER BY id DESC LIMIT 1",
                              (tid,))
    if r and r["sender"] == "admin" and r["admin_id"] == admin_id and r["copies"] and time.time() - r["created_at"] < UNDO_SECONDS:
        return r
    return None


async def take_back(bot: Bot, ctx: AppContext, row_id: int, admin_id: int) -> bool:
    """Delete an answer from the user's chat and from the conversation; the status follows the remaining messages."""
    r = await ctx.db.fetchone("SELECT * FROM ticket_msgs WHERE id=?", (row_id,))
    last = await last_own_answer(ctx, r["ticket_id"], admin_id) if r else None
    if last is None or last["id"] != row_id:
        return False
    ids = [int(x) for x in r["copies"].split(",") if x]
    try:
        await bot.delete_messages(r["chat_id"], ids)
    except TelegramAPIError as e:
        log.info("ticket #%s: cannot take an answer back: %s", r["ticket_id"], e)
        return False
    marks = ",".join("?" * len(ids))
    await ctx.db.batch([
        (f"DELETE FROM tracked WHERE chat_id=? AND message_id IN ({marks})", (r["chat_id"], *ids)),
        ("DELETE FROM ticket_msgs WHERE id=?", (row_id,)),
    ])
    last = await ctx.db.scalar("SELECT sender FROM ticket_msgs WHERE ticket_id=? AND sender<>'note' "
                               "ORDER BY id DESC LIMIT 1", (r["ticket_id"],))
    await ctx.db.execute("UPDATE tickets SET status=? WHERE id=? AND status<>'closed'",
                         ("answered" if last == "admin" else "open", r["ticket_id"]))
    await ctx.audit(admin_id, "ticket_unsend", f"#{r['ticket_id']}")
    return True


# ---- cards that wait long: re-sent before Telegram's 48-hour limit, so they can always be deleted ------------------
CARD_REFRESH = 40 * 3600


async def refresh_cards(bot: Bot, ctx: AppContext, now: int | None = None) -> None:
    now = now or int(time.time())
    rows = await ctx.db.fetchall("SELECT DISTINCT chat_id, ticket_id FROM tracked WHERE kind='card' AND ticket_id IS NOT "
                                 "NULL AND chat_id>0 AND created_at>0 AND created_at<? LIMIT 50", (now - CARD_REFRESH,))
    for r in rows:
        chat_id, tid = r["chat_id"], r["ticket_id"]
        old = [x["message_id"] for x in await ctx.db.fetchall(
            "SELECT message_id FROM tracked WHERE kind='card' AND chat_id=? AND ticket_id=?", (chat_id, tid))]
        row = await get(ctx, tid)
        if row and row["status"] == "open" and await ctx.db.scalar(
                "SELECT 1 FROM ticket_notifs WHERE ticket_id=? AND admin_id=?", (tid, chat_id)):
            text = await card_text(ctx, row)
            try:
                m = await bot.send_message(chat_id, text, reply_markup=admin_markup(row), disable_notification=True)
            except TelegramAPIError as e:
                log.info("ticket #%s: cannot refresh the card of %s: %s", tid, chat_id, e)
                await ctx.db.execute("UPDATE tracked SET created_at=? WHERE kind='card' AND chat_id=? AND ticket_id=?",
                                     (now, chat_id, tid))         # try again later, not on every tick
                continue
            await ctx.db.batch([("DELETE FROM ticket_notifs WHERE ticket_id=? AND admin_id=?", (tid, chat_id)),
                                ("INSERT INTO ticket_notifs(ticket_id, admin_id, message_id, is_media) VALUES(?,?,?,0)",
                                 (tid, chat_id, m.message_id))])
            await ctx.cleaner.track(chat_id, m.message_id, "card", ticket_id=tid)
        try:
            await bot.delete_messages(chat_id, old)
        except TelegramAPIError:
            pass
        marks = ",".join("?" * len(old))
        await ctx.db.execute(f"DELETE FROM tracked WHERE chat_id=? AND message_id IN ({marks})", (chat_id, *old))


async def retire_own_card(bot: Bot, ctx: AppContext, tid: int, admin_id: int) -> None:
    """An admin opened the conversation: their own card of it (and the files above it) leave their chat."""
    rows = await ctx.db.fetchall("SELECT message_id FROM tracked WHERE kind='card' AND chat_id=? AND ticket_id=?",
                                 (admin_id, tid))
    await ctx.db.execute("DELETE FROM ticket_notifs WHERE ticket_id=? AND admin_id=?", (tid, admin_id))
    if rows:
        await ctx.cleaner.delete_now(bot, admin_id, [r["message_id"] for r in rows])


# ---- bug stages ---------------------------------------------------------------------------------------------------
STAGES = {"confirmed": "✔️ تایید شد", "fixing": "🛠 در حال رفع", "fixed": "✅ رفع شد"}


async def duplicates(ctx: AppContext, tid: int):
    return await ctx.db.fetchall("SELECT * FROM tickets WHERE dup_of=? ORDER BY id", (tid,))


async def _notice(bot: Bot, ctx: AppContext, row, html: str, admin_id: int | None) -> bool:
    """Tell a conversation's user something (a stage, a fix); it is kept in the conversation as an answer."""
    markup = user_markup(ctx, row["id"]) if row["status"] != "closed" else after_close_markup(ctx, row["kind"])
    sent = await send(bot, row["user_id"], html, markup, kind="keep", ticket_id=row["id"])
    if sent is None:
        return False
    await add_msg(ctx, row["id"], "admin", row["user_id"], sent.message_id, plain(html)[:200], admin_id=admin_id,
                  html=html)
    return True


async def set_stage(bot: Bot, ctx: AppContext, tid: int, stage: str | None, admin_id: int) -> int:
    """Set a bug report's stage and tell its user. When it is fixed, everyone whose report was closed as a duplicate of
    it is told too. Returns how many duplicate reporters were told (-1 if nothing changed)."""
    row = await get(ctx, tid)
    if not row or row["kind"] != "bug" or (stage is not None and stage not in STAGES) or row["stage"] == stage:
        return -1
    await ctx.db.execute("UPDATE tickets SET stage=? WHERE id=?", (stage, tid))
    await ctx.audit(admin_id, "bug_stage", f"#{tid} -> {stage or '-'}")
    if stage is None:
        return 0
    if await _notice(bot, ctx, row, ctx.texts.get(f"bug_stage_{stage}", ticket_id=tid), admin_id):
        await retire_cards(bot, ctx, tid)                             # the user was answered: the cards can go
    told = 0
    if stage == "fixed":
        for d in await duplicates(ctx, tid):
            if await _notice(bot, ctx, d, ctx.texts.get("bug_dup_fixed", ticket_id=d["id"]), admin_id):
                told += 1
    return told


# ---- conversations waiting for the user: a reminder, then closed --------------------------------------------------
REMIND_GRACE = 86400              # the conversation closes this long after the reminder


async def autoclose(bot: Bot, ctx: AppContext, now: int | None = None) -> None:
    days = ctx.settings.get("ticket_autoclose_days") or 0
    if days <= 0:
        return
    now = now or int(time.time())
    rows = await ctx.db.fetchall(
        "SELECT * FROM tickets WHERE status='answered' AND updated_at<? "
        "AND NOT (kind='bug' AND stage IN ('confirmed','fixing')) ORDER BY id LIMIT 100", (now - days * 86400,))
    for row in rows:
        if row["reminded_at"] is None:
            sent = await send(bot, row["user_id"], ctx.texts.get("ticket_remind", ticket_id=row["id"]),
                              user_markup(ctx, row["id"]), kind="notice", ttl=2 * 86400, ticket_id=row["id"])
            await ctx.db.execute("UPDATE tickets SET reminded_at=? WHERE id=?", (now, row["id"]))
            if sent is None:
                log.info("ticket #%s: reminder not delivered", row["id"])
        elif now - row["reminded_at"] >= REMIND_GRACE:
            await close(bot, ctx, row["id"], None, auto=True)
