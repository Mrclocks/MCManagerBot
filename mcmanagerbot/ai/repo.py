"""Local shallow git clone/pull, AST-aware code splitting, compact Repo Map, and safe slice reading.

Keeps a single shallow clone of the configured GitHub repo on disk (`<data_dir>/ai_repo`), updated with a fast
`git fetch` + `git reset --hard` (<1s, zero GitHub API quota). Generates a compact Repo Map (~2-4K tokens) and
indexes both documentation and source code offline with zero LLM token cost.
"""
from __future__ import annotations

import ast
import asyncio
import fnmatch
import hashlib
import logging
import os
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

log = logging.getLogger("mcmanagerbot.ai.repo")

DOC_EXTS = (".md", ".mdx", ".rst")
CODE_EXTS = (
    ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt",
    ".c", ".cpp", ".h", ".hpp", ".cs", ".php", ".rb", ".sh", ".bash",
    ".yml", ".yaml", ".toml", ".json", ".ini", ".conf", ".sql", ".txt",
)
# Indexed by default would mislead the model: test fixtures hold fake answers, a changelog mentions every feature
DEFAULT_EXCLUDES = (
    "tests/*", "test/*", "*/tests/*", "*/test/*", "test_*.py", "*_test.py", "*_test.go", "*.spec.*", "*.test.*",
    "CHANGELOG*", "*/CHANGELOG*", "HISTORY*", "LICENSE*", "*/LICENSE*", ".github/*",
)
# Never handed to the model by READ_FILE, whatever the repo contains
DENY_READ = ("*.env", ".env*", "*/.env*", "*secret*", "*credential*", "*.pem", "*.key", "*id_rsa*", "*.p12", "*.pfx",
             "*passwords*", "*password*.txt", "*.token", "*token*.json", "*token*.txt", "*.sqlite*", "*.db")
# (a template without values explains the configuration, so it may be read)
ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}
SPECIAL_NAMES = {"dockerfile", "makefile", ".env.example"}

SKIP_DIRS = {
    ".git", "node_modules", "venv", ".venv", "env", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "dist", "build", ".next", ".nuxt", "vendor",
    "target", "coverage", ".idea", ".vscode", "htmlcov",
}
SKIP_FILES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock",
    "cargo.lock", "composer.lock", "gemfile.lock", "bun.lock", "bun.lockb", "uv.lock",
}
MAX_SINGLE_FILE_BYTES = 128 * 1024       # skip huge generated/data/translation blobs (>128 KB)
MAX_AVG_LINE_CHARS = 400                 # skip minified / single-line data bundles
MAX_REPO_MAP_CHARS = 12000               # ~3-4K tokens max for the cached repo map
MAX_CODE_CHUNK_LINES = 80
MAX_SLICE_LINES = 120
GIT_TIMEOUT = 120.0
CLONE_TIMEOUT = 600.0                    # the first copy of a big repository takes a while

_JS_GO_SYM_RE = re.compile(
    r"^(?:export\s+)?(?:async\s+)?(?:function|class|interface|type|const|def|func|struct|fn)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.M,
)
_MD_HEAD_RE = re.compile(r"^#{1,3}\s+(.+?)\s*#*\s*$", re.M)


def _base_dir(cfg: Any) -> Path:
    data_dir = getattr(cfg, "data_dir", None)
    return Path(data_dir) if data_dir is not None else Path(cfg.db_path).parent


def _suffix(source: str) -> str:
    return f"_{source}" if source else ""


def repo_dir(cfg: Any, source: str = "") -> Path:
    return _base_dir(cfg) / f"ai_repo{_suffix(source)}"


def repo_map_path(cfg: Any, source: str = "") -> Path:
    return _base_dir(cfg) / f"ai_repo_map{_suffix(source)}.txt"


def git_available() -> bool:
    return shutil.which("git") is not None


def is_doc_file(rel_path: str) -> bool:
    return rel_path.lower().endswith(DOC_EXTS)


def is_code_path(rel_path: str) -> bool:
    p = (rel_path or "").lower()
    if p.startswith(("http://", "https://", "note:", "gh:", "sum:")):
        return False
    name = p.rsplit("/", 1)[-1]
    return name in SPECIAL_NAMES or name.endswith(CODE_EXTS)


def matches_any(rel_path: str, patterns: Iterable[str]) -> bool:
    """fnmatch on the whole path and on the file name (case-insensitive); `dir/*` and a bare `dir` cover the folder."""
    p = (rel_path or "").lower()
    name = p.rsplit("/", 1)[-1]
    for pat in patterns:
        pat = (pat or "").strip().strip("/").lower()
        if not pat:
            continue
        if fnmatch.fnmatch(p, pat) or fnmatch.fnmatch(name, pat):
            return True
        folder = pat[:-2] if pat.endswith("/*") else pat
        if not any(ch in folder for ch in "*?[") and (p.startswith(folder + "/") or f"/{folder}/" in f"/{p}"):
            return True
    return False


def is_secret(rel_path: str) -> bool:
    """A file that may hold keys or passwords: never indexed, never read, never sent to a model."""
    return (rel_path or "").rsplit("/", 1)[-1].lower() not in ENV_TEMPLATES and matches_any(rel_path, DENY_READ)


def excludes_of(cfg_docs: dict) -> tuple[str, ...]:
    """The built-in exclusions plus the admin's own patterns (`exclude` in the docs settings)."""
    extra = cfg_docs.get("exclude") or []
    return DEFAULT_EXCLUDES + tuple(x for x in extra if isinstance(x, str) and x.strip())


def is_indexable_file(rel_path: str, *, include_code: bool = True) -> bool:
    p = PurePosixPath(rel_path)
    if any(part in SKIP_DIRS or (part.startswith(".") and part not in (".github",)) for part in p.parts[:-1]):
        return False
    name_low = p.name.lower()
    if name_low in SKIP_FILES or name_low.endswith((".min.js", ".min.css", ".map")):
        return False
    if is_doc_file(rel_path):
        return True
    if not include_code:
        return False
    if name_low in SPECIAL_NAMES:
        return True
    return name_low.endswith(CODE_EXTS)


# git asks this helper only when the server wants a login. The token itself is in the environment of that one process:
# on the command line every user of the server could read it with `ps`.
_TOKEN_VAR = "MCMANAGERBOT_GIT_TOKEN"
_GIT_LOGIN = ["-c", "credential.helper=", "-c",
              f"credential.helper=!f() {{ echo username=x-access-token; echo \"password=${_TOKEN_VAR}\"; }}; f"]


async def _run_git(args: list[str], *, cwd: Path | None = None, token: str = "",
                   timeout: float = GIT_TIMEOUT) -> tuple[int, str, str]:
    cmd = ["git", *(_GIT_LOGIN if token else []), *args]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if token:
        env[_TOKEN_VAR] = token
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd) if cwd else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.communicate()
        return 124, "", "git timeout"
    except asyncio.CancelledError:                    # the bot is stopping: git must not go on by itself
        proc.kill()
        raise
    return proc.returncode or 0, out_b.decode("utf-8", errors="replace"), err_b.decode("utf-8", errors="replace")


def remove_repo_map(cfg: Any, source: str = "") -> None:
    mp = repo_map_path(cfg, source)
    if mp.exists():
        try:
            mp.unlink()
        except OSError:
            pass


def clear_local_clone(cfg: Any, source: str = "") -> None:
    """Remove the local shallow clone directory and repo map file from disk."""
    target = repo_dir(cfg, source)
    for d in (target, target.with_name(target.name + ".new")):
        shutil.rmtree(d, ignore_errors=True)
    remove_repo_map(cfg, source)


def move_local_clone(cfg: Any, old: str, new: str) -> None:
    """A source got another name (a group that became a supergroup)."""
    for a, b in ((repo_dir(cfg, old), repo_dir(cfg, new)), (repo_map_path(cfg, old), repo_map_path(cfg, new))):
        try:
            if a.exists() and not b.exists():
                a.rename(b)
        except OSError as e:
            log.warning("moving %s failed: %s", a.name, e)       # read again on the next sync


def _meta_file(target: Path) -> Path:
    return target / ".ai_repo_meta"


def _is_clone_of(target: Path, repo: str, branch: str) -> bool:
    if not (target / ".git").is_dir():
        return False
    try:
        return _meta_file(target).read_text(encoding="utf-8", errors="ignore").strip() == f"{repo}|{branch}"
    except OSError:
        return False


PREFERRED_BRANCH = "dev"      # read when no branch is set (a repository without it: its own default branch)


async def auto_branch(cfg: Any, repo: str, token: str = "", source: str = "") -> str:
    """The branch to clone when none is set: PREFERRED_BRANCH if the repository has it, else '' (its default)."""
    rc, out, _ = await _run_git(["ls-remote", "--heads", f"https://github.com/{repo}.git",
                                 f"refs/heads/{PREFERRED_BRANCH}"], token=token)
    if rc == 0:
        return PREFERRED_BRANCH if out.strip() else ""
    # could not ask: stay with the branch of the copy already there
    return PREFERRED_BRANCH if _is_clone_of(repo_dir(cfg, source), repo, PREFERRED_BRANCH) else ""


async def current_head(cfg: Any, repo: str, branch: str = "", source: str = "") -> tuple[str, str] | None:
    """`(head_sha, branch)` of the copy already on disk, or None when there is none of this repository and branch."""
    target = repo_dir(cfg, source)
    if not _is_clone_of(target, repo, branch):
        return None
    rc_sha, sha_out, _ = await _run_git(["rev-parse", "HEAD"], cwd=target)
    if rc_sha != 0 or not sha_out.strip():
        return None
    resolved_branch = branch
    if not resolved_branch:
        rc_br, br_out, _ = await _run_git(["symbolic-ref", "--short", "HEAD"], cwd=target)
        resolved_branch = br_out.strip() if rc_br == 0 and br_out.strip() else "main"
    return sha_out.strip(), resolved_branch


async def sync_local_clone(cfg: Any, repo: str, branch: str = "", token: str = "",
                           source: str = "") -> tuple[str, str] | None:
    """Shallow-clone or fast-update `repo` into `<data_dir>/ai_repo`.

    Returns `(head_sha, resolved_branch)` on success, or `None` if git is unavailable or failed; then the copy that was
    there stays as it is (see `current_head`). Never writes the token to `.git/config`, the command line or logs.
    """
    target = repo_dir(cfg, source)
    if _is_clone_of(target, repo, branch):
        rc, _, err = await _run_git(["fetch", "--depth=1", "origin", branch or "HEAD"], cwd=target, token=token)
        if rc == 0:
            rc, _, err = await _run_git(["reset", "--hard", "FETCH_HEAD"], cwd=target)
        if rc == 0:
            return await current_head(cfg, repo, branch, source)
        log.info("git fetch %s failed (rc=%s), trying a fresh clone: %s", repo, rc, err[:120])
    elif target.exists():                             # another repository's files: useless whatever happens next
        await asyncio.to_thread(shutil.rmtree, target, True)

    # cloned next to the old copy, which is replaced only by a complete new one
    fresh = target.with_name(target.name + ".new")
    await asyncio.to_thread(shutil.rmtree, fresh, True)
    fresh.parent.mkdir(parents=True, exist_ok=True)
    args = ["clone", "--depth=1", "--single-branch"]
    if branch:
        args += ["--branch", branch]
    try:
        rc, _, err = await _run_git([*args, f"https://github.com/{repo}.git", str(fresh)], token=token,
                                    timeout=CLONE_TIMEOUT)
        if rc != 0:
            log.info("git clone %s failed (rc=%s): %s", repo, rc, err[:160])
            return None
        _meta_file(fresh).write_text(f"{repo}|{branch}", encoding="utf-8")
        await asyncio.to_thread(shutil.rmtree, target, True)
        fresh.rename(target)
    except OSError as e:
        log.warning("saving the clone of %s failed: %s", repo, e)
        return None
    finally:
        if fresh.exists():
            shutil.rmtree(fresh, ignore_errors=True)
    return await current_head(cfg, repo, branch, source)


def scan_local_files(cfg: Any, *, docs_path: str = "", include_code: bool = True, source: str = "",
                     excludes: Iterable[str] = DEFAULT_EXCLUDES) -> list[tuple[str, str, str]]:
    """Walk the local repo clone and return sorted `[(rel_path, content_sha, text), ...]`.

    Docs come from `docs_path` (plus Markdown at the repository root, e.g. README); code from everywhere; anything
    matching `excludes` is skipped."""
    excludes = tuple(excludes)
    root = repo_dir(cfg, source)
    if not root.is_dir():
        return []
    prefix = (docs_path or "").strip().strip("/")
    results: list[tuple[str, str, str]] = []

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not (d.startswith(".") and d != ".github"))
        for fname in sorted(filenames):
            if fname == ".ai_repo_meta":
                continue
            full = Path(dirpath) / fname
            rel = full.relative_to(root).as_posix()
            if not is_indexable_file(rel, include_code=include_code) or matches_any(rel, excludes) or is_secret(rel):
                continue
            if is_doc_file(rel) and prefix and "/" in rel and not (rel == prefix or rel.startswith(prefix + "/")):
                continue
            try:
                sz = full.stat().st_size
                if sz == 0 or sz > MAX_SINGLE_FILE_BYTES:
                    continue
                raw = full.read_bytes()
                if b"\x00" in raw[:2048]:          # skip binary files
                    continue
                text = raw.decode("utf-8", errors="replace")
                if len(text) > 4096 and (len(text) / (text.count("\n") + 1)) > MAX_AVG_LINE_CHARS:
                    continue
            except OSError:
                continue
            sha = hashlib.sha1(raw).hexdigest()[:16]
            results.append((rel, sha, text))
    return results


def _split_python_ast(path: str, text: str) -> list[tuple[str, str, str]]:
    """Split a Python file into top-level class/function sections with exact line anchors."""
    lines = text.splitlines()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []

    nodes = [
        n for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and hasattr(n, "lineno") and hasattr(n, "end_lineno")
    ]
    if not nodes:
        return []

    out: list[tuple[str, str, str]] = []
    # Header / module docstring / constants before first def/class
    first_ln = nodes[0].lineno
    if first_ln > 1:
        head = "\n".join(lines[:first_ln - 1]).strip()
        if len(head) >= 40:
            out.append((f"L1-L{first_ln - 1}", f"{path} (header)", f"# {path}:1-{first_ln - 1}\n{head}"))

    for n in nodes:
        start = n.lineno
        end = n.end_lineno or start
        body_lines = lines[start - 1:end]
        # Chunk very large classes/functions into ~MAX_CODE_CHUNK_LINES slices
        if len(body_lines) <= MAX_CODE_CHUNK_LINES + 20:
            anchor = f"L{start}-L{end}"
            snippet = f"# {path}:{start}-{end}\n" + "\n".join(body_lines)
            out.append((anchor, f"{path} · {n.name}", snippet))
        else:
            for i in range(0, len(body_lines), MAX_CODE_CHUNK_LINES):
                s = start + i
                e = min(end, s + MAX_CODE_CHUNK_LINES - 1)
                anchor = f"L{s}-L{e}"
                suf = "" if i == 0 else " (ادامه)"
                snippet = f"# {path}:{s}-{e}\n" + "\n".join(body_lines[i:i + MAX_CODE_CHUNK_LINES])
                out.append((anchor, f"{path} · {n.name}{suf}", snippet))
    return out


def split_code(path: str, text: str) -> list[tuple[str, str, str]]:
    """Split a source/config file into searchable `(anchor, title, body)` sections with `#Lstart-Lend` anchors."""
    text = (text or "").replace("\r\n", "\n")
    if not text.strip():
        return []
    if path.lower().endswith(".py"):
        ast_secs = _split_python_ast(path, text)
        if ast_secs:
            return ast_secs

    lines = text.splitlines()
    out: list[tuple[str, str, str]] = []
    step = MAX_CODE_CHUNK_LINES
    for i in range(0, len(lines), step):
        start = i + 1
        end = min(len(lines), i + step)
        chunk = "\n".join(lines[i:end]).strip()
        if not chunk:
            continue
        anchor = f"L{start}-L{end}"
        title = f"{path} (L{start}-L{end})" if len(lines) > step else path
        out.append((anchor, title, f"# {path}:{start}-{end}\n{chunk}"))
    return out


def extract_symbols(path: str, text: str) -> list[str]:
    """Extract compact symbol names (classes/functions/headings) for the Repo Map."""
    if is_doc_file(path):
        return [m.group(1).strip()[:50] for m in _MD_HEAD_RE.finditer(text)][:8]
    if path.lower().endswith(".py"):
        try:
            tree = ast.parse(text)
            syms = [
                n.name for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and not n.name.startswith("_")
            ]
            return syms[:12]
        except SyntaxError:
            return []
    return list(dict.fromkeys(m.group(1) for m in _JS_GO_SYM_RE.finditer(text)))[:10]


def build_repo_map(files: list[tuple[str, str, str]]) -> str:
    """Build a compact ~2-4K-token map of the repository (paths + top symbols/headings)."""
    lines: list[str] = []
    total = 0
    for path, _, text in sorted(files, key=lambda x: (0 if is_doc_file(x[0]) else 1, x[0])):
        syms = extract_symbols(path, text)
        line = f"{path}: {', '.join(syms)}" if syms else path
        if total + len(line) + 1 > MAX_REPO_MAP_CHARS:
            lines.append("... (more files indexed)")
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def save_repo_map(cfg: Any, text: str, source: str = "") -> None:
    p = repo_map_path(cfg, source)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text or "", encoding="utf-8")


def load_repo_map(cfg: Any, source: str = "") -> str:
    p = repo_map_path(cfg, source)
    try:
        return p.read_text(encoding="utf-8") if p.is_file() else ""
    except OSError:
        return ""


def readable(rel_path: str, excludes: Iterable[str] = DEFAULT_EXCLUDES) -> bool:
    """May READ_FILE show this path? Only files the index itself would take, never secrets or excluded paths."""
    clean = (rel_path or "").strip().lstrip("/")
    if not clean or ".." in PurePosixPath(clean).parts:
        return False
    return (is_indexable_file(clean, include_code=True) and not matches_any(clean, excludes)
            and not is_secret(clean))


def read_local_slice(cfg: Any, rel_path: str, start_line: int = 1, end_line: int = 100, *, source: str = "",
                     excludes: Iterable[str] = DEFAULT_EXCLUDES) -> str | None:
    """Safely read a bounded line range from the local repo clone (blocks traversal, secrets and excluded files)."""
    root = repo_dir(cfg, source).resolve()
    if not root.is_dir():
        return None
    clean = (rel_path or "").strip().lstrip("/")
    if not readable(clean, excludes):
        return None
    target = (root / clean).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    if not target.is_file():
        return None
    try:
        if target.stat().st_size > MAX_SINGLE_FILE_BYTES:
            return None
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    s = max(1, int(start_line))
    e = min(len(lines), max(s, int(end_line)), s + MAX_SLICE_LINES - 1)
    if s > len(lines):
        return None
    numbered = "\n".join(f"{ln}: {lines[ln - 1]}" for ln in range(s, e + 1))
    return f"# {clean}:{s}-{e}\n{numbered}"
