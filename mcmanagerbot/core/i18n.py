"""Languages. The current language of an update lives in a context variable (set by the middleware), so
`ctx.texts.get(...)` and `ctx.buttons.make(...)` automatically speak the language of the user being served.
Code that writes to ANOTHER user (notifications, admin replies) wraps the section with `ctx.speak(user_id)`."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

LANGS = {"fa": "🇮🇷 فارسی", "en": "🇬🇧 English"}
DEFAULT_LANG = "fa"

_current: ContextVar[str] = ContextVar("lang", default=DEFAULT_LANG)


def current() -> str:
    return _current.get()


@contextmanager
def lang_ctx(lang: str | None):
    token = _current.set(lang if lang in LANGS else DEFAULT_LANG)
    try:
        yield
    finally:
        _current.reset(token)


def detect(language_code: str | None) -> str:
    """Best guess from Telegram's language_code, used only for texts shown BEFORE the user picks a language."""
    return "en" if (language_code or "").lower().startswith("en") else DEFAULT_LANG


def norm(lang: str | None) -> str:
    return lang if lang in LANGS else DEFAULT_LANG


# Small strings that are assembled in code (not editable texts)
MISC = {
    "fa": {
        "order_line": "#{id} • {days} روز • {total}$ • {status}",
        "until": " (تا {end})",
        "continue_pay": "💳 ادامه‌ی پرداخت سفارش #{id}",
        "discount_line": "\n🏷 تخفیف: {pct}٪",
        "option_gone": "این گزینه دیگر موجود نیست.",
        "change_up": "{n} روز افزایش داده",
        "change_down": "{n} روز کاهش داده",
        "note_line": "\n📝 بابت: {note}",
    },
    "en": {
        "order_line": "#{id} • {days} days • {total}$ • {status}",
        "until": " (until {end})",
        "continue_pay": "💳 Continue payment for order #{id}",
        "discount_line": "\n🏷 Discount: {pct}%",
        "option_gone": "This option is no longer available.",
        "change_up": "increased by {n} day(s)",
        "change_down": "decreased by {n} day(s)",
        "note_line": "\n📝 For: {note}",
    },
}
LANG_BUTTON = "🌐 Language / زبان"


def tr(key: str, lang: str | None = None, **values: object) -> str:
    return MISC[lang or current()][key].format(**values)
