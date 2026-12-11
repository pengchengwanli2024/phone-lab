import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { transform } from 'esbuild';

async function loadPureExports(relPath) {
  const src = await readFile(new URL(relPath, import.meta.url), 'utf8');
  const stripped = src
    .split('\n')
    .filter(line => !line.startsWith('import '))
    .join('\n');
  const { code } = await transform(stripped, { loader: 'tsx', format: 'cjs', target: 'es2022' });
  const mod = { exports: {} };
  const ctx = vm.createContext({
    exports: mod.exports,
    module: mod,
    React: { createElement() { return null; }, Fragment: Symbol('Fragment') },
    useEffect() {},
    useState: init => [typeof init === 'function' ? init() : init, () => {}],
    api: async () => ({}),
    errorText: e => String(e),
    Badge() { return null; },
    Button() { return null; },
    Empty() { return null; },
    ErrorNotice() { return null; },
    Panel() { return null; },
  });
  vm.runInContext(code, ctx);
  return mod.exports;
}

const opt = await loadPureExports('../src/optional-plugins.tsx');
const hubs = await loadPureExports('../src/hub-subtabs.tsx');
const nav = await loadPureExports('../src/navigation.ts');
const appSrc = await readFile(new URL('../src/app.tsx', import.meta.url), 'utf8');

test('optional plugin state defaults to compat (all enabled) and handles null gracefully', () => {
  const def = opt.defaultPluginState();
  assert.equal(def.profile, 'compat');
  assert.equal(def.loaded, false);
  assert.equal(def.hiddenNavViews.size, 0);
  assert.equal(opt.disabledPluginForRoute('intelligence', def), null);
  assert.equal(opt.disabledPluginForRoute('phones', def), null);
  assert.equal(opt.parsePluginState(null).hiddenNavViews.size, 0);
});

test('core profile and disabled_ids hide optional plugin routes and resolve disabled metadata', () => {
  const parsed = opt.parsePluginState({
    profile: 'core',
    disabled_ids: ['global_intel_3d', 'phone_wall'],
    plugins: [
      { id: 'global_intel_3d', label: '3D 全球情报', description: 'Optional 3D intel', enabled: false, nav_views: ['intelligence', 'exposure'] },
      { id: 'phone_wall', label: '多手机墙与控制', description: 'Optional phone wall', enabled: false, nav_views: ['phones'] },
    ],
    manifest: {
      profile: 'core',
      hidden_nav_views: ['intelligence', 'exposure', 'phones'],
    },
  });
  assert.equal(parsed.loaded, true);
  assert.equal(parsed.profile, 'core');
  assert.deepEqual([...parsed.hiddenNavViews].sort(), ['exposure', 'intelligence', 'phones']);
  assert.equal(opt.disabledPluginForRoute('intelligence', parsed)?.id, 'global_intel_3d');
  assert.equal(opt.disabledPluginForRoute('exposure', parsed)?.id, 'global_intel_3d');
  assert.equal(opt.disabledPluginForRoute('old:intelligence', parsed)?.id, 'global_intel_3d');
  assert.equal(opt.disabledPluginForRoute('phones', parsed)?.id, 'phone_wall');
  assert.equal(opt.disabledPluginForRoute('overview', parsed), null);
  assert.equal(opt.disabledPluginForRoute('orders', parsed), null);
});

test('selective plugin toggle only hides the disabled plugin routes', () => {
  const onlyIntelOff = opt.parsePluginState({
    profile: 'custom',
    plugins: [
      { id: 'global_intel_3d', label: '3D 全球情报', description: 'Optional 3D intel', enabled: false, nav_views: ['intelligence', 'exposure'] },
      { id: 'phone_wall', label: '多手机墙与控制', description: 'Optional phone wall', enabled: true, nav_views: ['phones'] },
    ],
  });
  assert.equal(onlyIntelOff.hiddenNavViews.has('intelligence'), true);
  assert.equal(onlyIntelOff.hiddenNavViews.has('exposure'), true);
  assert.equal(onlyIntelOff.hiddenNavViews.has('phones'), false);
  assert.equal(opt.disabledPluginForRoute('phones', onlyIntelOff), null);
  assert.equal(opt.disabledPluginForRoute('intelligence', onlyIntelOff)?.id, 'global_intel_3d');
});

test('consolidated primary hub routes stay within <=15 total (<=13 core + <=2 optional) and cover all labels', () => {
  const primary = [...hubs.PRIMARY_HUB_ROUTES];
  assert.ok(primary.length <= 15, `expected <=15 primary hubs, got ${primary.length}`);
  const optionalHubs = primary.filter(r => r in opt.OPTIONAL_ROUTE_PLUGIN);
  const coreHubs = primary.filter(r => !(r in opt.OPTIONAL_ROUTE_PLUGIN));
  assert.ok(coreHubs.length <= 13, `expected <=13 core hubs, got ${coreHubs.length}`);
  assert.ok(optionalHubs.length <= 2, `expected <=2 optional hubs, got ${optionalHubs.length}`);
  const covered = new Set([
    ...primary,
    ...hubs.HUB_GROUPS.flatMap(g => g.tabs.map(t => t.route)),
  ]);
  for (const route of Object.keys(nav.labels)) {
    assert.ok(covered.has(route), `route ${route} missing from hub consolidation`);
  }
});

test('Wave 3B native React de-iframe leaves only creative + optional intel/exposure outside migrated', () => {
  const match = appSrc.match(/const migrated = \[([^\]]+)\]/);
  assert.ok(match, 'migrated list must exist in app.tsx');
  const migrated = new Set([...match[1].matchAll(/'([^']+)'/g)].map(m => m[1]));
  const nonMigrated = Object.keys(nav.labels).filter(r => !migrated.has(r)).sort();
  assert.deepEqual(nonMigrated, ['creative', 'exposure', 'intelligence']);
  for (const nativeRoute of ['agent', 'organization', 'insights', 'support', 'connections', 'alerts', 'platforms', 'live', 'orders', 'products', 'restock', 'skills', 'research']) {
    assert.ok(migrated.has(nativeRoute), `${nativeRoute} must be native React`);
  }
});
