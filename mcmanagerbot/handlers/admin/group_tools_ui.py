"""A group's tools in the panel: 🛡 ready-made profiles, 📜 settings history (each entry can be taken back), 🧪 a rules
test (would this message / this person be stopped?) and the ↩️ button every settings change gets."""
from __future__ import annotations

import json
import re
import time

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc
from ...core.utils import ascii_digits
from ...group.common import groups, is_admin, rough_duration
from ...group.content import blocked_word
from ...group.profiles import PROFILES, changes, matching
from ...group.protect import LOCKS, NEWBIE_LOCKS, broken_lock
from ...services import history
from ...services.tickets import since
from ...ui import ab, kb, show
from .categories import SETTINGS
from .groups_ui import (BL_MODES, EDITABLE, SECTION_OF, SECTIONS, SPEC, group_row, group_screen, list_screen,
                        locks_screen, section_screen, value_label)
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-group-tools"), "settings")

PAGE = 8
OTHER_KEYS = {"mod_default": "⚙️ دسترسی‌های پیش‌فرض مدیران", "locks": "🔐 قفل‌ها", "allowed_links": "🔗 لینک‌های مجاز", "log_chat": "📒 کانال گزارش", "log_title": "📒 نام کانال گزارش",
              **{k: v[0] for k, v in EDITABLE.items()}}
BOT_KEYS = {"timezone": "🕒 منطقه‌ی زمانی", "groups_open": "👥 افزودن ربات به گروه", "group_rich": "✨ اجازه‌ی پیام ریچ"}


# ---- describing a change -------------------------------------------------------------------------------------------
def key_label(key: str) -> str:
    if key in SPEC:
        sec = SECTION_OF.get(key)
        head = SECTIONS[sec][0].split(" ", 1)[0] + " " if sec in SECTIONS else ""
        return head + SPEC[key][1]
    if key in SETTINGS:
        return SETTINGS[key][2]
    return OTHER_KEYS.get(key) or BOT_KEYS.get(key) or key


def show_value(key: str, v) -> str:
    if key in SPEC:
        return value_label(key, v)
    if key == "locks":
        return "، ".join(LOCKS.get(x, x) for x in v) or "هیچ"
    if key in EDITABLE:
        return "(متن)"
    if isinstance(v, bool):
        return "🟢 روشن" if v else "⚪️ خاموش"
    if isinstance(v, list):
        return f"{len(v)} مورد"
    return esc(str(v)) if v not in (None, "") else "—"


def change_line(key: str, old, new) -> str:
    if key == "locks":
        added = [LOCKS.get(x, x) for x in new if x not in old]
        gone = [LOCKS.get(x, x) for x in old if x not in new]
        parts = ([f"🔴 {'، '.join(added)}"] if added else []) + ([f"🟢 {'، '.join(gone)}"] if gone else [])
        return f"{key_label(key)}: {' · '.join(parts) or '—'}"
    if key in EDITABLE:
        return f"{key_label(key)} تغییر کرد"
    return f"{key_label(key)}: {show_value(key, old)} ← {show_value(key, new)}"


def summary(old: dict, new: dict, limit: int = 3) -> list[str]:
    keys = sorted(new)
    lines = [change_line(k, old.get(k), new[k]) for k in keys[:limit]]
    if len(keys) > limit:
        lines.append(f"… و {len(keys) - limit} تنظیم دیگر")
    return lines


# ---- ↩️ undo ---------------------------------------------------------------------------------------------------------
async def redraw(cb: CallbackQuery, ctx: AppContext, role: str | None, screen: str | None, scope: str) -> None:
    """Draw again the screen the ↩️ was pressed on (or the closest one to the change)."""
    from .categories import settings_screen
    from .panel import settings_home
    m = re.fullmatch(r"adm:g:(-?\d+):(\w+)", screen or "")
    if m and m[2] in SECTIONS:
        return await section_screen(cb, ctx, int(m[1]), m[2])
    m = re.fullmatch(r"adm:(g|gl|gy):(-?\d+)", screen or "")
    if m:
        cid = int(m[2])
        return await {"g": group_screen, "gl": locks_screen, "gy": history_screen}[m[1]](cb, ctx, cid)
    m = re.fullmatch(r"adm:ss:(\w+)", screen or "")
    if m:
        return await settings_screen(cb, ctx, m[1])
    if screen == "adm:gr":
        return await list_screen(cb, ctx)
    if scope.startswith("g:"):
        return await group_screen(cb, ctx, int(scope[2:]))
    await settings_home(cb, ctx, role)


@router.callback_query(F.data.regexp(r"^adm:undo:\d+(:.+)?$"))
async def cb_undo(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    parts = cb.data.split(":", 3)
    hid, screen = int(parts[2]), (parts[3] if len(parts) > 3 else None)
    row = await ctx.db.fetchone("SELECT scope FROM setting_history WHERE id=?", (hid,))
    ok, note = await history.undo(ctx, hid, cb.from_user.id)
    await cb.answer(note, show_alert=not ok)
    await redraw(cb, ctx, role, screen, row["scope"] if row else "bot")


# ---- 📜 history -------------------------------------------------------------------------------------------------------
async def history_screen(event, ctx: AppContext, cid: int, page: int = 0) -> None:
    if await group_row(ctx, cid) is None:
        return await list_screen(event, ctx)
    scope = f"g:{cid}"
    total = await ctx.db.scalar("SELECT COUNT(*) FROM setting_history WHERE scope=?", (scope,), 0)
    pages = max(1, -(-total // PAGE))
    page = min(max(page, 0), pages - 1)
    rows_db = await history.entries(ctx, scope, PAGE, page * PAGE)
    names = {r["id"]: r["first_name"] for r in await ctx.db.fetchall(
        f"SELECT id, first_name FROM users WHERE id IN ({','.join('?' * len(rows_db)) or 'NULL'})",
        [r["by"] for r in rows_db])}
    lines = ["📜 <b>تاریخچه‌ی تنظیمات</b>",
             f"آخرین {history.KEEP} تغییر نگه داشته می‌شود. با ↩️ هر تغییر برمی‌گردد (اگر بعدش دوباره عوض نشده باشد).",
             "<i>کلمات ممنوع، اخطارها و پاسخ‌های سریع اینجا نیستند.</i>"]
    rows = []
    for r in rows_db:
        old, new = json.loads(r["old"]), json.loads(r["new"])
        who = esc((names.get(r["by"]) or str(r["by"]))[:20])
        mark = " · ↩️ برگردانده شد" if r["undone"] else ""
        lines += ["", f"<b>#{r['id']}</b> · {since(r['ts'])} · 👤 {who}{mark}", *summary(old, new)]
        if not r["undone"]:
            rows.append(ab(f"⏪ #{r['id']}", f"adm:gyu:{cid}:{r['id']}:{page}"))
    if not rows_db:
        lines += ["", "<i>هنوز تغییری ثبت نشده.</i>"]
    out = [rows[i:i + 4] for i in range(0, len(rows), 4)]
    nav = []
    if page > 0:
        nav.append(ab("◀️ جدیدتر", f"adm:gy:{cid}:{page - 1}"))
    if page + 1 < pages:
        nav.append(ab("▶️ قدیمی‌تر", f"adm:gy:{cid}:{page + 1}"))
    if nav:
        out.append(nav)
    out.append([ab("🔙 بازگشت", f"adm:g:{cid}")])
    await show(event, "\n".join(lines)[:4000], kb(*out))


@router.callback_query(F.data.regexp(r"^adm:gy:-?\d+(:\d+)?$"))
async def cb_history(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    await history_screen(cb, ctx, int(parts[2]), int(parts[3]) if len(parts) > 3 else 0)


@router.callback_query(F.data.regexp(r"^adm:gyu:-?\d+:\d+:\d+$"))
async def cb_history_undo(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, cid, hid, page = cb.data.split(":")
    row = await ctx.db.fetchone("SELECT scope FROM setting_history WHERE id=?", (int(hid),))
    if row is None or row["scope"] != f"g:{cid}":
        await cb.answer("این تغییر دیگر در تاریخچه نیست.", show_alert=True)
    else:
        ok, note = await history.undo(ctx, int(hid), cb.from_user.id)
        await cb.answer(note, show_alert=not ok)
    await history_screen(cb, ctx, int(cid), int(page))


# ---- 🛡 profiles --------------------------------------------------------------------------------------------------------
async def profiles_screen(event, ctx: AppContext, cid: int) -> None:
    if await group_row(ctx, cid) is None:
        return await list_screen(event, ctx)
    conf = await groups(ctx).conf(cid)
    now = matching(conf)
    lines = ["🛡 <b>پروفایل آماده</b>",
             "مجموعه‌ای از تنظیمات محافظت (کپچا، فلود، قفل‌ها، اخطار، عضو جدید) با یک لمس. قبل از اعمال، تغییرها نشان "
             "داده می‌شوند و بعدش هم با ↩️ برمی‌گردد.",
             "<i>کلمات ممنوع، متن‌ها و کانال گزارش دست نمی‌خورند.</i>", ""]
    rows = []
    for name, (title, desc, _) in PROFILES.items():
        n = len(changes(conf, name))
        lines.append(f"<b>{title}</b>{' ✅ (فعلی)' if name == now else ''} — {desc}")
        rows.append([ab(f"{title}" + (" ✅" if name == now else f" ({n} تغییر)"), f"adm:gp:{cid}:{name}")])
    rows.append([ab("🔙 بازگشت", f"adm:g:{cid}")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:gp:-?\d+(:(open|normal|strict)(:ok)?)?$"))
async def cb_profiles(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    cid = int(parts[2])
    if len(parts) == 3 or await group_row(ctx, cid) is None:
        return await profiles_screen(cb, ctx, cid)
    name = parts[3]
    conf = await groups(ctx).conf(cid)
    todo = changes(conf, name)
    title = PROFILES[name][0]
    if len(parts) == 4:
        if not todo:
            await cb.answer(f"تنظیمات این گروه همین الان {title} است.")
            return await profiles_screen(cb, ctx, cid)
        lines = [f"🛡 <b>پروفایل {title}</b>", PROFILES[name][1], "", f"<b>این {len(todo)} تنظیم عوض می‌شود:</b>"]
        lines += [f"• {change_line(k, conf[k], v)}" for k, v in todo.items()]
        return await show(cb, "\n".join(lines), kb([ab("✅ اعمال شود", f"adm:gp:{cid}:{name}:ok"),
                                                    ab("↩️ نه", f"adm:gp:{cid}")]))
    if todo:
        await groups(ctx).set(cid, **todo)
        await ctx.audit(cb.from_user.id, "group_profile", f"{cid} {name}")
    await cb.answer(f"✅ پروفایل {title} اعمال شد.")
    await group_screen(cb, ctx, cid)


# ---- 🧪 rules test ------------------------------------------------------------------------------------------------------
def test_screen_text() -> str:
    return ("🧪 <b>آزمایش قوانین</b>\n"
            "ببینید ربات با یک پیام یا یک نفر چه می‌کند — بدون این‌که کاری انجام شود.\n\n"
            "• <b>📨 یک پیام</b>: هر پیامی (متن، لینک، فوروارد، عکس…) بفرستید؛ می‌گویم کدام قفل یا کلمه‌ی ممنوع "
            "آن را می‌گیرد.\n"
            "• <b>👤 یک نفر</b>: آیدی عددی یا @یوزرنیم؛ می‌گویم مدیر است، مورد اعتماد است، چند اخطار دارد و "
            "محدودیت عضو جدیدش کی تمام می‌شود.")


@router.callback_query(F.data.regexp(r"^adm:gt:-?\d+$"))
async def cb_test(cb: CallbackQuery, ctx: AppContext) -> None:
    cid = int(cb.data.split(":")[2])
    if await group_row(ctx, cid) is None:
        return await list_screen(cb, ctx)
    await show(cb, test_screen_text(), kb([ab("📨 یک پیام", f"adm:gt:{cid}:m"), ab("👤 یک نفر", f"adm:gt:{cid}:u")],
                                          [ab("🔙 بازگشت", f"adm:g:{cid}")]))


@router.callback_query(F.data.regexp(r"^adm:gt:-?\d+:[mu]$"))
async def cb_test_ask(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, cid, what = cb.data.split(":")
    if what == "m":
        await ask(cb, state, "gr_test_msg", "📨 پیام آزمایشی را بفرستید (یا فوروارد کنید).", f"adm:gt:{cid}", cid=int(cid))
    else:
        await ask(cb, state, "gr_test_user", "👤 آیدی عددی یا @یوزرنیم را بفرستید.", f"adm:gt:{cid}", cid=int(cid))


async def message_verdict(ctx: AppContext, cid: int, msg: Message) -> list[str]:
    conf = await groups(ctx).conf(cid)
    lock = broken_lock(msg, conf["locks"], conf["allowed_links"])
    if lock:
        return [f"🔴 <b>پاک می‌شود</b>: قفل «{LOCKS.get(lock, lock)}» روشن است.",
                "<i>مدیران گروه و اعضای مورد اعتماد معاف‌اند.</i>"]
    out = []
    body = msg.text or msg.caption or ""
    word = await blocked_word(ctx, cid, body) if body else None
    if word:
        mode = conf["blocklist_mode"]
        out.append(f"🔴 <b>پاک می‌شود</b>: کلمه‌ی ممنوع <tg-spoiler>{esc(word)}</tg-spoiler>.")
        if mode != "delete":
            out.append(f"بار {conf['bl_strikes']}ام در ۲۴ ساعت: {BL_MODES[mode]}")
    elif conf["newbie_time"] and broken_lock(msg, NEWBIE_LOCKS, conf["allowed_links"]):
        out.append(f"🟡 <b>از عضو جدید پاک می‌شود</b> (تا {rough_duration(conf['newbie_time'])} بعد از ورود)؛ "
                   "بقیه می‌توانند بفرستند.")
    else:
        out.append("✅ <b>رد می‌شود</b>؛ هیچ قفل یا کلمه‌ی ممنوعی آن را نمی‌گیرد.")
    if conf["flood_limit"]:
        out.append(f"<i>(ضد فلود جدا حساب می‌شود: بیش از {conf['flood_limit']} پیام پشت‌سرهم.)</i>")
    return out


@on_input("gr_test_msg")
async def in_test_msg(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    cid = d["cid"]
    if await group_row(ctx, cid) is None:
        return await list_screen(msg, ctx)
    verdict = await message_verdict(ctx, cid, msg)
    await show(msg, "🧪 <b>نتیجه‌ی آزمایش پیام</b>\n\n" + "\n".join(verdict),
               kb([ab("📨 پیام دیگر", f"adm:gt:{cid}:m"), ab("👤 یک نفر", f"adm:gt:{cid}:u")],
                  [ab("🔙 بازگشت", f"adm:gt:{cid}")]))


async def find_member(ctx: AppContext, cid: int, raw: str) -> tuple[int | None, str]:
    raw = ascii_digits(raw.strip())
    if raw.lstrip("-").isdecimal():
        uid = int(raw)
        r = await ctx.db.fetchone("SELECT first_name FROM group_members WHERE chat_id=? AND user_id=?", (cid, uid))
        return uid, (r["first_name"] if r and r["first_name"] else str(uid))
    if raw.startswith("@") and len(raw) > 1:
        r = await ctx.db.fetchone("SELECT user_id, first_name FROM group_members WHERE chat_id=? AND "
                                  "username=? COLLATE NOCASE", (cid, raw[1:]))
        if r:
            return r["user_id"], r["first_name"] or raw
    return None, raw


@on_input("gr_test_user")
async def in_test_user(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    cid = d["cid"]
    if await group_row(ctx, cid) is None:
        return await list_screen(msg, ctx)
    uid, name = await find_member(ctx, cid, msg.text or "")
    again = kb([ab("👤 یک نفر دیگر", f"adm:gt:{cid}:u"), ab("📨 یک پیام", f"adm:gt:{cid}:m")],
               [ab("🔙 بازگشت", f"adm:gt:{cid}")])
    if uid is None:
        return await show(msg, f"⚠️ «{esc(name[:40])}» در این گروه دیده نشده. آیدی عددی‌اش را بفرستید.", again)
    g, conf = groups(ctx), await groups(ctx).conf(cid)
    lines = [f"🧪 <b>{esc(name[:40])}</b> · <code>{uid}</code>", ""]
    if await is_admin(msg.bot, cid, uid):
        lines.append("👮 <b>مدیر گروه است</b>: قفل‌ها، کلمات ممنوع، فلود و محدودیت عضو جدید شامل او نمی‌شوند.")
    elif uid in await g.approved_ids(cid):
        lines.append("✅ <b>مورد اعتماد است</b>: قفل‌ها، کلمات ممنوع، فلود و محدودیت عضو جدید شامل او نمی‌شوند.")
    else:
        lines.append("👤 عضو عادی: همه‌ی قوانین شامل او می‌شود.")
        since = await g.joined_at(cid, uid)
        left = since + int(conf["newbie_time"]) - int(time.time()) if since and conf["newbie_time"] else 0
        lines.append(f"🆕 محدودیت عضو جدید: {'⏳ ' + rough_duration(left) + ' دیگر' if left > 0 else 'ندارد'}")
    lines.append(f"⚠️ اخطارها: {await g.warn_count(cid, uid)} از {conf['warn_limit']}")
    await show(msg, "\n".join(lines), again)
