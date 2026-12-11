"""Product-bound evidence and local selection decisions; no marketplace writes."""
from pathlib import Path
from datetime import datetime, timedelta, timezone
import base64, copy, hashlib, json, sys, unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import test_organization as fixtures
from service import TOOLS

def stamp(days=0):
    return (datetime.now(timezone.utc)+timedelta(days=days)).isoformat()

MEASURED_PACKAGING = {'length_cm': 11, 'width_cm': 8, 'height_cm': 5, 'weight_kg': .23, 'units_per_pack': 1}

class ProductEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.OrganizationTests();self.fixture.setUp()
        self.app,self.cid=self.fixture.app,self.fixture.cid
        self.observed=stamp()
    def tearDown(self):self.fixture.tearDown()
    def call(self,op,**args):
        return self.app.invoke('commerce_product_evidence_'+op,{'case_id':self.cid,**args},'test')
    def get(self):return self.call('get')
    def source(self,**extra):
        return {'kind':'supplier','platform':'1688','market':'RU','merchant':'合成供货商','label':'合成供货源','url':'https://detail.1688.com/offer/123456.html','model':'A1','variant':'银色单篮','observed_at':self.observed,'valid_until':'','review_state':'unreviewed','verification_note':'待样品核对','rights_status':'reference_only','rights_evidence':'','notes':'仅合成测试来源','quote_ids':[],'images':[],'metrics':{},'archived':False,**extra}
    def save(self,payload=None,entry_id='',revision=0,key=None,snapshot=None):
        return self.call('source_save',entry_id=entry_id,payload=payload or self.source(),expected_revision=revision,expected_dossier_sha256=snapshot or self.get()['dossier_sha256'],idempotency_key=key or 'save-'+str(revision)+'-'+entry_id,actor='合成操作者')
    def archive_competitor(self,n,price=100,market='RU',merchant=None,currency='CNY',price_units=1):
        from unittest.mock import patch
        image_url='https://example.com/image/'+str(n)+'.webp'
        metrics={'price':price,'currency':currency,'sales_units':10,'window_days':28}
        if price_units is not None:metrics['price_units']=price_units
        source=self.save(self.source(kind='competitor',platform='other',market=market,merchant=merchant or '合成商家'+str(n),url='https://example.com/competitor/'+str(n),label='合成竞品'+str(n),review_state='checked',verification_note='合成可比资料',images=[{'url':image_url,'media_id':'','label':'合成原图链接','role':'original'}],metrics=metrics),key='competitor-'+str(n))['entry']
        raw=b'RIFF'+(100).to_bytes(4,'little')+b'WEBP'+b'VP8 '+('synthetic-competitor-'+str(n)).encode()
        begin=self.call('upload_begin',entry_id=source['id'],expected_entry_sha256=source['sha256'],filename='competitor-'+str(n)+'.webp',size=len(raw),sha256=hashlib.sha256(raw).hexdigest(),source_url=image_url,role='original',actor='合成上传')
        self.call('upload_chunk',upload_id=begin['upload_id'],index=0,content_base64=base64.b64encode(raw).decode())
        with patch.object(self.app.creative,'probe',return_value={'width':100,'height':100,'duration_seconds':0,'has_audio':False}):
            return self.call('upload_finish',upload_id=begin['upload_id'])
    def proposal(self):
        return {'customer_need':'水槽收纳','selection_reason':'合成评估，尚未验证','differentiation':'待比较','risks':'待样品与实价','currency':'RUB','trial_quantity':None,'trial_budget':None,'max_loss':None,'min_contribution_rate':None,'conditions':'先补证'}
    def test_execution_projection_includes_exact_nested_case_and_preserves_original_status(self):
        own=self.app.core.invoke('commerce_task_create',{'idempotency_key':'nested-own','kind':'analysis','input':{'scope':{'case_id':self.cid},'title':'原扩展执行'}})
        self.app.core.invoke('commerce_task_create',{'idempotency_key':'nested-other','kind':'analysis','input':{'scope':{'case_id':'other-case'},'title':'别的商品'}})
        rows=self.get()['executions']
        self.assertTrue(any(r['id']==own['id'] and r['status']=='queued'for r in rows))
        self.assertFalse(any(r['title']=='别的商品'for r in rows))
    def test_origin_open_uses_only_saved_version_bound_public_url(self):
        from unittest.mock import patch
        entry=self.save(key='origin')['entry']
        with patch('webbrowser.open',return_value=True)as opened:
            result=self.call('origin_open',entry_id=entry['id'],expected_entry_sha256=entry['sha256'],index=-1)
            opened.assert_called_once_with(entry['url'],new=2)
            self.assertEqual(result['status'],'requested')
        with patch('webbrowser.open')as opened:
            with self.assertRaises(ValueError):self.call('origin_open',entry_id=entry['id'],expected_entry_sha256='0'*64,index=-1)
            with self.assertRaises(ValueError):self.call('origin_open',entry_id=entry['id'],expected_entry_sha256=entry['sha256'],index=0)
            opened.assert_not_called()
    def test_registry_and_empty_dossier_preserve_unknowns(self):
        d=self.get()
        self.assertEqual(d['case_id'],self.cid)
        self.assertIn('1688',[p['id']for p in d['platforms']])
        self.assertIn('yiwugo',[p['id']for p in d['platforms']])
        self.assertEqual(d['sources'],[])
        self.assertEqual(d['economics']['status'],'HOLD')
        self.assertFalse(d['external_execution_allowed'])
        self.assertIn('commerce_product_evidence_review_save',[t[0]for t in TOOLS])
    def test_supplier_save_history_idempotency_and_conflict(self):
        first=self.save(key='first');self.assertEqual(first['entry']['revision'],1)
        retry=self.save(key='first',snapshot=first['previous_dossier_sha256'])
        self.assertEqual(retry['entry']['id'],first['entry']['id'])
        self.assertEqual(len(self.get()['sources']),1)
        data=self.source(notes='已补充')
        second=self.save(data,first['entry']['id'],1,'second')
        self.assertEqual([x['revision']for x in second['entry']['history']],[2,1])
        with self.assertRaisesRegex(ValueError,'conflict|changed'):
            self.save(data,first['entry']['id'],1,'stale')
    def test_changed_external_input_invalidates_write_guard(self):
        old=self.get()['dossier_sha256'];self.app.organization.set_currency(self.cid,'RUB')
        with self.assertRaisesRegex(ValueError,'changed'):
            self.save(snapshot=old)
    def test_platform_identity_and_credential_or_private_urls_rejected(self):
        for url in ['https://yiwugo.com/product/1.html','https://user:pass@detail.1688.com/offer/1.html','https://127.0.0.1/x','https://detail.1688.com/offer/1.html?access_token=secret']:
            with self.subTest(url=url),self.assertRaises(ValueError):self.save(self.source(url=url))
        self.save(self.source(platform='yiwugo',url='https://www.yiwugo.com/product/detail/123456.html'),key='yiwu')
    def test_supplier_product_slug_and_secret_token_boundary(self):
        url='https://supplier.example/product/Wood-Desk-Stationery-Organizer-Storage-Box.html'
        saved=self.save(self.source(platform='other',url=url))
        self.assertEqual(saved['entry']['url'],url)
        with self.assertRaisesRegex(ValueError,'invalid_text'):
            self.save(self.source(platform='other',url='https://supplier.example/product/sk-'+'x'*24),key='token')

    def test_cross_case_or_unknown_quote_reference_rejected(self):
        with self.assertRaisesRegex(ValueError,'reference'):
            self.save(self.source(quote_ids=['not-this-case']))
    def test_quote_and_cost_are_original_domain_values(self):
        self.app.organization.set_currency(self.cid,'RUB')
        w=self.app.product_workspace.get(self.cid)
        self.app.product_workspace.supply.save(self.cid,'testq',{'supplier':'原报价','currency':'CNY','purchase_cost':8},0,w['source_sha256'],'quote')
        self.save(self.source(quote_ids=['testq']))
        d=self.get()
        self.assertEqual(d['quotes'][0]['fields']['purchase_cost'],8)
        self.assertEqual(d['sources'][0]['quote_ids'],['testq'])
        self.assertEqual(d['economics']['status'],'HOLD')
        self.assertNotIn('purchase_cost',d['sources'][0])
    def test_proposal_versions_and_review_expiry_on_change(self):
        d=self.get();p=self.call('proposal_save',payload=self.proposal(),expected_revision=0,expected_dossier_sha256=d['dossier_sha256'],idempotency_key='proposal',actor='操作者')
        self.assertEqual(p['proposal']['revision'],1)
        review=self.hold_review()
        self.assertTrue(review['review']['current'])
        self.save(key='changed-source')
        self.assertFalse(self.get()['reviews'][0]['current'])
    def hold_review(self):
        d=self.get()
        checks={k:{'status':'pending','note':'资料尚缺','evidence_refs':[]}for k in d['criteria']}
        return self.call('review_save',payload={'decision':'hold','reason':'等待需求、正式报价、样品和完整费用','checks':checks},expected_dossier_sha256=d['dossier_sha256'],idempotency_key='review-hold',actor='合成评审')
    def test_hold_is_immutable_local_review_not_permission(self):
        r=self.hold_review()['review'];self.assertEqual(r['decision'],'hold')
        self.assertFalse(r['external_execution_allowed'])
        self.assertEqual(len(self.get()['reviews']),1)
    def test_trial_decision_sheet_exports_frozen_review_without_raw_source_notes(self):
        review=self.hold_review()['review']
        exported=self.call('decision_export',review_id=review['id'])
        self.assertEqual(exported['filename'],'trial-decision-'+self.cid+'-'+review['id']+'.json')
        self.assertEqual(exported['sha256'],hashlib.sha256(exported['content'].encode('utf-8')).hexdigest())
        self.assertFalse(exported['external_execution_allowed'])
        document=json.loads(exported['content'])
        self.assertEqual(document['schema'],'commerce-trial-decision-sheet-v1')
        self.assertEqual(document['review']['id'],review['id'])
        self.assertEqual(document['review']['decision'],'hold')
        self.assertTrue(document['review_current'])
        self.assertEqual(set(document['checks']),set(document['criteria']))
        self.assertFalse(document['external_execution_allowed'])
        self.assertNotIn('仅合成测试来源',exported['content'])
        self.assertNotIn('sources',document)

    def test_old_decision_sheet_keeps_its_quote_and_cost_after_reselection(self):
        workspace = self.app.product_workspace
        unit_cost = self.fixture.prepare_cost()
        self.app.organization.set_currency(self.cid, 'RUB')
        quote_fields = {
            'supplier': '合成供应商', 'currency': 'RUB', 'purchase_cost': 30,
            'lead_time_days': 14, 'moq': 1, 'source_ref': 'synthetic:quote-v1',
            'valid_until': stamp(7),
            'packaging': {'length_cm': 10, 'width_cm': 8, 'height_cm': 5,
                          'weight_kg': 0.2, 'units_per_pack': 1},
        }

        def select_quote(revision, fields):
            quote = workspace.supply.save(
                self.cid, 'decision-quote', fields, revision - 1,
                workspace.get(self.cid)['source_sha256'], f'decision-q{revision}',
            )
            workspace.supply.select(
                self.cid, quote['quote_id'], quote['sha256'],
                workspace.get(self.cid)['source_sha256'], f'decision-select{revision}',
            )
            self.app.organization.record(
                self.cid, 'economics',
                dict(unit_cost, currency='RUB', purchase_cost=fields['purchase_cost']),
                f'decision-cost{revision}',
            )
            return quote

        quote_v1 = select_quote(1, quote_fields)
        review = self.hold_review()['review']
        first = json.loads(self.call('decision_export', review_id=review['id'])['content'])
        self.assertEqual(first['selected_quote']['sha256'], quote_v1['sha256'])
        self.assertEqual(first['cost']['status'], 'CALCULATED')
        quote_v2 = select_quote(2, dict(quote_fields, purchase_cost=40, source_ref='synthetic:quote-v2'))
        newer = self.get()
        self.assertNotEqual(newer['economics']['total_cost'], first['cost']['total_cost'])
        self.assertTrue(any(quote['sha256'] == quote_v2['sha256'] for quote in newer['quotes']))

        exported = json.loads(self.call('decision_export', review_id=review['id'])['content'])
        self.assertFalse(exported['review_current'])
        self.assertEqual(exported['review'], first['review'])
        self.assertEqual(exported['selected_quote'], first['selected_quote'])
        self.assertEqual(exported['cost'], first['cost'])
        self.assertEqual(exported['trial_cost'], first['trial_cost'])
        self.assertEqual(exported['cost_reference'], first['cost_reference'])
        self.assertEqual(exported['workspace_source_sha256'], first['workspace_source_sha256'])
        self.assertEqual(exported['basis_status'], 'frozen')
        self.assertEqual(exported['case']['market'], 'RU')
        self.assertFalse(exported['external_execution_allowed'])

    def test_stale_legacy_decision_marks_missing_basis_without_using_current_values(self):
        from research import canonical, digest

        review = self.hold_review()['review']
        # Recreate the on-disk shape written before a decision basis was saved.
        legacy = {key: value for key, value in review.items()
                  if key not in ('sha256', 'current', 'decision_basis')}
        legacy['sha256'] = digest(canonical(legacy))
        with self.app.core.db() as db:
            db.execute(
                'UPDATE product_evidence_reviews SET document=? WHERE case_id=? AND id=?',
                (canonical(legacy), self.cid, legacy['id']),
            )

        current = json.loads(self.call('decision_export', review_id=legacy['id'])['content'])
        self.assertEqual(current['basis_status'], 'matched_legacy')
        self.assertTrue(current['review_current'])
        self.fixture.prepare_cost()
        self.assertEqual(self.get()['economics']['status'], 'CALCULATED')

        stale = json.loads(self.call('decision_export', review_id=legacy['id'])['content'])
        self.assertFalse(stale['review_current'])
        self.assertEqual(stale['basis_status'], 'unavailable_legacy')
        self.assertEqual(stale['workspace_source_sha256'], legacy['snapshot']['source_sha256'])
        self.assertIsNone(stale['selected_quote'])
        self.assertIsNone(stale['cost']['total_cost'])
        self.assertEqual(stale['review']['readiness'], legacy['readiness'])
    def test_trial_cannot_be_granted_from_self_declared_checks(self):
        source=self.save()['entry'];d=self.get()
        ref='source:'+source['id']+'@1'
        checks={k:{'status':'pass','note':'宣称通过','evidence_refs':[ref]}for k in d['criteria']}
        with self.assertRaisesRegex(ValueError,'trial_not_ready'):
            self.call('review_save',payload={'decision':'trial','reason':'不能靠勾选放行','checks':checks},expected_dossier_sha256=d['dossier_sha256'],idempotency_key='fake-trial',actor='合成评审')
    def test_evidence_refs_cannot_cross_scope_or_be_fabricated(self):
        d=self.get()
        checks={k:{'status':'pending','note':'待核','evidence_refs':[]}for k in d['criteria']}
        checks['demand']={'status':'pass','note':'无效引用','evidence_refs':['source:foreign@1']}
        with self.assertRaisesRegex(ValueError,'reference'):
            self.call('review_save',payload={'decision':'hold','reason':'无效','checks':checks},expected_dossier_sha256=d['dossier_sha256'],idempotency_key='badref',actor='操作者')
    def test_commercial_rights_cannot_be_checked_without_proof(self):
        with self.assertRaisesRegex(ValueError,'rights'):
            self.save(self.source(rights_status='authorized'))
    def test_archive_keeps_old_original_source(self):
        row=self.save()['entry']
        changed=self.source(archived=True)
        result=self.save(changed,row['id'],1,'archive')['entry']
        self.assertTrue(result['archived'])
        self.assertEqual(len(result['history']),2)
        self.assertEqual(result['history'][1]['payload']['url'],self.source()['url'])
    def test_unrelated_task_does_not_expire_review(self):
        r=self.hold_review()['review']
        self.app.core.invoke('commerce_task_create',{'kind':'report','input':{'title':'unrelated'},'idempotency_key':'unrelated'})
        self.assertEqual(self.get()['reviews'][0]['current'],True)
        self.assertEqual(self.get()['reviews'][0]['id'],r['id'])
    def test_original_executions_stay_case_bound(self):
        for label,case in [('ours',self.cid),('other','unrelated-case')]:
            self.app.core.invoke('commerce_task_create',{'kind':'report','input':{'title':label,'organization_case':case},'idempotency_key':label})
        d=self.get();titles=[t['title']for t in d['executions']]
        self.assertIn('ours',titles);self.assertNotIn('other',titles)
    def test_unknown_save_can_be_reconciled_without_a_second_mutation(self):
        first=self.save(key='receipt-key')['entry']
        r=self.call('operation_get',idempotency_key='receipt-key')
        self.assertEqual(r['status'],'saved');self.assertEqual(r['id'],first['id'])
        self.assertEqual(self.call('operation_get',idempotency_key='missing')['status'],'not_found')
        self.assertEqual(len(self.get()['sources']),1)

    def test_new_record_cannot_adopt_a_foreign_or_unknown_identity(self):
        with self.assertRaisesRegex(ValueError,'not_found'):
            self.save(entry_id='ev_'+'e'*32,key='foreign-entry')

    def test_nullable_market_metrics_stay_unknown_instead_of_crashing(self):
        self.save(self.source(kind='competitor',platform='other',merchant='合成商家',url='https://example.com/product',metrics={'price':None,'currency':None,'sales_units':None,'searches':None,'window_days':None},review_state='checked',verification_note='无数据，保留未知'))
        d=self.get()
        self.assertIsNone(d['sources'][0]['metrics']['currency'])
        self.assertFalse(d['readiness']['trial_prerequisites_met'])
        with self.assertRaisesRegex(ValueError,'invalid_currency'):
            self.save(self.source(metrics={'price':1,'currency':123}),key='invalid-currency')

    def test_demand_metric_with_no_retraceable_source_stays_pending(self):
        demand_gap = '缺少已核对、注明时间窗的真实需求数据'
        draft = self.source(kind='market', platform='other', url='',
                            review_state='checked', verification_note='合成备注',
                            metrics={'searches': 25, 'window_days': 14})
        entry = self.save(draft, key='draft-demand')['entry']
        self.assertIn(demand_gap, self.get()['readiness']['gaps'])
        row = self.save(dict(draft, url='https://example.com/ru-window'),
                        entry['id'], 1, 'sourced-demand')['entry']
        self.assertNotIn(demand_gap, self.get()['readiness']['gaps'])
        self.save(dict(draft, url=row['url'], valid_until=stamp(-1)),
                  entry['id'], 2, 'expired-demand')
        self.assertIn(demand_gap, self.get()['readiness']['gaps'])

    def test_competitor_requires_an_archived_original_image(self):
        self.save(self.source(kind='competitor',platform='other',merchant='合成商家',url='https://example.com/unarchived',review_state='checked',verification_note='价格已核对但原图未归档',images=[{'url':'https://example.com/unarchived.webp','media_id':'','label':'未归档原图','role':'original'}],metrics={'price':100,'price_units':1,'currency':'CNY','sales_units':10,'window_days':28}),key='unarchived-competitor')
        self.assertIn('至少补齐两个独立商家的同币种、同装数竞品价格与原图',self.get()['readiness']['gaps'])
        self.archive_competitor(1)
        self.assertIn('至少补齐两个独立商家的同币种、同装数竞品价格与原图',self.get()['readiness']['gaps'])
        self.archive_competitor(2)
        self.assertNotIn('至少补齐两个独立商家的同币种、同装数竞品价格与原图',self.get()['readiness']['gaps'])

    def test_market_scope_must_match_the_case(self):
        self.archive_competitor(1,market='US')
        self.archive_competitor(2,market='US')
        self.assertIn('至少补齐两个独立商家的同币种、同装数竞品价格与原图',self.get()['readiness']['gaps'])
        self.archive_competitor(3,market='RU')
        self.assertIn('至少补齐两个独立商家的同币种、同装数竞品价格与原图',self.get()['readiness']['gaps'])
        self.archive_competitor(4,market='RU')
        self.assertNotIn('至少补齐两个独立商家的同币种、同装数竞品价格与原图',self.get()['readiness']['gaps'])
        with self.assertRaisesRegex(ValueError,'invalid_market'):
            self.save(self.source(market='USA'),key='invalid-market')

    def test_competitor_and_market_sources_require_explicit_market(self):
        for kind in ('competitor','market'):
            with self.subTest(kind=kind),self.assertRaisesRegex(ValueError,'market_required'):
                self.save(self.source(kind=kind,platform='other',market='',url='https://example.com/'+kind),key='missing-market-'+kind)
        self.save(self.source(kind='supplier',market=''),key='supplier-market-unknown')

    def test_competitor_requires_explicit_merchant_and_readiness_deduplicates_it(self):
        with self.assertRaisesRegex(ValueError,'merchant_required'):
            self.save(self.source(kind='competitor',platform='other',merchant='',url='https://example.com/no-merchant'),key='missing-merchant')
        self.archive_competitor(1,merchant='同一商家')
        self.archive_competitor(2,merchant='同一商家')
        self.assertEqual(self.get()['readiness']['competitor_merchant_count'],1)
        self.assertIn('至少补齐两个独立商家的同币种、同装数竞品价格与原图',self.get()['readiness']['gaps'])
        self.archive_competitor(3,merchant='另一商家')
        self.assertEqual(self.get()['readiness']['competitor_merchant_count'],2)
        self.assertNotIn('至少补齐两个独立商家的同币种、同装数竞品价格与原图',self.get()['readiness']['gaps'])

    def test_prices_with_unknown_offer_size_do_not_pass_competitor_readiness(self):
        self.archive_competitor(1, price_units=None)
        self.archive_competitor(2, price_units=None)
        self.assertEqual(self.get()['readiness']['competitor_merchant_count'], 0)

    def test_offer_size_is_optional_but_must_be_a_positive_integer_when_supplied(self):
        source = self.source(kind='competitor', platform='other', url='https://example.com/competitor')
        for units in (0, -1, 1.5, True, '2', 10**9 + 1):
            with self.subTest(units=units), self.assertRaisesRegex(ValueError, 'evidence_invalid_price_units'):
                self.save({**source, 'metrics': {'price_units': units}})
        self.assertIsNone(self.save({**source, 'metrics': {'price_units': None}})['entry']['metrics']['price_units'])

    def test_competitor_readiness_counts_merchants_only_within_comparable_prices(self):
        self.archive_competitor(1, merchant='Ａ　商家', price_units=2)
        self.archive_competitor(2, merchant='a 商家', price_units=2)
        self.archive_competitor(3, currency='RUB', price_units=2)
        self.archive_competitor(4, price_units=1)
        self.archive_competitor(5, price=0, price_units=2)
        readiness=self.get()['readiness']
        self.assertEqual(readiness['competitor_merchant_count'], 1)
        self.assertIn('至少补齐两个独立商家的同币种、同装数竞品价格与原图',readiness['gaps'])

        self.archive_competitor(6, price_units=2)
        readiness=self.get()['readiness']
        self.assertEqual(readiness['competitor_merchant_count'], 2)
        self.assertNotIn('至少补齐两个独立商家的同币种、同装数竞品价格与原图',readiness['gaps'])
        self.assertEqual(readiness['competitor_price_groups'], [
            {'currency':'CNY','price_units':1,'merchant_count':1},
            {'currency':'CNY','price_units':2,'merchant_count':2},
            {'currency':'RUB','price_units':2,'merchant_count':1},
        ])

    def test_review_uses_a_pair_in_its_references_and_freezes_the_price_basis(self):
        quote, checks = self.prepare_trial()
        self.save_trial_cost_documents(quote['sha256'])
        same_refs = checks['competition']['evidence_refs']
        unlike = self.archive_competitor(31, currency='RUB', price_units=1)
        unlike_ref = f"source:{unlike['entry_id']}@{unlike['entry_revision']}"
        checks['competition']['evidence_refs'] = [same_refs[0], unlike_ref]

        def review(key, decision):
            return self.call('review_save', payload={'decision':decision,'reason':'合成价格核对','checks':checks},
                expected_dossier_sha256=self.get()['dossier_sha256'],idempotency_key=key,actor='合成验收')

        self.assertTrue(self.get()['readiness']['trial_prerequisites_met'])
        with self.assertRaisesRegex(ValueError, 'evidence_research_reference_required'):
            review('mixed-price-review', 'trial')
        checks['competition']['evidence_refs'] = same_refs
        saved=review('comparable-price-review','trial')['review']
        old=json.loads(self.call('decision_export',review_id=saved['id'])['content'])
        (basis,)=old['competition_basis']
        self.assertEqual((basis['currency'],basis['price_units'],basis['merchant_count']),('CNY',1,2))
        self.assertEqual(len(basis['evidence']),2)
        second=basis['evidence'][1]
        original=self.call('source_get',entry_id=second['id'],revision=second['revision'])['entry']
        self.assertEqual(second['sha256'],original['sha256'])
        self.assertEqual(second['price'],original['metrics']['price'])
        (image,) = second['original_images']
        self.assertEqual(image['id'], original['images'][0]['media_id'])
        archived = self.call('image', entry_id=second['id'], expected_entry_sha256=second['sha256'], index=0)
        self.assertEqual(image['sha256'], archived['sha256'])
        changed=self.source(**{key:original[key] for key in self.source()})
        changed['metrics']={**changed['metrics'],'price_units':2}
        self.save(changed,second['id'],second['revision'],'different-offer-size')
        back=json.loads(self.call('decision_export',review_id=saved['id'])['content'])
        self.assertFalse(back['review_current'])
        self.assertEqual(back['competition_basis'],old['competition_basis'])

    def test_private_ipv6_source_url_is_rejected(self):
        with self.assertRaises(ValueError):
            self.save(self.source(platform='other',url='https://[fe80::1]/product'))

    def prepare_trial(self, *, alternative=True, price_tiers=None):
        cost = self.fixture.prepare_cost()
        quote={'supplier':'合成正式供应商','currency':'CNY','purchase_cost':30,'lead_time_days':14,'moq':1,'source_ref':'synthetic:formal-quote','valid_until':stamp(7),'packaging':{'length_cm':10,'width_cm':8,'height_cm':5,'weight_kg':0.2,'units_per_pack':1}}
        w=self.app.product_workspace.get(self.cid)
        if price_tiers:
            quote['price_tiers'] = price_tiers
        q=self.app.product_workspace.supply.save(self.cid,'ready-quote',quote,0,w['source_sha256'],'ready-quote')
        workspace = self.app.product_workspace
        if price_tiers:
            comparison = workspace.supply.compare(self.cid, 10)
            workspace.supply.select(self.cid,'ready-quote',q['sha256'],comparison['source_sha256'],
                                    'select-ready',10,comparison['comparison_sha256'])
            bound_price = workspace.get(self.cid)['artifacts']['supply']['payload']['purchase_cost']
            self.app.organization.record(self.cid,'economics',dict(cost,purchase_cost=bound_price),'tier-cost')
        else:
            workspace.supply.select(self.cid,'ready-quote',q['sha256'],workspace.get(self.cid)['source_sha256'],'select-ready')
        if alternative:
            self.save_alternative_quote(q, supplier='合成备选供货商')
        supplier=self.save(self.source(quote_ids=['ready-quote'],review_state='checked',verification_note='合成样品核对'),key='supplier')['entry']
        competitors = [self.archive_competitor(n) for n in range(2)]
        p=self.proposal();p.update(currency='CNY',trial_quantity=10,trial_budget=2000,max_loss=200,min_contribution_rate=.1)
        self.call('proposal_save',payload=p,expected_revision=0,expected_dossier_sha256=self.get()['dossier_sha256'],idempotency_key='trial-plan',actor='合成操作者')
        d=self.get()
        ref='source:'+supplier['id']+'@1'
        checks={k:{'status':'pass','note':'合成环境本地核对','evidence_refs':[ref]}for k in d['criteria']}
        competition_refs = [f"source:{row['entry_id']}@{row['entry_revision']}" for row in competitors]
        checks['demand']['evidence_refs'] = competition_refs[:1]
        checks['competition']['evidence_refs'] = competition_refs
        return q, checks

    def save_alternative_quote(self, selected, *, revision=0, **changes):
        workspace = self.app.product_workspace
        fields = dict(selected['fields'], purchase_cost=35, source_ref='synthetic:alternative-quote', **changes)
        fields.pop('price_tiers', None)
        return workspace.supply.save(self.cid, 'alternative', fields, revision,
                                     workspace.get(self.cid)['source_sha256'], f'alternative-{revision}')

    def save_trial_cost_documents(self, quote_sha256, *, shipping=None, fees=None, measured=True):
        from trial_cost import TITLES

        common = dict(currency='CNY', quantity=10, scope=self.get()['trial_cost']['scope'],
                      quote_sha256=quote_sha256)
        documents = {}
        for topic, values in (
            ('shipping', {**(MEASURED_PACKAGING if measured else {}), **(shipping or {'direct':12, 'pack':1, 'other':0})}),
            ('fx', {'from_currency':'CNY', 'rate':1}),
            ('fees', fees or {'percent':20, 'fixed':1, 'min_price':1, 'max_price':250}),
            ('returns', {'percent':0, 'loss':0}),
        ):
            payload = self.source(kind='document', platform='other', label=TITLES[topic],
                url='https://example.com/'+topic, valid_until=stamp(7), review_state='checked',
                verification_note='合成费用凭据', cost_basis=dict(common, topic=topic, **values))
            documents[topic] = (self.save(payload, key='current-'+topic)['entry'], payload)
        return documents

    def test_ozon_trial_without_cost_documents_stays_on_hold(self):
        _, checks = self.prepare_trial()
        d = self.get()
        self.assertEqual(d['case']['scope']['platform'], 'ozon')
        self.assertEqual(d['economics']['status'], 'CALCULATED')
        self.assertEqual(d['trial_cost']['status'], 'HOLD')
        self.assertFalse(d['readiness']['trial_prerequisites_met'])
        with self.assertRaisesRegex(ValueError, 'evidence_trial_not_ready'):
            self.call('review_save', payload={'decision':'trial','reason':'合成缺少费用原件','checks':checks},
                      expected_dossier_sha256=d['dossier_sha256'], idempotency_key='no-cost-evidence', actor='合成评审')

    def test_ozon_trial_with_only_one_supplier_stays_on_hold(self):
        quote, checks = self.prepare_trial(alternative=False)
        self.save_trial_cost_documents(quote['sha256'])
        for supplier in (None, '  合成正式供应商  '):
            if supplier:
                self.save_alternative_quote(quote, supplier=supplier)
            d = self.get()
            self.assertEqual(d['trial_cost']['planned_price_check']['status'], 'within_basis')
            self.assertEqual(d['trial_quote_comparison']['supplier_count'], 1)
            self.assertFalse(d['readiness']['trial_prerequisites_met'])
            with self.assertRaisesRegex(ValueError, 'evidence_trial_not_ready'):
                self.call('review_save', payload={'decision':'trial','reason':'合成单一供应商','checks':checks},
                          expected_dossier_sha256=d['dossier_sha256'], idempotency_key='one-supplier', actor='合成评审')

    def test_complete_local_evidence_can_record_trial_without_granting_execution(self):
        quote, checks = self.prepare_trial()
        documents = self.save_trial_cost_documents(quote['sha256'])
        d=self.get();self.assertTrue(d['readiness']['trial_prerequisites_met'],d['readiness'])
        competition_refs = checks['competition']['evidence_refs']
        checks['demand']['evidence_refs'] = checks['supply']['evidence_refs']
        def save_review(key):
            return self.call('review_save', payload={
                'decision':'trial', 'reason':'合成本地评审', 'checks':checks,
            }, expected_dossier_sha256=d['dossier_sha256'], idempotency_key=key, actor='合成评审')

        with self.assertRaisesRegex(ValueError, 'evidence_research_reference_required'):
            save_review('trial-wrong-demand')
        checks['demand']['evidence_refs'] = competition_refs[:1]
        checks['competition']['evidence_refs'] = competition_refs[:1]
        with self.assertRaisesRegex(ValueError, 'evidence_research_reference_required'):
            save_review('trial-one-merchant')
        checks['competition']['evidence_refs'] = competition_refs
        r=save_review('trial-review')
        self.assertEqual(r['review']['decision'],'trial')
        self.assertFalse(r['review']['external_execution_allowed'])
        self.assertTrue(self.get()['reviews'][0]['current'])
        sheet = json.loads(self.call('decision_export', review_id=r['review']['id'])['content'])
        self.assertEqual(sheet['trial_cost']['basis_references'], [
            dict(topic=topic, id=entry['id'], revision=entry['revision'], sha256=entry['sha256'])
            for topic, (entry, _) in documents.items()
        ])
        official = self.app.invoke('commerce_workspace_quote_compare', {'case_id':self.cid, 'quantity':10}, 'test')
        self.assertEqual(sheet['quote_comparison']['comparison_sha256'], official['comparison_sha256'])
        self.assertEqual(sheet['quote_comparison']['supplier_count'], 2)
        self.assertEqual({row['quote_id']:row['goods_subtotal'] for row in sheet['quote_comparison']['quotes']},
                         {'ready-quote':'300.00', 'alternative':'350.00'})

    def test_supplier_packaging_alone_cannot_authorize_an_ozon_trial(self):
        quote, checks = self.prepare_trial()
        self.save_trial_cost_documents(quote['sha256'], measured=False)
        d = self.get()
        self.assertIsNotNone(d['trial_cost']['minimum_price'])
        self.assertEqual(d['trial_cost']['shipping_sample']['status'], 'missing_measurement')
        with self.assertRaisesRegex(ValueError, 'evidence_trial_not_ready'):
            self.call('review_save',payload={'decision':'trial','reason':'合成缺少包装实测','checks':checks},
                      expected_dossier_sha256=d['dossier_sha256'],idempotency_key='unmeasured-box',actor='合成评审')

    def test_trial_freezes_the_measured_package_and_rejects_a_mismatching_pack_count(self):
        quote, checks = self.prepare_trial()
        entry, payload = self.save_trial_cost_documents(quote['sha256'], shipping={'units_per_pack': 2, 'direct': 12, 'pack': 1, 'other': 0})['shipping']
        d = self.get()
        self.assertEqual(d['trial_cost']['shipping_sample']['status'], 'pack_count_mismatch')
        self.assertFalse(d['readiness']['trial_prerequisites_met'])

        valid = {**payload, 'cost_basis': {**payload['cost_basis'], 'units_per_pack': 1}}
        corrected = self.save(valid, entry['id'], 1, 'corrected-package')['entry']
        d = self.get()
        self.assertTrue(d['readiness']['trial_prerequisites_met'], d['readiness'])
        saved = self.call('review_save', payload={'decision': 'trial', 'reason': '合成包装已复核', 'checks': checks},
                          expected_dossier_sha256=d['dossier_sha256'],idempotency_key='measured-box',actor='合成评审')['review']

        workspace = self.app.product_workspace
        new_quote = workspace.supply.save(self.cid, quote['quote_id'], {**quote['fields'], 'purchase_cost': 31},
                                          quote['revision'], workspace.get(self.cid)['source_sha256'], 'updated-formal-price')
        workspace.supply.select(self.cid, new_quote['quote_id'], new_quote['sha256'],
                                 workspace.get(self.cid)['source_sha256'], 'select-new-formal-price')
        latest = self.get()
        self.assertEqual(latest['trial_cost']['shipping_sample']['status'], 'shipping_evidence_pending')
        self.assertFalse(latest['readiness']['trial_prerequisites_met'])
        old = json.loads(self.call('decision_export', review_id=saved['id'])['content'])
        sample = old['trial_cost']['shipping_sample']
        self.assertFalse(old['review_current'])
        self.assertEqual(sample['quote_sha256'], quote['sha256'])
        self.assertEqual(sample['source']['sha256'], corrected['sha256'])
        self.assertEqual(sample['measured'], MEASURED_PACKAGING)
        self.assertEqual(sample['quoted'], quote['fields']['packaging'])

    def test_expired_alternative_reopens_comparison_without_rewriting_old_decision(self):
        quote, checks = self.prepare_trial()
        self.save_trial_cost_documents(quote['sha256'])
        d = self.get()
        saved = self.call('review_save', payload={'decision':'trial','reason':'合成报价已比较','checks':checks},
                          expected_dossier_sha256=d['dossier_sha256'], idempotency_key='compared-quote', actor='合成评审')
        review_id = saved['review']['id']
        old = json.loads(self.call('decision_export', review_id=review_id)['content'])
        self.save_alternative_quote(quote, supplier='合成备选供货商', revision=1, valid_until=stamp(-1))
        current = self.get()
        self.assertFalse(current['readiness']['trial_prerequisites_met'])
        self.assertEqual(current['trial_quote_comparison']['supplier_count'], 1)
        self.assertEqual(current['economics']['status'], 'CALCULATED')
        history = json.loads(self.call('decision_export', review_id=review_id)['content'])
        self.assertFalse(history['review_current'])
        self.assertEqual(history['quote_comparison'], old['quote_comparison'])

    def test_trial_quantity_change_reopens_tiered_supply_and_preserves_old_price(self):
        quote, checks = self.prepare_trial(price_tiers=[{'min_units':10, 'purchase_cost':28},
                                                       {'min_units':20, 'purchase_cost':25}])
        self.save_trial_cost_documents(quote['sha256'])
        d = self.get()
        self.assertTrue(d['readiness']['trial_prerequisites_met'], d['readiness'])
        saved = self.call('review_save', payload={'decision':'trial','reason':'合成阶梯价已核对','checks':checks},
                          expected_dossier_sha256=d['dossier_sha256'], idempotency_key='tier-priced-trial', actor='合成评审')
        review_id = saved['review']['id']
        old = json.loads(self.call('decision_export', review_id=review_id)['content'])
        self.assertEqual(old['selected_quote']['purchase_cost'], 28)
        self.assertEqual(old['trial_cost']['price_tier_min_units'], 10)
        self.assertEqual(old['trial_cost']['goods_subtotal'], '280')
        proposal = {key: d['proposal'][key] for key in self.proposal()}
        proposal['trial_quantity'] = 20
        self.call('proposal_save',payload=proposal,expected_revision=d['proposal']['revision'],
                  expected_dossier_sha256=d['dossier_sha256'],idempotency_key='tier-quantity-change',actor='合成评审')
        current = self.get()
        self.assertFalse(current['readiness']['trial_prerequisites_met'])
        self.assertIn('阶梯报价需按当前数量重选',current['readiness']['gaps'])
        self.assertEqual(current['trial_cost']['purchase_unit_price'], '25')
        history = json.loads(self.call('decision_export', review_id=review_id)['content'])
        self.assertFalse(history['review_current'])
        self.assertEqual(history['selected_quote'], old['selected_quote'])
        self.assertEqual(history['trial_cost'], old['trial_cost'])

    def test_foreign_quote_uses_only_the_current_reviewed_fx_for_the_exact_batch(self):
        self.fixture.prepare_research()
        self.app.organization.set_currency(self.cid, 'RUB')
        workspace = self.app.product_workspace
        fields = {'supplier':'合成供货商','currency':'CNY','purchase_cost':30,'lead_time_days':5,
                  'moq':5,'source_ref':'synthetic:quoted-goods','valid_until':stamp(7),
                  'packaging':{'length_cm':10,'width_cm':8,'height_cm':5,'weight_kg':.2,'units_per_pack':5}}
        quote = workspace.supply.save(self.cid, 'foreign', fields, 0,
                                      workspace.get(self.cid)['source_sha256'], 'formal-cny')
        workspace.supply.save(self.cid, 'local', dict(fields, supplier='合成备选供货商', currency='RUB', purchase_cost=390),
                              0, workspace.get(self.cid)['source_sha256'], 'formal-rub')
        self.assertIsNone(workspace.supply.compare(self.cid, 10)['items'][0]['goods_subtotal'])
        source = self.source(kind='document', platform='other', label='试销汇率依据',
                             url='https://example.com/fx-receipt', valid_until=stamp(1),
                             review_state='checked', verification_note='合成汇率凭据',
                             cost_basis={'topic':'fx','scope':self.get()['trial_cost']['scope'],
                                         'quote_sha256':quote['sha256'],'quantity':10,'currency':'RUB',
                                         'from_currency':'CNY','rate':12.5})
        fx = self.save(source, key='reviewed-fx')['entry']
        comparison = workspace.supply.compare(self.cid, 10)
        row = comparison['items'][0]
        self.assertEqual((row['source_currency'],row['source_goods_subtotal']), ('CNY','300.00'))
        self.assertEqual((row['currency'],row['unit_price'],row['goods_subtotal']), ('RUB','375.00','3750.00'))
        self.assertEqual(row['fx_reference']['sha256'], fx['sha256'])
        self.assertIsNone(workspace.supply.compare(self.cid, 11)['items'][0]['goods_subtotal'])
        conflict = dict(source, cost_basis=dict(source['cost_basis'], rate=10))
        duplicate = self.save(conflict, key='conflicting-fx')['entry']
        self.assertIsNone(workspace.supply.compare(self.cid, 10)['items'][0]['goods_subtotal'])
        self.save(dict(conflict, archived=True), duplicate['id'], 1, 'archive-conflicting-fx')
        self.assertEqual(workspace.supply.compare(self.cid, 10)['comparison_sha256'], comparison['comparison_sha256'])
        workspace.supply.select(self.cid, 'foreign', quote['sha256'], comparison['source_sha256'],
                                'choose-converted', 10, comparison['comparison_sha256'])
        chosen = workspace.get(self.cid)
        self.assertEqual(chosen['artifacts']['supply']['payload']['purchase_cost'], 375)
        self.assertFalse(chosen['calculation']['stale'])
        inputs = {'currency':'RUB','price':900,'purchase_cost':375,'domestic_shipping':10,'packaging':5,
                  'fulfillment_cost':50,'electronic_fee':0,'commission_rate':.1,'payment_rate':.01,
                  'return_rate':.02,'ad_rate':.05}
        saved = workspace.save(self.cid,'cost',{'input': inputs},chosen['forms']['cost']['revision'],chosen['source_sha256'])
        workspace.calculate(self.cid, saved['revision'], chosen['source_sha256'])
        proposal = dict(self.proposal(), currency='RUB', trial_quantity=10, trial_budget=20000,
                        max_loss=200,min_contribution_rate=.1)
        self.call('proposal_save',payload=proposal,expected_revision=0,expected_dossier_sha256=self.get()['dossier_sha256'],
                  idempotency_key='converted-trial-plan',actor='合成评审')
        from trial_cost import TITLES
        common = {key:source['cost_basis'][key] for key in ('scope','quote_sha256','quantity','currency')}
        for topic, values in (
            ('shipping', {**MEASURED_PACKAGING, 'units_per_pack':5, 'direct':60,'pack':5,'other':0}),
            ('fees', {'percent':18,'fixed':0,'min_price':400,'max_price':1000}),
            ('returns', {'percent':2,'loss':50}),
        ):
            self.save(self.source(kind='document',platform='other',label=TITLES[topic],url='https://example.com/'+topic,
                                  valid_until=stamp(2),review_state='checked',verification_note='合成费用凭据',
                                  cost_basis={**common, 'topic':topic, **values}), key='converted-'+topic)
        competitors = [self.archive_competitor(n) for n in range(2)]
        refs = [f"source:{c['entry_id']}@{c['entry_revision']}" for c in competitors]
        d = self.get()
        self.assertEqual(d['trial_cost']['purchase_unit_price'], '375.00')
        self.assertEqual(d['trial_quote_comparison']['supplier_count'], 2)
        self.assertTrue(d['readiness']['trial_prerequisites_met'], d['readiness'])
        checks = {key:{'status':'pass','note':'合成核对','evidence_refs':refs} for key in d['criteria']}
        review = self.call('review_save',payload={'decision':'trial','reason':'合成报价与折算已核对','checks':checks},
                           expected_dossier_sha256=d['dossier_sha256'],idempotency_key='converted-review',actor='合成评审')
        self.save(dict(source, valid_until=stamp(-1)), fx['id'], 1, 'expired-fx')
        stale = workspace.get(self.cid)
        self.assertTrue(stale['calculation']['stale'])
        self.assertNotEqual(stale['source_sha256'], chosen['source_sha256'])
        self.assertIsNone(workspace.supply.compare(self.cid, 10)['items'][0]['goods_subtotal'])
        self.assertEqual(stale['supply_decision']['fx_reference']['sha256'], fx['sha256'])
        history = json.loads(self.call('decision_export', review_id=review['review']['id'])['content'])
        self.assertFalse(history['review_current'])
        self.assertEqual(history['selected_quote']['currency'], 'CNY')
        self.assertEqual(history['selected_quote']['settled_currency'], 'RUB')
        self.assertEqual(history['selected_quote']['settled_purchase_cost'], 375)
        self.assertEqual(history['trial_cost']['fx_reference']['sha256'], fx['sha256'])

    def test_archived_cost_document_invalidates_trial_and_preserves_basis(self):
        quote, checks = self.prepare_trial()
        documents = self.save_trial_cost_documents(quote['sha256'])
        d = self.get()
        r = self.call('review_save', payload={'decision':'trial','reason':'合成试销依据','checks':checks},
                      expected_dossier_sha256=d['dossier_sha256'], idempotency_key='documented-trial', actor='合成评审')
        shipping, payload = documents['shipping']
        self.save(dict(payload, archived=True), shipping['id'], 1, 'archive-shipping')
        sheet = json.loads(self.call('decision_export', review_id=r['review']['id'])['content'])
        self.assertFalse(sheet['review_current'])
        self.assertFalse(self.get()['readiness']['trial_prerequisites_met'])
        archived = next(row for row in sheet['trial_cost']['basis_references'] if row['topic'] == 'shipping')
        original = self.call('source_get', entry_id=archived['id'], revision=archived['revision'])
        self.assertFalse(original['is_current'])
        self.assertEqual(original['entry']['sha256'], archived['sha256'])
        self.assertEqual(original['entry']['cost_basis']['direct'], 12)

    def test_previous_trial_with_unrelated_research_refs_is_history(self):
        from research import canonical, digest

        self.test_complete_local_evidence_can_record_trial_without_granting_execution()
        review = self.get()['reviews'][0]
        old = {key: value for key, value in copy.deepcopy(review).items()
               if key not in ('sha256', 'current', 'decision_basis')}
        old['checks']['demand']['evidence_refs'] = old['checks']['supply']['evidence_refs']
        old['sha256'] = digest(canonical(old))
        with self.app.core.db() as db:
            db.execute('UPDATE product_evidence_reviews SET document=? WHERE case_id=? AND id=?',
                       (canonical(old), self.cid, old['id']))

        readback = self.get()['reviews'][0]
        self.assertEqual(readback['id'], old['id'])
        self.assertFalse(readback['current'])
        report = json.loads(self.call('decision_export', review_id=old['id'])['content'])
        self.assertEqual(report['review']['decision'], 'trial')
        self.assertFalse(report['review_current'])
        self.assertEqual(report['basis_status'], 'matched_legacy')
    def test_trial_cost_requires_current_quote_and_complete_settlement_evidence(self):
        from trial_cost import TITLES
        self.app.organization.set_currency(self.cid,'CNY')
        workspace=self.app.product_workspace
        fields={'supplier':'合成供应商','currency':'CNY','purchase_cost':2,'lead_time_days':2,'moq':7,'source_ref':'synthetic:quote','valid_until':stamp(7),'packaging':{'length_cm':10,'width_cm':8,'height_cm':5,'weight_kg':0.2,'units_per_pack':5}}
        q=workspace.supply.save(self.cid,'basis',fields,0,workspace.get(self.cid)['source_sha256'],'cost-quote')
        workspace.supply.select(self.cid,'basis',q['sha256'],workspace.get(self.cid)['source_sha256'],'select')
        plan=dict(self.proposal(),trial_quantity=10,trial_budget=1000,max_loss=50,min_contribution_rate=.10)
        def save_plan(key):
            d=self.get()
            self.call('proposal_save',payload=plan,expected_revision=d['proposal']['revision'],expected_dossier_sha256=d['dossier_sha256'],idempotency_key=key,actor='合成测试')
        save_plan('initial')
        common={'currency':'RUB','quantity':10,'scope':self.get()['trial_cost']['scope'],'quote_sha256':q['sha256']}
        documents={}
        for topic,values in [('fx',{'from_currency':'CNY','rate':10}),('fees',{'percent':10,'fixed':1,'min_price':1,'max_price':100}),('returns',{'percent':5,'loss':4}),('shipping',{'direct':7,'pack':1,'other':0})]:
            self.assertIsNone(self.get()['trial_cost']['minimum_price'])
            payload=self.source(kind='document',platform='other',label=TITLES[topic],url='https://example.com/'+topic,valid_until=stamp(7),review_state='checked',verification_note='合成单据',cost_basis=dict(common,topic=topic,**values))
            documents[topic]=(self.save(payload,key=topic)['entry'],payload)
        d=self.get()
        self.assertEqual((d['trial_cost']['minimum_price'],d['trial_cost']['minimum_order']),('38.94',10))
        self.assertFalse(d['readiness']['trial_prerequisites_met'])
        plan['trial_budget']=100
        save_plan('over-budget')
        result=self.get()['trial_cost']
        self.assertIsNone(result['minimum_price'])
        self.assertEqual(result['goods_budget_status'],'over_budget')
        plan['trial_budget']=1000
        save_plan('reset')
        entry,payload=documents['shipping']
        duplicate=self.save(payload,key='duplicate')['entry']
        self.assertTrue(self.get()['trial_cost']['rows'][1]['conflict'])
        self.save(dict(payload,archived=True),duplicate['id'],1,'archive-duplicate')
        self.assertIsNotNone(self.get()['trial_cost']['minimum_price'])
        self.save(dict(payload,valid_until=stamp(-1)),entry['id'],1,'expired')
        self.assertIsNone(self.get()['trial_cost']['minimum_price'])
        self.save(payload,entry['id'],2,'restore')
        workspace.supply.save(self.cid,'basis',dict(fields,purchase_cost=3),1,workspace.get(self.cid)['source_sha256'],'revised-quote')
        self.assertIsNone(self.get()['trial_cost']['minimum_price'])

    def test_trial_rejects_cost_that_disagrees_with_selected_quote(self):
        self.test_complete_local_evidence_can_record_trial_without_granting_execution()
        data=copy.deepcopy(self.app.organization.artifact(self.cid,'economics')['payload']);data['purchase_cost']=1
        self.app.organization.record(self.cid,'economics',data,'mismatched-after-review')
        self.assertFalse(self.get()['readiness']['trial_prerequisites_met'])

    def test_trial_checks_planned_price_and_budget_against_documented_costs(self):
        from research import canonical, digest

        quote, checks = self.prepare_trial()
        self.save_trial_cost_documents(quote['sha256'], shipping={'direct':40, 'pack':15, 'other':0},
                                       fees={'percent':20, 'fixed':5, 'min_price':100, 'max_price':250})

        def price(value):
            artifact = self.app.organization.artifact(self.cid,'economics')
            self.app.organization.record(self.cid,'economics',dict(artifact['payload'],price=value),
                                         f'current-price-{value}')
            return self.get()

        below = self.get()
        self.assertEqual((below['economics']['price'], below['trial_cost']['minimum_price']), (100, '128.58'))
        self.assertFalse(below['readiness']['trial_prerequisites_met'])
        self.assertEqual(below['trial_cost']['planned_price_check']['status'], 'below_floor')
        with self.assertRaisesRegex(ValueError, 'evidence_trial_not_ready'):
            self.call('review_save', payload={
                'decision':'trial', 'reason':'报价齐备但售价不符', 'checks':checks,
            }, expected_dossier_sha256=below['dossier_sha256'], idempotency_key='below-floor', actor='合成评审')
        saved_hold = self.call('review_save', payload={
            'decision':'hold', 'reason':'合成售价尚低', 'checks':checks,
        }, expected_dossier_sha256=below['dossier_sha256'], idempotency_key='below-floor-history', actor='合成评审')
        legacy = {key: value for key, value in saved_hold['review'].items()
                  if key not in ('sha256', 'current', 'decision_basis')}
        legacy['decision'] = 'trial'
        legacy['readiness'] = dict(legacy['readiness'], trial_prerequisites_met=True, gaps=[])
        legacy['sha256'] = digest(canonical(legacy))
        with self.app.core.db() as db:
            db.execute('UPDATE product_evidence_reviews SET document=? WHERE case_id=? AND id=?',
                       (canonical(legacy), self.cid, legacy['id']))
        self.assertEqual(self.get()['reviews'][0]['id'], legacy['id'])
        self.assertFalse(self.get()['reviews'][0]['current'])

        above = price(251)
        self.assertFalse(above['readiness']['trial_prerequisites_met'])
        self.assertEqual(above['trial_cost']['planned_price_check']['status'], 'outside_fee_band')
        good = price(150)
        self.assertTrue(good['readiness']['trial_prerequisites_met'], good['readiness'])
        self.assertEqual(good['trial_cost']['planned_price_check']['status'], 'within_basis')
        self.assertEqual(good['trial_cost']['planned_price_check']['batch_cost'], '1200.00')
        reviewed = self.call('review_save', payload={
            'decision':'trial', 'reason':'同批量按有依据的售价确认', 'checks':checks,
        }, expected_dossier_sha256=good['dossier_sha256'], idempotency_key='priced-trial', actor='合成评审')

        proposal = {key: good['proposal'][key] for key in self.proposal()}
        proposal['trial_budget'] = 1250
        self.call('proposal_save',payload=proposal,expected_revision=good['proposal']['revision'],
                  expected_dossier_sha256=good['dossier_sha256'],idempotency_key='current-budget',actor='合成评审')
        expensive = price(200)
        self.assertFalse(expensive['readiness']['trial_prerequisites_met'])
        self.assertEqual(expensive['trial_cost']['planned_price_check']['status'], 'over_budget')
        self.assertEqual(expensive['trial_cost']['planned_price_check']['batch_cost'], '1300.00')
        old_sheet = json.loads(self.call('decision_export', review_id=reviewed['review']['id'])['content'])
        self.assertFalse(old_sheet['review_current'])
        self.assertEqual(old_sheet['trial_cost']['planned_price_check']['batch_cost'], '1200.00')

    def test_trial_rejects_damaged_original_supply_artifact(self):
        self.test_complete_local_evidence_can_record_trial_without_granting_execution()
        artifact=self.app.organization.artifact(self.cid,'supply')
        with self.app.core.db()as db:db.execute("UPDATE org_artifacts SET sha='changed' WHERE id=?",(artifact['id'],))
        self.assertFalse(self.get()['readiness']['trial_prerequisites_met'])

    def test_trial_uses_an_explicitly_handed_off_cost_instead_of_a_saved_draft(self):
        self.test_complete_local_evidence_can_record_trial_without_granting_execution()
        prior = self.get()['reviews'][0]
        workspace = self.app.product_workspace
        w = workspace.get(self.cid)
        inputs = dict(w['artifacts']['economics']['payload'], commission_rate=0.2)
        saved = workspace.save(
            self.cid, 'cost', {'input': inputs}, w['forms']['cost']['revision'], w['source_sha256'],
        )
        draft = self.get()
        self.assertEqual(draft['economics']['status'], 'CALCULATED')
        self.assertFalse(draft['readiness']['trial_prerequisites_met'])
        with self.assertRaisesRegex(ValueError, 'evidence_trial_not_ready'):
            self.call('review_save', payload={
                'decision': 'trial', 'reason': '合成草稿尚未交接', 'checks': prior['checks'],
            }, expected_dossier_sha256=draft['dossier_sha256'],
                idempotency_key='unhanded-cost', actor='合成评审')

        workspace.calculate(self.cid, saved['revision'], w['source_sha256'])
        ready = self.get()
        self.assertTrue(ready['readiness']['trial_prerequisites_met'], ready['readiness'])
        result = self.call('review_save', payload={
            'decision': 'trial', 'reason': '同价的正式测算已交接', 'checks': prior['checks'],
        }, expected_dossier_sha256=ready['dossier_sha256'],
            idempotency_key='handed-cost', actor='合成评审')
        self.assertTrue(result['review']['current'])

    def test_connection_switch_rejects_prior_product(self):
        self.app.live.configure({'ozon_client_id':'654321'})
        with self.assertRaisesRegex(ValueError,'case_not_found'):self.get()

    def test_trial_budget_must_cover_full_planned_cost_not_only_goods(self):
        self.test_complete_local_evidence_can_record_trial_without_granting_execution()
        d=self.get();p={k:d['proposal'][k]for k in self.proposal()};p['trial_budget']=500
        self.call('proposal_save',payload=p,expected_revision=d['proposal']['revision'],expected_dossier_sha256=d['dossier_sha256'],idempotency_key='low-full-budget',actor='合成评审')
        self.assertFalse(self.get()['readiness']['trial_prerequisites_met'])

class ProductEvidenceMediaTests(ProductEvidenceTests):
    def test_archived_demand_document_can_supply_the_missing_source(self):
        from unittest.mock import patch

        draft = self.source(kind='market', platform='other', url='',
                            review_state='checked', verification_note='合成截图核对',
                            metrics={'searches': 25, 'window_days': 14})
        self.save(draft, key='offline-demand')
        gap = '缺少已核对、注明时间窗的真实需求数据'
        for role in ('generated', 'document'):
            entry = self.get()['sources'][0]
            raw = b'RIFF'+(100).to_bytes(4,'little')+b'WEBP'+b'VP8 '+role.encode()
            begin = self.call('upload_begin', entry_id=entry['id'], expected_entry_sha256=entry['sha256'],
                              filename=role+'.webp', size=len(raw), sha256=hashlib.sha256(raw).hexdigest(),
                              source_url='', role=role, actor='合成测试')
            self.call('upload_chunk', upload_id=begin['upload_id'], index=0,
                      content_base64=base64.b64encode(raw).decode())
            with patch.object(self.app.creative, 'probe', return_value={'width':100,'height':100,'duration_seconds':0}):
                self.call('upload_finish', upload_id=begin['upload_id'])
            self.assertEqual(gap in self.get()['readiness']['gaps'], role == 'generated')

    def test_original_image_upload_keeps_bytes_and_is_idempotent(self):
        from unittest.mock import patch
        raw=b'RIFF'+(100).to_bytes(4,'little')+b'WEBP'+b'VP8 '+b'synthetic-image-bytes'
        source=self.save()['entry'];sha=hashlib.sha256(raw).hexdigest()
        begin=self.call('upload_begin',entry_id=source['id'],expected_entry_sha256=source['sha256'],filename='original.webp',size=len(raw),sha256=sha,source_url='https://example.com/original.webp',role='original',actor='合成上传')
        self.call('upload_chunk',upload_id=begin['upload_id'],index=0,content_base64=base64.b64encode(raw).decode())
        with patch.object(self.app.creative,'probe',return_value={'width':100,'height':100,'duration_seconds':0,'has_audio':False}):
            result=self.call('upload_finish',upload_id=begin['upload_id'])
            again=self.call('upload_finish',upload_id=begin['upload_id'])
        self.assertEqual(result['media_id'],again['media_id'])
        source=next(s for s in self.get()['sources']if s['id']==source['id'])
        self.assertEqual(source['revision'],2)
        read=self.call('image',entry_id=source['id'],expected_entry_sha256=source['sha256'],index=0)
        self.assertEqual(base64.b64decode(read['content_base64']),raw)
        self.assertEqual(read['mime'],'image/webp')
        self.assertEqual(read['role'],'original')
        self.assertFalse(read['independently_verified'])
    def test_uploaded_generated_image_cannot_be_relabelled_original(self):
        from unittest.mock import patch
        raw=b'RIFF'+(100).to_bytes(4,'little')+b'WEBP'+b'VP8 '+b'synthetic-image-bytes'
        source=self.save()['entry']
        begin=self.call('upload_begin',entry_id=source['id'],expected_entry_sha256=source['sha256'],filename='ai.webp',size=len(raw),sha256=hashlib.sha256(raw).hexdigest(),source_url='',role='generated',actor='合成上传')
        self.call('upload_chunk',upload_id=begin['upload_id'],index=0,content_base64=base64.b64encode(raw).decode())
        with patch.object(self.app.creative,'probe',return_value={'width':100,'height':100,'duration_seconds':0,'has_audio':False}):self.call('upload_finish',upload_id=begin['upload_id'])
        row=self.get()['sources'][0]
        payload=self.source(images=copy.deepcopy(row['images']));payload['images'][0]['role']='original'
        with self.assertRaisesRegex(ValueError,'image_role'):
            self.save(payload,row['id'],row['revision'],'rename-generated')
    def test_upload_is_rejected_for_unknown_source(self):
        with self.assertRaisesRegex(ValueError,'not_found'):
            self.call('upload_begin',entry_id='ev_'+'a'*32,expected_entry_sha256='a'*64,filename='x.png',size=10,sha256='a'*64,source_url='',role='original',actor='操作者')
    def test_image_from_other_source_cannot_be_attached(self):
        first=self.save(key='a')['entry'];second=self.save(self.source(label='other'),key='b')['entry']
        data=self.source(images=[{'url':'','media_id':'peimg_'+'f'*32,'label':'x','role':'original'}])
        with self.assertRaisesRegex(ValueError,'image'):
            self.save(data,second['id'],1,'attach-foreign')

if __name__=='__main__':unittest.main()
