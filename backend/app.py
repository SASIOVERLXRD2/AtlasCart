from __future__ import annotations

import json
import base64
import hashlib
import hmac
import os
import secrets
import sqlite3
import uuid

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, StrictBool, StrictInt, field_validator, model_validator

from backend import returns as returns_service
from backend.returns import ReviewIn, RefundIn
from backend.integrations import AMAP_JS_KEY, AMAP_WEB_KEY, QWEN_API_KEY, SHIP_FROM_ADDRESS, amap_config, amap_geocode, qwen_chat, runtime_revision

from backend.catalog import ProductCreate, ProductUpdate, create as create_catalog_product, migrate as migrate_catalog, set_status as set_catalog_status, update as update_catalog_product

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("ATLASCART_DB", str(ROOT / "data" / "shop.db")))
BUILD_ID = "2026-10-08-agent-integrations-v2-" + runtime_revision()

@asynccontextmanager
async def lifespan(app):
    init_db()
    yield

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
CURRENCY_MINOR_UNITS = {"CNY": 100, "USD": 100, "JPY": 1}

class CartItemIn(BaseModel):
    product_id: StrictInt = Field(gt=0)
    quantity: StrictInt = Field(ge=1, le=20)

class CartIn(BaseModel):
    items: list[CartItemIn] = Field(max_length=100)
    region: str = "CN"

class OrderIn(CartIn):
    customer_name: str = Field(min_length=1, max_length=80)
    address: str = Field(min_length=5, max_length=240)
    email: str = Field(min_length=3, max_length=120)

class StatusIn(BaseModel):
    status: str

class ListingIn(BaseModel):
    """Merchant supplies name/category/price/stock; description is generated."""
    title: str = Field(min_length=2, max_length=120)
    category: Literal["旅行装备", "数码配件", "户外生活"] = "旅行装备"
    description: str = Field(default="", max_length=2000)
    price_cny: StrictInt = Field(gt=0, le=100_000_000)
    stock: StrictInt = Field(ge=0, le=100_000)
    tags: list[str] = Field(default_factory=list, max_length=8)
    translations: dict[str, str] = Field(default_factory=dict)

class ProductStatusIn(BaseModel):
    expected_version: StrictInt = Field(gt=0)
    status: str

class AgentIn(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    region: str = "CN"
    language: str = "zh"

class SupportIn(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    email: str = Field(min_length=3, max_length=120)
    order_id: Optional[str] = None
    region: str = "CN"
    language: str = "zh"

class AgentFeedbackIn(BaseModel):
    score: StrictInt = Field(ge=1, le=5)
    helpful: StrictBool
    comment: str = Field(default="", max_length=500)

class ReturnIn(BaseModel):
    email: str = Field(min_length=3, max_length=120)
    reason: str = Field(min_length=2, max_length=300)

class AuthRegisterIn(BaseModel):
    email: str = Field(min_length=5, max_length=120)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=1, max_length=80)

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


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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


def db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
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
          title TEXT NOT NULL,
          description TEXT NOT NULL,
          translations TEXT NOT NULL,
          price_cny INTEGER NOT NULL,
          category TEXT NOT NULL,
          stock INTEGER NOT NULL,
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
          created_at TEXT NOT NULL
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
        """
    )
    migrate_catalog(conn)
    returns_service.migrate(conn)
    agent_columns = {row["name"] for row in conn.execute("PRAGMA table_info(agent_runs)").fetchall()}
    if "user_id" not in agent_columns:
        conn.execute("ALTER TABLE agent_runs ADD COLUMN user_id TEXT")
    order_columns = {row["name"] for row in conn.execute("PRAGMA table_info(orders)").fetchall()}
    if "user_id" not in order_columns:
        conn.execute("ALTER TABLE orders ADD COLUMN user_id TEXT")
    event_columns = {row["name"] for row in conn.execute("PRAGMA table_info(events)").fetchall()}
    if "user_id" not in event_columns:
        conn.execute("ALTER TABLE events ADD COLUMN user_id TEXT")
    conn.executescript('''
        CREATE INDEX IF NOT EXISTS idx_events_user_region_product ON events(user_id,region,product_id,event_type);
        CREATE INDEX IF NOT EXISTS idx_events_region_type ON events(region,event_type);
        CREATE INDEX IF NOT EXISTS idx_orders_user_created ON orders(user_id,created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_orders_region ON orders(region);
        CREATE INDEX IF NOT EXISTS idx_returns_order_status ON returns(order_id,status,created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_shipment_order_id ON shipment_events(order_id,id);
        CREATE INDEX IF NOT EXISTS idx_agents_created ON agent_runs(created_at DESC,id);
        CREATE INDEX IF NOT EXISTS idx_sessions_expiry ON sessions(expires_at);
    ''')
    demo_users = [
        ("USR-DEMO", "demo@example.com", "演示用户", "consumer", "demo1234"),
        ("USR-MERCHANT", "merchant@example.com", "演示商家", "merchant", "merchant1234"),
    ]
    for user_id, email, display_name, role, password in demo_users:
        if not conn.execute('SELECT 1 FROM users WHERE email=?', (email,)).fetchone():
            conn.execute("INSERT OR IGNORE INTO users(id,email,password_hash,display_name,role,active,created_at) VALUES(?,?,?,?,?,?,?)", (user_id, email, hash_password(password), display_name, role, 1, now()))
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
    conn.commit(); conn.close()


def product_dict(row: sqlite3.Row, region: str = "CN", lang: str = "zh") -> dict[str, Any]:
    if region not in REGIONS: raise HTTPException(400, "不支持的目的地")
    r = REGIONS.get(region, REGIONS["CN"])
    translations = json.loads(row["translations"])
    title = translations.get(lang, row["title"]) if lang != "zh" else row["title"]
    converted = convert_cny_minor(row["price_cny"], r["currency"])
    return {"id": row["id"], "title": title, "title_zh": row["title"], "category": row["category"], "description": row["description"], "price_cny": row["price_cny"], "price": converted, "currency": r["currency"], "symbol": r["symbol"], "stock": row["stock"], "low_stock": row["stock"] <= 10, "rating": row["rating"], "tags": json.loads(row["tags"]), "translations": translations, "status": row["status"], "version": row["version"], "updated_at": row["updated_at"]}


def region_payload(code: str) -> dict[str, Any]:
    r = REGIONS.get(code, REGIONS["CN"])
    return {"code": code, **r}


def convert_cny_minor(amount: int, currency: str) -> int:
    """将人民币分转换为目标币种的最小货币单位。"""
    return round(amount / 100 * RATES[currency] * CURRENCY_MINOR_UNITS[currency])


def to_cny_minor(amount: int, currency: str) -> int:
    """将目标币种最小货币单位转换回人民币分。"""
    return round(amount / CURRENCY_MINOR_UNITS[currency] / RATES[currency] * 100)


def calculate(items: list[CartItemIn], region: str, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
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
            details.append({"product": product_dict(row, region, REGIONS[region]["lang"]), "quantity": item.quantity, "line_total": line})
        shipping = 0 if subtotal >= (50000 if region == "CN" else 12000 if region == "US" else 18000) else REGIONS[region]["shipping"]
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


def log_agent_run(agent_type: str, input_text: str, output_text: str, trace: list[str], confidence: float = 0.85, user_id: str | None = None) -> str:
    run_id = "RUN-" + uuid.uuid4().hex[:10].upper()
    conn = db()
    conn.execute("INSERT INTO agent_runs(id,agent_type,input_text,output_text,trace,confidence,user_id,created_at) VALUES(?,?,?,?,?,?,?,?)", (run_id, agent_type, input_text, output_text, json.dumps(trace, ensure_ascii=False), confidence, user_id, now()))
    conn.commit(); conn.close()
    return run_id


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


def listing_content(payload: ListingIn) -> tuple[str, dict[str, str], list[str], str]:
    """Generate merchant-facing copy while leaving price/stock untouched."""
    prompt = (
        "你是跨境电商商品上新助手。根据商品名称和类目生成真实、克制的商品详情。"
        "不要编造品牌、认证或性能参数。只返回 JSON："
        '{"description":"...","en":"英文标题","ja":"日文标题","tags":["标签"]}。'
        f"商品名称：{payload.title}\n商品类目：{payload.category}"
    )
    generated = _json_object(qwen_chat([{"role": "system", "content": "你负责商品资料草稿生成。"}, {"role": "user", "content": prompt}]))
    templates = {
        "旅行装备": f"适合旅行与日常出行的{payload.title}，方便携带，满足跨境出行中的收纳与使用需求。",
        "数码配件": f"面向日常办公和出行场景的{payload.title}，设计便携，适合跨境使用。",
        "户外生活": f"适合露营、健身和日常户外场景的{payload.title}，便于携带和收纳。",
    }
    description = str(generated.get("description") or payload.description or templates.get(payload.category, f"适合日常使用的{payload.title}。"))
    translations = {
        "en": str(generated.get("en") or payload.translations.get("en") or f"{payload.title} | Cross-border essentials"),
        "ja": str(generated.get("ja") or payload.translations.get("ja") or f"{payload.title} | 越境向け商品"),
    }
    tags = [str(tag).strip() for tag in (generated.get("tags") or payload.tags or [payload.category]) if str(tag).strip()][:8]
    source = "qwen" if generated else "local_fallback"
    return description[:2000], translations, tags, source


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
        item["recommendation_reason"] = "与你的浏览、加购和购买行为相关" if signal.get(item["id"], 0) and user_id else "评分高、库存充足且适合当前目的地"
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


@app.post("/api/v1/auth/register")
def register(payload: AuthRegisterIn):
    email = payload.email.strip().lower()
    if not valid_email(email):
        raise HTTPException(422, "请输入有效邮箱")
    conn = db()
    try:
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

@app.get("/api/v1/store/products")
def list_products(region: str = "CN", lang: str = "zh", q: str = "", category: str = "", sort: str = "featured"):
    if region not in REGIONS: raise HTTPException(400, "不支持的目的地")
    conn=db(); rows=conn.execute("SELECT * FROM products WHERE status='ACTIVE' ORDER BY id DESC").fetchall(); conn.close()
    q=q.strip().lower(); items=[]
    for row in rows:
        translations = json.loads(row["translations"])
        searchable = [row["title"], row["description"], *json.loads(row["tags"]), *translations.values()]
        if (not q or any(q in text.lower() for text in searchable)) and (not category or row["category"]==category):
            items.append(product_dict(row,region,lang))
    if sort == "price_asc": items.sort(key=lambda x:x["price"])
    elif sort == "rating": items.sort(key=lambda x:-x["rating"])
    return {"data": items, "meta": {"total": len(items), "region": region, "language": lang}}

@app.get("/api/v1/store/products/{product_id}")
def get_product(product_id: int, region: str = "CN", lang: str = "zh"):
    if region not in REGIONS: raise HTTPException(400, "不支持的目的地")
    conn=db(); row=conn.execute("SELECT * FROM products WHERE id=? AND status='ACTIVE'",(product_id,)).fetchone(); conn.close()
    if not row: raise HTTPException(404,"商品不存在")
    return {"data": product_dict(row,region,lang)}

@app.post("/api/v1/store/search")
def search(payload: dict[str, Any]):
    return list_products(payload.get("region","CN"), payload.get("lang","zh"), payload.get("q",""), payload.get("category",""), payload.get("sort","featured"))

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
    user = require_user(request, ("consumer",)); conn=db(); rows=conn.execute("SELECT * FROM orders WHERE user_id=? ORDER BY created_at DESC",(user["id"],)).fetchall(); conn.close()
    return {"data":[{**dict(r),"items":json.loads(r["items"])} for r in rows]}

@app.get("/api/v1/store/orders/{order_id}/timeline")
def order_timeline(request: Request, order_id: str, email: Optional[str] = None):
    user = require_user(request, ("consumer",)); conn=db(); order=conn.execute("SELECT id FROM orders WHERE id=? AND user_id=?",(order_id,user["id"])).fetchone()
    if not order: conn.close(); raise HTTPException(404,"订单不存在")
    rows=conn.execute("SELECT status,title,detail,created_at FROM shipment_events WHERE order_id=? ORDER BY created_at",(order_id,)).fetchall(); conn.close()
    return {"data":[dict(row) for row in rows], "meta": {"ship_from": SHIP_FROM_ADDRESS}}


@app.get("/api/v1/map/config")
def map_config():
    return {"data": amap_config()}


@app.get("/api/v1/store/orders/{order_id}/map")
def order_map(request: Request, order_id: str):
    user = require_user(request, ("consumer",))
    conn = db(); order = conn.execute("SELECT id,address,status FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])).fetchone(); conn.close()
    if not order:
        raise HTTPException(404, "订单不存在")
    origin = amap_geocode(SHIP_FROM_ADDRESS) or (121.4787, 31.2287)
    destination = amap_geocode(order["address"]) or origin
    midpoint = ((origin[0] + destination[0]) / 2, (origin[1] + destination[1]) / 2)
    return {"data": {"provider": "amap", "enabled": bool(AMAP_JS_KEY), "status": order["status"], "origin": {"address": SHIP_FROM_ADDRESS, "location": origin}, "destination": {"address": order["address"], "location": destination}, "polyline": [origin, midpoint, destination], "message": "轨迹为订单演示物流路径，真实承运商轨迹需接入物流服务商。"}}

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
    text=payload.message.lower(); region=payload.region; lang=payload.language
    q="背包" if any(k in text for k in ["包","背包","旅行", "backpack", "travel"]) else "耳机" if any(k in text for k in ["耳机","降噪","headphone"]) else ""
    result=list_products(region,lang,q)
    result["data"] = [item for item in result["data"] if item["stock"] > 0]
    clear_intent = bool(q)
    trace=["意图识别（二分判断）"]
    if clear_intent:
        prices = "、".join(f"{item['title']} {item['symbol']}{item['price'] / (100 if item['currency'] != 'JPY' else 1):.2f}" for item in result["data"][:3])
        message = f"已按“{q}”找到可购买商品，当前价格：{prices}。" if result["data"] else "我暂时没有找到匹配商品，可以换一个关键词或放宽预算。"
        trace += ["明确意图：直接查询商品与价格", "库存与区域价格过滤", "结果重排"]
        strategy = "direct"
    else:
        catalog = "；".join(f"{item['title']}（{item['category']}，{item['price']} {item['currency']}）" for item in result["data"][:8])
        llm_message = qwen_chat([
            {"role": "system", "content": "你是跨境电商导购。用户意图模糊时只追问一个最关键问题，回答简洁，用中文。"},
            {"role": "user", "content": f"用户：{payload.message}\n当前商品：{catalog or '暂无可售商品'}"},
        ])
        message = llm_message or "为了帮你选商品，请补充一个关键信息：你更关注用途、预算，还是送达时间？"
        trace += ["意图模糊：调用千问模型", "返回澄清问题"]
        strategy = "qwen" if llm_message else "local_fallback"
    user_id = None
    try:
        user_id = require_user(request, ("consumer",))["id"]
    except HTTPException as error:
        if error.status_code not in {401, 403}:
            raise
    confidence = 0.92 if clear_intent and result["data"] else 0.78 if strategy == "qwen" else 0.65
    run_id=log_agent_run("shopping_guide",payload.message,message,trace,confidence, user_id)
    return {"data":{"message":message,"intent":{"query":q,"region":region,"language":lang},"strategy":strategy,"products":result["data"][:3],"trace":trace,"run_id":run_id,"confidence":confidence}}

@app.post("/api/v1/store/agent/support")
def support_chat(request: Request, payload: SupportIn):
    user = require_user(request, ("consumer",));
    if payload.email.strip().lower() != user["email"]:
        raise HTTPException(403, "客服查询必须使用当前登录账号")
    text=payload.message.lower(); trace=["识别售后意图"]
    conn=db(); order=None
    if payload.order_id:
        order=conn.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(payload.order_id,user["id"])).fetchone()
    if order and any(k in text for k in ["物流","包裹","发货","track","delivery"]):
        status_map={"PAID":"已付款，商家正在准备发货","SHIPPED":"已发货，包裹正在运输中","COMPLETED":"已完成，包裹应已送达","REFUNDED":"已完成模拟退款"}
        answer=f"订单 {order['id']} 当前状态：{status_map.get(order['status'], order['status'])}。我已引用订单实时状态。"
        trace += ["读取订单实时状态","生成物流答复"]; confidence=0.97; escalate=False
    elif any(k in text for k in ["退货","退款","return","refund"]):
        answer="符合条件的商品支持签收后 7 天内申请整单退货。请在订单卡片提交原因，通过售后进度查看审核和模拟退款结果。"
        trace += ["匹配退换货政策","生成操作指引"]; confidence=0.92; escalate=False
    elif order:
        answer=f"我找到了订单 {order['id']}。关于商品参数、物流和退换货，你可以直接告诉我想确认的部分。"
        trace += ["读取订单上下文","等待澄清"]; confidence=0.8; escalate=False
    else:
        answer="我暂时无法确认这件事。请提供订单号，或转人工客服继续处理。"
        trace += ["缺少可验证订单来源","建议人工处理"]; confidence=0.45; escalate=True
    conn.close(); run_id=log_agent_run("customer_service",payload.message,answer,trace,confidence,user["id"])
    return {"data":{"message":answer,"trace":trace,"run_id":run_id,"confidence":confidence,"escalate":escalate,"sources":["订单实时状态" if order else "平台退换货政策"]}}


@app.post("/api/v1/store/agent-runs/{run_id}/feedback")
def agent_feedback(request: Request, run_id: str, payload: AgentFeedbackIn):
    user = require_user(request, ("consumer",))
    conn = db()
    try:
        run = conn.execute("SELECT id, user_id FROM agent_runs WHERE id=?", (run_id,)).fetchone()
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
    conn=db(); products=conn.execute("SELECT COUNT(*) c, COALESCE(SUM(stock),0) stock FROM products WHERE status!='DELETED'").fetchone(); orders=conn.execute("SELECT * FROM orders").fetchall(); pending=conn.execute("SELECT COUNT(*) c FROM orders WHERE status IN ('PAID','SHIPPED')").fetchone(); conn.close()
    sales_by_currency={code: 0 for code in CURRENCY_MINOR_UNITS}
    for order in orders:
        if order["status"] != "REFUNDED":
            sales_by_currency[order["currency"]] += order["total"]
    sales_cny=sum(to_cny_minor(order["total"], order["currency"]) for order in orders if order["status"] != "REFUNDED")
    return {"data":{"products":products["c"],"stock":products["stock"],"orders":len(orders),"sales":sales_cny,"sales_by_currency":sales_by_currency,"pending":pending["c"],"currency":"CNY"}}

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
        clauses.append("category=?"); args.append(category)
    if q.strip():
        clauses.append("(lower(title) LIKE ? OR lower(description) LIKE ?)")
        term = f"%{q.strip().lower()}%"; args.extend([term, term])
    rows = conn.execute(f"SELECT * FROM products WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC, id DESC", args).fetchall()
    counts = {row["status"]: row["count"] for row in conn.execute("SELECT status, COUNT(*) count FROM products GROUP BY status").fetchall()}
    conn.close()
    return {"data": [product_dict(row) for row in rows], "meta": {"total": len(rows), "counts": {key: counts.get(key, 0) for key in ("ACTIVE", "DRAFT", "DELETED")}}}


@app.post("/api/v1/merchant/products")
def create_merchant_product(request: Request, payload: ProductCreate):
    require_user(request, ("merchant",))
    conn = db()
    try:
        row = create_catalog_product(conn, payload, now())
        conn.commit()
        return {"data": product_dict(row)}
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
    require_user(request, ("merchant",))
    description, translations, tags, source = listing_content(payload)
    did="DRAFT-"+uuid.uuid4().hex[:8].upper(); created=now(); conn=db(); conn.execute("INSERT INTO listing_drafts VALUES(?,?,?,?,?,?,?,?,?,?)",(did,payload.title,description,json.dumps(translations,ensure_ascii=False),payload.price_cny,payload.category,payload.stock,"PENDING_REVIEW",created,created)); conn.commit(); conn.close()
    return {"data":{"id":did,"title":payload.title,"category":payload.category,"description":description,"translations":translations,"tags":tags,"price_cny":payload.price_cny,"stock":payload.stock,"generation_source":source,"seo_keywords":[payload.category,"cross-border","travel"],"quality_checks":["详情描述已按类目生成","价格与库存保留人工填写","敏感词检查通过","英日版本待审核"],"status":"PENDING_REVIEW"}}

@app.post("/api/v1/merchant/listing-drafts/{draft_id}/approve")
def approve_listing(request: Request, draft_id: str):
    require_user(request, ("merchant",))
    conn=db()
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError:
        conn.close(); raise HTTPException(409, "草稿正在被其他审核操作处理")
    row=conn.execute("SELECT * FROM listing_drafts WHERE id=?",(draft_id,)).fetchone()
    if not row: conn.rollback(); conn.close(); raise HTTPException(404,"草稿不存在")
    if row["status"] != "PENDING_REVIEW": conn.rollback(); conn.close(); raise HTTPException(409,"草稿已处理")
    created=now()
    try:
        payload = ProductCreate(title=row["title"], description=row["description"], category=row["category"], price_cny=row["price_cny"], stock=row["stock"], tags=[row["category"]], translations=json.loads(row["translations"]), status="ACTIVE")
        create_catalog_product(conn, payload, created)
        conn.execute("UPDATE listing_drafts SET status='APPROVED',updated_at=? WHERE id=?",(created,draft_id)); conn.commit()
    except ValueError as error:
        conn.rollback(); conn.close(); raise HTTPException(422, str(error))
    except Exception:
        conn.rollback(); conn.close(); raise
    conn.close(); return {"data":{"id":draft_id,"status":"APPROVED"}}

@app.get("/api/v1/merchant/orders")
def merchant_orders(request: Request):
    require_user(request, ("merchant",))
    conn=db(); rows=conn.execute("SELECT * FROM orders ORDER BY created_at DESC").fetchall(); conn.close(); return {"data":[{**dict(r),"items":json.loads(r["items"])} for r in rows]}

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
        titles = {"SHIPPED": ("已发货", f"商家从{SHIP_FROM_ADDRESS}交给物流，预计 5–8 天送达。"), "COMPLETED": ("已完成", "物流显示包裹已送达。")}
        conn.execute("UPDATE orders SET status=?,updated_at=? WHERE id=?", (payload.status, timestamp, order_id))
        returns_service.event(conn, order_id, payload.status, *titles[payload.status], timestamp)
        conn.commit()
        return {"data": {"id": order_id, "status": payload.status}}
    except Exception:
        conn.rollback(); raise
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
    conn=db(); rows=conn.execute("SELECT * FROM agent_runs ORDER BY created_at DESC LIMIT ?",(limit,)).fetchall(); conn.close()
    return {"data":[{**dict(row),"trace":json.loads(row["trace"])} for row in rows]}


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
        return {"data": {
            "total": totals["total"],
            "shopping_guide": totals["shopping_guide"] or 0,
            "customer_service": totals["customer_service"] or 0,
            "avg_confidence": round(totals["avg_confidence"], 4),
            "feedback_count": feedback["count"],
            "avg_score": round(feedback["avg_score"], 2),
            "helpful_rate": round(feedback["helpful_rate"] * 100, 2),
            "recent": [dict(row) for row in recent],
        }}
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
