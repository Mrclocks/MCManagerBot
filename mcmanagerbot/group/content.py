"""Notes (#name), automatic replies (filters) and the blocklist."""
from __future__ import annotations

import re

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, ReplyParameters

from ..context import AppContext
from ..core.htmlutil import esc
from .common import MODE_FA, PREFIX, command_html, fill, groups, log, reply, require

router = Router(name="group-content")

MEDIA = ("photo", "video", "animation", "document", "audio", "voice", "video_note", "sticker")


def stored_from(msg: Message, html_text: str) -> tuple[str, str | None, str | None]:
    """(html, content type, file id) to save: the replied-to message's media/text, or the typed text."""
    r = msg.reply_to_message
    if r is not None:
        for ctype in MEDIA:
            obj = getattr(r, ctype, None)
            if obj:
                fid = obj[-1].file_id if ctype == "photo" else obj.file_id
                caption = r.html_text if r.caption else ""
                return html_text or caption, ctype, fid
        if not html_text and r.text:
            return r.html_text, None, None
    return html_text, None, None


async def send_stored(bot: Bot, msg: Message, html_text: str, ctype: str | None, file_id: str | None) -> None:
    text = fill(html_text, msg.from_user, msg.chat.title or "") if (html_text and msg.from_user) else html_text
    reply_to = msg.reply_to_message.message_id if msg.reply_to_message and not msg.reply_to_message.forum_topic_created \
        else msg.message_id
    kw: dict = {"reply_parameters": ReplyParameters(message_id=reply_to, allow_sending_without_reply=True)}
    if msg.message_thread_id and msg.is_topic_message:
        kw["message_thread_id"] = msg.message_thread_id
    try:
        if ctype is None:
            await bot.send_message(msg.chat.id, text or "…", **kw)
        elif ctype in ("sticker", "video_note"):
            await getattr(bot, f"send_{ctype}")(msg.chat.id, file_id, **kw)
        else:
            await getattr(bot, f"send_{ctype}")(msg.chat.id, file_id, caption=text or None, **kw)
    except TelegramAPIError as e:
        log.warning("cannot send stored item in %s: %s", msg.chat.id, e)


# ---- notes ------------------------------------------------------------------------------------------------
_NAME = re.compile(r"^[\w\-]{1,40}$")


@router.message(Command("save", prefix=PREFIX))
async def cmd_save(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    parts = (command.args or "").split(maxsplit=1)
    name = parts[0].lower().lstrip("#") if parts else ""
    if not _NAME.match(name):
        await reply(msg, "⚠️ مثال: <code>/save قوانین متن یادداشت</code> یا ریپلای روی یک پیام: <code>/save لینک</code>\n"
                         "نام فقط حروف، عدد، - و _ (بدون فاصله).")
        return
    body = re.sub(r"^\S+\s*", "", command_html(msg), count=1)
    html_text, ctype, fid = stored_from(msg, body)
    if not html_text and not fid:
        await reply(msg, "⚠️ متن یادداشت را بعد از نامش بنویسید یا روی یک پیام ریپلای کنید.")
        return
    await ctx.db.execute("INSERT OR REPLACE INTO group_notes(chat_id, name, html, ctype, file_id) VALUES(?,?,?,?,?)",
                         (msg.chat.id, name, html_text, ctype, fid))
    await reply(msg, f"✅ یادداشت <code>#{esc(name)}</code> ذخیره شد. با <code>#{esc(name)}</code> یا "
                     f"<code>/get {esc(name)}</code> نمایش داده می‌شود.")


async def show_note(msg: Message, ctx: AppContext, name: str) -> bool:
    row = await ctx.db.fetchone("SELECT html, ctype, file_id FROM group_notes WHERE chat_id=? AND name=?",
                                (msg.chat.id, name.lower()))
    if row is None:
        return False
    await send_stored(msg.bot, msg, row["html"], row["ctype"], row["file_id"])
    return True


@router.message(Command("get", prefix=PREFIX))
async def cmd_get(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    name = (command.args or "").strip().lstrip("#").split(" ")[0]
    if not name or not await show_note(msg, ctx, name):
        await reply(msg, "⚠️ چنین یادداشتی نیست. فهرست: /notes")


@router.message(Command("notes", "saved", prefix=PREFIX))
async def cmd_notes(msg: Message, ctx: AppContext) -> None:
    rows = await ctx.db.fetchall("SELECT name FROM group_notes WHERE chat_id=? ORDER BY name", (msg.chat.id,))
    if not rows:
        await reply(msg, "ℹ️ یادداشتی ذخیره نشده. مدیران با <code>/save نام متن</code> اضافه می‌کنند.")
        return
    await reply(msg, "📝 <b>یادداشت‌ها</b> (با #نام نمایش داده می‌شوند):\n"
                + "\n".join(f"• <code>#{esc(r['name'])}</code>" for r in rows))


@router.message(Command("clear", prefix=PREFIX))
async def cmd_clear(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    name = (command.args or "").strip().lstrip("#").lower()
    n = await ctx.db.rowcount("DELETE FROM group_notes WHERE chat_id=? AND name=?", (msg.chat.id, name))
    await reply(msg, f"✅ یادداشت <code>#{esc(name)}</code> حذف شد." if n else "⚠️ چنین یادداشتی نیست.")


# ---- filters (automatic replies) ---------------------------------------------------------------------------
def _keyword_and_rest(args: str) -> tuple[str, str]:
    args = args.strip()
    if args.startswith('"'):
        end = args.find('"', 1)
        if end > 1:
            return args[1:end].strip().lower(), args[end + 1:].strip()
    parts = args.split(maxsplit=1)
    return (parts[0].lower() if parts else ""), (parts[1] if len(parts) > 1 else "")


def matches(keyword: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(keyword)}(?!\w)", text, re.I) is not None


@router.message(Command("filter", prefix=PREFIX))
async def cmd_filter(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    keyword, _ = _keyword_and_rest(command.args or "")
    if not keyword or len(keyword) > 100:
        await reply(msg, "⚠️ مثال: <code>/filter سلام سلام، خوش آمدی!</code>\n"
                         "برای کلمه‌ی چندبخشی از گیومه استفاده کنید: <code>/filter \"ساعت کاری\" ۹ تا ۵</code>\n"
                         "یا روی یک پیام (عکس، استیکر...) ریپلای کنید: <code>/filter کلمه</code>")
        return
    body_html = command_html(msg)
    # drop the keyword from the formatted text
    if body_html.startswith('"'):
        end = body_html.find('"', 1)
        body_html = body_html[end + 1:].strip() if end > 0 else ""
    else:
        body_html = re.sub(r"^\S+\s*", "", body_html, count=1)
    html_text, ctype, fid = stored_from(msg, body_html)
    if not html_text and not fid:
        await reply(msg, "⚠️ پاسخ فیلتر را بعد از کلمه بنویسید یا روی یک پیام ریپلای کنید.")
        return
    await ctx.db.execute("INSERT OR REPLACE INTO group_filters(chat_id, keyword, html, ctype, file_id) VALUES(?,?,?,?,?)",
                         (msg.chat.id, keyword, html_text, ctype, fid))
    await reply(msg, f"✅ فیلتر «{esc(keyword)}» ذخیره شد. هر پیامی که این کلمه را داشته باشد این پاسخ را می‌گیرد.")


@router.message(Command("stop", "unfilter", prefix=PREFIX))
async def cmd_stop(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_change_info"):
        return
    keyword, _ = _keyword_and_rest(command.args or "")
    n = await ctx.db.rowcount("DELETE FROM group_filters WHERE chat_id=? AND keyword=?", (msg.chat.id, keyword))
    await reply(msg, f"✅ فیلتر «{esc(keyword)}» حذف شد." if n else "⚠️ چنین فیلتری نیست. فهرست: /filters")


@router.message(Command("stopall", prefix=PREFIX))
async def cmd_stopall(msg: Message, ctx: AppContext) -> None:
    if not await require(msg, "can_change_info"):
        return
    n = await ctx.db.rowcount("DELETE FROM group_filters WHERE chat_id=?", (msg.chat.id,))
    await reply(msg, f"✅ همه‌ی فیلترها حذف شد ({n}).")


@router.message(Command("filters", prefix=PREFIX))
async def cmd_filters(msg: Message, ctx: AppContext) -> None:
    rows = await ctx.db.fetchall("SELECT keyword FROM group_filters WHERE chat_id=? ORDER BY keyword", (msg.chat.id,))
    if not rows:
        await reply(msg, "ℹ️ فیلتری تعریف نشده. مدیران با <code>/filter کلمه پاسخ</code> اضافه می‌کنند.")
        return
    await reply(msg, "🔁 <b>فیلترها</b>:\n" + "\n".join(f"• <code>{esc(r['keyword'])}</code>" for r in rows))


async def run_filters(msg: Message, ctx: AppContext, text: str) -> bool:
    rows = await ctx.db.fetchall("SELECT keyword, html, ctype, file_id FROM group_filters WHERE chat_id=?", (msg.chat.id,))
    for r in sorted(rows, key=lambda r: -len(r["keyword"])):          # the longest keyword wins
        if matches(r["keyword"], text):
            await send_stored(msg.bot, msg, r["html"], r["ctype"], r["file_id"])
            return True
    return False


# ---- blocklist ----------------------------------------------------------------------------------------------
@router.message(Command("addblocklist", "addblacklist", "blocklist_add", prefix=PREFIX))
async def cmd_addbl(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_delete_messages"):
        return
    words = [w.strip().lower() for w in re.split(r"[\n,،]+", command.args or "") if w.strip()]
    if not words:
        await reply(msg, "⚠️ مثال: <code>/addblocklist کلمه۱، کلمه۲</code> (با ویرگول یا خط جدید جدا کنید)")
        return
    for w in words[:100]:
        await ctx.db.execute("INSERT OR IGNORE INTO group_blocklist(chat_id, word) VALUES(?,?)", (msg.chat.id, w[:100]))
    await reply(msg, f"✅ {len(words[:100])} کلمه به فهرست ممنوع اضافه شد.")


@router.message(Command("rmblocklist", "unblocklist", "rmblacklist", prefix=PREFIX))
async def cmd_rmbl(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_delete_messages"):
        return
    words = [w.strip().lower() for w in re.split(r"[\n,،]+", command.args or "") if w.strip()]
    n = 0
    for w in words:
        n += await ctx.db.rowcount("DELETE FROM group_blocklist WHERE chat_id=? AND word=?", (msg.chat.id, w))
    await reply(msg, f"✅ {n} کلمه از فهرست ممنوع حذف شد." if n else "⚠️ این کلمه‌ها در فهرست نبودند.")


@router.message(Command("blocklist", "blacklist", prefix=PREFIX))
async def cmd_bl(msg: Message, ctx: AppContext) -> None:
    rows = await ctx.db.fetchall("SELECT word FROM group_blocklist WHERE chat_id=? ORDER BY word", (msg.chat.id,))
    mode = await groups(ctx).get(msg.chat.id, "blocklist_mode")
    if not rows:
        await reply(msg, "ℹ️ فهرست کلمات ممنوع خالی است. <code>/addblocklist کلمه</code>")
        return
    await reply(msg, f"🚫 <b>کلمات ممنوع</b> (برخورد: {MODE_FA[mode]}):\n"
                + "\n".join(f"• <code>{esc(r['word'])}</code>" for r in rows))


@router.message(Command("blocklistmode", "blacklistmode", prefix=PREFIX))
async def cmd_blmode(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await require(msg, "can_restrict_members"):
        return
    mode = (command.args or "").strip().lower()
    if mode not in ("delete", "warn", "mute", "ban", "kick"):
        cur = await groups(ctx).get(msg.chat.id, "blocklist_mode")
        await reply(msg, f"برخورد فعلی با کلمات ممنوع: <b>{MODE_FA[cur]}</b>\n"
                         "تغییر: <code>/blocklistmode delete|warn|mute|kick|ban</code> (پیام در همه‌ی حالت‌ها حذف می‌شود)")
        return
    await groups(ctx).set(msg.chat.id, blocklist_mode=mode)
    await reply(msg, f"✅ برخورد با کلمات ممنوع: <b>{MODE_FA[mode]}</b>")


async def blocked_word(ctx: AppContext, chat_id: int, text: str) -> str | None:
    rows = await ctx.db.fetchall("SELECT word FROM group_blocklist WHERE chat_id=?", (chat_id,))
    for r in rows:
        if matches(r["word"], text):
            return r["word"]
    return None
