// Packed documents and system pages load only after navigation. Synthetic local fixture.
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import net from 'node:net';
import {mkdtemp,rm,mkdir,writeFile,readdir} from 'node:fs/promises';
import {tmpdir,homedir} from 'node:os';
import path from 'node:path';
import {gzipSync} from 'node:zlib';
import {fileURLToPath,pathToFileURL} from 'node:url';

const root=path.dirname(path.dirname(path.dirname(fileURLToPath(import.meta.url))));
const out=path.resolve(process.env.QA_OUTPUT_DIR||path.join(root,'.local/coordination/frontend-pipeline-20261118/browser'));
await mkdir(out,{recursive:true});
let pw;
try{pw=await import(process.env.PLAYWRIGHT_MODULE||'playwright');}catch{
  for(const entry of await readdir(path.join(homedir(),'.npm/_npx')).catch(()=>[])){
    try{pw=await import(pathToFileURL(path.join(homedir(),'.npm/_npx',entry,'node_modules/playwright/index.mjs')).href);break;}catch{}
  }
}
assert.ok(pw,'An existing Playwright installation is required.');
const work=await mkdtemp(path.join(tmpdir(),'phone-lab-docs-'));
const listener=net.createServer();await new Promise(resolve=>listener.listen(0,'127.0.0.1',resolve));
const port=listener.address().port;await new Promise(resolve=>listener.close(resolve));
const origin='http://127.0.0.1:'+port;
const python=process.env.COMMERCE_PYTHON||'python3';
const child=spawn(python,[path.join(root,'commerce/qa/react_workbench_fixture.py')],
  {cwd:root,env:{...process.env,COMMERCE_STATE:work,COMMERCE_PORT:String(port),COMMERCE_QA_INTEL:'1'},stdio:['ignore','ignore','pipe']});
const stopped=new Promise(resolve=>child.once('close',resolve));let stderr='';child.stderr.on('data',chunk=>stderr+=chunk.toString());
const result={scope:'Synthetic isolated Chromium; documents fetched same-origin; no real model, store or message',completed:false,errors:[],external:[],documents:[],checks:[]};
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
  browser=await pw.chromium.launch({headless:true,executablePath:process.env.CHROME_PATH||'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
  const context=await browser.newContext({viewport:{width:1440,height:1000}});
  await context.route('**/*',route=>{const url=route.request().url();if(url.startsWith(origin+'/')||/^(data|blob|about):/.test(url))return route.continue();result.external.push(new URL(url).origin);return route.abort();});
  page=await context.newPage();page.on('pageerror',error=>result.errors.push(error.message));
  page.on('request',request=>{const url=request.url();if(url.includes('/workspace/document/'))result.documents.push(url.split('/').pop());});
  // 1. The served page carries no packed payload, only the executable artifact.
  await page.goto(origin+'/login?token=synthetic-workbench-preview');
  await page.goto(origin+'/workspace?tab=overview&demo=true');
  await page.getByRole('heading',{name:/今天的工作/}).waitFor();
  const compressed=await page.request.get(origin+'/workspace',{headers:{'Accept-Encoding':'gzip'}});
  assert.equal(compressed.headers()['content-encoding'],'gzip');
  assert.match(compressed.headers().vary,/Accept-Encoding/i);
  const wire=Number(compressed.headers()['content-length']);
  const served=await compressed.text();
  for(const id of ['legacy','product','intel-map','system-pages']){
    assert.match(served,new RegExp('<script id="commerce-embedded-'+id+'" type="application/octet-stream" data-commerce-fetch="1"></script>'),'block '+id+' is deferred');
  }
  assert.ok(!/type="application\/octet-stream">[A-Za-z0-9+/]{1000}/.test(served),'no packed base64 rides along');
  assert.ok(wire/1024<520,'served page '+Math.round(wire/1024)+' KiB gzip stays under 520 KiB');
  const identity=await page.request.get(origin+'/workspace',{headers:{'Accept-Encoding':'gzip;q=0, identity'}});
  assert.equal(identity.headers()['content-encoding'],undefined);
  assert.equal(await identity.text(),served);
  result.browserPayload={gzipBytes:wire,identityBytes:Number(identity.headers()['content-length'])};
  assert.deepEqual(result.documents,[],'the overview page needs no document');
  check('overview_ships_without_documents');

  // 2. A legacy page fetches exactly its own document and renders.
  await page.goto(origin+'/workspace?tab=orders&demo=true');
  await page.waitForFunction(()=>document.querySelector('iframe'),null,{timeout:30000});
  let legacyFrame;
  for(let i=0;i<100&&!legacyFrame;i++){legacyFrame=page.frames().find(frame=>frame!==page.mainFrame());if(!legacyFrame)await page.waitForTimeout(150);}
  assert.ok(legacyFrame,'legacy iframe mounted');
  await legacyFrame.locator('body').first().waitFor({timeout:30000});
  await legacyFrame.evaluate(()=>document.querySelector('script')!==null||document.body.children.length>0);
  assert.deepEqual(result.documents,['legacy'],'only the legacy document was fetched');
  check('legacy_page_fetches_its_document');

  // 3. Reloading costs one request per document, never a duplicate for the same load.
  await page.goto(origin+'/workspace?tab=products&demo=true');
  await page.waitForFunction(()=>document.querySelector('iframe'),null,{timeout:30000});
  await page.waitForTimeout(2500);
  assert.equal(result.documents.filter(entry=>entry==='legacy').length,2,'one fetch per document load: '+JSON.stringify(result.documents));
  check('one_fetch_per_document_load');

  // 4. The product workspace fetches the product document.
  await page.goto(origin+'/workspace?tab=workspace&demo=true');
  await page.waitForFunction(()=>document.querySelector('iframe'),null,{timeout:30000});
  await page.waitForTimeout(2500);
  assert.ok(result.documents.includes('product'),'product document fetched: '+JSON.stringify(result.documents));
  check('product_page_fetches_its_document');

  // 5. The intelligence page fetches the map only there, and still renders it.
  await page.goto(origin+'/workspace?tab=intelligence&demo=true');
  const intel=page.frameLocator('iframe[title="专业业务模块"]');
  await intel.locator('#intel-geo-earth[data-ready="true"]').waitFor({timeout:60000});
  assert.ok(result.documents.includes('intel-map'),'map document fetched: '+JSON.stringify(result.documents));
  const mapError=await intel.locator('#intel-geo-stage').getAttribute('data-error');
  assert.equal(mapError||'','','the ready globe has no renderer error');
  check('intelligence_fetches_the_map_and_renders_it');

  // 6. Only known identifiers are reachable, and only when signed in.
  for(const id of ['other','../../server.py','legacy2']){
    const response=await page.request.get(origin+'/workspace/document/'+encodeURIComponent(id));
    assert.ok([401,404].includes(response.status()),'unknown document '+id+' is refused: '+response.status());
  }
  const anonymous=await page.request.get(origin+'/workspace/document/legacy',{headers:{cookie:''}});
  assert.equal(anonymous.status(),401,'documents require the session like every other page');
  assert.equal((await page.request.get(origin+'/workspace/document/system-pages',{headers:{cookie:''}})).status(),401);
  check('only_known_documents_behind_the_session');
  // Expired document requests give the operator a way back into the workspace.
  await page.setViewportSize({width:390,height:844});
  await page.route('**/workspace/document/product',route=>route.fulfill({status:401,body:''}));
  await page.goto(origin+'/workspace?tab=workspace&demo=true');
  await page.getByRole('alert').filter({hasText:'本机登录已失效'}).waitFor();
  await page.unroute('**/workspace/document/product');
  const retry=page.getByRole('button',{name:'重新载入模块'});
  await retry.focus();
  await retry.press('Enter');
  await page.frameLocator('iframe[title="完整商品内容编辑"]').locator('body').waitFor();
  check('narrow_screen_session_expiry_and_keyboard_retry');

  const invoke=async(tool,args)=>{
    const response=await context.request.post(origin+'/v1/invoke',{data:{tool,arguments:args,client:'test'}});
    assert.ok(response.ok(),tool+' failed');
    return response.json();
  };
  const surface=await invoke('commerce_a2ui_create',{idempotency_key:'synthetic-document-budget-cost'});
  await page.goto(origin+'/workspace?tab=operations&demo=true&surface='+surface.surface_id);
  const cost=page.locator('.r-cost-page');
  await cost.getByText('显示与版本',{exact:true}).click();
  await cost.getByText(/动态表单 · 修订/).waitFor();
  const price=cost.locator('input[name="price"]');
  await price.fill('123');
  assert.equal(await price.inputValue(),'123');
  await cost.getByRole('button',{name:'使用标准表单',exact:true}).click();
  assert.equal(await price.inputValue(),'123');
  await cost.getByRole('button',{name:'使用动态表单',exact:true}).click();
  assert.equal(await price.inputValue(),'123');
  check('compiled_catalog_renders_and_switches_without_losing_input');

  const systemPath='**/workspace/document/system-pages';
  assert.ok(!result.documents.includes('system-pages'),'operating routes do not load the system pages');
  const noSystem=route=>route.fulfill({status:503,body:''});
  await page.route(systemPath,noSystem);
  const openSystem=async id=>{
    await page.locator('.r-search').click();
    await page.locator(`[data-finder-route="${id}"]`).press('Enter');
  };
  await openSystem('backup');
  await page.getByRole('alert').filter({hasText:'系统页面读取失败'}).waitFor();
  await page.unroute(systemPath,noSystem);
  await page.getByRole('button',{name:'重试加载',exact:true}).press('Enter');
  await page.getByRole('heading',{name:'备份与恢复',exact:true}).waitFor();
  assert.equal(result.documents.filter(id=>id==='system-pages').length,2);
  await openSystem('team-access');
  await page.getByRole('heading',{name:'团队与访问',exact:true}).waitFor();
  await page.getByRole('heading',{name:'本机负责人',exact:true}).waitFor();
  assert.equal(result.documents.filter(id=>id==='system-pages').length,2);
  check('system_pages_are_requested_only_on_first_visit_and_retry_transient_failure');

  await page.route(systemPath,route=>route.fulfill({contentType:'text/plain',body:gzipSync('window.unexpectedSystemCodeRan = true;').toString('base64')}));
  await page.goto(origin+'/workspace?tab=backup&demo=true');
  await page.getByRole('alert').filter({hasText:'工作台版本已变化'}).waitFor();
  assert.equal(await page.evaluate(()=>window.unexpectedSystemCodeRan),undefined);
  await page.unroute(systemPath);
  check('system_pages_refuse_a_module_with_the_wrong_build_digest');

  const host=await context.newPage();
  host.on('pageerror',error=>result.errors.push(error.message));
  const hostDocuments=[];
  host.on('request',request=>{if(request.url().includes('/workspace/document/'))hostDocuments.push(request.url());});
  await host.setViewportSize({width:390,height:900});
  await host.route(origin+'/inline-host',route=>route.fulfill({contentType:'text/html',
    body:'<style>body{margin:0}iframe{width:100%;height:890px;border:0}</style><iframe title="Inline workspace" sandbox="allow-scripts allow-forms allow-downloads"></iframe>'}));
  await host.exposeFunction('invokeInline',invoke);
  await host.goto(origin+'/inline-host');
  const inlineResponse=await context.request.get(origin+'/workspace/embedded');
  assert.ok(inlineResponse.ok());
  const inlineHTML=await inlineResponse.text();
  assert.ok(!inlineHTML.includes('data-commerce-fetch="1"'));
  assert.equal((await context.request.get(origin+'/workspace/embedded',{headers:{cookie:''}})).status(),401);
  await host.evaluate(html=>{
    const frame=document.querySelector('iframe'),nonce='synthetic-inline-workbench';
    const csp='<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data: blob:; media-src data: blob:; font-src data:; frame-src about: blob:; connect-src \'none\'; base-uri \'none\'; form-action \'none\'">';
    window.addEventListener('message',async event=>{
      const message=event.data;
      if(event.source!==frame.contentWindow||message?.nonce!==nonce||message?.type!=='commerce:call')return;
      try{
        const value=await window.invokeInline(message.tool,message.arguments);
        frame.contentWindow.postMessage({type:'commerce:result',nonce,id:message.id,result:value},'*');
      }catch{
        frame.contentWindow.postMessage({type:'commerce:result',nonce,id:message.id,error:'fixture_error'},'*');
      }
    });
    frame.srcdoc=html.replaceAll('__COMMERCE_BRIDGE_NONCE__',nonce).replace('<head>','<head>'+csp);
  },inlineHTML);
  const inline=host.frameLocator('iframe[title="Inline workspace"]');
  await inline.getByRole('heading',{name:/今天的工作/}).waitFor();
  await host.evaluate(()=>document.querySelector('iframe').contentWindow.postMessage({
    type:'commerce:host-navigate',nonce:'synthetic-inline-workbench',tab:'orders',
  },'*'));
  const inlineOrders=inline.frameLocator('iframe[title="专业业务模块"]');
  await inlineOrders.locator('.app[data-workspace-tab="orders"][data-view-ready="true"]').waitFor();
  assert.deepEqual(hostDocuments,[]);
  check('opaque_host_renders_compact_inline_orders_without_document_requests');
  await host.evaluate(()=>document.querySelector('iframe').contentWindow.postMessage({
    type:'commerce:host-navigate',nonce:'synthetic-inline-workbench',tab:'team-access',
  },'*'));
  await inline.getByRole('heading',{name:'团队与访问',exact:true}).waitFor();
  await inline.getByRole('heading',{name:'本机负责人',exact:true}).waitFor();
  assert.deepEqual(hostDocuments,[]);
  check('opaque_host_loads_the_same_system_module_without_network_access');
  await host.close();
  assert.deepEqual(result.errors,[]);assert.deepEqual(result.external,[]);
  result.completed=true;
}catch(error){result.failure=String(error?.stack||error).slice(0,800);
  result.pageText=await page?.evaluate(()=>document.querySelector('.r-main')?.textContent?.slice(0,400)).catch(()=>'');
  process.exitCode=1;}
finally{
  await browser?.close();child.kill();await stopped;await rm(work,{recursive:true,force:true});
  await writeFile(path.join(out,'embedded-documents.json'),JSON.stringify(result,null,2)+'\n');
  console.log(JSON.stringify({completed:result.completed,checks:result.checks.map(entry=>entry.name),documents:result.documents,errors:result.errors.slice(0,5),failure:result.failure?.slice(0,600),pageText:result.pageText?.slice(0,300)},null,1));
}
