import {useEffect,useRef,useState} from 'react';
import {api,errorText,newKey} from './api';
import {Badge,Button,Dialog,Empty,ErrorNotice,Panel} from './ui';
import './sop-library.css';

interface Fact {id:string;layer:string;content:string;status:string;effective_status:string;revision:number;sha256:string;synthetic:boolean;scope:Record<string,unknown>}
interface SOP {
  id:string;title:string;purpose:string;steps:string[];applicability:string;exclusions:string;
  owner:string;effective_from:string;effective_until:string;review_note:string;
  facts:Fact[];scope:Record<string,unknown>;synthetic:boolean;status:string;effective_status:string;
  invalid_reasons:string[];revision:number;sha256:string;
}
interface Form {title:string;purpose:string;steps:string;applicability:string;exclusions:string;owner:string;
  effective_from:string;effective_until:string;review_note:string;fact_ids:string[]}
const blank:Form={title:'',purpose:'',steps:'',applicability:'',exclusions:'',owner:'',
  effective_from:'',effective_until:'',review_note:'',fact_ids:[]};
const statusLabel:Record<string,string>={draft:'草稿',active:'已生效',scheduled:'计划生效',expired:'已过期',stale:'来源或事实已变化',withdrawn:'已撤回'};
function sopError(value:unknown){
  const code=value instanceof Error?value.message:'';
  const messages:Record<string,string>={
    sop_not_found:'找不到这条 SOP，请刷新。',
    sop_not_editable:'只有草稿可编辑；已发布 SOP 需撤回后新建。',
    sop_not_draft:'只有草稿可以发布。',
    sop_facts_not_confirmed:'请选择同范围且当前有效的已确认事实。',
    sop_facts_changed:'发布前事实已变化，请刷新并重新生成草稿。',
    sop_scope_mismatch:'所选事实不属于同一业务范围。',
    sop_revision_conflict:'SOP 已被其它窗口更新，请刷新当前版本。',
    sop_idempotency_conflict:'该请求编号已用于另一组 SOP 内容。',
    sop_publish_confirmation_required:'发布前请核对内容、适用范围与有效期并明确确认。',
    sop_withdraw_confirmation_required:'撤回前请填写原因并明确确认。',
  };
  if(messages[code])return messages[code];
  if(code.startsWith('invalid_sop_'))return 'SOP 字段不完整或日期、步骤格式无效。';
  return errorText(value);
}
function fromSop(item:SOP):Form{return {title:item.title,purpose:item.purpose,steps:item.steps.join('\n'),
  applicability:item.applicability,exclusions:item.exclusions,owner:item.owner,effective_from:item.effective_from,
  effective_until:item.effective_until,review_note:item.review_note,fact_ids:item.facts.map(fact=>fact.id)};}
function documentFrom(form:Form){return {...form,steps:form.steps.split('\n').map(step=>step.trim()).filter(Boolean)};}

export function SOPLibrary({demo}:{demo:boolean}){
  const [items,setItems]=useState<SOP[]>([]),[facts,setFacts]=useState<Fact[]>([]),[form,setForm]=useState<Form>({...blank});
  const [editing,setEditing]=useState<SOP|null>(null),[preview,setPreview]=useState<SOP|null>(null);
  const [publishSop,setPublishSop]=useState<SOP|null>(null),[withdrawSop,setWithdrawSop]=useState<SOP|null>(null);
  const [confirmed,setConfirmed]=useState(false),[reason,setReason]=useState('');
  const [busy,setBusy]=useState<''|'read'|'save'|'publish'|'withdraw'>(''),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const generation=useRef(0),intent=useRef<{fingerprint:string;key:string}|null>(null);
  async function load(){
    const request=++generation.current;setBusy('read');setError('');
    try{const [sops,memory]=await Promise.all([api<{items:SOP[]}>('commerce_sop_list',{demo,limit:100}),api<{items:Fact[]}>('commerce_memory_list',{synthetic:demo})]);if(request!==generation.current)return;setItems(sops.items);setFacts(memory.items.filter(item=>item.layer==='L2'&&item.effective_status==='confirmed'));}
    catch(failure){if(request===generation.current)setError(sopError(failure));}
    finally{if(request===generation.current)setBusy('');}
  }
  useEffect(()=>{void load();return()=>{generation.current++;};},[demo]);
  function edit(item:SOP){setEditing(item);setForm(fromSop(item));setPreview(null);setError('');setNotice('');}
  function fresh(){setEditing(null);setForm({...blank});setPreview(null);setError('');setNotice('');}
  function set(key:keyof Form,value:string|string[]){setForm(current=>({...current,[key]:value}));setNotice('');}
  function toggleFact(id:string){set('fact_ids',form.fact_ids.includes(id)?form.fact_ids.filter(value=>value!==id):[...form.fact_ids,id]);}
  async function save(){
    if(busy)return;const document=documentFrom(form);if(!document.title||!document.purpose||!document.steps.length||!document.applicability||!document.exclusions||!document.owner||!document.effective_from||!document.effective_until||!document.review_note||!document.fact_ids.length){setError('请补齐 SOP 内容、适用范围、有效期、负责人和至少一条已确认事实。');return;}
    const args={document,demo,sop_id:editing?.id,expected_revision:editing?.revision||0,confirmed:false};
    const fingerprint=JSON.stringify(args);if(intent.current?.fingerprint!==fingerprint)intent.current={fingerprint,key:newKey()};
    const request=++generation.current;setBusy('save');setError('');
    try{const value=await api<SOP>('commerce_sop_save',{...args,idempotency_key:intent.current.key});if(request!==generation.current)return;intent.current=null;setEditing(value);setPreview(value);setItems(current=>[value,...current.filter(item=>item.id!==value.id)]);setNotice('SOP 草稿已保存，尚未生效。');}
    catch(failure){if(request===generation.current)setError(sopError(failure));}
    finally{if(request===generation.current)setBusy('');}
  }
  async function publish(){
    if(busy||!publishSop)return;if(!confirmed){setError('请先明确确认当前 SOP、适用范围和有效期。');return;}
    const request=++generation.current;setBusy('publish');setError('');
    try{const value=await api<SOP>('commerce_sop_publish',{sop_id:publishSop.id,expected_revision:publishSop.revision,expected_sha256:publishSop.sha256,confirmed:true,idempotency_key:newKey()});if(request!==generation.current)return;setItems(current=>[value,...current.filter(item=>item.id!==value.id)]);setPreview(value);setEditing(value);setPublishSop(null);setConfirmed(false);setNotice(value.effective_status==='active'?'SOP 已发布并生效。':'SOP 已发布，将在生效日期后可用。');}
    catch(failure){if(request===generation.current)setError(sopError(failure));}
    finally{if(request===generation.current)setBusy('');}
  }
  async function withdraw(){
    if(busy||!withdrawSop)return;if(!confirmed||!reason.trim()){setError('请填写撤回原因并明确确认。');return;}
    const request=++generation.current;setBusy('withdraw');setError('');
    try{const value=await api<SOP>('commerce_sop_withdraw',{sop_id:withdrawSop.id,expected_revision:withdrawSop.revision,expected_sha256:withdrawSop.sha256,confirmed:true,idempotency_key:newKey(),reason:reason.trim()});if(request!==generation.current)return;setItems(current=>[value,...current.filter(item=>item.id!==value.id)]);if(editing?.id===value.id){setEditing(null);setForm({...blank});}if(preview?.id===value.id)setPreview(value);setWithdrawSop(null);setConfirmed(false);setReason('');setNotice('SOP 已撤回，历史版本和来源事实保留。');}
    catch(failure){if(request===generation.current)setError(sopError(failure));}
    finally{if(request===generation.current)setBusy('');}
  }
  const editable=!editing||editing.status==='draft';
  return <Panel title="可发布 SOP" action={<div className="r-actions"><Button disabled={!!busy} onClick={fresh}>新建 SOP</Button><Button disabled={!!busy} onClick={()=>void load()}>刷新</Button></div>}>
    <ErrorNotice>{error}</ErrorNotice><p className="r-sop-intro">只能从同一范围、当前有效的 L2 事实创建草稿。发布需再次核对步骤、适用范围、负责人和有效期；事实变化、过期或撤回后 SOP 自动失效。本页只管理本地方法，不执行任何经营动作。</p>{notice&&<p role="status">{notice}</p>}
    <div className="r-sop-layout"><aside className="r-sop-list" aria-label="已保存 SOP">{items.length?items.map(item=><button key={item.id} aria-pressed={preview?.id===item.id||editing?.id===item.id} onClick={()=>setPreview(item)}><span><strong>{item.title}</strong><small>{item.owner} · {item.effective_from} → {item.effective_until}</small></span><Badge tone={item.effective_status==='active'?'success':item.effective_status==='stale'||item.effective_status==='expired'?'warning':'gray'}>{statusLabel[item.effective_status]||item.effective_status}</Badge></button>):<Empty>{busy==='read'?'正在读取 SOP…':'当前范围尚无 SOP。'}</Empty>}</aside>
      <div className="r-sop-main">
        <form className="r-sop-form" aria-label={editing?'编辑 SOP 草稿':'新 SOP 草稿'} onSubmit={event=>{event.preventDefault();void save();}}><div className="r-sop-grid">
          <label className="ui-field">标题<input required value={form.title} disabled={!!busy||!editable} maxLength={160} onChange={event=>set('title',event.target.value)}/></label>
          <label className="ui-field">负责人<input required value={form.owner} disabled={!!busy||!editable} maxLength={160} onChange={event=>set('owner',event.target.value)}/></label>
          <label className="ui-field">生效日期<input required type="date" value={form.effective_from} disabled={!!busy||!editable} onChange={event=>set('effective_from',event.target.value)}/></label>
          <label className="ui-field">失效日期<input required type="date" value={form.effective_until} disabled={!!busy||!editable} onChange={event=>set('effective_until',event.target.value)}/></label>
          <label className="ui-field r-sop-wide">目的<textarea required value={form.purpose} disabled={!!busy||!editable} maxLength={2000} onChange={event=>set('purpose',event.target.value)}/></label>
          <label className="ui-field r-sop-wide">步骤（每行一步）<textarea required value={form.steps} disabled={!!busy||!editable} onChange={event=>set('steps',event.target.value)}/></label>
          <label className="ui-field r-sop-wide">适用范围<textarea required value={form.applicability} disabled={!!busy||!editable} maxLength={2000} onChange={event=>set('applicability',event.target.value)}/></label>
          <label className="ui-field r-sop-wide">排除事项<textarea required value={form.exclusions} disabled={!!busy||!editable} maxLength={2000} onChange={event=>set('exclusions',event.target.value)}/></label>
          <label className="ui-field r-sop-wide">审阅依据和限制<textarea required value={form.review_note} disabled={!!busy||!editable} maxLength={2000} onChange={event=>set('review_note',event.target.value)}/></label>
        </div>
        <fieldset className="r-sop-facts" disabled={!!busy||!editable}><legend>绑定已确认 L2 事实</legend>{facts.length?facts.map(fact=><label key={fact.id}><input type="checkbox" checked={form.fact_ids.includes(fact.id)} onChange={()=>toggleFact(fact.id)}/><span>{fact.content}<small>{JSON.stringify(fact.scope)} · 修订 {fact.revision}</small></span></label>):<p>当前范围没有已确认 L2 事实。</p>}</fieldset>
        {editable&&<div className="r-sop-actions"><Button type="submit" primary disabled={!!busy}>{busy==='save'?'正在保存…':editing?.status==='draft'?'保存草稿修订':'保存 SOP 草稿'}</Button>{preview?.status==='draft'&&<Button disabled={!!busy} onClick={()=>{setPublishSop(preview);setConfirmed(false);}}>审阅并发布</Button>}</div>}
        </form>
        {preview&&<section className="r-sop-preview"><header><h3>{preview.title}</h3><Badge>{statusLabel[preview.effective_status]||preview.effective_status}</Badge></header><p>{preview.purpose}</p><ol>{preview.steps.map(step=><li key={step}>{step}</li>)}</ol><dl><div><dt>适用范围</dt><dd>{preview.applicability}</dd></div><div><dt>排除事项</dt><dd>{preview.exclusions}</dd></div><div><dt>负责人</dt><dd>{preview.owner}</dd></div><div><dt>有效期</dt><dd>{preview.effective_from} → {preview.effective_until}</dd></div><div><dt>版本</dt><dd>{preview.revision} · {preview.sha256}</dd></div></dl>{preview.invalid_reasons.length>0&&<ErrorNotice>当前不可用：{preview.invalid_reasons.join('、')}</ErrorNotice>}<div className="r-sop-actions">{preview.status==='draft'&&<Button disabled={!!busy} onClick={()=>{setPublishSop(preview);setConfirmed(false);}}>审阅并发布</Button>}{preview.status!=='withdrawn'&&<Button disabled={!!busy} onClick={()=>{setWithdrawSop(preview);setConfirmed(false);setReason('');}}>撤回</Button>}{preview.status==='draft'&&<Button disabled={!!busy} onClick={()=>edit(preview)}>编辑草稿</Button>}</div></section>}
      </div>
    </div>
    {publishSop&&<Dialog title="发布本地 SOP" close={()=>{if(!busy)setPublishSop(null);}}><h3>{publishSop.title}</h3><p>{publishSop.purpose}</p><ol>{publishSop.steps.map(step=><li key={step}>{step}</li>)}</ol><p>适用于：{publishSop.applicability}</p><p>有效期：{publishSop.effective_from} → {publishSop.effective_until}</p><label className="r-sop-check"><input type="checkbox" checked={confirmed} disabled={!!busy} onChange={event=>setConfirmed(event.target.checked)}/><span>我已核对事实来源、步骤、适用范围和有效期。发布只形成本地 SOP，不执行经营动作。</span></label><div className="r-sop-actions"><Button primary disabled={!!busy||!confirmed} onClick={()=>void publish()}>{busy==='publish'?'正在发布…':'确认发布'}</Button></div></Dialog>}
    {withdrawSop&&<Dialog title="撤回本地 SOP" close={()=>{if(!busy)setWithdrawSop(null);}}><h3>{withdrawSop.title}</h3><label className="ui-field">撤回原因<textarea required value={reason} disabled={!!busy} onChange={event=>setReason(event.target.value)}/></label><label className="r-sop-check"><input type="checkbox" checked={confirmed} disabled={!!busy} onChange={event=>setConfirmed(event.target.checked)}/><span>我已核对当前 SOP。撤回后不再作为有效方法展示，历史版本与来源事实保留。</span></label><div className="r-sop-actions"><Button primary disabled={!!busy||!confirmed||!reason.trim()} onClick={()=>void withdraw()}>{busy==='withdraw'?'正在撤回…':'确认撤回'}</Button></div></Dialog>}
  </Panel>;
}
