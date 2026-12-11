"""Attach reviewed local shipment revisions to exact fulfillment package plans."""
import json
from datetime import datetime, timezone

from business_workflows.store import digest, encoded

READ_ONLY = {'commerce_order_fulfillment_evidence'}


def scope_for(plan):
    scope = plan['context']['scope']
    return {'platform': scope['platform'], 'store_id': scope['store_id'], 'market': scope['market'],
            'synthetic': scope['demo'], 'sku': plan['order']['sku']}


def shipment_summary(record):
    return {key: record[key] for key in (
        'id', 'revision', 'document_sha256', 'shipment_ref', 'carrier_ref', 'tracking_ref',
        'source_ref', 'state', 'as_of', 'latest_milestone',
    )} | {'warehouse': record['scope']['warehouse']}


class OrderPackageEvidence:
    def __init__(self, planner):
        self.planner = planner
        self.ledger = planner.service.fulfillment
        self.core = planner.core
        with self.core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS order_package_evidence ('
                       'request_key TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL, '
                       'plan_id TEXT NOT NULL, package_ref TEXT NOT NULL, revision INTEGER NOT NULL, '
                       'order_identity TEXT NOT NULL, shipment_id TEXT NOT NULL, document TEXT NOT NULL, '
                       'UNIQUE(plan_id, package_ref, revision))')
            db.execute('CREATE INDEX IF NOT EXISTS order_package_evidence_shipment '
                       'ON order_package_evidence(shipment_id, order_identity, package_ref)')

    def _plan(self, plan_id, demo):
        plan = self.planner._load_plan(plan_id)
        if type(demo) is not bool or plan['context']['scope']['demo'] != demo:
            raise ValueError('order_fulfillment_plan_not_found')
        sha = digest({key: value for key, value in plan.items() if key not in ('id', 'sha256')})
        if plan['sha256'] != sha or plan['id'] != plan_id or plan_id != 'fulfillment_plan_' + sha[:24]:
            raise ValueError('order_package_plan_changed')
        return plan

    @staticmethod
    def _package(plan, package_ref):
        for item in plan['packages']:
            if item['package_ref'] == package_ref:
                return item
        raise ValueError('order_package_not_found')

    @staticmethod
    def _order_identity(plan):
        # Replanning the same order row preserves ownership of a shipment.
        order = plan['order']
        return digest([scope_for(plan), order['id'], order['order_id'], order['line_id']])

    def _owner_matches(self, db, shipment_id, plan, package_ref):
        return db.execute(
            'SELECT 1 FROM order_package_evidence WHERE shipment_id=? AND (order_identity<>? OR package_ref<>?) LIMIT 1',
            (shipment_id, self._order_identity(plan), package_ref),
        ).fetchone() is None

    @staticmethod
    def _events(db, plan_id, package_ref, binding_revision=None):
        if binding_revision is not None:
            rows = db.execute('SELECT document FROM order_package_evidence '
                              'WHERE plan_id=? AND package_ref=? AND revision=?',
                              (plan_id, package_ref, binding_revision)).fetchall()
        else:
            rows = db.execute('SELECT document FROM order_package_evidence WHERE plan_id=? AND package_ref=? '
                              'ORDER BY revision DESC LIMIT 30', (plan_id, package_ref)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def _receipt_status(self, link, demo):
        saved = link['shipment']
        try:
            original = self.ledger.get(saved['id'], revision=saved['revision'], synthetic=demo)
            latest = self.ledger.get(saved['id'], synthetic=demo)
        except ValueError:
            return 'unavailable'
        body = {key: value for key, value in link.items() if key != 'sha256'}
        if shipment_summary(original) != saved or digest(body) != link['sha256']:
            return 'unavailable'
        return 'current' if latest['revision'] == saved['revision'] else 'new_revision'

    def view(self, plan_id, demo, package_ref=None, shipment_ref=None, binding_revision=None):
        plan = self._plan(plan_id, demo)
        if package_ref is None and (shipment_ref is not None or binding_revision is not None):
            raise ValueError('order_package_not_found')
        packages = plan['packages'] if package_ref is None else [self._package(plan, package_ref)]
        if binding_revision is not None and (type(binding_revision) is not int or not 1 <= binding_revision <= 2**63 - 1):
            raise ValueError('order_package_binding_not_found')
        items = []
        with self.core.db() as db:
            for package in packages:
                ref = package['package_ref']
                events = self._events(db, plan_id, ref, binding_revision)
                if binding_revision is not None and not events:
                    raise ValueError('order_package_binding_not_found')
                latest = events[0] if events else None
                item = {'package_ref': ref, 'quantity': package['quantity'], 'latest': latest,
                        'receipt_status': self._receipt_status(latest, demo) if latest else 'missing'}
                if package_ref is not None and binding_revision is None:
                    filters = {**scope_for(plan), 'expected_quantity': package['quantity']}
                    if shipment_ref:
                        filters['shipment_ref'] = shipment_ref
                    catalog = self.ledger.list(scope=filters, limit=51)['items']
                    item.update(history=events, candidates=[shipment_summary(record) for record in catalog[:50]
                                                            if self._owner_matches(db, record['id'], plan, ref)],
                                candidates_truncated=len(catalog) > 50)
                items.append(item)
        return {'plan_id': plan_id, 'plan_sha256': plan['sha256'], 'items': items,
                'external_execution_allowed': False}

    def attach(self, plan_id, demo, expected_plan_sha256, package_ref, shipment_id, shipment_revision,
               expected_shipment_sha256, expected_binding_revision, confirmed, idempotency_key):
        if confirmed is not True:
            raise ValueError('order_package_confirmation_required')
        if type(expected_binding_revision) is not int or expected_binding_revision < 0:
            raise ValueError('order_package_binding_changed')
        if type(shipment_revision) is not int or shipment_revision < 1:
            raise ValueError('order_package_shipment_changed')
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 160:
            raise ValueError('order_package_invalid_key')
        request_sha256 = digest([plan_id, demo, expected_plan_sha256, package_ref, shipment_id, shipment_revision,
                                 expected_shipment_sha256, expected_binding_revision])
        with self.core.atomic() as db:
            replay = db.execute('SELECT request_sha256,document FROM order_package_evidence WHERE request_key=?',
                                (idempotency_key,)).fetchone()
            if replay:
                if replay[0] != request_sha256:
                    raise ValueError('order_package_idempotency_conflict')
                return json.loads(replay[1])
            plan = self._plan(plan_id, demo)
            if plan['sha256'] != expected_plan_sha256:
                raise ValueError('order_package_plan_changed')
            package = self._package(plan, package_ref)
            prior = db.execute('SELECT revision,document FROM order_package_evidence '
                               'WHERE plan_id=? AND package_ref=? ORDER BY revision DESC LIMIT 1',
                               (plan_id, package_ref)).fetchone()
            if (prior[0] if prior else 0) != expected_binding_revision:
                raise ValueError('order_package_binding_changed')
            record = self.ledger.get(shipment_id, synthetic=demo)
            if record['revision'] != shipment_revision or record['document_sha256'] != expected_shipment_sha256:
                raise ValueError('order_package_shipment_changed')
            if (record['expected_quantity'] != package['quantity'] or
                    any(record['scope'][key] != value for key, value in scope_for(plan).items())):
                raise ValueError('order_package_shipment_scope_mismatch')
            if not self._owner_matches(db, shipment_id, plan, package_ref):
                raise ValueError('order_package_shipment_already_linked')
            shipment = shipment_summary(record)
            if prior and json.loads(prior[1])['shipment'] == shipment:
                raise ValueError('order_package_shipment_already_current')
            event = {'plan_id': plan_id, 'plan_sha256': plan['sha256'], 'package_ref': package_ref,
                     'order_record_sha256': plan['order']['record_sha256'], 'quantity': package['quantity'],
                     'binding_revision': expected_binding_revision + 1, 'shipment': shipment,
                     'recorded_at': datetime.now(timezone.utc).isoformat(), 'external_execution_allowed': False}
            event['sha256'] = digest(event)
            db.execute('INSERT INTO order_package_evidence VALUES (?,?,?,?,?,?,?,?)',
                       (idempotency_key, request_sha256, plan_id, package_ref, event['binding_revision'],
                        self._order_identity(plan), shipment_id, encoded(event)))
        return event


def definitions(schema, string):
    boolean = {'type': 'boolean'}
    sha = {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}
    revision = {'type': 'integer', 'minimum': 1}
    return [
        ('commerce_order_fulfillment_evidence', '读取原包裹关联、货件凭据修订及同范围候选，仅查询本机账本', schema({
            'plan_id': string, 'demo': boolean, 'package_ref': string, 'shipment_ref': string,
            'binding_revision': revision,
        }, ['plan_id', 'demo'])),
        ('commerce_order_fulfillment_attach', '明确确认后保存原计划包裹与准确本地货件凭据修订的关联', schema({
            'plan_id': string, 'demo': boolean, 'expected_plan_sha256': sha, 'package_ref': string,
            'shipment_id': string, 'shipment_revision': revision, 'expected_shipment_sha256': sha,
            'expected_binding_revision': {'type': 'integer', 'minimum': 0}, 'confirmed': boolean,
            'idempotency_key': string,
        }, ['plan_id', 'demo', 'expected_plan_sha256', 'package_ref', 'shipment_id', 'shipment_revision',
            'expected_shipment_sha256', 'expected_binding_revision', 'confirmed', 'idempotency_key'])),
    ]
