"""Local team-permission contracts; remote access stays disabled until transport review.

Role names and client names never grant authority. A member receives only explicit
store/action/data grants. Saving a member or grant leaves it disabled; enabling is a
separate confirmed revisioned action. Removing a member revokes every related grant.
"""
from datetime import datetime, timezone
import json
import re
import time
import uuid

from research import canonical, digest

ACTIONS = (
    'read',
    'draft',
    'review',
    'execute_local',
    'execute_external',
    'send_message',
    'manage_connections',
)
DATA_SCOPES = ('summary', 'evidence', 'drafts', 'orders', 'finance', 'devices', 'runtime')
CAPABILITY_EFFECTS = ('read', 'local_write', 'external_write')
CAPABILITY_ACTIONS = {'read': {'read', 'draft', 'review'}, 'local_write': {'execute_local'}, 'external_write': {'execute_external'}}
PLATFORMS = ('ozon', 'tiktok', 'amazon', 'mercado', 'temu', 'local')
LIMITS = {'members': 40, 'grants_per_member': 30, 'events': 200}
CAPABILITY_ID = re.compile(r'(?:commerce_[a-z0-9_]{1,100}|ext_[a-f0-9]{20})')
FIELD_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_.-]{0,79}')


def definitions(schema, string):
    integer = {'type': 'integer', 'minimum': 0}
    return [
        (
            'commerce_team_access_get',
            '读取本机负责人、成员、店铺动作授权与撤权记录；远程访问保持关闭，不代表已开放团队权限',
            schema(),
        ),
        (
            'commerce_team_member_save',
            '保存禁用的本机团队成员配置；角色或标签不产生权限，启用须单独确认',
            schema(
                {
                    'member': {'type': 'object'},
                    'expected_revision': integer,
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['member', 'expected_revision', 'confirmed', 'idempotency_key'],
            ),
        ),
        (
            'commerce_team_member_enable',
            '明确启停已保存成员；停用或撤销不撤回其历史任务，但立即阻止未来授权匹配',
            schema(
                {
                    'member_id': string,
                    'expected_revision': integer,
                    'enabled': {'type': 'boolean'},
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['member_id', 'expected_revision', 'enabled', 'confirmed', 'idempotency_key'],
            ),
        ),
        (
            'commerce_team_member_revoke',
            '撤销成员及全部店铺动作授权；保留历史审计，远程访问仍保持关闭',
            schema(
                {
                    'member_id': string,
                    'expected_revision': integer,
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['member_id', 'expected_revision', 'confirmed', 'idempotency_key'],
            ),
        ),
        (
            'commerce_team_grant_save',
            '保存一个禁用状态的成员店铺动作授权；角色名称、模型文字和客户端名称不能替代授权',
            schema(
                {
                    'grant': {'type': 'object'},
                    'expected_revision': integer,
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['grant', 'expected_revision', 'confirmed', 'idempotency_key'],
            ),
        ),
        (
            'commerce_team_grant_enable',
            '明确启停一个准确授权的未来匹配；远程访问未接通时仍不产生实际远程权限',
            schema(
                {
                    'grant_id': string,
                    'expected_revision': integer,
                    'enabled': {'type': 'boolean'},
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['grant_id', 'expected_revision', 'enabled', 'confirmed', 'idempotency_key'],
            ),
        ),
        (
            'commerce_team_grant_revoke',
            '撤销一个成员授权并保留审计；不会撤回已经完成的外部动作',
            schema(
                {
                    'grant_id': string,
                    'expected_revision': integer,
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                ['grant_id', 'expected_revision', 'confirmed', 'idempotency_key'],
            ),
        ),
        (
            'commerce_team_access_check',
            '只检查准确成员对店铺、动作、数据范围及可选能力/效果/字段的策略匹配；远程授权未启用时仅返回策略结果',
            schema(
                {
                    'member_id': string,
                    'request': {'type': 'object'},
                },
                ['member_id', 'request'],
            ),
        ),
    ]


def bounded(value, maximum=160):
    return (
        isinstance(value, str)
        and 0 < len(value) <= maximum
        and bool(value.strip())
        and not any(ord(char) < 32 for char in value)
    )


def iso():
    return datetime.now(timezone.utc).isoformat()


class TeamAccess:
    def __init__(self, service):
        self.service, self.core = service, service.core
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS team_members('
                'id TEXT PRIMARY KEY,document TEXT NOT NULL,revision INTEGER NOT NULL,updated REAL NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS team_grants('
                'id TEXT PRIMARY KEY,member_id TEXT NOT NULL,document TEXT NOT NULL,'
                'revision INTEGER NOT NULL,updated REAL NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS team_access_requests('
                'key TEXT PRIMARY KEY,sha256 TEXT NOT NULL,scope TEXT NOT NULL,revision INTEGER NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS team_access_events('
                'id TEXT PRIMARY KEY,member_id TEXT,grant_id TEXT,kind TEXT NOT NULL,'
                'document TEXT NOT NULL,created REAL NOT NULL)'
            )

    def invoke(self, name, args):
        methods = {
            'commerce_team_access_get': self.get,
            'commerce_team_member_save': self.member_save,
            'commerce_team_member_enable': self.member_enable,
            'commerce_team_member_revoke': self.member_revoke,
            'commerce_team_grant_save': self.grant_save,
            'commerce_team_grant_enable': self.grant_enable,
            'commerce_team_grant_revoke': self.grant_revoke,
            'commerce_team_access_check': self.access_check,
        }
        if name not in methods:
            raise ValueError('unknown_team_tool')
        return methods[name](**args)

    @staticmethod
    def _member_payload(member):
        required = {'label'}
        allowed = {'id', 'label'}
        if type(member) is not dict or not required <= set(member) or set(member) - allowed:
            raise ValueError('team_invalid_member')
        if not bounded(member['label'], 120):
            raise ValueError('team_invalid_member_label')
        ident = member.get('id')
        if ident is not None and (
            not isinstance(ident, str) or not re.fullmatch(r'teammember_[a-f0-9]{24}', ident)
        ):
            raise ValueError('team_invalid_member_id')
        return {'id': ident, 'label': member['label'].strip()}

    @staticmethod
    def _grant_payload(grant):
        required = {'member_id', 'platform', 'store_ref', 'market', 'actions', 'data_scopes'}
        allowed = required | {'case_id', 'expires_at', 'capability_ids', 'data_fields', 'capability_effects'}
        if type(grant) is not dict or not required <= set(grant) or set(grant) - allowed:
            raise ValueError('team_invalid_grant')
        if not bounded(grant['member_id'], 120):
            raise ValueError('team_invalid_member_id')
        if grant['platform'] not in PLATFORMS or not bounded(grant['store_ref'], 160):
            raise ValueError('team_invalid_grant_scope')
        market = grant['market']
        if not isinstance(market, str) or not re.fullmatch(r'[A-Z]{2}', market):
            raise ValueError('team_invalid_grant_scope')
        case_id = grant.get('case_id')
        if case_id is not None and (
            not isinstance(case_id, str) or not re.fullmatch(r'[a-f0-9]{32}', case_id)
        ):
            raise ValueError('team_invalid_grant_case')
        actions, data_scopes = grant['actions'], grant['data_scopes']
        if (
            type(actions) is not list
            or not 1 <= len(actions) <= len(ACTIONS)
            or len(set(actions)) != len(actions)
            or set(actions) - set(ACTIONS)
        ):
            raise ValueError('team_invalid_grant_actions')
        if (
            type(data_scopes) is not list
            or not 1 <= len(data_scopes) <= len(DATA_SCOPES)
            or len(set(data_scopes)) != len(data_scopes)
            or set(data_scopes) - set(DATA_SCOPES)
        ):
            raise ValueError('team_invalid_grant_data_scopes')
        expires = grant.get('expires_at')
        if expires is not None:
            try:
                parsed = datetime.fromisoformat(expires)
                if parsed.tzinfo is None or parsed.timestamp() <= time.time():
                    raise ValueError()
            except (TypeError, ValueError, OverflowError):
                raise ValueError('team_invalid_grant_expiry') from None
        capability_ids = grant.get('capability_ids', [])
        data_fields = grant.get('data_fields', [])
        capability_effects = grant.get('capability_effects', [])
        if (
            type(capability_ids) is not list
            or len(capability_ids) > 20
            or len(set(capability_ids)) != len(capability_ids)
            or any(not isinstance(item, str) or not CAPABILITY_ID.fullmatch(item) for item in capability_ids)
        ):
            raise ValueError('team_invalid_capability_ids')
        if (
            type(data_fields) is not list
            or len(data_fields) > 50
            or len(set(data_fields)) != len(data_fields)
            or any(not isinstance(item, str) or not FIELD_NAME.fullmatch(item) for item in data_fields)
        ):
            raise ValueError('team_invalid_data_fields')
        if (
            type(capability_effects) is not list
            or len(set(capability_effects)) != len(capability_effects)
            or set(capability_effects) - set(CAPABILITY_EFFECTS)
        ):
            raise ValueError('team_invalid_capability_effects')
        if capability_ids and (not data_fields or not capability_effects):
            raise ValueError('team_capability_projection_required')
        if not capability_ids and (data_fields or capability_effects):
            raise ValueError('team_capability_ids_required')
        return {
            'member_id': grant['member_id'],
            'platform': grant['platform'],
            'store_ref': grant['store_ref'].strip(),
            'market': market,
            'case_id': case_id,
            'actions': sorted(actions),
            'data_scopes': sorted(data_scopes),
            'capability_ids': sorted(capability_ids),
            'data_fields': sorted(data_fields),
            'capability_effects': sorted(capability_effects),
            'expires_at': expires,
        }

    @staticmethod
    def _validate_request(expected_revision, confirmed, key):
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('team_invalid_revision')
        if confirmed is not True:
            raise ValueError('team_confirmation_required')
        if not bounded(key, 160):
            raise ValueError('team_invalid_idempotency_key')

    def _once(self, db, key, scope, request, revision):
        fingerprint = digest(canonical(request))
        old = db.execute(
            'SELECT sha256,scope FROM team_access_requests WHERE key=?', (key,)
        ).fetchone()
        if old:
            if old != (fingerprint, scope):
                raise ValueError('team_idempotency_conflict')
            return False
        db.execute(
            'INSERT INTO team_access_requests VALUES(?,?,?,?)',
            (key, fingerprint, scope, revision),
        )
        return True

    def _event(self, db, kind, document, member_id=None, grant_id=None):
        db.execute(
            'INSERT INTO team_access_events VALUES(?,?,?,?,?,?)',
            (
                'teamevent_' + uuid.uuid4().hex,
                member_id,
                grant_id,
                kind,
                canonical(document),
                time.time(),
            ),
        )
        db.execute(
            'DELETE FROM team_access_events WHERE id NOT IN '
            '(SELECT id FROM team_access_events ORDER BY created DESC,rowid DESC LIMIT ?)',
            (LIMITS['events'],),
        )

    def _member(self, db, member_id):
        row = db.execute(
            'SELECT document,revision FROM team_members WHERE id=?', (member_id,)
        ).fetchone()
        if not row:
            raise ValueError('team_member_not_found')
        return {**json.loads(row[0]), 'revision': row[1]}

    def _grant(self, db, grant_id):
        row = db.execute(
            'SELECT document,revision FROM team_grants WHERE id=?', (grant_id,)
        ).fetchone()
        if not row:
            raise ValueError('team_grant_not_found')
        return {**json.loads(row[0]), 'id': grant_id, 'revision': row[1]}

    def get(self):
        with self.core.db() as db:
            members = [
                {**json.loads(document), 'revision': revision}
                for document, revision in db.execute(
                    'SELECT document,revision FROM team_members ORDER BY updated DESC,id'
                )
            ]
            grants = [
                {**json.loads(document), 'id': ident, 'revision': revision}
                for ident, document, revision in db.execute(
                    'SELECT id,document,revision FROM team_grants ORDER BY updated DESC,id'
                )
            ]
            events = [
                {
                    'id': ident,
                    'member_id': member_id,
                    'grant_id': grant_id,
                    'kind': kind,
                    'document': json.loads(document),
                    'created_at': created,
                }
                for ident, member_id, grant_id, kind, document, created in db.execute(
                    'SELECT id,member_id,grant_id,kind,document,created '
                    'FROM team_access_events ORDER BY created DESC,rowid DESC LIMIT 50'
                )
            ]
        by_member = {member['id']: [] for member in members}
        for grant in grants:
            if grant['member_id'] in by_member:
                by_member[grant['member_id']].append(grant)
        for member in members:
            member['grants'] = by_member[member['id']]
        return {
            'schema': 'commerce-team-access-v1',
            'owner': {
                'id': 'local-owner',
                'label': '本机负责人',
                'authority': 'local_owner_session',
                'all_local_actions': True,
            },
            'members': members,
            'grants': grants,
            'events': events,
            'remote_access': {
                'enabled': False,
                'configured': False,
                'cross_machine_tested': False,
                'reason': 'trusted_transport_not_configured',
            },
            'limits': LIMITS,
        }

    def reader_grants(self, member_id):
        """Exact enabled read+summary grants used by local read-only projections."""
        if not bounded(member_id, 120):
            raise ValueError('team_invalid_member_id')
        now = time.time()
        with self.core.db() as db:
            member = self._member(db, member_id)
            grants = [
                self._grant(db, ident)
                for (ident,) in db.execute(
                    'SELECT id FROM team_grants WHERE member_id=? ORDER BY id',
                    (member_id,),
                )
            ]
        if member['state'] != 'active':
            raise ValueError('object_search_member_unavailable')
        result = []
        for grant in grants:
            if (
                not grant['enabled']
                or grant.get('revoked_reason')
                or 'read' not in grant['actions']
                or 'summary' not in grant['data_scopes']
                or (
                    grant.get('expires_at') is not None
                    and datetime.fromisoformat(grant['expires_at']).timestamp() <= now
                )
            ):
                continue
            result.append(
                {
                    'id': grant['id'],
                    'platform': grant['platform'],
                    'store_ref': grant['store_ref'],
                    'market': grant['market'],
                    'case_id': grant.get('case_id'),
                }
            )
        policy = {
            'member_id': member_id,
            'grants': result,
            'remote_access_enabled': False,
            'effective_allowed': False,
            'policy_scope': 'enabled_read_summary_local_projection_only',
        }
        policy['sha256'] = digest(canonical(policy))
        return policy

    def member_save(self, member, expected_revision, confirmed, idempotency_key):
        self._validate_request(expected_revision, confirmed, idempotency_key)
        body = self._member_payload(member)
        with self.core.atomic() as db:
            current = (
                self._member(db, body['id']) if body['id'] is not None else None
            )
            if not self._once(
                db,
                idempotency_key,
                'member:' + (body['id'] or 'new'),
                {'member': body, 'expected_revision': expected_revision},
                expected_revision + 1,
            ):
                return self.get()
            actual = current['revision'] if current else 0
            if actual != expected_revision:
                raise ValueError('team_revision_conflict')
            if not current and db.execute(
                'SELECT count(*) FROM team_members'
            ).fetchone()[0] >= LIMITS['members']:
                raise ValueError('team_member_limit')
            ident = body['id'] or 'teammember_' + uuid.uuid4().hex[:24]
            document = {
                'id': ident,
                'label': body['label'],
                'state': 'active' if current and current['state'] == 'active' else 'disabled',
                'created_at': current.get('created_at', iso()) if current else iso(),
                'updated_at': iso(),
            }
            revision = actual + 1
            db.execute(
                'INSERT INTO team_members VALUES(?,?,?,?) '
                'ON CONFLICT(id) DO UPDATE SET document=excluded.document,'
                'revision=excluded.revision,updated=excluded.updated',
                (ident, canonical(document), revision, time.time()),
            )
            self._event(
                db,
                'member_saved',
                {'label': body['label'], 'state': document['state']},
                member_id=ident,
            )
        return self.get()

    def member_enable(
        self, member_id, expected_revision, enabled, confirmed, idempotency_key
    ):
        self._validate_request(expected_revision, confirmed, idempotency_key)
        if type(enabled) is not bool or not bounded(member_id, 120):
            raise ValueError('team_invalid_member')
        with self.core.atomic() as db:
            member = self._member(db, member_id)
            if member['state'] == 'revoked':
                raise ValueError('team_member_revoked')
            if not self._once(
                db,
                idempotency_key,
                'member-enable:' + member_id,
                {'enabled': enabled, 'expected_revision': expected_revision},
                expected_revision + 1,
            ):
                return self.get()
            if member['revision'] != expected_revision:
                raise ValueError('team_revision_conflict')
            document = {
                **member,
                'state': 'active' if enabled else 'disabled',
                'updated_at': iso(),
            }
            document.pop('revision')
            db.execute(
                'UPDATE team_members SET document=?,revision=revision+1,updated=? WHERE id=?',
                (canonical(document), time.time(), member_id),
            )
            self._event(
                db,
                'member_enabled' if enabled else 'member_disabled',
                {'state': document['state']},
                member_id=member_id,
            )
        return self.get()

    def member_revoke(
        self, member_id, expected_revision, confirmed, idempotency_key
    ):
        self._validate_request(expected_revision, confirmed, idempotency_key)
        with self.core.atomic() as db:
            member = self._member(db, member_id)
            if not self._once(
                db,
                idempotency_key,
                'member-revoke:' + member_id,
                {'expected_revision': expected_revision},
                expected_revision + 1,
            ):
                return self.get()
            if member['revision'] != expected_revision:
                raise ValueError('team_revision_conflict')
            document = {**member, 'state': 'revoked', 'updated_at': iso()}
            document.pop('revision')
            db.execute(
                'UPDATE team_members SET document=?,revision=revision+1,updated=? WHERE id=?',
                (canonical(document), time.time(), member_id),
            )
            for grant_id, raw, revision in db.execute(
                'SELECT id,document,revision FROM team_grants WHERE member_id=?',
                (member_id,),
            ).fetchall():
                grant = json.loads(raw)
                grant.update(enabled=False, revoked_reason='member_revoked', updated_at=iso())
                db.execute(
                    'UPDATE team_grants SET document=?,revision=revision+1,updated=? WHERE id=?',
                    (canonical(grant), time.time(), grant_id),
                )
                self._event(
                    db,
                    'grant_revoked_by_member',
                    {'previous_revision': revision + 1},
                    member_id=member_id,
                    grant_id=grant_id,
                )
            self._event(
                db,
                'member_revoked',
                {'future_grants_disabled': True},
                member_id=member_id,
            )
        return self.get()

    def grant_save(self, grant, expected_revision, confirmed, idempotency_key):
        self._validate_request(expected_revision, confirmed, idempotency_key)
        body = self._grant_payload(grant)
        ident = (
            'teamgrant_'
            + digest(
                canonical(
                    [
                        body['member_id'],
                        body['platform'],
                        body['store_ref'],
                        body['market'],
                        body['case_id'],
                    ]
                )
            )[:24]
        )
        with self.core.atomic() as db:
            member = self._member(db, body['member_id'])
            if member['state'] == 'revoked':
                raise ValueError('team_member_revoked')
            existing = [
                row
                for row in db.execute(
                    'SELECT document,revision FROM team_grants WHERE id=?', (ident,)
                )
            ]
            if not self._once(
                db,
                idempotency_key,
                'grant:' + ident,
                {'grant': body, 'expected_revision': expected_revision},
                expected_revision + 1,
            ):
                return self.get()
            actual = existing[0][1] if existing else 0
            if actual != expected_revision:
                raise ValueError('team_revision_conflict')
            count = db.execute(
                'SELECT count(*) FROM team_grants WHERE member_id=?',
                (body['member_id'],),
            ).fetchone()[0]
            if not existing and count >= LIMITS['grants_per_member']:
                raise ValueError('team_grant_limit')
            document = {
                **body,
                'enabled': False,
                'created_at': (
                    json.loads(existing[0][0]).get('created_at', iso())
                    if existing
                    else iso()
                ),
                'updated_at': iso(),
            }
            db.execute(
                'INSERT INTO team_grants VALUES(?,?,?,?,?) '
                'ON CONFLICT(id) DO UPDATE SET member_id=excluded.member_id,'
                'document=excluded.document,revision=excluded.revision,updated=excluded.updated',
                (ident, body['member_id'], canonical(document), actual + 1, time.time()),
            )
            self._event(
                db,
                'grant_saved',
                {
                    'platform': body['platform'],
                    'store_ref': body['store_ref'],
                    'market': body['market'],
                    'actions': body['actions'],
                    'data_scopes': body['data_scopes'],
                },
                member_id=body['member_id'],
                grant_id=ident,
            )
        return self.get()

    def grant_enable(
        self, grant_id, expected_revision, enabled, confirmed, idempotency_key
    ):
        self._validate_request(expected_revision, confirmed, idempotency_key)
        if type(enabled) is not bool:
            raise ValueError('team_invalid_grant')
        with self.core.atomic() as db:
            grant = self._grant(db, grant_id)
            member = self._member(db, grant['member_id'])
            if member['state'] == 'revoked':
                raise ValueError('team_member_revoked')
            if enabled and member['state'] != 'active':
                raise ValueError('team_member_disabled')
            if not self._once(
                db,
                idempotency_key,
                'grant-enable:' + grant_id,
                {'enabled': enabled, 'expected_revision': expected_revision},
                expected_revision + 1,
            ):
                return self.get()
            if grant['revision'] != expected_revision:
                raise ValueError('team_revision_conflict')
            document = {
                **grant,
                'enabled': enabled,
                'updated_at': iso(),
            }
            document.pop('revision')
            document.pop('id')
            document.pop('revoked_reason', None)
            db.execute(
                'UPDATE team_grants SET document=?,revision=revision+1,updated=? WHERE id=?',
                (canonical(document), time.time(), grant_id),
            )
            self._event(
                db,
                'grant_enabled' if enabled else 'grant_disabled',
                {'enabled': enabled},
                member_id=grant['member_id'],
                grant_id=grant_id,
            )
        return self.get()

    def grant_revoke(
        self, grant_id, expected_revision, confirmed, idempotency_key
    ):
        self._validate_request(expected_revision, confirmed, idempotency_key)
        with self.core.atomic() as db:
            grant = self._grant(db, grant_id)
            if not self._once(
                db,
                idempotency_key,
                'grant-revoke:' + grant_id,
                {'expected_revision': expected_revision},
                expected_revision + 1,
            ):
                return self.get()
            if grant['revision'] != expected_revision:
                raise ValueError('team_revision_conflict')
            document = {
                **grant,
                'enabled': False,
                'revoked_reason': 'explicit_revoke',
                'updated_at': iso(),
            }
            document.pop('revision')
            document.pop('id')
            db.execute(
                'UPDATE team_grants SET document=?,revision=revision+1,updated=? WHERE id=?',
                (canonical(document), time.time(), grant_id),
            )
            self._event(
                db,
                'grant_revoked',
                {'future_matching_disabled': True},
                member_id=grant['member_id'],
                grant_id=grant_id,
            )
        return self.get()

    def access_check(self, member_id, request):
        required = {'platform', 'store_ref', 'market', 'action', 'data_scope'}
        capability_keys = {'capability_id', 'capability_effect', 'requested_fields'}
        allowed = required | {'case_id'} | capability_keys
        if (
            type(request) is not dict
            or not required <= set(request)
            or set(request) - allowed
            or request['platform'] not in PLATFORMS
            or request['action'] not in ACTIONS
            or request['data_scope'] not in DATA_SCOPES
            or not bounded(request['store_ref'], 160)
            or not isinstance(request['market'], str)
            or not re.fullmatch(r'[A-Z]{2}', request['market'])
        ):
            raise ValueError('team_invalid_access_request')
        if set(request) & capability_keys and not capability_keys <= set(request):
            raise ValueError('team_invalid_capability_request')
        if 'capability_id' in request:
            fields = request['requested_fields']
            if (
                not isinstance(request['capability_id'], str)
                or not CAPABILITY_ID.fullmatch(request['capability_id'])
                or request['capability_effect'] not in CAPABILITY_EFFECTS
                or request['action'] not in CAPABILITY_ACTIONS[request['capability_effect']]
                or type(fields) is not list
                or not 1 <= len(fields) <= 50
                or len(set(fields)) != len(fields)
                or any(not isinstance(item, str) or not FIELD_NAME.fullmatch(item) for item in fields)
            ):
                raise ValueError('team_invalid_capability_request')
        with self.core.db() as db:
            member = self._member(db, member_id)
            grants = [
                self._grant(db, ident)
                for (ident,) in db.execute(
                    'SELECT id FROM team_grants WHERE member_id=?', (member_id,)
                )
            ]
        if member['state'] != 'active':
            return {
                'schema': 'commerce-team-access-check-v1',
                'policy_allowed': False,
                'effective_allowed': False,
                'reason': 'member_' + member['state'],
                'remote_access_enabled': False,
            }
        matches = []
        denied_fields = set()
        for grant in grants:
            if not (
                grant['enabled']
                and grant['platform'] == request['platform']
                and grant['store_ref'] == request['store_ref']
                and grant['market'] == request['market']
                and (grant.get('case_id') is None or grant.get('case_id') == request.get('case_id'))
                and request['action'] in grant['actions']
                and request['data_scope'] in grant['data_scopes']
                and (
                    grant.get('expires_at') is None
                    or datetime.fromisoformat(grant['expires_at']).timestamp() > time.time()
                )
            ):
                continue
            if 'capability_id' in request:
                if (
                    request['capability_id'] not in grant.get('capability_ids', [])
                    or request['capability_effect'] not in grant.get('capability_effects', [])
                ):
                    continue
                allowed_fields = set(grant.get('data_fields', []))
                denied_fields.update(set(request['requested_fields']) - allowed_fields)
                if not set(request['requested_fields']) <= allowed_fields:
                    continue
            matches.append(grant)
        return {
            'schema': 'commerce-team-access-check-v1',
            'policy_allowed': bool(matches),
            'effective_allowed': False,
            'reason': 'trusted_remote_transport_not_configured'
            if matches
            else 'no_matching_enabled_grant',
            'matching_grant_ids': [grant['id'] for grant in matches],
            'capability_id': request.get('capability_id'),
            'capability_effect': request.get('capability_effect'),
            'allowed_fields': sorted(request.get('requested_fields', [])) if matches else [],
            'denied_fields': [] if matches else sorted(denied_fields),
            'remote_access_enabled': False,
        }
