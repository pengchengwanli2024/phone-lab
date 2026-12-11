"""Product-bound source dossiers and versioned local selection reviews.

Quotes, costs, creative files and executions remain in their original domains.
A local trial decision never authorizes marketplace or purchasing operations.
"""
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import ipaddress, json, math, re, time, uuid
from urllib.parse import urlsplit, parse_qsl
from research import canonical, digest
from supply_quotes import case_binding, supplier_identity
import trial_cost
from sourcing_channels import EXTRA_PLATFORMS, Sourcing, definitions as sourcing_definitions

PLATFORMS=[
 {'id':'1688','label':'1688','hosts':['1688.com']},
 {'id':'yiwugo','label':'义乌购','hosts':['yiwugo.com']},
 {'id':'made_in_china','label':'中国制造网','hosts':['made-in-china.com']},
 {'id':'alibaba','label':'Alibaba 国际站','hosts':['alibaba.com']},
 {'id':'taobao','label':'淘宝','hosts':['taobao.com','tmall.com']},
 {'id':'jd','label':'京东','hosts':['jd.com']},
 {'id':'pdd','label':'拼多多','hosts':['pinduoduo.com','yangkeduo.com']},
 {'id':'ozon','label':'Ozon','hosts':['ozon.ru','ozon.com']},
 {'id':'amazon','label':'Amazon','hosts':['amazon.com','amazon.co.uk','amazon.de']},
 {'id':'tiktok','label':'TikTok Shop','hosts':['tiktok.com','tiktokglobalshop.com']},
 {'id':'mercado','label':'Mercado Libre','hosts':['mercadolibre.com','mercadolibre.com.mx','mercadolivre.com.br']},
 {'id':'other','label':'其他来源','hosts':[]},
]
CRITERIA={'demand':'目标市场需求','competition':'可比竞品与价格','differentiation':'可兑现的差异化','economics':'完整成本与贡献','supply':'实物、报价与履约','compliance':'资质、标识与素材权利'}
PLATFORMS += EXTRA_PLATFORMS
SOURCE_FIELDS={'kind','platform','market','merchant','label','url','model','variant','observed_at','valid_until','review_state','verification_note','rights_status','rights_evidence','notes','quote_ids','images','metrics','archived'}
SOURCE_OPTIONAL_FIELDS={'cost_basis'}
PROPOSAL_FIELDS={'customer_need','selection_reason','differentiation','risks','currency','trial_quantity','trial_budget','max_loss','min_contribution_rate','conditions'}
COST_SUMMARY_FIELDS=('status','currency','price','total_cost','contribution','contribution_rate','stale','missing')
TRIAL_COST_SUMMARY_FIELDS=('status','scope','currency','quantity','minimum_order','minimum_price','goods_subtotal','goods_budget_status','planned_price_check','conditions','basis_references','order_units','purchase_unit_price','price_tier_min_units','fx_reference','shipping_sample')
METRICS={'price','price_units','currency','sales_units','window_days','searches','rating','review_count'}
ID=re.compile(r'ev_[a-f0-9]{32}\Z')
PRIVATE=re.compile(r'(?i)(?:bearer\s+[a-z0-9._-]{12,}|(?<![a-z0-9])sk-[a-z0-9_-]{20,})')
READ_ONLY={'commerce_product_evidence_get','commerce_product_evidence_operation_get','commerce_product_evidence_source_get','commerce_product_evidence_image','commerce_product_evidence_decision_export'}
READ_ONLY |= {'commerce_product_evidence_sourcing_channels','commerce_product_evidence_sourcing_history'}

def selection_status(dossier):
    review=next(iter(dossier['reviews']), None)
    return {
        'dossier_sha256': dossier['dossier_sha256'],
        'review_id': review['id'] if review else None,
        'decision': review['decision'] if review else None,
        'current': bool(review and review['current']),
        'trial_prerequisites_met': dossier['readiness']['trial_prerequisites_met'],
        'gaps': list(dossier['readiness']['gaps']),
    }


def research_evidence(dossier):
    """Return the exact source revisions that support the two research checks."""
    market = dossier['case']['scope'].get('market')
    demand = set()
    competitors = {}
    for source in dossier['sources']:
        if (not market or source.get('market') != market or source['archived']
                or not source['fresh'] or not source['recent'] or source['review_state'] != 'checked'):
            continue
        metrics = source['metrics']
        images = source['images']
        ref = f"source:{source['id']}@{source['revision']}"
        if (source['kind'] in ('market', 'competitor')
                and (source['url'] or any(img['role'] == 'document' and img['media_id'] for img in images))
                and (metrics.get('window_days') or 0) > 0
                and ((metrics.get('sales_units') or 0) > 0 or (metrics.get('searches') or 0) > 0)):
            demand.add(ref)
        if (source['kind'] == 'competitor' and source.get('merchant')
                and (metrics.get('price') or 0) > 0 and (metrics.get('price_units') or 0) > 0
                and metrics.get('currency') and any(img['role'] == 'original' and img['media_id'] for img in images)):
            competitors[ref] = source
    return demand, competitors


def competitor_price_groups(competitors, refs=None):
    groups = {}
    for ref, source in competitors.items():
        if refs is not None and ref not in refs:
            continue
        metrics = source['metrics']
        groups.setdefault((metrics['currency'], metrics['price_units']), []).append(source)
    return [
        ({'currency': currency, 'price_units': units,
          'merchant_count': len({supplier_identity(source['merchant']) for source in sources})}, sources)
        for (currency, units), sources in sorted(groups.items())
    ]


def research_refs_match(checks, research):
    demand, competitors = research
    groups = competitor_price_groups(competitors, set(checks['competition']['evidence_refs']))
    return bool(demand.intersection(checks['demand']['evidence_refs'])) and any(
        group['merchant_count'] >= 2 for group, _ in groups
    )


def review_is_current(review, dossier, research, readiness):
    return review['dossier_sha256'] == dossier['dossier_sha256'] and (
        review['decision'] != 'trial'
        or (readiness['trial_prerequisites_met'] and research_refs_match(review['checks'], research))
    )


def text(v,maximum=2000,required=False):
    if not isinstance(v,str) or len(v)>maximum or any(ord(c)<32 and c not in '\n\t'for c in v) or PRIVATE.search(v):raise ValueError('evidence_invalid_text')
    v=v.strip()
    if required and not v:raise ValueError('evidence_text_required')
    return v

def instant(v,optional=False):
    if optional and not v:return None
    try:
        d=datetime.fromisoformat(v.replace('Z','+00:00'))
        if d.utcoffset() is None:raise ValueError()
        return d.timestamp()
    except (ValueError,TypeError,AttributeError,OverflowError):raise ValueError('evidence_invalid_date')from None

def url(v,platform=None,optional=False):
    if optional and not v:return ''
    text(v,2000,True)
    try:
        p=urlsplit(v);host=p.hostname
        if p.scheme!='https' or not host or p.username or p.password or p.port not in (None,443):raise ValueError()
        if host=='localhost' or host.endswith(('.localhost','.local','.internal')):raise ValueError()
        try:address=ipaddress.ip_address(host)
        except ValueError:address=None
        if address is not None and not address.is_global:raise ValueError()
        if any(re.search(r'(?i)(token|secret|password|passwd|api.?key|authorization|session|cookie)',k)for k,_ in parse_qsl(p.query)):raise ValueError()
        if platform and platform!='other':
            hosts=next(r['hosts']for r in PLATFORMS if r['id']==platform)
            if not any(host==h or host.endswith('.'+h)for h in hosts):raise ValueError()
    except (ValueError,StopIteration):raise ValueError('evidence_invalid_url')from None
    return v

def number(v,maximum=10**12,integer=False,nullable=True):
    if v is None and nullable:return None
    if type(v)not in (int,float) or not math.isfinite(v) or not 0<=v<=maximum or integer and v!=int(v):raise ValueError('evidence_invalid_number')
    return v

def definitions(schema,string):
    case={'case_id':string}
    guard={**case,'expected_dossier_sha256':string,'idempotency_key':string,'actor':string}
    return sourcing_definitions(schema,string) + [
      ('commerce_product_evidence_get','读取同商品原始证据、报价成本、素材、评审与原执行记录；不执行外部经营动作',schema(case,['case_id'])),
      ('commerce_product_evidence_operation_get','只读核对同商品原保存请求的回执；结果未知时不新建或重放',schema({**case,'idempotency_key':string},[*case,'idempotency_key'])),
      ('commerce_product_evidence_source_get','按准确版本读取同商品原始证据；历史资料不覆盖当前记录',schema({**case,'entry_id':string,'revision':{'type':'integer','minimum':1}},[*case,'entry_id','revision'])),
      ('commerce_product_evidence_decision_export','只读导出冻结评审对应的商品试销决定单；不复制原始备注、网页或素材字节，不授权采购或发布',schema({**case,'review_id':string},[*case,'review_id'])),
      ('commerce_product_evidence_origin_open','按操作者点击请求在本机浏览器打开同商品、同来源版本的公开原始网页或图片；不携带平台凭据、不登录采购',schema({**case,'entry_id':string,'expected_entry_sha256':string,'index':{'type':'integer','minimum':-1,'maximum':11}},[*case,'entry_id','expected_entry_sha256','index'])),
      ('commerce_product_evidence_source_save','按证据版本保存货源或竞品来源；1688/义乌购等链接与图片均属待核资料，不采购',schema({**guard,'entry_id':{'type':'string','maxLength':80},'expected_revision':{'type':'integer','minimum':0},'payload':{'type':'object'}},[*guard,'entry_id','expected_revision','payload'])),
      ('commerce_product_evidence_proposal_save','按证据版本维护选品理由、风险与试销约束；不是执行授权',schema({**guard,'expected_revision':{'type':'integer','minimum':0},'payload':{'type':'object'}},[*guard,'expected_revision','payload'])),
      ('commerce_product_evidence_review_save','冻结当前证据的本地选品评审；缺项不能放行试销，不授权上架、采购或广告',schema({**guard,'payload':{'type':'object'}},[*guard,'payload'])),
    ]

class ProductEvidence:
    def __init__(self,service):
        self.service=service;self.core=service.core
        with self.core.db()as db:
            db.execute('CREATE TABLE IF NOT EXISTS product_evidence_versions(case_id TEXT NOT NULL,entry_id TEXT NOT NULL,revision INTEGER NOT NULL,document TEXT NOT NULL,idem TEXT NOT NULL,PRIMARY KEY(case_id,entry_id,revision),UNIQUE(case_id,idem))')
            db.execute('CREATE TABLE IF NOT EXISTS product_evidence_reviews(case_id TEXT NOT NULL,id TEXT PRIMARY KEY,idem TEXT NOT NULL,document TEXT NOT NULL,UNIQUE(case_id,idem))')
        from product_evidence_media import EvidenceMedia
        self.media=EvidenceMedia(self)
        self.sourcing=Sourcing(self)

    def case(self,case_id):return self.service.organization.case(case_id)

    def _versions(self,case_id):
        self.case(case_id)
        with self.core.db()as db:rows=db.execute('SELECT document FROM product_evidence_versions WHERE case_id=? ORDER BY rowid DESC',(case_id,)).fetchall()
        groups={}
        for(raw,)in rows:
            d=json.loads(raw)
            if d['sha256']!=digest(canonical({k:v for k,v in d.items()if k!='sha256'})):raise ValueError('evidence_record_changed')
            groups.setdefault(d['id'],[]).append(d)
        return groups

    def _view(self,versions):
        d=versions[0];p={'market':'','merchant':'',**d['payload']}
        fresh=not p.get('valid_until') or instant(p['valid_until'])>time.time()
        recent=not p.get('observed_at') or 0<=time.time()-instant(p['observed_at'])<=30*86400
        return {**p,'id':d['id'],'revision':d['revision'],'sha256':d['sha256'],'actor':d['actor'],'saved_at':d['at'],'fresh':fresh,'recent':recent,
            'history':[{k:r[k]for k in ('revision','payload','actor','at','sha256')}for r in versions[:20]],'history_truncated':len(versions)>20,'independently_verified':False}

    def quote_fx_sources(self, case_id):
        rows = []
        for versions in self._versions(case_id).values():
            payload = versions[0]['payload']
            if payload.get('archived') or (payload.get('cost_basis') or {}).get('topic') != 'fx':
                continue
            row = self._view(versions[:1])
            for item in row['images']:
                if item['role'] == 'document' and item['media_id']:
                    self.media.asset(case_id, row['id'], item['media_id'])
            rows.append(row)
        return rows

    def _projection(self,case_id,*,workspace=None):
        w=workspace if workspace is not None else self.service.product_workspace.get(case_id)
        groups=self._versions(case_id)
        sources=[self._view(v)for k,v in groups.items()if k!='proposal']
        proposal=self._view(groups['proposal'])if 'proposal'in groups else {'id':'proposal','revision':0,'payload':None,'customer_need':'','selection_reason':'','differentiation':'','risks':'','conditions':'','currency':w['case']['currency']or'','trial_quantity':None,'trial_budget':None,'max_loss':None,'min_contribution_rate':None}
        projects=[]
        with self.core.db()as db:
            for pid,brief,revision in db.execute('SELECT id,brief,revision FROM creative_projects ORDER BY rowid DESC'):
                b=json.loads(brief)
                if b.get('product_binding',{}).get('case_id')!=case_id:continue
                assets=[]
                for aid,kind,meta in db.execute('SELECT id,kind,metadata FROM creative_assets WHERE project=? ORDER BY rowid',(pid,)):
                    m=json.loads(meta);assets.append({'id':aid,'kind':kind,'name':m.get('display_name',kind),'sha256':m['sha256'],'source_ref':m.get('source_ref',''),'usage_scope':m.get('usage_scope','unverified'),'media':m.get('media',{})})
                projects.append({'id':pid,'name':b.get('product',{}).get('name',''),'revision':str(revision),'brief_sha256':digest(canonical(b)),'assets':assets,'source_current':b.get('product_binding',{}).get('source_sha256')==w['source_sha256']})
        quotes=w['supply_quotes']['items'];cost=w['forms']['cost']
        activity=[{'id':r['id']+'@'+str(r['revision']),'origin':'evidence','title':('保存选品理由'if r['id']=='proposal'else'归档来源'if r['payload'].get('archived')else'保存来源证据')+' · '+r['payload'].get('label',w['name']),'status':'saved','actor':r['actor'],'at':r['at']}for versions in groups.values()for r in versions]
        context={'case_id':case_id,'source_sha256':w['source_sha256'],'source_heads':[{'id':s['id'],'revision':s['revision'],'sha256':s['sha256'],'fresh':s['fresh'],'recent':s['recent']}for s in sources],
            'proposal_revision':proposal['revision'],'proposal_sha256':proposal.get('sha256'),'cost':{k:cost[k]for k in ('revision','payload','source_sha256','stale')},
            'quote_statuses':[{k:q[k]for k in ('quote_id','sha256','status','scope_current','intact')}for q in quotes],
            'projects':[{k:p[k]for k in ('id','revision','brief_sha256','assets','source_current')}for p in projects]}
        for s,head in zip(sources,context['source_heads']):
            head['images']=[{'id':i['media_id'],'sha256':self.media.asset(case_id,s['id'],i['media_id'])[1]['sha256']}for i in s['images']if i['media_id']]
        fingerprint=digest(canonical(context))
        scope = w['case']['scope']
        ozon_trial = scope.get('platform') == 'ozon' and scope.get('market') == 'RU'
        supply_decision = w.get('supply_decision') or {}
        selected_fx = supply_decision.get('fx_reference')
        quote_comparison = None
        if ozon_trial and proposal['trial_quantity']:
            comparison = self.service.product_workspace.supply.compare(case_id, proposal['trial_quantity'], workspace=w)
            quote_comparison = {key: comparison[key] for key in ('quantity','currency','comparison_sha256','excluded_costs')}
            fields = ('quote_id','revision','artifact_id','sha256','supplier','currency','valid_until','lead_time_days',
                      'moq','units_per_pack','unit_price','order_units','extra_units','packages','goods_subtotal','selected','price_tier_min_units',
                      'source_currency','source_unit_price','source_goods_subtotal','fx_reference')
            quote_comparison['quotes'] = [{key: item[key] for key in fields if key in item}
                                          for item in comparison['items'] if item['goods_subtotal'] is not None]
            quote_comparison['supplier_count'] = len({supplier_identity(row['supplier']) for row in quote_comparison['quotes']})
        cost_review = trial_cost.assessment(sources, proposal, quotes, w['artifacts']['supply'],
            case_binding(w['case']), calculation=w['calculation'], require_original=ozon_trial, selected_fx=selected_fx)
        source_heads = {source['id']: source for source in context['source_heads']}
        sample_source = cost_review['shipping_sample'].get('source')
        if sample_source:
            cost_review['shipping_sample']['archived_images'] = source_heads[sample_source['id']]['images']
        cost_review['basis_references'] = [
            {'topic': row['topic'], **{key: source_heads[row['entry_id']][key] for key in ('id','revision','sha256')}}
            for row in cost_review['rows'] if row['ready'] and row.get('entry_id')
        ]
        refs=[{'id':'source:'+s['id']+'@'+str(s['revision']),'label':s['label']+' · v'+str(s['revision'])}for s in sources if not s['archived']]
        refs += [{'id':'quote:'+q['quote_id']+'@'+str(q['revision']),'label':'报价：'+q['fields'].get('supplier',q['quote_id'])+' · v'+str(q['revision'])}for q in quotes]
        if cost['revision']:refs.append({'id':'cost:'+case_id+'@'+str(cost['revision']),'label':'原成本草稿 · v'+str(cost['revision'])})
        for kind,a in w['artifacts'].items():
            if a:refs.append({'id':'artifact:'+a['id'],'label':'原产物：'+kind})
        for p in projects:
            refs.extend({'id':'asset:'+p['id']+':'+a['id'],'label':'素材：'+a['name']}for a in p['assets'])
        executions=[{'id':t['id'],'origin':'task','title':t['input'].get('title',t['kind']),'status':t['status']}for t in w['tasks']]
        with self.core.db()as db:
            for p in projects:
                for jid,raw,status,stage,created in db.execute('SELECT id,input,status,stage,created FROM creative_jobs WHERE project=? ORDER BY rowid DESC LIMIT 50',(p['id'],)):
                    j=json.loads(raw);executions.append({'id':jid,'origin':'creative','project_id':p['id'],'title':j.get('kind','媒体处理'),'status':status,'stage':stage,'created_at':created})
        return {'schema':'commerce-product-evidence-v1','case_id':case_id,'name':w['name'],'case':w['case'],'dossier_sha256':fingerprint,'source_sha256':w['source_sha256'],
            'trial_cost':cost_review,'trial_quote_comparison':quote_comparison,
            'selected_quote_quantity':supply_decision.get('quantity'),'selected_quote_fx':selected_fx,
            'sources':sources,'proposal':proposal,'quotes':quotes,'cost_checkpoint':cost,'economics':w['calculation'],
            'cost_handoff_current':w['cost_handoff_current'],
            'stages':[{'id':s['id'],'name':s['name'],'status':s['status'],'gaps':s['gaps']}for s in w['stages']],
            'projects':projects,'executions':executions,'activity':activity,'available_evidence':refs,'criteria':CRITERIA,'platforms':PLATFORMS,'external_execution_allowed':False,'_context':context}

    def get(self,case_id):
        d=self._projection(case_id)
        research = research_evidence(d)
        ready = self.readiness(d, research=research)
        with self.core.db()as db:rows=db.execute('SELECT document FROM product_evidence_reviews WHERE case_id=? ORDER BY rowid DESC',(case_id,)).fetchall()
        reviews=[]
        for(raw,)in rows:
            r=json.loads(raw)
            if r['sha256']!=digest(canonical({k:v for k,v in r.items()if k!='sha256'})):raise ValueError('evidence_review_changed')
            reviews.append({**r,'current':review_is_current(r,d,research,ready)})
        d['reviews']=reviews[:50];d['review_history_truncated']=len(reviews)>50
        d['activity']=sorted(d['activity']+[{'id':r['id'],'origin':'selection_review','title':'保存选品评审 · '+r['decision'],'status':'saved','actor':r['actor'],'at':r['at']}for r in reviews],key=lambda r:r['at'],reverse=True)[:100]
        d['readiness']=ready;d.pop('_context',None)
        return d

    def guard(self,case_id,expected,*,workspace=None):
        d=self._projection(case_id,workspace=workspace)
        if d['dossier_sha256']!=expected:raise ValueError('evidence_dossier_changed')
        return d

    def operation_get(self,case_id,idempotency_key):
        self.case(case_id);key=text(idempotency_key,160,True)
        with self.core.db()as db:
            version=db.execute('SELECT document FROM product_evidence_versions WHERE case_id=? AND idem=?',(case_id,key)).fetchone()
            review=db.execute('SELECT document FROM product_evidence_reviews WHERE case_id=? AND idem=?',(case_id,key)).fetchone()
        if version:
            doc=json.loads(version[0]);return {'status':'saved','kind':'proposal'if doc['id']=='proposal'else'source','id':doc['id'],'revision':doc['revision'],'sha256':doc['sha256'],'external_execution_allowed':False}
        if review:
            doc=json.loads(review[0]);return {'status':'saved','kind':'review','id':doc['id'],'sha256':doc['sha256'],'external_execution_allowed':False}
        return {'status':'not_found','external_execution_allowed':False}

    def _decision_basis(self, workspace, dossier, checks, *, competitors=None):
        case = workspace['case']
        scope = case['scope']
        supply = workspace['artifacts']['supply']
        cost_artifact = workspace['artifacts']['economics']
        cost_checkpoint = workspace['forms']['cost']
        mapping = workspace['identity_mapping']
        with self.core.db() as db:
            store_ref = db.execute('SELECT connection FROM org_cases WHERE id=?', (case['id'],)).fetchone()[0]
            selected_quote = None
            if supply and supply['intact'] and (ref := supply['payload'].get('quote_ref')):
                selected_quote = {**ref, 'record_status': 'unavailable'}
                row = db.execute(
                    'SELECT payload,sha FROM org_artifacts WHERE case_id=? AND id=? AND kind=?',
                    (case['id'], ref['artifact_id'], 'supply_quote:' + ref['quote_id']),
                ).fetchone()
                if row and digest(row[0]) == row[1] == ref['sha256']:
                    quote = json.loads(row[0])
                    selected_quote.update({
                        key: quote['fields'].get(key)
                        for key in ('supplier','currency','purchase_cost','lead_time_days','moq',
                                    'valid_until','source_ref','packaging')
                    })
                    selected_quote.update(revision=quote['revision'], record_status='recorded')
                    decision = workspace.get('supply_decision') or {}
                    if quote['fields'].get('price_tiers'):
                        selected_quote.update(base_purchase_cost=quote['fields']['purchase_cost'],
                            price_tiers=quote['fields']['price_tiers'],purchase_cost=supply['payload'].get('purchase_cost'),
                            requested_quantity=decision.get('quantity'),order_units=decision.get('order_units'),
                            price_tier_min_units=decision.get('price_tier_min_units'))
                    if decision.get('fx_reference'):
                        chosen = next(item for item in decision['items'] if item['sha256'] == ref['sha256'])
                        selected_quote.update(fx_reference=decision['fx_reference'],
                            purchase_cost=float(chosen['source_unit_price']),source_goods_subtotal=chosen['source_goods_subtotal'],
                            settled_currency=chosen['currency'],settled_purchase_cost=supply['payload']['purchase_cost'],
                            settled_goods_subtotal=chosen['goods_subtotal'],requested_quantity=decision['quantity'],
                            order_units=decision['order_units'])

        labels = {item['id']: item['label'] for item in dossier['available_evidence']}
        refs = sorted({ref for check in checks.values() for ref in check['evidence_refs']})
        basis = {
            'case': {
                'id': case['id'], 'name': dossier['name'], 'platform': scope.get('platform'),
                'market': scope.get('market'), 'scope': scope, 'synthetic': scope.get('synthetic') is True,
                'store_ref': store_ref or None,
                'identity_mapping': {
                    key: mapping.get(key) for key in ('id','revision','status','target_case_id',
                        'target_store_ref','target_sku','target_product_id','variant_spec')
                } if mapping else None,
            },
            'workspace_source_sha256': workspace['source_sha256'],
            'references': [{'id': ref, 'label': labels.get(ref, ref)} for ref in refs],
            'proposal': {key: dossier['proposal'].get(key) for key in PROPOSAL_FIELDS},
            'selected_quote': selected_quote,
            'quote_comparison': dossier['trial_quote_comparison'],
            'cost': {key: dossier['economics'].get(key) for key in COST_SUMMARY_FIELDS},
            'cost_reference': {
                'checkpoint_revision': cost_checkpoint['revision'],
                'checkpoint_source_sha256': cost_checkpoint['source_sha256'],
                'economics_artifact_id': cost_artifact['id'] if cost_artifact else None,
                'economics_artifact_sha256': cost_artifact['sha256'] if cost_artifact else None,
                'handoff_current': workspace['cost_handoff_current'],
            },
            'trial_cost': {key: dossier['trial_cost'].get(key) for key in TRIAL_COST_SUMMARY_FIELDS},
        }
        if competitors is not None:
            source_images = {head['id']: head['images'] for head in dossier['_context']['source_heads']}
            groups = competitor_price_groups(competitors, set(checks['competition']['evidence_refs']))
            basis['competition_basis'] = []
            for group, sources in groups:
                evidence = []
                for source in sources:
                    original_ids = {image['media_id'] for image in source['images'] if image['role'] == 'original'}
                    evidence.append({
                        **{key: source[key] for key in ('id', 'revision', 'sha256', 'merchant')},
                        'price': source['metrics']['price'],
                        'original_images': [image for image in source_images[source['id']] if image['id'] in original_ids],
                    })
                basis['competition_basis'].append({**group, 'evidence': evidence})
        return basis

    def decision_export(self, case_id, review_id):
        review_id = text(review_id, 80, True)
        with self.core.atomic(reuse=True) as db:
            # The current case still controls read access to its historical reviews.
            self.case(case_id)
            row = db.execute(
                'SELECT document FROM product_evidence_reviews WHERE case_id=? AND id=?',
                (case_id, review_id),
            ).fetchone()
            if not row:
                raise ValueError('evidence_review_not_found')
            review = json.loads(row[0])
            if review['sha256'] != digest(canonical({k: v for k, v in review.items() if k != 'sha256'})):
                raise ValueError('evidence_review_changed')
            workspace = self.service.product_workspace.get(case_id)
            dossier = self._projection(case_id, workspace=workspace)
            research = research_evidence(dossier)
            current = review_is_current(review, dossier, research, self.readiness(dossier, research=research))
            basis = review.get('decision_basis')
            if basis is not None:
                basis_status = 'frozen'
            elif review['dossier_sha256'] == dossier['dossier_sha256']:
                basis_status = 'matched_legacy'
                basis = self._decision_basis(workspace, dossier, review['checks'])
            else:
                basis_status = 'unavailable_legacy'
                snapshot = review.get('snapshot', {})
                refs = sorted({ref for check in review['checks'].values() for ref in check['evidence_refs']})
                basis = {
                    'case': {'id': case_id, 'name': None, 'platform': None, 'market': None,
                             'scope': None, 'synthetic': None, 'store_ref': None, 'identity_mapping': None},
                    'workspace_source_sha256': snapshot.get('source_sha256'),
                    'references': [{'id': ref, 'label': ref} for ref in refs],
                    'proposal': dict.fromkeys(PROPOSAL_FIELDS),
                    'selected_quote': None,
                    'quote_comparison': None,
                    'cost': dict.fromkeys(COST_SUMMARY_FIELDS),
                    'cost_reference': {
                        'checkpoint_revision': snapshot.get('cost', {}).get('revision'),
                        'checkpoint_source_sha256': snapshot.get('cost', {}).get('source_sha256'),
                        'economics_artifact_id': None,
                        'economics_artifact_sha256': None,
                        'handoff_current': None,
                    },
                    'trial_cost': dict.fromkeys(TRIAL_COST_SUMMARY_FIELDS),
                }
        notice = '本单记录本地试销判断及评审依据，不含原始来源或素材，不授予外部执行权限。'
        if basis_status == 'unavailable_legacy':
            notice += ' 此旧评审未留存可核实的完整决定单快照，未留存项以空值标明。'
        document={
            'schema':'commerce-trial-decision-sheet-v1',
            'generated_at':datetime.now(timezone.utc).isoformat(),
            **basis,
            'basis_status':basis_status,
            'review':{
                key:review[key]
                for key in ('id','decision','reason','actor','at','dossier_sha256','sha256','readiness')
            },
            'review_current':current,
            'criteria':CRITERIA,
            'checks':review['checks'],
            'notice':notice,
            'external_execution_allowed':False,
            'independently_verified':False,
        }
        content=json.dumps(document,ensure_ascii=False,indent=2,sort_keys=True)
        return {
            'filename':'trial-decision-'+case_id+'-'+review_id+'.json',
            'media_type':'application/json;charset=utf-8',
            'content':content,
            'sha256':__import__('hashlib').sha256(content.encode('utf-8')).hexdigest(),
            'external_execution_allowed':False,
        }

    def source_get(self,case_id,entry_id,revision):
        self.case(case_id)
        versions=self._versions(case_id).get(entry_id,[])
        found=next((r for r in versions if r['revision']==revision),None)
        if not found or entry_id=='proposal':raise ValueError('evidence_source_not_found')
        return {'entry':self._view([found]),'is_current':versions[0]['revision']==revision,'external_execution_allowed':False}

    def origin_open(self,case_id,entry_id,expected_entry_sha256,index):
        # Exact recorded origin only; no caller-supplied URL or credential handoff.
        source=self.media.source(case_id,entry_id,expected_entry_sha256,allow_history=True)
        if type(index)is not int or index < -1 or index>=len(source['images']):raise ValueError('evidence_origin_not_found')
        origin=source['url']if index==-1 else source['images'][index]['url']
        origin=url(origin)
        import webbrowser
        requested=bool(webbrowser.open(origin,new=2))
        return {'status':'requested'if requested else'unavailable','url':origin,'external_execution_allowed':False}

    def validate_source(self,case_id,p,entry_id=''):
        if type(p)is not dict or set(p)-SOURCE_OPTIONAL_FIELDS-{'market','merchant'}!=SOURCE_FIELDS-{'market','merchant'}:raise ValueError('evidence_invalid_source_fields')
        p=json.loads(canonical(p))
        if p['kind']not in ('supplier','competitor','market','document'):raise ValueError('evidence_invalid_kind')
        if 'cost_basis' in p:
            trial_cost.validate(p['cost_basis'])
            if p['kind']!='document':raise ValueError('evidence_invalid_cost_basis')
        if p['platform']not in {r['id']for r in PLATFORMS}:raise ValueError('evidence_invalid_platform')
        p['market']=text(p.get('market',''),8)
        if p['market']and not re.fullmatch('[A-Z]{2}|GLOBAL',p['market']):raise ValueError('evidence_invalid_market')
        if p['kind']in ('competitor','market')and not p['market']:raise ValueError('evidence_market_required')
        p['merchant']=text(p.get('merchant',''),300)
        if p['kind']=='competitor'and not p['merchant']:raise ValueError('evidence_merchant_required')
        for k in ('label','model','variant','verification_note','rights_evidence','notes'):p[k]=text(p[k],5000 if k in ('notes','verification_note')else 1000,k=='label')
        p['url']=url(p['url'],p['platform'],p['kind']in ('market','document'))
        instant(p['observed_at']);instant(p['valid_until'],True)
        if instant(p['observed_at'])>time.time()+300:raise ValueError('evidence_future_observation')
        if p['review_state']not in ('unreviewed','checked','conflict','rejected')or p['review_state']!='unreviewed'and not p['verification_note']:raise ValueError('evidence_verification_note_required')
        if p['rights_status']not in ('unknown','reference_only','authorized','self_owned'):raise ValueError('evidence_invalid_rights')
        if p['rights_status']in ('authorized','self_owned')and not p['rights_evidence']:raise ValueError('evidence_rights_proof_required')
        if type(p['archived'])is not bool:raise ValueError('evidence_invalid_archive')
        quotes={q['quote_id']for q in self.service.product_workspace.supply.listing(case_id)['items']}
        if type(p['quote_ids'])is not list or len(p['quote_ids'])>20 or any(x not in quotes for x in p['quote_ids']):raise ValueError('evidence_quote_reference_outside_scope')
        p['quote_ids']=list(dict.fromkeys(p['quote_ids']))
        if type(p['metrics'])is not dict or set(p['metrics'])-METRICS:raise ValueError('evidence_invalid_metrics')
        for k,v in p['metrics'].items():
            if k=='currency':
                if v is not None and (not isinstance(v,str)or v and not re.fullmatch('[A-Z]{3}',v)):raise ValueError('evidence_invalid_currency')
            elif k=='price_units' and v is not None:
                if type(v) not in (int, float) or not 1 <= v <= 10**9 or v != int(v):
                    raise ValueError('evidence_invalid_price_units')
                p['metrics'][k] = int(v)
            else:number(v,5 if k=='rating'else 3650 if k=='window_days'else 10**12,integer=k not in ('price','rating'))
        if p['kind']=='supplier'and p['metrics']:raise ValueError('evidence_supplier_price_use_original_quote')
        if type(p['images'])is not list or len(p['images'])>12:raise ValueError('evidence_invalid_images')
        for image in p['images']:
            if type(image)is not dict or set(image)!={'url','media_id','label','role'}:raise ValueError('evidence_invalid_images')
            image['url']=url(image['url'],optional=True);image['label']=text(image['label'],300)
            if image['role']not in ('original','generated','document'):raise ValueError('evidence_invalid_image_role')
            if image['media_id']:
                _,asset=self.media.asset(case_id,entry_id,image['media_id'])
                if image['role']!=asset['role']:raise ValueError('evidence_image_role_immutable')
                if image['url']!=asset['source_url']:raise ValueError('evidence_image_origin_immutable')
            elif not image['url']:raise ValueError('evidence_image_reference_required')
        return p

    def validate_proposal(self,p):
        if type(p)is not dict or set(p)!=PROPOSAL_FIELDS:raise ValueError('evidence_invalid_proposal')
        p=json.loads(canonical(p))
        for k in ('customer_need','selection_reason','differentiation','risks','conditions'):p[k]=text(p[k],5000)
        if not isinstance(p['currency'],str)or p['currency']and not re.fullmatch('[A-Z]{3}',p['currency']):raise ValueError('evidence_invalid_currency')
        for k in ('trial_quantity','trial_budget','max_loss','min_contribution_rate'):number(p[k],1 if k=='min_contribution_rate'else 10**12,integer=k=='trial_quantity')
        return p

    def _prior(self,case_id,key,request):
        with self.core.db()as db:row=db.execute('SELECT document FROM product_evidence_versions WHERE case_id=? AND idem=?',(case_id,key)).fetchone()
        if not row:return None
        d=json.loads(row[0])
        if d['request_sha256']!=digest(canonical(request)):raise ValueError('evidence_idempotency_conflict')
        return {'entry':self._view([d]),'previous_dossier_sha256':d['previous_dossier_sha256'],'reused':True,'external_execution_allowed':False}

    def _write(self,case_id,entry_id,payload,revision,expected,key,actor,request):
        now=datetime.now(timezone.utc).isoformat()
        d={'case_id':case_id,'id':entry_id,'revision':revision+1,'payload':payload,'actor':actor,'at':now,'previous_dossier_sha256':expected,'request_sha256':digest(canonical(request))}
        d['sha256']=digest(canonical(d))
        with self.core.db()as db:
            if db.execute('SELECT count(*) FROM product_evidence_versions WHERE case_id=?',(case_id,)).fetchone()[0]>=5000:raise ValueError('evidence_capacity_reached')
            db.execute('INSERT INTO product_evidence_versions VALUES(?,?,?,?,?)',(case_id,entry_id,revision+1,canonical(d),key))
        return d

    def source_save(self,case_id,entry_id,payload,expected_revision,expected_dossier_sha256,idempotency_key,actor):
        self.case(case_id);actor=text(actor,120,True);key=text(idempotency_key,160,True)
        if entry_id and not ID.fullmatch(entry_id):raise ValueError('evidence_invalid_id')
        request={'kind':'source','entry_id':entry_id,'payload':payload,'revision':expected_revision,'actor':actor}
        with self.core.atomic():
            prior=self._prior(case_id,key,request)
            if prior:return prior
            self.guard(case_id,expected_dossier_sha256)
            groups=self._versions(case_id);versions=groups.get(entry_id,[])
            if (versions[0]['revision']if versions else 0)!=expected_revision or expected_revision and not versions:raise ValueError('evidence_revision_conflict')
            if entry_id and not versions:raise ValueError('evidence_source_not_found')
            p=self.validate_source(case_id,payload,entry_id)
            if not entry_id:
                if len(groups)>=128:raise ValueError('evidence_capacity_reached')
                entry_id='ev_'+uuid.uuid4().hex
            self._write(case_id,entry_id,p,expected_revision,expected_dossier_sha256,key,actor,request)
            return {'entry':self._view(self._versions(case_id)[entry_id]),'previous_dossier_sha256':expected_dossier_sha256,'reused':False,'external_execution_allowed':False}

    def proposal_save(self,case_id,payload,expected_revision,expected_dossier_sha256,idempotency_key,actor):
        self.case(case_id);actor=text(actor,120,True);key=text(idempotency_key,160,True)
        request={'kind':'proposal','payload':payload,'revision':expected_revision,'actor':actor}
        with self.core.atomic():
            prior=self._prior(case_id,key,request)
            if prior:return {**prior,'proposal':prior['entry']}
            self.guard(case_id,expected_dossier_sha256)
            previous=self._versions(case_id).get('proposal',[])
            if (previous[0]['revision']if previous else 0)!=expected_revision:raise ValueError('evidence_revision_conflict')
            p=self.validate_proposal(payload)
            self._write(case_id,'proposal',p,expected_revision,expected_dossier_sha256,key,actor,request)
            return {'proposal':self._view(self._versions(case_id)['proposal']),'reused':False,'external_execution_allowed':False}

    def readiness(self,d,*,research=None):
        demand, competitors = research if research is not None else research_evidence(d)
        groups = [group for group, _ in competitor_price_groups(competitors)]
        competitor_count = max((group['merchant_count'] for group in groups), default=0)
        supply=self.service.organization.artifact(d['case_id'],'supply')or{}
        selected=supply.get('payload',{}).get('quote_ref',{})
        fx = d['selected_quote_fx']
        statuses = ('READY_FOR_SELECTION','CURRENCY_MISMATCH') if fx else ('READY_FOR_SELECTION',)
        quote=next((q for q in d['quotes']if supply.get('intact')and q['quote_id']==selected.get('quote_id')and q['sha256']==selected.get('sha256')and q['status'] in statuses),None)
        p=d['proposal'];calc=d['economics']
        constraints=all(p.get(k)is not None for k in ('trial_quantity','trial_budget','max_loss','min_contribution_rate'))
        budget_ok=constraints and p['trial_quantity']>0 and p['trial_budget']>0 and p['max_loss']<=p['trial_budget']and p['currency']==d['case']['currency']
        input_cost=(d['cost_checkpoint'].get('payload')or{}).get('input')or(self.service.organization.artifact(d['case_id'],'economics')or{}).get('payload',{})
        cost_review = d['trial_cost']
        batch_mismatch = bool(quote and quote['fields'].get('price_tiers') and p['trial_quantity']
                              and d['selected_quote_quantity'] != p['trial_quantity'])
        fx_mismatch = bool(fx and (d['selected_quote_quantity'] != p['trial_quantity'] or not cost_review.get('fx_reference')))
        unit_price = cost_review['purchase_unit_price']
        matched_cost=bool(quote and input_cost.get('currency')==calc.get('currency')==d['case']['currency']
            and input_cost.get('purchase_cost')is not None and unit_price is not None and not batch_mismatch and not fx_mismatch
            and Decimal(str(input_cost['purchase_cost'])).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)==Decimal(unit_price).quantize(Decimal('.01'),rounding=ROUND_HALF_UP))
        economy=d['cost_handoff_current'] and matched_cost and calc.get('contribution',0)>0 and budget_ok and calc.get('contribution_rate',0)>=p['min_contribution_rate']
        goods_budget=bool(quote and budget_ok and calc['status']=='CALCULATED'
            and p['trial_quantity']>=quote['fields']['moq']
            and p['trial_quantity']%quote['fields']['packaging']['units_per_pack']==0
            and Decimal(str(calc['total_cost']))*p['trial_quantity']<=Decimal(str(p['trial_budget'])))
        reasons=[]
        if not demand:reasons.append('缺少已核对、注明时间窗的真实需求数据')
        if competitor_count<2:reasons.append('至少补齐两个独立商家的同币种、同装数竞品价格与原图')
        if not quote:reasons.append('原工作项尚未选用完整、有效且同币种的正式报价')
        if fx_mismatch:reasons.append('外币报价需按当前数量和汇率重选')
        if batch_mismatch:reasons.append('阶梯报价需按当前数量重选')
        quote_comparison = d['trial_quote_comparison']
        if quote_comparison is not None and quote_comparison['supplier_count'] < 2:
            reasons.append('至少核对两家供应商的可比报价')
        if cost_review['requires_original'] or any(s.get('cost_basis') or s['label'] in trial_cost.TITLES.values()
                                                   for s in d['sources'] if not s['archived']):
            check = cost_review['planned_price_check']
            if not check or check['status'] != 'within_basis':
                reasons.append('逐项成本依据或重算条件尚未满足')
        if cost_review['requires_original'] and cost_review['shipping_sample']['status'] != 'checked':
            reasons.append('当前报价的供货包装实测尚未核对')
        if not economy:reasons.append('完整成本、目标贡献率或试销约束尚未满足')
        if not goods_budget:reasons.append('首测数量须满足报价MOQ与整包装，总投入须覆盖完整计划成本')
        return {'trial_prerequisites_met':not reasons,'gaps':reasons,'competitor_merchant_count':competitor_count,'competitor_price_groups':groups,'scope':'local_selection_only_not_execution_authorization'}

    def review_save(self,case_id,payload,expected_dossier_sha256,idempotency_key,actor):
        self.case(case_id);actor=text(actor,120,True);key=text(idempotency_key,160,True)
        request={'payload':payload,'actor':actor,'dossier_sha256':expected_dossier_sha256};request_sha=digest(canonical(request))
        with self.core.atomic()as db:
            old=db.execute('SELECT document FROM product_evidence_reviews WHERE case_id=? AND idem=?',(case_id,key)).fetchone()
            if old:
                r=json.loads(old[0])
                if r['request_sha256']!=request_sha:raise ValueError('evidence_idempotency_conflict')
                d=self._projection(case_id)
                research = research_evidence(d)
                ready = self.readiness(d, research=research)
                return {'review':{**r,'current':review_is_current(r,d,research,ready)},'reused':True}
            workspace = self.service.product_workspace.get(case_id)
            d=self.guard(case_id,expected_dossier_sha256,workspace=workspace)
            if type(payload)is not dict or set(payload)!={'decision','reason','checks'}or payload['decision']not in ('hold','reject','trial'):raise ValueError('evidence_invalid_review')
            reason=text(payload['reason'],5000,True);checks=payload['checks']
            if type(checks)is not dict or set(checks)!=set(CRITERIA):raise ValueError('evidence_invalid_review_checks')
            refs={r['id']for r in d['available_evidence']}
            for row in checks.values():
                if type(row)is not dict or set(row)!={'status','note','evidence_refs'}or row['status']not in ('pending','pass','fail'):raise ValueError('evidence_invalid_review_checks')
                text(row['note'],2000,True)
                if type(row['evidence_refs'])is not list or len(row['evidence_refs'])>30 or any(x not in refs for x in row['evidence_refs']):raise ValueError('evidence_reference_outside_scope')
                if row['status']=='pass'and not row['evidence_refs']:raise ValueError('evidence_reference_required')
            research = research_evidence(d)
            ready=self.readiness(d,research=research)
            if payload['decision']=='trial':
                if not ready['trial_prerequisites_met'] or any(r['status']!='pass' for r in checks.values()):
                    raise ValueError('evidence_trial_not_ready')
                if not research_refs_match(checks, research):
                    raise ValueError('evidence_research_reference_required')
            r={'id':'sel_'+uuid.uuid4().hex,'case_id':case_id,'decision':payload['decision'],'reason':reason,'checks':checks,'actor':actor,'at':datetime.now(timezone.utc).isoformat(),'dossier_sha256':expected_dossier_sha256,
                'snapshot':d['_context'],'decision_basis':self._decision_basis(workspace,d,checks,competitors=research[1]),
                'readiness':ready,'request_sha256':request_sha,'external_execution_allowed':False,'independently_verified':False}
            r['sha256']=digest(canonical(r))
            db.execute('INSERT INTO product_evidence_reviews VALUES(?,?,?,?)',(case_id,r['id'],key,canonical(r)))
            return {'review':{**r,'current':True},'reused':False,'external_execution_allowed':False}

    def invoke(self,name,args):
        operation=name.removeprefix('commerce_product_evidence_')
        if operation.startswith('sourcing_'):return {'channels':self.sourcing.channels,'search':self.sourcing.search,'preview':self.sourcing.preview,'history':self.sourcing.history}[operation.removeprefix('sourcing_')](**args)
        if operation.startswith(('image','upload')):return self.media.invoke(operation,args)
        return {'get':self.get,'operation_get':self.operation_get,'source_get':self.source_get,'origin_open':self.origin_open,'source_save':self.source_save,'proposal_save':self.proposal_save,'review_save':self.review_save,'decision_export':self.decision_export}[operation](**args)
