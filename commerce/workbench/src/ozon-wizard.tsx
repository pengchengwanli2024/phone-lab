import {useMemo,useRef,useState} from 'react';
import {api,errorText} from './api';
import {Badge,Button,Empty,ErrorNotice,Panel} from './ui';
import {
  candidateSummary,issueText,parseJson,publishEnabled,publishReasons,receiptSummary,
  samples,viewArgs,viewTools,viewTitles,views,type View,
} from './ozon-wizard-state';
import {OzonWizardCalculation} from './ozon-wizard-calculation';
import './ozon-wizard.css';

type Row=Record<string,any>;
const inputLabels:Record<View,string>={
  candidates:'候选线索 JSON（三源：Ozon 热销/搜索词、国内新品、授权报表）',
  verify:'核验输入 JSON（目标 SKU、来源清单、宣称、三份准入结论）',
  content:'文案血缘 JSON（事实、宣称、各渠道字段）',
  receipt:'回执状态 JSON（店铺、SKU、审阅、提交、平台任务、导入、审核、可售）',
};
const helpText:Record<View,string>={
  candidates:'只登记你提供或获授权的线索；本页不抓取网页、不缓存、不传云模型。未知维度显示“未评估”，不生成完整总分。同源转载只保留最早一条。',
  verify:'竞品只提供对标，自己卖什么必须有本款实物与测试证据。片/对/包不得互换；峰值与通常温度、测量条件、时长分别记录。任一准入结论缺失或过期都不放行。',
  content:'每个可发布声明必须引用带证明的事实；引用未通过声明的字段会被阻断。受限词由你提供，不内置平台违禁词库。',
  receipt:'本页核对传入资料。受理、导入、审核和地区可购买记录须对应同一店铺、SKU 和任务，审核与地区记录还须匹配导入的商品 ID。',
};
const receiptStages={
  local_review:'本地审阅',ready_to_send:'待发送',sending:'发送记录',platform_accepted:'平台受理',
  import_result:'导入结果',review_result:'审核结果',sellable_in_region:'目标地区可购买性',
};
const receiptStatuses:Record<string,string>={
  missing:'缺资料',reviewed:'已审阅',pending:'待完成',approved:'已通过',not_sent:'尚未发送',sent_once:'已发送一次',
  failed:'失败',unknown:'待核对',scope_mismatch:'范围不符',accepted:'已受理',completed:'已完成',partial:'部分完成',
  rejected:'未通过',purchasable:'记录为可购买',out_of_stock:'记录为缺货',not_listed:'记录为未上架',
};

function Outcome({view,result}:{view:View;result:Row|null}){
  if(!result)return <Empty>填写后点“运行检查”。本页只读，不写店铺。</Empty>;
  if(view==='candidates'){
    const summary=candidateSummary(result);
    return <>
      <p className="r-oz-summary"><Badge tone={result.status==='READY_FOR_REVIEW'?'success':'warning'}>{result.status}</Badge> {summary.label}</p>
      <div className="r-table-wrap"><table className="data-table"><caption className="sr-only">候选池</caption><thead><tr><th scope="col">线索</th><th scope="col">来源</th><th scope="col">得分</th><th scope="col">覆盖率</th><th scope="col">许可</th></tr></thead>
      <tbody>{result.candidates.map((c:Row)=><tr key={c.id}><th scope="row">{c.title_ru}<small>{c.region} · {c.unit} · 采集 {c.collected_at}</small></th>
        <td>{c.source}{c.domestic_only?<small>国内线索，不能替代俄区需求</small>:null}</td>
        <td>{c.score.score==null?<Badge tone="gray">未评估</Badge>:<>{c.score.score}<small>{c.score.status}</small></>}</td>
        <td>{Math.round(c.score.coverage*100)}%{c.score.missing_dimensions.length?<small>缺 {c.score.missing_dimensions.length} 项</small>:null}</td>
        <td>{c.license_scope}{c.license_blocked_for_external_use?<Badge tone="danger">不可外用</Badge>:null}{c.license_warnings.map((w:string)=><small key={w}>{w}</small>)}</td></tr>)}</tbody></table></div>
      {result.deduplicated.length>0&&<p className="r-footnote">重复合并：{result.deduplicated.map((d:Row)=>`${d.dropped_id} → ${d.kept_id}`).join('、')}（只算一次）</p>}
    </>;
  }
  if(view==='verify'){
    const reasons=publishReasons(result), enabled=publishEnabled(result);
    return <>
      <p className="r-oz-summary"><Badge tone={enabled?'success':'danger'}>{result.status}</Badge> 外部发布按钮：{enabled?'可用':'已禁用'}</p>
      {reasons.length>0&&<ul className="r-oz-issues">{reasons.map((r,i)=><li key={i}><Badge tone="warning">阻断</Badge> {r}</li>)}</ul>}
      <div className="r-table-wrap"><table className="data-table"><caption className="sr-only">来源与冲突</caption><thead><tr><th scope="col">维度</th><th scope="col">冲突</th><th scope="col">来源</th></tr></thead>
      <tbody>{result.conflicts.length===0?<tr><td colSpan={3}>未发现规格/变体/跨品类冲突</td></tr>:result.conflicts.map((c:Row,i:number)=><tr key={i}><th scope="row">{c.dimension||c.code}</th><td>{c.message}</td><td>{c.source_ids.join('、')}</td></tr>)}</tbody></table></div>
      <h3>宣称核对</h3>
      <ul className="r-oz-list">{(result.claims||[]).map((c:Row)=><li key={c.id}><strong>{c.id}</strong> {c.statement} <Badge tone={c.status==='allowed'?'success':'danger'}>{c.status}</Badge><small>{c.diagnostic}</small></li>)}</ul>
      <h3>三份准入结论</h3>
      <ul className="r-oz-list">{['saleable','importable','shippable'].map(k=>{const g=result.admission_gates[k];return <li key={k}><strong>{g.label}</strong> <Badge tone={g.ready?'success':'danger'}>{g.ready?'已放行':'未放行'}</Badge><small>{g.ready?'':g.action_required}</small></li>;})}</ul>
    </>;
  }
  if(view==='content'){
    return <>
      <p className="r-oz-summary"><Badge tone={result.status==='PASS'?'success':'warning'}>{result.status}</Badge> 可追溯声明 {result.counts.claims_passed}/{result.counts.claims} · 就绪字段 {result.counts.fields_ready}/{result.counts.fields}</p>
      <ul className="r-oz-list">{result.claims.map((c:Row)=><li key={c.id}><strong>{c.id}</strong> <Badge tone={c.audit_status==='passed'?'success':'danger'}>{c.audit_status}</Badge>{c.reasons.length?<small>{c.reasons.map((r:Row)=>r.code).join('、')}</small>:null}</li>)}</ul>
      <h3>字段</h3>
      <ul className="r-oz-list">{result.fields.map((f:Row)=><li key={f.channel+f.id}><strong>{f.channel} · {f.id}</strong> <Badge tone={f.status==='ready'?'success':f.status==='warning'?'warning':'danger'}>{f.status}</Badge>{f.blocking.length?<small>{f.blocking.map((b:Row)=>b.code).join('、')}</small>:null}</li>)}</ul>
    </>;
  }
  const summary=receiptSummary(result), observed=result.sellability_evidence;
  return <>
    <p className="r-oz-summary"><Badge tone={summary.sellable?'success':'warning'}>{summary.sellable?'地区证据匹配':'可购买性待核对'}</Badge> {summary.label}</p>
    <p className="r-footnote">结果基于输入资料，当前平台状态需另行核对。</p>
    <ol className="r-oz-states">{Object.entries(receiptStages).map(([key,label])=>{
      const stage=result.states[key];
      return <li key={key}><strong>{label}</strong> <Badge tone={stage.blocked_reason?'danger':stage.state==='missing'?'gray':'blue'}>{receiptStatuses[stage.state]||stage.state}</Badge><small>{stage.detail}</small>
        {key==='sellable_in_region'&&observed&&<small>{observed.region} · 商品 {observed.product_id} · <time dateTime={observed.observed_at}>{new Date(observed.observed_at).toLocaleString()}</time> · 来源 {observed.source_ref}</small>}
      </li>;
    })}</ol>
  </>;
}

/** Ozon selection→listing wizard: four read-only views over five backend tools. No store writes. */
export function OzonWizard({active=true}:{active?:boolean}){
  const [view,setView]=useState<View>('candidates');
  const [drafts,setDrafts]=useState<Record<View,string>>(()=>({candidates:'',verify:'',content:'',receipt:''}));
  const [results,setResults]=useState<Partial<Record<View,Row>>>({});
  const [errors,setErrors]=useState<Partial<Record<View,string>>>({});
  const [busy,setBusy]=useState(false),[sample,setSample]=useState<Partial<Record<View,boolean>>>({});
  const version=useRef(0);
  const draft=drafts[view],result=results[view]||null;
  const setDraft=(text:string)=>{
    setDrafts(all=>({...all,[view]:text}));
    if(view==='receipt'&&text!==draft){
      setResults(all=>({...all,receipt:undefined}));
      setSample(all=>({...all,receipt:false}));
    }
  };
  const fill=()=>{setDraft(JSON.stringify(samples[view],null,2));setSample(all=>({...all,[view]:true}));setErrors(all=>({...all,[view]:''}));};
  const clear=()=>{setDraft('');setSample(all=>({...all,[view]:false}));setResults(all=>({...all,[view]:undefined}));setErrors(all=>({...all,[view]:''}));};
  async function run(){
    if(busy)return;const request=++version.current,current=view;
    setErrors(all=>({...all,[current]:''}));
    let input:unknown;
    try{input=parseJson(drafts[current],inputLabels[current]);}
    catch(failure){setErrors(all=>({...all,[current]:failure instanceof Error?failure.message:'输入无法解析'}));return;}
    setBusy(true);
    try{
      const value=await api<Row>(viewTools[current],viewArgs(current,input));
      if(request===version.current)setResults(all=>({...all,[current]:value}));
    }catch(failure){if(request===version.current){const code=failure instanceof Error?failure.message:'';setErrors(all=>({...all,[current]:issueText(code)||errorText(failure)}));}}
    finally{if(request===version.current)setBusy(false);}
  }
  const tabList=useMemo(()=>views.map(id=><Button key={id} aria-pressed={view===id} onClick={()=>setView(id)}>{viewTitles[id]}</Button>),[view]);
  return <div className="r-page r-oz-wizard" data-ai-page="listing" data-ai-context={JSON.stringify({view,read_only:true,external_execution_allowed:false})}>
    <div className="r-page-heading"><div><h1>Ozon 选品到上架</h1><p>一条流程、三条证据链：机会证据回答值不值得查，商品证据回答卖什么，平台回执回答走到哪一步。本页全部只读，不写店铺。</p></div></div>
    <div className="r-tabs" role="group" aria-label="向导视图">{tabList}</div>
    <Panel title={viewTitles[view]} action={<div className="r-actions"><Button onClick={fill} disabled={view==='receipt'&&busy}>填入合成示例</Button><Button onClick={clear} disabled={busy}>清空</Button></div>}>
      <p className="r-footnote">{helpText[view]}</p>
      <ErrorNotice>{errors[view]}</ErrorNotice>
      <form className="r-oz-form" onSubmit={e=>{e.preventDefault();void run();}}>
        {/* The fieldset stays enabled and the textarea becomes read-only: disabling a focused
            control would move focus to the body and lose the operator's place on every receipt. */}
        <fieldset aria-busy={busy}><legend className="sr-only">{viewTitles[view]}输入</legend>
          <label className="ui-field">{inputLabels[view]}
            <textarea id={'ozon-input-'+view} rows={12} spellCheck={false} readOnly={busy} value={draft} onChange={e=>setDraft(e.target.value)} aria-describedby={'ozon-help-'+view}/>
          </label>
          <small id={'ozon-help-'+view} className="r-oz-help">{sample[view]?'当前为合成示例，结果不代表任何店铺。':'粘贴 JSON；字段说明见本页上方提示。'}</small>
          <div className="r-actions"><Button primary type="submit" aria-busy={busy} aria-disabled={busy}>{busy?'检查中…':'运行检查'}</Button></div>
        </fieldset>
      </form>
      <section className="r-oz-outcome" aria-live="polite" aria-label="检查结果"><Outcome view={view} result={result}/></section>
    </Panel>
    <OzonWizardCalculation kind="branch" visible={view==='verify'}/>
    <OzonWizardCalculation kind="retro" visible={view==='receipt'}/>
  </div>;
}
