export interface ImportBatch {
  id: string; sha256: string; filename: string; status: string; synthetic: boolean;
  scope: { platform: string; store_ref: string; market: string }; row_count: number; valid_count: number;
  accepted_count: number; duplicate_count: number; quarantined_count: number; preview_truncated: boolean;
  preview: { row: number; record: Record<string, string | number> }[];
  quarantined: { row: number; code: string }[];
  sales_by_currency: { currency: string; order_count: number; line_count: number; unit_count: number; gross_sales: string }[];
}
export type LocalOperation = 'report'|'intel_review'|'unit_economics'|'restock_plan';
export interface PlanStep { id: string; title: string; task_id?: string; success_criteria?: string; local_operation?: LocalOperation }
export interface Plan { goal: string; steps: PlanStep[]; graph: { edges: { from: string; to: string }[]; positions: Record<string, { x: number; y: number }> } }
export interface PlanProgressStep { id: string; title: string; state: 'completed'|'in_progress'|'ready'|'blocked'|'needs_task'|'needs_success_criteria'|'needs_attention'; reason: string|null; task_id?: string; task_status: string|null; success_criteria_present: boolean; warnings: string[]; predecessors: {id:string;title:string;state:string}[]; blocked_by: string[] }
export interface PlanProgress { steps: PlanProgressStep[]; counts: Record<string,number>; next_ready_step_ids: string[]; can_advance: boolean; execution_mode: 'existing_tasks_only'; actions_enabled: false; external_execution_allowed: false }
export interface PlanSnapshot { versions?: { revision: number; payload: Plan; stale: boolean; sha256: string; created_at: string }[]; case_id: string; name: string; revision: number; source_sha256: string; stale: boolean; payload: Plan; tasks: { id: string; status: string; input: { title?: string } }[]; progress: PlanProgress }
export interface WorkflowScheduleDispatch { id:string; policy_id:string; step_id:string; step_title:string; task_id:string; operation:LocalOperation; plan_revision:number; source_sha256:string; status:string; error?:string|null; created:number; updated:number }
export interface WorkflowSchedulePolicy { id:string; case_id:string; plan_revision:number; source_sha256:string; max_runs_per_day:number; expires_at:number|null; enabled:boolean; halted_reason:string|null; revision:number; created:number; updated:number; active:boolean; plan_current:boolean; dispatches:WorkflowScheduleDispatch[]; local_only:true; external_execution_allowed:false }
export interface WorkflowScheduleResponse { policies:WorkflowSchedulePolicy[]; local_operations:LocalOperation[]; local_only:true; external_execution_allowed:false }
export interface Binding { source_id: string; version: number; sha256: string; record_key: string; quote: string }
export interface MemoryItem {
  id: string; layer: 'L1' | 'L2' | 'L3'; content: string; title?: string; status: string; effective_status: string;
  revision: number; sha256: string; synthetic: boolean; bindings?: Binding[];
  fact_refs?: { id: string; revision: number; sha256: string }[];
  scope: { platform: string; store_ref: string | null; subject_ref: string };
}
export interface BusinessSource {
  id: string; version: number; sha256: string; label: string; kind: string;
  scope: MemoryItem['scope']; fresh: boolean;
}
export function requestKey(keys: Map<string, string>, operation: string, body: object) {
  const identity = operation + ':' + JSON.stringify(body);
  let key = keys.get(identity);
  if (!key) { key = crypto.randomUUID(); keys.set(identity, key); }
  return key;
}
export const memoryStatus: Record<string, string> = { proposed: '待确认', confirmed: '已人工确认', active: '有效摘要', stale: '来源或事实已失效', withdrawn: '已撤回', imported_unverified: '导入资料 · 未核实' };
