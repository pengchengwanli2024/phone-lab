import { useCallback, useEffect, useRef, useState } from 'react';
import { callTool, errorMessage } from './api';
import { Badge, Button, Dialog, Empty, ErrorNotice, Money, Panel } from './ui';

type LiveAlert = {
  id: string;
  title: string;
  detail: string;
  status: string;
  severity?: string;
  platform: string;
  store_id: string;
  market: string;
  sku?: string;
  order_id?: string;
  observed_at?: string;
  source_ref?: string;
  source_sha256?: string;
};
type OpsAlert = LiveAlert & {
  warehouse?: string;
  source?: string;
  rules?: { max_age_minutes: number; dispatch_warning_hours: number };
};
type OpsStockPlan = {
  store_id: string;
  warehouse: string;
  sku: string;
  observed_at?: string;
  plan: { status: string; velocity?: number; current_cover?: number; eligible_inbound?: number; suggested_qty?: number; inbound_note?: string };
};
type OpsResult = {
  alerts: OpsAlert[];
  stock_plans: OpsStockPlan[];
  observation_count: number;
  connection: { server_timer?: string };
  rules: { max_age_minutes: number; dispatch_warning_hours: number; overstock_days: number };
};
type OrderRow = {
  id: string;
  platform: string;
  market: string;
  store: string;
  store_id?: string;
  product: string;
  sku: string;
  amount: number | null;
  currency?: string;
  status: string;
  status_zh?: string;
  observed_at?: string;
  stale?: boolean;
  source_sha256?: string;
};

const PLATFORM_NAMES: Record<string, string> = { ozon: 'Ozon', tiktok: 'TikTok Shop', amazon: 'Amazon', mercado: 'Mercado Libre', temu: 'Temu' };
const LIVE_STATUSES: Record<string, string> = { active: '待查看', acknowledged: '已阅', suspended: '已过期，待同步' };
const OPS_STATUSES: Record<string, string> = { active: '待查看', acknowledged: '已阅 · 未确认处理', resolved: '已由后续记录关闭', suspended: '数据陈旧 · 已挂起' };
const STOCK_FIELDS: Array<[string, string]> = [
  ['available', '当前可售库存'],
  ['sold_units', '观察期销量'],
  ['window_days', '观察天数'],
  ['lead_time_days', '到货交期（天）'],
  ['safety_days', '安全库存（天）'],
  ['pack_size', '每箱件数'],
  ['inbound_units', '确认在途数量（没有则填 0）'],
];

const INITIAL_FORM: Record<string, string> = {
  platform: 'ozon',
  market: 'RU',
  fulfillment: 'unknown',
  store_id: '',
  warehouse: '',
  sku: '',
  source_ref: '',
  observed_at: '',
  order_id: '',
  quantity: '',
  status: '',
  ship_by: '',
  available: '',
  sold_units: '',
  window_days: '',
  lead_time_days: '',
  safety_days: '',
  pack_size: '',
  inbound_units: '',
  inbound_due_at: '',
};

function clock(value?: string) {
  if (!value) return '未提供';
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? '未提供' : d.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
}

function downloadJson(content: string, filename: string) {
  const url = URL.createObjectURL(new Blob([content], { type: 'application/json;charset=utf-8' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export function AlertsPage({
  demo,
  onNavigate,
}: {
  demo: boolean;
  onNavigate: (tab: string) => void;
}) {
  const [liveAlerts, setLiveAlerts] = useState<LiveAlert[]>([]);
  const [liveBusy, setLiveBusy] = useState(false);
  const [liveError, setLiveError] = useState('');
  const [orderDialog, setOrderDialog] = useState<OrderRow | null>(null);

  const [opsDemo, setOpsDemo] = useState(false);
  const [opsResult, setOpsResult] = useState<OpsResult | null>(null);
  const [opsBusy, setOpsBusy] = useState(false);
  const [opsError, setOpsError] = useState('');
  const [opsNotice, setOpsNotice] = useState('');
  const [importing, setImporting] = useState(false);
  const [recordKind, setRecordKind] = useState<'order' | 'stock'>('order');
  const [form, setForm] = useState<Record<string, string>>(INITIAL_FORM);
  const [rules, setRules] = useState({ max_age_minutes: '60', dispatch_warning_hours: '24', overstock_days: '90' });
  const [savingRecord, setSavingRecord] = useState(false);
  const [savingRules, setSavingRules] = useState(false);

  const liveRevRef = useRef(0);
  const orderRevRef = useRef(0);
  const opsRevRef = useRef(0);
  const opsDemoRef = useRef(opsDemo);
  opsDemoRef.current = opsDemo;
  const demoRef = useRef(demo);
  demoRef.current = demo;
  const pendingEventRef = useRef<{ fingerprint: string; event_id: string } | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const loadLive = useCallback(async () => {
    const rev = ++liveRevRef.current;
    setLiveBusy(true);
    try {
      const r = await callTool<{ alerts?: LiveAlert[] }>('commerce_live_alerts', {});
      if (rev !== liveRevRef.current) return;
      setLiveAlerts(r.alerts || []);
      setLiveError('');
    } catch (e) {
      if (rev === liveRevRef.current) setLiveError('读取未完成：' + errorMessage(e));
    } finally {
      if (rev === liveRevRef.current) setLiveBusy(false);
    }
  }, []);

  const loadOps = useCallback(async (targetDemo?: boolean) => {
    const useDemo = targetDemo ?? opsDemoRef.current;
    const rev = ++opsRevRef.current;
    setOpsBusy(true);
    setOpsError('');
    try {
      const r = await callTool<OpsResult>('commerce_ops_list', { demo: useDemo });
      if (rev !== opsRevRef.current || useDemo !== opsDemoRef.current) return;
      setOpsResult(r);
      setRules({
        max_age_minutes: String(r.rules?.max_age_minutes ?? 60),
        dispatch_warning_hours: String(r.rules?.dispatch_warning_hours ?? 24),
        overstock_days: String(r.rules?.overstock_days ?? 90),
      });
    } catch (e) {
      if (rev === opsRevRef.current && useDemo === opsDemoRef.current) setOpsError('读取提醒失败：' + errorMessage(e));
    } finally {
      if (rev === opsRevRef.current && useDemo === opsDemoRef.current) setOpsBusy(false);
    }
  }, []);

  useEffect(() => {
    void loadLive();
    void loadOps();
    return () => {
      liveRevRef.current += 1;
      orderRevRef.current += 1;
      opsRevRef.current += 1;
    };
  }, [loadLive, loadOps]);

  async function ackLive(id: string) {
    setLiveBusy(true);
    setLiveError('');
    try {
      await callTool('commerce_live_ack', { alert_id: id });
      await loadLive();
    } catch (e) {
      setLiveError('读取未完成：' + errorMessage(e));
      setLiveBusy(false);
    }
  }

  async function openRelatedOrder(alert: LiveAlert) {
    if (demoRef.current) {
      setOrderDialog(null);
      setLiveError('读取未完成：请先切换到真实资料范围，再核对此店铺订单。');
      return;
    }
    const rev = ++orderRevRef.current;
    setLiveBusy(true);
    setLiveError('');
    try {
      const result = await callTool<{ orders?: OrderRow[] }>('commerce_orders_list', {
        demo: false,
        platform: alert.platform,
        store_id: 'all',
        market: alert.market,
        query: alert.order_id || '',
      });
      if (rev !== orderRevRef.current || demoRef.current) return;
      const matches = (result.orders || []).filter(
        o =>
          o.id === alert.order_id &&
          o.platform === alert.platform &&
          o.market === alert.market &&
          [o.store_id, o.store].includes(alert.store_id) &&
          o.source_sha256 === alert.source_sha256,
      );
      if (matches.length !== 1) {
        setOrderDialog(null);
        setLiveError('读取未完成：提醒来源已变化或订单范围不匹配，请刷新提醒后重新核对。');
        return;
      }
      setOrderDialog(matches[0]);
    } catch (e) {
      if (rev === orderRevRef.current) {
        setOrderDialog(null);
        setLiveError('读取未完成：' + errorMessage(e));
      }
    } finally {
      if (rev === orderRevRef.current) setLiveBusy(false);
    }
  }

  async function loadDemoRecords() {
    if (importing) return;
    opsDemoRef.current = true;
    setOpsDemo(true);
    setOpsBusy(true);
    setOpsNotice('');
    try {
      const now = new Date();
      const root = {
        platform: 'ozon',
        store_id: 'DEMO-OZON-RU',
        market: 'RU',
        fulfillment: 'FBS',
        warehouse: 'DEMO-WH',
        observed_at: now.toISOString(),
        source_ref: 'synthetic:local-example',
      };
      await callTool('commerce_ops_record', {
        demo: true,
        record: {
          ...root,
          event_id: crypto.randomUUID(),
          kind: 'order',
          data: { order_id: 'DEMO-ORDER-1', sku: 'DEMO-SKU-1', quantity: 2, status: 'awaiting_packaging', ship_by: new Date(now.getTime() + 3600000).toISOString() },
        },
      });
      await callTool('commerce_ops_record', {
        demo: true,
        record: {
          ...root,
          event_id: crypto.randomUUID(),
          kind: 'stock',
          data: { sku: 'DEMO-SKU-1', available: 10, sold_units: 60, window_days: 30, lead_time_days: 14, safety_days: 7, pack_size: 6, inbound_units: 0, inbound_due_at: null },
        },
      });
      await loadOps(true);
    } catch (e) {
      setOpsError('操作未完成：' + errorMessage(e));
      setOpsBusy(false);
    }
  }

  async function saveRecord(e: React.FormEvent) {
    e.preventDefault();
    if (savingRecord) return;
    for (const key of ['store_id', 'warehouse', 'sku', 'source_ref', 'observed_at']) {
      if (!form[key]?.trim()) {
        setOpsError('请填写店铺、仓库、SKU、核对时间和来源');
        return;
      }
    }
    setSavingRecord(true);
    setOpsError('');
    setOpsNotice('');
    try {
      const data =
        recordKind === 'order'
          ? {
              order_id: form.order_id,
              sku: form.sku,
              quantity: form.quantity === '' ? null : Number(form.quantity),
              status: form.status,
              ship_by: form.ship_by || null,
            }
          : {
              sku: form.sku,
              ...Object.fromEntries(STOCK_FIELDS.map(([key]) => [key, form[key] === '' ? null : Number(form[key])])),
              inbound_due_at: form.inbound_due_at || null,
            };
      const values = {
        platform: form.platform,
        store_id: form.store_id,
        market: form.market,
        fulfillment: form.fulfillment,
        warehouse: form.warehouse,
        observed_at: form.observed_at,
        source_ref: form.source_ref,
        kind: recordKind,
        data,
      };
      const fingerprint = JSON.stringify(values);
      if (pendingEventRef.current?.fingerprint !== fingerprint) {
        pendingEventRef.current = { fingerprint, event_id: crypto.randomUUID() };
      }
      const res = await callTool<{ status?: string }>('commerce_ops_record', {
        record: { event_id: pendingEventRef.current.event_id, ...values },
        demo: opsDemoRef.current,
      });
      setOpsNotice(
        res.status === 'duplicate'
          ? '相同记录已保存，没有重复提醒'
          : res.status === 'stored_history_only'
            ? '较旧记录已留档，当前状态保持较新记录'
            : '已保存来源并检查本地提醒',
      );
      await loadOps();
    } catch (err) {
      setOpsError('操作未完成：' + errorMessage(err));
    } finally {
      setSavingRecord(false);
    }
  }

  async function saveRules(e: React.FormEvent) {
    e.preventDefault();
    if (savingRules) return;
    setSavingRules(true);
    setOpsError('');
    setOpsNotice('');
    try {
      const payload = {
        max_age_minutes: rules.max_age_minutes === '' ? null : Number(rules.max_age_minutes),
        dispatch_warning_hours: rules.dispatch_warning_hours === '' ? null : Number(rules.dispatch_warning_hours),
        overstock_days: rules.overstock_days === '' ? null : Number(rules.overstock_days),
      };
      await callTool('commerce_ops_rules', { rules: payload, demo: opsDemoRef.current });
      setOpsNotice('本地规则已更新');
      await loadOps();
    } catch (err) {
      setOpsError('操作未完成：' + errorMessage(err));
    } finally {
      setSavingRules(false);
    }
  }

  async function importBatch(file: File | undefined) {
    if (!file || importing) return;
    const useDemo = opsDemoRef.current;
    const scope = useDemo ? '演示资料' : '手工资料';
    let processed = 0;
    let total = 0;
    setImporting(true);
    setOpsError('');
    setOpsNotice('');
    try {
      if (file.size > 100000) throw Error('文件过大，请分批导入');
      const parsed = JSON.parse(await file.text());
      const records = Array.isArray(parsed) ? parsed : [parsed];
      total = records.length;
      if (total > 50) throw Error('每批最多 50 条');
      for (const record of records) {
        await callTool('commerce_ops_record', { record, demo: useDemo });
        processed += 1;
      }
      setOpsNotice(`导入完成（${scope}）：已确认处理 ${processed} 条记录；相同事件不会重复保存。`);
    } catch (err) {
      setOpsError(`导入已停止（${scope}）：${errorMessage(err)}。已确认处理 ${processed}${total ? ` / ${total}` : ''} 条；已确认记录保留，其余记录尚未完成。请核对记录与事件标识后再决定是否继续，不会自动重试。`);
    } finally {
      setImporting(false);
      if (fileRef.current) fileRef.current.value = '';
      await loadOps(useDemo);
    }
  }

  async function exportOps() {
    try {
      const r = await callTool<{ content: string; filename: string }>('commerce_ops_export', { demo: opsDemoRef.current });
      downloadJson(r.content, r.filename);
      setOpsNotice('已导出来源记录与提醒历史');
    } catch (err) {
      setOpsError('操作未完成：' + errorMessage(err));
    }
  }

  function downloadTemplate() {
    const tpl = {
      event_id: '请填写唯一事件标识',
      platform: 'ozon',
      store_id: '请填写店铺标识',
      market: 'RU',
      fulfillment: 'unknown',
      warehouse: '请填写仓库',
      observed_at: '请填写带时区的实际核对时间',
      source_ref: '请填写来源链接或文件行号',
      kind: 'stock',
      data: { sku: '请填写SKU', available: null, sold_units: null, window_days: null, lead_time_days: null, safety_days: null, pack_size: null, inbound_units: null, inbound_due_at: null },
    };
    downloadJson(JSON.stringify(tpl, null, 2), 'commerce-observation-template.json');
  }

  return (
    <div className="r-page">
      <div className="r-page-heading">
        <div>
          <h1>经营提醒 {demo ? <Badge>示例数据</Badge> : null}</h1>
          <p className="muted">真实平台快照提醒与本地手工补录分别保存；已阅不代表已发货或补货。</p>
        </div>
        <div className="r-actions">
          <Button onClick={() => onNavigate('live')}>Ozon 经营</Button>
          <Button onClick={() => onNavigate('store-ops')}>日常运营台</Button>
        </div>
      </div>

      <section className="card r-panel live-alerts">
        <header>
          <h2>真实订单与库存提醒</h2>
          <Button onClick={() => void loadLive()} disabled={liveBusy}>{liveBusy ? '刷新中…' : '刷新真实提醒'}</Button>
        </header>
        <ErrorNotice>{liveError}</ErrorNotice>
        <p className="muted">来源为 Ozon 只读快照。已阅不代表已发货或补货；来源过期时提醒挂起。</p>
        {liveAlerts.length === 0 ? (
          <Empty>暂无已保存的真实提醒。尚未接入或库存口径未确认时，不代表店铺没有订单或库存正常。</Empty>
        ) : (
          <div className="adoption-form">
            {liveAlerts.map(a => (
              <article key={a.id} className="adoption-item">
                <div className="r-actions">
                  <strong>{a.title}</strong>
                  <Badge tone={a.status === 'active' ? 'warning' : 'gray'}>{LIVE_STATUSES[a.status] || a.status}</Badge>
                </div>
                <p>{a.detail}</p>
                <p className="muted">{a.order_id || a.sku} · {a.store_id} · 来源 {clock(a.observed_at)}</p>
                <details>
                  <summary>查看来源证据</summary>
                  <p className="muted">
                    {a.source_ref || '未记录'}
                    <br />来源时间：{a.observed_at || '未记录'}
                    <br />SHA-256：{a.source_sha256 || '未记录'}
                  </p>
                </details>
                <div className="r-actions">
                  {a.order_id && (
                    <Button onClick={() => void openRelatedOrder(a)} disabled={liveBusy}>查看关联订单</Button>
                  )}
                  {a.status === 'active' && (
                    <Button onClick={() => void ackLive(a.id)} disabled={liveBusy}>标为已阅</Button>
                  )}
                </div>
              </article>
            ))}
          </div>
        )}
      </section>

      <details id="store-local-operations" className="card r-panel">
        <summary>补录资料与提醒规则</summary>
        <div className="adoption-form" style={{ marginTop: 12 }}>
          <p className="muted">{opsDemo ? '演示资料' : '手工核对或导入资料 · 与平台快照分别保存'}</p>
          <div className="adoption-actions">
            <label>
              <span>资料范围</span>
              <select
                value={opsDemo ? 'demo' : 'manual'}
                disabled={importing}
                onChange={e => {
                  const next = e.target.value === 'demo';
                  opsDemoRef.current = next;
                  setOpsDemo(next);
                  setOpsResult(null);
                  void loadOps(next);
                }}
              >
                <option value="manual">手工资料 · 独立来源</option>
                <option value="demo">演示资料</option>
              </select>
            </label>
            <Button onClick={() => void loadOps()} disabled={opsBusy}>刷新提醒</Button>
            <Button onClick={() => void loadDemoRecords()} disabled={importing || opsBusy}>载入演示订单与库存</Button>
            <Button onClick={() => void exportOps()}>导出提醒与来源证据</Button>
          </div>
          {importing && <p role="status" className="muted">正在导入当前资料范围，完成前请保留当前范围。</p>}
          <ErrorNotice>{opsError}</ErrorNotice>
          {opsNotice && <div className="adoption-notice" role="status">{opsNotice}</div>}

          {!opsResult ? (
            <Empty>读取本地提醒中…</Empty>
          ) : (
            <>
              {opsResult.alerts.length > 0 && (
                <div className="r-actions">
                  <Badge tone="warning">待查看 {opsResult.alerts.filter(a => a.status === 'active').length}</Badge>
                  <Badge>已阅 {opsResult.alerts.filter(a => a.status === 'acknowledged').length}</Badge>
                  <Badge>已挂起 {opsResult.alerts.filter(a => a.status === 'suspended').length}</Badge>
                </div>
              )}
              <p className="muted">
                后台时钟：{opsResult.connection?.server_timer === 'running' ? '运行中，每 60 秒复核已存资料' : '尚未启动'} · {opsResult.observation_count} 条最新记录。
              </p>
              {opsResult.alerts.length === 0 ? (
                <Empty>尚无提醒。没有导入数据时，不代表店铺没有订单或库存正常。</Empty>
              ) : (
                opsResult.alerts.map(a => (
                  <article key={a.id} className="adoption-item">
                    <div className="r-actions">
                      <strong>{a.title}</strong>
                      <Badge tone={a.severity === 'P0' ? 'warning' : 'blue'}>{a.severity}</Badge>
                      <Badge>{OPS_STATUSES[a.status] || a.status}</Badge>
                    </div>
                    <p>{a.detail}</p>
                    <p className="muted">
                      {a.platform} · {a.store_id} · {a.market} · 仓库 {a.warehouse} · SKU {a.sku}
                      {a.order_id ? ` · 订单 ${a.order_id}` : ''} · 观察时间：{clock(a.observed_at)}
                    </p>
                    {a.status === 'active' && (
                      <Button onClick={async () => { await callTool('commerce_ops_ack', { alert_id: a.id, demo: opsDemoRef.current }); await loadOps(); }}>
                        标为已阅
                      </Button>
                    )}
                  </article>
                ))
              )}

              {opsResult.stock_plans.length > 0 && (
                <Panel title="补货测算依据">
                  {opsResult.stock_plans.map((x, idx) => (
                    <div key={`${x.store_id}-${x.sku}-${idx}`} className="adoption-item">
                      <strong>{x.store_id} / {x.warehouse} / {x.sku}</strong>
                      <p>
                        {x.plan.status === 'CALCULATED'
                          ? `日均 ${x.plan.velocity} 件；记录时覆盖 ${x.plan.current_cover} 天；可扣减在途 ${x.plan.eligible_inbound} 件；整箱建议 ${x.plan.suggested_qty} 件。`
                          : '数据不足，补货数量保持未知。'}
                      </p>
                      <p className="muted">{x.plan.inbound_note || '在途为显式填写的零，按输入销量窗口外推。'} 来源时间 {clock(x.observed_at)}。测算草稿，不会下采购单。</p>
                    </div>
                  ))}
                </Panel>
              )}
            </>
          )}

          <details id="ops-manual-tools">
            <summary>手工补录与本地规则</summary>
            <div className="adoption-form" style={{ marginTop: 10 }}>
              <div className="r-actions">
                <Button primary={recordKind === 'order'} onClick={() => setRecordKind('order')}>记录订单</Button>
                <Button primary={recordKind === 'stock'} onClick={() => setRecordKind('stock')}>记录库存</Button>
              </div>
              <form onSubmit={e => void saveRecord(e)} noValidate className="adoption-form">
                <div className="adoption-grid">
                  {([
                    ['store_id', '店铺标识 / 别名'],
                    ['warehouse', '库存 / 发货仓库标识'],
                    ['market', '国家站点'],
                    ['platform', '平台标识（如 ozon）'],
                    ['sku', 'SKU'],
                    ['observed_at', '本次实际核对时间（带时区）'],
                    ['source_ref', '来源链接 / 文件名与行号 / 截图索引'],
                  ] as const).map(([key, label]) => (
                    <label key={key}>
                      <span>{label}</span>
                      <input value={form[key] || ''} onChange={e => setForm(prev => ({ ...prev, [key]: e.target.value }))} />
                    </label>
                  ))}
                  <label>
                    <span>履约方式</span>
                    <select value={form.fulfillment} onChange={e => setForm(prev => ({ ...prev, fulfillment: e.target.value }))}>
                      <option value="unknown">待确认</option>
                      <option value="FBO">FBO</option>
                      <option value="FBS">FBS</option>
                      <option value="realFBS">realFBS</option>
                      <option value="other">其它平台方式</option>
                    </select>
                  </label>
                  {recordKind === 'order' ? (
                    <>
                      <label><span>订单 / 发货单号</span><input value={form.order_id} onChange={e => setForm(prev => ({ ...prev, order_id: e.target.value }))} /></label>
                      <label><span>该 SKU 数量</span><input type="number" min={1} step={1} value={form.quantity} onChange={e => setForm(prev => ({ ...prev, quantity: e.target.value }))} /></label>
                      <label>
                        <span>核对到的订单状态</span>
                        <select value={form.status} onChange={e => setForm(prev => ({ ...prev, status: e.target.value }))}>
                          <option value="">请选择</option>
                          <option value="paid">已支付</option>
                          <option value="awaiting_packaging">待备货</option>
                          <option value="awaiting_dispatch">待发货</option>
                          <option value="shipped">已发货</option>
                          <option value="cancelled">已取消</option>
                          <option value="completed">已完成</option>
                        </select>
                      </label>
                      <label><span>来源中的发货截止时间（未知可留空）</span><input value={form.ship_by} onChange={e => setForm(prev => ({ ...prev, ship_by: e.target.value }))} /></label>
                    </>
                  ) : (
                    <>
                      {STOCK_FIELDS.map(([key, label]) => (
                        <label key={key}>
                          <span>{label}</span>
                          <input type="number" min={0} step={1} value={form[key] || ''} onChange={e => setForm(prev => ({ ...prev, [key]: e.target.value }))} />
                        </label>
                      ))}
                      <label><span>在途预计到达时间（有在途时填写，带时区）</span><input value={form.inbound_due_at} onChange={e => setForm(prev => ({ ...prev, inbound_due_at: e.target.value }))} /></label>
                    </>
                  )}
                </div>
                <div className="r-actions">
                  <Button primary type="submit" disabled={savingRecord}>{savingRecord ? '保存中…' : '保存并检查提醒'}</Button>
                  <Button onClick={() => setForm(prev => ({ ...prev, observed_at: new Date().toISOString() }))}>使用当前核对时间</Button>
                  <Button onClick={downloadTemplate}>下载标准模板</Button>
                  <Button onClick={() => fileRef.current?.click()} disabled={importing}>导入记录</Button>
                  <input ref={fileRef} type="file" accept=".json,application/json" hidden aria-label="导入观察记录 JSON" onChange={e => void importBatch(e.target.files?.[0])} />
                </div>
              </form>

              <form onSubmit={e => void saveRules(e)} noValidate className="adoption-form">
                <h3>本地提醒规则（可调整）</h3>
                <div className="adoption-grid">
                  <label><span>数据有效期（分钟）</span><input type="number" min={1} step={1} value={rules.max_age_minutes} onChange={e => setRules(prev => ({ ...prev, max_age_minutes: e.target.value }))} /></label>
                  <label><span>临近发货预警提前（小时）</span><input type="number" min={1} step={1} value={rules.dispatch_warning_hours} onChange={e => setRules(prev => ({ ...prev, dispatch_warning_hours: e.target.value }))} /></label>
                  <label><span>积压复核覆盖天数</span><input type="number" min={1} step={1} value={rules.overstock_days} onChange={e => setRules(prev => ({ ...prev, overstock_days: e.target.value }))} /></label>
                </div>
                <div className="r-actions">
                  <Button type="submit" disabled={savingRules}>保存规则并重新检查</Button>
                </div>
              </form>
            </div>
          </details>
        </div>
      </details>

      {orderDialog && (
        <Dialog title={`订单详情 · ${orderDialog.id}`} close={() => setOrderDialog(null)}>
          <div className="adoption-form">
            <p>{PLATFORM_NAMES[orderDialog.platform] || orderDialog.platform} · {orderDialog.market} · {orderDialog.store}</p>
            <p><strong>{orderDialog.product}</strong> · {orderDialog.sku}</p>
            <p>订单金额：<Money value={orderDialog.amount} currency={orderDialog.currency} /> · {orderDialog.status_zh || orderDialog.status}</p>
            <p className="muted">平台只读快照 · {clock(orderDialog.observed_at)}</p>
            {orderDialog.stale && <div className="alert" role="status">订单快照已过期，请核对最新状态。</div>}
            <details>
              <summary>来源与原始状态</summary>
              <dl>
                <dt>平台原状态</dt><dd>{orderDialog.status}</dd>
                <dt>原始时间</dt><dd>{orderDialog.observed_at || '未记录'}</dd>
                {orderDialog.source_sha256 && <><dt>SHA-256</dt><dd><code>{orderDialog.source_sha256}</code></dd></>}
              </dl>
            </details>
            <div className="r-actions">
              <Button onClick={() => { setOrderDialog(null); onNavigate('live'); }}>核对经营快照</Button>
            </div>
          </div>
        </Dialog>
      )}
    </div>
  );
}
