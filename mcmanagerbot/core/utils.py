from __future__ import annotations

import math

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫٬،", "01234567890123456789.,,")


def ascii_digits(s: str) -> str:
    return s.translate(_DIGITS)


def parse_number(s: str | None) -> float | None:
    """'۱۲٫۵' / '12,5' / '12.5' / '0,125' -> float; None if not a finite positive-or-zero number."""
    if not s:
        return None
    t = ascii_digits(s.strip()).replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v >= 0 and math.isfinite(v) else None


def fmt_num(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def fmt_usd(x: float) -> str:
    return f"{fmt_num(x)}$"
