"""📘 Guide-first answering: user documentation pages only, one call, no code in front of a member."""
from __future__ import annotations

from types import SimpleNamespace

from aiogram.types import User
from conftest import OWNER
from test_ai_features import _ready
from test_groups import GROUP, MEMBER, gmsg, say

from mcmanagerbot.ai import docs, guide
from mcmanagerbot.handlers.admin.ai_ui import eval_passed

FILLER = "این صفحه درباره‌ی کار با پنل فروشگاه است. " * 40


def _row(i: int, path: str, title: str, body: str, tokens: int = 700) -> dict:
    return {"id": i, "path": path, "anchor": "", "title": title, "body": body, "url": "", "tokens": tokens}


def _pages() -> list[dict]:
    pages = [
        ("security", "رمز و امنیت", "رمز تازه را بنویسید. ورود دو‌مرحله‌ای را روشن کنید."),
        ("backup", "بکاپ خودکار", "بکاپ / ریستور را باز کنید و رمز بکاپ بگذارید."),
        ("plans", "ساختن پلن", "پلن را بالای صفحه بزنید. حجم و مدت و قیمت."),
        ("resellers", "ساختن نماینده", "دکمهٔ نماینده را بزنید و آیدی عددی را بنویسید."),
        ("payment", "کارت به کارت", "شماره کارت خودتان را وارد کنید. ![عکس](card.webp)"),
    ]
    return [_row(i, f"docs/guide/pages/{name}.md", title, f"## {title}\n{text}\n{FILLER}")
            for i, (name, title, text) in enumerate(pages, 1)]


def test_guide_needs_enough_documentation():
    assert guide.build([_row(1, "README.md", "a", "short", 10)]) is None
    assert guide.build([_row(1, "app/main.py", "main", "code " * 2000, 3000)]) is None
    assert guide.build(_pages()) is not None


def test_guide_folder_wins_over_developer_documents():
    rows = _pages() + [_row(20, "docs/DESIGN_SYSTEM.md", "نماینده", "نماینده " * 50, 5000),
                       _row(21, "CLAUDE.md", "rules", "نماینده", 100),
                       _row(22, "app/resellers.py", "resellers", "def add(): pass  # نماینده", 100),
                       _row(23, "gh:issue:4", "bug", "نماینده", 100),
                       _row(24, "gh:release:v2", "نسخه ۲", "نسخه v2: بخش نماینده تازه شد", 50)]
    g = guide.build(rows)
    assert set(g.pages) == {r["path"] for r in _pages()} | {"gh:release:v2"}


def test_guide_picks_whole_page_from_colloquial_persian():
    g = guide.build(_pages())
    for question, page in (("پسوردمو چطوری عوض کنم", "security"), ("ورود دو مرحله ای", "security"),
                           ("چجوری نماینده بسازم؟", "resellers"), ("شماره کارتمو کجا بزنم", "payment")):
        picked = g.select(question)
        assert picked and picked[0]["path"].endswith(f"{page}.md"), question
    assert "![" not in g.select("شماره کارت")[0]["body"]          # screenshots are of no use to the model
    assert g.select("qqqq zzzz") == []


async def _seed_guide(h):
    for r in _pages():
        await h.ctx.ai_db.execute(
            "INSERT INTO ai_sections(path, blob_sha, anchor, title, body, url, tokens) VALUES(?,?,?,?,?,?,?)",
            (r["path"], "s", "", r["title"], r["body"], "https://example.com/g", r["tokens"]))
    await h.ctx.ai_db.execute(
        "INSERT INTO ai_sections(path, blob_sha, anchor, title, body, url, tokens) VALUES(?,?,?,?,?,?,?)",
        ("app/resellers.py", "s", "", "app/resellers.py · apply_secret_thing", "def apply_secret_thing(): نماینده", "", 50))
    await docs._rebuild_fts(h.ctx.ai_db)


async def test_guide_answer_is_one_call_without_tools_or_code(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    await _seed_guide(h)
    hub.response_text = "از «مشتری‌ها › نمایندگان» دکمهٔ «نماینده» را بزنید."
    await say(h, MEMBER, "/ask چطور نماینده بسازم؟")
    assert len(hub.requests) == 1
    req = hub.requests[0]
    sent = str(req["system"]) + str(req["messages"])
    assert "tools" not in req and req["max_tokens"] >= 8000
    assert "guide_index" in sent and "ساختن نماینده" in sent
    assert "apply_secret_thing" not in sent


async def test_one_word_reply_to_a_clarifying_question_is_answered(h, monkeypatch):
    hub, _ = await _ready(h, monkeypatch)
    await _seed_guide(h)
    hub.response_text = "منظورتان رمز پنل است یا رمز بکاپ؟"
    await say(h, MEMBER, "/ask رمز را چطور عوض کنم؟")
    row = await h.ctx.db.fetchone("SELECT message_id FROM ai_answers WHERE chat_id=?", (GROUP,))
    hub.response_text = "از «رمز و امنیت»."
    bot_msg = gmsg(h.bot.id, "منظورتان کدام است؟").model_copy(update={
        "message_id": row["message_id"], "from_user": User(id=h.bot.id, is_bot=True, first_name="bot")})
    await say(h, MEMBER, "بکاپ", reply_to=bot_msg)
    assert len(hub.requests) == 2
    assert "پیام قبلی کاربر" in str(hub.requests[1]["messages"]) or "رمز را چطور" in str(hub.requests[1]["messages"])


async def test_guide_can_be_switched_off(h, monkeypatch):
    await _ready(h, monkeypatch)
    await _seed_guide(h)
    assert await guide.load(h.ctx, "") is not None
    await h.press("adm:ai:kb:guide", uid=OWNER)
    assert h.ctx.settings.get("ai_guide") is False and await guide.load(h.ctx, "") is None


def test_eval_keywords_ignore_digit_and_spelling_variants():
    res = SimpleNamespace(found=True, error=None, text="اوبونتو 22.04 و پیام خوش آمد را تایید کنید. `get.sh`")
    assert eval_passed(res, "۲۲, خوش‌آمد, تأیید, get.sh")
    assert not eval_passed(res, "پروکسی")
