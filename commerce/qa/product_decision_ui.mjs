// Isolated real-browser trial decision sheet export from a frozen local review.
import assert from 'node:assert/strict';
import { access, mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { tmpdir, homedir } from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { pathToFileURL } from 'node:url';

const root = path.dirname(path.dirname(path.dirname(import.meta.filename)));
const output = path.resolve(process.env.QA_OUTPUT_DIR || path.join(root, '.commerce-state/verification/product-decision-ui'));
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
const state = await mkdtemp(path.join(tmpdir(), 'phone-lab-product-decision-'));
const listener = net.createServer();
await new Promise(resolve => listener.listen(0, '127.0.0.1', resolve));
const port = listener.address().port;
await new Promise(resolve => listener.close(resolve));
const origin = `http://127.0.0.1:${port}`;
const authorization = ['Bearer', 'synthetic-workbench-preview'].join(' ');
const invoke = async (tool, args = {}) => {
  const response = await fetch(origin + '/v1/invoke', {
    method: 'POST',
    headers: { authorization, 'content-type': 'application/json' },
    body: JSON.stringify({ tool, arguments: args, client: 'test' }),
  });
  assert.equal(response.status, 200, 'Synthetic HTTP invocation failed: ' + tool);
  return response.json();
};
const mcpDecision = (args) => new Promise((resolve, reject) => {
  const adapter = spawn(process.env.COMMERCE_PYTHON || 'python3',
    [path.join(root, 'commerce/mcp_server.py'), 'codex'], {
      cwd: root,
      env: { ...process.env, COMMERCE_STATE: state, COMMERCE_PORT: String(port) },
      stdio: ['pipe', 'pipe', 'pipe'],
      timeout: 20_000,
    });
  let stdout = '', stderr = '';
  adapter.stdout.on('data', chunk => stdout += chunk.toString());
  adapter.stderr.on('data', chunk => stderr += chunk.toString());
  adapter.on('error', reject);
  adapter.on('close', code => {
    if (code !== 0) return reject(Error(stderr || 'MCP decision export failed'));
    try {
      const replies = stdout.trim().split('\n').map(JSON.parse);
      const tool = replies.find(reply => reply.id === 2).result.tools
        .find(row => row.name === 'commerce_product_evidence_decision_export');
      assert.equal(tool.annotations.readOnlyHint, true);
      const result = replies.find(reply => reply.id === 3).result;
      assert.equal(result.isError, false);
      resolve(result.structuredContent);
    } catch (error) { reject(error); }
  });
  const requests = [
    [1, 'initialize', { protocolVersion: '2025-11-25' }], [2, 'tools/list', {}],
    [3, 'tools/call', { name: 'commerce_product_evidence_decision_export', arguments: args }],
  ];
  adapter.stdin.end(requests.map(([id, method, params]) =>
    JSON.stringify({ jsonrpc: '2.0', id, method, params })).join('\n') + '\n');
});
const child = spawn(process.env.COMMERCE_PYTHON || 'python3', [path.join(root, 'commerce/qa/react_workbench_fixture.py')], {
  cwd: root,
  env: { ...process.env, COMMERCE_STATE: state, COMMERCE_PORT: String(port), COMMERCE_QA_PRODUCT_DECISION: '1' },
  stdio: ['ignore', 'ignore', 'pipe'],
});
let stderr = '';
child.stderr.on('data', chunk => stderr += chunk.toString());
const report = {
  schema: 'product-decision-browser-v1',
  scope: 'Frozen local decision sheets before and after quote reselection; isolated Ozon/RUB work item',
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
  assert.ok(fixture.decision_fixture?.review_id);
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
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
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
  await page.goto(origin + `/product-workspace?case_id=${fixture.case_id}`);
  await page.locator('.pw-object-header').waitFor();
  await page.locator('[data-pw-tab=evidence]').click();
  const evidence = page.locator('.pe-workbench');
  await evidence.waitFor();
  await evidence.getByRole('navigation', { name: '证据档案分区' }).getByRole('button', { name: '正式评审', exact: true }).click();
  const decision = evidence.getByRole('region', { name: '试销判断' });
  await decision.waitFor();
  assert.match(await decision.innerText(), /等待需求、正式报价、样品、完整费用与素材权利/);
  assert.match(await decision.innerText(), /等待补充信息|待补证|暂缓/);
  report.checks.push({ name: 'frozen_hold_review_rendered', passed: true });

  const openDecision = async (region) => {
    const details = region.locator('details').filter({hasText:'本次评审依据'});
    if (!(await details.evaluate(node => node.open))) await details.getByText('本次评审依据', {exact:true}).click();
    await details.getByRole('button', { name: '导出决定单', exact: true }).waitFor();
    return details;
  };
  let details = await openDecision(decision);
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    details.getByRole('button', { name: '导出决定单', exact: true }).click(),
  ]);
  const saved = path.join(output, 'trial-decision.json');
  await download.saveAs(saved);
  const sheet = JSON.parse(await readFile(saved, 'utf8'));
  assert.equal(sheet.schema, 'commerce-trial-decision-sheet-v1');
  assert.equal(sheet.review.id, fixture.decision_fixture.review_id);
  assert.equal(sheet.review.decision, 'hold');
  assert.equal(sheet.review_current, true);
  assert.equal(sheet.basis_status, 'frozen');
  assert.equal(sheet.case.platform, 'ozon');
  assert.equal(sheet.case.market, 'RU');
  assert.equal(sheet.case.synthetic, true);
  assert.equal(sheet.selected_quote.sha256, fixture.decision_fixture.quote_sha256);
  assert.equal(sheet.selected_quote.purchase_cost, 30);
  assert.equal(sheet.cost.currency, 'RUB');
  assert.equal(sheet.cost.status, 'CALCULATED');
  assert.equal(Object.hasOwn(sheet, 'sources'), false);
  assert.equal(sheet.external_execution_allowed, false);
  report.checks.push({ name: 'decision_sheet_downloaded', passed: true });
  await page.screenshot({ path: path.join(output, 'product-decision-1440-light.png'), fullPage: false });
  report.checks.push({ name: 'viewport_1440_light', passed: true });

  await page.reload();
  await page.locator('.pw-object-header').waitFor();
  await page.locator('[data-pw-tab=evidence]').click();
  await page.locator('.pe-workbench').waitFor();
  await page.locator('.pe-workbench').getByRole('navigation', { name: '证据档案分区' }).getByRole('button', { name: '正式评审', exact: true }).click();
  const reloaded = page.locator('.pe-workbench').getByRole('region', { name: '试销判断' });
  await reloaded.waitFor();
  const reloadedDetails = await openDecision(reloaded);
  assert.match(await reloadedDetails.innerText(), /合成经营负责人/);
  report.checks.push({ name: 'decision_sheet_survives_reload', passed: true });

  const caseId = fixture.case_id;
  const workspace = () => invoke('commerce_workspace_get', { case_id: caseId });
  const beforeChange = await workspace();
  const quote = beforeChange.supply_quotes.items.find(row => row.sha256 === sheet.selected_quote.sha256);
  assert.ok(quote);
  const revisedQuote = await invoke('commerce_workspace_quote_save', {
    case_id: caseId, quote_id: quote.quote_id, expected_revision: quote.revision,
    expected_source_sha256: beforeChange.source_sha256, idempotency_key: 'decision-browser-quote-v2',
    payload: { ...quote.fields, purchase_cost: 40, source_ref: 'synthetic:decision-quote-v2' },
  });
  await invoke('commerce_workspace_quote_select', {
    case_id: caseId, quote_id: revisedQuote.quote_id, expected_quote_sha256: revisedQuote.sha256,
    expected_source_sha256: (await workspace()).source_sha256, idempotency_key: 'decision-browser-select-v2',
  });
  const afterSelection = await workspace();
  const recalculation = await invoke('commerce_workspace_save', {
    case_id: caseId, form: 'cost',
    payload: { input: { ...beforeChange.forms.cost.payload.input, purchase_cost: 40 } },
    expected_revision: afterSelection.forms.cost.revision, expected_source_sha256: afterSelection.source_sha256,
  });
  await invoke('commerce_workspace_calculate', {
    case_id: caseId, expected_revision: recalculation.revision,
    expected_source_sha256: afterSelection.source_sha256,
  });
  const recalculated = await workspace();
  assert.equal(recalculated.calculation.status, 'CALCULATED');
  assert.notEqual(recalculated.calculation.total_cost, sheet.cost.total_cost);

  await evidence.getByRole('button', { name: '刷新证据', exact: true }).click();
  const history = reloaded.locator('details').filter({ hasText: /历史评审 · 1 条/ }).first();
  await history.getByText(/历史评审 · 1 条/).click();
  const [historyDownload] = await Promise.all([
    page.waitForEvent('download'),
    history.getByRole('button', { name: '导出决定单', exact: true }).click(),
  ]);
  const historicalFile = path.join(output, 'historical-trial-decision.json');
  await historyDownload.saveAs(historicalFile);
  const historicalSheet = JSON.parse(await readFile(historicalFile, 'utf8'));
  assert.equal(historicalSheet.review_current, false);
  for (const key of ['basis_status', 'review', 'case', 'selected_quote', 'cost',
    'cost_reference', 'trial_cost', 'proposal', 'workspace_source_sha256']) {
    assert.deepEqual(historicalSheet[key], sheet[key], 'Historical field changed: ' + key);
  }
  assert.equal(historicalSheet.external_execution_allowed, false);
  report.checks.push({ name: 'old_decision_keeps_basis_after_quote_reselection', passed: true });
  const mcpExport = await mcpDecision({ case_id: caseId, review_id: sheet.review.id });
  const { generated_at: mcpGeneratedAt, ...mcpSheet } = JSON.parse(mcpExport.content);
  const { generated_at: historicalGeneratedAt, ...browserSheet } = historicalSheet;
  assert.ok(mcpGeneratedAt && historicalGeneratedAt);
  assert.deepEqual(mcpSheet, browserSheet);
  report.checks.push({ name: 'historical_decision_mcp_stdio_matches_browser', passed: true });

  await reloaded.getByRole('button', { name: '记录本次评审', exact: true }).click();
  const editor = evidence.getByRole('region', { name: '选品评审编辑' });
  await editor.getByLabel('总体理由与下一步').fill('合成验收：已换报价并复算，仍待补需求证据。');
  await editor.getByLabel('记录人').fill('合成复评负责人');
  await editor.getByRole('button', { name: '保存评审', exact: true }).click();
  const revisedDetails = await openDecision(reloaded);
  assert.match(await revisedDetails.innerText(), /合成复评负责人/);
  const [revisedDownload] = await Promise.all([
    page.waitForEvent('download'),
    revisedDetails.getByRole('button', { name: '导出决定单', exact: true }).click(),
  ]);
  const revisedFile = path.join(output, 'revised-trial-decision.json');
  await revisedDownload.saveAs(revisedFile);
  const revisedSheet = JSON.parse(await readFile(revisedFile, 'utf8'));
  assert.equal(revisedSheet.review_current, true);
  assert.notEqual(revisedSheet.review.id, sheet.review.id);
  assert.equal(revisedSheet.selected_quote.sha256, revisedQuote.sha256);
  assert.equal(revisedSheet.cost.total_cost, recalculated.calculation.total_cost);
  report.checks.push({ name: 'new_review_downloads_current_quote_and_cost', passed: true });

  const evidenceNav = page.locator('.pe-workbench').getByRole('navigation', { name: '证据档案分区' });
  await reloaded.getByRole('button', { name: '补充需求证据', exact: true }).click();
  assert.equal(await page.locator('#pe-kind').inputValue(), 'market');
  assert.equal(await page.locator('#pe-label').evaluate(element => document.activeElement === element), true);
  report.checks.push({ name: 'missing_demand_opens_original_evidence_editor', passed: true });
  await page.locator('#pe-platform').selectOption('other');
  await page.locator('#pe-market').selectOption('');
  await page.locator('#pe-label').fill('Synthetic US demand lead');
  await page.locator('#pe-url').fill('https://example.com/us-market');
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await page.getByText('请选择竞品或市场数据适用的市场。', { exact: true }).waitFor();
  assert.equal(await page.locator('#pe-market').evaluate(element => document.activeElement === element), true);
  await page.locator('#pe-market').selectOption('US');
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await page.getByText('已保存当前商品的新版本。', { exact: true }).waitFor();
  const evidenceData = await invoke('commerce_product_evidence_get', { case_id: fixture.case_id });
  const savedSource = evidenceData.sources.find(source => source.label === 'Synthetic US demand lead');
  assert.equal(savedSource?.market, 'US');
  await evidenceNav.getByRole('button', { name: '全部证据', exact: true }).click();
  assert.equal(savedSource?.kind, 'market');
  const sourceCard = page.locator('[data-pe-source]').filter({ hasText: 'Synthetic US demand lead' });
  await sourceCard.getByRole('button', { name: '维护来源', exact: true }).click();
  assert.equal(await page.locator('#pe-market').inputValue(), 'US');
  await page.getByRole('button', { name: '放弃未保存修改', exact: true }).click();
  report.checks.push({ name: 'source_market_saved_and_read_back', passed: true });

  await page.getByRole('button', { name: '新增来源', exact: true }).click();
  await page.locator('#pe-kind').selectOption('competitor');
  await page.locator('#pe-platform').selectOption('other');
  await page.locator('#pe-market').selectOption('RU');
  await page.locator('#pe-label').fill('Synthetic competitor merchant check');
  await page.locator('#pe-url').fill('https://example.com/competitor-merchant');
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await page.getByText('请填写竞品对应的具体商家或店铺。', { exact: true }).waitFor();
  assert.equal(await page.locator('#pe-merchant').evaluate(element => document.activeElement === element), true);
  await page.locator('#pe-merchant').fill('Synthetic independent merchant');
  await page.locator('#pe-review_state').selectOption('checked');
  await page.locator('#pe-verification_note').fill('Synthetic verified price and offer size');
  await page.getByLabel('竞品价格', { exact: true }).fill('159.90');
  await page.getByLabel('原币', { exact: true }).fill('RUB');
  const offerUnits = page.getByLabel('该价格包含件数', { exact: true });
  await offerUnits.fill('1.5');
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await page.getByText('报价包含件数须为正整数。', { exact: true }).waitFor();
  assert.equal(await offerUnits.evaluate(element => document.activeElement === element), true);
  await offerUnits.fill('2');
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await page.getByText('已保存当前商品的新版本。', { exact: true }).waitFor();
  const merchantEvidence = await invoke('commerce_product_evidence_get', { case_id: fixture.case_id });
  const merchantSource = merchantEvidence.sources.find(source => source.label === 'Synthetic competitor merchant check');
  assert.equal(merchantSource?.merchant, 'Synthetic independent merchant');
  report.checks.push({ name: 'competitor_merchant_required_and_read_back', passed: true });
  assert.deepEqual(merchantSource.metrics, { price: 159.9, currency: 'RUB', price_units: 2 });
  assert.equal(merchantEvidence.readiness.competitor_merchant_count, 0);
  const archiveOriginal = async (card, name = 'synthetic-competitor.png') => {
    await card.locator('input[type=file]').setInputFiles({ name, mimeType: 'image/png', buffer: Buffer.from(
      'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRz8AAAAASUVORK5CYII=', 'base64',
    ) });
    await page.getByText('原图已保存，来源形成新版本。', { exact: true }).waitFor();
  };
  await archiveOriginal(page.locator(`[data-pe-source="${merchantSource.id}"]`));
  const readCompetitors = () => invoke('commerce_product_evidence_get', { case_id: fixture.case_id });
  const first = await readCompetitors();
  assert.deepEqual(first.readiness.competitor_price_groups, [{ currency: 'RUB', price_units: 2, merchant_count: 1 }]);
  await page.getByRole('button', { name: '新增来源', exact: true }).click();
  await page.locator('#pe-kind').selectOption('competitor');
  await page.locator('#pe-platform').selectOption('other');
  await page.locator('#pe-market').selectOption('RU');
  await page.locator('#pe-label').fill('Synthetic competitor second offer');
  await page.locator('#pe-url').fill('https://example.com/competitor-second');
  await page.locator('#pe-merchant').fill('Synthetic second merchant');
  await page.locator('#pe-review_state').selectOption('checked');
  await page.locator('#pe-verification_note').fill('Synthetic independently verified offer');
  await page.getByLabel('竞品价格', { exact: true }).fill('179');
  await page.getByLabel('原币', { exact: true }).fill('RUB');
  await offerUnits.fill('1');
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await page.getByText('已保存当前商品的新版本。', { exact: true }).waitFor();
  const secondCard = page.locator('[data-pe-source]').filter({ hasText: 'Synthetic competitor second offer' });
  await archiveOriginal(secondCard);
  const unlike = await readCompetitors();
  const secondBefore = unlike.sources.find(source => source.label === 'Synthetic competitor second offer');
  assert.equal(unlike.readiness.competitor_merchant_count, 1);
  const historicalReason = 'Synthetic review keeps the original single-piece offer';
  const historicalReview = await invoke('commerce_product_evidence_review_save', {
    case_id: caseId, expected_dossier_sha256: unlike.dossier_sha256, idempotency_key: 'original-single-piece-offer',
    actor: '合成负责人', payload: {
      decision: 'hold', reason: historicalReason,
      checks: Object.fromEntries(Object.keys(unlike.criteria).map(key => [key, {
        status: 'pending', note: '合成资料仅用于回查',
        evidence_refs: key === 'competition' ? [`source:${secondBefore.id}@${secondBefore.revision}`] : [],
      }])),
    },
  });
  await evidence.getByRole('button', { name: '刷新证据', exact: true }).click();
  await evidence.getByText(historicalReason, { exact: true }).first().waitFor();
  await secondCard.getByRole('button', { name: '维护来源', exact: true }).click();
  assert.equal(await offerUnits.inputValue(), '1');
  await offerUnits.fill('2');
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await page.getByText('已保存当前商品的新版本。', { exact: true }).waitFor();
  assert.deepEqual((await readCompetitors()).readiness.competitor_price_groups,
    [{ currency: 'RUB', price_units: 2, merchant_count: 2 }]);
  const secondHistorical = await invoke('commerce_product_evidence_source_get', {
    case_id: fixture.case_id, entry_id: secondBefore.id, revision: secondBefore.revision,
  });
  assert.equal(secondHistorical.is_current, false);
  assert.equal(secondHistorical.entry.sha256, secondBefore.sha256);
  assert.equal(secondHistorical.entry.metrics.price_units, 1);
  report.checks.push({ name: 'competitor_offer_units_saved_and_price_groups_isolated', passed: true });

  await evidenceNav.getByRole('button', { name: '正式评审', exact: true }).click();
  await reloaded.locator('summary').filter({ hasText: /^历史评审 ·/ }).press('Enter');
  const frozenReview = reloaded.locator('article').filter({ hasText: historicalReason });
  await frozenReview.getByText('六项判断与引用', { exact: true }).press('Enter');
  const openFrozenSource = frozenReview.getByRole('button', { name: /查看来源版本.*Synthetic competitor second offer/ });
  const historicalSource = evidence.getByRole('region', { name: /Synthetic competitor second offer · 历史v/ });
  const wrongDigest = async route => {
    const request = route.request().postDataJSON();
    if (request?.tool !== 'commerce_product_evidence_source_get') return route.fallback();
    await route.fulfill({ json: { entry: { ...secondHistorical.entry, sha256: '0'.repeat(64) } } });
  };
  await page.route('**/v1/invoke', wrongDigest);
  await openFrozenSource.press('Enter', { timeout: 4000 });
  await evidence.getByText('历史版本读取失败，请重新选择版本。', { exact: true }).waitFor();
  assert.equal(await historicalSource.count(), 0);
  assert.equal(await openFrozenSource.evaluate(element => document.activeElement === element), true);
  await page.unroute('**/v1/invoke', wrongDigest);
  await openFrozenSource.press('Enter', { timeout: 4000 });
  const historicalHeading = historicalSource.getByRole('heading');
  await historicalHeading.waitFor();
  assert.equal(await historicalHeading.evaluate(element => document.activeElement === element), true);
  assert.match(await historicalSource.innerText(), new RegExp(secondBefore.sha256));
  assert.deepEqual(await historicalSource.locator('dt').allTextContents(), ['原币', '竞品价格', '该价格包含件数']);
  assert.deepEqual(await historicalSource.locator('dd').allTextContents(), ['RUB', '179', '1']);
  await historicalSource.getByRole('img', { name: 'synthetic-competitor.png' }).waitFor();
  assert.equal(historicalReview.review.decision_basis.competition_basis[0].evidence[0].sha256, secondBefore.sha256);
  await page.setViewportSize({ width: 390, height: 844 });
  const closeSource = historicalSource.getByRole('button', { name: '关闭历史版本', exact: true });
  assert.ok((await closeSource.boundingBox()).height >= 44);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await historicalSource.screenshot({ path: path.join(output, 'historical-source-390.png') });
  await closeSource.press('Enter');
  await historicalSource.waitFor({ state: 'hidden' });
  assert.equal(await openFrozenSource.evaluate(element => document.activeElement === element), true);
  await page.setViewportSize({ width: 1440, height: 1000 });
  report.checks.push({ name: 'historical_review_opens_exact_source_and_returns_focus', passed: true });
  await evidenceNav.getByRole('button', { name: '全部证据', exact: true }).click();

  await page.getByRole('button', { name: '新增来源', exact: true }).click();
  await page.locator('#pe-kind').selectOption('market');
  await page.locator('#pe-platform').selectOption('other');
  await page.locator('#pe-market').selectOption('RU');
  await page.locator('#pe-label').fill('Synthetic RU demand window');
  await page.locator('#pe-review_state').selectOption('checked');
  await page.locator('#pe-verification_note').fill('Synthetic source review');
  await page.locator('#pe-metrics-window_days').fill('14');
  await page.locator('#pe-metrics-searches').fill('25');
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await page.getByText('已保存当前商品的新版本。', { exact: true }).waitFor();
  const readEvidence = () => invoke('commerce_product_evidence_get', { case_id: caseId });
  const demandGap = '缺少已核对、注明时间窗的真实需求数据';
  assert.ok((await readEvidence()).readiness.gaps.includes(demandGap));
  const demandCard = page.locator('[data-pe-source]').filter({ hasText: 'Synthetic RU demand window' });
  await demandCard.getByRole('button', { name: '维护来源', exact: true }).click();
  await page.locator('#pe-url').fill('https://example.com/ru-demand-window');
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await page.getByText('已保存当前商品的新版本。', { exact: true }).waitFor();
  const sourcedDemand = await readEvidence();
  assert.ok(!sourcedDemand.readiness.gaps.includes(demandGap));
  assert.equal(sourcedDemand.sources.find(source => source.label === 'Synthetic RU demand window')?.revision, 2);
  report.checks.push({ name: 'demand_metric_requires_retraceable_source', passed: true });

  await invoke('commerce_product_evidence_proposal_save', {
    case_id: caseId, expected_revision: sourcedDemand.proposal.revision,
    expected_dossier_sha256: sourcedDemand.dossier_sha256, idempotency_key: 'documented-cost-plan',
    actor: '合成负责人', payload: {
      customer_need: '合成需求', selection_reason: '合成报价复核', differentiation: '待核',
      risks: '待核', currency: 'RUB', trial_quantity: 10, trial_budget: 10000,
      max_loss: 2000, min_contribution_rate: 0.1, conditions: '隔离用例',
    },
  });
  const costGap = '逐项成本依据或重算条件尚未满足';
  const quoteGap = '至少核对两家供应商的可比报价';
  const singleSupplier = await readEvidence();
  assert.ok(singleSupplier.readiness.gaps.includes(costGap));
  assert.ok(singleSupplier.readiness.gaps.includes(quoteGap));
  assert.equal(singleSupplier.trial_quote_comparison.supplier_count, 1);
  await evidence.getByRole('button', { name: '刷新证据', exact: true }).click();
  await evidenceNav.getByRole('button', { name: '正式评审', exact: true }).click();
  const compareButton = reloaded.getByRole('button', { name: '比较供应报价', exact: true, includeHidden: true });
  await compareButton.waitFor({ state: 'attached' });
  if (!(await compareButton.isVisible())) await reloaded.locator('.pe-readiness summary').click();
  await compareButton.click();
  const quoteDialog = page.getByRole('dialog', { name: '供应链报价' });
  await quoteDialog.locator('#pw-quote-quantity').fill('10');
  await quoteDialog.getByRole('button', { name: '比较当前报价', exact: true }).click();
  await quoteDialog.getByText(/按 10 件需求比较 · 1 项完整可计算/).waitFor();
  await quoteDialog.locator('[data-pw-action="dialog-close"]').click();
  assert.equal(await compareButton.evaluate(button => document.activeElement === button), true);
  const sharedBasis = { scope: sourcedDemand.trial_cost.scope, quote_sha256: revisedQuote.sha256,
    currency: 'RUB', quantity: 10 };
  for (const [topic, label, values] of [
    ['shipping', '试销运费依据', { direct: 120, pack: 30, other: 0 }],
    ['fx', '试销汇率依据', { from_currency: 'RUB', rate: 1 }],
    ['fees', '试销平台费依据', { percent: 25, fixed: 10, min_price: 180, max_price: 400 }],
    ['returns', '试销退货依据', { percent: 0, loss: 0 }],
  ]) {
    await invoke('commerce_product_evidence_source_save', {
      case_id: caseId, entry_id: '', expected_revision: 0,
      expected_dossier_sha256: (await readEvidence()).dossier_sha256,
      idempotency_key: 'documented-cost-' + topic, actor: '合成负责人', payload: {
        kind: 'document', platform: 'other', market: 'RU', merchant: '', label,
        url: 'https://example.com/cost/' + topic, model: '', variant: '',
        observed_at: new Date().toISOString(),
        valid_until: new Date(Date.now() + 86400000).toISOString(),
        review_state: 'checked', verification_note: '合成费用凭据',
        rights_status: 'reference_only', rights_evidence: '', notes: '', quote_ids: [],
        images: [], metrics: {}, archived: false,
        cost_basis: { ...sharedBasis, topic, ...values },
      },
    });
  }
  await evidence.getByRole('button', { name: '刷新证据', exact: true }).click();
  await evidenceNav.getByRole('button', { name: '试销成本', exact: true }).click();
  const costBasis = evidence.getByRole('region', { name: '试销成本复核' });
  const belowFloor = '当前售价低于已核费用的条件最低售价。';
  await costBasis.getByText(belowFloor, { exact: true }).waitFor();
  assert.equal((await readEvidence()).trial_cost.planned_price_check.status, 'below_floor');
  const shippingRow = costBasis.getByRole('row').filter({ hasText: '试销运费依据' });
  await shippingRow.getByText('包装实测资料待补', { exact: true }).waitFor();
  await shippingRow.getByRole('button', { name: '核对依据', exact: true }).click();
  await page.getByLabel('型号', { exact: true }).fill('Synthetic sample carton 01');
  for (const [key, value] of Object.entries({ length_cm: 11, width_cm: 8, height_cm: 5, weight_kg: .23, units_per_pack: 4 })) {
    await page.locator('#pe-cost_basis-' + key).fill(String(value));
  }
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await shippingRow.getByText('实测包装件数与报价不一致', { exact: true }).waitFor();
  assert.equal((await readEvidence()).trial_cost.shipping_sample.status, 'pack_count_mismatch');
  await shippingRow.getByRole('button', { name: '核对依据', exact: true }).click();
  await page.locator('#pe-cost_basis-units_per_pack').fill('5');
  await page.locator('#pe-url').fill('');
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await page.getByText('已保存当前商品的新版本。', { exact: true }).waitFor();
  const beforeAttachment = (await readEvidence()).sources.find(source => source.cost_basis?.topic === 'shipping');
  assert.equal((await readEvidence()).trial_cost.shipping_sample.status, 'shipping_evidence_pending');
  await evidenceNav.getByRole('button', { name: '全部证据', exact: true }).click();
  await archiveOriginal(page.locator(`[data-pe-source="${beforeAttachment.id}"]`), 'synthetic-measured-packaging.png');
  await evidenceNav.getByRole('button', { name: '试销成本', exact: true }).click();
  await shippingRow.getByText('包装实测已核对', { exact: true }).waitFor();
  const afterAttachment = (await readEvidence()).sources.find(source => source.id === beforeAttachment.id);
  assert.equal(afterAttachment.revision, beforeAttachment.revision + 1);
  assert.deepEqual(afterAttachment.cost_basis, beforeAttachment.cost_basis);
  assert.equal(afterAttachment.images[0].role, 'document');

  const alternative = await invoke('commerce_workspace_quote_save', {
    case_id: caseId, quote_id: 'decision-alternative', expected_revision: 0,
    expected_source_sha256: (await workspace()).source_sha256, idempotency_key: 'decision-alternative-v1',
    payload: { ...revisedQuote.fields, supplier: '合成备选供应商', purchase_cost: 42, moq: 12,
      source_ref: 'synthetic:alternative', packaging: { ...revisedQuote.fields.packaging, units_per_pack: 6 } },
  });
  const costView = await workspace();
  const revisedCost = await invoke('commerce_workspace_save', {
    case_id: caseId, form: 'cost',
    payload: { input: { ...costView.forms.cost.payload.input, price: 330 } },
    expected_revision: costView.forms.cost.revision, expected_source_sha256: costView.source_sha256,
  });
  await invoke('commerce_workspace_calculate', {
    case_id: caseId, expected_revision: revisedCost.revision, expected_source_sha256: costView.source_sha256,
  });
  await costBasis.getByRole('button', { name: '重新测算', exact: true }).click();
  await costBasis.getByText(belowFloor, { exact: true }).waitFor({ state: 'hidden' });
  const documented = await readEvidence();
  const priceCheck = documented.trial_cost.planned_price_check;
  assert.equal(priceCheck.status, 'within_basis');
  assert.equal(priceCheck.batch_cost, '2825.00');
  assert.ok(!documented.readiness.gaps.includes(costGap));
  assert.ok(!documented.readiness.gaps.includes(quoteGap));
  const documentedReview = await invoke('commerce_product_evidence_review_save', {
    case_id: caseId, expected_dossier_sha256: documented.dossier_sha256,
    idempotency_key: 'review-with-cost-basis', actor: '合成负责人', payload: {
      decision: 'hold', reason: '试销费用已核对，其他条件待补。',
      checks: Object.fromEntries(Object.keys(documented.criteria).map(key => [key, {
        status: 'pending', note: '合成样本留档', evidence_refs: [],
      }])),
    },
  });
  const documentedExport = await mcpDecision({ case_id: caseId, review_id: documentedReview.review.id });
  await writeFile(path.join(output, 'documented-trial-decision.json'), documentedExport.content);
  const documentedSheet = JSON.parse(documentedExport.content);
  const frozenSample = documentedSheet.trial_cost.shipping_sample;
  assert.equal(frozenSample.source.sha256, afterAttachment.sha256);
  assert.equal(frozenSample.quote_sha256, revisedQuote.sha256);
  assert.equal(frozenSample.measured.weight_kg, .23);
  assert.equal(frozenSample.quoted.weight_kg, .2);
  assert.equal(frozenSample.archived_images[0].id, afterAttachment.images[0].media_id);
  const sampleImage = await invoke('commerce_product_evidence_image', {
    case_id: caseId, entry_id: afterAttachment.id, expected_entry_sha256: afterAttachment.sha256, index: 0,
  });
  assert.equal(frozenSample.archived_images[0].sha256, sampleImage.sha256);
  report.checks.push({ name: 'trial_packaging_is_measured_and_preserved_with_archived_document', passed: true });
  const basisRefs = documentedSheet.trial_cost.basis_references;
  assert.deepEqual(basisRefs.map(ref => ref.topic), ['shipping', 'fx', 'fees', 'returns']);
  for (const ref of basisRefs) {
    const original = await invoke('commerce_product_evidence_source_get', {
      case_id: caseId, entry_id: ref.id, revision: ref.revision,
    });
    assert.equal(original.entry.sha256, ref.sha256);
    assert.equal(original.entry.cost_basis.topic, ref.topic);
  }
  report.checks.push({ name: 'ozon_decision_requires_and_freezes_cost_sources', passed: true });
  const officialComparison = await invoke('commerce_workspace_quote_compare', { case_id: caseId, quantity: 10 });
  assert.equal(documentedSheet.quote_comparison.comparison_sha256, officialComparison.comparison_sha256);
  assert.equal(documentedSheet.quote_comparison.supplier_count, 2);
  const frozenAlternative = documentedSheet.quote_comparison.quotes.find(row => row.sha256 === alternative.sha256);
  assert.equal(frozenAlternative.order_units, 12);
  assert.equal(frozenAlternative.goods_subtotal, '504.00');
  await invoke('commerce_workspace_quote_save', {
    case_id: caseId, quote_id: alternative.quote_id, expected_revision: alternative.revision,
    expected_source_sha256: (await workspace()).source_sha256, idempotency_key: 'decision-alternative-expired',
    payload: { ...alternative.fields, valid_until: new Date(Date.now() - 86400000).toISOString() },
  });
  assert.ok((await readEvidence()).readiness.gaps.includes(quoteGap));
  const oldExport = await mcpDecision({ case_id: caseId, review_id: documentedReview.review.id });
  const oldComparison = JSON.parse(oldExport.content);
  assert.equal(oldComparison.review_current, false);
  assert.deepEqual(oldComparison.quote_comparison, documentedSheet.quote_comparison);
  report.checks.push({ name: 'ozon_review_freezes_comparable_supplier_versions', passed: true });
  await evidenceNav.getByRole('button', { name: '全部证据', exact: true }).click();
  report.checks.push({ name: 'planned_price_is_checked_against_documented_costs', passed: true });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#pw-theme').selectOption('dark');
  await page.waitForFunction(() => document.documentElement.dataset.resolvedTheme === 'dark');
  const darkDecision = page.locator('.pe-workbench').getByRole('region', { name: '试销判断' });
  await darkDecision.waitFor();
  await darkDecision.evaluate(element => element.scrollIntoView({ block: 'start' }));
  const metrics = await page.evaluate(() => ({ pageWidth: document.documentElement.scrollWidth, viewportWidth: innerWidth }));
  assert.equal(metrics.pageWidth, metrics.viewportWidth);
  const undersized = await page.locator('.pe-workbench').locator('button, input:not([type=checkbox], [type=radio], [type=file]), select, textarea, summary').evaluateAll(elements => elements
    .filter(element => element.getClientRects().length && element.getBoundingClientRect().height < 44)
    .map(element => ({ tag: element.tagName, text: element.textContent?.trim(), height: element.getBoundingClientRect().height })));
  assert.deepEqual(undersized, []);
  await page.screenshot({ path: path.join(output, 'product-decision-390-dark.png'), fullPage: false });
  report.checks.push({ name: 'viewport_390_dark', passed: true });
  report.checks.push({ name: 'narrow_controls_meet_44px', passed: true });

  const foreign = await invoke('commerce_workspace_quote_save', {
    case_id: caseId, quote_id: 'foreign-quote-ui', expected_revision: 0,
    expected_source_sha256: (await workspace()).source_sha256, idempotency_key: 'foreign-quote-ui',
    payload: { ...revisedQuote.fields, supplier: '合成外币供应商', currency:'CNY', purchase_cost:10.005,
      moq:1, source_ref:'synthetic:foreign-quote' },
  });
  const withoutFx = await invoke('commerce_workspace_quote_compare', { case_id: caseId, quantity: 10 });
  assert.equal(withoutFx.items.find(item => item.sha256 === foreign.sha256).goods_subtotal, null);
  await page.reload();
  await page.locator('[data-pw-tab=evidence]').click();
  await evidenceNav.getByRole('button', { name: '试销成本', exact: true }).click();
  await costBasis.getByRole('button', { name: '新增汇率凭据', exact: true }).click();
  const fxInput = page.locator('#pe-cost_basis-quote_sha256');
  assert.match(await fxInput.evaluate(node=>node.labels[0]?.textContent||''), /^所用报价版本/);
  await fxInput.selectOption(foreign.sha256);
  assert.equal(await page.locator('#pe-cost_basis-from_currency').inputValue(), 'CNY');
  await page.locator('#pe-cost_basis-currency').fill('RUB');
  await page.locator('#pe-cost_basis-quantity').fill('10');
  await page.locator('#pe-cost_basis-rate').fill('12.501');
  await page.locator('#pe-url').fill('https://example.com/foreign-fx');
  await page.locator('#pe-valid_until').fill(new Date(Date.now() + 86400000).toISOString());
  await page.locator('#pe-review_state').selectOption('checked');
  await page.locator('#pe-verification_note').fill('合成 CNY 到 RUB 凭据');
  await page.getByRole('button', { name: '保存来源', exact: true }).click();
  await page.getByText('已保存当前商品的新版本。', { exact: true }).waitFor();
  const fx = (await readEvidence()).sources.find(row => row.cost_basis?.quote_sha256 === foreign.sha256);
  assert.ok(fx);
  await costBasis.getByRole('button', { name: '管理报价', exact: true }).click();
  await quoteDialog.locator('#pw-quote-quantity').fill('10');
  await quoteDialog.getByRole('button', { name: '比较当前报价', exact: true }).click();
  const convertedRow = quoteDialog.locator('#pw-quote-compare-result tr').filter({ hasText: '合成外币供应商' });
  await convertedRow.getByText('原币 100.05 CNY', {exact:true}).waitFor();
  assert.match(await convertedRow.innerText(), /1250\.70 RUB/);
  await convertedRow.getByRole('button',{name:'选用此报价',exact:true}).click();
  await page.getByRole('dialog',{name:'核对报价选用差异'}).getByRole('button',{name:'确认选用并记录依据',exact:true}).click();
  await quoteDialog.locator('section').filter({has:page.getByRole('heading',{name:'合成外币供应商',exact:true})}).getByText('已选用',{exact:true}).waitFor();
  const selectedForeign = await workspace();
  assert.equal(selectedForeign.artifacts.supply.payload.purchase_cost,125.07);
  assert.equal(selectedForeign.supply_decision.fx_reference.sha256,fx.sha256);
  const fxDossier = await readEvidence();
  const fxReview = await invoke('commerce_product_evidence_review_save', {
    case_id: caseId, expected_dossier_sha256: fxDossier.dossier_sha256,
    idempotency_key: 'review-with-fx', actor: '合成负责人', payload: {
      decision: 'hold', reason: '已核对原币货款及本次折算，等待其他费用。',
      checks: documentedReview.review.checks,
    },
  });
  const fxExport = await mcpDecision({ case_id: caseId, review_id: fxReview.review.id });
  const fxSheet = JSON.parse(fxExport.content);
  assert.equal(fxSheet.selected_quote.fx_reference.sha256, fx.sha256);
  assert.equal(fxSheet.selected_quote.source_goods_subtotal, '100.05');
  assert.equal(fxSheet.selected_quote.settled_goods_subtotal, '1250.70');
  await writeFile(path.join(output, 'fx-trial-decision.json'), fxExport.content);
  report.checks.push({ name: 'quote_fx_editor_comparison_selection_and_export', passed: true });

  assert.ok(report.tools.includes('commerce_product_evidence_decision_export'));
  const forbidden = new Set([
    'commerce_live_sync',
    'commerce_platform_sync',
    'commerce_listing_submission_submit',
    'commerce_listing_action_submit',
    'commerce_message_delivery_prepare',
  ]);
  assert.deepEqual([...new Set(report.tools)].filter(name => forbidden.has(name)), []);
  report.checks.push({ name: 'no_purchase_listing_or_external_execution', passed: true });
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
  await writeFile(path.join(output, 'product-decision-browser.json'), JSON.stringify(report, null, 2) + '\n');
}
console.log(JSON.stringify({ completed: report.completed, checks: report.checks.length }));
if (!report.completed) {
  console.error(report.fatal || 'Product decision browser acceptance failed');
  process.exitCode = 1;
}
