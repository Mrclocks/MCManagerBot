"""Offline check of what the bot would hand the model for each evaluation question (no API key, no network).

    python evals/check_retrieval.py /path/to/PGClockBot evals/pgclockbot.tsv [-v]

`old` is the code+docs search, `guide` the guide-first selection. A question counts when a page that answers it is
among the sections given to the model. This measures retrieval only, not the model's wording."""
import asyncio
import hashlib
import subprocess
import sys
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcmanagerbot.ai import docs, guide, repo  # noqa: E402
from mcmanagerbot.db import Database  # noqa: E402
from mcmanagerbot.migrations import AI_INDEX_MIGRATIONS  # noqa: E402


async def index(root: Path, db: Database) -> None:
    for rel in subprocess.check_output(["git", "ls-files"], cwd=root, text=True).splitlines():
        if not repo.is_indexable_file(rel) or repo.matches_any(rel, repo.DEFAULT_EXCLUDES) or repo.is_secret(rel):
            continue
        raw = (root / rel).read_bytes()
        if not raw or len(raw) > repo.MAX_SINGLE_FILE_BYTES or b"\x00" in raw[:2048]:
            continue
        split = docs.split_markdown if repo.is_doc_file(rel) else repo.split_code
        sha = hashlib.sha1(raw).hexdigest()[:16]
        await db.batch([
            ("INSERT INTO ai_sections(source,path,blob_sha,anchor,title,body,url,tokens) VALUES('',?,?,?,?,?,'',?)",
             (rel, sha, anchor, title, body, docs.est_tokens(body)))
            for anchor, title, body in split(rel, raw.decode("utf-8", "replace"))
        ])
    await docs._rebuild_fts(db)


def pages(sections) -> set:
    return {PurePosixPath(s["path"]).stem for s in sections if s["path"].startswith("docs/guide/pages/")}


async def main() -> None:
    root, tsv, verbose = Path(sys.argv[1]), Path(sys.argv[2]), "-v" in sys.argv
    db = Database(":memory:", migrations=AI_INDEX_MIGRATIONS)
    await db.connect()
    ctx = SimpleNamespace(ai_db=db, settings={})
    await index(root, db)
    g = await guide.load(ctx, "")
    lines = [ln for ln in tsv.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    total = {"old": [0, 0], "guide": [0, 0]}
    hits = {"old": [0, 0], "guide": [0, 0]}
    first = [0, 0]
    whole = {"old": [0, 0], "guide": [0, 0]}
    code = {"old": [0, 0], "guide": [0, 0]}
    size_of: dict = {}
    for r in await db.fetchall("SELECT id, path, body FROM ai_sections"):
        if guide.clean_body(r["body"]):               # (the front matter alone says nothing)
            size_of.setdefault(r["path"], set()).add(r["id"])
    for i, line in enumerate(lines):
        question, expected, _ = line.split("\t")
        want = set(expected.split(","))
        half = i % 2                                   # 0: used while tuning the search, 1: held out
        old, _ = await docs.retrieve_sections(ctx, question, "")
        new = g.select(question)
        for name, secs in (("old", old), ("guide", new)):
            total[name][half] += sum(docs.est_tokens(s["body"]) for s in secs)
            hits[name][half] += bool(pages(secs) & want)
            got = {s["id"] for s in secs}
            whole[name][half] += any(size_of.get(f"docs/guide/pages/{p}.md", {0}) <= got for p in want)
            code[name][half] += sum(docs.est_tokens(s["body"]) for s in secs if repo.is_code_path(s["path"]))
        ranked = g.rank(question)
        first[half] += bool(ranked) and PurePosixPath(ranked[0][0]).stem in want
        if verbose and not pages(new) & want:
            print(f"MISS[{half}] {question}  want={sorted(want)} got={[PurePosixPath(p).stem for p, _ in ranked[:5]]}")
    n = [(len(lines) + 1) // 2, len(lines) // 2]
    for half, label in ((0, "tuning"), (1, "held out")):
        print(f"{label:9} ({n[half]} questions)")
        for name in ("old", "guide"):
            print(f"  {name:6} right page given: {hits[name][half]}/{n[half]}   avg tokens: {total[name][half] // n[half]}"
                  f"   whole page: {whole[name][half]}/{n[half]}"
                  f"   code share: {100 * code[name][half] // max(1, total[name][half])}%")
        print(f"  guide  right page ranked first: {first[half]}/{n[half]}")
    await db.close()


asyncio.run(main())
