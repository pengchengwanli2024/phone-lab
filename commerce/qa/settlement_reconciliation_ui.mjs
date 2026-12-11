// Isolated real-browser settlement intake and order-line reconciliation.
import assert from 'node:assert/strict';
import { access, mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { tmpdir, homedir } from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { pathToFileURL } from 'node:url';

const root = path.dirname(path.dirname(path.dirname(import.meta.filename)));
const output = path.resolve(process.env.QA_OUTPUT_DIR || path.join(root, '.commerce-state/verification/settlement-ui'));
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
const state = await mkdtemp(path.join(tmpdir(), 'phone-lab-settlement-'));
const listener = net.createServer();
await new Promise(resolve => listener.listen(0, '127.0.0.1', resolve));
const port = listener.address().port;
await new Promise(resolve => listener.close(resolve));
const origin = `http://127.0.0.1:${port}`;
const authorization = ['Bearer', 'synthetic-workbench-preview'].join(' ');
const child = spawn(process.env.COMMERCE_PYTHON || 'python3', [path.join(root, 'commerce/qa/react_workbench_fixture.py')], {
  cwd: root,
  env: { ...process.env, COMMERCE_STATE: state, COMMERCE_PORT: String(port), COMMERCE_QA_SETTLEMENT: '1' },
  stdio: ['ignore', 'ignore', 'pipe'],
});
let stderr = '';
child.stderr.on('data', chunk => stderr += chunk.toString());
const report = {
  schema: 'settlement-reconciliation-browser-v1',
  scope: 'Isolated confirmed order and settlement CSV; local reconciliation only; Chromium only',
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
  currencyConversion: false,
  platformWrites: false,
};
const fingerprint = async () => Object.fromEntries(await Promise.all(
  [
    'commerce/web/workbench.bundle.js',
    'commerce/web/workbench.bundle.css',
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
  assert.deepEqual(fixture.settlement_scope, { platform: 'ozon', store_ref: 'synthetic-store', market: 'RU' });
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
  await page.goto(origin + '/workspace?tab=finance&demo=true');
  await page.getByRole('heading', { name: '财务对账', exact: true, level: 1 }).waitFor();

  await page.getByRole('button', { name: '填入合成示例', exact: true }).click();
  assert.equal(await page.getByLabel('店铺引用').inputValue(), 'synthetic-store');
  const sampleCsv = await page.getByLabel('CSV 内容').inputValue();
  assert.match(sampleCsv, /E7,SYN-1,1,payout/);
  await page.getByRole('button', { name: '预览结算资料', exact: true }).click();
  await page.getByRole('heading', { name: 'synthetic-settlement.csv · 待确认', exact: true }).waitFor();
  const preview = page.getByRole('table', { name: '结算流水预览' });
  assert.equal(await preview.locator('tbody tr').count(), 7);
  assert.match(await page.locator('.r-settlement').innerText(), /有效 7 行/);
  report.checks.push({ name: 'settlement_preview_scoped_and_valid', passed: true });

  const confirmBox = page.getByRole('checkbox', { name: /我已核对店铺范围、金额正负号、币种、隔离行与账单引用/ });
  await confirmBox.check();
  await page.getByRole('button', { name: '确认本机导入', exact: true }).click();
  await page.getByRole('heading', { name: 'synthetic-settlement.csv · 已确认', exact: true }).waitFor();
  assert.match(await page.locator('.r-settlement').innerText(), /已新增 7 行/);
  report.checks.push({ name: 'explicit_confirmation_saved_exact_batch', passed: true });

  await page.getByRole('button', { name: '运行对账', exact: true }).click();
  await page.getByRole('heading', { name: '对账结果 · RECONCILED', exact: true }).waitFor();
  const result = page.locator('.r-settlement');
  assert.match(await result.innerText(), /订单、成本与回款在当前已导入资料内已对齐/);
  assert.match(await result.innerText(), /已对齐/);
  assert.match(await result.innerText(), /22\.00/);
  await page.screenshot({ path: path.join(output, 'settlement-reconciled-1440-light.png'), fullPage: false });
  report.checks.push({ name: 'complete_evidence_reconciled', passed: true });
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('button', { name: '导出订单对账单', exact: true }).click(),
  ]);
  const statementPath = path.join(output, 'settlement-statement.json');
  await download.saveAs(statementPath);
  const statement = JSON.parse(await readFile(statementPath, 'utf8'));
  assert.equal(statement.schema, 'commerce-settlement-statement-v1');
  assert.equal(statement.reconciliation.status, 'RECONCILED');
  assert.equal(statement.batch.scope.store_ref, 'synthetic-store');
  assert.equal(statement.reconciliation.orders[0].order_id, 'SYN-1');
  assert.equal(Object.hasOwn(statement.batch, 'content'), false);
  assert.equal(Object.hasOwn(statement.batch, 'csv_text'), false);
  report.checks.push({ name: 'order_statement_export_read_only', passed: true });

  await page.getByRole('button', { name: '保存对账版本', exact: true }).click();
  await page.getByText('对账版本 1 已保存。', { exact: true }).waitFor();
  await page.getByRole('button', { name: '查看版本 1', exact: true }).click();
  await page.getByRole('heading', { name: '对账历史版本 1 · RECONCILED', exact: true }).waitFor();
  const firstArchiveDownload = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('button', { name: '导出历史对账单', exact: true }).click(),
  ]);
  const firstArchive = await readFile(await firstArchiveDownload[0].path(), 'utf8');
  const firstReport = JSON.parse(firstArchive);
  assert.equal(firstReport.report.version, 1);
  assert.deepEqual(firstReport.reconciliation, statement.reconciliation);

  const partial = [
    'entry_id,order_id,line_id,category,occurred_at,amount,currency,document_ref,description',
    'P1,SYN-1,1,sale,2026-11-03T10:00:00+00:00,25.00,CNY,STMT-P,平台销售',
    'P2,SYN-1,1,commission,2026-11-03T10:00:00+00:00,-2.00,CNY,STMT-P,佣金',
  ].join('\n');
  await page.getByLabel('文件名').fill('partial-settlement.csv');
  await page.getByLabel('店铺引用').fill('empty-settlement-store');
  await page.getByLabel('CSV 内容').fill(partial);
  await page.getByRole('button', { name: '预览结算资料', exact: true }).click();
  await page.getByRole('heading', { name: 'partial-settlement.csv · 待确认', exact: true }).waitFor();
  await page.getByRole('checkbox', { name: /我已核对店铺范围、金额正负号、币种、隔离行与账单引用/ }).check();
  await page.getByRole('button', { name: '确认本机导入', exact: true }).click();
  await page.getByRole('heading', { name: 'partial-settlement.csv · 已确认', exact: true }).waitFor();
  await page.getByRole('button', { name: '运行对账', exact: true }).click();
  await page.getByRole('heading', { name: '对账结果 · HOLD', exact: true }).waitFor();
  assert.match(await page.locator('.r-settlement').innerText(), /尚未提供实际回款流水/);
  assert.match(await page.locator('.r-settlement').innerText(), /当前店铺范围内没有已确认订单/);
  await page.screenshot({ path: path.join(output, 'settlement-hold-1440-light.png'), fullPage: false });
  report.checks.push({ name: 'missing_evidence_kept_hold', passed: true });

  const accrual = partial + '\n' + [
    'A1,SYN-1,1,platform_accrual,2026-11-03,100.00,RUB,DAILY-RUB,平台净应计',
    'A2,SYN-1,1,platform_accrual,2026-11-04,-2.50,RUB,DAILY-RUB,调整',
    'A3,SYN-1,1,platform_accrual,2026-11-30,22.00,CNY,MONTH-CNY,月报',
  ].join('\n');
  await page.getByLabel('文件名').fill('accrual-settlement.csv');
  await page.getByLabel('店铺引用').fill('synthetic-accrual-store');
  await page.getByLabel('CSV 内容').fill(accrual);
  await page.getByRole('button', { name: '预览结算资料', exact: true }).click();
  await page.getByRole('heading', { name: 'accrual-settlement.csv · 待确认', exact: true }).waitFor();
  await confirmBox.check();
  await page.getByRole('button', { name: '确认本机导入', exact: true }).click();
  await page.getByRole('heading', { name: 'accrual-settlement.csv · 已确认', exact: true }).waitFor();
  await page.getByRole('button', { name: '运行对账', exact: true }).click();
  await page.getByRole('heading', { name: '对账结果 · HOLD', exact: true }).waitFor();
  const evidence = page.getByText(/97\.50 RUB.*DAILY-RUB/);
  await evidence.waitFor();
  assert.match(await page.getByRole('table', {name:'订单行对账结果'}).innerText(), /23\.00\s+待补证/);
  assert.doesNotMatch(await page.getByRole('table', {name:'按币种汇总'}).innerText(), /97\.50/);
  await page.setViewportSize({ width: 390, height: 844 });
  assert.ok(await evidence.isVisible());
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth),390);
  const [accrualDownload] = await Promise.all([
    page.waitForEvent('download'),page.getByRole('button', {name:'导出订单对账单',exact:true}).click(),
  ]);
  const accrualStatement=JSON.parse(await readFile(await accrualDownload.path(),'utf8'));
  const accrualResult=accrualStatement.reconciliation;
  assert.equal(accrualResult.orders[0].actual_contribution,null);
  assert.equal(accrualResult.summary_by_currency[0].payout_total,null);
  assert.equal(accrualResult.platform_accruals.length,2);
  const mcp=await new Promise((resolve,reject)=>{
    const adapter=spawn(process.env.COMMERCE_PYTHON||'python3',[path.join(root,'commerce/mcp_server.py'),'codex'],{
      env:{...process.env,COMMERCE_STATE:state,COMMERCE_PORT:String(port)},stdio:['pipe','pipe','pipe'],timeout:20000,
    });
    let response='',diagnostic='';
    adapter.stdout.on('data',x=>response+=x);adapter.stderr.on('data',x=>diagnostic+=x);
    adapter.on('error',reject);adapter.on('close',code=>code?reject(Error(diagnostic||'MCP reconciliation failed')):resolve(response.trim().split('\n').map(JSON.parse)));
    adapter.stdin.end([
      {jsonrpc:'2.0',id:1,method:'initialize',params:{protocolVersion:'2025-11-25'}},
      {jsonrpc:'2.0',id:2,method:'tools/call',params:{name:'commerce_settlement_reconcile',arguments:{batch_id:accrualStatement.batch.id}}},
    ].map(x=>JSON.stringify(x)).join('\n')+'\n');
  });
  assert.deepEqual(mcp[1].result.structuredContent,accrualResult);
  report.checks.push({ name: 'platform_accrual_is_not_payout_or_actual_contribution', passed: true });
  await page.setViewportSize({ width: 1440, height: 1000 });

  await page.reload();
  await page.getByRole('heading', { name: '财务对账', exact: true, level: 1 }).waitFor();
  await page.getByRole('button', { name: 'synthetic-settlement.csv · 已确认 · synthetic-store', exact: true }).click();
  await page.getByRole('heading', { name: 'synthetic-settlement.csv · 已确认', exact: true }).waitFor();
  await page.getByRole('button', { name: '运行对账', exact: true }).click();
  await page.getByRole('heading', { name: '对账结果 · RECONCILED', exact: true }).waitFor();
  report.checks.push({ name: 'batch_scope_and_result_survive_reload', passed: true });
  const desktopMetrics = await page.evaluate(() => ({ pageWidth: document.documentElement.scrollWidth, viewportWidth: innerWidth }));
  assert.equal(desktopMetrics.pageWidth, desktopMetrics.viewportWidth);
  report.checks.push({ name: 'viewport_1440_light', passed: true });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#react-theme').selectOption('dark');
  await page.waitForFunction(() => document.documentElement.dataset.resolvedTheme === 'dark');
  await page.getByRole('heading', { name: '对账结果 · RECONCILED', exact: true }).scrollIntoViewIfNeeded();
  const narrowMetrics = await page.evaluate(() => ({ pageWidth: document.documentElement.scrollWidth, viewportWidth: innerWidth }));
  assert.equal(narrowMetrics.pageWidth, narrowMetrics.viewportWidth);
  const undersized = await page.locator('.r-settlement').locator('button, input:not([type=checkbox], [type=radio], [type=file]), select, textarea, summary').evaluateAll(elements => elements
    .filter(element => element.getClientRects().length && element.getBoundingClientRect().height < 44)
    .map(element => ({ tag: element.tagName, text: element.textContent?.trim(), height: element.getBoundingClientRect().height })));
  assert.deepEqual(undersized, []);
  await page.screenshot({ path: path.join(output, 'settlement-reloaded-390-dark.png'), fullPage: false });
  report.checks.push({ name: 'viewport_390_dark', passed: true });
  report.checks.push({ name: 'narrow_controls_meet_44px', passed: true });

  const [sampleHeader, ...sampleEntries] = sampleCsv.trimEnd().split('\n');
  const periodCsv = [
    sampleHeader + ',settlement_ref',
    ...sampleEntries.filter(row => /^(E1|E2|E3|E7),/.test(row)).map(row => row + ',NOV-2026'),
    'PERIOD-PAYOUT-1,,,payout,2026-11-12,2.00,CNY,PAY-ADJUST,11月补款,NOV-2026',
    'PERIOD-REFUND,SYN-1,1,refund,2026-12-02,-5.00,CNY,STATEMENT-DEC,12月退款,DEC-2026',
    'PERIOD-PAYOUT-2,,,payout,2026-12-10,-7.00,CNY,PAY-DEC,12月扣款,DEC-2026',
  ].join('\n');
  await page.getByLabel('文件名').fill('settlement-periods.csv');
  await page.getByLabel('店铺引用').fill('synthetic-store');
  await page.getByLabel('CSV 内容').fill(periodCsv);
  await page.getByText('CSV 字段映射', { exact: true }).click();
  await page.getByLabel('结算期引用（可选）列').fill('settlement_ref');
  await page.getByRole('button', { name: '预览结算资料', exact: true }).click();
  await page.getByRole('heading', { name: 'settlement-periods.csv · 待确认', exact: true }).waitFor();
  await confirmBox.check();
  await page.getByRole('button', { name: '确认本机导入', exact: true }).click();
  await page.getByRole('heading', { name: 'settlement-periods.csv · 已确认', exact: true }).waitFor();
  await page.getByRole('button', { name: '运行对账', exact: true }).click();
  await page.getByRole('heading', { name: '对账结果 · HOLD', exact: true }).waitFor();
  const periods = page.getByRole('table', { name: '回款对齐依据' });
  const november = periods.getByRole('row').filter({ hasText: 'NOV-2026' });
  const december = periods.getByRole('row').filter({ hasText: 'DEC-2026' });
  await november.waitFor({ state: 'attached' });
  await december.waitFor({ state: 'attached' });
  assert.deepEqual(await november.locator('td').allTextContents(), [
    'CNY', '2026-11-03', '2026-11-10 至 2026-11-12', '22.00', '24.00', '2.00',
  ]);
  assert.deepEqual(await december.locator('td').allTextContents(), [
    'CNY', '2026-12-02', '2026-12-10', '-5.00', '-7.00', '-2.00',
  ]);
  assert.match(await page.getByRole('region', { name: '按币种汇总' }).innerText(), /待对齐/);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
  report.checks.push({ name: 'cash_differences_do_not_cancel_across_periods', passed: true });

  const originalBatch = page.getByRole('button', {
    name: 'synthetic-settlement.csv · 已确认 · synthetic-store', exact: true,
  });
  await originalBatch.click();
  await page.getByRole('heading', { name: 'synthetic-settlement.csv · 已确认', exact: true }).waitFor();
  await page.getByRole('button', { name: '运行对账', exact: true }).click();
  await page.getByRole('heading', { name: '对账结果 · HOLD', exact: true }).waitFor();
  await page.getByRole('button', { name: '保存对账版本', exact: true }).click();
  await page.getByText('对账版本 2 已保存。', { exact: true }).waitFor();
  await page.reload();
  await originalBatch.click();
  await page.getByRole('button', { name: '查看版本 2', exact: true }).click();
  await page.getByRole('heading', { name: '对账历史版本 2 · HOLD', exact: true }).waitFor();
  await page.getByRole('button', { name: '查看版本 1', exact: true }).click();
  await page.getByRole('heading', { name: '对账历史版本 1 · RECONCILED', exact: true }).waitFor();
  const previousArchiveDownload = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('button', { name: '导出历史对账单', exact: true }).click(),
  ]);
  assert.equal(await readFile(await previousArchiveDownload[0].path(), 'utf8'), firstArchive);
  report.checks.push({ name: 'saved_reconciliation_survives_late_refund', passed: true });

  for (const tool of [
    'commerce_settlement_list',
    'commerce_settlement_preview',
    'commerce_settlement_confirm',
    'commerce_settlement_reconcile',
    'commerce_settlement_report_save',
    'commerce_settlement_get',
    'commerce_settlement_export',
  ]) assert.ok(report.tools.includes(tool), `Missing ${tool}`);
  const forbidden = new Set([
    'commerce_live_sync',
    'commerce_platform_sync',
    'commerce_settlement_confirm_remote',
    'commerce_message_delivery_prepare',
    'commerce_listing_submission_submit',
  ]);
  assert.deepEqual([...new Set(report.tools)].filter(name => forbidden.has(name)), []);
  report.checks.push({ name: 'no_platform_currency_or_external_write', passed: true });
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
  await writeFile(path.join(output, 'settlement-reconciliation-browser.json'), JSON.stringify(report, null, 2) + '\n');
}
console.log(JSON.stringify({ completed: report.completed, checks: report.checks.length, screenshots: 3 }));
if (!report.completed) {
  console.error(report.fatal || 'Settlement reconciliation browser acceptance failed');
  process.exitCode = 1;
}
