"""Private settlement CSV preview, confirmation and order-line reconciliation."""
from pathlib import Path
import hashlib
import json
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce


HEADER = (
    'entry_id,order_id,line_id,category,occurred_at,amount,currency,'
    'document_ref,description\n'
)
MAPPING = {
    key: key
    for key in (
        'entry_id',
        'order_id',
        'line_id',
        'category',
        'occurred_at',
        'amount',
        'currency',
        'document_ref',
        'description',
    )
}


class SettlementReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.tmp.name)
        self.scope = {'platform': 'ozon', 'store_ref': 'synthetic-store', 'market': 'RU'}
        self.counter = 0

    def tearDown(self):
        self.app.autonomy.stop()
        self.tmp.cleanup()

    def key(self, prefix):
        self.counter += 1
        return prefix + '-' + str(self.counter)

    def import_order(self, rows=None):
        content = (
            'order_id,line_id,sku,order_date,quantity,unit_price,currency\n'
            + (
                rows
                or 'SYN-1,1,SYN-A,2026-11-01,2,12.50,CNY\n'
            )
        )
        batch = self.app.invoke(
            'commerce_order_import_preview',
            {
                'filename': 'orders.csv',
                'content': content,
                'scope': self.scope,
                'synthetic': True,
                'field_mapping': {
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
                'idempotency_key': self.key('order-preview'),
            },
            'test',
        )
        return self.app.invoke(
            'commerce_order_import_confirm',
            {
                'batch_id': batch['id'],
                'expected_sha256': batch['sha256'],
                'confirmed': True,
                'idempotency_key': self.key('order-confirm'),
            },
            'test',
        )

    def settlement(self, rows, filename='settlement.csv', *, with_period=False):
        header = HEADER.rstrip() + ',settlement_ref\n' if with_period else HEADER
        content = header + '\n'.join(rows) + '\n'
        batch = self.app.invoke(
            'commerce_settlement_preview',
            {
                'filename': filename,
                'content': content,
                'scope': self.scope,
                'synthetic': True,
                'field_mapping': {**MAPPING, 'settlement_ref': 'settlement_ref'} if with_period else MAPPING,
                'idempotency_key': self.key('settlement-preview'),
            },
            'test',
        )
        return batch

    def confirm(self, batch):
        return self.app.invoke(
            'commerce_settlement_confirm',
            {
                'batch_id': batch['id'],
                'expected_sha256': batch['sha256'],
                'confirmed': True,
                'idempotency_key': self.key('settlement-confirm'),
            },
            'test',
        )

    def complete_rows(self):
        return [
            'E1,SYN-1,1,sale,2026-11-03T10:00:00+00:00,25.00,CNY,STMT-1,平台销售',
            'E2,SYN-1,1,commission,2026-11-03T10:00:00+00:00,-2.00,CNY,STMT-1,佣金',
            'E3,SYN-1,1,fulfillment,2026-11-03T10:00:00+00:00,-1.00,CNY,STMT-1,履约',
            'E4,SYN-1,1,purchase,2026-10-28T10:00:00+00:00,-10.00,CNY,INV-4,采购',
            'E5,SYN-1,1,inbound_shipping,2026-10-29T10:00:00+00:00,-2.00,CNY,INV-5,入仓',
            'E6,SYN-1,1,advertising,2026-11-01T10:00:00+00:00,0.00,CNY,AD-1,明确没有消耗',
            'E7,SYN-1,1,payout,2026-11-10T10:00:00+00:00,22.00,CNY,PAY-1,平台打款',
        ]

    def test_unbound_legacy_cash_cannot_match_an_equal_platform_total(self):
        self.import_order()
        rows = self.complete_rows()
        rows[-1] = rows[-1].replace('E7,SYN-1,1,', 'E7,,,').replace('2026-11-10', '2026-12-10')
        batch = self.confirm(self.settlement(rows))
        result = self.app.invoke('commerce_settlement_reconcile', {'batch_id': batch['id']}, 'test')
        self.assertEqual(result['status'], 'HOLD')
        self.assertIn('payout_allocation_missing', result['blockers'])
        self.assertEqual(result['summary_by_currency'][0]['payout_total'], '22.00')
        self.assertIsNone(result['summary_by_currency'][0]['cash_variance_against_platform_net'])
        self.assertEqual(result['unallocated_payouts'][0]['entry_id'], 'E7')

    def test_matching_totals_cannot_cancel_differences_between_statement_periods(self):
        self.import_order()
        rows = [row + ',' + ('NOV' if index < 3 else '') for index, row in enumerate(self.complete_rows()[:-1])]
        rows.extend([
            'E7,,,payout,2026-11-10,20.00,CNY,PAY-1,11月回款,NOV',
            'E8,SYN-1,1,refund,2026-12-01,-5.00,CNY,STMT-2,12月退款,DEC',
            'E9,,,payout,2026-12-10,-3.00,CNY,PAY-2,12月扣款,DEC',
        ])
        batch = self.confirm(self.settlement(rows, with_period=True))
        result = self.app.invoke('commerce_settlement_reconcile', {'batch_id': batch['id']}, 'test')
        self.assertEqual(result['status'], 'HOLD')
        periods = {item['settlement_ref']: item for item in result['cash_allocations']}
        self.assertEqual(periods['NOV']['variance'], '-2.00')
        self.assertEqual(periods['DEC']['variance'], '2.00')
        self.assertIsNone(result['summary_by_currency'][0]['cash_variance_against_platform_net'])
        self.assertEqual(periods['DEC']['platform_entries'][0]['occurred_at'], '2026-12-01')
        self.assertEqual(periods['DEC']['payout_entries'][0]['document_ref'], 'PAY-2')

    def test_confirmed_legacy_entries_can_gain_a_period_without_rewriting_the_source(self):
        self.import_order()
        rows = self.complete_rows()
        rows[-1] = rows[-1].replace('E7,SYN-1,1,', 'E7,,,')
        prior = self.confirm(self.settlement(rows))
        allocation = [rows[index]+',NOV' for index in (0, 1, 2, 6)]
        batch = self.confirm(self.settlement(allocation, 'allocation.csv', with_period=True))
        self.assertEqual(batch['accepted_count'], 4)
        self.assertEqual(self.app.invoke('commerce_settlement_get', {'batch_id': prior['id']}, 'test'), prior)
        result = self.app.invoke('commerce_settlement_reconcile', {'batch_id': batch['id']}, 'test')
        self.assertEqual(result['status'], 'RECONCILED')
        self.assertEqual(len(result['payout_entries']), 1)
        entry = result['cash_allocations'][0]['payout_entries'][0]
        self.assertEqual(entry['batch_id'], prior['id'])
        self.assertEqual(entry['settlement_ref_batch_id'], batch['id'])
        self.assertEqual(entry['settlement_ref_batch_sha256'], batch['sha256'])
        repeated = self.confirm(self.settlement(allocation, 'repeat.csv', with_period=True))
        self.assertEqual(repeated['duplicate_count'], 4)
        conflict = self.confirm(self.settlement([allocation[-1].replace(',NOV', ',OTHER')], 'wrong.csv', with_period=True))
        self.assertEqual(conflict['quarantined'][0]['code'], 'settlement_existing_entry_conflict')

    def test_complete_evidence_reconciles_contribution_and_cash(self):
        self.import_order()
        batch = self.confirm(self.settlement(self.complete_rows()))
        result = self.app.invoke(
            'commerce_settlement_reconcile',
            {'batch_id': batch['id']},
            'test',
        )
        self.assertEqual(result['status'], 'RECONCILED')
        self.assertEqual(result['blockers'], [])
        order = result['orders'][0]
        self.assertEqual(order['status'], 'reconciled')
        self.assertEqual(order['expected_gross_sales'], '25.00')
        self.assertEqual(order['platform_net'], '22.00')
        self.assertEqual(order['actual_contribution'], '10.00')
        summary = result['summary_by_currency'][0]
        self.assertEqual(summary['payout_total'], '22.00')
        self.assertEqual(summary['cash_variance_against_platform_net'], '0.00')
        self.assertFalse(result['external_execution_allowed'])
        self.assertFalse(result['currency_conversion'])

    def test_saved_report_preserves_exact_basis_and_bytes_after_late_refund(self):
        order = self.import_order()
        batch = self.confirm(self.settlement(self.complete_rows()))
        target = {'batch_id': batch['id']}
        before = self.app.invoke('commerce_settlement_reconcile', target, 'test')
        self.assertEqual(before['order_evidence'][0]['batch_id'], order['id'])
        self.assertEqual(before['order_evidence'][0]['batch_sha256'], order['sha256'])
        save = {**target, 'expected_basis_sha256': before['basis_sha256'], 'idempotency_key': 'save-before-refund'}
        first = self.app.invoke('commerce_settlement_report_save', save, 'test')
        previous = {**target, 'report_id': first['id']}
        frozen = self.app.invoke('commerce_settlement_export', previous, 'test')
        self.assertEqual(json.loads(frozen['content'])['reconciliation'], before)

        refund = self.confirm(self.settlement([
            'REFUND,SYN-1,1,refund,2026-12-03,-3.00,CNY,REFUND-SOURCE,晚到退款',
        ], 'refund.csv'))
        after = self.app.invoke('commerce_settlement_reconcile', target, 'test')
        self.assertEqual(after['status'], 'HOLD')
        self.assertEqual(after['orders'][0]['actual_contribution'], '7.00')
        self.assertIn(refund['id'], {row['batch_id'] for row in after['orders'][0]['recorded_entries']})
        self.assertEqual(self.app.invoke('commerce_settlement_reconcile', previous, 'test'), before)
        self.assertEqual(self.app.invoke('commerce_settlement_export', previous, 'test'), frozen)
        self.assertEqual(self.app.invoke('commerce_settlement_report_save', save, 'test'), first)
        with self.assertRaisesRegex(ValueError, 'settlement_reconciliation_changed'):
            self.app.invoke('commerce_settlement_report_save', {**save, 'idempotency_key': 'save-stale'}, 'test')
        with self.assertRaisesRegex(ValueError, 'settlement_reconciliation_changed'):
            self.app.invoke('commerce_settlement_export', {**target, 'expected_basis_sha256': before['basis_sha256']}, 'test')
        new = {**target, 'expected_basis_sha256': after['basis_sha256'], 'idempotency_key': 'save-after-refund'}
        second = self.app.invoke('commerce_settlement_report_save', new, 'test')
        self.assertEqual(second['version'], 2)
        self.assertEqual(self.app.invoke('commerce_settlement_report_save', {**new, 'idempotency_key': 'duplicate-basis'}, 'test'), second)
        versions = self.app.invoke('commerce_settlement_get', target, 'test')['report_versions']
        self.assertEqual(versions, [second, first])
        with self.assertRaisesRegex(ValueError, 'settlement_report_not_found'):
            self.app.invoke('commerce_settlement_export', {'batch_id': refund['id'], 'report_id': first['id']}, 'test')

    def test_archived_report_survives_restart_and_detects_content_changes(self):
        self.import_order()
        batch = self.confirm(self.settlement(self.complete_rows()))
        target = {'batch_id': batch['id']}
        initial = self.app.invoke('commerce_settlement_reconcile', target, 'test')
        saved = self.app.invoke('commerce_settlement_report_save', {
            **target, 'expected_basis_sha256': initial['basis_sha256'], 'idempotency_key': 'restart-report',
        }, 'test')
        target['report_id'] = saved['id']
        expected = self.app.invoke('commerce_settlement_export', target, 'test')
        self.app.autonomy.stop()
        self.app = Commerce(self.tmp.name)
        self.assertEqual(self.app.invoke('commerce_settlement_export', target, 'test'), expected)
        with self.app.core.db() as db:
            db.execute('UPDATE settlement_reports SET content=? WHERE id=?', ('{}', saved['id']))
        with self.assertRaisesRegex(ValueError, 'settlement_report_integrity'):
            self.app.invoke('commerce_settlement_export', target, 'test')

    def test_missing_cost_and_payout_hold_instead_of_zero(self):
        self.import_order()
        batch = self.confirm(
            self.settlement(
                [
                    'E1,SYN-1,1,sale,2026-11-03,25.00,CNY,STMT-1,平台销售',
                    'E2,SYN-1,1,commission,2026-11-03,-2.00,CNY,STMT-1,佣金',
                ]
            )
        )
        result = self.app.invoke(
            'commerce_settlement_reconcile',
            {'batch_id': batch['id']},
            'test',
        )
        self.assertEqual(result['status'], 'HOLD')
        self.assertIn('order_lines_need_evidence', result['blockers'])
        self.assertIn('missing_payout_evidence', result['blockers'])
        self.assertEqual(result['orders'][0]['recorded_subtotal'], '23.00')
        self.assertIsNone(result['orders'][0]['actual_contribution'])
        self.assertIsNone(result['summary_by_currency'][0]['allocated_contribution'])
        self.assertIsNone(result['summary_by_currency'][0]['payout_total'])
        self.assertIsNone(result['summary_by_currency'][0]['cash_variance_against_platform_net'])
        missing = result['orders'][0]['missing_categories']
        self.assertEqual(
            missing,
            ['advertising', 'fulfillment', 'inbound_shipping', 'purchase'],
        )

    def test_accrual_reports_keep_source_date_currency_and_do_not_sum_mirrors(self):
        self.import_order()
        batch = self.confirm(self.settlement([
            'A1,SYN-1,1,platform_accrual,2026-11-04,100.00,RUB,DAILY-NET,净应计',
            'A2,SYN-1,1,platform_accrual,2026-11-05,-2.50,RUB,DAILY-NET,独立调整',
            'A3,SYN-1,1,platform_accrual,2026-11-30,97.50,RUB,MONTH-RUB,另一口径',
            'A4,SYN-1,1,platform_accrual,2026-11-30,22.00,CNY,MONTH-CNY,月报',
            'A5,SYN-2,1,platform_accrual,2026-11-30,16.00,RUB,DAILY-NET,未匹配',
            'A6,SYN-1,1,platform_accrual,2026-11-30,18.00,RUB,,缺来源',
        ]))
        self.assertEqual(batch['accepted_count'],5)
        self.assertEqual(batch['quarantined_count'],1)
        result=self.app.invoke('commerce_settlement_reconcile',{'batch_id':batch['id']},'test')
        reports={r['document_ref']:r for r in result['platform_accruals']}
        self.assertEqual({key:(r['currency'],r['amount']) for key,r in reports.items()},
                         {'DAILY-NET':('RUB','97.50'),'MONTH-RUB':('RUB','97.50'),'MONTH-CNY':('CNY','22.00')})
        self.assertEqual(reports['DAILY-NET']['occurred_dates'],['2026-11-04','2026-11-05'])
        self.assertEqual([e['entry_id'] for e in reports['DAILY-NET']['entries']],['A1','A2'])
        self.assertTrue(all(e['batch_sha256']==batch['sha256'] for e in reports['DAILY-NET']['entries']))
        self.assertEqual(result['unmatched_entries'][0]['entry_id'],'A5')
        self.assertEqual(result['orders'][0]['status'],'missing_settlement')
        self.assertIsNone(result['orders'][0]['actual_contribution'])
        self.assertEqual(result['payout_evidence_count'],0)
        self.assertEqual(result['status'],'HOLD')
        exported=self.app.invoke('commerce_settlement_export',{'batch_id':batch['id']},'test')
        self.assertEqual(json.loads(exported['content'])['reconciliation']['platform_accruals'],result['platform_accruals'])

    def test_payout_with_foreign_order_reference_cannot_match_scope_cash(self):
        self.import_order()
        rows=self.complete_rows()[:-1]+['E7,SYN-99,1,payout,2026-11-10,22.00,CNY,PAY-1,另一单']
        batch=self.confirm(self.settlement(rows))
        result=self.app.invoke('commerce_settlement_reconcile',{'batch_id':batch['id']},'test')
        self.assertEqual(result['status'],'HOLD')
        self.assertEqual(result['orders'][0]['actual_contribution'],'10.00')
        self.assertEqual(result['unmatched_entries'][0]['entry_id'],'E7')
        self.assertEqual(result['payout_evidence_count'],0)
        self.assertIsNone(result['summary_by_currency'][0]['payout_total'])

    def test_unmatched_business_cost_is_visible_and_blocks(self):
        self.import_order()
        batch = self.confirm(
            self.settlement(
                self.complete_rows()
                + [
                    'E8,SYN-99,9,purchase,2026-10-28,-5.00,CNY,INV-9,未关联订单行的采购'
                ]
            )
        )
        result = self.app.invoke(
            'commerce_settlement_reconcile',
            {'batch_id': batch['id']},
            'test',
        )
        self.assertEqual(result['status'], 'HOLD')
        self.assertIn('unmatched_settlement_entries', result['blockers'])
        self.assertEqual(result['unmatched_entries'][0]['order_id'], 'SYN-99')
        self.assertEqual(result['summary_by_currency'][0]['unallocated_contribution'], '-5.00')

    def test_preview_quarantines_invalid_currency_date_and_duplicate_conflict(self):
        batch = self.settlement(
            [
                'E1,SYN-1,1,sale,2026-11-03,25.00,CNY,R1,ok',
                'E1,SYN-1,1,sale,2026-11-03,25.00,CNY,R1,ok',
                'E2,SYN-1,1,sale,not-a-date,25.00,CNY,R1,bad date',
                'E3,SYN-1,1,sale,2026-11-03,25.00,ZZZ,R1,bad currency',
                'E4,SYN-1,1,unknown,2026-11-03,25.00,CNY,R1,bad category',
            ]
        )
        self.assertEqual(batch['status'], 'preview')
        self.assertEqual(batch['valid_count'], 1)
        self.assertEqual(batch['duplicate_count'], 1)
        self.assertEqual(batch['quarantined_count'], 3)
        self.assertEqual(
            {row['code'] for row in batch['quarantined']},
            {
                'settlement_invalid_occurred_at',
                'settlement_missing_or_unsupported_currency',
                'settlement_invalid_category',
            },
        )
        self.assertNotIn('bad currency', json.dumps(batch))

    def test_confirmation_requires_exact_hash_and_is_idempotent(self):
        batch = self.settlement(self.complete_rows())
        with self.assertRaisesRegex(ValueError, 'source_changed'):
            self.app.invoke(
                'commerce_settlement_confirm',
                {
                    'batch_id': batch['id'],
                    'expected_sha256': '0' * 64,
                    'confirmed': True,
                    'idempotency_key': self.key('bad-confirm'),
                },
                'test',
            )
        first = self.confirm(batch)
        again = self.app.invoke(
            'commerce_settlement_confirm',
            {
                'batch_id': batch['id'],
                'expected_sha256': batch['sha256'],
                'confirmed': True,
                'idempotency_key': 'same-confirm',
            },
            'test',
        )
        self.assertEqual(first['status'], 'confirmed')
        self.assertEqual(again['accepted_count'], first['accepted_count'])
        with self.assertRaisesRegex(ValueError, 'idempotency_conflict'):
            self.app.invoke(
                'commerce_settlement_confirm',
                {
                    'batch_id': batch['id'],
                    'expected_sha256': '0' * 64,
                    'confirmed': True,
                    'idempotency_key': 'same-confirm',
                },
                'test',
            )

    def test_modes_and_scopes_do_not_leak_and_reconcile_requires_confirmation(self):
        self.import_order()
        batch = self.settlement(self.complete_rows())
        with self.assertRaisesRegex(ValueError, 'not_confirmed'):
            self.app.invoke(
                'commerce_settlement_reconcile',
                {'batch_id': batch['id']},
                'test',
            )
        self.assertEqual(
            self.app.invoke('commerce_settlement_list', {'synthetic': False}, 'test')['items'],
            [],
        )
        self.confirm(batch)
        other_scope = dict(self.scope, store_ref='other-store')
        content = HEADER + '\n'.join(self.complete_rows()) + '\n'
        other = self.app.invoke(
            'commerce_settlement_preview',
            {
                'filename': 'other.csv',
                'content': content,
                'scope': other_scope,
                'synthetic': True,
                'field_mapping': MAPPING,
                'idempotency_key': self.key('other-preview'),
            },
            'test',
        )
        other = self.confirm(other)
        result = self.app.invoke(
            'commerce_settlement_reconcile',
            {'batch_id': other['id']},
            'test',
        )
        self.assertEqual(result['status'], 'HOLD')
        self.assertEqual(result['orders'], [])
        self.assertIn('no_confirmed_order_lines_in_scope', result['blockers'])

    def test_read_tools_are_registered_and_marked_read_only(self):
        import mcp_server
        from service import TOOLS
        names = {item[0] for item in TOOLS}
        for name in (
            'commerce_settlement_preview',
            'commerce_settlement_get',
            'commerce_settlement_list',
            'commerce_settlement_confirm',
            'commerce_settlement_reconcile',
            'commerce_settlement_export',
        ):
            self.assertIn(name, names)
        self.assertEqual(
            {
                'commerce_settlement_get',
                'commerce_settlement_list',
                'commerce_settlement_reconcile',
                'commerce_settlement_export',
            },
            set(mcp_server.SETTLEMENT_READ_ONLY),
        )

    def test_order_statement_export_is_read_only_and_excludes_raw_csv_and_credentials(self):
        self.import_order()
        batch = self.confirm(self.settlement(self.complete_rows()))
        exported = self.app.invoke(
            'commerce_settlement_export',
            {'batch_id': batch['id']},
            'test',
        )
        self.assertEqual(exported['filename'], 'settlement-statement-' + batch['id'] + '.json')
        self.assertEqual(exported['media_type'], 'application/json;charset=utf-8')
        self.assertEqual(
            exported['sha256'],
            hashlib.sha256(exported['content'].encode('utf-8')).hexdigest(),
        )
        self.assertFalse(exported['external_execution_allowed'])
        self.assertFalse(exported['currency_conversion'])
        document = json.loads(exported['content'])
        self.assertEqual(document['schema'], 'commerce-settlement-statement-v1')
        self.assertEqual(document['batch']['scope'], self.scope)
        self.assertEqual(document['reconciliation']['status'], 'RECONCILED')
        self.assertEqual(document['reconciliation']['orders'][0]['order_id'], 'SYN-1')
        serialized = json.dumps(document, ensure_ascii=False)
        self.assertNotIn('csv_text', serialized)
        self.assertNotIn('"content":', serialized)
        self.assertNotIn('buyer', serialized.lower())
        unchanged = self.app.invoke(
            'commerce_settlement_get',
            {'batch_id': batch['id']},
            'test',
        )
        self.assertEqual(unchanged['accepted_count'], 7)

    def test_listing_filters_mode_before_applying_its_limit(self):
        def document(synthetic, index):
            return {
                'filename': f'{index}.csv',
                'content_sha256': '0' * 64,
                'scope': self.scope,
                'synthetic': synthetic,
                'field_mapping': MAPPING,
                'row_count': 0,
                'valid': [],
                'errors': [],
                'preview_duplicates': 0,
            }

        with self.app.core.db() as db:
            for index in range(501):
                db.execute(
                    'INSERT INTO settlement_batches VALUES (?,?,?,?,NULL,?)',
                    (
                        f'real-{index}',
                        'a' * 64,
                        json.dumps(document(False, index)),
                        'confirmed',
                        index,
                    ),
                )
            db.execute(
                'INSERT INTO settlement_batches VALUES (?,?,?,?,NULL,?)',
                (
                    'synthetic-one',
                    'b' * 64,
                    json.dumps(document(True, 999)),
                    'confirmed',
                    1000,
                ),
            )
        items = self.app.invoke(
            'commerce_settlement_list', {'synthetic': True}, 'test'
        )['items']
        self.assertEqual([item['id'] for item in items], ['synthetic-one'])


if __name__ == '__main__':
    unittest.main()
