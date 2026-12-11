"""Frozen applications and observed external receipts never authorize publishing."""
import copy,base64,hashlib
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parent)]
from service import Commerce
from fixture_product_workspace import seed

IMPORT={'result':{'items':[{'offer_id':'SYN-SKU','product_id':123,'status':'imported','errors':[]}]}}
PRODUCT={'items':[{'id':123,'offer_id':'SYN-SKU','name':'Synthetic observed title','price':'249.00','currency_code':'CNY',
    'statuses':{'is_created':True,'is_failed':False,'status_name':'Synthetic moderation pending'}}]}


class ListingReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.app=Commerce(self.tmp.name);self.cid=seed(self.app,store_ref='ozon-live')
        self.assertTrue(hasattr(self.app,'listing_releases'),'Frozen release workflow must be wired')
        self.r=self.app.listing_releases;self.target=dict(case_id=self.cid,platform='ozon',store_ref='ozon-live',market='RU')
        self.save();self.calls=[]
        def reader(path,body,client,key):
            self.calls.append((path,body));return copy.deepcopy(IMPORT if path.endswith('/import/info')else PRODUCT),'b'*64
        self.r.reader=reader

    def tearDown(self):
        if hasattr(self.app,'listing_releases'):self.app.listing_releases.stop()
        self.app.agent_runtime.stop();self.tmp.cleanup()

    def save(self,title=None):
        v=self.app.listings.get(**self.target);p=copy.deepcopy(v['payload'])
        if title:p['fields']['title']=title
        return self.app.listings.save(**self.target,payload=p,expected_revision=v['revision'],expected_source_sha256=v['source_sha256'])

    def create(self,key='release',note='Synthetic request'):
        v=self.app.listings.get(**self.target)
        return self.r.create(**self.target,expected_preview_sha256=v['preview_sha256'],note=note,confirmed=True,idempotency_key=key)

    def view(self,rid=None):return self.r.get(**self.target,request_id=rid)

    def act(self,rid,action,**args):
        v=self.view(rid)
        return self.r.review(request_id=rid,expected_event_sha256=v['request']['event_sha256'],decision=action,
            note='Synthetic local review only',confirmed=True,idempotency_key=args.pop('key',action),**args)

    def bind(self,rid,task='999',key='bind'):
        v=self.view(rid)
        return self.r.bind(request_id=rid,expected_event_sha256=v['request']['event_sha256'],task_id=task,
            source_ref='Synthetic outside-platform submission',confirmed=True,idempotency_key=key)

    def real_mode(self):
        with self.app.core.db()as db:
            scope=json.loads(db.execute('SELECT scope FROM org_cases WHERE id=?',(self.cid,)).fetchone()[0]);scope['synthetic']=False
            db.execute('UPDATE org_cases SET scope=?WHERE id=?',(json.dumps(scope),self.cid))
        self.save()

    def refresh(self,rid,key='capture'):
        v=self.view(rid);job=self.r.refresh(request_id=rid,expected_event_sha256=v['request']['event_sha256'],idempotency_key=key)
        for _ in range(150):
            v=self.view(rid)
            if v['request']['read']['status']!='running':return v
            time.sleep(.01)
        self.fail('bounded read did not finish')

    def test_local_reads_and_concurrent_create_reuse_original_artifact_without_tasks(self):
        tasks=self.app.core.invoke('commerce_task_list',{})['tasks']
        self.assertIsNone(self.view()['request']);self.assertEqual(self.calls,[])
        with ThreadPoolExecutor(4)as pool:ids=list(pool.map(lambda _:self.create()['id'],range(4)))
        self.assertEqual(len(set(ids)),1);v=self.view(ids[0]);self.assertEqual(v['request']['status'],'blocked')
        self.assertFalse(v['request']['platform_submission_verified']);self.assertIn('professional_gate',v['request']['missing'])
        self.assertEqual(tasks,self.app.core.invoke('commerce_task_list',{})['tasks'])
        with self.assertRaisesRegex(ValueError,'idempotency_conflict'):self.create(note='Changed same key')

    def test_request_is_frozen_source_change_invalidates_current_binding(self):
        rid=self.create()['id'];v=self.view(rid);old=v['request']['frozen']['payload']['fields']['title']
        self.save('Synthetic replacement title');v=self.view(rid)
        self.assertFalse(v['request']['current']);self.assertEqual(v['request']['frozen']['payload']['fields']['title'],old)
        newer=self.create(key='new-request');self.assertNotEqual(newer['id'],rid)
        self.assertFalse(v['request']['external_execution_allowed'])

    def test_review_cas_and_withdrawal_never_clear_professional_gate(self):
        rid=self.create()['id'];old=self.view(rid)['request']['event_sha256']
        self.act(rid,'acknowledged');v=self.view(rid)
        self.assertEqual(v['request']['decision'],'acknowledged');self.assertEqual(v['request']['status'],'blocked')
        with self.assertRaisesRegex(ValueError,'listing_release_conflict'):
            self.r.review(request_id=rid,expected_event_sha256=old,decision='needs_changes',note='Synthetic stale reviewer',confirmed=True,idempotency_key='late')
        self.bind(rid);self.act(rid,'withdrawn');v=self.view(rid)
        self.assertEqual(v['request']['status'],'withdrawn');self.assertEqual(v['request']['external']['task_id'],'999')
        self.assertFalse(v['request']['remote_cancel_performed'])

    def test_imported_without_product_id_is_not_success_and_wrong_sku_is_not_adopted(self):
        self.real_mode();rid=self.create()['id'];self.bind(rid)
        pending=copy.deepcopy(IMPORT);pending['result']['items'][0]['product_id']=0
        self.r.reader=lambda *args:(pending,'c'*64)
        v=self.refresh(rid);self.assertEqual(v['request']['observation']['status'],'awaiting_product_id');self.assertFalse(v['request']['platform_submission_verified'])
        wrong=copy.deepcopy(IMPORT);wrong['result']['items'][0]['offer_id']='OTHER-SKU'
        self.r.reader=lambda *args:(wrong,'d'*64)
        v=self.refresh(rid,key='wrong');self.assertEqual(v['request']['observation']['status'],'scope_mismatch')

    def test_exact_import_and_product_readback_persist_evidence_and_differences(self):
        self.real_mode();rid=self.create()['id'];self.bind(rid);v=self.refresh(rid)
        self.assertEqual(len(self.calls),2);self.assertEqual(v['request']['observation']['status'],'product_observed')
        self.assertTrue(v['request']['observation']['import_confirmed']);self.assertFalse(v['request']['platform_submission_verified'])
        self.assertEqual(v['request']['differences'][0]['status'],'different')
        self.assertEqual(v['request']['differences'][1]['status'],'different')
        self.assertTrue(v['request']['observation']['evidence'])
        self.assertFalse(v['request']['external_execution_allowed'])
        # A second process view reads original evidence without replaying an API call.
        from listing_release import ListingReleases
        other=ListingReleases(self.app)
        try:self.assertEqual(other.get(**self.target,request_id=rid)['request']['observation'],v['request']['observation'])
        finally:other.stop()

    def test_failed_recheck_keeps_previous_evidence_but_never_claims_current_success(self):
        self.real_mode();rid=self.create()['id'];self.bind(rid);old=self.refresh(rid)['request']['observation']
        def fail(*args):raise RuntimeError('synthetic private detail must not escape')
        self.r.reader=fail;v=self.refresh(rid,key='network-failure')
        self.assertEqual(v['request']['read']['status'],'failed');self.assertEqual(v['request']['observation'],old)
        self.assertEqual(v['request']['read']['error'],'listing_release_read_failed')

    def test_original_readback_export_survives_failure_rebind_and_connection_change(self):
        self.real_mode()
        rid = self.create()['id']
        self.bind(rid)
        observed = self.refresh(rid)['request']
        good = observed['history'][0]
        args = dict(request_id=rid, expected_event_sha256=good['sha256'], receipt_event_id=good['id'])
        original = self.r.export(**args)
        package = json.loads(original['content'])
        self.assertEqual(package['request_sha256'], observed['sha256'])
        self.assertEqual(package['task_id'], '999')
        self.assertEqual(package['observation'], observed['observation'])
        self.assertEqual(package['sources'][1]['projection']['record'], observed['product_record'])
        self.assertFalse(package['platform_submission_verified'])
        self.assertFalse(package['external_execution_allowed'])

        def fail_product(path, *_):
            if path.endswith('/import/info'):
                return copy.deepcopy(IMPORT), 'b' * 64
            raise RuntimeError('synthetic product read failed')

        self.r.reader = fail_product
        failed = self.refresh(rid, key='failure')['request']['history'][0]
        partial = json.loads(self.r.export(rid, failed['sha256'], receipt_event_id=failed['id'])['content'])
        self.assertEqual(partial['error'], 'listing_release_read_failed')
        self.assertIsNone(partial['observation'])
        self.assertEqual(len(partial['sources']), 1)
        self.bind(rid, task='1000', key='replace-reference')
        self.assertEqual(self.view(rid)['request']['external']['task_id'], '1000')
        self.assertIsNone(self.view(rid)['request']['observation'])
        self.assertEqual(self.r.export(**args), original)

        other = self.create(key='another-application')['id']
        with self.assertRaisesRegex(ValueError, 'listing_release_event_not_found'):
            self.r.export(other, good['sha256'], receipt_event_id=good['id'])
        with self.assertRaisesRegex(ValueError, 'listing_release_event_not_found'):
            self.r.get(**self.target, request_id=other, history_before_event_id=good['id'])
        with self.assertRaisesRegex(ValueError, 'listing_release_conflict'):
            self.r.export(rid, '0' * 64, receipt_event_id=good['id'])

        self.app.live._save({**self.app.live.config(), 'ozon_api_key': 'synthetic-rotated'})
        self.assertFalse(self.view(rid)['request']['connection_current'])
        from listing_release import ListingReleases
        reopened = ListingReleases(self.app)
        try:
            with patch.object(reopened, 'credentials', side_effect=AssertionError('archive used platform credentials')):
                self.assertEqual(reopened.export(**args), original)
        finally:
            reopened.stop()
        snapshot = package['sources'][0]['snapshot_id']
        with self.app.core.db() as db:
            db.execute('UPDATE live_snapshots SET observed=? WHERE id=?', ('1900-01-01T00:00:00+00:00', snapshot))
        with self.assertRaisesRegex(ValueError, 'listing_release_integrity_failed'):
            self.r.export(**args)

    def test_rebinding_to_same_task_does_not_adopt_an_older_running_read(self):
        self.real_mode()
        rid = self.create()['id']
        self.bind(rid)
        started, finish = threading.Event(), threading.Event()

        def delayed(path, *_):
            if path.endswith('/import/info'):
                started.set()
                if not finish.wait(4):
                    raise AssertionError('test did not release the read')
                return copy.deepcopy(IMPORT), 'b' * 64
            return copy.deepcopy(PRODUCT), 'c' * 64

        self.r.reader = delayed
        try:
            self.r.refresh(rid, self.view(rid)['request']['event_sha256'], 'delayed')
            self.assertTrue(started.wait(3))
            self.bind(rid, task='1000', key='second-reference')
            self.bind(rid, key='back-to-old-reference')
        finally:
            finish.set()
            if self.r.thread:
                self.r.thread.join(5)
        view = self.view(rid)['request']
        self.assertEqual(view['read']['status'], 'not_requested')
        self.assertIsNone(view['observation'])
        event = view['history'][0]
        self.assertEqual(event['action'], 'read_superseded')
        package = json.loads(self.r.export(rid, event['sha256'], receipt_event_id=event['id'])['content'])
        self.assertFalse(package['adopted'])
        self.assertIsNone(package['observation'])
        self.assertEqual(package['sources'][1]['projection']['record']['entity_id'], '123')
        with self.app.core.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM live_latest WHERE kind LIKE 'listing-release:%'").fetchone()[0], 0)

    def test_history_cursor_reaches_receipt_after_recent_records_roll_off(self):
        self.real_mode()
        rid = self.create()['id']
        self.bind(rid)
        captured = self.refresh(rid)['request']['history'][0]
        for index in range(21):
            self.bind(rid, key=f'later-{index}')
        latest = self.view(rid)['request']
        self.assertEqual(len(latest['history']), 20)
        self.assertNotIn(captured['id'], [event['id'] for event in latest['history']])
        older = self.r.get(**self.target, request_id=rid,
                           history_before_event_id=latest['history_next_before_event_id'])['request']
        self.assertFalse({x['id'] for x in latest['history']} & {x['id'] for x in older['history']})
        self.assertIn(captured['id'], [event['id'] for event in older['history']])
        self.assertIsNone(older['history_next_before_event_id'])

    def test_demo_does_not_query_real_platform_and_import_endpoint_stays_rejected(self):
        rid=self.create()['id'];self.bind(rid);v=self.view(rid)
        with self.assertRaisesRegex(ValueError,'listing_release_demo_no_network'):
            self.r.refresh(request_id=rid,expected_event_sha256=v['request']['event_sha256'],idempotency_key='forbidden')
        self.assertEqual(self.calls,[])
        import ozon_reader
        with self.assertRaisesRegex(ValueError,'endpoint_not_allowed'):ozon_reader.post('/v3/product/import',{},'synthetic','synthetic')

    def test_old_external_reference_cannot_be_reused_for_a_different_request(self):
        first=self.create()['id'];self.bind(first)
        self.save('Synthetic next revision');second=self.create(key='revision-two')['id']
        with self.assertRaisesRegex(ValueError,'listing_release_external_reference_in_use'):self.bind(second)

    def test_readback_rejects_mismatched_product_and_does_not_erase_withdrawal(self):
        self.real_mode();rid=self.create()['id'];self.bind(rid)
        bad=copy.deepcopy(PRODUCT);bad['items'][0]['offer_id']='WRONG-SKU'
        self.r.reader=lambda path,*args:(copy.deepcopy(IMPORT if path.endswith('/import/info')else bad),'c'*64)
        view=self.refresh(rid);self.assertEqual(view['request']['observation']['status'],'product_missing')
        self.assertFalse(view['request']['observation']['import_confirmed'])
        self.act(rid,'withdrawn');view=self.refresh(rid,key='after-withdraw')
        self.assertEqual(view['request']['status'],'withdrawn');self.assertFalse(view['request']['remote_cancel_performed'])

    def test_export_is_private_frozen_review_material_not_platform_import(self):
        rid=self.create()['id'];v=self.view(rid)
        doc=json.loads(self.r.export(rid,v['request']['event_sha256'])['content'])
        self.assertFalse(doc['platform_import_format']);self.assertFalse(doc['external_execution_allowed'])
        self.assertEqual(doc['request']['frozen'],v['request']['frozen'])

    def test_readable_export_is_escaped_frozen_and_does_not_publish_or_mutate(self):
        title='<script>alert("synthetic")</script>'
        self.save(title);rid=self.create(note='Synthetic <img src=x onerror=alert(1)>')['id'];v=self.view(rid)
        old_json=self.r.export(rid,v['request']['event_sha256'])['content']
        with self.app.core.db()as db:before=db.execute('SELECT count(*) FROM org_artifacts').fetchone()[0]
        exported=self.app.invoke('commerce_listing_release_export',{'request_id':rid,'expected_event_sha256':v['request']['event_sha256'],'format':'html'})
        self.assertTrue(exported['filename'].endswith('.html'));doc=exported['content']
        self.assertIn('&lt;script&gt;',doc);self.assertNotIn(title,doc);self.assertNotIn('<img',doc)
        self.assertIn('default-src',doc);self.assertIn('平台规则与资质专业核查',doc)
        self.assertIn('尚未通过',doc);self.assertIn(rid,doc);self.assertIn(v['request']['sha256'],doc)
        self.assertNotIn('<script',doc.lower());self.assertNotIn('javascript:',doc.lower());self.assertNotIn('<iframe',doc.lower())
        self.assertEqual(old_json,self.r.export(rid,v['request']['event_sha256'])['content'])
        with self.app.core.db()as db:self.assertEqual(before,db.execute('SELECT count(*) FROM org_artifacts').fetchone()[0])
        self.assertEqual(self.calls,[])
        self.save('Current synthetic replacement')
        old=self.r.export(rid,v['request']['event_sha256'],format='html')['content']
        self.assertIn('原方案已变化',old);self.assertIn('&lt;script&gt;',old)
        self.assertNotIn('Current synthetic replacement',old)
        with self.assertRaisesRegex(ValueError,'listing_release_invalid_export_format'):self.r.export(rid,v['request']['event_sha256'],format='pdf')
        self.act(rid,'needs_changes')
        with self.assertRaisesRegex(ValueError,'listing_release_conflict'):self.r.export(rid,v['request']['event_sha256'],format='html')

    def test_review_images_are_bound_to_the_frozen_application_and_embedded_offline(self):
        from listing_review_media import descriptor
        png=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRz8AAAAASUVORK5CYII=')
        self.real_mode();plan=self.app.listings.get(**self.target);p=copy.deepcopy(plan['payload']);p['fields']['image_refs']=['https://example.com/frozen-a.png','https://example.com/frozen-b.png']
        self.app.listings.save(**self.target,payload=p,expected_revision=plan['revision'],expected_source_sha256=plan['source_sha256'])
        rid=self.create()['id'];v=self.view(rid)['request'];args=dict(request_id=rid,expected_request_sha256=v['sha256'],index=0)
        with patch('catalog_media.fetch',return_value=png)as fetch:
            first=self.app.invoke('commerce_listing_release_image',args);self.assertEqual(first['source_sha256'],hashlib.sha256(png).hexdigest());fetch.assert_called_once_with(p['fields']['image_refs'][0])
        with patch('catalog_media.fetch',side_effect=AssertionError('offline export must never fetch')):
            doc=self.r.export(rid,v['event_sha256'],format='html')['content']
        self.assertIn('data:image/png;base64,',doc);self.assertIn('第 2 张图片尚未读取',doc);self.assertIn('产品信息',doc)
        self.assertIn('img-src data:',doc);self.assertNotIn('<img src="https:',doc)
        with self.assertRaisesRegex(ValueError,'listing_review_request_changed'):self.r.image(rid,'f'*64,0)
        with self.assertRaisesRegex(ValueError,'listing_review_image_index'):self.r.image(rid,v['sha256'],2)
        with self.assertRaisesRegex(ValueError,'listing_review_image_index'):self.r.image(rid,v['sha256'],True)
        self.save('A new listing title must not replace this frozen product')
        with patch('catalog_media.fetch',side_effect=AssertionError('cached images remain bound')):self.assertEqual(self.r.image(**args)['source_sha256'],first['source_sha256'])
        r=self.r.request(rid);_,_,path=descriptor(self.r,r,0);path.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'listing_review_image_changed'):self.r.image(**args)
        self.assertEqual(self.calls,[])

    def test_review_preview_is_bounded_and_demo_never_fetches_remote_images(self):
        import random,struct,zlib
        from listing_review_media import MAX_PREVIEW
        plan=self.app.listings.get(**self.target);payload=copy.deepcopy(plan['payload']);payload['fields']['image_refs']=['https://example.com/large-source.png']
        self.app.listings.save(**self.target,payload=payload,expected_revision=plan['revision'],expected_source_sha256=plan['source_sha256'])
        rid=self.create()['id'];v=self.view(rid)['request']
        with patch('catalog_media.fetch',side_effect=AssertionError('demo never fetches')):
            with self.assertRaisesRegex(ValueError,'listing_review_demo_no_network'):self.r.image(rid,v['sha256'],0)
        self.real_mode();rid=self.create(key='real-large')['id'];v=self.view(rid)['request']
        rng=random.Random(42)
        def chunk(kind,data):return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data)&0xffffffff)
        raw=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',256,256,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b''.join(b'\0'+rng.randbytes(768)for _ in range(256))))+chunk(b'IEND',b'')
        self.assertGreater(len(raw),MAX_PREVIEW)
        with patch('catalog_media.fetch',return_value=raw):image=self.r.image(rid,v['sha256'],0)
        self.assertLessEqual(len(base64.b64decode(image['content_base64'])),MAX_PREVIEW);self.assertEqual(image['mime'],'image/jpeg')
        self.assertEqual(image['source_sha256'],hashlib.sha256(raw).hexdigest());self.assertEqual((image['width'],image['height']),(256,256))

    def test_restart_does_not_replay_a_persisted_pending_read(self):
        self.real_mode();rid=self.create()['id'];self.bind(rid)
        r=self.r.request(rid);h=self.r.head(r);s=self.r.state(h);s['read']={'id':'synthetic-abandoned-read','status':'running','error':None}
        with self.app.core.atomic():self.r._write(r,h,s,'read_started','synthetic-abandoned','a'*64)
        from listing_release import ListingReleases
        other=ListingReleases(self.app)
        try:
            v=other.get(**self.target,request_id=rid);self.assertEqual(v['request']['read']['status'],'interrupted');self.assertEqual(self.calls,[])
        finally:other.stop()

    def test_failed_catalog_flags_do_not_confirm_import_completion(self):
        self.real_mode();rid=self.create()['id'];self.bind(rid)
        bad=copy.deepcopy(PRODUCT);bad['items'][0]['statuses']['is_failed']=True
        self.r.reader=lambda path,*args:(copy.deepcopy(IMPORT if path.endswith('/import/info')else bad),'d'*64)
        v=self.refresh(rid);self.assertEqual(v['request']['observation']['status'],'product_observed')
        self.assertFalse(v['request']['observation']['import_confirmed'])

    def test_credential_rotation_between_reads_stops_the_old_second_request(self):
        self.real_mode();rid=self.create()['id'];self.bind(rid);calls=[]
        def rotate(path,*args):
            calls.append(path);self.app.live.configure({'ozon_api_key':'synthetic-rotated-key'});return copy.deepcopy(IMPORT),'e'*64
        self.r.reader=rotate;v=self.refresh(rid)
        self.assertEqual(len(calls),1);self.assertEqual(v['request']['read']['status'],'failed')
        self.assertEqual(v['request']['read']['error'],'listing_release_connection_changed');self.assertFalse(v['request']['connection_current'])


class ListingTrialHandoffTests(unittest.TestCase):
    def setUp(self):
        from test_product_evidence import ProductEvidenceTests
        self.fixture = ProductEvidenceTests()
        self.fixture.setUp()
        self.app, self.cid = self.fixture.app, self.fixture.cid
        self.target = dict(case_id=self.cid, platform='ozon', store_ref='ozon-live', market='RU')
        self.release = self.app.listing_releases

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.fixture.tearDown()

    def save_listing(self, **offer):
        view = self.app.listings.get(**self.target)
        fields = dict(view['payload']['fields'], sku=self.fixture.fixture.case['scope']['sku'],
                      price='100.00', currency='CNY', quantity=10)
        fields.update(offer)
        return self.app.listings.save(**self.target, payload={**view['payload'], 'fields': fields},
                                      expected_revision=view['revision'], expected_source_sha256=view['source_sha256'])

    def create(self, handoff, key='request'):
        view = self.app.listings.get(**self.target)
        return self.release.create(**self.target, expected_preview_sha256=view['preview_sha256'],
                                   note='合成本机申请', confirmed=True, idempotency_key=key,
                                   expected_trial_handoff_sha256=handoff['sha256'])

    def test_newer_hold_retires_the_attached_trial_and_preserves_its_exact_basis(self):
        quote, checks = self.fixture.prepare_trial()
        self.fixture.save_trial_cost_documents(quote['sha256'])
        dossier = self.fixture.get()
        decision = self.fixture.call('review_save', payload={'decision':'trial','reason':'合成本机试销','checks':checks},
                                     expected_dossier_sha256=dossier['dossier_sha256'], idempotency_key='trial',
                                     actor='合成评审')['review']
        self.save_listing()
        handoff = self.release.get(**self.target)['trial_handoff']
        self.assertEqual(handoff['review']['id'], decision['id'])
        self.assertEqual(handoff['quote']['sha256'], quote['sha256'])
        self.assertEqual(handoff['issues'], [])
        saved = self.create(handoff)
        original = self.release.trial_decision(saved['id'], saved['sha256'])
        original_sheet = json.loads(original['content'])
        self.assertEqual(original['archive_status'], 'frozen')
        self.assertEqual(original_sheet['selected_quote']['sha256'], quote['sha256'])
        self.assertEqual(original['sha256'], hashlib.sha256(original['content'].encode()).hexdigest())
        self.fixture.hold_review()
        live = self.release.get(**self.target, request_id=saved['id'])
        self.assertEqual(live['trial_handoff']['review']['decision'], 'hold')
        self.assertEqual(live['request']['trial_handoff'], handoff)
        self.assertFalse(live['request']['trial_handoff_current'])
        self.assertFalse(live['request']['current'])
        self.assertEqual(live['request']['trial_decision_archive_sha256'], original['sha256'])
        self.assertNotIn('trial_decision_archive', live['request'])
        with patch.object(self.app.product_evidence, 'decision_export', side_effect=AssertionError('historical rebuild')):
            self.assertEqual(self.release.trial_decision(saved['id'], saved['sha256']), original)
        with self.assertRaisesRegex(ValueError, 'listing_review_request_changed'):
            self.release.trial_decision(saved['id'], '0' * 64)
        retried = self.create(handoff)
        self.assertEqual((retried['id'], retried['sha256']), (saved['id'], saved['sha256']))
        with self.assertRaisesRegex(ValueError, 'listing_release_trial_handoff_changed'):
            self.create(handoff, key='new-with-old-basis')
        with self.assertRaisesRegex(ValueError, 'listing_release_trial_handoff_changed'):
            self.release.review(saved['id'], '', 'acknowledged', '合成审阅', True, 'stale-ack')
        exported = json.loads(self.release.export(saved['id'], '')['content'])
        self.assertEqual(exported['request']['trial_handoff'], handoff)
        self.assertEqual(exported['request']['trial_decision_archive_sha256'], original['sha256'])
        self.assertFalse(exported['external_execution_allowed'])
        workspace = self.app.product_workspace
        replacement = workspace.supply.save(
            self.cid, quote['quote_id'], {**quote['fields'], 'purchase_cost': 40, 'source_ref': 'synthetic:replacement'},
            quote['revision'], workspace.get(self.cid)['source_sha256'], 'revised-listing-quote',
        )
        workspace.supply.select(self.cid, quote['quote_id'], replacement['sha256'],
                                workspace.get(self.cid)['source_sha256'], 'reselect-listing-quote')
        self.assertEqual(self.release.trial_decision(saved['id'], saved['sha256']), original)
        with self.app.core.db() as db:
            db.execute('UPDATE listing_trial_decision_files SET content=? WHERE request_id=?', ('{}', saved['id']))
        with self.assertRaisesRegex(ValueError, 'listing_release_integrity_failed'):
            self.release.trial_decision(saved['id'], saved['sha256'])

    def test_older_attached_decision_can_be_reconstructed_by_its_exact_reference(self):
        from research import canonical, digest
        self.fixture.hold_review()
        self.save_listing()
        handoff = self.release.get(**self.target)['trial_handoff']
        saved = self.create(handoff)
        data = self.release.request(saved['id'])['data']
        del data['trial_decision_archive']
        body = canonical(data)
        sha = digest(body)
        with self.app.core.db() as db:
            db.execute('UPDATE org_artifacts SET payload=?,sha=? WHERE id=?', (body, sha, saved['id']))
            db.execute('DELETE FROM listing_trial_decision_files WHERE request_id=?', (saved['id'],))
        self.fixture.save(key='source-after-attachment')
        rebuilt = self.release.trial_decision(saved['id'], sha)
        sheet = json.loads(rebuilt['content'])
        self.assertEqual(rebuilt['archive_status'], 'historical_reconstruction')
        self.assertEqual(sheet['review']['sha256'], handoff['review']['sha256'])
        self.assertFalse(sheet['review_current'])
        self.assertFalse(sheet['external_execution_allowed'])
        self.assertNotIn('trial_decision_archive_sha256', self.release.get(**self.target, request_id=saved['id'])['request'])

        plan = self.app.listings.get(**self.target)
        unattached = self.release.create(**self.target, expected_preview_sha256=plan['preview_sha256'],
                                         note='无决定单', confirmed=True, idempotency_key='without-decision')
        with self.assertRaisesRegex(ValueError, 'listing_release_trial_decision_not_found'):
            self.release.trial_decision(unattached['id'], unattached['sha256'])

    def test_unattached_application_cannot_skip_an_applicable_trial_gate(self):
        plan = self.save_listing()
        old = self.release.create(**self.target, expected_preview_sha256=plan['preview_sha256'],
                                  note='历史普通申请', confirmed=True, idempotency_key='before-trial')
        self.fixture.hold_review()
        view = self.release.get(**self.target, request_id=old['id'])
        self.assertTrue(view['trial_handoff_required'])
        self.assertIn('trial_handoff_attachment', view['request']['missing'])
        release = self.release.request(old['id'])
        self.release.review(old['id'], '', 'acknowledged', '合成已阅待核申请', True, 'read-hold')
        with patch.object(self.release, 'credentials', return_value=self.app.live.config()):
            with self.assertRaisesRegex(ValueError, 'listing_submission_trial_handoff_attachment_required'):
                self.app.listing_submissions.context(release, ready=True)
            # A broken optional projection must not make a review disappear as a prerequisite.
            with patch.object(self.app.product_evidence, 'decision_export', side_effect=ValueError('damaged review')):
                with self.assertRaisesRegex(ValueError, 'listing_submission_trial_handoff_review_required'):
                    self.app.listing_submissions.context(release, ready=True)

    def test_research_candidate_can_attach_its_review_to_an_explicit_new_offer(self):
        from organization_candidates import save_research_candidate
        with self.app.core.atomic():
            candidate = save_research_candidate(self.app.core, task_id='synthetic-new-product', product={
                'url':'https://example.com/new-research-candidate', 'title':'合成首次试销候选',
            })
        self.fixture.cid = candidate['id']
        review = self.fixture.hold_review()['review']
        self.target = {**self.target, 'case_id': candidate['id']}
        self.assertTrue(self.release.get(**self.target)['trial_handoff_required'])
        self.assertIsNone(self.release.get(**self.target)['trial_handoff'])
        self.save_listing(sku='CANDIDATE:research-placeholder')
        self.assertIsNone(self.release.get(**self.target)['trial_handoff'])
        self.save_listing(sku='SYN-EXPLICIT-FIRST-OFFER')
        handoff = self.release.get(**self.target)['trial_handoff']
        self.assertEqual(handoff['review']['id'], review['id'])
        self.assertEqual(handoff['target_sku'], 'SYN-EXPLICIT-FIRST-OFFER')
        self.assertEqual(handoff['target_kind'], 'new_candidate')
        self.assertIsNone(handoff['target_product_id'])
        self.assertIn('decision_not_trial', handoff['issues'])
        saved = self.create(handoff)
        self.assertEqual(self.release.trial_decision(saved['id'], saved['sha256'])['archive_status'], 'frozen')
        self.save_listing(sku='SYN-SECOND-PROPOSED-OFFER')
        self.assertFalse(self.release.get(**self.target, request_id=saved['id'])['request']['trial_handoff_current'])
        self.fixture.fixture.cid = candidate['id']
        self.fixture.fixture.case = candidate
        quote, checks = self.fixture.prepare_trial()
        self.fixture.save_trial_cost_documents(quote['sha256'])
        dossier = self.fixture.get()
        trial = self.fixture.call('review_save', payload={'decision':'trial','reason':'合成候选首发试销','checks':checks},
                                  expected_dossier_sha256=dossier['dossier_sha256'], idempotency_key='first-trial',
                                  actor='合成评审')['review']
        self.save_listing(sku='SYN-SECOND-PROPOSED-OFFER')
        current_handoff = self.release.get(**self.target)['trial_handoff']
        self.assertEqual(current_handoff['review']['id'], trial['id'])
        self.assertEqual(current_handoff['issues'], [])
        self.assertEqual(current_handoff['target_sku'], 'SYN-SECOND-PROPOSED-OFFER')
        approved = self.create(current_handoff, key='first-offer-with-trial')
        self.release.review(approved['id'], '', 'acknowledged', '合成已阅准确版本', True, 'approved-covered')
        with self.assertRaisesRegex(ValueError, 'listing_submission_checks_incomplete'):
            self.app.listing_submissions.context(self.release.request(approved['id']),ready=True)

    def test_attachment_failure_rolls_back_its_application_and_can_be_retried(self):
        self.fixture.hold_review()
        self.save_listing()
        handoff = self.release.get(**self.target)['trial_handoff']
        with self.app.core.db() as db:
            db.execute("CREATE TRIGGER fail_attachment BEFORE INSERT ON listing_trial_decision_files "
                       "BEGIN SELECT RAISE(ABORT, 'synthetic archive failure'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'synthetic archive failure'):
            self.create(handoff)
        self.assertIsNone(self.release.get(**self.target)['request'])
        with self.app.core.db() as db:
            db.execute('DROP TRIGGER fail_attachment')
        saved = self.create(handoff)
        self.assertEqual(self.release.trial_decision(saved['id'], saved['sha256'])['archive_status'], 'frozen')

    def test_hold_can_be_attached_for_review_and_preserves_other_listing_gates(self):
        self.fixture.hold_review()
        self.save_listing()
        held = self.release.get(**self.target)['trial_handoff']
        self.assertIn('decision_not_trial', held['issues'])
        self.assertIn('price_unchecked', held['issues'])
        self.assertIn('quantity_unchecked', held['issues'])
        local = self.create(held)
        self.release.review(local['id'], '', 'acknowledged', '合成已阅', True, 'held-ack')
        request = self.release.request(local['id'])
        with patch.object(self.release, 'credentials', return_value=self.app.live.config()):
            with self.assertRaisesRegex(ValueError, 'listing_submission_trial_handoff_review_required'):
                self.app.listing_submissions.context(request, ready=True)
        self.assertIn('trial_handoff_review', self.release.get(**self.target)['request']['missing'])
        self.assertIsNone(self.release.get(**{**self.target, 'store_ref':'different-store'})['trial_handoff'])
        self.save_listing(sku='OTHER-SKU')
        self.assertIsNone(self.release.get(**self.target)['trial_handoff'])

    def test_listing_price_currency_and_quantity_must_match_the_attached_trial(self):
        quote, checks = self.fixture.prepare_trial()
        self.fixture.save_trial_cost_documents(quote['sha256'])
        dossier = self.fixture.get()
        self.fixture.call('review_save', payload={'decision':'trial','reason':'合成本机试销','checks':checks},
                          expected_dossier_sha256=dossier['dossier_sha256'], idempotency_key='trial',
                          actor='合成评审')
        self.save_listing(price='101', currency='RUB', quantity=11)
        link = self.release.get(**self.target)['trial_handoff']
        self.assertEqual(link['issues'], ['currency_mismatch', 'price_outside_review', 'quantity_outside_review'])
        record = self.create(link)
        self.assertIn('trial_handoff_review', self.release.get(**self.target, request_id=record['id'])['request']['missing'])

    def test_active_mapping_carries_only_the_exact_candidate_review(self):
        from organization_candidates import save_research_candidate
        with self.app.core.atomic():
            candidate = save_research_candidate(self.app.core, task_id='synthetic-study', product={
                'url':'https://example.com/synthetic-candidate', 'title':'合成商品候选',
            })
        source, destination = candidate['id'], self.cid
        self.fixture.cid = source
        self.fixture.hold_review()
        self.fixture.cid = destination
        self.save_listing()
        self.assertFalse(self.release.get(**self.target)['trial_handoff_required'])
        self.assertIsNone(self.release.get(**self.target)['trial_handoff'])
        mapping = self.app.product_identity.save(
            source, destination, '合成规格', 'synthetic:identity', confirmed=True,
            expected_revision=0, idempotency_key='candidate-mapping',
        )
        self.assertTrue(self.release.get(**self.target)['trial_handoff_required'])
        self.assertIsNone(self.release.get(**self.target)['trial_handoff'])
        self.fixture.cid = source
        dossier = self.fixture.get()
        checks = {key:{'status':'pending','note':'合成待补','evidence_refs':[]} for key in dossier['criteria']}
        review = self.fixture.call('review_save', payload={'decision':'hold','reason':'合成已关联，待补证','checks':checks},
                                   expected_dossier_sha256=dossier['dossier_sha256'], idempotency_key='mapped-review',
                                   actor='合成评审')['review']
        self.fixture.cid = destination
        linked = self.release.get(**self.target)['trial_handoff']
        self.assertEqual(linked['review']['case_id'], source)
        self.assertEqual(linked['review']['id'], review['id'])
        self.assertEqual(linked['mapping'], {'id':mapping['id'],'revision':mapping['revision']})
        plan=self.app.listings.get(**self.target)
        unattached=self.release.create(**self.target,expected_preview_sha256=plan['preview_sha256'],
                                       note='合成未附评审',confirmed=True,idempotency_key='mapped-unattached')
        saved = self.create(linked)
        self.app.product_identity.withdraw(source, mapping['revision'], '合成证据失效', True, 'unlink')
        view = self.release.get(**self.target, request_id=saved['id'])
        self.assertIsNone(view['trial_handoff'])
        self.assertEqual(view['request']['trial_handoff'], linked)
        self.assertFalse(view['request']['trial_handoff_current'])
        prior = self.release.get(**self.target, request_id=unattached['id'])['request']
        self.assertTrue(prior['trial_handoff_required'])
        self.assertIn('trial_handoff_review',prior['missing'])

    def test_ready_context_enforces_compliance_vault_after_owner_review(self):
        from fixture_listing_submission import install, seed_compliance
        state = install(self.app)
        req = self.release.request(state['request_id'])
        sku = req['data']['frozen']['payload']['fields']['sku']
        # Seeded by install() -> context(..., ready=True) passes cleanly
        self.app.listing_submissions.context(req, ready=True)
        # Wipe compliance vault -> context(..., ready=True) MUST fail closed
        with self.app.core.atomic() as db:
            db.execute('DELETE FROM compliance_vault_certs WHERE sku=?', (sku,))
            db.execute('DELETE FROM compliance_vault_requests')
        with self.assertRaisesRegex(ValueError, 'listing_submission_compliance_blocked'):
            self.app.listing_submissions.context(req, ready=True)
        # historical_read=True skips compliance gate so post-dispatch recovery is never trapped
        self.app.listing_submissions.context(req, ready=False, historical_read=True)
        # Re-seed compliance -> context(..., ready=True) passes again
        seed_compliance(self.app, sku, idempotency_prefix='reseed-release-ctx')
        self.app.listing_submissions.context(req, ready=True)


if __name__=='__main__':unittest.main()
