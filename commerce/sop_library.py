"""Versioned local SOPs derived only from current confirmed business facts."""
from datetime import date, datetime, timezone
import json
import uuid
from research import canonical, digest


VERSION = 'commerce-sop-v1'
FIELDS = {'title', 'purpose', 'steps', 'applicability', 'exclusions', 'owner',
          'effective_from', 'effective_until', 'review_note', 'fact_ids'}


def now(): return datetime.now(timezone.utc)
def stamp(value=None): return (value or now()).astimezone(timezone.utc).isoformat()


def text(value, name, maximum=4000):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError('invalid_sop_' + name)
    return value.strip()


def iso_day(value, name):
    if not isinstance(value, str):
        raise ValueError('invalid_sop_' + name)
    try:
        return date.fromisoformat(value), value
    except ValueError:
        raise ValueError('invalid_sop_' + name) from None


class SOPLibrary:
    def __init__(self, service):
        self.service = service
        self.core = service.core
        with self.core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS sop_documents (id TEXT PRIMARY KEY,document TEXT,status TEXT,revision INTEGER,created_at TEXT,updated_at TEXT,withdrawn_at TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS sop_commands (idempotency_key TEXT PRIMARY KEY,request_sha256 TEXT,response TEXT,created_at TEXT)')

    @staticmethod
    def _validate(value):
        if not isinstance(value, dict) or set(value) != FIELDS:
            raise ValueError('invalid_sop_fields')
        fact_ids = value['fact_ids']
        if not isinstance(fact_ids, list) or not 1 <= len(fact_ids) <= 20 or any(not isinstance(item, str) for item in fact_ids) or len(set(fact_ids)) != len(fact_ids):
            raise ValueError('invalid_sop_fact_ids')
        steps = value['steps']
        if not isinstance(steps, list) or not 1 <= len(steps) <= 20 or any(not isinstance(step, str) for step in steps):
            raise ValueError('invalid_sop_steps')
        start, start_text = iso_day(value['effective_from'], 'effective_from')
        end, end_text = iso_day(value['effective_until'], 'effective_until')
        if end < start:
            raise ValueError('invalid_sop_effective_period')
        return {'title': text(value['title'], 'title', 160),
                'purpose': text(value['purpose'], 'purpose', 2000),
                'steps': [text(step, 'step', 1000) for step in steps],
                'applicability': text(value['applicability'], 'applicability', 2000),
                'exclusions': text(value['exclusions'], 'exclusions', 2000),
                'owner': text(value['owner'], 'owner', 160),
                'effective_from': start_text, 'effective_until': end_text,
                'review_note': text(value['review_note'], 'review_note', 2000),
                'fact_ids': fact_ids}

    def _row(self, ident):
        with self.core.db() as db:
            row = db.execute('SELECT id,document,status,revision,created_at,updated_at,withdrawn_at FROM sop_documents WHERE id=?', (ident,)).fetchone()
        if not row: raise ValueError('sop_not_found')
        return row

    def _public(self, row, current=None):
        current = current or now()
        document = json.loads(row[1]); facts = []
        reasons = []
        for ref in document['fact_refs']:
            try: fact = self.service.memory.get(ref['id'])
            except ValueError:
                facts.append({'id': ref['id'], 'effective_status': 'missing'}); reasons.append('sop_fact_missing'); continue
            facts.append({'id': fact['id'], 'content': fact['content'], 'effective_status': fact['effective_status'],
                          'revision': fact['revision'], 'sha256': fact['sha256'], 'scope': fact['scope']})
            if fact['effective_status'] != 'confirmed' or fact['revision'] != ref['revision'] or fact['sha256'] != ref['sha256']:
                reasons.append('sop_fact_changed')
        effective = row[2]
        if effective == 'active':
            start = date.fromisoformat(document['effective_from']); end = date.fromisoformat(document['effective_until'])
            today = current.date()
            if today < start: effective = 'scheduled'
            elif today > end: effective = 'expired'; reasons.append('sop_expired')
        if reasons and row[2] == 'active' and effective == 'active': effective = 'stale'
        digest_value = digest(canonical({'document': document, 'status': row[2], 'revision': row[3]}))
        return {'version': VERSION, 'id': row[0], **document, 'facts': facts,
                'status': row[2], 'effective_status': effective, 'invalid_reasons': sorted(set(reasons)),
                'revision': row[3], 'sha256': digest_value, 'created_at': row[4], 'updated_at': row[5],
                'withdrawn_at': row[6], 'external_execution_allowed': False}

    def get(self, sop_id, current=None):
        return self._public(self._row(sop_id), current)

    def save(self, document, demo=False, sop_id=None, expected_revision=0, idempotency_key=None, confirmed=False):
        value = self._validate(document)
        if type(demo) is not bool or type(expected_revision) is not int or expected_revision < 0 or type(confirmed) is not bool:
            raise ValueError('invalid_sop_request')
        key = text(idempotency_key, 'idempotency_key', 160)
        try:
            facts = [self.service.memory.get(fact_id) for fact_id in value['fact_ids']]
        except ValueError:
            raise ValueError('sop_facts_not_confirmed') from None
        if any(fact['layer'] != 'L2' or fact['effective_status'] != 'confirmed' or fact['synthetic'] != demo for fact in facts):
            raise ValueError('sop_facts_not_confirmed')
        scope = facts[0]['scope']
        if any(fact['scope'] != scope or fact['synthetic'] != facts[0]['synthetic'] for fact in facts):
            raise ValueError('sop_scope_mismatch')
        refs = [{k: fact[k] for k in ('id', 'revision', 'sha256')} for fact in facts]
        payload = {**value, 'fact_refs': refs, 'scope': scope, 'synthetic': demo}
        request = {'action': 'save', 'sop_id': sop_id, 'expected_revision': expected_revision,
                   'document': payload, 'confirmed': confirmed}
        request_sha = digest(canonical(request))
        with self.core.atomic() as db:
            prior = db.execute('SELECT request_sha256,response FROM sop_commands WHERE idempotency_key=?', (key,)).fetchone()
            if prior:
                if prior[0] != request_sha: raise ValueError('sop_idempotency_conflict')
                return json.loads(prior[1])
            at = stamp()
            if sop_id is None:
                if expected_revision != 0: raise ValueError('sop_revision_conflict')
                sop_id = 'sop_' + uuid.uuid4().hex
                db.execute('INSERT INTO sop_documents VALUES (?,?,?,?,?,?,?)',
                           (sop_id, canonical(payload), 'draft', 1, at, at, None))
            else:
                row = self._row(sop_id)
                if row[2] != 'draft': raise ValueError('sop_not_editable')
                if row[3] != expected_revision: raise ValueError('sop_revision_conflict')
                db.execute("UPDATE sop_documents SET document=?,revision=revision+1,updated_at=? WHERE id=?",
                           (canonical(payload), at, sop_id))
            result = self.get(sop_id)
            db.execute('INSERT INTO sop_commands VALUES (?,?,?,?)', (key, request_sha, canonical(result), at))
            return result

    def publish(self, sop_id, expected_revision, expected_sha256, confirmed, idempotency_key, current=None):
        if confirmed is not True or type(expected_revision) is not int: raise ValueError('sop_publish_confirmation_required')
        key = text(idempotency_key, 'idempotency_key', 160)
        request = {'action': 'publish', 'sop_id': sop_id, 'expected_revision': expected_revision, 'expected_sha256': expected_sha256}
        request_sha = digest(canonical(request))
        with self.core.atomic() as db:
            prior = db.execute('SELECT request_sha256,response FROM sop_commands WHERE idempotency_key=?', (key,)).fetchone()
            if prior:
                if prior[0] != request_sha: raise ValueError('sop_idempotency_conflict')
                return json.loads(prior[1])
            current_value = self.get(sop_id, current)
            if current_value['revision'] != expected_revision or current_value['sha256'] != expected_sha256:
                raise ValueError('sop_revision_conflict')
            if current_value['status'] != 'draft': raise ValueError('sop_not_draft')
            if any(fact['effective_status'] != 'confirmed' for fact in current_value['facts']):
                raise ValueError('sop_facts_changed')
            at = stamp(current)
            db.execute("UPDATE sop_documents SET status='active',revision=revision+1,updated_at=? WHERE id=?", (at, sop_id))
            result = self.get(sop_id, current)
            db.execute('INSERT INTO sop_commands VALUES (?,?,?,?)', (key, request_sha, canonical(result), at))
            return result

    def withdraw(self, sop_id, expected_revision, expected_sha256, confirmed, idempotency_key, reason):
        if confirmed is not True: raise ValueError('sop_withdraw_confirmation_required')
        reason = text(reason, 'withdraw_reason', 1000)
        key = text(idempotency_key, 'idempotency_key', 160)
        request = {'action': 'withdraw', 'sop_id': sop_id, 'expected_revision': expected_revision,
                   'expected_sha256': expected_sha256, 'reason': reason}
        request_sha = digest(canonical(request))
        with self.core.atomic() as db:
            prior = db.execute('SELECT request_sha256,response FROM sop_commands WHERE idempotency_key=?', (key,)).fetchone()
            if prior:
                if prior[0] != request_sha: raise ValueError('sop_idempotency_conflict')
                return json.loads(prior[1])
            current = self.get(sop_id)
            if current['revision'] != expected_revision or current['sha256'] != expected_sha256:
                raise ValueError('sop_revision_conflict')
            at = stamp()
            db.execute("UPDATE sop_documents SET status='withdrawn',revision=revision+1,updated_at=?,withdrawn_at=? WHERE id=?",
                       (at, at, sop_id))
            result = self.get(sop_id)
            result['withdraw_reason'] = reason
            db.execute('INSERT INTO sop_commands VALUES (?,?,?,?)', (key, request_sha, canonical(result), at))
            return result

    def list(self, demo=False, limit=100):
        if type(demo) is not bool or type(limit) is not int or not 1 <= limit <= 200: raise ValueError('invalid_sop_query')
        with self.core.db() as db: rows = db.execute('SELECT id,document FROM sop_documents ORDER BY updated_at DESC LIMIT 1000').fetchall()
        items=[self._public(self._row(row[0])) for row in rows if json.loads(row[1])['synthetic']==demo]
        return {'items': items[:limit], 'truncated': len(items)>limit, 'external_execution_allowed': False}

    def search(self, query, demo=False):
        query = text(query, 'query', 160).casefold()
        result = self.list(demo, 200)
        return {'items': [item for item in result['items'] if item['effective_status'] in ('active','scheduled') and query in (item['title']+' '+item['purpose']+' '+item['applicability']).casefold()],
                'truncated': result['truncated'], 'external_execution_allowed': False}

    def invoke(self, name, args):
        return {'commerce_sop_save': self.save, 'commerce_sop_list': self.list,
                'commerce_sop_get': self.get, 'commerce_sop_publish': self.publish,
                'commerce_sop_withdraw': self.withdraw, 'commerce_sop_search': self.search}[name](**args)

    @staticmethod
    def definitions(schema, string):
        document = {'type': 'object'}
        return [
            ('commerce_sop_list', '读取本地 SOP 草稿、生效/计划/过期/失效及撤回状态；不执行 SOP', schema({'demo': {'type': 'boolean'}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200}})),
            ('commerce_sop_get', '读取一个 SOP 的已确认事实绑定、适用范围、有效期和当前状态', schema({'sop_id': string}, ['sop_id'])),
            ('commerce_sop_search', '检索当前有效或计划生效的本地 SOP；不执行', schema({'query': string, 'demo': {'type': 'boolean'}}, ['query'])),
            ('commerce_sop_save', '从同范围已确认事实保存 SOP 草稿；草稿不能冒充生效流程', schema({'document': document, 'demo': {'type': 'boolean'}, 'sop_id': string, 'expected_revision': {'type': 'integer', 'minimum': 0}, 'idempotency_key': string, 'confirmed': {'type': 'boolean'}}, ['document', 'expected_revision', 'idempotency_key'])),
            ('commerce_sop_publish', '明确审阅当前草稿后发布本地 SOP；不执行任何经营动作', schema({'sop_id': string, 'expected_revision': {'type': 'integer', 'minimum': 1}, 'expected_sha256': string, 'confirmed': {'type': 'boolean'}, 'idempotency_key': string}, ['sop_id','expected_revision','expected_sha256','confirmed','idempotency_key'])),
            ('commerce_sop_withdraw', '明确撤回当前 SOP 并保留历史版本；不删除来源事实', schema({'sop_id': string, 'expected_revision': {'type': 'integer', 'minimum': 1}, 'expected_sha256': string, 'confirmed': {'type': 'boolean'}, 'idempotency_key': string, 'reason': {'type': 'string', 'minLength': 1, 'maxLength': 1000}}, ['sop_id','expected_revision','expected_sha256','confirmed','idempotency_key','reason'])),
        ]


READ_ONLY = {'commerce_sop_list', 'commerce_sop_get', 'commerce_sop_search'}


def definitions(schema, string):
    return SOPLibrary.definitions(schema, string)
