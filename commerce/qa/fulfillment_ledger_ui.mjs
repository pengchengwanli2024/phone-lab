// Isolated real-browser fulfillment ledger. Synthetic evidence only; no carrier write.
import assert from 'node:assert/strict';
import { access, mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { tmpdir, homedir } from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { pathToFileURL } from 'node:url';

const root = path.dirname(path.dirname(path.dirname(import.meta.filename)));
const output = path.resolve(process.env.QA_OUTPUT_DIR || path.join(root, '.commerce-state/verification/fulfillment-ui'));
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
const state = await mkdtemp(path.join(tmpdir(), 'phone-lab-fulfillment-'));
const listener = net.createServer();
await new Promise(resolve => listener.listen(0, '127.0.0.1', resolve));
const port = listener.address().port;
await new Promise(resolve => listener.close(resolve));
const origin = `http://127.0.0.1:${port}`;
const authorization = ['Bearer', 'synthetic-workbench-preview'].join(' ');
const child = spawn(process.env.COMMERCE_PYTHON || 'python3', [path.join(root, 'commerce/qa/react_workbench_fixture.py')], {
  cwd: root,
  env: { ...process.env, COMMERCE_STATE: state, COMMERCE_PORT: String(port) },
  stdio: ['ignore', 'ignore', 'pipe'],
});
let stderr = '';
child.stderr.on('data', chunk => stderr += chunk.toString());
const report = {
  scope: 'Isolated synthetic fulfillment evidence; current shared UI; Chromium only',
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
  ['commerce/web/workbench.bundle.js', 'commerce/web/workbench.sources.json', 'commerce/ui/build.py'].map(async name => [
    name,
    createHash('sha256').update(await readFile(path.join(root, name))).digest('hex'),
  ]),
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
  await readFile(path.join(state, 'fixture.json'), 'utf8');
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
  const invokeTool = (tool, args) => page.evaluate(async ({ tool, args }) => {
    const response = await fetch('/v1/invoke', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ tool, arguments: args, client: 'browser' }),
    });
    const value = await response.json();
    if (!response.ok) throw Error(tool + ': ' + JSON.stringify(value));
    return value;
  }, { tool, args });
  const preview = await invokeTool('commerce_order_import_preview', {
    filename: 'synthetic-fulfillment.csv',
    content: 'order_id,line_id,sku,order_date,quantity,unit_price,currency\nSYN-F1,1,SYN-A,2026-12-01,2,12.50,CNY\n',
    scope: { platform: 'ozon', store_ref: 'synthetic-store', market: 'RU' },
    synthetic: true,
    field_mapping: Object.fromEntries(['order_id','line_id','sku','order_date','quantity','unit_price','currency'].map(key => [key, key])),
    idempotency_key: 'fulfillment-branch-preview',
  });
  await invokeTool('commerce_order_import_confirm', {
    batch_id: preview.id,
    expected_sha256: preview.sha256,
    confirmed: true,
    idempotency_key: 'fulfillment-branch-confirm',
  });
  const importedOrderId = `${preview.preview[0].record.order_id}:${preview.preview[0].record.line_id}`;
  const orderContext = (await invokeTool('commerce_order_support_prepare', {
    demo: true,
    platform: 'ozon',
    store_id: 'synthetic-store',
    market: 'RU',
    order_id: importedOrderId,
    import_batch_id: preview.id,
  })).context;
  const linkedTask = await invokeTool('commerce_task_create', {
    kind: 'analysis',
    input: {
      title: 'Synthetic order fulfillment task',
      source_context: {
        ...orderContext,
        entity_kind: 'order',
        entity_id: orderContext.order.id,
      },
    },
    idempotency_key: 'fulfillment-linked-task',
  });
  await page.goto(origin + '/workspace?tab=order-imports&demo=true');
  await page.locator('.r-page').getByRole('heading', { name: '订单导入', exact: true }).waitFor();
  await page.getByRole('button', { name: /synthetic-fulfillment\.csv/ }).click();
  await page.getByRole('button', { name: '规划履约', exact: true }).first().waitFor();
  await page.getByRole('button', { name: '规划履约', exact: true }).first().click();
  const fulfillmentDialog = page.getByRole('dialog', { name: /规划履约/ });
  await fulfillmentDialog.waitFor();
  await fulfillmentDialog.locator('[name="warehouse-0"]').waitFor();
  await fulfillmentDialog.locator(`datalist option[value="${linkedTask.id}"]`).waitFor({ state: 'attached' });
  assert.equal(await page.evaluate(() => document.activeElement?.getAttribute('name')), 'warehouse-0');
  report.checks.push({ name: 'order_fulfillment_dialog_initial_focus', passed: true });
  report.checks.push({ name: 'exact_order_task_candidate_loaded', passed: true });
  await fulfillmentDialog.getByRole('button', { name: '填入合成示例', exact: true }).click();
  await fulfillmentDialog.getByLabel('关联原任务（选填）').fill(linkedTask.id);
  await fulfillmentDialog.getByText('包裹合计 2 / 订单 2', { exact: true }).waitFor();
  await page.screenshot({ path: path.join(output, 'order-fulfillment-form-1440-light.png'), fullPage: false });
  await fulfillmentDialog.getByRole('button', { name: '建立履约分支', exact: true }).click();
  const branchPlan = fulfillmentDialog.getByRole('region', { name: '履约分支计划' });
  await branchPlan.waitFor();
  assert.match(await branchPlan.innerText(), /库存分支/);
  assert.match(await branchPlan.innerText(), /采购尾单/);
  assert.match(await branchPlan.innerText(), /未预留库存/);
  assert.match(await branchPlan.innerText(), new RegExp(linkedTask.id));
  assert.match(page.url(), /fulfillment_plan_id=fulfillment_plan_/);
  report.checks.push({ name: 'order_row_creates_explicit_stock_and_purchase_branches', passed: true });
  await branchPlan.scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(output, 'order-fulfillment-plan-1440-light.png'), fullPage: false });
  const planUrl = page.url();
  await fulfillmentDialog.getByRole('button', { name: '关闭弹窗', exact: true }).click();
  await fulfillmentDialog.waitFor({ state: 'detached' });
  await page.goto(planUrl);
  const reloadedDialog = page.getByRole('dialog', { name: '读取履约分支' });
  await reloadedDialog.waitFor();
  await reloadedDialog.getByRole('region', { name: '履约分支计划' }).waitFor();
  assert.match(await reloadedDialog.innerText(), /PACKAGE-1/);
  assert.match(await reloadedDialog.innerText(), /PACKAGE-2/);
  report.checks.push({ name: 'order_fulfillment_plan_survives_reload', passed: true });
  const planId = new URL(planUrl).searchParams.get('fulfillment_plan_id');
  const savedPlan = await invokeTool('commerce_order_fulfillment_get', { plan_id: planId });
  const cargo = {
    platform: 'ozon', store_id: 'synthetic-store', market: 'RU', synthetic: true, warehouse: '测试实发仓',
    sku: 'SYN-A', carrier_ref: '测试承运商', expected_quantity: 1, shipped_date: '2025-01-01', as_of: '2025-01-25',
    events: [], claims: [],
  };
  const receipt = (ref, state, source, overrides = {}) => ({
    ...cargo, shipment_ref: ref, tracking_ref: 'TRACK-' + ref, source_ref: source,
    milestones: [{ type: state, event_date: '2025-01-20', source_ref: source }], ...overrides,
  });
  const saveShipment = (data, idempotency_key, extras = {}) => invokeTool('commerce_fulfillment_save', {
    data, confirmed: true, idempotency_key, ...extras,
  });
  const original = await saveShipment(receipt('FX-P1', 'exception', '一号包裹原异常凭据'), 'fx-p1-old');
  const second = await saveShipment(receipt('FX-P2', 'delivered', '二号包裹原签收凭据'), 'fx-p2');
  const foreign = await saveShipment(receipt('FX-OTHER', 'delivered', '外店测试凭据', { store_id: 'other' }), 'fx-other');
  const canonical = reloadedDialog.getByRole('region', { name: '履约分支计划' });
  const firstEvidence = canonical.locator('.r-of-packages > ul > li').filter({ hasText: 'PACKAGE-1' }).locator('.r-of-package-evidence');
  const secondEvidence = canonical.locator('.r-of-packages > ul > li').filter({ hasText: 'PACKAGE-2' }).locator('.r-of-package-evidence');
  const openEvidence = async panel => {
    const trigger = panel.locator(':scope > summary');
    await trigger.focus();
    await trigger.press('Enter');
    await panel.getByLabel('选择货件凭据').waitFor();
    assert.equal(await trigger.evaluate(element => document.activeElement === element), true);
  };
  const linkEvidence = async (panel, item, revision) => {
    await panel.getByLabel('选择货件凭据').selectOption(item.id);
    const button = panel.getByRole('button', { name: '保存凭据关联', exact: true });
    assert.equal(await button.isEnabled(), false);
    await panel.getByRole('checkbox', { name: '我确认此货件修订属于当前包裹' }).check();
    await button.press('Enter');
    await panel.getByText(`已关联修订 ${revision}`, { exact: true }).waitFor();
  };
  await openEvidence(firstEvidence);
  assert.equal(await firstEvidence.locator(`option[value="${foreign.id}"]`).count(), 0);
  await linkEvidence(firstEvidence, original, 1);
  await openEvidence(secondEvidence);
  assert.equal(await secondEvidence.locator(`option[value="${original.id}"]`).count(), 0);
  await linkEvidence(secondEvidence, second, 1);
  const readEvidence = args => invokeTool('commerce_order_fulfillment_evidence', {
    plan_id: planId, demo: true, ...args,
  });
  const initial = await readEvidence({});
  assert.equal(initial.plan_sha256, savedPlan.sha256);
  assert.deepEqual(initial.items.map(item => item.latest.shipment.state), ['exception', 'delivered']);
  assert.ok(initial.items.every(item => item.latest.order_record_sha256 === savedPlan.order.record_sha256));
  const delivery = await saveShipment(receipt('FX-P1', 'delivered', '一号包裹后续签收凭据'), 'fx-p1-new', {
    record_id: original.id, expected_revision: 1,
  });
  await page.goto(planUrl);
  await reloadedDialog.waitFor();
  await openEvidence(firstEvidence);
  await firstEvidence.getByText(/货件有新修订/).waitFor();
  await firstEvidence.getByText('凭据来源 一号包裹原异常凭据', { exact: true }).waitFor();
  await linkEvidence(firstEvidence, delivery, 2);
  const packageHistory = firstEvidence.locator('.r-of-history');
  await packageHistory.locator('summary').press('Enter');
  await packageHistory.getByText('凭据来源 一号包裹原异常凭据', { exact: true }).waitFor();
  await packageHistory.getByText(original.document_sha256, { exact: true }).waitFor();
  const archived = await readEvidence({ package_ref: 'PACKAGE-1', binding_revision: 1 });
  assert.deepEqual(archived.items[0].latest, initial.items[0].latest);
  const refreshed = await readEvidence({});
  assert.deepEqual(refreshed.items[1].latest, initial.items[1].latest);
  report.checks.push({ name: 'exact_split_package_links_survive_with_original_receipt', passed: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#react-theme').selectOption('dark');
  await page.waitForFunction(() => !document.querySelector('#react-theme')?.disabled);
  const branchNarrow = await page.evaluate(() => ({
    pageWidth: document.documentElement.scrollWidth,
    viewportWidth: innerWidth,
    dialogWidth: document.querySelector('.r-dialog')?.scrollWidth || 0,
    dialogClient: document.querySelector('.r-dialog')?.clientWidth || 0,
  }));
  assert.equal(branchNarrow.pageWidth, branchNarrow.viewportWidth);
  assert.ok(branchNarrow.dialogWidth <= branchNarrow.dialogClient + 1);
  const branchUndersized = await reloadedDialog.locator('button, input:not([type="checkbox"]), select, textarea, summary').evaluateAll(elements => elements.filter(element => element.getClientRects().length && element.getBoundingClientRect().height < 44).map(element => ({ tag: element.tagName, text: element.textContent?.trim(), height: element.getBoundingClientRect().height })));
  assert.deepEqual(branchUndersized, []);
  await packageHistory.locator('summary').scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(output, 'order-fulfillment-plan-390-dark.png'), fullPage: false });
  report.checks.push({ name: 'order_fulfillment_plan_narrow_dark_and_44px', passed: true });
  await reloadedDialog.getByRole('button', { name: '关闭弹窗', exact: true }).click();
  await page.getByRole('button', { name: /synthetic-fulfillment\.csv/ }).click();
  await page.getByRole('button', { name: '规划履约', exact: true }).first().click();
  await fulfillmentDialog.getByRole('button', { name: '填入合成示例', exact: true }).click();
  await fulfillmentDialog.locator('[name="warehouse-0"]').fill('WAREWARE'.repeat(20));
  await fulfillmentDialog.locator('[name="observed-at-0"]').fill('2020-01-01T10:00');
  await fulfillmentDialog.getByRole('button', { name: '建立履约分支', exact: true }).click();
  await branchPlan.getByText('待核对库存', { exact: true }).waitFor();
  assert.match(await branchPlan.getByRole('alert').innerText(), /库存已过期/);
  assert.doesNotMatch(await branchPlan.innerText(), /库存分支|采购尾单/);
  await page.goto(page.url());
  const heldPlan = reloadedDialog.getByRole('region', { name: '履约分支计划' });
  await heldPlan.getByText('待核对库存', { exact: true }).waitFor();
  const heldNotice = heldPlan.getByRole('alert');
  assert.match(await heldNotice.innerText(), /库存已过期/);
  assert.ok(await heldNotice.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
  assert.doesNotMatch(await heldPlan.innerText(), /库存分支|采购尾单/);
  await heldNotice.scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(output, 'order-fulfillment-expired-390-dark.png'), fullPage: false });
  report.checks.push({ name: 'expired_inventory_stays_held_after_reload', passed: true });
  await page.goto(origin + '/workspace?tab=decisions&demo=true');
  const rootPage = page.locator('.r-decision-checks');
  const demoShipment = rootPage.locator('.r-fulfillment-records > li').filter({ hasText: 'DEMO-SHIP' });
  await rootPage.getByRole('heading', { name: '经营决策检查', level: 1 }).waitFor();
  await rootPage.getByRole('group', { name: '检查类型' }).getByRole('button', { name: '货件差异', exact: true }).click();
  await rootPage.getByRole('button', { name: '填入合成示例' }).click();
  const milestones = rootPage.getByLabel('履约里程碑');
  await milestones.fill('type,event_date,source_ref,note\nexception,2025-01-12,示例异常回执,');
  await rootPage.getByRole('button', { name: '检查', exact: true }).click();
  await rootPage.getByRole('region', { name: '检查结果' }).getByText('确认差异', { exact: true }).first().waitFor();
  await rootPage.getByRole('heading', { name: '本地履约账本', level: 2 }).waitFor();
  report.checks.push({ name: 'shipment_check_and_ledger_rendered', passed: true });

  await rootPage.getByText('我已核对当前货件范围、运单、里程碑、收货差异和来源；保存只建立本地记录。', { exact: true }).locator('..').getByRole('checkbox').check();
  await rootPage.getByRole('button', { name: '保存履约记录', exact: true }).click();
  await rootPage.getByText('已保存 DEMO-SHIP 修订 1', { exact: false }).waitFor();
  await demoShipment.getByText('物流异常', { exact: true }).waitFor();
  assert.equal(await rootPage.getByText('已揽收', { exact: false }).count(), 0);
  const [originalShipment] = (await invokeTool('commerce_fulfillment_list', { scope: { synthetic: true, shipment_ref: 'DEMO-SHIP' } })).items;
  assert.equal(originalShipment.state, 'exception');
  report.checks.push({ name: 'local_record_saved_with_confirmation', passed: true });
  await page.screenshot({ path: path.join(output, 'fulfillment-saved-1440-light.png'), fullPage: false });

  await demoShipment.getByRole('button', { name: '载入并检查', exact: true }).click();
  await rootPage.getByText('已载入 DEMO-SHIP', { exact: false }).waitFor();
  await milestones.fill('type,event_date,source_ref,note\ndispatched,2025-01-01,示例出库回执,\npicked_up,2025-01-02,示例揽收回执,\nin_transit,2025-01-03,示例承运商轨迹,\nexception,2025-01-12,示例异常回执,\ndelivered,2025-01-18,示例签收回执,');
  await rootPage.getByRole('button', { name: '检查', exact: true }).click();
  await rootPage.getByRole('region', { name: '检查结果' }).getByText('确认差异', { exact: true }).first().waitFor();
  report.checks.push({ name: 'record_loaded_exact_revision', passed: true });
  await rootPage.getByText('我已核对当前货件范围、运单、里程碑、收货差异和来源；保存只建立本地记录。', { exact: true }).locator('..').getByRole('checkbox').check();
  await rootPage.getByRole('button', { name: '保存履约修订', exact: true }).click();
  await rootPage.getByText('已保存 DEMO-SHIP 修订 2', { exact: false }).waitFor();
  await demoShipment.getByText('已送达', { exact: true }).waitFor();
  report.checks.push({ name: 'delivery_milestone_saved_as_revision', passed: true });

  await page.reload();
  await page.locator('.r-decision-checks').waitFor();
  await page.getByRole('group', { name: '检查类型' }).getByRole('button', { name: '货件差异', exact: true }).click();
  await page.getByRole('heading', { name: '本地履约账本', level: 2 }).waitFor();
  await demoShipment.getByText('已送达', { exact: true }).waitFor();
  assert.match(await demoShipment.innerText(), /修订 2/);
  report.checks.push({ name: 'record_survives_reload', passed: true });
  const history = demoShipment.locator('.r-fulfillment-history');
  const historyTrigger = history.locator('summary');
  await historyTrigger.focus();
  await historyTrigger.press('Enter');
  await history.getByRole('status').getByText(/历史修订 1 · 物流异常/).waitFor();
  await history.getByText(/示例异常回执/).waitFor();
  await history.getByText(originalShipment.document_sha256, { exact: true }).waitFor();
  assert.equal(await history.getByText(/示例签收回执/).count(), 0);
  assert.equal(await historyTrigger.evaluate(node => document.activeElement === node), true);
  assert.deepEqual(await invokeTool('commerce_fulfillment_get', {
    record_id: originalShipment.id, revision: 1, synthetic: true,
  }), originalShipment);
  report.checks.push({ name: 'original_exception_revision_read_only_after_delivery', passed: true });
  await page.getByRole('heading', { name: '本地履约账本', level: 2 }).scrollIntoViewIfNeeded();

  const desktopMetrics = await page.evaluate(() => ({
    pageWidth: document.documentElement.scrollWidth,
    viewportWidth: innerWidth,
  }));
  assert.equal(desktopMetrics.pageWidth, desktopMetrics.viewportWidth);
  await page.screenshot({ path: path.join(output, 'fulfillment-reloaded-1440-light.png'), fullPage: false });
  report.checks.push({ name: 'viewport_1440_light', passed: true });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#react-theme').selectOption('dark');
  await page.waitForFunction(() => !document.querySelector('#react-theme')?.disabled);
  await historyTrigger.scrollIntoViewIfNeeded();
  const narrowMetrics = await page.evaluate(() => ({
    pageWidth: document.documentElement.scrollWidth,
    viewportWidth: innerWidth,
  }));
  assert.equal(narrowMetrics.pageWidth, narrowMetrics.viewportWidth);
  const undersized = await page.locator('.r-decision-checks button, .r-decision-checks input:not([type="checkbox"], [type="radio"]), .r-decision-checks select, .r-decision-checks textarea, .r-decision-checks summary').evaluateAll(elements => elements.filter(element => element.getClientRects().length && element.getBoundingClientRect().height < 44).map(element => ({ tag: element.tagName, text: element.textContent?.trim(), height: element.getBoundingClientRect().height })));
  assert.deepEqual(undersized, []);
  await page.screenshot({ path: path.join(output, 'fulfillment-reloaded-390-dark.png'), fullPage: false });
  report.checks.push({ name: 'viewport_390_dark', passed: true });
  report.checks.push({ name: 'narrow_controls_meet_44px', passed: true });

  const savedCurrent = await invokeTool('commerce_fulfillment_save', {
    data: {
      ...originalShipment.scope, synthetic: false,
      shipment_ref: originalShipment.shipment_ref, carrier_ref: originalShipment.carrier_ref,
      tracking_ref: originalShipment.tracking_ref, expected_quantity: originalShipment.expected_quantity,
      shipped_date: originalShipment.shipped_date, as_of: originalShipment.as_of,
      events: originalShipment.shipment_events, claims: originalShipment.claims,
      milestones: [{ type: 'returned', event_date: '2025-01-15', source_ref: '隔离夹具退回凭据' }],
      source_ref: '隔离测试的当前资料货件',
    },
    confirmed: true, idempotency_key: 'fixture-current-mode-same-shipment',
  });
  assert.notEqual(savedCurrent.id, originalShipment.id);
  await page.goto(origin + '/workspace?tab=decisions&demo=false');
  await rootPage.getByRole('group', { name: '检查类型' }).getByRole('button', { name: '货件差异', exact: true }).click();
  const rows = demoShipment;
  await rows.getByText('已退回', { exact: true }).waitFor();
  assert.equal(await rows.count(), 1);
  assert.equal(await rows.getByText('已送达', { exact: true }).count(), 0);
  await rootPage.getByRole('button', { name: '填入合成示例' }).click();
  await rows.getByText('已送达', { exact: true }).waitFor();
  assert.equal(await rows.count(), 1);
  assert.equal(await rows.getByText('已退回', { exact: true }).count(), 0);
  await rootPage.getByRole('button', { name: '清空', exact: true }).click();
  await rows.getByText('已退回', { exact: true }).waitFor();
  assert.equal(await rows.getByText('已送达', { exact: true }).count(), 0);
  report.checks.push({ name: 'same_shipment_stays_separate_between_current_and_synthetic', passed: true });

  assert.ok(report.tools.includes('commerce_fulfillment_save'));
  assert.ok(report.tools.includes('commerce_fulfillment_list'));
  assert.ok(report.tools.includes('commerce_fulfillment_get'));
  assert.ok(report.tools.includes('commerce_order_fulfillment_prepare'));
  assert.ok(report.tools.includes('commerce_order_fulfillment_get'));
  assert.ok(report.tools.includes('commerce_order_fulfillment_tasks'));
  assert.equal(report.tools.filter(name => name === 'commerce_order_fulfillment_attach').length, 3);
  assert.ok(report.tools.includes('commerce_order_fulfillment_evidence'));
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
  report.checks.push({ name: 'no_carrier_or_marketplace_write', passed: true });
  assert.deepEqual(report.errors, []);
  assert.deepEqual(report.external, []);
  report.endHashes = await fingerprint();
  report.sourceStable = JSON.stringify(report.startHashes) === JSON.stringify(report.endHashes);
  assert.equal(report.sourceStable, true);
  report.completed = true;
} finally {
  await browser?.close();
  child.kill();
  await rm(state, { recursive: true, force: true });
  await writeFile(path.join(output, 'fulfillment-browser.json'), JSON.stringify(report, null, 2));
}
console.log(JSON.stringify({ completed: report.completed, checks: report.checks.length, screenshots: 7 }));
