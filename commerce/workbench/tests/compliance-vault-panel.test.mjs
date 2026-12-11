import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

const src = await readFile(new URL('../src/compliance-vault-panel.tsx', import.meta.url), 'utf8');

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
    newKey: () => 'idem-test',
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

const cv = await loadPureExports();

test('emptyComplianceDraft defaults dates to empty strings (never fabricates today UTC date)', () => {
  const draft = cv.emptyComplianceDraft('amazon_eu');
  assert.equal(draft.issued_at, '');
  assert.equal(draft.expires_at, '');
  assert.equal(draft.revoked, false);
  assert.equal(draft.expected_record_sha256, '');
});

test('validateComplianceDraft and buildComplianceUpsertRequest enforce fail-closed validation, HTS_10, SHA-256, and confirmation', () => {
  const sha = 'a'.repeat(64);
  const base = {
    sku: 'SKU-EU-01',
    market_id: 'amazon_eu',
    cert_type: 'GPSR_EU_RP',
    certificate_ref: 'EU-RP-2026-001',
    evidence_sha256: sha,
    issuer: 'EU Authorized Rep GmbH',
    issued_at: '2026-01-15',
    expires_at: '2027-01-15',
    revoked: false,
    revocation_reason: '',
    expected_record_sha256: '',
    actor: 'compliance-lead',
  };

  assert.equal(cv.validateComplianceDraft(base), null);
  const built = cv.buildComplianceUpsertRequest(base, true, 'idem-cv-1');
  assert.deepEqual({ ...built }, {
    sku: 'SKU-EU-01',
    market_id: 'amazon_eu',
    cert_type: 'GPSR_EU_RP',
    certificate_ref: 'EU-RP-2026-001',
    evidence_sha256: sha,
    issuer: 'EU Authorized Rep GmbH',
    issued_at: '2026-01-15',
    expires_at: '2027-01-15',
    confirmed: true,
    idempotency_key: 'idem-cv-1',
    actor: 'compliance-lead',
  });
  assert.equal('expected_record_sha256' in built, false, 'omit unset optional keys rather than sending null');

  // Unconfirmed must fail closed
  assert.throws(() => cv.buildComplianceUpsertRequest(base, false, 'idem-cv-1'), /confirmation_required/);
  // Missing issued_at or invalid calendar date fails closed
  assert.ok(cv.validateComplianceDraft({ ...base, issued_at: '' }));
  assert.ok(cv.validateComplianceDraft({ ...base, issued_at: '2026-02-30' }));
  // expires_at < issued_at fails closed
  assert.ok(cv.validateComplianceDraft({ ...base, expires_at: '2025-12-31' }));
  // Bad SHA-256 fails closed
  assert.ok(cv.validateComplianceDraft({ ...base, evidence_sha256: 'not-a-sha' }));
  // HTS_10 requires 10 digits with valid separator boundaries (no leading/trailing/consecutive separators)
  assert.ok(cv.validateComplianceDraft({ ...base, cert_type: 'HTS_10', certificate_ref: '8504.40' }));
  assert.ok(cv.validateComplianceDraft({ ...base, cert_type: 'HTS_10', certificate_ref: '8504..40.9550' }));
  assert.ok(cv.validateComplianceDraft({ ...base, cert_type: 'HTS_10', certificate_ref: '.8504409550.' }));
  assert.ok(cv.validateComplianceDraft({ ...base, cert_type: 'HS_CODE', certificate_ref: '8504--40' }));
  assert.equal(cv.validateComplianceDraft({ ...base, cert_type: 'HTS_10', certificate_ref: '8504.40.9550' }), null);
  assert.equal(cv.validateComplianceDraft({ ...base, cert_type: 'HS_CODE', certificate_ref: '8504.40' }), null);
  // Revocation requires reason and preserves expected_record_sha256
  assert.ok(cv.validateComplianceDraft({ ...base, revoked: true, revocation_reason: '' }));
  const revSha = 'b'.repeat(64);
  const revBuilt = cv.buildComplianceUpsertRequest(
    { ...base, revoked: true, revocation_reason: 'Superseded by 2027 renewal', expected_record_sha256: revSha, expires_at: '' },
    true,
    'idem-cv-2',
  );
  assert.equal(revBuilt.revoked, true);
  assert.equal(revBuilt.revocation_reason, 'Superseded by 2027 renewal');
  assert.equal(revBuilt.expected_record_sha256, revSha);
  assert.equal('expires_at' in revBuilt, false);
});

test('normalizeVaultList, normalizeExpiringList, and normalizeGateResult parse exact backend contracts', () => {
  const sha = 'c'.repeat(64);
  const recSha = 'd'.repeat(64);
  const list = cv.normalizeVaultList({
    schema: 'commerce-compliance-vault-list-v1',
    as_of_date: '2026-12-11',
    within_days: 30,
    count: 1,
    truncated: false,
    summary: { total: 1, active_count: 0, expiring_soon_count: 1, expired_count: 0, revoked_count: 0, not_yet_effective_count: 0 },
    items: [
      {
        cert_id: 'cv_1',
        sku: 'SKU-1',
        market_id: 'amazon_me',
        cert_type: 'SABER_SASO',
        cert_label: 'Saudi SABER',
        certificate_ref: 'SABER-2026-99',
        evidence_sha256: sha,
        issuer: 'SASO',
        issued_at: '2026-01-01',
        expires_at: '2026-12-25',
        days_remaining: 14,
        status: 'EXPIRING_SOON',
        revoked: false,
        revoked_at: null,
        revocation_reason: '',
        revision: 2,
        record_sha256: recSha,
        actor: 'operator',
        updated_at: '2026-12-01T00:00:00Z',
      },
    ],
    cert_catalog: [{ code: 'SABER_SASO', label: 'Saudi SABER / SASO', region: 'ME', aliases: ['SABER'], expiry_recommended: true }],
    read_only: true,
    external_execution_allowed: false,
  });
  assert.equal(list.items.length, 1);
  assert.equal(list.items[0].status, 'EXPIRING_SOON');
  assert.equal(list.items[0].record_sha256, recSha);
  assert.equal(list.summary.expiring_soon_count, 1);

  const gate = cv.normalizeGateResult({
    schema: 'commerce-compliance-gate-v1',
    sku: 'SKU-1',
    market_id: 'amazon_me',
    platform: 'amazon',
    region: 'ME',
    category: 'electronics',
    fulfillment_mode: 'FBA',
    as_of_date: '2026-12-11',
    within_days: 30,
    status: 'BLOCKED',
    preflight_status: 'HOLD',
    active_certs: ['SABER_SASO'],
    missing_certs: ['KSA_VAT', 'ESMA'],
    expired_certs: [],
    revoked_certs: [],
    not_yet_effective_certs: [],
    expiring_soon: [{ cert_type: 'SABER_SASO', days_remaining: 14 }],
    blocking_reasons: ['missing_required_certs:KSA_VAT,ESMA'],
    expiring_reasons: ['expiring_within_30_days:SABER_SASO'],
    risk_warnings: [{ code: 'GCC_COD', message: 'High COD refusal risk' }],
    vault_record_count: 1,
    read_only: true,
    external_execution_allowed: false,
  });
  assert.equal(gate.status, 'BLOCKED');
  assert.deepEqual([...gate.missing_certs], ['KSA_VAT', 'ESMA']);
  assert.equal(gate.expiring_soon[0].cert_type, 'SABER_SASO');
  assert.equal(gate.risk_warnings[0], 'High COD refusal risk');
});

test('compliance-vault-panel enforces UI kit hygiene, confirmation dialog, in-flight guard, and exact MCP tools', () => {
  assert.doesNotMatch(src, /#[0-9a-fA-F]{3,8}\b/, 'must not hardcode hex colors');
  assert.doesNotMatch(src, /\brgba?\s*\(/i, 'must not hardcode rgb/rgba colors');
  assert.doesNotMatch(src, /dangerouslySetInnerHTML|innerHTML|\beval\s*\(/, 'must not use unsafe HTML/eval sinks');
  assert.doesNotMatch(src, /new Date\(\)\.toISOString\(\)/, 'must never fabricate today UTC date');
  assert.match(src, /function closeUpsertDialog\(\)\s*\{\s*if\s*\(\s*upsertBusy\s*\|\|\s*upsertBusyRef\.current\s*\)\s*return;/, 'must block dialog dismissal while write is in flight');
  for (const tool of [
    'commerce_compliance_vault_get',
    'commerce_compliance_vault_upsert',
    'commerce_compliance_gate_evaluate',
    'commerce_compliance_vault_expiring',
  ]) {
    assert.ok(src.includes(tool), `expected tool contract ${tool}`);
  }
  assert.ok(src.includes('<Dialog title="确认写入合规证照台账"'), 'upsert must require explicit confirmation Dialog');
  assert.ok(src.includes('vaultRevRef') && src.includes('gateRevRef') && src.includes('mountedRef'), 'must guard stale async reads');
  assert.ok(src.includes('appliedSku') && src.includes('filterSkuInput'), 'must separate SKU filter input from applied query to avoid per-keystroke RPCs');
});

test('applyComplianceDraftPatch clears stale expected_record_sha256 on identity edits and daysRemainingBadge handles 0 accurately', () => {
  const recSha = 'e'.repeat(64);
  const loaded = {
    ...cv.emptyComplianceDraft('amazon_eu'),
    sku: 'SKU-1',
    cert_type: 'GPSR_EU_RP',
    expected_record_sha256: recSha,
  };
  // Editing non-key fields preserves optimistic-lock baseline
  assert.equal(cv.applyComplianceDraftPatch(loaded, { issuer: 'New Issuer' }).expected_record_sha256, recSha);
  // Editing sku, market_id, or cert_type clears stale baseline so new-record creation succeeds
  assert.equal(cv.applyComplianceDraftPatch(loaded, { sku: 'SKU-2' }).expected_record_sha256, '');
  assert.equal(cv.applyComplianceDraftPatch(loaded, { market_id: 'amazon_us' }).expected_record_sha256, '');
  assert.equal(cv.applyComplianceDraftPatch(loaded, { cert_type: 'EPR_PACKAGING' }).expected_record_sha256, '');

  assert.deepEqual({ ...cv.daysRemainingBadge(-3) }, { label: '已超期 3 天', tone: 'danger' });
  assert.deepEqual({ ...cv.daysRemainingBadge(0) }, { label: '今日到期', tone: 'warning' });
  assert.deepEqual({ ...cv.daysRemainingBadge(14) }, { label: '剩余 14 天', tone: 'warning' });
});

test('platforms-page mounts ComplianceVaultPanel as a secondary sub-view preserving connections default', async () => {
  const platformsSrc = await readFile(new URL('../src/platforms-page.tsx', import.meta.url), 'utf8');
  assert.ok(platformsSrc.includes("import { ComplianceVaultPanel } from './compliance-vault-panel'"));
  assert.ok(platformsSrc.includes('合规证照金库'));
  assert.ok(platformsSrc.includes('<ComplianceVaultPanel'));
});

test('listing-submission surfaces compliance_gate block/warning banners, preserves coexisting non-compliance blocked_reason, and links to vault', async () => {
  const lsSrc = await readFile(new URL('../src/listing-submission.tsx', import.meta.url), 'utf8');
  assert.ok(lsSrc.includes('listing_submission_compliance_blocked'));
  assert.ok(lsSrc.includes('listing_submission_compliance_vault_unavailable'));
  assert.ok(lsSrc.includes('compliance_gate'));
  assert.ok(lsSrc.includes('前往合规证照金库'));
  assert.ok(lsSrc.includes('expiring_reasons'));
  assert.ok(lsSrc.includes('showNonComplianceBlocked&&<p>{failure(new Error(data!.blocked_reason!))}</p>'));
  assert.ok(lsSrc.includes('failure(new Error(fallbackCode))'));

  const stripped = lsSrc.split('\n').filter(line => !line.startsWith('import ')).join('\n');
  const { code } = await transform(stripped, { loader: 'tsx', format: 'cjs', target: 'es2022' });
  const mod = { exports: {} };
  const ctx = vm.createContext({
    exports: mod.exports,
    module: mod,
    React: { createElement() { return null; }, Fragment: Symbol('Fragment') },
    useEffect() {},
    useRef: v => ({ current: v }),
    useState: init => [typeof init === 'function' ? init() : init, () => {}],
    api: async () => ({}),
    errorText: e => String(e ?? ''),
    newKey: () => 'idem-test',
    Badge() { return null; },
    Button() { return null; },
    ErrorNotice() { return null; },
    downloadListingDocument() {},
  });
  vm.runInContext(code, ctx);
  const { describeComplianceGateBanner } = mod.exports;

  // Non-compliance blocked_reason (e.g. owner review / busy) coexisting with compliance_gate BLOCKED
  // must stay visible and must never leak into the compliance banner fallback.
  const coexisting = describeComplianceGateBanner(
    { status: 'BLOCKED', missing_certs: ['RU_LABELING'], blocking_reasons: [] },
    'listing_submission_owner_review_required',
  );
  assert.equal(coexisting.cgReason, false);
  assert.equal(coexisting.cgBlocked, true);
  assert.equal(coexisting.showNonComplianceBlocked, true);
  assert.equal(coexisting.unavailable, false);
  assert.equal(coexisting.fallbackCode, 'listing_submission_compliance_blocked');

  // Vault unavailable coexisting with non-compliance busy worker preserves both and uses unavailable fallback.
  const unavailableCoexisting = describeComplianceGateBanner(
    { status: 'UNAVAILABLE', blocking_reasons: [] },
    'listing_submission_busy',
  );
  assert.equal(unavailableCoexisting.cgBlocked, true);
  assert.equal(unavailableCoexisting.showNonComplianceBlocked, true);
  assert.equal(unavailableCoexisting.unavailable, true);
  assert.equal(unavailableCoexisting.fallbackCode, 'listing_submission_compliance_vault_unavailable');

  // Compliance-only blocked_reason is not duplicated outside the compliance banner.
  const complianceOnly = describeComplianceGateBanner(
    { status: 'BLOCKED', missing_certs: ['RU_LABELING'], blocking_reasons: ['revoked_cert:RU_LABELING'] },
    'listing_submission_compliance_blocked',
  );
  assert.equal(complianceOnly.cgReason, true);
  assert.equal(complianceOnly.cgBlocked, true);
  assert.equal(complianceOnly.showNonComplianceBlocked, false);
  assert.equal(complianceOnly.fallbackCode, 'listing_submission_compliance_blocked');

  // PASS with expiring_reasons shows warning without suppressing non-compliance blocked_reason.
  const expiring = describeComplianceGateBanner(
    { status: 'PASS', expiring_reasons: ['expiring_within_30_days:RU_LABELING'] },
    'listing_submission_checks_incomplete',
  );
  assert.equal(expiring.cgBlocked, false);
  assert.equal(expiring.cgExpiring, true);
  assert.equal(expiring.showNonComplianceBlocked, true);
});
