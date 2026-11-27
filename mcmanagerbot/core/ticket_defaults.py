"""Texts and buttons of the conversation sections (feature request, bug report, personal message), the three
categories every conversation belongs to, and the forced channel membership screen. Every stage of every section
has its own text, so each one can be edited separately (and per language) from the admin panel."""
from __future__ import annotations

from .buttons import BtnDef, register as register_btn
from .i18n_en import BTN_EN, TEXT_EN
from .texts import TextDef, register as register_text

KINDS = ("feature", "bug", "pm")
CATEGORIES = ("bot", "migration", "template")

V_TID = {"ticket_id": "شماره‌ی پیام"}
V_CAT = {"category": "دسته‌بندی انتخاب‌شده"}

# stage -> (admin title, variables)
STAGES = {
    "intro": ("توضیح بخش و انتخاب دسته‌بندی", {}),
    "prompt": ("درخواست نوشتن پیام (بعد از انتخاب دسته)", V_CAT),
    "sent": ("پیام ثبت شد", {**V_TID, **V_CAT}),
    "open": ("گفتگوی باز در همین دسته", {**V_TID, **V_CAT}),
    "reply": ("سرتیتر پاسخ مدیریت", {**V_TID, **V_CAT}),
    "closed": ("بسته شد", V_TID),
    "rejected": ("رد شد", {**V_TID, "reason": "دلیل رد"}),
    "too_many": ("تعداد موارد باز زیاد است", {"count": "تعداد موارد باز"}),
    "off": ("بخش غیرفعال است", {}),
}

# kind -> stage -> (fa, en). "open" exists only for personal messages (they continue one conversation per category);
# feature requests and bug reports open a new item every time.
DEFAULTS: dict[str, dict[str, tuple[str, str]]] = {
    "feature": {
        "intro": ("💡 <b>درخواست فیچر</b>\n\nایده یا قابلیتی که دوست دارید اضافه شود را برای ما بفرستید.\n"
                  "ابتدا مشخص کنید درخواست شما مربوط به کدام بخش است:",
                  "💡 <b>Feature request</b>\n\nTell us about an idea or a feature you would like to see.\n"
                  "First choose which part your request is about:"),
        "prompt": ("💡 <b>درخواست فیچر</b> — دسته: <b>{category}</b>\n\n"
                   "درخواست خود را با جزئیات کامل بنویسید (متن، عکس، فایل یا ویس).",
                   "💡 <b>Feature request</b> — category: <b>{category}</b>\n\n"
                   "Describe your request in full detail (text, photo, file or voice)."),
        "sent": ("✅ درخواست فیچر شما ثبت شد (#{ticket_id} — {category}).\n"
                 "پاسخ همین‌جا ارسال می‌شود. اگر توضیح بیشتری دارید، همین حالا بفرستید.",
                 "✅ Your feature request was registered (#{ticket_id} — {category}).\n"
                 "The answer will be sent here. If you have more details, send them now."),
        "reply": ("📩 <b>پاسخ درخواست فیچر</b> — #{ticket_id} ({category})",
                  "📩 <b>Feature request reply</b> — #{ticket_id} ({category})"),
        "closed": ("🔒 درخواست فیچر #{ticket_id} بسته شد.", "🔒 Feature request #{ticket_id} was closed."),
        "rejected": ("❌ درخواست فیچر #{ticket_id} رد شد.\nدلیل: {reason}",
                     "❌ Feature request #{ticket_id} was declined.\nReason: {reason}"),
        "too_many": ("⚠️ شما {count} درخواست فیچر باز دارید؛ لطفاً تا پاسخ آن‌ها صبر کنید.",
                     "⚠️ You have {count} open feature requests; please wait for their answers."),
        "off": ("⏳ ثبت درخواست فیچر فعلاً غیرفعال است.", "⏳ Feature requests are currently turned off."),
    },
    "bug": {
        "intro": ("🐞 <b>گزارش باگ</b>\n\nمشکلی دیده‌اید؟ گزارش دقیق شما به رفع سریع‌تر آن کمک می‌کند.\n"
                  "ابتدا مشخص کنید باگ مربوط به کدام بخش است:",
                  "🐞 <b>Bug report</b>\n\nFound a problem? A precise report helps us fix it faster.\n"
                  "First choose which part the bug is about:"),
        "prompt": ("🐞 <b>گزارش باگ</b> — دسته: <b>{category}</b>\n\n"
                   "مشکل را بنویسید: چه کاری کردید، چه انتظاری داشتید و چه اتفاقی افتاد.\n"
                   "اسکرین‌شات یا فایل لاگ هم می‌توانید بفرستید.",
                   "🐞 <b>Bug report</b> — category: <b>{category}</b>\n\n"
                   "Describe the problem: what you did, what you expected and what happened.\n"
                   "You can also send a screenshot or a log file."),
        "sent": ("✅ گزارش باگ شما ثبت شد (#{ticket_id} — {category}).\n"
                 "پاسخ همین‌جا ارسال می‌شود. اگر توضیح بیشتری دارید، همین حالا بفرستید.",
                 "✅ Your bug report was registered (#{ticket_id} — {category}).\n"
                 "The answer will be sent here. If you have more details, send them now."),
        "reply": ("📩 <b>پاسخ گزارش باگ</b> — #{ticket_id} ({category})",
                  "📩 <b>Bug report reply</b> — #{ticket_id} ({category})"),
        "closed": ("🔒 گزارش باگ #{ticket_id} بسته شد.", "🔒 Bug report #{ticket_id} was closed."),
        "rejected": ("❌ گزارش باگ #{ticket_id} رد شد.\nدلیل: {reason}",
                     "❌ Bug report #{ticket_id} was declined.\nReason: {reason}"),
        "too_many": ("⚠️ شما {count} گزارش باگ باز دارید؛ لطفاً تا پاسخ آن‌ها صبر کنید.",
                     "⚠️ You have {count} open bug reports; please wait for their answers."),
        "off": ("⏳ ثبت گزارش باگ فعلاً غیرفعال است.", "⏳ Bug reports are currently turned off."),
    },
    "pm": {
        "intro": ("✉️ <b>پیام شخصی</b>\n\nپیام شما مستقیم به MrClock می‌رسد و پاسخ همین‌جا ارسال می‌شود.\n"
                  "ابتدا موضوع پیام را انتخاب کنید:",
                  "✉️ <b>Personal message</b>\n\nYour message goes straight to MrClock and the answer is sent here.\n"
                  "First choose the topic of your message:"),
        "prompt": ("✉️ <b>پیام شخصی</b> — دسته: <b>{category}</b>\n\n"
                   "پیام خود را بنویسید (متن، عکس، فایل یا ویس).",
                   "✉️ <b>Personal message</b> — category: <b>{category}</b>\n\n"
                   "Write your message (text, photo, file or voice)."),
        "sent": ("✅ پیام شما رسید (#{ticket_id} — {category}).\n"
                 "پاسخ همین‌جا ارسال می‌شود. اگر توضیح دیگری دارید، همین حالا بفرستید.",
                 "✅ Your message was delivered (#{ticket_id} — {category}).\n"
                 "The answer will be sent here. If you have more to say, send it now."),
        "open": ("✉️ گفتگوی #{ticket_id} شما در دسته‌ی <b>{category}</b> باز است.\n"
                 "هر پیامی بفرستید به همین گفتگو اضافه می‌شود.",
                 "✉️ Your conversation #{ticket_id} in <b>{category}</b> is open.\n"
                 "Anything you send is added to this conversation."),
        "reply": ("📩 <b>پاسخ MrClock</b> — #{ticket_id} ({category})",
                  "📩 <b>Reply from MrClock</b> — #{ticket_id} ({category})"),
        "closed": ("🔒 گفتگوی #{ticket_id} بسته شد.", "🔒 Conversation #{ticket_id} was closed."),
        "rejected": ("❌ پیام #{ticket_id} رد شد.\nدلیل: {reason}",
                     "❌ Message #{ticket_id} was declined.\nReason: {reason}"),
        "too_many": ("⚠️ شما {count} گفتگوی باز دارید؛ لطفاً تا پاسخ آن‌ها صبر کنید.",
                     "⚠️ You have {count} open conversations; please wait for their answers."),
        "off": ("⏳ ارسال پیام شخصی فعلاً غیرفعال است.", "⏳ Personal messages are currently turned off."),
    },
}

KIND_TITLE = {"feature": "درخواست فیچر", "bug": "گزارش باگ", "pm": "پیام شخصی"}

COMMON_TEXTS = [
    TextDef("ticket_wait", "tickets", "پیام‌های زیاد بدون پاسخ",
            "⏳ پیام‌های قبلی شما هنوز پاسخ داده نشده‌اند؛ لطفاً تا پاسخ مدیریت صبر کنید."),
    TextDef("ticket_bad", "tickets", "نوع پیام نامعتبر",
            "⚠️ این نوع پیام قابل ارسال نیست. متن، عکس، ویدیو، فایل یا ویس بفرستید."),
    TextDef("ticket_gone", "tickets", "گفتگو بسته است",
            "این گفتگو بسته شده است. برای پیام جدید از منوی اصلی استفاده کنید."),
    TextDef("ticket_reply_prompt", "tickets", "درخواست پاسخ کاربر به گفتگو",
            "✍️ پیام خود را برای #{ticket_id} بفرستید (متن، عکس، فایل یا ویس).", V_TID),
    TextDef("admin_message", "tickets", "سرتیتر پیام مستقیم مدیریت به کاربر", "📨 <b>پیام از طرف MrClock</b>"),
    TextDef("force_join", "join", "متن عضویت اجباری",
            "📣 <b>عضویت در کانال</b>\n\nبرای استفاده از ربات ابتدا عضو کانال زیر شوید، سپس «✅ عضو شدم» را بزنید."),
    TextDef("force_join_missing", "join", "هشدار «هنوز عضو نشده‌اید»",
            "⚠️ هنوز عضو همه‌ی کانال‌ها نشده‌اید."),
]
COMMON_EN = {
    "ticket_wait": "⏳ Your earlier messages haven't been answered yet; please wait for an answer.",
    "ticket_bad": "⚠️ This type of message can't be sent. Send text, photo, video, file or voice.",
    "ticket_gone": "This conversation is closed. Use the main menu to send a new message.",
    "ticket_reply_prompt": "✍️ Send your message for #{ticket_id} (text, photo, file or voice).",
    "admin_message": "📨 <b>Message from MrClock</b>",
    "force_join": ("📣 <b>Join the channel</b>\n\nTo use the bot, please join the channel below first, "
                   "then tap “✅ I've joined”."),
    "force_join_missing": "⚠️ You haven't joined all the channels yet.",
}

BUTTONS = [
    BtnDef("cat_bot", "cats", "دسته‌بندی «بات»", "🤖 بات", "primary"),
    BtnDef("cat_migration", "cats", "دسته‌بندی «مهاجرت»", "🔄 مهاجرت", "primary"),
    BtnDef("cat_template", "cats", "دسته‌بندی «تمپلیت»", "🎨 تمپلیت", "primary"),
    BtnDef("ticket_reply", "tickets", "پاسخ کاربر به گفتگو", "✍️ پاسخ", "primary"),
    BtnDef("ticket_close", "tickets", "بستن گفتگو توسط کاربر", "🔒 بستن گفتگو", "danger"),
    BtnDef("ticket_new", "tickets", "ارسال پیام جدید از همان بخش", "➕ پیام جدید"),
    BtnDef("my_tickets", "tickets", "دکمه‌ی «پیام‌های من»", "📨 پیام‌های من"),
    BtnDef("force_join_open", "join", "دکمه‌ی عضویت در کانال (متغیر {title} = نام کانال)", "📣 عضویت در {title}",
           "primary"),
    BtnDef("force_join_check", "join", "دکمه‌ی «عضو شدم»", "✅ عضو شدم", "success"),
]
BUTTONS_EN = {
    "cat_bot": "🤖 Bot", "cat_migration": "🔄 Migration", "cat_template": "🎨 Template",
    "ticket_reply": "✍️ Reply", "ticket_close": "🔒 Close conversation", "ticket_new": "➕ New message",
    "my_tickets": "📨 My messages", "force_join_open": "📣 Join {title}", "force_join_check": "✅ I've joined",
}


def text_key(kind: str, stage: str) -> str:
    return f"{kind}_{stage}"


def _register() -> None:
    defs = []
    for kind, stages in DEFAULTS.items():
        for stage, (fa, en) in stages.items():
            title, variables = STAGES[stage]
            key = text_key(kind, stage)
            defs.append(TextDef(key, kind, title, fa, variables))
            TEXT_EN[key] = en
    register_text(*defs, *COMMON_TEXTS)
    TEXT_EN.update(COMMON_EN)
    register_btn(*BUTTONS)
    BTN_EN.update(BUTTONS_EN)


_register()
