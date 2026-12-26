"""🚫 The blocklist: words nobody (but the group's admins) may write."""
from __future__ import annotations

import re
from functools import lru_cache
from typing import TYPE_CHECKING

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from ..core.htmlutil import esc
from ..core.utils import ascii_digits
from .common import (MODE_FA, PREFIX, contains_word, groups, human_duration, normalize, notice, parse_duration, reply,
                     reply_list, require)

if TYPE_CHECKING:
    from ..context import AppContext

router = Router(name="group-blocklist")
BL_MODES = ("delete", "warn", "mute", "kick", "ban")


def split_words(text: str | None) -> list[str]:
    out = []
    for w in re.split(r"[\n,،]+", text or ""):
        w = normalize(w)[:100]
        if w and w not in out:
            out.append(w)
    return out[:200]


async def add_words(ctx: "AppContext", chat_id: int, words: list[str]) -> int:
    before = await ctx.db.scalar("SELECT COUNT(*) FROM group_blocklist WHERE chat_id=?", (chat_id,), 0)
    await ctx.db.batch([("INSERT OR IGNORE INTO group_blocklist(chat_id, word) VALUES(?,?)", (chat_id, w))
                        for w in words])
    groups(ctx).changed(chat_id)
    return await ctx.db.scalar("SELECT COUNT(*) FROM group_blocklist WHERE chat_id=?", (chat_id,), 0) - before


async def remove_words(ctx: "AppContext", chat_id: int, words: list[str]) -> int:
    n = 0
    for w in words:
        n += await ctx.db.rowcount("DELETE FROM group_blocklist WHERE chat_id=? AND word=?", (chat_id, w))
    groups(ctx).changed(chat_id)
    return n


@router.message(Command("addblocklist", "addblacklist", prefix=PREFIX))
async def cmd_addbl(msg: Message, ctx: "AppContext", command: CommandObject) -> None:
    if not await require(msg, "can_delete_messages"):
        return
    words = split_words(command.args)
    if not words:
        await notice(msg, "⚠️ مثال: <code>/addblocklist کلمه۱، کلمه۲</code> (با ویرگول یا خط جدید جدا کنید)")
        return
    n = await add_words(ctx, msg.chat.id, words)
    await reply(msg, f"✅ {n} کلمه به فهرست ممنوع اضافه شد.")


@router.message(Command("rmblocklist", "unblocklist", "rmblacklist", prefix=PREFIX))
async def cmd_rmbl(msg: Message, ctx: "AppContext", command: CommandObject) -> None:
    if not await require(msg, "can_delete_messages"):
        return
    n = await remove_words(ctx, msg.chat.id, split_words(command.args))
    await reply(msg, f"✅ {n} کلمه از فهرست ممنوع حذف شد." if n else "⚠️ این کلمه‌ها در فهرست نبودند.")


@router.message(Command("blocklist", "blacklist", prefix=PREFIX))
async def cmd_bl(msg: Message, ctx: "AppContext") -> None:
    if not await require(msg):                      # the list itself is offensive: admins only
        return
    rows = await ctx.db.fetchall("SELECT word FROM group_blocklist WHERE chat_id=? ORDER BY word", (msg.chat.id,))
    if not rows:
        await reply(msg, "ℹ️ فهرست کلمات ممنوع خالی است. <code>/addblocklist کلمه</code>")
        return
    await reply_list(msg, f"🚫 <b>کلمات ممنوع</b> ({len(rows)}) — برخورد: "
                          f"{describe_mode(await groups(ctx).conf(msg.chat.id))}",
                     [f"<tg-spoiler>{esc(r['word'])}</tg-spoiler>" for r in rows], sep="، ")


def describe_mode(conf: dict) -> str:
    """What happens to someone who writes a banned word, in one line."""
    mode = conf["blocklist_mode"]
    if mode == "delete":
        return "فقط حذف پیام"
    extra = f" ({human_duration(conf['bl_time'])})" if mode in ("mute", "ban") and conf["bl_time"] else ""
    return f"حذف پیام؛ با {conf['bl_strikes']} بار تکرار در ۲۴ ساعت ← {MODE_FA[mode]}{extra}"


@router.message(Command("blocklistmode", "blacklistmode", prefix=PREFIX))
async def cmd_blmode(msg: Message, ctx: "AppContext", command: CommandObject) -> None:
    """/blocklistmode warn 3 · /blocklistmode mute 3 1d · /blocklistmode delete"""
    if not await require(msg, "can_restrict_members"):
        return
    g = groups(ctx)
    parts = ascii_digits((command.args or "").strip().lower()).split()
    mode = parts[0] if parts else ""
    values: dict = {}
    for p in parts[1:]:
        if p.isdecimal() and 1 <= int(p) <= 10:
            values["bl_strikes"] = int(p)
        elif (secs := parse_duration(p)) is not None:
            values["bl_time"] = secs
        elif p in ("0", "forever", "همیشه"):
            values["bl_time"] = 0
        else:
            mode = ""
    if mode not in BL_MODES:
        await reply(msg, f"🚫 برخورد فعلی با کلمات ممنوع: <b>{describe_mode(await g.conf(msg.chat.id))}</b>\n"
                         "تغییر: <code>/blocklistmode warn 3</code> (بار سوم اخطار) · <code>/blocklistmode mute 3 1d</code> · "
                         "<code>kick</code> · <code>ban</code> · <code>delete</code> (فقط حذف)\n"
                         "پیام در همه‌ی حالت‌ها حذف می‌شود و شمارش بعد از ۲۴ ساعت بی‌تخلفی از نو شروع می‌شود.")
        return
    await g.set(msg.chat.id, blocklist_mode=mode, **values)
    await reply(msg, f"✅ برخورد با کلمات ممنوع: <b>{describe_mode(await g.conf(msg.chat.id))}</b>")


_PUNCT = re.compile(r"[^\w\s]|_")
_REPEAT = re.compile(r"(\w)\1+")


def squeeze(text: str, collapse: bool = True) -> str:
    """A harder-to-dodge form for the blocklist: punctuation as spaces, a letter written several times once
    (کیرررر -> کیر), and letters written one by one joined again (ک ی ر / ک.ی.ر -> کیر)."""
    text = _PUNCT.sub(" ", text)
    words = (_REPEAT.sub(r"\1", text) if collapse else text).split()
    out: list[str] = []
    run: list[str] = []
    for w in words + [""]:
        if len(w) == 1:
            run.append(w)
            continue
        if len(run) >= 3:
            out.append("".join(run))
        else:
            out += run
        run = []
        if w:
            out.append(w)
    return " ".join(out)


@lru_cache(maxsize=256)
def _prepared(words: tuple[str, ...]) -> tuple[list, list]:
    """(each word with its forms, one pattern of all forms per spelling of the text): a group's list is prepared once,
    not again for every message."""
    out: list[tuple[str, list[tuple[int, str]]]] = []
    every: list[set[str]] = [set(), set(), set()]         # as written, squeezed, squeezed without collapsing letters
    for word in words:
        w = normalize(word)
        # a word that itself has a doubled letter is only matched without collapsing letters (so "ass" ≠ "as")
        collapse = _REPEAT.search(w) is None
        f = squeeze(w, collapse)
        kind = 1 if collapse else 2
        forms = [(k, x) for k, x in ((0, w), (kind, f), (kind, f.replace(" ", ""))) if x]     # کس کش: also کسکش
        for k, x in forms:
            every[k].add(x)
        out.append((word, forms))
    return out, [re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, sorted(xs)))})(?!\w)") if xs else None for xs in every]


def blocked_in(words: list[str], text: str) -> str | None:
    """The first blocklisted word in `text`, matched as a whole word; spelling tricks don't help."""
    prepared, patterns = _prepared(tuple(words))
    norm = normalize(text)
    seen = (norm, squeeze(norm), squeeze(norm, collapse=False))
    if not any(p is not None and p.search(s) for p, s in zip(patterns, seen)):
        return None                                       # nearly every message ends here
    for word, forms in prepared:
        if any(contains_word(x, seen[k]) for k, x in forms):
            return word
    return None


async def blocked_word(ctx: "AppContext", chat_id: int, text: str) -> str | None:
    return blocked_in(await groups(ctx).words(chat_id), text)
