import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {setTimeout as delay} from 'node:timers/promises';
import path from 'node:path';
import {createHash} from 'node:crypto';
export const ownerResolutionCheck='The named owner declaration pins the exact capture and later product probe; its archive stays byte-identical after a new readback';
export const firstTrialCheck='One new candidate keeps its original quote, trial review, delivery and owner approvals from the exact create request to product readback';
export async function listingSubmissionChecks({page,origin,output,invoke,checks}){
 const fixture=await (await fetch(origin+'/qa-submission')).json();
 const firstTrial=fixture.first_trial===true;
 const target={case_id:fixture.case_id,platform:'ozon',store_ref:'ozon-live',market:'RU'};
 const application=(await invoke('commerce_listing_release_get',target)).request;
 let archivedDecision;
 let frozenBodySha;
 if(firstTrial){
  const workspace=await invoke('commerce_workspace_get',{case_id:target.case_id});
  assert.equal(workspace.case.scope.product_id,null);
  assert.equal(application.trial_handoff.target_kind,'new_candidate');
  assert.equal(application.trial_handoff.target_sku,fixture.offer_id);
  assert.equal(application.trial_handoff.review.id,fixture.review_id);
  assert.equal(application.trial_handoff.quote.sha256,fixture.quote_sha256);
  assert.equal(application.frozen.owner_review.status,'owner_confirmed');
  assert.ok(application.frozen.delivery_review_reference.receipt_id);
  archivedDecision=await invoke('commerce_listing_release_trial_decision',{request_id:application.id,expected_request_sha256:application.sha256});
  assert.equal(JSON.parse(archivedDecision.content).review.decision,'trial');
 }
 const url=origin+'/workspace?host=harness&tab=listing&demo=false&case_id='+target.case_id+'&listing_platform=ozon&listing_store=ozon-live&listing_market=RU';
 await page.goto(url);const panel=page.getByRole('region',{name:'单商品整卡提交',exact:true});
 const probe=panel.getByRole('button',{name:'只读核对发布前平台资料',exact:true}),freeze=panel.getByRole('button',{name:'固定准确整卡请求',exact:true});
 await probe.waitFor();assert.ok(await freeze.isDisabled());assert.equal((await (await fetch(origin+'/qa-submission')).json()).writes,0);
 await probe.click();await page.waitForFunction(()=>Array.from(document.querySelectorAll('button')).some(b=>b.textContent==='固定准确整卡请求'&&!b.disabled));
 await freeze.click();await panel.getByText('待明确执行确认',{exact:true}).waitFor();
 await panel.getByText('准确请求 JSON 与 SHA256',{exact:true}).click();const body=JSON.parse(await panel.locator('pre').innerText());assert.equal(body.items[0].attributes.some(a=>a.id===999),!firstTrial);assert.equal(body.items[0].depth,100);assert.ok(!('quantity'in body.items[0]));
 if(firstTrial){
  assert.equal(body.items[0].offer_id,fixture.offer_id);
  assert.ok(!('old_price'in body.items[0]));
  const frozen=await invoke('commerce_listing_submission_get',{request_id:application.id});
  assert.equal(frozen.plan.before.kind,'new');
  assert.equal(frozen.plan.request_sha256,application.sha256);
  assert.deepEqual(frozen.plan.body,body);
  frozenBodySha=frozen.plan.body_sha256;
 }
 const submit=panel.getByRole('button',{name:'确认并单次提交到 Ozon',exact:true});assert.ok(await submit.isDisabled());
 const action=firstTrial?'创建商品':'更新现有商品';
 await panel.getByRole('textbox',{name:'本次执行人',exact:true}).fill('Synthetic UI operator');await panel.getByRole('checkbox',{name:`确认按此准确请求${action}的资料、价格和图片，不写库存`,exact:true}).check();await submit.click();
 const unknown=process.env.COMMERCE_QA_SUBMISSION_UNKNOWN==='1';
 await panel.getByText(unknown?'提交结果未知，禁止重发':'平台返回任务，等待回读',{exact:true}).waitFor();
 assert.equal((await (await fetch(origin+'/qa-submission')).json()).writes,1);
 await page.reload();await panel.getByText(unknown?'提交结果未知，禁止重发':'平台返回任务，等待回读',{exact:true}).waitFor();assert.equal(await panel.getByRole('button',{name:'确认并单次提交到 Ozon',exact:true}).count(),0);await panel.getByText('本次执行或核对人：Synthetic UI operator',{exact:true}).waitFor();
 const release=page.locator('#listing-release');
 if(unknown){
  await release.getByRole('textbox',{name:'Ozon 导入任务编号',exact:true}).fill('777777');await release.getByRole('textbox',{name:'外部提交依据',exact:true}).fill('synthetic:operator-platform-task');
  await release.getByRole('checkbox',{name:'确认此任务是我在 Ozon 后台核对的对应引用，尚非本系统提交回执',exact:true}).check();await release.getByRole('button',{name:'记录外部任务引用',exact:true}).click();
 }
 await release.getByRole('button',{name:'读取并核对外部回执',exact:true}).click();await release.getByText('已回读对应商品，发布状态仍需核对',{exact:true}).waitFor();
 if(unknown){
  await panel.getByText('核对未知提交并记录本人声明',{exact:true}).click();
  assert.ok(await panel.getByRole('textbox',{name:'平台核对人',exact:true}).isDisabled());
  await probe.click();await page.waitForFunction(()=>Array.from(document.querySelectorAll('button')).some(b=>b.textContent==='只读核对发布前平台资料'&&!b.disabled));
  await panel.getByRole('textbox',{name:'平台核对人',exact:true}).fill('Synthetic UI owner');await panel.getByRole('textbox',{name:'平台核对依据',exact:true}).fill('synthetic:platform-checked');await panel.getByRole('textbox',{name:'逐项核对说明',exact:true}).fill('Synthetic owner checked original task, exact product, images, complete attributes, packaging and VAT');await panel.getByRole('checkbox',{name:/已在 Ozon 后台逐项核对该任务/}).check();await panel.getByRole('button',{name:'记录未知提交核对声明',exact:true}).click();await panel.getByText('负责人核对完成（本人声明）',{exact:true}).waitFor();
  await panel.getByText(/^负责人核对的任务：777777/).waitFor();
  assert.equal(await panel.getByText(/本系统单次提交返回任务/).count(),0);
 }else await panel.getByText('导入任务已完成，审核与可售待核对',{exact:true}).waitFor();
 if(unknown)checks.push('Unknown transport result persists after reload, never replays, and closes only after matched fresh import/product reads and an explicit owner declaration');
 else if(firstTrial)checks.push('An unused SKU is confirmed as a create operation and submitted once to the synthetic upstream');
 else checks.push('UI preflight freezes exact before/after, preserves existing simple attributes, requires named confirmation, submits once, and reads the original task without claiming sellable status');
 const r=(await invoke('commerce_listing_release_get',target)).request;
 const exported=JSON.parse((await invoke('commerce_listing_release_export',{request_id:r.id,expected_event_sha256:r.event_sha256})).content);assert.equal(exported.application_submission,unknown?'operator_attested_after_unknown_dispatch':'platform_task_received');assert.equal(exported.request.platform_submission_verified,false);
 const readEvent=r.history.find(event=>event.action==='read_completed');
 await release.getByText(/^申请记录 · \d+ 条$/).click();
 const readRow=release.locator('li').filter({hasText:'读取回执已留存 · 任务 777777'});
 await readRow.getByRole('button',{name:'查看此回执',exact:true}).press('Enter');
 const history=readRow.getByRole('region',{name:'历史平台回执',exact:true});
 await history.getByText(readEvent.sha256,{exact:true}).waitFor();
 const [receiptFile]=await Promise.all([page.waitForEvent('download'),history.getByRole('button',{name:'下载此回执',exact:true}).press('Enter')]);
 const original=JSON.parse(await readFile(await receiptFile.path(),'utf8'));
 assert.equal(original.event.id,readEvent.id);
 assert.equal(original.sources[1].projection.record.entity_id,'30');
 assert.equal(original.platform_submission_verified,false);
 if(firstTrial){
  assert.equal(original.request_sha256,application.sha256);
  assert.equal(original.target.case_id,target.case_id);
  assert.equal(original.sku,fixture.offer_id);
  assert.equal(r.trial_decision_archive_sha256,createHash('sha256').update(archivedDecision.content).digest('hex'));
  assert.deepEqual(await invoke('commerce_listing_release_trial_decision',{request_id:r.id,expected_request_sha256:r.sha256}),archivedDecision);
  assert.equal(r.external.body_sha256,frozenBodySha);
  assert.equal((await (await fetch(origin+'/qa-submission')).json()).last_body_sha256,frozenBodySha);
  checks.push(firstTrialCheck);
 }
 if(unknown){
  const download=panel.getByRole('button',{name:'下载当次核对依据',exact:true});
  const [firstFile]=await Promise.all([page.waitForEvent('download'),download.press('Enter')]);
  const originalBytes=await readFile(await firstFile.path());
  const archive=JSON.parse(originalBytes);
  assert.deepEqual(archive.readback,original);
  assert.equal(archive.request.sha256,r.sha256);
  assert.equal(archive.owner_declaration.task_id,'777777');
  assert.equal(archive.platform_submission_verified,false);
  await release.getByRole('button',{name:'读取并核对外部回执',exact:true}).click();
  let updated=false;
  for(let attempt=0;attempt<80&&!updated;attempt++){
   const latest=(await invoke('commerce_listing_release_get',target)).request;
   updated=latest.history.some(event=>event.action==='read_completed'&&event.id!==readEvent.id);
   if(!updated)await delay(100);
  }
  assert.ok(updated,'the second readback completed');
  await page.setViewportSize({width:390,height:960});
  const [again]=await Promise.all([page.waitForEvent('download'),download.press('Enter')]);
  assert.deepEqual(await readFile(await again.path()),originalBytes);
  assert.ok(await download.evaluate(button=>button===document.activeElement));
  const dimensions=await download.evaluate(button=>({height:button.getBoundingClientRect().height,
    width:document.documentElement.scrollWidth,viewport:innerWidth}));
  assert.ok(dimensions.height>=44&&dimensions.width<=dimensions.viewport+1,JSON.stringify(dimensions));
  checks.push(ownerResolutionCheck);
 }
 for(const width of [1440,390])for(const theme of ['light','dark']){
  await page.setViewportSize({width,height:960});await page.locator('#react-theme').selectOption(theme);await page.waitForFunction(()=>!document.querySelector('#react-theme')?.disabled);await panel.scrollIntoViewIfNeeded();await page.screenshot({path:path.join(output,`submission-${width}-${theme}.png`),animations:'disabled'});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
 }
 checks.push('Frozen submission review and truthful export fit light/dark 1440/390; source evidence and request SHA remain visible');
 await page.reload();await panel.waitFor();assert.equal((await (await fetch(origin+'/qa-submission')).json()).writes,1);
 const legacy=async route=>{const call=route.request().postDataJSON();if(['commerce_listing_get','commerce_listing_release_get'].includes(call?.tool)){const response=await route.fetch(),body=await response.json();delete body.submission_available;delete body.submission_supported;delete body.receipt_event_exports;await route.fulfill({response,json:body});}else await route.fallback();};
 await page.route('**/v1/invoke',legacy);await page.reload();await release.getByText('Synthetic exact publication request',{exact:true}).waitFor();assert.equal(await panel.count(),0);
 await release.getByText(/^申请记录 · \d+ 条$/).click();assert.equal(await release.getByRole('button',{name:'查看此回执',exact:true}).count(),0);
 await page.unrouteAll({behavior:'wait'});checks.push('Older services hide the new submission controls; browsing and reload never submit a second body');await page.setViewportSize({width:1440,height:960});
}
