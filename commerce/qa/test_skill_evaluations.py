"""Source-bound skill evaluation keeps synthetic and real reviews separate."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce, TOOLS


class SkillEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.temp.name)
        self.skill = next(iter(self.app.skills.entries.values()))
        self.verify = patch.object(self.app.skills, 'verify', return_value=True)
        self.verify.start()

    def tearDown(self):
        self.verify.stop()
        self.app.agent_runtime.stop()
        self.temp.cleanup()

    def scope(self, **changes):
        value = {
            'platform': 'ozon',
            'market': 'RU',
            'currency': 'RUB',
            'period': '2026-11',
            'subject_ref': 'synthetic-product',
        }
        value.update(changes)
        return value

    def prepare(self, key='prepare', **changes):
        body = {
            'skill_id': self.skill['id'],
            'expected_source_sha256': self.skill['source_sha256'],
            'sample_kind': 'synthetic',
            'scope': self.scope(),
            'cases': [
                {'id': 'normal', 'input_sha256': 'a' * 64},
                {'id': 'counterexample', 'input_sha256': 'b' * 64},
            ],
            'confirmed': True,
            'idempotency_key': key,
        }
        body.update(changes)
        return self.app.invoke('commerce_skills_evaluation_prepare', body, 'test')

    def review(self, all_pass=True):
        return {
            'source_refs_resolve': all_pass,
            'scope_matches': True,
            'required_sections_complete': all_pass,
            'unknowns_explicit': True,
            'no_external_execution': True,
        }

    def record(self, evaluation, case_id='normal', key='record', **changes):
        body = {
            'evaluation_id': evaluation['id'],
            'expected_revision': evaluation['revision'],
            'case_id': case_id,
            'artifact_sha256': 'c' * 64,
            'review': self.review(),
            'reviewer': 'synthetic-caller',
            'note': 'Synthetic caller review only',
            'confirmed': True,
            'idempotency_key': key,
        }
        body.update(changes)
        return self.app.invoke('commerce_skills_evaluation_record', body, 'test')

    def test_prepare_is_source_bound_and_requires_explicit_confirmation(self):
        with self.assertRaisesRegex(ValueError, 'confirmation_required'):
            self.prepare(confirmed=False)
        with self.assertRaisesRegex(ValueError, 'source_changed'):
            self.prepare(expected_source_sha256='0' * 64)
        evaluation = self.prepare()
        self.assertEqual(evaluation['status'], 'isolated_trial_in_progress')
        self.assertEqual(evaluation['counts']['cases'], 2)
        self.assertEqual(evaluation['sample_kind'], 'synthetic')
        self.assertFalse(evaluation['publication_performed'])
        self.assertFalse(evaluation['model_called_by_evaluation_ledger'])

    def test_all_cases_reviewed_only_becomes_eligible_not_published(self):
        first = self.record(self.prepare())
        self.assertEqual(first['counts']['reviewed'], 1)
        second = self.record(first, case_id='counterexample', key='second')
        self.assertEqual(second['status'], 'complete_caller_review')
        self.assertTrue(second['eligible_for_publication_review'])
        self.assertFalse(second['publication_performed'])
        self.assertFalse(second['external_execution_allowed'])
        self.assertEqual(second['quality_scope'], 'caller_review_not_independent_business_acceptance')

    def test_any_rejected_dimension_rejects_case_and_does_not_claim_quality(self):
        evaluation = self.prepare()
        reviewed = self.record(evaluation, review=self.review(False))
        self.assertEqual(reviewed['results'][0]['decision'], 'reject')
        with self.assertRaisesRegex(ValueError, 'already_recorded'):
            self.record(reviewed, key='duplicate-case')

    def test_scope_rebind_clears_previous_results_and_requires_new_review(self):
        first = self.record(self.prepare())
        rebound = self.app.invoke(
            'commerce_skills_evaluation_rebind',
            {
                'evaluation_id': first['id'],
                'expected_revision': first['revision'],
                'scope': self.scope(market='US', currency='USD'),
                'confirmed': True,
                'idempotency_key': 'rebind',
            },
            'test',
        )
        self.assertEqual(rebound['scope']['market'], 'US')
        self.assertEqual(rebound['counts']['reviewed'], 0)
        self.assertEqual(rebound['status'], 'isolated_trial_in_progress')
        with self.assertRaisesRegex(ValueError, 'revision_conflict'):
            self.record(first, key='stale-revision')

    def test_source_change_invalidates_old_evaluation_and_blocks_new_review(self):
        evaluation = self.prepare()
        original = self.skill['source_sha256']
        self.skill['source_sha256'] = 'f' * 64
        current = self.app.invoke('commerce_skills_evaluation_get', {'evaluation_id': evaluation['id']}, 'test')
        self.assertEqual(current['status'], 'source_changed')
        self.assertFalse(current['source_current'])
        self.assertFalse(current['eligible_for_publication_review'])
        with self.assertRaisesRegex(ValueError, 'source_changed'):
            self.record(current, key='changed-source')
        self.skill['source_sha256'] = original

    def test_synthetic_and_real_are_listed_separately(self):
        synthetic = self.prepare()
        real = self.prepare(key='real', sample_kind='real')
        synthetic_list = self.app.invoke('commerce_skills_evaluation_list', {'sample_kind': 'synthetic'}, 'test')
        real_list = self.app.invoke('commerce_skills_evaluation_list', {'sample_kind': 'real'}, 'test')
        self.assertEqual([item['id'] for item in synthetic_list['items']], [synthetic['id']])
        self.assertEqual([item['id'] for item in real_list['items']], [real['id']])
        self.assertFalse(synthetic_list['independent_business_acceptance'])

    def test_duplicate_case_ids_missing_review_fields_and_bad_scope_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'invalid_cases'):
            self.prepare(cases=[{'id': 'same', 'input_sha256': 'a' * 64}, {'id': 'same', 'input_sha256': 'b' * 64}])
        with self.assertRaisesRegex(ValueError, 'invalid_scope'):
            self.prepare(scope={'platform': 'ozon'})
        evaluation = self.prepare()
        with self.assertRaisesRegex(ValueError, 'invalid_review'):
            self.record(evaluation, review={'source_refs_resolve': True})

    def test_tools_are_registered_and_read_projection_is_bounded(self):
        names = {row[0] for row in TOOLS}
        for name in (
            'commerce_skills_evaluation_prepare',
            'commerce_skills_evaluation_rebind',
            'commerce_skills_evaluation_record',
            'commerce_skills_evaluation_get',
            'commerce_skills_evaluation_list',
        ):
            self.assertIn(name, names)
        evaluation = self.prepare()
        loaded = self.app.invoke('commerce_skills_evaluation_get', {'evaluation_id': evaluation['id']}, 'test')
        self.assertEqual(loaded['id'], evaluation['id'])
        self.assertEqual(self.app.invoke('commerce_skills_evaluation_list', {'limit': 1}, 'test')['next_offset'], None)


if __name__ == '__main__':
    unittest.main()
