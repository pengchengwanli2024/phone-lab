"""Versioned SOPs can only be published from current confirmed L2 facts."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
from service import Commerce
from fixture_product_workspace import seed


NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)


class SOPLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.temp.name)
        self.case_id = seed(self.app)
        source = next(item for item in self.app.memory.sources(True)['items']
                      if item['kind'] == 'facts' and item['scope'].get('subject_ref') == self.case_id)
        self.source = self.app.business.source(source['id'])
        record = self.source['document']['records'][0]
        self.quote = str(record.get('value', record.get('text')))
        fact = self.app.memory.propose(
            'Synthetic SOP fact from the current listing source.',
            [{'source_id': self.source['id'], 'version': self.source['version'], 'sha256': self.source['sha256'],
              'record_key': record.get('key', record.get('id')), 'quote': self.quote[:6000]}],
            'sop-fact')
        self.fact = self.app.memory.decide('confirm', fact['id'], fact['revision'], fact['sha256'], True, 'sop-fact-confirm')

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.temp.cleanup()

    def document(self, **changes):
        value = {'title': 'Synthetic listing review SOP', 'purpose': 'Review the exact source before local delivery.',
                 'steps': ['Open the exact source record.', 'Compare the current facts.', 'Record the review decision.'],
                 'applicability': 'Synthetic Ozon RU listing scope only.', 'exclusions': 'Does not approve publishing or ordering.',
                 'owner': 'Synthetic owner', 'effective_from': '2026-11-01', 'effective_until': '2027-11-01',
                 'review_note': 'Synthetic local review only.', 'fact_ids': [self.fact['id']]}
        value.update(changes)
        return value

    def save(self, **changes):
        args = {'document': self.document(), 'demo': True, 'expected_revision': 0, 'idempotency_key': 'save', 'confirmed': False}
        args.update(changes)
        return self.app.sops.save(**args)

    def test_draft_is_source_bound_idempotent_and_not_published(self):
        draft = self.save()
        self.assertEqual((draft['status'], draft['effective_status']), ('draft', 'draft'))
        self.assertEqual(draft['facts'][0]['id'], self.fact['id'])
        self.assertEqual(self.save(), draft)
        with self.assertRaisesRegex(ValueError, 'sop_idempotency_conflict'):
            self.save(document=self.document(title='Different SOP'))

    def test_publish_requires_confirmation_and_becomes_searchable(self):
        draft = self.save()
        with self.assertRaisesRegex(ValueError, 'sop_publish_confirmation_required'):
            self.app.sops.publish(draft['id'], draft['revision'], draft['sha256'], False, 'publish')
        active = self.app.sops.publish(draft['id'], draft['revision'], draft['sha256'], True, 'publish', current=NOW)
        self.assertEqual((active['status'], active['effective_status']), ('active', 'active'))
        self.assertEqual(self.app.sops.search('source', True)['items'][0]['id'], draft['id'])
        self.assertEqual(self.app.sops.search('source', False)['items'], [])

    def test_revision_conflict_expiry_and_fact_change_make_sop_ineffective(self):
        draft = self.save(document=self.document(effective_until='2026-11-28'))
        with self.assertRaisesRegex(ValueError, 'sop_revision_conflict'):
            self.app.sops.publish(draft['id'], draft['revision'] + 1, draft['sha256'], True, 'wrong-revision', current=NOW)
        active = self.app.sops.publish(draft['id'], draft['revision'], draft['sha256'], True, 'publish', current=NOW)
        expired = self.app.sops.get(active['id'], current=NOW)
        self.assertEqual(expired['effective_status'], 'expired')
        self.app.memory.decide('withdraw', self.fact['id'], self.fact['revision'], self.fact['sha256'], True, 'withdraw-fact')
        stale = self.app.sops.get(active['id'], current=NOW)
        self.assertIn(stale['effective_status'], ('expired', 'stale'))
        self.assertIn('sop_fact_changed', stale['invalid_reasons'])

    def test_fact_scope_and_expiry_are_required(self):
        with self.assertRaisesRegex(ValueError, 'invalid_sop_effective_period'):
            self.save(document=self.document(effective_until='2026-10-01'))
        with self.assertRaisesRegex(ValueError, 'invalid_sop_fact_ids'):
            self.save(document=self.document(fact_ids=[]))
        with self.assertRaisesRegex(ValueError, 'sop_facts_not_confirmed'):
            self.save(document=self.document(fact_ids=['missing-fact']))

    def test_withdraw_preserves_history_and_removes_active_result(self):
        draft = self.save()
        active = self.app.sops.publish(draft['id'], draft['revision'], draft['sha256'], True, 'publish', current=NOW)
        withdrawn = self.app.sops.withdraw(active['id'], active['revision'], active['sha256'], True, 'withdraw', 'Synthetic review found a changed method.')
        self.assertEqual((withdrawn['status'], withdrawn['effective_status']), ('withdrawn', 'withdrawn'))
        self.assertEqual( withdrawn['withdraw_reason'], 'Synthetic review found a changed method.')
        self.assertEqual(self.app.sops.search('source', True)['items'], [])
        self.assertFalse(withdrawn['external_execution_allowed'])


if __name__ == '__main__':
    unittest.main()
