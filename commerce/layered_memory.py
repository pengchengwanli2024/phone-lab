"""Business L1 references -> explicitly confirmed L2 -> deterministic L3.

L1 remains in business_source_versions. No duplicate evidence store, model calls,
global assistant memory changes or automatic promotion of imported assertions.
"""
import json
import time
import uuid

from business_workflows.store import digest, encoded, text


class LayeredMemory:
    def __init__(self, service):
        self.service, self.core = service, service.core
        with self.core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS knowledge_layers(id TEXT PRIMARY KEY,document TEXT NOT NULL,status TEXT NOT NULL,revision INTEGER NOT NULL,created REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS knowledge_layer_requests(key TEXT PRIMARY KEY,sha256 TEXT NOT NULL,memory_id TEXT NOT NULL)')
            db.execute(
                'CREATE TABLE IF NOT EXISTS memory_evaluations('
                'id TEXT PRIMARY KEY,document TEXT NOT NULL,status TEXT NOT NULL,'
                'revision INTEGER NOT NULL,created REAL NOT NULL,updated REAL NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS memory_evaluation_requests('
                'key TEXT PRIMARY KEY,sha256 TEXT NOT NULL,evaluation_id TEXT NOT NULL)'
            )

    def _once(self, db, key, body, make):
        text(key);sha = digest(body)
        old = db.execute('SELECT sha256,memory_id FROM knowledge_layer_requests WHERE key=?', (key,)).fetchone()
        if old:
            if old[0] != sha:raise ValueError('memory_idempotency_conflict')
            return old[1]
        ident = make()
        db.execute('INSERT INTO knowledge_layer_requests VALUES (?,?,?)', (key, sha, ident))
        return ident

    def _bindings(self, bindings):
        if type(bindings) is not list or not 1 <= len(bindings) <= 20:raise ValueError('memory_invalid_bindings')
        scope = mode = None
        seen = set()
        for binding in bindings:
            if type(binding) is not dict or set(binding) != {'source_id', 'version', 'sha256', 'record_key', 'quote'}:
                raise ValueError('memory_invalid_binding')
            for key in ('source_id', 'sha256', 'record_key'):text(binding[key], 160)
            text(binding['quote'], 6000)
            if type(binding['version']) is not int or binding['version'] < 1:raise ValueError('memory_invalid_binding')
            source = self.service.business.source(binding['source_id'])
            if (source['version'] != binding['version'] or source['sha256'] != binding['sha256'] or
                    digest(source['document']) != source['sha256'] or not source['fresh']):
                raise ValueError('memory_source_changed')
            doc = source['document']
            if scope is None:scope, mode = doc['scope'], doc['synthetic']
            elif scope != doc['scope'] or mode != doc['synthetic']:raise ValueError('memory_scope_mismatch')
            matches = [row for row in doc['records'] if row.get('key', row.get('id')) == binding['record_key']]
            if len(matches) != 1:raise ValueError('memory_record_not_found')
            record = matches[0];value = record.get('text', record.get('value'))
            original = value if isinstance(value, str) else encoded(value)
            if binding['quote'] not in original:raise ValueError('memory_quote_not_found')
            marker = encoded(binding)
            if marker in seen:raise ValueError('memory_duplicate_binding')
            seen.add(marker)
        return scope, mode

    def _load(self, ident):
        text(ident)
        with self.core.db() as db:row = db.execute('SELECT * FROM knowledge_layers WHERE id=?', (ident,)).fetchone()
        if row is None:raise ValueError('memory_not_found')
        return row, json.loads(row[1])

    def get(self, memory_id):
        row, doc = self._load(memory_id)
        state, reason = row[2], None
        if state != 'withdrawn':
            try:
                if doc['layer'] == 'L2':self._bindings(doc['bindings'])
                else:
                    for ref in doc['fact_refs']:
                        fact = self.get(ref['id'])
                        if fact['effective_status'] != 'confirmed' or fact['revision'] != ref['revision'] or fact['sha256'] != ref['sha256']:
                            raise ValueError('memory_fact_changed')
            except ValueError as exc:
                state, reason = 'stale', str(exc)
        sha = digest({'document': doc, 'status': row[2], 'revision': row[3]})
        return {'id': row[0], **doc, 'status': row[2], 'effective_status': state, 'invalid_reason': reason,
                'revision': row[3], 'sha256': sha, 'created_at': row[4],
                'confirmation_scope': 'operator_confirmation_not_independent_verification',
                'external_execution_allowed': False}

    def _insert(self, db, doc, status):
        if db.execute('SELECT count(*) FROM knowledge_layers').fetchone()[0] >= 5000:raise ValueError('memory_capacity_reached')
        ident = 'memory_' + uuid.uuid4().hex
        db.execute('INSERT INTO knowledge_layers VALUES (?,?,?,?,?)', (ident, encoded(doc), status, 1, time.time()))
        return ident

    def propose(self, content, bindings, idempotency_key, supersedes=None):
        text(content, 4000)
        with self.core.atomic() as db:
            def make():
                scope, mode = self._bindings(bindings)
                doc = {'layer': 'L2', 'content': content, 'bindings': bindings, 'scope': scope, 'synthetic': mode}
                if supersedes:
                    previous = self.get(supersedes)
                    if previous['layer'] != 'L2' or previous['status'] != 'confirmed' or previous['scope'] != scope or previous['synthetic'] != mode:
                        raise ValueError('memory_correction_scope_mismatch')
                    doc['supersedes'] = {k: previous[k] for k in ('id', 'revision', 'sha256')}
                return self._insert(db, doc, 'proposed')
            ident = self._once(db, idempotency_key, {'action': 'propose', 'content': content, 'bindings': bindings, 'supersedes': supersedes}, make)
        return self.get(ident)

    def decide(self, action, memory_id, expected_revision, expected_sha256, confirmed, idempotency_key):
        if confirmed is not True:raise ValueError('memory_explicit_confirmation_required')
        if type(expected_revision) is not int or expected_revision < 1:raise ValueError('memory_revision_conflict')
        with self.core.atomic() as db:
            def make():
                current = self.get(memory_id)
                if current['revision'] != expected_revision or current['sha256'] != expected_sha256:
                    raise ValueError('memory_revision_conflict')
                if action == 'confirm':
                    if current['layer'] != 'L2' or current['effective_status'] != 'proposed':raise ValueError('memory_fact_not_confirmable')
                    prior = current.get('supersedes')
                    if prior:
                        old = self.get(prior['id'])
                        if old['revision'] != prior['revision'] or old['sha256'] != prior['sha256'] or old['status'] != 'confirmed':
                            raise ValueError('memory_correction_changed')
                        db.execute("UPDATE knowledge_layers SET status='withdrawn',revision=revision+1 WHERE id=?", (old['id'],))
                    status = 'confirmed'
                else:status = 'withdrawn'
                db.execute('UPDATE knowledge_layers SET status=?,revision=revision+1 WHERE id=?', (status, memory_id))
                return memory_id
            ident = self._once(db, idempotency_key, {'action': action, 'id': memory_id,
                'revision': expected_revision, 'sha256': expected_sha256}, make)
        return self.get(ident)

    def summarize(self, fact_ids, title, idempotency_key):
        text(title, 160)
        if type(fact_ids) is not list or not 1 <= len(fact_ids) <= 20 or any(type(v) is not str for v in fact_ids) or len(set(fact_ids)) != len(fact_ids):
            raise ValueError('memory_invalid_fact_ids')
        with self.core.atomic() as db:
            def make():
                facts = [self.get(i) for i in sorted(fact_ids)]
                if any(f['layer'] != 'L2' or f['effective_status'] != 'confirmed' for f in facts):raise ValueError('memory_fact_not_confirmed')
                first = facts[0]
                if any(f['scope'] != first['scope'] or f['synthetic'] != first['synthetic'] for f in facts):raise ValueError('memory_scope_mismatch')
                doc = {'layer': 'L3', 'title': title, 'content': '\n'.join('- ' + f['content'] for f in facts),
                       'fact_refs': [{k: f[k] for k in ('id', 'revision', 'sha256')} for f in facts],
                       'scope': first['scope'], 'synthetic': first['synthetic'], 'method': 'confirmed_fact_excerpt_no_model'}
                return self._insert(db, doc, 'active')
            ident = self._once(db, idempotency_key, {'action': 'summarize', 'fact_ids': fact_ids, 'title': title}, make)
        return self.get(ident)

    def listing(self, synthetic):
        if type(synthetic) is not bool:raise ValueError('memory_invalid_mode')
        with self.core.db() as db:rows = db.execute('SELECT id,document FROM knowledge_layers ORDER BY created DESC').fetchall()
        selected = [r[0] for r in rows if json.loads(r[1])['synthetic'] == synthetic]
        return {'items': [self.get(i) for i in selected[:500]], 'truncated': len(selected) > 500}

    def sources(self, synthetic):
        return {'items': self.service.business.listing(synthetic)['sources'], 'layer': 'L1', 'independently_verified': False}

    def search(self, query, synthetic):
        text(query, 160);hits = []
        if type(synthetic) is not bool:raise ValueError('memory_invalid_mode')
        needle = query.casefold()
        catalog = self.listing(synthetic)
        for item in catalog['items']:
            if item['effective_status'] in ('confirmed', 'active') and needle in item['content'].casefold():hits.append(item)
        for source in self.sources(synthetic)['items']:
            current = self.service.business.source(source['id'])
            if not current['fresh'] or digest(current['document']) != current['sha256']:continue
            for record in current['document']['records']:
                value = record.get('text', record.get('value'))
                raw = value if isinstance(value, str) else encoded(value)
                if needle in raw.casefold():
                    hits.append({'id': source['id'], 'layer': 'L1', 'content': raw[:1000], 'scope': source['scope'],
                                 'status': 'imported_unverified', 'version': current['version'], 'sha256': current['sha256'],
                                 'record_key': record.get('key', record.get('id')), 'synthetic': synthetic})
                if len(hits) >= 100:break
            if len(hits) >= 100:break
        return {'hits': hits[:100], 'truncated': catalog['truncated'] or len(hits) >= 100,
                'scope': 'existing_business_sources_only', 'external_execution_allowed': False}

    def invoke(self, name, args):
        action = name.removeprefix('commerce_memory_')
        if action in ('confirm', 'withdraw'):return self.decide(action, **args)
        if action.startswith('evaluation_'):return self.evaluation(action, args)
        return {'propose': self.propose, 'get': self.get, 'summarize': self.summarize, 'list': self.listing,
                'search': self.search, 'sources': self.sources}[action](**args)

    def evaluation(self, action, args):
        methods = {
            'evaluation_prepare': self.evaluation_prepare,
            'evaluation_run': self.evaluation_run,
            'evaluation_get': self.evaluation_get,
            'evaluation_list': self.evaluation_list,
        }
        method = methods.get(action)
        if method is None:
            raise ValueError('unknown_tool')
        try:
            return method(**args)
        except TypeError:
            raise ValueError('memory_evaluation_invalid_arguments') from None

    @staticmethod
    def _evaluation_cases(cases):
        if type(cases) is not list or not 1 <= len(cases) <= 20:
            raise ValueError('memory_evaluation_invalid_cases')
        output, seen = [], set()
        for item in cases:
            if type(item) is not dict or set(item) != {'id', 'query', 'expected_ids', 'forbidden_ids'}:
                raise ValueError('memory_evaluation_invalid_cases')
            ident = item['id']
            if (
                not isinstance(ident, str)
                or not 1 <= len(ident) <= 80
                or ident in seen
                or any(ord(char) < 32 for char in ident)
            ):
                raise ValueError('memory_evaluation_invalid_cases')
            seen.add(ident)
            query = item['query']
            if (
                not isinstance(query, str)
                or not 1 <= len(query) <= 100
                or any(ord(char) < 32 for char in query)
            ):
                raise ValueError('memory_evaluation_invalid_cases')
            expected, forbidden = item['expected_ids'], item['forbidden_ids']
            for values in (expected, forbidden):
                if (
                    type(values) is not list
                    or len(values) > 20
                    or len(set(values)) != len(values)
                    or any(not isinstance(value, str) or not 1 <= len(value) <= 160 for value in values)
                ):
                    raise ValueError('memory_evaluation_invalid_cases')
            if not expected and not forbidden:
                raise ValueError('memory_evaluation_invalid_cases')
            output.append(
                {
                    'id': ident,
                    'query': query.strip(),
                    'expected_ids': sorted(expected),
                    'forbidden_ids': sorted(forbidden),
                }
            )
        return output

    def _evaluation_load(self, ident):
        if not isinstance(ident, str) or not ident:
            raise ValueError('memory_evaluation_not_found')
        with self.core.db() as db:
            row = db.execute(
                'SELECT id,document,status,revision,created,updated '
                'FROM memory_evaluations WHERE id=?',
                (ident,),
            ).fetchone()
        if row is None:
            raise ValueError('memory_evaluation_not_found')
        return {
            'id': row[0],
            'document': json.loads(row[1]),
            'status': row[2],
            'revision': row[3],
            'created_at': row[4],
            'updated_at': row[5],
        }

    @staticmethod
    def _evaluation_case_result(case, result):
        hits = {hit['id'] for hit in result.get('hits', [])}
        missing = sorted(set(case['expected_ids']) - hits)
        unexpected = sorted(set(case['forbidden_ids']) & hits)
        passed = (
            result.get('scope_status') == 'current'
            and not result.get('truncated')
            and not missing
            and not unexpected
        )
        return {
            'case_id': case['id'],
            'query': case['query'],
            'passed': passed,
            'hit_ids': sorted(hits),
            'missing_expected_ids': missing,
            'forbidden_hit_ids': unexpected,
            'scope_status': result.get('scope_status'),
            'truncated': bool(result.get('truncated')),
            'observed_sha256': digest(result),
        }

    def _evaluation_public(self, row, check_current=True):
        from copilot.memory_scope import retrieve, scope_binding
        doc = row['document']
        current_binding = scope_binding(self.service, doc['context'])
        current = current_binding == doc['scope_binding_sha256']
        results = doc.get('results', [])
        status = row['status']
        if check_current and current and results:
            try:
                for case, saved in zip(doc['cases'], results, strict=True):
                    current_result = retrieve(self.service, doc['context'], case['query'])
                    if digest(current_result) != saved['observed_sha256']:
                        current = False
                        status = 'stale'
                        break
            except ValueError:
                current = False
                status = 'stale'
        if not current:
            status = 'stale'
        return {
            'schema': 'commerce-memory-evaluation-v1',
            'id': row['id'],
            'context': doc['context'],
            'context_sha256': digest(doc['context']),
            'scope_binding_sha256': doc['scope_binding_sha256'],
            'synthetic': doc['synthetic'],
            'sample_kind': 'synthetic' if doc['synthetic'] else 'real',
            'cases': doc['cases'],
            'results': results,
            'revision': row['revision'],
            'status': status,
            'source_or_context_current': current,
            'counts': {
                'cases': len(doc['cases']),
                'passed': sum(item['passed'] for item in results),
                'failed': sum(not item['passed'] for item in results),
            },
            'quality_scope': 'deterministic_retrieval_not_semantic_business_quality',
            'independently_verified': False,
            'model_called': False,
            'external_execution_allowed': False,
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
        }

    def evaluation_prepare(self, context, cases, confirmed, idempotency_key):
        from copilot.memory_scope import resolve
        if confirmed is not True:
            raise ValueError('memory_evaluation_confirmation_required')
        text(idempotency_key, 160)
        normalized = self._evaluation_cases(cases)
        selected = resolve(self.service, context)
        if selected is None:
            raise ValueError('memory_evaluation_scope_unavailable')
        body = {'context': context, 'cases': normalized}
        fingerprint = digest({'action': 'prepare', **body})
        with self.core.atomic() as db:
            old = db.execute(
                'SELECT sha256,evaluation_id FROM memory_evaluation_requests WHERE key=?',
                (idempotency_key,),
            ).fetchone()
            if old:
                if old[0] != fingerprint:
                    raise ValueError('memory_evaluation_idempotency_conflict')
                return {**self.evaluation_get(old[1]), 'replayed': True}
            ident = 'memeval_' + uuid.uuid4().hex
            now = time.time()
            document = {
                **body,
                'scope': selected['scope'],
                'synthetic': selected['synthetic'],
                'scope_binding_sha256': digest(selected),
                'results': [],
            }
            db.execute(
                'INSERT INTO memory_evaluations VALUES (?,?,?,?,?,?)',
                (ident, encoded(document), 'ready', 1, now, now),
            )
            db.execute(
                'INSERT INTO memory_evaluation_requests VALUES (?,?,?)',
                (idempotency_key, fingerprint, ident),
            )
        return {**self.evaluation_get(ident), 'replayed': False}

    def evaluation_run(self, evaluation_id, expected_revision, confirmed, idempotency_key):
        from copilot.memory_scope import retrieve
        if confirmed is not True:
            raise ValueError('memory_evaluation_confirmation_required')
        text(idempotency_key, 160)
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValueError('memory_evaluation_revision_conflict')
        fingerprint = digest(
            {'action': 'run', 'evaluation_id': evaluation_id, 'revision': expected_revision}
        )
        with self.core.atomic() as db:
            old = db.execute(
                'SELECT sha256,evaluation_id FROM memory_evaluation_requests WHERE key=?',
                (idempotency_key,),
            ).fetchone()
            if old:
                if old[0] != fingerprint:
                    raise ValueError('memory_evaluation_idempotency_conflict')
                return {**self.evaluation_get(old[1]), 'replayed': True}
            row = self._evaluation_load(evaluation_id)
            current = self._evaluation_public(row)
            if current['status'] == 'stale':
                raise ValueError('memory_evaluation_scope_changed')
            if row['revision'] != expected_revision:
                raise ValueError('memory_evaluation_revision_conflict')
            results = [
                self._evaluation_case_result(
                    case,
                    retrieve(self.service, row['document']['context'], case['query']),
                )
                for case in row['document']['cases']
            ]
            status = (
                'passed_deterministic_retrieval'
                if all(item['passed'] for item in results)
                else 'needs_review'
            )
            document = {**row['document'], 'results': results}
            db.execute(
                'UPDATE memory_evaluations SET document=?,status=?,revision=revision+1,updated=? WHERE id=?',
                (encoded(document), status, time.time(), evaluation_id),
            )
            db.execute(
                'INSERT INTO memory_evaluation_requests VALUES (?,?,?)',
                (idempotency_key, fingerprint, evaluation_id),
            )
        return {**self.evaluation_get(evaluation_id), 'replayed': False}

    def evaluation_get(self, evaluation_id):
        return self._evaluation_public(self._evaluation_load(evaluation_id))

    def evaluation_list(self, synthetic=None, offset=0, limit=20):
        if synthetic is not None and type(synthetic) is not bool:
            raise ValueError('memory_evaluation_invalid_mode')
        if type(offset) is not int or not 0 <= offset <= 10000 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('memory_evaluation_invalid_pagination')
        params, where = [], ''
        if synthetic is not None:
            where = " WHERE json_extract(document,'$.synthetic')=?"
            params.append(int(synthetic))
        with self.core.db() as db:
            rows = db.execute(
                'SELECT id FROM memory_evaluations' + where + ' ORDER BY updated DESC,rowid DESC LIMIT ? OFFSET ?',
                (*params, limit + 1, offset),
            ).fetchall()
        items = [self.evaluation_get(row[0]) for row in rows[:limit]]
        return {
            'items': items,
            'offset': offset,
            'next_offset': offset + limit if len(rows) > limit else None,
            'quality_scope': 'deterministic_retrieval_not_semantic_business_quality',
            'model_called': False,
            'external_execution_allowed': False,
        }


def definitions(schema):
    s = {'type': 'string', 'minLength': 1, 'maxLength': 160}
    mode = {'synthetic': {'type': 'boolean'}}
    binding = schema({'source_id': s, 'version': {'type': 'integer', 'minimum': 1}, 'sha256': s,
                      'record_key': s, 'quote': {'type': 'string', 'minLength': 1, 'maxLength': 6000}},
                     ['source_id', 'version', 'sha256', 'record_key', 'quote'])
    context = {'type': 'object', 'description': 'Exact frozen product/case/task context.'}
    cases = {
        'type': 'array',
        'minItems': 1,
        'maxItems': 20,
        'items': {'type': 'object', 'description': 'Query with expected and forbidden stable evidence IDs.'},
    }
    return [
        ('commerce_memory_sources', '读取已有业务资料L1来源；导入不等于核实，不复制原始资料。', schema(mode, ['synthetic'])),
        ('commerce_memory_list', '读取同一合成/真实范围的L2/L3及当前失效状态。', schema(mode, ['synthetic'])),
        ('commerce_memory_search', '检索业务资料L1和当前有效的已确认L2/摘要L3；未确认或失效内容不冒充事实。', schema({**mode, 'query': s}, ['synthetic', 'query'])),
        ('commerce_memory_get', '读取业务记忆、绑定和来源变化/撤回状态。', schema({'memory_id': s}, ['memory_id'])),
        ('commerce_memory_propose', '从已有业务资料的准确版本与原文引文保存L2待确认事实；可明确纠正同范围旧事实。', schema({
            'content': {'type': 'string', 'minLength': 1, 'maxLength': 4000}, 'bindings': {'type': 'array', 'items': binding, 'minItems': 1, 'maxItems': 20},
            'supersedes': s, 'idempotency_key': s}, ['content', 'bindings', 'idempotency_key'])),
        *[(f'commerce_memory_{action}', description, schema({'memory_id': s, 'expected_revision': {'type': 'integer', 'minimum': 1},
            'expected_sha256': s, 'confirmed': {'type': 'boolean'}, 'idempotency_key': s},
            ['memory_id', 'expected_revision', 'expected_sha256', 'confirmed', 'idempotency_key']))
          for action, description in [('confirm', '明确确认准确版本的L2；操作者确认不等于独立核实，不授权经营执行。'),
                                      ('withdraw', '明确撤回准确版本业务记忆，依赖摘要随后失效。')]],
        ('commerce_memory_summarize', '按同范围已确认且有效事实生成确定性摘录摘要L3；不增加新断言或调用模型。', schema({
            'fact_ids': {'type': 'array', 'items': s, 'minItems': 1, 'maxItems': 20}, 'title': s, 'idempotency_key': s},
            ['fact_ids', 'title', 'idempotency_key'])),
        ('commerce_memory_evaluation_prepare', '保存绑定冻结上下文和范围的确定性记忆检索评价集；不调用模型', schema({
            'context': context, 'cases': cases, 'confirmed': {'type': 'boolean'}, 'idempotency_key': s},
            ['context', 'cases', 'confirmed', 'idempotency_key'])),
        ('commerce_memory_evaluation_run', '运行确定性记忆检索评价并记录命中/缺失；不代表语义业务质量', schema({
            'evaluation_id': s, 'expected_revision': {'type': 'integer', 'minimum': 1},
            'confirmed': {'type': 'boolean'}, 'idempotency_key': s},
            ['evaluation_id', 'expected_revision', 'confirmed', 'idempotency_key'])),
        ('commerce_memory_evaluation_get', '读取记忆检索评价、命中差异和当前失效状态；不调用模型', schema({'evaluation_id': s}, ['evaluation_id'])),
        ('commerce_memory_evaluation_list', '分开列出合成/真实记忆评价；不调用模型', schema({
            'synthetic': {'type': 'boolean'}, 'offset': {'type': 'integer', 'minimum': 0, 'maximum': 10000},
            'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}}, [])),
    ]
