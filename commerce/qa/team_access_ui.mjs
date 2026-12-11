// Real browser acceptance for the local team access contract; remote transport stays disabled.
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {mkdtemp,mkdir,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import path from 'node:path';
import net from 'node:net';
import {fileURLToPath,pathToFileURL} from 'node:url';

assert.ok(process.env.PLAYWRIGHT_MODULE&&process.env.COMMERCE_PYTHON&&process.env.QA_OUTPUT_DIR);
const module=process.env.PLAYWRIGHT_MODULE;
const {chromium}=await import(module.startsWith('file:')?module:pathToFileURL(module).href);
const root=path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const work=await mkdtemp(path.join(tmpdir(),'commerce-team-access-'));const state=path.join(work,'state');await mkdir(state);
const output=process.env.QA_OUTPUT_DIR;await mkdir(output,{recursive:true});
const listener=net.createServer();await new Promise(resolve=>listener.listen(0,'127.0.0.1',resolve));
const port=listener.address().port;await new Promise(resolve=>listener.close(resolve));
const origin='http://127.0.0.1:'+port,token='synthetic-workbench-preview';
const server=spawn(process.env.COMMERCE_PYTHON,[path.join(root,'qa/react_workbench_fixture.py')],{
 env:{...process.env,COMMERCE_STATE:state,COMMERCE_PORT:String(port)},stdio:['ignore','ignore','pipe'],
});
let stderr='';server.stderr.on('data',chunk=>{stderr=(stderr+chunk).slice(-4000)});const ended=new Promise(resolve=>server.once('close',resolve));
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const invoke=async(tool,args={})=>{const response=await fetch(origin+'/v1/invoke',{method:'POST',headers:{authorization:'Bearer '+token,'content-type':'application/json'},body:JSON.stringify({tool,arguments:args,client:'test'})});assert.equal(response.status,200,tool);return response.json()};
const checks=[],errors=[],external=[],calls=[];let browser,page;
try{
 let ready=false;for(let index=0;index<140;index++){if(server.exitCode!==null)break;try{await invoke('commerce_task_list');ready=true;break}catch{}await pause(100)}assert.ok(ready,'fixture startup: '+stderr);
 const manifest={source:'commerce/web/workbench.sources.json'};
 browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH||'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
 const context=await browser.newContext({viewport:{width:1440,height:1000}});
 await context.route('**/*',route=>{const url=route.request().url();if(url.startsWith(origin)||/^(about|data|blob):/.test(url))return route.continue();external.push(url);return route.abort()});
 page=await context.newPage();page.on('pageerror',error=>errors.push(error.message));
 page.on('request',request=>{if(request.url().endsWith('/v1/invoke')){try{calls.push(request.postDataJSON().tool)}catch{}}});
 await page.goto(origin+'/login?token='+token);await page.goto(origin+'/workspace?tab=team-access&demo=true');
 await page.getByRole('heading',{name:'团队与访问',exact:true}).waitFor();
 await page.getByText('当前只在负责人控制的本机界面保存策略').waitFor();
 assert.match(await page.locator('.r-team-boundary').innerText(),/远程访问未启用/);
 checks.push('team access page exposes the disabled remote-transport boundary');

 await page.getByLabel('成员名称',{exact:true}).fill('合成供应链成员');
 await page.getByRole('button',{name:'添加停用成员',exact:true}).click();
 const member=page.locator('.r-team-member-list>li').filter({hasText:'合成供应链成员'});
 await member.waitFor();assert.match(await member.innerText(),/已停用/);
 assert.match(await member.innerText(),/0 个已启用授权/);
 checks.push('a saved member starts disabled and owns no enabled grant');

 await member.getByRole('button',{name:'启用成员',exact:true}).click();
 const enableDialog=page.getByRole('dialog',{name:'启用成员？',exact:true});await enableDialog.waitFor();
 await page.keyboard.press('Escape');await enableDialog.waitFor({state:'hidden'});
 assert.match(await member.innerText(),/已停用/,'Escape must not enable the member');
 await member.getByRole('button',{name:'启用成员',exact:true}).click();
 await page.getByRole('dialog',{name:'启用成员？',exact:true}).getByRole('button',{name:'确认操作',exact:true}).click();
 await page.getByText('成员已启用；仍需单独启用准确店铺授权。',{exact:true}).waitFor();
 assert.match(await member.innerText(),/已启用/);
 checks.push('member enable is a separate confirmed action and the grant remains disabled');

 await member.getByRole('button',{name:'添加店铺授权',exact:true}).click();
 const form=page.locator('.r-team-grant-form');await form.waitFor();
 await form.getByLabel('店铺引用',{exact:true}).fill('store-A');
 await form.getByLabel('编辑草稿',{exact:true}).check();
 await form.getByLabel('证据',{exact:true}).check();
 await form.getByText('能力级授权与字段投影（可选）',{exact:true}).click();
 const capability='ext_'+'a'.repeat(20);
 const capabilityForm=form.locator('.r-team-capability-grant');
 await capabilityForm.getByLabel('准确能力 ID（逗号分隔）',{exact:true}).fill(capability);
 await capabilityForm.getByLabel('允许字段（逗号分隔）',{exact:true}).fill('title, amount');
 await capabilityForm.getByLabel('读取',{exact:true}).check();
 await form.getByRole('button',{name:'保存停用授权',exact:true}).click();
 await page.getByText(/已保存 合成供应链成员 的店铺授权/).waitFor();
 const grant=page.locator('.r-team-grant-list>li').filter({hasText:'store-A'});await grant.waitFor();
 assert.match(await grant.innerText(),/已保存 · 停用/);
 assert.match(await grant.innerText(),/编辑草稿、读取|读取、编辑草稿/);
 assert.match(await grant.innerText(),/能力与字段/);assert.match(await grant.innerText(),/amount、title|title、amount/);
 checks.push('store, action and data scopes save as a disabled exact grant');

 await grant.getByRole('button',{name:'启用策略',exact:true}).click();
 await page.getByRole('dialog',{name:'启用授权策略？',exact:true}).getByRole('button',{name:'确认操作',exact:true}).click();
 await page.getByText(/授权策略已启用；远程访问仍未接通/).waitFor();
 assert.match(await grant.innerText(),/已启用/);
 assert.match(await page.locator('.r-team-boundary').innerText(),/远程访问未启用/);
 const access=await invoke('commerce_team_access_get');
 const savedMember=access.members.find(item=>item.label==='合成供应链成员');
 const allowed=await invoke('commerce_team_access_check',{member_id:savedMember.id,request:{platform:'ozon',store_ref:'store-A',market:'RU',action:'read',data_scope:'evidence'}});
 calls.push('commerce_team_access_check');
 assert.equal(allowed.policy_allowed,true);assert.equal(allowed.effective_allowed,false);assert.equal(allowed.remote_access_enabled,false);
 const denied=await invoke('commerce_team_access_check',{member_id:savedMember.id,request:{platform:'ozon',store_ref:'store-B',market:'RU',action:'read',data_scope:'evidence'}});
 assert.equal(denied.policy_allowed,false);
 checks.push('enabled policy matches only the exact store while effective remote access remains false');
 const capabilityBase={platform:'ozon',store_ref:'store-A',market:'RU',action:'read',data_scope:'evidence',capability_id:capability,capability_effect:'read',requested_fields:['title','amount']};
 const capabilityAllowed=await invoke('commerce_team_access_check',{member_id:savedMember.id,request:capabilityBase});
 assert.equal(capabilityAllowed.policy_allowed,true);assert.deepEqual(capabilityAllowed.allowed_fields,['amount','title']);assert.equal(capabilityAllowed.effective_allowed,false);
 const capabilityDenied=await invoke('commerce_team_access_check',{member_id:savedMember.id,request:{...capabilityBase,requested_fields:['title','buyer_phone']}});
 assert.equal(capabilityDenied.policy_allowed,false);assert.deepEqual(capabilityDenied.denied_fields,['buyer_phone']);
 checks.push('capability effect and exact field projection deny undeclared data');

 for(const [width,appearance]of [[1440,'light'],[390,'dark']]){
  await page.setViewportSize({width,height:width===1440?900:844});await page.emulateMedia({colorScheme:appearance,reducedMotion:'reduce'});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true,width+' overflow');
  const unnamed=await page.locator('input,select,textarea,button').evaluateAll(elements=>elements.filter(element=>element.getClientRects().length&&!element.closest('[hidden]')&&!element.labels?.length&&!element.textContent?.trim()&&!element.getAttribute('aria-label')&&!element.getAttribute('aria-labelledby')).length);
  assert.equal(unnamed,0,'every visible team control has a name');
  await page.evaluate(()=>{document.activeElement?.blur?.();const main=document.querySelector('#main-workspace');if(main)main.scrollTop=0;window.scrollTo(0,0)});
  await page.screenshot({path:path.join(output,'team-access-'+width+'-'+appearance+'.png'),fullPage:false});
  if(width===1440){await page.locator('.r-team-layout').scrollIntoViewIfNeeded();await page.screenshot({path:path.join(output,'team-access-grant-1440-light.png'),fullPage:false});}
  if(width===390){await page.locator('.r-team-capability-grant').scrollIntoViewIfNeeded();await page.screenshot({path:path.join(output,'team-access-capability-390-dark.png'),fullPage:false});}
 }
 checks.push('1440 light and 390 dark render without page overflow or unnamed controls');
 await page.setViewportSize({width:1440,height:900});await page.emulateMedia({colorScheme:'light',reducedMotion:'reduce'});
 await member.getByRole('button',{name:'撤销成员',exact:true}).click();
 await page.getByRole('dialog',{name:'撤销成员？',exact:true}).getByRole('button',{name:'确认操作',exact:true}).click();
 await page.getByText(/成员已撤销，关联授权已全部停用/).waitFor();
 assert.match(await member.innerText(),/已撤销/);assert.match(await grant.innerText(),/已撤销/);
 assert.equal(await page.locator('.r-team-grant-form').count(),0,'a revoked member cannot accept a new grant');
 const revoked=await invoke('commerce_team_access_check',{member_id:savedMember.id,request:{platform:'ozon',store_ref:'store-A',market:'RU',action:'read',data_scope:'evidence'}});
 assert.equal(revoked.policy_allowed,false);assert.equal(revoked.reason,'member_revoked');
 checks.push('member revocation disables all related grants and future matches');

 const replay=await invoke('commerce_team_access_get');
 assert.ok(replay.events.some(event=>event.kind==='member_revoked'));
 assert.ok(replay.events.some(event=>event.kind==='grant_revoked_by_member'));
 checks.push('revocation leaves readable audit events');

 assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
 assert.ok(calls.includes('commerce_team_member_save'));assert.ok(calls.includes('commerce_team_grant_save'));assert.ok(calls.includes('commerce_team_member_revoke'));
 await writeFile(path.join(output,'team-access-browser.json'),JSON.stringify({completed:true,checks,errors,external,calls,remote_access_enabled:false,manifest},null,2)+'\n');
 console.log(JSON.stringify({passed:checks.length,errors:errors.length,calls:calls.length}));
}catch(error){
 await writeFile(path.join(output,'team-access-failure.json'),JSON.stringify({error:String(error),checks,errors,external,calls,body:page?await page.locator('body').innerText().catch(()=>''):''},null,2)+'\n');
 if(page)await page.screenshot({path:path.join(output,'team-access-failure.png'),fullPage:true}).catch(()=>{});
 throw error;
}finally{await browser?.close();if(server.exitCode===null)server.kill('SIGTERM');await ended}
