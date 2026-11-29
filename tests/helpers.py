"""Small helpers shared by the tests."""
from __future__ import annotations

import re

from aiogram.dispatcher.event.bases import UNHANDLED

PERSIAN = re.compile("[؀-ۿ]")


def flat(rows):
    return [b for r in rows for b in r]


def calls(h, name):
    return [d for n, d in h.session.calls if n == name]


def sent_to(h, chat):
    return [d for n, d in h.session.calls if n in ("SendMessage", "EditMessageText") and d.get("chat_id") == chat]


def keyboards(calls_, since=0):
    out = []
    for _, d in calls_[since:]:
        rm = d.get("reply_markup")
        if rm:
            out += [b for row in rm["inline_keyboard"] for b in row]
    return out


def buttons(h):
    """[(text, callback/url, style)] of the last screen."""
    return flat(h.screen()[1])


def callbacks(h):
    return [b[1] for b in buttons(h)]


def button(h, callback):
    """The (text, callback, style) of the button with this callback on the last screen."""
    for b in buttons(h):
        if b[1] == callback:
            return b
    raise AssertionError(f"no button {callback!r} in {callbacks(h)}")


def back_of(h):
    """Callback of the back button on the last screen (a "cancel" counts when there is no back)."""
    for marks in (("🔙", "↩️"), ("✖️",)):
        for text, cb, _style in buttons(h):
            if text.startswith(marks) and cb != "adm:noop":
                return cb
    raise AssertionError(f"no back button in {buttons(h)}")


async def crawl(h, uid, seeds, skip, limit=700):
    """Press every button reachable from `seeds`; each must have a handler."""
    seen, queue, pressed = set(), list(seeds), 0
    while queue and pressed < limit:
        cb = queue.pop(0)
        if cb in seen or skip.search(cb):
            continue
        seen.add(cb)
        since = len(h.session.calls)
        res = await h.press(cb, uid=uid)
        pressed += 1
        assert res is not UNHANDLED, f"button {cb!r} has no handler"
        for b in keyboards(h.session.calls, since):
            if b.get("callback_data") and b["callback_data"] not in seen:
                queue.append(b["callback_data"])
    return seen


def prompt_text(h):
    """Text of the last message that has buttons (an input prompt), skipping the plain preview sent under it."""
    for n, d in reversed(h.session.calls):
        if n in ("SendMessage", "EditMessageText") and d.get("reply_markup"):
            return d.get("text", "")
    return ""


def deleted(h):
    """Message ids the bot deleted."""
    out = []
    for n, d in h.session.calls:
        if n == "DeleteMessage":
            out.append(d.get("message_id"))
        elif n == "DeleteMessages":
            out += d.get("message_ids", [])
    return out
