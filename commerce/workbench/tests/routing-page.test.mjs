import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFile} from 'node:fs/promises';
import {transform} from 'esbuild';

const source = (await readFile(new URL('../src/routing-page.tsx', import.meta.url), 'utf8'))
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
const current = () => ({
  enabled: false,
  priority: ['dsh', 'hermes', 'codex'],
  revision: '0',
  hosts: [
    {
      id: 'dsh',
      name: 'Harness',
      eligible: true,
      available: true,
      provider: 'codex',
      model: 'synthetic',
      route_sha256: 'a'.repeat(64),
    },
    {
      id: 'hermes',
      name: 'Hermes',
      eligible: true,
      available: false,
      provider: 'codex',
      model: 'synthetic',
      route_sha256: 'b'.repeat(64),
    },
    {
      id: 'codex',
      name: 'Codex',
      eligible: false,
      available: false,
      provider: null,
      model: null,
      route_sha256: null,
    },
  ],
});

function harness({conflict = false} = {}) {
  const hooks = [];
  const effects = [];
  const calls = [];
  let cursor = 0;
  let tree;
  let saved = false;
  const context = {
    module: {exports: {}},
    exports: {},
    React: {Fragment: 'fragment'},
    element: (type, props, ...children) => ({type, props: {...props, children}}),
    Button: 'button',
    Panel: 'section',
    Badge: 'badge',
    Empty: 'empty',
    ErrorNotice: 'error',
    Icon: 'icon',
    errorText: (error) => error.message,
    crypto: {randomUUID: () => 'routing-key'},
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
      if (name === 'commerce_execution_routing_get') return current();
      if (name === 'commerce_execution_routing_configure') {
        if (conflict && !saved) {
          saved = true;
          throw Error('host_routing_revision_conflict');
        }
        return {
          ...current(),
          enabled: args.enabled,
          priority: args.priority,
          revision: 'c'.repeat(64),
        };
      }
      throw Error(name);
    },
  };
  context.exports = context.module.exports;
  vm.runInNewContext(compiled, context);

  function render() {
    cursor = 0;
    tree = context.module.exports.RoutingPage();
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
  const button = (label) => {
    const found = nodes(
      tree,
      (node) => node.type === 'button' && text(node) === label,
    )[0];
    assert.ok(found, 'button ' + label);
    return found;
  };
  const aria = (label) => {
    const found = nodes(
      tree,
      (node) => node.type === 'button' && node.props['aria-label'] === label,
    )[0];
    assert.ok(found, 'button ' + label);
    return found;
  };
  return {
    start,
    settle,
    render,
    button,
    aria,
    calls,
    get tree() {
      return tree;
    },
  };
}

test('only a changed, confirmed routing policy is saved with one stable request key', async () => {
  const h = harness();
  await h.start();
  const checks = nodes(
    h.tree,
    (node) => node.type === 'input' && node.props.type === 'checkbox',
  );
  assert.equal(checks.length, 2);
  checks[0].props.onChange({target: {checked: true}});
  h.render();
  h.aria('下调Harness').props.onClick();
  h.render();
  const updated = nodes(
    h.tree,
    (node) => node.type === 'input' && node.props.type === 'checkbox',
  );
  updated[1].props.onChange({target: {checked: true}});
  h.render();
  h.button('保存智能选端策略').props.onClick();
  await h.settle();
  const call = h.calls.find(
    (item) => item.name === 'commerce_execution_routing_configure',
  );
  assert.deepEqual(call.args.priority, ['hermes', 'dsh', 'codex']);
  assert.equal(call.args.enabled, true);
  assert.equal(call.args.confirmed, true);
  assert.equal(call.args.idempotency_key, 'routing-key');
  assert.match(text(h.tree), /智能选端已保存/);
});

test('a stale routing editor explains the conflict and refreshes on demand', async () => {
  const h = harness({conflict: true});
  await h.start();
  const checks = nodes(
    h.tree,
    (node) => node.type === 'input' && node.props.type === 'checkbox',
  );
  checks[0].props.onChange({target: {checked: true}});
  h.render();
  nodes(h.tree, (node) => node.type === 'input' && node.props.type === 'checkbox')[1]
    .props.onChange({target: {checked: true}});
  h.render();
  h.button('保存智能选端策略').props.onClick();
  await h.settle();
  assert.match(text(h.tree), /配置已被其它窗口更新/);
  h.button('刷新状态').props.onClick();
  await h.settle();
  assert.equal(
    h.calls.filter((item) => item.name === 'commerce_execution_routing_get').length,
    2,
  );
});
