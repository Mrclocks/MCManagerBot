"""Project brief (per-file summaries + one global brief), thinking effort, 1-hour prompt cache, whole-code mode and
the per-question measurements (model calls, cache reads)."""
from __future__ import annotations

import json

import anthropic

from conftest import OWNER
from test_ai import FakeAnthropicHub, _connect_claude, _mk_anthropic_err
from test_groups import GROUP, MEMBER, setup_group

from mcmanagerbot.ai import answer as ai_answer, brief, docs, providers
from mcmanagerbot.group.common import groups


async def _ready(h, monkeypatch, hub=None):
    await setup_group(h)
    hub = hub or FakeAnthropicHub()
    _, m = await _connect_claude(h, monkeypatch, hub)
    await h.ctx.settings.set("ai_main", m["id"])
    await h.ctx.settings.set("ai_on", True)
    await groups(h.ctx).set(GROUP, ai_on=True, ai_cooldown=0)
    return hub, m


async def _seed_file(h, path: str, body: str, sha: str = "s1", tokens: int = 50, source: str = ""):
    return await h.ctx.ai_db.execute(
        "INSERT INTO ai_sections(source, path, blob_sha, anchor, title, body, url, tokens) VALUES(?,?,?,?,?,?,?,?)",
        (source, path, sha, "", path, body, "", tokens),
    )


SUMMARY = "### bot/a.py\nدستور /start را مدیریت می‌کند.\n### bot/b.py\nتنظیمات اجبار عضویت در کانال."


def test_parse_summaries_matches_paths():
    got = brief._parse_summaries("<thinking>x</thinking>\n### `bot/a.py`\nخط ۱\nخط ۲\n### b.py\nخط ۳\n### zzz\nبی‌ربط",
                                 ["bot/a.py", "bot/b.py"])
    assert got == {"bot/a.py": "خط ۱\nخط ۲", "bot/b.py": "خط ۳"}


async def test_refresh_summarizes_changed_files_only_and_indexes_them(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    await _seed_file(h, "bot/a.py", "def start(): ...")
    await _seed_file(h, "bot/b.py", "FORCE_JOIN = True")
    await _seed_file(h, "note:1", "یادداشت")                     # notes are not summarized
    hub.response_text = SUMMARY
    hub.requests.clear()
    warn, changed = await brief.refresh(h.ctx, "")
    assert warn == "" and changed
    assert len(hub.requests) == 2                                 # one batch of summaries + the brief
    assert hub.requests[0]["output_config"] == {"effort": "medium"}
    assert "note:1" not in json.dumps(hub.requests[0]["messages"], ensure_ascii=False)
    rows = {r["path"]: r["summary"] for r in await h.ctx.ai_db.fetchall("SELECT * FROM ai_file_summaries")}
    assert rows == {"bot/a.py": "دستور /start را مدیریت می‌کند.", "bot/b.py": "تنظیمات اجبار عضویت در کانال."}
    assert "/start" in await brief.get(h.ctx, "")
    st = await brief.status(h.ctx, "")
    assert st["summaries"] == 2 and st["files"] == 2 and st["ts"]

    hub.requests.clear()                                          # nothing changed: no model call
    assert await brief.refresh(h.ctx, "") == ("", False)
    assert hub.requests == []

    await h.ctx.ai_db.execute("UPDATE ai_sections SET blob_sha='s2' WHERE path='bot/a.py'")
    hub.response_text = "### bot/a.py\nنسخه‌ی تازه."
    await brief.refresh(h.ctx, "")
    assert len(hub.requests) == 2
    assert "bot/b.py" not in json.dumps(hub.requests[0]["messages"], ensure_ascii=False)   # only the changed file
    assert (await h.ctx.ai_db.fetchone("SELECT summary FROM ai_file_summaries WHERE path='bot/a.py'"))[0] \
        == "نسخه‌ی تازه."

    await docs.index_summaries(h.ctx, "")
    sec = await h.ctx.ai_db.fetchone("SELECT * FROM ai_sections WHERE path='sum:bot/b.py'")
    assert sec and "اجبار عضویت" in sec["body"]
    found = await docs.search_sections(h.ctx, "اجبار عضویت کانال")
    assert any(s["path"] == "sum:bot/b.py" for s in found)

    await h.ctx.ai_db.execute("DELETE FROM ai_sections WHERE path='bot/b.py'")    # a removed file loses its summary
    await brief.refresh(h.ctx, "")
    assert await h.ctx.ai_db.fetchone("SELECT 1 FROM ai_file_summaries WHERE path='bot/b.py'") is None


async def test_brief_off_or_without_model_costs_nothing(h, monkeypatch):
    await setup_group(h)
    await _seed_file(h, "bot/a.py", "x")
    assert await brief.refresh(h.ctx, "") == ("", False)          # no model at all
    hub, _ = await _ready(h, monkeypatch)
    await h.ctx.settings.set("ai_brief_on", False)
    hub.requests.clear()
    assert await brief.refresh(h.ctx, "") == ("", False)
    assert hub.requests == []


async def test_answer_has_brief_in_cached_prefix_effort_ttl_and_measurements(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    await h.ctx.ai_db.execute("INSERT INTO ai_brief(source, text, ts) VALUES('', 'شناسنامه: ربات مدیریت گروه', 1)")
    await brief.set_extra(h.ctx, "", "پشتیبانی فقط فارسی است.")
    await _seed_file(h, "bot/a.py", "def start(): ...")
    hub.cache_read = 777
    hub.requests.clear()
    res = await ai_answer.answer(h.bot, h.ctx, chat_id=GROUP, user_id=MEMBER, question="ربات چیه؟")
    assert res.found and res.rounds == 1
    req = hub.requests[0]
    system = req["system"][0]
    assert "<project_brief>" in system["text"] and "شناسنامه: ربات مدیریت گروه" in system["text"]
    assert "پشتیبانی فقط فارسی است." in system["text"]
    assert system["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert req["output_config"] == {"effort": "low"}
    assert "def start" in system["text"]                          # a small codebase is sent whole (whole-code mode)
    row = await h.ctx.db.fetchone("SELECT rounds, cache_read FROM ai_log WHERE id=?", (res.log_id,))
    assert row["rounds"] == 1 and row["cache_read"] == 777

    await h.ctx.settings.set("ai_brief_on", False)                # off: the brief leaves the prompt, the addendum stays
    await docs.clear_cache(h.ctx)
    hub.requests.clear()
    await ai_answer.answer(h.bot, h.ctx, chat_id=GROUP, user_id=MEMBER, question="سؤال دیگر")
    text = hub.requests[0]["system"][0]["text"]
    assert "شناسنامه: ربات" not in text and "پشتیبانی فقط فارسی است." in text


async def test_strong_model_thinks_harder(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    strong = await h.ctx.db.fetchone("SELECT * FROM ai_models WHERE model='claude-opus-5-5'")
    await h.ctx.settings.set("ai_strong", strong["id"])
    hub.response_text = "NOT_FOUND"
    hub.requests.clear()
    res = await ai_answer.answer(h.bot, h.ctx, chat_id=GROUP, user_id=MEMBER, question="چیزی؟")
    assert [r["output_config"]["effort"] for r in hub.requests] == ["low", "high"]
    assert res.rounds == 2
    await h.ctx.settings.set("ai_effort_strong", "medium")
    hub.requests.clear()
    await ai_answer.answer(h.bot, h.ctx, chat_id=GROUP, user_id=MEMBER, question="چیز دیگر؟")
    assert hub.requests[1]["output_config"]["effort"] == "medium"


async def test_ttl_refused_falls_back_and_is_remembered(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    orig = hub.factory

    def _factory(**kw):
        client = orig(**kw)
        create = client.messages.create

        async def _create(**ckw):
            if ckw["system"][0].get("cache_control", {}).get("ttl"):
                hub.requests.append(ckw)
                raise _mk_anthropic_err(anthropic.BadRequestError, 400, "cache_control.ttl: extra inputs not permitted")
            return await create(**ckw)

        client.messages.create = _create
        return client

    monkeypatch.setattr(providers, "ANTHROPIC_CLIENT", _factory)
    providers._ANTHROPIC_CLIENTS.clear()
    hub.requests.clear()
    res = await ai_answer.answer(h.bot, h.ctx, chat_id=GROUP, user_id=MEMBER, question="سلام؟")
    assert res.found
    assert hub.requests[-1]["system"][0]["cache_control"] == {"type": "ephemeral"}
    c = await h.ctx.db.fetchone("SELECT opts FROM ai_conns WHERE provider='anthropic'")
    assert json.loads(c["opts"])["cache_ttl"] is False
    hub.requests.clear()
    await ai_answer.answer(h.bot, h.ctx, chat_id=GROUP, user_id=MEMBER, question="سلام دوباره؟")
    assert len(hub.requests) == 1                                 # no second refused try


async def test_whole_code_threshold_leaves_summaries_out(h, monkeypatch):
    await _seed_file(h, "bot/a.py", "def a(): ...", tokens=3000)
    await _seed_file(h, "sum:bot/a.py", "خلاصه", tokens=50)
    secs, whole = await docs.retrieve_sections(h.ctx, "a", "", whole_limit=5000)
    assert whole and [s["path"] for s in secs] == ["bot/a.py"]
    _, whole = await docs.retrieve_sections(h.ctx, "a", "")       # default limit (10K) still applies elsewhere
    assert whole
    await _seed_file(h, "bot/b.py", "def b(): ...", tokens=9000)
    _, whole = await docs.retrieve_sections(h.ctx, "a", "", whole_limit=5000)
    assert not whole
    assert await brief.source_tokens(h.ctx, "") == 12000


async def test_panel_brief_screen_effort_and_brief_model(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    await _seed_file(h, "bot/a.py", "def start(): ...")
    await h.press("adm:ai:kb", uid=OWNER)
    await h.press("adm:ai:kb:bf", uid=OWNER)
    await h.press("adm:ai:kb:bfx", uid=OWNER)
    await h.say("این ربات برای مدیریت گروه‌هاست.", uid=OWNER)
    assert brief.extra_of(h.ctx, "") == "این ربات برای مدیریت گروه‌هاست."
    hub.response_text = "### bot/a.py\nشروع ربات."
    await h.press("adm:ai:kb:bfr", uid=OWNER)
    await brief.wait()
    assert (await brief.status(h.ctx, ""))["summaries"] == 1
    assert await h.ctx.ai_db.fetchone("SELECT 1 FROM ai_sections WHERE path='sum:bot/a.py'")
    h.session.calls.clear()
    await h.press("adm:ai:kb:bfd", uid=OWNER)
    assert any(n == "SendDocument" for n, _ in h.session.calls)
    await h.press("adm:ai:kb:bft", uid=OWNER)
    assert h.ctx.settings.get("ai_brief_on") is False
    await h.press("adm:ai:kb:bft", uid=OWNER)
    assert h.ctx.settings.get("ai_brief_on") is True

    await h.press("adm:ai:sw", uid=OWNER)
    await h.press("adm:ai:ef:m", uid=OWNER)
    assert h.ctx.settings.get("ai_effort") == "medium"
    await h.press("adm:ai:ef:s", uid=OWNER)
    assert h.ctx.settings.get("ai_effort_strong") == "low"
    opus = await h.ctx.db.fetchone("SELECT id FROM ai_models WHERE model='claude-opus-5-5'")
    await h.press("adm:ai:sw:k", uid=OWNER)
    await h.press(f"adm:ai:pk:k:{opus['id']}", uid=OWNER)
    assert h.ctx.settings.get("ai_brief_model") == opus["id"]
    hub.requests.clear()
    await h.press("adm:ai:kb:bff", uid=OWNER)                     # full rebuild with the chosen model
    await brief.wait()
    assert hub.requests and all(r["model"] == "claude-opus-5-5" for r in hub.requests)

    await h.press("adm:ai:rstok", uid=OWNER)
    assert h.ctx.settings.get("ai_brief_model") is None and h.ctx.settings.get("ai_effort") == "low"
    assert brief.extra_of(h.ctx, "") == ""
