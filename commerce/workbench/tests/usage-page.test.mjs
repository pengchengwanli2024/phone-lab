import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFile} from 'node:fs/promises';
import {transform} from 'esbuild';

const source = (await readFile(new URL('../src/usage-page.tsx', import.meta.url), 'utf8'))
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
const batch = (status) => ({
  id: 'usage-batch',
  sha256: 'b'.repeat(64),
  status,
  synthetic: false,
  filename: 'usage.csv',
  row_count: 1,
  valid_count: 1,
  accepted_count: status === 'preview' ? 0 : 1,
  duplicate_count: 0,
  quarantined_count: 0,
  preview: [
    {
      receipt_id: 'R1',
      row_number: 2,
      provider: 'OpenAI',
      model: 'gpt-test',
      observed_at: '2026-11-02T01:00:00+00:00',
      input_tokens: 100,
      output_tokens: 20,
      amount: '',
      currency: 'USD',
      source_ref: 'BILL-1',
    },
  ],
  quarantined: [],
  preview_truncated: false,
});
const summary = () => ({
  items: [
    {
      provider: 'OpenAI',
      model: 'gpt-test',
      currency: 'USD',
      receipts: 1,
      input_tokens: 100,
      output_tokens: 20,
      total_tokens: 120,
      known_cost: '0',
      known_cost_receipts: 0,
      unknown_cost_receipts: 1,
    },
  ],
  receipt_count: 1,
  unknown_cost_receipts: 1,
  notice: '费用只汇总账单中明确提供的金额；Token 数量不能推定金额。',
});

function harness() {
  const hooks = [];
  const effects = [];
  const calls = [];
  let cursor = 0;
  let tree;
  const props = {demo: false};
  const context = {
    module: {exports: {}},
    exports: {},
    React: {Fragment: 'fragment'},
    element: (type, props, ...children) => ({type, props: {...props, children}}),
    Button: 'button',
    Panel: 'section',
    Empty: 'empty',
    ErrorNotice: 'error',
    errorText: (error) => error.message,
    requestKey: (_keys, _kind, body) => JSON.stringify(body).slice(0, 40),
    useState: (initial) => {
      const index = cursor++;
      if (!(index in hooks)) hooks[index] = typeof initial === 'function' ? initial() : initial;
      return [
        hooks[index],
        (value) => {
          hooks[index] = typeof value === 'function' ? value(hooks[index]) : value;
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
      if (name === 'commerce_usage_list') return {items: []};
      if (name === 'commerce_usage_summary') return summary();
      if (name === 'commerce_usage_preview') return batch('preview');
      if (name === 'commerce_usage_confirm') return batch('confirmed');
      if (name === 'commerce_usage_get') return batch('confirmed');
      throw Error(name);
    },
  };
  context.exports = context.module.exports;
  vm.runInNewContext(compiled, context);

  function render() {
    cursor = 0;
    tree = context.module.exports.UsagePage(props);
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
    return nodes(found, (node) => ['input', 'textarea', 'select'].includes(node.type))[0];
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

test('usage receipts are previewed, explicitly confirmed and summarized by provider and model', async () => {
  const h = harness();
  await h.start();
  h.edit('CSV 内容', 'receipt_id,provider\n');
  const form = nodes(h.tree, (node) => node.type === 'form' && node.props.onSubmit)[0];
  form.props.onSubmit({preventDefault() {}});
  await h.settle();
  const preview = h.calls.find((call) => call.name === 'commerce_usage_preview');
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
  assert.ok(h.calls.some((call) => call.name === 'commerce_usage_confirm'));
  assert.match(text(h.tree), /OpenAI \/ gpt-test/);
  assert.match(text(h.tree), /100/);
  assert.match(text(h.tree), /20/);
  assert.match(text(h.tree), /1 条金额未知/);
  assert.match(text(h.tree), /第 2 行/);
  assert.doesNotMatch(text(h.tree), /\b0(?:\.00)? USD/);
});

test('the latest usage file wins when an older read resolves later', async () => {
  const h = harness();
  await h.start();
  let resolveFirst;
  let resolveLatest;
  h.choose({
    name: 'first.csv',
    size: 10,
    text: () => new Promise((resolve) => (resolveFirst = resolve)),
  });
  h.choose({
    name: 'latest.csv',
    size: 10,
    text: () => new Promise((resolve) => (resolveLatest = resolve)),
  });
  resolveLatest('LATEST');
  await h.settle();
  assert.equal(h.field('CSV 内容').props.value, 'LATEST');
  resolveFirst('OLD');
  await h.settle();
  assert.equal(h.field('CSV 内容').props.value, 'LATEST');
  assert.equal(h.field('文件名').props.value, 'latest.csv');
});

test('sample CSV is confined to demo and mode changes discard the old draft', async () => {
  const h = harness();
  await h.start();
  assert.doesNotMatch(text(h.tree), /填入合成示例/);
  h.setMode(true);
  await h.settle();
  h.button('填入合成示例').props.onClick();
  h.render();
  assert.match(h.field('CSV 内容').props.value, /BILL-1/);
  h.setMode(false);
  await h.settle();
  assert.doesNotMatch(text(h.tree), /填入合成示例/);
  assert.equal(h.field('CSV 内容').props.value, '');
  assert.equal(h.field('文件名').props.value, 'usage.csv');
});
