import test from 'node:test';
import assert from 'node:assert/strict';
import {readOrderReceipt} from '../src/task-order-evidence.ts';

function fixture(){
  const task={id:'task-a',input:{agent_role:'controller',return_tool:'commerce_order_support_prepare',order_source:'source-a',
    scope:{platform:'ozon',store_ref:'demo',market:'RU',order_id:'order-a',line_id:'line-a'},
    return_arguments:{demo:true,order_id:'order-a:line-a',expected_source_sha256:'line-hash',import_batch_id:'batch-a'}}};
  const prepared={context:{scope:{demo:true,platform:'ozon',store_id:'demo',market:'RU'},order:{id:'order-a:line-a',order_id:'order-a',line_id:'line-a',source_sha256:'line-hash',import_batch_id:'batch-a'}},
    sources:[{kind:'facts',id:'source-a',sha256:'facts-hash',version:3}]};
  const workflow={schema:'order-receipt-workflow-v1',order_id:'order-a',line_id:'line-a',tasks:{
    'task-a':{role:'controller',status:'HOLD',requirements:[{owner:'出纳',documents:'贷记流水',match:'付款编号',missing:'流水待补'}]},
    'task-b':{role:'fulfiller',status:'HOLD',requirements:[]}}};
  const source={current:true,version:3,sha256:'facts-hash',fresh:true,document:{records:[{key:'order_receipt_workflow',value:workflow}]}};
  const request=async (tool,args)=>{
    if(tool==='commerce_order_support_prepare'){assert.deepEqual(args,task.input.return_arguments);return prepared;}
    assert.equal(tool,'commerce_business_source_get');assert.deepEqual(args,{source_id:'source-a',version:3});return source;
  };
  return {task,prepared,workflow,source,read:()=>readOrderReceipt(request,task,true)};
}
test('order receipt projects only the current task and its bound version',async()=>{
  const f=fixture();const view=await f.read();assert.equal(view.prepared,f.prepared);assert.deepEqual(view.checklist.requirements,f.workflow.tasks['task-a'].requirements);
  f.source.document.records=[];assert.equal((await f.read()).checklist,null);
});
test('another line, mode, stale head or reassigned task cannot supply this checklist',async()=>{
  for(const change of [
    f=>{f.prepared.context.order.line_id='other';},f=>{f.prepared.context.scope.demo=false;},
    f=>{f.source.current=false;},f=>{f.source.sha256='other';},f=>{f.workflow.line_id='other';},
    f=>{f.workflow.tasks['task-a'].role='fulfiller';},f=>{delete f.workflow.tasks['task-a'];},
    f=>{f.workflow.tasks['task-a'].requirements[0].documents=null;}
  ]){const f=fixture();change(f);await assert.rejects(f.read(),/order_support/);}
});
