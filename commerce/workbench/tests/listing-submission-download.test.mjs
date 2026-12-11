import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { transform } from 'esbuild';
import vm from 'node:vm';

const source = (await readFile(new URL('../src/listing-submission.tsx', import.meta.url), 'utf8'))
  .replace(/^import .*?;\n/gm, '')
  .replace(/^import '.*?';\n/gm, '');
const compiled = (await transform(source, { loader: 'tsx', format: 'cjs', jsx: 'transform', jsxFactory: 'element' })).code;

const text = n => (n == null ? '' : Array.isArray(n) ? n.map(text).join('') : typeof n === 'object' ? text(n.props?.children) : String(n));
function nodes(n, check) {
  if (n == null || typeof n !== 'object') return [];
  if (Array.isArray(n)) return n.flatMap(x => nodes(x, check));
  return [...(check(n) ? [n] : []), ...nodes(n.props?.children, check)];
}

const REQUEST_SHA = 'a'.repeat(64);
const PLAN_SHA = 'b'.repeat(64);
const PLAN_EVENT_SHA = 'c'.repeat(64);
const RELEASE_EVENT_SHA_1 = 'd'.repeat(64);
const RELEASE_EVENT_SHA_2 = 'e'.repeat(64);

function sampleView(releaseEventSha = RELEASE_EVENT_SHA_1) {
  return {
    release_event_sha256: releaseEventSha,
    import_readback_confirmed: true,
    resolution_evidence_ready: true,
    request_sha256: REQUEST_SHA,
    current: true,
    issues: [],
    blocked_reason: null,
    ready_to_prepare: false,
    compliance_gate: { status: 'PASS', missing_certs: [], blocking_reasons: [], expiring_reasons: [] },
    before: null,
    plan: {
      id: 'plan-1',
      sha256: PLAN_SHA,
      event_sha256: PLAN_EVENT_SHA,
      sku: 'SYN-SKU-1',
      body_sha256: 'f'.repeat(64),
      body: {
        items: [{
          name: 'Synthetic item',
          price: '1200',
          currency_code: 'RUB',
          images: ['https://example.invalid/1.jpg'],
          attributes: [],
          depth: 100,
          width: 100,
          height: 100,
          weight: 200,
          vat: '0',
        }],
      },
      before: { kind: 'existing', name: 'Old item', price: '1100', currency_code: 'RUB', images: [], attributes: [] },
      state: {
        status: 'owner_confirmed',
        dispatch_started: true,
        operator: 'Synthetic UI owner',
        error: null,
        task_id: '777777',
        completion_evidence: { platform_probe: { observed_at: '2026-12-11T00:00:00Z' } },
      },
      can_submit: false,
      fresh: true,
    },
    history: [{ id: 'plan-1' }],
    worker: null,
  };
}

function sampleExportFile(overrides = {}) {
  const payload = {
    schema: 'commerce-private-listing-owner-resolution-v1',
    request: { id: 'req-1', sha256: REQUEST_SHA },
    plan: { id: 'plan-1', sha256: PLAN_SHA },
    owner_declaration: { event_sha256: PLAN_EVENT_SHA, task_id: '777777' },
    ...overrides,
  };
  return {
    filename: 'listing-owner-resolution-plan-1.json',
    content: JSON.stringify(payload),
  };
}

function harness() {
  const hooks = [];
  const effects = [];
  const requests = [];
  const downloads = [];
  let cursor = 0;
  let tree;
  const props = {
    requestId: 'req-1',
    requestSha: REQUEST_SHA,
    eventSha: RELEASE_EVENT_SHA_1,
    active: true,
    dirty: false,
    busy: false,
    onChanged() {},
  };
  const ctx = {
    module: { exports: {} },
    exports: {},
    React: { Fragment: 'fragment' },
    Badge: 'badge',
    Button: 'button',
    ErrorNotice: 'error-notice',
    newKey: () => 'idem-key',
    errorText: e => (e instanceof Error ? e.message : String(e ?? '')),
    downloadListingDocument: (file, mediaType) => downloads.push({ file, mediaType }),
    element: (type, p, ...children) => (typeof type === 'function' ? type({ ...p, children }) : { type, props: { ...p, children } }),
    useState: initial => {
      const i = cursor++;
      if (!(i in hooks)) hooks[i] = typeof initial === 'function' ? initial() : initial;
      return [hooks[i], value => { hooks[i] = typeof value === 'function' ? value(hooks[i]) : value; }];
    },
    useRef: initial => {
      const i = cursor++;
      if (!(i in hooks)) hooks[i] = { current: initial };
      return hooks[i];
    },
    useEffect: (fn, deps) => {
      const i = cursor++;
      const old = hooks[i];
      if (!old || !deps || deps.some((v, j) => v !== old.deps?.[j])) {
        old?.cleanup?.();
        hooks[i] = { deps };
        effects.push(() => { hooks[i].cleanup = fn(); });
      }
    },
    api: (name, args) => new Promise((resolve, reject) => requests.push({ name, args, resolve, reject })),
  };
  ctx.exports = ctx.module.exports;
  vm.runInNewContext(compiled, ctx);

  const render = (next = {}, runEffects = true) => {
    Object.assign(props, next);
    cursor = 0;
    tree = ctx.module.exports.ListingSubmission(props);
    if (runEffects) {
      while (effects.length) effects.shift()();
    }
    return tree;
  };
  const unmount = () => {
    for (const h of hooks) h?.cleanup?.();
  };
  const settle = async () => {
    for (let n = 0; n < 12; n++) {
      await new Promise(setImmediate);
      render();
    }
  };
  return { render, unmount, settle, requests, downloads, props, get tree() { return tree; } };
}

test('resolution archive download survives concurrent release eventSha refresh from a newer readback', async () => {
  const h = harness();
  h.render();
  assert.equal(h.requests.length, 1);
  assert.equal(h.requests[0].name, 'commerce_listing_submission_get');
  h.requests[0].resolve(sampleView(RELEASE_EVENT_SHA_1));
  await h.settle();

  const btn = nodes(h.tree, n => n.type === 'button' && text(n) === '下载当次核对依据')[0];
  assert.ok(btn, 'expected resolution download button');

  // Start downloading the pinned owner-resolution archive
  btn.props.onClick();
  h.render();
  const exportReq = h.requests.find(r => r.name === 'commerce_listing_submission_resolution_export');
  assert.ok(exportReq, 'expected resolution_export RPC');

  // Simulate ListingReleasePanel's 600ms poll delivering a new release eventSha (second readback completed)
  // while resolution_export is still in flight
  h.render({ eventSha: RELEASE_EVENT_SHA_2 });
  const reloadReq = h.requests.filter(r => r.name === 'commerce_listing_submission_get')[1];
  assert.ok(reloadReq, 'expected background reload on eventSha change');

  // Resolve the in-flight export archive — download MUST still fire and must not be silently dropped
  exportReq.resolve(sampleExportFile());
  await h.settle();

  assert.equal(h.downloads.length, 1, 'download must complete even when eventSha updates mid-flight');
  assert.equal(h.downloads[0].file.filename, 'listing-owner-resolution-plan-1.json');
  assert.equal(h.downloads[0].mediaType, 'application/json;charset=utf-8');

  // Completing the background reload afterwards keeps the component clean
  reloadReq.resolve(sampleView(RELEASE_EVENT_SHA_2));
  await h.settle();
});

test('resolution archive download still aborts if tab becomes inactive or component unmounts mid-flight', async () => {
  const h = harness();
  h.render();
  h.requests[0].resolve(sampleView(RELEASE_EVENT_SHA_1));
  await h.settle();

  const btn = nodes(h.tree, n => n.type === 'button' && text(n) === '下载当次核对依据')[0];
  btn.props.onClick();
  h.render();
  const exportReq = h.requests.find(r => r.name === 'commerce_listing_submission_resolution_export');
  assert.ok(exportReq);

  // Switching tab away (active=false) or unmounting must still cancel the pending download
  h.render({ active: false });
  h.unmount();
  exportReq.resolve(sampleExportFile());
  await new Promise(setImmediate);
  await new Promise(setImmediate);

  assert.equal(h.downloads.length, 0, 'download must abort after leaving active scope / unmounting');
});

test('resolution archive rejects tampered hashes and surfaces integrity error', async () => {
  const h = harness();
  h.render();
  h.requests[0].resolve(sampleView(RELEASE_EVENT_SHA_1));
  await h.settle();

  const btn = nodes(h.tree, n => n.type === 'button' && text(n) === '下载当次核对依据')[0];
  btn.props.onClick();
  h.render();
  const exportReq = h.requests.find(r => r.name === 'commerce_listing_submission_resolution_export');
  exportReq.resolve(sampleExportFile({ plan: { id: 'plan-1', sha256: '0'.repeat(64) } }));
  await h.settle();

  assert.equal(h.downloads.length, 0, 'tampered archive must not download');
  assert.match(text(h.tree), /原核对依据完整性校验失败/);
});

test('resolution archive download aborts when requestSha changes mid-flight', async () => {
  const h = harness();
  h.render();
  h.requests[0].resolve(sampleView(RELEASE_EVENT_SHA_1));
  await h.settle();

  const btn = nodes(h.tree, n => n.type === 'button' && text(n) === '下载当次核对依据')[0];
  btn.props.onClick();
  h.render();
  const exportReq = h.requests.find(r => r.name === 'commerce_listing_submission_resolution_export');
  assert.ok(exportReq);

  h.render({ requestSha: '9'.repeat(64) });
  exportReq.resolve(sampleExportFile());
  await h.settle();

  assert.equal(h.downloads.length, 0, 'download must abort when requestSha changes');
});
