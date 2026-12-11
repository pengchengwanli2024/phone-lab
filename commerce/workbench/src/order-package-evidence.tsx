import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorText, newKey } from './api';
import { Button, ErrorNotice } from './ui';

type Shipment = {
  id: string;
  revision: number;
  document_sha256: string;
  shipment_ref: string;
  warehouse: string;
  carrier_ref: string;
  tracking_ref: string;
  source_ref: string;
  state: string;
  as_of: string;
  latest_milestone: { type: string; event_date: string; source_ref: string } | null;
};

type Binding = { binding_revision: number; shipment: Shipment; sha256: string };
type PackageEvidence = {
  package_ref: string;
  latest: Binding | null;
  receipt_status: 'current' | 'new_revision' | 'unavailable' | 'missing';
  history: Binding[];
  candidates: Shipment[];
  candidates_truncated: boolean;
};

const states: Record<string, string> = {
  awaiting_evidence: '待补履约证据', dispatched: '已出库', picked_up: '已揽收',
  in_transit: '运输中', delivered: '已送达', exception: '物流异常', returned: '已退回',
};
const errors: Record<string, string> = {
  unknown_tool: '当前服务还不支持关联货件凭据。',
  order_package_plan_changed: '履约计划已变化，请重新打开。',
  order_package_binding_changed: '包裹关联已变化，请重新读取凭据。',
  order_package_shipment_changed: '货件修订已更新，请重新读取后确认。',
  order_package_shipment_scope_mismatch: '货件的店铺、SKU、件数或资料范围与包裹不符。',
  order_package_shipment_already_linked: '这条货件凭据已关联其它包裹。',
  order_package_shipment_already_current: '这版货件凭据已经关联。',
};

function failureText(failure: unknown) {
  return errors[failure instanceof Error ? failure.message : ''] || errorText(failure);
}

function ShipmentFacts({ shipment }: { shipment: Shipment }) {
  return <div className="r-of-shipment-facts">
    <p>{shipment.shipment_ref} · 货件修订 {shipment.revision} · {states[shipment.state] || shipment.state} · {shipment.as_of}</p>
    <p>{shipment.warehouse} · {shipment.carrier_ref || '待补承运商'} · {shipment.tracking_ref || '待补运单'}</p>
    <p>凭据来源 {shipment.source_ref}</p>
    {shipment.latest_milestone && <p>{shipment.latest_milestone.event_date} · {shipment.latest_milestone.source_ref}</p>}
    <p>证据 SHA-256 <code>{shipment.document_sha256}</code></p>
  </div>;
}

export function OrderPackageEvidence({ planId, planSha256, packageRef, demo }: {
  planId: string;
  planSha256: string;
  packageRef: string;
  demo: boolean;
}) {
  const [activated, setActivated] = useState(false);
  const [snapshot, setSnapshot] = useState<PackageEvidence | null>(null);
  const [lookup, setLookup] = useState({ reference: '', request: 0 });
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState('');
  const [failure, setFailure] = useState('');
  const activeSave = useRef(false);
  const requestKey = useRef('');

  const current = snapshot?.latest;
  const selectable = snapshot?.candidates.filter(item => (
    item.id !== current?.shipment.id || item.revision !== current.shipment.revision
  )) || [];
  const candidate = selectable.find(item => item.id === selected);
  const pending = activated && !snapshot && !failure;

  useEffect(() => {
    if (!activated) return;
    let active = true;
    api<{plan_sha256: string; items: PackageEvidence[]}>('commerce_order_fulfillment_evidence', {
      plan_id: planId, demo, package_ref: packageRef,
      ...(lookup.reference ? {shipment_ref: lookup.reference} : {}),
    }).then(response => {
      if (!active) return;
      if (response.plan_sha256 !== planSha256 || response.items?.length !== 1 || response.items[0].package_ref !== packageRef) {
        throw Error('order_package_plan_changed');
      }
      setSnapshot(response.items[0]);
    }).catch(error => { if (active) setFailure(failureText(error)); });
    return () => { active = false; };
  }, [activated, demo, lookup, packageRef, planId, planSha256]);

  function refresh(reference: string) {
    setSnapshot(null);
    setSelected('');
    setConfirmed(false);
    setFailure('');
    requestKey.current = '';
    setLookup(last => ({reference, request: last.request + 1}));
  }

  async function attach(event: FormEvent) {
    event.preventDefault();
    if (!candidate || !confirmed || activeSave.current) return;
    activeSave.current = true;
    setSaving(true);
    setNotice('');
    setFailure('');
    requestKey.current ||= newKey();
    try {
      const saved = await api<Binding>('commerce_order_fulfillment_attach', {
        plan_id: planId, demo, expected_plan_sha256: planSha256, package_ref: packageRef,
        shipment_id: candidate.id, shipment_revision: candidate.revision,
        expected_shipment_sha256: candidate.document_sha256,
        expected_binding_revision: current?.binding_revision ?? 0, confirmed: true, idempotency_key: requestKey.current,
      });
      setNotice(`已保存包裹凭据 · 关联修订 ${saved.binding_revision}`);
      refresh(lookup.reference);
    } catch (error) {
      setFailure(failureText(error));
    } finally {
      activeSave.current = false;
      setSaving(false);
    }
  }

  return <details className="r-of-package-evidence" onToggle={event => { if (event.currentTarget.open) setActivated(true); }}>
    <summary>货件凭据{current ? ` · ${states[current.shipment.state] || current.shipment.state}` : ''}</summary>
    {activated && <>
      <p role="status" className={pending ? undefined : 'sr-only'}>{pending ? '正在读取包裹凭据…' : notice}</p>
      <ErrorNotice>{failure}</ErrorNotice>
      {current && <>
        <p><strong>已关联修订 {current.binding_revision}</strong></p>
        <ShipmentFacts shipment={current.shipment}/>
        {snapshot.receipt_status === 'new_revision' && <p>货件有新修订。重新确认后可更新本包裹的关联。</p>}
        {snapshot.receipt_status === 'unavailable' && <ErrorNotice>账本无法核验本次关联的原凭据。</ErrorNotice>}
      </>}
      {snapshot && snapshot.history.length > 1 && <details className="r-of-history">
        <summary>原关联修订</summary>
        {snapshot.history.slice(1).map(link => <div key={link.binding_revision} className="r-of-shipment-facts">
          <p><strong>关联修订 {link.binding_revision}</strong></p>
          <ShipmentFacts shipment={link.shipment}/>
        </div>)}
      </details>}
      <form aria-label="查询货件凭据" onSubmit={event => { event.preventDefault(); setNotice(''); refresh(search.trim()); }}>
        <label className="ui-field">按货件编号查找<input value={search} maxLength={200} onChange={event => setSearch(event.target.value)}/></label>
        <Button type="submit" disabled={saving || pending}>查询或刷新</Button>
      </form>
      {snapshot?.candidates_truncated && <p>仅显示最近候选，可按货件编号定位。</p>}
      {snapshot && !snapshot.candidates.length && <p>未找到同范围、SKU 和件数的货件。可在「经营决策检查 → 货件差异」登记后返回刷新。</p>}
      {snapshot && snapshot.candidates.length > 0 && selectable.length === 0 && <p>暂无可关联的新修订。</p>}
      {selectable.length > 0 && <form aria-label="关联货件凭据" onSubmit={attach}>
        <label className="ui-field">选择货件凭据<select value={selected} required disabled={saving} onChange={event => {
          setSelected(event.target.value);
          setConfirmed(false);
          requestKey.current = '';
        }}>
          <option value="" disabled>请选择货件修订</option>
          {selectable.map(item => <option key={item.id} value={item.id}>
            {item.shipment_ref} · 修订 {item.revision} · {states[item.state] || item.state}
          </option>)}
        </select></label>
        {candidate && <>
          <ShipmentFacts shipment={candidate}/>
          <label className="r-of-confirm"><input type="checkbox" checked={confirmed} disabled={saving}
            onChange={event => setConfirmed(event.target.checked)}/>我确认此货件修订属于当前包裹</label>
        </>}
        <Button primary type="submit" disabled={saving || !candidate || !confirmed}>{saving ? '正在保存…' : '保存凭据关联'}</Button>
      </form>}
    </>}
  </details>;
}
