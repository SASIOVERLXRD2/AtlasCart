"""Taobao page snapshots, with the original price, SKU and sales wording."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator


def sales_value(text: str) -> tuple[str, int]:
    """Rank displayed lower bounds without treating reviews as sales."""
    match = re.fullmatch(
        r"(月销|已售|销量)?\s*(\d+(?:\.\d+)?)\s*(万|千)?\s*(\+)?\s*(件|人付款|人收货)?",
        text.strip(),
    )
    if not match or not (match[1] or match[5]):
        raise ValueError("请保留淘宝销量原文，如“月销1万+”“已售2000件”或“1000+人付款”，不能使用评价数")
    prefix, suffix = match[1], match[5]
    unit = "buyers" if suffix == "人付款" else "receivers" if suffix == "人收货" else "sold"
    kind = ("monthly" if unit == "sold" else "monthly_" + unit) if prefix == "月销" else (
        "displayed" if prefix == "销量" and unit == "sold" else unit)
    count = Decimal(match[2]) * {"万": 10000, "千": 1000, None: 1}[match[3]]
    if count != count.to_integral_value():
        raise ValueError("销量必须表示完整件数或人数")
    return kind, int(count)


class TaobaoOffer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=240)
    shop_name: str = Field(min_length=1, max_length=120)
    sku: str = Field(min_length=1, max_length=240)
    similarity_note: str = Field(min_length=2, max_length=500)
    price_note: str = Field(default="所选规格的页面标价，不含运费", min_length=2, max_length=240)
    price_cny: StrictInt = Field(gt=0, le=100_000_000)
    sales_text: str = Field(min_length=1, max_length=80)
    source_url: str = Field(max_length=2048)
    captured_at: datetime

    @field_validator("title", "shop_name", "sku", "similarity_note", "price_note", "sales_text", mode="before")
    @classmethod
    def trim_text(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("sales_text")
    @classmethod
    def validate_sales(cls, value):
        sales_value(value)
        return value

    @field_validator("source_url")
    @classmethod
    def validate_source(cls, value):
        url = urlsplit(value)
        ids = parse_qs(url.query).get("id", [])
        if (url.scheme != "https" or url.hostname not in {"item.taobao.com", "detail.tmall.com"}
                or url.path != "/item.htm" or url.port not in {None, 443}
                or url.username or url.password or len(ids) != 1
                or not re.fullmatch(r"\d{1,30}", ids[0])):
            raise ValueError("请使用带商品 id 的淘宝或天猫 HTTPS 商品详情链接")
        return f"https://{url.hostname}/item.htm?id={ids[0]}"

    @field_validator("captured_at")
    @classmethod
    def validate_time(cls, value):
        if value.tzinfo is None:
            raise ValueError("采集时间必须包含时区")
        value = value.astimezone(timezone.utc)
        if value > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ValueError("采集时间不能在未来")
        return value


class TaobaoOffersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[TaobaoOffer] = Field(max_length=20)

    @field_validator("items")
    @classmethod
    def distinct_offers(cls, value):
        if len({item.source_url for item in value}) != len(value):
            raise ValueError("同一淘宝商品不能重复录入")
        return value
