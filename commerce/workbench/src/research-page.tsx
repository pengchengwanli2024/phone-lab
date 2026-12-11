import { useEffect, useRef, useState } from 'react';
import { api, errorText, newKey } from './api';
import { CompanionInboxPanel, type CompanionCaseOption } from './companion-inbox-panel';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

interface FieldSpec { key: string; label: string; required: boolean; translatable: boolean; }
interface TranslationMeta {
  job_id: string; model: string; provider: string; translated_at: string;
  original_sha256: string; model_output: string; model_output_sha256: string;
  edited_by_user: boolean; prompt_version: string; warnings?: string[];
}
interface FieldValue {
  original: string; zh: string; reviewed: boolean; kind: string;
  source_url: string; locator: string; translation?: TranslationMeta;
}
interface CollectionRecord {
  version: string; platform: string; market: string; language: string;
  source_url: string; captured_at: string; raw_excerpt: string; evidence_note: string;
  category_rules_url: string; category_rules_checked: boolean;
  fields: Record<string, FieldValue>;
}
interface CollectionSpec {
  version: string; platform: string; fields: FieldSpec[];
  references: { title: string; url: string; checked_on: string }[];
  boundary: string; record: CollectionRecord;
}
interface Handoff { status: string; code?: string; case_id?: string; }
interface CheckResult { issues: { message: string }[]; artifact_handoff?: Handoff; }
interface ExportResult { json: string; csv: string; filename: string; }
interface TranslationJob {
  id: string; status: string; artifact_handoff?: Handoff;
  result?: {
    error?: string; model: string; provider: string; translated_at: string; prompt_version: string;
    translations: { id: string; zh: string; original_sha256: string; zh_sha256: string; warnings?: string[] }[];
  };
}
interface OrgCase { id: string; scope: { label?: string; sku: string }; }
interface DraftData { revision: number; payload: { record?: CollectionRecord } | null; saved_at: number | null; }

const PLATFORMS: readonly [string, string][] = [
  ['research', '通用调研'], ['ozon', 'Ozon'], ['tiktok', 'TikTok Shop'],
  ['amazon', 'Amazon'], ['mercado', 'Mercado Libre'], ['temu', 'Temu'],
];
const KINDS: readonly [string, string][] = [
  ['source_statement', '来源陈述'], ['inference', '推算判断'],
  ['conflict', '来源冲突'], ['unverified', '待核实'],
];
const META: readonly [keyof CollectionRecord, string, number?][] = [
  ['market', '调研地区'], ['language', '原文语言'],
  ['source_url', '来源链接'], ['captured_at', '采集时间'],
  ['raw_excerpt', '原文摘录', 4], ['evidence_note', '证据索引', 3],
];
const BLANK: FieldValue = { original: '', zh: '', reviewed: false, kind: 'source_statement', source_url: '', locator: '' };

function download(content: string, name: string, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export function ResearchPage({ active = true }: { active?: boolean }) {
  const [platform, setPlatform] = useState('research');
  const [spec, setSpec] = useState<CollectionSpec | null>(null);
  const [record, setRecord] = useState<CollectionRecord | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [jobId, setJobId] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [check, setCheck] = useState<CheckResult | null>(null);
  const [cases, setCases] = useState<OrgCase[] | null>(null);
  const [bindingId, setBindingId] = useState('');
  const [bindingCtx, setBindingCtx] = useState<Record<string, unknown> | null>(null);
  const [restore, setRestore] = useState<{ saved: DraftData; rev: number; platform: string; caseId: string } | null>(null);
  const [subView, setSubView] = useState<'checklist' | 'companion'>('checklist');
  const [workspaceCases, setWorkspaceCases] = useState<CompanionCaseOption[] | undefined>(undefined);
  const workspaceCasesRev = useRef(0);

  const drafts = useRef<Record<string, CollectionRecord>>({});
  const loadRev = useRef(0), editRev = useRef(0), restoreRev = useRef(0), bindRev = useRef(0);
  const draftRevs = useRef<Record<string, number>>({});
  const transReq = useRef<{ fp: string; key: string } | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const recRef = useRef<CollectionRecord | null>(null); recRef.current = record;
  const platRef = useRef(platform); platRef.current = platform;
  const bindRef = useRef(bindingId); bindRef.current = bindingId;
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);

  async function loadTemplate(next: string) {
    if (recRef.current) drafts.current[recRef.current.platform] = recRef.current;
    const rev = ++loadRev.current;
    platRef.current = next; setPlatform(next); setRestore(null); setLoading(true); setCheck(null); setError(''); setNotice('');
    try {
      const loaded = await api<CollectionSpec>('commerce_collection_template', { platform: next });
      if (!live.current || rev !== loadRev.current) return;
      setSpec(loaded); setRecord(drafts.current[next] || structuredClone(loaded.record));
    } catch (e) { if (live.current && rev === loadRev.current) setError(errorText(e)); }
    finally { if (live.current && rev === loadRev.current) setLoading(false); }
  }
  useEffect(() => { if (active && !spec) void loadTemplate(platform); }, [active]);
  useEffect(() => {
    if (!active || subView !== 'companion') return;
    const rev = ++workspaceCasesRev.current;
    void api<{ items?: { id: string; name?: string; platform?: string; market?: string }[] }>('commerce_workspace_list')
      .then(res => {
        if (!live.current || rev !== workspaceCasesRev.current) return;
        const mapped = (res.items || []).map(item => ({
          id: item.id,
          label: [item.name || item.id.slice(0, 8), item.platform, item.market].filter(Boolean).join(' · '),
        }));
        if (mapped.length) setWorkspaceCases(mapped);
      })
      .catch(() => { /* CompanionInboxPanel falls back to commerce_agent_cases or manual case_id */ });
  }, [active, subView]);

  const produce = <T,>(tool: string, args: Record<string, unknown>, sourceRecord?: CollectionRecord) =>
    bindingCtx ? api<T>('commerce_organization_exchange_produce', { context: bindingCtx, source_tool: tool, source_arguments: args, ...(sourceRecord ? { source_record: sourceRecord } : {}) }) : api<T>(tool, args);

  function mutate(fn: (r: CollectionRecord) => CollectionRecord) {
    setRecord(cur => { if (!cur) return cur; const next = fn(cur); drafts.current[next.platform] = next; return next; });
    editRev.current++; setCheck(null); setError('');
  }
  const setField = (key: string, part: keyof FieldValue, value: string | boolean) => mutate(cur => {
    const f: FieldValue = { ...(cur.fields[key] || BLANK), [part]: value };
    if (part === 'original') { f.reviewed = false; delete f.translation; }
    else if (part === 'zh') { f.reviewed = false; if (f.translation) f.translation = { ...f.translation, edited_by_user: true }; }
    return { ...cur, fields: { ...cur.fields, [key]: f } };
  });

  async function run(fn: () => Promise<void>) {
    if (busy) return; setBusy(true); setError(''); setNotice('');
    try { await fn(); } catch (e) { if (live.current) setError(errorText(e)); }
    finally { if (live.current) setBusy(false); }
  }

  function selectBinding(id: string) {
    const rev = ++bindRev.current;
    bindRef.current = id; setBindingId(id); setBindingCtx(null); setRestore(null); setError(''); setNotice('');
    if (!id) return;
    void run(async () => {
      try {
        const s = await api<{ context: Record<string, unknown> }>('commerce_organization_exchange_status', { case_id: id });
        if (live.current && rev === bindRev.current) { setBindingCtx(s.context); setNotice('已更新绑定。'); }
      } catch (e) {
        if (live.current && rev === bindRev.current) { bindRef.current = ''; setBindingId(''); setBindingCtx(null); }
        throw e;
      }
    });
  }

  const saveDraft = () => run(async () => {
    if (!record) return;
    const scope = { module: 'research', form: platRef.current, case_id: bindRef.current }, key = `${scope.form}:${scope.case_id}`;
    const expected = draftRevs.current[key] ?? (await api<DraftData>('commerce_form_draft_get', { scope })).revision ?? 0;
    try {
      const saved = await api<DraftData>('commerce_form_draft_save', { scope, payload: { record }, expected_revision: expected });
      if (live.current) { draftRevs.current[key] = saved.revision; setNotice('草稿已保存在本机。'); }
    } catch (e) {
      if (e instanceof Error && e.message === 'form_draft_conflict') throw Error('草稿已在其它窗口更新，请先恢复后再保存。');
      throw e;
    }
  });

  const requestRestore = () => run(async () => {
    const rev = ++restoreRev.current, edit = editRev.current, p = platRef.current, c = bindRef.current;
    const saved = await api<DraftData>('commerce_form_draft_get', { scope: { module: 'research', form: p, case_id: c } });
    if (!live.current || rev !== restoreRev.current || edit !== editRev.current || p !== platRef.current || c !== bindRef.current) return;
    draftRevs.current[`${p}:${c}`] = saved.revision || 0;
    if (!saved.payload?.record) { setNotice('暂无已保存草稿。'); return; }
    setRestore({ saved, rev: edit, platform: p, caseId: c });
  });

  const applyRestore = () => run(async () => {
    const pending = restore, rec = pending?.saved.payload?.record;
    if (!pending || !rec || rec.platform !== platRef.current || pending.rev !== editRev.current || pending.platform !== platRef.current || pending.caseId !== bindRef.current) {
      setRestore(null); throw Error('表单已变化，请重新读取草稿。');
    }
    await api('commerce_collection_check', { record: rec });
    if (!live.current || pending.rev !== editRev.current || pending.platform !== platRef.current || pending.caseId !== bindRef.current) return;
    const cloned = structuredClone(rec); drafts.current[cloned.platform] = cloned;
    setRecord(cloned); editRev.current++; setCheck(null); setRestore(null); setNotice('已恢复草稿。');
  });

  const importFile = (file?: File) => file && run(async () => {
    if (file.size > 130000) throw Error('文件超过 130 KB 上限');
    const parsed = JSON.parse(await file.text()) as { record?: CollectionRecord } & Partial<CollectionRecord>;
    const incoming = (parsed.record || parsed) as CollectionRecord;
    await api('commerce_collection_check', { record: incoming });
    const loaded = await api<CollectionSpec>('commerce_collection_template', { platform: incoming.platform });
    if (!live.current) return;
    if (recRef.current) drafts.current[recRef.current.platform] = recRef.current;
    const merged: CollectionRecord = { ...loaded.record, ...incoming, fields: { ...loaded.record.fields } };
    for (const f of loaded.fields) merged.fields[f.key] = { ...loaded.record.fields[f.key], ...incoming.fields?.[f.key] };
    drafts.current[loaded.platform] = merged; platRef.current = loaded.platform; setPlatform(loaded.platform); setSpec(loaded); setRecord(merged);
    editRev.current++; setRestore(null); setCheck(null); setNotice('已导入资料。');
  });

  async function runCheck() {
    if (!record) return null;
    const rev = editRev.current;
    const result = await produce<CheckResult>('commerce_collection_check', { record });
    if (live.current && rev === editRev.current) setCheck(result);
    return result;
  }

  const runExport = (final: boolean) => run(async () => {
    if (!record) return;
    const snapshot = structuredClone(record), rev = editRev.current, checked = await runCheck();
    if (!checked) return;
    if (final && checked.issues.length) { setNotice('仍有缺项或待校对内容。'); return; }
    const out = await produce<ExportResult>('commerce_collection_export', { record: snapshot, final });
    if (!live.current) return;
    if (rev !== editRev.current) { setNotice('资料已修改，请重新检查后导出。'); return; }
    download(out.json, out.filename + '.json', 'application/json;charset=utf-8');
    download(out.csv, out.filename + '.csv', 'text/csv;charset=utf-8');
    setNotice(final ? '已导出经审阅资料。' : '已导出草稿与证据。');
  });

  async function runTranslate() {
    if (!record || !spec || jobId) return;
    if (!record.language.trim()) { setError('请先填写原文语言。'); return; }
    const items: { id: string; text: string }[] = [], origin = record.platform; let total = 0;
    for (const f of spec.fields) {
      const v = record.fields[f.key];
      if (f.translatable && v?.original.trim() && !v.zh.trim() && total + v.original.length <= 12000) {
        items.push({ id: f.key, text: v.original }); total += v.original.length;
      }
    }
    if (!items.length) { setError('没有待译原文，或超出单批长度。'); return; }
    const input = { language: record.language, items }, fp = JSON.stringify(input);
    if (transReq.current?.fp !== fp) transReq.current = { fp, key: newKey() };
    setJobId('提交中'); setError(''); setNotice('');
    try {
      const job = await produce<TranslationJob>('commerce_translation_start', { input, idempotency_key: transReq.current.key }, structuredClone(record));
      if (!live.current) return; setJobId(job.id);
      let cur = job; const end = Date.now() + 120000;
      while (['queued', 'running'].includes(cur.status) && Date.now() < end && live.current) {
        await new Promise(r => setTimeout(r, 1200));
        if (!live.current) return;
        cur = await api<TranslationJob>('commerce_translation_get', { job_id: job.id });
      }
      if (!live.current) return;
      if (cur.status === 'failed') transReq.current = null;
      if (cur.status !== 'completed' || !cur.result) throw Error(cur.result?.error || `翻译未完成：${job.id}`);
      const tr = cur.result, base = (platRef.current === origin ? recRef.current : drafts.current[origin]) || record;
      const nextFields = { ...base.fields }; let n = 0;
      for (const t of tr.translations) {
        const ex = nextFields[t.id], src = items.find(i => i.id === t.id);
        if (ex && src && ex.original === src.text && !ex.zh.trim()) {
          nextFields[t.id] = { ...ex, zh: t.zh, reviewed: false, translation: { job_id: job.id, model: tr.model, provider: tr.provider, translated_at: tr.translated_at, original_sha256: t.original_sha256, model_output: t.zh, model_output_sha256: t.zh_sha256, edited_by_user: false, prompt_version: tr.prompt_version, warnings: t.warnings } };
          n++;
        }
      }
      const nextRec = { ...base, fields: nextFields };
      drafts.current[origin] = nextRec;
      if (platRef.current === origin) { setRecord(nextRec); editRev.current++; setCheck(null); }
      setNotice(`已填入 ${n} 项待校对译文。`);
      if (job.artifact_handoff?.case_id) await api('commerce_organization_exchange_sync', { case_id: job.artifact_handoff.case_id });
    } catch (e) { if (live.current) setError(errorText(e)); }
    finally { if (live.current) setJobId(''); }
  }

  return (
    <div className="r-page" data-ai-page="research" data-ai-context={JSON.stringify({ filters: { platform }, ...(bindingId ? { entity: { kind: 'case', id: bindingId } } : {}) })}>
      <div className="r-page-heading">
        <div><h1>研究资料</h1><p>原文＋中文＋来源证据；译文默认待校对。</p></div>
        <div className="r-actions">
          {subView === 'checklist' && <>
            <Button disabled={busy || !record} onClick={() => void saveDraft()}>保存草稿</Button>
            <Button disabled={busy} onClick={() => void requestRestore()}>恢复草稿</Button>
          </>}
        </div>
      </div>
      <div className="r-tabs" role="group" aria-label="研究资料视图">
        <Button aria-pressed={subView === 'checklist'} onClick={() => setSubView('checklist')}>多平台调研清单</Button>
        <Button aria-pressed={subView === 'companion'} onClick={() => setSubView('companion')}>Chrome 伴侣采品收件箱</Button>
      </div>
      {subView === 'companion' ? (
        <CompanionInboxPanel
          active={active && subView === 'companion'}
          caseId={bindingId}
          cases={workspaceCases}
        />
      ) : <>
      <ErrorNotice>{error}</ErrorNotice>
      {notice && <div className="alert" role="status">{notice}</div>}

      <Panel title="关联商品工作项（选填）">
        <div className="adoption-actions">
          {cases === null ? <Button disabled={busy} onClick={() => void run(async () => { const b = await api<{ cases: OrgCase[] }>('commerce_organization_board', {}); if (live.current) setCases(b.cases || []); })}>载入工作项</Button> : (
            <label className="ui-field">交接目标
              <select id="org-binding-research" value={bindingId} disabled={busy || !!jobId} onChange={e => selectBinding(e.target.value)}>
                <option value="">不绑定</option>
                {cases.map(c => <option key={c.id} value={c.id}>{c.scope.label || c.scope.sku}</option>)}
              </select>
            </label>
          )}
        </div>
      </Panel>

      <Panel title="调研与来源证据" action={
        <div className="r-actions">
          <Button disabled={!spec || loading} onClick={() => spec && download(JSON.stringify(spec, null, 2), `commerce-${platform}-template.json`, 'application/json;charset=utf-8')}>空白模板</Button>
          <Button disabled={busy || !!jobId} onClick={() => fileRef.current?.click()}>导入 JSON</Button>
          <input ref={fileRef} id="collection-import" type="file" accept=".json,application/json" hidden aria-label="导入 JSON" onChange={e => { void importFile(e.target.files?.[0]); e.target.value = ''; }} />
        </div>
      }>
        <div className="adoption-form">
          <div className="adoption-grid">
            <label className="ui-field">采集模板<select id="collection-platform" value={platform} disabled={loading || busy || !!jobId} onChange={e => void loadTemplate(e.target.value)}>{PLATFORMS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          </div>
          {loading ? <Empty>正在加载采集模板…</Empty> : !record || !spec ? <Button onClick={() => void loadTemplate(platform)}>重新加载</Button> : <>
            <p className="adoption-notice">{spec.boundary}</p>
            <details open>
              <summary>来源与采集范围</summary>
              <div className="adoption-grid">
                {META.map(([k, label, rows]) => (
                  <label key={k} className={`ui-field ${rows ? 'adoption-wide-field' : ''}`}>{label}
                    {rows ? <textarea rows={rows} value={String(record[k] || '')} onChange={e => mutate(r => ({ ...r, [k]: e.target.value }))} /> : <input type="text" value={String(record[k] || '')} onChange={e => mutate(r => ({ ...r, [k]: e.target.value }))} />}
                  </label>
                ))}
                {record.platform !== 'research' && <>
                  <label className="ui-field">类目规则链接<input type="text" value={record.category_rules_url} onChange={e => mutate(r => ({ ...r, category_rules_url: e.target.value }))} /></label>
                  <label className="adoption-check"><input type="checkbox" checked={record.category_rules_checked} onChange={e => mutate(r => ({ ...r, category_rules_checked: e.target.checked }))} />已核对类目必填属性</label>
                </>}
              </div>
            </details>

            {spec.fields.map(f => {
              const v = record.fields[f.key] || BLANK;
              return (
                <details key={f.key} className="adoption-item" open={f.required || !!v.original}>
                  <summary>{f.label} <Badge tone={f.required ? 'blue' : 'gray'}>{f.required ? '重点' : '补充'}</Badge></summary>
                  <div className="adoption-grid">
                    <label className="ui-field">原文<textarea rows={3} value={v.original} onChange={e => setField(f.key, 'original', e.target.value)} /></label>
                    {f.translatable ? <label className="ui-field">中文译文<textarea rows={3} value={v.zh} onChange={e => setField(f.key, 'zh', e.target.value)} /></label> : <p className="adoption-notice">保留原值。</p>}
                    <label className="ui-field">证据位置<input type="text" value={v.locator} onChange={e => setField(f.key, 'locator', e.target.value)} /></label>
                    <label className="ui-field">字段来源<input type="text" value={v.source_url} onChange={e => setField(f.key, 'source_url', e.target.value)} /></label>
                    <label className="ui-field">内容性质<select value={v.kind} onChange={e => setField(f.key, 'kind', e.target.value)}>{KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
                    {f.translatable && <label className="adoption-check"><input type="checkbox" checked={v.reviewed} onChange={e => setField(f.key, 'reviewed', e.target.checked)} />已校对</label>}
                  </div>
                  {v.translation && <p className="adoption-scope">{v.translation.model} · {v.translation.job_id}{v.translation.edited_by_user ? ' · 已手改' : ''}{v.translation.warnings?.length ? ' · ' + v.translation.warnings.join('；') : ''}</p>}
                </details>
              );
            })}

            <div className="adoption-actions">
              <Button primary disabled={busy || !!jobId} onClick={() => void runTranslate()}>{jobId ? '翻译中…' : '自动翻译'}</Button>
              <Button disabled={busy} onClick={() => void run(async () => { await runCheck(); })}>完整性检查</Button>
              <Button disabled={busy} onClick={() => void runExport(false)}>导出草稿</Button>
              <Button disabled={busy} onClick={() => void runExport(true)}>导出审阅版</Button>
            </div>
            <div aria-live="polite">
              {check?.artifact_handoff && <div className={`alert ${check.artifact_handoff.status === 'saved' ? '' : 'error'}`} role="status">{check.artifact_handoff.status === 'saved' ? '产物已交接到工作项。' : '交接状态：' + (check.artifact_handoff.code || check.artifact_handoff.status)}</div>}
              {check && (check.issues.length ? <div className="alert" role="status"><strong>{check.issues.length} 项待处理</strong><ul>{check.issues.map((i, n) => <li key={n}>{i.message}</li>)}</ul></div> : <div className="alert" role="status">检查通过；来源仍需核实。</div>)}
            </div>
            {spec.references.length > 0 && <details><summary>参考资料</summary><ul>{spec.references.map(r => <li key={r.url}><a href={r.url} target="_blank" rel="noreferrer noopener">{r.title}</a> · {r.checked_on}</li>)}</ul></details>}
          </>}
        </div>
      </Panel>

      {restore && (
        <Dialog title="恢复草稿" close={() => setRestore(null)}>
          <p>将替换当前输入。保存于：{restore.saved.saved_at ? new Date(restore.saved.saved_at * 1000).toLocaleString('zh-CN') : '未记录'}</p>
          <div className="r-actions"><Button primary disabled={busy} onClick={() => void applyRestore()}>确认恢复</Button><Button onClick={() => setRestore(null)}>取消</Button></div>
        </Dialog>
      )}
      </>}
    </div>
  );
}
