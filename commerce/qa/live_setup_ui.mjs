import {goToModule} from './ui_navigation.mjs';
// Real loopback HTTP and browser wizard; all upstreams are synthetic, offline fixtures.
import {spawn} from 'node:child_process';
import {mkdtemp,mkdir,writeFile,readFile,readdir,rm} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {tmpdir,homedir} from 'node:os';
import path from 'node:path';
import {pathToFileURL,fileURLToPath} from 'node:url';
import net from 'node:net';
import assert from 'node:assert/strict';
const root=path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const evidenceDir=process.env.QA_OUTPUT_DIR||path.join(root,'qa');await mkdir(evidenceDir,{recursive:true});
let playwright;
try{playwright=await import(process.env.PLAYWRIGHT_MODULE||'playwright')}
catch{for(const cache of await readdir(path.join(homedir(),'.npm/_npx'))){try{playwright=await import(pathToFileURL(path.join(homedir(),'.npm/_npx',cache,'node_modules/playwright/index.mjs')).href);break}catch{}}}
assert.ok(playwright);
const temp=await mkdtemp(path.join(tmpdir(),'commerce-live-setup-'));
const state=path.join(temp,'state');await mkdir(state);
const secret='synthetic-browser-session';await writeFile(path.join(state,'auth.token'),secret);
const sourceSha256=createHash('sha256').update(await readFile(path.join(root,'web/workbench.sources.json'))).digest('hex');
const listener=net.createServer();await new Promise(r=>listener.listen(0,'127.0.0.1',r));const port=listener.address().port;await new Promise(r=>listener.close(r));
const origin=`http://127.0.0.1:${port}`,env={...process.env,COMMERCE_STATE:state,COMMERCE_PORT:String(port),COMMERCE_QA_OZON_SALES_DENIED:'1'};
const server=spawn(process.env.COMMERCE_PYTHON||'python3',[path.join(root,'qa/live_http_fixture.py')],{env,stdio:'ignore'});
const checks=[],errors=[],external=[];let browser,page;
const check=name=>checks.push({name,passed:true});
const delay=ms=>new Promise(r=>setTimeout(r,ms));
const headers={Authorization:'Bearer '+secret,'content-type':'application/json'};
async function action(name){
  const selector='[data-setup-action='+name+']';
  await page.waitForFunction(s=>{const b=document.querySelector(s);return b&&!b.disabled},selector);
  const route=name==='sync'?'sync':name==='test'?'test-feishu':'save';
  const response=page.waitForResponse(r=>r.url()===origin+'/v1/connections/'+route&&r.request().method()==='POST');
  await page.locator(selector).click();await response;
  await page.waitForFunction(s=>{const b=document.querySelector(s);return b&&!b.disabled},selector);
}

const request=(route,data,extra={})=>fetch(origin+route,{method:'POST',headers:{...headers,...extra},body:JSON.stringify(data)});
async function navigate(tab){await goToModule(page,tab)}
const invoke=async(tool,args={})=>(await request('/v1/invoke',{tool,arguments:args,client:'test'})).json();
async function completedSync(previous){
  for(let i=0;i<100;i++){
    const status=await invoke('commerce_live_status');
    if(status.last_job && status.last_job.id!==previous && status.last_job.status!=='running')return status;
    await delay(80);
  }
  throw Error('Synthetic sync did not finish');
}
function readMcpStatus(){
  return new Promise((resolve,reject)=>{
    const proc=spawn(process.env.COMMERCE_PYTHON||'python3',[path.join(root,'mcp_server.py'),'local'],{env,stdio:['pipe','pipe','ignore']});let out='';proc.stdout.on('data',b=>out+=b);proc.on('error',reject);proc.on('close',code=>code?reject(Error('mcp failed')):resolve(out.trim().split('\n').map(JSON.parse)));
    for(const [id,method,params] of [[1,'initialize',{}],[2,'tools/list',{}],[3,'tools/call',{name:'commerce_live_status',arguments:{}}]])proc.stdin.write(JSON.stringify({jsonrpc:'2.0',id,method,params})+'\n');proc.stdin.end();
  });
}
try{
  let ready=false;for(let i=0;i<100;i++){try{if((await request('/v1/invoke',{tool:'commerce_status'})).ok){ready=true;break}}catch{}await delay(80)}assert.ok(ready);
  assert.equal((await fetch(origin+'/setup')).status,401);
  assert.equal((await request('/v1/connections/save',{}, {Origin:'https://untrusted.example'})).status,403);
  assert.equal((await invoke('commerce_live_configure',{ozon_api_key:'synthetic'})).error,'unknown_tool');
  const tools=await readMcpStatus();
  const names=tools[1].result.tools.map(t=>t.name);assert.ok(names.includes('commerce_live_sync'));assert.ok(!names.some(n=>/^commerce_live_.*(configure|credential)/.test(n)));assert.equal(tools[2].result.structuredContent.configured,false);
  const scopeTool=tools[1].result.tools.find(t=>t.name==='commerce_live_scope_review');assert.ok(scopeTool);assert.equal(scopeTool.annotations.readOnlyHint,true);assert.equal(scopeTool.annotations.openWorldHint,false);
  check('secure_private_setup_and_read_only_mcp');
  const ticket=(await(await request('/v1/connections/ticket',{})).json()).ticket;
  browser=await playwright.chromium.launch({headless:true,executablePath:process.env.CHROME_PATH||'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
  const context=await browser.newContext({viewport:{width:1440,height:1000}});page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));page.on('request',request=>{const url=request.url();if(!url.startsWith(origin+'/')&&!/^(data|blob|about):/.test(url))external.push(url)});
  await page.goto(origin+'/setup?ticket='+ticket);await page.locator('#ozon-client').waitFor();assert.equal(page.url(),origin+'/setup');
  assert.equal((await fetch(origin+'/setup?ticket='+ticket,{redirect:'manual'})).status,401);
  assert.ok((await context.cookies()).some(c=>c.name==='commerce_session'&&c.httpOnly&&c.sameSite==='Strict'));
  assert.equal(await page.locator('[name=modes][value=OGL]').isChecked(),true);
  assert.equal(await page.locator('#ozon-client').getAttribute('type'),'password');assert.equal(await page.locator('#ozon-key').getAttribute('type'),'password');
  await action('save-ozon');await page.getByText('请填写 Seller API 页面显示的数字 Client ID。',{exact:true}).waitFor();
  await page.locator('#ozon-client').fill('123456');await page.locator('#ozon-key').fill('synthetic-not-network-key');await action('save-ozon');
  await page.waitForFunction(()=>document.querySelector('#ozon-key')?.placeholder.includes('已保存'));assert.equal(await page.locator('#ozon-key').inputValue(),'');
  const publicStatus=JSON.stringify(await invoke('commerce_live_status'));assert.ok(!publicStatus.includes('synthetic-not-network-key'));assert.ok(!publicStatus.includes('123456'));
  await action('sync');await page.waitForFunction(()=>document.querySelector('#setup-root')?.textContent.includes('SYN-1'));
  await page.waitForFunction(()=>document.querySelector('#setup-root')?.textContent.includes('本次仅建立初始基线'));
  await action('enable-sync');await page.waitForFunction(()=>document.querySelector('#setup-root')?.textContent.includes('自动同步：已开启'));
  await page.getByText(/读取权限不足，暂缓自动同步销量（\d+ 分钟内）/).waitFor();
  assert.equal(await page.locator('[data-setup-action=sync]').isEnabled(),true);
  const report=(await readMcpStatus())[2].result.structuredContent;
  assert.deepEqual(Object.keys(report.automatic_auth_retry),['sales']);
  assert.equal(report.automatic_auth_retry.sales.code,'auth_retry_backoff');
  assert.ok(report.automatic_auth_retry.sales.retry_after_seconds>0);
  assert.equal(report.last_job.result.sales.http_status,403);
  assert.ok(!('ozon_read_revision' in report));
  check('permission_backoff_readback_and_manual_entry');
  assert.equal((await invoke('commerce_live_status')).orders_scope_confirmed,false);
  await action('confirm-orders');await page.waitForFunction(()=>document.querySelector('#setup-root')?.textContent.includes('订单范围核对：已确认'));
  await page.locator('#stock-basis').selectOption('present_minus_reserved');await action('save-stock');await page.getByText('请先拉取真实库存，再核对可售口径。',{exact:true}).waitFor();
  await page.locator('#stock-basis').selectOption('present_minus_reserved');await page.locator('#stock-reviewed').check();await action('save-stock');
  await page.waitForFunction(()=>document.querySelector('#stock-basis')?.value==='present_minus_reserved');
  check('complete_baseline_scope_and_secret_handling');
  await page.locator('#feishu-label').fill('Synthetic test group');await page.locator('#feishu-hook').fill('https://untrusted.example/hook');await action('save-feishu');await page.getByText('请填写目标群自定义机器人的完整飞书 Webhook 地址。',{exact:true}).waitFor();
  await page.locator('#feishu-label').fill('Synthetic test group');await page.locator('#feishu-hook').fill('https://open.feishu.cn/open-apis/bot/v2/hook/00000000-0000-0000-0000-000000000000');await page.locator('#feishu-sign').fill('synthetic-sign');await action('save-feishu');
  await page.waitForFunction(()=>document.querySelector('#feishu-hook')?.placeholder.includes('已保存'));
  assert.ok(await page.locator('[data-setup-action=enable-notify]').isDisabled());await action('test');await page.waitForFunction(()=>document.querySelector('#setup-root')?.textContent.includes('飞书接口已接收测试消息'));
  assert.ok(await page.locator('[data-setup-action=enable-notify]').isDisabled());await action('confirm-received');await page.waitForFunction(()=>!document.querySelector('[data-setup-action=enable-notify]')?.disabled);
  await action('enable-sync');await page.waitForFunction(()=>document.querySelector('#setup-root')?.textContent.includes('自动同步：已开启'));
  await action('enable-notify');await page.waitForFunction(()=>document.querySelector('#setup-root')?.textContent.includes('飞书推送：已开启'));
  await action('pause');await page.waitForFunction(()=>document.querySelector('#setup-root')?.textContent.includes('自动同步：未开启'));
  check('feishu_receipt_and_toggle_persistence');
  for(const width of [1440,768,390]){await page.setViewportSize({width,height:1000});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));}
  await page.locator('#ozon-client').focus();await page.keyboard.press('Tab');assert.equal(await page.evaluate(()=>document.activeElement.id),'ozon-key');
  check('private_wizard_responsive_keyboard');
  await page.setViewportSize({width:1440,height:1000});
  await page.goto(origin+'/legacy');await page.locator('.app[data-view-ready="true"]').waitFor();await navigate('live');await page.getByRole('heading',{name:'Ozon 经营',level:1,exact:true}).waitFor();const [evidenceDownload]=await Promise.all([page.waitForEvent('download'),page.locator('[data-live-action=export]').click()]);const evidence=JSON.parse(await readFile(await evidenceDownload.path(),'utf8'));assert.equal(evidence.scope.modes[0],'OGL');assert.ok(evidence.snapshots.orders.sha256);assert.ok(!JSON.stringify(evidence).includes('synthetic-not-network-key'));await page.waitForFunction(()=>!document.querySelector('[data-live-action=export]')?.disabled);
  const scopeButton=page.getByRole('button',{name:'下载口径核对包',exact:true});assert.equal(await scopeButton.isEnabled(),true);await scopeButton.focus();const scopeDownloadPromise=page.waitForEvent('download');await scopeButton.press('Enter');const scopeDownload=await scopeDownloadPromise;const scope=JSON.parse(await readFile(await scopeDownload.path(),'utf8'));assert.equal(scope.schema,'ozon-live-scope-review-v1');assert.equal(scope.external_execution_allowed,false);assert.equal(scope.scope.orders.unique_posting_count,1);assert.deepEqual(scope.scope.orders.statuses,[{raw:'awaiting_packaging',zh:'待备货',count:1}]);assert.deepEqual(scope.scope.orders.sku_quantities,[{sku:'SYN-SKU',quantity:2}]);assert.equal(scope.scope.stock.candidates.present.total,3);assert.equal(scope.scope.stock.candidates.reserved.total,1);assert.equal(scope.scope.stock.candidates.present_minus_reserved.total,2);assert.ok(!JSON.stringify(scope).includes('SYN-1'));assert.ok(!JSON.stringify(scope).includes('Synthetic item'));assert.ok(!JSON.stringify(scope).includes('synthetic-not-network-key'));assert.equal(scope.decisions_required.length,2);await page.waitForFunction(()=>!document.querySelector('[data-live-action=scope]')?.disabled);
  check('scope_review_keyboard_download_and_privacy');
  await navigate('alerts');await page.getByText('真实订单与库存提醒',{exact:true}).waitFor();await page.getByText('标为已阅',{exact:true}).first().click();await page.waitForFunction(()=>document.querySelector('.content')?.textContent.includes('已阅'));await page.waitForFunction(()=>!document.querySelector('[data-live-action=ack]')?.disabled);
  await navigate('live');await page.getByRole('heading',{name:'Ozon 经营',level:1,exact:true}).waitFor();await page.getByText(/快照与口径准备 · \d+\/6 项就绪/).waitFor();assert.equal((await invoke('commerce_live_readiness',{scope:'desktop'})).total,6);assert.equal(await page.locator('#demo').count(),0);await navigate('overview');await page.getByLabel('工作台设置',{exact:true}).click();await page.locator('#demo').uncheck();await navigate('orders');await page.waitForFunction(()=>document.querySelector('.content')?.textContent.includes('SYN-1'));
  assert.ok(await page.locator('#store option[value=ozon-live]').count());assert.equal(await page.locator('#store option[value=ozon-demo]').count(),0);await page.locator('[data-order=SYN-1]').click();assert.match(await page.locator('.dialog').textContent(),/SHA-256/);await page.keyboard.press('Escape');
  await navigate('products');await page.waitForFunction(()=>document.querySelector('.content')?.textContent.includes('SYN-SKU'));assert.match(await page.locator('.content').textContent(),/非单仓/);
  check('workbench_live_snapshot_alerts_and_restock_scope');

  await page.locator('[data-action=live-restock]').first().click();await page.locator('#live-plan-row').waitFor();
  await page.locator('#live-plan-row').selectOption('10:fbs');assert.equal(await page.locator('#live-plan-row').inputValue(),'10:fbs');
  const saveDraft=async()=>{const response=page.waitForResponse(r=>r.url().endsWith('/v1/invoke')&&r.request().postDataJSON()?.tool==='commerce_live_restock_save');await page.locator('#live-restock-form button[type=submit]').click();await response;await page.waitForFunction(()=>!document.querySelector('#live-restock-form button[type=submit]')?.disabled);};
  await saveDraft();await page.waitForFunction(()=>document.querySelector('.live-planning-workspace')?.textContent.includes('当前补货数量保持未知。'));
  for(const [key,value] of Object.entries({sold_units:'60',window_days:'30',lead_time_days:'14',safety_days:'7',pack_size:'6',inbound_units:'0',source_ref:'synthetic:sales.csv row 2 <img src=x onerror=alert(1)>'}))await page.locator('#live-plan-'+key).fill(value);
  await page.locator('[data-live-action=plan-now]').click();await saveDraft();await page.waitForFunction(()=>document.querySelector('.live-planning-workspace')?.textContent.includes('整箱建议 42 件'));
  const planDownload=page.waitForEvent('download');await page.locator('[data-live-action=plan-export]').first().click();const plan=JSON.parse(await readFile(await(await planDownload).path(),'utf8'));assert.equal(plan.plan.current_result.suggested_qty,42);assert.equal(plan.plan.stock.key,'10:fbs');assert.ok(plan.field_zh.source_ref);assert.equal(await page.locator('#live-planning').locator('img').count(),0);
  await page.locator('#live-plan-sold_units').fill('61');await page.waitForTimeout(5200);assert.equal(await page.locator('#live-plan-sold_units').inputValue(),'61');
  for(const width of [1440,768,390]){await page.setViewportSize({width,height:1000});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));assert.ok(await page.locator('#live-plan-sold_units').isVisible(),'Restock input must remain reachable');const box=await page.locator('#live-plan-sold_units').boundingBox();assert.ok(box&&box.width>=80&&box.x>=0&&box.x+box.width<=width+2,'Restock input must fit the visible viewport');}
  await page.locator('#live-plan-sold_units').focus();await page.keyboard.press('Tab');assert.equal(await page.evaluate(()=>document.activeElement.id),'live-plan-window_days');
  await page.locator('[data-live-action=plan-load]').first().click();await page.waitForFunction(()=>document.querySelector('#live-plan-sold_units')?.value==='60');
  check('restock_draft_binding_export_and_recovery');

  const beforeEdit=await invoke('commerce_live_restock_list');
  const stockQuantity=path.join(state,'restock-stock-value');
  const saveRequest=r=>r.url().endsWith('/v1/invoke')&&r.postDataJSON()?.tool==='commerce_live_restock_save';
  let forwardSave, intercepted=false;
  const holdSave=new Promise(resolve=>{forwardSave=resolve});
  const intercept=async route=>{
    if(!intercepted&&saveRequest(route.request())){intercepted=true;await holdSave;}
    return route.continue();
  };
  await page.route('**/v1/invoke',intercept);
  const sent=page.waitForRequest(saveRequest);
  const conflict=page.waitForResponse(r=>saveRequest(r.request()));
  sent.catch(()=>{});
  conflict.catch(()=>{});
  let latest;
  try{
    await page.getByRole('button',{name:'保存补货草稿',exact:true}).click();
    await sent;
    await writeFile(stockQuantity,'21');
    const started=await invoke('commerce_live_status');
    assert.equal((await request('/v1/connections/sync',{})).status,200);
    latest=await completedSync(started.last_job.id);
    const review=await request('/v1/connections/save',{orders_scope_confirmed:true,expected_orders_sha256:latest.orders.sha256,
        stock_basis:'present_minus_reserved',basis_confirmed:true,expected_stock_sha256:latest.stock.sha256});
    assert.equal(review.status,200);
  }finally{forwardSave();}
  const rejected=await conflict;
  await page.unroute('**/v1/invoke',intercept);
  assert.equal(rejected.request().postDataJSON().arguments.expected_basis_sha256,beforeEdit.basis_sha256);
  assert.equal((await rejected.json()).error,'stock_source_changed_refresh_first');
  const rebind=page.getByRole('button',{name:'使用当前依据',exact:true});
  await rebind.waitFor();
  await page.waitForFunction(()=>document.activeElement?.dataset.liveAction==='plan-rebind');
  assert.equal(await page.locator('#live-plan-sold_units').inputValue(),'60');
  assert.equal(await page.getByRole('button',{name:'保存补货草稿',exact:true}).isDisabled(),true);
  assert.equal((await invoke('commerce_live_restock_list')).plans.length,beforeEdit.plans.length);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
  await page.locator('#live-planning').screenshot({path:path.join(evidenceDir,'ozon-restock-basis-changed-390.png')});
  await rebind.press('Enter');
  await page.waitForFunction(()=>document.activeElement?.matches('#live-restock-form button[type=submit]'));
  await saveDraft();
  await page.getByText(/^整箱建议 24 件；/).waitFor();
  const afterEdit=await invoke('commerce_live_restock_list');
  const previous=afterEdit.plans.find(row=>row.id===plan.plan.id);
  const revised=afterEdit.plans.find(row=>row.id!==plan.plan.id&&row.current_result.suggested_qty===24);
  assert.ok(revised);
  assert.equal(previous.current_result.suggested_qty,null);
  assert.equal(previous.result.suggested_qty,42);
  assert.deepEqual(previous.orders_snapshot,plan.plan.orders_snapshot);
  const historical=page.locator('.live-planning-workspace .ops-alert').filter({
    has:page.locator(`[data-plan-id="${plan.plan.id}"]`),
  });
  await historical.getByText('查看历史测算和来源',{exact:true}).click();
  await historical.getByText(/^历史整箱建议 42 件/).waitFor();
  assert.equal(revised.orders_snapshot.sha256,latest.orders.sha256);
  assert.equal(revised.snapshot_sha256,latest.stock.sha256);
  assert.equal(afterEdit.plans.length,beforeEdit.plans.length+1);
  await rm(stockQuantity);
  check('restock_review_basis_changes_preserve_input_and_history');

  const window=scope.scope.orders.request_window;
  assert.equal(Date.parse(window.to)-Date.parse(window.since),30*86400*1000);
  assert.equal(window.since,evidence.snapshots.orders.data.evidence[0].request.filter.since);
  assert.equal(window.to,evidence.snapshots.orders.data.evidence[0].request.filter.to);
  await page.goto(origin+'/setup');
  const beforeRefresh=await invoke('commerce_live_status');
  const runSync=async (previous)=>{
    await action('sync');
    return completedSync(previous);
  };
  const paginationFailure=path.join(state,'fail-order-page');
  await writeFile(paginationFailure,'');
  const partial=await runSync(beforeRefresh.last_job.id);
  assert.equal(partial.last_job.status,'partial');
  assert.equal(partial.last_job.result.orders.code,'ozon_rate_limited');
  assert.equal(partial.orders.sha256,beforeRefresh.orders.sha256);
  assert.notEqual(partial.stock.sha256,beforeRefresh.stock.sha256);
  assert.equal(partial.orders_scope_confirmed,true);
  assert.equal(partial.stock_basis,'present_minus_reserved');
  assert.deepEqual((await invoke('commerce_orders_list',{demo:false})).orders.map(row=>row.id),['SYN-1']);
  await rm(paginationFailure);
  const refresh=await runSync(partial.last_job.id);
  assert.notEqual(refresh.orders.sha256,partial.orders.sha256);
  assert.equal(refresh.orders_scope_confirmed,true);
  assert.equal(refresh.stock_basis,'present_minus_reserved');
  // Structural drift (new fulfillment stock type + lookback window change) must withdraw review confirmation.
  const stockAddFbo=path.join(state,'stock-add-fbo');
  await writeFile(stockAddFbo,'1');
  const stockDrift=await runSync(refresh.last_job.id);
  assert.equal(stockDrift.stock_basis,'unconfirmed');
  await rm(stockAddFbo);
  assert.equal((await request('/v1/connections/save',{lookback_days:14})).status,200);
  await page.reload();
  await page.locator('#ozon-client').waitFor();
  await page.getByText(/订单范围核对：未确认/).waitFor();
  assert.equal((await invoke('commerce_orders_list',{demo:false})).scope_confirmed,false);
  assert.equal((await invoke('commerce_live_alerts')).connection.notification,'not_enabled');
  const store=await invoke('commerce_store_workbench',{demo:false});
  const ozonScope=store.store_scopes.stores.find(row=>row.platform==='ozon'&&row.market==='RU');
  assert.ok(ozonScope);
  const selected=await invoke('commerce_store_workbench',{demo:false,store_scope:ozonScope.id});
  assert.equal(selected.live.orders_scope_confirmed,false);
  assert.equal(selected.live_alerts.alerts.find(row=>row.order_id==='SYN-1').delivery,'workbench_only');
  check('request_window_and_review_follow_complete_published_snapshots');

  assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
  const sourceStable=createHash('sha256').update(await readFile(path.join(root,'web/workbench.sources.json'))).digest('hex')===sourceSha256;assert.equal(sourceStable,true);
  const result={schema:'live-setup-browser-v1',status:'passed',completed:true,synthetic:true,sourceStable,sourceSha256,readOnly:true,externalExecutionAllowed:false,externalMessagesSent:false,platformWrites:false,checks,errors,external};await writeFile(path.join(evidenceDir,'live-setup-browser.json'),JSON.stringify(result,null,2)+'\n');console.log(JSON.stringify(result));
}catch(error){if(page){const debug=process.env.QA_OUTPUT_DIR;if(debug){await mkdir(debug,{recursive:true});await page.screenshot({path:path.join(debug,'setup-failure.png')});await writeFile(path.join(debug,'setup-failure.html'),await page.content());}console.error(JSON.stringify({visible:await page.locator('.content').innerText().catch(()=>''),readiness:await invoke('commerce_live_readiness',{scope:'desktop'})}));}throw error;}finally{await browser?.close();server.kill('SIGTERM');await delay(150);await rm(temp,{recursive:true,force:true})}
