"""CLI for AtlasCart's full 5-stage Langfuse lifecycle.

Stages covered:
1. Trace (ONLINE):      sync-prompts (Langfuse Prompt Management)
2. Monitor (ONLINE):    score configs & annotation queue setup (see setup_langfuse_monitoring.py)
3. Build datasets:      sync-datasets (features-as-tests across all 3 agents)
4. Experiment:          run-experiment (prompt, model, and code variants)
5. Evaluate:            custom evals, optional --judge, human annotations, compare (ITERATE), deploy (DEPLOY)
6. End-to-end verify:   verify-all (runs all 5 stages against a real Langfuse instance and saves evidence)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

import backend.app as api
from backend import langfuse_ops, observability


def _print(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def cmd_sync_prompts(args) -> None:
    observability.configure(api.BUILD_ID)
    try:
        synced = observability.sync_prompts(include_variants=not args.production_only)
        _print({"langfuse": observability.status(), "prompts": synced})
    finally:
        observability.shutdown()


def cmd_sync_datasets(args) -> None:
    observability.configure(api.BUILD_ID)
    api.init_db()
    conn = api.db()
    try:
        result = langfuse_ops.sync_datasets(conn, include_full_shopping=args.full)
        _print({"langfuse": observability.status(), "datasets": result})
    finally:
        conn.close()
        observability.shutdown()


def cmd_run_experiment(args) -> None:
    observability.configure(api.BUILD_ID)
    api.init_db()
    conn = api.db()
    try:
        result = langfuse_ops.run_experiment(
            conn,
            dataset_name=args.dataset,
            name=args.name,
            prompt_label=args.prompt_label,
            prompt_version=args.prompt_version,
            model_variant=args.model,
            code_variant=args.code_variant,
            use_judge=args.judge,
            enqueue_failures=not args.no_enqueue_failures,
            limit=args.limit,
        )
        summary = {k: v for k, v in result.items() if k != "items"}
        summary["failed_items"] = [item["item_id"] for item in result["items"] if not item["passed"]]
        _print(summary)
    finally:
        conn.close()
        observability.shutdown()


def cmd_compare(args) -> None:
    api.init_db()
    conn = api.db()
    try:
        _print(langfuse_ops.compare_experiments(conn, args.baseline, args.candidate))
    finally:
        conn.close()


def cmd_annotate(args) -> None:
    observability.configure(api.BUILD_ID)
    api.init_db()
    conn = api.db()
    try:
        if args.annotation_id:
            result = langfuse_ops.submit_annotation(
                conn,
                args.annotation_id,
                quality_score=args.score,
                verdict=args.verdict,
                comment=args.comment or "",
                reviewer_id="cli-operator",
                promote_to_dataset=args.promote_to_dataset,
            )
            observability.flush()
            _print(result)
        else:
            _print({"annotations": langfuse_ops.list_annotations(conn, status=args.status)})
    finally:
        conn.close()
        observability.shutdown()


def cmd_deploy(args) -> None:
    observability.configure(api.BUILD_ID)
    api.init_db()
    conn = api.db()
    try:
        result = langfuse_ops.deploy_prompt(
            conn,
            args.prompt_key,
            source_label=args.source_label,
            version=args.version,
            experiment_id=args.experiment_id,
            min_pass_rate=args.min_pass_rate,
            deployed_by="cli-operator",
        )
        _print(result)
    finally:
        conn.close()
        observability.shutdown()


def cmd_verify_all(args) -> None:
    """Exercise all 5 Langfuse pillars end-to-end against a real Langfuse instance."""
    observability.configure(api.BUILD_ID)
    if observability.status()["state"] != "configured":
        raise SystemExit("Langfuse is not configured; set LANGFUSE_TRACING_ENABLED=true and keys first.")
    began = datetime.now(timezone.utc) - timedelta(seconds=5)
    try:
        lf = observability.client()
        assert lf is not None
        # 1. Trace / Prompts + Score Configs & Annotation Queue
        prompts_synced = observability.sync_prompts(include_variants=True)
        score_configs = observability.ensure_score_configs(lf)
        ann_queue = observability.ensure_annotation_queue(lf_client=lf)

        with tempfile.TemporaryDirectory(prefix="atlascart-lf-lifecycle-") as tmpdir:
            db_file = Path(tmpdir) / "lifecycle.sqlite"
            with api.use_db_path(db_file):
                api.init_db()
                # 2. Online Trace & Monitor (user feedback + run curation)
                client = TestClient(api.app)
                try:
                    c_token = client.post(
                        "/api/v1/auth/login", json={"email": "demo@example.com", "password": "demo1234"}
                    ).json()["data"]["token"]
                    m_token = client.post(
                        "/api/v1/auth/login", json={"email": "merchant@example.com", "password": "merchant1234"}
                    ).json()["data"]["token"]
                    c_headers = {"Authorization": f"Bearer {c_token}"}
                    m_headers = {"Authorization": f"Bearer {m_token}"}

                    guide_run = client.post(
                        "/api/v1/store/agent/chat",
                        headers=c_headers,
                        json={"message": "想买旅行背包"},
                    ).json()["data"]
                    client.post(
                        f"/api/v1/store/agent-runs/{guide_run['run_id']}/feedback",
                        headers=c_headers,
                        json={"score": 2, "helpful": False, "comment": "lifecycle verification negative feedback"},
                    ).raise_for_status()
                    listing_run = client.post(
                        "/api/v1/merchant/listing-drafts/generate",
                        headers=m_headers,
                        json={"title": "闭环验证旅行背包", "category": "旅行装备", "price_cny": 19900, "stock": 5},
                    ).json()["data"]
                finally:
                    client.close()

                conn = api.db()
                try:
                    # 3. Build datasets (features-as-tests + online-to-offline curation)
                    datasets = langfuse_ops.sync_datasets(conn, include_full_shopping=False, lf_client=lf)
                    curated = langfuse_ops.curate_run_to_dataset(
                        conn,
                        listing_run["run_id"],
                        expected_note="Verified online-to-offline curation from live listing trace",
                        actor_user_id="USR-MERCHANT",
                        lf_client=lf,
                    )

                    # 4. Experiment (compare code variants & prompt variants on real Langfuse datasets)
                    exp_standard = langfuse_ops.run_experiment(
                        conn,
                        dataset_name=langfuse_ops.SHOPPING_DATASET,
                        name="verify-shopping-production",
                        prompt_label="production",
                        model_variant="deterministic-http",
                        code_variant="standard",
                        use_judge=args.judge,
                        limit=args.limit,
                        lf_client=lf,
                    )
                    exp_rules_only = langfuse_ops.run_experiment(
                        conn,
                        dataset_name=langfuse_ops.SHOPPING_DATASET,
                        name="verify-shopping-rules-only",
                        prompt_label="strict_guardrail",
                        model_variant="deterministic-http",
                        code_variant="rules_only",
                        use_judge=False,
                        limit=args.limit,
                        lf_client=lf,
                    )
                    exp_support = langfuse_ops.run_experiment(
                        conn,
                        dataset_name=langfuse_ops.SUPPORT_DATASET,
                        name="verify-support-production",
                        prompt_label="production",
                        model_variant="deterministic-http",
                        code_variant="standard",
                        use_judge=args.judge,
                        limit=args.limit,
                        lf_client=lf,
                    )
                    exp_listing = langfuse_ops.run_experiment(
                        conn,
                        dataset_name=langfuse_ops.LISTING_DATASET,
                        name="verify-listing-production",
                        prompt_label="production",
                        model_variant="deterministic-http",
                        code_variant="standard",
                        use_judge=args.judge,
                        limit=args.limit,
                        lf_client=lf,
                    )

                    # 5. Evaluate: compare (ITERATE), annotate (Annotation), deploy (DEPLOY)
                    comparison = langfuse_ops.compare_experiments(conn, exp_rules_only["id"], exp_standard["id"])
                    pending = langfuse_ops.list_annotations(conn, status="PENDING")
                    annotation_result = None
                    if pending:
                        annotation_result = langfuse_ops.submit_annotation(
                            conn,
                            pending[0]["id"],
                            quality_score=4,
                            verdict="pass",
                            comment="Verified human annotation synced to Langfuse scores.",
                            reviewer_id="USR-MERCHANT",
                            lf_client=lf,
                        )

                    deployment = langfuse_ops.deploy_prompt(
                        conn,
                        "shopping_guide",
                        source_label="production",
                        experiment_id=exp_standard["id"],
                        min_pass_rate=0.9,
                        deployed_by="USR-MERCHANT",
                        lf_client=lf,
                    )
                    observability.flush()

                    # Verify remote Langfuse objects exist via v4 public API
                    remote_prompts = sorted({p.name for p in lf.api.prompts.list(limit=50).data})
                    remote_datasets = sorted({d.name for d in lf.api.datasets.list(limit=50).data})
                    remote_experiments = []
                    for _ in range(15):
                        remote_experiments = [
                            {"id": getattr(e, "id", None), "name": getattr(e, "name", None)}
                            for e in lf.api.experiments.list(from_start_time=began, limit=20).data
                        ]
                        if len(remote_experiments) >= 4:
                            break
                        time.sleep(2)
                    remote_queues = [q.name for q in lf.api.annotation_queues.list_queues(limit=50).data]
                    remote_scores = lf.api.scores_v3.get_many_v3(from_timestamp=began, limit=100).data
                    remote_score_names = sorted({s.name for s in remote_scores})

                    evidence = {
                        "verified_at": datetime.now(timezone.utc).isoformat(),
                        "langfuse": observability.status(),
                        "pillar_1_trace_and_prompts": {
                            "prompts_synced": prompts_synced,
                            "remote_prompts": remote_prompts,
                            "online_guide_run_id": guide_run["run_id"],
                            "online_listing_run_id": listing_run["run_id"],
                        },
                        "pillar_2_monitor": {
                            "score_configs": sorted(score_configs.keys()),
                            "annotation_queue": ann_queue,
                        },
                        "pillar_3_build_datasets": {
                            "feature_datasets": datasets,
                            "curated_online_item": curated,
                            "remote_datasets": remote_datasets,
                        },
                        "pillar_4_experiment": {
                            "shopping_standard": {k: exp_standard[k] for k in ("id", "run_name", "pass_count", "item_count", "pass_rate", "avg_latency_ms", "synced_remote")},
                            "shopping_rules_only": {k: exp_rules_only[k] for k in ("id", "run_name", "pass_count", "item_count", "pass_rate", "avg_latency_ms", "synced_remote")},
                            "support_standard": {k: exp_support[k] for k in ("id", "run_name", "pass_count", "item_count", "pass_rate", "avg_latency_ms", "synced_remote")},
                            "listing_standard": {k: exp_listing[k] for k in ("id", "run_name", "pass_count", "item_count", "pass_rate", "avg_latency_ms", "synced_remote")},
                            "remote_experiments_count": len(remote_experiments),
                            "remote_experiments": remote_experiments,
                        },
                        "pillar_5_evaluate_iterate_deploy": {
                            "comparison": comparison,
                            "annotation_submitted": annotation_result,
                            "remote_annotation_queues": remote_queues,
                            "remote_score_names": remote_score_names,
                            "prompt_deployment": deployment,
                        },
                    }
                    out_path = api.ROOT / "docs" / "evidence" / "langfuse-lifecycle.json"
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    _print({
                        "remote_prompts": remote_prompts,
                        "remote_datasets": remote_datasets,
                        "remote_experiments_count": len(remote_experiments),
                        "remote_annotation_queues": remote_queues,
                        "remote_score_names": remote_score_names,
                        "shopping_standard_pass_rate": exp_standard["pass_rate"],
                        "shopping_rules_only_pass_rate": exp_rules_only["pass_rate"],
                        "support_pass_rate": exp_support["pass_rate"],
                        "listing_pass_rate": exp_listing["pass_rate"],
                        "comparison_recommendation": comparison["recommendation"],
                        "annotation_score_synced": annotation_result["score_synced"] if annotation_result else False,
                        "deployment_status": deployment["status"],
                        "evidence": str(out_path),
                    })
                finally:
                    conn.close()
    finally:
        observability.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_prompts = sub.add_parser("sync-prompts", help="Sync canonical prompt templates & variants to Langfuse.")
    p_prompts.add_argument("--production-only", action="store_true")
    p_prompts.set_defaults(func=cmd_sync_prompts)

    p_ds = sub.add_parser("sync-datasets", help="Build and sync features-as-tests datasets to Langfuse.")
    p_ds.add_argument("--full", action="store_true", help="Include all 71 shopping cases instead of curated 24-case set.")
    p_ds.set_defaults(func=cmd_sync_datasets)

    p_exp = sub.add_parser("run-experiment", help="Run an offline Langfuse experiment across prompt/model/code variants.")
    p_exp.add_argument("--dataset", default=langfuse_ops.SHOPPING_DATASET)
    p_exp.add_argument("--name", default=None)
    p_exp.add_argument("--prompt-label", default="production")
    p_exp.add_argument("--prompt-version", type=int, default=None)
    p_exp.add_argument("--model", default="deterministic-http")
    p_exp.add_argument("--code-variant", choices=("standard", "rules_only"), default="standard")
    p_exp.add_argument("--judge", action="store_true", help="Enable offline Qwen LLM-as-judge evaluator.")
    p_exp.add_argument("--no-enqueue-failures", action="store_true")
    p_exp.add_argument("--limit", type=int, default=None)
    p_exp.set_defaults(func=cmd_run_experiment)

    p_cmp = sub.add_parser("compare", help="Compare two experiment runs (ITERATE loop).")
    p_cmp.add_argument("baseline")
    p_cmp.add_argument("candidate")
    p_cmp.set_defaults(func=cmd_compare)

    p_ann = sub.add_parser("annotate", help="List or submit human annotations synced to Langfuse scores.")
    p_ann.add_argument("--status", choices=("PENDING", "COMPLETED"), default=None)
    p_ann.add_argument("--id", dest="annotation_id", default=None)
    p_ann.add_argument("--score", type=int, default=4)
    p_ann.add_argument("--verdict", choices=("pass", "needs_fix", "escalate"), default="pass")
    p_ann.add_argument("--comment", default="")
    p_ann.add_argument("--promote-to-dataset", action="store_true")
    p_ann.set_defaults(func=cmd_annotate)

    p_dep = sub.add_parser("deploy", help="Quality-gated prompt promotion to production (DEPLOY loop).")
    p_dep.add_argument("prompt_key", choices=tuple(langfuse_ops.prompt_registry.PROMPT_SPECS.keys()))
    p_dep.add_argument("--source-label", default=None)
    p_dep.add_argument("--version", type=int, default=None)
    p_dep.add_argument("--experiment-id", default=None)
    p_dep.add_argument("--min-pass-rate", type=float, default=0.9)
    p_dep.set_defaults(func=cmd_deploy)

    p_ver = sub.add_parser("verify-all", help="Verify all 5 Langfuse pillars end-to-end against live Langfuse.")
    p_ver.add_argument("--judge", action="store_true")
    p_ver.add_argument("--limit", type=int, default=12)
    p_ver.set_defaults(func=cmd_verify_all)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
