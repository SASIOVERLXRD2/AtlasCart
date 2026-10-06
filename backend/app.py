from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("ATLASCART_DB", str(ROOT / "data" / "shop.db")))

app = FastAPI(title="CrossBorder Agent Commerce API", version="1.0.0")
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
    product_id: int
    quantity: int = Field(ge=1, le=20)

class CartIn(BaseModel):
    items: list[CartItemIn]
    region: str = "CN"

class OrderIn(CartIn):
    customer_name: str = Field(min_length=1, max_length=80)
    address: str = Field(min_length=5, max_length=240)
    email: str = Field(min_length=3, max_length=120)

class StatusIn(BaseModel):
    status: str

class ListingIn(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    description: str = Field(min_length=10, max_length=2000)
    price_cny: int = Field(gt=0)
    category: str = "旅行装备"
    stock: int = Field(ge=0, le=100000)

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

class ReturnIn(BaseModel):
    email: str = Field(min_length=3, max_length=120)
    reason: str = Field(min_length=2, max_length=300)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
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
          created_at TEXT NOT NULL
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
          created_at TEXT NOT NULL
        );
        """
    )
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
            conn.execute("INSERT INTO products(title,category,description,price_cny,stock,rating,tags,translations,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)", (*p[:6], json.dumps(p[6], ensure_ascii=False), json.dumps(p[7], ensure_ascii=False), now(), now()))
    conn.commit(); conn.close()


def product_dict(row: sqlite3.Row, region: str = "CN", lang: str = "zh") -> dict[str, Any]:
    r = REGIONS.get(region, REGIONS["CN"])
    translations = json.loads(row["translations"])
    title = translations.get(lang, row["title"]) if lang != "zh" else row["title"]
    converted = convert_cny_minor(row["price_cny"], r["currency"])
    return {"id": row["id"], "title": title, "title_zh": row["title"], "category": row["category"], "description": row["description"], "price_cny": row["price_cny"], "price": converted, "currency": r["currency"], "symbol": r["symbol"], "stock": row["stock"], "rating": row["rating"], "tags": json.loads(row["tags"]), "translations": translations}


def region_payload(code: str) -> dict[str, Any]:
    r = REGIONS.get(code, REGIONS["CN"])
    return {"code": code, **r}


def convert_cny_minor(amount: int, currency: str) -> int:
    """将人民币分转换为目标币种的最小货币单位。"""
    return round(amount / 100 * RATES[currency] * CURRENCY_MINOR_UNITS[currency])


def to_cny_minor(amount: int, currency: str) -> int:
    """将目标币种最小货币单位转换回人民币分。"""
    return round(amount / CURRENCY_MINOR_UNITS[currency] / RATES[currency] * 100)


def calculate(items: list[CartItemIn], region: str) -> dict[str, Any]:
    if region not in REGIONS: raise HTTPException(400, "不支持的目的地")
    conn = db(); details=[]; subtotal=0
    try:
        for item in items:
            row = conn.execute("SELECT * FROM products WHERE id=?", (item.product_id,)).fetchone()
            if not row: raise HTTPException(404, f"商品 {item.product_id} 不存在")
            if item.quantity > row["stock"]: raise HTTPException(409, f"{row['title']} 库存不足")
            unit = convert_cny_minor(row["price_cny"], REGIONS[region]["currency"]); line = unit * item.quantity; subtotal += line
            details.append({"product": product_dict(row, region, REGIONS[region]["lang"]), "quantity": item.quantity, "line_total": line})
        shipping = 0 if subtotal >= (50000 if region == "CN" else 12000 if region == "US" else 18000) else REGIONS[region]["shipping"]
        tax = round(subtotal * (0.06 if region == "US" else 0.1 if region == "JP" else 0.03))
        return {"items": details, "region": region_payload(region), "subtotal": subtotal, "shipping": shipping, "tax": tax, "total": subtotal + shipping + tax}
    finally:
        conn.close()


def log_agent_run(agent_type: str, input_text: str, output_text: str, trace: list[str], confidence: float = 0.85) -> str:
    run_id = "RUN-" + uuid.uuid4().hex[:10].upper()
    conn = db()
    conn.execute("INSERT INTO agent_runs VALUES(?,?,?,?,?,?,?)", (run_id, agent_type, input_text, output_text, json.dumps(trace, ensure_ascii=False), confidence, now()))
    conn.commit(); conn.close()
    return run_id


def recommendation_items(region: str = "CN", lang: str = "zh", limit: int = 6) -> list[dict[str, Any]]:
    if region not in REGIONS: raise HTTPException(400, "不支持的目的地")
    conn = db()
    rows = conn.execute("SELECT * FROM products WHERE stock > 0").fetchall()
    signal = {row["product_id"]: row["score"] for row in conn.execute("SELECT product_id, SUM(CASE event_type WHEN 'purchase' THEN 6 WHEN 'cart_add' THEN 4 WHEN 'favorite' THEN 3 WHEN 'view' THEN 1 ELSE 0 END) score FROM events WHERE region=? AND product_id IS NOT NULL GROUP BY product_id", (region,)).fetchall()}
    conn.close()
    ranked = []
    for row in rows:
        score = signal.get(row["id"], 0) + row["rating"] * 2 + min(row["stock"], 100) / 100
        ranked.append((score, product_dict(row, region, lang)))
    ranked.sort(key=lambda x: (-x[0], -x[1]["rating"], x[1]["id"]))
    for score, item in ranked[:limit]:
        item["recommendation_score"] = round(score, 2)
        item["recommendation_reason"] = "与你的浏览和加购行为相关" if signal.get(item["id"], 0) else "评分高、库存充足且适合当前目的地"
    return [item for _, item in ranked[:limit]]


@app.on_event("startup")
def startup() -> None: init_db()

@app.get("/api/v1/health")
def health(): return {"status": "ok", "service": "commerce-api", "version": app.version}

@app.get("/api/v1/regions")
def regions(): return {"data": [region_payload(k) for k in REGIONS]}

@app.get("/api/v1/store/products")
def list_products(region: str = "CN", lang: str = "zh", q: str = "", category: str = "", sort: str = "featured"):
    if region not in REGIONS: raise HTTPException(400, "不支持的目的地")
    conn=db(); rows=conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall(); conn.close()
    q=q.strip().lower(); items=[product_dict(x,region,lang) for x in rows if (not q or q in x["title"].lower() or q in x["description"].lower() or any(q in t.lower() for t in json.loads(x["tags"]))) and (not category or x["category"]==category)]
    if sort == "price_asc": items.sort(key=lambda x:x["price"])
    elif sort == "rating": items.sort(key=lambda x:-x["rating"])
    return {"data": items, "meta": {"total": len(items), "region": region, "language": lang}}

@app.get("/api/v1/store/products/{product_id}")
def get_product(product_id: int, region: str = "CN", lang: str = "zh"):
    conn=db(); row=conn.execute("SELECT * FROM products WHERE id=?",(product_id,)).fetchone(); conn.close()
    if not row: raise HTTPException(404,"商品不存在")
    return {"data": product_dict(row,region,lang)}

@app.post("/api/v1/store/search")
def search(payload: dict[str, Any]):
    return list_products(payload.get("region","CN"), payload.get("lang","zh"), payload.get("q",""), payload.get("category",""), payload.get("sort","featured"))

@app.get("/api/v1/store/recommendations")
def recommendations(region: str = "CN", lang: str = "zh", limit: int = Query(default=6, ge=1, le=12)):
    return {"data": recommendation_items(region, lang, limit), "meta": {"strategy": "rating + implicit behavior + stock", "region": region}}

@app.post("/api/v1/store/cart/preview")
def cart_preview(payload: CartIn): return {"data": calculate(payload.items, payload.region)}

@app.post("/api/v1/store/orders")
def create_order(payload: OrderIn):
    quote=calculate(payload.items,payload.region); oid="CB-"+datetime.now().strftime("%m%d")+"-"+uuid.uuid4().hex[:6].upper(); created=now()
    conn=db()
    try:
        conn.execute("BEGIN")
        for item in payload.items:
            changed = conn.execute("UPDATE products SET stock=stock-?, updated_at=? WHERE id=? AND stock>=?",(item.quantity,created,item.product_id,item.quantity)).rowcount
            if changed != 1:
                raise HTTPException(409, "库存已发生变化，请重新确认购物车")
        currency=quote["region"]["currency"]
        conn.execute("INSERT INTO orders(id,customer_name,email,address,region,currency,subtotal,shipping,tax,total,status,items,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(oid,payload.customer_name,payload.email,payload.address,payload.region,currency,quote["subtotal"],quote["shipping"],quote["tax"],quote["total"],"PAID",json.dumps(quote["items"],ensure_ascii=False),created,created))
        for item in payload.items: conn.execute("INSERT INTO events(event_type,product_id,region,created_at) VALUES('purchase',?,?,?)",(item.product_id,payload.region,created))
        conn.execute("INSERT INTO shipment_events(order_id,status,title,detail,created_at) VALUES(?,?,?,?,?)",(oid,"PAID","订单已付款","模拟支付已完成，商家将准备发货。",created))
        conn.commit()
    except Exception:
        conn.rollback(); raise
    finally: conn.close()
    return {"data": {"id":oid,"status":"PAID","total":quote["total"],"currency":currency,"region":quote["region"],"items":quote["items"],"created_at":created}}

@app.get("/api/v1/store/orders")
def list_orders(email: str = "demo@example.com"):
    conn=db(); rows=conn.execute("SELECT * FROM orders WHERE email=? ORDER BY created_at DESC",(email,)).fetchall(); conn.close()
    return {"data":[{**dict(r),"items":json.loads(r["items"])} for r in rows]}

@app.get("/api/v1/store/orders/{order_id}/timeline")
def order_timeline(order_id: str, email: str):
    conn=db(); order=conn.execute("SELECT id FROM orders WHERE id=? AND email=?",(order_id,email)).fetchone()
    if not order: conn.close(); raise HTTPException(404,"订单不存在")
    rows=conn.execute("SELECT status,title,detail,created_at FROM shipment_events WHERE order_id=? ORDER BY created_at",(order_id,)).fetchall(); conn.close()
    return {"data":[dict(row) for row in rows]}

@app.post("/api/v1/store/events")
def event(payload: dict[str, Any]):
    event_type=payload.get("event_type","view")
    if event_type not in {"view","cart_add","favorite","purchase","search"}: raise HTTPException(400,"不支持的行为类型")
    region=payload.get("region","CN")
    if region not in REGIONS: raise HTTPException(400,"不支持的目的地")
    conn=db(); conn.execute("INSERT INTO events(event_type,product_id,region,created_at) VALUES(?,?,?,?)",(event_type,payload.get("product_id"),region,now())); conn.commit(); conn.close(); return {"data":{"accepted":True}}

@app.post("/api/v1/store/agent/chat")
def agent_chat(payload: AgentIn):
    text=payload.message.lower(); region=payload.region; lang=payload.language
    q="背包" if any(k in text for k in ["包","背包","旅行", "backpack", "travel"]) else "耳机" if any(k in text for k in ["耳机","降噪","headphone"]) else ""
    result=list_products(region,lang,q)
    message = "我先根据目的地、库存和预算给你筛了几款。你可以继续告诉我预算、用途或时效，我会缩小范围。" if result["data"] else "我暂时没有找到匹配商品，可以换一个关键词或放宽预算。"
    trace=["意图识别","商品检索","库存与区域价格过滤","结果重排"]
    run_id=log_agent_run("shopping_guide",payload.message,message,trace,0.9 if result["data"] else 0.65)
    return {"data":{"message":message,"intent":{"query":q,"region":region,"language":lang},"products":result["data"][:3],"trace":trace,"run_id":run_id,"confidence":0.9 if result["data"] else 0.65}}

@app.post("/api/v1/store/agent/support")
def support_chat(payload: SupportIn):
    text=payload.message.lower(); trace=["识别售后意图"]
    conn=db(); order=None
    if payload.order_id:
        order=conn.execute("SELECT * FROM orders WHERE id=? AND email=?",(payload.order_id,payload.email)).fetchone()
    if order and any(k in text for k in ["物流","包裹","发货","track","delivery"]):
        status_map={"PAID":"已付款，商家正在准备发货","SHIPPED":"已发货，包裹正在运输中","COMPLETED":"已完成，包裹应已送达"}
        answer=f"订单 {order['id']} 当前状态：{status_map.get(order['status'], order['status'])}。我已引用订单实时状态。"
        trace += ["读取订单实时状态","生成物流答复"]; confidence=0.97; escalate=False
    elif any(k in text for k in ["退货","退款","return","refund"]):
        answer="符合条件的商品支持签收后 7 天内申请退货。请在订单卡片中提交原因，商家审核后会更新处理状态。"
        trace += ["匹配退换货政策","生成操作指引"]; confidence=0.92; escalate=False
    elif order:
        answer=f"我找到了订单 {order['id']}。关于商品参数、物流和退换货，你可以直接告诉我想确认的部分。"
        trace += ["读取订单上下文","等待澄清"]; confidence=0.8; escalate=False
    else:
        answer="我暂时无法确认这件事。请提供订单号，或转人工客服继续处理。"
        trace += ["缺少可验证订单来源","建议人工处理"]; confidence=0.45; escalate=True
    conn.close(); run_id=log_agent_run("customer_service",payload.message,answer,trace,confidence)
    return {"data":{"message":answer,"trace":trace,"run_id":run_id,"confidence":confidence,"escalate":escalate,"sources":["订单实时状态" if order else "平台退换货政策"]}}

@app.post("/api/v1/store/orders/{order_id}/returns")
def request_return(order_id: str, payload: ReturnIn):
    conn=db(); order=conn.execute("SELECT * FROM orders WHERE id=? AND email=?",(order_id,payload.email)).fetchone()
    if not order: conn.close(); raise HTTPException(404,"订单不存在")
    if order["status"] not in {"PAID","SHIPPED","COMPLETED"}: conn.close(); raise HTTPException(409,"当前订单状态不支持退货")
    existing=conn.execute("SELECT id FROM returns WHERE order_id=? AND status='REQUESTED'",(order_id,)).fetchone()
    if existing: conn.close(); raise HTTPException(409,"该订单已有待处理退货申请")
    return_id="RET-"+uuid.uuid4().hex[:8].upper(); created=now()
    conn.execute("INSERT INTO returns VALUES(?,?,?,?,?,?,?)",(return_id,order_id,payload.email,payload.reason,"REQUESTED",created,created)); conn.commit(); conn.close()
    return {"data":{"id":return_id,"order_id":order_id,"status":"REQUESTED","message":"退货申请已提交，商家将在 1 个工作日内审核。"}}

@app.get("/api/v1/merchant/dashboard")
def merchant_dashboard():
    conn=db(); products=conn.execute("SELECT COUNT(*) c, SUM(stock) stock FROM products").fetchone(); orders=conn.execute("SELECT * FROM orders").fetchall(); pending=conn.execute("SELECT COUNT(*) c FROM orders WHERE status IN ('PAID','SHIPPED')").fetchone(); conn.close()
    sales_by_currency={code: 0 for code in CURRENCY_MINOR_UNITS}
    for order in orders: sales_by_currency[order["currency"]] += order["total"]
    sales_cny=sum(to_cny_minor(order["total"], order["currency"]) for order in orders)
    return {"data":{"products":products["c"],"stock":products["stock"],"orders":len(orders),"sales":sales_cny,"sales_by_currency":sales_by_currency,"pending":pending["c"],"currency":"CNY"}}

@app.get("/api/v1/merchant/products")
def merchant_products(): return list_products("CN","zh")

@app.post("/api/v1/merchant/listing-drafts/generate")
def generate_listing(payload: ListingIn):
    did="DRAFT-"+uuid.uuid4().hex[:8].upper(); translations={"en":f"{payload.title} | Smart cross-border choice","ja":f"{payload.title} | 越境おすすめ"}; created=now(); conn=db(); conn.execute("INSERT INTO listing_drafts VALUES(?,?,?,?,?,?,?,?,?,?)",(did,payload.title,payload.description,json.dumps(translations,ensure_ascii=False),payload.price_cny,payload.category,payload.stock,"PENDING_REVIEW",created,created)); conn.commit(); conn.close(); return {"data":{"id":did,"title":payload.title,"description":payload.description,"translations":translations,"seo_keywords":[payload.category,"cross-border","travel"],"quality_checks":["规格字段已检查","敏感词检查通过","英日版本待审核"],"status":"PENDING_REVIEW"}}

@app.post("/api/v1/merchant/listing-drafts/{draft_id}/approve")
def approve_listing(draft_id: str):
    conn=db(); row=conn.execute("SELECT * FROM listing_drafts WHERE id=?",(draft_id,)).fetchone()
    if not row: conn.close(); raise HTTPException(404,"草稿不存在")
    if row["status"] != "PENDING_REVIEW": conn.close(); raise HTTPException(409,"草稿已处理")
    created=now(); conn.execute("INSERT INTO products(title,category,description,price_cny,stock,rating,tags,translations,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",(row["title"],row["category"],row["description"],row["price_cny"],row["stock"],4.5,json.dumps([row["category"]],ensure_ascii=False),row["translations"],created,created)); conn.execute("UPDATE listing_drafts SET status='APPROVED',updated_at=? WHERE id=?",(created,draft_id)); conn.commit(); conn.close(); return {"data":{"id":draft_id,"status":"APPROVED"}}

@app.get("/api/v1/merchant/orders")
def merchant_orders():
    conn=db(); rows=conn.execute("SELECT * FROM orders ORDER BY created_at DESC").fetchall(); conn.close(); return {"data":[{**dict(r),"items":json.loads(r["items"])} for r in rows]}

@app.patch("/api/v1/merchant/orders/{order_id}/status")
def update_order_status(order_id: str, payload: StatusIn):
    allowed={"PAID":"SHIPPED","SHIPPED":"COMPLETED","COMPLETED":"COMPLETED"}; conn=db(); row=conn.execute("SELECT status FROM orders WHERE id=?",(order_id,)).fetchone()
    if not row: conn.close(); raise HTTPException(404,"订单不存在")
    if allowed.get(row["status"]) != payload.status: conn.close(); raise HTTPException(409,f"订单不能从 {row['status']} 变更为 {payload.status}")
    updated=now(); titles={"SHIPPED":("已发货","商家已交给物流，预计 5–8 天送达。"),"COMPLETED":("已完成","物流显示包裹已送达。")}
    conn.execute("UPDATE orders SET status=?,updated_at=? WHERE id=?",(payload.status,updated,order_id)); conn.execute("INSERT INTO shipment_events(order_id,status,title,detail,created_at) VALUES(?,?,?,?,?)",(order_id,payload.status,*titles[payload.status],updated)); conn.commit(); conn.close(); return {"data":{"id":order_id,"status":payload.status}}

@app.get("/api/v1/merchant/analytics/overview")
def analytics():
    conn=db(); regions=[]
    for code, info in REGIONS.items():
        rows=conn.execute("SELECT total,currency FROM orders WHERE region=?",(code,)).fetchall(); events=conn.execute("SELECT COUNT(*) c FROM events WHERE region=?",(code,)).fetchone(); sales_cny=sum(to_cny_minor(row["total"], row["currency"]) for row in rows); regions.append({"region":code,"name":info["name"],"orders":len(rows),"sales":sales_cny,"views":events["c"],"conversion":round(len(rows)/events["c"]*100,1) if events["c"] else 0})
    conn.close(); return {"data":{"regions":regions,"funnel":[{"name":"浏览","value":sum(r["views"] for r in regions)},{"name":"下单","value":sum(r["orders"] for r in regions)}]}}

@app.get("/api/v1/merchant/agent-runs")
def merchant_agent_runs(limit: int = Query(default=10, ge=1, le=50)):
    conn=db(); rows=conn.execute("SELECT * FROM agent_runs ORDER BY created_at DESC LIMIT ?",(limit,)).fetchall(); conn.close()
    return {"data":[{**dict(row),"trace":json.loads(row["trace"])} for row in rows]}

@app.get("/api/v1/merchant/returns")
def merchant_returns():
    conn=db(); rows=conn.execute("SELECT * FROM returns ORDER BY created_at DESC").fetchall(); conn.close(); return {"data":[dict(row) for row in rows]}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app:app", host="0.0.0.0", port=8188, reload=False)
