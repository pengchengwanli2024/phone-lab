"""Provider-usage CSV intake and deterministic summaries, isolated from providers."""
from pathlib import Path
import json
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce


HEADER = (
    'receipt_id,provider,model,period_start,period_end,observed_at,'
    'input_tokens,output_tokens,amount,currency,source_ref,description\n'
)
MAPPING = {
    key: key
    for key in (
        'receipt_id',
        'provider',
        'model',
        'period_start',
        'period_end',
        'observed_at',
        'input_tokens',
        'output_tokens',
        'amount',
        'currency',
        'source_ref',
        'description',
    )
}


class UsageReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.tmp.name)
        self.counter = 0

    def tearDown(self):
        self.app.autonomy.stop()
        self.tmp.cleanup()

    def key(self, name):
        self.counter += 1
        return name + '-' + str(self.counter)

    def preview(self, rows, synthetic=True):
        batch = self.app.invoke(
            'commerce_usage_preview',
            {
                'filename': 'usage.csv',
                'content': HEADER + '\n'.join(rows) + '\n',
                'synthetic': synthetic,
                'field_mapping': MAPPING,
                'idempotency_key': self.key('usage-preview'),
            },
            'test',
        )
        return batch

    def confirm(self, batch):
        return self.app.invoke(
            'commerce_usage_confirm',
            {
                'batch_id': batch['id'],
                'expected_sha256': batch['sha256'],
                'confirmed': True,
                'idempotency_key': self.key('usage-confirm'),
            },
            'test',
        )

    def rows(self):
        return [
            'R1,OpenAI,gpt-test,2026-11-01,2026-11-01,2026-11-02T01:00:00+00:00,100,20,0.12,USD,BILL-1,合成测试',
            'R2,OpenAI,gpt-test,2026-11-02,2026-11-02,2026-11-03T01:00:00+00:00,130,30,,USD,BILL-2,供应商未给出金额',
            'R3,Local,local-test,2026-11-02,2026-11-02,2026-11-03T02:00:00+00:00,400,100,0.00,CNY,LOCAL-1,本机明确零费用',
        ]

    def test_usage_is_grouped_without_inventing_a_missing_cost(self):
        batch = self.confirm(self.preview(self.rows()))
        result = self.app.invoke(
            'commerce_usage_summary',
            {'synthetic': True},
            'test',
        )
        self.assertEqual(batch['status'], 'confirmed')
        self.assertEqual(batch['accepted_count'], 3)
        by = {(item['provider'], item['model']): item for item in result['items']}
        openai = by['OpenAI', 'gpt-test']
        self.assertEqual(
            (
                openai['receipts'],
                openai['input_tokens'],
                openai['output_tokens'],
                openai['known_cost'],
                openai['unknown_cost_receipts'],
            ),
            (2, 230, 50, '0.12', 1),
        )
        local = by['Local', 'local-test']
        self.assertEqual(
            (local['known_cost'], local['unknown_cost_receipts']), ('0.00', 0)
        )
        self.assertFalse(result['cost_inferred_from_tokens'])
        self.assertFalse(result['currency_conversion'])
        self.assertEqual(result['receipt_count'], 3)

    def test_filters_use_observed_dates_without_currency_conversion(self):
        self.confirm(self.preview(self.rows()))
        result = self.app.invoke(
            'commerce_usage_summary',
            {
                'synthetic': True,
                'provider': 'openai',
                'model': 'gpt',
                'period_start': '2026-11-03',
                'period_end': '2026-11-03',
            },
            'test',
        )
        self.assertEqual(result['receipt_count'], 1)
        self.assertEqual(result['items'][0]['input_tokens'], 130)
        self.assertEqual(result['unknown_cost_receipts'], 1)

    def test_preview_quarantines_invalid_values_and_duplicate_conflict(self):
        batch = self.preview(
            [
                'R1,OpenAI,gpt,2026-11-01,2026-11-01,2026-11-02,10,2,0.1,USD,REF,ok',
                'R1,OpenAI,gpt,2026-11-01,2026-11-01,2026-11-02,10,2,0.1,USD,REF,ok',
                'R2,OpenAI,gpt,2026-11-05,2026-11-01,2026-11-02,10,2,,USD,REF,bad period',
                'R3,OpenAI,gpt,2026-11-01,2026-11-01,2026-11-02,-1,2,,USD,REF,bad tokens',
                'R4,OpenAI,gpt,2026-11-01,2026-11-01,2026-11-02,1,2,oops,USD,REF,bad amount',
                'R5,OpenAI,gpt,2026-11-01,2026-11-01,2026-11-02,1,2,,BAD,REF,bad currency',
            ]
        )
        self.assertEqual(batch['valid_count'], 1)
        self.assertEqual(batch['duplicate_count'], 1)
        self.assertEqual(batch['quarantined_count'], 4)
        self.assertEqual(
            {item['code'] for item in batch['quarantined']},
            {
                'usage_invalid_period_order',
                'usage_invalid_tokens',
                'usage_invalid_amount',
                'usage_missing_or_unsupported_currency',
            },
        )
        self.assertNotIn('bad period', json.dumps(batch))

    def test_confirmation_binds_hash_and_exactly_one_mode(self):
        batch = self.preview(self.rows())
        with self.assertRaisesRegex(ValueError, 'source_changed'):
            self.app.invoke(
                'commerce_usage_confirm',
                {
                    'batch_id': batch['id'],
                    'expected_sha256': '0' * 64,
                    'confirmed': True,
                    'idempotency_key': self.key('bad-confirm'),
                },
                'test',
            )
        self.confirm(batch)
        self.assertEqual(
            self.app.invoke(
                'commerce_usage_summary', {'synthetic': False}, 'test'
            )['items'],
            [],
        )
        self.assertEqual(
            self.app.invoke(
                'commerce_usage_list', {'synthetic': False}, 'test'
            )['items'],
            [],
        )

    def test_same_external_identifier_can_exist_in_each_provider_and_data_mode(self):
        a = self.rows()[0]
        b = a.replace(',OpenAI,gpt-test,', ',OtherProvider,other-model,')
        preview = self.preview([a, b])
        self.assertEqual((preview['valid_count'], preview['quarantined_count']), (2, 0))
        self.assertEqual(self.confirm(preview)['accepted_count'], 2)
        real = self.confirm(self.preview([a], synthetic=False))
        self.assertEqual((real['accepted_count'], real['duplicate_count']), (1, 0))
        for mode, count in ((True, 2), (False, 1)):
            self.assertEqual(self.app.usage_receipts.summary_with_batch_modes(synthetic=mode)['receipt_count'], count)

    def test_conflicts_retain_csv_row_numbers_and_unknown_cost_is_not_zero(self):
        first = self.confirm(self.preview(self.rows()[:2]))
        self.assertEqual(first['accepted_count'], 2)
        changed = self.rows()[0].replace('0.12', '0.13')
        multiline = self.rows()[2].replace('本机明确零费用', '"本机明确零费用\n凭证附注"')
        preview = self.preview([multiline, changed])
        self.assertEqual([entry['row_number'] for entry in preview['preview']], [2, 4])
        result = self.confirm(preview)
        self.assertEqual(result['quarantined'], [{'row': 4, 'code': 'usage_existing_receipt_conflict'}])
        summary = self.app.usage_receipts.summary_with_batch_modes(synthetic=True, period_start='2026-11-03')
        groups = {row['provider']: row for row in summary['items']}
        self.assertIsNone(groups['OpenAI']['known_cost'])
        self.assertEqual(groups['OpenAI']['unknown_cost_receipts'], 1)
        self.assertEqual(groups['Local']['known_cost'], '0.00')

    def test_legacy_keys_dedupe_within_the_original_scope_only(self):
        from business_workflows.store import digest
        a = self.rows()[0]
        first = self.confirm(self.preview([a]))
        with self.app.core.db() as db:
            old = db.execute('SELECT document FROM usage_receipt_batches WHERE id=?', (first['id'],)).fetchone()[0]
            document = json.loads(old)
            document.pop('identity_schema', None)
            document.pop('row_numbers', None)
            db.execute('UPDATE usage_receipt_batches SET document=? WHERE id=?', (json.dumps(document), first['id']))
            db.execute('UPDATE usage_receipt_lines SET receipt_key=? WHERE batch_id=?', (digest('R1'), first['id']))
        self.assertEqual(self.confirm(self.preview([a + ' ']))['duplicate_count'], 1)
        self.assertEqual(self.confirm(self.preview([a], synthetic=False))['accepted_count'], 1)
        another = a.replace(',OpenAI,gpt-test,', ',OtherProvider,other-model,')
        self.assertEqual(self.confirm(self.preview([another]))['accepted_count'], 1)
        self.assertEqual(self.app.usage_receipts.summary_with_batch_modes(synthetic=True)['receipt_count'], 2)

    def test_reimport_versions_the_preview_but_an_old_request_reads_its_original_batch(self):
        import hashlib
        from business_workflows.store import digest
        a = self.rows()[0]
        b = a.replace(',OpenAI,gpt-test,', ',OtherProvider,other-model,')
        content = HEADER + '\n'.join((a, b)) + '\n'
        args = {'filename': 'usage.csv', 'synthetic': True, 'field_mapping': MAPPING}
        body = {**args, 'content_sha256': hashlib.sha256(content.encode()).hexdigest()}
        sha = digest(body)
        legacy_id = 'usage_' + sha[:24]
        legacy = {**body, 'row_count': 2, 'valid': [], 'preview_duplicates': 0,
                  'errors': [{'row': row, 'code': 'usage_receipt_identity_conflict'} for row in (2, 3)]}
        with self.app.core.db() as db:
            db.execute('INSERT INTO usage_receipt_batches VALUES (?,?,?,?,NULL,?)',
                       (legacy_id, sha, json.dumps(legacy), 'rejected', 0))
            db.execute('INSERT INTO usage_receipt_requests VALUES (?,?,?)',
                       ('legacy-preview', digest({'action': 'preview', **body}), legacy_id))
        repeated = self.app.usage_receipts.preview(**args, content=content, idempotency_key='legacy-preview')
        self.assertEqual((repeated['id'], repeated['status']), (legacy_id, 'rejected'))
        replacement = self.confirm(self.preview([a, b]))
        self.assertNotEqual(replacement['id'], legacy_id)
        self.assertEqual(replacement['accepted_count'], 2)
        self.assertEqual(self.app.usage_receipts.get(legacy_id), repeated)

    def test_duplicate_receipt_content_is_idempotent_and_changed_content_conflicts(self):
        first = self.confirm(self.preview(self.rows()))
        second = self.confirm(self.preview(self.rows()))
        self.assertEqual(second['id'], first['id'])
        self.assertEqual(first['accepted_count'], 3)
        self.assertEqual(second['accepted_count'], 3)
        changed = self.rows()
        changed[0] = changed[0].replace('0.12', '0.13')
        batch = self.confirm(self.preview(changed))
        self.assertEqual(batch['accepted_count'], 0)
        self.assertEqual(batch['duplicate_count'], 2)
        self.assertEqual(batch['quarantined_count'], 1)
        self.assertEqual(
            batch['quarantined'][0]['code'], 'usage_existing_receipt_conflict'
        )

    def test_tools_are_registered_with_expected_read_only_boundary(self):
        import mcp_server
        from service import TOOLS
        names = {item[0] for item in TOOLS}
        for name in (
            'commerce_usage_preview',
            'commerce_usage_get',
            'commerce_usage_list',
            'commerce_usage_confirm',
            'commerce_usage_summary',
        ):
            self.assertIn(name, names)
        self.assertEqual(
            {
                'commerce_usage_get',
                'commerce_usage_list',
                'commerce_usage_summary',
            },
            set(mcp_server.USAGE_READ_ONLY),
        )

    def test_listing_filters_mode_before_applying_its_limit(self):
        def document(synthetic, index):
            return {
                'filename': f'{index}.csv',
                'content_sha256': '0' * 64,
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
                    'INSERT INTO usage_receipt_batches VALUES (?,?,?,?,NULL,?)',
                    (
                        f'real-{index}',
                        'a' * 64,
                        json.dumps(document(False, index)),
                        'confirmed',
                        index,
                    ),
                )
            db.execute(
                'INSERT INTO usage_receipt_batches VALUES (?,?,?,?,NULL,?)',
                (
                    'synthetic-one',
                    'b' * 64,
                    json.dumps(document(True, 999)),
                    'confirmed',
                    1000,
                ),
            )
        items = self.app.invoke(
            'commerce_usage_list', {'synthetic': True}, 'test'
        )['items']
        self.assertEqual([item['id'] for item in items], ['synthetic-one'])


if __name__ == '__main__':
    unittest.main()
