"""Durable local alerts from explicit, evidenced observations. No shop writes or messaging."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_CEILING
import json
import re
import threading
from operations_analysis import number, restock_plan, STOCK_FIELDS
from research import canonical, digest

VERSION = 'ops-alerts-v2'
DEFAULT_RULES = {'max_age_minutes': 60, 'dispatch_warning_hours': 24, 'overstock_days': 90}
PENDING = ('paid', 'awaiting_packaging', 'awaiting_dispatch')
HANDLING_ACTIONS = ('assign', 'takeover', 'defer', 'resolve')


def utc(): return datetime.now(timezone.utc)
def iso(value): return value.astimezone(timezone.utc).isoformat()


def date(value):
    if not isinstance(value, str): raise ValueError('invalid_observation_time')
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None: raise ValueError()
        return result.astimezone(timezone.utc)
    except ValueError: raise ValueError('invalid_observation_time') from None


def text(value, name, maximum=160):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum: raise ValueError('invalid_' + name)
    return value.strip()


def future(value, name, current):
    parsed = date(value)
    if parsed <= current + timedelta(minutes=1) or parsed > current + timedelta(days=366):
        raise ValueError('invalid_' + name)
    return parsed


def alert_version(payload):
    return digest(canonical([payload['kind'], payload['severity'], payload['detail']]))


def validate(record, current=None):
    current = current or utc()
    common = {'event_id', 'platform', 'store_id', 'market', 'fulfillment', 'warehouse', 'observed_at', 'source_ref', 'kind', 'data'}
    if not isinstance(record, dict) or set(record) != common or len(canonical(record).encode()) > 20000: raise ValueError('invalid_observation')
    for key in ('event_id', 'store_id', 'market', 'warehouse', 'source_ref'): text(record[key], key, 2000 if key == 'source_ref' else 160)
    if record['platform'] not in ('ozon', 'tiktok', 'amazon', 'mercado', 'temu'): raise ValueError('invalid_platform')
    if record['fulfillment'] not in ('unknown', 'FBO', 'FBS', 'realFBS', 'other'): raise ValueError('invalid_fulfillment')
    if date(record['observed_at']) > current + timedelta(minutes=2): raise ValueError('observation_in_future')
    data = record['data']
    if not isinstance(data, dict): raise ValueError('invalid_observation_data')
    text(data.get('sku'), 'sku')
    if record['kind'] == 'order':
        if set(data) != {'order_id', 'sku', 'quantity', 'status', 'ship_by'}: raise ValueError('invalid_order_fields')
        text(data['order_id'], 'order_id'); number(data['quantity'], 'quantity', minimum=1, integer=True)
        if data['status'] not in (*PENDING, 'shipped', 'cancelled', 'completed'): raise ValueError('invalid_order_status')
        if data['ship_by'] is not None: date(data['ship_by'])
    elif record['kind'] == 'stock':
        if set(data) != {'sku', *STOCK_FIELDS, 'inbound_units', 'inbound_due_at'}: raise ValueError('invalid_stock_fields')
        for key in STOCK_FIELDS:
            value = data[key]
            if value is not None:
                low = 1 if key in ('window_days', 'pack_size') else 0
                high = 365 if key.endswith('_days') else 10**9 if key == 'pack_size' else 10**12
                number(value, key, minimum=low, maximum=high, integer=True)
        if data['inbound_units'] is not None: number(data['inbound_units'], 'inbound_units', integer=True)
        if data['inbound_due_at'] is not None: date(data['inbound_due_at'])
    else: raise ValueError('invalid_observation_kind')
    return record


def stock_plan(data, observed, current=None):
    current = current or observed
    base = restock_plan({key: data[key] for key in STOCK_FIELDS})
    result = {**base, 'current_cover': base['days_of_cover'], 'eligible_inbound': 0, 'inbound_note': ''}
    if data['inbound_units'] is None or data['inbound_units'] > 0 and data['inbound_due_at'] is None:
        result.update(status='HOLD', suggested_qty=None, reason='inbound_unknown'); return result
    if base['status'] != 'CALCULATED': return result
    velocity = Decimal(str(data['sold_units'])) / Decimal(str(data['window_days']))
    cover = Decimal(str(data['available'])) / velocity
    lead = Decimal(str(data['lead_time_days'])); safety = Decimal(str(data['safety_days']))
    inbound = data['inbound_units']
    if inbound:
        due = date(data['inbound_due_at'])
        cutoff = observed + timedelta(days=float(min(cover, lead + safety)))
        if current < due <= cutoff:
            result['eligible_inbound'] = inbound
            result['inbound_note'] = '仅按预计在断货前且规划期内到达的在途扣减，需核对实际到货'
        else:
            result['inbound_note'] = '在途逾期、晚于预计断货或超出规划期，本次未扣减，请复核'
    effective = (Decimal(str(data['available'])) + result['eligible_inbound']) / velocity
    target = velocity * (lead + safety)
    quantity = max(Decimal(0), target - Decimal(str(data['available'])) - result['eligible_inbound'])
    pack = Decimal(str(data['pack_size']))
    result.update(days_of_cover=float(effective.quantize(Decimal('.01'))),
                  suggested_qty=int((quantity / pack).to_integral_value(rounding=ROUND_CEILING) * pack),
                  urgency='P0' if effective <= lead else 'P1' if effective <= lead + safety else 'P2')
    return result


def derive(record, rules, current):
    observed = date(record['observed_at']); data = record['data']; alerts = []
    def add(kind, title, severity, detail): alerts.append(dict(kind=kind, title=title, severity=severity, detail=detail))
    if record['kind'] == 'order' and data['status'] not in PENDING: return alerts, None
    if current - observed > timedelta(minutes=rules['max_age_minutes']):
        add('data_stale', '数据已陈旧，需重新同步或导入', 'P1', '暂停依据该记录判断当前库存和履约状态；原提醒保留为挂起。')
        return alerts, None
    if record['kind'] == 'order':
        if data['status'] in PENDING:
            add('order_observed', '新增待处理订单记录', 'P2', '本地首次观察到的待处理订单，不代表刚刚成交；以来源订单时间和状态为准。')
            if record['fulfillment'] == 'unknown':
                add('fulfillment_unknown', '履约方式待确认', 'P1', '暂不判断由商家还是平台负责备货发货。')
            elif record['fulfillment'] == 'FBO' and record['platform'] == 'ozon':
                pass  # Do not tell a seller to pack an Ozon-fulfilled order.
            else:
                add('prepare' if data['status'] != 'awaiting_dispatch' else 'dispatch', '待备货' if data['status'] != 'awaiting_dispatch' else '待发货', 'P1', '根据导入的订单状态生成，请核对平台当前记录。')
                if data['ship_by'] is None: add('deadline_unknown', '发货截止时间缺失', 'P1', '不推断平台的履约时限，请从订单原文补充带时区的截止时间。')
                elif date(data['ship_by']) <= current + timedelta(hours=rules['dispatch_warning_hours']):
                    overdue = date(data['ship_by']) <= current
                    add('dispatch_deadline', '已超过记录的发货截止时间' if overdue else '临近发货截止时间', 'P0' if overdue else 'P1', '截止时间：' + data['ship_by'])
        return alerts, None
    plan = stock_plan(data, observed, current)
    if data['available'] == 0: add('out_of_stock', '可售库存为零', 'P0', '仅代表该店铺、仓库、SKU 的本次记录；建议核对可售状态及推广。')
    if plan['status'] != 'CALCULATED':
        add('stock_input_missing', '补货测算待补数据', 'P1', '缺销量窗口、交期、在途信息或没有观测到需求，补货量保持未知。')
    elif plan['urgency'] in ('P0', 'P1'):
        add('restock', '库存覆盖不足，建议核对补货', plan['urgency'], f"记录时库存覆盖 {plan['current_cover']} 天；计入符合时间条件的在途后 {plan['days_of_cover']} 天；整箱测算 {plan['suggested_qty']} 件。")
    elif plan['days_of_cover'] >= rules['overstock_days']:
        add('overstock', '库存覆盖较长，建议复核积压', 'P2', '可比较定向推广、组合销售和优惠方案；先确认季节性与未来需求。')
    if plan['inbound_note'] and not plan['eligible_inbound']: add('inbound_review', '在途到货时间需要复核', 'P1', plan['inbound_note'])
    return alerts, plan


class OperationsAlerts:
    def __init__(self, core):
        self.core = core
        self._timer = None; self._stop = threading.Event(); self.last_tick = None; self.timer_error = None
        with core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS ops_events (scope TEXT,event_id TEXT,payload TEXT,hash TEXT,entity TEXT,observed TEXT,created TEXT,PRIMARY KEY(scope,event_id))')
            db.execute('CREATE TABLE IF NOT EXISTS ops_latest (scope TEXT,entity TEXT,event_id TEXT,observed TEXT,PRIMARY KEY(scope,entity))')
            db.execute('CREATE TABLE IF NOT EXISTS ops_alerts (id TEXT PRIMARY KEY,scope TEXT,entity TEXT,kind TEXT,status TEXT,payload TEXT,created TEXT,updated TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS ops_audit (id INTEGER PRIMARY KEY AUTOINCREMENT,scope TEXT,alert_id TEXT,action TEXT,at TEXT,evidence_hash TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS ops_rules (scope TEXT PRIMARY KEY,payload TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS ops_alert_handling (alert_id TEXT PRIMARY KEY,scope TEXT,status TEXT,assignee TEXT,due_at TEXT,deferred_until TEXT,defer_reason TEXT,resolution_note TEXT,resolved_event_id TEXT,resolved_source_sha256 TEXT,source_event_id TEXT,source_sha256 TEXT,alert_sha256 TEXT,revision INTEGER,updated_at TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS ops_alert_commands (scope TEXT,idempotency_key TEXT,alert_id TEXT,request_sha256 TEXT,response TEXT,created TEXT,PRIMARY KEY(scope,idempotency_key))')
            db.execute('CREATE TABLE IF NOT EXISTS ops_handling_audit (id INTEGER PRIMARY KEY AUTOINCREMENT,scope TEXT,alert_id TEXT,action TEXT,at TEXT,evidence_hash TEXT,detail TEXT)')

    def start_timer(self):
        if self._timer and self._timer.is_alive(): return
        self._stop.clear()
        def run():
            while not self._stop.wait(60):
                try:
                    self.list(False); self.list(True); self.last_tick = iso(utc()); self.timer_error = None
                except Exception: self.timer_error = 'local_alert_evaluation_failed'
        self._timer = threading.Thread(target=run, name='commerce-local-alert-clock', daemon=True); self._timer.start()

    def stop(self):
        self._stop.set()
        if self._timer and self._timer.is_alive(): self._timer.join(2)

    @staticmethod
    def scope(demo):
        if type(demo) is not bool: raise ValueError('invalid_demo')
        return 'demo' if demo else 'manual_import'

    def rules(self, demo=False, rules=None):
        scope = self.scope(demo)
        if rules is not None:
            if not isinstance(rules, dict) or set(rules) != set(DEFAULT_RULES): raise ValueError('invalid_alert_rules')
            for key, value in rules.items(): number(value, key, minimum=1, maximum=10080 if key == 'max_age_minutes' else 365, integer=True)
            with self.core.db() as db: db.execute('INSERT OR REPLACE INTO ops_rules VALUES (?,?)', (scope, canonical(rules)))
        with self.core.db() as db: row = db.execute('SELECT payload FROM ops_rules WHERE scope=?', (scope,)).fetchone()
        return json.loads(row[0]) if row else dict(DEFAULT_RULES)

    def record(self, record, demo=False, current=None):
        current = current or utc(); validate(record, current); scope = self.scope(demo)
        data = record['data']; entity = digest(canonical([record[k] for k in ('platform', 'store_id', 'market', 'warehouse', 'kind')] + [data.get('order_id'), data['sku']]))
        payload = canonical(record); sha = digest(payload); observed = iso(date(record['observed_at']))
        with self.core.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT hash FROM ops_events WHERE scope=? AND event_id=?', (scope, record['event_id'])).fetchone()
            if old:
                if old[0] != sha: raise ValueError('observation_id_conflict')
                return dict(status='duplicate', event_id=record['event_id'], sha256=sha)
            latest = db.execute('SELECT observed FROM ops_latest WHERE scope=? AND entity=?', (scope, entity)).fetchone()
            if latest and latest[0] == observed: raise ValueError('observation_time_conflict_use_new_timestamp')
            db.execute('INSERT INTO ops_events VALUES (?,?,?,?,?,?,?)', (scope, record['event_id'], payload, sha, entity, observed, iso(current)))
            ignored = bool(latest and latest[0] > observed)
            if not ignored: db.execute('INSERT OR REPLACE INTO ops_latest VALUES (?,?,?,?)', (scope, entity, record['event_id'], observed))
        self.list(demo, current)
        return dict(status='stored_history_only' if ignored else 'recorded', event_id=record['event_id'], sha256=sha, source='synthetic' if demo else 'manual_import_unverified')

    def list(self, demo=False, current=None):
        current = current or utc(); scope = self.scope(demo); rules = self.rules(demo); plans = []
        with self.core.db() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute('SELECT e.payload,e.hash,e.entity FROM ops_latest l JOIN ops_events e ON e.scope=l.scope AND e.event_id=l.event_id WHERE l.scope=?', (scope,)).fetchall()
            for payload, sha, entity in rows:
                record = json.loads(payload); expected, plan = derive(record, rules, current)
                if plan is not None: plans.append(dict(platform=record['platform'], store_id=record['store_id'], warehouse=record['warehouse'], sku=record['data']['sku'], plan=plan, source_sha256=sha, observed_at=record['observed_at']))
                kinds = set()
                for item in expected:
                    ident = digest(scope + entity + item['kind'])[:24]; kinds.add(item['kind'])
                    body = dict(**item, platform=record['platform'], store_id=record['store_id'], market=record['market'], warehouse=record['warehouse'], sku=record['data']['sku'], order_id=record['data'].get('order_id'), observed_at=record['observed_at'], source_ref=record['source_ref'], source_event_id=record['event_id'], source_sha256=sha, source='synthetic' if demo else 'manual_import_unverified', rules=rules, delivery='workbench_only')
                    frozen = canonical(body)
                    version = alert_version(body)
                    old = db.execute('SELECT status,payload FROM ops_alerts WHERE id=?', (ident,)).fetchone()
                    handling = db.execute('SELECT status,deferred_until,source_event_id,source_sha256,alert_sha256,revision FROM ops_alert_handling WHERE alert_id=? AND scope=?', (ident, scope)).fetchone()
                    handling_status = handling[0] if handling else None
                    source_changed = bool(handling and (handling[2] != record['event_id'] or handling[3] != sha or handling[4] != version))
                    if source_changed and handling_status in ('assigned', 'deferred', 'resolved', 'reopened'):
                        revision = handling[5] + 1
                        db.execute("UPDATE ops_alert_handling SET status='reopened',deferred_until=NULL,defer_reason=NULL,source_event_id=?,source_sha256=?,alert_sha256=?,revision=?,updated_at=? WHERE alert_id=? AND scope=?", (record['event_id'], sha, version, revision, iso(current), ident, scope))
                        db.execute('INSERT INTO ops_handling_audit(scope,alert_id,action,at,evidence_hash,detail) VALUES (?,?,?,?,?,?)', (scope, ident, 'source_changed_reopened', iso(current), sha, canonical(dict(previous_status=handling_status, source_event_id=record['event_id']))))
                        handling_status = 'reopened'
                    elif handling_status == 'deferred' and date(handling[1]) <= current:
                        revision = handling[5] + 1
                        db.execute("UPDATE ops_alert_handling SET status='assigned',deferred_until=NULL,defer_reason=NULL,revision=?,updated_at=? WHERE alert_id=? AND scope=?", (revision, iso(current), ident, scope))
                        db.execute('INSERT INTO ops_handling_audit(scope,alert_id,action,at,evidence_hash,detail) VALUES (?,?,?,?,?,?)', (scope, ident, 'defer_elapsed', iso(current), sha, canonical(dict(previous_deferred_until=handling[1]))))
                        handling_status = 'assigned'
                    unchanged = bool(old and json.loads(old[1]).get('source_sha256') == sha and alert_version(json.loads(old[1])) == version)
                    if handling_status == 'resolved' and not source_changed: status = 'resolved'
                    elif handling_status == 'reopened' or not unchanged: status = 'active'
                    elif old and old[0] in ('active', 'acknowledged'): status = old[0]
                    else: status = 'active'
                    if not old:
                        db.execute('INSERT INTO ops_alerts VALUES (?,?,?,?,?,?,?,?)', (ident, scope, entity, item['kind'], status, frozen, iso(current), iso(current)))
                        db.execute('INSERT INTO ops_audit(scope,alert_id,action,at,evidence_hash) VALUES (?,?,?,?,?)', (scope, ident, 'created', iso(current), sha))
                    elif old != (status, frozen):
                        db.execute('UPDATE ops_alerts SET status=?,payload=?,updated=? WHERE id=?', (status, frozen, iso(current), ident))
                        db.execute('INSERT INTO ops_audit(scope,alert_id,action,at,evidence_hash) VALUES (?,?,?,?,?)', (scope, ident, 'updated', iso(current), sha))
                stale = any(x['kind'] == 'data_stale' for x in expected)
                for ident, kind, status in db.execute('SELECT id,kind,status FROM ops_alerts WHERE scope=? AND entity=?', (scope, entity)).fetchall():
                    if kind in kinds: continue
                    next_status = 'suspended' if stale else 'resolved'
                    if status != next_status:
                        db.execute('UPDATE ops_alerts SET status=?,updated=? WHERE id=?', (next_status, iso(current), ident))
                        db.execute('INSERT INTO ops_audit(scope,alert_id,action,at,evidence_hash) VALUES (?,?,?,?,?)', (scope, ident, next_status, iso(current), sha))
            handling_rows = db.execute('SELECT alert_id,status,assignee,due_at,deferred_until,defer_reason,resolution_note,resolved_event_id,resolved_source_sha256,source_event_id,source_sha256,alert_sha256,revision,updated_at FROM ops_alert_handling WHERE scope=?', (scope,)).fetchall()
            handling_map = {row[0]: row for row in handling_rows}
            alerts = []
            for row in db.execute('SELECT id,status,payload,updated FROM ops_alerts WHERE scope=? ORDER BY updated DESC LIMIT 200', (scope,)):
                payload = json.loads(row[2]); handling = handling_map.get(row[0])
                due_at = handling[3] if handling else None
                deferred_until = handling[4] if handling else None
                due = date(due_at) if due_at else None
                deferred = date(deferred_until) if deferred_until else None
                handling_value = dict(
                    status=handling[1] if handling else 'unassigned',
                    assignee=handling[2] if handling else None,
                    due_at=due_at,
                    due_state='overdue' if due and due <= current else 'due_soon' if due and due <= current + timedelta(hours=24) else 'scheduled' if due else 'none',
                    deferred_until=deferred_until,
                    defer_reason=handling[5] if handling else None,
                    defer_state='active' if deferred and deferred > current else 'elapsed' if deferred else 'none',
                    resolution_note=handling[6] if handling else None,
                    resolved_event_id=handling[7] if handling else None,
                    resolved_source_sha256=handling[8] if handling else None,
                    revision=handling[12] if handling else 0,
                    updated_at=handling[13] if handling else None,
                    source_current=bool(handling and handling[9] == payload.get('source_event_id') and handling[10] == payload.get('source_sha256') and handling[11] == alert_version(payload)),
                )
                alerts.append(dict(payload, id=row[0], status=row[1], updated_at=row[3], alert_sha256=alert_version(payload), handling=handling_value))
        alerts.sort(key=lambda x: (x['status'] != 'active', x['severity'], x['store_id']))
        return dict(alerts=alerts, stock_plans=plans, rules=rules, mode=scope, observation_count=len(rows), generated_at=iso(current),
                    connection=dict(platform='ozon', market='RU', fulfillment='not_selected', live_sync='not_connected', notification='not_configured', server_timer='running' if self._timer and self._timer.is_alive() else 'not_started', last_tick=self.last_tick, timer_error=self.timer_error),
                    notice='导入记录生成的本地提醒；已阅不等于已处理；没有向手机或店铺发送操作。')

    def acknowledge(self, ident, demo=False):
        scope = self.scope(demo)
        with self.core.db() as db:
            db.execute('BEGIN IMMEDIATE'); row = db.execute('SELECT status,payload FROM ops_alerts WHERE id=? AND scope=?', (ident, scope)).fetchone()
            if not row: raise ValueError('alert_not_found')
            if row[0] == 'active':
                db.execute("UPDATE ops_alerts SET status='acknowledged',updated=? WHERE id=?", (iso(utc()), ident))
                db.execute('INSERT INTO ops_audit(scope,alert_id,action,at,evidence_hash) VALUES (?,?,?,?,?)', (scope, ident, 'acknowledged', iso(utc()), json.loads(row[1])['source_sha256']))
        return {'id': ident, 'status': 'acknowledged' if row[0] == 'active' else row[0]}

    def handle(self, alert_id, action, demo=False, expected_revision=None, idempotency_key=None,
               assignee=None, due_at=None, deferred_until=None, reason=None,
               resolution_note=None, confirmed=False, source_event_id=None,
               source_sha256=None, current=None):
        """Record a local handling decision; never writes a shop or sends a message."""
        current = current or utc(); scope = self.scope(demo); ident = alert_id
        if action not in HANDLING_ACTIONS: raise ValueError('invalid_alert_action')
        if type(expected_revision) is not int or expected_revision < 0: raise ValueError('invalid_alert_revision')
        idempotency_key = text(idempotency_key, 'idempotency_key', 160)
        assignee = text(assignee, 'assignee', 80) if assignee is not None else None
        reason = text(reason, 'reason', 1000) if reason is not None else None
        resolution_note = text(resolution_note, 'resolution_note', 1000) if resolution_note is not None else None
        source_event_id = text(source_event_id, 'source_event_id', 160)
        source_sha256 = text(source_sha256, 'source_sha256', 64)
        if not re.fullmatch(r'[0-9a-f]{64}', source_sha256): raise ValueError('invalid_source_sha256')
        due = future(due_at, 'due_at', current) if due_at is not None else None
        deferred = future(deferred_until, 'deferred_until', current) if deferred_until is not None else None
        if confirmed not in (True, False): raise ValueError('invalid_confirmation')
        if action in ('assign', 'takeover') and assignee is None: raise ValueError('alert_assignee_required')
        if action == 'assign' and due is None: raise ValueError('alert_due_at_required')
        if action == 'takeover' and reason is None: raise ValueError('alert_takeover_reason_required')
        if action == 'defer' and (deferred is None or reason is None): raise ValueError('alert_defer_details_required')
        if action == 'resolve' and (resolution_note is None or confirmed is not True or due is not None or deferred is not None):
            raise ValueError('alert_resolution_confirmation_required')
        request = dict(action=action, expected_revision=expected_revision, assignee=assignee,
                       due_at=iso(due) if due else None, deferred_until=iso(deferred) if deferred else None,
                       reason=reason, resolution_note=resolution_note, confirmed=confirmed,
                       source_event_id=source_event_id, source_sha256=source_sha256)
        request_sha = digest(canonical(request))
        with self.core.db() as db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT alert_id,request_sha256,response FROM ops_alert_commands WHERE scope=? AND idempotency_key=?', (scope, idempotency_key)).fetchone()
            if prior:
                if prior[0] != ident or prior[1] != request_sha: raise ValueError('idempotency_key_conflict')
                return {**json.loads(prior[2]), 'idempotent': True}
            row = db.execute('SELECT status,payload,entity FROM ops_alerts WHERE id=? AND scope=?', (ident, scope)).fetchone()
            if not row: raise ValueError('alert_not_found')
            payload = json.loads(row[1])
            if row[0] not in ('active', 'acknowledged'): raise ValueError('alert_not_actionable')
            latest = db.execute('SELECT l.event_id,e.hash FROM ops_latest l JOIN ops_events e ON e.scope=l.scope AND e.event_id=l.event_id WHERE l.scope=? AND l.entity=?', (scope, row[2])).fetchone()
            if not latest: raise ValueError('alert_source_unavailable')
            if latest[0] != source_event_id or latest[1] != source_sha256 or payload.get('source_event_id') != source_event_id or payload.get('source_sha256') != source_sha256:
                raise ValueError('alert_source_changed')
            existing = db.execute('SELECT status,assignee,due_at,deferred_until,defer_reason,resolution_note,revision FROM ops_alert_handling WHERE alert_id=? AND scope=?', (ident, scope)).fetchone()
            revision = existing[6] if existing else 0
            if expected_revision != revision: raise ValueError('alert_revision_conflict')
            current_assignee = existing[1] if existing else None
            current_due = existing[2] if existing else None
            if action in ('takeover', 'defer', 'resolve') and not current_assignee:
                raise ValueError('alert_assignee_required')
            next_assignee = assignee if assignee is not None else current_assignee
            next_due = iso(due) if due is not None else current_due
            next_deferred = iso(deferred) if action == 'defer' else None
            next_reason = reason if action in ('takeover', 'defer') else None
            next_note = resolution_note if action == 'resolve' else (existing[5] if existing and existing[0] == 'reopened' else None)
            resolved_event = source_event_id if action == 'resolve' else None
            resolved_source = source_sha256 if action == 'resolve' else None
            next_status = {'assign': 'assigned', 'takeover': 'assigned', 'defer': 'deferred', 'resolve': 'resolved'}[action]
            next_revision = revision + 1
            if existing:
                db.execute('UPDATE ops_alert_handling SET status=?,assignee=?,due_at=?,deferred_until=?,defer_reason=?,resolution_note=?,resolved_event_id=?,resolved_source_sha256=?,source_event_id=?,source_sha256=?,alert_sha256=?,revision=?,updated_at=? WHERE alert_id=? AND scope=?', (next_status, next_assignee, next_due, next_deferred, next_reason, next_note, resolved_event, resolved_source, source_event_id, source_sha256, alert_version(payload), next_revision, iso(current), ident, scope))
            else:
                db.execute('INSERT INTO ops_alert_handling VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (ident, scope, next_status, next_assignee, next_due, next_deferred, next_reason, next_note, resolved_event, resolved_source, source_event_id, source_sha256, alert_version(payload), next_revision, iso(current)))
            if action == 'resolve':
                db.execute("UPDATE ops_alerts SET status='resolved',updated=? WHERE id=? AND scope=?", (iso(current), ident, scope))
            detail = dict(action=action, previous_status=existing[0] if existing else 'unassigned', assignee=next_assignee, due_at=next_due, deferred_until=next_deferred, reason=reason, resolution_note=resolution_note)
            db.execute('INSERT INTO ops_handling_audit(scope,alert_id,action,at,evidence_hash,detail) VALUES (?,?,?,?,?,?)', (scope, ident, action, iso(current), source_sha256, canonical(detail)))
            response = dict(id=ident, action=action, status=row[0], handling_status=next_status, revision=next_revision,
                            assignee=next_assignee, due_at=next_due, deferred_until=next_deferred,
                            resolution_note=next_note, source_event_id=source_event_id, source_sha256=source_sha256,
                            delivery='local_handling_only', shop_write=False, message_sent=False)
            db.execute('INSERT INTO ops_alert_commands VALUES (?,?,?,?,?,?)', (scope, idempotency_key, ident, request_sha, canonical(response), iso(current)))
            return response

    def export(self, demo=False):
        state = self.list(demo); scope = self.scope(demo)
        with self.core.db() as db:
            events = [dict(record=json.loads(r[0]), sha256=r[1]) for r in db.execute('SELECT payload,hash FROM ops_events WHERE scope=? ORDER BY created', (scope,))]
            audit = [dict(alert_id=r[0], action=r[1], at=r[2], evidence_hash=r[3]) for r in db.execute('SELECT alert_id,action,at,evidence_hash FROM ops_audit WHERE scope=? ORDER BY id', (scope,))]
            handling = [dict(alert_id=r[0], status=r[1], assignee=r[2], due_at=r[3], deferred_until=r[4], defer_reason=r[5], resolution_note=r[6], resolved_event_id=r[7], resolved_source_sha256=r[8], source_event_id=r[9], source_sha256=r[10], revision=r[11], updated_at=r[12]) for r in db.execute('SELECT alert_id,status,assignee,due_at,deferred_until,defer_reason,resolution_note,resolved_event_id,resolved_source_sha256,source_event_id,source_sha256,revision,updated_at FROM ops_alert_handling WHERE scope=? ORDER BY alert_id', (scope,))]
            handling_audit = [dict(alert_id=r[0], action=r[1], at=r[2], evidence_hash=r[3], detail=json.loads(r[4])) for r in db.execute('SELECT alert_id,action,at,evidence_hash,detail FROM ops_handling_audit WHERE scope=? ORDER BY id', (scope,))]
        payload = dict(version=VERSION, state=state, observations=events, audit=audit, handling=handling,
                       handling_audit=handling_audit, provenance='caller_supplied_not_independently_verified')
        content = json.dumps(payload, ensure_ascii=False, indent=2)
        return dict(content=content, sha256=digest(content), filename='commerce-alerts-' + scope + '.json')
