import { useEffect, useRef, useState } from 'react';
import { api, errorText, newKey } from './api';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

interface AgentRole { id: string; name: string; }
interface AgentStage { id: string; name: string; }
interface AgentStatus { worker?: string; roles: AgentRole[]; topics: string[]; case_stages?: AgentStage[]; }
interface AgentCase { id: string; currency?: string | null; scope: { sku: string; market: string; inventory_type?: string }; }
interface AgentProposal { id: string; reason: string; operation: string; input: Record<string, unknown>; }
interface AgentObservation { id: string; tool: string; observed_at: number; data: unknown; }
interface AgentRun {
  id: string; status: string; question: string; topic: string; created?: number;
  role: { id: string; name: string };
  parameters: Record<string, unknown>;
  result_sha256?: string;
  actions: { proposal_id: string; task_id: string }[];
  result?: { answer?: string; provider?: string; model?: string; questions?: string[]; proposals?: AgentProposal[]; observations?: AgentObservation[]; error?: string };
}
interface CaseCheck {
  gate_status: string; evidence_changed?: boolean; checked_at: number;
  task?: { status?: string };
  current?: { stage?: { gaps?: { reason: string; owner: string; verify: string }[] } };
}

const ACTIVE = new Set(['queued', 'running', 'cancel_requested']);
const STATUS_LABELS: Record<string, string> = {
  queued: '排队中', running: '正在分析', awaiting_input: '等待补充信息', awaiting_review: '建议待审阅',
  completed: '分析已返回', failed: '分析失败', unknown: '模型结果未知', cancelled: '已取消',
  cancel_requested: '正在请求停止', interrupted: '运行中断',
};
const OP_LABELS: Record<string, string> = {
  report: '本地模板简报', unit_economics: '单件贡献测算', restock_plan: '补货测算',
  intel_review: '来源证据整理', organization_handoff: '岗位资料补齐待办', exposure_review: '经营关联复核待办',
};
const RESULT_ERRORS: Record<string, string> = {
  agent_model_context_limit: '本机模型上下文容量不足，已读来源保留，不会自动重发。请缩小范围或选择更大容量模型。',
  agent_provider_outcome_unknown: '模型结果未知，不会自动重发。',
  agent_interrupted_no_automatic_resubmit: '处理过程已中断，不会自动重发。',
  agent_tool_outside_scope: '模型请求了范围外的工具，调用已拒绝。',
  agent_calculation_input_changed: '模型试图修改明确输入的测算值，调用已拒绝。',
  agent_budget_exhausted: '已达到本轮分析上限，请缩小问题范围。',
  agent_cancelled_generation_may_have_started: '本轮已取消；已经发出的模型生成可能仍产生用量。',
};

function agentError(err: unknown) {
  const code = err instanceof Error ? err.message : '';
  if (code === 'agent_case_evidence_changed') return '依据已变化，请重新分析后审阅；本次没有派单。';
  if (code === 'agent_case_unavailable') return '原工作项已不可用，请核对当前连接；不会替换为其它商品。';
  return errorText(err);
}

export function AgentPage({
  active = true,
  requestedRunId = '',
  navigate,
}: {
  active?: boolean;
  requestedRunId?: string;
  navigate: (tab: string, id?: string) => void;
}) {
  const [status, setStatus] = useState<AgentStatus | null>(null);
  const [cases, setCases] = useState<AgentCase[]>([]);
  const [runs, setRuns] = useState<AgentRun[]>([]);
  const [selected, setSelected] = useState<AgentRun | null>(null);
  const [role, setRole] = useState('conductor');
  const [topic, setTopic] = useState('runtime');
  const [caseId, setCaseId] = useState('');
  const [stageId, setStageId] = useState('');
  const [question, setQuestion] = useState('');
  const [parameters, setParameters] = useState('');
  const [parentId, setParentId] = useState<string | null>(null);
  const [composerOpen, setComposerOpen] = useState(true);
  const [checks, setChecks] = useState<Record<string, CaseCheck>>({});
  const [review, setReview] = useState<{ run: AgentRun; proposal: AgentProposal } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const loadRev = useRef(0), selectRev = useRef(0);
  const reqKey = useRef<{ fp: string; key: string } | null>(null);
  const selectedIdRef = useRef(''); selectedIdRef.current = selected?.id || '';
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);

  async function load(silent = false) {
    const rev = ++loadRev.current;
    if (!silent) setError('');
    try {
      const [st, hist] = await Promise.all([
        api<AgentStatus>('commerce_agent_status'),
        api<{ runs: AgentRun[] }>('commerce_agent_list'),
      ]);
      if (!live.current || rev !== loadRev.current) return;
      setStatus(st);
      const list = hist.runs || [];
      setRuns(list);
      if (list.length > 0 && !parentId && !question) setComposerOpen(false);
      if (st.roles.length && !st.roles.some(r => r.id === role)) setRole(st.roles[0].id);
      if (st.topics?.includes('organization_case')) {
        const c = await api<{ cases: AgentCase[] }>('commerce_agent_cases');
        if (live.current && rev === loadRev.current) setCases(c.cases || []);
      }
      const curId = selectedIdRef.current;
      if (curId) {
        const sRev = selectRev.current;
        const fresh = await api<AgentRun>('commerce_agent_get', { run_id: curId });
        if (live.current && rev === loadRev.current && sRev === selectRev.current && selectedIdRef.current === curId) {
          setSelected(fresh);
        }
      }
    } catch (e) {
      if (live.current && rev === loadRev.current) setError('读取失败：' + agentError(e));
    }
  }

  async function openRun(id: string) {
    if (!/^[a-f0-9]{32}$/.test(id)) return;
    const rev = ++selectRev.current;
    loadRev.current++;
    setError('');
    try {
      const run = await api<AgentRun>('commerce_agent_get', { run_id: id });
      if (live.current && rev === selectRev.current) setSelected(run);
    } catch (e) {
      if (live.current && rev === selectRev.current) setError(agentError(e));
    }
  }

  useEffect(() => { if (active) void load(); }, [active]);
  useEffect(() => {
    if (active && requestedRunId && /^[a-f0-9]{32}$/.test(requestedRunId)) void openRun(requestedRunId);
  }, [active, requestedRunId]);

  useEffect(() => {
    if (!active || !selected || !ACTIVE.has(selected.status) || busy || review) return;
    const timer = setInterval(() => { void load(true); }, 1500);
    return () => clearInterval(timer);
  }, [active, selected?.id, selected?.status, busy, !!review]);

  async function submit() {
    if (busy || !status) return;
    setError(''); setNotice('');
    try {
      if (!question.trim()) throw Error('请填写本轮问题');
      let extra: Record<string, unknown> = {};
      if (topic === 'organization_case') {
        if (!caseId) throw Error('请明确选择工作项，不会自动选择其它商品');
        extra = { case_id: caseId, ...(stageId ? { stage_id: stageId } : {}) };
      } else if (parameters.trim()) {
        const parsed = JSON.parse(parameters);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw Error('补充数据必须为 JSON 对象');
        extra = parsed as Record<string, unknown>;
      }
      const args = { question: question.trim(), role, topic, parameters: extra, ...(parentId ? { parent_id: parentId } : {}) };
      const fp = JSON.stringify(args);
      if (reqKey.current?.fp !== fp) reqKey.current = { fp, key: newKey() };
      setBusy(true);
      const started = await api<AgentRun>('commerce_agent_start', { ...args, idempotency_key: reqKey.current.key });
      if (!live.current) return;
      setSelected(started);
      await load(true);
    } catch (e) {
      if (live.current) setError('提交未完成：' + agentError(e));
    } finally {
      if (live.current) setBusy(false);
    }
  }

  async function cancelRun(id: string) {
    setBusy(true); setError('');
    try { await api('commerce_agent_cancel', { run_id: id }); await load(true); }
    catch (e) { if (live.current) setError(agentError(e)); }
    finally { if (live.current) setBusy(false); }
  }

  async function checkCase(runId: string, proposalId: string) {
    setBusy(true); setError('');
    try {
      const result = await api<CaseCheck>('commerce_agent_case_check', { run_id: runId, proposal_id: proposalId });
      if (live.current) setChecks(prev => ({ ...prev, [`${runId}:${proposalId}`]: result }));
    } catch (e) { if (live.current) setError(agentError(e)); }
    finally { if (live.current) setBusy(false); }
  }

  async function applyProposal() {
    if (!review || busy) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const res = await api<{ approval_scope?: string; task: { id: string } }>('commerce_agent_apply', {
        run_id: review.run.id, proposal_id: review.proposal.id, result_sha256: review.run.result_sha256,
      });
      if (!live.current) return;
      setReview(null);
      setNotice((res.approval_scope === 'single_organization_handoff' ? '已创建岗位资料补齐待办 ' : '已提交共享本地任务 ') + res.task.id.slice(0, 8) + '，请查看任务与复验结果。');
      await load(true);
    } catch (e) { if (live.current) setError(agentError(e)); }
    finally { if (live.current) setBusy(false); }
  }

  function startReply(run: AgentRun) {
    if (run.topic === 'business_exposure') { navigate('exposure'); return; }
    setParentId(run.id); setComposerOpen(true); setRole(run.role.id); setTopic(run.topic);
    setCaseId(String(run.parameters?.case_id || '')); setStageId(String(run.parameters?.stage_id || ''));
    setQuestion(''); setParameters(Object.keys(run.parameters || {}).length ? JSON.stringify(run.parameters, null, 2) : '');
    reqKey.current = null;
  }

  return (
    <div className="r-page agent-root" data-ai-page="agent" data-ai-context={JSON.stringify(selected ? { section: 'result', entity: { kind: 'agent_run', id: selected.id } } : {})}>
      <div className="r-page-heading">
        <div>
          <h1>模型分析</h1>
          <p>按选定角色与读取范围提交受限分析；每轮最多四次模型分析、四次受限读取，不自动执行店铺操作。</p>
        </div>
        <div className="r-actions">
          <Badge tone="gray">{status?.worker === 'running' ? '运行器在线' : '等待运行器状态'}</Badge>
          <Button disabled={busy} onClick={() => void load()}>刷新</Button>
        </div>
      </div>

      <ErrorNotice>{error}</ErrorNotice>
      {notice && <div className="alert" role="status">{notice}</div>}

      <Panel title={parentId ? `补充原问题 #${parentId.slice(0, 8)}` : '向运营角色提问'} action={
        <div className="r-actions">
          {parentId && <Button onClick={() => { setParentId(null); reqKey.current = null; }}>改为新问题</Button>}
          <Button onClick={() => setComposerOpen(v => !v)}>{composerOpen ? '收起提问' : '新建分析'}</Button>
        </div>
      }>
        {composerOpen && (
          <form className="adoption-form" onSubmit={e => { e.preventDefault(); void submit(); }}>
            <div className="adoption-grid">
              <label className="ui-field">角色
                <select id="agent-role" value={role} onChange={e => setRole(e.target.value)}>
                  {(status?.roles || []).map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
                </select>
              </label>
              <label className="ui-field">本轮读取范围
                <select id="agent-topic" value={topic} onChange={e => { setTopic(e.target.value); reqKey.current = null; }}>
                  <option value="runtime">本机与连接状态</option>
                  <option value="intelligence">公开情报资料</option>
                  <option value="calculation">明确输入的测算</option>
                  {status?.topics?.includes('organization_case') && <option value="organization_case">选定商品与岗位工作项</option>}
                </select>
              </label>
              {topic === 'organization_case' && <>
                <label className="ui-field">明确选择工作项
                  <select id="agent-case" value={caseId} onChange={e => { setCaseId(e.target.value); reqKey.current = null; }}>
                    <option value="">请选择，不自动选取商品</option>
                    {cases.map(c => <option key={c.id} value={c.id}>{[c.scope.sku, c.scope.market, c.scope.inventory_type, c.currency || '币种待核对'].filter(Boolean).join(' · ')}</option>)}
                  </select>
                </label>
                <label className="ui-field">岗位阶段
                  <select id="agent-stage" value={stageId} onChange={e => { setStageId(e.target.value); reqKey.current = null; }}>
                    <option value="">查看该工作项各阶段</option>
                    {(status?.case_stages || []).map(s => <option key={s.id} value={s.id}>{s.id} · {s.name}</option>)}
                  </select>
                </label>
              </>}
              <label className="ui-field adoption-wide-field">问题或补充回答
                <textarea id="agent-question" rows={3} maxLength={2000} value={question} placeholder="例如：检查后台与公开源状态，指出当前缺项" onChange={e => setQuestion(e.target.value)} onKeyDown={e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void submit(); } }} />
              </label>
              {topic !== 'organization_case' && (
                <details className="adoption-wide-field" open={topic === 'calculation'}>
                  <summary>补充结构化数据（可选 JSON）</summary>
                  <label className="ui-field">补充数据 JSON
                    <textarea id="agent-parameters" rows={3} maxLength={8000} value={parameters} placeholder='{"calculator":"unit_economics","input":{"currency":"USD"}}' onChange={e => setParameters(e.target.value)} />
                  </label>
                </details>
              )}
            </div>
            <div className="adoption-actions">
              <Button primary type="submit" disabled={busy || !status}>{busy ? '正在提交…' : '提交本轮分析'}</Button>
            </div>
          </form>
        )}
      </Panel>

      <div className="adoption-grid">
        <Panel title="共享分析记录">
          {runs.length ? (
            <ul className="adoption-step-list">
              {runs.map(r => (
                <li key={r.id}>
                  <button type="button" aria-pressed={selected?.id === r.id} onClick={() => void openRun(r.id)}>
                    <span>
                      <strong>{r.question.slice(0, 80)}</strong>
                      <small>{STATUS_LABELS[r.status] || r.status} · #{r.id.slice(-8)} · {r.created ? new Date(r.created * 1000).toLocaleString('zh-CN') : '时间未记录'}</small>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          ) : <Empty>尚无分析记录。</Empty>}
        </Panel>

        <Panel title={selected ? selected.role.name : '分析详情'} action={selected ? <Badge tone={selected.status === 'failed' ? 'danger' : 'blue'}>{STATUS_LABELS[selected.status] || selected.status}</Badge> : undefined}>
          {!selected ? <Empty>选择一条记录查看回答、工具依据和待确认建议。</Empty> : (
            <div className="agent-answer" aria-live="polite">
              <p><strong>本轮问题</strong><br />{selected.question}</p>
              {ACTIVE.has(selected.status) && (
                <div className="adoption-actions">
                  <span className="adoption-notice" role="status">后台正在处理，可稍后读取结果。</span>
                  <Button disabled={busy} onClick={() => void cancelRun(selected.id)}>请求停止</Button>
                </div>
              )}
              {selected.result?.answer && <>
                <p style={{ whiteSpace: 'pre-wrap' }}>{selected.result.answer}</p>
                <p className="adoption-scope">{selected.result.provider} / {selected.result.model} · 模型分析待核对，未执行店铺操作。</p>
                {!!selected.result.questions?.length && (
                  <div className="adoption-item">
                    <h3>需要补充</h3>
                    {selected.result.questions.map((q, idx) => <p key={idx}>{q}</p>)}
                    <Button onClick={() => startReply(selected)}>补充回答</Button>
                  </div>
                )}
                {(selected.result.proposals || []).map(p => {
                  const applied = selected.actions?.find(a => a.proposal_id === p.id);
                  const chk = checks[`${selected.id}:${p.id}`];
                  return (
                    <div key={p.id} className="adoption-item">
                      <h3>{p.reason}</h3>
                      <p className="adoption-scope">{OP_LABELS[p.operation] || p.operation} · 需审阅具体参数</p>
                      <div className="adoption-actions">
                        {applied ? <span>已提交任务 <code>{applied.task_id}</code>（排队不代表完成）</span> : <Button onClick={() => setReview({ run: selected, proposal: p })}>审阅建议</Button>}
                        {p.operation === 'organization_handoff' && <Button disabled={busy} onClick={() => void checkCase(selected.id, p.id)}>复验当前门禁</Button>}
                      </div>
                      {chk && (
                        <div className="adoption-notice" data-case-check-status={chk.gate_status}>
                          <p>复验结果：{chk.gate_status}{chk.evidence_changed ? ' · 依据已有变化' : ''} · 任务：{chk.task?.status || '尚未派单'}</p>
                          {(chk.current?.stage?.gaps || []).map((g, i) => <p key={i}>{g.reason}（责任：{g.owner}）</p>)}
                        </div>
                      )}
                    </div>
                  );
                })}
                <details>
                  <summary>工具依据（{selected.result.observations?.length || 0}）</summary>
                  {(selected.result.observations || []).map(o => (
                    <div key={o.id} className="adoption-item">
                      <strong>{o.id} · {o.tool}</strong>
                      <pre>{JSON.stringify(o.data, null, 2)}</pre>
                    </div>
                  ))}
                </details>
                {selected.result_sha256 && <p className="adoption-scope">结果标识：<code>{selected.result_sha256}</code></p>}
              </>}
              {!selected.result?.answer && selected.result?.error && (
                <ErrorNotice>{RESULT_ERRORS[selected.result.error] || '本轮未完成，请查看记录后再明确提交新请求。'}</ErrorNotice>
              )}
            </div>
          )}
        </Panel>
      </div>

      {review && (
        <Dialog title="审阅本地建议" close={() => setReview(null)}>
          <p>{review.proposal.reason}</p>
          <p className="adoption-notice">仅提交本地任务或岗位待办，不执行采购、发货、改价或消息发送。确认时会核对结果哈希。</p>
          <pre>{JSON.stringify({ operation: review.proposal.operation, input: review.proposal.input }, null, 2)}</pre>
          <div className="r-actions">
            <Button primary disabled={busy} onClick={() => void applyProposal()}>确认这些参数并提交</Button>
            <Button onClick={() => setReview(null)}>取消</Button>
          </div>
        </Dialog>
      )}
    </div>
  );
}
