/** State helpers for the Ozon selection→listing wizard. Pure, testable, no I/O. */
export type View = 'candidates' | 'verify' | 'content' | 'receipt';
export const views: View[] = ['candidates', 'verify', 'content', 'receipt'];
export const viewTitles: Record<View, string> = {
  candidates: '候选池',
  verify: '核验台',
  content: '素材与俄语稿',
  receipt: '审阅与回执',
};
export const viewTools: Record<View, string> = {
  candidates: 'commerce_ozon_candidate_pool',
  verify: 'commerce_ozon_selection_preflight',
  content: 'commerce_listing_lineage_audit',
  receipt: 'commerce_ozon_receipt_states',
};
export const branchTool = 'commerce_ozon_branch_contribution';
export const retroTool = 'commerce_ozon_trial_retrospect';
/** Each backend tool names its payload differently; keep that mapping in one place. */
export function viewArgs(view: View, value: unknown): Record<string, unknown> {
  return view === 'content' ? { document: value } : { input: value };
}
export const economicsTool = 'commerce_ozon_dual_economics';

export interface Issue { code: string; label: string; detail: string; tone: 'danger' | 'warning' | 'gray' | 'blue' }

const words: Record<string, string> = {
  candidate_invalid_source: '线索来源不在允许的三类之内',
  candidate_invalid_license_scope: '许可范围无效',
  candidate_duplicate_id: '线索 ID 重复',
  candidate_cross_source_repost: '跨来源转载不能自动合并',
  candidate_invalid_metrics: '评分维度或取值无效',
  preflight_invalid_input: '核验输入字段缺失或多余',
  preflight_invalid_sources: '来源清单为空或过多',
  preflight_invalid_admission: '准入结论字段无效',
  preflight_duplicate_source_id: '来源 ID 重复',
  preflight_invalid_specs: '规格字段无效',
  preflight_invalid_evidence_grade: '证据等级无效',
  branch_invalid_rate: '分支占比须在 0 到 1 之间',
  branch_rates_must_sum_to_one: '分支占比之和必须为 1',
  branch_invalid_settlement: '分支净结算数值无效',
  branch_invalid_cancel_rate: '未发货取消占比须在 0 到 1 之间',
  retro_invalid_batch_period: '请核对批次起止日期，结束日期须等于或晚于开始日期。',
  retro_invalid_mature_flag: '请明确填写批次是否成熟。',
  retro_invalid_route_changed: '请明确填写批次是否更换线路。',
  retro_settled_exceeds_shipped: '结算单数超过已发单数，请核对两者是否属于同一批次。',
  retro_invalid_currency: '请填写三位大写币种代码。',
  retro_currency_mismatch: '预估和实际贡献的币种不同，请统一口径后再比较。',
  retro_settlement_currency_mismatch: '结算币种与贡献币种不同，请先按同币种口径核对。',
  retro_branch_set_mismatch: '预估和实际包含的分支不同，请使用相同的分支。',
  retro_invalid_branch_rates: '请检查各分支占比，取值须为 0 到 1 的数字。',
  retro_branch_rates_must_sum_to_one: '预估和实际各自的分支占比之和须为 1。',
  retro_invalid_stop_loss: '止损线须为有效的非负金额。',
  invalid_orders_shipped: '请填写有效的已发单数。',
  invalid_orders_settled: '请填写有效的结算单数。',
  invalid_stockout_days: '请填写有效的断货天数。',
  receipt_invalid_import_status: '导入结果状态无效',
  receipt_invalid_sellability: '可售性状态无效',
  lineage_invalid_document: '文案血缘文档结构不完整',
};
export function issueText(code: string): string {
  if (words[code]) return words[code];
  if (code.startsWith('lineage_')) return '文案血缘校验未通过：' + code.slice(8);
  if (code.startsWith('preflight_')) return '核验未通过：' + code.slice(10);
  return code;
}

export function parseJson(text: string, name: string): unknown {
  const value = text.trim();
  if (!value) throw Error(name + ' 为空，请先填入或使用合成示例');
  try {
    return JSON.parse(value);
  } catch {
    throw Error(name + ' 不是合法 JSON');
  }
}

/** A candidate row is scoreable only when its licence permits external review use. */
export function candidateSummary(result: any): { total: number; unknown: number; blocked: number; merged: number; label: string } {
  const total = Number(result?.unique_count || 0);
  const unknown = Number(result?.unknown_candidates || 0);
  const blocked = Number(result?.license_blocked_candidates || 0);
  const merged = Array.isArray(result?.deduplicated) ? result.deduplicated.length : 0;
  return { total, unknown, blocked, merged, label: `${total} 条可研究 · ${merged} 条重复合并 · ${unknown} 条未评估 · ${blocked} 条许可受限` };
}

/** The publish button may only light up when the backend says every gate passed. */
export function publishEnabled(result: any): boolean {
  return result?.status === 'READY_FOR_SUBMISSION' && result?.external_publish_button_enabled === true;
}

export function publishReasons(result: any): string[] {
  const out: string[] = [];
  if (Array.isArray(result?.diagnostic_summary)) out.push(...result.diagnostic_summary);
  if (Array.isArray(result?.conflicts)) {
    for (const c of result.conflicts) out.push(c.message || c.code);
  }
  for (const key of ['saleable', 'importable', 'shippable']) {
    const gate = result?.admission_gates?.[key];
    if (gate && !gate.ready && gate.action_required) out.push(gate.action_required);
  }
  if (result?.approval?.status === 'invalidated_by_material_change') out.push('资料已变更，旧审批失效，须重新审批当前版本');
  return Array.from(new Set(out));
}

export function receiptSummary(result: any): { sellable: boolean; blockers: string[]; label: string } {
  const blockers = Array.isArray(result?.blockers) ? result.blockers : [];
  const observed = result?.sellability_evidence;
  const sellable = result?.can_show_sellable === true && result.platform_verified === false
    && observed?.status === 'purchasable' && !!observed.observed_at && !!observed.source_ref;
  const label = sellable ? '资料显示观察时可购买'
    : blockers.length ? `${blockers.length} 个阶段仍需核对` : '请使用带观察时间和来源的地区回执';
  return { sellable, blockers, label };
}

const receiptScope = {store_ref:'ozon-demo',sku:'TOE-WARMER-5PAIR',task_id:'task-synthetic-123'};
const receiptProduct = {...receiptScope,product_id:'synthetic-product-1'};

export const samples = {
  candidates: {
    now: '2026-11-23T12:00:00Z',
    candidates: [
      { id: 'c1', source: 'ozon_trending', title_ru: 'Грелка для ног 5 пар', collected_at: '2026-11-20T00:00:00Z', region: 'RU', unit: 'pair', license_scope: 'public_register_only', metrics: { ru_demand: 4, differentiation: 3 } },
      { id: 'c2', source: 'ozon_trending', title_ru: 'грелка  для ног 5 пар', collected_at: '2026-11-21T00:00:00Z', region: 'RU', unit: 'pair', original_id: 'c1' },
      { id: 'c3', source: 'domestic_new_arrival', title_ru: '五双装暖足贴', collected_at: '2026-11-22T00:00:00Z', region: 'CN', unit: 'set', domestic_only: true, license_scope: 'import_allowed', metrics: { ru_demand: 2, differentiation: 2, supply_fulfilment: 4, stress_contribution: 3 } },
      { id: 'c4', source: 'authorized_report', title_ru: 'Отчёт по нише', collected_at: '2026-11-22T00:00:00Z', region: 'RU', unit: 'report', license_scope: 'no_external_use' },
    ],
  } as Record<string, unknown>,
  verify: {
    now: '2026-11-23T12:00:00Z',
    target: { sku: 'TOE-WARMER-5PAIR', product_kind: 'foot_warmer_5pair', pack_count: 5, pack_unit: 'pair', variant: '3D彩袋五对装', body_part: 'foot', power_source: 'iron_oxidation' },
    sources: [
      { id: 'src_article_comp', kind: 'article', grade: 'source_shown', label: '文章竞品（5片/8小时）', specs: { product_kind: 'foot_warmer_5pair', pack_count: 5, pack_unit: 'piece', duration_hours: 8, temperature_c: 52 } },
      { id: 'src_gen_main_image', kind: 'generated_image', grade: 'ai_extracted_unverified', label: '生成主图（1片/10小时）', specs: { product_kind: 'foot_warmer_5pair', pack_count: 1, pack_unit: 'piece', duration_hours: 10, temperature_c: 52 } },
      { id: 'src_detail_draft', kind: 'listing_draft', grade: 'ai_extracted_unverified', label: '详情页草稿（65℃）', specs: { product_kind: 'foot_warmer_5pair', pack_count: 5, pack_unit: 'pair', duration_hours: 8, temperature_c: 65 } },
      { id: 'src_body_warmer', kind: 'competitor', grade: 'source_shown', label: '身体暖贴竞品', specs: { product_kind: 'body_warmer', pack_count: 10, pack_unit: 'piece', duration_hours: 12, temperature_c: 55 } },
      { id: 'src_powered_shawl', kind: 'competitor', grade: 'source_shown', label: 'USB有源发热披肩', specs: { product_kind: 'powered_shawl', pack_count: 1, pack_unit: 'piece', duration_hours: 4, temperature_c: 45 } },
    ],
    claims: [
      { id: 'CLM-DURATION', dimension: 'duration_hours', statement: '持续发热 10 小时', source_ids: ['src_gen_main_image'] },
      { id: 'CLM-TEMP', dimension: 'temperature_c', statement: '恒温 65℃ 暖足', source_ids: ['src_detail_draft'] },
    ],
  } as Record<string, unknown>,
  content: {
    facts: [
      { id: 'F-001', dimension: '装数', statement: '每袋五双装，彩袋包装', proof: ['合成示例-包装实拍'] },
      { id: 'F-002', dimension: '温度', statement: '平均温度 50℃，持续 8 小时', proof: [] },
    ],
    claims: [
      { id: 'C-001', statement: '五双装更划算', fact_ids: ['F-001'] },
      { id: 'C-002', statement: '持续发热 10 小时', fact_ids: ['F-002'] },
    ],
    fields: [
      { id: 'Title', channel: 'Ozon RU', text: 'Грелка для ног, 5 пар', claim_ids: ['C-001'], version: 'v1' },
      { id: 'Bullet_1', channel: 'Ozon RU', text: 'Держит тепло 10 часов', claim_ids: ['C-002'], version: 'v1' },
    ],
    restricted_terms: [{ term: 'лечебный', reason: '合成示例：无医疗器械依据' }],
  } as Record<string, unknown>,
  receipt: {
    store_ref: receiptScope.store_ref, sku: receiptScope.sku, now: '2026-11-23T12:00:00Z',
    local_review: { reviewed: true, fingerprint_sha256: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' },
    submission: { plan_sha256: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', approved: true, store_ref: receiptScope.store_ref, sku: receiptScope.sku, attempts: 1 },
    platform: { ...receiptScope, http_status: 200, received_at: '2026-11-23T09:00:00Z' },
    import_result: { ...receiptScope, status: 'completed', product_ids: [receiptProduct.product_id] },
    review_result: { ...receiptProduct, status: 'approved', moderated_at: '2026-11-23T10:00:00Z' },
    region_sellability: { ...receiptProduct, region: 'RU', status: 'purchasable',
                          observed_at: '2026-11-23T11:00:00Z', source_ref: '合成示例地区回执' },
  } as Record<string, unknown>,
  retro: {
    store_ref: 'ozon-demo', sku: 'TOE-WARMER-5PAIR', settlement_currency: 'RUB',
    batch: { batch_id: 'B-001', period_start: '2026-10-01', period_end: '2026-10-31',
             fulfillment_route_id: 'CN-RU-LAND-01', mature: true, orders_shipped: 120, orders_settled: 96 },
    predicted: { per_shipped_order: 69.5, currency: 'RUB',
                 branch_rates: { delivered: 0.85, unopened_rejected: 0.10, post_delivery_return: 0.05 },
                 basis_note: '合成示例-计划口径' },
    actual: { per_shipped_order: 61.2, currency: 'RUB',
              branch_rates: { delivered: 0.85, unopened_rejected: 0.10, post_delivery_return: 0.05 },
              evidence_ref: '合成示例-结算回执' },
    stop_loss: 50,
  } as Record<string, unknown>,
  branch: {
    currency: 'RUB', settlement_currency: 'RUB',
    mature_batch: { batch_id: 'B-001', period_start: '2026-10-01', period_end: '2026-10-31', fulfillment_route_id: 'CN-RU-LAND-01', store_ref: 'ozon-demo' },
    branches: [
      { branch: 'delivered', rate: 0.85, net_settlement: 100, source_ref: 'synthetic-settlement' },
      { branch: 'unopened_rejected', rate: 0.10, net_settlement: -80, source_ref: 'synthetic-settlement' },
      { branch: 'post_delivery_return', rate: 0.05, net_settlement: -150, source_ref: 'synthetic-settlement' },
    ],
    pre_shipment_cancelled_rate: 0.03,
  } as Record<string, unknown>,
};
