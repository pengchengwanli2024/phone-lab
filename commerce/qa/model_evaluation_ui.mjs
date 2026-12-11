// Isolated real-browser model-quality review. No provider, store or message calls.
import assert from 'node:assert/strict';
import { access, mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { tmpdir, homedir } from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { pathToFileURL } from 'node:url';

const root = path.dirname(path.dirname(path.dirname(import.meta.filename)));
const output = path.resolve(process.env.QA_OUTPUT_DIR || path.join(root, '.commerce-state/verification/model-evaluation-ui'));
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
const state = await mkdtemp(path.join(tmpdir(), 'phone-lab-model-evaluation-'));
const listener = net.createServer();
await new Promise(resolve => listener.listen(0, '127.0.0.1', resolve));
const port = listener.address().port;
await new Promise(resolve => listener.close(resolve));
const origin = `http://127.0.0.1:${port}`;
const authorization = ['Bearer', 'synthetic-workbench-preview'].join(' ');
const child = spawn(process.env.COMMERCE_PYTHON || 'python3', [path.join(root, 'commerce/qa/react_workbench_fixture.py')], {
  cwd: root,
  env: {
    ...process.env,
    COMMERCE_STATE: state,
    COMMERCE_PORT: String(port),
    COMMERCE_QA_MODEL_EVALUATIONS: '1',
  },
  stdio: ['ignore', 'ignore', 'pipe'],
});
let stderr = '';
child.stderr.on('data', chunk => stderr += chunk.toString());
const report = {
  scope: 'Isolated synthetic fixture; current shared UI artifact; Chromium only',
  completed: false,
  sourceStable: false,
  errors: [],
  external: [],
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
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await context.route('**/*', route => {
    const url = route.request().url();
    if (url.startsWith(origin + '/') || /^(data|blob|about):/.test(url)) return route.continue();
    report.external.push(new URL(url).origin);
    return route.abort();
  });
  const page = await context.newPage();
  page.on('pageerror', error => report.errors.push(error.message));
  await page.goto(origin + '/login?token=synthetic-workbench-preview');
  await page.goto(origin + '/workspace?tab=models');
  await page.locator('.r-model-row').first().waitFor();
  await page.locator('.r-model-evaluation-card').first().waitFor();
  assert.equal(await page.getByText('待完成审阅', { exact: true }).count(), 1);
  const pendingTarget = await page.locator('.r-model-review summary').boundingBox();
  assert.ok(pendingTarget && pendingTarget.height >= 44);
  report.checks.push({ name: 'evaluation_list_and_pending_case_rendered', passed: true });
  await page.screenshot({ path: path.join(output, 'models-before-review-1440-light.png'), fullPage: false });

  await page.locator('.r-model-evaluation-create summary').click();
  await page.locator('.r-eval-run-candidate').first().waitFor();
  const availableRun = page.locator('.r-eval-run-candidate').filter({ hasText: '尚未绑定评价集' }).first();
  await availableRun.waitFor();
  await availableRun.locator('input[type="checkbox"]').check();
  await page.getByLabel('评价范围', { exact: true }).fill('Synthetic model quality browser set');
  await page.getByLabel('我已核对模型、样本类型、评价范围和所选运行；创建不会自动审阅或通过任何案例。', { exact: true }).check();
  await page.locator('.r-model-evaluation-create').evaluate(element => element.scrollIntoView({ block: 'start' }));
  await page.screenshot({ path: path.join(output, 'models-create-form-1440-light.png'), fullPage: false });
  await page.getByRole('button', { name: '创建评价集', exact: true }).click();
  await page.getByText('已创建', { exact: false }).first().waitFor();
  await page.locator('.r-model-evaluation-card').nth(1).waitFor();
  assert.equal(await page.locator('.r-model-evaluation-card').count(), 2);
  assert.equal(await page.getByText('待完成审阅', { exact: true }).count(), 2);
  report.checks.push({ name: 'evaluation_created_from_selected_terminal_run', passed: true });

  await page.locator('.r-model-evaluation-card').first().locator('.r-model-review summary').click();
  await page.locator('.r-model-review-run-picker select').waitFor();
  assert.equal(await page.locator('.r-model-review-run-picker select option').count(), 2);
  report.checks.push({ name: 'matching_terminal_run_listed_without_content_export', passed: true });

  await page.getByRole('button', { name: '核验原运行', exact: true }).click();
  await page.locator('.r-model-run-evidence').waitFor();
  assert.match(await page.locator('.r-model-run-evidence').innerText(), /Synthetic evaluation creation answer/);
  report.checks.push({ name: 'explicit_run_evidence_read', passed: true });

  await page.getByLabel('审阅人', { exact: true }).fill('Synthetic browser reviewer');
  await page.getByLabel('备注', { exact: true }).fill('Synthetic domain review from the isolated browser.');
  const domainChecks = page.locator('.r-model-review-checks input[type="checkbox"]');
  assert.equal(await domainChecks.count(), 5);
  for (let index = 0; index < 5; index++) await domainChecks.nth(index).check();
  await page.getByLabel('接受这个答复', { exact: true }).check();
  await page.getByLabel('我已核对原运行、问题范围和五项检查，并确认以上结论由本人记录。', { exact: true }).check();
  const unnamedControls = await page.locator('.r-model-review form input, .r-model-review form select, .r-model-review form textarea').evaluateAll(elements => elements.filter(element => !element.name || !element.labels?.length).length);
  assert.equal(unnamedControls, 0);
  await page.screenshot({ path: path.join(output, 'models-review-form-1440-light.png'), fullPage: false });

  await page.getByRole('button', { name: '登记人工审阅', exact: true }).click();
  await page.getByText('评价通过', { exact: true }).waitFor();
  await page.getByText('已登记', { exact: false }).first().waitFor();
  assert.equal(await page.getByText('人工接受', { exact: true }).count(), 2);
  report.checks.push({ name: 'explicit_domain_and_human_review_recorded', passed: true });
  await page.screenshot({ path: path.join(output, 'models-reviewed-1440-light.png'), fullPage: false });

  await page.reload();
  await page.locator('.r-model-evaluation-card').first().waitFor();
  assert.equal(await page.getByText('评价通过', { exact: true }).count(), 1);
  assert.equal(await page.getByText('人工接受', { exact: true }).count(), 2);
  report.checks.push({ name: 'review_survives_reload', passed: true });

  const desktopMetrics = await page.evaluate(() => ({
    pageWidth: document.documentElement.scrollWidth,
    viewportWidth: innerWidth,
  }));
  assert.equal(desktopMetrics.pageWidth, desktopMetrics.viewportWidth);
  report.checks.push({ name: 'viewport_1440_light', passed: true });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#react-theme').selectOption('dark');
  await page.waitForFunction(() => !document.querySelector('#react-theme')?.disabled);
  await page.locator('.r-model-section-heading').scrollIntoViewIfNeeded();
  await page.locator('.r-model-evaluation-create summary').click();
  await page.locator('.r-eval-run-candidate').first().waitFor();
  await page.locator('.r-model-evaluation-create').evaluate(element => element.scrollIntoView({ block: 'start' }));
  await page.screenshot({ path: path.join(output, 'models-create-form-390-dark.png'), fullPage: false });
  const narrowMetrics = await page.evaluate(() => ({
    pageWidth: document.documentElement.scrollWidth,
    viewportWidth: innerWidth,
    evaluationHeading: document.querySelector('.r-model-evaluations h2')?.textContent,
  }));
  assert.equal(narrowMetrics.pageWidth, narrowMetrics.viewportWidth);
  assert.equal(narrowMetrics.evaluationHeading, '答案质量评价');
  const undersizedTargets = await page.locator('.r-model-evaluations button, .r-model-evaluations select, .r-model-evaluations input:not([type="checkbox"], [type="radio"]), .r-model-evaluations textarea, .r-model-evaluations summary').evaluateAll(elements => elements.filter(element => element.getClientRects().length && element.getBoundingClientRect().height < 44).length);
  assert.equal(undersizedTargets, 0);
  await page.screenshot({ path: path.join(output, 'models-reviewed-390-dark.png'), fullPage: false });
  report.checks.push({ name: 'viewport_390_dark', passed: true });
  report.checks.push({ name: 'narrow_controls_meet_44px', passed: true });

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
  await writeFile(path.join(output, 'model-evaluation-browser.json'), JSON.stringify(report, null, 2));
}
console.log(JSON.stringify({ completed: report.completed, checks: report.checks.length, screenshots: 6 }));
