"""Offline category evidence for the single-item publication contract."""
import uuid
from datetime import datetime,timedelta,timezone
from research import canonical,digest
from ozon_listing_schema import project
from test_listing_schema import TREE,ATTR,VALUES

SYNTH_COMPLIANCE_SHA = 'a' * 64


def seed_compliance(app, sku, *, market_id='ozon_ru', expires_days=180, idempotency_prefix='synthetic-compliance'):
    today = datetime.now(timezone.utc).date()
    issued_at = (today - timedelta(days=10)).isoformat()
    expires_at = (today + timedelta(days=expires_days)).isoformat()
    existing = {
        row['cert_type']: row['record_sha256']
        for row in app.compliance_vault.list_certs(sku=sku, market_id=market_id, include_revoked=True)['items']
    }
    seeded = {}
    for cert_type, ref in (('HS_CODE', '85044095'), ('RU_LABELING', 'RU-LBL-SYN-001')):
        kwargs = {
            'sku': sku,
            'market_id': market_id,
            'cert_type': cert_type,
            'certificate_ref': ref,
            'evidence_sha256': SYNTH_COMPLIANCE_SHA,
            'issuer': 'Synthetic Compliance Authority',
            'issued_at': issued_at,
            'expires_at': expires_at,
            'confirmed': True,
            'idempotency_key': f'{idempotency_prefix}:{sku}:{market_id}:{cert_type}:{expires_days}',
            'actor': 'Synthetic Fixture',
        }
        if cert_type in existing:
            kwargs['expected_record_sha256'] = existing[cert_type]
        seeded[cert_type] = app.compliance_vault.upsert(**kwargs)['item']
    return seeded

def metadata(app):
 c=app.listing_schema.connection(app.live.config());base={};attr_parent={}
 entries=[('tree',TREE,0),('attributes',{'result':ATTR['result']+[
  dict(id=8229,name='Synthetic type',type='String',is_required=True,is_collection=False,dictionary_id=20,max_value_count=1,attribute_complex_id=0),
  dict(id=4191,name='Synthetic description',type='String',is_required=False,is_collection=False,dictionary_id=0,max_value_count=1,attribute_complex_id=0)]},0),('values',VALUES,101),('values',{'result':[dict(id=20,value='Synthetic type')],'has_next':False},8229)]
 with app.core.atomic()as db:
  for resource,raw,attribute in entries:
   parents={}if resource=='tree'else base.copy()if resource=='attributes'else attr_parent.copy()
   data=project(resource,raw);data.update(response_sha256='a'*64,parent_references=parents);kind=app.listing_schema.kind(resource,10,20,attribute,0);sha=digest(canonical(data));ident=uuid.uuid4().hex
   db.execute('INSERT INTO live_snapshots VALUES(?,?,?,?,?,?)',(ident,c,kind,canonical(data),sha,datetime.now(timezone.utc).isoformat()));db.execute('INSERT OR REPLACE INTO live_latest VALUES(?,?,?)',(c,kind,ident))
   if resource=='tree':base[kind]=sha
   if resource=='attributes':attr_parent={**base,kind:sha}

def new_trial_case(app):
    from organization_candidates import save_research_candidate
    from test_organization import OrganizationTests
    from test_product_evidence import ProductEvidenceTests, stamp

    with app.core.atomic():
        case=save_research_candidate(app.core,task_id='synthetic-first-trial',
            product={'url':'https://example.com/synthetic-first-trial','title':'合成首次上架候选'})
    evidence=ProductEvidenceTests()
    evidence.app=app
    evidence.cid=case['id']
    evidence.observed=stamp()
    evidence.fixture=OrganizationTests()
    evidence.fixture.app=app
    evidence.fixture.org=app.organization
    evidence.fixture.case=case
    evidence.fixture.cid=case['id']
    quote,checks=evidence.prepare_trial()
    evidence.save_trial_cost_documents(quote['sha256'])
    return case['id'],quote,checks


def install(app, *, first_trial=False):
    import copy,hashlib,os,ozon_reader
    from fixture_owner_review import install as owner_install,CASE,PNG
    from listing_release import ListingReleases
    from listing_review_media import descriptor
    from listing_release_reads import PRODUCT_PATH,IMPORT_PATH
    from listing_submission_protocol import ATTR_PATH
    from listing_action_protocol import READ_PATH
    if first_trial:
        case_id,quote,trial_checks=new_trial_case(app)
        owner_install(app,case_id=case_id,offer_id='SYN-FIRST-TRIAL-OFFER')
    else:
        case_id=CASE
        try:app.organization.case(case_id)
        except ValueError:owner_install(app)
    metadata(app)
    catalog=app.catalog.get(case_id);cache=app.state/'catalog-images';cache.mkdir(mode=0o700,exist_ok=True)
    for image in catalog['images']:
        if image.get('origin')=='product_evidence'or image.get('asset_id')or not image.get('url'):continue
        key=hashlib.sha256((catalog['source_sha256']+image['url']).encode()).hexdigest();path=cache/(key+'.image')
        path.write_bytes(PNG);path.chmod(0o600)
    target=dict(case_id=case_id,platform='ozon',store_ref='ozon-live',market='RU');v=app.listings.get(**target);p=copy.deepcopy(v['payload'])
    p.update(language='ru',fulfillment='Synthetic OGL',rules_ref='synthetic:platform-rules')
    p['ozon']['attributes']+=[dict(id=8229,values=[dict(dictionary_value_id=20,value='Synthetic type')],source_ref='synthetic:type'),dict(id=4191,values=[dict(dictionary_value_id=0,value=p['fields']['description'])],source_ref='synthetic:description')]
    p['ozon']['publication']=dict(depth=100,width=80,height=50,dimension_unit='mm',weight=200,weight_unit='g',vat='0.22',source_ref='synthetic:package',vat_source_ref='synthetic:tax',description_attribute_id=4191)
    app.listings.save(**target,payload=p,expected_revision=v['revision'],expected_source_sha256=v['source_sha256'])
    owner=app.owner_reviews.get(**target)
    app.owner_reviews.record(**target,expected_binding_sha256=owner['binding_sha256'],expected_review_sha256=owner['review_sha256'],checks={k:dict(status='confirmed',source_ref='synthetic:'+k,note='Synthetic explicit responsible owner')for k in owner['requirements']},decision='owner_confirmed',reviewer='Synthetic owner',confirmed=True,idempotency_key='synthetic-publish-owner')
    seed_compliance(app, p['fields']['sku'])
    v=app.listings.get(**target);assert not v['missing'],v['checks']
    trial_data={}
    if first_trial:
        dossier=app.product_evidence.get(case_id)
        review=app.product_evidence.review_save(case_id,{'decision':'trial','reason':'合成候选首次试销','checks':trial_checks},
            dossier['dossier_sha256'],'synthetic-first-trial-review','合成选品负责人')['review']
        handoff=app.listing_releases.get(**target)['trial_handoff']
        assert handoff and not handoff['issues'],handoff
        trial_data=dict(review_id=review['id'],quote_sha256=quote['sha256'],offer_id=p['fields']['sku'])
    request=app.listing_releases.create(**target,expected_preview_sha256=v['preview_sha256'],note='Synthetic exact publication request',confirmed=True,idempotency_key='synthetic-publish-request',
                                        expected_trial_handoff_sha256=handoff['sha256'] if first_trial else None)
    app.listing_releases.review(request['id'],'','acknowledged','Synthetic application read',True,'synthetic-publish-ack')
    original_reader=app.listing_releases.reader;original_credentials=app.listing_releases.credentials
    def credentials(r):return ListingReleases.credentials(app.listing_releases,r)if r['data']['target']['case_id']==case_id else original_credentials(r)
    app.listing_releases.credentials=credentials
    remote=dict(id=30,offer_id=p['fields']['sku'],name='Original synthetic title',price='90.00',currency_code='CNY',old_price='0',statuses=dict(is_created=True,is_failed=False))
    attrs=dict(id=30,offer_id=p['fields']['sku'],description_category_id=10,type_id=20,barcode='SYN-BAR',attributes=[dict(attribute_id=999,complex_id=0,values=[dict(dictionary_value_id=0,value='Preserved synthetic attribute')])],complex_attributes=[])
    urls=['https://example.com/original-publication.png']
    state=dict(writes=0,task_id='777777',case_id=case_id,request_id=request['id'],first_trial=first_trial,**trial_data)
    def reader(path,body,*args):
        if path==PRODUCT_PATH and(body.get('offer_id')==[p['fields']['sku']]or body.get('product_id')==[30]):
            raw=dict(items=[] if first_trial and not state['writes'] else [copy.deepcopy(remote)])
        elif path==ATTR_PATH:raw=dict(result=[copy.deepcopy(attrs)])
        elif path==READ_PATH:raw=dict(items=[dict(product_id=30,primary_photo=urls[:1],photo=urls[1:],color_photo=[],photo_360=[],errors=[])])
        elif path==IMPORT_PATH and body['task_id']==777777:
            items=[] if first_trial and not state['writes'] else [dict(offer_id=p['fields']['sku'],product_id=30,status='imported',errors=[])]
            raw=dict(result=dict(items=items))
        else:
            if original_reader is ozon_reader.post:raise AssertionError('unlisted synthetic publication read')
            return original_reader(path,body,*args)
        return raw,'c'*64
    def writer(body,*args):
        assert args[0]=='123456'
        item=body['items'][0]
        assert item['offer_id']==p['fields']['sku']
        state['writes']+=1
        state['last_body_sha256']=digest(canonical(body))
        remote.update(name=item['name'],price=item['price'],currency_code=item['currency_code']);urls[:]=item['images'];attrs.update(attributes=copy.deepcopy(item['attributes']),**{k:item[k]for k in ('depth','width','height','weight','dimension_unit','weight_unit')})
        if os.environ.get('COMMERCE_QA_SUBMISSION_UNKNOWN')=='1':raise ValueError('ozon_write_outcome_unknown')
        return dict(result=dict(task_id=777777)),'d'*64
    app.listing_submissions.reader=reader;app.listing_submissions.writer=writer;app.listing_releases.reader=reader
    def image(request_id,expected_request_sha256,index):
        r=app.listing_releases.request(request_id)
        if r['data']['target']['case_id']==case_id:
            _,_,cache=descriptor(app.listing_releases,r,index);cache.parent.mkdir(exist_ok=True,mode=0o700);cache.write_bytes(PNG);cache.chmod(0o600)
        return ListingReleases.image(app.listing_releases,request_id,expected_request_sha256,index)
    app.listing_releases.image=image
    import server
    previous=server.Handler.do_GET
    def get(handler):
        if handler.path=='/qa-submission':return handler.answer(200,state)
        return previous(handler)
    server.Handler.do_GET=get
    return state
