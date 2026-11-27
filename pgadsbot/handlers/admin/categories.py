"""Admin panel structure: a few clear categories, each with its links and settings (values shown on the buttons)."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery

from ...context import AppContext
from ...core.htmlutil import esc
from ...core.perms import can
from ...core.utils import fmt_usd
from ...services.payments import MODES
from ...ui import ab, kb, show
from .guards import guard

router = guard(Router(name="admin-categories"))

# key -> (category, kind, label, options | (lo, hi))
SETTINGS: dict[str, tuple] = {
    "payment_mode": ("sell", "cycle", "💳 تایید پرداخت", MODES),
    "pay_tolerance_percent": ("sell", "num", "💱 تلورانس مبلغ (٪ کمتر از قیمت، برای کارمزد صرافی)", (0, 20)),
    "order_ttl_hours": ("sell", "num", "⏳ مهلت پرداخت سفارش (ساعت)", (1, 720)),
    "max_open_orders": ("sell", "num", "📦 حداکثر سفارش باز هر کاربر", (1, 50)),
    "unique_amount": ("sell", "toggle", "🔢 مبلغ یکتا برای هر سفارش (چند سنت؛ ضد سوءاستفاده از TXID)", None),
    "publish_approval": ("pub", "cycle", "🕹 حالت انتشار",
                         {"auto": "⚡️ خودکار", "manual": "✋ دستی (تایید ادمین قبل از انتشار)"}),
    "publish_mode": ("pub", "cycle", "📤 روش انتشار",
                     {"forward": "↪️ فوروارد عینی (حفظ ایموجی پریمیوم)", "copy": "📋 کپی (بدون برچسب فوروارد)"}),
    "reminder_hours": ("pub", "num", "⏰ یادآوری پایان تبلیغ (ساعت قبل؛ ۰ = خاموش)", (0, 168)),
    "max_ad_messages": ("pub", "num", "🖼 حداکثر پیام هر تبلیغ", (1, 50)),
    "ad_nudge_hours": ("pub", "num", "📝 یادآوری ارسال تبلیغ بعد از تایید پرداخت (ساعت؛ ۰ = خاموش)", (0, 720)),
    "health_check_hours": ("pub", "num", "🩺 بررسی خودکار دسترسی ربات (هر چند ساعت؛ ۰ = خاموش)", (0, 168)),
    "pay_min_amount": ("sell", "num", "💲 حداقل مبلغ دونیت / پرداخت خدمات (دلار)", (1, 1000)),
    "manual_wallet_admins": ("support", "toggle", "✍️ اجازه‌ی وارد کردن آدرس ولت دستی به ادمین‌ها (درخواست پرداخت)", None),
    "support_max_pending": ("support", "num", "✉️ حداکثر پیام کاربر قبل از پاسخ پشتیبانی", (1, 50)),
    "service_max_open": ("support", "num", "🛎 حداکثر درخواست خدمات باز هر کاربر", (1, 20)),
    "maintenance": ("sys", "toggle", "🛠 حالت تعمیر (بستن ربات برای کاربران)", None),
    "show_lang_button": ("sys", "toggle", "🌐 دکمه‌ی تغییر زبان در منوی اصلی", None),
    "show_admin_button": ("sys", "toggle", "👁 دکمه‌ی پنل در منوی ادمین‌ها", None),
    "notify_new_user": ("sys", "toggle", "🔔 اعلان کاربر جدید به مالک", None),
    "cleanup_enabled": ("sys", "toggle", "🧹 پاکسازی خودکار پیام‌ها", None),
    "cleanup_inputs": ("sys", "toggle", "⌨️ حذف پیام‌های تایپ‌شده بعد از پردازش", None),
    "cleanup_hours": ("sys", "num", "🗑 حذف کارت سفارش‌های تمام‌شده از چت ادمین (ساعت؛ ۰ = نگه‌دار)", (0, 720)),
    "throttle_ms": ("sys", "num", "⏱ ضداسپم دکمه‌ها (میلی‌ثانیه)", (0, 10000)),
}

# category -> (title, description, [(perm, label, callback)], required perm for the settings in it)
CATEGORIES: dict[str, tuple] = {
    "sell": ("🛒 فروش و پرداخت", "قیمت، آدرس ولت‌ها و روش تایید پرداخت.",
             [("settings", "💰 قیمت‌ها و پکیج‌ها", "adm:pr"), ("wallets", "👛 ولت‌های تبلیغات", "adm:wl"),
              ("wallets", "💝 ولت دونیت (پیش‌فرض: همان تبلیغات)", "adm:wls:donate"),
              ("wallets", "💳 ولت پرداخت خدمات (پیش‌فرض: همان تبلیغات)", "adm:wls:service")]),
    "pub": ("📤 انتشار تبلیغ", "مقصد انتشار (گروه/تاپیک)، آرشیو، خودکار یا دستی بودن و روش انتشار.",
            [("settings", "📍 مقصد انتشار (گروه/تاپیک)", "adm:dst"), ("settings", "🗄 گروه/کانال آرشیو", "adm:arc"),
             ("settings", "🩺 بررسی دسترسی‌های ربات", "adm:hc")]),
    "support": ("🎫 پشتیبانی و خدمات", "تیکت‌های پشتیبانی، درخواست‌های خدمات و تنظیمات آن‌ها.\n"
                "متن پیام‌ها و دکمه‌ها از «ظاهر ربات» قابل ویرایش است.",
                [("support", "🎫 تیکت‌ها و درخواست‌ها", "adm:tk")]),
    "look": ("🎨 ظاهر ربات", "منو، دکمه‌ها، متن پیام‌ها و پروفایل ربات.",
             [("settings", "🧩 دکمه‌های منوی اصلی", "adm:menu:0"), ("settings", "🔘 متن و رنگ دکمه‌ها", "adm:ub"),
              ("settings", "✍️ متن پیام‌ها", "adm:tx"), ("settings", "🤖 پروفایل ربات", "adm:bp"),
              ("settings", "✨ ابزار ایموجی پریمیوم", "adm:emo")]),
    "people": ("👥 کاربران و ادمین‌ها", "فهرست کاربران، ادمین‌ها و ارسال پیام همگانی.",
               [("users", "👥 کاربران", "adm:usr"), ("admins", "👮 ادمین‌ها", "adm:ad"),
                ("broadcast", "📢 پیام همگانی", "adm:bc")]),
    "sys": ("⚙️ سیستم", "حالت تعمیر، منطقه‌ی زمانی، پاکسازی خودکار، بکاپ و لاگ.\n"
            "پیام‌های مهم (تایید پرداخت، انتشار تبلیغ، پاسخ پشتیبانی، رسیدها، هشدارها) هیچ‌وقت پاک نمی‌شوند.",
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


async def cat_screen(event, ctx: AppContext, role: str | None, cat: str) -> None:
    title, desc, links = CATEGORIES[cat]
    rows = [[ab(label, cb)] for perm, label, cb in links if can(role, perm)]
    lines = [f"<b>{title}</b>", desc, ""]
    if can(role, "settings"):
        for key, (c, kind, label, opt) in SETTINGS.items():
            if c != cat:
                continue
            cb = f"adm:st:n:{key}" if kind == "num" else f"adm:st:t:{key}"
            rows.append([ab(f"{label}: {value_label(ctx, key)}", cb)])
    if cat == "sell":
        lines.append(f"💲 قیمت هر روز: {fmt_usd(ctx.settings.get('price_per_day'))}")
        n = await ctx.db.scalar("SELECT COUNT(*) FROM wallets WHERE enabled=1 AND scope='ads'", default=0)
        lines.append(f"👛 ولت‌های فعال: {n}" + ("  ⚠️ حداقل یکی لازم است" if not n else ""))
    if cat == "pub":
        n = await ctx.db.scalar("SELECT COUNT(*) FROM destinations WHERE enabled=1", default=0)
        lines.append(f"📍 مقصدهای فعال: {n}" + ("  ⚠️ داخل تاپیک /settopic بزنید" if not n else ""))
        arc = ctx.settings.get("archive_chat_id")
        lines.append(f"🗄 آرشیو: {esc(ctx.settings.get('archive_title') or arc) if arc else 'تنظیم نشده (اختیاری، توصیه می‌شود)'}")
    if cat == "support":
        on = await ctx.db.scalar("SELECT enabled FROM menu_items WHERE kind='service' LIMIT 1", default=0)
        open_n = await ctx.db.scalar("SELECT COUNT(*) FROM tickets WHERE status='open'", default=0)
        lines.append(f"🔴 تیکت‌های منتظر پاسخ: {open_n}")
        if can(role, "settings"):
            rows.insert(1, [ab(f"🛎 دکمه‌ی «درخواست خدمات» در منو: {'🟢 روشن' if on else '⚪️ خاموش'}", "adm:svc:t")])
            rows.insert(2, [ab("📐 چیدمان و ویرایش دکمه‌های منوی اصلی", "adm:menu:0")])
    rows.append([ab("🔙 بازگشت", "adm:home")])
    await show(event, "\n".join(lines).strip(), kb(*rows))


@router.callback_query(F.data.startswith("adm:c:"))
async def cb_cat(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    cat = cb.data.split(":")[2]
    if cat in CATEGORIES and visible(role, cat):
        await cat_screen(cb, ctx, role, cat)
