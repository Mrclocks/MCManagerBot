"""Helpers for Telegram HTML + premium (custom) emoji."""
from __future__ import annotations

import html
import re

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

_TG_EMOJI = re.compile(r"<tg-emoji\b[^>]*>(.*?)</tg-emoji>", re.S)
_TAGS = re.compile(r"<[^>]+>")


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)


def strip_premium(text: str) -> str:
    """Replace <tg-emoji> by its fallback emoji."""
    return _TG_EMOJI.sub(lambda m: m.group(1), text)


def has_premium(text: str | None) -> bool:
    return bool(text) and "<tg-emoji" in text


def plain(text: str) -> str:
    return html.unescape(_TAGS.sub("", text))


def first_custom_emoji(message: Message) -> tuple[str, str] | None:
    """(custom_emoji_id, fallback char) of the first premium emoji in a message."""
    text = message.text or message.caption or ""
    for ent in (message.entities or message.caption_entities or []):
        if ent.type == "custom_emoji" and ent.custom_emoji_id:
            # entity offsets are in UTF-16 code units
            raw = text.encode("utf-16-le")
            char = raw[ent.offset * 2:(ent.offset + ent.length) * 2].decode("utf-16-le")
            return ent.custom_emoji_id, char
    return None


def all_custom_emoji(message: Message) -> list[tuple[str, str]]:
    text = message.text or message.caption or ""
    raw = text.encode("utf-16-le")
    out = []
    for ent in (message.entities or message.caption_entities or []):
        if ent.type == "custom_emoji" and ent.custom_emoji_id:
            out.append((ent.custom_emoji_id, raw[ent.offset * 2:(ent.offset + ent.length) * 2].decode("utf-16-le")))
    return out


def markup_has_icons(markup: InlineKeyboardMarkup | None) -> bool:
    """True if the keyboard uses premium icons or colours (features a server may reject)."""
    if not markup:
        return False
    return any(b.icon_custom_emoji_id or b.style for row in markup.inline_keyboard for b in row)


def strip_icons(markup: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup | None:
    """Plain keyboard: no premium icons, no colours."""
    if not markup:
        return markup
    rows = [
        [b.model_copy(update={"icon_custom_emoji_id": None, "style": None}) for b in row]
        for row in markup.inline_keyboard
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


class SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def fill(template: str, **values: object) -> str:
    """Safe str.format: unknown {vars} stay; str values are HTML-escaped unless key ends with _html."""
    prepared = {
        k: (v if (k.endswith("_html") or not isinstance(v, str)) else esc(v))
        for k, v in values.items()
    }
    try:
        return template.format_map(SafeDict(prepared))
    except (ValueError, IndexError, KeyError, AttributeError):
        return template
