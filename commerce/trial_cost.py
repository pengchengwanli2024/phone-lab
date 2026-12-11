"""Price floor for one saleable unit in a single documented tariff/quantity band."""
from decimal import Decimal, ROUND_CEILING
import re
from supply_quotes import convert_quote_batch, quote_batch

def D(value):
    return Decimal(str(value))
TOPICS = {
    'shipping': ('试销运费依据', {'direct': '每套正向全程运费', 'pack': '每套包装费', 'other': '其他逐套固定成本（含适用税费）'}),
    'fx': ('试销汇率依据', {'from_currency': '报价币种', 'rate': '每一报价币折合的结算币（含换汇成本）'}),
    'fees': ('试销平台费依据', {'percent': '按售价计的全部扣费（含平台、支付、广告和适用税费，%）', 'fixed': '每单固定扣费', 'min_price': '适用最低售价', 'max_price': '适用最高售价'}),
    'returns': ('试销退货依据', {'percent': '预计退货率（%）', 'loss': '每次退货相对成交新增净损失（不含退款本金，扣除回收和退费）'}),
}
REQUESTS = {
    'shipping': '补承运商可接单线路、销售包装的实测计费重、分区全程报价和包装成本，并留存所选报价的供货包装实测。',
    'fx': '补报价币到售价币的实际结算渠道、汇率方向、点差与有效期。',
    'fees': '补卖家类目、履约模式、适用售价档及完整扣费凭据。',
    'returns': '补同口径退货率、退款处理、逆向物流、货损及可回收金额。',
}
COMMON = {'currency': '售价与结算币种', 'quantity': '本组证据适用的采购套数'}
SHIPPING_MEASUREMENTS = {
    'length_cm': '实测包装长（cm）',
    'width_cm': '实测包装宽（cm）',
    'height_cm': '实测包装高（cm）',
    'weight_kg': '实测包装毛重（kg）',
    'units_per_pack': '实测每包装件数',
}
TITLES = {k: v[0] for k, v in TOPICS.items()}


def has_original(row):
    return bool(row.get('url') or any(item['role'] == 'document' and item['media_id']
                                     for item in row.get('images', ())))


def matching_fx(sources, quote, scope, target, quantity):
    binding = {'topic':'fx', 'scope':scope, 'quote_sha256':quote['sha256'], 'quantity':quantity,
               'currency':target, 'from_currency':quote['fields']['currency']}
    matches = [row for row in sources if row['kind'] == 'document' and not row['archived']
               and all((row.get('cost_basis') or {}).get(k) == v for k,v in binding.items())]
    if len(matches) != 1:
        return None
    row = matches[0]
    rate = row['cost_basis'].get('rate')
    if (not rate or not row['fresh'] or not row['recent'] or not row['valid_until']
            or row['review_state'] != 'checked' or not has_original(row)):
        return None
    return {**{k: row[k] for k in ('id','revision','sha256','observed_at','valid_until')},
            'from_currency':binding['from_currency'], 'to_currency':target, 'rate':rate}


def validate(basis):
    if type(basis) is not dict or not isinstance(basis.get('topic'), str) or basis['topic'] not in TOPICS:
        raise ValueError('evidence_invalid_cost_basis')
    keys = COMMON | TOPICS[basis['topic']][1]
    if basis['topic'] == 'shipping':
        keys = keys | SHIPPING_MEASUREMENTS
    if set(basis) - set(keys) - {'topic', 'scope', 'quote_sha256'}:
        raise ValueError('evidence_invalid_cost_basis')
    for key in ('scope', 'quote_sha256'):
        if key in basis and not re.fullmatch('[a-f0-9]{64}', str(basis[key])):
            raise ValueError('evidence_invalid_cost_binding')
    for key in keys:
        value = basis.get(key)
        if value is None or value == '':
            continue
        if key.endswith('currency'):
            if type(value) is not str or not re.fullmatch('[A-Z]{3}', value):
                raise ValueError('evidence_invalid_currency')
        elif key in SHIPPING_MEASUREMENTS:
            if type(value) not in (int, float) or not 0 < value <= 10**12 or (
                key == 'units_per_pack' and type(value) is not int
            ):
                raise ValueError('evidence_invalid_shipping_measurement')
        elif type(value) not in (int, float) or not 0 <= value <= 10**12 or (key == 'percent' and value > 100) or (key in ('quantity','rate') and value <= 0) or (key == 'quantity' and type(value) is not int):
            raise ValueError('evidence_invalid_cost_number')


def shipping_sample(row, basis, quote):
    measurements = {key: basis.get(key) for key in SHIPPING_MEASUREMENTS}
    if not (row.get('model') or row.get('variant')) or not all(measurements.values()):
        return {'status': 'missing_measurement'}
    declared = {key: quote['fields']['packaging'][key] for key in SHIPPING_MEASUREMENTS}
    return {
        'status': 'checked' if measurements['units_per_pack'] == declared['units_per_pack'] else 'pack_count_mismatch',
        'source': {key: row[key] for key in ('id', 'revision', 'sha256', 'observed_at', 'model', 'variant')},
        'quote_sha256': quote['sha256'], 'measured': measurements, 'quoted': declared,
    }


def _planned_price_check(calculation, *, currency, floor, ceiling, fixed, fee_rate, quantity, budget):
    check = {'price': None, 'maximum_price': format(ceiling, 'f'), 'batch_cost': None}
    if calculation.get('status') != 'CALCULATED' or calculation.get('stale') or calculation.get('currency') != currency:
        return {**check, 'status': 'missing_price', 'reason': '补充与凭据同币种的当前售价测算。'}
    price = D(calculation['price'])
    check['price'] = format(price, '.2f')
    if price < floor:
        return {**check, 'status': 'below_floor', 'reason': '当前售价低于已核费用的条件最低售价。'}
    if price > ceiling:
        return {**check, 'status': 'outside_fee_band', 'reason': '当前售价超出已核平台费率的适用价档。'}
    batch = ((fixed + price * fee_rate) * quantity).quantize(D('.01'), rounding=ROUND_CEILING)
    check['batch_cost'] = format(batch, 'f')
    if budget is not None and batch > D(budget):
        return {**check, 'status': 'over_budget', 'reason': '按当前售价重算后，整批预计成本已超出试销预算。'}
    return {**check, 'status': 'within_basis', 'reason': ''}


def assessment(sources, proposal, quotes, supply, scope, *, calculation=None, require_original=False, selected_fx=None):
    ref = (supply or {}).get('payload', {}).get('quote_ref', {})
    eligible_statuses = ('READY_FOR_SELECTION','CURRENCY_MISMATCH') if selected_fx else ('READY_FOR_SELECTION',)
    quote = next((q for q in quotes if (supply or {}).get('intact') and q['status'] in eligible_statuses
                  and q['scope_current'] and q['intact'] and q['quote_id']==ref.get('quote_id') and q['sha256']==ref.get('sha256')), None)
    target, quantity = proposal.get('currency'), proposal.get('trial_quantity')
    rows = [dict(topic='quote', label='正式报价', ready=bool(quote), reason='' if quote else '补齐并选用当前有效的正式报价，再核对每套价格、起订和整包数。')]
    data = {}
    sample = {'status': 'shipping_evidence_pending'}
    for topic, (label, fields) in TOPICS.items():
        matches = [s for s in sources if not s['archived'] and s['kind']=='document'
                   and ((s.get('cost_basis') or {}).get('topic')==topic or s['label']==label)]
        if topic == 'fx' and quote:
            bound = [s for s in matches if (basis := s.get('cost_basis') or {}).get('quote_sha256') == quote['sha256']
                     and basis.get('currency') == target and basis.get('quantity') == quantity
                     and basis.get('from_currency') == quote['fields']['currency']]
            matches = bound or matches
        row = matches[0] if len(matches)==1 else {}
        basis = row.get('cost_basis') or {}
        original = has_original(row)
        has_source = original or (not require_original and row.get('notes'))
        ready = bool(quote and row.get('fresh') and row.get('recent') and row.get('review_state')=='checked'
                     and row.get('valid_until') and has_source and basis.get('topic')==topic
                     and basis.get('scope')==scope and basis.get('quote_sha256')==quote['sha256']
                     and basis.get('currency')==target and target and quantity and basis.get('quantity')==quantity
                     and all(basis.get(k) not in (None,'') for k in fields))
        if ready and topic=='fx':
            ready = basis['from_currency']==quote['fields']['currency'] and (target!=basis['from_currency'] or basis['rate']==1)
        reason = ''
        if len(matches)>1:
            reason = '多条记录待合并或归档。'
        elif not ready:
            reason = REQUESTS[topic]
            if basis:
                if not row.get('fresh') or not row.get('recent'):
                    reason = '凭据已过期或超出采集时窗，请更新来源。'
                elif row.get('review_state')!='checked':
                    reason = '待人工核对。'+reason
                elif require_original and not original:
                    reason = '补充原始凭据链接或归档原始凭据。'
                elif quote and basis.get('quote_sha256')!=quote['sha256']:
                    reason = '报价版本已变化，请按新版本重新核对。'
                elif basis.get('quantity')!=quantity or basis.get('currency')!=target:
                    reason = '证据数量或币种与方案不一致。'
                else:
                    reason = '核对报价绑定、费用口径、有效期及缺项。'+reason
        editor_fields = COMMON | fields
        if topic == 'shipping':
            editor_fields |= SHIPPING_MEASUREMENTS
            if ready:
                sample = shipping_sample(row, basis, quote)
        rows.append(dict(topic=topic,label=label,ready=ready,reason=reason,entry_id=row.get('id'),fields=editor_fields,conflict=len(matches)>1))
        if ready:
            data[topic] = basis
    result = dict(status='HOLD',rows=rows,scope=scope,quote_sha256=quote['sha256'] if quote else None,requires_original=require_original,
                  currency=target,quantity=quantity,minimum_order=None,minimum_price=None,goods_subtotal=None,goods_budget_status='unknown',planned_price_check=None,conditions=[],external_execution_allowed=False,
                  order_units=None,purchase_unit_price=None,price_tier_min_units=None,shipping_sample=sample)
    settled = None
    if quote:
        fields = quote['fields']
        pack = int(fields['packaging']['units_per_pack'])
        result['minimum_order'] = quote_batch(fields, 0)['order_units']
        if quantity:
            batch = quote_batch(fields, int(quantity))
            result.update(order_units=batch['order_units'],purchase_unit_price=batch['unit_price'],
                          price_tier_min_units=batch['price_tier_min_units'])
            if selected_fx:
                current_fx = matching_fx(sources, quote, scope, target, quantity)
                settled = convert_quote_batch(batch, current_fx) if current_fx and current_fx == selected_fx else None
                if not settled:
                    result['conditions'].append('按当前数量与汇率重新比较并选用外币报价。')
                    return result
                result.update(purchase_unit_price=settled['unit_price'], fx_reference=settled['fx_reference'])
    if quote and 'fx' in data and quantity:
        goods = D(settled['goods_subtotal']) if settled else D(batch['unit_price'])*D(data['fx']['rate'])*batch['order_units']
        result['goods_subtotal'] = format(goods, 'f')
        budget = proposal.get('trial_budget')
        if budget is not None:
            result['goods_budget_status'] = 'over_budget' if goods>D(budget) else 'goods_only_within_budget'
            if goods>D(budget):
                result['conditions'].append('仅采购货款已超出试销预算。')
                return result
    if not all(r['ready'] for r in rows):
        return result
    if quantity < result['minimum_order'] or quantity % pack:
        result['conditions'].append('方案数量须达到正式起订量，且为整包倍数。')
        return result
    if proposal.get('min_contribution_rate') is None:
        result['conditions'].append('补充目标贡献率。')
        return result
    ship, fees, returns = data['shipping'], data['fees'], data['returns']
    purchase = D(settled['unit_price']) if settled else D(batch['unit_price'])*D(data['fx']['rate'])
    fixed = purchase+sum(D(ship[k]) for k in ('direct','pack','other'))+D(fees['fixed'])+D(returns['percent'])/100*D(returns['loss'])
    if proposal.get('trial_budget') is not None and fixed*quantity>D(proposal['trial_budget']):
        result['conditions'].append('当前批量的已核固定成本与预计退货损失已超试销预算。')
        return result
    fee_rate = D(fees['percent']) / 100
    retained = 1 - fee_rate - D(returns['percent']) / 100 - D(proposal['min_contribution_rate'])
    if retained<=0:
        result['conditions'].append('扣除退款、按价扣费和目标贡献后，无可覆盖成本的收入。')
        return result
    price = max(fixed/retained,D(fees['min_price'])).quantize(D('.01'),rounding=ROUND_CEILING)
    if proposal.get('trial_budget') is not None and (fixed+price*fee_rate)*D(quantity)>D(proposal['trial_budget']):
        result['conditions'].append('当前批量在条件底价的预计成本已超试销预算。')
        return result
    if price>D(fees['max_price']):
        result['conditions'].append('本费率价档内无满足目标贡献的售价。')
        return result
    result.update(status='CONDITIONAL', minimum_price=format(price,'f'), conditions=['限当前数量与费用价档，每单一套；仍须核对需求、试销预算、滞销风险和最大损失。'])
    if calculation is not None:
        check = _planned_price_check(calculation, currency=target, floor=price, ceiling=D(fees['max_price']),
                                     fixed=fixed, fee_rate=fee_rate, quantity=D(quantity),
                                     budget=proposal.get('trial_budget'))
        result['planned_price_check'] = check
        if check['reason']:
            result['conditions'].append(check['reason'])
    return result
