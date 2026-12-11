import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage, errorText, newKey } from './api';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

export interface WarehouseLotItem {
  lot_id: string;
  canonical_sku: string;
  warehouse_code: string;
  warehouse_type: string;
  market_id: string;
  qty_received: number;
  qty_available: number;
  qty_reserved: number;
  qty_consumed: number;
  unit_purchase_cost: string | null;
  unit_freight_cost: string | null;
  unit_duty_cost: string | null;
  unit_prep_cost: string | null;
  landed_unit_cost: string | null;
  landed_cost_status: string;
  missing_cost_fields: string[];
  cost_currency: string;
  received_at: string;
  notes: string;
  revision: number;
  record_sha256: string;
  actor: string;
}

export interface InboundShipmentItem {
  shipment_id: string;
  source_lot_id: string;
  canonical_sku: string;
  dest_warehouse_code: string;
  dest_warehouse_type: string;
  dest_market_id: string;
  dest_lot_id: string | null;
  qty_shipped: number;
  freight_total: string | null;
  duty_total: string | null;
  cost_currency: string;
  transit_days_est: number | null;
  status: string;
  dispatched_at: string | null;
  eta_at: string | null;
  received_at: string | null;
  notes: string;
  revision: number;
  record_sha256: string;
  actor: string;
}

export interface FifoPreviewData {
  canonical_sku: string;
  qty_requested: number;
  sufficient: boolean;
  shortfall_qty: number;
  cost_currency: string | null;
  total_landed_cost: string | null;
  weighted_avg_unit_cost: string | null;
  cost_status: string;
  slices: { lot_id: string; warehouse_code: string; market_id: string; received_at: string; qty_allocated: number; landed_unit_cost: string | null; slice_cost: string | null; cost_currency: string }[];
}

export interface InventoryHealthItem {
  canonical_sku: string;
  market_id: string;
  warehouse_types: string[];
  has_fba: boolean;
  qty_available: number;
  qty_reserved: number;
  qty_in_transit: number;
  daily_sales_velocity: string | null;
  days_of_supply: string | null;
  days_of_supply_with_inbound: string | null;
  transit_days_est: number | null;
  low_inventory_risk: boolean | null;
  stockout_risk: boolean | null;
  health_status: string;
  unmeasured_reason: string | null;
}

export interface WarehouseLotsData {
  summary: {
    lot_count: number;
    active_lot_count: number;
    shipment_count: number;
    in_transit_shipment_count: number;
    total_qty_available: number;
    total_qty_reserved: number;
    total_qty_in_transit: number;
    stockout_risk_count: number;
    low_inventory_risk_count: number;
    unmeasured_health_count: number;
    incomplete_cost_lot_count: number;
  };
  lots: WarehouseLotItem[];
  shipments: InboundShipmentItem[];
  fifo_preview: FifoPreviewData | null;
  inventory_health: InventoryHealthItem[];
}

export interface LotDraft {
  lot_id: string;
  canonical_sku: string;
  warehouse_code: string;
  warehouse_type: string;
  market_id: string;
  qty_received: string;
  cost_currency: string;
  unit_purchase_cost: string;
  unit_freight_cost: string;
  unit_duty_cost: string;
  unit_prep_cost: string;
  received_at: string;
  notes: string;
  expected_record_sha256: string;
  actor: string;
}

export interface ShipmentDraft {
  shipment_id: string;
  source_lot_id: string;
  canonical_sku: string;
  dest_warehouse_code: string;
  dest_warehouse_type: string;
  dest_market_id: string;
  qty_shipped: string;
  cost_currency: string;
  freight_total: string;
  duty_total: string;
  transit_days_est: string;
  status: string;
  dispatched_at: string;
  eta_at: string;
  received_at: string;
  notes: string;
  expected_record_sha256: string;
  actor: string;
}

export const WAREHOUSE_TYPES: readonly [string, string][] = [
  ['cn_staging', '国内备货仓（cn_staging）'],
  ['us_3pl', '美国三方仓（us_3pl）'],
  ['fba', 'Amazon FBA'],
  ['fbt', 'TikTok FBT'],
  ['ml_full', 'Mercado FULL'],
  ['eu_3pl', '欧洲三方仓（eu_3pl）'],
  ['mena_3pl', '中东三方仓（mena_3pl）'],
  ['ozon_ogl', 'Ozon OGL'],
  ['ozon_fbp', 'Ozon FBP'],
];

const LOT_MARKETS: readonly [string, string][] = [
  ['cn_origin', '中国国内起运仓（仅 cn_staging）'],
  ['ozon_ru', 'Ozon 俄罗斯'],
  ['amazon_us', 'Amazon 北美'],
  ['amazon_eu', 'Amazon 欧洲'],
  ['amazon_me', 'Amazon 中东'],
  ['tiktok_us', 'TikTok 北美'],
  ['tiktok_eu', 'TikTok 欧洲'],
  ['tiktok_me', 'TikTok 中东'],
  ['mercado_mx', 'Mercado 墨西哥'],
  ['mercado_br', 'Mercado 巴西'],
  ['mercado_cl', 'Mercado 智利'],
  ['mercado_co', 'Mercado 哥伦比亚'],
];

const DEST_MARKETS = LOT_MARKETS.filter(([id]) => id !== 'cn_origin');
export const CURRENCIES = ['CNY', 'USD', 'CAD', 'EUR', 'GBP', 'RUB', 'AED', 'SAR', 'MXN', 'BRL', 'CLP', 'COP'];
const DEC_NONNEG_RE = /^\d+(?:\.\d{1,4})?$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const SHA_RE = /^[0-9a-f]{64}$/;
const CTRL_RE = /[\x00-\x1f\x7f]/;

export const WAREHOUSE_ERRORS: Record<string, string> = {
  confirmation_required: '请勾选确认后再写入多仓账本。',
  idempotency_conflict: '该幂等请求键已绑定不同参数，请重新预检。',
  lot_record_changed: '批次记录已被其它窗口更新，请刷新核对。',
  lot_expected_record_sha256_required: '更新已有批次需携带原记录 SHA-256 基线。',
  shipment_record_changed: '头程单已被其它窗口更新，请刷新核对。',
  shipment_expected_record_sha256_required: '更新/签收/取消头程单需携带原记录 SHA-256 基线。',
  shipment_status_terminal: '已签收或已取消的头程单处于终态，不可再修改。',
  shipment_received_at_required: '签收头程入库时必须填写实收日期（YYYY-MM-DD）。',
  invalid_shipment_dates: '头程发货或实收日期不能早于来源批次入库日期。',
  invalid_market_for_warehouse_type: '所选仓库类型与目标市场不匹配。',
  invalid_cost_currency: '成本币种不在受支持的 ISO 币种白名单中。',
  insufficient_lot_available_qty: '来源批次可用库存不足，已阻断拆单。',
  currency_mismatch: '头程币种必须与来源批次币种一致（不隐式换汇）。',
  market_deferred_sea_blocked: '东南亚（Tier 4 暂缓）市场禁止创建批次或头程。',
  invalid_cost_value: '成本金额必须为合法非负十进制数字（最多 4 位小数）。',
  invalid_received_at: '日期格式无效，请使用合法 YYYY-MM-DD。',
  source_lot_not_found: '找不到指定的来源批次号。',
  source_lot_sku_mismatch: '来源批次的 SKU 与填写的标准 SKU 不一致。',
};

export function warehouseErrorText(e: unknown): string {
  return WAREHOUSE_ERRORS[errorMessage(e)] || errorText(e);
}

export function isWarehouseUnavailable(e: unknown): boolean {
  const m = errorMessage(e);
  return m === 'unknown_tool' || m.includes('unknown_tool');
}

export function healthBadge(status: string): { label: string; tone: string } {
  if (status === 'healthy') return { label: '库存健康', tone: 'success' };
  if (status === 'low_inventory_risk') return { label: '低库存费风险 (<28d)', tone: 'warning' };
  if (status === 'stockout_risk') return { label: '断货风险', tone: 'danger' };
  if (status === 'unmeasured') return { label: '未度量', tone: 'gray' };
  return { label: status || '未知', tone: 'gray' };
}

function validDate(v: string): boolean {
  const t = v.trim();
  if (!DATE_RE.test(t)) return false;
  const ms = Date.parse(`${t}T00:00:00Z`);
  return Number.isFinite(ms) && new Date(ms).toISOString().slice(0, 10) === t;
}

function posInt(v: string): number | null {
  const t = v.trim();
  if (!/^[1-9]\d{0,7}$/.test(t)) return null;
  const n = Number(t);
  return Number.isSafeInteger(n) && n > 0 ? n : null;
}

export function emptyLotDraft(): LotDraft {
  return { lot_id: '', canonical_sku: '', warehouse_code: '', warehouse_type: 'cn_staging', market_id: 'cn_origin', qty_received: '', cost_currency: 'USD', unit_purchase_cost: '', unit_freight_cost: '', unit_duty_cost: '', unit_prep_cost: '', received_at: '', notes: '', expected_record_sha256: '', actor: 'operator' };
}

export function emptyShipmentDraft(sourceLotId = '', sku = '', currency = 'USD'): ShipmentDraft {
  return { shipment_id: '', source_lot_id: sourceLotId, canonical_sku: sku, dest_warehouse_code: '', dest_warehouse_type: 'fba', dest_market_id: 'amazon_us', qty_shipped: '', cost_currency: currency, freight_total: '', duty_total: '', transit_days_est: '', status: 'planned', dispatched_at: '', eta_at: '', received_at: '', notes: '', expected_record_sha256: '', actor: 'operator' };
}

export function applyLotDraftPatch(prev: LotDraft, patch: Partial<LotDraft>): LotDraft {
  const next = { ...prev, ...patch };
  if (patch.warehouse_type && patch.warehouse_type !== 'cn_staging' && next.market_id === 'cn_origin') next.market_id = 'amazon_us';
  if (patch.lot_id !== undefined && patch.lot_id !== prev.lot_id && !('expected_record_sha256' in patch)) next.expected_record_sha256 = '';
  return next;
}

export function applyShipmentDraftPatch(prev: ShipmentDraft, patch: Partial<ShipmentDraft>): ShipmentDraft {
  const next = { ...prev, ...patch };
  if (patch.shipment_id !== undefined && patch.shipment_id !== prev.shipment_id && !('expected_record_sha256' in patch)) next.expected_record_sha256 = '';
  return next;
}

export function validateLotDraft(d: LotDraft): string | null {
  if (!d.canonical_sku.trim() || CTRL_RE.test(d.canonical_sku)) return '请填写标准商品 SKU。';
  if (!d.warehouse_code.trim() || CTRL_RE.test(d.warehouse_code)) return '请填写仓库代码（如 CN-SZ-01 / FBA-ONT8）。';
  if (d.market_id === 'cn_origin' && d.warehouse_type !== 'cn_staging') return 'cn_origin 市场仅适用于国内备货仓（cn_staging）。';
  if (posInt(d.qty_received) === null) return '入库数量必须为正整数。';
  if (!/^[A-Z]{3}$/.test(d.cost_currency.trim().toUpperCase())) return '成本币种需为 3 位大写字母。';
  for (const v of [d.unit_purchase_cost, d.unit_freight_cost, d.unit_duty_cost, d.unit_prep_cost]) {
    if (v.trim() && !DEC_NONNEG_RE.test(v.trim())) return WAREHOUSE_ERRORS.invalid_cost_value;
  }
  if (!validDate(d.received_at)) return '请明确填写合法入库日期（YYYY-MM-DD）；系统不会自动编造当天日期。';
  if (d.expected_record_sha256.trim() && !SHA_RE.test(d.expected_record_sha256.trim())) return '基线 SHA-256 格式无效。';
  return null;
}

export function buildLotUpsertRequest(d: LotDraft, confirmed: boolean, key: string): Record<string, unknown> {
  if (!confirmed) throw Error('confirmation_required');
  const err = validateLotDraft(d);
  if (err) throw Error(err);
  const out: Record<string, unknown> = {
    canonical_sku: d.canonical_sku.trim(),
    warehouse_code: d.warehouse_code.trim(),
    warehouse_type: d.warehouse_type,
    market_id: d.market_id,
    qty_received: posInt(d.qty_received),
    cost_currency: d.cost_currency.trim().toUpperCase(),
    received_at: d.received_at.trim(),
    confirmed: true,
    idempotency_key: key.trim(),
  };
  if (d.lot_id.trim()) out.lot_id = d.lot_id.trim();
  if (d.unit_purchase_cost.trim()) out.unit_purchase_cost = d.unit_purchase_cost.trim();
  if (d.unit_freight_cost.trim()) out.unit_freight_cost = d.unit_freight_cost.trim();
  if (d.unit_duty_cost.trim()) out.unit_duty_cost = d.unit_duty_cost.trim();
  if (d.unit_prep_cost.trim()) out.unit_prep_cost = d.unit_prep_cost.trim();
  if (d.notes.trim()) out.notes = d.notes.trim();
  if (d.expected_record_sha256.trim()) out.expected_record_sha256 = d.expected_record_sha256.trim();
  if (d.actor.trim()) out.actor = d.actor.trim();
  return out;
}

export function validateShipmentDraft(d: ShipmentDraft): string | null {
  if (!d.source_lot_id.trim() || CTRL_RE.test(d.source_lot_id)) return '请填写来源批次 ID。';
  if (!d.canonical_sku.trim() || CTRL_RE.test(d.canonical_sku)) return '请填写标准 SKU。';
  if (!d.dest_warehouse_code.trim() || CTRL_RE.test(d.dest_warehouse_code)) return '请填写目的仓代码。';
  if (posInt(d.qty_shipped) === null) return '头程拆分数量必须为正整数。';
  if (!/^[A-Z]{3}$/.test(d.cost_currency.trim().toUpperCase())) return '币种需为 3 位大写字母。';
  if (!d.shipment_id.trim() && (d.status === 'received' || d.status === 'cancelled')) return '新建头程单状态只能为 planned 或 in_transit。';
  if (d.shipment_id.trim() && !d.expected_record_sha256.trim()) return WAREHOUSE_ERRORS.shipment_expected_record_sha256_required;
  if (d.status === 'received' && !validDate(d.received_at)) return WAREHOUSE_ERRORS.shipment_received_at_required;
  for (const dt of [d.dispatched_at, d.eta_at, d.received_at]) {
    if (dt.trim() && !validDate(dt)) return WAREHOUSE_ERRORS.invalid_received_at;
  }
  for (const v of [d.freight_total, d.duty_total]) {
    if (v.trim() && !DEC_NONNEG_RE.test(v.trim())) return WAREHOUSE_ERRORS.invalid_cost_value;
  }
  if (d.transit_days_est.trim() && posInt(d.transit_days_est) === null) return '预计在途天数必须为正整数。';
  if (d.expected_record_sha256.trim() && !SHA_RE.test(d.expected_record_sha256.trim())) return '基线 SHA-256 格式无效。';
  return null;
}

export function buildShipmentUpsertRequest(d: ShipmentDraft, confirmed: boolean, key: string): Record<string, unknown> {
  if (!confirmed) throw Error('confirmation_required');
  const err = validateShipmentDraft(d);
  if (err) throw Error(err);
  const out: Record<string, unknown> = {
    source_lot_id: d.source_lot_id.trim(),
    canonical_sku: d.canonical_sku.trim(),
    dest_warehouse_code: d.dest_warehouse_code.trim(),
    dest_warehouse_type: d.dest_warehouse_type,
    dest_market_id: d.dest_market_id,
    qty_shipped: posInt(d.qty_shipped),
    cost_currency: d.cost_currency.trim().toUpperCase(),
    status: d.status,
    confirmed: true,
    idempotency_key: key.trim(),
  };
  if (d.shipment_id.trim()) out.shipment_id = d.shipment_id.trim();
  if (d.freight_total.trim()) out.freight_total = d.freight_total.trim();
  if (d.duty_total.trim()) out.duty_total = d.duty_total.trim();
  const td = posInt(d.transit_days_est);
  if (td !== null) out.transit_days_est = td;
  if (d.dispatched_at.trim()) out.dispatched_at = d.dispatched_at.trim();
  if (d.eta_at.trim()) out.eta_at = d.eta_at.trim();
  if (d.received_at.trim()) out.received_at = d.received_at.trim();
  if (d.notes.trim()) out.notes = d.notes.trim();
  if (d.expected_record_sha256.trim()) out.expected_record_sha256 = d.expected_record_sha256.trim();
  if (d.actor.trim()) out.actor = d.actor.trim();
  return out;
}

const optStr = (v: unknown): string | null => (v != null && String(v).trim() ? String(v).trim() : null);
const safeInt = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? Math.trunc(v) : 0);

export function normalizeWarehouseLots(raw: unknown): WarehouseLotsData {
  const o = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const s = (o.summary && typeof o.summary === 'object' ? o.summary : {}) as Record<string, unknown>;
  const lots: WarehouseLotItem[] = (Array.isArray(o.lots) ? o.lots : [])
    .filter((r): r is Record<string, unknown> => !!r && typeof r === 'object')
    .map(r => ({
      lot_id: String(r.lot_id ?? ''), canonical_sku: String(r.canonical_sku ?? ''), warehouse_code: String(r.warehouse_code ?? ''),
      warehouse_type: String(r.warehouse_type ?? ''), market_id: String(r.market_id ?? ''),
      qty_received: safeInt(r.qty_received), qty_available: safeInt(r.qty_available), qty_reserved: safeInt(r.qty_reserved), qty_consumed: safeInt(r.qty_consumed),
      unit_purchase_cost: optStr(r.unit_purchase_cost), unit_freight_cost: optStr(r.unit_freight_cost), unit_duty_cost: optStr(r.unit_duty_cost), unit_prep_cost: optStr(r.unit_prep_cost),
      landed_unit_cost: optStr(r.landed_unit_cost), landed_cost_status: String(r.landed_cost_status ?? 'incomplete'),
      missing_cost_fields: Array.isArray(r.missing_cost_fields) ? r.missing_cost_fields.map(String) : [],
      cost_currency: String(r.cost_currency ?? ''), received_at: String(r.received_at ?? ''), notes: String(r.notes ?? ''),
      revision: safeInt(r.revision) || 1, record_sha256: String(r.record_sha256 ?? ''), actor: String(r.actor ?? ''),
    })).filter(r => !!r.lot_id);

  const shipments: InboundShipmentItem[] = (Array.isArray(o.shipments) ? o.shipments : [])
    .filter((r): r is Record<string, unknown> => !!r && typeof r === 'object')
    .map(r => ({
      shipment_id: String(r.shipment_id ?? ''), source_lot_id: String(r.source_lot_id ?? ''), canonical_sku: String(r.canonical_sku ?? ''),
      dest_warehouse_code: String(r.dest_warehouse_code ?? ''), dest_warehouse_type: String(r.dest_warehouse_type ?? ''), dest_market_id: String(r.dest_market_id ?? ''),
      dest_lot_id: optStr(r.dest_lot_id), qty_shipped: safeInt(r.qty_shipped),
      freight_total: optStr(r.freight_total), duty_total: optStr(r.duty_total), cost_currency: String(r.cost_currency ?? ''),
      transit_days_est: typeof r.transit_days_est === 'number' ? Math.trunc(r.transit_days_est) : null,
      status: String(r.status ?? 'planned'), dispatched_at: optStr(r.dispatched_at), eta_at: optStr(r.eta_at), received_at: optStr(r.received_at),
      notes: String(r.notes ?? ''), revision: safeInt(r.revision) || 1, record_sha256: String(r.record_sha256 ?? ''), actor: String(r.actor ?? ''),
    })).filter(r => !!r.shipment_id);

  const fpRaw = o.fifo_preview && typeof o.fifo_preview === 'object' ? (o.fifo_preview as Record<string, unknown>) : null;
  const fifo_preview: FifoPreviewData | null = fpRaw ? {
    canonical_sku: String(fpRaw.canonical_sku ?? ''), qty_requested: safeInt(fpRaw.qty_requested),
    sufficient: fpRaw.sufficient === true, shortfall_qty: safeInt(fpRaw.shortfall_qty),
    cost_currency: optStr(fpRaw.cost_currency), total_landed_cost: optStr(fpRaw.total_landed_cost),
    weighted_avg_unit_cost: optStr(fpRaw.weighted_avg_unit_cost), cost_status: String(fpRaw.cost_status ?? ''),
    slices: (Array.isArray(fpRaw.slices) ? fpRaw.slices : []).filter((x): x is Record<string, unknown> => !!x && typeof x === 'object').map(x => ({
      lot_id: String(x.lot_id ?? ''), warehouse_code: String(x.warehouse_code ?? ''), market_id: String(x.market_id ?? ''),
      received_at: String(x.received_at ?? ''), qty_allocated: safeInt(x.qty_allocated),
      landed_unit_cost: optStr(x.landed_unit_cost), slice_cost: optStr(x.slice_cost), cost_currency: String(x.cost_currency ?? ''),
    })),
  } : null;

  const inventory_health: InventoryHealthItem[] = (Array.isArray(o.inventory_health) ? o.inventory_health : [])
    .filter((r): r is Record<string, unknown> => !!r && typeof r === 'object')
    .map(r => ({
      canonical_sku: String(r.canonical_sku ?? ''), market_id: String(r.market_id ?? ''),
      warehouse_types: Array.isArray(r.warehouse_types) ? r.warehouse_types.map(String) : [],
      has_fba: r.has_fba === true, qty_available: safeInt(r.qty_available), qty_reserved: safeInt(r.qty_reserved), qty_in_transit: safeInt(r.qty_in_transit),
      daily_sales_velocity: optStr(r.daily_sales_velocity), days_of_supply: optStr(r.days_of_supply), days_of_supply_with_inbound: optStr(r.days_of_supply_with_inbound),
      transit_days_est: typeof r.transit_days_est === 'number' ? Math.trunc(r.transit_days_est) : null,
      low_inventory_risk: typeof r.low_inventory_risk === 'boolean' ? r.low_inventory_risk : null,
      stockout_risk: typeof r.stockout_risk === 'boolean' ? r.stockout_risk : null,
      health_status: String(r.health_status ?? 'unmeasured'), unmeasured_reason: optStr(r.unmeasured_reason),
    }));

  return {
    summary: {
      lot_count: safeInt(s.lot_count), active_lot_count: safeInt(s.active_lot_count),
      shipment_count: safeInt(s.shipment_count), in_transit_shipment_count: safeInt(s.in_transit_shipment_count),
      total_qty_available: safeInt(s.total_qty_available), total_qty_reserved: safeInt(s.total_qty_reserved), total_qty_in_transit: safeInt(s.total_qty_in_transit),
      stockout_risk_count: safeInt(s.stockout_risk_count), low_inventory_risk_count: safeInt(s.low_inventory_risk_count),
      unmeasured_health_count: safeInt(s.unmeasured_health_count), incomplete_cost_lot_count: safeInt(s.incomplete_cost_lot_count),
    },
    lots, shipments, fifo_preview, inventory_health,
  };
}

type FrozenWhConfirm = { kind: 'lot'; draft: LotDraft } | { kind: 'shipment'; draft: ShipmentDraft };

export function WarehouseLotsPanel({ active = true, embedded = false }: { active?: boolean; embedded?: boolean }) {
  const [skuInput, setSkuInput] = useState('');
  const [velInput, setVelInput] = useState('');
  const [fifoSkuInput, setFifoSkuInput] = useState('');
  const [fifoQtyInput, setFifoQtyInput] = useState('');
  const [appliedQuery, setAppliedQuery] = useState({ sku: '', velocity: '', fifoSku: '', fifoQty: '' });
  const [marketFilter, setMarketFilter] = useState('');

  const [data, setData] = useState<WarehouseLotsData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const [editorTab, setEditorTab] = useState<'lot' | 'shipment'>('lot');
  const [lotDraft, setLotDraft] = useState<LotDraft>(emptyLotDraft);
  const [shipDraft, setShipDraft] = useState<ShipmentDraft>(() => emptyShipmentDraft());
  const [draftErr, setDraftErr] = useState('');

  const [frozen, setFrozen] = useState<FrozenWhConfirm | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [dialogErr, setDialogErr] = useState('');

  const revRef = useRef(0);
  const dlgRevRef = useRef(0);
  const busyRef = useRef(false);
  const reqRef = useRef<{ fp: string; key: string } | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false; }; }, []);

  const load = useCallback(async (preserveNotice = false, qOverride?: typeof appliedQuery) => {
    const rev = ++revRef.current;
    setLoading(true);
    setError('');
    if (!preserveNotice) setNotice('');
    const q = qOverride || appliedQuery;
    const args: Record<string, unknown> = { include_shipments: true, include_empty_lots: true, limit: 100 };
    if (q.sku) args.canonical_sku = q.sku;
    if (marketFilter) args.market_id = marketFilter;
    if (q.velocity) {
      if (!DEC_NONNEG_RE.test(q.velocity) || !/[1-9]/.test(q.velocity)) {
        setError('日销速度必须为正十进制数字。');
        setLoading(false);
        return;
      }
      args.daily_sales_velocity = q.velocity;
    }
    if (q.fifoSku || q.fifoQty) {
      const fQty = posInt(q.fifoQty);
      if (!q.fifoSku || fQty === null) {
        setError('FIFO 试算需同时填写 SKU 与正整数数量。');
        setLoading(false);
        return;
      }
      args.fifo_preview_sku = q.fifoSku;
      args.fifo_preview_qty = fQty;
    }
    try {
      const raw = await api<unknown>('commerce_warehouse_lots_get', args);
      if (mountedRef.current && rev === revRef.current) setData(normalizeWarehouseLots(raw));
    } catch (e) {
      if (!mountedRef.current || rev !== revRef.current) return;
      if (isWarehouseUnavailable(e)) setNotice('多仓批次与 FIFO 成本账本接口尚未挂载（等待后端接入），本面板已就绪。');
      else setError(warehouseErrorText(e));
    } finally {
      if (mountedRef.current && rev === revRef.current) setLoading(false);
    }
  }, [appliedQuery, marketFilter]);

  useEffect(() => { if (active) void load(true); }, [active, load]);
  if (!active) return null;

  function openConfirm(event: FormEvent) {
    event.preventDefault();
    if (busy || busyRef.current) return;
    if (editorTab === 'lot') {
      const err = validateLotDraft(lotDraft);
      if (err) { setDraftErr(err); return; }
      setFrozen({ kind: 'lot', draft: { ...lotDraft } });
    } else {
      const err = validateShipmentDraft(shipDraft);
      if (err) { setDraftErr(err); return; }
      setFrozen({ kind: 'shipment', draft: { ...shipDraft } });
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
      const tool = frozen.kind === 'lot' ? 'commerce_warehouse_lot_upsert' : 'commerce_inbound_shipment_upsert';
      const payload = frozen.kind === 'lot'
        ? buildLotUpsertRequest(frozen.draft, confirmed, reqRef.current.key)
        : buildShipmentUpsertRequest(frozen.draft, confirmed, reqRef.current.key);
      const res = await api<{ action?: string; reused?: boolean; lot?: WarehouseLotItem; shipment?: InboundShipmentItem; destination_lot?: WarehouseLotItem | null }>(tool, payload);
      if (!mountedRef.current) return;
      if (rev === dlgRevRef.current) { reqRef.current = null; setFrozen(null); }
      const verb = res.reused ? '幂等复用' : res.action === 'received' ? '已签收入目的仓' : res.action === 'cancelled' ? '已取消并退回库存' : res.action === 'updated' ? '已更新' : '已创建';
      setNotice(
        frozen.kind === 'lot'
          ? `多仓批次 ${res.lot?.lot_id || frozen.draft.canonical_sku} ${verb}（精确 Decimal 入账）。`
          : `头程单 ${res.shipment?.shipment_id || frozen.draft.source_lot_id} ${verb}${res.destination_lot ? `，已生成目的批次 ${res.destination_lot.lot_id}` : ''}。`,
      );
      if (frozen.kind === 'lot' && res.lot?.record_sha256) {
        const nextLot = res.lot;
        setLotDraft(p => (p.lot_id.trim() === (frozen.draft.lot_id.trim() || nextLot.lot_id) || p.canonical_sku.trim() === frozen.draft.canonical_sku.trim())
          ? { ...p, lot_id: nextLot.lot_id, expected_record_sha256: nextLot.record_sha256 } : p);
      } else if (frozen.kind === 'shipment') {
        const terminal = res.action === 'received' || res.action === 'cancelled' || res.shipment?.status === 'received' || res.shipment?.status === 'cancelled';
        if (terminal) {
          setShipDraft(emptyShipmentDraft());
        } else if (res.shipment?.record_sha256) {
          const nextSh = res.shipment;
          setShipDraft(s => (s.shipment_id.trim() === (frozen.draft.shipment_id.trim() || nextSh.shipment_id) || s.source_lot_id.trim() === frozen.draft.source_lot_id.trim())
            ? { ...s, shipment_id: nextSh.shipment_id, expected_record_sha256: nextSh.record_sha256 } : s);
        }
      }
    } catch (e) {
      if (mountedRef.current && rev === dlgRevRef.current) setDialogErr(warehouseErrorText(e));
      return;
    } finally {
      busyRef.current = false;
      if (mountedRef.current && rev === dlgRevRef.current) setBusy(false);
    }
    await load(true);
  }

  return (
    <div className={embedded ? undefined : 'r-page'} data-ai-page="platforms" data-ai-section="warehouse-lots">
      <Panel title="多仓 FIFO 批次与头程分仓账本" action={<Button disabled={loading} onClick={() => void load()}>{loading ? '读取中…' : '刷新库存账本'}</Button>}>
        <div className="r-setup-strip">
          <div>
            <div className="r-tags">
              <Badge tone="blue">精确 Decimal · FIFO 到岸成本</Badge>
              <Badge tone="gray">缺成本/缺日销诚实标为未度量</Badge>
            </div>
            <p>管理中国备货仓 → 美国/欧洲/中东/拉美/Ozon 多仓头程拆单、签收摊销、FIFO 成本试算与 FBA 28 天低库存预警。</p>
          </div>
        </div>

        <form onSubmit={e => {
          e.preventDefault();
          const next = { sku: skuInput.trim(), velocity: velInput.trim(), fifoSku: fifoSkuInput.trim(), fifoQty: fifoQtyInput.trim() };
          const same = next.sku === appliedQuery.sku && next.velocity === appliedQuery.velocity && next.fifoSku === appliedQuery.fifoSku && next.fifoQty === appliedQuery.fifoQty;
          if (same) void load(false, next);
          else { setNotice(''); setAppliedQuery(next); }
        }}>
          <div className="r-list-filters">
            <label className="ui-field">SKU 筛选<input maxLength={128} value={skuInput} onChange={e => setSkuInput(e.target.value)} placeholder="留空查全部" /></label>
            <label className="ui-field">市场筛选<select aria-label="多仓市场筛选" value={marketFilter} onChange={e => setMarketFilter(e.target.value)}><option value="">全部市场</option>{LOT_MARKETS.map(([id, lbl]) => <option key={id} value={id}>{lbl}</option>)}</select></label>
            <label className="ui-field">日销速度（可选，算可售天数）<input value={velInput} onChange={e => setVelInput(e.target.value)} placeholder="如 10" /></label>
            <label className="ui-field">FIFO 试算 SKU<input value={fifoSkuInput} onChange={e => setFifoSkuInput(e.target.value)} placeholder="可选" /></label>
            <label className="ui-field">FIFO 试算数量<input value={fifoQtyInput} onChange={e => setFifoQtyInput(e.target.value)} placeholder="正整数" /></label>
            <div className="r-actions"><Button type="submit" disabled={loading}>查询 / 试算</Button></div>
          </div>
        </form>

        <ErrorNotice>{error}</ErrorNotice>
        {notice && <p className="r-feedback" role="status">{notice}</p>}

        {data && (
          <dl className="r-breakdown" aria-label="多仓库存汇总">
            <div><dt>总可用 / 预留 / 在途</dt><dd className="r-number">{data.summary.total_qty_available} / {data.summary.total_qty_reserved} / {data.summary.total_qty_in_transit}</dd></div>
            <div><dt>活跃批次 / 在途头程</dt><dd className="r-number">{data.summary.active_lot_count} / {data.summary.in_transit_shipment_count}</dd></div>
            <div><dt>断货 / 低库存风险</dt><dd className="r-number">{data.summary.stockout_risk_count} / {data.summary.low_inventory_risk_count}</dd></div>
            <div><dt>缺成本批次 / 未度量健康</dt><dd className="r-number">{data.summary.incomplete_cost_lot_count} / {data.summary.unmeasured_health_count}</dd></div>
          </dl>
        )}

        {data?.fifo_preview && (
          <div className="r-stage" aria-label="FIFO 成本试算预览">
            <div className="r-scope-line">
              <strong>FIFO 试算：{data.fifo_preview.canonical_sku} × {data.fifo_preview.qty_requested} 件</strong>
              <Badge tone={data.fifo_preview.sufficient ? 'success' : 'danger'}>{data.fifo_preview.sufficient ? '库存充足' : `缺口 ${data.fifo_preview.shortfall_qty} 件`}</Badge>
              <Badge tone="blue">总成本：{data.fifo_preview.total_landed_cost ? `${data.fifo_preview.total_landed_cost} ${data.fifo_preview.cost_currency || ''}` : data.fifo_preview.cost_status}</Badge>
              {data.fifo_preview.weighted_avg_unit_cost && <Badge tone="gray">加权单价：{data.fifo_preview.weighted_avg_unit_cost} {data.fifo_preview.cost_currency || ''}</Badge>}
            </div>
          </div>
        )}

        {data?.inventory_health.length ? (
          <div className="r-stage" aria-label="库存健康与安全库存预警">
            <strong>库存健康与安全库存</strong>
            <div className="r-table-wrap" tabIndex={0}>
              <table>
                <thead><tr><th>SKU / 市场</th><th>可用 / 预留 / 在途</th><th>可售天数（含在途）</th><th>风险判定</th></tr></thead>
                <tbody>
                  {data.inventory_health.map(h => {
                    const b = healthBadge(h.health_status);
                    return (
                      <tr key={`${h.canonical_sku}-${h.market_id}`}>
                        <td><strong>{h.canonical_sku}</strong> · {h.market_id}</td>
                        <td className="r-number">{h.qty_available} / {h.qty_reserved} / {h.qty_in_transit}</td>
                        <td className="r-readable">{h.days_of_supply ? `${h.days_of_supply} 天（含在途 ${h.days_of_supply_with_inbound || '—'} 天）` : '未度量'}</td>
                        <td className="r-readable"><Badge tone={b.tone}>{b.label}</Badge>{h.unmeasured_reason && <small> · {h.unmeasured_reason}</small>}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}

        {data?.lots.length ? (
          <div className="r-stage" aria-label="多仓库存批次表">
            <strong>仓库批次台账</strong>
            <div className="r-table-wrap" tabIndex={0}>
              <table>
                <thead><tr><th>批次 / SKU</th><th>仓位 / 市场</th><th>可用 / 预留 / 入库</th><th>到岸单价</th><th>操作</th></tr></thead>
                <tbody>
                  {data.lots.map(lot => (
                    <tr key={lot.lot_id}>
                      <td><code>{lot.lot_id.slice(0, 14)}</code><div><strong>{lot.canonical_sku}</strong></div></td>
                      <td className="r-readable">{lot.warehouse_code} ({lot.warehouse_type})<div>{lot.market_id} · {lot.received_at}</div></td>
                      <td className="r-number">{lot.qty_available} / {lot.qty_reserved} / {lot.qty_received}</td>
                      <td className="r-readable">{lot.landed_unit_cost ? `${lot.landed_unit_cost} ${lot.cost_currency}` : `未补全 (${lot.missing_cost_fields.join(',') || 'cost'})`}</td>
                      <td>
                        <div className="r-actions">
                          <Button onClick={() => { setEditorTab('shipment'); setShipDraft(emptyShipmentDraft(lot.lot_id, lot.canonical_sku, lot.cost_currency)); setDraftErr(''); }}>建头程拆单</Button>
                          <Button onClick={() => { setEditorTab('lot'); setLotDraft({ lot_id: lot.lot_id, canonical_sku: lot.canonical_sku, warehouse_code: lot.warehouse_code, warehouse_type: lot.warehouse_type, market_id: lot.market_id, qty_received: String(lot.qty_received), cost_currency: lot.cost_currency, unit_purchase_cost: lot.unit_purchase_cost || '', unit_freight_cost: lot.unit_freight_cost || '', unit_duty_cost: lot.unit_duty_cost || '', unit_prep_cost: lot.unit_prep_cost || '', received_at: lot.received_at.slice(0, 10), notes: lot.notes, expected_record_sha256: lot.record_sha256, actor: lot.actor || 'operator' }); setDraftErr(''); }}>编辑</Button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : !loading && !error && !notice && <Empty>暂无多仓批次记录，请在下方入库首个采购批次。</Empty>}

        {data?.shipments.length ? (
          <div className="r-stage" aria-label="头程分仓单表">
            <strong>头程拆单与签收记录</strong>
            <div className="r-table-wrap" tabIndex={0}>
              <table>
                <thead><tr><th>头程单 / 来源批次</th><th>目的仓 / 市场</th><th>数量与运费关税</th><th>状态</th><th>操作</th></tr></thead>
                <tbody>
                  {data.shipments.map(sh => (
                    <tr key={sh.shipment_id}>
                      <td><code>{sh.shipment_id.slice(0, 14)}</code><div><small>{sh.canonical_sku} ← {sh.source_lot_id.slice(0, 12)}</small></div></td>
                      <td className="r-readable">{sh.dest_warehouse_code} ({sh.dest_warehouse_type})<div>{sh.dest_market_id}</div></td>
                      <td className="r-readable">{sh.qty_shipped} 件 · 运 {sh.freight_total || '—'} / 税 {sh.duty_total || '—'} {sh.cost_currency}</td>
                      <td><Badge tone={sh.status === 'received' ? 'success' : sh.status === 'cancelled' ? 'gray' : 'blue'}>{sh.status}</Badge></td>
                      <td>
                        {sh.status !== 'received' && sh.status !== 'cancelled' && (
                          <Button onClick={() => { setEditorTab('shipment'); setShipDraft({ shipment_id: sh.shipment_id, source_lot_id: sh.source_lot_id, canonical_sku: sh.canonical_sku, dest_warehouse_code: sh.dest_warehouse_code, dest_warehouse_type: sh.dest_warehouse_type, dest_market_id: sh.dest_market_id, qty_shipped: String(sh.qty_shipped), cost_currency: sh.cost_currency, freight_total: sh.freight_total || '', duty_total: sh.duty_total || '', transit_days_est: sh.transit_days_est ? String(sh.transit_days_est) : '', status: 'received', dispatched_at: sh.dispatched_at?.slice(0, 10) || '', eta_at: sh.eta_at?.slice(0, 10) || '', received_at: '', notes: sh.notes, expected_record_sha256: sh.record_sha256, actor: sh.actor || 'operator' }); setDraftErr(''); }}>签收入库</Button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}
      </Panel>

      <Panel title="登记采购批次 / 创建与签收头程拆单" action={<Badge tone="blue">原子扣减 · 二次确认</Badge>}>
        <div className="r-tabs" role="group" aria-label="多仓操作类型">
          <Button aria-pressed={editorTab === 'lot'} onClick={() => { setEditorTab('lot'); setDraftErr(''); }}>入库 / 更新批次</Button>
          <Button aria-pressed={editorTab === 'shipment'} onClick={() => { setEditorTab('shipment'); setDraftErr(''); }}>头程拆单 / 签收</Button>
        </div>
        <form onSubmit={openConfirm}>
          {editorTab === 'lot' ? (
            <div className="r-cost-fields">
              <label className="ui-field">标准 SKU（必填）<input required maxLength={128} value={lotDraft.canonical_sku} onChange={e => setLotDraft(p => applyLotDraftPatch(p, { canonical_sku: e.target.value }))} placeholder="如 SKU-CANON-01" /></label>
              <label className="ui-field">仓库代码（必填）<input required maxLength={64} value={lotDraft.warehouse_code} onChange={e => setLotDraft(p => applyLotDraftPatch(p, { warehouse_code: e.target.value }))} placeholder="如 CN-SZ-01" /></label>
              <label className="ui-field">仓库类型<select aria-label="批次仓库类型" value={lotDraft.warehouse_type} onChange={e => setLotDraft(p => applyLotDraftPatch(p, { warehouse_type: e.target.value }))}>{WAREHOUSE_TYPES.map(([id, lbl]) => <option key={id} value={id}>{lbl}</option>)}</select></label>
              <label className="ui-field">所属市场<select aria-label="批次所属市场" value={lotDraft.market_id} onChange={e => setLotDraft(p => applyLotDraftPatch(p, { market_id: e.target.value }))}>{(lotDraft.warehouse_type === 'cn_staging' ? LOT_MARKETS : DEST_MARKETS).map(([id, lbl]) => <option key={id} value={id}>{lbl}</option>)}</select></label>
              <label className="ui-field">入库数量（必填）<input required value={lotDraft.qty_received} onChange={e => setLotDraft(p => applyLotDraftPatch(p, { qty_received: e.target.value }))} placeholder="正整数" /></label>
              <label className="ui-field">成本币种<select aria-label="批次币种" value={lotDraft.cost_currency} onChange={e => setLotDraft(p => applyLotDraftPatch(p, { cost_currency: e.target.value }))}>{CURRENCIES.map(c => <option key={c} value={c}>{c}</option>)}</select></label>
              <label className="ui-field">采购单价<input value={lotDraft.unit_purchase_cost} onChange={e => setLotDraft(p => applyLotDraftPatch(p, { unit_purchase_cost: e.target.value }))} placeholder="如 12.50" /></label>
              <label className="ui-field">单件运费<input value={lotDraft.unit_freight_cost} onChange={e => setLotDraft(p => applyLotDraftPatch(p, { unit_freight_cost: e.target.value }))} placeholder="留空表示未知" /></label>
              <label className="ui-field">单件关税<input value={lotDraft.unit_duty_cost} onChange={e => setLotDraft(p => applyLotDraftPatch(p, { unit_duty_cost: e.target.value }))} placeholder="留空表示未知" /></label>
              <label className="ui-field">单件贴标/预处理<input value={lotDraft.unit_prep_cost} onChange={e => setLotDraft(p => applyLotDraftPatch(p, { unit_prep_cost: e.target.value }))} placeholder="留空表示未知" /></label>
              <label className="ui-field">入库日期（YYYY-MM-DD，必填）<input type="date" required value={lotDraft.received_at} onChange={e => setLotDraft(p => applyLotDraftPatch(p, { received_at: e.target.value }))} /></label>
            </div>
          ) : (
            <div className="r-cost-fields">
              <label className="ui-field">来源批次 ID（必填）<input required value={shipDraft.source_lot_id} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { source_lot_id: e.target.value }))} /></label>
              <label className="ui-field">标准 SKU（必填）<input required value={shipDraft.canonical_sku} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { canonical_sku: e.target.value }))} /></label>
              <label className="ui-field">目的仓代码（必填）<input required value={shipDraft.dest_warehouse_code} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { dest_warehouse_code: e.target.value }))} placeholder="如 FBA-ONT8" /></label>
              <label className="ui-field">目的仓类型<select aria-label="头程目的仓类型" value={shipDraft.dest_warehouse_type} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { dest_warehouse_type: e.target.value }))}>{WAREHOUSE_TYPES.map(([id, lbl]) => <option key={id} value={id}>{lbl}</option>)}</select></label>
              <label className="ui-field">目的市场<select aria-label="头程目的市场" value={shipDraft.dest_market_id} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { dest_market_id: e.target.value }))}>{DEST_MARKETS.map(([id, lbl]) => <option key={id} value={id}>{lbl}</option>)}</select></label>
              <label className="ui-field">拆分数量（必填）<input required value={shipDraft.qty_shipped} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { qty_shipped: e.target.value }))} placeholder="正整数" /></label>
              <label className="ui-field">币种<select aria-label="头程币种" value={shipDraft.cost_currency} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { cost_currency: e.target.value }))}>{CURRENCIES.map(c => <option key={c} value={c}>{c}</option>)}</select></label>
              <label className="ui-field">头程总运费<input value={shipDraft.freight_total} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { freight_total: e.target.value }))} placeholder="如 180.00" /></label>
              <label className="ui-field">头程总关税<input value={shipDraft.duty_total} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { duty_total: e.target.value }))} placeholder="如 45.00" /></label>
              <label className="ui-field">预计在途（天）<input value={shipDraft.transit_days_est} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { transit_days_est: e.target.value }))} placeholder="正整数" /></label>
              <label className="ui-field">状态<select aria-label="头程状态" value={shipDraft.status} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { status: e.target.value }))}><option value="planned">planned</option><option value="in_transit">in_transit</option><option value="received">received（签收入库）</option><option value="cancelled">cancelled（退回库存）</option></select></label>
              <label className="ui-field">实收日期（签收必填）<input type="date" value={shipDraft.received_at} onChange={e => setShipDraft(s => applyShipmentDraftPatch(s, { received_at: e.target.value }))} /></label>
            </div>
          )}
          <ErrorNotice>{draftErr}</ErrorNotice>
          <div className="r-form-actions">
            <Button type="submit" primary disabled={busy}>预检并确认提交</Button>
            <Button disabled={busy} onClick={() => { if (editorTab === 'lot') setLotDraft(emptyLotDraft()); else setShipDraft(emptyShipmentDraft()); setDraftErr(''); }}>重置草稿</Button>
          </div>
        </form>
      </Panel>

      {frozen && (
        <Dialog title="确认写入多仓批次与头程台账" close={closeConfirm}>
          <form onSubmit={e => void submitConfirm(e)}>
            <div className="r-tags">
              <Badge tone="blue">{frozen.kind === 'lot' ? '多仓库存批次' : `头程拆单 · ${frozen.draft.status}`}</Badge>
              <Badge tone="gray">{frozen.draft.canonical_sku.trim()}</Badge>
            </div>
            <ErrorNotice>{dialogErr}</ErrorNotice>
            <dl className="r-breakdown">
              {frozen.kind === 'lot' ? (
                <>
                  <div><dt>仓位 / 市场</dt><dd>{frozen.draft.warehouse_code.trim()} ({frozen.draft.warehouse_type}) · {frozen.draft.market_id}</dd></div>
                  <div><dt>数量 / 入库日</dt><dd>{frozen.draft.qty_received.trim()} 件 · {frozen.draft.received_at.trim()}</dd></div>
                  <div><dt>采购单价</dt><dd>{frozen.draft.unit_purchase_cost.trim() ? `${frozen.draft.unit_purchase_cost.trim()} ${frozen.draft.cost_currency}` : '未填（不伪造 0）'}</dd></div>
                </>
              ) : (
                <>
                  <div><dt>来源 → 目的仓</dt><dd>{frozen.draft.source_lot_id.trim().slice(0, 14)} → {frozen.draft.dest_warehouse_code.trim()} ({frozen.draft.dest_market_id})</dd></div>
                  <div><dt>数量 / 状态</dt><dd>{frozen.draft.qty_shipped.trim()} 件 · {frozen.draft.status}</dd></div>
                  {frozen.draft.received_at.trim() && <div><dt>实收日期</dt><dd>{frozen.draft.received_at.trim()}</dd></div>}
                </>
              )}
              {frozen.draft.expected_record_sha256 && <div><dt>基线 SHA-256</dt><dd><code>{frozen.draft.expected_record_sha256.slice(0, 16)}…</code></dd></div>}
            </dl>
            <label className="r-alert-confirm">
              <input type="checkbox" required checked={confirmed} disabled={busy} onChange={e => setConfirmed(e.target.checked)} />
              <span>我已核对以上冻结数量、币种与日期，确认原子写入本机多仓台账（不发起外部物流或平台写入）。</span>
            </label>
            <div className="r-form-actions">
              <Button type="submit" primary disabled={busy || !confirmed}>{busy ? '写入中…' : '确认原子写入'}</Button>
              <Button disabled={busy} onClick={closeConfirm}>取消</Button>
            </div>
          </form>
        </Dialog>
      )}
    </div>
  );
}
