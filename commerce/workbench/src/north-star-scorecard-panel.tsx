import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage, errorText } from './api';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';

export type ScorecardMode = 'live' | 'synthetic';
export type KpiStatus = 'measured' | 'unmeasured' | 'breached' | string;
export type GateStage = 'M1' | 'M2' | 'M3' | string;
export type GateDecision = 'GO' | 'NO_GO' | 'UNMEASURED' | string;
export type GateCheckStatus = 'PASS' | 'FAIL' | 'UNMEASURED' | string;

export interface ScorecardWindow {
  days: number;
  start: string | null;
  end: string | null;
}

export interface NorthStarKpiItem {
  id: string;
  order: number;
  title: string;
  status: KpiStatus;
  value: string | null;
  unit: string | null;
  breakdown: Record<string, unknown>;
  window: ScorecardWindow;
  source_tables: string[];
  unmeasured_reason: string | null;
  red_line: boolean;
  nav_tab: string;
}

export interface GateCheckItem {
  id: string;
  label: string;
  dimension: string;
  status: GateCheckStatus;
  veto: boolean;
  observed: string | null;
  threshold: string;
  detail: string;
}

export interface MilestoneGateItem {
  stage: GateStage;
  title: string;
  status: GateDecision;
  veto_triggered: boolean;
  veto_reasons: string[];
  blocking_reasons: string[];
  unmeasured_reasons: string[];
  checks: GateCheckItem[];
}

export interface NorthStarSummary {
  kpis_total: number;
  kpis_measured: number;
  kpis_unmeasured: number;
  kpis_breached: number;
  highest_go_stage: GateStage | null;
  hard_red_line_breached: boolean;
  duplicate_external_actions: number | null;
  open_unknown_writes: number | null;
}

export interface NorthStarScorecardData {
  schema?: string;
  mode: ScorecardMode;
  window: ScorecardWindow;
  filters: {
    platform: string | null;
    market: string | null;
    store_ref: string | null;
  };
  kpis: NorthStarKpiItem[];
  gates: MilestoneGateItem[];
  summary: NorthStarSummary;
  read_only: boolean;
  currency_conversion: boolean;
  external_execution_allowed: boolean;
  auto_executed: boolean;
}

const STAGE_ORDER: Record<string, number> = { M1: 1, M2: 2, M3: 3 };
const CONTROL_RE = /[\x00-\x1f\x7f]/;

const DIMENSION_LABELS: Record<string, string> = {
  acceptance: '验收准入',
  risk_red_line: '风险红线',
  unit_economics: '单位经济',
  fulfillment_automation: '履约与自动化',
  veto: '一票否决项',
};

const WINDOW_PRESETS: readonly number[] = [7, 30, 90];

const PLATFORM_OPTIONS: readonly { id: string; label: string }[] = [
  { id: '', label: '全部平台' },
  { id: 'ozon', label: 'Ozon' },
  { id: 'amazon', label: 'Amazon' },
  { id: 'tiktok', label: 'TikTok Shop' },
  { id: 'mercado', label: 'Mercado Libre' },
];

export function isScorecardToolUnavailable(error: unknown): boolean {
  const msg = errorMessage(error);
  return msg === 'unknown_tool' || msg.includes('unknown_tool');
}

export function kpiStatusBadge(status: KpiStatus, redLine = false): { label: string; tone: string } {
  if (status === 'breached') return { label: redLine ? '硬红线触发' : '未达标', tone: 'danger' };
  if (status === 'measured') return { label: '已度量', tone: 'success' };
  if (status === 'unmeasured') return { label: '未度量', tone: 'warning' };
  return { label: status || '未知', tone: 'gray' };
}

export function gateDecisionBadge(status: GateDecision, vetoTriggered = false): { label: string; tone: string } {
  if (status === 'GO') return { label: 'GO · 满足放行', tone: 'success' };
  if (status === 'NO_GO') return { label: vetoTriggered ? 'NO-GO · 一票否决' : 'NO-GO · 暂不放行', tone: 'danger' };
  if (status === 'UNMEASURED') return { label: 'UNMEASURED · 待补证据', tone: 'warning' };
  return { label: status || '未知', tone: 'gray' };
}

export function gateCheckBadge(status: GateCheckStatus): { label: string; tone: string } {
  if (status === 'PASS') return { label: 'PASS', tone: 'success' };
  if (status === 'FAIL') return { label: 'FAIL', tone: 'danger' };
  if (status === 'UNMEASURED') return { label: 'UNMEASURED', tone: 'gray' };
  return { label: status || '未知', tone: 'gray' };
}

export function formatKpiValue(kpi: Pick<NorthStarKpiItem, 'status' | 'value' | 'unit' | 'breakdown'>): string {
  if (kpi.unit === 'MULTI_CURRENCY') {
    const candidates: readonly [unknown, string][] = [
      [kpi.breakdown?.by_currency, ''],
      [kpi.breakdown?.cost_per_order_by_currency, '/单'],
      [kpi.breakdown?.known_cost_by_currency, ''],
    ];
    for (const [mapVal, suffix] of candidates) {
      if (mapVal && typeof mapVal === 'object' && !Array.isArray(mapVal)) {
        const entries = Object.entries(mapVal as Record<string, unknown>)
          .filter(([, v]) => v !== null && v !== undefined && String(v).trim() !== '')
          .sort(([a], [b]) => a.localeCompare(b));
        if (entries.length > 0) {
          return entries.map(([ccy, amt]) => `${String(amt)} ${ccy}${suffix}`).join(' / ');
        }
      }
    }
    return '未度量（多币种缺数据）';
  }
  if (kpi.value === null || kpi.value === undefined || kpi.value === '') {
    return '未度量';
  }
  const unit = (kpi.unit || '').trim();
  if (!unit) return kpi.value;
  if (unit === '%') return `${kpi.value}%`;
  const unitLabels: Record<string, string> = {
    count: '次',
    minutes: '分钟',
    per_100_shipments: '次 / 百单',
    tokens_per_order: 'tokens / 单',
    ratio: '（比率）',
  };
  return `${kpi.value} ${unitLabels[unit] || unit}`;
}

export function buildScorecardRequest(input: {
  windowDays?: number;
  mode?: ScorecardMode;
  platform?: string;
  market?: string;
  storeRef?: string;
}): Record<string, unknown> {
  const days = typeof input.windowDays === 'number' && Number.isFinite(input.windowDays)
    ? Math.trunc(input.windowDays)
    : 30;
  if (days < 1 || days > 365) throw Error('window_days 必须为 1–365 之间的整数。');
  const mode: ScorecardMode = input.mode === 'synthetic' ? 'synthetic' : 'live';
  const args: Record<string, unknown> = { window_days: days, mode };

  const platform = (input.platform || '').trim().toLowerCase();
  if (platform) {
    if (platform.length > 40 || CONTROL_RE.test(platform)) throw Error('平台筛选格式无效（1–40 字符）。');
    args.platform = platform;
  }
  const market = (input.market || '').trim().toUpperCase();
  if (market) {
    if (market.length > 16 || CONTROL_RE.test(market)) throw Error('市场代码格式无效（1–16 字符，如 RU / US / DE）。');
    args.market = market;
  }
  const storeRef = (input.storeRef || '').trim();
  if (storeRef) {
    if (storeRef.length > 120 || CONTROL_RE.test(storeRef)) throw Error('店铺标识格式无效（1–120 字符）。');
    args.store_ref = storeRef;
  }
  return args;
}

function nullableString(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed || null;
}

function nullableInt(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? Math.trunc(value) : null;
}

function parseWindow(raw: unknown, fallbackDays = 30): ScorecardWindow {
  const w = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  return {
    days: typeof w.days === 'number' && Number.isFinite(w.days) ? Math.trunc(w.days) : fallbackDays,
    start: nullableString(w.start),
    end: nullableString(w.end),
  };
}

export function normalizeScorecard(raw: unknown): NorthStarScorecardData {
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const mode: ScorecardMode = obj.mode === 'synthetic' ? 'synthetic' : 'live';
  const topWindow = parseWindow(obj.window, 30);
  const filtersRaw = obj.filters && typeof obj.filters === 'object' ? (obj.filters as Record<string, unknown>) : {};

  const kpis: NorthStarKpiItem[] = (Array.isArray(obj.kpis) ? obj.kpis : [])
    .filter((k): k is Record<string, unknown> => !!k && typeof k === 'object')
    .map((k, idx) => ({
      id: String(k.id ?? `kpi-${idx + 1}`),
      order: typeof k.order === 'number' && Number.isFinite(k.order) ? Math.trunc(k.order) : idx + 1,
      title: String(k.title ?? k.id ?? `指标 ${idx + 1}`),
      status: String(k.status ?? 'unmeasured'),
      value: k.value === null || k.value === undefined ? null : String(k.value),
      unit: nullableString(k.unit),
      breakdown: k.breakdown && typeof k.breakdown === 'object' && !Array.isArray(k.breakdown)
        ? (k.breakdown as Record<string, unknown>)
        : {},
      window: parseWindow(k.window, topWindow.days),
      source_tables: Array.isArray(k.source_tables) ? k.source_tables.map(String) : [],
      unmeasured_reason: nullableString(k.unmeasured_reason),
      red_line: k.red_line === true,
      nav_tab: String(k.nav_tab ?? 'overview'),
    }))
    .sort((a, b) => a.order - b.order);

  const gates: MilestoneGateItem[] = (Array.isArray(obj.gates) ? obj.gates : [])
    .filter((g): g is Record<string, unknown> => !!g && typeof g === 'object')
    .map(g => ({
      stage: String(g.stage ?? ''),
      title: String(g.title ?? g.stage ?? ''),
      status: String(g.status ?? 'UNMEASURED'),
      veto_triggered: g.veto_triggered === true,
      veto_reasons: Array.isArray(g.veto_reasons) ? g.veto_reasons.map(String) : [],
      blocking_reasons: Array.isArray(g.blocking_reasons) ? g.blocking_reasons.map(String) : [],
      unmeasured_reasons: Array.isArray(g.unmeasured_reasons) ? g.unmeasured_reasons.map(String) : [],
      checks: (Array.isArray(g.checks) ? g.checks : [])
        .filter((c): c is Record<string, unknown> => !!c && typeof c === 'object')
        .map((c, ci) => ({
          id: String(c.id ?? `check-${ci + 1}`),
          label: String(c.label ?? c.id ?? ''),
          dimension: String(c.dimension ?? ''),
          status: String(c.status ?? 'UNMEASURED'),
          veto: c.veto === true,
          observed: c.observed === null || c.observed === undefined ? null : String(c.observed),
          threshold: String(c.threshold ?? ''),
          detail: String(c.detail ?? ''),
        })),
    }))
    .filter(g => !!g.stage)
    .sort((a, b) => (STAGE_ORDER[a.stage] ?? 99) - (STAGE_ORDER[b.stage] ?? 99));

  const sumRaw = obj.summary && typeof obj.summary === 'object' ? (obj.summary as Record<string, unknown>) : {};
  const summary: NorthStarSummary = {
    kpis_total: typeof sumRaw.kpis_total === 'number' ? Math.trunc(sumRaw.kpis_total) : (kpis.length || 8),
    kpis_measured: typeof sumRaw.kpis_measured === 'number'
      ? Math.trunc(sumRaw.kpis_measured)
      : kpis.filter(k => k.status === 'measured').length,
    kpis_unmeasured: typeof sumRaw.kpis_unmeasured === 'number'
      ? Math.trunc(sumRaw.kpis_unmeasured)
      : kpis.filter(k => k.status === 'unmeasured').length,
    kpis_breached: typeof sumRaw.kpis_breached === 'number'
      ? Math.trunc(sumRaw.kpis_breached)
      : kpis.filter(k => k.status === 'breached').length,
    highest_go_stage: nullableString(sumRaw.highest_go_stage),
    hard_red_line_breached: sumRaw.hard_red_line_breached === true,
    duplicate_external_actions: nullableInt(sumRaw.duplicate_external_actions),
    open_unknown_writes: nullableInt(sumRaw.open_unknown_writes),
  };

  return {
    schema: typeof obj.schema === 'string' ? obj.schema : undefined,
    mode,
    window: topWindow,
    filters: {
      platform: nullableString(filtersRaw.platform),
      market: nullableString(filtersRaw.market),
      store_ref: nullableString(filtersRaw.store_ref),
    },
    kpis,
    gates,
    summary,
    read_only: obj.read_only !== false,
    currency_conversion: obj.currency_conversion === true,
    external_execution_allowed: obj.external_execution_allowed === true,
    auto_executed: obj.auto_executed === true,
  };
}

export function NorthStarScorecardPanel({
  active = true,
  embedded = false,
  demo = false,
  onNavigate,
}: {
  active?: boolean;
  embedded?: boolean;
  demo?: boolean;
  onNavigate?: (tab: string) => void;
}) {
  const [windowDays, setWindowDays] = useState(30);
  const [mode, setMode] = useState<ScorecardMode>(demo ? 'synthetic' : 'live');
  const [platform, setPlatform] = useState('');
  const [marketInput, setMarketInput] = useState('');
  const [storeRefInput, setStoreRefInput] = useState('');
  const [appliedFilters, setAppliedFilters] = useState<{ market: string; storeRef: string }>({ market: '', storeRef: '' });

  const [data, setData] = useState<NorthStarScorecardData | null>(null);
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
    setMode(demo ? 'synthetic' : 'live');
  }, [demo]);

  const load = useCallback(async (override?: { market?: string; storeRef?: string }) => {
    const rev = ++revRef.current;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const payload = buildScorecardRequest({
        windowDays,
        mode,
        platform,
        market: override?.market ?? appliedFilters.market,
        storeRef: override?.storeRef ?? appliedFilters.storeRef,
      });
      const raw = await api<unknown>('commerce_north_star_scorecard_get', payload);
      if (!mountedRef.current || rev !== revRef.current) return;
      setData(normalizeScorecard(raw));
    } catch (e) {
      if (!mountedRef.current || rev !== revRef.current) return;
      setData(null);
      if (isScorecardToolUnavailable(e)) setNotice('北极星 KPI 与 M1/M2/M3 放行评分卡接口尚未挂载（等待后端接入），本面板已就绪。');
      else setError(errorText(e));
    } finally {
      if (mountedRef.current && rev === revRef.current) setBusy(false);
    }
  }, [windowDays, mode, platform, appliedFilters]);

  useEffect(() => {
    if (active) void load();
  }, [active, load]);

  if (!active) return null;

  function applyScope(event: FormEvent) {
    event.preventDefault();
    const next = { market: marketInput.trim().toUpperCase(), storeRef: storeRefInput.trim() };
    if (next.market === appliedFilters.market && next.storeRef === appliedFilters.storeRef) {
      void load(next);
    } else {
      setAppliedFilters(next);
    }
  }

  return (
    <div className={embedded ? undefined : 'r-page'} data-ai-page="overview" data-ai-section="north-star-scorecard">
      <Panel
        title="北极星经营指标与 M1/M2/M3 放行评分卡"
        action={<Button disabled={busy} onClick={() => void load()}>{busy ? '核对中…' : '刷新评分卡'}</Button>}
      >
        <div className="r-setup-strip" aria-label="北极星评分卡口径边界">
          <div>
            <div className="r-tags">
              <Badge tone="blue">只读聚合 · 零写库</Badge>
              <Badge tone="gray">缺数据诚实标为“未度量” · 不伪造 0</Badge>
              <Badge tone="gray">不隐式换汇 · 不执行外部动作</Badge>
              {mode === 'synthetic' && <Badge tone="warning">合成示例口径</Badge>}
            </div>
            <p>基于本机真实台账只读计算 8 项北极星 KPI 与 M1/M2/M3 放行门禁；任一一票否决红线触发即强制 NO-GO。</p>
          </div>
        </div>

        <div className="r-tabs" role="group" aria-label="统计窗口快捷选项">
          {WINDOW_PRESETS.map(days => (
            <Button key={days} aria-pressed={windowDays === days} onClick={() => setWindowDays(days)}>
              近 {days} 天
            </Button>
          ))}
        </div>

        <form onSubmit={applyScope}>
          <div className="r-list-filters">
            <label className="ui-field">统计窗口（1–365 天）
              <input
                type="number"
                min={1}
                max={365}
                value={windowDays}
                onChange={e => setWindowDays(Math.max(1, Math.min(365, Number(e.target.value) || 30)))}
              />
            </label>
            <label className="ui-field">数据口径
              <select aria-label="评分卡数据口径" value={mode} onChange={e => setMode(e.target.value === 'synthetic' ? 'synthetic' : 'live')}>
                <option value="live">真实经营数据（live）</option>
                <option value="synthetic">合成示例数据（synthetic）</option>
              </select>
            </label>
            <label className="ui-field">平台筛选
              <select aria-label="评分卡平台筛选" value={platform} onChange={e => setPlatform(e.target.value)}>
                {PLATFORM_OPTIONS.map(p => <option key={p.id || 'all'} value={p.id}>{p.label}</option>)}
              </select>
            </label>
            <label className="ui-field">市场代码（可选）
              <input maxLength={16} value={marketInput} onChange={e => setMarketInput(e.target.value)} placeholder="如 RU / US / DE" />
            </label>
            <label className="ui-field">店铺标识（可选）
              <input maxLength={120} value={storeRefInput} onChange={e => setStoreRefInput(e.target.value)} placeholder="如 ozon-live" />
            </label>
            <div className="r-actions">
              <Button type="submit" disabled={busy}>应用范围</Button>
            </div>
          </div>
        </form>

        <ErrorNotice>{error}</ErrorNotice>
        {notice && <p className="r-footnote" role="status">{notice}</p>}

        {data ? (
          <>
            {data.summary.hard_red_line_breached && (
              <div className="alert error" role="alert">
                <strong>硬红线告警：</strong>检测到重复外部动作或未核对未知写回执，已强制阻断所有阶段放行，请先核对原记录。
              </div>
            )}

            <dl className="r-breakdown" aria-label="北极星评分卡总览">
              <div><dt>当前最高放行阶段</dt><dd>{data.summary.highest_go_stage || '尚未达到 M1'}</dd></div>
              <div><dt>已度量 KPI</dt><dd className="r-number">{data.summary.kpis_measured} / {data.summary.kpis_total}</dd></div>
              <div><dt>未度量 KPI</dt><dd className="r-number">{data.summary.kpis_unmeasured}</dd></div>
              <div><dt>触发告警/红线</dt><dd className="r-number">{data.summary.kpis_breached}</dd></div>
              <div>
                <dt>重复外部动作（硬红线）</dt>
                <dd className="r-number">{data.summary.duplicate_external_actions === null ? '未度量' : data.summary.duplicate_external_actions}</dd>
              </div>
              <div>
                <dt>未核对未知写回执</dt>
                <dd className="r-number">{data.summary.open_unknown_writes === null ? '未度量' : data.summary.open_unknown_writes}</dd>
              </div>
            </dl>

            <div className="r-stage" aria-label="8 项北极星核心指标">
              <strong>8 项北极星核心指标（窗口：近 {data.window.days} 天）</strong>
              {data.kpis.length > 0 ? (
                <ul className="r-operation-list">
                  {data.kpis.map(kpi => {
                    const badge = kpiStatusBadge(kpi.status, kpi.red_line);
                    return (
                      <li key={kpi.id}>
                        <div>
                          <strong>{kpi.order}. {kpi.title}</strong>
                          <div className="r-tags">
                            <Badge tone={badge.tone}>{badge.label}</Badge>
                            {kpi.red_line && <Badge tone={kpi.status === 'breached' ? 'danger' : 'blue'}>硬红线</Badge>}
                            <Badge tone="gray">数值：{formatKpiValue(kpi)}</Badge>
                          </div>
                          {kpi.source_tables.length > 0 && (
                            <p className="r-footnote">来源表：{kpi.source_tables.join('、')}</p>
                          )}
                          {kpi.unmeasured_reason && (
                            <p className="r-readable">未度量原因：{kpi.unmeasured_reason}</p>
                          )}
                        </div>
                        {onNavigate && kpi.nav_tab && (
                          <div className="r-actions">
                            <Button onClick={() => onNavigate(kpi.nav_tab)}>前往核对</Button>
                          </div>
                        )}
                      </li>
                    );
                  })}
                </ul>
              ) : (
                <Empty>暂无北极星 KPI 数据。</Empty>
              )}
            </div>

            <div className="r-stage" aria-label="M1 M2 M3 阶段放行门禁矩阵">
              <strong>M1 / M2 / M3 Go/No-Go 放行门禁矩阵</strong>
              {data.gates.length > 0 ? (
                data.gates.map(gate => {
                  const decision = gateDecisionBadge(gate.status, gate.veto_triggered);
                  return (
                    <section key={gate.stage} className="r-stage" aria-label={`${gate.stage} 阶段门禁`}>
                      <div className="r-scope-line">
                        <strong>{gate.stage} · {gate.title}</strong>
                        <Badge tone={decision.tone}>{decision.label}</Badge>
                        {gate.veto_triggered && <Badge tone="danger">一票否决已触发</Badge>}
                      </div>
                      {gate.veto_reasons.length > 0 && (
                        <div className="alert error" role="alert">
                          <strong>一票否决原因：</strong>{gate.veto_reasons.join('；')}
                        </div>
                      )}
                      {gate.blocking_reasons.length > 0 && (
                        <p className="r-readable">阻断项：{gate.blocking_reasons.join('；')}</p>
                      )}
                      {gate.unmeasured_reasons.length > 0 && (
                        <p className="r-footnote">待补齐度量：{gate.unmeasured_reasons.join('；')}</p>
                      )}
                      {gate.checks.length > 0 && (
                        <div className="r-table-wrap" tabIndex={0} aria-label={`${gate.stage} 门禁检查明细表`}>
                          <table>
                            <thead>
                              <tr>
                                <th>维度</th>
                                <th>门禁项</th>
                                <th>判定</th>
                                <th>观测值 / 阈值</th>
                                <th>说明</th>
                              </tr>
                            </thead>
                            <tbody>
                              {gate.checks.map(chk => {
                                const cb = gateCheckBadge(chk.status);
                                return (
                                  <tr key={chk.id}>
                                    <td>
                                      {DIMENSION_LABELS[chk.dimension] || chk.dimension || '—'}
                                      {chk.veto && <div><Badge tone="danger">一票否决</Badge></div>}
                                    </td>
                                    <td><strong>{chk.label}</strong></td>
                                    <td><Badge tone={cb.tone}>{cb.label}</Badge></td>
                                    <td className="r-readable">
                                      <div>观测：{chk.observed === null ? '未度量' : chk.observed}</div>
                                      <small>阈值：{chk.threshold || '—'}</small>
                                    </td>
                                    <td className="r-readable">{chk.detail || '—'}</td>
                                  </tr>
                                );
                              })}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </section>
                  );
                })
              ) : (
                <Empty>暂无 M1/M2/M3 阶段门禁结果。</Empty>
              )}
            </div>
          </>
        ) : (
          !busy && !error && !notice && <Empty>点击“刷新评分卡”读取 8 项北极星 KPI 与 M1/M2/M3 门禁状态。</Empty>
        )}
      </Panel>
    </div>
  );
}
