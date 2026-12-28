"""Small adapters for Qwen and AMap.

Keys are deliberately read only from the environment.  Empty keys keep the
demo deterministic, which also makes local tests independent from a network.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import json
import hashlib
import os
from pathlib import Path
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import httpx

from backend import observability


ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Load simple KEY=VALUE lines without overwriting shell variables."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if value[:1] in {"'", '"'} and value[-1:] == value[:1]:
            value = value[1:-1]
        os.environ.setdefault(key, value)


load_dotenv()

QWEN_API_KEY = os.getenv("QWEN_API_KEY") or os.getenv("DASHSCOPE_API_KEY", "")
QWEN_BASE_URL = os.getenv("QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
QWEN_MODEL = os.getenv("QWEN_MODEL", "qwen-plus")
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "12"))
AMAP_WEB_KEY = os.getenv("AMAP_WEB_KEY") or os.getenv("AMAP_KEY", "")
AMAP_JS_KEY = os.getenv("AMAP_JS_KEY", "")
AMAP_SECURITY_CODE = os.getenv("AMAP_SECURITY_CODE", "")
SHIP_FROM_ADDRESS = os.getenv("SHIP_FROM_ADDRESS", "上海市浦东新区世纪大道1号")
TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")
_qwen_override: ContextVar[dict | None] = ContextVar("qwen_override", default=None)


@contextmanager
def qwen_override(*, api_key: str | None = None, base_url: str | None = None,
                  model: str | None = None, timeout: float | None = None):
    """Temporarily override Qwen endpoint/credentials within the current execution context."""
    current = dict(_qwen_override.get() or {})
    if api_key is not None:
        current["api_key"] = api_key
    if base_url is not None:
        current["base_url"] = base_url
    if model is not None:
        current["model"] = model
    if timeout is not None:
        current["timeout"] = timeout
    token = _qwen_override.set(current)
    try:
        yield current
    finally:
        _qwen_override.reset(token)


def _active_qwen_settings(model_override: str | None = None) -> tuple[str, str, str, float]:
    ov = _qwen_override.get() or {}
    exp_cfg = observability.current_experiment_config()
    api_key = ov["api_key"] if "api_key" in ov else QWEN_API_KEY
    base_url = ov["base_url"] if "base_url" in ov else QWEN_BASE_URL
    model = model_override or ov.get("model") or exp_cfg.get("model_override") or QWEN_MODEL
    timeout = float(ov["timeout"]) if "timeout" in ov else LLM_TIMEOUT
    return api_key, base_url, model, timeout


def runtime_revision() -> str:
    """Detect changed backend sources or .env without publishing credentials."""
    digest = hashlib.sha256()
    for path in sorted((ROOT / "backend").glob("*.py")):
        digest.update(path.read_bytes())
    env_file = ROOT / ".env"
    if env_file.exists():
        stat = env_file.stat()
        digest.update(f"{stat.st_mtime_ns}:{stat.st_size}".encode())
    return digest.hexdigest()[:16]


def qwen_chat(messages: list[dict[str, str]], *, temperature: float = 0.2, usage: dict | None = None,
              structured: bool = False, prompt=None, model_override: str | None = None) -> str | None:
    """Call Qwen's OpenAI-compatible endpoint, returning None on integration failure."""
    api_key, base_url, active_model, active_timeout = _active_qwen_settings(model_override)
    if usage is None:
        usage = {}
    usage.update(model=active_model if api_key else None,
                 source="unavailable" if api_key else "local_fallback",
                 prompt_tokens=None if api_key else 0,
                 completion_tokens=None if api_key else 0,
                 total_tokens=None if api_key else 0)
    if not api_key:
        return None
    endpoint = base_url.rstrip("/") + "/chat/completions"
    parameters = ({"temperature": 0, "enable_thinking": False, "response_format": {"type": "json_object"}}
                  if structured else {"temperature": temperature})
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    obs_kwargs = {
        "name": "qwen.chat", "as_type": "generation", "model": active_model,
        "model_parameters": parameters, "input": observability.content(messages),
    }
    if prompt is not None:
        obs_kwargs["prompt"] = getattr(prompt, "client", prompt)
    with observability.observation(**obs_kwargs) as generation:
        try:
            deadline = monotonic() + active_timeout
            while True:
                body = json.dumps({"model": active_model, "messages": messages, **parameters}, ensure_ascii=False).encode()
                request = Request(endpoint, data=body, headers=headers, method="POST")
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                try:
                    with urlopen(request, timeout=remaining) as response:
                        payload = json.loads(response.read().decode("utf-8"))
                    break
                except HTTPError as exc:
                    if "response_format" not in parameters or not rejects_guide_parameters(exc):
                        raise
                    parameters = {"temperature": 0}
            usage.update(qwen_usage(payload))
            text = payload["choices"][0]["message"]["content"]
            result = text.strip() if isinstance(text, str) else None
            if generation is not None:
                generation.update(
                    model=usage["model"], output=observability.content(result),
                    usage_details={name: usage[key] for name, key in (
                        ("input", "prompt_tokens"), ("output", "completion_tokens"), ("total", "total_tokens")
                    ) if usage[key] is not None},
                    metadata={"usage_source": usage["source"]},
                    level="DEFAULT" if result else "ERROR",
                    status_message=None if result else "EmptyModelResponse",
                )
            if structured and not result:
                usage["guide_error"] = "invalid_response"
            return result
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            if structured:
                cause = exc.reason if isinstance(exc, URLError) else exc
                usage["guide_error"] = ("timeout" if isinstance(cause, TimeoutError) else
                                        "unavailable" if isinstance(exc, OSError) else "invalid_response")
            if generation is not None:
                generation.update(level="ERROR", status_message=type(exc).__name__, metadata={"usage_source": "unavailable"})
            return None


def rejects_guide_parameters(error: HTTPError) -> bool:
    if error.code not in {400, 422}:
        return False
    with error:
        detail = error.read(4096).decode("utf-8", errors="replace").casefold()
    return (any(field in detail for field in ("response_format", "enable_thinking"))
            and any(reason in detail for reason in ("not supported", "does not support", "unsupported",
                                                   "unknown parameter", "unrecognized", "restricted to true", "must be true")))


def qwen_usage(payload):
    counts = payload.get("usage")
    if not isinstance(counts, dict):
        counts = {}
    usage = {key: counts.get(key) if type(counts.get(key)) is int and counts[key] >= 0 else None for key in TOKEN_FIELDS}
    model = payload.get("model")
    return {
        **usage, "model": model if isinstance(model, str) and model else QWEN_MODEL,
        "source": "provider" if all(value is not None for value in usage.values()) else "unreported",
    }


async def qwen_tool_turn(client, messages, tools, *, remaining, prompt=None, model_override: str | None = None):
    api_key, base_url, active_model, active_timeout = _active_qwen_settings(model_override)
    timeout = min(active_timeout, remaining)
    body = {"model": active_model, "messages": messages, "tools": tools,
            "parallel_tool_calls": False, "enable_thinking": False, "temperature": 0, "max_tokens": 512}
    obs_kwargs = {"name": "qwen.bundle", "as_type": "generation", "model": active_model}
    if prompt is not None:
        obs_kwargs["prompt"] = getattr(prompt, "client", prompt)
    with observability.observation(**obs_kwargs) as generation:
        try:
            async def complete():
                response = await client.post(base_url.rstrip("/") + "/chat/completions", json=body,
                                             headers={"Authorization": f"Bearer {api_key}"},
                                             timeout=timeout)
                response.raise_for_status()
                return response.json()

            payload = await asyncio.wait_for(complete(), timeout)
            usage = qwen_usage(payload)
            message = payload["choices"][0]["message"]
            if not isinstance(message, dict):
                raise ValueError("Invalid assistant message")
        except (asyncio.TimeoutError, httpx.TimeoutException):
            outcome = "timeout"
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            outcome = "unavailable"
        else:
            if generation is not None:
                generation.update(model=usage["model"],
                                  usage_details={name: usage[key] for name, key in zip(
                                      ("input", "output", "total"), TOKEN_FIELDS) if usage[key] is not None},
                                  metadata={"usage_source": usage["source"]})
            return message, usage, None
        if generation is not None:
            generation.update(level="ERROR", status_message=outcome, metadata={"usage_source": "unavailable"})
        return None, None, outcome


def amap_geocode(address: str) -> tuple[float, float] | None:
    if not AMAP_WEB_KEY:
        return None
    query = urlencode({"key": AMAP_WEB_KEY, "address": address, "output": "JSON"})
    try:
        with urlopen(f"https://restapi.amap.com/v3/geocode/geo?{query}", timeout=LLM_TIMEOUT) as response:
            payload = json.loads(response.read().decode("utf-8"))
        location = payload.get("geocodes", [{}])[0].get("location", "")
        longitude, latitude = location.split(",", 1)
        return float(longitude), float(latitude)
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def amap_config() -> dict[str, str | bool]:
    return {"enabled": bool(AMAP_WEB_KEY or AMAP_JS_KEY), "js_key": AMAP_JS_KEY, "security_code": AMAP_SECURITY_CODE}
