"""A selected product view over existing artifacts, forms, tasks and local drafts.

No parallel task ledger, scheduler, platform transport or model-owned permissions.
"""
from copy import deepcopy
import json
import math
import re
from operations_analysis import UNIT_FIELDS, RATES, unit_economics
from research import canonical, digest
from product_source_scope import is_ozon_catalog_fact, OZON_CATALOG_STORE
from workflow_plan import validate_plan, preserve_graph

FORMS = ('plan', 'cost', 'content', 'view')


def definitions(schema, string):
    selected = {'case_id': string}
    guarded = {**selected, 'expected_source_sha256': string,
               'expected_revision': {'type': 'integer', 'minimum': 0}}
    return [
        ('commerce_workspace_delivery_get','读取同一商品的交付清单，可附带历史索引或原待查请求；不发布或批准平台操作',schema({**selected,'include_history':{'type':'boolean'},'include_pending':{'type':'boolean'}},['case_id'])),
        ('commerce_workspace_delivery_operation_get','按商品与原请求编号查询交付审阅回执；不保存或重发',schema({**selected,'idempotency_key':string},['case_id','idempotency_key'])),
        ('commerce_workspace_delivery_operation_close','确认原回执已读回，或明确放弃仍未保存的原请求；已保存的审阅保留',schema({**selected,'idempotency_key':string,'resolution':{'type':'string','enum':['acknowledge','discard_unsaved']}},['case_id','idempotency_key','resolution'])),
        ('commerce_workspace_delivery_record','按产物版本保存本地交付清单或审阅，可保留原请求供重启恢复；不批准平台操作',schema({**selected,'expected_package_sha256':string,'expected_source_sha256':string,'expected_review_sha256':{'type':'string'},'checks':{'type':'object'},'decision':{'type':'string','enum':['save','reviewed','rejected']},'confirmed':{'type':'boolean'},'idempotency_key':string,'recoverable':{'type':'boolean'}},['case_id','expected_package_sha256','expected_source_sha256','expected_review_sha256','checks','decision','confirmed','idempotency_key'])),
        ('commerce_workspace_delivery_export','导出当前私有交付清单，或按原审阅 ID 和摘要导出历史依据；不上传或发布',schema({**selected,'expected_package_sha256':string,'review_id':string,'expected_review_sha256':string},['case_id','expected_package_sha256'])),
        ('commerce_workspace_quotes','读取当前工作项报价、版本与缺项；不选择报价或采购',schema(selected,['case_id'])),
        ('commerce_workspace_quote_compare','按需求件数、MOQ与整包比较报价货款，保留原币和经核汇率；不选供应商或采购',schema({**selected,'quantity':{'type':'integer','minimum':1,'maximum':10**9}},['case_id','quantity'])),
        ('commerce_workspace_quote_save','按对象来源和报价修订保存操作者提供的报价；允许不完整资料，不创建采购',schema({**guarded,'quote_id':string,'payload':{'type':'object'},'idempotency_key':string},[*guarded,'quote_id','payload','idempotency_key'])),
        ('commerce_workspace_quote_select','明确选用当前报价和适用的折算依据，交接本地采购成本；不采购、不改库存',schema({**selected,'quote_id':string,'expected_quote_sha256':string,'expected_source_sha256':string,'quantity':{'type':'integer','minimum':1,'maximum':10**9},'expected_comparison_sha256':{'type':'string','pattern':'^[a-f0-9]{64}$'},'idempotency_key':string},['case_id','quote_id','expected_quote_sha256','expected_source_sha256','idempotency_key'])),
        ('commerce_workspace_list', '读取当前连接下的商品工作项，可附店铺引用；不创建任务或读取店铺', schema({'include_store_ref': {'type': 'boolean'}})),
        ('commerce_workspace_get', '读取商品当前工作项及可选研究任务的只读历史产物；不改商品创建归属或标记事实已核实', schema({**selected, 'research_task_id': string}, ['case_id'])),
        ('commerce_workspace_save', '按来源版本与草稿修订保存商品目标、测算输入或内容编辑；不自动执行模型或任务', schema({**guarded, 'form': {'type': 'string', 'enum': list(FORMS)}, 'payload': {'type': 'object'}}, [*guarded, 'form', 'payload'])),
        ('commerce_workspace_calculate', '使用已保存同币种参数测算并交接到原商品工作项；来源变化拒绝，不创建采购或平台动作', schema(guarded, list(guarded))),
        ('commerce_workspace_submit_content', '按当前商品来源版本与已保存修订生成本地待审阅版本；不接受未保存字段，不提交平台', schema(guarded, list(guarded))),
        ('commerce_workspace_currency', '明确当前商品工作项的金额币种；按来源版本校验，不换汇或改价', schema({**selected, 'currency': {'type': 'string', 'pattern': '^[A-Z]{3}$'}, 'expected_source_sha256': string}, ['case_id', 'currency', 'expected_source_sha256'])),
    ]


class ProductWorkspace:
    def __init__(self, service):
        self.service = service
        self.core = service.core
        self.org = service.organization
        from supply_quotes import SupplyQuotes
        self.supply = SupplyQuotes(self)
        from delivery_review import DeliveryReview
        self.delivery = DeliveryReview(self)

    def label(self,case,*,facts=None):
        scope=case['scope']
        if not scope.get('label') and scope.get('platform')=='ozon' and scope.get('origin')!='research_candidate_not_inventory':
            for source in self.facts(case) if facts is None else facts:
                doc=self.service.business.source(source['id'],source['version'])
                if doc['fresh'] and is_ozon_catalog_fact(doc['document'],case['id']):
                    title=next((r['value']for r in doc['document']['records']if r['key']=='title'),None)
                    if isinstance(title,str)and title.strip():return title
        return case['scope'].get('label') or case['scope'].get('sku') or '未命名商品'

    def listing(self, include_store_ref=False):
        if type(include_store_ref) is not bool:
            raise ValueError('workspace_invalid_store_projection')
        cases=self.org.cases()
        facts=self.facts_by_case(c for c in cases if not c['scope'].get('label'))
        items=[{'id': c['id'], 'name': self.label(c,facts=facts.get(c['id'],[])), 'platform': c['scope'].get('platform'),
                           'market': c['scope'].get('market'), 'candidate': c['scope'].get('origin') == 'research_candidate_not_inventory',
                           'synthetic': c['scope'].get('synthetic') is True} for c in cases]
        if include_store_ref and items:
            with self.core.db() as db:
                connections=dict(db.execute("SELECT id,connection FROM org_cases WHERE connection<>''"))
            for item in items:
                anchor=connections.get(item['id'])
                item['store_ref']=OZON_CATALOG_STORE if anchor and item['platform']=='ozon' and item['market']=='RU' else anchor
        return {'items': items, 'external_execution_allowed': False}

    def facts_by_case(self,cases):
        keys={c['id']:(c['scope'].get('synthetic') is True,c['scope'].get('platform'),c['id']) for c in cases}
        if not keys:return {}
        facts=self.service.business.product_fact_summaries(keys.values())
        return {case_id:facts[key] for case_id,key in keys.items()}

    def facts(self, case):
        return self.facts_by_case([case])[case['id']]

    def sources(self, case_id, *, _fact_sources=None):
        case = self.org.case(case_id)
        artifacts = {kind: self.org.artifact(case_id, kind) for kind in ('research', 'supply', 'economics', 'images')}
        facts = self.facts(case) if _fact_sources is None else _fact_sources
        identity_registry = getattr(self.service, 'product_identity', None)
        identity_mapping = identity_registry.for_case(case_id) if identity_registry is not None else None
        source = {'case': case, 'artifacts': {k: {'id': v['id'], 'sha256': v['sha256'], 'intact': v['intact']}
                                            if v else None for k, v in artifacts.items()},
                  'facts': [{k: s[k] for k in ('id', 'version', 'sha256')} for s in facts],
                  'identity_mapping': identity_mapping}
        quotes=self.supply.heads(case_id)
        if quotes:source['quote_heads']=quotes
        supply = artifacts['supply']
        if supply and supply['payload'].get('quote_ref'):
            decision = self.supply.decision(case_id, supply['id'])
            if decision and decision.get('fx_reference'):
                from supply_quotes import selection_issues
                source['quote_fx'] = {'reference':decision['fx_reference'],
                                      'current':not selection_issues(self.org, case, supply)}
        return case, artifacts, facts, digest(canonical(source))

    @staticmethod
    def form_scope(case_id, form):
        if form not in FORMS:
            raise ValueError('workspace_invalid_form')
        return {'module': 'product_workspace', 'form': form, 'case_id': case_id}

    def checkpoint(self, case_id, form, source):
        saved = self.service.form_drafts.get(self.form_scope(case_id, form))
        envelope = saved['payload'] or {}
        return {**saved, 'payload': envelope.get('data'),
                'source_sha256': envelope.get('source_sha256'),
                'stale': bool(envelope and envelope.get('source_sha256') != source)}

    def get(self, case_id, research_task_id=None):
        case, artifacts, facts, source = self.sources(case_id)
        identity_registry = getattr(self.service, 'product_identity', None)
        identity_mapping = identity_registry.for_case(case_id) if identity_registry is not None else None
        board = self.org.board(case_id)
        forms = {f: self.checkpoint(case_id, f, source) for f in FORMS}
        saved = forms['cost']
        economics = artifacts['economics']
        committed_inputs = economics['payload'] if economics else {}
        inputs = saved['payload'].get('input', {}) if saved['payload'] else committed_inputs
        from supply_quotes import selection_issues
        quote_stale=bool(selection_issues(self.org,case,artifacts['supply']))
        calculation = unit_economics(inputs) if not saved['stale'] and not quote_stale and (not economics or economics['intact']) else unit_economics({})
        calculation['stale'] = saved['stale'] or quote_stale
        # The draft can preview a contribution before "保存并测算" hands it to S2.
        cost_handoff_current = bool(economics and economics['intact']
                                    and calculation['status'] == 'CALCULATED'
                                    and inputs == committed_inputs)
        tasks = []
        with self.core.db() as db:
            for row in db.execute('SELECT * FROM tasks ORDER BY rowid DESC'):
                payload = json.loads(row[2]); scope = payload.get('input', {})
                nested=scope.get('scope') if isinstance(scope.get('scope'),dict) else {}
                task_case=scope.get('organization_case') or nested.get('case_id')
                if task_case == case_id:
                    tasks.append(self.core.present(row))
                if len(tasks) >= 100:
                    break
        sources = [self.service.business.source(s['id'],s['version']) for s in facts]
        content = self.content_for_case(case)
        from research_workspace import views
        study = views(self.core, case, (artifacts['research'] or {}).get('id'), research_task_id)
        result = {'schema': 'commerce-product-workspace-v1', 'case': case, 'name': self.label(case,facts=facts),
                'identity_mapping': identity_mapping,
                'source_sha256': source, 'artifacts': artifacts, 'forms': forms,
                'stages': board['stages'], 'calculation': calculation,
                'cost_handoff_current': cost_handoff_current, 'tasks': tasks,
                'content_sources': sources, 'content_drafts': content, 'supply_quotes':self.supply.listing(case_id),
                'read_scope': 'selected_case_only', 'facts_independently_verified': False,
                'external_execution_allowed': False, **study}
        if artifacts['supply']:
            decision=self.supply.decision(case_id,artifacts['supply']['id'])
            if decision is not None:result['supply_decision']=decision
        if hasattr(self.service,'catalog'):
            result['product_card']=self.service.catalog._identity_projection(case,self.service.catalog._catalog_context())
        result['delivery_review']=self.delivery.from_snapshot(result)
        return result

    def content_for_case(self,case):
        return self.service.business.drafts(case['scope'].get('synthetic') is True,kind='listing',
                                            scope={'platform':case['scope'].get('platform'),'subject_ref':case['id']})

    def validate_form(self, case_id, form, payload):
        if not isinstance(payload, dict):
            raise ValueError('workspace_invalid_form')
        if form == 'view':
            if set(payload) != {'tab'} or payload['tab'] not in ('overview', 'evidence', 'research', 'cost', 'content', 'review', 'tasks', 'media'):
                raise ValueError('workspace_invalid_view')
        elif form == 'plan':
            tasks = {t['id'] for t in self.get(case_id)['tasks']}
            validate_plan(payload, tasks)
        elif form == 'cost':
            if set(payload) != {'input'} or not isinstance(payload['input'], dict) or set(payload['input']) - set(UNIT_FIELDS):
                raise ValueError('workspace_invalid_cost')
            for k, value in payload['input'].items():
                if k == 'currency':
                    if not isinstance(value, str) or not re.fullmatch('[A-Z]{3}', value):
                        raise ValueError('invalid_currency')
                elif type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= (1 if k in RATES else 10**12) or (k == 'price' and value <= 0):
                    raise ValueError('invalid_' + k)
        elif form == 'content':
            if set(payload) - {'source_id', 'fields', 'draft_id'} or not isinstance(payload.get('fields', {}), dict):
                raise ValueError('workspace_invalid_content')
            if set(payload.get('fields', {})) - {'sku', 'title', 'description', 'category_id', 'price', 'currency', 'quantity', 'image_refs'}:
                raise ValueError('workspace_invalid_content')
            source_id = payload.get('source_id')
            if source_id and source_id not in {s['id'] for s in self.facts(self.org.case(case_id))}:
                raise ValueError('workspace_source_outside_scope')
            if payload.get('draft_id'):
                draft = self.service.business.get(payload['draft_id'])
                if draft['draft']['scope']['subject_ref'] != case_id or draft['draft']['kind'] != 'listing':
                    raise ValueError('workspace_draft_outside_scope')

    def guard(self, case_id, expected_source_sha256):
        case, artifacts, facts, source = self.sources(case_id)
        if source != expected_source_sha256:
            raise ValueError('workspace_source_changed')
        if any(a and not a['intact'] for a in artifacts.values()):
            raise ValueError('workspace_artifact_changed')
        return case

    def save(self, case_id, form, payload, expected_revision, expected_source_sha256, *, _reuse=False):
        self.form_scope(case_id, form)
        with self.core.atomic(reuse=_reuse):
            self.guard(case_id, expected_source_sha256)
            if form == 'plan':
                previous=self.checkpoint(case_id,form,expected_source_sha256)
                payload = preserve_graph(payload, previous['payload'])
            self.validate_form(case_id, form, payload)
            result = self.service.form_drafts.save(self.form_scope(case_id, form),
                      {'source_sha256': expected_source_sha256, 'data': deepcopy(payload)}, expected_revision)
            if form=='plan':
                from workflow_plan import normalized
                if previous['revision']and previous['payload']:
                    self.org._store(case_id,'workflow_plan_version',{'revision':previous['revision'],'source_sha256':previous['source_sha256'],
                        'payload':normalized(previous['payload'])},'workflow-plan-version:'+str(previous['revision']))
                self.org._store(case_id,'workflow_plan_version',{'revision':result['revision'],'source_sha256':expected_source_sha256,
                    'payload':normalized(payload)},'workflow-plan-version:'+str(result['revision']))
            self.org.case(case_id)  # Reject a connection revoked during the write.
        return {**result, 'payload': payload, 'source_sha256': expected_source_sha256}

    def calculate(self, case_id, expected_revision, expected_source_sha256, *, _reuse=False):
        with self.core.atomic(reuse=_reuse):
            case = self.guard(case_id, expected_source_sha256)
            from supply_quotes import selection_issues
            if selection_issues(self.org,case,self.org.artifact(case_id,'supply')):raise ValueError('workspace_quote_not_ready')
            saved = self.checkpoint(case_id, 'cost', expected_source_sha256)
            if saved['revision'] != expected_revision:
                raise ValueError('form_draft_conflict')
            if not saved['payload'] or saved['stale']:
                raise ValueError('workspace_cost_checkpoint_required')
            inputs = saved['payload']['input']
            if not case['currency'] or inputs.get('currency') != case['currency']:
                raise ValueError('workspace_currency_required')
            result = unit_economics(inputs)
            if result['status'] != 'CALCULATED':
                return result
            context = self.org.exchange.context(case_id)
            result = self.org.exchange.produce(context, 'commerce_unit_economics', {'input': inputs})
            if result['artifact_handoff']['status'] != 'saved':
                raise ValueError('workspace_handoff_held')
            current = self.sources(case_id)[3]
            self.service.form_drafts.save(self.form_scope(case_id, 'cost'), {'source_sha256': current, 'data': saved['payload']}, expected_revision)
            self.org.case(case_id)
            return result

    def currency(self, case_id, currency, expected_source_sha256):
        with self.core.atomic():
            self.guard(case_id, expected_source_sha256)
            return self.org.set_currency(case_id, currency)

    def submit_content(self, case_id, expected_revision, expected_source_sha256):
        with self.core.atomic():
            case = self.guard(case_id, expected_source_sha256)
            saved = self.checkpoint(case_id, 'content', expected_source_sha256)
            if saved['revision'] != expected_revision:
                raise ValueError('form_draft_conflict')
            if not saved['payload'] or saved['stale']:
                raise ValueError('workspace_content_checkpoint_required')
            payload = saved['payload']
            self.validate_form(case_id, 'content', payload)
            source_id = payload.get('source_id')
            if source_id not in {s['id'] for s in self.facts(case)}:
                raise ValueError('workspace_source_outside_scope')
            # A retry must select the same parent as the saved editing revision,
            # not the version that the first submission just created.
            parents = [d for d in self.get(case_id)['content_drafts'] if d['created_at'] < saved['saved_at']]
            key = 'workspace-content:' + digest(canonical([case_id, expected_source_sha256, expected_revision]))
            citations = {k: {'source_id': source_id, 'key': k} for k in payload['fields']}
            source = self.service.business.source(source_id)
            physical_keys = {r['key'] for r in source['document']['records']}
            if 'description' in payload['fields'] and 'description' not in physical_keys:
                from business_workflows.store import citation_fact, MISSING_FACT
                if citation_fact('listing', 'description', source, 'attributes.4191') is not MISSING_FACT:
                    citations['description']['key'] = 'attributes.4191'
                    # Preserve prior immutable drafts made by the old citation
                    # contract; a repeated fixed submission has its own stable ID.
                    key = 'workspace-content-physical-v1:' + digest(canonical([case_id, expected_source_sha256, expected_revision]))
            result = self.service.business.draft('listing', [source_id],
                {'fields': payload['fields'], 'citations': citations},
                key, parents[0]['id'] if parents else None)
            self.org.case(case_id)
            return result

    def invoke(self, name, args):
        if name.startswith('commerce_workspace_delivery_'):
            return {'get':self.delivery.get,'record':self.delivery.record,'export':self.delivery.export,
                    'operation_get':self.delivery.operation_get,'operation_close':self.delivery.operation_close}[name.removeprefix('commerce_workspace_delivery_')](**args)
        if name in ('commerce_workspace_quotes','commerce_workspace_quote_compare','commerce_workspace_quote_save','commerce_workspace_quote_select'):
            return {'commerce_workspace_quotes':self.supply.listing,'commerce_workspace_quote_compare':self.supply.compare,'commerce_workspace_quote_save':self.supply.save,'commerce_workspace_quote_select':self.supply.select}[name](**args)
        return {'list': self.listing, 'get': self.get, 'save': self.save, 'calculate': self.calculate, 'currency': self.currency, 'submit_content': self.submit_content}[name.removeprefix('commerce_workspace_')](**args)
