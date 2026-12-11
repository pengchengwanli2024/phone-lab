import assert from 'node:assert/strict';
import test from 'node:test';
import {build} from 'esbuild';

const bundle=await build({entryPoints:['src/acceptance-index-state.ts'],bundle:true,format:'cjs',write:false,platform:'node'});
const module={exports:{}};new Function('module','exports',bundle.outputText??bundle.outputFiles[0].text)(module,module.exports);
const {engineeringStatus,externalStatus,externalStatusTone,stabilityStatus,visibleRequirements,requirementSummary}=module.exports;

const requirement=(id,title,group='business',extra={})=>({
  id,title,priority:'P0',phase:'M1',group:{id:group,label:group},
  entry:'',acceptance:'可核验',local_evidence:'源码与测试',external_boundary:'外部资料',
  evidence_links:[],local_evidence_present:true,external_signoff:'not_recorded',...extra,
});
const index=(extra={})=>({
  schema:'commerce-acceptance-index-v1',read_only:true,actions_enabled:false,external_execution_allowed:false,checked_at:1,
  source:{document:'prd',document_sha256:'a',requirements_total:2,groups:[],group_counts:{},local_evidence_linked:2,broken_evidence_links:0},
  summary:{requirements_total:2,local_evidence_linked:2,external_signoff_recorded:0,external_signoff_pending:2},
  engineering:{status:'passed',available:true,synthetic:false,required_gates:2,passed_gates:2,source_drift:0,not_run:0,network_denials:0,scratch_cleaned:true,source_binding:{status:'matched'}},
  stability:{status:'not_started_or_unavailable',formal_acceptance:false},external_lanes:[],requirements:[],
  ...extra,
});

test('engineering success requires complete gates and an isolated clean receipt',()=>{
  assert.deepEqual(engineeringStatus(index().engineering),{label:'当前源码工程门禁通过',tone:'green'});
  for(const change of [{passed_gates:1},{source_drift:1},{not_run:1},{network_denials:1},{source_binding:undefined}]){
    assert.deepEqual(engineeringStatus({...index().engineering,...change}),{label:'工程回执待核对',tone:'warning'});
  }
  assert.deepEqual(engineeringStatus({status:'failed',available:true}),{label:'工程门禁未通过',tone:'danger'});
  assert.deepEqual(engineeringStatus({status:'invalid',available:false}),{label:'回执无效',tone:'danger'});
  assert.deepEqual(engineeringStatus({...index().engineering,status:'stale'}),{label:'旧版本门禁通过',tone:'warning'});
  assert.deepEqual(engineeringStatus({...index().engineering,synthetic:true,status:'fixture_passed'}),{label:'合成门禁通过',tone:'blue'});
  assert.deepEqual(engineeringStatus({...index().engineering,profile:'fast'}),{label:'当前源码快速门禁通过',tone:'blue'});
});

test('stability cannot become green without a formal complete window',()=>{
  assert.deepEqual(stabilityStatus({status:'in_progress',formal_acceptance:false}),{label:'观察窗口进行中',tone:'warning'});
  assert.deepEqual(stabilityStatus({status:'passed',formal_acceptance:false}),{label:'稳定性待核对',tone:'warning'});
  assert.deepEqual(stabilityStatus({status:'passed',formal_acceptance:true}),{label:'完整窗口通过',tone:'green'});
});

test('search and group filters only narrow the visible rows',()=>{
  const rows=[
    requirement('B02','Ozon 数据','business',{external_boundary:'OGL 30 天与 present − reserved'}),
    requirement('A01','目标计划','automation'),
  ];
  assert.deepEqual(visibleRequirements(rows,'OGL','all').map(row=>row.id),['B02']);
  assert.deepEqual(visibleRequirements(rows,'','automation').map(row=>row.id),['A01']);
  assert.equal(visibleRequirements(rows,'不存在','all').length,0);
  assert.match(requirementSummary(index()),/2\/2 项可定位本地依据 · 2 项仍待外部签收/);
});

test('external evidence states remain visibly distinct from independent verification',()=>{
  assert.equal(externalStatus.recorded_accepted,'已登记·未独立核实');
  assert.equal(externalStatusTone.recorded_accepted,'green');
  assert.equal(externalStatusTone.recorded_rejected,'danger');
  assert.equal(externalStatusTone.expired,'warning');
  assert.equal(externalStatusTone.stale_requirement_version,'warning');
});
