import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage, errorText, newKey } from './api';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

export interface CatalogComplianceGate {
  vault_available: boolean;
  status: string;
  preflight_status?: string;
  missing_certs: string[];
  expired_count: number;
  revoked_count: number;
  expiring_soon_count: number;
  blocking_reasons: string[];
  expiring_reasons: string[];
}

export interface MarketListingItem {
  listing_id: string;
  canonical_sku: string;
  market_id: string;
  platform: string;
  site_code: string;
  parent_external_id: string;
  site_external_id: string;
  fulfillment_mode: string;
  channel_topology: string;
  listing_state: string;
  price_amount: string | null;
  price_currency: string | null;
  revision: number;
  record_sha256: string;
  actor: string;
  compliance_gate: CatalogComplianceGate | null;
  readiness: string;
  readiness_reasons: string[];
}

export interface CanonicalProductItem {
  canonical_sku: string;
  title: string;
  category: string;
  hs_code: string;
  weight_g: number | null;
  dimensions_mm: { length: number; width: number; height: number } | null;
  unit_cost_cny: string | null;
  currency: string;
  status: string;
  revision: number;
  record_sha256: string;
  actor: string;
  listing_count: number;
  readiness_summary: { total: number; ready: number; hold: number; blocked: number };
  listings: MarketListingItem[];
}

export interface CanonicalCatalogData {
  summary: {
    total_products: number;
    total_listings: number;
    ready_listings: number;
    hold_listings: number;
    blocked_listings: number;
    compliance_pass_count: number;
    compliance_blocked_count: number;
    compliance_unavailable_count: number;
    active_markets: string[];
  };
  products: CanonicalProductItem[];
  read_only: boolean;
}

export interface ProductDraft {
  canonical_sku: string;
  title: string;
  category: string;
  hs_code: string;
  weight_g: string;
  length_mm: string;
  width_mm: string;
  height_mm: string;
  unit_cost_cny: string;
  status: string;
  expected_record_sha256: string;
  actor: string;
}

export interface ListingDraft {
  canonical_sku: string;
  market_id: string;
  site_code: string;
  fulfillment_mode: string;
  channel_topology: string;
  listing_state: string;
  parent_external_id: string;
  site_external_id: string;
  price_amount: string;
  price_currency: string;
  expected_record_sha256: string;
  actor: string;
}

export const CATALOG_MARKETS: readonly {
  id: string;
  label: string;
  modes: readonly string[];
  sites: readonly string[];
  currencies: readonly string[];
}[] = [
  { id: 'ozon_ru', label: 'Ozon 俄罗斯', modes: ['OGL', 'rFBS', 'FBP', 'FBO'], sites: ['RU'], currencies: ['RUB'] },
  { id: 'amazon_us', label: 'Amazon 北美', modes: ['FBA', 'FBM', 'NARF'], sites: ['US', 'CA'], currencies: ['USD', 'CAD'] },
  { id: 'amazon_eu', label: 'Amazon 欧洲', modes: ['FBA', 'Pan-EU', 'FBM'], sites: ['DE', 'UK', 'FR', 'IT', 'ES'], currencies: ['EUR', 'GBP'] },
  { id: 'amazon_me', label: 'Amazon 中东', modes: ['FBA', 'FBM'], sites: ['AE', 'SA'], currencies: ['AED', 'SAR'] },
  { id: 'tiktok_us', label: 'TikTok 北美', modes: ['FBT', '3PL', 'FBM'], sites: ['US'], currencies: ['USD'] },
  { id: 'tiktok_eu', label: 'TikTok 欧洲', modes: ['FBT', '3PL', 'FBM'], sites: ['UK', 'DE', 'FR', 'IT', 'ES', 'IE', 'AT', 'BE', 'NL', 'PL'], currencies: ['GBP', 'EUR'] },
  { id: 'tiktok_me', label: 'TikTok 中东', modes: ['OFF_PLATFORM_DTC', '3PL', 'FBM'], sites: ['SA', 'AE'], currencies: ['SAR', 'AED'] },
  { id: 'mercado_mx', label: 'Mercado 墨西哥', modes: ['FULL', 'CBT', 'FLEX'], sites: ['MLM'], currencies: ['MXN', 'USD'] },
  { id: 'mercado_br', label: 'Mercado 巴西', modes: ['CBT', 'FULL'], sites: ['MLB'], currencies: ['BRL', 'USD'] },
  { id: 'mercado_cl', label: 'Mercado 智利', modes: ['CBT', 'FULL'], sites: ['MLC'], currencies: ['CLP', 'USD'] },
  { id: 'mercado_co', label: 'Mercado 哥伦比亚', modes: ['CBT', 'FULL'], sites: ['MCO'], currencies: ['COP', 'USD'] },
  { id: 'sea_deferred', label: '东南亚（Tier 4 暂缓）', modes: ['LOCAL_3PL', 'SBS', 'CROSS_BORDER'], sites: ['SG', 'MY', 'TH', 'VN', 'PH', 'ID'], currencies: ['USD'] },
];

const TOPOLOGIES: readonly [string, string][] = [
  ['single_site', '单站点独立（single_site）'],
  ['amazon_pan_eu', 'Amazon Pan-EU'],
  ['tiktok_sell_across_europe', 'TikTok 欧洲跨站'],
  ['mercado_cbt', 'Mercado CBT 一体多站'],
];

const CATEGORIES = ['general', 'home_kitchen', 'electronics', 'battery_powered', 'wireless_rf', 'cosmetics_personal_care', 'toys_kids', 'food_supplements', 'medical_health', 'apparel_textiles'];
const MARKET_MAP = new Map(CATALOG_MARKETS.map(m => [m.id, m]));
const DEC_POS_RE = /^\d+(?:\.\d{1,4})?$/;
const SHA_RE = /^[0-9a-f]{64}$/;
const CTRL_RE = /[\x00-\x1f\x7f]/;

export const CATALOG_ERRORS: Record<string, string> = {
  confirmation_required: '请勾选确认后再写入目录。',
  canonical_product_not_found: '标准商品 SKU 不存在，请先创建标准商品。',
  canonical_product_archived: '该标准商品已归档，禁止绑定或激活站点映射。',
  canonical_prohibited_category: '禁售类目已按合规策略拦截。',
  sea_deferred_activation_blocked: '东南亚（Tier 4 暂缓）市场禁止激活上架。',
  invalid_site_code_for_market: '所选站点代码不属于该目标市场。',
  invalid_channel_topology_for_market: '所选多站拓扑不适用于该目标市场。',
  invalid_fulfillment_mode_for_topology: '所选多站拓扑与当前履约模式冲突（如 Pan-EU 不支持 FBM，Mercado CBT 不支持 FLEX）。',
  invalid_currency: '采购成本列 unit_cost_cny 仅允许 CNY 币种。',
  listing_price_required_for_activation: '置为 ready 或 active 前必须填写合法正售价与币种。',
  invalid_price_currency_for_market: '售价币种不属于该目标市场支持的币种。',
  canonical_expected_record_sha256_required: '更新已有记录前必须携带原记录 SHA-256 基线。',
  canonical_record_changed: '记录已被其它窗口更新，请刷新后重试。',
  idempotency_conflict: '该幂等请求键已绑定不同参数，请重新预检确认。',
};

export function catalogErrorText(e: unknown): string {
  const code = errorMessage(e);
  if (code.startsWith('unsupported_fulfillment_mode:')) return `目标市场不支持履约模式 ${code.slice(29)}。`;
  return CATALOG_ERRORS[code] || errorText(e);
}

export function isCatalogUnavailable(e: unknown): boolean {
  const m = errorMessage(e);
  return m === 'unknown_tool' || m.includes('unknown_tool');
}

export function readinessBadge(status: string): { label: string; tone: string } {
  if (status === 'READY' || status === 'PASS') return { label: status, tone: 'success' };
  if (status === 'HOLD') return { label: 'HOLD', tone: 'warning' };
  if (status === 'BLOCKED') return { label: 'BLOCKED', tone: 'danger' };
  return { label: status || '未知', tone: 'gray' };
}

export function emptyProductDraft(): ProductDraft {
  return { canonical_sku: '', title: '', category: 'general', hs_code: '', weight_g: '', length_mm: '', width_mm: '', height_mm: '', unit_cost_cny: '', status: 'draft', expected_record_sha256: '', actor: 'operator' };
}

export function emptyListingDraft(sku = '', marketId = 'amazon_eu'): ListingDraft {
  const m = MARKET_MAP.get(marketId) || CATALOG_MARKETS[2];
  return { canonical_sku: sku, market_id: m.id, site_code: m.sites[0], fulfillment_mode: m.modes[0], channel_topology: 'single_site', listing_state: 'draft', parent_external_id: '', site_external_id: '', price_amount: '', price_currency: m.currencies[0], expected_record_sha256: '', actor: 'operator' };
}

export function applyProductDraftPatch(prev: ProductDraft, patch: Partial<ProductDraft>): ProductDraft {
  const next = { ...prev, ...patch };
  if (patch.canonical_sku !== undefined && patch.canonical_sku !== prev.canonical_sku && !('expected_record_sha256' in patch)) {
    next.expected_record_sha256 = '';
  }
  return next;
}

const TOPO_MARKETS: Record<string, readonly string[]> = {
  amazon_pan_eu: ['amazon_eu'],
  tiktok_sell_across_europe: ['tiktok_eu'],
  mercado_cbt: ['mercado_mx', 'mercado_br', 'mercado_cl', 'mercado_co'],
};

const TOPO_FULFILLMENT: Record<string, readonly string[]> = {
  amazon_pan_eu: ['Pan-EU', 'FBA'],
  tiktok_sell_across_europe: ['FBT', '3PL', 'FBM'],
  mercado_cbt: ['CBT', 'FULL'],
};

export function isTopologyAllowedForMarket(topology: string, marketId: string): boolean {
  if (topology === 'single_site') return true;
  return Boolean(TOPO_MARKETS[topology]?.includes(marketId));
}

export function isFulfillmentAllowedForTopology(topology: string, mode: string): boolean {
  if (topology === 'single_site') return true;
  return Boolean(TOPO_FULFILLMENT[topology]?.includes(mode));
}

export function applyListingDraftPatch(prev: ListingDraft, patch: Partial<ListingDraft>): ListingDraft {
  const next = { ...prev, ...patch };
  if (patch.market_id && patch.market_id !== prev.market_id) {
    const m = MARKET_MAP.get(patch.market_id);
    if (m) {
      if (!m.sites.includes(next.site_code)) next.site_code = m.sites[0];
      if (!m.modes.includes(next.fulfillment_mode)) next.fulfillment_mode = m.modes[0];
      if (!m.currencies.includes(next.price_currency)) next.price_currency = m.currencies[0];
    }
    if (!isTopologyAllowedForMarket(next.channel_topology, next.market_id)) next.channel_topology = 'single_site';
  }
  if (patch.channel_topology && !isFulfillmentAllowedForTopology(next.channel_topology, next.fulfillment_mode)) {
    const allowed = TOPO_FULFILLMENT[next.channel_topology];
    if (allowed?.length) next.fulfillment_mode = allowed[0];
  }
  const idChanged =
    (patch.canonical_sku !== undefined && patch.canonical_sku !== prev.canonical_sku) ||
    (patch.market_id !== undefined && patch.market_id !== prev.market_id) ||
    (patch.site_code !== undefined && patch.site_code !== prev.site_code);
  if (idChanged && !('expected_record_sha256' in patch)) next.expected_record_sha256 = '';
  return next;
}

function posDecimal(v: string): boolean {
  const t = v.trim();
  return DEC_POS_RE.test(t) && /[1-9]/.test(t);
}

function posInt(v: string, max: number): number | null {
  const t = v.trim();
  if (!/^[1-9]\d{0,7}$/.test(t)) return null;
  const n = Number(t);
  return Number.isSafeInteger(n) && n >= 1 && n <= max ? n : null;
}

export function validateProductDraft(d: ProductDraft): string | null {
  const sku = d.canonical_sku.trim(), title = d.title.trim();
  if (!sku || sku.length > 128 || CTRL_RE.test(sku)) return '请填写合法标准 SKU（1–128 字符）。';
  if (!title || title.length > 200 || CTRL_RE.test(title)) return '请填写商品标题（1–200 字符）。';
  if (d.hs_code.trim()) {
    const hs = d.hs_code.trim(), digits = hs.replace(/[.\s-]/g, '');
    if (!/^[0-9][0-9.\s-]{4,19}[0-9]$/.test(hs) || /[.\s-]{2,}/.test(hs) || !/^\d{6,10}$/.test(digits)) return 'HS 编码需为 6–10 位数字（不允许连续或首尾分隔符）。';
  }
  if (d.weight_g.trim() && posInt(d.weight_g, 1_000_000) === null) return '包装重量（g）必须为 1–1,000,000 之间的正整数。';
  const dims = [d.length_mm.trim(), d.width_mm.trim(), d.height_mm.trim()];
  if (dims.some(Boolean) && dims.some(x => posInt(x, 10_000) === null)) return '长/宽/高（mm）需同时填写 1–10,000 正整数或全部留空。';
  if (d.unit_cost_cny.trim() && !posDecimal(d.unit_cost_cny)) return '采购成本（CNY）必须为正十进制数（最多 4 位小数）。';
  if (d.expected_record_sha256.trim() && !SHA_RE.test(d.expected_record_sha256.trim())) return '基线 SHA-256 格式无效。';
  return null;
}

export function buildProductUpsertRequest(d: ProductDraft, confirmed: boolean, key: string): Record<string, unknown> {
  if (!confirmed) throw Error('confirmation_required');
  const err = validateProductDraft(d);
  if (err) throw Error(err);
  const out: Record<string, unknown> = {
    canonical_sku: d.canonical_sku.trim(),
    title: d.title.trim(),
    category: d.category.trim() || 'general',
    status: d.status || 'draft',
    confirmed: true,
    idempotency_key: key.trim(),
  };
  if (d.hs_code.trim()) out.hs_code = d.hs_code.trim();
  const w = posInt(d.weight_g, 1_000_000);
  if (w !== null) out.weight_g = w;
  if (d.length_mm.trim()) out.dimensions_mm = { length: posInt(d.length_mm, 10_000), width: posInt(d.width_mm, 10_000), height: posInt(d.height_mm, 10_000) };
  if (d.unit_cost_cny.trim()) { out.unit_cost_cny = d.unit_cost_cny.trim(); out.currency = 'CNY'; }
  if (d.expected_record_sha256.trim()) out.expected_record_sha256 = d.expected_record_sha256.trim();
  if (d.actor.trim()) out.actor = d.actor.trim();
  return out;
}

export function validateListingDraft(d: ListingDraft): string | null {
  if (!d.canonical_sku.trim() || d.canonical_sku.trim().length > 128 || CTRL_RE.test(d.canonical_sku)) return '请填写已存在的标准商品 SKU。';
  const m = MARKET_MAP.get(d.market_id);
  if (!m) return '请选择受支持的目标市场。';
  if (!m.sites.includes(d.site_code)) return CATALOG_ERRORS.invalid_site_code_for_market;
  if (!m.modes.includes(d.fulfillment_mode)) return `目标市场不支持履约模式 ${d.fulfillment_mode}。`;
  if (!isTopologyAllowedForMarket(d.channel_topology || 'single_site', d.market_id)) return CATALOG_ERRORS.invalid_channel_topology_for_market;
  if (!isFulfillmentAllowedForTopology(d.channel_topology || 'single_site', d.fulfillment_mode)) return CATALOG_ERRORS.invalid_fulfillment_mode_for_topology;
  if (d.market_id === 'sea_deferred' && (d.listing_state === 'ready' || d.listing_state === 'active')) return CATALOG_ERRORS.sea_deferred_activation_blocked;
  const activating = d.listing_state === 'ready' || d.listing_state === 'active';
  if (activating && !d.price_amount.trim()) return CATALOG_ERRORS.listing_price_required_for_activation;
  if (d.price_amount.trim()) {
    if (!posDecimal(d.price_amount)) return '售价必须为正十进制数（最多 4 位小数）。';
    if (!m.currencies.includes(d.price_currency)) return CATALOG_ERRORS.invalid_price_currency_for_market;
  }
  if (d.expected_record_sha256.trim() && !SHA_RE.test(d.expected_record_sha256.trim())) return '基线 SHA-256 格式无效。';
  return null;
}

export function buildListingUpsertRequest(d: ListingDraft, confirmed: boolean, key: string): Record<string, unknown> {
  if (!confirmed) throw Error('confirmation_required');
  const err = validateListingDraft(d);
  if (err) throw Error(err);
  const out: Record<string, unknown> = {
    canonical_sku: d.canonical_sku.trim(),
    market_id: d.market_id,
    site_code: d.site_code,
    fulfillment_mode: d.fulfillment_mode,
    channel_topology: d.channel_topology || 'single_site',
    listing_state: d.listing_state || 'draft',
    confirmed: true,
    idempotency_key: key.trim(),
  };
  if (d.parent_external_id.trim()) out.parent_external_id = d.parent_external_id.trim();
  if (d.site_external_id.trim()) out.site_external_id = d.site_external_id.trim();
  if (d.price_amount.trim()) { out.price_amount = d.price_amount.trim(); out.price_currency = d.price_currency; }
  if (d.expected_record_sha256.trim()) out.expected_record_sha256 = d.expected_record_sha256.trim();
  if (d.actor.trim()) out.actor = d.actor.trim();
  return out;
}

export function normalizeCatalog(raw: unknown): CanonicalCatalogData {
  const o = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const s = (o.summary && typeof o.summary === 'object' ? o.summary : {}) as Record<string, unknown>;
  const products: CanonicalProductItem[] = (Array.isArray(o.products) ? o.products : [])
    .filter((p): p is Record<string, unknown> => !!p && typeof p === 'object')
    .map(p => {
      const rs = (p.readiness_summary && typeof p.readiness_summary === 'object' ? p.readiness_summary : {}) as Record<string, unknown>;
      const dims = p.dimensions_mm && typeof p.dimensions_mm === 'object' ? (p.dimensions_mm as Record<string, unknown>) : null;
      const listings: MarketListingItem[] = (Array.isArray(p.listings) ? p.listings : [])
        .filter((l): l is Record<string, unknown> => !!l && typeof l === 'object')
        .map(l => {
          const g = l.compliance_gate && typeof l.compliance_gate === 'object' ? (l.compliance_gate as Record<string, unknown>) : null;
          return {
            listing_id: String(l.listing_id ?? `${l.canonical_sku}:${l.market_id}:${l.site_code}`),
            canonical_sku: String(l.canonical_sku ?? p.canonical_sku ?? ''),
            market_id: String(l.market_id ?? ''),
            platform: String(l.platform ?? ''),
            site_code: String(l.site_code ?? ''),
            parent_external_id: String(l.parent_external_id ?? ''),
            site_external_id: String(l.site_external_id ?? ''),
            fulfillment_mode: String(l.fulfillment_mode ?? ''),
            channel_topology: String(l.channel_topology ?? 'single_site'),
            listing_state: String(l.listing_state ?? 'draft'),
            price_amount: l.price_amount != null && String(l.price_amount).trim() ? String(l.price_amount) : null,
            price_currency: typeof l.price_currency === 'string' && l.price_currency ? l.price_currency : null,
            revision: typeof l.revision === 'number' ? l.revision : 1,
            record_sha256: String(l.record_sha256 ?? ''),
            actor: String(l.actor ?? ''),
            compliance_gate: g ? {
              vault_available: g.vault_available === true,
              status: String(g.status ?? 'UNAVAILABLE'),
              preflight_status: typeof g.preflight_status === 'string' ? g.preflight_status : undefined,
              missing_certs: Array.isArray(g.missing_certs) ? g.missing_certs.map(String) : [],
              expired_count: typeof g.expired_count === 'number' ? g.expired_count : 0,
              revoked_count: typeof g.revoked_count === 'number' ? g.revoked_count : 0,
              expiring_soon_count: typeof g.expiring_soon_count === 'number' ? g.expiring_soon_count : 0,
              blocking_reasons: Array.isArray(g.blocking_reasons) ? g.blocking_reasons.map(String) : [],
              expiring_reasons: Array.isArray(g.expiring_reasons) ? g.expiring_reasons.map(String) : [],
            } : null,
            readiness: String(l.readiness ?? 'HOLD'),
            readiness_reasons: Array.isArray(l.readiness_reasons) ? l.readiness_reasons.map(String) : [],
          };
        });
      return {
        canonical_sku: String(p.canonical_sku ?? ''),
        title: String(p.title ?? ''),
        category: String(p.category ?? 'general'),
        hs_code: String(p.hs_code ?? ''),
        weight_g: typeof p.weight_g === 'number' ? p.weight_g : null,
        dimensions_mm: dims && typeof dims.length === 'number' && typeof dims.width === 'number' && typeof dims.height === 'number'
          ? { length: dims.length, width: dims.width, height: dims.height } : null,
        unit_cost_cny: p.unit_cost_cny != null && String(p.unit_cost_cny).trim() ? String(p.unit_cost_cny) : null,
        currency: String(p.currency ?? 'CNY'),
        status: String(p.status ?? 'draft'),
        revision: typeof p.revision === 'number' ? p.revision : 1,
        record_sha256: String(p.record_sha256 ?? ''),
        actor: String(p.actor ?? ''),
        listing_count: typeof p.listing_count === 'number' ? p.listing_count : listings.length,
        readiness_summary: {
          total: typeof rs.total === 'number' ? rs.total : listings.length,
          ready: typeof rs.ready === 'number' ? rs.ready : 0,
          hold: typeof rs.hold === 'number' ? rs.hold : 0,
          blocked: typeof rs.blocked === 'number' ? rs.blocked : 0,
        },
        listings,
      };
    })
    .filter(p => !!p.canonical_sku);
  return {
    summary: {
      total_products: typeof s.total_products === 'number' ? s.total_products : products.length,
      total_listings: typeof s.total_listings === 'number' ? s.total_listings : 0,
      ready_listings: typeof s.ready_listings === 'number' ? s.ready_listings : 0,
      hold_listings: typeof s.hold_listings === 'number' ? s.hold_listings : 0,
      blocked_listings: typeof s.blocked_listings === 'number' ? s.blocked_listings : 0,
      compliance_pass_count: typeof s.compliance_pass_count === 'number' ? s.compliance_pass_count : 0,
      compliance_blocked_count: typeof s.compliance_blocked_count === 'number' ? s.compliance_blocked_count : 0,
      compliance_unavailable_count: typeof s.compliance_unavailable_count === 'number' ? s.compliance_unavailable_count : 0,
      active_markets: Array.isArray(s.active_markets) ? s.active_markets.map(String) : [],
    },
    products,
    read_only: o.read_only !== false,
  };
}

type FrozenConfirm =
  | { kind: 'product'; draft: ProductDraft }
  | { kind: 'listing'; draft: ListingDraft };

export function CanonicalCatalogPanel({ active = true, embedded = false }: { active?: boolean; embedded?: boolean }) {
  const [skuInput, setSkuInput] = useState('');
  const [appliedSku, setAppliedSku] = useState('');
  const [marketFilter, setMarketFilter] = useState('');
  const [topologyFilter, setTopologyFilter] = useState('');
  const [includeCompliance, setIncludeCompliance] = useState(true);

  const [data, setData] = useState<CanonicalCatalogData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const [editorTab, setEditorTab] = useState<'product' | 'listing'>('product');
  const [prodDraft, setProdDraft] = useState<ProductDraft>(emptyProductDraft);
  const [listDraft, setListDraft] = useState<ListingDraft>(() => emptyListingDraft());
  const [draftErr, setDraftErr] = useState('');

  const [frozen, setFrozen] = useState<FrozenConfirm | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [dialogErr, setDialogErr] = useState('');

  const revRef = useRef(0);
  const dlgRevRef = useRef(0);
  const busyRef = useRef(false);
  const reqRef = useRef<{ fp: string; key: string } | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false; }; }, []);

  const load = useCallback(async (preserveNotice = false, skuOverride?: string) => {
    const rev = ++revRef.current;
    setLoading(true);
    setError('');
    if (!preserveNotice) setNotice('');
    const args: Record<string, unknown> = { include_compliance: includeCompliance, limit: 100 };
    const sku = (skuOverride !== undefined ? skuOverride : appliedSku).trim();
    if (sku) args.canonical_sku = sku;
    if (marketFilter) args.market_id = marketFilter;
    if (topologyFilter) args.channel_topology = topologyFilter;
    try {
      const raw = await api<unknown>('commerce_canonical_catalog_get', args);
      if (mountedRef.current && rev === revRef.current) setData(normalizeCatalog(raw));
    } catch (e) {
      if (!mountedRef.current || rev !== revRef.current) return;
      if (isCatalogUnavailable(e)) setNotice('多站点标准商品目录接口尚未挂载（等待后端接入），本面板已就绪。');
      else setError(catalogErrorText(e));
    } finally {
      if (mountedRef.current && rev === revRef.current) setLoading(false);
    }
  }, [appliedSku, marketFilter, topologyFilter, includeCompliance]);

  useEffect(() => { if (active) void load(true); }, [active, load]);
  if (!active) return null;

  function openConfirm(event: FormEvent) {
    event.preventDefault();
    if (busy || busyRef.current) return;
    if (editorTab === 'product') {
      const err = validateProductDraft(prodDraft);
      if (err) { setDraftErr(err); return; }
      setFrozen({ kind: 'product', draft: { ...prodDraft } });
    } else {
      const err = validateListingDraft(listDraft);
      if (err) { setDraftErr(err); return; }
      setFrozen({ kind: 'listing', draft: { ...listDraft } });
    }
    dlgRevRef.current += 1;
    reqRef.current = null;
    setDraftErr('');
    setConfirmed(false);
    setDialogErr('');
  }

  function closeConfirm() {
    if (busy || busyRef.current) return;
    dlgRevRef.current += 1;
    setFrozen(null);
    setDialogErr('');
  }

  async function submitConfirm(event: FormEvent) {
    event.preventDefault();
    if (!frozen || busy || busyRef.current || !confirmed) return;
    busyRef.current = true;
    const rev = dlgRevRef.current;
    setBusy(true);
    setDialogErr('');
    try {
      const fp = JSON.stringify(frozen);
      if (reqRef.current?.fp !== fp) reqRef.current = { fp, key: newKey() };
      const tool = frozen.kind === 'product' ? 'commerce_canonical_product_upsert' : 'commerce_market_listing_upsert';
      const payload = frozen.kind === 'product'
        ? buildProductUpsertRequest(frozen.draft, confirmed, reqRef.current.key)
        : buildListingUpsertRequest(frozen.draft, confirmed, reqRef.current.key);
      const res = await api<{ action?: string; reused?: boolean; product?: CanonicalProductItem; listing?: MarketListingItem }>(tool, payload);
      if (!mountedRef.current) return;
      if (rev === dlgRevRef.current) { reqRef.current = null; setFrozen(null); }
      const verb = res.reused ? '幂等复用' : res.action === 'updated' ? '已更新' : '已新建';
      setNotice(
        frozen.kind === 'product'
          ? `标准商品 ${frozen.draft.canonical_sku.trim()} ${verb}（仅写本机目录，未推送外部平台）。`
          : `站点映射 ${frozen.draft.canonical_sku.trim()} · ${frozen.draft.market_id}/${frozen.draft.site_code} ${verb}（仅写本机目录）。`,
      );
      if (frozen.kind === 'product' && res.product?.record_sha256) {
        setProdDraft(p => p.canonical_sku.trim() === frozen.draft.canonical_sku.trim() ? { ...p, expected_record_sha256: res.product!.record_sha256 } : p);
      } else if (frozen.kind === 'listing' && res.listing?.record_sha256) {
        setListDraft(l => l.canonical_sku.trim() === frozen.draft.canonical_sku.trim() && l.market_id === frozen.draft.market_id && l.site_code === frozen.draft.site_code
          ? { ...l, expected_record_sha256: res.listing!.record_sha256 } : l);
      }
    } catch (e) {
      if (mountedRef.current && rev === dlgRevRef.current) setDialogErr(catalogErrorText(e));
      return;
    } finally {
      busyRef.current = false;
      if (mountedRef.current && rev === dlgRevRef.current) setBusy(false);
    }
    await load(true);
  }

  const lm = MARKET_MAP.get(listDraft.market_id) || CATALOG_MARKETS[0];

  return (
    <div className={embedded ? undefined : 'r-page'} data-ai-page="platforms" data-ai-section="canonical-catalog">
      <Panel title="一盘货多站点商品目录（Canonical → Market Listings）" action={<Button disabled={loading} onClick={() => void load()}>{loading ? '读取中…' : '刷新目录'}</Button>}>
        <div className="r-setup-strip">
          <div>
            <div className="r-tags">
              <Badge tone="blue">本地一盘货主数据 · 确认后写入</Badge>
              <Badge tone="gray">联动合规金库只读判定</Badge>
            </div>
            <p>维护标准 SKU 到 Ozon、Amazon Pan-EU、TikTok 欧洲跨站及 Mercado CBT 的父/子站点映射；东南亚（Tier 4）禁止激活。</p>
          </div>
        </div>

        <form onSubmit={e => { e.preventDefault(); const t = skuInput.trim(); if (t === appliedSku) void load(false, t); else setAppliedSku(t); }}>
          <div className="r-list-filters">
            <label className="ui-field">标准 SKU<input maxLength={128} value={skuInput} onChange={e => setSkuInput(e.target.value)} placeholder="留空查全部" /></label>
            <label className="ui-field">目标市场<select aria-label="目录市场筛选" value={marketFilter} onChange={e => setMarketFilter(e.target.value)}><option value="">全部市场</option>{CATALOG_MARKETS.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}</select></label>
            <label className="ui-field">多站拓扑<select aria-label="多站拓扑筛选" value={topologyFilter} onChange={e => setTopologyFilter(e.target.value)}><option value="">全部拓扑</option>{TOPOLOGIES.map(([id, lbl]) => <option key={id} value={id}>{lbl}</option>)}</select></label>
            <label className="r-alert-confirm"><input type="checkbox" checked={includeCompliance} onChange={e => setIncludeCompliance(e.target.checked)} /><span>实时联动合规门禁</span></label>
            <div className="r-actions"><Button type="submit" disabled={loading}>筛选</Button>{(skuInput || appliedSku) && <Button onClick={() => { setSkuInput(''); setAppliedSku(''); }}>清除</Button>}</div>
          </div>
        </form>

        <ErrorNotice>{error}</ErrorNotice>
        {notice && <p className="r-feedback" role="status">{notice}</p>}

        {data && (
          <>
            <dl className="r-breakdown" aria-label="多站点目录汇总">
              <div><dt>标准商品</dt><dd className="r-number">{data.summary.total_products}</dd></div>
              <div><dt>站点映射</dt><dd className="r-number">{data.summary.total_listings}</dd></div>
              <div><dt>就绪（READY）</dt><dd className="r-number">{data.summary.ready_listings}</dd></div>
              <div><dt>待补齐（HOLD）</dt><dd className="r-number">{data.summary.hold_listings}</dd></div>
              <div><dt>已阻断（BLOCKED）</dt><dd className="r-number">{data.summary.blocked_listings}</dd></div>
              <div><dt>合规通过 / 阻断</dt><dd className="r-number">{data.summary.compliance_pass_count} / {data.summary.compliance_blocked_count}</dd></div>
            </dl>
            {data.summary.active_markets.length > 0 && <p className="r-footnote">覆盖市场：{data.summary.active_markets.join('、')}</p>}
          </>
        )}

        {data?.products.length ? data.products.map(p => (
          <div key={p.canonical_sku} className="r-stage">
            <div className="r-scope-line">
              <strong>{p.canonical_sku} · {p.title}</strong>
              <Badge tone="gray">{p.category} · {p.status}</Badge>
              {p.hs_code && <Badge tone="gray">HS {p.hs_code}</Badge>}
              {p.unit_cost_cny && <Badge tone="blue">{p.unit_cost_cny} {p.currency}</Badge>}
              <Button onClick={() => { setEditorTab('product'); setProdDraft({ canonical_sku: p.canonical_sku, title: p.title, category: p.category, hs_code: p.hs_code, weight_g: p.weight_g ? String(p.weight_g) : '', length_mm: p.dimensions_mm ? String(p.dimensions_mm.length) : '', width_mm: p.dimensions_mm ? String(p.dimensions_mm.width) : '', height_mm: p.dimensions_mm ? String(p.dimensions_mm.height) : '', unit_cost_cny: p.unit_cost_cny || '', status: p.status, expected_record_sha256: p.record_sha256, actor: p.actor || 'operator' }); setDraftErr(''); }}>编辑主档</Button>
              <Button onClick={() => { setEditorTab('listing'); setListDraft(emptyListingDraft(p.canonical_sku)); setDraftErr(''); }}>新增站点映射</Button>
            </div>
            {p.listings.length > 0 ? (
              <div className="r-table-wrap" tabIndex={0} aria-label={`${p.canonical_sku} 站点映射表`}>
                <table>
                  <thead><tr><th>市场 / 站点</th><th>拓扑与外部 ID</th><th>履约与售价</th><th>合规门禁 / 就绪度</th><th>操作</th></tr></thead>
                  <tbody>
                    {p.listings.map(l => {
                      const rb = readinessBadge(l.readiness);
                      const cb = l.compliance_gate ? readinessBadge(l.compliance_gate.status) : null;
                      return (
                        <tr key={l.listing_id}>
                          <td><strong>{l.market_id}</strong> · {l.site_code}<div><Badge tone="gray">{l.listing_state}</Badge></div></td>
                          <td className="r-readable"><div>{l.channel_topology}</div><small>父：{l.parent_external_id || '—'} · 子：{l.site_external_id || '—'}</small></td>
                          <td className="r-readable"><div>{l.fulfillment_mode}</div><div>{l.price_amount ? `${l.price_amount} ${l.price_currency || ''}` : '未定价'}</div></td>
                          <td className="r-readable">
                            <div className="r-tags"><Badge tone={rb.tone}>{rb.label}</Badge>{cb && <Badge tone={cb.tone}>合规 {cb.label}</Badge>}</div>
                            {l.readiness_reasons.length > 0 && <small>{l.readiness_reasons.join('；')}</small>}
                          </td>
                          <td><Button onClick={() => { setEditorTab('listing'); setListDraft({ canonical_sku: l.canonical_sku, market_id: l.market_id, site_code: l.site_code, fulfillment_mode: l.fulfillment_mode, channel_topology: l.channel_topology, listing_state: l.listing_state, parent_external_id: l.parent_external_id, site_external_id: l.site_external_id, price_amount: l.price_amount || '', price_currency: l.price_currency || (MARKET_MAP.get(l.market_id)?.currencies[0] || 'USD'), expected_record_sha256: l.record_sha256, actor: l.actor || 'operator' }); setDraftErr(''); }}>编辑</Button></td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : <Empty>该标准商品尚未绑定目标站点映射。</Empty>}
          </div>
        )) : !loading && !error && !notice && <Empty>暂无标准商品记录，请在下方创建一盘货主档。</Empty>}
      </Panel>

      <Panel title="登记 / 更新一盘货主档与站点映射" action={<Badge tone="blue">冻结预检 · 二次确认</Badge>}>
        <div className="r-tabs" role="group" aria-label="目录编辑类型">
          <Button aria-pressed={editorTab === 'product'} onClick={() => { setEditorTab('product'); setDraftErr(''); }}>标准商品主档</Button>
          <Button aria-pressed={editorTab === 'listing'} onClick={() => { setEditorTab('listing'); setDraftErr(''); }}>多站点映射</Button>
        </div>
        <form onSubmit={openConfirm}>
          {editorTab === 'product' ? (
            <div className="r-cost-fields">
              <label className="ui-field">标准 SKU（必填）<input required maxLength={128} value={prodDraft.canonical_sku} onChange={e => setProdDraft(p => applyProductDraftPatch(p, { canonical_sku: e.target.value }))} placeholder="如 SKU-CANON-01" /></label>
              <label className="ui-field">商品标题（必填）<input required maxLength={200} value={prodDraft.title} onChange={e => setProdDraft(p => applyProductDraftPatch(p, { title: e.target.value }))} /></label>
              <label className="ui-field">类目<select aria-label="标准商品类目" value={prodDraft.category} onChange={e => setProdDraft(p => applyProductDraftPatch(p, { category: e.target.value }))}>{CATEGORIES.map(c => <option key={c} value={c}>{c}</option>)}</select></label>
              <label className="ui-field">HS 编码（6–10 位）<input maxLength={24} value={prodDraft.hs_code} onChange={e => setProdDraft(p => applyProductDraftPatch(p, { hs_code: e.target.value }))} placeholder="如 8504.40.9550" /></label>
              <label className="ui-field">采购单价（CNY）<input value={prodDraft.unit_cost_cny} onChange={e => setProdDraft(p => applyProductDraftPatch(p, { unit_cost_cny: e.target.value }))} placeholder="如 38.50" /></label>
              <label className="ui-field">重量（g）<input value={prodDraft.weight_g} onChange={e => setProdDraft(p => applyProductDraftPatch(p, { weight_g: e.target.value }))} placeholder="正整数" /></label>
              <label className="ui-field">状态<select aria-label="标准商品状态" value={prodDraft.status} onChange={e => setProdDraft(p => applyProductDraftPatch(p, { status: e.target.value }))}><option value="draft">draft</option><option value="active">active</option><option value="paused">paused</option><option value="archived">archived</option></select></label>
              <label className="ui-field">操作人<input maxLength={80} value={prodDraft.actor} onChange={e => setProdDraft(p => applyProductDraftPatch(p, { actor: e.target.value }))} /></label>
            </div>
          ) : (
            <div className="r-cost-fields">
              <label className="ui-field">标准 SKU（必填）<input required maxLength={128} value={listDraft.canonical_sku} onChange={e => setListDraft(l => applyListingDraftPatch(l, { canonical_sku: e.target.value }))} placeholder="已建档的标准 SKU" /></label>
              <label className="ui-field">目标市场<select aria-label="映射目标市场" value={listDraft.market_id} onChange={e => setListDraft(l => applyListingDraftPatch(l, { market_id: e.target.value }))}>{CATALOG_MARKETS.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}</select></label>
              <label className="ui-field">站点代码<select aria-label="映射站点代码" value={listDraft.site_code} onChange={e => setListDraft(l => applyListingDraftPatch(l, { site_code: e.target.value }))}>{lm.sites.map(s => <option key={s} value={s}>{s}</option>)}</select></label>
              <label className="ui-field">履约模式<select aria-label="映射履约模式" value={listDraft.fulfillment_mode} onChange={e => setListDraft(l => applyListingDraftPatch(l, { fulfillment_mode: e.target.value }))}>{lm.modes.map(m => <option key={m} value={m}>{m}</option>)}</select></label>
              <label className="ui-field">多站拓扑<select aria-label="映射多站拓扑" value={listDraft.channel_topology} onChange={e => setListDraft(l => applyListingDraftPatch(l, { channel_topology: e.target.value }))}>{TOPOLOGIES.map(([id, lbl]) => <option key={id} value={id}>{lbl}</option>)}</select></label>
              <label className="ui-field">站点状态<select aria-label="映射站点状态" value={listDraft.listing_state} onChange={e => setListDraft(l => applyListingDraftPatch(l, { listing_state: e.target.value }))}><option value="draft">draft</option><option value="ready">ready</option><option value="active">active</option><option value="paused">paused</option><option value="blocked">blocked</option></select></label>
              <label className="ui-field">父外部 ID（ASIN/CBT）<input maxLength={160} value={listDraft.parent_external_id} onChange={e => setListDraft(l => applyListingDraftPatch(l, { parent_external_id: e.target.value }))} /></label>
              <label className="ui-field">子站点 ID（MLM/Ozon）<input maxLength={160} value={listDraft.site_external_id} onChange={e => setListDraft(l => applyListingDraftPatch(l, { site_external_id: e.target.value }))} /></label>
              <label className="ui-field">售价（exact Decimal）<input value={listDraft.price_amount} onChange={e => setListDraft(l => applyListingDraftPatch(l, { price_amount: e.target.value }))} placeholder="如 29.99" /></label>
              <label className="ui-field">币种<select aria-label="映射币种" value={listDraft.price_currency} onChange={e => setListDraft(l => applyListingDraftPatch(l, { price_currency: e.target.value }))}>{lm.currencies.map(c => <option key={c} value={c}>{c}</option>)}</select></label>
            </div>
          )}
          <ErrorNotice>{draftErr}</ErrorNotice>
          <div className="r-form-actions">
            <Button type="submit" primary disabled={busy}>预检并确认保存</Button>
            <Button disabled={busy} onClick={() => { if (editorTab === 'product') setProdDraft(emptyProductDraft()); else setListDraft(emptyListingDraft()); setDraftErr(''); }}>重置草稿</Button>
          </div>
        </form>
      </Panel>

      {frozen && (
        <Dialog title="确认写入多站点商品目录" close={closeConfirm}>
          <form onSubmit={e => void submitConfirm(e)}>
            <div className="r-tags">
              <Badge tone="blue">{frozen.kind === 'product' ? '标准商品主档' : '多站点映射'}</Badge>
              <Badge tone="gray">{frozen.draft.canonical_sku.trim()}</Badge>
              {frozen.kind === 'listing' && <Badge tone="gray">{frozen.draft.market_id} · {frozen.draft.site_code}</Badge>}
            </div>
            <ErrorNotice>{dialogErr}</ErrorNotice>
            <dl className="r-breakdown">
              {frozen.kind === 'product' ? (
                <>
                  <div><dt>标题 / 类目</dt><dd>{frozen.draft.title.trim()} ({frozen.draft.category})</dd></div>
                  <div><dt>HS / 成本</dt><dd>{frozen.draft.hs_code.trim() || '—'} · {frozen.draft.unit_cost_cny.trim() ? `${frozen.draft.unit_cost_cny.trim()} CNY` : '未填'}</dd></div>
                  <div><dt>状态</dt><dd>{frozen.draft.status}</dd></div>
                </>
              ) : (
                <>
                  <div><dt>拓扑 / 履约</dt><dd>{frozen.draft.channel_topology} · {frozen.draft.fulfillment_mode}</dd></div>
                  <div><dt>售价 / 状态</dt><dd>{frozen.draft.price_amount.trim() ? `${frozen.draft.price_amount.trim()} ${frozen.draft.price_currency}` : '未填'} · {frozen.draft.listing_state}</dd></div>
                </>
              )}
              {frozen.draft.expected_record_sha256 && <div><dt>基线 SHA-256</dt><dd><code>{frozen.draft.expected_record_sha256.slice(0, 16)}…</code></dd></div>}
            </dl>
            <label className="r-alert-confirm">
              <input type="checkbox" required checked={confirmed} disabled={busy} onChange={e => setConfirmed(e.target.checked)} />
              <span>我已核对以上冻结字段，确认原子写入本机多站点目录（不触发任何外部平台上架）。</span>
            </label>
            <div className="r-form-actions">
              <Button type="submit" primary disabled={busy || !confirmed}>{busy ? '写入中…' : '确认写入目录'}</Button>
              <Button disabled={busy} onClick={closeConfirm}>取消</Button>
            </div>
          </form>
        </Dialog>
      )}
    </div>
  );
}
