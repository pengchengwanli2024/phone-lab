"""One version-bound local delivery checklist over existing drafts and artifacts."""
from pathlib import Path
import sys
import unittest
import sqlite3
import json
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import test_organization as fixtures


class DeliveryReview(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.OrganizationTests();self.fixture.setUp()
        self.app,self.cid=self.fixture.app,self.fixture.cid
        self.fixture.prepare_cost()
        doc=self.app.business.template('listing')['document']
        doc.update(synthetic=False,scope={'platform':'ozon','store_ref':self.app.live.config()['connection_id'],'subject_ref':self.cid})
        for row in doc['records']:
            if row['key']=='price':row['value']='100.00'
            if row['key']=='currency':row['value']='CNY'
        self.doc=doc;self.source=self.app.business.import_source(doc,'delivery-facts')
        value=self.app.product_workspace.get(self.cid)
        saved=self.app.product_workspace.save(self.cid,'content',{'source_id':self.source['source_id'],'fields':{r['key']:r['value'] for r in doc['records']}},0,value['source_sha256'])
        self.draft=self.app.product_workspace.submit_content(self.cid,saved['revision'],value['source_sha256'])

    def tearDown(self):self.app.agent_runtime.stop();self.fixture.tearDown()

    def read(self):return self.app.invoke('commerce_workspace_delivery_get',{'case_id':self.cid},'test')

    def checks(self):
        return {key:{'status':'confirmed','source_ref':'synthetic:operator-review-'+key,'note':'Synthetic review only'} for key in ('facts','translation','media_rights','platform_rules')}

    def record(self,decision='save',checks=None,key='delivery-review'):
        view=self.read()
        return self.app.invoke('commerce_workspace_delivery_record',dict(case_id=self.cid,
            expected_package_sha256=view['package_sha256'],expected_source_sha256=view['source_sha256'],
            expected_review_sha256=view['latest']['sha256'] if view['latest'] else '',
            checks=checks if checks is not None else self.checks(),decision=decision,confirmed=True,idempotency_key=key),'test')

    def media(self):
        project,asset=self.fixture.creative()
        self.app.organization.deliver(self.cid,project['id'],[asset['id']],'delivery-images')

    def test_checklist_can_be_saved_with_pending_items_but_missing_images_blocks_review(self):
        self.assertTrue(hasattr(self.app.product_workspace,'delivery'),'unified delivery review must be connected')
        checks=self.checks();checks['media_rights']['status']='pending'
        self.record(checks=checks)
        view=self.read();self.assertEqual(view['status'],'needs_inputs')
        self.assertTrue(any(r['id']=='images' and not r['passed'] for r in view['automatic_checks']))
        with self.assertRaisesRegex(ValueError,'delivery_incomplete'):self.record('reviewed',key='blocked-review')
        self.assertEqual(self.app.business.get(self.draft['id'])['receipts'],[])

    def test_review_uses_original_business_receipt_and_preserves_professional_gate(self):
        self.media();self.record('reviewed')
        view=self.read();self.assertEqual(view['status'],'local_review_recorded')
        self.assertEqual(view['latest']['payload']['receipt_id'],self.app.business.get(self.draft['id'])['receipts'][-1]['id'])
        self.assertFalse(view['external_execution_allowed'])
        self.assertFalse(view['platform_rules_verified'])
        self.assertEqual(next(s for s in self.app.organization.board(self.cid)['stages'] if s['id']=='S6')['status'],'BLOCKED')
        self.assertEqual(self.app.core.invoke('commerce_task_list',{})['tasks'],[])

    def test_new_review_of_same_delivery_package_stales_the_original_listing_request(self):
        self.media()
        original = self.record('reviewed')
        delivery = self.read()
        target = dict(case_id=self.cid, platform='ozon', store_ref='ozon-live', market='RU')
        plan = self.app.listings.get(**target)
        plan = self.app.listings.save(**target, payload=plan['payload'], expected_revision=plan['revision'],
                                      expected_source_sha256=plan['source_sha256'])
        request = self.app.listing_releases.create(**target, expected_preview_sha256=plan['preview_sha256'],
                                                  note='Synthetic original request', confirmed=True, idempotency_key='original-delivery-request')
        second = self.record('reviewed', key='second-review-of-same-package')
        latest = self.read()
        self.assertEqual(latest['package_sha256'], delivery['package_sha256'])
        self.assertEqual(latest['status'], delivery['status'])
        self.assertNotEqual(original['sha256'], second['sha256'])
        historic = self.app.listing_releases.get(**target, request_id=request['id'])['request']
        self.assertFalse(historic['current'])
        with self.assertRaisesRegex(ValueError, 'listing_release_request_outdated'):
            self.app.listing_releases.review(request['id'], '', 'acknowledged', 'Synthetic review', True, 'no-stale-approval')
        reference = historic['frozen']['delivery_review_reference']
        self.assertEqual(reference['review_sha256'], original['sha256'])
        archive_args = {
            'case_id': self.cid, 'expected_package_sha256': reference['package_sha256'], 'review_id': reference['review_id'],
            'expected_review_sha256': reference['review_sha256'],
        }
        exported = self.app.invoke('commerce_workspace_delivery_export', archive_args, 'test')
        with self.assertRaisesRegex(ValueError, 'workspace_delivery_archive_integrity'):
            self.app.invoke('commerce_workspace_delivery_export', {**archive_args, 'expected_review_sha256': second['sha256']}, 'test')
        body = json.loads(exported['content'])
        self.assertEqual(body['review']['latest']['sha256'], original['sha256'])
        self.assertEqual(body['content']['draft']['receipts'][0]['id'], reference['receipt_id'])
        self.assertNotEqual(reference['receipt_id'], latest['latest']['payload']['receipt_id'])
        readable = self.app.listing_releases.export(request['id'], '', format='html')['content']
        self.assertIn('交付审阅快照', readable)
        self.assertIn(original['sha256'], readable)
        self.assertNotIn(second['sha256'], readable)

    def test_original_receipt_query_is_exact_and_safe_after_lost_response(self):
        self.media();view=self.read()
        key='delivery-response-lost'
        lookup=lambda: self.app.invoke('commerce_workspace_delivery_operation_get',{'case_id':self.cid,'idempotency_key':key},'test')
        self.assertEqual(lookup()['status'],'not_found')
        args=dict(case_id=self.cid,expected_package_sha256=view['package_sha256'],expected_source_sha256=view['source_sha256'],
                  expected_review_sha256='',checks=self.checks(),decision='reviewed',confirmed=True,idempotency_key=key)
        accepted=self.app.invoke('commerce_workspace_delivery_record',args,'test')
        self.record('save',key='newer-edits')
        receipt=lookup()
        self.assertEqual((receipt['status'],receipt['id'],receipt['sha256'],receipt['package_sha256']),
                         ('saved',accepted['id'],accepted['sha256'],args['expected_package_sha256']))
        self.assertNotEqual(self.read()['latest']['id'],receipt['id'])
        self.assertEqual(receipt['receipt_id'],self.app.business.get(self.draft['id'])['receipts'][0]['id'])
        self.assertEqual(self.app.invoke('commerce_workspace_delivery_record',args,'test')['id'],receipt['id'])
        self.assertEqual(len(self.app.business.get(self.draft['id'])['receipts']),1)
        self.assertFalse(receipt['external_execution_allowed'])

    def recoverable_args(self,key):
        view=self.read()
        return dict(case_id=self.cid,expected_package_sha256=view['package_sha256'],expected_source_sha256=view['source_sha256'],
                    expected_review_sha256=view['latest']['sha256'] if view['latest'] else '',checks=self.checks(),
                    decision='reviewed',confirmed=True,idempotency_key=key,recoverable=True)

    def test_pending_intent_survives_restart_before_and_after_review(self):
        self.media();args=self.recoverable_args('restart-original')
        delivery=self.app.product_workspace.delivery
        with patch.object(delivery,'_record_review',side_effect=RuntimeError('synthetic interruption before review')):
            with self.assertRaisesRegex(RuntimeError,'synthetic interruption'):
                self.app.invoke('commerce_workspace_delivery_record',args,'test')
        from service import Commerce
        restored=Commerce(self.fixture.tmp.name)
        def read_pending():
            return restored.invoke('commerce_workspace_delivery_get',{'case_id':self.cid,'include_pending':True},'test')['pending_request']
        try:
            self.assertEqual(read_pending(),args)
            self.assertNotIn('pending_request',restored.invoke('commerce_workspace_delivery_get',{'case_id':self.cid},'test'))
            with self.assertRaisesRegex(ValueError,'delivery_operation_busy'):
                restored.invoke('commerce_workspace_delivery_record',dict(args,idempotency_key='replacement'), 'test')
            tampered=dict(args,checks={**args['checks'],'facts':{**args['checks']['facts'],'note':'changed'}})
            with self.assertRaisesRegex(ValueError,'organization_idempotency_conflict'):
                restored.invoke('commerce_workspace_delivery_record',tampered,'test')
            receipt=restored.invoke('commerce_workspace_delivery_record',args,'test')
            self.assertEqual(read_pending(),args)
            query=dict(case_id=self.cid,idempotency_key=args['idempotency_key'])
            self.assertEqual(restored.invoke('commerce_workspace_delivery_operation_get',query,'test')['id'],receipt['id'])
            with self.assertRaisesRegex(ValueError,'delivery_operation_already_saved'):
                restored.invoke('commerce_workspace_delivery_operation_close',dict(query,resolution='discard_unsaved'),'test')
            for _ in range(2):
                restored.invoke('commerce_workspace_delivery_operation_close',dict(query,resolution='acknowledge'),'test')
            self.assertIsNone(read_pending())
            self.assertEqual(restored.invoke('commerce_workspace_delivery_record',args,'test')['id'],receipt['id'])
            self.assertEqual(len(restored.business.get(self.draft['id'])['receipts']),1)
        finally:restored.agent_runtime.stop()

    def test_discard_fences_late_request_even_before_intent_arrives(self):
        self.media();args=self.recoverable_args('retired-before-arrival')
        closed=self.app.invoke('commerce_workspace_delivery_operation_close',
                               dict(case_id=self.cid,idempotency_key=args['idempotency_key'],resolution='discard_unsaved'),'test')
        self.assertEqual(closed['status'],'discarded')
        with self.assertRaisesRegex(ValueError,'delivery_operation_closed'):
            self.app.invoke('commerce_workspace_delivery_record',args,'test')
        self.assertEqual(self.app.business.get(self.draft['id'])['receipts'],[])

    def test_source_revision_makes_previous_checklist_stale(self):
        self.media();self.record('reviewed')
        self.doc['records'][0]['value']='changed source'
        self.app.business.import_source(self.doc,'changed-delivery-source',self.source['source_id'],self.source['version'])
        self.assertEqual(self.read()['status'],'stale')

    def historical(self, view, review_id=None):
        return self.app.invoke('commerce_workspace_delivery_export', {
            'case_id': self.cid, 'review_id': review_id or view['latest']['id'],
            'expected_package_sha256': view['package_sha256'],
        }, 'test')

    def test_old_package_reopens_exact_facts_research_images_cost_and_review(self):
        self.media();self.record('reviewed');view=self.read()
        original=self.app.product_workspace.get(self.cid)
        initial=self.historical(view)
        package=json.loads(initial['content'])
        self.assertEqual(package['version_mode'],'review_archive')
        self.assertEqual(package['review']['checks'],self.checks())
        self.assertEqual(package['review']['latest']['id'],view['latest']['id'])
        self.assertEqual(package['content']['draft']['receipts'][0]['id'],view['latest']['payload']['receipt_id'])
        self.assertEqual(package['content']['sources'][0]['document'],self.doc)
        self.assertEqual(package['research'],original['artifacts']['research'])
        self.assertEqual(package['images'],original['artifacts']['images'])
        self.assertEqual(package['economics'],original['artifacts']['economics'])
        self.assertFalse(package['external_execution_allowed'])

        self.doc['records'][0]['value']='replacement source'
        self.app.business.import_source(self.doc,'different-facts',self.source['source_id'],self.source['version'])
        research=self.fixture.research()
        research['record']['fields']['title']['zh']='新译文。'
        self.app.organization.record(self.cid,'research',research,'new-research')
        project_id=original['artifacts']['images']['payload']['project_id']
        image=Path(self.fixture.tmp.name)/'new.png'
        image.write_bytes(b'\x89PNG\r\n\x1a\nREPLACEMENT-SYNTHETIC-COPY')
        asset=self.app.creative.register(project_id,'product_image',image,{'usage_scope':'synthetic_only'})
        self.app.organization.deliver(self.cid,project_id,[asset['id']],'new-delivery-images')
        self.app.organization.record(self.cid,'economics',dict(original['artifacts']['economics']['payload'],commission_rate=.17),'new-economics')
        self.assertEqual(self.read()['status'],'stale')
        self.record('save',key='new-pending-checklist')
        latest=self.read()
        self.assertNotEqual(latest['package_sha256'],view['package_sha256'])
        self.assertEqual(self.historical(view),initial)
        history=self.app.invoke('commerce_workspace_delivery_get',{'case_id':self.cid,'include_history':True},'test')['history']
        self.assertEqual([item['id'] for item in history],[latest['latest']['id'],view['latest']['id']])
        with self.assertRaisesRegex(ValueError,'delivery_package_changed'):
            self.historical(latest,view['latest']['id'])

    def test_history_refuses_missing_tampered_or_unarchived_evidence(self):
        self.media();self.record('reviewed');view=self.read()
        with self.assertRaisesRegex(ValueError,'delivery_archive_unavailable'):
            self.historical(view,'synthetic-foreign-review')
        with self.app.core.db() as db:
            db.execute('UPDATE business_source_versions SET document=? WHERE id=? AND version=?',
                       (json.dumps({**self.doc,'label':'changed bytes'}),self.source['source_id'],self.source['version']))
        with self.assertRaisesRegex(ValueError,'delivery_archive_integrity'):
            self.historical(view)
        legacy=self.app.organization._store(self.cid,'delivery_review',{
            'package_sha256':view['package_sha256'],'checks':self.checks(),'decision':'save',
        },'synthetic-legacy-delivery')
        with self.assertRaisesRegex(ValueError,'delivery_archive_unavailable'):
            self.historical(view,legacy['id'])

    def test_unhanded_cost_draft_invalidates_delivery_even_at_the_same_price(self):
        self.media()
        self.record('reviewed')
        original = self.read()
        workspace = self.app.product_workspace
        snapshot = workspace.get(self.cid)
        persisted = snapshot['artifacts']['economics']['payload']
        changed = dict(persisted, commission_rate=0.2)
        saved = workspace.save(
            self.cid, 'cost', {'input': changed}, snapshot['forms']['cost']['revision'],
            snapshot['source_sha256'],
        )
        stale = self.read()
        self.assertEqual(stale['status'], 'stale')
        self.assertNotEqual(stale['package_sha256'], original['package_sha256'])
        self.assertEqual(stale['latest']['id'], original['latest']['id'])
        self.assertFalse(next(row['passed'] for row in stale['automatic_checks'] if row['id'] == 'cost'))
        with self.assertRaisesRegex(ValueError, 'delivery_package_changed'):
            self.app.invoke('commerce_workspace_delivery_export', {
                'case_id': self.cid, 'expected_package_sha256': original['package_sha256'],
            }, 'test')
        with self.assertRaisesRegex(ValueError, 'delivery_incomplete'):
            self.record('reviewed', key='delivery-with-open-cost')

        workspace.calculate(self.cid, saved['revision'], snapshot['source_sha256'])
        self.assertEqual(workspace.get(self.cid)['artifacts']['economics']['payload'], changed)
        self.record('reviewed', key='delivery-after-cost-handoff')
        self.assertEqual(self.read()['status'], 'local_review_recorded')

    def test_concurrent_review_cannot_overwrite_current_checklist(self):
        self.media();view=self.read()
        args=dict(case_id=self.cid,expected_package_sha256=view['package_sha256'],expected_source_sha256=view['source_sha256'],expected_review_sha256='',checks=self.checks(),decision='save',confirmed=True,idempotency_key='initial')
        self.app.invoke('commerce_workspace_delivery_record',args,'test')
        with self.assertRaisesRegex(ValueError,'delivery_review_conflict'):
            self.app.invoke('commerce_workspace_delivery_record',{**args,'idempotency_key':'late'},'test')

    def test_failed_checklist_write_rolls_back_the_original_business_receipt(self):
        self.media()
        with self.app.core.db() as db:
            db.execute("CREATE TRIGGER reject_delivery BEFORE INSERT ON org_artifacts WHEN NEW.kind='delivery_review' BEGIN SELECT RAISE(ABORT,'synthetic-delivery-storage-failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):self.record('reviewed')
        self.assertEqual(self.app.business.get(self.draft['id'])['receipts'],[])


if __name__=='__main__':unittest.main()
