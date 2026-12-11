import { build, transform } from 'esbuild';
import { readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { inlineLegacy, packDocument, inlineDocuments, separateLegacyMap } from './embed.mjs';
import { sourceFiles } from './source-inputs.mjs';
import { zodV3SchemaKind } from './zod-v3-schema-kind.mjs';
const root = path.dirname(fileURLToPath(import.meta.url));
const web = path.resolve(root, '../web');
execFileSync(process.env.COMMERCE_PYTHON || 'python3', [path.resolve(root, '../a2ui/build_contract.py'), '--check'], { stdio: 'inherit' });
execFileSync(process.env.COMMERCE_PYTHON || 'python3', [path.resolve(root, '../skills_ui_build.py'), '--check'], { stdio: 'inherit' });
async function inline(template, css, js, prepareScript = script => script) {
  const [html, styles, script] = await Promise.all([template, css, js].map(file => readFile(path.join(web, file), 'utf8')));
  return inlineLegacy(html, styles, await prepareScript(script));
}
// Compact the embedded copy while keeping the standalone bundle readable.
const compactEmbeddedScript = async script => (await transform(script, {
  minifyWhitespace: true, charset: 'utf8', legalComments: 'inline',
})).code;
const systemPages = await build({
  absWorkingDir: root, entryPoints: ['src/system-pages.ts'], outfile: 'system-pages.js',
  bundle: true, minify: true, target: ['chrome120', 'safari17'], format: 'iife',
  charset: 'utf8', legalComments: 'eof', write: false, loader: { '.css': 'empty' },
  plugins: [{ name: 'shared-workbench-runtime', setup(builder) {
    builder.onResolve({ filter: /^(react(?:\/jsx-runtime)?|\.\/(api|ui))$/ }, args => ({
      path: args.path, namespace: 'workbench-runtime',
    }));
    builder.onLoad({ filter: /.*/, namespace: 'workbench-runtime' }, args => ({
      contents: `module.exports = window.CommerceSystemRuntime[${JSON.stringify(args.path)}];`,
    }));
  } }],
});
const systemScript=systemPages.outputFiles[0].text;
const result = await build({
  absWorkingDir: root, entryPoints: ['src/app.tsx'], bundle: true, minify: true,
  target: ['chrome120', 'safari17'], format: 'iife', legalComments: 'eof', charset: 'utf8',
  write: false, outfile: 'workbench.js', metafile: true,
  plugins: [zodV3SchemaKind, { name: 'unused-optional-catalog-assets', setup(builder) {
    // This catalog contains no maps or math/Markdown components. Do not add
    // their optional libraries or fonts to the offline business artifact.
    builder.onResolve({ filter: /^maplibre-gl$/ }, () => ({ path: 'maplibre-gl', namespace: 'unavailable-map' }));
    builder.onLoad({ filter: /.*/, namespace: 'unavailable-map' }, () => ({ contents: 'throw new Error("Map components are not registered in the Commerce catalog"); export default null;', loader: 'js' }));
    builder.onLoad({ filter: /katex[\\/]dist[\\/]katex\.min\.css$/ }, () => ({ contents: '', loader: 'css' }));
    // zod re-exports all ~60 locales through one barrel (about 260 KiB). Nothing here calls
    // z.locales; the default English messages are imported directly by zod, not via the barrel.
    builder.onResolve({ filter: /^\.\.\/locales\/index\.js$/ }, args => /[\\/]zod[\\/]v4[\\/]/.test(args.importer) ? { path: path.resolve(path.dirname(args.importer), '../locales/en.js').replace(/en\.js$/, 'en-only.js'), namespace: 'zod-english-locale' } : undefined);
    builder.onLoad({ filter: /.*/, namespace: 'zod-english-locale' }, args => ({ contents: 'export { default as en } from ' + JSON.stringify(args.path.replace(/en-only\.js$/, 'en.js')) + ';', loader: 'js', resolveDir: path.dirname(args.path) }));
  } }],
  define: { 'process.env.NODE_ENV': '"production"', __LEGACY_HTML__: JSON.stringify('inline:legacy'),
    __PRODUCT_HTML__: JSON.stringify('inline:product'),
    __SYSTEM_PAGES_SHA256__: JSON.stringify(createHash('sha256').update(systemScript).digest('hex')) },
});
// Write data first so an older running server can read the updated template
// without a new resource endpoint or a server reload.
const templatePath=path.join(web,'workbench.html');
const [mapScript, mapProxy] = await Promise.all([
  readFile(path.join(web,'intel-map.bundle.js'),'utf8'),
  readFile(path.join(root,'embedded-map-proxy.js'),'utf8'),
]);
await writeFile(templatePath,inlineDocuments(await readFile(templatePath,'utf8'),{
  // Small business documents arrive before optional graphics. Completion
  // markers let each module initialize without waiting for the map tail.
  product:packDocument(await inline('product-workspace.html','product-workspace.bundle.css','product-workspace.bundle.js',compactEmbeddedScript)),
  legacy:packDocument(await inline('index.html','style.css','app.js',script=>compactEmbeddedScript(separateLegacyMap(script,mapScript,mapProxy)))),
  'intel-map':packDocument(mapScript),
},{'system-pages':packDocument(systemScript)}));
for (const output of result.outputFiles) {
  const name = output.path.endsWith('.css') ? 'workbench.bundle.css' : 'workbench.bundle.js';
  // No inline script can close its containing tag, including embedded legacy pages.
  await writeFile(path.join(web, name), output.text.replace(/<\/script/gi, '<\\/script'));
  console.log(name, Math.round(output.contents.length / 1024) + ' KiB');
}
const sources=sourceFiles;
const digest = async file => createHash('sha256').update(await readFile(file)).digest('hex');
const manifest = { sources: {}, outputs: {} };
for (const file of sources.sort()) manifest.sources[path.relative(path.resolve(root,'..'),file)] = await digest(file);
for (const name of ['workbench.bundle.js','workbench.bundle.css']) manifest.outputs['web/'+name] = await digest(path.join(web,name));
await writeFile(path.join(web,'workbench.sources.json'),JSON.stringify(manifest,null,2)+'\n');
