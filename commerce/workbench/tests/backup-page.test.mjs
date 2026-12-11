import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFile} from 'node:fs/promises';
import {transform} from 'esbuild';

const source = (await readFile(new URL('../src/backup-page.tsx', import.meta.url), 'utf8'))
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
const status = () => ({
  backups: [
    {
      file: 'commerce-1700000000000000000.sqlite',
      bytes: 4096,
      modified_at: 1700000000,
      verified_name: true,
      kind: 'manual',
    },
  ],
  last_restore_drill: null,
  commands: [],
  scope: 'database_only',
  database_only: true,
  credentials_knowledge_media_included: false,
  full_private_asset_migration: {
    available: true,
    command: 'python3 commerce/state_migration.py pack SOURCE DESTINATION',
    ui_execution: false,
    requires_private_target_and_manual_scope: true,
  },
  external_execution_allowed: false,
});

function harness() {
  const hooks = [];
  const effects = [];
  const calls = [];
  let cursor = 0;
  let tree;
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
      const fingerprint = JSON.stringify([kind, body]);
      if (!keys.has(fingerprint)) keys.set(fingerprint, kind + '-key');
      return keys.get(fingerprint);
    },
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
      if (name === 'commerce_backup_status') return status();
      if (name === 'commerce_backup_create') {
        return {
          status: 'backed_up',
          command_status: 'completed',
          file: 'commerce-1700000000000000000.sqlite',
          integrity: 'ok',
          scope: 'database_only',
        };
      }
      if (name === 'commerce_backup_restore_drill') {
        return {
          status: 'passed',
          scope: 'database_only',
          backup: args.backup_file,
          live_state_written: false,
          network_used: false,
        };
      }
      throw Error(name);
    },
  };
  context.exports = context.module.exports;
  vm.runInNewContext(compiled, context);
  function render() {
    cursor = 0;
    tree = context.module.exports.BackupPage();
    while (effects.length) effects.shift()();
    return tree;
  }
  async function settle() {
    for (let index = 0; index < 6; index++) {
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
  return {
    start,
    settle,
    render,
    button,
    calls,
    get tree() {
      return tree;
    },
  };
}

test('database backup and restore drill require one explicit local confirmation', async () => {
  const h = harness();
  await h.start();
  assert.match(text(h.tree), /仅数据库/);
  assert.match(text(h.tree), /commerce-1700000000000000000.sqlite/);
  assert.equal(h.button('创建数据库备份').props.disabled, true);
  assert.equal(h.button('运行隔离恢复演练').props.disabled, true);
  const checkbox = nodes(
    h.tree,
    (node) => node.type === 'input' && node.props.type === 'checkbox',
  )[0];
  checkbox.props.onChange({target: {checked: true}});
  h.render();
  h.button('创建数据库备份').props.onClick();
  await h.settle();
  const create = h.calls.find((item) => item.name === 'commerce_backup_create');
  assert.deepEqual(create.args, {confirmed: true, idempotency_key: 'create-key'});
  assert.match(text(h.tree), /数据库备份已创建并通过完整性检查/);
  assert.match(text(h.tree), /backed_up/);
  const checks = nodes(
    h.tree,
    (node) => node.type === 'input' && node.props.type === 'checkbox',
  );
  checks[0].props.onChange({target: {checked: true}});
  h.render();
  h.button('运行隔离恢复演练').props.onClick();
  await h.settle();
  const drill = h.calls.find(
    (item) => item.name === 'commerce_backup_restore_drill',
  );
  assert.deepEqual(drill.args, {
    backup_file: 'commerce-1700000000000000000.sqlite',
    confirmed: true,
    idempotency_key: 'drill-key',
  });
  assert.match(text(h.tree), /隔离恢复已通过/);
  assert.match(text(h.tree), /passed/);
  assert.match(text(h.tree), /本页不执行该命令/);
});
