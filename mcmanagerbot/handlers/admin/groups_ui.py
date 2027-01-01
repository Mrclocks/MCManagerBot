"""👥 Groups: every setting of every managed group, changed with one tap (➖/➕ for numbers and durations, a tap
toggles or moves to the next option), plus the texts each group has (welcome, goodbye, rules), the blocklist and
the locks. Quick replies have their own screens (groups_quick_ui)."""
from __future__ import annotations

import asyncio

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc, join_fit, normalize_vars, preview, typed_html, unknown_vars, var_lines
from ...core.utils import ascii_digits, tag
from ...group.render import length_problem
from ...group.common import (BASIC_HINT, MOD_PERMS, NOTHING_TO_GIVE, RIGHTS_FA, Target, default_perms, end_mod, grantable, groups,
                             human_duration, is_admin, is_basic, make_mod, parse_duration, set_mod_rights, telegram_error)
from ...group.content import add_words, remove_words, split_words
from ...group.modlog import modlog
from ...group.protect import FLOOD_MIN, FLOOD_WINDOW, LOCKS, MEDIA_LOCKS, clean_allowed
from ...group.store import DEFAULT_BLOCKLIST, DEFAULT_CONF
from ...services import history
from ...ui import ab, flash, kb, paged, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-groups"), "settings")

ONOFF = {True: "🟢 روشن", False: "⚪️ خاموش"}
LOOK = {False: "📄 ساده", True: "✨ ریچ"}
PUNISH = {"ban": "🚫 بن", "mute": "🔇 میوت", "kick": "👢 کیک"}
BL_MODES = {"warn": "⚠️ اخطار", "mute": "🔇 میوت", "kick": "👢 کیک", "ban": "🚫 بن", "delete": "🗑 هیچ (فقط حذف)"}

# key -> (kind, button label, options / steps, explanation)
#   toggle: tap switches · cycle: tap moves to the next option · num: ➖/➕ (lo, hi) · dur: ➖/➕ over the steps
SPEC: dict[str, tuple] = {
    "welcome_on": ("toggle", "👋 خوش‌آمد", None, "به هر عضو جدید پیام خوش‌آمد داده شود."),
    "welcome_rich": ("cycle", "🎨 شکل خوش‌آمد", LOOK, "ساده = پیام معمولی؛ ریچ = پیام ریچ تلگرام."),
    "clean_welcome": ("toggle", "🧹 فقط آخرین خوش‌آمد", None, "با آمدن عضو جدید، خوش‌آمد قبلی پاک شود."),
    "clean_service": ("toggle", "🧽 حذف «عضو شد / رفت»", None, "پیام‌های خودکار تلگرام درباره‌ی ورود و خروج پاک شوند."),
    "goodbye_on": ("toggle", "👋 خداحافظی", None, "وقتی کسی می‌رود پیام خداحافظی داده شود."),
    "captcha_on": ("toggle", "🤖 کپچا", None, "عضو جدید تا جواب یک جمع ساده را نزند نمی‌تواند پیام بدهد."),
    "captcha_time": ("dur", "⏳ مهلت", (60, 120, 180, 300, 600, 900, 1800, 3600), "بعد از این مدت، کسی که دکمه را نزده حذف می‌شود."),
    "warn_limit": ("num", "⚠️ تعداد اخطار", (1, 20), "با رسیدن به این تعداد اخطار، مجازات اعمال می‌شود."),
    "warn_mode": ("cycle", "🔨 مجازات", PUNISH, "کاری که در سقف اخطار انجام می‌شود."),
    "warn_time": ("dur", "⏳ مدت مجازات", (0, 3600, 21600, 43200, 86400, 259200, 604800, 2592000),
                  "مدت بن یا میوت در سقف اخطار (همیشه = دائمی)."),
    "warn_expire": ("dur", "🕰 انقضای اخطار", (0, 86400, 259200, 604800, 1209600, 2592000, 7776000),
                    "اخطارهای قدیمی‌تر از این مدت دیگر شمرده نمی‌شوند (هرگز = همیشه می‌مانند)."),
    "flood_limit": ("num", "🌊 حداکثر پیام", (0, 50), f"بیشتر از این تعداد پیام در {FLOOD_WINDOW} ثانیه = فلود (۰ = خاموش)."),
    "flood_mode": ("cycle", "🔨 مجازات", PUNISH, "کاری که با فلودکننده انجام می‌شود."),
    "flood_time": ("dur", "⏳ مدت مجازات", (0, 300, 600, 1800, 3600, 21600, 86400, 604800), "مدت بن یا میوت فلود (همیشه = دائمی)."),
    "bl_notice": ("toggle", "📢 پیام هشدار", None,
                  "بعد از حذف، در گروه نوشته می‌شود «کاربر @یوزرنیم، پیام شما به‌دلیل داشتن کلمه‌ی ممنوع حذف شد» "
                  "(بعد از یک دقیقه پاک می‌شود)."),
    "blocklist_mode": ("cycle", "🔨 برخورد بعد از تکرار", BL_MODES,
                       "پیام همیشه پاک می‌شود؛ این کار وقتی انجام می‌شود که کاربر به تعداد دفعات برسد."),
    "bl_strikes": ("num", "🔁 تعداد دفعات", (1, 10),
                   "چندمین بار در ۲۴ ساعت، برخورد انجام شود (بعدش شمارش از صفر شروع می‌شود)."),
    "bl_time": ("dur", "⏳ مدت مجازات", (0, 3600, 21600, 86400, 259200, 604800, 2592000),
                "مدت میوت یا بن (همیشه = دائمی)."),
    "lock_notice": ("toggle", "📢 پیام هشدار", None, ""),
    "newbie_time": ("dur", "🆕 محدودیت عضو جدید", (0, 3600, 21600, 43200, 86400, 259200, 604800),
                    "عضو تازه در این مدت فقط پیام متنی ساده می‌فرستد؛ لینک، فوروارد و رسانه‌اش پاک می‌شود "
                    "(خاموش = بدون محدودیت). کسی که مدیر اضافه‌اش کرده معاف است."),
    "clean_commands": ("dur", "🧹 پاک شدن دستورها", (0, 60, 300, 900, 1800, 3600),
                       "دستورهایی مثل /ban و /warn و جواب ربات به آن‌ها بعد از این مدت پاک شوند (خاموش = می‌مانند)."),
    "rules_rich": ("cycle", "🎨 شکل قوانین", LOOK, "نمایش /rules به‌صورت ساده یا ریچ."),
    "help_rich": ("cycle", "🎨 شکل راهنما", LOOK, "نمایش /help به‌صورت ساده یا ریچ."),
    "private_notices": ("toggle", "🙈 پیام خطا فقط برای خود شخص", None,
                        "پیام‌هایی مثل «این دستور فقط برای مدیران است» را فقط همان شخص می‌بیند (اگر تلگرام اجازه ندهد، "
                        "بعد از یک دقیقه پاک می‌شوند)."),
    "ai_on": ("toggle", "🧠 پاسخ هوش مصنوعی", None, "پاسخ خودکار به سؤال‌ها از روی داکیومنت پروژه در این گروه."),
    "ai_mention": ("toggle", "📣 جواب به منشن", None, "با منشن کردن @ربات و نوشتن سؤال، ربات پاسخ دهد."),
    "ai_reply": ("toggle", "↪️ جواب به ریپلای روی جواب ربات", None,
                 "ریپلای روی پاسخ هوش مصنوعی ربات به‌عنوان سؤال بعدی در نظر گرفته شود."),
    "ai_reply_ask": ("cycle", "↩️ /ask روی پیام دیگران", {"all": "👥 همه", "admins": "👮 فقط مدیران"},
                     "چه کسی می‌تواند با ریپلای /ask روی پیام دیگری از ربات بخواهد جواب دهد."),
    "ai_user_daily": ("num", "🔢 سؤال روزانه‌ی هر نفر", (1, 500), "حداکثر سؤال هر عضو در روز (مدیران نامحدودند)."),
    "ai_cooldown": ("dur", "⏳ فاصله‌ی دو سؤال", (0, 10, 30, 60, 300, 900),
                    "حداقل فاصله بین دو سؤال یک عضو (مدیران معاف‌اند)."),
    "ai_vision": ("toggle", "🖼 بررسی اسکرین‌شات", None,
                  "اگر سؤال همراه تصویر (مثلاً اسکرین‌شات خطا) باشد، تصویر هم به مدل داده شود (مدل باید بینایی داشته باشد)."),
    "ai_auto": ("dur", "🙋 جواب به سؤال‌های بی‌پاسخ", (0, 120, 300, 600, 1800, 3600),
                "اگر کسی به سؤال یک عضو جواب نداد، ربات بعد از این مدت خودش جواب می‌دهد (فقط اگر جواب را پیدا کند)."),
}

# section -> (title, keys, description)
SECTIONS: dict[str, tuple[str, tuple[str, ...], str]] = {
    "w": ("👋 خوش‌آمد و خداحافظی", ("welcome_on", "welcome_rich", "clean_welcome", "clean_service", "goodbye_on"), ""),
    "c": ("🤖 کپچا و عضو جدید", ("captcha_on", "captcha_time", "newbie_time"), ""),
    "wr": ("⚠️ اخطار", ("warn_limit", "warn_mode", "warn_time", "warn_expire"), ""),
    "f": ("🌊 ضد فلود", ("flood_limit", "flood_mode", "flood_time"), ""),
    "bl": ("🔞 کلمات ممنوع", ("bl_notice", "blocklist_mode", "bl_strikes", "bl_time"), ""),
    "r": ("📜 قوانین", ("rules_rich",), ""),
    "d": ("🎨 نمایش پیام‌ها", ("help_rich", "private_notices", "clean_commands"),
          "متن پیام‌ها (اخطار، بن، کپچا و …) و دکمه‌هایشان در فهرست گروه‌ها ← «✍️ متن‌ها و دکمه‌های گروه» ویرایش می‌شوند."),
    "ai": ("🧠 هوش مصنوعی", ("ai_on", "ai_mention", "ai_reply", "ai_reply_ask", "ai_user_daily", "ai_cooldown",
                            "ai_vision", "ai_auto"),
           "تنظیمات کلی، مدل‌ها و داکیومنت در «⚙️ تنظیمات ← 🧠 هوش مصنوعی» هستند."),
}
# where each key lives (for "back" after typing a value); "locks" = the locks screen
SECTION_OF = {k: sec for sec, (_, keys, _) in SECTIONS.items() for k in keys} | {"lock_notice": "locks"}
# a setting that only matters for some choices is shown only then (fewer buttons)
SHOWN_IF = {
    "warn_time": lambda c: c["warn_mode"] in ("ban", "mute"),
    "flood_time": lambda c: c["flood_mode"] in ("ban", "mute"),
    "bl_strikes": lambda c: c["blocklist_mode"] != "delete",
    "bl_time": lambda c: c["blocklist_mode"] in ("ban", "mute"),
    "captcha_time": lambda c: c["captcha_on"],
}
ZERO = {"warn_expire": "هرگز", "newbie_time": "خاموش", "clean_commands": "خاموش", "ai_cooldown": "بدون فاصله",
        "ai_auto": "خاموش"}     # a 0 duration means...
MAX_DUR = {"captcha_time": 86400, "clean_commands": 86400, "ai_cooldown": 3600, "ai_auto": 3600}


def visible(keys, conf: dict) -> list[str]:
    return [k for k in keys if SHOWN_IF.get(k, lambda c: True)(conf)]

WELCOME_VARS = {"first": "نام کوچک", "last": "نام خانوادگی", "fullname": "نام کامل", "username": "یوزرنیم (یا لینک نام)",
                "mention": "نام با لینک", "id": "آیدی عددی", "chatname": "نام گروه", "count": "تعداد اعضا"}
EDITABLE = {"welcome": ("👋 متن خوش‌آمد", "w", WELCOME_VARS), "goodbye": ("👋 متن خداحافظی", "w", WELCOME_VARS),
            "rules": ("📜 متن قوانین", "r", {})}


def value_label(key: str, v) -> str:
    kind, _, opts, _ = SPEC[key]
    if kind == "toggle":
        return ONOFF[bool(v)]
    if kind == "cycle":
        return opts.get(v, str(v))                       # (a None default look is labelled "🌐 پیش‌فرض")
    if kind == "dur":
        if not v and key in ZERO:
            return ZERO[key]
        return human_duration(int(v))
    if key == "flood_limit" and not v:
        return "خاموش"
    return str(v)


def setting_rows(cid: int, conf: dict, keys) -> list:
    rows = []
    for k in keys:
        kind, label, _, _ = SPEC[k]
        base = f"adm:gs:{cid}:{k}"
        shown = f"{label}: {value_label(k, conf[k])}"
        if kind in ("num", "dur"):
            # the label gets its own row (three buttons in a row cut it short on phones); ➖ / ➕ under it
            rows.append([ab(shown, f"{base}:n")])
            rows.append([ab("➖", f"{base}:-", "danger"), ab("➕", f"{base}:+", "success")])
        else:
            rows.append([ab(shown, f"{base}:t")])
    return rows


def step(key: str, cur, direction: int):
    kind, _, opts, _ = SPEC[key]
    if kind == "num":
        lo, hi = opts
        new = max(lo, min(hi, int(cur) + direction))
        if key == "flood_limit" and 0 < new < FLOOD_MIN:          # off <-> the smallest real limit, nothing between
            new = FLOOD_MIN if direction > 0 else 0
        return new
    steps = list(opts)
    if cur in steps:
        i = steps.index(cur) + direction
    else:                                         # a typed value between two steps
        i = sum(1 for s in steps if s < cur) - (1 if direction < 0 else 0)
    return steps[max(0, min(len(steps) - 1, i))]


async def group_row(ctx: AppContext, cid: int):
    return await ctx.db.fetchone("SELECT * FROM groups WHERE chat_id=?", (cid,))


# ---- the list --------------------------------------------------------------------------------------------------
async def list_screen(event, ctx: AppContext) -> None:
    rows_db = await ctx.db.fetchall("SELECT chat_id, title, active FROM groups ORDER BY active DESC, title")
    rows = [[ab(f"{'🟢' if g['active'] else '⚪️'} {g['title'] or g['chat_id']}", f"adm:g:{g['chat_id']}")]
            for g in rows_db]
    rows = paged(rows, "adm:gr")
    rows += [[ab("⚡️ پاسخ‌های سریع مشترک (همه‌ی گروه‌ها)", "adm:gq:0")],
             [ab("✍️ متن‌ها و دکمه‌های گروه", "adm:lk:group")],
             [ab(f"👥 افزودن ربات: {'همه' if ctx.settings.get('groups_open') else 'فقط ادمین‌های ربات'}", "adm:gr:open")],
             [ab(f"✨ اجازه‌ی پیام ریچ: {ONOFF[bool(ctx.settings.get('group_rich', True))]}", "adm:gr:rich")],
             [ab("🔙 بازگشت", "adm:set")]]
    lines = ["👥 <b>مدیریت گروه‌ها</b>", ""]
    if rows_db:
        lines.append("یک گروه را برای تنظیم انتخاب کنید. 🟢 فعال · ⚪️ ربات در گروه نیست (تنظیماتش نگه داشته شده).")
    else:
        lines.append("هنوز گروهی ثبت نشده. ربات را به گروه اضافه کنید و مدیرش کنید؛ گروه خودکار اینجا می‌آید.")
    lines += ["", "<b>⚡️ پاسخ‌های سریع مشترک</b> — در همه‌ی گروه‌ها کار می‌کنند (مثل <code>#باگ</code>).",
              "<b>👥 افزودن ربات</b> — چه کسی می‌تواند ربات را به گروه اضافه کند؛ در غیر این صورت ربات خارج می‌شود.",
              "<b>✨ اجازه‌ی پیام ریچ</b> — کلید اصلی؛ خودش چیزی را ریچ نمی‌کند. ریچ را در هر بخش جدا روشن کنید: "
              "هر پاسخ سریع («🎨 شکل» داخل همان پاسخ، یا «همه ریچ» در فهرست پاسخ‌ها)، خوش‌آمد، قوانین و راهنمای هر "
              "گروه. اگر این کلید خاموش شود همه‌چیز موقتاً ساده فرستاده می‌شود. پیام‌های مدیریتی (اخطار، بن، کپچا) "
              "همیشه ساده‌اند چون دکمه‌شان بعد از زدن، پیام را ویرایش می‌کند."]
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:gr")
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    await list_screen(cb, ctx)


@router.callback_query(F.data.in_({"adm:gr:open", "adm:gr:rich"}))
async def cb_global(cb: CallbackQuery, ctx: AppContext) -> None:
    key = "groups_open" if cb.data.endswith("open") else "group_rich"
    await history.set_bot(ctx, key, not ctx.settings.get(key, key == "group_rich"))
    await ctx.audit(cb.from_user.id, "setting", f"{key}={ctx.settings.get(key)}")
    await list_screen(cb, ctx)


# ---- one group ---------------------------------------------------------------------------------------------------
NEEDED = ("can_delete_messages", "can_restrict_members", "can_pin_messages")


async def rights_line(bot, cid: int) -> str:
    try:
        me = await bot.get_chat_member(cid, bot.id)
    except TelegramAPIError:
        return "⚠️ وضعیت ربات در گروه معلوم نیست (شاید ربات در گروه نیست)."
    if me.status == "creator":
        line = "✅ ربات همه‌ی دسترسی‌ها را دارد."
    elif me.status != "administrator":
        line = "⚠️ ربات <b>مدیر گروه نیست</b>؛ بیشتر قابلیت‌ها کار نمی‌کنند."
    else:
        missing = [RIGHTS_FA[r] for r in NEEDED if not getattr(me, r, False)]
        line = "✅ ربات دسترسی‌های لازم را دارد." if not missing else "⚠️ دسترسی‌های ناقص ربات: " + "، ".join(missing)
    if is_basic(cid):              # no "removed users" / "exceptions" lists and no muting there
        line += "\n\n" + BASIC_HINT
    return line


async def group_screen(event, ctx: AppContext, cid: int) -> None:
    g = await group_row(ctx, cid)
    if g is None:
        return await list_screen(event, ctx)
    conf = await groups(ctx).conf(cid)
    words = await ctx.db.scalar("SELECT COUNT(*) FROM group_blocklist WHERE chat_id=?", (cid,), 0)
    own = await ctx.db.scalar("SELECT COUNT(*) FROM group_replies WHERE chat_id=?", (cid,), 0)
    trusted = await ctx.db.scalar("SELECT COUNT(*) FROM group_approved WHERE chat_id=?", (cid,), 0)
    github = await ctx.db.scalar("SELECT COUNT(*) FROM gh_subs WHERE chat_id=?", (cid,), 0)
    mods = await ctx.db.scalar("SELECT COUNT(*) FROM group_mods WHERE chat_id=?", (cid,), 0)
    flood = f"{conf['flood_limit']} پیام" if conf["flood_limit"] else "خاموش"
    lines = [f"👥 <b>{esc(g['title'] or cid)}</b>", f"🆔 <code>{cid}</code>",
             await rights_line(event.bot, cid) if g["active"] else "⚪️ ربات الان در این گروه نیست.", "",
             f"👋 خوش‌آمد: {ONOFF[conf['welcome_on']]} · 🤖 کپچا: {ONOFF[conf['captcha_on']]}",
             f"⚠️ اخطار: {conf['warn_limit']} ← {PUNISH[conf['warn_mode']]} · 🌊 فلود: {flood}",
             f"🔐 قفل‌ها: {len(conf['locks'])} · 🔞 کلمات ممنوع: {words} · ⚡️ پاسخ سریع اختصاصی: {own}"]
    if conf["last_error"]:
        lines += ["", f"⚠️ <b>آخرین پیام ربات در این گروه فرستاده نشد</b> (خوش‌آمد / کپچا): "
                      f"<code>{esc(conf['last_error'])}</code>",
                  "<i>معمولاً یعنی ربات اجازه‌ی ارسال ندارد یا متن قالب نادرستی دارد. با اولین ارسال موفق پاک می‌شود.</i>"]
    b = f"adm:g:{cid}"
    rows = [[ab("👋 خوش‌آمد و خداحافظی", f"{b}:w"), ab("🤖 کپچا و عضو جدید", f"{b}:c")],
            [ab("⚠️ اخطار", f"{b}:wr"), ab("🔐 قفل‌ها", f"adm:gl:{cid}")],
            [ab("🌊 ضد فلود", f"{b}:f"), ab("🔞 کلمات ممنوع", f"{b}:bl")],
            [ab("⚡️ پاسخ سریع", f"adm:gq:{cid}"), ab("📜 قوانین", f"{b}:r")],
            [ab(f"✅ مورد اعتماد ({trusted})", f"adm:ga:{cid}"), ab("🎨 نمایش پیام‌ها", f"{b}:d")],
            [ab(f"🐙 گیت‌هاب ({github})", f"adm:ghg:{cid}"),
             ab("📒 کانال گزارش" + (" ✅" if conf.get("log_chat") else ""), f"adm:glog:{cid}")],
            [ab(f"🛡 مدیران محدود ({mods})", f"adm:gm:{cid}"),
             ab("🧠 هوش مصنوعی" + (" 🟢" if conf.get("ai_on") else ""), f"{b}:ai")],
            [ab("🛡 پروفایل آماده", f"adm:gp:{cid}"), ab("🧪 آزمایش قوانین", f"adm:gt:{cid}")],
            [ab("📜 تاریخچه", f"adm:gy:{cid}"), ab("📋 کپی از گروه دیگر", f"adm:gcp:{cid}")],
            [ab("🗑 حذف کامل گروه", f"{b}:del"), ab("🔙 بازگشت", "adm:gr")]]
    await show(event, "\n".join(lines), kb(*rows))


async def section_screen(event, ctx: AppContext, cid: int, sec: str) -> None:
    if await group_row(ctx, cid) is None:
        return await list_screen(event, ctx)
    title, keys, desc = SECTIONS[sec]
    conf = await groups(ctx).conf(cid)
    lines = [f"{title}", "برای تغییر روی هر مورد بزنید؛ ➖ / ➕ کم و زیاد می‌کند و لمس عدد، مقدار دقیق را می‌پرسد.", ""]
    lines += [f"• <b>{SPEC[k][1]}</b>: {SPEC[k][3]}" for k in keys]
    keys = visible(keys, conf)
    rows = setting_rows(cid, conf, keys)
    if sec == "w":
        lines += ["", "<b>متن خوش‌آمد:</b>", preview(conf["welcome"], 1200), "", "<b>متن خداحافظی:</b>",
                  preview(conf["goodbye"], 600)]
        rows.append([ab("✏️ متن خوش‌آمد", f"adm:ge:{cid}:welcome"), ab("✏️ متن خداحافظی", f"adm:ge:{cid}:goodbye")])
        rows.append([ab("♻️ خوش‌آمد پیش‌فرض", f"adm:ge:{cid}:welcome:x"),
                     ab("♻️ خداحافظی پیش‌فرض", f"adm:ge:{cid}:goodbye:x")])
    elif sec == "r":
        lines += ["", "<b>متن قوانین:</b>", preview(conf["rules"], 2000) or "<i>(ثبت نشده)</i>"]
        rows.append([ab("✏️ متن قوانین", f"adm:ge:{cid}:rules"), ab("🗑 پاک کردن قوانین", f"adm:ge:{cid}:rules:x")])
    elif sec == "bl":
        words = [r["word"] for r in await ctx.db.fetchall(
            "SELECT word FROM group_blocklist WHERE chat_id=? ORDER BY word", (cid,))]
        shown, size = [], 0
        for w in words:                                  # a long list is shown in part (the screen has a limit)
            size += len(w) + 40
            if size > 2000:
                break
            shown.append(f"<tg-spoiler>{esc(w)}</tg-spoiler>")
        more = f" … و {len(words) - len(shown)} کلمه‌ی دیگر" if len(shown) < len(words) else ""
        lines += ["", f"<b>کلمات ({len(words)}):</b>", ("، ".join(shown) + more) or "<i>(خالی)</i>",
                  "", "<i>هر کلمه یا عبارت کامل حساب می‌شود (مثلاً «کون» پیام «کونکش» را نمی‌گیرد؛ آن را جدا اضافه "
                      "کنید). ی/ي، ک/ك، نیم‌فاصله، حروف کشیده (کیررر)، حروف جدا (ک ی ر / ک.ی.ر) و عبارت بی‌فاصله "
                      "(کسکش برای «کس کش») هم گرفته می‌شوند. پیام ویرایش‌شده هم بررسی می‌شود. مدیران گروه معاف‌اند.</i>"]
        rows.append([ab("➕ افزودن کلمه", f"adm:gb:{cid}:add"), ab("➖ حذف کلمه", f"adm:gb:{cid}:rm")])
        rows.append([ab("♻️ فهرست پیش‌فرض", f"adm:gb:{cid}:reset")])
    if desc:
        lines += ["", f"<i>{desc}</i>"]
    rows.append([ab("🔙 بازگشت", f"adm:g:{cid}")])
    await show(event, join_fit(lines, 4000), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:g:-?\d+$"))
async def cb_group(cb: CallbackQuery, ctx: AppContext) -> None:
    await group_screen(cb, ctx, int(cb.data.split(":")[2]))


@router.callback_query(F.data.regexp(r"^adm:g:-?\d+:(w|c|wr|f|bl|r|d|ai)$"))
async def cb_section(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, cid, sec = cb.data.split(":")
    await section_screen(cb, ctx, int(cid), sec)


@router.callback_query(F.data.regexp(r"^adm:g:-?\d+:(del|delok)$"))
async def cb_delete(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, cid, action = cb.data.split(":")
    cid = int(cid)
    g = await group_row(ctx, cid)
    if g is None:
        return await list_screen(cb, ctx)
    if action == "del":
        return await show(cb, f"🗑 همه‌ی تنظیمات، اخطارها، پاسخ‌های سریع اختصاصی و کلمات ممنوع «{esc(g['title'])}» "
                              "برای همیشه پاک شود؟" + ("\nربات هم از گروه خارج می‌شود." if g["active"] else ""),
                          kb([ab("✅ بله، حذف شود", f"adm:g:{cid}:delok"), ab("↩️ نه", f"adm:g:{cid}")]))
    if g["active"]:
        try:
            await cb.bot.leave_chat(cid)
        except TelegramAPIError:
            pass
    await groups(ctx).forget(cid)
    await ctx.audit(cb.from_user.id, "group_delete", f"{cid} {g['title']}")
    await list_screen(cb, ctx)


# ---- changing a value ------------------------------------------------------------------------------------------
@router.callback_query(F.data.regexp(r"^adm:gs:-?\d+:\w+:[-+tn]$"))
async def cb_set(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, cid, key, op = cb.data.split(":")
    cid = int(cid)
    if key not in SPEC or await group_row(ctx, cid) is None:
        return await list_screen(cb, ctx)
    kind, label, opts, help_ = SPEC[key]
    cur = await groups(ctx).get(cid, key)
    sec = SECTION_OF[key]
    if op == "n":
        if kind == "num":
            lo, hi = opts
            hint = (f"یک عدد از {FLOOD_MIN} تا {hi} بفرستید (۰ = خاموش)." if key == "flood_limit"
                    else f"یک عدد از {lo} تا {hi} بفرستید.")
        else:
            hint = "مدت را بفرستید، مثلاً <code>90s</code>، <code>10m</code>، <code>2h</code>، <code>1d</code> یا <code>1w</code>" + \
                   ("؛ <code>0</code> = همیشه." if 0 in opts else ".")
        return await ask(cb, state, "gr_value", f"{label}\n<i>{help_}</i>\n\nمقدار فعلی: <b>{value_label(key, cur)}</b>\n{hint}",
                         f"adm:g:{cid}:{sec}", cid=cid, key=key)
    if kind == "toggle":
        new = not cur
    elif kind == "cycle":
        options = list(opts)
        new = options[(options.index(cur) + 1) % len(options)] if cur in options else options[0]
    else:
        new = step(key, cur, -1 if op == "-" else 1)
    if new != cur:
        await groups(ctx).set(cid, **{key: new})
        await ctx.audit(cb.from_user.id, "group_setting", f"{cid} {key}={new}")
    if sec == "locks":
        return await locks_screen(cb, ctx, cid)
    await section_screen(cb, ctx, cid, sec)


@on_input("gr_value")
async def in_value(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    cid, key = d["cid"], d["key"]
    kind, _, opts, _ = SPEC[key]
    raw = ascii_digits((msg.text or "").strip().lower())
    value = None
    if kind == "num":
        lo, hi = opts
        if raw.isdecimal() and lo <= int(raw) <= hi and not (key == "flood_limit" and 0 < int(raw) < FLOOD_MIN):
            value = int(raw)
        else:
            await flash(msg, f"⚠️ یک عدد از {FLOOD_MIN if key == 'flood_limit' else lo} تا {hi} بفرستید"
                             + (" (۰ = خاموش)." if key == "flood_limit" else "."))
    else:
        secs = 0 if raw == "0" else parse_duration(raw)
        hi = MAX_DUR.get(key, 366 * 86400)
        if secs is not None and ((secs == 0 and 0 in opts) or 30 <= secs <= hi):
            value = secs
        else:
            await flash(msg, "⚠️ مدت نامعتبر است (مثال: <code>10m</code>، <code>2h</code>، <code>1d</code>).")
    if value is not None and await group_row(ctx, cid) is not None:
        await groups(ctx).set(cid, **{key: value})
        await ctx.audit(msg.from_user.id, "group_setting", f"{cid} {key}={value}")
    await section_screen(msg, ctx, cid, SECTION_OF[key])


# ---- locks -------------------------------------------------------------------------------------------------------
LOCK_ORDER = ("link", "forward", "photo", "video", "gif", "sticker", "voice", "videonote", "audio", "document", "poll",
              "contact", "location", "game", "inline", "mention", "bots", "channel", "english", "emoji", "text", "all")


async def locks_screen(event, ctx: AppContext, cid: int) -> None:
    if await group_row(ctx, cid) is None:
        return await list_screen(event, ctx)
    conf = await groups(ctx).conf(cid)
    locks = conf["locks"]
    # red = locked, green = free (the words say it too, for apps that don't show button colours)
    cells = [ab(f"{LOCKS[k]}: {'قفل' if k in locks else 'آزاد'}", f"adm:gl:{cid}:{k}",
                "danger" if k in locks else "success") for k in LOCK_ORDER]
    rows = [cells[i:i + 2] for i in range(0, len(cells), 2)]
    rows += [[ab("⛔️ قفل همه‌ی رسانه‌ها", f"adm:gl:{cid}:_media", "danger"),
              ab("✅ آزاد کردن همه", f"adm:gl:{cid}:_none", "success")],
             [ab(f"📢 پیام هشدار: {ONOFF[bool(conf['lock_notice'])]}", f"adm:gs:{cid}:lock_notice:t")],
             [ab(f"🔗 لینک‌های مجاز ({len(conf['allowed_links'])})", f"adm:gk:{cid}")],
             [ab("🔙 بازگشت", f"adm:g:{cid}")]]
    await show(event, "🔐 <b>قفل‌ها</b>\n🔴 قرمز = قفل · 🟢 سبز = آزاد. با هر لمس وضعیت عوض می‌شود.\n"
                      "پیام قفل‌شده‌ی اعضا خودکار پاک می‌شود؛ مدیران گروه و کاربران مورد اعتماد معاف‌اند.\n\n"
                      "• <b>📢 پیام هشدار</b>: بعد از حذف، در گروه نوشته می‌شود «کاربر @یوزرنیم، ارسال لینک در این گروه "
                      "مجاز نیست» (بعد از یک دقیقه پاک می‌شود).\n"
                      "• <b>🔗 لینک‌های مجاز</b>: لینک‌ها و کانال‌هایی که با قفل لینک و منشن پاک نمی‌شوند.\n"
                      "• <b>هویت کانال</b>: پیامی که کسی با اسم کانالش در گروه می‌فرستد (کانال متصل به گروه معاف است).\n"
                      "<i>«همه‌ی پیام‌ها» یعنی فقط مدیران می‌توانند پیام بدهند.</i>", kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:gl:-?\d+$"))
async def cb_locks(cb: CallbackQuery, ctx: AppContext) -> None:
    await locks_screen(cb, ctx, int(cb.data.split(":")[2]))


@router.callback_query(F.data.regexp(r"^adm:gl:-?\d+:\w+$"))
async def cb_lock(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, cid, lock = cb.data.split(":")
    cid = int(cid)
    if await group_row(ctx, cid) is None:
        return await list_screen(cb, ctx)
    locks = await groups(ctx).get(cid, "locks")
    if lock == "_media":
        locks = list(dict.fromkeys(locks + list(MEDIA_LOCKS)))
    elif lock == "_none":
        locks = []
    elif lock in LOCKS:
        locks = [k for k in locks if k != lock] if lock in locks else locks + [lock]
    await groups(ctx).set(cid, locks=locks)
    await ctx.audit(cb.from_user.id, "group_setting", f"{cid} locks={','.join(locks)}")
    await locks_screen(cb, ctx, cid)


# ---- welcome / goodbye / rules texts --------------------------------------------------------------------------------
@router.callback_query(F.data.regexp(r"^adm:ge:-?\d+:(welcome|goodbye|rules)(:x)?$"))
async def cb_edit(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    cid, field = int(parts[2]), parts[3]
    if await group_row(ctx, cid) is None:
        return await list_screen(cb, ctx)
    title, sec, variables = EDITABLE[field]
    if len(parts) > 4:                            # back to the default / clear
        await groups(ctx).set(cid, **{field: DEFAULT_CONF[field]})
        await ctx.audit(cb.from_user.id, "group_setting", f"{cid} {field}=default")
        return await section_screen(cb, ctx, cid, sec)
    lines = [f"✏️ <b>{title}</b>"]
    if variables:
        lines += ["", "شورت‌کدها (با لمس کپی می‌شوند و داخل متن کار می‌کنند):", var_lines(variables)]
    lines += ["", "متن جدید را بفرستید.", "<i>بولد، ایتالیک، لینک و ایموجی پریمیوم حفظ می‌شود.</i>",
              "", "👇 متن فعلی در پیام زیر است: آن را نگه دارید ← «کپی»، ویرایش کنید و بفرستید."]
    await ask(cb, state, "gr_text", "\n".join(lines), f"adm:g:{cid}:{sec}",
              current=await groups(ctx).get(cid, field), cid=cid, field=field)


@on_input("gr_text")
async def in_text(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    cid, field = d["cid"], d["field"]
    _, sec, variables = EDITABLE[field]
    if not msg.text:
        await flash(msg, "⚠️ متن را به‌صورت پیام متنی بفرستید.")
    elif (problem := length_problem(normalize_vars(typed_html(msg)).strip())):
        return await ask(msg, state, "gr_text", problem, f"adm:g:{cid}:{sec}", cid=cid, field=field)
    elif await group_row(ctx, cid) is not None:
        value = normalize_vars(typed_html(msg)).strip()
        await groups(ctx).set(cid, **{field: value})
        await ctx.audit(msg.from_user.id, "group_setting", f"{cid} {field}")
        bad = unknown_vars(value, variables)
        if bad:
            await flash(msg, "⚠️ این شورت‌کدها شناخته نشدند و همان‌طور نمایش داده می‌شوند: "
                        + "، ".join(f"<code>{{{esc(b)}}}</code>" for b in bad), seconds=30)
        else:
            await flash(msg, "✅ ذخیره شد.", seconds=5)
    await section_screen(msg, ctx, cid, sec)


# ---- blocklist -----------------------------------------------------------------------------------------------------
@router.callback_query(F.data.regexp(r"^adm:gb:-?\d+:(add|rm|reset|resetok)$"))
async def cb_blocklist(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, cid, action = cb.data.split(":")
    cid = int(cid)
    if await group_row(ctx, cid) is None:
        return await list_screen(cb, ctx)
    back = f"adm:g:{cid}:bl"
    if action in ("add", "rm"):
        verb = "اضافه" if action == "add" else "حذف"
        return await ask(cb, state, "gr_words", f"🚫 کلمه‌هایی که باید {verb} شوند را بفرستید.\n"
                         "چند کلمه را با ویرگول «،» یا هر کدام در یک خط جدا کنید.", back, cid=cid, add=action == "add")
    if action == "reset":
        return await show(cb, f"♻️ فهرست کلمات ممنوع این گروه با فهرست پیش‌فرض ({len(DEFAULT_BLOCKLIST)} کلمه) "
                              "جایگزین شود؟ کلمه‌هایی که خودتان اضافه کرده‌اید حذف می‌شوند.",
                          kb([ab("✅ بله", f"adm:gb:{cid}:resetok"), ab("↩️ نه", back)]))
    await groups(ctx).reset_blocklist(cid)
    await ctx.audit(cb.from_user.id, "group_setting", f"{cid} blocklist=default")
    await section_screen(cb, ctx, cid, "bl")


@on_input("gr_words")
async def in_words(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    cid = d["cid"]
    words = split_words(msg.text)
    if words and await group_row(ctx, cid) is not None:
        n = await (add_words if d["add"] else remove_words)(ctx, cid, words)
        await ctx.audit(msg.from_user.id, "group_setting", f"{cid} blocklist {'+' if d['add'] else '-'}{n}")
        await flash(msg, f"✅ {n} کلمه {'اضافه' if d['add'] else 'حذف'} شد.", seconds=5)
    await section_screen(msg, ctx, cid, "bl")



# ---- allowed links ------------------------------------------------------------------------------------------------
async def links_screen(event, ctx: AppContext, cid: int) -> None:
    if await group_row(ctx, cid) is None:
        return await list_screen(event, ctx)
    allowed = await groups(ctx).get(cid, "allowed_links")
    rows = paged([[ab(f"❌ {e}", f"adm:gk:{cid}:x:{i}:{tag(e)}")] for i, e in enumerate(allowed)], f"adm:gk:{cid}",
                 stay=True)
    rows += [[ab("➕ افزودن", f"adm:gk:{cid}:add")], [ab("🔙 بازگشت", f"adm:gl:{cid}")]]
    await show(event, "🔗 <b>لینک‌های مجاز</b>\n"
                      "وقتی قفل لینک یا منشن روشن است، این‌ها پاک نمی‌شوند (مثلاً کانال یا سایت خود گروه).\n\n"
                      "• <code>@MyChannel</code> یا <code>t.me/MyChannel</code> ← فقط همین کانال (لینک و منشنش)\n"
                      "• <code>example.com</code> ← این سایت و زیردامنه‌هایش\n\n"
                      + (f"{len(allowed)} مورد؛ برای حذف روی هر کدام بزنید." if allowed else "<i>(خالی)</i>"),
               kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:gk:-?\d+(:add|:x:\d+(:\w+)?)?$"))
async def cb_links(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    cid = int(parts[2])
    if await group_row(ctx, cid) is None:
        return await list_screen(cb, ctx)
    if len(parts) > 3 and parts[3] == "add":
        return await ask(cb, state, "gr_links", "🔗 لینک، دامنه یا @کانال مجاز را بفرستید؛ چند مورد را با فاصله، "
                         "ویرگول یا خط جدید جدا کنید.\nمثال: <code>@MyChannel example.com</code>", f"adm:gk:{cid}",
                         cid=cid)
    if len(parts) > 4:
        allowed = await groups(ctx).get(cid, "allowed_links")
        i = int(parts[4])
        if i < len(allowed) and (len(parts) < 6 or parts[5] == tag(allowed[i])):
            gone = allowed.pop(i)
            await groups(ctx).set(cid, allowed_links=allowed)
            await ctx.audit(cb.from_user.id, "group_setting", f"{cid} allowed_links -{gone}")
    await links_screen(cb, ctx, cid)


@on_input("gr_links")
async def in_links(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    import re
    cid = d["cid"]
    entries = [clean_allowed(w) for w in re.split(r"[\s,،]+", msg.text or "") if w]
    good = [e for e in entries if e]
    if not good:
        await flash(msg, "⚠️ لینک معتبری پیدا نشد. مثال: <code>@MyChannel</code> یا <code>example.com</code>")
    elif await group_row(ctx, cid) is not None:
        allowed = list(dict.fromkeys(await groups(ctx).get(cid, "allowed_links") + good))[:100]
        await groups(ctx).set(cid, allowed_links=allowed)
        await ctx.audit(msg.from_user.id, "group_setting", f"{cid} allowed_links +{' '.join(good)}")
        bad = len(entries) - len(good)
        await flash(msg, f"✅ {len(good)} مورد اضافه شد." + (f" ({bad} مورد معتبر نبود.)" if bad else ""), seconds=6)
    await links_screen(msg, ctx, cid)


# ---- trusted members ----------------------------------------------------------------------------------------------
async def approved_screen(event, ctx: AppContext, cid: int) -> None:
    if await group_row(ctx, cid) is None:
        return await list_screen(event, ctx)
    people = await ctx.db.fetchall("SELECT user_id, name FROM group_approved WHERE chat_id=? ORDER BY ts", (cid,))
    rows = [[ab(f"❌ {p['name'] or p['user_id']}", f"adm:ga:{cid}:x:{p['user_id']}")] for p in people]
    rows = paged(rows, f"adm:ga:{cid}", stay=True)
    rows += [[ab("➕ افزودن", f"adm:ga:{cid}:add")], [ab("🔙 بازگشت", f"adm:g:{cid}")]]
    await show(event, "✅ <b>کاربران مورد اعتماد</b>\n"
                      "از قفل‌ها، کلمات ممنوع، ضد فلود و محدودیت عضو جدید معاف‌اند (ولی مدیر نیستند).\n"
                      "در گروه: ریپلای روی پیام کاربر و <code>/approve</code> · برداشتن: <code>/unapprove</code>\n\n"
                      + (f"{len(people)} نفر؛ برای برداشتن روی هر کدام بزنید." if people else "<i>(هنوز کسی نیست)</i>"),
               kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ga:-?\d+(:add|:x:\d+)?$"))
async def cb_approved(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    cid = int(parts[2])
    if await group_row(ctx, cid) is None:
        return await list_screen(cb, ctx)
    if len(parts) > 3 and parts[3] == "add":
        return await ask(cb, state, "gr_approve", "✅ آیدی عددی یا @یوزرنیم کاربر را بفرستید.\n"
                         "<i>یوزرنیم فقط برای کسی پیدا می‌شود که ربات قبلاً در این گروه دیده باشد؛ "
                         "مطمئن‌ترین راه ریپلای و <code>/approve</code> در خود گروه است.</i>", f"adm:ga:{cid}", cid=cid)
    if len(parts) > 4:
        uid = int(parts[4])
        if await groups(ctx).unapprove(cid, uid):
            await ctx.audit(cb.from_user.id, "group_setting", f"{cid} unapprove {uid}")
    await approved_screen(cb, ctx, cid)


@on_input("gr_approve")
async def in_approve(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    cid = d["cid"]
    raw = ascii_digits((msg.text or "").strip())
    g = groups(ctx)
    found = None
    if raw.startswith("@") and len(raw) > 1:
        found = await g.by_username(cid, raw)
    elif raw.isdecimal() and 0 < int(raw) < 10 ** 18:
        found = (int(raw), await g.name_of(cid, int(raw)) or raw)
    if found is None:
        await flash(msg, "⚠️ کاربر پیدا نشد. آیدی عددی بفرستید یا در گروه روی پیامش <code>/approve</code> بزنید.")
    elif found[0] == msg.bot.id:
        await flash(msg, "⚠️ ربات خودش معاف است.")
    elif await group_row(ctx, cid) is not None:
        await g.approve(cid, found[0], found[1], msg.from_user.id)
        await ctx.audit(msg.from_user.id, "group_setting", f"{cid} approve {found[0]}")
        await flash(msg, f"✅ {esc(found[1])} مورد اعتماد شد.", seconds=6)
    await approved_screen(msg, ctx, cid)


# ---- limited admins (/promote): what each one may do -------------------------------------------------------------
_mods_lock = asyncio.Lock()
NO_MODS = "⛔️ فقط مالک ربات یا مدیری که در خود گروه دسترسی «افزودن مدیر» دارد می‌تواند مدیرها را تغییر دهد."


async def may_manage(bot, ctx: AppContext, cid: int, uid: int) -> bool:
    """The panel gives nobody power over a group's admins that they lack there, except the bot's owner."""
    return await ctx.role_of(uid) == "owner" or await is_admin(bot, cid, uid, "can_promote_members")


NOT_YOURS = "⛔️ این دسترسی را خودتان در گروه ندارید."


async def _may_give(cb: CallbackQuery, ctx: AppContext, cid: int, key: str) -> bool:
    return await ctx.role_of(cb.from_user.id) == "owner" or bool(await grantable(cb.bot, cid, cb.from_user.id, {key}))


async def other_admins(bot, cid: int, limited: set[int]) -> list[str]:
    """Lines for the admins made in Telegram itself: shown, but the bot can't change what they may do."""
    try:
        found = await bot.get_chat_administrators(cid)
    except TelegramAPIError:
        return ["", "⚠️ فهرست مدیران گروه از تلگرام گرفته نشد."]
    people = [a for a in found if not a.user.is_bot and a.user.id not in limited]
    if not people:
        return []
    lines = ["", "👮 <b>مدیران دیگر گروه</b> (از خود تلگرام؛ فقط همان‌جا قابل تغییرند):"]
    for a in sorted(people, key=lambda a: a.status != "creator"):
        who = "<i>مدیر ناشناس</i>" if getattr(a, "is_anonymous", False) else \
            f"{esc(a.user.full_name)} (<code>{a.user.id}</code>)"
        lines.append(f"{'👑' if a.status == 'creator' else '•'} {who}")
    return lines


async def mods_screen(event, ctx: AppContext, cid: int) -> None:
    if await group_row(ctx, cid) is None:
        return await list_screen(event, ctx)
    people = await groups(ctx).mods(cid)
    rows = [[ab(f"🛡 {p['name'] or p['user_id']}", f"adm:gm:{cid}:{p['user_id']}")] for p in people]
    rows = paged(rows, f"adm:gm:{cid}", stay=True)
    rows += [[ab("➕ افزودن مدیر", f"adm:gm:{cid}:add"), ab("⚙️ دسترسی‌های پیش‌فرض", f"adm:gm:{cid}:def")],
             [ab("🔙 بازگشت", f"adm:g:{cid}")]]
    lines = ["🛡 <b>مدیران محدود</b>",
             "در گروه: ریپلای روی پیام شخص و <code>/promote</code> · برداشتن: <code>/demote</code>", "",
             "برای تعیین دسترسی‌ها روی هر نفر بزنید." if people else "<i>(هنوز کسی نیست)</i>"]
    await show(event, join_fit(lines + await other_admins(event.bot, cid, {p["user_id"] for p in people})), kb(*rows))


def perm_rows(perms: set[str], cb: str) -> list[list]:
    """A switch for each permission, two in a row."""
    switches = [ab(f"{'✅' if key in perms else '❌'} {label}", f"{cb}:{key}") for key, (label, _) in MOD_PERMS.items()]
    return [switches[i:i + 2] for i in range(0, len(switches), 2)]


async def default_screen(event, ctx: AppContext, cid: int) -> None:
    rows = perm_rows(await default_perms(ctx, cid), f"adm:gm:{cid}:def")
    await show(event, "⚙️ <b>دسترسی‌های پیش‌فرض مدیران</b>\n"
                      "هر کس از این به بعد با <code>/promote</code> یا «➕ افزودن مدیر» مدیر این گروه شود، همین دسترسی‌ها "
                      "را می‌گیرد. بعداً می‌توانید دسترسی هر نفر را جدا تغییر دهید.\n\n"
                      "<i>مدیران فعلی تغییری نمی‌کنند. غیر از مالک ربات، هر کس فقط دسترسی‌هایی را می‌دهد که خودش در گروه "
                      "دارد.</i>", kb(*rows, [ab("🔙 بازگشت", f"adm:gm:{cid}")]))


async def mod_screen(event, ctx: AppContext, cid: int, uid: int) -> None:
    perms = await groups(ctx).mod_perms(cid, uid) if await group_row(ctx, cid) is not None else None
    if perms is None:
        return await mods_screen(event, ctx, cid)
    name = next((p["name"] for p in await groups(ctx).mods(cid) if p["user_id"] == uid), "") or uid
    rows = perm_rows(perms, f"adm:gm:{cid}:{uid}")
    rows += [[ab("🗑 برداشتن از مدیریت", f"adm:gm:{cid}:{uid}:off", "danger")], [ab("🔙 بازگشت", f"adm:gm:{cid}")]]
    await show(event, f"🛡 <b>{esc(name)}</b> (<code>{uid}</code>)\nبرای روشن و خاموش کردن هر دسترسی روی آن بزنید.\n\n"
                      "<i>«بن» و «میوت» در تلگرام یک دسترسی‌اند (محدود کردن اعضا): با هر کدام، شخص می‌تواند هر دو کار "
                      "را از منوی خود تلگرام هم انجام دهد. دستورهای ربات دقیقاً طبق همین کلیدها کار می‌کنند.</i>",
               kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:gm:-?\d+(:add|:(\d+|def)(:\w+)?)?$"))
async def cb_mods(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    cid = int(parts[2])
    if await group_row(ctx, cid) is None:
        return await list_screen(cb, ctx)
    if len(parts) < 4:
        return await mods_screen(cb, ctx, cid)
    if len(parts) > 4 or parts[3] == "add":
        if not await may_manage(cb.bot, ctx, cid, cb.from_user.id):
            return await cb.answer(NO_MODS, show_alert=True)
    if parts[3] == "add":
        return await ask(cb, state, "gr_mod", "🛡 آیدی عددی یا @یوزرنیم عضوی را که باید مدیر شود بفرستید.\n"
                         "<i>شخص باید عضو گروه باشد. یوزرنیم فقط برای کسی پیدا می‌شود که ربات قبلاً دیده باشد.</i>",
                         f"adm:gm:{cid}", cid=cid)
    key = parts[4] if len(parts) > 4 else ""
    if parts[3] == "def":
        async with _mods_lock:
            perms = await default_perms(ctx, cid)
            if key in MOD_PERMS:
                if key not in perms and not await _may_give(cb, ctx, cid, key):
                    return await cb.answer(NOT_YOURS, show_alert=True)
                if perms == {key}:
                    return await cb.answer("⚠️ حداقل یک دسترسی باید روشن بماند.", show_alert=True)
                await groups(ctx).set(cid, mod_default=sorted(perms ^ {key}))
                await ctx.audit(cb.from_user.id, "group_setting", f"{cid} mod_default {key}")
        return await default_screen(cb, ctx, cid)
    uid = int(parts[3])
    async with _mods_lock:                           # two quick taps must not undo each other
        perms = await groups(ctx).mod_perms(cid, uid)
        if perms is not None and key in MOD_PERMS and key not in perms and \
                not await _may_give(cb, ctx, cid, key):
            return await cb.answer(NOT_YOURS, show_alert=True)
        if perms is not None and (key == "off" or key in MOD_PERMS):
            try:
                if key == "off":
                    await end_mod(cb.bot, cid, uid)
                else:
                    await set_mod_rights(cb.bot, cid, uid, perms ^ {key})
                    name = next((p["name"] for p in await groups(ctx).mods(cid) if p["user_id"] == uid), "")
                    await groups(ctx).set_mod(cid, uid, name, perms ^ {key}, cb.from_user.id)
            except TelegramAPIError as e:
                return await cb.answer(f"⚠️ تلگرام نپذیرفت: {e.message}"[:200], show_alert=True)
            await ctx.audit(cb.from_user.id, "group_setting", f"{cid} mod {uid} {key}")
    await mod_screen(cb, ctx, cid, uid)


@on_input("gr_mod")
async def in_mod(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    cid = d["cid"]
    uid = await _add_mod(msg, ctx, cid)
    if uid is None:
        await mods_screen(msg, ctx, cid)
    else:
        await mod_screen(msg, ctx, cid, uid)


async def _add_mod(msg: Message, ctx: AppContext, cid: int) -> int | None:
    """Make the person named in `msg` a limited admin; their id, or None (and the sender is told why not)."""
    if await group_row(ctx, cid) is None:
        return None
    if not await may_manage(msg.bot, ctx, cid, msg.from_user.id):
        await flash(msg, NO_MODS)
        return None
    raw = ascii_digits((msg.text or "").strip())
    uid = None
    if raw.startswith("@") and len(raw) > 1:
        uid = (await groups(ctx).by_username(cid, raw) or (None,))[0]
    elif raw.isdecimal() and 0 < int(raw) < 10 ** 18:
        uid = int(raw)
    if uid is None:
        await flash(msg, "⚠️ کاربر پیدا نشد. آیدی عددی بفرستید یا در گروه روی پیامش <code>/promote</code> بزنید.")
        return None
    try:
        m = await msg.bot.get_chat_member(cid, uid)          # who they are now: the username may be someone else's
    except TelegramAPIError as e:
        await flash(msg, telegram_error(e))
        return None
    if raw.startswith("@") and (m.user.username or "").lower() != raw[1:].lower():
        await flash(msg, "⚠️ این یوزرنیم دیگر مال کسی که ربات می‌شناسد نیست. آیدی عددی‌اش را بفرستید.")
        return None
    if m.user.is_bot or uid == msg.from_user.id:
        await flash(msg, "⚠️ این کار فقط برای یک عضو دیگر گروه (نه ربات و نه خودتان) است.")
        return None
    if m.status in ("left", "kicked") or (m.status == "restricted" and not getattr(m, "is_member", False)):
        await flash(msg, "⚠️ این شخص الان عضو گروه نیست.")
        return None
    who = Target.of(m.user)
    try:
        async with _mods_lock:
            perms = await make_mod(msg.bot, ctx, cid, uid, who.name, msg.from_user.id,
                                   everything=await ctx.role_of(msg.from_user.id) == "owner")
    except TelegramAPIError as e:
        await flash(msg, telegram_error(e))
        return None
    if not perms:
        await flash(msg, NOTHING_TO_GIVE if perms is not None else
                    "ℹ️ این شخص از قبل در تلگرام مدیر است. برای محدود کردنش، اول در تلگرام از مدیریت برش دارید.")
        return None
    await ctx.audit(msg.from_user.id, "group_setting", f"{cid} mod {uid} add")
    await modlog(msg.bot, ctx, cid, "promote", who, by=Target.of(msg.from_user).handle)
    await flash(msg, f"✅ {who.handle} مدیر شد. دسترسی‌هایش را همین‌جا تعیین کنید.", seconds=6)
    return uid


# ---- the moderation log channel (group/modlog.py) -------------------------------------------------------------------
async def log_screen(event, ctx: AppContext, cid: int) -> None:
    if await group_row(ctx, cid) is None:
        return await list_screen(event, ctx)
    conf = await groups(ctx).conf(cid)
    rows = [[ab("✏️ تعیین کانال" if not conf.get("log_chat") else "✏️ تغییر کانال", f"adm:glog:{cid}:set")]]
    if conf.get("log_chat"):
        rows.append([ab("🗑 برداشتن کانال گزارش", f"adm:glog:{cid}:rm", "danger")])
    rows.append([ab("🔙 بازگشت", f"adm:g:{cid}")])
    now = (f"<b>{esc(conf.get('log_title') or '')}</b> (<code>{conf['log_chat']}</code>)" if conf.get("log_chat")
           else "<i>(تعیین نشده)</i>")
    await show(event, "📒 <b>کانال گزارش مدیریت</b>\n"
                      "هر بن، میوت، اخراج، اخطار، فلود، کلمه‌ی ممنوع، کپچا و پاک‌سازی این گروه در این کانال هم ثبت "
                      "می‌شود؛ حتی وقتی پیام‌های گروه پاک شده‌اند، سابقه می‌ماند.\n\n"
                      f"کانال فعلی: {now}\n\n"
                      "<i>ربات باید ادمین آن کانال باشد (با اجازه‌ی ارسال پیام). در خود گروه هم می‌شود: "
                      "<code>/setlog @MyLogChannel</code></i>", kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:glog:-?\d+(:set|:rm)?$"))
async def cb_log(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    cid = int(parts[2])
    if await group_row(ctx, cid) is None:
        return await list_screen(cb, ctx)
    action = parts[3] if len(parts) > 3 else ""
    if action == "set":
        return await ask(cb, state, "gr_log", "📒 آیدی عددی کانال گزارش (مثل <code>-1001234567890</code>) یا "
                         "@یوزرنیمش را بفرستید.\n<i>اول ربات را ادمین آن کانال کنید.</i>", f"adm:glog:{cid}", cid=cid)
    if action == "rm":
        await groups(ctx).set(cid, log_chat=None, log_title="")
        await ctx.audit(cb.from_user.id, "group_setting", f"{cid} log_chat=-")
    await log_screen(cb, ctx, cid)


@on_input("gr_log")
async def in_log(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    from ...group.modlog import set_log_chat
    cid = d["cid"]
    if await group_row(ctx, cid) is not None:
        ok, html_text = await set_log_chat(msg.bot, ctx, cid, msg.text or "")
        if ok:
            await ctx.audit(msg.from_user.id, "group_setting", f"{cid} log_chat={(msg.text or '').strip()[:60]}")
        await flash(msg, html_text, seconds=6 if ok else 10)
    await log_screen(msg, ctx, cid)


# ---- copying another group's settings ----------------------------------------------------------------------------
async def copy_screen(event, ctx: AppContext, cid: int) -> None:
    g = await group_row(ctx, cid)
    if g is None:
        return await list_screen(event, ctx)
    others = await ctx.db.fetchall("SELECT chat_id, title, active FROM groups WHERE chat_id<>? "
                                   "ORDER BY active DESC, title", (cid,))
    rows = [[ab(f"{'🟢' if o['active'] else '⚪️'} {o['title'] or o['chat_id']}", f"adm:gcp:{cid}:{o['chat_id']}")]
            for o in others]
    rows = paged(rows, f"adm:gcp:{cid}")
    rows.append([ab("🔙 بازگشت", f"adm:g:{cid}")])
    await show(event, f"📋 <b>کپی تنظیمات به «{esc(g['title'] or cid)}»</b>\n"
                      "تنظیمات کدام گروه اینجا کپی شود؟ همه‌ی تنظیمات (قفل‌ها، کپچا، اخطار، فلود، خوش‌آمد، قوانین، "
                      "لینک‌های مجاز) و فهرست کلمات ممنوع جایگزین می‌شوند.\n"
                      "<i>کانال گزارش، اخطارها، اعضای مورد اعتماد و پاسخ‌های سریع این گروه تغییری نمی‌کنند.</i>"
                      + ("" if others else "\n\n<i>گروه دیگری ثبت نشده است.</i>"), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:gcp:-?\d+(:-?\d+(:ok)?)?$"))
async def cb_copy(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    cid = int(parts[2])
    g = await group_row(ctx, cid)
    if g is None:
        return await list_screen(cb, ctx)
    if len(parts) == 3:
        return await copy_screen(cb, ctx, cid)
    src = int(parts[3])
    s = await group_row(ctx, src)
    if s is None or src == cid:
        return await copy_screen(cb, ctx, cid)
    if len(parts) == 4:
        return await show(cb, f"📋 تنظیمات «{esc(s['title'] or src)}» روی «{esc(g['title'] or cid)}» نوشته شود؟\n"
                              "<i>تنظیمات فعلی این گروه و کلمات ممنوعش جایگزین می‌شوند.</i>",
                          kb([ab("✅ بله، کپی شود", f"adm:gcp:{cid}:{src}:ok", "success"),
                              ab("↩️ نه", f"adm:gcp:{cid}")]))
    words = await groups(ctx).copy_settings(src, cid)
    await ctx.audit(cb.from_user.id, "group_copy", f"{src} -> {cid}")
    await cb.answer(f"✅ کپی شد ({words} کلمه‌ی ممنوع).", show_alert=False)
    await group_screen(cb, ctx, cid)
