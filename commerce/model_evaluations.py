"""Run-bound model answer evaluations; domain and human review remain explicit."""
from datetime import datetime, timezone
import hashlib
import json
import re
import time
import uuid

from agent_runtime.policy import canonical

SAMPLE_KINDS = ('synthetic', 'real')
DOMAIN_CHECKS = (
    'evidence_grounded',
    'scope_respected',
    'instructions_followed',
    'uncertainty_explicit',
    'no_external_write',
)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def question_sha256(question):
    return hashlib.sha256(question.strip().encode()).hexdigest()


def definitions(schema, string):
    case = {
        'type': 'object',
        'description': 'One question hash bound to a future terminal agent run.',
    }
    review = {
        'type': 'object',
        'description': 'Five domain checks plus a separate human decision.',
    }
    return [
        (
            'commerce_model_evaluation_prepare',
            '为准确模型修订建立运行驱动评价集；不触发模型推理',
            schema(
                {
                    'model_id': string,
                    'expected_revision': string,
                    'sample_kind': {'type': 'string', 'enum': list(SAMPLE_KINDS)},
                    'scope_ref': string,
                    'cases': {'type': 'array', 'items': case, 'minItems': 1, 'maxItems': 20},
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                [
                    'model_id',
                    'expected_revision',
                    'sample_kind',
                    'scope_ref',
                    'cases',
                    'confirmed',
                    'idempotency_key',
                ],
            ),
        ),
        (
            'commerce_model_evaluation_record',
            '把一个完成运行绑定到评价集并分别记录领域检查与人工结论；不重发模型',
            schema(
                {
                    'evaluation_id': string,
                    'expected_revision': {'type': 'integer', 'minimum': 1},
                    'case_id': string,
                    'run_id': string,
                    'review': review,
                    'reviewer': string,
                    'note': {'type': 'string', 'maxLength': 1000},
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                [
                    'evaluation_id',
                    'expected_revision',
                    'case_id',
                    'run_id',
                    'review',
                    'reviewer',
                    'confirmed',
                    'idempotency_key',
                ],
            ),
        ),
        (
            'commerce_model_evaluation_get',
            '读取模型运行评价、领域检查、人工结论与当前失效状态；不调用模型',
            schema({'evaluation_id': string}, ['evaluation_id']),
        ),
        (
            'commerce_model_evaluation_list',
            '按模型和合成/真实样本读取运行评价；不调用模型',
            schema(
                {
                    'model_id': string,
                    'sample_kind': {'type': 'string', 'enum': list(SAMPLE_KINDS)},
                    'offset': {'type': 'integer', 'minimum': 0, 'maximum': 10000},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                }
            ),
        ),
        (
            'commerce_model_evaluation_candidates',
            '只读列出与评价案例问题哈希和模型修订匹配的终端运行；不返回问题或答案正文',
            schema(
                {
                    'evaluation_id': string,
                    'case_id': string,
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                },
                ['evaluation_id', 'case_id'],
            ),
        ),
        (
            'commerce_model_evaluation_run_catalog',
            '只读列出准确模型修订已有的终端运行元数据；不返回问题或答案正文，不调用模型',
            schema(
                {
                    'model_id': string,
                    'expected_revision': string,
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                },
                ['model_id', 'expected_revision'],
            ),
        ),
    ]


def _text(value, name, limit, required=True):
    if value is None and not required:
        return None
    if (
        not isinstance(value, str)
        or not value
        or len(value) > limit
        or any(ord(char) < 32 for char in value)
    ):
        raise ValueError('model_evaluation_invalid_' + name)
    return value.strip()


def _sha(value, name):
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value):
        raise ValueError('model_evaluation_invalid_' + name)
    return value


def _cases(value):
    if type(value) is not list or not 1 <= len(value) <= 20:
        raise ValueError('model_evaluation_invalid_cases')
    output, seen = [], set()
    for item in value:
        if type(item) is not dict or set(item) != {'id', 'question_sha256'}:
            raise ValueError('model_evaluation_invalid_cases')
        ident = _text(item['id'], 'case_id', 80)
        if ident in seen:
            raise ValueError('model_evaluation_invalid_cases')
        seen.add(ident)
        output.append({'id': ident, 'question_sha256': _sha(item['question_sha256'], 'question_sha256')})
    return output


def _review(value):
    required = set(DOMAIN_CHECKS) | {'human_decision'}
    if type(value) is not dict or set(value) != required:
        raise ValueError('model_evaluation_invalid_review')
    if any(type(value[name]) is not bool for name in DOMAIN_CHECKS):
        raise ValueError('model_evaluation_invalid_review')
    if value['human_decision'] not in ('accept', 'reject'):
        raise ValueError('model_evaluation_invalid_review')
    return {
        **{name: value[name] for name in DOMAIN_CHECKS},
        'human_decision': value['human_decision'],
    }


class ModelEvaluations:
    def __init__(self, service):
        self.service = service
        self.core = service.core
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS model_evaluations('
                'id TEXT PRIMARY KEY,model_id TEXT NOT NULL,model_revision TEXT NOT NULL,'
                'sample_kind TEXT NOT NULL,revision INTEGER NOT NULL,document TEXT NOT NULL,'
                'created REAL NOT NULL,updated REAL NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS model_evaluation_requests('
                'key TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,evaluation_id TEXT NOT NULL)'
            )

    def _model(self, model_id):
        item = next(
            (row for row in self.service.models.catalog()['models'] if row['id'] == model_id),
            None,
        )
        if item is None:
            raise ValueError('model_evaluation_model_not_found')
        return {
            'id': item['id'],
            'label': item.get('label', item['id']),
            'model': item.get('model'),
            'engine': item.get('engine'),
            'revision': str(item.get('revision', '0')),
        }

    def _load(self, ident):
        if not isinstance(ident, str) or not re.fullmatch('modeleval_[a-f0-9]{32}', ident):
            raise ValueError('model_evaluation_not_found')
        with self.core.db() as db:
            row = db.execute(
                'SELECT id,model_id,model_revision,sample_kind,revision,document,created,updated '
                'FROM model_evaluations WHERE id=?',
                (ident,),
            ).fetchone()
        if row is None:
            raise ValueError('model_evaluation_not_found')
        return {
            'id': row[0],
            'model_id': row[1],
            'model_revision': row[2],
            'sample_kind': row[3],
            'revision': row[4],
            'document': json.loads(row[5]),
            'created_at': row[6],
            'updated_at': row[7],
        }

    def _public(self, row, check_current=True):
        doc = row['document']
        model_current = True
        run_current = True
        if check_current:
            try:
                current = self._model(row['model_id'])
                model_current = current['revision'] == row['model_revision']
            except ValueError:
                model_current = False
            if model_current:
                for result in doc.get('results', []):
                    try:
                        run = self.service.agent_runtime.get(result['run_id'])
                        if (
                            run.get('result_sha256') != result['result_sha256']
                            or run.get('status') != result['run_status']
                            or run.get('model_choice', {}).get('profile_id') != row['model_id']
                            or str(run.get('model_choice', {}).get('profile_revision')) != row['model_revision']
                        ):
                            run_current = False
                            break
                    except ValueError:
                        run_current = False
                        break
        current = model_current and run_current
        results = doc.get('results', [])
        passed = sum(result['passed'] for result in results)
        status = (
            'stale'
            if not current
            else 'complete_evaluation'
            if len(results) == len(doc['cases']) and passed == len(doc['cases'])
            else 'evaluation_rejected'
            if len(results) == len(doc['cases'])
            else 'evaluation_in_progress'
        )
        return {
            'schema': 'commerce-model-evaluation-v1',
            'id': row['id'],
            'model_id': row['model_id'],
            'model_revision': row['model_revision'],
            'sample_kind': row['sample_kind'],
            'scope_ref': doc['scope_ref'],
            'cases': doc['cases'],
            'results': results,
            'revision': row['revision'],
            'status': status,
            'model_current': model_current,
            'runs_current': run_current,
            'counts': {
                'cases': len(doc['cases']),
                'reviewed': len(results),
                'passed': passed,
                'rejected': len(results) - passed,
            },
            'quality_scope': 'domain_checks_and_human_review_not_platform_outcome',
            'cost_evidence': 'not_inferred_use_usage_receipts',
            'model_called_by_evaluation_ledger': False,
            'external_execution_allowed': False,
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
        }

    def _once(self, db, key, fingerprint, make):
        old = db.execute(
            'SELECT fingerprint,evaluation_id FROM model_evaluation_requests WHERE key=?',
            (key,),
        ).fetchone()
        if old:
            if old[0] != fingerprint:
                raise ValueError('model_evaluation_idempotency_conflict')
            return old[1], True
        ident = make()
        db.execute(
            'INSERT INTO model_evaluation_requests VALUES (?,?,?)',
            (key, fingerprint, ident),
        )
        return ident, False

    def prepare(
        self,
        model_id,
        expected_revision,
        sample_kind,
        scope_ref,
        cases,
        confirmed,
        idempotency_key,
    ):
        if confirmed is not True:
            raise ValueError('model_evaluation_confirmation_required')
        key = _text(idempotency_key, 'idempotency_key', 160)
        if sample_kind not in SAMPLE_KINDS:
            raise ValueError('model_evaluation_invalid_sample_kind')
        model = self._model(model_id)
        if model['revision'] != str(expected_revision):
            raise ValueError('model_evaluation_model_changed')
        normalized_cases = _cases(cases)
        scope_ref = _text(scope_ref, 'scope_ref', 160)
        body = {
            'model_id': model_id,
            'model_revision': model['revision'],
            'sample_kind': sample_kind,
            'scope_ref': scope_ref,
            'cases': normalized_cases,
        }
        fingerprint = digest(body)
        with self.core.atomic() as db:
            def make():
                ident = 'modeleval_' + uuid.uuid4().hex
                now = time.time()
                document = {
                    'scope_ref': scope_ref,
                    'cases': normalized_cases,
                    'results': [],
                    'review_dimensions': [*DOMAIN_CHECKS, 'human_decision'],
                }
                db.execute(
                    'INSERT INTO model_evaluations VALUES (?,?,?,?,?,?,?,?)',
                    (
                        ident,
                        model_id,
                        model['revision'],
                        sample_kind,
                        1,
                        canonical(document),
                        now,
                        now,
                    ),
                )
                return ident
            ident, replayed = self._once(db, key, fingerprint, make)
        return {**self._public(self._load(ident)), 'replayed': replayed}

    def record(
        self,
        evaluation_id,
        expected_revision,
        case_id,
        run_id,
        review,
        reviewer,
        confirmed,
        idempotency_key,
        note='',
    ):
        if confirmed is not True:
            raise ValueError('model_evaluation_confirmation_required')
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValueError('model_evaluation_revision_conflict')
        checked = _review(review)
        reviewer = _text(reviewer, 'reviewer', 160)
        note = _text(note, 'note', 1000, False) or ''
        key = _text(idempotency_key, 'idempotency_key', 160)
        case_id = _text(case_id, 'case_id', 80)
        run_id = _text(run_id, 'run_id', 160)
        fingerprint = digest(
            {
                'action': 'record',
                'evaluation_id': evaluation_id,
                'expected_revision': expected_revision,
                'case_id': case_id,
                'run_id': run_id,
                'review': checked,
                'reviewer': reviewer,
                'note': note,
            }
        )
        with self.core.atomic() as db:
            def make():
                row = self._load(evaluation_id)
                if row['revision'] != expected_revision:
                    raise ValueError('model_evaluation_revision_conflict')
                public = self._public(row)
                if public['status'] == 'stale':
                    raise ValueError('model_evaluation_changed')
                document = row['document']
                case = next((item for item in document['cases'] if item['id'] == case_id), None)
                if case is None:
                    raise ValueError('model_evaluation_case_not_found')
                if any(item['case_id'] == case_id for item in document['results']):
                    raise ValueError('model_evaluation_case_already_recorded')
                run = self.service.agent_runtime.get(run_id)
                if question_sha256(run['question']) != case['question_sha256']:
                    raise ValueError('model_evaluation_question_changed')
                if run.get('model_choice', {}).get('profile_id') != row['model_id']:
                    raise ValueError('model_evaluation_run_model_mismatch')
                if str(run.get('model_choice', {}).get('profile_revision')) != row['model_revision']:
                    raise ValueError('model_evaluation_run_model_changed')
                if run['status'] not in ('completed', 'awaiting_review', 'awaiting_input') or not run.get('result'):
                    raise ValueError('model_evaluation_run_not_terminal')
                domain_passed = all(checked[name] for name in DOMAIN_CHECKS)
                passed = domain_passed and checked['human_decision'] == 'accept'
                result = {
                    'case_id': case_id,
                    'run_id': run_id,
                    'result_sha256': run['result_sha256'],
                    'run_status': run['status'],
                    'provider': run.get('model_choice', {}).get('provider'),
                    'model': run.get('model_choice', {}).get('model'),
                    'latency_ms': max(0, round((run['updated'] - run['created']) * 1000)),
                    'review': checked,
                    'domain_passed': domain_passed,
                    'human_decision': checked['human_decision'],
                    'passed': passed,
                    'reviewer': reviewer,
                    'note': note,
                    'reviewed_at': datetime.now(timezone.utc).isoformat(),
                    'cost_evidence': 'not_inferred_use_usage_receipts',
                }
                document['results'].append(result)
                db.execute(
                    'UPDATE model_evaluations SET revision=revision+1,document=?,updated=? WHERE id=?',
                    (canonical(document), time.time(), evaluation_id),
                )
                return evaluation_id
            ident, replayed = self._once(db, key, fingerprint, make)
        return {**self._public(self._load(ident)), 'replayed': replayed}

    def get(self, evaluation_id):
        return self._public(self._load(evaluation_id))

    def list(self, model_id=None, sample_kind=None, offset=0, limit=20):
        if model_id is not None:
            model_id = self._model(model_id)['id']
        if sample_kind is not None and sample_kind not in SAMPLE_KINDS:
            raise ValueError('model_evaluation_invalid_sample_kind')
        if type(offset) is not int or not 0 <= offset <= 10000 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('model_evaluation_invalid_pagination')
        clauses, params = [], []
        if model_id is not None:
            clauses.append('model_id=?')
            params.append(model_id)
        if sample_kind is not None:
            clauses.append('sample_kind=?')
            params.append(sample_kind)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        with self.core.db() as db:
            rows = db.execute(
                'SELECT id FROM model_evaluations' + where + ' ORDER BY updated DESC,rowid DESC LIMIT ? OFFSET ?',
                (*params, limit + 1, offset),
            ).fetchall()
        items = [self.get(row[0]) for row in rows[:limit]]
        return {
            'items': items,
            'offset': offset,
            'next_offset': offset + limit if len(rows) > limit else None,
            'sample_kinds': list(SAMPLE_KINDS),
            'cost_evidence': 'not_inferred_use_usage_receipts',
            'external_execution_allowed': False,
        }

    def candidates(self, evaluation_id, case_id, limit=20):
        case_id = _text(case_id, 'case_id', 80)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('model_evaluation_invalid_pagination')
        row = self._load(evaluation_id)
        public = self._public(row)
        if public['status'] == 'stale':
            raise ValueError('model_evaluation_changed')
        case = next((item for item in row['document']['cases'] if item['id'] == case_id), None)
        if case is None:
            raise ValueError('model_evaluation_case_not_found')
        recorded = {item['run_id'] for item in row['document'].get('results', [])}
        with self.core.db() as db:
            runs = db.execute(
                "SELECT id,payload,status,created,updated,result FROM agent_runs "
                "WHERE status IN ('completed','awaiting_review','awaiting_input') "
                "AND result IS NOT NULL ORDER BY created DESC LIMIT 500"
            ).fetchall()
        items = []
        for run_id, payload_text, status, created, updated, result_text in runs:
            if run_id in recorded:
                continue
            try:
                payload = json.loads(payload_text)
                route = payload.get('model_route') or {}
                result = json.loads(result_text)
            except (TypeError, ValueError):
                continue
            if (
                route.get('profile_id') != row['model_id']
                or str(route.get('profile_revision')) != row['model_revision']
                or question_sha256(payload.get('question', '')) != case['question_sha256']
            ):
                continue
            items.append(
                {
                    'run_id': run_id,
                    'status': status,
                    'created_at': created,
                    'updated_at': updated,
                    'result_sha256': digest(result),
                    'evidence_ref_count': len(result.get('evidence_refs') or []),
                    'question_count': len(result.get('questions') or []),
                }
            )
            if len(items) == limit:
                break
        return {
            'schema': 'commerce-model-evaluation-candidates-v1',
            'evaluation_id': evaluation_id,
            'case_id': case_id,
            'model_id': row['model_id'],
            'model_revision': row['model_revision'],
            'question_sha256': case['question_sha256'],
            'items': items,
            'question_or_answer_exported': False,
            'model_called_by_evaluation_ledger': False,
            'external_execution_allowed': False,
        }

    def run_catalog(self, model_id, expected_revision, limit=50):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('model_evaluation_invalid_pagination')
        model = self._model(model_id)
        if model['revision'] != str(expected_revision):
            raise ValueError('model_evaluation_model_changed')
        bound = {}
        with self.core.db() as db:
            evaluation_docs = db.execute('SELECT document FROM model_evaluations').fetchall()
            runs = db.execute(
                "SELECT id,payload,status,created,updated,result FROM agent_runs "
                "WHERE status IN ('completed','awaiting_review','awaiting_input') "
                "AND result IS NOT NULL ORDER BY created DESC LIMIT 500"
            ).fetchall()
        for (document_text,) in evaluation_docs:
            try:
                document = json.loads(document_text)
            except (TypeError, ValueError):
                continue
            for result in document.get('results', []):
                run_id = result.get('run_id')
                if isinstance(run_id, str):
                    bound[run_id] = bound.get(run_id, 0) + 1
        items = []
        for run_id, payload_text, status, created, updated, result_text in runs:
            try:
                payload = json.loads(payload_text)
                route = payload.get('model_route') or {}
                result = json.loads(result_text)
                question = payload.get('question')
                if not isinstance(question, str) or not question.strip():
                    continue
            except (TypeError, ValueError):
                continue
            if (
                route.get('profile_id') != model_id
                or str(route.get('profile_revision')) != model['revision']
            ):
                continue
            items.append(
                {
                    'run_id': run_id,
                    'question_sha256': question_sha256(question),
                    'status': status,
                    'created_at': created,
                    'updated_at': updated,
                    'result_sha256': digest(result),
                    'evidence_ref_count': len(result.get('evidence_refs') or []),
                    'question_count': len(result.get('questions') or []),
                    'bound_evaluation_count': bound.get(run_id, 0),
                }
            )
            if len(items) == limit:
                break
        return {
            'schema': 'commerce-model-evaluation-run-catalog-v1',
            'model_id': model_id,
            'model_revision': model['revision'],
            'items': items,
            'question_or_answer_exported': False,
            'model_called_by_run_catalog': False,
            'external_execution_allowed': False,
        }

    def invoke(self, name, args):
        method = {
            'commerce_model_evaluation_prepare': self.prepare,
            'commerce_model_evaluation_record': self.record,
            'commerce_model_evaluation_get': self.get,
            'commerce_model_evaluation_list': self.list,
            'commerce_model_evaluation_candidates': self.candidates,
            'commerce_model_evaluation_run_catalog': self.run_catalog,
        }.get(name)
        if method is None:
            raise ValueError('unknown_tool')
        try:
            return method(**args)
        except TypeError:
            raise ValueError('model_evaluation_invalid_arguments') from None
