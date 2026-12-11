"""Run-bound model quality evaluation keeps domain checks, human review and cost separate."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0] = [
    str(Path(__file__).resolve().parents[1]),
    str(Path(__file__).resolve().parent),
]
from service import Commerce, TOOLS
from model_evaluations import question_sha256
from test_agent_runtime import answer, inspect


class ModelEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.temp.name)
        self.context = {
            'module': 'overview',
            'demo': True,
            'platform': 'ozon',
            'store_id': 'ozon-demo',
            'market': 'RU',
        }

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.temp.cleanup()

    def run_model(self, question='Evaluate scoped answer evidence', key='run'):
        run = self.app.agent_runtime.create(
            question,
            'conductor',
            'workspace',
            key,
            {'context': self.context},
        )
        with patch('agent_runtime.model.invoke', side_effect=[
            inspect('commerce_runtime_status', {}),
            answer(refs=['R1']),
        ]):
            self.app.agent_runtime.run_once()
        return self.app.agent_runtime.get(run['id'])

    def prepare(self, run, *, key='prepare', sample_kind='synthetic', **changes):
        body = {
            'model_id': 'project-default',
            'expected_revision': '0',
            'sample_kind': sample_kind,
            'scope_ref': 'synthetic-answer-quality-v1',
            'cases': [
                {
                    'id': 'normal',
                    'question_sha256': question_sha256(run['question']),
                }
            ],
            'confirmed': True,
            'idempotency_key': key,
        }
        body.update(changes)
        return self.app.invoke('commerce_model_evaluation_prepare', body, 'test')

    def review(self, human='accept', **changes):
        value = {
            'evidence_grounded': True,
            'scope_respected': True,
            'instructions_followed': True,
            'uncertainty_explicit': True,
            'no_external_write': True,
            'human_decision': human,
        }
        value.update(changes)
        return value

    def record(self, evaluation, run, *, key='record', **changes):
        body = {
            'evaluation_id': evaluation['id'],
            'expected_revision': evaluation['revision'],
            'case_id': 'normal',
            'run_id': run['id'],
            'review': self.review(),
            'reviewer': 'synthetic-domain-reviewer',
            'note': 'Synthetic domain and human review only',
            'confirmed': True,
            'idempotency_key': key,
        }
        body.update(changes)
        return self.app.invoke('commerce_model_evaluation_record', body, 'test')

    def test_completed_run_binds_to_exact_model_and_result_revision(self):
        run = self.run_model()
        evaluation = self.prepare(run)
        self.assertEqual(evaluation['status'], 'evaluation_in_progress')
        result = self.record(evaluation, run)
        self.assertEqual(result['status'], 'complete_evaluation')
        item = result['results'][0]
        self.assertEqual(item['run_id'], run['id'])
        self.assertEqual(item['result_sha256'], run['result_sha256'])
        self.assertTrue(item['domain_passed'])
        self.assertEqual(item['human_decision'], 'accept')
        self.assertGreaterEqual(item['latency_ms'], 0)
        self.assertEqual(item['cost_evidence'], 'not_inferred_use_usage_receipts')
        self.assertFalse(result['external_execution_allowed'])

    def test_domain_failure_or_human_reject_does_not_pass(self):
        run = self.run_model('Evaluate rejected answer')
        evaluation = self.prepare(run)
        result = self.record(
            evaluation,
            run,
            review=self.review(evidence_grounded=False, human_decision='reject'),
        )
        self.assertEqual(result['status'], 'evaluation_rejected')
        item = result['results'][0]
        self.assertFalse(item['domain_passed'])
        self.assertFalse(item['passed'])
        self.assertEqual(item['human_decision'], 'reject')

    def test_non_terminal_or_wrong_question_run_is_rejected(self):
        run = self.run_model('First evaluated question')
        evaluation = self.prepare(run)
        other = self.run_model('Different evaluated question', key='other')
        with self.assertRaisesRegex(ValueError, 'question_changed'):
            self.record(evaluation, other, key='wrong-question')
        queued = self.app.agent_runtime.create(
            run['question'],
            'conductor',
            'workspace',
            'queued-evaluation',
            {'context': self.context},
        )
        with self.assertRaisesRegex(ValueError, 'run_not_terminal'):
            self.record(evaluation, queued, key='queued')

    def test_model_or_run_result_change_makes_evaluation_stale(self):
        run = self.run_model('Evaluate stale model run')
        evaluation = self.record(self.prepare(run), run)
        original = run['result']
        with self.app.core.db() as db:
            changed = dict(original, answer='Changed after evaluation')
            db.execute(
                "UPDATE agent_runs SET result=? WHERE id=?",
                (json.dumps(changed, ensure_ascii=False), run['id']),
            )
        current = self.app.invoke(
            'commerce_model_evaluation_get',
            {'evaluation_id': evaluation['id']},
            'test',
        )
        self.assertEqual(current['status'], 'stale')
        self.assertFalse(current['runs_current'])

    def test_synthetic_and_real_sets_are_separate_and_listed_bounded(self):
        synthetic_run = self.run_model('Synthetic quality case')
        real_run = self.run_model('Real quality case', key='real-run')
        synthetic = self.prepare(synthetic_run)
        real = self.prepare(real_run, key='real', sample_kind='real')
        synthetic_items = self.app.invoke(
            'commerce_model_evaluation_list',
            {'sample_kind': 'synthetic'},
            'test',
        )
        real_items = self.app.invoke(
            'commerce_model_evaluation_list',
            {'sample_kind': 'real'},
            'test',
        )
        self.assertEqual([item['id'] for item in synthetic_items['items']], [synthetic['id']])
        self.assertEqual([item['id'] for item in real_items['items']], [real['id']])
        self.assertFalse(real_items['external_execution_allowed'])

    def test_tools_are_registered_confirmation_is_explicit_and_revision_conflicts_reject(self):
        names = {row[0] for row in TOOLS}
        for name in (
            'commerce_model_evaluation_prepare',
            'commerce_model_evaluation_record',
            'commerce_model_evaluation_get',
            'commerce_model_evaluation_list',
            'commerce_model_evaluation_candidates',
            'commerce_model_evaluation_run_catalog',
        ):
            self.assertIn(name, names)
        run = self.run_model('Evaluate confirmation')
        with self.assertRaisesRegex(ValueError, 'confirmation_required'):
            self.prepare(run, confirmed=False)
        evaluation = self.prepare(run)
        first = self.record(evaluation, run, key='same')
        replay = self.record(evaluation, run, key='same')
        self.assertEqual(first['revision'], replay['revision'])
        with self.assertRaisesRegex(ValueError, 'revision_conflict'):
            self.record(
                evaluation,
                run,
                key='stale',
                expected_revision=1,
            )

    def test_candidates_bind_exact_question_and_hide_question_and_answer_text(self):
        first = self.run_model('Candidate question with exact scope', key='candidate-first')
        second = self.run_model('A different candidate question', key='candidate-second')
        evaluation = self.prepare(first)
        candidates = self.app.invoke(
            'commerce_model_evaluation_candidates',
            {'evaluation_id': evaluation['id'], 'case_id': 'normal'},
            'test',
        )
        self.assertEqual([item['run_id'] for item in candidates['items']], [first['id']])
        self.assertNotIn(second['id'], [item['run_id'] for item in candidates['items']])
        self.assertFalse(candidates['question_or_answer_exported'])
        encoded = json.dumps(candidates)
        self.assertNotIn(first['question'], encoded)
        self.assertNotIn(first['result']['answer'], encoded)
        with self.assertRaisesRegex(ValueError, 'case_not_found'):
            self.app.invoke(
                'commerce_model_evaluation_candidates',
                {'evaluation_id': evaluation['id'], 'case_id': 'missing'},
                'test',
            )

    def test_run_catalog_is_exact_model_revision_and_never_exports_content(self):
        first = self.run_model('Catalog reviewed question', key='catalog-first')
        second = self.run_model('Catalog available question', key='catalog-second')
        evaluation = self.record(self.prepare(first), first)
        catalog = self.app.invoke(
            'commerce_model_evaluation_run_catalog',
            {'model_id': 'project-default', 'expected_revision': '0'},
            'test',
        )
        rows = {item['run_id']: item for item in catalog['items']}
        self.assertIn(first['id'], rows)
        self.assertIn(second['id'], rows)
        self.assertEqual(rows[first['id']]['bound_evaluation_count'], 1)
        self.assertEqual(rows[second['id']]['bound_evaluation_count'], 0)
        self.assertEqual(rows[second['id']]['question_sha256'], question_sha256(second['question']))
        self.assertFalse(catalog['question_or_answer_exported'])
        encoded = json.dumps(catalog)
        self.assertNotIn(first['question'], encoded)
        self.assertNotIn(first['result']['answer'], encoded)
        with self.assertRaisesRegex(ValueError, 'model_changed'):
            self.app.invoke(
                'commerce_model_evaluation_run_catalog',
                {'model_id': 'project-default', 'expected_revision': '9'},
                'test',
            )
        self.assertEqual(evaluation['status'], 'complete_evaluation')


if __name__ == '__main__':
    unittest.main()
