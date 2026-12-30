"""AI providers: Anthropic (official + compatible gateways) and OpenAI-compatible HTTP endpoints."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import hashlib
from dataclasses import dataclass, field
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
    ("claude-sonnet-5-6", "⚖️ Sonnet 5.6", 2.00, 10.00),
    ("claude-opus-5-6", "💎 Opus 5.6", 4.00, 20.00),
    ("claude-sonnet-5-5", "⚖️ Sonnet 5.5", 2.00, 10.00),
    ("claude-opus-5-5", "💎 Opus 5.5", 4.00, 20.00),
)
CLAUDE_KNOWN_MAP = {m: (lbl, pin, pout) for m, lbl, pin, pout in CLAUDE_KNOWN}

MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,100}$")
_DATE_SUFFIX_RE = re.compile(r"-\d{8}$")


@dataclass
class Usage:
    tok_in: int
    tok_out: int
    cache_write: int = 0
    cache_read: int = 0
    cache_write_1h: int = 0          # the part of `cache_write` kept for an hour (it costs more)


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class Reply:
    text: str
    usage: Usage
    refused: bool = False
    truncated: bool = False          # stopped at the length limit: the end is missing
    model: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class ModelInfo:
    model: str
    label: str
    price_in: float | None = None
    price_out: float | None = None
    recommended: bool = False


class ProviderError(Exception):
    """kind: 'auth' | 'quota' | 'rate' | 'network' | 'server' | 'bad_request' | 'tools_unsupported' |
    'images_unsupported'."""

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
            "tools_unsupported": "این مدل ابزار (tool calling) را پشتیبانی نمی‌کند",
            "images_unsupported": "این مدل تصویر را پشتیبانی نمی‌کند",
        }.get(self.kind, "خطای سرویس هوش مصنوعی")
        return f"{base} ({self.status})" if self.status else base


@dataclass
class HttpResponse:
    status: int
    body: Any
    text: str = ""


Transport = Callable[[str, str, dict[str, str], dict | None, float], Awaitable[HttpResponse]]


_SESSION: Any = None                 # one aiohttp session (connection reuse across the rounds of an answer)
_ANTHROPIC_CLIENTS: dict[tuple, Any] = {}
MAX_CLIENTS = 16


async def _session():
    import aiohttp
    global _SESSION
    loop = asyncio.get_running_loop()
    if _SESSION is None or _SESSION.closed or getattr(_SESSION, "_loop", loop) is not loop:
        _SESSION = aiohttp.ClientSession(trust_env=True)
    return _SESSION


async def close_clients() -> None:
    """Close the shared HTTP session and cached SDK clients (shutdown)."""
    global _SESSION
    if _SESSION is not None and not _SESSION.closed:
        await _SESSION.close()
    _SESSION = None
    clients = list(_ANTHROPIC_CLIENTS.values())
    _ANTHROPIC_CLIENTS.clear()
    for c in clients:
        close = getattr(c, "close", None)
        if close is not None:
            try:
                await close()
            except Exception:
                pass


async def aiohttp_transport(method: str, url: str, headers: dict[str, str],
                            body: dict | None, timeout: float) -> HttpResponse:
    import aiohttp
    try:
        session = await _session()
        async with session.request(method, url, headers=headers, json=body,
                                   timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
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


def _anthropic_client(kw: dict[str, Any]):
    """A cached SDK client per (factory, endpoint, credentials, timeout): keeps connections warm between rounds."""
    cred = kw.get("api_key") or kw.get("auth_token") or ""
    key = (id(ANTHROPIC_CLIENT), kw.get("base_url"), "bearer" if "auth_token" in kw else "key",
           hashlib.sha256(cred.encode()).hexdigest(), kw.get("timeout"), kw.get("max_retries"))
    client = _ANTHROPIC_CLIENTS.get(key)
    if client is None:
        if len(_ANTHROPIC_CLIENTS) >= MAX_CLIENTS:
            _ANTHROPIC_CLIENTS.clear()
        client = _ANTHROPIC_CLIENTS[key] = ANTHROPIC_CLIENT(**kw)
    return client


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
            client = _anthropic_client(_anthropic_kwargs(conn_row, api_key, opts))
            page = await client.models.list()
            items = list(getattr(page, "data", None) or page or [])
        except Exception as e:
            err = _map_anthropic_error(e)
            # Only fall back when the gateway lacks a models endpoint (4xx bad_request / 404);
            # auth, network, server, rate, and quota errors must fail loudly.
            if err.kind != "bad_request":
                raise err from e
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


async def _probe_anthropic(row_copy: dict, api_key: str, opts: dict[str, Any]) -> None:
    """Verify an Anthropic connection with a 1-token messages.create call when models.list() fell back."""
    client = _anthropic_client(_anthropic_kwargs(row_copy, api_key, opts))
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
            raise err from e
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


# ---- chat: one turn of a conversation, optionally with tools and images ----------------------------------------------
# Neutral message format used by ai/answer.py (converted here for each API):
#   {"role": "user", "text": str, "images": [(media_type, base64)]}
#   {"role": "assistant", "text": str, "tool_calls": [ToolCall]}
#   {"role": "tool", "results": [(tool_call_id, text)]}
# Tool spec: {"name": str, "description": str, "parameters": <JSON schema>}

_OUTPUT_CONFIG_HINTS = ("output_config", "effort")
_TOOL_HINTS = ("tool", "function")
_IMAGE_HINTS = ("image", "vision", "multimodal")
_THINK_RE = re.compile(r"<think(?:ing)?>.*?(?:</think(?:ing)?>|$)", re.S | re.I)
EFFORT_LEVELS = ("low", "medium", "high")
CLAUDE_MAX_TOKENS = 8000


def strip_reasoning(text: str) -> str:
    """Remove <think>...</think> reasoning that open models (DeepSeek-R1, Qwen, ...) put before the answer."""
    s = _THINK_RE.sub("", text or "")
    # a closing tag alone: what is before it was the reasoning (or a first draft of the answer)
    parts = re.split(r"</think(?:ing)?>", s, flags=re.I)
    return (parts[-1].strip() or parts[0]).strip()


def supports_tools(conn_row) -> bool:
    """Native tool calling, until the provider once refused it (then the text protocol is used)."""
    return bool(_conn_opts(conn_row).get("tools", True))


async def _remember(db, conn_id: int, opts: dict[str, Any], **changes: Any) -> None:
    opts.update(changes)
    await _save_opts(db, conn_id, opts)


def _anthropic_messages(messages: list[dict[str, Any]], use_cache: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, m in enumerate(messages):
        role = m["role"]
        if role == "user":
            images = m.get("images") or []
            # a second cache breakpoint on the first user turn (retrieved sections) helps the following tool rounds
            cache_here = use_cache and i == 0 and len(messages) > 1
            if not images and not cache_here:
                out.append({"role": "user", "content": m.get("text", "")})
                continue
            blocks: list[dict[str, Any]] = [
                {"type": "image", "source": {"type": "base64", "media_type": mt, "data": data}} for mt, data in images
            ]
            text_block: dict[str, Any] = {"type": "text", "text": m.get("text", "") or "…"}
            if cache_here:
                text_block["cache_control"] = {"type": "ephemeral"}
            blocks.append(text_block)
            out.append({"role": "user", "content": blocks})
        elif role == "assistant":
            blocks = []
            if m.get("text"):
                blocks.append({"type": "text", "text": m["text"]})
            for tc in m.get("tool_calls") or []:
                blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.args})
            out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "…"}]})
        elif role == "tool":
            out.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": text} for tid, text in m["results"]
            ]})
    return out


def _openai_messages(system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for m in messages:
        role = m["role"]
        if role == "user":
            images = m.get("images") or []
            if images:
                content: Any = [{"type": "text", "text": m.get("text", "")}] + [
                    {"type": "image_url", "image_url": {"url": f"data:{mt};base64,{data}"}} for mt, data in images
                ]
            else:
                content = m.get("text", "")
            out.append({"role": "user", "content": content})
        elif role == "assistant":
            msg: dict[str, Any] = {"role": "assistant", "content": m.get("text") or None}
            if m.get("tool_calls"):
                msg["tool_calls"] = [
                    {"id": tc.id, "type": "function",
                     "function": {"name": tc.name, "arguments": json.dumps(tc.args, ensure_ascii=False)}}
                    for tc in m["tool_calls"]
                ]
            out.append(msg)
        elif role == "tool":
            for tid, text in m["results"]:
                out.append({"role": "tool", "tool_call_id": tid, "content": text})
    return out


def _classify_400(msg_lower: str, *, tools: bool, images: bool) -> str | None:
    if tools and any(h in msg_lower for h in _TOOL_HINTS):
        return "tools_unsupported"
    if images and any(h in msg_lower for h in _IMAGE_HINTS):
        return "images_unsupported"
    return None


async def chat(
    conn_row,
    model: str,
    system: str,
    cached_prefix: str,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    tool_choice_none: bool = False,
    api_key: str = "",
    max_tokens: int | None = None,
    timeout: float | None = None,
    db=None,
    effort: str | None = None,
    cache_ttl: str | None = None,
) -> Reply:
    """Run one model turn. Raises ProviderError ('tools_unsupported' / 'images_unsupported' when the provider refuses
    those, so the caller can fall back). `effort` (low/medium/high) sets how long Claude thinks before answering;
    `cache_ttl` "1h" keeps the cached system prefix for an hour (sparse group questions outlive the 5-minute default)."""
    provider = conn_row["provider"]
    pdef = PROVIDERS.get(provider)
    kind = pdef.kind if pdef else "openai"
    opts = _conn_opts(conn_row)
    conn_id = conn_row["id"] if "id" in conn_row.keys() else 0
    full_system = f"{system}\n\n{cached_prefix}".strip() if cached_prefix else system
    has_images = any(m.get("images") for m in messages if m["role"] == "user")

    if kind == "anthropic":
        client = _anthropic_client(_anthropic_kwargs(conn_row, api_key, opts, timeout=timeout))
        use_cache = bool(opts.get("cache", True))
        effort_level = str(effort or opts.get("effort_level") or "")
        use_effort = bool(opts.get("effort", True)) and effort_level in EFFORT_LEVELS
        use_ttl = cache_ttl == "1h" and bool(opts.get("cache_ttl", True))

        async def _call():
            sys_block: dict[str, Any] = {"type": "text", "text": full_system}
            if use_cache:
                sys_block["cache_control"] = {"type": "ephemeral", "ttl": "1h"} if use_ttl else {"type": "ephemeral"}
            kw: dict[str, Any] = {
                "model": model,
                "max_tokens": max_tokens or CLAUDE_MAX_TOKENS,     # thinking is paid from it too
                "system": [sys_block],
                "messages": _anthropic_messages(messages, use_cache),
            }
            if tools:
                kw["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                               for t in tools]
                if tool_choice_none:          # last round: the tools stay declared (earlier turns use them) but unused
                    kw["tool_choice"] = {"type": "none"}
            if use_effort:
                kw["output_config"] = {"effort": effort_level}
            return await client.messages.create(**kw)

        resp = None
        for _ in range(4):                    # ttl, cache_control and effort may each be refused once
            try:
                resp = await _call()
                break
            except Exception as e:
                err = _map_anthropic_error(e)
                if err.kind == "bad_request" and err.status == 400:
                    msg_lower = str(e).lower()
                    if use_cache and use_ttl and "ttl" in msg_lower:
                        use_ttl = False
                        await _remember(db, conn_id, opts, cache_ttl=False)
                        continue
                    if use_cache and "cache_control" in msg_lower:
                        use_cache = False
                        await _remember(db, conn_id, opts, cache=False)
                        continue
                    if use_effort and any(h in msg_lower for h in _OUTPUT_CONFIG_HINTS):
                        use_effort = False
                        await _remember(db, conn_id, opts, effort=False)
                        continue
                    special = _classify_400(msg_lower, tools=bool(tools), images=has_images)
                    if special == "tools_unsupported":
                        await _remember(db, conn_id, opts, tools=False)
                    if special:
                        raise ProviderError(special, str(e)[:200], 400) from e
                raise err from e

        assert resp is not None
        u = getattr(resp, "usage", None)
        usage = Usage(
            tok_in=int(getattr(u, "input_tokens", 0) or 0),
            tok_out=int(getattr(u, "output_tokens", 0) or 0),
            cache_write=int(getattr(u, "cache_creation_input_tokens", 0) or 0),
            cache_read=int(getattr(u, "cache_read_input_tokens", 0) or 0),
        )
        by_ttl = getattr(u, "cache_creation", None)      # (a gateway may leave the details out)
        usage.cache_write_1h = int(getattr(by_ttl, "ephemeral_1h_input_tokens", 0) or 0) if by_ttl is not None else \
            (usage.cache_write if use_cache and use_ttl else 0)
        resp_model = str(getattr(resp, "model", "") or "")
        if resp_model and not _norm_model_id(resp_model).startswith(_norm_model_id(model)):
            if db is not None and conn_id:
                await db.execute("UPDATE ai_conns SET last_error=? WHERE id=?",
                                 (f"⚠️ مدل درخواستی {model} بود ولی پاسخ از {resp_model} آمد", conn_id))
        if getattr(resp, "stop_reason", None) == "refusal":
            return Reply(text="", usage=usage, refused=True, model=resp_model)
        parts: list[str] = []
        calls: list[ToolCall] = []
        for block in getattr(resp, "content", None) or []:
            btype = getattr(block, "type", None)
            if btype == "text":
                parts.append(getattr(block, "text", "") or "")
            elif btype == "tool_use":
                args = getattr(block, "input", None)
                calls.append(ToolCall(str(getattr(block, "id", "")), str(getattr(block, "name", "")),
                                      args if isinstance(args, dict) else {}))
        return Reply(text=strip_reasoning("".join(parts)), usage=usage, model=resp_model, tool_calls=calls,
                     truncated=getattr(resp, "stop_reason", None) == "max_tokens")

    # OpenAI-compatible HTTP
    url = _effective_url(conn_row)
    if not url:
        raise ProviderError("bad_request", "missing base_url")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload: dict[str, Any] = {"model": model, "messages": _openai_messages(full_system, messages)}
    # Reasoning models spend part of the budget thinking before they write: give them room or the answer is empty.
    out_budget = max(max_tokens or 0, 4096)
    if provider == "openai":
        payload["max_completion_tokens"] = out_budget     # OpenAI's reasoning models reject max_tokens
    else:
        payload["max_tokens"] = out_budget
    if tools:
        payload["tools"] = [{"type": "function", "function": t} for t in tools]
        if tool_choice_none:
            payload["tool_choice"] = "none"
    resp = await TRANSPORT("POST", f"{url}/chat/completions", headers, payload, timeout or 60.0)
    if not (200 <= resp.status < 300):
        err = _map_http_status(resp.status, resp.body, resp.text)
        if resp.status in (400, 404, 422):
            special = _classify_400(f"{err} {resp.text}".lower(), tools=bool(tools), images=has_images)
            if special == "tools_unsupported":
                await _remember(db, conn_id, opts, tools=False)
            if special:
                raise ProviderError(special, str(err)[:200], resp.status)
        raise err
    if not isinstance(resp.body, dict):
        raise ProviderError("server", "invalid json response", resp.status)
    choices = resp.body.get("choices") or []
    if not choices:
        raise ProviderError("server", "empty choices", resp.status)
    choice = choices[0]
    msg = choice.get("message") or {}
    u = resp.body.get("usage") or {}
    usage = Usage(tok_in=int(u.get("prompt_tokens") or 0), tok_out=int(u.get("completion_tokens") or 0))
    resp_model = str(resp.body.get("model") or "")
    if msg.get("refusal") or choice.get("finish_reason") == "content_filter":
        return Reply(text="", usage=usage, refused=True, model=resp_model)
    content = msg.get("content") or ""
    if isinstance(content, list):
        content = "".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {}
        calls.append(ToolCall(str(tc.get("id") or ""), str(fn.get("name") or ""), args if isinstance(args, dict) else {}))
    return Reply(text=strip_reasoning(str(content)), usage=usage, model=resp_model, tool_calls=calls,
                 truncated=choice.get("finish_reason") == "length")


async def embed(conn_row, model: str, texts: list[str], *, api_key: str = "") -> tuple[list[list[float]], int]:
    """Embeddings through an OpenAI-compatible `/embeddings` endpoint. Returns (vectors, prompt tokens)."""
    pdef = PROVIDERS.get(conn_row["provider"])
    if pdef is None or pdef.kind != "openai":
        raise ProviderError("bad_request", "embeddings need an OpenAI-compatible connection")
    url = _effective_url(conn_row)
    if not url:
        raise ProviderError("bad_request", "missing base_url")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    resp = await TRANSPORT("POST", f"{url}/embeddings", headers, {"model": model, "input": texts}, 60.0)
    if not (200 <= resp.status < 300):
        raise _map_http_status(resp.status, resp.body, resp.text)
    data = (resp.body or {}).get("data") if isinstance(resp.body, dict) else None
    if not isinstance(data, list) or len(data) != len(texts):
        raise ProviderError("server", "invalid embeddings response", resp.status)
    vecs = [[float(x) for x in (d.get("embedding") or [])] for d in sorted(data, key=lambda d: d.get("index", 0))]
    tokens = int(((resp.body.get("usage") or {}).get("prompt_tokens")) or sum(len(t) // 3 for t in texts))
    return vecs, tokens
