"""AI knowledge & group features: notes (/teach, panel, tickets), reactions, auto-answer, hand-off, per-group docs,
escalation, answer cache, embeddings, background sync, READ_FILE guard, evaluations and the new panel screens."""
from __future__ import annotations

import time
from datetime import datetime

from aiogram.types import Chat, MessageReactionUpdated, ReactionTypeEmoji, Update, User

from conftest import OWNER
from test_ai import FakeAnthropicHub, _connect_claude, _seed_doc_section
from test_groups import ADMIN, GROUP, MEMBER, calls, gmsg, say, setup_group

from mcmanagerbot.ai import answer as ai_answer, brief, docs, evals, providers, repo as local_repo, vectors
from mcmanagerbot.group import ai as group_ai
from mcmanagerbot.group.common import groups
from mcmanagerbot.handlers.admin import ai_ui, tickets_ui


async def _ready(h, monkeypatch, hub=None):
    await setup_group(h)
    hub = hub or FakeAnthropicHub()
    _, m = await _connect_claude(h, monkeypatch, hub)
    await h.ctx.settings.set("ai_main", m["id"])
    await h.ctx.settings.set("ai_on", True)
    await groups(h.ctx).set(GROUP, ai_on=True, ai_cooldown=0)
    return hub, m


def _texts(h):
    return [d.get("text", "") for n, d in h.session.calls if n in ("SendMessage", "EditMessageText")]


# ---- notes -----------------------------------------------------------------------------------------------------------
async def test_panel_note_is_indexed_first_and_removed(h, monkeypatch):
    await _ready(h, monkeypatch)
    await h.press("adm:ai:nt:add", uid=OWNER)
    await h.say("زبان ربات را چطور عوض کنم؟", uid=OWNER)
    await h.say("از دستور /lang استفاده کنید.", uid=OWNER)
    n = await h.ctx.db.fetchone("SELECT * FROM ai_notes")
    assert n and n["origin"] == "panel" and n["source"] == ""
    sec = await h.ctx.ai_db.fetchone("SELECT * FROM ai_sections WHERE path=?", (f"note:{n['id']}",))
    assert sec and "/lang" in sec["body"]

    await _seed_doc_section(h, title="زبان", body="زبان ربات در تنظیمات است.")
    secs, _ = await docs.retrieve_sections(h.ctx, "زبان ربات را چطور عوض کنم")
    assert secs[0]["path"].startswith("note:")

    await h.press(f"adm:ai:ntd:{n['id']}:ok", uid=OWNER)
    assert await h.ctx.db.fetchone("SELECT 1 FROM ai_notes") is None
    assert await h.ctx.ai_db.fetchone("SELECT 1 FROM ai_sections WHERE path LIKE 'note:%'") is None


async def test_teach_in_group_saves_note_from_logged_question(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    hub.response_text = "نمی‌دونم دقیق"
    await say(h, MEMBER, "/ask چطور بکاپ بگیرم؟")
    ans = await h.ctx.db.fetchone("SELECT message_id FROM ai_answers WHERE chat_id=?", (GROUP,))
    log = await h.ctx.db.fetchone("SELECT * FROM ai_log WHERE chat_id=?", (GROUP,))
    assert log["message_id"] == ans["message_id"] and log["question"] == "چطور بکاپ بگیرم؟"

    bot_msg = gmsg(h.bot.id, "نمی‌دونم دقیق").model_copy(update={
        "message_id": ans["message_id"], "from_user": User(id=h.bot.id, is_bot=True, first_name="bot")})
    await say(h, ADMIN, "/teach از دستور /backup استفاده کنید", reply_to=bot_msg)
    n = await h.ctx.db.fetchone("SELECT * FROM ai_notes")
    assert n["question"] == "چطور بکاپ بگیرم؟" and "/backup" in n["answer"] and n["origin"] == "teach"

    # members can't teach
    await say(h, MEMBER, "/teach جواب غلط", reply_to=bot_msg)
    assert (await h.ctx.db.fetchone("SELECT COUNT(*) AS n FROM ai_notes"))["n"] == 1


async def test_ticket_conversation_becomes_note(h):
    now = int(time.time())
    tid = await h.ctx.db.execute("INSERT INTO tickets(user_id, kind, created_at, updated_at) VALUES(?,?,?,?)",
                                 (555, "pm", now, now))
    for sender, body in (("user", "چطور ربات را آپدیت کنم؟"), ("note", "داخلی"), ("admin", "با git pull.")):
        await h.ctx.db.execute(
            "INSERT INTO ticket_msgs(ticket_id, sender, chat_id, message_id, preview, created_at, body) "
            "VALUES(?,?,?,?,?,?,?)", (tid, sender, 1, 1, body[:10], now, body))
    q, a = await tickets_ui.faq_of(h.ctx, tid)
    assert q == "چطور ربات را آپدیت کنم؟" and a == "با git pull."

    await h.press(f"tka:fq:{tid}", uid=OWNER)
    assert any("افزودن به دانش" in t for t in _texts(h))
    await h.press(f"tka:fqok:{tid}", uid=OWNER)
    n = await h.ctx.db.fetchone("SELECT * FROM ai_notes")
    assert n and n["origin"] == f"ticket:{tid}" and n["answer"] == "با git pull."


# ---- reactions / log -------------------------------------------------------------------------------------------------
async def test_reactions_count_as_feedback_and_show_in_log(h, monkeypatch):
    await _ready(h, monkeypatch)
    await say(h, MEMBER, "/ask چطور نصب کنم؟")
    log = await h.ctx.db.fetchone("SELECT * FROM ai_log")

    def react(new, old):
        ev = MessageReactionUpdated(
            chat=Chat(id=GROUP, type="supergroup"), message_id=log["message_id"], date=datetime.now(),
            user=User(id=MEMBER, is_bot=False, first_name="m"),
            old_reaction=[ReactionTypeEmoji(emoji=e) for e in old],
            new_reaction=[ReactionTypeEmoji(emoji=e) for e in new])
        return h.dp.feed_update(h.bot, Update(update_id=int(time.time() * 1000) % 10**9, message_reaction=ev))

    await react(["👎"], [])
    row = await h.ctx.db.fetchone("SELECT up, down FROM ai_log WHERE id=?", (log["id"],))
    assert (row["up"], row["down"]) == (0, 1)
    await react(["👍"], ["👎"])
    row = await h.ctx.db.fetchone("SELECT up, down FROM ai_log WHERE id=?", (log["id"],))
    assert (row["up"], row["down"]) == (1, 0)

    await h.press("adm:ai:lg", uid=OWNER)
    await h.press(f"adm:ai:lgi:{log['id']}:a0", uid=OWNER)
    assert any("چطور نصب کنم؟" in t for t in _texts(h))
    await h.press(f"adm:ai:lgn:{log['id']}", uid=OWNER)
    await h.say("با pip install نصب کنید.", uid=OWNER)
    n = await h.ctx.db.fetchone("SELECT * FROM ai_notes")
    assert n["origin"] == f"log:{log['id']}" and n["question"] == "چطور نصب کنم؟"


# ---- auto-answer & hand-off --------------------------------------------------------------------------------------
async def test_auto_answer_unanswered_question(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    sid = await _seed_doc_section(h)
    hub.response_text = f"با pip نصب کنید.\nSOURCES: {sid}"
    await groups(h.ctx).set(GROUP, ai_auto=120)

    q = await say(h, MEMBER, "کسی می‌دونه چطور ربات را نصب کنم؟")
    assert (GROUP, q.message_id) in group_ai.PENDING
    await group_ai.answer_unanswered(h.bot, h.ctx, now_m=time.monotonic() + 10)
    assert not hub.requests                              # not yet
    await group_ai.answer_unanswered(h.bot, h.ctx, now_m=time.monotonic() + 200)
    assert len(hub.requests) == 1 and not group_ai.PENDING

    # a reply from someone else cancels the wait
    q2 = await say(h, MEMBER, "کسی می‌دونه چطور بکاپ بگیرم از ربات؟")
    await say(h, ADMIN, "از منوی تنظیمات", reply_to=q2)
    assert (GROUP, q2.message_id) not in group_ai.PENDING

    # not found -> stays quiet
    hub.response_text = "NOT_FOUND"
    await say(h, MEMBER, "کسی می‌دونه چرا هوا امروز ابریه واقعا؟")
    n_sent = len(calls(h, "SendRichMessage")) + len(calls(h, "SendMessage"))
    await group_ai.answer_unanswered(h.bot, h.ctx, now_m=time.monotonic() + 200)
    assert len(calls(h, "SendRichMessage")) + len(calls(h, "SendMessage")) == n_sent


async def test_support_handoff_carries_question(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    hub.response_text = "NOT_FOUND"
    await say(h, MEMBER, "/ask سؤال خیلی خاص من")
    row = await h.ctx.db.fetchone("SELECT * FROM ai_handoff")
    assert row and row["question"] == "سؤال خیلی خاص من" and row["user_id"] == MEMBER
    h.session.calls.clear()
    await h.say(f"/start aiq{row['id']}", uid=MEMBER)
    assert any("سؤال خیلی خاص من" in t for t in _texts(h))
    # someone else's link shows nothing
    h.session.calls.clear()
    await h.say(f"/start aiq{row['id']}", uid=ADMIN)
    assert not any("سؤال خیلی خاص من" in t for t in _texts(h))


# ---- per-group source --------------------------------------------------------------------------------------------
async def test_group_own_docs_source_and_isolation(h, monkeypatch):
    await _ready(h, monkeypatch)
    src = docs.group_source(GROUP)
    await _seed_doc_section(h, title="سراسری", body="global install text")
    await h.ctx.ai_db.execute(
        "INSERT INTO ai_sections(path, blob_sha, anchor, title, body, url, tokens, source) VALUES(?,?,?,?,?,?,?,?)",
        ("README.md", "x", "", "گروهی", "group install text", "", 5, src))
    await docs.ensure_fts(h.ctx.ai_db)
    await docs._rebuild_fts(h.ctx.ai_db)
    assert docs.answer_source(h.ctx, GROUP) == ""          # not configured yet

    await docs.set_cfg(h.ctx, src, {**docs.DEFAULT_CFG, "repo": "acme/other"})
    await docs.set_state(h.ctx, src, {**docs.DEFAULT_STATE, "sections": 1})
    assert docs.answer_source(h.ctx, GROUP) == src
    assert src in docs.sources(h.ctx)
    got = await docs.search_sections(h.ctx, "install text", source=src, semantic=False)
    assert [s["title"] for s in got] == ["گروهی"]
    got = await docs.search_sections(h.ctx, "install text", source="", semantic=False)
    assert [s["title"] for s in got] == ["سراسری"]

    # panel screen for the group's docs
    await h.press(f"adm:ai:kbg:{GROUP}", uid=OWNER)
    assert any("داکیومنت اختصاصی گروه" in t for t in _texts(h))
    await h.press(f"adm:ai:kbg:{GROUP}:exc", uid=OWNER)
    await h.say("examples/*\n*.lock", uid=OWNER)
    assert docs.get_cfg(h.ctx, src)["exclude"] == ["examples/*", "*.lock"]
    assert docs.get_cfg(h.ctx, "").get("exclude") in (None, [])


# ---- escalation & cache ------------------------------------------------------------------------------------------
async def test_escalation_to_strong_model_and_answer_cache(h, monkeypatch):
    hub, m = await _ready(h, monkeypatch)
    strong = await h.ctx.db.fetchone("SELECT * FROM ai_models WHERE model='claude-opus-5-5'")
    await h.ctx.settings.set("ai_strong", strong["id"])
    sid = await _seed_doc_section(h)

    answers = iter(["NOT_FOUND", f"با pip نصب کنید.\nSOURCES: {sid}"])

    orig = hub.factory

    def factory(**kw):
        client = orig(**kw)
        create = client.messages.create

        async def _create(**ckw):
            hub.response_text = next(answers)
            return await create(**ckw)
        client.messages.create = _create
        return client
    monkeypatch.setattr(providers, "ANTHROPIC_CLIENT", factory)
    providers._ANTHROPIC_CLIENTS.clear()

    res = await ai_answer.answer(h.bot, h.ctx, chat_id=GROUP, user_id=MEMBER, question="نصب چطوره؟")
    assert res.found and res.escalated
    assert [r["model"] for r in hub.requests] == ["claude-haiku-5-5", "claude-opus-5-5"]

    res2 = await ai_answer.answer(h.bot, h.ctx, chat_id=GROUP, user_id=MEMBER, question="  نصب چطوره ؟ ")
    assert res2.cached and res2.found and len(hub.requests) == 2

    # a new index version (notes changed) drops the cache
    await docs.add_note(h.ctx, source="", question="x", answer="y", origin="panel", created_by=OWNER)
    assert await h.ctx.ai_db.fetchone("SELECT 1 FROM ai_cache") is None


# ---- embeddings --------------------------------------------------------------------------------------------------
async def test_embeddings_refresh_and_semantic_search(h, monkeypatch):
    await setup_group(h)

    async def transport(method, url, headers, body, timeout):
        if url.endswith("/models"):
            return providers.HttpResponse(200, {"data": [{"id": "text-embedding-3-small"}]})
        assert url.endswith("/embeddings")
        vecs = [[1.0, 0.0] if ("backup" in t or "بکاپ" in t) else [0.0, 1.0] for t in body["input"]]
        return providers.HttpResponse(200, {"data": [{"index": i, "embedding": v} for i, v in enumerate(vecs)],
                                            "usage": {"prompt_tokens": 10}})
    monkeypatch.setattr(providers, "TRANSPORT", transport)
    await h.press("adm:ai:cn:new:openai", uid=OWNER)
    await h.say("sk-openai-1111", uid=OWNER)
    em = await h.ctx.db.fetchone("SELECT * FROM ai_models WHERE model='text-embedding-3-small'")
    await h.press(f"adm:ai:pk:e:{em['id']}", uid=OWNER)
    await docs.wait_syncs()
    assert h.ctx.settings.get("ai_embed") == em["id"] and vectors.enabled(h.ctx)

    a = await _seed_doc_section(h, title="Backup", body="run_backup writes a zip")
    await _seed_doc_section(h, title="Install", body="pip install")
    assert await vectors.refresh(h.ctx, "") == ""
    assert (await h.ctx.ai_db.fetchone("SELECT COUNT(*) AS n FROM ai_vectors"))["n"] == 2
    hits = await vectors.search(h.ctx, "چطور بکاپ بگیرم", "", 1)
    assert hits[0][0] == a

    await h.press("adm:ai:pk:e:0", uid=OWNER)
    assert not vectors.enabled(h.ctx)
    assert await h.ctx.ai_db.fetchone("SELECT 1 FROM ai_vectors") is None


# ---- background sync ---------------------------------------------------------------------------------------------
async def test_background_sync_runs_once_and_reports(h, monkeypatch):
    done: list[dict] = []
    started = []

    async def fake_sync(ctx, *, force=False, source=""):
        started.append(source)
        return {"files": 3, "sections": 7}
    monkeypatch.setattr(docs, "sync_docs", fake_sync)

    async def on_done(st):
        done.append(st)
    assert docs.start_sync(h.ctx, "", force=True, on_done=on_done)
    assert not docs.start_sync(h.ctx, "", force=True)            # already running
    await docs.wait_syncs()
    assert started == [""] and done == [{"files": 3, "sections": 7}]
    assert not docs.is_running(h.ctx, "")

    await h.ctx.settings.set("ai_docs", {**docs.DEFAULT_CFG, "repo": "acme/x"})
    h.session.calls.clear()
    await h.press("adm:ai:kb:sync", uid=OWNER)
    await docs.wait_syncs()
    assert any("ایندکس داکیومنت تمام شد" in t for t in _texts(h))


# ---- READ_FILE guard / excludes / SSRF ---------------------------------------------------------------------------
async def test_read_guard_excludes_and_ssrf():
    assert not local_repo.readable(".env")
    assert not local_repo.readable("config/secrets.py")
    assert not local_repo.readable("deploy/server.pem")
    assert not local_repo.readable("tests/test_bot.py")
    assert local_repo.readable("app/password_reset.py")
    assert local_repo.readable("app/tokenizer.py")
    ex = local_repo.excludes_of({"exclude": ["examples", "*.lock"]})
    assert local_repo.matches_any("examples/a/b.py", ex)
    assert local_repo.matches_any("pkg/examples/x.md", ex)
    assert local_repo.matches_any("poetry.lock", ex)
    assert local_repo.matches_any("tests/test_x.py", ex)          # built-in exclusions stay
    assert not local_repo.matches_any("src/example.py", ex)
    assert not await docs.host_is_public("localhost")
    assert not await docs.host_is_public("127.0.0.1")
    assert not await docs.host_is_public("10.1.2.3")


# ---- evaluations & panel -----------------------------------------------------------------------------------------
async def test_evaluations_run_and_screens(h, monkeypatch):
    hub, m = await _ready(h, monkeypatch)
    hub.response_text = "از دستور /backup استفاده کنید."
    await h.press("adm:ai:ev:add", uid=OWNER)
    await h.say("چطور بکاپ بگیرم؟ | /backup", uid=OWNER)
    await h.press("adm:ai:ev:add", uid=OWNER)
    await h.say("چطور زبان را عوض کنم؟ | /lang", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT COUNT(*) AS n FROM ai_evals"))["n"] == 2

    out = await evals.run(h.bot, h.ctx, OWNER)
    assert out["n"] == 2 and out["models"][0]["passed"] == 1
    assert await h.ctx.db.fetchone("SELECT 1 FROM ai_log") is None        # evaluations are not logged
    h.session.calls.clear()
    await h.press("adm:ai:ev", uid=OWNER)
    assert any("1/2" in t for t in _texts(h))


async def test_switch_screen_roles_and_reset_clears_them(h, monkeypatch):
    hub, m = await _ready(h, monkeypatch)
    strong = await h.ctx.db.fetchone("SELECT * FROM ai_models WHERE model='claude-opus-5-5'")
    await h.press("adm:ai:sw", uid=OWNER)
    await h.press(f"adm:ai:pk:s:{strong['id']}", uid=OWNER)
    assert h.ctx.settings.get("ai_strong") == strong["id"]
    await h.press("adm:ai:sw:e", uid=OWNER)                      # anthropic models can't embed: none listed
    assert not any(f"adm:ai:pk:e:{strong['id']}" in str(d) for n, d in h.session.calls[-1:])
    await h.press("adm:ai:rstok", uid=OWNER)
    assert h.ctx.settings.get("ai_strong") is None and h.ctx.settings.get("ai_embed") is None


# ---- answer layout -----------------------------------------------------------------------------------------------
STRUCTURED = """عضویت اجباری را از پنل روشن می‌کنید.

### ⚙️ تنظیم کانال
1. ربات را در کانال **ادمین** کنید.
2. به `تنظیمات ← عضویت اجباری` بروید.

### 📌 نکته‌ها
- چند کانال پشتیبانی می‌شود
- کانال خصوصی هم می‌شود

> 💡 بعد از تغییر، یک بار تست کنید.

```bash
pip install -r requirements.txt
```
SOURCES: 1"""


def test_answer_layout_html_and_rich_blocks():
    from mcmanagerbot.group import ai_format

    html = ai_format.to_html(STRUCTURED.rsplit("\nSOURCES", 1)[0])
    assert "<b>⚙️ تنظیم کانال</b>\n\n1️⃣ ربات را در کانال <b>ادمین</b> کنید.\n2️⃣ به <code>" in html
    assert "\n\n<b>📌 نکته‌ها</b>\n\n• چند کانال" in html
    assert "<blockquote>💡 بعد از تغییر، یک بار تست کنید.</blockquote>" in html
    assert "<pre>pip install -r requirements.txt</pre>" in html
    blocks = ai_format.to_blocks(STRUCTURED)
    kinds = [type(b).__name__ for b in blocks]
    assert kinds == ["InputRichBlockParagraph", "InputRichBlockSectionHeading", "InputRichBlockParagraph",
                     "InputRichBlockSectionHeading", "InputRichBlockParagraph", "InputRichBlockBlockQuotation",
                     "InputRichBlockPreformatted", "InputRichBlockParagraph"]
    # the gaps live inside one paragraph (Telegram draws consecutive rich paragraphs with no space between them)
    intro_steps = ai_format.to_blocks("مقدمه:\n1. اول\n2. دوم\nپایان.")
    assert len(intro_steps) == 1
    assert "مقدمه:\n\n1️⃣ اول\n2️⃣ دوم\n\nپایان." in str(intro_steps[0].text)
    # a bold-only line is a heading too; "1)" steps and indented continuations
    blocks = ai_format.parse("**مراحل**\n1) اول\n   ادامه‌ی اول\n2) دوم")
    assert [b.kind for b in blocks] == ["h", "step", "step"] and blocks[1].text == "اول\nادامه‌ی اول"


async def test_group_answer_is_sent_as_structured_rich_message(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    hub.response_text = STRUCTURED
    await say(h, MEMBER, "/ask چطور عضویت اجباری را روشن کنم؟")
    rich = calls(h, "SendRichMessage")
    assert len(rich) == 1
    blob = str(rich[0])
    assert "InputRichBlockSectionHeading" in blob or "'heading'" in blob
    assert "1️⃣" in blob and "SOURCES" not in blob


async def test_tool_calls_of_a_round_run_together_without_duplicates(h, monkeypatch):
    monkeypatch.setattr(brief, "FULL_CODE_TOKENS", docs.SMALL_DOCS_TOKENS)
    hub, _ = await _ready(h, monkeypatch)
    await h.ctx.settings.set("ai_guide", False)          # (these pages would make a guide)
    for i in range(30):                                   # big enough that retrieval does not send everything
        await h.ctx.ai_db.execute(
            "INSERT INTO ai_sections(path, blob_sha, anchor, title, body, url, tokens) VALUES(?,?,?,?,?,?,?)",
            (f"docs/p{i}.md", "b", "", f"page {i}", f"filler text {i} " * 40, "", 600))
    sid = await h.ctx.ai_db.execute(
        "INSERT INTO ai_sections(path, blob_sha, anchor, title, body, url, tokens) VALUES(?,?,?,?,?,?,?)",
        ("docs/backup.md", "b", "", "Backup", "run_backup zips the database", "", 20))
    await docs._rebuild_fts(h.ctx.ai_db)
    hub.response_text = [{"tool": "search", "input": {"query": "run_backup"}},
                         {"tool": "search", "input": {"query": "run_backup database"}}]
    orig = hub.factory

    def factory(**kw):
        client = orig(**kw)
        create = client.messages.create

        async def _create(**ckw):
            if len(hub.requests) >= 1:
                hub.response_text = "با `/backup`.\nSOURCES: 1"
            return await create(**ckw)
        client.messages.create = _create
        return client
    monkeypatch.setattr(providers, "ANTHROPIC_CLIENT", factory)
    providers._ANTHROPIC_CLIENTS.clear()
    res = await ai_answer.answer(h.bot, h.ctx, chat_id=GROUP, user_id=MEMBER, question="سؤال بی‌ربط درباره‌ی چیزی")
    assert res.found and res.trace == ["🔎 run_backup", "🔎 run_backup database"]
    tool_msg = hub.requests[1]["messages"][-1]["content"]
    texts = [b["content"] for b in tool_msg if b.get("type") == "tool_result"]
    assert sum(f'id="{sid}"' in t for t in texts) == 1             # the second search does not repeat it
