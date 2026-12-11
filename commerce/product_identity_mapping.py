"""Explicit candidate-to-seller-product identity mapping with source invalidation."""
from contextlib import nullcontext
import hashlib
import json
import re
import time
import uuid


VERSION = 'product-identity-mapping-v1'


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _text(value, name, maximum=500):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or any(ord(char) < 32 for char in value):
        raise ValueError('invalid_product_identity_' + name)
    return value.strip()


def _scope_text(scope):
    return digest(scope)


def _candidate(scope):
    return (
        scope.get('origin') == 'research_candidate_not_inventory'
        or scope.get('inventory_type') == 'candidate'
        or str(scope.get('sku') or '').upper().startswith('CANDIDATE:')
    )


class ProductIdentityMappings:
    def __init__(self, service):
        self.service = service
        self.core = service.core
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS product_identity_mappings('
                'id TEXT PRIMARY KEY,source_case_id TEXT NOT NULL UNIQUE,revision INTEGER NOT NULL,'
                'status TEXT NOT NULL,document TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS product_identity_commands('
                'key TEXT PRIMARY KEY,request_sha256 TEXT NOT NULL,response TEXT NOT NULL)'
            )

    def _case(self, case_id, db=None):
        with (self.core.db() if db is None else nullcontext(db)) as connection:
            row = connection.execute(
                'SELECT id,connection,row_key,scope,currency,created FROM org_cases WHERE id=?',
                (case_id,),
            ).fetchone()
        if row is None:
            raise ValueError('product_identity_case_not_found')
        return {'id': row[0], 'connection': row[1], 'row_key': row[2], 'scope': json.loads(row[3]), 'currency': row[4], 'created_at': row[5]}

    def _row(self, source_case_id, db=None):
        if not isinstance(source_case_id, str) or not re.fullmatch('[a-zA-Z0-9_-]{1,160}', source_case_id):
            raise ValueError('product_identity_not_found')
        with (self.core.db() if db is None else nullcontext(db)) as connection:
            row = connection.execute(
                'SELECT id,source_case_id,revision,status,document,created,updated FROM product_identity_mappings WHERE source_case_id=?',
                (source_case_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            'id': row[0], 'source_case_id': row[1], 'revision': row[2],
            'stored_status': row[3], 'document': json.loads(row[4]),
            'created_at': row[5], 'updated_at': row[6],
        }

    def _public(self, row, db=None):
        doc = row['document']
        status = row['stored_status']
        stale_reason = None
        if status == 'active':
            try:
                source = self._case(row['source_case_id'], db)
                target = self._case(doc['target_case_id'], db)
                if _scope_text(source['scope']) != doc['source_scope_sha256']:
                    stale_reason = 'source_scope_changed'
                elif _scope_text(target['scope']) != doc['target_scope_sha256']:
                    stale_reason = 'target_scope_changed'
                elif target['connection'] != doc['target_store_ref'] or (
                    source['connection'] and source['connection'] != target['connection']
                ):
                    stale_reason = 'store_scope_changed'
                elif not _candidate(source['scope']) or _candidate(target['scope']):
                    stale_reason = 'identity_role_changed'
                elif source['scope'].get('platform') != target['scope'].get('platform') or source['scope'].get('market') != target['scope'].get('market'):
                    stale_reason = 'scope_mismatch'
                elif (source['scope'].get('synthetic') is True) != (target['scope'].get('synthetic') is True):
                    stale_reason = 'mode_mismatch'
            except ValueError:
                stale_reason = 'mapped_case_missing'
        effective = 'stale' if stale_reason else status
        return {
            'version': VERSION,
            'id': row['id'],
            'source_case_id': row['source_case_id'],
            'target_case_id': doc['target_case_id'],
            'target_sku': doc['target_sku'],
            'target_product_id': doc['target_product_id'],
            'target_store_ref': doc['target_store_ref'],
            'target_platform': doc['target_platform'],
            'target_market': doc['target_market'],
            'variant_spec': doc['variant_spec'],
            'evidence_ref': doc['evidence_ref'],
            'source_scope_sha256': doc['source_scope_sha256'],
            'target_scope_sha256': doc['target_scope_sha256'],
            'mapping_sha256': digest(row['document']),
            'revision': row['revision'],
            'status': effective,
            'stale_reason': stale_reason,
            'withdrawn_reason': doc.get('withdrawn_reason'),
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
            'external_execution_allowed': False,
            'notice': 'Explicit local identity mapping only; target SKU and product evidence remain caller-supplied and are not independently verified.',
        }

    def get(self, source_case_id):
        row = self._row(source_case_id)
        if row is None:
            raise ValueError('product_identity_not_found')
        return self._public(row)

    def for_case(self, source_case_id, *, db=None):
        row = self._row(source_case_id, db)
        return None if row is None else self._public(row, db)

    def list(self, limit=100):
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError('invalid_product_identity_limit')
        with self.core.db() as db:
            ids = [r[0] for r in db.execute(
                'SELECT source_case_id FROM product_identity_mappings ORDER BY updated DESC,id DESC LIMIT ?',
                (limit,),
            ).fetchall()]
        return {'items': [self.get(source_case_id) for source_case_id in ids], 'external_execution_allowed': False}

    def targets(self, source_case_id, limit=100):
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError('invalid_product_identity_limit')
        source = self._case(source_case_id)
        if not _candidate(source['scope']):
            raise ValueError('product_identity_source_not_candidate')
        with self.core.db() as db:
            rows = db.execute(
                'SELECT id,connection,scope FROM org_cases WHERE id<>? AND connection<>? ORDER BY created,id LIMIT 1000',
                (source_case_id, ''),
            ).fetchall()
        items = []
        for case_id, connection, scope_json in rows:
            scope = json.loads(scope_json)
            if (
                _candidate(scope)
                or source['connection'] and connection != source['connection']
                or not scope.get('product_id')
                or not scope.get('sku')
                or scope.get('platform') != source['scope'].get('platform')
                or scope.get('market') != source['scope'].get('market')
                or (scope.get('synthetic') is True) != (source['scope'].get('synthetic') is True)
            ):
                continue
            items.append({
                'case_id': case_id,
                'sku': scope['sku'],
                'product_id': str(scope['product_id']),
                'platform': scope.get('platform'),
                'market': scope.get('market'),
                'inventory_type': scope.get('inventory_type'),
                'label': scope.get('label') or scope.get('sku'),
                'store_ref': connection,
                'scope_sha256': _scope_text(scope),
            })
            if len(items) == limit:
                break
        return {'source_case_id': source_case_id, 'items': items, 'external_execution_allowed': False}

    def save(self, source_case_id, target_case_id, variant_spec, evidence_ref, confirmed=False,
             expected_revision=0, idempotency_key=None):
        if confirmed is not True:
            raise ValueError('product_identity_confirmation_required')
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('product_identity_revision_conflict')
        source = self._case(source_case_id)
        target = self._case(target_case_id)
        if not _candidate(source['scope']):
            raise ValueError('product_identity_source_not_candidate')
        if _candidate(target['scope']):
            raise ValueError('product_identity_target_not_inventory')
        if source['connection'] and target['connection'] != source['connection']:
            raise ValueError('product_identity_store_scope_mismatch')
        if target['scope'].get('platform') != source['scope'].get('platform') or target['scope'].get('market') != source['scope'].get('market'):
            raise ValueError('product_identity_scope_mismatch')
        if (source['scope'].get('synthetic') is True) != (target['scope'].get('synthetic') is True):
            raise ValueError('product_identity_mode_mismatch')
        if not target['connection'] or not target['scope'].get('product_id') or not target['scope'].get('sku'):
            raise ValueError('product_identity_target_incomplete')
        variant_spec = _text(variant_spec, 'variant_spec', 200)
        evidence_ref = _text(evidence_ref, 'evidence_ref', 1000)
        key = _text(idempotency_key, 'idempotency_key', 160)
        document = {
            'target_case_id': target_case_id,
            'target_sku': str(target['scope']['sku']),
            'target_product_id': str(target['scope']['product_id']),
            'target_store_ref': target['connection'],
            'target_platform': target['scope'].get('platform'),
            'target_market': target['scope'].get('market'),
            'variant_spec': variant_spec,
            'evidence_ref': evidence_ref,
            'source_scope_sha256': _scope_text(source['scope']),
            'target_scope_sha256': _scope_text(target['scope']),
        }
        request = {'action': 'save', 'source_case_id': source_case_id, 'target_case_id': target_case_id,
                   'variant_spec': variant_spec, 'evidence_ref': evidence_ref,
                   'expected_revision': expected_revision}
        request_sha = digest(request)
        with self.core.atomic() as db:
            prior = db.execute('SELECT request_sha256,response FROM product_identity_commands WHERE key=?', (key,)).fetchone()
            if prior:
                if prior[0] != request_sha:
                    raise ValueError('product_identity_idempotency_conflict')
                return json.loads(prior[1])
            for case in (source, target):
                current = self._case(case['id'], db)
                if current['connection'] != case['connection'] or _scope_text(current['scope']) != _scope_text(case['scope']):
                    raise ValueError('product_identity_scope_changed')
            stamp = time.time()
            row = db.execute('SELECT id,revision,status FROM product_identity_mappings WHERE source_case_id=?', (source_case_id,)).fetchone()
            if row is None:
                if expected_revision != 0:
                    raise ValueError('product_identity_revision_conflict')
                mapping_id = 'productmap_' + uuid.uuid4().hex
                db.execute(
                    'INSERT INTO product_identity_mappings VALUES (?,?,?,?,?,?,?)',
                    (mapping_id, source_case_id, 1, 'active', json.dumps(document, ensure_ascii=False, sort_keys=True), stamp, stamp),
                )
            else:
                if row[1] != expected_revision:
                    raise ValueError('product_identity_revision_conflict')
                mapping_id = row[0]
                db.execute(
                    'UPDATE product_identity_mappings SET revision=revision+1,status=?,document=?,updated=? WHERE id=?',
                    ('active', json.dumps(document, ensure_ascii=False, sort_keys=True), stamp, mapping_id),
                )
            response = self.get(source_case_id)
            db.execute(
                'INSERT INTO product_identity_commands VALUES (?,?,?)',
                (key, request_sha, json.dumps(response, ensure_ascii=False, sort_keys=True)),
            )
        return response

    def withdraw(self, source_case_id, expected_revision, reason, confirmed=False, idempotency_key=None):
        if confirmed is not True:
            raise ValueError('product_identity_withdraw_confirmation_required')
        reason = _text(reason, 'withdraw_reason', 500)
        key = _text(idempotency_key, 'idempotency_key', 160)
        request = {'action': 'withdraw', 'source_case_id': source_case_id,
                   'expected_revision': expected_revision, 'reason': reason}
        request_sha = digest(request)
        with self.core.atomic() as db:
            prior = db.execute('SELECT request_sha256,response FROM product_identity_commands WHERE key=?', (key,)).fetchone()
            if prior:
                if prior[0] != request_sha:
                    raise ValueError('product_identity_idempotency_conflict')
                return json.loads(prior[1])
            row = db.execute('SELECT id,revision,status,document FROM product_identity_mappings WHERE source_case_id=?', (source_case_id,)).fetchone()
            if row is None:
                raise ValueError('product_identity_not_found')
            if row[2] == 'withdrawn':
                raise ValueError('product_identity_already_withdrawn')
            if row[1] != expected_revision:
                raise ValueError('product_identity_revision_conflict')
            document = json.loads(row[3])
            document['withdrawn_reason'] = reason
            db.execute(
                "UPDATE product_identity_mappings SET revision=revision+1,status='withdrawn',document=?,updated=? WHERE id=?",
                (json.dumps(document, ensure_ascii=False, sort_keys=True), time.time(), row[0]),
            )
            response = self.get(source_case_id)
            db.execute(
                'INSERT INTO product_identity_commands VALUES (?,?,?)',
                (key, request_sha, json.dumps(response, ensure_ascii=False, sort_keys=True)),
            )
        return response

    def invoke(self, name, args):
        method = {
            'commerce_product_identity_get': self.get,
            'commerce_product_identity_list': self.list,
            'commerce_product_identity_targets': self.targets,
            'commerce_product_identity_save': self.save,
            'commerce_product_identity_withdraw': self.withdraw,
        }.get(name)
        if method is None:
            raise ValueError('unknown_tool')
        try:
            return method(**args)
        except TypeError:
            raise ValueError('product_identity_invalid_arguments') from None


def definitions(schema, string):
    return [
        ('commerce_product_identity_get', '读取候选到真实商品/SKU的显式映射及当前失效状态；不修改对象', schema({'source_case_id': string}, ['source_case_id'])),
        ('commerce_product_identity_list', '读取本地商品身份映射；不代表外部核实', schema({'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200}})),
        ('commerce_product_identity_targets', '列出同店同市场可映射的已有商品；不自动选择或写入库存', schema({'source_case_id': string, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200}}, ['source_case_id'])),
        ('commerce_product_identity_save', '明确保存候选到真实商品/SKU、变体规格和证据的本地映射；不修改平台商品或库存', schema({'source_case_id': string, 'target_case_id': string, 'variant_spec': string, 'evidence_ref': string, 'confirmed': {'type': 'boolean'}, 'expected_revision': {'type': 'integer', 'minimum': 0}, 'idempotency_key': string}, ['source_case_id', 'target_case_id', 'variant_spec', 'evidence_ref', 'confirmed', 'idempotency_key'])),
        ('commerce_product_identity_withdraw', '明确撤回本地商品身份映射并保留历史；不修改候选、平台商品或库存', schema({'source_case_id': string, 'expected_revision': {'type': 'integer', 'minimum': 1}, 'reason': string, 'confirmed': {'type': 'boolean'}, 'idempotency_key': string}, ['source_case_id', 'expected_revision', 'reason', 'confirmed', 'idempotency_key'])),
    ]
