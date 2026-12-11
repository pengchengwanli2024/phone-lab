"""Synthetic frozen hold review for the product decision-sheet browser gate."""

from datetime import datetime, timedelta, timezone


def install(app, case_id):
    workspace = app.product_workspace
    app.organization.set_currency(case_id, 'RUB')
    fields = {
        'supplier': '合成供应方', 'currency': 'RUB', 'purchase_cost': 30,
        'lead_time_days': 14, 'moq': 5, 'source_ref': 'synthetic:decision-quote-v1',
        'valid_until': (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
        'packaging': {'length_cm': 10, 'width_cm': 8, 'height_cm': 5,
                      'weight_kg': 0.2, 'units_per_pack': 5},
    }
    quote = workspace.supply.save(
        case_id, 'decision-browser-quote', fields, 0, workspace.get(case_id)['source_sha256'],
        'decision-browser-quote-v1',
    )
    workspace.supply.select(
        case_id, quote['quote_id'], quote['sha256'], workspace.get(case_id)['source_sha256'],
        'decision-browser-select-v1',
    )
    cost_inputs = {
        'currency': 'RUB', 'price': 239, 'purchase_cost': 30, 'domestic_shipping': 5,
        'packaging': 3, 'fulfillment_cost': 12, 'electronic_fee': 0, 'commission_rate': 0.1,
        'payment_rate': 0.02, 'return_rate': 0.03, 'ad_rate': 0.05,
    }
    source_sha = workspace.get(case_id)['source_sha256']
    cost = workspace.save(case_id, 'cost', {'input': cost_inputs}, 0, source_sha)
    workspace.calculate(case_id, cost['revision'], source_sha)

    dossier = app.product_evidence.get(case_id)
    checks = {
        key: {'status': 'pending', 'note': '合成验收保留待补证', 'evidence_refs': []}
        for key in dossier['criteria']
    }
    review = app.product_evidence.review_save(
        case_id,
        {
            'decision': 'hold',
            'reason': '合成验收：等待需求、正式报价、样品、完整费用与素材权利。',
            'checks': checks,
        },
        dossier['dossier_sha256'],
        'product-decision-browser-review',
        '合成经营负责人',
    )
    return {'review_id': review['review']['id'], 'review_sha256': review['review']['sha256'],
            'quote_sha256': quote['sha256']}
