from __future__ import annotations

import math
import re

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫٬،", "01234567890123456789.,,")


def ascii_digits(s: str) -> str:
    return s.translate(_DIGITS)


_GROUPED = re.compile(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?")


def parse_number(s: str | None) -> float | None:
    """'۱۲٫۵' / '12,5' / '12.5' / '0,125' -> float; None if not a finite positive-or-zero number.
    A comma (or ٬) before exactly three digits groups thousands: '1,500' and '۱٬۵۰۰' are 1500, '1,500.5' is 1500.5."""
    if not s:
        return None
    t = ascii_digits(s.strip())
    t = t.replace(",", "" if _GROUPED.fullmatch(t) else ".")
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v >= 0 and math.isfinite(v) else None


def fmt_num(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def fmt_usd(x: float) -> str:
    return f"{fmt_num(x)}$"
