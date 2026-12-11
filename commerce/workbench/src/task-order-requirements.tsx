import { useEffect,useRef,useState } from 'react';
import { api,errorText } from './api';
import { Badge,Button,ErrorNotice } from './ui';
import { readOrderReceipt,type OrderReceipt } from './task-order-evidence';
import type { PreparedOrderSupport } from './order-support';
import type { Task } from './types';

export function OrderRequirements({task,demo,onOpen}:{task:Task;demo:boolean;onOpen:(p:PreparedOrderSupport)=>Promise<void>}) {
  const [receipt,setReceipt]=useState<OrderReceipt|null>(null),[error,setError]=useState(''),[opening,setOpening]=useState(false);
  const generation=useRef(0);
  useEffect(()=>{
    const id=++generation.current;setReceipt(null);setError('');setOpening(false);
    readOrderReceipt(api,task,demo).then(v=>{if(id===generation.current)setReceipt(v);},
      e=>{if(id===generation.current)setError(errorText(e));});
    return ()=>{generation.current++;};
  },[task,demo]);
  async function open(){
    const id=generation.current;setOpening(true);setError('');
    try {
      const latest=await readOrderReceipt(api,task,demo);
      if(id!==generation.current)return;
      setReceipt(latest);await onOpen(latest.prepared);
    } catch(e){if(id===generation.current)setError(errorText(e));}
    finally{if(id===generation.current)setOpening(false);}
  }
  const checklist=receipt?.checklist;
  return <section aria-label="原单补证" className="adoption-item">
    <h4>原单补证</h4><ErrorNotice>{error}</ErrorNotice>
    {receipt && <><p className="adoption-scope">发货单 {receipt.prepared.context.order.order_id} · 商品行 {receipt.prepared.context.order.line_id}{checklist && ' · 事实 v'+checklist.version}</p>
      {checklist && <><Badge tone="gray">{checklist.status==='HOLD'?'暂缓，待补证':checklist.status}</Badge>{!checklist.fresh && <p>资料有效期已过，请回原单复核。</p>}
        <ul className="adoption-list">{checklist.requirements.map((r,i)=><li className="adoption-item" key={r.owner+i}>
          <strong>{r.owner}</strong><p>原始单据 · {r.documents}</p><p>逐件匹配 · {r.match}</p>{r.missing && <p>待补 · {r.missing}</p>}
        </li>)}</ul></>}
      <Button primary disabled={opening} onClick={()=>void open()}>回原单复核</Button>
    </>}{!receipt && !error && <p role="status">正在读取原单资料…</p>}
  </section>;
}
