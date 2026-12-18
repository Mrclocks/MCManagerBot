"""Group AI triggers: /ask (plain & reply), @bot mention, and reply to an AI answer."""
from __future__ import annotations

import logging
import re
import time

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from ..ai import budget
from ..ai.answer import AnswerResult, answer
from ..context import AppContext
from ..core.htmlutil import esc
from ..services.cleaner import Recent
from .common import PREFIX, groups, notice, sender_is_admin
from .render import Btn, Content, deliver

log = logging.getLogger("mcmanagerbot.group.ai")

router = Router(name="group-ai")

_COOLDOWNS: dict[tuple[int, int], float] = Recent(20000)
_THREADS: dict[tuple[int, int], list[tuple[str, str]]] = Recent(2000)
_BOT_USERNAMES: dict[int, str] = {}
KEEP_ANSWERS = 2000
MAX_THREAD_TURNS = 3

FOOTER_TEXT = "🤖 پاسخ خودکار از روی داکیومنت"
NOT_FOUND_TEXT = "🤔 جواب این سؤال را در داکیومنت پیدا نکردم."
BUDGET_TEXT = "⏸ سقف استفاده‌ی امروز تمام شده؛ لطفاً بعداً بپرسید."


def reset_memory() -> None:
    """Clear in-memory cooldowns, conversation threads, and cached bot usernames (used in tests)."""
    _COOLDOWNS.clear()
    _THREADS.clear()
    _BOT_USERNAMES.clear()


async def bot_username(bot: Bot) -> str:
    uid = bot.id
    if uid in _BOT_USERNAMES:
        return _BOT_USERNAMES[uid]
    try:
        me = await bot.me()
        uname = (me.username or "").strip()
    except TelegramAPIError:
        uname = ""
    if uname:
        _BOT_USERNAMES[uid] = uname
    return uname


_CODE_BLOCK_RE = re.compile(r"```[^\n`]*\n?(.*?)```", re.S)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__", re.S)
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", re.M)
_BULLET_RE = re.compile(r"^(\s*)[*-]\s+", re.M)


def md_to_html(text: str) -> str:
    """The model's light Markdown as Telegram HTML: code blocks, `code`, **bold**, headings and bullets."""
    blocks: list[str] = []

    def _stash(html_piece: str) -> str:
        blocks.append(html_piece)
        return f"\x00{len(blocks) - 1}\x00"

    s = _CODE_BLOCK_RE.sub(lambda m: _stash(f"<pre>{esc(m.group(1).rstrip())}</pre>"), text or "")
    s = _INLINE_CODE_RE.sub(lambda m: _stash(f"<code>{esc(m.group(1))}</code>"), s)
    s = esc(s)
    s = _HEADING_RE.sub(lambda m: f"<b>{m.group(1)}</b>", s)
    s = _BOLD_RE.sub(lambda m: f"<b>{m.group(1) or m.group(2)}</b>", s)
    s = _BULLET_RE.sub(lambda m: f"{m.group(1)}• ", s)
    return re.sub("\x00(\\d+)\x00", lambda m: blocks[int(m.group(1))], s)


async def build_answer_content(ctx: AppContext, uname: str, res: AnswerResult) -> Content:
    """Build the rich Content (with doc URL buttons or support button) for an AnswerResult."""
    support_btn = Btn("✉️ پشتیبانی", kind="url", value=f"https://t.me/{uname}?start=support") if uname else None

    if res.error == "budget":
        return Content(
            html=BUDGET_TEXT,
            rich=True,
            buttons=[support_btn] if support_btn else [],
            footer=FOOTER_TEXT,
        )

    if res.error or not res.found:
        return Content(
            html=NOT_FOUND_TEXT,
            rich=True,
            buttons=[support_btn] if support_btn else [],
            footer=FOOTER_TEXT,
        )

    buttons: list[Btn] = []
    if res.section_ids:
        placeholders = ",".join("?" for _ in res.section_ids)
        rows = await ctx.ai_db.fetchall(
            f"SELECT id, title, url FROM ai_sections WHERE id IN ({placeholders})",
            tuple(res.section_ids),
        )
        by_id = {r["id"]: r for r in rows}
        idx = 0
        for sid in res.section_ids:
            r = by_id.get(sid)
            if not r:
                continue
            title = (r["title"] or "داکیومنت").strip()
            if len(title) > 40:
                title = title[:39] + "…"
            buttons.append(Btn(text=f"📖 {title}", kind="url", value=r["url"], join=(idx % 2 == 1)))
            idx += 1
            if idx >= 4:
                break

    return Content(
        html=md_to_html(res.text),
        rich=True,
        buttons=buttons,
        footer=FOOTER_TEXT,
    )


async def _record_answer(ctx: AppContext, chat_id: int, message_id: int) -> None:
    now = int(time.time())
    await ctx.db.batch([
        ("INSERT OR REPLACE INTO ai_answers(chat_id, message_id, ts) VALUES(?,?,?)", (chat_id, message_id, now)),
        (
            "DELETE FROM ai_answers WHERE chat_id=? AND message_id NOT IN "
            "(SELECT message_id FROM ai_answers WHERE chat_id=? ORDER BY ts DESC, message_id DESC LIMIT ?)",
            (chat_id, chat_id, KEEP_ANSWERS),
        ),
    ])


async def _is_ai_answer(ctx: AppContext, chat_id: int, message_id: int) -> bool:
    return await ctx.db.scalar(
        "SELECT 1 FROM ai_answers WHERE chat_id=? AND message_id=?",
        (chat_id, message_id),
    ) is not None


MIN_REPLY_WORDS = 3
MIN_MENTION_WORDS = 2


async def _serve(
    msg: Message,
    ctx: AppContext,
    *,
    question: str,
    context: str,
    reply_to: int,
    thread_id: int | None,
    passive: bool = False,
    prev_turns: list[tuple[str, str]] | None = None,
) -> None:
    conf = await groups(ctx).conf(msg.chat.id)
    is_adm = await sender_is_admin(msg)
    uid = msg.from_user.id if (msg.from_user and msg.sender_chat is None) else 0

    if not is_adm and uid:
        cd = int(conf.get("ai_cooldown") or 0)
        if cd > 0:
            now_m = time.monotonic()
            last_m = _COOLDOWNS.get((msg.chat.id, uid), -1e9)
            if now_m - last_m < cd:
                if not passive:
                    rem = max(1, int(cd - (now_m - last_m)))
                    await notice(msg, f"⏳ لطفاً {rem} ثانیه دیگر دوباره بپرسید.")
                return
        daily = int(conf.get("ai_user_daily") or 0)
        if daily > 0 and await budget.user_today(ctx, msg.chat.id, uid) >= daily:
            if not passive:
                await notice(msg, f"🔢 سقف سؤال روزانه‌ی شما در این گروه ({daily} سؤال) تمام شده است.")
            return
        if cd > 0:
            _COOLDOWNS[(msg.chat.id, uid)] = time.monotonic()

    try:
        kw = {"message_thread_id": thread_id} if thread_id else {}
        await msg.bot.send_chat_action(msg.chat.id, "typing", **kw)
    except TelegramAPIError:
        pass

    res = await answer(msg.bot, ctx, chat_id=msg.chat.id, user_id=uid, question=question, context=context)
    uname = await bot_username(msg.bot)
    content = await build_answer_content(ctx, uname, res)
    sent = await deliver(msg.bot, ctx, msg.chat.id, content, reply_to=reply_to, thread_id=thread_id)
    if sent is not None:
        await _record_answer(ctx, msg.chat.id, sent.message_id)
        if res.found and res.text:
            turns = list(prev_turns or []) + [(question[:400], res.text[:600])]
            _THREADS[(msg.chat.id, sent.message_id)] = turns[-MAX_THREAD_TURNS:]


@router.message(Command("ask", prefix=PREFIX))
async def cmd_ask(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    g_on = await groups(ctx).get(msg.chat.id, "ai_on")
    if not ctx.settings.get("ai_on") or not g_on:
        if await sender_is_admin(msg):
            await notice(msg, "پاسخ هوش مصنوعی در این گروه خاموش است.")
        return

    args = (command.args or "").strip()
    r = msg.reply_to_message
    use_reply = False
    if r is not None and not r.forum_topic_created:
        if r.from_user and r.from_user.id == msg.bot.id:
            use_reply = await _is_ai_answer(ctx, msg.chat.id, r.message_id)
        else:
            use_reply = True

    if use_reply and r is not None:
        if await groups(ctx).get(msg.chat.id, "ai_reply_ask") == "admins" and not await sender_is_admin(msg):
            await notice(msg, "فقط مدیران می‌توانند با ریپلای از ربات بپرسند.")
            return
        q = (r.text or r.caption or "").strip()
        if not q:
            await notice(msg, "پیام ریپلای‌شده متنی ندارد.")
            return
        thread_id = r.message_thread_id if r.is_topic_message else (msg.message_thread_id if msg.is_topic_message else None)
        await _serve(msg, ctx, question=q, context=args, reply_to=r.message_id, thread_id=thread_id)
        return

    if not args:
        await notice(msg, "مثال: /ask چطور نصب کنم؟ — یا روی سؤال کسی ریپلای کنید و /ask بنویسید.")
        return
    thread_id = msg.message_thread_id if msg.is_topic_message else None
    await _serve(msg, ctx, question=args, context="", reply_to=msg.message_id, thread_id=thread_id)


def _strip_mention(msg: Message, uname: str) -> str | None:
    """If `msg` mentions `@uname`, return the text with the mention removed; else None."""
    if not uname:
        return None
    body = msg.text or msg.caption or ""
    if not body:
        return None
    target = f"@{uname.lower()}"
    entities = msg.entities if msg.text else msg.caption_entities
    found = False
    if entities:
        for e in entities:
            if e.type == "mention":
                part = e.extract_from(body)
                if part.lower() == target:
                    found = True
                    break
    if not found and re.match(rf"^@{re.escape(uname)}(?:\b|\s|$)", body, re.I):
        found = True
    if not found:
        return None
    cleaned = re.sub(rf"@{re.escape(uname)}\b", "", body, flags=re.I).strip()
    return cleaned or None


async def handle_passive(msg: Message, ctx: AppContext) -> bool:
    """Handle @bot mention and reply-to-AI-answer triggers. Returns True when handled."""
    if not ctx.settings.get("ai_on"):
        return False
    conf = await groups(ctx).conf(msg.chat.id)
    if not conf.get("ai_on"):
        return False
    body = (msg.text or msg.caption or "").strip()
    if not body or msg.is_automatic_forward:
        return False

    thread_id = msg.message_thread_id if msg.is_topic_message else None

    # 1. Reply to one of the bot's AI answers (ignore short replies like "ممنون" / "👍")
    r = msg.reply_to_message
    if r is not None and not r.forum_topic_created and conf.get("ai_reply"):
        if len(body.split()) >= MIN_REPLY_WORDS and await _is_ai_answer(ctx, msg.chat.id, r.message_id):
            turns = _THREADS.get((msg.chat.id, r.message_id))
            if turns:
                prev_ctx = "\n".join(f"کاربر: {q}\nدستیار: {a}" for q, a in turns[-MAX_THREAD_TURNS:])
            else:
                prev_ctx = (r.text or r.caption or "").strip()
            await _serve(msg, ctx, question=body, context=prev_ctx, reply_to=msg.message_id,
                         thread_id=thread_id, passive=True, prev_turns=turns)
            return True

    # 2. Mention of the bot (allow short 2-word questions like "@bot قیمتش چنده؟")
    if conf.get("ai_mention"):
        uname = await bot_username(msg.bot)
        q = _strip_mention(msg, uname)
        if q and len(q.split()) >= MIN_MENTION_WORDS:
            await _serve(msg, ctx, question=q, context="", reply_to=msg.message_id, thread_id=thread_id, passive=True)
            return True

    return False
