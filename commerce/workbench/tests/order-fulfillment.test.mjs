import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

const source = (await readFile(new URL('../src/order-fulfillment.tsx', import.meta.url), 'utf8'))
  .replace(/^import .*?;\n/gm, '');
const code = (await transform(source, {
  loader: 'tsx',
  format: 'cjs',
  jsx: 'transform',
  jsxFactory: 'element',
  jsxFragment: 'Fragment',
})).code;

const expand = node => node && typeof node === 'object' && typeof node.type === 'function'
  ? expand(node.type(node.props || {}))
  : node;
const text = value => {
  const node = expand(value);
  return node == null
  ? ''
  : Array.isArray(node)
    ? node.map(text).join('')
    : typeof node === 'object'
      ? text(node.props?.children)
      : String(node);
};
const nodes = (value, check) => {
  const node = expand(value);
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(item => nodes(item, check));
  return [...(check(node) ? [node] : []), ...nodes(node.props?.children, check)];
};

const batch = {
  id: 'import_synthetic',
  scope: { platform: 'ozon', store_ref: 'synthetic-store', market: 'RU' },
};
const row = {
  id: 'SYN-1:1',
  order_id: 'SYN-1',
  line_id: '1',
  sku: 'SYN-A',
  quantity: 2,
  source_sha256: 'b'.repeat(64),
};
const plan = {
  id: 'fulfillment_plan_synthetic',
  sha256: 'c'.repeat(64),
  status: 'purchase_required',
  source_status: 'current',
  stale_reason: null,
  order: { id: row.id, order_id: 'SYN-1', line_id: '1', sku: 'SYN-A', quantity: 2, source_sha256: row.source_sha256, record_sha256: 'd'.repeat(64) },
  task_link: { linked: false, task_id: null, reason: 'task_not_supplied' },
  branches: [
    { kind: 'stock', quantity: 1, allocations: [{ warehouse: 'SYN-WH', quantity: 1, source_ref: 'synthetic:stock:current', source_sha256: 'a'.repeat(64) }] },
    { kind: 'purchase', quantity: 1, reason: 'inventory_shortage' },
  ],
  packages: [
    { package_ref: 'PACKAGE-1', line_id: '1', sku: 'SYN-A', quantity: 1, sources: [{ kind: 'stock', quantity: 1, warehouse: 'SYN-WH', source_ref: 'synthetic:stock:current' }] },
    { package_ref: 'PACKAGE-2', line_id: '1', sku: 'SYN-A', quantity: 1, sources: [{ kind: 'purchase', quantity: 1, reason: 'inventory_shortage' }] },
  ],
  inventory_verified: false,
  stock_reserved: false,
  purchase_submitted: false,
  package_created: false,
  carrier_submitted: false,
  external_execution_allowed: false,
  created_at: '2026-12-01T03:00:00+00:00',
};

function harness({ initialPlanId = '', taskFailure = false } = {}) {
  const hooks = [], effects = [], calls = [];
  let cursor = 0, tree;
  const context = {
    module: { exports: {} },
    exports: {},
    element: (type, props, ...children) => ({ type, props: { ...props, children } }),
    Fragment: 'fragment',
    Dialog: 'dialog',
    Button: 'button',
    Badge: 'badge',
    ErrorNotice: 'alert',
    OrderPackageEvidence: 'package-evidence',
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
    useId() {
      const index = cursor++;
      if (!(index in hooks)) hooks[index] = `synthetic-${index}`;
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
      if (name === 'commerce_order_fulfillment_prepare') return plan;
      if (name === 'commerce_order_fulfillment_get') return { ...plan, source_status: 'stale', stale_reason: 'order_support_source_changed' };
      if (name === 'commerce_order_fulfillment_tasks') {
        if (taskFailure) throw Error('task_candidates_unavailable');
        return { items: [{ id: 'task-exact', title: 'Synthetic order fulfillment', kind: 'analysis', status: 'queued' }] };
      }
      throw Error(name);
    },
    errorText: error => error.message,
    newKey: () => 'synthetic-fulfillment-branch-key',
  };
  context.exports = context.module.exports;
  vm.runInNewContext(code, context);
  function render() {
    cursor = 0;
    tree = context.module.exports.OrderFulfillmentDialog({
      batch: initialPlanId ? null : batch,
      row: initialPlanId ? null : row,
      demo: true,
      initialPlanId,
      close() {},
      onPlan() {},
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
  return { calls, render, settle, get tree() { return tree; } };
}

test('order fulfillment UI derives exact order fields and keeps external actions off', async () => {
  const h = harness();
  h.render();
  await h.settle();
  const taskCall = h.calls.find(item => item.name === 'commerce_order_fulfillment_tasks');
  assert.ok(taskCall);
  assert.deepEqual(taskCall.args, {
    demo: true,
    platform: 'ozon',
    store_id: 'synthetic-store',
    market: 'RU',
    order_id: 'SYN-1:1',
    expected_source_sha256: row.source_sha256,
    import_batch_id: 'import_synthetic',
  });
  assert.match(text(h.tree), /Synthetic order fulfillment/);
  assert.match(text(h.tree), /已找到 1 个同订单任务/);
  const example = nodes(h.tree, node => node.type === 'button' && text(node) === '填入合成示例')[0];
  assert.ok(example);
  example.props.onClick();
  h.render();
  assert.match(text(h.tree), /包裹合计 2 \/ 订单 2/);
  const form = nodes(h.tree, node => node.type === 'form')[0];
  form.props.onSubmit({ preventDefault() {} });
  await h.settle();
  const call = h.calls.find(item => item.name === 'commerce_order_fulfillment_prepare');
  assert.ok(call);
  assert.equal(call.args.order_id, 'SYN-1:1');
  assert.equal(call.args.import_batch_id, 'import_synthetic');
  assert.equal(call.args.expected_source_sha256, row.source_sha256);
  assert.deepEqual(call.args.inventory[0], {
    warehouse: 'SYN-WH',
    sku: 'SYN-A',
    available_quantity: 1,
    source_ref: 'synthetic:stock:current',
    observed_at: call.args.inventory[0].observed_at,
    source_sha256: 'a'.repeat(64),
  });
  assert.equal(call.args.inventory[0].observed_at.endsWith('Z'), true);
  assert.deepEqual(call.args.packages, [
    { package_ref: 'PACKAGE-1', line_id: '1', sku: 'SYN-A', quantity: 1 },
    { package_ref: 'PACKAGE-2', line_id: '1', sku: 'SYN-A', quantity: 1 },
  ]);
  assert.match(text(h.tree), /库存分支/);
  assert.match(text(h.tree), /采购尾单/);
  assert.match(text(h.tree), /未预留库存/);
  const links = nodes(h.tree, node => node.type === 'package-evidence');
  assert.deepEqual(links.map(node => ({
    planId: node.props.planId, planSha256: node.props.planSha256,
    packageRef: node.props.packageRef, demo: node.props.demo,
  })), plan.packages.map(item => ({
    planId: plan.id, planSha256: plan.sha256, packageRef: item.package_ref, demo: true,
  })));
  assert.doesNotMatch(JSON.stringify(call.args), /purchase|reserve|carrier|submit/i);
});

test('task candidate failure stays non-blocking and keeps manual ID recovery', async () => {
  const h = harness({ taskFailure: true });
  h.render();
  await h.settle();
  assert.match(text(h.tree), /未能读取同订单任务候选/);
  assert.match(text(h.tree), /仍可粘贴准确任务 ID/);
  const input = nodes(h.tree, node => node.type === 'input' && node.props?.name === 'task-id')[0];
  assert.ok(input);
  assert.match(input.props.list, /^synthetic-\d+$/);
});

test('a changed order plan remains readable and is marked stale', async () => {
  const h = harness({ initialPlanId: 'fulfillment_plan_synthetic' });
  h.render();
  await h.settle();
  const call = h.calls.find(item => item.name === 'commerce_order_fulfillment_get');
  assert.deepEqual(call.args, { plan_id: 'fulfillment_plan_synthetic' });
  assert.match(text(h.tree), /订单来源已变化/);
  assert.match(text(h.tree), /order_support_source_changed/);
  assert.match(text(h.tree), /未预留库存/);
});

test('confirmed order rows expose a fulfillment action beside support drafting', async () => {
  const imports = await readFile(new URL('../src/order-imports.tsx', import.meta.url), 'utf8');
  assert.match(imports, /OrderFulfillmentDialog/);
  assert.match(imports, />规划履约</);
  assert.match(imports, /fulfillment_plan_id/);
});
