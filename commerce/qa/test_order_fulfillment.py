"""Exact-order local fulfillment branches; no reservations, procurement or shipment."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce
from order_fulfillment import digest


class OrderFulfillmentTests(unittest.TestCase):
    def setUp(self):
        self.observed_at = datetime.now(timezone.utc)
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.tmp.name)
        self.scope = {'demo': True, 'platform': 'ozon', 'store_id': 'synthetic-store', 'market': 'RU'}
        body = {
            'filename': 'synthetic-fulfillment.csv',
            'content': 'order_id,line_id,sku,order_date,quantity,unit_price,currency\n'
                       'SYN-F1,1,SYN-A,2026-12-01,2,12.50,CNY\n',
            'scope': {'platform': 'ozon', 'store_ref': 'synthetic-store', 'market': 'RU'},
            'synthetic': True,
            'field_mapping': {key: key for key in (
                'order_id', 'line_id', 'sku', 'order_date', 'quantity', 'unit_price', 'currency')},
            'idempotency_key': 'preview',
        }
        self.batch = self.app.order_imports.preview(**body)
        self.app.order_imports.confirm(self.batch['id'], self.batch['sha256'], True, 'confirm')
        self.order_id = 'SYN-F1:1'
        self.context = self.app.order_support.prepare(
            **self.scope, order_id=self.order_id, import_batch_id=self.batch['id'])['context']
        self.task = self.app.invoke('commerce_task_create', {
            'kind': 'analysis',
            'input': {
                'title': 'Synthetic order fulfillment',
                'demo': True,
                'source_context': {
                    **self.context,
                    'entity_kind': 'order',
                    'entity_id': self.order_id,
                },
            },
            'idempotency_key': 'task',
        })

    def tearDown(self):
        self.app.autonomy.stop()
        self.tmp.cleanup()

    def inventory(self, available=1, warehouse='SYN-WH', observed_at=None):
        return [{
            'warehouse': warehouse,
            'sku': 'SYN-A',
            'available_quantity': available,
            'source_ref': 'synthetic:stock:2026-12-01',
            'observed_at': (observed_at or self.observed_at).isoformat(),
            'source_sha256': 'a' * 64,
        }]

    def payload(self, **changes):
        value = {
            **self.scope,
            'order_id': self.order_id,
            'import_batch_id': self.batch['id'],
            'task_id': self.task['id'],
            'inventory': self.inventory(),
            'idempotency_key': 'plan',
        }
        value.update(changes)
        return value

    def test_partial_stock_creates_purchase_tail_linked_to_original_task(self):
        plan = self.app.order_fulfillment.prepare(**self.payload())
        self.assertEqual(plan['schema'], 'commerce-order-fulfillment-plan-v1')
        self.assertEqual(plan['status'], 'purchase_required')
        self.assertEqual([(row['kind'], row['quantity']) for row in plan['branches']],
                         [('stock', 1), ('purchase', 1)])
        self.assertTrue(plan['task_link']['linked'])
        self.assertEqual(plan['task_link']['task_id'], self.task['id'])
        self.assertEqual(plan['packages'][0]['sources'],
                         [{'kind': 'stock', 'warehouse': 'SYN-WH',
                           'source_ref': 'synthetic:stock:2026-12-01', 'quantity': 1},
                          {'kind': 'purchase', 'reason': 'inventory_shortage', 'quantity': 1}])
        for key in ('inventory_verified', 'stock_reserved', 'purchase_submitted',
                    'package_created', 'carrier_submitted', 'external_execution_allowed'):
            self.assertFalse(plan[key])
        self.assertEqual(self.app.order_fulfillment.get(plan['id'])['source_status'], 'current')

    def test_full_stock_and_split_packages_remain_planning_only(self):
        plan = self.app.order_fulfillment.prepare(**self.payload(
            inventory=self.inventory(2),
            packages=[
                {'package_ref': 'P1', 'line_id': '1', 'sku': 'SYN-A', 'quantity': 1},
                {'package_ref': 'P2', 'line_id': '1', 'sku': 'SYN-A', 'quantity': 1},
            ],
            idempotency_key='split',
        ))
        self.assertEqual(plan['status'], 'ready_for_packing')
        self.assertEqual([p['package_ref'] for p in plan['packages']], ['P1', 'P2'])
        self.assertTrue(all(p['sources'][0]['kind'] == 'stock' for p in plan['packages']))
        self.assertFalse(plan['stock_reserved'])

    def split_plan(self, **changes):
        return self.app.order_fulfillment.prepare(**self.payload(packages=[
            {'package_ref': f'P{index}', 'line_id': '1', 'sku': 'SYN-A', 'quantity': 1}
            for index in (1, 2)
        ], **changes))

    def shipment(self, ref='SHIP-A', state='exception', record=None, **changes):
        data = {
            'platform': 'ozon', 'store_id': 'synthetic-store', 'market': 'RU', 'synthetic': True,
            'warehouse': 'SYN-WH', 'sku': 'SYN-A', 'shipment_ref': ref,
            'carrier_ref': 'synthetic carrier', 'tracking_ref': f'TRACK-{ref}', 'expected_quantity': 1,
            'shipped_date': '2026-12-01', 'as_of': '2026-12-03', 'source_ref': f'fixture:{ref}:{state}',
            'events': [], 'claims': [], 'milestones': [
                {'type': state, 'event_date': '2026-12-02', 'source_ref': f'fixture:{ref}:{state}'},
            ], **changes,
        }
        args = {'record_id': record['id'], 'expected_revision': record['revision']} if record else {}
        return self.app.fulfillment.save(data, **args, confirmed=True,
                                         idempotency_key=f'local:{ref}:{state}')

    def attachment(self, plan, shipment, **changes):
        return {
            'plan_id': plan['id'], 'demo': True, 'expected_plan_sha256': plan['sha256'], 'package_ref': 'P1',
            'shipment_id': shipment['id'], 'shipment_revision': shipment['revision'],
            'expected_shipment_sha256': shipment['document_sha256'], 'expected_binding_revision': 0,
            'confirmed': True, 'idempotency_key': 'link', **changes,
        }

    def test_exact_split_receipts_progress_independently_and_preserve_original_exception(self):
        plan = self.split_plan()
        first = self.shipment()
        second = self.shipment('SHIP-B', 'delivered')
        args = self.attachment(plan, first)
        attach = self.app.order_fulfillment.package_evidence.attach
        view = self.app.order_fulfillment.package_evidence.view
        original = self.app.invoke('commerce_order_fulfillment_attach', args)
        partial = view(plan['id'], True)['items']
        self.assertEqual([(item['package_ref'], item['receipt_status']) for item in partial],
                         [('P1', 'current'), ('P2', 'missing')])
        attach(**self.attachment(plan, second, package_ref='P2', idempotency_key='link-b'))
        self.assertEqual(original['order_record_sha256'], plan['order']['record_sha256'])
        self.assertEqual(original['plan_sha256'], plan['sha256'])
        self.assertFalse(original['external_execution_allowed'])
        self.assertEqual([item['latest']['shipment']['state'] for item in view(plan['id'], True)['items']],
                         ['exception', 'delivered'])

        delivered = self.shipment(state='delivered', record=first)
        latest = view(plan['id'], True, 'P1')['items'][0]
        self.assertEqual(latest['receipt_status'], 'new_revision')
        self.assertEqual(latest['latest'], original)
        self.assertEqual([item['id'] for item in latest['candidates']], [first['id']])
        self.assertEqual(attach(**args), original)
        updated = attach(**self.attachment(plan, delivered, expected_binding_revision=1, idempotency_key='link-revision'))
        self.assertEqual(updated['binding_revision'], 2)
        self.assertEqual(view(plan['id'], True, 'P1', binding_revision=1)['items'][0]['latest'], original)
        self.assertEqual(self.app.fulfillment.get(first['id'], revision=1, synthetic=True), first)
        self.assertEqual(view(plan['id'], True, 'P2')['items'][0]['latest']['binding_revision'], 1)
        self.assertEqual(self.app.order_fulfillment.get(plan['id'])['sha256'], plan['sha256'])

    def test_candidates_and_attach_check_scope_quantity_mode_and_package_owner(self):
        plan = self.split_plan()
        first = self.shipment()
        wrong = self.shipment('OTHER-SHOP', store_id='other-shop')
        mixed = self.shipment('CURRENT-MODE', synthetic=False)
        amount = self.shipment('WRONG-AMOUNT', expected_quantity=2)
        other_sku = self.shipment('OTHER-SKU', sku='SYN-B')
        attach = self.app.order_fulfillment.package_evidence.attach
        view = self.app.order_fulfillment.package_evidence.view
        self.assertEqual([item['id'] for item in view(plan['id'], True, 'P1')['items'][0]['candidates']], [first['id']])
        self.assertEqual(view(plan['id'], True, 'P1', shipment_ref='UNKNOWN')['items'][0]['candidates'], [])
        with self.assertRaisesRegex(ValueError, 'plan_not_found'):
            view(plan['id'], False, 'P1')
        for record in (wrong, amount, other_sku):
            with self.subTest(record=record['shipment_ref']), self.assertRaisesRegex(ValueError, 'shipment_scope_mismatch'):
                attach(**self.attachment(plan, record))
        with self.assertRaisesRegex(ValueError, 'fulfillment_not_found'):
            attach(**self.attachment(plan, mixed))
        attach(**self.attachment(plan, first))
        with self.assertRaisesRegex(ValueError, 'shipment_already_linked'):
            attach(**self.attachment(plan, first, package_ref='P2', idempotency_key='another-package'))
        replanned = self.split_plan(idempotency_key='replan')
        self.assertNotEqual(replanned['id'], plan['id'])
        self.assertEqual(attach(**self.attachment(replanned, first, idempotency_key='new-plan'))['plan_id'], replanned['id'])

    def test_attachment_conflicts_reject_expired_selection_and_same_key_retry_is_stable(self):
        plan = self.split_plan()
        original = self.shipment()
        attach = self.app.order_fulfillment.package_evidence.attach
        with self.assertRaisesRegex(ValueError, 'confirmation_required'):
            attach(**self.attachment(plan, original, confirmed=False))
        with self.assertRaisesRegex(ValueError, 'plan_changed'):
            attach(**self.attachment(plan, original, expected_plan_sha256='0' * 64))
        latest = self.shipment(state='delivered', record=original)
        with self.assertRaisesRegex(ValueError, 'shipment_changed'):
            attach(**self.attachment(plan, original))
        args = self.attachment(plan, latest)
        with ThreadPoolExecutor(max_workers=2) as pool:
            left, right = pool.map(lambda _: attach(**args), range(2))
        self.assertEqual(left, right)
        with self.assertRaisesRegex(ValueError, 'idempotency_conflict'):
            attach(**{**args, 'package_ref': 'P2'})
        with self.assertRaisesRegex(ValueError, 'binding_changed'):
            attach(**{**args, 'idempotency_key': 'browser-stale'})
        with self.app.core.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM order_package_evidence').fetchone()[0], 1)

    def test_missing_inventory_evidence_keeps_purchase_branch_explicit(self):
        plan = self.app.order_fulfillment.prepare(**self.payload(
            inventory=self.inventory(0, 'EMPTY-WH'), idempotency_key='empty'))
        self.assertEqual(plan['branches'][0]['kind'], 'purchase')
        self.assertEqual(plan['branches'][0]['reason'], 'inventory_evidence_missing')

    def test_stale_and_future_warehouses_leave_only_fresh_allocations(self):
        old = self.inventory(2, 'SYN-OLD', self.observed_at - timedelta(hours=2))
        future = self.inventory(0, 'SYN-FUTURE', self.observed_at + timedelta(hours=2))
        plan = self.app.order_fulfillment.prepare(**self.payload(inventory=old + self.inventory() + future))
        self.assertEqual(plan['status'], 'needs_inventory_review')
        self.assertEqual(plan['source_status'], 'stale')
        self.assertEqual([(row['kind'], row['quantity']) for row in plan['branches']],
                         [('stock', 1), ('inventory_review', 1)])
        self.assertEqual([row['kind'] for row in plan['packages'][0]['sources']], ['stock', 'inventory_review'])
        self.assertEqual({row['warehouse']: row['status'] for row in plan['inventory_checks']},
                         {'SYN-OLD': 'stale', 'SYN-WH': 'current', 'SYN-FUTURE': 'future'})
        for check, evidence in zip(plan['inventory_checks'], plan['inventory'], strict=True):
            self.assertEqual(check['evidence_sha256'], evidence['evidence_sha256'])

    def test_read_and_retry_after_expiry_preserve_original_plan(self):
        rules = {**self.app.operations.rules(True), 'max_age_minutes': 20}
        self.app.operations.rules(True, rules)
        args = self.payload(inventory=self.inventory(2))
        plan = self.app.order_fulfillment.prepare(**args)
        self.assertEqual(plan['inventory_max_age_minutes'], 20)
        self.assertEqual(plan['status'], 'ready_for_packing')
        self.assertEqual(plan['source_status'], 'current')
        with patch('order_fulfillment.datetime', wraps=datetime) as clock:
            clock.now.return_value = self.observed_at + timedelta(minutes=21)
            shown = self.app.order_fulfillment.get(plan['id'])
            self.assertEqual(self.app.order_fulfillment.prepare(**args), shown)
        self.assertEqual(shown['source_status'], 'stale')
        self.assertEqual(shown['stale_reason'], 'order_fulfillment_inventory_review_required')
        self.assertEqual(shown['inventory_checks'][0]['status'], 'stale')
        for key in ('id', 'sha256', 'inventory', 'branches', 'packages'):
            self.assertEqual(shown[key], plan[key])
        archived = {key: value for key, value in shown.items()
                    if key not in ('id', 'sha256', 'source_status', 'stale_reason', 'inventory_checks')}
        self.assertEqual(digest(archived), shown['sha256'])

    def test_legacy_plan_expires_on_read_without_rewriting_it(self):
        plan = self.app.order_fulfillment.prepare(**self.payload(inventory=self.inventory(2)))
        legacy = {key: value for key, value in plan.items()
                  if key not in ('id', 'sha256', 'source_status', 'stale_reason',
                                 'inventory_checks', 'inventory_max_age_minutes')}
        legacy['sha256'] = digest(legacy)
        legacy['id'] = 'fulfillment_plan_' + legacy['sha256'][:24]
        with self.app.core.db() as db:
            db.execute('INSERT INTO order_fulfillment_plans VALUES (?,?,?)',
                       (legacy['id'], json.dumps(legacy), legacy['created_at']))
        with patch('order_fulfillment.datetime', wraps=datetime) as clock:
            clock.now.return_value = self.observed_at + timedelta(minutes=60)
            self.assertEqual(self.app.order_fulfillment.get(legacy['id'])['source_status'], 'current')
            clock.now.return_value += timedelta(microseconds=1)
            shown = self.app.order_fulfillment.get(legacy['id'])
        self.assertEqual(shown['source_status'], 'stale')
        self.assertEqual({key: shown[key] for key in legacy}, legacy)

    def test_same_key_is_idempotent_and_changed_request_is_rejected(self):
        args = self.payload()
        first = self.app.order_fulfillment.prepare(**args)
        self.assertEqual(self.app.order_fulfillment.prepare(**args), first)
        with self.assertRaisesRegex(ValueError, 'idempotency_conflict'):
            self.app.order_fulfillment.prepare(**{**args, 'inventory': self.inventory(2)})

    def test_parallel_retry_creates_one_plan(self):
        args = self.payload(idempotency_key='parallel')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.app.order_fulfillment.prepare(**args), range(2)))
        self.assertEqual(results[0]['id'], results[1]['id'])
        with self.app.core.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM order_fulfillment_plans').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM order_fulfillment_commands').fetchone()[0], 1)

    def test_package_totals_scopes_and_duplicates_fail_closed(self):
        invalid = [
            [{'package_ref': 'P1', 'line_id': '1', 'sku': 'SYN-A', 'quantity': 1}],
            [{'package_ref': 'P1', 'line_id': '2', 'sku': 'SYN-A', 'quantity': 2}],
            [{'package_ref': 'P1', 'line_id': '1', 'sku': 'SYN-B', 'quantity': 2}],
            [{'package_ref': 'P1', 'line_id': '1', 'sku': 'SYN-A', 'quantity': 1},
             {'package_ref': 'P1', 'line_id': '1', 'sku': 'SYN-A', 'quantity': 1}],
        ]
        for packages in invalid:
            with self.subTest(packages=packages), self.assertRaises(ValueError):
                self.app.order_fulfillment.prepare(**self.payload(packages=packages, idempotency_key='bad-package'))

    def test_task_and_inventory_scope_mismatch_are_rejected(self):
        with self.assertRaises(ValueError):
            self.app.order_fulfillment.prepare(**self.payload(task_id='missing-task'))
        wrong_sku = self.inventory()
        wrong_sku[0]['sku'] = 'OTHER'
        with self.assertRaisesRegex(ValueError, 'inventory_sku_mismatch'):
            self.app.order_fulfillment.prepare(**self.payload(inventory=wrong_sku))

    def test_task_candidates_are_exact_order_scope_summaries(self):
        foreign_source = {
            **self.context,
            'scope': {**self.context['scope'], 'store_id': 'other-store'},
            'entity_kind': 'order',
            'entity_id': self.order_id,
        }
        foreign = self.app.invoke('commerce_task_create', {
            'kind': 'analysis',
            'input': {'title': 'Foreign store task', 'source_context': foreign_source},
            'idempotency_key': 'foreign-task',
        })
        unbound = self.app.invoke('commerce_task_create', {
            'kind': 'analysis',
            'input': {'title': 'Unbound task'},
            'idempotency_key': 'unbound-task',
        })
        result = self.app.order_fulfillment.tasks(
            **self.scope,
            order_id=self.order_id,
            import_batch_id=self.batch['id'],
            expected_source_sha256=self.context['order']['source_sha256'],
        )
        self.assertEqual(result['schema'], 'commerce-order-fulfillment-task-candidates-v1')
        self.assertEqual(result['context_sha256'], self.context['context_sha256'])
        self.assertEqual([item['id'] for item in result['items']], [self.task['id']])
        self.assertEqual(result['items'][0]['title'], 'Synthetic order fulfillment')
        self.assertEqual(set(result['items'][0]), {'id', 'title', 'kind', 'status'})
        self.assertNotIn(foreign['id'], [item['id'] for item in result['items']])
        self.assertNotIn(unbound['id'], [item['id'] for item in result['items']])
        self.assertFalse(result['external_execution_allowed'])
        self.assertNotIn('input', result['items'][0])

    def test_changed_order_marks_existing_plan_stale_without_rewriting_it(self):
        plan = self.app.order_fulfillment.prepare(**self.payload())
        with self.app.core.db() as db:
            row = db.execute(
                'SELECT scope_key,line_key,document FROM order_import_lines WHERE batch_id=? ORDER BY rowid LIMIT 1',
                (self.batch['id'],),
            ).fetchone()
            document = json.loads(row[2])
            document['quantity'] = 9
            db.execute(
                'UPDATE order_import_lines SET document=? WHERE scope_key=? AND line_key=?',
                (json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(',', ':')),
                 row[0], row[1]),
            )
        shown = self.app.order_fulfillment.get(plan['id'])
        self.assertEqual(shown['source_status'], 'stale')
        self.assertEqual(shown['stale_reason'], 'order_support_source_changed')
        self.assertEqual(shown['sha256'], plan['sha256'])

    def test_tool_and_read_only_registration(self):
        import mcp_server
        from service import TOOLS

        names = {row[0] for row in TOOLS}
        self.assertIn('commerce_order_fulfillment_prepare', names)
        self.assertIn('commerce_order_fulfillment_get', names)
        self.assertIn('commerce_order_fulfillment_tasks', names)
        self.assertIn('commerce_order_fulfillment_get', mcp_server.CONTROL_READ_ONLY)
        self.assertIn('commerce_order_fulfillment_tasks', mcp_server.CONTROL_READ_ONLY)
        self.assertIn('commerce_order_fulfillment_evidence', names)
        self.assertIn('commerce_order_fulfillment_evidence', mcp_server.CONTROL_READ_ONLY)
        self.assertIn('commerce_order_fulfillment_attach', names)
        self.assertNotIn('commerce_order_fulfillment_attach', mcp_server.CONTROL_READ_ONLY)
        self.assertNotIn('commerce_order_fulfillment_prepare', mcp_server.CONTROL_READ_ONLY)


if __name__ == '__main__':
    unittest.main()
