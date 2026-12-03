"""👥 Groups: every setting of every managed group, changed with one tap (➖/➕ for numbers and durations, a tap
toggles or moves to the next option), plus the texts each group has (welcome, goodbye, rules), the blocklist and
the locks. Quick replies have their own screens (groups_quick_ui)."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc, join_fit, normalize_vars, preview, typed_html, unknown_vars, var_lines
from ...core.utils import ascii_digits
from ...group.render import length_problem
from ...group.common import RIGHTS_FA, groups, human_duration, parse_duration
from ...group.content import add_words, remove_words, split_words
from ...group.protect import FLOOD_MIN, FLOOD_WINDOW, LOCKS, MEDIA_LOCKS
from ...group.store import DEFAULT_BLOCKLIST, DEFAULT_CONF
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-groups"), "settings")

ONOFF = {True: "🟢 روشن", False: "⚪️ خاموش"}
LOOK = {False: "📄 ساده", True: "✨ ریچ"}
PUNISH = {"ban": "🚫 بن", "mute": "🔇 میوت", "kick": "👢 کیک"}
BL_MODES = {"delete": "🗑 فقط حذف پیام", "warn": "⚠️ حذف + اخطار", "mute": "🔇 حذف + میوت", "kick": "👢 حذف + کیک",
            "ban": "🚫 حذف + بن"}

# key -> (kind, button label, options / steps, explanation)
#   toggle: tap switches · cycle: tap moves to the next option · num: ➖/➕ (lo, hi) · dur: ➖/➕ over the steps
SPEC: dict[str, tuple] = {
    "welcome_on": ("toggle", "👋 خوش‌آمد", None, "به هر عضو جدید پیام خوش‌آمد داده شود."),
    "welcome_rich": ("cycle", "🎨 شکل خوش‌آمد", LOOK, "ساده = پیام معمولی؛ ریچ = پیام ریچ تلگرام."),
    "clean_welcome": ("toggle", "🧹 فقط آخرین خوش‌آمد", None, "با آمدن عضو جدید، خوش‌آمد قبلی پاک شود."),
    "clean_service": ("toggle", "🧽 حذف «عضو شد / رفت»", None, "پیام‌های خودکار تلگرام درباره‌ی ورود و خروج پاک شوند."),
    "goodbye_on": ("toggle", "👋 خداحافظی", None, "وقتی کسی می‌رود پیام خداحافظی داده شود."),
    "captcha_on": ("toggle", "🤖 کپچا", None, "عضو جدید تا دکمه‌ی «من ربات نیستم» را نزند نمی‌تواند پیام بدهد."),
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
    "blocklist_mode": ("cycle", "🔨 برخورد", BL_MODES, "پیام در همه‌ی حالت‌ها پاک می‌شود."),
    "rules_rich": ("cycle", "🎨 شکل قوانین", LOOK, "نمایش /rules به‌صورت ساده یا ریچ."),
    "help_rich": ("cycle", "🎨 شکل راهنما", LOOK, "نمایش /help به‌صورت ساده یا ریچ."),
    "private_notices": ("toggle", "🙈 پیام خطا فقط برای خود شخص", None,
                        "پیام‌هایی مثل «این دستور فقط برای مدیران است» را فقط همان شخص می‌بیند (اگر تلگرام اجازه ندهد، "
                        "بعد از یک دقیقه پاک می‌شوند)."),
}

# section -> (title, keys, description)
SECTIONS: dict[str, tuple[str, tuple[str, ...], str]] = {
    "w": ("👋 خوش‌آمد و خداحافظی", ("welcome_on", "welcome_rich", "clean_welcome", "clean_service", "goodbye_on"), ""),
    "c": ("🤖 کپچا", ("captcha_on", "captcha_time"), ""),
    "wr": ("⚠️ اخطار", ("warn_limit", "warn_mode", "warn_time", "warn_expire"), ""),
    "f": ("🌊 ضد فلود", ("flood_limit", "flood_mode", "flood_time"), ""),
    "bl": ("🔞 کلمات ممنوع", ("blocklist_mode",), ""),
    "r": ("📜 قوانین", ("rules_rich",), ""),
    "d": ("🎨 نمایش پیام‌ها", ("help_rich", "private_notices"),
          "متن پیام‌ها (اخطار، بن، کپچا و …) و دکمه‌هایشان در فهرست گروه‌ها ← «✍️ متن‌ها و دکمه‌های گروه» ویرایش می‌شوند."),
}
# where each key lives (for "back" after typing a value)
SECTION_OF = {k: sec for sec, (_, keys, _) in SECTIONS.items() for k in keys}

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
        if key == "warn_expire" and not v:
            return "هرگز"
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
    if key == "group_rich":
        await ctx.settings.set(key, not ctx.settings.get(key, True))
    else:
        await ctx.settings.toggle(key)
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
        return "✅ ربات همه‌ی دسترسی‌ها را دارد."
    if me.status != "administrator":
        return "⚠️ ربات <b>مدیر گروه نیست</b>؛ بیشتر قابلیت‌ها کار نمی‌کنند."
    missing = [RIGHTS_FA[r] for r in NEEDED if not getattr(me, r, False)]
    return "✅ ربات دسترسی‌های لازم را دارد." if not missing else "⚠️ دسترسی‌های ناقص ربات: " + "، ".join(missing)


async def group_screen(event, ctx: AppContext, cid: int) -> None:
    g = await group_row(ctx, cid)
    if g is None:
        return await list_screen(event, ctx)
    conf = await groups(ctx).conf(cid)
    words = await ctx.db.scalar("SELECT COUNT(*) FROM group_blocklist WHERE chat_id=?", (cid,), 0)
    own = await ctx.db.scalar("SELECT COUNT(*) FROM group_replies WHERE chat_id=?", (cid,), 0)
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
    rows = [[ab("👋 خوش‌آمد و خداحافظی", f"{b}:w"), ab("🤖 کپچا", f"{b}:c")],
            [ab("⚠️ اخطار", f"{b}:wr"), ab("🔐 قفل‌ها", f"adm:gl:{cid}")],
            [ab("🌊 ضد فلود", f"{b}:f"), ab("🔞 کلمات ممنوع", f"{b}:bl")],
            [ab("⚡️ پاسخ سریع", f"adm:gq:{cid}"), ab("📜 قوانین", f"{b}:r")],
            [ab("🎨 نمایش پیام‌ها", f"{b}:d")],
            [ab("🗑 حذف کامل گروه", f"{b}:del"), ab("🔙 بازگشت", "adm:gr")]]
    await show(event, "\n".join(lines), kb(*rows))


async def section_screen(event, ctx: AppContext, cid: int, sec: str) -> None:
    if await group_row(ctx, cid) is None:
        return await list_screen(event, ctx)
    title, keys, desc = SECTIONS[sec]
    conf = await groups(ctx).conf(cid)
    lines = [f"{title}", "برای تغییر روی هر مورد بزنید؛ ➖ / ➕ کم و زیاد می‌کند و لمس عدد، مقدار دقیق را می‌پرسد.", ""]
    lines += [f"• <b>{SPEC[k][1]}</b>: {SPEC[k][3]}" for k in keys]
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


@router.callback_query(F.data.regexp(r"^adm:g:-?\d+:(w|c|wr|f|bl|r|d)$"))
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
        hi = 86400 if key == "captcha_time" else 366 * 86400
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
              "contact", "location", "game", "inline", "mention", "bots", "english", "emoji", "text", "all")


async def locks_screen(event, ctx: AppContext, cid: int) -> None:
    if await group_row(ctx, cid) is None:
        return await list_screen(event, ctx)
    locks = await groups(ctx).get(cid, "locks")
    # red = locked, green = free (the words say it too, for apps that don't show button colours)
    cells = [ab(f"{LOCKS[k]}: {'قفل' if k in locks else 'آزاد'}", f"adm:gl:{cid}:{k}",
                "danger" if k in locks else "success") for k in LOCK_ORDER]
    rows = [cells[i:i + 2] for i in range(0, len(cells), 2)]
    rows += [[ab("⛔️ قفل همه‌ی رسانه‌ها", f"adm:gl:{cid}:_media", "danger"),
              ab("✅ آزاد کردن همه", f"adm:gl:{cid}:_none", "success")],
             [ab("🔙 بازگشت", f"adm:g:{cid}")]]
    await show(event, "🔐 <b>قفل‌ها</b>\n🔴 قرمز = قفل · 🟢 سبز = آزاد. با هر لمس وضعیت عوض می‌شود.\n"
                      "پیام قفل‌شده‌ی اعضا خودکار پاک می‌شود؛ مدیران گروه معاف‌اند.\n\n"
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

