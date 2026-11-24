"""Append demo products once, without rewriting merchant edits or stock."""
import json

from backend.catalog import CATEGORY_TREE, ProductCreate, create


# Two additional products for every top-level department, with real translations.
EXTRA_PRODUCTS = {
    "女装": [("棉质日常连衣裙", "Cotton Everyday Dress", "コットンワンピース", 15900), ("宽松长袖衬衫", "Relaxed Long Sleeve Shirt", "ゆったり長袖シャツ", 11900)],
    "男装": [("纯棉圆领T恤", "Cotton Crew Neck T-shirt", "コットンクルーネックTシャツ", 7900), ("休闲直筒长裤", "Casual Straight Leg Trousers", "カジュアルストレートパンツ", 16900)],
    "鞋靴": [("轻便日常运动鞋", "Lightweight Everyday Sneakers", "軽量スニーカー", 22900), ("简约帆布休闲鞋", "Canvas Casual Shoes", "キャンバスシューズ", 13900)],
    "箱包": [("通勤分层双肩包", "Commuter Backpack", "通勤バックパック", 18900), ("小号日常斜挎包", "Everyday Crossbody Bag", "ミニショルダーバッグ", 9900)],
    "美妆个护": [("旅行化妆刷收纳套装", "Travel Makeup Brush Set", "旅行用メイクブラシセット", 8900), ("日常洗护分装瓶", "Refillable Toiletry Bottles", "詰め替えボトルセット", 3900)],
    "手机数码": [("便携蓝牙音箱", "Portable Bluetooth Speaker", "ポータブルBluetoothスピーカー", 19900), ("桌面手机支架", "Desktop Phone Stand", "卓上スマートフォンスタンド", 4900)],
    "家用电器": [("小型电热水壶", "Compact Electric Kettle", "コンパクト電気ケトル", 15900), ("桌面循环风扇", "Desk Circulation Fan", "卓上サーキュレーター", 12900)],
    "家居家装": [("棉麻抱枕套", "Cotton Linen Cushion Cover", "綿麻クッションカバー", 4900), ("桌面分格收纳盒", "Desktop Storage Organizer", "卓上収納ボックス", 5900)],
    "食品生鲜": [("原味混合坚果", "Plain Mixed Nuts", "ミックスナッツ", 6900), ("挂耳咖啡组合装", "Drip Coffee Assortment", "ドリップコーヒーセット", 5900)],
    "母婴用品": [("婴儿硅胶围兜", "Silicone Baby Bib", "ベビーシリコンビブ", 4900), ("儿童洗浴玩具套装", "Children's Bath Toy Set", "お風呂おもちゃセット", 5900)],
    "运动户外": [("基础训练瑜伽垫", "Exercise Yoga Mat", "トレーニングヨガマット", 9900), ("户外运动水壶", "Outdoor Sports Bottle", "スポーツウォーターボトル", 7900)],
    "旅行装备": [("旅行分装收纳袋", "Travel Packing Pouches", "旅行用仕分けポーチ", 6900), ("便携旅行颈枕", "Travel Neck Pillow", "トラベルネックピロー", 8900)],
    "数码配件": [("编织USB-C数据线", "Braided USB-C Cable", "編み込みUSB-Cケーブル", 4900), ("折叠平板支架", "Folding Tablet Stand", "折りたたみタブレットスタンド", 7900)],
    "户外生活": [("折叠野餐垫", "Folding Picnic Mat", "折りたたみピクニックマット", 8900), ("露营便携餐具套装", "Camping Cutlery Set", "キャンプカトラリーセット", 6900)],
    "图书文娱": [("旅行手账笔记本", "Travel Journal Notebook", "トラベルノート", 3900), ("家庭益智桌游", "Family Board Game", "ファミリーボードゲーム", 8900)],
    "汽车用品": [("车载后座收纳袋", "Car Backseat Organizer", "車用シートバック収納", 7900), ("车载手机支架", "Car Phone Mount", "車載スマートフォンホルダー", 5900)],
    "电脑办公": [("静音无线鼠标", "Quiet Wireless Mouse", "静音ワイヤレスマウス", 9900), ("桌面文件整理架", "Desktop File Organizer", "卓上ファイルラック", 6900)],
    "珠宝配饰": [("简约几何耳饰", "Geometric Earrings", "ジオメトリックイヤリング", 5900), ("日常编织手链", "Woven Bracelet", "編み込みブレスレット", 3900)],
    "宠物用品": [("宠物互动玩具球", "Interactive Pet Toy Ball", "ペット用おもちゃボール", 2900), ("可拆洗宠物窝垫", "Washable Pet Bed", "洗えるペットベッド", 12900)],
    "健康护理": [("家庭药品收纳盒", "Home Medicine Organizer", "家庭用薬収納ケース", 4900), ("便携冷热敷袋", "Reusable Hot Cold Pack", "携帯温冷パック", 3900)],
    "日用百货": [("多用途清洁刷", "Multipurpose Cleaning Brush", "多目的クリーニングブラシ", 2900), ("可重复使用购物袋", "Reusable Shopping Bag", "エコショッピングバッグ", 1900)],
    "玩具潮玩": [("城市建筑积木套装", "City Building Block Set", "街並みブロックセット", 12900), ("柔软动物毛绒玩具", "Soft Animal Plush Toy", "動物ぬいぐるみ", 6900)],
    "五金工具": [("家用螺丝刀套装", "Household Screwdriver Set", "家庭用ドライバーセット", 7900), ("园艺手动工具组合", "Hand Gardening Tool Set", "ガーデニング工具セット", 9900)],
    "鲜花园艺": [("桌面绿植花盆", "Desktop Plant Pot", "卓上植木鉢", 3900), ("园艺浇水壶", "Garden Watering Can", "園芸じょうろ", 4900)],
}

DEMO_DESCRIPTIONS = {
    "适合城市短途与周末旅行，防泼水面料，15L 可扩展容量。": (
        "For short city trips and weekend travel, with water-resistant fabric and an expandable 15L capacity.",
        "街歩きや週末旅行に。撥水生地を使用し、15Lの拡張可能な容量を備えています。"),
    "可拆分收纳层，静音万向轮，适合跨境出行和商务差旅。": (
        "Removable storage compartments and quiet spinner wheels for international trips and business travel.",
        "取り外せる収納層と静音キャスター。海外旅行や出張に適しています。"),
    "覆盖 150+ 国家，带双 USB-C 输出和过载保护。": (
        "Compatible with over 150 countries, with dual USB-C outputs and overload protection.",
        "150以上の国に対応。USB-C出力を2口と過負荷保護を備えています。"),
    "亲肤速干纤维，折叠后仅掌心大小，适合健身和露营。": (
        "Soft, quick-drying fibers fold to palm size, suitable for workouts and camping.",
        "肌に優しい速乾繊維。手のひらサイズに折りたため、運動やキャンプに適しています。"),
    "40 小时续航，混合主动降噪，支持多设备连接。": (
        "40-hour battery life, hybrid active noise cancellation and multi-device connectivity.",
        "40時間のバッテリー持続、ハイブリッド式アクティブノイズキャンセリング、複数機器接続に対応。"),
    "耐热玻璃与可折叠支架组合，随时冲煮一杯好咖啡。": (
        "Heat-resistant glass and a folding stand for brewing coffee wherever you go.",
        "耐熱ガラスと折りたたみスタンドの組み合わせで、外出先でもコーヒーを楽しめます。"),
}


def translate_demo_descriptions(conn):
    """Fill only recognized seed copy; never translate over merchant changes."""
    known = {text: {"en": en, "ja": ja} for text, (en, ja) in DEMO_DESCRIPTIONS.items()}
    for category, products in EXTRA_PRODUCTS.items():
        for title, en, ja, _ in products:
            text = f"{title}，适合{category}相关的日常使用场景，便于搭配和收纳。具体尺寸、材质与使用要求请在购买前向商家确认。"
            known[text] = {
                "en": f"{en}, for everyday use and convenient storage. Confirm dimensions, materials and usage requirements with the merchant before purchase.",
                "ja": f"{ja}。日常使いと収納に適しています。ご購入前にサイズ、素材、使用条件を販売者にご確認ください。",
            }
    for row in conn.execute("SELECT id,description FROM products WHERE description_translations='{}'").fetchall():
        if row["description"] in known:
            conn.execute("UPDATE products SET description_translations=? WHERE id=?",
                         (json.dumps(known[row["description"]], ensure_ascii=False), row["id"]))


def seed_products(conn, timestamp):
    conn.execute("CREATE TABLE IF NOT EXISTS seed_migrations (name TEXT PRIMARY KEY)")
    name = "catalog-expansion-2026-10-10"
    if conn.execute("SELECT 1 FROM seed_migrations WHERE name=?", (name,)).fetchone():
        return
    assert set(EXTRA_PRODUCTS) == set(CATEGORY_TREE)
    for category, products in EXTRA_PRODUCTS.items():
        for title, en, ja, price in products:
            create(conn, ProductCreate(title=title, category=category,
                description=f"{title}，适合{category}相关的日常使用场景，便于搭配和收纳。具体尺寸、材质与使用要求请在购买前向商家确认。",
                price_cny=price, stock=60, tags=[category, "日常精选"],
                translations={"en": en, "ja": ja}, status="ACTIVE"), timestamp, validate_gallery=False)
    conn.execute("INSERT INTO seed_migrations(name) VALUES(?)", (name,))
