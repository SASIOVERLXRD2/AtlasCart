"""End-to-end tests for all 5 Langfuse lifecycle pillars in AtlasCart.

Covers:
1. Trace + Prompt Management (versioned prompt resolution, fallback, prompt-to-generation linkage)
2. Monitor (negative user feedback auto-enqueues sanitized human annotation item; overview KPIs)
3. Build datasets (features-as-tests sync across 3 agents + online run curation with source_trace_id)
4. Experiment (prompt, model, and code variants isolated from live DB)
5. Evaluate + ITERATE + DEPLOY (custom evals, offline LLM judge, human annotations, experiment compare, quality-gated prompt deploy)
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

import backend.app as api
from backend import integrations, langfuse_ops, observability, prompts as prompt_registry


class LangfuseLifecycleTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "LANGFUSE_TRACING_ENABLED": "false",
            "LANGFUSE_CAPTURE_CONTENT": "false",
            "LANGFUSE_PROMPT_MANAGEMENT": "true",
            "LANGFUSE_PROMPT_LABEL": "production",
        })
        env.start()
        self.addCleanup(env.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        database = patch.object(api, "DB_PATH", Path(self.temp.name) / "shop.db")
        database.start()
        self.addCleanup(database.stop)
        self.client = TestClient(api.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.consumer = self.login("demo@example.com", "demo1234")
        self.merchant = self.login("merchant@example.com", "merchant1234")

    def login(self, email, password):
        resp = self.client.post("/api/v1/auth/login", json={"email": email, "password": password})
        self.assertEqual(resp.status_code, 200, resp.text)
        return {"Authorization": "Bearer " + resp.json()["data"]["token"]}

    def test_auth_boundary_on_langfuse_endpoints(self):
        self.assertEqual(self.client.get("/api/v1/merchant/langfuse/overview").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/merchant/langfuse/overview", headers=self.consumer).status_code, 403)
        self.assertEqual(self.client.post("/api/v1/merchant/langfuse/datasets/sync", headers=self.consumer).status_code, 403)
        resp = self.client.get("/api/v1/merchant/langfuse/overview", headers=self.merchant)
        self.assertEqual(resp.status_code, 200)
        pillars = resp.json()["data"]["pillars"]
        self.assertEqual(set(pillars.keys()), {"trace", "monitor", "datasets", "experiment", "evaluate"})
        self.assertEqual(pillars["trace"]["managed_prompts"], len(prompt_registry.PROMPT_SPECS))

    def test_prompt_resolution_variants_and_remote_sync(self):
        resolved_prod = observability.resolve_prompt("shopping_guide")
        self.assertEqual(resolved_prod.source, "local_fallback")
        self.assertEqual(resolved_prod.name, "atlascart-shopping-guide")
        self.assertEqual(resolved_prod.text, prompt_registry.SHOPPING_GUIDE_DEFAULT)

        with observability.experiment_context(prompt_label="strict_guardrail"):
            resolved_strict = observability.resolve_prompt("shopping_guide")
            self.assertEqual(resolved_strict.text, prompt_registry.SHOPPING_GUIDE_STRICT)

        listing_prompt = observability.resolve_prompt(
            "product_listing",
            {"title": "轻量背包", "category": "旅行装备", "description": "防泼水"},
        )
        self.assertIn("轻量背包", listing_prompt.text)
        self.assertIn("旅行装备", listing_prompt.text)

        # Verify remote prompt sync & promotion against a mock Langfuse client
        fake_client = MagicMock()
        fake_client.get_prompt.side_effect = Exception("not found")
        fake_prompt = MagicMock(version=3, labels=["production"])
        fake_client.create_prompt.return_value = fake_prompt
        fake_client.update_prompt.return_value = fake_prompt

        synced = observability.sync_prompts(fake_client, include_variants=True)
        self.assertTrue(all(item["synced"] for item in synced))
        self.assertGreaterEqual(fake_client.create_prompt.call_count, 7)

        promoted = observability.promote_prompt("shopping_guide", version=3, lf_client=fake_client)
        self.assertTrue(promoted["synced"])
        self.assertEqual(promoted["version"], 3)
        fake_client.update_prompt.assert_called_once_with(
            name="atlascart-shopping-guide", version=3, new_labels=["production"]
        )

    def test_build_datasets_and_curate_online_run_privacy(self):
        sync_resp = self.client.post(
            "/api/v1/merchant/langfuse/datasets/sync",
            headers=self.merchant,
            json={"include_full_shopping": False},
        )
        self.assertEqual(sync_resp.status_code, 200, sync_resp.text)
        datasets = sync_resp.json()["data"]["datasets"]
        names = {d["name"] for d in datasets}
        self.assertEqual(
            names,
            {langfuse_ops.SHOPPING_DATASET, langfuse_ops.SUPPORT_DATASET, langfuse_ops.LISTING_DATASET},
        )
        self.assertTrue(all(d["item_count"] > 0 for d in datasets))

        # Consumer run curated with LANGFUSE_CAPTURE_CONTENT=false must redact raw message
        chat = self.client.post(
            "/api/v1/store/agent/chat",
            headers=self.consumer,
            json={"message": "想买旅行背包 secret-consumer@example.com"},
        ).json()["data"]
        curate = self.client.post(
            f"/api/v1/merchant/langfuse/datasets/from-run/{chat['run_id']}",
            headers=self.merchant,
            json={"expected_note": "Check privacy"},
        )
        self.assertEqual(curate.status_code, 200, curate.text)
        self.assertFalse(curate.json()["data"]["content_captured"])
        conn = api.db()
        row = conn.execute("SELECT input_json, expected_json FROM langfuse_dataset_items WHERE id=?", (f"run-{chat['run_id']}",)).fetchone()
        conn.close()
        self.assertNotIn("secret-consumer@example.com", row["input_json"])
        self.assertNotIn("secret-consumer@example.com", row["expected_json"])

    def test_experiments_variants_compare_annotations_and_quality_gated_deploy(self):
        # 1. Sync datasets
        self.client.post("/api/v1/merchant/langfuse/datasets/sync", headers=self.merchant, json={"include_full_shopping": False})

        # 2. Run standard shopping experiment (deterministic-http)
        exp_std = self.client.post(
            "/api/v1/merchant/langfuse/experiments/run",
            headers=self.merchant,
            json={
                "dataset_name": langfuse_ops.SHOPPING_DATASET,
                "prompt_label": "production",
                "model_variant": "deterministic-http",
                "code_variant": "standard",
                "limit": 10,
            },
        )
        self.assertEqual(exp_std.status_code, 200, exp_std.text)
        std_data = exp_std.json()["data"]
        self.assertEqual(std_data["item_count"], 10)
        self.assertEqual(std_data["pass_rate"], 1.0)

        # 3. Run rules_only code variant (expected lower pass rate on semantic LLM cases -> auto-enqueues annotations)
        exp_rules = self.client.post(
            "/api/v1/merchant/langfuse/experiments/run",
            headers=self.merchant,
            json={
                "dataset_name": langfuse_ops.SHOPPING_DATASET,
                "prompt_label": "concise",
                "model_variant": "deterministic-http",
                "code_variant": "rules_only",
                "limit": 10,
            },
        )
        self.assertEqual(exp_rules.status_code, 200, exp_rules.text)
        rules_data = exp_rules.json()["data"]
        self.assertLess(rules_data["pass_rate"], std_data["pass_rate"])
        self.assertGreater(rules_data["enqueued_annotations"], 0)

        # 4. Compare experiments (ITERATE loop)
        cmp_resp = self.client.get(
            "/api/v1/merchant/langfuse/experiments/compare",
            headers=self.merchant,
            params={"baseline_id": rules_data["id"], "candidate_id": std_data["id"]},
        )
        self.assertEqual(cmp_resp.status_code, 200, cmp_resp.text)
        cmp_data = cmp_resp.json()["data"]
        self.assertGreater(cmp_data["pass_rate_delta"], 0)
        self.assertEqual(cmp_data["recommendation"], "promote")
        self.assertGreater(len(cmp_data["improved_items"]), 0)

        # 5. Quality-gated DEPLOY loop: failing run is blocked (409), passing run succeeds (200)
        blocked = self.client.post(
            "/api/v1/merchant/langfuse/prompts/shopping_guide/promote",
            headers=self.merchant,
            json={"experiment_id": rules_data["id"], "min_pass_rate": 0.95},
        )
        self.assertEqual(blocked.status_code, 409)

        deployed = self.client.post(
            "/api/v1/merchant/langfuse/prompts/shopping_guide/promote",
            headers=self.merchant,
            json={"experiment_id": std_data["id"], "min_pass_rate": 0.95},
        )
        self.assertEqual(deployed.status_code, 200, deployed.text)
        self.assertEqual(deployed.json()["data"]["target_label"], "production")

        # 6. Support & Listing agent datasets also execute cleanly
        for ds_name in (langfuse_ops.SUPPORT_DATASET, langfuse_ops.LISTING_DATASET):
            resp = self.client.post(
                "/api/v1/merchant/langfuse/experiments/run",
                headers=self.merchant,
                json={"dataset_name": ds_name, "model_variant": "deterministic-http", "code_variant": "standard"},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual(resp.json()["data"]["pass_rate"], 1.0, resp.json()["data"])

        # 7. Negative consumer feedback auto-enqueues annotation, merchant completes annotation
        chat = self.client.post("/api/v1/store/agent/chat", headers=self.consumer, json={"message": "旅行背包"}).json()["data"]
        fb = self.client.post(
            f"/api/v1/store/agent-runs/{chat['run_id']}/feedback",
            headers=self.consumer,
            json={"score": 2, "helpful": False, "comment": "不够准确"},
        )
        self.assertEqual(fb.status_code, 200)
        anns = self.client.get("/api/v1/merchant/langfuse/annotations", headers=self.merchant, params={"status": "PENDING"}).json()["data"]
        self.assertGreater(len(anns), 0)
        target_ann = next(a for a in anns if a["run_id"] == chat["run_id"])
        sub = self.client.post(
            f"/api/v1/merchant/langfuse/annotations/{target_ann['id']}/submit",
            headers=self.merchant,
            json={"quality_score": 3, "verdict": "needs_fix", "comment": "补充预算引导", "promote_to_dataset": True},
        )
        self.assertEqual(sub.status_code, 200, sub.text)
        self.assertEqual(sub.json()["data"]["status"], "COMPLETED")
        self.assertIsNotNone(sub.json()["data"]["curated"])

    def test_offline_llm_judge_evaluator(self):
        judge_reply = {"model": "qwen-judge-test", "choices": [{"message": {"content": '{"score": 0.92, "reasoning": "Accurate and grounded."}'}}],
                       "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32}}
        with patch.object(integrations, "QWEN_API_KEY", "test-judge-key"), \
             patch.object(integrations, "urlopen", return_value=io.BytesIO(json.dumps(judge_reply).encode())):
            ev = langfuse_ops._evaluate_llm_judge({"message": "旅行背包"}, {"message": "推荐轻量防泼水旅行背包"}, {"cards": True})
        self.assertIsNotNone(ev)
        self.assertEqual(ev.name, "llm_judge_quality")
        self.assertAlmostEqual(ev.value, 0.92)


if __name__ == "__main__":
    unittest.main(verbosity=2)
