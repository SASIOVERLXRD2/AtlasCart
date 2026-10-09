"""Small, transaction-friendly product catalog service.

The API module owns authentication and HTTP concerns; this module owns the
product validation and optimistic-concurrency rules used by every merchant
operation.  Keeping those rules in one place prevents the manual and AI draft
paths from drifting apart.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

ProductStatus = Literal["ACTIVE", "DRAFT", "DELETED"]
ProductCategory = Literal["旅行装备", "数码配件", "户外生活"]


def _text(value: str) -> str:
    return " ".join(value.strip().split())


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=2, max_length=120)
    description: str = Field(min_length=10, max_length=2000)
    category: ProductCategory = "旅行装备"
    price_cny: StrictInt = Field(gt=0, le=100_000_000)
    stock: StrictInt = Field(ge=0, le=100_000)
    tags: list[str] = Field(default_factory=list, max_length=8)
    translations: dict[str, str] = Field(default_factory=dict)
    status: ProductStatus = "DRAFT"

    @field_validator("title", "description", mode="before")
    @classmethod
    def trim_text(cls, value: str) -> str:
        return _text(value)

    @field_validator("category", mode="before")
    @classmethod
    def trim_category(cls, value: str) -> str:
        return _text(value)

    @field_validator("tags", mode="before")
    @classmethod
    def clean_tags(cls, value: list[str]) -> list[str]:
        if not isinstance(value, list):
            raise ValueError("tags 必须是数组")
        result = [_text(tag) for tag in value if isinstance(tag, str) and _text(tag)]
        if len(result) != len(set(result)):
            raise ValueError("tags 不能重复")
        if any(len(tag) > 20 for tag in result):
            raise ValueError("单个标签不能超过 20 个字符")
        return result

    @field_validator("translations", mode="before")
    @classmethod
    def clean_translations(cls, value: dict[str, str]) -> dict[str, str]:
        if not isinstance(value, dict):
            raise ValueError("translations 必须是对象")
        allowed = {"en", "ja"}
        result: dict[str, str] = {}
        for key, text in value.items():
            if key not in allowed:
                raise ValueError("仅支持 en、ja 翻译")
            if not isinstance(text, str):
                raise ValueError("翻译内容必须是文本")
            text = _text(text)
            if text:
                if len(text) > 120:
                    raise ValueError("翻译标题不能超过 120 个字符")
                result[key] = text
        return result


class ProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: StrictInt = Field(gt=0)
    title: Optional[str] = Field(default=None, min_length=2, max_length=120)
    description: Optional[str] = Field(default=None, min_length=10, max_length=2000)
    category: Optional[ProductCategory] = None
    price_cny: Optional[StrictInt] = Field(default=None, gt=0, le=100_000_000)
    stock: Optional[StrictInt] = Field(default=None, ge=0, le=100_000)
    tags: Optional[list[str]] = Field(default=None, max_length=8)
    translations: Optional[dict[str, str]] = None

    @field_validator("title", "description", mode="before")
    @classmethod
    def trim_update_text(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _text(value)

    @field_validator("category", mode="before")
    @classmethod
    def trim_update_category(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _text(value)

    @field_validator("tags", mode="before")
    @classmethod
    def clean_update_tags(cls, value: Optional[list[str]]) -> Optional[list[str]]:
        if value is None:
            return None
        if not isinstance(value, list):
            raise ValueError("tags 必须是数组")
        result = [_text(tag) for tag in value if isinstance(tag, str) and _text(tag)]
        if len(result) != len(set(result)):
            raise ValueError("tags 不能重复")
        if any(len(tag) > 20 for tag in result):
            raise ValueError("单个标签不能超过 20 个字符")
        return result

    @field_validator("translations", mode="before")
    @classmethod
    def clean_update_translations(cls, value: Optional[dict[str, str]]) -> Optional[dict[str, str]]:
        if value is None:
            return None
        return ProductCreate.clean_translations(value)

    @model_validator(mode="after")
    def require_change(self) -> "ProductUpdate":
        for name in self.model_fields_set - {"expected_version"}:
            if getattr(self, name) is None:
                raise ValueError(f"{name} 不能为 null；不修改该字段时请省略它")
        if not any(getattr(self, name) is not None for name in ("title", "description", "category", "price_cny", "stock", "tags", "translations")):
            raise ValueError("至少提供一个要修改的字段")
        return self


def migrate(conn: sqlite3.Connection) -> None:
    """Add catalog columns without rewriting existing rows."""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(products)")}
    if "status" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN status TEXT NOT NULL DEFAULT 'ACTIVE'")
    if "version" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
    if "deleted_at" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN deleted_at TEXT")


def _row(conn: sqlite3.Connection, product_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
    if not row:
        raise KeyError("商品不存在")
    return row


def create(conn: sqlite3.Connection, payload: ProductCreate, timestamp: str) -> sqlite3.Row:
    cursor = conn.execute(
        """INSERT INTO products(title,category,description,price_cny,stock,rating,tags,translations,status,version,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (payload.title, payload.category, payload.description, payload.price_cny, payload.stock, 4.5,
         json.dumps(payload.tags, ensure_ascii=False), json.dumps(payload.translations, ensure_ascii=False),
         payload.status, 1, timestamp, timestamp),
    )
    return _row(conn, cursor.lastrowid)


def update(conn: sqlite3.Connection, product_id: int, payload: ProductUpdate, timestamp: str) -> sqlite3.Row:
    current = _row(conn, product_id)
    if current["status"] == "DELETED":
        raise ValueError("已删除商品不能编辑，请先恢复")
    fields: dict[str, Any] = {}
    for name in ("title", "description", "category", "price_cny", "stock"):
        value = getattr(payload, name)
        if value is not None:
            fields[name] = value
    if payload.tags is not None:
        fields["tags"] = json.dumps(payload.tags, ensure_ascii=False)
    if payload.translations is not None:
        fields["translations"] = json.dumps(payload.translations, ensure_ascii=False)
    assignments = ", ".join(f"{name}=?" for name in fields)
    args = [*fields.values(), timestamp, product_id, payload.expected_version]
    changed = conn.execute(
        f"UPDATE products SET {assignments}, version=version+1, updated_at=? WHERE id=? AND version=? AND status!='DELETED'",
        args,
    ).rowcount
    if changed != 1:
        fresh = conn.execute("SELECT version FROM products WHERE id=?", (product_id,)).fetchone()
        if not fresh:
            raise KeyError("商品不存在")
        raise RuntimeError(f"商品版本已更新，请刷新后再试（当前版本 {fresh['version']}）")
    return _row(conn, product_id)


def set_status(conn: sqlite3.Connection, product_id: int, expected_version: int, status: ProductStatus, timestamp: str) -> sqlite3.Row:
    current = _row(conn, product_id)
    if current["status"] == "DELETED" and status not in {"DRAFT", "DELETED"}:
        raise ValueError("已删除商品只能恢复为草稿")
    changed = conn.execute(
        "UPDATE products SET status=?, deleted_at=?, version=version+1, updated_at=? WHERE id=? AND version=?",
        (status, timestamp if status == "DELETED" else None, timestamp, product_id, expected_version),
    ).rowcount
    if changed != 1:
        raise RuntimeError("商品版本已更新，请刷新后再试")
    return _row(conn, product_id)
