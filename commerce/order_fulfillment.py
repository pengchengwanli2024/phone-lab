"""Order-bound local fulfillment branches without stock or carrier writes."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from order_package_evidence import OrderPackageEvidence, definitions as package_evidence_definitions


SCHEMA = 'commerce-order-fulfillment-plan-v1'


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _text(value, name, limit=300):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(char) < 32 for char in value):
        raise ValueError('order_fulfillment_invalid_' + name)
    return value.strip()


def _sha(value, name='source_sha256'):
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value):
        raise ValueError('order_fulfillment_invalid_' + name)
    return value


def _quantity(value, name='quantity'):
    if type(value) is not int or not 1 <= value <= 1_000_000:
        raise ValueError('order_fulfillment_invalid_' + name)
    return value


def _timestamp(value):
    if not isinstance(value, str) or not value or len(value) > 64:
        raise ValueError('order_fulfillment_invalid_observed_at')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise ValueError('order_fulfillment_invalid_observed_at') from None
    if parsed.tzinfo is None:
        raise ValueError('order_fulfillment_invalid_observed_at')
    return parsed.astimezone(timezone.utc).isoformat()


def _inventory(rows, sku):
    if type(rows) is not list or not 1 <= len(rows) <= 50:
        raise ValueError('order_fulfillment_inventory_required')
    normalized, identities = [], set()
    required = {'warehouse', 'sku', 'available_quantity', 'source_ref', 'observed_at', 'source_sha256'}
    for row in rows:
        if type(row) is not dict or set(row) != required:
            raise ValueError('order_fulfillment_invalid_inventory')
        warehouse = _text(row['warehouse'], 'warehouse', 160)
        row_sku = _text(row['sku'], 'sku', 160)
        if row_sku != sku:
            raise ValueError('order_fulfillment_inventory_sku_mismatch')
        if (warehouse, row_sku) in identities:
            raise ValueError('order_fulfillment_duplicate_inventory')
        identities.add((warehouse, row_sku))
        available = row['available_quantity']
        if type(available) is not int or not 0 <= available <= 1_000_000:
            raise ValueError('order_fulfillment_invalid_available_quantity')
        entry = {
            'warehouse': warehouse,
            'sku': row_sku,
            'available_quantity': available,
            'source_ref': _text(row['source_ref'], 'source_ref', 1000),
            'observed_at': _timestamp(row['observed_at']),
            'source_sha256': _sha(row['source_sha256']),
        }
        entry['evidence_sha256'] = digest(entry)
        normalized.append(entry)
    return normalized


def _inventory_checks(inventory, max_age_minutes, created, current):
    earliest = current - timedelta(minutes=max_age_minutes)
    checks = []
    for entry in inventory:
        observed = datetime.fromisoformat(entry['observed_at'])
        status = 'current'
        if observed > created:
            status = 'future'
        elif observed < earliest:
            status = 'stale'
        checks.append({'warehouse': entry['warehouse'], 'observed_at': entry['observed_at'],
                       'evidence_sha256': entry['evidence_sha256'], 'status': status})
    return checks


def _packages(rows, context, sku, quantity):
    if rows is None:
        rows = [{'package_ref': str(context['order']['line_id']) + '-package-1',
                 'line_id': context['order']['line_id'], 'sku': sku, 'quantity': quantity}]
    if type(rows) is not list or not 1 <= len(rows) <= 100:
        raise ValueError('order_fulfillment_packages_invalid')
    normalized, references, total = [], set(), 0
    for row in rows:
        if type(row) is not dict or set(row) != {'package_ref', 'line_id', 'sku', 'quantity'}:
            raise ValueError('order_fulfillment_packages_invalid')
        reference = _text(row['package_ref'], 'package_ref', 160)
        if reference in references:
            raise ValueError('order_fulfillment_duplicate_package')
        references.add(reference)
        if str(row['line_id']) != str(context['order']['line_id']) or row['sku'] != sku:
            raise ValueError('order_fulfillment_package_scope_mismatch')
        amount = _quantity(row['quantity'])
        total += amount
        normalized.append({'package_ref': reference, 'line_id': context['order']['line_id'],
                           'sku': sku, 'quantity': amount})
    if total != quantity:
        raise ValueError('order_fulfillment_package_quantity_mismatch')
    return normalized


def _allocate(inventory, quantity):
    remaining, allocations = quantity, []
    for entry in inventory:
        available = entry['available_quantity']
        if available <= 0 or remaining <= 0:
            continue
        amount = min(available, remaining)
        remaining -= amount
        allocations.append({
            'warehouse': entry['warehouse'],
            'sku': entry['sku'],
            'quantity': amount,
            'source_ref': entry['source_ref'],
            'observed_at': entry['observed_at'],
            'source_sha256': entry['source_sha256'],
            'evidence_sha256': entry['evidence_sha256'],
        })
    return allocations, remaining


def _map_packages(packages, allocations, remainder):
    sources = [{'kind': 'stock', **row} for row in allocations]
    if remainder:
        sources.append({**remainder, 'reason': 'inventory_shortage'} if remainder['kind'] == 'purchase' else remainder.copy())
    cursor = 0
    mapped = []
    for package in packages:
        remaining, parts = package['quantity'], []
        while remaining:
            source = sources[cursor]
            amount = min(remaining, source['quantity'])
            parts.append({key: value for key, value in source.items() if key in ('kind', 'warehouse', 'source_ref', 'reason')} | {'quantity': amount})
            source['quantity'] -= amount
            remaining -= amount
            if source['quantity'] == 0:
                cursor += 1
        mapped.append({**package, 'sources': parts})
    return mapped


class OrderFulfillmentPlanner:
    def __init__(self, service):
        self.service = service
        self.core = service.core
        with self.core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS order_fulfillment_plans('
                       'id TEXT PRIMARY KEY,document TEXT NOT NULL,created_at TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS order_fulfillment_commands('
                       'idempotency_key TEXT PRIMARY KEY,request_sha256 TEXT NOT NULL,plan_id TEXT NOT NULL)')
        self.package_evidence = OrderPackageEvidence(self)

    def _source(self, demo, platform, store_id, market, order_id, import_batch_id=None, expected_source_sha256=None):
        context = self.service.order_support._current(
            demo, platform, store_id, market, order_id, import_batch_id, expected_source_sha256)
        filters = {'demo': demo, 'platform': platform, 'store_id': store_id, 'market': market}
        response = self.service.order_imports.orders(import_batch_id, filters) if import_batch_id else self.service.invoke('commerce_orders_list', filters)
        rows = [row for row in response['orders'] if row.get('id') == context['order']['id']]
        if len(rows) != 1:
            raise ValueError('order_fulfillment_source_unavailable')
        row = rows[0]
        if row.get('source_sha256') != context['order']['source_sha256']:
            raise ValueError('order_fulfillment_source_changed')
        sku = _text(row.get('sku'), 'sku', 160)
        raw_quantity = row.get('quantity')
        if isinstance(raw_quantity, str) and raw_quantity.isdigit():
            raw_quantity = int(raw_quantity)
        quantity = _quantity(raw_quantity)
        return context, row, sku, quantity

    @staticmethod
    def _task_matches(task, context):
        if not isinstance(task, dict) or not isinstance(task.get('input'), dict):
            return False
        source = task['input'].get('source_context')
        order = source.get('order') if isinstance(source, dict) else None
        if (not isinstance(source, dict) or not isinstance(order, dict)
                or source.get('entity_kind') != 'order'
                or order.get('record_sha256') != context['order']['record_sha256']
                or source.get('scope') != context['scope']):
            return False
        entity = source.get('entity_id')
        if entity not in (context['order']['id'], context['order']['order_id']):
            return False
        return True

    def _task_link(self, task_id, context):
        if task_id is None:
            return {'linked': False, 'task_id': None, 'reason': 'task_not_supplied'}
        task = self.core.invoke('commerce_task_get', {'task_id': task_id})
        if not self._task_matches(task, context):
            raise ValueError('order_fulfillment_task_scope_mismatch')
        return {'linked': True, 'task_id': task['id'], 'reason': None}

    def tasks(self, demo, platform, store_id, market, order_id,
              expected_source_sha256=None, import_batch_id=None):
        context = self.service.order_support._current(
            demo, platform, store_id, market, order_id, import_batch_id, expected_source_sha256)
        with self.core.db() as db:
            rows = db.execute(
                "SELECT id,status,payload FROM tasks "
                "WHERE json_extract(payload,'$.input.source_context.entity_kind')='order' "
                "AND json_extract(payload,'$.input.source_context.entity_id') IN (?,?) "
                "AND json_extract(payload,'$.input.source_context.scope.demo')=? "
                "AND json_extract(payload,'$.input.source_context.scope.platform')=? "
                "AND json_extract(payload,'$.input.source_context.scope.store_id')=? "
                "AND json_extract(payload,'$.input.source_context.scope.market')=? "
                "AND json_extract(payload,'$.input.source_context.order.record_sha256')=? "
                "ORDER BY rowid DESC",
                (context['order']['id'], context['order']['order_id'], int(demo),
                 platform, store_id, market, context['order']['record_sha256']),
            ).fetchall()
        items, total = [], 0
        for task_id, status, payload in rows:
            try:
                task = json.loads(payload)
            except (TypeError, ValueError):
                continue
            if not isinstance(task, dict):
                continue
            task = {**task, 'id': task_id, 'status': status}
            if not self._task_matches(task, context):
                continue
            total += 1
            if len(items) >= 50:
                continue
            raw_title = task.get('input', {}).get('title')
            title = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else '未命名任务'
            items.append({
                'id': task_id,
                'title': title[:300],
                'kind': str(task.get('kind') or 'unknown')[:40],
                'status': str(status or 'unknown')[:40],
            })
        return {
            'schema': 'commerce-order-fulfillment-task-candidates-v1',
            'context_sha256': context['context_sha256'],
            'order': {
                'id': context['order']['id'],
                'order_id': context['order']['order_id'],
                'line_id': context['order']['line_id'],
                'source_sha256': context['order']['source_sha256'],
                'record_sha256': context['order']['record_sha256'],
            },
            'items': items,
            'total': total,
            'truncated': total > len(items),
            'external_execution_allowed': False,
        }

    def prepare(self, demo, platform, store_id, market, order_id, inventory, idempotency_key,
                expected_source_sha256=None, import_batch_id=None, task_id=None, packages=None):
        key = _text(idempotency_key, 'idempotency_key', 160)
        context, row, sku, quantity = self._source(
            demo, platform, store_id, market, order_id, import_batch_id, expected_source_sha256)
        stock_evidence = _inventory(inventory, sku)
        package_rows = _packages(packages, context, sku, quantity)
        task_link = self._task_link(task_id, context)
        request = {
            'action': 'order_fulfillment_prepare',
            'scope': context['scope'],
            'order': {'id': context['order']['id'], 'order_id': context['order']['order_id'],
                      'line_id': context['order']['line_id'], 'sku': sku, 'quantity': quantity,
                      'record_sha256': context['order']['record_sha256'], 'source_sha256': context['order']['source_sha256']},
            'inventory': stock_evidence,
            'packages': package_rows,
            'task_id': task_id if task_id is not None else '',
        }
        request_sha256 = digest(request)
        max_age_minutes = self.service.operations.rules(demo)['max_age_minutes']
        with self.core.atomic() as db:
            prior = db.execute('SELECT request_sha256,plan_id FROM order_fulfillment_commands WHERE idempotency_key=?', (key,)).fetchone()
            if prior:
                if prior[0] != request_sha256:
                    raise ValueError('order_fulfillment_idempotency_conflict')
                return self.get(prior[1])
            created = datetime.now(timezone.utc)
            created_at = created.isoformat()
            checks = _inventory_checks(stock_evidence, max_age_minutes, created, created)
            fresh_inventory = [entry for entry, check in zip(stock_evidence, checks, strict=True)
                               if check['status'] == 'current']
            allocations, shortage = _allocate(fresh_inventory, quantity)
            branches = []
            remainder = None
            status = 'ready_for_packing'
            if allocations:
                branches.append({'kind': 'stock', 'quantity': quantity - shortage, 'allocations': allocations})
            if shortage:
                if len(fresh_inventory) != len(stock_evidence):
                    status = 'needs_inventory_review'
                    remainder = {'kind': 'inventory_review', 'quantity': shortage}
                else:
                    status = 'purchase_required'
                    reason = 'inventory_shortage' if allocations else 'inventory_evidence_missing'
                    remainder = {'kind': 'purchase', 'quantity': shortage, 'reason': reason}
                branches.append(remainder)
            body = {
                'schema': SCHEMA,
                'context': context,
                'order': request['order'],
                'inventory': stock_evidence,
                'inventory_max_age_minutes': max_age_minutes,
                'task_link': task_link,
                'branches': branches,
                'packages': _map_packages(package_rows, allocations, remainder),
                'status': status,
                'inventory_verified': False,
                'stock_reserved': False,
                'purchase_submitted': False,
                'package_created': False,
                'carrier_submitted': False,
                'external_execution_allowed': False,
                'created_at': created_at,
            }
            body['sha256'] = digest(body)
            body['id'] = 'fulfillment_plan_' + body['sha256'][:24]
            db.execute('INSERT INTO order_fulfillment_plans VALUES (?,?,?)',
                       (body['id'], canonical(body), created_at))
            db.execute('INSERT INTO order_fulfillment_commands VALUES (?,?,?)',
                       (key, request_sha256, body['id']))
        return self.get(body['id'])

    def _load_plan(self, plan_id):
        _text(plan_id, 'plan_id', 80)
        with self.core.db() as db:
            row = db.execute('SELECT document FROM order_fulfillment_plans WHERE id=?', (plan_id,)).fetchone()
        if row is None:
            raise ValueError('order_fulfillment_plan_not_found')
        return json.loads(row[0])

    def get(self, plan_id):
        plan = self._load_plan(plan_id)
        context = plan['context']
        try:
            current = self.service.order_support._current(
                **context['scope'], order_id=context['order']['id'],
                import_batch_id=context['order']['import_batch_id'],
                expected_source_sha256=context['order']['source_sha256'])
            source_status, reason = ('current', None) if current == context else ('stale', 'order_fulfillment_source_changed')
        except ValueError as error:
            source_status, reason = 'stale', str(error)
        max_age_minutes = plan.get('inventory_max_age_minutes')
        if max_age_minutes is None:
            max_age_minutes = self.service.operations.rules(context['scope']['demo'])['max_age_minutes']
        checks = _inventory_checks(plan['inventory'], max_age_minutes,
                                   datetime.fromisoformat(plan['created_at']), datetime.now(timezone.utc))
        if source_status == 'current' and any(check['status'] != 'current' for check in checks):
            source_status, reason = 'stale', 'order_fulfillment_inventory_review_required'
        return {**plan, 'source_status': source_status, 'stale_reason': reason, 'inventory_checks': checks}

    def invoke(self, name, args):
        return {'prepare': self.prepare, 'get': self.get, 'tasks': self.tasks,
                'evidence': self.package_evidence.view, 'attach': self.package_evidence.attach}[
            name.removeprefix('commerce_order_fulfillment_')](**args)


def definitions(schema, string):
    sha = {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}
    inventory = {
        'type': 'object',
        'properties': {
            'warehouse': string,
            'sku': string,
            'available_quantity': {'type': 'integer', 'minimum': 0, 'maximum': 1000000},
            'source_ref': {'type': 'string', 'minLength': 1, 'maxLength': 1000},
            'observed_at': {'type': 'string', 'minLength': 1, 'maxLength': 64},
            'source_sha256': sha,
        },
        'required': ['warehouse', 'sku', 'available_quantity', 'source_ref', 'observed_at', 'source_sha256'],
        'additionalProperties': False,
    }
    package = {
        'type': 'object',
        'properties': {
            'package_ref': string,
            'line_id': string,
            'sku': string,
            'quantity': {'type': 'integer', 'minimum': 1, 'maximum': 1000000},
        },
        'required': ['package_ref', 'line_id', 'sku', 'quantity'],
        'additionalProperties': False,
    }
    return package_evidence_definitions(schema, string) + [
        ('commerce_order_fulfillment_prepare',
         '从准确订单与原任务建立本地库存/采购分支和多包裹草稿；不预留库存、不采购、不生成面单或发货',
         schema({
             'demo': {'type': 'boolean'},
             'platform': string,
             'store_id': string,
             'market': {'type': 'string', 'pattern': '^[A-Z]{2}$'},
             'order_id': string,
             'expected_source_sha256': sha,
             'import_batch_id': string,
             'task_id': string,
             'inventory': {'type': 'array', 'minItems': 1, 'maxItems': 50, 'items': inventory},
             'packages': {'type': 'array', 'minItems': 1, 'maxItems': 100, 'items': package},
             'idempotency_key': string,
         }, ['demo', 'platform', 'store_id', 'market', 'order_id', 'inventory', 'idempotency_key'])),
        ('commerce_order_fulfillment_get',
         '只读读取订单履约分支草稿并复核原订单版本；不预留库存或执行采购、包装、发货',
         schema({'plan_id': string}, ['plan_id'])),
        ('commerce_order_fulfillment_tasks',
         '只读列出与当前订单、店铺和来源版本精确匹配的原任务摘要；不返回任务正文或扩大执行权限',
         schema({
             'demo': {'type': 'boolean'},
             'platform': string,
             'store_id': string,
             'market': {'type': 'string', 'pattern': '^[A-Z]{2}$'},
             'order_id': string,
             'expected_source_sha256': sha,
             'import_batch_id': string,
         }, ['demo', 'platform', 'store_id', 'market', 'order_id'])),
    ]
