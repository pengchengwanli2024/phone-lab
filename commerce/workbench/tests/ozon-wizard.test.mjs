import assert from 'node:assert/strict';
import test from 'node:test';
import {build} from 'esbuild';

const bundle=await build({entryPoints:['src/ozon-wizard-state.ts'],bundle:true,format:'cjs',write:false,platform:'node'});
const module={exports:{}};new Function('module','exports',bundle.outputFiles[0].text)(module,module.exports);
const s=module.exports;

test('four views map to exactly the five read-only Ozon tools',()=>{
  assert.deepEqual(s.views,['candidates','verify','content','receipt']);
  assert.deepEqual(Object.values(s.viewTools).sort(),['commerce_listing_lineage_audit','commerce_ozon_candidate_pool','commerce_ozon_receipt_states','commerce_ozon_selection_preflight']);
  assert.equal(s.branchTool,'commerce_ozon_branch_contribution');
  assert.equal(s.economicsTool,'commerce_ozon_dual_economics');
  for(const view of s.views) assert.ok(s.viewTitles[view]);
  assert.deepEqual(s.viewArgs('candidates',{a:1}),{input:{a:1}});
  assert.deepEqual(s.viewArgs('content',{facts:[]}),{document:{facts:[]}});
});

test('publish stays disabled unless the backend reports every gate passed',()=>{
  assert.equal(s.publishEnabled(null),false);
  assert.equal(s.publishEnabled({status:'HOLD',external_publish_button_enabled:false}),false);
  assert.equal(s.publishEnabled({status:'READY_FOR_SUBMISSION',external_publish_button_enabled:true}),true);
  const reasons=s.publishReasons({status:'HOLD',diagnostic_summary:['缺实物包装与该款测试证据'],
    conflicts:[{code:'spec_value_conflict',dimension:'pack_count',message:'维度 pack_count 存在多源冲突'}],
    admission_gates:{saleable:{ready:false,action_required:'补齐准售结论'},importable:{ready:true},shippable:{ready:false,action_required:'补齐承运线路结论'}}});
  assert.deepEqual(reasons,['缺实物包装与该款测试证据','维度 pack_count 存在多源冲突','补齐准售结论','补齐承运线路结论']);
});

test('candidate, receipt summaries and error text never overstate evidence',()=>{
  assert.deepEqual(s.candidateSummary({unique_count:3,unknown_candidates:1,license_blocked_candidates:1,deduplicated:[{dropped_id:'c2',kept_id:'c1'}]}).label,
    '3 条可研究 · 1 条重复合并 · 1 条未评估 · 1 条许可受限');
  assert.equal(s.receiptSummary({can_show_sellable:false,blockers:['import_result','sellable_in_region']}).sellable,false);
  assert.equal(s.receiptSummary({can_show_sellable:true,blockers:[]}).sellable,false);
  assert.equal(s.receiptSummary({can_show_sellable:true,platform_verified:false,blockers:[],
    sellability_evidence:{status:'purchasable',observed_at:'2026-11-23T11:00:00Z',source_ref:'fixture'}}).sellable,true);
  assert.match(s.issueText('branch_rates_must_sum_to_one'),/分支占比之和必须为 1/);
  assert.equal(s.issueText('lineage_invalid_document'),'文案血缘文档结构不完整');
  assert.match(s.issueText('lineage_some_new_code'),/文案血缘校验未通过/);
  assert.equal(s.issueText('something_unknown'),'something_unknown');
});

test('invalid JSON and empty input fail before any request',()=>{
  assert.throws(()=>s.parseJson('', '候选输入'),/候选输入 为空/);
  assert.throws(()=>s.parseJson('{bad', '候选输入'),/候选输入 不是合法 JSON/);
  assert.deepEqual(s.parseJson('{"a":1}', '候选输入'),{a:1});
});
