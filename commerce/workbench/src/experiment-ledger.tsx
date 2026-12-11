import {useEffect,useRef,useState,type FormEvent} from 'react';
import {api,errorText,newKey} from './api';
import {Badge,Button,Empty,ErrorNotice,Panel} from './ui';
import './experiment-ledger.css';

type Status='draft'|'frozen';
interface Design {
  subject:string;case_id:string|null;platform:string;market:string;store_ref:string;
  hypothesis:string;primary_metric:string;changed_variable:string;higher_is_better:boolean;
  baseline_label:string;variant_label:string;audience:string;planned_start:string;planned_end:string;
  min_sample_per_arm:number;budget_cap:number|null;budget_currency:string|null;source_ref:string;
}
interface Observation {
  id:string;stage:'baseline'|'variant';trials:number;successes:number;period_start:string;
  period_end:string;source_ref:string;external_interference:string[];budget_spent:number|null;
}
interface Evaluation {
  status:'HOLD'|'EVALUATED';evidence_complete:boolean;blocking_reasons:string[];
  decision_ready?:boolean;evaluation?:Record<string,any>;aggregate?:Record<string,{trials:number;successes:number}>;
  source_sha256?:string;assumptions?:string[];
}
interface Experiment {
  id:string;demo:boolean;status:Status;revision:number;design:Design;design_sha256:string;
  observations:Observation[];evaluation:Evaluation;updated_at:string;frozen_at:string|null;
  case_binding?:{reason?:string;snapshot?:{sha256:string;sku?:string}|null};
}
interface ExperimentList {items:Experiment[];mode:string;notice:string}
interface CaseOption {id:string;name:string;platform?:string;market?:string;store_ref?:string|null;synthetic:boolean}

const blank:Design={subject:'',case_id:null,platform:'ozon',market:'RU',store_ref:'',hypothesis:'',
  primary_metric:'',changed_variable:'',higher_is_better:true,baseline_label:'基线',variant_label:'变体',
  audience:'',planned_start:'',planned_end:'',min_sample_per_arm:100,budget_cap:null,budget_currency:null,
  source_ref:''};
const blankObservation={stage:'baseline',trials:'',successes:'',period_start:'',period_end:'',source_ref:'',interference:'',budget_spent:''};

const statusLabel:Record<string,string>={draft:'草稿',frozen:'设计已冻结'};
const reasonLabel:Record<string,string>={experiment_not_frozen:'实验尚未冻结',missing_baseline:'缺少基线观测',
  missing_variant:'缺少变体观测',budget_spent_unknown:'预算支出未知',EXTERNAL_INTERFERENCE:'存在外部干扰',
  BUDGET_CAP_EXCEEDED:'预算超限',CONFOUNDED:'同时改动多个变量'};
const outcomeLabel:Record<string,string>={VARIANT_FAVORED:'变体达到预设阈值',BASELINE_FAVORED:'基线达到预设阈值',
  NO_DETECTED_DIFFERENCE:'未发现达到阈值的差异',INCONCLUSIVE:'无法下结论',CONFOUNDED:'多个变量同时改动'};

export function surfaceError(failure:unknown){
  const code=failure instanceof Error?failure.message:'';
  if(code.startsWith('invalid_experiment_'))return '实验字段格式或范围不正确，请核对必填项、日期和样本数。';
  return errorText(failure);
}

function resultReason(code:string) { return code.startsWith('experiment_case_') ? errorText(new Error(code)) : reasonLabel[code] || code; }

function valueOrNull(value:string){return value.trim()?value.trim():null;}
function designValue(form:Design):Design{
  return {...form,min_sample_per_arm:Number(form.min_sample_per_arm||0),
    budget_cap:form.budget_cap===null||String(form.budget_cap).trim()===''?null:Number(form.budget_cap),
    budget_currency:form.budget_cap===null||String(form.budget_cap).trim()===''?null:(form.budget_currency||'CNY').toUpperCase()};
}
export function designProblem(value:Design){
  if(!value.subject||!value.store_ref||!value.hypothesis||!value.primary_metric||!value.changed_variable||
    !value.audience||!value.planned_start||!value.planned_end||!value.source_ref)return '请补齐实验对象、单一变量、假设、受众、期间和来源。';
  if(value.planned_end<value.planned_start)return '计划结束日期不能早于开始日期。';
  if(!Number.isInteger(value.min_sample_per_arm)||value.min_sample_per_arm<30)return '每组最少样本须为不少于30的整数。';
  if(value.budget_cap!==null&&(!Number.isFinite(value.budget_cap)||value.budget_cap<0))return '预算上限须为非负数。';
  if((value.budget_cap===null)!==(!value.budget_currency))return '预算上限与币种需同时填写。';
  return '';
}
function replaceItem(items:Experiment[]|null,value:Experiment){
  return [value,...(items||[]).filter(item=>item.id!==value.id)].sort((left,right)=>right.updated_at.localeCompare(left.updated_at));
}

function DesignFields({form,set,disabled,cases,selectCase}:{form:Design;set:(key:keyof Design,value:any)=>void;disabled:boolean;cases:CaseOption[];selectCase:(value:string)=>void}){
  return <div className="r-exp-form-grid">
    <label className="ui-field">实验对象<input required value={form.subject} disabled={disabled} maxLength={200} onChange={e=>set('subject',e.target.value)} placeholder="商品、SKU 或明确对象"/></label>
    <label className="ui-field">商品工作项（可选）<select value={form.case_id||''} disabled={disabled} onChange={e=>selectCase(e.target.value)}><option value="">不绑定具体工作项</option>{cases.map(item=><option key={item.id} value={item.id}>{item.name} · {[item.platform,item.market].filter(Boolean).join(' / ')}</option>)}{form.case_id&&!cases.some(item=>item.id===form.case_id)&&<option value={form.case_id}>原工作项身份已变化，请重新选择</option>}</select></label>
    <label className="ui-field">平台<select value={form.platform} disabled={disabled} onChange={e=>set('platform',e.target.value)}>{['ozon','tiktok','amazon','mercado','temu','other'].map(value=><option key={value} value={value}>{value}</option>)}</select></label>
    <label className="ui-field">市场<input required value={form.market} disabled={disabled} maxLength={20} onChange={e=>set('market',e.target.value)}/></label>
    <label className="ui-field">店铺引用<input required value={form.store_ref} disabled={disabled} maxLength={200} onChange={e=>set('store_ref',e.target.value)}/></label>
    <label className="ui-field">主要指标<input required value={form.primary_metric} disabled={disabled} maxLength={64} onChange={e=>set('primary_metric',e.target.value)} placeholder="例如：转化率"/></label>
    <label className="ui-field">唯一改动变量<input required value={form.changed_variable} disabled={disabled} maxLength={120} onChange={e=>set('changed_variable',e.target.value)} placeholder="例如：主图"/></label>
    <label className="ui-field">指标方向<select value={String(form.higher_is_better)} disabled={disabled} onChange={e=>set('higher_is_better',e.target.value==='true')}><option value="true">越高越好</option><option value="false">越低越好</option></select></label>
    <label className="ui-field">基线名称<input required value={form.baseline_label} disabled={disabled} maxLength={120} onChange={e=>set('baseline_label',e.target.value)}/></label>
    <label className="ui-field">变体名称<input required value={form.variant_label} disabled={disabled} maxLength={120} onChange={e=>set('variant_label',e.target.value)}/></label>
    <label className="ui-field">计划开始<input required type="date" value={form.planned_start} disabled={disabled} onChange={e=>set('planned_start',e.target.value)}/></label>
    <label className="ui-field">计划结束<input required type="date" value={form.planned_end} disabled={disabled} onChange={e=>set('planned_end',e.target.value)}/></label>
    <label className="ui-field">每组最少样本<input required type="number" min={30} step={1} value={form.min_sample_per_arm} disabled={disabled} onChange={e=>set('min_sample_per_arm',Number(e.target.value))}/></label>
    <label className="ui-field">预算上限（可选）<input type="number" min={0} step="0.01" value={form.budget_cap??''} disabled={disabled} onChange={e=>set('budget_cap',e.target.value===''?null:Number(e.target.value))}/></label>
    <label className="ui-field">预算币种<input value={form.budget_currency||''} disabled={disabled||form.budget_cap===null} maxLength={8} onChange={e=>set('budget_currency',valueOrNull(e.target.value))}/></label>
    <label className="ui-field r-exp-wide">研究假设<textarea required value={form.hypothesis} disabled={disabled} maxLength={1000} onChange={e=>set('hypothesis',e.target.value)}/></label>
    <label className="ui-field r-exp-wide">受众与比较方式<textarea required value={form.audience} disabled={disabled} maxLength={500} onChange={e=>set('audience',e.target.value)} placeholder="谁会进入基线或变体、如何避免重叠与同期干扰"/></label>
    <label className="ui-field r-exp-wide">设计来源<textarea required value={form.source_ref} disabled={disabled} maxLength={2000} onChange={e=>set('source_ref',e.target.value)} placeholder="研究记录、素材版本、平台导出或文件行号"/></label>
  </div>;
}

function Result({experiment}:{experiment:Experiment}){
  const evaluation=experiment.evaluation;
  if(evaluation.status==='HOLD')return <div className="r-exp-result"><Badge tone="warning">待补证据</Badge><p>{evaluation.blocking_reasons.map(resultReason).join('、')||'尚不能评估'}</p></div>;
  const result=evaluation.evaluation||{};
  return <div className="r-exp-result">
    <p><Badge tone={evaluation.decision_ready?'success':'warning'}>{evaluation.decision_ready?'可提交人工决策':'暂不可直接决策'}</Badge> <strong>{outcomeLabel[result.outcome]||'结论待核对'}</strong> · {result.reason}</p>
    <dl><div><dt>{experiment.design.baseline_label}</dt><dd>{evaluation.aggregate?.baseline.successes} / {evaluation.aggregate?.baseline.trials}</dd></div><div><dt>{experiment.design.variant_label}</dt><dd>{evaluation.aggregate?.variant.successes} / {evaluation.aggregate?.variant.trials}</dd></div><div><dt>双侧 95% z 值</dt><dd>{result.z_score??'—'}</dd></div></dl>
    {evaluation.blocking_reasons.length>0&&<p className="r-exp-warning">限制：{evaluation.blocking_reasons.map(resultReason).join('、')}</p>}
    <details><summary>结果口径与来源版本</summary><ul>{(evaluation.assumptions||[]).map(note=><li key={note}>{note}</li>)}</ul><code>{evaluation.source_sha256}</code></details>
  </div>;
}

export function ExperimentLedger({demo}:{demo:boolean}){
  const [items,setItems]=useState<Experiment[]|null>(null),[detail,setDetail]=useState<Experiment|null>(null),[form,setForm]=useState<Design>({...blank});
  const [cases,setCases]=useState<CaseOption[]>([]),[caseError,setCaseError]=useState('');
  const [busy,setBusy]=useState<''|'read'|'save'|'freeze'|'observe'>(''),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const [freezeConfirmed,setFreezeConfirmed]=useState(false);
  const [observation,setObservation]=useState(blankObservation);
  const generation=useRef(0),intent=useRef<{fingerprint:string;key:string}|null>(null);
  const draftChanged=detail?.status==='draft'&&Object.entries(designValue(form)).some(([key,value])=>detail.design[key as keyof Design]!==value);
  async function load(selectedId?:string){
    const request=++generation.current;setBusy('read');setError('');
    try{
      const list=await api<ExperimentList>('commerce_experiment_list',{demo,limit:50});
      if(request!==generation.current)return;
      setItems(list.items);
      const found=selectedId?await api<Experiment>('commerce_experiment_get',{demo,experiment_id:selectedId}):null;
      if(request!==generation.current)return;
      if(found){if(found.demo!==demo)throw Error('experiment_not_found');if(found.id!==detail?.id)setObservation(blankObservation);setDetail(found);setForm({...found.design});setFreezeConfirmed(false);}
    }catch(failure){if(request===generation.current){setError(surfaceError(failure));setItems(null);setDetail(null);}}
    finally{if(request===generation.current)setBusy('');}
  }
  useEffect(()=>{
    void load();
    let live=true;setCaseError('');
    api<{items:CaseOption[]}>('commerce_workspace_list',{include_store_ref:true}).then(value=>{if(live)setCases((value.items||[]).filter(item=>item.synthetic===demo));},()=>{if(live){setCases([]);setCaseError('商品工作项未完整读到；仍可保存未绑定实验，或刷新后选择准确对象。');}});
    return()=>{live=false;generation.current++;};
  },[demo]);
  function fresh(){setDetail(null);setForm({...blank});setObservation(blankObservation);setFreezeConfirmed(false);setError('');setNotice('');}
  function set(key:keyof Design,value:any){setForm(current=>({...current,[key]:value}));setFreezeConfirmed(false);setNotice('');}
  function selectCase(value:string){
    const selected=cases.find(item=>item.id===value);
    setForm(current=>({...current,case_id:value||null,...(selected?{subject:current.subject||selected.name,platform:selected.platform||current.platform,market:selected.market||current.market,store_ref:selected.store_ref||current.store_ref}:{})}));
    setError('');setFreezeConfirmed(false);setNotice('');
  }
  async function save(){
    if(busy)return;const value=designValue(form),problem=designProblem(value);if(problem){setError(problem);return;}
    const request=++generation.current,payload={design:value,demo,experiment_id:detail?.id,expected_revision:detail?.revision||0,confirmed:false};
    const fingerprint=JSON.stringify(payload);if(intent.current?.fingerprint!==fingerprint)intent.current={fingerprint,key:newKey()};
    setBusy('save');setError('');setNotice('');
    try{const saved=await api<Experiment>('commerce_experiment_save',{...payload,idempotency_key:intent.current.key});if(request!==generation.current)return;intent.current=null;setDetail(saved);setItems(current=>replaceItem(current,saved));setForm({...saved.design});setNotice('实验草稿已保存；核对后冻结设计。');}
    catch(failure){if(request===generation.current)setError(surfaceError(failure));}
    finally{if(request===generation.current)setBusy('');}
  }
  async function freeze(){
    if(busy||!detail||detail.status!=='draft'||detail.case_binding?.reason||draftChanged)return;if(!freezeConfirmed){setError('请先明确确认冻结当前设计与期间。');return;}
    const request=++generation.current;setBusy('freeze');setError('');
    try{const value=await api<Experiment>('commerce_experiment_freeze',{experiment_id:detail.id,demo,expected_revision:detail.revision,idempotency_key:newKey(),confirmed:true});if(request===generation.current){setDetail(value);setItems(current=>replaceItem(current,value));setNotice('实验设计已冻结。现在可以从明确来源录入基线与变体观测。');}}
    catch(failure){if(request===generation.current)setError(surfaceError(failure));}
    finally{if(request===generation.current)setBusy('');}
  }
  async function observe(event:FormEvent){
    event.preventDefault();if(busy||!detail||detail.status!=='frozen'||detail.case_binding?.reason)return;
    const args={experiment_id:detail.id,demo,stage:observation.stage,trials:Number(observation.trials),successes:Number(observation.successes),period_start:observation.period_start,period_end:observation.period_end,source_ref:observation.source_ref,external_interference:observation.interference.split(/\n/).map(v=>v.trim()).filter(Boolean),...(detail.design.budget_cap!==null?{budget_spent:observation.budget_spent===''?null:Number(observation.budget_spent)}:{}),expected_revision:detail.revision};
    const fingerprint=JSON.stringify(args);if(intent.current?.fingerprint!==fingerprint)intent.current={fingerprint,key:newKey()};
    const request=++generation.current;setBusy('observe');setError('');
    try{const value=await api<Experiment>('commerce_experiment_observe',{...args,idempotency_key:intent.current.key});if(request!==generation.current)return;intent.current=null;setDetail(value);setItems(current=>replaceItem(current,value));setNotice('观察记录已保存；评估会按当前冻结设计和全部已录观察重算。');setObservation({...blankObservation,stage:observation.stage==='baseline'?'variant':'baseline'});}
    catch(failure){if(request===generation.current)setError(surfaceError(failure));}
    finally{if(request===generation.current)setBusy('');}
  }
  const frozen=detail?.status==='frozen';
  const bindingIssue=detail?.case_binding?.reason,binding=detail?.case_binding?.snapshot;
  return <Panel title="可追踪增长实验" action={<div className="r-actions"><Button disabled={!!busy} onClick={fresh}>新建实验</Button><Button disabled={!!busy} onClick={()=>void load(detail?.id)}>刷新记录</Button></div>}>
    <ErrorNotice>{error||caseError}</ErrorNotice><p className="r-exp-intro">先冻结单一变量、受众、计划期间和最少样本，再录入有来源的期间观测。结果只用于人工判断，不自动调价、改广告或发布；预算未知、外部干扰和期间重叠会阻止直接决策。</p>{notice&&<p role="status">{notice}</p>}
    <div className="r-exp-layout">
      <aside className="r-exp-list" aria-label="已保存增长实验">{busy==='read'&&!items?<Empty>正在读取实验…</Empty>:items?.length?items.map(item=><button key={item.id} aria-pressed={item.id===detail?.id} onClick={()=>void load(item.id)}><span><strong>{item.design.subject}</strong><small>{item.design.platform} · {item.design.market} · {item.design.changed_variable}</small></span><Badge>{statusLabel[item.status]}</Badge></button>):<Empty>当前模式尚无增长实验。</Empty>}</aside>
      <div className="r-exp-main">
        <form className="r-exp-design" aria-label={detail?'实验设计':'新增长实验'} onSubmit={event=>{event.preventDefault();void save();}}>
          <h3>{detail?detail.design.subject:'新增长实验'}</h3>
          <DesignFields form={form} set={set} disabled={!!busy||frozen} cases={cases} selectCase={selectCase}/>
          {!frozen&&<div className="r-exp-actions"><Button type="submit" primary disabled={!!busy}>{busy==='save'?'正在保存…':detail?'保存草稿修订':'保存实验草稿'}</Button></div>}
        </form>
        {bindingIssue&&!frozen&&<p role="status">{resultReason(bindingIssue)} 请重新保存草稿。</p>}
        {detail&&detail.status==='draft'&&!bindingIssue&&<form className="r-exp-freeze" onSubmit={event=>{event.preventDefault();void freeze();}} aria-label="冻结实验设计"><label className="r-exp-check"><input type="checkbox" required checked={freezeConfirmed} disabled={!!busy||draftChanged} onChange={event=>setFreezeConfirmed(event.target.checked)}/><span>我已核对对象、单一变量、受众、期间、样本和预算；冻结后不再修改原设计。</span></label><div className="r-exp-actions"><Button type="submit" primary disabled={!!busy||!freezeConfirmed||draftChanged}>{busy==='freeze'?'正在冻结…':draftChanged?'保存后可冻结':'冻结当前设计'}</Button></div></form>}
        {frozen&&<>
          <div className="r-exp-frozen-meta"><Badge>设计已冻结</Badge><span>设计 SHA：{detail.design_sha256}</span></div>
          {binding&&<p className="r-exp-frozen-meta">原商品 {binding.sku||'—'} · 绑定 SHA {binding.sha256}</p>}
          {!bindingIssue&&<form className="r-exp-observe" aria-label="录入实验观察" onSubmit={observe}>
            <h3>追加观察</h3><div className="r-exp-form-grid">
              <label className="ui-field">实验臂<select value={observation.stage} disabled={!!busy} onChange={event=>setObservation({...observation,stage:event.target.value})}><option value="baseline">{detail.design.baseline_label}</option><option value="variant">{detail.design.variant_label}</option></select></label>
              <label className="ui-field">样本数<input required type="number" min={0} step={1} value={observation.trials} disabled={!!busy} onChange={event=>setObservation({...observation,trials:event.target.value})}/></label>
              <label className="ui-field">达成数<input required type="number" min={0} step={1} value={observation.successes} disabled={!!busy} onChange={event=>setObservation({...observation,successes:event.target.value})}/></label>
              <label className="ui-field">观察开始<input required type="date" value={observation.period_start} disabled={!!busy} onChange={event=>setObservation({...observation,period_start:event.target.value})}/></label>
              <label className="ui-field">观察结束<input required type="date" value={observation.period_end} disabled={!!busy} onChange={event=>setObservation({...observation,period_end:event.target.value})}/></label>
              {detail.design.budget_cap!==null&&<label className="ui-field">本期间实际支出（{detail.design.budget_currency}）<input required type="number" min={0} step="0.01" value={observation.budget_spent} disabled={!!busy} onChange={event=>setObservation({...observation,budget_spent:event.target.value})}/></label>}
              <label className="ui-field r-exp-wide">数据来源<input required maxLength={2000} value={observation.source_ref} disabled={!!busy} onChange={event=>setObservation({...observation,source_ref:event.target.value})} placeholder="平台导出、报表期间、文件行号或人工核对记录"/></label>
              <label className="ui-field r-exp-wide">外部干扰（每行一条，可留空）<textarea value={observation.interference} disabled={!!busy} onChange={event=>setObservation({...observation,interference:event.target.value})} placeholder="例如：平台大促、断货、竞品降价、统计口径变化"/></label>
            </div><div className="r-exp-actions"><Button type="submit" primary disabled={!!busy}>{busy==='observe'?'正在保存…':'保存观察并重算'}</Button></div>
          </form>}
          <Result experiment={detail}/>
          {detail.observations.length?<div className="r-table-wrap"><table className="data-table"><caption>已保存观察</caption><thead><tr><th>实验臂</th><th>期间</th><th>样本 / 达成</th><th>来源与干扰</th></tr></thead><tbody>{detail.observations.map(row=><tr key={row.id}><td>{row.stage==='baseline'?detail.design.baseline_label:detail.design.variant_label}</td><td>{row.period_start} → {row.period_end}</td><td>{row.successes} / {row.trials}</td><td>{row.source_ref}{row.external_interference.length?<small>干扰：{row.external_interference.join('、')}</small>:null}</td></tr>)}</tbody></table></div>:<Empty>冻结后尚无观察记录。</Empty>}
        </>}
      </div>
    </div>
  </Panel>;
}
