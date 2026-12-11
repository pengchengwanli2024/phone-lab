// Real isolated product interface and HTTP ledgers; no external model or account.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { spawn } from 'node:child_process';
import { mkdtemp, readFile, readdir, mkdir, rm, writeFile } from 'node:fs/promises';
import { homedir, tmpdir } from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { fileURLToPath, pathToFileURL } from 'node:url';
const commerce=path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const readManifestHash=()=>readFile(path.join(commerce,'web/workbench.sources.json')).then(raw=>createHash('sha256').update(raw).digest('hex'));
const candidate=await readManifestHash();
let playwright;
try {playwright=await import(process.env.PLAYWRIGHT_MODULE||'playwright')} catch {
  for(const p of await readdir(path.join(homedir(),'.npm/_npx')).catch(()=>[])) {
    try {playwright=await import(pathToFileURL(path.join(homedir(),'.npm/_npx',p,'node_modules/playwright/index.mjs')).href);break} catch {}
  }
}
assert.ok(playwright,'Existing Playwright required');
const state=await mkdtemp(path.join(tmpdir(),'commerce-business-acceptance-'));
const listener=net.createServer();await new Promise(r=>listener.listen(0,'127.0.0.1',r));const port=listener.address().port;await new Promise(r=>listener.close(r));
const origin=`http://127.0.0.1:${port}`;
const server=spawn(process.env.COMMERCE_PYTHON||'python3',[path.join(commerce,'qa/fixture_product_workspace.py')],{env:{...process.env,COMMERCE_STATE:state,COMMERCE_PORT:String(port),COMMERCE_QA_DELIVERY:'1'},stdio:['ignore','ignore','pipe']});
let errors='';server.stderr.on('data',b=>{errors=(errors+b).slice(-4000)});
let browser;
try {
  let token;
  for(let i=0;i<100;i++) {try {token=await readFile(path.join(state,'auth.token'),'utf8');const r=await fetch(origin+'/v1/health',{headers:{authorization:'Bearer '+token}});if(r.ok)break}catch{}await new Promise(r=>setTimeout(r,100))}
  assert.ok(token,'Fixture did not start: '+errors);
  const {case_id:caseId}=JSON.parse(await readFile(path.join(state,'fixture.json'),'utf8'));
  const invoke=async(tool,args={})=>{const r=await fetch(origin+'/v1/invoke',{method:'POST',headers:{authorization:'Bearer '+token,'content-type':'application/json'},body:JSON.stringify({tool,arguments:args,client:'test'})});assert.equal(r.status,200,tool);return r.json()};
  browser=await playwright.chromium.launch({headless:true,executablePath:process.env.CHROME_PATH||'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
  const context=await browser.newContext({viewport:{width:1440,height:960}});
  const page=await context.newPage(),pageErrors=[],external=[];
  page.on('pageerror',e=>pageErrors.push(e.message));
  await context.route('**/*',r=>{if(r.request().url().startsWith(origin+'/')||/^(data|blob|about):/.test(r.request().url()))return r.continue();external.push(r.request().url());return r.abort()});
  await page.goto(origin+'/login?token='+encodeURIComponent(token));
  await page.goto(origin+'/product-workspace?case_id='+caseId);
  await page.locator('#pw-main[aria-busy="false"]').waitFor();
  await page.locator('[data-pw-tab="overview"]').click();
  await page.getByRole('button',{name:'管理报价',exact:true}).click();
  const dialog=page.getByRole('dialog');
  await dialog.getByRole('button',{name:'新增报价',exact:true}).click();
  const values={supplier:'Synthetic supplier UI',currency:'CNY',purchase_cost:'40',lead_time_days:'10',moq:'20',source_ref:'synthetic:ui-quote',valid_until:new Date(Date.now()+86400000).toISOString(),length_cm:'20',width_cm:'10',height_cm:'5',weight_kg:'0.4',units_per_pack:'1'};
  for(const [key,value] of Object.entries(values))await dialog.locator('#pw-quote-'+key).fill(value);
  await dialog.getByRole('button',{name:'保存报价',exact:true}).click();
  await dialog.getByRole('button',{name:'选用此报价',exact:true}).waitFor();
  let saved=await invoke('commerce_workspace_get',{case_id:caseId});
  assert.equal(saved.supply_quotes.items[0].revision,1);
  // Saving a quote does not silently replace the original supply handoff.
  assert.equal(saved.artifacts.supply.payload.purchase_cost,58);
  await dialog.getByRole('button',{name:'选用此报价',exact:true}).click();
  await dialog.getByText('已选用',{exact:true}).waitFor();
  saved=await invoke('commerce_workspace_get',{case_id:caseId});assert.equal(saved.artifacts.supply.payload.purchase_cost,40);
  await dialog.getByRole('button',{name:'编辑报价',exact:true}).click();
  await dialog.locator('#pw-quote-purchase_cost').fill('35');
  await dialog.getByRole('button',{name:'保存报价',exact:true}).click();
  await dialog.getByText('版本 2',{exact:true}).waitFor();
  saved=await invoke('commerce_workspace_get',{case_id:caseId});assert.equal(saved.supply_quotes.items[0].history.length,2);
  assert.notEqual(saved.stages.find(s=>s.id==='S3').status,'PASS');
  const secondFields={...saved.supply_quotes.items[0].fields,supplier:'Synthetic smaller MOQ',purchase_cost:36,moq:1,source_ref:'synthetic:small-moq'};
  await invoke('commerce_workspace_quote_save',{case_id:caseId,quote_id:'small-moq',payload:secondFields,expected_revision:0,expected_source_sha256:saved.source_sha256,idempotency_key:'small-moq-comparison'});
  const partialSource=await invoke('commerce_workspace_get',{case_id:caseId});
  const partialFields={supplier:'Synthetic partial public',currency:'CNY',purchase_cost:10,lead_time_days:2,moq:1,source_ref:'synthetic:partial-public',packaging:{units_per_pack:5}};
  await invoke('commerce_workspace_quote_save',{case_id:caseId,quote_id:'partial-public',payload:partialFields,expected_revision:0,expected_source_sha256:partialSource.source_sha256,idempotency_key:'partial-public-comparison'});
  await dialog.locator('[data-pw-action="dialog-close"]').click();
  await page.reload();await page.locator('#pw-main[aria-busy="false"]').waitFor();
  await page.getByRole('button',{name:'管理报价',exact:true}).click();
  await dialog.locator('#pw-quote-quantity').fill('13');
  const beforeCompare=await invoke('commerce_workspace_get',{case_id:caseId});
  await dialog.getByRole('button',{name:'比较当前报价',exact:true}).click();
  const comparison=dialog.locator('[aria-label="报价比较结果"]');await comparison.waitFor();
  assert.match(await comparison.innerText(),/468\.00 CNY/);
  assert.match(await comparison.innerText(),/700\.00 CNY/);
  const provisionalRow=comparison.locator('tr').filter({hasText:'Synthetic partial public'});
  assert.match(await provisionalRow.innerText(),/150\.00 CNY/);
  assert.match(await provisionalRow.innerText(),/超出需求 2 件 · 3 包装/);
  assert.match(await provisionalRow.innerText(),/临时货款/);
  assert.equal(await provisionalRow.getByRole('button',{name:'选用此报价',exact:true}).count(),0);
  assert.match(await comparison.innerText(),/1 项临时货款/);
  assert.equal((await invoke('commerce_workspace_get',{case_id:caseId})).artifacts.supply.sha256,beforeCompare.artifacts.supply.sha256,'comparing never selects a supplier');
  await dialog.locator('#pw-quote-quantity').fill('14');assert.equal(await comparison.count(),0,'edited quantity withdraws old totals and selection actions');
  await dialog.locator('#pw-quote-quantity').fill('13');
  await dialog.locator('#pw-quote-quantity').press('Enter');await comparison.waitFor();
  const versionBeforeChange=await invoke('commerce_workspace_get',{case_id:caseId}),changed=versionBeforeChange.supply_quotes.items.find(q=>q.quote_id==='small-moq');
  await invoke('commerce_workspace_quote_save',{case_id:caseId,quote_id:'small-moq',payload:{...changed.fields,purchase_cost:37},expected_revision:changed.revision,expected_source_sha256:versionBeforeChange.source_sha256,idempotency_key:'change-after-comparison'});
  await comparison.locator('tr').filter({hasText:'Synthetic smaller MOQ'}).getByRole('button',{name:'选用此报价',exact:true}).click();
  await dialog.getByRole('button',{name:'确认选用并记录依据',exact:true}).click();
  await dialog.getByText('资料已更新，输入已保留。请核对后重新保存。',{exact:true}).waitFor();
  assert.equal(await dialog.locator('#pw-quote-quantity').inputValue(),'13');assert.equal(await comparison.count(),0);
  assert.equal((await invoke('commerce_workspace_get',{case_id:caseId})).artifacts.supply.sha256,beforeCompare.artifacts.supply.sha256,'stale comparison cannot select a changed quote');
  await dialog.getByRole('button',{name:'比较当前报价',exact:true}).click();await comparison.waitFor();
  assert.match(await comparison.innerText(),/481\.00 CNY/);
  // Hold a real read response, close the dialog, then allow the late response.
  let releaseRead,readReached;
  const released=new Promise(resolve=>{releaseRead=resolve}),reached=new Promise(resolve=>{readReached=resolve});
  await page.route('**/v1/invoke',async route=>{
    if(route.request().postDataJSON()?.tool!=='commerce_workspace_quote_compare')return route.continue();
    const response=await route.fetch();readReached();await released;return route.fulfill({response});
  });
  const delayed=page.waitForResponse(response=>response.url().endsWith('/v1/invoke')&&response.request().postDataJSON()?.tool==='commerce_workspace_quote_compare');
  await dialog.getByRole('button',{name:'比较当前报价',exact:true}).click();await reached;
  await dialog.locator('[data-pw-action="dialog-close"]').click();releaseRead();await delayed;
  await page.locator('#pw-main[aria-busy="false"]').waitFor();assert.equal(await dialog.count(),0,'late comparison cannot reopen a closed dialog');
  assert.equal(await page.evaluate(()=>document.activeElement?.dataset.pwAction),'quotes','closing and late results retain the original trigger focus');
  assert.equal(await page.evaluate(()=>document.activeElement?.textContent.trim()),'管理报价','focus returns to the exact product trigger instead of an assistant shortcut');
  await page.unroute('**/v1/invoke');
  await page.getByRole('button',{name:'管理报价',exact:true}).click();
  assert.equal(await dialog.locator('#pw-quote-quantity').inputValue(),'13');
  assert.equal(await comparison.count(),0,'reopening requires a fresh comparison');
  await dialog.getByRole('button',{name:'比较当前报价',exact:true}).click();await comparison.waitFor();
  if(process.env.QA_OUTPUT_DIR) {
    await mkdir(process.env.QA_OUTPUT_DIR,{recursive:true});
    for(const width of [1440,390]) {await page.setViewportSize({width,height:960});for(const theme of ['light','dark']) {
      await page.evaluate(theme=>window.CommerceUI.applyTheme(theme),theme);
      const box=await dialog.boundingBox();assert.ok(box.x>=0&&box.x+box.width<=width+1);
      const moneyCell=await comparison.locator('td:nth-child(5)').first().boundingBox();assert.ok(moneyCell.width>=120,'money columns must remain readable');
      if(width===390){const table=comparison.locator('.ui-table').first();const tableState=await table.evaluate(el=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve({overflow:el.scrollWidth>el.clientWidth+1,tabindex:el.getAttribute('tabindex')})))));if(tableState.overflow)assert.equal(tableState.tabindex,'0');else assert.ok(await comparison.locator('td:nth-child(5)').first().isVisible(),'compact money cells remain readable without horizontal scrolling')}
      await page.screenshot({path:path.join(process.env.QA_OUTPUT_DIR,`supply-${width}-${theme}.png`),animations:'disabled'});
    }}
  }
  await page.setViewportSize({width:1440,height:960});
  await comparison.locator('tbody tr').filter({hasText:'Synthetic supplier UI'}).getByRole('button',{name:'选用此报价',exact:true}).click();
  await dialog.getByRole('button',{name:'确认选用并记录依据',exact:true}).click();
  await dialog.getByText('已选用',{exact:true}).waitFor();
  saved=await invoke('commerce_workspace_get',{case_id:caseId});
  assert.equal(saved.supply_decision.quantity,13);
  assert.equal(saved.supply_decision.order_units,20);
  assert.equal(saved.supply_decision.goods_subtotal,'700.00');
  assert.equal(saved.supply_decision.items.length,3);
  const costPage=await page.context().newPage();
  try {
    await costPage.goto(origin+'/workspace?tab=operations&demo=true&case_id='+caseId);
    const basis=costPage.locator('summary').filter({hasText:'选用时的报价依据'});
    await basis.waitFor();assert.match(await basis.innerText(),/700.00 CNY/);
    await basis.focus();await basis.press('Enter');
    await costPage.getByText(/需求 13 件，按起订量与整包装需订 20 件/).waitFor();
  } finally {await costPage.close();}
  const costInput={currency:'CNY',price:239,purchase_cost:35,domestic_shipping:5,packaging:3,fulfillment_cost:12,electronic_fee:0,commission_rate:.1,payment_rate:.02,return_rate:.03,ad_rate:.05};
  const costSaved=await invoke('commerce_workspace_save',{case_id:caseId,form:'cost',payload:{input:costInput},expected_revision:saved.forms.cost.revision,expected_source_sha256:saved.source_sha256});
  await invoke('commerce_workspace_calculate',{case_id:caseId,expected_revision:costSaved.revision,expected_source_sha256:saved.source_sha256});
  await dialog.locator('[data-pw-action="dialog-close"]').click();
  await page.reload();
  await page.locator('#pw-main[aria-busy="false"]').waitFor();
  await page.locator('[data-pw-tab="content"]').click();
  await page.locator('#pw-content-source').selectOption(saved.content_sources[0].id);
  await page.locator('[data-pw-action="fill-content"]').click();
  await page.locator('[data-pw-action="preview-content"]').click();
  await page.getByRole('button',{name:'交付审阅清单',exact:true}).click({timeout:5000});
  await dialog.locator('#pw-delivery-facts-status').selectOption('confirmed');
  await dialog.locator('#pw-delivery-facts-source').fill('synthetic:review-facts');
  assert.equal(await dialog.getByRole('button',{name:'确认本地交付审阅',exact:true}).isEnabled(),false);
  await dialog.getByRole('button',{name:'保存待核清单',exact:true}).click();
  await dialog.getByText('待核清单已保存',{exact:true}).waitFor();
  const delivery=await invoke('commerce_workspace_delivery_get',{case_id:caseId});
  assert.equal(delivery.checks.facts.status,'confirmed');assert.equal(delivery.status,'needs_inputs');
  assert.equal(delivery.checks.media_rights.status,'pending');
  for(const key of ['translation','media_rights','platform_rules']) {
    await dialog.locator('#pw-delivery-'+key+'-status').selectOption('confirmed');
    await dialog.locator('#pw-delivery-'+key+'-source').fill('synthetic:review-'+key);
  }
  assert.equal(await dialog.getByRole('button',{name:'确认本地交付审阅',exact:true}).isEnabled(),true);
  const lostWrites=[];
  const dropCommittedResponse=async route=>{
    const body=route.request().postDataJSON();
    if(body.tool!=='commerce_workspace_delivery_record')return route.fallback();
    lostWrites.push(body.arguments);
    const response=await route.fetch();assert.equal(response.status(),200);
    await route.abort('failed');
  };
  await page.route('**/v1/invoke',dropCommittedResponse);
  await dialog.getByRole('button',{name:'确认本地交付审阅',exact:true}).click();
  await dialog.getByText('保存结果未知，请查询原保存回执。',{exact:true}).waitFor();
  assert.equal(await dialog.locator('#pw-delivery-facts-source').isDisabled(),true);
  assert.equal(await page.evaluate(()=>document.activeElement?.dataset.pwAction),'delivery-lookup');
  await page.evaluate(id=>sessionStorage.removeItem('commerce-delivery-review:'+id),caseId);
  page.once('dialog',prompt=>prompt.accept());
  await page.reload();
  await page.locator('#pw-main[aria-busy="false"]').waitFor();
  await page.locator('[data-pw-tab="review"]').click();
  await page.getByRole('button',{name:'交付审阅清单',exact:true}).click();
  assert.equal(await dialog.locator('#pw-delivery-facts-source').inputValue(),'synthetic:review-facts');
  await dialog.getByRole('button',{name:'查询原保存回执',exact:true}).click();
  await dialog.getByText('已核对原保存回执。',{exact:true}).waitFor();
  assert.equal(lostWrites.length,1);
  assert.equal((await invoke('commerce_workspace_delivery_get',{case_id:caseId,include_pending:true})).pending_request,null);
  await page.unroute('**/v1/invoke',dropCommittedResponse);
  const completeDelivery=await invoke('commerce_workspace_delivery_get',{case_id:caseId});
  assert.equal(completeDelivery.status,'local_review_recorded');
  const manifest=await invoke('commerce_workspace_delivery_export',{case_id:caseId,expected_package_sha256:completeDelivery.package_sha256});
  assert.equal(JSON.parse(manifest.content).platform_submission,'not_performed');
  const archiveArgs={case_id:caseId,expected_package_sha256:completeDelivery.package_sha256,review_id:completeDelivery.latest.id,expected_review_sha256:completeDelivery.latest.sha256};
  const originalArchive=await invoke('commerce_workspace_delivery_export',archiveArgs);
  const listingTarget={case_id:caseId,platform:'ozon',store_ref:'ozon-live',market:'RU'};
  const originalListing=await invoke('commerce_listing_get',listingTarget);
  await invoke('commerce_listing_save',{...listingTarget,payload:{...originalListing.payload,fields:{...originalListing.payload.fields,image_refs:[]}},
    expected_revision:originalListing.revision,expected_source_sha256:originalListing.source_sha256});
  const listingPage=await context.newPage();
  listingPage.on('pageerror',error=>pageErrors.push(error.message));
  let repeatedDelivery;
  try{
    await listingPage.goto(origin+'/workspace?host=harness&tab=listing&demo=true&case_id='+caseId+'&listing_platform=ozon&listing_store=ozon-live&listing_market=RU');
    await listingPage.getByRole('button',{name:'申请与回执',exact:true}).click();
    const release=listingPage.locator('#listing-release');
    await release.getByRole('textbox',{name:'申请说明',exact:true}).fill('Synthetic same-package delivery reference');
    await release.getByRole('checkbox',{name:'确认只建立当前保存版本的本地申请，不提交平台',exact:true}).check();
    await release.getByRole('button',{name:'建立本地发布申请',exact:true}).click();
    await release.getByText('已记录本地申请，未向平台提交。',{exact:true}).waitFor();
    const first=(await invoke('commerce_listing_release_get',listingTarget)).request;
    assert.equal(first.frozen.delivery_review_reference.review_id,archiveArgs.review_id);
    assert.equal(first.frozen.delivery_review_reference.receipt_id,completeDelivery.latest.payload.receipt_id);
    const repeated=await invoke('commerce_workspace_delivery_record',{case_id:caseId,
      expected_package_sha256:completeDelivery.package_sha256,expected_source_sha256:completeDelivery.source_sha256,
      expected_review_sha256:completeDelivery.latest.sha256,decision:'reviewed',confirmed:true,idempotency_key:'same-content-new-delivery-receipt',
      checks:{...completeDelivery.checks,facts:{...completeDelivery.checks.facts,source_ref:'synthetic:same-package-recheck'}}});
    repeatedDelivery=await invoke('commerce_workspace_delivery_get',{case_id:caseId});
    assert.equal(repeatedDelivery.latest.id,repeated.id);
    assert.equal(repeatedDelivery.status,completeDelivery.status);
    assert.equal(repeatedDelivery.package_sha256,completeDelivery.package_sha256);
    await release.getByRole('button',{name:'刷新申请记录',exact:true}).click();
    await release.getByText('原方案已变化',{exact:true}).waitFor();
    await listingPage.setViewportSize({width:390,height:960});
    await listingPage.getByLabel('界面主题',{exact:true}).selectOption('dark');
    await listingPage.waitForFunction(()=>document.documentElement.dataset.resolvedTheme==='dark');
    await release.getByText('交付审阅快照',{exact:true}).press('Enter');
    const downloadOriginal=release.getByRole('button',{name:'下载原交付审阅包',exact:true});
    const readyDownload=downloadOriginal.and(release.locator('button[aria-disabled="false"]'));
    await readyDownload.waitFor();
    const [releaseDownload]=await Promise.all([
      listingPage.waitForEvent('download',{timeout:12000}).catch(async error=>{
        const messages=await release.getByRole('alert').allTextContents();
        throw Error('Frozen delivery download did not complete: '+(messages.join(' ')||error.message));
      }),readyDownload.press('Enter'),
    ]);
    assert.equal(await readFile(await releaseDownload.path(),'utf8'),originalArchive.content);
    assert.equal(await downloadOriginal.evaluate(element=>document.activeElement===element),true);
    assert.ok(await listingPage.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
    if(process.env.QA_OUTPUT_DIR)await release.locator('details[open]').filter({hasText:'交付审阅快照'}).screenshot({path:path.join(process.env.QA_OUTPUT_DIR,'delivery-reference-390-dark.png')});
  }finally{await listingPage.close();}
  if(process.env.QA_OUTPUT_DIR)for(const width of [1440,390]) {await page.setViewportSize({width,height:960});for(const theme of ['light','dark']) {
    await page.evaluate(theme=>window.CommerceUI.applyTheme(theme),theme);
    const box=await dialog.boundingBox();assert.ok(box.x>=0&&box.x+box.width<=width+1);
    await page.screenshot({path:path.join(process.env.QA_OUTPUT_DIR,`delivery-${width}-${theme}.png`),animations:'disabled'});
  }}
  const beforeDraft=await invoke('commerce_workspace_get',{case_id:caseId});
  const draftCosts={...beforeDraft.forms.cost.payload.input,commission_rate:.15};
  const updatedDraft=await invoke('commerce_workspace_save',{case_id:caseId,form:'cost',
    payload:{input:draftCosts},expected_revision:beforeDraft.forms.cost.revision,
    expected_source_sha256:beforeDraft.source_sha256});
  const afterDraft=await invoke('commerce_workspace_get',{case_id:caseId});
  assert.equal(afterDraft.calculation.price,beforeDraft.calculation.price);
  assert.equal(afterDraft.cost_handoff_current,false);
  assert.equal(afterDraft.delivery_review.status,'stale');
  assert.equal(afterDraft.delivery_review.latest.id,repeatedDelivery.latest.id);
  const reopenDelivery=async()=>{
    await page.reload();
    await page.locator('#pw-main[aria-busy="false"]').waitFor();
    await page.locator('[data-pw-tab="review"]').click();
    await page.getByRole('button',{name:'交付审阅清单',exact:true}).click();
  };
  await reopenDelivery();
  assert.equal(await dialog.getByRole('button',{name:'确认本地交付审阅',exact:true}).isEnabled(),false);
  await invoke('commerce_workspace_calculate',{case_id:caseId,expected_revision:updatedDraft.revision,
    expected_source_sha256:beforeDraft.source_sha256});
  const recalculatedDelivery=await invoke('commerce_workspace_get',{case_id:caseId});
  assert.equal(recalculatedDelivery.cost_handoff_current,true);
  assert.equal(recalculatedDelivery.delivery_review.status,'stale');
  await reopenDelivery();
  for(const key of ['facts','translation','media_rights','platform_rules']) {
    await dialog.locator('#pw-delivery-'+key+'-status').selectOption('confirmed');
    await dialog.locator('#pw-delivery-'+key+'-source').fill('synthetic:recheck-'+key);
  }
  const retryWrites=[];
  const dropBeforeSave=async route=>{
    const body=route.request().postDataJSON();
    if(body.tool!=='commerce_workspace_delivery_record')return route.fallback();
    retryWrites.push(body.arguments);
    return retryWrites.length===1?route.abort('failed'):route.fallback();
  };
  await page.route('**/v1/invoke',dropBeforeSave);
  await dialog.getByRole('button',{name:'确认本地交付审阅',exact:true}).click();
  await dialog.getByText('保存结果未知，请查询原保存回执。',{exact:true}).waitFor();
  await dialog.getByRole('button',{name:'查询原保存回执',exact:true}).click();
  await dialog.getByText('暂未查到原回执。可以明确重试原保存。',{exact:true}).waitFor();
  assert.equal(retryWrites.length,1);
  await dialog.getByRole('button',{name:'重试原保存',exact:true}).click();
  await dialog.getByText('本地交付审阅已记录',{exact:true}).waitFor();
  assert.deepEqual(retryWrites,[retryWrites[0],retryWrites[0]]);
  await page.unroute('**/v1/invoke',dropBeforeSave);
  const beforeChange=await invoke('commerce_workspace_get',{case_id:caseId}),quote=beforeChange.supply_quotes.items[0];
  await invoke('commerce_workspace_quote_save',{case_id:caseId,quote_id:quote.quote_id,payload:{...quote.fields,purchase_cost:34},expected_revision:quote.revision,expected_source_sha256:beforeChange.source_sha256,idempotency_key:'changed-after-delivery'});
  await dialog.locator('#pw-delivery-facts-source').fill('synthetic:keep-my-input');
  await dialog.getByRole('button',{name:'保存待核清单',exact:true}).click();
  await dialog.getByText('资料已更新，输入已保留。请核对后重新保存。',{exact:true}).waitFor();
  assert.equal(await dialog.locator('#pw-delivery-facts-source').inputValue(),'synthetic:keep-my-input');
  assert.equal(await dialog.getByRole('button',{name:'确认本地交付审阅',exact:true}).isEnabled(),false);
  await dialog.getByRole('button',{name:'读取当前版本并重新核对',exact:true}).click();
  await dialog.getByText('已读取当前版本，文字已保留，请重新核对。',{exact:true}).waitFor();
  assert.equal(await dialog.locator('#pw-delivery-facts-status').inputValue(),'pending');
  assert.equal(await dialog.locator('#pw-delivery-facts-source').inputValue(),'synthetic:keep-my-input');
  await page.keyboard.press('Escape');
  const historyButton=page.getByRole('button',{name:'历史交付清单',exact:true});
  await historyButton.focus();await page.keyboard.press('Enter');
  await dialog.getByRole('heading',{name:'历史交付清单',exact:true}).waitFor();
  const originalDownload=dialog.locator('[data-review-id="'+archiveArgs.review_id+'"]');
  await originalDownload.waitFor();
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:960});
    const box=await dialog.boundingBox();assert.ok(box&&box.x>=0&&box.x+box.width<=width+1);
  }
  const archiveDownload=page.waitForEvent('download');
  await originalDownload.focus();await page.keyboard.press('Enter');
  const archivedBytes=await readFile(await(await archiveDownload).path(),'utf8');
  assert.equal(archivedBytes,originalArchive.content);
  assert.equal(createHash('sha256').update(archivedBytes).digest('hex'),originalArchive.sha256);
  const archivedBody=JSON.parse(archivedBytes);
  assert.equal(archivedBody.review.checks.media_rights.source_ref,'synthetic:review-media_rights');
  assert.equal(archivedBody.review.checks.platform_rules.source_ref,'synthetic:review-platform_rules');
  assert.ok(archivedBody.research.sha256&&archivedBody.images.sha256&&archivedBody.economics.sha256);
  const stdio=await new Promise((resolve,reject)=>{
    const proc=spawn(process.env.COMMERCE_PYTHON||'python3',[path.join(commerce,'mcp_server.py'),'codex'],{
      env:{...process.env,COMMERCE_STATE:state,COMMERCE_PORT:String(port)},stdio:['pipe','pipe','pipe'],timeout:20_000,
    });
    let output='',stderr='';proc.stdout.on('data',s=>output+=s);proc.stderr.on('data',s=>stderr+=s);
    proc.on('error',reject);proc.on('close',code=>code?reject(Error(stderr||'MCP delivery archive failed')):resolve(output.trim().split('\n').map(JSON.parse)));
    const commands=[[1,'initialize',{protocolVersion:'2025-11-25'}],[2,'tools/list',{}],[3,'tools/call',{name:'commerce_workspace_delivery_export',arguments:archiveArgs}],[4,'tools/call',{name:'commerce_workspace_delivery_operation_get',arguments:{case_id:caseId,idempotency_key:lostWrites[0].idempotency_key}}]];
    proc.stdin.end(commands.map(([id,method,params])=>JSON.stringify({jsonrpc:'2.0',id,method,params})).join('\n')+'\n');
  });
  assert.equal(stdio[1].result.tools.find(t=>t.name==='commerce_workspace_delivery_export').annotations.readOnlyHint,true);
  assert.equal(stdio[2].result.structuredContent.content,archivedBytes);
  assert.equal(stdio[1].result.tools.find(t=>t.name==='commerce_workspace_delivery_operation_get').annotations.readOnlyHint,true);
  assert.equal(stdio[3].result.structuredContent.id,archiveArgs.review_id);
  await page.keyboard.press('Escape');
  assert.equal(await historyButton.evaluate(el=>document.activeElement===el),true);
  await page.setViewportSize({width:1440,height:960});
  await page.goto(origin+'/product-workspace?case_id='+caseId+'&tab=overview');
  await page.locator('#pw-main[aria-busy="false"]').waitFor();
  await page.getByRole('button',{name:'管理报价',exact:true}).click();
  const tierCard = dialog.locator('section').filter({has:page.getByRole('heading',{name:'Synthetic supplier UI',exact:true})});
  await tierCard.getByRole('button',{name:'编辑报价',exact:true}).click();
  await page.setViewportSize({width:390,height:844});
  await page.evaluate(()=>window.CommerceUI.applyTheme('dark'));
  await dialog.locator('#pw-quote-units_per_pack').fill('6');
  const tierInput = dialog.locator('#pw-quote-tiers');
  const inputBox = await tierInput.boundingBox();
  assert.ok(inputBox.height>=44 && inputBox.x>=0 && inputBox.x+inputBox.width<=391);
  await tierInput.fill('24:32,24:30');
  await dialog.getByRole('button',{name:'保存报价',exact:true}).click();
  await dialog.getByText(/阶梯价按件数递增填写/).waitFor();
  assert.equal(await tierInput.inputValue(),'24:32,24:30');
  await tierInput.fill('24:32,48:30');
  if(process.env.QA_OUTPUT_DIR)await page.screenshot({path:path.join(process.env.QA_OUTPUT_DIR,'supply-tiers-390-dark.png')});
  await dialog.getByRole('button',{name:'保存报价',exact:true}).click();
  await tierCard.getByRole('button',{name:'按数量比价后选用',exact:true}).waitFor();
  const tierRow = comparison.locator('tr').filter({hasText:'Synthetic supplier UI'});
  for (const [quantity, orderUnits, unitPrice, total] of [[19,24,32,'768.00'],[45,48,30,'1440.00']]) {
    await dialog.locator('#pw-quote-quantity').fill(String(quantity));
    await dialog.getByRole('button',{name:'比较当前报价',exact:true}).click();
    await tierRow.getByText(`${orderUnits} 件起`,{exact:true}).waitFor();
    assert.match(await tierRow.innerText(), new RegExp(`${total} CNY`));
    await tierRow.getByRole('button',{name:'选用此报价',exact:true}).click();
    await dialog.getByRole('button',{name:'确认选用并记录依据',exact:true}).click();
    await tierCard.getByText('已选用',{exact:true}).waitFor();
    const chosen = await invoke('commerce_workspace_get',{case_id:caseId});
    assert.equal(chosen.artifacts.supply.payload.purchase_cost, unitPrice);
    assert.equal(chosen.supply_decision.order_units, orderUnits);
    assert.equal(chosen.supply_decision.price_tier_min_units, orderUnits);
  }
  await page.setViewportSize({width:1440,height:960});
  await page.keyboard.press('Escape');
  await page.goto(origin+'/workspace?tab=workspace&demo=true&case_id='+caseId);
  const frame=page.locator('iframe[title="完整商品内容编辑"]');
  const product=page.frameLocator('iframe[title="完整商品内容编辑"]');
  await product.locator('#pw-main[aria-busy="false"]').waitFor();
  await product.locator('[data-pw-tab="review"]').click();
  await product.getByRole('button',{name:'交付审阅清单',exact:true}).click();
  const embeddedDialog=product.getByRole('dialog');
  await embeddedDialog.locator('#pw-delivery-facts-source').fill('synthetic:embedded-unconfirmed-delivery');
  const originalFrame=await frame.getAttribute('srcdoc'),writeCount=lostWrites.length;
  await page.route('**/v1/invoke',dropCommittedResponse);
  await embeddedDialog.getByRole('button',{name:'保存待核清单',exact:true}).click();
  await embeddedDialog.getByText('保存结果未知，请查询原保存回执。',{exact:true}).waitFor();
  await page.getByRole('button',{name:'设置',exact:true}).click();
  const settings=page.getByRole('dialog',{name:'设置',exact:true});
  await settings.locator('#settings-examples').click();
  await settings.getByRole('button',{name:'切换数据范围',exact:true}).click();
  const guard=page.getByRole('dialog',{name:'交付审阅尚未确认',exact:true});
  await guard.waitFor();
  assert.equal(await guard.getByRole('button',{name:'放弃修改并继续',exact:true}).count(),0);
  await guard.getByRole('button',{name:'返回当前编辑',exact:true}).click();
  assert.equal(await frame.getAttribute('srcdoc'),originalFrame);
  assert.equal(new URL(page.url()).searchParams.get('demo'),'true');
  assert.equal(await embeddedDialog.locator('#pw-delivery-facts-source').inputValue(),'synthetic:embedded-unconfirmed-delivery');
  assert.equal(lostWrites.length,writeCount+1);
  const original=lostWrites.at(-1);
  assert.deepEqual((await invoke('commerce_workspace_delivery_get',{case_id:caseId,include_pending:true})).pending_request,original);
  await page.close();
  const restartedContext=await browser.newContext({viewport:{width:1440,height:960}});
  await restartedContext.route('**/*',route=>{
    const url=route.request().url();
    if(url.startsWith(origin+'/')||/^(data|blob|about):/.test(url))return route.continue();
    external.push(url);return route.abort();
  });
  const restarted=await restartedContext.newPage();
  let restartWrites=0;
  restarted.on('pageerror',e=>pageErrors.push(e.message));
  restarted.on('request',r=>{if(r.postDataJSON()?.tool==='commerce_workspace_delivery_record')restartWrites++});
  await restarted.goto(origin+'/login?token='+encodeURIComponent(token));
  await restarted.goto(origin+'/workspace?tab=workspace&demo=true&case_id='+caseId);
  const recoveredProduct=restarted.frameLocator('iframe[title="完整商品内容编辑"]');
  await recoveredProduct.locator('#pw-main[aria-busy="false"]').waitFor();
  await recoveredProduct.locator('[data-pw-tab="review"]').click();
  await recoveredProduct.getByRole('button',{name:'交付审阅清单',exact:true}).click();
  const recoveredDialog=recoveredProduct.getByRole('dialog');
  await recoveredDialog.getByText(original.idempotency_key,{exact:true}).waitFor();
  assert.equal(await recoveredDialog.locator('#pw-delivery-facts-source').inputValue(),'synthetic:embedded-unconfirmed-delivery');
  await recoveredDialog.getByRole('button',{name:'查询原保存回执',exact:true}).click();
  await recoveredDialog.getByText('已核对原保存回执。',{exact:true}).waitFor();
  assert.equal(restartWrites,0);
  assert.equal((await invoke('commerce_workspace_delivery_get',{case_id:caseId,include_pending:true})).pending_request,null);
  await restartedContext.close();
  assert.deepEqual(pageErrors,[]);assert.deepEqual(external,[]);
  const sourceStable=await readManifestHash()===candidate;assert.equal(sourceStable,true,'Source candidate changed during UI acceptance');
  const checkNames=['quotation_save_and_select','immutable_quote_versions','quantity_and_moq_comparison','edited_quantity_withdraws_results','stale_quote_cannot_select','late_reads_keep_dialog_closed_and_focus','readable_comparison_widths','selected_revision_invalidates_gate','delivery_checklist_blocks_incomplete_review','private_delivery_manifest','historical_delivery_archive_matches_browser_and_mcp','delivery_recovers_original_receipt_or_retries_exact_request','delivery_host_keeps_unconfirmed_review_in_original_frame','delivery_restores_original_intent_in_fresh_context','draft_cost_requires_handoff_and_new_delivery_review','viewport_1440_390_light_dark','tier_price_uses_order_units_and_reselects_same_version','listing_request_freezes_delivery_receipt_and_reopens_archive'];
  const result={schema:'business-completion-browser-v1',status:'passed',completed:true,sourceStable,sourceSha256:candidate,readOnly:true,externalExecutionAllowed:false,platformWrites:false,messagesSent:false,checks:checkNames.map(name=>({name,passed:true})),errors:pageErrors,external};
  if(process.env.QA_OUTPUT_DIR){await mkdir(process.env.QA_OUTPUT_DIR,{recursive:true});await writeFile(path.join(process.env.QA_OUTPUT_DIR,'business-completion-browser.json'),JSON.stringify(result,null,2)+'\n');}
  console.log(JSON.stringify(result));
} finally {
  await browser?.close();
  const exited=new Promise(resolve=>server.once('exit',resolve));server.kill('SIGTERM');await exited;
  await rm(state,{recursive:true,force:true});
}
