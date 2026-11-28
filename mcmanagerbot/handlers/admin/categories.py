"""Admin panel structure: a few clear categories, each with its links and settings (values shown on the buttons)."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery

from ...context import AppContext
from ...core.htmlutil import esc
from ...core.perms import can
from ...services import counters, force_join
from ...services.counters import badge
from ...ui import ab, kb, show
from .guards import guard

router = guard(Router(name="admin-categories"))

# key -> (category, kind, label, options | (lo, hi))
SETTINGS: dict[str, tuple] = {
    "ticket_max_open": ("tickets", "num", "📦 حداکثر درخواست فیچر / گزارش باگ باز هر کاربر", (1, 50)),
    "ticket_max_pending": ("tickets", "num", "✉️ حداکثر پیام کاربر قبل از پاسخ مدیریت", (1, 50)),
    "pay_min_amount": ("pay", "num", "💲 حداقل مبلغ دونیت (دلار)", (1, 1000)),
    "pay_ttl_hours": ("pay", "num", "⏳ مهلت پرداخت دونیت / درخواست پرداخت (ساعت)", (1, 720)),
    "manual_wallet_admins": ("pay", "toggle", "✍️ اجازه‌ی وارد کردن آدرس ولت دستی به ادمین‌ها (درخواست پرداخت)", None),
    "force_join_enabled": ("join", "toggle", "📣 عضویت اجباری", None),
    "maintenance": ("sys", "toggle", "🛠 حالت تعمیر (بستن ربات برای کاربران)", None),
    "show_admin_button": ("sys", "toggle", "👁 دکمه‌ی پنل در منوی ادمین‌ها", None),
    "notify_new_user": ("sys", "toggle", "🔔 اعلان کاربر جدید به مالک", None),
    "cleanup_enabled": ("sys", "toggle", "🧹 پاکسازی خودکار پیام‌ها", None),
    "cleanup_inputs": ("sys", "toggle", "⌨️ حذف پیام‌های تایپ‌شده بعد از پردازش", None),
    "cleanup_hours": ("sys", "num", "🗑 حذف کارت پرداخت‌های بررسی‌شده از چت ادمین (ساعت؛ ۰ = نگه‌دار)", (0, 720)),
    "throttle_ms": ("sys", "num", "⏱ ضداسپم دکمه‌ها (میلی‌ثانیه)", (0, 10000)),
}

# key -> (sub-group, short button name, one-line explanation shown in the settings screen's text)
SETTING_META: dict[str, tuple[str, str, str]] = {
    "ticket_max_open": ("limits", "📦 باز همزمان", "هر کاربر هم‌زمان حداکثر این تعداد درخواست فیچر و این تعداد گزارش باگ باز دارد."),
    "ticket_max_pending": ("limits", "✉️ پیام بی‌پاسخ", "کاربر تا قبل از پاسخ مدیریت حداکثر این تعداد پیام در یک گفتگو می‌فرستد."),
    "pay_min_amount": ("amount", "💲 حداقل مبلغ", "کمترین مبلغ مجاز دونیت به دلار."),
    "pay_ttl_hours": ("amount", "⏳ مهلت پرداخت", "دونیت یا درخواست پرداختِ بی‌پرداخت بعد از این مدت (ساعت) لغو می‌شود."),
    "manual_wallet_admins": ("wallet", "✍️ ولت دستی", "اجازه به ادمین‌ها برای تایپ آدرس ولت هنگام ساخت درخواست پرداخت (مالک همیشه مجاز است)."),
    "force_join_enabled": ("main", "📣 عضویت اجباری", "کاربران تا عضو کانال‌های فعال نشوند نمی‌توانند از ربات استفاده کنند."),
    "maintenance": ("access", "🛠 حالت تعمیر", "ربات برای کاربران عادی بسته می‌شود (ادمین‌ها معاف‌اند)."),
    "show_admin_button": ("access", "👁 دکمه‌ی پنل", "دکمه‌ی «پنل مدیریت» در منوی اصلیِ ادمین‌ها نمایش داده شود."),
    "notify_new_user": ("access", "🔔 کاربر جدید", "با هر کاربر جدید به مالک پیام داده شود."),
    "cleanup_enabled": ("clean", "🧹 پاکسازی", "پیام‌های قدیمی و موقتِ ربات به‌طور خودکار پاک شوند."),
    "cleanup_inputs": ("clean", "⌨️ پیام‌های تایپ‌شده", "پیام‌هایی که کاربر یا ادمین تایپ کرده بعد از پردازش پاک شوند."),
    "cleanup_hours": ("clean", "🗑 کارت پرداخت", "کارت پرداخت‌های بررسی‌شده بعد از این مدت (ساعت) از چت ادمین پاک می‌شود؛ ۰ = نگه‌دار."),
    "throttle_ms": ("anti", "⏱ فاصله‌ی کلیک", "حداقل فاصله‌ی بین دو کلیک یک کاربر (میلی‌ثانیه)."),
}

# category -> [(sub-group id, title)] (order of the headings in the category's settings screen)
SUBGROUPS: dict[str, list[tuple[str, str]]] = {
    "tickets": [("limits", "📦 محدودیت‌ها")],
    "pay": [("amount", "💲 مبلغ و مهلت"), ("wallet", "👛 ولت")],
    "join": [("main", "📣 عضویت اجباری")],
    "sys": [("access", "🔐 دسترسی و اعلان‌ها"), ("clean", "🧹 پاکسازی خودکار"), ("anti", "🚦 ضداسپم")],
}

# category -> (title, description, [(perm, label, callback)])
CATEGORIES: dict[str, tuple] = {
    "tickets": ("📨 دایرکت‌ها", "درخواست‌های فیچر، گزارش‌های باگ و پیام‌های شخصی، هر کدام به تفکیک دسته‌بندی "
                "(بات / مهاجرت / تمپلیت).\nمتن پیام‌ها و دکمه‌ها از «ظاهر ربات» قابل ویرایش است.",
                [("support", "💡 درخواست‌های فیچر", "tka:k:feature:c"), ("support", "🐞 گزارش‌های باگ", "tka:k:bug:c"),
                 ("support", "✉️ پیام‌های شخصی", "tka:k:pm:c")]),
    "pay": ("💝 دونیت و پرداخت", "آدرس ولت‌ها، رسیدهای دونیت و درخواست‌های پرداختی که زیر گفتگوها می‌فرستید.",
            [("payments", "💳 پرداخت‌ها و رسیدها", "adm:pq"), ("wallets", "👛 ولت‌ها", "adm:wl")]),
    "join": ("📣 عضویت اجباری", "کاربران تا عضو کانال‌های زیر نشوند نمی‌توانند از ربات استفاده کنند "
             "(ادمین‌ها معاف‌اند). ربات باید ادمین کانال باشد.",
             [("settings", "📋 کانال‌ها", "adm:fj")]),
    "look": ("🎨 ظاهر ربات", "هر چیزی که کاربر می‌بیند؛ ایموجی پریمیوم در همه‌ی متن‌ها و دکمه‌ها پشتیبانی می‌شود.\n\n"
             "🧩 <b>منو</b> — دکمه‌های منوی اصلی و زیرمنوها و متن بالای آن‌ها\n"
             "✍️ <b>متن‌ها</b> — پیام‌های ربات؛ تیتر و توضیحات جدا ویرایش می‌شود\n"
             "🔘 <b>دکمه‌ها</b> — متن و رنگ دکمه‌های زیر پیام‌ها\n"
             "🤖 <b>پروفایل</b> — نام و توضیحات ربات در تلگرام",
             [("settings", "🧩 منوی اصلی و زیرمنوها", "adm:menu:0"), ("settings", "✍️ متن‌ها", "adm:tx"),
              ("settings", "🔘 دکمه‌ها", "adm:ub"), ("settings", "🤖 پروفایل ربات", "adm:bp")]),
    "people": ("👥 کاربران و ادمین‌ها", "فهرست کاربران، ادمین‌ها و ارسال پیام همگانی.",
               [("users", "👥 کاربران", "adm:usr"), ("admins", "👮 ادمین‌ها", "adm:ad"),
                ("broadcast", "📢 پیام همگانی", "adm:bc")]),
    "sys": ("⚙️ سیستم", "حالت تعمیر، پاکسازی خودکار، ضداسپم، منطقه‌ی زمانی، بکاپ و لاگ.\n"
            "پیام‌های مهم (گفتگوها، پاسخ‌ها، رسیدها، هشدارها) هیچ‌وقت پاک نمی‌شوند.",
            [("settings", "🕒 منطقه‌ی زمانی", "adm:st:tz"), ("backup", "💾 بکاپ", "adm:bk"),
             ("backup", "📜 لاگ فعالیت", "adm:log")]),
}


def value_label(ctx: AppContext, key: str) -> str:
    _, kind, _, opt = SETTINGS[key]
    v = ctx.settings.get(key)
    if kind == "toggle":
        return "🟢 روشن" if v else "⚪️ خاموش"
    if kind == "cycle":
        return opt.get(v, str(v))
    return str(v)


def visible(role: str | None, cat: str) -> bool:
    title, desc, links = CATEGORIES[cat]
    return any(can(role, p) for p, _, _ in links) or (can(role, "settings") and any(
        s[0] == cat for s in SETTINGS.values()))


async def summary(ctx: AppContext, cat: str) -> list[str]:
    """Status lines shown under a category's description."""
    if cat == "tickets":
        c = await counters.open_by_kind(ctx)
        return [f"🔴 منتظر پاسخ — فیچر: {c['feature']}  |  باگ: {c['bug']}  |  پیام شخصی: {c['pm']}"]
    if cat == "pay":
        n = await ctx.db.scalar("SELECT COUNT(*) FROM wallets WHERE enabled=1", default=0)
        return [f"👛 ولت‌های فعال: {n}" + ("  ⚠️ بدون ولت، دکمه‌ی دونیت کار نمی‌کند" if not n else "")]
    if cat == "join":
        names = "، ".join(esc(ch.get("title") or ch["chat"]) for ch in force_join.channels(ctx))
        return [f"کانال‌های فعال: {names or '—'}"]
    return []


def has_settings(cat: str) -> bool:
    return any(spec[0] == cat for spec in SETTINGS.values())


async def cat_screen(event, ctx: AppContext, role: str | None, cat: str) -> None:
    title, desc, links = CATEGORIES[cat]
    waiting = await counters.open_by_kind(ctx) if cat == "tickets" else {}
    rows = [[ab(label + badge(waiting.get(cb.split(":")[2], 0) if cb.startswith("tka:k:") else 0), cb)]
            for perm, label, cb in links if can(role, perm)]
    if can(role, "settings") and has_settings(cat):
        rows.append([ab("⚙️ تنظیمات", f"adm:ss:{cat}")])
    rows.append([ab("🔙 بازگشت", "adm:home")])
    lines = [f"<b>{title}</b>", desc, "", *await summary(ctx, cat)]
    await show(event, "\n".join(lines).strip(), kb(*rows))


async def settings_screen(event, ctx: AppContext, cat: str) -> None:
    """A category's settings: the text explains each one, the buttons only carry a short name and the value."""
    title = CATEGORIES[cat][0]
    lines = [f"⚙️ <b>تنظیمات {title}</b>", "برای تغییر، روی هر مورد بزنید."]
    rows = []
    for sub, sub_title in SUBGROUPS.get(cat, []):
        keys = [k for k, spec in SETTINGS.items() if spec[0] == cat and SETTING_META[k][0] == sub]
        if not keys:
            continue
        lines += ["", f"<b>{sub_title}</b>"]
        for k in keys:
            _, short, help_ = SETTING_META[k]
            lines.append(f"• {short.split(' ', 1)[1]}: {value_label(ctx, k)} — {help_}")
            cb = f"adm:st:n:{k}" if SETTINGS[k][1] == "num" else f"adm:st:t:{k}"
            rows.append([ab(f"{short}: {value_label(ctx, k)}", cb)])
    rows.append([ab("🔙 بازگشت", f"adm:c:{cat}")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.startswith("adm:c:"))
async def cb_cat(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    cat = cb.data.split(":")[2]
    if cat in CATEGORIES and visible(role, cat):
        await cat_screen(cb, ctx, role, cat)
