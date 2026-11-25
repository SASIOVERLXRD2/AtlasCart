"""Catalog-grounded product retrieval for shopping-guide turns."""
from __future__ import annotations

import re
from decimal import Decimal

from backend.catalog import CATEGORY_TREE, category_matches
from backend.checkout import CURRENCY_MINOR_UNITS, CURRENCY_TOKEN, parse_budget


# These describe many departments; alone they are not a product subject.
GENERIC_TERMS = {"日常", "便携", "轻量", "旅行", "户外", "通勤", "简约", "小号", "家用", "家庭", "使用", "收纳"}
# Single-character matches are useful for colloquial requests such as “买个包”,
# but only for characters that identify a product type; matching every character
# would turn filler words into recommendations.
PRODUCT_CHARS = set("包鞋衣裤箱壶杯灯帽伞锅桌椅床书笔鼠键线壳裙")
FOLLOW_UP = re.compile(r"预算|便宜|贵|价格|多少钱|[这那]款|[这那][个些]|它|上[面次]|刚才|继续|续航|防水|轻一点|更轻|推荐|budget|cheaper|price|these|those|\bit\b", re.I)
REJECTED_TOPIC = re.compile(r"(?:不要|不想买|不考虑)[^，,。；;]*(?:[，,。；;]|$)")
BUDGET_PREFIX = r"(?:预算|予算)\s*(?:就(?:是)?|只有|是|为|在|不超过)?|不超过|最多|\bbudget\s*(?:of|is|under)?"
UPPER_PREFIX = r"低于|不到|小于|\b(?:under|below|less than|at most|up to|no more than)\b"
AFTER_BUDGET_PREFIX = r"\s*:?\s*"
AMOUNT = r"\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千]+"
MONEY = rf"(?P<prefix>{CURRENCY_TOKEN})?\s*(?P<amount>{AMOUNT})\s*(?P<suffix>{CURRENCY_TOKEN}|块钱?|\b(?:dollars?|yuan|yen)\b)?"
LIMIT = re.compile(
    rf"(?:(?P<leader>{BUDGET_PREFIX}|{UPPER_PREFIX}){AFTER_BUDGET_PREFIX})?"
    rf"{MONEY}\s*(?P<trailer>以内|以下|未満|まで|or less\b)?", re.I,
)
EXCLUSIVE = re.compile(r"低于|不到|小于|未満|\b(?:under|below|less than)\b", re.I)
OPEN_QUESTION = re.compile(
    r"还?(?:可以|能够?|够)?(?:买(?:到|点|些)?|推荐(?:点|些)?)(?:什么|啥)(?:东西|商品)?|"
    r"还?有什么(?:东西|商品)?(?:可以买|能买|推荐)的?|"
    r"\bwhat (?:can|could) i buy\b|何[がを]買えますか", re.I,
)
OPEN_LIMIT = re.compile(
    rf"(?:我(?:的)?\s*)?(?:(?:{BUDGET_PREFIX}|{UPPER_PREFIX}|只有|就有?|有){AFTER_BUDGET_PREFIX})?"
    rf"{MONEY}\s*(?:的?预算)?\s*(?:以内|以下|で|なら)?", re.I,
)
LIST_MARKER = re.compile(r"所有|全部|全て|すべて|全(?:商品|製品|アイテム)|一[覧览]|\b(?:all|every|everything)\b", re.I)
LIST_ACTION = re.compile(
    r"罗列|列出来?|列举|展示|显示|查看|给我看?|找出|想看|看看|看一下|有哪些|一[覧览](?:にして|表示|で見たい)?|見せて|表示(?:して)?|教えて|"
    r"\b(?:list|show|display|see|find|what are|give me)\b", re.I,
)
LIST_FILLER = re.compile(
    r"^(?:请|帮我|一下|把|在售|有库存的?|可买的?|可以购买的?|的|可供选择的?|(?:价格|售价|单价)在?|の|在庫(?:がある|あり)?|買える|で買える|"
    r"\b(?:please|(?:can|could|would) you|the)\b)\s*|"
    r"(?:的?(?:东西|商品|产品|货品|选项)|(?:价格|售价|单价)在?|一下|ください|買える(?:商品)?|(?:商品|製品|アイテム)(?:を|の)?|"
    r"\b(?:me|available|in stock|products?|items?|things?|options?|that cost|costing|priced)\b)\s*$", re.I,
)
HEADPHONES = re.compile(r"耳机|耳機|耳麦|耳麥|イヤホン|ヘッドホン|\b(?:headphones?|headsets?|earbuds?|earphones?)\b", re.I)
HEADPHONE_ACCESSORIES = re.compile(r"保护套|保护壳|收纳盒|收纳袋|ケース|\b(?:cases?|pouches?|holders?|covers?)\b", re.I)
NOISE_CANCELLING = re.compile(
    r"降噪|消噪|隔绝噪[音声]|ノイズ(?:キャンセリング|低減)|\b(?:anc|noise[- ]cancel\w*|(?:cancel\w*|block\w*|reduc\w*) (?:out )?noise)\b", re.I,
)
FEATURES = (
    NOISE_CANCELLING,
    re.compile(r"蓝牙|ブルートゥース|\bbluetooth\b", re.I),
    re.compile(r"快充|急速充電|\b(?:fast|quick)[ -]charg\w*\b", re.I),
    re.compile(r"防[水泼]|撥水|防水|\b(?:waterproof|water[- ]resistant)\b", re.I),
)
UNAVAILABLE_TYPE = re.compile(
    r"枪支|枪械|手枪|步枪|弹药|毒品|处方药|槍械|銃器|弾薬|処方薬|\b(?:firearms?|ammunition|prescription (?:medicine|drugs?))\b", re.I,
)
CATEGORIES = sorted({name for parent, children in CATEGORY_TREE.items() for name in (parent, *children)}
                    - GENERIC_TERMS, key=lambda name: (-len(name), name))
WEAK_ENGLISH_TERMS = {"the", "and", "for", "set", "travel", "everyday", "portable", "lightweight", "commuter", "commuting"}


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
            if term in WEAK_ENGLISH_TERMS:
                continue
            if re.search(r"(?<![a-z])" + re.escape(term.rstrip("s")) + r"s?(?![a-z])", text):
                best = max(best, (len(term) * 3, term))
    for term in [product["category"], *product["category"].split(" / "), *product["tags"]]:
        if len(term) >= 2 and term not in GENERIC_TERMS and term.casefold() in text:
            best = max(best, (len(term) * 3, term))
    return best


def positive_query(text: str) -> str:
    return REJECTED_TOPIC.sub("", text)


def normalize_budget_typo(text: str) -> str:
    text = re.sub(rf"({AMOUNT})(\s*)快(?=\s*(?:钱|以内|以下|的?预算|可以买|能买))", r"\1\2块", text)
    return re.sub(rf"((?:{BUDGET_PREFIX}){AFTER_BUDGET_PREFIX}(?:{AMOUNT})\s*)快(?=\s*(?:[,，。;；]|$))", r"\1块", text)


def budget_match(text: str) -> re.Match | None:
    return next((match for match in LIMIT.finditer(text) if match["leader"] or match["trailer"]), None)


def budget_terms(match: re.Match) -> tuple[Decimal, tuple[str | None, str | None]]:
    suffix = match["suffix"]
    currency = {"dollar": "USD", "dollars": "USD", "yuan": "CNY", "yen": "JPY"}.get((suffix or "").casefold(), suffix)
    return budget_amount(match["amount"]), (match["prefix"], currency)


def budget_in_market(terms, match, currency):
    limit, issue = parse_budget(*terms, currency, CURRENCY_MINOR_UNITS[currency])
    if limit is not None and match and EXCLUSIVE.search(match.group()):
        limit -= 1
    return limit, issue


def list_condition(text: str) -> str | None:
    marker = LIST_MARKER.search(text)
    if not marker or not (LIST_ACTION.search(text) or marker.start() == 0):
        return None
    if limit := budget_match(text):
        text = text[:limit.start()] + " " + text[limit.end():]
    text = LIST_ACTION.sub(" ", LIST_MARKER.sub(" ", text)).strip(" ,，。.!?！?？:：を")
    while (cleaned := LIST_FILLER.sub("", text).strip(" ,，。.!?！?？:：を")) != text:
        text = cleaned
    return text


def product_text(product: dict) -> str:
    return " ".join([product["title_zh"], *product["translations"].values(), product["category"],
                     *product["tags"], product["description_zh"], *product["description_translations"].values()])


def subject_filter(text: str, catalog: list[dict]) -> tuple[list[dict], str]:
    if blocked := UNAVAILABLE_TYPE.search(text):
        return [], blocked.group()
    if HEADPHONES.search(text) or (NOISE_CANCELLING.search(text) and re.search(r"听歌|听音乐|音楽|\bmusic\b", text, re.I)):
        accessories = bool(HEADPHONE_ACCESSORIES.search(text))
        return [product for product in catalog if any(
            HEADPHONES.search(title) and bool(HEADPHONE_ACCESSORIES.search(title)) == accessories
            for title in (product["title_zh"], *product["translations"].values()))], "耳机配件" if accessories else "耳机"
    return catalog, next((category for category in CATEGORIES if category in text), "")


def with_features(text: str, products: list[dict]) -> list[dict]:
    required = [feature for feature in FEATURES if feature.search(text)]
    return [product for product in products if all(feature.search(product_text(product)) for feature in required)]


def list_matches(condition: str, catalog: list[dict]) -> list[dict]:
    if not condition:
        return catalog
    subjects = re.split(r"\s+(?:and|or)\s+|以及|[和与或、]", condition, flags=re.I)
    if len(subjects) > 1 and all(subject.strip() for subject in subjects):
        return list({p["id"]: p for subject in subjects for p in list_matches(subject.strip(), catalog)}.values())
    candidates, subject = subject_filter(condition, catalog)
    if subject in {"耳机", "耳机配件"} or not candidates:
        return with_features(condition, candidates)
    text = condition
    for feature in FEATURES:
        text = feature.sub(" ", text)
    text = text.strip()
    if subject == text:
        candidates = [p for p in candidates if category_matches(p["category"], subject) or match_score(subject, p)[0] >= len(subject) * 3]
        return with_features(condition, candidates)
    if not text:
        return with_features(condition, candidates)
    matches = [(match_score(text, product), product) for product in candidates]
    strongest = max((score for score, _ in matches), default=(0, ""))
    term = strongest[1]
    return with_features(condition, [p for score, p in matches if term and
                          (score == strongest or match_score(term, p)[0] >= (len(term) * 3 if len(term) > 1 else 2))])


def retrieve(text: str, catalog: list[dict], history: list[dict], budget: Decimal | None = None) -> tuple[list[dict], str, str, Decimal | None]:
    """Prefer this turn; resolve a follow-up only against this conversation."""
    def ranked(query):
        candidates, subject = subject_filter(query, catalog)
        matches = [(match_score(query, p), p) for p in with_features(query, candidates)]
        if subject in {"耳机", "耳机配件"}:
            matches = [((max(score[0], 1), subject), p) for score, p in matches]
        matches = sorted((item for item in matches if item[0][0]), key=lambda item: (-item[0][0], -item[1]["rating"], item[1]["id"]))
        return matches, subject

    # Ignore a rejected topic when the user explicitly switches products.
    query = positive_query(text)
    matches, known_subject = ranked(query)
    source = "current_message"
    if not matches and not known_subject and query == text and FOLLOW_UP.search(text):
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
                matches, known_subject = ranked(prior_query) if not selected else ([], "")
                if budget is None and (selected or matches or known_subject or metadata.get("retrieval_source") == "conversation_context"):
                    if "guide_budget" in metadata:
                        stored = metadata["guide_budget"]
                        budget = Decimal(str(stored)) if stored is not None else None
                    else:
                        budget = price_limit(prior_query)
                if selected:
                    products = with_features(text, [p for p in selected if p["stock"] > 0])
                    return apply_constraints(text, products, budget), selected[0]["title_zh"], "conversation_context", budget
                if matches or known_subject:
                    source = "conversation_context"
                    break
                if metadata.get("retrieval_source") == "catalog_list":
                    break
                metadata = {}
    if not matches:
        return [], known_subject, source if known_subject else "clarification", budget
    subject = matches[0][0][1]
    # A long exact name must not bring along weak matches from another subject.
    threshold = matches[0][0][0]
    matches = [item for item in matches if item[0][0] >= threshold]
    products = [p for _, p in matches if p["stock"] > 0]
    return apply_constraints(text, products, budget), subject, source, budget


def price_limit(text: str) -> Decimal | None:
    match = budget_match(text)
    return budget_terms(match)[0] if match else None


def open_budget_terms(text: str) -> tuple[Decimal, tuple[str | None, str | None]] | None:
    parts = OPEN_QUESTION.split(text)
    if len(parts) != 2:
        return None
    before, after = (part.strip(" \t\n,，、.。?!！？") for part in parts)
    if before and after:
        return None
    # Full-match the budget clause so a product or historical reference stays in the regular guide.
    limit = OPEN_LIMIT.fullmatch(before or re.sub(r"^(?:for|with)\s+", "", after, flags=re.I))
    return budget_terms(limit) if limit else None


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
