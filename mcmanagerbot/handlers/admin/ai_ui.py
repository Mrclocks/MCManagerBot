"""🧠 AI admin panel: provider connections, model selection (main/backup), docs, rules, groups, budget, and 🧪 test."""
from __future__ import annotations

import re
import time

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...ai import budget, crypto, docs, providers
from ...ai.answer import DEFAULT_RULES, answer
from ...ai.providers import MODEL_ID_RE, PROVIDERS, ProviderError, normalize_base_url
from ...context import AppContext
from ...core.htmlutil import esc, join_fit, preview
from ...core.perms import can
from ...core.utils import ascii_digits
from ...group.ai import bot_username, build_answer_content
from ...group.common import groups
from ...group.render import deliver
from ...services import history
from ...services.tickets import ago
from ...ui import ab, flash, kb, show
from .github_ui import parse_repo
from .guards import guard
from .inputs import Input, ask, on_input

router = guard(Router(name="admin-ai"), "settings")
keys_router = guard(Router(name="admin-ai-keys"), "ai_keys")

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
        f"امروز: <b>{t['questions']}</b> سؤال · ${t['cost_usd']:.2f} از سقف ${day_cap:g} · "
        f"این ماه: ${m['cost_usd']:.2f} از ${mon_cap:g}",
    ]
    if source_lbl:
        chk = f" · به‌روزرسانی: {ago(dstate['checked'])} پیش" if dstate.get("checked") else ""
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
            f"همه‌ی تنظیمات هوش مصنوعی (روشن/خاموش، مدل اصلی و پشتیبان، قوانین، تنظیمات و ایندکس داکیومنت{cap_note}) "
            f"به حالت پیش‌فرض برمی‌گردد تا از اول تنظیم کنید.\n\n"
            f"<i>اتصال‌ها و کلیدهای API ثبت‌شده حفظ می‌شوند؛ برای حذف آن‌ها به «🔌 اتصال‌ها» بروید.</i>",
            kb([ab("✅ بله، بازنشانی شود", "adm:ai:rstok"), ab("↩️ نه", "adm:ai")]),
        )
    await ctx.settings.set("ai_on", False)
    await ctx.settings.set("ai_main", None)
    await ctx.settings.set("ai_backup", None)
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
async def switch_screen(event, ctx: AppContext) -> None:
    main_lbl = await _model_display(ctx, ctx.settings.get("ai_main"))
    bak_lbl = await _model_display(ctx, ctx.settings.get("ai_backup"))
    lines = [
        "🔁 <b>تعویض مدل</b>",
        "مدل اصلی پاسخ سؤال‌ها را می‌دهد؛ اگر خطا داد، ربات خودکار سراغ مدل پشتیبان می‌رود.",
        "",
        f"🧠 اصلی: <b>{esc(main_lbl)}</b>",
        f"🛟 پشتیبان: <b>{esc(bak_lbl)}</b>",
    ]
    if ctx.settings.get("ai_main") and ctx.settings.get("ai_main") == ctx.settings.get("ai_backup"):
        lines += ["", "⚠️ مدل اصلی و پشتیبان یکی هستند؛ بهتر است یک مدل دیگر برای پشتیبان بگذارید."]
    rows = [
        [ab(f"🧠 اصلی: {main_lbl}"[:48], "adm:ai:sw:m")],
        [ab(f"🛟 پشتیبان: {bak_lbl}"[:48], "adm:ai:sw:b")],
        [ab("🔙 بازگشت", "adm:ai")],
    ]
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:ai:sw")
async def cb_switch(cb: CallbackQuery, ctx: AppContext) -> None:
    await switch_screen(cb, ctx)


async def role_models_screen(event, ctx: AppContext, which: str, page: int = 0) -> None:
    setting_key = "ai_main" if which == "m" else "ai_backup"
    cur_id = ctx.settings.get(setting_key)
    models = await ctx.db.fetchall(
        "SELECT m.*, c.provider, c.title AS conn_title FROM ai_models m "
        "JOIN ai_conns c ON c.id = m.conn_id WHERE c.status='ok' "
        "ORDER BY m.recommended DESC, c.id ASC, m.label ASC",
    )
    total = len(models)
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = max(0, min(pages - 1, page))
    chunk = models[page * PER_PAGE:(page + 1) * PER_PAGE]

    title = "🧠 <b>انتخاب مدل اصلی</b>" if which == "m" else "🛟 <b>انتخاب مدل پشتیبان</b>"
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

    if which == "b":
        rows.append([ab("🚫 بدون پشتیبان", "adm:ai:pk:b:0")])
    rows.append([ab("🔙 بازگشت", "adm:ai:sw")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ai:sw:(m|b)(:p\d+)?$"))
async def cb_role_models(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    which = parts[3]
    page = int(parts[4][1:]) if len(parts) > 4 else 0
    await role_models_screen(cb, ctx, which, page)


@router.callback_query(F.data.regexp(r"^adm:ai:pk:(m|b):\d+$"))
async def cb_pick_model(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    _, _, _, which, mid_s = cb.data.split(":")
    mid = int(mid_s)
    key = "ai_main" if which == "m" else "ai_backup"
    if mid == 0 and which == "b":
        await history.set_bot(ctx, key, None)
        await ctx.audit(cb.from_user.id, "ai_model", f"{key}=None")
        return await home_screen(cb, ctx, role)

    row = await ctx.db.fetchone(
        "SELECT m.*, c.provider FROM ai_models m JOIN ai_conns c ON c.id=m.conn_id WHERE m.id=?",
        (mid,),
    )
    if not row:
        return await cb.answer("مدل پیدا نشد.", show_alert=True)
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
    # Note: ClearState middleware cleared FSM state; retrieve wasn't possible if cleared —
    # wait: ClearState clears state BEFORE calling handler! So we pass provider/url via callback or flash if missing.
    # Let's handle gracefully by reading pending? No, ClearState runs first. We'll encode nothing in state and
    # instead pass conn creation via a temporary store or skip if empty.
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
        lines.append(f"🔎 آخرین تست: {ago(c['checked_at'])} پیش")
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
        if ctx.settings.get("ai_backup") in mids:
            used.append("مدل پشتیبان")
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
    if ctx.settings.get("ai_backup") in mids:
        await ctx.settings.set("ai_backup", None)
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


# ---- 4. docs (adm:ai:kb) ---------------------------------------------------------------------------------------------
async def docs_screen(event, ctx: AppContext) -> None:
    cfg = ctx.settings.get("ai_docs") or {}
    st = ctx.settings.get("ai_docs_state") or {}
    repo = (cfg.get("repo") or "").strip()
    site = (cfg.get("site") or "").strip()
    branch = cfg.get("branch") or "پیش‌فرض ریپو"
    path = cfg.get("path") or "(کل ریپو)"
    url_tpl = cfg.get("url") or "لینک مستقیم گیت‌هاب"
    inc_code = bool(cfg.get("include_code", True))
    unit = "صفحه" if (site and not repo) else "فایل"

    lines = ["📚 <b>داکیومنت و کدهای پروژه</b>", ""]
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
    if st.get("sha") and not str(st["sha"]).startswith("site:"):
        lines.append(f"🔖 کامیت: <code>{esc(st['sha'][:8])}</code>")
    if st.get("checked"):
        lines.append(f"🕒 آخرین بررسی: {ago(st['checked'])} پیش")
    if st.get("error"):
        lines.append(f"\n⚠️ {esc(st['error'])}")

    rows = [
        [ab("📦 ریپو (گیت‌هاب)", "adm:ai:kb:repo"), ab("🌐 سایت راهنما", "adm:ai:kb:site")],
    ]
    if repo or not site:
        rows.append([ab("🌿 برنچ", "adm:ai:kb:br"), ab("📁 پوشه", "adm:ai:kb:path")])
        rows.append([ab(f"💻 کدهای پروژه: {'🟢 روشن' if inc_code else '⚪️ خاموش'}", "adm:ai:kb:code"),
                     ab("🔗 الگوی لینک سایت", "adm:ai:kb:url")])
    rows.append([ab("🔄 به‌روزرسانی الان", "adm:ai:kb:sync"), ab("🗑 حذف داکیومنت", "adm:ai:kb:del")])
    rows.append([ab("🔙 بازگشت", "adm:ai")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:ai:kb")
async def cb_docs(cb: CallbackQuery, ctx: AppContext) -> None:
    await docs_screen(cb, ctx)


@router.callback_query(F.data == "adm:ai:kb:code")
async def cb_docs_toggle_code(cb: CallbackQuery, ctx: AppContext) -> None:
    cfg = ctx.settings.get("ai_docs") or {}
    cfg["include_code"] = not bool(cfg.get("include_code", True))
    await history.set_bot(ctx, "ai_docs", cfg)
    st = ctx.settings.get("ai_docs_state") or {}
    st["sha"] = ""
    await ctx.settings.set("ai_docs_state", st)
    await ctx.audit(cb.from_user.id, "ai_docs", f"include_code={cfg['include_code']}")
    await docs_screen(cb, ctx)


@router.callback_query(F.data.in_({"adm:ai:kb:del", "adm:ai:kb:delok"}))
async def cb_docs_delete(cb: CallbackQuery, ctx: AppContext) -> None:
    if cb.data == "adm:ai:kb:del":
        return await show(
            cb,
            "🗑 <b>حذف تنظیمات و ایندکس داکیومنت</b>\n\n"
            "ریپو، سایت راهنما، برنچ، پوشه، الگوی آدرس سایت و همه‌ی بخش‌های ایندکس‌شده پاک می‌شوند و به پیش‌فرض برمی‌گردند. ادامه؟",
            kb([ab("✅ بله، حذف شود", "adm:ai:kb:delok"), ab("↩️ نه", "adm:ai:kb")]),
        )
    await docs.clear_docs(ctx)
    await ctx.audit(cb.from_user.id, "ai_docs", "cleared")
    await cb.answer("✅ داکیومنت پاک و به پیش‌فرض بازنشانی شد.", show_alert=True)
    await docs_screen(cb, ctx)


@router.callback_query(F.data == "adm:ai:kb:repo")
async def cb_docs_repo(cb: CallbackQuery, ctx: AppContext) -> None:
    gh_repos = await ctx.db.fetchall("SELECT id, full_name FROM gh_repos ORDER BY full_name")
    rows = [[ab(f"📦 {r['full_name']}", f"adm:ai:kb:rp:{r['id']}")] for r in gh_repos]
    rows.append([ab("✍️ تایپ owner/repo", "adm:ai:kb:rtype")])
    rows.append([ab("🔙 بازگشت", "adm:ai:kb")])
    await show(cb, "📦 <b>انتخاب ریپوی داکیومنت</b>\nیکی از ریپوهای ثبت‌شده در گیت‌هاب را بزنید یا نامش را تایپ کنید:", kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ai:kb:rp:\d+$"))
async def cb_docs_pick_repo(cb: CallbackQuery, ctx: AppContext) -> None:
    rid = int(cb.data.split(":")[4])
    r = await ctx.db.fetchone("SELECT full_name FROM gh_repos WHERE id=?", (rid,))
    if not r:
        return await cb.answer("ریپو پیدا نشد.", show_alert=True)
    cfg = ctx.settings.get("ai_docs") or {}
    cfg["repo"] = r["full_name"]
    cfg["site"] = ""
    await history.set_bot(ctx, "ai_docs", cfg)
    st = ctx.settings.get("ai_docs_state") or {}
    st["sha"] = ""
    await ctx.settings.set("ai_docs_state", st)
    await ctx.audit(cb.from_user.id, "ai_docs", f"repo={r['full_name']}")
    await docs_screen(cb, ctx)


@router.callback_query(F.data == "adm:ai:kb:rtype")
async def cb_docs_repo_type(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await ask(cb, state, "ai_kb_repo", "📦 نام ریپو را بفرستید، مثلاً <code>owner/repo</code>:", "adm:ai:kb")


@on_input("ai_kb_repo")
async def in_kb_repo(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    repo = parse_repo(msg.text or "")
    if not repo:
        await flash(msg, "⚠️ فرمت ریپو درست نیست (مثلاً <code>owner/repo</code>).")
        return await docs_screen(msg, ctx)
    cfg = ctx.settings.get("ai_docs") or {}
    cfg["repo"] = repo
    cfg["site"] = ""
    await history.set_bot(ctx, "ai_docs", cfg)
    st = ctx.settings.get("ai_docs_state") or {}
    st["sha"] = ""
    await ctx.settings.set("ai_docs_state", st)
    await ctx.audit(msg.from_user.id, "ai_docs", f"repo={repo}")
    await docs_screen(msg, ctx)


@on_input("ai_kb_site")
async def in_kb_site(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    raw = (msg.text or "").strip()
    if raw == "-":
        cfg = ctx.settings.get("ai_docs") or {}
        cfg["site"] = ""
        await history.set_bot(ctx, "ai_docs", cfg)
        return await docs_screen(msg, ctx)
    site_url = docs.normalize_site_url(raw)
    if not site_url:
        await flash(msg, "⚠️ آدرس معتبر نیست؛ باید با <code>https://</code> و دامنه‌ی عمومی باشد (مثلاً <code>https://docs.example.com</code>).")
        return await docs_screen(msg, ctx)
    cfg = ctx.settings.get("ai_docs") or {}
    cfg["site"] = site_url
    cfg["repo"] = ""
    await history.set_bot(ctx, "ai_docs", cfg)
    st = ctx.settings.get("ai_docs_state") or {}
    st["sha"] = ""
    await ctx.settings.set("ai_docs_state", st)
    await ctx.audit(msg.from_user.id, "ai_docs", f"site={site_url}")
    await docs_screen(msg, ctx)


@router.callback_query(F.data.regexp(r"^adm:ai:kb:(site|br|path|url|sync)$"))
async def cb_docs_field(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    act = cb.data.split(":")[3]
    if act == "sync":
        cfg = ctx.settings.get("ai_docs") or {}
        repo = (cfg.get("repo") or "").strip()
        site = (cfg.get("site") or "").strip()
        if not repo and not site:
            return await cb.answer("⚠️ ابتدا ریپو یا سایت راهنما را تنظیم کنید.", show_alert=True)
        st = await docs.sync_docs(ctx, force=True)
        unit = "صفحه" if (site and not repo) else "فایل"
        if st.get("error"):
            await cb.answer(f"⚠️ {st['error']}"[:190], show_alert=True)
        else:
            await cb.answer(f"✅ {st.get('files', 0)} {unit} · {st.get('sections', 0)} بخش ایندکس شد.", show_alert=True)
        return await docs_screen(cb, ctx)
    prompts = {
        "site": ("ai_kb_site", "🌐 آدرس سایت راهنما را بفرستید، مثلاً <code>https://docs.example.com</code> یا "
                               "<code>https://example.com/docs</code>\n"
                               "<i>ربات صفحات سایت را از sitemap.xml یا لینک‌های داخلی همان مسیر می‌خواند و بخش‌بندی می‌کند.</i>"),
        "br": ("ai_kb_branch", "🌿 نام برنچ را بفرستید (یا <code>-</code> برای برنچ پیش‌فرض ریپو):"),
        "path": ("ai_kb_path", "📁 مسیر پوشه‌ی داکیومنت را بفرستید، مثلاً <code>docs</code> (یا <code>-</code> برای کل ریپو):"),
        "url": ("ai_kb_url", "🔗 الگوی آدرس سایت داکیومنت را بفرستید، مثلاً <code>https://docs.example.com/{path}#{anchor}</code>\n"
                             "(یا <code>-</code> برای لینک مستقیم گیت‌هاب):"),
    }
    action, prompt = prompts[act]
    await ask(cb, state, action, prompt, "adm:ai:kb")


@on_input("ai_kb_branch")
async def in_kb_branch(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    val = (msg.text or "").strip()
    val = "" if val == "-" else val
    if val and not re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", val):
        await flash(msg, "⚠️ نام برنچ معتبر نیست.")
        return await docs_screen(msg, ctx)
    cfg = ctx.settings.get("ai_docs") or {}
    cfg["branch"] = val
    await history.set_bot(ctx, "ai_docs", cfg)
    st = ctx.settings.get("ai_docs_state") or {}
    st["sha"] = ""
    await ctx.settings.set("ai_docs_state", st)
    await ctx.audit(msg.from_user.id, "ai_docs", f"branch={val or 'default'}")
    await docs_screen(msg, ctx)


@on_input("ai_kb_path")
async def in_kb_path(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    val = (msg.text or "").strip().strip("/")
    val = "" if val == "-" else val
    cfg = ctx.settings.get("ai_docs") or {}
    cfg["path"] = val
    await history.set_bot(ctx, "ai_docs", cfg)
    st = ctx.settings.get("ai_docs_state") or {}
    st["sha"] = ""
    await ctx.settings.set("ai_docs_state", st)
    await ctx.audit(msg.from_user.id, "ai_docs", f"path={val or '/'}")
    await docs_screen(msg, ctx)


@on_input("ai_kb_url")
async def in_kb_url(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    val = (msg.text or "").strip()
    val = "" if val == "-" else val
    if val and not docs.valid_url_template(val):
        await flash(msg, "⚠️ الگو باید با <code>https://</code> شروع شود.")
        return await docs_screen(msg, ctx)
    cfg = ctx.settings.get("ai_docs") or {}
    cfg["url"] = val
    await history.set_bot(ctx, "ai_docs", cfg)
    st = ctx.settings.get("ai_docs_state") or {}
    st["sha"] = ""
    await ctx.settings.set("ai_docs_state", st)
    await ctx.audit(msg.from_user.id, "ai_docs", f"url={val or 'github'}")
    await docs_screen(msg, ctx)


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
        rows.append([ab(f"{dot} {g['title'] or g['chat_id']}", f"adm:g:{g['chat_id']}:ai")])
    rows.append([ab("🔙 بازگشت", "adm:ai")])
    lines = ["👥 <b>هوش مصنوعی در گروه‌ها</b>", ""]
    lines.append("برای تنظیم هر گروه رویش بزنید. 🟢 روشن · ⚪️ خاموش" if gs else "<i>هنوز گروهی ثبت نشده.</i>")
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
    s = ascii_digits((raw or "").strip()).replace("٫", ".").replace(",", ".")
    try:
        v = float(s)
        return v if v >= 0 and v <= 100000 else None
    except ValueError:
        return None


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


@on_input("ai_test")
async def in_ai_test(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    q = (msg.text or msg.caption or "").strip()
    if not q:
        await flash(msg, "⚠️ یک سؤال متنی بفرستید.")
        return await home_screen(msg, ctx, await ctx.role_of(msg.from_user.id))
    res = await answer(msg.bot, ctx, chat_id=msg.chat.id, user_id=msg.from_user.id, question=q)
    uname = await bot_username(msg.bot)
    content = await build_answer_content(ctx, uname, res)
    sent = await deliver(msg.bot, ctx, msg.chat.id, content)

    sec_titles: list[str] = []
    if res.section_ids:
        placeholders = ",".join("?" for _ in res.section_ids)
        rows = await ctx.ai_db.fetchall(f"SELECT id, title FROM ai_sections WHERE id IN ({placeholders})", tuple(res.section_ids))
        by_id = {r["id"]: r["title"] for r in rows}
        sec_titles = [by_id[sid] for sid in res.section_ids if sid in by_id]

    bak = " (🛟 پشتیبان)" if res.used_backup else ""
    lines = [
        "🧪 <b>نتیجه‌ی آزمایش</b>",
        f"مدل: <b>{esc(res.model_label or '—')}</b>{bak}",
        f"زمان: <b>{res.ms} ms</b>",
        f"بخش‌های استفاده‌شده: {esc('، '.join(sec_titles)) if sec_titles else '—'}",
        f"توکن‌ها: ورودی {res.usage.tok_in} · خروجی {res.usage.tok_out}"
        + (f" · کش +{res.usage.cache_write}/⚡{res.usage.cache_read}" if (res.usage.cache_write or res.usage.cache_read) else ""),
        f"هزینه: <b>${res.cost:.6f}</b>",
    ]
    if res.error:
        lines.append(f"⚠️ خطا: {esc(res.error)}")
    await show(msg, "\n".join(lines), kb([ab("🧪 سؤال دیگر", "adm:ai:t"), ab("🔙 بازگشت", "adm:ai")]))
    if sent is not None:
        # Track the preview answer as 'peek' so navigating back, asking again, or /start deletes it automatically
        await ctx.cleaner.track(msg.chat.id, sent.message_id, "peek")
