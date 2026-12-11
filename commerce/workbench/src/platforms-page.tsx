import { useCallback, useEffect, useRef, useState } from 'react';
import { callTool, errorMessage } from './api';
import { CanonicalCatalogPanel } from './canonical-catalog-panel';
import { ComplianceVaultPanel } from './compliance-vault-panel';
import { GlobalMarketsPanel } from './global-markets-panel';
import { PlatformOAuthStatusPanel } from './platform-oauth-status-panel';
import { WarehouseLotsPanel } from './warehouse-lots-panel';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

type StoreEntry = {
  store_id: string;
  platform: string;
  label: string;
  market: string;
  revision: string;
  configured: boolean;
  enabled: boolean;
  scope_reviewed: boolean;
  missing_fields: string[];
  resources: string[];
  last_job?: JobEntry | null;
};
type JobEntry = {
  id: string;
  store_id: string;
  status: string;
  error?: string | null;
  record_count?: number | null;
  complete?: boolean;
  window?: { from: string; to: string } | null;
};
type SnapshotRecord = {
  entity_id: string;
  sku?: string;
  title?: string;
  status?: string;
  quantity: number | null;
  quantity_basis: string;
  amount: string | number | null;
  currency?: string;
};
type SnapshotResult = {
  available: boolean;
  fresh?: boolean;
  retained_previous?: boolean;
  document?: {
    observed_at: number;
    notice: string;
    window?: { from: string; to: string } | null;
    records: SnapshotRecord[];
  };
};
type OzonAccount = {
  account_id: string;
  label: string;
  connection_id?: string;
  active: boolean;
  configured?: boolean;
  fulfillment_modes?: string[];
  stored_snapshot_count?: number;
  automatic_sync_enabled?: boolean;
};
type OzonAccountsResult = {
  mode: string;
  parallel_store_sync: boolean;
  accounts: OzonAccount[];
};

const PROVIDERS = [
  { value: 'ozon', label: 'Ozon' },
  { value: 'tiktok', label: 'TikTok Shop' },
  { value: 'amazon', label: 'Amazon' },
  { value: 'mercado', label: '美客多 · Mercado Libre' },
  { value: 'temu', label: 'Temu' },
  { value: 'shopify', label: 'Shopify' },
  { value: 'woocommerce', label: 'WooCommerce' },
];
const RESOURCE_NAMES: Record<string, string> = { orders: '订单', products: '商品', stock: '库存' };
const JOB_STATUSES: Record<string, string> = {
  queued: '排队中',
  running: '正在读取',
  succeeded: '读取完成',
  failed: '读取失败',
  unknown: '结果未知，不会自动重发',
  partial: '分页未全，原快照保留',
  superseded: '配置已变，结果未采用',
  cancel_requested: '正在停止',
  cancelled: '已取消',
};
const PLATFORM_ERRORS: Record<string, string> = {
  platform_unexpected_schema: '平台返回结构与当前适配不符，原快照保留。',
  platform_provider_rejected: '平台拒绝本次读取，请核对应用权限与授权范围。',
  platform_http_failed: '平台响应未成功，原快照保留。',
  platform_read_budget_exceeded: '已到本轮读取上限，请缩小时间范围后明确提交新请求。',
  platform_incomplete_pagination: '分页未完整或读取中记录数发生变化，原快照保留。',
  platform_duplicate_records: '分页出现重复记录，结果未采用。',
  platform_pagination_repeated: '平台分页标识重复，结果未采用。',
  platform_configuration_changed: '连接配置已更新，请刷新后核对。',
  platform_credentials_missing: '请先在私有接入向导填写所需凭据。',
  platform_scope_review_required: '请先核对该授权与店铺、市场的对应关系。',
  platform_connection_disabled: '该连接尚未启用手动读取。',
  platform_permission_or_expired: '读取权限不足或授权已过期，请到私有向导核对。',
  platform_rate_limited: '平台限流，旧快照保留。不会自动重试。',
  platform_page_limit_old_snapshot_retained: '分页超过本轮上限，未采用部分结果，原快照保留。',
  platform_network_unknown_no_retry: '读取结果未知，旧快照保留；请先核对再明确发起新请求。',
  platform_scope_mismatch: '平台返回的店铺或市场与配置不符，结果未采用。',
  platform_current_snapshot_missing: '当前配置没有可导出的完整快照。',
  platform_connection_busy: '该店铺已有读取请求，请先查看其回执。',
};

function platformMsg(err: unknown) {
  const m = errorMessage(err);
  return PLATFORM_ERRORS[m] || m;
}
function validOzonAccounts(r: OzonAccountsResult | null): r is OzonAccountsResult {
  if (!r || !Array.isArray(r.accounts) || r.mode !== 'single_active_connector' || r.parallel_store_sync !== false) return false;
  const ids = new Set<string>();
  let actives = 0;
  for (const a of r.accounts) {
    if (!a || typeof a.account_id !== 'string' || !a.account_id || typeof a.label !== 'string' || typeof a.active !== 'boolean') return false;
    ids.add(a.account_id);
    if (a.active) actives += 1;
  }
  return ids.size === r.accounts.length && actives <= 1;
}

export function PlatformsPage({ onNavigate }: { onNavigate: (tab: string) => void }) {
  const [addProvider, setAddProvider] = useState('ozon');
  const [setupBusy, setSetupBusy] = useState(false);
  const [setupNotice, setSetupNotice] = useState('');
  const [setupError, setSetupError] = useState('');

  const [ozon, setOzon] = useState<OzonAccountsResult | null>(null);
  const [ozonLoading, setOzonLoading] = useState(false);
  const [ozonError, setOzonError] = useState('');
  const [accountId, setAccountId] = useState('');
  const [accountDetail, setAccountDetail] = useState<OzonAccount | null>(null);
  const [accountLoading, setAccountLoading] = useState(false);
  const [accountError, setAccountError] = useState('');

  const [catalogLoaded, setCatalogLoaded] = useState(false);
  const [stores, setStores] = useState<StoreEntry[]>([]);
  const [storeId, setStoreId] = useState('');
  const [resource, setResource] = useState('');
  const [days, setDays] = useState(7);
  const [snapshot, setSnapshot] = useState<SnapshotResult | null>(null);
  const [snapshotLoading, setSnapshotLoading] = useState(false);
  const [job, setJob] = useState<JobEntry | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [confirmRead, setConfirmRead] = useState<{ store: StoreEntry; resource: string; days: number; key: string } | null>(null);
  const [subView, setSubView] = useState<'connections' | 'global-markets' | 'compliance-vault' | 'oauth-status' | 'canonical-catalog' | 'warehouse-lots'>('connections');

  const metaGenRef = useRef(0);
  const snapGenRef = useRef(0);
  const ozonGenRef = useRef(0);
  const acctGenRef = useRef(0);
  const storeIdRef = useRef(storeId);
  storeIdRef.current = storeId;
  const resourceRef = useRef(resource);
  resourceRef.current = resource;
  const storesRef = useRef(stores);
  storesRef.current = stores;

  const loadSnapshot = useCallback(async (nextStoreId: string, nextResource: string, storeList?: StoreEntry[]) => {
    const gen = ++snapGenRef.current;
    const list = storeList || storesRef.current;
    const c = list.find(s => s.store_id === nextStoreId);
    setSnapshot(null);
    setError('');
    setJob(c?.last_job || null);
    if (!c) {
      setSnapshotLoading(false);
      return;
    }
    const chosenResource = c.resources.includes(nextResource) ? nextResource : c.resources[0] || '';
    if (chosenResource !== resourceRef.current) {
      resourceRef.current = chosenResource;
      setResource(chosenResource);
    }
    setSnapshotLoading(true);
    try {
      const r = await callTool<SnapshotResult>('commerce_platform_snapshot', { store_id: c.store_id, resource: chosenResource });
      if (gen !== snapGenRef.current) return;
      setSnapshot(r);
    } catch (e) {
      if (gen === snapGenRef.current) setError('所选店铺与资源的快照未能读取：' + platformMsg(e) + ' 请刷新状态重试。');
    } finally {
      if (gen === snapGenRef.current) setSnapshotLoading(false);
    }
  }, []);

  const loadPlatforms = useCallback(async () => {
    const gen = ++metaGenRef.current;
    try {
      const [, listRes] = await Promise.all([
        callTool('commerce_platform_catalog', {}),
        callTool<{ stores?: StoreEntry[] }>('commerce_platform_list', {}),
      ]);
      if (gen !== metaGenRef.current) return;
      const list = listRes.stores || [];
      storesRef.current = list;
      setCatalogLoaded(true);
      setStores(list);
      setError('');
      const currentStoreId = list.some(s => s.store_id === storeIdRef.current) ? storeIdRef.current : '';
      if (currentStoreId !== storeIdRef.current) {
        storeIdRef.current = currentStoreId;
        setStoreId(currentStoreId);
      }
      await loadSnapshot(currentStoreId, resourceRef.current, list);
    } catch (e) {
      if (gen === metaGenRef.current) setError(platformMsg(e));
    }
  }, [loadSnapshot]);

  const loadOzon = useCallback(async () => {
    const gen = ++ozonGenRef.current;
    acctGenRef.current += 1;
    setOzon(null);
    setOzonError('');
    setOzonLoading(true);
    setAccountId('');
    setAccountDetail(null);
    setAccountError('');
    setAccountLoading(false);
    try {
      const r = await callTool<OzonAccountsResult>('commerce_ozon_accounts_list', {});
      if (gen !== ozonGenRef.current) return;
      if (!validOzonAccounts(r)) throw Error('账号状态返回不完整');
      setOzon(r);
    } catch {
      if (gen === ozonGenRef.current) setOzonError('Ozon 账号状态未能读取，请刷新状态核对。');
    } finally {
      if (gen === ozonGenRef.current) setOzonLoading(false);
    }
  }, []);

  const refreshAll = useCallback(async () => {
    await Promise.all([loadPlatforms(), loadOzon()]);
  }, [loadOzon, loadPlatforms]);

  useEffect(() => {
    void refreshAll();
    return () => {
      metaGenRef.current += 1;
      snapGenRef.current += 1;
      ozonGenRef.current += 1;
      acctGenRef.current += 1;
    };
  }, [refreshAll]);

  useEffect(() => {
    if (!job || !['queued', 'running', 'cancel_requested'].includes(job.status) || confirmRead) return;
    const jobId = job.id;
    const gen = snapGenRef.current;
    const timer = window.setInterval(async () => {
      try {
        const j = await callTool<JobEntry>('commerce_platform_job', { job_id: jobId });
        if (gen !== snapGenRef.current) return;
        setJob(j);
        if (!['queued', 'running', 'cancel_requested'].includes(j.status)) void refreshAll();
      } catch {
        // poll ignores transient failures
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [job, confirmRead, refreshAll]);

  async function openSetup(provider: string) {
    if (setupBusy) return;
    setSetupBusy(true);
    setSetupNotice('');
    setSetupError('');
    try {
      const r =
        provider === 'ozon'
          ? await callTool<{ opened?: boolean; status?: string }>('commerce_live_open_setup', {})
          : await callTool<{ opened?: boolean; status?: string }>('commerce_platform_open_setup', { platform: provider });
      setSetupNotice(
        r?.opened === true || r?.status === 'opened_local_private_setup'
          ? '已请求打开私有接入向导。请在向导保存店铺后回到这里刷新状态核对。'
          : '私有向导是否打开尚未确认。请核对本机浏览器，保存店铺后刷新状态。',
      );
    } catch {
      setSetupError('私有接入向导未能打开，请核对本机服务后重试。');
    } finally {
      setSetupBusy(false);
    }
  }

  async function loadAccount(id: string) {
    const gen = ++acctGenRef.current;
    const ozGen = ozonGenRef.current;
    setAccountId(id);
    setAccountDetail(null);
    setAccountError('');
    setAccountLoading(true);
    try {
      const r = await callTool<{ account?: OzonAccount; mode?: string }>('commerce_ozon_account_status', { account_id: id });
      if (gen !== acctGenRef.current || ozGen !== ozonGenRef.current) return;
      if (r?.account?.account_id !== id || r.mode !== 'single_active_connector') throw Error('所选账号不匹配');
      setAccountDetail(r.account);
    } catch {
      if (gen === acctGenRef.current && ozGen === ozonGenRef.current) setAccountError('所选账号信息未能核对，请刷新状态后重新查看。');
    } finally {
      if (gen === acctGenRef.current && ozGen === ozonGenRef.current) setAccountLoading(false);
    }
  }

  async function runConfirmedSync() {
    if (!confirmRead || busy) return;
    const req = confirmRead;
    setBusy(true);
    setError('');
    try {
      const j = await callTool<JobEntry>('commerce_platform_sync', {
        store_id: req.store.store_id,
        resource: req.resource,
        expected_revision: req.store.revision,
        window_days: req.days,
        max_pages: 3,
        idempotency_key: req.key,
      });
      setConfirmRead(null);
      if (storeIdRef.current === j.store_id) setJob(j);
      await refreshAll();
    } catch (e) {
      setError('操作未完成：' + platformMsg(e));
    } finally {
      setBusy(false);
    }
  }

  async function cancelJob() {
    if (!job || busy) return;
    setBusy(true);
    try {
      await callTool('commerce_platform_cancel', { job_id: job.id });
      await refreshAll();
    } catch (e) {
      setError('操作未完成：' + platformMsg(e));
    } finally {
      setBusy(false);
    }
  }

  async function exportSnapshot() {
    if (!storeId || !resource) return;
    try {
      const file = await callTool<{ content: string; filename: string }>('commerce_platform_export', { store_id: storeId, resource });
      const url = URL.createObjectURL(new Blob([file.content], { type: 'application/json' }));
      const a = document.createElement('a');
      a.href = url;
      a.download = file.filename;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
    } catch (e) {
      setError('操作未完成：' + platformMsg(e));
    }
  }

  const currentStore = stores.find(s => s.store_id === storeId) || null;
  const activeOzon = ozon?.accounts.find(a => a.active);

  return (
    <div className="r-page platform-root">
      <div className="r-page-heading">
        <div>
          <h1>平台数据</h1>
          <p className="muted">只读多平台店铺快照与 Ozon 单活连接管理；凭据仅在私有向导填写。</p>
        </div>
        <div className="r-actions">
          <Button onClick={() => onNavigate('connections')}>管理全部连接</Button>
          <Button onClick={() => void refreshAll()}>刷新状态</Button>
        </div>
      </div>

      <div className="r-tabs" role="group" aria-label="平台数据视图">
        <Button aria-pressed={subView === 'connections'} onClick={() => setSubView('connections')}>多平台连接与账号</Button>
        <Button aria-pressed={subView === 'global-markets'} onClick={() => setSubView('global-markets')}>全球市场与合规试算</Button>
        <Button aria-pressed={subView === 'compliance-vault'} onClick={() => setSubView('compliance-vault')}>合规证照金库</Button>
        <Button aria-pressed={subView === 'oauth-status'} onClick={() => setSubView('oauth-status')}>OAuth 自动刷新状态</Button>
        <Button aria-pressed={subView === 'canonical-catalog'} onClick={() => setSubView('canonical-catalog')}>多站点目录</Button>
        <Button aria-pressed={subView === 'warehouse-lots'} onClick={() => setSubView('warehouse-lots')}>多仓批次与头程</Button>
      </div>

      {subView === 'global-markets' ? (
        <GlobalMarketsPanel active embedded />
      ) : subView === 'compliance-vault' ? (
        <ComplianceVaultPanel active embedded />
      ) : subView === 'oauth-status' ? (
        <PlatformOAuthStatusPanel active embedded />
      ) : subView === 'canonical-catalog' ? (
        <CanonicalCatalogPanel active embedded />
      ) : subView === 'warehouse-lots' ? (
        <WarehouseLotsPanel active embedded />
      ) : <>
      <Panel title="添加并绑定店铺">
        <p className="muted">先选择平台，再在本机私有向导中填写授权、命名店铺并核对范围。可以分别保存多个店铺。</p>
        <div className="adoption-actions">
          <label>
            <span>选择店铺平台</span>
            <select value={addProvider} disabled={setupBusy} onChange={e => { setAddProvider(e.target.value); setSetupNotice(''); setSetupError(''); }}>
              {PROVIDERS.map(p => <option key={p.value} value={p.value}>{p.label}</option>)}
            </select>
          </label>
          <Button primary onClick={() => void openSetup(addProvider)} disabled={setupBusy}>
            {setupBusy ? '正在请求私有向导…' : '添加并绑定店铺'}
          </Button>
        </div>
        <p className="muted">密钥、令牌和密码仅在私有向导填写。打开向导不代表授权或绑定成功；保存后点击刷新状态核对。</p>
        {setupNotice && <div className="adoption-notice" role="status">{setupNotice}</div>}
        <ErrorNotice>{setupError}</ErrorNotice>
      </Panel>

      <Panel title="Ozon 店铺与账号" action={<Button onClick={() => void loadOzon()} disabled={ozonLoading}>刷新 Ozon</Button>}>
        {ozonLoading ? (
          <Empty>正在读取 Ozon 本地账号配置…</Empty>
        ) : ozonError ? (
          <ErrorNotice>{ozonError}</ErrorNotice>
        ) : !ozon ? (
          <Empty>Ozon 账号状态尚未读取。</Empty>
        ) : (
          <div className="adoption-form">
            <p><Badge>单活读取连接</Badge> 可保存多个 Ozon 账号，目前一次仅一个活跃读取连接，尚不支持多店并行同步。</p>
            <p>当前活跃店铺：<strong>{activeOzon?.label || '尚无活跃账号'}</strong>。此处显示本机配置，不代表平台身份或连通已核实。</p>
            {ozon.accounts.length === 0 ? (
              <Empty>还没有保存 Ozon 店铺。选择 Ozon 后点击“添加并绑定店铺”。</Empty>
            ) : (
              ozon.accounts.map(a => (
                <article key={a.account_id} className="adoption-item">
                  <div className="r-actions">
                    <strong>{a.label || '未命名 Ozon 店铺'}</strong>
                    <Badge tone={a.active ? 'blue' : 'gray'}>{a.active ? '当前活跃' : '已保存，未激活'}</Badge>
                  </div>
                  <p className="muted">
                    履约：{a.fulfillment_modes?.length ? a.fulfillment_modes.join('、') : '待核对'} · 本地快照：
                    {Number.isSafeInteger(a.stored_snapshot_count) ? `${a.stored_snapshot_count} 份` : '未知'}
                  </p>
                  <div className="r-actions">
                    <Button onClick={() => void loadAccount(a.account_id)}>查看店铺信息</Button>
                    <Button onClick={() => void openSetup('ozon')} disabled={setupBusy}>管理 / 切换账号</Button>
                    {a.active && <Button primary onClick={() => onNavigate('live')}>进入当前店铺 Ozon 经营</Button>}
                  </div>
                </article>
              ))
            )}
          </div>
        )}
        {accountId && (
          <div className="adoption-item" style={{ marginTop: 12 }}>
            <div className="r-actions">
              <strong>Ozon 店铺信息</strong>
              <Button onClick={() => { acctGenRef.current += 1; setAccountId(''); setAccountDetail(null); setAccountError(''); }}>收起店铺信息</Button>
            </div>
            {accountLoading ? (
              <Empty>正在核对所选账号的本地信息…</Empty>
            ) : accountError ? (
              <ErrorNotice>{accountError}</ErrorNotice>
            ) : accountDetail ? (
              <dl>
                <dt>店铺名称</dt><dd>{accountDetail.label || '未命名 Ozon 店铺'}</dd>
                <dt>本地账号标识</dt><dd>{accountDetail.account_id}</dd>
                <dt>连接标识</dt><dd>{accountDetail.connection_id || '待核对'}</dd>
                <dt>当前读取连接</dt><dd>{accountDetail.active ? '活跃' : '已保存，未激活'}</dd>
                <dt>凭据字段</dt><dd>{accountDetail.configured ? '已保存，未核实平台身份' : '待补充'}</dd>
                <dt>履约方式</dt><dd>{accountDetail.fulfillment_modes?.length ? accountDetail.fulfillment_modes.join('、') : '待核对'}</dd>
                <dt>已存本地快照</dt><dd>{Number.isSafeInteger(accountDetail.stored_snapshot_count) ? `${accountDetail.stored_snapshot_count} 份` : '未知'}</dd>
              </dl>
            ) : null}
          </div>
        )}
      </Panel>

      <Panel title="店铺连接与数据读取">
        <div className="adoption-form">
          <label>
            <span>店铺</span>
            <select
              value={storeId}
              onChange={e => {
                const next = e.target.value;
                storeIdRef.current = next;
                setStoreId(next);
                void loadSnapshot(next, resourceRef.current);
              }}
            >
              <option value="">请选择店铺</option>
              {stores.map(s => <option key={s.store_id} value={s.store_id}>{`${s.label} · ${s.market} · ${s.platform}`}</option>)}
            </select>
          </label>
          {currentStore ? (
            <>
              <p>店铺：<strong>{currentStore.label}</strong> · {currentStore.platform} · {currentStore.market}</p>
              <div className="r-actions">
                <Badge>{currentStore.configured ? '凭据字段已保存' : '凭据待补'}</Badge>
                <Badge>{currentStore.enabled ? '允许手动读取' : '手动读取未启用'}</Badge>
                <Badge>{currentStore.scope_reviewed ? '操作者已核对授权范围' : '授权范围待核对'}</Badge>
              </div>
              {currentStore.missing_fields.length > 0 && (
                <div className="alert" role="status">请在私有向导补充：{currentStore.missing_fields.join('、')}</div>
              )}
              <div className="adoption-actions">
                <label>
                  <span>资源</span>
                  <select
                    value={resource}
                    onChange={e => {
                      const next = e.target.value;
                      resourceRef.current = next;
                      setResource(next);
                      void loadSnapshot(storeIdRef.current, next);
                    }}
                  >
                    {currentStore.resources.map(r => <option key={r} value={r}>{RESOURCE_NAMES[r] || r}</option>)}
                  </select>
                </label>
                <label>
                  <span>订单创建窗口</span>
                  <select value={String(days)} onChange={e => setDays(Number(e.target.value))}>
                    <option value="1">近1天</option>
                    <option value="7">近7天</option>
                    <option value="30">近30天</option>
                  </select>
                </label>
                <Button
                  primary
                  disabled={busy || !currentStore.configured || !currentStore.enabled || !currentStore.scope_reviewed}
                  onClick={() => setConfirmRead({ store: currentStore, resource, days, key: crypto.randomUUID() })}
                >
                  手动读取所选范围
                </Button>
              </div>
              <p className="muted">订单窗口截止于提交前约3分钟；单次最多3页，分页未全不会覆盖原快照。没有自动续期或通知。</p>
            </>
          ) : (
            <Empty>
              {catalogLoaded
                ? stores.length ? '请选择已保存店铺，查看其资料与基本操作。' : '尚未保存其他平台店铺。请从上方添加并绑定店铺。'
                : '其他平台店铺列表尚未读取，请刷新状态。'}
            </Empty>
          )}
        </div>
      </Panel>

      <ErrorNotice>{error}</ErrorNotice>

      {job && (
        <Panel title={`本轮读取回执 · ${JOB_STATUSES[job.status] || job.status}`}>
          <p>{job.error ? platformMsg(job.error) : '完整读取后才保存新快照；任务完成不表示业务范围已验收。'}</p>
          {job.record_count != null && <p>本轮投影记录：{job.record_count} 条{job.complete ? '' : ' · 未完整，未替换原快照'}</p>}
          {['queued', 'running', 'cancel_requested'].includes(job.status) && (
            <Button onClick={() => void cancelJob()} disabled={job.status === 'cancel_requested' || busy}>停止本轮读取</Button>
          )}
          <p className="muted">{job.window ? `本轮订单创建范围：${job.window.from} 至 ${job.window.to}` : '本轮范围：所选店铺资源。'}</p>
        </Panel>
      )}

      {snapshotLoading ? (
        <Empty>正在读取所选店铺与资源的快照…</Empty>
      ) : snapshot && !snapshot.available ? (
        <Empty>{snapshot.retained_previous ? '配置已变化；旧证据仍保留，不混入当前店铺数据。' : '当前没有完整快照。未知数据不会填为0。'}</Empty>
      ) : snapshot?.document ? (
        <Panel title={`已保存快照 · ${snapshot.fresh ? '有效期内，待业务核对' : '已陈旧或连接停用'}`} action={<Button onClick={() => void exportSnapshot()}>导出私有证据</Button>}>
          <p className="muted">
            读取于 {new Date(snapshot.document.observed_at * 1000).toLocaleString()} · {snapshot.document.records.length} 条投影记录。
            {snapshot.document.window ? ` 创建时间范围：${snapshot.document.window.from} 至 ${snapshot.document.window.to}` : ''}
          </p>
          <div className="r-table-wrap">
            <table className="data-table">
              <thead><tr><th>原始标识 / SKU</th><th>名称或状态</th><th>平台原始数量</th><th>原币金额</th></tr></thead>
              <tbody>
                {snapshot.document.records.map((r, i) => (
                  <tr key={`${r.entity_id}-${i}`}>
                    <td>{r.entity_id}{r.sku ? <><br /><small className="muted">{r.sku}</small></> : null}</td>
                    <td>{r.title || r.status || '未知'}</td>
                    <td>
                      {r.quantity === null ? '未知' : r.quantity}
                      <br />
                      <small className="muted">
                        {r.quantity_basis === 'not_available'
                          ? '未接入数量口径'
                          : r.quantity_basis.includes('reference')
                            ? '区间参考值，不能用于采购'
                            : r.quantity_basis.includes('fba')
                              ? 'FBA 可履约字段，非全部库存'
                              : '平台报告值，业务口径待核对'}
                      </small>
                    </td>
                    <td>{r.amount === null ? '未接入' : `${r.amount} ${r.currency || '币种未知'}`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted">{snapshot.document.notice} 导出含私有业务资料。金额不自动折汇或计入总览，读取成功不代表已完成对账。</p>
        </Panel>
      ) : null}

      {confirmRead && (
        <Dialog title="确认本轮只读范围" close={() => setConfirmRead(null)}>
          <div className="adoption-form">
            <p>{confirmRead.store.label} · {confirmRead.store.platform} · {confirmRead.store.market}</p>
            <p>
              资源：{RESOURCE_NAMES[confirmRead.resource] || confirmRead.resource}。
              {confirmRead.resource === 'orders' ? ` 订单创建窗口：${confirmRead.days} 天，截止约 3 分钟前。` : ' 读取所选店铺资源。'}
            </p>
            <p className="muted">仅读取平台资料并保存本地证据，不改价、发货、退款或发送消息。</p>
            <div className="r-actions">
              <Button primary onClick={() => void runConfirmedSync()} disabled={busy}>{busy ? '读取中…' : '确认读取'}</Button>
            </div>
          </div>
        </Dialog>
      )}
      </>}
    </div>
  );
}
