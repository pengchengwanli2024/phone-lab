import test from 'node:test';
import assert from 'node:assert/strict';
import {build} from 'esbuild';
import {createRequire} from 'node:module';

const bundle=await build({
  entryPoints:['src/experiment-ledger.tsx'],bundle:true,write:false,format:'cjs',platform:'node',
  loader:{'.css':'empty'},external:['react','react-dom/server'],nodePaths:[process.cwd()],
});
const require=createRequire(process.cwd()+'/package.json'),module={exports:{}};
new Function('require','module','exports',bundle.outputFiles[0].text)(require,module,module.exports);
const {ExperimentLedger,designProblem,surfaceError}=module.exports;
const React=require('react'),{renderToStaticMarkup}=require('react-dom/server');

const valid={subject:'Synthetic object',case_id:null,platform:'ozon',market:'RU',store_ref:'synthetic-store',
  hypothesis:'Synthetic hypothesis',primary_metric:'conversion',changed_variable:'main image',higher_is_better:true,
  baseline_label:'Baseline',variant_label:'Variant',audience:'Synthetic audience',planned_start:'2026-12-01',
  planned_end:'2026-12-14',min_sample_per_arm:100,budget_cap:null,budget_currency:null,source_ref:'synthetic:brief'};

test('experiment page states the freeze, source and no-external-action boundary',()=>{
  const html=renderToStaticMarkup(React.createElement(ExperimentLedger,{demo:true}));
  assert.match(html,/可追踪增长实验/);
  assert.match(html,/先冻结单一变量/);
  assert.match(html,/不自动调价、改广告或发布/);
  assert.match(html,/保存实验草稿/);
  assert.doesNotMatch(html,/立即发布|自动扩量/);
});

test('experiment design rejects missing fields and impossible sample/period/budget values',()=>{
  assert.equal(designProblem(valid),'');
  assert.match(designProblem({...valid,changed_variable:''}),/补齐/);
  assert.match(designProblem({...valid,planned_end:'2026-11-30'}),/结束日期/);
  assert.match(designProblem({...valid,min_sample_per_arm:29}),/30/);
  assert.match(designProblem({...valid,budget_cap:10,budget_currency:null}),/同时填写/);
});

test('experiment source and revision errors retain actionable recovery text',()=>{
  assert.match(surfaceError(Error('experiment_revision_conflict')),/刷新/);
  assert.match(surfaceError(Error('experiment_period_overlap')),/不能重复计数/);
  assert.match(surfaceError(Error('invalid_experiment_primary_metric')),/字段格式/);
});
