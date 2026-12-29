"""🐙 GitHub: the token, the repositories, and the connections that announce a repository's events in a group.

Every connection has its own events (a tap cycles ⚪️ off → 🔔 on → 🔕 silent), filters, look, texts (or the shared
ones), message mode and topic. A connection is reached from three places and its "back" returns there:
origin a = the list of all connections, r = its repository's screen, g = its group's GitHub screen."""
from __future__ import annotations

import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ...context import AppContext
from ...core.htmlutil import esc, normalize_vars, plain, preview, typed_html, unknown_vars, var_lines
from ...core.perms import can
from ...core.utils import ascii_digits, tag
from ...github.api import GitHubError
from ...github.events import EVENTS, VARS, render_text, sample, template_of, values_of
from ...github.store import MODE_FA, MODES, conf_of, create_sub, repo as get_repo, save_conf, sub as get_sub
from ...group.common import human_duration
from ...group.render import deliver, length_problem
from ...services.tickets import ago
from ...ui import ab, flash, kb, paged, show
from .guards import guard
from .inputs import ask, on_input

router = guard(Router(name="admin-github"), "settings")
token_router = guard(Router(name="admin-github-token"), "github_token")

ONOFF = {True: "🟢", False: "⚪️"}
LEVEL_ICON = {None: "⚪️", "on": "🔔", "silent": "🔕"}
LEVEL_STYLE = {None: None, "on": "success", "silent": "primary"}
NEXT_LEVEL = {None: "on", "on": "silent", "silent": None}
INTERVALS = (30, 60, 120, 180, 300, 600, 900, 1800)
ORIGINS = ("a", "r", "g")
_REPO_RE = re.compile(r"^(?:https?://)?(?:www\.)?(?:github\.com/)?([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100}?)"
                      r"(?:\.git)?(?:/.*)?$")


def parse_repo(text: str) -> str | None:
    t = (text or "").strip().rstrip("/")
    m = _REPO_RE.match(t)
    if not m or m.group(2) in (".", ".."):
        return None
    return f"{m.group(1)}/{m.group(2)}"


def gh(ctx: AppContext):
    return ctx.github


async def group_title(ctx: AppContext, cid: int) -> str:
    title = await ctx.db.scalar("SELECT title FROM groups WHERE chat_id=?", (cid,))
    return title or str(cid)


def events_summary(conf: dict) -> str:
    on = [f"{EVENTS[k].label}{' 🔕' if v == 'silent' else ''}" for k, v in conf["events"].items()]
    return "، ".join(on) if on else "هیچ (چیزی فرستاده نمی‌شود)"


def back_of(sid_row, origin: str) -> str:
    if origin == "r":
        return f"adm:ghr:{sid_row['repo_id']}"
    if origin == "g":
        return f"adm:ghg:{sid_row['chat_id']}"
    return "adm:ghl"


# ---- home ------------------------------------------------------------------------------------------------------------
def token_line(ctx: AppContext) -> str:
    svc = gh(ctx)
    info = ctx.settings.get("gh_token_info") or {}
    if svc.token_unreadable():
        return "🔑 توکن: ⚠️ <b>خوانده نمی‌شود</b> (کلید رمز این سرور فرق دارد؛ دوباره ثبتش کنید)"
    if not svc.token():
        return "🔑 توکن: ⚠️ <b>ثبت نشده</b> — بدون توکن چیزی بررسی نمی‌شود."
    line = f"🔑 توکن: ✅ <b>{esc(info.get('login') or '—')}</b> (<code>{esc(info.get('masked') or '')}</code>)"
    if info.get("expires"):
        line += f" · انقضا: {esc(info['expires'].split(' ')[0])}"
    if ctx.settings.get("gh_paused"):
        line += "\n⛔️ <b>گیت‌هاب توکن را نپذیرفت؛ بررسی‌ها متوقف است تا توکن تازه ثبت شود.</b>"
    return line


async def home_screen(event, ctx: AppContext, role: str | None) -> None:
    svc = gh(ctx)
    repos = await ctx.db.scalar("SELECT COUNT(*) FROM gh_repos", (), 0)
    subs = await ctx.db.scalar("SELECT COUNT(*) FROM gh_subs", (), 0)
    people = len(ctx.settings.get("gh_people") or {})
    broken = await ctx.db.scalar("SELECT COUNT(*) FROM gh_repos WHERE last_error<>''", (), 0)
    failing = await ctx.db.scalar("SELECT COUNT(*) FROM gh_subs WHERE last_error<>''", (), 0)
    interval = int(ctx.settings.get("gh_interval") or 60)
    q = svc.client.quota
    lines = ["🐙 <b>اعلان‌های گیت‌هاب</b>",
             "ربات ریپوهای ثبت‌شده را مرتب بررسی می‌کند و هر تغییر (PR جدید یا مرج‌شده، Issue، Release، Push، "
             "CI ناموفق و …) را در گروه‌هایی که به آن ریپو وصل شده‌اند اعلام می‌کند.", "",
             token_line(ctx), f"📦 ریپوها: <b>{repos}</b> · 🔔 اتصال‌ها: <b>{subs}</b>",
             f"⏱ بررسی هر {human_duration(interval)}"
             + (f" · آخرین بررسی: {ago(svc.last_loop)} پیش" if svc.last_loop else "")]
    if q.remaining >= 0:
        lines.append(f"📊 سهمیه‌ی API گیت‌هاب: {q.remaining} از {q.limit}")
    if broken:
        lines.append(f"⚠️ {broken} ریپو آخرین بار بررسی نشد (صفحه‌ی 📦 ریپوها).")
    if failing:
        lines.append(f"⚠️ پیام {failing} اتصال آخرین بار فرستاده نشد (صفحه‌ی 🔔 اتصال‌ها).")
    lines += ["", "<b>راه‌اندازی:</b> ۱) 🔑 توکن را ثبت کنید ۲) در 📦 ریپوها ریپو را اضافه کنید ۳) ریپو را به گروه وصل کنید "
                  "(از صفحه‌ی ریپو، یا «👥 گروه ← نام گروه ← 🐙 گیت‌هاب») و رویدادها را انتخاب کنید."]
    rows = []
    row = ([ab("🔑 توکن", "adm:ght")] if can(role, "github_token") else []) + [ab(f"📦 ریپوها ({repos})", "adm:ghr")]
    rows.append(row)
    rows.append([ab(f"🔔 همه‌ی اتصال‌ها ({subs})", "adm:ghl"), ab(f"👤 نام‌ها ({people})", "adm:ghp")])
    rows.append([ab(f"⏱ فاصله‌ی بررسی: {human_duration(interval)}", "adm:gh:iv:+")])
    rows.append([ab("➖", "adm:gh:iv:-", "danger"), ab("➕", "adm:gh:iv:+", "success")])
    rows.append([ab("✍️ متن‌ها و دکمه‌های پیش‌فرض", "adm:lk:github")])
    rows.append([ab("🔙 بازگشت", "adm:set")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:gh")
async def cb_home(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    await home_screen(cb, ctx, role)


@router.callback_query(F.data.regexp(r"^adm:gh:iv:[-+]$"))
async def cb_interval(cb: CallbackQuery, ctx: AppContext, role: str | None) -> None:
    cur = int(ctx.settings.get("gh_interval") or 60)
    i = INTERVALS.index(cur) if cur in INTERVALS else 1
    i = max(0, min(len(INTERVALS) - 1, i + (1 if cb.data.endswith("+") else -1)))
    if INTERVALS[i] != cur:
        await ctx.settings.set("gh_interval", INTERVALS[i])
        await ctx.audit(cb.from_user.id, "setting", f"gh_interval={INTERVALS[i]}")
    await home_screen(cb, ctx, role)


# ---- token (owner) ---------------------------------------------------------------------------------------------------
TOKEN_GUIDE = (
    "<b>ساخت توکن (Fine-grained، فقط‌خواندنی):</b>\n"
    "۱) github.com ← Settings ← Developer settings ← Personal access tokens ← <b>Fine-grained tokens</b> ← "
    "Generate new token\n"
    "۲) یک نام و تاریخ انقضا (مثلاً ۹۰ روز یا یک سال) انتخاب کنید.\n"
    "۳) Repository access: <b>Only select repositories</b> و ریپوهایی که اعلانشان را می‌خواهید "
    "(اگر همه public هستند: Public repositories).\n"
    "۴) Permissions ← Repository permissions، همه با <b>Read-only</b>: Pull requests · Issues · Contents · Actions "
    "(Metadata خودش فعال است).\n"
    "۵) Generate token ← توکن را کپی کنید و اینجا بفرستید.\n\n"
    "🔒 توکن رمزنگاری‌شده ذخیره می‌شود، کلیدش در دیتابیس نیست (بکاپ دیتابیس توکن را لو نمی‌دهد)، پیام شما فوراً پاک "
    "می‌شود و توکن دیگر کامل نمایش داده نمی‌شود. با این دسترسی‌ها ربات فقط می‌تواند بخواند، نه تغییر دهد.")


async def token_screen(event, ctx: AppContext) -> None:
    svc = gh(ctx)
    lines = ["🔑 <b>توکن گیت‌هاب</b>", "", token_line(ctx)]
    info = ctx.settings.get("gh_token_info") or {}
    if info.get("checked"):
        lines.append(f"🔎 آخرین بررسی توکن: {ago(info['checked'])} پیش")
    lines += ["", TOKEN_GUIDE]
    has = bool(ctx.settings.get("gh_token"))
    rows = [[ab("✏️ ثبت توکن تازه" if has else "➕ ثبت توکن", "adm:ght:set")]]
    if has and svc.token():
        rows.append([ab("🔎 بررسی دوباره", "adm:ght:chk")])
    if has:
        rows.append([ab("🗑 حذف توکن", "adm:ght:del")])
    rows.append([ab("🔙 بازگشت", "adm:gh")])
    await show(event, "\n".join(lines), kb(*rows))


@token_router.callback_query(F.data == "adm:ght")
async def cb_token(cb: CallbackQuery, ctx: AppContext) -> None:
    await token_screen(cb, ctx)


@token_router.callback_query(F.data.regexp(r"^adm:ght:(set|chk|del|delok)$"))
async def cb_token_action(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    action = cb.data.split(":")[2]
    svc = gh(ctx)
    if action == "set":
        return await ask(cb, state, "gh_token", "🔑 <b>توکن گیت‌هاب را بفرستید.</b>\n"
                         "<i>پیام شما بلافاصله پاک می‌شود.</i>\n\n" + TOKEN_GUIDE, "adm:ght")
    if action == "chk":
        try:
            info = await svc.check_token(svc.token())
            await svc.save_token(svc.token(), info)
            await cb.answer(f"✅ توکن سالم است ({info['login']}).", show_alert=True)
        except GitHubError as e:
            await cb.answer(f"⚠️ {e.fa}", show_alert=True)
        return await token_screen(cb, ctx)
    if action == "del":
        return await show(cb, "🗑 توکن گیت‌هاب حذف شود؟\nتا توکن تازه ثبت نشود، هیچ اعلانی از گیت‌هاب فرستاده نمی‌شود "
                              "(ریپوها و اتصال‌ها می‌مانند).",
                          kb([ab("✅ بله، حذف شود", "adm:ght:delok"), ab("↩️ نه", "adm:ght")]))
    await svc.drop_token()
    await ctx.audit(cb.from_user.id, "github_token", "removed")
    await token_screen(cb, ctx)


@on_input("gh_token", perm="github_token")
async def in_token(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    token = (msg.text or "").strip()
    await ctx.cleaner.delete_now(msg.bot, msg.chat.id, [msg.message_id])      # never leave a token in the chat
    if not re.fullmatch(r"[A-Za-z0-9_]{20,255}", token):
        await flash(msg, "⚠️ این شبیه توکن گیت‌هاب نیست (مثلاً با <code>github_pat_</code> شروع می‌شود).")
        return await token_screen(msg, ctx)
    svc = gh(ctx)
    try:
        info = await svc.check_token(token)
    except GitHubError as e:
        await flash(msg, f"⚠️ توکن ذخیره نشد: {e.fa}", seconds=30)
        return await token_screen(msg, ctx)
    await svc.save_token(token, info)
    await ctx.audit(msg.from_user.id, "github_token", f"set {info['login']}")
    await flash(msg, f"✅ توکن ذخیره شد ({esc(info['login'])}).", seconds=8)
    await token_screen(msg, ctx)


# ---- repositories ------------------------------------------------------------------------------------------------------
def repo_icon(r) -> str:
    return "⚠️" if r["last_error"] else ("🔒" if r["private"] else "📦")


async def repos_screen(event, ctx: AppContext) -> None:
    rows_db = await ctx.db.fetchall(
        "SELECT r.*, (SELECT COUNT(*) FROM gh_subs s WHERE s.repo_id=r.id) AS n FROM gh_repos r ORDER BY full_name")
    rows = [[ab(f"{repo_icon(r)} {r['full_name']} ({r['n']})", f"adm:ghr:{r['id']}")] for r in rows_db]
    rows = paged(rows, "adm:ghr")
    rows += [[ab("➕ افزودن ریپو", "adm:ghr:add")], [ab("🔙 بازگشت", "adm:gh")]]
    lines = ["📦 <b>ریپوها</b>", ""]
    lines.append("📦 عمومی · 🔒 خصوصی · ⚠️ آخرین بررسی خطا داشت · عدد = تعداد گروه‌های وصل‌شده" if rows_db else
                 "<i>هنوز ریپویی ثبت نشده.</i>")
    lines += ["", "ریپویی که به هیچ گروهی وصل نیست بررسی نمی‌شود (سهمیه‌ی API مصرف نمی‌کند)."]
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data == "adm:ghr")
async def cb_repos(cb: CallbackQuery, ctx: AppContext) -> None:
    await repos_screen(cb, ctx)


REPO_PROMPT = ("📦 نام ریپو یا لینکش را بفرستید، مثلاً <code>owner/repo</code> یا "
               "<code>https://github.com/owner/repo</code>.\n"
               "<i>ریپوی خصوصی فقط وقتی اضافه می‌شود که توکن به آن دسترسی داشته باشد.</i>")


async def need_token(cb: CallbackQuery, ctx: AppContext) -> bool:
    if gh(ctx).token():
        return True
    await cb.answer("⚠️ اول توکن گیت‌هاب را ثبت کنید (🐙 گیت‌هاب ← 🔑 توکن؛ فقط مالک).", show_alert=True)
    return False


@router.callback_query(F.data == "adm:ghr:add")
async def cb_repo_add(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    if not await need_token(cb, ctx):
        return await repos_screen(cb, ctx)
    await ask(cb, state, "gh_repo", REPO_PROMPT, "adm:ghr")


async def add_repo_from(msg: Message, ctx: AppContext) -> dict | None:
    full = parse_repo(plain(msg.text or ""))
    if not full:
        await flash(msg, "⚠️ نام ریپو را به شکل <code>owner/repo</code> بفرستید.")
        return None
    try:
        data = await gh(ctx).add_repo(full, msg.from_user.id)
    except GitHubError as e:
        await flash(msg, f"⚠️ ریپو اضافه نشد: {e.fa}", seconds=20)
        return None
    await ctx.audit(msg.from_user.id, "github_repo", f"add {data['full_name']}")
    return data


@on_input("gh_repo")
async def in_repo(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    data = await add_repo_from(msg, ctx)
    if data is None:
        return await repos_screen(msg, ctx)
    await flash(msg, f"✅ {esc(data['full_name'])} اضافه شد. حالا آن را به یک گروه وصل کنید.", seconds=8)
    await repo_screen(msg, ctx, data["id"])


async def repo_screen(event, ctx: AppContext, rid: int) -> None:
    r = await get_repo(ctx, rid)
    if r is None:
        return await repos_screen(event, ctx)
    subs = await ctx.db.fetchall("SELECT s.*, g.title, g.active FROM gh_subs s LEFT JOIN groups g ON g.chat_id=s.chat_id "
                                 "WHERE s.repo_id=? ORDER BY s.id", (rid,))
    lines = [f"{'🔒' if r['private'] else '📦'} <b><a href=\"{esc(r['html_url'])}\">{esc(r['full_name'])}</a></b>",
             f"🌿 برانچ اصلی: <code>{esc(r['default_branch'])}</code> · ⭐️ {r['stars']}",
             (f"🔄 آخرین بررسی: {ago(r['last_poll'])} پیش" if r["last_poll"] else "🔄 هنوز بررسی نشده")]
    if r["last_error"]:
        lines.append(f"⚠️ <b>آخرین بررسی ناموفق:</b> {esc(r['last_error'])}")
    lines += ["", f"<b>گروه‌های وصل‌شده ({len(subs)}):</b>" if subs else "<i>به هیچ گروهی وصل نیست (بررسی نمی‌شود).</i>"]
    rows = [[ab(f"{ONOFF[bool(s['enabled']) and bool(s['active'])]} {s['title'] or s['chat_id']}",
                f"adm:ghs:{s['id']}:r")] for s in subs]
    rows = paged(rows, f"adm:ghr:{rid}")
    rows += [[ab("➕ اتصال به گروه", f"adm:ghr:{rid}:add"), ab("🔄 بررسی الان", f"adm:ghr:{rid}:poll")],
             [ab("🗑 حذف ریپو", f"adm:ghr:{rid}:del")], [ab("🔙 بازگشت", "adm:ghr")]]
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ghr:\d+$"))
async def cb_repo(cb: CallbackQuery, ctx: AppContext) -> None:
    await repo_screen(cb, ctx, int(cb.data.split(":")[2]))


@router.callback_query(F.data.regexp(r"^adm:ghr:\d+:(poll|add|del|delok)$"))
async def cb_repo_action(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, rid, action = cb.data.split(":")
    rid = int(rid)
    r = await get_repo(ctx, rid)
    if r is None:
        return await repos_screen(cb, ctx)
    if action == "poll":
        if not await need_token(cb, ctx):
            return await repo_screen(cb, ctx, rid)
        found = await gh(ctx).poll(cb.bot, rid)
        r = await get_repo(ctx, rid)
        await cb.answer(f"⚠️ {r['last_error']}" if r["last_error"] else
                        (f"✅ {found} رویداد تازه پیدا و فرستاده شد." if found else "✅ بررسی شد؛ چیز تازه‌ای نبود."),
                        show_alert=bool(r["last_error"]))
        return await repo_screen(cb, ctx, rid)
    if action == "add":
        return await pick_group_screen(cb, ctx, rid)
    if action == "del":
        n = await ctx.db.scalar("SELECT COUNT(*) FROM gh_subs WHERE repo_id=?", (rid,), 0)
        return await show(cb, f"🗑 ریپوی «{esc(r['full_name'])}» حذف شود؟"
                              + (f"\nاتصال آن به {n} گروه هم حذف می‌شود." if n else ""),
                          kb([ab("✅ بله، حذف شود", f"adm:ghr:{rid}:delok"), ab("↩️ نه", f"adm:ghr:{rid}")]))
    await gh(ctx).remove_repo(rid)
    await ctx.audit(cb.from_user.id, "github_repo", f"remove {r['full_name']}")
    await repos_screen(cb, ctx)


async def pick_group_screen(event, ctx: AppContext, rid: int) -> None:
    r = await get_repo(ctx, rid)
    if r is None:
        return await repos_screen(event, ctx)
    taken = {x["chat_id"] for x in await ctx.db.fetchall("SELECT chat_id FROM gh_subs WHERE repo_id=?", (rid,))}
    groups = [g for g in await ctx.db.fetchall("SELECT chat_id, title FROM groups WHERE active=1 ORDER BY title")
              if g["chat_id"] not in taken]
    rows = [[ab(f"👥 {g['title'] or g['chat_id']}", f"adm:ghn:{g['chat_id']}:{rid}:r")] for g in groups]
    rows = paged(rows, f"adm:ghr:{rid}:add")
    rows.append([ab("🔙 بازگشت", f"adm:ghr:{rid}")])
    text = (f"➕ <b>{esc(r['full_name'])}</b> به کدام گروه وصل شود؟" if groups else
            "<i>گروه فعالی نمانده که به این ریپو وصل نباشد.</i>\nربات را به گروه اضافه و مدیرش کنید تا اینجا بیاید.")
    await show(event, text, kb(*rows))


# ---- a group's GitHub screen -------------------------------------------------------------------------------------------
async def group_screen(event, ctx: AppContext, cid: int) -> None:
    g = await ctx.db.fetchone("SELECT * FROM groups WHERE chat_id=?", (cid,))
    if g is None:
        from .groups_ui import list_screen
        return await list_screen(event, ctx)
    subs = await ctx.db.fetchall("SELECT s.*, r.full_name FROM gh_subs s JOIN gh_repos r ON r.id=s.repo_id "
                                 "WHERE s.chat_id=? ORDER BY r.full_name", (cid,))
    lines = [f"🐙 <b>گیت‌هاب — {esc(g['title'] or cid)}</b>", ""]
    if subs:
        lines.append("ریپوهایی که رویدادهایشان در این گروه اعلام می‌شود. 🟢 فعال · ⚪️ خاموش · ⚠️ آخرین پیام فرستاده نشد")
    else:
        lines.append("<i>هنوز ریپویی به این گروه وصل نشده.</i>")
    if not gh(ctx).token():
        lines += ["", "⚠️ توکن گیت‌هاب ثبت نشده؛ تا ثبت نشود چیزی فرستاده نمی‌شود (🐙 گیت‌هاب ← 🔑 توکن)."]
    if not g["active"]:
        lines += ["", "⚪️ ربات الان در این گروه نیست؛ اعلان‌ها تا برگشتنش فرستاده نمی‌شوند."]
    rows = [[ab(f"{'⚠️' if s['last_error'] else ONOFF[bool(s['enabled'])]} {s['full_name']}", f"adm:ghs:{s['id']}:g")]
            for s in subs]
    rows = paged(rows, f"adm:ghg:{cid}")
    rows += [[ab("➕ اتصال ریپو", f"adm:ghg:{cid}:add")], [ab("🔙 بازگشت", f"adm:g:{cid}")]]
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ghg:-?\d+$"))
async def cb_group(cb: CallbackQuery, ctx: AppContext) -> None:
    await group_screen(cb, ctx, int(cb.data.split(":")[2]))


async def pick_repo_screen(event, ctx: AppContext, cid: int) -> None:
    if await ctx.db.scalar("SELECT 1 FROM groups WHERE chat_id=?", (cid,)) is None:
        from .groups_ui import list_screen
        return await list_screen(event, ctx)
    repos = await ctx.db.fetchall("SELECT id, full_name, private FROM gh_repos WHERE id NOT IN "
                                  "(SELECT repo_id FROM gh_subs WHERE chat_id=?) ORDER BY full_name", (cid,))
    rows = [[ab(f"{'🔒' if r['private'] else '📦'} {r['full_name']}", f"adm:ghn:{cid}:{r['id']}:g")] for r in repos]
    rows = paged(rows, f"adm:ghg:{cid}:add")
    rows += [[ab("➕ ریپوی جدید", f"adm:ghg:{cid}:new")], [ab("🔙 بازگشت", f"adm:ghg:{cid}")]]
    await show(event, f"➕ <b>کدام ریپو به «{esc(await group_title(ctx, cid))}» وصل شود؟</b>\n"
                      + ("یکی از ریپوهای ثبت‌شده را انتخاب کنید یا ریپوی جدید اضافه کنید." if repos else
                         "ریپوی ثبت‌شده‌ای نمانده؛ «➕ ریپوی جدید» را بزنید."), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ghg:-?\d+:(add|new)$"))
async def cb_group_add(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, cid, action = cb.data.split(":")
    cid = int(cid)
    if action == "add":
        return await pick_repo_screen(cb, ctx, cid)
    if not await need_token(cb, ctx):
        return await pick_repo_screen(cb, ctx, cid)
    await ask(cb, state, "gh_group_repo", REPO_PROMPT, f"adm:ghg:{cid}:add", cid=cid)


@on_input("gh_group_repo")
async def in_group_repo(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    data = await add_repo_from(msg, ctx)
    if data is None:
        return await pick_repo_screen(msg, ctx, d["cid"])
    await connect(msg, ctx, d["cid"], data["id"], "g", confirmed=False)


# ---- connecting ----------------------------------------------------------------------------------------------------------
async def public_group(bot, cid: int) -> bool:
    try:
        return bool(getattr(await bot.get_chat(cid), "username", None))
    except Exception:                    # noqa: BLE001 - unknown = not shown as public
        return False


async def connect(event, ctx: AppContext, cid: int, rid: int, origin: str, *, confirmed: bool) -> None:
    r = await get_repo(ctx, rid)
    g = await ctx.db.fetchone("SELECT * FROM groups WHERE chat_id=?", (cid,))
    if r is None or g is None:
        return await repos_screen(event, ctx)
    back = f"adm:ghr:{rid}:add" if origin == "r" else f"adm:ghg:{cid}:add"
    if r["private"] and not confirmed and await public_group(event.bot, cid):
        return await show(event, f"⚠️ <b>{esc(r['full_name'])}</b> خصوصی است ولی «{esc(g['title'])}» گروه عمومی است.\n"
                                 "عنوان PRها، Issueها، پیام کامیت‌ها و توضیحاتشان برای همه‌ی اعضای این گروه دیده می‌شود. "
                                 "وصل شود؟",
                          kb([ab("✅ بله، وصل شود", f"adm:ghn:{cid}:{rid}:{origin}:ok"), ab("↩️ نه", back)]))
    by = event.from_user.id
    sid = await create_sub(ctx, rid, cid, by)
    await ctx.audit(by, "github_sub", f"{r['full_name']} -> {cid}")
    await sub_screen(event, ctx, sid, origin)


@router.callback_query(F.data.regexp(r"^adm:ghn:-?\d+:\d+:[rg](:ok)?$"))
async def cb_connect(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    await connect(cb, ctx, int(parts[2]), int(parts[3]), parts[4], confirmed=len(parts) > 5)


# ---- all connections -------------------------------------------------------------------------------------------------------
@router.callback_query(F.data == "adm:ghl")
async def cb_all(cb: CallbackQuery, ctx: AppContext) -> None:
    subs = await ctx.db.fetchall("SELECT s.*, r.full_name, g.title FROM gh_subs s JOIN gh_repos r ON r.id=s.repo_id "
                                 "LEFT JOIN groups g ON g.chat_id=s.chat_id ORDER BY g.title, r.full_name")
    rows = [[ab(f"{'⚠️' if s['last_error'] else ONOFF[bool(s['enabled'])]} {s['title'] or s['chat_id']} ← "
                f"{s['full_name']}", f"adm:ghs:{s['id']}:a")] for s in subs[:80]]
    rows.append([ab("🔙 بازگشت", "adm:gh")])
    text = ("🔔 <b>همه‌ی اتصال‌ها</b>\nگروه ← ریپو · 🟢 فعال · ⚪️ خاموش · ⚠️ آخرین پیام فرستاده نشد" if subs else
            "🔔 <b>همه‌ی اتصال‌ها</b>\n<i>هنوز ریپویی به گروهی وصل نشده.</i> از صفحه‌ی ریپو یا صفحه‌ی گروه وصل کنید.")
    await show(cb, text, kb(*rows))


# ---- one connection ----------------------------------------------------------------------------------------------------------
def quiet_label(conf: dict) -> str:
    q = conf.get("quiet")
    return f"{q[0]} تا {q[1]}" if q else "خاموش"


async def sub_screen(event, ctx: AppContext, sid: int, origin: str) -> None:
    s = await get_sub(ctx, sid)
    if s is None:
        return await home_screen(event, ctx, await ctx.role_of(event.from_user.id))
    conf = conf_of(s)
    r = await get_repo(ctx, s["repo_id"])
    g = await ctx.db.fetchone("SELECT title, active FROM groups WHERE chat_id=?", (s["chat_id"],))
    title = (g["title"] if g else "") or str(s["chat_id"])
    lines = [f"🔔 <b>{esc(r['full_name'])}</b> ← <b>{esc(title)}</b>",
             f"🧵 تاپیک: {'#' + str(s['thread_id']) if s['thread_id'] else 'کل گروه'}",
             f"وضعیت: {'🟢 فعال' if s['enabled'] else '⚪️ خاموش'} · پیام‌های فرستاده‌شده: {s['sent_count']}"
             + (f" · آخرین: {ago(s['last_sent'])} پیش" if s["last_sent"] else ""),
             f"📣 رویدادها: {esc(events_summary(conf))}"]
    if g is None or not g["active"]:
        lines.append("⚪️ ربات الان در این گروه نیست؛ تا برگشتنش چیزی فرستاده نمی‌شود.")
    if r["last_error"]:
        lines.append(f"⚠️ ریپو آخرین بار بررسی نشد: {esc(r['last_error'])}")
    if s["last_error"]:
        lines.append(f"⚠️ <b>آخرین پیام فرستاده نشد.</b> پاسخ تلگرام: <code>{esc(s['last_error'])}</code>\n"
                     "<i>معمولاً یعنی ربات اجازه‌ی ارسال ندارد، تاپیک بسته یا حذف شده، یا متن قالب نادرستی دارد. "
                     "با اولین ارسال موفق پاک می‌شود.</i>")
    lines += ["", "<b>💬 حالت پیام</b> — رویدادهای بعدی یک PR یا Issue (مرج، بسته شدن…): ریپلای روی پیام اولش "
                  "(اعلان می‌دهد و دنبال کردنش آسان است) / ویرایش همان پیام (گروه خلوت می‌ماند، ولی اعلان نمی‌دهد) / پیام جدید.",
              "<b>🌙 ساعت سکوت</b> — پیام‌های این ساعت‌ها بی‌صدا فرستاده می‌شوند.",
              "<b>🧪 ارسال آزمایشی</b> — یک نمونه در گروه فرستاده و ۱۰ دقیقه بعد پاک می‌شود.",
              "<b>🚀 ارسال Release</b> — نسخه‌ای که در گروه اعلام نشده را دستی بفرستید."]
    b = f"adm:ghs:{sid}:{origin}"
    rows = [[ab(f"📣 رویدادها ({len(conf['events'])})", f"adm:ghe:{sid}:{origin}"),
             ab("🔎 فیلترها", f"adm:ghf:{sid}:{origin}")],
            [ab("✍️ متن پیام‌ها", f"adm:ghm:{sid}:{origin}"), ab("🧪 ارسال آزمایشی", f"{b}:test")],
            [ab(f"💬 حالت پیام: {MODE_FA[conf['mode']]}", f"{b}:mode")],
            [ab(f"🎨 شکل: {'✨ ریچ' if conf['rich'] else '📄 ساده'}", f"{b}:rich"),
             ab(f"🔘 دکمه‌ها: {ONOFF[conf['buttons']]}", f"{b}:buttons")],
            [ab(f"📌 سنجاق Release: {ONOFF[conf['pin_release']]}", f"{b}:pin"),
             ab("🚀 ارسال Release", f"adm:ghrl:{sid}:{origin}")],
            [ab(f"🌙 ساعت سکوت: {quiet_label(conf)}", f"{b}:quiet"),
             ab(f"🧵 تاپیک: {'#' + str(s['thread_id']) if s['thread_id'] else 'کل گروه'}", f"{b}:topic")],
            [ab("🟢 فعال" if s["enabled"] else "⚪️ خاموش", f"{b}:enabled"), ab("🗑 حذف اتصال", f"{b}:del")],
            [ab("🔙 بازگشت", back_of(s, origin))]]
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ghs:\d+:[arg]$"))
async def cb_sub(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, sid, origin = cb.data.split(":")
    await sub_screen(cb, ctx, int(sid), origin)


@router.callback_query(F.data.regexp(r"^adm:ghs:\d+:[arg]:(mode|rich|buttons|pin|enabled|test|quiet|topic|del|delok)$"))
async def cb_sub_action(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, sid, origin, action = cb.data.split(":")
    sid = int(sid)
    s = await get_sub(ctx, sid)
    if s is None:
        return await home_screen(cb, ctx, await ctx.role_of(cb.from_user.id))
    conf = conf_of(s)
    here = f"adm:ghs:{sid}:{origin}"
    if action == "mode":
        conf["mode"] = MODES[(MODES.index(conf["mode"]) + 1) % len(MODES)]
    elif action in ("rich", "buttons"):
        conf[action] = not conf[action]
    elif action == "pin":
        conf["pin_release"] = not conf["pin_release"]
    elif action == "enabled":
        await ctx.db.execute("UPDATE gh_subs SET enabled=? WHERE id=?", (0 if s["enabled"] else 1, sid))
    elif action == "quiet":
        return await ask(cb, state, "gh_quiet", "🌙 <b>ساعت سکوت</b>\nبازه را به شکل <code>23-8</code> بفرستید "
                         "(از ساعت ۲۳ تا ۸ صبح پیام‌ها بی‌صدا می‌آیند؛ به وقت منطقه‌ی زمانی ربات).\n"
                         "برای خاموش کردن، <code>0</code> بفرستید.", here, sid=sid, origin=origin)
    elif action == "topic":
        return await ask(cb, state, "gh_topic", "🧵 <b>تاپیک</b> (فقط گروه‌های دارای تاپیک)\n"
                         "لینک یک پیام از آن تاپیک را بفرستید (داخل تاپیک، روی یک پیام ← Copy Link)، یا شماره‌ی تاپیک را.\n"
                         "برای فرستادن در کل گروه (تاپیک General)، <code>0</code> بفرستید.", here, sid=sid, origin=origin)
    elif action == "test":
        key = next(iter(conf["events"]), "pr_opened")
        r = await get_repo(ctx, s["repo_id"])
        ok, err = await gh(ctx).send_event(cb.bot, s, conf, sample(ctx, key, r["full_name"]), test=True)
        await cb.answer("✅ نمونه در گروه فرستاده شد (۱۰ دقیقه بعد پاک می‌شود)." if ok else
                        f"⚠️ فرستاده نشد: {err[:150]}", show_alert=not ok)
        return await sub_screen(cb, ctx, sid, origin)
    elif action == "del":
        return await show(cb, "🗑 این اتصال حذف شود؟ دیگر رویدادهای این ریپو در این گروه اعلام نمی‌شود.",
                          kb([ab("✅ بله، حذف شود", f"{here}:delok"), ab("↩️ نه", here)]))
    elif action == "delok":
        await ctx.db.execute("DELETE FROM gh_subs WHERE id=?", (sid,))
        await ctx.audit(cb.from_user.id, "github_sub", f"remove {sid}")
        if origin == "r":
            return await repo_screen(cb, ctx, s["repo_id"])
        if origin == "g":
            return await group_screen(cb, ctx, s["chat_id"])
        return await cb_all(cb, ctx)
    if action in ("mode", "rich", "buttons", "pin"):
        await save_conf(ctx, sid, conf)
        if action == "rich" and conf["rich"] and not ctx.settings.get("group_rich", True):
            await cb.answer("⚠️ کلید «✨ اجازه‌ی پیام ریچ» در فهرست گروه‌ها خاموش است؛ تا روشنش نکنید ساده فرستاده می‌شود.",
                            show_alert=True)
    await ctx.audit(cb.from_user.id, "github_sub", f"{sid} {action}")
    await sub_screen(cb, ctx, sid, origin)


# ---- sending a release by hand (one that was missed) -----------------------------------------------------------------
@router.callback_query(F.data.regexp(r"^adm:ghrl:\d+:[arg](:\d+)?$"))
async def cb_releases(cb: CallbackQuery, ctx: AppContext) -> None:
    parts = cb.data.split(":")
    sid, origin = int(parts[2]), parts[3]
    s = await get_sub(ctx, sid)
    if s is None:
        return await home_screen(cb, ctx, await ctx.role_of(cb.from_user.id))
    r = await get_repo(ctx, s["repo_id"])
    back = f"adm:ghs:{sid}:{origin}"
    try:
        releases = await gh(ctx).recent_releases(r["full_name"])
    except GitHubError as e:
        return await show(cb, f"⚠️ {e.fa}", kb([ab("🔙 بازگشت", back)]))
    if len(parts) > 4:
        rel = next((x for x in releases if str(x.get("id")) == parts[4]), None)
        if rel is None:
            await cb.answer("این نسخه دیگر در فهرست نیست.", show_alert=True)
        else:
            repo = {"id": r["id"], "full": r["full_name"], "url": r["html_url"]}
            ok, err = await gh(ctx).send_event(cb.bot, s, conf_of(s), gh(ctx).release_event(repo, rel))
            await ctx.audit(cb.from_user.id, "github_sub", f"{sid} release {rel.get('tag_name')}")
            await cb.answer("✅ در گروه فرستاده شد." if ok else f"⚠️ فرستاده نشد: {err[:150]}", show_alert=not ok)
        return await sub_screen(cb, ctx, sid, origin)
    rows = [[ab(f"{'🧪' if x.get('prerelease') else '🚀'} {x.get('tag_name') or x.get('name')}"[:60],
                f"adm:ghrl:{sid}:{origin}:{x['id']}")] for x in releases]
    rows.append([ab("🔙 بازگشت", back)])
    await show(cb, "🚀 <b>ارسال Release</b>\nنسخه‌ای را که می‌خواهید در گروه اعلام شود انتخاب کنید." if releases else
               "🚀 این ریپو هنوز Releaseی ندارد.", kb(*rows))


@on_input("gh_quiet")
async def in_quiet(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    s = await get_sub(ctx, d["sid"])
    if s is None:
        return await home_screen(msg, ctx, await ctx.role_of(msg.from_user.id))
    raw = ascii_digits((msg.text or "").strip())
    conf = conf_of(s)
    nums = [int(x) for x in re.findall(r"\d+", raw)]
    if raw in ("0", ".") or not raw:
        conf["quiet"] = None
    elif len(nums) == 2 and all(0 <= n <= 24 for n in nums) and nums[0] % 24 != nums[1] % 24:
        conf["quiet"] = [nums[0] % 24, nums[1] % 24]
    else:
        await flash(msg, "⚠️ بازه را به شکل <code>23-8</code> بفرستید (دو ساعت متفاوت بین ۰ تا ۲۳).")
        return await sub_screen(msg, ctx, d["sid"], d["origin"])
    await save_conf(ctx, d["sid"], conf)
    await sub_screen(msg, ctx, d["sid"], d["origin"])


def parse_topic(text: str) -> int | None:
    """A topic id from a number or a message / topic link (t.me/c/<chat>/<topic>/<message> or t.me/<name>/<topic>/…)."""
    t = ascii_digits(text.strip())
    if t.isdecimal():
        return int(t)
    m = re.search(r"t\.me/(?:c/\d+|[A-Za-z0-9_]{4,})/(\d+)(?:/(\d+))?", t)
    if not m:
        return None
    return int(m.group(1))


@on_input("gh_topic")
async def in_topic(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    if await get_sub(ctx, d["sid"]) is None:
        return await home_screen(msg, ctx, await ctx.role_of(msg.from_user.id))
    topic = parse_topic(msg.text or "")
    if topic is None or topic > 2 ** 31:
        await flash(msg, "⚠️ لینک پیام داخل تاپیک یا شماره‌ی تاپیک را بفرستید (۰ = کل گروه).")
    else:
        await ctx.db.execute("UPDATE gh_subs SET thread_id=? WHERE id=?", (topic or None, d["sid"]))
    await sub_screen(msg, ctx, d["sid"], d["origin"])


# ---- events -----------------------------------------------------------------------------------------------------------------
async def events_screen(event, ctx: AppContext, sid: int, origin: str) -> None:
    s = await get_sub(ctx, sid)
    if s is None:
        return await home_screen(event, ctx, await ctx.role_of(event.from_user.id))
    conf = conf_of(s)
    base = f"adm:ghe:{sid}:{origin}"
    cells = [ab(f"{LEVEL_ICON[conf['events'].get(k)]} {e.label}", f"{base}:{k}", LEVEL_STYLE[conf["events"].get(k)])
             for k, e in EVENTS.items()]
    rows = [cells[i:i + 2] for i in range(0, len(cells), 2)]
    rows += [[ab("🔔 همه روشن", f"{base}:_all"), ab("⚪️ همه خاموش", f"{base}:_none")],
             [ab("🔙 بازگشت", f"adm:ghs:{sid}:{origin}")]]
    lines = ["📣 <b>رویدادها</b>", "هر لمس: ⚪️ خاموش ← 🔔 روشن ← 🔕 بی‌صدا (پیام می‌آید ولی صدای اعلان ندارد).", ""]
    lines += [f"• <b>{e.label}</b>: {e.help}" for e in EVENTS.values()]
    lines += ["", "<i>برانچ‌ها، لیبل‌ها، ربات‌ها و پیش‌نویس‌ها در «🔎 فیلترها» تنظیم می‌شوند.</i>"]
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ghe:\d+:[arg]$"))
async def cb_events(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, sid, origin = cb.data.split(":")
    await events_screen(cb, ctx, int(sid), origin)


@router.callback_query(F.data.regexp(r"^adm:ghe:\d+:[arg]:\w+$"))
async def cb_event(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, sid, origin, key = cb.data.split(":")
    sid = int(sid)
    s = await get_sub(ctx, sid)
    if s is None:
        return await home_screen(cb, ctx, await ctx.role_of(cb.from_user.id))
    conf = conf_of(s)
    if key == "_all":
        conf["events"] = {k: conf["events"].get(k, "on") for k in EVENTS}
    elif key == "_none":
        conf["events"] = {}
    elif key in EVENTS:
        level = NEXT_LEVEL[conf["events"].get(key)]
        if level is None:
            conf["events"].pop(key, None)
        else:
            conf["events"][key] = level
    await save_conf(ctx, sid, conf)
    await ctx.audit(cb.from_user.id, "github_sub", f"{sid} events={','.join(conf['events'])}")
    await events_screen(cb, ctx, sid, origin)


# ---- filters ------------------------------------------------------------------------------------------------------------------
FILTER_TOGGLES = {"bots": "ignore_bots", "drafts": "skip_drafts", "prpush": "skip_pr_push"}
PRERELEASE_FA = {True: "همه (پایدار و پیش‌انتشار)", False: "فقط نسخه‌های پایدار", "only": "فقط پیش‌انتشار (dev / beta)"}
PRERELEASE_NEXT = {True: False, False: "only", "only": True}
LIST_FIELDS = {
    "branches": ("🌿 برانچ‌ها", "نام برانچ‌ها را بفرستید؛ چند مورد را با ویرگول یا خط جدا کنید. <code>*</code> یعنی هر چیزی، "
                 "مثلاً <code>main، release/*</code>.\nبرای برگشت به پیش‌فرض (فقط برانچ اصلی)، یک نقطه «.» بفرستید."),
    "labels": ("🏷 لیبل‌ها", "لیبل‌ها را بفرستید؛ چند مورد را با ویرگول جدا کنید. لیبلی که با <code>!</code> شروع شود یعنی "
               "«هرگز با این لیبل»، مثلاً <code>bug، feature، !wip</code>.\nبرای حذف فیلتر، یک نقطه «.» بفرستید."),
    "people": ("🙈 افراد نادیده", "یوزرنیم گیت‌هاب کسانی که کارهایشان اعلام نشود را بفرستید؛ چند مورد را با ویرگول جدا کنید.\n"
               "برای حذف فیلتر، یک نقطه «.» بفرستید."),
}
LIST_KEY = {"branches": "branches", "labels": "labels", "people": "ignore_people"}


async def filters_screen(event, ctx: AppContext, sid: int, origin: str) -> None:
    s = await get_sub(ctx, sid)
    if s is None:
        return await home_screen(event, ctx, await ctx.role_of(event.from_user.id))
    conf = conf_of(s)
    r = await get_repo(ctx, s["repo_id"])
    base = f"adm:ghf:{sid}:{origin}"
    branches = "، ".join(conf["branches"]) if conf["branches"] else f"پیش‌فرض ({r['default_branch']})"
    rows = [[ab(f"🌿 برانچ‌ها: {branches}"[:60], f"{base}:branches")],
            [ab(f"🏷 لیبل‌ها: {'، '.join(conf['labels']) or 'همه'}"[:60], f"{base}:labels")],
            [ab(f"🤖 کارهای ربات‌ها: {'اعلام نشود' if conf['ignore_bots'] else 'اعلام شود'}", f"{base}:bots")],
            [ab(f"🙈 افراد نادیده: {'، '.join(conf['ignore_people']) or 'ندارد'}"[:60], f"{base}:people")],
            [ab(f"📝 PR پیش‌نویس: {'وقتی آماده‌ی بررسی شد' if conf['skip_drafts'] else 'همان موقع'}", f"{base}:drafts")],
            [ab(f"🚀 Releaseها: {PRERELEASE_FA.get(conf['prerelease'], PRERELEASE_FA[True])}", f"{base}:pre")],
            [ab(f"🔀 Push حاصل از مرج PR: {'اعلام نشود' if conf['skip_pr_push'] else 'اعلام شود'}", f"{base}:prpush")],
            [ab("🔙 بازگشت", f"adm:ghs:{sid}:{origin}")]]
    text = ("🔎 <b>فیلترها</b> — فقط رویدادهایی که از این فیلترها رد شوند اعلام می‌شوند.\n\n"
            "• <b>🌿 برانچ‌ها</b>: Push و CI فقط روی این برانچ‌ها (پیش‌فرض: فقط برانچ اصلی). برای PRها یعنی برانچ مقصد "
            "(پیش‌فرض: همه).\n"
            "• <b>🏷 لیبل‌ها</b>: PR و Issue فقط با این لیبل‌ها؛ <code>!wip</code> یعنی هرگز با این لیبل.\n"
            "• <b>🤖 ربات‌ها</b>: کارهای dependabot، renovate و ربات‌های دیگر (Releaseی که CI مثل github-actions منتشر "
            "می‌کند همیشه اعلام می‌شود).\n"
            "• <b>🚀 Releaseها</b>: همه، فقط نسخه‌های پایدار، یا فقط پیش‌انتشارها (مثلاً یک گروه جدا برای نسخه‌های dev). "
            "پیش‌انتشاری که بعداً پایدار شود دوباره اعلام می‌شود.\n"
            "• <b>📝 PR پیش‌نویس</b>: PR پیش‌نویس (Draft) همان موقع اعلام شود یا وقتی آماده‌ی بررسی شد.\n"
            "• <b>🔀 Push حاصل از مرج PR</b>: کامیت‌هایی که با مرج یک PR آمده‌اند (خود PR جدا اعلام می‌شود).")
    await show(event, text, kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ghf:\d+:[arg]$"))
async def cb_filters(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, sid, origin = cb.data.split(":")
    await filters_screen(cb, ctx, int(sid), origin)


@router.callback_query(F.data.regexp(r"^adm:ghf:\d+:[arg]:(bots|drafts|pre|prpush|branches|labels|people)$"))
async def cb_filter(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    _, _, sid, origin, field = cb.data.split(":")
    sid = int(sid)
    s = await get_sub(ctx, sid)
    if s is None:
        return await home_screen(cb, ctx, await ctx.role_of(cb.from_user.id))
    conf = conf_of(s)
    if field in LIST_FIELDS:
        title, hint = LIST_FIELDS[field]
        current = "، ".join(conf[LIST_KEY[field]])
        return await ask(cb, state, "gh_filter", f"{title}\n{hint}", f"adm:ghf:{sid}:{origin}",
                         current=esc(current) if current else None, sid=sid, origin=origin, field=field)
    if field == "pre":
        key = "prerelease"
        conf[key] = PRERELEASE_NEXT.get(conf[key], False)
    else:
        key = FILTER_TOGGLES[field]
        conf[key] = not conf[key]
    await save_conf(ctx, sid, conf)
    await ctx.audit(cb.from_user.id, "github_sub", f"{sid} {key}={conf[key]}")
    await filters_screen(cb, ctx, sid, origin)


def split_list(text: str) -> list[str]:
    return list(dict.fromkeys(w.strip() for w in re.split(r"[,،\n]+", text or "") if w.strip()))


@on_input("gh_filter")
async def in_filter(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    s = await get_sub(ctx, d["sid"])
    if s is None:
        return await home_screen(msg, ctx, await ctx.role_of(msg.from_user.id))
    conf = conf_of(s)
    raw = plain(msg.text or "").strip()
    values = [] if raw == "." else split_list(raw)
    if d["field"] == "people":
        values = [v.lstrip("@") for v in values]
    bad = [v for v in values if len(v) > 100 or (d["field"] != "labels" and " " in v)]
    if bad or len(values) > 30:
        await flash(msg, "⚠️ مقدار نامعتبر است (هر مورد بدون فاصله، حداکثر ۳۰ مورد).")
    else:
        conf[LIST_KEY[d["field"]]] = values
        await save_conf(ctx, d["sid"], conf)
        await ctx.audit(msg.from_user.id, "github_sub", f"{d['sid']} {d['field']}={','.join(values)}")
    await filters_screen(msg, ctx, d["sid"], d["origin"])


# ---- texts of one connection -----------------------------------------------------------------------------------------
async def texts_screen(event, ctx: AppContext, sid: int, origin: str) -> None:
    s = await get_sub(ctx, sid)
    if s is None:
        return await home_screen(event, ctx, await ctx.role_of(event.from_user.id))
    conf = conf_of(s)
    base = f"adm:ghm:{sid}:{origin}"
    rows = [[ab(f"{'✏️ ' if k in conf['tpl'] else ''}{'🔔' if k in conf['events'] else '⚪️'} {e.label}", f"{base}:{k}")]
            for k, e in EVENTS.items()]
    rows.append([ab("🔙 بازگشت", f"adm:ghs:{sid}:{origin}")])
    await show(event, "✍️ <b>متن پیام‌ها در این گروه</b>\n"
                      "هر رویداد متن پیش‌فرضی دارد که همه‌ی گروه‌ها از آن استفاده می‌کنند (🐙 گیت‌هاب ← ✍️ متن‌ها و دکمه‌های "
                      "پیش‌فرض). اینجا می‌توانید برای همین گروه متن جداگانه بنویسید.\n"
                      "✏️ = متن اختصاصی این گروه · 🔔 روشن · ⚪️ خاموش", kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ghm:\d+:[arg]$"))
async def cb_texts(cb: CallbackQuery, ctx: AppContext) -> None:
    _, _, sid, origin = cb.data.split(":")
    await texts_screen(cb, ctx, int(sid), origin)


async def text_screen(event, ctx: AppContext, sid: int, origin: str, key: str) -> None:
    s = await get_sub(ctx, sid)
    if s is None or key not in EVENTS:
        return await home_screen(event, ctx, await ctx.role_of(event.from_user.id))
    conf = conf_of(s)
    r = await get_repo(ctx, s["repo_id"])
    own = key in conf["tpl"]
    shown = render_text(template_of(ctx, key, conf), values_of(sample(ctx, key, r["full_name"])))
    lines = [f"✍️ <b>{EVENTS[key].label}</b>",
             "این گروه: " + ("<b>متن اختصاصی</b>" if own else "متن پیش‌فرض (مشترک همه‌ی گروه‌ها)"), "",
             "شورت‌کدها (با لمس کپی می‌شوند):", var_lines(VARS[key]),
             "<i>خطی که شورت‌کدش مقداری ندارد (مثلاً لیبل وقتی لیبلی نیست) خودش حذف می‌شود.</i>", "",
             "نمونه با داده‌ی آزمایشی:", "──────────", preview(shown, 1800), "──────────"]
    base = f"adm:ghm:{sid}:{origin}:{key}"
    rows = [[ab("✏️ متن این گروه", f"{base}:edit"), ab("👁 پیش‌نمایش", f"{base}:pv")]]
    if own:
        rows.append([ab("♻️ برگشت به متن پیش‌فرض", f"{base}:reset")])
    rows.append([ab("🔙 بازگشت", f"adm:ghm:{sid}:{origin}")])
    await show(event, "\n".join(lines), kb(*rows))


@router.callback_query(F.data.regexp(r"^adm:ghm:\d+:[arg]:\w+(:(edit|pv|reset))?$"))
async def cb_text(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    sid, origin, key = int(parts[2]), parts[3], parts[4]
    action = parts[5] if len(parts) > 5 else ""
    s = await get_sub(ctx, sid)
    if s is None or key not in EVENTS:
        return await home_screen(cb, ctx, await ctx.role_of(cb.from_user.id))
    conf = conf_of(s)
    here = f"adm:ghm:{sid}:{origin}:{key}"
    if action == "edit":
        return await ask(cb, state, "gh_tpl", f"✏️ <b>{EVENTS[key].label}</b> — متن این گروه\n\n"
                         "شورت‌کدها (با لمس کپی می‌شوند و داخل متن کار می‌کنند):\n" + var_lines(VARS[key]) +
                         "\n\nمتن جدید را بفرستید. <i>بولد، لینک و ایموجی پریمیوم حفظ می‌شود.</i>\n"
                         "<i>در شکل ریچ، خط اول تیتر پیام می‌شود.</i>\n\n"
                         "👇 متن فعلی در پیام زیر است: آن را کپی و ویرایش کنید.", here,
                         current=template_of(ctx, key, conf), sid=sid, origin=origin, key=key)
    if action == "reset":
        conf["tpl"].pop(key, None)
        await save_conf(ctx, sid, conf)
        await ctx.audit(cb.from_user.id, "github_sub", f"{sid} text {key}=default")
    elif action == "pv":
        r = await get_repo(ctx, s["repo_id"])
        c = gh(ctx).content(conf, sample(ctx, key, r["full_name"]))
        sent = await deliver(cb.bot, ctx, cb.from_user.id, c)
        if getattr(sent, "message_id", None):
            await ctx.cleaner.track(cb.from_user.id, sent.message_id, "notice", 600)
    await text_screen(cb, ctx, sid, origin, key)


@on_input("gh_tpl")
async def in_tpl(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    s = await get_sub(ctx, d["sid"])
    if s is None:
        return await home_screen(msg, ctx, await ctx.role_of(msg.from_user.id))
    here = f"adm:ghm:{d['sid']}:{d['origin']}:{d['key']}"
    if not (msg.text or "").strip():
        await flash(msg, "⚠️ فقط متن (بدون عکس) بفرستید.")
        return await text_screen(msg, ctx, d["sid"], d["origin"], d["key"])
    value = normalize_vars(typed_html(msg)).strip()
    if (problem := length_problem(value)):
        return await ask(msg, state, "gh_tpl", problem, here, sid=d["sid"], origin=d["origin"], key=d["key"])
    conf = conf_of(s)
    conf["tpl"][d["key"]] = value
    await save_conf(ctx, d["sid"], conf)
    await ctx.audit(msg.from_user.id, "github_sub", f"{d['sid']} text {d['key']}")
    bad = unknown_vars(value, VARS[d["key"]])
    if bad:
        await flash(msg, "⚠️ این شورت‌کدها شناخته نشدند و همان‌طور نمایش داده می‌شوند: "
                    + "، ".join(f"<code>{{{esc(b)}}}</code>" for b in bad), seconds=30)
    else:
        await flash(msg, "✅ ذخیره شد.", seconds=5)
    await text_screen(msg, ctx, d["sid"], d["origin"], d["key"])


# ---- people: GitHub login -> Telegram @username ----------------------------------------------------------------------------
async def people_screen(event, ctx: AppContext) -> None:
    people = ctx.settings.get("gh_people") or {}
    items = sorted(people.items())
    rows = [[ab(f"❌ {login} → {tg}", f"adm:ghp:x:{i}:{tag(login)}")] for i, (login, tg) in enumerate(items)]
    rows = paged(rows, "adm:ghp", stay=True)
    rows += [[ab("➕ افزودن", "adm:ghp:add")], [ab("🔙 بازگشت", "adm:gh")]]
    await show(event, "👤 <b>نام‌ها</b>\n"
                      "یوزرنیم گیت‌هاب هر نفر را به یوزرنیم تلگرامش وصل کنید تا در پیام‌ها (سازنده، مرج‌کننده، نویسنده‌ی "
                      "کامیت…) به‌جای لینک گیت‌هاب، <code>@یوزرنیم</code> تلگرامش بیاید و منشن شود.\n\n"
                      + (f"{len(items)} نفر؛ برای حذف روی هر کدام بزنید." if items else "<i>(خالی)</i>"), kb(*rows))


@router.callback_query(F.data == "adm:ghp")
async def cb_people(cb: CallbackQuery, ctx: AppContext) -> None:
    await people_screen(cb, ctx)


@router.callback_query(F.data.regexp(r"^adm:ghp:(add|x:\d+(:\w+)?)$"))
async def cb_people_action(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    parts = cb.data.split(":")
    if parts[2] == "add":
        return await ask(cb, state, "gh_people", "👤 هر نفر را در یک خط بفرستید: یوزرنیم گیت‌هاب، فاصله، یوزرنیم تلگرام.\n"
                         "مثال:\n<code>octocat @ali</code>\n<code>monalisa @sara</code>", "adm:ghp")
    people = ctx.settings.get("gh_people") or {}
    items = sorted(people.items())
    i = int(parts[3])
    if i < len(items) and (len(parts) < 5 or parts[4] == tag(items[i][0])):
        people.pop(items[i][0], None)
        await ctx.settings.set("gh_people", people)
        await ctx.audit(cb.from_user.id, "github_people", f"-{items[i][0]}")
    await people_screen(cb, ctx)


@on_input("gh_people")
async def in_people(msg: Message, ctx: AppContext, d: dict, state: FSMContext) -> None:
    people = ctx.settings.get("gh_people") or {}
    added, bad = 0, 0
    for line in plain(msg.text or "").splitlines():
        m = re.fullmatch(r"\s*@?([A-Za-z0-9-]{1,39})\s+@?([A-Za-z0-9_]{4,32})\s*", line)
        if not line.strip():
            continue
        if not m:
            bad += 1
            continue
        people[m.group(1).lower()] = "@" + m.group(2)
        added += 1
    if added:
        await ctx.settings.set("gh_people", dict(list(people.items())[-300:]))
        await ctx.audit(msg.from_user.id, "github_people", f"+{added}")
    await flash(msg, (f"✅ {added} نفر ثبت شد." if added else "⚠️ چیزی ثبت نشد.")
                + (f" ({bad} خط قالب درستی نداشت: <code>github_user @telegram_user</code>)" if bad else ""), seconds=8)
    await people_screen(msg, ctx)

