import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

const source = (await readFile(new URL('../src/fulfillment-ledger.tsx', import.meta.url), 'utf8'))
  .replace(/^import .*?;\n/gm, '')
  .replace(/^import '.*?';\n/gm, '');
const code = (await transform(source, {
  loader: 'tsx',
  format: 'cjs',
  jsx: 'transform',
  jsxFactory: 'element',
})).code;
const text = node => node == null
  ? ''
  : Array.isArray(node)
    ? node.map(text).join('')
    : typeof node === 'object'
      ? text(node.props?.children)
      : String(node);
function nodes(node, check) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(item => nodes(item, check));
  return [...(check(node) ? [node] : []), ...nodes(node.props?.children, check)];
}

const existing = {
  id: 'fulfill_existing',
  revision: 2,
  scope: { platform: 'ozon', store_id: 'ozon-demo', market: 'RU', warehouse: 'Synthetic warehouse', sku: 'SYNTHETIC-A', synthetic: true },
  shipment_ref: 'SYNTHETIC-SHIP-1',
  carrier_ref: 'Synthetic carrier',
  tracking_ref: 'SYNTHETIC-TRACK-1',
  expected_quantity: 100,
  shipped_date: '2025-01-01',
  as_of: '2025-01-20',
  milestones: [
    { type: 'dispatched', event_date: '2025-01-01', source_ref: 'dispatch' },
    { type: 'in_transit', event_date: '2025-01-03', source_ref: 'tracking' },
  ],
  shipment_events: [{ event_type: 'RECEIVED', quantity: 90, event_date: '2025-01-12', source: 'receipt' }],
  claims: [],
  source_ref: 'synthetic fulfillment evidence',
  state: 'in_transit',
  latest_milestone: { type: 'in_transit', event_date: '2025-01-03', source_ref: 'tracking' },
  evidence_gaps: [],
  reconciliation: { state: 'IN_TRANSIT', pending_variance: 10 },
  updated_at: 1795980000,
  document_sha256: 'a'.repeat(64),
};
const form = {
  platform: 'ozon',
  store_id: 'ozon-demo',
  market: 'RU',
  warehouse: 'Synthetic warehouse',
  shipment_ref: 'SYNTHETIC-SHIP-1',
  sku: 'SYNTHETIC-A',
  carrier_ref: 'Synthetic carrier',
  tracking_ref: 'SYNTHETIC-TRACK-1',
  expected_quantity: '100',
  shipped_date: '2025-01-01',
  as_of: '2025-01-20',
  proposed_claim_quantity: '',
  in_transit_window_days: '',
  claim_window_days: '',
  events: 'event_type,quantity,event_date,source\nRECEIVED,90,2025-01-12,receipt',
  claims: 'claim_ref,claimed_quantity,state',
  milestones: 'type,event_date,source_ref,note\ndispatched,2025-01-01,dispatch,\nin_transit,2025-01-03,tracking,',
  record_source: 'synthetic fulfillment evidence',
};

function harness({ synthetic = true } = {}) {
  const hooks = [], effects = [], calls = [];
  let cursor = 0, tree, loaded = null;
  const context = {
    module: { exports: {} },
    exports: {},
    element: (type, props, ...children) => ({ type, props: { ...props, children } }),
    Badge: 'badge',
    Button: 'button',
    Empty: 'empty',
    ErrorNotice: 'error',
    Panel: 'section',
    useState(initial) {
      const index = cursor++;
      if (!(index in hooks)) hooks[index] = typeof initial === 'function' ? initial() : initial;
      return [hooks[index], value => { hooks[index] = typeof value === 'function' ? value(hooks[index]) : value; }];
    },
    useRef(initial) {
      const index = cursor++;
      if (!(index in hooks)) hooks[index] = { current: initial };
      return hooks[index];
    },
    useEffect(fn, deps) {
      const index = cursor++;
      const old = hooks[index];
      if (!old || deps.some((item, position) => item !== old.deps[position])) {
        old?.cleanup?.();
        hooks[index] = { deps };
        effects.push(() => { hooks[index].cleanup = fn(); });
      }
    },
    api: async (name, args) => {
      calls.push({ name, args: structuredClone(args) });
      if (name === 'commerce_fulfillment_list') return { items: [existing] };
      if (name === 'commerce_fulfillment_save') {
        return {
          ...existing,
          ...args.data,
          revision: args.expected_revision === 0 ? 1 : args.expected_revision + 1,
          state: 'in_transit',
          latest_milestone: args.data.milestones.at(-1),
          evidence_gaps: [],
          reconciliation: { state: 'IN_TRANSIT', pending_variance: 10 },
          updated_at: 1795980100,
          document_sha256: 'b'.repeat(64),
        };
      }
      throw Error(name);
    },
    buildInput: () => ({
      as_of: '2025-01-20',
      shipment: { shipment_ref: 'SYNTHETIC-SHIP-1', sku: 'SYNTHETIC-A', expected_quantity: 100, shipped_date: '2025-01-01' },
      events: [{ event_type: 'RECEIVED', quantity: 90, event_date: '2025-01-12', source: 'receipt' }],
      claims: [],
    }),
    columns: { milestones: { text: ['type', 'event_date', 'source_ref', 'note'], number: [] } },
    records: () => [
      { type: 'dispatched', event_date: '2025-01-01', source_ref: 'dispatch', note: '' },
      { type: 'in_transit', event_date: '2025-01-03', source_ref: 'tracking', note: '' },
    ],
    label: code => ({
      IN_TRANSIT: '仍在运输观察期',
      CONFIRMED_VARIANCE: '确认差异',
      OVER_RECEIVED: '多收',
      BALANCED: '收发一致',
    })[code] || code,
    errorText: error => error.message,
    newKey: () => 'synthetic-fulfillment-key',
  };
  context.exports = context.module.exports;
  vm.runInNewContext(code, context);
  function render() {
    cursor = 0;
    tree = context.module.exports.ShipmentLedger({
      form,
      result: { value: { state: 'IN_TRANSIT' }, basis: JSON.stringify(form), sample: true },
      stale: false,
      synthetic,
      onLoad(value) { loaded = value; },
    });
    while (effects.length) effects.shift()();
    return tree;
  }
  async function settle() {
    for (let index = 0; index < 8; index++) {
      await Promise.resolve();
      render();
    }
  }
  return { calls, render, settle, get tree() { return tree; }, get loaded() { return loaded; } };
}

test('the local fulfillment ledger requires confirmation and persists milestones without carrier writes', async () => {
  const h = harness();
  h.render();
  await h.settle();
  assert.match(text(h.tree), /SYNTHETIC-SHIP-1/);
  const confirm = nodes(h.tree, node => node.type === 'input' && node.props.type === 'checkbox')[0];
  confirm.props.onChange({ target: { checked: true } });
  h.render();
  const save = nodes(h.tree, node => node.type === 'button' && text(node) === '保存履约记录')[0];
  save.props.onClick();
  await h.settle();
  const call = h.calls.find(item => item.name === 'commerce_fulfillment_save');
  assert.ok(call);
  assert.equal(call.args.confirmed, true);
  assert.equal(call.args.expected_revision, 0);
  assert.equal(call.args.idempotency_key, 'synthetic-fulfillment-key');
  assert.equal(call.args.data.synthetic, true);
  assert.deepEqual(h.calls[0], { name: 'commerce_fulfillment_list', args: { scope: { synthetic: true }, limit: 50 } });
  assert.equal(call.args.data.source_ref, 'synthetic fulfillment evidence');
  assert.equal(call.args.data.milestones.length, 2);
  assert.match(text(h.tree), /已保存 SYNTHETIC-SHIP-1/);
  assert.doesNotMatch(JSON.stringify(call.args), /carrier_api|submit_claim/);
});

test('loading an existing shipment restores its exact form and revision', async () => {
  const h = harness();
  h.render();
  await h.settle();
  const load = nodes(h.tree, node => node.type === 'button' && text(node) === '载入并检查')[0];
  assert.ok(load);
  load.props.onClick();
  h.render();
  assert.equal(h.loaded.shipment_ref, 'SYNTHETIC-SHIP-1');
  assert.match(h.loaded.milestones, /^type,event_date,source_ref,note/);
  assert.match(h.loaded.events, /RECEIVED/);
});

test('the ledger refuses another mode even when a response ignores its requested scope', async () => {
  const h = harness({ synthetic: false });
  h.render();
  await h.settle();
  assert.deepEqual(h.calls[0], { name: 'commerce_fulfillment_list', args: { scope: { synthetic: false }, limit: 50 } });
  assert.doesNotMatch(text(h.tree), /SYNTHETIC-SHIP-1/);
  assert.match(text(h.tree), /invalid_fulfillment_list/);
  assert.equal(nodes(h.tree, node => node.type === 'button' && text(node) === '载入并检查').length, 0);
});
