"""Helpers for Telegram HTML + premium (custom) emoji."""
from __future__ import annotations

import html
import re

from aiogram.types import InlineKeyboardMarkup, Message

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


def var_lines(variables: dict[str, str]) -> str:
    """Placeholders as tap-to-copy <code> lines, one per variable (shown above the "send the new text" prompts)."""
    return "\n".join(f"<code>{{{k}}}</code> ← {esc(v)}" for k, v in variables.items())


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


_VAR = re.compile(r"\{(\w+)\}")
# a shortcode copied by tapping it is pasted as code: <code>{wallets_html}</code>. An HTML value (it carries its own
# tags) can't live inside <code>/<pre>, so that wrapper is dropped around *_html shortcodes.
_WRAPPED_HTML_VAR = re.compile(r"<(code|pre)>\s*(\{\w+_html\})\s*</\1>")


def fill(template: str, **values: object) -> str:
    """Put the values into their {vars}; unknown {vars} and any other braces stay as they are.
    str values are HTML-escaped unless the key ends with _html."""
    prepared = {
        k: (v if (k.endswith("_html") or not isinstance(v, str)) else esc(v))
        for k, v in values.items()
    }
    template = _WRAPPED_HTML_VAR.sub(r"\2", template)
    return _VAR.sub(lambda m: str(prepared[m[1]]) if m[1] in prepared else m[0], template)
