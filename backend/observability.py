"""Langfuse tracing for the existing synchronous Agent workflows."""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from time import perf_counter

from langfuse import Langfuse, propagate_attributes


logger = logging.getLogger(__name__)
_client: Langfuse | None = None
_state = "disabled"
_started_at: ContextVar[float | None] = ContextVar("agent_started_at", default=None)
PROMPT_VERSIONS = {
    "shopping_guide": "shopping-catalog-bundle-v1",
    "customer_service": "support-rules-v1",
    "product_listing": "listing-copy-v1",
}


def configure(release: str) -> None:
    global _client, _state
    _client = None
    _state = "disabled"
    if os.getenv("LANGFUSE_TRACING_ENABLED", "false").lower() != "true":
        return
    if not all(os.getenv(key) for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")):
        _state = "unconfigured"
        logger.warning("Langfuse requires BASE_URL, PUBLIC_KEY and SECRET_KEY; tracing is disabled.")
        return
    try:
        _client = Langfuse(
            base_url=os.environ["LANGFUSE_BASE_URL"],
            public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
            secret_key=os.environ["LANGFUSE_SECRET_KEY"],
            environment=os.getenv("LANGFUSE_TRACING_ENVIRONMENT") or "development",
            release=release,
        )
        _state = "configured"
    except ValueError:
        _state = "unconfigured"
        logger.warning("Invalid Langfuse configuration; tracing is disabled.")


def shutdown() -> None:
    global _client
    if _client is not None:
        _client.shutdown()
        _client = None


def flush() -> None:
    if _client is not None:
        _client.flush()


def status() -> dict:
    # Configuration does not prove that the remote service accepted an export.
    return {"state": _state, "capture_content": os.getenv("LANGFUSE_CAPTURE_CONTENT", "false").lower() == "true"}


def content(value):
    return value if status()["capture_content"] else None


def observation(**kwargs):
    return _client.start_as_current_observation(**kwargs) if _client is not None else nullcontext()


@contextmanager
def agent_run(agent_type: str, *, user_id=None, session_id=None, input=None):
    token = _started_at.set(perf_counter())
    attributes = propagate_attributes(
        user_id=user_id, session_id=session_id, tags=[agent_type],
        metadata={"prompt_version": PROMPT_VERSIONS[agent_type]},
    ) if _client is not None else nullcontext()
    try:
        with attributes, observation(name=agent_type, as_type="agent", input=content(input)) as span:
            yield span
    finally:
        _started_at.reset(token)


def finish_agent(span, data: dict) -> None:
    if span is None:
        return
    strategy = data.get("strategy", data.get("generation_source", "direct"))
    capture = status()["capture_content"] and data.get("retrieval_source") != "bundle"
    span.update(
        output={**{key: data[key] for key in (
            "message", "description", "translations", "description_translations"
        ) if key in data}, "products": [
            {key: item[key] for key in ("id", "title", "price", "currency", "stock")}
            for item in data.get("products", [])
        ]} if capture else None,
        metadata={
            "run_id": data["run_id"], "strategy": strategy,
            "content_captured": str(capture).lower(),
            "retrieval_source": data.get("retrieval_source"),
            "self_reported_confidence": data.get("confidence"),
            "product_ids": [item["id"] for item in data.get("products", [])],
            "steps": data.get("trace", []),
        },
        level="WARNING" if strategy == "local_fallback" else "DEFAULT",
    )


def run_metrics() -> tuple[str | None, float | None]:
    started = _started_at.get()
    return (
        _client.get_current_trace_id() if _client is not None else None,
        round((perf_counter() - started) * 1000, 2) if started is not None else None,
    )


def record_feedback(trace_id: str | None, run_id: str, score: int, helpful: bool, comment: str) -> None:
    if _client is None or not trace_id:
        return
    for name, value, data_type in (("user_rating", score, "NUMERIC"), ("user_helpful", int(helpful), "BOOLEAN")):
        _client.create_score(
            trace_id=trace_id, score_id=f"{run_id}-{name}", name=name,
            value=value, data_type=data_type, comment=content(comment),
        )
