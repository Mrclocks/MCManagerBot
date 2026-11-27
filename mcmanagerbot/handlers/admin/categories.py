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
    "show_lang_button": ("sys", "toggle", "🌐 دکمه‌ی تغییر زبان در منوی اصلی", None),
    "show_admin_button": ("sys", "toggle", "👁 دکمه‌ی پنل در منوی ادمین‌ها", None),
    "notify_new_user": ("sys", "toggle", "🔔 اعلان کاربر جدید به مالک", None),
    "cleanup_enabled": ("sys", "toggle", "🧹 پاکسازی خودکار پیام‌ها", None),
    "cleanup_inputs": ("sys", "toggle", "⌨️ حذف پیام‌های تایپ‌شده بعد از پردازش", None),
    "cleanup_hours": ("sys", "num", "🗑 حذف کارت پرداخت‌های بررسی‌شده از چت ادمین (ساعت؛ ۰ = نگه‌دار)", (0, 720)),
    "throttle_ms": ("sys", "num", "⏱ ضداسپم دکمه‌ها (میلی‌ثانیه)", (0, 10000)),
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
    "look": ("🎨 ظاهر ربات", "منو، متن و رنگ و ایموجی پریمیوم دکمه‌ها، متن و توضیحات هر بخش و پروفایل ربات.",
             [("settings", "🧩 دکمه‌های منوی اصلی", "adm:menu:0"), ("settings", "🔘 متن، رنگ و ایموجی دکمه‌ها", "adm:ub"),
              ("settings", "✍️ متن پیام‌ها و توضیحات بخش‌ها", "adm:tx"), ("settings", "🤖 پروفایل ربات", "adm:bp"),
              ("settings", "✨ ابزار ایموجی پریمیوم", "adm:emo")]),
    "people": ("👥 کاربران و ادمین‌ها", "فهرست کاربران، ادمین‌ها و ارسال پیام همگانی.",
               [("users", "👥 کاربران", "adm:usr"), ("admins", "👮 ادمین‌ها", "adm:ad"),
                ("broadcast", "📢 پیام همگانی", "adm:bc")]),
    "sys": ("⚙️ سیستم", "حالت تعمیر، منطقه‌ی زمانی، پاکسازی خودکار، بکاپ و لاگ.\n"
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


async def cat_screen(event, ctx: AppContext, role: str | None, cat: str) -> None:
    title, desc, links = CATEGORIES[cat]
    waiting = await counters.open_by_kind(ctx) if cat == "tickets" else {}
    rows = [[ab(label + badge(waiting.get(cb.split(":")[2], 0) if cb.startswith("tka:k:") else 0), cb)]
            for perm, label, cb in links if can(role, perm)]
    if can(role, "settings"):
        for key, (c, kind, label, _opt) in SETTINGS.items():
            if c != cat:
                continue
            cb = f"adm:st:n:{key}" if kind == "num" else f"adm:st:t:{key}"
            rows.append([ab(f"{label}: {value_label(ctx, key)}", cb)])
    rows.append([ab("🔙 بازگشت", "adm:home")])
    lines = [f"<b>{title}</b>", desc, "", *await summary(ctx, cat)]
    await show(event, "\n".join(lines).strip(), kb(*rows))


@router.callback_query(F.data.startswith("adm:c:"))
async def cb_cat(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    cat = cb.data.split(":")[2]
    if cat in CATEGORIES and visible(role, cat):
        await cat_screen(cb, ctx, role, cat)
