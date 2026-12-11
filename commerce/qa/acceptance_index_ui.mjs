// Real Chromium acceptance index against an isolated shared service.
import assert from 'node:assert/strict';
import {execFileSync,spawn} from 'node:child_process';
import {createHash} from 'node:crypto';
import {access,mkdir,mkdtemp,readFile,readdir,rm,writeFile} from 'node:fs/promises';
import {homedir,tmpdir} from 'node:os';
import path from 'node:path';
import net from 'node:net';
import {fileURLToPath,pathToFileURL} from 'node:url';

const commerce=path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const output=path.resolve(process.env.QA_OUTPUT_DIR||path.join(commerce,'../.commerce-state/verification/acceptance-index'));
await mkdir(output,{recursive:true});
let playwright;
try{playwright=await import(process.env.PLAYWRIGHT_MODULE||'playwright');}
catch{for(const entry of await readdir(path.join(homedir(),'.npm/_npx')).catch(()=>[])){try{playwright=await import(pathToFileURL(path.join(homedir(),'.npm/_npx',entry,'node_modules/playwright/index.mjs')).href);break;}catch{}}}
assert.ok(playwright,'Use the existing Playwright installation or set PLAYWRIGHT_MODULE.');

const work=await mkdtemp(path.join(tmpdir(),'commerce-acceptance-index-'));
const state=path.join(work,'state');await mkdir(state);
const receipt=path.join(work,'latest.json');
const python=process.env.COMMERCE_PYTHON||'python3';
const pythonOptions={cwd:commerce,encoding:'utf8'};
const candidate=JSON.parse(execFileSync(python,['-c',
  'import json; from pathlib import Path; from verification_scope import required_gate_ids, source_fingerprint, source_hashes; '+
  'manifest=source_hashes(Path.cwd().parent); print(json.dumps(dict(gates=required_gate_ids("full"),manifest=manifest,sha=source_fingerprint(manifest))))',
],pythonOptions));
const initialReceipt={
  run_id:'20261130T000000Z-acceptance-ui',
  profile:'full',
  verification_status:'passed',
  required_gates:candidate.gates,
  commands:candidate.gates.map(id=>({id,status:'passed',exit_code:0})),
  exit_code:0,
  source_hashes:candidate.manifest,
  source_fingerprint_sha256:candidate.sha,
  python_tests:{tests_run:12,modules:['one','two','three']},
  frontend_tests:{tests:8},
  source_drift:[],
  not_run:[],
  unexpected_network_denials:0,
  scratch_cleaned:true,
  finished_at:'2026-11-30T00:00:00+00:00',
};
const publishReceipt=value=>writeFile(receipt,JSON.stringify(value,null,2)+'\n');
await publishReceipt(initialReceipt);

const listener=net.createServer();await new Promise(resolve=>listener.listen(0,'127.0.0.1',resolve));
const port=listener.address().port;await new Promise(resolve=>listener.close(resolve));
const origin=`http://127.0.0.1:${port}`;
const authorization=['Bearer','synthetic-workbench-preview'].join(' ');
const child=spawn(process.env.COMMERCE_PYTHON||'python3',[path.join(commerce,'qa/react_workbench_fixture.py')],{
  cwd:commerce,
  env:{...process.env,COMMERCE_STATE:state,COMMERCE_PORT:String(port),COMMERCE_ACCEPTANCE_RECEIPT:receipt,COMMERCE_QA_ACCEPTANCE_INDEX:'1'},
  stdio:['ignore','ignore','pipe'],
});
let log='';child.stderr.on('data',chunk=>log=(log+chunk.toString()).slice(-16000));
const closed=new Promise(resolve=>child.once('close',resolve));
const checks=[],errors=[],external=[],tools=[];
let browser,page;
const hash=async file=>createHash('sha256').update(await readFile(file)).digest('hex');
const sourceFile=path.join(commerce,'web/workbench.sources.json');
const sourceBefore=await hash(sourceFile);
const check=name=>checks.push({name,passed:true});
const invoke=async(tool,args={})=>{
  const response=await fetch(origin+'/v1/invoke',{method:'POST',headers:{authorization,'content-type':'application/json'},body:JSON.stringify({tool,arguments:args,client:'test'})});
  assert.equal(response.status,200,tool+' failed');return response.json();
};
const mcp=async()=>new Promise((resolve,reject)=>{
  const mcpProcess=spawn(process.env.COMMERCE_PYTHON||'python3',[path.join(commerce,'mcp_server.py'),'codex'],{
    env:{...process.env,COMMERCE_STATE:state,COMMERCE_PORT:String(port)},stdio:['pipe','pipe','pipe'],
  });
  let stdout='',stderr='';mcpProcess.stdout.on('data',chunk=>stdout+=chunk);mcpProcess.stderr.on('data',chunk=>stderr+=chunk);
  mcpProcess.on('error',reject);mcpProcess.on('close',code=>{
    if(code)return reject(Error(stderr||'mcp failed'));
    resolve(stdout.trim().split('\n').filter(Boolean).map(JSON.parse));
  });
  for(const [id,method,params] of [
    [1,'initialize',{protocolVersion:'2025-11-25'}],
    [2,'tools/list',{}],
    [3,'tools/call',{name:'commerce_acceptance_index',arguments:{}}],
    [4,'tools/call',{name:'commerce_acceptance_handoff_export',arguments:{}}],
  ])mcpProcess.stdin.write(JSON.stringify({jsonrpc:'2.0',id,method,params})+'\n');
  mcpProcess.stdin.end();
});

try{
  let ready=false;
  for(let index=0;index<100;index++){
    if(child.exitCode!==null)break;
    try{if((await fetch(origin+'/v1/health',{headers:{authorization}})).ok){ready=true;break;}}catch{}
    await new Promise(resolve=>setTimeout(resolve,100));
  }
  assert.ok(ready,'Shared fixture did not start: '+log);
  const api=await invoke('commerce_acceptance_index');
  assert.equal(api.schema,'commerce-acceptance-index-v1');
  assert.equal(api.read_only,true);
  assert.equal(api.actions_enabled,false);
  assert.equal(api.external_execution_allowed,false);
  assert.equal(api.summary.requirements_total,42);
  assert.equal(api.summary.local_evidence_linked,42);
  assert.equal(api.engineering.passed_gates,candidate.gates.length);
  assert.equal(api.engineering.required_gates,candidate.gates.length);
  assert.equal(api.engineering.synthetic,true);
  assert.equal(api.engineering.status,'fixture_passed');
  assert.equal(api.engineering.source_binding.status,'matched');
  const transcript=await mcp();
  const tool=transcript[1].result.tools.find(item=>item.name==='commerce_acceptance_index');
  assert.ok(tool);assert.equal(tool.annotations.readOnlyHint,true);assert.equal(tool.annotations.openWorldHint,false);
  assert.equal(transcript[2].result.structuredContent.summary.requirements_total,42);
  const exportTool=transcript[1].result.tools.find(item=>item.name==='commerce_acceptance_handoff_export');
  assert.ok(exportTool);assert.equal(exportTool.annotations.readOnlyHint,true);assert.equal(exportTool.annotations.openWorldHint,false);
  assert.equal(transcript[3].result.structuredContent.schema,'commerce-external-acceptance-handoff-v1');
  const evidenceTool=transcript[1].result.tools.find(item=>item.name==='commerce_acceptance_evidence_record');
  assert.ok(evidenceTool);assert.equal(evidenceTool.annotations.readOnlyHint,false);assert.equal(evidenceTool.annotations.openWorldHint,false);
  const previewTool=transcript[1].result.tools.find(item=>item.name==='commerce_acceptance_handoff_preview');
  assert.ok(previewTool);assert.equal(previewTool.annotations.readOnlyHint,true);assert.equal(previewTool.annotations.openWorldHint,false);
  const batchTool=transcript[1].result.tools.find(item=>item.name==='commerce_acceptance_handoff_import');
  assert.ok(batchTool);assert.equal(batchTool.annotations.readOnlyHint,false);assert.equal(batchTool.annotations.openWorldHint,false);
  check('read_only_http_and_mcp_contract');

  let executablePath=process.env.CHROME_PATH;
  if(!executablePath){try{await access('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome');executablePath='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';}catch{}}
  browser=await playwright.chromium.launch({headless:true,...(executablePath?{executablePath}:{})});
  const context=await browser.newContext({viewport:{width:1440,height:960}});
  await context.route('**/*',route=>{
    const url=route.request().url();
    if(url.startsWith(origin+'/')||/^(data|blob|about):/.test(url))return route.continue();
    external.push(new URL(url).origin);return route.abort();
  });
  page=await context.newPage();
  page.on('pageerror',error=>errors.push(error.message));
  page.on('request',request=>{
    if(!request.url().endsWith('/v1/invoke'))return;
    try{tools.push(JSON.parse(request.postData()||'{}').tool);}catch{}
  });
  await page.goto(origin+'/login?token=synthetic-workbench-preview');
  await page.goto(origin+'/workspace?host=harness&tab=acceptance&demo=true');
  await page.getByRole('heading',{name:'验收记录',level:1,exact:true}).waitFor();
  await page.locator('.acceptance-table tbody tr[data-requirement-id]').first().waitFor();
  assert.equal(await page.locator('.acceptance-table tbody tr[data-requirement-id]').count(),42);
  const summaryText=await page.locator('.acceptance-summary').innerText();
  assert.match(summaryText,/42[\s\S]*42\/42[\s\S]*0\/42/);
  assert.ok(summaryText.includes(`${candidate.gates.length}/${candidate.gates.length}`));
  await page.locator('.acceptance-evidence-grid').getByText('合成门禁通过',{exact:true}).waitFor();
  assert.match(await page.locator('.acceptance-evidence-grid').innerText(),/真实店铺与履约/);
  assert.ok(tools.includes('commerce_acceptance_index'));
  check('all_42_requirements_and_evidence_lanes_render');

  const changedPath='commerce/qa/test_live_connections.py';
  assert.ok(candidate.manifest[changedPath]);
  const historical={...candidate.manifest,[changedPath]:'0'.repeat(64)};
  const historicalSha=execFileSync(python,['-c',
    'import json,sys; from verification_scope import source_fingerprint; print(source_fingerprint(json.load(sys.stdin)))',
  ],{...pythonOptions,input:JSON.stringify(historical)}).trim();
  await publishReceipt({...initialReceipt,source_hashes:historical,source_fingerprint_sha256:historicalSha});
  await page.getByRole('button',{name:'刷新索引',exact:true}).press('Enter');
  await page.locator('.acceptance-evidence-grid').getByText('旧版本门禁通过',{exact:true}).waitFor();
  await page.getByText('1 个文件与回执不同',{exact:true}).waitFor();
  await page.getByRole('button',{name:'查看 B02 Ozon 数据 验收依据',exact:true}).press('Enter');
  const changedLink=page.getByRole('dialog').locator('li').filter({hasText:changedPath});
  await changedLink.getByText('源码已变更',{exact:true}).waitFor();
  await page.getByRole('dialog').getByRole('button',{name:'关闭弹窗',exact:true}).click();
  const historicalWire=await invoke('commerce_acceptance_index');
  assert.equal(historicalWire.engineering.recorded_status,'passed');
  assert.equal(historicalWire.engineering.status,'stale');
  assert.equal(historicalWire.summary.external_signoff_recorded,0);
  const historicalHandoff=await invoke('commerce_acceptance_handoff_export');
  assert.equal(historicalHandoff.generated_from.engineering_status,'stale');
  await publishReceipt(initialReceipt);
  await page.getByRole('button',{name:'刷新索引',exact:true}).press('Enter');
  await page.locator('.acceptance-evidence-grid').getByText('合成门禁通过',{exact:true}).waitFor();
  check('source_drift_marks_historical_receipt_and_evidence_links');

  const downloadPromise=page.waitForEvent('download');
  await page.getByRole('button',{name:'导出外部验收交接包',exact:true}).click();
  const handoff=JSON.parse(await readFile(await(await downloadPromise).path(),'utf8'));
  assert.equal(handoff.schema,'commerce-external-acceptance-handoff-v1');
  assert.equal(handoff.handoff_status,'awaiting_external_evidence');
  assert.equal(handoff.export_is_evidence,false);
  assert.equal(handoff.external_execution_allowed,false);
  assert.equal(handoff.requirements.length,42);
  assert.match(handoff.package_sha256,/^[a-f0-9]{64}$/);
  const exportB02=handoff.requirements.find(row=>row.id==='B02');
  assert.ok(exportB02);assert.match(exportB02.required_external_evidence,/OGL 30 天/);
  assert.equal(exportB02.return_record.result,null);assert.equal(exportB02.return_record.reviewer,'');assert.equal(exportB02.return_record.confirmed,false);
  assert.ok(!JSON.stringify(handoff).includes('/Users/'));
  await page.getByText(/已生成 42 项外部取证模板；导出不表示验收通过/).waitFor();
  await page.evaluate(()=>{document.getElementById('main-workspace')?.scrollTo(0,0);scrollTo(0,0);});
  await page.screenshot({path:path.join(output,'acceptance-handoff-1440-light.png')});
  check('external_handoff_is_template_not_acceptance');

  await page.locator('#acceptance-group').selectOption('automation');
  await page.waitForFunction(()=>document.querySelectorAll('.acceptance-table tbody tr[data-requirement-id]').length===8);
  assert.equal(await page.locator('.acceptance-table tbody tr[data-group=automation]').count(),8);
  check('group_filter_counts_match_contract');
  await page.locator('#acceptance-group').selectOption('all');
  await page.locator('#acceptance-search').fill('OGL 30 天');
  await page.waitForFunction(()=>document.querySelectorAll('.acceptance-table tbody tr[data-requirement-id]').length===1);
  assert.equal(await page.locator('[data-requirement-id=B02]').count(),1);
  const trigger=page.getByRole('button',{name:'查看 B02 Ozon 数据 验收依据',exact:true});
  await trigger.focus();await trigger.press('Enter');
  const dialog=page.getByRole('dialog');
  await dialog.waitFor();
  assert.match(await dialog.innerText(),/OGL 30 天/);
  assert.match(await dialog.innerText(),/present − reserved/);
  assert.match(await dialog.innerText(),/commerce\/qa\/test_live_connections.py/);
  assert.match(await dialog.innerText(),/commerce\/qa\/live_setup_ui.mjs/);
  assert.match(await dialog.innerText(),/本索引没有该需求的外部签收记录/);
  await page.screenshot({path:path.join(output,'acceptance-index-dialog-1440-light.png')});
  await dialog.getByRole('button',{name:'关闭弹窗',exact:true}).click();
  assert.equal(await page.evaluate(()=>document.activeElement?.getAttribute('aria-label')),'查看 B02 Ozon 数据 验收依据');
  await trigger.press('Enter');
  await dialog.waitFor();
  await dialog.getByRole('button',{name:'登记外部证据',exact:true}).click();
  await dialog.getByRole('form',{name:'登记 B02 外部验收证据'}).waitFor();
  await dialog.locator('.acceptance-evidence-form').scrollIntoViewIfNeeded();
  await page.screenshot({path:path.join(output,'acceptance-evidence-form-1440-light.png')});
  await dialog.getByLabel('负责人',{exact:true}).fill('Synthetic responsible owner');
  assert.ok(await dialog.getByLabel('外部观察时间',{exact:true}).inputValue());
  const reviewPackage=JSON.parse((await invoke('commerce_live_scope_review')).content);
  assert.equal(reviewPackage.acceptance_scope.ready,true);
  const scope=reviewPackage.acceptance_scope.scope;
  await dialog.getByRole('button',{name:'填入当前 Ozon 快照范围'}).click();
  assert.equal(await dialog.getByLabel('平台',{exact:true}).inputValue(),scope.platform);
  assert.equal(await dialog.getByLabel('店铺引用',{exact:true}).inputValue(),scope.store_ref);
  assert.equal(await dialog.getByLabel('市场',{exact:true}).inputValue(),scope.market);
  assert.equal(await dialog.getByLabel('对象引用',{exact:true}).inputValue(),scope.object_ref);
  await dialog.getByLabel('环境',{exact:true}).fill('seller-backend-readonly');
  await dialog.getByLabel('来源引用',{exact:true}).fill('synthetic:ozon-backend-export row 1');
  await dialog.getByLabel('来源 SHA-256',{exact:true}).fill('b'.repeat(64));
  await dialog.getByLabel('限制（每行一条，可留空）',{exact:true}).fill('Synthetic browser fixture only');
  await dialog.getByLabel('核对说明',{exact:true}).fill('Synthetic owner checked the exact OGL order range and stock basis.');
  await dialog.getByRole('checkbox',{name:/我确认这是准确外部对象/}).check();
  await dialog.getByRole('button',{name:'保存外部证据记录',exact:true}).click();
  await page.getByText(/外部证据已登记：B02 · recorded_accepted · 计入外部签收/).waitFor();
  await page.waitForFunction(()=>Array.from(document.querySelectorAll('.acceptance-summary dd')).some(node=>node.textContent==='1/42'));
  const afterEvidence=await invoke('commerce_acceptance_index');
  assert.equal(afterEvidence.summary.external_signoff_recorded,1);
  const evidenceB02=afterEvidence.requirements.find(row=>row.id==='B02');
  assert.equal(evidenceB02.external_signoff,'recorded_accepted');
  assert.equal(evidenceB02.current_external_record.reviewer,'Synthetic responsible owner');
  assert.equal(evidenceB02.current_external_record.document_sha256,afterEvidence.source.document_sha256);
  assert.equal(afterEvidence.external_execution_allowed,false);
  await page.locator('[data-requirement-id=B02]').getByRole('button',{name:/查看 B02/}).click();
  await dialog.waitFor();
  assert.match(await dialog.innerText(),/已登记·未独立核实/);
  assert.match(await dialog.innerText(),/Synthetic responsible owner/);
  await dialog.getByRole('button',{name:'关闭弹窗',exact:true}).click();
  check('external_evidence_is_version_bound_and_not_independent_certification');

  const completed=structuredClone(handoff);
  const rights=completed.requirements.find(row=>row.id==='O04');
  rights.return_record={
    lane:'rights',
    result:'accepted',
    reviewer:'Synthetic rights reviewer',
    observed_at:'2026-11-30T10:00:00+00:00',
    valid_until:'2099-12-31T00:00:00+00:00',
    scope:{platform:'',store_ref:'',market:'',object_ref:'synthetic-rights-record',environment:'synthetic-legal-review'},
    source_ref:'synthetic:legal-review record 1',
    source_sha256:'d'.repeat(64),
    notes:'Synthetic rights review completed for this acceptance form.',
    limitations:['Synthetic browser fixture only'],
    confirmed:true,
  };
  const previewCountBefore=(await invoke('commerce_acceptance_index')).summary.external_records_total;
  await page.locator('input[type=file][aria-label="选择外部验收交接包"]').setInputFiles({name:'completed-handoff.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(completed))});
  const importDialog=page.getByRole('dialog').filter({has:page.getByRole('heading',{name:'预览外部验收交接包',exact:true})});
  await importDialog.waitFor();
  assert.match(await importDialog.innerText(),/可以导入/);
  assert.match(await importDialog.innerText(),/需求版本匹配/);
  assert.match(await importDialog.innerText(),/可导入[\s\S]*1/);
  assert.equal((await invoke('commerce_acceptance_index')).summary.external_records_total,previewCountBefore);
  await page.screenshot({path:path.join(output,'acceptance-handoff-import-preview-1440-light.png')});
  await importDialog.getByRole('checkbox',{name:/我核对过预览中的需求/}).check();
  await importDialog.getByRole('button',{name:/导入 1 条外部证据/}).click();
  await page.getByText(/已导入 1 条外部证据记录：O04/).waitFor();
  await importDialog.waitFor({state:'detached'});
  const afterBatch=await invoke('commerce_acceptance_index');
  assert.equal(afterBatch.summary.external_records_total,previewCountBefore+1);
  assert.equal(afterBatch.summary.external_signoff_recorded,2);
  assert.equal(afterBatch.requirements.find(row=>row.id==='O04').current_external_record.reviewer,'Synthetic rights reviewer');
  check('completed_handoff_previews_and_imports_atomically');
  await page.locator('#acceptance-search').fill('');
  await page.locator('.acceptance-index-panel').scrollIntoViewIfNeeded();
  await page.screenshot({path:path.join(output,'acceptance-index-1440-light.png')});
  check('requirement_detail_exposes_local_and_external_boundaries');

  assert.equal((await invoke('commerce_qa_change_acceptance_stock')).snapshot_changed,true);
  const afterSnapshot=await invoke('commerce_acceptance_index');
  const stale=afterSnapshot.requirements.find(row=>row.id==='B02');
  assert.equal(stale.external_signoff,'stale_live_scope');
  assert.equal(stale.current_external_record.id,evidenceB02.current_external_record.id);
  assert.equal(stale.ozon_scope.ready,false);
  assert.equal(afterSnapshot.summary.external_signoff_recorded,1);
  await page.reload();
  const b02Row=page.locator('[data-requirement-id=B02]');
  await b02Row.getByText('待核对当前 Ozon 快照',{exact:true}).waitFor();
  check('ozon_snapshot_change_retires_signoff_and_keeps_history');

  await page.setViewportSize({width:390,height:844});
  await page.evaluate(()=>window.CommerceUI.applyTheme('dark'));
  await page.waitForFunction(()=>document.documentElement.dataset.resolvedTheme==='dark');
  await page.locator('[data-requirement-id=B01]').waitFor();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.evaluate(()=>{document.getElementById('main-workspace')?.scrollTo(0,0);scrollTo(0,0);});
  await page.locator('.r-page-heading .r-actions button').first().waitFor();
  await page.screenshot({path:path.join(output,'acceptance-handoff-390-dark.png')});
  assert.equal(await page.locator('[data-requirement-id=B01]').evaluate(node=>getComputedStyle(node).display),'block');
  const card=page.locator('[data-requirement-id=B01]');
  const labels=await card.locator('td').evaluateAll(nodes=>nodes.map(node=>getComputedStyle(node,'::before').content));
  assert.deepEqual(labels,['"本地依据"','"外部签收"','"核对"']);
  const undersized=await page.locator('.r-page-heading .r-actions button,.acceptance-filters input,.acceptance-filters select,.acceptance-table button').evaluateAll(nodes=>nodes.filter(node=>node.getClientRects().length&&node.getBoundingClientRect().height<44).map(node=>({tag:node.tagName,id:node.id,text:node.textContent,height:node.getBoundingClientRect().height})));
  assert.deepEqual(undersized,[]);
  await page.locator('.acceptance-index-panel').scrollIntoViewIfNeeded();
  await page.screenshot({path:path.join(output,'acceptance-index-390-dark.png')});
  check('responsive_stacked_table_and_dark_theme');

  assert.deepEqual(errors,[]);
  assert.deepEqual(external,[]);
  assert.equal(await hash(sourceFile),sourceBefore,'Shared workbench sources changed during acceptance index run');
  const report={
    schema:'acceptance-index-browser-v1',
    status:'Passed',
    completed:true,
    synthetic:true,
    indexReadOnly:true,
    localEvidenceWriteOnly:true,
    externalExecutionAllowed:false,
    requirementsTotal:api.summary.requirements_total,
    localEvidenceLinked:api.summary.local_evidence_linked,
    externalSignoffRecorded:api.summary.external_signoff_recorded,
    syntheticExternalSignoffRecorded:afterEvidence.summary.external_signoff_recorded,
    syntheticExternalRecordId:evidenceB02.current_external_record.id,
    syntheticExternalSignoffAfterBatch:afterBatch.summary.external_signoff_recorded,
    syntheticBatchImportCount:afterBatch.summary.external_records_total-previewCountBefore,
    receiptRunId:api.engineering.run_id,
    receiptSynthetic:api.engineering.synthetic,
    sourceSha256:sourceBefore,
    groupCounts:api.source.group_counts,
    checks,
    page_errors:errors,
    external_requests:external,
  };
  await writeFile(path.join(output,'acceptance-index-browser.json'),JSON.stringify(report,null,2)+'\n');
  console.log(JSON.stringify({completed:true,checks:checks.length,screenshots:7,requirements:report.requirementsTotal}));
}catch(error){
  if(page){
    await page.screenshot({path:path.join(output,'acceptance-index-failure.png')}).catch(()=>{});
    await writeFile(path.join(output,'acceptance-index-failure.json'),JSON.stringify({
      status:'Failed',message:error.message,checks,errors,external,
      text:await page.locator('body').innerText().catch(()=>''),
    },null,2)+'\n').catch(()=>{});
  }
  console.error(log);throw error;
}finally{
  await browser?.close();
  if(child.exitCode===null)child.kill('SIGTERM');
  await Promise.race([closed,new Promise(resolve=>setTimeout(resolve,5000))]);
  if(child.exitCode===null)child.kill('SIGKILL');
  await rm(work,{recursive:true,force:true});
}
