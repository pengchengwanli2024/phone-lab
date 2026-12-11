"""Explicit candidate-to-inventory identity mapping and source invalidation."""
from pathlib import Path
import json
import sys
import tempfile
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from service import Commerce, TOOLS


class ProductIdentityMappingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.temp.name)
        self.source = 'a' * 32
        self.target = 'b' * 32
        self.second = 'c' * 32
        self.other_store = 'd' * 32
        self.candidate_scope = {
            'platform': 'ozon', 'market': 'RU', 'fulfillment': [], 'product_id': None,
            'row_key': 'research:source', 'sku': None, 'inventory_type': 'candidate',
            'origin': 'research_candidate_not_inventory', 'label': 'Synthetic candidate',
            'source_ref': 'https://example.org/source', 'research_task_id': 'research-1',
            'synthetic': True,
        }
        self.inventory_scope = {
            'platform': 'ozon', 'market': 'RU', 'fulfillment': ['FBS'], 'product_id': '9001',
            'row_key': 'sku-b', 'sku': 'SELLER-SKU-B', 'inventory_type': 'fbs',
            'origin': 'inventory_scope_not_independently_verified', 'label': 'Synthetic inventory B',
            'synthetic': True,
        }
        self.second_scope = {
            **self.inventory_scope, 'product_id': '9002', 'row_key': 'sku-c',
            'sku': 'SELLER-SKU-C', 'label': 'Synthetic inventory C',
        }
        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO org_cases VALUES (?,?,?,?,?,?)',
                (self.source, '', 'research:source', json.dumps(self.candidate_scope), None, '2025-01-01T00:00:00Z'),
            )
            db.execute(
                'INSERT INTO org_cases VALUES (?,?,?,?,?,?)',
                (self.target, 'synthetic-connection', 'sku-b', json.dumps(self.inventory_scope), 'RUB', '2025-01-02T00:00:00Z'),
            )
            db.execute(
                'INSERT INTO org_cases VALUES (?,?,?,?,?,?)',
                (self.second, 'synthetic-connection', 'sku-c', json.dumps(self.second_scope), 'RUB', '2025-01-03T00:00:00Z'),
            )
            db.execute(
                'INSERT INTO org_cases VALUES (?,?,?,?,?,?)',
                (self.other_store, 'other-connection', 'sku-d',
                 json.dumps({**self.inventory_scope, 'product_id': '9004', 'sku': 'SELLER-SKU-D'}),
                 'RUB', '2025-01-04T00:00:00Z'),
            )

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.temp.cleanup()

    def save(self, target=None, **changes):
        body = {
            'source_case_id': self.source,
            'target_case_id': target or self.target,
            'variant_spec': 'Synthetic blue / 30 cm',
            'evidence_ref': 'synthetic seller product evidence',
            'confirmed': True,
            'expected_revision': 0,
            'idempotency_key': 'identity-save-1',
        }
        body.update(changes)
        return self.app.invoke('commerce_product_identity_save', body, 'test')

    def test_targets_save_readback_and_idempotency(self):
        targets = self.app.invoke('commerce_product_identity_targets', {'source_case_id': self.source}, 'test')
        self.assertEqual({row['case_id'] for row in targets['items']}, {self.target, self.second, self.other_store})
        self.assertEqual({row['store_ref'] for row in targets['items']}, {'synthetic-connection', 'other-connection'})
        saved = self.save()
        self.assertEqual(saved['status'], 'active')
        self.assertEqual(saved['target_sku'], 'SELLER-SKU-B')
        self.assertEqual(saved['variant_spec'], 'Synthetic blue / 30 cm')
        self.assertFalse(saved['external_execution_allowed'])
        replay = self.save()
        self.assertEqual(replay['revision'], saved['revision'])
        fetched = self.app.invoke('commerce_product_identity_get', {'source_case_id': self.source}, 'test')
        listed = self.app.invoke('commerce_product_identity_list', {'limit': 10}, 'test')
        self.assertEqual(fetched['id'], saved['id'])
        self.assertEqual([row['id'] for row in listed['items']], [saved['id']])
        with self.assertRaisesRegex(ValueError, 'idempotency_conflict'):
            self.save(variant_spec='Different spec')

    def test_mapping_changes_workspace_source_and_supports_revision_and_withdraw(self):
        before = self.app.product_workspace.sources(self.source)[3]
        first = self.save()
        after_first = self.app.product_workspace.sources(self.source)[3]
        self.assertNotEqual(before, after_first)
        second = self.save(
            self.second,
            expected_revision=first['revision'],
            idempotency_key='identity-save-2',
            variant_spec='Synthetic green / 40 cm',
        )
        after_second = self.app.product_workspace.sources(self.source)[3]
        self.assertEqual(second['revision'], 2)
        self.assertEqual(second['target_sku'], 'SELLER-SKU-C')
        self.assertNotEqual(after_first, after_second)
        withdrawn = self.app.invoke('commerce_product_identity_withdraw', {
            'source_case_id': self.source,
            'expected_revision': 2,
            'reason': 'Synthetic identity correction',
            'confirmed': True,
            'idempotency_key': 'identity-withdraw',
        }, 'test')
        self.assertEqual(withdrawn['status'], 'withdrawn')
        self.assertEqual(withdrawn['revision'], 3)
        self.assertNotEqual(after_second, self.app.product_workspace.sources(self.source)[3])

    def test_scope_roles_and_changed_target_are_rejected_or_stale(self):
        with self.app.core.db() as db:
            changed = {**self.inventory_scope, 'market': 'US'}
            db.execute('UPDATE org_cases SET scope=? WHERE id=?', (json.dumps(changed), self.target))
        with self.assertRaisesRegex(ValueError, 'scope_mismatch'):
            self.save(expected_revision=0, idempotency_key='wrong-market', target_case_id=self.target)
        with self.app.core.db() as db:
            db.execute('UPDATE org_cases SET scope=? WHERE id=?', (json.dumps(self.inventory_scope), self.target))
        with self.assertRaisesRegex(ValueError, 'source_not_candidate'):
            self.app.invoke('commerce_product_identity_save', {
                'source_case_id': self.target,
                'target_case_id': self.second,
                'variant_spec': 'Synthetic',
                'evidence_ref': 'Synthetic',
                'confirmed': True,
                'idempotency_key': 'not-candidate',
            }, 'test')
        mapped = self.save()
        with self.app.core.db() as db:
            changed = {**self.inventory_scope, 'sku': 'CHANGED-SKU'}
            db.execute('UPDATE org_cases SET scope=? WHERE id=?', (json.dumps(changed), self.target))
        stale = self.app.invoke('commerce_product_identity_get', {'source_case_id': self.source}, 'test')
        self.assertEqual(stale['status'], 'stale')
        self.assertEqual(stale['stale_reason'], 'target_scope_changed')
        self.assertEqual(mapped['status'], 'active')

    def test_store_connection_change_makes_mapping_stale_without_erasing_evidence(self):
        mapped = self.save()
        with self.app.core.db() as db:
            db.execute('UPDATE org_cases SET connection=? WHERE id=?', ('new-connection', self.target))
        stale = self.app.product_identity.get(self.source)
        self.assertEqual(stale['status'], 'stale')
        self.assertEqual(stale['stale_reason'], 'store_scope_changed')
        for key in ('target_store_ref', 'mapping_sha256', 'revision', 'evidence_ref'):
            self.assertEqual(stale[key], mapped[key])

    def test_anchored_candidate_only_lists_and_accepts_same_store(self):
        with self.app.core.db() as db:
            db.execute('UPDATE org_cases SET connection=? WHERE id=?', ('synthetic-connection', self.source))
        targets = self.app.invoke('commerce_product_identity_targets', {'source_case_id': self.source}, 'test')
        self.assertEqual({row['case_id'] for row in targets['items']}, {self.target, self.second})
        with self.assertRaisesRegex(ValueError, 'store_scope_mismatch'):
            self.save(target=self.other_store)

    def test_tools_are_registered(self):
        names = {row[0] for row in TOOLS}
        for name in (
            'commerce_product_identity_get', 'commerce_product_identity_list',
            'commerce_product_identity_targets', 'commerce_product_identity_save',
            'commerce_product_identity_withdraw',
        ):
            self.assertIn(name, names)


if __name__ == '__main__':
    unittest.main()
