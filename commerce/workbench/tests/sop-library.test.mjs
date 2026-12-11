import test from 'node:test';
import assert from 'node:assert/strict';
import {build} from 'esbuild';
import {createRequire} from 'node:module';

const bundle=await build({entryPoints:['src/sop-library.tsx'],bundle:true,write:false,format:'cjs',
  platform:'node',loader:{'.css':'empty'},external:['react','react-dom/server'],nodePaths:[process.cwd()]});
const require=createRequire(process.cwd()+'/package.json'),module={exports:{}};
new Function('require','module','exports',bundle.outputFiles[0].text)(require,module,module.exports);
const {SOPLibrary}=module.exports,React=require('react'),{renderToStaticMarkup}=require('react-dom/server');

test('SOP page separates draft, publication, applicability and no-execution boundary',()=>{
  const html=renderToStaticMarkup(React.createElement(SOPLibrary,{demo:true}));
  assert.match(html,/可发布 SOP/);
  assert.match(html,/只能从同一范围、当前有效的 L2 事实创建草稿/);
  assert.match(html,/发布需再次核对步骤、适用范围、负责人和有效期/);
  assert.match(html,/不执行任何经营动作/);
  assert.match(html,/绑定已确认 L2 事实/);
  assert.doesNotMatch(html,/立即执行|自动执行/);
});
