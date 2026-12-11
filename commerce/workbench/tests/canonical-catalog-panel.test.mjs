import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

const src = await readFile(new URL('../src/canonical-catalog-panel.tsx', import.meta.url), 'utf8');

async function loadPure() {
  const stripped = src.split('\n').filter(l => !l.startsWith('import ')).join('\n');
  const { code } = await transform(stripped, { loader: 'tsx', format: 'cjs', target: 'es2022' });
  const mod = { exports: {} };
  vm.runInContext(code, vm.createContext({
    exports: mod.exports, module: mod,
    React: { createElement() { return null; }, Fragment: Symbol('Fragment') },
    useCallback: fn => fn, useEffect() {}, useRef: v => ({ current: v }),
    useState: init => [typeof init === 'function' ? init() : init, () => {}],
    api: async () => ({}), errorMessage: e => (e instanceof Error ? e.message : String(e ?? '')),
    errorText: e => String(e ?? ''), newKey: () => 'idem-cc',
    Badge() { return null; }, Button() { return null; }, Dialog() { return null; },
    Empty() { return null; }, ErrorNotice() { return null; }, Panel() { return null; },
  }));
  return mod.exports;
}

const cc = await loadPure();

test('product and listing draft builders validate HS/price/SEA policy, omit unset keys, and clear stale sha on identity edits', () => {
  const sha = 'a'.repeat(64);
  const p = { ...cc.emptyProductDraft(), canonical_sku: 'SKU-1', title: 'Thermal Pad', hs_code: '8504.40.9550', unit_cost_cny: '32.50', weight_g: '450' };
  assert.equal(cc.validateProductDraft(p), null);
  assert.ok(cc.validateProductDraft({ ...p, hs_code: '8504..40' }));
  assert.ok(cc.validateProductDraft({ ...p, unit_cost_cny: '1.23456' }), 'reject > 4 decimals');
  assert.ok(cc.validateProductDraft({ ...p, weight_g: '1000001' }), 'reject weight_g > 1,000,000');
  assert.ok(cc.validateProductDraft({ ...p, length_mm: '10001', width_mm: '10', height_mm: '10' }), 'reject dim > 10,000');
  assert.throws(() => cc.buildProductUpsertRequest(p, false, 'k1'), /confirmation_required/);
  const pb = cc.buildProductUpsertRequest(p, true, 'k1');
  assert.equal(pb.canonical_sku, 'SKU-1');
  assert.equal(pb.unit_cost_cny, '32.50');
  assert.equal(pb.weight_g, 450);
  assert.equal('expected_record_sha256' in pb, false);

  const loadedP = { ...p, expected_record_sha256: sha };
  assert.equal(cc.applyProductDraftPatch(loadedP, { title: 'New' }).expected_record_sha256, sha);
  assert.equal(cc.applyProductDraftPatch(loadedP, { canonical_sku: 'SKU-2' }).expected_record_sha256, '');

  const l = { ...cc.emptyListingDraft('SKU-1', 'amazon_eu'), listing_state: 'ready', price_amount: '29.99', price_currency: 'EUR' };
  assert.equal(cc.validateListingDraft(l), null);
  assert.ok(cc.validateListingDraft({ ...l, channel_topology: 'mercado_cbt' }), 'topology mismatch rejected');
  assert.ok(cc.validateListingDraft({ ...l, channel_topology: 'amazon_pan_eu', fulfillment_mode: 'FBM' }), 'Pan-EU rejects FBM');
  assert.ok(cc.validateListingDraft({ ...cc.emptyListingDraft('SKU-1', 'mercado_mx'), channel_topology: 'mercado_cbt', fulfillment_mode: 'FLEX' }), 'Mercado CBT rejects FLEX');
  assert.ok(cc.validateListingDraft({ ...l, price_amount: '29.12345' }), 'reject price > 4 decimals');
  assert.equal(cc.validateListingDraft({ ...l, channel_topology: 'amazon_pan_eu', fulfillment_mode: 'Pan-EU' }), null);
  assert.equal(cc.applyListingDraftPatch({ ...l, channel_topology: 'amazon_pan_eu' }, { market_id: 'ozon_ru' }).channel_topology, 'single_site');
  assert.equal(cc.applyListingDraftPatch({ ...l, fulfillment_mode: 'FBM' }, { channel_topology: 'amazon_pan_eu' }).fulfillment_mode, 'Pan-EU');
  assert.ok(cc.validateListingDraft({ ...l, price_amount: '' }), 'price required for ready/active');
  assert.ok(cc.validateListingDraft({ ...cc.emptyListingDraft('SKU-1', 'sea_deferred'), listing_state: 'active', price_amount: '15.00', price_currency: 'USD' }), 'SEA activation blocked');
  const lb = cc.buildListingUpsertRequest(l, true, 'k2');
  assert.equal(lb.market_id, 'amazon_eu');
  assert.equal(lb.price_amount, '29.99');
  assert.equal('parent_external_id' in lb, false);

  const loadedL = { ...l, expected_record_sha256: sha };
  assert.equal(cc.applyListingDraftPatch(loadedL, { price_amount: '31.00' }).expected_record_sha256, sha);
  assert.equal(cc.applyListingDraftPatch(loadedL, { site_code: 'FR' }).expected_record_sha256, '');
});

test('normalizeCatalog parses canonical products, child listings, compliance_gate, and enforces UI hygiene', () => {
  const data = cc.normalizeCatalog({
    summary: { total_products: 1, total_listings: 1, ready_listings: 0, hold_listings: 0, blocked_listings: 1, compliance_pass_count: 0, compliance_blocked_count: 1, compliance_unavailable_count: 0, active_markets: ['amazon_eu'] },
    products: [{
      canonical_sku: 'SKU-1', title: 'Thermal Pad', category: 'electronics', hs_code: '8504.40.9550',
      weight_g: 450, unit_cost_cny: '32.50', currency: 'CNY', status: 'active', revision: 1, record_sha256: 'b'.repeat(64),
      listings: [{
        listing_id: 'ml_1', canonical_sku: 'SKU-1', market_id: 'amazon_eu', platform: 'amazon', site_code: 'DE',
        fulfillment_mode: 'Pan-EU', channel_topology: 'amazon_pan_eu', listing_state: 'ready', price_amount: '29.99', price_currency: 'EUR',
        compliance_gate: { vault_available: true, status: 'BLOCKED', missing_certs: ['GPSR_EU_RP'], blocking_reasons: ['missing:GPSR_EU_RP'], expiring_reasons: [] },
        readiness: 'BLOCKED', readiness_reasons: ['compliance_blocked'],
      }],
    }],
  });
  assert.equal(data.products.length, 1);
  assert.equal(data.products[0].listings[0].compliance_gate?.status, 'BLOCKED');
  assert.equal(cc.readinessBadge('READY').tone, 'success');
  assert.equal(cc.readinessBadge('BLOCKED').tone, 'danger');
  assert.doesNotMatch(src, /#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|dangerouslySetInnerHTML|innerHTML|\beval\s*\(/i);
  assert.match(src, /function closeConfirm\(\)\s*\{\s*if\s*\(\s*busy\s*\|\|\s*busyRef\.current\s*\)\s*return;/);
  for (const t of ['commerce_canonical_catalog_get', 'commerce_canonical_product_upsert', 'commerce_market_listing_upsert']) {
    assert.ok(src.includes(t), `expected ${t}`);
  }
});

test('platforms-page mounts CanonicalCatalogPanel as a secondary sub-view preserving connections default', async () => {
  const pSrc = await readFile(new URL('../src/platforms-page.tsx', import.meta.url), 'utf8');
  assert.ok(pSrc.includes("import { CanonicalCatalogPanel } from './canonical-catalog-panel'"));
  assert.ok(pSrc.includes('多站点目录'));
  assert.ok(pSrc.includes('<CanonicalCatalogPanel'));
});
