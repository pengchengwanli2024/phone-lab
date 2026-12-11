"""Synthetic reviewed support draft for the real message-delivery browser gate."""


def install(app):
    scope = {'platform': 'ozon', 'store_ref': 'synthetic-store', 'market': 'RU'}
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
    preview = app.order_imports.preview(
        'support-orders.csv',
        'order_id,line_id,sku,order_date,quantity,unit_price,currency\n'
        'SYN-1,1,SYN-A,2026-11-01,2,12.50,CNY\n',
        scope,
        True,
        mapping,
        'delivery-browser-order-preview',
    )
    confirmed = app.order_imports.confirm(
        preview['id'],
        preview['sha256'],
        True,
        'delivery-browser-order-confirm',
    )
    prepared = app.order_support.prepare(
        demo=True,
        platform='ozon',
        store_id='synthetic-store',
        market='RU',
        order_id='SYN-1:1',
        import_batch_id=confirmed['id'],
    )

    def source(kind, key):
        document = app.business.template(kind)['document']
        document.update(
            scope={
                'platform': 'ozon',
                'store_ref': 'synthetic-store',
                'subject_ref': 'SYN-1',
            },
            synthetic=True,
        )
        if kind != 'conversation':
            document['records'] = [
                {'key': 'order_ref', 'value': 'SYN-1'},
                {'key': 'market', 'value': 'RU'},
                {'key': 'policy_ref', 'value': 'synthetic-policy'},
            ]
        result = app.business.import_source(document, key)
        return {'id': result['source_id'], 'version': result['version'], 'sha256': result['sha256']}

    conversation = source('conversation', 'delivery-browser-conversation')
    facts = source('support', 'delivery-browser-facts')
    draft = app.order_support.draft(
        context=prepared['context'],
        source_refs=[conversation, facts],
        content={
            'fields': {
                'conversation_ref': 'SYN-1',
                'reply': '合成买家回复：订单已进入人工核对，外部渠道发送结果另行登记。',
                'policy_ref': 'synthetic-policy',
            },
            'citations': {
                'policy_ref': {'source_id': facts['id'], 'key': 'policy_ref'},
            },
        },
        idempotency_key='delivery-browser-support-draft',
    )
    reviewed = app.order_support.review(
        draft_id=draft['id'],
        expected_sha256=draft['draft']['draft_sha256'],
        decision='reviewed',
        confirmed=True,
        idempotency_key='delivery-browser-support-review',
    )
    return {'draft_id': reviewed['id'], 'order_context': prepared['context']}
