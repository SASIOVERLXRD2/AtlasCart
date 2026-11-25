"""Catalog-grounded product retrieval for shopping-guide turns."""
from __future__ import annotations

import re
from decimal import Decimal

from backend.checkout import CURRENCY_MINOR_UNITS, CURRENCY_TOKEN


# These describe many departments; alone they are not a product subject.
GENERIC_TERMS = {"日常", "便携", "轻量", "旅行", "户外", "通勤", "简约", "小号", "家用", "家庭", "使用", "收纳"}
# Single-character matches are useful for colloquial requests such as “买个包”,
# but only for characters that identify a product type; matching every character
# would turn filler words into recommendations.
PRODUCT_CHARS = set("包鞋衣裤箱壶杯灯帽伞锅桌椅床书笔鼠键线壳裙")
FOLLOW_UP = re.compile(r"预算|便宜|贵|价格|多少钱|[这那]款|[这那][个些]|它|上[面次]|刚才|继续|续航|防水|轻一点|更轻|推荐|budget|cheaper|price|these|those|\bit\b", re.I)
REJECTED_TOPIC = re.compile(r"(?:不要|不想买|不考虑)[^，,。；;]*(?:[，,。；;]|$)")
BUDGET_PREFIX = r"(?:预算|予算)\s*(?:就(?:是)?|只有|是|为|在|不超过)?|不超过|最多|budget\s*(?:of|is|under)?|under"
AFTER_BUDGET_PREFIX = r"\s*:?\s*"
AMOUNT = r"\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千]+"
MONEY_UNIT = r"块钱?|人民币|美元|日元|元|円|CNY|USD|JPY"
OPEN_QUESTION = re.compile(
    r"还?(?:可以|能够?|够)?(?:买(?:到|点|些)?|推荐(?:点|些)?)(?:什么|啥)(?:东西|商品)?|"
    r"还?有什么(?:东西|商品)?(?:可以买|能买|推荐)的?|"
    r"\bwhat (?:can|could) i buy\b|何[がを]買えますか", re.I,
)
OPEN_LIMIT = re.compile(
    rf"(?:我(?:的)?\s*)?(?:(?:{BUDGET_PREFIX}|只有|就有?|有){AFTER_BUDGET_PREFIX})?"
    rf"(?P<prefix>{CURRENCY_TOKEN})?\s*(?P<amount>{AMOUNT})"
    rf"\s*(?P<suffix>{CURRENCY_TOKEN}|块钱?)?\s*(?:的?预算)?\s*(?:以内|以下|で|なら)?", re.I,
)


def match_score(text: str, product: dict) -> tuple[int, str]:
    text = text.casefold()
    best = (0, "")
    titles = [product["title_zh"], *product["translations"].values()]
    for title in titles:
        title = title.casefold()
        if title and title in text:
            best = max(best, (100 + len(title), title))
        for segment in re.findall(r"[\u4e00-\u9fff]+", title):
            for length in range(2, min(len(segment), 12) + 1):
                for start in range(len(segment) - length + 1):
                    term = segment[start:start + length]
                    if term not in GENERIC_TERMS and term in text:
                        best = max(best, (length * 4, term))
            for char in segment:
                if char in PRODUCT_CHARS and char in text:
                    best = max(best, (2, char))
        for term in re.findall(r"[a-z][a-z0-9-]{2,}", title):
            if term in {"the", "and", "for", "set", "travel", "everyday", "portable", "lightweight"}:
                continue
            if re.search(r"(?<![a-z])" + re.escape(term.rstrip("s")) + r"s?(?![a-z])", text):
                best = max(best, (len(term) * 3, term))
    for term in [product["category"], *product["category"].split(" / "), *product["tags"]]:
        if len(term) >= 2 and term not in GENERIC_TERMS and term.casefold() in text:
            best = max(best, (len(term) * 3, term))
    return best


def positive_query(text: str) -> str:
    return REJECTED_TOPIC.sub("", text)


def retrieve(text: str, catalog: list[dict], history: list[dict], *, read_budget: bool = True) -> tuple[list[dict], str, str, Decimal | None]:
    """Prefer this turn; resolve a follow-up only against this conversation."""
    def ranked(query):
        matches = [(match_score(query, p), p) for p in catalog]
        return sorted((item for item in matches if item[0][0]), key=lambda item: (-item[0][0], -item[1]["rating"], item[1]["id"]))

    # Ignore a rejected topic when the user explicitly switches products.
    query = positive_query(text)
    budget = price_limit(query) if read_budget else None
    matches = ranked(query)
    source = "current_message"
    if not matches and query == text and FOLLOW_UP.search(text):
        by_id = {p["id"]: p for p in catalog}
        metadata = {}
        for turn in reversed(history):
            if turn["role"] == "assistant":
                metadata = turn.get("metadata", {})
                if metadata.get("business_intent", "shopping") != "shopping":
                    break
            elif turn["role"] == "user":
                prior_query = positive_query(turn["content"])
                selected = [by_id[pid] for pid in metadata.get("products", []) if pid in by_id]
                matches = ranked(prior_query) if not selected else []
                if budget is None and (selected or matches or metadata.get("retrieval_source") == "conversation_context"):
                    if "guide_budget" in metadata:
                        stored = metadata["guide_budget"]
                        budget = Decimal(str(stored)) if stored is not None else None
                    else:
                        budget = price_limit(prior_query)
                if selected:
                    products = [p for p in selected if p["stock"] > 0]
                    return apply_constraints(text, products, budget), selected[0]["title_zh"], "conversation_context", budget
                if matches:
                    source = "conversation_context"
                    break
                metadata = {}
    if not matches:
        return [], "", "clarification", budget
    subject = matches[0][0][1]
    # A long exact name must not bring along weak matches from another subject.
    threshold = matches[0][0][0]
    matches = [item for item in matches if item[0][0] >= threshold]
    products = [p for _, p in matches if p["stock"] > 0]
    return apply_constraints(text, products, budget), subject, source, budget


def price_limit(text: str) -> Decimal | None:
    budget = re.search(
        rf"(?:{BUDGET_PREFIX}){AFTER_BUDGET_PREFIX}[¥￥$]?\s*({AMOUNT})|({AMOUNT})\s*(?:{MONEY_UNIT})?\s*(?:以内|以下)", text, re.I,
    )
    return budget_amount(budget[1] or budget[2]) if budget else None


def open_budget_terms(text: str) -> tuple[Decimal, tuple[str | None, str | None]] | None:
    parts = OPEN_QUESTION.split(text)
    if len(parts) != 2:
        return None
    before, after = (part.strip(" \t\n,，、.。?!！？") for part in parts)
    if before and after:
        return None
    # Full-match the budget clause so a product or historical reference stays in the regular guide.
    limit = OPEN_LIMIT.fullmatch(before or re.sub(r"^(?:for|with)\s+", "", after, flags=re.I))
    return (budget_amount(limit["amount"]), (limit["prefix"], limit["suffix"])) if limit else None


def budget_amount(amount: str) -> Decimal:
    if amount[0].isdecimal():
        return Decimal(amount)
    digits = dict(zip("零〇一二两三四五六七八九", (0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))
    total, digit = 0, None
    for char in amount:
        if char in digits:
            digit = (digit or 0) * 10 + digits[char]
        else:
            total += (1 if digit is None else digit) * {"十": 10, "百": 100, "千": 1000}[char]
            digit = None
    return Decimal(total + (digit or 0))


def apply_constraints(text: str, products: list[dict], budget: Decimal | None) -> list[dict]:
    if budget is not None:
        numerator, denominator = budget.as_integer_ratio()
        limits = {currency: numerator * unit // denominator for currency, unit in CURRENCY_MINOR_UNITS.items()}
        products = [p for p in products if p["price"] <= limits[p["currency"]]]
    if re.search(r"便宜|低价|cheaper|cheapest", text, re.I):
        products = sorted(products, key=lambda p: p["price"])
    return products
