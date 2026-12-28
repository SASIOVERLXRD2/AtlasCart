"""Langfuse tracing, prompt management, scoring, and lifecycle helpers."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from time import perf_counter
from typing import Any

from langfuse import Langfuse, propagate_attributes

from backend import prompts as prompt_registry


logger = logging.getLogger(__name__)
_client: Langfuse | None = None
_state = "disabled"
_prompt_backoff_until: dict[tuple[str, str], float] = {}
_started_at: ContextVar[float | None] = ContextVar("agent_started_at", default=None)
_experiment_cfg: ContextVar[dict[str, Any] | None] = ContextVar("langfuse_experiment_cfg", default=None)

PROMPT_VERSIONS = {
    "shopping_guide": "shopping-catalog-bundle-v1",
    "customer_service": "support-rules-v1",
    "product_listing": "listing-copy-v1",
}

SCORE_CONFIG_SPECS = (
    {
        "name": "user_rating",
        "data_type": "NUMERIC",
        "min_value": 1,
        "max_value": 5,
        "description": "End-user 1-5 satisfaction rating on an agent response.",
    },
    {
        "name": "user_helpful",
        "data_type": "BOOLEAN",
        "description": "Whether the end-user marked the agent response as helpful.",
    },
    {
        "name": "human_annotation_quality",
        "data_type": "NUMERIC",
        "min_value": 1,
        "max_value": 5,
        "description": "Human annotator quality rating (1=poor, 5=excellent).",
    },
    {
        "name": "human_annotation_verdict",
        "data_type": "CATEGORICAL",
        "categories": [
            {"label": "pass", "value": 1},
            {"label": "needs_fix", "value": 2},
            {"label": "escalate", "value": 3},
        ],
        "description": "Human review disposition for offline evaluation & dataset triage.",
    },
)

DEFAULT_ANNOTATION_QUEUE_NAME = "atlascart-human-review"


@dataclass
class ResolvedPrompt:
    key: str
    name: str
    text: str
    source: str  # "langfuse" | "local_fallback" | "experiment_override"
    label: str
    version: int | None = None
    client: Any = None


def client() -> Langfuse | None:
    return _client


def configure(release: str) -> None:
    global _client, _state
    _client = None
    _state = "disabled"
    _prompt_backoff_until.clear()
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


def prompt_management_enabled() -> bool:
    return os.getenv("LANGFUSE_PROMPT_MANAGEMENT", "true").lower() == "true"


def active_prompt_label() -> str:
    cfg = _experiment_cfg.get()
    if cfg and cfg.get("prompt_label"):
        return str(cfg["prompt_label"])
    return os.getenv("LANGFUSE_PROMPT_LABEL") or "production"


def current_experiment_config() -> dict[str, Any]:
    return dict(_experiment_cfg.get() or {})


@contextmanager
def experiment_context(
    *,
    prompt_label: str | None = None,
    prompt_version: int | None = None,
    prompt_overrides: dict[str, str] | None = None,
    model_override: str | None = None,
    code_variant: str | None = None,
    experiment_run_name: str | None = None,
):
    """Scope prompt/model/code variant overrides to the current experiment execution."""
    cfg = {
        "prompt_label": prompt_label,
        "prompt_version": prompt_version,
        "prompt_overrides": prompt_overrides or {},
        "model_override": model_override,
        "code_variant": code_variant or "standard",
        "experiment_run_name": experiment_run_name,
    }
    token = _experiment_cfg.set(cfg)
    try:
        yield cfg
    finally:
        _experiment_cfg.reset(token)


def status() -> dict:
    # Configuration does not prove that the remote service accepted an export.
    return {
        "state": _state,
        "capture_content": os.getenv("LANGFUSE_CAPTURE_CONTENT", "false").lower() == "true",
        "prompt_management": prompt_management_enabled(),
        "prompt_label": active_prompt_label(),
        "environment": os.getenv("LANGFUSE_TRACING_ENVIRONMENT") or "development",
    }


def content(value):
    return value if status()["capture_content"] else None


def observation(**kwargs):
    prompt_obj = kwargs.get("prompt")
    if prompt_obj is not None and getattr(prompt_obj, "is_fallback", False):
        kwargs = {k: v for k, v in kwargs.items() if k != "prompt"}
    return _client.start_as_current_observation(**kwargs) if _client is not None else nullcontext()


def resolve_prompt(
    prompt_key: str,
    variables: dict[str, str] | None = None,
    *,
    label: str | None = None,
    version: int | None = None,
) -> ResolvedPrompt:
    """Resolve a versioned prompt from Langfuse with deterministic local fallback."""
    spec = prompt_registry.get_spec(prompt_key)
    cfg = _experiment_cfg.get() or {}
    overrides = cfg.get("prompt_overrides") or {}
    effective_label = label or cfg.get("prompt_label") or os.getenv("LANGFUSE_PROMPT_LABEL") or "production"
    effective_version = version if version is not None else cfg.get("prompt_version")

    if prompt_key in overrides:
        template = overrides[prompt_key]
        return ResolvedPrompt(
            key=prompt_key,
            name=spec.langfuse_name,
            text=prompt_registry.render_template(template, variables),
            source="experiment_override",
            label=effective_label,
            version=effective_version,
            client=None,
        )

    fallback_template = prompt_registry.variant_template(prompt_key, effective_label)

    if _client is not None and prompt_management_enabled():
        cache_key = (spec.langfuse_name, f"v:{effective_version}" if effective_version is not None else effective_label)
        now_ts = perf_counter()
        if now_ts < _prompt_backoff_until.get(cache_key, 0.0):
            return ResolvedPrompt(
                key=prompt_key,
                name=spec.langfuse_name,
                text=prompt_registry.render_template(fallback_template, variables),
                source="local_fallback",
                label=effective_label,
                version=None,
                client=None,
            )
        try:
            kwargs: dict[str, Any] = {
                "type": "text",
                "cache_ttl_seconds": 0 if cfg else 300,
                "fallback": fallback_template,
                "max_retries": 0,
                "fetch_timeout_seconds": 2,
            }
            if effective_version is not None:
                kwargs["version"] = int(effective_version)
            else:
                kwargs["label"] = effective_label
            fetched = _client.get_prompt(spec.langfuse_name, **kwargs)
            is_fallback = bool(getattr(fetched, "is_fallback", False))
            if is_fallback:
                _prompt_backoff_until[cache_key] = perf_counter() + 30.0
            compiled = fetched.compile(**(variables or {})) if variables else fetched.compile()
            return ResolvedPrompt(
                key=prompt_key,
                name=spec.langfuse_name,
                text=compiled,
                source="local_fallback" if is_fallback else "langfuse",
                label=effective_label,
                version=None if is_fallback else getattr(fetched, "version", None),
                client=None if is_fallback else fetched,
            )
        except Exception as exc:
            _prompt_backoff_until[cache_key] = perf_counter() + 30.0
            logger.debug("Falling back to local prompt for %s: %s", spec.langfuse_name, exc)

    return ResolvedPrompt(
        key=prompt_key,
        name=spec.langfuse_name,
        text=prompt_registry.render_template(fallback_template, variables),
        source="local_fallback",
        label=effective_label,
        version=None,
        client=None,
    )


def sync_prompts(lf_client: Langfuse | None = None, *, include_variants: bool = True) -> list[dict[str, Any]]:
    """Ensure all canonical prompts (and optional experiment variants) exist in Langfuse."""
    target = lf_client or _client
    results: list[dict[str, Any]] = []
    for key, spec in prompt_registry.PROMPT_SPECS.items():
        variants_to_sync = list(spec.variants.items()) if include_variants else [("production", spec.default_template)]
        for label, template in variants_to_sync:
            if target is None:
                results.append({
                    "key": key,
                    "name": spec.langfuse_name,
                    "label": label,
                    "version": None,
                    "synced": False,
                    "status": "local_only",
                })
                continue
            existing = None
            try:
                existing = target.get_prompt(
                    spec.langfuse_name,
                    label=label,
                    type="text",
                    cache_ttl_seconds=0,
                    max_retries=0,
                    fetch_timeout_seconds=3,
                )
            except Exception:
                existing = None
            if existing is not None and not getattr(existing, "is_fallback", False) and existing.prompt == template:
                results.append({
                    "key": key,
                    "name": spec.langfuse_name,
                    "label": label,
                    "version": getattr(existing, "version", None),
                    "synced": True,
                    "status": "unchanged",
                })
                continue
            created = target.create_prompt(
                name=spec.langfuse_name,
                prompt=template,
                type="text",
                labels=[label],
                tags=list(spec.tags),
                config={"agent_type": spec.agent_type, "prompt_key": key, "variant": label},
                commit_message=f"Sync AtlasCart {key} ({label})",
            )
            results.append({
                "key": key,
                "name": spec.langfuse_name,
                "label": label,
                "version": getattr(created, "version", None),
                "synced": True,
                "status": "created",
            })
    if target is not None:
        _prompt_backoff_until.clear()
        try:
            target.clear_prompt_cache()
        except Exception:
            pass
    return results


def promote_prompt(
    prompt_key: str,
    *,
    version: int | None = None,
    source_label: str | None = None,
    target_label: str = "production",
    lf_client: Langfuse | None = None,
) -> dict[str, Any]:
    """Promote a tested prompt version or label to production in Langfuse (DEPLOY loop)."""
    spec = prompt_registry.get_spec(prompt_key)
    target = lf_client or _client
    if target is None:
        return {
            "key": prompt_key,
            "name": spec.langfuse_name,
            "version": version,
            "target_label": target_label,
            "source_label": source_label,
            "synced": False,
            "status": "local_only",
        }
    resolved_version = version
    if resolved_version is None:
        if not source_label:
            raise ValueError("Either version or source_label must be provided to promote a prompt.")
        prompt_obj = target.get_prompt(
            spec.langfuse_name,
            label=source_label,
            type="text",
            cache_ttl_seconds=0,
            max_retries=0,
            fetch_timeout_seconds=3,
        )
        if getattr(prompt_obj, "is_fallback", False):
            raise ValueError(f"Prompt {spec.langfuse_name} with label '{source_label}' does not exist in Langfuse.")
        resolved_version = int(prompt_obj.version)
    updated = target.update_prompt(
        name=spec.langfuse_name,
        version=int(resolved_version),
        new_labels=[target_label],
    )
    try:
        target.clear_prompt_cache()
    except Exception:
        pass
    return {
        "key": prompt_key,
        "name": spec.langfuse_name,
        "version": int(resolved_version),
        "target_label": target_label,
        "source_label": source_label,
        "labels": list(getattr(updated, "labels", [target_label])),
        "synced": True,
        "status": "promoted",
    }


@contextmanager
def agent_run(agent_type: str, *, user_id=None, session_id=None, input=None):
    token = _started_at.set(perf_counter())
    cfg = _experiment_cfg.get() or {}
    tags = [agent_type]
    if cfg.get("experiment_run_name"):
        tags.append("experiment")
    metadata = {
        "prompt_version": PROMPT_VERSIONS[agent_type],
        "prompt_label": active_prompt_label(),
    }
    if cfg.get("code_variant"):
        metadata["code_variant"] = str(cfg["code_variant"])
    if cfg.get("model_override"):
        metadata["model_variant"] = str(cfg["model_override"])
    attributes = propagate_attributes(
        user_id=user_id, session_id=session_id, tags=tags, metadata=metadata,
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


def record_annotation_scores(
    trace_id: str | None,
    annotation_id: str,
    *,
    quality_score: int,
    verdict: str,
    comment: str = "",
    lf_client: Langfuse | None = None,
) -> bool:
    """Sync human annotation scores to Langfuse."""
    target = lf_client or _client
    if target is None or not trace_id:
        return False
    target.create_score(
        trace_id=trace_id,
        score_id=f"{annotation_id}-human_annotation_quality",
        name="human_annotation_quality",
        value=int(quality_score),
        data_type="NUMERIC",
        comment=comment or None,
    )
    target.create_score(
        trace_id=trace_id,
        score_id=f"{annotation_id}-human_annotation_verdict",
        name="human_annotation_verdict",
        value=verdict,
        data_type="CATEGORICAL",
        comment=comment or None,
    )
    return True


def ensure_score_configs(lf_client: Langfuse | None = None) -> dict[str, str]:
    """Create standard Langfuse score configs idempotently and return {name: id}."""
    target = lf_client or _client
    if target is None:
        return {}
    existing = {item.name: item.id for item in target.api.score_configs.get(limit=100).data if not getattr(item, "is_archived", False)}
    for spec in SCORE_CONFIG_SPECS:
        if spec["name"] in existing:
            continue
        kwargs: dict[str, Any] = {
            "name": spec["name"],
            "data_type": spec["data_type"],
            "description": spec["description"],
        }
        if "min_value" in spec:
            kwargs["min_value"] = spec["min_value"]
        if "max_value" in spec:
            kwargs["max_value"] = spec["max_value"]
        if "categories" in spec:
            kwargs["categories"] = spec["categories"]
        created = target.api.score_configs.create(**kwargs)
        existing[created.name] = created.id
    return existing


def ensure_annotation_queue(
    name: str = DEFAULT_ANNOTATION_QUEUE_NAME,
    *,
    lf_client: Langfuse | None = None,
) -> dict[str, Any]:
    """Ensure a Langfuse annotation queue exists; degrades cleanly if OSS plan restricts it."""
    target = lf_client or _client
    if target is None:
        return {"available": False, "queue_id": None, "name": name, "reason": "langfuse_disabled"}
    try:
        configs = ensure_score_configs(target)
        queues = target.api.annotation_queues.list_queues(limit=100).data
        found = next((q for q in queues if q.name == name), None)
        if found is not None:
            return {"available": True, "queue_id": found.id, "name": found.name, "status": "existing"}
        score_config_ids = [
            configs[key] for key in ("human_annotation_quality", "human_annotation_verdict") if key in configs
        ]
        created = target.api.annotation_queues.create_queue(
            name=name,
            description="AtlasCart human review queue for failed experiments, low-rated runs, and fallback traces.",
            score_config_ids=score_config_ids,
        )
        return {"available": True, "queue_id": created.id, "name": created.name, "status": "created"}
    except Exception as exc:
        logger.info("Langfuse annotation queue unavailable (%s): %s", type(exc).__name__, exc)
        return {"available": False, "queue_id": None, "name": name, "reason": type(exc).__name__}


def enqueue_remote_annotation(
    trace_id: str | None,
    *,
    queue_name: str = DEFAULT_ANNOTATION_QUEUE_NAME,
    lf_client: Langfuse | None = None,
) -> dict[str, Any]:
    """Add a trace to Langfuse's native annotation queue when available."""
    if not trace_id:
        return {"synced": False, "reason": "missing_trace_id"}
    target = lf_client or _client
    if target is None:
        return {"synced": False, "reason": "langfuse_disabled"}
    queue = ensure_annotation_queue(queue_name, lf_client=target)
    if not queue.get("available") or not queue.get("queue_id"):
        return {"synced": False, "reason": queue.get("reason", "queue_unavailable")}
    try:
        item = target.api.annotation_queues.create_queue_item(
            queue["queue_id"],
            object_id=trace_id,
            object_type="TRACE",
            status="PENDING",
        )
        return {"synced": True, "queue_id": queue["queue_id"], "item_id": item.id}
    except Exception as exc:
        logger.info("Unable to enqueue remote annotation item: %s", exc)
        return {"synced": False, "queue_id": queue["queue_id"], "reason": type(exc).__name__}


def complete_remote_annotation(
    queue_id: str | None,
    item_id: str | None,
    *,
    lf_client: Langfuse | None = None,
) -> bool:
    target = lf_client or _client
    if target is None or not queue_id or not item_id:
        return False
    try:
        target.api.annotation_queues.update_queue_item(queue_id, item_id, status="COMPLETED")
        return True
    except Exception:
        return False
