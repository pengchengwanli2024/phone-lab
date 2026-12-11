"""Cross-channel, read-only evidence receipts with conservative source deduplication."""
from datetime import datetime, timezone
import hashlib
import json
import re
import time
import uuid

from agent_runtime.policy import canonical

CHANNELS = ('phone_browser', 'phone_app', 'desktop_browser', 'desktop_tool')
PLATFORMS = ('ozon', 'tiktok', 'amazon', 'mercado', 'temu', 'other')
OBJECT_TYPES = ('product', 'comment', 'conversation', 'order', 'listing', 'search_result', 'other')
OUTCOMES = ('ready', 'partial', 'rate_limited', 'cancelled', 'failed', 'unknown')
PAGE_STATES = ('more', 'complete', 'unknown')


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def definitions(schema, string):
    observation = {
        'type': 'object',
        'description': 'Exact read-only observation from one channel; validated by the local contract.',
    }
    return [
        (
            'commerce_channel_evidence_record',
            '记录一次只读采集观测并跨通道去重；不执行回复、发布或设备动作',
            schema({'observation': observation, 'idempotency_key': string}, ['observation', 'idempotency_key']),
        ),
        (
            'commerce_channel_evidence_list',
            '读取通道观测、同源观察和覆盖限制；不代表平台全量',
            schema(
                {
                    'platform': {'type': 'string'},
                    'object_type': {'type': 'string'},
                    'object_id': {'type': 'string', 'maxLength': 300},
                    'channel': {'type': 'string'},
                    'outcome': {'type': 'string'},
                    'offset': {'type': 'integer', 'minimum': 0, 'maximum': 10000},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                }
            ),
        ),
        (
            'commerce_channel_evidence_get',
            '读取一条通道证据及其全部来源观察；不执行或重试采集',
            schema({'evidence_id': string}, ['evidence_id']),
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
        raise ValueError('channel_invalid_' + name)
    return value.strip()


def _timestamp(value, name):
    if not isinstance(value, str) or not value:
        raise ValueError('channel_invalid_' + name)
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise ValueError('channel_invalid_' + name) from None
    if parsed.tzinfo is None:
        raise ValueError('channel_invalid_' + name)
    return parsed.astimezone(timezone.utc).isoformat()


def _sha(value, name, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value):
        raise ValueError('channel_invalid_' + name)
    return value


def _exact_object(value, keys, name):
    if type(value) is not dict or set(value) != set(keys):
        raise ValueError('channel_invalid_' + name)
    return value


def normalize(observation):
    keys = {
        'operation', 'channel', 'platform', 'account_ref', 'object_type', 'object_id',
        'source_record_id', 'observed_at', 'content_sha256', 'outcome', 'error_code',
        'page', 'rate_limit', 'device',
    }
    if type(observation) is not dict or set(observation) != keys:
        raise ValueError('channel_invalid_observation')
    if observation['operation'] != 'read':
        raise ValueError('channel_action_requires_owning_contract')
    if observation['channel'] not in CHANNELS:
        raise ValueError('channel_invalid_channel')
    if observation['platform'] not in PLATFORMS:
        raise ValueError('channel_invalid_platform')
    if observation['object_type'] not in OBJECT_TYPES:
        raise ValueError('channel_invalid_object_type')
    if observation['outcome'] not in OUTCOMES:
        raise ValueError('channel_invalid_outcome')
    content_sha = _sha(observation['content_sha256'], 'content_sha256')
    if observation['outcome'] in ('ready', 'partial') and content_sha is None:
        raise ValueError('channel_content_sha256_required')
    error = _text(observation['error_code'], 'error_code', 100, False)
    if error is not None and not re.fullmatch('[a-z0-9_]+', error):
        raise ValueError('channel_invalid_error_code')
    page = _exact_object(
        observation['page'],
        {'index', 'size', 'seen', 'next_cursor', 'state'},
        'page',
    )
    for name in ('index', 'size', 'seen'):
        if type(page[name]) is not int or page[name] < 0:
            raise ValueError('channel_invalid_page')
    if not 1 <= page['size'] <= 1000 or page['seen'] > page['size']:
        raise ValueError('channel_invalid_page')
    if page['state'] not in PAGE_STATES:
        raise ValueError('channel_invalid_page')
    cursor = page['next_cursor']
    if cursor is not None and (
        not isinstance(cursor, str) or not 1 <= len(cursor) <= 512 or any(ord(char) < 32 for char in cursor)
    ):
        raise ValueError('channel_invalid_page')
    if page['state'] == 'more' and not cursor:
        raise ValueError('channel_invalid_page')
    if page['state'] == 'complete' and cursor is not None:
        raise ValueError('channel_invalid_page')
    rate = _exact_object(
        observation['rate_limit'],
        {'state', 'remaining', 'reset_at'},
        'rate_limit',
    )
    if rate['state'] not in ('ok', 'limited', 'unknown'):
        raise ValueError('channel_invalid_rate_limit')
    if rate['remaining'] is not None and (type(rate['remaining']) is not int or rate['remaining'] < 0):
        raise ValueError('channel_invalid_rate_limit')
    reset_at = None if rate['reset_at'] is None else _timestamp(rate['reset_at'], 'rate_reset_at')
    if observation['outcome'] == 'rate_limited' and rate['state'] != 'limited':
        raise ValueError('channel_invalid_rate_limit')
    device = None
    if observation['device'] is not None:
        device = _exact_object(
            observation['device'],
            {'device_id', 'lease_id', 'control_indicator', 'business_capture_excludes_indicator'},
            'device',
        )
        device = {
            'device_id': _text(device['device_id'], 'device_id', 160),
            'lease_id': _text(device['lease_id'], 'lease_id', 160),
            'control_indicator': device['control_indicator'],
            'business_capture_excludes_indicator': device['business_capture_excludes_indicator'],
        }
        if device['control_indicator'] not in ('status_icon', 'preview_label_outside_capture'):
            raise ValueError('channel_invalid_device_indicator')
        if device['business_capture_excludes_indicator'] is not True:
            raise ValueError('channel_control_indicator_inside_capture')
    if observation['channel'].startswith('phone_') and device is None:
        raise ValueError('channel_phone_device_lease_required')
    if observation['channel'].startswith('desktop_') and device is not None:
        raise ValueError('channel_desktop_device_not_allowed')
    return {
        'operation': 'read',
        'channel': observation['channel'],
        'platform': observation['platform'],
        'account_ref': _text(observation['account_ref'], 'account_ref', 160),
        'object_type': observation['object_type'],
        'object_id': _text(observation['object_id'], 'object_id', 300),
        'source_record_id': _text(observation['source_record_id'], 'source_record_id', 500),
        'observed_at': _timestamp(observation['observed_at'], 'observed_at'),
        'content_sha256': content_sha,
        'outcome': observation['outcome'],
        'error_code': error,
        'page': {
            'index': page['index'],
            'size': page['size'],
            'seen': page['seen'],
            'next_cursor': cursor,
            'state': page['state'],
        },
        'rate_limit': {
            'state': rate['state'],
            'remaining': rate['remaining'],
            'reset_at': reset_at,
        },
        'device': device,
    }


class ChannelEvidence:
    def __init__(self, core):
        self.core = core
        with core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS channel_evidence('
                'id TEXT PRIMARY KEY,source_key TEXT NOT NULL,version_key TEXT NOT NULL,'
                'platform TEXT NOT NULL,object_type TEXT NOT NULL,object_id TEXT NOT NULL,'
                'content_sha256 TEXT,revision INTEGER NOT NULL,document TEXT NOT NULL,'
                'created REAL NOT NULL,UNIQUE(source_key,version_key))'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS channel_evidence_sightings('
                'id TEXT PRIMARY KEY,evidence_id TEXT NOT NULL,channel TEXT NOT NULL,'
                'account_ref TEXT NOT NULL,observed_at TEXT NOT NULL,page_index INTEGER NOT NULL,'
                'outcome TEXT NOT NULL,document TEXT NOT NULL,created REAL NOT NULL,'
                'UNIQUE(evidence_id,channel,account_ref,observed_at,page_index,outcome))'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS channel_evidence_requests('
                'key TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,evidence_id TEXT NOT NULL)'
            )

    @staticmethod
    def _source_key(value):
        return digest(
            {
                'platform': value['platform'],
                'object_type': value['object_type'],
                'object_id': value['object_id'],
                'source_record_id': value['source_record_id'],
            }
        )

    @staticmethod
    def _version_key(value):
        return digest(
            {
                'content_sha256': value['content_sha256'],
                'outcome': value['outcome'],
                'error_code': value['error_code'],
            }
        )

    def _document(self, row):
        evidence = json.loads(row[0])
        with self.core.db() as db:
            sightings = [
                json.loads(item[0])
                for item in db.execute(
                    'SELECT document FROM channel_evidence_sightings '
                    'WHERE evidence_id=? ORDER BY observed_at,rowid',
                    (evidence['id'],),
                )
            ]
        return {
            **evidence,
            'sightings': sightings,
            'channel_count': len({item['channel'] for item in sightings}),
            'account_count': len({item['account_ref'] for item in sightings}),
            'coverage': {
                'scope': 'selected_observed_records_only',
                'platform_total_claimed': False,
                'query_page_complete': evidence['page']['state'] == 'complete',
                'pagination_state': evidence['page']['state'],
                'outcome': evidence['outcome'],
            },
        }

    def get(self, evidence_id):
        if not isinstance(evidence_id, str) or not re.fullmatch('chev_[a-f0-9]{32}', evidence_id):
            raise ValueError('channel_evidence_not_found')
        with self.core.db() as db:
            row = db.execute('SELECT document FROM channel_evidence WHERE id=?', (evidence_id,)).fetchone()
        if row is None:
            raise ValueError('channel_evidence_not_found')
        return self._document(row)

    def list(self, platform=None, object_type=None, object_id=None, channel=None, outcome=None, offset=0, limit=20):
        if platform is not None and platform not in PLATFORMS:
            raise ValueError('channel_invalid_platform')
        if object_type is not None and object_type not in OBJECT_TYPES:
            raise ValueError('channel_invalid_object_type')
        if channel is not None and channel not in CHANNELS:
            raise ValueError('channel_invalid_channel')
        if outcome is not None and outcome not in OUTCOMES:
            raise ValueError('channel_invalid_outcome')
        if object_id is not None:
            object_id = _text(object_id, 'object_id', 300)
        if type(offset) is not int or not 0 <= offset <= 10000 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('channel_invalid_pagination')
        clauses, params = [], []
        for name, value in (
            ('platform', platform),
            ('object_type', object_type),
            ('object_id', object_id),
        ):
            if value is not None:
                clauses.append(name + '=?')
                params.append(value)
        if channel is not None:
            clauses.append(
                'EXISTS (SELECT 1 FROM channel_evidence_sightings s '
                'WHERE s.evidence_id=channel_evidence.id AND s.channel=?)'
            )
            params.append(channel)
        if outcome is not None:
            clauses.append("json_extract(document,'$.outcome')=?")
            params.append(outcome)
        where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
        with self.core.db() as db:
            rows = db.execute(
                'SELECT document FROM channel_evidence' + where + ' ORDER BY created DESC,rowid DESC LIMIT ? OFFSET ?',
                (*params, limit + 1, offset),
            ).fetchall()
        items = [self._document(row) for row in rows[:limit]]
        return {
            'items': items,
            'offset': offset,
            'next_offset': offset + limit if len(rows) > limit else None,
            'coverage': {
                'scope': 'selected_observations_only',
                'platform_total_claimed': False,
                'deduplication': 'same_platform_object_source_and_content_share_one_evidence',
            },
        }

    def record(self, observation, idempotency_key):
        if (
            not isinstance(idempotency_key, str)
            or not idempotency_key
            or len(idempotency_key) > 160
            or any(ord(char) < 32 for char in idempotency_key)
        ):
            raise ValueError('channel_invalid_idempotency_key')
        value = normalize(observation)
        fingerprint = digest(value)
        source_key = self._source_key(value)
        version_key = self._version_key(value)
        with self.core.atomic() as db:
            previous_request = db.execute(
                'SELECT fingerprint,evidence_id FROM channel_evidence_requests WHERE key=?',
                (idempotency_key,),
            ).fetchone()
            if previous_request:
                if previous_request[0] != fingerprint:
                    raise ValueError('channel_idempotency_conflict')
                row = db.execute(
                    'SELECT document FROM channel_evidence WHERE id=?',
                    (previous_request[1],),
                ).fetchone()
                return {**self._document(row), 'duplicate': True, 'replayed': True}
            row = db.execute(
                'SELECT document FROM channel_evidence WHERE source_key=? AND version_key=?',
                (source_key, version_key),
            ).fetchone()
            if row:
                evidence = json.loads(row[0])
                evidence_id = evidence['id']
                deduplicated = True
            else:
                latest = db.execute(
                    'SELECT document FROM channel_evidence WHERE source_key=? ORDER BY revision DESC LIMIT 1',
                    (source_key,),
                ).fetchone()
                previous = json.loads(latest[0]) if latest else None
                evidence_id = 'chev_' + uuid.uuid4().hex
                evidence = {
                    'id': evidence_id,
                    'schema': 'commerce-channel-evidence-v1',
                    'source_key': source_key,
                    'platform': value['platform'],
                    'object_type': value['object_type'],
                    'object_id': value['object_id'],
                    'source_record_id': value['source_record_id'],
                    'content_sha256': value['content_sha256'],
                    'outcome': value['outcome'],
                    'error_code': value['error_code'],
                    'page': value['page'],
                    'rate_limit': value['rate_limit'],
                    'revision': previous['revision'] + 1 if previous else 1,
                    'supersedes': previous['id'] if previous else None,
                    'created_at': datetime.now(timezone.utc).isoformat(),
                }
                db.execute(
                    'INSERT INTO channel_evidence VALUES (?,?,?,?,?,?,?,?,?,?)',
                    (
                        evidence_id,
                        source_key,
                        version_key,
                        value['platform'],
                        value['object_type'],
                        value['object_id'],
                        value['content_sha256'],
                        evidence['revision'],
                        canonical(evidence),
                        time.time(),
                    ),
                )
                deduplicated = False
            sighting = {
                'id': 'chs_' + uuid.uuid4().hex,
                'channel': value['channel'],
                'account_ref': value['account_ref'],
                'observed_at': value['observed_at'],
                'page': value['page'],
                'outcome': value['outcome'],
                'error_code': value['error_code'],
                'rate_limit': value['rate_limit'],
                'device': value['device'],
            }
            db.execute(
                'INSERT OR IGNORE INTO channel_evidence_sightings VALUES (?,?,?,?,?,?,?,?,?)',
                (
                    sighting['id'],
                    evidence_id,
                    sighting['channel'],
                    sighting['account_ref'],
                    sighting['observed_at'],
                    sighting['page']['index'],
                    sighting['outcome'],
                    canonical(sighting),
                    time.time(),
                ),
            )
            db.execute(
                'INSERT INTO channel_evidence_requests VALUES (?,?,?)',
                (idempotency_key, fingerprint, evidence_id),
            )
            row = db.execute('SELECT document FROM channel_evidence WHERE id=?', (evidence_id,)).fetchone()
            return {**self._document(row), 'duplicate': deduplicated, 'replayed': False}

    def invoke(self, name, args):
        method = {
            'commerce_channel_evidence_record': self.record,
            'commerce_channel_evidence_list': self.list,
            'commerce_channel_evidence_get': self.get,
        }.get(name)
        if method is None:
            raise ValueError('unknown_tool')
        if type(args) is not dict:
            raise ValueError('channel_invalid_arguments')
        try:
            return method(**args)
        except TypeError:
            raise ValueError('channel_invalid_arguments') from None
