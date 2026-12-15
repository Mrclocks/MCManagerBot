"""Texts and buttons of the conversation sections (feature request, bug report, personal message), the three
categories every conversation belongs to, and the forced channel membership screen. Every stage of every section
has its own text, so each one can be edited separately from the admin panel."""
from __future__ import annotations

from .buttons import BtnDef, register as register_btn
from .texts import TextDef, register as register_text

KINDS = ("feature", "bug", "pm")
CATEGORIES = ("bot", "migration", "template")
# personal messages have no category picker: they are all stored under this one
PM_CATEGORY = "general"


def has_categories(kind: str) -> bool:
    return kind != "pm"

V_TID = {"ticket_id": "شماره‌ی پیام"}
V_CAT = {"category": "دسته‌بندی انتخاب‌شده"}

# stage -> (admin title, variables)
STAGES = {
    "intro": ("توضیح بخش و انتخاب دسته‌بندی", {}),
    "prompt": ("درخواست نوشتن پیام (بعد از انتخاب دسته)", V_CAT),
    "sent": ("پیام ثبت شد", {**V_TID, **V_CAT}),
    "open": ("گفتگوی باز در همین دسته", {**V_TID, **V_CAT}),
    "reply": ("اعلان پاسخ مدیریت (تیتر؛ زیرش پیش‌نمایش پاسخ می‌آید)", {**V_TID, **V_CAT}),
    "closed": ("حل شد و بسته شد", V_TID),
    "rejected": ("رد شد", {**V_TID, "reason": "دلیل رد"}),
    "duplicate": ("تکراری است", {**V_TID, "dup_id": "شماره‌ی مورد اصلی"}),
    "too_many": ("تعداد موارد باز زیاد است", {"count": "تعداد موارد باز"}),
    "off": ("بخش غیرفعال است", {}),
}

# kind -> stage -> default text. "open" exists only for personal messages (they continue one conversation per category);
# feature requests and bug reports open a new item every time.
DEFAULTS: dict[str, dict[str, str]] = {
    "feature": {
        "intro": ("💡 <b>درخواست فیچر</b>\n"
                  "\n"
                  "ایده یا قابلیتی که دوست دارید اضافه شود را برای ما بفرستید.\n"
                  "ابتدا مشخص کنید درخواست شما مربوط به کدام بخش است:"),
        "prompt": ("💡 <b>درخواست فیچر</b> — دسته: <b>{category}</b>\n"
                   "\n"
                   "درخواست خود را با جزئیات کامل بنویسید (متن، عکس، فایل یا ویس)."),
        "sent": ("✅ درخواست فیچر شما ثبت شد (#{ticket_id} — {category}).\n"
                 "پاسخ همین‌جا ارسال می‌شود. اگر توضیح بیشتری دارید، همین حالا بفرستید."),
        "reply": "📩 <b>پاسخ درخواست فیچر</b> — #{ticket_id} ({category})",
        "closed": "✅ درخواست فیچر #{ticket_id} <b>انجام شد</b> و بسته شد.",
        "rejected": "❌ درخواست فیچر #{ticket_id} رد شد.\nدلیل: {reason}",
        "duplicate": "🔁 درخواست فیچر #{ticket_id} قبلاً ثبت شده و در #{dup_id} پیگیری می‌شود. ممنون از پیشنهادتان!",
        "too_many": "⚠️ شما {count} درخواست فیچر باز دارید؛ لطفاً تا پاسخ آن‌ها صبر کنید.",
        "off": "⏳ ثبت درخواست فیچر فعلاً غیرفعال است.",
    },
    "bug": {
        "intro": ("🐞 <b>گزارش باگ</b>\n"
                  "\n"
                  "مشکلی دیده‌اید؟ گزارش دقیق شما به رفع سریع‌تر آن کمک می‌کند.\n"
                  "ابتدا مشخص کنید باگ مربوط به کدام بخش است:"),
        "prompt": ("🐞 <b>گزارش باگ</b> — دسته: <b>{category}</b>\n"
                   "\n"
                   "مشکل را بنویسید: چه کاری کردید، چه انتظاری داشتید و چه اتفاقی افتاد.\n"
                   "اسکرین‌شات یا فایل لاگ هم می‌توانید بفرستید."),
        "sent": ("✅ گزارش باگ شما ثبت شد (#{ticket_id} — {category}).\n"
                 "پاسخ همین‌جا ارسال می‌شود. اگر توضیح بیشتری دارید، همین حالا بفرستید."),
        "reply": "📩 <b>پاسخ گزارش باگ</b> — #{ticket_id} ({category})",
        "closed": "✅ گزارش باگ #{ticket_id} <b>حل شد</b> و بسته شد.",
        "rejected": "❌ گزارش باگ #{ticket_id} رد شد.\nدلیل: {reason}",
        "duplicate": "🔁 گزارش باگ #{ticket_id} قبلاً گزارش شده و در #{dup_id} پیگیری می‌شود. ممنون از گزارشتان!",
        "too_many": "⚠️ شما {count} گزارش باگ باز دارید؛ لطفاً تا پاسخ آن‌ها صبر کنید.",
        "off": "⏳ ثبت گزارش باگ فعلاً غیرفعال است.",
    },
    "pm": {
        "prompt": ("✉️ <b>پیام شخصی</b>\n"
                   "\n"
                   "پیام شما مستقیم به MrClock می‌رسد و پاسخ همین‌جا ارسال می‌شود.\n"
                   "پیام خود را بنویسید (متن، عکس، فایل یا ویس)."),
        "sent": ("✅ پیام شما رسید (#{ticket_id}).\n"
                 "پاسخ همین‌جا ارسال می‌شود. اگر توضیح دیگری دارید، همین حالا بفرستید."),
        "open": ("✉️ گفتگوی #{ticket_id} شما باز است.\n"
                 "هر پیامی بفرستید به همین گفتگو اضافه می‌شود."),
        "reply": "📩 <b>پاسخ MrClock</b> — #{ticket_id}",
        "closed": "✅ گفتگوی #{ticket_id} بسته شد.",
        "rejected": "❌ پیام #{ticket_id} رد شد.\nدلیل: {reason}",
        "duplicate": "🔁 پیام #{ticket_id} در گفتگوی #{dup_id} پیگیری می‌شود.",
        "too_many": "⚠️ شما {count} گفتگوی باز دارید؛ لطفاً تا پاسخ آن‌ها صبر کنید.",
        "off": "⏳ ارسال پیام شخصی فعلاً غیرفعال است.",
    },
}

KIND_TITLE = {"feature": "درخواست فیچر", "bug": "گزارش باگ", "pm": "پیام شخصی"}

COMMON_TEXTS = [
    TextDef("ticket_wait", "tickets", "پیام‌های زیاد بدون پاسخ",
            "⏳ پیام‌های قبلی شما هنوز پاسخ داده نشده‌اند؛ لطفاً تا پاسخ مدیریت صبر کنید."),
    TextDef("ticket_rate", "tickets", "گفتگوهای تازه‌ی زیاد در یک ساعت",
            "⏳ در یک ساعت گذشته {count} گفتگوی تازه شروع کرده‌اید؛ لطفاً کمی بعد دوباره تلاش کنید "
            "یا در گفتگوهای قبلی‌تان ادامه دهید.", {"count": "تعداد گفتگوهای تازه در ساعت"}),
    TextDef("ticket_bad", "tickets", "نوع پیام نامعتبر",
            "⚠️ این نوع پیام قابل ارسال نیست. متن، عکس، ویدیو، فایل یا ویس بفرستید."),
    TextDef("ticket_gone", "tickets", "گفتگو بسته است",
            "این گفتگو بسته شده است. برای پیام جدید از منوی اصلی استفاده کنید."),
    TextDef("ticket_notify_more", "tickets", "اعلان پاسخ — وقتی بیش از یک پیام تازه هست",
            "➕ {count} پیام دیگر", {"count": "تعداد پیام‌های تازه‌ی دیگر"}),
    TextDef("ticket_type_hint", "tickets", "زیر صفحه‌ی گفتگو (گفتگوی باز)",
            "✍️ هرچه بفرستید به همین گفتگو اضافه می‌شود.", {}),
    TextDef("ticket_close_note", "tickets", "توضیح مدیریت هنگام بستن",
            "📝 {note}", {"note": "توضیحی که مدیریت هنگام بستن نوشته"}),
    TextDef("ticket_close_ask", "tickets", "تایید بستن گفتگو توسط کاربر",
            "🔒 گفتگوی #{ticket_id} بسته شود؟\n\nبعد از بستن، برای ادامه باید پیام جدید بفرستید.", V_TID),
    TextDef("ticket_user_closed", "tickets", "کاربر گفتگو را بست",
            "🔒 گفتگوی #{ticket_id} را بستید. برای موضوع تازه، پیام جدید بفرستید.", V_TID),
    TextDef("bug_stage_confirmed", "bug", "مرحله: تایید شد",
            "✔️ گزارش باگ #{ticket_id} بررسی و <b>تایید شد</b>؛ در صف رفع قرار گرفت.", V_TID),
    TextDef("bug_stage_fixing", "bug", "مرحله: در حال رفع",
            "🛠 گزارش باگ #{ticket_id} <b>در حال رفع</b> است.", V_TID),
    TextDef("bug_stage_fixed", "bug", "مرحله: رفع شد",
            "✅ باگ #{ticket_id} <b>رفع شد</b>. لطفاً دوباره امتحان کنید و اگر مشکلی ماند همین‌جا بنویسید.", V_TID),
    TextDef("bug_dup_fixed", "bug", "رفع شدن باگی که کاربر تکراری‌اش را گزارش کرده بود",
            "✅ باگی که گزارش کرده بودید (#{ticket_id}) <b>رفع شد</b>. ممنون از گزارشتان!", V_TID),
    TextDef("ticket_remind", "tickets", "یادآوری قبل از بستن خودکار",
            "⏳ گفتگوی #{ticket_id} منتظر پاسخ شماست. اگر جوابی نیاید، فردا خودکار بسته می‌شود.", V_TID),
    TextDef("ticket_autoclosed", "tickets", "بسته شدن خودکار",
            "🔒 گفتگوی #{ticket_id} چون پاسخی نیامد بسته شد. اگر هنوز کاری دارید، پیام جدید بفرستید.", V_TID),
    TextDef("admin_message", "tickets", "سرتیتر پیام مستقیم مدیریت به کاربر", "📨 <b>پیام از طرف MrClock</b>"),
    TextDef("force_join", "join", "متن عضویت اجباری",
            "📣 <b>عضویت در کانال</b>\n\nبرای استفاده از ربات ابتدا عضو کانال زیر شوید، سپس «✅ عضو شدم» را بزنید."),
    TextDef("force_join_missing", "join", "هشدار «هنوز عضو نشده‌اید»",
            "⚠️ هنوز عضو همه‌ی کانال‌ها نشده‌اید."),
]
BUTTONS = [
    BtnDef("cat_bot", "cats", "دسته‌بندی «بات»", "🤖 بات", "primary"),
    BtnDef("cat_migration", "cats", "دسته‌بندی «مهاجرت»", "🔄 مهاجرت", "primary"),
    BtnDef("cat_template", "cats", "دسته‌بندی «تمپلیت»", "🎨 تمپلیت", "primary"),
    BtnDef("ticket_show", "tickets", "اعلان پاسخ: نمایش پاسخ", "👁 نمایش پاسخ", "primary"),
    BtnDef("ticket_view", "tickets", "اعلان بسته شدن: نمایش گفتگو", "👁 نمایش گفتگو"),
    BtnDef("ticket_later", "tickets", "اعلان پاسخ: بعداً (اعلان پاک می‌شود)", "⏰ بعداً"),
    BtnDef("ticket_close", "tickets", "بستن گفتگو توسط کاربر", "🔒 بستن گفتگو", "danger"),
    BtnDef("ticket_close_yes", "tickets", "تایید بستن گفتگو", "✅ بله، بسته شود", "danger"),
    BtnDef("ticket_close_no", "tickets", "انصراف از بستن گفتگو", "↩️ نه، برگرد"),
    BtnDef("ticket_new", "tickets", "ارسال پیام جدید از همان بخش", "➕ پیام جدید"),
    BtnDef("my_tickets", "tickets", "دکمه‌ی «پیام‌های من»", "📨 پیام‌های من"),
    BtnDef("force_join_open", "join", "دکمه‌ی عضویت در کانال (متغیر {title} = نام کانال)", "📣 عضویت در {title}",
           "primary", {"title": "نام کانال"}),
    BtnDef("force_join_check", "join", "دکمه‌ی «عضو شدم»", "✅ عضو شدم", "success"),
]

def text_key(kind: str, stage: str) -> str:
    return f"{kind}_{stage}"


def _stage_vars(kind: str, stage: str) -> dict[str, str]:
    title, variables = STAGES[stage]
    return variables if has_categories(kind) else {k: v for k, v in variables.items() if k != "category"}


def _register() -> None:
    register_text(*[TextDef(text_key(kind, stage), kind,
                            "درخواست نوشتن پیام" if (kind, stage) == ("pm", "prompt") else STAGES[stage][0],
                            text, _stage_vars(kind, stage))
                    for kind, stages in DEFAULTS.items() for stage, text in stages.items()], *COMMON_TEXTS)
    register_btn(*BUTTONS)


_register()
