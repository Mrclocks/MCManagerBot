"""Forced channel membership: the channel list (add, switch on/off, link, title, delete) and an access check."""
from __future__ import annotations

import re

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.utils import tag
from ...core.htmlutil import esc
from ...services import force_join
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-force-join"), "settings")

MAX_CHANNELS = 10


async def save(ctx: AppContext, chans: list[dict], who: int, action: str) -> None:
    await ctx.settings.set("force_join_channels", chans)
    force_join.forget()                     # the cached answers belonged to the old list
    await ctx.audit(who, "force_join", action)


async def list_screen(event, ctx: AppContext) -> None:
    on = ctx.settings.get("force_join_enabled")
    chans = force_join.channels(ctx, only_enabled=False)
    lines = ["📣 <b>عضویت اجباری کانال</b>", "",
             f"وضعیت: {'🟢 روشن' if on else '⚪️ خاموش'}",
             "کاربران تا عضو همه‌ی کانال‌های فعال نشوند نمی‌توانند از ربات استفاده کنند (ادمین‌ها معاف‌اند).",
             "<i>ربات باید در هر کانال ادمین باشد تا بتواند عضویت را بررسی کند.</i>",
             "<i>👮 ادمین‌های ربات (از جمله شما) معاف‌اند و این صفحه را نمی‌بینند؛ برای امتحان از یک حساب عادی "
             "یا دکمه‌ی «🧪 تست با آیدی کاربر» استفاده کنید.</i>"]
    if not chans:
        lines.append("\n⚠️ هیچ کانالی ثبت نشده.")
    for c in chans:
        err = force_join.errors.get(c["chat"])
        if err and c.get("enabled", True):
            lines.append(f"\n❌ <b>{esc(c.get('title') or c['chat'])}</b>: عضویت قابل بررسی نیست و کاربران بدون "
                         f"بررسی وارد می‌شوند.\n<code>{esc(err[:150])}</code>")
    rows = [[ab(f"{'' if c.get('enabled', True) else '🚫 '}{'❌ ' if c['chat'] in force_join.errors else ''}"
                f"{c.get('title') or c['chat']}", f"adm:fj:{i}:open:{tag(c['chat'])}")]
            for i, c in enumerate(chans)]
    rows.append([ab("⚪️ خاموش کردن عضویت اجباری" if on else "🟢 روشن کردن عضویت اجباری", "adm:fj:onoff")])
    if chans:
        rows.append([ab("🧪 تست با آیدی کاربر", "adm:fj:try")])
    if len(chans) < MAX_CHANNELS:
        rows.append([ab("➕ افزودن کانال", "adm:fj:add")])
    rows.append([ab("🔙 بازگشت", "adm:c:sys")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:fj")
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    await list_screen(cb, ctx)


@router.callback_query(F.data == "adm:fj:try")
async def cb_try(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "fj_try", "🧪 آیدی عددی یک کاربر را بفرستید (یا یک پیام از او فوروارد کنید) تا ببینید "
              "تلگرام عضویت او را در هر کانال چه گزارش می‌دهد و آیا صفحه‌ی عضویت اجباری را می‌بیند.", "adm:fj")


STATUS_FA = {"creator": "👑 سازنده", "administrator": "🛡 ادمین", "member": "✅ عضو", "left": "🚪 عضو نیست",
             "kicked": "⛔️ اخراج‌شده"}


@on_input("fj_try")
async def in_try(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    origin = getattr(msg, "forward_origin", None)
    uid = getattr(getattr(origin, "sender_user", None), "id", None)
    text = (msg.text or "").strip()
    if uid is None and re.fullmatch(r"-?\d{1,19}", text):
        uid = int(text)
    if uid is None:
        await flash(msg, "⚠️ یک آیدی عددی بفرستید.")
        return await list_screen(msg, ctx)
    lines = [f"🧪 <b>تست عضویت اجباری</b> — <code>{uid}</code>", ""]
    stopped = False
    for c in force_join.channels(ctx):
        name = esc(c.get("title") or c["chat"])
        try:
            st = await force_join.status(msg.bot, c["chat"], uid)
        except TelegramAPIError as e:
            lines.append(f"❌ {name}: قابل بررسی نیست — <code>{esc(str(e)[:150])}</code> (کاربر بدون بررسی وارد می‌شود)")
            continue
        joined = st in force_join.JOINED
        stopped |= not joined
        lines.append(f"{'✅' if joined else '⛔️'} {name}: {STATUS_FA.get(st, st)}")
    role = await ctx.role_of(uid)
    lines.append("")
    if role:
        lines.append("👮 این کاربر ادمین ربات است و از عضویت اجباری معاف است.")
    elif not force_join.active(ctx):
        lines.append("⚪️ عضویت اجباری خاموش است؛ کاربر صفحه‌ی عضویت را نمی‌بیند.")
    else:
        lines.append("➡️ این کاربر صفحه‌ی عضویت اجباری را " + ("<b>می‌بیند</b>." if stopped else "<b>نمی‌بیند</b> (عضو است)."))
    await show(msg, "\n".join(lines), kb([ab("🧪 تست کاربر دیگر", "adm:fj:try")], [ab("🔙 بازگشت", "adm:fj")]))


@router.callback_query(F.data == "adm:fj:onoff")
async def cb_onoff(cb: CallbackQuery, ctx: AppContext) -> None:
    value = await ctx.settings.toggle("force_join_enabled")
    force_join.forget()
    await ctx.audit(cb.from_user.id, "setting", f"force_join_enabled={value}")
    await list_screen(cb, ctx)


async def item_screen(event, ctx: AppContext, i: int) -> None:
    chans = force_join.channels(ctx, only_enabled=False)
    if not 0 <= i < len(chans):
        return await list_screen(event, ctx)
    c = chans[i]
    enabled = c.get("enabled", True)
    t = tag(c["chat"])
    text = (f"📣 <b>{esc(c.get('title') or c['chat'])}</b>\n\nشناسه: <code>{esc(c['chat'])}</code>\n"
            f"لینک عضویت: {esc(c.get('url') or '—')}\nوضعیت: {'✅ فعال' if enabled else '🚫 غیرفعال'}")
    await show(event, text, kb(
        [ab("✏️ نام", f"adm:fj:{i}:title:{t}"), ab("🔗 لینک", f"adm:fj:{i}:url:{t}")],
        [ab("🩺 بررسی دسترسی ربات", f"adm:fj:{i}:test:{t}")],
        [ab("🚫 غیرفعال کن" if enabled else "✅ فعال کن", f"adm:fj:{i}:toggle:{t}")],
        [ab("🗑 حذف", f"adm:fj:{i}:del:{t}")], [ab("🔙 بازگشت", "adm:fj")]))


async def access_report(event, ctx: AppContext, chat: str) -> str:
    """Can the bot check members of this channel? (it must be an admin there)"""
    try:
        me = await event.bot.get_me()
        member = await event.bot.get_chat_member(chat, me.id)
    except TelegramAPIError as e:
        force_join.errors[chat] = str(e)
        return (f"❌ ربات به این کانال دسترسی ندارد: <code>{esc(str(e)[:150])}</code>\n\n"
                "شناسه‌ی کانال را بررسی کنید (یوزرنیم مثل @MyChannel یا آیدی عددی ‎-100...‎ برای کانال خصوصی).")
    if member.status in ("administrator", "creator"):
        force_join.errors.pop(chat, None)
        return "✅ ربات ادمین کانال است و می‌تواند عضویت را بررسی کند."
    return "⚠️ ربات ادمین این کانال نیست؛ عضویت قابل بررسی نیست. ربات را ادمین کانال کنید."


@router.callback_query(F.data.regexp(r"^adm:fj:\d+(:\w+){0,2}$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    i, action = int(parts[2]), (parts[3] if len(parts) > 3 else "")
    chans = force_join.channels(ctx, only_enabled=False)
    if not 0 <= i < len(chans) or (len(parts) > 4 and parts[4] != tag(chans[i]["chat"])):
        return await list_screen(cb, ctx)       # (the list changed meanwhile: another channel has this place now)
    t = tag(chans[i]["chat"])
    back = f"adm:fj:{i}:open:{t}"
    if action == "toggle":
        chans[i]["enabled"] = not chans[i].get("enabled", True)
        await save(ctx, chans, cb.from_user.id, f"toggle {chans[i]['chat']}")
    elif action == "test":
        report = await access_report(cb, ctx, chans[i]["chat"])
        return await show(cb, report, kb([ab("🔙 بازگشت", back)]))
    elif action == "title":
        return await ask(cb, state, "fj_title", "✏️ نام کانال را بفرستید (روی دکمه‌ی عضویت نمایش داده می‌شود).",
                         back, i=i, chat=chans[i]["chat"])
    elif action == "url":
        return await ask(cb, state, "fj_url", "🔗 لینک عضویت را بفرستید (مثلاً <code>https://t.me/MrClockHub</code> "
                         "یا لینک دعوت کانال خصوصی).", back, i=i, chat=chans[i]["chat"])
    elif action == "del":
        return await show(cb, f"🗑 کانال «{esc(chans[i].get('title') or chans[i]['chat'])}» از عضویت اجباری حذف شود؟",
                          kb([ab("✅ بله، حذف شود", f"adm:fj:{i}:delok:{t}"), ab("↩️ نه", back)]))
    elif action == "delok":
        removed = chans.pop(i)
        await save(ctx, chans, cb.from_user.id, f"delete {removed['chat']}")
        return await list_screen(cb, ctx)
    await item_screen(cb, ctx, i)


async def _update(msg: Message, ctx: AppContext, d: dict, field: str, value: str) -> None:
    chans = force_join.channels(ctx, only_enabled=False)
    i = next((n for n, c in enumerate(chans) if c["chat"] == d.get("chat")), -1)
    if i >= 0:
        chans[i][field] = value
        await save(ctx, chans, msg.from_user.id, f"{field} {chans[i]['chat']}")
    await item_screen(msg, ctx, i)


@on_input("fj_title")
async def in_title(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    title = (msg.text or "").strip()[:40]
    if not title:
        await flash(msg, "⚠️ نام خالی است.")
        return await item_screen(msg, ctx, d["i"])
    await _update(msg, ctx, d, "title", title)


@on_input("fj_url")
async def in_url(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    url = (msg.text or "").strip()
    url = "https://" + url if url.startswith("t.me/") else url
    if not force_join.valid_link(url):
        await flash(msg, "⚠️ لینک نامعتبر است (باید با https://t.me/ شروع شود).")
        return await item_screen(msg, ctx, d["i"])
    await _update(msg, ctx, d, "url", url)


# ---------------- adding a channel ----------------
@router.callback_query(F.data == "adm:fj:add")
async def cb_add(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "fj_add", "➕ یوزرنیم کانال (مثلاً <code>@MrClockHub</code>)، لینک عمومی آن یا آیدی عددی "
              "(<code>-100…</code>) را بفرستید.\n<i>ابتدا ربات را ادمین کانال کنید.</i>", "adm:fj")


@on_input("fj_add")
async def in_add(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    chat = force_join.parse_chat(msg.text or "")
    if not chat:
        await flash(msg, "⚠️ کانال نامعتبر است. مثال: @MrClockHub")
        return await list_screen(msg, ctx)
    chans = force_join.channels(ctx, only_enabled=False)
    if any(c["chat"].lower() == chat.lower() for c in chans):
        await flash(msg, "این کانال از قبل ثبت شده است.")
        return await list_screen(msg, ctx)
    title, url = chat, f"https://t.me/{chat[1:]}" if chat.startswith("@") else ""
    try:
        info = await msg.bot.get_chat(chat)
        title = info.title or title
        if info.username:
            url = f"https://t.me/{info.username}"
    except TelegramAPIError:
        await flash(msg, "⚠️ ربات به این کانال دسترسی ندارد؛ ثبت شد ولی تا ربات ادمین نشود بررسی نمی‌شود.", seconds=20)
    chans.append({"chat": chat, "url": url, "title": title[:40], "enabled": True})
    await save(ctx, chans, msg.from_user.id, f"add {chat}")
    i = len(chans) - 1
    if not url:                           # a private channel: the invite link is needed for the join button
        return await ask(msg, state, "fj_url", "🔗 کانال خصوصی است؛ لینک دعوت آن را بفرستید.", f"adm:fj:{i}", i=i, chat=chat)
    await item_screen(msg, ctx, i)
