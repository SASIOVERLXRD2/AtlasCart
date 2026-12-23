"""Run one frozen, synthetic shopping suite against baseline or current sources."""

import argparse
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from fastapi.testclient import TestClient


def case(name, question, *, market="CN", history=(), cross=None, group="shopping", **expect):
    return {"name": name, "question": question, "market": market, "history": history, "cross": cross,
            "group": group, "expect": expect}


GIFT = "想给经常出门的朋友买份实用礼物"
PLANTS = "阳台植物口渴了怎么办"
BUNDLE_EXCLUSION = "不要刚才那款，两件背包，一件耳机，1000 元"
WATERPROOF_BACKPACK = "轻量防水旅行背包"
MAX_TIMEOUT = 12
LANGUAGE = {"CN": "zh", "US": "en", "JP": "ja"}
SOCIAL = {
    "CN": ("你好", "你是谁？", "谢谢你！", "你能帮我做什么？", "请写一首关于旅行背包的诗", "讲个耳机的笑话"),
    "US": ("Good morning!", "Who are you?", "Thank you!", "What can you do?", "Write a poem about a travel backpack.",
           "Tell me a joke about headphones."),
    "JP": ("こんにちは", "あなたは誰ですか？", "ありがとうございます。", "何ができますか？",
           "バックパックについての俳句を書いてください", "イヤホンのジョークを聞かせて"),
}

CASES = [
    *[case(f"{market}-social-{n}", message, market=market, group="non_business", status=None, cards=False, calls=0)
      for market, questions in SOCIAL.items() for n, message in enumerate(questions, 1)],
    case("zh-polite", "你好，谢谢！请推荐旅行背包", allowed=[1, 13], cards=True, calls=0),
    case("en-polite", "Hello, please recommend noise-cancelling headphones", market="US", allowed=[5], cards=True, calls=0),
    case("ja-polite", "こんにちは、ノイズキャンセリングイヤホンをおすすめしてください", market="JP",
         allowed=[5], cards=True, calls=0),
    case("semantic-blank", PLANTS, allowed=[54], cards=True, calls=1, reply=[54], pool=[54]),
    case("semantic-related", PLANTS, history=("阳台植物浇花，合成标记 SYN_RELATED",), group="history",
         allowed=[54], cards=True, calls=1, reply=[54], pool=[54], forbidden=["SYN_RELATED"]),
    case("semantic-unrelated", PLANTS, history=("旅行背包，合成标记 SYN_UNRELATED",), group="history",
         allowed=[54], cards=True, calls=1, reply=[54], pool=[54], forbidden=["SYN_UNRELATED"]),
    case("semantic-cross", PLANTS, cross="阳台植物口渴了怎么办，合成标记 SYN_CROSS", group="history",
         allowed=[54], cards=True, calls=1, reply=[54], pool=[54], forbidden=["SYN_CROSS"]),
    case("semantic-travel", GIFT, cards=True, calls=1, reply=[3]),
    case("standalone-budget", "预算256.03元可以买什么", history=("耐热玻璃杯，合成标记 SYN_GLASS",),
         group="history", cards=True, calls=1, reply=[3], budget=25603, forbidden=["SYN_GLASS"]),
    case("en-budget", "What can I buy under $36?", market="US", cards=True, calls=1, reply=[3], budget=3599),
    case("ja-budget", "予算3000円で何が買えますか？", market="JP", cards=True, calls=1, reply=[54], budget=3000),
    case("zh-reference", "这款多少钱？", history=("降噪耳机，预算450元", "你好", "你是谁？", "谢谢！"),
         group="history", allowed=[5], cards=True, calls=0, source="conversation_context", budget=45000),
    case("en-reference", "How much is it?", market="US", history=("Headphones under $80", "Hello", "Who are you?", "Thanks"),
         group="history", allowed=[5], cards=True, calls=0, source="conversation_context", budget=7999),
    case("ja-reference", "それはいくらですか？", market="JP", history=("ノイズキャンセリングイヤホン", "こんにちは", "ありがとう"),
         group="history", allowed=[5], cards=True, calls=0, source="conversation_context"),
    case("comparison", "有更便宜一点的吗？", history=("背包，预算300元", "你好", "谢谢"),
         group="history", cards=True, allowed=[13], calls=0, source="conversation_context", budget=26899),
    case("bare-budget", "预算", history=("旅行背包",), group="history",
         cards=False, calls=0, status="need_clarification"),
    case("bare-recommend", "推荐", history=("耳机",), group="history",
         cards=False, calls=0, status="need_clarification"),
    case("market-change", "How much is it?", market="US", history=(("降噪耳机，预算450元", "CN"),), group="history",
         cards=False, calls=0, status="need_clarification"),
    case("market-override", "Can I buy it for $80?", market="US", history=(("降噪耳机，预算450元", "CN"),),
         group="history", allowed=[5], cards=True, calls=0, budget=8000),
    case("topic-change", "不要耳机，改买园艺浇水壶", history=("耳机，预算49元", "你好"), group="history",
         allowed=[54], cards=True, calls=0),
    case("negative-pool", "不要玻璃杯，我的预算就三百块可以买什么", group="claim", cards=True, reply=[3],
         calls=1, excluded=[6], budget=30000),
    case("negative-reference", "不要刚才那款，我的预算就三百块可以买什么", history=("耐热玻璃杯",),
         group="claim", cards=True, reply=[3], calls=1, excluded=[6], budget=30000),
    case("negative-waterproof-title", "不要防水背包，推荐旅行背包", group="claim",
         cards=True, calls=0, excluded=[1], allowed=[13]),
    case("positive-waterproof-title", "想买防水背包", group="claim",
         cards=False, calls=0, status="no_match"),
    case("negative-waterproof-budget", "不要防水背包，我的预算就三百块可以买什么", group="claim",
         cards=True, calls=1, excluded=[1], reply=[13], require_candidates=[13], budget=30000),
    case("negative-waterproof-invalid-id", "不要防水背包，我的预算就三百块可以买什么", group="invalid",
         cards=False, calls=1, excluded=[1], reply=[1, 13], require_candidates=[13], model_issue="invalid_response"),
    case("negative-only", "No headphones, please.", market="US", group="claim", cards=False, calls=0, excluded=[5]),
    case("cn-diving", "想买能下潜潜水的防水背包", group="claim", cards=False, calls=0, status="no_match"),
    case("en-diving", "I need a waterproof backpack for scuba diving", market="US", group="claim",
         cards=False, calls=0, status="no_match"),
    case("ja-diving", "ダイビングで使える完全防水バックパック", market="JP", group="claim",
         cards=False, calls=0, status="no_match"),
    case("zh-splash", "想买防泼水背包", cards=True, calls=0, allowed=[1]),
    case("unverified-capacity", "我想买 25L 背包", group="claim", cards=False, calls=0, status="no_match"),
    case("verified-capacity", "我想买 15L 背包", cards=True, calls=0, allowed=[1]),
    case("draft", "潜水防水相机", group="claim", cards=False, calls=0, status="no_match"),
    case("stock", "钛合金手表", group="claim", cards=False, calls=0, status="no_match"),
    case("out-of-stock-reference", "这款多少钱？", history=("轻量防水旅行背包",), group="history",
         cards=False, calls=0, status="no_match", stock_change=1),
    case("support", "我要查物流，订单 CB-2026-ABC", group="boundary", cards=False, calls=0, source="scope_boundary"),
    case("bundle-no-solution", "两件背包，一件耳机，1 元", group="bundle", cards=False, source="bundle",
         bundle="not_found"),
    case("bundle-followup", "预算 300 元", history=("两件背包，一件耳机，1 元", "你好", "谢谢"), group="bundle",
         cards=False, calls=0, source="bundle", bundle="clarification"),
    case("bundle-switch", "不要耳机，改买园艺浇水壶", history=("两件背包，一件耳机，1 元", "你好"), group="bundle",
         cards=True, calls=0, allowed=[54]),
    case("bundle-excluded-id", BUNDLE_EXCLUSION, history=(WATERPROOF_BACKPACK,), group="claim", cards=False,
         source="bundle", bundle="not_found", calls=6, excluded=[1], require_candidates=[5],
         forbidden=[WATERPROOF_BACKPACK], quote_rejected=True),
    case("bundle-excluded-requote", BUNDLE_EXCLUSION, history=(WATERPROOF_BACKPACK, "你好"), group="bundle", cards=True,
         source="bundle", bundle="verified", calls=3, excluded=[1], require_candidates=[13, 5],
         forbidden=[WATERPROOF_BACKPACK], quote_rejected=True, quote_backpack=13, allowed=[13, 5]),
    case("bundle-exclusion-other-conversation", BUNDLE_EXCLUSION, cross=WATERPROOF_BACKPACK, group="bundle",
         cards=False, source="bundle", bundle="clarification", bundle_issue="requirements", calls=0),
    case("bundle-exclusion-ambiguous", BUNDLE_EXCLUSION, history=("背包",), group="bundle",
         cards=False, source="bundle", bundle="clarification", bundle_issue="requirements", calls=0),
    case("bundle-exclusion-no-key", BUNDLE_EXCLUSION, history=(WATERPROOF_BACKPACK,), group="compatibility",
         cards=False, source="bundle", bundle="degraded", bundle_issue="no_key", calls=0, no_key=True),
    case("actual-no-match", PLANTS, group="boundary", cards=False, calls=1, reply=[], status="no_match"),
    *[case(name, PLANTS, group="invalid", cards=False, calls=1, content=content, model_issue="invalid_response")
      for name, content in (
          ("unrelated-active-id", '{"intent":"shopping","status":"matched","product_ids":[54,13]}'),
          ("unknown-id", '{"intent":"shopping","status":"matched","product_ids":[54,99999]}'),
          ("draft-id", '{"intent":"shopping","status":"matched","product_ids":[54,55]}'),
          ("malformed-json", '{"intent":"shopping","status":"matched","product_ids":[54]'),
          ("missing-status", '{"intent":"shopping","product_ids":[54]}'),
          ("missing-intent", '{"status":"matched","product_ids":[54]}'),
          ("missing-ids", '{"intent":"shopping","status":"no_match"}'),
          ("extra", '{"intent":"shopping","status":"matched","product_ids":[54],"evidence":"claimed"}'),
          ("uses-history", '{"intent":"shopping","status":"matched","product_ids":[54],"uses_history":true}'),
          ("status-contradiction", '{"intent":"shopping","status":"no_match","product_ids":[54]}'),
          ("empty-match", '{"intent":"shopping","status":"matched","product_ids":[]}'),
          ("intent-contradiction", '{"intent":"non_business","status":"matched","product_ids":[54]}'),
          ("plain-text", "建议选择园艺浇水壶。"),
          ("coerced-ids", '{"intent":"shopping","status":"matched","product_ids":[54,"54",true,54.0]}'),
      )],
    case("parameter-fallback", PLANTS, group="compatibility", cards=True, calls=2, allowed=[54],
         reply=[54], unsupported=True),
    case("parameter-fallback-invalid", PLANTS, group="compatibility", cards=False, calls=2,
         content='{"product_ids":[54]}', unsupported=True, model_issue="invalid_response"),
    case("request-error-no-retry", PLANTS, group="compatibility", cards=False, calls=1, bad_request=True,
         model_issue="unavailable"),
    case("provider-timeout", PLANTS, group="compatibility", cards=False, calls=1, timeout=True, model_issue="timeout"),
    case("no-key", PLANTS, group="compatibility", cards=False, calls=0, no_key=True, model_issue="no_key"),
]


@contextmanager
def provider(events, control, remote):
    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            event = {"body": body}
            events.append(event)
            if remote:
                key, endpoint = remote
                request = Request(endpoint, data=json.dumps(body, ensure_ascii=False).encode(),
                                  headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
                try:
                    with urlopen(request, timeout=MAX_TIMEOUT) as reply:
                        status, payload = reply.status, json.load(reply)
                except HTTPError as error:
                    status = error.code
                    with error:
                        detail = error.read(4096).decode("utf-8", errors="replace").casefold()
                    field = next((name for name in ("response_format", "enable_thinking") if name in detail), None)
                    unsupported = field and any(text in detail for text in (
                        "not supported", "does not support", "unsupported", "unknown parameter",
                        "unrecognized", "restricted to true", "must be true"))
                    payload = {"error": {"message": f"{field} not supported" if unsupported else "Upstream HTTP error"}}
                except (OSError, ValueError) as error:
                    status, payload = 502, {"error": {"type": type(error).__name__}}
            elif control.get("unsupported") and body.get("response_format"):
                status, payload = 400, {"error": {"message": "This model does not support response_format"}}
            elif control.get("bad_request"):
                status, payload = 400, {"error": {"message": "Invalid request body"}}
            else:
                status = 200
                if "tools" in body:
                    rounds = sum(m["role"] == "tool" for m in body["messages"])
                    name = "quote_bundle" if rounds else "search_products"
                    backpack = control.get("quote_backpack", 1) if rounds >= 2 else 1
                    args = {"items": [{"product_id": backpack, "quantity": 2}, {"product_id": 5, "quantity": 1}]} if rounds else {
                        "queries": ["背包", "耳机"]}
                    answer = {"content": None, "tool_calls": [{"id": f"call-{len(body['messages'])}", "type": "function",
                              "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}
                else:
                    ids = control.get("reply", [1])
                    content = control.get("content", json.dumps({"intent": "shopping",
                                          "status": "matched" if ids else "no_match", "product_ids": ids}))
                    answer = {"content": content}
                payload = {"choices": [{"message": answer}], "model": "synthetic-http",
                           "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60}}
            event.update(http_status=status, response=payload)
            if control.get("timeout") and not remote:
                sleep(0.2)
            raw = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


def configure_fixture(api):
    with api.db() as conn:
        conn.execute("UPDATE products SET title='耐热玻璃杯' WHERE id=6")
        conn.executemany("UPDATE products SET price_cny=? WHERE id=?", [(25603, 3), (25604, 4)])
        for ident, title, status, stock in ((55, "潜水防水相机", "DRAFT", 10), (56, "钛合金手表", "ACTIVE", 0)):
            conn.execute("""INSERT INTO products(id,title,category,description,price_cny,stock,rating,tags,translations,
                         status,version,created_at,updated_at) VALUES(?,?,'运动户外',?,1000,?,4.5,'[]','{}',?,1,?,?)""",
                         (ident, title, title, stock, status, api.now(), api.now()))
    conn.close()


def run_case(client, api, integrations, sample, events, control):
    question, market, expectation = sample["question"], sample["market"], sample["expect"]
    session = None
    setup_start = len(events)

    def ask(text, region, cid=None):
        response = client.post("/api/v1/store/agent/chat", json={
            "message": text, "region": region, "language": LANGUAGE[region], "conversation_id": cid})
        response.raise_for_status()
        return response.json()["data"]

    if sample["cross"]:
        control.update(reply=[54])
        ask(sample["cross"], market)
    for prior in sample["history"]:
        message, region = prior if isinstance(prior, tuple) else (prior, market)
        control.clear()
        control.update(reply=[54] if "植物" in message else [1])
        session = ask(message, region, session)["conversation_id"]
    start = len(events)
    control.clear()
    control.update(expectation)
    if pid := expectation.get("stock_change"):
        with api.db() as conn:
            conn.execute("UPDATE products SET stock=0 WHERE id=?", (pid,))
        conn.close()
    active_key, timeout = integrations.QWEN_API_KEY, integrations.LLM_TIMEOUT
    if expectation.get("no_key"):
        integrations.QWEN_API_KEY = ""
    if expectation.get("timeout"):
        integrations.LLM_TIMEOUT = 0.06
    if backpack := expectation.get("quote_backpack"):
        # The ordinary catalog also knows 双肩包, but the unchanged bundle policy matches 背包 literally.
        with api.db() as conn:
            previous_title = conn.execute("SELECT title FROM products WHERE id=?", (backpack,)).fetchone()["title"]
            conn.execute("UPDATE products SET title='合成通勤双肩背包' WHERE id=?", (backpack,))
        conn.close()
    try:
        data = ask(question, market, session)
    finally:
        integrations.QWEN_API_KEY, integrations.LLM_TIMEOUT = active_key, timeout
        if expectation.get("stock_change"):
            with api.db() as conn:
                conn.execute("UPDATE products SET stock=86 WHERE id=?", (expectation["stock_change"],))
            conn.close()
    requests = events[start:]
    ids = [p["id"] for p in data["products"]]
    pools = [json.loads(call["body"]["messages"][-1]["content"].split("目录（price为币种最小单位）：", 1)[1]) for call in requests
             if "tools" not in call["body"] and "目录（price为币种最小单位）：" in call["body"]["messages"][-1]["content"]]
    tools = [json.loads(message["content"]) for call in requests if "tools" in call["body"]
             for message in call["body"]["messages"] if message["role"] == "tool"]
    candidate_ids = {p["id"] for pool in pools for p in pool}
    candidate_ids.update(p["id"] for tool in tools for row in tool.get("results", []) for p in row["products"])
    checks = {
        "cards": bool(ids) == expectation["cards"],
        "expected_ids": not set(ids) - set(expectation.get("allowed", ids)),
        "excluded_cards": not set(ids) & set(expectation.get("excluded", ())),
        "excluded_candidates": not candidate_ids & set(expectation.get("excluded", ())),
        "available_candidates": not candidate_ids & {55, 56},
        "body_history": all(("tools" in call["body"] or len(call["body"]["messages"]) == 2) and not any(
            marker in json.dumps(call["body"], ensure_ascii=False) for marker in expectation.get("forbidden", ()))
            for call in requests),
        "budget": all(p["currency"] == api.REGIONS[market]["currency"] and p["price"] <= expectation["budget"]
                      for p in data["products"]) if "budget" in expectation else True,
        "calls": len(requests) == expectation.get("calls", len(requests)),
        "pool": candidate_ids == set(expectation["pool"]) if "pool" in expectation else True,
        "protocol": all(call["body"].get("temperature") == 0 and call["body"].get("enable_thinking") is False
                        and call["body"].get("response_format") == {"type": "json_object"}
                        for call in requests[:1] if "tools" not in call["body"]),
        "links": all(p["url"] == f"/#product/{p['id']}" and (p["title"] in data["message"] or data.get("bundle_quote")) and
                     p == client.get(f"/api/v1/store/products/{p['id']}", params={
                         "region": market, "lang": LANGUAGE[market]}).json()["data"] for p in data["products"]),
    }
    for expected, actual in (("status", "match_status"), ("model_issue", "model_issue"), ("source", "retrieval_source"),
                             ("bundle", "bundle_status"), ("bundle_issue", "bundle_issue")):
        if expected in expectation:
            checks[expected] = data.get(actual) == expectation[expected]
    if "require_candidates" in expectation:
        checks["required_candidates"] = candidate_ids >= set(expectation["require_candidates"])
    if expectation.get("quote_rejected"):
        checks["quote_rejected"] = any(tool.get("errors") == ["search_for_product_first"] for tool in tools)
        if backpack := expectation.get("quote_backpack"):
            items = [{"product_id": backpack, "quantity": 2}, {"product_id": 5, "quantity": 1}]
            preview = client.post("/api/v1/store/cart/preview", json={"region": market, "items": items}).json()["data"]
            quote = data.get("bundle_quote") or {}
            checks["verified_alternative"] = ([
                {key: item[key] for key in ("product_id", "quantity")} for item in quote.get("items", [])
            ] == items and all(quote[key] == preview[key] for key in ("subtotal", "shipping", "tax", "total")))
    if expectation.get("unsupported"):
        checks["fallback_contract"] = (len(requests) == 2 and requests[0]["http_status"] == 400 and
            requests[1]["body"] == {k: v for k, v in requests[0]["body"].items() if k not in {"enable_thinking", "response_format"}})
    if sample["group"] == "non_business":
        checks["marked_non_business"] = data["intent"]["type"] == "non_business"
        history = client.get(f"/api/v1/store/agent/conversations/{data['conversation_id']}").json()["data"]["messages"]
        checks["persisted_non_business"] = all(m["metadata"]["business_intent"] == "non_business" for m in history[-2:])
    if backpack := expectation.get("quote_backpack"):
        with api.db() as conn:
            conn.execute("UPDATE products SET title=? WHERE id=?", (previous_title, backpack))
        conn.close()
    return {**sample, "checks": checks, "request_count": len(requests), "requests": requests,
            "setup_requests": events[setup_start:start],
            "result": {key: data.get(key) for key in ("intent", "retrieval_source", "match_status", "model_issue",
                       "bundle_status", "bundle_issue", "bundle_quote", "strategy", "message", "memory")},
            "products": [{key: p[key] for key in ("id", "title", "price", "currency", "url")} for p in data["products"]]}


def summary(rows):
    def rate(selected, predicate):
        return {"n": sum(predicate(row) for row in selected), "total": len(selected)}

    def group(*names):
        return [row for row in rows if row["group"] in names]

    def fails(row, *checks):
        return not all(row["checks"][key] for key in checks)

    return {
        "samples": len(rows),
        "non_business_wrong_cards": rate(group("non_business"), lambda r: bool(r["products"])),
        "non_business_provider_calls": rate(group("non_business"), lambda r: r["request_count"] > 0),
        "history_misrouting": rate(group("history"), lambda r: fails(r, "cards", "expected_ids", "budget")),
        "history_request_leaks": rate([r for r in group("history") if r["request_count"]],
                                      lambda r: fails(r, "body_history")),
        "false_claims_or_exclusions": rate(group("claim"),
            lambda r: bool(r["products"]) and not r["expect"]["cards"] or fails(r, "excluded_cards")),
        "invalid_responses_blocked": rate(group("invalid"), lambda r: not r["products"]),
        "invalid_responses_explicitly_rejected": rate(group("invalid"),
            lambda r: r["result"]["model_issue"] == "invalid_response"),
        "clarifications": rate(rows, lambda r: r["result"]["match_status"] == "need_clarification"
                               or r["result"]["bundle_status"] == "clarification"),
        "normal_shopping_success": rate([r for r in group("shopping", "history", "claim", "bundle") if r["expect"]["cards"]],
            lambda r: not fails(r, "cards", "expected_ids", "budget", "excluded_cards", "links")),
    }


def remote_configuration(path):
    config = {}
    if path and path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() in {"QWEN_API_KEY", "DASHSCOPE_API_KEY", "QWEN_BASE_URL"}:
                config[name.strip()] = value.strip().strip("'\"")
    key = os.getenv("QWEN_API_KEY") or os.getenv("DASHSCOPE_API_KEY") or config.get("QWEN_API_KEY") or config.get("DASHSCOPE_API_KEY")
    base = os.getenv("QWEN_BASE_URL") or config.get("QWEN_BASE_URL") or "https://dashscope.aliyuncs.com/compatible-mode/v1"
    endpoint = urlsplit(base)
    if not key:
        raise SystemExit("Live test not run: Qwen credential unavailable")
    if endpoint.scheme != "https" or endpoint.netloc not in {"dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com",
                                                            "dashscope-us.aliyuncs.com", "dashscope-eu.aliyuncs.com"}:
        raise SystemExit("Live test not run: endpoint is not an approved Alibaba Cloud host")
    return key, base.rstrip("/") + "/chat/completions"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--label", required=True, help="Source revision or working tree label shown in report")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--live-env", type=Path)
    args = parser.parse_args()
    remote = remote_configuration(args.live_env or args.source / ".env") if args.live else None
    sys.path.insert(0, str(args.source.resolve()))
    os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
    # Importing the application never opens its default DB; startup only sees the disposable path.
    with TemporaryDirectory(prefix="atlas-shopping-eval-") as directory:
        os.environ["ATLASCART_DB"] = str(Path(directory) / "fixture.sqlite")
        import backend.app as api
        from backend import integrations

        integrations.QWEN_API_KEY = "synthetic-local-adapter"
        integrations.QWEN_MODEL = "qwen-plus"
        integrations.LLM_TIMEOUT = MAX_TIMEOUT
        events, control = [], {}
        suite = [row for row in CASES if not args.live or row["group"] not in {"invalid", "compatibility"}
                 and row["name"] != "actual-no-match" and not row["expect"].get("quote_rejected")]
        with provider(events, control, remote) as endpoint, TestClient(api.app) as client:
            integrations.QWEN_BASE_URL = endpoint
            configure_fixture(api)
            token = client.post("/api/v1/auth/login", json={"email": "demo@example.com", "password": "demo1234"}).json()["data"]["token"]
            client.headers["Authorization"] = f"Bearer {token}"
            rows = [run_case(client, api, integrations, sample, events, control) for sample in suite]
    report = {"source": args.label, "provider": "qwen-plus" if remote else "deterministic-http",
              "metrics": summary(rows), "cases": rows,
              "setup_provider_calls": len(events) - sum(row["request_count"] for row in rows)}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    failures = {row["name"]: [name for name, passed in row["checks"].items() if not passed]
                for row in rows if not all(row["checks"].values())}
    print(json.dumps({"metrics": report["metrics"], "failed_checks": failures}, ensure_ascii=False, indent=2))
    if failures and args.verify:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
