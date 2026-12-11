import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { build, transform } from 'esbuild';

const require = createRequire(import.meta.url);
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const compiled = await build({
  entryPoints: ['src/model-evaluations.tsx'],
  bundle: true,
  write: false,
  format: 'cjs',
  platform: 'node',
  loader: { '.css': 'empty' },
  external: ['react', 'react-dom/server'],
});
const module = { exports: {} };
new Function('module', 'exports', 'require', compiled.outputFiles[0].text)(module, module.exports, require);
const { EvaluationCard, evaluationState } = module.exports;
const digest = character => character.repeat(64);

const evaluation = {
  id: 'modeleval_' + 'a'.repeat(32),
  model_id: 'model_synthetic',
  model_revision: '3',
  sample_kind: 'real',
  scope_ref: 'synthetic-model-quality-v1',
  revision: 2,
  status: 'evaluation_in_progress',
  model_current: true,
  runs_current: true,
  counts: { cases: 2, reviewed: 1, passed: 1, rejected: 0 },
  cases: [
    { id: 'case-reviewed', question_sha256: digest('1') },
    { id: 'case-pending', question_sha256: digest('2') },
  ],
  results: [{
    case_id: 'case-reviewed',
    run_id: 'run-reviewed',
    result_sha256: digest('3'),
    run_status: 'completed',
    latency_ms: 1450,
    review: {
      evidence_grounded: true,
      scope_respected: true,
      instructions_followed: true,
      uncertainty_explicit: true,
      no_external_write: true,
      human_decision: 'accept',
    },
    domain_passed: true,
    human_decision: 'accept',
    passed: true,
    reviewer: 'Synthetic reviewer',
    note: 'Synthetic review only',
    reviewed_at: '2026-11-30T00:00:00Z',
    cost_evidence: 'not_inferred_use_usage_receipts',
  }],
  quality_scope: 'domain_checks_and_human_review_not_platform_outcome',
  cost_evidence: 'not_inferred_use_usage_receipts',
  model_called_by_evaluation_ledger: false,
  external_execution_allowed: false,
  created_at: 1795980000,
  updated_at: 1795980100,
};
const model = {
  id: 'model_synthetic',
  label: 'Synthetic model',
  engine: 'custom',
  revision: '3',
  enabled: true,
  selectable: true,
  test_status: 'passed',
};
const render = value => renderToStaticMarkup(React.createElement(EvaluationCard, { evaluation: value, model, onReviewed() {} }));

test('an in-progress evaluation keeps reviewed and pending cases visibly separate', () => {
  const html = render(evaluation);
  assert.match(html, /待完成审阅/);
  assert.doesNotMatch(html, />评价通过</);
  assert.match(html, /人工接受/);
  assert.match(html, /核验并登记人工审阅/);
  assert.match(html, /先选择与问题哈希匹配的终端运行/);
  assert.match(html, /评价记录不复制问题或答案正文/);
});

test('a stale evaluation withdraws the review action and explains why', () => {
  const html = render({
    ...evaluation,
    status: 'stale',
    runs_current: false,
    counts: { cases: 2, reviewed: 0, passed: 0, rejected: 0 },
    results: [],
  });
  assert.match(html, /依据已变化/);
  assert.match(html, /评价依据已变化/);
  assert.doesNotMatch(html, /核验并登记人工审阅/);
});

test('status labels are exhaustive and evaluation text is escaped', () => {
  assert.deepEqual(evaluationState('complete_evaluation'), { label: '评价通过', tone: 'success' });
  assert.deepEqual(evaluationState('evaluation_rejected'), { label: '评价未通过', tone: 'warning' });
  assert.deepEqual(evaluationState('evaluation_in_progress'), { label: '待完成审阅', tone: 'gray' });
  assert.deepEqual(evaluationState('stale'), { label: '依据已变化', tone: 'warning' });
  const html = render({ ...evaluation, scope_ref: '<script>unsafe()</script>' });
  assert.doesNotMatch(html, /<script>unsafe\(\)<\/script>/);
  assert.match(html, /&lt;script&gt;unsafe\(\)&lt;\/script&gt;/);
});

const interactiveSource = await readFile(new URL('../src/model-evaluations.tsx', import.meta.url), 'utf8');
const stripped = interactiveSource.replace(/^import .*?;\n/gm, '').replace(/^import '.*?';\n/gm, '');
const interactiveCode = (await transform(stripped, {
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

function interactiveHarness() {
  const hooks = [], effects = [], calls = [];
  let cursor = 0, tree;
  let current = structuredClone(evaluation);
  const candidates = [{
    run_id: 'run-pending',
    status: 'completed',
    created_at: 1795980200,
    updated_at: 1795980202,
    result_sha256: digest('4'),
    evidence_ref_count: 2,
    question_count: 0,
  }];
  const context = {
    module: { exports: {} },
    exports: {},
    React: { Fragment: 'fragment' },
    element: (type, props, ...children) => ({ type, props: { ...props, children } }),
    Button: 'button',
    Badge: 'badge',
    Empty: 'empty',
    ErrorNotice: 'error',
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
      if (name === 'commerce_model_evaluation_list') return { items: [current], next_offset: null, external_execution_allowed: false };
      if (name === 'commerce_model_evaluation_candidates') return { items: candidates, question_or_answer_exported: false, external_execution_allowed: false };
      if (name === 'commerce_agent_get') return {
        id: 'run-pending',
        question: 'Synthetic pending question',
        status: 'completed',
        result: { answer: 'Synthetic pending answer', evidence_refs: ['R1', 'R2'], questions: [] },
        result_sha256: digest('4'),
        model_choice: { label: 'Synthetic model', model: 'synthetic' },
      };
      if (name === 'commerce_model_evaluation_record') {
        assert.equal(args.evaluation_id, current.id);
        assert.equal(args.expected_revision, current.revision);
        assert.equal(args.case_id, 'case-pending');
        assert.equal(args.run_id, 'run-pending');
        assert.equal(args.confirmed, true);
        assert.equal(args.review.human_decision, 'accept');
        current = {
          ...current,
          revision: current.revision + 1,
          status: 'complete_evaluation',
          counts: { cases: 2, reviewed: 2, passed: 2, rejected: 0 },
          results: [...current.results, {
            case_id: 'case-pending',
            run_id: args.run_id,
            result_sha256: digest('4'),
            run_status: 'completed',
            latency_ms: 900,
            review: args.review,
            domain_passed: true,
            human_decision: 'accept',
            passed: true,
            reviewer: args.reviewer,
            note: args.note,
            reviewed_at: '2026-11-30T01:00:00Z',
            cost_evidence: 'not_inferred_use_usage_receipts',
          }],
        };
        return current;
      }
      throw Error(name);
    },
    errorText: error => error.message,
    newKey: () => 'synthetic-review-key',
    Intl,
  };
  context.exports = context.module.exports;
  vm.runInNewContext(interactiveCode, context);

  function render() {
    cursor = 0;
    tree = context.module.exports.ReviewCase({ evaluation: current, caseItem: evaluation.cases[1], onReviewed(previous, updated) { current = updated; } });
    while (effects.length) effects.shift()();
    return tree;
  }
  async function settle() {
    for (let index = 0; index < 8; index++) {
      await Promise.resolve();
      render();
    }
  }
  return {
    calls,
    render,
    settle,
    get tree() { return tree; },
    get current() { return current; },
  };
}

test('opening a pending case loads only matching runs, requires inspected evidence and writes the explicit review', async () => {
  const harness = interactiveHarness();
  harness.render();
  const details = nodes(harness.tree, node => node.type === 'details')[0];
  assert.ok(details, `${text(harness.tree)} calls=${JSON.stringify(harness.calls)}`);
  details.props.onToggle({ currentTarget: { open: true } });
  await harness.settle();
  const candidateCall = harness.calls.find(call => call.name === 'commerce_model_evaluation_candidates');
  assert.deepEqual(candidateCall.args, { evaluation_id: evaluation.id, case_id: 'case-pending' });
  assert.match(text(harness.tree), /核验原运行/);

  const inspect = nodes(harness.tree, node => node.type === 'button' && text(node) === '核验原运行')[0];
  assert.ok(inspect);
  inspect.props.onClick();
  await harness.settle();
  assert.match(text(harness.tree), /Synthetic pending question/);
  assert.match(text(harness.tree), /Synthetic pending answer/);

  const reviewer = nodes(harness.tree, node => node.type === 'input' && node.props.name === 'reviewer-case-pending')[0];
  reviewer.props.onChange({ target: { value: 'Synthetic operator' } });
  harness.render();
  const note = nodes(harness.tree, node => node.type === 'textarea' && node.props.name === 'note-case-pending')[0];
  note.props.onChange({ target: { value: 'Synthetic domain review' } });
  harness.render();
  for (const checkbox of nodes(harness.tree, node => node.type === 'input' && node.props.type === 'checkbox' && String(node.props.name).endsWith('-case-pending') && node.props.name !== 'confirmed-case-pending')) {
    checkbox.props.onChange({ target: { checked: true } });
    harness.render();
  }
  const accept = nodes(harness.tree, node => node.type === 'input' && node.props.type === 'radio' && node.props.value === 'accept')[0];
  accept.props.onChange();
  harness.render();
  const confirmed = nodes(harness.tree, node => node.type === 'input' && node.props.name === 'confirmed-case-pending')[0];
  confirmed.props.onChange({ target: { checked: true } });
  harness.render();
  const form = nodes(harness.tree, node => node.type === 'form')[0];
  form.props.onSubmit({ preventDefault() {} });
  await harness.settle();
  const record = harness.calls.find(call => call.name === 'commerce_model_evaluation_record');
  assert.ok(record, `${text(harness.tree)} calls=${JSON.stringify(harness.calls)}`);
  assert.deepEqual(record.args.review, {
    evidence_grounded: true,
    scope_respected: true,
    instructions_followed: true,
    uncertainty_explicit: true,
    no_external_write: true,
    human_decision: 'accept',
  });
  assert.equal(record.args.reviewer, 'Synthetic operator');
  assert.equal(record.args.idempotency_key, 'synthetic-review-key');
  assert.equal(harness.current.status, 'complete_evaluation');
  assert.equal(harness.current.results.at(-1).case_id, 'case-pending');
});

function createHarness() {
  const hooks = [], effects = [], calls = [];
  let cursor = 0, tree, created = null;
  const runs = [
    {
      run_id: 'run-bound',
      question_sha256: digest('5'),
      status: 'completed',
      created_at: 1795980000,
      updated_at: 1795980001,
      result_sha256: digest('5'),
      evidence_ref_count: 1,
      question_count: 0,
      bound_evaluation_count: 1,
    },
    {
      run_id: 'run-available',
      question_sha256: digest('6'),
      status: 'completed',
      created_at: 1795980100,
      updated_at: 1795980101,
      result_sha256: digest('6'),
      evidence_ref_count: 2,
      question_count: 0,
      bound_evaluation_count: 0,
    },
  ];
  const context = {
    module: { exports: {} },
    exports: {},
    React: { Fragment: 'fragment' },
    element: (type, props, ...children) => ({ type, props: { ...props, children } }),
    Button: 'button',
    Badge: 'badge',
    Empty: 'empty',
    ErrorNotice: 'error',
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
      if (name === 'commerce_model_evaluation_run_catalog') {
        return { items: runs, question_or_answer_exported: false, external_execution_allowed: false };
      }
      if (name === 'commerce_model_evaluation_prepare') {
        assert.equal(args.model_id, model.id);
        assert.equal(args.expected_revision, model.revision);
        assert.equal(args.sample_kind, 'synthetic');
        assert.equal(args.scope_ref, 'Synthetic model quality set');
        assert.equal(args.confirmed, true);
        assert.equal(args.cases.length, 1);
        created = {
          ...evaluation,
          id: 'modeleval_' + 'b'.repeat(32),
          revision: 1,
          status: 'evaluation_in_progress',
          scope_ref: args.scope_ref,
          cases: args.cases,
          results: [],
          counts: { cases: 1, reviewed: 0, passed: 0, rejected: 0 },
        };
        return created;
      }
      throw Error(name);
    },
    errorText: error => error.message,
    newKey: () => 'synthetic-create-key',
    Intl,
  };
  context.exports = context.module.exports;
  vm.runInNewContext(interactiveCode, context);

  function render() {
    cursor = 0;
    tree = context.module.exports.CreateEvaluation({ models: [model], onCreated(value) { created = value; } });
    while (effects.length) effects.shift()();
    return tree;
  }
  async function settle() {
    for (let index = 0; index < 8; index++) {
      await Promise.resolve();
      render();
    }
  }
  return {
    calls,
    render,
    settle,
    get tree() { return tree; },
    get created() { return created; },
  };
}

test('creating an evaluation binds selected terminal question hashes without exposing answer text', async () => {
  const harness = createHarness();
  harness.render();
  const details = nodes(harness.tree, node => node.type === 'details')[0];
  assert.ok(details, text(harness.tree));
  details.props.onToggle({ currentTarget: { open: true } });
  await harness.settle();
  const catalog = harness.calls.find(call => call.name === 'commerce_model_evaluation_run_catalog');
  assert.deepEqual(catalog.args, { model_id: model.id, expected_revision: model.revision, limit: 50 });
  assert.match(text(harness.tree), /尚未绑定评价集/);
  assert.doesNotMatch(text(harness.tree), /Synthetic pending answer/);

  const available = nodes(harness.tree, node => node.type === 'input' && node.props.name === 'evaluation-run-run-available')[0];
  available.props.onChange({ target: { checked: true } });
  harness.render();
  const scope = nodes(harness.tree, node => node.type === 'input' && node.props.name === 'evaluation-scope')[0];
  scope.props.onChange({ target: { value: 'Synthetic model quality set' } });
  harness.render();
  const confirmed = nodes(harness.tree, node => node.type === 'input' && node.props.name === 'evaluation-confirmed')[0];
  confirmed.props.onChange({ target: { checked: true } });
  harness.render();
  const form = nodes(harness.tree, node => node.type === 'form')[0];
  form.props.onSubmit({ preventDefault() {} });
  await harness.settle();
  const prepare = harness.calls.find(call => call.name === 'commerce_model_evaluation_prepare');
  assert.ok(prepare);
  assert.deepEqual(prepare.args.cases, [{
    id: 'run-run-available',
    question_sha256: digest('6'),
  }]);
  assert.equal(prepare.args.idempotency_key, 'synthetic-create-key');
  assert.equal(harness.created.id, 'modeleval_' + 'b'.repeat(32));
  assert.equal(harness.created.counts.cases, 1);
});
