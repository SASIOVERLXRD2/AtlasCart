"""Repeatable in-process API benchmark; uses only a disposable SQLite database."""
from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient
import backend.app as api


def run(samples=40):
    previous = api.DB_PATH
    try:
        with tempfile.TemporaryDirectory() as directory:
            api.DB_PATH = Path(directory) / 'benchmark.db'
            with TestClient(api.app) as client:
                consumer = client.post('/api/v1/auth/login', json={'email': 'demo@example.com', 'password': 'demo1234'}).json()['data']['token']
                merchant = client.post('/api/v1/auth/login', json={'email': 'merchant@example.com', 'password': 'merchant1234'}).json()['data']['token']
                conn = api.db()
                product = dict(conn.execute('SELECT * FROM products WHERE id=1').fetchone())
                fields = list(product)
                placeholders = ','.join('?' for _ in fields)
                first_id = conn.execute('SELECT MAX(id)+1 FROM products').fetchone()[0]
                for index in range(first_id, 507):
                    row = {**product, 'id': index, 'title': f'Benchmark Product {index}'}
                    conn.execute(f"INSERT INTO products({','.join(fields)}) VALUES({placeholders})", [row[name] for name in fields])
                timestamp = api.now()
                conn.executemany('INSERT INTO events(event_type,product_id,region,user_id,created_at) VALUES(?,?,?,?,?)',
                    [('view' if i % 4 else 'cart_add', i % 506 + 1, ('CN','US','JP')[i % 3],
                      'USR-DEMO' if i % 100 == 0 else f'SYNTHETIC-{i % 100}', timestamp) for i in range(30000)])
                for i in range(1500):
                    conn.execute('''INSERT INTO orders(id,user_id,customer_name,email,address,region,currency,subtotal,shipping,tax,total,status,items,created_at,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                        (f'BENCH-{i}', 'USR-DEMO', 'Synthetic', 'demo@example.com', 'Synthetic address',
                         ('CN','US','JP')[i % 3], ('CNY','USD','JPY')[i % 3], 10000, 1200, 300, 11500,
                         'PAID', '[]', timestamp, timestamp))
                conn.commit(); conn.close()
                endpoints = [('/store/recommendations?region=CN&limit=6', consumer),
                    ('/merchant/dashboard', merchant), ('/merchant/analytics/overview', merchant),
                    ('/merchant/analytics/recommendations', merchant)]
                measurements = []
                for endpoint, token in endpoints:
                    headers = {'Authorization': f'Bearer {token}'}
                    for _ in range(5):
                        response = client.get('/api/v1' + endpoint, headers=headers)
                        response.raise_for_status()
                    durations = []
                    for _ in range(samples):
                        started = time.perf_counter()
                        response = client.get('/api/v1' + endpoint, headers=headers)
                        response.raise_for_status()
                        durations.append((time.perf_counter() - started) * 1000)
                    measurements.append({'endpoint': endpoint, 'samples': samples,
                        'median_ms': round(statistics.median(durations), 3),
                        'p95_ms': round(sorted(durations)[math.ceil(samples * .95) - 1], 3),
                        'min_ms': round(min(durations), 3), 'max_ms': round(max(durations), 3)})
                return {'generated_at': datetime.now(timezone.utc).isoformat(), 'build': api.BUILD_ID,
                    'python': platform.python_version(), 'platform': platform.platform(),
                    'transport': 'FastAPI TestClient, same process; excludes real network and browser rendering',
                    'dataset': {'products': 506, 'events': 30000, 'orders': 1500, 'kind': 'synthetic'},
                    'warmup_per_endpoint': 5, 'measurements': measurements}
    finally:
        api.DB_PATH = previous


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=ROOT / 'docs/evidence/benchmark-current.json')
    parser.add_argument('--samples', type=int, default=40)
    args = parser.parse_args()
    if args.samples < 20:
        parser.error('at least 20 samples are required')
    result = run(args.samples)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))
