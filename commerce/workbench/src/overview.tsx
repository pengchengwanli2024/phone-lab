import { useEffect, useRef, useState } from 'react';
import { api, errorText } from './api';
import type { CaseItem, LiveStatus, OpsAlert, Product, Task } from './types';
import type { StoreScopeCatalog } from './store-scopes';
import { skuText } from './store-display';
import { Badge, Button, Empty, ErrorNotice, Icon, Status } from './ui';
import { useAttention } from './attention';
import { linkedAttentionTasks, type AttentionItem } from './attention-state';
import { Followups } from './followups';
import type { FollowupAction } from './followup-state';
import { DashboardChart, DashboardPanel, InventoryAndAlerts, OperatingHints, ProductProgress, RecentTasks, type OperatingHint } from './overview-widgets';
import {OverviewCommand} from './overview-command';
import {splitInProgress,type DispatchRead,type Read} from './overview-command-state';
import './overview-dashboard.css';
import { StatisticsSync } from './operating-charts';
import { OverviewMetrics, type Dashboard, type OrderSnapshot } from './overview-statistics';
import type { ListingTarget } from './listing-observation';
import { readCasePipeline, targetDirectory, type CasePipeline, type TargetDirectory } from './overview-pipeline';
import { M1CockpitPanel } from './m1-cockpit-panel';
import { NorthStarScorecardPanel } from './north-star-scorecard-panel';

/** Bounded so one visit never fans out into an unbounded number of product reads. */
export const PRODUCT_PREVIEW=2, PRODUCT_LIMIT=12;

interface OverviewData { stores?: StoreScopeCatalog; directory?: TargetDirectory; dashboard?: Dashboard; orders?: OrderSnapshot; tasks?: Task[]; cases?: CaseItem[]; alerts?: OpsAlert[]; alertsComplete?:boolean; live?: OverviewLive; errors: string[] }
export type OverviewNotice = { id: string; category: string; title: string; detail: string; target: string; sourceLabel: string; actionLabel: string; caseId?: string; status?: string; attentionId?: string };
/** Running work stays visible, but is not presented as a decision waiting for a person. */
export function overviewWorkQueue(tasks: Task[] | undefined, items: AttentionItem[], alerts: OpsAlert[] | undefined) {
  const notices: OverviewNotice[] = [], inProgress: Task[] = [];
  const linked = linkedAttentionTasks(items);
  for (const task of tasks || []) {
    if (linked.has(task.id)) continue;
    if (['queued', 'running'].includes(task.status)) { inProgress.push(task); continue; }
    if (['failed', 'interrupted', 'unknown', 'needs_input', 'awaiting_input', 'review', 'awaiting_review'].includes(task.status)) notices.push({ id: task.id, category: ['failed', 'interrupted'].includes(task.status) ? 'failed' : task.status === 'unknown' ? 'unknown' : ['needs_input', 'awaiting_input'].includes(task.status) ? 'input' : 'review', title: task.input.title || '共享任务', detail: '', target: 'tasks', sourceLabel: '共享任务', actionLabel: '查看任务', caseId: task.input.organization_case, status: task.status });
  }
  const actions: Record<string, string> = { unknown: '核对原结果', failed: '查看原记录', review: '继续审阅', input: '补充资料' };
  for (const item of items) notices.push({ id: item.id, category: item.kind, title: item.title, detail: item.detail, target: '', sourceLabel: item.source === 'research' ? '研究记录' : item.source === 'followup' ? '复查记录' : '模型记录', actionLabel: actions[item.kind], attentionId: item.id });
  for (const alert of alerts || []) if (alert.status !== 'resolved') notices.push({ id: alert.id, category: alert.status === 'suspended' || alert.kind === 'data_stale' ? 'stale' : 'input', title: alert.title, detail: [skuText(alert.sku), alert.detail].filter(Boolean).join(' · '), target: 'alerts', sourceLabel: ['经营提醒', alert.store_id].filter(Boolean).join(' · '), actionLabel: '核对提醒' });
  const order = ['failed', 'unknown', 'partial', 'stale', 'review', 'input'];
  notices.sort((a, b) => order.indexOf(a.category) - order.indexOf(b.category));
  return { notices, inProgress };
}
interface OverviewLive extends LiveStatus { stock_basis?: string }
export function Overview({ demo, navigate, active = true, onThread, onResearch, onListing, onProduct }: { demo: boolean; navigate: (tab: string, caseId?: string) => void; active?: boolean; onThread: (id: string) => void; onResearch: (id: string) => void; onListing?: (target: ListingTarget) => void; onProduct?: (caseId: string, section?: string) => void }) {
  const attention = useAttention(demo, active);
  const [followupId,setFollowupId] = useState<string|null>(null);
  const [opening, setOpening] = useState(''), [openError, setOpenError] = useState('');
  const [data, setData] = useState<OverviewData>({ errors: [] }), [loading, setLoading] = useState(true), [filter, setFilter] = useState('all'), [time, setTime] = useState('');
  const version = useRef(0);
  const [dispatch,setDispatch]=useState<Read<DispatchRead>>({state:'loading'});
  const [expanded,setExpanded]=useState(false),[caseDetails,setCaseDetails]=useState<Record<string,Product|null>>({});
  const [pipelines,setPipelines]=useState<Record<string,CasePipeline>>({}),[allProducts,setAllProducts]=useState(false);
  const [m1Open,setM1Open]=useState(false);
  const [scorecardOpen,setScorecardOpen]=useState(false);
  const requested=useRef(new Set<string>());
  async function loadProducts(items:CaseItem[],directory:TargetDirectory|undefined,revision:number){
    const fresh=items.filter(item=>!requested.current.has(item.id));if(!fresh.length)return;
    for(const item of fresh)requested.current.add(item.id);
    const [details,paths]=await Promise.all([Promise.allSettled(fresh.map(item=>api<Product>('commerce_workspace_get',{case_id:item.id}))),Promise.all(fresh.map(item=>readCasePipeline(api,item.id,directory||null)))]);
    if(revision!==version.current)return;
    setCaseDetails(previous=>({...previous,...Object.fromEntries(fresh.map((item,index)=>[item.id,details[index].status==='fulfilled'?details[index].value:null]))}));
    setPipelines(previous=>({...previous,...Object.fromEntries(fresh.map((item,index)=>[item.id,paths[index]]))}));
  }
  function showAllProducts(){setAllProducts(true);void loadProducts((data.cases||[]).slice(0,PRODUCT_LIMIT),data.directory,version.current);}
  function selectFilter(value:string){setFilter(value);setExpanded(false)}
  async function load() {
    const revision = ++version.current; setLoading(true); setDispatch({state:'loading'});
    void api<DispatchRead>('commerce_task_dispatch_get').then(value=>{if(revision===version.current)setDispatch({state:'ready',value});},()=>{if(revision===version.current)setDispatch({state:'failed'});});
    // Store names are a display aid only: when unread, the exact store reference is shown instead.
    const storeNames = api<StoreScopeCatalog>('commerce_store_scope_list', { demo }).catch(() => undefined);
    const plansPromise = api<Parameters<typeof targetDirectory>[0]>('commerce_listing_directory', { demo, offset: 0, limit: 25 });
    const results = await Promise.allSettled([
      api<Dashboard>('commerce_dashboard', { demo }), api<{ tasks: Task[] }>('commerce_task_list'),
      api<{ items: CaseItem[] }>('commerce_workspace_list'), api<{ alerts: OpsAlert[] }>('commerce_live_alerts'),
      api<{ alerts: OpsAlert[] }>('commerce_ops_list', { demo }), api<OverviewLive>('commerce_live_status'),
      api<OrderSnapshot>('commerce_orders_list', { demo }),
    ]);
    const stores = await storeNames;
    if (revision !== version.current) return;
    const [dashboard, tasks, cases, liveAlerts, opsAlerts, live, orders] = results;
    const names = ['经营数据', '共享任务', '商品工作项', '店铺提醒', '导入提醒', '连接状态', '发货单统计'];
    const baseErrors = results.flatMap((r, i) => r.status === 'rejected' ? [names[i]] : []);
    const current = cases.status === 'fulfilled' ? cases.value.items.filter(c => c.synthetic === demo) : undefined;
    setData({ stores, directory: undefined, dashboard: dashboard.status === 'fulfilled' ? dashboard.value : undefined, tasks: tasks.status === 'fulfilled' ? tasks.value.tasks : undefined, cases: current, live: live.status === 'fulfilled' ? live.value : undefined,
      orders: orders.status === 'fulfilled' ? orders.value : undefined,
      alerts: [...(!demo&&liveAlerts.status==='fulfilled'?liveAlerts.value.alerts:[]),...(opsAlerts.status==='fulfilled'?opsAlerts.value.alerts:[])],
      alertsComplete:(demo||liveAlerts.status==='fulfilled')&&opsAlerts.status==='fulfilled',
      errors: baseErrors,
    });
    setTime(new Date().toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit' })); setLoading(false);
    setCaseDetails({});setPipelines({});requested.current=new Set();
    let directory: TargetDirectory | undefined;
    try {
      const plansValue = await plansPromise;
      if (revision !== version.current) return;
      directory = targetDirectory(plansValue);
      setData(previous => ({ ...previous, directory }));
    } catch {
      if (revision !== version.current) return;
      setData(previous => ({ ...previous, errors: previous.errors.includes('上架方案目录') ? previous.errors : [...previous.errors, '上架方案目录'] }));
    }
    await loadProducts((current || []).slice(0,allProducts?PRODUCT_LIMIT:PRODUCT_PREVIEW),directory,revision);
  }
  useEffect(() => { if (active) { setOpenError(''); void load(); } return () => { version.current++; }; }, [demo, active]);
  async function openNotice(notice: OverviewNotice) {
    // A shared task opens its own receipt; the product stays reachable from that receipt.
    if (!notice.attentionId) { navigate(notice.target, notice.target === 'tasks' ? notice.id : notice.caseId); return; }
    if (opening) return;
    setOpening(notice.attentionId); setOpenError('');
    try {
      const action = await attention.target(notice.attentionId);
      if (action.type === 'thread') onThread(action.id);
      else if (action.type === 'research') onResearch(action.id);
      else if(action.type==='followup')setFollowupId(action.id);
      else navigate('agent', action.id);
    } catch (failure) { setOpenError(errorText(failure)); }
    finally { setOpening(''); }
  }
  function openOriginal(action:FollowupAction) {
    if(action.type==='thread')onThread(action.id);
    else if(action.type==='research')onResearch(action.id);
    else if(action.type==='tasks')navigate('tasks');
    else navigate('agent',action.id);
  }
  const { notices, inProgress } = overviewWorkQueue(data.tasks, attention.items, data.alerts);
  const {running,parked}=splitInProgress(inProgress,dispatch);
  const visible = filter === 'all' ? notices : notices.filter(n => n.category === filter);
  const labels: Record<string, string> = { input: '待补充', review: '待审阅', failed: '失败 / 中断', partial: '部分完成', unknown: '结果未知', stale: '来源失效' };
  const unread = !data.tasks || !data.alertsComplete || !attention.complete;
  const emptyQueue=!loading&&!attention.loading&&!unread&&!attention.hasMore&&notices.length===0&&filter==='all';
  const needsRefresh=!demo&&!!data.live&&(!data.live.configured||!data.live.orders?.fresh||!data.live.stock?.fresh||data.dashboard?.sales_summary?.stale);
  const hints:OperatingHint[]=[];
  if(!demo&&data.live&&!data.live.configured)hints.push({id:'connect',title:'连接经营数据',detail:'接入店铺后读取订单、库存与销售分析。',icon:'store',action:()=>navigate('platforms')});
  else if(needsRefresh)hints.push({id:'fresh',title:'店铺资料待更新',detail:'当前快照缺失或已过期，请核对最新资料。',icon:'clock',action:()=>navigate('platforms')});
  if(data.dashboard?.pending)hints.push({id:'orders',title:'核对待处理发货单',detail:`当前已读快照中有 ${data.dashboard.pending} 条待处理发货单。`,icon:'cart',action:()=>navigate('orders')});
  if(!demo&&data.live?.stock_basis==='unconfirmed')hints.push({id:'stock',title:'确认库存执行口径',detail:'已保留平台原始库存；补货与提醒口径仍待确认。',icon:'box',action:()=>navigate('platforms')});
  const reviews=notices.filter(notice=>notice.category==='review').length;
  if(reviews)hints.push({id:'review',title:'查看待审阅事项',detail:`当前已读范围有 ${reviews} 项等待人工审阅。`,icon:'doc',action:()=>selectFilter('review')});
  const uncertain=notices.filter(notice=>notice.category==='unknown').length,failed=notices.filter(notice=>notice.category==='failed').length;
  if(uncertain)hints.push({id:'uncertain',title:'核对待确认的结果',detail:`${uncertain} 项执行结果尚未确认，可从原记录继续核对。`,icon:'clock',action:()=>selectFilter('unknown')});
  else if(failed)hints.push({id:'failed',title:'核对未完成的执行',detail:`${failed} 项执行未完成或已中断，可从原记录查看原因。`,icon:'clock',action:()=>selectFilter('failed')});
  if(!hints.length&&!loading)hints.push({id:'tasks',title:'继续当前商品工作',detail:'从商品工作区核对资料、成本和交付状态。',icon:'box',action:()=>navigate('workspace')});
  const platform=data.dashboard?.platforms.length===1?data.dashboard.platforms[0].name:'经营数据';
  const sales=data.dashboard?.sales_summary;
  return <div className="r-page r-dashboard" data-ai-page="overview" data-ai-context={JSON.stringify({source:demo?'local':sales?.stale?'stale':data.dashboard?.data_source==='ozon_api'?'live':data.dashboard?.data_source==='not_connected'?'unavailable':'local',filters:{platform:'all',store_id:'all',market:'all',...(sales?{date_from:sales.date_from,date_to:sales.date_to}:{})},source_refs:{...(sales?.source_sha256?{sales:sales.source_sha256}:{}),...(data.dashboard?.inventory?.source_sha256?{stock:data.dashboard.inventory.source_sha256}:{})},errors:data.errors})}>
    <header className="r-work-brief">
      <div className="r-page-heading r-dashboard-heading"><div><time className="r-work-date">{new Intl.DateTimeFormat('zh-CN',{month:'long',day:'numeric',weekday:'long'}).format(new Date())}</time><h1>今天的工作{demo&&<small className="r-inline-source">示例数据</small>}</h1><div className="r-dashboard-scope"><span><Icon name="store"/>{demo?'示例汇总':platform}{platform==='Ozon'?' · 俄罗斯站':''}</span>{sales&&<span><Icon name="clock"/>{sales.date_from} — {sales.date_to}</span>}<span className="r-dashboard-read-time">{time?`读取于 ${time}`:'正在读取当前资料'}</span>{needsRefresh&&data.live?.configured&&<Badge tone="warning">快照已过期</Badge>}</div></div><div className="r-dashboard-actions">{!demo&&<StatisticsSync active={active} completed={()=>void load()}/>}<Button icon="refresh" onClick={()=>{void load();void attention.refresh()}} disabled={loading||attention.loading}>刷新</Button></div></div>
      <OverviewCommand demo={demo} active={active} navigate={navigate}/>
    </header>
    <nav className="r-workflow-strip" aria-label="日常跨境业务主流程">
      <button type="button" className="r-workflow-step" onClick={()=>navigate('pipeline')}><span className="r-workflow-num" aria-hidden="true">01</span><span><strong>选品与研究</strong><small>筛选候选、研究与风险判定</small></span><Icon name="arrowRight"/></button>
      <button type="button" className="r-workflow-step" onClick={()=>navigate('workspace')}><span className="r-workflow-num" aria-hidden="true">02</span><span><strong>商品建档与成本</strong><small>{data.cases?`${data.cases.length} 个工作项 · 资料与测算`:'商品档案、报价与单件贡献'}</small></span><Icon name="arrowRight"/></button>
      <button type="button" className="r-workflow-step" onClick={()=>navigate('listing')}><span className="r-workflow-num" aria-hidden="true">03</span><span><strong>创意与上架准备</strong><small>素材核验、类目属性与检查</small></span><Icon name="arrowRight"/></button>
      <button type="button" className="r-workflow-step" onClick={()=>navigate('store-ops')}><span className="r-workflow-num" aria-hidden="true">04</span><span><strong>日营监控与履约</strong><small>{data.dashboard?.pending?`${data.dashboard.pending} 条待处理发货单`:'店铺快照、提醒与跨平台订单'}</small></span><Icon name="arrowRight"/></button>
    </nav>
    {data.errors.length>0&&<ErrorNotice>部分资料未读到：{data.errors.join('、')}。当前列表不完整，请刷新核对。</ErrorNotice>}<ErrorNotice>{attention.error||openError}</ErrorNotice>
    {needsRefresh&&!data.live?.configured&&<div className="r-dashboard-data-notice"><Icon name="info"/><span>{!data.live?.configured?'尚未连接店铺，经营指标等待接入。':'当前经营快照缺失或已过期，金额与库存保留原读取时间。'}</span><button onClick={()=>navigate('platforms')}>查看店铺数据<Icon name="chevronDown"/></button></div>}
    <div className="r-operating-desk">
      <div className="r-desk-work">
      <div className="r-dashboard-priorities" data-empty={emptyQueue}><DashboardPanel title="需要处理" icon="doc" action={<div className="r-dashboard-priority-actions"><Badge tone="blue">{unread?'资料不完整':'待办 '+notices.length+(attention.hasMore?'+':'')+' 项'}</Badge><button className="r-dashboard-text-link" onClick={()=>setFollowupId('')}><Icon name="clock"/>复查计划</button></div>}>
        {parked.length>0&&<div className="r-dashboard-running r-unassigned"><span><Icon name="info"/>待分派 {parked.length} 项 · 尚无执行者</span><button className="r-dashboard-text-link" onClick={()=>navigate('tasks')}>去任务中心<Icon name="chevronDown"/></button></div>}
        {!emptyQueue&&<div className="r-tabs r-dashboard-filters" role="group" aria-label="按待办状态筛选">{[['all','全部'],...Object.entries(labels)].map(([key,label])=><button key={key} aria-pressed={filter===key} onClick={()=>selectFilter(key)}>{label}</button>)}</div>}
        {visible.length>0&&<div className="r-work-queue-labels" aria-hidden="true"><span>任务与对象</span><span>状态</span><span>下一步</span></div>}
        {loading||attention.loading?<Empty>正在读取共享记录…</Empty>:visible.length?<div className={`r-notices ${expanded?'is-expanded':''}`}>{(expanded?visible:visible.slice(0,4)).map(n=><button key={n.id} className="r-notice" disabled={!!opening} onClick={()=>void openNotice(n)}><span className={`r-notice-symbol is-${n.category}`}><Icon name={n.category==='review'?'doc':n.category==='stale'?'store':'info'}/></span><div className="r-notice-body"><span className="r-notice-title">{n.title}</span>{n.detail&&<p>{n.detail}</p>}<small className="r-notice-reference">{n.sourceLabel}{n.caseId&&data.cases?.some(item=>item.id===n.caseId)?' · '+data.cases.find(item=>item.id===n.caseId)!.name:''}{notices.some(other=>other.id!==n.id&&other.title===n.title)?' · #'+n.id.slice(-8):''}</small></div><span className="r-notice-state">{n.status?<Status value={n.status}/>:<Badge tone={n.category==='stale'?'warning':'gray'}>{labels[n.category]}</Badge>}</span><span className="r-notice-action">{opening===n.attentionId?'读取中…':n.actionLabel}<Icon name="chevronDown"/></span></button>)}</div>:<Empty>{unread?'尚未完整读取待办，不能判断是否有待处理事项。':!data.live?.configured&&!demo?'当前没有已连接店铺的经营依据。可先接入店铺，或从商品研究开始。':'当前已读范围内没有此类待办。'}</Empty>}
        <div className="r-dashboard-priority-footer">{visible.length>4&&<button className="r-dashboard-text-link" onClick={()=>setExpanded(value=>!value)}>{expanded?'收起列表':`查看全部 ${visible.length} 项`}<Icon name="chevronDown"/></button>}{attention.hasMore&&<Button disabled={attention.moreBusy||attention.loading} onClick={()=>{setExpanded(true);void attention.more()}}>{attention.moreBusy?'正在读取…':'加载更多模型与研究事项'}</Button>}</div>
        {running.length>0&&<div className="r-dashboard-running"><span><Icon name="clock"/>{running.length} 项任务排队或运行中</span><button className="r-dashboard-text-link" onClick={()=>navigate('tasks')}>查看进度<Icon name="chevronDown"/></button></div>}
      </DashboardPanel></div>
      <ProductProgress stores={data.stores} cases={data.cases} details={caseDetails} pipelines={pipelines} all={allProducts} showAll={showAllProducts} collapse={()=>setAllProducts(false)} loading={loading} navigate={navigate} onListing={onListing} onProduct={onProduct}/>
    </div>
      <div className="r-desk-figures">
        <OverviewMetrics dashboard={data.dashboard} orders={data.orders} demo={demo} loading={loading} navigate={navigate}/>
        <DashboardChart key={demo?'demo':'store'} dashboard={data.dashboard} orders={data.orders} demo={demo} loading={loading} navigate={navigate}/>
      </div>
    </div>
    <div className="r-dashboard-activity"><RecentTasks tasks={data.tasks} navigate={navigate}/><OperatingHints items={hints.slice(0,3)}/></div>
    <details className="r-dashboard-analytics" onToggle={e=>setM1Open(e.currentTarget.open)}><summary><span><Icon name="store"/>M1 首款试销驾驶舱</span><span>核对 7 阶段就绪度与下一步<Icon name="chevronDown"/></span></summary>{m1Open&&<M1CockpitPanel active={active&&m1Open} embedded demo={demo} onNavigate={navigate}/>}</details>
    <details className="r-dashboard-analytics" onToggle={e=>setScorecardOpen(e.currentTarget.open)}><summary><span><Icon name="chart"/>北极星经营评分卡</span><span>核对 8 项 KPI 与 M1/M2/M3 放行门禁<Icon name="chevronDown"/></span></summary>{scorecardOpen&&<NorthStarScorecardPanel active={active&&scorecardOpen} embedded demo={demo} onNavigate={navigate}/>}</details>
    <details className="r-dashboard-analytics"><summary><span><Icon name="chart"/>经营统计与库存</span><span>查看库存口径与提醒<Icon name="chevronDown"/></span></summary><div className="r-dashboard-analytics-grid"><InventoryAndAlerts dashboard={data.dashboard} alerts={data.alerts} demo={demo} loading={loading} navigate={navigate}/></div></details>
    {followupId!==null&&<Followups demo={demo} followupId={followupId} close={()=>setFollowupId(null)} changed={()=>void attention.refresh()} openOriginal={openOriginal}/>}</div>;
}
