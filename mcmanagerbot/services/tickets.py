"""Conversations: feature requests, bug reports and personal messages - one engine for all three.

Every conversation has a kind (feature / bug / pm) and a category (bot / migration / template), so both the user
and the admins always see what it is about.

* ONE notification per conversation on each side, replaced (a new message, so Telegram notifies) whenever there is
  something new, with "👁 show" and "⏰ later":
  - an admin's card: what it is, from whom, a preview of the newest message, how many more. Replying to the card
    (Telegram reply) answers the user straight away;
  - the user's notification: the "answer came" title, a preview of the newest answer, how many more.
  Pressing "show" turns the notification into the conversation's screen; "later" removes it (the conversation stays
  in the inbox / in "my messages", where unread answers are counted).
* The conversation itself is ONE screen on each side: a chat-like transcript (one heading per run of messages of one
  sender), its files on numbered buttons; what is typed while it is open goes into the conversation, and the typed
  message is tidied away. A screen that is open is updated in place when the other side writes.
* Everything is stored (ticket_msgs), so the whole history can be shown again at any time.
* Closing always tells the user how: solved (with an optional note), duplicate of #n, rejected with a reason,
  closed automatically. Cards and notifications still waiting are re-sent silently before Telegram's 48-hour
  deletion limit (`refresh_cards`), so they can always be cleaned away.
"""
from __future__ import annotations

import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup, Message, ReplyParameters

from ..context import AppContext
from ..core import jdate
from ..core.htmlutil import Html, as_html, esc, fill, fit_plain, icon_html, plain, strip_blockquote
from ..core.htmlutil import preview as cut_html
from ..core.ticket_defaults import CATEGORIES, KINDS, PM_CATEGORY, text_key
from ..core.utils import fmt_usd
from ..ui import ab, kb, send
from . import payreq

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


def preview_of(msg: Message) -> str:
    label = LABELS.get(content_type(msg) or "", "")
    body = (msg.text or msg.caption or "").strip().replace("\n", " ")
    return ((label + " " if label else "") + body)[:200] or "—"


STORE_HTML = 30000               # stored HTML of one message (formatting / premium emoji make it much longer than the text)


def body_of(msg: Message) -> str:
    """The message as one HTML line/paragraph of the merged admin card (label + formatted text)."""
    label = LABELS.get(content_type(msg) or "", "")
    text = cut_html(msg.html_text, STORE_HTML) if (msg.text or msg.caption) else ""
    return (label + " " if label and text else label) + text or "—"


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


async def created_recently(ctx: AppContext, user_id: int, seconds: int = 3600) -> int:
    """Conversations the user started in the last `seconds` (not the ones an admin started by writing to them)."""
    return await ctx.db.scalar(
        "SELECT COUNT(*) FROM tickets t WHERE t.user_id=? AND t.created_at>=? AND COALESCE((SELECT m.sender FROM "
        "ticket_msgs m WHERE m.ticket_id=t.id ORDER BY m.id LIMIT 1), 'user')<>'admin'",
        (user_id, int(time.time()) - seconds), 0)


async def rate_limited(ctx: AppContext, user_id: int) -> int | None:
    """The hourly limit of new conversations when the user has reached it, else None."""
    limit = ctx.settings.get("ticket_new_per_hour") or 0
    if limit > 0 and await created_recently(ctx, user_id) >= limit:
        return limit
    return None


ADMIN_SUBJECT = "پیام مدیریت"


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
                  copies: list[int] | None = None, html: str | None = None, req_id: int | None = None) -> int:
    """Store a conversation message. With `msg` its type, file and formatted text are kept as well, so the whole
    conversation can be shown again (files included) even after the chat copies are gone.
    sender 'note' = an internal note of an admin: never sent, does not change the status."""
    now = int(time.time())
    ctype = content_type(msg) if msg else None
    if html is None:
        html = msg.html_text if msg and (msg.text or msg.caption) else ""
    ops = [("INSERT INTO ticket_msgs(ticket_id, sender, admin_id, chat_id, message_id, preview, body, created_at, "
            "ctype, file_id, html, copies, req_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, sender, admin_id, chat_id, message_id, preview, body, now, ctype, file_of(msg) if msg else None,
             cut_html(html, STORE_HTML), ",".join(map(str, copies or [])), req_id))]   # (never cut inside a tag)
    if sender != "note":
        ops.append(("UPDATE tickets SET status=?, updated_at=?, reminded_at=NULL WHERE id=? AND status<>'closed'",
                    ("open" if sender == "user" else "answered", now, tid)))
    return (await ctx.db.batch(ops))[0]                          # the stored message's id


async def status_from_messages(ctx: AppContext, tid: int) -> str:
    """What a conversation's status is by its messages: waiting for us after a user message, else for the user."""
    last = await ctx.db.scalar("SELECT sender FROM ticket_msgs WHERE ticket_id=? AND sender<>'note' "
                               "ORDER BY id DESC LIMIT 1", (tid,))
    return "answered" if last == "admin" else "open"


async def unanswered(ctx: AppContext, tid: int) -> int:
    """User messages since the last admin answer (flood control)."""
    last_admin = await ctx.db.scalar("SELECT MAX(id) FROM ticket_msgs WHERE ticket_id=? AND sender='admin'", (tid,), 0)
    return await ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs WHERE ticket_id=? AND sender='user' AND id>?",
                               (tid, last_admin), 0)


# ---- notifications: ONE message per conversation on each side ----------------------------------------------------
PREVIEW_CHARS = 180


def admin_markup(row) -> InlineKeyboardMarkup:
    """Buttons under a conversation card in an admin's chat."""
    tid = row["id"]
    return kb([ab("👁 نمایش و پاسخ", f"tka:v:{tid}:c", "success"), ab("⏰ بعداً", f"tka:lt:{tid}")],
              [ab("⚡️ پاسخ آماده", f"tka:q:{tid}:c"), ab("✅ بستن", f"tka:cl:{tid}:c")])


def user_markup(ctx: AppContext, tid: int) -> InlineKeyboardMarkup:
    """Buttons under an answer notification in the user's chat: show the conversation, or put it off."""
    return kb([ctx.buttons.make("ticket_show", f"tk:v:{tid}"), ctx.buttons.make("ticket_later", f"tk:later:{tid}")])


def after_close_markup(ctx: AppContext, kind: str, tid: int | None = None) -> InlineKeyboardMarkup:
    """Buttons under a "closed / declined" notice: see the conversation, start a new one of the same kind, or go home."""
    rows = [[ctx.buttons.make("ticket_view", f"tk:v:{tid}")]] if tid else []
    rows.append([ctx.buttons.make("ticket_new", f"tk:new:{kind}"), ctx.buttons.make("home", "menu:home")])
    return kb(*rows)


async def who(ctx: AppContext, user_id: int) -> str:
    u = await ctx.db.fetchone("SELECT first_name, username FROM users WHERE id=?", (user_id,))
    name = esc(u["first_name"] or user_id) if u else str(user_id)
    if u and u["username"]:
        name += f" (@{esc(u['username'])})"
    return f"{name} — <code>{user_id}</code>"


def preview_html(r) -> str:
    """A message in a line or two: its file kind, then the start of its text (formatting and premium emoji are kept
    when the text is short enough; a long one is cut as plain text)."""
    label = LABELS.get(r["ctype"] or "", "")
    text = strip_blockquote(as_html(r["html"])) if r["html"] else ("" if r["ctype"] else esc(r["preview"]))
    if len(plain(text)) > PREVIEW_CHARS:
        text = esc(plain(text)[:PREVIEW_CHARS]) + "…"
    return (label + (" " if label and text else "") + text) or "—"


async def card_text(ctx: AppContext, row) -> str:
    """An admin's card: what it is, from whom, the newest message and how many more are waiting."""
    last_admin = await ctx.db.scalar("SELECT MAX(id) FROM ticket_msgs WHERE ticket_id=? AND sender='admin'",
                                     (row["id"],), 0)
    msgs = await ctx.db.fetchall("SELECT * FROM ticket_msgs WHERE ticket_id=? AND sender='user' AND id>? ORDER BY id",
                                 (row["id"], last_admin))
    total = await ctx.db.scalar("SELECT COUNT(*) FROM ticket_msgs WHERE ticket_id=? AND sender='user'", (row["id"],), 0)
    cat = "" if row["kind"] == "pm" else f" · {CAT_NAME[row['category']]}"
    title = f"🆕 <b>{KIND_NAME[row['kind']]} جدید #{row['id']}</b>" if total <= 1 else \
        f"📩 <b>پیام تازه در {KIND_NAME[row['kind']]} #{row['id']}</b>"
    lines = [f"{KIND_ICON[row['kind']]} {title}{cat}", f"👤 از {await who(ctx, row['user_id'])}"]
    if msgs:
        lines.append(f"<blockquote>{preview_html(msgs[-1])}</blockquote>")
    if len(msgs) > 1:
        lines.append(f"➕ {len(msgs) - 1} پیام دیگر")
    lines.append("<i>↩️ روی همین پیام ریپلای کنید تا پاسخ برای کاربر برود.</i>")
    return "\n".join(lines)


async def retire_cards(bot: Bot, ctx: AppContext, tid: int) -> None:
    """The conversation was answered / closed: its cards leave every admin's chat (and nobody is reminded of it)."""
    await ctx.db.batch([("DELETE FROM ticket_notifs WHERE ticket_id=?", (tid,)),
                        ("DELETE FROM ticket_snooze WHERE ticket_id=?", (tid,))])
    rows = await ctx.db.fetchall("SELECT chat_id, message_id FROM tracked WHERE kind='card' AND ticket_id=?", (tid,))
    by_chat: dict[int, list[int]] = {}
    for r in rows:
        by_chat.setdefault(r["chat_id"], []).append(r["message_id"])
    for chat_id, ids in by_chat.items():
        await ctx.cleaner.remove(bot, chat_id, ids)


async def retire_own_card(bot: Bot, ctx: AppContext, tid: int, admin_id: int, keep: int | None = None) -> None:
    """An admin opened the conversation (or put it off): their own card of it leaves their chat. `keep`: the card
    that is being turned into the conversation's screen."""
    rows = await ctx.db.fetchall("SELECT message_id FROM tracked WHERE kind='card' AND chat_id=? AND ticket_id=?",
                                 (admin_id, tid))
    await ctx.db.batch([("DELETE FROM ticket_notifs WHERE ticket_id=? AND admin_id=?", (tid, admin_id)),
                        ("DELETE FROM ticket_snooze WHERE ticket_id=? AND admin_id=?", (tid, admin_id))])
    await ctx.cleaner.remove(bot, admin_id, [r["message_id"] for r in rows if r["message_id"] != keep])


# ---- ⏰ later, with a reminder -------------------------------------------------------------------------------------
async def snooze(ctx: AppContext, tid: int, admin_id: int, due: int) -> None:
    """Remind this admin of the conversation at `due` (its card comes back) unless it is answered, closed or the user
    writes again first (then everyone gets the card anyway)."""
    await ctx.db.execute("INSERT OR REPLACE INTO ticket_snooze(ticket_id, admin_id, due) VALUES(?,?,?)",
                         (tid, admin_id, due))


async def snoozed(ctx: AppContext, admin_id: int) -> dict[int, int]:
    """{ticket id: due} of the reminders one admin set."""
    return {r["ticket_id"]: r["due"] for r in await ctx.db.fetchall(
        "SELECT ticket_id, due FROM ticket_snooze WHERE admin_id=?", (admin_id,))}


async def wake_snoozed(bot: Bot, ctx: AppContext, now: int | None = None) -> None:
    """Reminders that are due: the card comes back (with a sound) if the conversation still waits for us."""
    now = now or int(time.time())
    rows = await ctx.db.fetchall("SELECT ticket_id, admin_id FROM ticket_snooze WHERE due<=? ORDER BY due LIMIT 50",
                                 (now,))
    support = set(await ctx.admin_ids("support")) if rows else set()
    for r in rows:
        await ctx.db.execute("DELETE FROM ticket_snooze WHERE ticket_id=? AND admin_id=?", (r["ticket_id"], r["admin_id"]))
        row = await get(ctx, r["ticket_id"])
        if row and row["status"] == "open" and r["admin_id"] in support:
            await _replace_card(bot, ctx, row, r["admin_id"])


async def _replace_card(bot: Bot, ctx: AppContext, row, admin_id: int, silent: bool = False) -> bool:
    """Send this admin a fresh card (a new message, so Telegram notifies) and remove the one before it."""
    tid = row["id"]
    old = [r["message_id"] for r in await ctx.db.fetchall(
        "SELECT message_id FROM tracked WHERE kind='card' AND chat_id=? AND ticket_id=?", (admin_id, tid))]
    sent = await send(bot, admin_id, await card_text(ctx, row), admin_markup(row), kind="card", ticket_id=tid,
                      **({"disable_notification": True} if silent else {}))
    if sent is None:
        return False
    await ctx.cleaner.remove(bot, admin_id, old)
    await ctx.db.batch([("DELETE FROM ticket_notifs WHERE ticket_id=? AND admin_id=?", (tid, admin_id)),
                        ("INSERT INTO ticket_notifs(ticket_id, admin_id, message_id, is_media) VALUES(?,?,?,0)",
                         (tid, admin_id, sent.message_id))])
    return True


async def deliver_to_admins(bot: Bot, ctx: AppContext, tid: int, msg: Message | None = None) -> int:
    """The user wrote: every support admin gets the conversation's card again (or sees it live on its open screen)."""
    row = await get(ctx, tid)
    await ctx.db.execute("DELETE FROM ticket_snooze WHERE ticket_id=?", (tid,))   # everyone gets the card now anyway
    sent = 0
    for admin_id in await ctx.admin_ids("support"):
        if LIVE is not None and await LIVE(bot, ctx, tid, admin_id):   # watching it right now: updated in place
            sent += 1
        elif await _replace_card(bot, ctx, row, admin_id):
            sent += 1
    return sent


async def user_message(bot: Bot, ctx: AppContext, tid: int, msg: Message) -> int:
    """Store a user's message in a ticket and bring it to the admins. Returns how many admins got it.
    The user's typed message is tidied away afterwards: the conversation screen shows it."""
    await add_msg(ctx, tid, "user", msg.chat.id, msg.message_id, preview_of(msg), body=body_of(msg), msg=msg)
    n = await deliver_to_admins(bot, ctx, tid, msg)
    if not n:
        log.warning("ticket #%s: no admin could be reached", tid)
    return n


async def message_edited(bot: Bot, ctx: AppContext, msg: Message) -> bool:
    """Someone edited a message that is part of a conversation (possible while typed messages are not tidied away): the
    stored text follows, and so do the cards / notifications and the screens that show it. Nobody is notified again."""
    if not content_type(msg):
        return False
    r = await ctx.db.fetchone("SELECT m.id, m.sender, m.ticket_id FROM ticket_msgs m JOIN tickets t ON t.id=m.ticket_id "
                              "WHERE m.chat_id=? AND m.message_id=? AND m.sender IN ('user','admin') AND t.status<>'closed' "
                              "ORDER BY m.id DESC LIMIT 1", (msg.chat.id, msg.message_id))
    if r is None:
        return False
    html = cut_html(msg.html_text, STORE_HTML) if (msg.text or msg.caption) else ""
    await ctx.db.execute("UPDATE ticket_msgs SET preview=?, body=?, html=?, ctype=?, file_id=? WHERE id=?",
                         (preview_of(msg), body_of(msg), html, content_type(msg), file_of(msg), r["id"]))
    row = await get(ctx, r["ticket_id"])
    if r["sender"] == "admin":
        if row["user_notif"] and await _still_notif(ctx, row["user_id"], row["user_notif"]):
            await notify_user(bot, ctx, row["id"], silent=True)
        elif USER_LIVE is not None:
            await USER_LIVE(bot, ctx, row["id"], row["user_id"])
        return True
    text = await card_text(ctx, row)
    for admin_id in await ctx.admin_ids("support"):
        if LIVE is not None and await LIVE(bot, ctx, row["id"], admin_id):
            continue
        card = await ctx.db.scalar("SELECT message_id FROM ticket_notifs WHERE ticket_id=? AND admin_id=?",
                                   (row["id"], admin_id))
        if card:
            try:
                await bot.edit_message_text(text, chat_id=admin_id, message_id=card, reply_markup=admin_markup(row))
            except TelegramAPIError as e:
                log.debug("card of ticket #%s in %s not updated: %s", row["id"], admin_id, e)
    return True


# set by the user's conversation screen: (bot, ctx, ticket id, user id) -> True when the user has that conversation open
# right now and their screen was updated in place (no notification is needed then)
USER_LIVE = None


async def mark_seen(ctx: AppContext, tid: int) -> None:
    await ctx.db.execute("UPDATE tickets SET user_seen=COALESCE((SELECT MAX(id) FROM ticket_msgs WHERE ticket_id=?), 0) "
                         "WHERE id=?", (tid, tid))


async def unread(ctx: AppContext, row) -> list:
    """Answers the user has not seen yet."""
    return await ctx.db.fetchall("SELECT * FROM ticket_msgs WHERE ticket_id=? AND sender='admin' AND id>? ORDER BY id",
                                 (row["id"], row["user_seen"] or 0))


async def unread_total(ctx: AppContext, user_id: int) -> int:
    """Conversations of a user with answers they have not seen (the badge of "📨 my messages")."""
    return await ctx.db.scalar("SELECT COUNT(*) FROM tickets t WHERE t.user_id=? AND EXISTS (SELECT 1 FROM ticket_msgs m "
                               "WHERE m.ticket_id=t.id AND m.sender='admin' AND m.id>t.user_seen)", (user_id,), 0)


async def _still_notif(ctx: AppContext, chat_id: int, message_id: int | None) -> bool:
    """Is this message still a notification? (A button pressed on it may have turned it into another screen.)"""
    if not message_id:
        return False
    r = await ctx.cleaner.kind_of(chat_id, message_id)
    return r is not None and r["kind"] == "notif"


async def drop_user_notif(bot: Bot, ctx: AppContext, row, keep: int | None = None) -> None:
    """Take a conversation's notification out of the user's chat (`keep`: it is being turned into the screen)."""
    if row["user_notif"] and row["user_notif"] != keep and await _still_notif(ctx, row["user_id"], row["user_notif"]):
        await ctx.cleaner.remove(bot, row["user_id"], [row["user_notif"]])
    if row["user_notif"]:
        await ctx.db.execute("UPDATE tickets SET user_notif=NULL WHERE id=?", (row["id"],))


async def _user_notice(bot: Bot, ctx: AppContext, row, text: str, markup: InlineKeyboardMarkup,
                       silent: bool = False) -> bool:
    """Put THE notification of a conversation in the user's chat: a new message (so Telegram notifies), the previous
    one removed."""
    sent = await send(bot, row["user_id"], text, markup, kind="notif", ticket_id=row["id"],
                      **({"disable_notification": True} if silent else {}))
    if sent is None:
        return False
    if await _still_notif(ctx, row["user_id"], row["user_notif"]):
        await ctx.cleaner.remove(bot, row["user_id"], [row["user_notif"]])
    await ctx.db.execute("UPDATE tickets SET user_notif=? WHERE id=?", (sent.message_id, row["id"]))
    return True


async def notify_user(bot: Bot, ctx: AppContext, tid: int, *, title: str | None = None, silent: bool = False) -> bool:
    """Tell the user about the answers they have not seen: one notification (a title, the newest answer's preview and
    how many more), or their open screen updated in place. False if the user can't be reached."""
    row = await get(ctx, tid)
    if not row:
        return False
    if USER_LIVE is not None and not silent and await USER_LIVE(bot, ctx, tid, row["user_id"]):
        return True
    new = await unread(ctx, row)
    if not new:
        await drop_user_notif(bot, ctx, row)
        return True
    lines = [title or t(ctx, row["kind"], "reply", ticket_id=tid, category=category_html(ctx, row["category"])),
             f"<blockquote>{preview_html(new[-1])}</blockquote>"]
    if len(new) > 1:
        lines.append(ctx.texts.get("ticket_notify_more", count=len(new) - 1))
    return await _user_notice(bot, ctx, row, "\n".join(lines), user_markup(ctx, tid), silent)


async def _answer(bot: Bot, ctx: AppContext, tid: int, admin_id: int, *, msg: Message | None = None,
                  html: str | None = None, title: str | None = None, audit: str = "") -> bool:
    """Store an admin's answer and tell the user. False (and nothing stored) if the user can't be reached."""
    row = await get(ctx, tid)
    if not row:
        return False
    if msg is not None:
        mid = await add_msg(ctx, tid, "admin", msg.chat.id, msg.message_id, preview_of(msg), admin_id=admin_id,
                            body=body_of(msg), msg=msg, copies=[1])
    else:
        mid = await add_msg(ctx, tid, "admin", admin_id, 0, plain(html).replace("\n", " ")[:200], admin_id=admin_id,
                      body=cut_html(html, STORE_HTML), html=html, copies=[1])
    # (copies = "can be taken back": an answer the admin wrote, not a stage notice or a payment request)
    if not await notify_user(bot, ctx, tid, title=title):
        # exactly this answer is taken out (a user message that arrived meanwhile stays), and the status follows
        # the messages that remain
        await ctx.db.execute("DELETE FROM ticket_msgs WHERE id=?", (mid,))
        await ctx.db.execute("UPDATE tickets SET status=? WHERE id=? AND status<>'closed'",
                             (await status_from_messages(ctx, tid), tid))
        return False
    await retire_cards(bot, ctx, tid)                                 # answered: the cards leave the admins' chats
    await ctx.audit(admin_id, "ticket_reply", f"#{tid}" + audit)
    return True


async def admin_reply(bot: Bot, ctx: AppContext, tid: int, msg: Message, header: str | None = None) -> bool:
    """An admin's answer (any type). False if the user can't be reached."""
    return await _answer(bot, ctx, tid, msg.from_user.id, msg=msg, title=header)


async def admin_text(bot: Bot, ctx: AppContext, tid: int, html: str, admin_id: int) -> bool:
    """A ready-made HTML text (a ⚡️ ready answer) as an admin's answer. False if the user can't be reached."""
    return await _answer(bot, ctx, tid, admin_id, html=html, audit=" (ready answer)")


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


# ---- ready reasons for closing -------------------------------------------------------------------------------
async def close_reasons(ctx: AppContext):
    return await ctx.db.fetchall("SELECT * FROM close_reasons ORDER BY sort, id")


async def close_with_reason(bot: Bot, ctx: AppContext, tid: int, rid: int, by: int) -> bool | None:
    """Close with a ready reason ({name} / {ticket_id} filled in). None: the reason no longer exists."""
    c = await ctx.db.fetchone("SELECT * FROM close_reasons WHERE id=?", (rid,))
    row = await get(ctx, tid)
    if not c or not row:
        return None
    u = await ctx.db.fetchone("SELECT first_name FROM users WHERE id=?", (row["user_id"],))
    body = fill(c["body"], name=(u["first_name"] if u and u["first_name"] else ""), ticket_id=tid)
    if c["kind"] == "rejected":
        return await close(bot, ctx, tid, by, reason=body, reject=True)
    return await close(bot, ctx, tid, by, note=body)


async def admin_message(bot: Bot, ctx: AppContext, user_id: int, category: str, msg: Message) -> int | None:
    """An admin writes to a user first (users panel): it becomes a personal-message conversation the user can answer."""
    tid = await create(ctx, user_id, "pm", category, ADMIN_SUBJECT, status="answered")
    header = ctx.texts.get("admin_message") + f" — #{tid}"
    if await admin_reply(bot, ctx, tid, msg, header=header):
        return tid
    await ctx.db.execute("DELETE FROM tickets WHERE id=?", (tid,))
    return None


CLOSE_KINDS = {"solved": "✅ حل شد", "duplicate": "🔁 تکراری", "rejected": "🚫 رد شد", "auto": "⏳ بسته شدن خودکار",
               "user": "🔒 بسته شده توسط کاربر"}


async def close(bot: Bot, ctx: AppContext, tid: int, by: int | None, *, reason: str | None = None,
                reject: bool = False, by_user: bool = False, dup_of: int | None = None, auto: bool = False,
                note: str | None = None) -> bool:
    """Close a conversation: solved (default, with an optional `note` for the user), rejected with a reason, a duplicate
    of another one, automatically (`auto`: the user did not answer) or by the user. The user is always told how."""
    if dup_of:
        kind, reason = "duplicate", f"تکراری از #{dup_of}"
    elif auto:
        kind, reason = "auto", "بسته شدن خودکار (پاسخی از کاربر نیامد)"
    elif by_user:
        kind, reason = "user", None
    elif reject:
        kind = "rejected"
    else:
        kind, reason = "solved", note or None
    n = await ctx.db.rowcount("UPDATE tickets SET status='closed', updated_at=?, closed_by=?, close_note=?, dup_of=?, "
                              "close_kind=? WHERE id=? AND status<>'closed'",
                              (int(time.time()), by, reason, dup_of, kind, tid))
    if not n:
        return False
    row = await get(ctx, tid)
    await retire_cards(bot, ctx, tid)
    action = {"duplicate": "ticket_duplicate", "auto": "ticket_autoclose", "rejected": "ticket_reject"}.get(kind, "ticket_close")
    await ctx.audit(by, action, f"#{tid}" + (f" -> #{dup_of}" if dup_of else "") + (" (user)" if by_user else ""))
    if by_user:
        await drop_user_notif(bot, ctx, row)
        for admin_id in await ctx.admin_ids("support"):
            await send(bot, admin_id, f"🔒 کاربر {KIND_NAME[row['kind']]} #{tid} ({CAT_NAME[row['category']]}) را بست.",
                       kb([ab("👁 نمایش", f"tka:v:{tid}:c")]), kind="notice", ttl=6 * 3600)
        return True
    if USER_LIVE is not None and await USER_LIVE(bot, ctx, tid, row["user_id"]):
        return True                                                    # watching: the screen shows it was closed
    if kind == "duplicate":
        text = t(ctx, row["kind"], "duplicate", ticket_id=tid, dup_id=dup_of)
    elif kind == "auto":
        text = ctx.texts.get("ticket_autoclosed", ticket_id=tid)
    elif kind == "rejected":
        text = t(ctx, row["kind"], "rejected", ticket_id=tid, reason=Html(as_html(reason) or "—"))
    else:
        text = t(ctx, row["kind"], "closed", ticket_id=tid)
        if note:
            text += "\n\n" + ctx.texts.get("ticket_close_note", note=Html(as_html(note)))
    await _user_notice(bot, ctx, row, text, after_close_markup(ctx, row["kind"], tid))
    return True


def close_label(row) -> str:
    """How a closed conversation was closed, with its reason (HTML)."""
    label = CLOSE_KINDS.get(row["close_kind"] or "solved", "⚪️ بسته")
    note = as_html(row["close_note"]) if row["close_note"] and row["close_kind"] in ("solved", "rejected") else ""
    if row["close_kind"] == "duplicate" and row["dup_of"]:
        label += f" از #{row['dup_of']}"
    return label + (f": {note}" if note else "")


async def reopen(ctx: AppContext, tid: int) -> bool:
    return bool(await ctx.db.rowcount("UPDATE tickets SET status='open', updated_at=?, closed_by=NULL, close_note=NULL, "
                                      "close_kind=NULL, dup_of=NULL, reminded_at=NULL WHERE id=? AND status='closed'",
                                      (int(time.time()), tid)))


# ---- the conversation screen: a chat-like transcript, its files on numbered buttons --------------------------------
PAGE_CHARS = 2900                 # transcript characters on one screen (header + footer fit in Telegram's 4096)
LONG_TEXT = 1200                  # a longer message is cut (its full text is in the stored file/message)
FOLD_TEXT = 500                   # a longer group of messages is shown folded (tap to expand)
GROUP_GAP = 600                   # messages of one sender closer than this (seconds) share one heading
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


def since(ts: int, now: int | None = None) -> str:
    """'5 دقیقه پیش' / 'همین الان'."""
    a = ago(ts, now)
    return a if a == "همین الان" else f"{a} پیش"


def stamp(ts: int, tz, now: int | None = None) -> str:
    """Time of a message: only the clock for today, the date too for older ones."""
    full = jdate.fmt(ts, tz)
    return full.split(" ")[1] if full.split(" ")[0] == jdate.fmt(now or time.time(), tz, with_time=False) else full


async def _names(ctx: AppContext, rows) -> dict[int, str]:
    ids = sorted({r["admin_id"] for r in rows if r["admin_id"]})
    if not ids:
        return {}
    known = {u["id"]: u["first_name"] for u in await ctx.db.fetchall(
        f"SELECT id, first_name FROM users WHERE id IN ({','.join('?' * len(ids))})", ids)}
    return {aid: esc(known[aid]) if known.get(aid) else "مدیریت" for aid in ids}


def pay_line(p) -> str:
    """A payment request inside its conversation: number, amount, live status, and the admin's note."""
    line = f"💳 <b>درخواست پرداخت #{p['id']}</b> · {fmt_usd(p['amount'])} · {payreq.STATUS_FA[p['status']]}"
    return line + (f"\n{as_html(p['note'])}" if p["note"] else "")


def _line(r, file_no: int | None, pays: dict | None = None) -> str:
    """One message inside its group: its file (with its number), then its text."""
    if pays and r["req_id"] in pays:
        return pay_line(pays[r["req_id"]])
    parts = []
    if r["ctype"] in LABELS:
        parts.append(f"{LABELS[r['ctype']]} {num(file_no)}" if file_no else
                     f"{LABELS[r['ctype']]} <i>(فایل در دسترس نیست)</i>")
    text = strip_blockquote(as_html(r["html"])) if r["html"] else ("" if r["ctype"] else esc(r["preview"]))
    if len(plain(text)) > LONG_TEXT:          # (premium emoji tags make the HTML much longer than what is seen)
        text = esc(plain(text)[:LONG_TEXT]) + "…"
    if text:
        parts.append(text)
    return "\n".join(parts) or "—"


async def conversation(ctx: AppContext, tid: int, *, admin_view: bool, page: int = 0, user_name: str = "کاربر",
                       seen: int | None = None) -> tuple[str, list[tuple[int, int, str]], int, int]:
    """One page of the conversation, as (text, [(file number, message row id, label)], page, page count).
    Page 0 is the newest; a page is in chat order (oldest at the top). Messages of one sender that follow each other
    share one heading and one quote. Internal notes only for admins; `seen`: answers after it are marked 🆕."""
    rows = await ctx.db.fetchall("SELECT * FROM ticket_msgs WHERE ticket_id=? ORDER BY id", (tid,))
    if not admin_view:
        rows = [r for r in rows if r["sender"] != "note"]
    if not rows:
        return "<i>پیامی ثبت نشده.</i>", [], 0, 1
    names = await _names(ctx, rows)
    now = int(time.time())
    pays = {p["id"]: p for p in await ctx.db.fetchall("SELECT * FROM pay_requests WHERE ticket_id=?", (tid,))}
    items = []                                   # (row, its line, its file or None)
    n_files = 0
    for r in rows:
        file_no = None
        if r["ctype"] in LABELS and (r["file_id"] or r["message_id"]):
            n_files += 1
            file_no = n_files
        items.append((r, _line(r, file_no, pays),
                      (file_no, r["id"], LABELS[r["ctype"]].split(" ")[0]) if file_no else None))
    pages: list[list] = []                       # newest page first
    cur: list = []
    size = 0
    for it in reversed(items):
        cost = len(it[1]) + 80                   # (+ room for a heading)
        if cur and size + cost > PAGE_CHARS:
            pages.append(cur)
            cur, size = [], 0
        cur.insert(0, it)
        size += cost
    pages.append(cur)
    page = max(0, min(page, len(pages) - 1))

    def who(r) -> str:
        if r["sender"] == "user":
            return f"👤 <b>{user_name if admin_view else 'شما'}</b>"
        if r["sender"] == "note":
            return f"📝 <b>یادداشت {names.get(r['admin_id'], 'مدیریت')}</b> <i>(فقط مدیران)</i>"
        return f"🛡 <b>{names.get(r['admin_id'], 'مدیریت') if admin_view else 'پشتیبانی'}</b>"

    groups: list[list] = []
    for it in pages[page]:
        r = it[0]
        prev = groups[-1][-1][0] if groups else None
        if prev is not None and prev["sender"] == r["sender"] and prev["admin_id"] == r["admin_id"] \
                and r["created_at"] - prev["created_at"] < GROUP_GAP:
            groups[-1].append(it)
        else:
            groups.append([it])
    blocks = []
    for g in groups:
        first = g[0][0]
        new = seen is not None and first["sender"] == "admin" and any(it[0]["id"] > seen for it in g)
        head = f"{who(first)} · <i>{stamp(first['created_at'], ctx.tz, now)}</i>" + (" 🆕" if new else "")
        body = "\n".join(it[1] for it in g)
        tag = "blockquote expandable" if len(plain(body)) > FOLD_TEXT or body.count("\n") > 8 else "blockquote"
        blocks.append(f"{head}\n<{tag}>{body}</blockquote>")
    return "\n\n".join(blocks), [it[2] for it in pages[page] if it[2]], page, len(pages)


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
    # a caption may show 1024 characters: the message's own text is shortened as text (cutting its HTML could leave a
    # tag open, and Telegram would refuse the whole file)
    caption = f"{who} · {jdate.fmt(r['created_at'], ctx.tz)}" + (f"\n{fit_plain(r['html'], 900)}" if r["html"] else "")
    sender_of = {"photo": bot.send_photo, "video": bot.send_video, "document": bot.send_document,
                 "animation": bot.send_animation, "audio": bot.send_audio, "voice": bot.send_voice,
                 "sticker": bot.send_sticker, "video_note": bot.send_video_note}
    reply = ReplyParameters(message_id=under, allow_sending_without_reply=True) if under else None
    try:
        if r["file_id"]:
            kw = {} if r["ctype"] in ("sticker", "video_note") else {"caption": caption}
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
    if r and r["sender"] == "admin" and r["admin_id"] == admin_id and r["copies"] \
            and time.time() - r["created_at"] < UNDO_SECONDS:
        return r
    return None


async def take_back(bot: Bot, ctx: AppContext, row_id: int, admin_id: int) -> bool:
    """Take an answer back: it leaves the conversation, the user's notification is redrawn (or removed) and the status
    follows the remaining messages."""
    r = await ctx.db.fetchone("SELECT * FROM ticket_msgs WHERE id=?", (row_id,))
    last = await last_own_answer(ctx, r["ticket_id"], admin_id) if r else None
    if last is None or last["id"] != row_id:
        return False
    tid = r["ticket_id"]
    await ctx.db.execute("DELETE FROM ticket_msgs WHERE id=?", (row_id,))
    await ctx.db.execute("UPDATE tickets SET status=? WHERE id=? AND status<>'closed'",
                         (await status_from_messages(ctx, tid), tid))
    row = await get(ctx, tid)
    if not await unread(ctx, row):
        await drop_user_notif(bot, ctx, row)
    elif row["user_notif"]:
        await notify_user(bot, ctx, tid, silent=True)
    if USER_LIVE is not None:
        await USER_LIVE(bot, ctx, tid, row["user_id"])
    await ctx.audit(admin_id, "ticket_unsend", f"#{tid}")
    return True


# ---- cards that wait long: re-sent before Telegram's 48-hour limit, so they can always be deleted ------------------
CARD_REFRESH = 40 * 3600


async def refresh_cards(bot: Bot, ctx: AppContext, now: int | None = None) -> None:
    """Cards and notifications still waiting are re-sent silently before they become too old to delete."""
    now = now or int(time.time())
    rows = await ctx.db.fetchall("SELECT DISTINCT chat_id, ticket_id, kind FROM tracked WHERE kind IN ('card','notif') "
                                 "AND ticket_id IS NOT NULL AND chat_id>0 AND created_at>0 AND created_at<? LIMIT 50",
                                 (now - CARD_REFRESH,))
    for r in rows:
        chat_id, tid = r["chat_id"], r["ticket_id"]
        old = [x["message_id"] for x in await ctx.db.fetchall(
            "SELECT message_id FROM tracked WHERE kind=? AND chat_id=? AND ticket_id=?", (r["kind"], chat_id, tid))]
        row = await get(ctx, tid)
        done = False
        if r["kind"] == "card" and row and row["status"] == "open" and await ctx.db.scalar(
                "SELECT 1 FROM ticket_notifs WHERE ticket_id=? AND admin_id=?", (tid, chat_id)):
            done = await _replace_card(bot, ctx, row, chat_id, silent=True)
        elif r["kind"] == "notif" and row and row["status"] != "closed" and await unread(ctx, row):
            done = await notify_user(bot, ctx, tid, silent=True)
        else:                                    # nothing waits any more: the old message just goes
            await ctx.cleaner.remove(bot, chat_id, old)
            if r["kind"] == "notif" and row and row["user_notif"] in old:
                await ctx.db.execute("UPDATE tickets SET user_notif=NULL WHERE id=?", (tid,))
            done = True
        if not done:                             # try again later, not on every tick
            await ctx.db.execute("UPDATE tracked SET created_at=? WHERE kind=? AND chat_id=? AND ticket_id=?",
                                 (now, r["kind"], chat_id, tid))


# ---- bug stages ---------------------------------------------------------------------------------------------------
STAGES = {"confirmed": "✔️ تایید شد", "fixing": "🛠 در حال رفع", "fixed": "✅ رفع شد"}


async def duplicates(ctx: AppContext, tid: int):
    return await ctx.db.fetchall("SELECT * FROM tickets WHERE dup_of=? ORDER BY id", (tid,))


async def _notice(bot: Bot, ctx: AppContext, row, html: str, admin_id: int | None) -> bool:
    """Tell a conversation's user something (a stage, a fix): kept in the conversation as an answer and brought to
    the user by the conversation's notification."""
    await add_msg(ctx, row["id"], "admin", admin_id or 0, 0, plain(html)[:200], admin_id=admin_id, html=html)
    return await notify_user(bot, ctx, row["id"])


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
        "AND NOT (kind='bug' AND COALESCE(stage, '') IN ('confirmed','fixing')) "
        # (the ones reminded less than a day ago wait: they must not take the place of the others in the 100)
        "AND (reminded_at IS NULL OR reminded_at<=?) ORDER BY id LIMIT 100",
        (now - days * 86400, now - REMIND_GRACE))
    for row in rows:
        if row["reminded_at"] is None:
            ok = await _user_notice(bot, ctx, row, ctx.texts.get("ticket_remind", ticket_id=row["id"]),
                                    user_markup(ctx, row["id"]))
            await ctx.db.execute("UPDATE tickets SET reminded_at=? WHERE id=?", (now, row["id"]))
            if not ok:
                log.info("ticket #%s: reminder not delivered", row["id"])
        elif now - row["reminded_at"] >= REMIND_GRACE:
            await close(bot, ctx, row["id"], None, auto=True)
