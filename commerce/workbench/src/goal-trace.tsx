import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import { adoptionErrorText as errorText } from './adoption-errors';
import { Badge, Button, Empty, ErrorNotice } from './ui';

interface TraceArtifact {
  id: string;
  kind: string | null;
  sha256: string | null;
  created_at: number | null;
  intact: boolean;
}

interface TraceStep {
  id: string;
  title: string;
  predecessors: string[];
  task: {id: string; kind: string; title: string; status: string} | null;
  local_attempts: {
    operation: string | null;
    requested_at: number | null;
    started_at: number | null;
    finished_at: number | null;
    status: string;
    attempt: number | null;
    error: string | null;
  }[];
  runs: {id: string; status: string; created_at: number | null; updated_at: number | null}[];
  host_attempts: {
    id: string;
    run_id: string;
    phase: string | null;
    generation: number;
    host: string | null;
    status: string;
    created_at: number | null;
    updated_at: number | null;
  }[];
  artifacts: TraceArtifact[];
  unresolved: string[];
}

interface TraceResult {
  schema: 'commerce-goal-trace-v1';
  case_id: string;
  case_name: string;
  goal: string | null;
  demo: boolean;
  plan_revision: number;
  plan_stale: boolean;
  steps: TraceStep[];
  summary: {
    steps: number;
    linked_steps: number;
    unlinked_steps: number;
    runs: number;
    artifacts: number;
    unresolved_steps: number;
  };
  unscoped_artifacts: number;
  read_only: true;
  actions_enabled: false;
  external_execution_allowed: false;
  trace_sha256: string;
}

const unresolvedLabels: Record<string,string> = {
  missing_predecessor_reference: '前置步骤引用缺失',
  task_unlinked: '尚未关联原任务',
  task_not_found: '关联任务已不存在',
  task_needs_attention: '任务需要人工核对',
  task_not_terminal: '任务尚未结束',
  host_attempt_needs_attention: '宿主尝试结果需核对',
};

export function GoalTracePanel({caseId,stepId,planRevision,onTask}:{
  caseId:string;
  stepId:string;
  planRevision:number;
  onTask:(taskId:string)=>void;
}) {
  const panel=useRef<HTMLDetailsElement>(null);
  const generation=useRef(0);
  const busyRef=useRef(false);
  const [data,setData]=useState<TraceResult|null>(null);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  useEffect(()=>{
    generation.current++;
    busyRef.current=false;
    setData(null);
    setBusy(false);
    setError('');
  },[caseId,stepId,planRevision]);
  async function load(){
    if(!caseId||!stepId||busyRef.current)return;
    busyRef.current=true;
    const request=++generation.current;
    setBusy(true);
    setError('');
    try{
      const result=await api<TraceResult>('commerce_goal_trace_get',{case_id:caseId});
      if(request===generation.current)setData(result);
    }catch(failure){
      if(request===generation.current)setError(errorText(failure));
    }finally{
      if(request===generation.current){
        busyRef.current=false;
        setBusy(false);
      }
    }
  }
  const step=data?.steps.find(item=>item.id===stepId);
  return <details ref={panel} className="goal-trace" onToggle={()=>{
    if(panel.current?.open&&!data&&!busyRef.current)void load();
  }}>
    <summary>执行链证据</summary>
    <div className="r-form-actions">
      <Button disabled={busy} onClick={()=>void load()}>刷新执行链</Button>
      {data?.demo&&<Badge>示例数据</Badge>}
      {data&&<span className="r-footnote">目标追踪 {data.trace_sha256.slice(0,12)}</span>}
    </div>
    <ErrorNotice>{error}</ErrorNotice>
    {busy&&!data?<Empty>正在读取目标链路…</Empty>:data&&!step?<Empty>当前步骤不在最新计划中。</Empty>:step?<>
      {data?.plan_stale&&<p role="status">计划依据已变化；以下保留已保存修订的原执行链。</p>}
      <dl className="goal-trace-summary">
        <div><dt>任务</dt><dd>{step.task?.title||'未关联'}</dd></div>
        <div><dt>状态</dt><dd>{step.task?window.CommerceUI.status(step.task.status).label:'待补齐'}</dd></div>
        <div><dt>前置</dt><dd>{step.predecessors.length} 项</dd></div>
        <div><dt>尝试</dt><dd>{step.local_attempts.length+step.runs.length+step.host_attempts.length} 项</dd></div>
        <div><dt>产物</dt><dd>{step.artifacts.length} 项</dd></div>
      </dl>
      {step.unresolved.length>0&&<ul className="goal-trace-gaps">{step.unresolved.map(value=><li key={value}>{unresolvedLabels[value]||value}</li>)}</ul>}
      {step.local_attempts.length>0&&<section><h3>本地执行尝试</h3><ul className="goal-trace-list">{step.local_attempts.map((attempt,index)=><li key={index}><span>{attempt.operation||'本地操作'} · 尝试 {attempt.attempt??'未知'}</span><Badge>{attempt.status==='completed'?'已结束':attempt.status==='failed'?'失败':'结果待核对'}</Badge></li>)}</ul></section>}
      {step.runs.length>0&&<section><h3>模型请求</h3><ul className="goal-trace-list">{step.runs.map(run=><li key={run.id}><span>请求 #{run.id.slice(0,8)}</span><Badge>{run.status}</Badge></li>)}</ul></section>}
      {step.host_attempts.length>0&&<section><h3>宿主尝试</h3><ul className="goal-trace-list">{step.host_attempts.map(attempt=><li key={attempt.id}><span>{attempt.host||'未知宿主'} · {attempt.phase||'阶段未知'}</span><Badge>{attempt.status}</Badge></li>)}</ul></section>}
      {step.artifacts.length>0&&<section><h3>关联产物</h3><ul className="goal-trace-list">{step.artifacts.slice(0,10).map(artifact=><li key={artifact.id}><span>{artifact.kind||'产物'} · #{artifact.id.slice(0,8)}</span><Badge tone={artifact.intact?'success':'danger'}>{artifact.intact?'哈希一致':'需核对'}</Badge></li>)}</ul>{step.artifacts.length>10&&<p className="r-footnote">仅显示最近 10 项；另有 {step.artifacts.length-10} 项。</p>}</section>}
      {step.task&&<div className="r-form-actions"><Button onClick={()=>onTask(step.task!.id)}>查看原任务</Button></div>}
    </>:null}
  </details>;
}
