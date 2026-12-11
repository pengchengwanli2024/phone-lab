"""Durable local growth-experiment design, observations and decision memo."""
from datetime import date, datetime, timezone
import json
from decision_checks import experiment_evaluate
from product_source_scope import OZON_CATALOG_STORE
from research import canonical, digest


VERSION = 'growth-experiment-v1'
PLATFORMS = ('ozon', 'tiktok', 'amazon', 'mercado', 'temu', 'other')
DESIGN_FIELDS = {
    'subject', 'case_id', 'platform', 'market', 'store_ref', 'hypothesis',
    'primary_metric', 'changed_variable', 'higher_is_better', 'baseline_label',
    'variant_label', 'audience', 'planned_start', 'planned_end',
    'min_sample_per_arm', 'budget_cap', 'budget_currency', 'source_ref',
}


def now(): return datetime.now(timezone.utc)
def stamp(value=None): return (value or now()).astimezone(timezone.utc).isoformat()


def required_text(value, name, maximum=1000):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError('invalid_experiment_' + name)
    return value.strip()


def day(value, name):
    if not isinstance(value, str):
        raise ValueError('invalid_experiment_' + name)
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError('invalid_experiment_' + name) from None
    return parsed, value


def integer(value, name, minimum=0, maximum=10 ** 9):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError('invalid_experiment_' + name)
    return value


def amount(value, name):
    if type(value) not in (int, float) or not 0 <= value <= 10 ** 12:
        raise ValueError('invalid_experiment_' + name)
    return value


def validate_design(value):
    if not isinstance(value, dict) or set(value) != DESIGN_FIELDS:
        raise ValueError('invalid_experiment_design')
    result = {
        'subject': required_text(value['subject'], 'subject', 200),
        'case_id': None if value['case_id'] in (None, '') else required_text(value['case_id'], 'case_id', 160),
        'platform': value['platform'],
        'market': required_text(value['market'], 'market', 20).upper(),
        'store_ref': required_text(value['store_ref'], 'store_ref', 200),
        'hypothesis': required_text(value['hypothesis'], 'hypothesis', 1000),
        'primary_metric': required_text(value['primary_metric'], 'primary_metric', 64),
        'changed_variable': required_text(value['changed_variable'], 'changed_variable', 120),
        'higher_is_better': value['higher_is_better'],
        'baseline_label': required_text(value['baseline_label'], 'baseline_label', 120),
        'variant_label': required_text(value['variant_label'], 'variant_label', 120),
        'audience': required_text(value['audience'], 'audience', 500),
        'planned_start': day(value['planned_start'], 'planned_start')[1],
        'planned_end': day(value['planned_end'], 'planned_end')[1],
        'min_sample_per_arm': integer(value['min_sample_per_arm'], 'min_sample_per_arm', 30),
        'budget_cap': None,
        'budget_currency': None,
        'source_ref': required_text(value['source_ref'], 'source_ref', 2000),
    }
    if result['platform'] not in PLATFORMS or type(result['higher_is_better']) is not bool:
        raise ValueError('invalid_experiment_design')
    start, end = date.fromisoformat(result['planned_start']), date.fromisoformat(result['planned_end'])
    if end < start:
        raise ValueError('invalid_experiment_period')
    if value['budget_cap'] is not None or value['budget_currency'] not in (None, ''):
        result['budget_cap'] = amount(value['budget_cap'], 'budget_cap')
        result['budget_currency'] = required_text(value['budget_currency'], 'budget_currency', 8).upper()
    return result


def design_hash(design):
    return digest(canonical(design))


class ExperimentLedger:
    def __init__(self, service):
        self.service = service
        self.core = service.core if hasattr(service, 'core') else service
        with self.core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS growth_experiment_commands (scope TEXT,idempotency_key TEXT,request_sha256 TEXT,response TEXT,created TEXT,PRIMARY KEY(scope,idempotency_key))')
            db.execute('CREATE TABLE IF NOT EXISTS growth_experiments (id TEXT PRIMARY KEY,scope TEXT,status TEXT,revision INTEGER,design TEXT,design_sha256 TEXT,created_at TEXT,updated_at TEXT,frozen_at TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS growth_experiment_observations (id TEXT PRIMARY KEY,experiment_id TEXT,stage TEXT,trials INTEGER,successes INTEGER,period_start TEXT,period_end TEXT,source_ref TEXT,source_sha256 TEXT,external_interference TEXT,budget_spent REAL,created_at TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS growth_experiment_case_bindings (experiment_id TEXT PRIMARY KEY, binding TEXT NOT NULL)')

    @staticmethod
    def scope(demo):
        if type(demo) is not bool: raise ValueError('invalid_demo')
        return 'demo' if demo else 'local'

    @staticmethod
    def _response(body):
        return json.loads(body)

    def _row(self, db, experiment_id, scope):
        row = db.execute('SELECT id,scope,status,revision,design,design_sha256,created_at,updated_at,frozen_at FROM growth_experiments WHERE id=? AND scope=?', (experiment_id, scope)).fetchone()
        if not row: raise ValueError('experiment_not_found')
        return row

    def _observations(self, db, experiment_id):
        return [dict(id=r[0],stage=r[1],trials=r[2],successes=r[3],period_start=r[4],period_end=r[5],
                     source_ref=r[6],source_sha256=r[7],external_interference=json.loads(r[8]),
                     budget_spent=r[9],created_at=r[10])
                for r in db.execute('SELECT id,stage,trials,successes,period_start,period_end,source_ref,source_sha256,external_interference,budget_spent,created_at FROM growth_experiment_observations WHERE experiment_id=? ORDER BY period_end,created_at,id', (experiment_id,))]

    def _connection(self):
        live = getattr(self.service, 'live', None)
        try:
            return live.config().get('connection_id', '') if live is not None else ''
        except (OSError, ValueError):
            return ''

    def _resolve_case(self, db, design, demo, connection):
        case_id = design['case_id']
        if not case_id:
            return None
        if not hasattr(self.service, 'product_workspace'):
            raise ValueError('experiment_case_scope_unavailable')
        row = db.execute('SELECT connection,row_key,scope FROM org_cases WHERE id=?', (case_id,)).fetchone()
        if row is None:
            raise ValueError('experiment_case_not_found')
        anchor, row_key, raw_scope = row
        scope = json.loads(raw_scope)
        candidate = scope.get('origin') == 'research_candidate_not_inventory'
        if anchor != connection and (anchor or not (candidate and scope.get('research_task_id'))):
            raise ValueError('experiment_case_not_found')
        if ((scope.get('synthetic') is True) != demo or scope.get('platform') != design['platform']
                or scope.get('market') != design['market']):
            raise ValueError('experiment_case_scope_mismatch')

        identity = {'case_id': case_id, 'row_key': row_key, 'sku': scope.get('sku'), 'product_id': scope.get('product_id'),
                    'origin': scope.get('origin'), 'inventory_type': scope.get('inventory_type')}
        registry = getattr(self.service, 'product_identity', None)
        mapping = registry.for_case(case_id, db=db) if candidate and registry is not None else None
        if mapping is not None:
            if mapping['status'] != 'active' or mapping['target_store_ref'] != connection:
                raise ValueError('experiment_case_store_unresolved')
            anchor = mapping['target_store_ref']
            identity.update(target_case_id=mapping['target_case_id'], sku=mapping['target_sku'],
                            product_id=mapping['target_product_id'], mapping_sha256=mapping['mapping_sha256'],
                            mapping_revision=mapping['revision'])
        if not anchor:
            raise ValueError('experiment_case_store_unresolved')
        stores = {anchor}
        if anchor == connection and design['platform'] == 'ozon' and design['market'] == 'RU':
            stores.add(OZON_CATALOG_STORE)
        if design['store_ref'] not in stores:
            raise ValueError('experiment_case_store_mismatch')
        identity.update(store_ref=anchor, platform=design['platform'], market=design['market'], demo=demo)
        return {**identity, 'sha256': digest(canonical(identity))}

    def _case_status(self, db, experiment_id, design, demo, connection):
        if not design['case_id']:
            return {'status': 'manual', 'snapshot': None}
        row = db.execute('SELECT binding FROM growth_experiment_case_bindings WHERE experiment_id=?', (experiment_id,)).fetchone()
        if row is None:
            return {'status': 'missing', 'snapshot': None, 'reason': 'experiment_case_basis_missing'}
        snapshot = json.loads(row[0])
        try:
            current = self._resolve_case(db, design, demo, connection)
        except ValueError:
            current = None
        if current != snapshot:
            return {'status': 'stale', 'snapshot': snapshot, 'reason': 'experiment_case_basis_changed'}
        return {'status': 'current', 'snapshot': snapshot}

    def _evaluation(self, design, observations, status, case_binding):
        arms = {arm: [row for row in observations if row['stage'] == arm] for arm in ('baseline', 'variant')}
        missing = [arm for arm, rows in arms.items() if not rows]
        budget_missing = bool(design['budget_cap'] is not None and any(row['budget_spent'] is None for row in observations))
        if status != 'frozen':
            return {'status': 'HOLD', 'evidence_complete': False, 'blocking_reasons': ['experiment_not_frozen']}
        binding_reason = case_binding.get('reason')
        if missing:
            return {'status': 'HOLD', 'evidence_complete': False,
                    'blocking_reasons': (['missing_' + arm for arm in missing] + ([binding_reason] if binding_reason else []))}
        aggregate = {}
        for arm in ('baseline', 'variant'):
            aggregate[arm] = {'trials': sum(row['trials'] for row in arms[arm]),
                              'successes': sum(row['successes'] for row in arms[arm])}
        interference = sorted({item for row in observations for item in row['external_interference']})
        args = {
            'primary_metric': design['primary_metric'],
            'changed_variables': [design['changed_variable']],
            'higher_is_better': design['higher_is_better'],
            'baseline': aggregate['baseline'],
            'variant': aggregate['variant'],
            'min_sample_per_arm': design['min_sample_per_arm'],
            'external_interference': interference,
        }
        if design['budget_cap'] is not None and not budget_missing:
            args.update(budget_cap=design['budget_cap'], budget_spent=sum(row['budget_spent'] for row in observations))
        result = experiment_evaluate(args)
        reasons = list(result['flags']) + (['budget_spent_unknown'] if budget_missing else [])
        if binding_reason:
            reasons.append(binding_reason)
        complete = not budget_missing and not binding_reason
        inputs = {'design': design, 'observations': observations}
        if case_binding['snapshot'] is not None:
            inputs['case_binding_sha256'] = case_binding['snapshot']['sha256']
        return {'status': 'EVALUATED', 'evidence_complete': complete,
                'blocking_reasons': reasons,
                'decision_ready': bool(result['decision_ready'] and complete),
                'evaluation': result, 'aggregate': aggregate,
                'source_sha256': digest(canonical(inputs)),
                'assumptions': [
                    'Counts are caller-supplied observations over the recorded periods; they are not platform-attributed automatically.',
                    'One frozen design and fixed-horizon result are retained; repeated peeking and novelty effects are not corrected.',
                    'No listing, advertising, price or order action is executed.',
                ]}

    def get(self, experiment_id, demo=False):
        scope = self.scope(demo)
        connection = self._connection()
        with self.core.db() as db:
            if not db.in_transaction:
                db.execute('BEGIN')
            return self._get(db, experiment_id, scope, demo, connection)

    def _get(self, db, experiment_id, scope, demo, connection):
        row = self._row(db, experiment_id, scope)
        design = json.loads(row[4])
        observations = self._observations(db, experiment_id)
        binding = self._case_status(db, experiment_id, design, demo, connection)
        return {'version': VERSION, 'id': row[0], 'demo': demo, 'status': row[2], 'revision': row[3],
                'design': design, 'design_sha256': row[5], 'observations': observations,
                'case_binding': binding, 'evaluation': self._evaluation(design, observations, row[2], binding),
                'created_at': row[6], 'updated_at': row[7], 'frozen_at': row[8],
                'marketplace_writes': False, 'message_sent': False}

    def list(self, demo=False, limit=50):
        scope = self.scope(demo)
        if type(limit) is not int or not 1 <= limit <= 100: raise ValueError('invalid_experiment_limit')
        connection = self._connection()
        with self.core.db() as db:
            if not db.in_transaction:
                db.execute('BEGIN')
            rows = db.execute('SELECT id FROM growth_experiments WHERE scope=? ORDER BY updated_at DESC,id DESC LIMIT ?', (scope, limit)).fetchall()
            items = [self._get(db, row[0], scope, demo, connection) for row in rows]
        return {'items': items, 'mode': scope,
                'notice': 'Local experiment records only; observation counts are caller-supplied and unverified.'}

    def save(self, design, demo=False, experiment_id=None, expected_revision=0, idempotency_key=None, confirmed=False):
        scope = self.scope(demo)
        checked = validate_design(design)
        if type(expected_revision) is not int or expected_revision < 0: raise ValueError('invalid_experiment_revision')
        key = required_text(idempotency_key, 'idempotency_key', 160)
        if type(confirmed) is not bool: raise ValueError('invalid_experiment_confirmation')
        if experiment_id is not None: experiment_id = required_text(experiment_id, 'experiment_id', 160)
        request = {'action': 'save', 'experiment_id': experiment_id, 'expected_revision': expected_revision,
                   'design': checked, 'confirmed': confirmed}
        request_sha = digest(canonical(request))
        connection = self._connection()
        with self.core.atomic() as db:
            prior = db.execute('SELECT request_sha256,response FROM growth_experiment_commands WHERE scope=? AND idempotency_key=?', (scope, key)).fetchone()
            if prior:
                if prior[0] != request_sha: raise ValueError('experiment_idempotency_conflict')
                return self._response(prior[1])
            binding = self._resolve_case(db, checked, demo, connection)
            created = stamp()
            if experiment_id is None:
                if expected_revision != 0: raise ValueError('experiment_revision_conflict')
                experiment_id = digest(scope + 'growth-experiment' + key)[:24]
                if db.execute('SELECT 1 FROM growth_experiments WHERE id=?', (experiment_id,)).fetchone():
                    raise ValueError('experiment_idempotency_conflict')
                db.execute('INSERT INTO growth_experiments VALUES (?,?,?,?,?,?,?,?,?)',
                           (experiment_id, scope, 'draft', 1, canonical(checked), design_hash(checked), created, created, None))
            else:
                row = self._row(db, experiment_id, scope)
                if row[2] != 'draft': raise ValueError('experiment_frozen_immutable')
                if row[3] != expected_revision: raise ValueError('experiment_revision_conflict')
                revision = row[3] + 1
                db.execute("UPDATE growth_experiments SET revision=?,design=?,design_sha256=?,updated_at=? WHERE id=? AND scope=?",
                           (revision, canonical(checked), design_hash(checked), created, experiment_id, scope))
            if binding is None:
                db.execute('DELETE FROM growth_experiment_case_bindings WHERE experiment_id=?', (experiment_id,))
            else:
                db.execute('INSERT OR REPLACE INTO growth_experiment_case_bindings VALUES (?,?)', (experiment_id, canonical(binding)))
            response = self._get(db, experiment_id, scope, demo, connection)
            self._command(db, scope, key, request_sha, response, created)
            return response

    def _command(self, db, scope, key, request_sha, response, created):
        db.execute('INSERT INTO growth_experiment_commands VALUES (?,?,?,?,?)',
                   (scope, key, request_sha, canonical(response), created))

    def freeze(self, experiment_id, demo=False, expected_revision=None, idempotency_key=None, confirmed=False):
        scope = self.scope(demo)
        if confirmed is not True or type(expected_revision) is not int:
            raise ValueError('experiment_freeze_confirmation_required')
        key = required_text(idempotency_key, 'idempotency_key', 160)
        request = {'action': 'freeze', 'experiment_id': experiment_id, 'expected_revision': expected_revision, 'confirmed': True}
        request_sha = digest(canonical(request))
        connection = self._connection()
        with self.core.atomic() as db:
            prior = db.execute('SELECT request_sha256,response FROM growth_experiment_commands WHERE scope=? AND idempotency_key=?', (scope, key)).fetchone()
            if prior:
                if prior[0] != request_sha: raise ValueError('experiment_idempotency_conflict')
                return self._response(prior[1])
            row = self._row(db, experiment_id, scope)
            if row[2] != 'draft': raise ValueError('experiment_already_frozen')
            if row[3] != expected_revision: raise ValueError('experiment_revision_conflict')
            binding = self._case_status(db, experiment_id, json.loads(row[4]), demo, connection)
            if binding.get('reason'):
                raise ValueError(binding['reason'])
            at = stamp()
            db.execute("UPDATE growth_experiments SET status='frozen',revision=?,updated_at=?,frozen_at=? WHERE id=? AND scope=?",
                       (row[3] + 1, at, at, experiment_id, scope))
            response = self._get(db, experiment_id, scope, demo, connection)
            self._command(db, scope, key, request_sha, response, at)
            return response

    def observe(self, experiment_id, stage, trials, successes, period_start, period_end,
                source_ref, demo=False, external_interference=None, budget_spent=None,
                expected_revision=None, idempotency_key=None):
        scope = self.scope(demo)
        if stage not in ('baseline', 'variant'): raise ValueError('invalid_experiment_stage')
        trials = integer(trials, 'trials'); successes = integer(successes, 'successes')
        if successes > trials: raise ValueError('invalid_experiment_successes')
        start_date, start = day(period_start, 'period_start')
        end_date, end = day(period_end, 'period_end')
        if end_date < start_date: raise ValueError('invalid_experiment_period')
        source_ref = required_text(source_ref, 'source_ref', 2000)
        interference = external_interference or []
        if not isinstance(interference, list) or len(interference) > 10:
            raise ValueError('invalid_experiment_interference')
        interference = [required_text(item, 'interference', 200) for item in interference]
        if len(set(interference)) != len(interference): raise ValueError('invalid_experiment_interference')
        spent = None if budget_spent is None else amount(budget_spent, 'budget_spent')
        if type(expected_revision) is not int: raise ValueError('invalid_experiment_revision')
        key = required_text(idempotency_key, 'idempotency_key', 160)
        request = {'action': 'observe', 'experiment_id': experiment_id, 'stage': stage, 'trials': trials,
                   'successes': successes, 'period_start': start, 'period_end': end, 'source_ref': source_ref,
                   'external_interference': interference, 'budget_spent': spent,
                   'expected_revision': expected_revision}
        request_sha = digest(canonical(request))
        connection = self._connection()
        with self.core.atomic() as db:
            prior = db.execute('SELECT request_sha256,response FROM growth_experiment_commands WHERE scope=? AND idempotency_key=?', (scope, key)).fetchone()
            if prior:
                if prior[0] != request_sha: raise ValueError('experiment_idempotency_conflict')
                return self._response(prior[1])
            row = self._row(db, experiment_id, scope)
            if row[2] != 'frozen': raise ValueError('experiment_not_frozen')
            if row[3] != expected_revision: raise ValueError('experiment_revision_conflict')
            design = json.loads(row[4])
            binding = self._case_status(db, experiment_id, design, demo, connection)
            if binding.get('reason'):
                raise ValueError(binding['reason'])
            if start < design['planned_start'] or end > design['planned_end']:
                raise ValueError('experiment_period_outside_design')
            if design['budget_cap'] is not None and spent is None:
                raise ValueError('experiment_budget_spent_required')
            if design['budget_cap'] is None and spent is not None:
                raise ValueError('experiment_budget_not_planned')
            for existing in self._observations(db, experiment_id):
                if existing['stage'] != stage: continue
                if not (end < existing['period_start'] or start > existing['period_end']):
                    raise ValueError('experiment_period_overlap')
            observation_id = digest(scope + 'growth-observation' + key)[:24]
            source_sha256 = digest(canonical(request))
            created = stamp()
            db.execute('INSERT INTO growth_experiment_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                       (observation_id, experiment_id, stage, trials, successes, start, end, source_ref,
                        source_sha256, canonical(interference), spent, created))
            db.execute("UPDATE growth_experiments SET revision=?,updated_at=? WHERE id=? AND scope=?",
                       (row[3] + 1, created, experiment_id, scope))
            response = self._get(db, experiment_id, scope, demo, connection)
            self._command(db, scope, key, request_sha, response, created)
            return response

    def invoke(self, name, args):
        if name == 'commerce_experiment_list': return self.list(**args)
        if name == 'commerce_experiment_get': return self.get(**args)
        if name == 'commerce_experiment_save': return self.save(**args)
        if name == 'commerce_experiment_freeze': return self.freeze(**args)
        if name == 'commerce_experiment_observe': return self.observe(**args)
        if name == 'commerce_experiment_result':
            return self.get(args['experiment_id'], args.get('demo', False))['evaluation']
        raise ValueError('unknown_tool')

    @staticmethod
    def definitions(schema, string):
        design = {'type': 'object'}
        return [
            ('commerce_experiment_list', '读取本地增长实验设计、观察与结论摘要；不读取店铺或执行投放', schema({'demo': {'type': 'boolean'}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}})),
            ('commerce_experiment_get', '读取一个增长实验的冻结设计、期间观察和当前版本评估', schema({'experiment_id': string, 'demo': {'type': 'boolean'}}, ['experiment_id'])),
            ('commerce_experiment_save', '保存或修订单变量增长实验草稿；冻结后设计不可改写', schema({'design': design, 'demo': {'type': 'boolean'}, 'experiment_id': string, 'expected_revision': {'type': 'integer', 'minimum': 0}, 'idempotency_key': string, 'confirmed': {'type': 'boolean'}}, ['design', 'expected_revision', 'idempotency_key'])),
            ('commerce_experiment_freeze', '显式冻结当前实验设计和计划期间；冻结不执行投放', schema({'experiment_id': string, 'demo': {'type': 'boolean'}, 'expected_revision': {'type': 'integer', 'minimum': 1}, 'idempotency_key': string, 'confirmed': {'type': 'boolean'}}, ['experiment_id', 'expected_revision', 'idempotency_key', 'confirmed'])),
            ('commerce_experiment_observe', '向已冻结实验追加一个有期间和来源的观测；不读取或修改店铺', schema({'experiment_id': string, 'stage': {'type': 'string', 'enum': ['baseline', 'variant']}, 'trials': {'type': 'integer', 'minimum': 0}, 'successes': {'type': 'integer', 'minimum': 0}, 'period_start': {'type': 'string', 'format': 'date'}, 'period_end': {'type': 'string', 'format': 'date'}, 'source_ref': string, 'demo': {'type': 'boolean'}, 'external_interference': {'type': 'array', 'items': string, 'maxItems': 10}, 'budget_spent': {'type': 'number', 'minimum': 0}, 'expected_revision': {'type': 'integer', 'minimum': 1}, 'idempotency_key': string}, ['experiment_id', 'stage', 'trials', 'successes', 'period_start', 'period_end', 'source_ref', 'expected_revision', 'idempotency_key'])),
            ('commerce_experiment_result', '按冻结设计重算当前实验结论；缺臂、预算未知、外部干扰或样本不足时不可直接决策', schema({'experiment_id': string, 'demo': {'type': 'boolean'}}, ['experiment_id'])),
        ]


READ_ONLY = {'commerce_experiment_list', 'commerce_experiment_get', 'commerce_experiment_result'}


def definitions(schema, string):
    return ExperimentLedger.definitions(schema, string)
