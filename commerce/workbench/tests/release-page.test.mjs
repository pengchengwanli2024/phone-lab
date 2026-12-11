import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFile} from 'node:fs/promises';
import {transform} from 'esbuild';

const source = (await readFile(new URL('../src/release-page.tsx', import.meta.url), 'utf8'))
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
const assessment = () => ({
  status: 'needs_license_static_and_install_validation',
  planned_owned_files: [
    {
      path: 'commerce/settlement_reconciliation.py',
      sha256: 'a'.repeat(64),
      public_base_state: 'absent',
    },
  ],
  transitive_python_files_checked: 40,
  missing_base_dependencies_outside_owned_scope: [],
  public_checkout_written: false,
  git_stage_or_commit: false,
  network_or_push: false,
  private_state_included: false,
  privacy_scan: 'limited_pattern_scan_passed',
  license_review: 'inventory_present_review_pending',
  static_data_and_optional_runtime_dependencies: 'inventory_present_review_pending',
  clean_install_verified: false,
  static_data_inventory: {
    status: 'inventory_present_review_pending',
    count: 2,
    bytes: 2048,
    metadata_status: 'clean',
    metadata_checked: true,
    metadata_reviewed: false,
    rights_reviewed: false,
    optional_runtime_reviewed: false,
  },
  optional_runtime_inventory: {
    status: 'declared_not_bundled_review_pending',
    components: [
      {id: 'node-build', label: 'Node.js build tools', distribution: 'external_required'},
    ],
    prohibited_artifacts: [],
    human_reviewed: false,
  },
  publish_ready: false,
  overall_project: 'partial',
  public_base_commit: 'b'.repeat(40),
  public_base_dirty: false,
  safety: {
    public_checkout_written: false,
    git_stage_or_commit: false,
    network_or_push: false,
    private_state_included: false,
  },
  dependency_inventory: {
    status: 'project_license_missing',
    manifests: ['commerce/workbench/package-lock.json'],
    project_license_files: [],
    third_party_notice: true,
    python_requirements: ['PyYAML==6.0.3'],
    node_inventory: [
      {
        manifest: 'commerce/workbench/package-lock.json',
        lockfile_version: 3,
        packages: 1008,
        license_metadata_present: 1006,
        missing_license_metadata: [],
        missing_license_metadata_count: 2,
        license_evidence_resolved_count: 1,
        license_evidence_unresolved_count: 1,
      },
    ],
    node_license_evidence: {
      status: 'present',
      packages: [
        {
          package: 'khroma',
          version: '2.1.0',
          license: 'MIT',
          hash_verified: true,
          reviewed: false,
        },
      ],
      files_verified: 1,
      independent_legal_approval: false,
    },
    license_reviewed: false,
    optional_runtime_reviewed: false,
    legal_approval: false,
  },
});

function harness(response = assessment()) {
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
    Badge: 'badge',
    Panel: 'section',
    Empty: 'empty',
    ErrorNotice: 'error',
    errorText: (error) => error.message,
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
      calls.push({name, args});
      if (typeof response === 'function') return response(name, args);
      if (name === 'commerce_release_preflight_get') return response;
      throw Error(name);
    },
  };
  context.exports = context.module.exports;
  vm.runInNewContext(compiled, context);
  function render() {
    cursor = 0;
    tree = context.module.exports.ReleasePage();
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
  return {
    start,
    settle,
    render,
    calls,
    get tree() {
      return tree;
    },
  };
}

test('release gaps, pending gates and read-only safety are visible', async () => {
  const h = harness();
  await h.start();
  const page = text(h.tree);
  assert.match(page, /尚未就绪/);
  assert.match(page, /需完成许可、静态数据与干净安装验收/);
  assert.match(page, /commerce\/settlement_reconciliation\.py/);
  assert.match(page, /公开基线缺失/);
  assert.match(page, /有限模式扫描通过，仍需独立隐私审阅/);
  assert.match(page, /项目许可证\s*尚未提供/);
  assert.match(page, /1008/);
  assert.match(page, /2 个 · 元数据检查通过，权利待审/);
  assert.match(page, /1 项 · 未随源码分发/);
  assert.match(page, /1 已匹配 · 1 待补/);
  assert.match(page, /写入公开副本否/);
  assert.match(page, /联网推送否/);
  assert.equal(h.calls.length, 1);
  assert.equal(h.calls[0].name, 'commerce_release_preflight_get');
});

test('a missing public baseline is explained without offering a write', async () => {
  const h = harness(() => {
    throw Error('release_public_base_missing');
  });
  await h.start();
  const page = text(h.tree);
  assert.match(page, /尚未找到带 Git 元数据的公开基线目录/);
  assert.doesNotMatch(page, /提交候选|推送公开/);
});

test('verified clean install does not imply privacy, legal or publish approval', async () => {
  const value = assessment();
  value.status = 'needs_license_static_and_independent_review';
  value.clean_install_verified = true;
  value.clean_install_evidence = {
    status: 'passed',
    verified: true,
    checked_at: '2026-11-29T00:00:00Z',
    network_used: true,
    reason: null,
  };
  const h = harness(value);
  await h.start();
  const page = text(h.tree);
  assert.match(page, /独立隐私\/法律审阅/);
  assert.match(page, /已验收 · 临时目录锁定依赖/);
  assert.match(page, /尚未就绪/);
  assert.doesNotMatch(page, /可进入人工发布审批/);
});
