import type {OpsAlert} from './types';

export type AlertEvidence=OpsAlert;
export interface AlertEvidenceRow {alert:AlertEvidence;live:boolean}

export const alertHandlingLabels:Record<string,string>={unassigned:'未指派',assigned:'已指派',deferred:'已延后',resolved:'已按原记录解决',reopened:'来源已变化，重新待核'};

export function alertStatusText(alert:AlertEvidence):string {
  if(alert.status==='suspended')return '资料已陈旧 · 已挂起';
  if(alert.status==='resolved')return '已由记录或人工处理关闭';
  const handling=alert.handling;
  if(handling?.status==='assigned'){
    if(handling.due_state==='overdue')return '已指派 · 截止已过';
    if(handling.due_state==='due_soon')return '已指派 · 即将到期';
    return '已指派 · 待处理';
  }
  if(handling?.status==='deferred')return '已延后 · 仍未解决';
  if(handling?.status==='reopened')return '来源已变化 · 重新待核';
  return alert.status==='acknowledged'?'已查看 · 未确认处理':'待查看';
}

export function alertResponsibilityText(alert:AlertEvidence):string {
  const handling=alert.handling;
  if(!handling?.assignee)return '尚未指派负责人';
  const due=handling.due_at?`截止 ${formatAlertTime(handling.due_at)}`:'未设截止时间';
  return `${handling.assignee} · ${due}`;
}

export function formatAlertTime(value:string|null|undefined):string {
  if(!value)return '未提供';
  const parsed=new Date(value);
  return Number.isFinite(parsed.getTime())?parsed.toLocaleString('zh-CN'):'时间待核对';
}

export function localAlertTimeInput(value:string|Date=new Date(Date.now()+24*60*60_000)):string {
  const parsed=value instanceof Date?value:new Date(value);
  if(!Number.isFinite(parsed.getTime()))return '';
  const two=(part:number)=>String(part).padStart(2,'0');
  return `${parsed.getFullYear()}-${two(parsed.getMonth()+1)}-${two(parsed.getDate())}T${two(parsed.getHours())}:${two(parsed.getMinutes())}`;
}

export function alertTimestamp(value:string,field:'due_at'|'deferred_until'):string {
  const parsed=new Date(value);
  if(!value||!Number.isFinite(parsed.getTime()))throw Error('invalid_alert_'+field);
  return parsed.toISOString();
}

// Focus the first control of an opened alert action form synchronously without stealing focus already inside that form.
export function focusAlertActionField<T>(
  target:{isConnected?:boolean;form?:{contains?:(node:T|null)=>boolean}|null;focus:()=>void}|null,
  activeElement:T|null,
):boolean {
  if(!target||target.isConnected===false||target.form?.contains?.(activeElement))return false;
  target.focus();
  return true;
}

// This is a transient UI selection, never a new alert or business state.
export function alertEvidenceKey(row:AlertEvidenceRow,demo:boolean,storeScope:string):string {
  return JSON.stringify([demo,storeScope,row.live,row.alert]);
}
export function selectedAlertEvidence(rows:AlertEvidenceRow[],selection:string,demo:boolean,storeScope:string):AlertEvidenceRow|null {
  return rows.find(row=>alertEvidenceKey(row,demo,storeScope)===selection)||null;
}
