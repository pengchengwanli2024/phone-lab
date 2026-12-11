import { useEffect, useRef, useState } from 'react';
import { api, errorText, newKey } from './api';
import type { OrderSupportRequest, PreparedOrderSupport } from './order-support';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

interface SourceScope { platform: string; store_ref: string | null; subject_ref: string; }
interface BusinessSource {
  id: string; kind: string; label: string; origin_ref: string; observed_at: string;
  record_count: number; version: number; fresh: boolean; synthetic: boolean;
  scope: SourceScope; sha256?: string; document?: Record<string, unknown>;
}
interface DraftSummary { id: string; kind: string; scope: SourceScope; status: string; }
interface DraftDetail {
  id: string; status: string;
  order_context?: { context: PreparedOrderSupport['context']; status?: string };
  draft: {
    kind: string; scope: SourceScope; synthetic: boolean; draft_sha256: string;
    sources: { id: string }[];
    content: {
      fields?: Record<string, unknown>; citations?: Record<string, { source_id: string; key: string }>;
      total_records?: number; missing_rating?: number; unmatched?: number; notice?: string;
      topics?: { label: string; count: number; evidence: { record_id: string; version: number; quote: string; source_id: string }[]; evidence_truncated?: boolean }[];
      rating_counts?: Record<string, number>;
    };
  };
  preflight: { status: string; missing_fields: string[]; invalid_fields: string[]; uncited_fields: string[]; store_scope_known?: boolean; ready_for_local_review?: boolean };
  receipts: unknown[];
}
interface BoardData { sources: BusinessSource[]; drafts: DraftSummary[]; }

const KINDS: Record<string, string> = {
  reviews: '评论资料', conversation: '客服会话', facts: '业务事实', review: '评论分析',
  support: '客服回复', listing: '上架草稿', price: '改价草稿', shipping: '发货草稿',
  refund: '退款草稿', purchase: '采购草稿', advertising: '广告草稿',
};
const STATUSES: Record<string, string> = {
  analysis: '规则分析已生成', ready_for_review: '可作本地审阅', needs_input: '资料待补',
  stale: '依据已变化或过期', invalid: '依据校验失败', local_review_recorded: '已记录本地审阅',
  rejected: '本地已驳回', review_expired: '本地审阅已过期',
};
const FIELDS: Record<string, string> = {
  sku: 'SKU', title: '商品名称', description: '商品说明', category_id: '平台类目', price: '价格',
  currency: '币种', quantity: '数量', image_refs: '图片来源', order_ref: '订单引用', package_ref: '包裹引用',
  carrier: '承运商', tracking_number: '运单号', amount: '金额', reason: '原因', unit_cost: '单位成本',
  supplier_ref: '供应商引用', campaign_ref: '广告活动引用', budget: '预算', market: '市场',
  start_at: '开始时间', end_at: '结束时间', conversation_ref: '会话引用', reply: '回复正文', policy_ref: '规则引用',
};
const DRAFT_KINDS = ['support', 'price', 'listing', 'shipping', 'refund', 'purchase', 'advertising'] as const;

const scopeKey = (s: SourceScope) => JSON.stringify([s.platform, s.store_ref ?? null, s.subject_ref]);
const scopeText = (s: SourceScope) => `${s.platform} · ${s.store_ref || '店铺未知'} · ${s.subject_ref}`;

export function orderSupportScope(ctx: PreparedOrderSupport['context']): SourceScope {
  return { platform: ctx.scope.platform, store_ref: ctx.scope.store_id, subject_ref: ctx.order.order_id };
}

function downloadJson(name: string, content: string) {
  const url = URL.createObjectURL(new Blob([content], { type: 'application/json;charset=utf-8' }));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export function BusinessDraftsPage({
  mode,
  active = true,
  orderSupportRequest,
  onOrderSupportResult,
}: {
  mode: 'reviews' | 'support';
  active?: boolean;
  orderSupportRequest?: OrderSupportRequest | null;
  onOrderSupportResult?: (id: string, error?: string) => void;
}) {
  const [synthetic, setSynthetic] = useState(false);
  const [board, setBoard] = useState<BoardData | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [sourceScope, setSourceScope] = useState('');
  const [sourceKind, setSourceKind] = useState(mode === 'support' ? 'conversation' : 'reviews');
  const [sourceQuery, setSourceQuery] = useState('');
  const [sourceLimit, setSourceLimit] = useState(8);
  const [draft, setDraft] = useState<DraftDetail | null>(null);
  const [orderCtx, setOrderCtx] = useState<PreparedOrderSupport['context'] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const [sourceModal, setSourceModal] = useState<BusinessSource | null>(null);
  const [importModal, setImportModal] = useState<{ source?: BusinessSource; kind: string; jsonText: string } | null>(null);
  const [draftModal, setDraftModal] = useState<{ ids: string[]; kind: string; parent?: string; previous?: DraftDetail; orderContext: PreparedOrderSupport['context'] | null; jsonText: string } | null>(null);
  const [reviewModal, setReviewModal] = useState<{ draft: DraftDetail; decision: 'reviewed' | 'rejected'; confirmed: boolean; note: string } | null>(null);
  const [templateModal, setTemplateModal] = useState<{ notice: string; document: unknown } | null>(null);

  const gen = useRef(0);
  const fileRef = useRef<HTMLInputElement>(null);
  const handledSupportId = useRef('');
  const editorOpenRef = useRef(false);
  editorOpenRef.current = !!(importModal || draftModal || reviewModal || busy);
  const orderCtxRef = useRef<PreparedOrderSupport['context'] | null>(null); orderCtxRef.current = orderCtx;
  const draftRef = useRef<DraftDetail | null>(null); draftRef.current = draft;
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);

  async function refresh(nextSynth = synthetic, nextCtx = orderCtxRef.current) {
    const g = ++gen.current;
    setBusy(true); setError('');
    try {
      const args: Record<string, unknown> = { synthetic: nextSynth };
      if (nextCtx) args.order_source_scope = orderSupportScope(nextCtx);
      const nextBoard = await api<BoardData>('commerce_business_list', args);
      if (!live.current || g !== gen.current) return;
      const dId = draftRef.current?.id;
      const nextDraft = dId ? await api<DraftDetail>('commerce_business_get', { draft_id: dId }) : null;
      if (!live.current || g !== gen.current) return;
      setBoard(nextBoard);
      setSelected(prev => prev.filter(id => nextBoard.sources.some(s => s.id === id)));
      if (dId === draftRef.current?.id) setDraft(nextDraft);
    } catch (e) { if (live.current && g === gen.current) setError(errorText(e)); }
    finally { if (live.current && g === gen.current) setBusy(false); }
  }

  useEffect(() => { if (active) void refresh(); }, [active, synthetic]);

  // Native zero-iframe order support handoff (preserves editor-open refusal & scope invariants).
  useEffect(() => {
    if (mode !== 'support' || !orderSupportRequest || orderSupportRequest.id === handledSupportId.current) return;
    handledSupportId.current = orderSupportRequest.id;
    const { id, prepared } = orderSupportRequest;
    if (editorOpenRef.current) { onOrderSupportResult?.(id, 'order_support_editor_open'); return; }
    if (prepared?.context?.schema !== 'commerce-order-support-context-v1' || prepared.external_execution_allowed !== false) {
      onOrderSupportResult?.(id, 'order_support_invalid_context'); return;
    }
    const ctx = prepared.context;
    const same = orderCtxRef.current?.context_sha256 === ctx.context_sha256;
    orderCtxRef.current = ctx;
    setOrderCtx(ctx);
    setSynthetic(ctx.scope.demo);
    setSourceScope(scopeKey(orderSupportScope(ctx)));
    if (!same) { setSelected([]); setDraft(null); setSourceKind('conversation'); setSourceQuery(''); setSourceLimit(8); }
    void refresh(ctx.scope.demo, ctx).then(
      () => onOrderSupportResult?.(id),
      err => onOrderSupportResult?.(id, err instanceof Error ? err.message : 'order_support_context_failed'),
    );
  }, [mode, orderSupportRequest?.id]);

  const eligible = (s: BusinessSource) => {
    if (!orderCtx) return true;
    const target = orderSupportScope(orderCtx);
    return s.synthetic === orderCtx.scope.demo && s.scope.platform === target.platform && s.scope.store_ref === target.store_ref && s.scope.subject_ref === target.subject_ref;
  };
  const visibleSources = (board?.sources || []).filter(eligible);
  const scopeEntries = [...new Map(visibleSources.map(s => [scopeKey(s.scope), s.scope])).entries()];
  if (orderCtx && !scopeEntries.length) scopeEntries.push([scopeKey(orderSupportScope(orderCtx)), orderSupportScope(orderCtx)]);

  const filteredSources = visibleSources.filter(s =>
    !!sourceScope && scopeKey(s.scope) === sourceScope
    && (sourceKind === 'all' || s.kind === sourceKind)
    && [s.label, KINDS[s.kind] || s.kind, scopeText(s.scope), s.origin_ref].join(' ').toLowerCase().includes(sourceQuery.trim().toLowerCase()),
  );
  const selectedRows = visibleSources.filter(s => selected.includes(s.id));
  const selectionReady = selectedRows.length > 0
    && selectedRows.every(s => scopeKey(s.scope) === sourceScope)
    && (!orderCtx || (selectedRows.some(s => s.kind === 'conversation') && selectedRows.some(s => s.kind === 'facts')));

  async function openImport(existing?: BusinessSource, kindOverride?: string) {
    const k = kindOverride || existing?.kind || (mode === 'support' ? 'conversation' : 'reviews');
    setBusy(true); setError('');
    try {
      let doc = existing?.document;
      if (!doc) {
        const res = await api<{ document: Record<string, unknown> }>('commerce_business_template', { kind: k });
        doc = res.document;
        if (!synthetic) {
          doc = { ...doc, synthetic: false, label: '', origin_ref: '', observed_at: '', valid_until: '', scope: { platform: 'ozon', store_ref: null, subject_ref: '' } };
        }
        if (orderCtx) doc = { ...doc, synthetic, scope: orderSupportScope(orderCtx) };
      }
      if (live.current) setImportModal({ source: existing, kind: k, jsonText: JSON.stringify(doc, null, 2) });
    } catch (e) { if (live.current) setError(errorText(e)); }
    finally { if (live.current) setBusy(false); }
  }

  async function saveImport() {
    if (!importModal || busy) return;
    setBusy(true); setError('');
    try {
      const doc = JSON.parse(importModal.jsonText) as Record<string, unknown>;
      if (doc.synthetic !== synthetic) throw Error('资料的 synthetic 与当前输入范围不同，请先核对。');
      await api('commerce_business_import', {
        document: doc,
        ...(importModal.source ? { source_id: importModal.source.id, expected_version: importModal.source.version } : {}),
        idempotency_key: newKey(),
      });
      if (!live.current) return;
      setImportModal(null); setNotice('已保存本机资料，来源尚未独立核实。');
      await refresh();
    } catch (e) { if (live.current) setError(errorText(e)); }
    finally { if (live.current) setBusy(false); }
  }

  async function openCompose(kindOverride?: string, previous?: DraftDetail) {
    setBusy(true); setError('');
    try {
      const ids = previous ? previous.draft.sources.map(s => s.id) : [...selected];
      const sources = await Promise.all(ids.map(source_id => api<BusinessSource & { document: { kind: string; scope: SourceScope; records: { key: string; value: unknown }[] } }>('commerce_business_source_get', { source_id })));
      const bound = previous?.order_context?.context || orderCtx;
      const k = bound ? 'support' : kindOverride || (mode === 'support' ? 'support' : 'price');
      const tpl = await api<{ required_fields: Record<string, unknown> }>('commerce_business_template', { kind: k });
      const content: { fields: Record<string, unknown>; citations: Record<string, { source_id: string; key: string }> } = previous
        ? { fields: { ...(previous.draft.content.fields || {}) }, citations: { ...(previous.draft.content.citations || {}) } }
        : { fields: {}, citations: {} };
      if (!previous) {
        for (const s of sources) {
          if (s.document?.kind !== 'facts') continue;
          for (const row of s.document.records || []) {
            if (Object.hasOwn(tpl.required_fields || {}, row.key) && !Object.hasOwn(content.fields, row.key)) {
              content.fields[row.key] = row.value;
              content.citations[row.key] = { source_id: s.id, key: row.key };
            }
          }
        }
        if (k === 'support') {
          const conv = sources.find(s => s.document?.kind === 'conversation');
          if (conv) content.fields.conversation_ref = conv.document.scope.subject_ref;
          if (!content.fields.reply) content.fields.reply = '';
        }
      }
      if (live.current) setDraftModal({ ids, kind: k, parent: previous?.id, previous, orderContext: bound, jsonText: JSON.stringify(content, null, 2) });
    } catch (e) { if (live.current) setError(errorText(e)); }
    finally { if (live.current) setBusy(false); }
  }

  async function saveDraft() {
    if (!draftModal || busy) return;
    setBusy(true); setError('');
    try {
      const content = JSON.parse(draftModal.jsonText);
      const saved = draftModal.orderContext
        ? await api<DraftDetail>('commerce_order_support_draft', {
            order_context: draftModal.orderContext,
            source_ids: draftModal.ids,
            content,
            ...(draftModal.parent ? { parent_id: draftModal.parent } : {}),
            idempotency_key: newKey(),
          })
        : await api<DraftDetail>('commerce_business_draft', {
            kind: draftModal.kind,
            source_ids: draftModal.ids,
            content,
            ...(draftModal.parent ? { parent_id: draftModal.parent } : {}),
            idempotency_key: newKey(),
          });
      if (!live.current) return;
      setDraft(saved); setDraftModal(null); setNotice('草稿已保存，请查看缺项与依据检查。');
      await refresh();
    } catch (e) { if (live.current) setError(errorText(e)); }
    finally { if (live.current) setBusy(false); }
  }

  async function analyzeReviews() {
    if (!selectionReady || busy) return;
    setBusy(true); setError('');
    try {
      const saved = await api<DraftDetail>('commerce_business_analyze', { source_ids: selected, idempotency_key: newKey() });
      if (live.current) { setDraft(saved); await refresh(); }
    } catch (e) { if (live.current) setError(errorText(e)); }
    finally { if (live.current) setBusy(false); }
  }

  async function submitReview() {
    if (!reviewModal || busy) return;
    if (!reviewModal.confirmed) { setError('请先勾选已核对当前草稿和引用。'); return; }
    setBusy(true); setError('');
    try {
      await api('commerce_business_review', {
        draft_id: reviewModal.draft.id, expected_sha256: reviewModal.draft.draft.draft_sha256,
        decision: reviewModal.decision, confirmed: true, note: reviewModal.note, idempotency_key: newKey(),
      });
      const updated = await api<DraftDetail>('commerce_business_get', { draft_id: reviewModal.draft.id });
      if (live.current) { setDraft(updated); setReviewModal(null); setNotice('已记录本地审阅，未执行平台操作。'); await refresh(); }
    } catch (e) { if (live.current) setError(errorText(e)); }
    finally { if (live.current) setBusy(false); }
  }

  const pageKey = mode === 'support' ? 'support' : 'insights';
  return (
    <div className="r-page business-root" data-ai-page={pageKey} data-ai-context={JSON.stringify({
      section: draft ? 'details' : 'sources',
      demo: synthetic,
      ...(orderCtx ? { entity: { kind: 'order', id: orderCtx.order.id }, filters: { platform: orderCtx.scope.platform, store_ref: orderCtx.scope.store_id, market: orderCtx.scope.market } } : {}),
    })}>
      <div className="r-page-heading">
        <div>
          <h1>{mode === 'support' ? '客服会话与回复' : '评论分析与经营草稿'}</h1>
          <p>仅保存本机分析与草稿，不自动发送消息或写入平台。</p>
        </div>
        <div className="r-actions">
          <label className="ui-field">输入范围
            <select id="business-mode" disabled={busy || !!orderCtx} value={synthetic ? 'synthetic' : 'real'} onChange={e => { setSynthetic(e.target.value === 'synthetic'); setSelected([]); setDraft(null); setSourceScope(''); }}>
              <option value="real">真实输入</option>
              <option value="synthetic">合成示例输入</option>
            </select>
          </label>
          <Button disabled={busy} onClick={() => void refresh()}>刷新资料与状态</Button>
        </div>
      </div>

      <ErrorNotice>{error}</ErrorNotice>
      {notice && <div className="alert" role="status">{notice}</div>}

      {orderCtx && (
        <Panel title="订单客服接续" action={<Button disabled={busy} onClick={() => { orderCtxRef.current = null; setOrderCtx(null); setSourceScope(''); setSelected([]); setDraft(null); void refresh(synthetic, null); }}>退出订单接续</Button>}>
          <p>{orderCtx.scope.platform} · {orderCtx.scope.store_id} · {orderCtx.scope.market} · 订单 {orderCtx.order.order_id}{orderCtx.order.line_id ? ` · 行 ${orderCtx.order.line_id}` : ''}</p>
          <p className="adoption-notice">{orderCtx.order.import_batch_id ? '本机 CSV 导入，来源未独立核实。' : '已读取订单快照。'}选择同订单已导入会话和事实；不会创建会话或发送消息。</p>
        </Panel>
      )}

      <Panel title="资料选择" action={
        <div className="r-actions">
          <Button disabled={busy} onClick={() => void openImport()}>导入资料</Button>
          <Button disabled={busy} onClick={() => void (async () => {
            try { setTemplateModal(await api<{ notice: string; document: unknown }>('commerce_business_template', { kind: mode === 'support' ? 'conversation' : 'reviews' })); }
            catch (e) { setError(errorText(e)); }
          })()}>标准模板</Button>
        </div>
      }>
        <div className="adoption-form">
          <div className="adoption-grid">
            <label className="ui-field">平台、店铺与对象范围
              <select id="business-source-scope" disabled={busy || !!orderCtx} value={sourceScope} onChange={e => { setSourceScope(e.target.value); setSelected([]); setSourceLimit(8); }}>
                <option value="">请选择范围</option>
                {scopeEntries.map(([k, sc]) => <option key={k} value={k}>{scopeText(sc)}</option>)}
              </select>
            </label>
            <label className="ui-field">资料类型
              <select id="business-source-kind" disabled={busy} value={sourceKind} onChange={e => { setSourceKind(e.target.value); setSourceLimit(8); }}>
                <option value="reviews">评论资料</option>
                <option value="conversation">客服会话</option>
                <option value="facts">业务事实</option>
                <option value="all">全部类型</option>
              </select>
            </label>
            <label className="ui-field adoption-wide-field">搜索当前范围资料
              <input id="business-source-query" type="search" maxLength={120} value={sourceQuery} placeholder="名称或来源" onChange={e => { setSourceQuery(e.target.value); setSourceLimit(8); }} />
            </label>
          </div>
          <p className="adoption-scope" role="status">匹配 {filteredSources.length} 条 · 已选 {selected.length} 条</p>
          {!sourceScope ? <Empty>请选择平台、店铺与对象范围。</Empty> : !filteredSources.length ? <Empty>当前范围与类型没有匹配资料。</Empty> : (
            <div className="r-table-wrap">
              <table className="data-table">
                <thead><tr><th scope="col">资料</th><th scope="col">操作</th></tr></thead>
                <tbody>
                  {filteredSources.slice(0, sourceLimit).map(s => (
                    <tr key={s.id}>
                      <td>
                        <label className="adoption-check">
                          <input type="checkbox" checked={selected.includes(s.id)} disabled={busy} onChange={e => setSelected(prev => e.target.checked ? [...prev, s.id] : prev.filter(x => x !== s.id))} />
                          <span><strong>{s.label}</strong><br /><small className="adoption-scope">{KINDS[s.kind] || s.kind} · {s.record_count} 条 · v{s.version} · {s.fresh ? '有效期内，待核实' : '已过期'}</small></span>
                        </label>
                      </td>
                      <td>
                        <Button disabled={busy} onClick={() => void (async () => {
                          try { setSourceModal(await api<BusinessSource>('commerce_business_source_get', { source_id: s.id })); }
                          catch (e) { setError(errorText(e)); }
                        })()}>原资料</Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="adoption-actions">
            {filteredSources.length > sourceLimit && <Button onClick={() => setSourceLimit(v => v + 8)}>再显示 8 条</Button>}
            <Button disabled={busy || !selected.length} onClick={() => setSelected([])}>清空选择</Button>
            {mode === 'reviews' && <Button disabled={busy || !selectionReady || selectedRows.some(s => s.kind !== 'reviews')} onClick={() => void analyzeReviews()}>分析所选评论</Button>}
            <Button primary disabled={busy || !selectionReady} onClick={() => void openCompose()}>{mode === 'support' ? '新建回复草稿' : '新建经营草稿'}</Button>
          </div>
        </div>
      </Panel>

      {draft && (
        <Panel title={`${KINDS[draft.draft.kind] || draft.draft.kind}`} action={
          <div className="r-actions">
            <Badge tone="gray">{STATUSES[draft.status] || draft.status}</Badge>
            <Button disabled={busy} onClick={() => void (async () => {
              try { const r = await api<{ filename: string; content: string }>('commerce_business_export', { draft_id: draft.id }); downloadJson(r.filename, r.content); setNotice('已导出私有业务证据。'); }
              catch (e) { setError(errorText(e)); }
            })()}>导出私有证据</Button>
          </div>
        }>
          <p className="adoption-scope">{scopeText(draft.draft.scope)} · {draft.draft.synthetic ? '合成输入' : '真实输入，未独立核实'}</p>
          {draft.preflight.status !== 'current' && <ErrorNotice>来源已更新、过期或校验未通过。请核对当前资料并保存新版。</ErrorNotice>}
          {draft.draft.kind === 'review' ? (
            <>
              <p>输入 {draft.draft.content.total_records} 条；缺少评分 {draft.draft.content.missing_rating} 条；主题未命中 {draft.draft.content.unmatched} 条。</p>
              <div className="r-table-wrap">
                <table className="data-table">
                  <thead><tr><th scope="col">主题</th><th scope="col">命中条数</th><th scope="col">原文引用</th></tr></thead>
                  <tbody>
                    {(draft.draft.content.topics || []).map((t, i) => (
                      <tr key={i}><td>{t.label}</td><td>{t.count}</td><td>{t.evidence.map(q => <p key={q.record_id}><code>{q.record_id}</code>：{q.quote}</p>)}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : (
            <>
              <div className="r-table-wrap">
                <table className="data-table">
                  <thead><tr><th scope="col">字段</th><th scope="col">当前草稿值</th><th scope="col">依据</th></tr></thead>
                  <tbody>
                    {Object.entries(draft.draft.content.fields || {}).map(([k, v]) => (
                      <tr key={k}>
                        <th scope="row">{FIELDS[k] || k}</th>
                        <td>{typeof v === 'string' ? v : JSON.stringify(v)}</td>
                        <td>{k === 'reply' ? '人工编辑，须逐句核对' : draft.draft.content.citations?.[k] ? `${FIELDS[draft.draft.content.citations[k].key] || draft.draft.content.citations[k].key} · #${draft.draft.content.citations[k].source_id.slice(-8)}` : k === 'conversation_ref' ? '所选会话对象' : '缺少字段引用'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="adoption-actions">
                <Button disabled={busy} onClick={() => void openCompose(draft.draft.kind, draft)}>编辑为新版草稿</Button>
                <Button primary disabled={busy || !draft.preflight.ready_for_local_review} onClick={() => setReviewModal({ draft, decision: 'reviewed', confirmed: false, note: '' })}>记录本地审阅</Button>
                <Button disabled={busy} onClick={() => setReviewModal({ draft, decision: 'rejected', confirmed: false, note: '' })}>驳回草稿</Button>
              </div>
            </>
          )}
          <details><summary>引用版本与草稿哈希</summary><pre>{JSON.stringify({ sources: draft.draft.sources, draft_sha256: draft.draft.draft_sha256 }, null, 2)}</pre></details>
        </Panel>
      )}

      <Panel title="本机分析与草稿历史">
        {board?.drafts?.length ? (
          <div className="r-table-wrap">
            <table className="data-table">
              <thead><tr><th scope="col">类型</th><th scope="col">范围</th><th scope="col">当前状态</th><th scope="col">操作</th></tr></thead>
              <tbody>
                {board.drafts.map(d => (
                  <tr key={d.id}>
                    <td>{KINDS[d.kind] || d.kind}</td>
                    <td>{scopeText(d.scope)}</td>
                    <td>{STATUSES[d.status] || d.status}</td>
                    <td>
                      <Button disabled={busy} onClick={() => void (async () => {
                        try {
                          const loaded = await api<DraftDetail>('commerce_business_get', { draft_id: d.id });
                          if (live.current) setDraft(loaded);
                        } catch (e) { setError(errorText(e)); }
                      })()}>打开</Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <Empty>尚无分析或草稿。</Empty>}
      </Panel>

      {sourceModal && (
        <Dialog title={`原资料 · v${sourceModal.version}`} close={() => setSourceModal(null)}>
          <p className="adoption-notice">导入者提供，尚未独立核实。{sourceModal.fresh ? '仍在有效期内。' : '已超过有效期。'}</p>
          <pre>{JSON.stringify(sourceModal.document, null, 2)}</pre>
          {sourceModal.sha256 && <p className="adoption-scope">SHA-256: <code>{sourceModal.sha256}</code></p>}
          <div className="r-actions"><Button onClick={() => { const s = sourceModal; setSourceModal(null); void openImport(s); }}>导入新版资料</Button></div>
        </Dialog>
      )}

      {templateModal && (
        <Dialog title="标准资料模板" close={() => setTemplateModal(null)}>
          <p className="adoption-notice">{templateModal.notice}</p>
          <div className="r-actions">
            {(['reviews', 'conversation', 'facts'] as const).map(k => (
              <Button key={k} onClick={() => void api<{ document: unknown }>('commerce_business_template', { kind: k }).then(r => downloadJson(`business-${k}-synthetic-template.json`, JSON.stringify(r.document, null, 2)))}>下载{KINDS[k]}模板</Button>
            ))}
          </div>
          <pre>{JSON.stringify(templateModal.document, null, 2)}</pre>
        </Dialog>
      )}

      {importModal && (
        <Dialog title={importModal.source ? '更新资料版本' : '导入私有业务资料'} close={() => setImportModal(null)}>
          <div className="adoption-form">
            {!importModal.source && (
              <label className="ui-field">资料类型
                <select value={importModal.kind} onChange={e => void openImport(undefined, e.target.value)}>
                  <option value="reviews">评论</option><option value="conversation">客服会话</option><option value="facts">业务事实</option>
                </select>
              </label>
            )}
            <div className="r-actions">
              <Button onClick={() => fileRef.current?.click()}>选择 JSON 文件</Button>
              <input ref={fileRef} type="file" accept=".json,application/json" hidden aria-label="选择 JSON 文件" onChange={async e => {
                const f = e.target.files?.[0]; e.target.value = '';
                if (!f) return;
                if (f.size > 450000) { setError('文件超过 450 KB 上限。'); return; }
                try { const raw = await f.text(); JSON.parse(raw); setImportModal(prev => prev ? { ...prev, jsonText: raw } : prev); }
                catch { setError('不是有效的 JSON 文件。'); }
              }} />
            </div>
            <label className="ui-field">资料 JSON
              <textarea rows={10} value={importModal.jsonText} onChange={e => setImportModal(prev => prev ? { ...prev, jsonText: e.target.value } : prev)} />
            </label>
            <div className="r-actions">
              <Button primary disabled={busy} onClick={() => void saveImport()}>保存至本机</Button>
              <Button onClick={() => setImportModal(null)}>取消</Button>
            </div>
          </div>
        </Dialog>
      )}

      {draftModal && (
        <Dialog title={`编辑${KINDS[draftModal.kind] || draftModal.kind}`} close={() => setDraftModal(null)}>
          <div className="adoption-form">
            {!draftModal.parent && !draftModal.orderContext && (
              <label className="ui-field">草稿类型
                <select value={draftModal.kind} onChange={e => void openCompose(e.target.value)}>
                  {DRAFT_KINDS.map(k => <option key={k} value={k}>{KINDS[k]}</option>)}
                </select>
              </label>
            )}
            <label className="ui-field">草稿内容与引用 JSON
              <textarea rows={10} value={draftModal.jsonText} onChange={e => setDraftModal(prev => prev ? { ...prev, jsonText: e.target.value } : prev)} />
            </label>
            <div className="r-actions">
              <Button primary disabled={busy} onClick={() => void saveDraft()}>保存新版草稿</Button>
              <Button onClick={() => setDraftModal(null)}>取消</Button>
            </div>
          </div>
        </Dialog>
      )}

      {reviewModal && (
        <Dialog title={reviewModal.decision === 'reviewed' ? '记录本地审阅' : '驳回本地草稿'} close={() => setReviewModal(null)}>
          <div className="adoption-form">
            <pre>{JSON.stringify(reviewModal.draft.draft.content.fields, null, 2)}</pre>
            <label className="adoption-check">
              <input type="checkbox" checked={reviewModal.confirmed} onChange={e => setReviewModal(prev => prev ? { ...prev, confirmed: e.target.checked } : prev)} />
              我已核对当前草稿及其引用，确认记录这次本地{reviewModal.decision === 'reviewed' ? '审阅' : '驳回'}。
            </label>
            <label className="ui-field">审阅备注
              <textarea rows={3} maxLength={1000} value={reviewModal.note} onChange={e => setReviewModal(prev => prev ? { ...prev, note: e.target.value } : prev)} />
            </label>
            <div className="r-actions">
              <Button primary disabled={busy} onClick={() => void submitReview()}>确认记录</Button>
              <Button onClick={() => setReviewModal(null)}>取消</Button>
            </div>
          </div>
        </Dialog>
      )}
    </div>
  );
}
