import { useEffect, useRef, useState } from 'react';
import { api, errorText, newKey } from './api';
import { buildInput, columns, label, records, type Form } from './decision-checks-state';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';

type Row = Record<string, any>;
type StoredResult = { value: Row; basis: string; sample: boolean };
type LedgerRecord = {
  id: string;
  revision: number;
  scope: { platform: string; store_id: string; market: string; warehouse: string; sku: string; synthetic: boolean };
  shipment_ref: string;
  carrier_ref: string;
  tracking_ref: string;
  expected_quantity: number;
  shipped_date: string;
  as_of: string;
  milestones: { type: string; event_date: string; source_ref: string; note?: string }[];
  shipment_events: Record<string, unknown>[];
  claims: Record<string, unknown>[];
  source_ref: string;
  state: string;
  latest_milestone: { type: string; event_date: string; source_ref: string } | null;
  evidence_gaps: string[];
  reconciliation: Row;
  updated_at: number;
  document_sha256: string;
};

const STATE_LABELS: Record<string, string> = {
  awaiting_evidence: '待补履约证据',
  dispatched: '已出库',
  picked_up: '已揽收',
  in_transit: '运输中',
  delivered: '已送达',
  exception: '物流异常',
  returned: '已退回',
};
const GAP_LABELS: Record<string, string> = {
  missing_fulfillment_milestones: '缺出库/揽收/送达等履约里程碑',
  missing_carrier: '缺承运商引用',
  missing_tracking_ref: '缺运单号',
  IDENTICAL_EVENT_ROWS: '有完全相同的收货事件行',
  CLAIMS_EXCEED_VARIANCE: '已索赔超过差异',
};

function textValue(value: unknown) {
  return value === null || value === undefined ? '' : String(value);
}

function csv(rows: Record<string, unknown>[], headers: string[]) {
  const quote = (value: unknown) => {
    const text = textValue(value);
    return /[",\n\r]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
  };
  return [headers.join(','), ...rows.map(row => headers.map(header => quote(row[header])).join(','))].join('\n');
}

function stateTone(state: string) {
  if (['delivered', 'dispatched', 'picked_up', 'in_transit'].includes(state)) return 'success';
  if (['exception', 'returned'].includes(state)) return 'warning';
  return 'gray';
}

function when(value: number) {
  return new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value * 1000));
}

function ShipmentHistory({ latest }: { latest: LedgerRecord }) {
  const [revision, setRevision] = useState(latest.revision - 1);
  const [attempt, setAttempt] = useState(0);
  const [record, setRecord] = useState<LedgerRecord | null>(null);
  const [error, setError] = useState('');
  const pending = !record && !error;

  useEffect(() => {
    let active = true;
    api<LedgerRecord>('commerce_fulfillment_get', {
      record_id: latest.id, revision, synthetic: latest.scope.synthetic,
    }).then(value => {
      if (!active) return;
      if (value.id !== latest.id || value.revision !== revision || value.scope?.synthetic !== latest.scope.synthetic) {
        throw Error('fulfillment_revision_not_found');
      }
      setRecord(value);
    }).catch(failure => {
      if (!active) return;
      setError(failure instanceof Error && failure.message === 'fulfillment_revision_not_found'
        ? '这个修订缺少原保存回执。' : errorText(failure));
    });
    return () => { active = false; };
  }, [latest.id, latest.scope.synthetic, revision, attempt]);

  function read(target: number) {
    if (target < 1 || target >= latest.revision) return;
    setRecord(null);
    setError('');
    setRevision(target);
    setAttempt(value => value + 1);
  }

  return <>
    <p role="status">{pending ? `正在读取修订 ${revision}…` : record
      ? `历史修订 ${revision} · ${STATE_LABELS[record.state] || record.state} · ${when(record.updated_at)}` : `历史修订 ${revision}`}</p>
    <ErrorNotice>{error}</ErrorNotice>
    {record && <>
      <p>应收 {record.expected_quantity} 件 · 待差异 {record.reconciliation.pending_variance} · 核对日期 {record.as_of}</p>
      <p>承运商 {record.carrier_ref || '待补'} · 运单 {record.tracking_ref || '待补'}</p>
      <p>记录来源 {record.source_ref}</p>
      {record.milestones.map((item, index) => <p key={index}>
        {item.event_date} · {STATE_LABELS[item.type] || item.type} · {item.source_ref}{item.note && ` · ${item.note}`}
      </p>)}
      <p>证据 SHA-256 <code>{record.document_sha256}</code></p>
    </>}
    {(latest.revision > 2 || error) && <div className="r-actions">
      {latest.revision > 2 && <>
        <Button aria-disabled={revision <= 1} onClick={() => read(revision - 1)}>上一修订</Button>
        <Button aria-disabled={revision >= latest.revision - 1} onClick={() => read(revision + 1)}>下一修订</Button>
      </>}
      {error && <Button onClick={() => read(revision)}>重新读取</Button>}
    </div>}
  </>;
}

function ShipmentHistoryDisclosure({ record }: { record: LedgerRecord }) {
  const [open, setOpen] = useState(false);
  return <details className="r-fulfillment-history" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>历史修订</summary>
    {open && <ShipmentHistory key={record.revision} latest={record}/>}
  </details>;
}

export function ShipmentLedger({ form, result, stale, synthetic, onLoad }: {
  form: Form;
  result?: StoredResult;
  stale: boolean;
  synthetic: boolean;
  onLoad(form: Form): void;
}) {
  const [items, setItems] = useState<LedgerRecord[]>([]);
  const [editing, setEditing] = useState<{ id: string; revision: number } | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const generation = useRef(0);
  const requestKey = useRef('');

  async function load() {
    const version = ++generation.current;
    setLoading(true);
    setError('');
    try {
      const value = await api<{ items: LedgerRecord[] }>('commerce_fulfillment_list', { scope: { synthetic }, limit: 50 });
      if (!Array.isArray(value.items) || value.items.some(item => item.scope?.synthetic !== synthetic)) {
        throw Error('invalid_fulfillment_list');
      }
      if (version === generation.current) setItems(value.items);
    } catch (failure) {
      if (version === generation.current) setError(errorText(failure));
    } finally {
      if (version === generation.current) setLoading(false);
    }
  }

  useEffect(() => { void load(); return () => { generation.current++; }; }, []);

  function loadRecord(record: LedgerRecord) {
    const next: Form = {
      ...form,
      platform: record.scope.platform,
      store_id: record.scope.store_id,
      market: record.scope.market,
      warehouse: record.scope.warehouse,
      shipment_ref: record.shipment_ref,
      sku: record.scope.sku,
      carrier_ref: record.carrier_ref,
      tracking_ref: record.tracking_ref,
      expected_quantity: String(record.expected_quantity),
      shipped_date: record.shipped_date,
      as_of: record.as_of,
      milestones: csv(record.milestones, ['type', 'event_date', 'source_ref', 'note']),
      events: csv(record.shipment_events, ['event_type', 'quantity', 'event_date', 'source']),
      claims: csv(record.claims, ['claim_ref', 'claimed_quantity', 'state']),
      record_source: record.source_ref,
    };
    setEditing({ id: record.id, revision: record.revision });
    setConfirmed(false);
    setMessage(`已载入 ${record.shipment_ref}；重新检查后可保存新修订。`);
    onLoad(next);
  }

  async function save() {
    if (busy) return;
    if (!result || stale) {
      setError('请先重新检查当前货件差异，再保存履约记录。');
      return;
    }
    setBusy(true);
    setError('');
    setMessage('');
    try {
      if (!form.platform || !form.store_id || !form.market || !form.warehouse) {
        throw Error('fulfillment_scope_required');
      }
      if (!form.record_source?.trim()) {
        throw Error('fulfillment_source_required');
      }
      const reconciliation = buildInput('shipment', form) as Row;
      const data = {
        platform: form.platform,
        store_id: form.store_id.trim(),
        market: form.market.trim().toUpperCase(),
        warehouse: form.warehouse.trim(),
        sku: form.sku.trim(),
        shipment_ref: form.shipment_ref.trim(),
        carrier_ref: form.carrier_ref?.trim() || '',
        tracking_ref: form.tracking_ref?.trim() || '',
        expected_quantity: reconciliation.shipment.expected_quantity,
        shipped_date: reconciliation.shipment.shipped_date,
        as_of: reconciliation.as_of,
        events: reconciliation.events,
        claims: reconciliation.claims,
        milestones: records(form.milestones || '', columns.milestones, '履约里程碑'),
        source_ref: form.record_source.trim(),
        synthetic,
      };
      requestKey.current ||= newKey();
      const saved = await api<LedgerRecord>('commerce_fulfillment_save', {
        data,
        ...(editing ? { record_id: editing.id, expected_revision: editing.revision } : { expected_revision: 0 }),
        confirmed: true,
        idempotency_key: requestKey.current,
      });
      requestKey.current = newKey();
      setEditing({ id: saved.id, revision: saved.revision });
      setConfirmed(false);
      setItems(current => [saved, ...current.filter(item => item.id !== saved.id)]);
      setMessage(`已保存 ${saved.shipment_ref} 修订 ${saved.revision}：${STATE_LABELS[saved.state] || saved.state}。`);
    } catch (failure) {
      const key = failure instanceof Error ? failure.message : '';
      const messages: Record<string, string> = {
        fulfillment_scope_required: '请填写平台、店铺、市场和仓库。',
        fulfillment_source_required: '请填写本次履约证据来源。',
        fulfillment_record_exists: '该货件已有账本记录，请从下方载入后更新。',
        fulfillment_revision_conflict: '这条履约记录已被其它窗口更新，请重新载入。',
        fulfillment_identity_changed: '货件身份已变化，不能用当前记录覆盖另一批货。',
        fulfillment_idempotency_conflict: '本次请求编号已用于另一组内容，请核对原记录。',
        invalid_fulfillment_milestone_type: '里程碑类型只允许 dispatched、picked_up、in_transit、delivered、exception、returned。',
        invalid_fulfillment_milestone_date: '里程碑日期必须在发货日期和核对日期之间。',
      };
      setError(messages[key] || errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  return <Panel title="本地履约账本" action={<Button onClick={() => void load()} disabled={loading}>刷新记录</Button>}>
    <p className="r-decision-intro"><Badge tone={synthetic ? 'warning' : 'gray'}>{synthetic ? '合成资料' : '当前资料'}</Badge> 保存货件、运单、里程碑、收货差异和索赔依据。承运商轨迹、出库、揽收、送达和索赔仍需原始回执。</p>
    <ErrorNotice>{error}</ErrorNotice>
    {message && <p className="r-feedback" role="status">{message}</p>}
    <div className="r-fulfillment-savebar">
      <span>{editing ? `正在更新 ${editing.id.slice(0, 12)} · 修订 ${editing.revision}` : '当前输入将创建一条新履约记录'}</span>
      {editing && <Button onClick={() => { setEditing(null); setMessage('已退出原记录编辑；再次保存将作为新货件身份处理。'); }} disabled={busy}>新建记录</Button>}
    </div>
    <label className="r-fulfillment-confirm"><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} /><span>我已核对当前货件范围、运单、里程碑、收货差异和来源；保存只建立本地记录。</span></label>
    <div className="r-form-actions"><Button primary onClick={() => void save()} disabled={busy || !confirmed}>{busy ? '正在保存…' : editing ? '保存履约修订' : '保存履约记录'}</Button></div>
    {loading && !items.length ? <Empty>正在读取履约账本…</Empty> : items.length ? <ul className="r-fulfillment-records">{items.map(record => <li key={record.id}>
      <div className="r-fulfillment-record-head"><strong>{record.shipment_ref} · {record.scope.sku}</strong><Badge tone={stateTone(record.state)}>{STATE_LABELS[record.state] || record.state}</Badge></div>
      <p>{record.scope.platform} · {record.scope.market} · {record.scope.warehouse} · 修订 {record.revision} · 更新 {when(record.updated_at)} · 应收 {record.expected_quantity} 件</p>
      <p>{record.latest_milestone ? `最近里程碑 ${STATE_LABELS[record.latest_milestone.type] || record.latest_milestone.type} · ${record.latest_milestone.event_date}` : '尚无履约里程碑'} · 差异 {label(record.reconciliation.state)} · 待差异 {record.reconciliation.pending_variance}</p>
      {record.evidence_gaps.length > 0 && <p>待补：{record.evidence_gaps.map(gap => GAP_LABELS[gap] || gap).join('、')}</p>}
      <div className="r-actions"><Button onClick={() => loadRecord(record)}>载入并检查</Button></div>
      {record.revision > 1 && <ShipmentHistoryDisclosure record={record}/>}
    </li>)}</ul> : <Empty>尚无履约账本记录。完成当前货件检查后填写范围、运单和里程碑再保存。</Empty>}
  </Panel>;
}
