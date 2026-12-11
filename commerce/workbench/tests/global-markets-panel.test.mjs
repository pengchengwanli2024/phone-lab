import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

const src = await readFile(new URL('../src/global-markets-panel.tsx', import.meta.url), 'utf8');

async function loadPureExports() {
  const stripped = src
    .split('\n')
    .filter(line => !line.startsWith('import '))
    .join('\n');
  const { code } = await transform(stripped, { loader: 'tsx', format: 'cjs', target: 'es2022' });
  const mod = { exports: {} };
  const ctx = vm.createContext({
    exports: mod.exports,
    module: mod,
    React: { createElement() { return null; }, Fragment: Symbol('Fragment') },
    useCallback: fn => fn,
    useEffect() {},
    useRef: v => ({ current: v }),
    useState: init => [typeof init === 'function' ? init() : init, () => {}],
    api: async () => ({}),
    errorMessage: e => (e instanceof Error ? e.message : String(e ?? '')),
    errorText: e => String(e ?? ''),
    newKey: () => 'synthetic-export-key',
    Badge() { return null; },
    Button() { return null; },
    Dialog() { return null; },
    Empty() { return null; },
    ErrorNotice() { return null; },
    Panel() { return null; },
  });
  vm.runInContext(code, ctx);
  return mod.exports;
}

const gm = await loadPureExports();

test('parseMarketList + filterMarkets match market_profiles.py schema and keep Tier 4 SEA hidden by default', () => {
  const parsed = gm.parseMarketList({
    markets: [
      { market_id: 'sea_deferred', platform: 'sea_multi', region: 'SEA', default_currency: 'USD', priority_tier: 'deferred_tier_4', priority_rank: 99, recommended_now: false, fulfillment_modes: ['LOCAL_3PL'] },
      { market_id: 'mercado_br', platform: 'mercado', region: 'LATAM', default_currency: 'BRL', priority_tier: 'tier_2_core_global', priority_rank: 9, recommended_now: true, fulfillment_modes: ['CBT', 'Full'] },
      { market_id: 'ozon_ru', platform: 'ozon', region: 'RU', default_currency: 'RUB', priority_tier: 'tier_1_active', priority_rank: 1, recommended_now: true, fulfillment_modes: ['OGL', 'rFBS', 'FBP'] },
      { market_id: 'amazon_eu', platform: 'amazon', region: 'EU', default_currency: 'EUR', priority_tier: 'tier_2_core_global', priority_rank: 3, recommended_now: true, fulfillment_modes: ['FBA', 'Pan-EU'] },
      { market_id: 'tiktok_us', platform: 'tiktok', region: 'NA', default_currency: 'USD', priority_tier: 'tier_2_core_global', priority_rank: 5, recommended_now: true, fulfillment_modes: ['FBT', '3PL'] },
    ],
  });
  assert.equal(parsed.find(m => m.market_id === 'ozon_ru')?.currency, 'RUB');

  const activeOnly = gm.filterMarkets(parsed, 'all', false);
  assert.deepEqual(activeOnly.map(m => m.market_id), ['ozon_ru', 'amazon_eu', 'tiktok_us', 'mercado_br']);

  const withDeferred = gm.filterMarkets(parsed, 'all', true);
  assert.deepEqual(withDeferred.map(m => m.market_id), ['ozon_ru', 'amazon_eu', 'tiktok_us', 'mercado_br', 'sea_deferred']);

  const amazonOnly = gm.filterMarkets(parsed, 'amazon', true);
  assert.deepEqual(amazonOnly.map(m => m.market_id), ['amazon_eu']);
});

test('formatExactDecimal preserves exact strings and never fabricates zero for missing values', () => {
  assert.equal(gm.formatExactDecimal(null, 'USD'), '未提供（未知）');
  assert.equal(gm.formatExactDecimal(undefined, 'EUR'), '未提供（未知）');
  assert.equal(gm.formatExactDecimal('', 'RUB'), '未提供（未知）');
  assert.equal(gm.formatExactDecimal('0.00', 'USD'), '0.00 USD');
  assert.equal(gm.formatExactDecimal('-14.2500', 'BRL'), '-14.2500 BRL');
});

test('buildEconomicsPayload sends model-specific tax keys for EU/ME/MX/BR/standard and omits blank inputs', () => {
  const base = {
    market_id: 'mercado_mx',
    currency: 'MXN',
    gross_price: ' 499.90 ',
    cogs: '120.00',
    cogs_currency: 'CNY',
    fx_rate: '2.50',
    fx_direction: 'target_per_cogs',
    referral_fee_rate: '0.16',
    fulfillment_fee: '  ',
    storage_fee: '',
    tax_rate: '0.99',
    vat_rate: '',
    iva_rate: '0.16',
    isr_withholding_rate: '0.025',
    import_duty_rate: '',
    icms_rate: '',
    import_duty_credit: '',
    ad_rate: '0.08',
    affiliate_commission_rate: '',
    return_rate: '0.05',
    return_loss_per_return: '35.00',
  };
  const mxPayload = gm.buildEconomicsPayload(base);
  assert.deepEqual({ ...mxPayload }, {
    market_id: 'mercado_mx',
    currency: 'MXN',
    gross_price: '499.90',
    cogs: '120.00',
    cogs_currency: 'CNY',
    fx_rate: '2.50',
    fx_direction: 'target_per_cogs',
    referral_fee_rate: '0.16',
    iva_rate: '0.16',
    isr_withholding_rate: '0.025',
    ad_rate: '0.08',
    return_rate: '0.05',
    return_loss_per_return: '35.00',
  });
  assert.equal('tax_rate' in mxPayload, false);
  assert.equal('fulfillment_fee' in mxPayload, false);

  const euPayload = gm.buildEconomicsPayload({ ...base, market_id: 'amazon_eu', currency: 'EUR', vat_rate: '0.19', fx_rate: '' });
  assert.equal(euPayload.vat_rate, '0.19');
  assert.equal('iva_rate' in euPayload, false);
  assert.equal('fx_direction' in euPayload, false);

  const brPayload = gm.buildEconomicsPayload({ ...base, market_id: 'mercado_br', currency: 'BRL', import_duty_rate: '0.20', icms_rate: '0.17', import_duty_credit: '0' });
  assert.equal(brPayload.import_duty_rate, '0.20');
  assert.equal(brPayload.icms_rate, '0.17');
  assert.equal(brPayload.import_duty_credit, '0');
  assert.equal('tax_rate' in brPayload, false);

  assert.equal(gm.taxModelForMarket('amazon_eu'), 'eu_vat');
  assert.equal(gm.taxModelForMarket('amazon_me'), 'me_vat');
  assert.equal(gm.taxModelForMarket('mercado_mx'), 'mx_rfc_iva_isr');
  assert.equal(gm.taxModelForMarket('mercado_br'), 'br_remessa_icms');
  assert.equal(gm.taxModelForMarket('ozon_ru'), 'standard_tax');
  assert.ok(gm.EXPORT_PLATFORMS[0].markets.includes('CA') && gm.EXPORT_PLATFORMS[0].markets.includes('MX'));
});

test('parseAdapterList and normalizeExportPreview match marketplace_adapters.py output shapes', () => {
  const adapters = gm.parseAdapterList({
    adapters: [
      { id: 'amazon', label: 'Amazon SP-API', hosts: ['sellingpartnerapi-na.amazon.com'], auth_requirements: ['lwa_client_id'], writes_enabled: false },
    ],
  });
  assert.equal(adapters.length, 1);
  assert.equal(adapters[0].id, 'amazon');
  assert.equal(adapters[0].writes_enabled, false);

  const preview = gm.normalizeExportPreview({
    platform: 'amazon',
    market: 'US',
    format: 'tsv',
    row_count: 2,
    skipped_rows: 1,
    line_count: 1,
    formula_cells_sanitized: 1,
    content_sha256: 'a'.repeat(64),
    read_only: true,
    persisted: false,
    external_execution_allowed: false,
    totals_by_currency_category: [{ currency: 'USD', category: 'commission', amount: '-4.50', line_count: 1 }],
    totals: { USD: { commission: '-4.50' } },
    settlement_lines: [{ entry_id: 'amazon-us-1-commission', order_id: '111-222', sku: 'SKU-1', category: 'commission', currency: 'USD', amount: '-4.50', description: 'ItemFees / Commission' }],
  });
  assert.equal(preview.row_count, 2);
  assert.equal(preview.skipped_rows, 1);
  assert.equal(preview.formula_cells_sanitized, 1);
  assert.equal(preview.read_only, true);
  assert.equal(preview.persisted, false);
  assert.equal(preview.external_execution_allowed, false);
  assert.equal(preview.totals[0].amount, '-4.50');
  assert.equal(preview.lines[0].sku, 'SKU-1');
  assert.equal(gm.complianceTone('READY'), 'success');
  assert.equal(gm.complianceTone('HOLD'), 'warning');
  assert.equal(gm.complianceTone('STOP'), 'danger');
  assert.equal(gm.isToolUnavailableError(new Error('unknown_tool')), true);
});

test('global-markets-panel enforces UI kit hygiene: no hex colors, no XSS sinks, exact MCP tools', () => {
  assert.doesNotMatch(src, /#[0-9a-fA-F]{3,8}\b/, 'must not hardcode hex colors');
  assert.doesNotMatch(src, /\brgba?\s*\(/i, 'must not hardcode rgb/rgba colors');
  assert.doesNotMatch(src, /dangerouslySetInnerHTML|innerHTML|\beval\s*\(/, 'must not use unsafe HTML/eval sinks');
  for (const tool of [
    'commerce_market_profiles_list',
    'commerce_market_compliance_check',
    'commerce_market_unit_economics',
    'commerce_marketplace_adapters_status',
    'commerce_marketplace_export_preview',
    'commerce_marketplace_export_import',
    'commerce_marketplace_export_history',
  ]) {
    assert.ok(src.includes(tool), `expected tool contract ${tool}`);
  }
  assert.ok(/format:\s*(?:expFormat|reqFormat)\b/.test(src), 'must pass format (not fmt) to export preview');
  assert.doesNotMatch(src, /\bfmt\s*:/, 'must never pass fmt key instead of format');
  assert.ok(src.includes('econResult.warnings?.length'), 'must render structured unit economics warnings');
  assert.ok(src.includes('只读预览 · 未入账'), 'must label settlement export preview as read-only');
});

test('buildExportImportRequest enforces explicit confirmation, SHA-256, store_ref, and fallback date', () => {
  const sha = 'e'.repeat(64);
  const valid = gm.buildExportImportRequest({
    platform: 'amazon',
    market: 'us',
    content: 'a\tb\n1\t2',
    format: 'tsv',
    storeRef: ' amazon-us-main ',
    expectedContentSha256: sha,
    confirmed: true,
    idempotencyKey: 'idem-1',
    occurredAtFallback: '2026-12-11',
    actor: 'ops-lead',
    synthetic: true,
  });
  assert.deepEqual({ ...valid }, {
    platform: 'amazon',
    market: 'US',
    content: 'a\tb\n1\t2',
    format: 'tsv',
    store_ref: 'amazon-us-main',
    expected_content_sha256: sha,
    confirmed: true,
    idempotency_key: 'idem-1',
    occurred_at_fallback: '2026-12-11',
    actor: 'ops-lead',
    synthetic: true,
  });
  assert.throws(() => gm.buildExportImportRequest({ platform: 'amazon', market: 'US', content: 'x', storeRef: 's1', expectedContentSha256: sha, confirmed: false, idempotencyKey: 'k' }), /confirmation_required/);
  assert.throws(() => gm.buildExportImportRequest({ platform: 'amazon', market: 'US', content: 'x', storeRef: '', expectedContentSha256: sha, confirmed: true, idempotencyKey: 'k' }), /invalid_store_ref/);
  assert.throws(() => gm.buildExportImportRequest({ platform: 'amazon', market: 'US', content: 'x', storeRef: 's1', expectedContentSha256: 'bad-sha', confirmed: true, idempotencyKey: 'k' }), /invalid_expected_content_sha256/);
  assert.throws(() => gm.buildExportImportRequest({ platform: 'amazon', market: 'US', content: 'x', storeRef: 's1', expectedContentSha256: sha, confirmed: true, idempotencyKey: 'k', occurredAtFallback: '2026' }), /invalid_occurred_at_fallback/);

  const history = gm.parseExportHistory({
    imports: [{ import_id: 'msi_1', platform: 'amazon', market: 'US', store_ref: 'amazon-us-main', content_sha256: sha, line_count: 3, currencies: ['USD'], settlement_batch_id: 'sb_1', synthetic: true }],
  });
  assert.equal(history.length, 1);
  assert.equal(history[0].settlement_batch_id, 'sb_1');
  assert.equal(history[0].synthetic, true);
  assert.ok(src.includes("setImportFallbackDate('')"), 'openExportImport must default fallback date to empty (fail closed on undated exports)');
  assert.doesNotMatch(src, /setImportFallbackDate\(\s*new Date\(/, 'must never fabricate today UTC date as fallback occurred_at');
  assert.match(src, /function closeExportImport\(\)\s*\{\s*if\s*\(\s*importBusy\s*\|\|\s*importBusyRef\.current\s*\)\s*return;/, 'closeExportImport must block Escape/backdrop/header dismissal while import is in flight');
});

test('platforms-page mounts GlobalMarketsPanel as a secondary sub-view preserving connections default', async () => {
  const platformsSrc = await readFile(new URL('../src/platforms-page.tsx', import.meta.url), 'utf8');
  assert.ok(platformsSrc.includes("import { GlobalMarketsPanel } from './global-markets-panel'"));
  assert.match(platformsSrc, /useState<[^>]*'connections'[^>]*'global-markets'[^>]*>\('connections'\)/);
  assert.ok(platformsSrc.includes('全球市场与合规试算'));
  assert.ok(platformsSrc.includes('<GlobalMarketsPanel'));
});
