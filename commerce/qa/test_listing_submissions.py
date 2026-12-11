"""Exact human-confirmed submission, durable one-shot intent and real synthetic readback."""
import copy,json,sys,time,unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parent)]
import test_owner_review as owner_fixtures
from fixture_listing_submission import metadata,seed_compliance
from listing_submission_protocol import ATTR_PATH,WRITE_PATH
from listing_release_reads import PRODUCT_PATH,IMPORT_PATH
from listing_action_protocol import READ_PATH

class ListingSubmissions(unittest.TestCase):
 def setUp(self):
  self.fixture=owner_fixtures.OwnerReviewTests();self.fixture.setUp();self.app=self.fixture.app;self.target=self.fixture.target;self.cid=self.fixture.cid;metadata(self.app)
  v=self.app.listings.get(**self.target);p=copy.deepcopy(v['payload']);p.update(language='ru',fulfillment='OGL synthetic',rules_ref='synthetic:current-rules');p['ozon']['attributes'] += [dict(id=8229,values=[dict(dictionary_value_id=20,value='Synthetic type')],source_ref='synthetic:type'),dict(id=4191,values=[dict(dictionary_value_id=0,value=p['fields']['description'])],source_ref='synthetic:description')]
  p['fields']['sku']=self.app.organization.case(self.cid)['scope']['sku']
  p['ozon']['publication']=dict(depth=100,width=80,height=50,dimension_unit='mm',weight=200,weight_unit='g',vat='0.22',source_ref='synthetic:package',vat_source_ref='synthetic:tax',description_attribute_id=4191)
  self.app.listings.save(**self.target,payload=p,expected_revision=v['revision'],expected_source_sha256=v['source_sha256']);self.fixture.record(self.fixture.get())
  v=self.app.listings.get(**self.target);self.assertFalse(v['missing'],v['checks']);r=self.app.listing_releases.create(**self.target,expected_preview_sha256=v['preview_sha256'],note='Synthetic publication request',confirmed=True,idempotency_key='request');self.rid=r['id']
  self.app.listing_releases.review(self.rid,'','acknowledged','Synthetic exact application read',True,'ack')
  self.s=self.app.listing_submissions;self.writes=[];self.reads=[];self.pid=self.app.organization.case(self.cid)['scope']['product_id'];self.sku=p['fields']['sku']
  self.certs=seed_compliance(self.app,self.sku)
  self.remote=dict(id=int(self.pid),offer_id=self.sku,name='Original synthetic title',price='90.00',currency_code='CNY',old_price='0',statuses=dict(is_created=True,is_failed=False))
  self.attrs=dict(id=int(self.pid),offer_id=self.sku,description_category_id=10,type_id=20,barcode='SYN-BAR',attributes=[dict(attribute_id=999,complex_id=0,values=[dict(dictionary_value_id=0,value='Original optional data')])],complex_attributes=[])
  self.urls=['https://example.com/original-synthetic.jpg']
  def reader(path,body,*args):
   self.reads.append((path,body))
   if path==PRODUCT_PATH:raw=dict(items=[copy.deepcopy(self.remote)])
   elif path==ATTR_PATH:raw=dict(result=[copy.deepcopy(self.attrs)])
   elif path==READ_PATH:raw=dict(items=[dict(product_id=int(self.pid),primary_photo=self.urls[:1],photo=self.urls[1:],color_photo=[],photo_360=[],errors=[])])
   elif path==IMPORT_PATH:raw=dict(result=dict(items=[dict(offer_id=self.sku,product_id=int(self.pid),status='imported',errors=[])]))
   else:raise AssertionError('unlisted endpoint')
   return raw,'b'*64
  self.s.reader=reader;self.app.listing_releases.reader=reader
  def write(body,*args):
   self.writes.append(copy.deepcopy(body));item=body['items'][0];self.remote.update(name=item['name'],price=item['price'],currency_code=item['currency_code']);self.urls=item['images'];return dict(result=dict(task_id=999)),'c'*64
  self.s.writer=write
 def tearDown(self):self.s.stop();self.fixture.tearDown()
 def wait(self):self.s.thread.join(5);self.assertFalse(self.s.thread.is_alive())
 def prepare(self,key='prepare'):
  self.s.probe(self.rid);self.wait();v=self.s.get(self.rid);self.assertTrue(v['ready_to_prepare'],v)
  return self.s.prepare(self.rid,v['request_sha256'],v['before']['sha256'],key)['plan']
 def submit(self,p,key='submit',**extra):
  args=dict(plan_id=p['id'],expected_event_sha256=p['event_sha256'],idempotency_key=key,expected_plan_sha256=p['sha256'],operator='Synthetic responsible operator',confirmed=True);args.update(extra);return self.app.invoke('commerce_listing_submission_submit',args)
 def test_exact_plan_requires_confirmation_and_import_is_not_sellable_receipt(self):
  p=self.prepare();self.assertTrue(p['can_submit']);self.assertEqual(p['body']['items'][0]['attributes'][0]['id'],101)
  self.assertTrue(any(r['id']==999 for r in p['body']['items'][0]['attributes']));self.assertEqual(self.writes,[])
  with self.assertRaisesRegex(ValueError,'confirmation_required'):self.submit(p,confirmed=False)
  self.submit(p);self.wait();v=self.s.get(self.rid);self.assertEqual(len(self.writes),1);self.assertEqual(v['plan']['state']['status'],'accepted')
  self.submit(p);self.assertEqual(len(self.writes),1)
  r=self.app.listing_releases.get(**self.target)['request'];self.assertEqual(r['external']['task_id'],'999');self.assertFalse(r['platform_submission_verified'])
  self.app.listing_releases.refresh(self.rid,r['event_sha256'],'readback');self.app.listing_releases.thread.join(5)
  self.assertEqual(self.s.get(self.rid)['plan']['state']['status'],'imported_needs_review')
  self.assertFalse(self.app.listing_releases.get(**self.target)['request']['platform_submission_verified'])
  with self.assertRaisesRegex(ValueError,'reference_locked'):self.app.listing_releases.bind(self.rid,self.app.listing_releases.get(**self.target)['request']['event_sha256'],'998','Synthetic replacement',True,'replace-task')
 def test_changed_remote_before_write_refuses_and_unknown_never_replays(self):
  p=self.prepare();self.remote['price']='91.00';self.submit(p);self.wait();self.assertEqual(self.writes,[])
  v=self.s.get(self.rid);self.assertFalse(v['plan']['can_submit']);self.assertEqual(v['plan']['state']['error'],'listing_submission_before_changed')
  p=self.prepare('current-before')
  def unknown(*args):self.writes.append(args[0]);raise ValueError('ozon_write_outcome_unknown')
  self.s.writer=unknown;self.submit(p,key='unknown');self.wait();v=self.s.get(self.rid);self.assertEqual(v['plan']['state']['status'],'unknown')
  with self.assertRaises(ValueError):self.submit(v['plan'],key='no-replay')
  from listing_submissions import ListingSubmissions
  other=ListingSubmissions(self.app);self.assertEqual(other.get(self.rid)['plan']['state']['status'],'unknown');self.assertEqual(len(self.writes),1)
 def test_saved_change_or_revoked_owner_signoff_cannot_execute(self):
  p=self.prepare();review=self.fixture.get();self.fixture.record(review,decision='withdrawn',key='withdraw-owner')
  with self.assertRaises(ValueError):self.submit(p)
  self.assertEqual(self.writes,[])
 def test_cancel_before_dispatch_and_corrupt_plan_fail_closed(self):
  p=self.prepare();self.s.cancel(p['id'],'','cancel');self.assertEqual(self.s.get(self.rid)['plan']['state']['status'],'cancelled')
  with self.assertRaises(ValueError):self.submit(p)
  with self.app.core.db()as db:db.execute("UPDATE org_artifacts SET sha='broken' WHERE id=?",(p['id'],))
  with self.assertRaisesRegex(ValueError,'integrity'):self.s.get(self.rid)
 def test_runtime_tracks_worker_and_transport_never_retries_http_body(self):
  import threading
  gate=threading.Event();original=self.s.reader
  self.s.reader=lambda *a:(gate.wait(3),original(*a))[1]
  self.s.probe(self.rid)
  self.assertGreater(self.app.invoke('commerce_runtime_status',{})['requested_local_work'],0);gate.set();self.wait()
  from ozon_product_writer import post_once
  from unittest.mock import MagicMock
  c=MagicMock();c.getresponse.side_effect=TimeoutError()
  p=self.prepare()
  with patch('ozon_product_writer.connection',return_value=c):
   with self.assertRaises(ValueError):post_once(p['body'],'123456','synthetic-key')
  self.assertEqual(c.request.call_count,1);self.assertEqual(c.request.call_args.args[:2],('POST',WRITE_PATH))
 def test_unknown_can_be_closed_only_by_fresh_remote_proof_and_explicit_owner_statement(self):
  p=self.prepare();original=self.s.writer
  def applied_but_reply_lost(body,*args):
   original(body,*args);item=body['items'][0];self.attrs.update(attributes=copy.deepcopy(item['attributes']),**{k:item[k]for k in ('depth','width','height','weight','dimension_unit','weight_unit')});raise ValueError('ozon_write_outcome_unknown')
  self.s.writer=applied_but_reply_lost;self.submit(p);self.wait();v=self.s.get(self.rid);self.assertEqual(v['plan']['state']['status'],'unknown')
  self.app.live.configure({'ozon_api_key':'synthetic-rotated-read-key'})
  # The original account may read with its rotated key; it cannot submit the old plan.
  r=self.app.listing_releases.get(**self.target)['request'];self.app.listing_releases.bind(self.rid,r['event_sha256'],'999','Synthetic operator matched the Ozon task',True,'recover-reference')
  r=self.app.listing_releases.get(**self.target)['request'];self.app.listing_releases.refresh(self.rid,r['event_sha256'],'recover-read');self.app.listing_releases.thread.join(5)
  self.s.probe(self.rid);self.wait()
  old=self.s.get(self.rid)
  self.assertTrue(old['resolution_evidence_ready'])
  # Even matching product details must be observed after the selected import receipt.
  self.app.listing_releases.refresh(self.rid,old['release_event_sha256'],'new-import-read');self.app.listing_releases.thread.join(5)
  r=self.app.listing_releases.get(**self.target)['request']
  original_event=next(event for event in r['history'] if event['action']=='read_completed')
  old=self.s.get(self.rid)
  self.assertFalse(old['resolution_evidence_ready'])
  with self.assertRaisesRegex(ValueError,'listing_submission_probe_after_readback_required'):
   self.s.finish(p['id'],old['plan']['event_sha256'],'stale-probe',old['before']['sha256'],old['release_event_sha256'],
                 'Synthetic owner','synthetic:old-probe','Synthetic probe before original readback',True)
  # A later local review is the head but it is not the platform capture.
  self.app.listing_releases.review(self.rid,r['event_sha256'],'needs_changes','Synthetic follow-up',True,'later-local-review')
  self.s.probe(self.rid);self.wait();v=self.s.get(self.rid)
  args=dict(plan_id=p['id'],expected_event_sha256=v['plan']['event_sha256'],idempotency_key='resolve',expected_before_sha256=v['before']['sha256'],expected_release_event_sha256=v['release_event_sha256'],operator='Synthetic owner',source_ref='synthetic:platform-review',note='Synthetic owner checked gallery, complete attributes, packaging and tax in the platform',confirmed=False)
  with self.assertRaisesRegex(ValueError,'confirmation_required'):self.s.finish(**args)
  result=self.s.finish(**{**args,'confirmed':True});self.assertEqual(result['plan']['state']['status'],'owner_confirmed')
  self.assertEqual(result['plan']['state']['completion_basis'],'owner_platform_attestation_not_transport_proof');self.assertEqual(len(self.writes),1)
  event_sha=result['plan']['event_sha256']
  references=result['plan']['state']['completion_evidence']
  self.assertEqual(references['readback']['event_id'],original_event['id'])
  self.assertEqual(references['readback']['sha256'],original_event['sha256'])
  self.assertEqual(references['platform_probe']['sha256'],v['before']['sha256'])
  self.assertEqual(references['application_event_sha256'],v['release_event_sha256'])
  decision=self.s.resolution_export(p['id'],event_sha)
  archive=json.loads(decision['content'])
  self.assertEqual(archive['readback']['event']['id'],original_event['id'])
  self.assertEqual(archive['request']['sha256'],p['request_sha256'])
  self.assertEqual(archive['platform_probe']['data']['before'],v['before']['before'])
  self.assertEqual(archive['owner_declaration']['event_sha256'],event_sha)
  self.assertEqual(archive['owner_declaration']['dispatch_operator'],'Synthetic responsible operator')
  self.assertEqual(archive['owner_declaration']['operator'],'Synthetic owner')
  self.assertFalse(archive['platform_submission_verified'])
  self.assertFalse(archive['external_execution_allowed'])
  with self.assertRaisesRegex(ValueError,'listing_submission_conflict'):
   self.s.resolution_export(p['id'],'0'*64)
  # New local platform reads cannot move the confirmation to different evidence.
  r=self.app.listing_releases.get(**self.target)['request']
  self.app.listing_releases.refresh(self.rid,r['event_sha256'],'later-read');self.app.listing_releases.thread.join(5)
  self.s.probe(self.rid);self.wait()
  with patch.object(self.app.listing_releases,'read_credentials',side_effect=AssertionError('archive accessed credentials')):
   self.assertEqual(self.s.resolution_export(p['id'],event_sha),decision)
  exported=json.loads(self.app.listing_releases.export(self.rid,self.app.listing_releases.get(**self.target)['request']['event_sha256'])['content'])
  self.assertFalse(exported['request']['platform_submission_verified']);self.assertEqual(exported['application_submission'],'operator_attested_after_unknown_dispatch')
  html=self.app.listing_releases.export(self.rid,self.app.listing_releases.get(**self.target)['request']['event_sha256'],format='html')['content'];self.assertIn('未知提交后由负责人核对声明，非传输证明',html);self.assertIn('整卡发布包装与税率',html)
  self.assertIn(original_event['sha256'],html);self.assertIn('负责人核对人',html)
  with self.app.core.db() as db:
   db.execute('UPDATE live_snapshots SET payload=? WHERE id=?',('{}',references['platform_probe']['snapshot_id']))
  with self.assertRaisesRegex(ValueError,'listing_submission_integrity'):
   self.s.resolution_export(p['id'],event_sha)
 def test_concurrent_confirmation_is_single_body_and_expired_plan_cannot_run(self):
  from concurrent.futures import ThreadPoolExecutor
  p=self.prepare()
  with patch('listing_submissions.time.time',return_value=time.time()+1900):
   with self.assertRaises(ValueError):self.submit(p,key='expired')
  with ThreadPoolExecutor(2)as pool:
   results=list(pool.map(lambda _:self.submit(p),range(2)))
  self.wait();self.assertEqual(len(self.writes),1)
 def test_inventory_product_missing_does_not_silently_create_new_sku(self):
  original=self.s.reader
  self.s.reader=lambda path,body,*a:({'items':[]},'a'*64)if path==PRODUCT_PATH else original(path,body,*a)
  self.s.probe(self.rid);self.wait();v=self.s.get(self.rid)
  self.assertFalse(v['ready_to_prepare']);self.assertEqual(v['worker']['error'],'listing_submission_existing_product_missing');self.assertEqual(self.writes,[])
 def test_new_candidate_can_probe_an_unused_offer_but_never_update_an_existing_offer(self):
  from organization_candidates import save_research_candidate
  with self.app.core.atomic():
   case=save_research_candidate(self.app.core,task_id='synthetic-first-product',product={'url':'https://example.com/new-offer','title':'Synthetic new offer'})
  target={**self.target,'case_id':case['id']}
  current=self.app.listings.get(**target)
  payload=copy.deepcopy(current['payload']);payload['fields']['sku']=self.sku
  saved=self.app.listings.save(**target,payload=payload,expected_revision=current['revision'],expected_source_sha256=current['source_sha256'])
  release=self.app.listing_releases.create(**target,expected_preview_sha256=saved['preview_sha256'],
                                           note='Synthetic candidate',confirmed=True,idempotency_key='candidate')
  self.s.probe(release['id']);self.wait()
  self.assertEqual(self.s.get(release['id'])['worker']['error'],'listing_submission_candidate_offer_in_use')
  self.assertEqual(self.reads,[(PRODUCT_PATH,{'offer_id':[self.sku]})])
  self.s.reader=lambda *_:({'items':[]},'b'*64)
  self.s.probe(release['id']);self.wait()
  self.assertEqual(self.s.get(release['id'])['before']['before']['kind'],'new')
  self.assertEqual(self.writes,[])
 def test_new_trial_review_blocks_a_prepared_unattached_request_before_transport(self):
  plan=self.prepare()
  self.assertTrue(plan['can_submit'])
  evidence=self.app.product_evidence.get(self.cid)
  checks={key:{'status':'pending','note':'Synthetic missing evidence','evidence_refs':[]} for key in evidence['criteria']}
  self.app.product_evidence.review_save(self.cid,{'decision':'hold','reason':'Synthetic HOLD','checks':checks},
                                        evidence['dossier_sha256'],'new-hold','Synthetic reviewer')
  self.assertFalse(self.s.get(self.rid,plan['id'])['plan']['can_submit'])
  with self.assertRaisesRegex(ValueError,'listing_submission_trial_handoff_attachment_required'):
   self.submit(plan)
  self.assertEqual(self.writes,[])
 def test_packaging_drift_and_known_preconnection_failure_never_send_body(self):
  p=self.prepare();self.attrs['width']=999;self.submit(p);self.wait();v=self.s.get(self.rid)
  self.assertEqual(v['plan']['state']['status'],'failed_before_dispatch');self.assertEqual(self.writes,[])
  p=self.prepare('prepare-current');from ozon_reader import ConnectionIssue
  self.s.writer=lambda *args:(_ for _ in ()).throw(ConnectionIssue('ozon_connect_failed_before_write'))
  self.submit(p,key='before-connect');self.wait();v=self.s.get(self.rid)
  self.assertFalse(v['plan']['state']['dispatch_started']);self.assertEqual(v['plan']['state']['status'],'failed_before_dispatch');self.assertEqual(self.writes,[])
 def test_unknown_blocks_another_plan_and_cannot_be_falsely_resolved(self):
  p=self.prepare();other=self.prepare('parallel-plan');self.s.writer=lambda *args:(_ for _ in ()).throw(ValueError('ozon_write_outcome_unknown'));self.submit(p);self.wait()
  other=self.s.get(self.rid,other['id'])['plan'];self.assertFalse(other['can_submit'])
  with self.assertRaises(ValueError):self.submit(other,key='second-submit')
  v=self.s.get(self.rid,p['id'])
  with self.assertRaisesRegex(ValueError,'fresh_import_proof_required'):
   self.s.finish(p['id'],v['plan']['event_sha256'],'false-complete',v['before']['sha256'],v['release_event_sha256'],'Synthetic owner','synthetic:unconfirmed','Synthetic statement without actual fresh proof',True)
  self.assertEqual(self.writes,[])

 def test_old_unknown_plan_stays_reachable_and_blocks_new_preparations(self):
  p=self.prepare('old-recovery')
  for i in range(10):self.prepare('later-draft-'+str(i))
  self.s.writer=lambda *args:(_ for _ in ()).throw(ValueError('ozon_write_outcome_unknown'))
  self.submit(p);self.wait()
  from listing_submissions import ListingSubmissions
  restarted=ListingSubmissions(self.app);v=restarted.get(self.rid)
  self.assertEqual(v['plan']['id'],p['id']);self.assertIn(p['id'],[r['id']for r in v['history']])
  self.assertFalse(v['ready_to_prepare'])
  with self.assertRaisesRegex(ValueError,'other_outcome_unresolved'):
   restarted.prepare(self.rid,v['request_sha256'],v['before']['sha256'],'blocked-new-draft')

 def test_same_product_remains_reserved_when_a_stale_record_has_another_sku(self):
  p=self.prepare();self.s.writer=lambda *args:(_ for _ in ()).throw(ValueError('ozon_write_outcome_unknown'))
  self.submit(p);self.wait();c=self.app.live.config()
  self.assertTrue(self.s.occupied_sku(c,'different-synthetic-sku',product_id=self.pid))
  self.assertFalse(self.s.occupied_sku(c,'different-synthetic-sku',product_id='999999'))
  self.assertFalse(self.s.occupied_sku({**c,'ozon_client_id':'654321'},'different-synthetic-sku',product_id=self.pid))

 def test_image_dispatch_rechecks_whole_card_after_worker_launch_gap(self):
  import threading
  from concurrent.futures import ThreadPoolExecutor
  from listing_action_protocol import CHECKS
  p=self.prepare();actions=self.app.listing_actions;actions.reader=self.s.reader;image_writes=[]
  self.assertEqual(p['sku'],self.app.organization.case(self.cid)['scope']['sku'])
  actions.writer=lambda *args:(image_writes.append(args[0])or{'result':{'pictures':[]}},'d'*64)
  actions.refresh(self.cid);actions.thread.join(5);v=actions.get(self.cid)
  actions.prepare(self.cid,v['source_sha256'],v['gallery']['sha256'],['https://example.com/synthetic-race.jpg'],'race-image')
  a=actions.get(self.cid)['items'][0]
  actions.review(a['id'],a['event_sha256'],'race-review',{k:dict(status='confirmed',source_ref='synthetic:'+k,note='Synthetic check')for k in CHECKS},'approved','Synthetic owner','owner_manual',True)
  a=actions.get(self.cid)['items'][0];paused=threading.Event();resume=threading.Event();launch=actions._launch
  def delayed_launch(*args):
   paused.set()
   if not resume.wait(5):raise AssertionError('Synthetic race did not resume')
   return launch(*args)
  def unknown(body,*args):self.writes.append(body);raise ValueError('ozon_write_outcome_unknown')
  self.s.writer=unknown
  with patch.object(actions,'_launch',side_effect=delayed_launch),ThreadPoolExecutor(1)as pool:
   pending=pool.submit(actions.submit,a['id'],a['event_sha256'],'race-submit',a['sha256'],True)
   self.assertTrue(paused.wait(2))
   try:
    self.submit(p);self.wait();self.assertEqual(self.s.get(self.rid)['plan']['state']['status'],'unknown')
   finally:resume.set()
   pending.result(5)
  actions.thread.join(5);self.assertFalse(actions.thread.is_alive())
  self.assertEqual(len(self.writes),1);self.assertEqual(image_writes,[])
  self.assertEqual(actions.get(self.cid)['items'][0]['state']['error'],'listing_action_other_outcome_unresolved')

 def test_deterministic_4xx_rejects_without_locking_sku_and_releases_config_lock_during_write(self):
  from ozon_product_writer import post_once
  from ozon_reader import ConnectionIssue
  from unittest.mock import MagicMock
  p=self.prepare('deterministic-400')
  for status,expected in ((400,'ozon_write_rejected'),(401,'ozon_auth_or_permission'),(403,'ozon_auth_or_permission'),(429,'ozon_rate_limited'),(500,'ozon_write_outcome_unknown')):
   c=MagicMock();r=MagicMock(status=status);r.read.return_value=b'{"message":"err"}';c.getresponse.return_value=r
   with patch('ozon_product_writer.connection',return_value=c):
    with self.assertRaisesRegex(ConnectionIssue,expected):post_once(p['body'],'123456','synthetic-key')
  lock_free=[]
  def reject_400(body,*args):
   import threading
   other=threading.Event()
   def probe():
    with self.app.live.config_lock:other.set()
   t=threading.Thread(target=probe);t.start();t.join(2)
   lock_free.append(other.is_set())
   raise ConnectionIssue('ozon_write_rejected',400)
  self.s.writer=reject_400
  self.submit(p,key='reject-400');self.wait()
  self.assertEqual(lock_free,[True])
  v=self.s.get(self.rid,p['id'])
  self.assertEqual(v['plan']['state']['status'],'failed_rejected')
  self.assertEqual(v['plan']['state']['error'],'ozon_write_rejected')
  self.assertFalse(v['plan']['can_submit'])
  self.assertFalse(self.s.occupied_sku(self.app.live.config(),p['sku'],product_id=self.pid))
  fresh=self.prepare('after-400')
  self.assertTrue(fresh['can_submit'])

 def _date_str(self,days=0):
  return (datetime.now(timezone.utc).date()+timedelta(days=days)).isoformat()

 def _upsert_cert(self,cert_type,ref,*,issued_at,expires_at=None,revoked=False,revocation_reason=None,expected_record_sha256=None,key):
  kwargs=dict(sku=self.sku,market_id='ozon_ru',cert_type=cert_type,certificate_ref=ref,evidence_sha256='a'*64,issuer='Synthetic Compliance Authority',issued_at=issued_at,confirmed=True,idempotency_key=key,actor='Synthetic Tester')
  if expires_at is not None:kwargs['expires_at']=expires_at
  if revoked:
   kwargs['revoked']=True;kwargs['revocation_reason']=revocation_reason or 'Synthetic revocation'
  if expected_record_sha256 is not None:kwargs['expected_record_sha256']=expected_record_sha256
  return self.app.compliance_vault.upsert(**kwargs)['item']

 def test_compliance_gate_blocks_empty_expired_revoked_fbo_and_unavailable_vault(self):
  self.s.probe(self.rid);self.wait()
  # Empty vault -> BLOCKED on get() (zero SQLite writes) and prepare()
  with self.app.core.atomic()as db:
   db.execute('DELETE FROM compliance_vault_certs WHERE sku=?',(self.sku,))
   db.execute('DELETE FROM compliance_vault_requests')
  with self.app.core.db()as db:ver_before=db.execute('PRAGMA data_version').fetchone()[0]
  v=self.s.get(self.rid)
  with self.app.core.db()as db:ver_after=db.execute('PRAGMA data_version').fetchone()[0]
  self.assertEqual(ver_before,ver_after)
  self.assertFalse(v['ready_to_prepare'])
  self.assertEqual(v['blocked_reason'],'listing_submission_compliance_blocked')
  self.assertEqual(v['compliance_gate'],dict(status='BLOCKED',sku=self.sku,market_id='ozon_ru',fulfillment_mode='OGL',missing_certs=['HS_CODE','RU_LABELING'],blocking_reasons=['missing_cert:HS_CODE','missing_cert:RU_LABELING'],expiring_reasons=[],vault_available=True))
  with self.assertRaisesRegex(ValueError,'listing_submission_compliance_blocked'):
   self.s.prepare(self.rid,v['request_sha256'],v['before']['sha256'],'prep-empty-vault')

  # Expired HS_CODE + not-yet-effective RU_LABELING -> BLOCKED with exact reasons
  hs_exp=self._upsert_cert('HS_CODE','85044095',issued_at=self._date_str(-90),expires_at=self._date_str(-1),key='hs-exp')
  ru_future=self._upsert_cert('RU_LABELING','RU-LBL-1',issued_at=self._date_str(15),expires_at=self._date_str(365),key='ru-future')
  v_exp=self.s.get(self.rid)
  self.assertFalse(v_exp['ready_to_prepare'])
  self.assertEqual(v_exp['blocked_reason'],'listing_submission_compliance_blocked')
  self.assertEqual(v_exp['compliance_gate']['status'],'BLOCKED')
  self.assertIn('expired_cert:HS_CODE',v_exp['compliance_gate']['blocking_reasons'])
  self.assertIn('not_yet_effective_cert:RU_LABELING',v_exp['compliance_gate']['blocking_reasons'])
  with self.assertRaisesRegex(ValueError,'listing_submission_compliance_blocked'):
   self.s.prepare(self.rid,v_exp['request_sha256'],v_exp['before']['sha256'],'prep-expired')

  # Revoked RU_LABELING -> BLOCKED with revoked_cert:RU_LABELING
  ru_rev=self._upsert_cert('RU_LABELING','RU-LBL-1',issued_at=self._date_str(-10),expires_at=self._date_str(180),revoked=True,revocation_reason='Synthetic recall',expected_record_sha256=ru_future['record_sha256'],key='ru-rev')
  v_rev=self.s.get(self.rid)
  self.assertEqual(v_rev['compliance_gate']['status'],'BLOCKED')
  self.assertIn('revoked_cert:RU_LABELING',v_rev['compliance_gate']['blocking_reasons'])
  self.assertIn('expired_cert:HS_CODE',v_rev['compliance_gate']['blocking_reasons'])

  # Activate HS_CODE + RU_LABELING -> PASS for OGL
  self._upsert_cert('HS_CODE','85044095',issued_at=self._date_str(-10),expires_at=self._date_str(180),expected_record_sha256=hs_exp['record_sha256'],key='hs-ok')
  self._upsert_cert('RU_LABELING','RU-LBL-2',issued_at=self._date_str(-10),expires_at=self._date_str(180),expected_record_sha256=ru_rev['record_sha256'],key='ru-ok')
  self.assertTrue(self.s.get(self.rid)['ready_to_prepare'])

  # Vault missing or raising MUST fail closed (listing_submission_compliance_vault_unavailable)
  orig_vault=self.app.compliance_vault
  try:
   self.app.compliance_vault=None
   v_missing=self.s.get(self.rid)
   self.assertFalse(v_missing['ready_to_prepare'])
   self.assertEqual(v_missing['blocked_reason'],'listing_submission_compliance_vault_unavailable')
   self.assertEqual(v_missing['compliance_gate']['status'],'UNAVAILABLE')
   self.assertFalse(v_missing['compliance_gate']['vault_available'])
   with self.assertRaisesRegex(ValueError,'listing_submission_compliance_vault_unavailable'):
    self.s.prepare(self.rid,v_missing['request_sha256'],v_missing['before']['sha256'],'prep-no-vault')
  finally:
   self.app.compliance_vault=orig_vault

  with patch.object(self.app.compliance_vault,'evaluate_gate',side_effect=RuntimeError('vault_db_locked')):
   v_err=self.s.get(self.rid)
   self.assertFalse(v_err['ready_to_prepare'])
   self.assertEqual(v_err['blocked_reason'],'listing_submission_compliance_vault_unavailable')
   self.assertFalse(v_err['compliance_gate']['vault_available'])
   with self.assertRaisesRegex(ValueError,'listing_submission_compliance_vault_unavailable'):
    self.s.prepare(self.rid,v_err['request_sha256'],v_err['before']['sha256'],'prep-err-vault')

  # FBO fulfillment requires EAC + CHESTNY_ZNAK in addition to HS_CODE + RU_LABELING
  fbo_req=copy.deepcopy(self.app.listing_releases.request(self.rid))
  fbo_req['data']['frozen']['payload']['fulfillment']='Ozon FBO'
  fbo_gate=self.s.compliance_gate(fbo_req)
  self.assertEqual(fbo_gate['status'],'BLOCKED')
  self.assertEqual(fbo_gate['fulfillment_mode'],'FBO')
  self.assertIn('EAC',fbo_gate['missing_certs'])
  self.assertIn('CHESTNY_ZNAK',fbo_gate['missing_certs'])
  self.assertEqual(self.writes,[])

 def test_compliance_expiring_soon_warns_without_blocking_submission(self):
  self._upsert_cert('RU_LABELING','RU-LBL-SOON',issued_at=self._date_str(-10),expires_at=self._date_str(10),expected_record_sha256=self.certs['RU_LABELING']['record_sha256'],key='ru-soon')
  p=self.prepare('prep-expiring-soon')
  v=self.s.get(self.rid,p['id'])
  self.assertTrue(v['ready_to_prepare'])
  self.assertIsNone(v['blocked_reason'])
  self.assertTrue(v['plan']['can_submit'])
  self.assertEqual(v['compliance_gate']['status'],'PASS')
  self.assertTrue(v['compliance_gate']['vault_available'])
  self.assertEqual(v['compliance_gate']['expiring_reasons'],['expiring_within_30d:RU_LABELING:10d'])
  self.submit(p,key='submit-expiring-soon');self.wait()
  self.assertEqual(len(self.writes),1)
  self.assertEqual(self.s.get(self.rid,p['id'])['plan']['state']['status'],'accepted')

 def test_midflight_cert_revocation_blocks_submit_and_dispatch_before_writer(self):
  # Part A: Revoked after prepare() blocks submit() immediately with zero wire traffic
  p=self.prepare('prep-before-revoke')
  self.assertTrue(p['can_submit'])
  hs_rev=self._upsert_cert('HS_CODE','85044095',issued_at=self._date_str(-10),expires_at=self._date_str(180),revoked=True,revocation_reason='Midflight audit hold',expected_record_sha256=self.certs['HS_CODE']['record_sha256'],key='hs-mid-revoke')
  v_blk=self.s.get(self.rid,p['id'])
  self.assertFalse(v_blk['ready_to_prepare'])
  self.assertFalse(v_blk['plan']['can_submit'])
  self.assertEqual(v_blk['blocked_reason'],'listing_submission_compliance_blocked')
  self.assertIn('revoked_cert:HS_CODE',v_blk['compliance_gate']['blocking_reasons'])
  with self.assertRaisesRegex(ValueError,'listing_submission_compliance_blocked'):
   self.submit(p,key='submit-after-revoke')
  self.assertEqual(self.writes,[])

  # Part B: TOCTOU race — revoked AFTER submit() starts worker, inside dispatch() before self.writer
  hs_ok=self._upsert_cert('HS_CODE','85044095',issued_at=self._date_str(-10),expires_at=self._date_str(180),expected_record_sha256=hs_rev['record_sha256'],key='hs-reactivate')
  p2=self.prepare('prep-toctou')
  orig_reader=self.s.reader;revoked_in_flight=[]
  def revoking_reader(path,body,*args):
   if path==PRODUCT_PATH and not revoked_in_flight:
    revoked_in_flight.append(True)
    self._upsert_cert('HS_CODE','85044095',issued_at=self._date_str(-10),expires_at=self._date_str(180),revoked=True,revocation_reason='TOCTOU revoke during dispatch',expected_record_sha256=hs_ok['record_sha256'],key='hs-toctou-revoke')
   return orig_reader(path,body,*args)
  self.s.reader=revoking_reader
  self.submit(p2,key='submit-toctou');self.wait()
  self.assertEqual(revoked_in_flight,[True])
  self.assertEqual(self.writes,[])
  v2=self.s.get(self.rid,p2['id'])
  self.assertEqual(v2['plan']['state']['status'],'failed_before_dispatch')
  self.assertFalse(v2['plan']['state']['dispatch_started'])
  self.assertEqual(v2['plan']['state']['error'],'listing_submission_compliance_blocked')
  with self.app.core.db()as db:
   write_rows=db.execute('SELECT COUNT(*) FROM live_http WHERE endpoint=?',(WRITE_PATH,)).fetchone()[0]
  self.assertEqual(write_rows,0)

 def test_unknown_recovery_succeeds_even_when_cert_revoked_after_dispatch(self):
  p=self.prepare('prep-unknown-recovery');original=self.s.writer
  def applied_then_unknown(body,*args):
   original(body,*args);item=body['items'][0]
   self.attrs.update(attributes=copy.deepcopy(item['attributes']),**{k:item[k]for k in ('depth','width','height','weight','dimension_unit','weight_unit')})
   raise ValueError('ozon_write_outcome_unknown')
  self.s.writer=applied_then_unknown
  self.submit(p,key='submit-unknown-rec');self.wait()
  self.assertEqual(self.s.get(self.rid,p['id'])['plan']['state']['status'],'unknown')

  # Revoke BOTH certs after dispatch — new prepare() must stay BLOCKED, while unknown recovery MUST succeed!
  self._upsert_cert('HS_CODE','85044095',issued_at=self._date_str(-10),expires_at=self._date_str(180),revoked=True,revocation_reason='Post-dispatch revoke',expected_record_sha256=self.certs['HS_CODE']['record_sha256'],key='hs-post-rev')
  self._upsert_cert('RU_LABELING','RU-LBL-SYN-001',issued_at=self._date_str(-10),expires_at=self._date_str(180),revoked=True,revocation_reason='Post-dispatch revoke',expected_record_sha256=self.certs['RU_LABELING']['record_sha256'],key='ru-post-rev')
  blocked_view=self.s.get(self.rid,p['id'])
  self.assertFalse(blocked_view['ready_to_prepare'])
  self.assertEqual(blocked_view['compliance_gate']['status'],'BLOCKED')

  r=self.app.listing_releases.get(**self.target)['request']
  self.app.listing_releases.bind(self.rid,r['event_sha256'],'999','Synthetic matched task',True,'rec-bind')
  r=self.app.listing_releases.get(**self.target)['request']
  self.app.listing_releases.refresh(self.rid,r['event_sha256'],'rec-refresh');self.app.listing_releases.thread.join(5)
  self.s.probe(self.rid);self.wait()
  v=self.s.get(self.rid,p['id'])
  self.assertTrue(v['resolution_evidence_ready'],v)
  finished=self.s.finish(p['id'],v['plan']['event_sha256'],'rec-finish',v['before']['sha256'],v['release_event_sha256'],'Synthetic owner','synthetic:platform-review','Verified despite post-dispatch cert revocation',True)
  self.assertEqual(finished['plan']['state']['status'],'owner_confirmed')
  exported=self.s.resolution_export(p['id'],finished['plan']['event_sha256'])
  self.assertEqual(json.loads(exported['content'])['owner_declaration']['status'],'owner_confirmed')
  self.assertEqual(len(self.writes),1)
