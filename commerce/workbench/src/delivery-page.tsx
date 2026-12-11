import { useEffect, useMemo, useRef, useState } from 'react';
import { api, errorText } from './api';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';
import { requestKey } from './adoption-types';
import './adoption.css';

interface DraftSummary {
  id: string;
  kind: string;
  status: string;
  scope?: Record<string, string>;
  synthetic?: boolean;
}

interface Draft {
  id: string;
  status: string;
  draft: {
    kind: string;
    draft_sha256: string;
    content: {
      fields?: Record<string, unknown>;
    };
  };
  preflight: {ready_for_local_review: boolean};
  order_context?: {
    status: string;
    context: {
      scope: Record<string, unknown>;
      order: {id: string; order_id: string};
    };
  };
}

interface Channel {
  id: string;
  name: string;
  readiness: string;
  adapter_available: boolean;
  credentials_present: boolean;
  runtime_status: string;
  delivery_verified: boolean;
}

interface Delivery {
  id: string;
  sha256: string;
  status: string;
  draft_id: string;
  channel: string;
  channel_name: string;
  recipient_ref: string;
  message: string;
  message_sha256: string;
  created_at: number;
  receipts: {
    outcome: string;
    observed_at: string;
    external_id: string;
    evidence_ref: string;
    delivery_verified: boolean;
  }[];
  external_transport: string;
  delivery_verified: boolean;
}

const readinessLabels: Record<string, string> = {
  not_selected: '未选择',
  unsupported_account_type: '账户类型未适配',
  adapter_missing: '缺少适配器',
  authorization_required: '等待授权',
  gateway_not_running: '网关未运行',
  account_type_required: '需选择账号类型',
  scope_and_delivery_not_verified: '范围与收发未验收',
  unknown: '状态未知',
};
const deliveryLabels: Record<string, string> = {
  ready_for_external_send: '待外部发送',
  sent: '已登记发送',
  rejected: '已登记拒绝',
  unknown: '结果未知',
};

function time(value: number) {
  return new Date(value * 1000).toLocaleString('zh-CN');
}

function errorMessage(error: unknown) {
  const code = error instanceof Error ? error.message : '';
  if (code === 'message_delivery_local_review_required') {
    return '该草稿尚未完成本地审阅，不能准备外部发送。';
  }
  if (code === 'message_delivery_draft_changed') {
    return '客服草稿已变化，请重新读取原草稿。';
  }
  if (code === 'message_delivery_draft_not_current') {
    return '订单或草稿依据已变化，请重新核对。';
  }
  if (code === 'message_delivery_explicit_confirmation_required') {
    return '请先核对准确草稿、渠道、接收引用和外部回执来源。';
  }
  if (code === 'message_delivery_invalid_recipient_ref') {
    return '接收引用只能使用脱敏的字母、数字和 . _ : @ / -。';
  }
  return errorText(error);
}

export function DeliveryPage({demo}:{demo:boolean}) {
  const [drafts,setDrafts]=useState<DraftSummary[]>([]);
  const [selectedDraft,setSelectedDraft]=useState('');
  const [draft,setDraft]=useState<Draft|null>(null);
  const [channels,setChannels]=useState<Channel[]>([]);
  const [channel,setChannel]=useState('');
  const [recipient,setRecipient]=useState('');
  const [confirmed,setConfirmed]=useState(false);
  const [attempt,setAttempt]=useState<Delivery|null>(null);
  const [history,setHistory]=useState<Delivery[]>([]);
  const [outcome,setOutcome]=useState('sent');
  const [observedAt,setObservedAt]=useState(()=>new Date().toISOString());
  const [externalId,setExternalId]=useState('');
  const [evidenceRef,setEvidenceRef]=useState('');
  const [receiptConfirmed,setReceiptConfirmed]=useState(false);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const [notice,setNotice]=useState('');
  const generation=useRef(0),keys=useRef(new Map<string,string>());
  const manifestRef=useRef<HTMLDivElement>(null);

  const reviewedDrafts=useMemo(
    ()=>drafts.filter(item=>item.kind==='support'&&item.status==='local_review_recorded'),
    [drafts],
  );
  const currentChannel=channels.find(item=>item.id===channel);

  async function load(){
    const request=++generation.current;setBusy(true);setError('');
    try{
      const [business,connection,deliveries]=await Promise.all([
        api<{drafts:DraftSummary[]}>('commerce_business_list',{synthetic:demo}),
        api<{channels:Channel[]}>('commerce_channel_status',{refresh:false}),
        api<{items:Delivery[]}>('commerce_message_delivery_list',{limit:50}),
      ]);
      if(request!==generation.current)return;
      setDrafts(business.drafts);setChannels(connection.channels);setHistory(deliveries.items);
      setChannel(current=>connection.channels.some(item=>item.id===current)?current:connection.channels[0]?.id||'');
      const available=business.drafts.filter(item=>item.kind==='support'&&item.status==='local_review_recorded');
      setSelectedDraft(current=>available.some(item=>item.id===current)?current:available[0]?.id||'');
    }catch(failure){if(request===generation.current)setError(errorMessage(failure));}
    finally{if(request===generation.current)setBusy(false);}
  }

  useEffect(()=>{
    setDrafts([]);setSelectedDraft('');setDraft(null);setAttempt(null);setHistory([]);
    setNotice('');setError('');void load();
    return()=>{generation.current++;};
  },[demo]);

  useEffect(()=>{
    if(!selectedDraft){setDraft(null);return;}
    const request=++generation.current;setBusy(true);setError('');
    void api<Draft>('commerce_business_get',{draft_id:selectedDraft}).then(value=>{
      if(request===generation.current){setDraft(value);setAttempt(null);setNotice('');}
    },failure=>{if(request===generation.current)setError(errorMessage(failure));}).finally(()=>{
      if(request===generation.current)setBusy(false);
    });
    return()=>{generation.current++;};
  },[selectedDraft]);

  async function prepare(){
    if(!draft||!channel||!recipient||!confirmed||busy)return;
    const body={
      draft_id:draft.id,
      expected_draft_sha256:draft.draft.draft_sha256,
      channel,
      recipient_ref:recipient,
      confirmed:true,
    };
    const request=++generation.current;setBusy(true);setError('');setNotice('');
    try{
      const value=await api<Delivery>('commerce_message_delivery_prepare',{
        ...body,
        idempotency_key:requestKey(keys.current,'delivery',body),
      });
      if(request!==generation.current)return;
      setAttempt(value);setHistory(previous=>[value,...previous.filter(item=>item.id!==value.id)]);
      setConfirmed(false);setRecipient('');
      setNotice('发送清单已准备。请通过已授权外部渠道人工发送，再登记实际回执。');
      requestAnimationFrame(()=>manifestRef.current?.scrollIntoView({block:'start'}));
    }catch(failure){if(request===generation.current)setError(errorMessage(failure));}
    finally{if(request===generation.current)setBusy(false);}
  }

  async function show(id:string){
    if(busy)return;
    const request=++generation.current;setBusy(true);setError('');setNotice('');
    try{
      const value=await api<Delivery>('commerce_message_delivery_get',{delivery_id:id});
      if(request!==generation.current)return;
      setAttempt(value);setReceiptConfirmed(false);setExternalId('');setEvidenceRef('');
      if(['sent','rejected','unknown'].includes(value.status))setOutcome(value.status);
      setNotice('已读取原发送清单和人工回执；渠道独立送达仍需按原记录核对。');
      requestAnimationFrame(()=>{manifestRef.current?.scrollIntoView({block:'start'});manifestRef.current?.focus({preventScroll:true});});
    }catch(failure){if(request===generation.current)setError(errorMessage(failure));}
    finally{if(request===generation.current)setBusy(false);}
  }

  async function recordReceipt(){
    if(!attempt||!receiptConfirmed||busy)return;
    if(outcome==='sent'&&(!externalId||!evidenceRef)){
      setError('登记已发送时必须填写外部消息标识和回执依据。');return;
    }
    const body={
      delivery_id:attempt.id,
      expected_sha256:attempt.sha256,
      outcome,
      observed_at:new Date(observedAt).toISOString(),
      external_id:externalId,
      evidence_ref:evidenceRef,
      confirmed:true,
    };
    const request=++generation.current;setBusy(true);setError('');setNotice('');
    try{
      const value=await api<Delivery>('commerce_message_delivery_record_receipt',{
        ...body,
        idempotency_key:requestKey(keys.current,'receipt',body),
      });
      if(request!==generation.current)return;
      setAttempt(value);setHistory(previous=>[value,...previous.filter(item=>item.id!==value.id)]);
      setReceiptConfirmed(false);
      setNotice('外部回执已按操作者录入记录，仍不代表系统独立验证渠道送达。');
    }catch(failure){if(request===generation.current)setError(errorMessage(failure));}
    finally{if(request===generation.current)setBusy(false);}
  }

  return <div className="r-page r-delivery" data-ai-page="deliveries" data-ai-context={JSON.stringify({source:"local",module:'support',external_execution_allowed:false})}>
    <div className="r-page-heading"><div><h1>消息投递</h1><p>只从已完成本地审阅的准确客服草稿准备外部发送，并登记实际渠道回执。</p></div><Button disabled={busy} onClick={()=>void load()}>刷新</Button></div>
    <p className="adoption-notice">{demo?'合成验证范围':'本机资料范围'} · 本页不会调用飞书、企业微信、微信或钉钉，也不会自动重发。实际发送必须由已授权外部执行者完成。</p>
    <ErrorNotice>{error}</ErrorNotice>{notice&&<p className="adoption-notice" role="status">{notice}</p>}
    <Panel title="选择已审阅客服草稿">
      {reviewedDrafts.length?<><div className="adoption-grid">
        <label className="ui-field">客服草稿<select value={selectedDraft} disabled={busy} onChange={event=>setSelectedDraft(event.target.value)}>{reviewedDrafts.map(item=><option key={item.id} value={item.id}>{item.id} · {String(item.scope?.store_ref||'范围未记录')}</option>)}</select></label>
        <label className="ui-field">外部渠道<select value={channel} disabled={busy} onChange={event=>setChannel(event.target.value)}>{channels.map(item=><option key={item.id} value={item.id}>{item.name} · {readinessLabels[item.readiness]||item.readiness}</option>)}</select></label>
      </div>
      {currentChannel&&<div className="r-release-gates"><p><strong>渠道能力</strong>{currentChannel.adapter_available?'适配器已登记':'缺少适配器'} · {readinessLabels[currentChannel.readiness]||currentChannel.readiness}</p><p><strong>独立送达验收</strong>{currentChannel.delivery_verified?'已验收':'未验收'}</p></div>}
      {draft?<div className="r-delivery-draft"><p><Badge tone={draft.order_context?.status==='current'?'success':'warning'}>{draft.order_context?.status==='current'?'订单依据当前':'订单依据待核'}</Badge> 草稿 {draft.id}</p><blockquote>{String(draft.draft.content.fields?.reply||'回复内容未记录')}</blockquote></div>:<Empty>正在读取所选草稿。</Empty>}
      <label className="ui-field">脱敏接收引用<input value={recipient} maxLength={200} disabled={busy} placeholder="例如 chat.xxxx 或用户中心返回的会话引用" onChange={event=>setRecipient(event.target.value)}/></label>
      <label className="adoption-check"><input type="checkbox" checked={confirmed} disabled={busy} onChange={event=>setConfirmed(event.target.checked)}/>我已核对准确草稿、订单依据、渠道和脱敏接收引用，理解本操作只创建发送清单。</label>
      <div className="adoption-actions"><Button primary disabled={busy||!draft||!channel||!recipient||!confirmed} onClick={()=>void prepare()}>{busy?'处理中…':'准备外部发送'}</Button></div>
      </>:<Empty>当前范围没有已完成本地审阅的客服草稿。请先从订单接续并完成审阅。</Empty>}
    </Panel>
    {attempt&&<div ref={manifestRef} className="r-delivery-manifest" role="region" aria-label="发送清单与人工回执" tabIndex={-1}><Panel title={`发送清单 · ${deliveryLabels[attempt.status]||attempt.status}`}>
      <dl className="r-release-facts"><div><dt>渠道</dt><dd>{attempt.channel_name}</dd></div><div><dt>接收引用</dt><dd>{attempt.recipient_ref}</dd></div><div><dt>消息摘要</dt><dd><code>{attempt.message_sha256}</code></dd></div><div><dt>独立送达</dt><dd>{attempt.delivery_verified?'已验收':'未验收'}</dd></div></dl>
      <blockquote>{attempt.message}</blockquote>
      <form aria-label="登记外部发送回执" onSubmit={event=>{event.preventDefault();void recordReceipt();}}><div className="adoption-grid">
        <label className="ui-field">回执结果<select value={outcome} onChange={event=>setOutcome(event.target.value)}><option value="sent">已发送</option><option value="rejected">已拒绝</option><option value="unknown">结果未知</option></select></label>
        <label className="ui-field">观察时间<input type="datetime-local" required value={observedAt.slice(0,16)} onChange={event=>setObservedAt(event.target.value)}/></label>
        <label className="ui-field">外部消息标识<input value={externalId} maxLength={500} onChange={event=>setExternalId(event.target.value)} placeholder={outcome==='sent'?'必填':'未知时可留空'}/></label>
        <label className="ui-field">回执依据<input value={evidenceRef} maxLength={500} onChange={event=>setEvidenceRef(event.target.value)} placeholder="外部回执编号或私有文件引用"/></label>
      </div>
      <label className="adoption-check"><input type="checkbox" checked={receiptConfirmed} onChange={event=>setReceiptConfirmed(event.target.checked)}/>我确认这是外部渠道产生并由操作者核对的结果；本机不会再次发送。</label>
      <div className="adoption-actions"><Button primary type="submit" disabled={busy||!receiptConfirmed}>登记外部回执</Button></div></form>
      {attempt.receipts.length>0&&<details open><summary>已登记回执</summary><ul>{attempt.receipts.map((item,index)=><li key={index}>{item.outcome} · {item.observed_at} · {item.external_id||'无外部标识'} · {item.evidence_ref||'无依据引用'} · 未独立验证</li>)}</ul></details>}
    </Panel></div>}
    <Panel title="最近发送清单">{history.length?<div className="r-table-wrap" role="region" aria-label="最近发送清单" tabIndex={0}><table className="data-table"><caption className="sr-only">最近发送清单</caption><thead><tr><th scope="col">草稿</th><th scope="col">渠道</th><th scope="col">状态</th><th scope="col">接收引用</th><th scope="col">创建时间</th><th scope="col">操作</th></tr></thead><tbody>{history.map(item=><tr key={item.id}><th scope="row">{item.draft_id}</th><td>{item.channel_name}</td><td>{deliveryLabels[item.status]||item.status}</td><td>{item.recipient_ref}</td><td>{time(item.created_at)}</td><td><Button disabled={busy} onClick={()=>void show(item.id)} aria-label={`查看 ${item.draft_id} 的发送清单`}>查看清单</Button></td></tr>)}</tbody></table></div>:<Empty>尚无发送清单。</Empty>}</Panel>
  </div>;
}
