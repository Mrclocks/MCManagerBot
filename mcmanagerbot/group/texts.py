"""The messages and buttons members see in a group. All of them are editable in 🎨 appearance (premium emoji kept).

A line whose optional shortcode ({reason}, {duration}, {admin}) has no value is left out, so "📝 دلیل: {reason}" only
appears when a reason was given."""
from __future__ import annotations

import re

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..context import AppContext
from ..core.buttons import BtnDef, GROUPS as BTN_GROUPS, register as register_buttons
from ..core.htmlutil import Html, fill
from ..core.texts import GROUPS as TEXT_GROUPS, TextDef, register as register_texts

TEXT_GROUPS["group"] = "👥 مدیریت گروه"
BTN_GROUPS["group"] = "👥 مدیریت گروه"

P = {"username": "یوزرنیم (اگر نداشته باشد نام با لینک)", "mention": "نام با لینک به پروفایل",
     "first": "نام کوچک", "fullname": "نام کامل", "id": "آیدی عددی"}
U = UN = {"user": "کاربر (یوزرنیم؛ اگر نداشته باشد نام با لینک)", **P}
R = {"reason": "دلیل (اگر نوشته نشود، آن خط حذف می‌شود)"}
D = {"duration": "مدت (برای همیشه، آن خط حذف می‌شود)"}
A = {"admin": "مدیری که این کار را کرد (یوزرنیم؛ اگر نداشته باشد نام با لینک)"}

_DEFS = [
    TextDef("g_intro", "group", "پیام ورود ربات به گروه",
            "👋 <b>سلام!</b> از این به بعد مدیریت این گروه با من است.\n\n"
            "🛡 برای کار کامل، مرا <b>مدیر گروه</b> کنید و دسترسی‌های حذف پیام، محدود کردن اعضا و سنجاق را بدهید.\n"
            "📖 فهرست دستورها: /help"),
    TextDef("g_ban", "group", "مسدود شدن (بن)",
            "🚫 کاربر {user} از گروه <b>مسدود</b> شد.\n⏳ مدت: {duration}\n📝 دلیل: {reason}\n👮 توسط: {admin}", {**U, **D, **R, **A}),
    TextDef("g_mute", "group", "بی‌صدا شدن (میوت)",
            "🔇 کاربر {user} <b>بی‌صدا</b> شد.\n⏳ مدت: {duration}\n📝 دلیل: {reason}\n👮 توسط: {admin}", {**U, **D, **R, **A}),
    TextDef("g_kick", "group", "اخراج (کیک)",
            "👢 کاربر {user} از گروه <b>اخراج</b> شد.\n📝 دلیل: {reason}\n👮 توسط: {admin}", {**U, **R, **A}),
    TextDef("g_unban", "group", "رفع مسدودی",
            "♻️ کاربر {user} از مسدودی خارج شد و می‌تواند دوباره به گروه بیاید.", U),
    TextDef("g_unmute", "group", "رفع بی‌صدایی", "🔊 کاربر {user} دوباره می‌تواند پیام بدهد.", U),
    TextDef("g_kickme", "group", "خروج با /kickme", "👋 کاربر {user} گروه را ترک کرد. به سلامت!", U),
    TextDef("g_warn", "group", "اخطار",
            "⚠️ کاربر {user} <b>اخطار</b> گرفت ({count} از {limit})\n📝 دلیل: {reason}",
            {**U, "count": "شماره‌ی اخطار", "limit": "سقف اخطار", **R}),
    TextDef("g_warn_limit", "group", "رسیدن به سقف اخطار",
            "⛔️ کاربر {user} به سقف <b>{limit} اخطار</b> رسید و {action}.\n⏳ مدت: {duration}\n📝 دلیل: {reason}",
            {**U, "limit": "سقف اخطار", "action": "مجازات (مسدود شد / بی‌صدا شد / اخراج شد)", **D, **R}),
    TextDef("g_warn_removed", "group", "حذف اخطار با دکمه (زیر پیام اخطار اضافه می‌شود)",
            "✅ این اخطار توسط {admin} حذف شد.", A),
    TextDef("g_unpunished", "group", "رفع بن / میوت با دکمه (زیر پیام سقف اخطار اضافه می‌شود)",
            "🔓 محدودیت این کاربر توسط {admin} برداشته شد.", A),
    TextDef("g_report_again", "group", "گزارش تکراری یا پشت سر هم (فقط برای خود شخص)",
            "ℹ️ این پیام قبلاً گزارش شده یا کمی صبر کنید و دوباره گزارش دهید."),
    TextDef("g_unwarn", "group", "حذف آخرین اخطار (/unwarn)",
            "✅ آخرین اخطار {user} حذف شد ({count} از {limit}).", {**U, "count": "اخطارهای باقی‌مانده", "limit": "سقف"}),
    TextDef("g_resetwarns", "group", "صفر شدن اخطارها", "♻️ همه‌ی اخطارهای {user} پاک شد.", U),
    TextDef("g_no_warns", "group", "کاربر بدون اخطار", "✅ کاربر {user} هیچ اخطاری ندارد.", U),
    TextDef("g_flood", "group", "ضد فلود (ارسال پشت‌سرهم)",
            "🌊 کاربر {user} به خاطر ارسال پیام‌های پشت‌سرهم {action}.\n⏳ مدت: {duration}",
            {**U, "action": "مجازات", **D}),
    TextDef("g_bl_notice", "group", "پیام کلمه‌ی ممنوع حذف شد (بعد از یک دقیقه پاک می‌شود)",
            "🚫 کاربر {user}، پیام شما به‌دلیل داشتن <b>کلمه‌ی ممنوع</b> حذف شد.\n"
            "⚠️ دفعه‌ی {strike} از {limit}؛ با رسیدن به {limit} بار، {next}.",
            {**UN, "strike": "چندمین بار (اگر برخوردی تعیین نشده باشد، آن خط حذف می‌شود)", "limit": "تعداد مجاز",
             "next": "برخورد (اخطار می‌گیرید / بی‌صدا می‌شوید / …)"}),
    TextDef("g_blocklist", "group", "برخورد بعد از تکرار کلمه‌ی ممنوع (میوت / کیک / بن)",
            "🚫 کاربر {user} به خاطر تکرار کلمه‌ی ممنوع {action}.\n⏳ مدت: {duration}", {**UN, "action": "مجازات", **D}),
    TextDef("g_locked", "group", "پیام قفل‌شده حذف شد (بعد از یک دقیقه پاک می‌شود)",
            "⛔️ کاربر {user}، ارسال <b>{lock}</b> در این گروه مجاز نیست و پیام شما حذف شد.",
            {**UN, "lock": "نوع پیام (لینک، فوروارد، عکس…)"}),
    TextDef("g_newbie", "group", "محدودیت عضو جدید (بعد از یک دقیقه پاک می‌شود)",
            "⏳ کاربر {user}، شما عضو جدید هستید و تا <b>{duration}</b> دیگر فقط می‌توانید پیام متنی ساده بفرستید "
            "(بدون لینک، فوروارد و رسانه).", {**UN, "duration": "زمان باقی‌مانده"}),
    TextDef("g_approved", "group", "کاربر مورد اعتماد شد (/approve)",
            "✅ کاربر {user} <b>مورد اعتماد</b> شد و از قفل‌ها، کلمات ممنوع، ضد فلود و محدودیت عضو جدید معاف است.", U),
    TextDef("g_unapproved", "group", "کاربر دیگر مورد اعتماد نیست (/unapprove)",
            "♻️ کاربر {user} دیگر مورد اعتماد نیست و مثل بقیه‌ی اعضا بررسی می‌شود.", U),
    TextDef("g_bots_locked", "group", "افزودن ربات قفل است", "🤖 افزودن ربات در این گروه مجاز نیست؛ ربات حذف شد."),
    TextDef("g_captcha", "group", "کپچای عضو جدید",
            "🤖 کاربر {user}، برای اینکه بتوانی در گروه پیام بدهی، تا <b>{duration}</b> دیگر جواب درست را از "
            "دکمه‌های زیر انتخاب کن؛ وگرنه از گروه حذف می‌شوی.\n🔢 <b>{question}</b>",
            {**U, "duration": "مهلت", "question": "سؤال (مثلاً ۳ + ۴ = ؟)"}),
    TextDef("g_report", "group", "گزارش پیام به مدیران (/report و @admin)",
            "🚨 پیام کاربر {user} به <b>مدیران گروه</b> گزارش شد.", U),
    TextDef("g_rules_head", "group", "تیتر قوانین (/rules)", "📜 <b>قوانین {chatname}</b>", {"chatname": "نام گروه"}),
    TextDef("g_no_rules", "group", "قوانینی ثبت نشده",
            "ℹ️ هنوز قانونی برای این گروه ثبت نشده است."),
    TextDef("g_purged", "group", "پایان پاکسازی (/purge)", "🧹 <b>{count}</b> پیام پاک شد.", {"count": "تعداد"}),
    TextDef("g_admins_only", "group", "دستور فقط برای مدیران", "⛔️ این دستور فقط برای <b>مدیران گروه</b> است."),
    TextDef("g_need_right", "group", "مدیر بدون دسترسی لازم",
            "⛔️ برای این کار به دسترسی «{right}» در تلگرام نیاز دارید.", {"right": "نام دسترسی"}),
    TextDef("g_promoted", "group", "کاربر مدیر محدود شد (/promote)",
            "🛡 کاربر {user} <b>مدیر گروه</b> شد.\nدسترسی‌ها: {perms}", {**U, "perms": "دسترسی‌های داده‌شده"}),
    TextDef("g_demoted", "group", "کاربر دیگر مدیر نیست (/demote)", "♻️ کاربر {user} دیگر مدیر گروه نیست.", U),
    TextDef("g_limited", "group", "مدیر محدود دستور غیرمجاز زد",
            "⛔️ دسترسی مدیریتی شما محدود است و این دستور را ندارید."),
    TextDef("g_bot_right", "group", "ربات دسترسی لازم را ندارد",
            "⚠️ ربات دسترسی «{right}» را ندارد. لطفاً در تنظیمات مدیران گروه این دسترسی را به ربات بدهید.",
            {"right": "نام دسترسی"}),
    TextDef("g_protected", "group", "تلاش برای محدود کردن مدیر",
            "🛡 کاربر {user} مدیر گروه است و نمی‌توان او را محدود کرد.", U),
    TextDef("g_settings_link", "group", "دکمه‌ی تنظیمات در گروه (/admin برای مدیران ربات)",
            "⚙️ تنظیمات این گروه در پیوی ربات باز می‌شود 👇"),
]
register_texts(*_DEFS)
TEXT_DEFS_GROUP = tuple(_DEFS)

register_buttons(
    BtnDef("g_unwarn", "group", "زیر پیام اخطار: حذف اخطار (فقط مدیران)", "❌ حذف اخطار", "danger"),
    BtnDef("g_unpunish", "group", "زیر پیام سقف اخطار: رفع بن / میوت (فقط مدیران)", "🔓 رفع محدودیت", "success"),
    BtnDef("g_settings", "group", "باز کردن تنظیمات گروه در پیوی", "⚙️ تنظیمات گروه", "primary"),
)

OPTIONAL = ("reason", "duration", "admin", "strike")
# the action at the blocklist limit, as the member is told in advance
NEXT = {"warn": "یک اخطار می‌گیرید", "mute": "بی‌صدا می‌شوید", "kick": "از گروه اخراج می‌شوید",
        "ban": "از گروه مسدود می‌شوید"}
ACTION = {"ban": "از گروه مسدود شد", "mute": "بی‌صدا شد", "kick": "از گروه اخراج شد"}


def gtext(ctx: AppContext, key: str, who=None, **values: object) -> str:
    """A group text with its values; lines whose optional value is empty are dropped. Values ending in _html or
    given as Html are put in as HTML (mentions), everything else is escaped. `who` (a Target): the person the text
    is about, for {user} {username} {mention} {first} {fullname} {id}."""
    if who is not None:
        person = who.values()
        person["user"] = person["username"]              # one way everywhere: @username, else the linked name
        values = {**person, **values}
    lines = []
    for line in ctx.texts.raw(key).split("\n"):
        names = re.findall(r"\{(\w+)\}|‹(\w+)›", line)
        names = {a or b for a, b in names}
        if any(n in OPTIONAL and not values.get(n) for n in names):
            continue
        lines.append(line)
    from .common import rtl
    return rtl(fill("\n".join(lines), **{k: ("" if v is None else v) for k, v in values.items()}))


def html(value: str) -> Html:
    return Html(value)
