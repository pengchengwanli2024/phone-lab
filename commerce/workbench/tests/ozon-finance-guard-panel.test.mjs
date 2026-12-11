import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

const src = await readFile(new URL('../src/ozon-finance-guard-panel.tsx', import.meta.url), 'utf8');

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
    newKey: () => 'synthetic-lock-key',
    Badge() { return null; },
    Button() { return null; },
    Dialog() { return null; },
    Empty() { return null; },
    ErrorNotice() { return null; },
    Panel() { return null; },
  });
  vm.runInContext(code, ctx);
  return mod.exports;
}

const og = await loadPureExports();

test('exact decimal comparison & summarizeAccrualLines avoid float drift across categories', () => {
  assert.equal(og.compareExactDecimals('0.10', '0.1'), 0);
  assert.equal(og.compareExactDecimals('199.99', '200.00'), -1);
  assert.equal(og.compareExactDecimals('1e5', '100000'), null); // scientific notation rejected

  const summary = og.summarizeAccrualLines([
    { entry_id: '1', category: 'sale', amount: '100.10', currency: 'RUB' },
    { entry_id: '2', category: 'commission', amount: '-15.20', currency: 'RUB' },
    { entry_id: '3', category: 'fulfillment', amount: '-10.30', currency: 'RUB' },
    { entry_id: '4', category: 'advertising', amount: '-5.40', currency: 'RUB' },
    { entry_id: '5', category: 'return', amount: '-0.20', currency: 'RUB' },
  ]);
  assert.equal(summary.length, 1);
  assert.equal(summary[0].currency, 'RUB');
  assert.equal(summary[0].categories.sale, '100.10');
  assert.equal(summary[0].categories.commission, '-15.20');
  assert.equal(summary[0].categories.fulfillment, '-10.30');
  assert.equal(summary[0].net_payout, '69.00');
});

test('validateAccrualWindow enforces YYYY-MM-DD and <= 31 days window', () => {
  assert.equal(og.validateAccrualWindow('2026-11-01', '2026-11-30'), null);
  assert.ok(og.validateAccrualWindow('2026-12-01', '2026-11-01'));
  assert.ok(og.validateAccrualWindow('2026-10-01', '2026-12-01'));
  assert.ok(og.validateAccrualWindow('2026-02-31', '2026-03-02'));
  assert.ok(og.validateAccrualWindow('bad-date', '2026-11-01'));
});

test('validateLockDraft and buildPriceLockRequest enforce 0 < min_price <= price, old_price >= price, and explicit confirmation', () => {
  const validDraft = {
    offer_id: 'SYN-SKU-1',
    product_id: '12345',
    price: '1200.50',
    min_price: '980.00',
    old_price: '1500.00',
    currency_code: 'rub',
    operator: 'ops-lead',
    confirmed: true,
  };
  assert.equal(og.validateLockDraft(validDraft), null);
  const req = og.buildPriceLockRequest(validDraft, 'idem-key-1');
  assert.deepEqual({ ...req }, {
    offer_id: 'SYN-SKU-1',
    product_id: 12345,
    price: '1200.50',
    min_price: '980.00',
    old_price: '1500.00',
    currency_code: 'RUB',
    auto_action_enabled: 'DISABLED',
    min_price_for_auto_actions_enabled: true,
    operator: 'ops-lead',
    confirmed: true,
    idempotency_key: 'idem-key-1',
  });

  // min_price <= 0 or min_price > price rejected
  assert.ok(og.validateLockDraft({ ...validDraft, min_price: '0' }));
  assert.ok(og.validateLockDraft({ ...validDraft, min_price: '-5' }));
  assert.ok(og.validateLockDraft({ ...validDraft, min_price: '1200.51' }));
  // old_price < price rejected
  assert.ok(og.validateLockDraft({ ...validDraft, old_price: '1199.99' }));
  // missing confirmation or operator rejected
  assert.ok(og.validateLockDraft({ ...validDraft, confirmed: false }));
  assert.ok(og.validateLockDraft({ ...validDraft, operator: '   ' }));
  // invalid currency rejected
  assert.ok(og.validateLockDraft({ ...validDraft, currency_code: 'RUB1' }));
  // product_id > Number.MAX_SAFE_INTEGER rejected (no precision loss)
  assert.ok(og.validateLockDraft({ ...validDraft, product_id: '9999999999999999' }));
  assert.equal(og.validateLockDraft({ ...validDraft, product_id: String(Number.MAX_SAFE_INTEGER) }), null);
  // operator included in idempotency fingerprint
  assert.notEqual(
    og.lockRequestFingerprint(validDraft),
    og.lockRequestFingerprint({ ...validDraft, operator: 'ops-backup' }),
  );
});

test('lockOutcomeBadge distinguishes accepted, deterministic 4xx rejected, submitting, and non-retryable unknown', () => {
  assert.equal(og.lockOutcomeBadge('accepted').tone, 'success');
  assert.equal(og.lockOutcomeBadge('accepted').allowRetry, false);
  assert.equal(og.lockOutcomeBadge('submitting').allowRetry, false);
  assert.equal(og.lockOutcomeBadge('failed_rejected').tone, 'danger');
  assert.equal(og.lockOutcomeBadge('failed_rejected').allowRetry, true);
  assert.equal(og.lockOutcomeBadge('failed_before_dispatch').allowRetry, true);
  const unknown = og.lockOutcomeBadge('unknown');
  assert.equal(unknown.tone, 'danger');
  assert.equal(unknown.allowRetry, false);
  assert.match(unknown.label, /禁止自动重发/);
  assert.equal(og.isOzonGuardUnavailable(new Error('unknown_tool')), true);
});

test('ozon-finance-guard-panel enforces UI kit hygiene, non-retry unknown/submitting guard, and exact MCP contracts', () => {
  assert.doesNotMatch(src, /#[0-9a-fA-F]{3,8}\b/, 'must not hardcode hex colors');
  assert.doesNotMatch(src, /\brgba?\s*\(/i, 'must not hardcode rgb/rgba colors');
  assert.doesNotMatch(src, /dangerouslySetInnerHTML|innerHTML|\beval\s*\(/, 'must not use unsafe HTML/eval sinks');
  for (const tool of [
    'commerce_ozon_accrual_sync',
    'commerce_ozon_price_guard_read',
    'commerce_ozon_price_guard_lock',
  ]) {
    assert.ok(src.includes(tool), `expected tool contract ${tool}`);
  }
  assert.ok(src.includes('!lockOutcomeBadge(lockReceipt.status).allowRetry'), 'must block resubmit on non-retryable outcomes (unknown/submitting/accepted)');
  assert.ok(src.includes('if (guardBusy) return;'), 'must prevent concurrent guard reads');
  assert.ok(src.includes("auto_action_enabled: 'DISABLED'"), 'must lock auto_action_enabled=DISABLED');
});

test('live-page mounts OzonFinanceGuardPanel under secondary sub-view preserving overview default', async () => {
  const liveSrc = await readFile(new URL('../src/live-page.tsx', import.meta.url), 'utf8');
  assert.ok(liveSrc.includes("import { OzonFinanceGuardPanel } from './ozon-finance-guard-panel'"));
  assert.ok(liveSrc.includes("useState<'overview' | 'finance-guard'>('overview')"));
  assert.ok(liveSrc.includes('2026 应计财务与底价锁'));
  assert.ok(liveSrc.includes('<OzonFinanceGuardPanel'));
});
