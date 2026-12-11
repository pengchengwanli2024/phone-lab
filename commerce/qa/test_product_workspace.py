"""Product workspace uses existing identities, artifacts and guarded local writes."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_organization as fixtures
from service import Commerce
from research import canonical


class ProductWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.OrganizationTests()
        self.fixture.setUp()
        self.app = self.fixture.app
        self.case_id = self.fixture.cid

    def tearDown(self):
        self.fixture.tearDown()

    def call(self, suffix, **args):
        return self.app.invoke('commerce_workspace_' + suffix, args, 'test')

    def snapshot(self):
        return self.call('get', case_id=self.case_id)

    def save(self, form, payload, revision=0, source=None):
        return self.call('save', case_id=self.case_id, form=form, payload=payload,
                         expected_revision=revision,
                         expected_source_sha256=source or self.snapshot()['source_sha256'])

    def test_snapshot_preserves_case_and_missing_facts_without_writes(self):
        listed = self.call('list')
        self.assertEqual(listed['items'][0]['id'], self.case_id)
        value = self.snapshot()
        self.assertEqual(value['case']['id'], self.case_id)
        self.assertIsNone(value['artifacts']['research'])
        self.assertEqual(value['calculation']['status'], 'HOLD')
        self.assertIsNone(value['calculation']['contribution'])
        self.assertEqual(value['tasks'], [])
        self.assertEqual(value['read_scope'], 'selected_case_only')
        self.assertFalse(value['external_execution_allowed'])

    def product_facts_document(self):
        document = self.app.business.template('listing')['document']
        scope = self.snapshot()['case']['scope']
        document.update(synthetic=scope.get('synthetic') is True,
                        scope={'platform': scope['platform'], 'store_ref': 'ozon-live', 'subject_ref': self.case_id},
                        origin_ref='private-export:ozon-'+self.case_id)
        return document

    def test_unrelated_sources_and_drafts_do_not_change_product_or_review(self):
        document = self.product_facts_document()
        source = self.app.business.import_source(document, 'original-product-facts')
        values = {row['key']: row['value'] for row in document['records']}
        saved = self.save('content', {'source_id': source['source_id'], 'fields': values})
        draft = self.call('submit_content', case_id=self.case_id, expected_revision=saved['revision'],
                          expected_source_sha256=self.snapshot()['source_sha256'])
        before = self.snapshot()
        catalog = self.app.catalog.listing()
        dossier = self.app.product_evidence.get(self.case_id)
        review = self.app.product_evidence.review_save(
            self.case_id, {'decision': 'hold', 'reason': '合成用例待补齐',
                           'checks': {key: {'status': 'pending', 'note': '待补', 'evidence_refs': []}
                                      for key in dossier['criteria']}},
            dossier['dossier_sha256'], 'product-hold', '合成操作者')['review']

        def decision():
            result = self.app.product_evidence.decision_export(self.case_id, review['id'])
            return {key: value for key, value in json.loads(result['content']).items() if key != 'generated_at'}

        original = decision()
        for i, (platform, synthetic) in enumerate((('amazon', document['synthetic']),
                                                  (document['scope']['platform'], not document['synthetic']))):
            unrelated = {**document, 'scope': {**document['scope'], 'platform': platform}, 'synthetic': synthetic}
            self.app.business.import_source(unrelated, f'other-scope-product-{i}')
        for i in range(500):
            unrelated = {**document, 'scope': {**document['scope'], 'subject_ref': f'SYN-OTHER-PRODUCT-{i}'}}
            newer = self.app.business.import_source(unrelated, f'unrelated-facts-{i}')
            self.app.business.draft('listing', [newer['source_id']], {'fields': {}, 'citations': {}}, f'unrelated-draft-{i}')

        after = self.snapshot()
        self.assertEqual(after['source_sha256'], before['source_sha256'])
        self.assertEqual(after['content_sources'], before['content_sources'])
        self.assertEqual([item['id'] for item in after['content_drafts']], [draft['id']])
        self.assertEqual(after['delivery_review']['package_sha256'], before['delivery_review']['package_sha256'])
        self.assertEqual(self.app.catalog.listing(), catalog)
        self.assertEqual(decision(), original)
        self.assertTrue(original['review_current'])

        updated = {**document, 'label': '当前商品的新事实版本'}
        self.app.business.import_source(updated, 'current-product-facts-v2', source['source_id'], 1)
        self.assertNotEqual(self.snapshot()['source_sha256'], before['source_sha256'])
        self.assertEqual(decision(), {**original, 'review_current': False})

    def test_workspace_payload_reads_the_source_revision_in_its_snapshot(self):
        document = self.product_facts_document()
        source = self.app.business.import_source(document, 'product-facts-revision-1')
        before = self.snapshot()
        updated = {**document, 'label': '商品事实修订', 'records': [
            {**row, 'value': '更新后商品名'} if row['key'] == 'title' else row for row in document['records']
        ]}
        read = self.app.business.source
        changed = False

        def read_after_update(source_id, version=None):
            nonlocal changed
            if source_id == source['source_id'] and not changed:
                changed = True
                self.app.business.import_source(updated, 'product-facts-revision-2', source_id, 1)
            return read(source_id, version)

        with patch.object(self.app.business, 'source', side_effect=read_after_update):
            in_flight = self.snapshot()
        self.assertTrue(changed)
        self.assertEqual(in_flight['source_sha256'], before['source_sha256'])
        self.assertEqual(in_flight['content_sources'][0]['sha256'], source['sha256'])
        self.assertEqual(in_flight['name'], before['name'])
        self.assertNotEqual(self.snapshot()['source_sha256'], before['source_sha256'])

    def test_explicit_goal_and_form_recover_without_creating_tasks(self):
        saved = self.save('plan', {'goal': '核对同一商品的成本与来源', 'steps': []})
        self.assertEqual(saved['revision'], 1)
        restored = Commerce(self.fixture.tmp.name).invoke('commerce_workspace_get', {'case_id': self.case_id})
        self.assertEqual(restored['forms']['plan']['payload']['goal'], '核对同一商品的成本与来源')
        self.assertEqual(restored['tasks'], [])
        with self.assertRaisesRegex(ValueError, 'form_draft_conflict'):
            self.save('plan', {'goal': '迟到的修改', 'steps': []})
        self.assertEqual(self.snapshot()['forms']['plan']['revision'], 1)

    def test_changed_source_rejects_old_save_and_preserves_checkpoint(self):
        old = self.snapshot()['source_sha256']
        self.save('cost', {'input': {'currency': 'CNY', 'purchase_cost': 12}}, source=old)
        self.fixture.prepare_research()
        with self.assertRaisesRegex(ValueError, 'workspace_source_changed'):
            self.save('cost', {'input': {'purchase_cost': 99}}, 1, old)
        current = self.snapshot()
        self.assertTrue(current['forms']['cost']['stale'])
        self.assertEqual(current['forms']['cost']['payload']['input']['purchase_cost'], 12)

    def test_cost_commit_is_version_bound_and_uses_existing_artifact(self):
        values = self.fixture.prepare_cost()
        saved = self.save('cost', {'input': values})
        source = self.snapshot()['source_sha256']
        result = self.call('calculate', case_id=self.case_id,
                           expected_source_sha256=source, expected_revision=saved['revision'])
        self.assertEqual(result['status'], 'CALCULATED')
        self.assertEqual(result['contribution'], 38)
        self.assertEqual(result['artifact_handoff']['status'], 'saved')
        self.assertEqual(self.app.organization.artifact(self.case_id, 'economics')['payload'], values)
        with self.assertRaisesRegex(ValueError, 'workspace_source_changed'):
            self.call('calculate', case_id=self.case_id, expected_source_sha256=source,
                      expected_revision=saved['revision'])

    def test_case_from_inactive_connection_is_not_read_or_written(self):
        old = self.snapshot()['source_sha256']
        self.app.live.configure({'ozon_client_id': '654321'})
        self.assertEqual(self.call('list')['items'], [])
        with self.assertRaisesRegex(ValueError, 'case_not_found'):
            self.snapshot()
        with self.assertRaisesRegex(ValueError, 'case_not_found'):
            self.save('plan', {'goal': '禁止跨店铺', 'steps': []}, source=old)

    def test_only_tasks_bound_to_this_case_are_visible(self):
        own = self.app.core.invoke('commerce_task_create', {'idempotency_key': 'own', 'kind': 'analysis', 'input': {'organization_case': self.case_id, 'title': '原任务'}})
        self.app.core.invoke('commerce_task_create', {'idempotency_key': 'other', 'kind': 'analysis', 'input': {'organization_case': 'another-case', 'title': '不能串入'}})
        self.assertEqual([t['id'] for t in self.snapshot()['tasks']], [own['id']])

    def test_cost_fields_do_not_default_missing_values_to_zero(self):
        self.save('cost', {'input': {'currency': 'CNY', 'price': 0.01}})
        result = self.snapshot()['calculation']
        self.assertEqual(result['status'], 'HOLD')
        self.assertIn('purchase_cost', result['missing'])
        for bad in [{'input': {'commission_rate': 2}}, {'input': {'price': float('nan')}}, {'input': {'currency': '人民币'}}]:
            with self.assertRaises(ValueError):
                self.save('cost', bad, 1)

    def test_model_case_read_is_exact_and_privacy_minimal(self):
        from agent_runtime.policy import check_call, project, tool_menu
        context = {'module': 'organization', 'entity': {'kind': 'case', 'id': self.case_id}}
        params = {'context': context}
        self.assertIn('commerce_workspace_get', [t['tool'] for t in tool_menu('workspace', params)])
        with self.assertRaisesRegex(ValueError, 'outside_scope'):
            check_call('workspace', params, {'tool': 'commerce_workspace_get', 'arguments': {'case_id': 'other'}}, set())
        value = self.snapshot()
        value['case']['scope']['source_ref'] = 'PRIVATE_PATH_SENTINEL'
        value['forms']['plan']['payload'] = {'goal': 'PRIVATE_FORM_SENTINEL'}
        projection = project('commerce_workspace_get', value)
        self.assertTrue(projection['entity_details_available'])
        self.assertNotIn('PRIVATE_PATH_SENTINEL', canonical(projection))
        self.assertNotIn('PRIVATE_FORM_SENTINEL', canonical(projection))

    def test_currency_choice_is_explicit_and_source_guarded(self):
        source = self.snapshot()['source_sha256']
        changed = self.call('currency', case_id=self.case_id, currency='CNY', expected_source_sha256=source)
        self.assertEqual(changed['currency'], 'CNY')
        with self.assertRaisesRegex(ValueError, 'workspace_source_changed'):
            self.call('currency', case_id=self.case_id, currency='RUB', expected_source_sha256=source)
        self.assertEqual(self.app.organization.case(self.case_id)['currency'], 'CNY')

    def test_generic_form_tools_cannot_bypass_product_scope(self):
        self.save('plan', {'goal': '仅限当前连接', 'steps': []})
        scope = {'module': 'product_workspace', 'form': 'plan', 'case_id': self.case_id}
        with self.assertRaisesRegex(ValueError, 'workspace_scope_requires_guard'):
            self.app.invoke('commerce_form_draft_get', {'scope': scope}, 'test')
        with self.assertRaisesRegex(ValueError, 'workspace_scope_requires_guard'):
            self.app.invoke('commerce_form_draft_save', {'scope': scope, 'payload': {}, 'expected_revision': 1}, 'test')

    def test_content_submission_uses_saved_revision_and_frozen_sources(self):
        document = self.app.business.template('listing')['document']
        document.update(synthetic=False, scope={'platform': 'ozon', 'store_ref': 'synthetic-store', 'subject_ref': self.case_id})
        source = self.app.business.import_source(document, 'content-source')
        fields = {r['key']: r['value'] for r in document['records']}
        saved = self.save('content', {'source_id': source['source_id'], 'fields': fields})
        sha = self.snapshot()['source_sha256']
        args = {'case_id': self.case_id, 'expected_revision': saved['revision'], 'expected_source_sha256': sha}
        created = self.call('submit_content', **args)
        self.assertEqual(self.call('submit_content', **args)['id'], created['id'])
        self.assertEqual(created['draft']['scope']['subject_ref'], self.case_id)
        self.assertFalse(created['external_execution_allowed'])
        changed = deepcopy(document);changed['label'] += ' 新来源版本'
        self.app.business.import_source(changed, 'content-source-new', source['source_id'], 1)
        with self.assertRaisesRegex(ValueError, 'workspace_source_changed'):
            self.call('submit_content', **args)
        with self.assertRaisesRegex(ValueError, 'form_draft_conflict'):
            self.call('submit_content', **{**args, 'expected_revision': 99, 'expected_source_sha256': self.snapshot()['source_sha256']})

    def test_view_checkpoint_resumes_without_new_tasks(self):
        self.save('view', {'tab': 'cost'})
        self.assertEqual(self.snapshot()['forms']['view']['payload']['tab'], 'cost')
        with self.assertRaises(ValueError):
            self.save('view', {'tab': 'invented'}, 1)


if __name__ == '__main__':
    unittest.main()
