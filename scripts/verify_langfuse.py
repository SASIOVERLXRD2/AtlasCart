"""Send disposable Agent requests and verify storage in a real Langfuse instance."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fastapi.testclient import TestClient
from langfuse import Langfuse
import backend.app as api
from backend import observability


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--judge", action="store_true", help="Also require an actual online evaluator score.")
    parser.add_argument("--timeout", type=int, default=90, help="Seconds to wait for asynchronous ingestion/evaluation.")
    args = parser.parse_args()
    began = datetime.now(timezone.utc)
    original_db = api.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="atlascart-langfuse-") as directory:
            api.DB_PATH = Path(directory) / "shop.db"
            with TestClient(api.app) as client:
                if observability.status()["state"] != "configured":
                    raise SystemExit("Langfuse is not configured")
                if args.judge and not observability.status()["capture_content"]:
                    raise SystemExit("--judge requires LANGFUSE_CAPTURE_CONTENT=true and an enabled online rule")
                def post(path, payload, headers=None):
                    response = client.post("/api/v1/" + path, json=payload, headers=headers)
                    response.raise_for_status()
                    return response.json()["data"]
                consumer = {"Authorization": "Bearer " + post("auth/login", {"email": "demo@example.com", "password": "demo1234"})["token"]}
                merchant = {"Authorization": "Bearer " + post("auth/login", {"email": "merchant@example.com", "password": "merchant1234"})["token"]}
                guide = post("store/agent/chat", {"message": "想给经常出门的朋友买份实用礼物"}, consumer)
                post("store/agent/chat", {"message": "旅行背包", "conversation_id": guide["conversation_id"]}, consumer)
                post("store/agent/support", {"message": "我想了解退货流程", "email": "demo@example.com"}, consumer)
                post("merchant/listing-drafts/generate", {"title": "观测验证旅行背包", "category": "旅行装备", "price_cny": 10000, "stock": 1}, merchant)
                post(f"store/agent-runs/{guide['run_id']}/feedback", {"score": 5, "helpful": True}, consumer)
                conn = api.db()
                runs = [dict(row) for row in conn.execute("SELECT id,agent_type,langfuse_trace_id,latency_ms,usage FROM agent_runs")]
                conn.close()
                observability.flush()
    finally:
        api.DB_PATH = original_db
    remote = Langfuse()
    trace_ids = {row["langfuse_trace_id"] for row in runs}
    deadline = time.monotonic() + args.timeout
    environment = os.getenv("LANGFUSE_TRACING_ENVIRONMENT") or "development"
    try:
        while True:
            observations = remote.api.observations.get_many(
                from_start_time=began, environment=environment, limit=100,
                fields="core,basic,usage",
            ).data
            observed_traces = {item.trace_id for item in observations}
            scores = remote.api.scores_v3.get_many_v3(from_timestamp=began, limit=100, fields="subject").data
            relevant = [item for item in scores if item.subject and (
                item.subject.id if item.subject.kind == "trace" else
                item.subject.trace_id if item.subject.kind == "observation" else None
            ) in trace_ids]
            names = {item.name for item in relevant}
            judge_scores = [item for item in relevant if item.name == "atlascart_response_quality"]
            if trace_ids <= observed_traces and {"user_rating", "user_helpful"} <= names and (not args.judge or judge_scores):
                break
            if time.monotonic() >= deadline:
                raise SystemExit(f"Timed out: {len(trace_ids & observed_traces)}/4 traces; scores: {sorted(names)}")
            time.sleep(2)
        result = {
            "verified_at": datetime.now(timezone.utc).isoformat(), "environment": environment,
            "trace_count": len(trace_ids), "observations": len([item for item in observations if item.trace_id in trace_ids]),
            "feedback_scores": sorted(names & {"user_rating", "user_helpful"}),
            "judge_scores": [{"value": item.value, "source": item.source} for item in judge_scores],
            "runs": [{**row, "usage": json.loads(row["usage"])} for row in runs],
        }
        evidence = api.ROOT / "docs" / "evidence" / "langfuse-current.json"
        evidence.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({key: result[key] for key in ("trace_count", "observations", "feedback_scores", "judge_scores")}, ensure_ascii=False))
        print(f"Evidence: {evidence}")
    finally:
        remote.shutdown()


if __name__ == "__main__":
    main()
