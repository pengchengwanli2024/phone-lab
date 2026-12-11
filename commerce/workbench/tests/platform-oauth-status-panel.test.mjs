import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

const src = await readFile(new URL('../src/platform-oauth-status-panel.tsx', import.meta.url), 'utf8');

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

const oauth = await loadPureExports();

test('buildOAuthStatusRequest enforces strict platform enum and bounded connection_id', () => {
  assert.deepEqual({ ...oauth.buildOAuthStatusRequest({ platform: 'amazon', includeAudit: true }) }, {
    platform: 'amazon',
    include_audit: true,
  });
  assert.deepEqual(
    { ...oauth.buildOAuthStatusRequest({ platform: 'mercado', connectionId: ' ml-mx-1 ', includeAudit: false }) },
    { platform: 'mercado', include_audit: false, connection_id: 'ml-mx-1' },
  );
  assert.throws(() => oauth.buildOAuthStatusRequest({ platform: 'ozon' }), /oauth_unsupported_platform/);
  assert.throws(() => oauth.buildOAuthStatusRequest({ platform: 'all', connectionId: 'a' }), /oauth_invalid_connection_id/);
  assert.throws(() => oauth.buildOAuthStatusRequest({ platform: 'all', connectionId: 'bad space' }), /oauth_invalid_connection_id/);
  assert.throws(() => oauth.buildOAuthStatusRequest({ platform: 'all', connectionId: 'x'.repeat(121) }), /oauth_invalid_connection_id/);
  assert.throws(() => oauth.buildOAuthStatusRequest({ platform: 'all', connectionId: 'bad\nline' }), /oauth_invalid_connection_id/);
});

test('normalizeOAuthStatus strips any unexpected secret keys, preserves null expiries, and sorts urgent states first', () => {
  const normalized = oauth.normalizeOAuthStatus({
    schema: 'commerce-platform-oauth-status-v1',
    platform_filter: 'all',
    vault_present: true,
    vault_mode: '0o600',
    supported_platforms: [
      { id: 'amazon', label: 'Amazon LWA', default_access_ttl_seconds: 3600, default_refresh_ahead_seconds: 600, rotates_refresh_token: false, markets: ['US', 'DE'] },
      { id: 'mercado', label: 'Mercado Libre', default_access_ttl_seconds: 21600, default_refresh_ahead_seconds: 1800, rotates_refresh_token: true, markets: ['MX', 'BR'] },
    ],
    summary: { total: 2, valid: 1, expiring_soon: 0, expired: 0, refresh_failed: 0, revoked: 1, unconfigured: 0, needs_attention: 1 },
    connections: [
      {
        connection_id: 'amazon-us-main',
        platform: 'amazon',
        platform_label: 'Amazon LWA',
        market: 'US',
        label: 'US Main',
        status: 'valid',
        credentials_present: { client_id: true, client_secret: true, refresh_token: true, access_token: true },
        access_token_fingerprint: 'sha256:aaaa1111',
        refresh_token_fingerprint: 'sha256:bbbb2222',
        rotates_refresh_token: false,
        rotation_count: 0,
        refresh_ahead_seconds: 600,
        access_expires_at: '2026-12-12T00:30:00Z',
        access_expires_in_seconds: 2400,
        refresh_expires_at: null,
        refresh_expires_in_seconds: null,
        last_refreshed_at: '2026-12-11T23:50:00Z',
        failure_count: 0,
        retry_after: null,
        retry_after_seconds: 0,
        last_error_code: '',
        reauthorization_required: false,
        // Inject synthetic secret fields to prove allowlist strips them completely
        access_token: 'SHOULD_NEVER_SURVIVE',
        refresh_token: 'SHOULD_NEVER_SURVIVE',
        client_secret: 'SHOULD_NEVER_SURVIVE',
      },
      {
        connection_id: 'ml-mx-main',
        platform: 'mercado',
        platform_label: 'Mercado Libre',
        market: 'MX',
        label: 'MX Store',
        status: 'revoked',
        credentials_present: { client_id: true, client_secret: true, refresh_token: true, access_token: false },
        access_token_fingerprint: '',
        refresh_token_fingerprint: 'sha256:cccc3333',
        rotates_refresh_token: true,
        rotation_count: 4,
        refresh_ahead_seconds: 1800,
        access_expires_at: null,
        access_expires_in_seconds: null,
        refresh_expires_at: null,
        refresh_expires_in_seconds: null,
        last_refreshed_at: null,
        failure_count: 2,
        retry_after: null,
        retry_after_seconds: 0,
        last_error_code: 'invalid_grant',
        reauthorization_required: true,
      },
    ],
    recent_audit: [
      {
        connection_id: 'ml-mx-main',
        platform: 'mercado',
        market: 'MX',
        event_kind: 'token_revoked',
        status: 'revoked',
        access_token_fingerprint: '',
        refresh_token_fingerprint: 'sha256:cccc3333',
        rotation_count: 4,
        error_code: 'invalid_grant',
        retry_after: null,
        recorded_at: '2026-12-11T23:45:00Z',
      },
    ],
    secrets_redacted: true,
    read_only: true,
    external_execution_allowed: false,
  });

  assert.equal(normalized.vault_present, true);
  assert.equal(normalized.connections.length, 2);
  // Revoked connection must be sorted ahead of valid connection
  assert.equal(normalized.connections[0].connection_id, 'ml-mx-main');
  assert.equal(normalized.connections[0].reauthorization_required, true);
  assert.equal(normalized.connections[1].connection_id, 'amazon-us-main');
  assert.equal(normalized.connections[1].refresh_expires_at, null);
  assert.equal(normalized.connections[1].refresh_expires_in_seconds, null);
  // Allowlist must drop any injected raw secret fields
  assert.equal('access_token' in normalized.connections[1], false);
  assert.equal('refresh_token' in normalized.connections[1], false);
  assert.equal('client_secret' in normalized.connections[1], false);
  assert.equal(JSON.stringify(normalized).includes('SHOULD_NEVER_SURVIVE'), false);
  assert.equal(normalized.recent_audit.length, 1);
  assert.equal(normalized.read_only, true);
  assert.equal(normalized.external_execution_allowed, false);
});

test('formatting and badge helpers stay fail-closed without fabricating zero durations or current timestamps', () => {
  assert.equal(oauth.formatSecondsHuman(null), '未提供（未知）');
  assert.equal(oauth.formatSecondsHuman(undefined), '未提供（未知）');
  assert.equal(oauth.formatSecondsHuman(0), '已到期');
  assert.equal(oauth.formatSecondsHuman(3600), '1 小时');
  assert.equal(oauth.formatSecondsHuman(90060), '1 天 1 小时');
  assert.equal(oauth.formatOAuthTimestamp(null), '未记录');
  assert.equal(oauth.formatOAuthTimestamp(''), '未记录');
  assert.equal(oauth.oauthStatusBadge('valid').tone, 'success');
  assert.equal(oauth.oauthStatusBadge('expiring_soon').tone, 'warning');
  assert.equal(oauth.oauthStatusBadge('expired').tone, 'danger');
  assert.equal(oauth.oauthStatusBadge('refresh_failed').tone, 'danger');
  assert.equal(oauth.oauthStatusBadge('revoked').tone, 'danger');
  assert.equal(oauth.oauthStatusBadge('unconfigured').tone, 'gray');
  assert.equal(oauth.isOAuthToolUnavailable(new Error('unknown_tool')), true);
  for (const kind of ['configured', 'reauthorized', 'manual_revoke', 'refresh_expired', 'refresh_succeeded', 'revoked', 'refresh_failed']) {
    assert.ok(oauth.EVENT_LABELS[kind], `missing backend EVENT_LABELS entry for ${kind}`);
  }
  for (const code of ['oauth_unsupported_platform', 'oauth_invalid_connection_id', 'oauth_vault_corrupt', 'oauth_vault_symlink_rejected', 'oauth_vault_unreadable']) {
    assert.ok(oauth.OAUTH_ERRORS[code], `missing backend OAUTH_ERRORS entry for ${code}`);
  }
});

test('platform-oauth-status-panel enforces UI kit hygiene, read-only boundary, and zero secret inputs', () => {
  assert.doesNotMatch(src, /#[0-9a-fA-F]{3,8}\b/, 'must not hardcode hex colors');
  assert.doesNotMatch(src, /\brgba?\s*\(/i, 'must not hardcode rgb/rgba colors');
  assert.doesNotMatch(src, /dangerouslySetInnerHTML|innerHTML|\beval\s*\(/, 'must not use unsafe HTML/eval sinks');
  assert.doesNotMatch(src, /type=["']password["']/, 'read-only OAuth status panel must never accept credential inputs');
  assert.ok(src.includes('commerce_platform_oauth_status'), 'must call commerce_platform_oauth_status');
  assert.ok(src.includes('revRef') && src.includes('mountedRef'), 'must guard stale async reads');
  assert.ok(src.includes('只读元数据 · 凭据已脱敏'), 'must clearly state read-only redacted boundary');
});

test('platforms-page mounts PlatformOAuthStatusPanel as a secondary sub-view preserving connections default', async () => {
  const platformsSrc = await readFile(new URL('../src/platforms-page.tsx', import.meta.url), 'utf8');
  assert.ok(platformsSrc.includes("import { PlatformOAuthStatusPanel } from './platform-oauth-status-panel'"));
  assert.ok(platformsSrc.includes('OAuth 自动刷新状态'));
  assert.ok(platformsSrc.includes('<PlatformOAuthStatusPanel'));
});
