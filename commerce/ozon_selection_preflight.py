"""Stateless Ozon selection-to-listing preflight: variant conflicts, 3 admission gates, and dual cost scenarios.

Implements the first-version deterministic contracts from the Ozon selection/listing design:
1. Variant, claim, and safety conflict audit (e.g., 5 pieces/8h vs 1 piece/10h vs detail temperature;
   body warmers, 5-pair foot warmers, and powered shawls never inherit evidence across product kinds).
2. Three independent admission gates: saleable (category/compliance), importable (HS/certification/RU label),
   and shippable (carrier written conclusion for exact SKU/packaging/warehouse/route with route_id and expiry).
3. Dual-scenario (baseline + conservative) unit economics with explicit empty-vs-zero semantics and
   four order-outcome branches (delivered, unopened_rejected, opened_rejected, post_delivery_return;
   pre-shipment cancellations tracked separately).
"""
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import math
import re

from operations_analysis import number

SCHEMA = 'commerce-ozon-selection-preflight-v1'
ECONOMICS_SCHEMA = 'commerce-ozon-dual-economics-v1'
READ_ONLY = frozenset({'commerce_ozon_selection_preflight', 'commerce_ozon_dual_economics',
                        'commerce_ozon_candidate_pool', 'commerce_ozon_branch_contribution',
                        'commerce_ozon_receipt_states', 'commerce_ozon_trial_retrospect'})
CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
SOURCE_KINDS = ('article', 'competitor', 'supplier_quote', 'packaging_photo', 'lab_test',
                'generated_image', 'listing_draft', 'carrier_confirmation')
EVIDENCE_GRADES = ('source_shown', 'ai_extracted_unverified', 'human_approved', 'platform_readback', 'conflict_or_expired')
SPEC_KEYS = ('product_kind', 'pack_count', 'pack_unit', 'duration_hours', 'temperature_c', 'body_part', 'power_source')
SAFETY_KEYS = ('duration_hours', 'temperature_c', 'body_part')
GATES = ('saleable', 'importable', 'shippable')
GATE_LABELS = {'saleable': '准售结论（类目/禁限售/宣称）',
               'importable': '进口与申报结论（HS/认证/俄文标签）',
               'shippable': '承运线路结论（SKU/发运包装/仓/线路书面确认）'}
BRANCHES = ('delivered', 'unopened_rejected', 'opened_rejected', 'post_delivery_return')


def _digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _object(value, required, optional=()):
    if type(value) is not dict or set(value) - set(required) - set(optional) or set(required) - set(value):
        raise ValueError('preflight_invalid_input')


def _text(value, field, limit=500, allow_empty=False):
    if type(value) is not str or len(value) > limit or CONTROL.search(value):
        raise ValueError('preflight_invalid_' + field)
    cleaned = value.strip()
    if not allow_empty and not cleaned:
        raise ValueError('preflight_invalid_' + field)
    return cleaned


def _instant(value, field):
    text = _text(value, field, 64)
    try:
        dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
        if dt.utcoffset() is None:
            raise ValueError()
        return dt.timestamp()
    except (ValueError, TypeError, OverflowError):
        raise ValueError('preflight_invalid_' + field) from None


def _spec(raw):
    if raw is None:
        return {}
    if type(raw) is not dict or set(raw) - set(SPEC_KEYS):
        raise ValueError('preflight_invalid_specs')
    out = {}
    for key in ('product_kind', 'pack_unit', 'body_part', 'power_source'):
        if raw.get(key) not in (None, ''):
            out[key] = _text(raw[key], key, 120)
    for key in ('pack_count', 'duration_hours', 'temperature_c'):
        if raw.get(key) not in (None, ''):
            val = number(raw[key], key, minimum=1 if key == 'pack_count' else Decimal('0.1'),
                         maximum=10000, integer=key == 'pack_count')
            out[key] = int(val) if key == 'pack_count' else float(val)
    return out


def _gate_check(gate, raw, target_sku, now):
    label = GATE_LABELS[gate]
    if raw is None:
        return {'gate': gate, 'label': label, 'status': 'missing', 'ready': False,
                'action_required': f'补充{label}及根据与有效期', 'reasons': ['gate_missing']}
    required = ('status', 'basis', 'valid_until', 'reviewer')
    extra = ('route_id', 'sku', 'packaging_spec', 'warehouse') if gate == 'shippable' else ('category_id', 'hs_code')
    _object(raw, (), required + extra)
    reasons = []
    status = raw.get('status') or 'missing'
    if status not in ('approved', 'pending', 'rejected', 'missing'):
        raise ValueError('preflight_invalid_gate_status')
    basis = _text(raw.get('basis', ''), gate + '_basis', 1000, allow_empty=True)
    reviewer = _text(raw.get('reviewer', ''), gate + '_reviewer', 120, allow_empty=True)
    valid_until = raw.get('valid_until')
    if status != 'approved':
        reasons.append('gate_not_approved')
    if not basis:
        reasons.append('basis_missing')
    if not reviewer:
        reasons.append('reviewer_missing')
    if not valid_until:
        reasons.append('valid_until_missing')
    else:
        if _instant(valid_until, gate + '_valid_until') <= now:
            reasons.append('gate_expired')
    if gate == 'shippable':
        for key in ('route_id', 'sku', 'packaging_spec', 'warehouse'):
            val = _text(raw.get(key, ''), 'shippable_' + key, 200, allow_empty=True)
            if not val:
                reasons.append(key + '_missing')
        if raw.get('sku') and _text(raw['sku'], 'shippable_sku', 200) != target_sku:
            reasons.append('sku_mismatch')
    ready = not reasons
    return {'gate': gate, 'label': label, 'status': 'ready' if ready else ('expired' if 'gate_expired' in reasons else 'blocked'),
            'ready': ready, 'reasons': reasons,
            'action_required': None if ready else f'补齐或更新{label}（{", ".join(reasons)}）'}


def evaluate_preflight(data):
    _object(data, ('target', 'sources'), ('claims', 'admission', 'approval', 'now'))
    target_raw = data['target']
    _object(target_raw, ('sku', 'product_kind', 'pack_count', 'pack_unit'),
            ('case_id', 'platform', 'market', 'store_ref', 'variant', 'body_part', 'power_source'))
    target = {
        'sku': _text(target_raw['sku'], 'sku', 120),
        'product_kind': _text(target_raw['product_kind'], 'product_kind', 120),
        'pack_count': int(number(target_raw['pack_count'], 'pack_count', minimum=1, maximum=10000, integer=True)),
        'pack_unit': _text(target_raw['pack_unit'], 'pack_unit', 60),
        'variant': _text(target_raw.get('variant', ''), 'variant', 200, allow_empty=True),
        'body_part': _text(target_raw.get('body_part', ''), 'body_part', 120, allow_empty=True),
        'power_source': _text(target_raw.get('power_source', ''), 'power_source', 120, allow_empty=True),
    }
    now = _instant(data['now'], 'now') if data.get('now') else datetime.now(timezone.utc).timestamp()
    sources_raw = data['sources']
    if type(sources_raw) is not list or not 1 <= len(sources_raw) <= 100:
        raise ValueError('preflight_invalid_sources')
    seen_ids = set()
    sources = []
    for row in sources_raw:
        _object(row, ('id', 'kind', 'grade', 'label'), ('sku', 'variant', 'specs', 'valid_until', 'origin_ref'))
        sid = _text(row['id'], 'source_id', 120)
        if sid in seen_ids:
            raise ValueError('preflight_duplicate_source_id')
        seen_ids.add(sid)
        kind = _text(row['kind'], 'source_kind', 60)
        if kind not in SOURCE_KINDS:
            raise ValueError('preflight_invalid_source_kind')
        grade = _text(row['grade'], 'evidence_grade', 60)
        if grade not in EVIDENCE_GRADES:
            raise ValueError('preflight_invalid_evidence_grade')
        expired = bool(row.get('valid_until') and _instant(row['valid_until'], 'valid_until') <= now)
        sources.append({
            'id': sid, 'kind': kind, 'grade': grade, 'label': _text(row['label'], 'label', 200),
            'sku': _text(row.get('sku', ''), 'source_sku', 120, allow_empty=True),
            'variant': _text(row.get('variant', ''), 'source_variant', 200, allow_empty=True),
            'specs': _spec(row.get('specs')), 'expired': expired,
            'origin_ref': _text(row.get('origin_ref', ''), 'origin_ref', 500, allow_empty=True),
        })

    by_id = {s['id']: s for s in sources}
    conflicts = []
    # 1. Cross-product-kind / variant isolation and spec discrepancies across sources
    for s in sources:
        sp = s['specs']
        if sp.get('product_kind') and sp['product_kind'] != target['product_kind']:
            conflicts.append({
                'code': 'cross_product_kind_inheritance_forbidden',
                'dimension': 'product_kind',
                'source_ids': [s['id']],
                'values': [{'source_id': s['id'], 'value': sp['product_kind'], 'target': target['product_kind']}],
                'message': f"来源 {s['id']} 品类（{sp['product_kind']}）与目标商品（{target['product_kind']}）不同，禁止相互继承数据",
            })
        if s['kind'] == 'supplier_quote' and target['variant'] and s['variant'] and s['variant'] != target['variant']:
            conflicts.append({
                'code': 'supplier_quote_variant_mismatch',
                'dimension': 'variant',
                'source_ids': [s['id']],
                'values': [{'source_id': s['id'], 'value': s['variant'], 'target': target['variant']}],
                'message': f"报价 {s['id']} 变体（{s['variant']}）与目标规格（{target['variant']}）不一致，同名不同变体不得混用",
            })

    same_kind_sources = [s for s in sources if s['specs'].get('product_kind') in (None, target['product_kind'])]
    for dim in ('pack_count', 'pack_unit', 'duration_hours', 'temperature_c', 'body_part', 'power_source'):
        observed = [(s['id'], s['kind'], s['specs'][dim]) for s in same_kind_sources if dim in s['specs']]
        if dim in ('pack_count', 'pack_unit') and target.get(dim) is not None:
            mismatched = [sid for sid, _, val in observed if val != target[dim]]
            distinct = {val for _, _, val in observed} | {target[dim]}
        else:
            distinct = {val for _, _, val in observed}
            mismatched = [sid for sid, _, _ in observed] if len(distinct) > 1 else []
        if len(distinct) > 1 or mismatched:
            conflicts.append({
                'code': 'spec_value_conflict',
                'dimension': dim,
                'source_ids': [sid for sid, _, _ in observed],
                'values': [{'source_id': sid, 'kind': kind, 'value': val} for sid, kind, val in observed],
                'message': f"维度 {dim} 存在多源冲突（{sorted(str(v) for v in distinct)}），请以本款实物包装与测试证据核准",
            })

    # Verify whether physical packaging photo and item-specific lab test exist & are human_approved
    verified_physical = {
        s['id']: s for s in same_kind_sources
        if s['kind'] in ('packaging_photo', 'lab_test') and s['grade'] == 'human_approved'
        and not s['expired'] and (not target['variant'] or not s['variant'] or s['variant'] == target['variant'])
    }
    has_packaging_proof = any(s['kind'] == 'packaging_photo' for s in verified_physical.values())
    has_test_proof = any(s['kind'] == 'lab_test' for s in verified_physical.values())
    missing_physical_proof = not (has_packaging_proof and has_test_proof)

    conflict_dims = {c['dimension'] for c in conflicts}
    claims_out = []
    for raw_claim in data.get('claims') or []:
        _object(raw_claim, ('id', 'dimension', 'statement', 'source_ids'))
        cid = _text(raw_claim['id'], 'claim_id', 60)
        dim = _text(raw_claim['dimension'], 'claim_dimension', 60)
        stmt = _text(raw_claim['statement'], 'claim_statement', 500)
        sids = [_text(x, 'claim_source_id', 120) for x in raw_claim['source_ids']] if type(raw_claim['source_ids']) is list else []
        if not sids:
            raise ValueError('preflight_invalid_claim_sources')
        reasons = []
        cited = [by_id[x] for x in sids if x in by_id]
        if len(cited) != len(sids):
            reasons.append('source_not_found')
        if any(s['specs'].get('product_kind') not in (None, target['product_kind']) for s in cited):
            reasons.append('cross_product_kind_source')
        if any(s['expired'] or s['grade'] == 'conflict_or_expired' for s in cited):
            reasons.append('source_expired_or_conflicted')
        if dim in conflict_dims:
            reasons.append('dimension_in_conflict')
        if dim in SAFETY_KEYS or dim in ('pack_count', 'pack_unit'):
            if not any(s['id'] in verified_physical for s in cited):
                reasons.append('missing_physical_packaging_or_test_evidence')
        if all(s['kind'] in ('article', 'competitor', 'generated_image') for s in cited):
            reasons.append('article_or_competitor_only_no_physical_proof')
        claims_out.append({
            'id': cid, 'dimension': dim, 'statement': stmt, 'source_ids': sids,
            'status': 'blocked' if reasons else 'allowed',
            'excluded_from_listing': bool(reasons),
            'reasons': reasons,
            'diagnostic': '缺实物包装与该款测试证据' if ('missing_physical_packaging_or_test_evidence' in reasons or 'article_or_competitor_only_no_physical_proof' in reasons) else (
                '存在多源规格或跨品类冲突' if reasons else '已绑定本款人工核准实物证据'
            ),
        })

    admission_raw = data.get('admission') or {}
    if type(admission_raw) is not dict or set(admission_raw) - set(GATES):
        raise ValueError('preflight_invalid_admission')
    gates = {g: _gate_check(g, admission_raw.get(g), target['sku'], now) for g in GATES}
    all_gates_ready = all(g['ready'] for g in gates.values())

    # Fingerprint of all material fields that bind an approval
    material_fingerprint = _digest({
        'target': target,
        'verified_sources': sorted((s['id'], s['grade'], s['variant'], s['specs']) for s in sources),
        'gates': {k: (v['status'], admission_raw.get(k)) for k, v in gates.items()},
    })
    approval_raw = data.get('approval')
    approval_valid = False
    approval_status = 'not_approved'
    if approval_raw is not None:
        _object(approval_raw, ('approved_fingerprint_sha256', 'approver'))
        approver = _text(approval_raw['approver'], 'approver', 120)
        expected_fp = _text(approval_raw['approved_fingerprint_sha256'], 'approved_fingerprint_sha256', 64)
        if expected_fp == material_fingerprint and approver:
            approval_valid = True
            approval_status = 'valid_for_current_revision'
        else:
            approval_status = 'invalidated_by_material_change'

    blocked_claims = [c['id'] for c in claims_out if c['excluded_from_listing']]
    can_publish = bool(not conflicts and not missing_physical_proof and not blocked_claims and all_gates_ready and approval_valid)
    diagnostic_summary = []
    if missing_physical_proof:
        diagnostic_summary.append('缺实物包装与该款测试证据')
    if conflicts:
        diagnostic_summary.append(f'发现 {len(conflicts)} 项规格/变体/跨品类证据冲突')
    for g in GATES:
        if not gates[g]['ready']:
            diagnostic_summary.append(gates[g]['action_required'])
    if approval_status == 'invalidated_by_material_change':
        diagnostic_summary.append('包装、图片、规格或准入资料已变更，旧审批已失效，须重新审批当前版本')

    return {
        'schema': SCHEMA,
        'status': 'READY_FOR_SUBMISSION' if can_publish else 'HOLD',
        'target': target,
        'material_fingerprint_sha256': material_fingerprint,
        'conflicts': conflicts,
        'missing_physical_packaging_or_test_evidence': missing_physical_proof,
        'claims': claims_out,
        'blocked_claim_ids': blocked_claims,
        'admission_gates': gates,
        'approval': {
            'status': approval_status,
            'valid': approval_valid,
            'current_fingerprint_sha256': material_fingerprint,
        },
        'external_publish_button_enabled': can_publish,
        'external_execution_allowed': False,
        'diagnostic_summary': diagnostic_summary,
    }


def _dec(value, field, minimum=0, maximum=10**12, allow_none=True):
    if value is None or value == '':
        if allow_none:
            return None
        raise ValueError('economics_missing_' + field)
    if type(value) is bool or type(value) not in (int, float, str):
        raise ValueError('economics_invalid_' + field)
    try:
        d = Decimal(str(value))
    except Exception:
        raise ValueError('economics_invalid_' + field) from None
    if not d.is_finite() or not Decimal(str(minimum)) <= d <= Decimal(str(maximum)):
        raise ValueError('economics_invalid_' + field)
    return d


def _q2(value):
    return float(value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def _scenario_eval(label, base, rates_override=None):
    # Distinguish intentional None (missing -> HOLD) vs explicit 0 (verified zero cost)
    required_base = (
        'sale_price_rub', 'settlement_fx_rate', 'purchase_cost_Origin',
        'forward_shipping_rub', 'packaging_rub', 'commission_rate',
        'acquiring_rate', 'last_mile_rub',
        'unopened_reject_return_Cold_rub', 'post_return_reverse_rub', 'post_return_salvage_rub'
    )
    missing = [k for k in required_base if base.get(k) is None]
    rates = dict(base['branch_rates'])
    if rates_override:
        rates.update(rates_override)
    include_opened = bool(base.get('opened_rejected_supported'))
    active_branches = ('delivered', 'unopened_rejected', 'opened_rejected', 'post_delivery_return') if include_opened else ('delivered', 'unopened_rejected', 'post_delivery_return')
    for b in active_branches:
        if rates.get(b) is None:
            missing.append('branch_rate:' + b)
    if include_opened and base.get('opened_reject_return_rub') is None:
        missing.append('opened_reject_return_rub')
    if missing:
        return {'scenario': label, 'status': 'HOLD', 'missing': missing, 'expected_contribution_rub': None,
                'expected_contribution_settlement': None, 'expected_margin_pct': None, 'branches': None}

    total_rate = sum(rates[b] for b in active_branches)
    if total_rate != Decimal('1'):
        raise ValueError('economics_branch_rates_must_sum_to_one')

    price = base['sale_price_rub']
    fx = base['settlement_fx_rate']  # RUB per 1 settlement currency, or multiplier to settlement currency
    goods_rub = base['purchase_cost_Origin'] / fx if base['fx_direction'] == 'settlement_per_rub' else base['purchase_cost_Origin'] * fx
    forward = base['forward_shipping_rub'] + base['packaging_rub']
    commission = price * base['commission_rate']
    acquiring = price * base['acquiring_rate']
    last_mile = base['last_mile_rub']
    ad_rub = price * (base.get('ad_rate') or Decimal('0'))

    # Branch 1: Normal delivery
    delivered_net = price - goods_rub - forward - commission - acquiring - last_mile - ad_rub
    # Branch 2: Unopened rejection / uncollected (commission refunded, forward + return logistics + acquiring non-refunded, goods recovered if salvageable)
    unopened_salvage = goods_rub if base.get('unopened_goods_recoverable', True) else Decimal('0')
    unopened_net = -goods_rub + unopened_salvage - forward - acquiring - base['unopened_reject_return_Cold_rub'] - ad_rub
    # Branch 3: Post-delivery return (buyer refunded, commission refunded, seller pays forward + reverse logistics + acquiring, partial salvage)
    post_return_net = -goods_rub + base['post_return_salvage_rub'] - forward - acquiring - last_mile - base['post_return_reverse_rub'] - ad_rub

    branches = {
        'delivered': {'rate': float(rates['delivered']), 'net_rub': _q2(delivered_net)},
        'unopened_rejected': {'rate': float(rates['unopened_rejected']), 'net_rub': _q2(unopened_net)},
        'post_delivery_return': {'rate': float(rates['post_delivery_return']), 'net_rub': _q2(post_return_net)},
    }
    expected_rub = (
        rates['delivered'] * delivered_net
        + rates['unopened_rejected'] * unopened_net
        + rates['post_delivery_return'] * post_return_net
    )
    if include_opened:
        opened_salvage = base.get('opened_reject_salvage_rub') or Decimal('0')
        opened_net = -goods_rub + opened_salvage - forward - acquiring - base['opened_reject_return_rub'] - ad_rub
        branches['opened_rejected'] = {'rate': float(rates['opened_rejected']), 'net_rub': _q2(opened_net)}
        expected_rub += rates['opened_rejected'] * opened_net

    expected_settlement = expected_rub * fx if base['fx_direction'] == 'settlement_per_rub' else expected_rub / fx
    margin_pct = (expected_rub / price) * Decimal('100')
    stop_loss = base.get('stop_loss_rub')
    within_stop_loss = None if stop_loss is None else bool(expected_rub >= -stop_loss)

    return {
        'scenario': label,
        'status': 'CALCULATED',
        'missing': [],
        'goods_cost_rub': _q2(goods_rub),
        'expected_contribution_rub': _q2(expected_rub),
        'expected_contribution_settlement': _q2(expected_settlement),
        'expected_margin_pct': _q2(margin_pct),
        'within_stop_loss': within_stop_loss,
        'branches': branches,
    }


def evaluate_dual_economics(data):
    _object(data, ('sku', 'settlement_currency', 'inputs'), ('conservative_overrides', 'pre_shipment_cancel_rate', 'excel_rows'))
    sku = _text(data['sku'], 'sku', 120)
    settlement_currency = _text(data['settlement_currency'], 'settlement_currency', 10)
    if not re.fullmatch('[A-Z]{3}', settlement_currency):
        raise ValueError('economics_invalid_currency')
    raw = data['inputs']
    if type(raw) is not dict:
        raise ValueError('preflight_invalid_input')

    # Explicitly track which fields are None (unverified) vs 0 (verified zero)
    explicit_zeros = sorted(k for k, v in raw.items() if v in (0, 0.0, '0', '0.0', '0.00') and type(v) is not bool)
    intentional_nulls = sorted(k for k, v in raw.items() if v is None or v == '')

    branch_raw = raw.get('branch_rates') or {}
    if type(branch_raw) is not dict or set(branch_raw) - set(BRANCHES):
        raise ValueError('economics_invalid_branch_rates')
    branch_rates = {k: _dec(branch_raw.get(k), 'rate_' + k, minimum=0, maximum=1) for k in BRANCHES}

    fx_dir = raw.get('fx_direction', 'rub_per_settlement')
    if fx_dir not in ('rub_per_settlement', 'settlement_per_rub'):
        raise ValueError('economics_invalid_fx_direction')

    parsed = {
        'fx_direction': fx_dir,
        'sale_price_rub': _dec(raw.get('sale_price_rub'), 'sale_price_rub', minimum=Decimal('0.01')),
        'settlement_fx_rate': _dec(raw.get('settlement_fx_rate'), 'settlement_fx_rate', minimum=Decimal('0.000001')),
        'purchase_cost_Origin': _dec(raw.get('purchase_cost_settlement'), 'purchase_cost_settlement', minimum=0),
        'forward_shipping_rub': _dec(raw.get('forward_shipping_rub'), 'forward_shipping_rub', minimum=0),
        'packaging_rub': _dec(raw.get('packaging_rub'), 'packaging_rub', minimum=0),
        'commission_rate': _dec(raw.get('commission_rate'), 'commission_rate', minimum=0, maximum=1),
        'acquiring_rate': _dec(raw.get('acquiring_rate'), 'acquiring_rate', minimum=0, maximum=1),
        'last_mile_rub': _dec(raw.get('last_mile_rub'), 'last_mile_rub', minimum=0),
        'ad_rate': _dec(raw.get('ad_rate'), 'ad_rate', minimum=0, maximum=1),
        'unopened_reject_return_Cold_rub': _dec(raw.get('unopened_reject_return_rub'), 'unopened_reject_return_rub', minimum=0),
        'unopened_goods_recoverable': bool(raw.get('unopened_goods_recoverable', True)),
        'opened_rejected_supported': bool(raw.get('opened_rejected_supported', False)),
        'opened_reject_return_rub': _dec(raw.get('opened_reject_return_rub'), 'opened_reject_return_rub', minimum=0),
        'opened_reject_salvage_rub': _dec(raw.get('opened_reject_salvage_rub'), 'opened_reject_salvage_rub', minimum=0),
        'post_return_reverse_rub': _dec(raw.get('post_return_reverse_rub'), 'post_return_reverse_rub', minimum=0),
        'post_return_salvage_rub': _dec(raw.get('post_return_salvage_rub'), 'post_return_salvage_rub', minimum=0),
        'stop_loss_rub': _dec(raw.get('stop_loss_rub'), 'stop_loss_rub', minimum=0),
        'branch_rates': branch_rates,
    }

    baseline = _scenario_eval('baseline', parsed)
    cons_raw = data.get('conservative_overrides') or {}
    if type(cons_raw) is not dict:
        raise ValueError('economics_invalid_conservative_overrides')
    cons_parsed = dict(parsed)
    cons_rates = dict(branch_rates)
    if 'branch_rates' in cons_raw:
        if type(cons_raw['branch_rates']) is not dict or set(cons_raw['branch_rates']) - set(BRANCHES):
            raise ValueError('economics_invalid_branch_rates')
        for k, v in cons_raw['branch_rates'].items():
            cons_rates[k] = _dec(v, 'cons_rate_' + k, minimum=0, maximum=1)
    cons_parsed['branch_rates'] = cons_rates
    for key in ('sale_price_rub', 'settlement_fx_rate', 'forward_shipping_rub', 'ad_rate', 'post_return_reverse_rub', 'post_return_salvage_rub'):
        if key in cons_raw:
            cons_parsed[key] = _dec(cons_raw[key], 'cons_' + key, minimum=0)
    conservative = _scenario_eval('conservative', cons_parsed)

    # Pre-shipment cancellation is tracked separately (does not incur carrier forward shipping)
    cancel_rate = _dec(data.get('pre_shipment_cancel_rate'), 'pre_shipment_cancel_rate', minimum=0, maximum=1)

    # Idempotent deduplication of imported Excel rows with strict null vs explicit zero preservation
    deduped_rows = []
    seen_row_keys = {}
    for idx, row in enumerate(data.get('excel_rows') or []):
        if type(row) is not dict or 'row_key' not in row:
            raise ValueError('economics_invalid_excel_row')
        rk = _text(str(row['row_key']), 'row_key', 120)
        normalized = {k: (None if v is None or v == '' else (Decimal('0') if v in (0, 0.0, '0', '0.0', '0.00') and type(v) is not bool else v))
                      for k, v in row.items() if k != 'row_key'}
        row_sha = _digest( {k: (str(v) if isinstance(v, Decimal) else v) for k, v in normalized.items()} )
        if rk in seen_row_keys:
            if seen_row_keys[rk] != row_sha:
                raise ValueError('economics_excel_row_conflict')
            continue
        seen_row_keys[rk] = row_sha
        deduped_rows.append({
            'row_key': rk,
            'row_sha256': row_sha,
            'null_fields': sorted(k for k, v in normalized.items() if v is None),
            'zero_fields': sorted(k for k, v in normalized.items() if isinstance(v, Decimal) and v == 0),
        })

    status = 'CALCULATED' if baseline['status'] == 'CALCULATED' and conservative['status'] == 'CALCULATED' else 'HOLD'
    return {
        'schema': ECONOMICS_SCHEMA,
        'status': status,
        'sku': sku,
        'Display_currency': 'RUB',
        'settlement_currency': settlement_currency,
        'explicit_zero_fields': explicit_zeros,
        'intentional_null_fields': intentional_nulls,
        'pre_shipment_cancel_rate': None if cancel_rate is None else float(cancel_rate),
        'baseline': baseline,
        'conservative': conservative,
        'excel_import': {
            'input_row_count': len(data.get('excel_rows') or []),
            'unique_object_count': len(deduped_rows),
            'deduplicated_rows': deduped_rows,
        },
        'external_execution_allowed': False,
    }


# ---------------------------------------------------------------------------
# P0-2 candidate pool: three sources, source licence, dedup, 4-weight score
# ---------------------------------------------------------------------------

CANDIDATE_SCHEMA = 'commerce-ozon-candidate-pool-v1'
BRANCH_SCHEMA = 'commerce-ozon-branch-contribution-v1'
RECEIPT_SCHEMA = 'commerce-ozon-receipt-states-v1'
POOL_SOURCES = ('ozon_trending', 'ozon_search_terms', 'domestic_new_arrival', 'authorized_report', 'manual_registration')
LICENSE_SCOPES = ('public_register_only', 'authorized_report', 'import_allowed', 'cloud_model_allowed', 'no_external_use')
WEIGHTS = {'ru_demand': 30, 'differentiation': 25, 'supply_fulfilment': 20, 'stress_contribution': 25}
RECEIPT_STATES = ('local_review', 'ready_to_send', 'sending', 'platform_accepted', 'import_result', 'review_result', 'sellable_in_region')


def _pool_row(raw, index):
    _object(raw, ('id', 'source', 'title_ru', 'collected_at', 'region', 'unit'),
            ('license_scope', 'license_owner', 'license_expires_at', 'original_id', 'repost_of',
             'metrics', 'domestic_only', 'notes'))
    ident = _text(raw['id'], 'candidate_id', 120)
    source = _text(raw['source'], 'candidate_source', 60)
    if source not in POOL_SOURCES:
        raise ValueError('candidate_invalid_source')
    scope = raw.get('license_scope', 'public_register_only')
    if scope not in LICENSE_SCOPES:
        raise ValueError('candidate_invalid_license_scope')
    row = {
        'id': ident,
        'source': source,
        'title_ru': _text(raw['title_ru'], 'title_ru', 400),
        'collected_at': _text(raw['collected_at'], 'collected_at', 64),
        'region': _text(raw['region'], 'region', 20),
        'unit': _text(raw['unit'], 'unit', 40),
        'license_scope': scope,
        'license_owner': _text(raw.get('license_owner', ''), 'license_owner', 200, allow_empty=True),
        'original_id': _text(raw.get('original_id', ''), 'original_id', 120, allow_empty=True),
        'repost_of': _text(raw.get('repost_of', ''), 'repost_of', 120, allow_empty=True),
        'domestic_only': bool(raw.get('domestic_only', source == 'domestic_new_arrival')),
        'notes': _text(raw.get('notes', ''), 'candidate_notes', 1000, allow_empty=True),
    }
    if raw.get('license_expires_at'):
        row['license_expires_at'] = _text(raw['license_expires_at'], 'license_expires_at', 64)
    metrics = raw.get('metrics') or {}
    if type(metrics) is not dict or set(metrics) - {'ru_demand', 'differentiation', 'supply_fulfilment', 'stress_contribution'}:
        raise ValueError('candidate_invalid_metrics')
    parsed = {}
    for key, weight in WEIGHTS.items():
        value = metrics.get(key)
        if value is None or value == '':
            parsed[key] = None
            continue
        parsed[key] = float(number(value, 'candidate_' + key, minimum=0, maximum=5))
    row['metrics'] = parsed
    return row


def _license_warnings(row, now):
    scope = row['license_scope']
    warnings = []
    if scope == 'public_register_only':
        warnings.append('public_register_no_collect_cache_commercial_use')
    if scope == 'no_external_use':
        warnings.append('no_external_use_only')
    if scope == 'authorized_report' and not row['license_owner']:
        warnings.append('authorized_report_owner_missing')
    if row.get('license_expires_at') and _instant(row['license_expires_at'], 'license_expires_at') <= now:
        warnings.append('license_expired')
    return warnings


def _candidate_score(metrics):
    # Unknown dimensions are never fabricated into a complete total.
    evaluated = {k: v for k, v in metrics.items() if v is not None}
    coverage = round(sum(WEIGHTS[k] for k in evaluated) / 100, 4)
    if not evaluated:
        return {'status': '未评估', 'score': None, 'evaluated_weights': 0, 'coverage': 0.0,
                'missing_dimensions': list(WEIGHTS)}
    weighted = sum(WEIGHTS[k] * v for k, v in evaluated.items()) / max(1, sum(WEIGHTS[k] for k in evaluated))
    normalized = round(weighted / 5 * 100, 2)
    complete = coverage >= 1
    return {'status': '已评估' if complete else '部分评估', 'score': normalized,
            'evaluated_weights': sum(WEIGHTS[k] for k in evaluated), 'coverage': coverage,
            'missing_dimensions': [k for k in WEIGHTS if k not in evaluated]}


def evaluate_candidates(data):
    _object(data, ('candidates',), ('now',))
    now = _instant(data['now'], 'now') if data.get('now') else datetime.now(timezone.utc).timestamp()
    raw_rows = data['candidates']
    if type(raw_rows) is not list or not 1 <= len(raw_rows) <= 200:
        raise ValueError('candidate_invalid_input')
    rows = [_pool_row(raw, i) for i, raw in enumerate(raw_rows)]
    seen = set()
    for row in rows:
        if row['id'] in seen:
            raise ValueError('candidate_duplicate_id')
        seen.add(row['id'])
    by_id = {r['id']: r for r in rows}
    # Same-source repost and same title within one source count once: keep the earliest original.
    canonical_of = {}
    for row in rows:
        target = row['repost_of'] or row['original_id']
        if target and target in by_id:
            origin = by_id[target]
            if origin['source'] != row['source']:
                raise ValueError('candidate_cross_source_repost')
            canonical_of[row['id']] = origin['id']
    duplicates = {}
    for row in rows:
        key = (row['source'], ' '.join(row['title_ru'].casefold().split()), row['unit'])
        duplicates.setdefault(key, []).append(row['id'])
    pool, merged = [], {}
    for key, ids in duplicates.items():
        primary = next((i for i in ids if i not in canonical_of), ids[0])
        for other in ids:
            if other != primary:
                merged[other] = primary
    for row in rows:
        if row['id'] in merged:
            continue
        warnings = _license_warnings(row, now)
        score = _candidate_score(row['metrics'])
        blocked = any(w == 'no_external_use_only' or w == 'license_expired' for w in warnings)
        pool.append({
            'id': row['id'], 'source': row['source'], 'title_ru': row['title_ru'],
            'collected_at': row['collected_at'], 'region': row['region'], 'unit': row['unit'],
            'license_scope': row['license_scope'], 'license_owner': row['license_owner'],
            'license_warnings': warnings, 'license_blocked_for_external_use': blocked,
            'domestic_only': row['domestic_only'], 'metrics': row['metrics'], 'score': score,
            'duplicate_group': next((v for k, v in merged.items() if v == row['id']), None),
            'notes': row['notes'],
        })
    merged_rows = [{'dropped_id': k, 'kept_id': v} for k, v in sorted(merged.items())]
    blocked_count = sum(1 for r in pool if r['license_blocked_for_external_use'])
    unknown_count = sum(1 for r in pool if r['score']['status'] == '未评估')
    return {
        'schema': CANDIDATE_SCHEMA,
        'status': 'READY_FOR_REVIEW' if pool and not blocked_count else 'HOLD' if not pool else 'PARTIAL',
        'candidates': pool,
        'unique_count': len(pool),
        'input_count': len(rows),
        'deduplicated': merged_rows,
        'weights': dict(WEIGHTS),
        'unknown_candidates': unknown_count,
        'license_blocked_candidates': blocked_count,
        'external_collection_performed': False,
        'automatic_scoring_from_model': False,
        'notes': ['只登记调用者提供的线索；不抓取网页、不缓存、不传云模型。',
                  '未知维度显示“未评估”，不生成完整总分；覆盖率为四项权重中已评估部分占比。',
                  '同源转载与同源同名同单位只保留最早一条；跨源转载被拒绝而不是自动合并。'],
    }


# ---------------------------------------------------------------------------
# Gate A branch contribution (documented worked example: 85/10/5 -> 69.5 RUB)
# ---------------------------------------------------------------------------

def _branch_number(value, error, minimum, maximum):
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(error) from None
    if not result.is_finite() or not minimum <= result <= maximum:
        raise ValueError(error)
    return result


def branch_contribution(data):
    _object(data, ('branches', 'mature_batch'),
            ('pre_shipment_cancelled_rate', 'source_ref', 'currency', 'settlement_currency', 'fx_rate', 'note'))
    currency = _text(data.get('currency', 'RUB'), 'currency', 8)
    if not re.fullmatch('[A-Z]{3}', currency):
        raise ValueError('branch_invalid_currency')
    batch = data['mature_batch']
    _object(batch, ('batch_id', 'period_start', 'period_end', 'fulfillment_route_id', 'store_ref'))
    branches = data['branches']
    if type(branches) is not list or not 2 <= len(branches) <= 5:
        raise ValueError('branch_invalid_input')
    allowed = ('delivered', 'unopened_rejected', 'opened_rejected', 'post_delivery_return')
    parsed, seen = [], set()
    for raw in branches:
        _object(raw, ('branch', 'rate', 'net_settlement'), ('costs_already_deducted', 'source_ref'))
        branch = _text(raw['branch'], 'branch', 40)
        if branch not in allowed or branch in seen:
            raise ValueError('branch_invalid_branch')
        seen.add(branch)
        rate = _branch_number(raw['rate'], 'branch_invalid_rate', 0, 1)
        net = _branch_number(raw['net_settlement'], 'branch_invalid_settlement', -10**12, 10**12)
        parsed.append({
            'branch': branch, 'rate': float(rate), 'net_settlement': float(net),
            'contribution': {currency: float((rate * net).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))},
            'source_ref': _text(raw.get('source_ref', ''), 'branch_source_ref', 500, allow_empty=True),
            'costs_already_deducted': bool(raw.get('costs_already_deducted', True)),
        })
    total_rate = sum(Decimal(str(p['rate'])) for p in parsed)
    if total_rate != Decimal('1'):
        raise ValueError('branch_rates_must_sum_to_one')
    expected = sum((Decimal(str(p['rate'])) * Decimal(str(p['net_settlement'])) for p in parsed), Decimal('0'))
    expected = expected.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    cancel_rate = None
    if data.get('pre_shipment_cancelled_rate') is not None:
        cancel_rate = float(_branch_number(data['pre_shipment_cancelled_rate'], 'branch_invalid_cancel_rate', 0, 1))
    missing = [p['branch'] for p in parsed if not p['source_ref']]
    return {
        'schema': BRANCH_SCHEMA,
        'status': 'CALCULATED' if not missing else 'HOLD',
        'currency': currency,
        'mature_batch': {
            'batch_id': _text(batch['batch_id'], 'batch_id', 120),
            'period_start': _text(batch['period_start'], 'period_start', 64),
            'period_end': _text(batch['period_end'], 'period_end', 64),
            'fulfillment_route_id': _text(batch['fulfillment_route_id'], 'fulfillment_route_id', 120),
            'store_ref': _text(batch['store_ref'], 'store_ref', 120),
        },
        'branches': parsed,
        'expected_contribution_per_shipped_order': float(expected),
        'expected_contribution': {currency: float(expected)},
        'pre_shipment_cancelled_rate_tracked_separately': cancel_rate,
        'branches_missing_source': missing,
        'settlement_currency': _text(data.get('settlement_currency', currency), 'settlement_currency', 8),
        'fx_rate': data.get('fx_rate'),
        'returned_goods_assumed_resellable': False,
        'real_business_profit_claimed': False,
        'external_execution_allowed': False,
        'note': _text(data.get('note', ''), 'branch_note', 1000, allow_empty=True),
        'assumptions': ['分支互斥；已退款收入或净扣费用不二次扣减。',
                        '期望贡献 = Σ 分支占比 × 该分支净结算，按每个已发出订单计。',
                        '退回品默认不当作可再售；未发货取消单列，不计入已发单。',
                        '没有实盘数据时只作为标明假设的压力测算，不是真实利润。'],
    }


# ---------------------------------------------------------------------------
# Gate C: separate acceptance, import, review and regional evidence
# ---------------------------------------------------------------------------

RECEIPT_IDENTITY_FIELDS = ('store_ref', 'sku')
RECEIPT_TASK_FIELDS = (*RECEIPT_IDENTITY_FIELDS, 'task_id')
RECEIPT_PRODUCT_FIELDS = (*RECEIPT_TASK_FIELDS, 'product_id')
RECEIPT_BLOCKS = {
    'receipt_scope_missing': '回执未提供完整的店铺、SKU、任务或商品标识',
    'identity_mismatch': '回执的店铺、SKU、任务或商品标识与本次不符',
    'region_mismatch': '地区回执与目标市场 RU 不符',
    'receipt_time_mismatch': '观察时间晚于核对时间，或早于前一份回执',
    'product_id_missing': '尚无匹配的导入商品 ID',
    'ambiguous_product_ids': '此 SKU 未能对应唯一的导入商品 ID',
    'task_id_missing': '尚无匹配的平台任务号',
    'acceptance_http_failed': '受理资料附带失败的 HTTP 状态',
    'sellability_evidence_missing': '地区回执缺少观察时间或来源引用',
}


def _receipt_scope(record, expected):
    if any(key not in record or record[key] in (None, '') for key in expected):
        return 'receipt_scope_missing'
    if any(record[key] != value for key, value in expected.items()):
        return 'identity_mismatch'
    return None


def _receipt_time(record, key, now, earliest=None):
    if record.get(key) in (None, ''):
        return None, None
    observed = _instant(record[key], key)
    if observed > now or (earliest is not None and observed < earliest):
        return observed, 'receipt_time_mismatch'
    return observed, None


def receipt_states(data):
    _object(data, ('store_ref', 'sku'),
            ('local_review', 'submission', 'platform', 'import_result', 'review_result', 'region_sellability', 'now'))
    now = _instant(data['now'], 'now') if data.get('now') else datetime.now(timezone.utc).timestamp()
    store_ref = _text(data['store_ref'], 'store_ref', 120)
    sku = _text(data['sku'], 'sku', 200)
    target = {'store_ref': store_ref, 'sku': sku}
    states = {}

    def add(name, value, detail, blocked=None):
        states[name] = {'state': value, 'detail': detail, 'blocked_reason': blocked}

    def unresolved(name, reason):
        add(name, 'scope_mismatch' if reason in ('identity_mismatch', 'region_mismatch') else 'unknown',
            RECEIPT_BLOCKS[reason], reason)

    local = data.get('local_review')
    if local is None:
        add('local_review', 'missing', '尚未形成本地审阅版本')
    else:
        _object(local, ('reviewed', 'fingerprint_sha256'), ('reviewer', 'reviewed_at'))
        add('local_review', 'reviewed' if local['reviewed'] else 'pending',
            '本地审阅已记录（仅本地）' if local['reviewed'] else '本地审阅未完成',
            None if local['reviewed'] else 'local_review_incomplete')

    submission = data.get('submission')
    if submission is None:
        add('ready_to_send', 'missing', '尚未生成提交计划')
        add('sending', 'missing', '未发送')
    else:
        _object(submission, ('plan_sha256', 'approved', 'store_ref', 'sku'),
                ('sent_at', 'timeout_at', 'attempts', 'error'))
        mismatch = submission['store_ref'] != store_ref or submission['sku'] != sku
        if mismatch:
            add('ready_to_send', 'unknown', '提交计划的店铺或 SKU 与本次不符', 'identity_mismatch')
            add('sending', 'unknown', '身份不匹配，禁止发送', 'identity_mismatch')
        else:
            approved = bool(submission['approved'])
            attempts = int(submission.get('attempts', 0) or 0)
            add('ready_to_send', 'approved' if approved else 'pending',
                '已授权当前版本提交' if approved else '尚未获得本次执行授权',
                None if approved else 'submission_not_approved')
            if attempts == 0:
                add('sending', 'not_sent', '尚未发送；刷新或重启不得产生第二次写入')
            elif attempts == 1 and submission.get('error'):
                add('sending', 'failed', '发送明确失败，可修正后重新审阅', 'send_failed')
            elif attempts == 1:
                add('sending', 'sent_once', '已发送一次；等待平台回执')
            else:
                add('sending', 'unknown', '检测到多次发送尝试，状态未知，禁止重发', 'multiple_attempts_unknown')

    task = ''
    received_at = None
    platform = data.get('platform')
    if platform is None:
        add('platform_accepted', 'missing', '尚无平台受理回执')
    else:
        _object(platform, ('task_id',), (*RECEIPT_IDENTITY_FIELDS, 'http_status', 'received_at'))
        task = _text(platform.get('task_id', ''), 'task_id', 200, allow_empty=True)
        received_at, time_issue = _receipt_time(platform, 'received_at', now)
        http_status = platform.get('http_status')
        http_failed = http_status is not None and (type(http_status) is not int or not 200 <= http_status <= 299)
        issue = (_receipt_scope(platform, target) or time_issue
                 or ('identity_mismatch' if task and task != platform['task_id'] else None)
                 or ('acceptance_http_failed' if http_failed else None))
        if issue or not task:
            unresolved('platform_accepted', issue or 'task_id_missing')
        else:
            add('platform_accepted', 'accepted', '资料记录的平台受理任务 ' + task[:40])

    task_scope = {**target, 'task_id': task}
    product_id = None
    imported = data.get('import_result')
    if imported is None:
        add('import_result', 'missing', '尚无导入结果', 'import_result_missing')
    else:
        _object(imported, ('status',), (*RECEIPT_TASK_FIELDS, 'product_ids', 'error'))
        status = _text(imported['status'], 'import_status', 40)
        if status not in ('pending', 'completed', 'failed', 'partial'):
            raise ValueError('receipt_invalid_import_status')
        ids = imported.get('product_ids', [])
        if type(ids) is not list or any(type(x) is not str or not x or x != _text(x, 'product_id', 200) for x in ids):
            raise ValueError('receipt_invalid_product_ids')
        issue = _receipt_scope(imported, task_scope) if task else 'task_id_missing'
        if issue:
            unresolved('import_result', issue)
        elif status == 'completed' and imported.get('error'):
            add('import_result', 'unknown', '导入资料同时记录完成和错误', 'import_conflicting_result')
        elif status == 'completed' and len(ids) != 1:
            unresolved('import_result', 'ambiguous_product_ids' if ids else 'product_id_missing')
        elif status == 'completed':
            product_id = ids[0]
            add('import_result', 'completed', '资料记录的导入商品 ID ' + product_id)
        else:
            add('import_result', status, '导入结果尚未完成', 'import_not_completed')

    product_scope = {**task_scope, 'product_id': product_id}
    moderated_at = None
    review = data.get('review_result')
    if review is None:
        add('review_result', 'missing', '尚无平台审核结果', 'review_result_missing')
    else:
        _object(review, ('status',), (*RECEIPT_PRODUCT_FIELDS, 'moderated_at', 'reasons'))
        status = _text(review['status'], 'review_status', 40)
        if status not in ('pending', 'approved', 'rejected'):
            raise ValueError('receipt_invalid_review_status')
        moderated_at, time_issue = _receipt_time(review, 'moderated_at', now, received_at)
        issue = (_receipt_scope(review, product_scope) or time_issue) if product_id else 'product_id_missing'
        if issue:
            unresolved('review_result', issue)
        else:
            review_details = {'pending': '资料记录的审核尚未完成', 'approved': '资料记录的审核已通过', 'rejected': '资料记录的审核未通过'}
            add('review_result', status, review_details[status], None if status == 'approved' else 'review_not_approved')

    sellability_evidence = None
    sellable = data.get('region_sellability')
    if sellable is None:
        add('sellable_in_region', 'unknown', '未取得目标地区可售证据', 'sellability_missing')
    else:
        _object(sellable, ('region', 'status'), (*RECEIPT_PRODUCT_FIELDS, 'observed_at', 'source_ref'))
        region = _text(sellable['region'], 'sellability_region', 8)
        status = _text(sellable['status'], 'sellability_status', 40)
        if status not in ('purchasable', 'out_of_stock', 'not_listed', 'unknown'):
            raise ValueError('receipt_invalid_sellability')
        observed, time_issue = _receipt_time(sellable, 'observed_at', now, moderated_at if moderated_at is not None else received_at)
        source_ref = _text(sellable.get('source_ref') or '', 'source_ref', 500, allow_empty=True)
        if region != 'RU':
            unresolved('sellable_in_region', 'region_mismatch')
        elif not product_id:
            unresolved('sellable_in_region', 'product_id_missing')
        elif issue := _receipt_scope(sellable, product_scope) or time_issue:
            unresolved('sellable_in_region', issue)
        elif observed is None or not source_ref:
            unresolved('sellable_in_region', 'sellability_evidence_missing')
        else:
            sellability_evidence = {**product_scope, 'region': region, 'status': status,
                                    'observed_at': sellable['observed_at'], 'source_ref': source_ref}
            availability = {'purchasable': '资料记录为可购买', 'out_of_stock': '资料记录为缺货',
                            'not_listed': '资料记录为未上架', 'unknown': '资料记录的可购买状态未知'}
            add('sellable_in_region', status, availability[status], None if status == 'purchasable' else 'not_purchasable')

    can_show_sellable = (
        states['platform_accepted']['state'] == 'accepted'
        and states['import_result']['state'] == 'completed'
        and states['review_result']['state'] == 'approved'
        and states['sellable_in_region']['state'] == 'purchasable'
        and states['sending']['state'] not in ('failed', 'unknown')
    )
    blockers = [k for k, v in states.items() if v['blocked_reason']]
    return {
        'schema': RECEIPT_SCHEMA,
        'states': states,
        'can_show_sellable': can_show_sellable,
        'sellability_evidence': sellability_evidence,
        'platform_verified': False,
        'blockers': blockers,
        'platform_task_id_is_not_sellable': True,
        'external_execution_allowed': False,
        'notes': ['平台只给任务号或 HTTP 成功不显示已上架；受理、导入、审核、可售分别展示。',
                  '身份或字段不匹配为未知；未知不重发、不冒充成功。',
                  '超时后只核对同店、同 SKU、同任务与商品 ID；刷新和重启不产生第二次写入。'],
    }



# ---------------------------------------------------------------------------
# Scenario 6: mature-batch retrospect, same basis, no auto-scale on small sample
# ---------------------------------------------------------------------------

RETRO_SCHEMA = 'commerce-ozon-trial-retrospect-v1'
MIN_MATURE_ORDERS = 30


def _trial_period(batch):
    pairs = [(field, _text(batch[field], field, 64)) for field in ('period_start', 'period_end')]
    try:
        instants = []
        for field, value in pairs:
            if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                day = date.fromisoformat(value)
                instants.append(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())
            else:
                instants.append(_instant(value, field))
        if instants[0] > instants[1]:
            raise ValueError()
    except ValueError:
        raise ValueError('retro_invalid_batch_period') from None
    return dict(pairs)


def trial_retrospect(data):
    _object(data, ('store_ref', 'sku', 'batch', 'predicted', 'actual'),
            ('settlement_currency', 'min_mature_orders', 'stop_loss'))
    store_ref = _text(data['store_ref'], 'store_ref', 120)
    sku = _text(data['sku'], 'sku', 200)
    batch = data['batch']
    _object(batch, ('batch_id', 'period_start', 'period_end', 'fulfillment_route_id', 'mature'),
            ('orders_shipped', 'orders_settled', 'stockout_days', 'route_changed'))
    period = _trial_period(batch)
    if type(batch['mature']) is not bool:
        raise ValueError('retro_invalid_mature_flag')
    route_changed = batch.get('route_changed', False)
    if type(route_changed) is not bool:
        raise ValueError('retro_invalid_route_changed')
    counts = {
        field: None if batch.get(field) is None else int(number(batch[field], field, maximum=10**9, integer=True))
        for field in ('orders_shipped', 'orders_settled', 'stockout_days')
    }
    orders, settled = counts['orders_shipped'], counts['orders_settled']
    if orders is not None and settled is not None and settled > orders:
        raise ValueError('retro_settled_exceeds_shipped')
    minimum = int(number(data.get('min_mature_orders', MIN_MATURE_ORDERS), 'min_mature_orders',
                         minimum=1, maximum=10**9, integer=True))
    predicted, actual = data['predicted'], data['actual']
    _object(predicted, ('per_shipped_order', 'currency', 'branch_rates', 'basis_note'))
    _object(actual, ('per_shipped_order', 'currency', 'branch_rates', 'evidence_ref'))
    for name, row in (('predicted', predicted), ('actual', actual)):
        if not re.fullmatch('[A-Z]{3}', str(row['currency'])):
            raise ValueError('retro_invalid_currency')
        number(row['per_shipped_order'], name + '_per_shipped_order', minimum=-10**9, maximum=10**12)
        if type(row['branch_rates']) is not dict or set(row['branch_rates']) - set(BRANCHES):
            raise ValueError('retro_invalid_branch_rates')
        try:
            total_rate = sum(number(v, 'branch_rate', maximum=1) for v in row['branch_rates'].values())
        except ValueError:
            raise ValueError('retro_invalid_branch_rates') from None
        if total_rate != Decimal('1'):
            raise ValueError('retro_branch_rates_must_sum_to_one')
    if predicted['currency'] != actual['currency']:
        raise ValueError('retro_currency_mismatch')
    settlement_currency = data.get('settlement_currency', actual['currency'])
    if settlement_currency != actual['currency']:
        raise ValueError('retro_settlement_currency_mismatch')
    if set(predicted['branch_rates']) != set(actual['branch_rates']):
        raise ValueError('retro_branch_set_mismatch')
    predicted_value = Decimal(str(predicted['per_shipped_order']))
    actual_value = Decimal(str(actual['per_shipped_order']))
    variance = actual_value - predicted_value
    variance_pct = None
    if predicted_value != 0:
        exact_percentage = variance / abs(predicted_value) * 100
        percentage = float(exact_percentage)
        if math.isfinite(percentage):
            if abs(percentage) < 10**20:
                percentage = float(exact_percentage.quantize(Decimal('0.01')))
            variance_pct = percentage
    reasons = []
    if not batch['mature']:
        reasons.append('batch_not_mature')
    if orders is None:
        reasons.append('orders_shipped_missing')
    if settled is None:
        reasons.append('orders_settled_missing')
    elif settled < minimum:
        reasons.append('settled_orders_below_minimum')
    sample_ok = not reasons
    if route_changed:
        reasons.append('fulfillment_route_changed')
    if counts['stockout_days']:
        reasons.append('stockout_in_batch')
    comparison_ready = not reasons
    stop_status = None
    stop_loss_value = None
    if data.get('stop_loss') is not None:
        stop_loss_value = _branch_number(data['stop_loss'], 'retro_invalid_stop_loss', 0, 10**12)
        stop_status = 'within' if actual_value >= -stop_loss_value else 'breached'
    if not sample_ok:
        recommendation = 'HOLD_INSUFFICIENT_EVIDENCE'
        recommendation_text = '样本不足或批次未成熟：不建议据此扩量、改价或停卖；补齐成熟批次后按同一口径重算。'
    elif stop_status == 'breached':
        recommendation = 'STOP_AND_REVIEW'
        recommendation_text = '成熟批次实际贡献已跌破止损线，建议停止放量并由经营负责人复核成本与定价。'
    elif not comparison_ready:
        recommendation = 'HOLD_CONFOUNDED_BATCH'
        recommendation_text = '换线路或断货影响了比较。请按同一线路及库存条件拆分批次后重新核对。'
    elif variance < 0:
        recommendation = 'REVIEW_BEFORE_SCALE'
        recommendation_text = '成熟批次实际低于预估，先核对费用与退货口径再决定是否扩量。'
    else:
        recommendation = 'REVIEW_AND_CONSIDER_SCALE'
        recommendation_text = '成熟批次实际不低于预估；扩量、补货、改价仍须经营负责人逐项批准。'
    return {
        'schema': RETRO_SCHEMA,
        'status': 'MEASURED' if sample_ok else 'HOLD',
        'store_ref': store_ref,
        'sku': sku,
        'batch': {
            'batch_id': _text(batch['batch_id'], 'batch_id', 120),
            **period,
            'fulfillment_route_id': _text(batch['fulfillment_route_id'], 'fulfillment_route_id', 120),
            'mature': batch['mature'],
            **counts,
            'route_changed': route_changed,
        },
        'predicted': {'per_shipped_order': float(predicted_value), 'currency': predicted['currency'],
                      'branch_rates': predicted['branch_rates'],
                      'basis_note': _text(predicted['basis_note'], 'basis_note', 1000)},
        'actual': {'per_shipped_order': float(actual_value), 'currency': actual['currency'],
                   'branch_rates': actual['branch_rates'],
                   'evidence_ref': _text(actual['evidence_ref'], 'evidence_ref', 1000)},
        'variance': {'amount': float(variance.quantize(Decimal('0.01'))), 'currency': actual['currency'],
                     'percent': variance_pct},
        'min_mature_orders': minimum,
        'settled_orders': settled,
        'sample_sufficient': sample_ok,
        'comparison_ready': comparison_ready,
        'sample_reasons': reasons,
        'settlement_currency': settlement_currency,
        'stop_loss': None if stop_loss_value is None else float(stop_loss_value),
        'stop_loss_status': stop_status,
        'recommendation': recommendation,
        'recommendation_text': recommendation_text,
        'auto_scale_recommended': False,
        'pricing_or_restock_actions_executed': False,
        'external_execution_allowed': False,
        'notes': ['预估与实际必须同币种、同分支集合、同成熟批次口径，否则不可比。',
                  '样本不足或批次未成熟时不建议自动扩量；扩量、补货、改价、停卖由经营负责人决定。',
                  '批次内出现换线路或断货时，差异不能直接归因于商品或定价。'],
    }


HANDLERS = {
    'commerce_ozon_selection_preflight': evaluate_preflight,
    'commerce_ozon_dual_economics': evaluate_dual_economics,
    'commerce_ozon_candidate_pool': evaluate_candidates,
    'commerce_ozon_branch_contribution': branch_contribution,
    'commerce_ozon_receipt_states': receipt_states,
    'commerce_ozon_trial_retrospect': trial_retrospect,
}


def invoke(name, args):
    return HANDLERS[name](args['input'])


def definitions(schema):
    body = schema({'input': {'type': 'object'}}, ['input'])
    return [
        ('commerce_ozon_selection_preflight',
         '核对Ozon单商品选品至上架准备的多源规格/片数/时长/温度冲突、跨品类隔离、实物与测试证据、准售/进口/承运三份准入结论及版本化审批失效；缺证或冲突时禁用外部发布按钮。只读，不修改店铺',
         body),
        ('commerce_ozon_dual_economics',
         '按RUB展示价与实际结算币种计算基准/保守两套成本利润情景，拆分正常签收、未开封拒收/未取、开箱拒收、签收后退货及未发取消，严格区分Excel空值与显式零并去重。只读，不改价或写库',
         body),
        ('commerce_ozon_candidate_pool',
         '登记Ozon热销/搜索词、国内新品与授权报表线索，保留俄语原词、时间窗、地区、单位与许可范围；同源转载去重、未知维度显示未评估并按四权重给分与覆盖率。只读，不抓取网页',
         body),
        ('commerce_ozon_branch_contribution',
         '按成熟批次的分支占比与该分支净结算计算每个已发订单的期望贡献（如85%×100+10%×-80+5%×-150=69.5 RUB）；未发取消单列，退回品不默认可再售。只读压力测算，非真实利润',
         body),
        ('commerce_ozon_receipt_states',
         '检查传入的七阶段回执。按同店、同SKU、同任务、同商品ID核对受理、导入、审核和地区可购买证据，保留观察时间与来源。只读，无实时平台核验或提交',
         body),
        ('commerce_ozon_trial_retrospect',
         '按成熟批次比较预估与实际贡献（同币种、同分支集合、同口径），标出差异、止损状态与样本是否充分；样本不足或批次未成熟不建议自动扩量。只读，不改价不补货',
         body),
    ]

