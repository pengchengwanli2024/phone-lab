import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage, errorText, newKey } from './api';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

export type CompanionSite = 'all' | '1688' | 'ozon' | 'amazon' | 'mercado' | 'analytics';

export interface CompanionMetadata {
  item_id?: string;
  market?: string;
  currency?: string;
  merchant?: string;
  moq_text?: string;
  rating_text?: string;
  sold_text?: string;
  fulfillment_hint?: string;
  analytics_source?: string;
  analytics_summary?: string;
}

export interface CompanionCaptureSummary {
  capture_sha256: string;
  sha256_prefix?: string;
  site: string;
  url: string;
  title: string;
  price_text?: string;
  observed_at?: string;
  image_count?: number;
  images?: string[];
  suggested_case_id?: string | null;
  integrity_verified?: boolean;
  imported?: boolean;
  import_count?: number;
  imports?: { case_id: string; entry_id?: string; imported_at?: string }[];
  metadata?: CompanionMetadata;
}

export interface CompanionCaseOption {
  id: string;
  label: string;
}

export interface CompanionImportResult {
  ok?: boolean;
  capture_sha256?: string;
  case_id?: string;
  entry_id?: string;
  reused?: boolean;
  already_imported?: boolean;
}

export const COMPANION_SITES: readonly { id: CompanionSite; label: string }[] = [
  { id: 'all', label: '全部站点' },
  { id: '1688', label: '1688 货源' },
  { id: 'ozon', label: 'Ozon' },
  { id: 'amazon', label: 'Amazon' },
  { id: 'mercado', label: '美客多' },
  { id: 'analytics', label: '选品工具' },
];

export function isCompanionToolUnavailable(error: unknown): boolean {
  const msg = errorMessage(error);
  return msg === 'unknown_tool' || msg.includes('unknown_tool');
}

export function defaultEvidenceKindForSite(site: string): 'supplier' | 'competitor' | 'market' {
  const normalized = site.trim().toLowerCase();
  if (normalized === '1688') return 'supplier';
  if (normalized === 'analytics' || normalized === 'generic') return 'market';
  return 'competitor';
}

export function shortSha(sha: string | null | undefined): string {
  const trimmed = (sha || '').trim();
  return trimmed ? trimmed.slice(0, 12) : '未提供';
}

export function formatObservedTime(value: string | null | undefined): string {
  if (!value) return '时间未记录';
  const parsed = new Date(value);
  return Number.isFinite(parsed.getTime()) ? parsed.toLocaleString('zh-CN', { hour12: false }) : '时间未记录';
}

export function safeHttpUrl(url: string | null | undefined): string {
  if (!url) return '';
  try {
    const parsed = new URL(url.trim());
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.toString() : '';
  } catch {
    return '';
  }
}

export function normalizeMarketCode(value: string | null | undefined): string {
  const upper = (value || '').trim().toUpperCase();
  return /^(?:[A-Z]{2}|GLOBAL)$/.test(upper) ? upper : '';
}

export function resolveInitialCaseId(input: {
  boundCaseId?: string | null;
  suggestedCaseId?: string | null;
  caseOptions: readonly CompanionCaseOption[];
}): string {
  const bound = (input.boundCaseId || '').trim();
  const suggested = (input.suggestedCaseId || '').trim();
  if (input.caseOptions.length > 0) {
    if (bound && input.caseOptions.some(c => c.id === bound)) return bound;
    if (suggested && input.caseOptions.some(c => c.id === suggested)) return suggested;
    return input.caseOptions[0].id;
  }
  return bound || suggested || '';
}

export function parseCaptureList(raw: unknown): CompanionCaptureSummary[] {
  if (!raw || typeof raw !== 'object') return [];
  const obj = raw as Record<string, unknown>;
  const rows = Array.isArray(obj.captures) ? obj.captures : Array.isArray(obj.items) ? obj.items : [];
  return rows
    .filter((row): row is Record<string, unknown> => !!row && typeof row === 'object')
    .map(row => {
      const imports = Array.isArray(row.imports)
        ? row.imports
            .filter((x): x is Record<string, unknown> => !!x && typeof x === 'object')
            .map(x => ({
              case_id: String(x.case_id ?? ''),
              entry_id: typeof x.entry_id === 'string' ? x.entry_id : undefined,
              imported_at: typeof x.imported_at === 'string' ? x.imported_at : undefined,
            }))
            .filter(x => !!x.case_id)
        : [];
      const images = Array.isArray(row.images) ? row.images.map(String).filter(u => !!safeHttpUrl(u)) : [];
      const meta = row.metadata && typeof row.metadata === 'object' ? (row.metadata as CompanionMetadata) : undefined;
      return {
        capture_sha256: String(row.capture_sha256 ?? ''),
        sha256_prefix: typeof row.sha256_prefix === 'string' ? row.sha256_prefix : undefined,
        site: String(row.site ?? 'generic'),
        url: String(row.url ?? ''),
        title: String(row.title ?? '未命名采集记录'),
        price_text: typeof row.price_text === 'string' ? row.price_text : undefined,
        observed_at: typeof row.observed_at === 'string' ? row.observed_at : undefined,
        image_count: typeof row.image_count === 'number' ? row.image_count : images.length,
        images,
        suggested_case_id: typeof row.suggested_case_id === 'string' ? row.suggested_case_id : typeof row.case_id === 'string' ? row.case_id : null,
        integrity_verified: row.integrity_verified !== false,
        imported: typeof row.imported === 'boolean' ? row.imported : imports.length > 0,
        import_count: typeof row.import_count === 'number' ? row.import_count : imports.length,
        imports,
        metadata: meta,
      };
    })
    .filter(item => !!item.capture_sha256);
}

export function buildImportRequest(input: {
  captureSha256: string;
  caseId: string;
  expectedDossierSha256: string;
  idempotencyKey: string;
  kind?: string;
  market?: string;
  actor?: string;
}): Record<string, string> {
  const capture_sha256 = input.captureSha256.trim();
  const case_id = input.caseId.trim();
  const expected_dossier_sha256 = input.expectedDossierSha256.trim();
  const idempotency_key = input.idempotencyKey.trim();
  if (!capture_sha256) throw Error('capture_sha256_required');
  if (!case_id) throw Error('case_id_required');
  if (!expected_dossier_sha256) throw Error('expected_dossier_sha256_required');
  if (!idempotency_key) throw Error('idempotency_key_required');
  const out: Record<string, string> = {
    capture_sha256,
    case_id,
    expected_dossier_sha256,
    idempotency_key,
  };
  if (input.kind?.trim()) out.kind = input.kind.trim();
  if (input.market !== undefined && input.market.trim()) {
    const market = normalizeMarketCode(input.market);
    if (!market) throw Error('invalid_market_code');
    out.market = market;
  }
  if (input.actor?.trim()) out.actor = input.actor.trim();
  return out;
}

export function CompanionInboxPanel({
  active = true,
  caseId: boundCaseId = '',
  expectedDossierSha256: boundDossierSha = '',
  cases: providedCases,
  onImported,
}: {
  active?: boolean;
  caseId?: string;
  expectedDossierSha256?: string;
  cases?: CompanionCaseOption[];
  onImported?: (result: CompanionImportResult) => Promise<void> | void;
}) {
  const [site, setSite] = useState<CompanionSite>('all');
  const [importedFilter, setImportedFilter] = useState<'all' | 'pending' | 'imported'>('all');
  const [captures, setCaptures] = useState<CompanionCaptureSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  const [detail, setDetail] = useState<CompanionCaptureSummary | null>(null);
  const [detailBusy, setDetailBusy] = useState(false);

  const [importing, setImporting] = useState<CompanionCaptureSummary | null>(null);
  const [caseOptions, setCaseOptions] = useState<CompanionCaseOption[]>(providedCases || []);
  const [targetCaseId, setTargetCaseId] = useState(boundCaseId);
  const [dossierSha, setDossierSha] = useState(boundCaseId ? boundDossierSha : '');
  const [dossierBusy, setDossierBusy] = useState(false);
  const [importKind, setImportKind] = useState<'supplier' | 'competitor' | 'market'>('competitor');
  const [importMarket, setImportMarket] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [submitBusy, setSubmitBusy] = useState(false);
  const [dialogError, setDialogError] = useState('');

  const listRevRef = useRef(0);
  const detailRevRef = useRef(0);
  const dossierRevRef = useRef(0);
  const importDialogRevRef = useRef(0);
  const importReqRef = useRef<{ fp: string; key: string } | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    if (providedCases) setCaseOptions(providedCases);
  }, [providedCases]);

  const loadCaptures = useCallback(async (preserveNotice = false) => {
    const rev = ++listRevRef.current;
    setLoading(true);
    setError('');
    try {
      const args: Record<string, unknown> = { limit: 50 };
      if (site !== 'all') args.site = site;
      if (importedFilter === 'imported') args.imported = true;
      else if (importedFilter === 'pending') args.imported = false;
      const raw = await api<unknown>('commerce_companion_captures_list', args);
      if (!mountedRef.current || rev !== listRevRef.current) return;
      setCaptures(parseCaptureList(raw));
      if (!preserveNotice) setNotice('');
    } catch (e) {
      if (!mountedRef.current || rev !== listRevRef.current) return;
      setCaptures([]);
      if (isCompanionToolUnavailable(e)) {
        setNotice('浏览器插件采集收件箱接口尚未挂载（等待后端接入），本面板已就绪。');
      } else {
        setError(errorText(e));
      }
    } finally {
      if (mountedRef.current && rev === listRevRef.current) setLoading(false);
    }
  }, [site, importedFilter]);

  useEffect(() => {
    if (active) void loadCaptures();
  }, [active, loadCaptures]);

  const loadDossierSha = useCallback(async (nextCaseId: string) => {
    const rev = ++dossierRevRef.current;
    setDossierSha('');
    setDialogError('');
    if (!nextCaseId) {
      setDossierBusy(false);
      return;
    }
    if (boundCaseId && nextCaseId === boundCaseId && boundDossierSha) {
      setDossierSha(boundDossierSha);
      setDossierBusy(false);
      return;
    }
    setDossierBusy(true);
    try {
      const res = await api<{ dossier_sha256?: string }>('commerce_product_evidence_get', { case_id: nextCaseId });
      if (!mountedRef.current || rev !== dossierRevRef.current) return;
      if (res.dossier_sha256) setDossierSha(res.dossier_sha256);
      else setDialogError('未能读取目标商品的证据版本摘要（dossier_sha256），请刷新后重试。');
    } catch (e) {
      if (mountedRef.current && rev === dossierRevRef.current) setDialogError(errorText(e));
    } finally {
      if (mountedRef.current && rev === dossierRevRef.current) setDossierBusy(false);
    }
  }, [boundCaseId, boundDossierSha]);

  async function openDetail(item: CompanionCaptureSummary) {
    const rev = ++detailRevRef.current;
    setDetail(item);
    setDetailBusy(true);
    setError('');
    try {
      const raw = await api<Record<string, unknown>>('commerce_companion_capture_get', { capture_sha256: item.capture_sha256 });
      if (!mountedRef.current || rev !== detailRevRef.current) return;
      const merged = raw.capture && typeof raw.capture === 'object'
        ? { ...raw, ...(raw.capture as Record<string, unknown>) }
        : raw;
      const parsed = parseCaptureList({ captures: [merged] })[0];
      if (parsed) setDetail(parsed);
    } catch (e) {
      if (mountedRef.current && rev === detailRevRef.current && !isCompanionToolUnavailable(e)) setError(errorText(e));
    } finally {
      if (mountedRef.current && rev === detailRevRef.current) setDetailBusy(false);
    }
  }

  function closeImportDialog() {
    importDialogRevRef.current += 1;
    dossierRevRef.current += 1;
    setImporting(null);
    setDossierBusy(false);
    setSubmitBusy(false);
  }

  async function openImportDialog(item: CompanionCaptureSummary) {
    const dialogRev = ++importDialogRevRef.current;
    dossierRevRef.current += 1;
    setImporting(item);
    setImportKind(defaultEvidenceKindForSite(item.site));
    setImportMarket(normalizeMarketCode(item.metadata?.market));
    setConfirmed(false);
    setDialogError('');
    setSubmitBusy(false);
    importReqRef.current = null;
    const initialCase = resolveInitialCaseId({
      boundCaseId,
      suggestedCaseId: item.suggested_case_id,
      caseOptions,
    });
    setTargetCaseId(initialCase);
    if (!providedCases && !caseOptions.length) {
      try {
        const res = await api<{ cases?: { id: string; name?: string; scope?: { label?: string; sku?: string } }[] }>('commerce_agent_cases', {});
        if (!mountedRef.current || dialogRev !== importDialogRevRef.current) return;
        if (Array.isArray(res.cases)) {
          const mapped = res.cases.map(c => ({
            id: c.id,
            label: c.name || c.scope?.label || c.scope?.sku || c.id.slice(0, 8),
          }));
          setCaseOptions(mapped);
          const pick = resolveInitialCaseId({
            boundCaseId,
            suggestedCaseId: item.suggested_case_id,
            caseOptions: mapped,
          });
          setTargetCaseId(pick);
          if (pick) void loadDossierSha(pick);
          else setDossierSha('');
          return;
        }
      } catch {
        if (!mountedRef.current || dialogRev !== importDialogRevRef.current) return;
      }
    }
    if (initialCase) void loadDossierSha(initialCase);
    else setDossierSha('');
  }

  async function submitImport(event: FormEvent) {
    event.preventDefault();
    if (!importing || submitBusy || dossierBusy || !confirmed) return;
    if (importMarket.trim() && !normalizeMarketCode(importMarket)) {
      setDialogError('市场代码必须为 2 位大写国家码（如 RU、US、DE、MX、BR）或 GLOBAL，或留空。');
      return;
    }
    const dialogRev = importDialogRevRef.current;
    setSubmitBusy(true);
    setDialogError('');
    let result: CompanionImportResult;
    try {
      const normalizedMarket = importMarket.trim() ? normalizeMarketCode(importMarket) : '';
      const fp = JSON.stringify([importing.capture_sha256, targetCaseId.trim(), dossierSha.trim(), importKind, normalizedMarket]);
      if (importReqRef.current?.fp !== fp) importReqRef.current = { fp, key: newKey() };
      const payload = buildImportRequest({
        captureSha256: importing.capture_sha256,
        caseId: targetCaseId,
        expectedDossierSha256: dossierSha,
        idempotencyKey: importReqRef.current.key,
        kind: importKind,
        market: normalizedMarket || undefined,
        actor: 'workbench-user',
      });
      result = await api<CompanionImportResult>('commerce_companion_capture_import', payload);
      if (!mountedRef.current) return;
      if (dialogRev === importDialogRevRef.current) {
        importReqRef.current = null;
        setImporting(null);
      }
      setNotice(result.reused || result.already_imported ? '该采集记录已导入过目标商品（幂等回执复用）。' : '已导入为商品待核实证据；未触发任何外部采购或上架操作。');
    } catch (e) {
      if (mountedRef.current && dialogRev === importDialogRevRef.current) {
        setDialogError(isCompanionToolUnavailable(e) ? '采集导入接口尚未挂载，待后端接入后可用。' : errorText(e));
      }
      return;
    } finally {
      if (mountedRef.current && dialogRev === importDialogRevRef.current) setSubmitBusy(false);
    }
    try {
      await loadCaptures(true);
      await onImported?.(result);
    } catch (postErr) {
      if (mountedRef.current) setError(errorText(postErr));
    }
  }

  return (
    <Panel
      title="Chrome 伴侣采集收件箱"
      action={<Button disabled={loading} onClick={() => void loadCaptures()}>{loading ? '读取中…' : '刷新采集记录'}</Button>}
    >
      <ErrorNotice>{error}</ErrorNotice>
      {notice && <p className="r-feedback" role="status">{notice}</p>}
      <div className="r-tabs" role="group" aria-label="采集站点筛选">
        {COMPANION_SITES.map(item => (
          <Button key={item.id} aria-pressed={site === item.id} onClick={() => setSite(item.id)}>
            {item.label}
          </Button>
        ))}
      </div>
      <div className="r-list-filters">
        <label className="ui-field">导入状态
          <select aria-label="采集导入状态筛选" value={importedFilter} onChange={e => setImportedFilter(e.target.value as 'all' | 'pending' | 'imported')}>
            <option value="all">全部记录</option>
            <option value="pending">待导入</option>
            <option value="imported">已导入商品证据</option>
          </select>
        </label>
      </div>
      {captures.length ? (
        <ul className="r-operation-list">
          {captures.map(item => {
            const metaParts = [
              item.price_text,
              item.metadata?.merchant,
              item.metadata?.market,
              item.metadata?.item_id ? `ID ${item.metadata.item_id}` : '',
              item.metadata?.moq_text,
              item.metadata?.rating_text,
              item.metadata?.sold_text,
              item.metadata?.analytics_source,
              item.metadata?.analytics_summary,
            ].filter(Boolean);
            return (
              <li key={item.capture_sha256}>
                <div>
                  <strong>{item.title}</strong>
                  <div className="r-tags">
                    <Badge tone="blue">{item.site}</Badge>
                    <Badge tone="gray">SHA-256 {item.sha256_prefix || shortSha(item.capture_sha256)}</Badge>
                    <Badge tone={item.imported ? 'success' : 'warning'}>{item.imported ? '已导入证据' : '待导入'}</Badge>
                    {item.image_count ? <Badge tone="gray">{item.image_count} 张图</Badge> : null}
                  </div>
                  <p>{[formatObservedTime(item.observed_at), ...metaParts].join(' · ')}</p>
                </div>
                <div className="r-actions">
                  <Button onClick={() => void openDetail(item)}>核对原采集</Button>
                  <Button primary={!item.imported} onClick={() => void openImportDialog(item)}>导入商品证据</Button>
                </div>
              </li>
            );
          })}
        </ul>
      ) : (
        <Empty>{loading ? '正在读取本机采集记录…' : '当前筛选下没有本机 Chrome 伴侣采集记录。'}</Empty>
      )}

      {detail && (
        <Dialog title="采集记录核对" close={() => { detailRevRef.current += 1; setDetail(null); }}>
          <h3>{detail.title}</h3>
          <div className="r-tags">
            <Badge tone="blue">{detail.site}</Badge>
            <Badge tone="gray">SHA-256 {shortSha(detail.capture_sha256)}</Badge>
            {detail.integrity_verified && <Badge tone="success">完整性已校验</Badge>}
            {detailBusy && <Badge tone="gray">正在校验完整摘要…</Badge>}
          </div>
          <dl className="r-notification-state">
            <dt>完整 SHA-256</dt><dd className="r-readable">{detail.capture_sha256}</dd>
            <dt>采集时间</dt><dd>{formatObservedTime(detail.observed_at)}</dd>
            <dt>价格文本</dt><dd>{detail.price_text || '未提供'}</dd>
            <dt>商家/卖家</dt><dd>{detail.metadata?.merchant || '未提供'}</dd>
            <dt>市场/站点</dt><dd>{detail.metadata?.market || '未提供'}</dd>
            <dt>商品标识</dt><dd>{detail.metadata?.item_id || '未提供'}</dd>
            <dt>来源链接</dt><dd className="r-readable">{safeHttpUrl(detail.url) || '未提供'}</dd>
          </dl>
          <p className="r-footnote">本机只读采集副本，不含浏览器 Cookie 或登录凭据。</p>
        </Dialog>
      )}

      {importing && (
        <Dialog title="确认导入浏览器采集记录" close={closeImportDialog}>
          <form onSubmit={e => void submitImport(e)}>
            <p className="r-readable"><strong>{importing.title}</strong></p>
            <div className="r-tags">
              <Badge tone="blue">{importing.site}</Badge>
              <Badge tone="gray">SHA-256 {shortSha(importing.capture_sha256)}</Badge>
            </div>
            <ErrorNotice>{dialogError}</ErrorNotice>
            <label className="ui-field">目标商品工作项
              {caseOptions.length > 0 ? (
                <select
                  aria-label="导入目标商品工作项"
                  required
                  value={targetCaseId}
                  disabled={submitBusy}
                  onChange={e => {
                    const nextId = e.target.value;
                    setTargetCaseId(nextId);
                    void loadDossierSha(nextId);
                  }}
                >
                  <option value="">请选择商品工作项</option>
                  {caseOptions.map(c => <option key={c.id} value={c.id}>{c.label} (#{c.id.slice(0, 8)})</option>)}
                </select>
              ) : (
                <input
                  required
                  value={targetCaseId}
                  disabled={submitBusy}
                  onChange={e => {
                    dossierRevRef.current += 1;
                    setTargetCaseId(e.target.value);
                    setDossierSha('');
                    setDossierBusy(false);
                  }}
                  onBlur={() => { if (targetCaseId.trim()) void loadDossierSha(targetCaseId.trim()); }}
                  placeholder="输入目标商品 case_id"
                />
              )}
            </label>
            <label className="ui-field">证据类型
              <select aria-label="导入证据类型" value={importKind} disabled={submitBusy} onChange={e => setImportKind(e.target.value as 'supplier' | 'competitor' | 'market')}>
                <option value="supplier">货源依据（supplier）</option>
                <option value="competitor">竞品依据（competitor）</option>
                <option value="market">市场/分析依据（market）</option>
              </select>
            </label>
            <label className="ui-field">市场代码（两位大写或 GLOBAL，可选）
              <input value={importMarket} disabled={submitBusy} onChange={e => setImportMarket(e.target.value)} placeholder="如 RU / US / DE / MX / BR / GLOBAL" maxLength={6} />
            </label>
            <p className="r-footnote" role="status">
              {dossierBusy ? '正在核对目标商品证据版本摘要…' : dossierSha ? `已绑定当前证据版本：${shortSha(dossierSha)}` : '选择商品后将自动核对当前证据版本摘要。'}
            </p>
            <label className="r-alert-confirm">
              <input type="checkbox" required checked={confirmed} disabled={submitBusy} onChange={e => setConfirmed(e.target.checked)} />
              <span>我已核对该采集记录的来源与目标商品；导入后标记为“待核实”，不会自动采购、改价或上架。</span>
            </label>
            <div className="r-form-actions">
              <Button type="submit" primary disabled={submitBusy || dossierBusy || !confirmed || !dossierSha}>
                {submitBusy ? '导入中…' : '确认导入到商品证据'}
              </Button>
              <Button disabled={submitBusy} onClick={closeImportDialog}>取消</Button>
            </div>
          </form>
        </Dialog>
      )}
    </Panel>
  );
}
