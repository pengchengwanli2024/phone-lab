import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { transform } from 'esbuild';
import vm from 'node:vm';

// Exercise the actual load/submit methods without mounting React.
const source = await readFile(new URL('../src/cost-page.tsx', import.meta.url), 'utf8');
const load = source.slice(source.indexOf('  async function load(inspect'), source.indexOf('  useEffect(() => { void load();'));
const submit = source.slice(source.indexOf('  async function submit(action:'), source.indexOf('  async function confirmCurrency()'));
const compiled = (await transform(`${load}\n${submit}\nthis.run = async () => { await load(true); await submit('update'); await submit('calculate'); };`, { loader: 'ts' })).code;

test('failed product cost load preserves local input and blocks unrelated writes', async () => {
  const calls = [], errors = [];
  let fallbackReads = 0;
  const state = {
    caseId: 'exact-case', product: null,
    values: { price: '101' }, dirty: true, loaded: false,
    blocked: false, unknown: false, standardReview: null, workspaceReview: null, scenarioWriting: false,
    operation: { current: false }, version: { current: 0 },
    api: async (name) => { calls.push(name); throw Error('synthetic_target_unavailable'); },
    errorText: error => error.message,
    standardLoad: async () => { fallbackReads++; throw Error('must not fall back to another draft'); },
    setBusy() {}, setError(value) { errors.push(value); }, setProduct() {}, setLoaded() {},
    setMessage() {}, setBlocked(value) { state.blocked = value; },
    validateInput() { throw Error('submission must be blocked before validation'); },
  };
  vm.runInNewContext(compiled, state);
  await state.run();
  assert.equal(state.values.price, '101');
  assert.equal(fallbackReads, 0);
  assert.deepEqual(calls, ['commerce_workspace_get']);
  assert.ok(errors.includes('synthetic_target_unavailable'));
});
