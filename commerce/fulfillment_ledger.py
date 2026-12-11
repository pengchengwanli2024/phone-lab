"""Durable local shipment evidence from dispatch through delivery or exception."""
from datetime import date, datetime, timezone
import hashlib
import json
import time
import uuid

from decision_checks import shipment_reconcile
VERSION = 'fulfillment-ledger-v1'
MILESTONES = ('dispatched', 'picked_up', 'in_transit', 'delivered', 'exception', 'returned')
PLATFORMS = ('ozon', 'tiktok', 'amazon', 'mercado', 'temu', 'other')
SCOPE_FILTERS = ('platform', 'store_id', 'market', 'warehouse', 'synthetic', 'sku', 'shipment_ref', 'expected_quantity')


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _text(value, name, maximum=500, optional=False):
    if optional and value in (None, ''):
        return ''
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or any(ord(char) < 32 for char in value):
        raise ValueError('invalid_fulfillment_' + name)
    return value.strip()


def _date(value, name):
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError('invalid_fulfillment_' + name) from None
    return parsed, value


def _integer(value, name, minimum=0, maximum=10 ** 6):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError('invalid_fulfillment_' + name)
    return value


def _milestones(value, shipped, as_of):
    if not isinstance(value, list) or len(value) > 50:
        raise ValueError('invalid_fulfillment_milestones')
    rows, seen = [], set()
    for row in value:
        if not isinstance(row, dict) or not {'type', 'event_date', 'source_ref'} <= set(row) or set(row) - {'type', 'event_date', 'source_ref', 'note'}:
            raise ValueError('invalid_fulfillment_milestone')
        kind = row['type']
        if kind not in MILESTONES:
            raise ValueError('invalid_fulfillment_milestone_type')
        event_date, event_text = _date(row['event_date'], 'milestone_date')
        if not shipped <= event_date <= as_of:
            raise ValueError('invalid_fulfillment_milestone_date')
        source = _text(row['source_ref'], 'milestone_source', 1000)
        note = '' if row.get('note') in (None, '') else _text(row['note'], 'milestone_note', 500)
        identity = (kind, event_text, source, note)
        rows.append({'type': kind, 'event_date': event_text, 'source_ref': source, 'note': note})
        seen.add(identity)
    rows.sort(key=lambda row: (row['event_date'], MILESTONES.index(row['type'])))
    return rows


def normalize(data):
    required = {
        'platform', 'store_id', 'market', 'warehouse', 'sku', 'shipment_ref',
        'carrier_ref', 'tracking_ref', 'expected_quantity', 'shipped_date', 'as_of',
        'events', 'claims', 'milestones', 'source_ref', 'synthetic',
    }
    if not isinstance(data, dict) or set(data) != required:
        raise ValueError('invalid_fulfillment_input')
    platform = data['platform']
    if platform not in PLATFORMS or type(data['synthetic']) is not bool:
        raise ValueError('invalid_fulfillment_input')
    shipped_date, shipped_text = _date(data['shipped_date'], 'shipped_date')
    as_of_date, as_of_text = _date(data['as_of'], 'as_of')
    if shipped_date > as_of_date:
        raise ValueError('invalid_fulfillment_shipped_date')
    expected = _integer(data['expected_quantity'], 'expected_quantity', 1)
    events = data['events']
    claims = data['claims']
    if not isinstance(events, list) or not isinstance(claims, list):
        raise ValueError('invalid_fulfillment_input')
    body = {
        'platform': platform,
        'store_id': _text(data['store_id'], 'store_id', 200),
        'market': _text(data['market'], 'market', 20).upper(),
        'warehouse': _text(data['warehouse'], 'warehouse', 200),
        'sku': _text(data['sku'], 'sku', 200),
        'shipment_ref': _text(data['shipment_ref'], 'shipment_ref', 200),
        'carrier_ref': _text(data['carrier_ref'], 'carrier_ref', 200, optional=True),
        'tracking_ref': _text(data['tracking_ref'], 'tracking_ref', 200, optional=True),
        'expected_quantity': expected,
        'shipped_date': shipped_text,
        'as_of': as_of_text,
        'events': events,
        'claims': claims,
        'milestones': _milestones(data['milestones'], shipped_date, as_of_date),
        'source_ref': _text(data['source_ref'], 'source_ref', 2000),
        'synthetic': data['synthetic'],
    }
    # Reuse the established reconciliation parser so event, claim and quantity
    # semantics cannot drift between the stateless check and the saved ledger.
    shipment_reconcile({
        'as_of': as_of_text,
        'shipment': {
            'shipment_ref': body['shipment_ref'],
            'sku': body['sku'],
            'expected_quantity': expected,
            'shipped_date': shipped_text,
        },
        'events': events,
        'claims': claims,
    })
    return body


def identity(scope, *, legacy=False):
    basis = {key: scope[key] for key in ('platform', 'store_id', 'market', 'warehouse', 'shipment_ref', 'sku')}
    if not legacy:
        basis['synthetic'] = scope['synthetic']
    return digest(basis)


def evaluate(scope):
    reconciliation = shipment_reconcile({
        'as_of': scope['as_of'],
        'shipment': {
            'shipment_ref': scope['shipment_ref'],
            'sku': scope['sku'],
            'expected_quantity': scope['expected_quantity'],
            'shipped_date': scope['shipped_date'],
        },
        'events': scope['events'],
        'claims': scope['claims'],
    })
    milestones = scope['milestones']
    latest = milestones[-1] if milestones else None
    # Prefer the most recent dated outcome over transport progress. Same-day
    # outcomes retain the conservative order set by _milestones.
    outcome = next((row for row in reversed(milestones)
                    if row['type'] in ('delivered', 'exception', 'returned')), latest)
    state = outcome['type'] if outcome else 'awaiting_evidence'
    gaps = []
    if not scope['milestones']:
        gaps.append('missing_fulfillment_milestones')
    if not scope['carrier_ref']:
        gaps.append('missing_carrier')
    if not scope['tracking_ref']:
        gaps.append('missing_tracking_ref')
    if reconciliation['warnings']:
        gaps.extend(reconciliation['warnings'])
    return {
        'state': state,
        'latest_milestone': latest,
        'evidence_gaps': sorted(set(gaps)),
        'reconciliation': reconciliation,
        'external_tracking_verified': False,
        'claim_submitted': False,
    }


class FulfillmentLedger:
    def __init__(self, service):
        self.service = service
        self.core = service.core
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS fulfillment_shipments('
                'id TEXT PRIMARY KEY,identity TEXT NOT NULL,revision INTEGER NOT NULL,'
                'scope TEXT NOT NULL,document TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL)'
            )
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS fulfillment_identity ON fulfillment_shipments(identity)')
            db.execute(
                'CREATE TABLE IF NOT EXISTS fulfillment_commands('
                'key TEXT PRIMARY KEY,request_sha256 TEXT NOT NULL,response TEXT NOT NULL)'
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS fulfillment_receipt_revision ON fulfillment_commands("
                "json_extract(response,'$.id'),json_extract(response,'$.revision'),"
                "json_extract(response,'$.scope.synthetic'))"
            )

    def _load(self, db, record_id):
        row = db.execute(
            'SELECT id,identity,revision,scope,document,created,updated FROM fulfillment_shipments WHERE id=?',
            (record_id,),
        ).fetchone()
        if row is None:
            raise ValueError('fulfillment_not_found')
        return {
            'id': row[0], 'identity': row[1], 'revision': row[2],
            'scope': json.loads(row[3]), 'document': json.loads(row[4]),
            'created_at': row[5], 'updated_at': row[6],
        }

    def _public(self, row):
        scope = row['scope']
        evaluation = evaluate(scope)
        return {
            'version': VERSION,
            'id': row['id'],
            'identity_sha256': row['identity'],
            'revision': row['revision'],
            'scope': {key: scope[key] for key in ('platform', 'store_id', 'market', 'warehouse', 'sku', 'synthetic')},
            'shipment_ref': scope['shipment_ref'],
            'carrier_ref': scope['carrier_ref'],
            'tracking_ref': scope['tracking_ref'],
            'expected_quantity': scope['expected_quantity'],
            'shipped_date': scope['shipped_date'],
            'as_of': scope['as_of'],
            'milestones': scope['milestones'],
            'shipment_events': scope['events'],
            'claims': scope['claims'],
            'source_ref': scope['source_ref'],
            **evaluation,
            'document_sha256': digest(scope),
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
            'external_execution_allowed': False,
            'notice': 'Local evidence only. Carrier tracking, dispatch and claims are not independently verified or submitted.',
        }

    def get(self, record_id, revision=None, synthetic=None):
        if synthetic is not None and type(synthetic) is not bool:
            raise ValueError('invalid_fulfillment_scope')
        with self.core.db() as db:
            row = self._load(db, record_id)
            mode = row['scope']['synthetic']
            if synthetic is not None and synthetic != mode:
                raise ValueError('fulfillment_not_found')
            if revision is None:
                return self._public(row)
            if type(revision) is not int or not 1 <= revision <= row['revision']:
                raise ValueError('fulfillment_revision_not_found')
            if revision == row['revision']:
                return self._public(row)
            # Each successful save already freezes its response with the command.
            # Use its original data mode so legacy cross-mode edits cannot expose older evidence.
            saved = db.execute(
                "SELECT response FROM fulfillment_commands WHERE json_extract(response,'$.id')=? "
                "AND json_extract(response,'$.revision')=? AND json_extract(response,'$.scope.synthetic')=?",
                (record_id, revision, int(mode)),
            ).fetchone()
        if saved is None:
            raise ValueError('fulfillment_revision_not_found')
        return json.loads(saved[0])

    def list(self, scope=None, limit=50):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('invalid_fulfillment_limit')
        clauses, params = [], []
        if scope is not None:
            if not isinstance(scope, dict) or set(scope) - set(SCOPE_FILTERS):
                raise ValueError('invalid_fulfillment_scope')
            if 'synthetic' in scope and type(scope['synthetic']) is not bool:
                raise ValueError('invalid_fulfillment_scope')
            if 'expected_quantity' in scope:
                _integer(scope['expected_quantity'], 'expected_quantity', 1)
            for key in SCOPE_FILTERS:
                if key in scope:
                    clauses.append("json_extract(scope, '$.' || ?)=?")
                    params.extend((key, scope[key]))
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        with self.core.db() as db:
            rows = db.execute(
                'SELECT id FROM fulfillment_shipments' + where + ' ORDER BY updated DESC,id DESC LIMIT ?',
                (*params, limit),
            ).fetchall()
        return {
            'items': [self.get(row[0]) for row in rows],
            'external_execution_allowed': False,
            'notice': 'Saved local fulfillment evidence; no carrier or marketplace write is performed.',
        }

    def save(self, data, record_id=None, expected_revision=0, confirmed=False, idempotency_key=None):
        if confirmed is not True:
            raise ValueError('fulfillment_confirmation_required')
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('fulfillment_revision_conflict')
        checked = normalize(data)
        ident = identity(checked)
        legacy_ident = identity(checked, legacy=True)
        if record_id is not None:
            record_id = _text(record_id, 'record_id', 80)
        key = _text(idempotency_key, 'idempotency_key', 160)
        request = {
            'record_id': record_id, 'expected_revision': expected_revision,
            'data': checked, 'confirmed': True,
        }
        request_sha = digest(request)
        with self.core.atomic() as db:
            prior = db.execute('SELECT request_sha256,response FROM fulfillment_commands WHERE key=?', (key,)).fetchone()
            if prior:
                if prior[0] != request_sha:
                    raise ValueError('fulfillment_idempotency_conflict')
                return json.loads(prior[1])
            stamp = time.time()
            if record_id is None:
                if expected_revision != 0:
                    raise ValueError('fulfillment_revision_conflict')
                existing = db.execute(
                    "SELECT id FROM fulfillment_shipments WHERE identity=? "
                    "OR (identity=? AND json_extract(scope,'$.synthetic')=?)",
                    (ident, legacy_ident, int(checked['synthetic'])),
                ).fetchone()
                if existing:
                    raise ValueError('fulfillment_record_exists')
                record_id = 'fulfill_' + uuid.uuid4().hex
                db.execute(
                    'INSERT INTO fulfillment_shipments VALUES (?,?,?,?,?,?,?)',
                    (record_id, ident, 1, json.dumps(checked, ensure_ascii=False, sort_keys=True), stamp, stamp, stamp),
                )
            else:
                row = self._load(db, record_id)
                if row['revision'] != expected_revision:
                    raise ValueError('fulfillment_revision_conflict')
                if row['identity'] not in (ident, legacy_ident) or row['scope']['synthetic'] != checked['synthetic']:
                    raise ValueError('fulfillment_identity_changed')
                db.execute(
                    'UPDATE fulfillment_shipments SET revision=revision+1,scope=?,document=?,updated=? WHERE id=?',
                    (json.dumps(checked, ensure_ascii=False, sort_keys=True), stamp, stamp, record_id),
                )
            response = self.get(record_id)
            db.execute(
                'INSERT INTO fulfillment_commands VALUES (?,?,?)',
                (key, request_sha, json.dumps(response, ensure_ascii=False, sort_keys=True)),
            )
        return response

    def invoke(self, name, args):
        method = {
            'commerce_fulfillment_list': self.list,
            'commerce_fulfillment_get': self.get,
            'commerce_fulfillment_save': self.save,
        }.get(name)
        if method is None:
            raise ValueError('unknown_tool')
        try:
            return method(**args)
        except TypeError:
            raise ValueError('fulfillment_invalid_arguments') from None


def definitions(schema, string):
    scope = {
        'type': 'object',
        'properties': {
            'platform': {'type': 'string'},
            'store_id': {'type': 'string'},
            'market': {'type': 'string'},
            'warehouse': {'type': 'string'},
            'synthetic': {'type': 'boolean'},
            'sku': {'type': 'string'},
            'shipment_ref': {'type': 'string'},
            'expected_quantity': {'type': 'integer', 'minimum': 1, 'maximum': 1000000},
        },
        'additionalProperties': False,
    }
    data = {'type': 'object'}
    return [
        ('commerce_fulfillment_list', '读取本机履约账本；不代表承运商或平台已确认物流状态', schema({'scope': scope, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}})),
        ('commerce_fulfillment_get', '读取当前或指定修订的本地履约证据，可指定示例或当前资料范围；不访问承运商', schema({
            'record_id': string, 'revision': {'type': 'integer', 'minimum': 1},
            'synthetic': {'type': 'boolean'},
        }, ['record_id'])),
        ('commerce_fulfillment_save', '保存或更新本地出库、揽收、运输、送达、异常和退回证据；不提交承运商动作或索赔', schema({'data': data, 'record_id': string, 'expected_revision': {'type': 'integer', 'minimum': 0}, 'confirmed': {'type': 'boolean'}, 'idempotency_key': string}, ['data', 'confirmed', 'idempotency_key'])),
    ]
