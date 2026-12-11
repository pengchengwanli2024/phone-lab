"""Artifact contracts: declared outputs, HOLD semantics and operator-visible gaps."""
from pathlib import Path
import sys
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import test_organization as base

SUPPLY = {'currency': 'CNY', 'purchase_cost': 30, 'lead_time_days': 14,
          'supplier': 'synthetic supplier', 'source_ref': 'synthetic:quote row 2'}
ECONOMICS = {'currency': 'CNY', 'price': 100, 'purchase_cost': 30, 'domestic_shipping': 2,
             'packaging': 1, 'fulfillment_cost': 10, 'electronic_fee': 1,
             'commission_rate': .1, 'payment_rate': .01, 'return_rate': .02, 'ad_rate': .05}


class ArtifactContractTests(base.OrganizationTests):
    def test_s2_and_s3_declare_unique_labelled_outputs_and_a_format(self):
        stages = {s['id']: s for s in self.org.contract['stages']}
        for sid, expected in (('S3', {'currency', 'purchase_cost', 'lead_time_days', 'supplier', 'source_ref'}),
                              ('S2', {'currency', 'price', 'purchase_cost'})):
            stage = stages[sid]
            keys = [o['key'] for o in stage['outputs']]
            self.assertEqual(len(keys), len(set(keys)), sid + ' output keys must be unique')
            self.assertTrue(expected <= set(keys), sid + ' must declare ' + ','.join(sorted(expected)))
            self.assertGreaterEqual(stage['contract_version'], 2)
            self.assertIn('null', stage['format'])
            for output in stage['outputs']:
                self.assertTrue(output['label'].strip())
                self.assertIs(type(output['required']), bool)

    def test_brief_exposes_the_declared_contract_to_the_role(self):
        brief = self.org.brief(self.cid, 'S2')
        self.assertEqual(brief['outputs'], self.org.outputs['S2'])
        self.assertIsInstance(brief['format'], str)
        self.assertEqual(brief['contract_version'], 2)
        self.assertEqual(brief['expected_artifact'], 'economics')
        self.assertEqual(brief['execution'], 'local_draft_only')
        self.assertFalse(brief['role']['allowed'] is None)

    def test_undeclared_fields_are_rejected_but_an_incomplete_draft_is_recordable(self):
        with self.assertRaisesRegex(ValueError, 'invalid_economics_fields'):
            self.org.record(self.cid, 'economics', {**ECONOMICS, 'undocumented_cost': 1}, 'extra-field')
        with self.assertRaisesRegex(ValueError, 'invalid_supply_fields'):
            self.org.record(self.cid, 'supply', {**SUPPLY, 'free_text_note': 'x'}, 'extra-supply')
        draft = dict(ECONOMICS)
        draft.pop('purchase_cost')
        self.org.record(self.cid, 'economics', draft, 'incomplete-draft')
        self.assertNotEqual(self.stage('S2')['status'], 'PASS')
        self.assertTrue(self.stage('S2')['gaps'])

    def test_s3_completeness_follows_the_declared_required_outputs(self):
        self.prepare_research()
        self.org.set_currency(self.cid, 'CNY')
        self.org.record(self.cid, 'supply', SUPPLY, 'complete-supply')
        stage = self.stage('S3')
        declared = {o['key'] for o in self.org.outputs['S3'] if o['required']}
        self.assertTrue(declared <= set(SUPPLY))
        self.assertEqual(stage['status'], 'PASS')
        partial = dict(SUPPLY)
        partial.pop('lead_time_days')
        self.org.record(self.cid, 'supply', partial, 'partial-supply')
        stage = self.stage('S3')
        self.assertNotEqual(stage['status'], 'PASS')
        self.assertIn('交期', ''.join(g['reason'] for g in stage['gaps']))
        self.assertEqual(stage['format'], self.org.contract['stages'][[s['id'] for s in self.org.contract['stages']].index('S3')]['format'])


if __name__ == '__main__':
    unittest.main()
