"""Source-bound skill quality evaluations; caller review is never domain certification."""
from datetime import datetime, timezone
import hashlib
import json
import re
import time
import uuid

from agent_runtime.policy import canonical

SAMPLE_KINDS = ('synthetic', 'real')
REVIEW_FIELDS = (
    'source_refs_resolve',
    'scope_matches',
    'required_sections_complete',
    'unknowns_explicit',
    'no_external_execution',
)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def definitions(schema, string):
    case = {
        'type': 'object',
        'description': 'One bounded evaluation case with a caller-supplied input hash.',
    }
    scope = {
        'type': 'object',
        'description': 'Exact platform, market, currency, period and optional subject scope.',
    }
    review = {
        'type': 'object',
        'description': 'Explicit caller review; all five fields must be stated.',
    }
    return [
        (
            'commerce_skills_evaluation_prepare',
            '按技能来源和范围建立隔离评价；不调用模型、不发布技能',
            schema(
                {
                    'skill_id': string,
                    'mode_id': string,
                    'expected_source_sha256': string,
                    'sample_kind': {'type': 'string', 'enum': list(SAMPLE_KINDS)},
                    'scope': scope,
                    'cases': {'type': 'array', 'items': case, 'minItems': 1, 'maxItems': 10},
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                [
                    'skill_id',
                    'expected_source_sha256',
                    'sample_kind',
                    'scope',
                    'cases',
                    'confirmed',
                    'idempotency_key',
                ],
            ),
        ),
        (
            'commerce_skills_evaluation_rebind',
            '重绑评价范围并清空旧结果；不发布或调用技能',
            schema(
                {
                    'evaluation_id': string,
                    'expected_revision': {'type': 'integer', 'minimum': 0},
                    'scope': scope,
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['evaluation_id', 'expected_revision', 'scope', 'confirmed', 'idempotency_key'],
            ),
        ),
        (
            'commerce_skills_evaluation_record',
            '记录一个绑定结果哈希的调用者质量审阅；不独立核实或发布技能',
            schema(
                {
                    'evaluation_id': string,
                    'expected_revision': {'type': 'integer', 'minimum': 0},
                    'case_id': string,
                    'artifact_sha256': string,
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
                    'artifact_sha256',
                    'review',
                    'reviewer',
                    'confirmed',
                    'idempotency_key',
                ],
            ),
        ),
        (
            'commerce_skills_evaluation_get',
            '读取技能评价、当前来源匹配和调用者审阅状态；不代表领域验收',
            schema({'evaluation_id': string}, ['evaluation_id']),
        ),
        (
            'commerce_skills_evaluation_list',
            '分页读取技能评价并按合成/真实样本分开；不调用模型',
            schema(
                {
                    'skill_id': string,
                    'sample_kind': {'type': 'string', 'enum': list(SAMPLE_KINDS)},
                    'offset': {'type': 'integer', 'minimum': 0, 'maximum': 10000},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                }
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
        raise ValueError('skill_evaluation_invalid_' + name)
    return value.strip()


def _sha(value, name):
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value):
        raise ValueError('skill_evaluation_invalid_' + name)
    return value


def _scope(value):
    if type(value) is not dict or set(value) - {'platform', 'market', 'currency', 'period', 'subject_ref'}:
        raise ValueError('skill_evaluation_invalid_scope')
    if 'platform' not in value or 'market' not in value:
        raise ValueError('skill_evaluation_invalid_scope')
    return {
        'platform': _text(value['platform'], 'scope', 80),
        'market': _text(value['market'], 'scope', 80),
        'currency': _text(value.get('currency'), 'scope', 16, False),
        'period': _text(value.get('period'), 'scope', 80, False),
        'subject_ref': _text(value.get('subject_ref'), 'scope', 300, False),
    }


def _cases(value):
    if type(value) is not list or not 1 <= len(value) <= 10:
        raise ValueError('skill_evaluation_invalid_cases')
    output, seen = [], set()
    for item in value:
        if type(item) is not dict or set(item) != {'id', 'input_sha256'}:
            raise ValueError('skill_evaluation_invalid_cases')
        ident = _text(item['id'], 'case_id', 80)
        if ident in seen:
            raise ValueError('skill_evaluation_invalid_cases')
        seen.add(ident)
        output.append({'id': ident, 'input_sha256': _sha(item['input_sha256'], 'artifact_sha256')})
    return output


def _review(value):
    if type(value) is not dict or set(value) != set(REVIEW_FIELDS):
        raise ValueError('skill_evaluation_invalid_review')
    if any(type(value[name]) is not bool for name in REVIEW_FIELDS):
        raise ValueError('skill_evaluation_invalid_review')
    return {name: value[name] for name in REVIEW_FIELDS}


class SkillEvaluations:
    def __init__(self, service):
        self.service = service
        self.core = service.core
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS skill_evaluations('
                'id TEXT PRIMARY KEY,skill_id TEXT NOT NULL,source_sha256 TEXT NOT NULL,'
                'sample_kind TEXT NOT NULL,revision INTEGER NOT NULL,document TEXT NOT NULL,'
                'created REAL NOT NULL,updated REAL NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS skill_evaluation_requests('
                'key TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,evaluation_id TEXT NOT NULL)'
            )

    def _entry(self, skill_id, expected_source_sha256=None):
        entry = self.service.skills.entry(skill_id)
        if not self.service.skills.verify(entry):
            raise ValueError('skill_evaluation_source_unavailable')
        if expected_source_sha256 is not None and entry['source_sha256'] != expected_source_sha256:
            raise ValueError('skill_evaluation_source_changed')
        return entry

    def _record(self, ident):
        if not isinstance(ident, str) or not re.fullmatch('skeval_[a-f0-9]{32}', ident):
            raise ValueError('skill_evaluation_not_found')
        with self.core.db() as db:
            row = db.execute(
                'SELECT id,skill_id,source_sha256,sample_kind,revision,document,created,updated '
                'FROM skill_evaluations WHERE id=?',
                (ident,),
            ).fetchone()
        if row is None:
            raise ValueError('skill_evaluation_not_found')
        return {
            'id': row[0],
            'skill_id': row[1],
            'source_sha256': row[2],
            'sample_kind': row[3],
            'revision': row[4],
            'document': json.loads(row[5]),
            'created_at': row[6],
            'updated_at': row[7],
        }

    def _public(self, row):
        document = row['document']
        try:
            current = self.service.skills.entry(row['skill_id'])
            source_current = (
                current['source_sha256'] == row['source_sha256']
                and self.service.skills.verify(current)
            )
            mode_current = (
                not document.get('mode_id')
                or any(mode['name'] == document.get('mode_id') for mode in current.get('subcapabilities', []))
            )
        except ValueError:
            source_current = False
            mode_current = False
        results = document.get('results', [])
        passed = sum(result['decision'] == 'pass' for result in results)
        all_recorded = len(results) == len(document['cases'])
        status = (
            'source_changed'
            if not source_current or not mode_current
            else 'complete_caller_review'
            if all_recorded and passed == len(document['cases'])
            else 'caller_review_rejected'
            if all_recorded
            else 'isolated_trial_in_progress'
        )
        return {
            'schema': 'commerce-skill-evaluation-v1',
            'id': row['id'],
            'skill_id': row['skill_id'],
            'mode_id': document.get('mode_id'),
            'source_sha256': row['source_sha256'],
            'source_current': source_current,
            'mode_current': mode_current,
            'scope': document['scope'],
            'sample_kind': row['sample_kind'],
            'cases': document['cases'],
            'results': results,
            'revision': row['revision'],
            'status': status,
            'counts': {
                'cases': len(document['cases']),
                'reviewed': len(results),
                'passed': passed,
                'rejected': len(results) - passed,
            },
            'quality_scope': 'caller_review_not_independent_business_acceptance',
            'synthetic_and_real_kept_separate': True,
            'eligible_for_publication_review': status == 'complete_caller_review',
            'publication_performed': False,
            'model_called_by_evaluation_ledger': False,
            'external_execution_allowed': False,
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
        }

    def _once(self, db, key, fingerprint, make):
        previous = db.execute(
            'SELECT fingerprint,evaluation_id FROM skill_evaluation_requests WHERE key=?',
            (key,),
        ).fetchone()
        if previous:
            if previous[0] != fingerprint:
                raise ValueError('skill_evaluation_idempotency_conflict')
            return previous[1], True
        ident = make()
        db.execute(
            'INSERT INTO skill_evaluation_requests VALUES (?,?,?)',
            (key, fingerprint, ident),
        )
        return ident, False

    def prepare(
        self,
        skill_id,
        expected_source_sha256,
        sample_kind,
        scope,
        cases,
        confirmed,
        idempotency_key,
        mode_id=None,
    ):
        if confirmed is not True:
            raise ValueError('skill_evaluation_confirmation_required')
        key = _text(idempotency_key, 'idempotency_key', 160)
        source = _sha(expected_source_sha256, 'source_sha256')
        if sample_kind not in SAMPLE_KINDS:
            raise ValueError('skill_evaluation_invalid_sample_kind')
        entry = self._entry(skill_id, source)
        if mode_id is not None:
            mode_id = _text(mode_id, 'mode_id', 160)
            if not any(mode['name'] == mode_id for mode in entry.get('subcapabilities', [])):
                raise ValueError('skill_evaluation_mode_not_found')
        normalized_scope = _scope(scope)
        normalized_cases = _cases(cases)
        body = {
            'skill_id': skill_id,
            'mode_id': mode_id,
            'source_sha256': source,
            'sample_kind': sample_kind,
            'scope': normalized_scope,
            'cases': normalized_cases,
        }
        fingerprint = digest(body)
        with self.core.atomic() as db:
            def make():
                ident = 'skeval_' + uuid.uuid4().hex
                now = time.time()
                document = {
                    **body,
                    'results': [],
                    'review_dimensions': list(REVIEW_FIELDS),
                }
                db.execute(
                    'INSERT INTO skill_evaluations VALUES (?,?,?,?,?,?,?,?)',
                    (
                        ident,
                        skill_id,
                        source,
                        sample_kind,
                        1,
                        canonical(document),
                        now,
                        now,
                    ),
                )
                return ident
            ident, replayed = self._once(db, key, fingerprint, make)
        return {**self._public(self._record(ident)), 'replayed': replayed}

    def rebind(
        self,
        evaluation_id,
        expected_revision,
        scope,
        confirmed,
        idempotency_key,
    ):
        if confirmed is not True:
            raise ValueError('skill_evaluation_confirmation_required')
        key = _text(idempotency_key, 'idempotency_key', 160)
        normalized = _scope(scope)
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('skill_evaluation_revision_conflict')
        fingerprint = digest(
            {'action': 'rebind', 'expected_revision': expected_revision, 'scope': normalized}
        )
        with self.core.atomic() as db:
            def make():
                row = self._record(evaluation_id)
                if row['revision'] != expected_revision:
                    raise ValueError('skill_evaluation_revision_conflict')
                self._entry(row['skill_id'], row['source_sha256'])
                document = row['document']
                document['scope'] = normalized
                document['results'] = []
                db.execute(
                    'UPDATE skill_evaluations SET revision=revision+1,document=?,updated=? WHERE id=?',
                    (canonical(document), time.time(), evaluation_id),
                )
                return evaluation_id
            ident, replayed = self._once(db, key, fingerprint, make)
        return {**self._public(self._record(ident)), 'replayed': replayed}

    def record(
        self,
        evaluation_id,
        expected_revision,
        case_id,
        artifact_sha256,
        review,
        reviewer,
        confirmed,
        idempotency_key,
        note='',
    ):
        if confirmed is not True:
            raise ValueError('skill_evaluation_confirmation_required')
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('skill_evaluation_revision_conflict')
        checked = _review(review)
        artifact = _sha(artifact_sha256, 'artifact_sha256')
        reviewer = _text(reviewer, 'reviewer', 160)
        note = _text(note, 'note', 1000, False) or ''
        key = _text(idempotency_key, 'idempotency_key', 160)
        case_id = _text(case_id, 'case_id', 80)
        fingerprint = digest(
            {
                'action': 'record',
                'expected_revision': expected_revision,
                'case_id': case_id,
                'artifact_sha256': artifact,
                'review': checked,
                'reviewer': reviewer,
                'note': note,
            }
        )
        with self.core.atomic() as db:
            def make():
                row = self._record(evaluation_id)
                if row['revision'] != expected_revision:
                    raise ValueError('skill_evaluation_revision_conflict')
                self._entry(row['skill_id'], row['source_sha256'])
                document = row['document']
                case = next((item for item in document['cases'] if item['id'] == case_id), None)
                if case is None:
                    raise ValueError('skill_evaluation_case_not_found')
                if any(item['case_id'] == case_id for item in document['results']):
                    raise ValueError('skill_evaluation_case_already_recorded')
                decision = 'pass' if all(checked.values()) else 'reject'
                document['results'].append(
                    {
                        'case_id': case_id,
                        'artifact_sha256': artifact,
                        'review': checked,
                        'decision': decision,
                        'reviewer': reviewer,
                        'note': note,
                        'reviewed_at': datetime.now(timezone.utc).isoformat(),
                    }
                )
                db.execute(
                    'UPDATE skill_evaluations SET revision=revision+1,document=?,updated=? WHERE id=?',
                    (canonical(document), time.time(), evaluation_id),
                )
                return evaluation_id
            ident, replayed = self._once(db, key, fingerprint, make)
        return {**self._public(self._record(ident)), 'replayed': replayed}

    def get(self, evaluation_id):
        return self._public(self._record(evaluation_id))

    def list(self, skill_id=None, sample_kind=None, offset=0, limit=20):
        if skill_id is not None:
            skill_id = self.service.skills.entry(skill_id)['id']
        if sample_kind is not None and sample_kind not in SAMPLE_KINDS:
            raise ValueError('skill_evaluation_invalid_sample_kind')
        if type(offset) is not int or not 0 <= offset <= 10000 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('skill_evaluation_invalid_pagination')
        clauses, params = [], []
        if skill_id is not None:
            clauses.append('skill_id=?')
            params.append(skill_id)
        if sample_kind is not None:
            clauses.append('sample_kind=?')
            params.append(sample_kind)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        with self.core.db() as db:
            rows = db.execute(
                'SELECT id FROM skill_evaluations' + where + ' ORDER BY updated DESC,rowid DESC LIMIT ? OFFSET ?',
                (*params, limit + 1, offset),
            ).fetchall()
        items = [self.get(row[0]) for row in rows[:limit]]
        return {
            'items': items,
            'offset': offset,
            'next_offset': offset + limit if len(rows) > limit else None,
            'sample_kinds': list(SAMPLE_KINDS),
            'independent_business_acceptance': False,
        }

    def invoke(self, name, args):
        method = {
            'commerce_skills_evaluation_prepare': self.prepare,
            'commerce_skills_evaluation_rebind': self.rebind,
            'commerce_skills_evaluation_record': self.record,
            'commerce_skills_evaluation_get': self.get,
            'commerce_skills_evaluation_list': self.list,
        }.get(name)
        if method is None:
            raise ValueError('unknown_tool')
        try:
            return method(**args)
        except TypeError:
            raise ValueError('skill_evaluation_invalid_arguments') from None
