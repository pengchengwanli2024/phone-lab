import {useEffect,useRef,useState} from 'react';
import {api,errorText,newKey} from './api';
import {Badge,Button,ErrorNotice} from './ui';
import {downloadListingDocument} from './listing-release-history';
interface SubmitPlan {id:string;sha256:string;event_sha256:string;sku:string;body_sha256:string;body:{items:{name:string;price:string;currency_code:string;images:string[];attributes:unknown[];depth:number;width:number;height:number;weight:number;vat:string}[]};before:{kind:string;name?:string;price?:string;currency_code?:string;images:string[];attributes:unknown[]};state:{status:string;dispatch_started:boolean;operator:string;error:string|null;task_id:string|null;completion_evidence?:{platform_probe:{observed_at:string}}};can_submit:boolean;fresh:boolean}
export interface ComplianceGateView {status:string;sku?:string;market_id?:string;fulfillment_mode?:string;missing_certs?:string[];blocking_reasons?:string[];expiring_reasons?:string[];vault_available?:boolean}
export function describeComplianceGateBanner(cg:ComplianceGateView|null|undefined,blockedReason:string|null|undefined){
 const cgReason=blockedReason==='listing_submission_compliance_blocked'||blockedReason==='listing_submission_compliance_vault_unavailable';
 const cgBlocked=Boolean(cg&&(cg.status==='BLOCKED'||cg.status==='UNAVAILABLE'))||cgReason;
 const cgExpiring=!cgBlocked&&cg?.status==='PASS'&&(cg.expiring_reasons?.length||0)>0;
 const showNonComplianceBlocked=Boolean(blockedReason&&!cgReason);
 const unavailable=cg?.status==='UNAVAILABLE'||blockedReason==='listing_submission_compliance_vault_unavailable';
 const fallbackCode=cgReason?blockedReason!:(cg?.status==='UNAVAILABLE'?'listing_submission_compliance_vault_unavailable':'listing_submission_compliance_blocked');
 return {cgReason,cgBlocked,cgExpiring,showNonComplianceBlocked,unavailable,fallbackCode};
}
interface View {release_event_sha256:string;import_readback_confirmed:boolean;resolution_evidence_ready?:boolean;request_sha256:string;current:boolean;issues:string[];blocked_reason:string|null;ready_to_prepare:boolean;compliance_gate?:ComplianceGateView|null;before:{sha256:string;fresh:boolean;observed_at:string;before:{kind:string;name?:string;price?:string;currency_code?:string;images:string[];attributes:unknown[]}}|null;plan:SubmitPlan|null;history:{id:string}[];worker:{status:string}|null}
const labels:Record<string,string>={publication:'包装、税率与描述映射',depth:'包装深度',width:'包装宽度',height:'包装高度',weight:'含包装重量',dimension_unit:'毫米单位',weight_unit:'克单位',vat:'适用税率',source_ref:'包装规格依据',vat_source_ref:'税率依据',description_attribute:'描述属性映射与内容',type_attribute:'当前类型属性 8229',images:'1–10 张有效图片',name:'商品标题'};
const states:Record<string,string>={draft:'待明确执行确认',checking:'正在复核平台前值',submitting:'已开始单次提交',accepted:'平台返回任务，等待回读',unknown:'提交结果未知，禁止重发',failed_before_dispatch:'提交前已停止',failed_rejected:'平台拒绝本次提交（可核对参数后重制方案）',interrupted_before_dispatch:'提交前中断，未自动恢复',cancelled:'本地计划已撤销',imported_needs_review:'导入任务已完成，审核与可售待核对',import_rejected:'平台拒绝导入',owner_confirmed:'负责人核对完成（本人声明）'};
const failure=(e:unknown)=>{
 const code=e instanceof Error?e.message:'';
 if(code==='listing_submission_probe_after_readback_required')return '请在平台回执读取完成后，再只读核对一次商品资料。';
 if(code==='listing_submission_resolution_evidence_not_found')return '此历史声明未关联当次核对依据。';
 if(code==='listing_submission_integrity'||code==='listing_release_integrity_failed')return '原核对依据完整性校验失败。';
 if(code==='listing_submission_trial_handoff_attachment_required')return '请建立附有当前试销决定的新申请。';
 if(code==='listing_submission_candidate_offer_in_use')return '该 SKU 已对应店铺商品。请改用未占用的 SKU，或核对身份后在对应商品工作项继续。';
 if(code==='listing_submission_compliance_blocked')return '合规证照门禁未通过（缺证、过期或已撤销），已阻断准备与提交；请先前往合规证照金库补齐。';
 if(code==='listing_submission_compliance_vault_unavailable')return '合规证照金库暂不可用，已按安全策略失败关闭，禁止继续提交。';
 return ({listing_release_request_outdated:'此申请已是旧版本。请核对并保存当前店铺方案，再建立对应申请；旧申请不会被提交。',listing_release_withdrawn:'本地申请已撤回，保留历史，不能继续提交。',listing_release_connection_changed:'原店铺连接已变化，请核对账号与申请范围；旧计划不能执行。',listing_submission_application_review_required:'请先在本申请中记录已阅准确版本。',listing_submission_checks_incomplete:'发布前检查仍有缺项，请回到当前店铺方案补齐。',listing_submission_owner_review_required:'当前版本尚无有效的经营负责人签收。',listing_release_trial_handoff_changed:'所附试销决定已有变化，请核对当前决定和申请。',listing_submission_trial_handoff_review_required:'所附试销决定或价格、数量仍待复核。',listing_submission_request_changed:'申请版本已变化，请重新读取。',listing_submission_before_changed:'平台资料已有变化，原计划未提交；请重新读取平台前值并准备新计划。',listing_submission_read_before_prepare:'先只读核对当前 SKU 的平台资料。',listing_submission_complex_not_supported:'当前商品含复合属性，暂不能用此简单整卡适配；未提交。',listing_submission_special_media_not_supported:'当前商品含特殊图片或附件，暂不能用此整卡适配；未提交。',listing_submission_category_change_not_supported:'现有商品的类目或类型发生变化，请先在平台核对；未提交。',listing_submission_busy:'已有整卡读取或提交正在执行。',listing_submission_inputs_incomplete:'包装、税率、类型或描述映射仍未补齐。',listing_submission_reference_present:'此申请已有平台任务，请核对原任务，不能再次提交。',listing_submission_conflict:'计划已有新记录，请刷新核对。输入已保留。',listing_submission_not_ready:'当前计划不能提交。请读取当前状态，核对资料、前值和未确认动作。',listing_submission_reference_locked:'本系统提交的原任务引用不可替换，请回读原任务。'}as Record<string,string>)[code]||errorText(e);
};
export function ListingSubmission({requestId,requestSha,eventSha,active,dirty,busy,onChanged,onPlatform}:{requestId:string;requestSha:string;eventSha:string;active:boolean;dirty:boolean;busy:boolean;onChanged:()=>void;onPlatform?:()=>void}){
 const [data,setData]=useState<View|null>(null),[selected,setSelected]=useState(''),[working,setWorking]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState(''),[operator,setOperator]=useState(''),[confirmed,setConfirmed]=useState(false),[uncertain,setUncertain]=useState(false),[resolutionSource,setResolutionSource]=useState(''),[resolutionNote,setResolutionNote]=useState(''),[resolutionConfirmed,setResolutionConfirmed]=useState(false);
 const epoch=useRef(0),downloadEpoch=useRef(0),mounted=useRef(true),writing=useRef(false);
 const [downloading,setDownloading]=useState(false),downloadPending=useRef(false);
 useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
 async function load(id=selected){const seq=++epoch.current;try{const v=await api<View>('commerce_listing_submission_get',{request_id:requestId,...(id?{plan_id:id}:{})});if(seq!==epoch.current)return;setData(v);setConfirmed(false);setResolutionConfirmed(false);setUncertain(false);}catch(e){if(seq===epoch.current){setError(failure(e));setConfirmed(false);setUncertain(true);}}}
 useEffect(()=>{if(active)void load();return()=>{epoch.current++;};},[requestId,requestSha,eventSha,active,selected]);
 useEffect(()=>{if(!active||data?.worker?.status!=='running')return;const t=setTimeout(()=>void load(),600);return()=>clearTimeout(t);},[active,data]);
 async function act(kind:'probe'|'prepare'|'submit'|'cancel'|'finish'){
  if(writing.current||!data||dirty||busy)return;const p=data.plan;if((kind==='submit'||kind==='cancel'||kind==='finish')&&!p)return;
  writing.current=true;setWorking(true);setError('');setNotice('');const seq=++epoch.current;
  const args=kind==='probe'?{request_id:requestId}:kind==='prepare'?{request_id:requestId,expected_request_sha256:requestSha,expected_before_sha256:data.before?.sha256,idempotency_key:newKey()}:{plan_id:p!.id,expected_event_sha256:p!.event_sha256,idempotency_key:newKey(),...(kind==='submit'?{expected_plan_sha256:p!.sha256,operator,confirmed}:kind==='finish'?{expected_before_sha256:data.before?.sha256,expected_release_event_sha256:data.release_event_sha256,operator,source_ref:resolutionSource,note:resolutionNote,confirmed:resolutionConfirmed}:{} )};
  try{const value=await api<View|{status:string}>('commerce_listing_submission_'+kind,args);if(seq!==epoch.current)return;if('request_sha256'in value){setData(value);if(kind==='prepare'&&value.plan)setSelected(value.plan.id);}setConfirmed(false);setNotice(kind==='probe'?'已开始只读核对平台资料。':kind==='prepare'?'准确整卡请求已固定，尚未提交。':kind==='submit'?'已开始单次提交复核；以实际回执为准。':kind==='finish'?'已记录负责人平台核对声明；不是传输成功证明或独立认证。':'本地计划已撤销，未取消平台任务。');await load(kind==='prepare'&&'plan'in value?value.plan?.id||'':selected);onChanged();}
  catch(e){if(seq===epoch.current){setError(failure(e));setConfirmed(false);setUncertain(true);}}
  finally{writing.current=false;setWorking(false);}
 }
 const plan=data?.plan,locked=working||busy||dirty||data?.worker?.status==='running';
 useEffect(()=>()=>{downloadEpoch.current++;},[requestId,requestSha,active,selected,plan?.id,plan?.sha256,plan?.event_sha256]);
 const cg=data?.compliance_gate||null;
 const {cgBlocked,cgExpiring,showNonComplianceBlocked,unavailable,fallbackCode}=describeComplianceGateBanner(cg,data?.blocked_reason);
 const resolutionReady=data?.resolution_evidence_ready??Boolean(data?.import_readback_confirmed&&data?.before?.fresh);
 async function downloadResolution(){
  if(!plan?.state.completion_evidence||downloadPending.current)return;
  const seq=downloadEpoch.current;
  downloadPending.current=true;setDownloading(true);setError('');
  try{
   const file=await api<{filename:string;content:string}>('commerce_listing_submission_resolution_export',
    {plan_id:plan.id,expected_event_sha256:plan.event_sha256});
   if(!mounted.current||seq!==downloadEpoch.current)return;
   const receipt=JSON.parse(file.content);
   if(receipt.schema!=='commerce-private-listing-owner-resolution-v1'||receipt.request?.sha256!==requestSha||
     receipt.plan?.sha256!==plan.sha256||receipt.owner_declaration?.event_sha256!==plan.event_sha256){
    throw new Error('listing_submission_integrity');
   }
   downloadListingDocument(file,'application/json;charset=utf-8');
  }catch(e){if(mounted.current&&seq===downloadEpoch.current)setError(failure(e));}
  finally{downloadPending.current=false;if(mounted.current)setDownloading(false);}
 }
 return <section className="r-submission" aria-label="单商品整卡提交"><header className="r-page-heading"><h3>单商品整卡导入 / 更新</h3><Button disabled={working} onClick={()=>void load()}>读取整卡提交状态</Button></header>
  <p className="r-footnote">此操作会修改 Ozon 商品资料、价格和标准图片。库存、发货、广告和消息分别处理；平台受理不等于审核通过或可售。</p><ErrorNotice>{error}</ErrorNotice>{notice&&<p role="status">{notice}</p>}
  {data?.issues.length?<p>待补齐：{data.issues.map(k=>labels[k]||k).join('、')}。</p>:null}{showNonComplianceBlocked&&<p>{failure(new Error(data!.blocked_reason!))}</p>}
  {cgBlocked&&<div className="alert error" role="alert" aria-label="合规准入门禁阻断"><strong>{unavailable?'合规证照金库暂不可用（失败关闭）：':'合规证照门禁阻断：'}</strong>{cg?.missing_certs?.length?`缺失证照 ${cg.missing_certs.join('、')}；`:''}{cg?.blocking_reasons?.length?cg.blocking_reasons.join('；'):failure(new Error(fallbackCode))}{onPlatform&&<div className="r-actions"><Button onClick={onPlatform}>前往合规证照金库</Button></div>}</div>}
  {cgExpiring&&<div className="alert" role="status" aria-label="合规证照临期提醒"><strong>合规证照即将到期提醒（不阻断当前提交）：</strong>{cg!.expiring_reasons!.join('；')}{onPlatform&&<div className="r-actions"><Button onClick={onPlatform}>前往合规证照金库</Button></div>}</div>}
  <div className="r-actions"><Button disabled={!!locked||(!data?.current&&!data?.plan?.state.dispatch_started)} onClick={()=>void act('probe')}>只读核对发布前平台资料</Button><Button disabled={!!locked||!data?.ready_to_prepare||uncertain} onClick={()=>void act('prepare')}>固定准确整卡请求</Button></div>
  {data?.before&&<p className="r-footnote">{data.before.before.kind==='existing'?'检测到现有商品，将更新该商品':'该 SKU 当前未返回商品，导入会创建商品'} · {data.before.fresh?'本次平台前值有效':'平台前值已过期'} · {new Date(data.before.observed_at).toLocaleString()}</p>}
  {data&&data.history.length>1&&<label className="ui-field">已准备的整卡计划<select value={plan?.id||''} disabled={!!locked} onChange={e=>{setSelected(e.target.value);setConfirmed(false);}}>{data.history.map(p=><option value={p.id} key={p.id}>{p.id.slice(0,12)}</option>)}</select></label>}
  {plan&&<><p role="status"><Badge>{states[plan.state.status]||plan.state.status}</Badge> · SKU {plan.sku}</p>{plan.state.operator&&<p>本次执行或核对人：{plan.state.operator}</p>}{plan.state.error&&<ErrorNotice>{failure(new Error(plan.state.error))}</ErrorNotice>}
    <div className="table-scroll r-observation-table"><table><caption>本次整卡请求与平台前值</caption><thead><tr><th>字段</th><th>平台前值</th><th>准确请求</th></tr></thead><tbody>{[['标题',plan.before.name,plan.body.items[0].name],['售价',plan.before.price,plan.body.items[0].price],['币种',plan.before.currency_code,plan.body.items[0].currency_code],['标准图片',plan.before.images.length+' 张',plan.body.items[0].images.length+' 张'],['简单属性',plan.before.attributes.length+' 项',plan.body.items[0].attributes.length+' 项（含保留项）']].map(([name,before,after])=><tr key={name}><th>{name}</th><td>{before??'未提供'}</td><td>{after}</td></tr>)}</tbody></table></div>
    <details><summary>准确请求 JSON 与 SHA256</summary><pre className="r-submission-json">{JSON.stringify(plan.body,null,2)}</pre><p className="r-code">请求 SHA256：{plan.body_sha256}</p><p className="r-code">计划 SHA256：{plan.sha256}</p></details>
    {plan.state.status==='unknown'&&<p role="alert">结果未知，不会自动或再次提交。请核对 Ozon 后台的原任务及对应商品，保留此计划用于恢复。</p>}
    {plan.state.task_id&&<p>{plan.state.status==='owner_confirmed'?'负责人核对的任务：':'本系统单次提交返回任务：'}{plan.state.task_id}。完成导入仍需核对审核与可售状态。</p>}
    {plan.state.status==='owner_confirmed'&&(plan.state.completion_evidence?<div className="r-actions">
      <Button aria-disabled={downloading} onClick={()=>void downloadResolution()}>下载当次核对依据</Button>
    </div>:<p className="r-footnote">此历史声明未关联当次核对依据。</p>)}
    {!plan.state.dispatch_started&&plan.state.status!=='cancelled'&&<fieldset disabled={!!locked||uncertain||!plan.can_submit}><label className="ui-field">本次执行人<input value={operator} maxLength={160} onChange={e=>{setOperator(e.target.value);setConfirmed(false);}}/></label><label><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>确认按此准确请求{plan.before.kind==='existing'?'更新现有商品':'创建商品'}的资料、价格和图片，不写库存</label><div className="r-form-actions"><Button primary disabled={!confirmed||!operator.trim()} onClick={()=>void act('submit')}>确认并单次提交到 Ozon</Button></div></fieldset>}
    {plan.state.status==='unknown'&&<details><summary>核对未知提交并记录本人声明</summary><p>先在下方记录你于 Ozon 后台核对的任务编号并成功回读，再重新只读核对平台资料。系统校验可读取的字段，图片及税率等仍由你逐项核对。</p><fieldset disabled={!!locked||!resolutionReady}><label className="ui-field">平台核对人<input maxLength={160} value={operator} onChange={e=>{setOperator(e.target.value);setResolutionConfirmed(false);}}/></label><label className="ui-field">平台核对依据<input maxLength={1500} value={resolutionSource} onChange={e=>{setResolutionSource(e.target.value);setResolutionConfirmed(false);}}/></label><label className="ui-field">逐项核对说明<textarea rows={3} maxLength={1500} value={resolutionNote} onChange={e=>{setResolutionNote(e.target.value);setResolutionConfirmed(false);}}/></label><label><input type="checkbox" checked={resolutionConfirmed} onChange={e=>setResolutionConfirmed(e.target.checked)}/>已在 Ozon 后台逐项核对该任务及实际商品的图片、属性、包装和税率；仅记录本人声明，不冒充传输回执或独立认证</label><Button disabled={!resolutionConfirmed||!operator.trim()||!resolutionSource.trim()||!resolutionNote.trim()} onClick={()=>void act('finish')}>记录未知提交核对声明</Button></fieldset></details>}
    {!plan.state.dispatch_started&&plan.state.status!=='cancelled'&&<Button disabled={!!locked} onClick={()=>void act('cancel')}>撤销本地整卡计划</Button>}
  </>}
 </section>;
}
