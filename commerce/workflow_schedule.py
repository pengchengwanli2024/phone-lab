"""Opt-in scheduler for ready workflow steps with bounded local operations."""
import json
import threading
import time

from autonomy import OPERATIONS
from research import canonical, digest

READ_ONLY={'commerce_workflow_schedule_get'}
LOCAL_OPERATIONS=tuple(OPERATIONS)
LIMITS={'runs_per_day':24,'check_interval_seconds':60,'listed':100}
LOCK=threading.RLock()


def definitions(schema,string):
    policy=string
    revision={'type':'integer','minimum':0}
    sha={'type':'string','pattern':'^[a-f0-9]{64}$'}
    return [
        ('commerce_workflow_schedule_get','读取计划自动本地调度配置与历史；不触发任务',schema({'case_id':policy},[])),
        ('commerce_workflow_schedule_configure','保存绑定准确计划修订与来源的自动本地调度；新版默认停用且不执行任务',
         schema({'case_id':policy,'expected_plan_revision':{'type':'integer','minimum':0},
                 'expected_source_sha256':sha,'max_runs_per_day':{'type':'integer','minimum':1,'maximum':LIMITS['runs_per_day']},
                 'expires_at':{'type':'number'},'expected_revision':revision},
                ['case_id','expected_plan_revision','expected_source_sha256','max_runs_per_day','expected_revision'])),
        ('commerce_workflow_schedule_enable','明确启停计划自动本地调度；停用不撤回已请求的本地任务',
         schema({'policy_id':policy,'expected_revision':revision,'enabled':{'type':'boolean'}},
                ['policy_id','expected_revision','enabled'])),
        ('commerce_workflow_schedule_advance','按当前计划和证据推进一次自动本地调度；unknown 不重发，一次最多请求一项',
         schema({'policy_id':policy},['policy_id'])),
    ]


def _error(value):
    value=str(value)
    return value if value.replace('_','a').isalnum() and len(value)<=120 else 'workflow_schedule_request_failed'


class WorkflowSchedule:
    def __init__(self,service):
        self.service,self.core=service,service.core
        self._checked={}
        with self.core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS workflow_schedule_policies (id TEXT PRIMARY KEY,document TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS workflow_schedule_dispatches (id TEXT PRIMARY KEY,policy_id TEXT NOT NULL,status TEXT NOT NULL,created REAL NOT NULL,document TEXT NOT NULL,step_id TEXT NOT NULL,task_id TEXT NOT NULL,operation TEXT NOT NULL,UNIQUE(policy_id,step_id,task_id,operation))')

    def invoke(self,name,args):
        methods={'get':self.get,'configure':self.configure,'enable':self.enable,'advance':self.advance}
        action=name.removeprefix('commerce_workflow_schedule_')
        if not name.startswith('commerce_workflow_schedule_') or action not in methods:
            raise ValueError('unknown_tool')
        return methods[action](**args)

    @staticmethod
    def _policy_id(case_id):
        return 'planpolicy_'+digest(canonical({'case_id':case_id}))[:24]

    @staticmethod
    def _policy(db,policy_id):
        row=db.execute('SELECT document FROM workflow_schedule_policies WHERE id=?',(policy_id,)).fetchone()
        if not row:
            raise ValueError('workflow_schedule_policy_not_found')
        return json.loads(row[0])

    @staticmethod
    def _store_policy(db,policy):
        db.execute('INSERT INTO workflow_schedule_policies VALUES (?,?) ON CONFLICT(id) DO UPDATE SET document=excluded.document',(policy['id'],canonical(policy)))

    @staticmethod
    def _dispatch(db,ident):
        row=db.execute('SELECT document,status FROM workflow_schedule_dispatches WHERE id=?',(ident,)).fetchone()
        if not row:
            raise ValueError('workflow_schedule_dispatch_not_found')
        return {**json.loads(row[0]),'status':row[1]}

    @staticmethod
    def _store_dispatch(db,dispatch):
        document={k:v for k,v in dispatch.items() if k!='status'}
        db.execute('UPDATE workflow_schedule_dispatches SET status=?,document=? WHERE id=?',(dispatch['status'],canonical(document),dispatch['id']))

    def _plan(self,case_id):
        plan=self.service.workflow_plans.get(case_id)
        return {'revision':plan['revision'],'source_sha256':plan['source_sha256'],'stale':plan['stale'],
                'progress':plan['progress']}

    def policy_for(self,case_id):
        ident=self._policy_id(case_id)
        with self.core.db() as db:
            row=db.execute('SELECT document FROM workflow_schedule_policies WHERE id=?',(ident,)).fetchone()
            if not row:
                return None
            policy=json.loads(row[0])
            dispatches=[self._dispatch(db,r[0]) for r in db.execute('SELECT id FROM workflow_schedule_dispatches WHERE policy_id=? ORDER BY created DESC,id LIMIT 20',(ident,))]
        try:
            current=self._plan(case_id)
        except ValueError:
            current=None
        return self._present(policy,current,dispatches)

    @staticmethod
    def _present(policy,current,dispatches=()):
        matches=bool(current and policy['plan_revision']==current['revision'] and policy['source_sha256']==current['source_sha256'] and not current['stale'])
        return {**policy,'plan_current':matches,'active':bool(matches and policy['enabled'] and (policy['expires_at'] is None or policy['expires_at']>time.time())),
                'dispatches':list(dispatches),'local_only':True,'external_execution_allowed':False}

    def configure(self,case_id,expected_plan_revision,expected_source_sha256,max_runs_per_day,expected_revision,expires_at=None):
        if type(max_runs_per_day) is not int or not 1<=max_runs_per_day<=LIMITS['runs_per_day']:
            raise ValueError('workflow_schedule_invalid_limit')
        if type(expected_plan_revision) is not int or expected_plan_revision<0:
            raise ValueError('workflow_schedule_invalid_revision')
        if expires_at is not None and (type(expires_at) not in (int,float) or not time.time()<expires_at<4102444800):
            raise ValueError('workflow_schedule_invalid_expiry')
        current=self._plan(case_id)
        if current['revision']!=expected_plan_revision or current['source_sha256']!=expected_source_sha256:
            raise ValueError('workflow_schedule_plan_changed')
        if current['stale']:
            raise ValueError('workflow_schedule_plan_stale')
        ident=self._policy_id(case_id)
        with LOCK,self.core.atomic() as db:
            row=db.execute('SELECT document FROM workflow_schedule_policies WHERE id=?',(ident,)).fetchone()
            old=json.loads(row[0]) if row else None
            if (old['revision'] if old else 0)!=expected_revision:
                raise ValueError('workflow_schedule_revision_conflict')
            now=time.time()
            policy={'id':ident,'case_id':case_id,'plan_revision':expected_plan_revision,
                    'source_sha256':expected_source_sha256,'max_runs_per_day':max_runs_per_day,
                    'expires_at':expires_at,'enabled':False,'halted_reason':None,
                    'revision':expected_revision+1,'created':old['created'] if old else now,'updated':now}
            self._store_policy(db,policy)
        return self._present(policy,current)

    def enable(self,policy_id,expected_revision,enabled):
        if type(enabled) is not bool:
            raise ValueError('workflow_schedule_invalid_enabled')
        with LOCK,self.core.atomic() as db:
            policy=self._policy(db,policy_id)
            if policy['revision']!=expected_revision:
                raise ValueError('workflow_schedule_revision_conflict')
            current=self._plan(policy['case_id'])
            matches=policy['plan_revision']==current['revision'] and policy['source_sha256']==current['source_sha256'] and not current['stale']
            if enabled and not matches:
                raise ValueError('workflow_schedule_plan_changed')
            if enabled and policy['expires_at'] is not None and policy['expires_at']<=time.time():
                raise ValueError('workflow_schedule_policy_expired')
            policy.update(enabled=enabled,revision=policy['revision']+1,updated=time.time())
            if enabled:
                policy.update(enabled_at=time.time(),halted_reason=None)
            self._store_policy(db,policy)
        self._checked.pop(policy_id,None)
        return self._present(policy,current)

    def _reconcile(self,policy_id):
        with self.core.db() as db:
            rows=[self._dispatch(db,r[0]) for r in db.execute("SELECT id FROM workflow_schedule_dispatches WHERE policy_id=? AND status IN ('pending','requested','running')",(policy_id,))]
        for item in rows:
            task=self.core.invoke('commerce_task_get',{'task_id':item['task_id']})
            result=self.service.autonomy.result(item['task_id'])
            execution=result.get('execution') or {}
            if task['status']=='completed':
                status,error='completed',None
            elif task['status']=='running':
                status,error='running',None
            elif task['status'] in ('failed','interrupted'):
                status,error='failed',execution.get('error')
            elif task['status']=='cancelled':
                status,error='cancelled','task_cancelled'
            elif task['status']=='unknown':
                status,error='unknown','task_result_unknown'
            elif execution.get('requested_at'):
                status,error='requested',None
            else:
                status,error='pending',None
            with LOCK,self.core.atomic() as db:
                current=self._dispatch(db,item['id'])
                if current['status'] in ('pending','requested','running'):
                    current.update(status=status,error=error,updated=time.time())
                    self._store_dispatch(db,current)
        with self.core.db() as db:
            return [self._dispatch(db,r[0]) for r in db.execute('SELECT id FROM workflow_schedule_dispatches WHERE policy_id=? ORDER BY created DESC,id LIMIT ?',(policy_id,LIMITS['listed']))]

    def _disable_for_change(self,policy):
        with LOCK,self.core.atomic() as db:
            current=self._policy(db,policy['id'])
            if current['enabled']:
                current.update(enabled=False,halted_reason='plan_changed',revision=current['revision']+1,updated=time.time())
                self._store_policy(db,current)
        return current

    def _request(self,dispatch):
        try:
            result=self.service.autonomy.request(dispatch['task_id'],dispatch['operation'])
            status='requested' if result.get('execution') else 'pending'
            update={'status':status,'error':None,'updated':time.time()}
        except ValueError as error:
            update={'status':'waiting_input','error':_error(error),'updated':time.time()}
        with LOCK,self.core.atomic() as db:
            current=self._dispatch(db,dispatch['id'])
            if current['status'] in ('pending','waiting_input'):
                current.update(update)
                self._store_dispatch(db,current)
            return current

    def _advance(self,policy_id,at):
        with self.core.db() as db:
            policy=self._policy(db,policy_id)
        if not policy['enabled']:
            return {'requested':None,'reason':'policy_disabled'}
        if policy['expires_at'] is not None and policy['expires_at']<=at:
            current=self._disable_for_change({**policy,'enabled':True})
            current['halted_reason']='policy_expired'
            with LOCK,self.core.atomic() as db:self._store_policy(db,current)
            return {'requested':None,'reason':'policy_expired'}
        current=self._plan(policy['case_id'])
        if current['stale'] or policy['plan_revision']!=current['revision'] or policy['source_sha256']!=current['source_sha256']:
            self._disable_for_change(policy)
            return {'requested':None,'reason':'plan_changed'}
        dispatches=self._reconcile(policy_id)
        pending=[item for item in dispatches if item['status']=='pending']
        if pending:
            return {'requested':self._request(pending[0]),'reason':'resumed_pending'}
        if any(item['status']=='unknown' for item in dispatches):
            return {'requested':None,'reason':'unknown_requires_check'}
        if any(item['status'] in ('requested','running') for item in dispatches):
            return {'requested':None,'reason':'work_in_flight'}
        today=sum(item['created']>=at-86400 for item in dispatches)
        if today>=policy['max_runs_per_day']:
            return {'requested':None,'reason':'daily_limit'}
        handled={(item['step_id'],item['task_id'],item['operation']) for item in dispatches}
        for step in current['progress']['steps']:
            operation=next((s.get('local_operation') for s in self.service.workflow_plans.get(policy['case_id'])['payload']['steps'] if s['id']==step['id']),None)
            if step['state']!='ready' or not step.get('task_id') or operation not in LOCAL_OPERATIONS:
                continue
            key=(step['id'],step['task_id'],operation)
            if key in handled:
                continue
            ident='plandispatch_'+digest(canonical([policy_id,*key]))[:24]
            dispatch={'id':ident,'policy_id':policy_id,'step_id':step['id'],'step_title':step['title'],
                      'task_id':step['task_id'],'operation':operation,'plan_revision':policy['plan_revision'],
                      'source_sha256':policy['source_sha256'],'created':at,'updated':at,'status':'pending','error':None}
            with LOCK,self.core.atomic() as db:
                current_policy=self._policy(db,policy_id)
                if not current_policy['enabled']:
                    return {'requested':None,'reason':'policy_disabled'}
                inserted=db.execute('INSERT OR IGNORE INTO workflow_schedule_dispatches (id,policy_id,status,created,document,step_id,task_id,operation) VALUES (?,?,?,?,?,?,?,?)',
                                    (ident,policy_id,'pending',at,canonical({k:v for k,v in dispatch.items() if k!='status'}),
                                     step['id'],step['task_id'],operation)).rowcount
            if not inserted:
                continue
            return {'requested':self._request(dispatch),'reason':'requested_local_operation'}
        return {'requested':None,'reason':'nothing_ready'}

    def advance(self,policy_id):
        with self.core.db() as db:self._policy(db,policy_id)
        outcome=self._advance(policy_id,time.time())
        return {**outcome,'local_only':True,'external_execution_allowed':False,'view':self.get()}

    def tick(self,at=None):
        at=time.time() if at is None else at
        with self.core.db() as db:
            ids=[r[0] for r in db.execute('SELECT id FROM workflow_schedule_policies')]
        for ident in ids:
            if at-self._checked.get(ident,0)<LIMITS['check_interval_seconds']:
                continue
            self._checked[ident]=at
            try:
                self._advance(ident,at)
            except ValueError:
                continue

    def get(self,case_id=None):
        with self.core.db() as db:
            if case_id is None:
                policies=[json.loads(r[0]) for r in db.execute('SELECT document FROM workflow_schedule_policies ORDER BY id')]
            else:
                policies=[self._policy(db,self._policy_id(case_id))] if db.execute('SELECT 1 FROM workflow_schedule_policies WHERE id=?',(self._policy_id(case_id),)).fetchone() else []
        presented=[]
        for policy in policies:
            try:current=self._plan(policy['case_id'])
            except ValueError:current=None
            with self.core.db() as db:
                dispatches=[self._dispatch(db,r[0]) for r in db.execute('SELECT id FROM workflow_schedule_dispatches WHERE policy_id=? ORDER BY created DESC,id LIMIT 20',(policy['id'],))]
            presented.append(self._present(policy,current,dispatches))
        return {'schema':'commerce-workflow-schedule-v1','policies':presented,'local_operations':list(LOCAL_OPERATIONS),
                'limits':LIMITS,'local_only':True,'external_execution_allowed':False,
                'semantics':'Only ready steps with an explicitly linked task and local operation are requested; unknown results stop further automatic requests until checked.'}
