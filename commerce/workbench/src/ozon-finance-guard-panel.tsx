import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage, errorText, newKey } from './api';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

export interface OzonAccrualLine {
  entry_id: string;
  order_id?: string;
  line_id?: string;
  sku?: string;
  category: string;
  amount: string;
  currency: string;
  occurred_at?: string;
  document_ref?: string;
  raw_operation_type?: string;
  source?: string;
}

export interface OzonAccrualSyncResult {
  schema?: string;
  snapshot_id?: string;
  snapshot_sha256?: string;
  date_from: string;
  date_to: string;
  accrual_count: number;
  settlement_line_count: number;
  settlement_lines: OzonAccrualLine[];
  evidence?: { endpoint: string; page?: number; response_sha256?: string; count?: number }[];
  observed_at?: string;
  external_execution_allowed?: boolean;
}

export interface OzonPriceGuardItem {
  product_id?: number | null;
  offer_id: string;
  price: string | null;
  min_price: string | null;
  old_price?: string | null;
  marketing_seller_price?: string | null;
  currency_code?: string | null;
  auto_action_enabled: string;
  auto_action_risk: boolean;
}

export interface OzonPriceGuardReadResult {
  schema?: string;
  connection_id?: string;
  items: OzonPriceGuardItem[];
  total: number;
  auto_action_risk_count: number;
  response_sha256?: string;
  observed_at?: string;
  external_execution_allowed?: boolean;
}

export interface OzonPriceGuardLockResult {
  id: string;
  idempotency_key: string;
  offer_id: string;
  operator: string;
  status: 'accepted' | 'failed_rejected' | 'failed_before_dispatch' | 'unknown' | 'submitting' | string;
  request_sha256?: string;
  response_sha256?: string | null;
  error?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface AccrualCategorySummary {
  currency: string;
  categories: Record<string, string>;
  net_payout: string;
}

export interface LockDraft {
  offer_id: string;
  product_id: string;
  price: string;
  min_price: string;
  old_price: string;
  currency_code: string;
  operator: string;
  confirmed: boolean;
}

const MAX_ACCRUAL_DAYS = 31;
const DECIMAL_RE = /^([+-])?(\d+)(?:\.(\d+))?$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

const OZON_GUARD_ERRORS: Record<string, string> = {
  ozon_finance_store_not_configured: '尚未配置 Ozon 店铺凭据（Client-Id / Api-Key），请先在“平台数据”私有向导完成配置。',
  ozon_accrual_window_invalid: '日期窗口无效：结束日期须不早于开始日期，且跨度不超过 31 天。',
  ozon_price_guard_invalid_offer_id: '商品 offer_id 不能为空。',
  ozon_price_guard_invalid_currency: '币种必须为 3 位大写字母（如 RUB / CNY / USD）。',
  ozon_price_guard_invalid_price: '售价必须为合法十进制数字（不支持科学计数法）。',
  ozon_price_guard_invalid_min_price: '底价 min_price 必须为合法十进制数字。',
  ozon_price_guard_invalid_old_price: '划线价 old_price 必须为合法十进制数字。',
  ozon_price_guard_price_below_floor: '底价校验未通过：必须满足 0 < min_price <= price。',
  ozon_price_guard_old_price_below_price: '划线价 old_price 不能低于当前售价 price。',
  ozon_price_guard_confirmation_required: '请填写操作人并明确勾选确认后再执行底价锁写入。',
  ozon_price_guard_idempotency_conflict: '该幂等请求键已绑定另一组参数，已阻断覆盖；请核对原记录。',
  ozon_price_guard_invalid_product_id: 'product_id 必须为正整数。',
};

const CATEGORY_LABELS: Record<string, string> = {
  sale: '销售收入',
  commission: '平台佣金',
  fulfillment: '物流/履约/仓储',
  return: '退货/逆向',
  refund: '退款/补偿',
  advertising: '广告/推广',
  adjustment: '其它应计调整',
};

export function isOzonGuardUnavailable(error: unknown): boolean {
  const msg = errorMessage(error);
  return msg === 'unknown_tool' || msg.includes('unknown_tool');
}

export function ozonGuardErrorText(error: unknown): string {
  const code = errorMessage(error);
  return OZON_GUARD_ERRORS[code] || errorText(error);
}

/** Parse a finite non-scientific decimal string into exact BigInt scaled integer (scale = decimal places). */
export function parseExactDecimal(value: string): { unscaled: bigint; scale: number } | null {
  const trimmed = value.trim();
  const match = DECIMAL_RE.exec(trimmed);
  if (!match) return null;
  const [, sign, whole, frac = ''] = match;
  if (frac.length > 12 || whole.length > 18) return null;
  const digits = BigInt(whole + frac);
  return { unscaled: sign === '-' ? -digits : digits, scale: frac.length };
}

export function compareExactDecimals(a: string, b: string): number | null {
  const pa = parseExactDecimal(a);
  const pb = parseExactDecimal(b);
  if (!pa || !pb) return null;
  const maxScale = Math.max(pa.scale, pb.scale);
  const va = pa.unscaled * (10n ** BigInt(maxScale - pa.scale));
  const vb = pb.unscaled * (10n ** BigInt(maxScale - pb.scale));
  return va < vb ? -1 : va > vb ? 1 : 0;
}

function formatScaled(unscaled: bigint, scale: number): string {
  const neg = unscaled < 0n;
  const abs = (neg ? -unscaled : unscaled).toString();
  if (scale === 0) return (neg ? '-' : '') + abs;
  const padded = abs.padStart(scale + 1, '0');
  const intPart = padded.slice(0, -scale);
  const fracPart = padded.slice(-scale);
  return `${neg ? '-' : ''}${intPart}.${fracPart}`;
}

export function summarizeAccrualLines(lines: readonly OzonAccrualLine[]): AccrualCategorySummary[] {
  const groups = new Map<string, { scale: number; cats: Map<string, bigint>; net: bigint }>();
  for (const line of lines) {
    const parsed = parseExactDecimal(line.amount);
    if (!parsed) continue;
    const currency = (line.currency || '').trim().toUpperCase() || '未知币种';
    const cat = (line.category || 'adjustment').trim().toLowerCase();
    let entry = groups.get(currency);
    if (!entry) {
      entry = { scale: Math.max(2, parsed.scale), cats: new Map(), net: 0n };
      groups.set(currency, entry);
    }
    if (parsed.scale > entry.scale) {
      const factor = 10n ** BigInt(parsed.scale - entry.scale);
      entry.net *= factor;
      for (const [k, v] of entry.cats.entries()) entry.cats.set(k, v * factor);
      entry.scale = parsed.scale;
    }
    const scaled = parsed.unscaled * (10n ** BigInt(entry.scale - parsed.scale));
    entry.cats.set(cat, (entry.cats.get(cat) ?? 0n) + scaled);
    entry.net += scaled;
  }
  return [...groups.entries()].map(([currency, g]) => ({
    currency,
    categories: Object.fromEntries([...g.cats.entries()].map(([k, v]) => [k, formatScaled(v, g.scale)])),
    net_payout: formatScaled(g.net, g.scale),
  }));
}

export function validateAccrualWindow(dateFrom: string, dateTo: string): string | null {
  const f = dateFrom.trim();
  const t = dateTo.trim();
  if (!DATE_RE.test(f) || !DATE_RE.test(t)) return '请使用 YYYY-MM-DD 格式填写起止日期。';
  const start = Date.parse(`${f}T00:00:00Z`);
  const end = Date.parse(`${t}T00:00:00Z`);
  if (
    !Number.isFinite(start) ||
    !Number.isFinite(end) ||
    new Date(start).toISOString().slice(0, 10) !== f ||
    new Date(end).toISOString().slice(0, 10) !== t ||
    end < start
  ) {
    return OZON_GUARD_ERRORS.ozon_accrual_window_invalid;
  }
  const days = Math.round((end - start) / 86400000);
  if (days > MAX_ACCRUAL_DAYS) return OZON_GUARD_ERRORS.ozon_accrual_window_invalid;
  return null;
}

export function validateLockDraft(draft: LockDraft): string | null {
  if (!draft.offer_id.trim()) return OZON_GUARD_ERRORS.ozon_price_guard_invalid_offer_id;
  if (!/^[A-Z]{3}$/.test(draft.currency_code.trim().toUpperCase())) return OZON_GUARD_ERRORS.ozon_price_guard_invalid_currency;
  const priceCmpZero = compareExactDecimals(draft.price, '0');
  const minCmpZero = compareExactDecimals(draft.min_price, '0');
  if (priceCmpZero === null) return OZON_GUARD_ERRORS.ozon_price_guard_invalid_price;
  if (minCmpZero === null) return OZON_GUARD_ERRORS.ozon_price_guard_invalid_min_price;
  const priceCmpMin = compareExactDecimals(draft.price, draft.min_price);
  if (minCmpZero <= 0 || priceCmpMin === null || priceCmpMin < 0) return OZON_GUARD_ERRORS.ozon_price_guard_price_below_floor;
  if (draft.old_price.trim()) {
    const oldCmp = compareExactDecimals(draft.old_price, draft.price);
    if (oldCmp === null) return OZON_GUARD_ERRORS.ozon_price_guard_invalid_old_price;
    if (oldCmp < 0) return OZON_GUARD_ERRORS.ozon_price_guard_old_price_below_price;
  }
  if (draft.product_id.trim()) {
    const pid = draft.product_id.trim();
    const num = Number(pid);
    if (!/^[1-9]\d*$/.test(pid) || !Number.isSafeInteger(num) || num <= 0 || String(num) !== pid) {
      return OZON_GUARD_ERRORS.ozon_price_guard_invalid_product_id;
    }
  }
  if (!draft.operator.trim() || !draft.confirmed) return OZON_GUARD_ERRORS.ozon_price_guard_confirmation_required;
  return null;
}

export function lockRequestFingerprint(draft: LockDraft): string {
  return JSON.stringify([
    draft.offer_id.trim(),
    draft.product_id.trim(),
    draft.price.trim(),
    draft.min_price.trim(),
    draft.old_price.trim(),
    draft.currency_code.trim().toUpperCase(),
    draft.operator.trim(),
  ]);
}

export function buildPriceLockRequest(draft: LockDraft, idempotencyKey: string): Record<string, unknown> {
  const err = validateLockDraft(draft);
  if (err) throw Error(err);
  const key = idempotencyKey.trim();
  if (!key) throw Error('ozon_price_guard_idempotency_required');
  const payload: Record<string, unknown> = {
    offer_id: draft.offer_id.trim(),
    price: draft.price.trim(),
    min_price: draft.min_price.trim(),
    currency_code: draft.currency_code.trim().toUpperCase(),
    auto_action_enabled: 'DISABLED',
    min_price_for_auto_actions_enabled: true,
    operator: draft.operator.trim(),
    confirmed: true,
    idempotency_key: key,
  };
  if (draft.product_id.trim()) payload.product_id = Number(draft.product_id.trim());
  if (draft.old_price.trim()) payload.old_price = draft.old_price.trim();
  return payload;
}

export function lockOutcomeBadge(status: string): { label: string; tone: string; allowRetry: boolean } {
  if (status === 'accepted') return { label: '已接受底价锁（auto_action=DISABLED）', tone: 'success', allowRetry: false };
  if (status === 'failed_rejected') return { label: '平台明确拒收（4xx）', tone: 'danger', allowRetry: true };
  if (status === 'failed_before_dispatch') return { label: '发送前连接失败（未送达）', tone: 'warning', allowRetry: true };
  if (status === 'unknown') return { label: '结果未知 · 禁止自动重发（请先只读核对）', tone: 'danger', allowRetry: false };
  return { label: status || '处理中', tone: 'gray', allowRetry: false };
}

function defaultDateWindow(): { from: string; to: string } {
  const now = new Date();
  const from = new Date(now.getTime() - 7 * 86400000);
  const fmt = (d: Date) => d.toISOString().slice(0, 10);
  return { from: fmt(from), to: fmt(now) };
}

function showMoney(value: string | null | undefined, currency?: string | null): string {
  if (value === null || value === undefined || value === '') return '未提供（未知）';
  return currency ? `${value} ${currency}` : value;
}

export function OzonFinanceGuardPanel({ active = true, embedded = false }: { active?: boolean; embedded?: boolean }) {
  const initialWindow = defaultDateWindow();
  const [dateFrom, setDateFrom] = useState(initialWindow.from);
  const [dateTo, setDateTo] = useState(initialWindow.to);
  const [postingsInput, setPostingsInput] = useState('');
  const [accrualBusy, setAccrualBusy] = useState(false);
  const [accrualError, setAccrualError] = useState('');
  const [accrualNotice, setAccrualNotice] = useState('');
  const [accrualResult, setAccrualResult] = useState<OzonAccrualSyncResult | null>(null);

  const [offerFilter, setOfferFilter] = useState('');
  const [guardBusy, setGuardBusy] = useState(false);
  const [guardError, setGuardError] = useState('');
  const [guardNotice, setGuardNotice] = useState('');
  const [guardResult, setGuardResult] = useState<OzonPriceGuardReadResult | null>(null);

  const [lockDraft, setLockDraft] = useState<LockDraft | null>(null);
  const [lockBusy, setLockBusy] = useState(false);
  const [lockError, setLockError] = useState('');
  const [lockReceipt, setLockReceipt] = useState<OzonPriceGuardLockResult | null>(null);

  const accrualRevRef = useRef(0);
  const guardRevRef = useRef(0);
  const lockDialogRevRef = useRef(0);
  const lockReqRef = useRef<{ fp: string; key: string } | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  const runAccrualSync = async (event: FormEvent) => {
    event.preventDefault();
    if (accrualBusy) return;
    const windowErr = validateAccrualWindow(dateFrom, dateTo);
    if (windowErr) {
      setAccrualError(windowErr);
      return;
    }
    const rev = ++accrualRevRef.current;
    setAccrualBusy(true);
    setAccrualError('');
    setAccrualNotice('');
    try {
      const postings = postingsInput.split(/[,，\s]+/).map(s => s.trim()).filter(Boolean).slice(0, 100);
      const args: Record<string, unknown> = {
        date_from: dateFrom.trim(),
        date_to: dateTo.trim(),
        include_types: true,
        ...(postings.length ? { posting_numbers: postings } : {}),
      };
      const res = await api<OzonAccrualSyncResult>('commerce_ozon_accrual_sync', args);
      if (mountedRef.current && rev === accrualRevRef.current) setAccrualResult(res);
    } catch (e) {
      if (!mountedRef.current || rev !== accrualRevRef.current) return;
      setAccrualResult(null);
      if (isOzonGuardUnavailable(e)) setAccrualNotice('Ozon 2026 应计财务接口尚未挂载，本面板已就绪。');
      else setAccrualError(ozonGuardErrorText(e));
    } finally {
      if (mountedRef.current && rev === accrualRevRef.current) setAccrualBusy(false);
    }
  };

  const runGuardRead = useCallback(async (event?: FormEvent) => {
    event?.preventDefault();
    if (guardBusy) return;
    const rev = ++guardRevRef.current;
    setGuardBusy(true);
    setGuardError('');
    setGuardNotice('');
    try {
      const offers = offerFilter.split(/[,，\s]+/).map(s => s.trim()).filter(Boolean).slice(0, 100);
      const args: Record<string, unknown> = { limit: 100, ...(offers.length ? { offer_ids: offers } : {}) };
      const res = await api<OzonPriceGuardReadResult>('commerce_ozon_price_guard_read', args);
      if (mountedRef.current && rev === guardRevRef.current) setGuardResult(res);
    } catch (e) {
      if (!mountedRef.current || rev !== guardRevRef.current) return;
      setGuardResult(null);
      if (isOzonGuardUnavailable(e)) setGuardNotice('Ozon 底价锁只读扫描接口尚未挂载，本面板已就绪。');
      else setGuardError(ozonGuardErrorText(e));
    } finally {
      if (mountedRef.current && rev === guardRevRef.current) setGuardBusy(false);
    }
  }, [guardBusy, offerFilter]);

  function openLockDialog(item: OzonPriceGuardItem) {
    lockDialogRevRef.current += 1;
    lockReqRef.current = null;
    setLockError('');
    setLockReceipt(null);
    setLockBusy(false);
    setLockDraft({
      offer_id: item.offer_id,
      product_id: item.product_id != null ? String(item.product_id) : '',
      price: item.price || '',
      min_price: item.min_price && compareExactDecimals(item.min_price, '0') === 1 ? item.min_price : item.price || '',
      old_price: item.old_price || '',
      currency_code: (item.currency_code || 'RUB').toUpperCase(),
      operator: '',
      confirmed: false,
    });
  }

  function closeLockDialog() {
    lockDialogRevRef.current += 1;
    setLockDraft(null);
    setLockBusy(false);
    setLockError('');
  }

  async function submitPriceLock(event: FormEvent) {
    event.preventDefault();
    if (!lockDraft || lockBusy) return;
    if (lockReceipt && !lockOutcomeBadge(lockReceipt.status).allowRetry) {
      setLockError(
        lockReceipt.status === 'accepted'
          ? '该笔底价锁已被平台接受；如需调整请关闭弹窗并重新只读扫描。'
          : '上次写入处于未决或未知状态，严禁重复提交。请关闭弹窗并先执行“扫描自动入促风险”只读核对。',
      );
      return;
    }
    const validationError = validateLockDraft(lockDraft);
    if (validationError) {
      setLockError(validationError);
      return;
    }
    const dialogRev = lockDialogRevRef.current;
    setLockBusy(true);
    setLockError('');
    try {
      const fp = lockRequestFingerprint(lockDraft);
      if (lockReqRef.current?.fp !== fp) lockReqRef.current = { fp, key: newKey() };
      const payload = buildPriceLockRequest(lockDraft, lockReqRef.current.key);
      const res = await api<OzonPriceGuardLockResult>('commerce_ozon_price_guard_lock', payload);
      if (!mountedRef.current || dialogRev !== lockDialogRevRef.current) return;
      setLockReceipt(res);
      if (res.status === 'accepted' || res.status === 'failed_rejected' || res.status === 'failed_before_dispatch') {
        lockReqRef.current = null;
      }
    } catch (e) {
      if (mountedRef.current && dialogRev === lockDialogRevRef.current) {
        setLockError(isOzonGuardUnavailable(e) ? '底价锁写入接口尚未挂载。' : ozonGuardErrorText(e));
      }
    } finally {
      if (mountedRef.current && dialogRev === lockDialogRevRef.current) setLockBusy(false);
    }
  }

  if (!active) return null;

  const accrualSummaries = accrualResult ? summarizeAccrualLines(accrualResult.settlement_lines || []) : [];
  const accrualTruncated = Boolean(accrualResult && accrualResult.settlement_line_count > (accrualResult.settlement_lines?.length || 0));
  const receiptMeta = lockReceipt ? lockOutcomeBadge(lockReceipt.status) : null;
  const lockFrozen = Boolean(lockReceipt && receiptMeta && !receiptMeta.allowRetry);

  return (
    <div className={embedded ? undefined : 'r-page'} data-ai-page="live" data-ai-section="ozon-finance-guard">
      <Panel title="2026 应计财务同步（/v1/finance/accrual/*）" action={<Badge tone="blue">只读快照 · 不自动入账</Badge>}>
        <form onSubmit={e => void runAccrualSync(e)}>
          <div className="r-list-filters">
            <label className="ui-field">开始日期（date_from）
              <input type="date" aria-label="应计同步开始日期" value={dateFrom} onChange={e => setDateFrom(e.target.value)} required />
            </label>
            <label className="ui-field">结束日期（date_to，≤31 天）
              <input type="date" aria-label="应计同步结束日期" value={dateTo} onChange={e => setDateTo(e.target.value)} required />
            </label>
            <label className="ui-field">指定发货单号（posting_numbers，可选）
              <input value={postingsInput} onChange={e => setPostingsInput(e.target.value)} placeholder="留空按日拉取；多个用逗号分隔" maxLength={500} />
            </label>
          </div>
          <div className="r-form-actions">
            <Button type="submit" primary disabled={accrualBusy}>{accrualBusy ? '同步中…' : '只读拉取 2026 应计财务'}</Button>
          </div>
        </form>
        <ErrorNotice>{accrualError}</ErrorNotice>
        {accrualNotice && <p className="r-footnote" role="status">{accrualNotice}</p>}
        {accrualResult && (
          <div className="r-stage" aria-label="2026 应计财务结果">
            <div className="r-scope-line">
              <Badge tone="blue">只读快照</Badge>
              <span>周期：{accrualResult.date_from} — {accrualResult.date_to}</span>
              <span>原始应计：{accrualResult.accrual_count} 条</span>
              <span>投影明细：{accrualResult.settlement_line_count} 条</span>
              {accrualResult.snapshot_sha256 && <span>SHA-256：{accrualResult.snapshot_sha256.slice(0, 12)}</span>}
            </div>
            {accrualTruncated && (
              <p className="r-footnote" role="status">
                当前仅按返回的前 {accrualResult.settlement_lines.length} / {accrualResult.settlement_line_count} 条明细展示分类小计；完整全量汇总请核对本地快照。
              </p>
            )}
            {accrualSummaries.length > 0 ? (
              accrualSummaries.map(group => (
                <dl key={group.currency} className="r-breakdown">
                  {Object.entries(CATEGORY_LABELS).map(([cat, label]) => (
                    <div key={cat}>
                      <dt>{label}（{group.currency}）</dt>
                      <dd className="r-number">{showMoney(group.categories[cat], group.currency)}</dd>
                    </div>
                  ))}
                  <div className="r-total">
                    <dt>净回款合计（{group.currency}）</dt>
                    <dd className="r-number">{group.net_payout} {group.currency}</dd>
                  </div>
                </dl>
              ))
            ) : (
              <Empty>该日期窗口内暂无带金额的应计财务明细（缺失字段不会填 0）。</Empty>
            )}
          </div>
        )}
      </Panel>

      <Panel
        title="防自动入促底价锁（/v5/product/info/prices & /v1/product/import/prices）"
        action={<Button disabled={guardBusy} onClick={() => void runGuardRead()}>{guardBusy ? '扫描中…' : '扫描自动入促风险'}</Button>}
      >
        <form onSubmit={e => void runGuardRead(e)}>
          <div className="r-list-filters">
            <label className="ui-field">筛选 offer_id（逗号分隔，留空扫描最多 100 个 SKU）
              <input value={offerFilter} onChange={e => setOfferFilter(e.target.value)} placeholder="如 SKU-001, SKU-002" maxLength={500} />
            </label>
          </div>
          <div className="r-form-actions">
            <Button type="submit" primary disabled={guardBusy}>{guardBusy ? '扫描中…' : '只读核对售价与底价'}</Button>
          </div>
        </form>
        <ErrorNotice>{guardError}</ErrorNotice>
        {guardNotice && <p className="r-footnote" role="status">{guardNotice}</p>}
        {guardResult && (
          <div className="r-stage" aria-label="底价锁扫描结果">
            <div className="r-scope-line">
              <Badge tone={guardResult.auto_action_risk_count > 0 ? 'danger' : 'success'}>
                {guardResult.auto_action_risk_count > 0 ? `发现 ${guardResult.auto_action_risk_count} 个裸奔/高风险 SKU` : '全部已扫描 SKU 底价已锁'}
              </Badge>
              <span>共扫描：{guardResult.total} 个</span>
              {guardResult.response_sha256 && <span>SHA-256：{guardResult.response_sha256.slice(0, 12)}</span>}
            </div>
            {guardResult.items.length > 0 ? (
              <ul className="r-operation-list">
                {guardResult.items.map(item => (
                  <li key={`${item.offer_id}-${item.product_id ?? ''}`}>
                    <div>
                      <strong>{item.offer_id}</strong>
                      <div className="r-tags">
                        <Badge tone={item.auto_action_risk ? 'danger' : 'success'}>
                          {item.auto_action_risk ? '自动入促/底价风险' : '已锁底价'}
                        </Badge>
                        <Badge tone={item.auto_action_enabled === 'DISABLED' ? 'success' : 'warning'}>
                          auto_action: {item.auto_action_enabled}
                        </Badge>
                        {item.product_id != null && <Badge tone="gray">product_id: {item.product_id}</Badge>}
                      </div>
                      <p>
                        售价：{showMoney(item.price, item.currency_code)} · 底价 min_price：{showMoney(item.min_price, item.currency_code)}
                        {item.marketing_seller_price ? ` · 营销价：${showMoney(item.marketing_seller_price, item.currency_code)}` : ''}
                      </p>
                    </div>
                    <div className="r-actions">
                      <Button primary={item.auto_action_risk} disabled={!item.offer_id} onClick={() => openLockDialog(item)}>锁定底价</Button>
                    </div>
                  </li>
                ))}
              </ul>
            ) : (
              <Empty>未读到匹配的 Ozon 商品价格记录。</Empty>
            )}
          </div>
        )}
      </Panel>

      {lockDraft && (
        <Dialog title="确认执行 Ozon 单品底价锁" close={closeLockDialog}>
          <form onSubmit={e => void submitPriceLock(e)}>
            <p className="r-readable">
              即将单次调用 Ozon <code>/v1/product/import/prices</code>，将 <code>auto_action_enabled</code> 设为 <code>DISABLED</code> 并锁定底价。若返回结果未知，系统绝不自动重发。
            </p>
            <ErrorNotice>{lockError}</ErrorNotice>
            {lockReceipt && receiptMeta && (
              <div className="r-stage" aria-label="底价锁执行回执">
                <header>
                  <strong>执行回执 · {lockReceipt.id}</strong>
                  <Badge tone={receiptMeta.tone}>{receiptMeta.label}</Badge>
                </header>
                {lockReceipt.error && <p className="r-readable">回执代码：{lockReceipt.error}</p>}
                {lockReceipt.request_sha256 && <p className="r-footnote">请求摘要：{lockReceipt.request_sha256.slice(0, 16)}{lockReceipt.response_sha256 ? ` · 响应摘要：${lockReceipt.response_sha256.slice(0, 16)}` : ''}</p>}
              </div>
            )}
            <div className="r-cost-fields">
              <label className="ui-field">商品 offer_id
                <input required readOnly value={lockDraft.offer_id} />
              </label>
              <label className="ui-field">商品 product_id（可选正整数）
                <input value={lockDraft.product_id} disabled={lockBusy || lockFrozen} onChange={e => setLockDraft(d => d && ({ ...d, product_id: e.target.value }))} />
              </label>
              <label className="ui-field">结算币种（3 位大写）
                <input required maxLength={3} value={lockDraft.currency_code} disabled={lockBusy || lockFrozen} onChange={e => setLockDraft(d => d && ({ ...d, currency_code: e.target.value.toUpperCase() }))} />
              </label>
              <label className="ui-field">售价 price（须 ≥ min_price）
                <input required inputMode="decimal" value={lockDraft.price} disabled={lockBusy || lockFrozen} onChange={e => setLockDraft(d => d && ({ ...d, price: e.target.value }))} />
              </label>
              <label className="ui-field">底价 min_price（须 &gt; 0 且 ≤ price）
                <input required inputMode="decimal" value={lockDraft.min_price} disabled={lockBusy || lockFrozen} onChange={e => setLockDraft(d => d && ({ ...d, min_price: e.target.value }))} />
              </label>
              <label className="ui-field">划线价 old_price（可选，须 ≥ price）
                <input inputMode="decimal" value={lockDraft.old_price} disabled={lockBusy || lockFrozen} onChange={e => setLockDraft(d => d && ({ ...d, old_price: e.target.value }))} />
              </label>
              <label className="ui-field">确认操作人（operator）
                <input required maxLength={160} value={lockDraft.operator} disabled={lockBusy || lockFrozen} onChange={e => setLockDraft(d => d && ({ ...d, operator: e.target.value }))} placeholder="输入负责人姓名或代号" />
              </label>
            </div>
            <label className="r-alert-confirm">
              <input type="checkbox" required checked={lockDraft.confirmed} disabled={lockBusy || lockFrozen} onChange={e => setLockDraft(d => d && ({ ...d, confirmed: e.target.checked }))} />
              <span>我已核对 0 &lt; min_price ≤ price，明确授权执行单次真实 Ozon 写入以关闭自动入促（auto_action_enabled=DISABLED），并知悉结果未知时不自动重发。</span>
            </label>
            <div className="r-form-actions">
              <Button
                type="submit"
                primary
                disabled={lockBusy || !lockDraft.confirmed || lockFrozen}
              >
                {lockBusy ? '提交单次锁定中…' : '确认单次锁定底价'}
              </Button>
              <Button disabled={lockBusy} onClick={closeLockDialog}>关闭</Button>
            </div>
          </form>
        </Dialog>
      )}
    </div>
  );
}
