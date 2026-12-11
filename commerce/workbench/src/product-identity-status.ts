export interface ProductIdentityMapping {
  id:string;
  source_case_id:string;
  target_case_id:string;
  target_sku:string;
  target_product_id:string;
  target_store_ref:string;
  target_platform:string;
  target_market:string;
  variant_spec:string;
  evidence_ref:string;
  revision:number;
  status:'active'|'stale'|'withdrawn';
  stale_reason?:string|null;
  withdrawn_reason?:string|null;
}

export interface ProductIdentityReview {
  state:'unavailable'|'unmapped'|'active'|'stale'|'withdrawn';
  label:string;
  tone:'gray'|'blue'|'success'|'warning';
  detail:string;
  actionLabel:string;
}

export function identityDirectory(value:{items?:ProductIdentityMapping[]}|null|undefined):Map<string,ProductIdentityMapping>|null {
  if(!value||!Array.isArray(value.items))return null;
  return new Map(value.items.filter(item=>item&&typeof item.source_case_id==='string').map(item=>[item.source_case_id,item]));
}

export function identityForProduct(
  product:{id?:string;primary_case_id?:string;case_ids?:string[]},
  directory:Map<string,ProductIdentityMapping>|null,
):ProductIdentityMapping|undefined {
  if(!directory)return undefined;
  for(const id of [product.primary_case_id,...product.case_ids||[],product.id]){
    if(id&&directory.has(id))return directory.get(id);
  }
  return undefined;
}

export function identityReview(mapping:ProductIdentityMapping|undefined,loaded:boolean):ProductIdentityReview {
  if(!loaded)return {state:'unavailable',label:'身份状态未读回',tone:'gray',detail:'不能据此判断候选是否已关联真实 SKU',actionLabel:'查看商品身份'};
  if(!mapping)return {state:'unmapped',label:'待关联真实 SKU',tone:'warning',detail:'候选仍独立，不自动匹配库存',actionLabel:'关联真实商品'};
  if(mapping.status==='active')return {state:'active',label:'已关联真实 SKU',tone:'success',detail:`${mapping.target_sku} · ${mapping.target_store_ref}`,actionLabel:'查看商品身份'};
  if(mapping.status==='stale')return {state:'stale',label:'身份需重新核对',tone:'warning',detail:`原关联 ${mapping.target_sku} · 来源或目标已变化`,actionLabel:'核对商品身份'};
  return {state:'withdrawn',label:'身份关联已撤回',tone:'gray',detail:`原目标 ${mapping.target_sku} 保留供复核`,actionLabel:'查看撤回记录'};
}
