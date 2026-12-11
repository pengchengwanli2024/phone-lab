// Local PWA preview: owner pairing, hash-only device session, aggregate data and revocation.
import assert from 'node:assert/strict';
import {execFileSync,spawn} from 'node:child_process';
import {mkdtemp,mkdir,readFile,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import path from 'node:path';
import net from 'node:net';
import {fileURLToPath,pathToFileURL} from 'node:url';

assert.ok(process.env.PLAYWRIGHT_MODULE&&process.env.COMMERCE_PYTHON&&process.env.QA_OUTPUT_DIR);
const module=process.env.PLAYWRIGHT_MODULE;
const {chromium}=await import(module.startsWith('file:')?module:pathToFileURL(module).href);
const root=path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const work=await mkdtemp(path.join(tmpdir(),'commerce-mobile-pwa-'));const state=path.join(work,'state');await mkdir(state);
const output=process.env.QA_OUTPUT_DIR;await mkdir(output,{recursive:true});
const listener=net.createServer();await new Promise(resolve=>listener.listen(0,'127.0.0.1',resolve));
const port=listener.address().port;await new Promise(resolve=>listener.close(resolve));
const origin='http://127.0.0.1:'+port,token='synthetic-workbench-preview';
const server=spawn(process.env.COMMERCE_PYTHON,[path.join(root,'qa/react_workbench_fixture.py')],{env:{...process.env,COMMERCE_STATE:state,COMMERCE_PORT:String(port)},stdio:['ignore','ignore','pipe']});
let stderr='';server.stderr.on('data',chunk=>{stderr=(stderr+chunk).slice(-4000)});const ended=new Promise(resolve=>server.once('close',resolve));
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const invoke=async(tool,args={})=>{const response=await fetch(origin+'/v1/invoke',{method:'POST',headers:{authorization:'Bearer '+token,'content-type':'application/json'},body:JSON.stringify({tool,arguments:args,client:'test'})});const body=await response.json();assert.equal(response.status,200,tool+': '+JSON.stringify(body));return body};
const checks=[],errors=[],external=[],calls=[],consoleMessages=[];let browser,page,device;
try{
 let ready=false;for(let index=0;index<140;index++){if(server.exitCode!==null)break;try{await invoke('commerce_task_list');ready=true;break}catch{}await pause(100)}assert.ok(ready,'fixture startup: '+stderr);
 let member=(await invoke('commerce_team_member_save',{member:{label:'合成移动成员'},expected_revision:0,confirmed:true,idempotency_key:'mobile-member'})).members[0];
 member=(await invoke('commerce_team_member_enable',{member_id:member.id,expected_revision:member.revision,enabled:true,confirmed:true,idempotency_key:'mobile-member-enable'})).members[0];
 const {case_id:caseId}=JSON.parse(await readFile(path.join(state,'fixture.json'),'utf8'));
 const workspace=await invoke('commerce_workspace_get',{case_id:caseId});
 const scope=workspace.case.scope;
 const storeRef=execFileSync(process.env.COMMERCE_PYTHON,[
  '-c',
  "import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); row=db.execute(\"SELECT COALESCE(json_extract(scope,'$.store_ref'),connection) FROM org_cases WHERE id=?\",(sys.argv[2],)).fetchone(); print((row or [''])[0] or '')",
  path.join(state,'commerce.sqlite'),
  caseId,
 ],{encoding:'utf8'}).trim();
 assert.ok(storeRef,'fixture store identity');
 let grant=(await invoke('commerce_team_grant_save',{grant:{member_id:member.id,platform:scope.platform,store_ref:storeRef,market:scope.market??'RU',case_id:caseId,actions:['read'],data_scopes:['summary','runtime']},expected_revision:0,confirmed:true,idempotency_key:'mobile-grant'})).grants[0];
 grant=(await invoke('commerce_team_grant_enable',{grant_id:grant.id,expected_revision:grant.revision,enabled:true,confirmed:true,idempotency_key:'mobile-grant-enable'})).grants.find(item=>item.id===grant.id);
 await invoke('commerce_task_create',{idempotency_key:'mobile-scoped-task',kind:'analysis',input:{title:'合成移动任务',organization_case:caseId,execution:'not_requested'}});
 await invoke('commerce_task_create',{idempotency_key:'mobile-unscoped-task',kind:'analysis',input:{title:'不应显示任务',execution:'not_requested'}});
 browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH||'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
 const context=await browser.newContext({viewport:{width:390,height:844}});
 await context.route('**/*',route=>{const url=route.request().url();if(url.startsWith(origin)||/^(about|data|blob):/.test(url))return route.continue();external.push(url);return route.abort()});
 page=await context.newPage();page.on('pageerror',error=>errors.push(error.message));page.on('console',message=>consoleMessages.push(message.text()));
 page.on('request',request=>{if(request.url().endsWith('/v1/invoke')){try{calls.push(request.postDataJSON().tool)}catch{}}});
 await page.goto(origin+'/login?token='+token);await page.goto(origin+'/mobile/');
 await page.getByRole('heading',{name:'移动控制',exact:true}).waitFor();
 await page.getByText('远程入口保持关闭',{exact:true}).waitFor();
 await page.getByLabel('已启用成员',{exact:true}).waitFor();
 assert.match(await page.locator('#owner-view').innerText(),/生成一次性配对码/);
 const manifest=await page.evaluate(()=>fetch('/mobile/manifest.webmanifest').then(response=>response.json()));
 assert.equal(manifest.display,'standalone');assert.equal(manifest.start_url,'/mobile/');
 checks.push('owner page exposes the closed remote boundary and installable manifest');

 await page.getByLabel('设备名称',{exact:true}).fill('合成 PWA 设备');
 await page.getByRole('button',{name:'生成配对码',exact:true}).click();
 await page.locator('#pairing-code').waitFor({state:'visible'});
 const pairingCode=(await page.locator('#pairing-code').innerText()).trim();
 assert.match(pairingCode,/^[A-Za-z0-9_-]{16,}$/);
 assert.ok(await page.getByText('配对码已生成',{exact:false}).isVisible());
 checks.push('an active member can issue a one-time pairing code');

 await page.getByLabel('配对码',{exact:true}).fill(pairingCode);
 await page.getByRole('button',{name:'配对此设备',exact:true}).click();
 await page.getByRole('heading',{name:'本机运行摘要',exact:true}).waitFor();
 await page.getByRole('heading',{name:'已授权任务',exact:true}).waitFor();
 await page.getByText('合成移动任务',{exact:true}).waitFor();
 assert.equal(await page.locator('#pairing-code').isVisible(),false);
 const session=await page.evaluate(()=>fetch('/v1/mobile/session').then(async response=>({status:response.status,body:await response.json()})));
 assert.equal(session.status,200);assert.equal(session.body.remote_access_enabled,false);
 device=session.body.device;
 const data=await page.evaluate(()=>fetch('/v1/mobile/data').then(response=>response.json()));
 assert.equal(data.business_data_exposed,true);assert.equal(data.unrestricted_business_data_exposed,false);
 assert.equal(data.object_payload_exposed,false);assert.equal(data.actions_enabled,false);
 const titles=data.task_projection.items.map(item=>item.title);
 assert.ok(titles.includes('合成移动任务'),'scoped task missing: '+JSON.stringify(titles));
 assert.ok(!titles.includes('不应显示任务'),'unscoped task leaked: '+JSON.stringify(titles));
 assert.ok(data.task_projection.items.every(item=>item.scope.case_id===caseId));
 const scopedTask=data.task_projection.items.find(item=>item.title==='合成移动任务');
 assert.equal(scopedTask.scope.store_ref,storeRef);
 assert.ok(data.task_projection.items.every(item=>item.actions_enabled===false));
 assert.ok(data.task_projection.unscoped_aggregate_only>=1);
 const visibleTasks=await page.locator('#device-tasks').innerText();
 assert.match(visibleTasks,/合成移动任务/);assert.doesNotMatch(visibleTasks,/不应显示任务/);
 assert.ok(data.tasks.queued>=0);assert.equal(data.remote_access_enabled,false);
 checks.push('pairing creates a device cookie while exposing only exact scoped task summaries and aggregate runtime data');

 const registration=await page.evaluate(async()=>{
  try{
   const reg=await navigator.serviceWorker.register('/mobile/sw.js',{scope:'/mobile/'});
   await new Promise(resolve=>setTimeout(resolve,2500));
   return {scope:reg.scope,controller:!!navigator.serviceWorker.controller,installing:reg.installing?.state||null,waiting:!!reg.waiting,active:!!reg.active,error:null};
  }catch(error){return{error:String(error)}}
 });
 if(registration.error)throw new Error('service worker registration failed: '+registration.error);
 if(!registration.active)throw new Error('service worker did not activate: '+JSON.stringify({registration,consoleMessages}));
 assert.match(registration.scope,/\/mobile\/$/);
 if(!registration.controller){await page.reload();await page.waitForFunction(()=>navigator.serviceWorker.controller!==null,{timeout:10000});}
 await context.setOffline(true);
 await page.reload({waitUntil:'domcontentloaded'});
 await page.getByRole('heading',{name:'移动控制',exact:true}).waitFor();
 await page.getByText('当前离线',{exact:false}).waitFor();
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
 await context.setOffline(false);await page.reload();
 await page.getByRole('heading',{name:'本机运行摘要',exact:true}).waitFor();
 checks.push('the shell loads offline while stale API data is never presented');

 for(const appearance of ['light','dark']){
  await page.emulateMedia({colorScheme:appearance,reducedMotion:'reduce'});await page.reload();
  await page.getByRole('heading',{name:'本机运行摘要',exact:true}).waitFor();
  await page.evaluate(()=>{document.activeElement?.blur?.();window.scrollTo(0,0)});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true,appearance+' overflow');
  const unnamed=await page.locator('input,select,button,a').evaluateAll(elements=>elements.filter(element=>element.getClientRects().length&&!element.textContent?.trim()&&!element.getAttribute('aria-label')&&!element.getAttribute('aria-labelledby')).length);
  assert.equal(unnamed,0,'visible PWA control without a name');
  await page.screenshot({path:path.join(output,'mobile-pwa-390-'+appearance+'.png'),fullPage:false});
 }
 checks.push('paired PWA renders in light and dark 390px without overflow or unnamed controls');

 const list=await invoke('commerce_mobile_device_list');const stored=list.devices.find(item=>item.id===device.id);
 await invoke('commerce_mobile_device_revoke',{device_id:stored.id,expected_revision:stored.revision,confirmed:true,idempotency_key:'mobile-device-revoke'});
 await page.reload();
 await page.getByText('设备已撤销，请回到负责人界面重新配对。',{exact:true}).waitFor();
 const expired=await page.evaluate(async()=>{const response=await fetch('/v1/mobile/data');return{status:response.status,body:await response.json()}});
 assert.equal(expired.status,401);assert.equal(expired.body.error,'mobile_device_revoked');
 checks.push('revocation invalidates the device cookie and future data reads immediately');

 assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
 assert.ok(calls.includes('commerce_mobile_pairing_create'));assert.ok(calls.includes('commerce_mobile_device_list'));
 await writeFile(path.join(output,'mobile-pwa-browser.json'),JSON.stringify({completed:true,checks,errors,external,calls,consoleMessages,remote_access_enabled:false,business_data_exposed:true,unrestricted_business_data_exposed:false,object_payload_exposed:false,actions_enabled:false},null,2)+'\n');
 console.log(JSON.stringify({passed:checks.length,errors:errors.length,calls:calls.length}));
}catch(error){
 await writeFile(path.join(output,'mobile-pwa-failure.json'),JSON.stringify({error:String(error),checks,errors,external,calls,body:page?await page.locator('body').innerText().catch(()=>''):''},null,2)+'\n');
 if(page)await page.screenshot({path:path.join(output,'mobile-pwa-failure.png'),fullPage:true}).catch(()=>{});
 throw error;
}finally{await browser?.close();if(server.exitCode===null)server.kill('SIGTERM');await ended}
