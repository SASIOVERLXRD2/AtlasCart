"""Full-order returns: serialized transitions and atomic simulated refunds."""
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, StrictBool, StrictInt, field_validator


class ReviewIn(BaseModel):
    decision: Literal['APPROVED', 'REJECTED']
    note: str = Field(min_length=2, max_length=300)
    expected_version: StrictInt = Field(gt=0)

    @field_validator('note')
    @classmethod
    def clean_note(cls, value):
        value = value.strip()
        if len(value) < 2:
            raise ValueError('请填写至少两字的审核说明')
        return value


class RefundIn(BaseModel):
    expected_version: StrictInt = Field(gt=0)
    restock: StrictBool
    note: str = Field(min_length=2, max_length=300)

    _clean_note = field_validator('note')(ReviewIn.clean_note.__func__)


def migrate(conn):
    columns = {row['name'] for row in conn.execute('PRAGMA table_info(returns)')}
    for name, definition in {
        'version': 'INTEGER NOT NULL DEFAULT 1',
        'review_note': "TEXT NOT NULL DEFAULT ''",
        'reviewed_by': 'TEXT',
        'reviewed_at': 'TEXT',
    }.items():
        if name not in columns:
            conn.execute(f'ALTER TABLE returns ADD COLUMN {name} {definition}')
    conn.execute('''CREATE TABLE IF NOT EXISTS refunds (
        id TEXT PRIMARY KEY, return_id TEXT NOT NULL UNIQUE, order_id TEXT NOT NULL UNIQUE,
        amount INTEGER NOT NULL CHECK(amount>0), currency TEXT NOT NULL,
        restock INTEGER NOT NULL CHECK(restock IN (0,1)), note TEXT NOT NULL,
        processed_by TEXT NOT NULL, created_at TEXT NOT NULL,
        FOREIGN KEY(return_id) REFERENCES returns(id), FOREIGN KEY(order_id) REFERENCES orders(id)
    )''')


def list_returns(conn, user_id=None):
    query = '''SELECT r.*, o.user_id, o.customer_name, o.region, o.status order_status,
        o.total, o.currency, o.items, f.id refund_id, f.amount refund_amount,
        f.restock, f.note refund_note, f.created_at refunded_at
        FROM returns r JOIN orders o ON o.id=r.order_id
        LEFT JOIN refunds f ON f.return_id=r.id'''
    rows = conn.execute(query + (' WHERE o.user_id=?' if user_id else '') +
                        ' ORDER BY r.created_at DESC, r.rowid DESC', (user_id,) if user_id else ()).fetchall()
    return [{**dict(row), 'items': json.loads(row['items'])} for row in rows]


def event(conn, order_id, status, title, detail, timestamp):
    conn.execute('INSERT INTO shipment_events(order_id,status,title,detail,created_at) VALUES(?,?,?,?,?)',
                 (order_id, status, title, detail, timestamp))


def ineligible_reason(conn, order, timestamp):
    """Use the same eligibility rules for guidance and actual submission."""
    if order['status'] not in {'PAID', 'SHIPPED', 'COMPLETED'}:
        return '当前订单状态不支持退货'
    if order['status'] == 'COMPLETED':
        completed = conn.execute("SELECT created_at FROM shipment_events WHERE order_id=? AND status='COMPLETED' ORDER BY id LIMIT 1", (order['id'],)).fetchone()
        delivered_at = datetime.fromisoformat(completed['created_at'] if completed else order['updated_at'])
        if delivered_at.tzinfo is None:
            delivered_at = delivered_at.replace(tzinfo=timezone.utc)
        if datetime.fromisoformat(timestamp) > delivered_at + timedelta(days=7):
            return '订单已超过签收后 7 天的退货申请期限'
    return None


def request_return(conn, user, order_id, reason, timestamp):
    reason = reason.strip()
    if len(reason) < 2:
        raise HTTPException(422, '请填写至少两字的退货原因')
    conn.execute('BEGIN IMMEDIATE')
    order = conn.execute('SELECT * FROM orders WHERE id=? AND user_id=?', (order_id, user['id'])).fetchone()
    if not order:
        raise HTTPException(404, '订单不存在')
    if error := ineligible_reason(conn, order, timestamp):
        raise HTTPException(409, error)
    if conn.execute("SELECT 1 FROM returns WHERE order_id=? AND status IN ('REQUESTED','APPROVED','REFUNDED')", (order_id,)).fetchone():
        raise HTTPException(409, '该订单已有处理中或已退款的退货申请')
    return_id = 'RET-' + uuid.uuid4().hex[:8].upper()
    conn.execute('INSERT INTO returns(id,order_id,email,reason,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                 (return_id, order_id, user['email'], reason, 'REQUESTED', timestamp, timestamp))
    event(conn, order_id, 'RETURN_REQUESTED', '已申请退货', reason, timestamp)
    return return_id


def review(conn, user_id, return_id, payload, timestamp):
    conn.execute('BEGIN IMMEDIATE')
    row = conn.execute('SELECT * FROM returns WHERE id=?', (return_id,)).fetchone()
    if not row:
        raise HTTPException(404, '退货申请不存在')
    if row['status'] != 'REQUESTED' or row['version'] != payload.expected_version:
        raise HTTPException(409, '申请状态或版本已变化，请刷新后再操作')
    conn.execute('''UPDATE returns SET status=?,review_note=?,reviewed_by=?,reviewed_at=?,
        updated_at=?,version=version+1 WHERE id=?''',
        (payload.decision, payload.note, user_id, timestamp, timestamp, return_id))
    event(conn, row['order_id'], 'RETURN_' + payload.decision,
          '退货审核通过' if payload.decision == 'APPROVED' else '退货审核拒绝', payload.note, timestamp)


def refund(conn, user_id, return_id, payload, timestamp):
    conn.execute('BEGIN IMMEDIATE')
    row = conn.execute('SELECT * FROM returns WHERE id=?', (return_id,)).fetchone()
    if not row:
        raise HTTPException(404, '退货申请不存在')
    if row['status'] != 'APPROVED' or row['version'] != payload.expected_version:
        raise HTTPException(409, '仅当前版本的已通过申请可以退款，请刷新后再操作')
    order = conn.execute('SELECT * FROM orders WHERE id=?', (row['order_id'],)).fetchone()
    if not order or order['status'] not in {'PAID', 'SHIPPED', 'COMPLETED'}:
        raise HTTPException(409, '订单状态已变化，不能退款')
    if order['status'] == 'PAID' and not payload.restock:
        raise HTTPException(422, '未发货订单退款必须释放库存')
    if payload.restock:
        for item in json.loads(order['items']):
            changed = conn.execute('''UPDATE products SET stock=stock+?,version=version+1,updated_at=?
                WHERE id=? AND stock+?<=100000''',
                (item['quantity'], timestamp, item['product']['id'], item['quantity'])).rowcount
            if changed != 1:
                raise HTTPException(409, '商品库存无法回补，退款未执行，请先检查商品数据')
    conn.execute('''INSERT INTO refunds(id,return_id,order_id,amount,currency,restock,note,processed_by,created_at)
        VALUES(?,?,?,?,?,?,?,?,?)''',
        ('RF-' + uuid.uuid4().hex[:10].upper(), return_id, order['id'], order['total'], order['currency'],
         int(payload.restock), payload.note, user_id, timestamp))
    conn.execute("UPDATE returns SET status='REFUNDED',updated_at=?,version=version+1 WHERE id=?", (timestamp, return_id))
    conn.execute("UPDATE orders SET status='REFUNDED',updated_at=? WHERE id=?", (timestamp, order['id']))
    event(conn, order['id'], 'REFUNDED', '模拟退款完成',
          payload.note + ('；库存已回补' if payload.restock else '；商品不可再次销售，库存不回补'), timestamp)
