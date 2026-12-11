"""Frozen local applications and exact external readback on original ledgers.

This module has no marketplace submission/approval authority. A user-supplied
external task reference is evidence to check, never proof this app submitted it.
"""
import copy
from datetime import datetime,timezone
import json
import re
import threading
import uuid
from research import canonical,digest
import ozon_reader
import listing_trial_handoff
from listing_release_reads import IMPORT_PATH,PRODUCT_PATH,identifier,import_projection,product_projection

FROZEN=('schema','target','payload','source_sha256','saved_source_sha256','revision','checks',
        'delivery_package_sha256','delivery_status','delivery_review_reference','invalid_source_fields','platform_schema','owner_review')
_HANDOFF_UNREAD = object()
READ_RESULT_EVENTS = frozenset(('read_completed', 'read_failed', 'read_superseded'))
HISTORY_PAGE_SIZE = 20
TRIAL_DECISION_EXPORT = 'commerce_listing_release_trial_decision'
READ_ONLY = frozenset({TRIAL_DECISION_EXPORT})


def definitions(schema,string):
    target={'case_id':string,'platform':string,'store_ref':{'type':'string','maxLength':100},'market':{'type':'string','maxLength':2}}
    event={'request_id':string,'expected_event_sha256':{'type':'string','maxLength':64},'idempotency_key':string}
    confirm={'confirmed':{'type':'boolean'},'note':{'type':'string','maxLength':2000}}
    return [
        ('commerce_listing_release_get','只读版本固定的本地发布申请、审阅和回读；可按申请内事件编号翻阅历史',schema({**target,'request_id':string,'history_before_event_id':string},list(target))),
        ('commerce_listing_release_create','将准确方案保存为本地发布申请；可按摘要附上试销决定，不排队提交',schema({**target,**confirm,'expected_preview_sha256':string,'expected_trial_handoff_sha256':string,'idempotency_key':string},[*target,*confirm,'expected_preview_sha256','idempotency_key'])),
        ('commerce_listing_release_review','记录申请已阅、退回或撤回本地申请；不批准合规，不取消平台任务',schema({**event,**confirm,'decision':{'type':'string','enum':['acknowledged','needs_changes','withdrawn']}},[*event,*confirm,'decision'])),
        ('commerce_listing_release_bind','明确记录由用户另行提交的Ozon任务引用，等待接口核对；不证明已提交或获得本系统批准',schema({**event,'task_id':{'type':'string','maxLength':19},'source_ref':{'type':'string','maxLength':1000},'confirmed':{'type':'boolean'}},[*event,'task_id','source_ref','confirmed'])),
        ('commerce_listing_release_refresh','明确读取绑定外部任务及准确商品ID；不重放提交，导入受理不等于发布成功',schema(event,list(event))),
        ('commerce_listing_release_export','导出当前申请审阅包，或按 receipt_event_id 和原摘要导出只读历史回执 JSON',schema({'request_id':string,'expected_event_sha256':{'type':'string','maxLength':64},'receipt_event_id':string,'format':{'type':'string','enum':['json','html']}},['request_id','expected_event_sha256'])),
        (TRIAL_DECISION_EXPORT,'按原申请编号和摘要读取附带的试销决定单。新申请读固定文件，旧申请按原评审回查。',schema({'request_id':string,'expected_request_sha256':{'type':'string','maxLength':64}},['request_id','expected_request_sha256'])),
        ('commerce_listing_release_image','只读获取准确申请固定链接的产品图片预览；公开HTTPS、不携带店铺凭据，不采用最新候选替代旧版本',schema({'request_id':string,'expected_request_sha256':string,'index':{'type':'integer','minimum':0,'maximum':19}},['request_id','expected_request_sha256','index'])),
    ]


def clean_note(value,limit=2000):
    if not isinstance(value,str)or not value.strip()or len(value)>limit:raise ValueError('listing_release_note_required')
    return value.strip()


class ListingReleases:
    def __init__(self,service):
        self.service=service;self.core=service.core;self.org=service.organization;self.live=service.live
        self.reader=ozon_reader.post;self.lock=threading.Lock();self.stopping=threading.Event();self.current=None;self.thread=None
        with self.core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS listing_trial_decision_files '
                       '(request_id TEXT PRIMARY KEY, content TEXT NOT NULL)')

    def invoke(self,name,args):
        return {'commerce_listing_release_get':self.get,'commerce_listing_release_create':self.create,
            'commerce_listing_release_review':self.review,'commerce_listing_release_bind':self.bind,
            'commerce_listing_release_refresh':self.refresh,'commerce_listing_release_export':self.export,'commerce_listing_release_image':self.image,
            TRIAL_DECISION_EXPORT:self.trial_decision}[name](**args)

    @staticmethod
    def kind(target):return 'listing_release_'+digest(canonical(target))[:24]
    @staticmethod
    def event_kind(rid):return 'listing_release_event_'+rid
    @staticmethod
    def key(action,key):
        if not isinstance(key,str)or not 1<=len(key)<=160:raise ValueError('invalid_idempotency_key')
        return action+':'+digest(key)

    def binding(self,target,synthetic):
        if synthetic:return 'synthetic-listing-release'
        if target['platform']=='ozon'and target['store_ref']=='ozon-live'and target['market']=='RU':
            return self.service.listing_schema.connection(self.live.config())
        return None

    @staticmethod
    def intact(row):
        if not row:return None
        data=json.loads(row[1])
        if digest(canonical(data))!=row[2]:raise ValueError('listing_release_integrity_failed')
        return dict(id=row[0],data=data,sha256=row[2],created_at=row[3])

    def request(self,rid):
        if not isinstance(rid,str)or not re.fullmatch('[a-f0-9]{32}',rid):raise ValueError('listing_release_not_found')
        with self.core.db()as db:row=db.execute('SELECT id,payload,sha,created,kind,case_id FROM org_artifacts WHERE id=?',(rid,)).fetchone()
        if not row:raise ValueError('listing_release_not_found')
        r=self.intact(row[:4]);d=r['data']
        if d.get('schema')!='listing-release-request-v1'or row[4]!=self.kind(d['target'])or row[5]!=d['target']['case_id']:raise ValueError('listing_release_scope_mismatch')
        self.org.case(row[5])
        if digest(canonical(d['frozen']))!=d['preview_sha256']:raise ValueError('listing_release_integrity_failed')
        return r

    def head(self,r):
        with self.core.db()as db:row=db.execute('SELECT id,payload,sha,created FROM org_artifacts WHERE case_id=?AND kind=?ORDER BY created DESC,id DESC LIMIT 1',(r['data']['target']['case_id'],self.event_kind(r['id']))).fetchone()
        return self.checked_event(r,row)

    def checked_event(self,r,row):
        event=self.intact(row)
        if event:
            data=event['data']
            if (data.get('schema')!='listing-release-event-v1'or data.get('request_id')!=r['id']
                    or data.get('request_sha256')!=r['sha256']):
                raise ValueError('listing_release_integrity_failed')
        return event

    def event(self,r,event_id):
        if not isinstance(event_id,str)or not re.fullmatch('[a-f0-9]{32}',event_id):
            raise ValueError('listing_release_event_not_found')
        with self.core.db()as db:
            row=db.execute('SELECT id,payload,sha,created FROM org_artifacts WHERE id=? AND case_id=? AND kind=?',
                           (event_id,r['data']['target']['case_id'],self.event_kind(r['id']))).fetchone()
        if not row:
            raise ValueError('listing_release_event_not_found')
        return self.checked_event(r,row)

    def completed_readback(self, request, state):
        """Find the original capture even when a later review is the current head."""
        read = state['read']
        with self.core.db() as db:
            row = db.execute('SELECT id,payload,sha,created FROM org_artifacts WHERE case_id=? AND kind=? AND idem=?',
                             (request['data']['target']['case_id'], self.event_kind(request['id']),
                              self.key('result', read['id']))).fetchone()
        event = self.checked_event(request, row)
        if (not event or event['data']['action'] != 'read_completed'
                or event['data']['state']['read'] != read
                or event['data']['state']['observation'] != state['observation']):
            raise ValueError('listing_release_integrity_failed')
        return event

    def history(self,r,before_event_id=None):
        args=(r['data']['target']['case_id'],self.event_kind(r['id']))
        earlier=''
        if before_event_id is not None:
            anchor=self.event(r,before_event_id)
            earlier=' AND (created,id)<(?,?)'
            args+= (anchor['created_at'],anchor['id'])
        with self.core.db()as db:
            rows=db.execute(
                'SELECT id,payload,sha,created FROM org_artifacts WHERE case_id=? AND kind=?'
                +earlier+' ORDER BY created DESC,id DESC LIMIT ?',(*args,HISTORY_PAGE_SIZE+1)).fetchall()
        records=[]
        for row in rows[:HISTORY_PAGE_SIZE]:
            event=self.checked_event(r,row);data=event['data']
            records.append(dict(id=event['id'],sha256=event['sha256'],at=event['created_at'],action=data['action'],
                                decision=data['state']['decision'],note=data['state']['note'],detail=data['detail']))
        cursor=records[-1]['id'] if len(rows)>HISTORY_PAGE_SIZE else None
        return records,cursor

    @staticmethod
    def state(head):return copy.deepcopy(head['data']['state'])if head else dict(decision='pending',note='',external=None,observation=None,read={'status':'not_requested','error':None})

    def duplicate(self,case,kind,key,request_sha):
        with self.core.db()as db:row=db.execute('SELECT id,payload,sha,created FROM org_artifacts WHERE case_id=?AND kind=?AND idem=?',(case,kind,key)).fetchone()
        old=self.intact(row)
        if old and old['data']['request_sha256']!=request_sha:raise ValueError('listing_release_idempotency_conflict')
        return old

    @staticmethod
    def receipt(value,rid):return dict(id=value['id'],sha256=value['sha256'],request_id=rid,external_operations_executed=False)

    def create(self,case_id,platform,store_ref,market,expected_preview_sha256,note,confirmed,idempotency_key,
               expected_trial_handoff_sha256=None):
        if confirmed is not True:raise ValueError('listing_release_confirmation_required')
        text=clean_note(note);target,_=self.service.listings.scope(case_id,platform,store_ref,market)
        kind=self.kind(target);key=self.key('create',idempotency_key)
        operation=[target,expected_preview_sha256,text,confirmed]
        if expected_trial_handoff_sha256 is not None:
            operation.append(expected_trial_handoff_sha256)
        sig=digest(canonical(operation))
        with self.live.config_lock,self.core.atomic() as db:
            old=self.duplicate(case_id,kind,key,sig)
            if old:return self.receipt(old,old['id'])
            plan=self.service.listings.get(**target)
            if plan['preview_sha256']!=expected_preview_sha256:raise ValueError('listing_release_preview_changed')
            if not plan['revision']:raise ValueError('listing_save_required')
            if plan['stale']:raise ValueError('workspace_source_changed')
            self.service.product_workspace.guard(case_id,plan['source_sha256'])
            frozen={k:plan[k]for k in FROZEN if k in plan}
            d=dict(schema='listing-release-request-v1',target=target,preview_sha256=plan['preview_sha256'],frozen=frozen,note=text,
                synthetic=plan['synthetic'],connection_binding=self.binding(target,plan['synthetic']),request_sha256=sig,
                authority='local_request_only_no_marketplace_submission')
            if listing_trial_handoff.required(self.service,target):
                d['trial_handoff_required']=True
            if expected_trial_handoff_sha256 is not None:
                resolved=listing_trial_handoff.resolve(self.service,plan)
                if not resolved or resolved[0]['sha256']!=expected_trial_handoff_sha256:
                    raise ValueError('listing_release_trial_handoff_changed')
                handoff,decision_file=resolved
                d['trial_handoff']=handoff
                d['trial_decision_archive']={key:decision_file[key] for key in ('filename','sha256')}
            result=self.org._store(case_id,kind,d,key)
            if expected_trial_handoff_sha256 is not None:
                db.execute('INSERT INTO listing_trial_decision_files VALUES (?,?)',
                           (result['id'],decision_file['content']))
            return {**result,'request_id':result['id']}

    def _write(self,r,h,state,action,key,sig,detail=None):
        d=dict(schema='listing-release-event-v1',request_id=r['id'],request_sha256=r['sha256'],previous_event_sha256=h['sha256']if h else'',
            action=action,state=state,operation_sha256=sig,detail=detail or{})
        return self.org._store(r['data']['target']['case_id'],self.event_kind(r['id']),d,key,_expected_head=h['id']if h else None)

    def event_duplicate(self,r,key,sig):
        with self.core.db()as db:row=db.execute('SELECT id,payload,sha,created FROM org_artifacts WHERE case_id=?AND kind=?AND idem=?',(r['data']['target']['case_id'],self.event_kind(r['id']),key)).fetchone()
        old=self.intact(row)
        if old and old['data']['operation_sha256']!=sig:raise ValueError('listing_release_idempotency_conflict')
        return old

    @staticmethod
    def cas(h,expected):
        if not isinstance(expected,str)or(h['sha256']if h else'')!=expected:raise ValueError('listing_release_conflict')

    def review(self,request_id,expected_event_sha256,decision,note,confirmed,idempotency_key):
        if confirmed is not True or decision not in ('acknowledged','needs_changes','withdrawn'):raise ValueError('listing_release_confirmation_required')
        text=clean_note(note);key=self.key('review',idempotency_key);sig=digest(canonical([request_id,expected_event_sha256,decision,text,confirmed]))
        with self.live.config_lock,self.core.atomic():
            r=self.request(request_id);old=self.event_duplicate(r,key,sig)
            if old:return self.receipt(old,request_id)
            h=self.head(r);self.cas(h,expected_event_sha256);s=self.state(h)
            if s['decision']=='withdrawn':raise ValueError('listing_release_withdrawn')
            if decision=='acknowledged':
                current=self.service.listings.get(**r['data']['target'])
                if current['preview_sha256']!=r['data']['preview_sha256']:raise ValueError('listing_release_request_outdated')
                if r['data'].get('trial_handoff') and not self.trial_handoff_matches(
                        r['data'],listing_trial_handoff.current(self.service,current)):
                    raise ValueError('listing_release_trial_handoff_changed')
            s.update(decision=decision,note=text)
            return {**self._write(r,h,s,'review',key,sig),'request_id':request_id}

    def bind(self,request_id,expected_event_sha256,task_id,source_ref,confirmed,idempotency_key):
        if confirmed is not True:raise ValueError('listing_release_confirmation_required')
        if not isinstance(task_id,str):raise ValueError('listing_release_invalid_identifier')
        task_id=identifier(task_id);source=clean_note(source_ref,1000);key=self.key('bind',idempotency_key)
        sig=digest(canonical([request_id,expected_event_sha256,task_id,source,confirmed]))
        with self.live.config_lock,self.core.atomic()as db:
            r=self.request(request_id);d=r['data'];t=d['target'];old=self.event_duplicate(r,key,sig)
            if old:return self.receipt(old,request_id)
            if t['platform']!='ozon'or t['store_ref']!='ozon-live'or t['market']!='RU':raise ValueError('listing_release_readback_not_supported')
            if self.binding(t,d['synthetic'])!=d['connection_binding']:self.read_credentials(r)
            sku=d['frozen']['payload']['fields']['sku']
            if not sku:raise ValueError('listing_release_sku_required')
            prior=db.execute("SELECT payload FROM org_artifacts WHERE json_extract(payload,'$.action')='bind'AND json_extract(payload,'$.detail.connection_binding')=?AND json_extract(payload,'$.state.external.task_id')=?AND json_extract(payload,'$.detail.sku')=?",(d['connection_binding'],task_id,sku)).fetchall()
            if any(json.loads(row[0])['request_id']!=request_id for row in prior):raise ValueError('listing_release_external_reference_in_use')
            h=self.head(r);self.cas(h,expected_event_sha256);s=self.state(h)
            if self.service.listing_submissions.summary(request_id)and self.service.listing_submissions.summary(request_id)['state'].get('task_id'):raise ValueError('listing_submission_reference_locked')
            if s['decision']=='withdrawn':raise ValueError('listing_release_withdrawn')
            s.update(external=dict(task_id=task_id,source_ref=source),observation=None,read={'status':'not_requested','error':None})
            return {**self._write(r,h,s,'bind',key,sig,dict(connection_binding=d['connection_binding'],sku=sku)),'request_id':request_id}

    def credentials(self,r):
        d=r['data'];t=d['target']
        if d['synthetic']:raise ValueError('listing_release_demo_no_network')
        if t['platform']!='ozon'or t['store_ref']!='ozon-live'or t['market']!='RU':raise ValueError('listing_release_readback_not_supported')
        c=self.live.config()
        if not c.get('ozon_client_id')or not c.get('ozon_api_key'):raise ValueError('configure_ozon_first')
        if self.binding(t,False)!=d['connection_binding']:raise ValueError('listing_release_connection_changed')
        return c

    def read_credentials(self,r):
        try:return self.credentials(r)
        except ValueError as exc:
            if str(exc)!='listing_release_connection_changed':raise
            c=self.live.config();sub=self.service.listing_submissions.summary(r['id'])
            if not sub or not sub['state']['dispatch_started']or sub['store_identity']!=self.service.listing_submissions.store(c)or not c.get('ozon_api_key'):raise
            return c

    def refresh(self,request_id,expected_event_sha256,idempotency_key):
        key=self.key('read',idempotency_key);sig=digest(canonical([request_id,expected_event_sha256]));r=self.request(request_id)
        old=self.event_duplicate(r,key,sig)
        if old:return self.receipt(old,request_id)
        self.read_credentials(r)
        if self.stopping.is_set():raise ValueError('listing_release_stopped')
        if not self.lock.acquire(blocking=False):raise ValueError('listing_release_read_busy')
        launched=False
        try:
            with self.live.config_lock,self.core.atomic():
                r=self.request(request_id);old=self.event_duplicate(r,key,sig)
                if old:return self.receipt(old,request_id)
                c=self.read_credentials(r);h=self.head(r);self.cas(h,expected_event_sha256);s=self.state(h)
                if not s['external']:raise ValueError('listing_release_external_reference_required')
                job=dict(id=uuid.uuid4().hex,request_id=request_id,task_id=s['external']['task_id'])
                s['read']=dict(id=job['id'],status='running',error=None)
                value=self._write(r,h,s,'read_started',key,sig);self.current=job
            self.thread=threading.Thread(target=self.run,args=(r,c,job),daemon=True,name='ozon-release-readback');self.thread.start();launched=True
            return {**value,'request_id':request_id}
        except Exception:self.current=None;raise
        finally:
            if not launched:self.lock.release()

    @staticmethod
    def error(exc):
        code=exc.code if isinstance(exc,ozon_reader.ConnectionIssue)else str(exc)
        allowed={'listing_release_response_schema','listing_release_invalid_identifier','listing_release_connection_changed','listing_release_read_interrupted','ozon_auth_or_permission','ozon_network_error','ozon_rate_limited','ozon_http_error','response_too_large','unexpected_response_schema'}
        return code if code in allowed else'listing_release_read_failed'

    def fetch(self,job,path,body,c,project):
        raw_sha=None;err=None
        try:
            payload,raw_sha=self.reader(path,body,c['ozon_client_id'],c['ozon_api_key'])
            if not isinstance(raw_sha,str)or not re.fullmatch('[a-f0-9]{64}',raw_sha):raise ValueError('listing_release_response_schema')
            result=project(payload)
            return dict(endpoint=path,request_sha256=digest(canonical(body)),response_sha256=raw_sha,projection=result)
        except Exception as exc:err=self.error(exc);raise
        finally:
            with self.core.db()as db:db.execute('INSERT INTO live_http(job,endpoint,request_sha,response_sha,error,at)VALUES(?,?,?,?,?,?)',(job['id'],path,digest(canonical(body)),raw_sha,err,datetime.now(timezone.utc).isoformat()))

    def run(self,r,c,job):
        buffers=[];observation=None;error=None
        try:
            sku=r['data']['frozen']['payload']['fields']['sku']
            self.read_credentials(r)
            if self.service.listing_schema.connection(self.live.config())!=self.service.listing_schema.connection(c):raise ValueError('listing_release_connection_changed')
            source=self.fetch(job,IMPORT_PATH,{'task_id':int(job['task_id'])},c,lambda p:import_projection(p,sku));buffers.append(source)
            imported=source['projection'];observation=dict(status=imported['status'],import_confirmed=False,external_task_id=job['task_id'])
            if imported['status']=='awaiting_product_readback':
                product=imported['record']['product_id']
                self.read_credentials(r)
                if self.service.listing_schema.connection(self.live.config())!=self.service.listing_schema.connection(c):raise ValueError('listing_release_connection_changed')
                source=self.fetch(job,PRODUCT_PATH,{'product_id':[int(product)]},c,lambda p:product_projection(p,sku,product));buffers.append(source)
                record=source['projection']['record'];flags=record['statuses']if record else{}
                observation.update(status=source['projection']['status'],import_confirmed=source['projection']['status']=='product_observed'and flags.get('is_created')is True and flags.get('is_failed')is False)
            if self.stopping.is_set():raise ValueError('listing_release_read_interrupted')
        except Exception as exc:error=self.error(exc)
        try:
            with self.live.config_lock,self.core.atomic()as db:
                r=self.request(r['id']);h=self.head(r);s=self.state(h);now=datetime.now(timezone.utc).isoformat()
                if self.service.listing_schema.connection(self.live.config())!=self.service.listing_schema.connection(c):error='listing_release_connection_changed';buffers=[]
                same=(bool(s['external']and s['external']['task_id']==job['task_id'])
                      and s['read'].get('id')==job['id'] and s['read']['status']=='running')
                evidence=[]
                for data in buffers:
                    data={**data,'scope':dict(request_id=r['id'],task_id=job['task_id'],sku=r['data']['frozen']['payload']['fields']['sku'])}
                    encoded=canonical(data);sha=digest(encoded);snapshot=uuid.uuid4().hex;kind='listing-release:'+digest(canonical(data['scope']))[:32]+':'+('import'if data['endpoint']==IMPORT_PATH else'product')
                    db.execute('INSERT INTO live_snapshots VALUES(?,?,?,?,?,?)',(snapshot,r['data']['connection_binding'],kind,encoded,sha,now))
                    if same:
                        db.execute('INSERT OR REPLACE INTO live_latest VALUES(?,?,?)',(r['data']['connection_binding'],kind,snapshot))
                    evidence.append(dict(snapshot_id=snapshot,sha256=sha,observed_at=now,endpoint=data['endpoint']))
                if same:
                    s['read']=dict(id=job['id'],status='failed'if error else'succeeded',error=error,evidence=evidence)
                    if not error:s['observation']={**observation,'evidence':evidence,'observed_at':now}
                self._write(r,h,s,'read_failed'if error else'read_completed'if same else'read_superseded',self.key('result',job['id']),digest(canonical([job,error,evidence])),dict(capture_for_task=job['task_id'],adopted=same,error=error,evidence=evidence))
        finally:
            self.current=None;self.lock.release()

    def source(self,r,ref):
        with self.core.db()as db:row=db.execute('SELECT connection,payload,sha,observed FROM live_snapshots WHERE id=?',(ref['snapshot_id'],)).fetchone()
        if (not row or row[0]!=r['data']['connection_binding'] or row[2]!=ref['sha256']
                or digest(row[1])!=ref['sha256'] or row[3]!=ref['observed_at']):
            raise ValueError('listing_release_integrity_failed')
        data=json.loads(row[1])
        if (data['scope']['request_id']!=r['id'] or data['scope']['sku']!=r['data']['frozen']['payload']['fields']['sku']
                or data['endpoint']!=ref['endpoint']):
            raise ValueError('listing_release_integrity_failed')
        return data

    @staticmethod
    def trial_handoff_matches(data,current_handoff):
        frozen=data.get('trial_handoff')
        return not frozen or bool(current_handoff and current_handoff['sha256']==frozen['sha256'])

    def public(self,r,plan,current_handoff=_HANDOFF_UNREAD,history_before_event_id=None,trial_required=None):
        d=r['data'];h=self.head(r);s=self.state(h);missing=[x['id']for x in d['frozen']['checks']if x['status']!='prepared']
        if trial_required is None:
            trial_required=listing_trial_handoff.required(self.service,d['target'])
        trial_required=bool(trial_required or d.get('trial_handoff_required'))
        if current_handoff is _HANDOFF_UNREAD:
            current_handoff=listing_trial_handoff.current(self.service,plan) if trial_required or d.get('trial_handoff') else None
        handoff_current=self.trial_handoff_matches(d,current_handoff)
        current=plan['preview_sha256']==d['preview_sha256'] and handoff_current;read=s['read']
        if d.get('trial_handoff') and d['trial_handoff']['issues']:
            missing.append('trial_handoff_review')
        elif trial_required and not d.get('trial_handoff'):
            missing.append('trial_handoff_attachment' if current_handoff else 'trial_handoff_review')
        if read['status']=='running'and(not self.current or self.current['id']!=read['id']):read={**read,'status':'interrupted','error':'listing_release_read_interrupted_no_automatic_retry'}
        observation=s['observation'];differences=[];import_record=None;product_record=None
        fresh=False
        if observation:
            try:fresh=0<=(datetime.now(timezone.utc)-datetime.fromisoformat(observation['observed_at'])).total_seconds()<=1800
            except (ValueError,TypeError):raise ValueError('listing_release_integrity_failed')from None
            for ref in observation['evidence']:
                data=self.source(r,ref)
                if data['scope']['task_id']!=observation['external_task_id']:raise ValueError('listing_release_integrity_failed')
                if data['endpoint']==IMPORT_PATH:import_record=data['projection']['record']
                elif data['endpoint']==PRODUCT_PATH:product_record=data['projection']['record']
            if product_record:
                differences=self.service.listing_reconciliation.differences(d['frozen']['payload']['fields'],{'status':'observed','matches':[product_record]})
        status='withdrawn'if s['decision']=='withdrawn'else'needs_changes'if s['decision']=='needs_changes'else'outdated'if not current else'blocked'if missing else'awaiting_execution_authority'
        history,cursor=self.history(r,history_before_event_id)
        submission=self.service.listing_submissions.summary(r['id'])
        if submission and submission['state']['dispatch_started']and s['decision']!='withdrawn':status=submission['state']['status']
        extra={'system_submission':submission}if submission else{}
        if submission:
            try:self.read_credentials(r);extra['readback_connection_current']=True
            except ValueError:extra['readback_connection_current']=False
        if d.get('trial_handoff'):
            extra.update(trial_handoff=d['trial_handoff'],trial_handoff_current=handoff_current)
            if 'trial_decision_archive' in d:
                extra['trial_decision_archive_sha256']=d['trial_decision_archive']['sha256']
        return dict(**extra,id=r['id'],sha256=r['sha256'],event_sha256=h['sha256']if h else'',created_at=r['created_at'],target=d['target'],frozen=d['frozen'],note=d['note'],trial_handoff_required=trial_required,
            current=current,connection_current=self.binding(d['target'],d['synthetic'])==d['connection_binding'],missing=missing,status=status,decision=s['decision'],review_note=s['note'],
            external=s['external'],read=read,observation=observation,import_record=import_record,product_record=product_record,differences=differences,history=history,synthetic=d['synthetic'],
            history_next_before_event_id=cursor,
            last_observation_fresh=fresh,
            external_execution_allowed=False,platform_submission_verified=False,remote_cancel_performed=False,
            correlation_scope='external_task_offer_id_product_id_and_returned_fields_only_not_proof_of_submitted_frozen_payload')

    def get(self,case_id,platform,store_ref,market,request_id=None,history_before_event_id=None):
        if history_before_event_id is not None and not request_id:
            raise ValueError('listing_release_event_not_found')
        plan=self.service.listings.get(case_id,platform,store_ref,market);target=plan['target']
        with self.core.db()as db:rows=db.execute('SELECT id,payload,sha,created FROM org_artifacts WHERE case_id=?AND kind=?ORDER BY created DESC,id DESC LIMIT 10',(case_id,self.kind(target))).fetchall()
        requests=[self.intact(row)for row in rows];selected=self.request(request_id)if request_id else(requests[0]if requests else None)
        if selected and selected['data']['target']!=target:raise ValueError('listing_release_scope_mismatch')
        handoff=listing_trial_handoff.current(self.service,plan)
        trial_required=listing_trial_handoff.required(self.service,target)
        return dict(target=target,request=self.public(selected,plan,handoff,history_before_event_id,trial_required)if selected else None,trial_handoff=handoff,trial_handoff_required=trial_required,
            requests=[dict(id=r['id'],sha256=r['sha256'],created_at=r['created_at'],revision=r['data']['frozen']['revision'],
                           current=r['data']['preview_sha256']==plan['preview_sha256'] and self.trial_handoff_matches(r['data'],handoff))for r in requests],
            current_preview_sha256=plan['preview_sha256'],export_formats=['json','html'],receipt_event_exports=True,trial_decision_exports=True,
            image_preview_supported=True,submission_supported=True,external_execution_allowed=False)

    def summary(self,target,plan):
        head=self.org.artifact(target['case_id'],self.kind(target))
        if not head:return None
        if not head['intact']:raise ValueError('listing_release_integrity_failed')
        r=self.request(head['id']);s=self.state(self.head(r));current=r['data']['preview_sha256']==plan['preview_sha256']
        if current and r['data'].get('trial_handoff'):
            current=self.trial_handoff_matches(r['data'],listing_trial_handoff.current(self.service,plan))
        read=s['read']['status']
        if read=='running'and(not self.current or self.current['id']!=s['read']['id']):read='interrupted'
        submission=self.service.listing_submissions.summary(r['id'])
        extra={'submission_status':submission['state']['status']}if submission else{}
        return dict(**extra,request_id=r['id'],current=current,decision=s['decision'],read_status=read,observation_status=s['observation']['status']if s['observation']else None,platform_submission_verified=False)

    def image(self,request_id,expected_request_sha256,index):
        from listing_review_media import read
        r=self.request(request_id)
        if r['sha256']!=expected_request_sha256:raise ValueError('listing_review_request_changed')
        return read(self,r,index)

    def trial_decision(self, request_id, expected_request_sha256):
        request = self.request(request_id)
        if request['sha256'] != expected_request_sha256:
            raise ValueError('listing_review_request_changed')
        data = request['data']
        if 'trial_handoff' not in data:
            raise ValueError('listing_release_trial_decision_not_found')
        review = data['trial_handoff']['review']
        archive = data.get('trial_decision_archive')
        if archive is not None:
            with self.core.db() as db:
                file = db.execute('SELECT content FROM listing_trial_decision_files WHERE request_id=?',
                                  (request_id,)).fetchone()
            if not file or digest(file[0]) != archive['sha256']:
                raise ValueError('listing_release_integrity_failed')
            return {**archive, 'content': file[0], 'archive_status': 'frozen',
                    'media_type': 'application/json;charset=utf-8', 'external_execution_allowed': False}
        # Older applications pinned the review but did not store the file.
        decision = self.service.product_evidence.decision_export(review['case_id'], review['id'])
        sheet = json.loads(decision['content'])
        if sheet['basis_status'] != 'frozen' or sheet['review']['sha256'] != review['sha256']:
            raise ValueError('listing_release_integrity_failed')
        return {**decision, 'archive_status': 'historical_reconstruction'}

    def export_receipt(self,r,event_id,expected_sha):
        event=self.event(r,event_id)
        self.cas(event,expected_sha)
        data=event['data']
        if data['action'] not in READ_RESULT_EVENTS:
            raise ValueError('listing_release_receipt_not_found')
        detail=data['detail']
        task=detail['capture_for_task']
        refs=detail['evidence']
        sources=[]
        for ref in refs:
            source=self.source(r,ref)
            if source['scope']['task_id']!=task:
                raise ValueError('listing_release_integrity_failed')
            sources.append({**ref,**source})
        observation=None
        if data['action']=='read_completed':
            observation=data['state']['observation']
            if not observation or observation['external_task_id']!=task or observation['evidence']!=refs:
                raise ValueError('listing_release_integrity_failed')
        package=dict(schema='commerce-private-listing-readback-receipt-v1',request_id=r['id'],request_sha256=r['sha256'],
                     target=r['data']['target'],synthetic=r['data']['synthetic'],sku=r['data']['frozen']['payload']['fields']['sku'],
                     event=dict(id=event['id'],sha256=event['sha256'],at=event['created_at'],action=data['action']),
                     task_id=task,adopted=detail['adopted'],error=detail['error'],observation=observation,sources=sources,
                     contains_private_business_data=True,platform_submission_verified=False,external_execution_allowed=False)
        return dict(filename='listing-readback-'+event_id+'.json',content=json.dumps(package,ensure_ascii=False,indent=2))

    def export(self,request_id,expected_event_sha256,format='json',receipt_event_id=None):
        if format not in ('json','html') or (receipt_event_id is not None and format!='json'):
            raise ValueError('listing_release_invalid_export_format')
        if receipt_event_id is not None:
            return self.export_receipt(self.request(request_id),receipt_event_id,expected_event_sha256)
        with self.live.config_lock,self.core.atomic():
            r=self.request(request_id);h=self.head(r);self.cas(h,expected_event_sha256)
            value=self.get(**r['data']['target'],request_id=request_id)
            package=dict(schema='commerce-private-listing-release-package-v1',request=value['request'],
                contains_private_business_data=True,platform_import_format=False,application_submission=('platform_task_received'if (value['request'].get('external')or{}).get('origin')=='system_explicit_single_submission'else'operator_attested_after_unknown_dispatch'if value['request']['system_submission']['state']['status']=='owner_confirmed'else'dispatch_outcome_unknown')if value['request'].get('system_submission',{}).get('state',{}).get('dispatch_started')else'not_performed_by_this_system',external_execution_allowed=False)
            if format=='html':
                from listing_review_report import render
                from listing_review_media import for_export
                return dict(filename='listing-application-'+request_id+'.html',content=render(package,for_export(self,r)),media_type='text/html')
            return dict(filename='listing-application-'+request_id+'.json',content=json.dumps(package,ensure_ascii=False,indent=2))

    def stop(self):
        self.stopping.set()
        if self.thread:self.thread.join(timeout=1)
