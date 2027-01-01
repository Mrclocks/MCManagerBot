"""Group AI triggers: /ask (plain & reply), @bot mention, a follow-up reply to an AI answer, unanswered questions
(optional), screenshots; /teach (an admin corrects an answer) and 👍/👎 reactions as feedback."""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
import time
from pathlib import PurePosixPath

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, MessageReactionUpdated

from ..ai import budget, docs
from ..ai.answer import AnswerResult, answer, set_log_message
from ..context import AppContext
from ..services.cleaner import Recent
from .common import PREFIX, groups, limited_perms, notice, sender_is_admin
from . import ai_format
from .render import Btn, Content, deliver

log = logging.getLogger("mcmanagerbot.group.ai")

router = Router(name="group-ai")

_COOLDOWNS: dict[tuple[int, int], float] = Recent(20000)
_THREADS: dict[tuple[int, int], list[tuple[str, str]]] = Recent(2000)
_BOT_USERNAMES: dict[int, str] = {}
# unanswered-question watch: (chat_id, message_id) -> (monotonic time, asker id, text, thread id)
PENDING: dict[tuple[int, int], tuple[float, int, str, int | None]] = Recent(5000)
KEEP_ANSWERS = 2000
MAX_THREAD_TURNS = 3
MIN_REPLY_WORDS = 3
MIN_MENTION_WORDS = 2
MIN_AUTO_WORDS = 4
MAX_IMAGE_BYTES = 4 * 1024 * 1024

FOOTER_TEXT = "🤖 پاسخ خودکار از روی داکیومنت"
GENERIC_TITLES = {"قدم‌ها", "مثال", "نکته‌ها", "خطاهای رایج", "چه چیزی کجاست"}     # the same on every guide page
NOT_FOUND_TEXT = "🤔 جواب این سؤال را در داکیومنت پیدا نکردم."
BUDGET_TEXT = "⏸ سقف استفاده‌ی امروز تمام شده؛ لطفاً بعداً بپرسید."
PROGRESS_TEXT = "🔍 در حال بررسی کد و داکیومنت…"
UP, DOWN = {"👍", "❤", "❤️", "🔥", "👏", "🙏"}, {"👎", "💩"}

_QUESTION_RE = re.compile(
    r"[؟?]|^\s*(چطور|چطوری|چجوری|چگونه|چرا|کجا|کی|چی|چه|آیا|ایا|میشه|می‌شه|می شه|چند|کدوم|کدام|how|why|what|where|"
    r"when|which|can|is|does|do)\b", re.I)


def reset_memory() -> None:
    """Clear in-memory cooldowns, conversation threads, pending questions and cached bot usernames (tests)."""
    _COOLDOWNS.clear()
    _THREADS.clear()
    _BOT_USERNAMES.clear()
    PENDING.clear()


def is_question(text: str) -> bool:
    return bool(_QUESTION_RE.search(text or ""))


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


# ---- rendering -----------------------------------------------------------------------------------------------------
def md_to_html(text: str) -> str:
    """The model's light Markdown as Telegram HTML (simple messages); rich messages use ai_format.to_blocks."""
    return ai_format.to_html(text)


async def _support_button(ctx: AppContext, uname: str, user_id: int, chat_id: int, question: str) -> Btn | None:
    """✉️ support: the question waits for the member in the private chat (start=aiq<id>)."""
    if not uname:
        return None
    if user_id and question:
        hid = await ctx.db.execute("INSERT INTO ai_handoff(user_id, chat_id, question, ts) VALUES(?,?,?,?)",
                                   (user_id, chat_id, question[:1500], int(time.time())))
        await ctx.db.execute("DELETE FROM ai_handoff WHERE ts<?", (int(time.time()) - 7 * 86400,))
        return Btn("✉️ پشتیبانی", kind="url", value=f"https://t.me/{uname}?start=aiq{hid}")
    return Btn("✉️ پشتیبانی", kind="url", value=f"https://t.me/{uname}?start=support")


async def build_answer_content(ctx: AppContext, uname: str, res: AnswerResult, *, user_id: int = 0,
                               chat_id: int = 0, question: str = "") -> Content:
    """The rich Content of an answer: 📖 buttons of the cited docs, or ✉️ support when there is no answer."""
    if res.error or not res.found:
        btn = await _support_button(ctx, uname, user_id, chat_id, question if res.error != "budget" else "")
        return Content(html=BUDGET_TEXT if res.error == "budget" else NOT_FOUND_TEXT, rich=True,
                       buttons=[btn] if btn else [], footer=FOOTER_TEXT)
    info = await docs.section_titles(ctx, res.section_ids)
    buttons: list[Btn] = []
    for sid in res.section_ids:
        r = info.get(sid)
        if not r or not r["url"]:
            continue
        title = (r["title"] or "داکیومنت").strip()
        if title in GENERIC_TITLES or title == PurePosixPath(r["path"]).stem:
            title = "راهنمای کامل"
        if len(title) > 40:
            title = title[:39] + "…"
        buttons.append(Btn(text=f"📖 {title}", kind="url", value=r["url"], join=(len(buttons) % 2 == 1)))
        if len(buttons) >= 4:
            break
    return Content(html=md_to_html(res.text), blocks=ai_format.to_blocks(res.text), rich=True, buttons=buttons,
                   footer=FOOTER_TEXT)


# ---- answer bookkeeping --------------------------------------------------------------------------------------------
async def _record_answer(ctx: AppContext, chat_id: int, message_id: int, asker: int) -> None:
    now = int(time.time())
    await ctx.db.batch([
        ("INSERT OR REPLACE INTO ai_answers(chat_id, message_id, ts, asker) VALUES(?,?,?,?)",
         (chat_id, message_id, now, asker)),
        (
            "DELETE FROM ai_answers WHERE chat_id=? AND message_id NOT IN "
            "(SELECT message_id FROM ai_answers WHERE chat_id=? ORDER BY ts DESC, message_id DESC LIMIT ?)",
            (chat_id, chat_id, KEEP_ANSWERS),
        ),
    ])


async def _answer_row(ctx: AppContext, chat_id: int, message_id: int):
    return await ctx.db.fetchone("SELECT asker FROM ai_answers WHERE chat_id=? AND message_id=?", (chat_id, message_id))


async def _images_of(bot: Bot, *msgs: Message | None) -> list[tuple[str, str]]:
    """The photo (or image file) of the first message that has one, base64 for vision models."""
    for m in msgs:
        if m is None:
            continue
        file_id, mime = None, "image/jpeg"
        if m.photo:
            sizes = [p for p in m.photo if (p.file_size or 0) <= MAX_IMAGE_BYTES] or m.photo[:1]
            file_id = sizes[-1].file_id
        elif m.document and (m.document.mime_type or "").startswith("image/") and \
                (m.document.file_size or 0) <= MAX_IMAGE_BYTES:
            file_id, mime = m.document.file_id, m.document.mime_type
        if not file_id:
            continue
        try:
            buf = io.BytesIO()
            await bot.download(file_id, destination=buf)
            return [(mime, base64.b64encode(buf.getvalue()).decode("ascii"))]
        except (TelegramAPIError, OSError, ValueError) as e:
            log.info("could not download an image for AI: %s", e)
            return []
    return []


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
    image_msgs: tuple[Message | None, ...] = (),
    asker: int | None = None,
) -> None:
    """`asker`: whose question it is, when someone else asked the bot about it (`/ask` as a reply). The limits always
    count for whoever used the bot; the answer (follow-ups, support button) belongs to the asker."""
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

    typing = asyncio.create_task(_keep_typing(msg.bot, msg.chat.id, thread_id))
    try:
        await _answer_and_send(msg, ctx, question=question, context=context, reply_to=reply_to, thread_id=thread_id,
                               prev_turns=prev_turns, image_msgs=image_msgs, uid=uid,
                               owner=uid if asker is None else asker, conf=conf)
    finally:
        typing.cancel()


async def _keep_typing(bot: Bot, chat_id: int, thread_id: int | None) -> None:
    """"typing…" for as long as the answer takes (Telegram shows one action for ~5 seconds)."""
    kw = {"message_thread_id": thread_id} if thread_id else {}
    for _ in range(30):
        try:
            await bot.send_chat_action(chat_id, "typing", **kw)
        except TelegramAPIError:
            return
        await asyncio.sleep(4.5)


async def _answer_and_send(msg: Message, ctx: AppContext, *, question: str, context: str, reply_to: int,
                           thread_id: int | None, prev_turns: list[tuple[str, str]] | None,
                           image_msgs: tuple[Message | None, ...], uid: int, owner: int, conf: dict) -> None:
    images = await _images_of(msg.bot, *image_msgs) if image_msgs and conf.get("ai_vision", True) else []
    progress: list[int] = []

    async def on_progress() -> None:
        sent_p = await deliver(msg.bot, ctx, msg.chat.id, Content(html=PROGRESS_TEXT), reply_to=reply_to,
                               thread_id=thread_id, silent=True)
        if sent_p is not None:
            progress.append(sent_p.message_id)

    res = await answer(msg.bot, ctx, chat_id=msg.chat.id, user_id=uid, question=question, context=context,
                       images=images, on_progress=on_progress)
    uname = await bot_username(msg.bot)
    content = await build_answer_content(ctx, uname, res, user_id=owner, chat_id=msg.chat.id, question=question)
    sent = await deliver(msg.bot, ctx, msg.chat.id, content, reply_to=reply_to, thread_id=thread_id)
    if progress:                              # removed after the answer is up, so the chat never looks empty
        try:
            await msg.bot.delete_message(msg.chat.id, progress[0])
        except TelegramAPIError:
            pass
    if sent is not None:
        await _record_answer(ctx, msg.chat.id, sent.message_id, owner)
        await set_log_message(ctx, res.log_id, sent.message_id)
        if res.found and res.text:
            turns = list(prev_turns or []) + [(question[:400], res.text[:600])]
            _THREADS[(msg.chat.id, sent.message_id)] = turns[-MAX_THREAD_TURNS:]


async def _ai_enabled(ctx: AppContext, chat_id: int) -> bool:
    return bool(ctx.settings.get("ai_on")) and bool(await groups(ctx).get(chat_id, "ai_on"))


# ---- /ask ----------------------------------------------------------------------------------------------------------
@router.message(Command("ask", prefix=PREFIX))
async def cmd_ask(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    if not await _ai_enabled(ctx, msg.chat.id):
        if await sender_is_admin(msg):
            await notice(msg, "پاسخ هوش مصنوعی در این گروه خاموش است.")
        return

    args = (command.args or "").strip()
    r = msg.reply_to_message
    use_reply = False
    if r is not None and not r.forum_topic_created:
        if r.from_user and r.from_user.id == msg.bot.id:
            use_reply = await _answer_row(ctx, msg.chat.id, r.message_id) is not None
        else:
            use_reply = True

    if use_reply and r is not None:
        if await groups(ctx).get(msg.chat.id, "ai_reply_ask") == "admins" and not await sender_is_admin(msg):
            await notice(msg, "فقط مدیران می‌توانند با ریپلای از ربات بپرسند.")
            return
        q = (r.text or r.caption or "").strip()
        has_image = bool(r.photo or (r.document and (r.document.mime_type or "").startswith("image/")))
        if not q and has_image:
            q, args = (args or "این تصویر را بررسی کن و توضیح بده."), ""
        if not q:
            await notice(msg, "پیام ریپلای‌شده متنی ندارد.")
            return
        PENDING.pop((msg.chat.id, r.message_id), None)
        thread_id = r.message_thread_id if r.is_topic_message else (msg.message_thread_id if msg.is_topic_message else None)
        asker = r.from_user.id if (r.from_user and r.sender_chat is None and r.from_user.id != msg.bot.id) else None
        await _serve(msg, ctx, question=q, context=args, reply_to=r.message_id, thread_id=thread_id,
                     image_msgs=(r,), asker=asker)
        return

    if not args and not msg.photo:
        await notice(msg, "مثال: /ask چطور نصب کنم؟ — یا روی سؤال کسی ریپلای کنید و /ask بنویسید.")
        return
    thread_id = msg.message_thread_id if msg.is_topic_message else None
    await _serve(msg, ctx, question=args or "این تصویر را بررسی کن و توضیح بده.", context="",
                 reply_to=msg.message_id, thread_id=thread_id, image_msgs=(msg,))


# ---- /teach: an admin corrects an answer -------------------------------------------------------------------------
@router.message(Command("teach", prefix=PREFIX))
async def cmd_teach(msg: Message, ctx: AppContext, command: CommandObject) -> None:
    """Reply to an AI answer (or to a question) with `/teach the right answer`: saved as a note the AI uses first."""
    if not await sender_is_admin(msg):
        return
    if msg.from_user and msg.sender_chat is None:
        perms = await limited_perms(msg.bot, msg.chat.id, msg.from_user.id)
        if perms is not None and "teach" not in perms:
            return
    text = (command.args or "").strip()
    r = msg.reply_to_message
    if r is None or not text:
        await notice(msg, "روی جواب ربات (یا روی سؤال) ریپلای کنید و بنویسید: /teach جواب درست")
        return
    question = ""
    if r.from_user and r.from_user.id == msg.bot.id:
        row = await ctx.db.fetchone("SELECT question FROM ai_log WHERE chat_id=? AND message_id=? ORDER BY id DESC "
                                    "LIMIT 1", (msg.chat.id, r.message_id))
        question = row["question"] if row else ""
    else:
        question = (r.text or r.caption or "").strip()
    if not question:
        await notice(msg, "سؤال این جواب پیدا نشد؛ روی خود سؤال ریپلای کنید و /teach بزنید.")
        return
    source = docs.answer_source(ctx, msg.chat.id)
    who = msg.from_user.id if msg.from_user else None
    await docs.add_note(ctx, source=source, question=question, answer=text, origin="teach", created_by=who)
    await ctx.audit(who, "ai_note", f"teach chat={msg.chat.id}")
    await notice(msg, "✅ یاد گرفتم؛ از این به بعد برای سؤال‌های مشابه از این جواب استفاده می‌کنم.")


# ---- 👍 / 👎 reactions ----------------------------------------------------------------------------------------------
@router.message_reaction()
async def on_reaction(event: MessageReactionUpdated, ctx: AppContext) -> None:
    """Count reactions on AI answers as feedback (visible in 🧠 → 📜 recent questions)."""
    def _emojis(items) -> set[str]:
        return {getattr(x, "emoji", "") for x in items or [] if getattr(x, "type", "") == "emoji"}
    new, old = _emojis(event.new_reaction), _emojis(event.old_reaction)
    up = int(bool(new & UP)) - int(bool(old & UP))
    down = int(bool(new & DOWN)) - int(bool(old & DOWN))
    if not up and not down:
        return
    await ctx.db.execute(
        "UPDATE ai_log SET up=MAX(0, up+?), down=MAX(0, down+?) WHERE chat_id=? AND message_id=?",
        (up, down, event.chat.id, event.message_id))


# ---- passive triggers --------------------------------------------------------------------------------------------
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
            if e.type == "mention" and e.extract_from(body).lower() == target:
                found = True
                break
    if not found and re.match(rf"^@{re.escape(uname)}(?:\b|\s|$)", body, re.I):
        found = True
    if not found:
        return None
    cleaned = re.sub(rf"@{re.escape(uname)}\b", "", body, flags=re.I).strip()
    return cleaned or None


def _track_unanswered(msg: Message, conf: dict, body: str) -> None:
    """Remember a member's question so the scheduler can answer it if nobody does within `ai_auto` seconds."""
    r = msg.reply_to_message
    if r is not None and not r.forum_topic_created:
        PENDING.pop((msg.chat.id, r.message_id), None)       # someone replied to a waiting question
    if not conf.get("ai_auto") or r is not None or msg.from_user is None or msg.sender_chat is not None:
        return
    if len(body.split()) >= MIN_AUTO_WORDS and is_question(body):
        thread_id = msg.message_thread_id if msg.is_topic_message else None
        PENDING[(msg.chat.id, msg.message_id)] = (time.monotonic(), msg.from_user.id, body, thread_id)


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

    # 1. A follow-up reply to one of the bot's answers: by the member who asked, or one that is a question
    #    (members talking under an answer — "thanks", an argument — don't cost a model call)
    r = msg.reply_to_message
    if r is not None and not r.forum_topic_created and conf.get("ai_reply"):
        row = await _answer_row(ctx, msg.chat.id, r.message_id)
        uid = msg.from_user.id if msg.from_user else 0
        turns = _THREADS.get((msg.chat.id, r.message_id)) if row is not None else None
        asker = bool(row is not None and row["asker"] and row["asker"] == uid)
        # the bot asked which one was meant: even a one-word reply from the asker is the answer
        asked_back = asker and bool(turns) and turns[-1][1].rstrip().endswith(("؟", "?"))
        if row is not None and (asker or is_question(body)) and (asked_back or len(body.split()) >= MIN_REPLY_WORDS):
            if turns:
                prev_ctx = "\n".join(f"کاربر: {q}\nدستیار: {a}" for q, a in turns[-MAX_THREAD_TURNS:])
            else:
                prev_ctx = (r.text or r.caption or "").strip()
            await _serve(msg, ctx, question=body, context=prev_ctx, reply_to=msg.message_id,
                         thread_id=thread_id, passive=True, prev_turns=turns, image_msgs=(msg,))
            return True

    # 2. Mention of the bot (allow short 2-word questions like "@bot قیمتش چنده؟")
    if conf.get("ai_mention"):
        uname = await bot_username(msg.bot)
        q = _strip_mention(msg, uname)
        if q and len(q.split()) >= MIN_MENTION_WORDS:
            await _serve(msg, ctx, question=q, context="", reply_to=msg.message_id, thread_id=thread_id,
                         passive=True, image_msgs=(msg, msg.reply_to_message))
            return True

    _track_unanswered(msg, conf, body)
    return False


async def answer_unanswered(bot: Bot, ctx: AppContext, now_m: float | None = None) -> None:
    """Scheduler step: answer the questions nobody replied to within the group's `ai_auto` seconds."""
    if not ctx.settings.get("ai_on") or not PENDING:
        return
    now_m = time.monotonic() if now_m is None else now_m
    for key, (ts, asker, text, thread_id) in list(PENDING.items()):
        chat_id, message_id = key
        conf = await groups(ctx).conf(chat_id)
        wait = int(conf.get("ai_auto") or 0)
        if not conf.get("ai_on") or not wait:
            PENDING.pop(key, None)
            continue
        if now_m - ts < wait:
            continue
        PENDING.pop(key, None)
        daily = int(conf.get("ai_user_daily") or 0)
        if daily > 0 and await budget.user_today(ctx, chat_id, asker) >= daily:
            continue
        res = await answer(bot, ctx, chat_id=chat_id, user_id=asker, question=text)
        if not res.found:                     # unasked: stay quiet rather than say "not found"
            continue
        uname = await bot_username(bot)
        content = await build_answer_content(ctx, uname, res, user_id=asker, chat_id=chat_id, question=text)
        sent = await deliver(bot, ctx, chat_id, content, reply_to=message_id, thread_id=thread_id)
        if sent is not None:
            await _record_answer(ctx, chat_id, sent.message_id, asker)
            await set_log_message(ctx, res.log_id, sent.message_id)
