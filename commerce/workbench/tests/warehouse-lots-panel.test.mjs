import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

const src = await readFile(new URL('../src/warehouse-lots-panel.tsx', import.meta.url), 'utf8');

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
    errorText: e => String(e ?? ''), newKey: () => 'idem-wh',
    Badge() { return null; }, Button() { return null; }, Dialog() { return null; },
    Empty() { return null; }, ErrorNotice() { return null; }, Panel() { return null; },
  }));
  return mod.exports;
}

const wh = await loadPure();

test('lot and shipment drafts default dates empty, enforce fail-closed validation, omit unset keys, and clear stale sha', () => {
  const sha = 'c'.repeat(64);
  const emptyLot = wh.emptyLotDraft();
  assert.equal(emptyLot.received_at, '');
  const lot = { ...emptyLot, canonical_sku: 'SKU-1', warehouse_code: 'CN-SZ-01', qty_received: '200', cost_currency: 'USD', unit_purchase_cost: '8.50', received_at: '2026-12-01' };
  assert.equal(wh.validateLotDraft(lot), null);
  assert.ok(wh.CURRENCIES.includes('CAD'), 'CURRENCIES must include CAD for amazon_us');
  assert.ok(wh.validateLotDraft({ ...lot, unit_purchase_cost: '0.00001' }), 'reject > 4 decimal places');
  assert.ok(wh.validateLotDraft({ ...lot, received_at: '' }), 'must require explicit received_at');
  assert.ok(wh.validateLotDraft({ ...lot, warehouse_type: 'fba', market_id: 'cn_origin' }), 'cn_origin only valid for cn_staging');
  assert.throws(() => wh.buildLotUpsertRequest(lot, false, 'k1'), /confirmation_required/);
  const builtLot = wh.buildLotUpsertRequest(lot, true, 'k1');
  assert.equal(builtLot.qty_received, 200);
  assert.equal(builtLot.unit_purchase_cost, '8.50');
  assert.equal('unit_freight_cost' in builtLot, false, 'omit unset optional costs');

  const loadedLot = { ...lot, lot_id: 'lot_1', expected_record_sha256: sha };
  assert.equal(wh.applyLotDraftPatch(loadedLot, { lot_id: 'lot_2' }).expected_record_sha256, '');
  assert.equal(wh.applyLotDraftPatch(loadedLot, { warehouse_type: 'fba' }).market_id, 'amazon_us');

  const emptyShip = wh.emptyShipmentDraft('lot_1', 'SKU-1', 'USD');
  assert.equal(emptyShip.received_at, '');
  const ship = { ...emptyShip, dest_warehouse_code: 'FBA-ONT8', qty_shipped: '80', freight_total: '120.00', transit_days_est: '18' };
  assert.equal(wh.validateShipmentDraft(ship), null);
  assert.ok(wh.validateShipmentDraft({ ...ship, status: 'received' }), 'new shipment cannot start in received');
  assert.ok(wh.validateShipmentDraft({ ...ship, shipment_id: 'sh_1', expected_record_sha256: sha, status: 'received', received_at: '' }), 'received requires received_at');
  const recShip = wh.buildShipmentUpsertRequest({ ...ship, shipment_id: 'sh_1', expected_record_sha256: sha, status: 'received', received_at: '2026-12-11' }, true, 'k2');
  assert.equal(recShip.status, 'received');
  assert.equal(recShip.received_at, '2026-12-11');
  assert.equal(recShip.transit_days_est, 18);
});

test('normalizeWarehouseLots preserves null costs, FIFO preview, health statuses, and enforces UI hygiene', () => {
  const data = wh.normalizeWarehouseLots({
    summary: { lot_count: 1, active_lot_count: 1, shipment_count: 0, in_transit_shipment_count: 0, total_qty_available: 120, total_qty_reserved: 0, total_qty_in_transit: 0, stockout_risk_count: 0, low_inventory_risk_count: 1, unmeasured_health_count: 0, incomplete_cost_lot_count: 1 },
    lots: [{ lot_id: 'lot_1', canonical_sku: 'SKU-1', warehouse_code: 'FBA-ONT8', warehouse_type: 'fba', market_id: 'amazon_us', qty_received: 120, qty_available: 120, qty_reserved: 0, qty_consumed: 0, unit_purchase_cost: '8.50', unit_freight_cost: null, landed_unit_cost: null, landed_cost_status: 'incomplete', missing_cost_fields: ['unit_freight_cost'], cost_currency: 'USD', received_at: '2026-12-01', revision: 1, record_sha256: 'd'.repeat(64) }],
    shipments: [],
    fifo_preview: { canonical_sku: 'SKU-1', qty_requested: 50, sufficient: true, shortfall_qty: 0, cost_currency: 'USD', total_landed_cost: '425.00', weighted_avg_unit_cost: '8.50', cost_status: 'exact', slices: [] },
    inventory_health: [{ canonical_sku: 'SKU-1', market_id: 'amazon_us', warehouse_types: ['fba'], has_fba: true, qty_available: 120, qty_reserved: 0, qty_in_transit: 0, daily_sales_velocity: '10', days_of_supply: '12.00', days_of_supply_with_inbound: '12.00', low_inventory_risk: true, stockout_risk: false, health_status: 'low_inventory_risk', unmeasured_reason: null }],
  });
  assert.equal(data.lots[0].unit_freight_cost, null);
  assert.equal(data.fifo_preview?.total_landed_cost, '425.00');
  assert.equal(data.inventory_health[0].low_inventory_risk, true);
  assert.equal(wh.healthBadge('low_inventory_risk').tone, 'warning');
  assert.equal(wh.healthBadge('stockout_risk').tone, 'danger');
  assert.equal(wh.healthBadge('unmeasured').tone, 'gray');
  assert.doesNotMatch(src, /#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|dangerouslySetInnerHTML|innerHTML|\beval\s*\(|new Date\(\)\.toISOString\(\)/i);
  assert.match(src, /function closeConfirm\(\)\s*\{\s*if\s*\(\s*busy\s*\|\|\s*busyRef\.current\s*\)\s*return;/);
  assert.ok(src.includes('res.lot?.record_sha256') && src.includes('setShipDraft(emptyShipmentDraft())'), 'must refresh sha256 after save and reset terminal shipment draft');
  assert.ok(src.includes('if (same) void load(false, next);'), 'filter submit must not fire double RPC on query change');
  for (const t of ['commerce_warehouse_lots_get', 'commerce_warehouse_lot_upsert', 'commerce_inbound_shipment_upsert']) {
    assert.ok(src.includes(t), `expected ${t}`);
  }
});

test('platforms-page mounts WarehouseLotsPanel as a secondary sub-view preserving connections default', async () => {
  const pSrc = await readFile(new URL('../src/platforms-page.tsx', import.meta.url), 'utf8');
  assert.ok(pSrc.includes("import { WarehouseLotsPanel } from './warehouse-lots-panel'"));
  assert.ok(pSrc.includes('多仓批次与头程'));
  assert.ok(pSrc.includes('<WarehouseLotsPanel'));
});
