import anthropic
from conftest import OWNER
from test_ai import _mk_anthropic_err
from test_ai_features import _ready

from mcmanagerbot.ai import evals, guide, repo as local_repo
from mcmanagerbot.ai.answer import parse_answer
from mcmanagerbot.handlers.admin import ai_ui


async def _add(h, *pairs):
    for q, kw in pairs:
        await h.ctx.db.execute("INSERT INTO ai_evals(question, keywords) VALUES(?,?)", (q, kw))


def _files(h):
    return [d["document"].data.decode("utf-8-sig") for name, d in h.session.calls if name == "SendDocument"]


async def test_no_credit_stops_the_run_and_resume_asks_only_the_rest(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    hub.response_text = "از /backup استفاده کنید."
    await _add(h, ("یک", "/backup"), ("دو", "/lang"), ("سه", "/backup"))
    await evals.run(h.bot, h.ctx, OWNER)
    assert await evals.unfinished(h.ctx) is None                       # a finished run is not "continued"

    hub.create_error = _mk_anthropic_err(anthropic.APIStatusError, 402, "credit balance is too low")
    before = len(hub.requests)
    out = await evals.run(h.bot, h.ctx, OWNER)
    assert out["error"] == "api" and out["answered"] == 0 and len(hub.requests) == before + 1
    assert out["models"][0]["errors"] == 1 and await evals.unfinished(h.ctx) == (0, 3)

    hub.create_error = None
    before = len(hub.requests)
    out = await evals.run(h.bot, h.ctx, OWNER)
    assert "error" not in out and out["answered"] == 3 and out["models"][0]["passed"] == 2
    assert len(hub.requests) == before + 3 and await evals.unfinished(h.ctx) is None


async def test_repeated_errors_stop_and_answers_are_kept(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    hub.response_text = "جواب"
    await _add(h, *[(f"سؤال {i}", "") for i in range(6)])
    real = evals.answer
    asked = []

    async def flaky(*a, **k):
        asked.append(k["question"])
        hub.create_error = _mk_anthropic_err(anthropic.InternalServerError, 500) if len(asked) > 2 else None
        return await real(*a, **k)

    monkeypatch.setattr(evals, "answer", flaky)
    out = await evals.run(h.bot, h.ctx, OWNER)
    assert out["error"] == "api" and out["answered"] == 2 and len(asked) == 2 + evals.STOP_AFTER
    body = await evals.report(h.ctx)
    assert "جواب" in body and "⚠️ خطا" in body and "⏸ پرسیده نشده" in body


async def test_report_is_sent_and_shows_what_was_missing(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    hub.response_text = "از دستور /backup استفاده کنید."
    await _add(h, ("چطور زبان را عوض کنم؟", "/lang"))
    h.session.calls.clear()
    await h.press("adm:ai:ev:run", uid=OWNER)
    for task in list(ai_ui._EVAL_TASKS):
        await task
    (body,) = _files(h)
    assert "چطور زبان را عوض کنم؟" in body and "/backup استفاده کنید" in body and "نبود «/lang»" in body
    assert not ai_ui._EVAL_RUNNING
    await h.press("adm:ai:ev:report", uid=OWNER)
    assert len(_files(h)) == 2


def test_angle_brackets_in_an_answer_are_not_tags():
    text = "```bash\nbash <(curl -fsSL https://example.com/get.sh)\n```\n> نکته"
    assert evals.missing_words(text, "get.sh") == []


def test_model_markers_never_reach_the_member():
    assert parse_answer("جواب\n</think>\nجواب تمیز\nسOURCES: 5, 6") == (True, "جواب تمیز", [5, 6])
    assert parse_answer("جواب\n</think>") == (True, "جواب", [])
    assert parse_answer("در راهنما نیست: **NOT_FOUND**.\nولی شاید…")[0] is False


async def test_an_unset_branch_reads_dev_when_the_repo_has_it(h, monkeypatch):
    answers = {"refs": (0, "abc\trefs/heads/dev\n", ""), "none": (0, "", ""), "down": (128, "", "network")}
    state = {"key": "refs"}

    async def fake_git(args, **kw):
        return answers[state["key"]]

    monkeypatch.setattr(local_repo, "_run_git", fake_git)
    for key, want in (("refs", "dev"), ("none", ""), ("down", "")):
        state["key"] = key
        assert await local_repo.auto_branch(h.ctx.config, "acme/x") == want


async def test_numbers_typed_on_the_budget_screen_are_saved(h, monkeypatch):
    _, m = await _ready(h, monkeypatch)
    await h.press("adm:ai:$:unp", uid=OWNER)
    await h.say("۵۰۰", uid=OWNER)
    assert h.ctx.settings.get("ai_unpriced_daily") == 500
    await h.press(f"adm:ai:pr:{m['id']}", uid=OWNER)
    await h.say("۰.۱ ۰.۵", uid=OWNER)
    row = await h.ctx.db.fetchone("SELECT price_in, price_out FROM ai_models WHERE id=?", (m["id"],))
    assert (row["price_in"], row["price_out"]) == (0.1, 0.5)


async def test_an_english_reply_to_a_persian_question_is_not_an_answer(h, monkeypatch):
    hub, m = await _ready(h, monkeypatch)
    hub.response_text = "I can't see the answer for this in the guide."
    res = await evals.answer(h.bot, h.ctx, chat_id=0, user_id=OWNER, question="اکانت تست چطور؟",
                             model_ids=[m["id"]], use_cache=False, record=False)
    assert not res.found and not res.text


def test_wont_come_up_is_searched_as_wont_open():
    rows = [{"id": i, "path": f"docs/guide/{name}.md", "anchor": "", "title": title, "body": body + " متن" * 1600,
             "url": "", "tokens": 1600}
            for i, (name, title, body) in enumerate((
                ("start", "صفحه‌ی پنل باز نمی‌شود", "پنل باز نمی‌شود، پورت ۹۰۰۰ را باز کنید"),
                ("update", "بعد از آپدیت پنل بالا نیامد", "پنل بالا نیامد")), 1)]
    g = guide.build(rows)
    for question in ("پنل بالا نمیاد", "پنل بالا نمی‌آید"):
        assert g.rank(question)[0][0].endswith("start.md")
