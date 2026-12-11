import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errorMessage, errorText } from './api';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';

export type M1StageStatus = 'READY' | 'HOLD' | 'BLOCKED' | 'NOT_STARTED' | string;
export type M1OverallStatus = 'READY_FOR_M1' | 'IN_PROGRESS' | 'BLOCKED' | 'NO_CANDIDATE' | string;

export interface M1StageItem {
  id: string;
  order: number;
  title: string;
  status: M1StageStatus;
  detail: string;
  blockers?: string[];
  nav_tab: string;
  evidence_sha256?: string | null;
}

export interface M1CandidateOption {
  case_id: string;
  name?: string;
  label?: string;
  sku?: string;
  platform?: string;
  market?: string;
  synthetic?: boolean;
}

export interface M1NextAction {
  stage_id: string;
  title: string;
  nav_tab: string;
  reason: string;
}

export interface M1SelectedCase {
  case_id: string;
  name?: string;
  platform?: string;
  market?: string;
  store_ref?: string;
  synthetic?: boolean;
}

export interface M1CockpitData {
  schema?: string;
  market_id: string;
  fulfillment_mode: string;
  case_id?: string | null;
  case_name?: string | null;
  selected_case?: M1SelectedCase | null;
  case_synthetic?: boolean | null;
  overall_status: M1OverallStatus;
  completed_stages: number;
  total_stages: number;
  stages: M1StageItem[];
  next_action?: M1NextAction | null;
  candidates?: M1CandidateOption[];
  external_execution_allowed?: boolean;
  auto_executed?: boolean;
}

export const M1_MARKETS: readonly { id: string; label: string; modes: readonly string[] }[] = [
  { id: 'ozon_ru', label: 'Ozon 俄罗斯（Tier 1）', modes: ['OGL', 'rFBS', 'FBP', 'FBO'] },
  { id: 'amazon_us', label: 'Amazon 北美（Tier 2）', modes: ['FBA', 'FBM', 'NARF'] },
  { id: 'amazon_eu', label: 'Amazon 欧洲（Tier 2）', modes: ['FBA', 'Pan-EU', 'FBM'] },
  { id: 'amazon_me', label: 'Amazon 中东（Tier 2）', modes: ['FBA', 'FBM'] },
  { id: 'tiktok_us', label: 'TikTok Shop 北美（Tier 2）', modes: ['FBT', '3PL', 'FBM'] },
  { id: 'tiktok_eu', label: 'TikTok Shop 欧洲（Tier 2）', modes: ['FBT', '3PL', 'FBM'] },
  { id: 'tiktok_me', label: 'TikTok Shop 中东（Tier 2）', modes: ['OFF_PLATFORM_DTC', '3PL', 'FBM'] },
  { id: 'mercado_mx', label: 'Mercado Libre 墨西哥（Tier 2）', modes: ['FULL', 'CBT', 'FLEX'] },
  { id: 'mercado_br', label: 'Mercado Libre 巴西（Tier 2）', modes: ['CBT', 'FULL'] },
  { id: 'mercado_cl', label: 'Mercado Libre 智利（Tier 2）', modes: ['CBT', 'FULL'] },
  { id: 'mercado_co', label: 'Mercado Libre 哥伦比亚（Tier 2）', modes: ['CBT', 'FULL'] },
];

const OVERALL_META: Record<string, { label: string; tone: string }> = {
  READY_FOR_M1: { label: '满足 M1 首款试销放行条件', tone: 'success' },
  IN_PROGRESS: { label: 'M1 准备推进中', tone: 'blue' },
  BLOCKED: { label: '存在阻断项 · 暂停放行', tone: 'danger' },
  NO_CANDIDATE: { label: '暂无真实候选商品', tone: 'gray' },
};

const STAGE_META: Record<string, { label: string; tone: string }> = {
  READY: { label: '已就绪', tone: 'success' },
  HOLD: { label: '待补齐', tone: 'warning' },
  BLOCKED: { label: '已阻断', tone: 'danger' },
  NOT_STARTED: { label: '未开始', tone: 'gray' },
};

export function isM1ToolUnavailable(error: unknown): boolean {
  const msg = errorMessage(error);
  return msg === 'unknown_tool' || msg.includes('unknown_tool');
}

export function overallStatusBadge(status: M1OverallStatus): { label: string; tone: string } {
  return OVERALL_META[status] || { label: status || '未知状态', tone: 'gray' };
}

export function stageStatusBadge(status: M1StageStatus): { label: string; tone: string } {
  return STAGE_META[status] || { label: status || '未知', tone: 'gray' };
}

export function normalizeM1Cockpit(raw: unknown): M1CockpitData {
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const rawStages = Array.isArray(obj.stages) ? obj.stages : [];
  const stages: M1StageItem[] = rawStages
    .filter((s): s is Record<string, unknown> => !!s && typeof s === 'object')
    .map((s, i) => ({
      id: String(s.id ?? `stage-${i + 1}`),
      order: typeof s.order === 'number' ? s.order : i + 1,
      title: String(s.title ?? s.id ?? `阶段 ${i + 1}`),
      status: String(s.status ?? 'NOT_STARTED'),
      detail: String(s.detail ?? ''),
      blockers: Array.isArray(s.blockers) ? s.blockers.map(String) : [],
      nav_tab: String(s.nav_tab ?? 'workspace'),
      evidence_sha256: typeof s.evidence_sha256 === 'string' ? s.evidence_sha256 : null,
    }))
    .sort((a, b) => a.order - b.order);
  const rawCandidates = Array.isArray(obj.candidates) ? obj.candidates : [];
  const candidates: M1CandidateOption[] = rawCandidates
    .filter((c): c is Record<string, unknown> => !!c && typeof c === 'object')
    .map(c => ({
      case_id: String(c.case_id ?? c.id ?? ''),
      name: typeof c.name === 'string' ? c.name : undefined,
      label: typeof c.label === 'string' ? c.label : undefined,
      sku: typeof c.sku === 'string' ? c.sku : undefined,
      platform: typeof c.platform === 'string' ? c.platform : undefined,
      market: typeof c.market === 'string' ? c.market : undefined,
      synthetic: c.synthetic === true,
    }))
    .filter(c => !!c.case_id);
  const nextRaw = obj.next_action && typeof obj.next_action === 'object' ? (obj.next_action as Record<string, unknown>) : null;
  const next_action: M1NextAction | null = nextRaw
    ? {
        stage_id: String(nextRaw.stage_id ?? ''),
        title: String(nextRaw.title ?? ''),
        nav_tab: String(nextRaw.nav_tab ?? 'workspace'),
        reason: String(nextRaw.reason ?? ''),
      }
    : null;
  const selRaw = obj.selected_case && typeof obj.selected_case === 'object' ? (obj.selected_case as Record<string, unknown>) : null;
  const selected_case: M1SelectedCase | null = selRaw
    ? {
        case_id: String(selRaw.case_id ?? ''),
        name: typeof selRaw.name === 'string' ? selRaw.name : undefined,
        platform: typeof selRaw.platform === 'string' ? selRaw.platform : undefined,
        market: typeof selRaw.market === 'string' ? selRaw.market : undefined,
        store_ref: typeof selRaw.store_ref === 'string' ? selRaw.store_ref : undefined,
        synthetic: selRaw.synthetic === true,
      }
    : null;
  return {
    schema: typeof obj.schema === 'string' ? obj.schema : undefined,
    market_id: String(obj.market_id ?? 'ozon_ru'),
    fulfillment_mode: String(obj.fulfillment_mode ?? 'OGL'),
    case_id: typeof obj.case_id === 'string' ? obj.case_id : selected_case?.case_id || null,
    case_name: selected_case?.name || (typeof obj.case_name === 'string' ? obj.case_name : null),
    selected_case,
    case_synthetic: typeof obj.case_synthetic === 'boolean' ? obj.case_synthetic : (selected_case ? Boolean(selected_case.synthetic) : null),
    overall_status: String(obj.overall_status ?? 'NO_CANDIDATE'),
    completed_stages: typeof obj.completed_stages === 'number' ? obj.completed_stages : stages.filter(s => s.status === 'READY').length,
    total_stages: typeof obj.total_stages === 'number' ? obj.total_stages : (stages.length || 7),
    stages,
    next_action,
    candidates,
    external_execution_allowed: obj.external_execution_allowed === true,
    auto_executed: obj.auto_executed === true,
  };
}

export function M1CockpitPanel({
  active = true,
  embedded = false,
  demo = false,
  initialCaseId = '',
  onNavigate,
}: {
  active?: boolean;
  embedded?: boolean;
  demo?: boolean;
  initialCaseId?: string;
  onNavigate: (tab: string, caseId?: string) => void;
}) {
  const [marketId, setMarketId] = useState('ozon_ru');
  const [fulfillmentMode, setFulfillmentMode] = useState('OGL');
  const [selectedCaseId, setSelectedCaseId] = useState(initialCaseId);
  const [data, setData] = useState<M1CockpitData | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  const revRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    setSelectedCaseId(initialCaseId);
  }, [demo, initialCaseId]);

  const load = useCallback(async () => {
    const rev = ++revRef.current;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const args: Record<string, unknown> = {
        market_id: marketId,
        fulfillment_mode: fulfillmentMode,
        ...(demo ? { include_synthetic: true } : {}),
        ...(selectedCaseId ? { case_id: selectedCaseId } : {}),
      };
      const raw = await api<unknown>('commerce_m1_trial_cockpit_get', args);
      if (!mountedRef.current || rev !== revRef.current) return;
      setData(normalizeM1Cockpit(raw));
    } catch (e) {
      if (!mountedRef.current || rev !== revRef.current) return;
      setData(null);
      if (isM1ToolUnavailable(e)) setNotice('M1 首款试销驾驶舱接口尚未挂载（等待后端接入），本面板已就绪。');
      else setError(errorText(e));
    } finally {
      if (mountedRef.current && rev === revRef.current) setBusy(false);
    }
  }, [marketId, fulfillmentMode, selectedCaseId, demo]);

  useEffect(() => {
    if (active) void load();
  }, [active, load]);

  if (!active) return null;

  const marketMeta = M1_MARKETS.find(m => m.id === marketId) || M1_MARKETS[0];
  const overall = data ? overallStatusBadge(data.overall_status) : null;
  const activeCaseId = data?.case_id || selectedCaseId || undefined;

  return (
    <div className={embedded ? undefined : 'r-page'} data-ai-page="overview" data-ai-section="m1-cockpit">
      <Panel
        title="M1 首款试销推进驾驶舱"
        action={<Button disabled={busy} onClick={() => void load()}>{busy ? '核对中…' : '刷新 M1 就绪度'}</Button>}
      >
        <div className="r-list-filters">
          <label className="ui-field">目标市场
            <select aria-label="M1 目标市场" value={marketId} onChange={e => {
              const next = e.target.value;
              setMarketId(next);
              const meta = M1_MARKETS.find(m => m.id === next);
              if (meta && !meta.modes.includes(fulfillmentMode)) setFulfillmentMode(meta.modes[0]);
            }}>
              {M1_MARKETS.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
            </select>
          </label>
          <label className="ui-field">履约路线
            <select aria-label="M1 履约路线" value={fulfillmentMode} onChange={e => setFulfillmentMode(e.target.value)}>
              {marketMeta.modes.map(mode => <option key={mode} value={mode}>{mode}</option>)}
            </select>
          </label>
          {data?.candidates && data.candidates.length > 0 && (
            <label className="ui-field">候选商品
              <select aria-label="M1 候选商品" value={selectedCaseId || data.case_id || ''} onChange={e => setSelectedCaseId(e.target.value)}>
                <option value="">自动选取首选真实候选</option>
                {data.candidates.map(c => (
                  <option key={c.case_id} value={c.case_id}>
                    {c.name || c.label || c.sku || c.case_id.slice(0, 8)}{c.synthetic ? '（示例）' : ''}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>

        <ErrorNotice>{error}</ErrorNotice>
        {notice && <p className="r-footnote" role="status">{notice}</p>}

        {data && overall ? (
          <>
            <div className="r-setup-strip" aria-label="M1 总体就绪状态">
              <div>
                <div className="r-tags">
                  <Badge tone={overall.tone}>{overall.label}</Badge>
                  <Badge tone="blue">已完成 {data.completed_stages} / {data.total_stages} 阶段</Badge>
                  {data.case_synthetic === true && <Badge tone="warning">合成示例数据</Badge>}
                  <Badge tone="gray">只读汇总 · 不自动执行外部动作</Badge>
                </div>
                <p>
                  {data.case_id
                    ? `当前评估对象：${data.case_name || data.case_id.slice(0, 12)} · ${data.market_id} · ${data.fulfillment_mode}`
                    : '尚未找到活跃的真实试销候选商品，请先在商品工作区建立并完善候选证据。'}
                </p>
              </div>
              {data.next_action && (
                <Button primary onClick={() => onNavigate(data.next_action!.nav_tab, activeCaseId)}>
                  前往下一步：{data.next_action.title}
                </Button>
              )}
            </div>

            {data.next_action && (
              <div className="alert" role="status" aria-label="下一步推进建议">
                <strong>当前优先推进：</strong>{data.next_action.title} — {data.next_action.reason}
              </div>
            )}

            {data.stages.length > 0 ? (
              <ul className="r-operation-list" aria-label="M1 七阶段就绪清单">
                {data.stages.map(stage => {
                  const badge = stageStatusBadge(stage.status);
                  return (
                    <li key={stage.id}>
                      <div>
                        <strong>{stage.order}. {stage.title}</strong>
                        <div className="r-tags">
                          <Badge tone={badge.tone}>{badge.label}</Badge>
                          {stage.evidence_sha256 && <Badge tone="gray">SHA-256 {stage.evidence_sha256.slice(0, 12)}</Badge>}
                        </div>
                        {stage.detail && <p>{stage.detail}</p>}
                        {stage.blockers && stage.blockers.length > 0 && (
                          <p className="r-readable">阻断/缺项：{stage.blockers.join('；')}</p>
                        )}
                      </div>
                      <div className="r-actions">
                        <Button onClick={() => onNavigate(stage.nav_tab, activeCaseId)}>前往核对</Button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <Empty>暂无阶段明细。</Empty>
            )}
          </>
        ) : (
          !busy && !error && !notice && <Empty>点击“刷新 M1 就绪度”核对首款试销 7 阶段状态。</Empty>
        )}
      </Panel>
    </div>
  );
}
