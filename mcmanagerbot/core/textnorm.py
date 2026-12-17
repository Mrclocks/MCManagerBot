"""Shared Persian/Arabic text normalization for search and doc retrieval."""
from __future__ import annotations

import re

from .htmlutil import plain

_ARABIC = str.maketrans({"ي": "ی", "ك": "ک", "\u200c": " ", "ـ": "", "أ": "ا", "إ": "ا", "ة": "ه"})


def norm(text: str) -> str:
    text = plain(text or "").translate(_ARABIC).casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text)).strip()
