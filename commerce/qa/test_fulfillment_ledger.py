"""Persistent local fulfillment evidence from dispatch through delivery."""
from pathlib import Path
import tempfile
import unittest

import sys
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from service import Commerce, TOOLS


class FulfillmentLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.temp.name)

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.temp.cleanup()

    def data(self, **changes):
        value = {
            'platform': 'ozon',
            'store_id': 'ozon-demo',
            'market': 'RU',
            'warehouse': 'Synthetic warehouse',
            'sku': 'SYNTHETIC-A',
            'shipment_ref': 'SYNTHETIC-SHIP-1',
            'carrier_ref': 'Synthetic carrier',
            'tracking_ref': 'SYNTHETIC-TRACK-1',
            'expected_quantity': 100,
            'shipped_date': '2025-01-01',
            'as_of': '2025-01-20',
            'events': [
                {'event_type': 'RECEIVED', 'quantity': 90, 'event_date': '2025-01-12', 'source': 'synthetic receipt'},
            ],
            'claims': [],
            'milestones': [
                {'type': 'dispatched', 'event_date': '2025-01-01', 'source_ref': 'synthetic dispatch'},
                {'type': 'picked_up', 'event_date': '2025-01-02', 'source_ref': 'synthetic pickup'},
                {'type': 'in_transit', 'event_date': '2025-01-03', 'source_ref': 'synthetic tracking'},
            ],
            'source_ref': 'synthetic fulfillment evidence',
            'synthetic': True,
        }
        value.update(changes)
        return value

    def save(self, data=None, **changes):
        body = {
            'data': data or self.data(),
            'confirmed': True,
            'idempotency_key': 'save-1',
            **changes,
        }
        return self.app.invoke('commerce_fulfillment_save', body, 'test')

    def test_save_list_get_and_idempotency_preserve_local_scope(self):
        saved = self.save()
        self.assertEqual(saved['revision'], 1)
        self.assertEqual(saved['state'], 'in_transit')
        self.assertEqual(saved['reconciliation']['pending_variance'], 10)
        self.assertFalse(saved['external_execution_allowed'])
        replay = self.save()
        self.assertEqual(replay['id'], saved['id'])
        self.assertEqual(replay['revision'], 1)
        listed = self.app.invoke('commerce_fulfillment_list', {'scope': {'platform': 'ozon', 'synthetic': True}}, 'test')
        self.assertEqual([item['id'] for item in listed['items']], [saved['id']])
        fetched = self.app.invoke('commerce_fulfillment_get', {'record_id': saved['id']}, 'test')
        self.assertEqual(fetched['document_sha256'], saved['document_sha256'])
        with self.assertRaisesRegex(ValueError, 'record_exists'):
            self.save(idempotency_key='save-duplicate')
        with self.assertRaisesRegex(ValueError, 'idempotency_conflict'):
            self.save(self.data(tracking_ref='DIFFERENT-TRACK'))

    def test_update_checks_revision_identity_and_milestone_order(self):
        saved = self.save()
        updated = self.save(
            self.data(
                as_of='2025-01-25',
                milestones=[
                    {'type': 'dispatched', 'event_date': '2025-01-01', 'source_ref': 'synthetic dispatch'},
                    {'type': 'delivered', 'event_date': '2025-01-20', 'source_ref': 'synthetic delivery'},
                    {'type': 'picked_up', 'event_date': '2025-01-02', 'source_ref': 'synthetic pickup'},
                ],
            ),
            record_id=saved['id'],
            expected_revision=1,
            idempotency_key='update-1',
        )
        self.assertEqual(updated['revision'], 2)
        self.assertEqual(updated['state'], 'delivered')
        self.assertEqual([row['type'] for row in updated['milestones']], ['dispatched', 'picked_up', 'delivered'])
        with self.assertRaisesRegex(ValueError, 'revision_conflict'):
            self.save(
                self.data(as_of='2025-01-25'),
                record_id=saved['id'],
                expected_revision=1,
                idempotency_key='update-stale',
            )
        with self.assertRaisesRegex(ValueError, 'identity_changed'):
            self.save(
                self.data(shipment_ref='DIFFERENT-SHIP'),
                record_id=saved['id'],
                expected_revision=2,
                idempotency_key='update-identity',
            )

    def test_exception_and_return_take_precedence_and_invalid_input_stops(self):
        saved = self.save()
        exception = self.save(
            self.data(milestones=[
                {'type': 'dispatched', 'event_date': '2025-01-01', 'source_ref': 'dispatch'},
                {'type': 'delivered', 'event_date': '2025-01-10', 'source_ref': 'delivery'},
                {'type': 'exception', 'event_date': '2025-01-12', 'source_ref': 'carrier exception'},
            ]),
            record_id=saved['id'], expected_revision=1, idempotency_key='exception',
        )
        self.assertEqual(exception['state'], 'exception')
        returned = self.save(
            self.data(milestones=[
                {'type': 'dispatched', 'event_date': '2025-01-01', 'source_ref': 'dispatch'},
                {'type': 'returned', 'event_date': '2025-01-15', 'source_ref': 'return receipt'},
            ]),
            record_id=saved['id'], expected_revision=2, idempotency_key='returned',
        )
        self.assertEqual(returned['state'], 'returned')
        with self.assertRaisesRegex(ValueError, 'milestone_date'):
            self.save(self.data(milestones=[
                {'type': 'delivered', 'event_date': '2024-12-01', 'source_ref': 'bad date'},
            ]), idempotency_key='bad-date')
        partial = self.save(self.data(shipment_ref='SYNTHETIC-PARTIAL', tracking_ref=''), idempotency_key='missing-tracking')
        self.assertIn('missing_tracking_ref', partial['evidence_gaps'])
        with self.assertRaisesRegex(ValueError, 'confirmation_required'):
            self.save(confirmed=False, idempotency_key='no-confirm')

    def test_later_delivery_resolves_exception_and_reads_back_both_milestones(self):
        exception = {'type': 'exception', 'event_date': '2025-01-11', 'source_ref': 'synthetic exception'}
        delivery = {'type': 'delivered', 'event_date': '2025-01-16', 'source_ref': 'synthetic delivery'}
        saved = self.save(self.data(milestones=[exception]))
        self.assertEqual(saved['state'], 'exception')

        args = {'record_id': saved['id'], 'expected_revision': 1, 'idempotency_key': 'resolved-exception'}
        data = self.data(milestones=[delivery, exception])
        updated = self.save(data, **args)
        self.assertEqual(updated['state'], 'delivered')
        self.assertEqual(updated['latest_milestone']['source_ref'], delivery['source_ref'])
        self.assertEqual([milestone['type'] for milestone in updated['milestones']], ['exception', 'delivered'])
        self.assertEqual(self.save(data, **args), updated)
        self.assertEqual(self.app.invoke('commerce_fulfillment_get', {'record_id': saved['id']}, 'test'), updated)

    def test_same_day_exception_and_later_transit_remain_open_without_later_outcome(self):
        date = '2025-01-11'
        saved = self.save(self.data(milestones=[
            {'type': 'exception', 'event_date': date, 'source_ref': 'synthetic exception'},
            {'type': 'delivered', 'event_date': date, 'source_ref': 'synthetic undated delivery time'},
            {'type': 'in_transit', 'event_date': '2025-01-12', 'source_ref': 'synthetic transit'},
        ]))
        self.assertEqual(saved['state'], 'exception')
        self.assertEqual(saved['latest_milestone']['type'], 'in_transit')

    def test_same_shipment_can_exist_in_both_modes_without_cross_mode_updates(self):
        example = self.save()
        current = self.save(self.data(synthetic=False), idempotency_key='save-current')
        self.assertNotEqual(current['id'], example['id'])
        self.assertNotEqual(current['identity_sha256'], example['identity_sha256'])
        for record in (example, current):
            mode = record['scope']['synthetic']
            listed = self.app.invoke('commerce_fulfillment_list', {'scope': {'synthetic': mode}}, 'test')
            self.assertEqual([item['id'] for item in listed['items']], [record['id']])
            with self.assertRaisesRegex(ValueError, 'fulfillment_not_found'):
                self.app.fulfillment.get(record['id'], synthetic=not mode)
            with self.assertRaisesRegex(ValueError, 'fulfillment_identity_changed'):
                self.save(self.data(synthetic=not mode), record_id=record['id'],
                          expected_revision=1, idempotency_key='change-mode')
            self.assertEqual(self.app.fulfillment.get(record['id'], synthetic=mode), record)

    def test_original_exception_revision_can_be_read_after_delivery(self):
        original = self.save(self.data(milestones=[
            {'type': 'exception', 'event_date': '2025-01-12', 'source_ref': 'original exception receipt'},
        ]))
        updated = self.save(self.data(milestones=[
            {'type': 'delivered', 'event_date': '2025-01-18', 'source_ref': 'new delivery receipt'},
        ]), record_id=original['id'], expected_revision=1, idempotency_key='review-delivery')
        self.assertEqual(updated['state'], 'delivered')
        archived = self.app.invoke('commerce_fulfillment_get', {
            'record_id': original['id'], 'revision': 1, 'synthetic': True,
        }, 'test')
        self.assertEqual(archived, original)
        for revision in (3, 2**80):
            with self.assertRaisesRegex(ValueError, 'fulfillment_revision_not_found'):
                self.app.fulfillment.get(original['id'], revision=revision)

    def test_legacy_identity_keeps_original_receipts_and_allows_a_separate_mode(self):
        from fulfillment_ledger import digest

        original = self.save()
        data = self.data()
        legacy_identity = digest({key: data[key] for key in (
            'platform', 'store_id', 'market', 'warehouse', 'shipment_ref', 'sku',
        )})
        with self.app.core.db() as db:
            db.execute('UPDATE fulfillment_shipments SET identity=? WHERE id=?', (legacy_identity, original['id']))
            db.execute("UPDATE fulfillment_commands SET response=json_set(response,'$.identity_sha256',?) WHERE key='save-1'",
                       (legacy_identity,))
        with self.assertRaisesRegex(ValueError, 'fulfillment_record_exists'):
            self.save(idempotency_key='legacy-duplicate')
        current = self.save(self.data(synthetic=False), idempotency_key='legacy-other-mode')
        self.assertNotEqual(current['id'], original['id'])
        saved = self.save(self.data(tracking_ref='UPDATED-TRACK'), record_id=original['id'],
                          expected_revision=1, idempotency_key='legacy-update')
        self.assertEqual(saved['revision'], 2)
        self.assertEqual(saved['identity_sha256'], legacy_identity)
        archived = self.app.fulfillment.get(original['id'], revision=1, synthetic=True)
        self.assertEqual(archived, {**original, 'identity_sha256': legacy_identity})

    def test_tools_are_registered_and_reads_are_annotated_elsewhere(self):
        names = {row[0] for row in TOOLS}
        for name in ('commerce_fulfillment_list', 'commerce_fulfillment_get', 'commerce_fulfillment_save'):
            self.assertIn(name, names)


if __name__ == '__main__':
    unittest.main()
