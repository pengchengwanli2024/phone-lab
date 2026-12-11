// Isolated real-HTTP regression for shared Web interactions and inline delivery.
import assert from 'node:assert/strict';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {spawn} from 'node:child_process';
import {readFile,writeFile,mkdtemp,mkdir,readdir,access,rm} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {tmpdir,homedir} from 'node:os';
import net from 'node:net';
import http from 'node:http';
import path from 'node:path';

const root=path.dirname(path.dirname(path.dirname(fileURLToPath(import.meta.url))));
const out=path.resolve(process.env.QA_OUTPUT_DIR||path.join(root,'.commerce-state/verification/modern-web'));await mkdir(out,{recursive:true});
let playwright;
try{playwright=await import(process.env.PLAYWRIGHT_MODULE||'playwright');}catch{for(const entry of await readdir(path.join(homedir(),'.npm/_npx')).catch(()=>[])){try{playwright=await import(pathToFileURL(path.join(homedir(),'.npm/_npx',entry,'node_modules/playwright/index.mjs')).href);break;}catch{}}}
assert.ok(playwright,'Use the existing Playwright installation or PLAYWRIGHT_MODULE.');
const {chromium}=playwright;
const work=await mkdtemp(path.join(tmpdir(),'phone-lab-mwg-'));
const listener=net.createServer();
await new Promise(resolve=>listener.listen(0,'127.0.0.1',resolve));
const port=listener.address().port;
await new Promise(resolve=>listener.close(resolve));
const origin=`http://127.0.0.1:${port}`;
const authorization=['Bearer','synthetic-workbench-preview'].join(' ');
const child=spawn(process.env.COMMERCE_PYTHON||'python3',[path.join(root,'commerce/qa/react_workbench_fixture.py')],{cwd:root,env:{...process.env,COMMERCE_STATE:work,COMMERCE_PORT:String(port)},stdio:['ignore','ignore','pipe']});
const stopped=new Promise(resolve=>child.once('close',resolve));
let stderr='';child.stderr.on('data',chunk=>stderr+=chunk.toString());
const result={scope:'Isolated synthetic fixture; existing generated artifacts; Chromium only',errors:[],external:[],checks:[]};
const visibleButtonContrast=locator=>locator.evaluateAll(buttons=>{
 const rgba=value=>{
  const parts=String(value).match(/[\d.]+/g)?.map(Number)||[];
  return parts.length>=3?[parts[0],parts[1],parts[2],parts[3]??1]:null;
 };
 const luminance=rgb=>{
  const channels=rgb.map(value=>{const channel=value/255;return channel<=.03928?channel/12.92:((channel+.055)/1.055)**2.4});
  return .2126*channels[0]+.7152*channels[1]+.0722*channels[2];
 };
 const contrast=(foreground,background)=>{
  const a=luminance(foreground),b=luminance(background);
  return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
 };
 return buttons.filter(button=>button.getClientRects().length&&!button.disabled&&button.textContent.trim()).map(button=>{
  const style=getComputedStyle(button),foreground=rgba(style.color);
  let background=null;
  for(let element=button;element;element=element.parentElement){
   const candidate=rgba(getComputedStyle(element).backgroundColor);
   if(candidate?.[3]){background=candidate;break;}
  }
  return {text:button.textContent.trim(),color:style.color,background:background?`rgb(${background.slice(0,3).join(' ')})`:'transparent',ratio:foreground&&foreground[3]&&background?contrast(foreground.slice(0,3),background.slice(0,3)):0};
 });
});
const assertButtonContrast=(rows,scope)=>{
 for(const row of rows)assert.ok(row.ratio>=4.5,`${scope} button ${JSON.stringify(row.text)} has contrast ${row.ratio.toFixed(2)}: ${row.color} on ${row.background}`);
};
const fingerprint=async()=>Object.fromEntries(await Promise.all(['commerce/web/workbench.bundle.js','commerce/web/workbench.sources.json','commerce/web/product-workspace.bundle.js','commerce/ui/build.py'].map(async name=>[name,createHash('sha256').update(await readFile(path.join(root,name))).digest('hex')])));
result.startHashes=await fingerprint();
let browser,page;
try{
 for(let i=0;i<100;i++){
  if(child.exitCode!==null)throw Error('Fixture exited: '+stderr);
  try{if((await fetch(origin+'/v1/health',{headers:{authorization}})).ok)break;}catch{}
  await new Promise(resolve=>setTimeout(resolve,100));
 }
 const {case_id:caseId}=JSON.parse(await readFile(path.join(work,'fixture.json'),'utf8'));
 let executablePath=process.env.CHROME_PATH;
 if(!executablePath){try{await access('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome');executablePath='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';}catch{}}
 browser=await chromium.launch({headless:true,...(executablePath?{executablePath}:{}),args:['--use-mock-keychain','--password-store=basic']});
 const context=await browser.newContext({viewport:{width:1440,height:960}});
 await context.route('**/*',route=>{const url=route.request().url();if(url.startsWith(origin+'/')||/^(data|blob|about):/.test(url))return route.continue();result.external.push(new URL(url).origin);return route.abort();});
 await context.addInitScript(()=>{
  window.__auditLongTasks=[];
  new PerformanceObserver(list=>window.__auditLongTasks.push(...list.getEntries().map(e=>({start:e.startTime,duration:e.duration})))).observe({type:'longtask',buffered:true});
 });
 page=await context.newPage();page.on('pageerror',e=>result.errors.push(e.message));
 const invoke=(tool,args={},client='browser')=>page.evaluate(async({tool,args,client})=>{
  const response=await fetch('/v1/invoke',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({tool,arguments:args,client})});
  const body=await response.json();
  if(!response.ok)throw Error(tool+': '+JSON.stringify(body));
  return body;
 },{tool,args,client});
 await page.goto(origin+'/login?token=synthetic-workbench-preview');
 const response=await page.goto(origin+'/workspace?tab=overview&demo=true');
 await page.locator('.r-app').waitFor();
 await page.locator('.r-dashboard').waitFor();
 result.load=await page.evaluate(()=>({title:document.title,htmlBytes:new TextEncoder().encode(document.documentElement.outerHTML).length,resources:performance.getEntriesByType('resource').length,longTasks:window.__auditLongTasks,navigation:performance.getEntriesByType('navigation').map(e=>({encodedBodySize:e.encodedBodySize,domContentLoaded:e.domContentLoadedEventEnd,load:e.loadEventEnd}))}));
 result.load.headers=await response.allHeaders();
 await page.screenshot({path:path.join(out,'overview-1440-light.png'),fullPage:false});
 await page.locator('.r-search').click();
 let objectDialog=page.getByRole('dialog',{name:'查找工作',exact:true});
 await objectDialog.getByRole('searchbox').fill('核对研究来源');
 const taskHit=objectDialog.locator('[data-object-kind="task"]').filter({hasText:'核对研究来源'}).first();
 await taskHit.waitFor();
 const taskId=await taskHit.getAttribute('data-object-id');
 assert.match(taskId,/^[a-f0-9-]{32,36}$/i);
 await page.screenshot({path:path.join(out,'finder-objects-1440-light.png'),fullPage:false});
 await taskHit.click();await objectDialog.waitFor({state:'hidden'});
 await page.locator('.r-app[data-module="tasks"]').waitFor();
 assert.equal(new URL(page.url()).searchParams.get('case_id'),taskId);
 await page.goto(origin+'/workspace?tab=overview&demo=true');await page.locator('.r-dashboard').waitFor();
 await page.locator('.r-search').click();objectDialog=page.getByRole('dialog',{name:'查找工作',exact:true});
 await objectDialog.getByRole('searchbox').fill(caseId);
 const productHit=objectDialog.locator('[data-object-kind="product"][data-object-id="'+caseId+'"]');
 await productHit.waitFor();await productHit.click();await objectDialog.waitFor({state:'hidden'});
 await page.locator('.r-app[data-module="workspace"]').waitFor();
 assert.equal(new URL(page.url()).searchParams.get('case_id'),caseId);
 await page.setViewportSize({width:390,height:844});
 await page.locator('.r-search').click();objectDialog=page.getByRole('dialog',{name:'查找工作',exact:true});
 await objectDialog.getByRole('searchbox').fill('核对研究来源');
 await objectDialog.locator('[data-object-kind="task"]').first().waitFor();
 const objectDialogWidth=await objectDialog.evaluate(e=>({scrollWidth:e.scrollWidth,clientWidth:e.clientWidth,viewport:innerWidth}));
 assert.ok(objectDialogWidth.scrollWidth<=objectDialogWidth.clientWidth+1,'Object finder fits the narrow viewport');
 await page.screenshot({path:path.join(out,'finder-objects-390-light.png'),fullPage:false});
 await objectDialog.getByRole('button',{name:'关闭弹窗'}).click();await objectDialog.waitFor({state:'hidden'});
 await page.setViewportSize({width:1440,height:960});
 await page.locator('.r-search').click();objectDialog=page.getByRole('dialog',{name:'查找工作',exact:true});
 await objectDialog.getByRole('searchbox').fill('SIM-1001');
 const orderHit=objectDialog.locator('[data-object-kind="order"][data-object-id="SIM-1001"]');
 await orderHit.waitFor();await orderHit.click();await objectDialog.waitFor({state:'hidden'});
 await page.locator('.r-app[data-module="orders"]').waitFor();
 assert.equal(new URL(page.url()).searchParams.get('case_id'),'SIM-1001');
 result.checks.push({kind:'globalObjectSearch',task:true,product:true,order:true,demoIsolation:true,narrowOverflow:false});
 await page.goto(origin+'/workspace?tab=overview&demo=true');await page.locator('.r-dashboard').waitFor();
 // A real streaming response withholds unused document bytes until the shell
 // has painted. This guards the offline inline protocol as well as ordering.
 const rawHtml=await (await fetch(origin+'/workspace',{headers:{authorization}})).text();
 const tailAt=rawHtml.indexOf('<!-- COMMERCE_EMBEDDED_DOCUMENTS_START -->');assert.ok(tailAt>0);
 let releaseTail;const gate=http.createServer((request,response)=>{
  if(request.url==='/workspace'){
   response.writeHead(200,{'content-type':'text/html; charset=utf-8','cache-control':'no-store'});
   response.write(rawHtml.slice(0,tailAt));releaseTail=()=>response.end(rawHtml.slice(tailAt));return;
  }
  const upstream=http.request(origin+request.url,{method:request.method,headers:{...request.headers,host:`127.0.0.1:${port}`,origin,authorization}},reply=>{response.writeHead(reply.statusCode,reply.headers);reply.pipe(response)});
  upstream.on('error',()=>{response.writeHead(502);response.end()});request.pipe(upstream);
 });
 await new Promise(resolve=>gate.listen(0,'127.0.0.1',resolve));const gateOrigin='http://127.0.0.1:'+gate.address().port;
 const earlyContext=await browser.newContext({viewport:{width:1440,height:900}});
 await earlyContext.route('**/*',route=>{const url=route.request().url();if(url.startsWith(gateOrigin+'/')||/^(data|blob|about):/.test(url))return route.continue();result.external.push(url);return route.abort()});
 try{
  const earlyPage=await earlyContext.newPage();earlyPage.on('pageerror',e=>result.errors.push(e.message));
  await earlyPage.goto(gateOrigin+'/workspace',{waitUntil:'commit'});await earlyPage.locator('.r-dashboard').waitFor();
  await earlyPage.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  await earlyPage.screenshot({path:path.join(out,'progressive-before-tail.png')});
  assert.equal(await earlyPage.locator('#commerce-embedded-legacy').count(),0,'The application can render before deferred inline data arrives');
  assert.equal(await earlyPage.evaluate(()=>document.readyState),'loading');
  releaseTail();await earlyPage.waitForLoadState('domcontentloaded');
  await earlyPage.locator('.r-search').click();const earlyFinder=earlyPage.getByRole('dialog',{name:'查找工作',exact:true});await earlyFinder.getByRole('searchbox').fill('creative');
  await earlyFinder.locator('[data-finder-route="creative"]').click();
  await earlyPage.frameLocator('iframe[title="专业业务模块"]').locator('.app[data-workspace-tab="creative"][data-view-ready="true"]').waitFor();
  result.checks.push({kind:'progressiveInline',paintBeforeData:true,legacyDecodedAfterData:true});
 }finally{releaseTail?.();await earlyContext.close();gate.closeAllConnections();await new Promise(resolve=>gate.close(resolve));}
 const alertPage=await context.newPage();
 await alertPage.goto(origin+'/workspace?tab=alerts&demo=false');
 await alertPage.locator('.r-app[data-module="alerts"] .live-alerts').waitFor();
 assert.equal(await alertPage.locator('iframe[title="专业业务模块"]').count(),0,'Native alerts page renders without legacy iframe');
 const orderLink=alertPage.locator('.live-alerts').getByRole('button',{name:'查看关联订单',exact:true}).first();
 assert.equal(await orderLink.count(),1,'A specific order alert must expose its related order');
 const orderRequests=[];alertPage.on('request',r=>{if(r.url().endsWith('/v1/invoke'))orderRequests.push(r.postDataJSON().tool)});
 for(const width of [1440,390]){
  await alertPage.setViewportSize({width,height:width===1440?900:844});
  await alertPage.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  await orderLink.click();const originalOrder=alertPage.getByRole('dialog');
  await originalOrder.getByRole('heading',{name:'订单详情 · SYN-1',exact:true}).waitFor();
  assert.match(await originalOrder.innerText(),/平台只读快照/);
  assert.ok(await originalOrder.getByRole('button',{name:'核对经营快照',exact:true}).isVisible());
  await alertPage.screenshot({path:path.join(out,'alert-order-'+width+'.png')});
  await alertPage.keyboard.press('Escape');await originalOrder.waitFor({state:'hidden'});
 }
 const wrongSource=async route=>{const call=route.request().postDataJSON();if(call?.tool!=='commerce_orders_list')return route.continue();const response=await route.fetch(),data=await response.json();for(const order of data.orders)order.source_sha256='0'.repeat(64);return route.fulfill({response,json:data})};
 await alertPage.route('**/v1/invoke',wrongSource);await orderLink.click();
 await alertPage.locator('.live-alerts').getByText('读取未完成：提醒来源已变化或订单范围不匹配，请刷新提醒后重新核对。',{exact:true}).waitFor();
 assert.equal(await alertPage.getByRole('dialog').count(),0,'A changed snapshot cannot open another order');
 await alertPage.unroute('**/v1/invoke',wrongSource);await orderLink.click();
 await alertPage.getByRole('dialog').getByRole('heading',{name:'订单详情 · SYN-1',exact:true}).waitFor();
 assert.equal(orderRequests.some(t=>/commerce_(live_sync|copilot_send|task_create|.*submit)/.test(t)),false,'Related-order navigation stays read-only');
 result.checks.push({kind:'alertOrderContext',widths:[1440,390],changedSourceRejected:true,recovered:true,mutations:0});
 await alertPage.close();
 const exceptionNow=Date.now();
 const localInput=ms=>{const value=new Date(ms),two=n=>String(n).padStart(2,'0');return `${value.getFullYear()}-${two(value.getMonth()+1)}-${two(value.getDate())}T${two(value.getHours())}:${two(value.getMinutes())}`;};
 const exceptionRecord={event_id:'synthetic-regression-handling',platform:'ozon',store_id:'SYN-HANDLING-STORE',market:'RU',fulfillment:'FBS',warehouse:'SYN-HANDLING-WH',observed_at:new Date(exceptionNow-30000).toISOString(),source_ref:'synthetic:regression-handling',kind:'order',data:{order_id:'SYN-HANDLING-ORDER',sku:'SYN-HANDLING-SKU',quantity:1,status:'awaiting_packaging',ship_by:new Date(exceptionNow+7200000).toISOString()}};
 await invoke('commerce_ops_record',{demo:true,record:exceptionRecord});
 await page.goto(origin+'/workspace?tab=overview&demo=true');await page.locator('.r-dashboard').waitFor();
 await page.locator('.r-search').click();const storeFinder=page.getByRole('dialog',{name:'查找工作',exact:true});await storeFinder.getByRole('searchbox').fill('store-ops');
 await storeFinder.locator('[data-finder-route="store-ops"]').click();await storeFinder.waitFor({state:'hidden'});
 await page.getByRole('heading',{name:/^日常运营/}).waitFor();
 const exceptionRow=page.locator('.r-operation-list > li').filter({hasText:exceptionRecord.data.sku}).filter({hasText:'待备货'}).first();
 const openException=async()=>{await exceptionRow.getByRole('button',{name:'核对原记录',exact:true}).click();const dialog=page.getByRole('dialog',{name:'经营提醒原记录',exact:true});await dialog.waitFor();await dialog.getByRole('region',{name:'提醒处理'}).waitFor();return dialog;};
 let exceptionDialog=await openException();
 assert.equal(await exceptionDialog.getByText('尚未指派',{exact:true}).count(),1);
 await exceptionDialog.getByRole('button',{name:'指派负责人',exact:true}).click();
 await exceptionDialog.locator('#alert-assignee').fill('Synthetic exception owner');
 await exceptionDialog.locator('#alert-due-at').fill(localInput(exceptionNow+86400000));
 await exceptionDialog.getByRole('button',{name:'保存负责人与截止时间',exact:true}).click();
 await exceptionDialog.waitFor({state:'detached'});await page.getByText(/本地处理已保存为“已指派”/).waitFor();
 let exceptionAlert=(await invoke('commerce_ops_list',{demo:true})).alerts.find(item=>item.source_event_id===exceptionRecord.event_id&&item.kind==='prepare');
 assert.equal(exceptionAlert.handling.status,'assigned');assert.equal(exceptionAlert.handling.assignee,'Synthetic exception owner');
 exceptionDialog=await openException();await exceptionDialog.getByRole('button',{name:'接管',exact:true}).click();
 await exceptionDialog.locator('#alert-takeover-assignee').fill('Synthetic backup owner');
 await exceptionDialog.locator('#alert-takeover-reason').fill('Synthetic original owner unavailable; explicit takeover.');
 await exceptionDialog.getByRole('button',{name:'确认接管',exact:true}).click();
 await exceptionDialog.waitFor({state:'detached'});await page.getByText(/本地处理已保存为“已指派”/).waitFor();
 exceptionAlert=(await invoke('commerce_ops_list',{demo:true})).alerts.find(item=>item.id===exceptionAlert.id);
 assert.equal(exceptionAlert.handling.assignee,'Synthetic backup owner');assert.equal(exceptionAlert.handling.revision,2);
 exceptionDialog=await openException();await exceptionDialog.getByRole('button',{name:'延后',exact:true}).click();
 await exceptionDialog.locator('#alert-deferred-until').fill(localInput(exceptionNow+3600000));
 await exceptionDialog.locator('#alert-defer-reason').fill('Synthetic carrier receipt is still pending.');
 await exceptionDialog.getByRole('button',{name:'延后到新时间',exact:true}).click();
 await exceptionDialog.waitFor({state:'detached'});await page.getByText(/本地处理已保存为“已延后”/).waitFor();
 exceptionAlert=(await invoke('commerce_ops_list',{demo:true})).alerts.find(item=>item.id===exceptionAlert.id);
 assert.equal(exceptionAlert.handling.status,'deferred');assert.notEqual(exceptionAlert.status,'resolved');
 exceptionDialog=await openException();await exceptionDialog.getByRole('button',{name:'按原记录解决',exact:true}).click();
 await exceptionDialog.locator('#alert-resolution-note').fill('Synthetic latest source reviewed; local handoff complete.');
 await exceptionDialog.getByRole('checkbox',{name:/我已核对上述当前原记录/}).check();
 await exceptionDialog.getByRole('button',{name:'按当前原记录解决',exact:true}).click();
 await exceptionDialog.waitFor({state:'detached'});await page.getByText(/已按当前原记录记录解决/).waitFor();
 exceptionAlert=(await invoke('commerce_ops_list',{demo:true})).alerts.find(item=>item.id===exceptionAlert.id);
 assert.equal(exceptionAlert.status,'resolved');assert.equal(exceptionAlert.handling.resolved_event_id,exceptionRecord.event_id);
 const newerException={...exceptionRecord,event_id:'synthetic-regression-handling-newer',observed_at:new Date(exceptionNow+1000).toISOString(),data:{...exceptionRecord.data,ship_by:new Date(exceptionNow+10800000).toISOString()}};
 await invoke('commerce_ops_record',{demo:true,record:newerException});
 await page.reload();await page.locator('.r-operation-list > li').filter({hasText:exceptionRecord.data.sku}).filter({hasText:'待备货'}).filter({hasText:'来源已变化 · 重新待核'}).first().waitFor();
 exceptionAlert=(await invoke('commerce_ops_list',{demo:true})).alerts.find(item=>item.id===exceptionAlert.id);
 assert.equal(exceptionAlert.status,'active');assert.equal(exceptionAlert.handling.status,'reopened');
 for(const [width,theme] of [[1440,'light'],[390,'dark']]){
  await page.setViewportSize({width,height:width===1440?960:844});await page.locator('#react-theme').selectOption(theme);
  exceptionDialog=await openException();assert.ok(await exceptionDialog.evaluate(element=>element.scrollWidth<=element.clientWidth+1));
  await exceptionDialog.getByRole('region',{name:'提醒处理'}).scrollIntoViewIfNeeded();
  await page.screenshot({path:path.join(out,`exception-handling-${width}-${theme}.png`),fullPage:false});
  await page.keyboard.press('Escape');await exceptionDialog.waitFor({state:'detached'});
 }
 result.checks.push({kind:'exceptionHandling',assigned:true,takeover:true,deferredWithoutResolution:true,resolvedCurrentSource:true,reopenedOnSourceChange:true,widths:[1440,390],shopWrites:false,messagesSent:false});
 await page.setViewportSize({width:1440,height:960});await page.locator('#react-theme').selectOption('light');
 await page.goto(origin+'/workspace?tab=overview&demo=true');await page.locator('.r-dashboard').waitFor();
 await page.locator('.r-search').click();const decisionFinder=page.getByRole('dialog',{name:'查找工作',exact:true});await decisionFinder.getByRole('searchbox').fill('decisions');
 await decisionFinder.locator('[data-finder-route="decisions"]').click();await decisionFinder.waitFor({state:'hidden'});
 await page.getByRole('heading',{name:'经营决策检查',exact:true}).waitFor();await page.getByRole('button',{name:'实验评估',exact:true}).click();
 const experimentPanel=page.locator('.r-panel').filter({has:page.getByRole('heading',{name:'可追踪增长实验',exact:true})});
 await experimentPanel.getByText('先冻结单一变量、受众、计划期间和最少样本',{exact:false}).waitFor();
 await experimentPanel.getByLabel('实验对象',{exact:true}).fill('Synthetic growth object');
 await experimentPanel.getByLabel(/^商品工作项（可选）/).selectOption(caseId);
 await experimentPanel.getByLabel('市场',{exact:true}).fill('RU');
 const experimentStore=experimentPanel.getByLabel('店铺引用',{exact:true});
 assert.equal(await experimentStore.inputValue(),'ozon-live');
 await experimentStore.fill('synthetic-other-store');
 await experimentPanel.getByLabel('主要指标',{exact:true}).fill('conversion_rate');
 await experimentPanel.getByLabel('唯一改动变量',{exact:true}).fill('main_image');
 await experimentPanel.getByLabel('基线名称',{exact:true}).fill('Current image');
 await experimentPanel.getByLabel('变体名称',{exact:true}).fill('Clearer image');
 await experimentPanel.getByLabel('计划开始',{exact:true}).fill('2026-12-01');
 await experimentPanel.getByLabel('计划结束',{exact:true}).fill('2026-12-14');
 await experimentPanel.getByLabel('研究假设',{exact:true}).fill('A clearer image increases conversion.');
 await experimentPanel.getByLabel('受众与比较方式',{exact:true}).fill('Synthetic visitors assigned to one listing without overlap.');
 await experimentPanel.getByLabel('设计来源',{exact:true}).fill('synthetic:growth-experiment-brief');
 await experimentPanel.getByRole('button',{name:'保存实验草稿',exact:true}).click();
 await experimentPanel.getByRole('alert').getByText(/店铺引用与所选工作项不一致/).waitFor();
 await experimentStore.fill('ozon-live');
 await experimentPanel.getByRole('button',{name:'保存实验草稿',exact:true}).click();
 await experimentPanel.getByText('实验草稿已保存；核对后冻结设计。',{exact:true}).waitFor();
 await experimentStore.fill('synthetic-unsaved-store');
 assert.equal(await experimentPanel.getByRole('button',{name:'保存后可冻结',exact:true}).isDisabled(),true);
 await experimentStore.fill('ozon-live');
 await experimentPanel.getByRole('checkbox',{name:/我已核对对象、单一变量、受众、期间、样本和预算/}).check();
 await experimentPanel.getByRole('button',{name:'冻结当前设计',exact:true}).click();
 await experimentPanel.getByText('实验设计已冻结。现在可以从明确来源录入基线与变体观测。',{exact:true}).waitFor();
 const observeExperiment=async(stage,trials,successes,start,end)=>{
  await experimentPanel.getByLabel(/^实验臂/).selectOption(stage);
  await experimentPanel.getByLabel('样本数',{exact:true}).fill(String(trials));
  await experimentPanel.getByLabel('达成数',{exact:true}).fill(String(successes));
  await experimentPanel.getByLabel('观察开始',{exact:true}).fill(start);
  await experimentPanel.getByLabel('观察结束',{exact:true}).fill(end);
  await experimentPanel.getByLabel('数据来源',{exact:true}).fill('synthetic:'+stage+'-export');
  await experimentPanel.getByRole('button',{name:'保存观察并重算',exact:true}).click();
  await experimentPanel.getByText('观察记录已保存；评估会按当前冻结设计和全部已录观察重算。',{exact:true}).waitFor();
 };
 await observeExperiment('baseline',1000,100,'2026-12-01','2026-12-07');
 await observeExperiment('variant',1000,150,'2026-12-08','2026-12-14');
 await experimentPanel.getByText('可提交人工决策',{exact:true}).waitFor();
 await experimentPanel.getByText('变体达到预设阈值',{exact:true}).waitFor();
 let experimentRows=[];let savedExperiment;
 // The page confirms the same write; allow a short bounded readback window for
 // concurrent SQLite activity without weakening the exact-object assertion.
 for(let attempt=0;attempt<100&&!savedExperiment;attempt++){
  experimentRows=(await invoke('commerce_experiment_list',{demo:true,limit:50})).items;
  savedExperiment=experimentRows.find(item=>item.design.subject==='Synthetic growth object');
  if(!savedExperiment)await new Promise(resolve=>setTimeout(resolve,100));
 }
 assert.ok(savedExperiment);assert.equal(savedExperiment.status,'frozen');assert.equal(savedExperiment.observations.length,2);assert.equal(savedExperiment.evaluation.decision_ready,true);
 assert.equal(savedExperiment.case_binding.status,'current');
 const originalExperimentBinding=savedExperiment.case_binding.snapshot;
 for(const [width,theme] of [[1440,'light'],[390,'dark']]){
  await page.setViewportSize({width,height:width===1440?960:844});await page.locator('#react-theme').selectOption(theme);
  await experimentPanel.getByRole('heading',{name:'可追踪增长实验',exact:true}).scrollIntoViewIfNeeded();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.screenshot({path:path.join(out,`growth-experiment-${width}-${theme}.png`),fullPage:false});
 }
 await page.reload();await page.getByRole('heading',{name:'经营决策检查',exact:true}).waitFor();await page.getByRole('button',{name:'实验评估',exact:true}).click();
 const reloadedPanel=page.locator('.r-panel').filter({has:page.getByRole('heading',{name:'可追踪增长实验',exact:true})});
 await reloadedPanel.locator('.r-exp-list button').filter({hasText:'Synthetic growth object'}).click();
 await reloadedPanel.getByText('变体达到预设阈值',{exact:true}).waitFor();
 await invoke('commerce_qa_experiment_subject',{mode:'change'},'test');
 try {
  await reloadedPanel.getByRole('button',{name:'刷新记录',exact:true}).press('Enter');
  await reloadedPanel.getByText(/商品或店铺已变化/).waitFor();
  assert.equal(await reloadedPanel.getByRole('form',{name:'录入实验观察',exact:true}).count(),0);
  const history=reloadedPanel.getByRole('table',{name:'已保存观察'});
  assert.equal(await history.locator('tbody tr').count(),2);
  assert.ok((await history.locator('caption').boundingBox()).height<44,'saved observation caption wraps in a narrow table');
  await history.screenshot({path:path.join(out,'growth-experiment-history-390-dark.png')});
  const old=await invoke('commerce_experiment_get',{demo:true,experiment_id:savedExperiment.id});
  assert.equal(old.case_binding.status,'stale');
  assert.deepEqual(old.case_binding.snapshot,originalExperimentBinding);
  assert.equal(old.evaluation.decision_ready,false);
  assert.equal(old.evaluation.source_sha256,savedExperiment.evaluation.source_sha256);
 } finally {
  await invoke('commerce_qa_experiment_subject',{mode:'restore'},'test');
 }
 result.checks.push({kind:'growthExperiment',saved:true,frozen:true,baseline:true,variant:true,decisionReady:true,reloaded:true,otherStoreRejected:true,changedSkuPreservesHistoricalObservations:true,widths:[1440,390],marketplaceWrites:false});
 await page.setViewportSize({width:1440,height:960});await page.locator('#react-theme').selectOption('light');
 const memorySources=(await invoke('commerce_memory_sources',{synthetic:true})).items;
 const sopSource=memorySources.find(item=>item.kind==='facts'&&item.fresh);
 assert.ok(sopSource,'The synthetic fixture must expose a fresh facts source for SOP acceptance');
 const sopSourceDetail=await invoke('commerce_business_source_get',{source_id:sopSource.id});
 const sopRecord=sopSourceDetail.document.records[0];
 const sopRecordKey=sopRecord.key??sopRecord.id;
 const sopRecordValue=typeof sopRecord.value==='string'?sopRecord.value:JSON.stringify(sopRecord.value??sopRecord.text);
 const sopFact=await invoke('commerce_memory_propose',{content:'Synthetic SOP fact derived from the current fixture source.',
   bindings:[{source_id:sopSource.id,version:sopSourceDetail.version,sha256:sopSourceDetail.sha256,record_key:sopRecordKey,quote:sopRecordValue.slice(0,6000)}],
   idempotency_key:'synthetic-sop-fact'});
 await invoke('commerce_memory_confirm',{memory_id:sopFact.id,expected_revision:sopFact.revision,expected_sha256:sopFact.sha256,confirmed:true,idempotency_key:'synthetic-sop-fact-confirm'});
 await page.goto(origin+'/workspace?tab=overview&demo=true');await page.locator('.r-dashboard').waitFor();
 await page.locator('.r-search').click();const memoryFinder=page.getByRole('dialog',{name:'查找工作',exact:true});await memoryFinder.getByRole('searchbox').fill('memory');
 await memoryFinder.locator('[data-finder-route="memory"]').click();await memoryFinder.waitFor({state:'hidden'});
 await page.getByRole('heading',{name:'资料与知识',exact:true}).waitFor();
 const sopPanel=page.locator('.r-panel').filter({has:page.getByRole('heading',{name:'可发布 SOP',exact:true})});
 await sopPanel.locator('.r-sop-facts input[type=checkbox]').first().waitFor();
 await sopPanel.getByLabel('标题',{exact:true}).fill('Synthetic source review SOP');
 await sopPanel.getByLabel('负责人',{exact:true}).fill('Synthetic knowledge owner');
 await sopPanel.getByLabel('生效日期',{exact:true}).fill('2026-11-01');
 await sopPanel.getByLabel('失效日期',{exact:true}).fill('2027-12-31');
 await sopPanel.getByLabel('目的',{exact:true}).fill('Review exact source facts before a synthetic local handoff.');
 await sopPanel.getByLabel('步骤（每行一步）',{exact:true}).fill('Open the exact source.\nConfirm the current fact revision.\nRecord the local review decision.');
 await sopPanel.getByLabel('适用范围',{exact:true}).fill('Synthetic Ozon RU scope only.');
 await sopPanel.getByLabel('排除事项',{exact:true}).fill('Does not approve publishing, purchasing or messaging.');
 await sopPanel.getByLabel('审阅依据和限制',{exact:true}).fill('Synthetic verification only; no independent business signoff.');
 await sopPanel.locator('.r-sop-facts input[type=checkbox]').first().check();
 await sopPanel.getByRole('button',{name:'保存 SOP 草稿',exact:true}).click();
 await sopPanel.getByText('SOP 草稿已保存，尚未生效。',{exact:true}).waitFor();
 await sopPanel.getByRole('button',{name:'审阅并发布',exact:true}).first().click();
 const publishSopDialog=page.getByRole('dialog',{name:'发布本地 SOP',exact:true});await publishSopDialog.waitFor();
 await publishSopDialog.getByRole('checkbox',{name:/我已核对事实来源、步骤、适用范围和有效期/}).check();
 await publishSopDialog.getByRole('button',{name:'确认发布',exact:true}).click();await publishSopDialog.waitFor({state:'detached'});
 await sopPanel.getByText('SOP 已发布并生效。',{exact:true}).waitFor();
 const activeSops=(await invoke('commerce_sop_search',{query:'source',demo:true})).items;
 assert.equal(activeSops.length,1);assert.equal(activeSops[0].effective_status,'active');assert.equal(activeSops[0].status,'active');
 for(const [width,theme] of [[1440,'light'],[390,'dark']]){
  await page.setViewportSize({width,height:width===1440?960:844});await page.locator('#react-theme').selectOption(theme);
  await sopPanel.getByRole('heading',{name:'可发布 SOP',exact:true}).scrollIntoViewIfNeeded();assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.screenshot({path:path.join(out,`sop-library-${width}-${theme}.png`),fullPage:false});
 }
 await page.reload();await page.getByRole('heading',{name:'资料与知识',exact:true}).waitFor();await sopPanel.locator('.r-sop-list button').filter({hasText:'Synthetic source review SOP'}).click();
 await sopPanel.getByText('已生效',{exact:true}).first().waitFor();
 await sopPanel.getByRole('button',{name:'撤回',exact:true}).click();const withdrawSopDialog=page.getByRole('dialog',{name:'撤回本地 SOP',exact:true});
 await withdrawSopDialog.getByLabel('撤回原因',{exact:true}).fill('Synthetic review replaced this method.');
 await withdrawSopDialog.getByRole('checkbox',{name:/我已核对当前 SOP/}).check();
 await withdrawSopDialog.getByRole('button',{name:'确认撤回',exact:true}).click();await withdrawSopDialog.waitFor({state:'detached'});
 await sopPanel.getByText('SOP 已撤回，历史版本和来源事实保留。',{exact:true}).waitFor();
 assert.equal((await invoke('commerce_sop_search',{query:'source',demo:true})).items.length,0);
 result.checks.push({kind:'sopLifecycle',draft:true,published:true,activeSearch:true,reloaded:true,withdrawn:true,widths:[1440,390],externalActions:false});
 await page.setViewportSize({width:1440,height:960});await page.locator('#react-theme').selectOption('light');
 const extensionName='Synthetic package lifecycle plugin';
 await page.goto(origin+'/workspace?tab=skills&demo=true');
 await page.locator('.r-app[data-module="skills"]').waitFor();
 assert.equal(await page.locator('iframe[title="专业业务模块"]').count(),0,'Native skills page renders without legacy iframe');
 await page.getByRole('button',{name:'我的能力与自动化',exact:true}).click();
 const extRoot=page.locator('.extension-workspace');
 await extRoot.waitFor();
 const extensionDocument=JSON.stringify({schema:'commerce-extension-package-v1',definition:{kind:'plugin',name:extensionName,spec:{transport:'builtin',tool:'commerce_runtime_status',effect:'read'}},provenance:{license:'MIT',license_url:'https://spdx.org/licenses/MIT.html'}});
 await extRoot.locator('#extension-import-file').setInputFiles({name:'synthetic-extension.json',mimeType:'application/json',buffer:Buffer.from(extensionDocument)});
 await extRoot.getByRole('heading',{name:'导入前包预览',exact:true}).waitFor();
 const previewText=await extRoot.innerText();
 assert.match(previewText,/可导入停用版本/);assert.match(previewText,/许可已声明 · 待人工审阅/);assert.match(previewText,/MIT/);assert.match(previewText,/commerce_runtime_status/);assert.match(previewText,/导入只创建停用版本/);
 assert.equal((await invoke('commerce_extension_list',{})).items.some(item=>item.name===extensionName),false,'A package preview must not write the registry');
 await page.screenshot({path:path.join(out,'extension-package-preview-1440-light.png'),fullPage:false});
 await extRoot.getByRole('button',{name:'确认导入停用版本',exact:true}).click();
 await extRoot.getByText('已按预览内容导入为未启用版本。请核对依赖并完成测试。',{exact:true}).waitFor();
 const importedExtension=(await invoke('commerce_extension_list',{})).items.find(item=>item.name===extensionName);
 assert.ok(importedExtension,'The explicit confirmation must create the imported version');assert.equal(importedExtension.enabled,false);assert.equal(importedExtension.test_status,'not_tested');
 await page.setViewportSize({width:390,height:844});await page.locator('#react-theme').selectOption('dark');
 await extRoot.getByText(extensionName,{exact:true}).waitFor();
 await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
 const extensionWidth=await page.evaluate(()=>({page:document.documentElement.scrollWidth,viewport:innerWidth}));
 assert.ok(extensionWidth.page<=extensionWidth.viewport+1,'Extension package page has no page-level horizontal overflow');
 await page.screenshot({path:path.join(out,'extension-package-imported-390-dark.png'),fullPage:false});
 result.checks.push({kind:'extensionPackageLifecycle',previewReadOnly:true,licenseDeclared:true,licenseReviewed:false,requiredConfirmation:true,importedEnabled:false,testStatus:'not_tested',widths:[1440,390],pageOverflow:false,iframeOverflow:false,externalActions:false});
 await page.setViewportSize({width:1440,height:960});await page.locator('#react-theme').selectOption('light');
 const workflowName='Synthetic typed workflow lifecycle';
 await extRoot.getByRole('button',{name:'工作流',exact:true}).click();
 await extRoot.getByRole('button',{name:'新建工作流',exact:true}).click();
 await extRoot.getByLabel('名称',{exact:true}).fill(workflowName);
 await extRoot.locator('[data-extension-field="output"]').fill('{"$ref":"steps.status"}');
 await extRoot.getByRole('button',{name:'保存草稿',exact:true}).click();
 await extRoot.getByText('已保存新版本，当前保持停用。请测试后启用。',{exact:true}).waitFor();
 let workflow=(await invoke('commerce_extension_list',{kind:'workflow'})).items.find(item=>item.name===workflowName);
 assert.ok(workflow);assert.equal(workflow.enabled,false);assert.equal(workflow.test_status,'not_tested');
 assert.equal(await extRoot.getByRole('button',{name:'运行当前版本',exact:true}).isDisabled(),true,'A draft workflow cannot run before testing and enabling');
 const testResponse=page.waitForResponse(response=>response.url().endsWith('/v1/invoke')&&response.request().postDataJSON()?.tool==='commerce_extension_test');
 await extRoot.getByRole('button',{name:'执行只读测试',exact:true}).click();
 const testRun=await (await testResponse).json();
 let testState;
 for(let index=0;index<120;index++){testState=await invoke('commerce_extension_run_get',{run_id:testRun.id});if(['succeeded','failed','cancelled','unknown','interrupted'].includes(testState.status))break;await page.waitForTimeout(100)}
 const runtimeState=(await invoke('commerce_runtime_status')).capability_runtime;
 assert.equal(testState.status,'succeeded','The real shared extension task must reach a successful read-only test terminal state: '+JSON.stringify({run:testState,runtime:runtimeState}));
 const workflowResult=extRoot.getByLabel('扩展任务结果');await workflowResult.waitFor();
 await workflowResult.getByText(/运行详情 · 已完成/).waitFor();
 const testedResult=await workflowResult.innerText();assert.match(testedResult,/定义 v1/);assert.match(testedResult,/只读测试/);assert.match(testedResult,/mode/);
 workflow=(await invoke('commerce_extension_list',{kind:'workflow'})).items.find(item=>item.id===workflow.id);
 assert.equal(workflow.test_status,'passed');assert.equal(workflow.enabled,false);
 const workflowRow=extRoot.locator('tr').filter({hasText:workflowName});
 await workflowRow.getByRole('button',{name:'启用',exact:true}).click();
 await workflowRow.getByRole('button',{name:'停用',exact:true}).waitFor();
 workflow=(await invoke('commerce_extension_list',{kind:'workflow'})).items.find(item=>item.id===workflow.id);
 assert.equal(workflow.enabled,true);
 const publishedResponse=page.waitForResponse(response=>response.url().endsWith('/v1/invoke')&&response.request().postDataJSON()?.tool==='commerce_extension_run');
 await extRoot.getByRole('button',{name:'运行当前版本',exact:true}).click();
 const publishedTask=await (await publishedResponse).json();
 let publishedState;
 for(let index=0;index<120;index++){publishedState=await invoke('commerce_extension_run_get',{run_id:publishedTask.id});if(['succeeded','failed','cancelled','unknown','interrupted'].includes(publishedState.status))break;await page.waitForTimeout(100)}
 assert.equal(publishedState.status,'succeeded','The pinned workflow run must reach a successful terminal state');
 await workflowResult.getByText(/实际运行/).waitFor();
 await workflowResult.getByText(/运行详情 · 已完成/).waitFor();
 const runs=(await invoke('commerce_extension_run_list',{extension_id:workflow.id})).runs;
 const publishedRun=runs.find(run=>!run.test&&run.status==='succeeded');
 assert.ok(publishedRun);assert.equal(publishedRun.version,1);assert.equal(publishedRun.test_mode,null);
 await workflowRow.getByRole('button',{name:'编辑',exact:true}).click();
 await extRoot.getByLabel('名称',{exact:true}).fill(workflowName+' v2');
 await extRoot.getByRole('button',{name:'保存新版本',exact:true}).click();
 await extRoot.getByText('已保存新版本，当前保持停用。请测试后启用。',{exact:true}).waitFor();
 workflow=(await invoke('commerce_extension_list',{kind:'workflow'})).items.find(item=>item.id===workflow.id);
 assert.equal(workflow.version,2);assert.equal(workflow.enabled,false);assert.equal(workflow.test_status,'not_tested');
 const changedRow=extRoot.locator('tr').filter({hasText:workflowName+' v2'});
 assert.equal(await changedRow.getByRole('button',{name:'启用',exact:true}).isDisabled(),true,'An edited workflow requires a fresh test before enable');
 await changedRow.getByRole('button',{name:'编辑',exact:true}).click();
 await extRoot.getByRole('button',{name:'添加步骤',exact:true}).click();
 await extRoot.getByRole('button',{name:'保存新版本',exact:true}).click();
 await extRoot.getByText('已保存新版本，当前保持停用。请测试后启用。',{exact:true}).waitFor();
 workflow=(await invoke('commerce_extension_list',{kind:'workflow'})).items.find(item=>item.id===workflow.id);
 assert.equal(workflow.version,3);assert.equal(workflow.test_status,'not_tested');
 const v3TestResponse=page.waitForResponse(response=>response.url().endsWith('/v1/invoke')&&response.request().postDataJSON()?.tool==='commerce_extension_test');
 await extRoot.getByRole('button',{name:'执行只读测试',exact:true}).click();
 const v3TestRun=await (await v3TestResponse).json();let v3TestState;
 for(let index=0;index<120;index++){v3TestState=await invoke('commerce_extension_run_get',{run_id:v3TestRun.id});if(['succeeded','failed','cancelled','unknown','interrupted'].includes(v3TestState.status))break;await page.waitForTimeout(100)}
 assert.equal(v3TestState.status,'succeeded');
 const v3Row=extRoot.locator('tr').filter({hasText:workflowName+' v2'});
 await v3Row.getByRole('button',{name:'启用',exact:true}).click();await v3Row.getByRole('button',{name:'停用',exact:true}).waitFor();
 await extRoot.getByLabel('最多步骤数',{exact:true}).fill('1');
 const budgetResponse=page.waitForResponse(response=>response.url().endsWith('/v1/invoke')&&response.request().postDataJSON()?.tool==='commerce_extension_run');
 await extRoot.getByRole('button',{name:'运行当前版本',exact:true}).click();
 const budgetTask=await (await budgetResponse).json();let budgetState;
 for(let index=0;index<120;index++){budgetState=await invoke('commerce_extension_run_get',{run_id:budgetTask.id});if(['succeeded','failed','cancelled','unknown','interrupted'].includes(budgetState.status))break;await page.waitForTimeout(100)}
 assert.equal(budgetState.status,'failed');assert.equal(budgetState.error,'extension_budget_exhausted');
 await workflowResult.getByText(/已达到本次执行预算/).waitFor();
 assert.equal(await workflowResult.getByRole('button',{name:'从安全检查点恢复',exact:true}).count(),0,'An exhausted budget cannot be resumed blindly');
 await extRoot.getByLabel('最多步骤数',{exact:true}).fill('32');
 const previousTick=(await invoke('commerce_runtime_status')).capability_runtime.last_tick||0;
 for(let index=0;index<50;index++){const tick=(await invoke('commerce_runtime_status')).capability_runtime.last_tick||0;if(tick>previousTick)break;await page.waitForTimeout(50)}
 const cancelResponse=page.waitForResponse(response=>response.url().endsWith('/v1/invoke')&&response.request().postDataJSON()?.tool==='commerce_extension_run');
 await extRoot.getByRole('button',{name:'运行当前版本',exact:true}).click();
 const cancelTask=await (await cancelResponse).json();
 await workflowResult.getByRole('button',{name:'取消运行',exact:true}).waitFor();
 const cancelAck=page.waitForResponse(response=>response.url().endsWith('/v1/invoke')&&response.request().postDataJSON()?.tool==='commerce_extension_run_cancel');
 await workflowResult.getByRole('button',{name:'取消运行',exact:true}).click();await cancelAck;
 let cancelState;
 for(let index=0;index<120;index++){cancelState=await invoke('commerce_extension_run_get',{run_id:cancelTask.id});if(['succeeded','failed','cancelled','unknown','interrupted'].includes(cancelState.status))break;await page.waitForTimeout(100)}
 assert.equal(cancelState.status,'cancelled');
 await workflowResult.getByText(/运行详情 · 已取消/).waitFor();
 for(const [width,theme] of [[1440,'light'],[390,'dark']]){
  await page.setViewportSize({width,height:width===1440?960:844});await page.locator('#react-theme').selectOption(theme);
  await extRoot.getByText(workflowName+' v2',{exact:true}).scrollIntoViewIfNeeded();
  const layout=await page.evaluate(()=>({page:document.documentElement.scrollWidth,viewport:innerWidth}));
  assert.ok(layout.page<=layout.viewport+1,'Workflow lifecycle page has no page-level horizontal overflow');
  await page.screenshot({path:path.join(out,`workflow-capability-${width}-${theme}.png`),fullPage:false});
 }
 result.checks.push({kind:'workflowLifecycle',draftDisabled:true,tested:true,enabled:true,pinnedVersion:publishedRun.version,runSucceeded:true,editRequiresRetest:true,budgetStopped:true,cancelStopped:true,widths:[1440,390],pageOverflow:false,iframeOverflow:false,externalActions:false});
 await page.setViewportSize({width:1440,height:960});await page.locator('#react-theme').selectOption('light');
 await page.goto(origin+'/workspace?tab=overview&demo=true');await page.locator('.r-dashboard').waitFor();
 for(const width of [1440,768,390,320]){
  await page.setViewportSize({width,height:960});
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  const metrics=await page.evaluate(()=>({scrollWidth:document.documentElement.scrollWidth,innerWidth,mainWidth:document.querySelector('#main-workspace').getBoundingClientRect().width,workWidth:document.querySelector('.r-work-area').getBoundingClientRect().width,assistantExpanded:document.querySelector('#workspace-assistant-toggle').getAttribute('aria-expanded'),unnamedInputs:[...document.querySelectorAll('input,textarea,select')].filter(e=>e.getClientRects().length&&!e.closest('[hidden]')&&!e.labels?.length&&!e.getAttribute('aria-label')&&!e.getAttribute('aria-labelledby')).map(e=>({tag:e.tagName,id:e.id,placeholder:e.getAttribute('placeholder')}))}));
  assert.equal(metrics.assistantExpanded,'false','The assistant starts collapsed');
  assert.equal(await page.locator('.r-shared-assistant:visible').count(),0);
  assert.ok(metrics.mainWidth>=metrics.workWidth-2,'Collapsed assistant leaves the complete work-area width available at '+width);
  result.checks.push({kind:'viewport',width,...metrics});
  if(width===390){
   const theme=page.getByLabel('界面主题',{exact:true});await theme.focus();
   const compactTheme=await theme.evaluate(select=>{const host=select.closest('.r-theme-control'),box=host.getBoundingClientRect(),hostStyle=getComputedStyle(host);return{width:box.width,height:box.height,label:select.labels?.[0]?.textContent||'',opacity:getComputedStyle(select).opacity,iconDisplay:getComputedStyle(host.querySelector('.r-icon')).display,outlineStyle:hostStyle.outlineStyle,outlineWidth:parseFloat(hostStyle.outlineWidth)||0};});
   assert.ok(compactTheme.width>=44&&compactTheme.height>=44,'The compact theme target remains at least 44px');
   assert.equal(compactTheme.label,'界面主题');assert.notEqual(compactTheme.iconDisplay,'none');assert.equal(compactTheme.outlineStyle,'solid');assert.ok(compactTheme.outlineWidth>=3);
   result.checks.push({kind:'compactThemeControl',...compactTheme});
   await page.locator('#workspace-assistant-toggle').click();await page.locator('.r-shared-assistant[aria-busy="false"] #copilot-message').waitFor();
   assert.equal(await page.locator('.r-work-area').getAttribute('data-mobile-view'),'chat');
   assert.equal(await page.locator('#main-workspace').isVisible(),false);
   await page.locator('#workspace-assistant-toggle').click();await page.locator('#main-workspace').waitFor();
   await page.waitForFunction(()=>document.activeElement?.id==='workspace-assistant-toggle');
   assert.equal(await page.locator('#workspace-assistant-toggle').getAttribute('aria-expanded'),'false');
   assert.equal(await page.locator('.r-mode-switcher').count(),0);
   result.checks.push({kind:'mobileAssistant',opensExplicitly:true,returnsToPage:true,returnsFocus:true});
  }
 }
 await page.setViewportSize({width:390,height:844});
 await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'});
 await page.screenshot({path:path.join(out,'overview-390-dark.png'),fullPage:false});
 await page.setViewportSize({width:1440,height:960});
 const find=async route=>{await page.locator('.r-search').click();const dialog=page.getByRole('dialog',{name:'查找工作',exact:true});const before=await dialog.boundingBox();await dialog.getByRole('searchbox').fill(route);const target=dialog.locator('[data-finder-route="'+route+'"]');await target.waitFor();const after=await dialog.boundingBox();for(const key of ['x','y','width','height'])assert.ok(Math.abs(before[key]-after[key])<=1,'Finder geometry stays fixed while filtering: '+key);await target.click();await dialog.waitFor({state:'hidden'});await page.locator('.r-app[data-module="'+route+'"]').waitFor();};
 await find('operations');
 await page.locator('.r-cost-page input[name="price"]').waitFor();
 result.checks.push({kind:'routeTitle',overview:result.load.title,cost:await page.title(),visibleHeadings:await page.locator('.r-cost-page h1').allTextContents()});
 const tracePlan=await page.evaluate(async caseId=>{
  const invoke=async(tool,arguments_)=>{
   const response=await fetch('/v1/invoke',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({tool,arguments:arguments_,client:'browser'})});
   const body=await response.json();if(!response.ok)throw Error(body.error||'request_failed');return body;
  };
  const plan=await invoke('commerce_workflow_plan_get',{case_id:caseId});
  const task=(await invoke('commerce_task_list')).tasks.find(item=>item.input?.organization_case===caseId);
  if(!task)throw Error('Synthetic task missing');
  const automationTask=await invoke('commerce_task_create',{idempotency_key:'synthetic-workflow-automation-task',kind:'analysis',input:{title:'Synthetic scheduled contribution',organization_case:caseId,demo:true,parameters:{currency:'CNY',price:100,purchase_cost:30,domestic_shipping:5,packaging:2,fulfillment_cost:8,electronic_fee:1,commission_rate:0.1,payment_rate:0.02,return_rate:0.03,ad_rate:0.04}}});
  const payload=structuredClone(plan.payload);
  payload.steps[0].task_id=task.id;
  payload.steps[0].success_criteria='Synthetic current source reviewed';
  payload.steps.push({id:'step_automation',title:'自动重算合成贡献',task_id:automationTask.id,success_criteria:'Local calculation has a terminal receipt',local_operation:'unit_economics'});
  payload.graph.positions.step_automation={x:40,y:650};
  const saved=await invoke('commerce_workflow_plan_save',{case_id:caseId,payload,expected_revision:plan.revision,expected_source_sha256:plan.source_sha256});
  return {taskId:task.id,automationTaskId:automationTask.id,revision:saved.revision};
 },caseId);
 await page.goto(origin+'/workspace?tab=workflow&case_id='+caseId+'&demo=true');await page.getByRole('heading',{name:'工作流画布',exact:true}).waitFor();
 const planStatus=page.getByRole('region',{name:'计划就绪状态'});await planStatus.waitFor();
 const planStatusText=await planStatus.innerText();
 assert.match(planStatusText,/只读投影，不创建、重试或派发任务/);
 assert.match(planStatusText,/可处理/);
 assert.match(planStatusText,/下一步/);
 assert.ok(await page.getByRole('button',{name:'查看任务账本',exact:true}).isVisible());
 await planStatus.scrollIntoViewIfNeeded();
 await page.screenshot({path:path.join(out,'workflow-readiness-1440-light.png'),fullPage:false});
 const automationPanel=page.getByRole('region',{name:'自动本地调度'});await automationPanel.waitFor();
 await automationPanel.getByLabel('每日最多请求',{exact:true}).fill('1');
 await automationPanel.getByRole('button',{name:'保存调度配置',exact:true}).click();
 await automationPanel.getByText(/配置修订 1/).waitFor();
 await automationPanel.getByRole('checkbox',{name:/我已核对当前计划、任务关联、完成条件和本地操作/}).check();
 await automationPanel.getByRole('button',{name:'启用自动调度',exact:true}).click();
 await page.getByText('自动本地调度已启用。',{exact:true}).waitFor();
 const workflowAdvanceReply=page.waitForResponse(reply=>reply.url()===origin+'/v1/invoke'&&reply.request().postDataJSON()?.tool==='commerce_workflow_schedule_advance');
 await automationPanel.getByRole('button',{name:'立即检查一次',exact:true}).click();
 const advanceResponse=await workflowAdvanceReply;assert.equal(advanceResponse.status(),200);
 const advance=await advanceResponse.json();
 assert.ok(['requested_local_operation','resumed_pending','work_in_flight','daily_limit','nothing_ready'].includes(advance.reason),advance.reason);
 if(advance.requested)assert.equal(advance.requested.task_id,tracePlan.automationTaskId);
 await automationPanel.getByText('自动重算合成贡献',{exact:true}).waitFor();
 const automationText=await automationPanel.innerText();
 assert.match(automationText,/已请求本地任务|本地任务完成/);
 const scheduled=(await invoke('commerce_workflow_schedule_get',{case_id:caseId})).policies[0];
 assert.equal(scheduled.active,true);assert.equal(scheduled.local_only,true);assert.equal(scheduled.external_execution_allowed,false);
 assert.equal(scheduled.dispatches.length,1);
 assert.equal(scheduled.dispatches[0].task_id,tracePlan.automationTaskId);assert.equal(scheduled.dispatches[0].operation,'unit_economics');
 await automationPanel.scrollIntoViewIfNeeded();await page.screenshot({path:path.join(out,'workflow-automation-1440-light.png'),fullPage:false});
 const goalTracePanel=page.locator('.goal-trace');await goalTracePanel.getByText('执行链证据',{exact:true}).click();
 await goalTracePanel.getByText('核对研究来源 · 合成任务',{exact:true}).waitFor();
 const traceText=await goalTracePanel.innerText();
 assert.match(traceText,/核对研究来源 · 合成任务/);assert.match(traceText,/刷新执行链/);assert.match(traceText,/示例数据/);
 await page.screenshot({path:path.join(out,'goal-trace-1440-light.png'),fullPage:false});
 await page.setViewportSize({width:390,height:844});await goalTracePanel.scrollIntoViewIfNeeded();
 const traceWidth=await goalTracePanel.evaluate(element=>({scrollWidth:element.scrollWidth,clientWidth:element.clientWidth,page:document.documentElement.scrollWidth,viewport:innerWidth}));
 assert.ok(traceWidth.scrollWidth<=traceWidth.clientWidth+1,'Goal trace has no internal horizontal overflow');
 assert.ok(traceWidth.page<=traceWidth.viewport+1,'Goal trace does not overflow the narrow page');
 await planStatus.scrollIntoViewIfNeeded();
 await page.screenshot({path:path.join(out,'workflow-readiness-390-light.png'),fullPage:false});
 await automationPanel.scrollIntoViewIfNeeded();await page.screenshot({path:path.join(out,'workflow-automation-390-light.png'),fullPage:false});
 await goalTracePanel.scrollIntoViewIfNeeded();
 await page.screenshot({path:path.join(out,'goal-trace-390-light.png'),fullPage:false});
 await page.setViewportSize({width:1440,height:960});
 result.checks.push({kind:'goalTrace',taskId:tracePlan.taskId,automationTaskId:tracePlan.automationTaskId,revision:tracePlan.revision,linkedTask:true,planReadiness:true,nextReady:true,localSchedule:true,localOnly:true,readOnly:true,widths:[1440,390],overflow:false});
 await find('finance');
 const finance=page.locator('.r-settlement');
 await finance.waitFor();
 const seeded=await page.evaluate(async()=>{
  const invoke=async(tool,arguments_)=>{
   const response=await fetch('/v1/invoke',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({tool,arguments:arguments_,client:'browser'})});
   const body=await response.json();if(!response.ok)throw Error(body.error||'request_failed');return body;
  };
  const scope={platform:'ozon',store_ref:'synthetic-store',market:'RU'};
  const preview=await invoke('commerce_order_import_preview',{
   filename:'finance-orders.csv',
   content:'order_id,line_id,sku,order_date,quantity,unit_price,currency\nSYN-1,1,SYN-A,2026-11-01,2,12.50,CNY\n',
   scope,synthetic:true,
   field_mapping:{order_id:'order_id',line_id:'line_id',sku:'sku',order_date:'order_date',quantity:'quantity',unit_price:'unit_price',currency:'currency'},
   idempotency_key:'finance-ui-order-preview'
  });
  return invoke('commerce_order_import_confirm',{batch_id:preview.id,expected_sha256:preview.sha256,confirmed:true,idempotency_key:'finance-ui-order-confirm'});
 });
 assert.equal(seeded.status,'confirmed');
 await finance.getByLabel('店铺引用').fill('synthetic-store');
 await finance.getByRole('button',{name:'填入合成示例',exact:true}).click();
 const financeButtonRows=await visibleButtonContrast(finance.getByRole('button'));assertButtonContrast(financeButtonRows,'Finance light');
 await finance.getByRole('button',{name:'预览结算资料',exact:true}).click();
 await finance.getByRole('heading',{name:/synthetic-settlement\.csv · 待确认/,exact:true}).waitFor();
 await finance.getByRole('checkbox',{name:/我已核对店铺范围/}).check();
 await finance.getByRole('button',{name:'确认本机导入',exact:true}).click();
 await finance.getByRole('heading',{name:/synthetic-settlement\.csv · 已确认/,exact:true}).waitFor();
 await finance.getByRole('button',{name:'运行对账',exact:true}).click();
 await finance.getByRole('heading',{name:'对账结果 · RECONCILED',exact:true}).waitFor();
 const financeText=await finance.innerText();
 const totals=finance.getByRole('table',{name:'按币种汇总',exact:true});
 await totals.getByRole('columnheader',{name:'已对齐订单贡献',exact:true}).waitFor();
 await totals.getByRole('columnheader',{name:'已记录平台净额',exact:true}).waitFor();
 const cny=totals.locator('tbody tr').filter({hasText:/^\s*CNY/});
 assert.equal(await cny.count(),1);
 const amounts=await cny.locator('td').allTextContents();
 assert.equal(amounts[1],'10.00');
 assert.equal(amounts[3],'22.00');
 assert.match(financeText,/已对齐/);
 await page.emulateMedia({colorScheme:'light',reducedMotion:'no-preference'});
 await finance.evaluate(element=>element.scrollIntoView({block:'start'}));
 await page.screenshot({path:path.join(out,'finance-reconciliation-1440-light.png'),fullPage:false});
 await page.setViewportSize({width:390,height:844});
 await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'});
 await finance.evaluate(element=>element.scrollIntoView({block:'start'}));
 await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
 const financeDarkButtonRows=await visibleButtonContrast(finance.getByRole('button'));assertButtonContrast(financeDarkButtonRows,'Finance dark');
 const financeWidth=await page.evaluate(()=>({scrollWidth:document.documentElement.scrollWidth,innerWidth,unnamed:[...document.querySelectorAll('.r-settlement input,.r-settlement textarea,.r-settlement select')].filter(e=>e.getClientRects().length&&!e.closest('[hidden]')&&!e.labels?.length&&!e.getAttribute('aria-label')&&!e.getAttribute('aria-labelledby')).length}));
 assert.ok(financeWidth.scrollWidth<=financeWidth.innerWidth,'Finance reconciliation has no page-level horizontal overflow');
 assert.equal(financeWidth.unnamed,0,'Every finance control has a visible label');
 await page.screenshot({path:path.join(out,'finance-reconciliation-390-dark.png'),fullPage:false});
 await page.setViewportSize({width:1440,height:960});await page.emulateMedia({colorScheme:'light',reducedMotion:'no-preference'});
 result.checks.push({kind:'financeReconciliation',seedOrder:seeded.status,status:'RECONCILED',contribution:'10.00',platformNet:'22.00',widths:[1440,390],pageOverflow:false,unnamedControls:0});
 await find('usage');
 const usage=page.locator('.r-usage');await usage.waitFor();
 await usage.getByRole('button',{name:'填入合成示例',exact:true}).click();
 const usageContent=usage.locator('textarea[name="content"]');
 const [usageHeader,pricedRow,unknownRow]=(await usageContent.inputValue()).trim().split('\n');
 const independentSameId=unknownRow.replace(/^R2,/, 'R1,');
 const knownZero=unknownRow.replace(/local-test/, 'zero-cost-model').replace('100,,CNY', '100,0.00,CNY');
 await usageContent.fill([usageHeader,pricedRow,independentSameId,knownZero].join('\n')+'\n');
 const usageButtonRows=await visibleButtonContrast(usage.getByRole('button'));assertButtonContrast(usageButtonRows,'Usage light');
 await usage.getByRole('button',{name:'预览用量回执',exact:true}).click();
 await usage.getByRole('heading',{name:/synthetic-usage\.csv · 待确认/,exact:true}).waitFor();
 const usagePreview=usage.getByRole('region',{name:'用量回执预览'});
 const openAiPreviewRow=usagePreview.locator('tbody tr').filter({hasText:'OpenAI / gpt-test'});
 const localPreviewRow=usagePreview.locator('tbody tr').filter({hasText:'Local / local-test'});
 assert.match((await openAiPreviewRow.locator('th[scope="row"]').innerText()).trim(),/^R1\s*第\s*2\s*行$/);
 assert.match((await localPreviewRow.locator('th[scope="row"]').innerText()).trim(),/^R1\s*第\s*3\s*行$/);
 await usage.getByRole('checkbox',{name:/我已核对回执来源/}).check();
 await usage.getByRole('button',{name:'确认本机导入',exact:true}).click();
 await usage.getByRole('heading',{name:/synthetic-usage\.csv · 已确认/,exact:true}).waitFor();
 await usage.getByText(/其中 1 条金额未知/).waitFor();
 const usageText=await usage.innerText();
 assert.match(usageText,/OpenAI \/ gpt-test/);
 assert.match(usageText,/其中 1 条金额未知/);
 assert.match(usageText,/Local \/ local-test/);
 const usageSummary=usage.getByRole('region',{name:'按供应商和模型汇总'});
 const unknownAmountRow=usageSummary.getByRole('row',{name:/Local \/ local-test/});
 await unknownAmountRow.getByRole('cell',{name:'未知',exact:true}).waitFor();
 assert.equal(await unknownAmountRow.getByRole('cell',{name:/0(?:\.00)? CNY/}).count(),0);
 await usageSummary.getByRole('row',{name:/Local \/ zero-cost-model/}).getByRole('cell',{name:'0.00 CNY',exact:true}).waitFor();
 const realPreview=await invoke('commerce_usage_preview',{
  filename:'isolated-real-mode-usage.csv',content:usageHeader+'\n'+pricedRow.replace('0.12','0.22')+'\n',
  synthetic:false,field_mapping:Object.fromEntries(usageHeader.split(',').map(field=>[field,field])),
  idempotency_key:'synthetic-qa-real-mode-preview',
 });
 const realUsage=await invoke('commerce_usage_confirm',{
  batch_id:realPreview.id,expected_sha256:realPreview.sha256,confirmed:true,idempotency_key:'synthetic-qa-real-mode-confirm',
 });
 assert.equal(realUsage.accepted_count,1);
 assert.equal((await invoke('commerce_usage_summary',{synthetic:false})).items[0].known_cost,'0.22');
 assert.equal((await invoke('commerce_usage_summary',{synthetic:true,provider:'OpenAI'})).items[0].known_cost,'0.12');
 await usage.evaluate(element=>element.scrollIntoView({block:'start'}));
 await page.screenshot({path:path.join(out,'usage-receipts-1440-light.png'),fullPage:false});
 await page.setViewportSize({width:390,height:844});await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'});
 await usage.evaluate(element=>element.scrollIntoView({block:'start'}));
 await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
 const usageDarkButtonRows=await visibleButtonContrast(usage.getByRole('button'));assertButtonContrast(usageDarkButtonRows,'Usage dark');
 const usageWidth=await page.evaluate(()=>({scrollWidth:document.documentElement.scrollWidth,innerWidth,unnamed:[...document.querySelectorAll('.r-usage input,.r-usage textarea,.r-usage select')].filter(e=>e.getClientRects().length&&!e.closest('[hidden]')&&!e.labels?.length&&!e.getAttribute('aria-label')&&!e.getAttribute('aria-labelledby')).length}));
 assert.ok(usageWidth.scrollWidth<=usageWidth.innerWidth,'Usage receipts page has no page-level horizontal overflow');
 assert.equal(usageWidth.unnamed,0,'Every usage receipt control has a visible label');
 await page.screenshot({path:path.join(out,'usage-receipts-390-dark.png'),fullPage:false});
 await page.setViewportSize({width:1440,height:960});await page.emulateMedia({colorScheme:'light',reducedMotion:'no-preference'});
 await page.goto(origin+'/workspace?tab=usage&demo=false');
 await usage.getByText(/本机资料范围/).waitFor();
 assert.equal(await usage.getByRole('button',{name:'填入合成示例',exact:true}).count(),0);
 await usage.getByRole('region',{name:'按供应商和模型汇总'}).getByRole('cell',{name:'0.22 USD',exact:true}).waitFor();
 assert.equal(await usageContent.inputValue(),'');
 await page.goto(origin+'/workspace?tab=usage&demo=true');
 await usage.getByText(/合成验证范围/).waitFor();
 result.checks.push({kind:'buttonTextContrast',minimum:4.5,financeLight:financeButtonRows.length,financeDark:financeDarkButtonRows.length,usageLight:usageButtonRows.length,usageDark:usageDarkButtonRows.length});
 result.checks.push({kind:'usageReceipts',receipts:3,unknownCostReceipts:1,knownZeroCost:'0.00 CNY',inferredCost:false,
  sameIdAcrossSuppliers:true,separateDataModes:true,sourceRows:true,unknownIsNotZero:true,widths:[1440,390],pageOverflow:false,unnamedControls:0});
 await find('routing');
 const routing=page.locator('.r-routing');await routing.waitFor();
 await routing.getByLabel('启用智能选端').check();
 await routing.getByLabel(/我已核对三个执行端各只出现一次/).check();
 await routing.getByRole('button',{name:'保存智能选端策略',exact:true}).click();
 await routing.getByText(/智能选端已保存/).waitFor();
 await routing.evaluate(element=>element.scrollIntoView({block:'start'}));
 await page.screenshot({path:path.join(out,'execution-routing-1440-light.png'),fullPage:false});
 await page.setViewportSize({width:390,height:844});await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'});
 await routing.evaluate(element=>element.scrollIntoView({block:'start'}));
 const routingWidth=await page.evaluate(()=>({scrollWidth:document.documentElement.scrollWidth,innerWidth,unnamed:[...document.querySelectorAll('.r-routing input,.r-routing select')].filter(e=>e.getClientRects().length&&!e.closest('[hidden]')&&!e.labels?.length&&!e.getAttribute('aria-label')&&!e.getAttribute('aria-labelledby')).length}));
 assert.ok(routingWidth.scrollWidth<=routingWidth.innerWidth,'Execution routing page has no page-level horizontal overflow');
 assert.equal(routingWidth.unnamed,0,'Every execution routing control has a visible label');
 await page.screenshot({path:path.join(out,'execution-routing-390-dark.png'),fullPage:false});
 await page.setViewportSize({width:1440,height:960});await page.emulateMedia({colorScheme:'light',reducedMotion:'no-preference'});
 result.checks.push({kind:'executionRouting',enabled:true,priority:['dsh','hermes','codex'],unknownReplay:'blocked',widths:[1440,390],pageOverflow:false,unnamedControls:0});
 const releaseCalls=[];
 const releaseRoute=async route=>{
  const call=route.request().postDataJSON();
  if(call?.tool!=='commerce_release_preflight_get')return route.continue();
  releaseCalls.push(call.tool);
  return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({
   status:'needs_license_static_and_install_validation',
   planned_owned_files:[{path:'commerce/settlement_reconciliation.py',sha256:'a'.repeat(64),public_base_state:'absent'}],
   transitive_python_files_checked:40,
   missing_base_dependencies_outside_owned_scope:[],
   public_checkout_written:false,git_stage_or_commit:false,network_or_push:false,private_state_included:false,
   privacy_scan:'limited_pattern_scan_passed',license_review:'inventory_present_review_pending',
   static_data_and_optional_runtime_dependencies:'inventory_present_review_pending',clean_install_verified:false,
   publish_ready:false,overall_project:'partial',public_base_commit:'b'.repeat(40),public_base_dirty:false,
   dependency_inventory:{status:'project_license_missing',manifests:['commerce/workbench/package-lock.json'],project_license_files:[],third_party_notice:true,python_requirements:['PyYAML==6.0.3'],node_inventory:[{manifest:'commerce/workbench/package-lock.json',lockfile_version:3,packages:1008,license_metadata_present:1006,missing_license_metadata_count:2,license_evidence_resolved_count:1,license_evidence_unresolved_count:1}],node_license_evidence:{status:'present',packages:[{package:'khroma',version:'2.1.0',license:'MIT',hash_verified:true,reviewed:false}],files_verified:1,independent_legal_approval:false},license_reviewed:false,optional_runtime_reviewed:false,legal_approval:false},
   safety:{public_checkout_written:false,git_stage_or_commit:false,network_or_push:false,private_state_included:false}
  })});
 };
 await page.route('**/v1/invoke',releaseRoute);
 await find('release');
 const release=page.locator('.r-release');await release.waitFor();
 await release.getByText(/尚未就绪/).waitFor();
 const releaseText=await release.innerText();
 assert.match(releaseText,/有限模式扫描通过，仍需独立隐私审阅/);
 assert.match(releaseText,/项目许可证\s*尚未提供/);
 assert.match(releaseText,/1008/);
 assert.match(releaseText,/1 已匹配 · 1 待补/);
 assert.match(releaseText,/写入公开副本\s*否/);
 await release.evaluate(element=>element.scrollIntoView({block:'start'}));
 await page.screenshot({path:path.join(out,'release-preflight-1440-light.png'),fullPage:false});
 await page.setViewportSize({width:390,height:844});await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'});
 await release.evaluate(element=>element.scrollIntoView({block:'start'}));
 const releaseWidth=await page.evaluate(()=>({scrollWidth:document.documentElement.scrollWidth,innerWidth,unnamed:[...document.querySelectorAll('.r-release button')].filter(e=>e.getClientRects().length&&!e.textContent?.trim()&&!e.getAttribute('aria-label')&&!e.getAttribute('aria-labelledby')).length}));
 assert.ok(releaseWidth.scrollWidth<=releaseWidth.innerWidth,'Release preflight has no page-level horizontal overflow');
 assert.equal(releaseWidth.unnamed,0,'Release actions have visible text or accessible labels');
 await page.screenshot({path:path.join(out,'release-preflight-390-dark.png'),fullPage:false});
 await page.setViewportSize({width:1440,height:960});await page.emulateMedia({colorScheme:'light',reducedMotion:'no-preference'});
 await page.unroute('**/v1/invoke',releaseRoute);
 assert.deepEqual(releaseCalls,['commerce_release_preflight_get']);
 result.checks.push({kind:'releasePreflight',status:'needs_license_static_and_install_validation',missingDependencies:0,privacyFindings:0,plannedFiles:1,publishReady:false,writes:0,widths:[1440,390],pageOverflow:false,unnamedActions:0});
 await find('backup');
 const backup=page.locator('.r-backup');await backup.waitFor();
 await backup.getByLabel(/我确认本次操作只作用于本机私有状态目录/).check();
 await backup.getByRole('button',{name:'创建数据库备份',exact:true}).click();
 await backup.getByText('数据库备份已创建并通过完整性检查。',{exact:true}).waitFor();
 await backup.getByLabel(/我确认本次操作只作用于本机私有状态目录/).check();
 await backup.getByRole('button',{name:'运行隔离恢复演练',exact:true}).click();
 await backup.getByText('隔离恢复已通过，临时副本能够打开服务并读回记录。',{exact:true}).waitFor({timeout:30000});
 const backupText=await backup.innerText();
 assert.match(backupText,/仅数据库/);
 assert.match(backupText,/passed/);
 assert.match(backupText,/本页不执行该命令/);
 await backup.evaluate(element=>element.scrollIntoView({block:'start'}));
 await page.screenshot({path:path.join(out,'backup-restore-1440-light.png'),fullPage:false});
 await page.setViewportSize({width:390,height:844});await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'});
 await backup.evaluate(element=>element.scrollIntoView({block:'start'}));
 const backupWidth=await page.evaluate(()=>({scrollWidth:document.documentElement.scrollWidth,innerWidth,unnamed:[...document.querySelectorAll('.r-backup input,.r-backup select,.r-backup button')].filter(e=>e.getClientRects().length&&!e.closest('[hidden]')&&!e.labels?.length&&!e.textContent?.trim()&&!e.getAttribute('aria-label')&&!e.getAttribute('aria-labelledby')).length}));
 assert.ok(backupWidth.scrollWidth<=backupWidth.innerWidth,'Backup and restore page has no page-level horizontal overflow');
 assert.equal(backupWidth.unnamed,0,'Backup controls have visible labels or text');
 await page.screenshot({path:path.join(out,'backup-restore-390-dark.png'),fullPage:false});
 await page.setViewportSize({width:1440,height:960});await page.emulateMedia({colorScheme:'light',reducedMotion:'no-preference'});
 result.checks.push({kind:'backupRestore',databaseOnly:true,drill:'passed',liveStateWritten:false,networkUsed:false,fullAssetUiExecution:false,widths:[1440,390],pageOverflow:false,unnamedControls:0});
 const deliveryCalls=[];let deliveryState=null;
 const deliveryDraft={id:'support-draft',status:'local_review_recorded',draft:{kind:'support',draft_sha256:'a'.repeat(64),content:{fields:{reply:'合成买家回复，等待外部渠道人工发送。'}}},preflight:{ready_for_local_review:true},order_context:{status:'current',context:{scope:{demo:true,platform:'ozon',store_id:'synthetic-store',market:'RU'},order:{id:'SYN-1:1',order_id:'SYN-1'}}}};
 const deliveryRoute=async route=>{
  const call=route.request().postDataJSON(),tool=call?.tool;
  if(!['commerce_business_list','commerce_channel_status','commerce_message_delivery_list','commerce_business_get','commerce_message_delivery_prepare','commerce_message_delivery_record_receipt'].includes(tool))return route.continue();
  deliveryCalls.push(tool);let body;
  if(tool==='commerce_business_list')body={sources:[],drafts:[{id:'support-draft',kind:'support',status:'local_review_recorded',scope:{store_ref:'synthetic-store'}}]};
  else if(tool==='commerce_channel_status')body={channels:[{id:'feishu',name:'飞书',readiness:'authorization_required',adapter_available:true,credentials_present:false,runtime_status:'not_running',delivery_verified:false}]};
  else if(tool==='commerce_message_delivery_list')body={items:[]};
  else if(tool==='commerce_business_get')body=deliveryDraft;
  else deliveryState={id:'delivery-1',sha256:'b'.repeat(64),status:tool==='commerce_message_delivery_prepare'?'ready_for_external_send':'sent',draft_id:'support-draft',channel:'feishu',channel_name:'飞书',recipient_ref:'chat.synthetic-001',message:'合成买家回复，等待外部渠道人工发送。',message_sha256:'c'.repeat(64),created_at:1796000000,receipts:tool==='commerce_message_delivery_record_receipt'?[{outcome:'sent',observed_at:'2026-11-29T07:00:00Z',external_id:'external-message-1',evidence_ref:'receipt-1',delivery_verified:false}]:[],external_transport:'not_called',delivery_verified:false},body=deliveryState;
  return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
 };
 await page.route('**/v1/invoke',deliveryRoute);
 await find('deliveries');
 const delivery=page.locator('.r-delivery');await delivery.waitFor();
 await delivery.getByLabel('脱敏接收引用',{exact:true}).fill('chat.synthetic-001');
 await delivery.getByLabel(/我已核对准确草稿/).check();
 await delivery.getByRole('button',{name:'准备外部发送',exact:true}).click();
 await delivery.getByText(/发送清单已准备/).waitFor();
 await delivery.getByLabel('外部消息标识').fill('external-message-1');
 await delivery.getByLabel('回执依据').fill('receipt-1');
 await delivery.getByLabel(/我确认这是外部渠道产生/).check();
 await delivery.getByRole('button',{name:'登记外部回执',exact:true}).click();
 await delivery.getByText(/外部回执已按操作者录入记录/).waitFor();
 const deliveryText=await delivery.innerText();
 assert.match(deliveryText,/已登记发送/);
 assert.match(deliveryText,/未独立验证/);
 assert.match(deliveryText,/external-message-1/);
 await delivery.evaluate(element=>element.scrollIntoView({block:'start'}));
 await page.screenshot({path:path.join(out,'message-delivery-1440-light.png'),fullPage:false});
 await page.setViewportSize({width:390,height:844});await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'});
 await delivery.evaluate(element=>element.scrollIntoView({block:'start'}));
 const deliveryWidth=await page.evaluate(()=>({scrollWidth:document.documentElement.scrollWidth,innerWidth,unnamed:[...document.querySelectorAll('.r-delivery input,.r-delivery select,.r-delivery button')].filter(e=>e.getClientRects().length&&!e.closest('[hidden]')&&!e.labels?.length&&!e.textContent?.trim()&&!e.getAttribute('aria-label')&&!e.getAttribute('aria-labelledby')).length}));
 assert.ok(deliveryWidth.scrollWidth<=deliveryWidth.innerWidth,'Message delivery page has no page-level horizontal overflow');
 assert.equal(deliveryWidth.unnamed,0,'Delivery controls have visible labels or text');
 await page.screenshot({path:path.join(out,'message-delivery-390-dark.png'),fullPage:false});
 await page.setViewportSize({width:1440,height:960});await page.emulateMedia({colorScheme:'light',reducedMotion:'no-preference'});
 await page.unroute('**/v1/invoke',deliveryRoute);
 assert.ok(deliveryCalls.includes('commerce_message_delivery_prepare'));
 assert.ok(deliveryCalls.includes('commerce_message_delivery_record_receipt'));
 result.checks.push({kind:'messageDelivery',manifestPrepared:true,operatorReceipt:'sent',externalTransport:'not_called',deliveryVerified:false,widths:[1440,390],pageOverflow:false,unnamedControls:0});
 await find('operations');await page.locator('.r-cost-page input[name="price"]').waitFor();
 const field=page.locator('.r-cost-page input[name="price"]');
 await page.emulateMedia({forcedColors:'active'});
 const fieldStyle=()=>field.evaluate(e=>{const s=getComputedStyle(e);return{outline:s.outline,boxShadow:s.boxShadow,border:s.border,forcedColors:matchMedia('(forced-colors: active)').matches}});
 await field.evaluate(e=>e.blur());const unfocused=await fieldStyle();await field.focus();
 result.checks.push({kind:'forcedColorsInputFocus',unfocused,focused:await fieldStyle()});
 await page.emulateMedia({forcedColors:'none'});
 // A real drag starts inside the dialog and ends on its backdrop.
 await page.locator('.r-search').click();
 const dialog=page.getByRole('dialog');await dialog.getByRole('searchbox').fill('未完成的关键词');
 const rect=await dialog.boundingBox();
 await page.mouse.move(rect.x+rect.width/2,rect.y+40);await page.mouse.down();await page.mouse.move(8,8,{steps:8});await page.mouse.up();
 result.checks.push({kind:'dialogDragOut',openAfterInsidePressOutsideRelease:await page.getByRole('dialog').count()});
 if(await page.getByRole('dialog').count())await page.keyboard.press('Escape');
 // Test the original restock module in a blank document with synthetic API responses.
 const imePage=await context.newPage();await imePage.goto(origin+'/workspace?tab=overview&demo=true');
 await imePage.evaluate(()=>{document.body.innerHTML='<div id="audit-live"></div>';window.__auditSaves=[];});
 await imePage.addScriptTag({content:await readFile(path.join(root,'commerce/web/live-plan-ui.js'),'utf8')});
 result.checks.push({kind:'imeRestock',...await imePage.evaluate(async()=>{
  const data={candidates:[{key:'synthetic',product_id:'synthetic',type:'fbs',scope:'synthetic',available:10,observed_at:'2026-11-17T00:00:00Z',source_sha256:'a'.repeat(64),fresh:true}],plans:[]};
  const api=async(tool,args)=>{if(tool==='commerce_live_readiness')return{complete:0,total:0,checks:[],deliveries:[],notice:'synthetic'};if(tool==='commerce_live_restock_list')return data;if(tool==='commerce_live_restock_save'){window.__auditSaves.push(args);return{};}throw Error(tool)};
  let module;const repaint=()=>document.querySelector('#audit-live').innerHTML=module.render();
  module=window.CommerceLivePlans({api,repaint,toast:()=>{}});await module.load();module.select('synthetic');
  const input=document.querySelector('#live-plan-source_ref');input.value='未上屏的拼音';input.dispatchEvent(new Event('input',{bubbles:true}));
  input.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));
  const key=new KeyboardEvent('keydown',{key:'Enter',keyCode:229,isComposing:true,bubbles:true,cancelable:true});input.dispatchEvent(key);
  await new Promise(resolve=>setTimeout(resolve,10));
  return{isComposing:key.isComposing,keyCode:key.keyCode,prevented:key.defaultPrevented,saveCalls:window.__auditSaves.length};
 })});
 await imePage.close();
 await find('memory');await page.locator('.r-page:visible').first().waitFor();
 result.checks.push({kind:'memoryInputs',inputs:await page.locator('main input').evaluateAll(es=>es.filter(e=>e.getClientRects().length).map(e=>({type:e.type,placeholder:e.placeholder,label:e.labels?.[0]?.textContent||e.getAttribute('aria-label')})))});
 await page.getByRole('button',{name:'设置',exact:true}).click();
 const settings=page.getByRole('dialog');
 await settings.locator('summary').focus();
 const before=await settings.evaluate(e=>({active:document.activeElement.outerHTML,controls:[...e.querySelectorAll('button,input,select,summary')].map(c=>({tag:c.tagName,text:c.textContent,id:c.id,rects:c.getClientRects().length,visible:c.checkVisibility(),tabIndex:c.tabIndex,disabled:c.disabled}))}));
 const trace=[];for(let i=0;i<3;i++){await page.keyboard.press('Tab');trace.push(await page.evaluate(()=>({tag:document.activeElement.tagName,id:document.activeElement.id,text:document.activeElement.textContent?.slice(0,70),inside:!!document.activeElement?.closest('dialog')})));}
 result.checks.push({kind:'dialogTabWrap',before,trace});
 await page.keyboard.press('Escape');
 result.checks.push({kind:'dialogEscape',closed:await page.getByRole('dialog').count()===0});
 await find('connections');
 const connRoot=page.locator('.connections-root');await connRoot.waitFor();
 result.checks.push({kind:'connectionHelp',remainingHelp:await connRoot.locator('[data-ui-help]').count(),headings:await connRoot.locator('h2[title]').evaluateAll(es=>es.map(e=>({text:e.textContent,title:e.title,tabIndex:e.tabIndex}))),secondInstructionVisible:(await connRoot.innerText()).includes('保存连接不会代替授权范围核对')});
 // Reproduce the outer host's opaque iframe and nonce protocol, without a native app.
 const host=await context.newPage();
 await host.route(origin+'/audit-host',route=>route.fulfill({contentType:'text/html',body:'<button id="before">Host before</button><iframe title="Audit workspace" sandbox="allow-scripts allow-forms allow-downloads" style="width:1400px;height:850px"></iframe><button id="after">Host after</button>'}));
 await host.exposeFunction('auditInvoke',async(tool,args)=>{const r=await context.request.post(origin+'/v1/invoke',{data:{tool,arguments:args,client:'test'}});if(!r.ok())throw Error('Synthetic invoke failed');return r.json();});
 await host.goto(origin+'/audit-host');
 const html=await(await context.request.get(origin+'/workspace')).text();
 await host.evaluate(html=>{const iframe=document.querySelector('iframe'),nonce='synthetic-modern-web-audit';window.addEventListener('message',async e=>{const m=e.data;if(e.source!==iframe.contentWindow||m?.nonce!==nonce||m?.type!=='commerce:call')return;try{const value=await window.auditInvoke(m.tool,m.arguments);iframe.contentWindow.postMessage({type:'commerce:result',nonce,id:m.id,result:value},'*');}catch{iframe.contentWindow.postMessage({type:'commerce:result',nonce,id:m.id,error:'synthetic_error'},'*');}});iframe.srcdoc=html.replaceAll('__COMMERCE_BRIDGE_NONCE__',nonce);},html);
 const frame=host.frameLocator('iframe');await frame.locator('.r-app').waitFor();await frame.getByRole('button',{name:'设置',exact:true}).click();
 const frameDialog=frame.getByRole('dialog');await frameDialog.locator('summary').focus();await host.keyboard.press('Tab');
 const forward={hostActive:await host.evaluate(()=>({tag:document.activeElement.tagName,id:document.activeElement.id})),frameActive:await frameDialog.evaluate(()=>({tag:document.activeElement.tagName,inside:!!document.activeElement.closest('dialog')}))};
 await frameDialog.getByRole('button',{name:'关闭弹窗'}).focus();await host.keyboard.press('Shift+Tab');
 const backward=await frameDialog.evaluate(()=>({tag:document.activeElement.tagName,text:document.activeElement.textContent,visible:document.activeElement.checkVisibility()}));
 await frameDialog.evaluate(()=>{HTMLElement.prototype.checkVisibility=undefined;});
 await frameDialog.locator('summary').focus();await host.keyboard.press('Tab');
 const fallback=await frameDialog.evaluate(()=>({inside:!!document.activeElement.closest('dialog'),text:document.activeElement.textContent}));
 result.checks.push({kind:'visibilityFallback',...fallback});
 result.checks.push({kind:'opaqueIframeDialogFocus',forward,backward});await host.close();
 const libraryPage=await context.newPage();await libraryPage.goto(origin+'/workspace?tab=memory&demo=true');
 const layeredSearch=libraryPage.getByRole('searchbox',{name:'关键词',exact:true});await layeredSearch.fill('synthetic');let layeredCalls=0;
 const layeredObserver=request=>{if(request.url().endsWith('/v1/invoke')&&request.postDataJSON()?.tool==='commerce_memory_search')layeredCalls++};libraryPage.on('request',layeredObserver);
 for(const values of [{isComposing:true,keyCode:13},{isComposing:false,keyCode:229}])await layeredSearch.evaluate((e,values)=>e.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true,...values})),values);
 await libraryPage.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));assert.equal(layeredCalls,0);
 const layeredSent=libraryPage.waitForRequest(r=>r.url().endsWith('/v1/invoke')&&r.postDataJSON()?.tool==='commerce_memory_search');await layeredSearch.press('Enter');await layeredSent;assert.equal(layeredCalls,1);
 libraryPage.off('request',layeredObserver);result.checks.push({kind:'layeredMemoryIME',compositionCalls:0,ordinaryEnter:1});
 await libraryPage.getByRole('button',{name:'参考知识',exact:true}).click();
 await libraryPage.waitForFunction(()=>[...document.querySelectorAll('button')].some(e=>e.textContent==='刷新目录'&&!e.disabled));
 const knowledge=libraryPage.getByRole('searchbox',{name:'查找笔记',exact:true});
 let searches=0;const observe=request=>{if(request.url().endsWith('/v1/invoke')&&request.postDataJSON()?.tool==='commerce_knowledge_search')searches++;};libraryPage.on('request',observe);
 await knowledge.pressSequentially('synthetic');
 const typed=await knowledge.inputValue();
 const sent=libraryPage.waitForRequest(request=>request.url().endsWith('/v1/invoke')&&request.postDataJSON()?.tool==='commerce_knowledge_search',{timeout:4000}).catch(()=>null);
 await knowledge.press('Enter');const request=await sent;const ordinaryEnter=searches;
 await libraryPage.getByRole('button',{name:'搜索正文',exact:true}).waitFor();
 await knowledge.pressSequentially('-ime');const beforeIME=await knowledge.inputValue();
 await knowledge.evaluate(e=>e.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',keyCode:13,isComposing:true,bubbles:true,cancelable:true})));
 await libraryPage.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
 result.checks.push({kind:'knowledgeIME',typed,beforeIME,whileComposing:searches-ordinaryEnter,ordinaryEnter,request:!!request});libraryPage.off('request',observe);
 const legacyTasks=await context.newPage();await legacyTasks.goto(origin+'/legacy?tab=tasks');
 await legacyTasks.locator('.app[data-workspace-tab="tasks"][data-view-ready="true"]').waitFor();
 await legacyTasks.locator('[data-action="new-task"]').first().click();const taskTitle=legacyTasks.locator('#task-title');await taskTitle.fill('合成输入法任务');
 let taskCreates=0;legacyTasks.on('request',r=>{if(r.url().endsWith('/v1/invoke')&&r.postDataJSON()?.tool==='commerce_task_create')taskCreates++});
 for(const values of [{isComposing:true,keyCode:13},{isComposing:false,keyCode:229}])await taskTitle.evaluate((e,values)=>e.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true,...values})),values);
 await legacyTasks.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));assert.equal(taskCreates,0);assert.equal(await taskTitle.inputValue(),'合成输入法任务');
 await taskTitle.press('Enter');await legacyTasks.getByRole('dialog').waitFor({state:'hidden'});assert.equal(taskCreates,1);
 result.checks.push({kind:'legacyTaskIME',compositionCalls:0,ordinaryEnter:1});await legacyTasks.close();
 await page.goto(origin+'/workspace?tab=workspace&case_id='+caseId+'&demo=true');
 const product=page.frameLocator('iframe[title="完整商品内容编辑"]');await product.locator('#pw-main[aria-busy="false"]').waitFor();
 assert.equal(await page.locator('#workspace-assistant-toggle').getAttribute('aria-expanded'),'false');
 await page.locator('#workspace-assistant-toggle').click();
 await page.locator('.r-shared-assistant[aria-busy="false"] #copilot-message').fill('synthetic-unsent-draft');
 assert.ok((await page.locator('.r-shared-assistant .copilot-context-label').textContent()).includes(caseId),'An explicitly opened assistant keeps the original product identity');
 const assistantBox=await page.locator('.r-shared-assistant').boundingBox(),businessBox=await page.locator('#main-workspace').boundingBox();
 assert.ok(assistantBox.x>=businessBox.x+businessBox.width-1,'An explicitly opened desktop assistant occupies the right side');
 result.checks.push({kind:'assistantPlacement',defaultCollapsed:true,rightSide:true});
 await product.locator('[data-pw-tab="cost"]').click();
 const originalFrame=await page.locator('iframe[title="完整商品内容编辑"]').getAttribute('srcdoc');
 await product.getByRole('button',{name:'编辑成本',exact:true}).click();
 const purchase=page.locator('.r-cost-page input[name="purchase_cost"]');await purchase.fill('34');
 await find('connections');await page.locator('.connections-root').waitFor();await find('workspace');
 const preserved=(await page.locator('iframe[title="完整商品内容编辑"]').getAttribute('srcdoc'))===originalFrame;
 assert.equal(preserved,true,'Module navigation must preserve the decoded product frame');
 await page.locator('.r-shared-assistant[aria-busy="false"] #copilot-message').waitFor();assert.equal(await page.locator('#copilot-message').inputValue(),'synthetic-unsent-draft');
 await product.locator('[data-pw-tab="cost"]').click();await product.getByRole('button',{name:'编辑成本',exact:true}).click();
 assert.equal(await purchase.inputValue(),'34','The original bound cost form keeps unsaved input');
 result.checks.push({kind:'compressedProductDraft',preserved});
 await page.locator('#workspace-assistant-toggle').click();
 assert.equal(await page.locator('.r-shared-assistant:visible').count(),0);
 for(const width of [1440,390]){
  await page.setViewportSize({width,height:900});
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  for(const [route]of [['orders','订单'],['products','库存'],['restock','补货计划'],['platforms','平台数据'],['live','Ozon 经营'],['connections','连接与授权'],['creative','创意工作室']]){
   await find(route);
   if(route==='creative'){
    const child=page.frameLocator('iframe[title="专业业务模块"]');await child.locator('.app[data-workspace-tab="creative"][data-view-ready="true"]').waitFor();await child.getByRole('heading',{level:1}).first().waitFor();
    const fits=await child.locator('html').evaluate(e=>e.scrollWidth<=e.clientWidth+1)&&await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1);
    assert.equal(fits,true,route+' must fit viewport '+width);result.checks.push({kind:'legacyRouteFit',route,width,fits,heading:await child.getByRole('heading',{level:1}).first().innerText()});
   }else{
    await page.locator('.r-app[data-module="'+route+'"]').waitFor();
    const heading=page.locator('#main-workspace h1:visible').first();await heading.waitFor();
    const fits=await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1);
    assert.equal(fits,true,route+' must fit viewport '+width);result.checks.push({kind:'legacyRouteFit',route,width,fits,heading:await heading.innerText()});
   }
  }
 }
 assert.deepEqual(result.errors,[]);assert.deepEqual(result.external,[]);
 result.browser=await browser.version();result.completed=true;
}catch(e){result.fatal=e.stack;if(page){result.failureState=await page.evaluate(()=>({module:document.querySelector('.r-app')?.dataset.module,dialogs:[...document.querySelectorAll('dialog[open]')].map(e=>({label:e.getAttribute('aria-label'),alerts:[...e.querySelectorAll('[role="alert"]')].map(a=>a.textContent?.trim()).filter(Boolean),invalid:[...e.querySelectorAll(':invalid')].map(f=>f.id||f.name||f.tagName),text:e.textContent?.slice(0,300)}))})).catch(()=>null);await page.screenshot({path:path.join(out,'failure.png')}).catch(()=>{});}}
finally{
 if(browser)await browser.close();child.kill('SIGTERM');await stopped;await rm(work,{recursive:true,force:true});
 result.endHashes=await fingerprint();result.sourceStable=JSON.stringify(result.startHashes)===JSON.stringify(result.endHashes);
 await writeFile(path.join(out,'browser-results.json'),JSON.stringify(result,null,2)+'\n');
 const get=kind=>result.checks.find(check=>check.kind===kind);
 const requirements=[['Collapsed assistants leave the complete business width',result.checks.filter(c=>c.kind==='viewport').length===4&&result.checks.filter(c=>c.kind==='viewport').every(c=>c.assistantExpanded==='false'&&c.mainWidth>=c.workWidth-2)],['Explicit desktop assistant opens on the right',get('assistantPlacement')?.defaultCollapsed===true&&get('assistantPlacement')?.rightSide===true],['Mobile AI toggle returns to the business page and trigger',get('mobileAssistant')?.returnsToPage===true&&get('mobileAssistant')?.returnsFocus===true],['Additional memory/task shortcuts preserve IME confirmation',get('layeredMemoryIME')?.ordinaryEnter===1&&get('legacyTaskIME')?.ordinaryEnter===1],['Application paints before unused inline documents',get('progressiveInline')?.paintBeforeData===true&&get('progressiveInline')?.legacyDecodedAfterData===true],['Related order rejects a changed source and recovers',get('alertOrderContext')?.changedSourceRejected===true&&get('alertOrderContext')?.recovered===true],['IME composition does not save',get('imeRestock')?.saveCalls===0],['Folded details keep Tab inside iframe',get('opaqueIframeDialogFocus')?.forward.hostActive.tag==='IFRAME'],['Dragging from dialog does not close',get('dialogDragOut')?.openAfterInsidePressOutsideRelease===1],['Connection instructions remain accessible',get('connectionHelp')?.secondInstructionVisible===true],['Initial document below 5 MB',result.load?.navigation?.[0]?.encodedBodySize<5000000],['Route title follows current module',get('routeTitle')?.cost==='成本与定价 · Phone-Lab'],['Knowledge search ignores IME but submits ordinary Enter',get('knowledgeIME')?.whileComposing===0&&get('knowledgeIME')?.ordinaryEnter===1&&get('knowledgeIME')?.typed==='synthetic'],['Visibility fallback keeps iframe focus',get('visibilityFallback')?.inside===true],['Artifact stays stable during regression',result.sourceStable]];
 requirements.splice(requirements.length-1,0,['Goal trace links a plan step to its original task and attempts',get('goalTrace')?.linkedTask===true&&get('goalTrace')?.planReadiness===true&&get('goalTrace')?.nextReady===true&&get('goalTrace')?.localSchedule===true&&get('goalTrace')?.localOnly===true&&get('goalTrace')?.readOnly===true&&get('goalTrace')?.overflow===false]);
 requirements.splice(requirements.length-1,0,['Global finder opens exact task, product and order IDs',get('globalObjectSearch')?.task===true&&get('globalObjectSearch')?.product===true&&get('globalObjectSearch')?.order===true&&get('globalObjectSearch')?.demoIsolation===true&&get('globalObjectSearch')?.narrowOverflow===false]);
 requirements.splice(requirements.length-1,0,['Growth experiment freezes one-variable design, stores both arms and reloads its result',get('growthExperiment')?.saved===true&&get('growthExperiment')?.frozen===true&&get('growthExperiment')?.baseline===true&&get('growthExperiment')?.variant===true&&get('growthExperiment')?.decisionReady===true&&get('growthExperiment')?.reloaded===true&&get('growthExperiment')?.widths.join(',')==='1440,390'&&get('growthExperiment')?.marketplaceWrites===false]);
 requirements.splice(requirements.length-1,0,['Growth experiment rejects other stores and retains historical observations after SKU change',get('growthExperiment')?.otherStoreRejected===true&&get('growthExperiment')?.changedSkuPreservesHistoricalObservations===true]);
 requirements.splice(requirements.length-1,0,['SOP lifecycle binds confirmed facts, publishes, reloads and withdraws',get('sopLifecycle')?.draft===true&&get('sopLifecycle')?.published===true&&get('sopLifecycle')?.activeSearch===true&&get('sopLifecycle')?.reloaded===true&&get('sopLifecycle')?.withdrawn===true&&get('sopLifecycle')?.widths.join(',')==='1440,390'&&get('sopLifecycle')?.externalActions===false]);
 requirements.splice(requirements.length-1,0,['Extension package previews without writing, then imports a disabled version only after confirmation',get('extensionPackageLifecycle')?.previewReadOnly===true&&get('extensionPackageLifecycle')?.licenseDeclared===true&&get('extensionPackageLifecycle')?.licenseReviewed===false&&get('extensionPackageLifecycle')?.requiredConfirmation===true&&get('extensionPackageLifecycle')?.importedEnabled===false&&get('extensionPackageLifecycle')?.testStatus==='not_tested'&&get('extensionPackageLifecycle')?.widths.join(',')==='1440,390'&&get('extensionPackageLifecycle')?.pageOverflow===false&&get('extensionPackageLifecycle')?.iframeOverflow===false&&get('extensionPackageLifecycle')?.externalActions===false]);
 requirements.splice(requirements.length-1,0,['Typed workflow lifecycle separates draft, test, enable, pinned run, retest, budget stop and cancellation',get('workflowLifecycle')?.draftDisabled===true&&get('workflowLifecycle')?.tested===true&&get('workflowLifecycle')?.enabled===true&&get('workflowLifecycle')?.pinnedVersion===1&&get('workflowLifecycle')?.runSucceeded===true&&get('workflowLifecycle')?.editRequiresRetest===true&&get('workflowLifecycle')?.budgetStopped===true&&get('workflowLifecycle')?.cancelStopped===true&&get('workflowLifecycle')?.widths.join(',')==='1440,390'&&get('workflowLifecycle')?.pageOverflow===false&&get('workflowLifecycle')?.iframeOverflow===false&&get('workflowLifecycle')?.externalActions===false]);
 requirements.splice(requirements.length-1,0,['Money-page text buttons meet 4.5:1 contrast',get('buttonTextContrast')?.minimum===4.5&&get('buttonTextContrast')?.financeLight>0&&get('buttonTextContrast')?.financeDark>0&&get('buttonTextContrast')?.usageLight>0&&get('buttonTextContrast')?.usageDark>0]);
 requirements.splice(requirements.length-1,0,['Usage receipts isolate provider and data mode and distinguish unknown from zero',get('usageReceipts')?.sameIdAcrossSuppliers===true&&get('usageReceipts')?.separateDataModes===true&&get('usageReceipts')?.sourceRows===true&&get('usageReceipts')?.unknownIsNotZero===true]);
 requirements.splice(requirements.length-1,0,['Narrow theme control keeps a labeled 44px target and visible focus',get('compactThemeControl')?.width>=44&&get('compactThemeControl')?.height>=44&&get('compactThemeControl')?.label==='界面主题'&&get('compactThemeControl')?.outlineStyle==='solid'&&get('compactThemeControl')?.outlineWidth>=3]);
 result.requirements=requirements.map(([name,passed])=>({name,passed}));
 await writeFile(path.join(out,'browser-results.json'),JSON.stringify(result,null,2)+'\n');
 if(requirements.some(([,passed])=>!passed)){process.exitCode=1;console.error('Regression failures: '+requirements.filter(([,passed])=>!passed).map(([name])=>name).join('; '));}
 if(result.fatal){await writeFile(path.join(out,'fixture-stderr.txt'),stderr);if(result.failureState)console.error('Failure state:',JSON.stringify(result.failureState));console.error(result.fatal);process.exitCode=1;}
 else console.log(JSON.stringify(result,null,2));
}
