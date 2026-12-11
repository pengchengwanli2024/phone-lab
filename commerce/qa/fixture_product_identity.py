"""Isolated synthetic candidate and inventory identities for browser acceptance."""
from organization_candidates import create_candidate
from research import canonical


def install(app, target_case_id):
    context = app.organization.exchange.context(target_case_id)
    result = create_candidate(
        app.core.path,
        context,
        key='identity-candidate',
        name='合成候选 · 便携式榨汁机',
        source_ref='synthetic:identity-candidate',
        currency='CNY',
    )
    candidate = result['case']
    scope = dict(candidate['scope'], synthetic=True)
    with app.core.db() as db:
        db.execute('UPDATE org_cases SET scope=? WHERE id=?', (canonical(scope), candidate['id']))
    snapshot = app.product_workspace.get(candidate['id'])
    app.product_workspace.save(
        candidate['id'],
        'plan',
        {'goal': '核对候选身份后再继续试销准备', 'steps': [{'title': '核对真实商品、SKU 与变体证据'}]},
        0,
        snapshot['source_sha256'],
    )
    return candidate['id'], target_case_id
