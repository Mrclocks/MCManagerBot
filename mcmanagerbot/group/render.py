"""Sending a message to a group as a simple message (text + buttons under it) or as a rich message (heading, text,
buttons inside the message, footer), optionally visible only to one member (ephemeral).

Everything falls back safely: a rich message Telegram refuses is sent as a simple one, a refused premium emoji
becomes the plain emoji, an ephemeral message that can't be delivered becomes an ordinary message that
disappears by itself."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.types import (CopyTextButton, EphemeralMessageParameters, InlineKeyboardButton, InlineKeyboardMarkup,
                           InputMediaAnimation, InputMediaPhoto, InputMediaVideo, InputRichBlockAnimation,
                           InputRichBlockButtons, InputRichBlockFooter, InputRichBlockParagraph, InputRichBlockPhoto,
                           InputRichBlockSectionHeading, InputRichBlockVideo, InputRichMessage, Message, ReplyParameters,
                           RichMessageButton, RichTextBold, RichTextCode, RichTextCustomEmoji,
                           RichTextItalic, RichTextSpoiler, RichTextStrikethrough, RichTextTextMention, RichTextUnderline,
                           RichTextUrl, User)

from ..core.htmlutil import (CAPTION_LIMIT, TEXT_LIMIT, fit_plain, has_premium, markup_has_icons, plain, strip_icons,
                              strip_premium)

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger("mcmanagerbot.group")

STYLES = (None, "primary", "success", "danger")
STYLE_FA = {None: "⚪️ معمولی", "primary": "🔵 آبی", "success": "🟢 سبز", "danger": "🔴 قرمز"}
KINDS = ("url", "popup", "copy")
KIND_FA = {"url": "🔗 لینک", "popup": "💬 پیام پاپ‌آپ", "copy": "📋 کپی متن"}
# where the buttons stand inside a rich message. "none" (experimental) sends the row without an alignment, to see
# whether Telegram then stretches the buttons to the full width of the message
ALIGNS = ("center", "right", "left", "none")
ALIGN_FA = {"center": "وسط", "right": "راست", "left": "چپ", "none": "بدون جهت (آزمایشی)"}
DEFAULT_ALIGN = "center"
# the message is sent right-to-left (is_rtl), where Telegram's "left" / "right" are mirrored: "right" as the admin
# means it (the right edge of the screen) is "left" for Telegram
_TG_ALIGN = {"center": "center", "right": "left", "left": "right"}
RICH_MEDIA = ("photo", "video", "animation")


def rich_on(ctx: "AppContext") -> bool:
    """The main switch (groups list): off = every message is sent simple, whatever its own look is."""
    return bool(ctx.settings.get("group_rich", True))
NO_CAPTION = ("sticker", "video_note")
ROOM = 150                                       # kept free for what shortcodes ({mention}, {chatname}...) add


def length_problem(html_text: str, ctype: str | None = None) -> str | None:
    """Why this text can't be sent (too long for a message / a media caption), or None. Text is never cut: a cut
    could fall inside a tag and the message would not be sent at all."""
    n = len(plain(html_text or ""))
    limit = (CAPTION_LIMIT if ctype else TEXT_LIMIT) - ROOM
    if n > limit or len(html_text or "") > 12000:
        kind = "زیر رسانه" if ctype else "پیام"
        return f"⚠️ متن {kind} طولانی است: {n} کاراکتر (حداکثر {limit}). کوتاه‌ترش کنید و دوباره بفرستید."
    return None


# ---- buttons ---------------------------------------------------------------------------------------------------
@dataclass
class Btn:
    text: str
    kind: str = "url"
    value: str = ""
    style: str | None = None
    emoji: str | None = None          # premium emoji id (the button's icon)
    join: bool = False                 # on the same row as the previous button

    @classmethod
    def of(cls, d: dict) -> "Btn":
        return cls(text=str(d.get("text") or "🔘"), kind=d.get("kind") if d.get("kind") in KINDS else "url",
                   value=str(d.get("value") or ""), style=d.get("style") if d.get("style") in STYLES else None,
                   emoji=d.get("emoji") or None, join=bool(d.get("join")))

    def dump(self) -> dict:
        return {"text": self.text, "emoji": self.emoji, "style": self.style, "kind": self.kind, "value": self.value,
                "join": self.join}


def rows_of(buttons: list[Btn]) -> list[list[tuple[int, Btn]]]:
    rows: list[list[tuple[int, Btn]]] = []
    for i, b in enumerate(buttons):
        if b.join and rows and len(rows[-1]) < 8:
            rows[-1].append((i, b))
        else:
            rows.append([(i, b)])
    return rows[:10]


_URL = re.compile(r"^(https?://|tg://)\S+$", re.I)


def _action(b: Btn, popup_cb: str) -> dict[str, Any]:
    if b.kind == "url" and _URL.match(b.value):
        return {"url": b.value}
    if b.kind == "copy":
        return {"copy_text": CopyTextButton(text=(b.value or b.text)[:256])}
    return {"callback_data": popup_cb}


def simple_markup(buttons: list[Btn], popup_prefix: str) -> InlineKeyboardMarkup | None:
    if not buttons:
        return None
    rows = [[InlineKeyboardButton(text=b.text, style=b.style, icon_custom_emoji_id=b.emoji,
                                  **_action(b, f"{popup_prefix}:{i}")) for i, b in row] for row in rows_of(buttons)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def rich_buttons(buttons: list[Btn], popup_prefix: str, align: str) -> list[InputRichBlockButtons]:
    out = []
    for row in rows_of(buttons):
        items = []
        for i, b in row:
            text: Any = b.text
            if b.emoji:
                text = [RichTextCustomEmoji(custom_emoji_id=b.emoji, alternative_text="⭐️"), " ", b.text]
            items.append(RichMessageButton(text=text, style=b.style, **_action(b, f"{popup_prefix}:{i}")))
        if align == "none":
            out.append(InputRichBlockButtons(buttons=items))
        else:
            out.append(InputRichBlockButtons(buttons=items, align=_TG_ALIGN.get(align, DEFAULT_ALIGN)))
    return out


# ---- HTML (as stored by the text editor) -> rich text -----------------------------------------------------------
_WRAP = {"b": RichTextBold, "strong": RichTextBold, "i": RichTextItalic, "em": RichTextItalic,
         "u": RichTextUnderline, "ins": RichTextUnderline, "s": RichTextStrikethrough, "strike": RichTextStrikethrough,
         "del": RichTextStrikethrough, "code": RichTextCode, "pre": RichTextCode, "tg-spoiler": RichTextSpoiler,
         "blockquote": RichTextItalic}


class _ToRich(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, dict, list]] = [("", {}, [])]

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "span" and "tg-spoiler" in (a.get("class") or ""):
            tag = "tg-spoiler"
        self.stack.append((tag, a, []))

    def handle_endtag(self, tag):
        if len(self.stack) < 2:
            return
        name, attrs, parts = self.stack.pop()
        inner = _join(parts)
        node: Any = inner
        if name == "a" and attrs.get("href"):
            href = attrs["href"]
            uid = re.fullmatch(r"tg://user\?id=(\d+)", href)
            if uid:                                       # {mention}: a link to the person, as in simple messages
                node = RichTextTextMention(text=inner, user=User(id=int(uid.group(1)), is_bot=False,
                                                                 first_name=_plain(parts) or "user"))
            else:
                node = RichTextUrl(text=inner, url=href)
        elif name == "tg-emoji" and attrs.get("emoji-id"):
            node = RichTextCustomEmoji(custom_emoji_id=attrs["emoji-id"], alternative_text=_plain(parts) or "⭐️")
        elif name in _WRAP:
            node = _WRAP[name](text=inner)
        self.stack[-1][2].append(node)

    def handle_data(self, data):
        self.stack[-1][2].append(data)

    def result(self):
        while len(self.stack) > 1:                       # unclosed tags: keep their text
            _, _, parts = self.stack.pop()
            self.stack[-1][2].extend(parts)
        return _join(self.stack[0][2])


def _plain(parts: list) -> str:
    return "".join(p for p in parts if isinstance(p, str))


def _join(parts: list) -> Any:
    merged: list = []
    for p in parts:
        if isinstance(p, str) and merged and isinstance(merged[-1], str):
            merged[-1] += p
        elif p != "":
            merged.append(p)
    if not merged:
        return ""
    return merged[0] if len(merged) == 1 else merged


def to_rich(html_text: str) -> Any:
    p = _ToRich()
    p.feed(html_text or "")
    p.close()
    return p.result()


def paragraphs(html_text: str) -> list[InputRichBlockParagraph]:
    out = []
    for chunk in (html_text or "").split("\n\n"):
        if chunk.strip():
            out.append(InputRichBlockParagraph(text=to_rich(chunk.strip("\n"))))
    return out


# ---- what is sent -------------------------------------------------------------------------------------------------
@dataclass
class Content:
    html: str = ""
    buttons: list[Btn] = field(default_factory=list)
    rich: bool = False
    title: str = ""                 # rich: heading (HTML)
    footer: str = ""                # rich: footer (HTML)
    align: str = DEFAULT_ALIGN
    ctype: str | None = None        # photo / video / animation / document / audio / voice / video_note / sticker
    file_id: str | None = None
    popup_prefix: str = "gq:p:0"    # callback of popup buttons (+ ":index")
    blocks: list | None = None      # rich: ready-made body blocks (headings, lists, code…) instead of paragraphs of html


def rich_message(c: Content) -> InputRichMessage:
    blocks: list = []
    if c.title.strip():
        title = to_rich(c.title.strip())
        if has_premium(c.title):              # Telegram does not show premium emoji in a heading: a bold line instead
            blocks.append(InputRichBlockParagraph(text=RichTextBold(text=title)))
        else:
            blocks.append(InputRichBlockSectionHeading(text=title, size=3))
    if c.ctype == "photo":
        blocks.append(InputRichBlockPhoto(photo=InputMediaPhoto(media=c.file_id)))
    elif c.ctype == "video":
        blocks.append(InputRichBlockVideo(video=InputMediaVideo(media=c.file_id)))
    elif c.ctype == "animation":
        blocks.append(InputRichBlockAnimation(animation=InputMediaAnimation(media=c.file_id)))
    blocks += c.blocks if c.blocks else paragraphs(c.html)
    blocks += rich_buttons(c.buttons, c.popup_prefix, c.align)
    if c.footer.strip():
        blocks.append(InputRichBlockFooter(text=to_rich(c.footer.strip())))
    if not blocks:
        blocks.append(InputRichBlockParagraph(text="…"))
    return InputRichMessage(blocks=blocks, is_rtl=True)


async def _simple(bot: Bot, chat_id: int, c: Content, kw: dict) -> Message:
    markup = simple_markup(c.buttons, c.popup_prefix)
    text = c.html
    if c.rich:                                    # a rich message sent as a simple one keeps its heading and footer
        text = "\n\n".join(x for x in (f"<b>{c.title.strip()}</b>" if c.title.strip() else "", c.html.strip(),
                                       f"<i>{c.footer.strip()}</i>" if c.footer.strip() else "") if x)
    if c.ctype is not None and c.file_id and c.ctype not in NO_CAPTION and text:
        text = fit_plain(text, CAPTION_LIMIT - 20)

    async def call(t: str, m: InlineKeyboardMarkup | None) -> Message:
        if c.ctype is None or not c.file_id:
            return await bot.send_message(chat_id, t or "…", reply_markup=m, **kw)
        if c.ctype in ("sticker", "video_note"):
            return await getattr(bot, f"send_{c.ctype}")(chat_id, c.file_id, reply_markup=m, **kw)
        return await getattr(bot, f"send_{c.ctype}")(chat_id, c.file_id, caption=t or None, reply_markup=m, **kw)
    try:
        return await call(text, markup)
    except TelegramBadRequest as e:
        if has_premium(text) or markup_has_icons(markup):
            log.warning("premium emoji / colours refused in %s (%s): sending them plain", chat_id, e)
            return await call(strip_premium(text), strip_icons(markup))
        raise


MAX_WAIT = 30                        # the longest pause Telegram may ask for before a message is given up


async def deliver(bot: Bot, ctx: "AppContext", chat_id: int, c: Content, *, reply_to: int | None = None,
                  thread_id: int | None = None, only_user: int | None = None, fallback_ttl: int = 60,
                  errors: list[str] | None = None, warnings: list[str] | None = None,
                  silent: bool = False) -> Message | None:
    """Send `c` to the chat (`silent`: without a notification sound). `only_user`: an ephemeral message only that member sees (if Telegram can't, an ordinary
    message that is removed after `fallback_ttl` seconds). Never raises for Telegram-side problems: when nothing could
    be sent, Telegram's answer is added to `errors`."""
    kw: dict[str, Any] = {}
    if reply_to:
        kw["reply_parameters"] = ReplyParameters(message_id=reply_to, allow_sending_without_reply=True)
    if thread_id:
        kw["message_thread_id"] = thread_id
    if silent:                                     # delivered without a sound
        kw["disable_notification"] = True
    rich_ok = c.rich and rich_on(ctx) and (c.ctype is None or c.ctype in RICH_MEDIA)

    async def attempt(extra: dict) -> Message:
        if rich_ok:
            try:
                msg = rich_message(c)
                return await bot.send_rich_message(chat_id, msg, **kw, **extra)
            except (TelegramBadRequest, ValueError) as e:
                log.warning("rich message refused in %s (%s): sending a simple message", chat_id, e)
                if warnings is not None:
                    warnings.append("پیام ریچ را تلگرام نپذیرفت و ساده فرستاده شد: "
                                    + str(getattr(e, "message", e))[:250])
        return await _simple(bot, chat_id, c, {**kw, **extra})

    async def patient(extra: dict) -> Message:
        try:
            return await attempt(extra)
        except TelegramRetryAfter as e:            # too many messages at once: Telegram says how long to wait
            if e.retry_after > MAX_WAIT:
                raise
            await asyncio.sleep(e.retry_after)
            return await attempt(extra)

    if only_user:
        try:
            return await patient({"ephemeral_message_parameters": EphemeralMessageParameters(receiver_user_id=only_user)})
        except TelegramAPIError as e:
            log.info("ephemeral message in %s not possible (%s): sending an ordinary one", chat_id, e)
    try:
        sent = await patient({})
    except TelegramAPIError as e:
        log.warning("cannot send to group %s: %s", chat_id, e)
        if errors is not None:
            errors.append(str(getattr(e, "message", e))[:300])
        return None
    if only_user and sent is not None:
        await ctx.cleaner.track(chat_id, sent.message_id, "notice", fallback_ttl)
    return sent


__all__ = ["Btn", "Content", "deliver", "rich_message", "simple_markup", "to_rich", "STYLES", "STYLE_FA", "KINDS",
           "KIND_FA", "ALIGNS", "ALIGN_FA", "DEFAULT_ALIGN"]
