"""Visual editor for the main menu (and sub-menus)."""
from __future__ import annotations

from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ... import menu as menu_svc
from ...context import AppContext
from ...core.buttons import STYLE_ICON, STYLE_NAME, next_style
from ...core.htmlutil import esc, first_custom_emoji
from ...ui import ab, flash, kb, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-menu"), "settings")

KIND_NAMES = {"ads": "📢 خرید تبلیغ (سیستمی)", "text": "📝 نمایش متن", "url": "🔗 لینک",
              "submenu": "📂 زیرمنو", "support": "🆘 پشتیبانی (سیستمی)",
              "service": "🛎 درخواست خدمات (سیستمی؛ پیش‌فرض خاموش، اگر روشن شود کنار دکمه‌ی تبلیغات می‌آید)",
              "pay_service": "💳 پرداخت خدمات (سیستمی؛ پیش‌فرض خاموش — ولت آن در 🛒 فروش و پرداخت تنظیم می‌شود)",
              "donate": "💝 دونیت (سیستمی؛ پیش‌فرض خاموش — ولت آن در 🛒 فروش و پرداخت تنظیم می‌شود)"}


def _back(parent: int | None) -> str:
    return f"adm:menu:{parent or 0}"


async def list_screen(event, ctx: AppContext, parent_id: int | None) -> None:
    rows = await menu_svc.items(ctx, parent_id, only_enabled=False)
    title = "🧩 <b>منوی اصلی ربات</b>"
    if parent_id:
        p = await ctx.db.fetchone("SELECT title FROM menu_items WHERE id=?", (parent_id,))
        title = f"📂 <b>زیرمنو: {esc(p['title'])}</b>"
    pattern = menu_svc.pattern_of(rows)
    lines = [title, "", "روی هر دکمه بزنید تا ویرایشش کنید (عنوان، رنگ، ایموجی، لینک، ترتیب، روشن/خاموش).",
             "چیدمان زیر همان چیزی است که کاربر می‌بیند (دکمه‌های 🚫 خاموش، به کاربر نشان داده نمی‌شوند).",
             f"📐 چیدمان فعلی ردیف‌ها: <b>{' · '.join(map(str, pattern)) or '—'}</b>"]
    if not rows:
        lines.append("\n<i>هنوز دکمه‌ای وجود ندارد.</i>")

    def edit_btn(r):
        mark = "" if r["enabled"] else "🚫 "
        return ab(f"{mark}{r['title']}", f"adm:mi:{r['id']}", r["style"]).model_copy(
            update={"icon_custom_emoji_id": r["emoji_id"]})

    keyboard = menu_svc.layout(rows, edit_btn)
    keyboard.append([ab("➕ افزودن دکمه", f"adm:mnew:{parent_id or 0}"),
                     ab("📐 تعیین چیدمان", f"adm:mlay:{parent_id or 0}")])
    keyboard.append([ab("🔙 بازگشت", "adm:c:look" if not parent_id else _back(
        await ctx.db.scalar("SELECT parent_id FROM menu_items WHERE id=?", (parent_id,))))])
    await show(event, "\n".join(lines), kb(*keyboard))


@router.callback_query(F.data.startswith("adm:menu:"))
async def cb_list(cb: CallbackQuery, ctx: AppContext) -> None:
    pid = int(cb.data.split(":")[2]) or None
    await list_screen(cb, ctx, pid)


async def item_screen(event, ctx: AppContext, item_id: int) -> None:
    r = await ctx.db.fetchone("SELECT * FROM menu_items WHERE id=?", (item_id,))
    if not r:
        await list_screen(event, ctx, None)
        return
    lines = [
        f"🧩 <b>{esc(r['title'])}</b>",
        f"نوع: {KIND_NAMES[r['kind']]}",
        f"وضعیت: {'✅ فعال' if r['enabled'] else '🚫 غیرفعال'}",
        f"رنگ: {STYLE_ICON[r['style']]} {STYLE_NAME[r['style']]}",
        f"ایموجی پریمیوم: {'✅ تنظیم شده' if r['emoji_id'] else '—'}",
        f"هم‌ردیف با دکمه‌ی قبلی: {'بله' if r['join_prev'] else 'خیر'}",
    ]
    if r["system"]:
        lines.append("🔒 <i>دکمه‌ی اصلی ربات است: حذف نمی‌شود، فقط می‌توانید فعال/غیرفعالش کنید یا ظاهرش را عوض کنید.</i>")
    lines.insert(1, f"🇬🇧 عنوان انگلیسی: {esc(r['title_en']) if r['title_en'] else '— (برای کاربران انگلیسی، عنوان فارسی نمایش داده می‌شود)'}")
    if r["kind"] == "url":
        lines.append(f"لینک: <code>{esc(r['payload'])}</code>")
    if r["kind"] == "text":
        lines.append("متن: " + ("تنظیم شده ✅" if r["payload"] else "⚠️ خالی")
                     + f"  |  🇬🇧 متن انگلیسی: {'✅' if r['payload_en'] else '—'}")
    preview = menu_svc.item_button(r, "adm:noop", lang="fa").model_copy(update={"url": None, "callback_data": "adm:noop"})
    i = r["id"]
    rows: list[Any] = [
        [preview],
        [ab("✏️ عنوان", f"adm:mi:{i}:title"), ab(f"🎨 رنگ: {STYLE_ICON[r['style']]}", f"adm:mi:{i}:style")],
        [ab("🇬🇧 عنوان انگلیسی", f"adm:mi:{i}:title_en")],
        [ab("✨ ایموجی پریمیوم", f"adm:mi:{i}:emoji")]
        + ([ab("🧹 حذف ایموجی", f"adm:mi:{i}:noemoji")] if r["emoji_id"] else []),
        [ab("⬆️", f"adm:mi:{i}:up"), ab("⬇️", f"adm:mi:{i}:down"),
         ab("↔️ هم‌ردیف", f"adm:mi:{i}:join")],
        [ab("🚫 غیرفعال کن" if r["enabled"] else "✅ فعال کن", f"adm:mi:{i}:toggle")],
    ]
    if r["kind"] in ("text", "url"):
        rows.append([ab("📝 ویرایش متن" if r["kind"] == "text" else "🔗 ویرایش لینک", f"adm:mi:{i}:content")])
    if r["kind"] == "text":
        rows.append([ab("🇬🇧 ویرایش متن انگلیسی", f"adm:mi:{i}:content_en")])
    if r["kind"] == "submenu":
        rows.append([ab("📂 ویرایش دکمه‌های داخل", f"adm:menu:{i}")])
    if not r["system"]:
        rows.append([ab("🗑 حذف", f"adm:mi:{i}:del", "danger")])
    rows.append([ab("🔙 بازگشت", _back(r["parent_id"]))])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:mi:\d+(:\w+)?$"))
async def cb_item(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    i = int(parts[2])
    action = parts[3] if len(parts) > 3 else ""
    r = await ctx.db.fetchone("SELECT * FROM menu_items WHERE id=?", (i,))
    if not r:
        await list_screen(cb, ctx, None)
        return
    back = f"adm:mi:{i}"
    if action == "up":
        await menu_svc.move(ctx, i, -1)
    elif action == "down":
        await menu_svc.move(ctx, i, +1)
    elif action == "join":
        await ctx.db.execute("UPDATE menu_items SET join_prev=1-join_prev WHERE id=?", (i,))
    elif action == "toggle":
        await ctx.db.execute("UPDATE menu_items SET enabled=1-enabled WHERE id=?", (i,))
    elif action == "style":
        await ctx.db.execute("UPDATE menu_items SET style=? WHERE id=?", (next_style(r["style"]), i))
    elif action == "noemoji":
        await ctx.db.execute("UPDATE menu_items SET emoji_id=NULL WHERE id=?", (i,))
    elif action == "title":
        return await ask(cb, state, "mi_title", "✏️ عنوان جدید دکمه را بفرستید.\n"
                         "<i>اگر ایموجی پریمیوم هم بگذارید، به‌عنوان آیکون دکمه ثبت می‌شود.</i>", back, id=i)
    elif action == "title_en":
        return await ask(cb, state, "mi_title_en", "🇬🇧 عنوان <b>انگلیسی</b> دکمه را بفرستید.\n"
                         "برای پاک کردن (نمایش عنوان فارسی) یک نقطه «.» بفرستید.", back, id=i)
    elif action == "content_en":
        return await ask(cb, state, "mi_content_en", "🇬🇧 متن <b>انگلیسی</b> این دکمه را بفرستید (قالب‌بندی حفظ می‌شود).\n"
                         "برای پاک کردن یک نقطه «.» بفرستید.", back, id=i)
    elif action == "emoji":
        return await ask(cb, state, "mi_emoji", "✨ یک پیام حاوی <b>ایموجی پریمیوم</b> بفرستید "
                         "(فقط خود ایموجی کافی است).", back, id=i)
    elif action == "content":
        prompt = ("📝 متنی که با زدن این دکمه نمایش داده می‌شود را بفرستید.\n"
                  "قالب‌بندی (بولد، لینک، ایموجی پریمیوم...) حفظ می‌شود."
                  if r["kind"] == "text" else "🔗 لینک جدید را بفرستید (http(s):// یا t.me/...).")
        return await ask(cb, state, "mi_content", prompt, back, id=i)
    elif action == "del":
        if r["system"]:
            await cb.answer("این دکمه سیستمی است؛ فقط می‌توانید غیرفعالش کنید.", show_alert=True)
            return
        n = await ctx.db.scalar("SELECT COUNT(*) FROM menu_items WHERE parent_id=?", (i,), 0)
        extra = f"\n⚠️ {n} دکمه‌ی داخل آن هم حذف می‌شود." if n else ""
        await show(cb, f"🗑 دکمه «{esc(r['title'])}» حذف شود؟{extra}",
                   kb([ab("✅ بله، حذف کن", f"adm:mi:{i}:delok", "danger"), ab("↩️ نه", back)]))
        return
    elif action == "delok":
        if not r["system"]:
            await ctx.db.execute("DELETE FROM menu_items WHERE id=?", (i,))
            await ctx.audit(cb.from_user.id, "menu_delete", r["title"])
        await list_screen(cb, ctx, r["parent_id"])
        return
    await item_screen(cb, ctx, i)


def split_title(msg: Message) -> tuple[str, str | None]:
    """Button title from a message; a premium emoji inside becomes the icon."""
    text = (msg.text or "").strip()
    emo = first_custom_emoji(msg)
    if emo:
        text = text.replace(emo[1], "", 1).strip()
    return text[:60], emo[0] if emo else None


@on_input("mi_title")
async def in_title(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    title, emoji_id = split_title(msg)
    if not title:
        await flash(msg, "⚠️ عنوان خالی است.")
    else:
        await ctx.db.execute("UPDATE menu_items SET title=? WHERE id=?", (title, d["id"]))
        if emoji_id:
            await ctx.db.execute("UPDATE menu_items SET emoji_id=? WHERE id=?", (emoji_id, d["id"]))
    await item_screen(msg, ctx, d["id"])


@on_input("mi_title_en")
async def in_title_en(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    title, _ = split_title(msg)
    await ctx.db.execute("UPDATE menu_items SET title_en=? WHERE id=?", (None if title in ("", ".") else title, d["id"]))
    await item_screen(msg, ctx, d["id"])


@on_input("mi_content_en")
async def in_content_en(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    text = (msg.text or "").strip()
    if not text:
        await flash(msg, "⚠️ فقط متن بفرستید.")
    else:
        await ctx.db.execute("UPDATE menu_items SET payload_en=? WHERE id=?",
                             (None if text == "." else msg.html_text, d["id"]))
    await item_screen(msg, ctx, d["id"])


@on_input("mi_emoji")
async def in_emoji(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    emo = first_custom_emoji(msg)
    if not emo:
        await flash(msg, "⚠️ ایموجی پریمیوم پیدا نشد (ایموجی معمولی را می‌توانید داخل خود عنوان بنویسید).")
    else:
        await ctx.db.execute("UPDATE menu_items SET emoji_id=? WHERE id=?", (emo[0], d["id"]))
    await item_screen(msg, ctx, d["id"])


def valid_url(u: str) -> bool:
    return u.startswith(("http://", "https://", "tg://", "t.me/")) and " " not in u


def norm_url(u: str) -> str:
    return "https://" + u if u.startswith("t.me/") else u


@on_input("mi_content")
async def in_content(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    r = await ctx.db.fetchone("SELECT kind FROM menu_items WHERE id=?", (d["id"],))
    if r and r["kind"] == "url":
        url = (msg.text or "").strip()
        if not valid_url(url):
            await flash(msg, "⚠️ لینک نامعتبر است.")
        else:
            await ctx.db.execute("UPDATE menu_items SET payload=? WHERE id=?", (norm_url(url), d["id"]))
    elif r:
        await ctx.db.execute("UPDATE menu_items SET payload=? WHERE id=?", (msg.html_text, d["id"]))
    await item_screen(msg, ctx, d["id"])


# ---------------- layout ----------------
@router.callback_query(F.data.startswith("adm:mlay:"))
async def cb_layout(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    pid = int(cb.data.split(":")[2])
    rows = await menu_svc.items(ctx, pid or None, only_enabled=False)
    cur = " ".join(map(str, menu_svc.pattern_of(rows))) or "—"
    await ask(cb, state, "mi_layout", "📐 <b>چیدمان دکمه‌ها</b>\n\n"
              "تعداد دکمه‌های هر ردیف را به ترتیب بفرستید (۱ تا ۴ در هر ردیف). مثال‌ها:\n"
              "<code>1 2 1</code> ← ردیف اول تکی، بعدی دوتایی، بعدی دوباره تکی\n"
              "<code>2 2 1</code> ← دو ردیف دوتایی و یک ردیف تکی\n\n"
              f"چیدمان فعلی: <code>{cur}</code>\n"
              "<i>ترتیب دکمه‌ها با ⬆️⬇️ داخل هر دکمه عوض می‌شود؛ هم‌ردیف بودن را هم می‌توانید تک‌تک با ↔️ تغییر دهید.</i>",
              _back(pid or None), parent=pid)


@on_input("mi_layout")
async def in_layout(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    sizes = menu_svc.parse_pattern(msg.text or "")
    if not sizes:
        await flash(msg, "⚠️ الگو نامعتبر است. مثال: 1 2 1 (هر عدد بین ۱ تا ۴)")
    else:
        await menu_svc.apply_pattern(ctx, d["parent"] or None, sizes)
        await ctx.audit(msg.from_user.id, "menu_layout", " ".join(map(str, sizes)))
    await list_screen(msg, ctx, d["parent"] or None)


# ---------------- creation ----------------
@router.callback_query(F.data.startswith("adm:mnew:"))
async def cb_new(cb: CallbackQuery, ctx: AppContext) -> None:
    pid = int(cb.data.split(":")[2])
    await show(cb, "➕ نوع دکمه‌ی جدید؟",
               kb([ab("📝 نمایش متن", f"adm:mk:{pid}:text")],
                  [ab("🔗 لینک", f"adm:mk:{pid}:url")],
                  [ab("📂 زیرمنو", f"adm:mk:{pid}:submenu")],
                  [ab("🔙 بازگشت", _back(pid))]))


@router.callback_query(F.data.startswith("adm:mk:"))
async def cb_kind(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, pid, kind = cb.data.split(":")
    await ask(cb, state, "mi_new_title", "✏️ عنوان دکمه را بفرستید.\n"
              "<i>ایموجی پریمیوم داخل عنوان به‌عنوان آیکون ثبت می‌شود.</i>",
              _back(int(pid)), parent=int(pid), kind=kind)


async def _create(ctx: AppContext, parent: int, kind: str, title: str, emoji_id: str | None,
                  payload: str = "") -> int:
    last = await ctx.db.scalar("SELECT MAX(sort) FROM menu_items WHERE parent_id IS ?", (parent or None,), 0)
    return await ctx.db.execute(
        "INSERT INTO menu_items(parent_id, kind, title, payload, sort, emoji_id) VALUES(?,?,?,?,?,?)",
        (parent or None, kind, title, payload, last + 10, emoji_id))


@on_input("mi_new_title")
async def in_new_title(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    title, emoji_id = split_title(msg)
    back = _back(d["parent"])
    if not title:
        await flash(msg, "⚠️ عنوان خالی است. دوباره از «➕ افزودن دکمه» شروع کنید.")
        return await list_screen(msg, ctx, d["parent"] or None)
    if d["kind"] == "submenu":
        i = await _create(ctx, d["parent"], "submenu", title, emoji_id)
        return await item_screen(msg, ctx, i)
    prompt = ("📝 متنی که با زدن این دکمه نمایش داده شود را بفرستید."
              if d["kind"] == "text" else "🔗 لینک را بفرستید (http(s):// یا t.me/...).")
    await ask(msg, state, "mi_new_content", prompt, back,
              parent=d["parent"], kind=d["kind"], title=title, emoji_id=emoji_id)


@on_input("mi_new_content")
async def in_new_content(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    if d["kind"] == "url":
        url = (msg.text or "").strip()
        if not valid_url(url):
            await flash(msg, "⚠️ لینک نامعتبر است. دوباره از «➕ افزودن دکمه» شروع کنید.")
            return await list_screen(msg, ctx, d["parent"] or None)
        payload = norm_url(url)
    else:
        payload = msg.html_text
    i = await _create(ctx, d["parent"], d["kind"], d["title"], d["emoji_id"], payload)
    await item_screen(msg, ctx, i)
