"""Business routing and read-only, account-scoped customer service."""
import re

from backend import returns


SUPPORT_INTENTS = (
    ("refund", r"退款|退钱|返金|\brefund\b"),
    ("return", r"退货|退换|售后|返品|\breturns?\b"),
    ("logistics", r"物流|包裹|发货|快递|运单|送达|配送|追跡|\b(?:track\w*|delivery|shipping)\b"),
    ("order", r"订单|注文|\border\b"),
)
SHOPPING = re.compile(r"(?<!不)(?:想|要|改|准备|打算|重新|再)买|选购|挑选|推荐|想找|^\s*买(?!了)|買いたい|おすすめ|探して|\b(?:buy|shop|recommend)\b", re.I)
ORDER_ID = re.compile(r"(?<![a-z0-9])(?:CB-\d{4}-[a-z0-9]+|[a-z]{0,8}-?\d{6,}[a-z]{0,4})(?![a-z0-9])", re.I)
MARKETS = {
    "US": r"美国|米国|アメリカ|united states(?: of america)?|u\.?s\.?a?\.?",
    "CN": r"中国大陆|中国|mainland china|china|cn",
    "JP": r"日本|japan|jp",
}
DESTINATION = re.compile(
    r"(?:寄(?:往|到)?|发(?:往|到)|送(?:往|到)|目的地(?:为|是)?\s*:?\s*|"
    r"\b(?:ship(?:ping)?|deliver(?:y)?|send)(?:\s+(?:costs?|fees?))?\s+to\s+(?:the\s+)?)\s*("
    + "|".join(MARKETS.values()) + r")(?![a-z])|(" + "|".join(MARKETS.values()) + r")\s*(?:へ(?:配送|発送)?|宛て)", re.I,
)
SHIPPING_FEE = re.compile(r"免运费|运费|包邮|配送费|送料|送料無料|\b(?:free shipping|(?:shipping|delivery) (?:costs?|fees?)|how much is shipping)\b", re.I)
LANDED_COST = re.compile(
    r"(?:包含|含)?\s*(?:运费|税费?)\s*(?:和|及|与|\+|、)\s*(?:运费|税费?)|"
    r"(?:包含|含)\s*(?:运费|税费?|配送费|运税(?:费)?|运)|运费\s*税费|送料(?:込み|込)|税込(?:み)?|"
    r"\b(?:including|includes?|with|incl\.?)\s+(?:shipping|delivery|tax(?:es)?)(?:\s+and\s+(?:shipping|delivery|tax(?:es)?))?\b|"
    r"\b(?:shipping|delivery|tax(?:es)?)(?:\s+and\s+(?:shipping|delivery|tax(?:es)?))?"
    r"\s+included\b|\b(?:shipping|delivery) and tax(?:es)? (?:costs?|fees?)\b|\blanded (?:cost|price)\b", re.I,
)
SHIPPING_PRICE = re.compile(rf"{LANDED_COST.pattern}|{SHIPPING_FEE.pattern}|税费|\btax(?:es)? (?:costs?|fees?)\b", re.I)


def shipping_destinations(text):
    return {code for match in DESTINATION.finditer(text) for code, names in MARKETS.items()
            if re.fullmatch(names, match[1] or match[2], re.I)}


def explicit_intent(text):
    text = re.sub(r"(?:不(?:想|要|用)?|取消)(?:退货|退款|退钱)了?", "", text)
    if SHIPPING_PRICE.search(text):
        text = DESTINATION.sub(" ", text)
    text = SHIPPING_PRICE.sub(" ", text)
    return next((intent for intent, pattern in SUPPORT_INTENTS if re.search(pattern, text, re.I)), None)


def route(text, history, order_id=None):
    """Resolve the active task from this conversation, never lexical recall."""
    previous = {}
    for turn in reversed(history):
        if turn["role"] == "assistant" and turn.get("metadata", {}).get("business_intent"):
            previous = turn["metadata"]
            break
        # Existing conversations have no routing metadata. Only infer from the
        # user's request; old assistant suggestions are not evidence of intent.
        if turn["role"] == "user":
            intent = explicit_intent(turn["content"])
            if intent:
                match = ORDER_ID.search(turn["content"])
                previous = {"business_intent": intent, "order_id": match.group().upper() if match else None}
                break
            if SHOPPING.search(turn["content"]):
                break
    intent = explicit_intent(text)
    active = previous.get("business_intent")
    shopping = bool(SHOPPING.search(text))
    match = ORDER_ID.search(text)
    # A long budget or quantity is not an order number.
    supplied = order_id.strip().upper() if order_id else None
    if match and (match.group().upper().startswith("CB-") or intent or
                  (active and active != "shopping" and not shopping) or text.strip() == match.group()):
        supplied = supplied or match.group().upper()
    if intent == "order" and active in {"return", "refund", "logistics"}:
        intent = active
    if not intent:
        if supplied:
            intent = active if active and active != "shopping" else "order"
        elif active and active != "shopping" and not shopping:
            intent = active
        else:
            intent = "shopping"
    return {"business_intent": intent,
            "order_id": (supplied or previous.get("order_id")) if intent != "shopping" else None}


def respond(conn, user, state, timestamp, lang="zh"):
    """Both chat entry points use the same verified order and return facts."""
    intent, order_id = state["business_intent"], state["order_id"]
    trace = ["识别客服意图", "按当前账号校验订单归属"]
    sources = []
    def say(zh, en, ja):
        return en if lang == "en" else ja if lang == "ja" else zh
    if not user or user["role"] != "consumer":
        answer = say("请先登录消费者账号，再查询订单或办理退货、退款。", "Sign in with a customer account to check orders and returns.", "注文や返品の確認には購入者アカウントでログインしてください。")
    elif not order_id:
        answer = (say("已付款、已发货订单可申请整单退货，已签收订单须在签收后 7 天内申请；商家审核通过后处理模拟退款。",
                      "Paid and shipped orders can be returned in full; delivered orders must be requested within 7 days. Refunds are simulated after merchant approval. ",
                      "支払済み・発送済みの注文は全品返品を申請できます。受取後は7日以内に申請してください。承認後に模擬返金します。") if intent in {"return", "refund"} else "")
        answer += say("请提供要查询或办理售后的平台订单号（CB-开头）或完整运单号，可在“我的订单”中查看。",
                      "Enter the platform order ID (CB-) or full tracking number from My orders.",
                      "注文履歴にある注文番号（CB-）または完全な追跡番号を入力してください。")
    else:
        order, matched_tracking = resolve_order(conn, user["id"], order_id)
        if len(matched_tracking) > 1:
            answer = say(f"运单号 {order_id} 对应你的多个订单，请提供平台订单号：", f"Tracking number {order_id} matches several of your orders. Choose the order ID: ", f"追跡番号 {order_id} は複数の注文に一致します。注文番号を指定してください：") + " / ".join(row["id"] for row in matched_tracking) + "。"
        elif not order:
            answer = say(f"未找到编号 {order_id} 对应的本人订单。请在“我的订单”核对平台订单号（CB-开头）或完整运单号，订单号与运单号不同，位数须一致。",
                         f"No order belonging to you matches {order_id}. Check the exact order ID (CB-) or full tracking number in My orders; these are different identifiers.",
                         f"{order_id} に一致するご本人の注文がありません。注文履歴で注文番号（CB-）または追跡番号の全文・桁数をご確認ください。")
        else:
            reference = order_id
            order_id = state["order_id"] = order["id"]
            sources = ["本人订单实时状态"]
            status = {"PAID": say("已付款，等待商家发货", "paid, awaiting dispatch", "支払済み・発送待ち"),
                      "SHIPPED": say("已发货", "shipped", "発送済み"),
                      "COMPLETED": say("已签收", "delivered", "配達済み"),
                      "REFUNDED": say("已完成模拟退款", "simulated refund completed", "模擬返金完了")}.get(order["status"], order["status"])
            answer = (say(f"已通过运单号 {reference} 匹配到你的订单。", f"Matched your order using tracking number {reference}. ", f"追跡番号 {reference} で注文を確認しました。") if matched_tracking else "")
            answer += say(f"订单 {order_id} 当前状态：{status}。", f"Order {order_id}: {status}. ", f"注文 {order_id} の状態：{status}。")
            if intent in {"return", "refund"}:
                record = conn.execute("SELECT * FROM returns WHERE order_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (order_id,)).fetchone()
                sources.append("本人售后记录")
                if record and record["status"] in {"REQUESTED", "APPROVED", "REFUNDED"}:
                    answer += {"REQUESTED": say("退货申请待商家审核，请在“我的订单 → 售后进度”查看。", "The return awaits merchant review. Check progress in My orders.", "返品申請は審査待ちです。注文履歴で進捗をご確認ください。"),
                               "APPROVED": say("退货申请已审核通过，等待商家处理模拟退款，请在售后进度查看。", "The return is approved and awaits a simulated refund.", "返品は承認済みで、模擬返金を待っています。"),
                               "REFUNDED": say("该申请已完成模拟退款，可在售后进度查看退款记录。", "The simulated refund is complete. Check the return record for details.", "模擬返金は完了しました。返品の詳細をご確認ください。")}[record["status"]]
                else:
                    if record and record["status"] == "REJECTED":
                        answer += say(f"上次退货申请被拒绝，审核说明：{record['review_note']}。", f"The previous return was rejected. Merchant note: {record['review_note']}. ", f"前回の返品は却下されました。審査メモ：{record['review_note']}。")
                    reason = returns.ineligible_reason(conn, order, timestamp)
                    answer += say(reason + "。", "This order is not eligible for a return (status or 7-day deadline).", "注文状態または受取後7日の期限により、返品対象外です。") if reason else say(
                        "可在“我的订单”找到该订单，点击“申请退货”并填写原因；商家审核通过后处理整单模拟退款。",
                        "Open this order in My orders, select Request return and enter the reason. A full simulated refund follows merchant approval.",
                        "注文履歴で対象注文の返品申請を選び、理由を入力してください。承認後に全額を模擬返金します。")
                trace.append("读取售后进度与退货资格")
            elif intent == "logistics":
                latest = conn.execute("SELECT title,detail FROM shipment_events WHERE order_id=? ORDER BY id DESC LIMIT 1", (order_id,)).fetchone()
                if latest:
                    answer += say(f"最新记录：{latest['title']}；{latest['detail']}。", f"Latest tracking update: {latest['title']}; {latest['detail']}.", f"最新の配送記録：{latest['title']}；{latest['detail']}。")
                trace.append("读取订单物流记录")
            else:
                answer += say("你想查询物流，还是办理退货、退款？", "Would you like tracking or return and refund information?", "配送状況、返品、返金のどれを確認しますか？")
    return {"message": answer, "trace": trace, "confidence": 0.97 if sources else 0.65,
            "escalate": False, "sources": sources, "strategy": "direct",
            "retrieval_source": "customer_service", "products": []}


def resolve_order(conn, user_id, reference):
    """Resolve exact references only within this consumer's orders."""
    order = conn.execute("SELECT * FROM orders WHERE id=? COLLATE NOCASE AND user_id=?", (reference, user_id)).fetchone()
    if order:
        return order, []
    matches = conn.execute("""SELECT o.* FROM orders o JOIN shipment_info s ON s.order_id=o.id
                              WHERE o.user_id=? AND s.tracking_number=? COLLATE NOCASE ORDER BY o.id""",
                           (user_id, reference)).fetchall()
    return (matches[0] if len(matches) == 1 else None), matches
