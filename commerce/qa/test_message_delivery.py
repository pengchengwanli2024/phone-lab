"""Reviewed support draft delivery manifests and operator-recorded receipts."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from business_workflows.store import encoded
from order_support import OrderSupport
from service import Commerce


class MessageDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.tmp.name)
        self.support = OrderSupport(self.app)
        self.counter = 0
        scope = {
            'platform': 'ozon',
            'store_ref': 'synthetic-store',
            'market': 'RU',
        }
        preview = self.app.order_imports.preview(
            'orders.csv',
            'order_id,line_id,sku,order_date,quantity,unit_price,currency\n'
            'SYN-1,1,SYN-A,2026-11-01,2,12.50,CNY\n',
            scope,
            True,
            {
                key: key
                for key in (
                    'order_id',
                    'line_id',
                    'sku',
                    'order_date',
                    'quantity',
                    'unit_price',
                    'currency',
                )
            },
            'order-preview',
        )
        self.batch = self.app.order_imports.confirm(
            preview['id'],
            preview['sha256'],
            True,
            'order-confirm',
        )
        self.prepared = self.support.prepare(
            demo=True,
            platform='ozon',
            store_id='synthetic-store',
            market='RU',
            order_id='SYN-1:1',
            import_batch_id=self.batch['id'],
        )
        conversation = self.source('conversation', 'conversation')
        facts = self.source('support', 'facts')
        self.draft = self.support.draft(
            context=self.prepared['context'],
            source_refs=[conversation, facts],
            content={
                'fields': {
                    'conversation_ref': 'SYN-1',
                    'reply': '合成买家回复，等待外部渠道人工发送。',
                    'policy_ref': 'synthetic-policy',
                },
                'citations': {
                    'policy_ref': {
                        'source_id': facts['id'],
                        'key': 'policy_ref',
                    }
                },
            },
            idempotency_key='support-draft',
        )
        self.review_receipt = self.support.review(
            draft_id=self.draft['id'],
            expected_sha256=self.draft['draft']['draft_sha256'],
            decision='reviewed',
            confirmed=True,
            idempotency_key='support-review',
        )

    def tearDown(self):
        self.app.autonomy.stop()
        self.app.agent_runtime.stop()
        self.tmp.cleanup()

    def key(self, name):
        self.counter += 1
        return name + '-' + str(self.counter)

    def source(self, kind, key):
        document = self.app.business.template(kind)['document']
        document.update(
            scope={
                'platform': 'ozon',
                'store_ref': 'synthetic-store',
                'subject_ref': 'SYN-1',
            },
            synthetic=True,
        )
        if kind != 'conversation':
            document['records'] = [
                {'key': 'order_ref', 'value': 'SYN-1'},
                {'key': 'market', 'value': 'RU'},
                {'key': 'policy_ref', 'value': 'synthetic-policy'},
            ]
        result = self.app.business.import_source(document, key)
        return {
            'id': result['source_id'],
            'version': result['version'],
            'sha256': result['sha256'],
        }

    def prepare(self, **changes):
        body = {
            'draft_id': self.draft['id'],
            'expected_draft_sha256': self.draft['draft']['draft_sha256'],
            'channel': 'feishu',
            'recipient_ref': 'chat.synthetic-001',
            'idempotency_key': self.key('delivery'),
            'confirmed': True,
        }
        body.update(changes)
        return self.app.invoke(
            'commerce_message_delivery_prepare',
            body,
            'test',
        )

    def record(self, delivery, **changes):
        body = {
            'delivery_id': delivery['id'],
            'expected_sha256': delivery['sha256'],
            'outcome': 'sent',
            'observed_at': '2026-11-29T15:00:00+08:00',
            'external_id': 'external-message-1',
            'evidence_ref': 'synthetic-channel-receipt',
            'idempotency_key': self.key('receipt'),
            'confirmed': True,
        }
        body.update(changes)
        return self.app.invoke(
            'commerce_message_delivery_record_receipt',
            body,
            'test',
        )

    def test_only_reviewed_current_draft_can_be_prepared_and_no_channel_is_called(self):
        with self.assertRaisesRegex(ValueError, 'explicit_confirmation'):
            self.prepare(confirmed=False)
        with self.assertRaisesRegex(ValueError, 'invalid_channel'):
            self.prepare(channel='email')
        delivery = self.prepare()
        self.assertEqual(delivery['status'], 'ready_for_external_send')
        self.assertEqual(delivery['channel_name'], '飞书')
        self.assertEqual(delivery['message_sha256'], __import__(
            'business_workflows.store', fromlist=['digest']
        ).digest(delivery['message']))
        self.assertFalse(delivery['delivery_verified'])
        self.assertFalse(delivery['external_execution_allowed'])
        self.assertEqual(delivery['external_transport'], 'not_called')
        self.assertEqual(delivery['order_context'], self.prepared['context'])

    def test_operator_receipt_is_explicit_and_not_an_independent_delivery_claim(self):
        delivery = self.prepare()
        with self.assertRaisesRegex(ValueError, 'invalid_external_id'):
            self.record(delivery, external_id='')
        sent = self.record(delivery)
        self.assertEqual(sent['status'], 'sent')
        self.assertEqual(sent['receipts'][-1]['outcome'], 'sent')
        self.assertEqual(
            sent['receipts'][-1]['evidence_ref'],
            'synthetic-channel-receipt',
        )
        self.assertFalse(sent['receipts'][-1]['delivery_verified'])
        unknown = self.record(
            sent,
            outcome='unknown',
            external_id='',
            evidence_ref='synthetic-query-without-response',
        )
        self.assertEqual(unknown['status'], 'unknown')
        self.assertFalse(unknown['delivery_verified'])
        items = self.app.invoke(
            'commerce_message_delivery_list',
            {'limit': 10},
            'test',
        )['items']
        self.assertEqual(
            [item['id'] for item in items],
            [delivery['id']],
        )

    def test_exact_idempotency_prevents_duplicate_manifest_or_receipt(self):
        first = self.prepare(idempotency_key='delivery-stable')
        again = self.prepare(idempotency_key='delivery-stable')
        self.assertEqual(first['id'], again['id'])
        with self.assertRaisesRegex(ValueError, 'idempotency_conflict'):
            self.prepare(
                idempotency_key='delivery-stable',
                recipient_ref='chat.different',
            )
        sent = self.record(first, idempotency_key='receipt-stable')
        repeated = self.record(first, idempotency_key='receipt-stable')
        self.assertEqual(sent['sha256'], repeated['sha256'])

    def test_changed_order_or_draft_version_rejects_preparation(self):
        with self.assertRaisesRegex(ValueError, 'draft_changed'):
            self.prepare(expected_draft_sha256='0' * 64)
        with self.app.core.db() as db:
            row = db.execute(
                'SELECT scope_key,line_key,document FROM order_import_lines '
                'WHERE batch_id=?',
                (self.batch['id'],),
            ).fetchone()
            record = __import__('json').loads(row[2])
            record['quantity'] = 9
            db.execute(
                'UPDATE order_import_lines SET document=? '
                'WHERE scope_key=? AND line_key=?',
                (encoded(record), row[0], row[1]),
            )
        with self.assertRaisesRegex(ValueError, 'not_current'):
            self.prepare()

    def test_tools_have_expected_registration_and_read_only_boundary(self):
        import mcp_server
        from service import TOOLS
        names = {item[0] for item in TOOLS}
        for name in (
            'commerce_message_delivery_prepare',
            'commerce_message_delivery_record_receipt',
            'commerce_message_delivery_get',
            'commerce_message_delivery_list',
        ):
            self.assertIn(name, names)
        self.assertIn('commerce_message_delivery_get', mcp_server.CONTROL_READ_ONLY)
        self.assertIn('commerce_message_delivery_list', mcp_server.CONTROL_READ_ONLY)
        self.assertNotIn(
            'commerce_message_delivery_prepare',
            mcp_server.CONTROL_READ_ONLY,
        )
        self.assertNotIn(
            'commerce_message_delivery_record_receipt',
            mcp_server.CONTROL_READ_ONLY,
        )


if __name__ == '__main__':
    unittest.main()
