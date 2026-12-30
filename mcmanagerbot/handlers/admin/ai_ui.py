"""🧠 AI admin panel: provider connections, model roles (main/backup/strong/embedding), per-source docs, rules, groups,
budget, 🧪 test, 🗂 question log, 📝 notes and 🎯 evaluations."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from ...ai import brief, budget, crypto, docs, evals, providers
from ...ai import guide as user_guide
from ...ai.answer import DEFAULT_RULES, answer
from ...ai.providers import MODEL_ID_RE, PROVIDERS, ProviderError, normalize_base_url
from ...context import AppContext
from ...core.htmlutil import cut_text, esc, join_fit, preview
from ...core.perms import can
from ...core.utils import ascii_digits, parse_number
from ...group.ai import bot_username, build_answer_content
from ...group.common import groups
from ...group.render import deliver
from ...services import history
from ...services.tickets import since
from ...ui import ab, flash, kb, paged, send, show
from .github_ui import parse_repo
from .guards import guard
from .inputs import Input, ask, on_input

router = guard(Router(name="admin-ai"), "settings")
keys_router = guard(Router(name="admin-ai-keys"), "ai_keys")

log = logging.getLogger("mcmanagerbot.admin.ai")

PER_PAGE = 8
STATUS_DOT = {"ok": "🟢", "error": "🔴", "rekey": "🟡", "": "⚪️"}


# ---- helpers ---------------------------------------------------------------------------------------------------------
async def _refresh_rekey(ctx: AppContext) -> None:
    """Detect any stored keys that can no longer be decrypted (e.g. backup restored on a new server)."""
    rows = await ctx.db.fetchall("SELECT id, key_enc, status FROM ai_conns WHERE key_enc<>'' AND status<>'rekey'")
    for r in rows:
        if crypto.decrypt(ctx.config, r["key_enc"]) is None:
            await ctx.db.execute(
                "UPDATE ai_conns SET status='rekey', last_error=? WHERE id=?",
                ("کلید قابل خواندن نیست؛ دوباره وارد کنید.", r["id"]),
            )


async def _model_display(ctx: AppContext, model_id: int | None) -> str:
    if not model_id:
        return "—"
    r = await ctx.db.fetchone(
        "SELECT m.label, m.model, c.provider FROM ai_models m JOIN ai_conns c ON c.id=m.conn_id WHERE m.id=?",
        (model_id,),
    )
    if not r:
        return "—"
    name = r["label"] or r["model"]
    if r["provider"] == "claude_gw":
        name += " · واسطه"
    return name


async def _store_models(ctx: AppContext, conn_id: int, models: list[providers.ModelInfo]) -> None:
    """Upsert fetched models for a connection while preserving owner-edited prices."""
    existing = {
        r["model"]: (r["price_in"], r["price_out"])
        for r in await ctx.db.fetchall("SELECT model, price_in, price_out FROM ai_models WHERE conn_id=?", (conn_id,))
    }
    stmts = []
    for m in models:
        pin, pout = m.price_in, m.price_out
        if m.model in existing and existing[m.model][0] is not None and pin is None:
            pin, pout = existing[m.model]
        stmts.append((
            "INSERT INTO ai_models(conn_id, model, label, price_in, price_out, recommended) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(conn_id, model) DO UPDATE SET label=excluded.label, "
            "price_in=COALESCE(ai_models.price_in, excluded.price_in), "
            "price_out=COALESCE(ai_models.price_out, excluded.price_out), "
            "recommended=excluded.recommended",
            (conn_id, m.model, m.label, pin, pout, 1 if m.recommended else 0),
        ))
    if stmts:
        await ctx.db.batch(stmts)


def _fmt_price(pin: float | None, pout: float | None) -> str:
    if pin is None or pout is None:
        return ""
    return f" · ${pin:g}/${pout:g}"


# ---- 1. home (adm:ai) ------------------------------------------------------------------------------------------------
async def home_screen(event, ctx: AppContext, role: str | None) -> None:
    await _refresh_rekey(ctx)
    on = bool(ctx.settings.get("ai_on"))
    main_id = ctx.settings.get("ai_main")
    bak_id = ctx.settings.get("ai_backup")
    main_lbl = await _model_display(ctx, main_id)
    bak_lbl = await _model_display(ctx, bak_id)

    t = await budget.today_stats(ctx)
    m = await budget.month_stats(ctx)
    day_cap = float(ctx.settings.get("ai_day_usd") or 0)
    mon_cap = float(ctx.settings.get("ai_month_usd") or 0)

    dcfg = ctx.settings.get("ai_docs") or {}
    dstate = ctx.settings.get("ai_docs_state") or {}
    repo = (dcfg.get("repo") or "").strip()
    site = (dcfg.get("site") or "").strip()
    source_lbl = repo or site

    lines = [
        f"🧠 <b>هوش مصنوعی</b> — {'🟢 روشن' if on else '⚪️ خاموش'}",
        f"مدل اصلی: <b>{esc(main_lbl)}</b> · پشتیبان: <b>{esc(bak_lbl)}</b>",
    ]
    extra = []
    if ctx.settings.get("ai_strong"):
        extra.append(f"🚀 قوی: <b>{esc(await _model_display(ctx, ctx.settings.get('ai_strong')))}</b>")
    if ctx.settings.get("ai_embed"):
        extra.append(f"🧬 معنایی: <b>{esc(await _model_display(ctx, ctx.settings.get('ai_embed')))}</b>")
    if extra:
        lines.append(" · ".join(extra))
    lines += [
        f"امروز: <b>{t['questions']}</b> سؤال · ${t['cost_usd']:.2f} از سقف ${day_cap:g} · "
        f"این ماه: ${m['cost_usd']:.2f} از ${mon_cap:g}",
    ]
    if source_lbl:
        chk = f" · به‌روزرسانی: {since(dstate['checked'])}" if dstate.get("checked") else ""
        doc_line = f"📚 داکیومنت: <code>{esc(source_lbl)}</code> · {dstate.get('sections', 0)} بخش{chk}"
        if dstate.get("error"):
            doc_line += f"\n⚠️ {esc(dstate['error'])}"
        lines.append(doc_line)
    else:
        lines.append("📚 داکیومنت: تنظیم نشده")

    # Warnings
    warns: list[str] = []
    conns = await ctx.db.fetchall("SELECT id, title, provider, status, last_error FROM ai_conns ORDER BY id")
    if not conns:
        warns.append("هیچ اتصالی ثبت نشده (🔌 اتصال‌ها).")
    for c in conns:
        title = c["title"] or (PROVIDERS[c["provider"]].button if c["provider"] in PROVIDERS else c["provider"])
        if c["status"] == "rekey":
            warns.append(f"🔑 کلید اتصال {esc(title)} باید دوباره وارد شود (بکاپ روی سرور جدید برگردانده شده)")
        elif c["last_error"] and c["last_error"].startswith("⚠️"):
            warns.append(f"{esc(title)}: {esc(c['last_error'])}")
    if not main_id:
        warns.append("مدل اصلی انتخاب نشده (🔁 تعویض مدل).")
    if main_id and bak_id and main_id == bak_id:
        warns.append("مدل اصلی و پشتیبان یکی هستند.")
    if not source_lbl or not dstate.get("sections"):
        warns.append("داکیومنت هنوز ایندکس نشده (📚 داکیومنت).")
    if warns:
        lines.append("")
        for w in warns:
            lines.append(f"⚠️ {w}" if not w.startswith(("🔑", "⚠️")) else w)

    rows = [
        [ab("🔁 تعویض مدل", "adm:ai:sw"), ab("⏸ خاموش" if on else "▶️ روشن", "adm:ai:tog")],
        [ab("🧪 یه سؤال بپرس", "adm:ai:t")],
        [ab("📚 داکیومنت", "adm:ai:kb"), ab("📜 قوانین", "adm:ai:rl")],
        [ab("👥 گروه‌ها", "adm:ai:gr"), ab("💰 سقف هزینه", "adm:ai:$")],
        [ab("🗂 سؤال‌ها و جواب‌ها", "adm:ai:lg"), ab("📝 یادداشت‌ها", "adm:ai:nt")],
        [ab("🎯 ارزیابی مدل‌ها", "adm:ai:ev")],
    ]
    if can(role, "ai_keys"):
        rows.append([ab("🔌 اتصال‌ها", "adm:ai:cn"), ab("♻️ بازنشانی تنظیمات", "adm:ai:rst")])
    else:
        rows.append([ab("♻️ بازنشانی تنظیمات", "adm:ai:rst")])
    rows.append([ab("🔙 بازگشت", "adm:set")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:ai")
async def cb_home(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    await home_screen(cb, ctx, role)


@router.callback_query(F.data == "adm:ai:tog")
async def cb_toggle(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    cur = bool(ctx.settings.get("ai_on"))
    if not cur and not ctx.settings.get("ai_main"):
        return await cb.answer("⚠️ ابتدا یک مدل اصلی انتخاب کنید.", show_alert=True)
    await history.set_bot(ctx, "ai_on", not cur)
    await ctx.audit(cb.from_user.id, "setting", f"ai_on={not cur}")
    await home_screen(cb, ctx, role)


@router.callback_query(F.data.in_({"adm:ai:rst", "adm:ai:rstok"}))
async def cb_reset_all(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    if cb.data == "adm:ai:rst":
        cap_note = "، سقف‌های هزینه" if can(role, "ai_keys") else ""
        return await show(
            cb,
            f"♻️ <b>بازنشانی تنظیمات هوش مصنوعی</b>\n\n"
            f"همه‌ی تنظیمات هوش مصنوعی (روشن/خاموش، مدل‌های اصلی، پشتیبان، قوی، معنایی و شناسنامه، عمق فکر، قوانین، "
            f"تنظیمات و ایندکس داکیومنت سراسری و شناسنامه‌ی پروژه{cap_note}) "
            f"به حالت پیش‌فرض برمی‌گردد تا از اول تنظیم کنید.\n\n"
            f"<i>یادداشت‌های 📝، تاریخچه‌ی سؤال‌ها و اتصال‌ها و کلیدهای API ثبت‌شده حفظ می‌شوند؛ برای حذف آن‌ها به «🔌 اتصال‌ها» بروید.</i>",
            kb([ab("✅ بله، بازنشانی شود", "adm:ai:rstok"), ab("↩️ نه", "adm:ai")]),
        )
    await ctx.settings.set("ai_on", False)
    await ctx.settings.set("ai_main", None)
    await ctx.settings.set("ai_backup", None)
    await ctx.settings.set("ai_strong", None)
    await ctx.settings.set("ai_brief_model", None)
    await ctx.settings.set("ai_guide", True)
    await ctx.settings.set("ai_brief_on", True)
    await ctx.settings.set("ai_brief_extra", {})
    await ctx.settings.set("ai_effort", "low")
    await ctx.settings.set("ai_effort_strong", "high")
    await _set_embed(ctx, None, cb.from_user.id)
    await ctx.settings.set("ai_rules", "")
    await docs.clear_docs(ctx)
    if can(role, "ai_keys"):
        await ctx.settings.set("ai_day_usd", 1.0)
        await ctx.settings.set("ai_month_usd", 10.0)
        await ctx.settings.set("ai_unpriced_daily", 200)
        await ctx.settings.set("ai_warned", {"day": 0, "level": 0})
    await ctx.audit(cb.from_user.id, "ai_reset", "defaults")
    await cb.answer("✅ تنظیمات هوش مصنوعی به پیش‌فرض برگشت.", show_alert=True)
    await home_screen(cb, ctx, role)


# ---- 2. model switch (adm:ai:sw) -------------------------------------------------------------------------------------
ROLES = {
    "m": ("ai_main", "🧠 اصلی", "🧠 <b>انتخاب مدل اصلی</b>"),
    "b": ("ai_backup", "🛟 پشتیبان", "🛟 <b>انتخاب مدل پشتیبان</b>"),
    "s": ("ai_strong", "🚀 قوی", "🚀 <b>انتخاب مدل قوی</b>\n<i>وقتی مدل اصلی جواب را پیدا نکند، سؤال یک بار دیگر با این مدل "
                                 "(معمولاً گران‌تر و باهوش‌تر) پرسیده می‌شود.</i>"),
    "e": ("ai_embed", "🧬 جستجوی معنایی", "🧬 <b>انتخاب مدل embedding</b>\n<i>اختیاری: با یک مدل embedding (اتصال‌های "
                                         "سازگار با OpenAI) سؤال فارسی، کد و داکیومنت انگلیسی را هم پیدا می‌کند. "
                                         "بعد از انتخاب، با به‌روزرسانی بعدی داکیومنت بردارها ساخته می‌شوند.</i>"),
    "k": ("ai_brief_model", "🗺 شناسنامه", "🗺 <b>انتخاب مدل شناسنامه‌ی پروژه</b>\n<i>اختیاری: این مدل یک بار کل کد را "
                                          "می‌خواند، برای هر فایل خلاصه می‌نویسد و شناسنامه‌ی پروژه را می‌سازد (بعد فقط "
                                          "فایل‌های تغییرکرده). اگر انتخاب نشود، مدل قوی و بعد مدل اصلی این کار را "
                                          "می‌کنند.</i>"),
}
EFFORTS = {"low": "⚡️ کم", "medium": "⚖️ متوسط", "high": "🧠 زیاد"}
_EFFORT_KEYS = {"m": ("ai_effort", "low"), "s": ("ai_effort_strong", "high")}


async def switch_screen(event, ctx: AppContext) -> None:
    lbl = {w: await _model_display(ctx, ctx.settings.get(k)) for w, (k, _, _) in ROLES.items()}
    lines = [
        "🔁 <b>تعویض مدل</b>",
        "مدل اصلی پاسخ سؤال‌ها را می‌دهد؛ اگر خطا داد، ربات خودکار سراغ مدل پشتیبان می‌رود. "
        "اگر جواب پیدا نشد، مدل قوی (اختیاری) یک بار دیگر تلاش می‌کند.",
        "",
    ]
    lines += [f"{name}: <b>{esc(lbl[w])}</b>" for w, (_, name, _) in ROLES.items()]
    if ctx.settings.get("ai_main") and ctx.settings.get("ai_main") == ctx.settings.get("ai_backup"):
        lines += ["", "⚠️ مدل اصلی و پشتیبان یکی هستند؛ بهتر است یک مدل دیگر برای پشتیبان بگذارید."]
    eff = {w: EFFORTS.get(ctx.settings.get(k) or d, EFFORTS[d]) for w, (k, d) in _EFFORT_KEYS.items()}
    lines += ["", f"🤔 عمق فکر Claude — اصلی و پشتیبان: <b>{eff['m']}</b> · قوی: <b>{eff['s']}</b>",
              "<i>کم = جواب سریع و ارزان؛ زیاد = دقیق‌تر ولی کندتر (فقط روی مدل‌های Claude اثر دارد).</i>"]
    rows = [[ab(f"{name}: {lbl[w]}"[:48], f"adm:ai:sw:{w}")] for w, (_, name, _) in ROLES.items()]
    rows.append([ab(f"🤔 فکر اصلی: {eff['m']}", "adm:ai:ef:m"), ab(f"🤔 فکر قوی: {eff['s']}", "adm:ai:ef:s")])
    rows.append([ab("🔙 بازگشت", "adm:ai")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:ai:sw")
async def cb_switch(cb: CallbackQuery, ctx: AppContext) -> None:
    await switch_screen(cb, ctx)


@router.callback_query(F.data.regexp(r"^adm:ai:ef:(m|s)$"))
async def cb_effort(cb: CallbackQuery, ctx: AppContext) -> None:
    key, default = _EFFORT_KEYS[cb.data.rsplit(":", 1)[1]]
    order = list(EFFORTS)
    cur = ctx.settings.get(key) or default
    nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else default
    await history.set_bot(ctx, key, nxt)
    await ctx.audit(cb.from_user.id, "setting", f"{key}={nxt}")
    await switch_screen(cb, ctx)


async def role_models_screen(event, ctx: AppContext, which: str, page: int = 0) -> None:
    setting_key, _, title = ROLES[which]
    cur_id = ctx.settings.get(setting_key)
    models = await ctx.db.fetchall(
        "SELECT m.*, c.provider, c.title AS conn_title FROM ai_models m "
        "JOIN ai_conns c ON c.id = m.conn_id WHERE c.status='ok' "
        "ORDER BY m.recommended DESC, c.id ASC, m.label ASC",
    )
    if which == "e":
        models = [m for m in models if PROVIDERS.get(m["provider"]) and PROVIDERS[m["provider"]].kind == "openai"]
    total = len(models)
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = max(0, min(pages - 1, page))
    chunk = models[page * PER_PAGE:(page + 1) * PER_PAGE]

    lines = [title]
    if not models:
        lines += ["", "<i>هیچ اتصال فعالی با مدل آماده وجود ندارد. ابتدا از «🔌 اتصال‌ها» یک سرویس وصل کنید.</i>"]
    else:
        lines.append(f"صفحه {page + 1} از {pages} · {total} مدل")

    rows = []
    for m in chunk:
        mark = "✅ " if m["id"] == cur_id else ""
        gw_suf = " · واسطه" if m["provider"] == "claude_gw" else ""
        price = _fmt_price(m["price_in"], m["price_out"])
        lbl = f"{mark}{m['label'] or m['model']}{gw_suf}{price}"[:56]
        rows.append([ab(lbl, f"adm:ai:pk:{which}:{m['id']}")])

    if pages > 1:
        nav_row = []
        if page > 0:
            nav_row.append(ab("◀️ قبلی", f"adm:ai:sw:{which}:p{page - 1}"))
        if page + 1 < pages:
            nav_row.append(ab("بعدی ▶️", f"adm:ai:sw:{which}:p{page + 1}"))
        if nav_row:
            rows.append(nav_row)

    if which == "e":
        conns = await ctx.db.fetchall("SELECT id, title, provider FROM ai_conns WHERE status='ok' ORDER BY id")
        for c in conns:
            pdef = PROVIDERS.get(c["provider"])
            if pdef and pdef.kind == "openai":
                rows.append([ab(f"✍️ تایپ نام مدل · {c['title'] or pdef.button}"[:56], f"adm:ai:em:{c['id']}")])
    if which != "m":
        rows.append([ab("🚫 هیچ‌کدام", f"adm:ai:pk:{which}:0")])
    rows.append([ab("🔙 بازگشت", "adm:ai:sw")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ai:sw:(m|b|s|e|k)(:p\d+)?$"))
async def cb_role_models(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    which = parts[3]
    page = int(parts[4][1:]) if len(parts) > 4 else 0
    await role_models_screen(cb, ctx, which, page)


@router.callback_query(F.data.regexp(r"^adm:ai:em:\d+$"))
async def cb_embed_type(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "ai_embed_model", "🧬 نام مدل embedding را بفرستید، مثلاً <code>text-embedding-3-small</code>:",
              "adm:ai:sw:e", conn_id=int(cb.data.split(":")[3]))


@on_input("ai_embed_model")
async def in_embed_model(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    name = (msg.text or "").strip()
    conn = await ctx.db.fetchone("SELECT id FROM ai_conns WHERE id=?", (int(d["conn_id"]),))
    if not conn or not MODEL_ID_RE.fullmatch(name):
        await flash(msg, "⚠️ نام مدل معتبر نیست.")
        return await role_models_screen(msg, ctx, "e")
    await ctx.db.execute("INSERT OR IGNORE INTO ai_models(conn_id, model, label) VALUES(?,?,?)", (conn["id"], name, name))
    row = await ctx.db.fetchone("SELECT id FROM ai_models WHERE conn_id=? AND model=?", (conn["id"], name))
    await _set_embed(ctx, row["id"], msg.from_user.id)
    await switch_screen(msg, ctx)


async def _set_embed(ctx: AppContext, mid: int | None, uid: int) -> None:
    if ctx.settings.get("ai_embed") != mid:
        await history.set_bot(ctx, "ai_embed", mid)
        await ctx.ai_db.execute("DELETE FROM ai_vectors")      # vectors of another model are not comparable
        for src in docs.sources(ctx):
            docs.start_sync(ctx, src)
    await ctx.audit(uid, "ai_model", f"ai_embed={mid}")


@router.callback_query(F.data.regexp(r"^adm:ai:pk:(m|b|s|e|k):\d+$"))
async def cb_pick_model(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    _, _, _, which, mid_s = cb.data.split(":")
    mid = int(mid_s)
    key = ROLES[which][0]
    if mid == 0 and which != "m":
        if which == "e":
            await _set_embed(ctx, None, cb.from_user.id)
        else:
            await history.set_bot(ctx, key, None)
            await ctx.audit(cb.from_user.id, "ai_model", f"{key}=None")
        return await switch_screen(cb, ctx)

    row = await ctx.db.fetchone(
        "SELECT m.*, c.provider FROM ai_models m JOIN ai_conns c ON c.id=m.conn_id WHERE m.id=?",
        (mid,),
    )
    if not row:
        return await cb.answer("مدل پیدا نشد.", show_alert=True)
    if which == "e":
        await _set_embed(ctx, mid, cb.from_user.id)
        await cb.answer("✅ بردارها در پس‌زمینه ساخته می‌شوند.", show_alert=True)
        return await switch_screen(cb, ctx)
    await history.set_bot(ctx, key, mid)
    await ctx.audit(cb.from_user.id, "ai_model", f"{key}={mid} ({row['model']})")
    if which == "m" and row["provider"] == "claude_gw":
        await cb.answer(
            "💡 پیشنهاد: بهتر است مدل اصلی از یک سرویس رسمی باشد و سرویس واسطه را به‌عنوان 🛟 پشتیبان بگذارید.",
            show_alert=True,
        )
    await home_screen(cb, ctx, role)


# ---- 3. connections (adm:ai:cn — owner only) -------------------------------------------------------------------------
async def conns_screen(event, ctx: AppContext) -> None:
    await _refresh_rekey(ctx)
    conns = await ctx.db.fetchall(
        "SELECT c.*, (SELECT COUNT(*) FROM ai_models m WHERE m.conn_id=c.id) AS n FROM ai_conns c ORDER BY c.id",
    )
    lines = ["🔌 <b>اتصال‌های هوش مصنوعی</b>", ""]
    if not conns:
        lines.append("<i>هنوز اتصالی ثبت نشده. با دکمه‌ی زیر یک سرویس اضافه کنید.</i>")
    else:
        for c in conns:
            dot = STATUS_DOT.get(c["status"], "⚪️")
            title = c["title"] or (PROVIDERS[c["provider"]].button if c["provider"] in PROVIDERS else c["provider"])
            lines.append(f"{dot} <b>{esc(title)}</b> · <code>{esc(c['key_hint'] or '—')}</code> · {c['n']} مدل")
    rows = [
        [ab(f"{STATUS_DOT.get(c['status'], '⚪️')} {c['title'] or c['provider']} ({c['n']})", f"adm:ai:cn:{c['id']}")]
        for c in conns
    ]
    rows.append([ab("➕ اتصال جدید", "adm:ai:cn:new")])
    rows.append([ab("🔙 بازگشت", "adm:ai")])
    await show(event, "\n".join(lines), kb(*rows))


@keys_router.callback_query(F.data == "adm:ai:cn")
async def cb_conns(cb: CallbackQuery, ctx: AppContext) -> None:
    await conns_screen(cb, ctx)


@keys_router.callback_query(F.data == "adm:ai:cn:new")
async def cb_conn_new(cb: CallbackQuery, ctx: AppContext) -> None:
    btns = [ab(p.button, f"adm:ai:cn:new:{p.key}") for p in PROVIDERS.values()]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.append([ab("🔙 بازگشت", "adm:ai:cn")])
    await show(cb, "➕ <b>اتصال جدید</b>\nسرویس مورد نظر را انتخاب کنید:", kb(*rows))


@keys_router.callback_query(F.data.regexp(r"^adm:ai:cn:new:[a-z_]+$"))
async def cb_conn_new_provider(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    pkey = cb.data.split(":")[4]
    pdef = PROVIDERS.get(pkey)
    if not pdef:
        return await cb.answer()
    if pdef.ask_url:
        ex = "<code>http://127.0.0.1:11434/v1</code>" if pkey == "ollama" else "<code>https://api.example.com</code>"
        prompt = (
            f"<b>{pdef.button}</b>\n\n{pdef.guide}\n\n"
            f"🌐 آدرس سرور (Base URL) را بفرستید، مثلاً {ex}:"
        )
        return await ask(cb, state, "ai_url", prompt, "adm:ai:cn:new", provider=pkey)
    prompt = (
        f"<b>{pdef.button}</b>\n\n{pdef.guide}\n\n"
        "🔑 کلید API را بفرستید.\n<i>پیام شما بلافاصله پاک می‌شود و کلید رمزنگاری‌شده ذخیره می‌گردد.</i>"
    )
    await ask(cb, state, "ai_key", prompt, "adm:ai:cn:new", provider=pkey, base_url="")


async def _create_and_check_conn(event, ctx: AppContext, uid: int, provider: str, base_url: str, api_key: str) -> None:
    pdef = PROVIDERS[provider]
    now = int(time.time())
    key_enc = crypto.encrypt(ctx.config, api_key) if api_key else ""
    hint = crypto.key_hint(api_key)
    conn_id = await ctx.db.execute(
        "INSERT INTO ai_conns(provider, title, base_url, key_enc, key_hint, opts, status, last_error, checked_at, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (provider, pdef.button, base_url, key_enc, hint, "{}", "", "", 0, now),
    )
    row = await ctx.db.fetchone("SELECT * FROM ai_conns WHERE id=?", (conn_id,))
    try:
        count, models = await providers.check(row, api_key=api_key, db=ctx.db)
        await _store_models(ctx, conn_id, models)
        await ctx.db.execute(
            "UPDATE ai_conns SET status='ok', last_error='', checked_at=? WHERE id=?",
            (int(time.time()), conn_id),
        )
        await ctx.audit(uid, "ai_conn_add", f"{provider} id={conn_id} models={count}")
        url_line = f"\n🌐 آدرس: <code>{esc(base_url)}</code>" if base_url else ""
        msg_text = f"✅ <b>وصل شد · {count} مدل</b>{url_line}"
        await show(
            event,
            msg_text,
            kb([ab("🔌 جزئیات اتصال", f"adm:ai:cn:{conn_id}")], [ab("🔁 انتخاب مدل", "adm:ai:sw")], [ab("🔙 اتصال‌ها", "adm:ai:cn")]),
        )
    except ProviderError as e:
        err_fa = e.fa()
        await ctx.db.execute(
            "UPDATE ai_conns SET status='error', last_error=?, checked_at=? WHERE id=?",
            (err_fa, int(time.time()), conn_id),
        )
        await ctx.audit(uid, "ai_conn_add", f"{provider} id={conn_id} error={e.kind}")
        url_line = f"\n🌐 آدرس: <code>{esc(base_url)}</code>" if base_url else ""
        await show(
            event,
            f"❌ <b>اتصال ناموفق:</b> {esc(err_fa)}{url_line}",
            kb([ab("🔌 جزئیات اتصال", f"adm:ai:cn:{conn_id}")], [ab("🔙 اتصال‌ها", "adm:ai:cn")]),
        )


@on_input("ai_url", perm="ai_keys")
async def in_ai_url(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    pkey = d["provider"]
    pdef = PROVIDERS[pkey]
    norm_url = normalize_base_url(msg.text or "", kind=pdef.kind)
    if not norm_url:
        await flash(msg, "⚠️ آدرس نامعتبر است. باید با <code>https://</code> شروع شود (یا <code>http://127.0.0.1</code>).")
        return await conns_screen(msg, ctx)
    if pdef.key_mode == "none":
        return await _create_and_check_conn(msg, ctx, msg.from_user.id, pkey, norm_url, "")
    if pdef.key_mode == "optional":
        _PENDING_CUSTOM[msg.from_user.id] = (pkey, norm_url)
        await state.set_state(Input.wait)
        await state.set_data({"action": "ai_key", "back": "adm:ai:cn", "provider": pkey, "base_url": norm_url})
        await show(
            msg,
            f"<b>{pdef.button}</b>\n🌐 آدرس: <code>{esc(norm_url)}</code>\n\n"
            "🔑 کلید API را بفرستید یا اگر نیازی نیست «⏭ بدون کلید» را بزنید.\n<i>پیام شما بلافاصله پاک می‌شود.</i>",
            kb([ab("⏭ بدون کلید", "adm:ai:cn:nokey")], [ab("✖️ انصراف", "adm:ai:cn")]),
        )
        return
    prompt = (
        f"<b>{pdef.button}</b>\n🌐 آدرس: <code>{esc(norm_url)}</code>\n\n"
        "🔑 کلید API را بفرستید.\n<i>پیام شما بلافاصله پاک می‌شود.</i>"
    )
    await ask(msg, state, "ai_key", prompt, "adm:ai:cn", provider=pkey, base_url=norm_url)


@keys_router.callback_query(F.data == "adm:ai:cn:nokey")
async def cb_conn_nokey(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    # (a pressed button clears the typed-value state first, see guards.ClearState: the address is kept apart from it)
    pending = _PENDING_CUSTOM.pop(cb.from_user.id, None)
    if not pending:
        return await conns_screen(cb, ctx)
    await _create_and_check_conn(cb, ctx, cb.from_user.id, pending[0], pending[1], "")


_PENDING_CUSTOM: dict[int, tuple[str, str]] = {}


@on_input("ai_key", perm="ai_keys")
async def in_ai_key(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    key = (msg.text or "").strip()
    # ALWAYS delete key messages regardless of cleanup_inputs
    await ctx.cleaner.delete_now(msg.bot, msg.chat.id, [msg.message_id])
    _PENDING_CUSTOM.pop(msg.from_user.id, None)
    if not key:
        await flash(msg, "⚠️ کلیدی دریافت نشد.")
        return await conns_screen(msg, ctx)
    await _create_and_check_conn(msg, ctx, msg.from_user.id, d["provider"], d.get("base_url", ""), key)


async def conn_detail_screen(event, ctx: AppContext, conn_id: int) -> None:
    await _refresh_rekey(ctx)
    c = await ctx.db.fetchone("SELECT * FROM ai_conns WHERE id=?", (conn_id,))
    if not c:
        return await conns_screen(event, ctx)
    pdef = PROVIDERS.get(c["provider"])
    models = await ctx.db.fetchall("SELECT * FROM ai_models WHERE conn_id=? ORDER BY recommended DESC, label ASC", (conn_id,))
    dot = STATUS_DOT.get(c["status"], "⚪️")
    lines = [
        f"🔌 <b>{esc(c['title'] or c['provider'])}</b> {dot}",
    ]
    if c["provider"] == "claude_gw":
        lines.append("⚠️ <b>سرویس واسطه (غیررسمی)</b>")
    url_shown = c["base_url"] or (pdef.default_url if pdef and pdef.default_url else "پیش‌فرض رسمی")
    lines += [
        f"🌐 آدرس: <code>{esc(url_shown)}</code>",
        f"🔑 کلید: <code>{esc(c['key_hint'] or '—')}</code>",
        f"📦 مدل‌ها: <b>{len(models)}</b>",
    ]
    if c["checked_at"]:
        lines.append(f"🔎 آخرین تست: {since(c['checked_at'])}")
    if c["last_error"]:
        lines.append(f"\n⚠️ {esc(c['last_error'])}")
    unpriced = [m for m in models if m["price_in"] is None or m["price_out"] is None]
    if c["provider"] == "claude_gw" and unpriced:
        lines.append("\n💲 قیمت این سرویس را وارد کنید تا سقف هزینه درست کار کند.")

    rows = []
    r1 = [ab("🔄 تست دوباره", f"adm:ai:cn:{conn_id}:test")]
    if not pdef or pdef.key_mode != "none":
        r1.append(ab("🔑 کلید جدید", f"adm:ai:cn:{conn_id}:rekey"))
    rows.append(r1)

    r2 = []
    if c["provider"] in ("anthropic", "claude_gw", "ollama", "custom"):
        r2.append(ab("🌐 آدرس سرور", f"adm:ai:cn:{conn_id}:url"))
    if pdef and pdef.kind == "anthropic":
        r2.append(ab("♻️ تشخیص دوباره", f"adm:ai:cn:{conn_id}:redetect"))
    if r2:
        rows.append(r2)

    r3 = [ab("✍️ افزودن مدل با نام", f"adm:ai:cn:{conn_id}:addm")]
    if unpriced:
        r3.append(ab("💲 تنظیم قیمت", f"adm:ai:pr:{unpriced[0]['id']}"))
    rows.append(r3)
    rows.append([ab("🗑 حذف", f"adm:ai:cn:{conn_id}:del"), ab("🔙 بازگشت", "adm:ai:cn")])
    await show(event, "\n".join(lines), kb(*rows))


@keys_router.callback_query(F.data.regexp(r"^adm:ai:cn:\d+$"))
async def cb_conn_detail(cb: CallbackQuery, ctx: AppContext) -> None:
    await conn_detail_screen(cb, ctx, int(cb.data.split(":")[3]))


@keys_router.callback_query(F.data.regexp(r"^adm:ai:cn:\d+:(test|rekey|url|redetect|addm|del|delok)$"))
async def cb_conn_action(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    conn_id, action = int(parts[3]), parts[4]
    c = await ctx.db.fetchone("SELECT * FROM ai_conns WHERE id=?", (conn_id,))
    if not c:
        return await conns_screen(cb, ctx)

    if action in ("test", "redetect"):
        if action == "redetect":
            await ctx.db.execute("UPDATE ai_conns SET opts='{}' WHERE id=?", (conn_id,))
            c = await ctx.db.fetchone("SELECT * FROM ai_conns WHERE id=?", (conn_id,))
        api_key = ""
        if c["key_enc"]:
            api_key = crypto.decrypt(ctx.config, c["key_enc"])
            if api_key is None:
                await ctx.db.execute("UPDATE ai_conns SET status='rekey' WHERE id=?", (conn_id,))
                await cb.answer("🔑 کلید خوانده نمی‌شود؛ باید دوباره وارد شود.", show_alert=True)
                return await conn_detail_screen(cb, ctx, conn_id)
        try:
            cnt, models = await providers.check(c, api_key=api_key, db=ctx.db)
            await _store_models(ctx, conn_id, models)
            await ctx.db.execute(
                "UPDATE ai_conns SET status='ok', last_error='', checked_at=? WHERE id=?",
                (int(time.time()), conn_id),
            )
            await cb.answer(f"✅ وصل شد · {cnt} مدل", show_alert=True)
        except ProviderError as e:
            await ctx.db.execute(
                "UPDATE ai_conns SET status='error', last_error=?, checked_at=? WHERE id=?",
                (e.fa(), int(time.time()), conn_id),
            )
            await cb.answer(f"❌ {e.fa()}", show_alert=True)
        return await conn_detail_screen(cb, ctx, conn_id)

    if action == "rekey":
        return await ask(
            cb, state, "ai_rekey",
            "🔑 کلید جدید این اتصال را بفرستید.\n<i>پیام شما بلافاصله پاک می‌شود.</i>",
            f"adm:ai:cn:{conn_id}", conn_id=conn_id,
        )

    if action == "url":
        return await ask(
            cb, state, "ai_conn_url",
            "🌐 آدرس جدید سرور (Base URL) را بفرستید (برای پیش‌فرض رسمی کلمه‌ی <code>default</code> را بفرستید):",
            f"adm:ai:cn:{conn_id}", conn_id=conn_id,
        )

    if action == "addm":
        return await ask(
            cb, state, "ai_add_model",
            "✍️ شناسه‌ی دقیق مدل را بفرستید (حروف انگلیسی، عدد و <code>._:/-</code>؛ مثلاً <code>claude-sonnet-5-5</code>):",
            f"adm:ai:cn:{conn_id}", conn_id=conn_id,
        )

    if action == "del":
        mids = {r["id"] for r in await ctx.db.fetchall("SELECT id FROM ai_models WHERE conn_id=?", (conn_id,))}
        used = []
        if ctx.settings.get("ai_main") in mids:
            used.append("مدل اصلی")
        for w, (key, name, _) in ROLES.items():
            if w != "m" and ctx.settings.get(key) in mids:
                used.append(name)
        warn = f"\n⚠️ این اتصال در <b>{' و '.join(used)}</b> استفاده می‌شود و با حذف، آن نقش خالی می‌شود." if used else ""
        return await show(
            cb,
            f"🗑 اتصال «<b>{esc(c['title'] or c['provider'])}</b>» و همه‌ی مدل‌هایش حذف شود؟{warn}",
            kb([ab("✅ بله، حذف شود", f"adm:ai:cn:{conn_id}:delok"), ab("↩️ نه", f"adm:ai:cn:{conn_id}")]),
        )

    # delok
    mids = {r["id"] for r in await ctx.db.fetchall("SELECT id FROM ai_models WHERE conn_id=?", (conn_id,))}
    if ctx.settings.get("ai_main") in mids:
        await ctx.settings.set("ai_main", None)
        await ctx.settings.set("ai_on", False)
    for key in ("ai_backup", "ai_strong", "ai_brief_model"):
        if ctx.settings.get(key) in mids:
            await ctx.settings.set(key, None)
    if ctx.settings.get("ai_embed") in mids:
        await _set_embed(ctx, None, cb.from_user.id)
    await ctx.db.execute("DELETE FROM ai_conns WHERE id=?", (conn_id,))
    await ctx.audit(cb.from_user.id, "ai_conn_del", f"id={conn_id} {c['provider']}")
    await conns_screen(cb, ctx)


@on_input("ai_rekey", perm="ai_keys")
async def in_ai_rekey(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    conn_id = int(d["conn_id"])
    key = (msg.text or "").strip()
    await ctx.cleaner.delete_now(msg.bot, msg.chat.id, [msg.message_id])
    if not key:
        await flash(msg, "⚠️ کلیدی دریافت نشد.")
        return await conn_detail_screen(msg, ctx, conn_id)
    if not await ctx.db.scalar("SELECT 1 FROM ai_conns WHERE id=?", (conn_id,)):      # deleted while it was asked for
        await flash(msg, "⚠️ این اتصال دیگر وجود ندارد.")
        return await conns_screen(msg, ctx)
    enc = crypto.encrypt(ctx.config, key)
    await ctx.db.execute(
        "UPDATE ai_conns SET key_enc=?, key_hint=?, opts='{}' WHERE id=?",
        (enc, crypto.key_hint(key), conn_id),
    )
    c = await ctx.db.fetchone("SELECT * FROM ai_conns WHERE id=?", (conn_id,))
    try:
        cnt, models = await providers.check(c, api_key=key, db=ctx.db)
        await _store_models(ctx, conn_id, models)
        await ctx.db.execute("UPDATE ai_conns SET status='ok', last_error='', checked_at=? WHERE id=?", (int(time.time()), conn_id))
        await flash(msg, f"✅ کلید جدید ثبت شد · {cnt} مدل", seconds=8)
    except ProviderError as e:
        await ctx.db.execute("UPDATE ai_conns SET status='error', last_error=?, checked_at=? WHERE id=?", (e.fa(), int(time.time()), conn_id))
        await flash(msg, f"❌ کلید ذخیره شد ولی تست ناموفق بود: {e.fa()}", seconds=20)
    await ctx.audit(msg.from_user.id, "ai_conn_rekey", f"id={conn_id}")
    await conn_detail_screen(msg, ctx, conn_id)


@on_input("ai_conn_url", perm="ai_keys")
async def in_ai_conn_url(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    conn_id = int(d["conn_id"])
    c = await ctx.db.fetchone("SELECT * FROM ai_conns WHERE id=?", (conn_id,))
    if not c:
        return await conns_screen(msg, ctx)
    pdef = PROVIDERS.get(c["provider"])
    raw = (msg.text or "").strip()
    if raw.lower() == "default" and c["provider"] == "anthropic":
        new_url = ""
    else:
        new_url = normalize_base_url(raw, kind=pdef.kind if pdef else "openai")
        if not new_url:
            await flash(msg, "⚠️ آدرس نامعتبر است.")
            return await conn_detail_screen(msg, ctx, conn_id)
    await ctx.db.execute("UPDATE ai_conns SET base_url=?, opts='{}' WHERE id=?", (new_url, conn_id))
    await ctx.audit(msg.from_user.id, "ai_conn_url", f"id={conn_id} url={new_url or 'default'}")
    await flash(msg, f"✅ آدرس به‌روز شد: <code>{esc(new_url or 'پیش‌فرض رسمی')}</code>", seconds=8)
    await conn_detail_screen(msg, ctx, conn_id)


@on_input("ai_add_model", perm="ai_keys")
async def in_ai_add_model(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    conn_id = int(d["conn_id"])
    mid = (msg.text or "").strip()
    if not MODEL_ID_RE.fullmatch(mid):
        await flash(msg, "⚠️ شناسه‌ی مدل نامعتبر است (۱ تا ۱۰۰ کاراکتر، فقط حروف انگلیسی، عدد و <code>._:/-</code>).")
        return await conn_detail_screen(msg, ctx, conn_id)
    await ctx.db.execute(
        "INSERT OR IGNORE INTO ai_models(conn_id, model, label, recommended) VALUES(?,?,?,0)",
        (conn_id, mid, mid),
    )
    await ctx.audit(msg.from_user.id, "ai_model_add", f"conn={conn_id} model={mid}")
    await flash(msg, f"✅ مدل <code>{esc(mid)}</code> اضافه شد.", seconds=8)
    await conn_detail_screen(msg, ctx, conn_id)


# ---- 4. docs (adm:ai:kb — global · adm:ai:kbg:<chat_id> — one group's own docs) ---------------------------------------
_KB_RE = r"^adm:ai:kb(?:g:(-?\d+))?"


def _kb_src(data: str) -> str:
    m = re.match(_KB_RE, data)
    return docs.group_source(int(m.group(1))) if m and m.group(1) else ""


def _kb_cb(src: str, act: str = "") -> str:
    base = f"adm:ai:kbg:{src[1:]}" if src else "adm:ai:kb"
    return f"{base}:{act}" if act else base


async def _save_cfg(ctx: AppContext, src: str, cfg: dict, uid: int, what: str) -> None:
    """Store a source's docs settings (the global ones are recorded so they can be undone) and re-check on next sync."""
    if src:
        await docs.set_cfg(ctx, src, cfg)
    else:
        await history.set_bot(ctx, "ai_docs", cfg)
    await docs.mark_stale(ctx, src)
    await ctx.audit(uid, "ai_docs", f"{src or 'global'} {what}")


async def docs_screen(event, ctx: AppContext, src: str = "") -> None:
    cfg = docs.get_cfg(ctx, src)
    st = docs.get_state(ctx, src)
    repo = (cfg.get("repo") or "").strip()
    site = (cfg.get("site") or "").strip()
    branch = cfg.get("branch") or "خودکار (dev، اگر باشد)"
    path = cfg.get("path") or "(کل ریپو)"
    url_tpl = cfg.get("url") or "لینک مستقیم گیت‌هاب"
    inc_code = bool(cfg.get("include_code", True))
    gh_extra = bool(cfg.get("gh_extra", True))
    excl = [x for x in (cfg.get("exclude") or []) if x]
    unit = "صفحه" if (site and not repo) else "فایل"

    head = "📚 <b>داکیومنت و کدهای پروژه</b>"
    if src:
        g = await ctx.db.fetchone("SELECT title FROM groups WHERE chat_id=?", (int(src[1:]),))
        head = f"📚 <b>داکیومنت اختصاصی گروه</b> «{esc((g and g['title']) or src[1:])}»"
    lines = [head, ""]
    if src:
        lines += ["<i>اگر برای این گروه منبعی تنظیم و ایندکس شود، سؤال‌های همین گروه از آن جواب داده می‌شوند؛ "
                  "وگرنه از داکیومنت سراسری. یادداشت‌های سراسری 📝 همیشه در دسترس‌اند.</i>", ""]
    if site and not repo:
        lines += [
            "🌐 منبع: <b>سایت راهنما (بدون ریپو)</b>",
            f"🔗 آدرس سایت: <code>{esc(site)}</code>",
        ]
    elif repo:
        lines += [
            "📦 منبع: <b>ریپوی گیت‌هاب (کلون محلی سریع)</b>",
            f"📦 ریپو: <code>{esc(repo)}</code>",
            f"🌿 برنچ: <code>{esc(branch)}</code> · 💻 کدهای پروژه: {'🟢 روشن' if inc_code else '⚪️ خاموش'}",
            f"📁 پوشه‌ی داکیومنت: <code>{esc(path)}</code>",
            f"🔗 الگوی آدرس سایت: <code>{esc(url_tpl)}</code>",
            f"🏷 نسخه‌ها و issueهای بسته: {'🟢 روشن' if gh_extra else '⚪️ خاموش'}",
            f"🚷 مسیرهای حذف‌شده: <code>{esc(', '.join(excl)) if excl else '—'}</code>",
        ]
    else:
        lines += [
            "منبع هنوز تنظیم نشده؛ یکی از دو روش زیر را انتخاب کنید:",
            "• <b>📦 ریپو (گیت‌هاب)</b>: کلون محلی سریع از کدها و داکیومنت ریپو (با نقشه‌ی پروژه و آپدیت زیر ۱ ثانیه).",
            "• <b>🌐 سایت راهنما</b>: خواندن مستقیم صفحات یک سایت داکیومنت (بدون نیاز به ریپو).",
        ]

    lines += [
        "",
        f"📊 وضعیت: <b>{st.get('files', 0)}</b> {unit} · <b>{st.get('sections', 0)}</b> بخش · ~<b>{st.get('tokens', 0):,}</b> توکن",
    ]
    if docs.is_running(ctx, src):
        lines.append("⏳ <b>در حال ایندکس در پس‌زمینه…</b>")
    manual = await user_guide.load(ctx, src)
    if not user_guide.enabled(ctx):
        lines.append("📘 جواب از روی راهنما: ⚪️ خاموش (کد و داکیومنت با هم جستجو می‌شوند)")
    elif manual is not None:
        lines.append(f"📘 جواب از روی راهنما: 🟢 <b>{len(manual.pages)}</b> صفحه — کاربر گروه از روی همین صفحه‌ها و با "
                     "یک بار تماس با مدل جواب می‌گیرد (کد فقط برای مدل قوی).")
    else:
        lines.append("📘 جواب از روی راهنما: داکیومنت کاربری کافی نیست؛ فعلاً از روی کد و داکیومنت.")
    bst = await brief.status(ctx, src)
    if not brief.enabled(ctx):
        lines.append("🗺 شناسنامه‌ی پروژه: ⚪️ خاموش")
    elif bst["ts"]:
        lines.append(f"🗺 شناسنامه‌ی پروژه: ~{bst['tokens']:,} توکن · {bst['summaries']}/{bst['files']} فایل خلاصه شده")
    elif bst["files"]:
        lines.append("🗺 شناسنامه‌ی پروژه: هنوز ساخته نشده")
    code_tokens = await brief.source_tokens(ctx, src)
    if code_tokens and code_tokens <= brief.FULL_CODE_TOKENS:
        lines.append("📖 حالت کل کد: پروژه کوچک است و برای مدل‌های Claude کل کد یکجا (با کش) فرستاده می‌شود.")
    if st.get("sha") and not str(st["sha"]).startswith("site:"):
        lines.append(f"🔖 کامیت: <code>{esc(st['sha'][:8])}</code>")
    if st.get("checked"):
        lines.append(f"🕒 آخرین بررسی: {since(st['checked'])}")
    if st.get("error"):
        lines.append(f"\n⚠️ {esc(st['error'])}")

    rows = [
        [ab("📦 ریپو (گیت‌هاب)", _kb_cb(src, "repo")), ab("🌐 سایت راهنما", _kb_cb(src, "site"))],
    ]
    if repo or not site:
        rows.append([ab("🌿 برنچ", _kb_cb(src, "br")), ab("📁 پوشه", _kb_cb(src, "path"))])
        rows.append([ab(f"💻 کدها: {'🟢' if inc_code else '⚪️'}", _kb_cb(src, "code")),
                     ab(f"🏷 نسخه‌ها/issueها: {'🟢' if gh_extra else '⚪️'}", _kb_cb(src, "ghx"))])
        rows.append([ab("🚷 مسیرهای حذف‌شده", _kb_cb(src, "exc")), ab("🔗 الگوی لینک سایت", _kb_cb(src, "url"))])
    rows.append([ab(f"📘 فقط از راهنما: {'🟢' if user_guide.enabled(ctx) else '⚪️'}", _kb_cb(src, "guide")),
                 ab("🗺 شناسنامه‌ی پروژه", _kb_cb(src, "bf"))])
    rows.append([ab("🔄 به‌روزرسانی الان", _kb_cb(src, "sync")), ab("🗑 حذف داکیومنت", _kb_cb(src, "del"))])
    rows.append([ab("🔙 بازگشت", "adm:ai:gr" if src else "adm:ai")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(_KB_RE + r"$"))
async def cb_docs(cb: CallbackQuery, ctx: AppContext) -> None:
    await docs_screen(cb, ctx, _kb_src(cb.data))


@router.callback_query(F.data.regexp(_KB_RE + r":(code|ghx)$"))
async def cb_docs_toggle(cb: CallbackQuery, ctx: AppContext) -> None:
    src = _kb_src(cb.data)
    key = "include_code" if cb.data.endswith(":code") else "gh_extra"
    cfg = docs.get_cfg(ctx, src)
    cfg[key] = not bool(cfg.get(key, True))
    await _save_cfg(ctx, src, cfg, cb.from_user.id, f"{key}={cfg[key]}")
    await docs_screen(cb, ctx, src)


@router.callback_query(F.data.regexp(_KB_RE + r":guide$"))
async def cb_docs_guide(cb: CallbackQuery, ctx: AppContext) -> None:
    val = not user_guide.enabled(ctx)
    await history.set_bot(ctx, "ai_guide", val)
    await ctx.audit(cb.from_user.id, "setting", f"ai_guide={val}")
    await docs_screen(cb, ctx, _kb_src(cb.data))


@router.callback_query(F.data.regexp(_KB_RE + r":(del|delok)$"))
async def cb_docs_delete(cb: CallbackQuery, ctx: AppContext) -> None:
    src = _kb_src(cb.data)
    if cb.data.endswith(":del"):
        return await show(
            cb,
            "🗑 <b>حذف تنظیمات و ایندکس داکیومنت</b>\n\n"
            "ریپو، سایت راهنما، برنچ، پوشه، الگوی آدرس سایت و همه‌ی بخش‌های ایندکس‌شده پاک می‌شوند و به پیش‌فرض برمی‌گردند "
            "(یادداشت‌های 📝 حفظ می‌شوند). ادامه؟",
            kb([ab("✅ بله، حذف شود", _kb_cb(src, "delok")), ab("↩️ نه", _kb_cb(src))]),
        )
    if docs.is_running(ctx, src):
        return await cb.answer("⏳ ایندکس در حال اجراست؛ کمی بعد دوباره امتحان کنید.", show_alert=True)
    await docs.clear_docs(ctx, src)
    await ctx.audit(cb.from_user.id, "ai_docs", f"{src or 'global'} cleared")
    await cb.answer("✅ داکیومنت پاک و به پیش‌فرض بازنشانی شد.", show_alert=True)
    await docs_screen(cb, ctx, src)


@router.callback_query(F.data.regexp(_KB_RE + r":repo$"))
async def cb_docs_repo(cb: CallbackQuery, ctx: AppContext) -> None:
    src = _kb_src(cb.data)
    gh_repos = await ctx.db.fetchall("SELECT id, full_name FROM gh_repos ORDER BY full_name")
    rows = [[ab(f"📦 {r['full_name']}", _kb_cb(src, f"rp:{r['id']}"))] for r in gh_repos]
    rows = paged(rows, _kb_cb(src, "repo"))
    rows.append([ab("✍️ تایپ owner/repo", _kb_cb(src, "rtype"))])
    rows.append([ab("🔙 بازگشت", _kb_cb(src))])
    await show(cb, "📦 <b>انتخاب ریپوی داکیومنت</b>\nیکی از ریپوهای ثبت‌شده در گیت‌هاب را بزنید یا نامش را تایپ کنید:", kb(*rows))


async def _set_repo(ctx: AppContext, src: str, repo: str, uid: int) -> None:
    cfg = docs.get_cfg(ctx, src)
    cfg["repo"], cfg["site"] = repo, ""
    await _save_cfg(ctx, src, cfg, uid, f"repo={repo}")


@router.callback_query(F.data.regexp(_KB_RE + r":rp:\d+$"))
async def cb_docs_pick_repo(cb: CallbackQuery, ctx: AppContext) -> None:
    src = _kb_src(cb.data)
    rid = int(cb.data.rsplit(":", 1)[1])
    r = await ctx.db.fetchone("SELECT full_name FROM gh_repos WHERE id=?", (rid,))
    if not r:
        return await cb.answer("ریپو پیدا نشد.", show_alert=True)
    await _set_repo(ctx, src, r["full_name"], cb.from_user.id)
    await docs_screen(cb, ctx, src)


async def brief_screen(event, ctx: AppContext, src: str = "") -> None:
    st = await brief.status(ctx, src)
    on = brief.enabled(ctx)
    extra = brief.extra_of(ctx, src)
    lines = [
        "🗺 <b>شناسنامه‌ی پروژه</b>",
        "<i>ربات یک بار کل کد را می‌خواند، برای هر فایل یک خلاصه‌ی فارسی می‌نویسد (قابل جستجو) و از روی آن‌ها یک "
        "شناسنامه‌ی کامل می‌سازد (معرفی، قابلیت‌ها، مسیر منوها، دستورها و تنظیمات). شناسنامه در هر سؤال جلوی مدل "
        "است، پس دیگر لازم نیست برای هر جواب کل کد را بگردد. با هر به‌روزرسانی فقط فایل‌های تغییرکرده دوباره خلاصه "
        "می‌شوند.</i>",
        "",
        f"وضعیت: {'🟢 روشن' if on else '⚪️ خاموش'}",
        f"🧾 خلاصه‌ی فایل‌ها: <b>{st['summaries']}</b> از <b>{st['files']}</b>",
        (f"📄 شناسنامه: ~<b>{st['tokens']:,}</b> توکن · ساخته‌شده {since(st['ts'])}" if st["ts"]
         else "📄 شناسنامه: هنوز ساخته نشده"),
        f"🧠 مدل سازنده: <b>{esc(await _model_display(ctx, ctx.settings.get('ai_brief_model')))}</b>"
        + ("" if ctx.settings.get("ai_brief_model") else " <i>(پیش‌فرض: مدل قوی، بعد اصلی)</i>"),
        f"✍️ توضیح تکمیلی مدیر: {'ثبت شده' if extra else '—'}",
    ]
    if brief.is_running(ctx, src):
        lines.append("⏳ <b>در حال ساخت در پس‌زمینه…</b>")
    text = await brief.get(ctx, src)
    if text:
        lines += ["", "<b>پیش‌نمایش:</b>", f"<blockquote expandable>{esc(cut_text(text, 900))}</blockquote>"]
    rows = [
        [ab("🔄 ساخت دوباره", _kb_cb(src, "bfr")), ab("♻️ از اول (همه‌ی فایل‌ها)", _kb_cb(src, "bff"))],
        [ab("✍️ توضیح تکمیلی", _kb_cb(src, "bfx")), ab("📥 متن کامل", _kb_cb(src, "bfd"))],
        [ab(f"{'⏸ خاموش' if on else '▶️ روشن'}", _kb_cb(src, "bft")), ab("🗺 مدل سازنده", "adm:ai:sw:k")],
        [ab("🔙 بازگشت", _kb_cb(src))],
    ]
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(_KB_RE + r":(bf|bfr|bff|bft|bfx|bfd)$"))
async def cb_brief(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    src = _kb_src(cb.data)
    act = cb.data.rsplit(":", 1)[1]
    if act == "bft":
        val = not brief.enabled(ctx)
        await history.set_bot(ctx, "ai_brief_on", val)
        await ctx.audit(cb.from_user.id, "setting", f"ai_brief_on={val}")
        await docs.clear_cache(ctx)
    elif act == "bfx":
        cur = brief.extra_of(ctx, src)
        return await ask(cb, state, "ai_brief_extra",
                         "✍️ توضیح تکمیلی شناسنامه را بفرستید (حداکثر ۴۰۰۰ کاراکتر؛ یا <code>-</code> برای حذف).\n"
                         "<i>هر چیزی که مدل باید درباره‌ی کل پروژه بداند و در کد پیدا نمی‌شود (مثلاً هدف پروژه، "
                         "قوانین پشتیبانی، اصطلاحات). این متن بر شناسنامه‌ی خودکار مقدم است.</i>",
                         _kb_cb(src, "bf"), current=esc(cur) or None, src=src)
    elif act == "bfd":
        text = await brief.get(ctx, src)
        sums = await brief.summaries(ctx, src)
        if not text and not sums:
            return await cb.answer("هنوز شناسنامه‌ای ساخته نشده.", show_alert=True)
        body = text + ("\n\n---\n\n# خلاصه‌ی فایل‌ها\n\n" if sums else "") + "\n\n".join(
            f"### {p}\n{v[1]}" for p, v in sorted(sums.items()))
        await cb.bot.send_document(cb.from_user.id, BufferedInputFile(body.encode(), "project-brief.md"),
                                   caption="🗺 شناسنامه‌ی پروژه")
        return await cb.answer()
    elif act in ("bfr", "bff"):
        if not brief.enabled(ctx):
            return await cb.answer("⚠️ ابتدا شناسنامه را روشن کنید.", show_alert=True)
        if not (await brief.status(ctx, src))["files"]:
            return await cb.answer("⚠️ ابتدا داکیومنت را ایندکس کنید.", show_alert=True)
        bot, chat_id = cb.bot, cb.from_user.id

        async def done(warn: str) -> None:
            await send(bot, chat_id, esc(warn) if warn else "✅ شناسنامه‌ی پروژه ساخته شد.", kind="notice", ttl=60)

        if docs.is_running(ctx, src) or not brief.start_rebuild(ctx, src, full=act == "bff", on_done=done):
            return await cb.answer("⏳ ایندکس یا ساخت شناسنامه از قبل در حال اجراست.", show_alert=True)
        await ctx.audit(cb.from_user.id, "ai_brief", f"{src or 'global'} {act}")
        await cb.answer("⏳ ساخت شناسنامه در پس‌زمینه شروع شد؛ وقتی تمام شود خبر می‌دهم.", show_alert=True)
    await brief_screen(cb, ctx, src)


@on_input("ai_brief_extra")
async def in_brief_extra(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    src = d.get("src", "")
    raw = (msg.text or "").strip()
    await brief.set_extra(ctx, src, "" if raw == "-" else raw)
    await docs.clear_cache(ctx)
    await ctx.audit(msg.from_user.id, "ai_brief", f"{src or 'global'} extra")
    await brief_screen(msg, ctx, src)


_KB_PROMPTS = {
    "rtype": ("ai_kb_repo", "📦 نام ریپو را بفرستید، مثلاً <code>owner/repo</code>:"),
    "site": ("ai_kb_site", "🌐 آدرس سایت راهنما را بفرستید، مثلاً <code>https://docs.example.com</code> یا "
                           "<code>https://example.com/docs</code> (یا <code>-</code> برای حذف)\n"
                           "<i>ربات صفحات سایت را از sitemap.xml یا لینک‌های داخلی همان مسیر می‌خواند و بخش‌بندی می‌کند.</i>"),
    "br": ("ai_kb_branch", "🌿 نام برنچ را بفرستید (یا <code>-</code> برای خودکار: <code>dev</code>، اگر ریپو داشته باشد):"),
    "path": ("ai_kb_path", "📁 مسیر پوشه‌ی داکیومنت را بفرستید، مثلاً <code>docs</code> (یا <code>-</code> برای کل ریپو):"),
    "url": ("ai_kb_url", "🔗 الگوی آدرس سایت داکیومنت را بفرستید، مثلاً <code>https://docs.example.com/{path}#{anchor}</code>\n"
                         "(یا <code>-</code> برای لینک مستقیم گیت‌هاب):"),
    "exc": ("ai_kb_exclude", "🚷 مسیرهایی که نباید ایندکس شوند را بفرستید، هر کدام در یک خط یا با کاما؛ الگوی "
                             "<code>*</code> مجاز است، مثلاً <code>examples/*</code> یا <code>*.lock</code> "
                             "(یا <code>-</code> برای هیچ‌کدام).\n<i>پوشه‌های تست، CHANGELOG، LICENSE و فایل‌های محرمانه "
                             "(<code>.env</code>، کلیدها) همیشه کنار گذاشته می‌شوند.</i>"),
}


@router.callback_query(F.data.regexp(_KB_RE + r":(rtype|site|br|path|url|exc|sync)$"))
async def cb_docs_field(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    src = _kb_src(cb.data)
    act = cb.data.rsplit(":", 1)[1]
    if act != "sync":
        action, prompt = _KB_PROMPTS[act]
        cur = None
        if act == "exc":
            cur = esc("\n".join(docs.get_cfg(ctx, src).get("exclude") or [])) or None
        return await ask(cb, state, action, prompt, _kb_cb(src), current=cur, src=src)
    if not docs.is_configured(docs.get_cfg(ctx, src)):
        return await cb.answer("⚠️ ابتدا ریپو یا سایت راهنما را تنظیم کنید.", show_alert=True)
    bot, chat_id = cb.bot, cb.from_user.id

    async def done(st: dict) -> None:
        unit = "صفحه" if (docs.get_cfg(ctx, src).get("site") and not docs.get_cfg(ctx, src).get("repo")) else "فایل"
        text = (f"⚠️ ایندکس داکیومنت: {esc(st['error'])}" if st.get("error") else
                f"✅ ایندکس داکیومنت تمام شد: {st.get('files', 0)} {unit} · {st.get('sections', 0)} بخش.")
        await send(bot, chat_id, text, kind="notice", ttl=60)

    if not docs.start_sync(ctx, src, force=True, on_done=done):
        await cb.answer("⏳ ایندکس از قبل در حال اجراست.", show_alert=True)
    else:
        await cb.answer("⏳ ایندکس در پس‌زمینه شروع شد؛ وقتی تمام شود خبر می‌دهم.", show_alert=True)
    await docs_screen(cb, ctx, src)


@on_input("ai_kb_repo")
async def in_kb_repo(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    src = d.get("src", "")
    repo = parse_repo(msg.text or "")
    if not repo:
        await flash(msg, "⚠️ فرمت ریپو درست نیست (مثلاً <code>owner/repo</code>).")
    else:
        await _set_repo(ctx, src, repo, msg.from_user.id)
    await docs_screen(msg, ctx, src)


@on_input("ai_kb_site")
async def in_kb_site(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    src = d.get("src", "")
    raw = (msg.text or "").strip()
    cfg = docs.get_cfg(ctx, src)
    if raw == "-":
        cfg["site"] = ""
        await _save_cfg(ctx, src, cfg, msg.from_user.id, "site=")
        return await docs_screen(msg, ctx, src)
    site_url = docs.normalize_site_url(raw)
    if not site_url:
        await flash(msg, "⚠️ آدرس معتبر نیست؛ باید با <code>https://</code> و دامنه‌ی عمومی باشد (مثلاً <code>https://docs.example.com</code>).")
        return await docs_screen(msg, ctx, src)
    cfg["site"], cfg["repo"] = site_url, ""
    await _save_cfg(ctx, src, cfg, msg.from_user.id, f"site={site_url}")
    await docs_screen(msg, ctx, src)


@on_input("ai_kb_branch")
async def in_kb_branch(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    src = d.get("src", "")
    val = (msg.text or "").strip()
    val = "" if val == "-" else val
    if val and not re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", val):
        await flash(msg, "⚠️ نام برنچ معتبر نیست.")
        return await docs_screen(msg, ctx, src)
    cfg = docs.get_cfg(ctx, src)
    cfg["branch"] = val
    await _save_cfg(ctx, src, cfg, msg.from_user.id, f"branch={val or 'default'}")
    await docs_screen(msg, ctx, src)


@on_input("ai_kb_path")
async def in_kb_path(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    src = d.get("src", "")
    val = (msg.text or "").strip().strip("/")
    val = "" if val == "-" else val
    cfg = docs.get_cfg(ctx, src)
    cfg["path"] = val
    await _save_cfg(ctx, src, cfg, msg.from_user.id, f"path={val or '/'}")
    await docs_screen(msg, ctx, src)


@on_input("ai_kb_url")
async def in_kb_url(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    src = d.get("src", "")
    val = (msg.text or "").strip()
    val = "" if val == "-" else val
    if val and not docs.valid_url_template(val):
        await flash(msg, "⚠️ الگو باید با <code>https://</code> شروع شود.")
        return await docs_screen(msg, ctx, src)
    cfg = docs.get_cfg(ctx, src)
    cfg["url"] = val
    await _save_cfg(ctx, src, cfg, msg.from_user.id, f"url={val or 'github'}")
    await docs_screen(msg, ctx, src)


@on_input("ai_kb_exclude")
async def in_kb_exclude(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    src = d.get("src", "")
    raw = (msg.text or "").strip()
    pats = [] if raw == "-" else [p.strip().strip("/") for p in re.split(r"[\n,،]+", raw) if p.strip().strip("/")]
    pats = [p[:100] for p in pats if re.fullmatch(r"[\w.*?/\[\]-]+", p)][:30]
    cfg = docs.get_cfg(ctx, src)
    cfg["exclude"] = pats
    await _save_cfg(ctx, src, cfg, msg.from_user.id, f"exclude={len(pats)}")
    await docs_screen(msg, ctx, src)


# ---- 5. rules (adm:ai:rl) --------------------------------------------------------------------------------------------
async def rules_screen(event, ctx: AppContext) -> None:
    custom = (ctx.settings.get("ai_rules") or "").strip()
    shown = custom or DEFAULT_RULES
    tag = "" if custom else " (پیش‌فرض)"
    lines = [
        f"📜 <b>قوانین پاسخ‌دهی</b>{tag}",
        "",
        preview(esc(shown), 2000),
        "",
        "<i>قوانین ثابت ایمنی (پاسخ فقط از داکیومنت، نادیده گرفتن دستورهای داخل سؤال کاربر، و افشا نکردن دستورالعمل) همیشه برقرارند.</i>",
    ]
    rows = [
        [ab("✏️ ویرایش", "adm:ai:rl:ed"), ab("♻️ پیش‌فرض", "adm:ai:rl:rst")],
        [ab("🔙 بازگشت", "adm:ai")],
    ]
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:ai:rl")
async def cb_rules(cb: CallbackQuery, ctx: AppContext) -> None:
    await rules_screen(cb, ctx)


@router.callback_query(F.data == "adm:ai:rl:ed")
async def cb_rules_edit(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    cur = (ctx.settings.get("ai_rules") or "").strip() or DEFAULT_RULES
    await ask(cb, state, "ai_rules", "📜 متن قوانین جدید را بفرستید:", "adm:ai:rl", current=esc(cur))


@router.callback_query(F.data == "adm:ai:rl:rst")
async def cb_rules_reset(cb: CallbackQuery, ctx: AppContext) -> None:
    await history.set_bot(ctx, "ai_rules", "")
    await ctx.audit(cb.from_user.id, "setting", "ai_rules=default")
    await rules_screen(cb, ctx)


@on_input("ai_rules")
async def in_ai_rules(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    val = (msg.text or "").strip()[:3000]
    if not val:
        await flash(msg, "⚠️ متنی دریافت نشد.")
        return await rules_screen(msg, ctx)
    await history.set_bot(ctx, "ai_rules", val)
    await ctx.audit(msg.from_user.id, "setting", "ai_rules=updated")
    await rules_screen(msg, ctx)


# ---- 6. groups list (adm:ai:gr) --------------------------------------------------------------------------------------
async def ai_groups_screen(event, ctx: AppContext) -> None:
    gs = await ctx.db.fetchall("SELECT chat_id, title, active FROM groups ORDER BY active DESC, title")
    rows = []
    for g in gs:
        ai_on = await groups(ctx).get(g["chat_id"], "ai_on")
        dot = "🟢" if ai_on else "⚪️"
        own = docs.get_state(ctx, docs.group_source(g["chat_id"])).get("sections")
        rows.append([ab(f"{dot} {g['title'] or g['chat_id']}"[:40], f"adm:g:{g['chat_id']}:ai"),
                     ab(f"📚 {'✅' if own else 'داکیومنت'}", f"adm:ai:kbg:{g['chat_id']}")])
    rows = paged(rows, "adm:ai:gr")
    rows.append([ab("🔙 بازگشت", "adm:ai")])
    lines = ["👥 <b>هوش مصنوعی در گروه‌ها</b>", ""]
    lines.append("برای تنظیم هر گروه رویش بزنید. 🟢 روشن · ⚪️ خاموش\n"
                 "📚: داکیومنت اختصاصی همان گروه (مثلاً گروه یک پروژه‌ی دیگر)؛ ✅ یعنی ایندکس شده."
                 if gs else "<i>هنوز گروهی ثبت نشده.</i>")
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:ai:gr")
async def cb_ai_groups(cb: CallbackQuery, ctx: AppContext) -> None:
    await ai_groups_screen(cb, ctx)


# ---- 7. budget & prices (adm:ai:$) -----------------------------------------------------------------------------------
async def money_screen(event, ctx: AppContext, role: str | None) -> None:
    t = await budget.today_stats(ctx)
    m = await budget.month_stats(ctx)
    by_m = await budget.month_by_model(ctx)
    day_cap = float(ctx.settings.get("ai_day_usd") or 0)
    mon_cap = float(ctx.settings.get("ai_month_usd") or 0)
    unp_cap = int(ctx.settings.get("ai_unpriced_daily") or 0)
    unp_today = await budget.unpriced_today(ctx)

    lines = [
        "💰 <b>مصرف و سقف هزینه</b>",
        "",
        f"امروز: <b>{t['questions']}</b> سؤال · ${t['cost_usd']:.4f} از سقف <b>${day_cap:g}</b>",
        f"این ماه: <b>{m['questions']}</b> سؤال · ${m['cost_usd']:.4f} از سقف <b>${mon_cap:g}</b>",
        f"مدل‌های بدون قیمت امروز: <b>{unp_today}</b> از سقف <b>{unp_cap}</b> سؤال/روز",
        "",
        "<i>مدل‌هایی که قیمتشان معلوم نیست حساب نمی‌شوند و با سقف سؤال روزانه محدود می‌شوند.</i>",
    ]
    if by_m:
        lines += ["", "<b>مصرف این ماه به تفکیک مدل:</b>"]
        for r in by_m[:10]:
            name = r["label"] or r["model"] or "حذف‌شده"
            cost = r["cm"] / 1_000_000.0
            lines.append(f"• {esc(name)}: {r['q']} سؤال · {r['ti'] + r['to_']:,} توکن · ${cost:.4f}")

    rows = []
    if can(role, "ai_keys"):
        rows.append([ab("💵 سقف روزانه", "adm:ai:$:day"), ab("🗓 سقف ماهانه", "adm:ai:$:mon")])
        rows.append([ab("🔢 سقف مدل‌های بدون قیمت", "adm:ai:$:unp"), ab("♻️ سقف‌های پیش‌فرض", "adm:ai:$:rst")])
        # Quick price buttons for active main/backup models or unpriced models
        priced_ids = [x for x in (ctx.settings.get("ai_main"), ctx.settings.get("ai_backup")) if x]
        if priced_ids:
            placeholders = ",".join("?" for _ in priced_ids)
            mrows = await ctx.db.fetchall(f"SELECT id, label, model, price_in, price_out FROM ai_models WHERE id IN ({placeholders})", tuple(priced_ids))
            for mr in mrows:
                p_lbl = _fmt_price(mr["price_in"], mr["price_out"]) or " (بدون قیمت)"
                rows.append([ab(f"💲 قیمت: {mr['label'] or mr['model']}{p_lbl}"[:56], f"adm:ai:pr:{mr['id']}")])
    rows.append([ab("🔙 بازگشت", "adm:ai")])
    await show(event, join_fit(lines, 4000), kb(*rows))


@router.callback_query(F.data == "adm:ai:$")
async def cb_money(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    await money_screen(cb, ctx, role)


@keys_router.callback_query(F.data.regexp(r"^adm:ai:\$:(day|mon|unp|rst)$"))
async def cb_money_edit(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    kind = cb.data.split(":")[3]
    if kind == "rst":
        await ctx.settings.set("ai_day_usd", 1.0)
        await ctx.settings.set("ai_month_usd", 10.0)
        await ctx.settings.set("ai_unpriced_daily", 200)
        await ctx.audit(cb.from_user.id, "ai_cap", "reset_defaults")
        await cb.answer("✅ سقف‌های هزینه به پیش‌فرض برگشتند.", show_alert=True)
        return await money_screen(cb, ctx, "owner")
    if kind == "day":
        await ask(cb, state, "ai_cap_day", "💵 سقف هزینه‌ی روزانه را به دلار بفرستید (مثلاً <code>1.5</code> یا <code>0</code> برای توقف):", "adm:ai:$")
    elif kind == "mon":
        await ask(cb, state, "ai_cap_month", "🗓 سقف هزینه‌ی ماهانه را به دلار بفرستید (مثلاً <code>10</code>):", "adm:ai:$")
    else:
        await ask(cb, state, "ai_cap_unpriced", "🔢 سقف سؤال روزانه‌ی مدل‌های بدون قیمت را بفرستید (مثلاً <code>200</code>):", "adm:ai:$")


def _parse_float(raw: str) -> float | None:
    v = parse_number(raw)
    return v if v is not None and v <= 100000 else None


@on_input("ai_cap_day", perm="ai_keys")
async def in_cap_day(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    v = _parse_float(msg.text or "")
    if v is None:
        await flash(msg, "⚠️ عدد معتبر بفرستید (مثلاً <code>1.5</code>).")
        return await money_screen(msg, ctx, "owner")
    await history.set_bot(ctx, "ai_day_usd", v)
    await ctx.audit(msg.from_user.id, "ai_cap", f"ai_day_usd={v}")
    await money_screen(msg, ctx, "owner")


@on_input("ai_cap_month", perm="ai_keys")
async def in_cap_month(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    v = _parse_float(msg.text or "")
    if v is None:
        await flash(msg, "⚠️ عدد معتبر بفرستید (مثلاً <code>10</code>).")
        return await money_screen(msg, ctx, "owner")
    await history.set_bot(ctx, "ai_month_usd", v)
    await ctx.audit(msg.from_user.id, "ai_cap", f"ai_month_usd={v}")
    await money_screen(msg, ctx, "owner")


@on_input("ai_cap_unpriced", perm="ai_keys")
async def in_cap_unpriced(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    s = ascii_digits((msg.text or "").strip())
    if not s.isdecimal() or int(s) > 100000:
        await flash(msg, "⚠️ یک عدد صحیح بفرستید (مثلاً <code>200</code>).")
        return await money_screen(msg, ctx, "owner")
    v = int(s)
    await history.set_bot(ctx, "ai_unpriced_daily", v)
    await ctx.audit(msg.from_user.id, "ai_cap", f"ai_unpriced_daily={v}")
    await money_screen(msg, ctx, "owner")


@keys_router.callback_query(F.data.regexp(r"^adm:ai:pr:\d+$"))
async def cb_model_price(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    mid = int(cb.data.split(":")[3])
    m = await ctx.db.fetchone("SELECT id, label, model FROM ai_models WHERE id=?", (mid,))
    if not m:
        return await cb.answer("مدل پیدا نشد.", show_alert=True)
    await ask(
        cb, state, "ai_model_price",
        f"💲 <b>{esc(m['label'] or m['model'])}</b>\n"
        "قیمت ورودی و خروجی برای هر یک میلیون توکن را با فاصله بفرستید، مثلاً <code>0.1 0.5</code>:",
        "adm:ai:$", model_id=mid,
    )


@on_input("ai_model_price", perm="ai_keys")
async def in_model_price(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    mid = int(d["model_id"])
    parts = ascii_digits((msg.text or "").strip()).replace("٫", ".").split()
    if len(parts) != 2:
        await flash(msg, "⚠️ دو عدد با فاصله بفرستید، مثلاً <code>0.1 0.5</code>.")
        return await money_screen(msg, ctx, "owner")
    pin, pout = _parse_float(parts[0]), _parse_float(parts[1])
    if pin is None or pout is None:
        await flash(msg, "⚠️ دو عدد معتبر بفرستید، مثلاً <code>0.1 0.5</code>.")
        return await money_screen(msg, ctx, "owner")
    await ctx.db.execute("UPDATE ai_models SET price_in=?, price_out=? WHERE id=?", (pin, pout, mid))
    await ctx.audit(msg.from_user.id, "ai_price", f"model_id={mid} {pin}/{pout}")
    await flash(msg, f"✅ قیمت ثبت شد: ${pin:g} / ${pout:g}", seconds=8)
    await money_screen(msg, ctx, "owner")


# ---- 8. test screen (adm:ai:t) ---------------------------------------------------------------------------------------
@router.callback_query(F.data == "adm:ai:t")
async def cb_test(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    if not ctx.settings.get("ai_main"):
        return await cb.answer("⚠️ ابتدا یک مدل اصلی انتخاب کنید.", show_alert=True)
    await ask(cb, state, "ai_test", "🧪 سؤال آزمایشی خود را بفرستید تا دقیقاً مثل گروه پاسخ داده شود:", "adm:ai")


def _usage_line(res) -> str:
    u = res.usage
    cache = f" · کش +{u.cache_write}/⚡{u.cache_read}" if (u.cache_write or u.cache_read) else ""
    rounds = f" · 🔁 {res.rounds} فراخوانی مدل" if getattr(res, "rounds", 0) else ""
    return f"توکن‌ها: ورودی {u.tok_in} · خروجی {u.tok_out}{cache}{rounds} · هزینه: <b>${res.cost:.6f}</b>"


@on_input("ai_test")
async def in_ai_test(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    q = (msg.text or msg.caption or "").strip()
    if not q:
        await flash(msg, "⚠️ یک سؤال متنی بفرستید.")
        return await home_screen(msg, ctx, await ctx.role_of(msg.from_user.id))
    res = await answer(msg.bot, ctx, chat_id=msg.chat.id, user_id=msg.from_user.id, question=q, use_cache=False)
    uname = await bot_username(msg.bot)
    content = await build_answer_content(ctx, uname, res, user_id=msg.from_user.id, chat_id=msg.chat.id, question=q)
    sent = await deliver(msg.bot, ctx, msg.chat.id, content)

    by_id = await docs.section_titles(ctx, res.section_ids)
    cited = [by_id[sid]["title"] for sid in res.section_ids if sid in by_id]
    flags = []
    if res.used_backup:
        flags.append("🛟 پشتیبان")
    if res.escalated:
        flags.append("🚀 مدل قوی")
    lines = [
        "🧪 <b>نتیجه‌ی آزمایش</b>",
        f"مدل: <b>{esc(res.model_label or '—')}</b>{(' (' + '، '.join(flags) + ')') if flags else ''}"
        f" · زمان: <b>{res.ms} ms</b> · {'✅ جواب داد' if res.found else '❌ پیدا نکرد'}",
        _usage_line(res),
        "",
        f"📥 بخش‌های اولیه: {esc(' · '.join(res.retrieved[:8])) if res.retrieved else '—'}",
        f"🛠 جستجوهای مدل: {esc(' · '.join(res.trace)) if res.trace else '—'}",
        f"📖 منابع جواب: {esc(' · '.join(cited)) if cited else '—'}",
    ]
    if res.error:
        lines.append(f"⚠️ خطا: {esc(res.error)}")
    await show(msg, join_fit(lines, 4000), kb([ab("🧪 سؤال دیگر", "adm:ai:t"), ab("🔙 بازگشت", "adm:ai")]))
    if sent is not None:
        # Track the preview answer as 'peek' so navigating back, asking again, or /start deletes it automatically
        await ctx.cleaner.track(msg.chat.id, sent.message_id, "peek")


# ---- 9. question log (adm:ai:lg) -------------------------------------------------------------------------------------
LOG_FILTERS = {
    "a": ("همه", "1=1"),
    "n": ("بی‌جواب", "found=0"),
    "d": ("👎", "down>0"),
}


async def log_screen(event, ctx: AppContext, flt: str = "a", page: int = 0) -> None:
    name, where = LOG_FILTERS.get(flt, LOG_FILTERS["a"])
    total = (await ctx.db.fetchone(f"SELECT COUNT(*) AS n FROM ai_log WHERE {where}"))["n"]
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = max(0, min(pages - 1, page))
    rows_db = await ctx.db.fetchall(
        f"SELECT id, ts, question, found, error, cached, up, down FROM ai_log WHERE {where} ORDER BY id DESC "
        "LIMIT ? OFFSET ?", (PER_PAGE, page * PER_PAGE))
    week = await ctx.db.fetchone(
        "SELECT COUNT(*) AS q, SUM(found) AS f, SUM(up) AS u, SUM(down) AS dn FROM ai_log WHERE ts>?",
        (int(time.time()) - 7 * 86400,))
    q7 = week["q"] or 0
    lines = [
        "🗂 <b>سؤال‌ها و جواب‌ها</b>",
        f"۷ روز اخیر: <b>{q7}</b> سؤال · جواب‌داده: <b>{round(100 * (week['f'] or 0) / q7) if q7 else 0}%</b>"
        f" · 👍 {week['u'] or 0} · 👎 {week['dn'] or 0}",
        f"فیلتر: <b>{name}</b> · صفحه {page + 1} از {pages}",
        "<i>روی هر سؤال بزنید تا جزئیات و جستجوهای مدل را ببینید و اگر لازم بود جواب درست را یادداشت کنید.</i>",
    ]
    rows = [[ab(("• " if k == flt else "") + v[0], f"adm:ai:lg:{k}:p0") for k, v in LOG_FILTERS.items()]]
    for r in rows_db:
        mark = "⚠️" if r["error"] else ("✅" if r["found"] else "❌")
        fb = (" 👍" if r["up"] else "") + (" 👎" if r["down"] else "")
        rows.append([ab(f"{mark}{fb} {preview(r['question'], 40)}"[:60], f"adm:ai:lgi:{r['id']}:{flt}{page}")])
    nav = []
    if page > 0:
        nav.append(ab("◀️ قبلی", f"adm:ai:lg:{flt}:p{page - 1}"))
    if page + 1 < pages:
        nav.append(ab("بعدی ▶️", f"adm:ai:lg:{flt}:p{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([ab("🔙 بازگشت", "adm:ai")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ai:lg(:[and]:p\d+)?$"))
async def cb_log(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    flt, page = (parts[3], int(parts[4][1:])) if len(parts) > 3 else ("a", 0)
    await log_screen(cb, ctx, flt, page)


def _json_list(raw: str) -> list[str]:
    try:
        v = json.loads(raw or "[]")
    except ValueError:
        return []
    return [str(x) for x in v] if isinstance(v, list) else []


@router.callback_query(F.data.regexp(r"^adm:ai:lgi:\d+:[and]\d+$"))
async def cb_log_item(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, _, lid, back = cb.data.split(":")
    r = await ctx.db.fetchone("SELECT * FROM ai_log WHERE id=?", (int(lid),))
    back_cb = f"adm:ai:lg:{back[0]}:p{back[1:]}"
    if not r:
        return await cb.answer("پیدا نشد.", show_alert=True)
    g = await ctx.db.fetchone("SELECT title FROM groups WHERE chat_id=?", (r["chat_id"],))
    where = esc(g["title"]) if g else ("پنل" if r["chat_id"] > 0 else str(r["chat_id"]))
    trace, secs = _json_list(r["trace"]), _json_list(r["sections"])
    lines = [
        f"🗂 <b>سؤال #{r['id']}</b> · {since(r['ts'])} · {where}",
        f"مدل: <b>{esc(r['model'] or '—')}</b> · {r['ms']} ms · ${r['cost_micro'] / 1e6:.5f}"
        f"{' · ⚡ از کش' if r['cached'] else ''} · 👍 {r['up']} · 👎 {r['down']}",
        f"🔁 فراخوانی مدل: <b>{r['rounds']}</b> · ⚡ توکن خوانده‌شده از کش: <b>{r['cache_read']:,}</b>",
        "",
        f"❓ <b>سؤال:</b>\n{esc(preview(r['question'], 600))}",
        "",
        f"💬 <b>جواب:</b> {'' if r['found'] else '(پیدا نکرد)'}\n{esc(preview(r['answer'], 1500))}",
        "",
        f"📥 بخش‌های اولیه: {esc(' · '.join(secs[:8])) if secs else '—'}",
        f"🛠 جستجوهای مدل: {esc(' · '.join(trace)) if trace else '—'}",
    ]
    if r["error"]:
        lines.append(f"⚠️ خطا: {esc(r['error'])}")
    rows = [
        [ab("📝 ثبت جواب درست", f"adm:ai:lgn:{r['id']}")],
        [ab("🔙 بازگشت", back_cb)],
    ]
    await show(cb, join_fit(lines, 4000), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ai:lgn:\d+$"))
async def cb_log_note(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    lid = int(cb.data.split(":")[3])
    r = await ctx.db.fetchone("SELECT id, chat_id, question, answer, found FROM ai_log WHERE id=?", (lid,))
    if not r:
        return await cb.answer("پیدا نشد.", show_alert=True)
    await ask(cb, state, "ai_note_answer",
              f"📝 جواب درست این سؤال را بفرستید؛ از این به بعد سؤال‌های مشابه با کمک آن جواب داده می‌شوند:\n\n"
              f"❓ {esc(preview(r['question'], 500))}",
              "adm:ai:nt", current=esc(r["answer"]) if r["found"] else None,
              question=r["question"][:1500], source=docs.answer_source(ctx, r["chat_id"] if r["chat_id"] < 0 else None),
              origin=f"log:{lid}")


# ---- 10. notes (adm:ai:nt) -------------------------------------------------------------------------------------------
async def notes_screen(event, ctx: AppContext, page: int = 0) -> None:
    total = (await ctx.db.fetchone("SELECT COUNT(*) AS n FROM ai_notes"))["n"]
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = max(0, min(pages - 1, page))
    notes = await ctx.db.fetchall("SELECT id, source, question FROM ai_notes ORDER BY id DESC LIMIT ? OFFSET ?",
                                  (PER_PAGE, page * PER_PAGE))
    lines = [
        "📝 <b>یادداشت‌های هوش مصنوعی</b>",
        "جواب‌های تأییدشده‌ی شما (اصلاحیه، سؤال‌های پرتکرار، جواب تیکت‌ها). هر وقت سؤالی شبیه این‌ها پرسیده شود، "
        "یادداشت قبل از کد و داکیومنت به مدل داده می‌شود و بر آن‌ها مقدم است.",
        "<i>در گروه هم با ریپلای روی جواب ربات و نوشتن <code>/teach جواب درست</code> یادداشت اضافه می‌شود.</i>",
        "",
        f"{total} یادداشت" + (f" · صفحه {page + 1} از {pages}" if pages > 1 else ""),
    ]
    rows = [[ab(f"{'👥 ' if n['source'] else ''}{preview(n['question'], 44)}"[:60], f"adm:ai:nti:{n['id']}")]
            for n in notes]
    nav = []
    if page > 0:
        nav.append(ab("◀️ قبلی", f"adm:ai:nt:p{page - 1}"))
    if page + 1 < pages:
        nav.append(ab("بعدی ▶️", f"adm:ai:nt:p{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([ab("➕ یادداشت جدید", "adm:ai:nt:add")])
    rows.append([ab("🔙 بازگشت", "adm:ai")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ai:nt(:p\d+)?$"))
async def cb_notes(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    await notes_screen(cb, ctx, int(parts[3][1:]) if len(parts) > 3 else 0)


async def note_screen(event, ctx: AppContext, nid: int) -> None:
    n = await ctx.db.fetchone("SELECT * FROM ai_notes WHERE id=?", (nid,))
    if not n:
        return await notes_screen(event, ctx)
    where = "همه‌ی گروه‌ها"
    if n["source"]:
        g = await ctx.db.fetchone("SELECT title FROM groups WHERE chat_id=?", (int(n["source"][1:]),))
        where = f"فقط گروه «{esc(g['title'] if g else n['source'][1:])}»"
    kind_, _, ref = (n["origin"] or "").partition(":")
    origin = {"teach": "/teach در گروه", "panel": "پنل", "ticket": f"گفتگوی #{ref}",
              "log": f"سؤال #{ref}"}.get(kind_, n["origin"] or "—")
    lines = [
        f"📝 <b>یادداشت #{n['id']}</b> · {since(n['created_at'])} · {esc(origin)} · {where}",
        "",
        f"❓ <b>سؤال:</b>\n{esc(n['question'])}",
        "",
        f"✅ <b>جواب:</b>\n{esc(n['answer'])}",
    ]
    rows = [
        [ab("✏️ ویرایش سؤال", f"adm:ai:nte:{nid}:q"), ab("✏️ ویرایش جواب", f"adm:ai:nte:{nid}:a")],
        [ab("🗑 حذف", f"adm:ai:ntd:{nid}"), ab("🔙 بازگشت", "adm:ai:nt")],
    ]
    await show(event, join_fit(lines, 4000), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ai:nti:\d+$"))
async def cb_note(cb: CallbackQuery, ctx: AppContext) -> None:
    await note_screen(cb, ctx, int(cb.data.split(":")[3]))


@router.callback_query(F.data.regexp(r"^adm:ai:ntd:\d+(:ok)?$"))
async def cb_note_delete(cb: CallbackQuery, ctx: AppContext) -> None:
    nid = int(cb.data.split(":")[3])
    n = await ctx.db.fetchone("SELECT source FROM ai_notes WHERE id=?", (nid,))
    if not n:
        return await notes_screen(cb, ctx)
    if not cb.data.endswith(":ok"):
        return await show(cb, "🗑 این یادداشت حذف شود؟",
                          kb([ab("✅ بله، حذف شود", f"adm:ai:ntd:{nid}:ok"), ab("↩️ نه", f"adm:ai:nti:{nid}")]))
    await ctx.db.execute("DELETE FROM ai_notes WHERE id=?", (nid,))
    await docs.sync_notes(ctx, n["source"])
    await ctx.audit(cb.from_user.id, "ai_note", f"delete #{nid}")
    await notes_screen(cb, ctx)


@router.callback_query(F.data.regexp(r"^adm:ai:nte:\d+:[qa]$"))
async def cb_note_edit(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, _, nid, field_ = cb.data.split(":")
    n = await ctx.db.fetchone("SELECT question, answer FROM ai_notes WHERE id=?", (int(nid),))
    if not n:
        return await notes_screen(cb, ctx)
    cur = n["question"] if field_ == "q" else n["answer"]
    await ask(cb, state, "ai_note_edit", "✏️ متن جدید را بفرستید:", f"adm:ai:nti:{nid}", current=esc(cur),
              note_id=int(nid), field=field_)


@on_input("ai_note_edit")
async def in_note_edit(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    nid = int(d["note_id"])
    val = (msg.text or "").strip()
    n = await ctx.db.fetchone("SELECT source FROM ai_notes WHERE id=?", (nid,))
    if not val or not n:
        await flash(msg, "⚠️ متنی دریافت نشد.")
        return await note_screen(msg, ctx, nid)
    col, cap = ("question", 1500) if d.get("field") == "q" else ("answer", 3000)
    await ctx.db.execute(f"UPDATE ai_notes SET {col}=? WHERE id=?", (val[:cap], nid))
    await docs.sync_notes(ctx, n["source"])
    await ctx.audit(msg.from_user.id, "ai_note", f"edit #{nid} {col}")
    await note_screen(msg, ctx, nid)


@router.callback_query(F.data == "adm:ai:nt:add")
async def cb_note_add(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "ai_note_question", "❓ سؤال (یا موضوع) یادداشت را بفرستید، مثلاً «چطور زبان ربات را عوض کنم؟»:",
              "adm:ai:nt")


@on_input("ai_note_question")
async def in_note_question(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    q = (msg.text or "").strip()
    if not q:
        await flash(msg, "⚠️ متنی دریافت نشد.")
        return await notes_screen(msg, ctx)
    await ask(msg, state, "ai_note_answer", f"✅ حالا جواب درست را بفرستید:\n\n❓ {esc(preview(q, 500))}", "adm:ai:nt",
              question=q[:1500], source="", origin="panel")


@on_input("ai_note_answer")
async def in_note_answer(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    a = (msg.text or "").strip()
    if not a or not d.get("question"):
        await flash(msg, "⚠️ متنی دریافت نشد.")
        return await notes_screen(msg, ctx)
    nid = await docs.add_note(ctx, source=d.get("source") or "", question=d["question"], answer=a,
                              origin=d.get("origin") or "panel", created_by=msg.from_user.id)
    await ctx.audit(msg.from_user.id, "ai_note", f"add #{nid} {d.get('origin') or 'panel'}")
    await flash(msg, "✅ یادداشت ثبت شد.", seconds=6)
    await note_screen(msg, ctx, nid)


# ---- 11. evaluations (adm:ai:ev) -------------------------------------------------------------------------------------
MAX_EVALS = 100
_EVAL_RUNNING: dict[int, tuple[int, int]] = {}          # id(ctx) -> (answered, all) of the run going on


async def evals_screen(event, ctx: AppContext) -> None:
    items = await evals.questions(ctx)
    last = ctx.settings.get("ai_eval_last") or {}
    lines = [
        "🎯 <b>ارزیابی مدل‌ها</b>",
        "چند سؤال نمونه با کلمه‌هایی که باید در جواب درست باشند ثبت کنید؛ با «▶️ اجرا» همه به مدل اصلی، پشتیبان و "
        "قوی داده می‌شوند تا ببینید کدام مدل برای پروژه‌ی شما بهتر و ارزان‌تر است (هزینه از سقف کم می‌شود).",
        "",
        f"{len(items)} سؤال ثبت شده.",
    ]
    if last.get("models"):
        lines += ["", f"<b>آخرین اجرا</b> ({since(last['ts'])}، {last.get('n', 0)} سؤال):"]
        for m in last["models"]:
            errors = f" · ⚠️ {m['errors']} خطا" if m.get("errors") else ""
            lines.append(f"• {esc(m['label'])}: <b>{m['passed']}/{last.get('n', 0)}</b>{errors} · ${m['cost']:.4f} · "
                         f"~{m['ms']} ms/سؤال")
        if last.get("error") == "budget":
            lines.append("⚠️ اجرا به‌خاطر رسیدن به سقف هزینه نیمه‌کاره ماند.")
        elif last.get("error") == "api":
            lines.append(f"⚠️ اجرا متوقف شد: {esc(last.get('reason', ''))}. بعد از رفع مشکل «▶️ ادامه» را بزنید.")
    running = _EVAL_RUNNING.get(id(ctx))
    left = None if running else await evals.unfinished(ctx)
    if running:
        lines += ["", f"⏳ <b>در حال اجرا…</b> {running[0]} از {running[1]}"]
    rows = [[ab(f"🗑 {preview(e['question'], 46)}"[:60], f"adm:ai:evd:{e['id']}")] for e in items]
    rows = paged(rows, "adm:ai:ev", stay=True)
    run = ab(f"▶️ ادامه ({left[0]} از {left[1]})" if left else "▶️ اجرا", "adm:ai:ev:run")
    rows.append([ab("➕ سؤال جدید", "adm:ai:ev:add"), ab("🔄 بروزرسانی", "adm:ai:ev") if running else run])
    if left:
        rows.append([ab("⏮ اجرا از اول", "adm:ai:ev:run:new")])
    if ctx.settings.get(evals.KEY):
        rows.append([ab("📄 گزارش جواب‌ها", "adm:ai:ev:report")])
    rows.append([ab("🔙 بازگشت", "adm:ai")])
    await show(event, join_fit(lines, 4000), kb(*rows))


@router.callback_query(F.data == "adm:ai:ev")
async def cb_evals(cb: CallbackQuery, ctx: AppContext) -> None:
    await evals_screen(cb, ctx)


@router.callback_query(F.data == "adm:ai:ev:add")
async def cb_eval_add(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    n = (await ctx.db.fetchone("SELECT COUNT(*) AS n FROM ai_evals"))["n"]
    if n >= MAX_EVALS:
        return await cb.answer(f"حداکثر {MAX_EVALS} سؤال.", show_alert=True)
    await ask(cb, state, "ai_eval_add",
              "➕ سؤال و کلمه‌های لازم در جواب را با <code>|</code> جدا کنید (هر خط یک سؤال)، مثلاً:\n"
              "<code>چطور عضویت اجباری را روشن کنم؟ | force_join, /settings</code>", "adm:ai:ev")


@on_input("ai_eval_add")
async def in_eval_add(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    pairs = [(q.strip()[:1000], kw.strip()[:300]) for q, _, kw in
             (line.partition("|") for line in (msg.text or "").splitlines()) if q.strip()]
    if not pairs:
        await flash(msg, "⚠️ سؤال خالی است.")
        return await evals_screen(msg, ctx)
    have = (await ctx.db.fetchone("SELECT COUNT(*) AS n FROM ai_evals"))["n"]
    for q, kw in pairs[:max(0, MAX_EVALS - have)]:
        await ctx.db.execute("INSERT INTO ai_evals(question, keywords) VALUES(?,?)", (q, kw))
    if len(pairs) > MAX_EVALS - have:
        await flash(msg, f"⚠️ فقط تا سقف {MAX_EVALS} سؤال ثبت شد.")
    await evals_screen(msg, ctx)


@router.callback_query(F.data.regexp(r"^adm:ai:evd:\d+(:ok)?$"))
async def cb_eval_delete(cb: CallbackQuery, ctx: AppContext) -> None:
    eid = int(cb.data.split(":")[3])
    e = await ctx.db.fetchone("SELECT question, keywords FROM ai_evals WHERE id=?", (eid,))
    if not e:
        return await evals_screen(cb, ctx)
    if not cb.data.endswith(":ok"):
        return await show(cb, f"🗑 این سؤال ارزیابی حذف شود؟\n\n❓ {esc(e['question'])}\n🔑 {esc(e['keywords'] or '—')}",
                          kb([ab("✅ بله، حذف شود", f"adm:ai:evd:{eid}:ok"), ab("↩️ نه", "adm:ai:ev")]))
    await ctx.db.execute("DELETE FROM ai_evals WHERE id=?", (eid,))
    await evals_screen(cb, ctx)


async def send_eval_report(bot, ctx: AppContext, uid: int) -> bool:
    body = await evals.report(ctx)
    if body:
        await bot.send_document(uid, BufferedInputFile(body.encode("utf-8-sig"), "eval-report.txt"),
                                caption="📄 سؤال‌ها و جواب کامل هر مدل")
    return bool(body)


@router.callback_query(F.data == "adm:ai:ev:report")
async def cb_eval_report(cb: CallbackQuery, ctx: AppContext) -> None:
    sent = await send_eval_report(cb.bot, ctx, cb.from_user.id)
    await cb.answer(None if sent else "هنوز جوابی ثبت نشده است.", show_alert=not sent)


@router.callback_query(F.data.regexp(r"^adm:ai:ev:run(:new)?$"))
async def cb_eval_run(cb: CallbackQuery, ctx: AppContext) -> None:
    if not ctx.settings.get("ai_main"):
        return await cb.answer("⚠️ ابتدا یک مدل اصلی انتخاب کنید.", show_alert=True)
    n = len(await evals.questions(ctx))
    if not n:
        return await cb.answer("⚠️ ابتدا چند سؤال ارزیابی اضافه کنید.", show_alert=True)
    if id(ctx) in _EVAL_RUNNING:
        return await cb.answer("⏳ ارزیابی در حال اجراست.", show_alert=True)
    bot, uid, fresh = cb.bot, cb.from_user.id, cb.data.endswith(":new")
    left = None if fresh else await evals.unfinished(ctx)
    _EVAL_RUNNING[id(ctx)] = left or (0, n * len(evals.role_models(ctx)))

    def _progress(done: int, total: int) -> None:
        _EVAL_RUNNING[id(ctx)] = (done, total)

    async def _run() -> None:
        try:
            out = await evals.run(bot, ctx, uid, fresh=fresh, on_progress=_progress)
            summary = " · ".join(f"{m['label']}: {m['passed']}/{out['n']}" for m in out["models"]) or "—"
            if out.get("error"):
                head = (f"⚠️ ارزیابی متوقف شد ({out['answered']} از {out['total']}): {esc(out['reason'])}\n"
                        "جواب‌ها ذخیره شده‌اند؛ بعد از رفع مشکل «▶️ ادامه» را بزنید.")
            elif out["answered"] < out["total"]:
                head = (f"⚠️ ارزیابی تمام شد ولی {out['total'] - out['answered']} سؤال خطا گرفت؛ "
                        "«▶️ ادامه» فقط همان‌ها را دوباره می‌پرسد.")
            else:
                head = "🎯 ارزیابی تمام شد"
            await send(bot, uid, f"{head}\n{esc(summary)}", kind="notice", ttl=600)
            await send_eval_report(bot, ctx, uid)
        except Exception:
            log.exception("evaluation run failed")
            await send(bot, uid, "⚠️ ارزیابی با خطای داخلی متوقف شد؛ با «▶️ ادامه» از همان‌جا ادامه می‌دهد.",
                       kind="notice", ttl=600)
        finally:
            _EVAL_RUNNING.pop(id(ctx), None)

    _EVAL_TASKS.add(task := asyncio.create_task(_run()))
    task.add_done_callback(_EVAL_TASKS.discard)
    await cb.answer("⏳ ارزیابی در پس‌زمینه شروع شد؛ وقتی تمام شود خبر و گزارش می‌فرستم.", show_alert=True)
    await evals_screen(cb, ctx)


_EVAL_TASKS: set[asyncio.Task] = set()
