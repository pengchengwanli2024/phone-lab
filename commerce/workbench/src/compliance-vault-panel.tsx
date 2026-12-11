import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage, errorText, newKey } from './api';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

export type ComplianceItemStatus =
  | 'ACTIVE'
  | 'EXPIRING_SOON'
  | 'EXPIRED'
  | 'REVOKED'
  | 'NOT_YET_EFFECTIVE'
  | string;

export interface ComplianceVaultItem {
  cert_id: string;
  sku: string;
  market_id: string;
  cert_type: string;
  cert_label: string;
  certificate_ref: string;
  evidence_sha256: string;
  issuer: string;
  issued_at: string;
  expires_at: string | null;
  days_remaining: number | null;
  status: ComplianceItemStatus;
  revoked: boolean;
  revoked_at: string | null;
  revocation_reason: string;
  revision: number;
  record_sha256: string;
  actor: string;
  updated_at: string | null;
}

export interface ComplianceCertCatalogEntry {
  code: string;
  label: string;
  region: string;
  aliases: string[];
  expiry_recommended: boolean;
}

export interface ComplianceVaultSummary {
  total: number;
  active_count: number;
  expiring_soon_count: number;
  expired_count: number;
  revoked_count: number;
  not_yet_effective_count: number;
}

export interface ComplianceVaultListResult {
  schema?: string;
  as_of_date: string | null;
  within_days: number;
  count: number;
  truncated: boolean;
  summary: ComplianceVaultSummary;
  items: ComplianceVaultItem[];
  cert_catalog: ComplianceCertCatalogEntry[];
  read_only: boolean;
  external_execution_allowed: boolean;
}

export interface ComplianceExpiringResult {
  schema?: string;
  as_of_date: string | null;
  within_days: number;
  include_expired: boolean;
  count: number;
  expired_count: number;
  expiring_soon_count: number;
  truncated: boolean;
  items: ComplianceVaultItem[];
}

export interface ComplianceGateCertDetail {
  cert_type: string;
  cert_label?: string;
  certificate_ref?: string;
  status?: string;
  expires_at?: string | null;
  days_remaining?: number | null;
  revocation_reason?: string;
}

export interface ComplianceGateResult {
  schema?: string;
  sku: string;
  market_id: string;
  platform: string;
  region: string;
  category: string;
  fulfillment_mode: string;
  entity_type: string | null;
  as_of_date: string | null;
  within_days: number;
  status: 'PASS' | 'BLOCKED' | string;
  preflight_status: 'READY' | 'HOLD' | 'STOP' | string;
  active_certs: string[];
  missing_certs: string[];
  expired_certs: ComplianceGateCertDetail[];
  revoked_certs: ComplianceGateCertDetail[];
  not_yet_effective_certs: ComplianceGateCertDetail[];
  expiring_soon: ComplianceGateCertDetail[];
  blocking_reasons: string[];
  expiring_reasons: string[];
  risk_warnings: string[];
  vault_record_count: number;
  read_only: boolean;
  external_execution_allowed: boolean;
}

export interface ComplianceUpsertReceipt {
  schema?: string;
  action: 'created' | 'updated' | 'revoked' | string;
  reused: boolean;
  idempotency_key: string;
  item?: ComplianceVaultItem;
  persisted: boolean;
  external_execution_allowed: boolean;
}

export interface ComplianceUpsertDraft {
  sku: string;
  market_id: string;
  cert_type: string;
  certificate_ref: string;
  evidence_sha256: string;
  issuer: string;
  issued_at: string;
  expires_at: string;
  revoked: boolean;
  revocation_reason: string;
  expected_record_sha256: string;
  actor: string;
}

export const COMPLIANCE_MARKETS: readonly { id: string; label: string; modes: readonly string[] }[] = [
  { id: 'ozon_ru', label: 'Ozon 俄罗斯', modes: ['OGL', 'rFBS', 'FBP', 'FBO'] },
  { id: 'amazon_us', label: 'Amazon 北美（美国）', modes: ['FBA', 'FBM', 'NARF'] },
  { id: 'amazon_eu', label: 'Amazon 欧洲', modes: ['FBA', 'Pan-EU', 'FBM'] },
  { id: 'amazon_me', label: 'Amazon 中东（AE/SA）', modes: ['FBA', 'FBM'] },
  { id: 'tiktok_us', label: 'TikTok Shop 北美', modes: ['FBT', '3PL', 'FBM'] },
  { id: 'tiktok_eu', label: 'TikTok Shop 欧洲', modes: ['FBT', '3PL', 'FBM'] },
  { id: 'tiktok_me', label: 'TikTok Shop 中东', modes: ['OFF_PLATFORM_DTC', '3PL', 'FBM'] },
  { id: 'mercado_mx', label: 'Mercado Libre 墨西哥', modes: ['FULL', 'CBT', 'FLEX'] },
  { id: 'mercado_br', label: 'Mercado Libre 巴西', modes: ['CBT', 'FULL'] },
  { id: 'mercado_cl', label: 'Mercado Libre 智利', modes: ['CBT', 'FULL'] },
  { id: 'mercado_co', label: 'Mercado Libre 哥伦比亚', modes: ['CBT', 'FULL'] },
  { id: 'sea_deferred', label: '东南亚（Tier 4 暂缓）', modes: ['LOCAL_3PL', 'SBS', 'CROSS_BORDER'] },
];

export const DEFAULT_CERT_TYPES: readonly { code: string; label: string }[] = [
  { code: 'HTS_10', label: '10 位美国/目的国 HTS 税则号' },
  { code: 'HS_CODE', label: '通用 HS 海关编码' },
  { code: 'GPSR_EU_RP', label: 'EU GPSR 欧盟负责人与安全文档' },
  { code: 'EPR_PACKAGING', label: 'EPR 包装法注册号（如德国 LUCID）' },
  { code: 'EPR_WEEE', label: 'EPR 电子电气 WEEE 注册号' },
  { code: 'EPR_BATTERY', label: 'EPR 电池法注册号' },
  { code: 'SABER_SASO', label: '沙特 SABER / SASO 符合性认证' },
  { code: 'ESMA', label: '阿联酋 ESMA / ECAS 认证' },
  { code: 'MX_RFC', label: '墨西哥 RFC 税号 / IOR 备案' },
  { code: 'CHESTNY_ZNAK', label: '俄罗斯 Честный ЗНАК 诚实标签' },
  { code: 'EAC', label: '欧亚经济联盟 EAC 认证' },
  { code: 'RU_LABELING', label: '俄罗斯本地合规标签' },
  { code: 'CE_UKCA', label: 'CE / UKCA 符合性标志' },
  { code: 'FCC', label: '美国 FCC 无线/电磁兼容认证' },
  { code: 'UL_UN38_3', label: 'UL / UN38.3 电池与电气安全报告' },
  { code: 'FDA', label: '美国 FDA 注册/备案' },
  { code: 'CPSC_CPC', label: '美国 CPSC / CPC 儿童产品证书' },
  { code: 'EU_VAT', label: '欧盟 VAT / OSS / IOSS 税号' },
  { code: 'KSA_VAT', label: '沙特 ZATCA VAT 税号' },
  { code: 'UAE_VAT', label: '阿联酋 FTA VAT 税号' },
];

const COMPLIANCE_CATEGORIES: readonly { id: string; label: string }[] = [
  { id: 'general', label: '通用日用（general）' },
  { id: 'home_kitchen', label: '家居厨具（home_kitchen）' },
  { id: 'electronics', label: '消费电子（electronics）' },
  { id: 'battery_powered', label: '含电池设备（battery_powered）' },
  { id: 'wireless_rf', label: '无线射频（wireless_rf）' },
  { id: 'cosmetics_personal_care', label: '美妆个护（cosmetics_personal_care）' },
  { id: 'toys_kids', label: '儿童玩具（toys_kids）' },
  { id: 'food_supplements', label: '食品/膳食（food_supplements）' },
  { id: 'medical_health', label: '医疗健康（medical_health）' },
  { id: 'apparel_textiles', label: '服饰纺织（apparel_textiles）' },
];

const MARKET_ID_SET = new Set<string>(COMPLIANCE_MARKETS.map(m => m.id));
const SHA256_RE = /^[0-9a-f]{64}$/;
const CERT_TYPE_RE = /^[A-Z0-9][A-Z0-9_.-]{0,63}$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const CONTROL_RE = /[\x00-\x1f\x7f]/;

const STATUS_META: Record<string, { label: string; tone: string }> = {
  ACTIVE: { label: '有效', tone: 'success' },
  EXPIRING_SOON: { label: '30 天内到期', tone: 'warning' },
  EXPIRED: { label: '已过期', tone: 'danger' },
  REVOKED: { label: '已撤销', tone: 'danger' },
  NOT_YET_EFFECTIVE: { label: '未到生效日', tone: 'gray' },
};

const VAULT_ERRORS: Record<string, string> = {
  confirmation_required: '请核对冻结快照并明确勾选确认后再写入证照台账。',
  invalid_evidence_sha256: '原始证照证据 SHA-256 必须为 64 位小写十六进制字符串。',
  invalid_hts_10_code: 'HTS_10 证书编号必须包含合法的 10 位数字税则号。',
  invalid_hs_code: 'HS_CODE 证书编号格式无效，请核对 6–10 位海关编码。',
  compliance_expiry_before_issued: '到期日期不能早于签发日期。',
  revocation_reason_required: '撤销证照时必须填写撤销原因（1–300 字符）。',
  compliance_expected_record_sha256_required: '该 SKU × 市场 × 证照已存在记录，更新或撤销前请先读取并携带原记录 SHA-256 基线。',
  compliance_record_changed: '该证照记录已被其它窗口更新，已阻断覆盖；请刷新后重新核对。',
  idempotency_conflict: '该幂等请求键已绑定另一组参数，已阻断覆盖；请重新确认。',
};

export function isComplianceToolUnavailable(error: unknown): boolean {
  const msg = errorMessage(error);
  return msg === 'unknown_tool' || msg.includes('unknown_tool');
}

export function complianceVaultErrorText(error: unknown): string {
  const code = errorMessage(error);
  return VAULT_ERRORS[code] || errorText(error);
}

export function certStatusBadge(status: ComplianceItemStatus): { label: string; tone: string } {
  return STATUS_META[status] || { label: status || '未知', tone: 'gray' };
}

export function daysRemainingBadge(daysRemaining: number): { label: string; tone: string } {
  if (daysRemaining < 0) return { label: `已超期 ${Math.abs(daysRemaining)} 天`, tone: 'danger' };
  if (daysRemaining === 0) return { label: '今日到期', tone: 'warning' };
  return { label: `剩余 ${daysRemaining} 天`, tone: 'warning' };
}

export function applyComplianceDraftPatch(
  prev: ComplianceUpsertDraft,
  patch: Partial<ComplianceUpsertDraft>,
): ComplianceUpsertDraft {
  const next = { ...prev, ...patch };
  const identityChanged =
    (patch.sku !== undefined && patch.sku !== prev.sku) ||
    (patch.market_id !== undefined && patch.market_id !== prev.market_id) ||
    (patch.cert_type !== undefined && patch.cert_type !== prev.cert_type);
  if (identityChanged && !('expected_record_sha256' in patch)) {
    next.expected_record_sha256 = '';
  }
  return next;
}

export function gateStatusBadge(status: string | undefined): { label: string; tone: string } {
  if (status === 'PASS' || status === 'READY') return { label: status === 'PASS' ? '准入通过（PASS）' : 'READY', tone: 'success' };
  if (status === 'BLOCKED' || status === 'STOP') return { label: status === 'BLOCKED' ? '已阻断（BLOCKED）' : 'STOP', tone: 'danger' };
  if (status === 'HOLD') return { label: '待补齐（HOLD）', tone: 'warning' };
  return { label: status || '未知', tone: 'gray' };
}

export function isValidIsoDate(value: string): boolean {
  const trimmed = value.trim();
  if (!DATE_RE.test(trimmed)) return false;
  const parsed = Date.parse(`${trimmed}T00:00:00Z`);
  return Number.isFinite(parsed) && new Date(parsed).toISOString().slice(0, 10) === trimmed;
}

export function emptyComplianceDraft(marketId = 'amazon_eu'): ComplianceUpsertDraft {
  return {
    sku: '',
    market_id: MARKET_ID_SET.has(marketId) ? marketId : 'amazon_eu',
    cert_type: 'GPSR_EU_RP',
    certificate_ref: '',
    evidence_sha256: '',
    issuer: '',
    issued_at: '',
    expires_at: '',
    revoked: false,
    revocation_reason: '',
    expected_record_sha256: '',
    actor: 'operator',
  };
}

export function validateComplianceDraft(draft: ComplianceUpsertDraft): string | null {
  const sku = draft.sku.trim();
  if (!sku || sku.length > 128 || CONTROL_RE.test(sku)) return '请填写合法的商品 SKU（1–128 字符）。';
  const marketId = draft.market_id.trim();
  if (!MARKET_ID_SET.has(marketId)) return '请选择受支持的目标市场。';
  const certType = draft.cert_type.trim().toUpperCase();
  if (!CERT_TYPE_RE.test(certType)) return '证照代码格式无效（需以大写字母/数字开头，1–64 字符）。';
  const certRef = draft.certificate_ref.trim();
  if (!certRef || certRef.length > 160 || CONTROL_RE.test(certRef)) return '请填写证照编号 / 注册号（1–160 字符）。';
  if (certType === 'HTS_10') {
    const digits = certRef.replace(/[.\s-]/g, '');
    if (!/^[0-9][0-9.\s-]{4,19}[0-9]$/.test(certRef) || /[.\s-]{2,}/.test(certRef) || !/^\d{10}$/.test(digits)) {
      return VAULT_ERRORS.invalid_hts_10_code;
    }
  } else if (certType === 'HS_CODE') {
    const digits = certRef.replace(/[.\s-]/g, '');
    if (!/^[0-9][0-9.\s-]{4,19}[0-9]$/.test(certRef) || /[.\s-]{2,}/.test(certRef) || !/^\d{6,10}$/.test(digits)) {
      return VAULT_ERRORS.invalid_hs_code;
    }
  }
  const sha = draft.evidence_sha256.trim().toLowerCase();
  if (!SHA256_RE.test(sha)) return VAULT_ERRORS.invalid_evidence_sha256;
  const issuer = draft.issuer.trim();
  if (!issuer || issuer.length > 160 || CONTROL_RE.test(issuer)) return '请填写签发机构 / 认证主体（1–160 字符）。';
  if (!isValidIsoDate(draft.issued_at)) return '请明确填写合法的签发日期（YYYY-MM-DD）；系统不会自动编造当天日期。';
  const exp = draft.expires_at.trim();
  if (exp) {
    if (!isValidIsoDate(exp)) return '到期日期格式无效，请使用 YYYY-MM-DD（无固定期限请留空）。';
    if (exp < draft.issued_at.trim()) return VAULT_ERRORS.compliance_expiry_before_issued;
  }
  if (draft.revoked) {
    const reason = draft.revocation_reason.trim();
    if (!reason || reason.length > 300 || CONTROL_RE.test(reason)) return VAULT_ERRORS.revocation_reason_required;
  }
  const expectedSha = draft.expected_record_sha256.trim().toLowerCase();
  if (expectedSha && !SHA256_RE.test(expectedSha)) return '基线 record_sha256 格式无效（需为 64 位小写十六进制）。';
  const actor = draft.actor.trim();
  if (actor && (actor.length > 80 || CONTROL_RE.test(actor))) return '确认操作人长度不能超过 80 个字符。';
  return null;
}

export function complianceDraftFingerprint(draft: ComplianceUpsertDraft): string {
  return JSON.stringify([
    draft.sku.trim(),
    draft.market_id.trim(),
    draft.cert_type.trim().toUpperCase(),
    draft.certificate_ref.trim(),
    draft.evidence_sha256.trim().toLowerCase(),
    draft.issuer.trim(),
    draft.issued_at.trim(),
    draft.expires_at.trim(),
    draft.revoked,
    draft.revoked ? draft.revocation_reason.trim() : '',
    draft.expected_record_sha256.trim().toLowerCase(),
    draft.actor.trim() || 'operator',
  ]);
}

export function buildComplianceUpsertRequest(
  draft: ComplianceUpsertDraft,
  confirmed: boolean,
  idempotencyKey: string,
): Record<string, unknown> {
  if (!confirmed) throw Error('confirmation_required');
  const err = validateComplianceDraft(draft);
  if (err) throw Error(err);
  const key = idempotencyKey.trim();
  if (!key || key.length > 160) throw Error('invalid_idempotency_key');
  const payload: Record<string, unknown> = {
    sku: draft.sku.trim(),
    market_id: draft.market_id.trim(),
    cert_type: draft.cert_type.trim().toUpperCase(),
    certificate_ref: draft.certificate_ref.trim(),
    evidence_sha256: draft.evidence_sha256.trim().toLowerCase(),
    issuer: draft.issuer.trim(),
    issued_at: draft.issued_at.trim(),
    confirmed: true,
    idempotency_key: key,
  };
  if (draft.expires_at.trim()) payload.expires_at = draft.expires_at.trim();
  if (draft.revoked) {
    payload.revoked = true;
    payload.revocation_reason = draft.revocation_reason.trim();
  }
  if (draft.expected_record_sha256.trim()) {
    payload.expected_record_sha256 = draft.expected_record_sha256.trim().toLowerCase();
  }
  if (draft.actor.trim()) payload.actor = draft.actor.trim();
  return payload;
}

export function buildComplianceGateRequest(input: {
  sku: string;
  marketId: string;
  category?: string;
  fulfillmentMode?: string;
  entityType?: string;
  withinDays?: number;
  strictExpiring?: boolean;
}): Record<string, unknown> {
  const sku = input.sku.trim();
  if (!sku || sku.length > 128 || CONTROL_RE.test(sku)) throw Error('请先输入待评估的商品 SKU。');
  const marketId = input.marketId.trim();
  if (!MARKET_ID_SET.has(marketId)) throw Error('请选择受支持的目标市场。');
  const args: Record<string, unknown> = {
    sku,
    market_id: marketId,
    within_days: Math.max(0, Math.min(365, Math.trunc(input.withinDays ?? 30))),
    strict_expiring: input.strictExpiring === true,
  };
  if (input.category?.trim()) args.category = input.category.trim();
  if (input.fulfillmentMode?.trim()) args.fulfillment_mode = input.fulfillmentMode.trim();
  if (input.entityType?.trim()) args.entity_type = input.entityType.trim();
  return args;
}

function normalizeVaultItem(raw: unknown): ComplianceVaultItem | null {
  if (!raw || typeof raw !== 'object') return null;
  const r = raw as Record<string, unknown>;
  const sku = String(r.sku ?? '');
  const certType = String(r.cert_type ?? '');
  if (!sku && !certType) return null;
  return {
    cert_id: String(r.cert_id ?? `${sku}:${r.market_id ?? ''}:${certType}`),
    sku,
    market_id: String(r.market_id ?? ''),
    cert_type: certType,
    cert_label: String(r.cert_label ?? certType),
    certificate_ref: String(r.certificate_ref ?? ''),
    evidence_sha256: String(r.evidence_sha256 ?? ''),
    issuer: String(r.issuer ?? ''),
    issued_at: String(r.issued_at ?? ''),
    expires_at: typeof r.expires_at === 'string' && r.expires_at.trim() ? r.expires_at.trim() : null,
    days_remaining: typeof r.days_remaining === 'number' && Number.isFinite(r.days_remaining) ? Math.trunc(r.days_remaining) : null,
    status: String(r.status ?? 'ACTIVE'),
    revoked: r.revoked === true,
    revoked_at: typeof r.revoked_at === 'string' && r.revoked_at.trim() ? r.revoked_at.trim() : null,
    revocation_reason: typeof r.revocation_reason === 'string' ? r.revocation_reason : '',
    revision: typeof r.revision === 'number' && Number.isFinite(r.revision) ? Math.trunc(r.revision) : 1,
    record_sha256: String(r.record_sha256 ?? ''),
    actor: String(r.actor ?? ''),
    updated_at: typeof r.updated_at === 'string' && r.updated_at.trim() ? r.updated_at.trim() : null,
  };
}

export function normalizeVaultList(raw: unknown): ComplianceVaultListResult {
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const items = (Array.isArray(obj.items) ? obj.items : [])
    .map(normalizeVaultItem)
    .filter((x): x is ComplianceVaultItem => x !== null);
  const s = obj.summary && typeof obj.summary === 'object' ? (obj.summary as Record<string, unknown>) : {};
  const countOf = (st: string) => items.filter(i => i.status === st).length;
  const cert_catalog: ComplianceCertCatalogEntry[] = (Array.isArray(obj.cert_catalog) ? obj.cert_catalog : [])
    .filter((c): c is Record<string, unknown> => !!c && typeof c === 'object')
    .map(c => ({
      code: String(c.code ?? ''),
      label: String(c.label ?? c.code ?? ''),
      region: String(c.region ?? ''),
      aliases: Array.isArray(c.aliases) ? c.aliases.map(String) : [],
      expiry_recommended: c.expiry_recommended === true,
    }))
    .filter(c => !!c.code);
  return {
    schema: typeof obj.schema === 'string' ? obj.schema : undefined,
    as_of_date: typeof obj.as_of_date === 'string' && obj.as_of_date.trim() ? obj.as_of_date.trim() : null,
    within_days: typeof obj.within_days === 'number' ? Math.trunc(obj.within_days) : 30,
    count: typeof obj.count === 'number' ? Math.trunc(obj.count) : items.length,
    truncated: obj.truncated === true,
    summary: {
      total: typeof s.total === 'number' ? Math.trunc(s.total) : items.length,
      active_count: typeof s.active_count === 'number' ? Math.trunc(s.active_count) : countOf('ACTIVE'),
      expiring_soon_count: typeof s.expiring_soon_count === 'number' ? Math.trunc(s.expiring_soon_count) : countOf('EXPIRING_SOON'),
      expired_count: typeof s.expired_count === 'number' ? Math.trunc(s.expired_count) : countOf('EXPIRED'),
      revoked_count: typeof s.revoked_count === 'number' ? Math.trunc(s.revoked_count) : countOf('REVOKED'),
      not_yet_effective_count: typeof s.not_yet_effective_count === 'number' ? Math.trunc(s.not_yet_effective_count) : countOf('NOT_YET_EFFECTIVE'),
    },
    items,
    cert_catalog,
    read_only: obj.read_only !== false,
    external_execution_allowed: obj.external_execution_allowed === true,
  };
}

export function normalizeExpiringList(raw: unknown): ComplianceExpiringResult {
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const items = (Array.isArray(obj.items) ? obj.items : [])
    .map(normalizeVaultItem)
    .filter((x): x is ComplianceVaultItem => x !== null);
  return {
    schema: typeof obj.schema === 'string' ? obj.schema : undefined,
    as_of_date: typeof obj.as_of_date === 'string' && obj.as_of_date.trim() ? obj.as_of_date.trim() : null,
    within_days: typeof obj.within_days === 'number' ? Math.trunc(obj.within_days) : 30,
    include_expired: obj.include_expired !== false,
    count: typeof obj.count === 'number' ? Math.trunc(obj.count) : items.length,
    expired_count: typeof obj.expired_count === 'number' ? Math.trunc(obj.expired_count) : items.filter(i => i.status === 'EXPIRED').length,
    expiring_soon_count: typeof obj.expiring_soon_count === 'number' ? Math.trunc(obj.expiring_soon_count) : items.filter(i => i.status === 'EXPIRING_SOON').length,
    truncated: obj.truncated === true,
    items,
  };
}

function normalizeGateCertList(raw: unknown): ComplianceGateCertDetail[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item): ComplianceGateCertDetail | null => {
      if (typeof item === 'string') return { cert_type: item };
      if (!item || typeof item !== 'object') return null;
      const obj = item as Record<string, unknown>;
      return {
        cert_type: String(obj.cert_type ?? obj.code ?? ''),
        cert_label: typeof obj.cert_label === 'string' ? obj.cert_label : undefined,
        certificate_ref: typeof obj.certificate_ref === 'string' ? obj.certificate_ref : undefined,
        status: typeof obj.status === 'string' ? obj.status : undefined,
        expires_at: typeof obj.expires_at === 'string' ? obj.expires_at : null,
        days_remaining: typeof obj.days_remaining === 'number' ? Math.trunc(obj.days_remaining) : null,
        revocation_reason: typeof obj.revocation_reason === 'string' ? obj.revocation_reason : undefined,
      };
    })
    .filter((x): x is ComplianceGateCertDetail => x !== null && !!x.cert_type);
}

export function normalizeGateResult(raw: unknown): ComplianceGateResult {
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const warnings = (Array.isArray(obj.risk_warnings) ? obj.risk_warnings : []).map(w => {
    if (typeof w === 'string') return w;
    if (w && typeof w === 'object') {
      const m = (w as Record<string, unknown>).message || (w as Record<string, unknown>).code;
      return String(m ?? '');
    }
    return '';
  }).filter(Boolean);
  return {
    schema: typeof obj.schema === 'string' ? obj.schema : undefined,
    sku: String(obj.sku ?? ''),
    market_id: String(obj.market_id ?? ''),
    platform: String(obj.platform ?? ''),
    region: String(obj.region ?? ''),
    category: String(obj.category ?? 'general'),
    fulfillment_mode: String(obj.fulfillment_mode ?? ''),
    entity_type: typeof obj.entity_type === 'string' && obj.entity_type.trim() ? obj.entity_type.trim() : null,
    as_of_date: typeof obj.as_of_date === 'string' && obj.as_of_date.trim() ? obj.as_of_date.trim() : null,
    within_days: typeof obj.within_days === 'number' ? Math.trunc(obj.within_days) : 30,
    status: String(obj.status ?? 'BLOCKED'),
    preflight_status: String(obj.preflight_status ?? 'HOLD'),
    active_certs: Array.isArray(obj.active_certs) ? obj.active_certs.map(String) : [],
    missing_certs: Array.isArray(obj.missing_certs) ? obj.missing_certs.map(String) : [],
    expired_certs: normalizeGateCertList(obj.expired_certs),
    revoked_certs: normalizeGateCertList(obj.revoked_certs),
    not_yet_effective_certs: normalizeGateCertList(obj.not_yet_effective_certs),
    expiring_soon: normalizeGateCertList(obj.expiring_soon),
    blocking_reasons: Array.isArray(obj.blocking_reasons) ? obj.blocking_reasons.map(String) : [],
    expiring_reasons: Array.isArray(obj.expiring_reasons) ? obj.expiring_reasons.map(String) : [],
    risk_warnings: warnings,
    vault_record_count: typeof obj.vault_record_count === 'number' ? Math.trunc(obj.vault_record_count) : 0,
    read_only: obj.read_only !== false,
    external_execution_allowed: obj.external_execution_allowed === true,
  };
}

export function ComplianceVaultPanel({
  active = true,
  embedded = false,
  initialMarketId = 'amazon_eu',
  initialSku = '',
}: {
  active?: boolean;
  embedded?: boolean;
  initialMarketId?: string;
  initialSku?: string;
}) {
  const [filterSkuInput, setFilterSkuInput] = useState(initialSku);
  const [appliedSku, setAppliedSku] = useState(initialSku);
  const [filterMarket, setFilterMarket] = useState('');
  const [includeRevoked, setIncludeRevoked] = useState(true);
  const [withinDays, setWithinDays] = useState(30);

  const [vault, setVault] = useState<ComplianceVaultListResult | null>(null);
  const [expiring, setExpiring] = useState<ComplianceExpiringResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [vaultError, setVaultError] = useState('');
  const [vaultNotice, setVaultNotice] = useState('');

  const [gateSku, setGateSku] = useState(initialSku);
  const [gateMarket, setGateMarket] = useState(MARKET_ID_SET.has(initialMarketId) ? initialMarketId : 'amazon_eu');
  const [gateCategory, setGateCategory] = useState('general');
  const [gateMode, setGateMode] = useState(() => (COMPLIANCE_MARKETS.find(m => m.id === initialMarketId)?.modes[0] || 'FBA'));
  const [gateEntity, setGateEntity] = useState('');
  const [strictExpiring, setStrictExpiring] = useState(false);
  const [gateBusy, setGateBusy] = useState(false);
  const [gateError, setGateError] = useState('');
  const [gateResult, setGateResult] = useState<ComplianceGateResult | null>(null);

  const [draft, setDraft] = useState<ComplianceUpsertDraft>(() => ({
    ...emptyComplianceDraft(initialMarketId),
    sku: initialSku,
  }));
  const [draftError, setDraftError] = useState('');
  const [frozenDraft, setFrozenDraft] = useState<ComplianceUpsertDraft | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [upsertConfirmed, setUpsertConfirmed] = useState(false);
  const [upsertBusy, setUpsertBusy] = useState(false);
  const [upsertError, setUpsertError] = useState('');

  const vaultRevRef = useRef(0);
  const gateRevRef = useRef(0);
  const dialogRevRef = useRef(0);
  const upsertBusyRef = useRef(false);
  const upsertReqRef = useRef<{ fp: string; key: string } | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  const loadVault = useCallback(async (preserveNotice = false, skuOverride?: string) => {
    const rev = ++vaultRevRef.current;
    setLoading(true);
    setVaultError('');
    if (!preserveNotice) setVaultNotice('');
    const effectiveSku = (skuOverride !== undefined ? skuOverride : appliedSku).trim();
    const listArgs: Record<string, unknown> = {
      include_revoked: includeRevoked,
      within_days: withinDays,
      limit: 100,
    };
    const expArgs: Record<string, unknown> = {
      within_days: withinDays,
      include_expired: true,
      limit: 100,
    };
    if (effectiveSku) {
      listArgs.sku = effectiveSku;
      expArgs.sku = effectiveSku;
    }
    if (filterMarket && MARKET_ID_SET.has(filterMarket)) {
      listArgs.market_id = filterMarket;
      expArgs.market_id = filterMarket;
    }
    try {
      const [listRes, expRes] = await Promise.allSettled([
        api<unknown>('commerce_compliance_vault_get', listArgs),
        api<unknown>('commerce_compliance_vault_expiring', expArgs),
      ]);
      if (!mountedRef.current || rev !== vaultRevRef.current) return;
      if (listRes.status === 'fulfilled') {
        setVault(normalizeVaultList(listRes.value));
      } else if (isComplianceToolUnavailable(listRes.reason)) {
        setVaultNotice('合规证照台账接口尚未挂载（等待后端接入），本面板已就绪。');
      } else {
        setVaultError(complianceVaultErrorText(listRes.reason));
      }
      if (expRes.status === 'fulfilled') {
        setExpiring(normalizeExpiringList(expRes.value));
      } else if (!isComplianceToolUnavailable(expRes.reason) && listRes.status === 'fulfilled') {
        setVaultError(complianceVaultErrorText(expRes.reason));
      }
    } finally {
      if (mountedRef.current && rev === vaultRevRef.current) setLoading(false);
    }
  }, [appliedSku, filterMarket, includeRevoked, withinDays]);

  useEffect(() => {
    if (active) void loadVault(true);
  }, [active, loadVault]);

  if (!active) return null;

  function applyVaultFilter(event: FormEvent) {
    event.preventDefault();
    const trimmed = filterSkuInput.trim();
    if (trimmed === appliedSku) {
      void loadVault(false, trimmed);
    } else {
      setAppliedSku(trimmed);
    }
  }

  function updateDraft(patch: Partial<ComplianceUpsertDraft>) {
    setDraft(prev => applyComplianceDraftPatch(prev, patch));
    setFrozenDraft(null);
    setDraftError('');
  }

  function loadItemIntoDraft(item: ComplianceVaultItem, revokeMode = false) {
    setDraft({
      sku: item.sku,
      market_id: item.market_id,
      cert_type: item.cert_type,
      certificate_ref: item.certificate_ref,
      evidence_sha256: item.evidence_sha256,
      issuer: item.issuer,
      issued_at: item.issued_at,
      expires_at: item.expires_at || '',
      revoked: revokeMode ? true : item.revoked,
      revocation_reason: item.revocation_reason || '',
      expected_record_sha256: item.record_sha256,
      actor: item.actor || 'operator',
    });
    setFrozenDraft(null);
    setDraftError('');
  }

  function openUpsertConfirm(event: FormEvent) {
    event.preventDefault();
    if (upsertBusy || upsertBusyRef.current) return;
    const err = validateComplianceDraft(draft);
    if (err) {
      setDraftError(err);
      return;
    }
    const snap: ComplianceUpsertDraft = {
      sku: draft.sku.trim(),
      market_id: draft.market_id.trim(),
      cert_type: draft.cert_type.trim().toUpperCase(),
      certificate_ref: draft.certificate_ref.trim(),
      evidence_sha256: draft.evidence_sha256.trim().toLowerCase(),
      issuer: draft.issuer.trim(),
      issued_at: draft.issued_at.trim(),
      expires_at: draft.expires_at.trim(),
      revoked: draft.revoked,
      revocation_reason: draft.revoked ? draft.revocation_reason.trim() : '',
      expected_record_sha256: draft.expected_record_sha256.trim().toLowerCase(),
      actor: draft.actor.trim() || 'operator',
    };
    dialogRevRef.current += 1;
    upsertReqRef.current = null;
    setDraftError('');
    setFrozenDraft(snap);
    setUpsertConfirmed(false);
    setUpsertError('');
    setConfirmOpen(true);
  }

  function closeUpsertDialog() {
    if (upsertBusy || upsertBusyRef.current) return;
    dialogRevRef.current += 1;
    setConfirmOpen(false);
    setUpsertError('');
  }

  async function submitUpsert(event: FormEvent) {
    event.preventDefault();
    if (!frozenDraft || upsertBusy || upsertBusyRef.current || !upsertConfirmed) return;
    upsertBusyRef.current = true;
    const dialogRev = dialogRevRef.current;
    setUpsertBusy(true);
    setUpsertError('');
    try {
      const fp = complianceDraftFingerprint(frozenDraft);
      if (upsertReqRef.current?.fp !== fp) upsertReqRef.current = { fp, key: newKey() };
      const payload = buildComplianceUpsertRequest(frozenDraft, upsertConfirmed, upsertReqRef.current.key);
      const receipt = await api<ComplianceUpsertReceipt>('commerce_compliance_vault_upsert', payload);
      if (!mountedRef.current) return;
      if (dialogRev === dialogRevRef.current) {
        upsertReqRef.current = null;
        setConfirmOpen(false);
        setFrozenDraft(null);
      }
      const verb = receipt.action === 'revoked' ? '撤销' : receipt.action === 'updated' ? '更新' : '新建';
      setVaultNotice(
        receipt.reused
          ? `合规证照写入已幂等复用（${frozenDraft.sku} · ${frozenDraft.market_id} · ${frozenDraft.cert_type}），未重复记账。`
          : `已确认${verb}合规证照（${frozenDraft.sku} · ${frozenDraft.market_id} · ${frozenDraft.cert_type}），仅写本机台账，未触发外网操作。`,
      );
      if (receipt.item?.record_sha256) {
        const nextSha = receipt.item.record_sha256;
        setDraft(prev => (
          prev.sku.trim() === frozenDraft.sku
          && prev.market_id === frozenDraft.market_id
          && prev.cert_type.trim().toUpperCase() === frozenDraft.cert_type
            ? { ...prev, expected_record_sha256: nextSha }
            : prev
        ));
      }
    } catch (e) {
      if (mountedRef.current && dialogRev === dialogRevRef.current) {
        setUpsertError(
          isComplianceToolUnavailable(e)
            ? '合规证照写入接口尚未挂载，待后端接入后可用。'
            : complianceVaultErrorText(e),
        );
      }
      return;
    } finally {
      upsertBusyRef.current = false;
      if (mountedRef.current && dialogRev === dialogRevRef.current) setUpsertBusy(false);
    }
    await loadVault(true);
  }

  async function runGateEvaluate(event: FormEvent) {
    event.preventDefault();
    if (gateBusy) return;
    let payload: Record<string, unknown>;
    try {
      payload = buildComplianceGateRequest({
        sku: gateSku,
        marketId: gateMarket,
        category: gateCategory,
        fulfillmentMode: gateMode,
        entityType: gateEntity,
        withinDays,
        strictExpiring,
      });
    } catch (e) {
      setGateError(errorMessage(e));
      return;
    }
    const rev = ++gateRevRef.current;
    setGateBusy(true);
    setGateError('');
    try {
      const raw = await api<unknown>('commerce_compliance_gate_evaluate', payload);
      if (mountedRef.current && rev === gateRevRef.current) setGateResult(normalizeGateResult(raw));
    } catch (e) {
      if (mountedRef.current && rev === gateRevRef.current) {
        setGateResult(null);
        setGateError(
          isComplianceToolUnavailable(e)
            ? '合规准入门禁评估接口尚未挂载，待后端接入后可用。'
            : complianceVaultErrorText(e),
        );
      }
    } finally {
      if (mountedRef.current && rev === gateRevRef.current) setGateBusy(false);
    }
  }

  const gateMarketMeta = COMPLIANCE_MARKETS.find(m => m.id === gateMarket) || COMPLIANCE_MARKETS[0];
  const certOptions = vault?.cert_catalog?.length ? vault.cert_catalog : DEFAULT_CERT_TYPES;

  return (
    <div className={embedded ? undefined : 'r-page'} data-ai-page="platforms" data-ai-section="compliance-vault">
      <Panel
        title="SKU × 市场合规证照金库（Compliance Vault）"
        action={<Button disabled={loading} onClick={() => void loadVault()}>{loading ? '读取中…' : '刷新证照台账'}</Button>}
      >
        <div className="r-setup-strip" aria-label="合规台账边界">
          <div>
            <div className="r-tags">
              <Badge tone="blue">本地证照台账 · 确认后入库</Badge>
              <Badge tone="gray">多国证照与到期预警</Badge>
              {expiring && (expiring.expired_count > 0 || expiring.expiring_soon_count > 0) && (
                <Badge tone={expiring.expired_count > 0 ? 'danger' : 'warning'}>
                  已过期 {expiring.expired_count} · {expiring.within_days} 天内到期 {expiring.expiring_soon_count}
                </Badge>
              )}
            </div>
            <p>按 SKU × 市场登记 HTS-10、GPSR、EPR、SABER、ESMA、RFC、诚实标签等合规证照与原文 SHA-256 证据，缺证、过期或撤销即阻断准入，不代替外部注册机构或法务意见。</p>
          </div>
        </div>

        <form onSubmit={applyVaultFilter}>
          <div className="r-list-filters">
            <label className="ui-field">按 SKU 筛选
              <input maxLength={128} value={filterSkuInput} onChange={e => setFilterSkuInput(e.target.value)} placeholder="留空查看全部 SKU" />
            </label>
            <label className="ui-field">按目标市场筛选
              <select aria-label="证照市场筛选" value={filterMarket} onChange={e => setFilterMarket(e.target.value)}>
                <option value="">全部市场</option>
                {COMPLIANCE_MARKETS.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
              </select>
            </label>
            <label className="ui-field">到期预警窗口（天）
              <input
                type="number"
                min={0}
                max={365}
                value={withinDays}
                onChange={e => setWithinDays(Math.max(0, Math.min(365, Number(e.target.value) || 0)))}
              />
            </label>
            <label className="r-alert-confirm">
              <input type="checkbox" checked={includeRevoked} onChange={e => setIncludeRevoked(e.target.checked)} />
              <span>包含已撤销记录</span>
            </label>
            <div className="r-actions">
              <Button type="submit" disabled={loading}>筛选查询</Button>
              {(filterSkuInput || appliedSku) && (
                <Button disabled={loading} onClick={() => { setFilterSkuInput(''); setAppliedSku(''); }}>清除 SKU</Button>
              )}
            </div>
          </div>
        </form>

        <ErrorNotice>{vaultError}</ErrorNotice>
        {vaultNotice && <p className="r-feedback" role="status">{vaultNotice}</p>}

        {vault && (
          <dl className="r-breakdown" aria-label="合规证照汇总">
            <div><dt>证照总数</dt><dd className="r-number">{vault.summary.total}</dd></div>
            <div><dt>当前有效</dt><dd className="r-number">{vault.summary.active_count}</dd></div>
            <div><dt>{vault.within_days} 天内到期</dt><dd className="r-number">{vault.summary.expiring_soon_count}</dd></div>
            <div><dt>已过期</dt><dd className="r-number">{vault.summary.expired_count}</dd></div>
            <div><dt>已撤销</dt><dd className="r-number">{vault.summary.revoked_count}</dd></div>
            <div><dt>未生效</dt><dd className="r-number">{vault.summary.not_yet_effective_count}</dd></div>
          </dl>
        )}

        {expiring && expiring.items.length > 0 && (
          <div className="r-stage" aria-label="即将到期与已过期证照预警">
            <strong>到期与失效预警（按到期日升序）</strong>
            <ul className="r-operation-list">
              {expiring.items.map(item => {
                const badge = certStatusBadge(item.status);
                return (
                  <li key={`exp-${item.cert_id}`}>
                    <div>
                      <strong>{item.sku} · {item.market_id} · {item.cert_type}</strong>
                      <div className="r-tags">
                        <Badge tone={badge.tone}>{badge.label}</Badge>
                        <Badge tone="gray">到期日：{item.expires_at || '未提供'}</Badge>
                        {item.days_remaining !== null && (() => {
                          const rem = daysRemainingBadge(item.days_remaining);
                          return <Badge tone={rem.tone}>{rem.label}</Badge>;
                        })()}
                      </div>
                      <p>证照号：{item.certificate_ref} · 机构：{item.issuer}</p>
                    </div>
                    <div className="r-actions">
                      <Button onClick={() => loadItemIntoDraft(item, false)}>载入续期</Button>
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        )}

        {vault ? (
          vault.items.length > 0 ? (
            <div className="r-table-wrap" tabIndex={0} aria-label="SKU 合规证照台账表">
              <table>
                <thead>
                  <tr>
                    <th>SKU / 市场</th>
                    <th>证照类型与编号</th>
                    <th>状态与有效期</th>
                    <th>签发机构与证据 SHA-256</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {vault.items.map(item => {
                    const badge = certStatusBadge(item.status);
                    return (
                      <tr key={item.cert_id}>
                        <td>
                          <strong>{item.sku}</strong>
                          <div><Badge tone="gray">{item.market_id}</Badge></div>
                        </td>
                        <td className="r-readable">
                          <strong>{item.cert_type}</strong>
                          <div><code>{item.certificate_ref}</code></div>
                          {item.cert_label && item.cert_label !== item.cert_type && <small>{item.cert_label}</small>}
                        </td>
                        <td className="r-readable">
                          <Badge tone={badge.tone}>{badge.label}</Badge>
                          <div>签发：{item.issued_at || '—'}</div>
                          <div>到期：{item.expires_at || '长期/未设'}</div>
                          {item.revoked && item.revocation_reason && <small>撤销原因：{item.revocation_reason}</small>}
                        </td>
                        <td className="r-readable">
                          <div>{item.issuer}</div>
                          <div>证据：<code>{item.evidence_sha256.slice(0, 12)}</code> · v{item.revision}</div>
                        </td>
                        <td className="r-table-actions">
                          <div className="r-actions">
                            <Button onClick={() => loadItemIntoDraft(item, false)}>更新</Button>
                            {!item.revoked && <Button onClick={() => loadItemIntoDraft(item, true)}>撤销</Button>}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty>当前筛选条件下尚无已登记合规证照。</Empty>
          )
        ) : (
          !loading && !vaultError && !vaultNotice && <Empty>点击“刷新证照台账”读取本机合规证照记录。</Empty>
        )}
      </Panel>

      <Panel title="登记 / 更新 / 撤销证照（需冻结预检与二次确认）" action={<Badge tone="blue">幂等写入 · 失败关闭</Badge>}>
        <form onSubmit={openUpsertConfirm}>
          <div className="r-cost-fields">
            <label className="ui-field">商品 SKU（必填）
              <input required maxLength={128} value={draft.sku} onChange={e => updateDraft({ sku: e.target.value })} placeholder="如 SKU-HEATPAD-01" />
            </label>
            <label className="ui-field">目标市场（必填）
              <select aria-label="登记证照目标市场" value={draft.market_id} onChange={e => updateDraft({ market_id: e.target.value })}>
                {COMPLIANCE_MARKETS.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
              </select>
            </label>
            <label className="ui-field">证照代码（必填）
              <select aria-label="登记证照类型" value={draft.cert_type} onChange={e => updateDraft({ cert_type: e.target.value })}>
                {draft.cert_type && !certOptions.some(c => c.code === draft.cert_type) && (
                  <option value={draft.cert_type}>{draft.cert_type}</option>
                )}
                {certOptions.map(c => <option key={c.code} value={c.code}>{c.code} · {c.label}</option>)}
              </select>
            </label>
            <label className="ui-field">证照编号 / 注册号（必填）
              <input required maxLength={160} value={draft.certificate_ref} onChange={e => updateDraft({ certificate_ref: e.target.value })} placeholder="如 10 位 HTS / LUCID / SABER 编号" />
            </label>
            <label className="ui-field">签发机构 / 认证主体（必填）
              <input required maxLength={160} value={draft.issuer} onChange={e => updateDraft({ issuer: e.target.value })} placeholder="如 TÜV Rheinland / SASO / ZATCA" />
            </label>
            <label className="ui-field">原始证照证据 SHA-256（64 位小写十六进制，必填）
              <input required maxLength={64} value={draft.evidence_sha256} onChange={e => updateDraft({ evidence_sha256: e.target.value })} placeholder="64 位 SHA-256 摘要" />
            </label>
            <label className="ui-field">签发日期（YYYY-MM-DD，必填）
              <input type="date" required value={draft.issued_at} onChange={e => updateDraft({ issued_at: e.target.value })} />
            </label>
            <label className="ui-field">到期日期（YYYY-MM-DD，无固定到期日留空）
              <input type="date" value={draft.expires_at} onChange={e => updateDraft({ expires_at: e.target.value })} />
            </label>
            <label className="ui-field">确认操作人（actor）
              <input maxLength={80} value={draft.actor} onChange={e => updateDraft({ actor: e.target.value })} placeholder="operator" />
            </label>
          </div>
          {draft.expected_record_sha256 && (
            <p className="r-footnote">
              当前处于更新/撤销模式，已绑定原记录基线 SHA-256：<code>{draft.expected_record_sha256.slice(0, 16)}</code>
            </p>
          )}
          <label className="r-alert-confirm">
            <input type="checkbox" checked={draft.revoked} onChange={e => updateDraft({ revoked: e.target.checked })} />
            <span>标记为已撤销（revoked=true；撤销后将阻断该证照的准入门禁）</span>
          </label>
          {draft.revoked && (
            <label className="ui-field">撤销原因（必填，1–300 字符）
              <input required maxLength={300} value={draft.revocation_reason} onChange={e => updateDraft({ revocation_reason: e.target.value })} placeholder="填写撤销或作废依据" />
            </label>
          )}
          <ErrorNotice>{draftError}</ErrorNotice>
          <div className="r-form-actions">
            <Button type="submit" primary disabled={upsertBusy}>预检并确认登记</Button>
            <Button disabled={upsertBusy} onClick={() => { setDraft(emptyComplianceDraft(draft.market_id)); setFrozenDraft(null); setDraftError(''); }}>
              重置为新建草稿
            </Button>
          </div>
        </form>
      </Panel>

      <Panel title="SKU × 市场合规准入门禁评估（只读）" action={<Badge tone="blue">只读评估 · PASS / BLOCKED</Badge>}>
        <form onSubmit={e => void runGateEvaluate(e)}>
          <div className="r-cost-fields">
            <label className="ui-field">待评估 SKU
              <input required maxLength={128} value={gateSku} onChange={e => setGateSku(e.target.value)} placeholder="如 SKU-HEATPAD-01" />
            </label>
            <label className="ui-field">目标市场
              <select aria-label="门禁目标市场" value={gateMarket} onChange={e => {
                const next = e.target.value;
                setGateMarket(next);
                const meta = COMPLIANCE_MARKETS.find(m => m.id === next);
                if (meta && !meta.modes.includes(gateMode)) setGateMode(meta.modes[0]);
              }}>
                {COMPLIANCE_MARKETS.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
              </select>
            </label>
            <label className="ui-field">商品类目
              <select aria-label="门禁商品类目" value={gateCategory} onChange={e => setGateCategory(e.target.value)}>
                {COMPLIANCE_CATEGORIES.map(c => <option key={c.id} value={c.id}>{c.label}</option>)}
              </select>
            </label>
            <label className="ui-field">履约模式
              <select aria-label="门禁履约模式" value={gateMode} onChange={e => setGateMode(e.target.value)}>
                {gateMarketMeta.modes.map(m => <option key={m} value={m}>{m}</option>)}
              </select>
            </label>
            <label className="ui-field">主体类型（可选）
              <select aria-label="门禁主体类型" value={gateEntity} onChange={e => setGateEntity(e.target.value)}>
                <option value="">未指定（按保守口径）</option>
                <option value="cross_border">跨境主体（cross_border）</option>
                <option value="local_entity">本地主体（local_entity）</option>
                <option value="individual">个人主体（individual）</option>
              </select>
            </label>
          </div>
          <label className="r-alert-confirm">
            <input type="checkbox" checked={strictExpiring} onChange={e => setStrictExpiring(e.target.checked)} />
            <span>严格模式：将 {withinDays} 天内即将到期的证照也视为阻断项（strict_expiring=true）</span>
          </label>
          <div className="r-form-actions">
            <Button type="submit" primary disabled={gateBusy}>{gateBusy ? '评估中…' : '运行准入门禁评估'}</Button>
          </div>
        </form>
        <ErrorNotice>{gateError}</ErrorNotice>
        {gateResult && (
          <div className="r-stage" aria-label="合规门禁评估结果">
            <div className="r-scope-line">
              <Badge tone={gateStatusBadge(gateResult.status).tone}>{gateStatusBadge(gateResult.status).label}</Badge>
              <Badge tone={gateStatusBadge(gateResult.preflight_status).tone}>预检：{gateResult.preflight_status}</Badge>
              <span>{gateResult.sku} · {gateResult.market_id} · {gateResult.fulfillment_mode}</span>
              <span>已登记证照：{gateResult.vault_record_count} 条</span>
            </div>
            {gateResult.blocking_reasons.length > 0 && (
              <div className="alert error" role="alert">
                <strong>阻断原因：</strong>{gateResult.blocking_reasons.join('；')}
              </div>
            )}
            {gateResult.expiring_reasons.length > 0 && (
              <div className="alert" role="status">
                <strong>临期提示：</strong>{gateResult.expiring_reasons.join('；')}
              </div>
            )}
            <dl className="r-breakdown">
              <div><dt>有效证照</dt><dd>{gateResult.active_certs.join('、') || '无'}</dd></div>
              <div><dt>缺失证照</dt><dd>{gateResult.missing_certs.join('、') || '无'}</dd></div>
              <div><dt>已过期证照</dt><dd>{gateResult.expired_certs.map(c => c.cert_type).join('、') || '无'}</dd></div>
              <div><dt>已撤销证照</dt><dd>{gateResult.revoked_certs.map(c => c.cert_type).join('、') || '无'}</dd></div>
              <div><dt>临期证照</dt><dd>{gateResult.expiring_soon.map(c => c.cert_type).join('、') || '无'}</dd></div>
            </dl>
            {gateResult.risk_warnings.length > 0 && (
              <p className="r-footnote">风险提示：{gateResult.risk_warnings.join('；')}</p>
            )}
          </div>
        )}
      </Panel>

      {confirmOpen && frozenDraft && (
        <Dialog title="确认写入合规证照台账" close={closeUpsertDialog}>
          <form onSubmit={e => void submitUpsert(e)}>
            <div className="r-tags">
              <Badge tone="blue">{frozenDraft.sku}</Badge>
              <Badge tone="gray">{frozenDraft.market_id} · {frozenDraft.cert_type}</Badge>
              <Badge tone={frozenDraft.revoked ? 'danger' : frozenDraft.expected_record_sha256 ? 'warning' : 'success'}>
                {frozenDraft.revoked ? '撤销证照' : frozenDraft.expected_record_sha256 ? '更新已有证照' : '新建证照'}
              </Badge>
            </div>
            <ErrorNotice>{upsertError}</ErrorNotice>
            <dl className="r-breakdown" aria-label="冻结写入快照">
              <div><dt>证照编号</dt><dd><code>{frozenDraft.certificate_ref}</code></dd></div>
              <div><dt>签发机构</dt><dd>{frozenDraft.issuer}</dd></div>
              <div><dt>签发日期</dt><dd>{frozenDraft.issued_at}</dd></div>
              <div><dt>到期日期</dt><dd>{frozenDraft.expires_at || '无固定到期日（留空）'}</dd></div>
              <div><dt>证据 SHA-256</dt><dd><code>{frozenDraft.evidence_sha256.slice(0, 16)}…</code></dd></div>
              {frozenDraft.expected_record_sha256 && (
                <div><dt>原记录基线</dt><dd><code>{frozenDraft.expected_record_sha256.slice(0, 16)}…</code></dd></div>
              )}
              {frozenDraft.revoked && (
                <div><dt>撤销原因</dt><dd>{frozenDraft.revocation_reason}</dd></div>
              )}
              <div><dt>操作人</dt><dd>{frozenDraft.actor}</dd></div>
            </dl>
            <label className="r-alert-confirm">
              <input
                type="checkbox"
                required
                checked={upsertConfirmed}
                disabled={upsertBusy}
                onChange={e => setUpsertConfirmed(e.target.checked)}
              />
              <span>我已核对以上冻结证照信息与原始文件 SHA-256，确认原子写入本机合规证照台账（不发起任何外部平台操作）。</span>
            </label>
            <div className="r-form-actions">
              <Button type="submit" primary disabled={upsertBusy || !upsertConfirmed}>
                {upsertBusy ? '写入中…' : '确认写入证照台账'}
              </Button>
              <Button disabled={upsertBusy} onClick={closeUpsertDialog}>取消</Button>
            </div>
          </form>
        </Dialog>
      )}
    </div>
  );
}
