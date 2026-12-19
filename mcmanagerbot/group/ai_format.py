"""How an AI answer looks: the model's light Markdown parsed once into blocks (heading, paragraph, numbered step,
bullet list, tip, code, divider), then drawn either as a rich message (real headings, lists, quotes and code blocks)
or as Telegram HTML for the simple-message fallback, with the same spacing and the same step numbers in both."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from aiogram.types import (InputRichBlockBlockQuotation, InputRichBlockDivider, InputRichBlockParagraph,
                           InputRichBlockPreformatted, InputRichBlockSectionHeading)

from ..core.htmlutil import esc
from .render import to_rich

KEYCAPS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟")

_FENCE_RE = re.compile(r"^\s*```\s*([\w+#.-]*)\s*$")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_BOLD_LINE_RE = re.compile(r"^\s*\*\*([^*\n]{1,70})\*\*\s*:?\s*$")
_STEP_RE = re.compile(r"^\s*(?:\*\*)?(\d{1,2})[.)](?:\*\*)?\s+(.+)$")
_BULLET_RE = re.compile(r"^\s*[-*•]\s+(.+)$")
_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")
_RULE_RE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__", re.S)


@dataclass
class Block:
    kind: str                       # h | p | step | bullets | quote | code | hr
    text: str = ""
    items: list[str] = field(default_factory=list)
    num: int = 0
    lang: str = ""


def keycap(n: int) -> str:
    return KEYCAPS[n - 1] if 1 <= n <= len(KEYCAPS) else f"{n}."


def inline_html(text: str) -> str:
    """`code` and **bold** of one line as Telegram HTML (everything else escaped)."""
    stash: list[str] = []

    def _keep(piece: str) -> str:
        stash.append(piece)
        return f"\x00{len(stash) - 1}\x00"

    s = _INLINE_CODE_RE.sub(lambda m: _keep(f"<code>{esc(m.group(1))}</code>"), text or "")
    s = esc(s)
    s = _BOLD_RE.sub(lambda m: f"<b>{m.group(1) or m.group(2)}</b>", s)
    return re.sub("\x00(\\d+)\x00", lambda m: stash[int(m.group(1))], s)


def parse(text: str) -> list[Block]:
    blocks: list[Block] = []
    para: list[str] = []
    lines = (text or "").replace("\r\n", "\n").split("\n")

    def flush() -> None:
        if para:
            blocks.append(Block("p", "\n".join(para)))
            para.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _FENCE_RE.match(line)
        if fence:
            flush()
            code: list[str] = []
            i += 1
            while i < len(lines) and not _FENCE_RE.match(lines[i]) and lines[i].strip() != "```":
                code.append(lines[i])
                i += 1
            blocks.append(Block("code", "\n".join(code).rstrip(), lang=fence.group(1)))
            i += 1
            continue
        if not line.strip():
            flush()
        elif _RULE_RE.match(line):
            flush()
            blocks.append(Block("hr"))
        elif m := (_HEADING_RE.match(line) or _BOLD_LINE_RE.match(line)):
            flush()
            blocks.append(Block("h", m.group(1).strip().strip("*").strip()))
        elif m := _STEP_RE.match(line):
            flush()
            blocks.append(Block("step", m.group(2).strip(), num=int(m.group(1))))
        elif m := _BULLET_RE.match(line):
            flush()
            if blocks and blocks[-1].kind == "bullets":
                blocks[-1].items.append(m.group(1).strip())
            else:
                blocks.append(Block("bullets", items=[m.group(1).strip()]))
        elif m := _QUOTE_RE.match(line):
            flush()
            if blocks and blocks[-1].kind == "quote":
                blocks[-1].text += "\n" + m.group(1)
            else:
                blocks.append(Block("quote", m.group(1)))
        elif blocks and blocks[-1].kind in ("step", "bullets") and not para and line.startswith(("  ", "\t")):
            if blocks[-1].kind == "step":                 # an indented line continues the step / bullet above it
                blocks[-1].text += "\n" + line.strip()
            else:
                blocks[-1].items[-1] += "\n" + line.strip()
        else:
            para.append(line.strip())
        i += 1
    flush()
    while blocks and blocks[-1].kind == "hr":
        blocks.pop()
    return blocks


# ---- simple message (HTML) ---------------------------------------------------------------------------------------
def _block_html(b: Block) -> str:
    if b.kind == "h":
        return f"<b>{inline_html(b.text)}</b>"
    if b.kind == "step":
        return f"{keycap(b.num)} {inline_html(b.text)}"
    if b.kind == "bullets":
        return "\n".join(f"• {inline_html(x)}" for x in b.items)
    if b.kind == "quote":
        return f"<blockquote>{inline_html(b.text.strip())}</blockquote>"
    if b.kind == "code":
        return f"<pre>{esc(b.text)}</pre>"
    if b.kind == "hr":
        return ""
    return inline_html(b.text)


def _join_flow(blocks: list[Block]) -> str:
    """Blocks as one piece of HTML: a blank line between every part; the steps of one list stay on their own lines."""
    out: list[str] = []
    prev: Block | None = None
    for b in blocks:
        piece = _block_html(b)
        if not piece:
            prev = b
            continue
        if out:
            out.append("\n" if prev is not None and prev.kind == b.kind == "step" else "\n\n")
        out.append(piece)
        prev = b
    return "".join(out).strip()


def to_html(text: str) -> str:
    return _join_flow(parse(text))


# ---- rich message ------------------------------------------------------------------------------------------------
def _para(html_text: str) -> InputRichBlockParagraph:
    return InputRichBlockParagraph(text=to_rich(html_text) or "…")


def to_blocks(text: str) -> list[Any]:
    """Headings, tips and code are blocks of their own; the text between them (sentences, steps, bullets) is ONE
    paragraph with blank lines inside, because Telegram draws consecutive rich paragraphs with no gap between them."""
    out: list[Any] = []
    flow: list[Block] = []

    def flush() -> None:
        if flow:
            html = _join_flow(flow)
            if html:
                out.append(_para(html))
            flow.clear()

    for b in parse(text):
        if b.kind in ("p", "step", "bullets"):
            flow.append(b)
            continue
        flush()
        if b.kind == "h":
            out.append(InputRichBlockSectionHeading(text=to_rich(inline_html(b.text)) or "…", size=3))
        elif b.kind == "quote":
            out.append(InputRichBlockBlockQuotation(blocks=[_para(inline_html(b.text.strip()))]))
        elif b.kind == "code":
            out.append(InputRichBlockPreformatted(text=b.text or " ", language=b.lang or None))
        elif b.kind == "hr" and out and not isinstance(out[-1], InputRichBlockDivider):
            out.append(InputRichBlockDivider())
    flush()
    return out
