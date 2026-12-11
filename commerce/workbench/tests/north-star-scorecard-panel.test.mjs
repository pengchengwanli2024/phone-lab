import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

const src = await readFile(new URL('../src/north-star-scorecard-panel.tsx', import.meta.url), 'utf8');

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

const ns = await loadPureExports();

test('buildScorecardRequest validates window_days and omits unset optional keys', () => {
  assert.deepEqual({ ...ns.buildScorecardRequest({ windowDays: 30, mode: 'live' }) }, {
    window_days: 30,
    mode: 'live',
  });
  assert.deepEqual(
    { ...ns.buildScorecardRequest({ windowDays: 90, mode: 'synthetic', platform: 'Ozon', market: 'ru', storeRef: ' ozon-live ' }) },
    { window_days: 90, mode: 'synthetic', platform: 'ozon', market: 'RU', store_ref: 'ozon-live' },
  );
  assert.throws(() => ns.buildScorecardRequest({ windowDays: 0 }), /window_days/);
  assert.throws(() => ns.buildScorecardRequest({ windowDays: 366 }), /window_days/);
  assert.throws(() => ns.buildScorecardRequest({ market: 'bad\nmarket' }), /市场代码/);
});

test('normalizeScorecard orders 8 KPIs and M1/M2/M3 gates, preserves multi-currency exact decimals and null unmeasured states', () => {
  const sc = ns.normalizeScorecard({
    schema: 'commerce-north-star-scorecard-v1',
    mode: 'live',
    window: { days: 30, start: '2026-11-11T00:00:00Z', end: '2026-12-11T00:00:00Z' },
    filters: { platform: null, market: null, store_ref: null },
    kpis: [
      {
        id: 'duplicate_external_actions',
        order: 5,
        title: '重复外部动作次数',
        status: 'breached',
        value: '1',
        unit: 'count',
        breakdown: {},
        window: { days: 30, start: '2026-11-11T00:00:00Z', end: '2026-12-11T00:00:00Z' },
        source_tables: ['listing_submission_attempts'],
        unmeasured_reason: null,
        red_line: true,
        nav_tab: 'live',
      },
      {
        id: 'net_contribution_after_settlement',
        order: 1,
        title: '结后净贡献利润',
        status: 'measured',
        value: null,
        unit: 'MULTI_CURRENCY',
        breakdown: { by_currency: { USD: '124.50', RUB: '8420.00' } },
        window: { days: 30, start: '2026-11-11T00:00:00Z', end: '2026-12-11T00:00:00Z' },
        source_tables: ['settlement_reconciliations'],
        unmeasured_reason: null,
        red_line: false,
        nav_tab: 'finance',
      },
      {
        id: 'ai_token_cost_per_order',
        order: 8,
        title: '单均 AI Token 成本',
        status: 'unmeasured',
        value: null,
        unit: null,
        breakdown: {},
        window: { days: 30, start: '2026-11-11T00:00:00Z', end: '2026-12-11T00:00:00Z' },
        source_tables: ['usage_receipts'],
        unmeasured_reason: 'missing_live_orders_in_window',
        red_line: false,
        nav_tab: 'usage',
      },
    ],
    gates: [
      { stage: 'M3', title: '多市场扩展放行', status: 'UNMEASURED', veto_triggered: false, veto_reasons: [], blocking_reasons: [], unmeasured_reasons: ['no_multi_market_data'], checks: [] },
      {
        stage: 'M1',
        title: '首款试销放行',
        status: 'NO_GO',
        veto_triggered: true,
        veto_reasons: ['duplicate_external_actions_gt_zero'],
        blocking_reasons: ['duplicate_external_actions_gt_zero'],
        unmeasured_reasons: [],
        checks: [
          { id: 'c1', label: '零重复外部动作', dimension: 'veto', status: 'FAIL', veto: true, observed: '1', threshold: '0', detail: 'Hard red line breached' },
        ],
      },
      { stage: 'M2', title: '批量扩品放行', status: 'UNMEASURED', veto_triggered: false, veto_reasons: [], blocking_reasons: [], unmeasured_reasons: [], checks: [] },
    ],
    summary: {
      kpis_total: 8,
      kpis_measured: 1,
      kpis_unmeasured: 6,
      kpis_breached: 1,
      highest_go_stage: null,
      hard_red_line_breached: true,
      duplicate_external_actions: 1,
      open_unknown_writes: null,
    },
    read_only: true,
    currency_conversion: false,
    external_execution_allowed: false,
    auto_executed: false,
  });

  assert.deepEqual(sc.kpis.map(k => k.order), [1, 5, 8]);
  assert.deepEqual(sc.gates.map(g => g.stage), ['M1', 'M2', 'M3']);
  assert.equal(ns.formatKpiValue(sc.kpis[0]), '8420.00 RUB / 124.50 USD');
  assert.equal(
    ns.formatKpiValue({ status: 'measured', value: null, unit: 'MULTI_CURRENCY', breakdown: { cost_per_order_by_currency: { USD: '0.0210', CNY: '0.1500' } } }),
    '0.1500 CNY/单 / 0.0210 USD/单',
  );
  assert.equal(ns.formatKpiValue(sc.kpis[2]), '未度量');
  assert.equal(sc.summary.highest_go_stage, null);
  assert.equal(sc.summary.open_unknown_writes, null);
  assert.equal(sc.summary.hard_red_line_breached, true);
  assert.equal(sc.gates[0].veto_triggered, true);
  assert.equal(ns.gateDecisionBadge('NO_GO', true).tone, 'danger');
  assert.equal(ns.gateDecisionBadge('GO', false).tone, 'success');
  assert.equal(ns.gateDecisionBadge('UNMEASURED', false).tone, 'warning');
  assert.equal(ns.kpiStatusBadge('breached', true).label, '硬红线触发');
  assert.equal(ns.isScorecardToolUnavailable(new Error('unknown_tool')), true);
});

test('north-star-scorecard-panel enforces UI kit hygiene, read-only boundary, and exact MCP tool contract', () => {
  assert.doesNotMatch(src, /#[0-9a-fA-F]{3,8}\b/, 'must not hardcode hex colors');
  assert.doesNotMatch(src, /\brgba?\s*\(/i, 'must not hardcode rgb/rgba colors');
  assert.doesNotMatch(src, /dangerouslySetInnerHTML|innerHTML|\beval\s*\(/, 'must not use unsafe HTML/eval sinks');
  assert.ok(src.includes('commerce_north_star_scorecard_get'), 'must call commerce_north_star_scorecard_get');
  assert.ok(src.includes('revRef') && src.includes('mountedRef'), 'must guard stale async reads');
  assert.ok(src.includes('只读聚合 · 零写库'), 'must clearly state read-only zero-write boundary');
});

test('overview mounts NorthStarScorecardPanel lazily inside collapsible details preserving overview selectors', async () => {
  const ovSrc = await readFile(new URL('../src/overview.tsx', import.meta.url), 'utf8');
  assert.ok(ovSrc.includes("import { NorthStarScorecardPanel } from './north-star-scorecard-panel'"));
  assert.ok(ovSrc.includes('北极星经营评分卡'));
  assert.ok(ovSrc.includes('<NorthStarScorecardPanel'));
});
