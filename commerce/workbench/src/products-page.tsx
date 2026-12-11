import { useCallback, useEffect, useRef, useState } from 'react';
import { callTool, errorMessage } from './api';
import { Badge, Button, Empty, ErrorNotice, Money, Panel } from './ui';

type ProductRow = {
  name: string;
  sku: string;
  platform: string;
  scope?: string;
  available: number | null;
  threshold: number;
  price: number | null;
  currency?: string;
  stock_row_key?: string;
  source_sha256?: string;
};

const PLATFORM_NAMES: Record<string, string> = {
  ozon: 'Ozon',
  tiktok: 'TikTok Shop',
  amazon: 'Amazon',
  mercado: 'Mercado Libre',
  temu: 'Temu',
};

export function ProductsPage({
  demo,
  onNavigate,
  onLiveRestock,
}: {
  demo: boolean;
  onNavigate: (tab: string) => void;
  onLiveRestock?: (stockRowKey: string) => void;
}) {
  const [platform, setPlatform] = useState('all');
  const [store, setStore] = useState('all');
  const [market, setMarket] = useState('all');
  const [query, setQuery] = useState('');
  const [storeLabel, setStoreLabel] = useState('Ozon 俄罗斯');
  const [products, setProducts] = useState<ProductRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [creatingKey, setCreatingKey] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const loadRevRef = useRef(0);

  useEffect(() => {
    setStore('all');
  }, [demo]);

  const load = useCallback(async () => {
    const rev = ++loadRevRef.current;
    setBusy(true);
    setError('');
    try {
      const [prodRes, statusRes] = await Promise.allSettled([
        callTool<{ products?: ProductRow[] }>('commerce_products_list', {
          demo,
          platform,
          store_id: store,
          market,
        }),
        callTool<{ live_connection?: { store_label?: string } }>('commerce_status', {}),
      ]);
      if (rev !== loadRevRef.current) return;
      if (prodRes.status === 'rejected') throw prodRes.reason;
      setProducts(prodRes.value.products || []);
      if (statusRes.status === 'fulfilled' && statusRes.value.live_connection?.store_label) {
        setStoreLabel(statusRes.value.live_connection.store_label);
      }
    } catch (e) {
      if (rev === loadRevRef.current) setError(errorMessage(e));
    } finally {
      if (rev === loadRevRef.current) setBusy(false);
    }
  }, [demo, platform, store, market]);

  useEffect(() => {
    void load();
    return () => {
      loadRevRef.current += 1;
    };
  }, [load]);

  const filtered = products.filter(p => !query.trim() || JSON.stringify(p).toLowerCase().includes(query.trim().toLowerCase()));

  async function createRestockTask(p: ProductRow) {
    const key = `${p.platform}:${p.sku}`;
    if (creatingKey) return;
    setCreatingKey(key);
    setError('');
    setNotice('');
    try {
      await callTool('commerce_workflow_task_create', {
        demo,
        platform: p.platform,
        store_id: store === 'all' && demo ? `${p.platform}-demo` : store,
        market,
        entity_kind: 'product',
        entity_id: p.sku,
        idempotency_key: crypto.randomUUID(),
      });
      setNotice('已保存商品来源与补货待办，请补齐并继续');
    } catch (e) {
      setError('创建补货待办未完成：' + errorMessage(e));
    } finally {
      setCreatingKey('');
    }
  }

  return (
    <div className="r-page">
      <div className="r-page-heading">
        <div>
          <h1>库存 {demo ? <Badge>示例数据</Badge> : null}</h1>
          <p className="muted">可售库存按平台独立展示；统一 SKU 与仓库映射将在真实接入时配置。</p>
        </div>
        <div className="r-actions">
          <Button onClick={() => onNavigate('workspace')}>商品工作区</Button>
          <Button onClick={() => onNavigate('operations')}>成本测算</Button>
          <Button onClick={() => onNavigate('restock')}>补货计划</Button>
        </div>
      </div>

      <ErrorNotice>{error}</ErrorNotice>
      {notice && <div className="adoption-notice" role="status">{notice}</div>}

      <Panel title="筛选范围">
        <div className="adoption-actions">
          <label>
            <span>店铺</span>
            <select value={store} onChange={e => setStore(e.target.value)}>
              <option value="all">全部店铺</option>
              {demo
                ? Object.entries(PLATFORM_NAMES).map(([k, name]) => <option key={k} value={`${k}-demo`}>{name} · 示例店铺</option>)
                : <option value="ozon-live">{storeLabel}</option>}
            </select>
          </label>
          <label>
            <span>市场</span>
            <select value={market} onChange={e => setMarket(e.target.value)}>
              <option value="all">全部市场</option>
              {['RU', 'US', 'MX'].map(m => <option key={m} value={m}>{m}</option>)}
            </select>
          </label>
          <label>
            <span>搜索商品或SKU</span>
            <input type="search" value={query} placeholder="搜索SKU / 商品" onChange={e => setQuery(e.target.value)} />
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

      <Panel title={`商品与库存 · ${filtered.length} 条`} action={<Button onClick={() => void load()} disabled={busy}>{busy ? '刷新中…' : '刷新'}</Button>}>
        {busy && !products.length ? (
          <Empty>正在读取商品与库存…</Empty>
        ) : filtered.length === 0 ? (
          <Empty>当前筛选范围没有商品记录。</Empty>
        ) : (
          <div className="r-table-wrap">
            <table className="data-table">
              <thead>
                <tr><th>商品 / SKU</th><th>平台</th><th>可售库存</th><th>预警线</th><th>平台原币价格</th><th>操作</th></tr>
              </thead>
              <tbody>
                {filtered.map((p, idx) => (
                  <tr
                    key={`${p.platform}-${p.sku}-${idx}`}
                    tabIndex={0}
                    data-ai-context={JSON.stringify({
                      section: 'product-detail',
                      entity: { kind: 'product', id: p.stock_row_key || p.sku, name: p.name },
                      filters: { platform: p.platform },
                      source_refs: p.source_sha256 ? { record: p.source_sha256 } : {},
                    })}
                  >
                    <td><strong>{p.name}</strong><br /><small className="muted">{p.sku}</small></td>
                    <td>{PLATFORM_NAMES[p.platform] || p.platform}{p.scope ? <><br /><small className="muted">{p.scope}</small></> : null}</td>
                    <td>
                      {p.available == null ? (
                        '待核对 / 已过期'
                      ) : p.available < p.threshold ? (
                        <Badge tone="warning">{p.available} · 偏低</Badge>
                      ) : (
                        p.available
                      )}
                    </td>
                    <td>{p.threshold}</td>
                    <td><Money value={p.price} currency={p.currency} /></td>
                    <td>
                      {demo ? (
                        <Button onClick={() => void createRestockTask(p)} disabled={creatingKey !== ''}>
                          生成补货任务
                        </Button>
                      ) : (
                        <Button onClick={() => (onLiveRestock ? onLiveRestock(p.stock_row_key || '') : onNavigate('live'))}>
                          补货测算
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}
