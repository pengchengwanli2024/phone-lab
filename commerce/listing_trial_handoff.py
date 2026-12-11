"""Bind a local selection decision to an exact Ozon listing target."""
from decimal import Decimal
import json

from product_source_scope import OZON_CATALOG_STORE
from research import canonical, digest


def is_new_candidate(scope):
    return not scope.get('product_id') and (
        scope.get('origin') == 'research_candidate_not_inventory' or scope.get('inventory_type') == 'candidate')


def _supports(target):
    return (target['platform'], target['store_ref'], target['market']) == ('ozon', OZON_CATALOG_STORE, 'RU')


def required(service, target):
    """An applicable selection decision is required even when its projection is unavailable."""
    if not _supports(target):
        return False
    case_id = target['case_id']
    with service.core.db() as db:
        row = db.execute(
            "SELECT scope,EXISTS(SELECT 1 FROM product_evidence_reviews WHERE case_id=org_cases.id) "
            "OR EXISTS(SELECT 1 FROM product_identity_mappings WHERE status='active' "
            "AND json_extract(document,'$.target_case_id')=org_cases.id) FROM org_cases WHERE id=?",
            (case_id,),
        ).fetchone()
    return bool(row and (row[1] or is_new_candidate(json.loads(row[0]))))


def _review_source(service, case_id, connection, sku, product_id):
    with service.core.db() as db:
        direct = db.execute(
            'SELECT id FROM product_evidence_reviews WHERE case_id=? ORDER BY rowid DESC LIMIT 1',
            (case_id,),
        ).fetchone()
        if direct:
            return case_id, direct[0], None
        candidates = db.execute(
            "SELECT m.source_case_id,(SELECT r.id FROM product_evidence_reviews r "
            "WHERE r.case_id=m.source_case_id ORDER BY r.rowid DESC LIMIT 1) "
            "FROM product_identity_mappings m WHERE m.status='active' "
            "AND json_extract(m.document,'$.target_case_id')=?",
            (case_id,),
        ).fetchall()
    matches = []
    for source_case, review_id in candidates:
        if not review_id:
            continue
        mapping = service.product_identity.for_case(source_case)
        if (mapping and mapping['status'] == 'active' and mapping['target_store_ref'] == connection
                and mapping['target_sku'] == sku and mapping['target_product_id'] == product_id):
            matches.append((source_case, review_id, mapping))
    return matches[0] if len(matches) == 1 else (None, None, None)


def _issues(sheet, fields):
    proposal = sheet['proposal']
    trial_cost = sheet['trial_cost']
    planned = trial_cost.get('planned_price_check') or {}
    issues = []
    if not sheet['review_current']:
        issues.append('review_stale')
    if sheet['review']['decision'] != 'trial':
        issues.append('decision_not_trial')
    if not proposal['currency'] or not fields['currency']:
        issues.append('currency_unchecked')
    elif proposal['currency'] != fields['currency']:
        issues.append('currency_mismatch')
    if planned.get('status') != 'within_basis' or not planned.get('price') or not fields['price']:
        issues.append('price_unchecked')
    elif Decimal(planned['price']) != Decimal(fields['price']):
        issues.append('price_outside_review')
    quantity = fields['quantity']
    maximum = proposal['trial_quantity']
    if type(maximum) is not int or type(quantity) is not int:
        issues.append('quantity_unchecked')
    elif not 1 <= quantity <= maximum:
        issues.append('quantity_outside_review')
    return issues


def current(service, plan):
    resolved = resolve(service, plan)
    return resolved[0] if resolved else None


def resolve(service, plan):
    """Return the review summary and the decision file from the same read."""
    target = plan['target']
    if not _supports(target):
        return None
    case_id = target['case_id']
    with service.core.db() as db:
        row = db.execute('SELECT connection,scope FROM org_cases WHERE id=?', (case_id,)).fetchone()
    if not row:
        return None
    connection, raw_scope = row
    scope = json.loads(raw_scope)
    active_connection = service.live.config().get('connection_id')
    fields = plan['payload']['fields']
    if (scope.get('platform') != 'ozon' or scope.get('market') != 'RU' or not active_connection
            or connection and active_connection != connection):
        return None
    candidate = is_new_candidate(scope)
    if candidate:
        identity = service.product_identity.for_case(case_id)
        sku = fields['sku']
        if not sku or sku.upper().startswith('CANDIDATE:') or (identity and identity['status'] != 'withdrawn'):
            return None
        product_id = None
    else:
        sku = scope.get('sku')
        product_id = str(scope.get('product_id') or '')
        if not connection or not sku or sku != fields['sku'] or not product_id:
            return None
    source_case, review_id, mapping = _review_source(service, case_id, connection, sku, product_id)
    if not review_id:
        return None
    try:
        decision = service.product_evidence.decision_export(source_case, review_id)
        sheet = json.loads(decision['content'])
    except ValueError:
        # Missing or damaged evidence must not hide an existing local application.
        return None
    source = sheet['case']
    if (sheet['basis_status'] != 'frozen' or source['platform'] != 'ozon' or source['market'] != 'RU'
            or source['synthetic'] != plan['synthetic']):
        return None
    reviewed_scope = source['scope']
    if mapping:
        bound_mapping = source['identity_mapping'] or {}
        keys = ('id', 'revision', 'status', 'target_case_id', 'target_store_ref', 'target_sku', 'target_product_id')
        if any(bound_mapping.get(key) != mapping[key] for key in keys):
            return None
    elif candidate:
        if source['id'] != case_id or source['store_ref'] != (connection or None) or not is_new_candidate(reviewed_scope):
            return None
    elif (source['store_ref'] != connection or reviewed_scope.get('sku') != sku
          or str(reviewed_scope.get('product_id') or '') != product_id):
        return None
    quote = sheet.get('selected_quote') or {}
    cost = sheet['cost']
    planned = sheet['trial_cost'].get('planned_price_check') or {}
    evidence = {
        'schema': 'commerce-listing-trial-handoff-v1',
        'target': target,
        'target_sku': sku,
        'target_product_id': product_id,
        'mapping': {'id': mapping['id'], 'revision': mapping['revision']} if mapping else None,
        'review': {'case_id': source_case, **{key: sheet['review'][key] for key in ('id', 'sha256', 'at', 'decision')}},
        'review_current': sheet['review_current'],
        'workspace_source_sha256': sheet['workspace_source_sha256'],
        'quote': {key: quote.get(key) for key in ('quote_id', 'revision', 'sha256')} if quote else None,
        'limits': {**{key: sheet['proposal'][key] for key in ('currency', 'trial_quantity', 'trial_budget', 'max_loss')},
                   'planned_price': planned.get('price')},
        'cost': {key: cost.get(key) for key in ('currency', 'total_cost', 'contribution')},
        'offer': {key: fields[key] for key in ('price', 'currency', 'quantity')},
        'issues': _issues(sheet, fields),
        'external_execution_allowed': False,
    }
    if candidate:
        evidence.update(target_kind='new_candidate', target_connection_sha256=digest(active_connection))
    evidence['sha256'] = digest(canonical(evidence))
    return evidence, decision
