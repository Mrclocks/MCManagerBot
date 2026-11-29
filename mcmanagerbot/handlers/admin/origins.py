"""Where a screen was opened from, carried in its callback data so its back button can return there.

An origin is a chain of short tokens joined by "_": the first token is the screen this one was opened from, the
rest is that screen's own origin (so going back twice still lands in the right place). Tokens:
    L<kind><cat><group><from><page>  a conversation queue      u<id>  a user's profile
    l<group><from><page>             a payment list            t<id>  a conversation
    p<id>                            a payment                 s      the user search
    c                                a card / notice in the chat
    i<page>                          the 📥 "waiting for you" inbox
Telegram limits callback data to 64 bytes; when a chain would not fit, its oldest tokens are dropped.
"""
from __future__ import annotations

CALLBACK_LIMIT = 64


def chain(token: str, rest: str = "") -> str:
    return f"{token}_{rest}" if rest else token


def split(origin: str) -> tuple[str, str]:
    """('first token', 'the rest of the chain')."""
    first, _, rest = (origin or "").partition("_")
    return first, rest


def fit(prefix: str, origin: str) -> str:
    """`prefix` + ':' + origin, dropping the oldest tokens until it fits in a callback."""
    while origin and len(f"{prefix}:{origin}".encode()) > CALLBACK_LIMIT:
        origin = origin.rpartition("_")[0]
    return f"{prefix}:{origin}" if origin else prefix


def of(data: str, default: str = "c") -> str:
    """The origin part of `<prefix>:<action>:<id>:<origin>` callback data."""
    parts = data.split(":")
    return parts[3] if len(parts) > 3 else default
