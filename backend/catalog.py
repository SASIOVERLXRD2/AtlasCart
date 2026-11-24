"""Small, transaction-friendly product catalog service.

The API module owns authentication and HTTP concerns; this module owns the
product validation and optimistic-concurrency rules used by every merchant
operation.  Keeping those rules in one place prevents the manual and AI draft
paths from drifting apart.
"""

from __future__ import annotations

import json
import base64
import re
from urllib.parse import urlsplit
import sqlite3
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

ProductStatus = Literal["ACTIVE", "DRAFT", "DELETED"]
# Keep the taxonomy in code so the API and merchant UI share one source of truth.
# The names intentionally follow the broad departments used by mainstream shops;
# leaf categories remain flat strings in the product record for simple filtering.
CATEGORY_TREE: dict[str, tuple[str, ...]] = {
    "女装": ("连衣裙", "T恤", "衬衫", "外套", "裤装", "半身裙", "内衣", "运动服"),
    "男装": ("T恤", "衬衫", "夹克", "西装", "裤装", "内衣", "运动服"),
    "鞋靴": ("运动鞋", "休闲鞋", "皮鞋", "靴子", "凉鞋", "拖鞋"),
    "箱包": ("双肩包", "旅行箱", "手提包", "斜挎包", "钱包", "收纳包"),
    "美妆个护": ("护肤", "彩妆", "香水", "洗护", "美容仪器", "个人护理"),
    "手机数码": ("手机", "平板电脑", "笔记本电脑", "耳机", "相机", "智能穿戴", "数码配件"),
    "家用电器": ("厨房电器", "生活电器", "清洁电器", "空调冰箱", "影音电器"),
    "家居家装": ("家具", "家纺", "灯具", "收纳", "厨具", "装饰"),
    "食品生鲜": ("休闲食品", "粮油调味", "饮料冲调", "生鲜食品", "保健食品"),
    "母婴用品": ("奶粉辅食", "纸尿裤", "童装童鞋", "玩具", "孕产用品", "喂养用品"),
    "运动户外": ("运动服饰", "运动鞋", "健身器材", "户外装备", "骑行", "球类"),
    "旅行装备": ("旅行箱", "旅行背包", "旅行配件", "户外露营", "旅行收纳"),
    "数码配件": ("充电器", "数据线", "保护壳", "移动电源", "转换插头", "电脑配件"),
    "户外生活": ("露营用品", "便携餐具", "户外照明", "野餐用品", "运动水具"),
    "图书文娱": ("图书", "文具", "乐器", "桌游", "影音"),
    "汽车用品": ("汽车配件", "车载电器", "汽车装饰", "骑行配件"),
    "电脑办公": ("台式电脑", "显示器", "打印机", "办公设备", "办公文具", "电脑外设"),
    "珠宝配饰": ("项链", "戒指", "手链", "耳饰", "眼镜", "腕表"),
    "宠物用品": ("宠物食品", "宠物清洁", "宠物玩具", "宠物窝垫"),
    "健康护理": ("营养补充", "家庭护理", "健康监测", "康复辅助"),
    "日用百货": ("纸品", "清洁用品", "洗衣用品", "日用工具"),
    "玩具潮玩": ("积木拼装", "模型", "毛绒玩具", "益智玩具", "潮玩手办"),
    "五金工具": ("手动工具", "电动工具", "园艺工具", "五金配件"),
    "鲜花园艺": ("鲜花", "绿植", "园艺用品", "种子盆栽"),
}
ALLOWED_CATEGORIES = frozenset(CATEGORY_TREE) | frozenset(f"{parent} / {child}" for parent, children in CATEGORY_TREE.items() for child in children)


def validate_category(value: str) -> str:
    if not isinstance(value, str) or value.strip() not in ALLOWED_CATEGORIES:
        raise ValueError("商品类目不在平台类目树中")
    return value.strip()


def category_matches(stored: str, selected: str) -> bool:
    return not selected or stored == selected or (selected in CATEGORY_TREE and stored.startswith(selected + " / "))


def image_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None



def _text(value: str) -> str:
    return " ".join(value.strip().split())


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=2, max_length=120)
    description: str = Field(min_length=10, max_length=2000)
    category: str = "旅行装备"
    price_cny: StrictInt = Field(gt=0, le=100_000_000)
    stock: StrictInt = Field(ge=0, le=100_000)
    tags: list[str] = Field(default_factory=list, max_length=8)
    translations: dict[str, str] = Field(default_factory=dict)
    description_translations: dict[str, str] = Field(default_factory=dict)
    images: list[str] = Field(default_factory=list, max_length=8)
    status: ProductStatus = "DRAFT"

    @field_validator("title", "description", mode="before")
    @classmethod
    def trim_text(cls, value: str) -> str:
        return _text(value) if isinstance(value, str) else value

    @field_validator("category", mode="before")
    @classmethod
    def trim_category(cls, value: str) -> str:
        return validate_category(value)

    @field_validator("images", mode="before")
    @classmethod
    def clean_images(cls, value: list[str]) -> list[str]:
        if not isinstance(value, list):
            raise ValueError("images 必须是数组")
        result = []
        for image in value:
            if not isinstance(image, str):
                raise ValueError("图片地址必须是文本")
            image = image.strip()
            if re.fullmatch(r"/api/v1/media/[a-f0-9]{64}\.(png|jpeg|gif|webp)", image):
                pass
            elif image.startswith("data:image/"):
                try:
                    header, encoded = image.split(",", 1)
                    raw = base64.b64decode(encoded, validate=True)
                    kind = image_type(raw)
                    if not kind or header != f"data:image/{kind};base64" or len(raw) > 2_000_000:
                        raise ValueError("图片格式或大小不合法")
                except (ValueError, TypeError) as error:
                    raise ValueError("仅接受合法 PNG/JPEG/GIF/WebP 图片，data URL 最大 2MB") from error
            else:
                url = urlsplit(image)
                if url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password or len(image) > 2048:
                    raise ValueError("图片必须使用合法 http(s) 地址或平台上传地址")
            result.append(image)
        if len(result) != len(set(result)):
            raise ValueError("图片不能重复")
        return result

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

    @field_validator("description_translations", mode="before")
    @classmethod
    def clean_description_translations(cls, value: dict[str, str]) -> dict[str, str]:
        if not isinstance(value, dict):
            raise ValueError("description_translations 必须是对象")
        result = {}
        for lang, text in value.items():
            if lang not in {"en", "ja"} or not isinstance(text, str):
                raise ValueError("描述翻译仅支持 en、ja 文本")
            text = _text(text)
            if text and not 10 <= len(text) <= 2000:
                raise ValueError("翻译描述长度必须为 10–2000 个字符")
            if text:
                result[lang] = text
        return result


class ProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: StrictInt = Field(gt=0)
    title: Optional[str] = Field(default=None, min_length=2, max_length=120)
    description: Optional[str] = Field(default=None, min_length=10, max_length=2000)
    category: Optional[str] = None
    price_cny: Optional[StrictInt] = Field(default=None, gt=0, le=100_000_000)
    stock: Optional[StrictInt] = Field(default=None, ge=0, le=100_000)
    tags: Optional[list[str]] = Field(default=None, max_length=8)
    translations: Optional[dict[str, str]] = None
    description_translations: Optional[dict[str, str]] = None
    images: Optional[list[str]] = Field(default=None, max_length=8)

    @field_validator("title", "description", mode="before")
    @classmethod
    def trim_update_text(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _text(value)

    @field_validator("category", mode="before")
    @classmethod
    def trim_update_category(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_category(value)

    @field_validator("images", mode="before")
    @classmethod
    def clean_update_images(cls, value: Optional[list[str]]) -> Optional[list[str]]:
        return None if value is None else ProductCreate.clean_images(value)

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

    @field_validator("description_translations", mode="before")
    @classmethod
    def clean_update_description_translations(cls, value):
        return None if value is None else ProductCreate.clean_description_translations(value)

    @model_validator(mode="after")
    def require_change(self) -> "ProductUpdate":
        for name in self.model_fields_set - {"expected_version"}:
            if getattr(self, name) is None:
                raise ValueError(f"{name} 不能为 null；不修改该字段时请省略它")
        if not any(getattr(self, name) is not None for name in ("title", "description", "category", "price_cny", "stock", "tags", "translations", "description_translations", "images")):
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
    if "images" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN images TEXT NOT NULL DEFAULT '[]'")
    if "description_translations" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN description_translations TEXT NOT NULL DEFAULT '{}'")


def _row(conn: sqlite3.Connection, product_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
    if not row:
        raise KeyError("商品不存在")
    return row


def require_gallery(images: list[str]) -> None:
    if len(images) < 3:
        raise ValueError("上架商品至少需要三张不同的商品图片，请提供正面、侧面和细节图")


def create(conn: sqlite3.Connection, payload: ProductCreate, timestamp: str, *, validate_gallery: bool = True) -> sqlite3.Row:
    if payload.status == "ACTIVE" and validate_gallery:
        require_gallery(payload.images)
    cursor = conn.execute(
        """INSERT INTO products(title,category,description,price_cny,stock,rating,tags,translations,description_translations,images,status,version,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (payload.title, payload.category, payload.description, payload.price_cny, payload.stock, 4.5,
         json.dumps(payload.tags, ensure_ascii=False), json.dumps(payload.translations, ensure_ascii=False),
         json.dumps(payload.description_translations, ensure_ascii=False),
         json.dumps(payload.images, ensure_ascii=False), payload.status, 1, timestamp, timestamp),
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
    if payload.description_translations is not None:
        fields["description_translations"] = json.dumps(payload.description_translations, ensure_ascii=False)
    if payload.images is not None:
        if current["status"] == "ACTIVE":
            require_gallery(payload.images)
        fields["images"] = json.dumps(payload.images, ensure_ascii=False)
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
    if status == "ACTIVE":
        require_gallery(json.loads(current["images"]))
    changed = conn.execute(
        "UPDATE products SET status=?, deleted_at=?, version=version+1, updated_at=? WHERE id=? AND version=?",
        (status, timestamp if status == "DELETED" else None, timestamp, product_id, expected_version),
    ).rowcount
    if changed != 1:
        raise RuntimeError("商品版本已更新，请刷新后再试")
    return _row(conn, product_id)
