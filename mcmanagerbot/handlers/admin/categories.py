"""Admin panel structure: a few clear categories, each with its links and settings (values shown on the buttons)."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery

from ...context import AppContext
from ...core.htmlutil import esc
from ...core.perms import can
from ...services import force_join
from ...ui import ab, kb, show
from .guards import guard

router = guard(Router(name="admin-categories"))

# key -> (category, kind, label, options | (lo, hi))
SETTINGS: dict[str, tuple] = {
    "ticket_max_open": ("sys", "num", "📦 حداکثر درخواست فیچر / گزارش باگ باز هر کاربر", (1, 50)),
    "ticket_max_pending": ("sys", "num", "✉️ حداکثر پیام کاربر قبل از پاسخ مدیریت", (1, 50)),
    "ticket_autoclose_days": ("sys", "num", "⏳ بستن خودکار گفتگوهای منتظر کاربر (روز؛ ۰ = خاموش)", (0, 60)),
    "pay_min_amount": ("pay", "num", "💲 حداقل مبلغ دونیت (دلار)", (1, 1000)),
    "pay_ttl_hours": ("pay", "num", "⏳ مهلت پرداخت دونیت / درخواست پرداخت (ساعت)", (1, 720)),
    "maintenance": ("sys", "toggle", "🛠 حالت تعمیر (بستن ربات برای کاربران)", None),
    "show_admin_button": ("sys", "toggle", "👁 دکمه‌ی پنل در منوی ادمین‌ها", None),
    "notify_new_user": ("sys", "toggle", "🔔 اعلان کاربر جدید به مالک", None),
    "cleanup_enabled": ("adv", "toggle", "🧹 پاکسازی خودکار پیام‌ها", None),
    "cleanup_inputs": ("adv", "toggle", "⌨️ حذف پیام‌های تایپ‌شده بعد از پردازش", None),
    "cleanup_hours": ("adv", "num", "🗑 حذف کارت پرداخت‌های بررسی‌شده از چت ادمین (ساعت؛ ۰ = نگه‌دار)", (0, 720)),
    "throttle_ms": ("adv", "num", "⏱ ضداسپم دکمه‌ها (میلی‌ثانیه)", (0, 10000)),
    "msg_rate_limit": ("adv", "num", "✉️ ضداسپم پیام‌ها (حداکثر پیام کاربر در دقیقه)", (5, 300)),
    "ticket_new_per_hour": ("sys", "num", "🆕 حداکثر گفتگوی تازه‌ی هر کاربر در ساعت", (1, 100)),
}

# key -> (sub-group, short button name, one-line explanation shown in the settings screen's text)
SETTING_META: dict[str, tuple[str, str, str]] = {
    "ticket_max_open": ("limits", "📦 باز همزمان", "هر کاربر هم‌زمان حداکثر این تعداد درخواست فیچر و این تعداد گزارش باگ باز دارد."),
    "ticket_max_pending": ("limits", "✉️ پیام بی‌پاسخ", "کاربر تا قبل از پاسخ مدیریت حداکثر این تعداد پیام در یک گفتگو می‌فرستد."),
    "ticket_autoclose_days": ("limits", "⏳ بستن خودکار", "گفتگویی که این تعداد روز منتظر جواب کاربر بماند یادآوری می‌گیرد و "
                              "یک روز بعد خودکار بسته می‌شود؛ باگِ «تایید شد» یا «در حال رفع» بسته نمی‌شود. ۰ = خاموش."),
    "pay_min_amount": ("amount", "💲 حداقل مبلغ", "کمترین مبلغ مجاز دونیت به دلار."),
    "pay_ttl_hours": ("amount", "⏳ مهلت پرداخت", "دونیت یا درخواست پرداختِ بی‌پرداخت بعد از این مدت (ساعت) لغو می‌شود."),
    "maintenance": ("access", "🛠 حالت تعمیر", "ربات برای کاربران عادی بسته می‌شود (ادمین‌ها معاف‌اند)."),
    "show_admin_button": ("access", "👁 دکمه‌ی پنل", "دکمه‌ی «پنل مدیریت» در منوی اصلیِ ادمین‌ها نمایش داده شود."),
    "notify_new_user": ("access", "🔔 کاربر جدید", "با هر کاربر جدید به مالک پیام داده شود."),
    "cleanup_enabled": ("clean", "🧹 پاکسازی", "پیام‌های قدیمی و موقتِ ربات به‌طور خودکار پاک شوند."),
    "cleanup_inputs": ("clean", "⌨️ پیام‌های تایپ‌شده", "پیام‌هایی که کاربر یا ادمین تایپ کرده بعد از پردازش پاک شوند."),
    "cleanup_hours": ("clean", "🗑 کارت پرداخت", "کارت پرداخت‌های بررسی‌شده بعد از این مدت (ساعت) از چت ادمین پاک می‌شود؛ ۰ = نگه‌دار."),
    "throttle_ms": ("anti", "⏱ فاصله‌ی کلیک", "حداقل فاصله‌ی بین دو کلیک یک کاربر (میلی‌ثانیه)."),
    "msg_rate_limit": ("anti", "✉️ پیام در دقیقه", "کاربری که در یک دقیقه بیشتر از این تعداد پیام بفرستد، تا آخر همان دقیقه "
                       "نادیده گرفته می‌شود (ادمین‌ها معاف‌اند)."),
    "ticket_new_per_hour": ("limits", "🆕 گفتگوی تازه در ساعت", "هر کاربر در یک ساعت حداکثر این تعداد گفتگوی تازه می‌سازد "
                            "(بستن و ساختن پشت‌سرهم دیگر چت ادمین‌ها را پر نمی‌کند)."),
}

# category -> [(sub-group id, title)] (order of the headings in the category's settings screen)
SUBGROUPS: dict[str, list[tuple[str, str]]] = {
    "pay": [("amount", "💲 مبلغ و مهلت")],
    "sys": [("access", "🔐 دسترسی و اعلان‌ها"), ("limits", "📦 محدودیت گفتگوها")],
    "adv": [("clean", "🧹 پاکسازی خودکار"), ("anti", "🚦 ضداسپم")],
}
# settings screens that are not a category of their own: key -> (title, back)
SUB_SCREENS = {"adv": ("🔧 پیشرفته", "adm:c:sys")}
# old category callbacks that were merged into another place
MOVED = {"tickets": "home", "join": "sys"}

# category -> (title, description, [(perm, label, callback)])
CATEGORIES: dict[str, tuple] = {
    "pay": ("💝 دونیت و ولت", "آدرس ولت‌ها و تنظیمات دونیت و درخواست پرداخت.\n"
            "<i>رسیدها و پرداخت‌ها از دکمه‌ی «💳 پرداخت‌ها» در صفحه‌ی اول پنل بررسی می‌شوند.</i>",
            [("wallets", "👛 ولت‌ها", "adm:wl")]),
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
    "sys": ("⚙️ سیستم", "حالت تعمیر، عضویت اجباری، محدودیت گفتگوها، منطقه‌ی زمانی، بکاپ و لاگ.\n"
            "پاکسازی خودکار و ضداسپم در «🔧 پیشرفته» است.",
            [("settings", "📣 عضویت اجباری", "adm:fj"), ("settings", "🕒 منطقه‌ی زمانی", "adm:st:tz"),
             ("backup", "💾 بکاپ", "adm:bk"), ("backup", "🩺 سلامت سیستم", "adm:health"),
             ("backup", "📜 لاگ فعالیت", "adm:log")]),
}


def value_label(ctx: AppContext, key: str) -> str:
    kind = SETTINGS[key][1]
    v = ctx.settings.get(key)
    if kind == "toggle":
        return "🟢 روشن" if v else "⚪️ خاموش"
    return str(v)


def visible(role: str | None, cat: str) -> bool:
    title, desc, links = CATEGORIES[cat]
    return any(can(role, p) for p, _, _ in links) or (can(role, "settings") and any(
        s[0] == cat for s in SETTINGS.values()))


async def summary(ctx: AppContext, cat: str) -> list[str]:
    """Status lines shown under a category's description."""
    if cat == "pay":
        n = await ctx.db.scalar("SELECT COUNT(*) FROM wallets WHERE enabled=1", default=0)
        return [f"👛 ولت‌های فعال: {n}" + ("  ⚠️ بدون ولت، دکمه‌ی دونیت کار نمی‌کند" if not n else "")]
    if cat == "sys":
        names = "، ".join(esc(ch.get("title") or ch["chat"]) for ch in force_join.channels(ctx))
        state = "🟢 روشن" if ctx.settings.get("force_join_enabled") else "⚪️ خاموش"
        return [f"📣 عضویت اجباری: {state} — کانال‌ها: {names or '—'}"]
    return []


def has_settings(cat: str) -> bool:
    return any(spec[0] == cat for spec in SETTINGS.values())


async def cat_screen(event, ctx: AppContext, role: str | None, cat: str) -> None:
    title, desc, links = CATEGORIES[cat]
    rows = [[ab(label, cb)] for perm, label, cb in links if can(role, perm)]
    if can(role, "settings") and has_settings(cat):
        rows.append([ab("⚙️ تنظیمات", f"adm:ss:{cat}")])
    if can(role, "settings"):                              # its rarely changed settings, one tap away
        rows += [[ab(sub_title, f"adm:ss:{sub}")] for sub, (sub_title, sub_back) in SUB_SCREENS.items()
                 if sub_back == f"adm:c:{cat}"]
    rows.append([ab("🔙 بازگشت", "adm:set")])
    lines = [f"<b>{title}</b>", desc, "", *await summary(ctx, cat)]
    await show(event, "\n".join(lines).strip(), kb(*rows))


async def settings_screen(event, ctx: AppContext, cat: str) -> None:
    """A category's settings: the text explains each one, the buttons only carry a short name and the value."""
    title, back = SUB_SCREENS.get(cat) or (CATEGORIES[cat][0], f"adm:c:{cat}")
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
    rows.append([ab("🔙 بازگشت", back)])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.startswith("adm:c:"))
async def cb_cat(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    cat = cb.data.split(":")[2]
    cat = MOVED.get(cat, cat)
    if cat == "home":
        from .panel import panel_screen
        return await panel_screen(cb, ctx, role)
    if cat == "look" and visible(role, cat):
        from .look_ui import look_screen
        return await look_screen(cb, ctx)
    if cat in CATEGORIES and visible(role, cat):
        await cat_screen(cb, ctx, role, cat)
