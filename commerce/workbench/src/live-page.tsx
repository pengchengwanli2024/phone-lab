import { useCallback, useEffect, useRef, useState } from 'react';
import { callTool, errorMessage } from './api';
import { OzonFinanceGuardPanel } from './ozon-finance-guard-panel';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';

type LiveStatus = {
  configured: boolean;
  store_label: string;
  fulfillment_modes: string[];
  orders_scope_confirmed: boolean;
  stock_basis: string;
  sync_enabled: boolean;
  lookback_days: number;
  orders: { available: boolean; fresh?: boolean; count?: number | null };
  stock: { available: boolean; fresh?: boolean; count?: number | null };
  sales?: { available?: boolean; count?: number | null };
  last_job?: { status: string; started?: string; finished?: string; result?: Record<string, { status: string; count?: number | null }> } | null;
};
type ReadinessCheck = { key: string; label: string; status: string; detail: string; action?: string };
type ReadinessDelivery = { status: string; updated_at?: string; code?: string };
type ReadinessData = { complete: number; total: number; notice: string; checks: ReadinessCheck[]; deliveries: ReadinessDelivery[] };
type StockCandidate = {
  key: string;
  product_id: string;
  offer_id?: string;
  sku?: string;
  type: string;
  scope: string;
  available: number | null;
  present?: number;
  reserved?: number;
  observed_at?: string;
  fresh?: boolean;
  source_sha256: string;
};
type RestockPlan = {
  id: string;
  scope: string;
  snapshot_sha256: string;
  reason_zh: string[];
  stock: { key: string; product_id: string; offer_id?: string; sku?: string; type: string; observed_at?: string };
  orders_snapshot?: { observed_at?: string } | null;
  input: Record<string, string | number | null>;
  result?: { suggested_qty?: number | null };
  current_result: { status: string; suggested_qty?: number | null; velocity?: number; days_of_cover?: number; eligible_inbound?: number; missing?: string[]; reason?: string };
};
type RestockList = {
  scope_sha256?: string;
  basis_sha256?: string;
  orders_observed_at?: string;
  orders_fresh?: boolean;
  orders_scope_confirmed?: boolean;
  stock_basis?: string;
  candidates: StockCandidate[];
  plans: RestockPlan[];
};

const SYNC_LABELS: Record<string, string> = {
  success: '已同步',
  partial: '部分同步完成',
  failed: '同步失败',
  running: '正在同步',
  superseded: '范围已变化',
  interrupted: '同步已中断',
  unknown: '结果未知',
  deferred: '限流退避中，稍后自动再读',
};
const BASIS_LABELS: Record<string, string> = {
  unconfirmed: '待核对',
  present_minus_reserved: '在库数量减预留',
  present_is_available: '在库字段即为可售',
};
const DELIVERY_LABELS: Record<string, string> = {
  pending: '待发送',
  sending: '发送中',
  unknown: '结果不明，先核对群内',
  sent: '接口确认接收',
  failed: '失败或旧提醒已停止',
};
const PLAN_FIELDS: Record<string, string> = {
  sold_units: '窗口内销量（件）',
  window_days: '销量观察天数',
  lead_time_days: '补货到货天数',
  safety_days: '安全库存天数',
  pack_size: '每箱件数',
  inbound_units: '确认在途数量（没有请填 0）',
  inbound_due_at: '在途预计到达时间（带时区）',
  source_ref: '销量来源文件、行号或后台位置',
  demand_observed_at: '销量资料实际核对时间（带时区）',
};
const SAVE_ERRORS: Record<string, string> = {
  stock_row_not_found: '该商品与履约范围已不存在，请重新选择。',
  future_demand_observation: '销量核对时间不能是未来时间。',
  invalid_observation_time: '请填写带时区的有效时间，例如使用下方的当前核对时间。',
  idempotency_conflict: '同一提交标识的内容发生变化，请刷新后重试。',
};

function clock(value?: string) {
  if (!value) return '时间未记录';
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? '时间未记录' : d.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
}

function downloadJson(content: string, filename: string) {
  const url = URL.createObjectURL(new Blob([content], { type: 'application/json;charset=utf-8' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export function LivePage({
  active = true,
  onNavigate,
  initialStockKey,
}: {
  active?: boolean;
  onNavigate: (tab: string) => void;
  initialStockKey?: string;
}) {
  const [status, setStatus] = useState<LiveStatus | null>(null);
  const [readiness, setReadiness] = useState<ReadinessData | null>(null);
  const [restock, setRestock] = useState<RestockList | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const [selectedKey, setSelectedKey] = useState('');
  const [input, setInput] = useState<Record<string, string>>({});
  const [basis, setBasis] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [subView, setSubView] = useState<'overview' | 'finance-guard'>('overview');

  const loadRevRef = useRef(0);
  const scopeShaRef = useRef<string | undefined>(undefined);
  const selectedKeyRef = useRef(selectedKey);
  selectedKeyRef.current = selectedKey;
  const pendingRef = useRef<{ frozen: Record<string, unknown>; key: string } | null>(null);
  const savingRef = useRef(false);
  savingRef.current = saving;
  const formRootRef = useRef<HTMLDivElement>(null);

  const fetchDesktopReadiness = useCallback(async (): Promise<ReadinessData> => {
    try {
      return await callTool<ReadinessData>('commerce_live_readiness', { scope: 'desktop' });
    } catch (e) {
      if (errorMessage(e) !== 'invalid_arguments') throw e;
      const r = await callTool<ReadinessData>('commerce_live_readiness', {});
      const checks = (r.checks || []).filter(c => !['feishu', 'test', 'receipt', 'notifications'].includes(c.key));
      return { ...r, checks, total: checks.length, complete: checks.filter(c => c.status === 'ready').length, notice: '桌面经营核验；手机通知后置。' };
    }
  }, []);

  const load = useCallback(async () => {
    const rev = ++loadRevRef.current;
    setBusy(true);
    const results = await Promise.allSettled([
      callTool<LiveStatus>('commerce_live_status', {}),
      fetchDesktopReadiness(),
      callTool<RestockList>('commerce_live_restock_list', {}),
    ]);
    if (rev !== loadRevRef.current) return;
    setStatus(results[0].status === 'fulfilled' ? results[0].value : null);
    if (results[1].status === 'fulfilled') setReadiness(results[1].value);
    if (results[2].status === 'fulfilled') {
      const next = results[2].value;
      if (scopeShaRef.current !== undefined && scopeShaRef.current !== next.scope_sha256) {
        setSelectedKey('');
        setInput({});
        setBasis(null);
        pendingRef.current = null;
      }
      scopeShaRef.current = next.scope_sha256;
      setRestock(next);
    }
    const errs = results.flatMap((r, i) => (r.status === 'rejected' ? [['经营状态', '准备度检查', '补货计划'][i] + '：' + errorMessage(r.reason)] : []));
    setError(errs.join('；'));
    setLoaded(true);
    setBusy(false);
  }, [fetchDesktopReadiness]);

  useEffect(() => {
    if (!active) return;
    void load();
    return () => {
      loadRevRef.current += 1;
    };
  }, [active, load]);

  useEffect(() => {
    if (!initialStockKey || !restock) return;
    if (restock.candidates.some(c => c.key === initialStockKey) && selectedKeyRef.current !== initialStockKey) {
      setSelectedKey(initialStockKey);
      setInput({});
      setBasis(restock.basis_sha256 || null);
      pendingRef.current = null;
    }
  }, [initialStockKey, restock]);

  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => {
      const editing = savingRef.current || Boolean(document.activeElement && formRootRef.current?.contains(document.activeElement));
      if (!editing) void load();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [active, load]);

  const basisChanged = Boolean(restock?.basis_sha256 && basis !== restock.basis_sha256);
  const selectedRow = restock?.candidates.find(r => r.key === selectedKey) || null;
  const scopeReady = Boolean(status?.orders?.available && status?.stock?.available);

  async function doAction(kind: 'export' | 'scope' | 'sync') {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      if (kind === 'export') {
        const r = await callTool<{ content: string; filename: string }>('commerce_live_export', {});
        downloadJson(r.content, r.filename);
      } else if (kind === 'scope') {
        const r = await callTool<{ content: string; filename: string }>('commerce_live_scope_review', {});
        downloadJson(r.content, r.filename);
        setNotice('口径核对包已下载；订单范围和库存口径仍需你核对。');
      } else {
        await callTool('commerce_live_sync', {});
        setNotice('只读同步已开始，稍后刷新查看结果');
      }
      await load();
    } catch (e) {
      setError('读取未完成：' + errorMessage(e));
      setBusy(false);
    }
  }

  async function saveDraft() {
    if (saving || (basisChanged && !pendingRef.current) || !selectedRow) return;
    const payloadInput: Record<string, string | number> = {};
    for (const [k, v] of Object.entries(input)) {
      if (v === '') continue;
      payloadInput[k] = ['inbound_due_at', 'source_ref', 'demand_observed_at'].includes(k) ? v : Number(v);
    }
    const frozen = pendingRef.current?.frozen || {
      row_key: selectedRow.key,
      source_sha256: selectedRow.source_sha256,
      input: payloadInput,
      ...(basis ? { expected_basis_sha256: basis } : {}),
    };
    if (!pendingRef.current) pendingRef.current = { frozen, key: crypto.randomUUID() };
    setSaving(true);
    setError('');
    setNotice('');
    let focusRebind = false;
    try {
      await callTool('commerce_live_restock_save', { ...frozen, idempotency_key: pendingRef.current.key });
      pendingRef.current = null;
      await load();
      setNotice('补货草稿已保存，来源证据已绑定。');
    } catch (e) {
      const msg = errorMessage(e);
      if (['restock_basis_changed_refresh_first', 'stock_source_changed_refresh_first'].includes(msg)) {
        pendingRef.current = null;
        const prevScope = scopeShaRef.current;
        try {
          await load();
          focusRebind = true;
          if (prevScope !== scopeShaRef.current) setNotice('店铺已切换，请重新选择商品。');
          else setNotice('依据已变化，输入已保留。请点击“使用当前依据”后再保存。');
        } catch {
          setNotice('依据已变化，请刷新后核对。');
        }
      } else {
        setError(
          SAVE_ERRORS[msg] ||
            (msg.startsWith('invalid_') && PLAN_FIELDS[msg.slice(8)] ? `请核对“${PLAN_FIELDS[msg.slice(8)]}”：填写有效范围内的整数。` : '未能保存：' + msg),
        );
      }
    } finally {
      setSaving(false);
      if (focusRebind) setTimeout(() => document.getElementById('live-plan-rebind')?.focus(), 0);
    }
  }

  function loadPlanAsDraft(p: RestockPlan) {
    if (!restock?.candidates.some(c => c.key === p.stock.key)) {
      setNotice('该产品与履约范围已不在当前库存中，请先同步核对。');
      return;
    }
    setSelectedKey(p.stock.key);
    setInput(Object.fromEntries(Object.entries(p.input).map(([k, v]) => [k, v == null ? '' : String(v)])));
    setBasis(restock.basis_sha256 || null);
    pendingRef.current = null;
    setNotice('已载入原输入，请核对当前库存和资料时间后另存草稿。');
  }

  async function exportPlan(id: string) {
    try {
      const r = await callTool<{ content: string; filename: string }>('commerce_live_restock_export', { plan_id: id });
      downloadJson(r.content, r.filename);
    } catch (e) {
      setError('导出失败：' + errorMessage(e));
    }
  }

  return (
    <div className="r-page">
      <div className="r-page-heading">
        <div>
          <h1>Ozon 经营</h1>
          <p className="muted">只读 Ozon 店铺快照状态、准备度核验与绑定快照的补货计划。</p>
        </div>
        <div className="r-actions">
          <Button onClick={() => onNavigate('connections')}>管理连接</Button>
          <Button onClick={() => void load()} disabled={busy}>刷新快照状态</Button>
          <Button onClick={() => void doAction('export')} disabled={busy}>导出来源证据</Button>
          {status?.configured && (
            <>
              <Button onClick={() => void doAction('scope')} disabled={busy || !scopeReady}>下载口径核对包</Button>
              <Button primary onClick={() => void doAction('sync')} disabled={busy}>手动同步一次</Button>
            </>
          )}
        </div>
      </div>

      <div className="r-tabs" role="group" aria-label="Ozon 经营视图">
        <Button aria-pressed={subView === 'overview'} onClick={() => setSubView('overview')}>Ozon 经营概览</Button>
        <Button aria-pressed={subView === 'finance-guard'} onClick={() => setSubView('finance-guard')}>2026 应计财务与底价锁</Button>
      </div>

      {subView === 'finance-guard' ? (
        <OzonFinanceGuardPanel active={active && subView === 'finance-guard'} embedded />
      ) : <>
      <ErrorNotice>{error}</ErrorNotice>
      {notice && <div className="adoption-notice" role="status">{notice}</div>}

      <Panel title="连接与快照状态">
        <p className="muted">口径核对包按发货单去重，汇总状态和 SKU 件数，并并列库存 present、reserved 与候选可售值；下载不会代你确认 OGL 订单范围或库存口径。</p>
        {!status ? (
          <Empty>{loaded ? '经营状态未读到，请刷新重试。' : '正在读取经营状态…'}</Empty>
        ) : (
          <div className="adoption-form">
            <div className="r-actions">
              <Badge tone="blue">发货单快照：{status.orders.count ?? '—'}（{status.orders.available ? (status.orders.fresh ? '有效期内' : '已过期') : '尚未读取'}）</Badge>
              <Badge tone="blue">库存条目：{status.stock.count ?? '—'}（{status.stock.available ? (status.stock.fresh ? '有效期内' : '已过期') : '尚未读取'}）</Badge>
              <Badge>自动同步：{status.sync_enabled ? '开启' : '关闭'}</Badge>
            </div>
            <p>
              店铺：<strong>{status.store_label}</strong> · {status.fulfillment_modes.join('、') || '模式待选择'}。订单范围：
              {status.orders_scope_confirmed ? '已核对' : '待核对'}；库存口径：{BASIS_LABELS[status.stock_basis] || '待核对'}。
            </p>
            {status.last_job && (
              <>
                <p className="muted">最近同步：{SYNC_LABELS[status.last_job.status] || '状态待核对'} · {clock(status.last_job.finished || status.last_job.started)}</p>
                {status.last_job.result && (
                  <div className="r-table-wrap">
                    <table className="data-table">
                      <thead><tr><th>读取范围</th><th>同步结果</th><th>记录数量</th></tr></thead>
                      <tbody>
                        {Object.entries(status.last_job.result).map(([kind, r]) => (
                          <tr key={kind}>
                            <td>
                              {kind === 'orders'
                                ? `发货单 · 最近 ${status.lookback_days} 天 · ${status.fulfillment_modes.join(' / ') || '履约范围待选择'}`
                                : kind === 'stock'
                                  ? '库存产品 · 履约方式汇总，非单仓'
                                  : kind === 'sales'
                                    ? `销售分析 · 最近 ${status.lookback_days} 天，与发货单不同口径`
                                    : '其它范围'}
                            </td>
                            <td>{SYNC_LABELS[r.status] || '状态待核对'}</td>
                            <td>{r.count ?? '未取得记录'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                <details>
                  <summary>原始同步回执与快照标识</summary>
                  <pre>{JSON.stringify({ last_job: status.last_job, orders: status.orders, stock: status.stock, sales: status.sales }, null, 2)}</pre>
                </details>
              </>
            )}
            <p className="muted">只有真实读取并核对范围后才可作为经营依据。库存按履约方式汇总，不能视为单仓库存。</p>
          </div>
        )}
      </Panel>

      {readiness && (
        <details className="card r-panel">
          <summary>快照与口径准备 · {readiness.complete}/{readiness.total} 项就绪</summary>
          <div className="r-table-wrap" style={{ marginTop: 10 }}>
            <table className="data-table">
              <thead><tr><th>检查项</th><th>状态</th><th>下一步</th></tr></thead>
              <tbody>
                {readiness.checks.map(c => (
                  <tr key={c.key}>
                    <td>{c.label}</td>
                    <td><Badge tone={c.status === 'ready' ? 'success' : 'warning'}>{c.status === 'ready' ? '已完成' : '待处理'}</Badge></td>
                    <td>
                      {c.detail}{' '}
                      {c.status !== 'ready' && (
                        <Button onClick={() => (c.action === 'sync' ? void doAction('sync') : onNavigate('connections'))}>
                          {c.action === 'sync' ? '同步一次' : '打开接入向导'}
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted">{readiness.notice}</p>
          <details>
            <summary>手机与通知（后置）</summary>
            {readiness.deliveries.length === 0 ? (
              <Empty>尚无通知记录；桌面首发不要求开启手机通知。</Empty>
            ) : (
              <div className="r-table-wrap">
                <table className="data-table">
                  <thead><tr><th>状态</th><th>更新于</th><th>回执代码</th></tr></thead>
                  <tbody>
                    {readiness.deliveries.map((d, i) => (
                      <tr key={i}>
                        <td>{DELIVERY_LABELS[d.status] || d.status}</td>
                        <td>{clock(d.updated_at)}</td>
                        <td><code>{d.code || '尚无回执'}</code></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </details>
        </details>
      )}

      <div id="live-planning" ref={formRootRef} className="live-planning-workspace">
        <Panel title="平台快照补货">
          <p className="muted">库存来自所选商品与履约范围快照；销量、交期和在途须人工核对。缺项、口径未确认或来源过期时数量保持未知，销量资料须在24小时内核对。</p>
          {!restock || restock.candidates.length === 0 ? (
            <Empty>先完成一次库存只读同步，再选择实际商品与履约范围。</Empty>
          ) : (
            <div className="adoption-form">
              <label>
                <span>商品与履约范围（按产品 ID 区分）</span>
                <select
                  id="live-plan-row"
                  value={selectedKey}
                  disabled={saving}
                  onChange={e => {
                    setSelectedKey(e.target.value);
                    setInput({});
                    setBasis(restock.basis_sha256 || null);
                    pendingRef.current = null;
                  }}
                >
                  <option value="">请选择一条真实库存记录</option>
                  {restock.candidates.map(r => (
                    <option key={r.key} value={r.key}>{`${r.offer_id || r.sku || r.product_id} · ${r.type} · 产品 ${r.product_id}`}</option>
                  ))}
                </select>
              </label>
              {selectedRow && (
                <>
                  <p>可售库存 <strong>{selectedRow.available ?? '未知'}</strong> · {selectedRow.type} · {selectedRow.scope}。</p>
                  <p className="muted">快照读取于 {clock(selectedRow.observed_at)} · {selectedRow.fresh ? '有效期内' : '已过期，需重新同步'}</p>
                  {basisChanged && (
                    <div className="adoption-notice" role="status">
                      订单或库存依据已更新，输入已保留。{' '}
                      <Button id="live-plan-rebind" onClick={() => { setBasis(restock.basis_sha256 || null); pendingRef.current = null; setTimeout(() => document.getElementById('live-plan-submit')?.focus(), 0); }}>
                        使用当前依据
                      </Button>
                    </div>
                  )}
                  <details>
                    <summary>库存原始字段与来源</summary>
                    <p>在库 present：{selectedRow.present}；预留 reserved：{selectedRow.reserved}。</p>
                    <p className="muted">原始时间：{selectedRow.observed_at}<br />库存快照 SHA-256：{selectedRow.source_sha256}</p>
                  </details>
                  <form
                    id="live-restock-form"
                    noValidate
                    onSubmit={e => { e.preventDefault(); void saveDraft(); }}
                    onKeyDown={e => {
                      if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                      if (e.key === 'Enter') { e.preventDefault(); void saveDraft(); }
                    }}
                    className="adoption-form"
                  >
                    <div className="adoption-grid">
                      {Object.entries(PLAN_FIELDS).map(([key, label]) => (
                        <label key={key}>
                          <span>{label}</span>
                          <input
                            id={`live-plan-${key}`}
                            type={['inbound_due_at', 'source_ref', 'demand_observed_at'].includes(key) ? 'text' : 'number'}
                            min={['window_days', 'pack_size'].includes(key) ? 1 : 0}
                            step={1}
                            maxLength={1000}
                            disabled={saving}
                            value={input[key] ?? ''}
                            onChange={e => { pendingRef.current = null; setInput(prev => ({ ...prev, [key]: e.target.value })); }}
                          />
                        </label>
                      ))}
                    </div>
                    <div className="r-actions">
                      <Button id="live-plan-submit" primary type="submit" disabled={saving || (basisChanged && !pendingRef.current)}>
                        {saving ? '正在保存…' : '保存补货草稿'}
                      </Button>
                      <Button onClick={() => { pendingRef.current = null; setInput(prev => ({ ...prev, demand_observed_at: new Date().toISOString() })); }} disabled={saving}>
                        使用当前核对时间
                      </Button>
                    </div>
                  </form>
                </>
              )}
            </div>
          )}
        </Panel>

        <Panel title="已保存补货草稿">
          {!restock || restock.plans.length === 0 ? (
            <Empty>尚未保存草稿。保存后可跨客户端查看，并导出中文字段说明和来源证据。</Empty>
          ) : (
            <div className="adoption-form">
              {restock.plans.map(p => {
                const r = p.current_result;
                const missing = (r.missing || []).map(k => ({ available: '已核对可售库存', ...PLAN_FIELDS }[k] || k));
                const reasons = [
                  ...(p.reason_zh || []),
                  ...missing.map(k => '待补充：' + k),
                  r.reason === 'inbound_unknown' ? '请明确在途数量与预计到达时间' : '',
                  r.reason === 'no_demand_observed' ? '观察期内销量为零，暂不推断采购量' : '',
                ].filter(Boolean);
                return (
                  <article key={p.id} className="adoption-item">
                    <div className="r-actions">
                      <strong>{p.stock.offer_id || p.stock.sku || p.stock.product_id} · {p.stock.type}</strong>
                      <Badge tone={r.status === 'CALCULATED' ? 'blue' : 'warning'}>{r.status === 'CALCULATED' ? '待复核草稿' : '资料不足或已失效'}</Badge>
                    </div>
                    <p>
                      {r.status === 'CALCULATED'
                        ? `整箱建议 ${r.suggested_qty} 件；日均 ${r.velocity} 件；覆盖 ${r.days_of_cover} 天；可扣减在途 ${r.eligible_inbound} 件。`
                        : '当前补货数量保持未知。'}
                      {reasons.join('；')}
                    </p>
                    <p className="muted">库存读取于 {clock(p.stock.observed_at)} · {p.scope}</p>
                    <details>
                      <summary>查看历史测算和来源</summary>
                      <p className="muted">
                        {p.result?.suggested_qty != null ? <>历史整箱建议 {p.result.suggested_qty} 件<br /></> : null}
                        订单来源：{p.orders_snapshot?.observed_at || '未绑定'}<br />
                        销量来源：{String(p.input.source_ref || '待填写')}<br />
                        销量核对时间：{String(p.input.demand_observed_at || '待填写')}<br />
                        库存来源：{p.stock.observed_at}<br />
                        库存 SHA-256：{p.snapshot_sha256}
                      </p>
                    </details>
                    <div className="r-actions">
                      <Button onClick={() => loadPlanAsDraft(p)}>载入为新草稿</Button>
                      <Button onClick={() => void exportPlan(p.id)}>导出草稿与证据</Button>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </Panel>
      </div>
      </>}
    </div>
  );
}
