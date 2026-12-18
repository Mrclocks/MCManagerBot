"""Helpers for Telegram HTML + premium (custom) emoji."""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

from aiogram.types import InlineKeyboardMarkup, Message

_TG_EMOJI = re.compile(r"<tg-emoji\b[^>]*>(.*?)</tg-emoji>", re.S)
_TAGS = re.compile(r"<[^>]+>")
_BLOCKQUOTE_TAG = re.compile(r"</?blockquote\b[^>]*>", re.I)

TEXT_LIMIT, CAPTION_LIMIT = 4096, 1024           # Telegram's limits (visible characters)


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)


def esc_attr(value: object) -> str:
    return html.escape(str(value), quote=True)


def strip_blockquote(html_text: str) -> str:
    """Remove <blockquote> tags so HTML can be safely nested inside an outer <blockquote>."""
    return _BLOCKQUOTE_TAG.sub("", html_text or "")


class Html(str):
    """A value that is already Telegram HTML (e.g. with premium emoji): `fill` puts it in as it is."""


def as_html(value: str | None) -> str:
    """A stored value as HTML. Admin input is stored as HTML (formatting and premium emoji kept); values stored
    before that are plain text and are escaped."""
    if not value:
        return ""
    if is_tg_html(value) or ("<" not in value and ">" not in value and "&" not in _ENTITY.sub("", value)):
        return value
    return esc(value)


def admin_html(msg: Message, limit: int = 300) -> str:
    """What an admin typed (a reason, a note...) as HTML with its formatting and premium emoji; a text longer than
    `limit` characters is cut as plain text (an HTML tag is never cut in half)."""
    text = (msg.text or msg.caption or "").strip()
    if len(text) > limit:
        return esc(text[:limit])
    return typed_html(msg).strip() if msg.text else (msg.html_text or "").strip()


def strip_premium(text: str) -> str:
    """Replace <tg-emoji> by its fallback emoji."""
    return _TG_EMOJI.sub(lambda m: m.group(1), text)


def has_premium(text: str | None) -> bool:
    return bool(text) and "<tg-emoji" in text


def plain(text: str) -> str:
    return html.unescape(_TAGS.sub("", text))




# ---- editing a text as its HTML source ------------------------------------------------------------------------
# A message that is HTML source (and nothing else formatted) is saved as that HTML: pasting <b>..</b> or
# <tg-emoji ...> keeps working. An ordinary formatted message is saved with its own formatting.
_TG_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "a", "code", "pre", "tg-spoiler", "span",
            "tg-emoji", "blockquote"}
_LOOKS_HTML = re.compile(r"</?(?:%s)\b[^>]*>" % "|".join(re.escape(t) for t in _TG_TAGS))


class _Check(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[str] = []
        self.ok = True

    def handle_starttag(self, tag, attrs):
        if tag not in _TG_TAGS:
            self.ok = False
        self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            self.ok = False

    def handle_startendtag(self, tag, attrs):
        self.ok = False


def is_tg_html(text: str) -> bool:
    """True when `text` is Telegram HTML source: it has tags, every tag is a Telegram one, all of them are closed,
    and no stray '<' is left over."""
    if not _LOOKS_HTML.search(text) or "<" in _TAGS.sub("", text):
        return False
    p = _Check()
    try:
        p.feed(text)
        p.close()
    except Exception:                             # noqa: BLE001 - any parse problem = not HTML
        return False
    return p.ok and not p.stack




def typed_html(msg: Message) -> str:
    """What the admin meant: pasted HTML source is taken as it is, anything else as its own formatting."""
    text = msg.text or ""
    ents = msg.entities or []
    whole_block = len(ents) == 1 and ents[0].type in ("pre", "code") and ents[0].offset == 0 \
        and ents[0].length == len(text.encode("utf-16-le")) // 2
    if (not ents or whole_block) and is_tg_html(text):
        return _escape_between_tags(text.strip())
    return msg.html_text


_ENTITY = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z]+);")


def _escape_between_tags(source: str) -> str:
    """Telegram rejects a bare & or > outside tags; escape those (existing entities like &lt; stay)."""
    out, pos = [], 0
    for m in _TAGS.finditer(source):
        out.append(_escape_text(source[pos:m.start()]))
        out.append(m[0])
        pos = m.end()
    out.append(_escape_text(source[pos:]))
    return "".join(out)


def _escape_text(part: str) -> str:
    pieces, pos = [], 0
    for m in _ENTITY.finditer(part):
        pieces.append(part[pos:m.start()].replace("&", "&amp;").replace(">", "&gt;"))
        pieces.append(m[0])
        pos = m.end()
    pieces.append(part[pos:].replace("&", "&amp;").replace(">", "&gt;"))
    return "".join(pieces)


def split_icon(message: Message) -> tuple[str, str | None]:
    """(text without its first premium emoji, that emoji's id): a button's label and icon from a typed message.
    The emoji is cut out at its own position (not the first character that looks like it)."""
    text = message.text or ""
    for ent in (message.entities or []):
        if ent.type == "custom_emoji" and ent.custom_emoji_id:
            raw = text.encode("utf-16-le")
            cut = (raw[:ent.offset * 2] + raw[(ent.offset + ent.length) * 2:]).decode("utf-16-le")
            return " ".join(cut.split()), ent.custom_emoji_id
    return text.strip(), None


def icon_html(label: str, emoji_id: str | None) -> str:
    """A button label as message HTML (its premium icon in front), e.g. to copy it."""
    icon = f'<tg-emoji emoji-id="{esc_attr(emoji_id)}">⭐️</tg-emoji> ' if emoji_id else ""
    return icon + esc(label)


def preview(html_text: str | None, limit: int) -> str:
    """User HTML shown inside a panel screen: as it is when short, otherwise its plain text cut to `limit` (cutting
    the HTML itself could leave a tag open and Telegram would refuse the whole screen)."""
    html_text = html_text or ""
    if len(html_text) <= limit:
        return html_text
    return esc(cut_text(plain(html_text), limit))


def tg_len(text: str) -> int:
    """Length as Telegram counts it (UTF-16 code units: most emoji count twice)."""
    return len(text.encode("utf-16-le")) // 2


def cut_text(text: str, limit: int) -> str:
    """Plain text shortened to `limit` Telegram characters (with "…" when it was cut)."""
    if tg_len(text) <= limit:
        return text
    out, n = [], 0
    for ch in text:
        n += tg_len(ch)
        if n > limit - 1:
            break
        out.append(ch)
    return "".join(out) + "…"


def fit_plain(html_text: str | None, limit: int) -> str:
    """A stored value as HTML whose *visible* text is at most `limit` characters (what Telegram counts for a caption
    or a message): kept with its formatting when it fits, otherwise its plain text cut - never a tag cut in half."""
    value = as_html(html_text)
    text = plain(value)
    if tg_len(text) <= limit:
        return value
    return esc(cut_text(text, limit))


def join_fit(lines: list[str], limit: int = 4000) -> str:
    """Lines joined into one message, dropping whole lines (never cutting a tag in half) until it fits."""
    lines = list(lines)
    while len(lines) > 1 and sum(len(x) + 1 for x in lines) > limit:
        lines.pop()
    text = "\n".join(lines)
    return text if len(text) <= limit else esc(cut_text(plain(text), limit))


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


# a shortcode: {name}. The text editor's preview shows shortcodes as ‹name›; a text built by copying that preview
# carries them in that form, so ‹name› is a shortcode too (and is turned into {name} when a text is saved).
_VAR = re.compile(r"\{(\w+)\}|‹(\w+)›")
# a shortcode copied by tapping it is pasted as code: <code>{wallets_html}</code>. An HTML value (it carries its own
# tags) can't live inside <code>/<pre>, so that wrapper is dropped around *_html shortcodes.
_WRAPPED_HTML_VAR = re.compile(r"<(code|pre)>\s*(\{\w+_html\}|‹\w+_html›)\s*</\1>")


def normalize_vars(text: str) -> str:
    """‹name› (copied from a preview) -> {name}."""
    return re.sub(r"‹(\w+)›", r"{\1}", text)


def unknown_vars(text: str, known) -> list[str]:
    """Shortcodes in `text` that are not among `known` (a typo would be sent to users as it is)."""
    return sorted({a or b for a, b in _VAR.findall(text)} - set(known))


def fill(template: str, **values: object) -> str:
    """Put the values into their {vars}; unknown {vars} and any other braces stay as they are.
    str values are HTML-escaped unless the key ends with _html or the value is `Html`."""
    prepared = {
        k: (v if (k.endswith("_html") or isinstance(v, Html) or not isinstance(v, str)) else esc(v))
        for k, v in values.items()
    }
    template = _WRAPPED_HTML_VAR.sub(r"\2", template)

    def put(m):
        name = m[1] or m[2]
        return str(prepared[name]) if name in prepared else m[0]
    return _VAR.sub(put, template)
