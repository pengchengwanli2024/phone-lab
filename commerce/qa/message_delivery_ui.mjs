// Isolated real-service message delivery manifest and operator receipt flow.
import assert from 'node:assert/strict';
import { access, mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { tmpdir, homedir } from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { pathToFileURL } from 'node:url';

const root = path.dirname(path.dirname(path.dirname(import.meta.filename)));
const output = path.resolve(process.env.QA_OUTPUT_DIR || path.join(root, '.commerce-state/verification/message-delivery-ui'));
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
const state = await mkdtemp(path.join(tmpdir(), 'phone-lab-message-delivery-'));
const listener = net.createServer();
await new Promise(resolve => listener.listen(0, '127.0.0.1', resolve));
const port = listener.address().port;
await new Promise(resolve => listener.close(resolve));
const origin = `http://127.0.0.1:${port}`;
const authorization = ['Bearer', 'synthetic-workbench-preview'].join(' ');
const child = spawn(process.env.COMMERCE_PYTHON || 'python3', [path.join(root, 'commerce/qa/react_workbench_fixture.py')], {
  cwd: root,
  env: { ...process.env, COMMERCE_STATE: state, COMMERCE_PORT: String(port), COMMERCE_QA_MESSAGE_DELIVERY: '1' },
  stdio: ['ignore', 'ignore', 'pipe'],
});
let stderr = '';
child.stderr.on('data', chunk => stderr += chunk.toString());
const report = {
  schema: 'message-delivery-browser-v1',
  scope: 'Reviewed support draft, local manifest and operator receipt; no provider transport; Chromium only',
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
  deliveryVerified: false,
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
  assert.ok(fixture.delivery_fixture?.draft_id);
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
  await page.goto(origin + '/workspace?tab=deliveries&demo=true');
  await page.getByRole('heading', { name: '消息投递', exact: true, level: 1 }).waitFor();
  await page.getByLabel('客服草稿').waitFor();
  await page.locator('.r-delivery-draft blockquote').waitFor();
  assert.match(await page.locator('.r-delivery-draft').innerText(), /合成买家回复/);
  await page.getByLabel('外部渠道').selectOption('feishu');
  report.checks.push({ name: 'reviewed_draft_and_channel_rendered', passed: true });

  await page.getByLabel('脱敏接收引用', { exact: true }).fill('chat.synthetic-001');
  await page.getByRole('checkbox', { name: /我已核对准确草稿/ }).check();
  await page.getByRole('button', { name: '准备外部发送', exact: true }).click();
  await page.getByRole('heading', { name: '发送清单 · 待外部发送', exact: true }).waitFor();
  assert.match(await page.locator('.r-delivery').innerText(), /本页不会调用飞书/);
  assert.match(await page.locator('.r-delivery-manifest').innerText(), /未验收/);
  report.checks.push({ name: 'manifest_prepared_without_transport', passed: true });

  await page.getByLabel('外部消息标识').fill('external-message-1');
  await page.getByLabel('回执依据').fill('synthetic-channel-receipt-1');
  await page.getByRole('checkbox', { name: /我确认这是外部渠道产生/ }).check();
  await page.getByRole('button', { name: '登记外部回执', exact: true }).click();
  await page.getByRole('heading', { name: '发送清单 · 已登记发送', exact: true }).waitFor();
  assert.match(await page.locator('.r-delivery-manifest').innerText(), /external-message-1/);
  assert.match(await page.locator('.r-delivery-manifest').innerText(), /未独立验证/);

  await page.getByLabel('回执结果').selectOption('unknown');
  await page.getByLabel('回执依据').fill('synthetic-query-without-response');
  await page.getByRole('checkbox', { name: /我确认这是外部渠道产生/ }).check();
  await page.getByRole('button', { name: '登记外部回执', exact: true }).click();
  await page.getByRole('heading', { name: '发送清单 · 结果未知', exact: true }).waitFor();
  assert.match(await page.locator('.r-delivery-manifest').innerText(), /synthetic-query-without-response/);
  report.checks.push({ name: 'operator_receipts_saved_and_unverified', passed: true });
  await page.screenshot({ path: path.join(output, 'message-delivery-1440-light.png'), fullPage: false });

  await page.reload();
  await page.getByRole('heading', { name: '消息投递', exact: true, level: 1 }).waitFor();
  const history = page.getByRole('region', { name: '最近发送清单', exact: true });
  await history.waitFor();
  await history.getByRole('button', { name: /查看 .* 的发送清单/ }).first().click();
  await page.getByRole('region', { name: '发送清单与人工回执', exact: true }).waitFor();
  const manifest = page.getByRole('region', { name: '发送清单与人工回执', exact: true });
  assert.match(await manifest.innerText(), /external-message-1/);
  assert.match(await manifest.innerText(), /synthetic-query-without-response/);
  assert.match(await manifest.innerText(), /未独立验证/);
  await page.waitForFunction(() => document.activeElement?.getAttribute('aria-label') === '发送清单与人工回执');
  report.checks.push({ name: 'history_reopens_exact_manifest', passed: true });
  const desktopMetrics = await page.evaluate(() => ({ pageWidth: document.documentElement.scrollWidth, viewportWidth: innerWidth }));
  assert.equal(desktopMetrics.pageWidth, desktopMetrics.viewportWidth);
  report.checks.push({ name: 'viewport_1440_light', passed: true });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#react-theme').selectOption('dark');
  await page.waitForFunction(() => document.documentElement.dataset.resolvedTheme === 'dark');
  await manifest.scrollIntoViewIfNeeded();
  const narrowMetrics = await page.evaluate(() => ({ pageWidth: document.documentElement.scrollWidth, viewportWidth: innerWidth }));
  assert.equal(narrowMetrics.pageWidth, narrowMetrics.viewportWidth);
  const undersized = await page.locator('.r-delivery').locator('button, input:not([type=checkbox], [type=radio], [type=file]), select, textarea, summary').evaluateAll(elements => elements
    .filter(element => element.getClientRects().length && element.getBoundingClientRect().height < 44)
    .map(element => ({ tag: element.tagName, text: element.textContent?.trim(), height: element.getBoundingClientRect().height })));
  assert.deepEqual(undersized, []);
  await page.screenshot({ path: path.join(output, 'message-delivery-390-dark.png'), fullPage: false });
  report.checks.push({ name: 'viewport_390_dark', passed: true });
  report.checks.push({ name: 'narrow_controls_meet_44px', passed: true });

  for (const tool of [
    'commerce_message_delivery_prepare',
    'commerce_message_delivery_record_receipt',
    'commerce_message_delivery_get',
    'commerce_message_delivery_list',
  ]) assert.ok(report.tools.includes(tool), `Missing ${tool}`);
  const forbidden = new Set([
    'commerce_live_sync',
    'commerce_platform_sync',
    'commerce_message_delivery_send',
    'commerce_listing_submission_submit',
  ]);
  assert.deepEqual([...new Set(report.tools)].filter(name => forbidden.has(name)), []);
  report.checks.push({ name: 'no_channel_send_or_automatic_retry', passed: true });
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
  await writeFile(path.join(output, 'message-delivery-browser.json'), JSON.stringify(report, null, 2) + '\n');
}
console.log(JSON.stringify({ completed: report.completed, checks: report.checks.length, screenshots: 2 }));
if (!report.completed) {
  console.error(report.fatal || 'Message delivery browser acceptance failed');
  process.exitCode = 1;
}
