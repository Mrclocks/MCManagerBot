"""⚡️ Quick replies of the groups: triggers, the answer (text with premium emoji, optionally with a photo / video /
file), simple or rich look, buttons (text, premium icon, colour, link / popup / copy, rows) and how the reply behaves.
Scope 0 = shared by every group; otherwise the replies of one group."""
from __future__ import annotations

import json
import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc, join_fit, normalize_vars, plain, preview, split_icon, typed_html, unknown_vars, var_lines
from ...group.common import groups, human_duration
from ...group.render import (ALIGN_FA, ALIGNS, DEFAULT_ALIGN, KIND_FA, KINDS, NO_CAPTION, STYLE_FA, STYLES, Btn, deliver,
                              length_problem, rich_on)
from ...group.replies import MATCH_FA, MEDIA, VARS, buttons_of, clean_triggers, content_of, triggers_of
from ...ui import ab, flash, kb, paged, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-groups-quick"), "settings")

ONOFF = {True: "🟢", False: "⚪️"}
MEDIA_FA = {"photo": "🖼 عکس", "video": "🎬 ویدیو", "animation": "🎞 گیف", "document": "📄 فایل", "audio": "🎵 آهنگ",
            "voice": "🎙 ویس", "video_note": "⏺ ویدیو مسیج", "sticker": "🩵 استیکر"}
WHO_FA = {"all": "👥 همه", "admins": "🛡 فقط مدیران"}
AUTODEL = (0, 30, 60, 300, 600, 1800, 3600, 86400)
COOLDOWN = (0, 5, 10, 30, 60, 300, 600, 3600)
MAX_BUTTONS = 20
_URL = re.compile(r"^(https?://|tg://)\S+$", re.I)


def scope_of(row) -> int:
    return row["chat_id"] if row["chat_id"] is not None else 0


async def scope_title(ctx: AppContext, scope: int) -> str | None:
    if scope == 0:
        return "همه‌ی گروه‌ها"
    title = await ctx.db.scalar("SELECT title FROM groups WHERE chat_id=?", (scope,))
    return None if title is None else (title or str(scope))


def back_of_scope(scope: int) -> str:
    return "adm:gr" if scope == 0 else f"adm:g:{scope}"


async def get(ctx: AppContext, rid: int):
    return await ctx.db.fetchone("SELECT * FROM group_replies WHERE id=?", (rid,))


async def save_buttons(ctx: AppContext, rid: int, btns: list[Btn]) -> None:
    await ctx.db.execute("UPDATE group_replies SET buttons=? WHERE id=?",
                         (json.dumps([b.dump() for b in btns], ensure_ascii=False), rid))
    groups(ctx).changed()


# ---- list ------------------------------------------------------------------------------------------------------
async def list_screen(event, ctx: AppContext, scope: int) -> None:
    title = await scope_title(ctx, scope)
    if title is None:
        from .groups_ui import list_screen as groups_list
        return await groups_list(event, ctx)
    rows_db = await ctx.db.fetchall("SELECT * FROM group_replies WHERE " +
                                    ("chat_id IS NULL" if scope == 0 else "chat_id=?") + " ORDER BY sort, id",
                                    () if scope == 0 else (scope,))
    rows = [[ab(f"{ONOFF[bool(r['enabled'])]} {' / '.join(triggers_of(r))[:40]}"
                f"{' ✨' if r['rich'] else ''}", f"adm:gqi:{r['id']}")] for r in rows_db]
    # (the shared ones of a group are paged by the same page number: a long list of each stays far below 100 buttons)
    rows = paged(rows, f"adm:gq:{scope}")
    rows.append([ab("➕ پاسخ سریع جدید", f"adm:gq:{scope}:new")])
    if rows_db:
        rows.append([ab("✨ همه ریچ", f"adm:gqa:{scope}:1"), ab("📄 همه ساده", f"adm:gqa:{scope}:0")])
    if scope != 0:
        off = {r["reply_id"] for r in await ctx.db.fetchall("SELECT reply_id FROM group_reply_off WHERE chat_id=?",
                                                             (scope,))}
        shared = await ctx.db.fetchall("SELECT * FROM group_replies WHERE chat_id IS NULL AND enabled=1 "
                                       "ORDER BY sort, id")
        if shared:
            rows.append([ab("🌐 پاسخ‌های مشترک در این گروه:", "adm:noop")])
            rows += paged([[ab(f"{'⚪️' if r['id'] in off else '🟢'} 🌐 {' / '.join(triggers_of(r))[:40]}",
                               f"adm:gqo:{scope}:{r['id']}")] for r in shared], f"adm:gq:{scope}", stay=True)
        rows.append([ab("🌐 ویرایش پاسخ‌های مشترک همه‌ی گروه‌ها", "adm:gq:0")])
    rows.append([ab("🔙 بازگشت", back_of_scope(scope))])
    lines = [f"⚡️ <b>پاسخ‌های سریع — {esc(title)}</b>", "",
             "عضو گروه کلید را می‌نویسد (مثلاً <code>#باگ</code>) و ربات پیام شما را با دکمه‌هایش می‌فرستد.",
             "🟢 فعال · ⚪️ خاموش · ✨ ریچ (بقیه ساده‌اند؛ شکل هر پاسخ داخل خودش عوض می‌شود)"]
    if scope != 0:
        lines.append("پاسخ اختصاصی این گروه بر پاسخ مشترک با همان کلید مقدم است. "
                     "با زدن روی یک پاسخ مشترک 🌐، آن فقط در همین گروه خاموش / روشن می‌شود.")
    failing = [r for r in rows_db if r["last_error"]]
    if failing:
        lines.append(f"\n⚠️ {len(failing)} پاسخ آخرین بار فرستاده نشد؛ داخلش را ببینید.")
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:gq:-?\d+$"))
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    await list_screen(cb, ctx, int(cb.data.split(":")[2]))


@router.callback_query(F.data.regexp(r"^adm:gqa:-?\d+:[01]$"))
async def cb_all_look(cb: CallbackQuery, ctx: AppContext) -> None:
    """Every reply of this list (one group's, or the shared ones) rich or simple at once."""
    _, _, scope, rich = cb.data.split(":")
    scope = int(scope)
    if await scope_title(ctx, scope) is None:
        return await list_screen(cb, ctx, 0)
    if scope == 0:
        await ctx.db.execute("UPDATE group_replies SET rich=? WHERE chat_id IS NULL", (int(rich),))
    else:
        await ctx.db.execute("UPDATE group_replies SET rich=? WHERE chat_id=?", (int(rich), scope))
    groups(ctx).changed()
    await ctx.audit(cb.from_user.id, "quick_all_look", f"{scope} rich={rich}")
    if rich == "1" and not rich_on(ctx):
        await cb.answer("⚠️ کلید «✨ اجازه‌ی پیام ریچ» در فهرست گروه‌ها خاموش است؛ تا روشنش نکنید ساده می‌مانند.",
                        show_alert=True)
    await list_screen(cb, ctx, scope)


@router.callback_query(F.data.regexp(r"^adm:gqo:-\d+:\d+$"))
async def cb_shared_switch(cb: CallbackQuery, ctx: AppContext) -> None:
    """Switch a shared reply off (or on again) in one group only."""
    _, _, cid, rid = cb.data.split(":")
    cid, rid = int(cid), int(rid)
    if await scope_title(ctx, cid) is None:
        return await list_screen(cb, ctx, 0)
    if await ctx.db.rowcount("DELETE FROM group_reply_off WHERE chat_id=? AND reply_id=?", (cid, rid)) == 0:
        if await ctx.db.scalar("SELECT 1 FROM group_replies WHERE id=? AND chat_id IS NULL", (rid,)):
            await ctx.db.execute("INSERT OR IGNORE INTO group_reply_off(chat_id, reply_id) VALUES(?,?)", (cid, rid))
    groups(ctx).changed(cid)
    await ctx.audit(cb.from_user.id, "quick_shared_switch", f"{cid} {rid}")
    await list_screen(cb, ctx, cid)


# ---- create ----------------------------------------------------------------------------------------------------
TRIGGER_HELP = ("کلید یا کلیدها را بفرستید؛ چند کلید را با ویرگول «،» یا هر کدام در یک خط جدا کنید.\n"
                "مثال: <code>#باگ، #bug</code>\n<i>ی/ي، ک/ك، نیم‌فاصله و بزرگی و کوچکی حروف فرقی نمی‌کند.</i>")
BODY_HELP = ("متن پاسخ را بفرستید (بولد، لینک و ایموجی پریمیوم حفظ می‌شود). می‌توانید به‌جای متن، "
             "عکس / ویدیو / گیف / فایل / استیکر با کپشن هم بفرستید.\n\nشورت‌کدها:\n" + var_lines(VARS))


@router.callback_query(F.data.regexp(r"^adm:gq:-?\d+:new$"))
async def cb_new(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    scope = int(cb.data.split(":")[2])
    if await scope_title(ctx, scope) is None:
        return await list_screen(cb, ctx, 0)
    await ask(cb, state, "gq_new_triggers", "➕ <b>پاسخ سریع جدید</b> (۱ از ۲)\n" + TRIGGER_HELP, f"adm:gq:{scope}",
              scope=scope)


@on_input("gq_new_triggers")
async def in_new_triggers(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    triggers = clean_triggers(plain(msg.text or ""))
    if not triggers:
        return await ask(msg, state, "gq_new_triggers", "⚠️ دست‌کم یک کلید بفرستید.\n" + TRIGGER_HELP,
                         f"adm:gq:{d['scope']}", scope=d["scope"])
    await ask(msg, state, "gq_new_body", f"➕ <b>{esc(' / '.join(triggers))}</b> (۲ از ۲)\n" + BODY_HELP,
              f"adm:gq:{d['scope']}", scope=d["scope"], triggers=triggers)


def body_of(msg: Message) -> tuple[str, str | None, str | None] | None:
    """(html, content type, file id) of what the admin sent, or None."""
    for ctype in MEDIA:
        obj = getattr(msg, ctype, None)
        if obj:
            fid = obj[-1].file_id if ctype == "photo" else obj.file_id
            return (normalize_vars(msg.html_text).strip() if msg.caption else ""), ctype, fid
    if msg.text:
        return normalize_vars(typed_html(msg)).strip(), None, None
    return None


@on_input("gq_new_body")
async def in_new_body(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    body = body_of(msg)
    if body is None:
        return await ask(msg, state, "gq_new_body", "⚠️ متن یا رسانه بفرستید.\n" + BODY_HELP, f"adm:gq:{d['scope']}",
                         scope=d["scope"], triggers=d["triggers"])
    scope = d["scope"]
    problem = length_problem(body[0], body[1])
    if problem:
        return await ask(msg, state, "gq_new_body", problem + "\n\n" + BODY_HELP, f"adm:gq:{scope}",
                         scope=scope, triggers=d["triggers"])
    if await scope_title(ctx, scope) is None:
        return await list_screen(msg, ctx, 0)
    top = await ctx.db.scalar("SELECT MAX(sort) FROM group_replies WHERE " +
                              ("chat_id IS NULL" if scope == 0 else "chat_id=?"), () if scope == 0 else (scope,), 0)
    rid = await ctx.db.execute(
        "INSERT INTO group_replies(chat_id, triggers, html, ctype, file_id, sort, align) VALUES(?,?,?,?,?,?,'center')",
        (None if scope == 0 else scope, "\n".join(d["triggers"]), body[0], body[1], body[2], (top or 0) + 10))
    groups(ctx).changed()
    await ctx.audit(msg.from_user.id, "quick_add", " ".join(d["triggers"]))
    await flash(msg, "✅ پاسخ سریع ساخته شد. حالا می‌توانید دکمه اضافه کنید.", seconds=6)
    await item_screen(msg, ctx, rid)


# ---- one reply ---------------------------------------------------------------------------------------------------
async def item_screen(event, ctx: AppContext, rid: int) -> None:
    r = await get(ctx, rid)
    if r is None:
        return await list_screen(event, ctx, 0)
    scope = scope_of(r)
    btns = buttons_of(r)
    rich = bool(r["rich"])
    look = "✨ ریچ" if rich else "📄 ساده"
    lines = [f"⚡️ <b>{esc(' / '.join(triggers_of(r)))}</b> — {esc(await scope_title(ctx, scope) or '')}",
             f"🎨 شکل: <b>{look}</b>"
             + (f" · 📎 {MEDIA_FA.get(r['ctype'], r['ctype'])}" if r["ctype"] else "") + f" · 🔘 دکمه‌ها: {len(btns)}"]
    if rich and not rich_on(ctx):
        lines.append("<i>⚠️ کلید اصلی «✨ پیام ریچ» (فهرست گروه‌ها) خاموش است؛ این پاسخ فعلاً ساده فرستاده می‌شود.</i>")
    if rich and r["ctype"] and r["ctype"] not in ("photo", "video", "animation"):
        lines.append("<i>⚠️ پیام ریچ فقط عکس، ویدیو و گیف را نشان می‌دهد؛ این پاسخ ساده فرستاده می‌شود.</i>")
    if r["last_error"]:
        lines.append(f"⚠️ <b>آخرین بار فرستاده نشد.</b> پاسخ تلگرام: <code>{esc(r['last_error'])}</code>\n"
                     "<i>معمولاً یعنی ربات در گروه اجازه‌ی ارسال ندارد، رسانه دیگر در دسترس نیست یا متن قالب نادرستی "
                     "دارد. بعد از رفع، با اولین ارسال موفق این پیام پاک می‌شود.</i>")
    lines += ["━━━━━━━━━━━━"]
    if rich and r["title"]:
        lines.append(f"<b>{preview(r['title'], 300)}</b>")
    lines.append(preview(r["html"], 2000) or "<i>(بدون متن)</i>")
    if rich and r["footer"]:
        lines.append(f"<i>{preview(r['footer'], 300)}</i>")
    lines.append("━━━━━━━━━━━━")
    lines.append("<i>👁 پیش‌نمایش، پیام را همان‌طور که در گروه دیده می‌شود برایتان می‌فرستد.</i>")
    b, s = f"adm:gqi:{rid}", f"adm:gqs:{rid}"
    rows = [[ab("✏️ کلیدها", f"adm:gqe:{rid}:triggers"), ab("✏️ متن / رسانه", f"adm:gqe:{rid}:body")],
            [ab(f"🔘 دکمه‌ها ({len(btns)})", f"adm:gqb:{rid}"), ab(f"🎨 شکل: {look}", f"{s}:rich:t")]]
    if rich:
        rows.append([ab("✏️ تیتر" + (" ✓" if r["title"] else ""), f"adm:gqe:{rid}:title"),
                     ab("✏️ پاورقی" + (" ✓" if r["footer"] else ""), f"adm:gqe:{rid}:footer")])
        rows.append([ab(f"↔️ جای دکمه‌ها: {ALIGN_FA.get(r['align'], ALIGN_FA[DEFAULT_ALIGN])}", f"{s}:align:t")])
    if r["ctype"]:
        rows.append([ab(f"🗑 حذف {MEDIA_FA.get(r['ctype'], 'رسانه')}", f"{s}:media:x")])
    rows += [[ab(f"🔎 تطبیق: {MATCH_FA[r['match']]}", f"{s}:match:t"), ab(f"👤 چه کسی: {WHO_FA[r['who']]}", f"{s}:who:t")],
             [ab(f"💬 جواب به پیام ریپلای‌شده: {ONOFF[bool(r['to_reply'])]}", f"{s}:to_reply:t")],
             [ab(f"🧽 حذف پیام کلید: {ONOFF[bool(r['del_trigger'])]}", f"{s}:del_trigger:t")],
             [ab(f"🙈 فقط خود شخص ببیند: {ONOFF[bool(r['only_sender'])]}", f"{s}:only_sender:t")],
             [ab(f"⏳ پاک شدن جواب: {human_duration(r['autodel']) if r['autodel'] else 'هرگز'}", f"{s}:autodel:+")],
             [ab("➖", f"{s}:autodel:-", "danger"), ab("➕", f"{s}:autodel:+", "success")],
             [ab(f"⏱ فاصله‌ی ضداسپم: {human_duration(r['cooldown']) if r['cooldown'] else 'ندارد'}", f"{s}:cooldown:+")],
             [ab("➖", f"{s}:cooldown:-", "danger"), ab("➕", f"{s}:cooldown:+", "success")],
             [ab("👁 پیش‌نمایش", f"{b}:pv"), ab(f"{'🟢 فعال' if r['enabled'] else '⚪️ خاموش'}", f"{s}:enabled:t")],
             [ab("⬆️ بالاتر", f"{b}:up"), ab("🗑 حذف پاسخ", f"{b}:del")],
             [ab("🔙 بازگشت", f"adm:gq:{scope}")]]
    await show(event, join_fit(lines, 4000), kb(*rows))


@router.callback_query(F.data.regexp(r"^gq:p:\d+:\d+$"))
async def cb_preview_popup(cb: CallbackQuery, ctx: AppContext) -> None:
    """A popup button of a preview (sent to the admin's private chat): show its text there too."""
    _, _, rid, idx = cb.data.split(":")
    r = await get(ctx, int(rid))
    btns = buttons_of(r) if r else []
    i = int(idx)
    value = btns[i].value if i < len(btns) and btns[i].kind == "popup" else ""
    await cb.answer((plain(value) or "—")[:200], show_alert=True)


@router.callback_query(F.data.regexp(r"^adm:gqi:\d+(:(pv|up|del|delok))?$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    rid = int(parts[2])
    action = parts[3] if len(parts) > 3 else ""
    r = await get(ctx, rid)
    if r is None:
        return await list_screen(cb, ctx, 0)
    scope = scope_of(r)
    if action == "pv":
        sent = await deliver(cb.bot, ctx, cb.from_user.id, content_of(r, cb.from_user, "گروه نمونه"))
        if sent is not None:
            await ctx.cleaner.track(cb.from_user.id, sent.message_id, "notice", 600)
        return await item_screen(cb, ctx, rid)
    if action == "up":
        where = "chat_id IS NULL" if scope == 0 else "chat_id=?"
        args = () if scope == 0 else (scope,)
        prev = await ctx.db.fetchone(f"SELECT id, sort FROM group_replies WHERE {where} AND (sort<? OR (sort=? AND id<?)) "
                                     "ORDER BY sort DESC, id DESC LIMIT 1", (*args, r["sort"], r["sort"], rid))
        if prev:
            await ctx.db.batch([("UPDATE group_replies SET sort=? WHERE id=?", (prev["sort"], rid)),
                                ("UPDATE group_replies SET sort=? WHERE id=?", (r["sort"], prev["id"]))])
            if prev["sort"] == r["sort"]:
                await ctx.db.execute("UPDATE group_replies SET sort=sort-1 WHERE id=?", (rid,))
            groups(ctx).changed()
        return await list_screen(cb, ctx, scope)
    if action == "del":
        return await show(cb, f"🗑 پاسخ سریع «{esc(' / '.join(triggers_of(r)))}» حذف شود؟",
                          kb([ab("✅ بله، حذف شود", f"adm:gqi:{rid}:delok"), ab("↩️ نه", f"adm:gqi:{rid}")]))
    if action == "delok":
        await ctx.db.execute("DELETE FROM group_replies WHERE id=?", (rid,))
        await ctx.db.execute("DELETE FROM group_reply_off WHERE reply_id=?", (rid,))
        groups(ctx).changed()
        await ctx.audit(cb.from_user.id, "quick_delete", " ".join(triggers_of(r)))
        return await list_screen(cb, ctx, scope)
    await item_screen(cb, ctx, rid)


def _step(steps: tuple[int, ...], cur: int, direction: int) -> int:
    if cur in steps:
        i = steps.index(cur) + direction
    else:
        i = sum(1 for s in steps if s < cur) - (1 if direction < 0 else 0)
    return steps[max(0, min(len(steps) - 1, i))]


@router.callback_query(F.data.regexp(r"^adm:gqs:\d+:\w+:[-+tx]$"))
async def cb_set(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, rid, field, op = cb.data.split(":")
    rid = int(rid)
    r = await get(ctx, rid)
    if r is None:
        return await list_screen(cb, ctx, 0)
    value = None
    if field in ("rich", "to_reply", "del_trigger", "only_sender", "enabled") and op == "t":
        value = 0 if r[field] else 1
    elif field == "match" and op == "t":
        opts = list(MATCH_FA)
        value = opts[(opts.index(r["match"]) + 1) % len(opts)]
    elif field == "who" and op == "t":
        value = "admins" if r["who"] == "all" else "all"
    elif field == "align" and op == "t":
        value = ALIGNS[(ALIGNS.index(r["align"]) + 1) % len(ALIGNS)] if r["align"] in ALIGNS else ALIGNS[0]
    elif field in ("autodel", "cooldown") and op in "+-":
        value = _step(AUTODEL if field == "autodel" else COOLDOWN, r[field], 1 if op == "+" else -1)
    elif field == "media" and op == "x":
        await ctx.db.execute("UPDATE group_replies SET ctype=NULL, file_id=NULL WHERE id=?", (rid,))
        groups(ctx).changed()
    if value is not None:
        await ctx.db.execute(f"UPDATE group_replies SET {field}=? WHERE id=?", (value, rid))   # field is whitelisted
        groups(ctx).changed()
        await ctx.audit(cb.from_user.id, "quick_setting", f"{rid} {field}={value}")
    await item_screen(cb, ctx, rid)


EDIT_FIELDS = {"triggers": "🔑 کلیدها", "body": "✏️ متن / رسانه", "title": "✏️ تیتر (ریچ)", "footer": "✏️ پاورقی (ریچ)"}


@router.callback_query(F.data.regexp(r"^adm:gqe:\d+:(triggers|body|title|footer)$"))
async def cb_edit(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, rid, field = cb.data.split(":")
    rid = int(rid)
    r = await get(ctx, rid)
    if r is None:
        return await list_screen(cb, ctx, 0)
    back = f"adm:gqi:{rid}"
    if field == "triggers":
        return await ask(cb, state, "gq_edit", f"{EDIT_FIELDS[field]}\n{TRIGGER_HELP}", back,
                         current=esc("، ".join(triggers_of(r))), rid=rid, field=field)
    if field == "body":
        keep = ("\n\n📎 اگر فقط متن بفرستید، " + (
            f"{MEDIA_FA.get(r['ctype'], 'رسانه')} می‌ماند و فقط متن زیرش عوض می‌شود."
            if r["ctype"] not in NO_CAPTION else f"{MEDIA_FA.get(r['ctype'])} متن ندارد و با متن شما جایگزین می‌شود.")
            if r["ctype"] else "")
        return await ask(cb, state, "gq_edit", f"{EDIT_FIELDS[field]}\n{BODY_HELP}{keep}\n\n"
                         "👇 متن فعلی در پیام زیر است: آن را کپی و ویرایش کنید.", back,
                         current=r["html"], rid=rid, field=field)
    return await ask(cb, state, "gq_edit", f"{EDIT_FIELDS[field]}\nمتن را بفرستید (ایموجی پریمیوم حفظ می‌شود). "
                     "برای حذف، یک نقطه «.» بفرستید.", back, current=r[field], rid=rid, field=field)


@on_input("gq_edit")
async def in_edit(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    rid, field = d["rid"], d["field"]
    if await get(ctx, rid) is None:
        return await list_screen(msg, ctx, 0)
    r = await get(ctx, rid)
    if field == "triggers":
        triggers = clean_triggers(plain(msg.text or ""))
        if triggers:
            await ctx.db.execute("UPDATE group_replies SET triggers=? WHERE id=?", ("\n".join(triggers), rid))
        else:
            await flash(msg, "⚠️ دست‌کم یک کلید لازم است.")
    elif field == "body":
        body = body_of(msg)
        if body is not None and body[1] is None and r["ctype"] and r["ctype"] not in NO_CAPTION:
            body = (body[0], r["ctype"], r["file_id"])       # only text sent: the media stays, its caption changes
        problem = length_problem(body[0], body[1]) if body else None
        if body is None:
            await flash(msg, "⚠️ متن یا رسانه بفرستید.")
        elif problem:
            return await ask(msg, state, "gq_edit", problem, f"adm:gqi:{rid}", rid=rid, field=field)
        else:
            await ctx.db.execute("UPDATE group_replies SET html=?, ctype=?, file_id=?, last_error='' WHERE id=?",
                                 (body[0], body[1], body[2], rid))
            bad = unknown_vars(body[0], VARS)
            if bad:
                await flash(msg, "⚠️ این شورت‌کدها شناخته نشدند و همان‌طور نمایش داده می‌شوند: "
                            + "، ".join(f"<code>{{{esc(b)}}}</code>" for b in bad), seconds=30)
    elif msg.text:
        value = "" if msg.text.strip() == "." else normalize_vars(typed_html(msg)).strip()
        if len(plain(value)) > 300:
            return await ask(msg, state, "gq_edit", f"⚠️ حداکثر ۳۰۰ کاراکتر (الان {len(plain(value))}).",
                             f"adm:gqi:{rid}", rid=rid, field=field)
        await ctx.db.execute(f"UPDATE group_replies SET {field}=? WHERE id=?", (value, rid))    # title / footer
    groups(ctx).changed()
    await ctx.audit(msg.from_user.id, "quick_setting", f"{rid} {field}")
    await item_screen(msg, ctx, rid)


# ---- buttons -------------------------------------------------------------------------------------------------------
async def buttons_screen(event, ctx: AppContext, rid: int) -> None:
    r = await get(ctx, rid)
    if r is None:
        return await list_screen(event, ctx, 0)
    btns = buttons_of(r)
    rows = []
    for i, b in enumerate(btns):
        mark = "↪️ " if b.join and i else ""
        rows.append([ab(f"{mark}{STYLE_FA[b.style].split()[0]} {b.text}", f"adm:gqk:{rid}:{i}")])
    if len(btns) < MAX_BUTTONS:
        rows.append([ab("➕ دکمه‌ی جدید", f"adm:gqk:{rid}:new")])
    rows.append([ab("🔙 بازگشت", f"adm:gqi:{rid}")])
    await show(event, "🔘 <b>دکمه‌های پاسخ</b>\n"
                      "روی هر دکمه بزنید تا متن، رنگ، نوع و جایش را تغییر دهید.\n"
                      "↪️ = کنار دکمه‌ی قبلی (همان ردیف)؛ هر ردیف حداکثر ۸ دکمه.\n\n"
                      "<i>رنگ‌ها: ⚪️ معمولی · 🔵 آبی · 🟢 سبز · 🔴 قرمز (تلگرام فقط همین چهار رنگ را دارد).</i>", kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:gqb:\d+$"))
async def cb_buttons(cb: CallbackQuery, ctx: AppContext) -> None:
    await buttons_screen(cb, ctx, int(cb.data.split(":")[2]))


async def button_screen(event, ctx: AppContext, rid: int, i: int) -> None:
    r = await get(ctx, rid)
    btns = buttons_of(r) if r else []
    if not 0 <= i < len(btns):
        return await buttons_screen(event, ctx, rid) if r else await list_screen(event, ctx, 0)
    b = btns[i]
    base = f"adm:gqk:{rid}:{i}"
    value = {"url": "🔗 لینک", "popup": "💬 متن پاپ‌آپ", "copy": "📋 متنی که کپی می‌شود"}[b.kind]
    warn = "" if b.kind != "url" or _URL.match(b.value) else "\n⚠️ لینک معتبر نیست؛ تا درست نشود دکمه کار نمی‌کند."
    rows = [[ab("✏️ متن دکمه", f"{base}:text"), ab(f"✏️ {value.split(' ', 1)[1]}", f"{base}:value")],
            [ab(f"🎨 رنگ: {STYLE_FA[b.style]}", f"{base}:style"), ab(f"⚙️ نوع: {KIND_FA[b.kind]}", f"{base}:kind")]]
    if i:
        rows.append([ab(f"↪️ کنار دکمه‌ی قبلی: {ONOFF[b.join]}", f"{base}:join")])
    rows += [[ab("⬆️ بالاتر", f"{base}:up"), ab("🗑 حذف دکمه", f"{base}:del")],
             [ab("🔙 بازگشت", f"adm:gqb:{rid}")]]
    await show(event, f"🔘 <b>{esc(b.text)}</b>" + (" (با آیکون پریمیوم)" if b.emoji else "") +
               f"\n{value}: <code>{esc(b.value) or '—'}</code>{warn}\n\n"
               "<b>نوع‌ها:</b> 🔗 لینک (سایت، کانال، ربات) · 💬 پاپ‌آپ (یک متن کوتاه، حداکثر ۲۰۰ نویسه) · "
               "📋 کپی (متنی که با لمس کپی می‌شود)", kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:gqk:\d+:new$"))
async def cb_button_new(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    rid = int(cb.data.split(":")[2])
    if await get(ctx, rid) is None:
        return await list_screen(cb, ctx, 0)
    await ask(cb, state, "gqk_new_text", "➕ <b>دکمه‌ی جدید</b> (۱ از ۲)\nمتن دکمه را بفرستید.\n"
              "<i>اگر یک ایموجی پریمیوم هم بگذارید، آیکون دکمه می‌شود.</i>", f"adm:gqb:{rid}", rid=rid)


@on_input("gqk_new_text")
async def in_button_new_text(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    label, emoji = split_icon(msg)
    label = label[:60]
    if not label:
        return await ask(msg, state, "gqk_new_text", "⚠️ متن دکمه را بفرستید.", f"adm:gqb:{d['rid']}", rid=d["rid"])
    await ask(msg, state, "gqk_new_url", f"➕ <b>{esc(label)}</b> (۲ از ۲)\nلینک دکمه را بفرستید، مثلاً "
              "<code>https://t.me/MrClockHub</code>.\n<i>بعداً می‌توانید نوع دکمه را به پاپ‌آپ یا کپی تغییر دهید.</i>",
              f"adm:gqb:{d['rid']}", rid=d["rid"], label=label, emoji=emoji)


@on_input("gqk_new_url")
async def in_button_new_url(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    url = (msg.text or "").strip()
    if url.startswith("t.me/") or url.startswith("@"):
        url = "https://t.me/" + url.split("/", 1)[-1].lstrip("@") if url.startswith("t.me/") else f"https://t.me/{url[1:]}"
    if not _URL.match(url):
        return await ask(msg, state, "gqk_new_url", "⚠️ لینک باید با <code>https://</code> شروع شود "
                         "(یا <code>@username</code> بفرستید).", f"adm:gqb:{d['rid']}", rid=d["rid"], label=d["label"],
                         emoji=d["emoji"])
    r = await get(ctx, d["rid"])
    if r is None:
        return await list_screen(msg, ctx, 0)
    btns = buttons_of(r)
    if len(btns) < MAX_BUTTONS:
        btns.append(Btn(text=d["label"], kind="url", value=url[:500], emoji=d["emoji"]))
        await save_buttons(ctx, d["rid"], btns)
    await button_screen(msg, ctx, d["rid"], len(btns) - 1)


@router.callback_query(F.data.regexp(r"^adm:gqk:\d+:\d+(:(text|value|style|kind|join|up|del|delok))?$"))
async def cb_button(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    rid, i = int(parts[2]), int(parts[3])
    action = parts[4] if len(parts) > 4 else ""
    r = await get(ctx, rid)
    if r is None:
        return await list_screen(cb, ctx, 0)
    btns = buttons_of(r)
    if not 0 <= i < len(btns):
        return await buttons_screen(cb, ctx, rid)
    b = btns[i]
    base = f"adm:gqk:{rid}:{i}"
    if action == "text":
        return await ask(cb, state, "gqk_text", "✏️ متن جدید دکمه را بفرستید (ایموجی پریمیوم = آیکون دکمه).", base,
                         rid=rid, i=i)
    if action == "value":
        hint = {"url": "لینک را بفرستید (با <code>https://</code> یا <code>@username</code>).",
                "popup": "متن پاپ‌آپ را بفرستید (حداکثر ۲۰۰ نویسه).",
                "copy": "متنی را که با لمس دکمه کپی می‌شود بفرستید."}[b.kind]
        return await ask(cb, state, "gqk_value", f"✏️ {hint}", base, current=esc(b.value), rid=rid, i=i)
    if action == "style":
        b.style = STYLES[(STYLES.index(b.style) + 1) % len(STYLES)] if b.style in STYLES else STYLES[0]
    elif action == "kind":
        b.kind = KINDS[(KINDS.index(b.kind) + 1) % len(KINDS)]
    elif action == "join":
        b.join = not b.join
    elif action == "up" and i:
        btns[i - 1], btns[i] = btns[i], btns[i - 1]
        await save_buttons(ctx, rid, btns)
        return await buttons_screen(cb, ctx, rid)
    elif action == "del":
        return await show(cb, f"🗑 دکمه‌ی «{esc(b.text)}» حذف شود؟",
                          kb([ab("✅ بله، حذف شود", f"{base}:delok"), ab("↩️ نه", base)]))
    elif action == "delok":
        btns.pop(i)
        if btns and i == 0:
            btns[0].join = False
        await save_buttons(ctx, rid, btns)
        return await buttons_screen(cb, ctx, rid)
    if action:
        await save_buttons(ctx, rid, btns)
    await button_screen(cb, ctx, rid, i)


@on_input("gqk_text")
async def in_button_text(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    r = await get(ctx, d["rid"])
    btns = buttons_of(r) if r else []
    label, emoji = split_icon(msg)
    if 0 <= d["i"] < len(btns) and label:
        btns[d["i"]].text, btns[d["i"]].emoji = label[:60], emoji
        await save_buttons(ctx, d["rid"], btns)
    await button_screen(msg, ctx, d["rid"], d["i"])


@on_input("gqk_value")
async def in_button_value(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    r = await get(ctx, d["rid"])
    btns = buttons_of(r) if r else []
    value = (msg.text or "").strip()
    if 0 <= d["i"] < len(btns) and value:
        b = btns[d["i"]]
        if b.kind == "url":
            if value.startswith("@"):
                value = f"https://t.me/{value[1:]}"
            elif value.startswith("t.me/"):
                value = "https://" + value
            if not _URL.match(value):
                await flash(msg, "⚠️ لینک باید با <code>https://</code> شروع شود.")
                return await button_screen(msg, ctx, d["rid"], d["i"])
        elif b.kind == "popup" and len(value) > 200:
            await flash(msg, "⚠️ متن پاپ‌آپ حداکثر ۲۰۰ نویسه است؛ کوتاه شد.")
        b.value = value[:200] if b.kind == "popup" else value[:500]
        await save_buttons(ctx, d["rid"], btns)
    await button_screen(msg, ctx, d["rid"], d["i"])
