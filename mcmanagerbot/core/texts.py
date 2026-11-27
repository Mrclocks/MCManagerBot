"""Editable bot texts. Defaults live in code; admin overrides live in the DB."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..db import Database
from . import i18n
from .htmlutil import fill
from .i18n_en import TEXT_EN


@dataclass(frozen=True)
class TextDef:
    key: str
    group: str
    title: str
    default: str
    variables: dict[str, str] = field(default_factory=dict)


GROUPS = {
    "general": "🏠 عمومی",
    "join": "📣 عضویت اجباری کانال",
    "feature": "💡 درخواست فیچر",
    "bug": "🐞 گزارش باگ",
    "pm": "✉️ پیام شخصی",
    "tickets": "📨 پیام‌های مشترک گفتگوها",
    "pay_dn": "💝 دونیت",
    "pay_rq": "🧾 درخواست پرداخت (از گفتگو)",
}

_DEFS: list[TextDef] = [
    TextDef("start", "general", "پیام خوش‌آمد و توضیح منوی اصلی (/start)",
            "سلام <b>{name}</b> 👋\nبه ربات پشتیبانی <b>MrClock</b> خوش آمدید.\n\n"
            "💡 <b>درخواست فیچر:</b> ایده یا قابلیت جدیدی که می‌خواهید\n"
            "🐞 <b>گزارش باگ:</b> مشکلی که دیده‌اید\n"
            "✉️ <b>پیام شخصی:</b> گفتگوی مستقیم با MrClock\n"
            "💝 <b>دونیت:</b> حمایت از پروژه\n\n"
            "یکی از گزینه‌های زیر را انتخاب کنید:",
            {"name": "نام کاربر"}),
    TextDef("help", "general", "راهنمای ربات (/help)",
            "❓ <b>راهنما</b>\n\n"
            "💡 <b>درخواست فیچر:</b> /feature\n"
            "🐞 <b>گزارش باگ:</b> /bug\n"
            "✉️ <b>پیام شخصی:</b> /pm\n"
            "💝 <b>دونیت:</b> /donate\n"
            "📨 <b>پیام‌های من:</b> /mytickets — وضعیت درخواست‌ها و گفتگوهای شما\n"
            "🏠 <b>منوی اصلی:</b> /start\n"
            "✖️ <b>لغو عملیات:</b> /cancel\n\n"
            "برای هر درخواست ابتدا دسته‌بندی (بات، مهاجرت یا تمپلیت) را انتخاب کنید تا پیام شما به بخش درست برسد."),
    TextDef("menu_title", "general", "عنوان زیرمنوها", "یکی از گزینه‌ها را انتخاب کنید:"),
    TextDef("maintenance", "general", "پیام حالت تعمیر",
            "🛠 ربات در حال بروزرسانی است. لطفاً کمی بعد دوباره تلاش کنید."),
    TextDef("banned", "general", "پیام کاربر مسدود", "⛔️ دسترسی شما به این ربات محدود شده است."),
    TextDef("unknown", "general", "پیام نامفهوم", "متوجه نشدم. لطفاً از دکمه‌های منو استفاده کنید 👇"),
    TextDef("my_tickets_title", "general", "عنوان «پیام‌های من» (/mytickets)",
            "📨 <b>پیام‌ها و درخواست‌های شما</b> (۱۰ مورد آخر):"),
    TextDef("my_tickets_empty", "general", "«پیام‌های من» خالی",
            "هنوز پیامی نفرستاده‌اید. از منوی اصلی یکی از بخش‌ها را انتخاب کنید."),
]

TEXT_DEFS: dict[str, TextDef] = {d.key: d for d in _DEFS}


def register(*defs: TextDef) -> None:
    for d in defs:
        TEXT_DEFS[d.key] = d


class Texts:
    """Defaults live in code (Persian in the TextDef, English in i18n_en); admin overrides live in the DB per language."""

    def __init__(self, db: Database):
        self.db = db
        self._over: dict[tuple[str, str], str] = {}

    async def load(self) -> None:
        rows = await self.db.fetchall("SELECT key, lang, value FROM texts")
        self._over = {(r["key"], r["lang"]): r["value"] for r in rows}

    def default(self, key: str, lang: str) -> str:
        if lang == "en":
            return TEXT_EN.get(key) or TEXT_DEFS[key].default
        return TEXT_DEFS[key].default

    def raw(self, key: str, lang: str | None = None) -> str:
        lang = lang or i18n.current()
        return self._over.get((key, lang)) or self.default(key, lang)

    def is_custom(self, key: str, lang: str | None = None) -> bool:
        if lang is None:
            return any((key, lg) in self._over for lg in i18n.LANGS)
        return (key, lang) in self._over

    def get(self, key: str, lang: str | None = None, **vars_: object) -> str:
        return fill(self.raw(key, lang), **vars_)

    async def set(self, key: str, html_value: str, lang: str = "fa") -> None:
        await self.db.execute(
            "INSERT INTO texts(key, lang, value) VALUES(?, ?, ?) ON CONFLICT(key, lang) DO UPDATE SET value=excluded.value",
            (key, lang, html_value),
        )
        self._over[(key, lang)] = html_value

    async def reset(self, key: str, lang: str = "fa") -> None:
        await self.db.execute("DELETE FROM texts WHERE key=? AND lang=?", (key, lang))
        self._over.pop((key, lang), None)
