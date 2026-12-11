"""Private Ozon read-only sync and Feishu notification outbox.

Credentials are accepted only by the local setup HTTP route, never MCP tools.
"""
from datetime import datetime, timezone
from pathlib import Path
from collections import Counter
import hashlib
import json
from math import ceil
import os
import secrets
import threading
import time
import uuid
import webbrowser
from research import canonical, digest
import ozon_reader
from operating_statistics import inventory_summary, sales_window
import feishu_sender
from sync_guard import delivery_state

DEFAULTS = dict(store_label='Ozon 俄罗斯',fulfillment_modes=['OGL'],lookback_days=30,
                interval_seconds=120,low_stock_threshold=5,max_age_seconds=600,
                stock_basis='unconfirmed',sync_enabled=False,notifications_enabled=False,
                orders_scope_confirmed=False,feishu_test_verified=False,feishu_received_confirmed=False,feishu_target_label='')
PENDING = {'awaiting_packaging','awaiting_deliver','awaiting_dispatch','awaiting_approve'}
STATUS_ZH = {'awaiting_packaging':'待备货','awaiting_deliver':'待交接配送','awaiting_dispatch':'待发货','awaiting_approve':'待确认','delivering':'配送中','delivered':'已送达','cancelled':'已取消','arbitration':'争议处理中','not_accepted':'未接收','driver_pickup':'配送员取件中','sent_by_seller':'卖家已发出'}
READ_KINDS = ('orders', 'stock', 'sales')
AUTH_RETRY_SECONDS = 3600
UNREAD = object()


def now(): return datetime.now(timezone.utc).isoformat()


def order_request_window(data):
    pages = data.get('evidence')
    if not isinstance(pages, list) or not pages:
        return None
    window = None
    for page in pages:
        request = page.get('request') if isinstance(page, dict) else None
        filters = request.get('filter') if isinstance(request, dict) else None
        if not isinstance(filters, dict):
            return None
        bounds = {field: filters.get(field) for field in ('since', 'to')}
        if window is not None and bounds != window:
            return None
        window = bounds
    try:
        since = datetime.fromisoformat(ozon_reader.moment(window['since'], 'window_start'))
        until = datetime.fromisoformat(ozon_reader.moment(window['to'], 'window_end'))
    except ozon_reader.ConnectionIssue:
        return None
    return window if since < until else None


class LiveConnections:
    def __init__(self, core, state):
        self.core=core;self.state=Path(state);self.path=self.state/'live-connections.json'
        self.lock=threading.Lock();self.config_lock=threading.RLock();self.tickets={};self.timer=None;self._stop=threading.Event()
        with core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS live_jobs(id TEXT PRIMARY KEY,status TEXT,started TEXT,finished TEXT,result TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS live_snapshots(id TEXT PRIMARY KEY,connection TEXT,kind TEXT,payload TEXT,sha TEXT,observed TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS idx_live_snapshots_connection ON live_snapshots(connection)')
            db.execute('CREATE TABLE IF NOT EXISTS live_latest(connection TEXT,kind TEXT,snapshot TEXT,PRIMARY KEY(connection,kind))')
            db.execute('CREATE TABLE IF NOT EXISTS live_seen(connection TEXT,kind TEXT,entity TEXT,state TEXT,episode INTEGER,PRIMARY KEY(connection,kind,entity))')
            db.execute('CREATE TABLE IF NOT EXISTS live_outbox(id TEXT PRIMARY KEY,event_key TEXT UNIQUE,connection TEXT,channel TEXT,status TEXT,message TEXT,created TEXT,updated TEXT,receipt TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS live_http(id INTEGER PRIMARY KEY AUTOINCREMENT,job TEXT,endpoint TEXT,request_sha TEXT,response_sha TEXT,error TEXT,at TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS live_auth_retry(revision TEXT,endpoint TEXT,retry_at REAL,PRIMARY KEY(revision,endpoint))')
            db.execute('CREATE TABLE IF NOT EXISTS live_ack(alert TEXT PRIMARY KEY,at TEXT)')
            db.execute("UPDATE live_jobs SET status='interrupted',finished=?,result=? WHERE status='running'",(now(),canonical({'error':'interrupted_no_snapshot_claim'})))
            db.execute("UPDATE live_outbox SET status='unknown',updated=?,receipt="
                       "json_set(CASE WHEN json_valid(receipt) THEN receipt ELSE '{}' END, '$.code', 'interrupted_delivery_unknown') "
                       "WHERE status='sending'",(now(),))
            db.execute("UPDATE live_outbox SET status='failed',updated=?,receipt=? "
                       "WHERE status='pending' AND event_key LIKE 'test:%'",
                       (now(),canonical({'code':'interrupted_test_not_sent'})))

    def config(self):
        with self.config_lock:
            if not self.path.exists(): return dict(DEFAULTS)
            if self.path.is_symlink(): raise ValueError('private_config_must_not_be_symlink')
            return {**DEFAULTS,**json.loads(self.path.read_text())}

    def _save(self, value):
        self.state.mkdir(exist_ok=True,parents=True,mode=0o700)
        temporary=self.path.with_name('live-connections.tmp')
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(fd,'w') as stream:json.dump(value,stream,ensure_ascii=False)
        temporary.chmod(0o600);os.replace(temporary,self.path);self.path.chmod(0o600)

    @staticmethod
    def channel(config): return digest(config.get('feishu_webhook','')+'\n'+config.get('feishu_target_label',''))[:24]

    def configure(self, values):
        allowed={'store_label','fulfillment_modes','ozon_client_id','ozon_api_key','lookback_days','interval_seconds','low_stock_threshold','max_age_seconds','stock_basis','basis_confirmed','orders_scope_confirmed','expected_orders_sha256','expected_stock_sha256','feishu_webhook','feishu_signing_secret','feishu_target_label','sync_enabled','notifications_enabled','feishu_received_confirmed'}
        if not isinstance(values,dict) or set(values)-allowed:raise ValueError('invalid_setup_fields')
        with self.config_lock:
            old=self.config();new={**old,**{k:v for k,v in values.items() if k not in ('basis_confirmed','expected_orders_sha256','expected_stock_sha256')}}
            for key in ('ozon_client_id','ozon_api_key','feishu_webhook','feishu_signing_secret'):
                if key in values and values[key]=='':new[key]=old.get(key,'')
            for key in ('store_label','feishu_target_label'):
                if not isinstance(new[key],str) or len(new[key])>100:raise ValueError('invalid_setup_label')
            modes=new['fulfillment_modes']
            if not isinstance(modes,list) or not modes or any(not isinstance(m,str)for m in modes) or len(set(modes))!=len(modes) or set(modes)-{'OGL','FBS','realFBS','FBO'}:raise ValueError('select_fulfillment_modes')
            for key,minimum,maximum in [('lookback_days',1,90),('interval_seconds',60,3600),('low_stock_threshold',0,1000000),('max_age_seconds',120,86400)]:
                if type(new[key]) is not int or not minimum<=new[key]<=maximum:raise ValueError('invalid_'+key)
            for key in ('sync_enabled','notifications_enabled','feishu_received_confirmed','orders_scope_confirmed'):
                if type(new[key]) is not bool:raise ValueError('invalid_setup_toggle')
            client=new.get('ozon_client_id','');key=new.get('ozon_api_key','')
            if not isinstance(client,str) or not client.isdigit() or len(client)>30:raise ValueError('invalid_client_id')
            if not isinstance(key,str) or not 8<=len(key)<=500:raise ValueError('invalid_ozon_api_key')
            if new.get('feishu_webhook'):feishu_sender.validate_webhook(new['feishu_webhook'])
            if not isinstance(new.get('feishu_signing_secret',''),str) or len(new.get('feishu_signing_secret',''))>500:raise ValueError('invalid_signing_secret')
            account_changed=client!=old.get('ozon_client_id') or modes!=old.get('fulfillment_modes')
            window_changed=new['lookback_days']!=old['lookback_days']
            if account_changed:
                new['connection_id']=str(uuid.uuid4());new['stock_basis']='unconfirmed';new['orders_scope_confirmed']=False;new['sync_enabled']=False;new['notifications_enabled']=False
                for field in ('basis_reviewed_at','basis_review_snapshot','basis_review_policy'):new.pop(field,None)
            if account_changed or window_changed:
                new['orders_scope_confirmed']=False;new['sync_enabled']=False;new['notifications_enabled']=False
                for field in ('orders_scope_reviewed_at','orders_scope_review_snapshot','orders_scope_review_policy'):new.pop(field,None)
            if not new.get('connection_id'):new['connection_id']=str(uuid.uuid4())
            if account_changed or key!=old.get('ozon_api_key'):
                new['ozon_read_revision']=str(uuid.uuid4())
            def reviewed(kind):
                sample=self.snapshot(new['connection_id'],kind)
                if not sample:raise ValueError('fetch_orders_before_scope_review'if kind=='orders'else'review_live_stock_before_confirming_basis')
                if kind=='orders'and sample['data'].get('coverage_days')!=new['lookback_days']:raise ValueError('live_orders_window_changed_sync_first')
                if not self._fresh(sample,new):raise ValueError('live_review_snapshot_stale')
                if digest(canonical(sample['data']))!=sample['sha256']:raise ValueError('live_review_snapshot_changed')
                expected=values.get('expected_'+kind+'_sha256')
                if expected is not None and expected!=sample['sha256']:raise ValueError('live_review_snapshot_changed')
                return sample
            if new['orders_scope_confirmed'] and(not old.get('orders_scope_confirmed')or'expected_orders_sha256'in values):
                sample=reviewed('orders')
                new['orders_scope_review_snapshot']=sample['sha256']
                new['orders_scope_review_policy']=self._policy_fingerprint(new,'orders',sample)
                new['orders_scope_reviewed_at']=now()
            channel_changed=self.channel(new)!=self.channel(old) or new.get('feishu_signing_secret')!=old.get('feishu_signing_secret')
            if channel_changed:new['feishu_test_verified']=False;new['feishu_received_confirmed']=False;new['notifications_enabled']=False
            basis=new['stock_basis']
            if basis not in ('unconfirmed','present_minus_reserved','present_is_available'):raise ValueError('invalid_stock_basis')
            if basis!='unconfirmed' and(basis!=old.get('stock_basis')or values.get('basis_confirmed')is True):
                if values.get('basis_confirmed') is not True:raise ValueError('review_live_stock_before_confirming_basis')
                snapshot=reviewed('stock')
                new['basis_reviewed_at']=now()
                new['basis_review_snapshot']=snapshot['sha256']
                new['basis_review_policy']=self._policy_fingerprint(new,'stock',snapshot)
            if new['notifications_enabled']:
                if not new.get('feishu_webhook') or not new.get('feishu_target_label') or not new.get('feishu_test_verified') or not new.get('feishu_received_confirmed'):raise ValueError('verify_feishu_test_and_confirm_receipt_first')
                orders=reviewed('orders');stock=reviewed('stock')
                if not self._review_matches(new,'orders',orders):raise ValueError('review_current_orders_scope_first')
                if not self._review_matches(new,'stock',stock):raise ValueError('review_current_stock_basis_first')
            if new['sync_enabled'] and not self.snapshot(new['connection_id'],'orders'):raise ValueError('complete_manual_sync_first')
            # A complete baseline permits owner-enabled read refresh. Scope
            # review remains separate and is still required for notifications;
            # refreshing snapshots never confirms inventory or executes orders.
            self._save(new)
        return self.status()

    def snapshot(self, connection, kind):
        return self._snapshots(connection, (kind,))[kind]

    def _snapshots(self, connection, kinds=READ_KINDS):
        latest = dict.fromkeys(kinds)
        marks = ','.join('?' for _ in kinds)
        with self.core.db() as db:
            rows = db.execute(
                'SELECT l.kind,s.id,s.payload,s.sha,s.observed FROM live_latest l '
                'JOIN live_snapshots s ON l.snapshot=s.id WHERE l.connection=? AND l.kind IN (' + marks + ')',
                (connection, *kinds),
            )
            for kind, ident, payload, sha, observed in rows:
                latest[kind] = dict(id=ident, data=json.loads(payload), sha256=sha, observed_at=observed)
        return latest

    def _snapshot_summary(self, snapshot, config):
        return dict(
            available=bool(snapshot), fresh=self._fresh(snapshot, config),
            count=len(snapshot['data']['records']) if snapshot else None,
            observed_at=snapshot['observed_at'] if snapshot else None,
        )

    def _fresh(self, snapshot, config):
        if not snapshot:return False
        if snapshot['data'].get('kind') in ('orders','sales') and snapshot['data'].get('coverage_days')!=config['lookback_days']:return False
        if snapshot['data'].get('kind')=='sales' and snapshot['data'].get('date_to')!=sales_window(config)[1].isoformat():return False
        dt=datetime.fromisoformat(snapshot['observed_at'])
        return 0<=(datetime.now(timezone.utc)-dt).total_seconds()<=config['max_age_seconds']

    @staticmethod
    def _policy_fingerprint(config, kind, snapshot):
        """Structural contract fingerprint: survives routine order/stock row updates,
        but invalidates immediately when connection, modes, window, basis, endpoints,
        or observed stock fulfillment types change."""
        if not snapshot:return None
        data=snapshot.get('data') or {}
        endpoints=sorted({e.get('endpoint') for e in (data.get('evidence') or []) if isinstance(e,dict) and e.get('endpoint')})
        if kind=='orders':
            return digest(canonical({
                'connection':config.get('connection_id'),
                'modes':sorted(config.get('fulfillment_modes') or []),
                'lookback_days':config.get('lookback_days'),
                'coverage_days':data.get('coverage_days'),
                'endpoints':endpoints,
                'privacy':data.get('privacy'),
            }))
        if kind=='stock':
            stock_types=sorted({
                s.get('type')
                for r in (data.get('records') or []) if isinstance(r,dict)
                for s in (r.get('stocks') or []) if isinstance(s,dict) and s.get('type')
            })
            return digest(canonical({
                'connection':config.get('connection_id'),
                'modes':sorted(config.get('fulfillment_modes') or []),
                'stock_basis':config.get('stock_basis'),
                'endpoints':endpoints,
                'stock_types':stock_types,
            }))
        raise ValueError('invalid_live_review_kind')

    @classmethod
    def _review_matches(cls, config, kind, snapshot):
        if not snapshot:return False
        if digest(canonical(snapshot['data']))!=snapshot['sha256']:return False
        if kind=='orders':
            if not (config.get('orders_scope_confirmed') and config.get('orders_scope_reviewed_at')):return False
            policy=config.get('orders_scope_review_policy')
            if policy:return policy==cls._policy_fingerprint(config,'orders',snapshot)
            return config.get('orders_scope_review_snapshot')==snapshot['sha256']
        if kind=='stock':
            if not (config.get('stock_basis')!='unconfirmed' and config.get('basis_reviewed_at')):return False
            policy=config.get('basis_review_policy')
            if policy:return policy==cls._policy_fingerprint(config,'stock',snapshot)
            return config.get('basis_review_snapshot')==snapshot['sha256']
        raise ValueError('invalid_live_review_kind')

    def _effective_config(self, config, orders=UNREAD, stock=UNREAD):
        """Project only reviews that still bind the current structural policy contract.

        The private config keeps the historical review time, snapshot hash and
        policy fingerprint for audit. Routine order/stock row changes keep a
        confirmed policy valid so notifications can dispatch; any structural,
        window, mode, basis or fulfillment-type drift invalidates it immediately.
        """
        missing = tuple(kind for kind, snapshot in (('orders', orders), ('stock', stock)) if snapshot is UNREAD)
        if missing:
            snapshots = self._snapshots(config.get('connection_id', ''), missing)
            orders = snapshots.get('orders', orders)
            stock = snapshots.get('stock', stock)
        result=dict(config)
        result['orders_scope_review_current']=self._review_matches(config,'orders',orders)
        result['stock_basis_review_current']=self._review_matches(config,'stock',stock)
        result['orders_scope_confirmed']=result['orders_scope_review_current']
        result['stock_basis']=config['stock_basis'] if result['stock_basis_review_current'] else 'unconfirmed'
        result['notifications_enabled']=bool(config.get('notifications_enabled') and result['orders_scope_confirmed'] and result['stock_basis_review_current'])
        return result

    def _acceptance_scope(self, config, orders, stock):
        connection = config.get('connection_id')
        if not connection or not orders or not stock:
            return None
        version = {
            'connection': connection,
            'market': 'RU',
            'modes': config['fulfillment_modes'],
            'lookback_days': config['lookback_days'],
            'stock_basis': config['stock_basis'],
            'orders_policy': self._policy_fingerprint(config, 'orders', orders),
            'stock_policy': self._policy_fingerprint(config, 'stock', stock),
        }
        return {
            'scope': {
                'platform': 'ozon', 'store_ref': connection, 'market': 'RU',
                'object_ref': 'ozon-scope-v2:' + digest(canonical(version)),
            },
            'ready': all(
                self._fresh(snapshot, config) and self._review_matches(config, kind, snapshot)
                and digest(canonical(snapshot['data'])) == snapshot['sha256']
                for kind, snapshot in (('orders', orders), ('stock', stock))
            ),
        }

    def acceptance_scope(self):
        """Read one paired snapshot and its current owner review, without a sync."""
        config = self.config()
        snapshots = self._snapshots(config.get('connection_id', ''), ('orders', 'stock'))
        return self._acceptance_scope(config, snapshots['orders'], snapshots['stock'])

    def status(self, samples=False):
        config=self.config();connection=config.get('connection_id','')
        snapshots=self._snapshots(connection)
        orders,stock,sales=(snapshots[kind] for kind in READ_KINDS)
        effective=self._effective_config(config,orders,stock)
        with self.core.db() as db:
            job=db.execute('SELECT id,status,started,finished,result FROM live_jobs ORDER BY started DESC LIMIT 1').fetchone()
            outbox=[dict(status=r[0],count=r[1])for r in db.execute('SELECT status,count(*) FROM live_outbox WHERE connection=? GROUP BY status',(connection,))]
        def summary(snapshot):
            return {**self._snapshot_summary(snapshot,config),'sha256':snapshot['sha256'] if snapshot else None}
        result=dict(configured=bool(config.get('ozon_client_id') and config.get('ozon_api_key')),store_label=config['store_label'],market='RU',fulfillment_modes=config['fulfillment_modes'],
                    credentials_present={'ozon_client_id':bool(config.get('ozon_client_id')),'ozon_api_key':bool(config.get('ozon_api_key')),'feishu_webhook':bool(config.get('feishu_webhook')),'feishu_signing_secret':bool(config.get('feishu_signing_secret'))},
                    lookback_days=config['lookback_days'],interval_seconds=config['interval_seconds'],low_stock_threshold=config['low_stock_threshold'],max_age_seconds=config['max_age_seconds'],
                    stock_basis=effective['stock_basis'],orders_scope_confirmed=effective['orders_scope_confirmed'],sync_enabled=config['sync_enabled'],notifications_enabled=effective['notifications_enabled'],feishu_test_verified=config['feishu_test_verified'],feishu_received_confirmed=config['feishu_received_confirmed'],
                    feishu_target_label=config['feishu_target_label'],orders=summary(orders),stock=summary(stock),outbox=outbox,timer_running=bool(self.timer and self.timer.is_alive()),
                    last_job=dict(id=job[0],status=job[1],started=job[2],finished=job[3],result=json.loads(job[4]) if job[4] else None) if job else None)
        result['scope_review_version']=1
        result['orders_scope_reviewed_at']=config.get('orders_scope_reviewed_at')
        result['orders_scope_review_snapshot']=config.get('orders_scope_review_snapshot')
        result['orders_scope_review_current']=effective['orders_scope_review_current']
        result['stock_basis_reviewed_at']=config.get('basis_reviewed_at')
        result['stock_basis_review_snapshot']=config.get('basis_review_snapshot')
        result['stock_basis_review_current']=effective['stock_basis_review_current']
        result['sales']=summary(sales)
        result['automatic_auth_retry']=self._auth_retry(config)
        if samples:
            result['order_samples']=orders['data']['records'][:8] if orders else []
            # Use the same frozen stock snapshot as the count and digest.
            rows = self._stock_rows(stock['data'],config) if stock else []
            result['stock_samples']=sorted(rows,key=lambda row: row['reserved'] == 0)[:10]
        return result

    @staticmethod
    def _read_revision(config):
        return config.get('ozon_read_revision') or config.get('connection_id', '')

    def _auth_retry(self, config):
        current=time.time()
        with self.core.db() as db:
            deadlines=dict(db.execute('SELECT endpoint,retry_at FROM live_auth_retry WHERE revision=? AND retry_at>?',
                                      (self._read_revision(config),current)))
        deferred={}
        for kind in READ_KINDS:
            modes=config['fulfillment_modes'] if kind=='orders' else [kind]
            deadline=max((deadlines.get(ozon_reader.ENDPOINTS[mode],current) for mode in modes),default=current)
            if deadline>current:
                deferred[kind]={'status':'deferred','code':'auth_retry_backoff','retry_after_seconds':ceil(deadline-current)}
        return deferred

    def _request(self, job, revision, path, body, client, key):
        response_sha=None;error=None;denied=False
        try:
            value,response_sha=ozon_reader.post(path,body,client,key);return value,response_sha
        except ozon_reader.ConnectionIssue as issue:
            error=issue.code
            denied=issue.code=='ozon_auth_or_permission' and issue.http_status in (401,403)
            raise
        finally:
            with self.core.db() as db:
                db.execute('INSERT INTO live_http(job,endpoint,request_sha,response_sha,error,at) VALUES (?,?,?,?,?,?)',(job,path,digest(canonical(body)),response_sha,error,now()))
                if denied:
                    db.execute('INSERT OR REPLACE INTO live_auth_retry VALUES (?,?,?)',(revision,path,time.time()+AUTH_RETRY_SECONDS))
                elif response_sha is not None:
                    db.execute('DELETE FROM live_auth_retry WHERE revision=? AND endpoint=?',(revision,path))

    def start_sync(self, *, automatic=False):
        if not self.lock.acquire(blocking=False):
            with self.core.db() as db:row=db.execute("SELECT id FROM live_jobs WHERE status='running' ORDER BY started DESC LIMIT 1").fetchone()
            return {'id':row[0] if row else None,'status':'running'}
        ident=str(uuid.uuid4())
        worker_started=False
        try:
            config=self.config()
            if automatic and not config['sync_enabled']:
                return {'id':None,'status':'disabled'}
            if not config.get('ozon_client_id') or not config.get('ozon_api_key') or not config['fulfillment_modes']:raise ValueError('configure_ozon_first')
            deferred=self._auth_retry(config) if automatic else {}
            if len(deferred)==len(READ_KINDS):
                return {'id':None,'status':'deferred','result':deferred}
            with self.core.db() as db:db.execute('INSERT INTO live_jobs VALUES (?,?,?,?,?)',(ident,'running',now(),None,None))
            threading.Thread(target=self._sync,args=(ident,config,deferred),daemon=True,name='commerce-ozon-readonly-sync').start()
            worker_started=True
        finally:
            if not worker_started:self.lock.release()
        return {'id':ident,'status':'running'}

    def sales_backoff(self):
        """Seconds to wait before the next analytics read after consecutive 429s.

        Orders and stock use other endpoints and are never delayed. The previous
        sales snapshot stays visible with its own stale flag.
        """
        with self.core.db() as db:
            rows=db.execute('SELECT error,at FROM live_http WHERE endpoint=? ORDER BY rowid DESC LIMIT 8',(ozon_reader.ENDPOINTS['sales'],)).fetchall()
        from ozon_read_backoff import wait_seconds
        return wait_seconds(rows,datetime.now(timezone.utc))

    def _sync(self, ident, config, deferred=None):
        results={};connection=config['connection_id'];revision=self._read_revision(config)
        try:
            for kind in READ_KINDS:
                try:
                    if deferred and kind in deferred:
                        results[kind]=deferred[kind];continue
                    wait=self.sales_backoff() if kind=='sales' else 0
                    if wait:
                        results[kind]={'status':'deferred','code':'rate_limit_backoff','retry_after_seconds':wait};continue
                    batch=ozon_reader.fetch(config,kind,request=lambda *args:self._request(ident,revision,*args))
                    current=self.config()
                    if self._read_revision(current)!=revision or current.get('connection_id')!=connection or(kind in ('orders','sales') and current['lookback_days']!=config['lookback_days']):
                        results[kind]={'status':'superseded'};continue
                    had_baseline=self.snapshot(connection,kind) is not None
                    self._publish(connection,kind,batch,config,had_baseline)
                    results[kind]={'status':'success','count':len(batch['records']),'baseline_only':not had_baseline}
                except ozon_reader.ConnectionIssue as issue:results[kind]={'status':'failed','code':issue.code,'http_status':issue.http_status}
                except Exception:results[kind]={'status':'failed','code':'sync_projection_failed'}
            status='success' if all(r['status']=='success' for r in results.values()) else 'partial' if any(r['status']=='success'for r in results.values()) else 'failed'
            with self.core.db() as db:db.execute('UPDATE live_jobs SET status=?,finished=?,result=? WHERE id=?',(status,now(),canonical(results),ident))
        finally:self.lock.release()

    def _enqueue(self, db, config, event_key, message):
        if not config.get('notifications_enabled') or not config.get('feishu_test_verified'):return
        ident=str(uuid.uuid4());at=now()
        db.execute('INSERT OR IGNORE INTO live_outbox VALUES (?,?,?,?,?,?,?,?,?)',(ident,event_key,config['connection_id'],self.channel(config),'pending',message,at,at,None))

    def _publish(self, connection, kind, batch, config, baseline):
        encoded=canonical(batch);sha=digest(encoded);snapshot=str(uuid.uuid4())
        current_config=self.config()
        with self.core.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT INTO live_snapshots VALUES (?,?,?,?,?,?)',(snapshot,connection,kind,encoded,sha,batch['observed_at']))
            db.execute('INSERT OR REPLACE INTO live_latest VALUES (?,?,?)',(connection,kind,snapshot))
            if kind=='orders':
                for record in batch['records']:
                    entity=record['posting_number'];old=db.execute('SELECT state FROM live_seen WHERE connection=? AND kind=? AND entity=?',(connection,kind,entity)).fetchone()
                    db.execute('INSERT OR REPLACE INTO live_seen VALUES (?,?,?,?,?)',(connection,kind,entity,record['status'],0))
                    if baseline and old is None and record['status'] in PENDING:
                        lines=['Ozon 俄罗斯｜新发现待处理发货单',f"店铺：{config['store_label']}",f"发货单：{entity}",f"平台状态：{record['status']}",f"来源核对时间：{batch['observed_at']}"]
                        lines.extend(f"SKU {p['offer_id'] or p['sku']} × {p['quantity']}"for p in record['products'][:12])
                        if record['created_at']:lines.append('平台订单时间：'+record['created_at'])
                        lines.append('来源：Ozon Seller API，只读同步。未执行发货。')
                        self._enqueue(db,current_config,'order:'+connection+':'+entity,'\n'.join(lines))
            elif kind=='stock':
                for record in self._stock_rows(batch,config):
                    entity=record['key'];available=record['available'];level='unknown' if available is None else 'zero' if available==0 else 'low' if available<=config['low_stock_threshold'] else 'normal'
                    old=db.execute('SELECT state,episode FROM live_seen WHERE connection=? AND kind=? AND entity=?',(connection,kind,entity)).fetchone()
                    episode=(old[1] if old else 0)+(1 if old and old[0]=='normal' and level in ('low','zero') else 0)
                    db.execute('INSERT OR REPLACE INTO live_seen VALUES (?,?,?,?,?)',(connection,kind,entity,level,episode))
                    if baseline and available is not None and level in ('low','zero') and (not old or old[0] not in ('low','zero') or old[0]=='low' and level=='zero'):
                        text='\n'.join(['Ozon 俄罗斯｜库存预警',f"店铺：{config['store_label']}",f"SKU：{record['offer_id'] or record['sku'] or record['product_id']}",f"范围：{record['type']} 按履约方式汇总（非单仓）",f"核对口径的可售数：{available}；提醒阈值：{config['low_stock_threshold']}",f"来源时间：{batch['observed_at']}",'建议核对补货；未计算确定采购量，也未修改库存。'])
                        self._enqueue(db,current_config,f'stock:{connection}:{entity}:{episode}:{level}',text)

    def _stock_rows(self, batch, config):
        output=[]
        for product in batch['records']:
            for stock in product['stocks']:
                available=None
                if config['stock_basis']=='present_is_available':available=stock['present']
                elif config['stock_basis']=='present_minus_reserved' and stock['present']>=stock['reserved']:available=stock['present']-stock['reserved']
                output.append(dict(key=product['product_id']+':'+stock['type'],product_id=product['product_id'],offer_id=product['offer_id'],**stock,
                                   available=available,scope='履约方式汇总，非单仓',observed_at=batch['observed_at']))
        return output

    def inventory_rows(self):
        config=self.config();snapshot=self.snapshot(config.get('connection_id',''),'stock')
        return self._stock_rows(snapshot['data'],self._effective_config(config,stock=snapshot)) if snapshot else []

    def order_rows(self):
        config=self.config();snapshot=self.snapshot(config.get('connection_id',''),'orders')
        return snapshot['data']['records'] if snapshot else []

    def workbench(self, name, args):
        config=self.config();connection=config.get('connection_id','')
        selected=(args.get('platform','all') in ('all','ozon') and args.get('store_id','all') in ('all','ozon-live') and args.get('market','all') in ('all','RU'))
        snapshots=self._snapshots(connection) if selected else dict.fromkeys(READ_KINDS)
        orders,stock,sales=(snapshots[kind] for kind in READ_KINDS)
        effective=self._effective_config(config,orders,stock)
        order_rows=[];product_rows=[]
        if selected and orders:
            for row in orders['data']['records']:
                items=row['products'];skus=', '.join(p['offer_id'] or p['sku'] for p in items)
                order_rows.append(dict(id=row['posting_number'],platform='ozon',store_id='ozon-live',store=config['store_label'],market='RU',product='；'.join((p['name'] or p['offer_id'] or p['sku'])+' × '+str(p['quantity'])for p in items),sku=skus,amount=row.get('amount'),currency=row.get('currency'),status=row['status'],observed_at=orders['observed_at'],source_sha256=orders['sha256'],data_source='ozon_api',stale=not self._fresh(orders,config)))
        if selected and stock:
            for row in self._stock_rows(stock['data'],effective):
                product_rows.append(dict(stock_row_key=row['key'],sku=row['offer_id'] or row['sku'] or row['product_id'],name=row['offer_id'] or 'Ozon 商品 '+row['product_id'],platform='ozon',available=row['available'] if self._fresh(stock,config) else None,threshold=config['low_stock_threshold'],price=None,currency=None,scope=row['type']+' 汇总（非单仓）',observed_at=stock['observed_at'],source_sha256=stock['sha256'],data_source='ozon_api',stale=not self._fresh(stock,config)))
        if name=='commerce_orders_list':
            for row in order_rows:row['status_zh']=STATUS_ZH.get(row['status'],'待翻译校对：'+row['status'])
            query=args.get('query','').lower();rows=[r for r in order_rows if (not args.get('status') or r['status']==args['status']) and query in canonical(r).lower()]
            return dict(mode='live',orders=rows,total=len(rows),data_source='ozon_api' if orders else 'not_connected',observed_at=orders['observed_at'] if orders else None,scope_confirmed=effective['orders_scope_confirmed'],stale=not self._fresh(orders,config))
        if name=='commerce_products_list':return dict(mode='live',products=product_rows,data_source='ozon_api' if stock else 'not_connected',stock_basis=effective['stock_basis'],stale=not self._fresh(stock,config))
        report=dict(mode='live',currency='',timezone='Asia/Shanghai',rate_note='下单金额为 Ozon revenue 原始值，接口未返回币种，不做汇率折算；发货单与销售分析范围不同。库存按履约方式汇总，执行口径仍单独确认。',sales=None,orders=len(order_rows) if selected and orders else None,pending=sum(r['status'] in PENDING for r in order_rows) if selected and orders else None,stock_alerts=sum(p['available']<=p['threshold']for p in product_rows if p['available'] is not None) if selected and stock and effective['stock_basis']!='unconfirmed' and self._fresh(stock,config) else None,platforms=[],updated_at=now(),data_source='ozon_api' if orders or stock or sales else 'not_connected',orders_label='同步发货单',pending_label='待处理发货单',sales_label='下单金额（平台口径）',sales_summary=None,
                    inventory=inventory_summary(stock,self._fresh(stock,config)) if selected else None)
        if sales:
            data=sales['data'];amount=float(data['amount'])
            report.update(sales=amount,sales_exact=data['amount'],platforms=[dict(id='ozon',name='Ozon',amount=amount)],
                          sales_summary={key:data[key] for key in ('date_from','date_to','ordered_units','records','metric','metric_label','definition_url','currency_status','upstream_timestamp')})
            report['sales_summary'].update(stale=not self._fresh(sales,config),observed_at=sales['observed_at'],source_sha256=sales['sha256'])
        return report

    def store_view(self, connection):
        config = self.config()
        if config.get('connection_id') != connection:
            raise ValueError('store_scope_catalog_changed')
        snapshots = self._snapshots(connection)
        orders, stock = snapshots['orders'], snapshots['stock']
        effective = self._effective_config(config, orders, stock)
        live = {
            'configured': bool(config.get('ozon_client_id') and config.get('ozon_api_key')),
            'orders_scope_confirmed': effective['orders_scope_confirmed'],
            'notifications_enabled': effective['notifications_enabled'],
            'feishu_received_confirmed': config['feishu_received_confirmed'],
            **{kind: self._snapshot_summary(snapshot, config) for kind, snapshot in snapshots.items()},
        }
        return live, self._alerts(effective, orders, stock)

    def alerts(self):
        config = self.config()
        snapshots = self._snapshots(config.get('connection_id', ''), ('orders', 'stock'))
        orders, stock = snapshots['orders'], snapshots['stock']
        return self._alerts(self._effective_config(config, orders, stock), orders, stock)

    def _alerts(self, config, orders, stock):
        connection=config.get('connection_id','')
        order_rows=orders['data']['records'] if orders else []
        stock_rows=self._stock_rows(stock['data'],config) if stock else []
        alerts=[]
        with self.core.db() as db:ack={r[0]for r in db.execute('SELECT alert FROM live_ack')}
        def add(kind,entity,title,detail,severity,snapshot,sku='',order=None):
            ident=digest(connection+':'+kind+':'+entity)[:24];fresh=self._fresh(snapshot,config)
            alerts.append(dict(id=ident,kind=kind,title=title,detail=detail,severity=severity,status='suspended' if not fresh else 'acknowledged' if ident in ack else 'active',platform='ozon',store_id=config['store_label'],market='RU',warehouse='接口返回范围，库存为履约方式汇总',sku=sku,order_id=order,observed_at=snapshot['observed_at'],source_ref='Ozon Seller API / snapshot '+snapshot['id'],source_sha256=snapshot['sha256'],source='ozon_api',rules={'max_age_minutes':config['max_age_seconds']/60,'dispatch_warning_hours':0},delivery='feishu_enabled' if config['notifications_enabled'] else 'workbench_only'))
        for order in order_rows:
            if order['status'] not in PENDING:continue
            skus=', '.join(p['offer_id'] or p['sku'] for p in order['products'])
            title='平台履约订单待处理状态' if order['fulfillment']=='FBO' else '待备货' if order['status']=='awaiting_packaging' else '待发货 / 待核对'
            detail='平台原始状态：'+order['status']+'。'
            if order['ship_by']:detail+='接口 shipment_date：'+order['ship_by']+'（计划发货字段，尚未自动当作违约截止）。'
            add('live_order',order['posting_number'],title,detail,'P1',orders,skus,order['posting_number'])
        for row in stock_rows:
            if row['available'] is not None and row['available']<=config['low_stock_threshold']:
                add('live_stock',row['key'],'可售库存为零' if row['available']==0 else '低库存，请核对补货',f"履约范围 {row['type']}：可售 {row['available']}，提醒阈值 {config['low_stock_threshold']}。未填写需求和交期，不推断确定采购量。",'P0' if row['available']==0 else 'P1',stock,row['offer_id'] or row['sku'] or row['product_id'])
        return dict(alerts=alerts,stock_plans=[],mode='ozon_api',rules={'max_age_minutes':config['max_age_seconds']/60,'dispatch_warning_hours':0,'overstock_days':90},observation_count=len(order_rows)+len(stock_rows),generated_at=now(),connection={'platform':'ozon','market':'RU','live_sync':'connected' if self._fresh(orders,config) and self._fresh(stock,config) else 'partial_or_stale','notification':'enabled' if config['notifications_enabled'] else 'not_enabled','server_timer':'running' if self.timer and self.timer.is_alive() else 'not_started'},notice='来自已保存的 Ozon 只读快照；超过有效期挂起，已阅不代表处理完成。')

    def acknowledge(self, ident):
        if ident not in {a['id']for a in self.alerts()['alerts']}:raise ValueError('live_alert_not_found')
        with self.core.db() as db:db.execute('INSERT OR REPLACE INTO live_ack VALUES (?,?)',(ident,now()))
        return {'id':ident,'status':'acknowledged'}

    def export_evidence(self):
        config=self.config();connection=config.get('connection_id','')
        snapshots=self._snapshots(connection)
        if snapshots['sales'] is None:snapshots.pop('sales')
        effective=self._effective_config(config,snapshots.get('orders'),snapshots.get('stock'))
        with self.core.db() as db:
            deliveries=[dict(id=r[0],status=r[1],created_at=r[2],updated_at=r[3],receipt=json.loads(r[4]) if r[4] else None) for r in db.execute('SELECT id,status,created,updated,receipt FROM live_outbox WHERE connection=? ORDER BY created',(connection,))]
        document=dict(schema='ozon-live-evidence-v1',exported_at=now(),scope={'market':'RU','modes':config['fulfillment_modes'],'orders_reviewed':effective['orders_scope_confirmed'],'stock_basis':effective['stock_basis']},snapshots=snapshots,delivery_receipts=deliveries,
                      field_zh={'posting_number':'发货单号','status':'平台原始状态','products':'商品明细','offer_id':'卖家商品编码','quantity':'数量','present':'平台原始库存字段，含义以核对口径为准','reserved':'平台预留字段','type':'履约方式范围','observed_at':'来源核对时间','sha256':'快照哈希','response_sha256':'原始响应哈希'},
                      status_translation=STATUS_ZH,product_translation_status='商品名称保留平台原文，中文翻译待校对',privacy='不包含凭据或买家身份；保留规范化业务字段、请求范围、响应哈希和发送回执。响应哈希不等于外部事实已独立核实。')
        return {'filename':'ozon-live-evidence.json','content':json.dumps(document,ensure_ascii=False,indent=2)}

    def scope_review(self):
        """Export a minimal aggregate for checking orders and stock side by side.

        The package intentionally omits posting numbers, buyer data, product names
        and raw response pages. It is a review aid, not a confirmation action.
        """
        config=self.config();connection=config.get('connection_id','')
        snapshots=self._snapshots(connection,('orders','stock'))
        orders,stock=snapshots['orders'],snapshots['stock']
        if not orders or not stock:raise ValueError('live_scope_snapshots_required')
        effective=self._effective_config(config,orders,stock)
        coverage_days=orders['data'].get('coverage_days')
        window_label=f'{coverage_days} 天窗口' if type(coverage_days) is int else '已保存的订单窗口'
        modes='、'.join(config['fulfillment_modes'])

        unique_orders={}
        for record in orders['data']['records']:
            posting=record.get('posting_number')
            if not isinstance(posting,str) or not posting:raise ValueError('invalid_live_scope_snapshot')
            unique_orders[posting]=record
        statuses=Counter(record['status'] for record in unique_orders.values())
        quantities=Counter()
        for record in unique_orders.values():
            for product in record.get('products',[]):
                sku=str(product.get('offer_id') or product.get('sku') or product.get('product_id') or 'unknown')
                quantities[sku]+=int(product.get('quantity') or 0)

        stock_rows=self._stock_rows(stock['data'],config)
        groups={}
        for row in stock_rows:
            sku=str(row.get('offer_id') or row.get('sku') or row.get('product_id') or 'unknown')
            key=(sku,row['type'])
            group=groups.setdefault(key,dict(sku=sku,fulfillment_type=row['type'],present=0,reserved=0))
            group['present']+=int(row['present'])
            group['reserved']+=int(row['reserved'])
        stock_groups=[]
        for group in groups.values():
            group['present_minus_reserved']=(
                group['present']-group['reserved']
                if group['present']>=group['reserved']
                else None
            )
            stock_groups.append(group)
        stock_groups.sort(key=lambda item:(item['sku'],item['fulfillment_type']))
        present_total=sum(item['present'] for item in stock_groups)
        reserved_total=sum(item['reserved'] for item in stock_groups)
        invalid_basis_groups=sum(item['present_minus_reserved'] is None for item in stock_groups)

        def matches(snapshot,reviewed_at_key,snapshot_key):
            return bool(
                config.get(reviewed_at_key)
                and config.get(snapshot_key)==snapshot['sha256']
            )

        document=dict(
            schema='ozon-live-scope-review-v1',
            exported_at=now(),
            external_execution_allowed=False,
            acceptance_scope=self._acceptance_scope(config, orders, stock),
            scope=dict(
                market='RU',
                fulfillment_modes=config['fulfillment_modes'],
                lookback_days=config['lookback_days'],
                orders=dict(
                    coverage_days=coverage_days,
                    request_window=order_request_window(orders['data']),
                    observed_at=orders['observed_at'],
                    fresh=self._fresh(orders,config),
                    sha256=orders['sha256'],
                    raw_record_count=len(orders['data']['records']),
                    unique_posting_count=len(unique_orders),
                    duplicate_record_count=len(orders['data']['records'])-len(unique_orders),
                    statuses=[
                        dict(raw=status,zh=STATUS_ZH.get(status,'待翻译校对：'+status),count=count)
                        for status,count in sorted(statuses.items())
                    ],
                    sku_quantities=[
                        dict(sku=sku,quantity=quantity)
                        for sku,quantity in sorted(quantities.items())
                    ],
                ),
                stock=dict(
                    observed_at=stock['observed_at'],
                    fresh=self._fresh(stock,config),
                    sha256=stock['sha256'],
                    product_count=len(stock['data']['records']),
                    stock_row_count=len(stock_rows),
                    sku_count=len({item['sku'] for item in stock_groups}),
                    fulfillment_types=sorted({item['fulfillment_type'] for item in stock_groups}),
                    candidates=dict(
                        present=dict(total=present_total,definition='原始 present 合计'),
                        reserved=dict(total=reserved_total,definition='原始 reserved 合计；不是可售数'),
                        present_minus_reserved=dict(
                            total=(present_total-reserved_total if invalid_basis_groups==0 else None),
                            definition='逐 SKU/履约范围计算 present − reserved 后再汇总',
                            invalid_group_count=invalid_basis_groups,
                        ),
                    ),
                    groups=stock_groups,
                ),
            ),
            confirmations=dict(
                orders=dict(
                    confirmed=effective['orders_scope_confirmed'],
                    review_recorded=config['orders_scope_confirmed'],
                    matches_current_snapshot=matches(
                        orders,'orders_scope_reviewed_at','orders_scope_review_snapshot'
                    ),
                    reviewed_at=config.get('orders_scope_reviewed_at'),
                    reviewed_snapshot_sha256=config.get('orders_scope_review_snapshot'),
                ),
                stock=dict(
                    basis=effective['stock_basis'],
                    review_recorded=config['stock_basis']!='unconfirmed',
                    confirmed=effective['stock_basis']!='unconfirmed',
                    matches_current_snapshot=matches(
                        stock,'basis_reviewed_at','basis_review_snapshot'
                    ),
                    reviewed_at=config.get('basis_reviewed_at'),
                    reviewed_snapshot_sha256=config.get('basis_review_snapshot'),
                ),
            ),
            decisions_required=[
                dict(
                    id='orders_scope',
                    question=f'{window_label}、{modes} 范围和去重发货单/SKU/数量是否与卖家后台一致？',
                ),
                dict(
                    id='stock_basis',
                    question='卖家后台“可售”与 present − reserved、present，还是暂不确认一致？',
                    choices=['present_minus_reserved','present_is_available','unconfirmed'],
                ),
            ],
            privacy='不含凭据、买家身份、订单号、商品名称、网页正文或素材字节；只保留汇总、快照哈希和确认状态。',
            limitation='核对包不替操作者确认订单范围或库存口径，也不表示平台已验收、可发货、可采购或可发布。',
        )
        return {
            'filename':'ozon-live-scope-review.json',
            'content':json.dumps(document,ensure_ascii=False,indent=2),
        }

    def _current_message(self, event, config, snapshots):
        connection=config['connection_id'];order_prefix='order:'+connection+':'
        if event.startswith(order_prefix):
            snapshot=snapshots['orders']
            if not self._fresh(snapshot,config):return None,'waiting_fresh_data',None
            posting=event[len(order_prefix):];record=next((x for x in snapshot['data']['records'] if x['posting_number']==posting),None)
            if not record or record['status'] not in PENDING:return None,'order_no_longer_pending',snapshot['sha256']
            lines=['Ozon 俄罗斯｜新发现待处理发货单',f"店铺：{config['store_label']}",f"发货单：{posting}",f"平台状态：{record['status']}",f"来源核对时间：{snapshot['observed_at']}"]
            lines.extend(f"SKU {p['offer_id'] or p['sku']} × {p['quantity']}"for p in record['products'][:12])
            lines.append('来源：Ozon Seller API，只读同步。未执行发货。')
            return '\n'.join(lines),None,snapshot['sha256']
        if event.startswith('stock:'+connection+':'):
            snapshot=snapshots['stock']
            if not self._fresh(snapshot,config):return None,'waiting_fresh_data',None
            entity=event[len('stock:'+connection+':'):].rsplit(':',2)[0]
            row=next((x for x in self._stock_rows(snapshot['data'],config) if x['key']==entity),None)
            if not row or row['available'] is None or row['available']>config['low_stock_threshold']:return None,'stock_no_longer_low',snapshot['sha256']
            text='\n'.join(['Ozon 俄罗斯｜库存预警',f"店铺：{config['store_label']}",f"SKU：{row['offer_id'] or row['sku'] or row['product_id']}",f"范围：{row['type']} 汇总（非单仓）",f"核对口径的可售数：{row['available']}；提醒阈值：{config['low_stock_threshold']}",f"来源时间：{snapshot['observed_at']}",'建议核对补货；未推断确定采购量，未修改库存。'])
            return text,None,snapshot['sha256']
        return None,'unknown_notification_event',None

    def test_feishu(self):
        with self.config_lock, self.core.atomic() as db:
            config=self.config()
            if not config.get('feishu_webhook') or not config.get('feishu_target_label'):raise ValueError('configure_feishu_target_first')
            ident=str(uuid.uuid4());at=now()
            message='电商工作台｜连接测试\n这是一条由你在本机配置页触发的测试消息。\n接收目标标签：'+config['feishu_target_label']+'\n未包含客户信息，未执行店铺操作。'
            claim={'message_sha256':digest(message),'source_snapshot_sha256':None}
            db.execute('INSERT INTO live_outbox VALUES (?,?,?,?,?,?,?,?,?)',
                       (ident,'test:'+ident,config['connection_id'],self.channel(config),'sending',message,at,at,canonical(claim)))
        return self._send_notification(ident, config, message, claim, test=True)

    def dispatch(self, ident=None):
        with self.config_lock:
            config=self.config()
            if not config['notifications_enabled']:
                return {'status':'disabled','code':None}
            with self.core.atomic() as db:
                connection=config.get('connection_id','')
                snapshots=self._snapshots(connection,('orders','stock'))
                effective=self._effective_config(config,snapshots['orders'],snapshots['stock'])
                if not effective['notifications_enabled']:
                    return {'status':'disabled','code':'scope_review_stale'}
                if not config['feishu_test_verified']:
                    return {'status':'disabled','code':None}
                query=("SELECT id,channel,event_key FROM live_outbox WHERE connection=? AND status='pending' "
                       "AND event_key NOT LIKE 'test:%'")
                args=[connection]
                if ident:query+=' AND id=?';args.append(ident)
                row=db.execute(query+' ORDER BY created LIMIT 1',args).fetchone()
                if not row:return {'status':'nothing_pending'}
                claimed_id,channel,event=row
                if channel!=self.channel(config):
                    error='channel_changed_no_retarget'
                else:
                    message,error,source_sha=self._current_message(event,effective,snapshots)
                if error=='waiting_fresh_data':return {'status':error}
                if error:
                    db.execute("UPDATE live_outbox SET status='failed',updated=?,receipt=? WHERE id=?",
                               (now(),canonical({'code':error}),claimed_id))
                    return {'status':'failed','code':error}
                claim={'message_sha256':digest(message),'source_snapshot_sha256':source_sha}
                db.execute("UPDATE live_outbox SET status='sending',updated=?,message=?,receipt=? WHERE id=?",
                           (now(),message,canonical(claim),claimed_id))
        return self._send_notification(claimed_id, config, message, claim)

    def _send_notification(self, ident, config, message, claim, *, test=False):
        try:
            result=feishu_sender.send(config['feishu_webhook'],config.get('feishu_signing_secret',''),message)
            status=delivery_state('sending',result['outcome'])
        except Exception:
            # The transport may already have written. Never retry an unproven outcome.
            result={'outcome':'uncertain','code':'feishu_delivery_unknown'}
            status=delivery_state('sending',result['outcome'])
        result.update(claim)
        with self.config_lock:
            with self.core.db() as db:
                updated=db.execute("UPDATE live_outbox SET status=?,updated=?,receipt=? WHERE id=? AND status='sending'",
                                   (status,now(),canonical(result),ident))
                if not updated.rowcount:
                    return {'id':ident,'status':'unknown','code':'delivery_claim_no_longer_current'}
            if test and status=='sent':
                fresh=self.config()
                if (fresh.get('connection_id')==config['connection_id']
                        and self.channel(fresh)==self.channel(config)
                        and fresh.get('feishu_signing_secret','')==config.get('feishu_signing_secret','')):
                    fresh['feishu_test_verified']=True
                    self._save(fresh)
        return {'id':ident,'status':status,'code':result['code']}

    def start_timer(self):
        if self.timer and self.timer.is_alive():return
        self._stop.clear()
        def run():
            while not self._stop.wait(15):
                try:
                    config=self.config()
                    if config.get('sync_enabled'):
                        with self.core.db() as db:row=db.execute('SELECT started FROM live_jobs ORDER BY started DESC LIMIT 1').fetchone()
                        if not row or (datetime.now(timezone.utc)-datetime.fromisoformat(row[0])).total_seconds()>=config['interval_seconds']:self.start_sync(automatic=True)
                    self.dispatch()
                except Exception:pass  # Public status/outbox retains prior result; never print secrets.
        self.timer=threading.Thread(target=run,daemon=True,name='commerce-live-sync-clock');self.timer.start()

    def stop(self):
        self._stop.set()
        if self.timer and self.timer.is_alive():self.timer.join(2)

    def new_setup_ticket(self):
        ticket=secrets.token_urlsafe(32);self.tickets[ticket]=time.monotonic()+120;return ticket

    def consume_ticket(self, ticket):
        deadline=self.tickets.pop(ticket,None)
        return deadline is not None and deadline>=time.monotonic()

    def open_setup(self, origin):
        url=origin+'/setup?ticket='+self.new_setup_ticket()
        opened=webbrowser.open(url)
        return {'opened':bool(opened),'message':'本机配置页已请求打开，密钥只在该页面填写。'}
