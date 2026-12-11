import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import { adoptionErrorText as errorText } from './adoption-errors';
import { Button, Empty, ErrorNotice, Panel } from './ui';
import { requestKey } from './adoption-types';
import './adoption.css';

const fields = [
  ['receipt_id', '回执ID'],
  ['provider', '供应商'],
  ['model', '模型'],
  ['period_start', '用量开始日期'],
  ['period_end', '用量结束日期'],
  ['observed_at', '账单观察时间'],
  ['input_tokens', '输入Token'],
  ['output_tokens', '输出Token'],
  ['amount', '费用（可留空）'],
  ['currency', '币种'],
  ['source_ref', '账单引用'],
  ['description', '说明（可选）'],
];
const sample =
  'receipt_id,provider,model,period_start,period_end,observed_at,input_tokens,output_tokens,amount,currency,source_ref,description\n' +
  'R1,OpenAI,gpt-test,2026-11-01,2026-11-01,2026-11-02T01:00:00+00:00,100,20,0.12,USD,BILL-1,合成用量回执\n' +
  'R2,Local,local-test,2026-11-02,2026-11-02,2026-11-03T01:00:00+00:00,400,100,,CNY,LOCAL-1,金额未知不按Token推算\n';

interface UsageBatch {
  id: string;
  sha256: string;
  status: string;
  synthetic: boolean;
  filename: string;
  row_count: number;
  valid_count: number;
  accepted_count: number;
  duplicate_count: number;
  quarantined_count: number;
  preview: Record<string, string | number | null>[];
  quarantined: { row: number; code: string }[];
  preview_truncated: boolean;
}

interface UsageSummary {
  items: {
    provider: string;
    model: string;
    currency: string;
    receipts: number;
    input_tokens: number;
    output_tokens: number;
    total_tokens: number;
    known_cost: string | null;
    known_cost_receipts: number;
    unknown_cost_receipts: number;
  }[];
  receipt_count: number;
  unknown_cost_receipts: number;
  notice: string;
}

const batchStates: Record<string, string> = {
  preview: '待确认',
  confirmed: '已确认',
  partial: '部分导入',
  rejected: '未导入',
};
const reasons: Record<string, string> = {
  usage_invalid_RECEIPT_ID: '回执 ID 缺失、超长或含控制字符',
  usage_invalid_PROVIDER: '供应商缺失、超长或含控制字符',
  usage_invalid_MODEL: '模型缺失、超长或含控制字符',
  usage_invalid_SOURCE_REF: '账单引用缺失、超长或含控制字符',
  usage_invalid_period: '用量日期无效',
  usage_invalid_period_order: '用量开始日期晚于结束日期',
  usage_invalid_observed_at: '账单观察时间无效或未写时区',
  usage_invalid_tokens: 'Token 须为非负整数',
  usage_invalid_amount: '费用须为非负金额，或留空表示未知',
  usage_missing_or_unsupported_currency: '币种缺失或不受支持',
  usage_receipt_identity_conflict: '同一回执 ID 对应不同内容',
  usage_existing_receipt_conflict: '与已保存回执冲突，原记录已保留',
  usage_column_count_mismatch: '该行列数与表头不一致',
  usage_invalid_description: '说明超过长度限制',
};

export function UsagePage({ demo }: { demo: boolean }) {
  const [filename, setFilename] = useState('usage.csv');
  const [content, setContent] = useState('');
  const [mapping, setMapping] = useState<Record<string, string>>(
    Object.fromEntries(fields.map(([key]) => [key, key])),
  );
  const [batch, setBatch] = useState<UsageBatch | null>(null);
  const [history, setHistory] = useState<UsageBatch[]>([]);
  const [summary, setSummary] = useState<UsageSummary | null>(null);
  const [provider, setProvider] = useState('');
  const [model, setModel] = useState('');
  const [periodStart, setPeriodStart] = useState('');
  const [periodEnd, setPeriodEnd] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [checked, setChecked] = useState(false);
  const [readingFile, setReadingFile] = useState(false);
  const fileEpoch = useRef(0);
  const generation = useRef(0);
  const keys = useRef(new Map<string, string>());

  function invalidateFileRead() {
    fileEpoch.current++;
    setReadingFile(false);
  }

  function changed() {
    invalidateFileRead();
    setBatch(null);
    setSummary(null);
    setChecked(false);
  }

  async function load() {
    const request = ++generation.current;
    try {
      const [batches, totals] = await Promise.all([
        api<{ items: UsageBatch[] }>('commerce_usage_list', { synthetic: demo }),
        api<UsageSummary>('commerce_usage_summary', { synthetic: demo }),
      ]);
      if (request === generation.current) {
        setHistory(batches.items);
        setSummary(totals);
      }
    } catch (failure) {
      if (request === generation.current) setError(errorText(failure));
    }
  }

  useEffect(() => {
    invalidateFileRead();
    setFilename('usage.csv');
    setContent('');
    setHistory([]);
    setBusy(false);
    setError('');
    setBatch(null);
    setSummary(null);
    setChecked(false);
    void load();
    return () => {
      generation.current++;
      fileEpoch.current++;
    };
  }, [demo]);

  async function show(id: string) {
    invalidateFileRead();
    const request = ++generation.current;
    setBusy(true);
    setError('');
    try {
      const result = await api<UsageBatch>('commerce_usage_get', { batch_id: id });
      if (request !== generation.current || result.synthetic !== demo) return;
      setBatch(result);
      setHistory((previous) => [
        result,
        ...previous.filter((item) => item.id !== result.id),
      ]);
      setChecked(false);
    } catch (failure) {
      if (request === generation.current) setError(errorText(failure));
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  async function preview() {
    if (readingFile) return;
    const request = ++generation.current;
    setBusy(true);
    setError('');
    const body = {
      filename,
      content,
      synthetic: demo,
      field_mapping: Object.fromEntries(
        Object.entries(mapping).filter(([, value]) => value.trim()),
      ),
    };
    try {
      const result = await api<UsageBatch>('commerce_usage_preview', {
        ...body,
        idempotency_key: requestKey(keys.current, 'preview', body),
      });
      if (request === generation.current) {
        setBatch(result);
        setHistory((previous) => [
          result,
          ...previous.filter((item) => item.id !== result.id),
        ]);
        setChecked(false);
        setSummary(null);
      }
    } catch (failure) {
      if (request === generation.current) setError(errorText(failure));
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  async function confirm() {
    if (!batch || !checked || batch.synthetic !== demo) return;
    const request = ++generation.current;
    setBusy(true);
    setError('');
    const body = {
      batch_id: batch.id,
      expected_sha256: batch.sha256,
      confirmed: true,
    };
    try {
      const result = await api<UsageBatch>('commerce_usage_confirm', {
        ...body,
        idempotency_key: requestKey(keys.current, 'confirm', body),
      });
      if (request === generation.current) {
        setBatch(result);
        setHistory((previous) => [
          result,
          ...previous.filter((item) => item.id !== result.id),
        ]);
        setChecked(false);
        await readSummary();
      }
    } catch (failure) {
      if (request === generation.current) setError(errorText(failure));
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  async function readSummary() {
    const request = ++generation.current;
    setBusy(true);
    setError('');
    try {
      const value = await api<UsageSummary>('commerce_usage_summary', {
        synthetic: demo,
        provider,
        model,
        period_start: periodStart,
        period_end: periodEnd,
      });
      if (request === generation.current) setSummary(value);
    } catch (failure) {
      if (request === generation.current) setError(errorText(failure));
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  async function fileChanged(file?: File) {
    if (!file) {
      invalidateFileRead();
      return;
    }
    if (file.size > 512000) {
      invalidateFileRead();
      setError('CSV 文件最多 512KB。');
      return;
    }
    changed();
    const request = fileEpoch.current;
    setReadingFile(true);
    setError('');
    try {
      const value = await file.text();
      if (request !== fileEpoch.current) return;
      setContent(value);
      setFilename(file.name);
    } catch {
      if (request === fileEpoch.current) setError('无法读取文件，原输入已保留。');
    } finally {
      if (request === fileEpoch.current) setReadingFile(false);
    }
  }

  return (
    <div
      className="r-page r-usage"
      data-ai-page="usage"
      data-ai-context={JSON.stringify({
        source: 'local',
        filters: { provider, model, period_start: periodStart, period_end: periodEnd },
        cost_inferred_from_tokens: false,
        external_execution_allowed: false,
      })}
    >
      <div className="r-page-heading">
        <div>
          <h1>用量与回执</h1>
          <p>导入模型供应商的用量或账单导出，按供应商、模型、币种和观察日期汇总。</p>
        </div>
        <Button onClick={() => void load()}>刷新回执</Button>
      </div>
      <p className="adoption-notice">
        {demo ? '合成验证范围' : '本机资料范围'} · 文件先预览再确认。
        费用只采用账单明确金额；Token 数量不会推算费用，不同币种不合并。
      </p>
      <ErrorNotice>{error}</ErrorNotice>
      <Panel title="导入用量回执">
        <form
          className="adoption-form"
          aria-label="导入用量回执"
          onSubmit={(event) => {
            event.preventDefault();
            void preview();
          }}
        >
          <fieldset disabled={busy} className="adoption-form">
            <legend className="sr-only">用量回执 CSV</legend>
            <div className="adoption-grid">
              <label className="ui-field">
                CSV 文件
                <input
                  type="file"
                  accept=".csv,text/csv"
                  onChange={(event) => void fileChanged(event.target.files?.[0])}
                />
              </label>
              <label className="ui-field">
                文件名
                <input
                  name="filename"
                  value={filename}
                  maxLength={160}
                  onChange={(event) => {
                    changed();
                    setFilename(event.target.value);
                  }}
                />
              </label>
            </div>
            <label className="ui-field">
              CSV 内容
              <textarea
                name="content"
                value={content}
                maxLength={512000}
                spellCheck={false}
                onChange={(event) => {
                  changed();
                  setContent(event.target.value);
                }}
              />
            </label>
            <details className="r-settlement-mapping">
              <summary>CSV 字段映射</summary>
              <div className="adoption-grid">
                {fields.map(([key, label]) => (
                  <label className="ui-field" key={key}>
                    {label}列
                    <input
                      name={'mapping_' + key}
                      value={mapping[key]}
                      maxLength={128}
                      onChange={(event) => {
                        changed();
                        setMapping({ ...mapping, [key]: event.target.value });
                      }}
                    />
                  </label>
                ))}
              </div>
            </details>
            <p className="adoption-notice">
              费用留空表示供应商未给出金额，不等于零。用量开始和结束日期须与账单口径一致。
            </p>
            <div className="adoption-actions">
              <Button primary type="submit" disabled={readingFile || !content}>
                {readingFile ? '正在读取 CSV…' : '预览用量回执'}
              </Button>
              {demo && <Button
                type="button"
                onClick={() => {
                  changed();
                  setContent(sample);
                  setFilename('synthetic-usage.csv');
                }}
              >
                填入合成示例
              </Button>}
            </div>
          </fieldset>
        </form>
      </Panel>
      {batch && (
        <Panel title={`${batch.filename} · ${batchStates[batch.status] || batch.status}`}>
          <p role="status">
            共 {batch.row_count} 行 · 有效 {batch.valid_count} 行 · 已新增{' '}
            {batch.accepted_count} 行 · 重复 {batch.duplicate_count} 行 · 隔离{' '}
            {batch.quarantined_count} 行
          </p>
          <div
            className="r-table-wrap"
            role="region"
            aria-label="用量回执预览"
            tabIndex={0}
          >
            <table className="data-table">
              <caption className="sr-only">用量回执预览</caption>
              <thead>
                <tr>
                  <th scope="col">回执</th>
                  <th scope="col">供应商 / 模型</th>
                  <th scope="col">观察日期</th>
                  <th scope="col">输入</th>
                  <th scope="col">输出</th>
                  <th scope="col">费用</th>
                  <th scope="col">引用</th>
                </tr>
              </thead>
              <tbody>
                {batch.preview.map((row, index) => (
                  <tr key={row.row_number ?? index}>
                    <th scope="row">{row.receipt_id}{row.row_number != null && <small>第 {row.row_number} 行</small>}</th>
                    <td>
                      {row.provider} / {row.model}
                    </td>
                    <td>{String(row.observed_at)}</td>
                    <td>{row.input_tokens}</td>
                    <td>{row.output_tokens}</td>
                    <td>
                      {row.amount == null || row.amount === ''
                        ? '未知'
                        : `${row.amount} ${row.currency}`}
                    </td>
                    <td>{row.source_ref}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {batch.status === 'preview' && batch.preview_truncated && (
            <p className="adoption-notice">
              预览最多展示 50 条有效记录和 50 条隔离原因。
            </p>
          )}
          {batch.quarantined_count > 0 && (
            <details open>
              <summary>隔离行与原因</summary>
              <ul>
                {batch.quarantined.map((row, index) => (
                  <li key={row.row + ':' + index}>
                    第 {row.row || '—'} 行：
                    {reasons[row.code] || '该行未通过格式校验'}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {batch.status === 'preview' && (
            <>
              <label className="adoption-check">
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={busy}
                  onChange={(event) => setChecked(event.target.checked)}
                />
                我已核对回执来源、日期、Token、已知费用、币种和隔离行，确认保存有效回执。
              </label>
              <div className="adoption-actions">
                <Button primary disabled={busy || !checked} onClick={() => void confirm()}>
                  确认本机导入
                </Button>
              </div>
            </>
          )}
        </Panel>
      )}
      <Panel title="用量汇总">
        <form
          aria-label="筛选用量汇总"
          onSubmit={(event) => {
            event.preventDefault();
            void readSummary();
          }}
        >
          <div className="adoption-grid">
            <label className="ui-field">
              供应商
              <input
                name="provider"
                value={provider}
                maxLength={160}
                onChange={(event) => setProvider(event.target.value)}
              />
            </label>
            <label className="ui-field">
              模型
              <input
                name="model"
                value={model}
                maxLength={160}
                onChange={(event) => setModel(event.target.value)}
              />
            </label>
            <label className="ui-field">
              观察开始日期
              <input
                name="period_start"
                type="date"
                value={periodStart}
                onChange={(event) => setPeriodStart(event.target.value)}
              />
            </label>
            <label className="ui-field">
              观察结束日期
              <input
                name="period_end"
                type="date"
                value={periodEnd}
                onChange={(event) => setPeriodEnd(event.target.value)}
              />
            </label>
          </div>
          <div className="adoption-actions">
            <Button primary type="submit" disabled={busy}>
              汇总用量
            </Button>
          </div>
        </form>
        {summary ? (
          <>
            <p role="status">
              已读 {summary.receipt_count} 条回执 · 其中 {summary.unknown_cost_receipts}{' '}
              条金额未知
            </p>
            {summary.items.length ? (
              <div
                className="r-table-wrap"
                role="region"
                aria-label="按供应商和模型汇总"
                tabIndex={0}
              >
                <table className="data-table">
                  <caption className="sr-only">按供应商和模型汇总</caption>
                  <thead>
                    <tr>
                      <th scope="col">供应商 / 模型</th>
                      <th scope="col">回执</th>
                      <th scope="col">输入 Token</th>
                      <th scope="col">输出 Token</th>
                      <th scope="col">总 Token</th>
                      <th scope="col">已知费用</th>
                      <th scope="col">未知金额</th>
                    </tr>
                  </thead>
                  <tbody>
                    {summary.items.map((item) => (
                      <tr key={item.provider + ':' + item.model + ':' + item.currency}>
                        <th scope="row">
                          {item.provider} / {item.model}
                        </th>
                        <td>{item.receipts}</td>
                        <td>{item.input_tokens}</td>
                        <td>{item.output_tokens}</td>
                        <td>{item.total_tokens}</td>
                        <td>
                          {item.known_cost_receipts ? `${item.known_cost} ${item.currency}` : '未知'}
                        </td>
                        <td>{item.unknown_cost_receipts}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty>当前筛选尚无已确认用量回执。</Empty>
            )}
            <p className="adoption-notice">{summary.notice}</p>
          </>
        ) : (
          <Empty>正在读取用量汇总。</Empty>
        )}
      </Panel>
      <Panel title="用量批次">
        {history.length ? (
          <ul className="adoption-list">
            {history.map((item) => (
              <li key={item.id}>
                <Button disabled={busy} onClick={() => void show(item.id)}>
                  {item.filename} · {batchStates[item.status] || item.status}
                </Button>
              </li>
            ))}
          </ul>
        ) : (
          <Empty>当前范围尚无用量批次。</Empty>
        )}
      </Panel>
    </div>
  );
}
