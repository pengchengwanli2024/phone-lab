// Drive the real shared artifact through the Ozon wizard: four read-only views, no store writes.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, mkdir, readFile, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { fileURLToPath, pathToFileURL } from 'node:url';

assert.ok(process.env.PLAYWRIGHT_MODULE && process.env.COMMERCE_PYTHON && process.env.QA_OUTPUT_DIR);
// verify.py passes a file:// URI; a plain path is also accepted.
const module = process.env.PLAYWRIGHT_MODULE;
const { chromium } = await import(module.startsWith('file:') ? module : pathToFileURL(module).href);
const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const work = await mkdtemp(path.join(tmpdir(), 'commerce-ozon-wizard-'));
const state = path.join(work, 'state'); await mkdir(state);
const output = process.env.QA_OUTPUT_DIR; await mkdir(output, { recursive: true });
const listener = net.createServer(); await new Promise(resolve => listener.listen(0, '127.0.0.1', resolve));
const port = listener.address().port; await new Promise(resolve => listener.close(resolve));
const origin = 'http://127.0.0.1:' + port;
const server = spawn(process.env.COMMERCE_PYTHON, [path.join(root, 'qa/fixture_ozon_wizard.py')], {
  env: { ...process.env, COMMERCE_STATE: state, COMMERCE_PORT: String(port) }, stdio: ['ignore', 'ignore', 'pipe'],
});
let stderr = ''; server.stderr.on('data', chunk => { stderr = (stderr + chunk).slice(-4000); });
const ended = new Promise(resolve => server.once('close', resolve));
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const calls = [], errors = [], external = [], checks = [];
let browser, page;
const authorization = ['Bearer', 'synthetic-ozon-wizard-browser-only'].join(' ');
const invoke = async (tool, args = {}) => {
  const response = await fetch(origin + '/v1/invoke', { method: 'POST', headers: {
    authorization, 'content-type': 'application/json',
  }, body: JSON.stringify({ tool, arguments: args, client: 'test' }) });
  assert.equal(response.status, 200); return response.json();
};
const runView = async (name, button = '运行检查') => {
  await page.getByRole('button', { name, exact: true }).click();
  await page.getByRole('button', { name: '填入合成示例', exact: true }).click();
  await page.getByRole('button', { name: button, exact: true }).click();
};
try {
  let ready = false;
  for (let index = 0; index < 120; index++) {
    if (server.exitCode !== null) break;
    try { await invoke('commerce_task_list'); ready = true; break; } catch {}
    await pause(100);
  }
  assert.ok(ready, 'fixture startup: ' + stderr);
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, extraHTTPHeaders: { authorization } });
  await context.route('**/*', route => {
    const url = route.request().url();
    if (url.startsWith(origin) || url.startsWith('about:') || url.startsWith('data:')) return route.continue();
    external.push(url); return route.abort();
  });
  page = await context.newPage();
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    if (request.url().endsWith('/v1/invoke')) { try { calls.push(request.postDataJSON().tool); } catch {} }
  });

  await page.goto(origin + '/workspace?tab=ozon-wizard');
  await page.getByRole('heading', { name: 'Ozon 选品到上架' }).waitFor();
  for (const name of ['候选池', '核验台', '素材与俄语稿', '审阅与回执']) {
    assert.ok(await page.getByRole('button', { name, exact: true }).count(), 'missing view ' + name);
  }
  checks.push('four wizard views are reachable from the shared top navigation');

  await runView('候选池');
  await page.getByText(/条可研究/).waitFor();
  assert.match(await page.locator('.r-oz-outcome').innerText(), /未评估/);
  assert.match(await page.locator('.r-oz-outcome').innerText(), /重复合并/);
  assert.ok(calls.includes('commerce_ozon_candidate_pool'));
  checks.push('candidate pool shows coverage, unknown dimension, licence block and dedup without collecting');

  await runView('核验台');
  await page.getByText('外部发布按钮：已禁用').waitFor();
  const verifyText = await page.locator('.r-oz-outcome').innerText();
  assert.match(verifyText, /缺实物包装与该款测试证据/);
  assert.match(verifyText, /pack_count|变体|品类/);
  assert.ok(calls.includes('commerce_ozon_selection_preflight'));
  checks.push('5-piece/1-piece, 8h/10h and temperature conflicts block the external publish button');

  const branchForm = page.getByRole('form', { name: '分支损益 JSON' });
  const branchInput = branchForm.getByRole('textbox');
  const branchSubmit = branchForm.getByRole('button', { name: '试算分支损益' });
  const branchResult = page.getByRole('region', { name: '分支损益结果' });
  await branchSubmit.click();
  assert.equal(calls.includes('commerce_ozon_branch_contribution'), false, 'blank input submitted a hidden example');
  assert.equal(await branchInput.evaluate(input => input === document.activeElement), true);
  await branchForm.getByRole('button', { name: '填入分支损益示例' }).click();
  const exampleBranch = JSON.parse(await branchInput.inputValue());
  await branchSubmit.click();
  await branchResult.getByText(/期望贡献 69.5 RUB/).waitFor();
  await branchResult.getByText('合成示例结果', { exact: true }).waitFor();
  assert.ok(calls.includes('commerce_ozon_branch_contribution'));
  checks.push('branch contribution reproduces the documented 85/10/5 = 69.5 RUB example');

  await branchForm.getByRole('button', { name: '清空分支损益' }).click();
  assert.equal(await branchResult.getByText(/69.5 RUB/).count(), 0);
  const customBranch = { ...exampleBranch, mature_batch: { ...exampleBranch.mature_batch, store_ref: 'fixture-branch-store', batch_id: 'CUSTOM-BRANCH' } };
  customBranch.branches[0].net_settlement = 120;
  customBranch.branches[0].source_ref = 'fixture-branch-ledger';
  await branchInput.fill(JSON.stringify(customBranch));
  await branchSubmit.focus();
  await page.keyboard.press('Enter');
  await branchResult.getByText(/期望贡献 86.5 RUB/).waitFor();
  await branchResult.getByText(/fixture-branch-store · 批次 CUSTOM-BRANCH/).waitFor();
  await branchResult.getByText('来源 fixture-branch-ledger', { exact: true }).waitFor();
  await branchResult.getByText('依据输入资料计算', { exact: true }).waitFor();
  assert.equal(await branchSubmit.evaluate(button => button === document.activeElement), true);
  await branchResult.screenshot({ path: path.join(output, 'ozon-branch-result-1440-light.png') });
  checks.push('branch contribution uses the submitted batch and sources and never calculates hidden sample data');

  await runView('素材与俄语稿');
  await page.getByText(/可追溯声明/).waitFor();
  const contentText = await page.locator('.r-oz-outcome').innerText();
  assert.match(contentText, /可追溯声明 1\/2/);
  assert.match(contentText, /就绪字段 1\/2/);
  assert.match(contentText, /needs_proof/);
  assert.ok(calls.includes('commerce_listing_lineage_audit'));
  checks.push('unproven claim blocks its field in the Russian draft view');

  await runView('审阅与回执');
  const outcome = page.getByRole('region', { name: '检查结果' });
  await outcome.getByText('地区证据匹配', { exact: true }).waitFor();
  await outcome.getByText(/来源 合成示例地区回执/).waitFor();
  assert.match(await outcome.innerText(), /资料显示观察时可购买/);
  assert.match(await outcome.innerText(), /当前平台状态需另行核对/);
  const receiptInput = page.locator('#ozon-input-receipt');
  const complete = JSON.parse(await receiptInput.inputValue());
  const inspectReceipt = async (record) => {
    await receiptInput.fill(JSON.stringify(record, null, 2));
    assert.equal(await outcome.getByText('地区证据匹配', { exact: true }).count(), 0, 'edited input retained a positive result');
    await page.getByRole('button', { name: '运行检查', exact: true }).click();
    await outcome.getByText('可购买性待核对', { exact: true }).waitFor();
  };
  const { import_result, review_result, region_sellability, ...accepted } = complete;
  await inspectReceipt(accepted);
  await outcome.getByText('已受理', { exact: true }).waitFor();
  assert.equal(await outcome.getByText('已完成', { exact: true }).count(), 0);
  await inspectReceipt({ ...accepted, import_result });
  await outcome.getByText('已完成', { exact: true }).waitFor();
  assert.equal(await outcome.getByText('资料记录的审核已通过', { exact: true }).count(), 0);
  await inspectReceipt({ ...accepted, import_result, review_result });
  await outcome.getByText('资料记录的审核已通过', { exact: true }).waitFor();
  await inspectReceipt({ ...complete, region_sellability: { ...region_sellability, product_id: 'another-product' } });
  await outcome.getByText('范围不符', { exact: true }).waitFor();
  assert.equal(await outcome.getByText(/来源 合成示例地区回执/).count(), 0);
  assert.ok(calls.includes('commerce_ozon_receipt_states'));
  checks.push('receipt view separates acceptance, import, review and sellability states');

  const retroForm = page.getByRole('form', { name: '试销复盘 JSON' });
  const retroInput = retroForm.getByRole('textbox');
  const retroSubmit = retroForm.getByRole('button', { name: '运行试销复盘' });
  const retroResult = page.getByRole('region', { name: '试销复盘结果' });
  await retroSubmit.click();
  assert.equal(calls.includes('commerce_ozon_trial_retrospect'), false, 'blank retrospective submitted a hidden example');
  await retroForm.getByRole('button', { name: '填入试销复盘示例' }).click();
  const exampleRetro = JSON.parse(await retroInput.inputValue());
  await retroSubmit.click();
  await retroResult.getByText('合成示例结果', { exact: true }).waitFor();
  const retroText = await retroResult.innerText();
  assert.match(retroText, /预估 69\.5 → 实际 61\.2 RUB/);
  assert.match(retroText, /样本：已发 120 单 · 结算 96 单 \/ 门槛 30（充分）/);
  assert.match(retroText, /自动扩量建议：无/);
  assert.ok(calls.includes('commerce_ozon_trial_retrospect'));
  checks.push('mature-batch retrospect compares predicted with actual and never auto-scales');

  const customRetro = { ...exampleRetro, store_ref: 'fixture-retro-store', sku: 'CUSTOM-SKU',
    batch: { ...exampleRetro.batch, batch_id: 'CUSTOM-RETRO', route_changed: true, stockout_days: 3 },
    predicted: { ...exampleRetro.predicted, per_shipped_order: 55, basis_note: 'fixture-cost-review' },
    actual: { ...exampleRetro.actual, per_shipped_order: 80, evidence_ref: 'fixture-settlement-ledger' } };
  await retroForm.getByRole('button', { name: '清空试销复盘' }).click();
  await retroInput.fill(JSON.stringify({ ...customRetro, batch: { ...customRetro.batch, orders_settled: 121 } }));
  await retroSubmit.click();
  await retroForm.getByRole('alert').getByText(/结算单数超过已发单数/).waitFor();
  assert.equal(await retroResult.getByText(/预估/).count(), 0);
  assert.equal(await retroInput.getAttribute('aria-invalid'), 'true');
  assert.equal(await retroInput.evaluate(input => input === document.activeElement), true);
  await retroInput.fill(JSON.stringify(customRetro));
  assert.equal(await retroForm.getByRole('alert').count(), 0);
  await retroSubmit.click();
  await retroResult.getByText(/预估 55 → 实际 80 RUB/).waitFor();
  await retroResult.getByText(/SKU CUSTOM-SKU · 批次 CUSTOM-RETRO/).waitFor();
  await retroResult.getByText('需复核', { exact: true }).waitFor();
  await retroResult.getByText('限制：批次内更换线路、批次内断货', { exact: true }).waitFor();
  await retroResult.getByText(/结算依据 fixture-settlement-ledger/).waitFor();
  assert.equal(await retroResult.getByText('合成示例结果').count(), 0);
  checks.push('supplied retrospect rejects inconsistent settlement counts and explains route and stockout limits');

  let release, captured, completed;
  const delayed = new Promise(resolve => { captured = resolve; });
  const finished = new Promise(resolve => { completed = resolve; });
  const hold = new Promise(resolve => { release = resolve; });
  const lateResponse = page.waitForResponse(response => response.url().endsWith('/v1/invoke')
    && response.request().postDataJSON()?.arguments?.input?.batch?.batch_id === 'DELAYED-RETRO');
  const oldResult = { ...customRetro, batch: { ...customRetro.batch, batch_id: 'DELAYED-RETRO' } };
  await page.route('**/v1/invoke', async route => {
    const payload = route.request().postDataJSON();
    if (payload?.arguments?.input?.batch?.batch_id !== 'DELAYED-RETRO') return route.fallback();
    const response = await route.fetch();
    captured();
    await hold;
    try { await route.fulfill({ response }); } finally { completed(); }
  });
  try {
    await retroInput.fill(JSON.stringify(oldResult));
    await retroSubmit.click();
    await delayed;
    assert.equal(await retroResult.getByText(/预估 55 → 实际 80 RUB/).count(), 0);
    await retroInput.fill(JSON.stringify(customRetro));
    await retroSubmit.click();
    await retroResult.getByText(/批次 CUSTOM-RETRO/).waitFor();
  } finally {
    release();
  }
  await finished;
  await (await lateResponse).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await retroResult.getByText(/批次 DELAYED-RETRO/).count(), 0);
  await page.getByRole('button', { name: '核验台', exact: true }).click();
  assert.equal(JSON.parse(await branchInput.inputValue()).mature_batch.batch_id, 'CUSTOM-BRANCH');
  await page.getByRole('button', { name: '审阅与回执', exact: true }).click();
  assert.equal(JSON.parse(await retroInput.inputValue()).batch.batch_id, 'CUSTOM-RETRO');
  checks.push('edited and delayed calculations stay bound to their submitted input and retain drafts across views');

  for (const [width, appearance] of [[1440, 'light'], [390, 'dark']]) {
    await page.setViewportSize({ width, height: 1000 }); await page.emulateMedia({ colorScheme: appearance });
    await page.goto(origin + '/workspace?tab=ozon-wizard');
    await page.getByRole('heading', { name: 'Ozon 选品到上架' }).waitFor();
    if (width < 768) {
      await runView('审阅与回执');
      await outcome.getByText('地区证据匹配', { exact: true }).waitFor();
      assert.equal(await outcome.locator('time').getAttribute('datetime'), '2026-11-23T11:00:00Z');
      await retroInput.fill(JSON.stringify(customRetro));
      await retroSubmit.click();
      await retroResult.getByText(/批次 CUSTOM-RETRO/).waitFor();
      assert.ok((await retroSubmit.boundingBox()).height >= 44, 'retrospect submit touch target');
      await retroResult.screenshot({ path: path.join(output, 'ozon-retro-result-390-dark.png') });
    }
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1);
    assert.equal(overflow, false, width + '/' + appearance + ' horizontal overflow');
    await page.screenshot({ path: path.join(output, 'ozon-wizard-' + width + '-' + appearance + '.png'), fullPage: true });
  }
  checks.push('1440px light and 390px dark render without horizontal overflow');

  // Scenario 5a: the whole verification runs from the keyboard alone.
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
  await page.goto(origin + '/workspace?tab=ozon-wizard');
  await page.getByRole('heading', { name: 'Ozon 选品到上架' }).waitFor();
  await page.getByRole('button', { name: '核验台', exact: true }).focus();
  await page.keyboard.press('Enter');
  await page.getByRole('button', { name: '填入合成示例', exact: true }).focus();
  await page.keyboard.press('Enter');
  const input = page.locator('#ozon-input-verify');
  await input.focus();
  assert.equal(await input.inputValue().then(value => value.length > 100), true, 'sample did not fill the textarea');
  await page.getByRole('button', { name: '运行检查', exact: true }).focus();
  await page.keyboard.press('Enter');
  await page.getByText('外部发布按钮：已禁用').waitFor();
  assert.ok(await page.getByText('外部发布按钮：已禁用').count());
  checks.push('the verification view is operable from the keyboard alone with reduced motion');

  // Scenario 5b: a repeated receipt never disturbs the draft, focus or scroll position.
  const marker = '{"note":"正在编辑的草稿不要被回执覆盖"}';
  await input.focus();
  await page.keyboard.press('ControlOrMeta+A');
  await page.keyboard.type(marker, { delay: 1 });
  await page.getByRole('button', { name: '运行检查', exact: true }).focus();
  const before = await page.evaluate(() => ({ y: window.scrollY, active: document.activeElement?.id || document.activeElement?.textContent || '' }));
  await page.keyboard.press('Enter');
  await page.getByRole('alert').waitFor({ state: 'visible' }).catch(() => {});
  await page.waitForFunction(() => !!document.querySelector('.r-oz-outcome .r-oz-summary, .r-oz-outcome .r-empty'));
  const after = await page.evaluate(() => ({ value: document.querySelector('#ozon-input-verify')?.value, y: window.scrollY, active: document.activeElement?.id || document.activeElement?.textContent || '' }));
  assert.equal(after.value, marker, 'a repeated receipt overwrote the draft');
  assert.equal(after.active, before.active, 'a repeated receipt moved focus');
  assert.equal(after.y, before.y, 'a repeated receipt scrolled the page');
  // A rejected receipt must surface a distinct next step without eating the draft.
  assert.equal(await page.locator('.alert.error').count(), 1, 'a rejected receipt must surface one explicit error');
  assert.match(await page.locator('.alert.error').innerText(), /核验未通过|字段缺失/);
  checks.push('a repeated receipt keeps the draft, focus and scroll position');
  await page.getByRole('button', { name: '填入合成示例', exact: true }).focus();
  await page.keyboard.press('Enter');
  await page.getByRole('button', { name: '运行检查', exact: true }).focus();
  await page.keyboard.press('Enter');
  await page.getByText('外部发布按钮：已禁用').waitFor();
  assert.equal(await page.locator('.alert.error').count(), 0, 'a corrected receipt must clear the previous error');

  assert.deepEqual(external, []);
  assert.deepEqual(errors, []);
  assert.ok(calls.every(name => !['commerce_listing_submission_submit','commerce_listing_action_submit','commerce_task_create','commerce_copilot_send','commerce_agent_start'].includes(name)));
  await writeFile(path.join(output, 'ozon-wizard-browser.json'), JSON.stringify({ checks, errors, external, calls, read_only: true, store_writes: 0 }, null, 2));
  console.log(JSON.stringify({ passed: checks.length, errors: errors.length, calls: calls.length }));
} catch (error) {
  await writeFile(path.join(output, 'failure.json'), JSON.stringify({ error: String(error), calls, errors, external,
    body: page ? (await page.locator('body').innerText().catch(() => '')).slice(-4000) : '' }, null, 2));
  if (page) await page.screenshot({ path: path.join(output, 'failure.png'), fullPage: true });
  throw error;
} finally {
  await browser?.close();
  if (server.exitCode === null) server.kill('SIGTERM');
  await ended;
}
