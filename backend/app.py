from __future__ import annotations

import asyncio
import json
import base64
import hashlib
import hmac
import os
import secrets
import re
import sqlite3
import uuid
from unicodedata import normalize

from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from captcha.image import ImageCaptcha
from pydantic import BaseModel, Field, StrictBool, StrictInt, ValidationError, field_validator, model_validator

from backend import bundle, guide, langfuse_ops, prompts as prompt_registry, returns as returns_service
from backend import support as support_service
from backend import observability
from backend.checkout import CURRENCY_MINOR_UNITS, CartItemIn
from backend.seed import seed_products, translate_demo_descriptions
from backend.market import TaobaoOffer, TaobaoOffersIn, sales_value
from backend.returns import ReviewIn, RefundIn
from backend.integrations import AMAP_JS_KEY, AMAP_WEB_KEY, QWEN_API_KEY, SHIP_FROM_ADDRESS, amap_config, amap_geocode, qwen_chat, runtime_revision

from backend.catalog import CATEGORY_TREE, category_matches, validate_category, image_type, ProductCreate, ProductUpdate, create as create_catalog_product, migrate as migrate_catalog, set_status as set_catalog_status, update as update_catalog_product

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("ATLASCART_DB", str(ROOT / "data" / "shop.db")))
BUILD_ID = "2026-11-05-auth-channels-tracking-" + runtime_revision()

@asynccontextmanager
async def lifespan(app):
    init_db()
    observability.configure(BUILD_ID)
    try:
        yield
    finally:
        observability.shutdown()

app = FastAPI(title="CrossBorder Agent Commerce API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5166", "http://127.0.0.1:5166"],
    allow_methods=["*"],
    allow_headers=["*"],
)

REGIONS = {
    "CN": {"name": "中国大陆", "currency": "CNY", "symbol": "¥", "lang": "zh", "shipping": 1800},
    "US": {"name": "美国", "currency": "USD", "symbol": "$", "lang": "en", "shipping": 1200},
    "JP": {"name": "日本", "currency": "JPY", "symbol": "¥", "lang": "ja", "shipping": 1500},
}
RATES = {"CNY": 1, "USD": 0.14, "JPY": 21.8}
FREE_SHIPPING_MINIMUM = {"CN": 50000, "US": 12000, "JP": 18000}

class CartIn(BaseModel):
    items: list[CartItemIn] = Field(max_length=100)
    region: str = "CN"

class OrderIn(CartIn):
    customer_name: str = Field(min_length=1, max_length=80)
    address: str = Field(min_length=5, max_length=240)
    email: str = Field(min_length=3, max_length=120)

class StatusIn(BaseModel):
    status: str
    carrier: Optional[str] = Field(default=None, max_length=80)
    tracking_number: Optional[str] = Field(default=None, max_length=120)

    @field_validator("carrier", "tracking_number", mode="before")
    @classmethod
    def trim_shipping_fields(cls, value):
        return value.strip() if isinstance(value, str) else value

class ListingIn(BaseModel):
    """Merchant supplies name/category/price/stock; description is generated."""
    title: str = Field(min_length=2, max_length=120)
    category: str = "旅行装备"
    description: str = Field(default="", max_length=2000)
    price_cny: StrictInt = Field(gt=0, le=100_000_000)
    stock: StrictInt = Field(ge=0, le=100_000)
    tags: list[str] = Field(default_factory=list, max_length=8)
    translations: dict[str, str] = Field(default_factory=dict)
    description_translations: dict[str, str] = Field(default_factory=dict)
    images: list[str] = Field(default_factory=list, max_length=8)

    @field_validator("category", mode="before")
    @classmethod
    def validate_category(cls, value: str) -> str:
        return validate_category(value)

    @field_validator("images", mode="before")
    @classmethod
    def validate_images(cls, value: list[str]) -> list[str]:
        return ProductCreate.clean_images(value)

    _translations = field_validator("translations", mode="before")(ProductCreate.clean_translations.__func__)
    _description_translations = field_validator("description_translations", mode="before")(ProductCreate.clean_description_translations.__func__)
    _tags = field_validator("tags", mode="before")(ProductCreate.clean_tags.__func__)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value):
        value = value.strip()
        if value and len(value) < 10:
            raise ValueError("商品资料至少需要 10 个字符，不填写时由 Agent 生成")
        return value

class ProductStatusIn(BaseModel):
    expected_version: StrictInt = Field(gt=0)
    status: str


class ListingCopyIn(BaseModel):
    model_config = {"extra": "forbid"}
    description: str = Field(min_length=10, max_length=2000)
    translations: dict[str, str]
    description_translations: dict[str, str]

    _translations = field_validator("translations", mode="before")(ProductCreate.clean_translations.__func__)
    _descriptions = field_validator("description_translations", mode="before")(ProductCreate.clean_description_translations.__func__)

    @model_validator(mode="after")
    def require_languages(self):
        if set(self.translations) != {"en", "ja"} or set(self.description_translations) != {"en", "ja"}:
            raise ValueError("请补全英文和日文标题、描述后再发布")
        return self

class AgentIn(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    region: str = "CN"
    language: str = "zh"
    conversation_id: Optional[str] = None
    order_id: Optional[str] = Field(default=None, max_length=120)

class SupportIn(AgentIn):
    email: str = Field(min_length=3, max_length=120)


class ShipmentEventIn(BaseModel):
    status: Literal["SHIPPED", "COMPLETED"] = "SHIPPED"
    location: str = Field(min_length=2, max_length=80)
    detail: str = Field(default="", max_length=240)
    occurred_at: Optional[str] = Field(default=None, max_length=40)

    @field_validator("location", "detail", mode="before")
    @classmethod
    def trim_shipment_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class ShipmentEventUpdateIn(BaseModel):
    model_config = {"extra": "forbid"}
    location: Optional[str] = Field(default=None, min_length=2, max_length=80)
    detail: Optional[str] = Field(default=None, max_length=240)
    occurred_at: Optional[str] = Field(default=None, max_length=40)

    @field_validator("location", "detail", mode="before")
    @classmethod
    def trim_event_update_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class ShipmentUpdateIn(BaseModel):
    model_config = {"extra": "forbid"}
    carrier: Optional[str] = Field(default=None, max_length=80)
    tracking_number: Optional[str] = Field(default=None, max_length=120)

    @field_validator("carrier", "tracking_number", mode="before")
    @classmethod
    def trim_shipment_info(cls, value):
        return value.strip() if isinstance(value, str) else value


class AgentFeedbackIn(BaseModel):
    score: StrictInt = Field(ge=1, le=5)
    helpful: StrictBool
    comment: str = Field(default="", max_length=500)


class DatasetSyncIn(BaseModel):
    include_full_shopping: StrictBool = False


class DatasetCurateIn(BaseModel):
    dataset_name: str = Field(default=langfuse_ops.PRODUCTION_FEEDBACK_DATASET, min_length=2, max_length=120)
    expected_note: str = Field(default="", max_length=500)


class ExperimentRunIn(BaseModel):
    dataset_name: str = Field(default=langfuse_ops.SHOPPING_DATASET, min_length=2, max_length=120)
    name: Optional[str] = Field(default=None, max_length=120)
    prompt_label: str = Field(default="production", min_length=1, max_length=60)
    prompt_version: Optional[StrictInt] = Field(default=None, ge=1)
    model_variant: str = Field(default="deterministic-http", min_length=1, max_length=80)
    code_variant: Literal["standard", "rules_only"] = "standard"
    use_judge: StrictBool = False
    enqueue_failures: StrictBool = True
    limit: Optional[StrictInt] = Field(default=None, ge=1, le=100)


class AnnotationEnqueueIn(BaseModel):
    reason: str = Field(default="Manual merchant review", max_length=300)


class AnnotationSubmitIn(BaseModel):
    quality_score: StrictInt = Field(ge=1, le=5)
    verdict: Literal["pass", "needs_fix", "escalate"]
    comment: str = Field(default="", max_length=500)
    promote_to_dataset: StrictBool = False


class PromptPromoteIn(BaseModel):
    source_label: Optional[str] = Field(default=None, max_length=60)
    version: Optional[StrictInt] = Field(default=None, ge=1)
    experiment_id: Optional[str] = Field(default=None, max_length=60)
    min_pass_rate: float = Field(default=0.9, ge=0.0, le=1.0)


class OrderReviewIn(BaseModel):
    model_config = {"extra": "forbid"}
    score: StrictInt = Field(ge=1, le=5)
    content: str = Field(min_length=2, max_length=1000)

    @field_validator("content", mode="before")
    @classmethod
    def trim_content(cls, value):
        return value.strip() if isinstance(value, str) else value


class ReviewReplyIn(BaseModel):
    model_config = {"extra": "forbid"}
    content: str = Field(min_length=2, max_length=1000)
    @field_validator("content", mode="before")
    @classmethod
    def trim_content(cls, value):
        return value.strip() if isinstance(value, str) else value

class ReturnIn(BaseModel):
    email: str = Field(min_length=3, max_length=120)
    reason: str = Field(min_length=2, max_length=300)

class AuthRegisterIn(BaseModel):
    email: str = Field(min_length=5, max_length=120)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=1, max_length=80)
    captcha_id: str = Field(min_length=20, max_length=100)
    captcha_code: str = Field(min_length=1, max_length=12)

    @field_validator('display_name', mode='before')
    @classmethod
    def clean_display_name(cls, value):
        return value.strip() if isinstance(value, str) else value

class AuthLoginIn(BaseModel):
    email: str = Field(min_length=5, max_length=120)
    password: str = Field(min_length=1, max_length=128)

class EventIn(BaseModel):
    event_type: Literal['view', 'cart_add', 'favorite', 'search'] = 'view'
    product_id: Optional[StrictInt] = Field(default=None, gt=0)
    region: str = 'CN'

    @model_validator(mode='after')
    def require_product(self):
        if self.event_type != 'search' and self.product_id is None:
            raise ValueError('商品行为必须指定 product_id')
        return self


class SearchIn(BaseModel):
    q: str = Field(default="", max_length=120)
    region: str = "CN"
    lang: str = "zh"
    category: str = ""
    sort: str = "featured"

    @field_validator("q", mode="before")
    @classmethod
    def clean_query(cls, value):
        return " ".join(value.split()) if isinstance(value, str) else value


def now(*, timespec="seconds") -> str:
    return datetime.now(timezone.utc).isoformat(timespec=timespec)


def parse_event_time(value: Optional[str]) -> str:
    if not value:
        return now()
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise HTTPException(422, "物流时间必须是 ISO 8601 格式") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def event_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


PASSWORD_ITERATIONS = 240_000
SESSION_DAYS = 7


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${base64.urlsafe_b64encode(salt).decode()}${base64.urlsafe_b64encode(digest).decode()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_text, digest_text = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode())
        expected = base64.urlsafe_b64decode(digest_text.encode())
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, int(iterations))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def valid_email(email: str) -> bool:
    local, separator, domain = email.strip().partition("@")
    return bool(separator and local and domain and "." in domain and " " not in email)


_db_path_override: ContextVar[Path | None] = ContextVar("atlascart_db_path_override", default=None)


@contextmanager
def use_db_path(path: Path):
    """Scope SQLite connections to an isolated database path within the current context."""
    token = _db_path_override.set(path)
    try:
        yield path
    finally:
        _db_path_override.reset(token)


def db() -> sqlite3.Connection:
    active_path = _db_path_override.get() or DB_PATH
    active_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(active_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    conn = db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS products (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          title TEXT NOT NULL,
          category TEXT NOT NULL,
          description TEXT NOT NULL,
          price_cny INTEGER NOT NULL,
          stock INTEGER NOT NULL DEFAULT 0,
          rating REAL NOT NULL DEFAULT 4.5,
          tags TEXT NOT NULL DEFAULT '[]',
          translations TEXT NOT NULL DEFAULT '{}',
          images TEXT NOT NULL DEFAULT '[]',
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS orders (
          id TEXT PRIMARY KEY,
          user_id TEXT,
          customer_name TEXT NOT NULL,
          email TEXT NOT NULL,
          address TEXT NOT NULL,
          region TEXT NOT NULL,
          currency TEXT NOT NULL,
          subtotal INTEGER NOT NULL,
          shipping INTEGER NOT NULL,
          tax INTEGER NOT NULL,
          total INTEGER NOT NULL,
          status TEXT NOT NULL,
          items TEXT NOT NULL,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          event_type TEXT NOT NULL,
          product_id INTEGER,
          region TEXT,
          user_id TEXT,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS search_history (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          query TEXT NOT NULL,
          region TEXT NOT NULL DEFAULT 'CN',
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS taobao_comparisons (
          product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
          source_url TEXT NOT NULL,
          snapshot TEXT NOT NULL,
          recorded_by TEXT NOT NULL REFERENCES users(id),
          recorded_at TEXT NOT NULL,
          PRIMARY KEY(product_id, source_url)
        );
        CREATE TABLE IF NOT EXISTS users (
          id TEXT PRIMARY KEY,
          email TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL,
          display_name TEXT NOT NULL,
          role TEXT NOT NULL DEFAULT 'consumer',
          active INTEGER NOT NULL DEFAULT 1,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
          token TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          created_at TEXT NOT NULL,
          expires_at TEXT NOT NULL,
          FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS registration_captchas (
          id TEXT PRIMARY KEY,
          answer_hash TEXT NOT NULL,
          client TEXT NOT NULL,
          created_at TEXT NOT NULL,
          expires_at TEXT NOT NULL,
          used INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_registration_captchas_client
          ON registration_captchas(client, created_at);
        CREATE TABLE IF NOT EXISTS carts (
          user_id TEXT PRIMARY KEY,
          region TEXT NOT NULL DEFAULT 'CN',
          updated_at TEXT NOT NULL,
          FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS cart_items (
          user_id TEXT NOT NULL,
          product_id INTEGER NOT NULL,
          quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 20),
          updated_at TEXT NOT NULL,
          PRIMARY KEY(user_id, product_id),
          FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
          FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS listing_drafts (
          id TEXT PRIMARY KEY,
          user_id TEXT,
          title TEXT NOT NULL,
          description TEXT NOT NULL,
          translations TEXT NOT NULL,
          price_cny INTEGER NOT NULL,
          category TEXT NOT NULL,
          stock INTEGER NOT NULL,
          images TEXT NOT NULL DEFAULT '[]',
          status TEXT NOT NULL,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS shipment_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          order_id TEXT NOT NULL,
          status TEXT NOT NULL,
          title TEXT NOT NULL,
          detail TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS shipment_info (
          order_id TEXT PRIMARY KEY REFERENCES orders(id) ON DELETE CASCADE,
          carrier TEXT NOT NULL DEFAULT '',
          tracking_number TEXT NOT NULL DEFAULT '',
          updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS returns (
          id TEXT PRIMARY KEY,
          order_id TEXT NOT NULL,
          email TEXT NOT NULL,
          reason TEXT NOT NULL,
          status TEXT NOT NULL,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agent_runs (
          id TEXT PRIMARY KEY,
          agent_type TEXT NOT NULL,
          input_text TEXT NOT NULL,
          output_text TEXT NOT NULL,
          trace TEXT NOT NULL,
          confidence REAL NOT NULL,
          user_id TEXT,
          conversation_id TEXT,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS conversations (
          id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          title TEXT NOT NULL DEFAULT '导购对话',
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS conversation_messages (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          conversation_id TEXT NOT NULL,
          user_id TEXT NOT NULL,
          role TEXT NOT NULL CHECK(role IN ('user','assistant')),
          content TEXT NOT NULL,
          metadata TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL,
          FOREIGN KEY(conversation_id) REFERENCES conversations(id) ON DELETE CASCADE,
          FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS agent_feedback (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT NOT NULL UNIQUE,
          user_id TEXT NOT NULL,
          score INTEGER NOT NULL CHECK(score BETWEEN 1 AND 5),
          helpful INTEGER NOT NULL CHECK(helpful IN (0,1)),
          comment TEXT NOT NULL DEFAULT '',
          created_at TEXT NOT NULL,
          FOREIGN KEY(run_id) REFERENCES agent_runs(id),
          FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS favorites (
          user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
          created_at TEXT NOT NULL,
          PRIMARY KEY(user_id,product_id)
        );
        CREATE INDEX IF NOT EXISTS idx_favorites_product ON favorites(product_id);
        CREATE TABLE IF NOT EXISTS order_reviews (
          order_id TEXT PRIMARY KEY REFERENCES orders(id),
          user_id TEXT NOT NULL REFERENCES users(id),
          score INTEGER NOT NULL CHECK(score BETWEEN 1 AND 5),
          content TEXT NOT NULL,
          created_at TEXT NOT NULL,
          reply TEXT NOT NULL DEFAULT '',
          replied_by TEXT REFERENCES users(id),
          replied_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_reviews_user ON order_reviews(user_id);
        """
    )
    migrate_catalog(conn)
    returns_service.migrate(conn)
    langfuse_ops.migrate(conn)
    agent_columns = {row["name"] for row in conn.execute("PRAGMA table_info(agent_runs)").fetchall()}
    if "user_id" not in agent_columns:
        conn.execute("ALTER TABLE agent_runs ADD COLUMN user_id TEXT")
    if "conversation_id" not in agent_columns:
        conn.execute("ALTER TABLE agent_runs ADD COLUMN conversation_id TEXT")
    if "usage" not in agent_columns:
        conn.execute("ALTER TABLE agent_runs ADD COLUMN usage TEXT")
    for column, kind in (("langfuse_trace_id", "TEXT"), ("latency_ms", "REAL"), ("strategy", "TEXT")):
        if column not in agent_columns:
            conn.execute(f"ALTER TABLE agent_runs ADD COLUMN {column} {kind}")
    migrate_conversation_channels(conn)
    order_columns = {row["name"] for row in conn.execute("PRAGMA table_info(orders)").fetchall()}
    if "user_id" not in order_columns:
        conn.execute("ALTER TABLE orders ADD COLUMN user_id TEXT")
    event_columns = {row["name"] for row in conn.execute("PRAGMA table_info(events)").fetchall()}
    if "user_id" not in event_columns:
        conn.execute("ALTER TABLE events ADD COLUMN user_id TEXT")
    draft_columns = {row["name"] for row in conn.execute("PRAGMA table_info(listing_drafts)").fetchall()}
    if "user_id" not in draft_columns:
        conn.execute("ALTER TABLE listing_drafts ADD COLUMN user_id TEXT")
    if "images" not in draft_columns:
        conn.execute("ALTER TABLE listing_drafts ADD COLUMN images TEXT NOT NULL DEFAULT '[]'")
    if "description_translations" not in draft_columns:
        conn.execute("ALTER TABLE listing_drafts ADD COLUMN description_translations TEXT NOT NULL DEFAULT '{}'")
    if "tags" not in draft_columns:
        conn.execute("ALTER TABLE listing_drafts ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'")
    if "generation_source" not in draft_columns:
        conn.execute("ALTER TABLE listing_drafts ADD COLUMN generation_source TEXT NOT NULL DEFAULT 'legacy'")
    conn.executescript('''
        CREATE INDEX IF NOT EXISTS idx_events_user_region_product ON events(user_id,region,product_id,event_type);
        CREATE INDEX IF NOT EXISTS idx_events_region_type ON events(region,event_type);
        CREATE INDEX IF NOT EXISTS idx_search_history_user_created ON search_history(user_id,created_at DESC,id DESC);
        CREATE INDEX IF NOT EXISTS idx_orders_user_created ON orders(user_id,created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_orders_region ON orders(region);
        CREATE INDEX IF NOT EXISTS idx_returns_order_status ON returns(order_id,status,created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_shipment_order_id ON shipment_events(order_id,id);
        CREATE INDEX IF NOT EXISTS idx_shipment_info_updated ON shipment_info(updated_at);
        CREATE INDEX IF NOT EXISTS idx_agents_created ON agent_runs(created_at DESC,id);
        CREATE INDEX IF NOT EXISTS idx_listing_drafts_user_updated ON listing_drafts(user_id,updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_conversations_user_updated ON conversations(user_id,updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_conversation_messages_lookup ON conversation_messages(user_id,conversation_id,created_at);
        CREATE INDEX IF NOT EXISTS idx_sessions_expiry ON sessions(expires_at);
    ''')
    demo_users = [
        ("USR-DEMO", "demo@example.com", "演示用户", "consumer", "demo1234"),
        ("USR-MERCHANT", "merchant@example.com", "演示商家", "merchant", "merchant1234"),
    ]
    for user_id, email, display_name, role, password in demo_users:
        if not conn.execute('SELECT 1 FROM users WHERE email=?', (email,)).fetchone():
            conn.execute("INSERT OR IGNORE INTO users(id,email,password_hash,display_name,role,active,created_at) VALUES(?,?,?,?,?,?,?)", (user_id, email, hash_password(password), display_name, role, 1, now()))
    conn.execute("UPDATE listing_drafts SET user_id=? WHERE user_id IS NULL", ("USR-MERCHANT",))
    conn.execute("UPDATE orders SET user_id=(SELECT id FROM users WHERE users.email=orders.email) WHERE user_id IS NULL")
    if conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"] == 0:
        products = [
            ("轻量防水旅行背包", "旅行装备", "适合城市短途与周末旅行，防泼水面料，15L 可扩展容量。", 26900, 86, 4.8, ["防水", "轻量", "短途"], {"en": "Lightweight Waterproof Travel Backpack", "ja": "軽量防水トラベルバックパック"}),
            ("模块化收纳旅行箱", "旅行装备", "可拆分收纳层，静音万向轮，适合跨境出行和商务差旅。", 69900, 34, 4.7, ["收纳", "静音", "商务"], {"en": "Modular Carry-on Suitcase", "ja": "モジュラー機内持込スーツケース"}),
            ("便携式多国转换插头", "数码配件", "覆盖 150+ 国家，带双 USB-C 输出和过载保护。", 12900, 152, 4.6, ["多国", "USB-C", "安全"], {"en": "Universal Travel Adapter", "ja": "海外旅行用マルチ変換プラグ"}),
            ("折叠速干旅行毛巾", "户外生活", "亲肤速干纤维，折叠后仅掌心大小，适合健身和露营。", 5900, 240, 4.5, ["速干", "便携", "露营"], {"en": "Foldable Quick-dry Travel Towel", "ja": "折りたたみ速乾トラベルタオル"}),
            ("降噪蓝牙耳机", "数码配件", "40 小时续航，混合主动降噪，支持多设备连接。", 39900, 61, 4.9, ["降噪", "续航", "蓝牙"], {"en": "Noise-cancelling Bluetooth Headphones", "ja": "ノイズキャンセリングBluetoothヘッドホン"}),
            ("旅行便携咖啡滤杯", "户外生活", "耐热玻璃与可折叠支架组合，随时冲煮一杯好咖啡。", 15900, 73, 4.4, ["咖啡", "便携", "耐热"], {"en": "Portable Travel Coffee Dripper", "ja": "携帯コーヒードリッパー"}),
        ]
        for p in products:
            conn.execute("INSERT INTO products(title,category,description,price_cny,stock,rating,tags,translations,status,version,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (*p[:6], json.dumps(p[6], ensure_ascii=False), json.dumps(p[7], ensure_ascii=False), "ACTIVE", 1, now(), now()))
    seed_products(conn, now())
    translate_demo_descriptions(conn)
    for row in conn.execute("SELECT id, images FROM products").fetchall():
        images = json.loads(row["images"] or "[]")
        cleaned = [image for image in images if not image.startswith("https://picsum.photos/seed/atlascart-")]
        if cleaned != images:
            conn.execute("UPDATE products SET images=? WHERE id=?", (json.dumps(cleaned, ensure_ascii=False), row["id"]))
    conn.commit(); conn.close()


def product_dict(row: sqlite3.Row, region: str = "CN", lang: str = "zh") -> dict[str, Any]:
    if region not in REGIONS: raise HTTPException(400, "不支持的目的地")
    r = REGIONS.get(region, REGIONS["CN"])
    translations = json.loads(row["translations"])
    description_translations = json.loads(row["description_translations"])
    images = json.loads(row["images"] or "[]") if "images" in row.keys() else []
    image_origins = []
    for image in images:
        url = urlsplit(image)
        local = not url.netloc or url.hostname in {"localhost", "127.0.0.1"}
        match = re.fullmatch(r"/api/v1/media/([a-f0-9]{64}\.(?:png|jpeg|gif|webp))", url.path) if local else None
        generated = bool(match and (DB_PATH.parent / "media" / (match[1] + ".ai.json")).is_file())
        image_origins.append("ai_generated" if generated else "merchant")
    title = translations.get(lang, row["title"]) if lang != "zh" else row["title"]
    description = row["description"] if lang == "zh" else description_translations.get(lang)
    if description is None:
        description = {"en": "A description in English is not available yet. Please contact the merchant for product details.",
                       "ja": "日本語の商品説明は準備中です。詳細は販売者にお問い合わせください。"}.get(lang, row["description"])
    converted = convert_cny_minor(row["price_cny"], r["currency"])
    return {"id": row["id"], "url": f"/#product/{row['id']}", "title": title, "title_zh": row["title"], "category": row["category"], "description": description, "description_zh": row["description"], "description_translations": description_translations, "price_cny": row["price_cny"], "price": converted, "currency": r["currency"], "symbol": r["symbol"], "stock": row["stock"], "low_stock": row["stock"] <= 10, "rating": row["rating"], "tags": json.loads(row["tags"]), "translations": translations, "images": images, "image_origins": image_origins, "image": images[0] if images else None, "status": row["status"], "version": row["version"], "updated_at": row["updated_at"]}


def region_payload(code: str) -> dict[str, Any]:
    r = REGIONS.get(code, REGIONS["CN"])
    return {"code": code, **r}


def convert_cny_minor(amount: int, currency: str) -> int:
    """将人民币分转换为目标币种的最小货币单位。"""
    return round(amount / 100 * RATES[currency] * CURRENCY_MINOR_UNITS[currency])


def to_cny_minor(amount: int, currency: str) -> int:
    """将目标币种最小货币单位转换回人民币分。"""
    return round(amount / CURRENCY_MINOR_UNITS[currency] / RATES[currency] * 100)


def calculate(items: list[CartItemIn], region: str, conn: sqlite3.Connection | None = None, *, lang: str | None = None) -> dict[str, Any]:
    if region not in REGIONS: raise HTTPException(400, "不支持的目的地")
    if not items: raise HTTPException(422, "购物车不能为空")
    if len({item.product_id for item in items}) != len(items):
        raise HTTPException(422, "同一商品请合并数量后再提交")
    owns_connection = conn is None
    conn = conn or db(); details=[]; subtotal=0
    try:
        for item in items:
            row = conn.execute("SELECT * FROM products WHERE id=? AND status='ACTIVE'", (item.product_id,)).fetchone()
            if not row: raise HTTPException(404, f"商品 {item.product_id} 不存在")
            if item.quantity > row["stock"]: raise HTTPException(409, f"{row['title']} 库存不足")
            unit = convert_cny_minor(row["price_cny"], REGIONS[region]["currency"]); line = unit * item.quantity; subtotal += line
            details.append({"product": product_dict(row, region, lang or REGIONS[region]["lang"]), "quantity": item.quantity, "line_total": line})
        shipping = 0 if subtotal >= FREE_SHIPPING_MINIMUM[region] else REGIONS[region]["shipping"]
        tax = round(subtotal * (0.06 if region == "US" else 0.1 if region == "JP" else 0.03))
        return {"items": details, "region": region_payload(region), "subtotal": subtotal, "shipping": shipping, "tax": tax, "total": subtotal + shipping + tax}
    finally:
        if owns_connection:
            conn.close()


def cart_payload(conn: sqlite3.Connection, user_id: str, region: str | None = None) -> dict[str, Any]:
    """Read a user's current cart and remove rows for unpublished products."""
    cart = conn.execute("SELECT region, updated_at FROM carts WHERE user_id=?", (user_id,)).fetchone()
    selected_region = region or (cart["region"] if cart else "CN")
    if selected_region not in REGIONS:
        raise HTTPException(400, "不支持的目的地")
    rows = conn.execute(
        """SELECT ci.product_id, ci.quantity, p.*
           FROM cart_items ci JOIN products p ON p.id=ci.product_id
           WHERE ci.user_id=? AND p.status='ACTIVE' ORDER BY ci.updated_at, ci.product_id""",
        (user_id,),
    ).fetchall()
    conn.execute(
        "DELETE FROM cart_items WHERE user_id=? AND product_id NOT IN (SELECT id FROM products WHERE status='ACTIVE')",
        (user_id,),
    )
    details = [{"product": product_dict(row, selected_region, REGIONS[selected_region]["lang"]), "quantity": row["quantity"]} for row in rows]
    return {"items": details, "region": region_payload(selected_region), "updated_at": cart["updated_at"] if cart else None}


def save_cart(user_id: str, payload: CartIn) -> dict[str, Any]:
    if payload.region not in REGIONS:
        raise HTTPException(400, "不支持的目的地")
    if len({item.product_id for item in payload.items}) != len(payload.items):
        raise HTTPException(422, "同一商品请合并数量后再提交")
    timestamp = now()
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        for item in payload.items:
            available = conn.execute("SELECT id FROM products WHERE id=? AND status='ACTIVE'", (item.product_id,)).fetchone()
            if not available:
                raise HTTPException(409, f"商品 {item.product_id} 已下架或不存在")
        conn.execute(
            "INSERT INTO carts(user_id,region,updated_at) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET region=excluded.region,updated_at=excluded.updated_at",
            (user_id, payload.region, timestamp),
        )
        conn.execute("DELETE FROM cart_items WHERE user_id=?", (user_id,))
        conn.executemany("INSERT INTO cart_items(user_id,product_id,quantity,updated_at) VALUES(?,?,?,?)", [(user_id, item.product_id, item.quantity, timestamp) for item in payload.items])
        result = cart_payload(conn, user_id)
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def clear_cart(user_id: str) -> None:
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM cart_items WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM carts WHERE user_id=?", (user_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def log_agent_run(agent_type: str, input_text: str, output_text: str, trace: list[str], confidence: float = 0.85, user_id: str | None = None, conversation_id: str | None = None, usage: dict | None = None, strategy: str = "direct") -> str:
    run_id = "RUN-" + uuid.uuid4().hex[:10].upper()
    conn = db()
    if usage is None:
        usage = {"model": None, "source": "rules", "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    trace_id, latency_ms = observability.run_metrics()
    conn.execute("""INSERT INTO agent_runs(id,agent_type,input_text,output_text,trace,confidence,user_id,conversation_id,usage,created_at,langfuse_trace_id,latency_ms,strategy)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (run_id, agent_type, input_text, output_text, json.dumps(trace, ensure_ascii=False), confidence, user_id, conversation_id,
                  json.dumps(usage, ensure_ascii=False), now(), trace_id, latency_ms, strategy))
    conn.commit(); conn.close()
    return run_id


def migrate_conversation_channels(conn):
    if "channel" in {row["name"] for row in conn.execute("PRAGMA table_info(conversations)")}:
        return
    conn.execute("SAVEPOINT conversation_channels")
    conn.execute("ALTER TABLE conversations ADD COLUMN channel TEXT NOT NULL DEFAULT 'shopping'")
    for conversation in conn.execute("SELECT * FROM conversations").fetchall():
        history, support_cid = [], None
        active_state = {"business_intent": "shopping", "order_id": None}
        for row in conn.execute("SELECT * FROM conversation_messages WHERE conversation_id=? ORDER BY id", (conversation["id"],)).fetchall():
            metadata = json.loads(row["metadata"] or "{}")
            intent = metadata.get("business_intent")
            if not intent:
                metadata = {**metadata, **(support_service.route(row["content"], history) if row["role"] == "user" else active_state)}
                intent = metadata["business_intent"]
                conn.execute("UPDATE conversation_messages SET metadata=? WHERE id=?", (json.dumps(metadata, ensure_ascii=False), row["id"]))
            active_state = {key: metadata.get(key) for key in ("business_intent", "order_id")}
            history.append({**dict(row), "metadata": metadata})
            if intent == "shopping":
                continue
            if not support_cid:
                support_cid = "CONV-" + uuid.uuid4().hex[:12].upper()
                conn.execute("INSERT INTO conversations(id,user_id,title,created_at,updated_at,channel) VALUES(?,?,?,?,?,'support')",
                             (support_cid, conversation["user_id"], row["content"][:40], row["created_at"], conversation["updated_at"]))
            conn.execute("UPDATE conversation_messages SET conversation_id=? WHERE id=?", (support_cid, row["id"]))
        if support_cid:
            conn.execute("UPDATE agent_runs SET conversation_id=? WHERE conversation_id=? AND agent_type='customer_service'", (support_cid, conversation["id"]))
    conn.execute("RELEASE conversation_channels")


def open_conversation(user_id: str, conversation_id: str | None, first_message: str, channel: str, timestamp: str) -> tuple[str, list[dict[str, Any]]]:
    """Return recent context from the owned conversation only."""
    conn = db()
    try:
        if conversation_id:
            conversation = conn.execute("SELECT id,channel FROM conversations WHERE id=? AND user_id=?", (conversation_id, user_id)).fetchone()
            if not conversation:
                raise HTTPException(404, "会话不存在或不属于当前用户")
            if conversation["channel"] != channel:
                raise HTTPException(409, "导购与售后会话不能混用，请切换到对应入口")
            cid = conversation_id
        else:
            cid = "CONV-" + uuid.uuid4().hex[:12].upper()
            conn.execute("INSERT INTO conversations(id,user_id,title,created_at,updated_at,channel) VALUES(?,?,?,?,?,?)", (cid, user_id, first_message[:40], timestamp, timestamp, channel))
        recent = conn.execute("""SELECT role,content,metadata FROM conversation_messages
            WHERE conversation_id=? AND user_id=?
              AND (? != 'shopping' OR COALESCE(json_extract(metadata, '$.business_intent'), '') != 'non_business')
            ORDER BY id DESC LIMIT 12""", (cid, user_id, channel)).fetchall()
        conn.commit()
        return cid, [{**dict(row), "metadata": json.loads(row["metadata"] or "{}")} for row in reversed(recent)]
    finally:
        conn.close()


def save_conversation_turn(conversation_id: str, user_id: str, user_text: str, data: dict[str, Any], metadata: dict[str, Any]) -> None:
    conn = db()
    timestamp = data["created_at"]
    try:
        if not conn.execute("SELECT 1 FROM conversations WHERE id=? AND user_id=?", (conversation_id, user_id)).fetchone():
            raise HTTPException(404, "导购会话不存在或不属于当前用户")
        user_metadata = {key: metadata[key] for key in ("business_intent", "order_id", "scope_boundary", "retrieval_source") if key in metadata}
        conn.execute("INSERT INTO conversation_messages(conversation_id,user_id,role,content,metadata,created_at) VALUES(?,?,?,?,?,?)", (conversation_id, user_id, "user", user_text, json.dumps(user_metadata, ensure_ascii=False), data["user_created_at"]))
        conn.execute("INSERT INTO conversation_messages(conversation_id,user_id,role,content,metadata,created_at) VALUES(?,?,?,?,?,?)", (conversation_id, user_id, "assistant", data["message"], json.dumps(metadata, ensure_ascii=False), timestamp))
        conn.execute("UPDATE conversations SET updated_at=? WHERE id=? AND user_id=?", (timestamp, conversation_id, user_id))
        conn.commit()
    finally:
        conn.close()


def _json_object(text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                value = json.loads(text[start:end + 1])
                return value if isinstance(value, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}


def listing_content(payload: ListingIn, usage: dict) -> tuple[ProductCreate, str]:
    """Generate merchant-facing copy while leaving price/stock untouched."""
    resolved_prompt = observability.resolve_prompt(
        "product_listing",
        {"title": payload.title, "category": payload.category, "description": payload.description},
    )
    generated = _json_object(
        qwen_chat(
            [
                {"role": "system", "content": prompt_registry.PRODUCT_LISTING_SYSTEM},
                {"role": "user", "content": resolved_prompt.text},
            ],
            usage=usage,
            prompt=resolved_prompt,
        )
    )
    fallback = ProductCreate(
        title=payload.title, description=payload.description or "适合日常使用。请在购买前向商家确认尺寸、材质与使用要求。",
        category=payload.category, price_cny=payload.price_cny, stock=payload.stock, images=payload.images,
        tags=payload.tags or [payload.category],
        translations=payload.translations,
        description_translations=payload.description_translations)
    if generated:
        try:
            product = ProductCreate(**{
                **fallback.model_dump(), "description": generated.get("description", fallback.description),
                "translations": {"en": generated.get("en", payload.translations.get("en", "")), "ja": generated.get("ja", payload.translations.get("ja", ""))},
                "description_translations": generated.get("description_translations", {}),
                "tags": generated.get("tags", fallback.tags)})
            if set(product.translations) == {"en", "ja"} and set(product.description_translations) == {"en", "ja"}:
                return product, "qwen"
        except ValueError:
            pass
    # Offline copy is deliberately generic. Supplied facts are not presented as translated.
    if not payload.description:
        fallback.description_translations = {
            "en": "For everyday use. Please confirm dimensions, materials and usage requirements with the merchant before purchase.",
            "ja": "日常使い向けの商品です。ご購入前にサイズ、素材、使用条件を販売者にご確認ください。",
            **payload.description_translations,
        }
    return fallback, "local_fallback"


def recommendation_items(region: str = "CN", lang: str = "zh", limit: int = 6, user_id: str | None = None) -> tuple[list[dict[str, Any]], str]:
    if region not in REGIONS: raise HTTPException(400, "不支持的目的地")
    conn = db()
    rows = conn.execute("SELECT * FROM products WHERE stock > 0 AND status='ACTIVE'").fetchall()
    if user_id:
        signal_rows = conn.execute(
            """SELECT product_id, SUM(CASE event_type WHEN 'purchase' THEN 8
               WHEN 'cart_add' THEN 5 WHEN 'favorite' THEN 3 WHEN 'view' THEN 1 ELSE 0 END) score
               FROM events WHERE user_id=? AND region=? AND product_id IS NOT NULL GROUP BY product_id""",
            (user_id, region),
        ).fetchall()
        strategy = "personalized_implicit_feedback"
    else:
        signal_rows = conn.execute(
            """SELECT product_id, SUM(CASE event_type WHEN 'purchase' THEN 6
               WHEN 'cart_add' THEN 4 WHEN 'favorite' THEN 3 WHEN 'view' THEN 1 ELSE 0 END) score
               FROM events WHERE user_id IS NULL AND region=? AND product_id IS NOT NULL GROUP BY product_id""",
            (region,),
        ).fetchall()
        strategy = "regional_cold_start"
    signal = {row["product_id"]: row["score"] for row in signal_rows}
    conn.close()
    ranked = []
    for row in rows:
        score = signal.get(row["id"], 0) + row["rating"] * 2 + min(row["stock"], 100) / 100
        ranked.append((score, row))
    ranked.sort(key=lambda x: (-x[0], -x[1]["rating"], x[1]["id"]))
    items = []
    for score, row in ranked[:limit]:
        item = product_dict(row, region, lang)
        item["recommendation_score"] = round(score, 2)
        personal = bool(signal.get(item["id"], 0) and user_id)
        item["recommendation_reason"] = {
            "zh": "与你的浏览、加购和购买行为相关" if personal else "评分高、库存充足且适合当前目的地",
            "en": "Based on your browsing, cart and purchases" if personal else "Highly rated and available for your destination",
            "ja": "閲覧・カート・購入履歴に基づくおすすめ" if personal else "評価が高く、お届け先で購入可能な商品",
        }.get(lang, "")
        items.append(item)
    return items, strategy


def user_payload(row: sqlite3.Row) -> dict[str, Any]:
    return {"id": row["id"], "email": row["email"], "display_name": row["display_name"], "role": row["role"]}


def issue_session(conn: sqlite3.Connection, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    created = datetime.now(timezone.utc)
    expires = (created + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
    conn.execute("INSERT INTO sessions(token,user_id,created_at,expires_at) VALUES(?,?,?,?)", (token, user_id, created.isoformat(timespec="seconds"), expires))
    conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (created.isoformat(timespec="seconds"),))
    return token


def require_user(request: Request, roles: tuple[str, ...] = ()) -> sqlite3.Row:
    header = request.headers.get("Authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not token:
        raise HTTPException(401, "请先登录", headers={"WWW-Authenticate": "Bearer"})
    conn = db()
    row = conn.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires_at>? AND u.active=1", (token, now())).fetchone()
    conn.close()
    if not row:
        raise HTTPException(401, "登录已失效，请重新登录", headers={"WWW-Authenticate": "Bearer"})
    if roles and row["role"] not in roles:
        raise HTTPException(403, "当前账号没有执行此操作的权限")
    return row


def optional_consumer(request: Request) -> str | None:
    if not request.headers.get('Authorization'):
        return None
    user = require_user(request)
    return user['id'] if user['role'] == 'consumer' else None


@app.get("/api/v1/auth/captcha")
def registration_captcha(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    created = datetime.now(timezone.utc)
    client = request.client.host if request.client else "unknown"
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM registration_captchas WHERE created_at<?",
                     ((created - timedelta(minutes=10)).isoformat(timespec="seconds"),))
        count = conn.execute(
            "SELECT COUNT(*) FROM registration_captchas WHERE client=? AND created_at>?",
            (client, (created - timedelta(minutes=1)).isoformat(timespec="seconds")),
        ).fetchone()[0]
        if count >= 10:
            raise HTTPException(429, "验证码请求过于频繁，请一分钟后重试", headers={"Retry-After": "60"})
        code = "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(6))
        captcha_id = secrets.token_urlsafe(24)
        image = ImageCaptcha(width=220, height=80).generate(code).getvalue()
        expires = (created + timedelta(minutes=5)).isoformat(timespec="seconds")
        answer_hash = hashlib.sha256((captcha_id + code).encode()).hexdigest()
        conn.execute("INSERT INTO registration_captchas VALUES(?,?,?,?,?,0)",
                     (captcha_id, answer_hash, client, created.isoformat(timespec="seconds"), expires))
        conn.commit()
        return {"data": {"captcha_id": captcha_id, "image": "data:image/png;base64," +
                        base64.b64encode(image).decode(), "expires_at": expires}}
    finally:
        conn.close()


@app.post("/api/v1/auth/register")
def register(payload: AuthRegisterIn, request: Request):
    email = payload.email.strip().lower()
    if not valid_email(email):
        raise HTTPException(422, "请输入有效邮箱")
    conn = db()
    try:
        # Consume before checking the answer: each image permits one attempt,
        # including failures, and SQLite serializes concurrent registration.
        conn.execute("BEGIN IMMEDIATE")
        challenge = conn.execute("SELECT * FROM registration_captchas WHERE id=?",
                                 (payload.captcha_id,)).fetchone()
        client = request.client.host if request.client else "unknown"
        if not challenge or challenge["used"] or challenge["expires_at"] <= now() or challenge["client"] != client:
            raise HTTPException(422, "验证码已失效，请刷新后重试")
        conn.execute("UPDATE registration_captchas SET used=1 WHERE id=?", (payload.captcha_id,))
        conn.commit()
        answer_hash = hashlib.sha256((payload.captcha_id + payload.captcha_code.strip().upper()).encode()).hexdigest()
        if not hmac.compare_digest(answer_hash, challenge["answer_hash"]):
            raise HTTPException(422, "验证码错误，请输入新的验证码")
        user_id = "USR-" + uuid.uuid4().hex[:10].upper()
        conn.execute("INSERT INTO users(id,email,password_hash,display_name,role,active,created_at) VALUES(?,?,?,?,?,?,?)", (user_id, email, hash_password(payload.password), payload.display_name.strip(), "consumer", 1, now()))
        token = issue_session(conn, user_id)
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return {"data": {"token": token, "user": user_payload(row)}}
    except sqlite3.IntegrityError:
        conn.rollback()
        raise HTTPException(409, "该邮箱已注册")
    finally:
        conn.close()


@app.post("/api/v1/auth/login")
def login(payload: AuthLoginIn):
    conn = db(); row = conn.execute("SELECT * FROM users WHERE email=? AND active=1", (payload.email.strip().lower(),)).fetchone()
    if not row or not verify_password(payload.password, row["password_hash"]):
        conn.close()
        raise HTTPException(401, "邮箱或密码错误")
    token = issue_session(conn, row["id"]); conn.commit(); conn.close()
    return {"data": {"token": token, "user": user_payload(row)}}


@app.get("/api/v1/auth/me")
def me(request: Request):
    return {"data": user_payload(require_user(request))}


@app.post("/api/v1/auth/logout")
def logout(request: Request):
    header = request.headers.get("Authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if token:
        conn = db(); conn.execute("DELETE FROM sessions WHERE token=?", (token,)); conn.commit(); conn.close()
    return {"data": {"logged_out": True}}

@app.get("/api/v1/health")
def health():
    return {"status": "ok", "service": "commerce-api", "version": app.version, "build": BUILD_ID, "integrations": {"qwen": bool(QWEN_API_KEY), "amap_web": bool(AMAP_WEB_KEY), "amap_js": bool(AMAP_JS_KEY)}}

@app.get("/api/v1/regions")
def regions(): return {"data": [region_payload(k) for k in REGIONS]}

@app.post("/api/v1/merchant/media")
async def upload_product_image(request: Request):
    require_user(request, ("merchant",))
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 5_000_000:
            raise HTTPException(413, "单张图片最大 5MB")
    kind = image_type(raw)
    if not kind:
        raise HTTPException(422, "仅支持 PNG、JPEG、GIF 和 WebP 图片")
    name = hashlib.sha256(raw).hexdigest() + "." + kind
    directory = DB_PATH.parent / "media"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_bytes(raw)
    return {"data": {"url": "/api/v1/media/" + name}}


@app.get("/api/v1/media/{name}")
def product_image(name: str):
    if not re.fullmatch(r"[a-f0-9]{64}\.(png|jpeg|gif|webp)", name):
        raise HTTPException(404, "图片不存在")
    path = DB_PATH.parent / "media" / name
    if not path.is_file():
        raise HTTPException(404, "图片不存在")
    kind = name.rsplit(".", 1)[1]
    return FileResponse(path, media_type="image/" + kind, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "public,max-age=31536000,immutable"})


@app.get("/api/v1/catalog/categories")
def categories():
    return {"data": [{"name": name, "subcategories": [{"name": child, "value": f"{name} / {child}"} for child in children]} for name, children in CATEGORY_TREE.items()]}

@app.get("/api/v1/store/products")
def list_products(region: str = "CN", lang: str = "zh", q: str = "", category: str = "", sort: str = "featured"):
    if region not in REGIONS: raise HTTPException(400, "不支持的目的地")
    conn=db(); rows=conn.execute("SELECT * FROM products WHERE status='ACTIVE' ORDER BY id DESC").fetchall(); conn.close()
    q=q.strip().lower(); items=[]
    for row in rows:
        translations = json.loads(row["translations"])
        searchable = [row["title"], row["description"], *json.loads(row["tags"]), *translations.values()]
        if (not q or any(q in text.lower() for text in searchable)) and category_matches(row["category"],category):
            items.append(product_dict(row,region,lang))
    if sort == "price_asc": items.sort(key=lambda x:x["price"])
    elif sort == "rating": items.sort(key=lambda x:-x["rating"])
    return {"data": items, "meta": {"total": len(items), "region": region, "language": lang}}

def save_search(request: Request, query: str, region: str) -> None:
    """Keep seven recent searches per consumer; duplicate terms move to the top."""
    query = " ".join(query.strip().split())
    if not query or region not in REGIONS:
        return
    user_id = optional_consumer(request)
    if not user_id:
        return
    timestamp = now()
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM search_history WHERE user_id=? AND lower(query)=lower(?)", (user_id, query))
        conn.execute("INSERT INTO search_history(user_id,query,region,created_at) VALUES(?,?,?,?)", (user_id, query, region, timestamp))
        conn.execute("DELETE FROM search_history WHERE user_id=? AND id NOT IN (SELECT id FROM search_history WHERE user_id=? ORDER BY created_at DESC,id DESC LIMIT 7)", (user_id, user_id))
        conn.commit()
    finally:
        conn.close()


@app.get("/api/v1/store/search-history")
def search_history(request: Request):
    user = require_user(request, ("consumer",))
    conn = db()
    rows = conn.execute("SELECT query,region,created_at FROM search_history WHERE user_id=? ORDER BY created_at DESC,id DESC LIMIT 7", (user["id"],)).fetchall()
    conn.close()
    return {"data": [dict(row) for row in rows]}

@app.delete("/api/v1/store/search-history")
def clear_search_history(request: Request):
    user = require_user(request, ("consumer",))
    conn = db(); conn.execute("DELETE FROM search_history WHERE user_id=?", (user["id"],)); conn.commit(); conn.close()
    return {"data": {"cleared": True}}

@app.get("/api/v1/store/products/{product_id}/compare")
def compare_products(request: Request, product_id: int, region: str = "CN", lang: str = "zh", limit: int = Query(default=3, ge=2, le=4), source: Literal["taobao", "platform"] = "taobao"):
    if region not in REGIONS:
        raise HTTPException(400, "不支持的目的地")
    conn = db()
    base = conn.execute("SELECT * FROM products WHERE id=? AND status='ACTIVE'", (product_id,)).fetchone()
    if not base:
        conn.close(); raise HTTPException(404, "商品不存在")
    parent = base["category"].split(" / ", 1)[0]
    low, high = base["price_cny"] * 0.7, base["price_cny"] * 1.3
    if source == "taobao":
        snapshots = conn.execute("SELECT snapshot FROM taobao_comparisons WHERE product_id=?", (product_id,)).fetchall()
        conn.close()
        cutoff = datetime.now(timezone.utc) - timedelta(days=7)
        offers = []
        for snapshot in snapshots:
            offer = TaobaoOffer.model_validate_json(snapshot["snapshot"])
            if offer.captured_at < cutoff or not low <= offer.price_cny <= high:
                continue
            item = offer.model_dump(mode="json")
            item["sales_kind"], item["sales_lower_bound"] = sales_value(offer.sales_text)
            item["price"] = convert_cny_minor(offer.price_cny, REGIONS[region]["currency"])
            item["currency"] = REGIONS[region]["currency"]
            offers.append(item)
        # Different sales periods/units cannot share a popularity ranking.
        # ponytail: use the largest comparable cohort; add period normalization
        # only when an authorized feed provides consistent sales periods.
        kinds = ("monthly", "monthly_buyers", "monthly_receivers", "sold", "buyers", "receivers", "displayed")
        preferred = max(kinds, key=lambda kind: sum(p["sales_kind"] == kind for p in offers))
        offers = sorted(
            (p for p in offers if p["sales_kind"] == preferred),
            key=lambda p: (-p["sales_lower_bound"], abs(p["price_cny"] - base["price_cny"]), p["source_url"]),
        )[:limit-1]
        return {"data": {
            "items": [product_dict(base, region, lang)], "external_items": offers,
            "criteria": {"source": "taobao_snapshots", "price_tolerance": 0.3, "max_age_days": 7,
                         "sorted_by": "sales_lower_bound", "sales_kind": preferred if offers else None},
            "status": "available" if offers else "no_verified_matches",
            "search_url": "https://s.taobao.com/search?" + urlencode({"q": base["title"]}),
        }}
    # Sales count comes from paid order quantities, excluding refunded orders.
    sales = {}
    for order in conn.execute("SELECT items FROM orders WHERE status IN ('PAID','SHIPPED','COMPLETED')"):
        for line in json.loads(order["items"]):
            pid = line["product"]["id"]
            sales[pid] = sales.get(pid, 0) + line["quantity"]
    candidates = conn.execute(
        """SELECT * FROM products WHERE status='ACTIVE' AND stock>0 AND id!=?
           AND (category=? OR category LIKE ?) AND price_cny BETWEEN ? AND ?""",
        (product_id, parent, parent + " / %", low, high),
    ).fetchall()
    def subject(product):
        if " / " in product["category"]:
            return product["category"].split(" / ", 1)[1]
        # ponytail: infer only known leaf categories; unknown types require an
        # exact title until merchants assign a more specific catalog category.
        leaves = [leaf for leaf in CATEGORY_TREE[parent] if leaf in product["title"]]
        return max(leaves, key=len) if leaves else product["title"].casefold()
    base_subject = subject(base)
    candidates = [p for p in candidates if subject(p) == base_subject]
    # Do not broaden the price range just to fill the comparison panel.
    candidates = sorted(candidates, key=lambda p: (-sales.get(p["id"], 0), abs(p["price_cny"]-base["price_cny"]), -p["rating"], p["id"]))[:limit-1]
    result = []
    for row in [base, *candidates]:
        item = product_dict(row, region, lang)
        item["sales_count"] = sales.get(row["id"], 0)
        result.append(item)
    conn.close()
    return {"data": {"items": result, "criteria": {"category": parent, "price_tolerance": 0.3, "sorted_by": "sales_count", "source": "platform_orders"}}}

@app.get("/api/v1/merchant/products/{product_id}/taobao-comparisons")
def merchant_taobao_comparisons(request: Request, product_id: int):
    require_user(request, ("merchant",))
    conn = db()
    try:
        if not conn.execute("SELECT 1 FROM products WHERE id=?", (product_id,)).fetchone():
            raise HTTPException(404, "商品不存在")
        rows = conn.execute("SELECT snapshot FROM taobao_comparisons WHERE product_id=?", (product_id,)).fetchall()
        return {"data": [json.loads(row["snapshot"]) for row in rows]}
    finally:
        conn.close()


@app.put("/api/v1/merchant/products/{product_id}/taobao-comparisons")
def save_taobao_comparisons(request: Request, product_id: int, payload: TaobaoOffersIn):
    user = require_user(request, ("merchant",))
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM products WHERE id=? AND status!='DELETED'", (product_id,)).fetchone():
            raise HTTPException(404, "商品不存在")
        conn.execute("DELETE FROM taobao_comparisons WHERE product_id=?", (product_id,))
        for item in payload.items:
            conn.execute("INSERT INTO taobao_comparisons VALUES(?,?,?,?,?)",
                         (product_id, item.source_url, item.model_dump_json(), user["id"], now()))
        conn.commit()
        return {"data": {"saved": len(payload.items)}}
    finally:
        conn.close()

@app.get("/api/v1/store/products/{product_id}")
def get_product(product_id: int, region: str = "CN", lang: str = "zh"):
    if region not in REGIONS: raise HTTPException(400, "不支持的目的地")
    conn=db(); row=conn.execute("SELECT * FROM products WHERE id=? AND status='ACTIVE'",(product_id,)).fetchone(); conn.close()
    if not row: raise HTTPException(404,"商品不存在")
    return {"data": product_dict(row,region,lang)}

@app.post("/api/v1/store/search")
def search(request: Request, payload: SearchIn):
    result = list_products(payload.region, payload.lang, payload.q, payload.category, payload.sort)
    save_search(request, payload.q, payload.region)
    return result

@app.get("/api/v1/store/recommendations")
def recommendations(request: Request, region: str = "CN", lang: str = "zh", limit: int = Query(default=6, ge=1, le=12)):
    user_id = None
    try:
        user_id = require_user(request, ("consumer",))["id"]
    except HTTPException as error:
        if error.status_code not in {401, 403}:
            raise
    items, strategy = recommendation_items(region, lang, limit, user_id)
    return {"data": items, "meta": {"strategy": strategy, "user_scope": "current_user" if user_id else "regional_anonymous", "region": region}}

@app.post("/api/v1/store/cart/preview")
def cart_preview(payload: CartIn): return {"data": calculate(payload.items, payload.region)}

@app.get("/api/v1/store/cart")
def get_cart(request: Request):
    user = require_user(request, ("consumer",))
    conn = db()
    try:
        result = cart_payload(conn, user["id"])
        conn.commit()
        return {"data": result}
    finally:
        conn.close()

@app.put("/api/v1/store/cart")
def put_cart(request: Request, payload: CartIn):
    user = require_user(request, ("consumer",))
    return {"data": save_cart(user["id"], payload)}

@app.delete("/api/v1/store/cart")
def delete_cart(request: Request):
    user = require_user(request, ("consumer",))
    clear_cart(user["id"])
    return {"data": {"cleared": True}}

@app.post("/api/v1/store/orders")
def create_order(request: Request, payload: OrderIn):
    user = require_user(request, ("consumer",))
    if payload.email.strip().lower() != user["email"]:
        raise HTTPException(403, "订单邮箱必须与当前登录账号一致")
    oid="CB-"+datetime.now().strftime("%m%d")+"-"+uuid.uuid4().hex[:6].upper(); created=now()
    conn=db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        quote=calculate(payload.items,payload.region,conn)
        for item in payload.items:
            changed = conn.execute("UPDATE products SET stock=stock-?, version=version+1, updated_at=? WHERE id=? AND status='ACTIVE' AND stock>=?",(item.quantity,created,item.product_id,item.quantity)).rowcount
            if changed != 1:
                raise HTTPException(409, "库存已发生变化，请重新确认购物车")
        currency=quote["region"]["currency"]
        conn.execute("INSERT INTO orders(id,user_id,customer_name,email,address,region,currency,subtotal,shipping,tax,total,status,items,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(oid,user["id"],payload.customer_name,payload.email,payload.address,payload.region,currency,quote["subtotal"],quote["shipping"],quote["tax"],quote["total"],"PAID",json.dumps(quote["items"],ensure_ascii=False),created,created))
        for item in payload.items: conn.execute("INSERT INTO events(event_type,product_id,region,user_id,created_at) VALUES('purchase',?,?,?,?)",(item.product_id,payload.region,user["id"],created))
        conn.execute("INSERT INTO shipment_events(order_id,status,title,detail,created_at) VALUES(?,?,?,?,?)",(oid,"PAID","订单已付款",f"模拟支付已完成，统一发货地址：{SHIP_FROM_ADDRESS}。商家将准备发货。",created))
        ordered_product_ids = tuple({item.product_id for item in payload.items})
        placeholders = ",".join("?" for _ in ordered_product_ids)
        conn.execute(f"DELETE FROM cart_items WHERE user_id=? AND product_id IN ({placeholders})", (user["id"], *ordered_product_ids))
        if not conn.execute("SELECT 1 FROM cart_items WHERE user_id=? LIMIT 1", (user["id"],)).fetchone():
            conn.execute("DELETE FROM carts WHERE user_id=?", (user["id"],))
        conn.commit()
    except Exception:
        conn.rollback(); raise
    finally: conn.close()
    return {"data": {"id":oid,"status":"PAID","total":quote["total"],"currency":currency,"region":quote["region"],"items":quote["items"],"created_at":created}}

@app.get("/api/v1/store/orders")
def list_orders(request: Request, email: Optional[str] = None):
    user = require_user(request, ("consumer",))
    conn = db()
    try:
        rows = conn.execute("SELECT * FROM orders WHERE user_id=? ORDER BY created_at DESC", (user["id"],)).fetchall()
        reviews = {r["order_id"]: dict(r) for r in conn.execute("SELECT * FROM order_reviews WHERE user_id=?", (user["id"],))}
        return {"data": [{**dict(r), "items": json.loads(r["items"]), "review": reviews.get(r["id"])} for r in rows]}
    finally:
        conn.close()


@app.get("/api/v1/store/favorites")
def list_favorites(request: Request, region: str = "CN", lang: str = "zh"):
    user = require_user(request, ("consumer",))
    if region not in REGIONS:
        raise HTTPException(400, "不支持的目的地")
    conn = db()
    try:
        rows = conn.execute("""SELECT p.*,f.created_at AS favorited_at FROM favorites f
            JOIN products p ON p.id=f.product_id WHERE f.user_id=? ORDER BY f.created_at DESC,p.id DESC""", (user["id"],)).fetchall()
        return {"data": [{**product_dict(r, region, lang), "favorited_at": r["favorited_at"]} for r in rows]}
    finally:
        conn.close()


@app.put("/api/v1/store/favorites/{product_id}")
def add_favorite(request: Request, product_id: int, region: str = "CN"):
    user = require_user(request, ("consumer",))
    if region not in REGIONS:
        raise HTTPException(400, "不支持的目的地")
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM products WHERE id=? AND status='ACTIVE'", (product_id,)).fetchone():
            raise HTTPException(404, "商品不存在或已下架")
        changed = conn.execute("INSERT OR IGNORE INTO favorites(user_id,product_id,created_at) VALUES(?,?,?)", (user["id"], product_id, now())).rowcount
        if changed:
            conn.execute("INSERT INTO events(event_type,product_id,region,user_id,created_at) VALUES('favorite',?,?,?,?)", (product_id, region, user["id"], now()))
        conn.commit()
        return {"data": {"product_id": product_id, "favorited": True}}
    finally:
        conn.close()


@app.delete("/api/v1/store/favorites/{product_id}")
def remove_favorite(request: Request, product_id: int):
    user = require_user(request, ("consumer",))
    conn = db()
    try:
        conn.execute("DELETE FROM favorites WHERE user_id=? AND product_id=?", (user["id"], product_id))
        conn.commit()
        return {"data": {"product_id": product_id, "favorited": False}}
    finally:
        conn.close()


@app.post("/api/v1/store/orders/{order_id}/review")
def create_order_review(request: Request, order_id: str, payload: OrderReviewIn):
    user = require_user(request, ("consumer",))
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        order = conn.execute("SELECT status FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])).fetchone()
        if not order:
            raise HTTPException(404, "订单不存在")
        if order["status"] != "COMPLETED":
            raise HTTPException(409, "订单送达完成后才能评价")
        if conn.execute("SELECT 1 FROM order_reviews WHERE order_id=?", (order_id,)).fetchone():
            raise HTTPException(409, "该订单已评价")
        conn.execute("INSERT INTO order_reviews(order_id,user_id,score,content,created_at) VALUES(?,?,?,?,?)", (order_id, user["id"], payload.score, payload.content, now()))
        result = dict(conn.execute("SELECT * FROM order_reviews WHERE order_id=?", (order_id,)).fetchone())
        conn.commit()
        return {"data": result}
    finally:
        conn.close()


@app.get("/api/v1/merchant/reviews")
def merchant_reviews(request: Request):
    require_user(request, ("merchant",))
    conn = db()
    try:
        rows = conn.execute("""SELECT r.*,u.display_name,o.items FROM order_reviews r
            JOIN users u ON u.id=r.user_id JOIN orders o ON o.id=r.order_id ORDER BY r.created_at DESC,r.rowid DESC""").fetchall()
        return {"data": [{**dict(r), "items": json.loads(r["items"])} for r in rows]}
    finally:
        conn.close()


@app.post("/api/v1/merchant/reviews/{order_id}/reply")
def reply_order_review(request: Request, order_id: str, payload: ReviewReplyIn):
    user = require_user(request, ("merchant",))
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM order_reviews WHERE order_id=?", (order_id,)).fetchone()
        if not row:
            raise HTTPException(404, "评价不存在")
        if row["reply"]:
            raise HTTPException(409, "该评价已回复")
        conn.execute("UPDATE order_reviews SET reply=?,replied_by=?,replied_at=? WHERE order_id=?", (payload.content, user["id"], now(), order_id))
        result = dict(conn.execute("SELECT * FROM order_reviews WHERE order_id=?", (order_id,)).fetchone())
        conn.commit()
        return {"data": result}
    finally:
        conn.close()

@app.get("/api/v1/store/orders/{order_id}/timeline")
def order_timeline(request: Request, order_id: str, email: Optional[str] = None):
    user = require_user(request, ("consumer",)); conn=db(); order=conn.execute("SELECT id FROM orders WHERE id=? AND user_id=?",(order_id,user["id"])).fetchone()
    if not order: conn.close(); raise HTTPException(404,"订单不存在")
    rows=conn.execute("SELECT id,status,title,detail,created_at FROM shipment_events WHERE order_id=? ORDER BY id",(order_id,)).fetchall()
    shipment = conn.execute("SELECT carrier,tracking_number,updated_at FROM shipment_info WHERE order_id=?", (order_id,)).fetchone()
    conn.close()
    return {"data":[dict(row) for row in rows], "meta": {"ship_from": SHIP_FROM_ADDRESS,
            "shipment": {"carrier": shipment["carrier"] if shipment else "", "tracking_number": shipment["tracking_number"] if shipment else "", "updated_at": shipment["updated_at"] if shipment else None}}}


@app.get("/api/v1/map/config")
def map_config():
    return {"data": amap_config()}


@app.get("/api/v1/store/orders/{order_id}/map")
def order_map(request: Request, order_id: str):
    user = require_user(request, ("consumer",))
    conn = db()
    order = conn.execute("SELECT id,address,status FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])).fetchone()
    checkpoints = conn.execute("SELECT title,detail,status,created_at FROM shipment_events WHERE order_id=? ORDER BY id", (order_id,)).fetchall() if order else []
    conn.close()
    if not order:
        raise HTTPException(404, "订单不存在")
    locations = {}
    def locate(address):
        if address not in locations:
            point = amap_geocode(address)
            resolved_address = address
            city = re.match(r".+?(?:市|自治州|地区)", address)
            if not point and city and city.group() != address:
                resolved_address = city.group()
                point = amap_geocode(resolved_address)
            locations[address] = {"address": address, "location": point, "resolved_address": resolved_address,
                                  "approximate": bool(point and resolved_address != address)}
        return dict(locations[address])
    origin = locate(SHIP_FROM_ADDRESS)
    if not origin["location"] and SHIP_FROM_ADDRESS == "上海市浦东新区世纪大道1号":
        origin["location"] = (121.4998, 31.2397)
        origin["approximate"] = True
    destination = locate(order["address"])
    reported = []
    for item in checkpoints:
        if item["title"].startswith(("已到达：", "已送达：")):
            address = item["title"].split("：", 1)[1].strip()
            point = locate(order["address"] if address in {"收货地址", "用户目的地"} else address)
            if item["status"] == "COMPLETED" and not point["location"] and destination["location"]:
                point = {**destination, "approximate": True}
            reported.append({**point, "address": address, "status": item["status"], "created_at": item["created_at"]})
    # A delivered event is better evidence than an unresolvable checkout address.
    delivered = next((item for item in reversed(reported) if item["status"] == "COMPLETED" and item["location"]), None)
    if not destination["location"] and delivered:
        destination = {**delivered, "address": order["address"], "approximate": True}
    travelled = []
    for point in [origin["location"], *(item["location"] for item in reported)]:
        if point and (not travelled or point != travelled[-1]):
            travelled.append(point)
    if order["status"] == "COMPLETED" and destination["location"] and not delivered and destination["location"] not in travelled[-1:]:
        travelled.append(destination["location"])
    unresolved = [item["address"] for item in [destination, *reported] if not item["location"]]
    return {"data": {"provider": "amap", "enabled": bool(AMAP_JS_KEY), "status": order["status"],
                     "origin": origin, "destination": destination,
                     "checkpoints": reported, "current_location": reported[-1]["address"] if reported else SHIP_FROM_ADDRESS,
                     "polyline": travelled, "unresolved": list(dict.fromkeys(unresolved)),
                     "message": "商家节点示意路线，非承运商真实行驶轨迹；城市级定位为近似位置，未送达的收货地址不计入已行经轨迹。"}}


@app.post("/api/v1/store/events")
def event(request: Request, payload: EventIn):
    event_type=payload.event_type
    region=payload.region
    if region not in REGIONS: raise HTTPException(400,"不支持的目的地")
    user_id = optional_consumer(request)
    if payload.product_id is not None:
        conn=db(); exists=conn.execute("SELECT 1 FROM products WHERE id=? AND status='ACTIVE'",(payload.product_id,)).fetchone(); conn.close()
        if not exists: raise HTTPException(404, "商品不存在")
    conn=db(); conn.execute("INSERT INTO events(event_type,product_id,region,user_id,created_at) VALUES(?,?,?,?,?)",(event_type,payload.product_id,region,user_id,now())); conn.commit(); conn.close(); return {"data":{"accepted":True}}

@app.post("/api/v1/store/agent/chat")
def agent_chat(request: Request, payload: AgentIn):
    return run_agent_chat(request, payload)


def run_agent_chat(request: Request, payload: AgentIn, *, channel="shopping"):
    user_created_at = now(timespec="microseconds")
    region=payload.region; lang=payload.language
    user = None
    user_id = None
    conversation_id = None
    history: list[dict[str, Any]] = []
    if channel == "support":
        user = require_user(request, ("consumer",))
        if payload.email.strip().lower() != user["email"]:
            raise HTTPException(403, "客服查询必须使用当前登录账号")
    elif request.headers.get("Authorization"):
        user = require_user(request, ("consumer", "merchant"))
    if region not in REGIONS:
        raise HTTPException(400, "不支持的目的地")
    if user:
        user_id = user["id"]
        conversation_id, history = open_conversation(user_id, payload.conversation_id, payload.message, channel, user_created_at)
    elif payload.conversation_id:
        raise HTTPException(401, "请登录后继续历史会话")
    trace_input = {"message": payload.message, "region": region, "language": lang}
    with observability.agent_run(
        "customer_service" if channel == "support" else "shopping_guide",
        user_id=user_id, session_id=conversation_id,
        input=trace_input if channel == "support" else None,
    ) as span:
        data, metadata = respond_agent_chat(payload, channel, user, conversation_id, history)
        data.update(user_created_at=user_created_at, created_at=now(timespec="microseconds"))
        if user_id and conversation_id:
            save_conversation_turn(conversation_id, user_id, payload.message, data, {
                **metadata, "run_id": data["run_id"], "products": [item["id"] for item in data["products"]],
                "retrieval_source": data.get("retrieval_source"),
            })
        if span is not None and channel == "shopping" and data["retrieval_source"] != "bundle":
            span.update(input=observability.content(trace_input))
        observability.finish_agent(span, data)
        return {"data": data}


def shopping_context(history):
    for index in range(len(history) - 1, 0, -1):
        answer, question = history[index], history[index - 1]
        if answer["role"] != "assistant" or question["role"] != "user":
            continue
        metadata = answer["metadata"]
        if metadata.get("guide_transient"):
            continue
        if metadata.get("bundle_status"):
            return [], metadata
        source = metadata.get("retrieval_source")
        if (metadata.get("scope_boundary") or metadata.get("business_intent", "shopping") != "shopping"
                or source == "shipping_rules"
                or not source and (support_service.SHIPPING_FEE.search(question["content"])
                                   or guide.is_non_business(guide.strip_politeness(question["content"])))):
            continue
        return [question, answer], None
    return [], None


def respond_agent_chat(payload, channel, user, conversation_id, history):
    region, lang = payload.region, payload.language
    user_id = user["id"] if user else None
    text = guide.strip_politeness(guide.normalize_budget_typo(normalize("NFKC", payload.message).strip()))
    if channel == "shopping" and not payload.order_id and guide.is_non_business(text):
        message = {
            "en": "I'm AtlasCart's shopping assistant. I can help you find products, check prices and availability, or put together a bundle.",
            "ja": "AtlasCartの商品案内です。商品探し、価格や在庫の確認、商品の組み合わせをお手伝いします。",
        }.get(lang, "我是 AtlasCart 商品导购，可以帮你选购商品、查询价格和库存，或核验组单报价。")
        trace = ["识别非购物回合"]
        run_id = log_agent_run("shopping_guide", payload.message, message, trace, 1, user_id, conversation_id)
        return ({"message": message, "intent": {"type": "non_business", "query": "", "region": region, "language": lang},
                 "retrieval_source": "non_business", "strategy": "direct", "products": [], "trace": trace,
                 "run_id": run_id, "confidence": 1, "conversation_id": conversation_id, "channel": channel,
                 "memory": {"history_turns": len(history)//2, "recalled_turns": 0}},
                {"business_intent": "non_business", "order_id": None})
    query = guide.positive_query(text)
    listing_query = support_service.DESTINATION.sub(" ", query).strip()
    condition = guide.list_condition(listing_query)
    state = support_service.route(listing_query if condition is not None else payload.message, history, payload.order_id)
    outside_scope = (state["business_intent"] != "shopping" if channel == "shopping" else
                     state["business_intent"] == "shopping" and bool(support_service.SHOPPING.search(payload.message)))
    if channel == "support" and state["business_intent"] == "shopping" and not outside_scope:
        state["business_intent"] = "order"
    if channel == "support" or outside_scope:
        if outside_scope:
            state = {"business_intent": "shopping" if channel == "shopping" else "return", "order_id": None}
            data = {"message": "导购只提供商品选购建议，请切换到“售后客服”查询订单、物流或退货退款。" if channel == "shopping" else "售后客服只处理订单、物流与退货退款，选购新商品请切换到“商品导购”。",
                    "trace": ["校验客服职责边界"], "confidence": 1, "escalate": False,
                    "sources": [], "strategy": "direct", "retrieval_source": "scope_boundary", "products": []}
            if lang in {"en", "ja"}:
                data["message"] = (
                    "For orders, tracking and returns, switch to Order support." if channel == "shopping" else
                    "For product recommendations, switch to Shopping assistant."
                ) if lang == "en" else (
                    "注文・配送・返品は注文サポートに切り替えてください。" if channel == "shopping" else
                    "商品選びは商品相談に切り替えてください。")
            if channel == "support":
                previous = support_service.route("", history)
                if previous["business_intent"] != "shopping":
                    state = previous
        else:
            conn = db()
            try:
                with observability.observation(name="support.lookup", as_type="tool"):
                    data = support_service.respond(conn, user, state, now(), lang=lang)
            finally:
                conn.close()
        run_id = log_agent_run("customer_service" if channel == "support" else "shopping_guide", payload.message, data["message"], data["trace"], data["confidence"], user_id, conversation_id)
        return ({**data, "intent": {"type": state["business_intent"], "order_id": state["order_id"], "query": payload.message, "region": region, "language": lang},
                 "run_id": run_id, "conversation_id": conversation_id, "channel": channel,
                 "memory": {"history_turns": len(history)//2, "recalled_turns": 0}}, {**state, "scope_boundary": outside_scope})
    previous, active_bundle = shopping_context(history)
    catalog = list_products(region, lang)["data"]
    subjects = bundle.listed_subjects(query, catalog)
    shipping_question = bool(support_service.SHIPPING_FEE.search(query))
    budget_revision = bool(active_bundle and bundle.MONEY.fullmatch(query.rstrip(" .!?。！？")))
    bundle_followup = active_bundle and not shipping_question and (budget_revision or bundle.FOLLOW_UP.search(query))
    # A required product attribute is not by itself a multi-item request.
    route_query = guide.HARD_WORD.sub("", query) if guide.property_checks(query) else query
    exclusions = guide.turn_exclusions(text, catalog, previous)
    if bundle.is_request(route_query, subjects if condition is None else {}) or (bundle_followup and condition is None):
        return respond_bundle(payload, user_id, conversation_id, history, catalog, active_bundle, budget_revision, query, exclusions)
    if shipping_question:
        return respond_shipping_rules(payload, user_id, conversation_id, history, state, query)
    if condition is not None:
        return respond_catalog_list(payload, user_id, conversation_id, history, state, condition, listing_query, query, exclusions, catalog)

    return respond_shopping_guide(payload, user_id, conversation_id, history, state, query, catalog, previous, subjects, exclusions)


def respond_shopping_guide(payload, user_id, conversation_id, history, state, query, catalog, previous, subjects, exclusions):
    region, lang = payload.region, payload.language
    currency = REGIONS[region]["currency"]
    open_budget = guide.open_budget_terms(query)
    limit = guide.request_limit(query)
    terms = open_budget or (guide.budget_terms(limit) if limit else None)
    budget_minor, issue = guide.budget_in_market(terms, limit, currency) if terms else (None, None)
    followup = guide.followup_kind(query, limit)
    usage = model_issue = None
    trace = ["按当前消息检索商品、类目和明确条件"]
    with observability.observation(name="catalog.retrieve", as_type="retriever") as retrieval:
        match = guide.retrieve(query, catalog, previous, currency, budget_minor, followup, exclusions,
                               open_budget=bool(open_budget), subjects=subjects)
        issue = issue or match.issue
        products = [] if issue else match.products
        if retrieval is not None:
            retrieval.update(metadata={"catalog_size": len(catalog), "product_ids": [item["id"] for item in products], "source": match.source})
    retrieval_source = match.source
    strategy = "direct"
    status = "need_clarification"
    if issue:
        retrieval_source = "clarification"
        trace.append(f"requirements: {issue}")
    elif match.model and products:
        if observability.current_experiment_config().get("code_variant") == "rules_only":
            status, products, strategy, retrieval_source = "need_clarification", [], "rules_only", "clarification"
            trace.append("code_variant: rules_only (skip model selection)")
        else:
            status, products, usage, model_issue = choose_guide_products(query, products, match.budget, bool(open_budget))
            strategy = "local_fallback" if model_issue else "qwen"
            retrieval_source = "model_catalog" if products else status if status == "no_match" else "clarification"
            trace.append(f"guide model: {model_issue}" if model_issue else "核验千问选品协议及本轮候选编号")
    elif retrieval_source != "clarification":
        status = "no_match"
        if retrieval_source == "conversation_context":
            trace.append("核验本人同会话的购物主题")
        trace.append("校验在售状态、库存、属性和预算")
    products = list({item["id"]: item for item in products}.values())[:3]
    if products:
        status = "matched"
    if issue in {"currency", "budget"} or (open_budget and products):
        message = open_budget_message(products, lang, issue)
    else:
        message = guide_message(products, lang, issue or status)
    confidence = 0.92 if products and strategy == "direct" else 0.78 if strategy == "qwen" else 0.65
    run_id=log_agent_run("shopping_guide",payload.message,message,trace,confidence, user_id, conversation_id, usage=usage, strategy=strategy)
    budget = match.budget
    metadata = {**state, "guide_topic": match.topic, "guide_checks": match.checks, "guide_exclusions": match.exclusions,
                "guide_limit": {"currency": budget[0], "minor": budget[1]} if budget else None}
    if exclusions is None or retrieval_source == "clarification" and followup and match.source != "conversation_context" and not match.topic:
        metadata["guide_transient"] = True
    if budget:
        metadata["guide_budget"] = str(Decimal(budget[1]) / CURRENCY_MINOR_UNITS[budget[0]])
    if match.source == "conversation_context" and previous and not products:
        prior = previous[1]["metadata"]
        metadata["guide_references"] = prior.get("guide_references", prior.get("products", []))
    if products:
        metadata["guide_display"] = {"mode": "open_budget" if open_budget else "recommendation"}
        if budget:
            metadata["guide_display"].update(region=region, budget_minor=budget[1])
    return ({"message": message, "intent": {"type": "shopping", "query": match.topic, "region": region, "language": lang},
             "retrieval_source": retrieval_source, "strategy": strategy, "products": products, "trace": trace,
             "run_id": run_id, "confidence": confidence, "conversation_id": conversation_id, "channel": "shopping",
             "memory": {"history_turns": len(history)//2, "recalled_turns": 0}, "match_status": status,
             **({"model_issue": model_issue} if model_issue else {})}, metadata)


def choose_guide_products(query, products, budget, open_budget):
    resolved_prompt = observability.resolve_prompt("shopping_guide")
    instructions = resolved_prompt.text
    if open_budget:
        instructions += f"本轮每件 price 上限 {budget[1]} {budget[0]}（最小货币单位），不是合计预算，不含运税。"
    catalog_text = json.dumps([{key: item[key] for key in ("id", "title", "title_zh", "category", "tags", "price", "currency")}
                               for item in products], ensure_ascii=False)
    usage = {}
    text = qwen_chat([{"role": "system", "content": instructions},
                      {"role": "user", "content": f"用户：{query}\n当前可售商品目录（price为币种最小单位）：{catalog_text}"}],
                     usage=usage, structured=True, prompt=resolved_prompt)
    if text is None:
        issue = usage.pop("guide_error", None) or ("no_key" if usage.get("source") == "local_fallback" else "unavailable")
        return "unavailable", [], usage, issue
    by_id = {p["id"]: p for p in products}
    try:
        selected = guide.Selection.model_validate_json(text)
        return (selected.status if selected.intent == "shopping" else "need_clarification",
                [by_id[pid] for pid in selected.product_ids], usage, None)
    except (ValidationError, KeyError):
        return "unavailable", [], usage, "invalid_response"


def respond_shipping_rules(payload, user_id, conversation_id, history, state, query):
    region, lang = payload.region, payload.language
    destinations = support_service.shipping_destinations(query)
    if len(destinations) > 1:
        message = {"en": "Which market are you shipping to?", "ja": "配送先の国を一つ指定してください。"}.get(lang, "请确认一个收货目的地。")
    else:
        region = next(iter(destinations), region)
        message = shipping_rule_message(region, lang)
    trace = ["读取目的地结算运费规则"]
    run_id = log_agent_run("shopping_guide", payload.message, message, trace, 0.65, user_id, conversation_id)
    return ({"message": message, "intent": {"type": "shopping", "query": query, "region": region, "language": lang},
             "retrieval_source": "shipping_rules", "strategy": "direct", "products": [], "trace": trace,
             "run_id": run_id, "confidence": 0.65, "conversation_id": conversation_id, "channel": "shopping",
             "memory": {"history_turns": len(history)//2, "recalled_turns": 0}}, state)


def respond_catalog_list(payload, user_id, conversation_id, history, state, condition, listing_query, query, exclusions, catalog):
    region, lang = payload.region, payload.language
    destinations = support_service.shipping_destinations(query)
    issue = "destination" if len(destinations) > 1 else None
    if len(destinations) == 1:
        region = next(iter(destinations))
        if region != payload.region:
            catalog = list_products(region, lang)["data"]
    currency = REGIONS[region]["currency"]
    budget_minor = None
    if not issue and (limit := guide.budget_match(listing_query)):
        budget_minor, issue = guide.budget_in_market(guide.budget_terms(limit), limit, currency)
    if not issue and guide.unsupported_requirement(condition):
        issue = "attribute"
    if not issue and exclusions is None:
        issue = "reference"
    if issue:
        if issue == "destination":
            message = {"en": "Which market are you shipping to?",
                       "ja": "配送先の国を一つ指定してください。"}.get(lang, "请确认一个收货目的地。")
        elif issue in {"attribute", "reference"}:
            message = guide_message([], lang, issue)
        else:
            message = open_budget_message([], lang, issue)
        products, total, status = [], None, "need_clarification"
    else:
        with observability.observation(name="catalog.retrieve", as_type="retriever") as retrieval:
            matches = guide.exclude_products(guide.list_matches(condition, catalog), exclusions)
            eligible = sorted((p for p in matches if p["stock"] > 0 and (budget_minor is None or p["price"] <= budget_minor)),
                              key=lambda p: (p["price"], p["id"]))
            products, total = eligible[:20], len(eligible)
            if retrieval is not None:
                retrieval.update(metadata={"catalog_size": len(catalog), "match_count": total,
                                           "product_ids": [item["id"] for item in products], "source": "catalog_list"})
        status = "matched" if products else "no_match"
        message = catalog_list_message(products, total, lang, currency)
    trace = ["筛选当前市场可售目录", "按单价、商品编号排序并统计完整结果"] if not issue else [f"requirements: {issue}"]
    confidence = 0.92
    run_id = log_agent_run("shopping_guide", payload.message, message, trace, confidence, user_id, conversation_id)
    return ({"message": message, "intent": {"type": "shopping", "query": condition, "region": region, "language": lang},
             "retrieval_source": "clarification" if issue else "catalog_list", "strategy": "direct",
             "match_status": status, "match_count": total, "products": products, "trace": trace, "run_id": run_id,
             "confidence": confidence, "conversation_id": conversation_id, "channel": "shopping",
             "memory": {"history_turns": len(history)//2, "recalled_turns": 0}},
            {**state, **({"guide_transient": True} if exclusions is None else {}),
             "guide_budget": str(Decimal(budget_minor) / CURRENCY_MINOR_UNITS[currency]) if budget_minor is not None else None,
             "guide_display": {"mode": "catalog_list", "region": region, "count": total, "budget_minor": budget_minor}})


def guide_message(products, lang, status):
    if products:
        prices = " / ".join(f"{p['title']} {Decimal(p['price']) / CURRENCY_MINOR_UNITS[p['currency']]:.{0 if p['currency'] == 'JPY' else 2}f} {p['currency']}" for p in products)
        messages = (f"为你找到：{prices}。可在下方查看商品详情。",
                    f"Here are matching items: {prices}. See the products below.",
                    f"条件に合う商品：{prices}。商品の詳細は以下をご確認ください。")
    elif status == "no_match":
        messages = ("暂时没有符合你要求的商品，可以放宽条件或调整预算。",
                    "No available products match your request. Try relaxing a requirement or changing your budget.",
                    "ご希望に合う商品が現在ありません。条件や予算を調整してみてください。")
    elif status == "unavailable":
        messages = ("暂时无法使用 AI 核验选品。你可以指定商品类别或名称，我可以直接查询。",
                    "AI recommendations are temporarily unavailable. I can look up a specific product or category for you.",
                    "AIによる商品選びは現在利用できません。商品名やカテゴリを指定すると検索できます。")
    elif status == "attribute":
        messages = ("请说明需要的具体属性或规格。", "Please specify the exact feature or rating you need.",
                    "必要な機能や規格を具体的に教えてください。")
    elif status == "reference":
        messages = ("请指出要排除的具体商品。", "Which product should I exclude?", "除外する商品を指定してください。")
    else:
        messages = ("你想买哪类商品，或者打算用在什么场景？",
                    "What type of product are you looking for, or how will you use it?",
                    "お探しの商品タイプ、または使う場面を教えてください。")
    return messages[{"en": 1, "ja": 2}.get(lang, 0)]


def catalog_list_message(products, total, lang, currency, *, historical=False):
    shown = len(products)
    titles = " / ".join(item["title"] for item in products)
    if historical:
        messages = (f"当时共有 {total} 件匹配商品（{currency}），下方保留 {shown} 件当前仍符合条件的商品。",
                    f"{total} items matched at the time ({currency}). {shown} of the original results are still eligible below.",
                    f"当時は {total} 件該当しました（{currency}）。元の結果のうち現在も条件を満たす {shown} 件を表示します。")
    elif total:
        messages = (f"共找到 {total} 件匹配商品（{currency}）。" + (f"以下显示前 {shown} 件。" if total > shown else ""),
                    f"Found {total} matching items ({currency}). " + (f"Showing the first {shown}." if total > shown else ""),
                    f"条件に合う商品は {total} 件です（{currency}）。" + (f"先頭の {shown} 件を表示します。" if total > shown else ""))
    else:
        messages = (f"找到 0 件匹配商品（{currency}）。可以放宽条件或调整预算。",
                    f"Found 0 matching items ({currency}). Try relaxing a requirement or changing your budget.",
                    f"条件に合う商品は 0 件です（{currency}）。条件や予算を調整してみてください。")
    disclaimer = ("商品按单件筛选，不含运费和税费。", "These are individual items before shipping and tax.",
                  "商品は個別に表示しており、送料・税は含みません。")
    index = {"en": 1, "ja": 2}.get(lang, 0)
    return " ".join(part for part in (messages[index].strip(), titles, disclaimer[index] if shown else "") if part)


def open_budget_message(products, lang, issue):
    titles = " / ".join(item["title"] for item in products)
    if issue == "currency":
        messages = ("预算币种与收货市场不一致。请按目的地币种重新给出预算，或切换收货市场。",
                    "Your budget currency differs from the shipping market. Use the destination currency or switch markets.",
                    "予算と配送先の通貨が異なります。配送先の通貨で予算を指定するか、配送先を変更してください。")
    elif issue == "budget":
        messages = ("请按当前市场币种给出一个有效的预算上限。",
                    "Enter a valid maximum budget in the shipping market's currency.",
                    "配送先の通貨で有効な予算上限を入力してください。")
    else:
        messages = (f"预算内可分别考虑：{titles}。每件都是单独备选，商品价格不含运费和税费。",
                    f"Options within your budget: {titles}. Each is a separate choice before shipping and tax.",
                    f"予算内の候補：{titles}。各商品は個別の候補で、価格に送料と税は含まれません。")
    return messages[{"en": 1, "ja": 2}.get(lang, 0)]


def shipping_rule_message(region, lang):
    market = REGIONS[region]
    currency = market["currency"]
    decimals = 0 if currency == "JPY" else 2
    unit = CURRENCY_MINOR_UNITS[currency]
    fee = f"{market['shipping'] / unit:.{decimals}f} {currency}"
    minimum = f"{FREE_SHIPPING_MINIMUM[region] / unit:.{decimals}f} {currency}"
    return {
        "en": f"Standard shipping is {fee}. Shipping is free when the item subtotal reaches {minimum}. Check your cart subtotal to see which applies.",
        "ja": f"通常送料は {fee} です。商品小計が {minimum} 以上で送料無料になります。カートの商品小計をご確認ください。",
    }.get(lang, f"标准运费为 {fee}，商品小计满 {minimum} 免运费。请按购物车商品小计确认是否免运费。")


def respond_bundle(payload, user_id, conversation_id, history, catalog, active_bundle, budget_revision, query, exclusions):
    lang, region = payload.language, payload.region
    currencies = {code: market["currency"] for code, market in REGIONS.items()}
    if budget_revision:
        region = active_bundle.get("bundle_region") or (active_bundle.get("bundle_quote") or {}).get("region", region)
        policy, issue = None, "requirements"
    else:
        policy, issue = bundle.parse_policy(query, region, currencies, CURRENCY_MINOR_UNITS, catalog)
        if not issue and (exclusions is None or active_bundle and policy.budget is None and len(policy.required) == 1):
            issue = "requirements"
    quote, products, usage = None, [], None
    if issue:
        status, strategy = "clarification", "direct"
        trace = [f"requirements: {issue}"]
    else:
        region = policy.region
        if region != payload.region:
            catalog = list_products(region, lang)["data"]
        outcome, answer, usage, steps = asyncio.run(bundle.recommend(
            policy, currencies[region], guide.exclude_products(catalog, exclusions),
            lambda items, market: calculate(items, market, lang=lang)))
        if outcome in {"unavailable", "timeout"}:
            usage["source"] = "unavailable"
        trace = ["requirements: confirmed", *steps, f"bundle: {outcome}"]
        status, issue = ("degraded", outcome) if outcome in {"no_key", "timeout", "unavailable"} else (outcome, None)
        strategy = "local_fallback" if status == "degraded" else "qwen"
        if answer:
            quote, products = answer
    messages = {
        "verified": ("下列组合符合必选条件，预计到手价已核验。", "This bundle meets the required conditions. The estimated landed total is verified.", "必須条件を満たす組み合わせです。送料・税込みの見積もりを確認しました。"),
        "not_found": ("本次未找到符合全部条件的组合。可调整偏好后重试。", "I couldn't verify a bundle that meets every requirement. Try adjusting your preferences.", "すべての条件を満たす組み合わせを確認できませんでした。希望条件を変えて再試行できます。"),
        "degraded": ("已切换到本地模式，暂时无法核验整组报价。可单独查询商品价格或库存。", "Local fallback: a complete bundle quote could not be verified. You can still check individual prices or stock.", "ローカルモードのため、一括見積もりを確認できません。個別の価格や在庫は検索できます。"),
        "destination": ("请确认一个收货目的地，并重述整组需求。", "Confirm one shipping destination and restate your full request.", "配送先を一つ指定して、ご希望の組み合わせをもう一度入力してください。"),
        "currency": ("预算币种与收货市场不一致。请按目的地币种重述整组预算和必选商品。", "Your budget currency differs from the shipping market. Restate your budget in the destination currency and list the required items.", "予算と配送先の通貨が異なります。配送先の通貨で予算と必須商品を指定してください。"),
        "budget": ("请重述整组需求，并给出一个明确的最高预算。", "Restate the full request with a single maximum budget.", "組み合わせの希望と予算の上限をもう一度指定してください。"),
        "requirements": ("请重述整组需求，用逗号分开收货地、商品名称、数量和预算，并标明哪些必选、哪些只是优先。", "Restate the full request with the shipping destination, item names, quantities and budget. Mark required items and preferences.", "配送先、商品名、数量、予算を指定し、必須商品と希望商品を分けてください。"),
    }
    message = messages[issue if status == "clarification" else status][{"en": 1, "ja": 2}.get(lang, 0)]
    if exclusions is None:
        message = guide_message([], lang, "reference") + " " + message
    confidence = 0.92 if quote else 0.65
    run_id = log_agent_run("shopping_guide", payload.message, message, trace, confidence, user_id, conversation_id,
                           usage=usage, strategy=strategy)
    return ({"message": message, "intent": {"type": "shopping", "query": "", "region": region, "language": lang},
             "retrieval_source": "bundle", "strategy": strategy, "bundle_status": status, "bundle_issue": issue,
             "bundle_quote": quote, "products": products, "trace": trace, "run_id": run_id,
             "confidence": confidence, "conversation_id": conversation_id, "channel": "shopping",
             "memory": {"history_turns": len(history)//2, "recalled_turns": 0}},
            {"business_intent": "shopping", "order_id": None, "bundle_quote": quote, "bundle_status": status, "bundle_region": region,
             **({"guide_transient": True} if exclusions is None else {})})


@app.post("/api/v1/store/agent/support")
def support_chat(request: Request, payload: SupportIn):
    return run_agent_chat(request, payload, channel="support")


@app.get("/api/v1/store/agent/conversations")
def list_agent_conversations(request: Request, channel: Optional[Literal["shopping", "support"]] = None):
    user = require_user(request, ("consumer", "merchant"))
    conn = db()
    rows = conn.execute("""SELECT c.id,c.title,c.channel,c.created_at,c.updated_at,COUNT(m.id) AS message_count
                           FROM conversations c LEFT JOIN conversation_messages m ON m.conversation_id=c.id AND m.user_id=c.user_id
                           WHERE c.user_id=? AND (? IS NULL OR c.channel=?) GROUP BY c.id ORDER BY c.updated_at DESC,c.rowid DESC""", (user["id"], channel, channel)).fetchall()
    conn.close()
    return {"data": [dict(row) for row in rows]}


@app.get("/api/v1/store/agent/conversations/{conversation_id}")
def get_agent_conversation(request: Request, conversation_id: str, region: str = "CN", lang: str = "zh"):
    user = require_user(request, ("consumer", "merchant"))
    if region not in REGIONS:
        raise HTTPException(400, "不支持的目的地")
    conn = db()
    conversation = conn.execute("SELECT id,title,channel,created_at,updated_at FROM conversations WHERE id=? AND user_id=?", (conversation_id, user["id"])).fetchone()
    if not conversation:
        conn.close()
        raise HTTPException(404, "导购会话不存在")
    messages = [{**dict(row), "metadata": json.loads(row["metadata"] or "{}")} for row in conn.execute(
        "SELECT id,role,content,metadata,created_at FROM conversation_messages WHERE conversation_id=? AND user_id=? ORDER BY id", (conversation_id, user["id"]))]
    product_ids = {pid for message in messages if message["role"] == "assistant" and conversation["channel"] == "shopping"
                   for pid in message["metadata"].get("products", [])}
    rows = {}
    if product_ids:
        placeholders = ",".join("?" for _ in product_ids)
        rows = {row["id"]: row for row in conn.execute(
            f"SELECT * FROM products WHERE status='ACTIVE' AND stock>0 AND id IN ({placeholders})", tuple(product_ids))}
    catalog = {}
    for message in messages:
        display = message["metadata"].get("guide_display", {})
        market = display.get("region", region)
        if market not in catalog:
            catalog[market] = {pid: product_dict(row, market, lang) for pid, row in rows.items()}
        products = catalog[market]
        ids = message["metadata"].get("products", []) if message["role"] == "assistant" else []
        shown = [products[pid] for pid in ids if pid in products]
        if (limit := display.get("budget_minor")) is not None:
            shown = [p for p in shown if p["price"] <= limit]
        message["products"] = shown
        if display.get("mode") == "catalog_list" and (total := display["count"]) is not None:
            message["content"] = catalog_list_message(shown, total, lang, REGIONS[market]["currency"], historical=len(shown) != len(ids))
        elif ids and display.get("mode") in {"recommendation", "open_budget"}:
            message["content"] = (open_budget_message(shown, lang, None) if shown and display["mode"] == "open_budget"
                                  else guide_message(shown, lang, "no_match"))
        quote = message["metadata"].get("bundle_quote")
        if quote:
            message["bundle_quote"] = quote
    conn.close()
    return {"data": {**dict(conversation), "messages": messages}}


@app.post("/api/v1/store/agent-runs/{run_id}/feedback")
def agent_feedback(request: Request, run_id: str, payload: AgentFeedbackIn):
    user = require_user(request, ("consumer",))
    conn = db()
    try:
        run = conn.execute("SELECT id, user_id, agent_type, input_text, output_text, langfuse_trace_id FROM agent_runs WHERE id=?", (run_id,)).fetchone()
        if not run:
            raise HTTPException(404, "Agent 运行记录不存在")
        if run["user_id"] != user["id"]:
            raise HTTPException(403, "只能评价自己的 Agent 运行记录")
        try:
            conn.execute(
                "INSERT INTO agent_feedback(run_id,user_id,score,helpful,comment,created_at) VALUES(?,?,?,?,?,?)",
                (run_id, user["id"], payload.score, int(payload.helpful), payload.comment.strip(), now()),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            raise HTTPException(409, "该运行记录已经评价过")
        observability.record_feedback(run["langfuse_trace_id"], run_id, payload.score, payload.helpful, payload.comment.strip())
        if not payload.helpful or payload.score <= 2:
            capture = observability.status()["capture_content"]
            langfuse_ops.enqueue_annotation(
                conn,
                source_type="agent_run",
                run_id=run_id,
                trace_id=run["langfuse_trace_id"],
                agent_type=run["agent_type"],
                input_summary=run["input_text"][:300] if capture else "[redacted: consumer run]",
                output_summary=run["output_text"][:300] if capture else "[redacted: consumer run]",
                reason=f"Negative user feedback (score={payload.score}, helpful={payload.helpful})",
            )
        return {"data": {"run_id": run_id, "score": payload.score, "helpful": payload.helpful}}
    finally:
        conn.close()

@app.post("/api/v1/store/orders/{order_id}/returns")
def request_return(request: Request, order_id: str, payload: ReturnIn):
    user = require_user(request, ("consumer",))
    if payload.email.strip().lower() != user["email"]:
        raise HTTPException(403, "退货申请必须使用当前登录账号")
    conn = db()
    try:
        return_id = returns_service.request_return(conn, user, order_id, payload.reason, now())
        conn.commit()
        return {"data": {"id": return_id, "order_id": order_id, "status": "REQUESTED", "message": "退货申请已提交，请在售后进度中查看审核结果。"}}
    except Exception:
        conn.rollback(); raise
    finally:
        conn.close()


@app.get("/api/v1/store/returns")
def consumer_returns(request: Request):
    user = require_user(request, ("consumer",))
    conn = db()
    try:
        return {"data": returns_service.list_returns(conn, user["id"])}
    finally:
        conn.close()


@app.get("/api/v1/merchant/dashboard")
def merchant_dashboard(request: Request):
    require_user(request, ("merchant",))
    conn=db(); products=conn.execute("SELECT COUNT(*) c, COALESCE(SUM(stock),0) stock FROM products WHERE status!='DELETED'").fetchone(); orders=conn.execute("SELECT * FROM orders").fetchall(); pending=conn.execute("SELECT COUNT(*) c FROM orders WHERE status IN ('PAID','SHIPPED')").fetchone(); favorites=conn.execute("SELECT COUNT(DISTINCT user_id) c FROM favorites").fetchone(); conn.close()
    sales_by_currency={code: 0 for code in CURRENCY_MINOR_UNITS}
    for order in orders:
        if order["status"] != "REFUNDED":
            sales_by_currency[order["currency"]] += order["total"]
    sales_cny=sum(to_cny_minor(order["total"], order["currency"]) for order in orders if order["status"] != "REFUNDED")
    return {"data":{"products":products["c"],"stock":products["stock"],"orders":len(orders),"sales":sales_cny,"sales_by_currency":sales_by_currency,"pending":pending["c"],"favorite_users":favorites["c"],"currency":"CNY"}}

@app.get("/api/v1/merchant/products")
def merchant_products(request: Request, status: str = "", q: str = "", category: str = ""):
    require_user(request, ("merchant",))
    if status and status not in {"ACTIVE", "DRAFT", "DELETED"}:
        raise HTTPException(400, "不支持的商品状态")
    conn = db()
    clauses, args = [], []
    if status:
        clauses.append("status=?"); args.append(status)
    else:
        clauses.append("status!='DELETED'")
    if category:
        clauses.append("(category=? OR category LIKE ?)"); args.extend((category, category + " / %"))
    if q.strip():
        clauses.append("(lower(title) LIKE ? OR lower(description) LIKE ?)")
        term = f"%{q.strip().lower()}%"; args.extend([term, term])
    rows = conn.execute(f"SELECT * FROM products WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC, id DESC", args).fetchall()
    counts = {row["status"]: row["count"] for row in conn.execute("SELECT status, COUNT(*) count FROM products GROUP BY status").fetchall()}
    favorite_counts = {row["product_id"]: row["count"] for row in conn.execute("SELECT product_id, COUNT(*) count FROM favorites GROUP BY product_id")}
    conn.close()
    return {"data": [{**product_dict(row), "favorite_users": favorite_counts.get(row["id"], 0)} for row in rows], "meta": {"total": len(rows), "counts": {key: counts.get(key, 0) for key in ("ACTIVE", "DRAFT", "DELETED")}}}


@app.post("/api/v1/merchant/products")
def create_merchant_product(request: Request, payload: ProductCreate):
    require_user(request, ("merchant",))
    conn = db()
    try:
        row = create_catalog_product(conn, payload, now())
        conn.commit()
        return {"data": product_dict(row)}
    except ValueError as error:
        conn.rollback(); raise HTTPException(422, str(error))
    except Exception:
        conn.rollback(); raise
    finally:
        conn.close()


@app.get("/api/v1/merchant/products/{product_id}")
def merchant_product_detail(request: Request, product_id: int):
    require_user(request, ("merchant",))
    conn = db(); row = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone(); conn.close()
    if not row: raise HTTPException(404, "商品不存在")
    return {"data": product_dict(row)}


@app.patch("/api/v1/merchant/products/{product_id}")
def update_merchant_product(request: Request, product_id: int, payload: ProductUpdate):
    require_user(request, ("merchant",))
    conn = db()
    try:
        row = update_catalog_product(conn, product_id, payload, now())
        conn.commit()
        return {"data": product_dict(row)}
    except KeyError as error:
        conn.rollback(); raise HTTPException(404, str(error))
    except RuntimeError as error:
        conn.rollback(); raise HTTPException(409, str(error))
    except ValueError as error:
        conn.rollback(); raise HTTPException(409, str(error))
    finally:
        conn.close()


@app.patch("/api/v1/merchant/products/{product_id}/status")
def update_merchant_product_status(request: Request, product_id: int, payload: ProductStatusIn):
    require_user(request, ("merchant",))
    if payload.status not in {"ACTIVE", "DRAFT", "DELETED"}:
        raise HTTPException(422, "状态只能是 ACTIVE、DRAFT 或 DELETED")
    conn = db()
    try:
        row = set_catalog_status(conn, product_id, payload.expected_version, payload.status, now())
        conn.commit()
        return {"data": product_dict(row)}
    except KeyError as error:
        conn.rollback(); raise HTTPException(404, str(error))
    except RuntimeError as error:
        conn.rollback(); raise HTTPException(409, str(error))
    except ValueError as error:
        conn.rollback(); raise HTTPException(409, str(error))
    finally:
        conn.close()


@app.post("/api/v1/merchant/products/{product_id}/restore")
def restore_merchant_product(request: Request, product_id: int, payload: ProductStatusIn):
    payload.status = "DRAFT"
    return update_merchant_product_status(request, product_id, payload)


@app.delete("/api/v1/merchant/products/{product_id}")
def delete_merchant_product(request: Request, product_id: int, expected_version: int = Query(..., gt=0)):
    return update_merchant_product_status(request, product_id, ProductStatusIn(expected_version=expected_version, status="DELETED"))

@app.post("/api/v1/merchant/listing-drafts/generate")
def generate_listing(request: Request, payload: ListingIn):
    user = require_user(request, ("merchant",))
    with observability.agent_run("product_listing", user_id=user["id"], input={"title": payload.title, "description": payload.description}) as span:
        result = create_listing_draft(user, payload)
        observability.finish_agent(span, result["data"])
        return result


def create_listing_draft(user, payload):
    usage = {}
    product, source = listing_content(payload, usage)
    did = "DRAFT-" + uuid.uuid4().hex[:8].upper()
    created = now()
    conn = db()
    try:
        conn.execute("""INSERT INTO listing_drafts(id,user_id,title,description,translations,description_translations,tags,price_cny,category,stock,images,status,created_at,updated_at,generation_source)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (did, user["id"], product.title, product.description, json.dumps(product.translations, ensure_ascii=False),
                      json.dumps(product.description_translations, ensure_ascii=False), json.dumps(product.tags, ensure_ascii=False),
                      product.price_cny, product.category, product.stock, json.dumps(product.images, ensure_ascii=False),
                      "PENDING_REVIEW", created, created, source))
        conn.commit()
    finally:
        conn.close()
    run_id = log_agent_run("product_listing", payload.title, json.dumps(product.model_dump(), ensure_ascii=False),
                           ["生成中英日商品资料", "校验文案字段", "保存待审核草稿"], user_id=user["id"], usage=usage, strategy=source)
    return {"data": {**product.model_dump(), "id": did, "generation_source": source, "run_id": run_id,
                     "quality_checks": ["价格与库存保留人工填写", "中英日文案需人工审核"] if source == "qwen" else ["本地基础文案，翻译待人工补全与审核"],
                     "status": "PENDING_REVIEW", "created_at": created, "updated_at": created}}

@app.get("/api/v1/merchant/listing-drafts")
def list_listing_drafts(request: Request):
    user = require_user(request, ("merchant",))
    conn = db()
    try:
        rows = conn.execute(
            "SELECT id,title,description,translations,description_translations,tags,price_cny,category,stock,images,status,created_at,updated_at,generation_source "
            "FROM listing_drafts WHERE user_id=? ORDER BY updated_at DESC, rowid DESC",
            (user["id"],),
        ).fetchall()
        return {"data": [{**dict(row), "translations": json.loads(row["translations"] or "{}"), "description_translations": json.loads(row["description_translations"]), "tags": json.loads(row["tags"]), "images": json.loads(row["images"] or "[]")} for row in rows]}
    finally:
        conn.close()

@app.post("/api/v1/merchant/listing-drafts/{draft_id}/approve")
def approve_listing(request: Request, draft_id: str, copy: ListingCopyIn | None = None):
    user = require_user(request, ("merchant",))
    conn=db()
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError:
        conn.close(); raise HTTPException(409, "草稿正在被其他审核操作处理")
    row=conn.execute("SELECT * FROM listing_drafts WHERE id=? AND user_id=?",(draft_id,user["id"])).fetchone()
    if not row: conn.rollback(); conn.close(); raise HTTPException(404,"草稿不存在")
    if row["status"] != "PENDING_REVIEW": conn.rollback(); conn.close(); raise HTTPException(409,"草稿已处理")
    created=now()
    try:
        payload = ProductCreate(title=row["title"], description=copy.description if copy else row["description"], category=row["category"], price_cny=row["price_cny"], stock=row["stock"], tags=json.loads(row["tags"]) or [row["category"]], translations=copy.translations if copy else json.loads(row["translations"]), description_translations=copy.description_translations if copy else json.loads(row["description_translations"]), images=json.loads(row["images"] or "[]"), status="ACTIVE")
        create_catalog_product(conn, payload, created)
        conn.execute("UPDATE listing_drafts SET status='APPROVED',description=?,translations=?,description_translations=?,updated_at=? WHERE id=?",
                     (payload.description, json.dumps(payload.translations, ensure_ascii=False), json.dumps(payload.description_translations, ensure_ascii=False), created, draft_id))
        conn.commit()
    except ValueError as error:
        conn.rollback(); conn.close(); raise HTTPException(422, str(error))
    except Exception:
        conn.rollback(); conn.close(); raise
    conn.close(); return {"data":{"id":draft_id,"status":"APPROVED"}}

@app.get("/api/v1/merchant/orders")
def merchant_orders(request: Request):
    require_user(request, ("merchant",))
    conn = db()
    try:
        rows = conn.execute("""SELECT o.*,s.carrier,s.tracking_number,s.updated_at AS shipment_updated_at
            FROM orders o LEFT JOIN shipment_info s ON s.order_id=o.id
            ORDER BY o.created_at DESC""").fetchall()
        return {"data": [{**dict(row), "items": json.loads(row["items"]), "shipment": {
            "carrier": row["carrier"] or "", "tracking_number": row["tracking_number"] or "",
            "updated_at": row["shipment_updated_at"]
        }} for row in rows]}
    finally:
        conn.close()


@app.get("/api/v1/merchant/orders/{order_id}")
def merchant_order_detail(request: Request, order_id: str):
    require_user(request, ("merchant",))
    conn = db()
    try:
        order = conn.execute("""SELECT o.*,s.carrier,s.tracking_number,s.updated_at AS shipment_updated_at
            FROM orders o LEFT JOIN shipment_info s ON s.order_id=o.id WHERE o.id=?""", (order_id,)).fetchone()
        if not order:
            raise HTTPException(404, "订单不存在")
        events = conn.execute("SELECT id,status,title,detail,created_at FROM shipment_events WHERE order_id=? ORDER BY id", (order_id,)).fetchall()
        result = {**dict(order), "items": json.loads(order["items"]), "shipment": {
            "carrier": order["carrier"] or "", "tracking_number": order["tracking_number"] or "",
            "updated_at": order["shipment_updated_at"]
        }, "timeline": [dict(event) for event in events]}
        return {"data": result}
    finally:
        conn.close()


@app.patch("/api/v1/merchant/orders/{order_id}/shipment")
def update_shipment_info(request: Request, order_id: str, payload: ShipmentUpdateIn):
    require_user(request, ("merchant",))
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        order = conn.execute("SELECT id,status FROM orders WHERE id=?", (order_id,)).fetchone()
        if not order:
            raise HTTPException(404, "订单不存在")
        if order["status"] in {"COMPLETED", "REFUNDED"}:
            raise HTTPException(409, "订单到达目的地后不能修改物流信息")
        current = conn.execute("SELECT carrier,tracking_number FROM shipment_info WHERE order_id=?", (order_id,)).fetchone()
        carrier = payload.carrier if payload.carrier is not None else (current["carrier"] if current else "")
        tracking_number = payload.tracking_number if payload.tracking_number is not None else (current["tracking_number"] if current else "")
        if order["status"] == "SHIPPED" and not (carrier and tracking_number):
            raise HTTPException(422, "订单已发货，物流公司和物流单号不能为空")
        timestamp = now()
        conn.execute("""INSERT INTO shipment_info(order_id,carrier,tracking_number,updated_at)
            VALUES(?,?,?,?) ON CONFLICT(order_id) DO UPDATE SET carrier=excluded.carrier,
            tracking_number=excluded.tracking_number,updated_at=excluded.updated_at""",
            (order_id, carrier, tracking_number, timestamp))
        conn.commit()
        return {"data": {"order_id": order_id, "carrier": carrier,
                          "tracking_number": tracking_number, "updated_at": timestamp}}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def store_shipment_for_dispatch(conn, order_id: str, carrier: Optional[str], tracking_number: Optional[str], timestamp: str):
    """Dispatch needs a carrier and tracking number; missing values fall back to saved shipment info."""
    current = conn.execute("SELECT carrier,tracking_number FROM shipment_info WHERE order_id=?", (order_id,)).fetchone()
    carrier = carrier or (current["carrier"] if current else "")
    tracking_number = tracking_number or (current["tracking_number"] if current else "")
    if not (carrier and tracking_number):
        raise HTTPException(422, "标记发货需填写物流公司和物流单号")
    conn.execute("""INSERT INTO shipment_info(order_id,carrier,tracking_number,updated_at)
        VALUES(?,?,?,?) ON CONFLICT(order_id) DO UPDATE SET carrier=excluded.carrier,
        tracking_number=excluded.tracking_number,updated_at=excluded.updated_at""",
        (order_id, carrier, tracking_number, timestamp))


@app.patch("/api/v1/merchant/orders/{order_id}/status")
def update_order_status(request: Request, order_id: str, payload: StatusIn):
    require_user(request, ("merchant",))
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status FROM orders WHERE id=?", (order_id,)).fetchone()
        if not row:
            raise HTTPException(404, "订单不存在")
        if conn.execute("SELECT 1 FROM returns WHERE order_id=? AND status IN ('REQUESTED','APPROVED')", (order_id,)).fetchone():
            raise HTTPException(409, "订单售后处理中，请先完成退货审核或退款")
        allowed = {"PAID": "SHIPPED", "SHIPPED": "COMPLETED"}
        if allowed.get(row["status"]) != payload.status:
            raise HTTPException(409, f"订单不能从 {row['status']} 变更为 {payload.status}")
        timestamp = now()
        if payload.status == "SHIPPED":
            store_shipment_for_dispatch(conn, order_id, payload.carrier, payload.tracking_number, timestamp)
        previous = conn.execute("SELECT created_at FROM shipment_events WHERE order_id=? ORDER BY id DESC LIMIT 1", (order_id,)).fetchone()
        if previous and event_datetime(timestamp) <= event_datetime(previous["created_at"]):
            timestamp = (event_datetime(previous["created_at"]) + timedelta(seconds=1)).isoformat(timespec="seconds")
        titles = {"SHIPPED": (f"已发货：{SHIP_FROM_ADDRESS}", "商家已将包裹交给物流，预计 5–8 天送达。"), "COMPLETED": ("已完成", "物流显示包裹已送达。")}
        conn.execute("UPDATE orders SET status=?,updated_at=? WHERE id=?", (payload.status, timestamp, order_id))
        returns_service.event(conn, order_id, payload.status, *titles[payload.status], timestamp)
        conn.commit()
        return {"data": {"id": order_id, "status": payload.status}}
    except Exception:
        conn.rollback(); raise
    finally:
        conn.close()


@app.post("/api/v1/merchant/orders/{order_id}/shipment-events")
def add_shipment_event(request: Request, order_id: str, payload: ShipmentEventIn):
    """Merchant-controlled checkpoints; every checkpoint is visible to the buyer."""
    require_user(request, ("merchant",))
    location = payload.location.strip()
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        order = conn.execute("SELECT status FROM orders WHERE id=?", (order_id,)).fetchone()
        if not order:
            raise HTTPException(404, "订单不存在")
        current = order["status"]
        if conn.execute("SELECT 1 FROM returns WHERE order_id=? AND status IN ('REQUESTED','APPROVED')", (order_id,)).fetchone():
            raise HTTPException(409, "订单售后处理中，请先完成退货审核或退款")
        if current in {"COMPLETED", "REFUNDED"}:
            raise HTTPException(409, "已完成或已退款订单不能继续推进物流")
        if payload.status == "COMPLETED" and current != "SHIPPED":
            raise HTTPException(409, "订单必须先进入运输中才能确认送达")
        if current == "PAID":
            store_shipment_for_dispatch(conn, order_id, None, None, now())
        timestamp = parse_event_time(payload.occurred_at)
        previous = conn.execute("SELECT created_at FROM shipment_events WHERE order_id=? ORDER BY id DESC LIMIT 1", (order_id,)).fetchone()
        if previous and event_datetime(timestamp) <= event_datetime(previous["created_at"]):
            if payload.occurred_at is None:
                timestamp = (event_datetime(previous["created_at"]) + timedelta(seconds=1)).isoformat(timespec="seconds")
            else:
                raise HTTPException(409, "物流节点时间必须晚于上一节点")
        next_status = "SHIPPED" if payload.status == "SHIPPED" else "COMPLETED"
        title = f"已到达：{location}" if payload.status == "SHIPPED" else f"已送达：{location}"
        detail = payload.detail.strip() or ("商家确认包裹已到达该物流节点。" if payload.status == "SHIPPED" else "商家确认包裹已送达收货地址。")
        conn.execute("UPDATE orders SET status=?,updated_at=? WHERE id=?", (next_status, now(), order_id))
        event_id = conn.execute("INSERT INTO shipment_events(order_id,status,title,detail,created_at) VALUES(?,?,?,?,?)", (order_id, next_status, title, detail, timestamp)).lastrowid
        conn.commit()
        return {"data": {"id": event_id, "order_id": order_id, "status": next_status, "location": location, "title": title, "detail": detail, "created_at": timestamp}}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@app.patch("/api/v1/merchant/orders/{order_id}/shipment-events/{event_id}")
def update_shipment_event(request: Request, order_id: str, event_id: int, payload: ShipmentEventUpdateIn):
    """Edit a checkpoint before delivery; event times must remain strictly ordered."""
    require_user(request, ("merchant",))
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        order = conn.execute("SELECT status FROM orders WHERE id=?", (order_id,)).fetchone()
        if not order:
            raise HTTPException(404, "订单不存在")
        if order["status"] in {"COMPLETED", "REFUNDED"}:
            raise HTTPException(409, "订单到达目的地后不能编辑物流和时间")
        if conn.execute("SELECT 1 FROM returns WHERE order_id=? AND status IN ('REQUESTED','APPROVED')", (order_id,)).fetchone():
            raise HTTPException(409, "订单售后处理中，请先完成退货审核或退款")
        event = conn.execute("SELECT id,status,title,detail,created_at FROM shipment_events WHERE id=? AND order_id=?", (event_id, order_id)).fetchone()
        if not event:
            raise HTTPException(404, "物流节点不存在")
        if event["status"] == "PAID":
            raise HTTPException(409, "付款节点不能编辑")
        prefix, _, current_location = event["title"].partition("：")
        location = payload.location if payload.location is not None else current_location
        occurred_at = parse_event_time(payload.occurred_at) if payload.occurred_at is not None else event["created_at"]
        previous = conn.execute("SELECT created_at FROM shipment_events WHERE order_id=? AND id<? ORDER BY id DESC LIMIT 1", (order_id, event_id)).fetchone()
        following = conn.execute("SELECT created_at FROM shipment_events WHERE order_id=? AND id>? ORDER BY id LIMIT 1", (order_id, event_id)).fetchone()
        value = event_datetime(occurred_at)
        if previous and value <= event_datetime(previous["created_at"]):
            raise HTTPException(409, "物流节点时间必须晚于上一节点")
        if following and value >= event_datetime(following["created_at"]):
            raise HTTPException(409, "物流节点时间必须早于下一节点")
        title = f"{prefix}：{location}" if location else prefix
        detail = payload.detail if payload.detail is not None else event["detail"]
        conn.execute("UPDATE shipment_events SET title=?,detail=?,created_at=? WHERE id=? AND order_id=?", (title, detail, occurred_at, event_id, order_id))
        conn.commit()
        return {"data": {"id": event_id, "order_id": order_id, "status": event["status"], "location": location,
                          "title": title, "detail": detail, "created_at": occurred_at}}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

@app.get("/api/v1/merchant/analytics/overview")
def analytics(request: Request):
    require_user(request, ("merchant",))
    conn=db(); regions=[]
    for code, info in REGIONS.items():
        rows=conn.execute("SELECT total,currency,status FROM orders WHERE region=?",(code,)).fetchall(); events=conn.execute("SELECT COUNT(*) c FROM events WHERE region=? AND event_type='view'",(code,)).fetchone(); sales_cny=sum(to_cny_minor(row["total"], row["currency"]) for row in rows if row["status"] != "REFUNDED"); regions.append({"region":code,"name":info["name"],"orders":len(rows),"sales":sales_cny,"views":events["c"],"conversion":round(len(rows)/events["c"]*100,1) if events["c"] else 0})
    conn.close(); return {"data":{"regions":regions,"funnel":[{"name":"浏览","value":sum(r["views"] for r in regions)},{"name":"下单","value":sum(r["orders"] for r in regions)}]}}

@app.get("/api/v1/merchant/agent-runs")
def merchant_agent_runs(request: Request, limit: int = Query(default=10, ge=1, le=50)):
    require_user(request, ("merchant",))
    conn=db(); rows=conn.execute("SELECT id,agent_type,trace,confidence,usage,created_at,latency_ms,strategy FROM agent_runs ORDER BY created_at DESC,rowid DESC LIMIT ?",(limit,)).fetchall(); conn.close()
    return {"data":[{**dict(row),"trace":json.loads(row["trace"]), "usage":json.loads(row["usage"]) if row["usage"] else None} for row in rows]}


@app.get("/api/v1/merchant/agent-runs/{run_id}")
def merchant_agent_run_detail(request: Request, run_id: str):
    user = require_user(request, ("merchant",))
    conn = db()
    try:
        row = conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise HTTPException(404, "运行记录不存在")
        data = {key: row[key] for key in ("id", "agent_type", "confidence", "created_at", "latency_ms", "strategy")}
        data.update(trace=json.loads(row["trace"]), usage=json.loads(row["usage"]) if row["usage"] else None,
                    content_visible=row["user_id"] == user["id"])
        if data["content_visible"]:
            data.update(input_text=row["input_text"], output_text=row["output_text"], langfuse_trace_id=row["langfuse_trace_id"])
        return {"data": data}
    finally:
        conn.close()


@app.get("/api/v1/merchant/analytics/recommendations")
def recommendation_analytics(request: Request):
    require_user(request, ("merchant",))
    conn = db()
    try:
        sample = conn.execute(
            "SELECT COUNT(*) AS samples, COUNT(DISTINCT user_id) AS users FROM events WHERE event_type IN ('view','cart_add','favorite','purchase')"
        ).fetchone()
        products = conn.execute(
            "SELECT COUNT(DISTINCT product_id) AS count FROM events WHERE product_id IS NOT NULL AND event_type IN ('view','cart_add','favorite','purchase')"
        ).fetchone()
        adds = conn.execute("SELECT COUNT(*) AS count FROM events WHERE event_type='cart_add'").fetchone()
        purchases = conn.execute("SELECT COUNT(*) AS count FROM events WHERE event_type='purchase'").fetchone()
        return {"data": {
            "strategy": "personalized_implicit_feedback + regional_cold_start",
            "users": sample["users"],
            "products": products["count"],
            "samples": sample["samples"],
            "cart_adds": adds["count"],
            "purchases": purchases["count"],
            "cart_add_share": round(adds["count"] / sample["samples"] * 100, 2) if sample["samples"] else 0,
            "purchase_share": round(purchases["count"] / sample["samples"] * 100, 2) if sample["samples"] else 0,
            "cart_add_rate": round(adds["count"] / sample["samples"] * 100, 2) if sample["samples"] else 0,
            "purchase_rate": round(purchases["count"] / sample["samples"] * 100, 2) if sample["samples"] else 0,
        }}
    finally:
        conn.close()


@app.get("/api/v1/merchant/analytics/agents")
def agent_analytics(request: Request):
    require_user(request, ("merchant",))
    conn = db()
    try:
        totals = conn.execute(
            "SELECT COUNT(*) AS total, SUM(agent_type='shopping_guide') AS shopping_guide, SUM(agent_type='customer_service') AS customer_service, COALESCE(AVG(confidence),0) AS avg_confidence FROM agent_runs"
        ).fetchone()
        feedback = conn.execute(
            "SELECT COUNT(*) AS count, COALESCE(AVG(score),0) AS avg_score, COALESCE(AVG(helpful),0) AS helpful_rate FROM agent_feedback"
        ).fetchone()
        recent = conn.execute(
            """SELECT r.id, r.agent_type, r.confidence, r.created_at, f.score, f.helpful
               FROM agent_runs r LEFT JOIN agent_feedback f ON f.run_id=r.id
               ORDER BY r.created_at DESC LIMIT 10"""
        ).fetchall()
        monitoring = conn.execute("""
            SELECT COUNT(latency_ms) AS timed_runs, AVG(latency_ms) AS avg_latency_ms,
                   SUM(strategy='local_fallback') AS fallback_count,
                   SUM(json_extract(usage,'$.source')='unavailable') AS model_failures,
                   SUM(json_extract(usage,'$.model') IS NOT NULL) AS model_calls,
                   SUM(json_extract(usage,'$.total_tokens')) AS reported_total_tokens,
                   SUM(usage IS NULL OR json_extract(usage,'$.total_tokens') IS NULL) AS unknown_usage_runs
            FROM agent_runs
        """).fetchone()
        p95 = None
        if monitoring["timed_runs"]:
            p95 = conn.execute("SELECT latency_ms FROM agent_runs WHERE latency_ms IS NOT NULL ORDER BY latency_ms LIMIT 1 OFFSET ?",
                               ((monitoring["timed_runs"] * 95 + 99) // 100 - 1,)).fetchone()[0]
        return {"data": {
            "total": totals["total"],
            "shopping_guide": totals["shopping_guide"] or 0,
            "customer_service": totals["customer_service"] or 0,
            "avg_confidence": round(totals["avg_confidence"], 4),
            "feedback_count": feedback["count"],
            "avg_score": round(feedback["avg_score"], 2),
            "helpful_rate": round(feedback["helpful_rate"] * 100, 2),
            "monitoring": {
                **dict(monitoring), "avg_latency_ms": round(monitoring["avg_latency_ms"], 2) if monitoring["avg_latency_ms"] is not None else None,
                "p95_latency_ms": p95,
                "fallback_count": monitoring["fallback_count"] or 0,
                "model_calls": monitoring["model_calls"] or 0,
                "model_failures": monitoring["model_failures"] or 0,
            },
            "langfuse": observability.status(),
            "lifecycle": langfuse_ops.lifecycle_overview(conn)["pillars"],
            "recent": [dict(row) for row in recent],
        }}
    finally:
        conn.close()


@app.get("/api/v1/merchant/langfuse/overview")
def merchant_langfuse_overview(request: Request):
    require_user(request, ("merchant",))
    conn = db()
    try:
        return {"data": langfuse_ops.lifecycle_overview(conn)}
    finally:
        conn.close()


@app.post("/api/v1/merchant/langfuse/prompts/sync")
def merchant_langfuse_sync_prompts(request: Request):
    require_user(request, ("merchant",))
    try:
        synced = observability.sync_prompts(include_variants=True)
    except Exception as exc:
        raise HTTPException(502, f"Langfuse 提示词同步失败：{type(exc).__name__}")
    return {"data": {"prompts": synced, "langfuse": observability.status()}}


@app.post("/api/v1/merchant/langfuse/prompts/{prompt_key}/promote")
def merchant_langfuse_promote_prompt(request: Request, prompt_key: str, payload: PromptPromoteIn):
    user = require_user(request, ("merchant",))
    conn = db()
    try:
        result = langfuse_ops.deploy_prompt(
            conn,
            prompt_key,
            source_label=payload.source_label,
            version=payload.version,
            experiment_id=payload.experiment_id,
            min_pass_rate=payload.min_pass_rate,
            deployed_by=user["id"],
        )
        return {"data": result}
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    finally:
        conn.close()


@app.get("/api/v1/merchant/langfuse/datasets")
def merchant_langfuse_datasets(request: Request):
    require_user(request, ("merchant",))
    conn = db()
    try:
        return {"data": langfuse_ops.list_datasets(conn)}
    finally:
        conn.close()


@app.post("/api/v1/merchant/langfuse/datasets/sync")
def merchant_langfuse_sync_datasets(request: Request, payload: DatasetSyncIn = DatasetSyncIn()):
    require_user(request, ("merchant",))
    conn = db()
    try:
        result = langfuse_ops.sync_datasets(conn, include_full_shopping=payload.include_full_shopping)
        return {"data": {"datasets": result}}
    finally:
        conn.close()


@app.post("/api/v1/merchant/langfuse/datasets/from-run/{run_id}")
def merchant_langfuse_curate_run(request: Request, run_id: str, payload: DatasetCurateIn = DatasetCurateIn()):
    user = require_user(request, ("merchant",))
    conn = db()
    try:
        item = langfuse_ops.curate_run_to_dataset(
            conn,
            run_id,
            dataset_name=payload.dataset_name,
            expected_note=payload.expected_note,
            actor_user_id=user["id"],
        )
        return {"data": item}
    except KeyError:
        raise HTTPException(404, "Agent 运行记录不存在")
    finally:
        conn.close()


@app.get("/api/v1/merchant/langfuse/experiments")
def merchant_langfuse_experiments(request: Request, limit: int = Query(default=20, ge=1, le=50)):
    require_user(request, ("merchant",))
    conn = db()
    try:
        return {"data": langfuse_ops.list_experiments(conn, limit=limit)}
    finally:
        conn.close()


@app.post("/api/v1/merchant/langfuse/experiments/run")
def merchant_langfuse_run_experiment(request: Request, payload: ExperimentRunIn):
    require_user(request, ("merchant",))
    conn = db()
    try:
        result = langfuse_ops.run_experiment(
            conn,
            dataset_name=payload.dataset_name,
            name=payload.name,
            prompt_label=payload.prompt_label,
            prompt_version=payload.prompt_version,
            model_variant=payload.model_variant,
            code_variant=payload.code_variant,
            use_judge=payload.use_judge,
            enqueue_failures=payload.enqueue_failures,
            limit=payload.limit,
        )
        return {"data": result}
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    finally:
        conn.close()


@app.get("/api/v1/merchant/langfuse/experiments/compare")
def merchant_langfuse_compare_experiments(request: Request, baseline_id: str, candidate_id: str):
    require_user(request, ("merchant",))
    conn = db()
    try:
        return {"data": langfuse_ops.compare_experiments(conn, baseline_id, candidate_id)}
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    finally:
        conn.close()


@app.get("/api/v1/merchant/langfuse/annotations")
def merchant_langfuse_annotations(request: Request, status: Optional[str] = None, limit: int = Query(default=30, ge=1, le=100)):
    require_user(request, ("merchant",))
    conn = db()
    try:
        return {"data": langfuse_ops.list_annotations(conn, status=status, limit=limit)}
    finally:
        conn.close()


@app.post("/api/v1/merchant/langfuse/annotations/enqueue/{run_id}")
def merchant_langfuse_enqueue_annotation(request: Request, run_id: str, payload: AnnotationEnqueueIn = AnnotationEnqueueIn()):
    user = require_user(request, ("merchant",))
    conn = db()
    try:
        run = conn.execute("SELECT id, user_id, agent_type, input_text, output_text, langfuse_trace_id FROM agent_runs WHERE id=?", (run_id,)).fetchone()
        if not run:
            raise HTTPException(404, "Agent 运行记录不存在")
        visible = run["user_id"] == user["id"] or observability.status()["capture_content"]
        item = langfuse_ops.enqueue_annotation(
            conn,
            source_type="agent_run",
            run_id=run_id,
            trace_id=run["langfuse_trace_id"],
            agent_type=run["agent_type"],
            input_summary=run["input_text"][:300] if visible else "[redacted: consumer run]",
            output_summary=run["output_text"][:300] if visible else "[redacted: consumer run]",
            reason=payload.reason,
        )
        return {"data": item}
    finally:
        conn.close()


@app.post("/api/v1/merchant/langfuse/annotations/{annotation_id}/submit")
def merchant_langfuse_submit_annotation(request: Request, annotation_id: str, payload: AnnotationSubmitIn):
    user = require_user(request, ("merchant",))
    conn = db()
    try:
        result = langfuse_ops.submit_annotation(
            conn,
            annotation_id,
            quality_score=payload.quality_score,
            verdict=payload.verdict,
            comment=payload.comment,
            reviewer_id=user["id"],
            promote_to_dataset=payload.promote_to_dataset,
        )
        return {"data": result}
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    finally:
        conn.close()

@app.get("/api/v1/merchant/returns")
def merchant_returns(request: Request):
    require_user(request, ("merchant",))
    conn = db()
    try:
        return {"data": returns_service.list_returns(conn)}
    finally:
        conn.close()


@app.patch("/api/v1/merchant/returns/{return_id}/review")
def review_return(request: Request, return_id: str, payload: ReviewIn):
    user = require_user(request, ("merchant",))
    conn = db()
    try:
        returns_service.review(conn, user["id"], return_id, payload, now())
        conn.commit()
        return {"data": next(item for item in returns_service.list_returns(conn) if item["id"] == return_id)}
    except Exception:
        conn.rollback(); raise
    finally:
        conn.close()


@app.post("/api/v1/merchant/returns/{return_id}/refund")
def refund_return(request: Request, return_id: str, payload: RefundIn):
    user = require_user(request, ("merchant",))
    conn = db()
    try:
        returns_service.refund(conn, user["id"], return_id, payload, now())
        conn.commit()
        return {"data": next(item for item in returns_service.list_returns(conn) if item["id"] == return_id)}
    except Exception:
        conn.rollback(); raise
    finally:
        conn.close()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app:app", host="0.0.0.0", port=8188, reload=False)
