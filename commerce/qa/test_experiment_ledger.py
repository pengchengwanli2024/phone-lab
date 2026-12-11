"""Durable local growth experiment design, observations and evaluation."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from commerce_core import Core
from experiment_ledger import ExperimentLedger
from research import canonical


def design(**changes):
    value = {
        'subject': 'Synthetic storage box', 'case_id': None, 'platform': 'ozon', 'market': 'RU',
        'store_ref': 'synthetic-store', 'hypothesis': 'A clearer main image increases conversion.',
        'primary_metric': 'conversion_rate', 'changed_variable': 'main_image',
        'higher_is_better': True, 'baseline_label': 'Current image', 'variant_label': 'Clearer image',
        'audience': 'Synthetic visitors assigned to the same listing', 'planned_start': '2026-12-01',
        'planned_end': '2026-12-14', 'min_sample_per_arm': 100, 'budget_cap': None,
        'budget_currency': None, 'source_ref': 'synthetic:experiment-brief',
    }
    value.update(changes)
    return value


class ExperimentLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = ExperimentLedger(Core(Path(self.temp.name) / 'state.sqlite'))

    def tearDown(self):
        self.temp.cleanup()

    def create(self, key='create', **changes):
        return self.app.save(design(**changes), expected_revision=0, idempotency_key=key)

    def frozen(self, key='create', **changes):
        value = self.create(key, **changes)
        return self.app.freeze(value['id'], expected_revision=value['revision'],
                               idempotency_key=key + '-freeze', confirmed=True)

    def observe(self, value, stage, trials, successes, key, **changes):
        args = dict(experiment_id=value['id'], stage=stage, trials=trials, successes=successes,
                    period_start='2026-12-01', period_end='2026-12-07',
                    source_ref='synthetic:' + stage + '-export', expected_revision=value['revision'],
                    idempotency_key=key)
        args.update(changes)
        return self.app.observe(**args)

    def scoped(self, *, anchor='synthetic-store', mapped=None):
        core = self.app.core
        with core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS org_cases(id TEXT PRIMARY KEY,connection TEXT,row_key TEXT,scope TEXT)')
        registry = SimpleNamespace(for_case=lambda _, *, db: mapped) if mapped is not None else None
        self.app = ExperimentLedger(SimpleNamespace(core=core, product_workspace=object(), product_identity=registry,
                                                     live=SimpleNamespace(config=lambda: {'connection_id': 'synthetic-store'})))
        self.put_case(anchor=anchor)
        return self.app

    def put_case(self, *, anchor='synthetic-store', **scope_changes):
        scope = {'synthetic': True, 'platform': 'ozon', 'market': 'RU', 'sku': 'FIXTURE-ONE', 'product_id': 'fixture-product'}
        scope.update(scope_changes)
        with self.app.core.db() as db:
            db.execute('INSERT OR REPLACE INTO org_cases VALUES (?,?,?,?)', ('synthetic-case', anchor, 'fixture-row', canonical(scope)))

    def test_draft_create_update_and_idempotent_replay(self):
        created = self.create()
        self.assertEqual((created['status'], created['revision'], created['evaluation']['status']), ('draft', 1, 'HOLD'))
        replay = self.app.save(design(), expected_revision=0, idempotency_key='create')
        self.assertEqual(replay, created)
        updated = self.app.save(design(hypothesis='Updated synthetic hypothesis.'), experiment_id=created['id'],
                                expected_revision=1, idempotency_key='update')
        self.assertEqual(updated['revision'], 2)
        self.assertIn('Updated synthetic', updated['design']['hypothesis'])
        with self.assertRaisesRegex(ValueError, 'experiment_idempotency_conflict'):
            self.app.save(design(hypothesis='Different request.'), expected_revision=0, idempotency_key='create')
        with self.assertRaisesRegex(ValueError, 'experiment_revision_conflict'):
            self.app.save(design(), experiment_id=created['id'], expected_revision=1, idempotency_key='stale')

    def test_freeze_requires_confirmation_and_makes_design_immutable(self):
        created = self.create()
        with self.assertRaisesRegex(ValueError, 'experiment_freeze_confirmation_required'):
            self.app.freeze(created['id'], expected_revision=1, idempotency_key='freeze', confirmed=False)
        frozen = self.app.freeze(created['id'], expected_revision=1, idempotency_key='freeze', confirmed=True)
        self.assertEqual(frozen['status'], 'frozen')
        self.assertEqual(frozen['design_sha256'], created['design_sha256'])
        with self.assertRaisesRegex(ValueError, 'experiment_frozen_immutable'):
            self.app.save(design(), experiment_id=created['id'], expected_revision=2, idempotency_key='edit-frozen')

    def test_observations_require_freeze_and_complete_both_arms(self):
        created = self.create()
        with self.assertRaisesRegex(ValueError, 'experiment_not_frozen'):
            self.observe(created, 'baseline', 100, 10, 'too-early')
        frozen = self.frozen()
        baseline = self.observe(frozen, 'baseline', 1000, 100, 'baseline')
        self.assertEqual(baseline['evaluation']['status'], 'HOLD')
        variant = self.observe(baseline, 'variant', 1000, 150, 'variant',
                               period_start='2026-12-08', period_end='2026-12-14')
        self.assertEqual(variant['evaluation']['status'], 'EVALUATED')
        self.assertEqual(variant['evaluation']['evaluation']['outcome'], 'VARIANT_FAVORED')
        self.assertTrue(variant['evaluation']['decision_ready'])

    def test_overlap_outside_period_and_missing_budget_are_blocked(self):
        frozen = self.frozen(budget_cap=500, budget_currency='CNY')
        with self.assertRaisesRegex(ValueError, 'experiment_budget_spent_required'):
            self.observe(frozen, 'baseline', 1000, 100, 'baseline-missing-budget')
        baseline = self.observe(frozen, 'baseline', 1000, 100, 'baseline', budget_spent=100)
        with self.assertRaisesRegex(ValueError, 'experiment_period_overlap'):
            self.observe(baseline, 'baseline', 100, 10, 'overlap', budget_spent=10)
        with self.assertRaisesRegex(ValueError, 'experiment_period_outside_design'):
            self.observe(baseline, 'variant', 100, 10, 'outside', period_start='2026-11-30',
                         period_end='2026-12-14', budget_spent=10)

    def test_budget_interference_and_small_samples_never_become_ready(self):
        frozen = self.frozen(budget_cap=100, budget_currency='CNY')
        baseline = self.observe(frozen, 'baseline', 1000, 100, 'baseline', budget_spent=80,
                                external_interference=['platform campaign'])
        variant = self.observe(baseline, 'variant', 1000, 150, 'variant', budget_spent=80,
                               period_start='2026-12-08', period_end='2026-12-14')
        self.assertEqual(variant['evaluation']['evaluation']['outcome'], 'VARIANT_FAVORED')
        self.assertFalse(variant['evaluation']['decision_ready'])
        self.assertIn('EXTERNAL_INTERFERENCE', variant['evaluation']['blocking_reasons'])
        self.assertIn('BUDGET_CAP_EXCEEDED', variant['evaluation']['blocking_reasons'])

    def test_unknown_budget_and_scope_isolation(self):
        frozen = self.frozen(budget_cap=100, budget_currency='CNY')
        baseline = self.observe(frozen, 'baseline', 1000, 100, 'baseline', budget_spent=10)
        variant = self.observe(baseline, 'variant', 1000, 150, 'variant', budget_spent=10,
                               period_start='2026-12-08', period_end='2026-12-14')
        self.assertTrue(variant['evaluation']['decision_ready'])
        self.assertEqual(self.app.list(demo=True)['items'], [])
        with self.assertRaisesRegex(ValueError, 'experiment_not_found'):
            self.app.get(variant['id'], demo=True)

    def test_repeated_observation_replays_and_conflicting_key_is_rejected(self):
        frozen = self.frozen()
        args = dict(experiment_id=frozen['id'], stage='baseline', trials=100, successes=10,
                    period_start='2026-12-01', period_end='2026-12-07',
                    source_ref='synthetic:baseline', expected_revision=frozen['revision'],
                    idempotency_key='baseline')
        first = self.app.observe(**args)
        self.assertEqual(self.app.observe(**args), first)
        with self.assertRaisesRegex(ValueError, 'experiment_idempotency_conflict'):
            self.app.observe(**{**args, 'successes': 11})

    def test_selected_product_matches_mode_market_and_exact_store(self):
        app = self.scoped()
        saved = app.save(design(case_id='synthetic-case', store_ref='ozon-live'), demo=True, expected_revision=0,
                         idempotency_key='bound-case')
        self.assertEqual(saved['design']['case_id'], 'synthetic-case')
        self.assertEqual(saved['case_binding']['snapshot']['store_ref'], 'synthetic-store')
        with self.assertRaisesRegex(ValueError, 'experiment_case_store_mismatch'):
            app.save(design(case_id='synthetic-case', store_ref='other-store'), demo=True, idempotency_key='wrong-store')
        with self.assertRaisesRegex(ValueError, 'experiment_case_scope_mismatch'):
            app.save(design(case_id='synthetic-case'), demo=False, expected_revision=0,
                     idempotency_key='wrong-mode')
        with self.assertRaisesRegex(ValueError, 'experiment_case_scope_mismatch'):
            app.save(design(case_id='synthetic-case', market='US'), demo=True, expected_revision=0,
                     idempotency_key='wrong-market')
        with self.assertRaisesRegex(ValueError, 'experiment_case_not_found'):
            app.save(design(case_id='missing-case'), demo=True, expected_revision=0,
                     idempotency_key='missing-case')
        self.put_case(anchor='other-store')
        self.assertEqual(app.get(saved['id'], demo=True)['case_binding']['status'], 'stale')
        self.assertEqual(app.save(design(case_id='synthetic-case', store_ref='ozon-live'), demo=True, expected_revision=0,
                                  idempotency_key='bound-case'), saved)

    def test_freeze_requires_saved_identity_and_allows_reviewed_draft_revision(self):
        app = self.scoped()
        inputs = design(case_id='synthetic-case')
        created = app.save(inputs, demo=True, idempotency_key='bind')
        self.put_case(sku='FIXTURE-TWO')
        with self.assertRaisesRegex(ValueError, 'experiment_case_basis_changed'):
            app.freeze(created['id'], demo=True, expected_revision=1, idempotency_key='freeze', confirmed=True)
        updated = app.save(inputs, demo=True, experiment_id=created['id'], expected_revision=1, idempotency_key='bind-again')
        self.assertEqual(updated['case_binding']['snapshot']['sku'], 'FIXTURE-TWO')
        frozen = app.freeze(created['id'], demo=True, expected_revision=2, idempotency_key='freeze', confirmed=True)
        self.assertEqual(frozen['case_binding'], updated['case_binding'])

    def test_frozen_identity_drift_keeps_observations_but_blocks_new_records_and_decisions(self):
        app = self.scoped()
        created = app.save(design(case_id='synthetic-case'), demo=True, idempotency_key='bind')
        frozen = app.freeze(created['id'], demo=True, expected_revision=1, idempotency_key='freeze', confirmed=True)
        baseline = self.observe(frozen, 'baseline', 1000, 100, 'baseline', demo=True)
        observed = self.observe(baseline, 'variant', 1000, 150, 'variant', demo=True)
        self.assertTrue(observed['evaluation']['decision_ready'])
        self.put_case(label='Renamed in inventory')
        self.assertTrue(app.get(created['id'], demo=True)['evaluation']['decision_ready'])
        self.put_case(product_id='changed-platform-product')
        stale = app.list(demo=True)['items'][0]
        self.assertEqual(stale['case_binding']['snapshot'], frozen['case_binding']['snapshot'])
        self.assertEqual(stale['observations'], observed['observations'])
        self.assertFalse(stale['evaluation']['decision_ready'])
        self.assertIn('experiment_case_basis_changed', stale['evaluation']['blocking_reasons'])
        self.assertEqual(stale['evaluation']['source_sha256'], observed['evaluation']['source_sha256'])
        with self.assertRaisesRegex(ValueError, 'experiment_case_basis_changed'):
            self.observe(observed, 'variant', 100, 15, 'later', demo=True, period_start='2026-12-08', period_end='2026-12-14')
        self.assertEqual(self.observe(baseline, 'variant', 1000, 150, 'variant', demo=True), observed)
        with app.core.db() as db:
            db.execute('DELETE FROM growth_experiment_case_bindings WHERE experiment_id=?', (created['id'],))
        legacy = app.get(created['id'], demo=True)
        self.assertEqual(legacy['case_binding']['status'], 'missing')
        self.assertEqual(legacy['observations'], observed['observations'])
        self.assertFalse(legacy['evaluation']['decision_ready'])

    def test_unanchored_research_requires_current_explicit_product_mapping(self):
        mapping = {'status': 'active', 'target_store_ref': 'synthetic-store', 'target_case_id': 'inventory-target',
                   'target_sku': 'MAPPED-SKU', 'target_product_id': 'mapped-product', 'mapping_sha256': 'a' * 64, 'revision': 1}
        app = self.scoped(anchor='', mapped=mapping)
        self.put_case(anchor='', origin='research_candidate_not_inventory', research_task_id='research-task')
        created = app.save(design(case_id='synthetic-case', store_ref='ozon-live'), demo=True, idempotency_key='mapped')
        self.assertEqual(created['case_binding']['snapshot']['target_case_id'], 'inventory-target')
        mapping['status'] = 'withdrawn'
        self.assertEqual(app.get(created['id'], demo=True)['case_binding']['status'], 'stale')
        with self.assertRaisesRegex(ValueError, 'experiment_case_store_unresolved'):
            app.save(design(case_id='synthetic-case', store_ref='ozon-live'), demo=True, idempotency_key='withdrawn')


if __name__ == '__main__':
    unittest.main()
