"""Gregorian -> Jalali (Persian) date formatting, no dependencies."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo


def g2j(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    if gy > 1600:
        jy, gy = 979, gy - 1600
    else:
        jy, gy = 0, gy - 621
    gy2 = gy + 1 if gm > 2 else gy
    days = 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400 - 80 + gd + g_d_m[gm - 1]
    jy += 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm, jd = 1 + days // 31, 1 + days % 31
    else:
        jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
    return jy, jm, jd


def fmt(ts: int | float, tz: ZoneInfo, with_time: bool = True, lang: str = "fa") -> str:
    """Persian calendar by default; lang="en" gives an ISO-style Gregorian date."""
    d = datetime.fromtimestamp(ts, tz)
    if lang == "en":
        return f"{d:%Y-%m-%d %H:%M}" if with_time else f"{d:%Y-%m-%d}"
    jy, jm, jd = g2j(d.year, d.month, d.day)
    out = f"{jy}/{jm:02d}/{jd:02d}"
    return f"{out} {d:%H:%M}" if with_time else out
