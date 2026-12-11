import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

const src = await readFile(new URL('../src/companion-inbox-panel.tsx', import.meta.url), 'utf8');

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
    URL,
    React: { createElement() { return null; }, Fragment: Symbol('Fragment') },
    useCallback: fn => fn,
    useEffect() {},
    useRef: v => ({ current: v }),
    useState: init => [typeof init === 'function' ? init() : init, () => {}],
    api: async () => ({}),
    errorMessage: e => (e instanceof Error ? e.message : String(e ?? '')),
    errorText: e => String(e ?? ''),
    newKey: () => 'synthetic-key',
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

const ci = await loadPureExports();

test('defaultEvidenceKindForSite and normalizeMarketCode match chrome_companion_bridge.py contract', () => {
  assert.equal(ci.defaultEvidenceKindForSite('1688'), 'supplier');
  assert.equal(ci.defaultEvidenceKindForSite('analytics'), 'market');
  assert.equal(ci.defaultEvidenceKindForSite('generic'), 'market');
  assert.equal(ci.defaultEvidenceKindForSite('ozon'), 'competitor');
  assert.equal(ci.defaultEvidenceKindForSite('amazon'), 'competitor');
  assert.equal(ci.defaultEvidenceKindForSite('mercado'), 'competitor');
  assert.equal(ci.normalizeMarketCode('ru'), 'RU');
  assert.equal(ci.normalizeMarketCode(' global '), 'GLOBAL');
  assert.equal(ci.normalizeMarketCode('invalid-market'), '');
});

test('safeHttpUrl allows http/https and rejects javascript/data/file URLs', () => {
  assert.equal(ci.safeHttpUrl('https://detail.1688.com/offer/123.html'), 'https://detail.1688.com/offer/123.html');
  assert.equal(ci.safeHttpUrl('javascript:alert(1)'), '');
  assert.equal(ci.safeHttpUrl('data:text/html,<script>'), '');
  assert.equal(ci.safeHttpUrl('file:///etc/passwd'), '');
  assert.equal(ci.safeHttpUrl('not a url'), '');
});

test('parseCaptureList parses chrome_companion_bridge.py summaries and strips unsafe URLs', () => {
  const list = ci.parseCaptureList({
    captures: [
      {
        capture_sha256: 'b'.repeat(64),
        sha256_prefix: 'bbbbbbbbbbbb',
        site: '1688',
        url: 'https://detail.1688.com/offer/999.html',
        title: 'Synthetic 1688 supplier item',
        price_text: '¥18.50',
        observed_at: '2026-12-11T10:00:00Z',
        image_count: 1,
        images: ['https://cdn.example.org/a.jpg', 'javascript:evil()'],
        suggested_case_id: 'case-suggested',
        integrity_verified: true,
        imported: false,
        import_count: 0,
        imports: [],
        metadata: { merchant: 'Synthetic Factory', moq_text: '100 pcs', market: 'CN' },
      },
      { title: 'missing sha should be dropped' },
    ],
  });
  assert.equal(list.length, 1);
  assert.equal(list[0].site, '1688');
  assert.equal(list[0].suggested_case_id, 'case-suggested');
  assert.equal(list[0].integrity_verified, true);
  assert.deepEqual(list[0].images, ['https://cdn.example.org/a.jpg']);
  assert.equal(list[0].metadata?.merchant, 'Synthetic Factory');
  assert.equal(ci.shortSha(list[0].capture_sha256), 'bbbbbbbbbbbb');
  assert.equal(ci.formatObservedTime('not-a-date'), '时间未记录');
});

test('buildImportRequest enforces fail-closed guards and rejects invalid non-empty market codes', () => {
  const valid = ci.buildImportRequest({
    captureSha256: ' ' + 'c'.repeat(64) + ' ',
    caseId: ' case-123 ',
    expectedDossierSha256: 'd'.repeat(64),
    idempotencyKey: 'key-1',
    kind: 'supplier',
    market: 'ru',
    actor: 'workbench-user',
  });
  assert.deepEqual({ ...valid }, {
    capture_sha256: 'c'.repeat(64),
    case_id: 'case-123',
    expected_dossier_sha256: 'd'.repeat(64),
    idempotency_key: 'key-1',
    kind: 'supplier',
    market: 'RU',
    actor: 'workbench-user',
  });
  const emptyMarketOmitted = ci.buildImportRequest({
    captureSha256: 'c'.repeat(64),
    caseId: 'case-123',
    expectedDossierSha256: 'd'.repeat(64),
    idempotencyKey: 'key-2',
    market: '   ',
  });
  assert.equal('market' in emptyMarketOmitted, false);
  assert.throws(() => ci.buildImportRequest({
    captureSha256: 'c'.repeat(64),
    caseId: 'case-123',
    expectedDossierSha256: 'd'.repeat(64),
    idempotencyKey: 'key-3',
    market: 'USA',
  }), /invalid_market_code/);
  assert.throws(() => ci.buildImportRequest({ captureSha256: '', caseId: 'c1', expectedDossierSha256: 'd'.repeat(64), idempotencyKey: 'k' }), /capture_sha256_required/);
  assert.throws(() => ci.buildImportRequest({ captureSha256: 'c'.repeat(64), caseId: '', expectedDossierSha256: 'd'.repeat(64), idempotencyKey: 'k' }), /case_id_required/);
  assert.throws(() => ci.buildImportRequest({ captureSha256: 'c'.repeat(64), caseId: 'c1', expectedDossierSha256: '', idempotencyKey: 'k' }), /expected_dossier_sha256_required/);
  assert.throws(() => ci.buildImportRequest({ captureSha256: 'c'.repeat(64), caseId: 'c1', expectedDossierSha256: 'd'.repeat(64), idempotencyKey: '' }), /idempotency_key_required/);
});

test('resolveInitialCaseId never picks an unselectable suggested_case_id when caseOptions exist', () => {
  const options = [{ id: 'case-a', label: 'A' }, { id: 'case-b', label: 'B' }];
  assert.equal(ci.resolveInitialCaseId({ boundCaseId: '', suggestedCaseId: 'case-b', caseOptions: options }), 'case-b');
  assert.equal(ci.resolveInitialCaseId({ boundCaseId: '', suggestedCaseId: 'missing-id', caseOptions: options }), 'case-a');
  assert.equal(ci.resolveInitialCaseId({ boundCaseId: 'case-b', suggestedCaseId: 'case-a', caseOptions: options }), 'case-b');
  assert.equal(ci.resolveInitialCaseId({ boundCaseId: '', suggestedCaseId: 'manual-id', caseOptions: [] }), 'manual-id');
});

test('companion-inbox-panel enforces UI kit hygiene, fallback handling, and stale-scope guards', () => {
  assert.equal(ci.isCompanionToolUnavailable(new Error('unknown_tool')), true);
  assert.doesNotMatch(src, /#[0-9a-fA-F]{3,8}\b/, 'must not hardcode hex colors');
  assert.doesNotMatch(src, /\brgba?\s*\(/i, 'must not hardcode rgb/rgba colors');
  assert.doesNotMatch(src, /dangerouslySetInnerHTML|innerHTML|\beval\s*\(/, 'must not use unsafe HTML/eval sinks');
  for (const tool of [
    'commerce_companion_captures_list',
    'commerce_companion_capture_get',
    'commerce_companion_capture_import',
    'commerce_product_evidence_get',
  ]) {
    assert.ok(src.includes(tool), `expected tool contract ${tool}`);
  }
  assert.ok(src.includes('listRevRef') && src.includes('dossierRevRef') && src.includes('mountedRef'), 'must guard stale async responses');
});

test('research-page mounts CompanionInboxPanel as a secondary sub-view with commerce_workspace_list feed', async () => {
  const researchSrc = await readFile(new URL('../src/research-page.tsx', import.meta.url), 'utf8');
  assert.ok(researchSrc.includes("from './companion-inbox-panel'"));
  assert.ok(researchSrc.includes("useState<'checklist' | 'companion'>('checklist')"));
  assert.ok(researchSrc.includes('Chrome 伴侣采品收件箱'));
  assert.ok(researchSrc.includes('commerce_workspace_list'));
  assert.ok(researchSrc.includes('<CompanionInboxPanel'));
});
