import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import backend.app as app_module
from backend.app import app
from fastapi.testclient import TestClient

class CommerceApiTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original_db = app_module.DB_PATH
        app_module.DB_PATH = Path(self.temp.name) / 'shop.db'
        self.ctx = TestClient(app)
        self.client = self.ctx.__enter__()
    def tearDown(self):
        self.ctx.__exit__(None, None, None)
        app_module.DB_PATH = self.original_db
        self.temp.cleanup()
    def test_health_and_regions(self):
        self.assertEqual(self.client.get('/api/v1/health').json()['status'], 'ok')
        self.assertEqual({x['code'] for x in self.client.get('/api/v1/regions').json()['data']}, {'CN','US','JP'})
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
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/status",json={'status':'SHIPPED'}).status_code,200)
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/status",json={'status':'COMPLETED'}).status_code,200)
        self.assertEqual(self.client.patch(f"/api/v1/merchant/orders/{order['id']}/status",json={'status':'PAID'}).status_code,409)

    def test_dashboard_normalizes_mixed_currency_sales(self):
        product = self.client.get('/api/v1/store/products').json()['data'][0]
        totals = {}
        for region, email in [('CN', 'cn@example.com'), ('JP', 'jp@example.com')]:
            response = self.client.post('/api/v1/store/orders', json={'region':region,'items':[{'product_id':product['id'],'quantity':1}], 'customer_name':'统计测试','address':'上海市浦东新区1号','email':email})
            self.assertEqual(response.status_code, 200)
            totals[region] = response.json()['data']['total']
        dashboard = self.client.get('/api/v1/merchant/dashboard').json()['data']
        self.assertEqual(dashboard['sales_by_currency']['CNY'], totals['CN'])
        self.assertEqual(dashboard['sales_by_currency']['JPY'], totals['JP'])
        self.assertEqual(dashboard['sales'], totals['CN'] + round(totals['JP'] / 21.8 * 100))
    def test_search_events_and_merchant_views(self):
        search=self.client.post('/api/v1/store/search',json={'q':'耳机','region':'US','lang':'en','sort':'rating'}); self.assertEqual(search.status_code,200); self.assertEqual(search.json()['data'][0]['currency'],'USD')
        self.assertEqual(self.client.post('/api/v1/store/events',json={'event_type':'view','product_id':1,'region':'US'}).status_code,200)
        self.assertEqual(self.client.get('/api/v1/merchant/products').status_code,200)
        dashboard=self.client.get('/api/v1/merchant/dashboard').json()['data']; self.assertGreaterEqual(dashboard['products'],6)
        analytics=self.client.get('/api/v1/merchant/analytics/overview').json()['data']; self.assertEqual(len(analytics['regions']),3)

    def test_recommendation_support_timeline_and_return(self):
        product = self.client.get('/api/v1/store/products').json()['data'][0]
        self.assertEqual(self.client.post('/api/v1/store/events', json={'event_type':'cart_add','product_id':product['id'],'region':'CN'}).status_code, 200)
        rec = self.client.get('/api/v1/store/recommendations?region=CN&limit=3')
        self.assertEqual(rec.status_code, 200); self.assertEqual(len(rec.json()['data']), 3)
        order = self.client.post('/api/v1/store/orders', json={'region':'CN','items':[{'product_id':product['id'],'quantity':1}], 'customer_name':'支持测试','address':'上海市浦东新区1号','email':'support@example.com'}).json()['data']
        support = self.client.post('/api/v1/store/agent/support', json={'message':'我的包裹到哪里了？','email':'support@example.com','order_id':order['id'],'region':'CN'})
        self.assertEqual(support.status_code, 200); self.assertIn('已付款', support.json()['data']['message'])
        timeline = self.client.get(f"/api/v1/store/orders/{order['id']}/timeline?email=support@example.com")
        self.assertEqual(timeline.status_code, 200); self.assertEqual(timeline.json()['data'][0]['status'], 'PAID')
        ret = self.client.post(f"/api/v1/store/orders/{order['id']}/returns", json={'email':'support@example.com','reason':'尺寸不合适'})
        self.assertEqual(ret.status_code, 200); self.assertEqual(ret.json()['data']['status'], 'REQUESTED')
        self.assertGreaterEqual(len(self.client.get('/api/v1/merchant/agent-runs').json()['data']), 1)

    def test_agent_and_listing_review_flow(self):
        agent=self.client.post('/api/v1/store/agent/chat',json={'message':'日本短途旅行背包','region':'JP','language':'ja'}); self.assertEqual(agent.status_code,200); self.assertGreater(len(agent.json()['data']['products']),0)
        draft=self.client.post('/api/v1/merchant/listing-drafts/generate',json={'title':'测试新品','description':'这是一个用于验证上架审核链路的跨境商品描述。','price_cny':1000,'stock':3}); self.assertEqual(draft.status_code,200)
        draft_id=draft.json()['data']['id']; self.assertEqual(self.client.post(f'/api/v1/merchant/listing-drafts/{draft_id}/approve').status_code,200); self.assertEqual(self.client.post(f'/api/v1/merchant/listing-drafts/{draft_id}/approve').status_code,409)

if __name__ == '__main__': unittest.main(verbosity=2)
