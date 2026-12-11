import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

const src = await readFile(new URL('../src/m1-cockpit-panel.tsx', import.meta.url), 'utf8');

async function loadPureExports() {
  const stripped = src
    .split('\n')
    .filter(line => !line.startsWith('import '))
    .join('\n');
  const { code } = await transform(stripped, { loader: 'tsx', format: 'cjs', target: 'es2022' });
  const mod = { exports: {} };
  const ctx = vm.createContext({
    exports: mod.exports,
    module: mod,
    React: { createElement() { return null; }, Fragment: Symbol('Fragment') },
    useCallback: fn => fn,
    useEffect() {},
    useRef: v => ({ current: v }),
    useState: init => [typeof init === 'function' ? init() : init, () => {}],
    api: async () => ({}),
    errorMessage: e => (e instanceof Error ? e.message : String(e ?? '')),
    errorText: e => String(e ?? ''),
    Badge() { return null; },
    Button() { return null; },
    Empty() { return null; },
    ErrorNotice() { return null; },
    Panel() { return null; },
  });
  vm.runInContext(code, ctx);
  return mod.exports;
}

const m1 = await loadPureExports();

test('normalizeM1Cockpit orders 7 stages deterministically and maps statuses cleanly', () => {
  const data = m1.normalizeM1Cockpit({
    schema: 'commerce-m1-trial-cockpit-v1',
    market_id: 'ozon_ru',
    fulfillment_mode: 'OGL',
    case_id: 'case-real-1',
    selected_case: { case_id: 'case-real-1', name: 'Synthetic M1 SKU', platform: 'ozon', market: 'RU', store_ref: 'ozon-live', synthetic: false },
    case_synthetic: false,
    overall_status: 'BLOCKED',
    completed_stages: 2,
    total_stages: 7,
    stages: [
      { id: 'price_floor_guard', order: 6, title: '底价锁检查', status: 'HOLD', detail: '未锁定', blockers: ['missing_guard'], nav_tab: 'live' },
      { id: 'evidence_and_competitors', order: 1, title: '证据与竞品', status: 'READY', detail: '已核对 2 家竞品', blockers: [], nav_tab: 'workspace', evidence_sha256: 'a'.repeat(64) },
      { id: 'listing_submission', order: 5, title: '单品上架探针', status: 'BLOCKED', detail: '存在未知回执', blockers: ['unknown_outcome'], nav_tab: 'listing' },
    ],
    next_action: { stage_id: 'listing_submission', title: '单品上架探针', nav_tab: 'listing', reason: '需先核对未知回执' },
    candidates: [{ case_id: 'case-real-1', name: 'Synthetic M1 SKU', synthetic: false }],
    external_execution_allowed: false,
    auto_executed: false,
  });
  assert.equal(data.overall_status, 'BLOCKED');
  assert.equal(data.case_name, 'Synthetic M1 SKU');
  assert.equal(data.case_synthetic, false);
  assert.equal(data.completed_stages, 2);
  assert.equal(data.total_stages, 7);
  assert.deepEqual(data.stages.map(s => s.order), [1, 5, 6]);
  assert.equal(data.next_action?.nav_tab, 'listing');
  assert.equal(data.external_execution_allowed, false);
  assert.equal(data.auto_executed, false);
});

test('status badge helpers and fallback detection cover all M1 states', () => {
  assert.equal(m1.overallStatusBadge('READY_FOR_M1').tone, 'success');
  assert.equal(m1.overallStatusBadge('IN_PROGRESS').tone, 'blue');
  assert.equal(m1.overallStatusBadge('BLOCKED').tone, 'danger');
  assert.equal(m1.overallStatusBadge('NO_CANDIDATE').tone, 'gray');
  assert.equal(m1.stageStatusBadge('READY').tone, 'success');
  assert.equal(m1.stageStatusBadge('HOLD').tone, 'warning');
  assert.equal(m1.stageStatusBadge('BLOCKED').tone, 'danger');
  assert.equal(m1.stageStatusBadge('NOT_STARTED').tone, 'gray');
  assert.equal(m1.isM1ToolUnavailable(new Error('unknown_tool')), true);
});

test('m1-cockpit-panel enforces UI kit hygiene, read-only boundary, and exact MCP tool contract', () => {
  assert.doesNotMatch(src, /#[0-9a-fA-F]{3,8}\b/, 'must not hardcode hex colors');
  assert.doesNotMatch(src, /\brgba?\s*\(/i, 'must not hardcode rgb/rgba colors');
  assert.doesNotMatch(src, /dangerouslySetInnerHTML|innerHTML|\beval\s*\(/, 'must not use unsafe HTML/eval sinks');
  assert.ok(src.includes('commerce_m1_trial_cockpit_get'), 'must call commerce_m1_trial_cockpit_get');
  assert.ok(src.includes('revRef') && src.includes('mountedRef'), 'must guard stale async reads');
  assert.ok(src.includes('只读汇总 · 不自动执行外部动作'), 'must clearly state read-only boundary');
});

test('overview mounts M1CockpitPanel lazily inside collapsible details preserving overview selectors', async () => {
  const ovSrc = await readFile(new URL('../src/overview.tsx', import.meta.url), 'utf8');
  assert.ok(ovSrc.includes("import { M1CockpitPanel } from './m1-cockpit-panel'"));
  assert.ok(ovSrc.includes('M1 首款试销驾驶舱'));
  assert.ok(ovSrc.includes('<M1CockpitPanel'));
});
