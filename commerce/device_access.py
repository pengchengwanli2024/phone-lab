"""One-time mobile pairing and minimal device sessions.

No network listener, public relay, business write, model call or device control.
Pairing binds an active team member to a local device token. Only the token hash is
stored. The device data projection is aggregate runtime metadata; business titles,
orders, finance, credentials and customer data are not returned.
"""
from datetime import datetime, timezone
import hashlib
import json
import re
import secrets
import time
import uuid

from research import canonical, digest

KINDS = ('pwa', 'ios', 'android')
LIMITS = {'devices': 20, 'pairings': 50, 'events': 100}


def definitions(schema, string):
    integer = {'type': 'integer', 'minimum': 0}
    return [
        (
            'commerce_mobile_device_list',
            '读取本机已配对移动设备与配对挑战；不返回设备令牌或凭据，远程入口保持关闭',
            schema(),
        ),
        (
            'commerce_mobile_pairing_create',
            '为启用的团队成员生成一次性本机配对码；不代表远程服务或经营权限已开通',
            schema(
                {
                    'member_id': string,
                    'label': string,
                    'kind': {'type': 'string', 'enum': list(KINDS)},
                    'ttl_seconds': {'type': 'integer', 'minimum': 60, 'maximum': 900},
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['member_id', 'label', 'kind', 'ttl_seconds', 'confirmed', 'idempotency_key'],
            ),
        ),
        (
            'commerce_mobile_pairing_cancel',
            '取消尚未使用的配对码；保留挑战记录，不创建或撤销已配对设备',
            schema(
                {
                    'pairing_id': string,
                    'expected_revision': integer,
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['pairing_id', 'expected_revision', 'confirmed', 'idempotency_key'],
            ),
        ),
        (
            'commerce_mobile_device_revoke',
            '撤销一台已配对设备；未来设备会话立即失效，历史审计保留',
            schema(
                {
                    'device_id': string,
                    'expected_revision': integer,
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['device_id', 'expected_revision', 'confirmed', 'idempotency_key'],
            ),
        ),
    ]


def sha(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def bounded(value, maximum=120):
    return (
        isinstance(value, str)
        and 0 < len(value) <= maximum
        and bool(value.strip())
        and not any(ord(char) < 32 for char in value)
    )


def public_pairing(row):
    return {
        'id': row['id'],
        'member_id': row['member_id'],
        'label': row['label'],
        'kind': row['kind'],
        'revision': row['revision'],
        'expires_at': row['expires_at'],
        'used_at': row['used_at'],
        'cancelled_at': row['cancelled_at'],
        'state': (
            'used'
            if row['used_at']
            else 'cancelled'
            if row['cancelled_at']
            else 'expired'
            if row['expires_at'] <= time.time()
            else 'pending'
        ),
    }


def public_device(row):
    return {
        'id': row['id'],
        'member_id': row['member_id'],
        'label': row['label'],
        'kind': row['kind'],
        'revision': row['revision'],
        'state': row['state'],
        'created_at': row['created_at'],
        'last_seen': row['last_seen'],
        'revoked_reason': row['revoked_reason'],
    }


class DeviceAccess:
    def __init__(self, service):
        self.service, self.core = service, service.core
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS mobile_pairing_challenges('
                'id TEXT PRIMARY KEY,member_id TEXT NOT NULL,label TEXT NOT NULL,kind TEXT NOT NULL,'
                'code_sha256 TEXT UNIQUE NOT NULL,document TEXT NOT NULL,revision INTEGER NOT NULL,'
                'expires_at REAL NOT NULL,used_at REAL,cancelled_at REAL,created_at REAL NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS mobile_devices('
                'id TEXT PRIMARY KEY,member_id TEXT NOT NULL,token_sha256 TEXT UNIQUE NOT NULL,'
                'document TEXT NOT NULL,revision INTEGER NOT NULL,state TEXT NOT NULL,'
                'created_at REAL NOT NULL,last_seen REAL,revoked_reason TEXT)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS mobile_device_requests('
                'key TEXT PRIMARY KEY,sha256 TEXT NOT NULL,scope TEXT NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS mobile_device_events('
                'id TEXT PRIMARY KEY,device_id TEXT,pairing_id TEXT,kind TEXT NOT NULL,'
                'document TEXT NOT NULL,created REAL NOT NULL)'
            )

    def invoke(self, name, args):
        methods = {
            'commerce_mobile_device_list': self.listing,
            'commerce_mobile_pairing_create': self.pairing_create,
            'commerce_mobile_pairing_cancel': self.pairing_cancel,
            'commerce_mobile_device_revoke': self.device_revoke,
        }
        if name not in methods:
            raise ValueError('unknown_mobile_device_tool')
        return methods[name](**args)

    def _once(self, db, key, scope, request):
        fingerprint = digest(canonical(request))
        old = db.execute(
            'SELECT sha256,scope FROM mobile_device_requests WHERE key=?', (key,)
        ).fetchone()
        if old:
            if old != (fingerprint, scope):
                raise ValueError('mobile_device_idempotency_conflict')
            return False
        db.execute(
            'INSERT INTO mobile_device_requests VALUES(?,?,?)',
            (key, fingerprint, scope),
        )
        return True

    def _event(self, db, kind, document, device_id=None, pairing_id=None):
        db.execute(
            'INSERT INTO mobile_device_events VALUES(?,?,?,?,?,?)',
            (
                'mobileevent_' + uuid.uuid4().hex,
                device_id,
                pairing_id,
                kind,
                canonical(document),
                time.time(),
            ),
        )
        db.execute(
            'DELETE FROM mobile_device_events WHERE id NOT IN '
            '(SELECT id FROM mobile_device_events ORDER BY created DESC,rowid DESC LIMIT ?)',
            (LIMITS['events'],),
        )

    def _member(self, member_id):
        return next(
            (
                member
                for member in self.service.team_access.get()['members']
                if member['id'] == member_id
            ),
            None,
        )

    def listing(self):
        with self.core.db() as db:
            pairings = [
                public_pairing(
                    {
                        **json.loads(document),
                        'id': ident,
                        'revision': revision,
                        'expires_at': expires,
                        'used_at': used,
                        'cancelled_at': cancelled,
                    }
                )
                for ident, document, revision, expires, used, cancelled in db.execute(
                    'SELECT id,document,revision,expires_at,used_at,cancelled_at '
                    'FROM mobile_pairing_challenges ORDER BY created_at DESC,id LIMIT ?',
                    (LIMITS['pairings'],),
                )
            ]
            devices = [
                public_device(
                    {
                        **json.loads(document),
                        'id': ident,
                        'member_id': member_id,
                        'revision': revision,
                        'state': state,
                        'created_at': created,
                        'last_seen': seen,
                        'revoked_reason': reason,
                    }
                )
                for ident, member_id, document, revision, state, created, seen, reason in db.execute(
                    'SELECT id,member_id,document,revision,state,created_at,last_seen,revoked_reason '
                    'FROM mobile_devices ORDER BY created_at DESC,id LIMIT ?',
                    (LIMITS['devices'],),
                )
            ]
            events = [
                {
                    'id': ident,
                    'device_id': device_id,
                    'pairing_id': pairing_id,
                    'kind': kind,
                    'document': json.loads(document),
                    'created_at': created,
                }
                for ident, device_id, pairing_id, kind, document, created in db.execute(
                    'SELECT id,device_id,pairing_id,kind,document,created '
                    'FROM mobile_device_events ORDER BY created DESC,rowid DESC LIMIT 30'
                )
            ]
        return {
            'schema': 'commerce-mobile-devices-v1',
            'pairings': pairings,
            'devices': devices,
            'events': events,
            'remote_access': {
                'enabled': False,
                'reason': 'trusted_remote_transport_not_configured',
                'device_scope': 'scoped_task_summary_and_runtime',
                'unrestricted_business_data_exposed': False,
                'object_payload_exposed': False,
            },
            'limits': LIMITS,
        }

    def pairing_create(
        self, member_id, label, kind, ttl_seconds, confirmed, idempotency_key
    ):
        if confirmed is not True:
            raise ValueError('mobile_device_confirmation_required')
        if not bounded(idempotency_key, 160):
            raise ValueError('mobile_device_invalid_idempotency_key')
        if not bounded(member_id) or not bounded(label) or kind not in KINDS:
            raise ValueError('mobile_device_invalid_pairing')
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 900:
            raise ValueError('mobile_device_invalid_pairing_ttl')
        with self.core.atomic() as db:
            member = self._member(member_id)
            if not member:
                raise ValueError('team_member_not_found')
            if member['state'] != 'active':
                raise ValueError('team_member_disabled')
            if not self._once(
                db,
                idempotency_key,
                'pairing:' + member_id,
                {
                    'member_id': member_id,
                    'label': label,
                    'kind': kind,
                    'ttl_seconds': ttl_seconds,
                },
            ):
                return self.listing()
            if db.execute(
                'SELECT count(*) FROM mobile_pairing_challenges WHERE used_at IS NULL '
                'AND cancelled_at IS NULL AND expires_at>?',
                (time.time(),),
            ).fetchone()[0] >= LIMITS['pairings']:
                raise ValueError('mobile_device_pairing_limit')
            ident = 'mobilepair_' + uuid.uuid4().hex[:24]
            code = secrets.token_urlsafe(18)
            expires_at = time.time() + ttl_seconds
            document = {
                'member_id': member_id,
                'label': label.strip(),
                'kind': kind,
            }
            db.execute(
                'INSERT INTO mobile_pairing_challenges VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (
                    ident,
                    member_id,
                    label.strip(),
                    kind,
                    sha(code),
                    canonical(document),
                    1,
                    expires_at,
                    None,
                    None,
                    time.time(),
                ),
            )
            self._event(
                db,
                'pairing_created',
                {'member_id': member_id, 'kind': kind, 'expires_at': expires_at},
                pairing_id=ident,
            )
        return {
            **self.listing(),
            'pairing_code': code,
            'pairing_id': ident,
            'expires_at': datetime.fromtimestamp(
                expires_at, timezone.utc
            ).isoformat(),
            'delivery': 'local_owner_display_only',
        }

    def pair(self, code, label='移动设备'):
        if not bounded(code, 200) or not bounded(label):
            raise ValueError('mobile_device_invalid_pairing_code')
        with self.core.atomic() as db:
            row = db.execute(
                'SELECT id,member_id,label,kind,document,revision,expires_at,used_at,cancelled_at '
                'FROM mobile_pairing_challenges WHERE code_sha256=?',
                (sha(code),),
            ).fetchone()
            if not row:
                raise ValueError('mobile_device_pairing_invalid')
            ident, member_id, pair_label, kind, document, revision, expires, used, cancelled = row
            if used is not None or cancelled is not None:
                raise ValueError('mobile_device_pairing_unavailable')
            if expires <= time.time():
                raise ValueError('mobile_device_pairing_expired')
            member = self._member(member_id)
            if not member or member['state'] != 'active':
                raise ValueError('team_member_disabled')
            if db.execute(
                'SELECT count(*) FROM mobile_devices WHERE state=?', ('active',)
            ).fetchone()[0] >= LIMITS['devices']:
                raise ValueError('mobile_device_limit')
            now = time.time()
            device_id = 'mobiledevice_' + uuid.uuid4().hex[:24]
            token = secrets.token_urlsafe(36)
            device_document = {'label': pair_label, 'kind': kind}
            db.execute(
                'INSERT INTO mobile_devices VALUES(?,?,?,?,?,?,?,?,?)',
                (
                    device_id,
                    member_id,
                    sha(token),
                    canonical(device_document),
                    1,
                    'active',
                    now,
                    now,
                    None,
                ),
            )
            db.execute(
                'UPDATE mobile_pairing_challenges SET used_at=?,revision=revision+1 WHERE id=?',
                (now, ident),
            )
            self._event(
                db,
                'device_paired',
                {'member_id': member_id, 'kind': kind, 'label': pair_label},
                device_id=device_id,
                pairing_id=ident,
            )
        return {
            'schema': 'commerce-mobile-device-session-v1',
            'device': public_device(
                {
                    'id': device_id,
                    'member_id': member_id,
                    'revision': 1,
                    'state': 'active',
                    'created_at': now,
                    'last_seen': now,
                    'revoked_reason': None,
                    **device_document,
                    'kind': kind,
                }
            ),
            'token': token,
            'remote_access_enabled': False,
            'allowed_scope': 'scoped_task_summary_and_runtime',
        }

    def session(self, token, touch=True):
        if not bounded(token, 200):
            raise ValueError('mobile_device_session_required')
        with self.core.atomic() as db:
            row = db.execute(
                'SELECT id,member_id,document,revision,state,created_at,last_seen,revoked_reason '
                'FROM mobile_devices WHERE token_sha256=?',
                (sha(token),),
            ).fetchone()
            if not row:
                raise ValueError('mobile_device_session_required')
            ident, member_id, document, revision, state, created, seen, reason = row
            if state != 'active':
                raise ValueError('mobile_device_revoked')
            member = self._member(member_id)
            if not member or member['state'] != 'active':
                raise ValueError('team_member_disabled')
            now = time.time()
            if touch:
                db.execute(
                    'UPDATE mobile_devices SET last_seen=? WHERE id=?', (now, ident)
                )
                seen = now
        return {
            'schema': 'commerce-mobile-device-session-v1',
            'device': public_device(
                {
                    **json.loads(document),
                    'id': ident,
                    'member_id': member_id,
                    'kind': json.loads(document).get('kind', 'pwa'),
                    'revision': revision,
                    'state': state,
                    'created_at': created,
                    'last_seen': seen,
                    'revoked_reason': reason,
                }
            ),
            'member': {'id': member['id'], 'label': member['label']},
            'allowed_scope': 'scoped_task_summary_and_runtime',
            'remote_access_enabled': False,
        }

    def data(self, token):
        session = self.session(token)
        with self.core.db() as db:
            tasks = dict(
                db.execute('SELECT status,count(*) FROM tasks GROUP BY status').fetchall()
            )
        runtime = self.service.autonomy.status()
        projection = self.task_projection(token, session=session)
        return {
            'schema': 'commerce-mobile-runtime-summary-v1',
            'session': session,
            'tasks': {
                'queued': tasks.get('queued', 0),
                'running': tasks.get('running', 0),
                'failed': tasks.get('failed', 0),
                'unknown': tasks.get('unknown', 0),
                'attention': sum(
                    tasks.get(status, 0)
                    for status in ('failed', 'unknown', 'interrupted', 'partial')
                ),
            },
            'runtime': {
                'worker': runtime.get('worker'),
                'collection_enabled': runtime.get('public_collection', {}).get(
                    'enabled'
                ),
                'availability': 'local_user_session_awake_only',
            },
            'task_projection': projection,
            'business_data_exposed': bool(projection['visible']),
            'unrestricted_business_data_exposed': False,
            'object_payload_exposed': False,
            'remote_access_enabled': False,
            'actions_enabled': False,
        }

    def task_projection(self, token, *, session=None):
        """Return only tasks tied to exact enabled read grants.

        The legacy task payload has no mandatory business-scope columns, so only
        tasks with an ``organization_case`` that resolves to org_cases can appear.
        Other tasks remain aggregate-only.
        """
        session = session or self.session(token)
        member_id = session['member']['id']
        team = self.service.team_access.get()
        member = next(
            (item for item in team['members'] if item['id'] == member_id), None
        )
        if not member or member['state'] != 'active':
            raise ValueError('team_member_disabled')
        grants = [
            grant
            for grant in team['grants']
            if grant['member_id'] == member_id and grant['enabled']
        ]
        with self.core.db() as db:
            cases = {
                case_id: {'scope': json.loads(raw), 'connection': connection or ''}
                for case_id, raw, connection in db.execute(
                    'SELECT id,scope,connection FROM org_cases'
                )
            }
            rows = db.execute(
                'SELECT id,payload,status FROM tasks ORDER BY rowid DESC LIMIT 250'
            ).fetchall()
        visible, filtered, unscoped = [], 0, 0
        for task_id, payload, status in rows:
            try:
                task = json.loads(payload)
                data = task.get('input', {})
            except (TypeError, json.JSONDecodeError):
                data = {}
            case_id = data.get('organization_case') if isinstance(data, dict) else None
            if not isinstance(case_id, str) or case_id not in cases:
                unscoped += 1
                continue
            scope = cases[case_id]['scope']
            store_ref = scope.get('store_ref') or cases[case_id]['connection']
            matched = []
            for grant in grants:
                if (
                    'read' in grant['actions']
                    and grant['platform'] == scope.get('platform')
                    and grant['store_ref'] == store_ref
                    and grant['market'] == scope.get('market')
                    and (
                        grant.get('case_id') is None
                        or grant.get('case_id') == case_id
                    )
                    and (
                        'runtime' in grant['data_scopes']
                        or 'summary' in grant['data_scopes']
                    )
                    and (
                        grant.get('expires_at') is None
                        or datetime.fromisoformat(
                            grant['expires_at']
                        ).timestamp()
                        > time.time()
                    )
                ):
                    matched.append(grant)
            if not matched:
                filtered += 1
                continue
            summary = any('summary' in grant['data_scopes'] for grant in matched)
            title = (data.get('title') or task.get('kind') or '任务') if summary else '已授权任务'
            if not isinstance(title, str):
                title = '任务'
            title = re.sub(r'[\x00-\x1f\x7f]', ' ', title).strip()[:160]
            row = {
                'id': task_id,
                'short_id': task_id[:8],
                'kind': task.get('kind') if isinstance(task.get('kind'), str) else 'task',
                'status': status,
                'title': title,
                'summary_allowed': summary,
                'scope': {
                    'platform': scope.get('platform'),
                    'store_ref': store_ref,
                    'market': scope.get('market'),
                    'case_id': case_id,
                },
                'actions_enabled': False,
            }
            visible.append(row)
        truncated = len(visible) > 20
        visible = visible[:20]
        return {
            'items': visible,
            'visible': len(visible),
            'filtered_without_grant': filtered,
            'unscoped_aggregate_only': unscoped,
            'truncated': truncated,
            'summary_rule': 'only_enabled_exact_read_grant',
            'actions_enabled': False,
        }

    def pairing_cancel(
        self, pairing_id, expected_revision, confirmed, idempotency_key
    ):
        if confirmed is not True:
            raise ValueError('mobile_device_confirmation_required')
        if not bounded(idempotency_key, 160):
            raise ValueError('mobile_device_invalid_idempotency_key')
        with self.core.atomic() as db:
            row = db.execute(
                'SELECT revision,used_at,cancelled_at FROM mobile_pairing_challenges WHERE id=?',
                (pairing_id,),
            ).fetchone()
            if not row:
                raise ValueError('mobile_device_pairing_not_found')
            if not self._once(
                db,
                idempotency_key,
                'pairing-cancel:' + pairing_id,
                {'expected_revision': expected_revision},
            ):
                return self.listing()
            if row[0] != expected_revision:
                raise ValueError('mobile_device_revision_conflict')
            if row[1] is not None or row[2] is not None:
                raise ValueError('mobile_device_pairing_unavailable')
            db.execute(
                'UPDATE mobile_pairing_challenges SET cancelled_at=?,revision=revision+1 WHERE id=?',
                (time.time(), pairing_id),
            )
            self._event(
                db,
                'pairing_cancelled',
                {'pairing_id': pairing_id},
                pairing_id=pairing_id,
            )
        return self.listing()

    def device_revoke(
        self, device_id, expected_revision, confirmed, idempotency_key
    ):
        if confirmed is not True:
            raise ValueError('mobile_device_confirmation_required')
        if not bounded(idempotency_key, 160):
            raise ValueError('mobile_device_invalid_idempotency_key')
        with self.core.atomic() as db:
            row = db.execute(
                'SELECT revision,state FROM mobile_devices WHERE id=?', (device_id,)
            ).fetchone()
            if not row:
                raise ValueError('mobile_device_not_found')
            if not self._once(
                db,
                idempotency_key,
                'device-revoke:' + device_id,
                {'expected_revision': expected_revision},
            ):
                return self.listing()
            if row[0] != expected_revision:
                raise ValueError('mobile_device_revision_conflict')
            if row[1] == 'revoked':
                return self.listing()
            db.execute(
                "UPDATE mobile_devices SET state='revoked',revision=revision+1,"
                'revoked_reason=?,last_seen=? WHERE id=?',
                ('explicit_revoke', time.time(), device_id),
            )
            self._event(
                db,
                'device_revoked',
                {'future_sessions_rejected': True},
                device_id=device_id,
            )
        return self.listing()
