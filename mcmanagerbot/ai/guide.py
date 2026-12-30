"""📘 Guide-first answering: when a source has real user documentation, a member's question is answered from those
pages alone, in one model call.

Code is written for developers. A project whose index holds far more code than documentation used to hand the model
function names and source lines for "how do I add a reseller?", and got developer talk back. Here the documentation
pages are ranked on their own (BM25 with light Persian stemming and everyday synonyms) and the best ones are given to
the model whole, so it sees complete step-by-step instructions."""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from ..core.textnorm import norm
from ..services.cleaner import Recent
from . import repo as local_repo

if TYPE_CHECKING:
    from ..context import AppContext

MIN_TOKENS = 3000                  # less documentation than this: not a guide, search the code as before
PAGE_BUDGET = 7000                 # tokens of whole pages given with one question
MAX_PAGES = 4
MAX_PAGE_TOKENS = 4000             # a longer page is represented by its best sections
MIN_SCORE_RATIO = 0.35             # pages far below the best one are noise
TOC_CHARS = 7000                   # the list of all pages, kept in the cached prefix

GUIDE_DIRS = {"guide", "guides", "wiki", "manual", "help", "handbook", "userguide", "user-guide", "tutorial",
              "tutorials"}
# Markdown written for the people (or assistants) who build the project, not for those who use it
DEV_DOCS = {"agents.md", "claude.md", "contributing.md", "code_of_conduct.md", "security.md", "changelog.md",
            "license.md", "history.md", "todo.md"}

_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_FRONT_RE = re.compile(r"\A---\s*\n.*?\n---\s*(\n|\Z)", re.S)

_STOP = frozenset("""
از به با در که را رو این اون آن ان یه یک هست است هستش میشه می شه نمیشه شد شده شدم بشه نمی چطور چطوری چجوری چجور
چگونه چیه چی چیست چه چرا کجا کجاست کجای آیا ایا لطفا سلام ممنون مرسی من تو ما شما او برای واسه برام باید کنم کنیم
کنه کرد کن کرده کردم دارم داره دارد داریم نه بله هم یا اگر اگه ولی اما تا ها های هایی ای بر بی توی داخل مثلا
یعنی خب خوب الان کی چند چیکار کار بکنم بدم بدیم بزنم بذارم بزارم میخوام خوام میخواهم میتونه تونم میتونم میگه بگیرم
بگیره باشه بود بعد قبل دیگه همه اصلا خودم خودمو کدوم کدام میاد نمیاد بده میده
the a an is are be how what where why when which who do does did to of in on for with i my me you it this that can
could should would will please hi hello there and or not
""".split())

# everyday words and their forms in manuals (both directions)
_SYNONYMS: tuple[tuple[str, ...], ...] = (
    ("آپدیت", "اپدیت", "بروزرسانی", "update"),
    ("رمز", "پسورد", "گذرواژه", "password"),
    ("نماینده", "نمایندگی", "ریسلر"),
    ("تخفیف", "کوپن"),
    ("ادمین", "مدیر"),
    ("مشتری", "کاربر"),
    ("دامنه", "دومین", "domain"),
    ("بکاپ", "backup"),
    ("حذف", "پاک"),
    ("اضافه", "ساخت", "ساختن", "بساز", "بسازم", "بسازیم", "افزودن"),
    ("درگاه", "پرداخت"),
    ("دعوت", "معرف"),
    ("خوشامد", "خوش"),
    ("تایید", "تأیید"),
    ("سرویس", "اشتراک", "اکانت"),
    ("پیام", "پیغام"),
    ("وصل", "اتصال", "متصل"),
    ("روشن", "فعال"),
    ("خاموش", "غیرفعال"),
    ("نصب", "install"),
)
_SYN: dict[str, tuple[str, ...]] = {w: group for group in _SYNONYMS for w in group}

# plural / comparative / possessive / colloquial endings, tried only for a word the documentation doesn't have
_SUFFIXES = ("هایشان", "هایتان", "هایمان", "هایی", "های", "ها", "ترین", "تر", "شون", "تون", "مون", "شان", "تان", "مان",
             "مو", "تو", "شو", "رو", "ام", "ات", "اش", "م", "ت", "ش", "و", "ه", "ی")


# «پنل بالا نمیاد» is what members say; manuals write «پنل باز نمی‌شود»
_WONT_OPEN_RE = re.compile(r"بالا (?:نمی ?اد|نمی ?آد|نمی ?آید|نمی ?اید|نیومد|نیومده|نیامد|نیامده)(?!\S)")


def tokens(text: str) -> list[str]:
    return [w for w in norm(text).split() if len(w) >= 2 and w not in _STOP]


def stems(word: str) -> list[str]:
    """The word, then the word without one or two endings: «کارتمو» → «کارتم», «کارت»."""
    out = [word]
    cur = word
    for _ in range(2):
        cut = [cur[:-len(s)] for s in _SUFFIXES if cur.endswith(s) and len(cur) - len(s) >= 2]
        if not cut:
            break
        out.extend(c for c in cut if c not in out)
        cur = cut[0]
    return out


def joined(text: str) -> list[str]:
    """Words written with a half-space also count as one («دو‌مرحله‌ای» = «دومرحله»)."""
    out: list[str] = []
    for word in (text or "").split():
        if "\u200c" in word:
            parts = norm(word).split()
            out.extend("".join(parts[:i]) for i in range(2, len(parts) + 1))
    return out


def is_user_doc(path: str) -> bool:
    p = (path or "").lower()
    if p.startswith(("http://", "https://")):
        return True                                # a crawled documentation website
    if p.startswith("gh:release:"):
        return True                                # "what is new in version X?"
    if p.startswith(("note:", "gh:", "sum:")) or not local_repo.is_doc_file(p):
        return False
    if _in_guide_dir(p):
        return True                                # a manual's «security.md» page is for users
    return p.rsplit("/", 1)[-1] not in DEV_DOCS and not p.startswith(".github/")


def _in_guide_dir(path: str) -> bool:
    if path.startswith(("http", "gh:")):
        return False
    return any(part.lower() in GUIDE_DIRS for part in PurePosixPath(path).parts[:-1])


def clean_body(body: str) -> str:
    """A section as the model gets it: no front matter, no screenshots."""
    text = _IMAGE_RE.sub("", _FRONT_RE.sub("", body or ""))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


@dataclass
class _Section:
    row: dict[str, Any]
    terms: Counter
    length: int


@dataclass
class Guide:
    pages: dict[str, list[_Section]]                   # path -> its sections in order
    idf: dict[str, float] = field(default_factory=dict)
    avg_len: float = 1.0

    def toc(self) -> str:
        lines: list[str] = []
        total = 0
        for path, secs in sorted(self.pages.items()):
            if path.startswith("gh:"):
                continue
            stem = PurePosixPath(path).stem or path
            heads = list(dict.fromkeys(s.row["title"] for s in secs if s.row["title"] != stem))
            line = f"- {stem}: {' | '.join(heads[:6])}"[:200]
            if total + len(line) > TOC_CHARS:
                break
            lines.append(line)
            total += len(line) + 1
        return "\n".join(lines)

    # ---- query ---------------------------------------------------------------------------------------------------
    def query_terms(self, query: str) -> dict[str, float]:
        """{term: weight}. A synonym counts less than the word the member used."""
        out: dict[str, float] = {}
        words = tokens(_WONT_OPEN_RE.sub("باز نمیشه", norm(query)))
        for pair in (a + b for a, b in zip(words, words[1:])):     # «دو مرحله» → «دومرحله»
            if pair in self.idf:
                out[pair] = 1.0
        for word in words:
            forms = stems(word)
            found = next((f for f in forms if f in self.idf), None)     # as the documentation writes it
            if found is not None:
                out[found] = 1.0
            group = next((_SYN[f] for f in forms if f in _SYN), ())     # «پسوردمو» → «پسورد» → «رمز»
            for alt in group:
                if alt in self.idf:
                    out.setdefault(alt, 0.6)
        return out

    def _score(self, sec: _Section, terms: dict[str, float]) -> float:
        score = 0.0
        for term, weight in terms.items():
            tf = sec.terms.get(term, 0)
            if tf:
                norm_len = 1.2 * (0.4 + 0.6 * sec.length / self.avg_len)
                score += weight * self.idf[term] * (tf * 2.2) / (tf + norm_len)
        return score

    def rank(self, query: str, semantic_ids: list[int] | None = None) -> list[tuple[str, float]]:
        """[(path, score)] best first."""
        terms = self.query_terms(query)
        semantic = {sid: i for i, sid in enumerate(semantic_ids or [])}
        total_idf = sum(self.idf[t] * w for t, w in terms.items()) or 1.0
        out: list[tuple[str, float]] = []
        for path, secs in self.pages.items():
            best = sorted((self._score(s, terms) for s in secs), reverse=True)[:3]
            score = sum(v * w for v, w in zip(best, (1.0, 0.4, 0.2)))
            if score:                                  # how much of the whole question this one page speaks about
                covered = sum(self.idf[t] * w for t, w in terms.items() if any(t in s.terms for s in secs))
                score *= 0.5 + covered / total_idf
            near = [semantic[s.row["id"]] for s in secs if s.row["id"] in semantic]
            if near:
                score += 6.0 * 10 / (10 + min(near))
            if score > 0:
                out.append((path, score))
        out.sort(key=lambda x: (-x[1], x[0]))
        return out

    def select(self, query: str, semantic_ids: list[int] | None = None) -> list[dict[str, Any]]:
        """The sections for the prompt: the best pages whole, within PAGE_BUDGET tokens."""
        ranked = self.rank(query, semantic_ids)
        if not ranked:
            return []
        terms = self.query_terms(query)
        floor = ranked[0][1] * MIN_SCORE_RATIO
        picked: list[dict[str, Any]] = []
        used = pages = 0
        for path, score in ranked:
            if pages >= MAX_PAGES or score < floor:
                break
            secs = self.pages[path]
            size = sum(s.row["tokens"] for s in secs)
            if size > MAX_PAGE_TOKENS:
                keep, size = [], 0
                for s in sorted(secs, key=lambda s: self._score(s, terms), reverse=True):
                    if not keep or size + s.row["tokens"] <= MAX_PAGE_TOKENS:
                        keep.append(s)
                        size += s.row["tokens"]
                secs = sorted(keep, key=lambda s: s.row["id"])
            if picked and used + size > PAGE_BUDGET:
                continue
            picked.extend(s.row for s in secs)
            used += size
            pages += 1
        return picked


def build(rows: list[dict[str, Any]]) -> Guide | None:
    """A Guide from a source's sections, or None when there isn't enough user documentation."""
    docs_rows = [r for r in rows if is_user_doc(r["path"])]
    in_dir = [r for r in docs_rows if _in_guide_dir(r["path"])]
    if sum(r["tokens"] for r in in_dir) >= MIN_TOKENS:
        # a folder made for users wins over design notes beside it; the root README and the releases stay
        docs_rows = [r for r in docs_rows
                     if _in_guide_dir(r["path"]) or r["path"].startswith("gh:") or r["path"].lower() == "readme.md"]
    if sum(r["tokens"] for r in docs_rows if not r["path"].startswith("gh:")) < MIN_TOKENS:
        return None

    pages: dict[str, list[_Section]] = {}
    df: Counter = Counter()
    total_len = count = 0
    for r in sorted(docs_rows, key=lambda r: (r["path"], r["id"])):
        body = clean_body(r["body"])
        if not body:
            continue
        stem = PurePosixPath(r["path"]).stem.replace("-", " ").replace("_", " ")
        terms = Counter(tokens(body) + joined(body))
        for word in tokens(f"{r['title']} {stem}"):    # what a section is about counts more than a passing mention
            terms[word] += 3
        length = sum(terms.values()) or 1
        row = dict(r, body=body)
        pages.setdefault(r["path"], []).append(_Section(row, terms, length))
        df.update(terms.keys())
        total_len += length
        count += 1
    idf = {t: math.log(1 + (count - n + 0.5) / (n + 0.5)) for t, n in df.items()}
    return Guide(pages, idf, total_len / max(1, count))


_CACHE: dict[tuple[int, str], tuple[tuple[int, int], Guide | None]] = Recent(8)


def enabled(ctx: AppContext) -> bool:
    return bool(ctx.settings.get("ai_guide", True))


async def load(ctx: AppContext, source: str) -> Guide | None:
    """The source's guide (built once per index version), or None: switched off, or not enough documentation."""
    if not enabled(ctx):
        return None
    state = await ctx.ai_db.fetchone(
        "SELECT COUNT(*) AS n, COALESCE(MAX(id), 0) AS top FROM ai_sections WHERE source=?", (source,))
    version, key = (state["n"], state["top"]), (id(ctx.ai_db), source)     # (ids only grow: any change shows here)
    hit = _CACHE.get(key)
    if hit is not None and hit[0] == version:
        return hit[1]
    rows = await ctx.ai_db.fetchall(
        "SELECT id, path, anchor, title, body, url, tokens FROM ai_sections WHERE source=? ORDER BY path, id", (source,))
    guide = build([dict(r) for r in rows])
    _CACHE[key] = (version, guide)
    return guide
