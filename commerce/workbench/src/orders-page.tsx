import { useCallback, useEffect, useRef, useState } from 'react';
import { callTool, errorMessage } from './api';
import type { PreparedOrderSupport } from './order-support';
import type { BusinessContext } from './types';
import { Badge, Button, Dialog, Empty, ErrorNotice, Money, Panel } from './ui';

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

const PLATFORM_NAMES: Record<string, string> = {
  ozon: 'Ozon',
  tiktok: 'TikTok Shop',
  amazon: 'Amazon',
  mercado: 'Mercado Libre',
  temu: 'Temu',
};

function clock(value?: string) {
  if (!value) return '时间未记录';
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? '时间未记录' : d.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
}

export function OrdersPage({
  demo,
  selectedOrderId,
  onOrderSupport,
  onOpenAssistant,
}: {
  demo: boolean;
  selectedOrderId?: string;
  onOrderSupport: (prepared: PreparedOrderSupport) => Promise<void> | void;
  onOpenAssistant?: (context: BusinessContext) => void;
}) {
  const [platform, setPlatform] = useState('all');
  const [store, setStore] = useState('all');
  const [market, setMarket] = useState('all');
  const [query, setQuery] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [storeLabel, setStoreLabel] = useState('Ozon 俄罗斯');
  const [orders, setOrders] = useState<OrderRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [detail, setDetail] = useState<OrderRow | null>(null);
  const [preparing, setPreparing] = useState(false);

  const loadRevRef = useRef(0);
  const prepRevRef = useRef(0);
  const demoRef = useRef(demo);
  demoRef.current = demo;

  useEffect(() => {
    setStore('all');
    setDetail(null);
  }, [demo]);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedQuery(query), 220);
    return () => window.clearTimeout(t);
  }, [query]);

  const load = useCallback(async () => {
    const rev = ++loadRevRef.current;
    setBusy(true);
    setError('');
    try {
      const [ordRes, statusRes] = await Promise.allSettled([
        callTool<{ orders?: OrderRow[] }>('commerce_orders_list', {
          demo,
          platform,
          store_id: store,
          market,
          query: debouncedQuery,
        }),
        callTool<{ live_connection?: { store_label?: string } }>('commerce_status', {}),
      ]);
      if (rev !== loadRevRef.current) return;
      if (ordRes.status === 'rejected') throw ordRes.reason;
      const rows = ordRes.value.orders || [];
      setOrders(rows);
      if (statusRes.status === 'fulfilled' && statusRes.value.live_connection?.store_label) {
        setStoreLabel(statusRes.value.live_connection.store_label);
      }
      if (selectedOrderId) {
        const hit = rows.find(r => r.id === selectedOrderId);
        if (hit) setDetail(prev => prev || hit);
      }
    } catch (e) {
      if (rev === loadRevRef.current) setError(errorMessage(e));
    } finally {
      if (rev === loadRevRef.current) setBusy(false);
    }
  }, [demo, platform, store, market, debouncedQuery, selectedOrderId]);

  useEffect(() => {
    void load();
    return () => {
      loadRevRef.current += 1;
      prepRevRef.current += 1;
    };
  }, [load]);

  const visibleOrders = orders.filter(o => market === 'all' || o.market === market);

  function exportCsv() {
    const quote = (s: unknown) => '"' + String(s).replace(/"/g, '""') + '"';
    const csv =
      '\uFEFF' +
      [
        ['订单', '平台', 'SKU', '币种', '原币金额', '平台原状态', '中文状态', '来源时间', '来源快照SHA256'],
        ...visibleOrders.map(o => [
          o.id,
          PLATFORM_NAMES[o.platform] || o.platform,
          o.sku,
          o.currency ?? '未知',
          o.amount ?? '未知',
          o.status,
          o.status_zh ?? '待翻译校对',
          o.observed_at ?? '',
          o.source_sha256 ?? '',
        ]),
      ]
        .map(r => r.map(quote).join(','))
        .join('\r\n');
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = `commerce-orders-${demo ? 'demo' : 'live'}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  }

  async function startOrderSupport(o: OrderRow) {
    if (preparing) return;
    const rev = ++prepRevRef.current;
    const startDemo = demoRef.current;
    setPreparing(true);
    setError('');
    setNotice('');
    try {
      const prepared = await callTool<PreparedOrderSupport>('commerce_order_support_prepare', {
        demo: startDemo,
        platform: o.platform,
        store_id: o.store_id,
        market: o.market,
        order_id: o.id,
        ...(o.source_sha256 ? { expected_source_sha256: o.source_sha256 } : {}),
      });
      if (rev !== prepRevRef.current || demoRef.current !== startDemo) return;
      setDetail(null);
      await onOrderSupport(prepared);
    } catch (e) {
      if (rev === prepRevRef.current) setError('起草客服回复未完成：' + errorMessage(e));
    } finally {
      if (rev === prepRevRef.current) setPreparing(false);
    }
  }

  async function createOrderTodo(o: OrderRow) {
    try {
      await callTool('commerce_workflow_task_create', {
        demo,
        platform: o.platform,
        store_id: o.store_id || store,
        market: o.market,
        entity_kind: 'order',
        entity_id: o.id,
        ...(o.source_sha256 ? { expected_source_sha256: o.source_sha256 } : {}),
        idempotency_key: crypto.randomUUID(),
      });
      setDetail(null);
      setNotice('已创建绑定订单与来源的本地待办，可补齐并继续');
    } catch (e) {
      setError('创建待办未完成：' + errorMessage(e));
    }
  }

  return (
    <div className="r-page">
      <div className="r-page-heading">
        <div>
          <h1>订单 {demo ? <Badge>示例数据</Badge> : null}</h1>
          <p className="muted">明细保留原币金额；不同币种分别展示。点击订单查看详情或起草客服回复。</p>
        </div>
        <div className="r-actions">
          <Button onClick={exportCsv}>导出当前列表</Button>
          <Button onClick={() => void load()} disabled={busy}>{busy ? '刷新中…' : '刷新'}</Button>
        </div>
      </div>

      <ErrorNotice>{error}</ErrorNotice>
      {notice && <div className="adoption-notice" role="status">{notice}</div>}

      <Panel title="筛选范围">
        <div className="adoption-actions">
          <label>
            <span>店铺</span>
            <select id="store" value={store} onChange={e => setStore(e.target.value)}>
              <option value="all">全部店铺</option>
              {demo
                ? Object.entries(PLATFORM_NAMES).map(([k, name]) => <option key={k} value={`${k}-demo`}>{name} · 示例店铺</option>)
                : <option value="ozon-live">{storeLabel}</option>}
            </select>
          </label>
          <label>
            <span>市场</span>
            <select id="market" value={market} onChange={e => setMarket(e.target.value)}>
              <option value="all">全部市场</option>
              {['RU', 'US', 'MX'].map(m => <option key={m} value={m}>{m}</option>)}
            </select>
          </label>
          <label>
            <span>搜索订单或商品</span>
            <input type="search" value={query} placeholder="搜索订单号 / SKU / 商品" onChange={e => setQuery(e.target.value)} />
          </label>
        </div>
        <div className="r-actions" style={{ marginTop: 10 }}>
          {([['all', '全部'], ...Object.entries(PLATFORM_NAMES)] as const).map(([id, name]) => (
            <Button key={id} primary={platform === id} aria-pressed={platform === id} onClick={() => setPlatform(id)}>
              {name}
            </Button>
          ))}
        </div>
      </Panel>

      <Panel title={`跨平台订单 · ${visibleOrders.length} 条${demo ? '模拟' : ''}记录`}>
        {busy && !orders.length ? (
          <Empty>正在读取订单…</Empty>
        ) : visibleOrders.length === 0 ? (
          <Empty>当前筛选范围没有订单记录。</Empty>
        ) : (
          <div className="r-table-wrap">
            <table className="data-table">
              <thead>
                <tr><th>订单 / SKU</th><th>平台 / 店铺</th><th>商品</th><th>原币金额</th><th>履约状态</th><th>操作</th></tr>
              </thead>
              <tbody>
                {visibleOrders.map(o => (
                  <tr
                    key={`${o.platform}-${o.id}`}
                    tabIndex={0}
                    data-ai-context={JSON.stringify({
                      section: 'order-detail',
                      entity: { kind: 'order', id: o.id, name: o.product },
                      filters: { platform: o.platform, store_id: o.store_id, market: o.market },
                      source_refs: o.source_sha256 ? { record: o.source_sha256 } : {},
                    })}
                  >
                    <td><strong>{o.id}</strong><br /><small className="muted">{o.sku}</small></td>
                    <td>{PLATFORM_NAMES[o.platform] || o.platform}<br /><small className="muted">{o.market} · {o.store}</small></td>
                    <td title={o.product}>{o.product}</td>
                    <td><Money value={o.amount} currency={o.currency} /></td>
                    <td><Badge tone={o.status === '物流异常' ? 'warning' : 'gray'}>{o.status_zh || o.status}</Badge></td>
                    <td><Button onClick={() => setDetail(o)}>查看详情</Button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      {detail && (
        <Dialog title={`订单详情 · ${detail.id}`} close={() => setDetail(null)}>
          <div className="adoption-form">
            <p>{PLATFORM_NAMES[detail.platform] || detail.platform} · {detail.market} · {detail.store}</p>
            <p><strong>{detail.product}</strong> · {detail.sku}</p>
            <p>订单金额：<Money value={detail.amount} currency={detail.currency} /> · {detail.status_zh || detail.status}</p>
            <p className="muted">{demo ? '示例订单快照' : '平台只读快照'} · {clock(detail.observed_at)}</p>
            {detail.stale && <div className="alert" role="status">订单快照已过期，请核对最新状态。</div>}
            <details>
              <summary>来源与原始状态</summary>
              <dl>
                <dt>平台原状态</dt><dd>{detail.status}</dd>
                <dt>原始时间</dt><dd>{detail.observed_at || '未记录'}</dd>
                {detail.source_sha256 && <><dt>SHA-256</dt><dd><code>{detail.source_sha256}</code></dd></>}
              </dl>
            </details>
            <div className="r-actions">
              <Button primary onClick={() => void startOrderSupport(detail)} disabled={preparing}>
                {preparing ? '准备中…' : '起草客服回复'}
              </Button>
              {onOpenAssistant && (
                <Button onClick={() => { const d = detail; setDetail(null); onOpenAssistant({ module: 'orders', demo, entity: { kind: 'order', id: d.id } }); }}>
                  请助手一起处理
                </Button>
              )}
              <Button onClick={() => void createOrderTodo(detail)}>创建本地待办</Button>
            </div>
          </div>
        </Dialog>
      )}
    </div>
  );
}
