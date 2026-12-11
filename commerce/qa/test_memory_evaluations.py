"""Deterministic memory retrieval evaluation remains scoped and source-aware."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce, TOOLS


class MemoryEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.temp.name)
        self.counter = 0
        self.context = {
            'module': 'products',
            'demo': True,
            'platform': 'ozon',
            'store_id': 'ozon-demo',
            'market': 'RU',
            'entity': {'kind': 'product', 'id': 'product-one'},
        }

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.temp.cleanup()

    def source(self, *, synthetic=True, store=None, subject=None, value='cotton material'):
        self.counter += 1
        store = store or ('ozon-demo' if synthetic else 'real-store')
        subject = subject or 'product-one'
        doc = self.app.business.template('facts')['document']
        doc.update(
            synthetic=synthetic,
            scope={'platform': 'ozon', 'store_ref': store, 'subject_ref': subject},
            records=[{'key': 'material', 'value': value}],
        )
        result = self.app.business.import_source(doc, 'source-' + str(self.counter))
        return result, doc

    def fact(self, source, value='cotton material'):
        self.counter += 1
        fact = self.app.memory.propose(
            value,
            [
                {
                    'source_id': source['source_id'],
                    'version': source['version'],
                    'sha256': source['sha256'],
                    'record_key': 'material',
                    'quote': 'cotton',
                }
            ],
            'fact-' + str(self.counter),
        )
        return self.app.memory.decide(
            'confirm',
            fact['id'],
            fact['revision'],
            fact['sha256'],
            True,
            'confirm-' + str(self.counter),
        )

    def cases(self, expected, forbidden=()):
        return [
            {
                'id': 'material-query',
                'query': 'cotton',
                'expected_ids': [expected],
                'forbidden_ids': list(forbidden),
            }
        ]

    def prepare(self, cases, *, context=None, key='prepare'):
        return self.app.invoke(
            'commerce_memory_evaluation_prepare',
            {
                'context': context or self.context,
                'cases': cases,
                'confirmed': True,
                'idempotency_key': key,
            },
            'test',
        )

    def execute(self, evaluation, key='run'):
        return self.app.invoke(
            'commerce_memory_evaluation_run',
            {
                'evaluation_id': evaluation['id'],
                'expected_revision': evaluation['revision'],
                'confirmed': True,
                'idempotency_key': key,
            },
            'test',
        )

    def test_expected_scoped_fact_passes_deterministic_retrieval(self):
        source, _ = self.source()
        fact = self.fact(source)
        evaluation = self.prepare(self.cases(fact['id']))
        self.assertEqual(evaluation['status'], 'ready')
        self.assertEqual(evaluation['sample_kind'], 'synthetic')
        result = self.execute(evaluation)
        self.assertEqual(result['status'], 'passed_deterministic_retrieval')
        self.assertEqual(result['counts'], {'cases': 1, 'passed': 1, 'failed': 0})
        self.assertEqual(result['quality_scope'], 'deterministic_retrieval_not_semantic_business_quality')
        self.assertFalse(result['model_called'])
        self.assertFalse(result['external_execution_allowed'])

    def test_missing_expected_or_forbidden_hit_needs_review(self):
        source, _ = self.source()
        fact = self.fact(source)
        evaluation = self.prepare(self.cases('memory_missing', forbidden=[fact['id']]))
        result = self.execute(evaluation)
        self.assertEqual(result['status'], 'needs_review')
        self.assertEqual(result['results'][0]['missing_expected_ids'], ['memory_missing'])
        self.assertEqual(result['results'][0]['forbidden_hit_ids'], [fact['id']])

    def test_synthetic_and_real_evaluations_are_listed_separately(self):
        synthetic_source, _ = self.source()
        synthetic_fact = self.fact(synthetic_source)
        real_source, _ = self.source(synthetic=False, store='real-store', subject='real-product')
        real_fact = self.fact(real_source)
        synthetic = self.prepare(self.cases(synthetic_fact['id']))
        real_context = {
            'module': 'products',
            'demo': False,
            'platform': 'ozon',
            'store_id': 'real-store',
            'market': 'RU',
            'entity': {'kind': 'product', 'id': 'real-product'},
        }
        real = self.prepare(self.cases(real_fact['id']), context=real_context, key='real')
        synthetic_items = self.app.invoke('commerce_memory_evaluation_list', {'synthetic': True}, 'test')
        real_items = self.app.invoke('commerce_memory_evaluation_list', {'synthetic': False}, 'test')
        self.assertEqual([item['id'] for item in synthetic_items['items']], [synthetic['id']])
        self.assertEqual([item['id'] for item in real_items['items']], [real['id']])
        self.assertEqual(real['sample_kind'], 'real')

    def test_source_revision_change_makes_old_evaluation_stale(self):
        source, doc = self.source()
        fact = self.fact(source)
        evaluation = self.execute(self.prepare(self.cases(fact['id'])))
        doc['records'][0]['value'] = 'cotton revised material'
        self.app.business.import_source(doc, 'revision', source['source_id'], 1)
        current = self.app.invoke(
            'commerce_memory_evaluation_get',
            {'evaluation_id': evaluation['id']},
            'test',
        )
        self.assertEqual(current['status'], 'stale')
        self.assertFalse(current['source_or_context_current'])

    def test_scope_failure_confirmation_revision_idempotency_and_tools_are_bounded(self):
        source, _ = self.source()
        fact = self.fact(source)
        with self.assertRaisesRegex(ValueError, 'scope_unavailable'):
            self.prepare(
                self.cases(fact['id']),
                context={**self.context, 'store_id': 'all'},
            )
        with self.assertRaisesRegex(ValueError, 'confirmation_required'):
            self.app.invoke(
                'commerce_memory_evaluation_prepare',
                {
                    'context': self.context,
                    'cases': self.cases(fact['id']),
                    'confirmed': False,
                    'idempotency_key': 'no-confirm',
                },
                'test',
            )
        evaluation = self.prepare(self.cases(fact['id']))
        first = self.execute(evaluation, key='same')
        replay = self.execute(evaluation, key='same')
        self.assertTrue(replay['replayed'])
        self.assertEqual(first['revision'], replay['revision'])
        with self.assertRaisesRegex(ValueError, 'revision_conflict'):
            self.app.invoke(
                'commerce_memory_evaluation_run',
                {
                    'evaluation_id': evaluation['id'],
                    'expected_revision': 1,
                    'confirmed': True,
                    'idempotency_key': 'stale',
                },
                'test',
            )
        names = {row[0] for row in TOOLS}
        for name in (
            'commerce_memory_evaluation_prepare',
            'commerce_memory_evaluation_run',
            'commerce_memory_evaluation_get',
            'commerce_memory_evaluation_list',
        ):
            self.assertIn(name, names)


if __name__ == '__main__':
    unittest.main()
