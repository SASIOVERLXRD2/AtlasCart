import sys
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import backend.app as app_module
from backend.app import app
from fastapi.testclient import TestClient

class CommerceApiTest(unittest.TestCase):
    def setUp(self):
        # 即使开发者已填写真实 key，回归测试也不消耗外部服务额度。
        for name in ('qwen_chat', 'amap_geocode'):
            mock = patch.object(app_module, name, return_value=None)
            mock.start()
            self.addCleanup(mock.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.original_db = app_module.DB_PATH
        app_module.DB_PATH = Path(self.temp.name) / 'shop.db'
        self.ctx = TestClient(app)
        self.client = self.ctx.__enter__()
        self.consumer_headers = {'Authorization': 'Bearer ' + self.client.post('/api/v1/auth/login', json={'email':'demo@example.com','password':'demo1234'}).json()['data']['token']}
        self.merchant_headers = {'Authorization': 'Bearer ' + self.client.post('/api/v1/auth/login', json={'email':'merchant@example.com','password':'merchant1234'}).json()['data']['token']}
        self.client.headers.update(self.consumer_headers)
    def tearDown(self):
        self.ctx.__exit__(None, None, None)
        app_module.DB_PATH = self.original_db
        self.temp.cleanup()
    def test_health_and_regions(self):
        self.assertEqual(self.client.get('/api/v1/health').json()['status'], 'ok')
        self.assertEqual({x['code'] for x in self.client.get('/api/v1/regions').json()['data']}, {'CN','US','JP'})

    def test_authentication_registration_and_roles(self):
        self.assertEqual(self.client.get('/api/v1/merchant/dashboard', headers={'Authorization':''}).status_code, 401)
        self.assertEqual(self.client.post('/api/v1/store/orders', headers={'Authorization':''}, json={'region':'CN','items':[],'customer_name':'未登录','address':'上海市浦东新区1号','email':'demo@example.com'}).status_code, 401)
        self.assertEqual(self.client.get('/api/v1/merchant/dashboard', headers=self.consumer_headers).status_code, 403)
        registered = self.client.post('/api/v1/auth/register', json={'email':'new-user@example.com','password':'newpass123','display_name':'新用户'})
        self.assertEqual(registered.status_code, 200)
        token = registered.json()['data']['token']; headers={'Authorization':f'Bearer {token}'}
        self.assertEqual(self.client.get('/api/v1/auth/me', headers=headers).json()['data']['email'], 'new-user@example.com')
        self.assertEqual(self.client.post('/api/v1/auth/register', json={'email':'new-user@example.com','password':'newpass123','display_name':'重复用户'}).status_code, 409)
        self.assertEqual(self.client.post('/api/v1/auth/logout', headers=headers).status_code, 200)
        self.assertEqual(self.client.get('/api/v1/auth/me', headers=headers).status_code, 401)
    def test_region_catalog_and_quote(self):
        product = self.client.get('/api/v1/store/products?region=JP&lang=ja').json()['data'][0]
        self.assertEqual(product['currency'], 'JPY')
        self.assertEqual(product['price'], round(product['price_cny'] / 100 * 21.8))
        quote = self.client.post('/api/v1/store/cart/preview', json={'region':'JP','items':[{'product_id':product['id'],'quantity':1}]})
        self.assertEqual(quote.status_code, 200)
        self.assertGreater(quote.json()['data']['total'], quote.json()['data']['subtotal'])
    def test_order_lifecycle_and_inventory(self):
        product = self.client.get('/api/v1/store/products').json()['data'][0]; before = product['stock']
        payload={'region':'CN','items':[{'product_id':product['id'],'quantity':2}],'customer_name':'测试用户','address':'上海市浦东新区1号','email':'demo@example.com'}
        created=self.client.post('/api/v1/store/orders',json=payload); self.assertEqual(created.status_code,200)
        order=created.json()['data']; self.assertEqual(order['status'],'PAID')
        after=self.client.get(f"/api/v1/store/products/{product['id']}").json()['data']['stock']; self.assertEqual(after,before-2)
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/status",json={'status':'SHIPPED'},headers=self.merchant_headers).status_code,200)
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/status",json={'status':'COMPLETED'},headers=self.merchant_headers).status_code,200)
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/status",json={'status':'PAID'},headers=self.merchant_headers).status_code,409)

    def test_dashboard_normalizes_mixed_currency_sales(self):
        product = self.client.get('/api/v1/store/products').json()['data'][0]
        totals = {}
        for region, email in [('CN', 'demo@example.com'), ('JP', 'demo@example.com')]:
            response = self.client.post('/api/v1/store/orders', json={'region':region,'items':[{'product_id':product['id'],'quantity':1}], 'customer_name':'统计测试','address':'上海市浦东新区1号','email':email})
            self.assertEqual(response.status_code, 200)
            totals[region] = response.json()['data']['total']
        dashboard = self.client.get('/api/v1/merchant/dashboard', headers=self.merchant_headers).json()['data']
        self.assertEqual(dashboard['sales_by_currency']['CNY'], totals['CN'])
        self.assertEqual(dashboard['sales_by_currency']['JPY'], totals['JP'])
        self.assertEqual(dashboard['sales'], totals['CN'] + round(totals['JP'] / 21.8 * 100))
    def test_search_events_and_merchant_views(self):
        search=self.client.post('/api/v1/store/search',json={'q':'耳机','region':'US','lang':'en','sort':'rating'}); self.assertEqual(search.status_code,200); self.assertEqual(search.json()['data'][0]['currency'],'USD')
        self.assertEqual(self.client.post('/api/v1/store/events',json={'event_type':'view','product_id':1,'region':'US'}).status_code,200)
        self.assertEqual(self.client.get('/api/v1/merchant/products', headers=self.merchant_headers).status_code,200)
        dashboard=self.client.get('/api/v1/merchant/dashboard', headers=self.merchant_headers).json()['data']; self.assertGreaterEqual(dashboard['products'],6)
        analytics=self.client.get('/api/v1/merchant/analytics/overview', headers=self.merchant_headers).json()['data']; self.assertEqual(len(analytics['regions']),3)

    def test_recommendation_support_timeline_and_return(self):
        product = self.client.get('/api/v1/store/products').json()['data'][0]
        self.assertEqual(self.client.post('/api/v1/store/events', json={'event_type':'cart_add','product_id':product['id'],'region':'CN'}).status_code, 200)
        rec = self.client.get('/api/v1/store/recommendations?region=CN&limit=3')
        self.assertEqual(rec.status_code, 200); self.assertEqual(len(rec.json()['data']), 3)
        order = self.client.post('/api/v1/store/orders', json={'region':'CN','items':[{'product_id':product['id'],'quantity':1}], 'customer_name':'支持测试','address':'上海市浦东新区1号','email':'demo@example.com'}).json()['data']
        support = self.client.post('/api/v1/store/agent/support', json={'message':'我的包裹到哪里了？','email':'demo@example.com','order_id':order['id'],'region':'CN'})
        self.assertEqual(support.status_code, 200); self.assertIn('已付款', support.json()['data']['message'])
        timeline = self.client.get(f"/api/v1/store/orders/{order['id']}/timeline?email=demo@example.com")
        self.assertEqual(timeline.status_code, 200); self.assertEqual(timeline.json()['data'][0]['status'], 'PAID')
        ret = self.client.post(f"/api/v1/store/orders/{order['id']}/returns", json={'email':'demo@example.com','reason':'尺寸不合适'})
        self.assertEqual(ret.status_code, 200); self.assertEqual(ret.json()['data']['status'], 'REQUESTED')
        self.assertGreaterEqual(len(self.client.get('/api/v1/merchant/agent-runs', headers=self.merchant_headers).json()['data']), 1)

    def test_agent_and_listing_review_flow(self):
        agent=self.client.post('/api/v1/store/agent/chat',json={'message':'日本短途旅行背包','region':'JP','language':'ja'}); self.assertEqual(agent.status_code,200); self.assertGreater(len(agent.json()['data']['products']),0)
        draft=self.client.post('/api/v1/merchant/listing-drafts/generate',json={'title':'测试新品','description':'这是一个用于验证上架审核链路的跨境商品描述。','price_cny':1000,'stock':3},headers=self.merchant_headers); self.assertEqual(draft.status_code,200)
        draft_id=draft.json()['data']['id']; self.assertEqual(self.client.post(f'/api/v1/merchant/listing-drafts/{draft_id}/approve',headers=self.merchant_headers).status_code,200); self.assertEqual(self.client.post(f'/api/v1/merchant/listing-drafts/{draft_id}/approve',headers=self.merchant_headers).status_code,409)

    def test_qwen_branch_listing_autofill_and_amap_map_contract(self):
        with patch.object(app_module, 'qwen_chat', return_value='{"description":"适合城市出行的测试新品详情。","en":"Test New Product","ja":"テスト新商品","tags":["便携"]}'):
            fuzzy = self.client.post('/api/v1/store/agent/chat', json={'message':'我想买点东西，但还没想好','region':'CN'}).json()['data']
            self.assertEqual(fuzzy['strategy'], 'qwen')
            draft = self.client.post('/api/v1/merchant/listing-drafts/generate', headers=self.merchant_headers,
                json={'title':'测试新品','category':'户外生活','price_cny':1234,'stock':7}).json()['data']
            self.assertEqual(draft['generation_source'], 'qwen')
            self.assertEqual(draft['price_cny'], 1234); self.assertEqual(draft['stock'], 7)
            self.assertEqual(draft['description'], '适合城市出行的测试新品详情。')
        product = self.client.get('/api/v1/store/products').json()['data'][0]
        order = self.client.post('/api/v1/store/orders', json={'region':'CN','items':[{'product_id':product['id'],'quantity':1}],
            'customer_name':'地图用户','address':'上海市浦东新区世纪大道1号','email':'demo@example.com'}).json()['data']
        map_response = self.client.get(f'/api/v1/store/orders/{order["id"]}/map').json()['data']
        self.assertEqual(map_response['origin']['address'], '上海市浦东新区世纪大道1号')
        self.assertEqual(len(map_response['polyline']), 3)

    def test_merchant_product_crud_publish_version_and_order_snapshot(self):
        payload = {
            'title': '版本控制旅行水壶', 'description': '适合跨境出行的轻量保温水壶，支持快速清洗。',
            'category': '户外生活', 'price_cny': 18900, 'stock': 8,
            'tags': ['保温', '便携'], 'translations': {'en': 'Travel Bottle'}, 'status': 'DRAFT'
        }
        created = self.client.post('/api/v1/merchant/products', headers=self.merchant_headers, json=payload)
        self.assertEqual(created.status_code, 200); product = created.json()['data']; self.assertEqual(product['status'], 'DRAFT')
        product_id, version = product['id'], product['version']
        self.assertFalse(any(item['id'] == product_id for item in self.client.get('/api/v1/store/products').json()['data']))
        published = self.client.patch(f'/api/v1/merchant/products/{product_id}/status', headers=self.merchant_headers, json={'status':'ACTIVE','expected_version':version})
        self.assertEqual(published.status_code, 200); version = published.json()['data']['version']
        order = self.client.post('/api/v1/store/orders', json={'region':'CN','items':[{'product_id':product_id,'quantity':1}], 'customer_name':'快照用户','address':'上海市浦东新区1号','email':'demo@example.com'})
        self.assertEqual(order.status_code, 200); old_title = order.json()['data']['items'][0]['product']['title']
        stale_after_order = self.client.patch(f'/api/v1/merchant/products/{product_id}', headers=self.merchant_headers, json={'expected_version':version,'price_cny':20900})
        self.assertEqual(stale_after_order.status_code, 409)
        version = self.client.get(f'/api/v1/merchant/products/{product_id}', headers=self.merchant_headers).json()['data']['version']
        edited = self.client.patch(f'/api/v1/merchant/products/{product_id}', headers=self.merchant_headers, json={'expected_version':version,'title':'版本控制旅行水壶（新款）','stock':4,'price_cny':19900})
        self.assertEqual(edited.status_code, 200); fresh = edited.json()['data']; self.assertEqual(fresh['stock'], 4); self.assertEqual(fresh['version'], version + 1)
        stale = self.client.patch(f'/api/v1/merchant/products/{product_id}', headers=self.merchant_headers, json={'expected_version':version,'price_cny':20900})
        self.assertEqual(stale.status_code, 409)
        saved_order = self.client.get('/api/v1/store/orders').json()['data'][0]
        self.assertEqual(saved_order['items'][0]['product']['title'], old_title)
        deleted = self.client.delete(f'/api/v1/merchant/products/{product_id}?expected_version={fresh["version"]}', headers=self.merchant_headers)
        self.assertEqual(deleted.status_code, 200); self.assertEqual(deleted.json()['data']['status'], 'DELETED')
        self.assertEqual(self.client.get(f'/api/v1/store/products/{product_id}').status_code, 404)
        restored = self.client.post(f'/api/v1/merchant/products/{product_id}/restore', headers=self.merchant_headers, json={'expected_version':deleted.json()['data']['version'],'status':'DRAFT'})
        self.assertEqual(restored.status_code, 200); self.assertEqual(restored.json()['data']['status'], 'DRAFT')

    def test_product_validation_and_role_boundaries(self):
        self.assertEqual(self.client.post('/api/v1/merchant/products', json={'title':'越权','description':'这是一个不应被消费者创建的商品。','price_cny':100,'stock':1}, headers=self.consumer_headers).status_code, 403)
        bad = self.client.post('/api/v1/merchant/products', headers=self.merchant_headers, json={'title':'坏数据','description':'这是一个合法长度但字段不合法的商品。','price_cny':1.2,'stock':1,'category':'未知分类'})
        self.assertEqual(bad.status_code, 422)
        valid = self.client.post('/api/v1/merchant/products', headers=self.merchant_headers, json={'title':'库存边界商品','description':'这是一个用于验证库存边界的商品描述。','price_cny':100,'stock':0,'status':'ACTIVE'})
        self.assertEqual(valid.status_code, 200); product = valid.json()['data']
        self.assertEqual(self.client.post('/api/v1/store/cart/preview', json={'region':'CN','items':[{'product_id':product['id'],'quantity':1}]}).status_code, 409)
        self.assertEqual(self.client.patch(f'/api/v1/merchant/products/{product["id"]}', headers=self.merchant_headers, json={'expected_version':product['version']}).status_code, 422)

    def test_persistent_cart_isolated_by_user_and_cleared_after_order(self):
        product = self.client.get('/api/v1/store/products').json()['data'][0]
        self.assertEqual(self.client.get('/api/v1/store/cart').status_code, 200)
        saved = self.client.put('/api/v1/store/cart', json={'region':'US','items':[{'product_id':product['id'],'quantity':2}]})
        self.assertEqual(saved.status_code, 200); self.assertEqual(saved.json()['data']['region']['code'], 'US')
        self.assertEqual(saved.json()['data']['items'][0]['quantity'], 2)
        registered = self.client.post('/api/v1/auth/register', json={'email':'cart-user@example.com','password':'cartpass123','display_name':'购物车用户'})
        other_headers = {'Authorization': f"Bearer {registered.json()['data']['token']}"}
        other_cart = self.client.get('/api/v1/store/cart', headers=other_headers)
        self.assertEqual(other_cart.status_code, 200); self.assertEqual(other_cart.json()['data']['items'], [])
        self.assertEqual(self.client.get('/api/v1/store/cart', headers=self.consumer_headers).json()['data']['items'][0]['quantity'], 2)
        order_payload = {'region':'US','items':[{'product_id':product['id'],'quantity':1}], 'customer_name':'购物车用户','address':'上海市浦东新区1号','email':'demo@example.com'}
        order = self.client.post('/api/v1/store/orders', headers=self.consumer_headers, json=order_payload)
        self.assertEqual(order.status_code, 200)
        self.assertEqual(self.client.get('/api/v1/store/cart', headers=self.consumer_headers).json()['data']['items'], [])
        self.assertEqual(self.client.get('/api/v1/store/orders', headers=other_headers).json()['data'], [])
        self.assertGreaterEqual(len(self.client.get('/api/v1/store/orders', headers=self.consumer_headers).json()['data']), 1)

    def test_cart_rejects_duplicate_or_unavailable_products_and_can_clear(self):
        product = self.client.get('/api/v1/store/products').json()['data'][0]
        duplicate = self.client.put('/api/v1/store/cart', headers=self.consumer_headers, json={'region':'CN','items':[{'product_id':product['id'],'quantity':1},{'product_id':product['id'],'quantity':1}]})
        self.assertEqual(duplicate.status_code, 422)
        merchant_product = self.client.post('/api/v1/merchant/products', headers=self.merchant_headers, json={'title':'购物车下架测试','description':'用于验证下架后购物车自动清理的测试商品。','price_cny':100,'stock':4,'status':'ACTIVE'}).json()['data']
        self.assertEqual(self.client.put('/api/v1/store/cart', headers=self.consumer_headers, json={'region':'CN','items':[{'product_id':merchant_product['id'],'quantity':1}]}).status_code, 200)
        self.assertEqual(self.client.patch(f'/api/v1/merchant/products/{merchant_product["id"]}/status', headers=self.merchant_headers, json={'status':'DRAFT','expected_version':merchant_product['version']}).status_code, 200)
        self.assertEqual(self.client.get('/api/v1/store/cart', headers=self.consumer_headers).json()['data']['items'], [])
        self.assertEqual(self.client.delete('/api/v1/store/cart', headers=self.consumer_headers).status_code, 200)

    def test_unpublished_cart_item_is_cleaned_without_losing_session(self):
        products = self.client.get('/api/v1/store/products').json()['data'][:2]
        saved = self.client.put('/api/v1/store/cart', headers=self.consumer_headers, json={'region':'CN','items':[{'product_id':item['id'],'quantity':1} for item in products]})
        self.assertEqual(saved.status_code, 200)
        detail = self.client.get(f"/api/v1/merchant/products/{products[1]['id']}", headers=self.merchant_headers).json()['data']
        unpublished = self.client.patch(f"/api/v1/merchant/products/{products[1]['id']}/status", headers=self.merchant_headers, json={'status':'DRAFT','expected_version':detail['version']})
        self.assertEqual(unpublished.status_code, 200)
        cart = self.client.get('/api/v1/store/cart', headers=self.consumer_headers)
        self.assertEqual(cart.status_code, 200)
        self.assertEqual([item['product']['id'] for item in cart.json()['data']['items']], [products[0]['id']])
        self.assertEqual(self.client.get('/api/v1/auth/me', headers=self.consumer_headers).status_code, 200)

    def test_return_review_refund_and_inventory_restock(self):
        product = self.client.get('/api/v1/store/products').json()['data'][0]
        before = product['stock']
        order = self.client.post('/api/v1/store/orders', json={'region':'CN','items':[{'product_id':product['id'],'quantity':1}], 'customer_name':'售后用户','address':'上海市浦东新区1号','email':'demo@example.com'}).json()['data']
        created = self.client.post(f"/api/v1/store/orders/{order['id']}/returns", json={'email':'demo@example.com','reason':'商品不合适'})
        self.assertEqual(created.status_code, 200); return_id = created.json()['data']['id']
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/status", headers=self.merchant_headers, json={'status':'SHIPPED'}).status_code, 409)
        pending = self.client.get('/api/v1/merchant/returns', headers=self.merchant_headers).json()['data'][0]
        self.assertEqual(pending['status'], 'REQUESTED'); self.assertEqual(pending['version'], 1)
        approved = self.client.patch(f'/api/v1/merchant/returns/{return_id}/review', headers=self.merchant_headers, json={'decision':'APPROVED','note':'符合退货政策','expected_version':1})
        self.assertEqual(approved.status_code, 200); self.assertEqual(approved.json()['data']['status'], 'APPROVED')
        duplicate_review = self.client.patch(f'/api/v1/merchant/returns/{return_id}/review', headers=self.merchant_headers, json={'decision':'REJECTED','note':'重复操作','expected_version':1})
        self.assertEqual(duplicate_review.status_code, 409)
        refunded = self.client.post(f'/api/v1/merchant/returns/{return_id}/refund', headers=self.merchant_headers, json={'expected_version':2,'restock':True,'note':'确认退款并回补库存'})
        self.assertEqual(refunded.status_code, 200); self.assertEqual(refunded.json()['data']['status'], 'REFUNDED')
        self.assertEqual(self.client.get('/api/v1/store/returns').json()['data'][0]['status'], 'REFUNDED')
        self.assertEqual(self.client.get(f'/api/v1/store/products/{product["id"]}').json()['data']['stock'], before)
        self.assertEqual(self.client.post(f'/api/v1/merchant/returns/{return_id}/refund', headers=self.merchant_headers, json={'expected_version':3,'restock':True,'note':'重复退款'}).status_code, 409)
        rejected_order = self.client.post('/api/v1/store/orders', json={'region':'CN','items':[{'product_id':product['id'],'quantity':1}], 'customer_name':'拒绝售后用户','address':'上海市浦东新区1号','email':'demo@example.com'}).json()['data']
        rejected_id = self.client.post(f"/api/v1/store/orders/{rejected_order['id']}/returns", json={'email':'demo@example.com','reason':'改变主意'}).json()['data']['id']
        self.assertEqual(self.client.patch(f'/api/v1/merchant/returns/{rejected_id}/review', headers=self.merchant_headers, json={'decision':'REJECTED','note':'不符合当前售后条件','expected_version':1}).json()['data']['status'], 'REJECTED')
        rejected = next(item for item in self.client.get('/api/v1/store/returns').json()['data'] if item['id'] == rejected_id)
        self.assertEqual(rejected['status'], 'REJECTED')

    def test_order_removes_only_ordered_cart_items(self):
        products = self.client.get('/api/v1/store/products').json()['data'][:2]
        self.assertEqual(self.client.put('/api/v1/store/cart', headers=self.consumer_headers, json={'region':'CN','items':[{'product_id':item['id'],'quantity':1} for item in products]}).status_code, 200)
        order = self.client.post('/api/v1/store/orders', headers=self.consumer_headers, json={'region':'CN','items':[{'product_id':products[0]['id'],'quantity':1}], 'customer_name':'部分结算用户','address':'上海市浦东新区1号','email':'demo@example.com'})
        self.assertEqual(order.status_code, 200)
        remaining = self.client.get('/api/v1/store/cart', headers=self.consumer_headers).json()['data']['items']
        self.assertEqual([item['product']['id'] for item in remaining], [products[1]['id']])

    def test_fifth_stage_personalized_cold_start_and_agent_feedback(self):
        products = self.client.get('/api/v1/store/products').json()['data'][:2]
        other = self.client.post('/api/v1/auth/register', json={
            'email': 'fifth-stage@example.com', 'password': 'fifthpass123', 'display_name': '第五阶段用户'
        }).json()['data']
        other_headers = {'Authorization': f"Bearer {other['token']}"}

        self.assertEqual(self.client.post('/api/v1/store/events', headers=self.consumer_headers,
            json={'event_type': 'cart_add', 'product_id': products[0]['id'], 'region': 'CN'}).status_code, 200)
        self.assertEqual(self.client.post('/api/v1/store/events', headers=other_headers,
            json={'event_type': 'cart_add', 'product_id': products[1]['id'], 'region': 'CN'}).status_code, 200)
        personal = self.client.get('/api/v1/store/recommendations?region=CN&limit=6', headers=self.consumer_headers)
        self.assertEqual(personal.status_code, 200)
        self.assertEqual(personal.json()['meta']['strategy'], 'personalized_implicit_feedback')
        self.assertEqual(personal.json()['meta']['user_scope'], 'current_user')
        personal_scores = {item['id']: item['recommendation_score'] for item in personal.json()['data']}
        self.assertGreater(personal_scores[products[0]['id']], personal_scores[products[1]['id']])

        anonymous = self.client.get('/api/v1/store/recommendations?region=CN&limit=3', headers={'Authorization': ''})
        self.assertEqual(anonymous.status_code, 200)
        self.assertEqual(anonymous.json()['meta']['strategy'], 'regional_cold_start')
        self.assertEqual(anonymous.json()['meta']['user_scope'], 'regional_anonymous')

        run = self.client.post('/api/v1/store/agent/chat', headers=self.consumer_headers,
            json={'message': '想买一个旅行背包', 'region': 'CN', 'language': 'zh'})
        self.assertEqual(run.status_code, 200)
        run_id = run.json()['data']['run_id']
        self.assertEqual(self.client.post(f'/api/v1/store/agent-runs/{run_id}/feedback',
            headers=self.consumer_headers, json={'score': 5, 'helpful': True, 'comment': '符合需求'}).status_code, 200)
        self.assertEqual(self.client.post(f'/api/v1/store/agent-runs/{run_id}/feedback',
            headers=self.consumer_headers, json={'score': 4, 'helpful': True}).status_code, 409)
        self.assertEqual(self.client.post(f'/api/v1/store/agent-runs/{run_id}/feedback',
            headers=other_headers, json={'score': 1, 'helpful': False}).status_code, 403)

        recommendation_stats = self.client.get('/api/v1/merchant/analytics/recommendations', headers=self.merchant_headers)
        self.assertEqual(recommendation_stats.status_code, 200)
        self.assertGreaterEqual(recommendation_stats.json()['data']['samples'], 2)
        agent_stats = self.client.get('/api/v1/merchant/analytics/agents', headers=self.merchant_headers)
        self.assertEqual(agent_stats.status_code, 200)
        self.assertEqual(agent_stats.json()['data']['feedback_count'], 1)
        self.assertEqual(agent_stats.json()['data']['avg_score'], 5)
        self.assertEqual(agent_stats.json()['data']['helpful_rate'], 100)

    def test_existing_agent_runs_schema_migrates(self):
        migration_temp = tempfile.TemporaryDirectory()
        migration_db = Path(migration_temp.name) / 'legacy.db'
        conn = sqlite3.connect(migration_db)
        conn.execute("CREATE TABLE agent_runs (id TEXT PRIMARY KEY, agent_type TEXT NOT NULL, input_text TEXT NOT NULL, output_text TEXT NOT NULL, trace TEXT NOT NULL, confidence REAL NOT NULL, created_at TEXT NOT NULL)")
        conn.commit(); conn.close()
        previous = app_module.DB_PATH
        try:
            app_module.DB_PATH = migration_db
            app_module.init_db()
            conn = sqlite3.connect(migration_db)
            columns = {row[1] for row in conn.execute('PRAGMA table_info(agent_runs)')}
            self.assertIn('user_id', columns)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM agent_feedback').fetchone()[0], 0)
            conn.close()
        finally:
            app_module.DB_PATH = previous
            migration_temp.cleanup()

    def test_event_validation_and_real_analytics_denominators(self):
        product_id = 1
        for event_type in ('view', 'cart_add', 'favorite'):
            self.assertEqual(self.client.post('/api/v1/store/events', json={
                'event_type': event_type, 'product_id': product_id, 'region': 'CN'}).status_code, 200)
        self.assertEqual(self.client.post('/api/v1/store/events', json={
            'event_type': 'purchase', 'product_id': product_id}).status_code, 422)
        self.assertEqual(self.client.post('/api/v1/store/events', json={
            'event_type': 'view', 'product_id': 99999}).status_code, 404)
        self.assertEqual(self.client.post('/api/v1/store/events', json={
            'event_type': 'view', 'product_id': {'invalid': 1}}).status_code, 422)
        self.assertEqual(self.client.post('/api/v1/store/events', headers={'Authorization': 'Bearer expired'},
            json={'event_type': 'view', 'product_id': 1}).status_code, 401)
        overview = self.client.get('/api/v1/merchant/analytics/overview', headers=self.merchant_headers).json()['data']
        self.assertEqual(overview['regions'][0]['views'], 1)
        stats = self.client.get('/api/v1/merchant/analytics/recommendations', headers=self.merchant_headers).json()['data']
        self.assertEqual(stats['samples'], 3)
        self.assertEqual(stats['cart_add_share'], 33.33)
        self.assertEqual(stats['purchase_share'], 0)

    def test_concurrent_last_stock_order_and_duplicate_draft_approval(self):
        product = self.client.post('/api/v1/merchant/products', headers=self.merchant_headers,
            json={'title': '最后一件库存', 'description': '验证并发下单不会超卖的测试商品。',
                  'price_cny': 10000, 'stock': 1, 'status': 'ACTIVE'}).json()['data']
        payload = {'region': 'CN', 'items': [{'product_id': product['id'], 'quantity': 1}],
                   'customer_name': '并发买家', 'address': '上海市浦东新区1号', 'email': 'demo@example.com'}
        barrier = Barrier(2)
        def buy():
            barrier.wait()
            return self.client.post('/api/v1/store/orders', json=payload).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: buy(), range(2)))
        self.assertEqual(sorted(results), [200, 409])
        self.assertEqual(self.client.get(f'/api/v1/store/products/{product["id"]}').json()['data']['stock'], 0)
        draft = self.client.post('/api/v1/merchant/listing-drafts/generate', headers=self.merchant_headers,
            json={'title': '并发发布商品', 'description': '验证同一草稿只发布一次的测试商品。', 'price_cny': 10000, 'stock': 2}).json()['data']
        barrier = Barrier(2)
        def approve():
            barrier.wait()
            return self.client.post(f'/api/v1/merchant/listing-drafts/{draft["id"]}/approve', headers=self.merchant_headers).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: approve(), range(2)))
        self.assertEqual(sorted(results), [200, 409])
        self.assertEqual(len(self.client.get('/api/v1/store/products?q=并发发布商品').json()['data']), 1)

    def test_quote_is_calculated_inside_order_transaction(self):
        original = app_module.calculate
        def verify_quote(items, region, conn=None):
            self.assertIsNotNone(conn, '订单必须使用同一数据库连接报价和写入')
            self.assertTrue(conn.in_transaction, '报价必须处于写事务内，不能使用旧价格快照')
            return original(items, region, conn=conn)
        with patch.object(app_module, 'calculate', side_effect=verify_quote):
            created = self.client.post('/api/v1/store/orders', json={'region': 'CN',
                'items': [{'product_id': 1, 'quantity': 1}], 'customer_name': '事务买家',
                'address': '上海市浦东新区1号', 'email': 'demo@example.com'})
            self.assertEqual(created.status_code, 200)

    def test_localized_search_stock_and_feedback_validation(self):
        results = self.client.get('/api/v1/store/products?region=US&lang=en&q=backpack').json()['data']
        self.assertEqual(len(results), 1)
        self.assertEqual(self.client.get('/api/v1/store/products/1?region=INVALID').status_code, 400)
        product = self.client.get('/api/v1/merchant/products/1', headers=self.merchant_headers).json()['data']
        self.client.patch('/api/v1/merchant/products/1', headers=self.merchant_headers,
            json={'expected_version': product['version'], 'stock': 0})
        guide = self.client.post('/api/v1/store/agent/chat', json={'message': '背包'}).json()['data']
        self.assertEqual(guide['products'], [])
        self.assertEqual(self.client.post(f'/api/v1/store/agent-runs/{guide["run_id"]}/feedback',
            json={'score': True, 'helpful': True}).status_code, 422)
        self.assertEqual(self.client.post('/api/v1/auth/register', json={'email': 'space@example.com',
            'password': 'password123', 'display_name': '   '}).status_code, 422)

    def test_refund_failure_rolls_back_all_inventory_and_payment(self):
        order = self.client.post('/api/v1/store/orders', json={'region': 'CN',
            'items': [{'product_id': 1, 'quantity': 1}, {'product_id': 2, 'quantity': 1}],
            'customer_name': '回滚测试', 'address': '上海市浦东新区1号', 'email': 'demo@example.com'}).json()['data']
        ret = self.client.post(f'/api/v1/store/orders/{order["id"]}/returns',
            json={'email': 'demo@example.com', 'reason': '商品不合适'}).json()['data']
        self.client.patch(f'/api/v1/merchant/returns/{ret["id"]}/review', headers=self.merchant_headers,
            json={'expected_version': 1, 'decision': 'APPROVED', 'note': '同意退货'})
        conn = app_module.db()
        before = conn.execute('SELECT stock FROM products WHERE id=1').fetchone()['stock']
        conn.execute('UPDATE products SET stock=100000 WHERE id=2'); conn.commit(); conn.close()
        response = self.client.post(f'/api/v1/merchant/returns/{ret["id"]}/refund', headers=self.merchant_headers,
            json={'expected_version': 2, 'restock': True, 'note': '退款回补'})
        self.assertEqual(response.status_code, 409)
        conn = app_module.db()
        self.assertEqual(conn.execute('SELECT stock FROM products WHERE id=1').fetchone()['stock'], before)
        self.assertEqual(conn.execute('SELECT COUNT(*) n FROM refunds').fetchone()['n'], 0)
        self.assertEqual(conn.execute('SELECT status FROM orders WHERE id=?', (order['id'],)).fetchone()['status'], 'PAID')
        conn.close()

if __name__ == '__main__': unittest.main(verbosity=2)
