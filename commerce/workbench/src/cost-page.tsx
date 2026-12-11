import { useEffect, useRef, useState } from 'react';
import { api, errorText as sharedErrorText } from './api';
import { CalculationContext, CalculationResult, UnitEconomicsForm, fromInput, toInput, type Values } from './calculation';
import { Badge, Button, Empty, ErrorNotice, FieldDiff } from './ui';
import type { Calculation, Input, Product } from './types';
import { differences, labels, validateInput, type FieldErrors } from './cost-input';
import { CampaignScenarios } from './campaign-scenarios';
import { ProductCostScenarios } from './product-cost-scenarios';

const draftScope = { module: 'operations', form: 'cost', case_id: '' };
type CostDraft = { revision: number; payload: { values?: Values; origin?: string } | null };
type CostProduct = Product & {
  supply_decision?: { quantity: number; order_units: number; goods_subtotal: string; currency: string };
  artifacts?: { economics?: { payload?: Input } | null };
  calculation: Calculation & { stale?: boolean };
};

function errorText(failure: unknown) {
  const code = failure instanceof Error ? failure.message : '';
  if (code === 'workspace_currency_required') return '请先确认当前成本币种，再保存并测算。';
  if (code === 'workspace_quote_not_ready') return '报价依据尚未就绪，请核对原商品报价后重新读取成本。';
  if (code === 'workspace_handoff_held') return '测算交接尚未确认，请读取原商品版本核对。';
  return sharedErrorText(failure);
}

export function CostPage({ caseId = '', onReturn, onEditState }: { caseId?: string; onReturn?: () => void; onEditState?: (caseId: string, dirty: boolean) => void }) {
  const [values, setValues] = useState<Values>({}), [dirty, setDirty] = useState(false);
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), [message, setMessage] = useState(''), [loaded, setLoaded] = useState(false);
  const [standardResult, setStandardResult] = useState<Calculation | null>(null), [draftRevision, setDraftRevision] = useState(0);
  const [product, setProduct] = useState<CostProduct | null>(null);
  const [sourceReviewed, setSourceReviewed] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [standardReview, setStandardReview] = useState<CostDraft | null>(null);
  const [workspaceReview, setWorkspaceReview] = useState<CostProduct | null>(null), [scenarioDirty, setScenarioDirty] = useState(false), [scenarioWriting, setScenarioWriting] = useState(false);
  const [blocked, setBlocked] = useState(false), [unknown, setUnknown] = useState(false);
  const page = useRef<HTMLDivElement>(null);
  const operation = useRef(false), version = useRef(0);
  const draftValues = useRef<Values>({}), pendingEdits = useRef(false);
  const uncommitted = dirty || (!caseId && differences(values, draftValues.current).length > 0);
  pendingEdits.current = uncommitted || scenarioDirty || unknown;
  const editCallback = useRef(onEditState); editCallback.current = onEditState;
  useEffect(() => { editCallback.current?.(caseId, uncommitted || scenarioDirty || operation.current || unknown); }, [caseId, uncommitted, scenarioDirty, busy, unknown]);
  useEffect(() => () => editCallback.current?.(caseId, false), [caseId]);
  useEffect(() => {
    const protect = (event: BeforeUnloadEvent) => { if (pendingEdits.current || operation.current) { event.preventDefault(); event.returnValue = ''; } };
    window.addEventListener('beforeunload', protect);
    return () => window.removeEventListener('beforeunload', protect);
  }, []);

  async function standardLoad() {
    const saved = await api<CostDraft>('commerce_form_draft_get', { scope: draftScope });
    return saved;
  }

  function adoptStandard(saved: CostDraft, keepLocal = false) {
    draftValues.current = { ...saved.payload?.values };
    setDraftRevision(saved.revision); setStandardReview(null); setBlocked(false); setUnknown(false); setStandardResult(null);
    if (!keepLocal) { setValues(saved.payload?.values || {}); setDirty(false); }
    else setDirty(differences(values, saved.payload?.values || {}).length > 0);
  }

  function adoptWorkspace(current: CostProduct, keepLocal = false) {
    const saved = fromInput(current.forms.cost.payload?.input || current.artifacts?.economics?.payload || {});
    setProduct(current); setStandardReview(null); setWorkspaceReview(null); setBlocked(false); setUnknown(false); setSourceReviewed(false); setFieldErrors({}); setStandardResult(current.calculation);
    if (!keepLocal) { setValues(saved); setDirty(false); } else setDirty(differences(values, saved).length > 0);
    setMessage(keepLocal ? '已核对保存版本，保留本地输入；下次提交会校验本版本。' : '');
  }

  function focusError(errors: FieldErrors) {
    requestAnimationFrame(() => page.current?.querySelector<HTMLInputElement>(`input[name="${Object.keys(errors)[0]}"]`)?.focus());
  }

  async function load(inspect = false) {
    if (operation.current) return;
    const generation = ++version.current; setError('');
    setBusy(true);
    try {
      if (caseId) {
        const item = await api<CostProduct>('commerce_workspace_get', { case_id: caseId });
        if (generation !== version.current) return;
        if (item.case.id !== caseId) throw Error('workspace_source_changed');
        if (inspect && (dirty || blocked || unknown)) {
          setProduct(item); setWorkspaceReview(item); setMessage('已读取当前商品成本版本，本地输入已保留。');
        } else {
          adoptWorkspace(item);
        }
        setLoaded(true);
        return;
      }
      const saved = await standardLoad();
      if (generation !== version.current) return;
      if (inspect && (dirty || blocked || unknown)) { setStandardReview(saved); setMessage('已读取当前草稿，请核对后选择采用或保留本地输入。'); }
      else adoptStandard(saved);
      setLoaded(true);
    } catch (e) {
      if (generation !== version.current) return;
      setError(errorText(e));
    } finally { if (generation === version.current) setBusy(false); }
  }

  useEffect(() => { void load(); return () => { version.current++; }; }, []);

  function edit(next: Values) {
    setValues(next); setDirty(true); setMessage(''); setError('');
    setFieldErrors(previous => Object.fromEntries(Object.entries(previous).filter(([key]) => next[key] === values[key])));
  }

  async function submit(action: 'update' | 'calculate') {
    if (!loaded || operation.current || scenarioWriting || blocked || unknown || standardReview || workspaceReview) return;
    if ((product?.forms.cost.stale || product?.calculation.stale) && !sourceReviewed) { setError('请先核对当前商品依据，再明确保存或重新测算。'); return; }
    const errors = validateInput(values); setFieldErrors(errors);
    if (Object.keys(errors).length) { setError('请修正标记字段。'); focusError(errors); return; }
    operation.current = true; setBusy(true); setError(''); setMessage('');
    const generation = version.current;
    try {
      const input = toInput(values);
      if (caseId) {
        if (!product || product.case.id !== caseId) throw Error('workspace_source_changed');
        if (action === 'calculate' && (!product.case.currency || product.case.currency !== input.currency)) throw Error('workspace_currency_required');
        let revision = product.forms.cost.revision; const source = product.source_sha256;
        if (action === 'update' || dirty || product.forms.cost.stale || !revision) {
          const saved = await api<{ revision: number; payload: { input: Input }; source_sha256: string }>('commerce_workspace_save', { case_id: caseId, form: 'cost', payload: { input }, expected_revision: revision, expected_source_sha256: source });
          if (generation !== version.current) return;
          revision = saved.revision;
          setProduct({ ...product, forms: { ...product.forms, cost: { revision, payload: saved.payload, stale: false } } });
          setDirty(false); setStandardResult(null);
        }
        if (action === 'calculate') await api<Calculation>('commerce_workspace_calculate', { case_id: caseId, expected_revision: revision, expected_source_sha256: source });
        const current = await api<CostProduct>('commerce_workspace_get', { case_id: caseId });
        if (generation !== version.current) return;
        if (current.case.id !== caseId) throw Error('workspace_source_changed');
        adoptWorkspace(current);
        if (action === 'update') setStandardResult(null);
        setMessage(action === 'update' ? '输入已保存，测算结果待重新计算。' : current.calculation.status === 'HOLD' ? '资料尚未齐全，请补齐后继续。' : '已按本次输入计算并保存。');
        return;
      }
      if (action === 'update') {
        const saved = await api<{ revision: number }>('commerce_form_draft_save', { scope: draftScope, payload: { values, origin: 'manual' }, expected_revision: draftRevision });
        if (generation === version.current) { draftValues.current = { ...values }; setDraftRevision(saved.revision); setDirty(false); setStandardResult(null); setMessage('输入已保存。'); }
      } else {
        const result = await api<Calculation>('commerce_unit_economics', { input });
        if (generation === version.current) { setStandardResult(result); setDirty(false); setMessage('已按当前输入计算；输入需显式保存后才能恢复。'); }
      }
    } catch (e) {
      if (generation === version.current) {
        setError(errorText(e));
        const code = e instanceof Error ? e.message : '';
        if (code === 'request_outcome_unknown' || e instanceof TypeError) { setUnknown(true); setBlocked(true); }
        if (['form_draft_conflict', 'workspace_source_changed', 'idempotency_conflict'].includes(code)) setBlocked(true);
      }
    } finally { operation.current = false; if (generation === version.current) setBusy(false); }
  }

  async function confirmCurrency() {
    const currency = values.currency?.trim().toUpperCase();
    if (!product || !currency || !/^[A-Z]{3}$/.test(currency) || busy || scenarioWriting || operation.current || unknown || blocked || standardReview || workspaceReview) return;
    const generation = version.current; operation.current = true; setBusy(true); setError(''); setMessage(''); let confirmed = false;
    try {
      await api('commerce_workspace_currency', { case_id: caseId, currency, expected_source_sha256: product.source_sha256 });
      confirmed = true;
      const current = await api<CostProduct>('commerce_workspace_get', { case_id: caseId });
      if (generation !== version.current) return;
      if (current.case.id !== caseId) throw Error('workspace_source_changed');
      setProduct(current); setSourceReviewed(true); setDirty(true); setMessage('成本币种已确认；核对当前参数后保存或测算。');
    } catch (failure) {
      if (generation === version.current) {
        setError(errorText(failure));
        if (confirmed) { setBlocked(true); setMessage('币种已确认，但新成本版本尚未读回，请读取当前保存版本核对。'); }
        if (failure instanceof TypeError || failure instanceof Error && failure.message === 'request_outcome_unknown') { setUnknown(true); setBlocked(true); }
      }
    } finally { operation.current = false; if (generation === version.current) setBusy(false); }
  }

  const result = standardResult;
  const basisStale = !!(product?.forms.cost.stale || product?.calculation.stale);
  const changed = workspaceReview ? differences(values, fromInput(workspaceReview.forms.cost.payload?.input || workspaceReview.artifacts?.economics?.payload || {})) : standardReview ? differences(values, standardReview.payload?.values || {}) : [];
  const savedValues = workspaceReview ? fromInput(workspaceReview.forms.cost.payload?.input || workspaceReview.artifacts?.economics?.payload || {}) : standardReview?.payload?.values || {};
  return <div className="r-page r-cost-page" ref={page} data-ai-page="operations" data-ai-context={JSON.stringify({ section: 'cost', ...(caseId ? { entity: { kind: 'case', id: caseId, name: product?.name } } : {}), input: Object.fromEntries(Object.entries(values).map(([k, v]) => [k, k.endsWith('_rate') && v && Number.isFinite(Number(v)) ? Number(v) / 100 : v])), source_refs: product?.source_sha256 ? { case: product.source_sha256 } : {}, errors: [error, basisStale ? '商品依据已变化，请核对后重新保存。' : '', ...Object.values(fieldErrors)].filter(Boolean).slice(0, 3) })}>
    <div className="r-page-heading"><div><h1>{product?.name || (caseId ? '当前商品成本' : '成本测算')}</h1><p>{caseId ? '成本测算 · 当前商品' : '未关联商品 · 同币种通用测算'}</p></div><div className="r-actions">{caseId && <Button onClick={onReturn}>返回原商品</Button>}<Button onClick={() => void load(true)} disabled={busy || scenarioWriting}>读取当前保存版本</Button></div></div>
    {product?.case.id === caseId && product?.supply_decision && <details className="r-panel">
      <summary>选用时的报价依据 · 批次货款 {product.supply_decision.goods_subtotal} {product.supply_decision.currency}</summary>
      <p>需求 {product.supply_decision.quantity} 件，按起订量与整包装需订 {product.supply_decision.order_units} 件。此金额只含当时的货款；下方成本按单件核算，运费、税费等需另外核对。</p>
    </details>}
    <div className="r-scope-line"><Badge tone="blue">{product?.case.scope.synthetic === true ? '合成示例 · ' : ''}{basisStale ? '依据待核对' : product ? '当前商品 · 同币种' : '本次填写 · 同币种'}</Badge><details><summary>显示与版本</summary><p>标准表单{product ? ` · 成本修订 ${product.forms.cost.revision}` : ` · 保存修订 ${draftRevision}`}</p></details></div>
    <ErrorNotice>{error || (basisStale ? '商品依据已变化，请核对后重新保存。' : '')}</ErrorNotice>
    {unknown && <p role="status">提交结果尚未确认。已暂停保存与测算，请先读取当前保存版本核对。</p>}
    {(standardReview || workspaceReview) && <section className="r-source-recovery" aria-label="核对保存版本"><p>当前保存修订 {workspaceReview?.forms.cost.revision ?? standardReview?.revision}；本地输入已保留。</p><FieldDiff rows={changed.map(key => ({ key, label: labels[key] + (key.endsWith('_rate') ? '（%）' : ''), before: values[key], after: savedValues[key] }))} beforeLabel="本地输入" afterLabel="保存版本" /><div className="r-actions"><Button onClick={() => workspaceReview ? adoptWorkspace(workspaceReview) : standardReview && adoptStandard(standardReview)}>采用保存版本</Button><Button onClick={() => workspaceReview ? adoptWorkspace(workspaceReview, true) : standardReview && adoptStandard(standardReview, true)}>核对后保留本地输入</Button></div></section>}
    {basisStale && !workspaceReview && <div className="r-source-recovery"><label><input type="checkbox" checked={sourceReviewed} onChange={e => setSourceReviewed(e.target.checked)} />已核对当前商品依据，继续使用本次填写的参数</label><Button disabled={!sourceReviewed || busy || scenarioWriting || blocked} onClick={() => void submit('update')}>确认并保存当前依据</Button></div>}
    {product && product.case.currency !== values.currency?.trim().toUpperCase() && <div className="r-source-recovery"><span>商品成本币种：{product.case.currency || '待确认'}；本次输入：{values.currency?.trim().toUpperCase() || '待填写'}</span><Button disabled={busy || scenarioWriting || unknown || blocked || !!standardReview || !!workspaceReview || !values.currency?.trim() || !/^[A-Z]{3}$/.test(values.currency.trim().toUpperCase())} onClick={() => void confirmCurrency()}>确认使用此币种</Button></div>}
    {message && <p role="status" className="r-feedback">{message}</p>}
    {!loaded ? <Empty>{error ? caseId ? '未读到当前商品成本，请读取当前保存版本或核对原商品连接。' : '未读到测算记录，可重读后继续。' : '正在读取保存的输入…'}</Empty> : <CalculationContext.Provider value={{ values, onChange: edit, busy: busy || scenarioWriting || blocked || !!standardReview || !!workspaceReview, dirty: uncommitted, bound: !!caseId, errors: fieldErrors, calculate: () => void submit('calculate'), save: () => void submit('update') }}><div className="r-calculation-grid"><UnitEconomicsForm /><CalculationResult result={dirty ? null : result} /></div></CalculationContext.Provider>}
    {loaded && caseId && product && <ProductCostScenarios key={caseId} snapshot={{ caseId, sourceSha: product.source_sha256, costRevision: product.forms.cost.revision }} disabled={busy || blocked || unknown || dirty || !!standardReview || !!workspaceReview || basisStale || result?.status !== 'CALCULATED'} onEditState={setScenarioDirty} onWriting={setScenarioWriting} />}
    {loaded && <CampaignScenarios values={values} disabled={busy || scenarioWriting || blocked || unknown || !!standardReview || !!workspaceReview || !!(basisStale && !sourceReviewed)} />}
  </div>;
}
