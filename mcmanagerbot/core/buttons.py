"""Editable inline-button appearance (label / colour / premium emoji icon)."""
from __future__ import annotations

from dataclasses import dataclass

from aiogram.types import InlineKeyboardButton

from ..db import Database
from .htmlutil import fill

STYLES: list[str | None] = [None, "primary", "success", "danger"]
STYLE_ICON = {None: "⚪️", "primary": "🔵", "success": "🟢", "danger": "🔴"}
STYLE_NAME = {None: "پیش‌فرض", "primary": "آبی", "success": "سبز", "danger": "قرمز"}


def next_style(cur: str | None) -> str | None:
    return STYLES[(STYLES.index(cur) + 1) % len(STYLES)] if cur in STYLES else None


@dataclass(frozen=True)
class BtnDef:
    key: str
    group: str
    title: str          # description for admin
    label: str          # default label
    style: str | None = None
    variables: dict[str, str] | None = None     # {placeholders} the label understands (shown copyable when editing)


GROUPS = {
    "nav": "🧭 ناوبری",
    "cats": "🗂 دسته‌بندی‌ها (بات / مهاجرت / تمپلیت)",
    "tickets": "📨 درخواست فیچر، گزارش باگ و پیام شخصی",
    "join": "📣 عضویت اجباری کانال",
    "pay_dn": "💝 دونیت",
    "pay_rq": "🧾 درخواست پرداخت (از گفتگو)",
}

_DEFS: list[BtnDef] = [
    BtnDef("back", "nav", "بازگشت به مرحله‌ی قبل", "🔙 بازگشت", "danger"),
    BtnDef("home", "nav", "منوی اصلی", "🏠 منوی اصلی", "danger"),
    BtnDef("cancel", "nav", "انصراف", "✖️ انصراف", "danger"),
    BtnDef("admin_panel", "nav", "ورود به پنل مدیریت (فقط ادمین؛ متغیر {count} = موارد منتظر)", "🛠 پنل مدیریت{count}",
           variables={"count": "تعداد موارد منتظر (مثل « (3)»)"}),
]

BTN_DEFS: dict[str, BtnDef] = {d.key: d for d in _DEFS}


def register(*defs: BtnDef) -> None:
    for d in defs:
        BTN_DEFS[d.key] = d


class Buttons:
    def __init__(self, db: Database):
        self.db = db
        # key -> (label, style, emoji_id)
        self._over: dict[str, tuple[str | None, str | None, str | None]] = {}

    async def load(self) -> None:
        rows = await self.db.fetchall("SELECT key, label, style, emoji_id FROM ui_buttons")
        self._over = {r["key"]: (r["label"], r["style"], r["emoji_id"]) for r in rows}

    # --- resolved values -------------------------------------------------
    def label(self, key: str) -> str:
        over = self._over.get(key)
        return (over[0] if over else None) or BTN_DEFS[key].label

    def style(self, key: str) -> str | None:
        # None = inherit default, "" = explicitly no colour
        over = self._over.get(key)
        if over is not None and over[1] is not None:
            return over[1] or None
        return BTN_DEFS[key].style

    def emoji(self, key: str) -> str | None:
        return self._over[key][2] if key in self._over else None

    def make(self, key: str, callback_data: str | None = None, url: str | None = None,
             **fmt: object) -> InlineKeyboardButton:
        return InlineKeyboardButton(
            text=fill(self.label(key), **fmt),
            callback_data=callback_data, url=url,
            style=self.style(key), icon_custom_emoji_id=self.emoji(key),
        )

    # --- editing ---------------------------------------------------------
    async def _upsert(self, key: str, **changes: object) -> None:
        label, style, emoji = self._over.get(key, (None, None, None))
        cur = {"label": label, "style": style, "emoji_id": emoji}
        cur.update(changes)
        await self.db.execute(
            "INSERT INTO ui_buttons(key, label, style, emoji_id) VALUES(?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET label=excluded.label, style=excluded.style, emoji_id=excluded.emoji_id",
            (key, cur["label"], cur["style"], cur["emoji_id"]),
        )
        self._over[key] = (cur["label"], cur["style"], cur["emoji_id"])

    async def set_label(self, key: str, label: str) -> None:
        await self._upsert(key, label=label)

    async def set_style(self, key: str, style: str | None) -> None:
        # an explicit override: store "" for "no colour" so it beats the default
        await self._upsert(key, style=style or "")

    async def set_emoji(self, key: str, emoji_id: str | None) -> None:
        await self._upsert(key, emoji_id=emoji_id)

    async def reset(self, key: str) -> None:
        await self.db.execute("DELETE FROM ui_buttons WHERE key=?", (key,))
        self._over.pop(key, None)

    def is_custom(self, key: str) -> bool:
        return key in self._over
