"""Synthetic confirmed order scope for the settlement browser gate."""


SCOPE = {'platform': 'ozon', 'store_ref': 'synthetic-store', 'market': 'RU'}


def _install_order(app, scope):
    store = scope['store_ref']
    mapping = {
        key: key
        for key in (
            'order_id',
            'line_id',
            'sku',
            'order_date',
            'quantity',
            'unit_price',
            'currency',
        )
    }
    preview = app.invoke(
        'commerce_order_import_preview',
        {
            'filename': 'synthetic-settlement-orders.csv',
            'content': (
                'order_id,line_id,sku,order_date,quantity,unit_price,currency\n'
                'SYN-1,1,SYN-A,2026-11-01,2,12.50,CNY\n'
            ),
            'scope': scope,
            'synthetic': True,
            'field_mapping': mapping,
            'idempotency_key': 'settlement-browser-order-preview-' + store,
        },
        'test',
    )
    confirmed = app.invoke(
        'commerce_order_import_confirm',
        {
            'batch_id': preview['id'],
            'expected_sha256': preview['sha256'],
            'confirmed': True,
            'idempotency_key': 'settlement-browser-order-confirm-' + store,
        },
        'test',
    )
    if confirmed.get('accepted_count') != 1:
        raise RuntimeError('settlement_browser_order_fixture_not_confirmed')


def install(app):
    _install_order(app, SCOPE)
    _install_order(app, {**SCOPE, 'store_ref': 'synthetic-accrual-store'})
    return SCOPE
