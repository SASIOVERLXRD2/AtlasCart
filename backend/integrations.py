"""Small, dependency-free adapters for Qwen and AMap.

Keys are deliberately read only from the environment.  Empty keys keep the
demo deterministic, which also makes local tests independent from a network.
"""

from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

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


def qwen_chat(messages: list[dict[str, str]], *, temperature: float = 0.2, usage: dict | None = None) -> str | None:
    """Call Qwen's OpenAI-compatible endpoint, returning None on integration failure."""
    if usage is None:
        usage = {}
    usage.update(model=QWEN_MODEL if QWEN_API_KEY else None,
                 source="unavailable" if QWEN_API_KEY else "local_fallback",
                 prompt_tokens=None if QWEN_API_KEY else 0,
                 completion_tokens=None if QWEN_API_KEY else 0,
                 total_tokens=None if QWEN_API_KEY else 0)
    if not QWEN_API_KEY:
        return None
    endpoint = QWEN_BASE_URL.rstrip("/") + "/chat/completions"
    body = json.dumps({"model": QWEN_MODEL, "messages": messages, "temperature": temperature}, ensure_ascii=False).encode()
    request = Request(endpoint, data=body, headers={"Authorization": f"Bearer {QWEN_API_KEY}", "Content-Type": "application/json"}, method="POST")
    with observability.observation(
        name="qwen.chat", as_type="generation", model=QWEN_MODEL,
        model_parameters={"temperature": temperature}, input=observability.content(messages),
    ) as generation:
        try:
            with urlopen(request, timeout=LLM_TIMEOUT) as response:
                payload = json.loads(response.read().decode("utf-8"))
            counts = payload.get("usage")
            if not isinstance(counts, dict):
                counts = {}
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = counts.get(key)
                usage[key] = value if type(value) is int and value >= 0 else None
            usage["source"] = "provider" if all(usage[key] is not None for key in ("prompt_tokens", "completion_tokens", "total_tokens")) else "unreported"
            usage["model"] = payload.get("model") or QWEN_MODEL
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
            return result
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            if generation is not None:
                generation.update(level="ERROR", status_message=type(exc).__name__, metadata={"usage_source": "unavailable"})
            return None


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
