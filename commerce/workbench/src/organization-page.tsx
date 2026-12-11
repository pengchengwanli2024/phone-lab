import { useEffect, useRef, useState } from 'react';
import { api, errorText, newKey } from './api';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';

interface OrgCase {
  id: string; currency?: string | null;
  scope: { origin?: string; label?: string; platform: string; market: string; sku: string; inventory_type?: string; product_id?: string; row_key?: string };
}
interface OrgStage {
  id: string; name: string; role: string; status: string; passed: number; total: number;
  gaps: { reason: string; owner: string; verify: string }[];
}
interface OrgBoard {
  case?: OrgCase | null; cases: OrgCase[]; passed: number; total: number; notice?: string;
  changes: { stage: string; before: string; after: string }[];
  roles: { id: string; name: string; mission: string; skill_pod: { tools: string[] } }[];
  stages: OrgStage[];
}
interface ExchangeStatus {
  context?: Record<string, unknown>;
  receipts: { kind: string; status: string; context_current?: boolean; artifact_current?: boolean; code?: string }[];
}
interface CreativeProject { id: string; assets: { id: string; kind: string; display_name?: string }[]; }

const GATE_TEXT: Record<string, string> = { PASS: '检查通过', FAIL: '实测不符', BLOCKED: '依赖或能力阻断', HOLD: '资料待补或待核实' };
const RECEIPT_TEXT: Record<string, string> = { saved: '已保存', held: '待处理', pending: '待恢复' };

function saveJson(content: unknown, name: string) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(content, null, 2)], { type: 'application/json;charset=utf-8' }));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function caseLabel(c: OrgCase) {
  return c.scope.origin === 'research_candidate_not_inventory'
    ? `${c.scope.label || c.scope.sku} · 调研候选 · 尚未绑定店铺商品`
    : `${c.scope.sku} · ${c.scope.inventory_type || '库存'} · 产品 ${c.scope.product_id || '未知'}`;
}

export function OrganizationPage({
  active = true,
  requestedCaseId = '',
  navigate,
}: {
  active?: boolean;
  requestedCaseId?: string;
  navigate: (tab: string, id?: string) => void;
}) {
  const [board, setBoard] = useState<OrgBoard | null>(null);
  const [exchange, setExchange] = useState<ExchangeStatus | null>(null);
  const [caseId, setCaseId] = useState('');
  const [currency, setCurrency] = useState('');
  const [kind, setKind] = useState<'supply' | 'economics' | 'research'>('supply');
  const [projectId, setProjectId] = useState('');
  const [project, setProject] = useState<CreativeProject | null>(null);
  const [selectedAssets, setSelectedAssets] = useState<string[]>([]);
  const [scopeReviewed, setScopeReviewed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const fileRef = useRef<HTMLInputElement>(null);
  const loadRev = useRef(0);
  const caseRef = useRef(''); caseRef.current = caseId;
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);

  async function load(targetCase?: string) {
    const id = targetCase !== undefined ? targetCase : caseRef.current;
    const rev = ++loadRev.current;
    setBusy(true); setError('');
    try {
      const nextBoard = await api<OrgBoard>('commerce_organization_board', id ? { case_id: id } : {});
      const resolvedId = nextBoard.case?.id || '';
      const nextEx = await api<ExchangeStatus>('commerce_organization_exchange_status', resolvedId ? { case_id: resolvedId } : {});
      if (!live.current || rev !== loadRev.current) return;
      setBoard(nextBoard); setExchange(nextEx);
      caseRef.current = resolvedId; setCaseId(resolvedId);
      setCurrency(nextBoard.case?.currency || '');
    } catch (e) { if (live.current && rev === loadRev.current) setError(errorText(e)); }
    finally { if (live.current && rev === loadRev.current) setBusy(false); }
  }

  useEffect(() => { if (active) void load(); }, [active]);
  useEffect(() => {
    if (active && requestedCaseId && /^[a-zA-Z0-9_-]{1,160}$/.test(requestedCaseId)) {
      setProject(null); setProjectId(''); setSelectedAssets([]); setScopeReviewed(false);
      void load(requestedCaseId);
    }
  }, [active, requestedCaseId]);

  async function act(fn: () => Promise<void>, reloadAfter = true) {
    if (busy) return;
    setBusy(true); setError(''); setNotice('');
    try { await fn(); if (reloadAfter && live.current) await load(); }
    catch (e) { if (live.current) setError(errorText(e)); }
    finally { if (live.current) setBusy(false); }
  }

  async function importRecordFile(file?: File) {
    if (!file || !caseId) return;
    const captured = caseId;
    await act(async () => {
      if (file.size > 120000) throw Error('请分批导入，文件最大 120 KB');
      const data = JSON.parse(await file.text()) as { case_id?: string; kind?: string; payload?: unknown };
      if (data.case_id !== captured) throw Error('文件所属工作项与当前选择不一致');
      await api('commerce_organization_record', { case_id: captured, kind: data.kind, payload: data.payload, idempotency_key: newKey() });
      if (live.current) setNotice('已保存资料，正在重新检查门禁。');
    });
  }

  async function downloadTemplate() {
    const c = board?.case; if (!c) return;
    await act(async () => {
      let payload: Record<string, unknown>;
      if (kind === 'research') {
        const spec = await api<{ record: Record<string, unknown> }>('commerce_collection_template', { platform: c.scope.platform });
        payload = { sku: c.scope.sku, row_key: c.scope.row_key, record: { ...spec.record, market: c.scope.market } };
      } else if (kind === 'economics') {
        payload = { currency: c.currency, price: null, purchase_cost: null, domestic_shipping: null, packaging: null, fulfillment_cost: null, electronic_fee: null, commission_rate: null, payment_rate: null, return_rate: null, ad_rate: null };
      } else {
        payload = { currency: c.currency, purchase_cost: null, lead_time_days: null, supplier: '', source_ref: '' };
      }
      saveJson({ case_id: c.id, kind, scope: c.scope, payload }, `organization-${kind}-template.json`);
    }, false);
  }

  const c = board?.case;
  const imageAssets = (project?.assets || []).filter(a => ['product_image', 'generated_image'].includes(a.kind));

  return (
    <div className="r-page" data-ai-page="organization" data-ai-context={JSON.stringify(c ? { entity: { kind: 'case', id: c.id } } : {})}>
      <div className="r-page-heading">
        <div>
          <h1>岗位交接</h1>
          <p>按商品工作项复核各岗位资料缺项、产物交接回执与门禁状态；没有岗位拥有自动批准权。</p>
        </div>
        <div className="r-actions">
          <Button disabled={busy} onClick={() => void load()}>重新检查</Button>
          <Button disabled={busy} onClick={() => void act(async () => { await api('commerce_organization_exchange_sync', caseId ? { case_id: caseId } : {}); setNotice('已同步已有产物，不重新提交模型任务。'); })}>同步已完成产物</Button>
          <Button disabled={busy} onClick={() => void act(async () => { await api('commerce_organization_import_inventory'); setNotice('已从现有库存建立本地工作项。'); })}>从库存建立工作项</Button>
        </div>
      </div>

      <ErrorNotice>{error}</ErrorNotice>
      {notice && <div className="alert" role="status">{notice}</div>}

      <Panel title="工作项与检查" action={board ? <Badge tone={board.passed === board.total ? 'success' : 'warning'}>{board.passed}/{board.total} 项通过</Badge> : undefined}>
        {!board ? <Empty>正在读取本项目契约与证据…</Empty> : (
          <div className="adoption-form">
            <div className="adoption-grid">
              <label className="ui-field">当前工作项
                <select id="org-case" value={caseId} disabled={busy} onChange={e => { setProject(null); setProjectId(''); setSelectedAssets([]); setScopeReviewed(false); void load(e.target.value); }}>
                  <option value="">项目体检（尚未选择工作项）</option>
                  {board.cases.map(item => <option key={item.id} value={item.id}>{caseLabel(item)}</option>)}
                </select>
              </label>
              {c && (
                <label className="ui-field">工作项金额币种（不换算）
                  <input id="org-currency" maxLength={3} value={currency} placeholder="例如 CNY 或 RUB" disabled={busy} onChange={e => setCurrency(e.target.value.toUpperCase())} />
                </label>
              )}
            </div>
            {c && (
              <div className="adoption-actions">
                <Button disabled={busy} onClick={() => void act(async () => { await api('commerce_organization_currency', { case_id: c.id, currency: currency.trim().toUpperCase() }); })}>保存明确币种</Button>
                <Button disabled={busy} onClick={() => void act(async () => { await api('commerce_organization_capture', { case_id: c.id }); setNotice('已保存私有体检快照。'); })}>保存体检快照</Button>
                <Button disabled={busy} onClick={() => saveJson(board, 'organization-board.json')}>导出当前看板</Button>
                <Button onClick={() => navigate('operations', c.id)}>前往成本测算</Button>
              </div>
            )}
            {board.changes?.length > 0 && <p>与上轮相比：{board.changes.map(v => `${v.stage} ${GATE_TEXT[v.before] || v.before} → ${GATE_TEXT[v.after] || v.after}`).join('；')}</p>}
            <details>
              <summary>岗位职责与调用契约（{board.roles.length}）</summary>
              {board.notice && <p className="adoption-notice">{board.notice}</p>}
              {board.roles.map(r => (
                <p key={r.id}><strong>{r.name} · {r.id}</strong><br />{r.mission}<br /><small className="adoption-scope">{r.skill_pod.tools.join(' / ')}</small></p>
              ))}
            </details>
          </div>
        )}
      </Panel>

      <Panel title="产物交接回执">
        {exchange?.receipts?.length ? (
          <div className="r-table-wrap">
            <table className="data-table">
              <thead><tr><th scope="col">产物</th><th scope="col">状态</th><th scope="col">当前绑定</th><th scope="col">回执</th></tr></thead>
              <tbody>
                {exchange.receipts.map((r, i) => (
                  <tr key={i}>
                    <td>{r.kind}</td>
                    <td>{RECEIPT_TEXT[r.status] || r.status}</td>
                    <td>{r.context_current === false ? '范围变化，需重新绑定' : r.artifact_current ? '当前产物' : '历史版本'}</td>
                    <td>{r.code || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <Empty>尚无产物交接回执。</Empty>}
      </Panel>

      {c && (
        <Panel title="补齐资料与创意图片交付">
          <div className="adoption-form">
            <div className="adoption-grid">
              <label className="ui-field">资料类型
                <select id="org-kind" value={kind} onChange={e => setKind(e.target.value as 'supply' | 'economics' | 'research')}>
                  <option value="supply">供应链成本与交期</option>
                  <option value="economics">经济测算输入</option>
                  <option value="research">采集原文与中文校对</option>
                </select>
              </label>
              <div className="adoption-actions">
                <Button disabled={busy} onClick={() => void downloadTemplate()}>下载当前工作项模板</Button>
                <Button disabled={busy} onClick={() => fileRef.current?.click()}>导入已补齐 JSON</Button>
                <input ref={fileRef} id="org-record-file" type="file" accept=".json,application/json" hidden aria-label="导入已补齐 JSON" onChange={e => { void importRecordFile(e.target.files?.[0]); e.target.value = ''; }} />
              </div>
              <label className="ui-field">创意项目 ID
                <input id="org-project-id" value={projectId} disabled={busy} placeholder="从创意工作室复制项目 ID" onChange={e => setProjectId(e.target.value)} />
              </label>
              <div className="adoption-actions">
                <Button disabled={busy || !projectId.trim()} onClick={() => void act(async () => { const p = await api<CreativeProject>('commerce_creative_get', { project_id: projectId.trim() }); if (live.current) { setProject(p); setSelectedAssets([]); setScopeReviewed(false); } }, false)}>读取该项目图片</Button>
              </div>
            </div>
            {imageAssets.length > 0 && (
              <div className="adoption-form">
                {imageAssets.map(a => (
                  <label key={a.id} className="adoption-check">
                    <input type="checkbox" checked={selectedAssets.includes(a.id)} onChange={e => setSelectedAssets(prev => e.target.checked ? [...prev, a.id] : prev.filter(x => x !== a.id))} />
                    {a.display_name || a.id} · {a.kind}
                  </label>
                ))}
                <label className="adoption-check">
                  <input id="org-scope-confirm" type="checkbox" checked={scopeReviewed} onChange={e => setScopeReviewed(e.target.checked)} />
                  我已核对所选素材与当前工作项的 SKU、变体对应关系
                </label>
                <div className="adoption-actions">
                  <Button primary disabled={busy || !selectedAssets.length} onClick={() => void act(async () => {
                    if (!scopeReviewed) throw Error('请先核对图片与当前工作项 SKU、变体的对应关系');
                    await api('commerce_organization_deliver', { case_id: c.id, project_id: projectId.trim(), asset_ids: selectedAssets, idempotency_key: newKey() });
                    setNotice('图片与清单已交付到本机工作项。');
                  })}>交付所选图片到工作项</Button>
                  <Button disabled={busy || !selectedAssets.length} onClick={() => void act(async () => {
                    if (!scopeReviewed) throw Error('请先核对所选素材与工作项的对应关系');
                    const ctx = (await api<{ context: Record<string, unknown> }>('commerce_organization_exchange_status', { case_id: c.id })).context;
                    await api('commerce_organization_exchange_bind_images', { context: ctx, project_id: projectId.trim(), asset_ids: selectedAssets, include_new_images: false });
                    setNotice('已保存图片交接绑定。');
                  })}>保存图片交接绑定</Button>
                </div>
              </div>
            )}
          </div>
        </Panel>
      )}

      {(board?.stages || []).map(s => (
        <Panel key={s.id} title={`${s.id} · ${s.name}`} action={<Badge tone={s.status === 'PASS' ? 'success' : s.status === 'FAIL' ? 'danger' : 'warning'}>{GATE_TEXT[s.status] || s.status}</Badge>}>
          <p className="adoption-notice">责任岗位：{s.role}；本段 {s.passed}/{s.total} 项检查通过。</p>
          {s.gaps.length > 0 ? (
            <div className="r-table-wrap">
              <table className="data-table">
                <thead><tr><th scope="col">缺什么 / 原因</th><th scope="col">谁补</th><th scope="col">补完如何验</th></tr></thead>
                <tbody>{s.gaps.map((g, i) => <tr key={i}><td>{g.reason}</td><td>{g.owner}</td><td>{g.verify}</td></tr>)}</tbody>
              </table>
            </div>
          ) : <p className="adoption-notice">当前受支持检查已通过。</p>}
          {c && (
            <div className="adoption-actions">
              <Button disabled={busy} onClick={() => void act(async () => { const brief = await api('commerce_organization_brief', { case_id: c.id, stage_id: s.id }); saveJson(brief, `${s.id}-brief.json`); }, false)}>岗位简报</Button>
              {s.status !== 'PASS' && <Button disabled={busy} onClick={() => void act(async () => { await api('commerce_organization_handoff', { case_id: c.id, stage_id: s.id }); setNotice('已创建或复用本地补齐任务；门禁尚未因此关闭。'); })}>创建补齐任务</Button>}
            </div>
          )}
        </Panel>
      ))}
    </div>
  );
}
