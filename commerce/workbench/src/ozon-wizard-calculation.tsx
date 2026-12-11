import {useRef, useState, type FormEvent} from 'react';
import {api, errorText} from './api';
import {Badge, Button, ErrorNotice, Panel} from './ui';
import {branchTool, issueText, parseJson, retroTool, samples} from './ozon-wizard-state';

interface Batch {
  batch_id: string;
  period_start: string;
  period_end: string;
  fulfillment_route_id: string;
}

interface BranchResult {
  status: 'CALCULATED' | 'HOLD';
  currency: string;
  mature_batch: Batch & {store_ref: string};
  expected_contribution_per_shipped_order: number;
  pre_shipment_cancelled_rate_tracked_separately: number | null;
  branches: Array<{
    branch: string;
    rate: number;
    net_settlement: number;
    contribution: Record<string, number>;
    source_ref: string;
  }>;
}

interface RetrospectResult {
  store_ref: string;
  sku: string;
  batch: Batch & {orders_shipped: number | null};
  predicted: {per_shipped_order: number; basis_note: string; branch_rates: Record<string, number>};
  actual: {per_shipped_order: number; currency: string; evidence_ref: string; branch_rates: Record<string, number>};
  variance: {amount: number};
  settled_orders: number | null;
  min_mature_orders: number;
  sample_sufficient: boolean;
  sample_reasons: string[];
  comparison_ready?: boolean;
  recommendation_text: string;
  auto_scale_recommended: boolean;
}

const calculations = {
  branch: {
    title: '分支损益', label: '分支损益 JSON', submit: '试算分支损益', tool: branchTool,
    help: '填入同批次各分支的占比、每单净结算和来源。',
  },
  retro: {
    title: '试销复盘', label: '试销复盘 JSON', submit: '运行试销复盘', tool: retroTool,
    help: '填入同一批次、同币种的预估贡献与结算依据。',
  },
};

const branches: Record<string, string> = {
  delivered: '已送达', unopened_rejected: '未拆封拒收', opened_rejected: '拆封拒收',
  post_delivery_return: '送达后退货',
};

const limitations: Record<string, string> = {
  batch_not_mature: '批次未成熟', orders_shipped_missing: '缺少已发单数',
  orders_settled_missing: '缺少结算单数', settled_orders_below_minimum: '结算单数低于门槛',
  fulfillment_route_changed: '批次内更换线路', stockout_in_batch: '批次内断货',
};

const percent = (rate: number) => `${Math.round(rate * 1e6) / 1e4}%`;

function BatchSummary({batch, store, sku}: {batch: Batch; store: string; sku?: string}) {
  return <p className="r-footnote r-oz-batch">
    店铺 {store}{sku && <> · SKU {sku}</>} · 批次 {batch.batch_id} · 线路 {batch.fulfillment_route_id}
    <br/>{batch.period_start} 至 {batch.period_end}
  </p>;
}

function BranchSummary({result}: {result: BranchResult}) {
  return <>
    <p><Badge tone={result.status === 'CALCULATED' ? 'blue' : 'warning'}>
      {result.status === 'CALCULATED' ? '已试算' : '缺分支来源'}
    </Badge> 期望贡献 {result.expected_contribution_per_shipped_order} {result.currency}/已发单</p>
    <BatchSummary batch={result.mature_batch} store={result.mature_batch.store_ref}/>
    <ul className="r-oz-list">{result.branches.map(branch => <li key={branch.branch}>
      <strong>{branches[branch.branch]}</strong>
      {percent(branch.rate)} × {branch.net_settlement} = {branch.contribution[result.currency]} {result.currency}
      <small>来源 {branch.source_ref || '待补'}</small>
    </li>)}</ul>
    <p className="r-footnote">未发货取消 {result.pre_shipment_cancelled_rate_tracked_separately === null
      ? '待补' : percent(result.pre_shipment_cancelled_rate_tracked_separately)}</p>
  </>;
}

function RetrospectSummary({result}: {result: RetrospectResult}) {
  const canCompare = result.comparison_ready ?? (result.sample_sufficient && result.sample_reasons.length === 0);
  return <>
    <p><Badge tone={canCompare ? 'blue' : 'warning'}>{canCompare ? '已比较' : '需复核'}</Badge>
      {' '}预估 {result.predicted.per_shipped_order} → 实际 {result.actual.per_shipped_order} {result.actual.currency}（差 {result.variance.amount}）</p>
    <BatchSummary batch={result.batch} store={result.store_ref} sku={result.sku}/>
    <p>样本：已发 {result.batch.orders_shipped ?? '待补'} 单 · 结算 {result.settled_orders ?? '待补'} 单 / 门槛 {result.min_mature_orders}{result.sample_sufficient ? '（充分）' : '（不足）'}</p>
    {result.sample_reasons.length > 0 && <p>限制：{result.sample_reasons.map(reason => limitations[reason] || reason).join('、')}</p>}
    <ul className="r-oz-list">{Object.entries(result.predicted.branch_rates).map(([branch, rate]) => <li key={branch}>
      <strong>{branches[branch]}</strong> 预估 {percent(rate)} → 实际 {percent(result.actual.branch_rates[branch])}
    </li>)}</ul>
    <p className="r-footnote r-oz-batch">预估口径 {result.predicted.basis_note}<br/>结算依据 {result.actual.evidence_ref}</p>
    <p>{result.recommendation_text}</p>
    <p className="r-footnote">自动扩量建议：{result.auto_scale_recommended ? '有' : '无'}。经营操作须负责人批准。</p>
  </>;
}

export function OzonWizardCalculation({kind, visible}: {kind: keyof typeof calculations; visible: boolean}) {
  const config = calculations[kind];
  const fieldId = 'ozon-calculation-' + kind;
  const [draft, setDraft] = useState('');
  const [sampleLoaded, setSampleLoaded] = useState(false);
  const [result, setResult] = useState<BranchResult | RetrospectResult | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const version = useRef(0);
  const input = useRef<HTMLTextAreaElement>(null);

  function update(value: string, sample = sampleLoaded) {
    version.current += 1;
    setDraft(value);
    setSampleLoaded(sample);
    setResult(null);
    setError('');
    setBusy(false);
  }

  async function calculate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const request = ++version.current;
    setResult(null);
    setError('');
    try {
      const value = parseJson(draft, config.label);
      setBusy(true);
      const output = await api<BranchResult | RetrospectResult>(config.tool, {input: value});
      if (request === version.current) setResult(output);
    } catch (failure) {
      if (request !== version.current) return;
      const code = failure instanceof Error ? failure.message : '';
      setError(issueText(code) || errorText(failure));
      if (form.contains(document.activeElement)) input.current?.focus();
    } finally {
      if (request === version.current) setBusy(false);
    }
  }

  return <div hidden={!visible}>
    <Panel title={config.title}>
      <form className="r-oz-form" aria-labelledby={fieldId + '-label'} onSubmit={calculate}>
        <label className="ui-field" htmlFor={fieldId}>
          <span id={fieldId + '-label'}>{config.label}</span>
          <textarea name="input" id={fieldId} ref={input} value={draft} onChange={event => update(event.target.value)}
            rows={8} required spellCheck={false} autoCapitalize="off" autoComplete="off" aria-invalid={!!error}
            aria-describedby={fieldId + '-help' + (error ? ' ' + fieldId + '-error' : '')}/>
        </label>
        <small id={fieldId + '-help'} className="r-oz-help">{config.help}
          {sampleLoaded && ' 换用业务资料前请清空示例。'}</small>
        <div id={fieldId + '-error'}><ErrorNotice>{error}</ErrorNotice></div>
        <div className="r-actions">
          <Button primary type="submit" aria-disabled={busy} aria-busy={busy}>{busy ? '计算中…' : config.submit}</Button>
          <Button type="button" onClick={() => update(JSON.stringify(samples[kind], null, 2), true)}>填入{config.title}示例</Button>
          <Button type="button" onClick={() => update('', false)}>清空{config.title}</Button>
        </div>
      </form>
      <section className="r-oz-branch" aria-label={config.title + '结果'} aria-live="polite">
        {result && <>
          <p><Badge tone={sampleLoaded ? 'warning' : 'gray'}>{sampleLoaded ? '合成示例结果' : '依据输入资料计算'}</Badge></p>
          {'branches' in result ? <BranchSummary result={result}/> : <RetrospectSummary result={result}/>}
        </>}
      </section>
    </Panel>
  </div>;
}
