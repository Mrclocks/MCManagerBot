"""🎯 Evaluations: every question is put to each configured model. Each result is saved as soon as it arrives, so a
run stopped by the provider (no credit, bad key, outage) goes on from where it was, and the answers can be read."""
from __future__ import annotations

import re
import time

from ..context import AppContext
from ..core.textnorm import norm
from ..core.utils import ascii_digits
from .answer import answer

KEY = "ai_eval_run"          # the run being made / last made: {"ts", "done", "models": {model id: {question id: row}}}
STOP_AFTER = 3               # this many errors in a row: the service is down, the rest would only fail too


def loose(text: str) -> str:
    """«۲۲» = «22», «خوش‌آمد» = «خوش آمد», «تأیید» = «تایید»: the same word for a keyword check."""
    text = (text or "").replace("<", " ").replace(">", " ")     # an answer is not HTML: `<(curl ..)` must stay
    return ascii_digits(norm(text)).replace(" ", "")


def missing_words(text: str, keywords: str) -> list[str]:
    body = loose(text)
    return [k.strip() for k in re.split(r"[,،]", keywords or "") if k.strip() and loose(k) not in body]


def passed(res, keywords: str) -> bool:
    """The model answered and every keyword (comma separated) appears in the answer."""
    return bool(res.found) and not res.error and not missing_words(res.text, keywords)


def role_models(ctx: AppContext) -> list[int]:
    ids = [ctx.settings.get(k) for k in ("ai_main", "ai_backup", "ai_strong")]
    return list(dict.fromkeys(i for i in ids if i))


def _done_rows(state: dict, mid: int, evals: list) -> dict:
    """The saved results of a model that still belong to these questions."""
    rows = (state.get("models") or {}).get(str(mid)) or {}
    return {str(e["id"]): rows[str(e["id"])] for e in evals
            if str(e["id"]) in rows and rows[str(e["id"])]["q"] == e["question"]
            and rows[str(e["id"])]["kw"] == e["keywords"] and not rows[str(e["id"])]["error"]}


async def questions(ctx: AppContext) -> list:
    return await ctx.db.fetchall("SELECT id, question, keywords FROM ai_evals ORDER BY id")


async def unfinished(ctx: AppContext) -> tuple[int, int] | None:
    """(answered, all) of a run that stopped half way, else None."""
    state = ctx.settings.get(KEY) or {}
    if not state or state.get("done"):
        return None
    evals, ids = await questions(ctx), role_models(ctx)
    have = sum(len(_done_rows(state, mid, evals)) for mid in ids)
    total = len(evals) * len(ids)
    return (have, total) if have < total else None


async def run(bot, ctx: AppContext, uid: int, *, fresh: bool = False, on_progress=None) -> dict:
    """Ask what is still unanswered (everything when `fresh` or after a finished run) and return the summary."""
    evals, ids = await questions(ctx), role_models(ctx)
    state = ctx.settings.get(KEY) or {}
    if fresh or state.get("done") or not state:
        state = {"ts": int(time.time()), "done": False, "models": {}}
    results = {mid: _done_rows(state, mid, evals) for mid in ids}
    total = len(evals) * len(ids)
    have = sum(map(len, results.values()))
    stop: tuple[str, str] | None = None
    streak = 0

    async def _save() -> None:
        state["models"] = {str(mid): rows for mid, rows in results.items()}
        await ctx.settings.set(KEY, state)

    for mid in ids:
        for e in evals:
            eid = str(e["id"])
            if stop or (eid in results[mid] and not results[mid][eid]["error"]):
                continue
            res = await answer(bot, ctx, chat_id=0, user_id=uid, question=e["question"], model_ids=[mid],
                               use_cache=False, record=False)
            if res.error == "budget":
                stop = ("budget", "به سقف هزینه رسید")
                continue
            results[mid][eid] = {
                "q": e["question"], "kw": e["keywords"], "ok": passed(res, e["keywords"]),
                "text": res.text, "error": res.error or "", "missing": missing_words(res.text, e["keywords"]),
                "cost": res.cost, "ms": res.ms,
            }
            await _save()
            if res.error:
                streak += 1
                if res.error_kind in ("auth", "quota") or streak >= STOP_AFTER:
                    stop = ("api", res.error)
            else:
                streak, have = 0, have + 1
            if on_progress:
                on_progress(have, total)

    errors = sum(1 for rows in results.values() for r in rows.values() if r["error"])
    state["done"] = not stop and not errors and have >= total
    await _save()

    out: dict = {"ts": int(time.time()), "n": len(evals), "models": [], "answered": have, "total": total}
    if stop:
        out["error"], out["reason"] = stop
    for mid in ids:
        rows = list(results[mid].items())
        good = [r for _, r in rows if not r["error"]]
        row = await ctx.db.fetchone("SELECT label, model FROM ai_models WHERE id=?", (mid,))
        out["models"].append({
            "id": mid, "label": (row["label"] or row["model"]) if row else str(mid),
            "passed": sum(r["ok"] for r in good), "errors": len(rows) - len(good),
            "cost": round(sum(r["cost"] for _, r in rows), 6), "ms": sum(r["ms"] for r in good) // max(1, len(good)),
            "failed": [int(k) for k, r in rows if not r["ok"] and not r["error"]][:10],
        })
    await ctx.settings.set("ai_eval_last", out)
    return out


async def report(ctx: AppContext) -> str:
    """Every question with each model's full answer, as a text file ('' when there is nothing to show)."""
    state = ctx.settings.get(KEY) or {}
    evals = await questions(ctx)
    labels = {m["id"]: m["label"] for m in (ctx.settings.get("ai_eval_last") or {}).get("models", []) if "id" in m}
    models = state.get("models") or {}
    if not any(models.values()):
        return ""
    name = {mid: labels.get(int(mid), f"مدل {mid}") for mid in models}
    lines = ["گزارش ارزیابی", ""]
    for mid, rows in models.items():
        good = [r for r in rows.values() if not r["error"]]
        lines.append(f"{name[mid]}: {sum(r['ok'] for r in good)} قبول از {len(good)} جواب"
                     f"، {len(rows) - len(good)} خطا، {len(evals) - len(rows)} پرسیده‌نشده")
    for n, e in enumerate(evals, 1):
        lines += ["", "=" * 40, f"{n}) {e['question']}", f"کلمه‌های لازم: {e['keywords'] or '—'}"]
        for mid, rows in models.items():
            r = rows.get(str(e["id"]))
            if r is None:
                mark = "⏸ پرسیده نشده"
            elif r["error"]:
                mark = f"⚠️ خطا: {r['error']}"
            elif r["ok"]:
                mark = "✅ قبول"
            elif not r["text"]:
                mark = "❌ رد: جوابی پیدا نکرد"
            else:
                mark = f"❌ رد: نبود «{'»، «'.join(r['missing'])}»"
            lines += ["", f"--- {name[mid]} — {mark}"]
            if r and r["text"]:
                lines.append(r["text"])
    return "\n".join(lines) + "\n"
