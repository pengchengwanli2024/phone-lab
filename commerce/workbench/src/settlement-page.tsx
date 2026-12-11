import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import { adoptionErrorText as errorText } from './adoption-errors';
import { Button, Empty, ErrorNotice, Panel } from './ui';
import { requestKey } from './adoption-types';
import './adoption.css';

const fields = [
  ['entry_id', '流水ID'],
  ['order_id', '订单号'],
  ['line_id', '订单行号'],
  ['category', '费用类型'],
  ['occurred_at', '发生日期'],
  ['amount', '金额'],
  ['currency', '币种'],
  ['document_ref', '账单引用（可选）'],
  ['settlement_ref', '结算期引用（可选）'],
  ['description', '说明（可选）'],
];
const sample =
  'entry_id,order_id,line_id,category,occurred_at,amount,currency,document_ref,description\n' +
  'E1,SYN-1,1,sale,2026-11-03T10:00:00+00:00,25.00,CNY,STMT-1,平台销售\n' +
  'E2,SYN-1,1,commission,2026-11-03T10:00:00+00:00,-2.00,CNY,STMT-1,佣金\n' +
  'E3,SYN-1,1,fulfillment,2026-11-03T10:00:00+00:00,-1.00,CNY,STMT-1,履约\n' +
  'E4,SYN-1,1,purchase,2026-10-28T10:00:00+00:00,-10.00,CNY,INV-4,采购\n' +
  'E5,SYN-1,1,inbound_shipping,2026-10-29T10:00:00+00:00,-2.00,CNY,INV-5,入仓\n' +
  'E6,SYN-1,1,advertising,2026-11-01T10:00:00+00:00,0.00,CNY,AD-1,明确没有消耗\n' +
  'E7,SYN-1,1,payout,2026-11-10T10:00:00+00:00,22.00,CNY,PAY-1,平台打款\n';

interface Scope {
  platform: string;
  store_ref: string;
  market: string;
}

interface SettlementReport {
  id: string;
  version: number;
  saved_at: string;
  basis_sha256: string;
  status: 'RECONCILED' | 'HOLD';
}

interface SettlementBatch {
  id: string;
  sha256: string;
  status: string;
  scope: Scope;
  synthetic: boolean;
  filename: string;
  row_count: number;
  valid_count: number;
  quarantined_count: number;
  accepted_count: number;
  duplicate_count: number;
  preview: Record<string, string>[];
  quarantined: { row: number; code: string }[];
  preview_truncated: boolean;
  report_versions?: SettlementReport[];
}

interface ReconciliationOrder {
  order_id: string;
  line_id: string;
  sku?: string;
  currency?: string;
  expected_gross_sales?: string;
  recorded_sale?: string | null;
  sale_difference?: string | null;
  platform_net?: string | null;
  recorded_subtotal?: string;
  actual_contribution?: string | null;
  missing_categories?: string[];
  status: string;
}

interface CashAllocation {
  currency: string;
  basis: 'period' | 'order_line';
  settlement_ref: string | null;
  order_id: string | null;
  line_id: string | null;
  platform_net: string | null;
  payout_total: string | null;
  variance: string | null;
  platform_entries: { occurred_at: string }[];
  payout_entries: { occurred_at: string }[];
}

interface Reconciliation {
  status: 'RECONCILED' | 'HOLD';
  batch_id: string;
  basis_sha256?: string;
  report?: SettlementReport;
  blockers: string[];
  orders: ReconciliationOrder[];
  unmatched_entries: Record<string, string>[];
  unmatched_truncated: boolean;
  summary_by_currency: {
    currency: string;
    order_lines: number;
    allocated_contribution: string | null;
    unallocated_contribution: string;
    platform_net: string | null;
    payout_total: string | null;
    cash_variance_against_platform_net: string | null;
  }[];
  platform_accruals?: {
    order_id: string;
    line_id: string;
    amount: string;
    currency: string;
    document_ref: string;
    occurred_dates: string[];
  }[];
  cash_allocations?: CashAllocation[];
  unallocated_payouts: Record<string, string>[];
  payout_evidence_count: number;
  notice: string;
}

const batchStates: Record<string, string> = {
  preview: '待确认',
  confirmed: '已确认',
  partial: '部分导入',
  rejected: '未导入',
};
const categories: Record<string, string> = {
  sale: '销售',
  discount: '优惠',
  commission: '平台佣金',
  fulfillment: '履约',
  refund: '退款',
  return: '退货',
  advertising: '广告',
  purchase: '采购',
  inbound_shipping: '入仓运杂',
  payout: '实际回款',
  platform_accrual: '平台应计资料',
  adjustment: '调整',
};
const blockers: Record<string, string> = {
  no_confirmed_order_lines_in_scope: '当前店铺范围内没有已确认订单',
  order_lines_need_evidence: '部分订单行仍缺销售、扣费或成本依据',
  unmatched_settlement_entries: '存在无法匹配到订单行的费用流水',
  unallocated_business_costs: '存在尚未分摊的业务成本',
  missing_payout_evidence: '尚未提供实际回款流水',
  payout_allocation_missing: '部分回款缺少订单行或结算期引用',
  cash_not_fully_matched_to_platform_net: '回款与平台净结算尚未对齐',
};
const reasons: Record<string, string> = {
  settlement_invalid_scope: '店铺范围不完整',
  settlement_invalid_platform: '平台不受支持',
  settlement_invalid_market: '市场代码须为两个大写字母',
  settlement_csv_filename_required: '文件名须以 .csv 结尾',
  settlement_file_limit: 'CSV 文件须小于 512KB',
  settlement_csv_invalid: 'CSV 无法解析，请检查引号和列数',
  settlement_row_limit: 'CSV 最多 2000 行数据',
  settlement_invalid_mapping: '字段映射缺失、重复或与表头不一致',
  settlement_invalid_amount: '金额无效，可填写带负号的最多 8 位小数',
  settlement_invalid_occurred_at: '日期无效，或时间未写明时区',
  settlement_invalid_category: '费用类型不在支持范围内',
  settlement_missing_or_unsupported_currency: '币种缺失或不在支持范围',
  settlement_order_line_pair_required: '订单号和订单行号须同时填写或同时留空',
  settlement_accrual_order_and_document_required: '平台应计须填写订单号、订单行号和账单引用',
  settlement_entry_identity_conflict: '同一流水 ID 对应不同内容',
  settlement_existing_entry_conflict: '与已保存流水冲突，原记录已保留',
  settlement_column_count_mismatch: '该行列数与表头不一致',
  settlement_batch_not_confirmed: '结算批次尚未确认',
  settlement_invalid_settlement_ref: '结算期引用仅用于平台收支和回款，并须填写账单引用',
  settlement_source_changed: '结算资料已变化，请重新预览',
  settlement_idempotency_conflict: '同一请求编号对应不同内容，请重新发起',
};

function evidenceDates(entries: { occurred_at: string }[]) {
  const dates = entries.map((entry) => entry.occurred_at.slice(0, 10)).sort();
  return dates.length > 1 && dates[0] !== dates[dates.length - 1]
    ? dates[0] + ' 至 ' + dates[dates.length - 1]
    : dates[0] || '待补证';
}

export function SettlementPage({
  demo,
  navigate,
}: {
  demo: boolean;
  navigate: (tab: string) => void;
}) {
  const [filename, setFilename] = useState('settlement.csv');
  const [content, setContent] = useState('');
  const [platform, setPlatform] = useState('ozon');
  const [store, setStore] = useState('');
  const [market, setMarket] = useState('RU');
  const [mapping, setMapping] = useState<Record<string, string>>(
    Object.fromEntries(fields.map(([key]) => [key, key === 'settlement_ref' ? '' : key])),
  );
  const [batch, setBatch] = useState<SettlementBatch | null>(null);
  const [history, setHistory] = useState<SettlementBatch[]>([]);
  const [reconciliation, setReconciliation] = useState<Reconciliation | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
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
    setReconciliation(null);
    setChecked(false);
    setNotice('');
  }

  async function load() {
    const request = ++generation.current;
    try {
      const result = await api<{ items: SettlementBatch[] }>(
        'commerce_settlement_list',
        { synthetic: demo },
      );
      if (request === generation.current) setHistory(result.items);
    } catch (failure) {
      if (request === generation.current) setError(errorText(failure));
    }
  }

  useEffect(() => {
    invalidateFileRead();
    setBusy(false);
    setError('');
    setBatch(null);
    setReconciliation(null);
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
      const result = await api<SettlementBatch>('commerce_settlement_get', {
        batch_id: id,
      });
      if (request !== generation.current) return;
      setBatch(result);
      setHistory((previous) => [
        result,
        ...previous.filter((item) => item.id !== result.id),
      ]);
      setChecked(false);
      setReconciliation(null);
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
      scope: { platform, store_ref: store, market },
      synthetic: demo,
      field_mapping: Object.fromEntries(
        Object.entries(mapping).filter(([, value]) => value.trim()),
      ),
    };
    try {
      const result = await api<SettlementBatch>('commerce_settlement_preview', {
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
        setReconciliation(null);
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
      const result = await api<SettlementBatch>('commerce_settlement_confirm', {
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
      }
    } catch (failure) {
      if (request === generation.current) setError(errorText(failure));
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  async function reconcile(report?: SettlementReport) {
    if (!batch || batch.status === 'preview' || busy) return;
    const request = ++generation.current;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const result = await api<Reconciliation>(
        'commerce_settlement_reconcile',
        { batch_id: batch.id, ...(report ? { report_id: report.id } : {}) },
      );
      if (request === generation.current) setReconciliation({ ...result, report });
    } catch (failure) {
      if (request === generation.current) setError(errorText(failure));
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  async function saveReport() {
    if (!batch || !reconciliation?.basis_sha256 || reconciliation.report || busy) return;
    const body = { batch_id: batch.id, expected_basis_sha256: reconciliation.basis_sha256 };
    const request = ++generation.current;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const result = await api<SettlementReport>('commerce_settlement_report_save', {
        ...body, idempotency_key: requestKey(keys.current, 'report-save', body),
      });
      if (request !== generation.current) return;
      const versions = [result, ...((batch.report_versions || []).filter((item) => item.id !== result.id))];
      setBatch({ ...batch, report_versions: versions.sort((a, b) => b.version - a.version) });
      setNotice(`对账版本 ${result.version} 已保存。`);
    } catch (failure) {
      if (request === generation.current) setError(errorText(failure));
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  async function exportStatement() {
    if (!batch || !reconciliation || batch.status === 'preview' || busy) return;
    const request = ++generation.current;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const result = await api<{filename: string; content: string}>(
        'commerce_settlement_export',
        {
          batch_id: batch.id,
          ...(reconciliation.report ? { report_id: reconciliation.report.id } : {}),
          ...(reconciliation.basis_sha256 ? { expected_basis_sha256: reconciliation.basis_sha256 } : {}),
        },
      );
      if (request !== generation.current) return;
      const url = URL.createObjectURL(new Blob([result.content], {type: 'application/json;charset=utf-8'}));
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = result.filename;
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice('订单对账单已导出；文件只含本机对账结果，不证明平台回款到账。');
    } catch (failure) {
      if (request === generation.current) setError(errorText(failure));
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  const savedVersion = batch?.report_versions?.find((item) => item.basis_sha256 === reconciliation?.basis_sha256);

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
      className="r-page r-settlement"
      data-ai-page="finance"
      data-ai-context={JSON.stringify({
        source: 'local',
        filters: {platform, store_id: store, market},
        external_execution_allowed: false,
        currency_conversion: false,
      })}
    >
      <div className="r-page-heading">
        <div>
          <h1>财务对账</h1>
          <p>把订单行、平台扣费、采购成本与实际回款放到同一店铺范围。缺失、未匹配和未知都会保留。</p>
        </div>
        <Button onClick={() => navigate('order-imports')}>订单导入</Button>
      </div>
      <p className="adoption-notice">
        {demo ? '合成验证范围' : '本机资料范围'} · CSV 导入不代表平台账单同步。
        金额按原始正负号入账，系统不换算币种，也不推定回款。
      </p>
      <ErrorNotice>{error}</ErrorNotice>
      {notice&&<p className="adoption-notice" role="status">{notice}</p>}
      <Panel title="导入结算资料">
        <form
          className="adoption-form"
          aria-labelledby="settlement-import-title"
          onSubmit={(event) => {
            event.preventDefault();
            void preview();
          }}
        >
          <h2 id="settlement-import-title" className="sr-only">
            导入结算资料
          </h2>
          <fieldset disabled={busy} className="adoption-form">
            <legend className="sr-only">结算范围与 CSV</legend>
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
              <label className="ui-field">
                平台
                <select
                  name="platform"
                  value={platform}
                  onChange={(event) => {
                    changed();
                    setPlatform(event.target.value);
                  }}
                >
                  {['ozon', 'tiktok', 'amazon', 'mercado', 'temu', 'local'].map(
                    (value) => (
                      <option key={value}>{value}</option>
                    ),
                  )}
                </select>
              </label>
              <label className="ui-field">
                店铺引用
                <input
                  name="store_ref"
                  value={store}
                  maxLength={100}
                  placeholder="与订单导入相同"
                  onChange={(event) => {
                    changed();
                    setStore(event.target.value);
                  }}
                />
              </label>
              <label className="ui-field">
                市场代码
                <input
                  name="market"
                  value={market}
                  maxLength={2}
                  pattern="[A-Z]{2}"
                  onChange={(event) => {
                    changed();
                    setMarket(event.target.value.toUpperCase());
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
                onChange={(event) => {
                  changed();
                  setContent(event.target.value);
                }}
                spellCheck={false}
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
              费用类型：{Object.values(categories).join('、')}。支出使用负数，明确零成本也要保留一行。
              按账期打款时，在对应平台收支与回款行填写相同的结算期引用，分别保留原账单引用和发生日期。
              逐单打款可填写对应订单行。平台应计填 <code>platform_accrual</code>，并填写原订单行及账单引用。
            </p>
            <div className="adoption-actions">
              <Button
                primary
                type="submit"
                disabled={readingFile || !content || !store}
              >
                {readingFile ? '正在读取 CSV…' : '预览结算资料'}
              </Button>
              <Button
                type="button"
                onClick={() => {
                  changed();
                  setContent(sample);
                  setFilename('synthetic-settlement.csv');
                  setStore('synthetic-store');
                }}
              >
                填入合成示例
              </Button>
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
            aria-label="结算流水预览"
            tabIndex={0}
          >
            <table className="data-table">
              <caption className="sr-only">结算流水预览</caption>
              <thead>
                <tr>
                  <th scope="col">流水</th>
                  <th scope="col">订单行</th>
                  <th scope="col">类型</th>
                  <th scope="col">发生时间</th>
                  <th scope="col">金额</th>
                  <th scope="col">币种</th>
                  <th scope="col">引用</th>
                </tr>
              </thead>
              <tbody>
                {batch.preview.map((row, index) => (
                  <tr key={row.entry_id || index}>
                    <th scope="row">{row.entry_id}</th>
                    <td>
                      {row.order_id
                        ? `${row.order_id} / ${row.line_id}`
                        : '批次级'}
                    </td>
                    <td>{categories[row.category] || row.category}</td>
                    <td>{row.occurred_at}</td>
                    <td>
                      {row.amount} {row.currency}
                    </td>
                    <td>{row.currency}</td>
                    <td>{row.document_ref || '未提供'}</td>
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
                我已核对店铺范围、金额正负号、币种、隔离行与账单引用，确认保存其中的有效流水。
              </label>
              <div className="adoption-actions">
                <Button primary disabled={busy || !checked} onClick={() => void confirm()}>
                  确认本机导入
                </Button>
              </div>
            </>
          )}
          {batch.status !== 'preview' && (
            <div className="adoption-actions">
              <Button primary disabled={busy} onClick={() => void reconcile()}>
                {busy ? '正在核对…' : '运行对账'}
              </Button>
            </div>
          )}
          {!!batch.report_versions?.length && (
            <div role="region" aria-label="已保存的对账版本">
              <ul className="adoption-list">
                {batch.report_versions.map((item) => (
                  <li key={item.id}>
                    <Button disabled={busy} aria-current={reconciliation?.report?.id === item.id ? 'true' : undefined}
                      onClick={() => void reconcile(item)}>
                      查看版本 {item.version}
                    </Button>
                    <span>{item.status} · <time dateTime={item.saved_at}>{new Date(item.saved_at).toLocaleString('zh-CN')}</time></span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </Panel>
      )}
      {reconciliation && (
        <Panel
          title={reconciliation.report
            ? `对账历史版本 ${reconciliation.report.version} · ${reconciliation.status}`
            : `对账结果 · ${reconciliation.status}`}
          action={
            <Button disabled={busy} onClick={() => void exportStatement()}>
              {reconciliation.report ? '导出历史对账单' : '导出订单对账单'}
            </Button>
          }
        >
          <p role="status">
            {reconciliation.report ? '以下结果和证据来自保存版本时的账本。'
              : reconciliation.status === 'RECONCILED'
              ? '订单、成本与回款在当前已导入资料内已对齐。'
              : '当前资料仍不能证明完整利润与回款，以下缺口需要继续核对。'}
          </p>
          {!reconciliation.report && reconciliation.basis_sha256 && batch
            && (batch.status === 'confirmed' || batch.status === 'partial') && (
              <div className="adoption-actions">
                <Button disabled={busy || !!savedVersion} onClick={() => void saveReport()}>
                  {savedVersion ? `已保存为版本 ${savedVersion.version}` : '保存对账版本'}
                </Button>
              </div>
          )}
          {reconciliation.blockers.length > 0 && (
            <ul className="adoption-notice">
              {reconciliation.blockers.map((code) => (
                <li key={code}>{blockers[code] || code}</li>
              ))}
            </ul>
          )}
          {reconciliation.summary_by_currency.length > 0 && (
            <div
              className="r-table-wrap"
              role="region"
              aria-label="按币种汇总"
              tabIndex={0}
            >
              <table className="data-table">
                <caption className="sr-only">按币种汇总</caption>
                <thead>
                  <tr>
                    <th scope="col">币种</th>
                    <th scope="col">订单行</th>
                    <th scope="col">已对齐订单贡献</th>
                    <th scope="col">未分摊成本</th>
                    <th scope="col">已记录平台净额</th>
                    <th scope="col">回款凭据金额</th>
                    <th scope="col">回款差额</th>
                  </tr>
                </thead>
                <tbody>
                  {reconciliation.summary_by_currency.map((item) => (
                    <tr key={item.currency}>
                      <th scope="row">{item.currency}</th>
                      <td>{item.order_lines}</td>
                      <td>{item.allocated_contribution ?? '待补证'}</td>
                      <td>{item.unallocated_contribution}</td>
                      <td>{item.platform_net ?? '待补证'}</td>
                      <td>{item.payout_total ?? '待补证'}</td>
                      <td>{item.cash_variance_against_platform_net ?? '待对齐'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {!!reconciliation.cash_allocations?.length && (
            <div className="r-table-wrap" role="region" aria-label="回款对齐依据" tabIndex={0}>
              <table className="data-table">
                <caption className="sr-only">回款对齐依据</caption>
                <thead>
                  <tr>
                    <th scope="col">结算期或订单行</th>
                    <th scope="col">币种</th>
                    <th scope="col">平台流水日期</th>
                    <th scope="col">回款日期</th>
                    <th scope="col">平台净额</th>
                    <th scope="col">回款金额</th>
                    <th scope="col">差额</th>
                  </tr>
                </thead>
                <tbody>
                  {reconciliation.cash_allocations.map((item) => (
                    <tr key={JSON.stringify([item.currency, item.basis, item.settlement_ref, item.order_id, item.line_id])}>
                      <th scope="row">{item.settlement_ref || item.order_id + ' / ' + item.line_id}</th>
                      <td>{item.currency}</td>
                      <td>{evidenceDates(item.platform_entries)}</td>
                      <td>{evidenceDates(item.payout_entries)}</td>
                      <td>{item.platform_net ?? '待补证'}</td>
                      <td>{item.payout_total ?? '待补证'}</td>
                      <td>{item.variance ?? '待对齐'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {reconciliation.unallocated_payouts.length > 0 && (
            <details className="r-settlement-mapping">
              <summary>待关联回款</summary>
              <ul>
                {reconciliation.unallocated_payouts.map((item) => (
                  <li key={item.entry_id}>
                    {item.entry_id} · {item.occurred_at.slice(0, 10)} · {item.amount} {item.currency}
                    {item.document_ref && ' · ' + item.document_ref}
                  </li>
                ))}
              </ul>
            </details>
          )}
          <div
            className="r-table-wrap"
            role="region"
            aria-label="订单行对账结果"
            tabIndex={0}
          >
            <table className="data-table">
              <caption className="sr-only">订单行对账结果</caption>
              <thead>
                <tr>
                  <th scope="col">订单行</th>
                  <th scope="col">SKU</th>
                  <th scope="col">订单应收销售额</th>
                  <th scope="col">记录销售额</th>
                  <th scope="col">平台流水净额</th>
                  <th scope="col">已记录收支小计</th>
                  <th scope="col">实际贡献</th>
                  <th scope="col">状态</th>
                </tr>
              </thead>
              <tbody>
                {reconciliation.orders.map((order) => (
                  <tr key={order.order_id + ':' + order.line_id}>
                    <th scope="row">
                      {order.order_id} / {order.line_id}
                    </th>
                    <td>{order.sku || '—'}</td>
                    <td>
                      {order.expected_gross_sales || '—'} {order.currency || ''}
                    </td>
                    <td>{order.recorded_sale || '—'}</td>
                    <td>{order.platform_net ?? '—'}</td>
                    <td>{order.recorded_subtotal ?? '—'}</td>
                    <td>{order.actual_contribution ?? '待补证'}</td>
                    <td>
                      {order.status === 'reconciled' ? '已对齐' : '待补证'}
                      {order.missing_categories?.length
                        ? '：缺 ' +
                          order.missing_categories
                            .map((code) => categories[code] || code)
                            .join('、')
                        : ''}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!!reconciliation.platform_accruals?.length && (
            <details open>
              <summary>平台应计资料</summary>
              <p className="adoption-notice">按原账单和币种列出，可与回款凭据分别核对。</p>
              <ul className="adoption-notice">
                {reconciliation.platform_accruals.map((report) => (
                  <li key={JSON.stringify([report.order_id, report.line_id, report.currency, report.document_ref])}>
                    {report.order_id} / {report.line_id} · {report.amount} {report.currency} ·{' '}
                    {report.occurred_dates.join('、')} · {report.document_ref}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {reconciliation.unmatched_entries.length > 0 && (
            <details open>
              <summary>无法匹配订单行的流水</summary>
              <ul>
                {reconciliation.unmatched_entries.map((entry) => (
                  <li key={entry.entry_id}>
                    {entry.entry_id} · {entry.order_id || '无订单'} /{' '}
                    {entry.line_id || '无行号'} ·{' '}
                    {categories[entry.category] || entry.category} · {entry.amount}{' '}
                    {entry.currency}
                  </li>
                ))}
              </ul>
            </details>
          )}
          <p className="adoption-notice">{reconciliation.notice}</p>
        </Panel>
      )}
      <Panel
        title="结算批次"
        action={
          <Button disabled={busy} onClick={() => void load()}>
            刷新
          </Button>
        }
      >
        {history.length ? (
          <ul className="adoption-list">
            {history.map((item) => (
              <li key={item.id}>
                <Button disabled={busy} onClick={() => void show(item.id)}>
                  {item.filename} · {batchStates[item.status] || item.status} ·{' '}
                  {item.scope.store_ref}
                </Button>
              </li>
            ))}
          </ul>
        ) : (
          <Empty>当前范围尚无结算批次。</Empty>
        )}
      </Panel>
    </div>
  );
}
