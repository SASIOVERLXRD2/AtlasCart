import sys
import asyncio
import base64
import json
import io
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unicodedata import normalize
import httpx
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import backend.app as app_module
from backend import bundle, integrations
from backend.app import app
from fastapi.testclient import TestClient

PRODUCT_IMAGES = [f'https://example.com/product-{angle}.png' for angle in ('front', 'side', 'detail')]

class CommerceApiTest(unittest.TestCase):
    def ask_support(self, payload, headers=None):
        email = self.client.get('/api/v1/auth/me', headers=headers or self.consumer_headers).json()['data']['email']
        return self.client.post('/api/v1/store/agent/support', headers=headers or self.consumer_headers, json={'email': email, **payload})

    def register_user(self, payload):
        with patch.object(app_module.secrets, 'choice', side_effect=lambda seq: 'A' if isinstance(seq, str) else seq[0]):
            challenge = self.client.get('/api/v1/auth/captcha')
        self.assertEqual(challenge.status_code, 200)
        return self.client.post('/api/v1/auth/register', json={
            **payload, 'captcha_id': challenge.json()['data']['captcha_id'], 'captcha_code': 'aaaaaa'})

    def setUp(self):
        telemetry_env = patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": "false"})
        telemetry_env.start()
        self.addCleanup(telemetry_env.stop)
        # 即使开发者已填写真实 key，回归测试也不消耗外部服务额度。
        for name in ('qwen_chat', 'amap_geocode'):
            mock = patch.object(app_module, name, return_value=None)
            mock.start()
            self.addCleanup(mock.stop)
        offline = patch.object(integrations, 'QWEN_API_KEY', '')
        offline.start()
        self.addCleanup(offline.stop)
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
        registered = self.register_user({'email':'new-user@example.com','password':'newpass123','display_name':'新用户'})
        self.assertEqual(registered.status_code, 200)
        token = registered.json()['data']['token']; headers={'Authorization':f'Bearer {token}'}
        self.assertEqual(self.client.get('/api/v1/auth/me', headers=headers).json()['data']['email'], 'new-user@example.com')
        self.assertEqual(self.register_user({'email':'new-user@example.com','password':'newpass123','display_name':'重复用户'}).status_code, 409)
        self.assertEqual(self.client.post('/api/v1/auth/logout', headers=headers).status_code, 200)
        self.assertEqual(self.client.get('/api/v1/auth/me', headers=headers).status_code, 401)
    def test_region_catalog_and_quote(self):
        product = self.client.get('/api/v1/store/products?region=JP&lang=ja').json()['data'][0]
        self.assertEqual(product['currency'], 'JPY')
        self.assertEqual(product['price'], round(product['price_cny'] / 100 * 21.8))
        quote = self.client.post('/api/v1/store/cart/preview', json={'region':'JP','items':[{'product_id':product['id'],'quantity':1}]})
        self.assertEqual(quote.status_code, 200)
        self.assertGreater(quote.json()['data']['total'], quote.json()['data']['subtotal'])

    def test_registration_requires_single_use_captcha(self):
        payload = {'email':'captcha@example.com', 'password':'captchapass123', 'display_name':'验证码用户'}
        self.assertEqual(self.client.post('/api/v1/auth/register', json=payload).status_code, 422)
        with patch.object(app_module.secrets, 'choice', side_effect=lambda seq: 'A' if isinstance(seq, str) else seq[0]):
            challenge = self.client.get('/api/v1/auth/captcha').json()['data']
        self.assertEqual(set(challenge), {'captcha_id','image','expires_at'})
        self.assertTrue(base64.b64decode(challenge['image'].split(',')[1]).startswith(b'\x89PNG'))
        submitted = {**payload, 'captcha_id':challenge['captcha_id'], 'captcha_code':'WRONG'}
        self.assertEqual(self.client.post('/api/v1/auth/register', json=submitted).status_code, 422)
        submitted['captcha_code'] = 'AAAAAA'
        self.assertEqual(self.client.post('/api/v1/auth/register', json=submitted).status_code, 422)
        conn = app_module.db()
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM users WHERE email=?', (payload['email'],)).fetchone()[0], 0)
        conn.close()
        with patch.object(app_module.secrets, 'choice', side_effect=lambda seq: 'A' if isinstance(seq, str) else seq[0]):
            submitted['captcha_id'] = self.client.get('/api/v1/auth/captcha').json()['data']['captcha_id']
        self.assertEqual(self.client.post('/api/v1/auth/register', json=submitted).status_code, 200)
        submitted['email'] = 'captcha-replay@example.com'
        self.assertEqual(self.client.post('/api/v1/auth/register', json=submitted).status_code, 422)

    def test_captcha_expiry_client_binding_and_rate_limit(self):
        with patch.object(app_module.secrets, 'choice', side_effect=lambda seq: 'A' if isinstance(seq, str) else seq[0]):
            challenge = self.client.get('/api/v1/auth/captcha').json()['data']
        payload = {'email':'expired@example.com', 'password':'captchapass123', 'display_name':'过期验证码',
                   'captcha_id':challenge['captcha_id'], 'captcha_code':'AAAAAA'}
        conn = app_module.db()
        conn.execute("UPDATE registration_captchas SET expires_at=?", ((datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat(),))
        conn.commit();conn.close()
        self.assertEqual(self.client.post('/api/v1/auth/register', json=payload).status_code, 422)
        with patch.object(app_module.secrets, 'choice', side_effect=lambda seq: 'A' if isinstance(seq, str) else seq[0]):
            payload['captcha_id'] = self.client.get('/api/v1/auth/captcha').json()['data']['captcha_id']
        conn = app_module.db();conn.execute("UPDATE registration_captchas SET client='other-client' WHERE id=?", (payload['captcha_id'],))
        conn.commit();conn.close()
        self.assertEqual(self.client.post('/api/v1/auth/register', json=payload).status_code, 422)
        conn = app_module.db();conn.execute("UPDATE registration_captchas SET client='testclient' WHERE id=?", (payload['captcha_id'],))
        conn.commit();conn.close()
        for _ in range(8):
            self.assertEqual(self.client.get('/api/v1/auth/captcha').status_code, 200)
        limited = self.client.get('/api/v1/auth/captcha')
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.headers['Retry-After'], '60')

    def test_concurrent_registration_cannot_reuse_captcha(self):
        with patch.object(app_module.secrets, 'choice', side_effect=lambda seq: 'A' if isinstance(seq, str) else seq[0]):
            captcha_id = self.client.get('/api/v1/auth/captcha').json()['data']['captcha_id']
        barrier = Barrier(2)
        def submit(index):
            barrier.wait()
            return self.client.post('/api/v1/auth/register', json={
                'email':f'captcha-race-{index}@example.com', 'password':'captchapass123',
                'display_name':'并发用户', 'captcha_id':captcha_id, 'captcha_code':'AAAAAA'}).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(submit, range(2))), [200,422])
    def test_order_lifecycle_and_inventory(self):
        product = self.client.get('/api/v1/store/products').json()['data'][0]; before = product['stock']
        payload={'region':'CN','items':[{'product_id':product['id'],'quantity':2}],'customer_name':'测试用户','address':'上海市浦东新区1号','email':'demo@example.com'}
        created=self.client.post('/api/v1/store/orders',json=payload); self.assertEqual(created.status_code,200)
        order=created.json()['data']; self.assertEqual(order['status'],'PAID')
        after=self.client.get(f"/api/v1/store/products/{product['id']}").json()['data']['stock']; self.assertEqual(after,before-2)
        missing = self.client.patch(f"/api/v1/merchant/orders/{order['id']}/status",json={'status':'SHIPPED','carrier':'顺丰国际'},headers=self.merchant_headers)
        self.assertEqual(missing.status_code,422)
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/status",json={'status':'SHIPPED','carrier':'顺丰国际','tracking_number':'SF0001'},headers=self.merchant_headers).status_code,200)
        detail = self.client.get(f"/api/v1/merchant/orders/{order['id']}",headers=self.merchant_headers).json()['data']
        self.assertEqual((detail['shipment']['carrier'], detail['shipment']['tracking_number']), ('顺丰国际','SF0001'))
        shipped_event = detail['timeline'][-1]
        self.assertTrue(shipped_event['title'].startswith('已发货：'))
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment",json={'tracking_number':''},headers=self.merchant_headers).status_code,422)
        edited = self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment-events/{shipped_event['id']}",json={'location':'上海浦东揽收点','detail':'已揽收'},headers=self.merchant_headers)
        self.assertEqual(edited.status_code,200); self.assertEqual(edited.json()['data']['title'],'已发货：上海浦东揽收点')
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

    def test_long_term_agent_conversation_is_persistent_and_private(self):
        first = self.client.post('/api/v1/store/agent/chat', headers=self.consumer_headers,
            json={'message': '我想买旅行背包', 'region': 'CN'}).json()['data']
        self.assertTrue(first['conversation_id'])
        second = self.client.post('/api/v1/store/agent/chat', headers=self.consumer_headers,
            json={'message': '预算 500 元，优先轻量', 'region': 'CN', 'conversation_id': first['conversation_id']}).json()['data']
        self.assertEqual(second['conversation_id'], first['conversation_id'])
        conversations = self.client.get('/api/v1/store/agent/conversations', headers=self.consumer_headers).json()['data']
        self.assertEqual(conversations[0]['message_count'], 4)
        detail = self.client.get(f"/api/v1/store/agent/conversations/{first['conversation_id']}", headers=self.consumer_headers).json()['data']
        self.assertEqual([message['role'] for message in detail['messages']], ['user', 'assistant', 'user', 'assistant'])
        other = self.register_user({'email':'memory-other@example.com','password':'memorypass123','display_name':'另一用户'}).json()['data']
        other_headers = {'Authorization': f"Bearer {other['token']}"}
        self.assertEqual(self.client.get(f"/api/v1/store/agent/conversations/{first['conversation_id']}", headers=other_headers).status_code, 404)

    def test_bare_budget_and_recommendations_do_not_recall_products(self):
        prior = self.bundle_chat('旅行便携咖啡滤杯')
        with patch.object(app_module, 'qwen_chat', side_effect=AssertionError('Unexpected model call')):
            for text in ('预算', '推荐', 'Budget', 'Recommend', '予算', 'おすすめ'):
                result = self.bundle_chat(text, conversation_id=prior['conversation_id'])
                self.assertEqual((result['retrieval_source'], result['products']), ('clarification', []))

    def test_product_images_categories_and_merchant_shipment_checkpoints(self):
        categories = self.client.get('/api/v1/catalog/categories').json()['data']
        self.assertGreaterEqual(len(categories), 12)
        image_bytes = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
        upload = self.client.post('/api/v1/merchant/media', headers=self.merchant_headers, content=image_bytes)
        self.assertEqual(upload.status_code, 200)
        image = upload.json()['data']['url']
        self.assertEqual(self.client.get(image).status_code, 200)
        created = self.client.post('/api/v1/merchant/products', headers=self.merchant_headers, json={
            'title': '可替换图片的旅行收纳包', 'description': '用于验证商品图片上传和商家后台替换能力的测试商品。',
            'category': '箱包', 'price_cny': 9900, 'stock': 2, 'images': [image, *PRODUCT_IMAGES[1:]], 'status': 'ACTIVE'})
        self.assertEqual(created.status_code, 200)
        product = created.json()['data']
        self.assertEqual(product['images'], [image, *PRODUCT_IMAGES[1:]])
        self.assertEqual(product['image_origins'], ['merchant'] * 3)
        marker = app_module.DB_PATH.parent / 'media' / (image.rsplit('/', 1)[-1] + '.ai.json')
        marker.write_text('{"origin":"ai_generated"}', encoding='utf-8')
        marked = self.client.get(f"/api/v1/store/products/{product['id']}").json()['data']
        self.assertEqual(marked['image_origins'], ['ai_generated', 'merchant', 'merchant'])
        updated = self.client.patch(f"/api/v1/merchant/products/{product['id']}", headers=self.merchant_headers,
            json={'expected_version': product['version'], 'images': PRODUCT_IMAGES})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()['data']['images'], PRODUCT_IMAGES)
        self.assertEqual(updated.json()['data']['image_origins'], ['merchant'] * 3)
        order = self.client.post('/api/v1/store/orders', headers=self.consumer_headers, json={
            'region':'CN','items':[{'product_id':product['id'],'quantity':1}], 'customer_name':'物流测试',
            'address':'上海市浦东新区1号','email':'demo@example.com'}).json()['data']
        merchant_orders = self.client.get('/api/v1/merchant/orders', headers=self.merchant_headers)
        self.assertEqual(merchant_orders.status_code, 200)
        listed = next(item for item in merchant_orders.json()['data'] if item['id'] == order['id'])
        self.assertEqual(listed['shipment'], {'carrier': '', 'tracking_number': '', 'updated_at': None})
        detail = self.client.get(f"/api/v1/merchant/orders/{order['id']}", headers=self.merchant_headers)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()['data']['timeline'][0]['status'], 'PAID')
        updated_shipment = self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment", headers=self.merchant_headers,
            json={'carrier':'顺丰国际','tracking_number':'SF123456'})
        self.assertEqual(updated_shipment.status_code, 200)
        self.assertEqual(updated_shipment.json()['data']['tracking_number'], 'SF123456')
        partial = self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment", headers=self.merchant_headers,
            json={'carrier':'顺丰国际（更新）'})
        self.assertEqual(partial.status_code, 200)
        self.assertEqual(partial.json()['data']['tracking_number'], 'SF123456')
        self.assertEqual(self.client.get(f"/api/v1/merchant/orders/{order['id']}", headers=self.merchant_headers).json()['data']['shipment']['carrier'], '顺丰国际（更新）')
        self.assertEqual(self.client.get(f"/api/v1/store/orders/{order['id']}/timeline", headers=self.consumer_headers).json()['meta']['shipment']['tracking_number'], 'SF123456')
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment", headers=self.consumer_headers,
            json={'carrier':'越权承运商'}).status_code, 403)
        checkpoint = self.client.post(f"/api/v1/merchant/orders/{order['id']}/shipment-events", headers=self.merchant_headers,
            json={'status':'SHIPPED','location':'东京分拨中心','detail':'商家确认已到达日本分拨中心'})
        self.assertEqual(checkpoint.status_code, 200)
        timeline = self.client.get(f"/api/v1/store/orders/{order['id']}/timeline", headers=self.consumer_headers).json()['data']
        self.assertIn('东京分拨中心', timeline[-1]['title'])
        delivered = self.client.post(f"/api/v1/merchant/orders/{order['id']}/shipment-events", headers=self.merchant_headers,
            json={'status':'COMPLETED','location':'收货地址'})
        self.assertEqual(delivered.status_code, 200)
        self.assertEqual(self.client.post(f"/api/v1/merchant/orders/{order['id']}/shipment-events", headers=self.merchant_headers,
            json={'status':'SHIPPED','location':'不应继续'}).status_code, 409)

    def test_merchant_can_edit_shipment_location_and_time_until_delivery(self):
        product = self.client.get('/api/v1/store/products').json()['data'][0]
        order = self.client.post('/api/v1/store/orders', headers=self.consumer_headers, json={
            'region':'CN','items':[{'product_id':product['id'],'quantity':1}], 'customer_name':'节点编辑测试',
            'address':'上海市浦东新区1号','email':'demo@example.com'}).json()['data']
        paid_at = datetime.fromisoformat(self.client.get(f"/api/v1/store/orders/{order['id']}/timeline", headers=self.consumer_headers).json()['data'][0]['created_at'])
        first_at = (paid_at + timedelta(minutes=10)).isoformat()
        self.assertEqual(self.client.post(f"/api/v1/merchant/orders/{order['id']}/shipment-events", headers=self.merchant_headers,
            json={'status':'SHIPPED','location':'上海分拨中心','occurred_at':first_at}).status_code, 422)
        self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment", headers=self.merchant_headers,
            json={'carrier':'EMS 国际','tracking_number':'EA123456789CN'})
        second_at = (paid_at + timedelta(minutes=20)).isoformat()
        first = self.client.post(f"/api/v1/merchant/orders/{order['id']}/shipment-events", headers=self.merchant_headers,
            json={'status':'SHIPPED','location':'上海分拨中心','occurred_at':first_at})
        second = self.client.post(f"/api/v1/merchant/orders/{order['id']}/shipment-events", headers=self.merchant_headers,
            json={'status':'SHIPPED','location':'东京分拨中心','occurred_at':second_at})
        self.assertEqual(first.status_code, 200); self.assertEqual(second.status_code, 200)
        first_id, second_id = first.json()['data']['id'], second.json()['data']['id']
        moved = self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment-events/{first_id}", headers=self.merchant_headers,
            json={'location':'上海国际转运中心','occurred_at':(paid_at + timedelta(minutes=15)).isoformat()})
        self.assertEqual(moved.status_code, 200)
        self.assertEqual(moved.json()['data']['location'], '上海国际转运中心')
        out_of_order = self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment-events/{second_id}", headers=self.merchant_headers,
            json={'occurred_at':(paid_at + timedelta(minutes=15)).isoformat()})
        self.assertEqual(out_of_order.status_code, 409)
        relabeled = self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment-events/{second_id}", headers=self.merchant_headers,
            json={'location':'大阪分拨中心','detail':'改派大阪'})
        self.assertEqual(relabeled.status_code, 200)
        self.assertEqual(relabeled.json()['data']['title'], '已到达：大阪分拨中心')
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment-events/{first_id}", headers=self.merchant_headers,
            json={'detail':'第二次修改仍允许'}).status_code, 200)
        delivered = self.client.post(f"/api/v1/merchant/orders/{order['id']}/shipment-events", headers=self.merchant_headers,
            json={'status':'COMPLETED','location':'收货地址','occurred_at':(paid_at + timedelta(minutes=30)).isoformat()})
        self.assertEqual(delivered.status_code, 200)
        locked = self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment-events/{first_id}", headers=self.merchant_headers,
            json={'location':'不应修改'})
        self.assertEqual(locked.status_code, 409)
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment", headers=self.merchant_headers,
            json={'carrier':'不应修改'}).status_code, 409)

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
        draft=self.client.post('/api/v1/merchant/listing-drafts/generate',json={'title':'测试新品','description':'这是一个用于验证上架审核链路的跨境商品描述。','price_cny':1000,'stock':3,'images':PRODUCT_IMAGES},headers=self.merchant_headers); self.assertEqual(draft.status_code,200)
        second=self.client.post('/api/v1/merchant/listing-drafts/generate',json={'title':'第二个测试新品','description':'这是第二个用于验证多个草稿可以并存的商品描述。','price_cny':1200,'stock':4,'images':PRODUCT_IMAGES},headers=self.merchant_headers); self.assertEqual(second.status_code,200)
        drafts=self.client.get('/api/v1/merchant/listing-drafts',headers=self.merchant_headers); self.assertEqual(drafts.status_code,200); self.assertEqual({item['id'] for item in drafts.json()['data']},{draft.json()['data']['id'],second.json()['data']['id']})
        draft_id=draft.json()['data']['id']; self.assertEqual(self.client.post(f'/api/v1/merchant/listing-drafts/{draft_id}/approve',headers=self.merchant_headers).status_code,200); self.assertEqual(self.client.post(f'/api/v1/merchant/listing-drafts/{draft_id}/approve',headers=self.merchant_headers).status_code,409)

    def test_qwen_branch_listing_autofill_and_amap_map_contract(self):
        with patch.object(app_module, 'qwen_chat', return_value='{"description":"适合城市出行的测试新品详情。","en":"Test New Product","ja":"テスト新商品","description_translations":{"en":"A new product for city trips.","ja":"都市へのお出かけに適したテスト商品です。"},"tags":["便携"]}'):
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
        self.assertEqual(len(map_response['polyline']), 1)
        self.assertIsNone(map_response['destination']['location'])

    def test_description_localization_survives_edit_draft_and_publication(self):
        for lang in ("en", "ja"):
            products = self.client.get(f'/api/v1/store/products?lang={lang}').json()['data']
            self.assertEqual(len(products), 54)
            self.assertTrue(all(product['description'] == product['description_translations'][lang] for product in products))
        generated = {
            "description": "用于验证完整三语发布链路的便携商品。",
            "en": "Portable test item", "ja": "携帯テスト商品",
            "description_translations": {"en": "A portable item for testing the complete publication flow.", "ja": "多言語の公開手順を検証するための携帯商品です。"},
            "tags": ["便携"],
        }
        with patch.object(app_module, 'qwen_chat', return_value=json.dumps(generated)):
            response = self.client.post('/api/v1/merchant/listing-drafts/generate', headers=self.merchant_headers,
                                        json={"title": "三语验证商品", "price_cny": 1000, "stock": 5, "images": PRODUCT_IMAGES})
        self.assertEqual(response.status_code, 200, response.text)
        draft = response.json()['data']
        restored = self.client.get('/api/v1/merchant/listing-drafts', headers=self.merchant_headers).json()['data'][0]
        self.assertEqual(restored['description_translations'], generated['description_translations'])
        self.assertEqual(restored['tags'], ['便携'])
        self.assertEqual(restored['generation_source'], 'qwen')
        copy = {key: draft[key] for key in ("description", "translations", "description_translations")}
        copy['description_translations']['en'] = "Merchant-reviewed English description before publication."
        self.assertEqual(self.client.post(f'/api/v1/merchant/listing-drafts/{draft["id"]}/approve', headers=self.merchant_headers, json=copy).status_code, 200)
        product = self.client.get('/api/v1/store/products?lang=en').json()['data'][0]
        self.assertEqual(product['description'], copy['description_translations']['en'])
        self.assertEqual(product['tags'], ['便携'])
        edited = self.client.patch(f'/api/v1/merchant/products/{product["id"]}', headers=self.merchant_headers,
                                  json={"expected_version": product['version'], "description_translations": {"en": "Updated English description for the live product.", "ja": "公開商品の日本語説明を確認して更新しました。"}})
        self.assertEqual(edited.status_code, 200, edited.text)
        localized = self.client.get(f'/api/v1/store/products/{product["id"]}?lang=ja').json()['data']
        self.assertEqual(localized['description'], "公開商品の日本語説明を確認して更新しました。")
        app_module.init_db()
        self.assertEqual(self.client.get(f'/api/v1/store/products/{product["id"]}?lang=ja').json()['data']['description'], localized['description'])
        invalid = self.client.patch(f'/api/v1/merchant/products/{product["id"]}', headers=self.merchant_headers,
                                   json={"expected_version": edited.json()['data']['version'], "description_translations": {"en": "short"}})
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(self.client.post(f'/api/v1/merchant/listing-drafts/{draft["id"]}/approve', headers=self.merchant_headers, json=copy).status_code, 409)

    def test_model_usage_actual_http_response_and_run_detail_permissions(self):
        import backend.integrations as integrations
        question = '想买份礼物'
        payload = {"model": "qwen-test", "choices": [{"message": {"content": '{"intent":"shopping","status":"need_clarification","product_ids":[]}'}}],
                   "usage": {"prompt_tokens": 123, "completion_tokens": 45, "total_tokens": 168}}
        with patch.object(integrations, 'QWEN_API_KEY', 'test-key'), \
             patch.object(integrations, 'urlopen', side_effect=lambda *args, **kwargs: io.BytesIO(json.dumps(payload).encode())), \
             patch.object(app_module, 'qwen_chat', integrations.qwen_chat):
            result = self.client.post('/api/v1/store/agent/chat', json={'message': question}).json()['data']
        detail = self.client.get(f'/api/v1/merchant/agent-runs/{result["run_id"]}', headers=self.merchant_headers)
        self.assertEqual(detail.status_code, 200)
        data = detail.json()['data']
        self.assertEqual(data['usage'], {**payload['usage'], "model": "qwen-test", "source": "provider"})
        self.assertFalse(data['content_visible'])
        self.assertNotIn('input_text', data)
        self.assertNotIn('output_text', data)
        self.assertEqual(self.client.get(f'/api/v1/merchant/agent-runs/{result["run_id"]}', headers=self.consumer_headers).status_code, 403)
        self.assertEqual(self.client.get('/api/v1/merchant/agent-runs/missing', headers=self.merchant_headers).status_code, 404)
        rows = self.client.get('/api/v1/merchant/agent-runs', headers=self.merchant_headers).json()['data']
        self.assertEqual(next(row for row in rows if row['id'] == result['run_id'])['usage']['total_tokens'], 168)
        rule = self.client.post('/api/v1/store/agent/chat', json={'message': '旅行背包'}).json()['data']
        self.assertEqual(self.client.get(f'/api/v1/merchant/agent-runs/{rule["run_id"]}', headers=self.merchant_headers).json()['data']['usage']['total_tokens'], 0)
        with patch.object(integrations, 'QWEN_API_KEY', 'test-key'), \
             patch.object(integrations, 'urlopen', side_effect=OSError('offline')), \
             patch.object(app_module, 'qwen_chat', integrations.qwen_chat):
            fallback = self.client.post('/api/v1/store/agent/chat', json={'message': question}, headers=self.merchant_headers).json()['data']
        fallback_detail = self.client.get(f'/api/v1/merchant/agent-runs/{fallback["run_id"]}', headers=self.merchant_headers).json()['data']
        self.assertIsNone(fallback_detail['usage']['total_tokens'])
        self.assertEqual(fallback_detail['usage']['source'], 'unavailable')
        self.assertTrue(fallback_detail['content_visible'])
        self.assertEqual(fallback_detail['input_text'], question)
        for reported in (None, {"prompt_tokens": 9}):
            response = {**payload, "usage": reported}
            usage = {}
            with patch.object(integrations, 'QWEN_API_KEY', 'test-key'), \
                 patch.object(integrations, 'urlopen', side_effect=lambda *args, **kwargs: io.BytesIO(json.dumps(response).encode())):
                integrations.qwen_chat([{"role": "user", "content": "test"}], usage=usage)
            self.assertIsNone(usage['total_tokens'])
            self.assertEqual(usage['source'], 'unreported')

    def test_incomplete_model_copy_and_legacy_usage_are_not_fabricated(self):
        with patch.object(app_module, 'qwen_chat', return_value='{"description":"测试商品描述内容，缺少完整的翻译。","en":"Title only"}'):
            draft = self.client.post('/api/v1/merchant/listing-drafts/generate', headers=self.merchant_headers,
                                     json={"title": "未完成翻译商品", "description": "人工资料包含具体规格，需要真实翻译后才能使用。", "price_cny": 1000, "stock": 5}).json()['data']
        self.assertEqual(draft['generation_source'], 'local_fallback')
        self.assertEqual(draft['description_translations'], {})
        with patch.object(app_module, 'qwen_chat', return_value='{"description":null,"en":42,"ja":[],"description_translations":null}'):
            malformed = self.client.post('/api/v1/merchant/listing-drafts/generate', headers=self.merchant_headers,
                                         json={"title": "类型错误模型输出", "price_cny": 1000, "stock": 5})
        self.assertEqual(malformed.status_code, 200)
        self.assertEqual(malformed.json()['data']['generation_source'], 'local_fallback')
        conn = app_module.db()
        conn.execute("UPDATE agent_runs SET usage=NULL")
        conn.commit(); conn.close()
        app_module.init_db()
        rows = self.client.get('/api/v1/merchant/agent-runs', headers=self.merchant_headers).json()['data']
        self.assertTrue(rows)
        self.assertIsNone(rows[0]['usage'])
        # Unknown merchant copy must not be overwritten by the seed translation pass.
        conn = app_module.db()
        conn.execute("UPDATE products SET description=?,description_translations='{}' WHERE id=1", ("商家自行编写的最新真实商品说明。",))
        conn.commit(); conn.close()
        app_module.init_db()
        product = self.client.get('/api/v1/store/products/1?lang=en').json()['data']
        self.assertEqual(product['description_zh'], "商家自行编写的最新真实商品说明。")
        self.assertIn('not available yet', product['description'])

    def test_support_respects_market_language_without_model_calls(self):
        with patch.object(app_module, 'qwen_chat', side_effect=AssertionError('Support must not use a model')):
            english = self.ask_support({'message': 'Request a return', 'region': 'US', 'language': 'en'}).json()['data']
            japanese = self.ask_support({'message': '返品したい', 'region': 'JP', 'language': 'ja'}).json()['data']
        self.assertIn('order ID', english['message'])
        self.assertIn('注文番号', japanese['message'])
        self.assertEqual(english['products'], [])
        self.assertEqual(japanese['products'], [])

    def test_guide_retrieval_tracks_subject_and_rejects_untrusted_model_ids(self):
        headphone = self.client.post('/api/v1/store/agent/chat', json={'message': '通勤降噪耳机', 'region': 'CN'}).json()['data']
        self.assertTrue(headphone['products'])
        self.assertTrue(all('耳机' in product['title'] for product in headphone['products']))
        coffee = self.client.post('/api/v1/store/agent/chat', json={'message': '户外咖啡滤杯', 'region': 'CN'}).json()['data']
        self.assertTrue(coffee['products'])
        self.assertTrue(all('咖啡' in product['title'] for product in coffee['products']))
        colloquial = self.client.post('/api/v1/store/agent/chat', json={'message': '我想买个包', 'region': 'CN'}).json()['data']
        self.assertTrue(colloquial['products'])
        self.assertTrue(all('包' in product['title'] for product in colloquial['products']))
        with patch.object(app_module, 'qwen_chat', return_value='{"message":"已找到","product_ids":[999999,true]}'):
            model_result = self.client.post('/api/v1/store/agent/chat', json={'message': '想找一个冷门商品', 'region': 'CN'}).json()['data']
        self.assertEqual(model_result['products'], [])
        self.assertEqual(model_result['retrieval_source'], 'clarification')
        self.assertNotIn('已找到', model_result['message'])

    def bundle_chat(self, message, *, region='CN', language='zh', conversation_id=None):
        response = self.client.post('/api/v1/store/agent/chat',
                                    json={'message': message, 'region': region, 'language': language,
                                          'conversation_id': conversation_id})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['data']

    def test_guide_exclusion_distinguishes_advertised_and_negated_waterproof(self):
        with app_module.db() as conn:
            conn.execute("UPDATE products SET description='适合通勤，不防水。' WHERE id=13")
        conn.close()
        result = self.bundle_chat('不要防水背包，推荐旅行背包')
        self.assertEqual([p['url'] for p in result['products']], ['/#product/13'])
        self.assertNotIn('轻量防水旅行背包', result['message'])
        for text in ('想买防水背包', '想买可以潜水的背包'):
            result = self.bundle_chat(text)
            self.assertEqual((result['match_status'], result['products']), ('no_match', []))

    def test_bundle_exclusion_does_not_infer_product_from_legacy_cards(self):
        first = self.bundle_chat('轻量防水旅行背包')
        self.assertEqual([p['id'] for p in first['products']], [1])
        with app_module.db() as conn:
            conn.execute("""UPDATE conversation_messages SET metadata='{"products":[1]}'
                WHERE conversation_id=? AND role='assistant'""", (first['conversation_id'],))
        conn.close()
        with patch.object(httpx.AsyncClient, 'post', side_effect=AssertionError('Unresolved exclusion must not call model')):
            result = self.bundle_chat('不要刚才那款，两件背包，一件耳机，1000 元', conversation_id=first['conversation_id'])
        self.assertEqual((result['bundle_status'], result['bundle_issue'], result['products']), ('clarification', 'requirements', []))
        self.assertIn('要排除的具体商品', result['message'])

    def bundle_model(self, replies, requests):
        async def complete(url, *, json, headers, timeout):
            requests.append({**json, 'messages': list(json['messages'])})
            reply = next(replies)
            return httpx.Response(200, request=httpx.Request('POST', url), json={
                'model': 'qwen-test', 'usage': {'prompt_tokens': 60, 'completion_tokens': 20, 'total_tokens': 80},
                'choices': [{'message': reply}],
            })
        return patch.object(httpx.AsyncClient, 'post', side_effect=complete)

    def bundle_tool(self, call_id, name, arguments):
        return {'role': 'assistant', 'content': None, 'tool_calls': [{
            'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(arguments)},
        }]}

    def test_bundle_requotes_over_budget_then_returns_checkout_totals(self):
        def items(*ids):
            return [{'product_id': pid, 'quantity': 1} for pid in ids]
        def checkout(*ids):
            return self.client.post('/api/v1/store/cart/preview', json={'region': 'US', 'items': items(*ids)}).json()['data']
        expensive, accepted = checkout(1, 5), checkout(1, 3)
        self.assertGreater(expensive['total'], 10000)
        self.assertLessEqual(accepted['total'], 10000)
        replies = iter([
            self.bundle_tool('search-1', 'search_products', {'queries': ['背包', '耳机', '出差配件']}),
            self.bundle_tool('quote-1', 'quote_bundle', {'items': items(1, 5)}),
            self.bundle_tool('quote-2', 'quote_bundle', {'items': items(1, 3)}),
        ])
        requests = []
        with patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), self.bundle_model(replies, requests):
            result = self.bundle_chat('寄美国、$100 含运税，背包必选、耳机优先、一件出差配件')
        self.assertEqual(result['bundle_status'], 'verified')
        self.assertEqual(result['intent']['region'], 'US')
        self.assertEqual([p['id'] for p in result['products']], [1, 3])
        quote = result['bundle_quote']
        self.assertEqual([(line['product_id'], line['quantity']) for line in quote['items']], [(1, 1), (3, 1)])
        self.assertEqual(quote['currency'], 'USD')
        self.assertEqual({key: quote[key] for key in ('total', 'subtotal', 'shipping', 'tax')},
                         {key: accepted[key] for key in ('total', 'subtotal', 'shipping', 'tax')})
        self.assertEqual({tool['function']['name'] for tool in requests[0]['tools']}, {'search_products', 'quote_bundle'})
        search = json.loads(requests[1]['messages'][-1]['content'])
        self.assertTrue(all(len(group['products']) <= 4 for group in search['results']))
        failed = requests[2]['messages'][-1]
        self.assertEqual(failed['tool_call_id'], 'quote-1')
        self.assertEqual(json.loads(failed['content'])['errors'], ['over_budget'])
        self.assertEqual(json.loads(failed['content'])['total'], expensive['total'])
        runs = self.client.get(f"/api/v1/merchant/agent-runs/{result['run_id']}", headers=self.merchant_headers).json()['data']
        self.assertEqual(runs['usage']['total_tokens'], 240)
        self.assertEqual(result['trace'][1:-1], ['search_products: ok', 'quote_bundle: over_budget', 'quote_bundle: verified'])
        saved = self.client.get(f"/api/v1/store/agent/conversations/{result['conversation_id']}").json()['data']
        self.assertEqual(saved['messages'][-1]['bundle_quote'], quote)
        self.assertEqual(self.client.get('/api/v1/store/cart').json()['data']['items'], [])
        update = self.client.post('/api/v1/store/agent/chat', json={'message': '耳机必选', 'conversation_id': result['conversation_id']}).json()['data']
        self.assertEqual(update['bundle_status'], 'clarification')
        self.assertIsNone(update['bundle_quote'])

    def test_bundle_keeps_required_items_and_ignores_model_success_claim(self):
        search = self.bundle_tool('search', 'search_products', {'queries': ['backpack', 'headphones', 'travel accessory']})
        quote = self.bundle_tool('quote', 'quote_bundle', {'items': [
            {'product_id': 1, 'quantity': 1}, {'product_id': 3, 'quantity': 1},
        ]})
        claim = {'role': 'assistant', 'content': 'Verified; total $1'}
        requests = []
        replies = iter([search, quote, *[claim] * (bundle.MAX_ROUNDS - 2)])
        with patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), self.bundle_model(replies, requests):
            result = self.bundle_chat('Ship to the US, $100 including shipping, backpack required, headphones required', language='en')
        self.assertEqual(result['bundle_status'], 'not_found')
        self.assertIsNone(result['bundle_quote'])
        self.assertFalse(result['products'])
        self.assertNotIn('$1', result['message'])
        self.assertEqual(len(requests), bundle.MAX_ROUNDS)
        self.assertIn('required_items_missing', json.loads(requests[2]['messages'][-1]['content'])['errors'])
        self.assertEqual(requests[3]['messages'][-2:], [claim, {'role': 'user', 'content': '{"errors":["quote_required"]}'}])
        self.assertIn('quote_required', result['trace'][-2])

    def test_bundle_parses_shipping_and_tax_wording_and_trip_context(self):
        search = self.bundle_tool('search', 'search_products', {'queries': ['背包', '耳机']})
        backpack = self.bundle_tool('quote', 'quote_bundle', {'items': [{'product_id': 1, 'quantity': 1}]})
        requested = []
        with patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), self.bundle_model(iter([search, backpack]), requested):
            result = self.bundle_chat('寄美国，预算 100 美元含税和运费，背包必选，优先配耳机')
        self.assertEqual(result['bundle_status'], 'verified')
        self.assertEqual(json.loads(requested[0]['messages'][1]['content']), {
            'region': 'US', 'currency': 'USD', 'budget_minor': 10000, 'required': {'背包': 1}, 'preferred': ['耳机'],
        })
        trip = '去日本出差 5 天，预算 $100 含运费和税，想要背包和耳机'
        requested.clear()
        with patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), self.bundle_model(
                iter([search, *([backpack] * (bundle.MAX_ROUNDS - 1))]), requested):
            trip_result = self.bundle_chat(trip, region='US')
        self.assertEqual(trip_result['bundle_status'], 'not_found')
        self.assertIn('quote_bundle: required_items_missing', trip_result['trace'])
        self.assertEqual(json.loads(requested[0]['messages'][1]['content'])['required'], {'背包': 1, '耳机': 1})
        self.assertEqual(self.bundle_chat(trip)['bundle_issue'], 'currency')
        self.assertEqual(self.bundle_chat(trip, region='JP')['bundle_issue'], 'currency')
        self.assertEqual(self.bundle_chat('寄美国，' + trip, region='CN')['bundle_issue'], 'no_key')
        self.assertEqual(self.bundle_chat('寄美国，预算 100 美元含运费，背包必选')['bundle_issue'], 'no_key')
        self.assertEqual(self.bundle_chat('送料込み、10000 円、バックパック', region='JP')['bundle_issue'], 'no_key')
        unknown = self.bundle_chat('寄美国，预算 100 美元含税和运费，背包必选，量子指南针必选')
        self.assertEqual(unknown['bundle_issue'], 'requirements')
        self.assertEqual(unknown['products'], [])

    def test_bundle_localizes_product_fields_without_changing_checkout_or_history_market(self):
        items = [{'product_id': 1, 'quantity': 1}]
        replies = [
            self.bundle_tool('search', 'search_products', {'queries': ['背包']}),
            self.bundle_tool('quote', 'quote_bundle', {'items': items}),
        ]
        preview = self.client.post('/api/v1/store/cart/preview', json={'region': 'US', 'items': items}).json()['data']
        for language in ('zh', 'ja', 'en'):
            with self.subTest(language=language), patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), self.bundle_model(iter(replies), []):
                result = self.bundle_chat('寄美国，预算 100 美元含税和运费，背包必选', region='JP', language=language)
            expected = self.client.get(f'/api/v1/store/products/1?region=US&lang={language}').json()['data']
            self.assertEqual(result['products'], [expected])
            self.assertEqual(result['bundle_quote']['total'], preview['total'])
            self.assertEqual(result['bundle_quote']['currency'], 'USD')
            history = self.client.get(f"/api/v1/store/agent/conversations/{result['conversation_id']}?region=JP&lang={language}").json()['data']
            saved = history['messages'][-1]
            self.assertEqual(saved['bundle_quote'], result['bundle_quote'])
            current = self.client.get(f'/api/v1/store/products/1?region=JP&lang={language}').json()['data']
            self.assertEqual(saved['products'], [current])
        english = self.client.get('/api/v1/store/products/1?region=US&lang=en').json()['data']
        self.assertEqual(preview['items'][0]['product'], english)

    def test_bundle_routes_shipping_and_browsing_without_the_model(self):
        with patch.object(httpx.AsyncClient, 'post', side_effect=AssertionError('Unexpected model call')):
            for text, region in (('这款背包包邮吗', 'CN'), ('寄美国运费多少钱', 'US')):
                direct = self.bundle_chat(text)
                self.assertEqual(direct['retrieval_source'], 'shipping_rules')
                self.assertEqual(direct['intent']['region'], region)
                self.assertEqual(direct['products'], [])
                currency = app_module.REGIONS[region]['currency']
                units = app_module.CURRENCY_MINOR_UNITS[currency]
                preview = self.client.post('/api/v1/store/cart/preview', json={
                    'region': region, 'items': [{'product_id': 1, 'quantity': 1}],
                }).json()['data']
                self.assertIn(f"{preview['shipping'] / units:.2f} {currency}", direct['message'])
                self.assertIn(f"{app_module.FREE_SHIPPING_MINIMUM[region] / units:.2f} {currency}", direct['message'])
            base = self.bundle_chat('组单，背包必选，耳机优先，总预算 500 元')
            self.assertEqual(base['bundle_issue'], 'no_key')
            def followup(text):
                return self.client.post('/api/v1/store/agent/chat', json={
                    'message': text, 'conversation_id': base['conversation_id'],
                }).json()['data']
            self.assertEqual(followup('预算 300 元？')['retrieval_source'], 'bundle')
            single = followup('预算 300 元的背包')
            self.assertEqual(single['retrieval_source'], 'current_message')
            self.assertTrue(single['products'])
            self.assertTrue(all(p['id'] in {1, 13} and p['price'] <= 30000 for p in single['products']))
            base = self.bundle_chat('组单，背包必选，耳机优先，总预算 500 元')
            self.assertEqual(followup('另外算运费吗')['retrieval_source'], 'shipping_rules')
            browse = self.bundle_chat('背包和耳机')
            self.assertEqual(browse['strategy'], 'direct')
            self.assertTrue(any('背包' in p['title'] for p in browse['products']))
            self.assertTrue(any('耳机' in p['title'] for p in browse['products']))
            self.assertNotIn('bundle_quote', browse)
            self.assertEqual(self.bundle_chat('背包和耳机，100 美元', region='US')['bundle_issue'], 'no_key')

    def test_bundle_quantity_prefixes_use_landed_budget(self):
        search = self.bundle_tool('search', 'search_products', {'queries': ['背包', '耳机']})
        for text, required, items, total in (
            ('两件背包，一件耳机，500 元', {'背包': 2, '耳机': 1},
             [{'product_id': 1, 'quantity': 2}, {'product_id': 5, 'quantity': 1}], 96511),
            ('两件背包，预算 500 元', {'背包': 2}, [{'product_id': 1, 'quantity': 2}], 55414),
        ):
            with self.subTest(text=text):
                preview = self.client.post('/api/v1/store/cart/preview', json={'region': 'CN', 'items': items}).json()['data']
                self.assertEqual(preview['total'], total)
                quote = self.bundle_tool('quote', 'quote_bundle', {'items': items})
                replies = iter([search, quote, *[{'content': 'No alternatives'}] * (bundle.MAX_ROUNDS - 2)])
                requests = []
                with patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), self.bundle_model(replies, requests):
                    result = self.bundle_chat(text)
                self.assertEqual(result['retrieval_source'], 'bundle')
                self.assertEqual(result['bundle_status'], 'not_found')
                self.assertIsNone(result['bundle_quote'])
                self.assertEqual(result['products'], [])
                self.assertEqual(json.loads(requests[0]['messages'][1]['content']), {
                    'region': 'CN', 'currency': 'CNY', 'budget_minor': 50000, 'required': required, 'preferred': [],
                })
                failed_quote = json.loads(requests[2]['messages'][-1]['content'])
                self.assertEqual(failed_quote['errors'], ['over_budget'])
                self.assertEqual(failed_quote['total'], total)
        single = self.bundle_chat('一件背包，预算 300 元')
        self.assertEqual(single['retrieval_source'], 'current_message')
        self.assertEqual([(item['url'], item['price']) for item in single['products']], [('/#product/1', 26900), ('/#product/13', 18900)])

    def test_bundle_budget_revision_and_switch_keep_tasks_separate(self):
        base_prompt = '寄美国、$100 含运税，背包必选、耳机优先、一件出差配件'
        search = self.bundle_tool('search', 'search_products', {'queries': ['背包', '出差配件']})
        quote = self.bundle_tool('quote', 'quote_bundle', {'items': [
            {'product_id': 1, 'quantity': 1}, {'product_id': 3, 'quantity': 1},
        ]})
        for region, language, revision in (('US', 'en', 'Budget $60?'), ('CN', 'zh', '预算降低到 $60')):
            with self.subTest(region=region):
                with patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), self.bundle_model(iter([search, quote]), []):
                    base = self.bundle_chat(base_prompt, region=region, language=language)
                self.assertEqual(base['bundle_quote']['total'], 7106)
                context = {'conversation_id': base['conversation_id'], 'region': region, 'language': language}
                if region == 'US':
                    self.assertEqual(self.bundle_chat('How much is shipping?', **context)['retrieval_source'], 'shipping_rules')
                revised = self.bundle_chat(revision, **context)
                self.assertEqual((revised['retrieval_source'], revised['bundle_status']), ('bundle', 'clarification'))
                self.assertEqual(revised['intent']['region'], 'US')
                self.assertIsNone(revised['bundle_quote'])
                self.assertEqual(revised['products'], [])
                self.assertIn('shipping destination' if language == 'en' else '收货地', revised['message'])
                if region == 'CN':
                    with patch.object(app_module, 'qwen_chat', return_value=None) as model:
                        self.assertEqual(self.bundle_chat('有便宜一点的吗？', **context)['products'], [])
                    model.assert_not_called()
        with patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), self.bundle_model(iter([search, quote]), []):
            base = self.bundle_chat(base_prompt)
        context = {'conversation_id': base['conversation_id']}
        switched = self.bundle_chat('不要背包和出差配件了，改买耳机', **context)
        self.assertEqual(switched['retrieval_source'], 'current_message')
        self.assertEqual([item['url'] for item in switched['products']], ['/#product/5'])
        narrowed = self.bundle_chat('预算 450 元', **context)
        self.assertEqual(narrowed['retrieval_source'], 'conversation_context')
        self.assertEqual([item['url'] for item in narrowed['products']], ['/#product/5'])
        positive = self.bundle_chat('不要收纳袋，背包必选，量子指南针必选，预算 1000 元')
        self.assertEqual((positive['retrieval_source'], positive['bundle_issue']), ('bundle', 'requirements'))

    def test_guide_followup_retains_budget_after_empty_results(self):
        base = self.bundle_chat('耳机，预算 100 元')
        self.assertEqual(base['products'], [])
        context = {'conversation_id': base['conversation_id']}
        for text in ('有便宜一点的吗？', '预算 200 元', '有便宜一点的吗？'):
            followup = self.bundle_chat(text, **context)
            self.assertEqual(followup['retrieval_source'], 'conversation_context')
            self.assertEqual(followup['products'], [])
        raised = self.bundle_chat('预算 450 元', **context)
        self.assertEqual([item['price'] for item in raised['products']], [39900])
        lower = self.bundle_chat('预算 100 元', **context)
        self.assertEqual(lower['products'], [])
        switched = self.bundle_chat('改买背包', **context)
        self.assertEqual(switched['retrieval_source'], 'current_message')
        self.assertEqual([item['url'] for item in switched['products']], ['/#product/1', '/#product/13'])

    def test_guide_open_budget_calls_qwen_with_and_without_glass_history(self):
        with app_module.db() as conn:
            conn.execute("UPDATE products SET title='耐热玻璃杯' WHERE id=6")
            conn.execute("UPDATE products SET price_cny=30000 WHERE id=3")
            conn.execute("UPDATE products SET price_cny=30001 WHERE id=1")
            conn.execute("UPDATE products SET stock=0 WHERE id=2")
            conn.execute("UPDATE products SET status='DRAFT' WHERE id=4")
        conn.close()
        reply = {
            'model': 'qwen-test',
            'usage': {'prompt_tokens': 123, 'completion_tokens': 45, 'total_tokens': 168},
            'choices': [{'message': {'content': json.dumps({
                'intent': 'shopping', 'status': 'matched', 'product_ids': [3, 3, 54],
            })}}],
        }
        prompts = ('我的预算就三百块可以买什么', '我就三百块钱，能买什么？', '我有三百块钱，能买什么？',
                   '预算三百块，有什么可以买的？', '三百块预算能买什么？', '预算300块，能推荐点什么？',
                   '我只有三百块钱，能买啥？', '我只有三百块钱，还有什么商品可以买？',
                   '预算：300元，可以买什么？', '不要玻璃杯了，我的预算就三百块可以买什么')
        for prompt, with_history in ((text, history) for text in prompts for history in (False, True)):
            prior = self.bundle_chat('耐热玻璃杯，预算 200 元') if with_history else None
            if prior:
                self.assertEqual([p['id'] for p in prior['products']], [6])
            with self.subTest(prompt=prompt, glass_history=with_history), \
                 patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), \
                 patch.object(integrations, 'urlopen', return_value=io.BytesIO(json.dumps(reply).encode())) as provider, \
                 patch.object(app_module, 'qwen_chat', integrations.qwen_chat):
                result = self.bundle_chat(prompt, conversation_id=prior['conversation_id'] if prior else None)
                provider.assert_called_once()
                request = json.loads(provider.call_args.args[0].data)
                self.assertEqual([m['role'] for m in request['messages']], ['system', 'user'])
                self.assertIn('30000 CNY', request['messages'][0]['content'])
                current_query = normalize('NFKC', prompt.removeprefix('不要玻璃杯了，')).rstrip('?')
                self.assertEqual(request['messages'][-1]['content'].splitlines()[0], f'用户：{current_query}')
                candidates = json.loads(request['messages'][-1]['content'].splitlines()[-1].split('：', 1)[1])
                self.assertTrue(all(p['currency'] == 'CNY' and p['price'] <= 30000 for p in candidates))
                self.assertIn(3, {p['id'] for p in candidates})
                self.assertEqual((result['strategy'], result['retrieval_source']), ('qwen', 'model_catalog'))
                self.assertEqual(result['memory'], {'history_turns': int(with_history), 'recalled_turns': 0})
                self.assertEqual([p['id'] for p in result['products']], [3, 54])
                self.assertEqual([p['url'] for p in result['products']], ['/#product/3', '/#product/54'])
                for p in result['products']:
                    self.assertEqual(self.client.get(f"/api/v1/store/products/{p['id']}").json()['data'], p)
                self.assertIn('备选', result['message'])
                self.assertNotIn('一起买不超过预算', result['message'])
                self.assertNotIn('bundle_quote', result)
                run = self.client.get(f"/api/v1/merchant/agent-runs/{result['run_id']}", headers=self.merchant_headers).json()['data']
                self.assertEqual(run['usage'], {**reply['usage'], 'model': 'qwen-test', 'source': 'provider'})

    def test_guide_open_budget_uses_exact_market_minor_units(self):
        conn = app_module.db()
        conn.executemany('UPDATE products SET price_cny=? WHERE id=?', [(25602, 4), (25603, 3), (25604, 1)])
        conn.commit(); conn.close()
        for prompt, region, lang, currency, limit, expected in (
            ('预算256.03元可以买什么', 'CN', 'zh', 'CNY', 25603, [3, 4, 54]),
            ('What can I buy for $36?', 'US', 'en', 'USD', 3600, [1, 3, 4]),
            ('What can I buy under $36?', 'US', 'en', 'USD', 3599, [1, 3, 4]),
            ('予算3000円で何が買えますか？', 'JP', 'ja', 'JPY', 3000, [54]),
        ):
            reply = {'choices': [{'message': {'content': json.dumps(
                {'intent': 'shopping', 'status': 'matched', 'product_ids': expected})}}]}
            with self.subTest(region=region), \
                 patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), \
                 patch.object(integrations, 'urlopen', return_value=io.BytesIO(json.dumps(reply).encode())) as provider, \
                 patch.object(app_module, 'qwen_chat', integrations.qwen_chat):
                result = self.bundle_chat(prompt, region=region, language=lang)
                provider.assert_called_once()
                messages = json.loads(provider.call_args.args[0].data)['messages']
                self.assertIn(f'{limit} {currency}', messages[0]['content'])
                candidates = json.loads(messages[-1]['content'].splitlines()[-1].split('：', 1)[1])
                self.assertEqual([p['id'] for p in result['products']], expected)
                self.assertTrue(all(p['currency'] == currency and p['price'] <= limit for p in candidates))
                if region == 'CN':
                    self.assertEqual({p['price'] for p in candidates if p['id'] in {1, 3, 4}}, {25602, 25603})
                    self.assertEqual([p['price'] for p in result['products'][:2]], [25603, 25602])

    def test_guide_open_budget_exact_price_followup_reads_new_and_legacy_history(self):
        with app_module.db() as conn:
            conn.executemany('UPDATE products SET price_cny=? WHERE id=?', [(25603, 3), (25604, 1)])
        conn.close()
        reply = {'choices': [{'message': {'content': '{"intent":"shopping","status":"matched","product_ids":[3]}'}}]}
        with patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), \
             patch.object(integrations, 'urlopen', side_effect=lambda *args, **kwargs: io.BytesIO(json.dumps(reply).encode())) as provider, \
             patch.object(app_module, 'qwen_chat', integrations.qwen_chat):
            for legacy in (False, True):
                with self.subTest(legacy=legacy):
                    first = self.bundle_chat('预算256.03元可以买什么？')
                    cid = first['conversation_id']
                    self.assertEqual([(p['id'], p['price']) for p in first['products']], [(3, 25603)])
                    saved = self.client.get(f'/api/v1/store/agent/conversations/{cid}').json()['data']['messages'][-1]
                    self.assertEqual(saved['metadata']['guide_budget'], '256.03')
                    if legacy:
                        with app_module.db() as conn:
                            conn.execute("""UPDATE conversation_messages
                                            SET metadata=json_set(json_remove(metadata, '$.guide_topic', '$.guide_limit',
                                                '$.guide_checks', '$.guide_exclusions'), '$.guide_budget', 256.03)
                                            WHERE conversation_id=? AND role='assistant'""", (cid,))
                        conn.close()
                    before = provider.call_count
                    followup = self.bundle_chat('这款多少钱？', conversation_id=cid)
                    self.assertEqual(provider.call_count, before)
                    self.assertEqual((followup['strategy'], followup['retrieval_source']), ('direct', 'conversation_context'))
                    self.assertEqual(followup['products'], first['products'])
                    self.assertEqual(followup['products'][0]['url'], '/#product/3')
                    self.assertIn('256.03', followup['message'])

    def test_guide_fuzzy_model_cannot_exceed_explicit_budget(self):
        with app_module.db() as conn:
            conn.execute('UPDATE products SET price_cny=30001 WHERE id=1')
        conn.close()
        for content in ('{"intent":"shopping","status":"matched","product_ids":[1,3]}', '折叠速干旅行毛巾，预算 1 元'):
            reply = {'choices': [{'message': {'content': content}}]}
            with self.subTest(content=content), \
                 patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), \
                 patch.object(integrations, 'urlopen', return_value=io.BytesIO(json.dumps(reply).encode())) as provider, \
                 patch.object(app_module, 'qwen_chat', integrations.qwen_chat):
                result = self.bundle_chat('预算：300元，想找份礼物')
                provider.assert_called_once()
                messages = json.loads(provider.call_args.args[0].data)['messages']
                candidates = json.loads(messages[-1]['content'].splitlines()[-1].split('：', 1)[1])
                self.assertTrue(candidates)
                self.assertTrue(all(p['currency'] == 'CNY' and p['price'] <= 30000 for p in candidates))
                self.assertEqual((result['strategy'], result['model_issue'], result['products']),
                                 ('local_fallback', 'invalid_response', []))

    def test_guide_open_budget_clarifies_explicit_currency_mismatch_offline(self):
        prior = self.bundle_chat('旅行便携咖啡滤杯')
        for prompt in ('预算300美元可以买什么？', 'What can I buy for $300?', '预算$300元可以买什么？'):
            for cid in (None, prior['conversation_id']):
                with self.subTest(prompt=prompt, history=bool(cid)), \
                     patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), \
                     patch.object(integrations, 'urlopen', side_effect=AssertionError('Unexpected HTTP call')), \
                     patch.object(app_module, 'qwen_chat', integrations.qwen_chat):
                    result = self.bundle_chat(prompt, conversation_id=cid)
                    self.assertEqual((result['strategy'], result['retrieval_source']), ('direct', 'clarification'))
                    self.assertEqual(result['products'], [])
                    self.assertIn('预算币种与收货市场不一致', result['message'])
                    self.assertNotIn('bundle_quote', result)

    def test_guide_open_budget_keeps_specific_product_reference_and_bundle_routes(self):
        with patch.object(app_module, 'qwen_chat', side_effect=AssertionError('Unexpected guide model call')):
            single = self.bundle_chat('旅行便携咖啡滤杯多少钱？')
            self.assertEqual((single['strategy'], single['retrieval_source']), ('direct', 'current_message'))
            followup = self.bundle_chat('这款三百块能买到吗？', conversation_id=single['conversation_id'])
            self.assertEqual((followup['strategy'], followup['retrieval_source']), ('direct', 'conversation_context'))
            self.assertEqual([p['id'] for p in followup['products']], [6])
            followup = self.bundle_chat('刚才那款，预算三百块，能推荐点什么？', conversation_id=single['conversation_id'])
            self.assertEqual((followup['strategy'], followup['retrieval_source']), ('direct', 'conversation_context'))
            specific = self.bundle_chat('预算300块，能推荐点什么背包？')
            self.assertEqual((specific['strategy'], specific['retrieval_source']), ('direct', 'current_message'))
            bundle_turn = self.bundle_chat('两件背包，一件耳机，500 元')
            self.assertEqual((bundle_turn['retrieval_source'], bundle_turn['bundle_issue']), ('bundle', 'no_key'))
            revision = self.bundle_chat('预算调整到 300 元', conversation_id=bundle_turn['conversation_id'])
            self.assertEqual((revision['retrieval_source'], revision['bundle_issue']), ('bundle', 'requirements'))
            landed = self.bundle_chat('我的预算就三百块可以买什么，含运税')
            self.assertEqual((landed['retrieval_source'], landed['products']), ('bundle', []))

    def test_guide_open_budget_degrades_without_reusing_history(self):
        prior = self.bundle_chat('旅行便携咖啡滤杯')
        for configured, source in (('', 'local_fallback'), ('synthetic-test-key', 'unavailable')):
            with self.subTest(source=source), \
                 patch.object(app_module, 'qwen_chat', integrations.qwen_chat), \
                 patch.object(integrations, 'QWEN_API_KEY', configured), \
                 patch.object(integrations, 'urlopen', side_effect=OSError('offline')) as provider:
                result = self.bundle_chat('我的预算就三百块可以买什么', conversation_id=prior['conversation_id'])
                self.assertEqual(provider.call_count, int(bool(configured)))
                self.assertEqual((result['strategy'], result['retrieval_source']), ('local_fallback', 'clarification'))
                self.assertEqual(result['products'], [])
                self.assertIn('暂时', result['message'])
                run = self.client.get(f"/api/v1/merchant/agent-runs/{result['run_id']}", headers=self.merchant_headers).json()['data']
                self.assertEqual(run['usage']['source'], source)

    def test_bundle_english_shipping_destination_and_quote(self):
        for text in ('What is the shipping cost to Japan?', 'How much is shipping to Japan?',
                     'What is the delivery fee to Japan?'):
            result = self.bundle_chat(text, region='US', language='en')
            self.assertEqual((result['retrieval_source'], result['intent']['region']), ('shipping_rules', 'JP'))
            self.assertIn('1500 JPY', result['message'])
            self.assertIn('18000 JPY', result['message'])
        search = self.bundle_tool('search', 'search_products', {'queries': ['backpack', 'headphones']})
        quote = self.bundle_tool('quote', 'quote_bundle', {'items': [{'product_id': 1, 'quantity': 1}]})
        requests = []
        with patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), self.bundle_model(iter([search, quote]), requests):
            result = self.bundle_chat('Shipping to the US, $100 including shipping, backpack required, headphones optional',
                                      region='US', language='en')
        self.assertEqual((result['retrieval_source'], result['bundle_status']), ('bundle', 'verified'))
        self.assertEqual(json.loads(requests[0]['messages'][1]['content']), {
            'region': 'US', 'currency': 'USD', 'budget_minor': 10000, 'required': {'backpack': 1}, 'preferred': ['headphones'],
        })

    def test_bundle_rechecks_stock_and_exact_quantity(self):
        def replies():
            yield self.bundle_tool('search', 'search_products', {'queries': ['背包', '出差配件']})
            with app_module.db() as conn:
                conn.execute("UPDATE products SET stock=1 WHERE id=1")
            for qty in (2, 1):
                yield self.bundle_tool(f'quote-{qty}', 'quote_bundle', {'items': [
                    {'product_id': 1, 'quantity': qty}, {'product_id': 3, 'quantity': 1},
                ]})
            for _ in range(bundle.MAX_ROUNDS - 3):
                yield {'content': 'No more options'}
        requests = []
        with patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), self.bundle_model(replies(), requests):
            result = self.bundle_chat('寄美国、总预算 $200、两件背包必选、一件出差配件')
        self.assertEqual(result['bundle_status'], 'not_found')
        self.assertIn('quote_bundle: insufficient_stock', result['trace'])
        self.assertIn('quote_bundle: required_items_missing', result['trace'])

    def test_bundle_clarifies_and_degrades_without_claiming_a_quote(self):
        with patch.object(httpx.AsyncClient, 'post', side_effect=AssertionError('Unexpected model call')):
            simple = self.bundle_chat('What is the price of the travel backpack?', region='US', language='en')
            self.assertEqual(simple['strategy'], 'direct')
            self.assertTrue(simple['products'])
            coffee = self.bundle_chat('挂耳咖啡组合装还有库存吗？')
            self.assertEqual(coffee['strategy'], 'direct')
            self.assertTrue(coffee['products'])
            for text, issue in (
                ('寄美国、$100 含运税、背包必选、一件出差配件', 'no_key'),
                ('寄美国、CNY 100 含运税、背包必选', 'currency'),
                ('寄美国、总预算待定、背包必选', 'budget'),
                ('寄美国、$100 含运税、背包必选、必须明天送到', 'requirements'),
            ):
                result = self.bundle_chat(text)
                self.assertEqual(result['bundle_issue'], issue)
                self.assertIsNone(result['bundle_quote'])
                self.assertEqual(result['products'], [])
            eligible = self.bundle_chat('寄美国、$100 含运税、背包必选')
            self.assertEqual(eligible['strategy'], 'local_fallback')
            self.assertIn('本地模式', eligible['message'])
        async def slow(*args, **kwargs):
            await asyncio.sleep(2)
        with patch.object(integrations, 'QWEN_API_KEY', 'synthetic-test-key'), \
                patch.object(bundle, 'TOTAL_TIMEOUT', 0.02), \
                patch.object(httpx.AsyncClient, 'post', side_effect=slow):
            timeout = self.bundle_chat('寄美国、$100 含运税、背包必选')
        self.assertEqual(timeout['bundle_issue'], 'timeout')
        self.assertIsNone(timeout['bundle_quote'])

    def test_english_order_and_tracking_still_use_support(self):
        order = self.client.post('/api/v1/store/orders', json={
            'items': [{'product_id': 1, 'quantity': 1}], 'customer_name': 'Synthetic customer',
            'address': 'Synthetic address', 'email': 'demo@example.com',
        }).json()['data']
        self.client.patch(f"/api/v1/merchant/orders/{order['id']}/shipment", headers=self.merchant_headers,
                          json={'carrier': 'Test carrier', 'tracking_number': 'SF123456789'})
        for text, intent in (('Where is my order?', 'order'), ('Track shipping for SF123456789', 'logistics')):
            guide = self.bundle_chat(text, language='en')
            self.assertEqual(guide['retrieval_source'], 'scope_boundary')
            support = self.ask_support({'message': text, 'language': 'en', 'order_id': order['id'] if intent == 'order' else None})
            result = support.json()['data']
            self.assertEqual(result['intent']['type'], intent)
            self.assertEqual(result['intent']['order_id'], order['id'])

    def test_guide_uses_dynamic_catalog_followup_budget_and_stock(self):
        created = self.client.post('/api/v1/merchant/products', headers=self.merchant_headers,
            json={'title': '便携观星望远镜', 'description': '适合户外观星的便携望远镜，可用于观察星空。',
                  'category': '运动户外', 'price_cny': 19900,
                  'stock': 3, 'status': 'ACTIVE', 'images': PRODUCT_IMAGES, 'tags': ['观星'],
                  'translations': {'en': 'Stargazing Telescope', 'ja': '星空観測望遠鏡'}})
        self.assertEqual(created.status_code, 200)
        pid = created.json()['data']['id']
        first = self.client.post('/api/v1/store/agent/chat', json={'message': '我想买观星望远镜'}).json()['data']
        self.assertEqual([p['id'] for p in first['products']], [pid])
        followup = self.client.post('/api/v1/store/agent/chat',
            json={'message': '预算100元以内', 'conversation_id': first['conversation_id']}).json()['data']
        self.assertEqual(followup['retrieval_source'], 'conversation_context')
        self.assertEqual(followup['products'], [])
        switched = self.client.post('/api/v1/store/agent/chat',
            json={'message': '不要望远镜，改买园艺浇水壶', 'conversation_id': first['conversation_id']}).json()['data']
        self.assertEqual([p['title'] for p in switched['products']], ['园艺浇水壶'])
        for region, language, message, currency in (
                ('US', 'en', 'Stargazing Telescope', 'USD'), ('JP', 'ja', '星空観測望遠鏡', 'JPY')):
            result = self.client.post('/api/v1/store/agent/chat',
                json={'message': message, 'region': region, 'language': language}).json()['data']
            self.assertEqual([p['id'] for p in result['products']], [pid])
            self.assertEqual(result['products'][0]['currency'], currency)
        conn = app_module.db()
        conn.execute('UPDATE products SET stock=0 WHERE id=?', (pid,))
        conn.commit(); conn.close()
        result = self.client.post('/api/v1/store/agent/chat', json={'message': '观星望远镜'}).json()['data']
        self.assertEqual(result['products'], [])
        self.assertEqual(result['strategy'], 'direct')

    def test_guide_model_catalog_filters_ids_and_clarifies_without_matches(self):
        conn = app_module.db()
        conn.execute("UPDATE products SET stock=0 WHERE id=1")
        conn.execute("UPDATE products SET status='DRAFT' WHERE id=2")
        conn.execute("UPDATE products SET status='DELETED' WHERE id=3")
        conn.commit(); conn.close()
        with patch.object(app_module, 'qwen_chat',
                return_value='{"intent":"shopping","status":"matched","product_ids":[54,54]}') as mocked:
            result = self.client.post('/api/v1/store/agent/chat', json={'message': '阳台植物口渴了怎么办'}).json()['data']
            self.assertEqual([p['id'] for p in result['products']], [54])
            self.assertEqual(result['products'][0]['url'], '/#product/54')
            self.assertEqual(result['retrieval_source'], 'model_catalog')
            self.assertIn('园艺浇水壶', mocked.call_args[0][0][-1]['content'])
        followup = self.client.post('/api/v1/store/agent/chat',
            json={'message': '这款多少钱', 'conversation_id': result['conversation_id']}).json()['data']
        self.assertEqual([p['id'] for p in followup['products']], [54])
        self.assertEqual(followup['retrieval_source'], 'conversation_context')
        with patch.object(app_module, 'qwen_chat', return_value='建议选择园艺浇水壶。'):
            plain = self.client.post('/api/v1/store/agent/chat', json={'message': '阳台植物口渴了怎么办'}).json()['data']
            self.assertEqual((plain['products'], plain['model_issue']), ([], 'invalid_response'))
        empty = self.client.post('/api/v1/store/agent/chat', json={'message': '我还没有想好买什么'}).json()['data']
        self.assertEqual(empty['products'], [])
        self.assertEqual(empty['retrieval_source'], 'clarification')

    def test_chat_experience_model_copy_uses_only_final_cards(self):
        with patch.object(app_module, 'qwen_chat', return_value=json.dumps({
                'intent': 'shopping', 'status': 'matched', 'product_ids': [54, 54, 51, 49, 4]})):
            result = self.bundle_chat('想买份礼物')
        self.assertEqual(result['match_status'], 'matched')
        self.assertEqual([item['id'] for item in result['products']], [54, 51, 49])
        copy = result['message']
        self.assertEqual(sorted(result['products'], key=lambda p: copy.index(p['title'])), result['products'])
        self.assertNotIn('虚构商品', copy)
        self.assertNotIn('折叠速干旅行毛巾', copy)
        saved = self.client.get(f"/api/v1/store/agent/conversations/{result['conversation_id']}").json()['data']['messages'][-1]
        self.assertEqual((saved['content'], saved['products']), (copy, result['products']))

    def test_chat_experience_complete_catalog_exact_market_and_history(self):
        with app_module.db() as conn:
            conn.executemany('UPDATE products SET price_cny=? WHERE id=?', [(30000, 1), (30001, 3), (25603, 50), (25604, 51)])
            conn.execute("UPDATE products SET status='DRAFT' WHERE id=53")
            conn.execute("UPDATE products SET stock=0 WHERE id=54")
        conn.close()
        with patch.object(app_module, 'qwen_chat', side_effect=AssertionError('Catalog lists do not need the model')):
            for text, region, language, limit, market in (
                ('罗列所有三百块以下的东西', 'CN', 'zh', 30000, 'CN'),
                ('罗列所有三百快以下的东西', 'CN', 'zh', 30000, 'CN'),
                ('请列出所有售价在三百块以下的东西', 'CN', 'zh', 30000, 'CN'),
                ('列出全部256.03元以内的商品', 'CN', 'zh', 25603, 'CN'),
                ('Could you show me all items priced under $42?', 'US', 'en', 4199, 'US'),
                ('Show all products under 42 dollars, ship to the US', 'CN', 'en', 4199, 'US'),
                ('予算3000円以下の商品をすべて表示して', 'JP', 'ja', 3000, 'JP'),
            ):
                with self.subTest(text=text):
                    catalog = self.client.get(f'/api/v1/store/products?region={market}&lang={language}').json()['data']
                    matches = sorted((p for p in catalog if p['stock'] > 0 and p['price'] <= limit),
                                     key=lambda p: (p['price'], p['id']))
                    result = self.bundle_chat(text, region=region, language=language)
                    self.assertEqual((result['retrieval_source'], result['intent']['region']), ('catalog_list', market))
                    self.assertEqual((result['match_count'], result['products']), (len(matches), matches[:20]))
                    self.assertEqual(sorted(result['products'], key=lambda p: result['message'].index(p['title'])), matches[:20])
                    if len(matches) > 20:
                        self.assertIn('20', result['message'])
                    if market == 'CN' and limit == 30000:
                        self.assertIn(1, [p['id'] for p in matches])
                        self.assertNotIn(3, [p['id'] for p in matches])
            result = self.bundle_chat('列出全部商品')
            shown = result['products'][0]
            with app_module.db() as conn:
                conn.execute('UPDATE products SET stock=0 WHERE id=?', (shown['id'],))
            conn.close()
            saved = self.client.get(f"/api/v1/store/agent/conversations/{result['conversation_id']}").json()['data']['messages'][-1]
            self.assertEqual(saved['products'], result['products'][1:])
            self.assertNotIn(shown['title'], saved['content'])
            self.assertIn('当时共有', saved['content'])
            conflict = self.bundle_chat('List all products under $50')
            self.assertEqual((conflict['match_status'], conflict['match_count'], conflict['products']), ('need_clarification', None, []))
            self.assertIn('币种', conflict['message'])
            invalid = self.bundle_chat('List all products under ¥1.01', region='JP', language='en')
            self.assertEqual((invalid['match_status'], invalid['match_count']), ('need_clarification', None))
            for text, ids in (('展示全部防泼水背包', [1]), ('列出所有快充数据线', []),
                              ('List all noise-cancelling headphones', [5]),
                              ('列出全部售价在500元以下的防泼水背包和降噪耳机', [1, 5]), ('全商品を表示', None)):
                result = self.bundle_chat(text)
                self.assertEqual(result['retrieval_source'], 'catalog_list')
                if ids is not None:
                    self.assertEqual([p['id'] for p in result['products']], ids)
                    self.assertEqual(result['match_count'], len(ids))

    def test_chat_experience_active_headphones_match_without_key(self):
        with patch.object(app_module, 'qwen_chat', side_effect=AssertionError('Explicit headphones are matched locally')):
            for text in ('适合通勤的降噪耳机', '在地铁上听歌想隔绝噪音', 'Noise-cancelling headsets for commuting',
                         'ノイズキャンセリングイヤホンを探しています'):
                result = self.bundle_chat(text)
                self.assertEqual(result['match_status'], 'matched')
                self.assertEqual([p['id'] for p in result['products']], [5])
            for text in ('耳机预算300元', '找适合通勤的处方药', '我想找耳机保护壳', '想买降噪耳机，预算300快以下'):
                result = self.bundle_chat(text)
                self.assertEqual((result['match_status'], result['products']), ('no_match', []))

    def test_chat_experience_draft_headphones_and_genuine_clarification(self):
        with app_module.db() as conn:
            conn.execute("UPDATE products SET status='DRAFT' WHERE id=5")
        conn.close()
        with patch.object(app_module, 'qwen_chat', return_value='{"status":"matched","product_ids":[5,1]}') as model:
            result = self.bundle_chat('适合通勤的降噪耳机')
            model.assert_not_called()
        self.assertEqual((result['match_status'], result['products']), ('no_match', []))
        self.assertIn('暂时没有符合', result['message'])
        for absent in ('草稿', '库存', '哪类商品', '/#product/5'):
            self.assertNotIn(absent, result['message'])
        unclear = self.bundle_chat('我还没想好要买什么')
        self.assertEqual((unclear['match_status'], unclear['strategy'], unclear['products']), ('need_clarification', 'direct', []))
        with patch.object(app_module, 'qwen_chat', return_value='{"intent":"shopping","status":"matched","product_ids":[5,99999]}'):
            invalid = self.bundle_chat('想找份礼物')
        self.assertEqual((invalid['match_status'], invalid['products']), ('unavailable', []))

    def test_chat_experience_utc_times_on_success_and_history(self):
        def check(data):
            received, answered = [datetime.fromisoformat(data[key]) for key in ('user_created_at', 'created_at')]
            self.assertEqual((received.utcoffset(), answered.utcoffset()), (timedelta(0), timedelta(0)))
            self.assertLess(received, answered)
            if data['conversation_id']:
                history = self.client.get(f"/api/v1/store/agent/conversations/{data['conversation_id']}").json()['data']
                self.assertEqual([row['created_at'] for row in history['messages'][-2:]], [data['user_created_at'], data['created_at']])
                self.assertEqual(history['updated_at'], data['created_at'])

        for text in ('背包', '列出全部商品', '耳机预算一元', 'What is the shipping cost to Japan?',
                     '我要退货', '预算300美元可以买什么？', '两件背包，一件耳机，500元', '我还没想好要买什么'):
            with self.subTest(text=text):
                check(self.bundle_chat(text))
        for text in ('我要退货', '想买耳机'):
            check(self.ask_support({'message': text}).json()['data'])
        anonymous = self.client.post('/api/v1/store/agent/chat', headers={'Authorization': ''}, json={'message': '背包'}).json()['data']
        self.assertIsNone(anonymous['conversation_id'])
        check(anonymous)
        error = self.client.post('/api/v1/store/agent/support', json={'message': '我要退货', 'email': 'wrong@example.com'})
        self.assertEqual(error.status_code, 403)
        self.assertNotIn('created_at', error.json())

    def test_guide_product_links_restore_current_catalog_and_omit_unpublished_products(self):
        result = self.client.post('/api/v1/store/agent/chat', json={'message': '轻量防水旅行背包'}).json()['data']
        self.assertEqual([p['id'] for p in result['products']], [1])
        self.assertEqual(result['products'][0]['url'], '/#product/1')
        cid = result['conversation_id']
        response = self.client.get(f'/api/v1/store/agent/conversations/{cid}?region=US&lang=en')
        self.assertEqual(response.status_code, 200)
        messages = response.json()['data']['messages']
        self.assertEqual(messages[0]['products'], [])
        linked_product = messages[-1]['products'][0]
        self.assertEqual(linked_product['url'], '/#product/1')
        self.assertEqual(linked_product['currency'], 'USD')
        self.assertIn(linked_product['title'], messages[-1]['content'])
        self.assertEqual(linked_product, self.client.get('/api/v1/store/products/1?region=US&lang=en').json()['data'])
        saved = self.client.patch('/api/v1/merchant/products/1', headers=self.merchant_headers,
            json={'expected_version': linked_product['version'], 'price_cny': 32900}).json()['data']
        refreshed = self.client.get(f'/api/v1/store/agent/conversations/{cid}').json()['data']['messages'][-1]
        self.assertEqual(refreshed['products'][0]['price'], 32900)
        self.assertEqual(self.client.patch('/api/v1/merchant/products/1/status', headers=self.merchant_headers,
            json={'expected_version': saved['version'], 'status': 'DRAFT'}).status_code, 200)
        unavailable = self.client.get(f'/api/v1/store/agent/conversations/{cid}').json()['data']['messages'][-1]
        self.assertEqual(unavailable['products'], [])
        self.assertEqual(unavailable['metadata']['products'], [1])
        self.assertNotIn(result['products'][0]['title'], unavailable['content'])
        self.assertEqual(self.client.get('/api/v1/store/products/1').status_code, 404)
        self.assertEqual(self.client.get(f'/api/v1/store/agent/conversations/{cid}?region=INVALID').status_code, 400)
        support = self.ask_support({'message': '我要退货'}).json()['data']
        support_messages = self.client.get(f'/api/v1/store/agent/conversations/{support["conversation_id"]}').json()['data']['messages']
        self.assertTrue(all(message['products'] == [] for message in support_messages))

    def test_screenshot_support_sequence_never_retrieves_products(self):
        first = self.ask_support({'message': '我要退货'}).json()['data']
        cid = first['conversation_id']
        with patch.object(app_module, 'list_products', side_effect=AssertionError('客服不应读取商品目录')), \
             patch.object(app_module, 'qwen_chat', side_effect=AssertionError('明确客服意图不应调用导购模型')):
            for text, intent in [('999999999999这个是订单号', 'return'), ('我想要退款', 'refund'), ('我要退货', 'return'), ('买了不合适', 'return'), ('不想买了', 'return'), ('继续', 'return')]:
                result = self.ask_support({'message': text, 'conversation_id': cid}).json()['data']
                self.assertEqual(result['intent']['type'], intent)
                self.assertEqual(result['intent']['order_id'], '999999999999')
                self.assertEqual(result['products'], [])
                self.assertIn('未找到编号', result['message'])
                self.assertIn('位数须一致', result['message'])
                self.assertNotIn('选到合适商品', result['message'])
        detail = self.client.get(f'/api/v1/store/agent/conversations/{cid}').json()['data']
        self.assertEqual(detail['messages'][-1]['metadata']['business_intent'], 'return')
        self.assertEqual(detail['messages'][-1]['metadata']['order_id'], '999999999999')
        conn = app_module.db()
        self.assertEqual(conn.execute("SELECT agent_type FROM agent_runs WHERE id=?", (result['run_id'],)).fetchone()['agent_type'], 'customer_service')
        conn.close()
        self.assertEqual(self.client.post('/api/v1/store/agent/chat', json={'message': '买耳机', 'conversation_id': cid}).status_code, 409)
        boundary = self.ask_support({'message': '不退款了，想买降噪耳机', 'conversation_id': cid}).json()['data']
        self.assertEqual(boundary['products'], [])
        self.assertIn('商品导购', boundary['message'])
        switched = self.client.post('/api/v1/store/agent/chat', json={'message': '想买降噪耳机，预算100000元'}).json()['data']
        self.assertEqual(switched['intent']['type'], 'shopping')
        self.assertTrue(all('耳机' in p['title_zh'] for p in switched['products']))
        self.assertTrue(switched['products'])

    def test_support_entry_points_share_owned_order_and_persistent_context(self):
        order = self.client.post('/api/v1/store/orders', json={
            'items': [{'product_id': 1, 'quantity': 1}], 'customer_name': '客服回归',
            'address': '上海市浦东新区1号', 'email': 'demo@example.com'}).json()['data']
        support = self.client.post('/api/v1/store/agent/support', json={
            'message': '我的包裹到哪里了？', 'email': 'demo@example.com', 'order_id': order['id']}).json()['data']
        self.assertIn('已付款', support['message'])
        cid = support['conversation_id']
        result = self.ask_support({
            'message': '我想要退款', 'conversation_id': cid}).json()['data']
        self.assertIn(order['id'], result['message'])
        self.assertIn('申请退货', result['message'])
        self.assertEqual(result['products'], [])
        # Chat only reads; it must not submit an application or refund.
        self.assertEqual(self.client.get('/api/v1/store/returns').json()['data'], [])
        self.assertEqual(self.client.get('/api/v1/store/orders').json()['data'][0]['status'], 'PAID')
        other = self.register_user({'email': 'support-other@example.com', 'password': 'supportpass123', 'display_name': '其他消费者'}).json()['data']
        other_headers = {'Authorization': 'Bearer ' + other['token']}
        foreign = self.ask_support({'message': f"{order['id']} 我要退款"}, other_headers).json()['data']
        missing = self.ask_support({'message': 'CB-0000-FFFFFF 我要退款'}, other_headers).json()['data']
        self.assertEqual(foreign['sources'], [])
        self.assertEqual(missing['sources'], [])
        self.assertEqual(foreign['message'].replace(order['id'], 'ID'), missing['message'].replace('CB-0000-FFFFFF', 'ID'))
        self.assertEqual(self.ask_support({'message': '我要退款', 'conversation_id': cid}, other_headers).status_code, 404)
        self.assertEqual(self.client.post('/api/v1/store/agent/support', headers=other_headers,
            json={'message': '退款', 'email': 'demo@example.com', 'order_id': order['id']}).status_code, 403)

    def test_support_reports_return_lifecycle_and_reuses_eligibility_rules(self):
        order = self.client.post('/api/v1/store/orders', json={
            'items': [{'product_id': 1, 'quantity': 1}], 'customer_name': '售后回归',
            'address': '上海市浦东新区1号', 'email': 'demo@example.com'}).json()['data']
        first = self.ask_support({'message': '我要退款'}).json()['data']
        self.assertIn('请提供', first['message'])
        cid = first['conversation_id']
        def ask(text='现在进度呢'):
            response = self.ask_support({'message': text, 'conversation_id': cid})
            self.assertEqual(response.status_code, 200)
            return response.json()['data']['message']
        self.assertIn('申请退货', ask(order['id']))
        ret = self.client.post(f"/api/v1/store/orders/{order['id']}/returns", json={'reason': '尺寸不合适', 'email': 'demo@example.com'}).json()['data']
        self.assertIn('待商家审核', ask())
        self.assertEqual(self.client.patch(f"/api/v1/merchant/returns/{ret['id']}/review", headers=self.merchant_headers,
            json={'decision': 'REJECTED', 'note': '请补充商品情况', 'expected_version': 1}).status_code, 200)
        self.assertIn('请补充商品情况', ask())
        ret = self.client.post(f"/api/v1/store/orders/{order['id']}/returns", json={'reason': '商品尺寸有误', 'email': 'demo@example.com'}).json()['data']
        self.assertEqual(self.client.patch(f"/api/v1/merchant/returns/{ret['id']}/review", headers=self.merchant_headers,
            json={'decision': 'APPROVED', 'note': '情况属实通过', 'expected_version': 1}).status_code, 200)
        self.assertIn('等待商家处理模拟退款', ask())
        self.assertEqual(self.client.post(f"/api/v1/merchant/returns/{ret['id']}/refund", headers=self.merchant_headers,
            json={'restock': True, 'note': '整单模拟退款', 'expected_version': 2}).status_code, 200)
        self.assertIn('已完成模拟退款', ask())
        records = self.client.get('/api/v1/store/returns').json()['data']
        self.assertEqual(records[0]['id'], ret['id'])
        self.assertEqual(records[0]['status'], 'REFUNDED')
        # Expired completed orders use the very same rule as submission.
        expired = self.client.post('/api/v1/store/orders', json={
            'items': [{'product_id': 1, 'quantity': 1}], 'customer_name': '超期售后回归',
            'address': '上海市浦东新区1号', 'email': 'demo@example.com'}).json()['data']
        conn = app_module.db()
        conn.execute("UPDATE orders SET status='COMPLETED',updated_at=? WHERE id=?",
            ((datetime.now(timezone.utc) - timedelta(days=8)).isoformat(), expired['id']))
        conn.commit(); conn.close()
        self.assertIn('超过签收后 7 天', ask(expired['id']))
        self.assertEqual(self.client.post(f"/api/v1/store/orders/{expired['id']}/returns",
            json={'reason': '商品尺寸有误', 'email': 'demo@example.com'}).status_code, 409)

    def test_support_identity_and_task_boundaries(self):
        for headers, status in (({'Authorization': ''}, 401), (self.merchant_headers, 403)):
            response = self.client.post('/api/v1/store/agent/support', headers=headers,
                json={'message': '背包退款，订单999999999999', 'email': 'demo@example.com'})
            self.assertEqual(response.status_code, status)
        first = self.ask_support({'message': '我要退货'}).json()['data']
        cid = first['conversation_id']
        self.assertEqual(self.client.post('/api/v1/store/agent/chat', json={'message': '继续', 'conversation_id': cid}).status_code, 409)
        guide = self.client.post('/api/v1/store/agent/chat', json={'message': '我要退货'}).json()['data']
        self.assertEqual(guide['retrieval_source'], 'scope_boundary')
        self.assertEqual(guide['products'], [])
        self.assertIn('售后客服', guide['message'])
        self.assertEqual(self.ask_support({'message': '继续', 'conversation_id': guide['conversation_id']}).status_code, 409)
        self.assertEqual(self.client.get('/api/v1/store/agent/conversations?channel=support').json()['data'][0]['id'], cid)
        self.assertEqual(self.client.get('/api/v1/store/agent/conversations?channel=shopping').json()['data'][0]['id'], guide['conversation_id'])
        with patch.object(app_module, 'qwen_chat', return_value=None) as model:
            result = self.client.post('/api/v1/store/agent/chat',
                json={'message': '想买份礼物'}).json()['data']
            self.assertEqual(result['intent']['type'], 'shopping')
            self.assertFalse(any('我要退货' in turn['content'] for turn in model.call_args[0][0]))
            self.assertTrue(all(set(turn) == {'role', 'content'} for turn in model.call_args[0][0]))
        result = self.client.post('/api/v1/store/agent/chat', json={'message': '这款多少钱', 'conversation_id': result['conversation_id']}).json()['data']
        self.assertEqual(result['products'], [])
        self.assertEqual(result['retrieval_source'], 'clarification')

    def test_support_resolves_exact_owned_tracking_and_keeps_canonical_order(self):
        def create_order():
            return self.client.post('/api/v1/store/orders', json={
                'items': [{'product_id': 1, 'quantity': 1}], 'customer_name': '运单客服',
                'address': '江西省赣州市南康区东山镇', 'email': 'demo@example.com'}).json()['data']['id']
        oid = create_order()
        self.assertEqual(self.client.patch(f'/api/v1/merchant/orders/{oid}/shipment', headers=self.merchant_headers,
            json={'carrier': '菜鸟无忧物流', 'tracking_number': '99999999999'}).status_code, 200)
        matched = self.ask_support({'message': '99999999999这个是订单号，我要退货'}).json()['data']
        self.assertEqual(matched['intent']['order_id'], oid)
        self.assertIn('已通过运单号 99999999999', matched['message'])
        self.assertIn('申请退货', matched['message'])
        follow = self.ask_support({'message': '退款呢', 'conversation_id': matched['conversation_id']}).json()['data']
        self.assertEqual(follow['intent']['order_id'], oid)
        self.assertIn(oid, follow['message'])
        wrong = self.ask_support({'message': '999999999999这个是订单号'}).json()['data']
        self.assertEqual(wrong['sources'], [])
        self.assertIn('位数须一致', wrong['message'])
        self.assertNotIn(oid, wrong['message'])
        other = self.register_user({'email': 'tracking-other@example.com', 'password': 'otherpass123', 'display_name': '其他人'}).json()['data']
        foreign = self.ask_support({'message': '99999999999我要退货'}, {'Authorization': 'Bearer ' + other['token']}).json()['data']
        self.assertEqual(foreign['sources'], [])
        self.assertNotIn(oid, foreign['message'])
        second = create_order()
        self.client.patch(f'/api/v1/merchant/orders/{second}/shipment', headers=self.merchant_headers,
            json={'carrier': '菜鸟无忧物流', 'tracking_number': '99999999999'})
        ambiguous = self.ask_support({'message': '99999999999我要退货'}).json()['data']
        self.assertIn('多个订单', ambiguous['message'])
        self.assertEqual(ambiguous['sources'], [])
        self.assertIn(oid, ambiguous['message']); self.assertIn(second, ambiguous['message'])
        self.client.patch(f'/api/v1/merchant/orders/{second}/shipment', headers=self.merchant_headers,
            json={'tracking_number': 'SF202611050001'})
        alpha = self.ask_support({'message': '查询运单sf202611050001的物流'}).json()['data']
        self.assertEqual(alpha['intent']['order_id'], second)
        self.assertEqual(alpha['products'], [])
        self.client.patch(f'/api/v1/merchant/orders/{second}/shipment', headers=self.merchant_headers,
            json={'tracking_number': 'EA123456789CN'})
        ems = self.ask_support({'message': '查询运单EA123456789CN的物流'}).json()['data']
        self.assertEqual(ems['intent']['order_id'], second)

    def test_legacy_mixed_conversations_split_once_without_losing_messages(self):
        conn = sqlite3.connect(':memory:'); conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        conn.executescript('''
            CREATE TABLE conversations(id TEXT PRIMARY KEY,user_id TEXT,title TEXT,created_at TEXT,updated_at TEXT);
            CREATE TABLE conversation_messages(id INTEGER PRIMARY KEY,conversation_id TEXT,user_id TEXT,role TEXT,content TEXT,metadata TEXT,created_at TEXT);
            CREATE TABLE agent_runs(id TEXT PRIMARY KEY,conversation_id TEXT,agent_type TEXT);
            INSERT INTO conversations VALUES('OLD','USR-DEMO','旧会话','2026-11-01','2026-11-05');
            INSERT INTO agent_runs VALUES('RUN-SUPPORT','OLD','customer_service');
            INSERT INTO agent_runs VALUES('RUN-GUIDE','OLD','shopping_guide');
        ''')
        texts = [('user', '想买背包'), ('assistant', '推荐轻量背包'), ('user', '我要退货'),
                 ('assistant', '请提供订单号'), ('user', '99999999999'), ('assistant', '请核对编号'),
                 ('user', '改买耳机'), ('assistant', '推荐降噪耳机')]
        for index, (role, text) in enumerate(texts, 1):
            conn.execute('INSERT INTO conversation_messages VALUES(?,?,?,?,?,?,?)',
                         (index, 'OLD', 'USR-DEMO', role, text, '{}', '2026-11-05'))
        app_module.migrate_conversation_channels(conn)
        rows = conn.execute('SELECT * FROM conversations ORDER BY channel').fetchall()
        self.assertEqual(len(rows), 2)
        support_cid = next(row['id'] for row in rows if row['channel'] == 'support')
        for cid, expected in [('OLD', [1, 2, 7, 8]), (support_cid, [3, 4, 5, 6])]:
            self.assertEqual([row['id'] for row in conn.execute('SELECT id FROM conversation_messages WHERE conversation_id=? ORDER BY id', (cid,))], expected)
        self.assertEqual(conn.execute("SELECT conversation_id FROM agent_runs WHERE id='RUN-SUPPORT'").fetchone()[0], support_cid)
        self.assertEqual(conn.execute("SELECT conversation_id FROM agent_runs WHERE id='RUN-GUIDE'").fetchone()[0], 'OLD')
        app_module.migrate_conversation_channels(conn)
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM conversations').fetchone()[0], 2)
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM conversation_messages').fetchone()[0], 8)

    def test_map_preserves_final_checkpoint_and_never_invents_destination(self):
        oid = self.client.post('/api/v1/store/orders', json={
            'items': [{'product_id': 1, 'quantity': 1}], 'customer_name': '地图回归',
            'address': '江西省赣州市东山镇', 'email': 'demo@example.com'}).json()['data']['id']
        coordinates = {'上海市浦东新区世纪大道1号': (121.4998, 31.2397),
                       '武汉分拨中心': (114.3, 30.6), '江西省赣州市': (114.94, 25.83)}
        with patch.object(app_module, 'amap_geocode', side_effect=coordinates.get):
            paid = self.client.get(f'/api/v1/store/orders/{oid}/map').json()['data']
            self.assertEqual(paid['polyline'], [[121.4998, 31.2397]])
            self.assertEqual(paid['destination']['location'], [114.94, 25.83])
            self.assertTrue(paid['destination']['approximate'])
            self.client.patch(f'/api/v1/merchant/orders/{oid}/status', headers=self.merchant_headers,
                json={'status': 'SHIPPED', 'carrier': '菜鸟', 'tracking_number': '99999999999'})
            for status, location in [('SHIPPED', '武汉分拨中心'), ('COMPLETED', '江西省赣州市东山镇')]:
                response = self.client.post(f'/api/v1/merchant/orders/{oid}/shipment-events', headers=self.merchant_headers,
                    json={'status': status, 'location': location})
                self.assertEqual(response.status_code, 200)
            completed = self.client.get(f'/api/v1/store/orders/{oid}/map').json()['data']
        self.assertEqual(completed['polyline'], [[121.4998, 31.2397], [114.3, 30.6], [114.94, 25.83]])
        self.assertEqual(completed['checkpoints'][-1]['location'], [114.94, 25.83])
        self.assertEqual(completed['unresolved'], [])
        # Without geocoding, the final location stays unresolved, not "Shanghai".
        unavailable = self.client.get(f'/api/v1/store/orders/{oid}/map').json()['data']
        self.assertIsNone(unavailable['destination']['location'])
        self.assertIn('江西省赣州市东山镇', unavailable['unresolved'])
        self.assertEqual(len(unavailable['polyline']), 1)

    def test_merchant_product_crud_publish_version_and_order_snapshot(self):
        payload = {
            'title': '版本控制旅行水壶', 'description': '适合跨境出行的轻量保温水壶，支持快速清洗。',
            'category': '户外生活', 'price_cny': 18900, 'stock': 8,
            'tags': ['保温', '便携'], 'translations': {'en': 'Travel Bottle'}, 'status': 'DRAFT', 'images': PRODUCT_IMAGES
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
        valid = self.client.post('/api/v1/merchant/products', headers=self.merchant_headers, json={'title':'库存边界商品','description':'这是一个用于验证库存边界的商品描述。','price_cny':100,'stock':0,'status':'ACTIVE','images':PRODUCT_IMAGES})
        self.assertEqual(valid.status_code, 200); product = valid.json()['data']
        self.assertEqual(self.client.post('/api/v1/store/cart/preview', json={'region':'CN','items':[{'product_id':product['id'],'quantity':1}]}).status_code, 409)
        self.assertEqual(self.client.patch(f'/api/v1/merchant/products/{product["id"]}', headers=self.merchant_headers, json={'expected_version':product['version']}).status_code, 422)

    def test_persistent_cart_isolated_by_user_and_cleared_after_order(self):
        product = self.client.get('/api/v1/store/products').json()['data'][0]
        self.assertEqual(self.client.get('/api/v1/store/cart').status_code, 200)
        saved = self.client.put('/api/v1/store/cart', json={'region':'US','items':[{'product_id':product['id'],'quantity':2}]})
        self.assertEqual(saved.status_code, 200); self.assertEqual(saved.json()['data']['region']['code'], 'US')
        self.assertEqual(saved.json()['data']['items'][0]['quantity'], 2)
        registered = self.register_user({'email':'cart-user@example.com','password':'cartpass123','display_name':'购物车用户'})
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
        merchant_product = self.client.post('/api/v1/merchant/products', headers=self.merchant_headers, json={'title':'购物车下架测试','description':'用于验证下架后购物车自动清理的测试商品。','price_cny':100,'stock':4,'status':'ACTIVE','images':PRODUCT_IMAGES}).json()['data']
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
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/status", headers=self.merchant_headers, json={'status':'SHIPPED','carrier':'顺丰国际','tracking_number':'SF1'}).status_code, 409)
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
        # Compare two known baseline products; catalog expansion may push an
        # unrelated low-score product outside the recommendation top six.
        products = [self.client.get(f'/api/v1/store/products/{pid}').json()['data'] for pid in (1, 5)]
        other = self.register_user({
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
            self.assertTrue({'langfuse_trace_id', 'latency_ms', 'strategy'} <= columns)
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
                  'price_cny': 10000, 'stock': 1, 'status': 'ACTIVE', 'images': PRODUCT_IMAGES}).json()['data']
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
            json={'title': '并发发布商品', 'description': '验证同一草稿只发布一次的测试商品。', 'price_cny': 10000, 'stock': 2, 'images': PRODUCT_IMAGES}).json()['data']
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
        self.assertGreaterEqual(len(results), 1)
        self.assertTrue(all('backpack' in item['title'].lower() for item in results))
        self.assertEqual(self.client.get('/api/v1/store/products/1?region=INVALID').status_code, 400)
        product = self.client.get('/api/v1/merchant/products/1', headers=self.merchant_headers).json()['data']
        self.client.patch('/api/v1/merchant/products/1', headers=self.merchant_headers,
            json={'expected_version': product['version'], 'stock': 0})
        guide = self.client.post('/api/v1/store/agent/chat', json={'message': '背包'}).json()['data']
        self.assertNotIn(1, [item['id'] for item in guide['products']])
        self.assertTrue(all(item['stock'] > 0 for item in guide['products']))
        self.assertEqual(self.client.post(f'/api/v1/store/agent-runs/{guide["run_id"]}/feedback',
            json={'score': True, 'helpful': True}).status_code, 422)
        self.assertEqual(self.register_user({'email': 'space@example.com',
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

    def register_other(self, email='isolation@example.com'):
        result = self.register_user({
            'email': email, 'password': 'isolation123', 'display_name': '隔离用户'})
        self.assertEqual(result.status_code, 200)
        return {'Authorization': 'Bearer ' + result.json()['data']['token']}

    def completed_order(self):
        order = self.client.post('/api/v1/store/orders', json={
            'region': 'CN', 'items': [{'product_id': 1, 'quantity': 1}],
            'customer_name': '评价用户', 'address': '上海市浦东新区1号',
            'email': 'demo@example.com'}).json()['data']
        for status in ('SHIPPED', 'COMPLETED'):
            self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/status",
                headers=self.merchant_headers, json={'status': status, 'carrier': '顺丰国际', 'tracking_number': 'SF-REVIEW'}).status_code, 200)
        return order['id']

    def test_favorites_ownership_idempotence_and_current_counts(self):
        other = self.register_other()
        for _ in range(2):
            self.assertEqual(self.client.put('/api/v1/store/favorites/1?region=JP').status_code, 200)
        self.client.put('/api/v1/store/favorites/2')
        self.assertEqual(self.client.get('/api/v1/store/favorites', headers=other).json()['data'], [])
        self.assertEqual({p['id'] for p in self.client.get('/api/v1/store/favorites?region=JP&lang=ja').json()['data']}, {1, 2})
        self.assertTrue(all(p['currency'] == 'JPY' for p in self.client.get('/api/v1/store/favorites?region=JP').json()['data']))
        self.client.put('/api/v1/store/favorites/1', headers=other)
        dashboard = self.client.get('/api/v1/merchant/dashboard', headers=self.merchant_headers).json()['data']
        self.assertEqual(dashboard['favorite_users'], 2)
        products = self.client.get('/api/v1/merchant/products', headers=self.merchant_headers).json()['data']
        self.assertEqual(next(p for p in products if p['id'] == 1)['favorite_users'], 2)
        conn = app_module.db()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM events WHERE event_type='favorite'").fetchone()[0], 3)
        conn.close()
        self.client.delete('/api/v1/store/favorites/1', headers=other)
        self.assertEqual(self.client.get('/api/v1/store/favorites', headers=other).json()['data'], [])
        self.assertEqual(self.client.get('/api/v1/merchant/dashboard', headers=self.merchant_headers).json()['data']['favorite_users'], 1)
        for _ in range(2):
            self.assertEqual(self.client.delete('/api/v1/store/favorites/1').status_code, 200)
        self.client.delete('/api/v1/store/favorites/2')
        self.assertEqual(self.client.get('/api/v1/merchant/dashboard', headers=self.merchant_headers).json()['data']['favorite_users'], 0)

    def test_favorites_role_validation_and_unavailable_products(self):
        for headers, expected in (({'Authorization': ''}, 401), (self.merchant_headers, 403)):
            self.assertEqual(self.client.get('/api/v1/store/favorites', headers=headers).status_code, expected)
            self.assertEqual(self.client.put('/api/v1/store/favorites/1', headers=headers).status_code, expected)
            self.assertEqual(self.client.delete('/api/v1/store/favorites/1', headers=headers).status_code, expected)
        self.assertEqual(self.client.put('/api/v1/store/favorites/99999').status_code, 404)
        self.assertEqual(self.client.put('/api/v1/store/favorites/1?region=INVALID').status_code, 400)
        self.assertEqual(self.client.get('/api/v1/store/favorites?region=INVALID').status_code, 400)
        self.client.put('/api/v1/store/favorites/1')
        product = self.client.get('/api/v1/merchant/products/1', headers=self.merchant_headers).json()['data']
        self.client.patch('/api/v1/merchant/products/1/status', headers=self.merchant_headers,
            json={'expected_version': product['version'], 'status': 'DRAFT'})
        self.assertEqual(self.client.put('/api/v1/store/favorites/1').status_code, 404)
        self.assertEqual(self.client.get('/api/v1/store/favorites').json()['data'][0]['status'], 'DRAFT')
        self.assertEqual(self.client.delete('/api/v1/store/favorites/1').status_code, 200)

    def test_order_review_and_merchant_reply_persist_and_remain_private(self):
        oid = self.completed_order()
        other = self.register_other()
        payload = {'score': 5, 'content': '  很喜欢这款商品 <script>test</script>  '}
        self.assertEqual(self.client.post(f'/api/v1/store/orders/{oid}/review', headers=other, json=payload).status_code, 404)
        response = self.client.post(f'/api/v1/store/orders/{oid}/review', json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['data']['content'], payload['content'].strip())
        self.assertEqual(self.client.post(f'/api/v1/store/orders/{oid}/review', json=payload).status_code, 409)
        self.assertEqual(self.client.get('/api/v1/merchant/reviews').status_code, 403)
        rows = self.client.get('/api/v1/merchant/reviews', headers=self.merchant_headers).json()['data']
        self.assertEqual(rows[0]['order_id'], oid)
        self.assertEqual(rows[0]['items'][0]['product']['id'], 1)
        self.assertEqual(self.client.post(f'/api/v1/merchant/reviews/{oid}/reply', json={'content': '谢谢反馈'}).status_code, 403)
        self.assertEqual(self.client.post(f'/api/v1/merchant/reviews/{oid}/reply', headers=self.merchant_headers, json={'content': '  谢谢反馈  '}).status_code, 200)
        self.assertEqual(self.client.post(f'/api/v1/merchant/reviews/{oid}/reply', headers=self.merchant_headers, json={'content': '覆盖原回复'}).status_code, 409)
        app_module.init_db()
        review = next(o for o in self.client.get('/api/v1/store/orders').json()['data'] if o['id'] == oid)['review']
        self.assertEqual(review['reply'], '谢谢反馈')
        self.assertEqual(review['replied_by'], 'USR-MERCHANT')
        self.assertTrue(review['replied_at'])
        self.assertEqual(self.client.get('/api/v1/store/orders', headers=other).json()['data'], [])

    def test_review_status_input_and_role_boundaries(self):
        order = self.client.post('/api/v1/store/orders', json={'region': 'CN',
            'items': [{'product_id': 1, 'quantity': 1}], 'customer_name': '待付款评价',
            'address': '上海市浦东新区1号', 'email': 'demo@example.com'}).json()['data']
        oid = order['id']; path = f'/api/v1/store/orders/{oid}/review'
        valid = {'score': 4, 'content': '这是评价'}
        self.assertEqual(self.client.post(path, json=valid).status_code, 409)
        for invalid in ({'score': 0, 'content': '评价'}, {'score': True, 'content': '评价'},
                        {'score': '5', 'content': '评价'}, {'score': 6, 'content': '评价'},
                        {'score': 5, 'content': '   '}, {'score': 5, 'content': '字' * 1001},
                        {**valid, 'user_id': 'USR-MERCHANT'}):
            self.assertEqual(self.client.post(path, json=invalid).status_code, 422)
        for headers, expected in (({'Authorization': ''}, 401), (self.merchant_headers, 403)):
            self.assertEqual(self.client.post(path, headers=headers, json=valid).status_code, expected)
        self.assertEqual(self.client.post('/api/v1/store/orders/missing/review', json=valid).status_code, 404)
        self.assertEqual(self.client.post('/api/v1/merchant/reviews/missing/reply', headers=self.merchant_headers,
            json={'content': '回复内容'}).status_code, 404)
        self.assertEqual(self.client.post('/api/v1/merchant/reviews/missing/reply', headers=self.merchant_headers,
            json={'content': '   '}).status_code, 422)
        oid = self.completed_order()
        self.client.post(f'/api/v1/store/orders/{oid}/returns', json={'email': 'demo@example.com', 'reason': '商品不适合'})
        ret = self.client.get('/api/v1/merchant/returns', headers=self.merchant_headers).json()['data'][0]
        approved = self.client.patch(f"/api/v1/merchant/returns/{ret['id']}/review", headers=self.merchant_headers,
            json={'decision': 'APPROVED', 'note': '退款通过', 'expected_version': ret['version']}).json()['data']
        self.client.post(f"/api/v1/merchant/returns/{ret['id']}/refund", headers=self.merchant_headers,
            json={'note': '退款完成', 'restock': False, 'expected_version': approved['version']})
        self.assertEqual(self.client.post(f'/api/v1/store/orders/{oid}/review', json=valid).status_code, 409)

    def test_concurrent_favorites_reviews_and_replies_have_one_effect(self):
        def race(path, method, payload=None, headers=None):
            barrier = Barrier(2)
            def send(_):
                barrier.wait()
                return self.client.request(method, path, json=payload, headers=headers or self.consumer_headers).status_code
            with ThreadPoolExecutor(max_workers=2) as pool:
                return sorted(pool.map(send, range(2)))
        self.assertEqual(race('/api/v1/store/favorites/1', 'PUT'), [200, 200])
        conn = app_module.db()
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM favorites').fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM events WHERE event_type='favorite'").fetchone()[0], 1)
        conn.close()
        oid = self.completed_order()
        self.assertEqual(race(f'/api/v1/store/orders/{oid}/review', 'POST', {'score': 5, 'content': '并发评价'}), [200, 409])
        self.assertEqual(race(f'/api/v1/merchant/reviews/{oid}/reply', 'POST', {'content': '并发回复'}, self.merchant_headers), [200, 409])

    def test_consumer_merchant_memory_namespaces_and_expired_token(self):
        other = self.register_other()
        conversations = []
        for headers, message in ((self.consumer_headers, '消费者的私有预算'), (other, '另一个人的私有尺寸'),
                                 (self.merchant_headers, '商家的私有计划')):
            with patch.object(app_module, 'qwen_chat', return_value='只记住当前账号'):
                response = self.client.post('/api/v1/store/agent/chat', headers=headers, json={'message': message})
            self.assertEqual(response.status_code, 200)
            cid = response.json()['data']['conversation_id']; conversations.append((headers, cid, message))
            self.assertEqual(len(self.client.get('/api/v1/store/agent/conversations', headers=headers).json()['data']), 1)
        self.assertEqual(len({c[1] for c in conversations}), 3)
        for own_headers, own_cid, _ in conversations:
            for foreign_headers, foreign_cid, _ in conversations:
                if foreign_cid == own_cid:
                    continue
                self.assertEqual(self.client.get(f'/api/v1/store/agent/conversations/{foreign_cid}', headers=own_headers).status_code, 404)
                self.assertEqual(self.client.post('/api/v1/store/agent/chat', headers=own_headers,
                    json={'message': '继续对话', 'conversation_id': foreign_cid}).status_code, 404)
            with patch.object(app_module, 'qwen_chat', return_value='上下文隔离') as mocked:
                self.client.post('/api/v1/store/agent/chat', headers=own_headers,
                    json={'message': '想给朋友买份礼物', 'conversation_id': own_cid})
                context = str(mocked.call_args[0][0])
                for _, cid, text in conversations:
                    self.assertNotIn(text, context)
        self.assertEqual(self.client.post('/api/v1/store/agent/chat', headers={'Authorization': 'Bearer invalid'},
            json={'message': '我的计划'}).status_code, 401)
        self.assertEqual(self.client.post('/api/v1/store/agent/chat', headers={'Authorization': ''},
            json={'message': '继续', 'conversation_id': conversations[0][1]}).status_code, 401)
        anonymous = self.client.post('/api/v1/store/agent/chat', headers={'Authorization': ''}, json={'message': '背包'}).json()['data']
        self.assertIsNone(anonymous['conversation_id'])
        runs = self.client.get('/api/v1/merchant/agent-runs', headers=self.merchant_headers).json()['data']
        self.assertTrue(all(not {'input_text', 'output_text', 'user_id', 'conversation_id'} & row.keys() for row in runs))

    def test_search_history_recent_seven_private_and_persistent(self):
        for i in range(9):
            self.assertEqual(self.client.post('/api/v1/store/search', json={'q':f'查询{i}'}).status_code, 200)
        self.client.post('/api/v1/store/search', json={'q':'  查询3  '})
        history = self.client.get('/api/v1/store/search-history').json()['data']
        self.assertEqual([x['query'] for x in history], ['查询3','查询8','查询7','查询6','查询5','查询4','查询2'])
        app_module.init_db()
        self.assertEqual(self.client.get('/api/v1/store/search-history').json()['data'], history)
        other = self.register_other('search-other@example.com')
        self.assertEqual(self.client.get('/api/v1/store/search-history', headers=other).json()['data'], [])
        self.client.post('/api/v1/store/search', headers=other, json={'q':'另一账号'})
        self.client.post('/api/v1/store/search', headers={'Authorization':''}, json={'q':'匿名查询'})
        self.assertEqual(self.client.get('/api/v1/store/search-history').json()['data'], history)
        self.assertEqual(self.client.get('/api/v1/store/search-history', headers={'Authorization':''}).status_code, 401)
        self.assertEqual(self.client.get('/api/v1/store/search-history', headers=self.merchant_headers).status_code, 403)
        self.assertEqual(self.client.post('/api/v1/store/search', headers={'Authorization':'Bearer invalid'}, json={'q':'失效查询'}).status_code, 401)
        self.assertEqual(self.client.post('/api/v1/store/search', json={'q':'x'*121}).status_code, 422)
        self.client.delete('/api/v1/store/search-history', headers=other)
        self.assertEqual(self.client.get('/api/v1/store/search-history').json()['data'], history)

    def test_comparison_respects_subject_price_and_order_quantity(self):
        def create(title, price, category='旅行装备', stock=10):
            response = self.client.post('/api/v1/merchant/products', headers=self.merchant_headers, json={
                'title':title,'description':'用于验证商品对比的完整商品描述。','category':category,
                'price_cny':price,'stock':stock,'images':PRODUCT_IMAGES,'status':'ACTIVE'})
            self.assertEqual(response.status_code, 200)
            return response.json()['data']
        base = create('户外旅行背包测试', 30000)
        high = create('多层旅行背包测试', 33000)
        low = create('超轻旅行背包测试', 29000)
        expensive = create('豪华旅行背包测试', 90000)
        unrelated = create('多层旅行箱测试', 30000)
        wrong_leaf = create('旅行背包标题但归类旅行箱', 30000, category='旅行装备 / 旅行箱')
        same_leaf = create('同款不同品牌型号', 30500, category='旅行装备 / 旅行背包')
        empty = create('缺货旅行背包测试', 30000, stock=0)
        for product,quantity in ((high,4),(low,1)):
            self.client.post('/api/v1/store/orders', json={
                'region':'CN','items':[{'product_id':product['id'],'quantity':quantity}],
                'customer_name':'对比买家','address':'上海市浦东新区1号','email':'demo@example.com'})
        response = self.client.get(f"/api/v1/store/products/{base['id']}/compare?region=JP&limit=4&source=platform").json()['data']
        items = response['items']
        self.assertEqual([p['id'] for p in items[:3]], [base['id'],high['id'],low['id']])
        self.assertEqual(items[1]['sales_count'], 4)
        self.assertTrue(all(p['currency']=='JPY' for p in items))
        self.assertFalse({expensive['id'],unrelated['id'],wrong_leaf['id'],empty['id']} & {p['id'] for p in items})
        self.assertIn(same_leaf['id'], {p['id'] for p in items})
        self.assertEqual(response['criteria']['source'], 'platform_orders')
        conn = app_module.db()
        conn.execute("UPDATE orders SET status='REFUNDED'")
        conn.commit();conn.close()
        refunded = self.client.get(f"/api/v1/store/products/{base['id']}/compare?limit=4&source=platform").json()['data']
        self.assertTrue(all(p['sales_count'] == 0 for p in refunded['items']))

    def test_taobao_snapshot_comparison_source_price_sales_and_freshness(self):
        route = '/api/v1/merchant/products/1/taobao-comparisons'
        def offer(i, price, text, days=0):
            return {'title':f'旅行背包对比测试 {i}', 'shop_name':'测试店铺', 'sku':'15L 防水背包',
                    'similarity_note':'同类型旅行背包，相近容量与面料', 'price_cny':price,
                    'sales_text':text, 'source_url':f'https://item.taobao.com/item.htm?id={i}&tracking=discard',
                    'captured_at':(datetime.now(timezone.utc)-timedelta(days=days)).isoformat()}
        offers = [offer(101,26900,'月销1.2万+'),offer(102,28000,'月销1000+'),
                  offer(103,30000,'100万+人付款'),offer(104,34971,'月销999万+'),
                  offer(105,22000,'月销999万+',days=8),offer(106,18829,'月销999万+'),
                  offer(107,26900,'月销100万+人付款'),offer(108,26900,'100万+人收货')]
        self.assertEqual(self.client.put(route, json={'items':offers}).status_code, 403)
        self.assertEqual(self.client.put(route, headers={'Authorization':''},json={'items':offers}).status_code, 401)
        self.assertEqual(self.client.put(route, headers=self.merchant_headers,json={'items':offers}).status_code, 200)
        saved = self.client.get(route,headers=self.merchant_headers).json()['data']
        self.assertNotIn('tracking',saved[0]['source_url'])
        self.assertEqual(self.client.get(route).status_code, 403)
        data = self.client.get('/api/v1/store/products/1/compare?region=JP&limit=4').json()['data']
        self.assertEqual(data['criteria']['source'],'taobao_snapshots')
        self.assertEqual(data['status'],'available')
        self.assertEqual([p['title'] for p in data['external_items']],['旅行背包对比测试 101','旅行背包对比测试 102'])
        self.assertEqual(data['external_items'][0]['sales_text'],'月销1.2万+')
        self.assertEqual(data['external_items'][0]['sales_lower_bound'],12000)
        self.assertEqual(data['external_items'][0]['currency'],'JPY')
        self.assertEqual(data['external_items'][0]['price_cny'],26900)
        self.assertEqual(data['external_items'][0]['price'],5864)
        self.assertNotIn('sales_count',data['items'][0])
        app_module.init_db()
        self.assertEqual(len(self.client.get(route,headers=self.merchant_headers).json()['data']),8)
        for invalid in [
            {**offers[0],'source_url':'https://item.taobao.com.evil.test/item.htm?id=101'},
            {**offers[0],'source_url':'javascript:alert(1)'},
            {**offers[0],'sales_text':'评价1万+'},
            {**offers[0],'captured_at':(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()},
            {**offers[0],'price_cny':True},
        ]:
            self.assertEqual(self.client.put(route,headers=self.merchant_headers,json={'items':[invalid]}).status_code,422)
        self.assertEqual(len(self.client.get(route,headers=self.merchant_headers).json()['data']),8)
        self.assertEqual(self.client.put(route,headers=self.merchant_headers,json={'items':[offers[0],offers[0]]}).status_code,422)
        self.client.put(route,headers=self.merchant_headers,json={'items':[]})
        empty = self.client.get('/api/v1/store/products/1/compare').json()['data']
        self.assertEqual(empty['status'],'no_verified_matches')
        self.assertEqual(empty['external_items'],[])
        self.assertIn('s.taobao.com/search',empty['search_url'])
        self.assertEqual(self.client.get('/api/v1/store/products/99999/compare').status_code,404)

    def test_publication_requires_three_images_and_preserves_legacy_edits(self):
        payload = {'title':'图片校验新品','description':'验证商品正面、侧面和细节图片校验。','price_cny':10000,'stock':10,'status':'ACTIVE'}
        self.assertEqual(self.client.post('/api/v1/merchant/products', headers=self.merchant_headers, json=payload).status_code, 422)
        payload['status']='DRAFT'
        product = self.client.post('/api/v1/merchant/products', headers=self.merchant_headers, json=payload).json()['data']
        self.assertEqual(self.client.patch(f"/api/v1/merchant/products/{product['id']}/status", headers=self.merchant_headers,
            json={'status':'ACTIVE','expected_version':product['version']}).status_code, 409)
        edited = self.client.patch(f"/api/v1/merchant/products/{product['id']}", headers=self.merchant_headers,
            json={'images':PRODUCT_IMAGES,'expected_version':product['version']}).json()['data']
        published = self.client.patch(f"/api/v1/merchant/products/{product['id']}/status", headers=self.merchant_headers,
            json={'status':'ACTIVE','expected_version':edited['version']}).json()['data']
        self.assertEqual(published['images'], PRODUCT_IMAGES)
        self.assertEqual(self.client.patch(f"/api/v1/merchant/products/{product['id']}", headers=self.merchant_headers,
            json={'images':PRODUCT_IMAGES[:1],'expected_version':published['version']}).status_code, 409)
        legacy = self.client.get('/api/v1/merchant/products/1', headers=self.merchant_headers).json()['data']
        self.assertEqual(self.client.patch('/api/v1/merchant/products/1', headers=self.merchant_headers,
            json={'stock':7,'expected_version':legacy['version']}).status_code, 200)
        conn = app_module.db()
        conn.execute("UPDATE products SET images=? WHERE id=1", (json.dumps(
            ['https://picsum.photos/seed/atlascart-1-front/640/480', *PRODUCT_IMAGES]),))
        conn.commit();conn.close()
        app_module.init_db()
        preserved = self.client.get('/api/v1/store/products/1').json()['data']
        self.assertEqual(preserved['images'], PRODUCT_IMAGES)
        self.assertEqual(preserved['stock'], 7)

    def test_catalog_expansion_is_complete_and_idempotent(self):
        products = self.client.get('/api/v1/store/products').json()['data']
        self.assertEqual(len(products), 54)
        for category in app_module.CATEGORY_TREE:
            extras = [p for p in products if p['category'] == category and p['id'] > 6]
            self.assertEqual(len(extras), 2, category)
            self.assertTrue(all(p['translations'].get('en') and p['translations'].get('ja') and p['stock'] > 0 for p in extras))
        conn = app_module.db()
        conn.execute("UPDATE products SET stock=7,title='商家编辑保留',status='DELETED' WHERE id=54")
        conn.commit();conn.close()
        app_module.init_db();app_module.init_db()
        conn = app_module.db()
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM products').fetchone()[0], 54)
        row = conn.execute('SELECT * FROM products WHERE id=54').fetchone()
        self.assertEqual((row['stock'], row['title'], row['status']), (7, '商家编辑保留', 'DELETED'))
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM seed_migrations').fetchone()[0], 1)
        conn.close()


if __name__ == '__main__': unittest.main(verbosity=2)
