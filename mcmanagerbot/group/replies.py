"""⚡️ Quick replies: a member writes a trigger (#باگ, a word...) and the bot answers with a custom message and buttons,
as a simple or a rich message. A reply belongs to one group or to every group (chat_id NULL); a group's own reply wins
over a shared one with the same trigger. /save (notes) and /filter (automatic replies) create quick replies too."""
from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from ..core.htmlutil import esc, plain
from ..services.cleaner import Recent
from .common import (PREFIX, command_html, contains_word, delete, fill, groups, normalize, notice, reply, reply_list,
                     require,
                     sender_is_admin)
from .render import DEFAULT_ALIGN, Btn, Content, deliver

if TYPE_CHECKING:
    from ..context import AppContext

router = Router(name="group-replies")

MEDIA = ("photo", "video", "animation", "document", "audio", "voice", "video_note", "sticker")
MATCH_FA = {"start": "اول پیام", "exact": "کل پیام", "contains": "هر جای پیام"}
VARS = {"first": "نام کوچک فرستنده", "fullname": "نام کامل", "username": "یوزرنیم (یا لینک نام)",
        "mention": "نام با لینک", "id": "آیدی عددی", "chatname": "نام گروه"}
_last: dict[tuple[int, int, int], float] = Recent(20000)


def triggers_of(row) -> list[str]:
    return [t for t in (row["triggers"] or "").split("\n") if t]


def clean_triggers(text: str) -> list[str]:
    """Typed triggers (one per line or separated by commas) -> normalized, without duplicates."""
    out = []
    for t in re.split(r"[\n,،]+", text or ""):
        t = normalize(t)[:60]
        if t and t not in out:
            out.append(t)
    return out[:10]


def buttons_of(row) -> list[Btn]:
    try:
        return [Btn.of(d) for d in json.loads(row["buttons"] or "[]")]
    except (ValueError, TypeError):
        return []


def matches(row, text: str) -> bool:
    for t in triggers_of(row):
        if row["match"] == "exact" and text == t:
            return True
        if row["match"] == "start" and (text == t or (text.startswith(t) and not re.match(r"\w", text[len(t)]))):
            return True
        if row["match"] == "contains" and contains_word(t, text):
            return True
    return False


async def for_chat(ctx: "AppContext", chat_id: int) -> list:
    """The replies that work in this group: its own first, then the shared ones it has not switched off."""
    return await groups(ctx).replies(chat_id)


def content_of(row, user=None, chat_title: str = "") -> Content:
    body = row["html"] or ""
    if user is not None:
        body = fill(body, user, chat_title)
    return Content(html=body, buttons=buttons_of(row), rich=bool(row["rich"]), title=row["title"] or "",
                   footer=row["footer"] or "", align=row["align"] or DEFAULT_ALIGN, ctype=row["ctype"],
                   file_id=row["file_id"], popup_prefix=f"gq:p:{row['id']}")


async def note_result(ctx: "AppContext", row, error: str) -> None:
    """Keep the latest send error of a reply for the panel (cleared by the next success)."""
    if (row["last_error"] or "") != error:
        await ctx.db.execute("UPDATE group_replies SET last_error=? WHERE id=?", (error, row["id"]))
        groups(ctx).changed(row["chat_id"])


async def answer(msg: Message, ctx: "AppContext", row) -> None:
    """Send a quick reply for this trigger message, following the reply's own settings."""
    chat_id = msg.chat.id
    if row["who"] == "admins" and not await sender_is_admin(msg):
        return
    only = msg.from_user.id if (row["only_sender"] and msg.from_user and msg.sender_chat is None) else None
    # a reply everyone sees pauses for the whole group; one only the sender sees pauses for that person only
    key = (chat_id, row["id"], only or 0)
    now = time.monotonic()
    if row["cooldown"] and now - _last.get(key, -1e9) < row["cooldown"]:
        return
    r = msg.reply_to_message
    replied = r is not None and not r.forum_topic_created
    reply_to = None
    if row["to_reply"] and replied:
        reply_to = r.message_id
    elif not row["del_trigger"]:
        reply_to = msg.message_id
    who = msg.from_user if msg.sender_chat is None else None
    errors: list[str] = []
    warnings: list[str] = []
    sent = await deliver(msg.bot, ctx, chat_id, content_of(row, who, msg.chat.title or ""), reply_to=reply_to,
                         thread_id=msg.message_thread_id if msg.is_topic_message else None, only_user=only,
                         errors=errors, warnings=warnings)
    await note_result(ctx, row, (errors or warnings or [""])[0])
    if sent is None:
        return
    _last[key] = now                                   # only a reply that was really sent starts the pause
    if row["del_trigger"]:
        await delete(msg.bot, chat_id, msg.message_id)
    if sent is not None and row["autodel"] and not only:
        await ctx.cleaner.track(chat_id, sent.message_id, "notice", row["autodel"])


async def run(msg: Message, ctx: "AppContext", text: str) -> bool:
    norm = normalize(text)
    if not norm:
        return False
    for row in await for_chat(ctx, msg.chat.id):
        if matches(row, norm):
            await answer(msg, ctx, row)
            return True
    return False


@router.callback_query(F.data.regexp(r"^gq:p:\d+:\d+$"))
async def cb_popup(cb: CallbackQuery, ctx: "AppContext") -> None:
    _, _, rid, idx = cb.data.split(":")
    chat_id = cb.message.chat.id if cb.message else 0
    row = await ctx.db.fetchone("SELECT buttons FROM group_replies WHERE id=? AND (chat_id=? OR chat_id IS NULL)",
                                (int(rid), chat_id))                 # never another group's text
    btns = buttons_of(row) if row else []
    i = int(idx)
    text = btns[i].value if i < len(btns) and btns[i].kind == "popup" else ""
    await cb.answer((plain(text) or "—")[:200], show_alert=True)


# ---- commands (a group's own replies) -------------------------------------------------------------------------------
def stored_from(msg: Message, html_text: str) -> tuple[str, str | None, str | None]:
    """(html, content type, file id): the replied-to message's media / text, or the typed text."""
    r = msg.reply_to_message
    if r is not None and not r.forum_topic_created:
        for ctype in MEDIA:
            obj = getattr(r, ctype, None)
            if obj:
                fid = obj[-1].file_id if ctype == "photo" else obj.file_id
                return html_text or (r.html_text if r.caption else ""), ctype, fid
        if not html_text and r.text:
            return r.html_text, None, None
    return html_text, None, None


async def save(ctx: "AppContext", chat_id: int, trigger: str, match: str, html_text: str, ctype, file_id) -> None:
    """Create or replace the group's own reply for exactly this trigger."""
    row = await ctx.db.fetchone("SELECT id FROM group_replies WHERE chat_id=? AND triggers=?", (chat_id, trigger))
    if row:
        await ctx.db.execute("UPDATE group_replies SET html=?, ctype=?, file_id=?, match=? WHERE id=?",
                             (html_text, ctype, file_id, match, row["id"]))
    else:
        top = await ctx.db.scalar("SELECT MAX(sort) FROM group_replies WHERE chat_id=?", (chat_id,), 0)
        await ctx.db.execute("INSERT INTO group_replies(chat_id, triggers, match, html, ctype, file_id, sort, align) "
                             "VALUES(?,?,?,?,?,?,?,'center')", (chat_id, trigger, match, html_text, ctype, file_id, top + 10))
    groups(ctx).changed(chat_id)


_NAME = re.compile(r"^[\w\-]{1,40}$")


@router.message(Command("save", prefix=PREFIX))
async def cmd_save(msg: Message, ctx: "AppContext", command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    parts = (command.args or "").split(maxsplit=1)
    name = normalize(parts[0]).lstrip("#") if parts else ""
    if not _NAME.match(name):
        await notice(msg, "⚠️ مثال: <code>/save لینک متن پاسخ</code> یا ریپلای روی یک پیام: <code>/save لینک</code>\n"
                         "نام فقط حروف، عدد، - و _ (بدون فاصله). بعد با <code>#لینک</code> نمایش داده می‌شود.")
        return
    body = re.sub(r"^\S+\s*", "", command_html(msg), count=1)
    html_text, ctype, fid = stored_from(msg, body)
    if not html_text and not fid:
        await notice(msg, "⚠️ متن را بعد از نام بنویسید یا روی یک پیام ریپلای کنید.")
        return
    await save(ctx, msg.chat.id, f"#{name}", "start", html_text, ctype, fid)
    await reply(msg, f"✅ پاسخ سریع <code>#{esc(name)}</code> ذخیره شد. دکمه و بقیه‌ی تنظیماتش در پنل ربات است.")


@router.message(Command("filter", prefix=PREFIX))
async def cmd_filter(msg: Message, ctx: "AppContext", command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    args = (command.args or "").strip()
    if args.startswith('"') and args.find('"', 1) > 1:
        keyword = args[1:args.find('"', 1)]
    else:
        keyword = args.split(maxsplit=1)[0] if args else ""
    keyword = normalize(keyword)
    if not keyword or len(keyword) > 60:
        await notice(msg, "⚠️ مثال: <code>/filter سلام سلام، خوش آمدی!</code>\n"
                         "چندکلمه‌ای با گیومه: <code>/filter \"ساعت کاری\" ۹ تا ۵</code>\n"
                         "یا روی یک پیام (عکس، استیکر…) ریپلای کنید: <code>/filter کلمه</code>")
        return
    body = command_html(msg)
    if body.startswith('"') and body.find('"', 1) > 0:
        body = body[body.find('"', 1) + 1:].strip()
    else:
        body = re.sub(r"^\S+\s*", "", body, count=1)
    html_text, ctype, fid = stored_from(msg, body)
    if not html_text and not fid:
        await notice(msg, "⚠️ پاسخ را بعد از کلمه بنویسید یا روی یک پیام ریپلای کنید.")
        return
    await save(ctx, msg.chat.id, keyword, "contains", html_text, ctype, fid)
    await reply(msg, f"✅ هر پیامی که «{esc(keyword)}» داشته باشد این پاسخ را می‌گیرد.")


@router.message(Command("get", prefix=PREFIX))
async def cmd_get(msg: Message, ctx: "AppContext", command: CommandObject) -> None:
    name = normalize((command.args or "").split(" ")[0] if command.args else "").lstrip("#")
    for row in await for_chat(ctx, msg.chat.id):
        if f"#{name}" in triggers_of(row) or name in triggers_of(row):
            await answer(msg, ctx, row)
            return
    await notice(msg, "⚠️ چنین پاسخ سریعی نیست. فهرست: /notes")


@router.message(Command("notes", "saved", "filters", prefix=PREFIX))
async def cmd_notes(msg: Message, ctx: "AppContext") -> None:
    rows = await for_chat(ctx, msg.chat.id)
    if not rows:
        await reply(msg, "ℹ️ پاسخ سریعی تعریف نشده.")
        return
    await reply_list(msg, "⚡️ <b>پاسخ‌های سریع</b>",
                     [f"• {' / '.join(f'<code>{esc(t)}</code>' for t in triggers_of(r))}" for r in rows])


@router.message(Command("clear", "stop", "unfilter", prefix=PREFIX))
async def cmd_clear(msg: Message, ctx: "AppContext", command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    arg = (command.args or "").strip().strip('"')
    key = normalize(arg)
    names = {key, f"#{key.lstrip('#')}"} if command.command == "clear" else {key}
    n = 0
    for name in names:
        n += await ctx.db.rowcount("DELETE FROM group_replies WHERE chat_id=? AND triggers=?", (msg.chat.id, name))
    groups(ctx).changed(msg.chat.id)
    await reply(msg, f"✅ «{esc(arg)}» حذف شد." if n else
                "⚠️ چنین پاسخ سریعی در این گروه نیست (پاسخ‌های مشترک همه‌ی گروه‌ها فقط از پنل ربات حذف می‌شوند).")


@router.message(Command("stopall", "clearall", prefix=PREFIX))
async def cmd_stopall(msg: Message, ctx: "AppContext", command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    if (command.args or "").strip().lower() not in ("yes", "بله", "تایید"):      # nothing brings them back
        n = await ctx.db.scalar("SELECT COUNT(*) FROM group_replies WHERE chat_id=?", (msg.chat.id,), 0)
        await reply(msg, f"⚠️ همه‌ی پاسخ‌های سریع این گروه ({n}) برای همیشه حذف می‌شود. "
                         "اگر مطمئنید بنویسید: <code>/stopall yes</code>" if n else
                    "ℹ️ این گروه پاسخ سریع خودش را ندارد.")
        return
    n = await ctx.db.rowcount("DELETE FROM group_replies WHERE chat_id=?", (msg.chat.id,))
    groups(ctx).changed(msg.chat.id)
    await reply(msg, f"✅ همه‌ی پاسخ‌های سریع این گروه حذف شد ({n}).")
