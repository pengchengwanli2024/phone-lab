import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import path from 'node:path';
export async function listingReleaseChecks({page,origin,caseId,output,invoke,checks}){
  const previous=page.url(),target={case_id:caseId,platform:'ozon',store_ref:'ozon-live',market:'RU'};
  const tasks=(await invoke('commerce_task_list')).tasks;
  const plan=await invoke('commerce_listing_get',target);
  const fields={
    ...plan.payload.fields,
    sku:'SYN-SKU',title:'合成验收商品 · Ozon 申请',price:'239.00',currency:'CNY',quantity:1,
    description:'合成产品说明：供界面测试核对的产品描述。',
    image_refs:['https://example.com/review-main.png','https://example.com/review-detail.png'],
  };
  await invoke('commerce_listing_save',{...target,payload:{...plan.payload,fields},expected_revision:plan.revision,expected_source_sha256:plan.source_sha256});
  let failImage=true,unattachedId;
  const imageFailure=async route=>{
    const body=route.request().postData(),call=body&&JSON.parse(body);
    if(failImage&&unattachedId&&call?.tool==='commerce_listing_release_image'&&
      call.arguments.index===1&&call.arguments.request_id!==unattachedId){
      failImage=false;
      return route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:'catalog_image_unavailable'})});
    }
    return route.fallback();
  };
  await page.route('**/v1/invoke',imageFailure);
  await page.goto(origin+'/workspace?host=harness&tab=listing&demo=true&case_id='+caseId+'&listing_platform=ozon&listing_store=ozon-live&listing_market=RU');
  const panel=page.locator('#listing-release');
  await page.getByRole('button',{name:'申请与回执',exact:true}).click();
  await page.waitForFunction(()=>document.activeElement?.id==='listing-release');
  await panel.getByRole('textbox',{name:'申请说明',exact:true}).fill('Synthetic local request without trial attachment');
  await panel.getByRole('region',{name:'可附试销决定',exact:true}).getByText(/暂缓/).waitFor();
  await panel.getByRole('checkbox',{name:'确认只建立当前保存版本的本地申请，不提交平台',exact:true}).check();
  await panel.getByRole('button',{name:'建立本地发布申请',exact:true}).click();
  await panel.getByText('此申请未附试销决定。请核对当前评审并在新申请中附上决定单。',{exact:true}).waitFor();
  const unattached=(await invoke('commerce_listing_release_get',target)).request;
  unattachedId=unattached.id;
  assert.equal(unattached.status,'blocked');
  assert.ok(unattached.missing.includes('trial_handoff_attachment'));
  assert.equal(unattached.trial_handoff_required,true);
  await panel.getByText('建立新版本申请',{exact:true}).click();
  await panel.getByRole('textbox',{name:'申请说明',exact:true}).fill('Synthetic frozen publication application');
  await panel.getByRole('checkbox',{name:'随申请保留此试销决定',exact:true}).check();
  await panel.getByRole('checkbox',{name:'确认只建立当前保存版本的本地申请，不提交平台',exact:true}).check();
  await panel.getByRole('button',{name:'建立本地发布申请',exact:true}).click();
  await panel.getByText('已记录本地申请，未向平台提交。',{exact:true}).waitFor();
  const first=(await invoke('commerce_listing_release_get',target)).request;
  assert.equal(first.status,'blocked');assert.ok(first.missing.includes('professional_gate'));assert.equal(first.platform_submission_verified,false);
  assert.equal(first.trial_handoff.review.decision,'hold');
  assert.equal(first.trial_handoff.target_sku,fields.sku);
  assert.ok(first.missing.includes('trial_handoff_review'));
  checks.push('An Ozon local request without its applicable trial attachment remains readable and blocked while an attached HOLD is still blocked');
  await panel.getByText('已附试销决定',{exact:true}).click();
  await panel.getByText(first.trial_handoff.review.id,{exact:true}).waitFor();
  const [decisionDownload]=await Promise.all([
    page.waitForEvent('download'),
    panel.getByRole('button',{name:'下载原试销决定单',exact:true}).click(),
  ]);
  const decisionBytes=await readFile(await decisionDownload.path());
  const decision=JSON.parse(decisionBytes);
  assert.equal(createHash('sha256').update(decisionBytes).digest('hex'),first.trial_decision_archive_sha256);
  assert.equal(decision.review.id,first.trial_handoff.review.id);
  assert.equal(decision.review.sha256,first.trial_handoff.review.sha256);
  assert.equal(decision.review.decision,'hold');
  assert.equal(decision.external_execution_allowed,false);
  checks.push('Exact Ozon application freezes its selected HOLD trial decision and retains the original review reference and gates');
  const productReview=panel.getByRole('region',{name:'申请产品信息与图片',exact:true});await productReview.getByRole('heading',{name:first.frozen.payload.fields.title,exact:true}).waitFor();
  await productReview.getByText(first.frozen.payload.fields.sku,{exact:true}).waitFor();await productReview.getByText('合成产品说明：供界面测试核对的产品描述。',{exact:true}).waitFor();
  await productReview.getByRole('button',{name:'查看产品图片 2',exact:true}).click();await productReview.getByRole('button',{name:'重试读取图片',exact:true}).click();await productReview.getByRole('img',{name:'申请产品图片 2',exact:true}).waitFor();
  assert.ok(await productReview.getByRole('img',{name:'申请产品图片 2',exact:true}).evaluate(img=>img.complete&&img.naturalWidth>0));await page.unroute('**/v1/invoke',imageFailure);
  checks.push('Frozen product details and actual decoded image previews appear in listing review, thumbnails switch the main view and a failed image can be retried without changing the application');
  await panel.getByRole('textbox',{name:'申请审阅说明',exact:true}).fill('Synthetic review: missing professional approval retained');
  await panel.getByLabel('申请处理决定',{exact:true}).selectOption('needs_changes');
  await panel.getByRole('checkbox',{name:'确认记录当前申请版本的本地决定',exact:true}).check();
  await panel.getByRole('button',{name:'记录申请审阅',exact:true}).click();
  await panel.getByText('已记录本地决定，原专业与发布门禁保留。',{exact:true}).waitFor();
  await panel.getByRole('textbox',{name:'Ozon 导入任务编号',exact:true}).fill('999');
  await panel.getByRole('textbox',{name:'外部提交依据',exact:true}).fill('Explicit synthetic upstream task only');
  await panel.getByRole('checkbox',{name:'确认这是我另行提交的外部任务，引用尚需核对',exact:true}).check();
  await panel.getByRole('button',{name:'记录外部任务引用',exact:true}).click();
  await panel.getByText('已绑定外部任务：999',{exact:true}).waitFor();
  await panel.getByRole('button',{name:'读取并核对外部回执',exact:true}).click();
  await panel.getByText('导入已受理，等待有效商品 ID',{exact:true}).waitFor();
  let view=(await invoke('commerce_listing_release_get',target)).request;
  assert.equal(view.observation.import_confirmed,false);assert.equal(view.product_record,null);
  await panel.getByRole('button',{name:'读取并核对外部回执',exact:true}).click();
  await panel.getByRole('textbox',{name:'申请审阅说明',exact:true}).fill('Synthetic unsaved note retained during readback polling');
  await panel.getByText('已回读对应商品，发布状态仍需核对',{exact:true}).waitFor();
  assert.equal(await panel.getByRole('textbox',{name:'申请审阅说明',exact:true}).inputValue(),'Synthetic unsaved note retained during readback polling');
  view=(await invoke('commerce_listing_release_get',target)).request;
  assert.equal(view.observation.import_confirmed,true);assert.equal(view.platform_submission_verified,false);assert.equal(view.decision,'needs_changes');
  const originalRead=view.history.find(event=>event.action==='read_completed');
  const [download]=await Promise.all([page.waitForEvent('download'),panel.getByRole('button',{name:'导出申请与回执',exact:true}).click()]);
  const exported=JSON.parse(await readFile(await download.path(),'utf8'));
  assert.equal(exported.platform_import_format,false);assert.equal(exported.request.sha256,first.sha256);
  assert.deepEqual(exported.request.trial_handoff,first.trial_handoff);
  const legacyExports=[];const legacyCapabilities=async route=>{const body=route.request().postData();if(body){const call=JSON.parse(body);if(call.tool==='commerce_listing_release_get'){const response=await route.fetch(),value=await response.json();delete value.export_formats;return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(value)});}if(call.tool==='commerce_listing_release_export')legacyExports.push(call.arguments);}return route.fallback();};
  await page.route('**/v1/invoke',legacyCapabilities);
  await panel.getByRole('button',{name:'刷新申请记录',exact:true}).click();
  await panel.getByRole('button',{name:'导出可读审阅包',exact:true}).waitFor({state:'detached'});
  const [legacyDownload]=await Promise.all([page.waitForEvent('download'),panel.getByRole('button',{name:'导出申请与回执',exact:true}).click()]);
  assert.ok(legacyDownload.suggestedFilename().endsWith('.json'));assert.equal(legacyExports.length,1);assert.equal('format'in legacyExports[0],false);
  await page.unroute('**/v1/invoke',legacyCapabilities);await panel.getByRole('button',{name:'刷新申请记录',exact:true}).click();await panel.getByRole('button',{name:'导出可读审阅包',exact:true}).waitFor();
  checks.push('A newer review UI keeps legacy JSON export arguments and hides HTML until the server advertises that format, without losing current review inputs');
  let failExport=true;const exportFailure=async route=>{const body=route.request().postData();if(failExport&&body&&JSON.parse(body).tool==='commerce_listing_release_export'){failExport=false;return route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:'listing_release_conflict'})});}return route.fallback();};
  await page.route('**/v1/invoke',exportFailure);
  await panel.getByRole('button',{name:'导出可读审阅包',exact:true}).click();
  await panel.getByText('申请已有新记录。请刷新后核对；你的输入已保留。',{exact:true}).waitFor();
  assert.equal(await panel.getByRole('textbox',{name:'申请审阅说明',exact:true}).inputValue(),'Synthetic unsaved note retained during readback polling');
  await page.unroute('**/v1/invoke',exportFailure);
  const [readableDownload]=await Promise.all([page.waitForEvent('download'),panel.getByRole('button',{name:'导出可读审阅包',exact:true}).click()]);
  assert.ok(readableDownload.suggestedFilename().endsWith('.html'));
  const readable=await readFile(await readableDownload.path(),'utf8');assert.ok(readable.includes(first.sha256));
  const report=await page.context().newPage(),reportRequests=[];report.on('request',request=>reportRequests.push(request.url()));
  try{
    await report.setContent(readable);await report.getByRole('heading',{name:'上架申请审阅包',exact:true}).waitFor();
    await report.getByText('平台规则与资质专业核查：尚未通过',{exact:true}).waitFor();
    assert.equal(await report.locator('script,iframe,form').count(),0);assert.equal(await report.locator('img').count(),3);
    await report.waitForFunction(()=>Array.from(document.images).every(img=>img.complete&&img.naturalWidth>0));
    for(const [width,height,theme]of [[1440,1000,'light'],[390,900,'dark']]){
      await report.setViewportSize({width,height});await report.emulateMedia({colorScheme:theme});
      assert.ok(await report.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
      await report.screenshot({path:path.join(output,`listing-readable-${theme}-${width}.png`)});
    }
    await report.emulateMedia({media:'print',colorScheme:'dark'});
    assert.equal(await report.evaluate(()=>getComputedStyle(document.documentElement).colorScheme),'light');
    assert.deepEqual(reportRequests,[]);
  }finally{await report.close();}
  checks.push('Readable offline review exports retain the frozen application, original gates and distinct platform evidence, render at 1440/390 light/dark and print light without scripts, remote resources or additional tasks');
  for(const [width,height,theme]of [[1440,1000,'light'],[390,900,'dark']]){
    await page.setViewportSize({width,height});await page.getByLabel('界面主题',{exact:true}).selectOption(theme);
    await panel.getByRole('heading',{name:'发布申请与外部回执',exact:true}).scrollIntoViewIfNeeded();
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
    await page.screenshot({path:path.join(output,`listing-release-${theme}-${width}.png`)});
  }
  await panel.getByText('更换或补充外部任务引用',{exact:true}).click();
  await panel.getByRole('textbox',{name:'Ozon 导入任务编号',exact:true}).fill('1000');
  await panel.getByRole('textbox',{name:'外部提交依据',exact:true}).fill('Replacement synthetic task');
  await panel.getByRole('checkbox',{name:'确认这是我另行提交的外部任务，引用尚需核对',exact:true}).check();
  await panel.getByRole('button',{name:'记录外部任务引用',exact:true}).click();
  await panel.getByText('已绑定外部任务：1000',{exact:true}).waitFor();
  let head=(await invoke('commerce_listing_release_get',target)).request.event_sha256;
  for(let index=0;index<20;index++){
    const bound=await invoke('commerce_listing_release_bind',{
      request_id:first.id,expected_event_sha256:head,task_id:'1000',source_ref:'Replacement synthetic task',
      confirmed:true,idempotency_key:`history-page-${index}`,
    });
    head=bound.sha256;
  }
  await panel.getByRole('button',{name:'刷新申请记录',exact:true}).click();
  await panel.getByText('申请记录 · 20 条',{exact:true}).click();
  await panel.getByRole('button',{name:'查看更早记录',exact:true}).press('Enter');
  const priorItem=panel.locator('li').filter({hasText:'读取回执已留存 · 任务 999'}).first();
  await priorItem.getByRole('button',{name:'查看此回执',exact:true}).press('Enter');
  const priorReceipt=priorItem.getByRole('region',{name:'历史平台回执',exact:true});
  await priorReceipt.getByText('任务 999 · SKU SYN-SKU',{exact:true}).waitFor();
  await priorReceipt.getByText(originalRead.sha256,{exact:true}).waitFor();
  await priorReceipt.getByText(/商品回读.*商品 ID 123/).waitFor();
  assert.equal(await priorItem.getByRole('button',{name:'收起回执',exact:true}).evaluate(el=>el===document.activeElement),true);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
  await priorReceipt.screenshot({path:path.join(output,'listing-historical-readback-390-dark.png')});
  const [historyDownload]=await Promise.all([page.waitForEvent('download'),
    priorReceipt.getByRole('button',{name:'下载此回执',exact:true}).press('Enter')]);
  const historical=JSON.parse(await readFile(await historyDownload.path(),'utf8'));
  assert.equal(historical.event.id,originalRead.id);
  assert.equal(historical.event.sha256,originalRead.sha256);
  assert.equal(historical.task_id,'999');
  assert.equal(historical.platform_submission_verified,false);
  assert.equal((await invoke('commerce_listing_release_get',target)).request.external.task_id,'1000');
  checks.push('A superseded task stays discoverable beyond the first history page and can be reopened and downloaded by keyboard in the narrow hosted layout');
  await page.setViewportSize({width:1440,height:1000});
  await panel.getByLabel('申请处理决定',{exact:true}).selectOption('withdrawn');
  await panel.getByRole('checkbox',{name:'确认记录当前申请版本的本地决定',exact:true}).check();
  await panel.getByRole('button',{name:'记录申请审阅',exact:true}).click();
  await panel.getByText('本地申请已撤回',{exact:true}).waitFor();
  await panel.getByRole('button',{name:'读取并核对外部回执',exact:true}).click();
  await panel.getByText('本次读取已完成',{exact:true}).waitFor();
  view=(await invoke('commerce_listing_release_get',target)).request;assert.equal(view.status,'withdrawn');assert.equal(view.remote_cancel_performed,false);
  const saved=await invoke('commerce_listing_get',target);await invoke('commerce_listing_save',{...target,payload:{...saved.payload,fields:{...saved.payload.fields,title:'Synthetic new unapproved listing revision'}},expected_revision:saved.revision,expected_source_sha256:saved.source_sha256});
  view=(await invoke('commerce_listing_release_get',target)).request;assert.equal(view.current,false);assert.equal(view.frozen.payload.fields.title,first.frozen.payload.fields.title);
  await page.reload();await panel.getByText('本地申请已撤回',{exact:true}).waitFor();
  await page.setViewportSize({width:390,height:900});
  await panel.getByText('已附试销决定',{exact:true}).press('Enter');
  const archiveButton=panel.getByRole('button',{name:'下载原试销决定单',exact:true});
  await archiveButton.waitFor();
  await page.waitForFunction(()=>[...document.querySelectorAll('#listing-release button')].some(button=>
    button.textContent.trim()==='下载原试销决定单'&&button.getAttribute('aria-disabled')==='false'));
  const [archiveDownload]=await Promise.all([page.waitForEvent('download'),archiveButton.press('Enter')]);
  assert.deepEqual(await readFile(await archiveDownload.path()),decisionBytes);
  assert.ok(await archiveButton.evaluate(button=>button===document.activeElement));
  await panel.locator('details[open]').filter({hasText:'已附试销决定'}).screenshot({path:path.join(output,'listing-frozen-decision-390-dark.png')});
  checks.push('Changed and withdrawn Ozon applications export the byte-identical attached decision by keyboard with focus preserved');
  await page.setViewportSize({width:1440,height:1000});
  assert.deepEqual((await invoke('commerce_task_list')).tasks,tasks);
  await page.goto(previous);
  checks.push('Frozen local listing applications, review CAS, external reference, imported/product-id-zero handling, exact readback/differences, private export and local withdrawal persist without submitting or cancelling a marketplace task; 1440/390 light/dark retain notes and original gates');
}
