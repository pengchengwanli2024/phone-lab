import {useEffect,useRef,useState,type FormEvent} from 'react';
import {api,errorText,newKey} from './api';
import {Badge,Button,Dialog,Empty,ErrorNotice,Panel} from './ui';
import './team-access-page.css';

type Member={
 id:string;label:string;state:'disabled'|'active'|'revoked';revision:number;
 grants?:Grant[];created_at:string;updated_at:string;
};
type Grant={
 id:string;member_id:string;platform:string;store_ref:string;market:string;case_id?:string|null;
 actions:string[];data_scopes:string[];capability_ids?:string[];data_fields?:string[];capability_effects?:string[];expires_at?:string|null;enabled:boolean;
 revoked_reason?:string;revision:number;created_at:string;updated_at:string;
};
type TeamAccess={
 owner:{id:string;label:string;authority:string;all_local_actions:boolean};
 members:Member[];grants:Grant[];
 events:{id:string;member_id?:string|null;grant_id?:string|null;kind:string;document:Record<string,unknown>;created_at:number}[];
 remote_access:{enabled:boolean;configured:boolean;cross_machine_tested:boolean;reason:string};
};
type Pending={kind:'member'|'grant';action:'enable'|'disable'|'revoke';member?:Member;grant?:Grant;title:string;detail:string};

const actions=[
 ['read','读取'],
 ['draft','编辑草稿'],
 ['review','本地审阅'],
 ['execute_local','执行本地任务'],
 ['execute_external','外部动作'],
 ['send_message','发送消息'],
 ['manage_connections','管理连接'],
] as const;
const dataScopes=[
 ['summary','摘要'],
 ['evidence','证据'],
 ['drafts','草稿'],
 ['orders','订单'],
 ['finance','财务'],
 ['devices','设备'],
 ['runtime','运行'],
] as const;
const capabilityEffects=[
 ['read','读取'],
 ['local_write','本地写入'],
 ['external_write','外部写入'],
] as const;
const stateText={disabled:'已停用',active:'已启用',revoked:'已撤销'};

export function TeamAccessPage(){
 const [data,setData]=useState<TeamAccess|null>(null),[error,setError]=useState(''),[loading,setLoading]=useState(true);
 const [busy,setBusy]=useState(false),[notice,setNotice]=useState(''),[memberLabel,setMemberLabel]=useState('');
 const [selected,setSelected]=useState(''),[pending,setPending]=useState<Pending|null>(null);
 const [grant,setGrant]=useState({platform:'ozon',store_ref:'',market:'RU',case_id:'',expires_at:'',actions:['read'] as string[],data_scopes:['summary'] as string[],capability_ids:'',data_fields:'',capability_effects:[] as string[]});
 const generation=useRef(0);

 async function load(){
  const current=++generation.current;setLoading(true);
  try{const value=await api<TeamAccess>('commerce_team_access_get');if(current===generation.current){setData(value);setError('');if(!selected&&value.members[0])setSelected(value.members[0].id);}}
  catch(failure){if(current===generation.current)setError(errorText(failure));}
  finally{if(current===generation.current)setLoading(false);}
 }
 useEffect(()=>{void load();return()=>{generation.current++;};},[]);

 async function mutate(run:()=>Promise<TeamAccess>,message:string){
  if(busy)return false;setBusy(true);setNotice('');setError('');
  try{const value=await run();setData(value);setNotice(message);return true;}
  catch(failure){setError(errorText(failure));return false;}
  finally{setBusy(false);}
 }

 async function saveMember(event:FormEvent){
  event.preventDefault();if(!memberLabel.trim())return;
  const ok=await mutate(()=>api<TeamAccess>('commerce_team_member_save',{member:{label:memberLabel.trim()},expected_revision:0,confirmed:true,idempotency_key:newKey()}),'成员已保存为停用状态；启用后才能匹配授权。');
  if(ok)setMemberLabel('');
 }

 function toggleChoice(key:'actions'|'data_scopes',value:string){
  setGrant(current=>{const values=current[key],next=values.includes(value)?values.filter(item=>item!==value):[...values,value];return{...current,[key]:next};});
 }

 async function saveGrant(event:FormEvent){
  event.preventDefault();if(!selected||!grant.store_ref.trim()||!grant.actions.length||!grant.data_scopes.length)return;
  const list=(value:string)=>[...new Set(value.split(',').map(item=>item.trim()).filter(Boolean))];
  const capability_ids=list(grant.capability_ids),data_fields=list(grant.data_fields);
  if(capability_ids.length&&(!data_fields.length||!grant.capability_effects.length))return;
  const member=data?.members.find(item=>item.id===selected);
  const existing=data?.grants.find(item=>item.member_id===selected&&item.platform===grant.platform&&item.store_ref.trim()===grant.store_ref.trim()&&item.market===grant.market&&(item.case_id||null)===(grant.case_id||null));
  const expires_at=grant.expires_at?new Date(grant.expires_at).toISOString():null;
  const body={member_id:selected,platform:grant.platform,store_ref:grant.store_ref.trim(),market:grant.market,case_id:grant.case_id||null,expires_at,actions:grant.actions,data_scopes:grant.data_scopes,...(capability_ids.length?{capability_ids,data_fields,capability_effects:grant.capability_effects}:{})};
  const ok=await mutate(()=>api<TeamAccess>('commerce_team_grant_save',{grant:body,expected_revision:existing?.revision||0,confirmed:true,idempotency_key:newKey()}),`已保存 ${member?.label||'成员'} 的店铺授权；新保存或修改后的授权保持停用。`);
  if(ok)setGrant(current=>({...current,store_ref:'',case_id:'',expires_at:'',capability_ids:'',data_fields:'',capability_effects:[]}));
 }

 async function confirmPending(){
  if(!pending||busy)return;
  let ok=false;
  if(pending.kind==='member'&&pending.member){
   const member=pending.member;
   if(pending.action==='revoke')ok=await mutate(()=>api<TeamAccess>('commerce_team_member_revoke',{member_id:member.id,expected_revision:member.revision,confirmed:true,idempotency_key:newKey()}),'成员已撤销，关联授权已全部停用；历史审计保留。');
   else ok=await mutate(()=>api<TeamAccess>('commerce_team_member_enable',{member_id:member.id,expected_revision:member.revision,enabled:pending.action==='enable',confirmed:true,idempotency_key:newKey()}),pending.action==='enable'?'成员已启用；仍需单独启用准确店铺授权。':'成员已停用，未来授权匹配停止。');
  }
  if(pending.kind==='grant'&&pending.grant){
   const grant=pending.grant;
   if(pending.action==='revoke')ok=await mutate(()=>api<TeamAccess>('commerce_team_grant_revoke',{grant_id:grant.id,expected_revision:grant.revision,confirmed:true,idempotency_key:newKey()}),'授权已撤销并保留审计。');
   else ok=await mutate(()=>api<TeamAccess>('commerce_team_grant_enable',{grant_id:grant.id,expected_revision:grant.revision,enabled:pending.action==='enable',confirmed:true,idempotency_key:newKey()}),pending.action==='enable'?'授权策略已启用；远程访问仍未接通，不会产生远程执行。':'授权已停用，未来匹配停止。');
  }
  if(ok)setPending(null);
 }

 const member=data?.members.find(item=>item.id===selected);
 return <div className="r-page r-team-access" data-ai-page="team-access" data-ai-context={JSON.stringify({source:'local',remote_access:false,permission_source:'explicit_grants'})}>
  <div className="r-page-heading"><div><h1>团队与访问</h1><p>先保存成员和精确的店铺、动作、数据范围，再分别启用。角色、客户端和模型文字不能产生权限。</p></div><Button disabled={loading||busy} onClick={()=>void load()}>刷新访问配置</Button></div>
  <ErrorNotice>{error}</ErrorNotice>
  {notice&&<p className="alert" role="status">{notice}</p>}
  <section className="r-team-boundary" aria-label="远程访问状态">
   <Badge tone="warning">远程访问未启用</Badge>
   <div><strong>当前只在负责人控制的本机界面保存策略</strong><p>跨机器身份、可信传输、配对和撤权演练尚未配置；任何已启用授权都不会在当前版本产生远程执行。</p></div>
  </section>
  {loading&&!data?<Panel title="团队访问"><Empty>正在读取成员与授权…</Empty></Panel>:data?<>
   <Panel title="本机负责人"><div className="r-team-owner"><div><strong>{data.owner.label}</strong><p>{data.owner.id} · 本机负责人会话</p></div><Badge tone="blue">本机全部动作</Badge></div><p className="r-footnote">成员配置只约束未来匹配；本次新增的成员和授权默认停用，撤销后历史任务和审计不会删除。</p></Panel>
   <div className="r-team-layout">
    <Panel title="团队成员">
     <form className="r-team-member-form" onSubmit={saveMember} aria-labelledby="team-member-form-title">
      <h3 id="team-member-form-title">新成员</h3>
      <label className="ui-field">成员名称<input name="member_label" required maxLength={120} value={memberLabel} onChange={event=>setMemberLabel(event.target.value)} placeholder="例如：供应链协作者" /></label>
      <Button primary type="submit" disabled={busy||!memberLabel.trim()}>添加停用成员</Button>
     </form>
     {data.members.length?<ul className="r-team-member-list">{data.members.map(member=><li key={member.id} className={selected===member.id?'is-selected':''}>
      <button type="button" className="r-team-member-open" onClick={()=>setSelected(member.id)} aria-pressed={selected===member.id}><span><strong>{member.label}</strong><small>{member.id}</small></span><Badge tone={member.state==='active'?'success':member.state==='revoked'?'danger':'warning'}>{stateText[member.state]}</Badge></button>
      <p>{member.grants?.filter(item=>item.enabled).length||0} 个已启用授权 · 修订 {member.revision}</p>
      <div className="r-actions">{member.state!=='revoked'&&<><Button onClick={()=>setSelected(member.id)}>添加店铺授权</Button><Button onClick={()=>setPending({kind:'member',action:member.state==='active'?'disable':'enable',member,title:member.state==='active'?'停用成员？':'启用成员？',detail:member.state==='active'?'未来店铺授权匹配将停止；已完成的本地任务和历史保留。':'启用只允许成员匹配已启用的店铺授权，不会自动开放远程访问。'})}>{member.state==='active'?'停用成员':'启用成员'}</Button><Button className="ui-danger" onClick={()=>setPending({kind:'member',action:'revoke',member,title:'撤销成员？',detail:'该成员及其全部店铺授权会停用；未来不能匹配。本地历史与审计保留，无法通过同一界面恢复为原成员。'})}>撤销成员</Button></>}</div>
     </li>)}</ul>:<Empty>还没有额外成员。当前仅本机负责人可操作。</Empty>}
    </Panel>
    <Panel title="店铺动作授权">
     {member&&member.state!=='revoked'?<form className="r-team-grant-form" onSubmit={saveGrant} aria-labelledby="team-grant-form-title">
      <h3 id="team-grant-form-title">{member.label} 的新授权</h3>
      <div className="r-team-scope-grid">
       <label className="ui-field">平台<select name="platform" value={grant.platform} onChange={event=>setGrant({...grant,platform:event.target.value})}>{['ozon','tiktok','amazon','mercado','temu','local'].map(value=><option key={value}>{value}</option>)}</select></label>
       <label className="ui-field">店铺引用<input name="store_ref" required maxLength={160} value={grant.store_ref} onChange={event=>setGrant({...grant,store_ref:event.target.value})} placeholder="准确店铺 ID 或引用" /></label>
       <label className="ui-field">市场代码<input name="market" required maxLength={2} pattern="[A-Z]{2}" value={grant.market} onChange={event=>setGrant({...grant,market:event.target.value.toUpperCase()})} /></label>
       <label className="ui-field">商品工作项（可选）<input name="case_id" pattern="[a-f0-9]{32}" maxLength={32} value={grant.case_id} onChange={event=>setGrant({...grant,case_id:event.target.value.toLowerCase()})} placeholder="精确 case_id" /></label>
       <label className="ui-field">失效时间（可选）<input name="expires_at" type="datetime-local" value={grant.expires_at} onChange={event=>setGrant({...grant,expires_at:event.target.value})} /></label>
      </div>
      <fieldset><legend>允许的动作</legend><div className="r-team-checks">{actions.map(([value,label])=><label key={value}><input type="checkbox" checked={grant.actions.includes(value)} onChange={()=>toggleChoice('actions',value)} />{label}</label>)}</div></fieldset>
      <fieldset><legend>允许读取的数据</legend><div className="r-team-checks">{dataScopes.map(([value,label])=><label key={value}><input type="checkbox" checked={grant.data_scopes.includes(value)} onChange={()=>toggleChoice('data_scopes',value)} />{label}</label>)}</div></fieldset>
      <details className="r-team-capability-grant"><summary>能力级授权与字段投影（可选）</summary><p className="r-team-muted">填写能力后，必须同时限定允许效果和顶层字段；客户端名、提示词和模型输出不会进入授权。</p><label className="ui-field">准确能力 ID（逗号分隔）<input value={grant.capability_ids} maxLength={2100} onChange={event=>setGrant({...grant,capability_ids:event.target.value})} placeholder="ext_… 或 commerce_…" /></label><label className="ui-field">允许字段（逗号分隔）<input value={grant.data_fields} maxLength={4000} onChange={event=>setGrant({...grant,data_fields:event.target.value})} placeholder="title, amount, status" /></label><fieldset><legend>允许的能力效果</legend><div className="r-team-checks">{capabilityEffects.map(([value,label])=><label key={value}><input type="checkbox" checked={grant.capability_effects.includes(value)} onChange={()=>setGrant(current=>({...current,capability_effects:current.capability_effects.includes(value)?current.capability_effects.filter(item=>item!==value):[...current.capability_effects,value]}))} />{label}</label>)}</div></fieldset></details>
      <p className="r-footnote">保存后保持停用。外部动作、消息与连接管理即使写入策略，也必须先接通受信身份和对应执行器。</p>
      <Button primary type="submit" disabled={busy||!grant.store_ref.trim()||!grant.actions.length||!grant.data_scopes.length||(!!grant.capability_ids.trim()&&(!grant.data_fields.trim()||!grant.capability_effects.length))}>保存停用授权</Button>
     </form>:<Empty>{member?'该成员已经撤销，不能再建立或启用店铺授权。':'先添加或选择一个成员，再建立店铺动作授权。'}</Empty>}
    </Panel>
   </div>
   <Panel title="授权记录">
    {data.grants.length?<ul className="r-team-grant-list">{data.grants.map(grant=><li key={grant.id}>
     <div className="r-team-grant-heading"><div><strong>{data.members.find(member=>member.id===grant.member_id)?.label||grant.member_id}</strong><p>{grant.platform} · {grant.market} · {grant.store_ref}{grant.case_id?` · ${grant.case_id}`:''}</p></div><Badge tone={grant.enabled?'success':grant.revoked_reason?'danger':'warning'}>{grant.enabled?'已启用':grant.revoked_reason?'已撤销':'已保存 · 停用'}</Badge></div>
     <dl className="r-team-grant-facts"><div><dt>动作</dt><dd>{grant.actions.map(value=>actions.find(item=>item[0]===value)?.[1]||value).join('、')}</dd></div><div><dt>数据</dt><dd>{grant.data_scopes.map(value=>dataScopes.find(item=>item[0]===value)?.[1]||value).join('、')}</dd></div>{grant.capability_ids?.length?<div><dt>能力与字段</dt><dd>{grant.capability_ids.join('、')}<br />效果：{grant.capability_effects?.join('、')}<br />字段：{grant.data_fields?.join('、')}</dd></div>:null}<div><dt>失效</dt><dd>{grant.expires_at||'未设置'}</dd></div><div><dt>修订</dt><dd>{grant.revision}</dd></div></dl>
     <div className="r-actions">{!grant.revoked_reason&&<><Button onClick={()=>setPending({kind:'grant',action:grant.enabled?'disable':'enable',grant,title:grant.enabled?'停用授权？':'启用授权策略？',detail:grant.enabled?'未来与该店铺、动作和数据范围的匹配停止；不会撤回已完成动作。':'启用后仅形成策略匹配。远程传输、配对和真实外部执行仍未接通。'})}>{grant.enabled?'停用':'启用策略'}</Button><Button className="ui-danger" onClick={()=>setPending({kind:'grant',action:'revoke',grant,title:'撤销这项授权？',detail:'未来匹配会停止并保留审计；不会撤回已经发生的外部动作。'})}>撤销授权</Button></>}</div>
    </li>)}</ul>:<Empty>还没有店铺动作授权。</Empty>}
   </Panel>
   <Panel title="操作记录"><ol className="r-team-audit">{data.events.slice(0,20).map(event=><li key={event.id}><strong>{event.kind}</strong><span>{event.member_id||event.grant_id||'本机负责人'}</span><time dateTime={new Date(event.created_at*1000).toISOString()}>{new Date(event.created_at*1000).toLocaleString('zh-CN')}</time></li>)}</ol>{!data.events.length&&<Empty>尚无授权操作记录。</Empty>}</Panel>
  </>:<Empty>访问配置未读到，请刷新。</Empty>}
  {pending&&<Dialog title={pending.title} close={()=>!busy&&setPending(null)}><p>{pending.detail}</p><div className="r-actions"><Button disabled={busy} onClick={()=>setPending(null)}>取消</Button><Button primary disabled={busy} onClick={()=>void confirmPending()}>{busy?'正在保存…':'确认操作'}</Button></div></Dialog>}
 </div>;
}
