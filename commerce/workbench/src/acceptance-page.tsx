import {useDeferredValue,useEffect,useRef,useState,type ChangeEvent,type FormEvent} from 'react';
import {api,errorText,newKey} from './api';
import {Badge,Button,Dialog,Empty,ErrorNotice,Panel} from './ui';
import {
  engineeringStatus,
  externalStatus,
  externalStatusTone,
  laneStatus,
  requirementSummary,
  stabilityStatus,
  visibleRequirements,
  type AcceptanceIndex,
  type AcceptanceHandoff,
  type AcceptanceHandoffImport,
  type AcceptanceHandoffPreview,
  type AcceptanceRequirement,
} from './acceptance-index-state';
import './acceptance-index.css';

function dateTime(value?: string | null) {
  if (!value) return '未记录';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', {timeZone: 'Asia/Shanghai'});
}

function localDateTime() {
  const now=new Date(),local=new Date(now.getTime()-now.getTimezoneOffset()*60000);
  return local.toISOString().slice(0,16);
}

function blankEvidence() {
  return {
    lane:'shop',
    status:'accepted' as 'accepted'|'rejected'|'partial',
    reviewer:'',
    observed_at:localDateTime(),
    valid_until:'',
    platform:'',
    store_ref:'',
    market:'',
    object_ref:'',
    environment:'',
    source_ref:'',
    source_sha256:'',
    limitations:'',
    note:'',
    confirmed:false,
  };
}

const importBlockedLabels: Record<string,string> = {
  acceptance_handoff_requirement_version_mismatch: '交接包不是按当前需求版本生成，请重新导出。',
  acceptance_handoff_records_invalid: '存在未完整或无效的外部记录，请修正后重新选择文件。',
  acceptance_handoff_no_records: '交接包还没有填写任何外部记录。',
};

export function AcceptancePage({active=true}:{active?:boolean}) {
  const [data,setData]=useState<AcceptanceIndex|null>(null);
  const [error,setError]=useState('');
  const [notice,setNotice]=useState('');
  const [loading,setLoading]=useState(false);
  const [exporting,setExporting]=useState(false);
  const [importDocument,setImportDocument]=useState<Record<string,unknown>|null>(null);
  const [importPreview,setImportPreview]=useState<AcceptanceHandoffPreview|null>(null);
  const [importing,setImporting]=useState(false);
  const [importError,setImportError]=useState('');
  const [importConfirmed,setImportConfirmed]=useState(false);
  const importFile=useRef<HTMLInputElement>(null);
  const importIntent=useRef<{signature:string;key:string}|null>(null);
  const [search,setSearch]=useState('');
  const [group,setGroup]=useState('all');
  const [selected,setSelected]=useState<AcceptanceRequirement|null>(null);
  const [evidenceFor,setEvidenceFor]=useState<AcceptanceRequirement|null>(null);
  const [evidenceDraft,setEvidenceDraft]=useState(blankEvidence);
  const [evidenceBusy,setEvidenceBusy]=useState(false);
  const [evidenceError,setEvidenceError]=useState('');
  const evidenceIntent=useRef<{signature:string;key:string}|null>(null);
  const deferredSearch=useDeferredValue(search);
  const generation=useRef(0),alive=useRef(true);

  async function load() {
    if(!active)return;
    const request=++generation.current;
    setLoading(true);setError('');
    try {
      const value=await api<AcceptanceIndex>('commerce_acceptance_index');
      if(alive.current&&request===generation.current)setData(value);
    } catch(failure) {
      if(alive.current&&request===generation.current){setData(null);setError(errorText(failure));}
    } finally {
      if(alive.current&&request===generation.current)setLoading(false);
    }
  }

  async function exportHandoff() {
    if(exporting||!data)return;
    setExporting(true);setError('');setNotice('');
    try {
      const value=await api<AcceptanceHandoff>('commerce_acceptance_handoff_export');
      if(value.schema!=='commerce-external-acceptance-handoff-v1'||value.export_is_evidence!==false||value.external_execution_allowed!==false)throw Error('acceptance_handoff_response_invalid');
      const blob=new Blob([JSON.stringify(value,null,2)+'\n'],{type:'application/json;charset=utf-8'});
      const url=URL.createObjectURL(blob),link=document.createElement('a');
      link.href=url;link.download=`commerce-external-acceptance-handoff-${new Date().toISOString().replace(/[-:]/g,'').slice(0,15)}.json`;
      link.click();setTimeout(()=>URL.revokeObjectURL(url),2000);
      setNotice(`已生成 ${value.requirements.length} 项外部取证模板；导出不表示验收通过，外部签收仍为 ${data.summary.external_signoff_recorded}/${data.summary.requirements_total}。`);
    } catch(failure) {
      setError(errorText(failure));
    } finally {
      setExporting(false);
    }
  }

  async function chooseHandoff(event:ChangeEvent<HTMLInputElement>) {
    const file=event.target.files?.[0];event.target.value='';
    if(!file)return;
    setImportError('');setImportConfirmed(false);importIntent.current=null;
    if(file.size>2*1024*1024){setImportError('交接包不能超过 2 MB。');return;}
    try {
      const parsed=JSON.parse(await file.text());
      if(!parsed||typeof parsed!=='object'||Array.isArray(parsed))throw Error('acceptance_handoff_json_invalid');
      const preview=await api<AcceptanceHandoffPreview>('commerce_acceptance_handoff_preview',{document:parsed});
      if(preview.schema!=='commerce-acceptance-handoff-preview-v1'||preview.external_execution_allowed!==false)throw Error('acceptance_handoff_preview_invalid');
      setImportDocument(parsed);setImportPreview(preview);
    } catch(failure) {
      setImportError(errorText(failure));
    }
  }

  function closeImport() {
    if(importing)return;
    setImportDocument(null);setImportPreview(null);setImportConfirmed(false);setImportError('');
  }

  async function submitImport(event:FormEvent) {
    event.preventDefault();
    if(!importDocument||!importPreview||importing)return;
    if(!importPreview.can_import){setImportError(importBlockedLabels[importPreview.blocked_reason||'']||'交接包当前不能导入。');return;}
    if(!importConfirmed){setImportError('请先确认预览中的记录来自准确外部对象和当前需求版本。');return;}
    const signature=JSON.stringify([importPreview.input_sha256,importPreview.preview_sha256]);
    if(importIntent.current?.signature!==signature)importIntent.current={signature,key:newKey()};
    setImporting(true);setImportError('');
    try {
      const result=await api<AcceptanceHandoffImport>('commerce_acceptance_handoff_import',{
        document:importDocument,
        expected_preview_sha256:importPreview.preview_sha256,
        idempotency_key:importIntent.current.key,
        confirmed:true,
      });
      if(result.schema!=='commerce-acceptance-handoff-import-v1'||result.external_execution_allowed!==false)throw Error('acceptance_handoff_import_invalid');
      importIntent.current=null;setImportDocument(null);setImportPreview(null);setImportConfirmed(false);
      setNotice(`已导入 ${result.imported_count} 条外部证据记录：${result.requirements.join('、')}。记录仍不是独立认证。`);
      await load();
    } catch(failure) {
      setImportError(errorText(failure));
    } finally {
      setImporting(false);
    }
  }

  function openEvidence(row:AcceptanceRequirement) {
    setEvidenceDraft(blankEvidence());setEvidenceError('');evidenceIntent.current=null;setEvidenceFor(row);
  }

  async function saveEvidence(event:FormEvent) {
    event.preventDefault();
    if(!evidenceFor||evidenceBusy)return;
    if(!evidenceDraft.confirmed){setEvidenceError('请先确认该记录来自准确外部对象和当前证据版本。');return;}
    const observed=new Date(evidenceDraft.observed_at),valid=evidenceDraft.valid_until?new Date(evidenceDraft.valid_until):null;
    if(Number.isNaN(observed.getTime())||(valid&&Number.isNaN(valid.getTime()))){setEvidenceError('请填写有效的观察时间和有效期。');return;}
    const payload={
      requirement_id:evidenceFor.id,
      lane:evidenceDraft.lane,
      status:evidenceDraft.status,
      reviewer:evidenceDraft.reviewer.trim(),
      observed_at:observed.toISOString(),
      valid_until:valid?valid.toISOString():null,
      scope:{
        platform:evidenceDraft.platform.trim(),
        store_ref:evidenceDraft.store_ref.trim(),
        market:evidenceDraft.market.trim(),
        object_ref:evidenceDraft.object_ref.trim(),
        environment:evidenceDraft.environment.trim(),
      },
      source_ref:evidenceDraft.source_ref.trim(),
      source_sha256:evidenceDraft.source_sha256.trim(),
      limitations:evidenceDraft.limitations.split('\n').map(value=>value.trim()).filter(Boolean),
      note:evidenceDraft.note.trim(),
      confirmed:true,
    };
    const signature=JSON.stringify(payload);
    if(evidenceIntent.current?.signature!==signature)evidenceIntent.current={signature,key:newKey()};
    setEvidenceBusy(true);setEvidenceError('');
    try {
      const value=await api<{external_signoff:string;counts_for_external_signoff:boolean;record_sha256:string}>('commerce_acceptance_evidence_record',{...payload,idempotency_key:evidenceIntent.current.key});
      evidenceIntent.current=null;
      setEvidenceFor(null);setSelected(null);
      setNotice(`外部证据已登记：${evidenceFor.id} · ${value.external_signoff}${value.counts_for_external_signoff?' · 计入外部签收':' · 不计入外部签收'}。该记录仍未独立核实。`);
      await load();
    } catch(failure) {
      setEvidenceError(errorText(failure));
    } finally {
      setEvidenceBusy(false);
    }
  }

  useEffect(()=>{
    alive.current=true;
    if(active)void load();
    return()=>{alive.current=false;generation.current++;};
  },[active]);

  if(!active)return null;
  const engineering=data?engineeringStatus(data.engineering):null;
  const stability=data?stabilityStatus(data.stability):null;
  const rows=data?visibleRequirements(data.requirements,deferredSearch,group):[];

  return <div className="r-page r-acceptance" data-ai-page="acceptance" data-ai-context={JSON.stringify({index_read_only:true,local_evidence_write_only:true,external_execution_allowed:false})}>
    <header className="r-page-heading">
      <div><h1>验收记录</h1><p>把 42 项需求的本地工程依据、稳定性窗口和真实外部签收分开核对。</p></div>
      <div className="r-actions"><Badge tone="blue">索引与本地证据</Badge><Button icon="doc" disabled={loading||exporting||importing||!data} onClick={()=>void exportHandoff()}>{exporting?'正在生成…':'导出外部验收交接包'}</Button><Button disabled={loading||exporting||importing||!data} onClick={()=>importFile.current?.click()}>导入外部证据</Button><input ref={importFile} type="file" accept="application/json,.json" hidden aria-label="选择外部验收交接包" onChange={event=>void chooseHandoff(event)}/><Button disabled={loading} onClick={()=>void load()}>{loading?'正在读取…':'刷新索引'}</Button></div>
    </header>
    <ErrorNotice>{error}</ErrorNotice>
    {importError&&!importPreview?<ErrorNotice>{importError}</ErrorNotice>:null}
    {notice?<p className="acceptance-notice" role="status">{notice}</p>:null}
    {!data?<Empty>{loading?'正在读取需求、工程回执与稳定性记录…':'统一验收索引未读到，请刷新。'}</Empty>:<>
      <dl className="acceptance-summary" aria-label="验收范围摘要">
        <div><dt>需求范围</dt><dd>{data.summary.requirements_total}</dd><p>五组稳定需求编号</p></div>
        <div><dt>本地依据</dt><dd>{data.summary.local_evidence_linked}/{data.summary.requirements_total}</dd><p>{data.source.broken_evidence_links?'存在失效源码链接':'源码与测试入口可定位'}</p></div>
        <div><dt>最近工程回执</dt><dd>{data.engineering.available?`${data.engineering.passed_gates}/${data.engineering.required_gates}`:'—'}</dd><p>{engineering?.label||'未读到回执'}{data.engineering.run_id?` · ${data.engineering.run_id}`:''}</p></div>
        <div><dt>外部签收</dt><dd>{data.summary.external_signoff_recorded}/{data.summary.requirements_total}</dd><p>工程通过不代替真实经营签收</p></div>
      </dl>

      <div className="acceptance-evidence-grid">
        <Panel title="工程与稳定性" action={<Badge tone={engineering?.tone||'gray'}>{engineering?.label||'未读到'}</Badge>}>
          <dl className="acceptance-facts">
            <div><dt>工程回执</dt><dd>{data.engineering.available?`${dateTime(data.engineering.finished_at)} · ${data.engineering.synthetic?'合成回执夹具':'本机正式回执'}`:'没有可用回执'}</dd></div>
            <div><dt>测试覆盖</dt><dd>{data.engineering.python_tests==null?'未读到':`${data.engineering.python_tests} 项 Python · ${data.engineering.python_modules||0} 模块 · ${data.engineering.frontend_tests||0} 项前端`}</dd></div>
            <div><dt>隔离状态</dt><dd>{data.engineering.available?`源码漂移 ${data.engineering.source_drift||0} · 未运行 ${data.engineering.not_run||0} · 网络拒绝 ${data.engineering.network_denials||0}`:'无法核对'}</dd></div>
            <div><dt>当前源码</dt><dd>{data.engineering.source_binding?.status==='matched'?'与回执一致':data.engineering.source_binding?.status==='changed'?`${data.engineering.source_binding.changed_files} 个文件与回执不同`:'待核对'}</dd></div>
            <div><dt>采集稳定性</dt><dd><Badge tone={stability?.tone||'gray'}>{stability?.label||'未读到'}</Badge>{data.stability.formal_acceptance?` · ${((data.stability.elapsed_seconds||0)/3600).toFixed(1)} 小时 · ${data.stability.samples||0} 样本`:''}</dd></div>
          </dl>
          <p className="r-footnote">{requirementSummary(data)}。绿色状态只说明列出的本地记录，不说明真实店铺、模型、设备或宿主已经验收。</p>
        </Panel>
        <Panel title="外部验收缺什么">
          <ul className="acceptance-lanes">
            {data.external_lanes.map(lane=><li key={lane.id}><div><strong>{lane.label}</strong><Badge tone={lane.status==='evidence_recorded'?'green':'warning'}>{laneStatus[lane.status]}</Badge></div><p>{lane.detail}</p>{lane.accepted_requirements?<p>已有 {lane.accepted_requirements} 项需求登记可计入的外部证据。</p>:null}</li>)}
          </ul>
        </Panel>
      </div>

      <section className="acceptance-index-panel" aria-labelledby="acceptance-index-heading">
        <header>
          <div><h2 id="acceptance-index-heading">逐项验收索引</h2><p>先按本地依据定位实现，再按外部边界核对真实环境证据。</p></div>
          <span className="badge gray">外部签收记录：{data.summary.external_signoff_recorded}</span>
        </header>
        <div className="acceptance-filters">
          <label className="ui-field" htmlFor="acceptance-search">查找需求<input id="acceptance-search" type="search" value={search} onChange={event=>setSearch(event.target.value)} placeholder="编号、标题、验收条件或外部边界" /></label>
          <label className="ui-field" htmlFor="acceptance-group">需求分组<select id="acceptance-group" value={group} onChange={event=>setGroup(event.target.value)}><option value="all">全部分组</option>{data.source.groups.map(item=><option key={item.id} value={item.id}>{item.label} · {data.source.group_counts[item.id]}</option>)}</select></label>
        </div>
        <p className="acceptance-result-count" role="status">显示 {rows.length} / {data.source.requirements_total} 项需求</p>
        {rows.length?<div className="acceptance-table-wrap" role="region" aria-labelledby="acceptance-index-heading" tabIndex={0}>
          <table className="acceptance-table">
            <caption className="sr-only">42 项产品需求、本地工程依据与外部签收状态</caption>
            <thead><tr><th scope="col">需求</th><th scope="col">本地依据</th><th scope="col">外部签收</th><th scope="col">核对</th></tr></thead>
            <tbody>{rows.map(row=><tr key={row.id} data-requirement-id={row.id} data-group={row.group.id}>
              <th scope="row"><div className="acceptance-requirement"><span>{row.id}</span><strong>{row.title}</strong><small>{row.priority} · {row.phase} · {row.group.label}</small></div></th>
              <td data-label="本地依据"><Badge tone={row.local_evidence_present?'blue':'danger'}>{row.local_evidence_present?`${row.evidence_links.length} 个来源入口`:'本地依据缺失'}</Badge></td>
              <td data-label="外部签收"><Badge tone={externalStatusTone[row.external_signoff]}>{externalStatus[row.external_signoff]}</Badge></td>
              <td data-label="核对"><Button aria-label={`查看 ${row.id} ${row.title} 验收依据`} onClick={()=>setSelected(row)}>查看依据</Button></td>
            </tr>)}</tbody>
          </table>
        </div>:<Empty>当前筛选下没有需求。清除关键词或选择全部分组后重试。</Empty>}
      </section>
    </>}
    {selected&&<Dialog title={`${selected.id} · ${selected.title}`} close={()=>{setSelected(null);setEvidenceFor(null);}}>
      <div className="acceptance-dialog">
        <div className="acceptance-dialog-meta"><Badge>{selected.priority}</Badge><Badge>{selected.phase}</Badge><Badge>{selected.group.label}</Badge><Badge tone={externalStatusTone[selected.external_signoff]}>{externalStatus[selected.external_signoff]}</Badge></div>
        <section><h3>需求与入口</h3><p>{selected.entry||'未记录'}</p></section>
        <section><h3>验收条件</h3><p>{selected.acceptance||'未记录'}</p></section>
        <section><h3>本地工程依据</h3><p>{selected.local_evidence||'未记录'}</p>
          {selected.evidence_links.length?<ul className="acceptance-links">{selected.evidence_links.map(link=><li key={`${link.label}:${link.path}`}><strong>{link.label}</strong><code>{link.path}</code>{!link.exists?<Badge tone="danger">入口缺失</Badge>:link.changed_since_receipt?<Badge tone="warning">源码已变更</Badge>:null}</li>)}</ul>:<Empty>没有可在本地定位的证据入口。</Empty>}
        </section>
        <section className="acceptance-external"><h3>真实外部边界</h3><p>{selected.external_boundary}</p>
          {selected.current_external_record?<div className="acceptance-current-evidence"><dl>
            <div><dt>结果</dt><dd>{externalStatus[selected.external_signoff]}</dd></div>
            <div><dt>负责人 / 观察时间</dt><dd>{selected.current_external_record.reviewer} · {dateTime(selected.current_external_record.observed_at)}</dd></div>
            <div><dt>对象范围</dt><dd>{[selected.current_external_record.scope.platform,selected.current_external_record.scope.store_ref,selected.current_external_record.scope.market,selected.current_external_record.scope.object_ref,selected.current_external_record.scope.environment].filter(Boolean).join(' · ')||'未记录'}</dd></div>
            <div><dt>来源 / SHA-256</dt><dd><code>{selected.current_external_record.source_ref}</code><code>{selected.current_external_record.source_sha256}</code></dd></div>
            <div><dt>说明</dt><dd>{selected.current_external_record.note}</dd></div>
          </dl><p className="r-footnote">这是负责人提供并确认的本地记录，仍不是独立认证；如后续结果变化，请追加新记录。</p></div>:<p className="r-footnote">本索引没有该需求的外部签收记录。外部动作仍须按对象、店铺、版本和回执单独授权与核对。</p>}
          {evidenceFor?.id===selected.id?<form className="acceptance-evidence-form" onSubmit={event=>void saveEvidence(event)} aria-label={`登记 ${selected.id} 外部验收证据`}>
            <div className="acceptance-evidence-heading"><h3>登记外部证据</h3><p>只登记已从外部对象核对的准确版本；保存后追加到本机记录，不执行平台动作。</p></div>
            {selected.id==='B02' && (selected.ozon_scope?.ready
              ? <Button type="button" disabled={evidenceBusy} onClick={()=>{
                const scope=selected.ozon_scope;
                if (scope?.ready) setEvidenceDraft(draft=>({...draft,...scope.scope,lane:'shop',confirmed:false}));
              }}>填入当前 Ozon 快照范围</Button>
              : <p>请先确认 Ozon 订单范围和库存口径。</p>)}
            <div className="acceptance-evidence-form-grid">
              <label className="ui-field">证据类别<select value={evidenceDraft.lane} onChange={event=>setEvidenceDraft({...evidenceDraft,lane:event.target.value})} disabled={evidenceBusy}>{(data?.external_lanes||[]).map(lane=><option key={lane.id} value={lane.id}>{lane.label}</option>)}</select></label>
              <label className="ui-field">核对结果<select value={evidenceDraft.status} onChange={event=>setEvidenceDraft({...evidenceDraft,status:event.target.value as typeof evidenceDraft.status})} disabled={evidenceBusy}><option value="accepted">通过</option><option value="partial">部分通过</option><option value="rejected">未通过</option></select></label>
              <label className="ui-field">负责人<input required maxLength={200} value={evidenceDraft.reviewer} onChange={event=>setEvidenceDraft({...evidenceDraft,reviewer:event.target.value})} disabled={evidenceBusy}/></label>
              <label className="ui-field">外部观察时间<input required type="datetime-local" value={evidenceDraft.observed_at} onChange={event=>setEvidenceDraft({...evidenceDraft,observed_at:event.target.value})} disabled={evidenceBusy}/></label>
              <label className="ui-field">有效至（可选）<input type="datetime-local" value={evidenceDraft.valid_until} onChange={event=>setEvidenceDraft({...evidenceDraft,valid_until:event.target.value})} disabled={evidenceBusy}/></label>
              <label className="ui-field">平台<input maxLength={200} value={evidenceDraft.platform} onChange={event=>setEvidenceDraft({...evidenceDraft,platform:event.target.value})} disabled={evidenceBusy} placeholder="例如 Ozon"/></label>
              <label className="ui-field">店铺引用<input maxLength={200} value={evidenceDraft.store_ref} onChange={event=>setEvidenceDraft({...evidenceDraft,store_ref:event.target.value})} disabled={evidenceBusy}/></label>
              <label className="ui-field">市场<input maxLength={200} value={evidenceDraft.market} onChange={event=>setEvidenceDraft({...evidenceDraft,market:event.target.value})} disabled={evidenceBusy} placeholder="例如 RU"/></label>
              <label className="ui-field">对象引用<input required maxLength={200} value={evidenceDraft.object_ref} onChange={event=>setEvidenceDraft({...evidenceDraft,object_ref:event.target.value})} disabled={evidenceBusy} placeholder="订单、SKU、会话、设备或宿主对象"/></label>
              <label className="ui-field">环境<input required maxLength={200} value={evidenceDraft.environment} onChange={event=>setEvidenceDraft({...evidenceDraft,environment:event.target.value})} disabled={evidenceBusy} placeholder="仓库、目标机、宿主版本或模型实例"/></label>
              <label className="ui-field acceptance-evidence-wide">来源引用<input required maxLength={2000} value={evidenceDraft.source_ref} onChange={event=>setEvidenceDraft({...evidenceDraft,source_ref:event.target.value})} disabled={evidenceBusy} placeholder="文件、账单、回执或平台记录的单行引用；不要填写凭据"/></label>
              <label className="ui-field acceptance-evidence-wide">来源 SHA-256<input required maxLength={64} pattern="[a-fA-F0-9]{64}" value={evidenceDraft.source_sha256} onChange={event=>setEvidenceDraft({...evidenceDraft,source_sha256:event.target.value})} disabled={evidenceBusy} placeholder="64 位十六进制摘要"/></label>
              <label className="ui-field acceptance-evidence-wide">限制（每行一条，可留空）<textarea rows={3} value={evidenceDraft.limitations} onChange={event=>setEvidenceDraft({...evidenceDraft,limitations:event.target.value})} disabled={evidenceBusy}/></label>
              <label className="ui-field acceptance-evidence-wide">核对说明<textarea required rows={4} value={evidenceDraft.note} onChange={event=>setEvidenceDraft({...evidenceDraft,note:event.target.value})} disabled={evidenceBusy} placeholder="说明核对了什么、结果与哪些字段或回执对应"/></label>
            </div>
            <label className="acceptance-evidence-confirm"><input type="checkbox" checked={evidenceDraft.confirmed} onChange={event=>setEvidenceDraft({...evidenceDraft,confirmed:event.target.checked})} disabled={evidenceBusy}/><span>我确认这是准确外部对象和当前证据版本的负责人记录；它不是独立认证，也不授权外部执行。</span></label>
            <ErrorNotice>{evidenceError}</ErrorNotice>
            <div className="r-actions"><Button type="submit" primary disabled={evidenceBusy||!evidenceDraft.confirmed}>{evidenceBusy?'正在保存…':'保存外部证据记录'}</Button><Button disabled={evidenceBusy} onClick={()=>setEvidenceFor(null)}>取消登记</Button></div>
          </form>:<div className="r-actions"><Button onClick={()=>openEvidence(selected)}>登记外部证据</Button></div>}
        </section>
      </div>
    </Dialog>}
    {importPreview&&<Dialog title="预览外部验收交接包" close={closeImport}>
      <form className="acceptance-import" onSubmit={event=>void submitImport(event)} aria-label="导入外部验收交接包">
        <div className="acceptance-dialog-meta"><Badge tone={importPreview.can_import?'green':'warning'}>{importPreview.can_import?'可以导入':'当前不可导入'}</Badge><Badge tone={importPreview.current_requirement_version?'green':'danger'}>{importPreview.current_requirement_version?'需求版本匹配':'需求版本已变化'}</Badge></div>
        <p>此预览不写数据库。只有你核对记录来源和范围并明确确认后，才会一次性追加有效记录；任一条失败会整体回滚。</p>
        <dl className="acceptance-import-summary">
          <div><dt>可导入</dt><dd>{importPreview.summary.ready_records}</dd></div>
          <div><dt>保持空白</dt><dd>{importPreview.summary.blank_records}</dd></div>
          <div><dt>无效记录</dt><dd>{importPreview.summary.invalid_records}</dd></div>
          <div><dt>问题</dt><dd>{importPreview.summary.issue_count}</dd></div>
        </dl>
        <div className="acceptance-import-hashes"><span>输入 SHA-256</span><code>{importPreview.input_sha256}</code><span>预览 SHA-256</span><code>{importPreview.preview_sha256}</code></div>
        {!importPreview.can_import&&<div className="alert error" role="alert">{importBlockedLabels[importPreview.blocked_reason||'']||'交接包当前不能导入。'}</div>}
        {importPreview.issues.length?<details open><summary>逐项问题（{importPreview.issues.length}）</summary><ul className="acceptance-import-issues">{importPreview.issues.map((issue,index)=><li key={`${issue.requirement_id||'package'}:${issue.code}:${index}`}><strong>{issue.requirement_id||'交接包'}</strong><code>{issue.code}</code></li>)}</ul></details>:null}
        {importPreview.summary.ready_records?<details><summary>将导入的记录（{importPreview.summary.ready_records}）</summary><ul className="acceptance-import-records">{importPreview.records.filter(row=>row.state==='ready').map(row=><li key={row.requirement_id}><strong>{row.requirement_id}</strong><span>{row.status} · {row.lane} · {row.reviewer}</span><small>{dateTime(row.observed_at)}</small></li>)}</ul></details>:null}
        {importPreview.can_import?<label className="acceptance-evidence-confirm"><input type="checkbox" checked={importConfirmed} onChange={event=>setImportConfirmed(event.target.checked)} disabled={importing}/><span>我核对过预览中的需求、对象范围、来源摘要、结果和负责人；这些记录仍不是独立认证，也不授权外部执行。</span></label>:null}
        <ErrorNotice>{importError}</ErrorNotice>
        <div className="r-actions"><Button type="submit" primary disabled={importing||!importPreview.can_import||!importConfirmed}>{importing?'正在原子导入…':`导入 ${importPreview.summary.ready_records} 条外部证据`}</Button><Button disabled={importing} onClick={closeImport}>取消导入</Button></div>
      </form>
    </Dialog>}
  </div>;
}
