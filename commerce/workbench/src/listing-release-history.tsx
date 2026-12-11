import {useState} from 'react';
import {api} from './api';
import {Button,ErrorNotice} from './ui';
import type {ListingTarget} from './listing-observation';

export interface ReleaseEvent {
  id:string;sha256:string;action:string;at:string;decision:string;note:string;
  detail?:{capture_for_task?:string};
}

interface HistoryPage {
  id:string;sha256:string;history:ReleaseEvent[];history_next_before_event_id?:string|null;
}

interface Capture {
  schema:string;request_id:string;request_sha256:string;task_id:string;sku:string;adopted:boolean;error:string|null;
  event:{id:string;sha256:string;at:string;action:string};
  sources:{endpoint:string;sha256:string;projection:{status:string;record?:{status?:string;product_id?:string;entity_id?:string}|null}}[];
}

interface DocumentExport {filename:string;content:string}

const actions:Record<string,string>={
  review:'本地审阅',bind:'记录外部任务引用',read_started:'开始只读核对',
  read_completed:'读取回执已留存',read_failed:'读取失败',read_superseded:'旧引用结果未采用',
};
const projectionLabels:Record<string,string>={awaiting_product_readback:'导入已记录，待核对商品'};
const receiptErrors:Record<string,string>={
  listing_release_event_not_found:'这条记录不在当前申请的历史中。',
  listing_release_receipt_not_found:'这条记录没有平台读取回执。',
  listing_release_read_failed:'本次平台回读失败。',
};

export function downloadListingDocument(file:DocumentExport,mediaType:string){
  const url=URL.createObjectURL(new Blob([file.content],{type:mediaType}));
  const link=document.createElement('a');
  link.href=url;
  link.download=file.filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

export function ListingReleaseHistory({request,target,enabled,labels,describeError}:{
  request:HistoryPage;target:ListingTarget;enabled:boolean;labels:Record<string,string>;describeError:(failure:unknown)=>string;
}){
  const [previous,setPrevious]=useState<{entries:ReleaseEvent[];cursor:string|null}|null>(null);
  const [receipt,setReceipt]=useState<{capture:Capture;file:DocumentExport}|null>(null);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const cursor=enabled?(previous?previous.cursor:request.history_next_before_event_id):null;
  const entries=[...new Map([...request.history,...(previous?.entries||[])].map(entry=>[entry.id,entry])).values()];
  function receiptError(failure:unknown){
    return (failure instanceof Error&&receiptErrors[failure.message])||describeError(failure);
  }

  async function read(action:()=>Promise<void>){
    if(busy)return;
    setBusy(true);setError('');
    try{
      await action();
    }catch(e){setError(receiptError(e));}
    finally{setBusy(false);}
  }

  function loadOlder(){
    if(!cursor)return;
    return read(async()=>{
      const response=await api<{request:HistoryPage}>('commerce_listing_release_get',
        {...target,request_id:request.id,history_before_event_id:cursor});
      if(response.request?.id!==request.id||response.request.sha256!==request.sha256)
        throw new Error('listing_release_integrity_failed');
      setPrevious({entries:[...entries,...response.request.history],cursor:response.request.history_next_before_event_id||null});
    });
  }

  function open(entry:ReleaseEvent){
    if(busy)return;
    setError('');
    if(receipt?.capture.event.id===entry.id){setReceipt(null);return;}
    setReceipt(null);
    return read(async()=>{
      const file=await api<DocumentExport>('commerce_listing_release_export',
        {request_id:request.id,receipt_event_id:entry.id,expected_event_sha256:entry.sha256});
      const capture:Capture=JSON.parse(file.content);
      if(capture.schema!=='commerce-private-listing-readback-receipt-v1'||capture.request_id!==request.id
          ||capture.request_sha256!==request.sha256||capture.event?.id!==entry.id||capture.event.sha256!==entry.sha256)
        throw new Error('listing_release_integrity_failed');
      setReceipt({capture,file});
    });
  }

  return <details>
    <summary>申请记录 · {entries.length} 条</summary>
    <ErrorNotice>{error}</ErrorNotice>
    <ul>{entries.map(entry=>{
      const task=entry.detail?.capture_for_task;
      const shown=enabled&&receipt?.capture.event.id===entry.id?receipt:null;
      return <li key={entry.id}>
        <p><time dateTime={entry.at}>{new Date(entry.at).toLocaleString()}</time> · {actions[entry.action]||entry.action}
          {task&&` · 任务 ${task}`}
          {entry.action==='review'&&` · ${labels[entry.decision]||entry.decision} · ${entry.note}`}</p>
        {enabled&&task&&<Button aria-disabled={busy} aria-expanded={!!shown}
          onClick={()=>void open(entry)}>{shown?'收起回执':'查看此回执'}</Button>}
        {shown&&<section aria-label="历史平台回执">
          <p>任务 {shown.capture.task_id} · SKU {shown.capture.sku}</p>
          {!shown.capture.adopted&&<p>此结果未用于更新申请状态。</p>}
          {shown.capture.error&&<p>{receiptError(new Error(shown.capture.error))}</p>}
          {shown.capture.sources.map(source=>{
            const record=source.projection.record;
            return <p key={source.sha256}>{source.endpoint.endsWith('/import/info')?'导入回执':'商品回读'} · {labels[source.projection.status]||projectionLabels[source.projection.status]||source.projection.status}
              {record&&(record.entity_id||record.product_id)&&` · 商品 ID ${record.entity_id||record.product_id}`}
              {record?.status&&` · ${record.status}`}</p>;
          })}
          <p className="r-code">{shown.capture.event.sha256}</p>
          <Button onClick={()=>downloadListingDocument(shown.file,'application/json')}>下载此回执</Button>
        </section>}
      </li>;
    })}</ul>
    {enabled&&(cursor||previous)&&<Button aria-disabled={busy||!cursor} onClick={()=>void loadOlder()}>
      {cursor?'查看更早记录':'已显示全部记录'}
    </Button>}
  </details>;
}
