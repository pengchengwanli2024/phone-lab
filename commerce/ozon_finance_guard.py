"""Ozon 2026 accrual finance reads (/v1/finance/accrual/*) and anti-auto-action price lock (/v1/product/import/prices).

Legacy /v3/finance/transaction/list and /totals were discontinued by Ozon in Sept 2026.
Price locks require explicit operator confirmation, min_price <= price, idempotency_key,
and strictly single-shot HTTP transport with no automatic retries on unknown outcomes.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import http.client
import json
import re
import ssl
import uuid

import ozon_reader
from ozon_image_writer import connection
from research import canonical, digest

PRICE_WRITE_PATH = '/v1/product/import/prices'
READ_ONLY = frozenset({'commerce_ozon_accrual_sync', 'commerce_ozon_price_guard_read'})
MAX_ACCRUAL_PAGES = 20
MAX_ACCRUAL_DAYS = 31
DETERMINISTIC_REJECTIONS = frozenset({'ozon_write_rejected', 'ozon_auth_or_permission', 'ozon_rate_limited'})

CATEGORY_MAP = (
    (('return', 'reverse', 'cancel'), 'return'),
    (('refund', 'compensation'), 'refund'),
    (('marketing', 'advert', 'promo', 'promotion', 'cpc', 'cpo', 'media'), 'advertising'),
    (('delivery', 'logistics', 'fulfillment', 'dropoff', 'pickup', 'crossdock', 'storage', 'warehouse', 'last_mile', 'shipment'), 'fulfillment'),
    (('delivered', 'sale', 'revenue'), 'sale'),
    (('commission', 'agent', 'fee', 'acquiring', 'service'), 'commission'),
    (('order', 'posting'), 'sale'),
)


def definitions(schema, string):
    return [
        (
            'commerce_ozon_accrual_sync',
            '只读拉取 Ozon 2026 新财务应计接口（/v1/finance/accrual/by-day 与 /postings）并投影为标准对账条目；不修改店铺或自动入账',
            schema(
                {
                    'date_from': {'type': 'string', 'pattern': r'^\d{4}-\d{2}-\d{2}$'},
                    'date_to': {'type': 'string', 'pattern': r'^\d{4}-\d{2}-\d{2}$'},
                    'posting_numbers': {'type': 'array', 'items': string, 'maxItems': 100},
                    'include_types': {'type': 'boolean'},
                },
                ['date_from', 'date_to'],
            ),
        ),
        (
            'commerce_ozon_price_guard_read',
            '只读核对 Ozon /v5/product/info/prices 售价、底价（min_price）与自动入促（auto_action_enabled）风险；不改价',
            schema(
                {
                    'offer_ids': {'type': 'array', 'items': string, 'maxItems': 100},
                    'product_ids': {'type': 'array', 'items': {'type': 'integer', 'minimum': 1}, 'maxItems': 100},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                },
            ),
        ),
        (
            'commerce_ozon_price_guard_lock',
            '经负责人明确确认后，单次调用 Ozon /v1/product/import/prices 锁定底价并禁用自动入促（auto_action_enabled=DISABLED）；未知绝不重发',
            schema(
                {
                    'offer_id': string,
                    'product_id': {'type': 'integer', 'minimum': 1},
                    'price': string,
                    'min_price': string,
                    'old_price': string,
                    'currency_code': {'type': 'string', 'pattern': r'^[A-Z]{3}$'},
                    'auto_action_enabled': {'type': 'string', 'enum': ['DISABLED', 'UNKNOWN']},
                    'min_price_for_auto_actions_enabled': {'type': 'boolean'},
                    'operator': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['offer_id', 'price', 'min_price', 'currency_code', 'operator', 'confirmed', 'idempotency_key'],
            ),
        ),
    ]


def _dec(value, field):
    if type(value) is bool or value is None:
        raise ValueError('ozon_price_guard_invalid_' + field)
    try:
        num = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ValueError('ozon_price_guard_invalid_' + field) from None
    if not num.is_finite():
        raise ValueError('ozon_price_guard_invalid_' + field)
    return num


def _opt_dec_str(value):
    if type(value) is bool or value is None or value == '':
        return None
    try:
        num = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return format(num, 'f') if num.is_finite() else None


def classify_accrual_category(operation_type):
    raw = str(operation_type or '').strip().lower()
    if not raw:
        return 'adjustment'
    for tokens, category in CATEGORY_MAP:
        if any(token in raw for token in tokens):
            return category
    return 'adjustment'


def project_accruals_to_settlement_lines(records):
    """Map Ozon /v1/finance/accrual/* rows into settlement_reconciliation-compatible entries."""
    projected = []
    for index, row in enumerate(records):
        if not isinstance(row, dict):
            continue
        accrual_id = str(row.get('accrual_id') or row.get('operation_id') or row.get('id') or f'row-{index}')
        posting = str(row.get('posting_number') or (row.get('posting') or {}).get('posting_number') or '').strip()
        op_type = str(row.get('operation_type') or row.get('type') or row.get('accrual_type') or '').strip()
        occurred = str(row.get('accrual_date') or row.get('operation_date') or row.get('date') or '').strip()
        currency = str(row.get('currency_code') or row.get('currency') or '').strip().upper()
        if not re.fullmatch('[A-Z]{3}', currency):
            currency = ''
        sku = str(row.get('offer_id') or row.get('sku') or '').strip()
        amount = _opt_dec_str(row.get('amount') if row.get('amount') is not None else row.get('accruals_for_sale'))
        if amount is not None:
            projected.append({
                'entry_id': f'ozon-accrual:{accrual_id}',
                'order_id': posting,
                'line_id': sku or posting or accrual_id,
                'sku': sku,
                'category': classify_accrual_category(op_type),
                'amount': amount,
                'currency': currency,
                'occurred_at': occurred,
                'document_ref': accrual_id,
                'raw_operation_type': op_type,
                'source': 'ozon_finance_accrual_api',
            })
        for svc_idx, svc in enumerate(row.get('services') or []):
            if not isinstance(svc, dict):
                continue
            svc_amt = _opt_dec_str(svc.get('price') if svc.get('price') is not None else svc.get('amount'))
            if svc_amt is None:
                continue
            svc_name = str(svc.get('name') or svc.get('type') or 'service').strip()
            projected.append({
                'entry_id': f'ozon-accrual:{accrual_id}:svc:{svc_idx}',
                'order_id': posting,
                'line_id': sku or posting or accrual_id,
                'sku': sku,
                'category': classify_accrual_category(svc_name),
                'amount': svc_amt,
                'currency': currency,
                'occurred_at': occurred,
                'document_ref': accrual_id,
                'raw_operation_type': svc_name,
                'source': 'ozon_finance_accrual_api',
            })
    return projected


def build_price_lock_body(
    *,
    offer_id,
    price,
    min_price,
    currency_code,
    product_id=None,
    old_price=None,
    auto_action_enabled='DISABLED',
    min_price_for_auto_actions_enabled=True,
):
    if not isinstance(offer_id, str) or not offer_id.strip() or len(offer_id) > 500:
        raise ValueError('ozon_price_guard_invalid_offer_id')
    if not isinstance(currency_code, str) or not re.fullmatch('[A-Z]{3}', currency_code):
        raise ValueError('ozon_price_guard_invalid_currency')
    if auto_action_enabled not in ('DISABLED', 'UNKNOWN'):
        raise ValueError('ozon_price_guard_auto_action_not_locked')
    if type(min_price_for_auto_actions_enabled) is not bool:
        raise ValueError('ozon_price_guard_invalid_toggle')
    price_dec = _dec(price, 'price')
    min_dec = _dec(min_price, 'min_price')
    if min_dec <= 0 or price_dec < min_dec:
        raise ValueError('ozon_price_guard_price_below_floor')
    item = {
        'offer_id': offer_id.strip(),
        'price': format(price_dec, 'f'),
        'min_price': format(min_dec, 'f'),
        'currency_code': currency_code,
        'auto_action_enabled': auto_action_enabled,
        'min_price_for_auto_actions_enabled': min_price_for_auto_actions_enabled,
    }
    if product_id is not None:
        if type(product_id) is not int or not 0 < product_id <= 2**53 - 1:
            raise ValueError('ozon_price_guard_invalid_product_id')
        item['product_id'] = product_id
    if old_price is not None and str(old_price).strip():
        old_dec = _dec(old_price, 'old_price')
        if old_dec < price_dec:
            raise ValueError('ozon_price_guard_old_price_below_price')
        item['old_price'] = format(old_dec, 'f')
    return {'prices': [item]}


def post_price_lock_once(body, client_id, api_key):
    if type(body) is not dict or set(body) != {'prices'} or type(body['prices']) is not list or len(body['prices']) != 1:
        raise ValueError('ozon_price_guard_invalid_body')
    raw = json.dumps(body).encode()
    conn = connection()
    try:
        conn.request(
            'POST',
            PRICE_WRITE_PATH,
            body=raw,
            headers={
                'Content-Type': 'application/json',
                'Client-Id': client_id,
                'Api-Key': api_key,
                'User-Agent': 'local-commerce-price-guard/0.1',
            },
        )
        response = conn.getresponse()
        data = response.read(1024 * 1024 + 1)
        if response.status == 400:
            raise ozon_reader.ConnectionIssue('ozon_write_rejected', 400)
        if response.status in (401, 403):
            raise ozon_reader.ConnectionIssue('ozon_auth_or_permission', response.status)
        if response.status == 429:
            raise ozon_reader.ConnectionIssue('ozon_rate_limited', 429)
        if response.status != 200 or len(data) > 1024 * 1024:
            raise ozon_reader.ConnectionIssue('ozon_write_outcome_unknown', response.status)
        value = json.loads(data)
        if type(value) is not dict:
            raise ozon_reader.ConnectionIssue('ozon_write_outcome_unknown')
        return value, hashlib.sha256(data).hexdigest()
    except (OSError, TimeoutError, ssl.SSLError, http.client.HTTPException, ValueError) as exc:
        if isinstance(exc, ozon_reader.ConnectionIssue):
            raise
        raise ozon_reader.ConnectionIssue('ozon_write_outcome_unknown') from None
    finally:
        conn.close()


class OzonFinanceGuard:
    def __init__(self, service, reader=None, writer=None):
        self.service = service
        self.core = service.core
        self.live = service.live
        self.reader = reader or ozon_reader.post
        self.writer = writer or post_price_lock_once
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS ozon_price_guards('
                'id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL, '
                'connection TEXT NOT NULL, offer_id TEXT NOT NULL, '
                'request_sha256 TEXT NOT NULL, status TEXT NOT NULL, '
                'document TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)'
            )

    def invoke(self, name, args):
        if name == 'commerce_ozon_accrual_sync':
            return self.accrual_sync(**args)
        if name == 'commerce_ozon_price_guard_read':
            return self.price_guard_read(**args)
        if name == 'commerce_ozon_price_guard_lock':
            return self.price_guard_lock(**args)
        raise ValueError('unknown_tool')

    def _credentials(self):
        with self.live.config_lock:
            cfg = self.live.config()
        cid, key, conn = cfg.get('ozon_client_id', ''), cfg.get('ozon_api_key', ''), cfg.get('connection_id', '')
        if not cid or not key or not conn:
            raise ValueError('ozon_finance_store_not_configured')
        return conn, cid, key

    def accrual_sync(self, date_from, date_to, posting_numbers=None, include_types=True):
        start = datetime.fromisoformat(date_from).date()
        end = datetime.fromisoformat(date_to).date()
        if end < start or (end - start).days > MAX_ACCRUAL_DAYS:
            raise ValueError('ozon_accrual_window_invalid')
        conn, client_id, api_key = self._credentials()
        accruals = []
        evidence = []
        if posting_numbers:
            body = {'posting_numbers': list(posting_numbers)}
            raw, sha = self.reader(ozon_reader.ENDPOINTS['finance_accrual_postings'], body, client_id, api_key)
            rows = raw.get('result') if isinstance(raw.get('result'), list) else raw.get('postings') or raw.get('items') or []
            if not isinstance(rows, list):
                raise ozon_reader.ConnectionIssue('unexpected_accrual_schema')
            accruals.extend(rows)
            evidence.append({'endpoint': ozon_reader.ENDPOINTS['finance_accrual_postings'], 'response_sha256': sha, 'count': len(rows)})
        else:
            last_id = ''
            seen_cursors = set()
            for page in range(MAX_ACCRUAL_PAGES):
                body = {
                    'date_from': date_from + 'T00:00:00Z',
                    'date_to': date_to + 'T23:59:59Z',
                    'limit': 1000,
                }
                if last_id:
                    body['last_id'] = last_id
                raw, sha = self.reader(ozon_reader.ENDPOINTS['finance_accrual_by_day'], body, client_id, api_key)
                container = raw.get('result') if isinstance(raw.get('result'), dict) else raw
                rows = container.get('accruals') if isinstance(container.get('accruals'), list) else container.get('items') if isinstance(container.get('items'), list) else []
                accruals.extend(rows)
                evidence.append({'endpoint': ozon_reader.ENDPOINTS['finance_accrual_by_day'], 'page': page, 'response_sha256': sha, 'count': len(rows)})
                next_id = str(container.get('last_id') or '')
                if not next_id or not rows or next_id in seen_cursors:
                    break
                seen_cursors.add(next_id)
                last_id = next_id
        accrual_types = []
        if include_types:
            try:
                raw_types, types_sha = self.reader(ozon_reader.ENDPOINTS['finance_accrual_types'], {}, client_id, api_key)
                accrual_types = raw_types.get('result') if isinstance(raw_types.get('result'), list) else raw_types.get('types') or []
                evidence.append({'endpoint': ozon_reader.ENDPOINTS['finance_accrual_types'], 'response_sha256': types_sha, 'count': len(accrual_types)})
            except ozon_reader.ConnectionIssue:
                accrual_types = []
        lines = project_accruals_to_settlement_lines(accruals)
        observed = datetime.now(timezone.utc).isoformat()
        snapshot_doc = {
            'schema': 'ozon-finance-accruals-v1',
            'date_from': date_from,
            'date_to': date_to,
            'accrual_count': len(accruals),
            'settlement_lines': lines,
            'accrual_types': accrual_types,
            'evidence': evidence,
            'observed_at': observed,
        }
        encoded = canonical(snapshot_doc)
        sha = digest(encoded)
        snap_id = str(uuid.uuid4())
        with self.core.db() as db:
            db.execute('INSERT INTO live_snapshots VALUES (?,?,?,?,?,?)', (snap_id, conn, 'finance_accruals', encoded, sha, observed))
            db.execute('INSERT OR REPLACE INTO live_latest VALUES (?,?,?)', (conn, 'finance_accruals', snap_id))
        return {
            'schema': 'ozon-finance-accruals-v1',
            'snapshot_id': snap_id,
            'snapshot_sha256': sha,
            'date_from': date_from,
            'date_to': date_to,
            'accrual_count': len(accruals),
            'settlement_line_count': len(lines),
            'settlement_lines': lines[:100],
            'evidence': evidence,
            'observed_at': observed,
            'external_execution_allowed': False,
        }

    def price_guard_read(self, offer_ids=None, product_ids=None, limit=100):
        conn, client_id, api_key = self._credentials()
        flt = {'visibility': 'ALL'}
        if offer_ids:
            flt['offer_id'] = list(offer_ids)
        if product_ids:
            flt['product_id'] = list(product_ids)
        body = {'filter': flt, 'limit': limit}
        raw, sha = self.reader(ozon_reader.ENDPOINTS['product_prices'], body, client_id, api_key)
        rows = raw.get('items') if isinstance(raw.get('items'), list) else (raw.get('result') or {}).get('items') or []
        projected = []
        at_risk = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            price_info = row.get('price') if isinstance(row.get('price'), dict) else {}
            auto_enabled = str(price_info.get('auto_action_enabled') or row.get('auto_action_enabled') or 'UNKNOWN').upper()
            min_price = _opt_dec_str(price_info.get('min_price'))
            risk = auto_enabled != 'DISABLED' or not min_price or Decimal(min_price) <= 0
            if risk:
                at_risk += 1
            projected.append({
                'product_id': row.get('product_id'),
                'offer_id': row.get('offer_id'),
                'price': _opt_dec_str(price_info.get('price')),
                'min_price': min_price,
                'old_price': _opt_dec_str(price_info.get('old_price')),
                'marketing_seller_price': _opt_dec_str(price_info.get('marketing_seller_price')),
                'currency_code': price_info.get('currency_code'),
                'auto_action_enabled': auto_enabled,
                'auto_action_risk': risk,
            })
        return {
            'schema': 'ozon-price-guard-read-v1',
            'connection_id': conn,
            'items': projected,
            'total': len(projected),
            'auto_action_risk_count': at_risk,
            'response_sha256': sha,
            'observed_at': datetime.now(timezone.utc).isoformat(),
            'external_execution_allowed': False,
        }

    def price_guard_lock(
        self,
        *,
        offer_id,
        price,
        min_price,
        currency_code,
        operator,
        confirmed,
        idempotency_key,
        product_id=None,
        old_price=None,
        auto_action_enabled='DISABLED',
        min_price_for_auto_actions_enabled=True,
    ):
        if confirmed is not True or not isinstance(operator, str) or not operator.strip():
            raise ValueError('ozon_price_guard_confirmation_required')
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 160:
            raise ValueError('ozon_price_guard_idempotency_required')
        body = build_price_lock_body(
            offer_id=offer_id,
            price=price,
            min_price=min_price,
            currency_code=currency_code,
            product_id=product_id,
            old_price=old_price,
            auto_action_enabled=auto_action_enabled,
            min_price_for_auto_actions_enabled=min_price_for_auto_actions_enabled,
        )
        conn, client_id, api_key = self._credentials()
        req_sha = digest(canonical({'connection': conn, 'body': body, 'operator': operator.strip()}))
        now_ts = datetime.now(timezone.utc).isoformat()
        with self.core.atomic(reuse=True) as db:
            prior = db.execute(
                'SELECT id, request_sha256, status, document FROM ozon_price_guards WHERE idempotency_key=?',
                (idempotency_key,),
            ).fetchone()
            if prior:
                if prior[1] != req_sha:
                    raise ValueError('ozon_price_guard_idempotency_conflict')
                return json.loads(prior[3])
            guard_id = 'opg_' + uuid.uuid4().hex[:24]
            initial = {
                'id': guard_id,
                'idempotency_key': idempotency_key,
                'offer_id': offer_id.strip(),
                'operator': operator.strip(),
                'status': 'submitting',
                'body': body,
                'request_sha256': req_sha,
                'response_sha256': None,
                'error': None,
                'created_at': now_ts,
                'updated_at': now_ts,
            }
            db.execute(
                'INSERT INTO ozon_price_guards VALUES (?,?,?,?,?,?,?,?,?)',
                (guard_id, idempotency_key, conn, offer_id.strip(), req_sha, 'submitting', canonical(initial), now_ts, now_ts),
            )
        error = None
        response_sha = None
        raw = None
        try:
            raw, response_sha = self.writer(body, client_id, api_key)
        except Exception as exc:
            error = exc.code if isinstance(exc, ozon_reader.ConnectionIssue) else 'ozon_write_outcome_unknown'
        if error == 'ozon_connect_failed_before_write':
            status = 'failed_before_dispatch'
        elif error in DETERMINISTIC_REJECTIONS:
            status = 'failed_rejected'
        elif error:
            status = 'unknown'
        else:
            status = 'accepted'
        done_ts = datetime.now(timezone.utc).isoformat()
        final_doc = {
            **initial,
            'status': status,
            'error': error,
            'response_sha256': response_sha,
            'result': raw.get('result') if isinstance(raw, dict) else None,
            'updated_at': done_ts,
        }
        with self.core.atomic(reuse=True) as db:
            db.execute(
                'UPDATE ozon_price_guards SET status=?, document=?, updated_at=? WHERE id=?',
                (status, canonical(final_doc), done_ts, guard_id),
            )
            db.execute(
                'INSERT INTO live_http(job,endpoint,request_sha,response_sha,error,at)VALUES(?,?,?,?,?,?)',
                (guard_id, PRICE_WRITE_PATH, req_sha, response_sha, error, done_ts),
            )
        return final_doc
