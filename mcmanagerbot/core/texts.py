"""Editable bot texts. Defaults live in code; admin overrides live in the DB."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..db import Database
from .htmlutil import fill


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
            "برای درخواست فیچر و گزارش باگ ابتدا دسته‌بندی (بات، مهاجرت یا تمپلیت) را انتخاب کنید تا پیام شما به بخش درست برسد."),
    TextDef("menu_title", "general", "عنوان زیرمنوها", "یکی از گزینه‌ها را انتخاب کنید:"),
    TextDef("maintenance", "general", "پیام حالت تعمیر",
            "🛠 ربات در حال بروزرسانی است. لطفاً کمی بعد دوباره تلاش کنید."),
    TextDef("banned", "general", "پیام کاربر مسدود", "⛔️ دسترسی شما به این ربات محدود شده است."),
    TextDef("menu_gone", "general", "هشدار «این گزینه دیگر موجود نیست»", "این گزینه دیگر موجود نیست."),
    TextDef("unknown", "general", "پیام نامفهوم", "متوجه نشدم. لطفاً از دکمه‌های منو استفاده کنید 👇"),
    TextDef("my_tickets_title", "general", "صفحه‌ی «پیام‌های من» (انتخاب بخش)",
            "📨 <b>پیام‌های من</b>\nهمه‌ی گفتگوهای شما اینجاست؛ بخش را انتخاب کنید:"),
    TextDef("my_tickets_empty", "general", "«پیام‌های من» خالی",
            "هنوز پیامی نفرستاده‌اید. از منوی اصلی یکی از بخش‌ها را انتخاب کنید."),
    TextDef("mine_kind", "general", "«پیام‌های من» — انتخاب دسته‌بندی",
            "<b>{kind}</b>\nدسته‌بندی را انتخاب کنید:", {"kind": "نام بخش"}),
    TextDef("mine_list", "general", "«پیام‌های من» — فهرست گفتگوها",
            "<b>{kind} — {category}</b>\n{count} گفتگو:", {"kind": "نام بخش", "category": "دسته‌بندی", "count": "تعداد"}),
    TextDef("mine_list_empty", "general", "«پیام‌های من» — دسته‌ی خالی",
            "هنوز گفتگویی در این دسته ندارید."),
]

TEXT_DEFS: dict[str, TextDef] = {d.key: d for d in _DEFS}


def register(*defs: TextDef) -> None:
    for d in defs:
        TEXT_DEFS[d.key] = d


class Texts:
    """Defaults live in code (TextDef); admin overrides live in the DB."""

    def __init__(self, db: Database):
        self.db = db
        self._over: dict[str, str] = {}

    async def load(self) -> None:
        rows = await self.db.fetchall("SELECT key, value FROM texts")
        self._over = {r["key"]: r["value"] for r in rows}

    def raw(self, key: str) -> str:
        return self._over.get(key) or TEXT_DEFS[key].default

    def is_custom(self, key: str) -> bool:
        return key in self._over

    def get(self, key: str, **vars_: object) -> str:
        return fill(self.raw(key), **vars_)

    def _split(self, key: str) -> tuple[str, str, str]:
        """(title line, newlines between, description): the heading and the description are edited separately."""
        head, nl, rest = self.raw(key).partition("\n")
        body = rest.lstrip("\n")
        return head, (nl + rest[:len(rest) - len(body)]) if nl else "", body

    def parts(self, key: str) -> tuple[str, str]:
        head, _, body = self._split(key)
        return head, body

    async def set_part(self, key: str, part: str, html_value: str) -> None:
        """Replace only the title line (`head`) or only the description (`body`)."""
        head, sep, body = self._split(key)
        html_value = html_value.strip()
        sep = sep or "\n\n"
        if part == "head":
            await self.set(key, html_value + (sep + body if body else ""))
        else:
            await self.set(key, head + sep + html_value)

    async def set(self, key: str, html_value: str) -> None:
        await self.db.execute("INSERT INTO texts(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                              (key, html_value))
        self._over[key] = html_value

    async def reset(self, key: str) -> None:
        await self.db.execute("DELETE FROM texts WHERE key=?", (key,))
        self._over.pop(key, None)
