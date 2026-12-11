import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFile} from 'node:fs/promises';
import {transform} from 'esbuild';

const source = (await readFile(new URL('../src/delivery-page.tsx', import.meta.url), 'utf8'))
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
const draft = () => ({
  id: 'support-draft',
  status: 'local_review_recorded',
  draft: {
    kind: 'support',
    draft_sha256: 'a'.repeat(64),
    content: {fields: {reply: '合成回复正文'}},
  },
  preflight: {ready_for_local_review: true},
  order_context: {
    status: 'current',
    context: {
      scope: {demo: true, platform: 'ozon', store_id: 'synthetic-store', market: 'RU'},
      order: {id: 'SYN-1:1', order_id: 'SYN-1'},
    },
  },
});
const delivery = (status = 'ready_for_external_send', receipts = []) => ({
  id: 'delivery-1',
  sha256: 'b'.repeat(64),
  status,
  draft_id: 'support-draft',
  channel: 'feishu',
  channel_name: '飞书',
  recipient_ref: 'chat.synthetic-001',
  message: '合成回复正文',
  message_sha256: 'c'.repeat(64),
  created_at: 1796000000,
  receipts,
  external_transport: 'not_called',
  delivery_verified: false,
});

function harness() {
  const hooks = [];
  const effects = [];
  const calls = [];
  let cursor = 0;
  let tree;
  let current = null;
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
    errorText: (error) => error.message,
    requestKey: (keys, kind, body) => {
      const value = JSON.stringify([kind, body]);
      if (!keys.has(value)) keys.set(value, kind + '-key');
      return keys.get(value);
    },
    requestAnimationFrame: (callback) => { callback(); return 1; },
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
    useMemo: (factory) => factory(),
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
      if (name === 'commerce_business_list')
        return {drafts: [{id: 'support-draft', kind: 'support', status: 'local_review_recorded', scope: {store_ref: 'synthetic-store'}}]};
      if (name === 'commerce_channel_status')
        return {channels: [{id: 'feishu', name: '飞书', readiness: 'authorization_required', adapter_available: true, credentials_present: false, runtime_status: 'not_running', delivery_verified: false}]};
      if (name === 'commerce_message_delivery_list') return {items: []};
      if (name === 'commerce_business_get') return draft();
      if (name === 'commerce_message_delivery_prepare') {
        current = delivery();
        return current;
      }
      if (name === 'commerce_message_delivery_record_receipt') {
        current = delivery('sent', [{outcome: 'sent', observed_at: args.observed_at, external_id: args.external_id, evidence_ref: args.evidence_ref, delivery_verified: false}]);
        return current;
      }
      if (name === 'commerce_message_delivery_get') return delivery('sent', [{outcome: 'sent', observed_at: '2026-11-29T07:00:00Z', external_id: 'external-message-1', evidence_ref: 'channel-receipt-1', delivery_verified: false}]);
      throw Error(name);
    },
  };
  context.exports = context.module.exports;
  vm.runInNewContext(compiled, context);
  function render() {
    cursor = 0;
    tree = context.module.exports.DeliveryPage({demo: true});
    while (effects.length) effects.shift()();
    return tree;
  }
  async function settle() {
    for (let index = 0; index < 7; index++) {
      await flush();
      render();
    }
  }
  async function start() {
    render();
    await settle();
  }
  const label = (value) => {
    const found = nodes(
      tree,
      (node) => node.type === 'label' && text(node).startsWith(value),
    )[0];
    assert.ok(found, 'label ' + value);
    return nodes(found, (node) => ['input', 'select', 'textarea'].includes(node.type))[0];
  };
  const button = (value) => {
    const found = nodes(
      tree,
      (node) => node.type === 'button' && text(node) === value,
    )[0];
    assert.ok(found, 'button ' + value);
    return found;
  };
  const check = (labelText) =>
    nodes(
      tree,
      (node) =>
        node.type === 'label' &&
        text(node).includes(labelText) &&
        node.props.children,
    )
      .flatMap((node) => nodes(node, (child) => child.type === 'input' && child.props.type === 'checkbox'))[0];
  return {
    start,
    settle,
    render,
    label,
    button,
    check,
    calls,
    get tree() {
      return tree;
    },
  };
}

test('delivery prepares an exact reviewed reply and records an external receipt without sending', async () => {
  const h = harness();
  await h.start();
  assert.match(text(h.tree), /合成回复正文/);
  assert.match(text(h.tree), /本页不会调用飞书/);
  assert.equal(h.button('准备外部发送').props.disabled, true);
  h.label('脱敏接收引用').props.onChange({
    target: {value: 'chat.synthetic-001'},
  });
  h.render();
  h.check('我已核对准确草稿').props.onChange({target: {checked: true}});
  h.render();
  h.button('准备外部发送').props.onClick();
  await h.settle();
  const prepared = h.calls.find(
    (item) => item.name === 'commerce_message_delivery_prepare',
  );
  assert.deepEqual(prepared.args, {
    draft_id: 'support-draft',
    expected_draft_sha256: 'a'.repeat(64),
    channel: 'feishu',
    recipient_ref: 'chat.synthetic-001',
    confirmed: true,
    idempotency_key: 'delivery-key',
  });
  assert.equal(
    nodes(h.tree, (node) => node.type === 'section' && node.props.title === '发送清单 · 待外部发送').length,
    1,
  );
  h.label('外部消息标识').props.onChange({
    target: {value: 'external-message-1'},
  });
  h.render();
  h.label('回执依据').props.onChange({
    target: {value: 'channel-receipt-1'},
  });
  h.render();
  h.check('我确认这是外部渠道产生').props.onChange({
    target: {checked: true},
  });
  h.render();
  nodes(h.tree, (node) => node.type === 'form' && node.props.onSubmit)[0]
    .props.onSubmit({preventDefault() {}});
  await h.settle();
  const receipt = h.calls.find(
    (item) => item.name === 'commerce_message_delivery_record_receipt',
  );
  assert.equal(receipt.args.delivery_id, 'delivery-1');
  assert.equal(receipt.args.outcome, 'sent');
  assert.equal(receipt.args.external_id, 'external-message-1');
  assert.equal(receipt.args.evidence_ref, 'channel-receipt-1');
  assert.equal(
    nodes(h.tree, (node) => node.type === 'section' && node.props.title === '发送清单 · 已登记发送').length,
    1,
  );
  assert.match(text(h.tree), /未独立验证/);
});

test('a reloaded history row reopens the exact manifest and receipt through the read-only tool', async () => {
  const h = harness();
  await h.start();
  h.label('脱敏接收引用').props.onChange({target: {value: 'chat.synthetic-001'}});
  h.render();
  h.check('我已核对准确草稿').props.onChange({target: {checked: true}});
  h.render();
  h.button('准备外部发送').props.onClick();
  await h.settle();
  assert.equal(h.button('查看清单').props.disabled, false);
  h.button('查看清单').props.onClick();
  await h.settle();
  assert.ok(h.calls.some((item) => item.name === 'commerce_message_delivery_get' && item.args.delivery_id === 'delivery-1'));
  assert.match(text(h.tree), /已读取原发送清单和人工回执/);
  assert.match(text(h.tree), /external-message-1/);
});
