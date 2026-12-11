import {useLayoutEffect,useRef,useState,type FormEvent} from 'react';
import {api,errorText,newKey} from './api';
import {alertHandlingLabels,alertStatusText,alertTimestamp,focusAlertActionField,formatAlertTime,localAlertTimeInput} from './operating-alert-state';
import type {OpsAlert} from './types';
import {Badge,Button,ErrorNotice} from './ui';

type Action='assign'|'takeover'|'defer'|'resolve';

const actionText:Record<Action,string>={
  assign:'保存负责人与截止时间',
  takeover:'确认接管',
  defer:'延后到新时间',
  resolve:'按当前原记录解决',
};

export function OperatingAlertHandling({alert,live,demo,changed}:{
  alert:OpsAlert;live:boolean;demo:boolean;changed:(message:string)=>Promise<void>|void;
}){
  const handling=alert.handling;
  const [action,setAction]=useState<Action|null>(null);
  const [assignee,setAssignee]=useState(handling?.assignee||'');
  const [due,setDue]=useState(localAlertTimeInput(handling?.due_at||undefined));
  const [takeoverAssignee,setTakeoverAssignee]=useState('');
  const [takeoverDue,setTakeoverDue]=useState(handling?.due_at?localAlertTimeInput(handling.due_at):'');
  const [takeoverReason,setTakeoverReason]=useState('');
  const [deferUntil,setDeferUntil]=useState(localAlertTimeInput(new Date(Date.now()+2*60*60_000)));
  const [deferReason,setDeferReason]=useState('');
  const [resolutionNote,setResolutionNote]=useState('');
  const [confirmed,setConfirmed]=useState(false);
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const request=useRef<{fingerprint:string;key:string}|null>(null);
  const assignRef=useRef<HTMLInputElement>(null),takeoverRef=useRef<HTMLInputElement>(null);
  const deferRef=useRef<HTMLInputElement>(null),resolveRef=useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(()=>{
    if(!action)return;
    const target={assign:assignRef.current,takeover:takeoverRef.current,defer:deferRef.current,resolve:resolveRef.current}[action];
    focusAlertActionField(target,document.activeElement);
  },[action]);

  if(live)return <section className="r-alert-handling" aria-label="店铺快照处理边界">
    <h3>处理边界</h3>
    <p>这是店铺只读快照。责任人、延后和解决记录只对已导入或合成资料开放，不会写回店铺；请在平台处理后再明确读取新快照。</p>
  </section>;
  if(!alert.source_event_id||!alert.source_sha256)return <section className="r-alert-handling" aria-label="原记录处理不可用">
    <h3>处理依据未完整读到</h3>
    <p>当前提醒缺少原事件或来源摘要，不能记录指派、延后或解决。请重新读取资料。</p>
  </section>;

  const status=handling?.status||'unassigned';
  const actionable=alert.status==='active'||alert.status==='acknowledged';
  function open(next:Action){
    setError('');
    if(next==='assign'){
      setAssignee(handling?.assignee||'');
      setDue(localAlertTimeInput(handling?.due_at||undefined));
    }
    if(next==='takeover'){
      setTakeoverAssignee('');
      setTakeoverDue(handling?.due_at?localAlertTimeInput(handling.due_at):'');
      setTakeoverReason('');
    }
    setAction(action===next?null:next);
  }
  async function submit(event:FormEvent,next:Action){
    event.preventDefault();
    if(busy)return;
    setBusy(true);setError('');
    try{
      const base={alert_id:alert.id,action:next,demo,expected_revision:handling?.revision||0,
        source_event_id:alert.source_event_id,source_sha256:alert.source_sha256};
      const args:Record<string,unknown>=next==='assign'?{...base,assignee,due_at:alertTimestamp(due,'due_at'),confirmed:false}
        :next==='takeover'?{...base,assignee:takeoverAssignee,reason:takeoverReason,...(takeoverDue?{due_at:alertTimestamp(takeoverDue,'due_at')}:{}) ,confirmed:false}
        :next==='defer'?{...base,deferred_until:alertTimestamp(deferUntil,'deferred_until'),reason:deferReason,confirmed:false}
        :{...base,resolution_note:resolutionNote,confirmed};
      const fingerprint=JSON.stringify(args);
      if(request.current?.fingerprint!==fingerprint)request.current={fingerprint,key:newKey()};
      const result=await api<{handling_status:string;revision:number}>( 'commerce_ops_alert_handle',{...args,idempotency_key:request.current.key});
      request.current=null;setAction(null);setConfirmed(false);
      await changed(next==='resolve'?'已按当前原记录记录解决；店铺与外部消息未变更。':`本地处理已保存为“${alertHandlingLabels[result.handling_status]||result.handling_status}”，修订 ${result.revision}。`);
    }catch(failure){setError(errorText(failure));}
    finally{setBusy(false);}
  }

  return <section className="r-alert-handling" aria-label="提醒处理">
    <div className="r-alert-handling-heading"><div><h3>本地处理</h3><p>先核对原记录，再明确负责人、时限与结论。这里不会创建平台动作或发送消息。</p></div><Badge>{alertHandlingLabels[status]||status}</Badge></div>
    <dl className="r-alert-handling-summary">
      <div><dt>负责人</dt><dd>{handling?.assignee||'尚未指派'}</dd></div>
      <div><dt>处理截止</dt><dd>{formatAlertTime(handling?.due_at)}</dd></div>
      <div><dt>当前状态</dt><dd>{alertStatusText(alert)}</dd></div>
      {handling?.deferred_until&&<div><dt>延后到</dt><dd>{formatAlertTime(handling.deferred_until)}</dd></div>}
      {handling?.resolution_note&&<div><dt>最近处理说明</dt><dd className="r-readable">{handling.resolution_note}</dd></div>}
      <div><dt>处理修订</dt><dd>{handling?.revision||0}</dd></div>
    </dl>
    <ErrorNotice>{error}</ErrorNotice>
    {!actionable?<p role="status">当前提醒已挂起、关闭或不可处理，请重新读取原来源。</p>:<>
      <div className="r-actions r-alert-action-buttons">
        <Button disabled={busy} onClick={()=>open('assign')}>指派负责人</Button>
        {status!=='unassigned'&&<Button disabled={busy} onClick={()=>open('takeover')}>接管</Button>}
        {status!=='unassigned'&&<Button disabled={busy} onClick={()=>open('defer')}>延后</Button>}
        {status!=='unassigned'&&<Button disabled={busy} onClick={()=>open('resolve')}>按原记录解决</Button>}
      </div>
      {action==='assign'&&<form className="r-alert-handling-form" aria-label="指派提醒负责人" onSubmit={event=>void submit(event,'assign')}>
        <label className="ui-field">负责人<input ref={assignRef} id="alert-assignee" name="assignee" required maxLength={80} value={assignee} disabled={busy} onChange={event=>setAssignee(event.target.value)}/></label>
        <label className="ui-field">明确处理截止时间<input id="alert-due-at" name="due_at" type="datetime-local" required value={due} disabled={busy} onChange={event=>setDue(event.target.value)}/></label>
        <p className="r-footnote">截止时间按本机时区显示；只用于本地协作，不是平台履约期限。</p>
        <Button type="submit" primary disabled={busy}>{busy?'正在保存…':actionText.assign}</Button>
      </form>}
      {action==='takeover'&&<form className="r-alert-handling-form" aria-label="接管提醒" onSubmit={event=>void submit(event,'takeover')}>
        <label className="ui-field">新负责人<input ref={takeoverRef} id="alert-takeover-assignee" name="assignee" required maxLength={80} value={takeoverAssignee} disabled={busy} onChange={event=>setTakeoverAssignee(event.target.value)}/></label>
        <label className="ui-field">新截止时间（不填则保留）<input id="alert-takeover-due" name="due_at" type="datetime-local" value={takeoverDue} disabled={busy} onChange={event=>setTakeoverDue(event.target.value)}/></label>
        <label className="ui-field">接管原因<textarea id="alert-takeover-reason" name="reason" required maxLength={1000} value={takeoverReason} disabled={busy} onChange={event=>setTakeoverReason(event.target.value)}/></label>
        <Button type="submit" primary disabled={busy}>{busy?'正在保存…':actionText.takeover}</Button>
      </form>}
      {action==='defer'&&<form className="r-alert-handling-form" aria-label="延后提醒" onSubmit={event=>void submit(event,'defer')}>
        <label className="ui-field">延后到<input ref={deferRef} id="alert-deferred-until" name="deferred_until" type="datetime-local" required value={deferUntil} disabled={busy} onChange={event=>setDeferUntil(event.target.value)}/></label>
        <label className="ui-field">延后原因<textarea id="alert-defer-reason" name="reason" required maxLength={1000} value={deferReason} disabled={busy} onChange={event=>setDeferReason(event.target.value)}/></label>
        <p>延后仍保留未解决状态；到期后自动回到负责人待办。来源版本变化会立即重新待核。</p>
        <Button type="submit" primary disabled={busy}>{busy?'正在保存…':actionText.defer}</Button>
      </form>}
      {action==='resolve'&&<form className="r-alert-handling-form r-alert-resolution" aria-label="按原记录解决提醒" onSubmit={event=>void submit(event,'resolve')}>
        <div className="r-alert-resolution-evidence"><strong>解决依据</strong><span>原事件 {alert.source_event_id}</span><code>{alert.source_sha256}</code></div>
        <label className="ui-field">处理动作与复查结果<textarea ref={resolveRef} id="alert-resolution-note" name="resolution_note" required maxLength={1000} value={resolutionNote} disabled={busy} onChange={event=>setResolutionNote(event.target.value)} placeholder="例如：已核对最新订单记录，完成本地交接；平台结果另行核对。"/></label>
        <label className="r-alert-confirm"><input name="confirmed" type="checkbox" required checked={confirmed} disabled={busy} onChange={event=>setConfirmed(event.target.checked)}/><span>我已核对上述当前原记录；本操作只关闭该本地来源版本，不表示店铺动作、买家消息或回款已完成。</span></label>
        <Button type="submit" primary disabled={busy}>{busy?'正在保存…':actionText.resolve}</Button>
      </form>}
    </>}
    {handling?.status==='reopened'&&<p role="status">原来源或提醒内容已变化。负责人与旧截止时间保留，延后与解决结论已失效；请重新核对后再处理。</p>}
  </section>;
}
