import { useCallback, useEffect, useRef, useState, type ChangeEvent, type FormEvent } from 'react';
import { api, errorMessage, errorText, newKey } from './api';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

export interface MarketProfile {
  market_id: string;
  platform: string;
  region: string;
  countries?: string[];
  name?: string;
  label?: string;
  currency: string;
  currencies?: string[];
  priority_tier: string;
  priority_rank?: number;
  recommended_now?: boolean;
  fulfillment_modes?: string[];
  tax_model?: string;
  compliance_highlights?: string[];
  settlement_notes?: string;
  evidence_tag?: string;
}

export interface MarketAdapterInfo {
  id: string;
  label?: string;
  regions?: string[];
  markets?: string[];
  hosts?: string[];
  readonly_endpoints?: { method: string; path: string }[];
  auth_requirements?: string[];
  export_formats?: string[];
  writes_enabled?: boolean;
}

export interface ComplianceGateItem {
  code?: string;
  label?: string;
  status?: string;
  tag?: string;
  requirement?: string;
  condition?: string;
}

export interface ComplianceWarningItem {
  code?: string;
  severity?: string;
  tag?: string;
  message?: string;
}

export interface ComplianceCheckResult {
  status: 'READY' | 'HOLD' | 'STOP' | string;
  market_id?: string;
  missing_certifications?: string[];
  blocking_reasons?: string[];
  mandatory_gates?: (string | ComplianceGateItem)[];
  conditional_gates?: (string | ComplianceGateItem)[];
  risk_warnings?: (string | ComplianceWarningItem)[];
  assumptions?: string[];
}

export interface UnitEconomicsForm {
  market_id: string;
  currency: string;
  gross_price: string;
  cogs: string;
  cogs_currency: string;
  fx_rate: string;
  fx_direction: '' | 'target_per_cogs' | 'cogs_per_target';
  referral_fee_rate: string;
  fulfillment_fee: string;
  storage_fee: string;
  tax_rate: string;
  vat_rate: string;
  iva_rate: string;
  isr_withholding_rate: string;
  import_duty_rate: string;
  icms_rate: string;
  import_duty_credit: string;
  ad_rate: string;
  affiliate_commission_rate: string;
  return_rate: string;
  return_loss_per_return: string;
}

export interface UnitEconomicsResult {
  status: 'CALCULATED' | 'HOLD' | string;
  currency?: string | null;
  gross_price?: string | null;
  referral_fee?: string | null;
  fulfillment_fee?: string | null;
  storage_fee?: string | null;
  tax_or_withholding?: string | null;
  affiliate_or_ad_fee?: string | null;
  return_reserve?: string | null;
  cogs_converted?: string | null;
  net_contribution?: string | null;
  contribution_margin_pct?: string | null;
  break_even_price?: string | null;
  missing_fields?: string[];
  field_tags?: Record<string, string>;
  assumptions?: string[];
  warnings?: (string | ComplianceWarningItem)[];
}

export interface ExportPreviewLine {
  entry_id?: string;
  order_id?: string | null;
  sku?: string | null;
  category?: string | null;
  currency?: string | null;
  amount?: string | null;
  description?: string | null;
}

export interface ExportPreviewResult {
  platform?: string;
  market?: string;
  format?: string;
  row_count: number;
  skipped_rows: number;
  line_count: number;
  formula_cells_sanitized: number;
  content_sha256: string;
  read_only: boolean;
  persisted: boolean;
  external_execution_allowed: boolean;
  totals: { currency: string; category: string; amount: string; line_count?: number }[];
  lines: ExportPreviewLine[];
  warnings: string[];
}

export interface ExportImportReceipt {
  import_id: string;
  platform: string;
  market: string;
  store_ref: string;
  format?: string;
  synthetic?: boolean;
  content_sha256: string;
  line_count: number;
  currencies: string[];
  totals?: Record<string, Record<string, string>>;
  settlement_batch_id: string;
  actor?: string;
  imported_at?: string;
  reused?: boolean;
  already_imported?: boolean;
  dedup_reason?: string | null;
}

export interface ExportPreviewSnapshot {
  platform: string;
  market: string;
  format: string;
  content: string;
  content_sha256: string;
}

export type MarketRegionGroup = 'all' | 'ozon' | 'amazon' | 'tiktok' | 'mercado';

export const MARKET_REGION_GROUPS: readonly { id: MarketRegionGroup; label: string }[] = [
  { id: 'all', label: '全部活跃市场' },
  { id: 'ozon', label: 'Tier 1 · Ozon' },
  { id: 'amazon', label: 'Tier 2 · Amazon' },
  { id: 'tiktok', label: 'Tier 2 · TikTok Shop' },
  { id: 'mercado', label: 'Tier 2 · 美客多 LATAM' },
];

export const EXPORT_PLATFORMS: readonly { id: string; label: string; markets: readonly string[] }[] = [
  { id: 'amazon', label: 'Amazon Settlement (TSV/CSV)', markets: ['US', 'CA', 'MX', 'DE', 'UK', 'FR', 'IT', 'ES', 'AE', 'SA'] },
  { id: 'tiktok', label: 'TikTok Shop Statement (CSV/JSON)', markets: ['US', 'UK', 'DE', 'FR', 'IT', 'ES', 'IE', 'SA', 'AE'] },
  { id: 'mercado', label: 'Mercado Libre Billing (CSV/JSON)', markets: ['MX', 'BR', 'CL', 'CO'] },
];

export const MAX_EXPORT_BYTES = 5 * 1024 * 1024;

const TIER_RANK: Record<string, number> = {
  tier_1_active: 1,
  tier_2_core_global: 2,
  tier_2_core: 2,
  deferred_tier_4: 99,
};

const PLATFORM_LABELS: Record<string, string> = {
  ozon: 'Ozon',
  amazon: 'Amazon',
  tiktok: 'TikTok Shop',
  mercado: 'Mercado Libre',
  sea_multi: 'SEA 暂缓',
};

const TIER_LABELS: Record<string, string> = {
  tier_1_active: 'Tier 1 · 活跃主力',
  tier_2_core_global: 'Tier 2 · 全球核心拓展',
  tier_2_core: 'Tier 2 · 全球核心拓展',
  deferred_tier_4: 'Tier 4 · 暂缓评估',
};

export function isToolUnavailableError(error: unknown): boolean {
  const msg = errorMessage(error);
  return msg === 'unknown_tool' || msg.includes('unknown_tool');
}

export function isDeferredMarket(market: Pick<MarketProfile, 'priority_tier' | 'recommended_now'>): boolean {
  return market.priority_tier === 'deferred_tier_4' || market.recommended_now === false;
}

export function filterMarkets(
  markets: readonly MarketProfile[],
  group: MarketRegionGroup,
  showDeferred: boolean,
): MarketProfile[] {
  return markets
    .filter(item => {
      if (!showDeferred && isDeferredMarket(item)) return false;
      if (group === 'all') return true;
      return item.platform.toLowerCase() === group;
    })
    .slice()
    .sort((a, b) => {
      const rankA = typeof a.priority_rank === 'number' ? a.priority_rank : (TIER_RANK[a.priority_tier] ?? 50);
      const rankB = typeof b.priority_rank === 'number' ? b.priority_rank : (TIER_RANK[b.priority_tier] ?? 50);
      return rankA - rankB || a.market_id.localeCompare(b.market_id);
    });
}

export function complianceTone(status: string | undefined): string {
  if (status === 'READY' || status === 'CALCULATED') return 'success';
  if (status === 'STOP') return 'danger';
  if (status === 'HOLD') return 'warning';
  return 'gray';
}

export function formatExactDecimal(value: string | number | null | undefined, currency?: string | null): string {
  if (value === null || value === undefined || value === '') return '未提供（未知）';
  const text = String(value).trim();
  if (!text) return '未提供（未知）';
  return currency ? `${text} ${currency}` : text;
}

export type MarketTaxModel = 'standard_tax' | 'eu_vat' | 'me_vat' | 'mx_rfc_iva_isr' | 'br_remessa_icms';

const FALLBACK_TAX_MODELS: Record<string, MarketTaxModel> = {
  amazon_eu: 'eu_vat',
  tiktok_eu: 'eu_vat',
  amazon_me: 'me_vat',
  tiktok_me: 'me_vat',
  mercado_mx: 'mx_rfc_iva_isr',
  mercado_br: 'br_remessa_icms',
};

export function taxModelForMarket(marketId: string, markets?: readonly MarketProfile[]): MarketTaxModel {
  const hit = markets?.find(m => m.market_id === marketId)?.tax_model;
  if (hit === 'eu_vat' || hit === 'me_vat' || hit === 'mx_rfc_iva_isr' || hit === 'br_remessa_icms' || hit === 'standard_tax') return hit;
  return FALLBACK_TAX_MODELS[marketId.trim()] || 'standard_tax';
}

export function buildEconomicsPayload(form: UnitEconomicsForm, taxModel?: MarketTaxModel): Record<string, string> {
  const out: Record<string, string> = {};
  const model = taxModel || taxModelForMarket(form.market_id);
  const taxKeys: (keyof UnitEconomicsForm)[] = model === 'eu_vat' || model === 'me_vat'
    ? ['vat_rate']
    : model === 'mx_rfc_iva_isr'
      ? ['iva_rate', 'isr_withholding_rate']
      : model === 'br_remessa_icms'
        ? ['import_duty_rate', 'icms_rate', 'import_duty_credit']
        : ['tax_rate'];
  const keys: (keyof UnitEconomicsForm)[] = [
    'market_id',
    'currency',
    'gross_price',
    'cogs',
    'cogs_currency',
    'fx_rate',
    'referral_fee_rate',
    'fulfillment_fee',
    'storage_fee',
    ...taxKeys,
    'ad_rate',
    'affiliate_commission_rate',
    'return_rate',
    'return_loss_per_return',
  ];
  for (const key of keys) {
    const trimmed = form[key].trim();
    if (trimmed) out[key] = trimmed;
  }
  if (out.fx_rate && form.fx_direction.trim()) out.fx_direction = form.fx_direction.trim();
  return out;
}

export function parseMarketList(raw: unknown): MarketProfile[] {
  if (!raw || typeof raw !== 'object') return [];
  const obj = raw as Record<string, unknown>;
  const list = Array.isArray(obj.markets) ? obj.markets : [];
  return list
    .filter((row): row is Record<string, unknown> => !!row && typeof row === 'object')
    .map(row => ({
      market_id: String(row.market_id ?? ''),
      platform: String(row.platform ?? ''),
      region: String(row.region ?? ''),
      countries: Array.isArray(row.countries) ? row.countries.map(String) : [],
      name: typeof row.name === 'string' ? row.name : undefined,
      label: typeof row.label === 'string' ? row.label : undefined,
      currency: String(row.default_currency ?? row.currency ?? ''),
      currencies: Array.isArray(row.currencies) ? row.currencies.map(String) : [],
      priority_tier: String(row.priority_tier ?? 'tier_2_core_global'),
      priority_rank: typeof row.priority_rank === 'number' ? row.priority_rank : undefined,
      recommended_now: typeof row.recommended_now === 'boolean' ? row.recommended_now : undefined,
      fulfillment_modes: Array.isArray(row.fulfillment_modes) ? row.fulfillment_modes.map(String) : [],
      tax_model: typeof row.tax_model === 'string' ? row.tax_model : undefined,
      compliance_highlights: Array.isArray(row.compliance_highlights) ? row.compliance_highlights.map(String) : [],
      settlement_notes: typeof row.settlement_notes === 'string' ? row.settlement_notes : undefined,
      evidence_tag: typeof row.evidence_tag === 'string' ? row.evidence_tag : undefined,
    }))
    .filter(item => !!item.market_id);
}

export function parseAdapterList(raw: unknown): MarketAdapterInfo[] {
  if (!raw || typeof raw !== 'object') return [];
  const obj = raw as Record<string, unknown>;
  const list = Array.isArray(obj.adapters) ? obj.adapters : [];
  return list
    .filter((row): row is Record<string, unknown> => !!row && typeof row === 'object')
    .map(row => ({
      id: String(row.id ?? row.platform ?? ''),
      label: typeof row.label === 'string' ? row.label : undefined,
      regions: Array.isArray(row.regions) ? row.regions.map(String) : [],
      markets: Array.isArray(row.markets) ? row.markets.map(String) : [],
      hosts: Array.isArray(row.hosts) ? row.hosts.map(String) : [],
      readonly_endpoints: Array.isArray(row.readonly_endpoints)
        ? row.readonly_endpoints
            .filter((e): e is Record<string, unknown> => !!e && typeof e === 'object')
            .map(e => ({ method: String(e.method ?? 'GET'), path: String(e.path ?? '') }))
        : [],
      auth_requirements: Array.isArray(row.auth_requirements) ? row.auth_requirements.map(String) : [],
      export_formats: Array.isArray(row.export_formats) ? row.export_formats.map(String) : [],
      writes_enabled: row.writes_enabled === true,
    }))
    .filter(item => !!item.id);
}

export function normalizeExportPreview(raw: unknown): ExportPreviewResult {
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const totals: { currency: string; category: string; amount: string; line_count?: number }[] = [];
  if (Array.isArray(obj.totals_by_currency_category)) {
    for (const row of obj.totals_by_currency_category) {
      if (!row || typeof row !== 'object') continue;
      const r = row as Record<string, unknown>;
      totals.push({
        currency: String(r.currency ?? '未知'),
        category: String(r.category ?? '未分类'),
        amount: formatExactDecimal(r.amount as string | number | null | undefined),
        line_count: typeof r.line_count === 'number' ? r.line_count : undefined,
      });
    }
  } else if (obj.totals && typeof obj.totals === 'object' && !Array.isArray(obj.totals)) {
    for (const [currency, cats] of Object.entries(obj.totals as Record<string, unknown>)) {
      if (cats && typeof cats === 'object') {
        for (const [category, amount] of Object.entries(cats as Record<string, unknown>)) {
          totals.push({ currency, category, amount: formatExactDecimal(amount as string | number | null | undefined) });
        }
      }
    }
  }
  const rawLines = Array.isArray(obj.settlement_lines) ? obj.settlement_lines : [];
  const lines: ExportPreviewLine[] = rawLines.slice(0, 20).map(item => {
    const r = item && typeof item === 'object' ? (item as Record<string, unknown>) : {};
    return {
      entry_id: typeof r.entry_id === 'string' ? r.entry_id : undefined,
      order_id: r.order_id != null ? String(r.order_id) : null,
      sku: r.sku != null ? String(r.sku) : null,
      category: r.category != null ? String(r.category) : null,
      currency: r.currency != null ? String(r.currency) : null,
      amount: r.amount != null ? String(r.amount) : null,
      description: r.description != null ? String(r.description) : null,
    };
  });
  return {
    platform: typeof obj.platform === 'string' ? obj.platform : undefined,
    market: typeof obj.market === 'string' ? obj.market : undefined,
    format: typeof obj.format === 'string' ? obj.format : undefined,
    row_count: typeof obj.row_count === 'number' ? obj.row_count : rawLines.length,
    skipped_rows: typeof obj.skipped_rows === 'number' ? obj.skipped_rows : 0,
    line_count: typeof obj.line_count === 'number' ? obj.line_count : rawLines.length,
    formula_cells_sanitized: typeof obj.formula_cells_sanitized === 'number' ? obj.formula_cells_sanitized : 0,
    content_sha256: typeof obj.content_sha256 === 'string' ? obj.content_sha256 : '',
    read_only: obj.read_only !== false,
    persisted: obj.persisted === true,
    external_execution_allowed: obj.external_execution_allowed === true,
    totals,
    lines,
    warnings: Array.isArray(obj.warnings) ? obj.warnings.map(String) : [],
  };
}

const SHA256_RE = /^[0-9a-f]{64}$/;
const ISO_DATE_PREFIX_RE = /^\d{4}-\d{2}-\d{2}/;

export function buildExportImportRequest(input: {
  platform: string;
  market: string;
  content: string;
  format?: string;
  storeRef: string;
  expectedContentSha256: string;
  confirmed: boolean;
  idempotencyKey: string;
  occurredAtFallback?: string;
  actor?: string;
  synthetic?: boolean;
}): Record<string, unknown> {
  if (input.confirmed !== true) throw Error('confirmation_required');
  const store_ref = input.storeRef.trim();
  if (!store_ref || store_ref.length > 100) throw Error('invalid_store_ref');
  const expected_content_sha256 = input.expectedContentSha256.trim().toLowerCase();
  if (!SHA256_RE.test(expected_content_sha256)) throw Error('invalid_expected_content_sha256');
  const idempotency_key = input.idempotencyKey.trim();
  if (!idempotency_key || idempotency_key.length > 160) throw Error('invalid_idempotency_key');
  if (!input.content) throw Error('empty_export_content');
  const out: Record<string, unknown> = {
    platform: input.platform.trim(),
    market: input.market.trim().toUpperCase(),
    content: input.content,
    store_ref,
    expected_content_sha256,
    confirmed: true,
    idempotency_key,
    ...(input.format ? { format: input.format } : {}),
    ...(input.synthetic ? { synthetic: true } : {}),
  };
  const fallback = (input.occurredAtFallback || '').trim();
  if (fallback) {
    if (fallback.length < 10 || fallback.length > 40 || !ISO_DATE_PREFIX_RE.test(fallback)) throw Error('invalid_occurred_at_fallback');
    out.occurred_at_fallback = fallback;
  }
  const actor = (input.actor || '').trim();
  if (actor) out.actor = actor.slice(0, 80);
  return out;
}

export function parseExportHistory(raw: unknown): ExportImportReceipt[] {
  if (!raw || typeof raw !== 'object') return [];
  const obj = raw as Record<string, unknown>;
  const rows = Array.isArray(obj.imports) ? obj.imports : [];
  return rows
    .filter((row): row is Record<string, unknown> => !!row && typeof row === 'object')
    .map(row => ({
      import_id: String(row.import_id ?? ''),
      platform: String(row.platform ?? ''),
      market: String(row.market ?? ''),
      store_ref: String(row.store_ref ?? ''),
      format: typeof row.format === 'string' ? row.format : undefined,
      synthetic: row.synthetic === true,
      content_sha256: String(row.content_sha256 ?? ''),
      line_count: typeof row.line_count === 'number' ? row.line_count : 0,
      currencies: Array.isArray(row.currencies) ? row.currencies.map(String) : [],
      totals: row.totals && typeof row.totals === 'object' ? (row.totals as Record<string, Record<string, string>>) : undefined,
      settlement_batch_id: String(row.settlement_batch_id ?? ''),
      actor: typeof row.actor === 'string' ? row.actor : undefined,
      imported_at: typeof row.imported_at === 'string' ? row.imported_at : undefined,
      reused: row.reused === true,
      already_imported: row.already_imported === true,
      dedup_reason: typeof row.dedup_reason === 'string' ? row.dedup_reason : null,
    }))
    .filter(item => !!item.import_id);
}

function defaultEconomicsForm(market?: MarketProfile): UnitEconomicsForm {
  return {
    market_id: market ? market.market_id : 'ozon_ru',
    currency: market?.currency || 'RUB',
    gross_price: '',
    cogs: '',
    cogs_currency: '',
    fx_rate: '',
    fx_direction: '',
    referral_fee_rate: '',
    fulfillment_fee: '',
    storage_fee: '',
    tax_rate: '',
    vat_rate: '',
    iva_rate: '',
    isr_withholding_rate: '',
    import_duty_rate: '',
    icms_rate: '',
    import_duty_credit: '',
    ad_rate: '',
    affiliate_commission_rate: '',
    return_rate: '',
    return_loss_per_return: '',
  };
}

function gateText(item: string | ComplianceGateItem): string {
  if (typeof item === 'string') return item;
  return [item.label || item.code, item.status, item.requirement || item.condition].filter(Boolean).join(' · ');
}

function warningText(item: string | ComplianceWarningItem): string {
  if (typeof item === 'string') return item;
  return [item.severity ? `[${item.severity}]` : '', item.message || item.code].filter(Boolean).join(' ');
}

export function GlobalMarketsPanel({ active = true, embedded = false }: { active?: boolean; embedded?: boolean }) {
  const [markets, setMarkets] = useState<MarketProfile[]>([]);
  const [adapters, setAdapters] = useState<MarketAdapterInfo[]>([]);
  const [group, setGroup] = useState<MarketRegionGroup>('all');
  const [showDeferred, setShowDeferred] = useState(false);
  const [loading, setLoading] = useState(false);
  const [marketsNotice, setMarketsNotice] = useState('');
  const [adaptersNotice, setAdaptersNotice] = useState('');
  const [error, setError] = useState('');

  const [compMarket, setCompMarket] = useState('ozon_ru');
  const [compCategory, setCompCategory] = useState('general');
  const [compFulfillment, setCompFulfillment] = useState('rFBS');
  const [compEntity, setCompEntity] = useState('');
  const [compCerts, setCompCerts] = useState('');
  const [compBusy, setCompBusy] = useState(false);
  const [compError, setCompError] = useState('');
  const [compResult, setCompResult] = useState<ComplianceCheckResult | null>(null);

  const [econForm, setEconForm] = useState<UnitEconomicsForm>(() => defaultEconomicsForm());
  const [econBusy, setEconBusy] = useState(false);
  const [econError, setEconError] = useState('');
  const [econResult, setEconResult] = useState<UnitEconomicsResult | null>(null);

  const [expPlatform, setExpPlatform] = useState('amazon');
  const [expMarket, setExpMarket] = useState('US');
  const [expFormat, setExpFormat] = useState('auto');
  const [expContent, setExpContent] = useState('');
  const [expBusy, setExpBusy] = useState(false);
  const [expError, setExpError] = useState('');
  const [expNotice, setExpNotice] = useState('');
  const [expResult, setExpResult] = useState<ExportPreviewResult | null>(null);
  const [previewSnap, setPreviewSnap] = useState<ExportPreviewSnapshot | null>(null);
  const [expHistory, setExpHistory] = useState<ExportImportReceipt[]>([]);
  const [historyBusy, setHistoryBusy] = useState(false);

  const [importOpen, setImportOpen] = useState(false);
  const [importStoreRef, setImportStoreRef] = useState('');
  const [importFallbackDate, setImportFallbackDate] = useState('');
  const [importActor, setImportActor] = useState('operator');
  const [importSynthetic, setImportSynthetic] = useState(false);
  const [importConfirmed, setImportConfirmed] = useState(false);
  const [importBusy, setImportBusy] = useState(false);
  const [importError, setImportError] = useState('');

  const loadRevRef = useRef(0);
  const compRevRef = useRef(0);
  const econRevRef = useRef(0);
  const expRevRef = useRef(0);
  const fileReadRevRef = useRef(0);
  const historyRevRef = useRef(0);
  const importDialogRevRef = useRef(0);
  const importBusyRef = useRef(false);
  const importReqRef = useRef<{ fp: string; key: string } | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  const loadOverview = useCallback(async () => {
    const rev = ++loadRevRef.current;
    setLoading(true);
    setError('');
    setMarketsNotice('');
    setAdaptersNotice('');
    try {
      const [marketRes, adapterRes] = await Promise.allSettled([
        api<unknown>('commerce_market_profiles_list', { include_deferred: true }),
        api<unknown>('commerce_marketplace_adapters_status', {}),
      ]);
      if (!mountedRef.current || rev !== loadRevRef.current) return;
      if (marketRes.status === 'fulfilled') {
        const parsed = parseMarketList(marketRes.value);
        setMarkets(parsed);
        if (parsed.length) {
          const first = parsed[0];
          setCompMarket(prev => (parsed.some(m => m.market_id === prev) ? prev : first.market_id));
          setCompFulfillment(prev => prev || first.fulfillment_modes?.[0] || '');
          setEconForm(prev => (parsed.some(m => m.market_id === prev.market_id) ? prev : { ...prev, market_id: first.market_id, currency: first.currency || prev.currency }));
        }
      } else if (isToolUnavailableError(marketRes.reason)) {
        setMarketsNotice('多地区市场档案工具尚未挂载（等待后端接入），本面板已就绪。');
      } else {
        setError(errorText(marketRes.reason));
      }
      if (adapterRes.status === 'fulfilled') {
        setAdapters(parseAdapterList(adapterRes.value));
      } else if (isToolUnavailableError(adapterRes.reason)) {
        setAdaptersNotice('多平台只读适配状态工具尚未挂载（等待后端接入）。');
      }
    } finally {
      if (mountedRef.current && rev === loadRevRef.current) setLoading(false);
    }
  }, []);

  const loadExportHistory = useCallback(async (preserveNotice = false) => {
    const rev = ++historyRevRef.current;
    setHistoryBusy(true);
    if (!preserveNotice) setExpNotice('');
    try {
      const raw = await api<unknown>('commerce_marketplace_export_history', { limit: 20 });
      if (mountedRef.current && rev === historyRevRef.current) setExpHistory(parseExportHistory(raw));
    } catch (e) {
      if (mountedRef.current && rev === historyRevRef.current && !isToolUnavailableError(e)) {
        setExpError(errorText(e));
      }
    } finally {
      if (mountedRef.current && rev === historyRevRef.current) setHistoryBusy(false);
    }
  }, []);

  useEffect(() => {
    if (active) {
      void loadOverview();
      void loadExportHistory(true);
    }
  }, [active, loadOverview, loadExportHistory]);

  const visibleMarkets = filterMarkets(markets, group, showDeferred);
  const deferredCount = markets.filter(isDeferredMarket).length;
  const selectedProfile = markets.find(m => m.market_id === compMarket);

  function selectMarket(profile: MarketProfile) {
    setCompMarket(profile.market_id);
    if (profile.fulfillment_modes?.length) setCompFulfillment(profile.fulfillment_modes[0]);
    setCompResult(null);
    setCompError('');
    setEconForm(prev => ({ ...prev, market_id: profile.market_id, currency: profile.currency || prev.currency }));
    setEconResult(null);
    setEconError('');
  }

  async function runCompliance(event: FormEvent) {
    event.preventDefault();
    if (compBusy) return;
    const rev = ++compRevRef.current;
    setCompBusy(true);
    setCompError('');
    try {
      const declared = compCerts.split(/[,，\n]/).map(s => s.trim()).filter(Boolean);
      const args: Record<string, unknown> = {
        market_id: compMarket,
        category: compCategory.trim() || 'general',
        fulfillment_mode: compFulfillment.trim(),
        declared_certs: declared,
        ...(compEntity.trim() ? { entity_type: compEntity.trim() } : {}),
      };
      const res = await api<ComplianceCheckResult>('commerce_market_compliance_check', args);
      if (mountedRef.current && rev === compRevRef.current) setCompResult(res);
    } catch (e) {
      if (mountedRef.current && rev === compRevRef.current) {
        setCompResult(null);
        setCompError(isToolUnavailableError(e) ? '合规预检工具尚未挂载，待后端接入后可用。' : errorText(e));
      }
    } finally {
      if (mountedRef.current && rev === compRevRef.current) setCompBusy(false);
    }
  }

  async function runEconomics(event: FormEvent) {
    event.preventDefault();
    if (econBusy) return;
    const rev = ++econRevRef.current;
    setEconBusy(true);
    setEconError('');
    try {
      const model = taxModelForMarket(econForm.market_id, markets);
      const res = await api<UnitEconomicsResult>('commerce_market_unit_economics', buildEconomicsPayload(econForm, model));
      if (mountedRef.current && rev === econRevRef.current) setEconResult(res);
    } catch (e) {
      if (mountedRef.current && rev === econRevRef.current) {
        setEconResult(null);
        setEconError(isToolUnavailableError(e) ? '多市场单位经济测算工具尚未挂载，待后端接入后可用。' : errorText(e));
      }
    } finally {
      if (mountedRef.current && rev === econRevRef.current) setEconBusy(false);
    }
  }

  function invalidateExportDraft() {
    expRevRef.current += 1;
    fileReadRevRef.current += 1;
    setExpBusy(false);
    setExpResult(null);
    setPreviewSnap(null);
  }

  function handleExportFile(event: ChangeEvent<HTMLInputElement>) {
    const input = event.target;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    if (file.size > MAX_EXPORT_BYTES) {
      setExpError('导出文件超过 5 MB 上限，请按结算周期拆分后再预览。');
      return;
    }
    invalidateExportDraft();
    const readRev = fileReadRevRef.current;
    const reader = new FileReader();
    reader.onload = () => {
      if (mountedRef.current && readRev === fileReadRevRef.current && typeof reader.result === 'string') {
        expRevRef.current += 1;
        setExpContent(reader.result);
        setExpResult(null);
        setPreviewSnap(null);
        setExpError('');
      }
    };
    reader.onerror = () => {
      if (mountedRef.current && readRev === fileReadRevRef.current) setExpError('本地文件读取失败，请重新选择或直接粘贴内容。');
    };
    reader.readAsText(file, 'utf-8');
  }

  async function runExportPreview(event: FormEvent) {
    event.preventDefault();
    if (expBusy) return;
    const body = expContent.trim();
    if (!body) {
      setExpError('请先粘贴或上传 Amazon / TikTok / Mercado Libre 结算导出内容。');
      return;
    }
    if (new TextEncoder().encode(body).length > MAX_EXPORT_BYTES) {
      setExpError('导出文本超过 5 MB 上限，请缩小范围后再预览。');
      return;
    }
    const rev = ++expRevRef.current;
    const reqPlatform = expPlatform;
    const reqMarket = expMarket;
    const reqFormat = expFormat;
    setExpBusy(true);
    setExpError('');
    setExpNotice('');
    try {
      const raw = await api<unknown>('commerce_marketplace_export_preview', {
        platform: reqPlatform,
        market: reqMarket,
        content: body,
        format: reqFormat,
        max_preview_lines: 20,
      });
      if (mountedRef.current && rev === expRevRef.current) {
        const normalized = normalizeExportPreview(raw);
        setExpResult(normalized);
        setPreviewSnap(
          normalized.content_sha256
            ? { platform: reqPlatform, market: reqMarket, format: reqFormat, content: body, content_sha256: normalized.content_sha256 }
            : null,
        );
      }
    } catch (e) {
      if (mountedRef.current && rev === expRevRef.current) {
        setExpResult(null);
        setPreviewSnap(null);
        setExpError(isToolUnavailableError(e) ? '结算导出预览工具尚未挂载，待后端接入后可用。' : errorText(e));
      }
    } finally {
      if (mountedRef.current && rev === expRevRef.current) setExpBusy(false);
    }
  }

  function openExportImport() {
    if (!previewSnap || !expResult || importBusy || importBusyRef.current) return;
    importDialogRevRef.current += 1;
    importReqRef.current = null;
    setImportStoreRef(`${previewSnap.platform}-${previewSnap.market.toLowerCase()}-main`);
    setImportFallbackDate('');
    setImportActor('operator');
    setImportSynthetic(false);
    setImportConfirmed(false);
    setImportError('');
    setImportBusy(false);
    setImportOpen(true);
  }

  function closeExportImport() {
    if (importBusy || importBusyRef.current) return;
    importDialogRevRef.current += 1;
    setImportOpen(false);
    setImportBusy(false);
    setImportError('');
  }

  async function submitExportImport(event: FormEvent) {
    event.preventDefault();
    if (!previewSnap || importBusy || importBusyRef.current || !importConfirmed) return;
    importBusyRef.current = true;
    const dialogRev = importDialogRevRef.current;
    setImportBusy(true);
    setImportError('');
    let receipt: ExportImportReceipt;
    try {
      const fp = JSON.stringify([
        previewSnap.platform,
        previewSnap.market,
        previewSnap.content_sha256,
        importStoreRef.trim(),
        importFallbackDate.trim(),
        importActor.trim(),
        importSynthetic,
      ]);
      if (importReqRef.current?.fp !== fp) importReqRef.current = { fp, key: newKey() };
      const payload = buildExportImportRequest({
        platform: previewSnap.platform,
        market: previewSnap.market,
        content: previewSnap.content,
        format: previewSnap.format,
        storeRef: importStoreRef,
        expectedContentSha256: previewSnap.content_sha256,
        confirmed: importConfirmed,
        idempotencyKey: importReqRef.current.key,
        occurredAtFallback: importFallbackDate,
        actor: importActor,
        synthetic: importSynthetic,
      });
      receipt = await api<ExportImportReceipt>('commerce_marketplace_export_import', payload);
      if (!mountedRef.current) return;
      if (dialogRev === importDialogRevRef.current) {
        importReqRef.current = null;
        setImportOpen(false);
      }
      setExpNotice(
        receipt.reused || receipt.already_imported
          ? `该结算导出已入账（幂等去重复用，批次 ${receipt.settlement_batch_id}），未重复记账。`
          : `已确认原子入账 ${receipt.line_count} 条结算明细到对账台账（批次 ${receipt.settlement_batch_id}）。`,
      );
    } catch (e) {
      if (mountedRef.current && dialogRev === importDialogRevRef.current) {
        const msg = errorMessage(e);
        setImportError(
          isToolUnavailableError(e)
            ? '结算确认入账接口尚未挂载，待后端接入后可用。'
            : msg === 'export_missing_occurred_at'
              ? '原导出缺少记账日期，请填写“缺省记账日期（YYYY-MM-DD）”后重试。'
              : msg === 'invalid_occurred_at_fallback'
                ? '缺省记账日期格式无效，请使用 YYYY-MM-DD。'
                : msg === 'content_sha256_mismatch'
                  ? '导出原文摘要已变化，请重新运行“只读解析预览”后再确认入账。'
                  : errorText(e),
        );
      }
      return;
    } finally {
      importBusyRef.current = false;
      if (mountedRef.current && dialogRev === importDialogRevRef.current) setImportBusy(false);
    }
    await loadExportHistory(true);
  }

  const missingCerts = compResult?.missing_certifications || [];
  const compWarnings = compResult?.risk_warnings || [];
  const activeExportMeta = EXPORT_PLATFORMS.find(p => p.id === expPlatform) || EXPORT_PLATFORMS[0];
  const econTaxModel = taxModelForMarket(econForm.market_id, markets);
  const crossCurrency = Boolean(econForm.cogs_currency.trim() && econForm.currency.trim() && econForm.cogs_currency.trim().toUpperCase() !== econForm.currency.trim().toUpperCase());

  return (
    <div className={embedded ? undefined : 'r-page'} data-ai-page="platforms" data-ai-section="global-markets">
      <Panel
        title="全球目标市场与只读适配"
        action={<Button disabled={loading} onClick={() => void loadOverview()}>{loading ? '读取中…' : '刷新市场档案'}</Button>}
      >
        <ErrorNotice>{error}</ErrorNotice>
        {marketsNotice && <p className="r-footnote" role="status">{marketsNotice}</p>}
        <div className="r-tabs" role="group" aria-label="目标市场区域筛选">
          {MARKET_REGION_GROUPS.map(item => (
            <Button key={item.id} aria-pressed={group === item.id} onClick={() => setGroup(item.id)}>
              {item.label}
            </Button>
          ))}
        </div>
        <div className="r-actions">
          <Button aria-expanded={showDeferred} onClick={() => setShowDeferred(v => !v)}>
            {showDeferred ? '收起 Tier 4 暂缓市场' : `展开 Tier 4 暂缓市场（东南亚${deferredCount ? ` · ${deferredCount}` : ''}）`}
          </Button>
        </div>
        {visibleMarkets.length ? (
          <ul className="r-operation-list">
            {visibleMarkets.map(m => {
              const deferred = isDeferredMarket(m);
              return (
                <li key={m.market_id}>
                  <div>
                    <strong>{m.label || m.name || m.market_id}</strong>
                    <div className="r-tags">
                      <Badge tone={deferred ? 'gray' : 'blue'}>{TIER_LABELS[m.priority_tier] || m.priority_tier}</Badge>
                      <Badge tone="gray">{PLATFORM_LABELS[m.platform] || m.platform} · {m.region} · {m.currency}</Badge>
                      {m.fulfillment_modes?.length ? <Badge tone="gray">{m.fulfillment_modes.join(' / ')}</Badge> : null}
                    </div>
                    {m.compliance_highlights?.length ? <p>{m.compliance_highlights.slice(0, 2).join('；')}</p> : null}
                    {m.settlement_notes && <p>{m.settlement_notes}</p>}
                  </div>
                  <div className="r-actions">
                    <Button primary={compMarket === m.market_id} onClick={() => selectMarket(m)}>
                      {compMarket === m.market_id ? '当前核对市场' : '选为核对市场'}
                    </Button>
                  </div>
                </li>
              );
            })}
          </ul>
        ) : (
          <Empty>{loading ? '正在读取多地区市场档案…' : '当前筛选下没有市场档案。'}</Empty>
        )}
        {adaptersNotice && <p className="r-footnote" role="status">{adaptersNotice}</p>}
        {adapters.length > 0 && (
          <div className="r-table-wrap" tabIndex={0} aria-label="只读平台适配白名单">
            <table>
              <thead>
                <tr><th>平台</th><th>状态</th><th>只读主机白名单</th><th>所需凭据字段</th></tr>
              </thead>
              <tbody>
                {adapters.map(a => (
                  <tr key={a.id}>
                    <td><strong>{a.label || PLATFORM_LABELS[a.id] || a.id}</strong></td>
                    <td><Badge tone="blue">{a.writes_enabled ? '受限' : '仅只读接口'}</Badge></td>
                    <td className="r-readable">{a.hosts?.join(', ') || '未声明'}</td>
                    <td className="r-readable">{a.auth_requirements?.join(', ') || '本地配置后读取'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <Panel title="合规准入预检" action={<Badge tone="blue">本地规则核对 · 不触发外发</Badge>}>
        <form onSubmit={e => void runCompliance(e)}>
          <div className="r-list-filters">
            <label className="ui-field">目标市场
              <select aria-label="合规目标市场" value={compMarket} onChange={e => {
                const nextId = e.target.value;
                setCompMarket(nextId);
                setCompResult(null);
                setCompError('');
                const hit = markets.find(m => m.market_id === nextId);
                if (hit?.fulfillment_modes?.length) setCompFulfillment(hit.fulfillment_modes[0]);
              }}>
                {(markets.length ? markets : [{ market_id: compMarket, label: compMarket, platform: '', region: '', currency: '', priority_tier: '' }]).map(m => (
                  <option key={m.market_id} value={m.market_id}>{m.label || m.name || m.market_id}</option>
                ))}
              </select>
            </label>
            <label className="ui-field">类目
              <input value={compCategory} onChange={e => setCompCategory(e.target.value)} placeholder="如 electronics / beauty / general" maxLength={80} />
            </label>
            <label className="ui-field">履约模式
              <select aria-label="合规履约模式" value={compFulfillment} onChange={e => setCompFulfillment(e.target.value)}>
                {(selectedProfile?.fulfillment_modes?.length ? selectedProfile.fulfillment_modes : ['OGL', 'rFBS', 'FBP', 'FBA', 'FBM', 'FBT', 'FULL', 'CBT']).map(mode => (
                  <option key={mode} value={mode}>{mode}</option>
                ))}
              </select>
            </label>
            <label className="ui-field">主体类型（可选）
              <select aria-label="经营主体类型" value={compEntity} onChange={e => setCompEntity(e.target.value)}>
                <option value="">未指定</option>
                <option value="cross_border">跨境主体</option>
                <option value="local_entity">本土主体</option>
                <option value="individual">个人主体</option>
              </select>
            </label>
          </div>
          <label className="ui-field">已具备认证/税务资质（逗号分隔，可选）
            <input value={compCerts} onChange={e => setCompCerts(e.target.value)} placeholder="如 EU_VAT, EPR_PACKAGING, GPSR_EU_RP, CE_UKCA, RFC, SABER" maxLength={400} />
          </label>
          <div className="r-form-actions">
            <Button type="submit" primary disabled={compBusy}>{compBusy ? '核对中…' : '运行合规预检'}</Button>
          </div>
        </form>
        <ErrorNotice>{compError}</ErrorNotice>
        {compResult && (
          <div className="r-stage" aria-label="合规预检结果">
            <header>
              <strong>预检结论</strong>
              <Badge tone={complianceTone(compResult.status)}>{compResult.status}</Badge>
            </header>
            {compResult.blocking_reasons?.length ? (
              <p className="r-readable"><strong>阻断原因：</strong>{compResult.blocking_reasons.join('；')}</p>
            ) : null}
            {missingCerts.length > 0 && (
              <p className="r-readable"><strong>缺失强制资质：</strong>{missingCerts.join('、')}</p>
            )}
            {compResult.mandatory_gates?.length ? (
              <ul className="r-operation-list">
                {compResult.mandatory_gates.map((g, idx) => <li key={idx}><div>{gateText(g)}</div></li>)}
              </ul>
            ) : null}
            {compResult.conditional_gates?.length ? (
              <p className="r-footnote">条件核验：{compResult.conditional_gates.map(gateText).join('；')}</p>
            ) : null}
            {compWarnings.length > 0 && (
              <p className="r-footnote">风险提示：{compWarnings.map(warningText).join('；')}</p>
            )}
          </div>
        )}
      </Panel>

      <Panel title="多市场单位经济测算" action={<Badge tone="blue">精确十进制 · 缺项保持未知</Badge>}>
        <form onSubmit={e => void runEconomics(e)}>
          <div className="r-cost-fields">
            <label className="ui-field">目标市场
              {markets.length > 0 ? (
                <select aria-label="测算目标市场" value={econForm.market_id} onChange={e => {
                  const nextId = e.target.value;
                  const hit = markets.find(m => m.market_id === nextId);
                  setEconForm(p => ({ ...p, market_id: nextId, currency: hit?.currency || p.currency }));
                  setEconResult(null);
                  setEconError('');
                }}>
                  {markets.map(m => <option key={m.market_id} value={m.market_id}>{m.label || m.name || m.market_id}</option>)}
                </select>
              ) : (
                <input value={econForm.market_id} onChange={e => setEconForm(p => ({ ...p, market_id: e.target.value }))} maxLength={40} />
              )}
            </label>
            <label className="ui-field">结算币种
              <input value={econForm.currency} onChange={e => setEconForm(p => ({ ...p, currency: e.target.value }))} placeholder="RUB / USD / EUR / MXN / BRL" maxLength={12} />
            </label>
            <label className="ui-field">售价（gross_price）
              <input inputMode="decimal" value={econForm.gross_price} onChange={e => setEconForm(p => ({ ...p, gross_price: e.target.value }))} placeholder="如 29.99" />
            </label>
            <label className="ui-field">商品成本（cogs）
              <input inputMode="decimal" value={econForm.cogs} onChange={e => setEconForm(p => ({ ...p, cogs: e.target.value }))} placeholder="如 8.50" />
            </label>
            <label className="ui-field">成本币种（可选）
              <input value={econForm.cogs_currency} onChange={e => setEconForm(p => ({ ...p, cogs_currency: e.target.value }))} placeholder="跨币种须同时填汇率" maxLength={12} />
            </label>
            <label className="ui-field">显式汇率 fx_rate（可选）
              <input inputMode="decimal" value={econForm.fx_rate} onChange={e => setEconForm(p => ({ ...p, fx_rate: e.target.value }))} placeholder="不填则不隐式换算" />
            </label>
            {crossCurrency && (
              <label className="ui-field">汇率方向（fx_direction）
                <select aria-label="跨币种汇率方向" value={econForm.fx_direction} onChange={e => setEconForm(p => ({ ...p, fx_direction: e.target.value as UnitEconomicsForm['fx_direction'] }))}>
                  <option value="">默认（1 成本币 = fx 结算币）</option>
                  <option value="target_per_cogs">target_per_cogs（1 成本币 = fx 结算币）</option>
                  <option value="cogs_per_target">cogs_per_target（1 结算币 = fx 成本币）</option>
                </select>
              </label>
            )}
            <label className="ui-field">平台佣金率（referral_fee_rate）
              <input inputMode="decimal" value={econForm.referral_fee_rate} onChange={e => setEconForm(p => ({ ...p, referral_fee_rate: e.target.value }))} placeholder="如 0.15（留空保持未知）" />
            </label>
            <label className="ui-field">履约费（fulfillment_fee）
              <input inputMode="decimal" value={econForm.fulfillment_fee} onChange={e => setEconForm(p => ({ ...p, fulfillment_fee: e.target.value }))} placeholder="如 5.20（留空保持未知）" />
            </label>
            <label className="ui-field">仓储费（storage_fee）
              <input inputMode="decimal" value={econForm.storage_fee} onChange={e => setEconForm(p => ({ ...p, storage_fee: e.target.value }))} placeholder="如 0.80（留空保持未知）" />
            </label>
            {econTaxModel === 'standard_tax' && (
              <label className="ui-field">税率/预扣率（tax_rate）
                <input inputMode="decimal" value={econForm.tax_rate} onChange={e => setEconForm(p => ({ ...p, tax_rate: e.target.value }))} placeholder="如 0.06" />
              </label>
            )}
            {(econTaxModel === 'eu_vat' || econTaxModel === 'me_vat') && (
              <label className="ui-field">增值税率（vat_rate）
                <input inputMode="decimal" value={econForm.vat_rate} onChange={e => setEconForm(p => ({ ...p, vat_rate: e.target.value }))} placeholder={econTaxModel === 'me_vat' ? '如 0.05 (UAE) / 0.15 (KSA)' : '如 0.19 (DE) / 0.20 (UK)'} />
              </label>
            )}
            {econTaxModel === 'mx_rfc_iva_isr' && (
              <>
                <label className="ui-field">墨西哥 IVA 税率（iva_rate）
                  <input inputMode="decimal" value={econForm.iva_rate} onChange={e => setEconForm(p => ({ ...p, iva_rate: e.target.value }))} placeholder="如 0.16" />
                </label>
                <label className="ui-field">墨西哥 ISR 预扣率（isr_withholding_rate）
                  <input inputMode="decimal" value={econForm.isr_withholding_rate} onChange={e => setEconForm(p => ({ ...p, isr_withholding_rate: e.target.value }))} placeholder="如 0.025（无 RFC 可达 0.20）" />
                </label>
              </>
            )}
            {econTaxModel === 'br_remessa_icms' && (
              <>
                <label className="ui-field">巴西进口关税率（import_duty_rate）
                  <input inputMode="decimal" value={econForm.import_duty_rate} onChange={e => setEconForm(p => ({ ...p, import_duty_rate: e.target.value }))} placeholder="如 0.20 (≤$50) / 0.60 (>$50)" />
                </label>
                <label className="ui-field">巴西州税 ICMS 价内率（icms_rate）
                  <input inputMode="decimal" value={econForm.icms_rate} onChange={e => setEconForm(p => ({ ...p, icms_rate: e.target.value }))} placeholder="如 0.17 或 0.20" />
                </label>
                <label className="ui-field">巴西关税抵扣额（import_duty_credit，可选）
                  <input inputMode="decimal" value={econForm.import_duty_credit} onChange={e => setEconForm(p => ({ ...p, import_duty_credit: e.target.value }))} placeholder="超 $50 档常见 $20 折算额" />
                </label>
              </>
            )}
            <label className="ui-field">广告费率（ad_rate）
              <input inputMode="decimal" value={econForm.ad_rate} onChange={e => setEconForm(p => ({ ...p, ad_rate: e.target.value }))} placeholder="如 0.10" />
            </label>
            <label className="ui-field">达人分佣率（affiliate_commission_rate）
              <input inputMode="decimal" value={econForm.affiliate_commission_rate} onChange={e => setEconForm(p => ({ ...p, affiliate_commission_rate: e.target.value }))} placeholder="如 0.15" />
            </label>
            <label className="ui-field">退货率（return_rate）
              <input inputMode="decimal" value={econForm.return_rate} onChange={e => setEconForm(p => ({ ...p, return_rate: e.target.value }))} placeholder="如 0.05" />
            </label>
            <label className="ui-field">单件退货净损（return_loss_per_return）
              <input inputMode="decimal" value={econForm.return_loss_per_return} onChange={e => setEconForm(p => ({ ...p, return_loss_per_return: e.target.value }))} placeholder="如 4.00" />
            </label>
          </div>
          <div className="r-form-actions">
            <Button type="submit" primary disabled={econBusy}>{econBusy ? '测算中…' : '测算单位经济模型'}</Button>
            <Button onClick={() => { setEconForm(defaultEconomicsForm(selectedProfile)); setEconResult(null); setEconError(''); }}>清空输入</Button>
          </div>
        </form>
        <ErrorNotice>{econError}</ErrorNotice>
        {econResult && (
          <div className="r-stage" aria-label="单位经济测算结果">
            <header>
              <strong>测算状态</strong>
              <Badge tone={complianceTone(econResult.status)}>{econResult.status}</Badge>
            </header>
            {econResult.missing_fields?.length ? (
              <p role="status" className="r-readable">待补充输入（未以 0 替代）：{econResult.missing_fields.join('、')}</p>
            ) : null}
            <dl className="r-breakdown">
              <div><dt>售价</dt><dd className="r-number">{formatExactDecimal(econResult.gross_price, econResult.currency)}</dd></div>
              <div><dt>平台佣金</dt><dd className="r-number">{formatExactDecimal(econResult.referral_fee, econResult.currency)}</dd></div>
              <div><dt>履约费</dt><dd className="r-number">{formatExactDecimal(econResult.fulfillment_fee, econResult.currency)}</dd></div>
              <div><dt>仓储费</dt><dd className="r-number">{formatExactDecimal(econResult.storage_fee, econResult.currency)}</dd></div>
              <div><dt>税费/预扣</dt><dd className="r-number">{formatExactDecimal(econResult.tax_or_withholding, econResult.currency)}</dd></div>
              <div><dt>达人/广告费</dt><dd className="r-number">{formatExactDecimal(econResult.affiliate_or_ad_fee, econResult.currency)}</dd></div>
              <div><dt>退货准备</dt><dd className="r-number">{formatExactDecimal(econResult.return_reserve, econResult.currency)}</dd></div>
              <div><dt>折算成本</dt><dd className="r-number">{formatExactDecimal(econResult.cogs_converted, econResult.currency)}</dd></div>
              <div className="r-total"><dt>净贡献毛利</dt><dd className="r-number">{formatExactDecimal(econResult.net_contribution, econResult.currency)}</dd></div>
              <div className="r-total"><dt>贡献毛利率</dt><dd className="r-number">{econResult.contribution_margin_pct != null ? `${econResult.contribution_margin_pct}%` : '未提供（未知）'}</dd></div>
              <div><dt>盈亏平衡售价</dt><dd className="r-number">{formatExactDecimal(econResult.break_even_price, econResult.currency)}</dd></div>
            </dl>
            {econResult.warnings?.length ? (
              <div className="alert" role="status">
                <strong>风险警示：</strong>{econResult.warnings.map(warningText).join('；')}
              </div>
            ) : null}
            {econResult.assumptions?.length ? (
              <p className="r-footnote">假设与依据：{econResult.assumptions.join('；')}</p>
            ) : null}
          </div>
        )}
      </Panel>

      <Panel title="多平台结算导出预览与确认入账" action={<Badge tone="blue">只读预览 · 确认后入账</Badge>}>
        <form onSubmit={e => void runExportPreview(e)}>
          <div className="r-list-filters">
            <label className="ui-field">平台
              <select aria-label="结算导出平台" value={expPlatform} onChange={e => {
                const next = e.target.value;
                setExpPlatform(next);
                setExpFormat('auto');
                invalidateExportDraft();
                const meta = EXPORT_PLATFORMS.find(p => p.id === next);
                if (meta && !meta.markets.includes(expMarket)) setExpMarket(meta.markets[0]);
              }}>
                {EXPORT_PLATFORMS.map(p => <option key={p.id} value={p.id}>{p.label}</option>)}
              </select>
            </label>
            <label className="ui-field">站点
              <select aria-label="结算导出站点" value={expMarket} onChange={e => { setExpMarket(e.target.value); invalidateExportDraft(); }}>
                {activeExportMeta.markets.map(m => <option key={m} value={m}>{m}</option>)}
              </select>
            </label>
            <label className="ui-field">格式
              <select aria-label="结算导出格式" value={expFormat} onChange={e => { setExpFormat(e.target.value); invalidateExportDraft(); }}>
                <option value="auto">自动识别</option>
                <option value="tsv">TSV</option>
                <option value="csv">CSV</option>
                <option value="json">JSON</option>
              </select>
            </label>
            <label className="ui-field">上传本地导出文件（≤5 MB）
              <input type="file" accept=".csv,.tsv,.json,.txt" onChange={handleExportFile} />
            </label>
          </div>
          <label className="ui-field">粘贴结算导出原文
            <textarea rows={4} value={expContent} onChange={e => { setExpContent(e.target.value); invalidateExportDraft(); }} placeholder="粘贴 Amazon TSV/CSV、TikTok Shop 或 Mercado Libre 结算报表片段（仅只读解析，确认弹窗后才写入本机账本）" />
          </label>
          <div className="r-form-actions">
            <Button type="submit" primary disabled={expBusy}>{expBusy ? '解析中…' : '只读解析预览'}</Button>
            <Button onClick={() => { setExpContent(''); invalidateExportDraft(); setExpError(''); setExpNotice(''); }}>清空</Button>
          </div>
        </form>
        <ErrorNotice>{expError}</ErrorNotice>
        {expNotice && <p className="r-feedback" role="status">{expNotice}</p>}
        {expResult && (
          <div className="r-stage" aria-label="结算导出解析结果">
            <div className="r-scope-line">
              <Badge tone="blue">只读预览 · 未入账</Badge>
              <span>原始行：{expResult.row_count}</span>
              <span>明细行：{expResult.line_count}</span>
              <span>跳过：{expResult.skipped_rows}</span>
              {expResult.formula_cells_sanitized > 0 && <span>已净化公式单元：{expResult.formula_cells_sanitized}</span>}
              {expResult.content_sha256 && <span>SHA-256：{expResult.content_sha256.slice(0, 12)}</span>}
              <Button primary disabled={!previewSnap || expResult.line_count === 0} onClick={openExportImport}>确认入账到对账台账</Button>
            </div>
            {expResult.totals.length > 0 && (
              <div className="r-table-wrap" tabIndex={0} aria-label="结算分类汇总">
                <table>
                  <thead><tr><th>币种</th><th>科目</th><th>精确合计</th></tr></thead>
                  <tbody>
                    {expResult.totals.map((t, i) => (
                      <tr key={`${t.currency}-${t.category}-${i}`}><td>{t.currency}</td><td>{t.category}</td><td className="r-number">{t.amount}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {expResult.lines.length > 0 && (
              <div className="r-table-wrap" tabIndex={0} aria-label="结算明细预览">
                <table>
                  <thead><tr><th>订单号</th><th>SKU</th><th>类别</th><th>金额</th><th>说明</th></tr></thead>
                  <tbody>
                    {expResult.lines.map((line, i) => (
                      <tr key={line.entry_id || i}>
                        <td>{line.order_id || '—'}</td>
                        <td>{line.sku || '—'}</td>
                        <td>{line.category || '—'}</td>
                        <td className="r-number">{formatExactDecimal(line.amount, line.currency)}</td>
                        <td className="r-readable">{line.description || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {expResult.warnings.length > 0 && <p className="r-footnote">提示：{expResult.warnings.join('；')}</p>}
          </div>
        )}

        <div className="r-stage" aria-label="已确认入账结算批次历史">
          <header>
            <strong>已入账结算批次历史</strong>
            <Button disabled={historyBusy} onClick={() => void loadExportHistory()}>{historyBusy ? '读取中…' : '刷新入账历史'}</Button>
          </header>
          {expHistory.length > 0 ? (
            <div className="r-table-wrap" tabIndex={0} aria-label="多平台结算入账记录表">
              <table>
                <thead><tr><th>平台 / 站点</th><th>店铺标识</th><th>明细数 / 币种</th><th>对账批次</th><th>SHA-256</th></tr></thead>
                <tbody>
                  {expHistory.map(row => (
                    <tr key={row.import_id}>
                      <td>{row.platform} · {row.market}{row.synthetic ? '（示例）' : ''}</td>
                      <td>{row.store_ref}</td>
                      <td>{row.line_count} 条 · {row.currencies.join('/') || '—'}</td>
                      <td>{row.settlement_batch_id}</td>
                      <td><code>{row.content_sha256.slice(0, 12)}</code></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty>{historyBusy ? '正在读取已入账结算批次…' : '暂无已确认导入的多平台结算批次。'}</Empty>
          )}
        </div>
      </Panel>

      {importOpen && previewSnap && expResult && (
        <Dialog title="确认入账到对账台账" close={closeExportImport}>
          <form onSubmit={e => void submitExportImport(e)}>
            <div className="r-tags">
              <Badge tone="blue">{previewSnap.platform} · {previewSnap.market}</Badge>
              <Badge tone="gray">SHA-256 {previewSnap.content_sha256.slice(0, 12)}</Badge>
              <Badge tone="gray">{expResult.line_count} 条明细</Badge>
            </div>
            <ErrorNotice>{importError}</ErrorNotice>
            <div className="r-cost-fields">
              <label className="ui-field">归属店铺引用（store_ref）
                <input required maxLength={100} value={importStoreRef} disabled={importBusy} onChange={e => setImportStoreRef(e.target.value)} placeholder="如 amazon-us-main" />
              </label>
              <label className="ui-field">缺省记账日期（YYYY-MM-DD，原表缺日期时使用）
                <input type="date" value={importFallbackDate} disabled={importBusy} onChange={e => setImportFallbackDate(e.target.value)} />
              </label>
              <label className="ui-field">确认操作人（actor）
                <input maxLength={80} value={importActor} disabled={importBusy} onChange={e => setImportActor(e.target.value)} placeholder="operator" />
              </label>
            </div>
            <label className="r-alert-confirm">
              <input type="checkbox" checked={importSynthetic} disabled={importBusy} onChange={e => setImportSynthetic(e.target.checked)} />
              <span>标记为合成/示例对账批次（synthetic=true，与真实账本隔离）</span>
            </label>
            <label className="r-alert-confirm">
              <input type="checkbox" required checked={importConfirmed} disabled={importBusy} onChange={e => setImportConfirmed(e.target.checked)} />
              <span>我已核对预览明细与 SHA-256 摘要，明确确认原子入账到本机对账账本；同内容幂等防重，不发起任何外部平台操作。</span>
            </label>
            <div className="r-form-actions">
              <Button type="submit" primary disabled={importBusy || !importConfirmed || !importStoreRef.trim()}>
                {importBusy ? '原子入账中…' : '确认原子入账'}
              </Button>
              <Button disabled={importBusy} onClick={closeExportImport}>取消</Button>
            </div>
          </form>
        </Dialog>
      )}
    </div>
  );
}
