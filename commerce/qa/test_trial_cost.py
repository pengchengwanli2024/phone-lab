"""Direct unit tests for trial_cost.py five-topic price-floor assessment and validation."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import trial_cost


def valid_fixture():
    scope = 'a' * 64
    quote_sha = 'b' * 64
    quotes = [{
        'quote_id': 'q1', 'sha256': quote_sha, 'status': 'READY_FOR_SELECTION',
        'scope_current': True, 'intact': True,
        'fields': {'currency': 'CNY', 'purchase_cost': 3.2, 'moq': 60, 'packaging': {'units_per_pack': 60}},
    }]
    supply = {'intact': True, 'payload': {'quote_ref': {'quote_id': 'q1', 'sha256': quote_sha}}}
    proposal = {'currency': 'RUB', 'trial_quantity': 60, 'trial_budget': 30000, 'min_contribution_rate': '0.15'}
    def doc(topic, extra):
        return {
            'id': 'ev_' + topic, 'kind': 'document', 'label': trial_cost.TITLES[topic],
            'archived': False, 'fresh': True, 'recent': True, 'review_state': 'checked',
            'valid_until': '2027-06-01T00:00:00Z', 'url': 'https://example.com/' + topic,
            'cost_basis': {'topic': topic, 'scope': scope, 'quote_sha256': quote_sha,
                           'currency': 'RUB', 'quantity': 60, **extra},
        }
    sources = [
        doc('shipping', {'direct': 110, 'pack': 5, 'other': 0}),
        doc('fx', {'from_currency': 'CNY', 'rate': 13.5}),
        doc('fees', {'percent': 18, 'fixed': 25, 'min_price': 200, 'max_price': 800}),
        doc('returns', {'percent': 5, 'loss': 120}),
    ]
    return sources, proposal, quotes, supply, scope


class TrialCostTests(unittest.TestCase):
    def test_original_source_required_for_ozon_basis(self):
        sources, proposal, quotes, supply, scope = valid_fixture()
        shipping = sources[0]
        shipping.update(url='', notes='Synthetic summary only')
        result = trial_cost.assessment(sources, proposal, quotes, supply, scope, require_original=True)
        self.assertEqual(result['status'], 'HOLD')
        self.assertIn('原始凭据', result['rows'][1]['reason'])
        shipping['images'] = [{'role':'generated', 'media_id':'synthetic-generated'}]
        result = trial_cost.assessment(sources, proposal, quotes, supply, scope, require_original=True)
        self.assertFalse(result['rows'][1]['ready'])
        shipping['images'] = [{'role':'document', 'media_id':'synthetic-document'}]
        result = trial_cost.assessment(sources, proposal, quotes, supply, scope, require_original=True)
        self.assertEqual(result['status'], 'CONDITIONAL')
    def test_all_five_topics_verified_yield_conditional_price_floor(self):
        sources, proposal, quotes, supply, scope = valid_fixture()
        res = trial_cost.assessment(sources, proposal, quotes, supply, scope)
        self.assertEqual(res['status'], 'CONDITIONAL')
        self.assertTrue(all(r['ready'] for r in res['rows']))
        self.assertIsNotNone(res['minimum_price'])
        self.assertEqual(res['minimum_order'], 60)
        self.assertEqual(res['goods_budget_status'], 'goods_only_within_budget')

    def test_missing_or_unreviewed_or_changed_quote_holds_with_specific_reason(self):
        sources, proposal, quotes, supply, scope = valid_fixture()
        # Unreviewed shipping
        s_unrev = deepcopy(sources)
        s_unrev[0]['review_state'] = 'unreviewed'
        r1 = trial_cost.assessment(s_unrev, proposal, quotes, supply, scope)
        self.assertEqual(r1['status'], 'HOLD')
        ship_row = next(r for r in r1['rows'] if r['topic'] == 'shipping')
        self.assertFalse(ship_row['ready'])
        self.assertIn('待人工核对', ship_row['reason'])

        # Quote hash changed
        s_stale = deepcopy(sources)
        s_stale[1]['cost_basis']['quote_sha256'] = 'c' * 64
        r2 = trial_cost.assessment(s_stale, proposal, quotes, supply, scope)
        self.assertEqual(r2['status'], 'HOLD')
        fx_row = next(r for r in r2['rows'] if r['topic'] == 'fx')
        self.assertIn('报价版本已变化', fx_row['reason'])

    def test_validate_rejects_malformed_cost_basis(self):
        for bad in (
            None, {}, {'topic': 'unknown'},
            {'topic': 'fx', 'extra': 1},
            {'topic': 'fx', 'scope': 'bad-sha'},
            {'topic': 'fx', 'currency': 'rub'},
            {'topic': 'fees', 'percent': 120},
            {'topic': 'fx', 'quantity': 0},
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, '^evidence_invalid_'):
                trial_cost.validate(bad)


if __name__ == '__main__':
    unittest.main()
