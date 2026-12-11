// Operating loop through the real page and HTTP service. Synthetic state and a scripted
// model only: no network, real model, marketplace, payment or message.
import assert from 'node:assert/strict';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {spawn} from 'node:child_process';
import {readFile,writeFile,mkdtemp,mkdir,readdir,rm} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {tmpdir,homedir} from 'node:os';
import net from 'node:net';
import path from 'node:path';

const root=path.dirname(path.dirname(path.dirname(fileURLToPath(import.meta.url))));
const out=path.resolve(process.env.QA_OUTPUT_DIR||path.join(root,'.local/agent-team/control/operating-loop-ui'));
await mkdir(out,{recursive:true});
let pw;
try{pw=await import(process.env.PLAYWRIGHT_MODULE||'playwright');}catch{
  for(const entry of await readdir(path.join(homedir(),'.npm/_npx')).catch(()=>[])){
    try{pw=await import(pathToFileURL(path.join(homedir(),'.npm/_npx',entry,'node_modules/playwright/index.mjs')).href);break;}catch{}
  }
}
assert.ok(pw,'An existing Playwright installation is required.');
const work=await mkdtemp(path.join(tmpdir(),'phone-lab-loop-'));
const listener=net.createServer();await new Promise(resolve=>listener.listen(0,'127.0.0.1',resolve));
const port=listener.address().port;await new Promise(resolve=>listener.close(resolve));
const origin=`http://127.0.0.1:${port}`;
const futureDate=new Date(Date.now()+86400000),localDate=new Date(futureDate.getTime()-futureDate.getTimezoneOffset()*60000).toISOString().slice(0,16),futureExpiry=Math.floor(new Date(localDate).getTime()/1000);
const child=spawn(process.env.COMMERCE_PYTHON||'python3',[path.join(root,'commerce/qa/react_workbench_fixture.py')],
  {cwd:root,env:{...process.env,COMMERCE_STATE:work,COMMERCE_PORT:String(port),COMMERCE_QA_OPERATING_CONTROL:'1',COMMERCE_QA_OPERATING_LOOP:'1',COMMERCE_QA_AUTONOMY_INTERVAL:'60'},stdio:['ignore','ignore','pipe']});
const stopped=new Promise(resolve=>child.once('close',resolve));let stderr='';child.stderr.on('data',c=>stderr+=c.toString());
const manifest=()=>readFile(path.join(root,'commerce/web/workbench.sources.json')).then(v=>createHash('sha256').update(v).digest('hex'));
const result={scope:'Synthetic isolated Chromium and scripted model; no real model, store, payment or message',completed:false,errors:[],external:[],checks:[],sourceSha256:await manifest()};
const check=name=>result.checks.push({name,passed:true});
let browser,page;
try{
  let ready=false;
  for(let i=0;i<100;i++){
    if(child.exitCode!==null)throw Error('Fixture exited: '+stderr);
    try{ready=(await fetch(origin+'/v1/health',{headers:{authorization:'Bearer synthetic-workbench-preview'}})).ok;}catch{}
    if(ready)break;await new Promise(resolve=>setTimeout(resolve,100));
  }
  assert.ok(ready,'Fixture did not become ready');
  browser=await pw.chromium.launch({headless:true,executablePath:process.env.CHROME_PATH||'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',args:['--use-mock-keychain','--password-store=basic']});
  const context=await browser.newContext({viewport:{width:1440,height:1000}});
  await context.route('**/*',route=>{const u=route.request().url();if(u.startsWith(origin+'/')||/^(data|blob|about):/.test(u))return route.continue();result.external.push(new URL(u).origin);return route.abort();});
  page=await context.newPage();page.on('pageerror',e=>result.errors.push(e.message));
  const invoke=(tool,args={})=>page.evaluate(async([tool,args])=>{const r=await fetch('/v1/invoke',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({tool,arguments:args,client:'browser'})});if(!r.ok)throw Error(tool+' failed');return r.json();},[tool,args]);
  const open=async demo=>{await page.goto(origin+'/workspace?tab=operating-control&demo='+demo);await page.getByRole('heading',{name:'经营回路',exact:true}).waitFor();};
  await page.goto(origin+'/login?token=synthetic-workbench-preview');
  await open(true);
  const panel=page.locator('section.r-panel').filter({has:page.getByRole('heading',{name:'经营回路',exact:true})});
  const button=name=>panel.getByRole('button',{name,exact:true});
  await panel.getByText('还没有开启回路的商品',{exact:false}).waitFor();
  const tasksBefore=(await invoke('commerce_task_list')).tasks.length;

  // 1. A saved grant is disabled and dispatches nothing.
  await button('新建授权').click();
  const choice=panel.locator('#loop-choice');
  await choice.locator('option[value="0"]').waitFor({state:'attached'});await choice.selectOption('0');
  await panel.locator('#loop-level').selectOption('prepare');
  await panel.getByLabel('每日最多派发次数',{exact:true}).fill('1');
  await panel.getByLabel('最多并行请求',{exact:true}).fill('2');
  await panel.getByLabel('有效期（可选）',{exact:true}).fill(localDate);
  assert.ok(await panel.getByRole('checkbox',{name:/市场研究与选品/}).isChecked(),'Workable stages are preselected');
  assert.equal(await panel.getByRole('checkbox',{name:/目标店铺上架与结果回读/}).isChecked(),false,'Listing is never preselected');
  await button('保存授权').click();
  await panel.getByText('授权已保存，仍为未启用。',{exact:false}).waitFor();
  await panel.getByText('未启用',{exact:true}).waitFor();
  let view=await invoke('commerce_operating_loop_get');
  assert.equal(view.grants.length,1);assert.equal(view.grants[0].enabled,false);assert.equal(view.grants[0].synthetic,true);assert.equal(view.grants[0].max_parallel,2);
  assert.equal(view.grants[0].max_runs_per_day,1);assert.equal(view.grants[0].expires_at,futureExpiry);
  await panel.getByText('每日最多 1 次',{exact:false}).waitFor();await panel.getByText('有效至',{exact:false}).waitFor();
  await panel.getByText('最多 2 路并行',{exact:false}).waitFor();
  assert.deepEqual(view.work,[]);assert.equal(view.external_execution_allowed,false);
  check('saved_grant_is_disabled_and_idle');
  check('daily_parallel_and_expiry_fields_persist');

  // 2. Enabling and one explicit check hands the first open stage to its owner.
  await button('启用').click();await panel.getByText('运行中',{exact:true}).waitFor();
  let decided=false;
  for(let i=0;i<60&&!decided;i++){
    await button('立即检查一次').click();
    await panel.locator('.r-loop-status').waitFor();
    decided=await panel.getByRole('heading',{name:/^等你决定/}).isVisible();
    if(!decided)await page.waitForTimeout(300);
  }
  assert.ok(decided,'The scripted stage owner did not return a proposal');
  view=await invoke('commerce_operating_loop_get');
  assert.equal(view.work.length,1);
  assert.deepEqual([view.work[0].stage_id,view.work[0].owner,view.work[0].status],['research','scout','awaiting_decision']);
  assert.equal((await invoke('commerce_task_list')).tasks.length,tasksBefore,'A proposal alone creates no task');
  await panel.getByText('合成验收：补齐当前阶段的岗位产物',{exact:true}).waitFor();
  check('stage_owner_proposal_waits_for_decision');

  // 3. Approval resumes the original handoff exactly once and survives reload.
  await button('批准交接').click();
  await panel.getByText('已批准，原岗位交接任务已登记。',{exact:false}).waitFor();
  view=await invoke('commerce_operating_loop_get');
  assert.equal(view.work[0].status,'completed');
  const task=await invoke('commerce_task_get',{task_id:view.work[0].decision.task_id});
  assert.equal(task.input.organization_case,view.grants[0].target.case_id);assert.equal(task.input.organization_stage,'S1');
  assert.equal((await invoke('commerce_task_list')).tasks.length,tasksBefore+1);
  await open(true);
  await panel.getByText('已结束（1）',{exact:true}).waitFor();
  assert.equal(await panel.getByRole('heading',{name:/^等你决定/}).count(),0);
  check('approval_resumes_original_handoff_once');

  // 4. Unchanged evidence stays idle: no new work item, request or task.
  await button('立即检查一次').click();
  await panel.getByText('证据没有变化，没有新工单。',{exact:false}).waitFor();
  view=await invoke('commerce_operating_loop_get');
  assert.equal(view.work.length,1);assert.equal((await invoke('commerce_task_list')).tasks.length,tasksBefore+1);
  check('unchanged_evidence_stays_idle');

  // 5. Disabling stops later dispatch and keeps the record.
  await button('停用').click();await panel.getByText('未启用',{exact:true}).waitFor();
  assert.equal(await button('立即检查一次').count(),0);
  assert.equal((await invoke('commerce_operating_loop_get')).grants[0].enabled,false);
  check('disable_keeps_history');

  // 6. Three changed-evidence failures halt the grant and keep the failure history.
  await button('新建授权').click();
  await panel.locator('#loop-choice').selectOption('0');
  await panel.locator('#loop-level').selectOption('prepare');
  await panel.getByLabel('每日最多派发次数',{exact:true}).fill('3');
  await panel.getByLabel('最多并行请求',{exact:true}).fill('1');
  for(const row of await panel.locator('.r-loop-stages label').all())if(!(await row.innerText()).includes('市场研究与选品'))await row.locator('input').uncheck();
  await button('保存授权').click();await panel.getByText('授权已保存，仍为未启用。',{exact:false}).waitFor();
  await button('启用').click();await panel.getByText('运行中',{exact:true}).waitFor();
  let failureView=(await invoke('commerce_operating_loop_get')).grants[0];
  const cid=failureView.target.case_id;
  const advanceFailed=async currency=>{
    await invoke('commerce_qa_loop_evidence_change',{case_id:cid,currency});
    const beforeRows=(await invoke('commerce_operating_loop_get')).work.filter(item=>item.grant_id===failureView.id),seen=new Set(beforeRows.map(item=>item.id));
    await invoke('commerce_qa_loop_failure',{count:1});
    await button('立即检查一次').click();
    let rows=[];
    for(let i=0;i<80;i++){rows=(await invoke('commerce_operating_loop_get')).work.filter(item=>item.grant_id===failureView.id);if(rows.some(item=>!seen.has(item.id)))break;await page.waitForTimeout(100)}
    assert.equal(rows.length,beforeRows.length+1,'A failed model dispatch must leave one visible work item');
    const failed=rows.find(item=>!seen.has(item.id));
    assert.equal(failed.status,'failed');assert.equal(failed.error,'agent_case_unavailable');
  };
  await advanceFailed('RUB');await advanceFailed('USD');await advanceFailed('CNY');
  await button('立即检查一次').click();await panel.locator('p.r-loop-status').filter({hasText:'连续三次失败，已自动停用该授权。请核对原因后重新启用。'}).waitFor();
  await panel.getByText('已自动停用',{exact:true}).waitFor();
  failureView=(await invoke('commerce_operating_loop_get')).grants[0];
  assert.equal(failureView.enabled,false);assert.equal(failureView.halted_reason,'consecutive_failures');
  check('consecutive_failures_halt_and_require_review');

  // 7. A future grant becomes visibly expired and refuses a new check.
  const expiring=await invoke('commerce_operating_loop_grant_save',{target:failureView.target,goal:'launch',stages:failureView.stages,level:'prepare',max_runs_per_day:3,max_parallel:1,expires_at:Math.floor(Date.now()/1000)+2,expected_revision:failureView.revision});
  await invoke('commerce_operating_loop_grant_enable',{grant_id:expiring.id,expected_revision:expiring.revision,enabled:true});
  await page.waitForTimeout(2500);await open(true);
  await panel.getByText('已过期',{exact:true}).waitFor();
  await button('立即检查一次').click();await panel.locator('p.r-loop-status').filter({hasText:'该授权已过期。'}).waitFor();
  check('expired_grant_stops_new_dispatch');

  for(const [width,scheme]of [[1440,'light'],[390,'dark']]){
    await page.setViewportSize({width,height:1000});await page.emulateMedia({colorScheme:scheme,reducedMotion:'reduce'});
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    if(width===390){await button('新建授权').click();await panel.locator('#loop-level').waitFor();}
    const fits=await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1);
    assert.ok(fits,'Loop panel horizontal overflow at '+width);
    await page.screenshot({path:path.join(out,`operating-loop-${width}-${scheme}.png`),fullPage:true});
    check(`viewport_${width}_${scheme}`);
  }
  await page.setViewportSize({width:1440,height:1000});

  // Run health: real checks from the isolated service, and the one setting on this panel.
  const health=page.locator('section.r-panel').filter({has:page.getByRole('heading',{name:'运行健康',exact:true})});
  await health.getByText('后台工作器',{exact:true}).waitFor();
  const read=await invoke('commerce_operating_health_get');
  assert.ok(read.checks.some(item=>item.id==='stability'),'Run health exposes the independent collection window');
  await health.getByText('采集稳定性',{exact:true}).waitFor();
  assert.equal(read.auto_backup,false,'Automatic backup is off until explicitly enabled');
  assert.equal(await health.locator('.r-oc-records>li').count(),read.checks.length);
  const first=await health.locator('.r-oc-records>li').first().innerText(),worst=read.checks.find(c=>c.status==='critical')||read.checks.find(c=>c.status==='warning');
  if(worst)assert.ok(first.includes(worst.label)||read.checks.filter(c=>c.status===worst.status).some(c=>first.includes(c.label)),'Problems are listed first');
  assert.ok(await health.getByText('依赖本机保持登录和不休眠',{exact:false}).isVisible());
  await health.getByRole('button',{name:'开启每日自动备份',exact:true}).click();
  await health.getByRole('button',{name:'关闭每日自动备份',exact:true}).waitFor();
  assert.equal((await invoke('commerce_operating_health_get')).auto_backup,true);
  await open(true);
  await health.getByRole('button',{name:'关闭每日自动备份',exact:true}).click();
  await health.getByRole('button',{name:'开启每日自动备份',exact:true}).waitFor();
  assert.equal((await invoke('commerce_operating_health_get')).auto_backup,false);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  // A check that needs attention must lead somewhere: the fixture has queued tasks nobody will run.
  assert.equal(read.checks.find(c=>c.id==='unassigned').status,'warning');
  await health.getByRole('button',{name:'去任务中心',exact:true}).click();
  await page.locator('.r-app[data-module="tasks"]').waitFor();
  await open(true);
  check('run_health_reads_real_checks_and_backup_setting_persists');

  // 6. The synthetic grant never appears in the live scope.
  await open(false);
  await panel.getByText('还没有开启回路的商品',{exact:false}).waitFor();
  assert.equal(await panel.getByText('便携式榨汁机',{exact:false}).count(),0);
  check('synthetic_does_not_leak_into_live');

  assert.deepEqual(result.errors,[]);assert.deepEqual(result.external,[]);
  assert.equal(await manifest(),result.sourceSha256);result.completed=true;
}catch(e){result.fatal=e.stack;if(page)result.panelText=await page.locator('.r-operating-control').innerText().then(text=>text.slice(0,1500)).catch(()=>null);if(page)await page.screenshot({path:path.join(out,'operating-loop-failure.png'),fullPage:true}).catch(()=>{});}
finally{
  if(browser)await browser.close();child.kill('SIGTERM');await stopped;await rm(work,{recursive:true,force:true});
  result.sourceStable=(await manifest())===result.sourceSha256;
  await writeFile(path.join(out,'operating-loop-browser.json'),JSON.stringify(result,null,2)+'\n');
  if(!result.completed||!result.sourceStable||result.fatal){process.exitCode=1;console.error(result.fatal||'Loop browser acceptance failed');}
  else console.log(JSON.stringify({completed:result.completed,checks:result.checks,sourceStable:result.sourceStable,external:result.external}));
}
