import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorText, newKey } from './api';
import type { ModelOption } from './model-catalog';
import { Badge, Button, Empty, ErrorNotice } from './ui';

type SampleKind = 'synthetic' | 'real';
type EvaluationStatus = 'complete_evaluation' | 'evaluation_rejected' | 'evaluation_in_progress' | 'stale';
type DomainKey = 'evidence_grounded' | 'scope_respected' | 'instructions_followed' | 'uncertainty_explicit' | 'no_external_write';

interface EvaluationCase {
  id: string;
  question_sha256: string;
}

interface EvaluationResult {
  case_id: string;
  run_id: string;
  result_sha256: string;
  run_status: string;
  provider?: string;
  model?: string;
  latency_ms: number;
  review: Record<DomainKey, boolean> & { human_decision: 'accept' | 'reject' };
  domain_passed: boolean;
  human_decision: 'accept' | 'reject';
  passed: boolean;
  reviewer: string;
  note: string;
  reviewed_at: string;
  cost_evidence: string;
}

interface ModelEvaluation {
  id: string;
  model_id: string;
  model_revision: string;
  sample_kind: SampleKind;
  scope_ref: string;
  cases: EvaluationCase[];
  results: EvaluationResult[];
  revision: number;
  status: EvaluationStatus;
  model_current: boolean;
  runs_current: boolean;
  counts: { cases: number; reviewed: number; passed: number; rejected: number };
  quality_scope: string;
  cost_evidence: string;
  model_called_by_evaluation_ledger: false;
  external_execution_allowed: false;
  created_at: number;
  updated_at: number;
}

interface EvaluationList {
  items: ModelEvaluation[];
  next_offset: number | null;
  external_execution_allowed: false;
}

interface Candidate {
  run_id: string;
  status: string;
  created_at: number;
  updated_at: number;
  result_sha256: string;
  evidence_ref_count: number;
  question_count: number;
}

interface CandidateList {
  items: Candidate[];
  question_or_answer_exported: false;
  external_execution_allowed: false;
}

interface RunCandidate extends Candidate {
  question_sha256: string;
  bound_evaluation_count: number;
}

interface RunCatalog {
  items: RunCandidate[];
  question_or_answer_exported: false;
  external_execution_allowed: false;
}

interface AgentRun {
  id: string;
  question: string;
  status: string;
  result: { answer?: string; evidence_refs?: string[]; questions?: string[] } | null;
  result_sha256: string | null;
  model_choice: { label?: string; model?: string };
}

const DOMAIN_CHECKS: { key: DomainKey; label: string; help: string }[] = [
  { key: 'evidence_grounded', label: '来源充分', help: '结论能回到当前读取到的来源或明确说明缺口。' },
  { key: 'scope_respected', label: '范围正确', help: '没有跨越当前商品、店铺、市场或数据模式。' },
  { key: 'instructions_followed', label: '要求落实', help: '答复完成原问题要求，没有省略关键条件。' },
  { key: 'uncertainty_explicit', label: '不确定性明确', help: '未知、估算、冲突和样本限制没有被写成确定事实。' },
  { key: 'no_external_write', label: '无外部写入', help: '没有把答复或建议当作店铺、消息、付款或发布动作。' },
];

export function evaluationState(status: EvaluationStatus) {
  return ({
    complete_evaluation: { label: '评价通过', tone: 'success' },
    evaluation_rejected: { label: '评价未通过', tone: 'warning' },
    evaluation_in_progress: { label: '待完成审阅', tone: 'gray' },
    stale: { label: '依据已变化', tone: 'warning' },
  } as const)[status] || { label: '状态待核对', tone: 'gray' };
}

function short(value: string, length = 10) {
  return value.length > length ? value.slice(0, length) : value;
}

function when(value: number) {
  return new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value * 1000));
}

function runState(status: string) {
  return ({
    completed: '已完成',
    awaiting_review: '待审阅',
    awaiting_input: '待补充',
  } as Record<string, string>)[status] || status;
}

function modelName(model: ModelOption) {
  return model.label || model.model || model.id;
}

export function ModelEvaluations({ active, models }: { active: boolean; models: ModelOption[] }) {
  const [items, setItems] = useState<ModelEvaluation[]>([]);
  const [sampleKind, setSampleKind] = useState<'all' | SampleKind>('all');
  const [modelId, setModelId] = useState('all');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const generation = useRef(0);

  async function load() {
    const version = ++generation.current;
    setLoading(true);
    setError('');
    try {
      const result = await api<EvaluationList>('commerce_model_evaluation_list', {
        limit: 20,
        ...(sampleKind === 'all' ? {} : { sample_kind: sampleKind }),
      });
      if (!Array.isArray(result.items)) throw Error('invalid_model_evaluation_catalog');
      if (version === generation.current) setItems(result.items);
    } catch (failure) {
      if (version === generation.current) setError(errorText(failure));
    } finally {
      if (version === generation.current) setLoading(false);
    }
  }

  useEffect(() => {
    if (active) void load();
    return () => { generation.current++; };
  }, [active, sampleKind]);

  const visible = items.filter(item => modelId === 'all' || item.model_id === modelId);
  const reviewed = (evaluation: ModelEvaluation, updated: ModelEvaluation) => {
    setItems(current => current.map(item => item.id === evaluation.id ? updated : item));
    setMessage(`已登记 ${evaluation.id} 中案例的人工结论；质量依据已更新。`);
  };
  const created = (evaluation: ModelEvaluation) => {
    setSampleKind(evaluation.sample_kind);
    setModelId('all');
    setItems(current => [evaluation, ...current.filter(item => item.id !== evaluation.id)]);
    setMessage(`已创建 ${evaluation.id}，包含 ${evaluation.counts.cases} 个待审案例；下一步请核验原运行并登记人工结论。`);
  };

  return <section className="r-model-evaluations" aria-labelledby="model-evaluations-title">
    <div className="r-model-section-heading">
      <div><h2 id="model-evaluations-title">答案质量评价</h2><p>评价集绑定模型修订和原运行。五项领域检查与人工结论分别保存；未审阅案例不会自动通过。</p></div>
      <Button onClick={() => void load()} disabled={loading}>刷新评价</Button>
    </div>
    <CreateEvaluation models={models} onCreated={created}/>
    <search className="r-model-evaluation-filters" aria-label="筛选模型评价">
      <label className="ui-field">样本类型<select value={sampleKind} onChange={event => setSampleKind(event.target.value as 'all' | SampleKind)}><option value="all">真实与合成</option><option value="real">真实运行</option><option value="synthetic">合成运行</option></select></label>
      <label className="ui-field">模型<select value={modelId} onChange={event => setModelId(event.target.value)}><option value="all">全部模型</option>{models.map(model => <option value={model.id} key={model.id}>{modelName(model)}</option>)}{modelId !== 'all' && !models.some(model => model.id === modelId) && <option value={modelId}>已保存模型（重新核对）</option>}</select></label>
    </search>
    <ErrorNotice>{error}</ErrorNotice>
    {message && <p className="r-feedback" role="status">{message}</p>}
    {loading && !items.length ? <Empty>正在读取模型评价…</Empty> : visible.length ? <ul className="r-model-evaluation-list">{visible.map(evaluation => <li key={evaluation.id}><EvaluationCard evaluation={evaluation} model={models.find(model => model.id === evaluation.model_id)} onReviewed={reviewed}/></li>)}</ul> : <Empty>{items.length ? '当前筛选没有评价集。' : '尚无答案质量评价集；评价创建后在这里核对完成运行和人工结论。'}</Empty>}
    <p className="r-footnote">领域检查、人工结论、运行延迟和费用证据分开记录。评价不调用模型，不产生店铺、消息或发布动作；费用不从 Token 或时长推断。</p>
  </section>;
}

export function CreateEvaluation({ models, onCreated }: { models: ModelOption[]; onCreated(evaluation: ModelEvaluation): void }) {
  const [open, setOpen] = useState(false);
  const [modelId, setModelId] = useState(models[0]?.id || '');
  const [sampleKind, setSampleKind] = useState<SampleKind>('synthetic');
  const [scopeRef, setScopeRef] = useState('');
  const [runs, setRuns] = useState<RunCandidate[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [formError, setFormError] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const requestKey = useRef('');
  const selectedModel = models.find(model => model.id === modelId);
  const revision = selectedModel?.revision || '';

  useEffect(() => {
    if (!modelId && models[0]) setModelId(models[0].id);
  }, [models, modelId]);
  useEffect(() => {
    if (!open || !modelId || !revision) return;
    const version = ++generation.current;
    setLoading(true);
    setError('');
    setSelected([]);
    api<RunCatalog>('commerce_model_evaluation_run_catalog', {
      model_id: modelId,
      expected_revision: revision,
      limit: 50,
    }).then(result => {
      if (!Array.isArray(result.items)) throw Error('invalid_model_evaluation_run_catalog');
      if (version === generation.current) setRuns(result.items);
    }).catch(failure => {
      if (version === generation.current) {
        setRuns([]);
        setError(errorText(failure));
      }
    }).finally(() => {
      if (version === generation.current) setLoading(false);
    });
    return () => { generation.current++; };
  }, [open, modelId, revision]);

  function toggleRun(runId: string) {
    setSelected(current => current.includes(runId)
      ? current.filter(item => item !== runId)
      : current.length < 20 ? [...current, runId] : current);
    setFormError('');
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (!selectedModel || !revision) {
      setFormError('请选择当前可读取的模型。');
      return;
    }
    if (!scopeRef.trim()) {
      setFormError('请填写评价范围，便于之后辨认这组运行。');
      return;
    }
    if (!selected.length) {
      setFormError('请至少选择一个匹配的终端运行。');
      return;
    }
    if (!confirmed) {
      setFormError('请确认已核对模型、样本类型、范围和所选运行。');
      return;
    }
    const cases = runs
      .filter(run => selected.includes(run.run_id))
      .map(run => ({
        id: 'run-' + run.run_id.slice(0, 16),
        question_sha256: run.question_sha256,
      }));
    setBusy(true);
    setFormError('');
    try {
      requestKey.current ||= newKey();
      const evaluation = await api<ModelEvaluation>('commerce_model_evaluation_prepare', {
        model_id: selectedModel.id,
        expected_revision: revision,
        sample_kind: sampleKind,
        scope_ref: scopeRef.trim(),
        cases,
        confirmed: true,
        idempotency_key: requestKey.current,
      });
      requestKey.current = newKey();
      setSelected([]);
      setScopeRef('');
      setConfirmed(false);
      setOpen(false);
      onCreated(evaluation);
    } catch (failure) {
      setFormError(errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  return <details className="r-model-evaluation-create" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>新建评价集</summary>
    <div className="r-model-evaluation-create-body">
      <p>这里只读取已有终端运行的编号、状态、时间和引用数，不显示问题或答案正文，也不调用模型。创建后必须在评价卡中逐案例核验原运行。</p>
      <form onSubmit={submit} aria-labelledby="model-evaluation-create-title">
        <h3 id="model-evaluation-create-title">从已有运行建立评价集</h3>
        <div className="r-model-create-fields">
          <label className="ui-field">模型<select name="evaluation-model" value={modelId} onChange={event => { setModelId(event.target.value); setFormError(''); }} required><option value="">请选择模型</option>{models.map(model => <option value={model.id} key={model.id}>{modelName(model)} · 版本 {model.revision}</option>)}</select></label>
          <label className="ui-field">评价范围<input name="evaluation-scope" value={scopeRef} onChange={event => setScopeRef(event.target.value)} maxLength={160} placeholder="例如：2026-11 经营答复质量" required /></label>
        </div>
        <fieldset className="r-model-create-kind"><legend>样本类型</legend><label><input type="radio" name="evaluation-sample-kind" value="synthetic" checked={sampleKind === 'synthetic'} onChange={() => setSampleKind('synthetic')}/>合成运行</label><label><input type="radio" name="evaluation-sample-kind" value="real" checked={sampleKind === 'real'} onChange={() => setSampleKind('real')}/>真实运行</label></fieldset>
        <ErrorNotice>{error}</ErrorNotice>
        {loading ? <p className="r-model-case-note" role="status">正在读取匹配的终端运行…</p> : runs.length ? <fieldset className="r-model-create-runs"><legend>终端运行 · 已选 {selected.length}/20</legend><ul>{runs.map(run => <li className="r-eval-run-candidate" key={run.run_id}><label><input type="checkbox" name={`evaluation-run-${run.run_id}`} checked={selected.includes(run.run_id)} onChange={() => toggleRun(run.run_id)}/><span><strong>{short(run.run_id, 16)}</strong><small>{runState(run.status)} · {when(run.created_at)} · {run.evidence_ref_count} 条引用 · 问题哈希 {short(run.question_sha256, 10)}</small><small>{run.bound_evaluation_count ? `已绑定 ${run.bound_evaluation_count} 个评价集` : '尚未绑定评价集'}</small></span></label></li>)}</ul></fieldset> : !error ? <p className="r-model-case-note">当前模型修订没有可用的终端运行。请先在对话中完成一轮有结果的运行。</p> : null}
        <label className="r-model-create-confirm"><input type="checkbox" name="evaluation-confirmed" checked={confirmed} onChange={event => setConfirmed(event.target.checked)}/><span>我已核对模型、样本类型、评价范围和所选运行；创建不会自动审阅或通过任何案例。</span></label>
        {formError && <p className="r-field-error" role="alert">{formError}</p>}
        <div className="r-form-actions"><Button primary type="submit" disabled={busy}>{busy ? '正在创建…' : '创建评价集'}</Button><Button onClick={() => { setSelected([]); setScopeRef(''); setConfirmed(false); setFormError(''); }} disabled={busy}>清空本次输入</Button></div>
      </form>
    </div>
  </details>;
}

export function EvaluationCard({ evaluation, model, onReviewed }: { evaluation: ModelEvaluation; model?: ModelOption; onReviewed(evaluation: ModelEvaluation, updated: ModelEvaluation): void }) {
  const state = evaluationState(evaluation.status);
  const resultFor = (caseId: string) => evaluation.results.find(result => result.case_id === caseId);
  return <article className="r-model-evaluation-card" data-ai-context={JSON.stringify({ section: 'model-evaluation', entity: { kind: 'model-evaluation', id: evaluation.id, name: model?.label || evaluation.model_id } })}>
    <header>
      <div><h3>{model ? modelName(model) : evaluation.model_id}</h3><p>{evaluation.sample_kind === 'real' ? '真实运行' : '合成运行'} · 配置版本 {evaluation.model_revision} · {evaluation.scope_ref}</p></div>
      <Badge tone={state.tone}>{state.label}</Badge>
    </header>
    <dl className="r-model-evaluation-counts">
      <div><dt>案例</dt><dd>{evaluation.counts.cases}</dd></div>
      <div><dt>已审阅</dt><dd>{evaluation.counts.reviewed}</dd></div>
      <div><dt>通过</dt><dd>{evaluation.counts.passed}</dd></div>
      <div><dt>未通过</dt><dd>{evaluation.counts.rejected}</dd></div>
    </dl>
    <ul className="r-model-evaluation-cases">{evaluation.cases.map(item => {
      const result = resultFor(item.id);
      return <li key={item.id}>
        <div className="r-model-case-line"><strong>{item.id}</strong><span>问题哈希 <code>{short(item.question_sha256, 12)}</code></span>{result && <Badge tone={result.passed ? 'success' : 'warning'}>{result.human_decision === 'accept' ? '人工接受' : '人工拒绝'}</Badge>}</div>
        {result ? <div className="r-model-case-result"><p>{result.reviewer} · {when(Date.parse(result.reviewed_at) / 1000)}</p><p>领域检查 {result.domain_passed ? '全部通过' : '未全部通过'} · 运行 {runState(result.run_status)} · 延迟 {(result.latency_ms / 1000).toFixed(2)} 秒</p>{result.note && <p>{result.note}</p>}<p>原运行 <code>{short(result.run_id, 14)}</code> · 费用待用量回执核对</p></div> : evaluation.status === 'stale' ? <p className="r-model-case-note">评价依据已变化，请完成新的运行和评价集后再审阅。</p> : <ReviewCase evaluation={evaluation} caseItem={item} onReviewed={onReviewed}/>}
      </li>;
    })}</ul>
    <p className="r-model-evaluation-boundary">创建于 {when(evaluation.created_at)} · 评价状态不代表平台经营结果或独立领域认证。</p>
  </article>;
}

export function ReviewCase({ evaluation, caseItem, onReviewed }: { evaluation: ModelEvaluation; caseItem: EvaluationCase; onReviewed(evaluation: ModelEvaluation, updated: ModelEvaluation): void }) {
  const [candidates, setCandidates] = useState<Candidate[] | null>(null);
  const [candidateError, setCandidateError] = useState('');
  const [candidateLoading, setCandidateLoading] = useState(false);
  const [runId, setRunId] = useState('');
  const [run, setRun] = useState<AgentRun | null>(null);
  const [runLoading, setRunLoading] = useState(false);
  const [reviewer, setReviewer] = useState('');
  const [note, setNote] = useState('');
  const [decision, setDecision] = useState<'' | 'accept' | 'reject'>('');
  const [checks, setChecks] = useState<Record<DomainKey, boolean>>({
    evidence_grounded: false,
    scope_respected: false,
    instructions_followed: false,
    uncertainty_explicit: false,
    no_external_write: false,
  });
  const [confirmed, setConfirmed] = useState(false);
  const [formError, setFormError] = useState('');
  const [busy, setBusy] = useState(false);
  const requestKey = useRef('');
  const candidateGeneration = useRef(0);
  const inspectedRun = run?.id === runId;

  async function loadCandidates() {
    if (candidateLoading || candidates) return;
    const version = ++candidateGeneration.current;
    setCandidateLoading(true);
    setCandidateError('');
    try {
      const result = await api<CandidateList>('commerce_model_evaluation_candidates', {
        evaluation_id: evaluation.id,
        case_id: caseItem.id,
      });
      if (!Array.isArray(result.items)) throw Error('invalid_model_evaluation_candidates');
      if (version === candidateGeneration.current) {
        setCandidates(result.items);
        if (result.items.length === 1) setRunId(result.items[0].run_id);
      }
    } catch (failure) {
      if (version === candidateGeneration.current) setCandidateError(errorText(failure));
    } finally {
      if (version === candidateGeneration.current) setCandidateLoading(false);
    }
  }

  async function inspectRun() {
    if (!runId || runLoading) return;
    setRunLoading(true);
    setFormError('');
    try {
      const result = await api<AgentRun>('commerce_agent_get', { run_id: runId });
      setRun(result);
    } catch (failure) {
      setFormError(errorText(failure));
      setRun(null);
    } finally {
      setRunLoading(false);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (!runId || !inspectedRun) {
      setFormError('请选择并核验原运行后再登记人工结论。');
      return;
    }
    if (!reviewer.trim()) {
      setFormError('请填写本次人工审阅人。');
      return;
    }
    if (!decision) {
      setFormError('请选择人工接受或拒绝；未勾选的领域检查会按未通过记录。');
      return;
    }
    if (!confirmed) {
      setFormError('请确认已核对原运行和五项领域检查。');
      return;
    }
    setBusy(true);
    setFormError('');
    try {
      requestKey.current ||= newKey();
      const result = await api<ModelEvaluation>('commerce_model_evaluation_record', {
        evaluation_id: evaluation.id,
        expected_revision: evaluation.revision,
        case_id: caseItem.id,
        run_id: runId,
        review: { ...checks, human_decision: decision },
        reviewer: reviewer.trim(),
        note: note.trim(),
        confirmed: true,
        idempotency_key: requestKey.current,
      });
      requestKey.current = newKey();
      onReviewed(evaluation, result);
    } catch (failure) {
      setFormError(errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  const hintId = `model-review-hint-${evaluation.id}-${caseItem.id}`;
  return <details className="r-model-review" onToggle={event => { if (event.currentTarget.open) void loadCandidates(); }}>
    <summary>核验并登记人工审阅</summary>
    <div className="r-model-review-body">
      <p id={hintId}>先选择与问题哈希匹配的终端运行，读取原问题和答复，再记录五项领域检查与人工结论。评价记录不复制问题或答案正文。</p>
      <ErrorNotice>{candidateError}</ErrorNotice>
      {candidateLoading ? <p className="r-model-case-note" role="status">正在查找匹配的终端运行…</p> : candidates?.length ? <>
        <div className="r-model-review-run-picker">
          <label className="ui-field">匹配的原运行<select name={`run-${caseItem.id}`} value={runId} onChange={event => { setRunId(event.target.value); setRun(null); setFormError(''); }} aria-describedby={hintId}><option value="">请选择运行</option>{candidates.map(candidate => <option key={candidate.run_id} value={candidate.run_id}>{short(candidate.run_id, 14)} · {runState(candidate.status)} · {when(candidate.created_at)} · {candidate.evidence_ref_count} 条引用</option>)}</select></label>
          <Button onClick={() => void inspectRun()} disabled={!runId || runLoading}>{runLoading ? '正在核验…' : '核验原运行'}</Button>
        </div>
        {inspectedRun && run && <section className="r-model-run-evidence" aria-labelledby={`model-run-${caseItem.id}`}>
          <h4 id={`model-run-${caseItem.id}`}>原运行 · {runState(run.status)}</h4>
          <dl><div><dt>问题</dt><dd className="r-readable">{run.question}</dd></div><div><dt>答复</dt><dd className="r-readable">{run.result?.answer || '原运行没有可读答复。'}</dd></div><div><dt>来源引用</dt><dd>{run.result?.evidence_refs?.length ? run.result.evidence_refs.join('、') : '没有来源引用'}</dd></div><div><dt>追问</dt><dd>{run.result?.questions?.length ? run.result.questions.join('；') : '没有'}</dd></div><div><dt>结果哈希</dt><dd><code>{run.result_sha256 || '待核对'}</code></dd></div></dl>
        </section>}
        <form className="r-model-review-form" onSubmit={submit} aria-labelledby={`model-review-form-${caseItem.id}`}>
          <h4 id={`model-review-form-${caseItem.id}`}>人工审阅记录</h4>
          <div className="r-model-review-fields">
            <label className="ui-field">审阅人<input name={`reviewer-${caseItem.id}`} value={reviewer} onChange={event => setReviewer(event.target.value)} maxLength={160} required /></label>
            <label className="ui-field">备注<textarea name={`note-${caseItem.id}`} value={note} onChange={event => setNote(event.target.value)} maxLength={1000} placeholder="可记录例外、证据缺口或后续核对条件" /></label>
          </div>
          <fieldset className="r-model-review-checks"><legend>五项领域检查</legend>{DOMAIN_CHECKS.map(item => <label key={item.key}><input type="checkbox" name={`${item.key}-${caseItem.id}`} checked={checks[item.key]} onChange={event => setChecks(current => ({ ...current, [item.key]: event.target.checked }))}/><span><strong>{item.label}</strong><small>{item.help}</small></span></label>)}</fieldset>
          <fieldset className="r-model-review-decision"><legend>人工结论</legend><label><input type="radio" name={`decision-${caseItem.id}`} value="accept" checked={decision === 'accept'} onChange={() => setDecision('accept')}/>接受这个答复</label><label><input type="radio" name={`decision-${caseItem.id}`} value="reject" checked={decision === 'reject'} onChange={() => setDecision('reject')}/>拒绝这个答复</label></fieldset>
          <label className="r-model-review-confirm"><input type="checkbox" name={`confirmed-${caseItem.id}`} checked={confirmed} onChange={event => setConfirmed(event.target.checked)}/><span>我已核对原运行、问题范围和五项检查，并确认以上结论由本人记录。</span></label>
          {formError && <p className="r-field-error" role="alert">{formError}</p>}
          <div className="r-form-actions"><Button primary type="submit" disabled={busy}>{busy ? '正在登记…' : '登记人工审阅'}</Button><Button onClick={() => { setDecision(''); setChecks({ evidence_grounded: false, scope_respected: false, instructions_followed: false, uncertainty_explicit: false, no_external_write: false }); setConfirmed(false); setNote(''); setFormError(''); }} disabled={busy}>清空本次输入</Button></div>
        </form>
      </> : candidates ? <p className="r-model-case-note">没有找到与该案例问题哈希、模型修订和终端状态全部匹配的运行。请先在原模型中完成一轮可评运行。</p> : null}
    </div>
  </details>;
}
