// Isolated real-browser candidate-to-SKU identity mapping. Synthetic data only.
import assert from 'node:assert/strict';
import { access, mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { tmpdir, homedir } from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { pathToFileURL } from 'node:url';

const root = path.dirname(path.dirname(path.dirname(import.meta.filename)));
const output = path.resolve(process.env.QA_OUTPUT_DIR || path.join(root, '.commerce-state/verification/product-identity-ui'));
await mkdir(output, { recursive: true });
let playwright;
try {
  playwright = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
} catch {
  for (const entry of await readdir(path.join(homedir(), '.npm/_npx')).catch(() => [])) {
    try {
      playwright = await import(pathToFileURL(path.join(homedir(), '.npm/_npx', entry, 'node_modules/playwright/index.mjs')).href);
      break;
    } catch {}
  }
}
assert.ok(playwright, 'Use the existing Playwright installation or PLAYWRIGHT_MODULE.');
const state = await mkdtemp(path.join(tmpdir(), 'phone-lab-product-identity-'));
const listener = net.createServer();
await new Promise(resolve => listener.listen(0, '127.0.0.1', resolve));
const port = listener.address().port;
await new Promise(resolve => listener.close(resolve));
const origin = `http://127.0.0.1:${port}`;
const authorization = ['Bearer', 'synthetic-workbench-preview'].join(' ');
const child = spawn(process.env.COMMERCE_PYTHON || 'python3', [path.join(root, 'commerce/qa/react_workbench_fixture.py')], {
  cwd: root,
  env: { ...process.env, COMMERCE_STATE: state, COMMERCE_PORT: String(port), COMMERCE_QA_PRODUCT_IDENTITY: '1' },
  stdio: ['ignore', 'ignore', 'pipe'],
});
let stderr = '';
child.stderr.on('data', chunk => stderr += chunk.toString());
const report = {
  schema: 'product-identity-browser-v1',
  scope: 'Isolated synthetic candidate and inventory across product workspace, pipeline and store operations; Chromium only',
  completed: false,
  sourceStable: false,
  errors: [],
  external: [],
  tools: [],
  checks: [],
  sourceSha256: null,
  startHashes: {},
  endHashes: {},
  externalExecutionAllowed: false,
};
const fingerprint = async () => Object.fromEntries(await Promise.all(
  [
    'commerce/web/product-workspace.bundle.js',
    'commerce/web/product-workspace.bundle.css',
    'commerce/web/workbench.sources.json',
    'commerce/ui/build.py',
  ].map(async name => [name, createHash('sha256').update(await readFile(path.join(root, name))).digest('hex')]),
));
let browser;
try {
  for (let index = 0; index < 100; index++) {
    if (child.exitCode !== null) throw Error(`Fixture exited: ${stderr}`);
    try {
      if ((await fetch(origin + '/v1/health', { headers: { authorization } })).ok) break;
    } catch {}
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  const fixture = JSON.parse(await readFile(path.join(state, 'fixture.json'), 'utf8'));
  assert.ok(fixture.candidate_id && fixture.target_case_id);
  report.startHashes = await fingerprint();
  report.sourceSha256 = report.startHashes['commerce/web/workbench.sources.json'];
  let executablePath = process.env.CHROME_PATH;
  if (!executablePath) {
    try {
      await access('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome');
      executablePath = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
    } catch {}
  }
  browser = await playwright.chromium.launch({
    headless: true,
    ...(executablePath ? { executablePath } : {}),
    args: ['--use-mock-keychain', '--password-store=basic'],
  });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  await context.route('**/*', route => {
    const url = route.request().url();
    if (url.startsWith(origin + '/') || /^(data|blob|about):/.test(url)) return route.continue();
    report.external.push(new URL(url).origin);
    return route.abort();
  });
  const page = await context.newPage();
  page.on('pageerror', error => report.errors.push(error.message));
  page.on('request', request => {
    if (!request.url().endsWith('/v1/invoke')) return;
    try { report.tools.push(JSON.parse(request.postData() || '{}').tool); } catch {}
  });
  await page.goto(origin + '/login?token=synthetic-workbench-preview');
  await page.goto(origin + `/product-workspace?case_id=${fixture.candidate_id}`);
  await page.locator('.pw-object-header').waitFor();
  const card = page.locator('.pw-identity-card');
  await card.waitFor();
  assert.equal(await card.getAttribute('data-identity-status'), 'unmapped');
  assert.match(await card.innerText(), /不会按标题自动匹配库存/);
  report.checks.push({ name: 'candidate_unmapped_gap_rendered', passed: true });

  const readSource = async () => {
    await page.locator('[data-pw-action=more]').click();
    await page.getByRole('button', { name: '来源与版本', exact: true }).click();
    const value = (await page.locator('.pw-source-detail code').innerText()).trim();
    await page.locator('.dialog .dialog-actions [data-action=close]').click();
    return value;
  };
  const sourceBefore = await readSource();

  await card.getByRole('button', { name: '关联真实商品 / SKU', exact: true }).click();
  await page.getByRole('dialog').getByRole('heading', { name: '关联真实商品 / SKU', exact: true }).waitFor();
  await page.locator('#pw-identity-target').selectOption(fixture.target_case_id);
  const targetCodes = page.locator('.pw-identity-target code');
  const targetStore = (await targetCodes.nth(0).innerText()).trim();
  const targetSku = (await targetCodes.nth(1).innerText()).trim();
  assert.match(targetStore, /./);
  assert.match(targetSku, /./);
  await page.locator('#pw-identity-variant').fill('合成蓝色 / 30 cm');
  await page.locator('#pw-identity-evidence').fill('synthetic:store-sku-evidence');
  await page.locator('#pw-identity-confirm').check();
  await page.getByRole('button', { name: '保存身份关联并读回', exact: true }).click();
  await page.locator('.pw-identity-card[data-identity-status=active]').waitFor();
  assert.equal(await page.locator('.pw-identity-card').getAttribute('data-identity-revision'), '1');
  assert.match(await page.locator('.pw-identity-card').innerText(), new RegExp(targetSku.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
  report.checks.push({ name: 'exact_inventory_target_saved_and_read_back', passed: true });

  await page.waitForFunction(() => document.querySelector('.pw-identity-card')?.getAttribute('data-identity-stale-forms')?.split(',').includes('plan'));
  assert.match(await card.getAttribute('data-identity-stale-forms'), /plan/);
  const sourceAfterMapping = await readSource();
  assert.notEqual(sourceAfterMapping, sourceBefore);
  report.checks.push({ name: 'mapping_changes_workspace_source_and_invalidates_plan', passed: true });

  await page.locator('.pw-identity-card').getByRole('button', { name: '修改关联', exact: true }).click();
  await page.locator('#pw-identity-target').selectOption(fixture.target_case_id);
  await page.locator('#pw-identity-variant').fill('合成蓝色 / 40 cm / 双杯');
  await page.locator('#pw-identity-evidence').fill('synthetic:store-sku-evidence-v2');
  await page.locator('#pw-identity-confirm').check();
  await page.getByRole('button', { name: '保存身份关联并读回', exact: true }).click();
  await page.waitForFunction(() => document.querySelector('.pw-identity-card')?.getAttribute('data-identity-revision') === '2');
  assert.match(await page.locator('.pw-identity-card').innerText(), /双杯/);
  const sourceAfterRevision = await readSource();
  assert.notEqual(sourceAfterRevision, sourceAfterMapping);
  report.checks.push({ name: 'mapping_revision_saved_as_new_source_version', passed: true });
  await page.screenshot({ path: path.join(output, 'identity-active-1440-light.png'), fullPage: false });

  const entry = await context.newPage();
  entry.on('pageerror', error => report.errors.push(error.message));
  entry.on('request', request => {
    if (!request.url().endsWith('/v1/invoke')) return;
    try { report.tools.push(JSON.parse(request.postData() || '{}').tool); } catch {}
  });
  await entry.goto(origin + '/workspace?tab=pipeline&demo=true');
  await entry.getByRole('heading', { name: '商品管线', exact: false, level: 1 }).waitFor();
  const pipelineCandidate = entry.locator('.r-pipeline-card[data-identity-state=active]').filter({hasText:'合成候选 · 便携式榨汁机'}).first();
  await pipelineCandidate.waitFor();
  assert.match(await pipelineCandidate.innerText(), new RegExp(targetSku.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
  await entry.getByRole('group', { name: '显示方式' }).getByRole('button', { name: '列表', exact: true }).click();
  const pipelineRow = entry.getByRole('table', { name: '商品管线列表' }).locator('tr[data-identity-state=active]').filter({hasText:'合成候选 · 便携式榨汁机'});
  await pipelineRow.waitFor();
  assert.match(await pipelineRow.innerText(), /已关联真实 SKU/);
  await entry.screenshot({ path: path.join(output, 'pipeline-identity-1440-light.png'), fullPage: false });

  await entry.goto(origin + '/workspace?tab=store-ops&demo=true');
  await entry.getByRole('heading', { name: '日常运营', exact: false, level: 1 }).waitFor();
  const storeCandidate = entry.locator('.r-store-workbench li[data-identity-state=active]').filter({hasText:'合成候选 · 便携式榨汁机'}).first();
  await storeCandidate.waitFor();
  assert.match(await storeCandidate.innerText(), new RegExp(targetStore.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
  assert.match(await storeCandidate.innerText(), /查看商品身份/);
  await entry.screenshot({ path: path.join(output, 'store-identity-1440-light.png'), fullPage: false });
  report.checks.push({ name: 'pipeline_and_store_show_same_exact_identity', passed: true });

  await page.locator('.pw-identity-card').getByRole('button', { name: '撤回关联', exact: true }).click();
  await page.locator('#pw-identity-reason').fill('合成验收：纠正错误候选关联');
  await page.locator('#pw-identity-confirm').check();
  await page.getByRole('button', { name: '确认撤回并读回', exact: true }).click();
  await page.locator('.pw-identity-card[data-identity-status=withdrawn]').waitFor();
  assert.equal(await page.locator('.pw-identity-card').getAttribute('data-identity-revision'), '3');
  assert.match(await page.locator('.pw-identity-card').innerText(), new RegExp(targetSku.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
  await page.locator('.pw-identity-card details summary').click();
  assert.match(await page.locator('.pw-identity-card').innerText(), /纠正错误候选关联/);
  const sourceAfterWithdraw = await readSource();
  assert.notEqual(sourceAfterWithdraw, sourceAfterRevision);
  report.checks.push({ name: 'withdraw_preserves_target_history_and_changes_source', passed: true });

  await page.reload();
  await page.locator('.pw-identity-card[data-identity-status=withdrawn]').waitFor();
  assert.equal(await page.locator('.pw-identity-card').getAttribute('data-identity-revision'), '3');
  report.checks.push({ name: 'withdrawn_mapping_survives_reload', passed: true });
  const desktopMetrics = await page.evaluate(() => ({ pageWidth: document.documentElement.scrollWidth, viewportWidth: innerWidth }));
  assert.equal(desktopMetrics.pageWidth, desktopMetrics.viewportWidth);
  report.checks.push({ name: 'viewport_1440_light', passed: true });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#pw-theme').selectOption('dark');
  await page.waitForFunction(() => document.documentElement.dataset.resolvedTheme === 'dark');
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await page.locator('.pw-identity-card').scrollIntoViewIfNeeded();
  const narrowMetrics = await page.evaluate(() => ({ pageWidth: document.documentElement.scrollWidth, viewportWidth: innerWidth }));
  assert.equal(narrowMetrics.pageWidth, narrowMetrics.viewportWidth);
  await page.locator('.pw-identity-card').getByRole('button', { name: '重新核对关联', exact: true }).click();
  await page.getByRole('dialog').waitFor();
  const undersized = await page.locator('.pw-identity-card, .pw-identity-dialog').locator('button, input:not([type=checkbox], [type=radio]), select, textarea, summary').evaluateAll(elements => elements
    .filter(element => element.getClientRects().length && element.getBoundingClientRect().height < 44)
    .map(element => ({ tag: element.tagName, id: element.id, text: element.textContent?.trim(), height: element.getBoundingClientRect().height })));
  assert.deepEqual(undersized, []);
  await page.screenshot({ path: path.join(output, 'identity-dialog-390-dark.png'), fullPage: false });
  report.checks.push({ name: 'viewport_390_dark', passed: true });
  report.checks.push({ name: 'narrow_controls_meet_44px', passed: true });

  for (const tool of ['commerce_product_identity_targets', 'commerce_product_identity_save', 'commerce_product_identity_withdraw']) {
    assert.ok(report.tools.includes(tool), `Missing ${tool}`);
  }
  const forbidden = new Set([
    'commerce_live_sync',
    'commerce_platform_sync',
    'commerce_listing_submission_submit',
    'commerce_listing_action_submit',
    'commerce_message_delivery_prepare',
    'commerce_message_delivery_record_receipt',
    'commerce_ozon_search_terms_refresh',
  ]);
  assert.deepEqual([...new Set(report.tools)].filter(name => forbidden.has(name)), []);
  report.checks.push({ name: 'no_marketplace_or_inventory_write', passed: true });
  assert.deepEqual(report.errors, []);
  assert.deepEqual(report.external, []);
  report.endHashes = await fingerprint();
  report.sourceStable = JSON.stringify(report.startHashes) === JSON.stringify(report.endHashes);
  assert.equal(report.sourceStable, true);
  report.completed = true;
} catch (error) {
  report.fatal = error.stack || error.message || String(error);
} finally {
  await browser?.close();
  child.kill();
  await rm(state, { recursive: true, force: true });
  await writeFile(path.join(output, 'product-identity-browser.json'), JSON.stringify(report, null, 2) + '\n');
}
console.log(JSON.stringify({ completed: report.completed, checks: report.checks.length, screenshots: 4 }));
if (!report.completed) {
  console.error(report.fatal || 'Product identity browser acceptance failed');
  process.exitCode = 1;
}
