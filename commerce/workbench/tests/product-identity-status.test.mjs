import assert from 'node:assert/strict';
import test from 'node:test';
import {build} from 'esbuild';

const bundle=await build({entryPoints:['src/product-identity-status.ts'],bundle:true,format:'cjs',write:false,platform:'node'});
const module={exports:{}};new Function('module','exports',bundle.outputFiles[0].text)(module,module.exports);
const {identityDirectory,identityForProduct,identityReview}=module.exports;
const mapping=(extra={})=>({id:'map-1',source_case_id:'candidate-a',target_case_id:'inventory-a',target_sku:'SELLER-SKU',target_product_id:'9001',target_store_ref:'store-a',target_platform:'ozon',target_market:'RU',variant_spec:'blue',evidence_ref:'synthetic:evidence',revision:1,status:'active',...extra});

test('candidate lookup uses primary and every explicit fulfillment work item',()=>{
  const directory=identityDirectory({items:[mapping()]});
  assert.equal(identityForProduct({primary_case_id:'candidate-a'},directory)?.target_sku,'SELLER-SKU');
  assert.equal(identityForProduct({primary_case_id:'inventory-a',case_ids:['inventory-a','candidate-a']},directory)?.target_sku,'SELLER-SKU');
  assert.equal(identityForProduct({primary_case_id:'other'},directory),undefined);
});

test('unread, unmapped, active, stale and withdrawn remain distinct',()=>{
  assert.equal(identityReview(undefined,false).state,'unavailable');
  assert.equal(identityReview(undefined,true).state,'unmapped');
  assert.equal(identityReview(mapping(),true).state,'active');
  assert.equal(identityReview(mapping({status:'stale'}),true).state,'stale');
  assert.equal(identityReview(mapping({status:'withdrawn'}),true).state,'withdrawn');
  assert.match(identityReview(undefined,true).detail,/不自动匹配库存/);
  assert.match(identityReview(mapping({status:'stale'}),true).detail,/已变化/);
});

test('malformed or absent lists are unread rather than a successful empty mapping',()=>{
  assert.equal(identityDirectory(null),null);
  assert.equal(identityDirectory({}),null);
  assert.equal(identityDirectory({items:[]})?.size,0);
});
