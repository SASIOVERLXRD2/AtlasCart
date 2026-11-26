"""Catalog-grounded product retrieval for shopping-guide turns."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, StrictInt, model_validator

from backend.catalog import CATEGORY_TREE, category_matches
from backend.checkout import CURRENCY_ALIASES, CURRENCY_MINOR_UNITS, CURRENCY_TOKEN, parse_budget


# These describe many departments; alone they are not a product subject.
GENERIC_TERMS = {"日常", "便携", "轻量", "旅行", "户外", "通勤", "简约", "小号", "家用", "家庭", "使用", "收纳"}
# Single-character matches are useful for colloquial requests such as “买个包”,
# but only for characters that identify a product type; matching every character
# would turn filler words into recommendations.
PRODUCT_CHARS = set("包鞋衣裤箱壶杯灯帽伞锅桌椅床书笔鼠键线壳裙")
REFERENCE = re.compile(
    r"[这那]款|[这那][个些件]|这两[件款]|它(?:们)?|上[面次一]|刚才|前一款|(?:これ|それ|あれ)(?=$|[はがのでをも])|この商品|その商品|前の|先ほど|さっき|"
    r"\b(?:this|that) (?:one|item|product|model|option)\b|\b(?:these|those)(?: ones?| items?| products?)?\b|"
    r"\b(?:does|is|can|will|would|buy|afford) it\b|\b(?:of|for|about|is) it\b|\b(?:the previous|the first|the second) (?:one|item|option)\b", re.I,
)
COMPARISON = re.compile(r"便宜一点|更便宜|便宜些|低价点|轻一点|更轻|比较|对比|安い(?:もの|方)?|もっと軽|比較|\b(?:cheaper|less expensive|lighter|compare)\b", re.I)
LIGHTER = re.compile(r"轻一点|更轻|もっと軽|\blighter\b", re.I)
PRICE_QUESTION = re.compile(
    r"(?:价格|多少钱|有什么更便宜的吗|有便宜的吗|续航(?:多久|怎么样)?|防水吗|いくら(?:ですか)?|値段(?:は)?|"
    r"(?:how much|what(?:'s| is) the price|price))", re.I,
)
NEGATIVE = re.compile(
    r"(?:不要|不需要|不想[买要]|不考虑|排除|除了|(?:\b(?:no(?! (?:more|less) than)|exclude|except(?: for)?|avoid|not looking for)\b|"
    r"\b(?:i )?(?:do not|don't) (?:want|need|recommend)\b)\s+)"
    r"(?P<before>[^,，.。;；!！?？]+?)(?=[,，.。;；!！?？]|(?:改买|换成|想买|而是|而要|\s+(?:but|instead|recommend|show me|i want|i need)\b)|$)"
    r"|(?P<after>[^,，.。;；!！?？]+?)(?:は(?:いらない|不要|除外)|以外)", re.I,
)
POLITE = re.compile(
    r"^(?:(?:请问|麻烦你?|您好|你好|嗨|哈[啰喽]|早[安上]好?|午安|晚上好|谢谢(?:你|您)?|多谢)(?:呀|啊|哈|啦)?|"
    r"\b(?:hi|hello|hey|good (?:morning|afternoon|evening)|thanks(?: a lot)?|thank you(?: so much)?)\b|"
    r"こんにちは|こんばんは|おはよう(?:ございます)?|(?:どうも)?ありがとう(?:ございます|ございました)?|すみません)"
    r"(?:\s*[,，、.。!！?？:：;；]\s*|\s+|$)", re.I,
)
ONLY_SOCIAL = re.compile(
    r"(?:(?:我想知道|请问)?(?:你|您)(?:是(?:谁|什么|什么人|什么助手|什么机器人|AI)|叫(?:什么|啥)(?:名字)?|的名字是(?:什么|啥)|"
    r"能(?:做(?:什么|啥)|帮我(?:做什么|什么)|提供哪些服务)|会做(?:什么|啥)|有什么(?:功能|能力)|可以(?:做什么|怎么帮我|帮我做什么)|是谁做的)(?:呢|呀)?|"
    r"(?:你|您)(?:好(?:呀|啊|吗)?|在吗|辛苦了)|谢谢(?:你|您)?(?:啦|哈|啊)?|(?:非常)?感谢(?:你|您|你的帮助)?|"
    r"(?:please )?(?:tell me (?:who|what) you are|introduce yourself|who (?:are|made) you|what (?:are you|is your (?:name|role))|"
    r"are you (?:an? )?(?:ai|bot|robot|shopping assistant)|what can you (?:do|help(?: me)? with)|"
    r"what (?:do you do|are your capabilities|(?:services|features) do you (?:offer|have))|how can you help(?: me)?|how are you|nice to meet you|"
    r"thanks(?: a lot| for (?:your )?help)?|thank you(?: so much| for (?:your )?help)?|(?:hello|hey) there)|"
    r"(?:あなた(?:は|の)?|君は)?(?:誰|何者|(?:お)?名前(?:は|を教えて)?|何ができ(?:る|ます)|何を(?:してくれ|手伝え)ます|"
    r"どんな(?:こと|機能|サービス)(?:ができます|を提供しています)|AI(?:です)?)(?:ですか|です|の|か|教えてください)?|"
    r"どうも|お疲れ(?:様|さま)(?:です)?|助かりました|はじめまして)", re.I,
)
CREATIVE = re.compile(
    r"^(?:(?:请|麻烦|帮我|给我|给[^,，.。;；]{1,20}(?=写|编|创作)|能否|可以|你能|请你)\s*)*"
    r"(?:写|创作|编|作|讲|说|生成|润色|翻译|续写|改写)[^,，.。;；]*(?:诗|笑话|故事|段子|歌词|剧本|顺口溜)|"
    r"^(?:(?:please|can you|could you|would you)\s+)*"
    r"(?:write|compose|make(?: up)?|tell|create|translate|generate)(?: me)?\b[^,.;]*(?:\b(?:poem|haiku|joke|story|song|script)\b)|"
    r"(?:俳句|詩|ジョーク|冗談|物語|小説)(?:を|で)[^、。]*(?:書いて|作って|語って|言って|聞かせて|ください|お願いします)|"
    r"^(?:来|讲|说)(?:个|一个|段)?[^,，.。;；]*(?:笑话|段子)", re.I,
)
PUNCTUATION = " \t\n,，、.。!！?？:：;；"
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
    re.compile(r"防水|完全防水|\bwaterproof\b", re.I),
    re.compile(r"防[泼潑]水?|撥水|\b(?:water|splash)[- ]resistant\b", re.I),
)
DIVING = re.compile(r"潜水|潛水|水下(?:使用|活动|作业)?|浸水|游泳|水中(?:で)?(?:使|使用)?|ダイビング|水泳|\b(?:diving|scuba|submersible|underwater|submer(?:ge|sion)|swimming)\b", re.I)
DIVING_EVIDENCE = re.compile(
    r"(?:专为|适合|支持|可用于)潜水|可(?:在)?水下(?:使用|作业)|潜水用|水中で使用可能|ダイビング(?:対応|用)|"
    r"\b(?:rated for (?:scuba )?diving|submersible to \d|can be used underwater)\b", re.I,
)
WATERPROOF_EVIDENCE = re.compile(r"防水|完全防水|\b(?:waterproof|ipx[7-9]|ip[56][7-9])\b", re.I)
LIMITED_WATER = re.compile(r"防[泼潑]水|撥水|\b(?:water|splash)[- ]resistant\b", re.I)
NEGATED_FEATURE = re.compile(
    r"(?:仅|只|不是|并非|不可|不能|不宜|不适合|不支持|不具备|不提供|没有|非|不|无)\s*(?:用于|在|做)?\s*$|"
    r"\b(?:no|not|never|without|only)(?:\s+[\w-]+){0,3}\s*$", re.I,
)
ABSENT_SUFFIX = re.compile(r"^\s*(?:不可|非対応|なし|ではない|ではありません|に対応していません|not supported|not available)", re.I)
HARD_WORD = re.compile(
    r"必须(?:要|有|是|能|支持)?|一定要|要求(?:是|有)?|只要|仅限|必須|でなければ|"
    r"\b(?:must (?:be|have|support|last|withstand|fit)|at least|only if|no less than)\b", re.I,
)
MEASURE = re.compile(
    r"(?P<amount>\d+(?:\.\d+)?)\s*-?\s*(?P<unit>hours?\b|hrs?\b|小时|時間|lit(?:re|er)s?\b|リットル|升|L\b|"
    r"mAh\b|瓦(?:特)?|ワット|W\b|毫升|ml\b|厘米|cm\b|英寸|inches\b)", re.I,
)
RATING = re.compile(r"\bIP(?:X|\d)[0-9][A-Z]?\b", re.I)
MATERIALS = re.compile(r"纯棉|全棉|棉质|コットン|cotton|不锈钢|ステンレス|stainless steel|真皮|本革|genuine leather", re.I)
MATERIAL_GROUPS = (re.compile(r"纯棉|全棉|100%\s*(?:cotton|コットン)|綿100%", re.I),
                   re.compile(r"棉|コットン|\bcotton\b", re.I),
                   re.compile(r"不锈钢|ステンレス|\bstainless steel\b", re.I),
                   re.compile(r"真皮|本革|\bgenuine leather\b", re.I))
FULL_WATER = re.compile(r"完全防水|全防水|100%\s*(?:防水|waterproof)|完全(?:に)?防水", re.I)
DURABLE = re.compile(r"耐热|耐熱|\bheat[- ]resistant\b", re.I)
WIRELESS = re.compile(r"无线|ワイヤレス|\bwireless\b", re.I)
WEIGHT = re.compile(r"轻量|轻便|軽量|\blightweight\b", re.I)
EXACT_FEATURES = (*FEATURES, DURABLE, WIRELESS, WEIGHT)
TYPE_ALIASES = {
    "旅行背包": r"旅行背包|トラベルバックパック|\btravel backpacks?\b",
    "背包": r"背包|雙肩包|双肩包|リュック|バックパック|\bbackpacks?\b",
    "杯": r"玻璃杯|水杯|咖啡杯|马克杯|保温杯|マグ(?:カップ)?|グラス|\b(?:glass(?:es)?|cups?|mugs?|tumblers?)\b",
    "玻璃杯": r"玻璃杯|ガラス(?:の)?(?:コップ|カップ)|\bglass (?:cups?|mugs?|tumblers?)\b",
    "望远镜": r"望远镜|望遠鏡|\btelescopes?\b",
    "耳机": HEADPHONES.pattern,
    "相机": r"相机|相機|カメラ|\bcameras?\b",
    "手表": r"手表|腕表|腕時計|\b(?:watches|watch)\b",
    "手机": r"手机(?!数码)|スマートフォン|\b(?:mobile phones?|smartphones?|phones?)\b",
    "手机支架": r"手机支架|スマートフォンスタンド|\b(?:phone|smartphone) (?:stand|mount|holder)s?\b",
    "雨伞": r"雨伞|雨傘|\bumbrellas?\b",
    "手套": r"手套|手袋|\bgloves?\b",
    "潜水装备": r"潜水装备|潜水用品|ダイビング用品|\b(?:diving|scuba) (?:gear|equipment)\b",
}
TYPE_ALIASES = {key: re.compile(pattern, re.I) for key, pattern in TYPE_ALIASES.items()}
SEMANTIC = {
    "植物浇水": re.compile(r"阳台.*植物|盆栽|浇花|観葉植物|水やり|\b(?:houseplants?|water (?:my |the )?plants?)\b", re.I),
    "便携出行": re.compile(r"经常出门|出差.*礼物|旅行.*礼物|旅(?:行|先).*(?:ギフト|プレゼント)|\b(?:frequent travell?er|travels? (?:often|a lot)|gift .*travel)\b", re.I),
    "桌面整理": re.compile(r"桌面.*(?:乱|整理)|デスク.*片付け|\b(?:tidy|organi[sz]e|declutter).*(?:my |a |the )?desk\b", re.I),
}
SCENARIO_CATALOG = {
    "植物浇水": re.compile(r"浇水壶|じょうろ|watering can", re.I),
    "便携出行": re.compile(r"背包|旅行箱|收纳袋|颈枕|分装瓶|转换插头|旅行毛巾|travel (?:adapter|towel|neck pillow)", re.I),
    "桌面整理": re.compile(r"整理架|桌面.*收纳|デスク.*収納|desktop (?:storage|file)", re.I),
}
OPEN_GIFT = re.compile(r"礼物|ギフト|プレゼント|\bgifts?\b", re.I)
UNAVAILABLE_TYPE = re.compile(
    r"枪支|枪械|手枪|步枪|弹药|毒品|处方药|槍械|銃器|弾薬|処方薬|\b(?:firearms?|ammunition|prescription (?:medicine|drugs?))\b", re.I,
)
CATEGORIES = sorted({name for parent, children in CATEGORY_TREE.items() for name in (parent, *children)}
                    - GENERIC_TERMS, key=lambda name: (-len(name), name))
WEAK_ENGLISH_TERMS = {"the", "and", "for", "set", "travel", "everyday", "portable", "lightweight", "commuter", "commuting"}
SUBJECT_FILLER = re.compile(r"\b(?:can|buy|use|new|its|out|how|much|this|that|these|those)\b", re.I)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: Literal["shopping", "non_business"]
    status: Literal["matched", "no_match", "need_clarification"]
    product_ids: list[StrictInt]

    @model_validator(mode="after")
    def validate_match(self) -> Selection:
        if bool(self.product_ids) != (self.status == "matched") or self.status == "matched" and self.intent != "shopping":
            raise ValueError("Only a shopping match contains product IDs")
        return self


def strip_politeness(text: str) -> str:
    while (rest := POLITE.sub("", text, count=1).strip(PUNCTUATION)) != text:
        text = rest
    return text


def is_non_business(query: str) -> bool:
    return not query or bool(ONLY_SOCIAL.fullmatch(query) or CREATIVE.search(query))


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
    return NEGATIVE.sub("", text).strip(PUNCTUATION)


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


def property_checks(text: str) -> dict[str, str]:
    checks = {f"feature:{idx}": "" for idx, feature in enumerate(EXACT_FEATURES) if feature.search(text)}
    for idx, group in enumerate(MATERIAL_GROUPS):
        if group.search(text):
            checks[f"material:{idx}"] = ""
    if DIVING.search(text):
        checks["diving"] = ""
    if FULL_WATER.search(text):
        checks["full_water"] = ""
    if rating := RATING.search(text):
        checks["rating"] = rating.group().upper()
    for match in MEASURE.finditer(text):
        unit = measure_unit(match["unit"])
        minimum = re.search(r"至少|最少|不低于|以上|at least|minimum|no less than", text, re.I)
        checks[f"{'min' if minimum else 'exact'}:{unit}"] = match["amount"]
    return checks


def measure_unit(unit: str) -> str:
    unit = unit.casefold()
    return next(group.split()[0] for group in (
        "h hour hours hr hrs 小时 時間", "l l liter liters litre litres リットル 升", "mah mah",
        "w w 瓦 瓦特 ワット", "ml ml 毫升", "cm cm 厘米", "in 英寸 inches",
    ) if unit in group.split()[1:])


def evidence(pattern, fields, *, negated=False):
    for field in fields:
        for clause in re.split(r"[,，。.;；]", field):
            if any(bool(NEGATED_FEATURE.search(clause[:match.start()]) or ABSENT_SUFFIX.search(clause[match.end():])) == negated
                   for match in pattern.finditer(clause)):
                return True
    return False


def meets_checks(product: dict, checks: dict[str, str], *, for_exclusion: bool = False) -> bool:
    titles = [product["title_zh"], *product["translations"].values()]
    descriptions = [product["description_zh"], *product["description_translations"].values()]
    fields = titles + descriptions + (product["tags"] if for_exclusion else [])
    for key, value in checks.items():
        kind, _, arg = key.partition(":")
        if kind == "diving":
            if not evidence(DIVING_EVIDENCE, fields) or not for_exclusion and any(
                DIVING.search(clause) and (LIMITED_WATER.search(clause) or
                                          re.search(r"不可|不能|不适合|不支持|非対応|\b(?:not|never|only)\b", clause, re.I))
                for field in descriptions for clause in re.split(r"[,，。.;；]", field)
            ):
                return False
        elif kind == "full_water":
            if not evidence(FULL_WATER, fields) and (for_exclusion or not evidence(WATERPROOF_EVIDENCE, descriptions)
                                                   or evidence(LIMITED_WATER, descriptions)):
                return False
        elif key == "feature:3":
            if for_exclusion:
                # A public claim is sufficient to exclude a product, not to verify the claim.
                if not evidence(WATERPROOF_EVIDENCE, fields):
                    return False
            elif (evidence(WATERPROOF_EVIDENCE, descriptions, negated=True)
                  or not evidence(WATERPROOF_EVIDENCE, descriptions if evidence(LIMITED_WATER, descriptions) else fields)):
                return False
        elif kind in {"min", "exact"}:
            values = [Decimal(match["amount"]) for field in fields
                      for match in MEASURE.finditer(field) if measure_unit(match["unit"]) == arg]
            limit = Decimal(value)
            if not any(amount >= limit if kind == "min" else amount == limit for amount in values):
                return False
        else:
            pattern = (EXACT_FEATURES[int(arg)] if kind == "feature" else MATERIAL_GROUPS[int(arg)]
                       if kind == "material" else re.compile(rf"\b{re.escape(value)}\b", re.I))
            if not evidence(pattern, fields) or not for_exclusion and evidence(pattern, descriptions, negated=True):
                return False
    return True


def unsupported_requirement(text: str) -> bool:
    return any(not property_checks(part) for part in HARD_WORD.split(text)[1:])


def with_features(text: str, products: list[dict]) -> list[dict]:
    checks = property_checks(text)
    return [product for product in products if meets_checks(product, checks)]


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


def topic_candidates(text: str, catalog: list[dict]) -> tuple[list[dict], str, bool]:
    """Resolve catalog terms and a small set of supported semantic shopping situations."""
    candidates, subject = subject_filter(text, catalog)
    if subject in {"耳机", "耳机配件"} or not candidates:
        return candidates, subject, False
    subject_text = text
    for pattern in (*EXACT_FEATURES, MEASURE, RATING, MATERIALS):
        subject_text = pattern.sub(" ", subject_text)
    lexical = SUBJECT_FILLER.sub(" ", subject_text)
    ranked = sorted((match_score(lexical, p), -p["rating"], p["id"], p) for p in candidates)
    strongest = ranked[-1][0][0]
    # Exact models and compound product names take precedence over broad family aliases.
    folded = text.casefold()
    exact = [(len(title), title.casefold(), p) for p in candidates
             for title in (p["title_zh"], *p["translations"].values()) if title and title.casefold() in folded]
    if exact:
        length, title, _ = max(exact, key=lambda item: item[0])
        return [p for size, name, p in exact if size == length and name == title], title, False
    aliases = [(key, pattern.search(subject_text) or (re.fullmatch(re.escape(key), subject_text))) for key, pattern in TYPE_ALIASES.items()]
    if aliases := [(key, match) for key, match in aliases if match]:
        key, _ = max(aliases, key=lambda pair: len(pair[1].group()))
        pattern = TYPE_ALIASES[key]
        relevant = [p for p in candidates if any(pattern.search(field) for field in (
            p["title_zh"], *p["translations"].values(), p["category"],
        ))]
        if key in {"手机", "相机", "手表"}:
            relevant = [p for p in relevant if not re.search(
                r"支架|保护|表带|ホルダー|スタンド|ケース|\b(?:mount|holder|stand|case|strap)\b",
                " ".join((p["title_zh"], *p["translations"].values())), re.I)]
        if key == "潜水装备":
            # The type contains the same word as the diving requirement.
            relevant = [p for p in candidates if meets_checks(p, {"diving": ""})]
        if strongest >= 16 and not relevant and key not in {"手机", "相机", "手表", "潜水装备"}:
            return [p for (score, _), _, _, p in ranked if score == strongest], ranked[-1][0][1], False
        return sorted(relevant, key=lambda p: (-p["rating"], p["id"])), key, False
    if subject:
        return [p for p in candidates if category_matches(p["category"], subject)], subject, False
    for name, situation in SEMANTIC.items():
        if situation.search(text) or text == name:
            return [p for p in catalog if SCENARIO_CATALOG[name].search(product_text(p))], name, True
    if strongest >= 2:
        # Keep only the strongest lexical match; individual Chinese characters
        # are useful for “买个包”, not when buried in unrelated prose.
        (score, term), _, _, _ = ranked[-1]
        if score > 2 or re.search(rf"(?:买|找|想要|推荐)(?:一?[个件条双])?{term}(?:$|[，。,\s])", text):
            return [p for (score, _), _, _, p in ranked if score == strongest], term, False
    if OPEN_GIFT.search(text):
        return catalog, "", True
    if property_checks(text):
        return catalog, "", False
    return [], "", False


def exclusion_terms(text: str, catalog: list[dict]) -> list[str | int]:
    terms = []
    for match in NEGATIVE.finditer(text):
        for part in re.split(r"\s+(?:and|or)\s+|[和与或、]", match["before"] or match["after"], flags=re.I):
            part = re.sub(r"(?:了|は)$", "", part.strip())
            if part in TYPE_ALIASES or part in CATEGORIES:
                terms.append(part)
            elif part:
                _, topic, _ = topic_candidates(part, catalog)
                if property_checks(part):
                    terms.append(part)
                elif topic:
                    terms.append(topic)
    return terms


def turn_exclusions(text: str, catalog: list[dict], previous: list[dict]) -> list[str | int] | None:
    terms = exclusion_terms(text, catalog)
    if not any(REFERENCE.search(match["before"] or match["after"]) for match in NEGATIVE.finditer(text)):
        return terms
    metadata = previous[1]["metadata"] if previous else {}
    ids = metadata.get("products", [])
    mode = metadata.get("guide_display", {}).get("mode")
    return [*terms, ids[0]] if mode in {"recommendation", "open_budget"} and len(ids) == 1 else None


def exclude_products(products: list[dict], terms: list[str | int]) -> list[dict]:
    for term in terms:
        if isinstance(term, int):
            products = [p for p in products if p["id"] != term]
            continue
        matches, _, _ = topic_candidates(term, products)
        if checks := property_checks(term):
            matches = [p for p in matches if meets_checks(p, checks, for_exclusion=True)]
        excluded = {p["id"] for p in matches}
        products = [p for p in products if p["id"] not in excluded]
    return products


def followup_kind(query: str, limit: re.Match | None) -> str | None:
    if COMPARISON.search(query) and not REFERENCE.search(query):
        return "comparison"
    if REFERENCE.search(query) or PRICE_QUESTION.fullmatch(query):
        return "reference"
    if limit and (limit["leader"] or limit["trailer"]) and not query[:limit.start()].strip(PUNCTUATION):
        rest = query[limit.end():].strip(PUNCTUATION)
        if not rest or re.match(r"优先|最好|prefer\b|できれば", rest, re.I):
            return "budget"
    return None


def request_limit(query: str) -> re.Match | None:
    if limit := budget_match(query):
        return limit
    if REFERENCE.search(query) and re.search(r"买|買|\b(?:buy|afford|within|for|under)\b", query, re.I):
        return next((m for m in LIMIT.finditer(query) if m["prefix"] or m["suffix"]), None)
    return None


@dataclass
class Retrieval:
    products: list[dict]
    topic: str
    checks: dict[str, str]
    exclusions: list[str | int]
    budget: tuple[str, int] | None
    source: str
    model: bool = False
    issue: str | None = None


def retrieve(query: str, catalog: list[dict], previous: list[dict], currency: str, budget_minor: int | None,
             followup: str | None, exclusions: list[str | int] | None, *, open_budget: bool = False, subjects=()) -> Retrieval:
    checks = property_checks(query)
    budget = (currency, budget_minor) if budget_minor is not None else None
    if exclusions is None:
        return Retrieval([], "", checks, [], budget, "clarification", issue="reference")
    candidates, topic, semantic = (catalog, "", True) if open_budget else topic_candidates(query, catalog)
    if len(subjects) > 1 and not UNAVAILABLE_TYPE.search(query):
        candidates = [p for subject in subjects for p in topic_candidates(subject, catalog)[0][:1]]
        topic, semantic = " / ".join(subjects), False
    if topic and any(topic in (p["title_zh"].casefold(), *(title.casefold() for title in p["translations"].values()))
                     for p in candidates):
        # A price inquiry naming an exact SKU does not ask to verify words in its trade name.
        rest = query.casefold().replace(topic, "", 1).strip(PUNCTUATION)
        if topic in query.casefold() and (not rest or PRICE_QUESTION.fullmatch(rest)):
            checks = {}
    source = "open_budget" if open_budget else "current_message"
    comparison_limit = None
    if followup and not topic and not open_budget and previous:
        question, answer = previous
        metadata = answer["metadata"]
        prior_query = "" if "guide_topic" in metadata else positive_query(normalize_budget_typo(normalize("NFKC", question["content"])))
        prior_open = (metadata.get("guide_display", {}).get("mode") == "open_budget"
                      or open_budget_terms(prior_query))
        prior_topic = (metadata["guide_topic"] if "guide_topic" in metadata else
                       "" if prior_open else topic_candidates(prior_query, catalog)[1])
        prior_ids = metadata.get("guide_references", metadata.get("products", []))
        has_references = prior_ids and (prior_topic or prior_open or "guide_topic" in metadata)
        if metadata.get("retrieval_source") == "catalog_list":
            has_references = False
        can_use_ids = has_references and (followup == "reference" or (followup == "budget" and prior_open))
        if prior_topic or can_use_ids:
            topic, semantic, source = prior_topic, False, "conversation_context"
            themed = topic.split(" / ")
            candidates = ([p for pid in prior_ids for p in catalog if p["id"] == pid] if can_use_ids and
                          (followup == "reference" or not prior_topic) else
                          [p for part in themed for p in topic_candidates(part, catalog)[0]])
            checks = {**metadata.get("guide_checks", property_checks(prior_query)), **checks}
            exclusions = metadata.get("guide_exclusions", exclusion_terms(prior_query, catalog)) + exclusions
            budget = budget or historical_budget(metadata, prior_query)
            if followup == "comparison" and re.search(r"便宜|低价|安い|\b(?:cheaper|less expensive)\b", query, re.I):
                prices = {p["id"]: p["price"] for p in candidates if p["stock"] > 0}
                comparison_limit = next((prices[pid] for pid in prior_ids if pid in prices), None)
    if budget and budget[0] != currency:
        return Retrieval([], topic, checks, exclusions, budget, source, issue="currency")
    if unsupported_requirement(query) or LIGHTER.search(query):
        return Retrieval([], topic, checks, exclusions, budget, "clarification", issue="attribute")
    if followup and not topic and source != "conversation_context" and not open_budget:
        return Retrieval([], "", checks, exclusions, budget, "clarification")
    eligible = exclude_products(candidates, exclusions)
    # If an exclusion removes the travel model, a regular backpack is still an alternative.
    if (candidates and not eligible and topic == "旅行背包" and source == "current_message"
            and any(isinstance(term, int) or property_checks(term) for term in exclusions)):
        eligible = exclude_products(topic_candidates("背包", catalog)[0], exclusions)
        topic = "背包"
    products = [p for p in eligible if p["stock"] > 0 and p["currency"] == currency and meets_checks(p, checks)
                and (budget is None or p["price"] <= budget[1])
                and (comparison_limit is None or p["price"] < comparison_limit)]
    if re.search(r"便宜|低价|安い|\b(?:cheaper|cheapest|less expensive)\b", query, re.I):
        products.sort(key=lambda p: (p["price"], p["id"]))
    if not (topic or checks or semantic or source == "conversation_context"):
        source = "clarification"
    return Retrieval(products, topic, checks, exclusions, budget, source, semantic)


def historical_budget(metadata: dict, query: str) -> tuple[str, int] | None:
    if budget := metadata.get("guide_limit"):
        return budget["currency"], budget["minor"]
    if "guide_limit" in metadata:
        return None
    limit = request_limit(query)
    terms = open_budget_terms(query) or (budget_terms(limit) if limit else None)
    if not terms:
        return None
    market = metadata.get("guide_display", {}).get("region")
    old_currency = {"CN": "CNY", "US": "USD", "JP": "JPY"}.get(market) or next((
        CURRENCY_ALIASES[marker.casefold()] for marker in terms[1]
        if marker and marker.casefold() in CURRENCY_ALIASES
    ), None)
    if old_currency:
        minor, issue = budget_in_market(terms, limit, old_currency)
        if not issue:
            return old_currency, minor
    return None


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
