"""Exact reviewed-draft delivery manifests and operator-recorded receipts.

No provider transport is called. A manifest means the exact local reply is
ready for an authorized external sender. A sent receipt means an operator
recorded an external result; it is not an independent delivery verification.
"""
from copy import deepcopy
from datetime import datetime
import json
import re
import time
import uuid

from business_workflows.store import digest, encoded, text
from channel_connections import CATALOG

READ_ONLY = {'commerce_message_delivery_get', 'commerce_message_delivery_list'}
CHANNELS = {row[0]: row[1] for row in CATALOG}
REFERENCE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:@/-]{0,199}')


def _observed(value):
    if not isinstance(value, str):
        raise ValueError('message_delivery_invalid_observed_at')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError('message_delivery_invalid_observed_at') from None
    return value


class MessageDelivery:
    def __init__(self, service):
        self.service, self.core = service, service.core
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS message_delivery_attempts('
                'id TEXT PRIMARY KEY,document TEXT NOT NULL,revision INTEGER NOT NULL,'
                'created REAL NOT NULL,updated REAL NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS message_delivery_requests('
                'key TEXT PRIMARY KEY,sha256 TEXT NOT NULL,attempt_id TEXT NOT NULL)'
            )

    def _once(self, db, key, body, make):
        text(key)
        fingerprint = digest(body)
        old = db.execute(
            'SELECT sha256,attempt_id FROM message_delivery_requests WHERE key=?',
            (key,),
        ).fetchone()
        if old:
            if old[0] != fingerprint:
                raise ValueError('message_delivery_idempotency_conflict')
            return old[1]
        ident = make()
        db.execute(
            'INSERT INTO message_delivery_requests VALUES (?,?,?)',
            (key, fingerprint, ident),
        )
        return ident

    def _load(self, ident):
        text(ident)
        with self.core.db() as db:
            row = db.execute(
                'SELECT id,document,revision,created,updated '
                'FROM message_delivery_attempts WHERE id=?',
                (ident,),
            ).fetchone()
        if row is None:
            raise ValueError('message_delivery_not_found')
        document = json.loads(row[1])
        return row, {
            **document,
            'id': row[0],
            'sha256': digest({
                'document': document,
                'revision': row[2],
            }),
            'revision': row[2],
            'created_at': row[3],
            'updated_at': row[4],
            'external_transport': 'not_called',
            'external_execution_allowed': False,
        }

    def _draft(self, draft_id, expected_sha256):
        draft = self.service.business.get(draft_id)
        if draft['draft']['kind'] != 'support':
            raise ValueError('message_delivery_support_draft_required')
        if draft['draft']['draft_sha256'] != expected_sha256:
            raise ValueError('message_delivery_draft_changed')
        draft = self.service.order_support.decorate(draft)
        context = draft.get('order_context')
        if (
            not context
            or context.get('status') != 'current'
            or not draft.get('preflight', {}).get('ready_for_local_review')
        ):
            raise ValueError('message_delivery_draft_not_current')
        if draft.get('status') != 'local_review_recorded':
            raise ValueError('message_delivery_local_review_required')
        fields = draft['draft'].get('content', {}).get('fields', {})
        reply = fields.get('reply')
        if not isinstance(reply, str) or not reply.strip() or len(reply) > 12000:
            raise ValueError('message_delivery_reply_required')
        return draft, context['context'], reply.strip()

    def prepare(
        self,
        draft_id,
        expected_draft_sha256,
        channel,
        recipient_ref,
        idempotency_key,
        confirmed,
    ):
        if confirmed is not True:
            raise ValueError('message_delivery_explicit_confirmation_required')
        if channel not in CHANNELS:
            raise ValueError('message_delivery_invalid_channel')
        if not isinstance(recipient_ref, str) or not REFERENCE.fullmatch(recipient_ref):
            raise ValueError('message_delivery_invalid_recipient_ref')
        body = {
            'action': 'prepare',
            'draft_id': draft_id,
            'draft_sha256': expected_draft_sha256,
            'channel': channel,
            'recipient_ref': recipient_ref,
        }
        with self.core.atomic() as db:
            def make():
                draft, context, reply = self._draft(
                    draft_id,
                    expected_draft_sha256,
                )
                ident = 'delivery_' + uuid.uuid4().hex
                now = time.time()
                document = {
                    'schema': 'commerce-message-delivery-v1',
                    'status': 'ready_for_external_send',
                    'draft_id': draft_id,
                    'draft_sha256': expected_draft_sha256,
                    'order_context': context,
                    'channel': channel,
                    'channel_name': CHANNELS[channel],
                    'recipient_ref': recipient_ref,
                    'message': reply,
                    'message_sha256': digest(reply),
                    'receipts': [],
                    'delivery_verified': False,
                    'external_transport': 'not_called',
                    'external_execution_allowed': False,
                }
                db.execute(
                    'INSERT INTO message_delivery_attempts VALUES (?,?,?,?,?)',
                    (ident, encoded(document), 1, now, now),
                )
                return ident
            ident = self._once(db, idempotency_key, body, make)
        return self._load(ident)[1]

    def record_receipt(
        self,
        delivery_id,
        expected_sha256,
        outcome,
        observed_at,
        external_id,
        evidence_ref,
        idempotency_key,
        confirmed,
    ):
        if confirmed is not True:
            raise ValueError('message_delivery_explicit_confirmation_required')
        if outcome not in ('sent', 'rejected', 'unknown'):
            raise ValueError('message_delivery_invalid_outcome')
        _observed(observed_at)
        for value, code in (
            (external_id, 'message_delivery_invalid_external_id'),
            (evidence_ref, 'message_delivery_invalid_evidence_ref'),
        ):
            if not isinstance(value, str) or len(value) > 500 or any(ord(char) < 32 for char in value):
                raise ValueError(code)
            if outcome == 'sent' and not value:
                raise ValueError(code)
        body = {
            'action': 'receipt',
            'delivery_id': delivery_id,
            'sha256': expected_sha256,
            'outcome': outcome,
            'observed_at': observed_at,
            'external_id': external_id,
            'evidence_ref': evidence_ref,
        }
        with self.core.atomic() as db:
            def make():
                row, shown = self._load(delivery_id)
                if shown['sha256'] != expected_sha256:
                    raise ValueError('message_delivery_changed')
                if shown['status'] not in (
                    'ready_for_external_send',
                    'sent',
                    'rejected',
                    'unknown',
                ):
                    raise ValueError('message_delivery_invalid_state')
                receipt = {
                    'outcome': outcome,
                    'observed_at': observed_at,
                    'external_id': external_id,
                    'evidence_ref': evidence_ref,
                    'recorded_at': time.time(),
                    'recorded_by': 'local_operator',
                    'delivery_verified': False,
                }
                document = deepcopy(json.loads(row[1]))
                if any(
                    item['outcome'] == outcome
                    and item['external_id'] == external_id
                    and item['evidence_ref'] == evidence_ref
                    for item in document['receipts']
                ):
                    return delivery_id
                document['receipts'].append(receipt)
                document['status'] = outcome
                document['delivery_verified'] = False
                db.execute(
                    'UPDATE message_delivery_attempts '
                    'SET document=?,revision=revision+1,updated=? WHERE id=?',
                    (encoded(document), time.time(), delivery_id),
                )
                return delivery_id
            ident = self._once(db, idempotency_key, body, make)
        return self._load(ident)[1]

    def get(self, delivery_id):
        return self._load(delivery_id)[1]

    def listing(self, limit=50):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('message_delivery_invalid_limit')
        with self.core.db() as db:
            ids = [
                row[0]
                for row in db.execute(
                    'SELECT id FROM message_delivery_attempts '
                    'ORDER BY updated DESC LIMIT ?',
                    (limit,),
                )
            ]
        return {
            'items': [self._load(ident)[1] for ident in ids],
            'external_transport': 'not_called',
            'notice': '仅准备外部发送并登记人工回执；系统未调用官方渠道。',
        }

    def invoke(self, name, args):
        action = name.removeprefix('commerce_message_delivery_')
        return {
            'prepare': self.prepare,
            'record_receipt': self.record_receipt,
            'get': self.get,
            'list': self.listing,
        }[action](**args)


def definitions(schema, string):
    return [
        (
            'commerce_message_delivery_prepare',
            '将已本地审阅的准确客服草稿准备为外部发送清单；不调用官方渠道或发送消息',
            schema(
                {
                    'draft_id': string,
                    'expected_draft_sha256': {
                        'type': 'string',
                        'pattern': '^[a-f0-9]{64}$',
                    },
                    'channel': {
                        'type': 'string',
                        'enum': list(CHANNELS),
                    },
                    'recipient_ref': {
                        'type': 'string',
                        'minLength': 1,
                        'maxLength': 200,
                    },
                    'idempotency_key': string,
                    'confirmed': {'type': 'boolean'},
                },
                [
                    'draft_id',
                    'expected_draft_sha256',
                    'channel',
                    'recipient_ref',
                    'idempotency_key',
                    'confirmed',
                ],
            ),
        ),
        (
            'commerce_message_delivery_record_receipt',
            '记录外部发送后的已发送、已拒绝或结果未知回执；不发送消息或认定独立送达',
            schema(
                {
                    'delivery_id': string,
                    'expected_sha256': {
                        'type': 'string',
                        'pattern': '^[a-f0-9]{64}$',
                    },
                    'outcome': {
                        'type': 'string',
                        'enum': ['sent', 'rejected', 'unknown'],
                    },
                    'observed_at': string,
                    'external_id': {'type': 'string', 'maxLength': 500},
                    'evidence_ref': {'type': 'string', 'maxLength': 500},
                    'idempotency_key': string,
                    'confirmed': {'type': 'boolean'},
                },
                [
                    'delivery_id',
                    'expected_sha256',
                    'outcome',
                    'observed_at',
                    'external_id',
                    'evidence_ref',
                    'idempotency_key',
                    'confirmed',
                ],
            ),
        ),
        (
            'commerce_message_delivery_get',
            '读取准确发送清单及人工登记回执；不证明渠道独立送达',
            schema({'delivery_id': string}, ['delivery_id']),
        ),
        (
            'commerce_message_delivery_list',
            '读取最近客服发送准备与人工回执；不发送消息',
            schema({'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}}),
        ),
    ]
