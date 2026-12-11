import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage, errorText } from './api';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';

export type OAuthPlatformFilter = 'all' | 'amazon' | 'mercado' | 'tiktok';
export type OAuthConnectionStatus =
  | 'unconfigured'
  | 'valid'
  | 'expiring_soon'
  | 'expired'
  | 'refresh_failed'
  | 'revoked'
  | string;

export interface OAuthSupportedPlatform {
  id: 'amazon' | 'mercado' | 'tiktok' | string;
  label: string;
  default_access_ttl_seconds: number | null;
  default_refresh_ahead_seconds: number | null;
  rotates_refresh_token: boolean;
  markets: string[];
}

export interface OAuthSummary {
  total: number;
  valid: number;
  expiring_soon: number;
  expired: number;
  refresh_failed: number;
  revoked: number;
  unconfigured: number;
  needs_attention: number;
}

export interface OAuthCredentialsPresent {
  client_id: boolean;
  client_secret: boolean;
  refresh_token: boolean;
  access_token: boolean;
}

export interface OAuthConnectionItem {
  connection_id: string;
  platform: string;
  platform_label: string;
  market: string;
  label: string;
  status: OAuthConnectionStatus;
  credentials_present: OAuthCredentialsPresent;
  access_token_fingerprint: string;
  refresh_token_fingerprint: string;
  rotates_refresh_token: boolean;
  rotation_count: number;
  refresh_ahead_seconds: number | null;
  access_expires_at: string | null;
  access_expires_in_seconds: number | null;
  refresh_expires_at: string | null;
  refresh_expires_in_seconds: number | null;
  last_refreshed_at: string | null;
  failure_count: number;
  retry_after: string | null;
  retry_after_seconds: number;
  last_error_code: string;
  reauthorization_required: boolean;
  updated_at: string | null;
}

export interface OAuthAuditItem {
  connection_id: string;
  platform: string;
  market: string;
  event_kind: string;
  status: OAuthConnectionStatus;
  access_token_fingerprint: string;
  refresh_token_fingerprint: string;
  rotation_count: number;
  error_code: string;
  retry_after: string | null;
  recorded_at: string | null;
}

export interface OAuthStatusData {
  schema?: string;
  platform_filter: OAuthPlatformFilter;
  connection_id_filter: string | null;
  vault_present: boolean;
  vault_mode: string | null;
  supported_platforms: OAuthSupportedPlatform[];
  summary: OAuthSummary;
  connections: OAuthConnectionItem[];
  recent_audit: OAuthAuditItem[];
  secrets_redacted: boolean;
  read_only: boolean;
  external_execution_allowed: boolean;
}

export const OAUTH_PLATFORMS: readonly { id: OAuthPlatformFilter; label: string }[] = [
  { id: 'all', label: '全部平台' },
  { id: 'amazon', label: 'Amazon LWA' },
  { id: 'mercado', label: 'Mercado Libre' },
  { id: 'tiktok', label: 'TikTok Shop' },
];

const VALID_PLATFORMS = new Set<string>(['all', 'amazon', 'mercado', 'tiktok']);
const MAX_CONNECTION_ID_LEN = 120;
const CONNECTION_ID_RE = /^[A-Za-z0-9._-]{2,120}$/;

const STATUS_META: Record<string, { label: string; tone: string; rank: number }> = {
  revoked: { label: '已撤销 · 需重授权', tone: 'danger', rank: 0 },
  refresh_failed: { label: '刷新失败 · 退避中', tone: 'danger', rank: 1 },
  expired: { label: '已过期', tone: 'danger', rank: 2 },
  expiring_soon: { label: '即将过期', tone: 'warning', rank: 3 },
  unconfigured: { label: '未配置凭据', tone: 'gray', rank: 4 },
  valid: { label: '授权有效', tone: 'success', rank: 5 },
};

export const EVENT_LABELS: Record<string, string> = {
  configured: '已配置凭据',
  reauthorized: '已重新授权',
  manual_revoke: '已手动撤销授权',
  refresh_expired: '刷新令牌已过期',
  refresh_succeeded: '令牌刷新成功',
  revoked: '授权已被撤销',
  refresh_failed: '令牌刷新失败',
};

export const OAUTH_ERRORS: Record<string, string> = {
  oauth_unsupported_platform: '平台筛选仅支持 all / amazon / mercado / tiktok。',
  oauth_invalid_connection_id: '连接编号需为 2–120 位字母、数字、点、短横线或下划线。',
  oauth_vault_corrupt: '本机 OAuth 凭据元数据文件损坏，请先在私有配置向导核对。',
  oauth_vault_symlink_rejected: '出于安全策略，已拒绝符号链接形式的凭据库文件。',
  oauth_vault_unreadable: '无法读取本机 OAuth 凭据库文件，请检查文件权限（需 0600）。',
};

export function isOAuthToolUnavailable(error: unknown): boolean {
  const msg = errorMessage(error);
  return msg === 'unknown_tool' || msg.includes('unknown_tool');
}

export function oauthErrorText(error: unknown): string {
  const code = errorMessage(error);
  return OAUTH_ERRORS[code] || errorText(error);
}

export function oauthStatusBadge(status: OAuthConnectionStatus): { label: string; tone: string } {
  const hit = STATUS_META[status];
  return hit ? { label: hit.label, tone: hit.tone } : { label: status || '未知状态', tone: 'gray' };
}

export function formatSecondsHuman(seconds: number | null | undefined): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds)) return '未提供（未知）';
  if (seconds <= 0) return '已到期';
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (days > 0) return hours > 0 ? `${days} 天 ${hours} 小时` : `${days} 天`;
  if (hours > 0) return mins > 0 ? `${hours} 小时 ${mins} 分钟` : `${hours} 小时`;
  if (mins > 0) return `${mins} 分钟`;
  return `${secs} 秒`;
}

export function formatOAuthTimestamp(value: string | null | undefined): string {
  if (!value) return '未记录';
  const text = value.trim();
  if (!text) return '未记录';
  const parsed = Date.parse(text);
  if (!Number.isFinite(parsed)) return text;
  return new Date(parsed).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
}

export function buildOAuthStatusRequest(input: {
  platform?: string;
  connectionId?: string;
  includeAudit?: boolean;
}): Record<string, unknown> {
  const platform = (input.platform || 'all').trim().toLowerCase();
  if (!VALID_PLATFORMS.has(platform)) throw Error('oauth_unsupported_platform');
  const args: Record<string, unknown> = {
    platform,
    include_audit: input.includeAudit !== false,
  };
  const connId = (input.connectionId || '').trim();
  if (connId) {
    if (!CONNECTION_ID_RE.test(connId)) {
      throw Error('oauth_invalid_connection_id');
    }
    args.connection_id = connId;
  }
  return args;
}

function safeInt(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? Math.trunc(value) : fallback;
}

function nullableInt(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? Math.trunc(value) : null;
}

function nullableText(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed || null;
}

/**
 * Normalize OAuth status strictly via an explicit metadata allowlist so raw tokens or
 * secrets are never propagated to React state even if an upstream response were malformed.
 */
export function normalizeOAuthStatus(raw: unknown): OAuthStatusData {
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const rawFilter = typeof obj.platform_filter === 'string' && VALID_PLATFORMS.has(obj.platform_filter)
    ? (obj.platform_filter as OAuthPlatformFilter)
    : 'all';

  const supported_platforms: OAuthSupportedPlatform[] = (Array.isArray(obj.supported_platforms) ? obj.supported_platforms : [])
    .filter((item): item is Record<string, unknown> => !!item && typeof item === 'object')
    .map(item => ({
      id: String(item.id ?? ''),
      label: String(item.label ?? item.id ?? ''),
      default_access_ttl_seconds: nullableInt(item.default_access_ttl_seconds),
      default_refresh_ahead_seconds: nullableInt(item.default_refresh_ahead_seconds),
      rotates_refresh_token: item.rotates_refresh_token === true,
      markets: Array.isArray(item.markets) ? item.markets.map(String) : [],
    }))
    .filter(item => !!item.id);

  const connections: OAuthConnectionItem[] = (Array.isArray(obj.connections) ? obj.connections : [])
    .filter((item): item is Record<string, unknown> => !!item && typeof item === 'object')
    .map(item => {
      const cp = item.credentials_present && typeof item.credentials_present === 'object'
        ? (item.credentials_present as Record<string, unknown>)
        : {};
      return {
        connection_id: String(item.connection_id ?? ''),
        platform: String(item.platform ?? ''),
        platform_label: String(item.platform_label ?? item.platform ?? ''),
        market: String(item.market ?? ''),
        label: String(item.label ?? ''),
        status: String(item.status ?? 'unconfigured'),
        credentials_present: {
          client_id: cp.client_id === true,
          client_secret: cp.client_secret === true,
          refresh_token: cp.refresh_token === true,
          access_token: cp.access_token === true,
        },
        access_token_fingerprint: typeof item.access_token_fingerprint === 'string' ? item.access_token_fingerprint : '',
        refresh_token_fingerprint: typeof item.refresh_token_fingerprint === 'string' ? item.refresh_token_fingerprint : '',
        rotates_refresh_token: item.rotates_refresh_token === true,
        rotation_count: safeInt(item.rotation_count, 0),
        refresh_ahead_seconds: nullableInt(item.refresh_ahead_seconds),
        access_expires_at: nullableText(item.access_expires_at),
        access_expires_in_seconds: nullableInt(item.access_expires_in_seconds),
        refresh_expires_at: nullableText(item.refresh_expires_at),
        refresh_expires_in_seconds: nullableInt(item.refresh_expires_in_seconds),
        last_refreshed_at: nullableText(item.last_refreshed_at),
        failure_count: safeInt(item.failure_count, 0),
        retry_after: nullableText(item.retry_after),
        retry_after_seconds: Math.max(0, safeInt(item.retry_after_seconds, 0)),
        last_error_code: typeof item.last_error_code === 'string' ? item.last_error_code : '',
        reauthorization_required: item.reauthorization_required === true,
        updated_at: nullableText(item.updated_at),
      };
    })
    .filter(item => !!item.connection_id)
    .sort((a, b) => {
      const rankA = STATUS_META[a.status]?.rank ?? 99;
      const rankB = STATUS_META[b.status]?.rank ?? 99;
      return rankA - rankB || a.platform.localeCompare(b.platform) || a.connection_id.localeCompare(b.connection_id);
    });

  const recent_audit: OAuthAuditItem[] = (Array.isArray(obj.recent_audit) ? obj.recent_audit : [])
    .filter((item): item is Record<string, unknown> => !!item && typeof item === 'object')
    .map(item => ({
      connection_id: String(item.connection_id ?? ''),
      platform: String(item.platform ?? ''),
      market: String(item.market ?? ''),
      event_kind: String(item.event_kind ?? ''),
      status: String(item.status ?? ''),
      access_token_fingerprint: typeof item.access_token_fingerprint === 'string' ? item.access_token_fingerprint : '',
      refresh_token_fingerprint: typeof item.refresh_token_fingerprint === 'string' ? item.refresh_token_fingerprint : '',
      rotation_count: safeInt(item.rotation_count, 0),
      error_code: typeof item.error_code === 'string' ? item.error_code : '',
      retry_after: nullableText(item.retry_after),
      recorded_at: nullableText(item.recorded_at),
    }))
    .filter(item => !!item.connection_id || !!item.event_kind);

  const sumRaw = obj.summary && typeof obj.summary === 'object' ? (obj.summary as Record<string, unknown>) : {};
  const countStatus = (target: string) => connections.filter(c => c.status === target).length;
  const summary: OAuthSummary = {
    total: typeof sumRaw.total === 'number' ? safeInt(sumRaw.total) : connections.length,
    valid: typeof sumRaw.valid === 'number' ? safeInt(sumRaw.valid) : countStatus('valid'),
    expiring_soon: typeof sumRaw.expiring_soon === 'number' ? safeInt(sumRaw.expiring_soon) : countStatus('expiring_soon'),
    expired: typeof sumRaw.expired === 'number' ? safeInt(sumRaw.expired) : countStatus('expired'),
    refresh_failed: typeof sumRaw.refresh_failed === 'number' ? safeInt(sumRaw.refresh_failed) : countStatus('refresh_failed'),
    revoked: typeof sumRaw.revoked === 'number' ? safeInt(sumRaw.revoked) : countStatus('revoked'),
    unconfigured: typeof sumRaw.unconfigured === 'number' ? safeInt(sumRaw.unconfigured) : countStatus('unconfigured'),
    needs_attention: typeof sumRaw.needs_attention === 'number'
      ? safeInt(sumRaw.needs_attention)
      : connections.filter(c => c.status !== 'valid').length,
  };

  return {
    schema: typeof obj.schema === 'string' ? obj.schema : undefined,
    platform_filter: rawFilter,
    connection_id_filter: nullableText(obj.connection_id_filter),
    vault_present: obj.vault_present === true,
    vault_mode: nullableText(obj.vault_mode),
    supported_platforms,
    summary,
    connections,
    recent_audit,
    secrets_redacted: obj.secrets_redacted !== false,
    read_only: obj.read_only !== false,
    external_execution_allowed: obj.external_execution_allowed === true,
  };
}

export function PlatformOAuthStatusPanel({
  active = true,
  embedded = false,
  initialPlatform = 'all',
}: {
  active?: boolean;
  embedded?: boolean;
  initialPlatform?: OAuthPlatformFilter;
}) {
  const [platform, setPlatform] = useState<OAuthPlatformFilter>(initialPlatform);
  const [connectionIdInput, setConnectionIdInput] = useState('');
  const [appliedConnectionId, setAppliedConnectionId] = useState('');
  const [includeAudit, setIncludeAudit] = useState(true);
  const [data, setData] = useState<OAuthStatusData | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  const revRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  const load = useCallback(async (opts?: { platform?: OAuthPlatformFilter; connectionId?: string; includeAudit?: boolean }) => {
    const rev = ++revRef.current;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const payload = buildOAuthStatusRequest({
        platform: opts?.platform ?? platform,
        connectionId: opts?.connectionId ?? appliedConnectionId,
        includeAudit: opts?.includeAudit ?? includeAudit,
      });
      const raw = await api<unknown>('commerce_platform_oauth_status', payload);
      if (!mountedRef.current || rev !== revRef.current) return;
      setData(normalizeOAuthStatus(raw));
    } catch (e) {
      if (!mountedRef.current || rev !== revRef.current) return;
      setData(null);
      if (isOAuthToolUnavailable(e)) setNotice('多平台 OAuth 授权状态接口尚未挂载（等待后端接入），本面板已就绪。');
      else setError(oauthErrorText(e));
    } finally {
      if (mountedRef.current && rev === revRef.current) setBusy(false);
    }
  }, [platform, appliedConnectionId, includeAudit]);

  useEffect(() => {
    if (active) void load();
  }, [active, load]);

  if (!active) return null;

  function applyFilter(event: FormEvent) {
    event.preventDefault();
    const trimmed = connectionIdInput.trim();
    if (trimmed === appliedConnectionId) {
      void load({ connectionId: trimmed });
    } else {
      setAppliedConnectionId(trimmed);
    }
  }

  const summary = data?.summary;

  return (
    <div className={embedded ? undefined : 'r-page'} data-ai-page="platforms" data-ai-section="platform-oauth-status">
      <Panel
        title="多平台 OAuth 自动刷新与授权状态"
        action={<Button disabled={busy} onClick={() => void load()}>{busy ? '读取中…' : '刷新授权状态'}</Button>}
      >
        <div className="r-setup-strip" aria-label="OAuth 凭据安全边界">
          <div>
            <div className="r-tags">
              <Badge tone="blue">只读元数据 · 凭据已脱敏</Badge>
              <Badge tone="gray">不回显明文令牌 · 不发起外网刷新</Badge>
              {data && (
                <Badge tone={data.vault_present ? 'success' : 'gray'}>
                  {data.vault_present ? `本机私密凭据库已就绪${data.vault_mode ? ` (${data.vault_mode})` : ''}` : '本机 OAuth 凭据库未初始化'}
                </Badge>
              )}
            </div>
            <p>支持 Amazon LWA（1h 访问令牌）、Mercado Libre（6h 轮换刷新令牌）与 TikTok Shop；客户端密钥与刷新令牌仅存本机私密库，绝不通过界面或 MCP 传递。</p>
          </div>
        </div>

        <div className="r-tabs" role="group" aria-label="OAuth 平台筛选">
          {OAUTH_PLATFORMS.map(item => (
            <Button key={item.id} aria-pressed={platform === item.id} onClick={() => setPlatform(item.id)}>
              {item.label}
            </Button>
          ))}
        </div>

        <form onSubmit={applyFilter}>
          <div className="r-list-filters">
            <label className="ui-field">按连接编号筛选（可选）
              <input
                maxLength={MAX_CONNECTION_ID_LEN}
                value={connectionIdInput}
                onChange={e => setConnectionIdInput(e.target.value)}
                placeholder="如 amazon-us-main"
              />
            </label>
            <label className="r-alert-confirm">
              <input type="checkbox" checked={includeAudit} onChange={e => setIncludeAudit(e.target.checked)} />
              <span>显示最近 20 条脱敏刷新审计</span>
            </label>
            <div className="r-actions">
              <Button type="submit" disabled={busy}>查询连接</Button>
              {(connectionIdInput || appliedConnectionId) && (
                <Button disabled={busy} onClick={() => { setConnectionIdInput(''); setAppliedConnectionId(''); }}>清除筛选</Button>
              )}
            </div>
          </div>
        </form>

        <ErrorNotice>{error}</ErrorNotice>
        {notice && <p className="r-footnote" role="status">{notice}</p>}

        {summary && (
          <dl className="r-breakdown" aria-label="OAuth 连接汇总">
            <div><dt>连接总数</dt><dd className="r-number">{summary.total}</dd></div>
            <div><dt>授权有效</dt><dd className="r-number">{summary.valid}</dd></div>
            <div><dt>即将过期</dt><dd className="r-number">{summary.expiring_soon}</dd></div>
            <div><dt>已过期</dt><dd className="r-number">{summary.expired}</dd></div>
            <div><dt>刷新失败</dt><dd className="r-number">{summary.refresh_failed}</dd></div>
            <div><dt>已撤销</dt><dd className="r-number">{summary.revoked}</dd></div>
            <div><dt>需关注总计</dt><dd className="r-number">{summary.needs_attention}</dd></div>
          </dl>
        )}

        {data?.supported_platforms && data.supported_platforms.length > 0 && (
          <div className="r-stage" aria-label="平台令牌生命周期策略">
            <strong>受支持平台令牌策略</strong>
            <ul className="r-operation-list">
              {data.supported_platforms.map(sp => (
                <li key={sp.id}>
                  <div>
                    <strong>{sp.label}</strong>
                    <div className="r-tags">
                      <Badge tone="gray">访问令牌 TTL：{formatSecondsHuman(sp.default_access_ttl_seconds)}</Badge>
                      <Badge tone="gray">提前刷新：{formatSecondsHuman(sp.default_refresh_ahead_seconds)}</Badge>
                      <Badge tone={sp.rotates_refresh_token ? 'warning' : 'gray'}>
                        {sp.rotates_refresh_token ? '刷新令牌轮换（原子落盘）' : '固定刷新令牌'}
                      </Badge>
                    </div>
                    {sp.markets.length > 0 && <p className="r-footnote">覆盖站点：{sp.markets.join(' / ')}</p>}
                  </div>
                </li>
              ))}
            </ul>
          </div>
        )}

        {data ? (
          data.connections.length > 0 ? (
            <div className="r-table-wrap" tabIndex={0} aria-label="多平台 OAuth 连接状态表">
              <table>
                <thead>
                  <tr>
                    <th>连接 / 平台</th>
                    <th>授权状态</th>
                    <th>凭据完整度与指纹</th>
                    <th>访问令牌到期</th>
                    <th>刷新令牌与轮换</th>
                    <th>退避 / 异常诊断</th>
                  </tr>
                </thead>
                <tbody>
                  {data.connections.map(conn => {
                    const badge = oauthStatusBadge(conn.status);
                    const cp = conn.credentials_present;
                    return (
                      <tr key={conn.connection_id}>
                        <td>
                          <strong>{conn.label || conn.connection_id}</strong>
                          <div className="r-tags">
                            <Badge tone="gray">{conn.platform_label}{conn.market ? ` · ${conn.market}` : ''}</Badge>
                            <code>{conn.connection_id}</code>
                          </div>
                        </td>
                        <td>
                          <div className="r-tags">
                            <Badge tone={badge.tone}>{badge.label}</Badge>
                            {conn.reauthorization_required && <Badge tone="danger">需人工重授权</Badge>}
                          </div>
                        </td>
                        <td className="r-readable">
                          <div className="r-tags">
                            <Badge tone={cp.client_id ? 'success' : 'gray'}>ID {cp.client_id ? '✓' : '缺'}</Badge>
                            <Badge tone={cp.client_secret ? 'success' : 'gray'}>密钥 {cp.client_secret ? '✓' : '缺'}</Badge>
                            <Badge tone={cp.refresh_token ? 'success' : 'gray'}>RT {cp.refresh_token ? '✓' : '缺'}</Badge>
                            <Badge tone={cp.access_token ? 'success' : 'gray'}>AT {cp.access_token ? '✓' : '缺'}</Badge>
                          </div>
                          <div>AT 指纹：<code>{conn.access_token_fingerprint || '—'}</code></div>
                          <div>RT 指纹：<code>{conn.refresh_token_fingerprint || '—'}</code></div>
                        </td>
                        <td className="r-readable">
                          <div>{formatOAuthTimestamp(conn.access_expires_at)}</div>
                          <small>剩余：{formatSecondsHuman(conn.access_expires_in_seconds)}</small>
                          {conn.last_refreshed_at && <div>上次刷新：{formatOAuthTimestamp(conn.last_refreshed_at)}</div>}
                        </td>
                        <td className="r-readable">
                          <div>{formatOAuthTimestamp(conn.refresh_expires_at)}</div>
                          <small>剩余：{formatSecondsHuman(conn.refresh_expires_in_seconds)}</small>
                          <div>{conn.rotates_refresh_token ? `轮换计数：${conn.rotation_count}` : '非轮换型'}</div>
                        </td>
                        <td className="r-readable">
                          {conn.failure_count > 0 || conn.last_error_code || conn.retry_after ? (
                            <>
                              {conn.last_error_code && <div>错误码：<code>{conn.last_error_code}</code></div>}
                              {conn.failure_count > 0 && <div>连续失败：{conn.failure_count} 次</div>}
                              {conn.retry_after && (
                                <div>退避截止：{formatOAuthTimestamp(conn.retry_after)}（{formatSecondsHuman(conn.retry_after_seconds)}）</div>
                              )}
                            </>
                          ) : (
                            '正常 · 无退避'
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty>当前筛选范围内尚未登记平台 OAuth 连接。</Empty>
          )
        ) : (
          !busy && !error && !notice && <Empty>点击“刷新授权状态”读取本机脱敏 OAuth 元数据。</Empty>
        )}

        {includeAudit && data && (
          <div className="r-stage" aria-label="脱敏刷新审计记录">
            <strong>最近刷新审计（已脱敏）</strong>
            {data.recent_audit.length > 0 ? (
              <div className="r-table-wrap" tabIndex={0} aria-label="OAuth 刷新审计表">
                <table>
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>连接 / 平台</th>
                      <th>事件</th>
                      <th>状态</th>
                      <th>脱敏指纹 / 轮换</th>
                      <th>错误码 / 退避</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.recent_audit.map((ev, idx) => {
                      const badge = oauthStatusBadge(ev.status);
                      return (
                        <tr key={`${ev.connection_id}-${ev.recorded_at || idx}-${idx}`}>
                          <td>{formatOAuthTimestamp(ev.recorded_at)}</td>
                          <td><code>{ev.connection_id}</code> · {ev.platform}{ev.market ? `/${ev.market}` : ''}</td>
                          <td>{EVENT_LABELS[ev.event_kind] || ev.event_kind || '—'}</td>
                          <td><Badge tone={badge.tone}>{badge.label}</Badge></td>
                          <td className="r-readable">
                            AT <code>{ev.access_token_fingerprint || '—'}</code> / RT <code>{ev.refresh_token_fingerprint || '—'}</code>
                            {ev.rotation_count > 0 ? ` · #${ev.rotation_count}` : ''}
                          </td>
                          <td className="r-readable">
                            {ev.error_code ? <code>{ev.error_code}</code> : '—'}
                            {ev.retry_after ? ` · 退避至 ${formatOAuthTimestamp(ev.retry_after)}` : ''}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty>暂无 OAuth 刷新审计记录。</Empty>
            )}
          </div>
        )}
      </Panel>
    </div>
  );
}
