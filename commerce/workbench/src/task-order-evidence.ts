import type { PreparedOrderSupport } from './order-support';
import type { Task } from './types';

type Input = Task['input'];
export interface Requirement { owner:string; documents:string; match:string; missing:string }
interface Checklist { requirements:Requirement[]; status:string; version:number; fresh:boolean }
export interface OrderReceipt { prepared:PreparedOrderSupport; checklist:Checklist|null }
const record = (v:unknown):v is Record<string,unknown> => typeof v==='object' && v!==null && !Array.isArray(v);
const requirement = (v:unknown):v is Requirement => record(v) &&
  ['owner','documents','match','missing'].every(key=>typeof v[key]==='string');
export const isOrderTask=(input:Input)=>input.return_tool==='commerce_order_support_prepare' && typeof input.order_source==='string';

export async function readOrderReceipt(request:<T>(name:string,args:object)=>Promise<T>, task:Task, demo:boolean):Promise<OrderReceipt> {
  const {scope,return_arguments:args,order_source} = task.input;
  if (!isOrderTask(task.input) || !record(scope) || !record(args) || args.demo!==demo)
    throw Error('order_support_scope_mismatch');
  const prepared=await request<PreparedOrderSupport>('commerce_order_support_prepare',args);
  const {order,scope:actual}=prepared.context;
  if (actual.demo!==demo || actual.platform!==scope.platform || actual.store_id!==scope.store_ref || actual.market!==scope.market ||
      order.id!==args.order_id || order.source_sha256!==args.expected_source_sha256 || order.import_batch_id!==args.import_batch_id ||
      order.order_id!==scope.order_id || !scope.line_id || order.line_id!==scope.line_id)
    throw Error('order_support_scope_mismatch');
  const summary=prepared.sources.find(v=>record(v) && v.id===order_source);
  if (!record(summary) || summary.kind!=='facts') throw Error('order_support_scope_mismatch');
  const source=await request<{current:boolean;fresh:boolean;sha256:string;version:number;document:{records:{key:string;value:unknown}[]}}>(
    'commerce_business_source_get',{source_id:order_source,version:summary.version});
  if (!source.current || source.sha256!==summary.sha256 || source.version!==summary.version) throw Error('order_support_source_changed');
  const workflow=source.document.records.find(row=>row.key==='order_receipt_workflow')?.value;
  if (!workflow) return {prepared,checklist:null};
  if (!record(workflow) || workflow.schema!=='order-receipt-workflow-v1' || workflow.order_id!==order.order_id ||
      workflow.line_id!==order.line_id || !record(workflow.tasks)) throw Error('order_support_scope_mismatch');
  const entry=workflow.tasks[task.id];
  if (!record(entry) || entry.role!==task.input.agent_role || typeof entry.status!=='string' ||
      !Array.isArray(entry.requirements) || !entry.requirements.every(requirement)) throw Error('order_support_scope_mismatch');
  return {prepared,checklist:{requirements:entry.requirements,status:entry.status,version:source.version,fresh:source.fresh}};
}
