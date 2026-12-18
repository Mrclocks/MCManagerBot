"""AI providers: Anthropic (official + compatible gateways) and OpenAI-compatible HTTP endpoints."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

import anthropic

log = logging.getLogger("mcmanagerbot.ai.providers")


@dataclass(frozen=True)
class ProviderDef:
    key: str
    button: str
    default_url: str       # empty = SDK default (anthropic) or asked from user
    kind: str              # "anthropic" | "openai"
    key_mode: str          # "required" | "optional" | "none"
    ask_url: bool
    guide: str


PROVIDERS: dict[str, ProviderDef] = {p.key: p for p in (
    ProviderDef(
        "anthropic", "🟠 Claude", "", "anthropic", "required", False,
        "<code>platform.claude.com</code> ← ثبت‌نام ← Billing (شارژ پیش‌پرداخت) ← Settings ← API Keys. "
        "کلید با <code>sk-ant-</code> شروع می‌شود. فقط در کشورهای پشتیبانی‌شده‌ی Anthropic.",
    ),
    ProviderDef(
        "claude_gw", "🔁 Claude (واسطه)", "", "anthropic", "required", True,
        "سرویس‌های واسطه‌ای که مدل‌های Claude را با فرمت Anthropic می‌دهند (آدرس + کلید را از پنل همان سرویس بگیرید). "
        "⚠️ رسمی نیستند: سؤال‌های گروه از سرور آن‌ها رد می‌شود و ممکن است مدل واقعی همانی نباشد که ادعا می‌کنند. "
        "پیشنهاد: به‌عنوان 🛟 پشتیبان و با سقف هزینه‌ی کم.",
    ),
    ProviderDef(
        "gemini", "🔵 Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/", "openai", "required", False,
        "<code>aistudio.google.com</code> ← Get API key. طرح رایگان با سقف محدود دارد؛ "
        "در طرح رایگان ممکن است داده‌ها برای بهبود مدل استفاده شوند.",
    ),
    ProviderDef(
        "openai", "⚫️ OpenAI", "https://api.openai.com/v1", "openai", "required", False,
        "<code>platform.openai.com</code> ← Billing ← API keys.",
    ),
    ProviderDef(
        "deepseek", "🐳 DeepSeek", "https://api.deepseek.com/v1", "openai", "required", False,
        "<code>platform.deepseek.com</code> ← API keys. ارزان.",
    ),
    ProviderDef(
        "openrouter", "🔀 OpenRouter", "https://openrouter.ai/api/v1", "openai", "required", False,
        "<code>openrouter.ai</code> ← Keys. یک کلید برای ده‌ها مدل، از جمله چند مدل رایگان.",
    ),
    ProviderDef(
        "groq", "⚡️ Groq", "https://api.groq.com/openai/v1", "openai", "required", False,
        "<code>console.groq.com</code> ← API Keys. طرح رایگان با سقف؛ مدل‌های متن‌باز سریع.",
    ),
    ProviderDef(
        "ollama", "🖥 Ollama", "", "openai", "none", True,
        "مدل روی سرور خودتان؛ فقط آدرس (مثلاً <code>http://127.0.0.1:11434/v1</code>). سرور قوی لازم است.",
    ),
    ProviderDef(
        "custom", "⚙️ سفارشی", "", "openai", "optional", True,
        "هر سرویس سازگار با OpenAI: آدرس + کلید.",
    ),
)}

# Known Claude models: (model_id, label, price_in $/1M, price_out $/1M)
CLAUDE_KNOWN: tuple[tuple[str, str, float, float], ...] = (
    ("claude-haiku-5-5", "⚡️ Haiku 5.5 — ارزان و سریع (پیشنهادی)", 0.10, 0.50),
    ("claude-sonnet-5-5", "⚖️ Sonnet 5.5", 2.00, 10.00),
    ("claude-opus-5-5", "💎 Opus 5.5", 4.00, 20.00),
)
CLAUDE_KNOWN_MAP = {m: (lbl, pin, pout) for m, lbl, pin, pout in CLAUDE_KNOWN}

MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,100}$")
_DATE_SUFFIX_RE = re.compile(r"-\d{8}$")

# In-memory mismatch counter per connection id
MISMATCH_COUNTS: dict[int, int] = {}


@dataclass
class Usage:
    tok_in: int
    tok_out: int
    cache_write: int = 0
    cache_read: int = 0


@dataclass
class Reply:
    text: str
    usage: Usage
    refused: bool = False
    model: str = ""


@dataclass
class ModelInfo:
    model: str
    label: str
    price_in: float | None = None
    price_out: float | None = None
    recommended: bool = False


class ProviderError(Exception):
    """kind: 'auth' | 'quota' | 'rate' | 'network' | 'server' | 'bad_request'."""

    def __init__(self, kind: str, message: str = "", status: int = 0):
        super().__init__(message or kind)
        self.kind = kind
        self.status = status

    def fa(self) -> str:
        base = {
            "auth": "کلید نامعتبر یا بدون دسترسی است",
            "quota": "اعتبار یا سهمیه‌ی سرویس تمام شده است",
            "rate": "سقف درخواست لحظه‌ای سرویس پر شده؛ کمی بعد دوباره تلاش کنید",
            "network": "اتصال به سرور سرویس برقرار نشد",
            "server": "سرور سرویس موقتاً پاسخ نداد",
            "bad_request": "درخواست توسط سرویس پذیرفته نشد",
        }.get(self.kind, "خطای سرویس هوش مصنوعی")
        return f"{base} ({self.status})" if self.status else base


@dataclass
class HttpResponse:
    status: int
    body: Any
    text: str = ""


Transport = Callable[[str, str, dict[str, str], dict | None, float], Awaitable[HttpResponse]]


async def aiohttp_transport(method: str, url: str, headers: dict[str, str],
                            body: dict | None, timeout: float) -> HttpResponse:
    import aiohttp
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout), trust_env=True) as session:
            async with session.request(method, url, headers=headers, json=body) as resp:
                raw = await resp.text()
                try:
                    parsed = json.loads(raw) if raw else None
                except ValueError:
                    parsed = None
                return HttpResponse(resp.status, parsed, raw[:500])
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
        raise ProviderError("network", type(e).__name__) from e


# Replaceable by tests (never touch the network in tests)
TRANSPORT: Transport = aiohttp_transport
ANTHROPIC_CLIENT: Callable[..., Any] = lambda **kw: anthropic.AsyncAnthropic(**kw)


def normalize_base_url(raw: str, *, kind: str = "openai") -> str | None:
    """Validate and normalize a custom base URL.

    Requires https:// (allows http:// only for 127.0.0.1 / localhost).
    Strips trailing '/'; for Anthropic SDK also strips trailing '/v1'.
    """
    u = (raw or "").strip()
    if not u:
        return None
    parsed = urlparse(u)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http":
        if host not in ("127.0.0.1", "localhost"):
            return None
    elif parsed.scheme != "https":
        return None
    if not host:
        return None
    u = u.rstrip("/")
    if kind == "anthropic" and u.lower().endswith("/v1"):
        u = u[:-3].rstrip("/")
    return u


def _conn_opts(conn_row) -> dict[str, Any]:
    raw = conn_row["opts"] if "opts" in conn_row.keys() else "{}"
    if isinstance(raw, dict):
        return dict(raw)
    try:
        val = json.loads(raw or "{}")
        return val if isinstance(val, dict) else {}
    except (ValueError, TypeError):
        return {}


async def _save_opts(db, conn_id: int, opts: dict[str, Any]) -> None:
    if db is not None and conn_id:
        await db.execute("UPDATE ai_conns SET opts=? WHERE id=?", (json.dumps(opts, ensure_ascii=False), conn_id))


def _effective_url(conn_row) -> str:
    pdef = PROVIDERS.get(conn_row["provider"])
    custom = (conn_row["base_url"] or "").strip()
    if custom:
        return custom.rstrip("/")
    return (pdef.default_url if pdef else "").rstrip("/")


def _anthropic_kwargs(conn_row, api_key: str, opts: dict[str, Any], *,
                      timeout: float | None = None, auth_override: str | None = None) -> dict[str, Any]:
    is_gw = conn_row["provider"] == "claude_gw"
    kw: dict[str, Any] = {
        "max_retries": 2 if is_gw else 1,
        "timeout": timeout if timeout is not None else (60.0 if is_gw else 40.0),
    }
    url = _effective_url(conn_row)
    if url:
        kw["base_url"] = url
    auth_mode = auth_override or opts.get("auth") or "x-api-key"
    if auth_mode == "bearer":
        kw["auth_token"] = api_key
    else:
        kw["api_key"] = api_key
    return kw


def _map_anthropic_error(e: Exception) -> ProviderError:
    if isinstance(e, ProviderError):
        return e
    if isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return ProviderError("auth", str(e)[:200], getattr(e, "status_code", 401) or 401)
    if isinstance(e, anthropic.RateLimitError):
        return ProviderError("rate", str(e)[:200], getattr(e, "status_code", 429) or 429)
    if isinstance(e, anthropic.APIStatusError):
        st = getattr(e, "status_code", 0) or 0
        if st == 402:
            return ProviderError("quota", str(e)[:200], st)
        if st >= 500:
            return ProviderError("server", str(e)[:200], st)
        return ProviderError("bad_request", str(e)[:200], st)
    if isinstance(e, (anthropic.APIConnectionError, anthropic.APITimeoutError)):
        return ProviderError("network", type(e).__name__)
    return ProviderError("server", type(e).__name__)


def _map_http_status(status: int, body: Any, raw: str = "") -> ProviderError:
    msg = ""
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = str(err.get("message") or "")[:200]
        elif isinstance(err, str):
            msg = err[:200]
        elif body.get("message"):
            msg = str(body["message"])[:200]
    if not msg:
        msg = raw[:200]
    if status in (401, 403):
        return ProviderError("auth", msg, status)
    if status == 402:
        return ProviderError("quota", msg, status)
    if status == 429:
        return ProviderError("rate", msg, status)
    if status >= 500:
        return ProviderError("server", msg, status)
    return ProviderError("bad_request", msg, status)


def _norm_model_id(name: str) -> str:
    return _DATE_SUFFIX_RE.sub("", (name or "").strip().lower())


def _claude_model_info(model_id: str, display_name: str = "", *, is_gw: bool = False) -> ModelInfo:
    if model_id in CLAUDE_KNOWN_MAP:
        lbl, pin, pout = CLAUDE_KNOWN_MAP[model_id]
        # Gateway prices differ from Anthropic's: never prefill prices for claude_gw
        return ModelInfo(model_id, lbl, None if is_gw else pin, None if is_gw else pout, recommended=True)
    return ModelInfo(model_id, display_name or model_id, None, None, recommended=False)


def _fallback_claude_models(*, is_gw: bool) -> list[ModelInfo]:
    return [
        ModelInfo(mid, lbl, None if is_gw else pin, None if is_gw else pout, recommended=True)
        for mid, lbl, pin, pout in CLAUDE_KNOWN
    ]


def _extract_openrouter_price(item: dict) -> tuple[float | None, float | None]:
    pricing = item.get("pricing")
    if not isinstance(pricing, dict):
        return None, None
    try:
        pin = float(pricing["prompt"]) * 1_000_000 if pricing.get("prompt") is not None else None
        pout = float(pricing["completion"]) * 1_000_000 if pricing.get("completion") is not None else None
        if pin is not None and pin < 0:
            pin = None
        if pout is not None and pout < 0:
            pout = None
        return pin, pout
    except (ValueError, TypeError):
        return None, None


async def fetch_models(conn_row, *, api_key: str = "", db=None) -> tuple[list[ModelInfo], bool]:
    """Fetch available models. Returns (models, used_fallback)."""
    provider = conn_row["provider"]
    pdef = PROVIDERS.get(provider)
    kind = pdef.kind if pdef else "openai"
    opts = _conn_opts(conn_row)
    conn_id = conn_row["id"] if "id" in conn_row.keys() else 0

    if kind == "anthropic":
        is_gw = provider == "claude_gw"
        try:
            client = ANTHROPIC_CLIENT(**_anthropic_kwargs(conn_row, api_key, opts))
            page = await client.models.list()
            items = list(getattr(page, "data", None) or page or [])
        except Exception as e:
            err = _map_anthropic_error(e)
            # Only fall back when the gateway lacks a models endpoint (4xx bad_request / 404);
            # auth, network, server, rate, and quota errors must fail loudly.
            if err.kind != "bad_request":
                raise err
            opts["models_api"] = False
            await _save_opts(db, conn_id, opts)
            return _fallback_claude_models(is_gw=is_gw), True
        if not items:
            opts["models_api"] = False
            await _save_opts(db, conn_id, opts)
            return _fallback_claude_models(is_gw=is_gw), True
        out: list[ModelInfo] = []
        seen: set[str] = set()
        for it in items:
            mid = getattr(it, "id", None) or (it.get("id") if isinstance(it, dict) else None)
            if not mid or mid in seen:
                continue
            seen.add(mid)
            disp = getattr(it, "display_name", None) or (it.get("display_name") if isinstance(it, dict) else "") or mid
            out.append(_claude_model_info(mid, disp, is_gw=is_gw))
        out.sort(key=lambda m: (0 if m.recommended else 1, m.label))
        return out, False

    # OpenAI-compatible
    url = _effective_url(conn_row)
    if not url:
        raise ProviderError("bad_request", "missing base_url")
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    resp = await TRANSPORT("GET", f"{url}/models", headers, None, 20.0)
    if not (200 <= resp.status < 300):
        raise _map_http_status(resp.status, resp.body, resp.text)
    data = resp.body.get("data") if isinstance(resp.body, dict) else (resp.body if isinstance(resp.body, list) else [])
    if not isinstance(data, list):
        data = []
    out = []
    seen = set()
    for it in data:
        if not isinstance(it, dict):
            continue
        mid = str(it.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        label = str(it.get("name") or mid).strip()
        pin, pout = _extract_openrouter_price(it) if provider == "openrouter" else (None, None)
        out.append(ModelInfo(mid, label, pin, pout, recommended=False))
    return out, False


async def list_models(conn_row, *, api_key: str = "", db=None) -> list[tuple[str, str]]:
    """Return [(model_id, label), ...] for a connection."""
    models, _ = await fetch_models(conn_row, api_key=api_key, db=db)
    return [(m.model, m.label) for m in models]


async def _probe_anthropic(row_copy: dict, api_key: str, opts: dict[str, Any]) -> None:
    """Verify an Anthropic connection with a 1-token messages.create call when models.list() fell back."""
    client = ANTHROPIC_CLIENT(**_anthropic_kwargs(row_copy, api_key, opts))
    last_err: ProviderError | None = None
    for mid, _, _, _ in CLAUDE_KNOWN:
        try:
            await client.messages.create(
                model=mid,
                max_tokens=1,
                messages=[{"role": "user", "content": "hi"}],
            )
            return
        except Exception as e:
            err = _map_anthropic_error(e)
            if err.status == 404:
                last_err = err
                continue
            raise err
    if last_err is not None:
        raise last_err


async def check(conn_row, *, api_key: str = "", db=None) -> tuple[int, list[ModelInfo]]:
    """Verify connection and fetch models. Auto-detects x-api-key vs Bearer for Anthropic gateways.

    Returns (model_count, models). Raises ProviderError on failure.
    """
    provider = conn_row["provider"]
    pdef = PROVIDERS.get(provider)
    kind = pdef.kind if pdef else "openai"
    opts = _conn_opts(conn_row)
    conn_id = conn_row["id"] if "id" in conn_row.keys() else 0

    async def _merge_save_auth(mode: str) -> None:
        if db is not None and conn_id:
            fresh = await db.fetchone("SELECT opts FROM ai_conns WHERE id=?", (conn_id,))
            merged = _conn_opts(fresh) if fresh else dict(opts)
            if merged.get("auth") != mode:
                merged["auth"] = mode
                await _save_opts(db, conn_id, merged)

    if kind == "anthropic":
        # Auth header auto-detection: try x-api-key first, on auth error retry once with Bearer
        first_mode = opts.get("auth") or "x-api-key"

        async def _try_mode(mode: str) -> list[ModelInfo]:
            mode_opts = {**opts, "auth": mode}
            row_copy = dict(conn_row)
            row_copy["opts"] = json.dumps(mode_opts)
            models, used_fallback = await fetch_models(row_copy, api_key=api_key, db=db)
            if used_fallback:
                await _probe_anthropic(row_copy, api_key, mode_opts)
            return models

        try:
            models = await _try_mode(first_mode)
            await _merge_save_auth(first_mode)
            return len(models), models
        except ProviderError as e:
            if e.kind != "auth":
                raise
            alt_mode = "bearer" if first_mode == "x-api-key" else "x-api-key"
            models = await _try_mode(alt_mode)
            await _merge_save_auth(alt_mode)
            return len(models), models

    models, _ = await fetch_models(conn_row, api_key=api_key, db=db)
    return len(models), models


_OUTPUT_CONFIG_HINTS = ("output_config", "effort", "json_schema", "structured")
_THINK_RE = re.compile(r"<think(?:ing)?>.*?(?:</think(?:ing)?>|$)", re.S | re.I)
EFFORT_LEVELS = ("low", "medium", "high")


def strip_reasoning(text: str) -> str:
    """Remove <think>...</think> reasoning that open models (DeepSeek-R1, Qwen, ...) put before the answer."""
    return _THINK_RE.sub("", text or "").strip()


async def complete(
    conn_row,
    model: str,
    system: str,
    cached_prefix: str,
    user: str,
    *,
    api_key: str = "",
    max_tokens: int = 3000,
    timeout: float | None = None,
    output_schema: dict | None = None,
    db=None,
) -> Reply:
    """Run a single completion against the connection's provider."""
    provider = conn_row["provider"]
    pdef = PROVIDERS.get(provider)
    kind = pdef.kind if pdef else "openai"
    opts = _conn_opts(conn_row)
    conn_id = conn_row["id"] if "id" in conn_row.keys() else 0
    full_system = f"{system}\n\n{cached_prefix}".strip() if cached_prefix else system

    if kind == "anthropic":
        client = ANTHROPIC_CLIENT(**_anthropic_kwargs(conn_row, api_key, opts, timeout=timeout))

        async def _call_anthropic(use_cache: bool, use_effort: bool, use_structured: bool):
            sys_block: dict[str, Any] = {"type": "text", "text": full_system}
            if use_cache:
                sys_block["cache_control"] = {"type": "ephemeral"}
            kw: dict[str, Any] = {
                "model": model,
                "max_tokens": max_tokens,
                "system": [sys_block],
                "messages": [{"role": "user", "content": user}],
            }
            oc: dict[str, Any] = {}
            if use_effort:
                oc["effort"] = effort_level
            if use_structured and output_schema is not None:
                oc["format"] = {"type": "json_schema", "schema": output_schema}
            if oc:
                kw["output_config"] = oc
            return await client.messages.create(**kw)

        use_cache = bool(opts.get("cache", True))
        # No effort hint by default: "low" made answers shallow. An explicit opts["effort_level"] still applies.
        effort_level = str(opts.get("effort_level") or "")
        use_effort = bool(opts.get("effort", True)) and effort_level in EFFORT_LEVELS
        use_structured = bool(opts.get("structured", True))

        resp = None
        for _ in range(3):
            try:
                resp = await _call_anthropic(use_cache, use_effort, use_structured)
                break
            except Exception as e:
                err = _map_anthropic_error(e)
                if err.kind == "bad_request" and err.status == 400:
                    msg_lower = str(e).lower()
                    if use_cache and "cache_control" in msg_lower:
                        use_cache = False
                        opts["cache"] = False
                        await _save_opts(db, conn_id, opts)
                        continue
                    if (use_effort or (use_structured and output_schema is not None)) and any(
                        h in msg_lower for h in _OUTPUT_CONFIG_HINTS
                    ):
                        use_effort = False
                        use_structured = False
                        opts["effort"] = False
                        opts["structured"] = False
                        await _save_opts(db, conn_id, opts)
                        continue
                raise err

        assert resp is not None
        u = getattr(resp, "usage", None)
        usage = Usage(
            tok_in=int(getattr(u, "input_tokens", 0) or 0),
            tok_out=int(getattr(u, "output_tokens", 0) or 0),
            cache_write=int(getattr(u, "cache_creation_input_tokens", 0) or 0),
            cache_read=int(getattr(u, "cache_read_input_tokens", 0) or 0),
        )
        resp_model = str(getattr(resp, "model", "") or "")
        if resp_model and not _norm_model_id(resp_model).startswith(_norm_model_id(model)):
            MISMATCH_COUNTS[conn_id] = MISMATCH_COUNTS.get(conn_id, 0) + 1
            warn = f"⚠️ مدل درخواستی {model} بود ولی پاسخ از {resp_model} آمد"
            if db is not None and conn_id:
                await db.execute("UPDATE ai_conns SET last_error=? WHERE id=?", (warn, conn_id))

        stop_reason = getattr(resp, "stop_reason", None)
        if stop_reason == "refusal":
            return Reply(text="", usage=usage, refused=True, model=resp_model)

        parts: list[str] = []
        for block in getattr(resp, "content", None) or []:
            if getattr(block, "type", None) == "text":
                parts.append(getattr(block, "text", "") or "")
        return Reply(text=strip_reasoning("".join(parts)), usage=usage, refused=False, model=resp_model)

    # OpenAI-compatible HTTP
    url = _effective_url(conn_row)
    if not url:
        raise ProviderError("bad_request", "missing base_url")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": full_system},
            {"role": "user", "content": user},
        ],
    }
    # Reasoning models spend part of the budget thinking before they write: give them room or the answer is empty.
    out_budget = max(max_tokens, 4096)
    if provider == "openai":
        payload["max_completion_tokens"] = out_budget     # OpenAI's reasoning models reject max_tokens
    else:
        payload["max_tokens"] = out_budget
    resp = await TRANSPORT("POST", f"{url}/chat/completions", headers, payload, timeout or 40.0)
    if not (200 <= resp.status < 300):
        raise _map_http_status(resp.status, resp.body, resp.text)
    if not isinstance(resp.body, dict):
        raise ProviderError("server", "invalid json response", resp.status)
    choices = resp.body.get("choices") or []
    if not choices:
        raise ProviderError("server", "empty choices", resp.status)
    choice = choices[0]
    msg = choice.get("message") or {}
    if msg.get("refusal") or choice.get("finish_reason") == "content_filter":
        u = resp.body.get("usage") or {}
        return Reply(
            text="",
            usage=Usage(tok_in=int(u.get("prompt_tokens") or 0), tok_out=int(u.get("completion_tokens") or 0)),
            refused=True,
            model=str(resp.body.get("model") or ""),
        )
    content = msg.get("content") or ""
    if isinstance(content, list):
        content = "".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    u = resp.body.get("usage") or {}
    usage = Usage(
        tok_in=int(u.get("prompt_tokens") or 0),
        tok_out=int(u.get("completion_tokens") or 0),
    )
    return Reply(text=strip_reasoning(str(content)), usage=usage, refused=False, model=str(resp.body.get("model") or ""))
