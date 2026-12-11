import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFile} from 'node:fs/promises';
import {transform} from 'esbuild';

const source = (await readFile(new URL('../src/settlement-page.tsx', import.meta.url), 'utf8'))
  .replace(/^import .*?;\n/gm, '')
  .replace(/^import '.*?';\n/gm, '');
const compiled = (
  await transform(source, {
    loader: 'tsx',
    format: 'cjs',
    jsx: 'transform',
    jsxFactory: 'element',
  })
).code;

const text = (node) =>
  node == null
    ? ''
    : Array.isArray(node)
      ? node.map(text).join('')
      : typeof node === 'object'
        ? text(node.props?.children)
        : String(node);
function nodes(node, check) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap((item) => nodes(item, check));
  return [
    ...(check(node) ? [node] : []),
    ...nodes(node.props?.children, check),
  ];
}
const flush = async () => {
  for (let index = 0; index < 10; index++) await Promise.resolve();
};

const batch = (status = 'preview') => ({
  id: 'settlement-batch',
  sha256: 'a'.repeat(64),
  status,
  scope: {platform: 'ozon', store_ref: 'synthetic-store', market: 'RU'},
  synthetic: false,
  filename: 'settlement.csv',
  row_count: 1,
  valid_count: 1,
  accepted_count: status === 'preview' ? 0 : 1,
  duplicate_count: 0,
  quarantined_count: 0,
  preview: [
    {
      entry_id: 'E1',
      order_id: 'SYN-1',
      line_id: '1',
      category: 'sale',
      occurred_at: '2026-11-03',
      amount: '25.00',
      currency: 'CNY',
      document_ref: 'STMT-1',
    },
  ],
  quarantined: [],
  preview_truncated: false,
});

function harness() {
  const hooks = [];
  const effects = [];
  const calls = [];
  let cursor = 0;
  let tree;
  const props = {demo: false, navigate() {}};
  const context = {
    module: {exports: {}},
    exports: {},
    React: {Fragment: 'fragment'},
    element: (type, props, ...children) => ({
      type,
      props: {...props, children},
    }),
    Button: 'button',
    Panel: 'section',
    Empty: 'empty',
    ErrorNotice: 'error',
    errorText: (error) => error.message,
    requestKey: (_keys, _kind, body) => JSON.stringify(body).slice(0, 40),
    useState: (initial) => {
      const index = cursor++;
      if (!(index in hooks)) {
        hooks[index] = typeof initial === 'function' ? initial() : initial;
      }
      return [
        hooks[index],
        (value) => {
          hooks[index] =
            typeof value === 'function' ? value(hooks[index]) : value;
        },
      ];
    },
    useRef: (initial) => {
      const index = cursor++;
      if (!(index in hooks)) hooks[index] = {current: initial};
      return hooks[index];
    },
    useEffect: (fn, deps) => {
      const index = cursor++;
      const old = hooks[index];
      if (!old || deps.some((item, position) => item !== old.deps[position])) {
        old?.cleanup?.();
        hooks[index] = {deps};
        effects.push(() => {
          hooks[index].cleanup = fn();
        });
      }
    },
    api: async (name, args) => {
      calls.push({name, args: structuredClone(args)});
      if (name === 'commerce_settlement_list') return {items: []};
      if (name === 'commerce_settlement_preview') {
        return batch('preview');
      }
      if (name === 'commerce_settlement_confirm') {
        return batch('confirmed');
      }
      if (name === 'commerce_settlement_get') return batch('confirmed');
      if (name === 'commerce_settlement_reconcile') {
        return {
          status: 'HOLD',
          batch_id: args.batch_id,
          blockers: ['missing_payout_evidence'],
          orders: [
            {
              order_id: 'SYN-1',
              line_id: '1',
              sku: 'SYN-A',
              currency: 'CNY',
              expected_gross_sales: '25.00',
              recorded_sale: '25.00',
              platform_net: '22.00',
              actual_contribution: '10.00',
              missing_categories: ['payout'],
              status: 'needs_evidence',
            },
          ],
          unmatched_entries: [],
          unmatched_truncated: false,
          summary_by_currency: [
            {
              currency: 'CNY',
              order_lines: 1,
              allocated_contribution: '10.00',
              unallocated_contribution: '0.00',
              platform_net: '22.00',
              payout_total: '0.00',
              cash_variance_against_platform_net: '-22.00',
            },
          ],
          unallocated_payouts: [],
          payout_evidence_count: 0,
          notice: '对账结果只依据已确认的本机订单和结算行。',
        };
      }
      throw Error(name);
    },
  };
  context.exports = context.module.exports;
  vm.runInNewContext(compiled, context);

  function render() {
    cursor = 0;
    tree = context.module.exports.SettlementPage(props);
    while (effects.length) effects.shift()();
    return tree;
  }
  async function settle() {
    for (let index = 0; index < 5; index++) {
      await flush();
      render();
    }
  }
  async function start() {
    render();
    await settle();
  }
  const field = (label) => {
    const found = nodes(
      tree,
      (node) => node.type === 'label' && text(node).startsWith(label),
    )[0];
    assert.ok(found, 'field ' + label);
    return nodes(found, (node) =>
      ['input', 'textarea', 'select'].includes(node.type),
    )[0];
  };
  function edit(label, value) {
    field(label).props.onChange({target: {value}});
    render();
  }
  function button(label) {
    const found = nodes(
      tree,
      (node) => node.type === 'button' && text(node) === label,
    )[0];
    assert.ok(found, 'button ' + label);
    return found;
  }
  function choose(file) {
    nodes(
      tree,
      (node) => node.type === 'input' && node.props.type === 'file',
    )[0].props.onChange({target: {files: [file]}});
    render();
  }
  return {
    start,
    settle,
    render,
    edit,
    field,
    button,
    choose,
    calls,
    get tree() {
      return tree;
    },
    setMode(value) {
      props.demo = value;
      render();
    },
  };
}

test('a scoped settlement is previewed, explicitly confirmed and reconciled into a visible HOLD', async () => {
  const h = harness();
  await h.start();
  h.edit('CSV 内容', 'entry_id,order_id\n');
  h.edit('店铺引用', 'synthetic-store');
  const form = nodes(
    h.tree,
    (node) => node.type === 'form' && node.props.onSubmit,
  )[0];
  form.props.onSubmit({preventDefault() {}});
  await h.settle();
  const preview = h.calls.find(
    (call) => call.name === 'commerce_settlement_preview',
  );
  assert.deepEqual(preview.args.scope, {
    platform: 'ozon',
    store_ref: 'synthetic-store',
    market: 'RU',
  });
  assert.equal(preview.args.synthetic, false);
  assert.match(text(h.tree), /待确认/);

  const checkbox = nodes(
    h.tree,
    (node) => node.type === 'input' && node.props.type === 'checkbox',
  )[0];
  checkbox.props.onChange({target: {checked: true}});
  h.render();
  h.button('确认本机导入').props.onClick();
  await h.settle();
  assert.ok(
    h.calls.some((call) => call.name === 'commerce_settlement_confirm'),
  );

  h.button('运行对账').props.onClick();
  await h.settle();
  const resultPanel = nodes(
    h.tree,
    (node) => node.type === 'section' && node.props.title === '对账结果 · HOLD',
  );
  assert.equal(resultPanel.length, 1);
  assert.match(text(h.tree), /尚未提供实际回款流水/);
  assert.match(text(h.tree), /10\.00/);
  assert.match(text(h.tree), /-22\.00/);
});

test('the latest file read wins and switching data mode clears its late result', async () => {
  const h = harness();
  await h.start();
  let resolveFirst;
  let resolveLatest;
  const first = {
    name: 'first.csv',
    size: 10,
    text: () => new Promise((resolve) => (resolveFirst = resolve)),
  };
  const latest = {
    name: 'latest.csv',
    size: 10,
    text: () => new Promise((resolve) => (resolveLatest = resolve)),
  };
  h.choose(first);
  h.choose(latest);
  resolveLatest('LATEST');
  await h.settle();
  assert.equal(h.field('CSV 内容').props.value, 'LATEST');
  resolveFirst('OLD');
  await h.settle();
  assert.equal(h.field('CSV 内容').props.value, 'LATEST');

  h.setMode(true);
  await h.settle();
  let resolveMode;
  const pending = {
    name: 'old-mode.csv',
    size: 10,
    text: () => new Promise((resolve) => (resolveMode = resolve)),
  };
  h.choose(pending);
  h.setMode(false);
  await h.settle();
  resolveMode('OLD MODE');
  await h.settle();
  assert.equal(h.field('CSV 内容').props.value, 'LATEST');
});
