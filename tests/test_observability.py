"""Exercise the real Langfuse SDK against a local OTLP/score receiver."""

import gzip
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

import backend.app as api
from backend import integrations, observability


class ObservabilityTest(unittest.TestCase):
    def setUp(self):
        self.requests = []
        requests = self.requests

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                requests.append((self.path, body))
                self.send_response(200)
                is_otlp = "/otel/" in self.path
                self.send_header("Content-Type", "application/x-protobuf" if is_otlp else "application/json")
                self.end_headers()
                self.wfile.write(b"" if is_otlp else b'{"successes":[],"errors":[]}')

            def log_message(self, *_):
                pass

        self.receiver = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        self.thread = threading.Thread(target=self.receiver.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.receiver.server_close)
        self.addCleanup(self.receiver.shutdown)
        env = patch.dict(os.environ, {
            "LANGFUSE_TRACING_ENABLED": "true",
            "LANGFUSE_CAPTURE_CONTENT": "false",
            "LANGFUSE_PUBLIC_KEY": "pk-lf-test-" + os.urandom(8).hex(),
            "LANGFUSE_SECRET_KEY": "sk-lf-test-only",
            "LANGFUSE_BASE_URL": f"http://127.0.0.1:{self.receiver.server_port}",
            "LANGFUSE_SAMPLE_RATE": "1",
            "LANGFUSE_TRACING_ENVIRONMENT": "test",
            "NO_PROXY": "127.0.0.1,localhost",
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
        token = self.client.post("/api/v1/auth/login", json={"email": email, "password": password}).json()["data"]["token"]
        return {"Authorization": "Bearer " + token}

    def spans(self):
        observability.flush()
        return [
            span for path, body in self.requests if "/otel/" in path
            for resource in ExportTraceServiceRequest.FromString(body).resource_spans
            for scope in resource.scope_spans for span in scope.spans
        ]

    def attrs(self, span):
        return {item.key: getattr(item.value, item.value.WhichOneof("value")) for item in span.attributes}

    def ask(self, message="旅行背包", **kwargs):
        response = self.client.post("/api/v1/store/agent/chat", headers=self.consumer, json={"message": message, **kwargs})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["data"]

    def test_sessions_parentage_feedback_and_private_content(self):
        first = self.ask()
        second = self.ask("这款多少钱", conversation_id=first["conversation_id"])
        feedback = {"score": 5, "helpful": True, "comment": "private-feedback@example.com"}
        endpoint = f'/api/v1/store/agent-runs/{first["run_id"]}/feedback'
        self.assertEqual(self.client.post(endpoint, headers=self.merchant, json=feedback).status_code, 403)
        self.assertEqual(self.client.post(endpoint, headers=self.consumer, json=feedback).status_code, 200)
        self.assertEqual(self.client.post(endpoint, headers=self.consumer, json=feedback).status_code, 409)
        spans = self.spans()
        agents = [span for span in spans if span.name == "shopping_guide"]
        self.assertEqual(len(agents), 2)
        self.assertNotEqual(agents[0].trace_id, agents[1].trace_id)
        for root in agents:
            attrs = self.attrs(root)
            self.assertEqual(attrs["session.id"], first["conversation_id"])
            self.assertEqual(attrs["user.id"], "USR-DEMO")
            self.assertNotIn("langfuse.observation.input", attrs)
            self.assertNotIn("langfuse.observation.output", attrs)
            retrieval = next(span for span in spans if span.name == "catalog.retrieve" and span.trace_id == root.trace_id)
            self.assertEqual(retrieval.parent_span_id, root.span_id)
            self.assertEqual(self.attrs(retrieval)["session.id"], first["conversation_id"])
        batches = [event for path, body in self.requests if path.endswith("/ingestion")
                   for event in json.loads(body)["batch"] if event["type"] == "score-create"]
        self.assertEqual({event["body"]["name"] for event in batches}, {"user_rating", "user_helpful"})
        conn = api.db()
        run = conn.execute("SELECT * FROM agent_runs WHERE id=?", (first["run_id"],)).fetchone()
        conn.close()
        self.assertGreaterEqual(run["latency_ms"], 0)
        self.assertEqual({event["body"]["traceId"] for event in batches}, {run["langfuse_trace_id"]})
        self.assertNotIn("private-feedback@example.com", repr(self.requests))
        detail = self.client.get(f'/api/v1/merchant/agent-runs/{second["run_id"]}', headers=self.merchant).json()["data"]
        self.assertNotIn("langfuse_trace_id", detail)
        self.assertNotIn("input_text", detail)

    def test_real_generation_tokens_failure_and_monitoring(self):
        model_response = {"model": "qwen-test", "choices": [{"message": {"content": '{"intent":"shopping","status":"need_clarification","product_ids":[]}'}}],
                          "usage": {"prompt_tokens": 123, "completion_tokens": 45, "total_tokens": 168}}
        with patch.object(integrations, "QWEN_API_KEY", "model-test-only"), \
             patch.object(integrations, "urlopen", return_value=io.BytesIO(json.dumps(model_response).encode())):
            success = self.ask("想买份礼物")
        with patch.object(integrations, "QWEN_API_KEY", "model-test-only"), \
             patch.object(integrations, "urlopen", side_effect=OSError("provider-secret-must-not-be-exported")):
            failure = self.ask("想买份礼物")
        self.assertEqual(failure["strategy"], "local_fallback")
        spans = self.spans()
        generations = [span for span in spans if span.name == "qwen.chat"]
        self.assertEqual(len(generations), 2)
        good = next(span for span in generations if self.attrs(span).get("langfuse.observation.level") != "ERROR")
        attrs = self.attrs(good)
        self.assertEqual(json.loads(attrs["langfuse.observation.usage_details"]), {"input": 123, "output": 45, "total": 168})
        self.assertEqual(attrs["langfuse.observation.model.name"], "qwen-test")
        self.assertNotIn("langfuse.observation.input", attrs)
        self.assertNotIn("langfuse.observation.output", attrs)
        root = next(span for span in spans if span.span_id == good.parent_span_id)
        self.assertEqual(root.name, "shopping_guide")
        self.assertNotIn("provider-secret-must-not-be-exported", repr(self.requests))
        data = self.client.get("/api/v1/merchant/analytics/agents", headers=self.merchant).json()["data"]
        self.assertEqual(data["langfuse"]["state"], "configured")
        self.assertEqual(data["monitoring"]["model_calls"], 2)
        self.assertEqual(data["monitoring"]["model_failures"], 1)
        self.assertEqual(data["monitoring"]["reported_total_tokens"], 168)
        self.assertEqual(data["monitoring"]["unknown_usage_runs"], 1)
        self.assertEqual(data["monitoring"]["fallback_count"], 1)
        self.assertGreaterEqual(data["monitoring"]["p95_latency_ms"], data["monitoring"]["avg_latency_ms"])
        self.assertNotEqual(success["run_id"], failure["run_id"])

    def test_capture_opt_in_support_and_listing(self):
        with patch.dict(os.environ, {"LANGFUSE_CAPTURE_CONTENT": "true"}):
            guide = self.ask()
            support = self.client.post("/api/v1/store/agent/support", headers=self.consumer,
                                       json={"message": "我要退货", "email": "demo@example.com"}).json()["data"]
            with patch.object(integrations, "QWEN_API_KEY", ""):
                listing = self.client.post("/api/v1/merchant/listing-drafts/generate", headers=self.merchant,
                                           json={"title": "测试观察商品", "price_cny": 1000, "stock": 1}).json()["data"]
        spans = self.spans()
        self.assertEqual({span.name for span in spans if not span.parent_span_id},
                         {"shopping_guide", "customer_service", "product_listing"})
        root = next(span for span in spans if span.name == "shopping_guide")
        attrs = self.attrs(root)
        self.assertEqual(json.loads(attrs["langfuse.observation.input"])["message"], "旅行背包")
        output = json.loads(attrs["langfuse.observation.output"])
        self.assertEqual(output["message"], guide["message"])
        self.assertEqual([item["id"] for item in output["products"]], [item["id"] for item in guide["products"]])
        self.assertNotEqual(support["conversation_id"], guide["conversation_id"])
        detail = self.client.get(f'/api/v1/merchant/agent-runs/{listing["run_id"]}', headers=self.merchant).json()["data"]
        self.assertTrue(detail["langfuse_trace_id"])
        self.assertEqual([span.name for span in spans if span.name == "support.lookup"], ["support.lookup"])
        self.assertFalse(any(span.name == "qwen.chat" for span in spans))

    def test_disabled_and_missing_configuration_keep_local_monitoring(self):
        observability.shutdown()
        with patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": "false"}):
            observability.configure("test")
        self.assertEqual(observability.status()["state"], "disabled")
        result = self.ask()
        data = self.client.get("/api/v1/merchant/analytics/agents", headers=self.merchant).json()["data"]
        self.assertEqual(data["monitoring"]["timed_runs"], 1)
        self.assertEqual(data["monitoring"]["reported_total_tokens"], 0)
        self.assertEqual(self.requests, [])
        conn = api.db()
        self.assertIsNone(conn.execute("SELECT langfuse_trace_id FROM agent_runs WHERE id=?", (result["run_id"],)).fetchone()[0])
        conn.close()
        with patch.dict(os.environ, {"LANGFUSE_SECRET_KEY": ""}):
            observability.configure("test")
        self.assertEqual(observability.status()["state"], "unconfigured")
        self.ask()


if __name__ == "__main__":
    unittest.main(verbosity=2)
