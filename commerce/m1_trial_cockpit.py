"""Deterministic read-only M1 First-SKU Trial Launch Readiness Cockpit.

Aggregates 7 ordered M1 trial readiness stages for a candidate SKU from existing
Commerce ledgers (product evidence, written supplier quotes & measured packaging,
unit economics & market compliance preflight, owner sign-off, single-SKU Ozon
listing submission, anti-auto-action price-floor guard, and 2026 Ozon accrual /
settlement reconciliation) without executing any writes or external calls.

Invariants:
- Strictly read-only: zero SQLite writes, zero external network calls,
  ``external_execution_allowed=False``, ``auto_executed=False``.
- Fail-closed: missing, stale, partial, or unverified subsystem state yields
  ``HOLD`` / ``NOT_STARTED`` / ``BLOCKED`` — never fabricated ``READY``.
- Clearly distinguishes ``live`` (non-synthetic) vs ``synthetic``/demo records:
  real (non-synthetic) candidates never accept synthetic settlement batches as
  live M1 verification.
- Never leaks credentials, tokens, or host filesystem paths.
"""
from __future__ import annotations

import copy
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from typing import Any, Callable, Mapping

import market_profiles

SCHEMA = 'commerce-m1-trial-cockpit-v1'
TOTAL_STAGES = 7

STAGE_STATUSES = frozenset({'READY', 'HOLD', 'BLOCKED', 'NOT_STARTED'})
OVERALL_STATUSES = frozenset({'READY_FOR_M1', 'IN_PROGRESS', 'BLOCKED', 'NO_CANDIDATE'})

STAGE_DEFS: tuple[tuple[str, int, str, str], ...] = (
    ('evidence_and_competitors', 1, '选品证据与独立竞品', 'workspace'),
    ('quote_and_packaging', 2, '书面报价与包装实测', 'workspace'),
    ('economics_and_compliance', 3, '单位经济与合规预检', 'operations'),
    ('owner_signoff', 4, '经营负责人逐项签收', 'listing'),
    ('listing_submission', 5, '单品上架提交与回读', 'listing'),
    ('price_floor_guard', 6, '防自动促底价锁护栏', 'live'),
    ('accrual_reconciliation', 7, '2026 应计与实收对账', 'finance'),
)

READ_ONLY = frozenset({'commerce_m1_trial_cockpit_get'})

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_m1_trial_cockpit_get',
        'description': (
            '只读聚合单个候选商品的 M1 首单试销 7 阶段就绪驾驶舱（证据竞品、报价包装、'
            '单位经济与合规、负责人签收、单品上架、防自动促底价锁、2026 应计实收对账）；'
            '仅只读诊断，不写库、不执行任何外部操作。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'case_id': {'type': 'string', 'maxLength': 160},
                'market_id': {'type': 'string', 'enum': list(market_profiles.MARKET_IDS)},
                'fulfillment_mode': {'type': 'string', 'maxLength': 40},
                'category': {'type': 'string', 'maxLength': 64},
                'declared_certs': {'type': 'array', 'items': {'type': 'string'}},
                'entity_type': {'type': 'string', 'enum': sorted(market_profiles.ENTITY_TYPES)},
                'include_synthetic': {'type': 'boolean'},
            },
            'required': [],
            'additionalProperties': False,
        },
        'annotations': {
            'readOnlyHint': True,
            'destructiveHint': False,
            'openWorldHint': False,
        },
    },
)

MCP_ANNOTATIONS: dict[str, dict[str, bool]] = {
    spec['name']: dict(spec['annotations']) for spec in TOOL_SPECS
}

_ALLOWED_ARGS = frozenset(TOOL_SPECS[0]['inputSchema']['properties'].keys())
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_SHA_RE = re.compile(r'^[a-f0-9]{64}$')
_OZON_LIVE_STORE = 'ozon-live'


def definitions(schema=None, string=None):
    """Return service.TOOLS-compatible ``(name, description, inputSchema)`` rows."""
    _ = string
    rows = []
    for spec in TOOL_SPECS:
        if schema is None:
            input_schema = copy.deepcopy(spec['inputSchema'])
        else:
            raw = spec['inputSchema']
            input_schema = schema(copy.deepcopy(raw['properties']), list(raw['required']))
        rows.append((spec['name'], spec['description'], input_schema))
    return rows


def _clean_text(value: Any, field: str, limit: int = 160) -> str:
    if type(value) is not str or len(value) > limit or _CONTROL_RE.search(value):
        raise ValueError(f'm1_cockpit_invalid_{field}')
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f'm1_cockpit_invalid_{field}')
    return cleaned


def _opt_dec(value: Any) -> Decimal | None:
    if type(value) is bool or value is None or value == '':
        return None
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite():
        return None
    return dec


def _safe_sha(value: Any) -> str | None:
    if type(value) is str and _SHA_RE.fullmatch(value.strip()):
        return value.strip()
    return None


def _stage_row(
    stage_id: str,
    order: int,
    title: str,
    status: str,
    detail: str,
    blockers: list[str],
    nav_tab: str,
    evidence_sha256: str | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if status not in STAGE_STATUSES:
        raise ValueError(f'm1_cockpit_invalid_stage_status:{status}')
    row: dict[str, Any] = {
        'id': stage_id,
        'order': order,
        'title': title,
        'status': status,
        'detail': detail,
        'blockers': list(dict.fromkeys(blockers)),
        'nav_tab': nav_tab,
        'evidence_sha256': _safe_sha(evidence_sha256),
    }
    if meta:
        row['meta'] = meta
    return row


def _default_list_cases(service: Any) -> list[dict[str, Any]]:
    pw = getattr(service, 'product_workspace', None)
    if pw is None:
        return []
    result = pw.listing(include_store_ref=True)
    items = result.get('items') if isinstance(result, dict) else []
    out = []
    for item in items or []:
        if not isinstance(item, dict) or not item.get('id'):
            continue
        out.append({
            'case_id': str(item['id']),
            'name': str(item.get('name') or item['id']),
            'platform': str(item.get('platform') or ''),
            'market': str(item.get('market') or ''),
            'store_ref': str(item.get('store_ref') or ''),
            'candidate': bool(item.get('candidate')),
            'synthetic': bool(item.get('synthetic')),
        })
    return out


def _default_get_evidence(service: Any, case_id: str) -> dict[str, Any] | None:
    pe = getattr(service, 'product_evidence', None)
    if pe is None:
        return None
    try:
        return pe.get(case_id)
    except ValueError:
        return None


def _default_get_owner_review(
    service: Any,
    case_id: str,
    platform: str,
    store_ref: str,
    market: str,
) -> dict[str, Any] | None:
    owner_reviews = getattr(service, 'owner_reviews', None)
    if owner_reviews is None or not (platform and store_ref and market):
        return None
    try:
        return owner_reviews.get(case_id=case_id, platform=platform, store_ref=store_ref, market=market)
    except ValueError as exc:
        return {'status': 'unavailable', 'current': False, 'error': str(exc)}


def _default_get_listing_submission(
    service: Any,
    case_id: str,
    platform: str,
    store_ref: str,
    market: str,
) -> dict[str, Any]:
    core = getattr(service, 'core', None)
    releases = getattr(service, 'listing_releases', None)
    submissions = getattr(service, 'listing_submissions', None)
    listings = getattr(service, 'listings', None)

    saved_type_id = None
    saved_sku = ''
    saved_revision = 0
    if listings is not None and platform and store_ref and market:
        try:
            plan = listings.get(case_id=case_id, platform=platform, store_ref=store_ref, market=market)
            saved_revision = int(plan.get('revision') or 0)
            payload = plan.get('payload') if isinstance(plan.get('payload'), dict) else {}
            ozon_block = payload.get('ozon') if isinstance(payload.get('ozon'), dict) else {}
            if isinstance(ozon_block.get('type_id'), int) and ozon_block['type_id'] > 0:
                saved_type_id = ozon_block['type_id']
            fields = payload.get('fields') if isinstance(payload.get('fields'), dict) else {}
            saved_sku = str(fields.get('sku') or '').strip()
        except ValueError:
            pass

    if core is None or releases is None or submissions is None:
        return {
            'has_request': False,
            'has_plan': False,
            'type_id': saved_type_id,
            'sku': saved_sku,
            'saved_revision': saved_revision,
        }

    request_row = None
    if platform and store_ref and market:
        target = {'case_id': case_id, 'platform': platform, 'store_ref': store_ref, 'market': market}
        kind = releases.kind(target)
        with core.db() as db:
            row = db.execute(
                'SELECT id, sha FROM org_artifacts WHERE case_id=? AND kind=? ORDER BY created DESC, id DESC LIMIT 1',
                (case_id, kind),
            ).fetchone()
        if row:
            request_row = {'id': row[0], 'sha256': row[1]}

    if request_row is None:
        return {
            'has_request': False,
            'has_plan': False,
            'type_id': saved_type_id,
            'sku': saved_sku,
            'saved_revision': saved_revision,
        }

    req_id = request_row['id']
    req_sha = request_row['sha256']
    req_type_id = saved_type_id
    req_sku = saved_sku
    try:
        req = releases.request(req_id)
        frozen_payload = (req.get('data') or {}).get('frozen', {}).get('payload') or {}
        ozon_block = frozen_payload.get('ozon') if isinstance(frozen_payload.get('ozon'), dict) else {}
        if isinstance(ozon_block.get('type_id'), int) and ozon_block['type_id'] > 0:
            req_type_id = ozon_block['type_id']
        fields = frozen_payload.get('fields') if isinstance(frozen_payload.get('fields'), dict) else {}
        if fields.get('sku'):
            req_sku = str(fields['sku']).strip()
    except ValueError:
        pass

    summary = None
    integrity_error = None
    try:
        summary = submissions.summary(req_id)
    except ValueError as exc:
        integrity_error = str(exc)

    if summary is None:
        return {
            'has_request': True,
            'request_id': req_id,
            'request_sha256': req_sha,
            'has_plan': False,
            'type_id': req_type_id,
            'sku': req_sku,
            'saved_revision': saved_revision,
            'integrity_error': integrity_error,
        }

    state = summary.get('state') if isinstance(summary.get('state'), dict) else {}
    body_items = ((summary.get('body') or {}).get('items') or [])
    if body_items and isinstance(body_items[0], dict):
        body_type_id = body_items[0].get('type_id')
        if isinstance(body_type_id, int) and body_type_id > 0:
            req_type_id = body_type_id
        if body_items[0].get('offer_id'):
            req_sku = str(body_items[0]['offer_id']).strip()

    return {
        'has_request': True,
        'request_id': req_id,
        'request_sha256': req_sha,
        'has_plan': True,
        'plan_id': summary.get('plan_id'),
        'plan_sha256': summary.get('plan_sha256'),
        'event_sha256': summary.get('event_sha256'),
        'status': str(state.get('status') or 'draft'),
        'error': state.get('error'),
        'task_id': state.get('task_id'),
        'dispatch_started': bool(state.get('dispatch_started')),
        'type_id': req_type_id,
        'sku': req_sku,
        'saved_revision': saved_revision,
        'integrity_error': integrity_error,
    }


def _default_get_price_guards(
    service: Any,
    sku_candidates: list[str],
) -> list[dict[str, Any]]:
    core = getattr(service, 'core', None)
    if core is None or not sku_candidates:
        return []
    conn_id = ''
    live = getattr(service, 'live', None)
    if live is not None:
        try:
            cfg = live.config()
            conn_id = str(cfg.get('connection_id') or '').strip()
        except Exception:
            conn_id = ''
    if not conn_id:
        return []
    with core.db() as db:
        table_exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ozon_price_guards'"
        ).fetchone()
        if not table_exists:
            return []
        placeholders = ','.join('?' for _ in sku_candidates)
        rows = db.execute(
            f'SELECT id, offer_id, status, request_sha256, document, updated_at '
            f'FROM ozon_price_guards WHERE connection=? AND offer_id IN ({placeholders}) '
            f'ORDER BY updated_at DESC, rowid DESC LIMIT 20',
            (conn_id, *sku_candidates),
        ).fetchall()
    out = []
    for gid, offer_id, status, req_sha, raw_doc, updated_at in rows:
        try:
            doc = json.loads(raw_doc) if isinstance(raw_doc, str) else {}
        except json.JSONDecodeError:
            doc = {}
        prices = ((doc.get('body') or {}).get('prices') or [])
        item = prices[0] if prices and isinstance(prices[0], dict) else {}
        out.append({
            'id': gid,
            'offer_id': offer_id,
            'status': status,
            'request_sha256': req_sha,
            'response_sha256': doc.get('response_sha256'),
            'auto_action_enabled': str(item.get('auto_action_enabled') or 'UNKNOWN').upper(),
            'min_price_for_auto_actions_enabled': item.get('min_price_for_auto_actions_enabled'),
            'price': item.get('price'),
            'min_price': item.get('min_price'),
            'currency_code': item.get('currency_code'),
            'error': doc.get('error'),
            'updated_at': updated_at,
        })
    return out


def _default_get_accrual_and_settlement(
    service: Any,
    platform: str,
    store_ref: str,
    market: str,
    case_synthetic: bool,
) -> dict[str, Any]:
    core = getattr(service, 'core', None)
    sr = getattr(service, 'settlement_reconciliation', None)
    accrual_snapshot = None
    accrual_integrity_error = None
    if core is not None and platform == 'ozon':
        conn_id = ''
        live = getattr(service, 'live', None)
        if live is not None:
            try:
                cfg = live.config()
                conn_id = str(cfg.get('connection_id') or '').strip()
            except Exception:
                conn_id = ''
        if conn_id:
            with core.db() as db:
                table_exists = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='live_snapshots'"
                ).fetchone()
                if table_exists:
                    row = db.execute(
                        "SELECT id, payload, sha, observed FROM live_snapshots "
                        "WHERE connection=? AND kind='finance_accruals' "
                        "ORDER BY observed DESC, rowid DESC LIMIT 1",
                        (conn_id,),
                    ).fetchone()
                    if row:
                        raw_payload = row[1] if isinstance(row[1], str) else ''
                        if hashlib.sha256(raw_payload.encode('utf-8')).hexdigest() != row[2]:
                            accrual_integrity_error = 'accrual_snapshot_integrity_failed'
                        else:
                            try:
                                doc = json.loads(raw_payload)
                            except json.JSONDecodeError:
                                accrual_integrity_error = 'accrual_snapshot_integrity_failed'
                                doc = {}
                            if accrual_integrity_error is None:
                                accrual_snapshot = {
                                    'snapshot_id': row[0],
                                    'snapshot_sha256': row[2],
                                    'observed_at': row[3],
                                    'accrual_count': int(doc.get('accrual_count') or 0),
                                    'settlement_line_count': len(doc.get('settlement_lines') or []),
                                    'date_from': doc.get('date_from'),
                                    'date_to': doc.get('date_to'),
                                }

    def _find_reconciled(synthetic_flag: bool) -> dict[str, Any] | None:
        if sr is None:
            return None
        try:
            listed = sr.listing(synthetic=synthetic_flag)
        except ValueError:
            return None
        items = listed.get('items') if isinstance(listed, dict) else []
        for batch in items or []:
            scope = batch.get('scope') or {}
            if batch.get('status') not in ('confirmed', 'partial'):
                continue
            if platform and scope.get('platform') != platform:
                continue
            if market and scope.get('market') != market:
                continue
            allowed_stores = {store_ref}
            if platform == 'ozon':
                allowed_stores.add(_OZON_LIVE_STORE)
            if store_ref and scope.get('store_ref') not in allowed_stores:
                continue
            try:
                rec = sr.reconcile(batch['id'])
            except ValueError:
                continue
            return {
                'batch_id': batch['id'],
                'batch_sha256': batch.get('sha256'),
                'synthetic': synthetic_flag,
                'status': rec.get('status'),
                'blockers': list(rec.get('blockers') or []),
                'summary_by_currency': list(rec.get('summary_by_currency') or []),
                'basis_sha256': rec.get('basis_sha256'),
                'payout_evidence_count': int(rec.get('payout_evidence_count') or 0),
            }
        return None

    live_reconciliation = _find_reconciled(False)
    synthetic_reconciliation = _find_reconciled(True) if (case_synthetic or live_reconciliation is None) else None
    return {
        'accrual_snapshot': accrual_snapshot,
        'accrual_integrity_error': accrual_integrity_error,
        'live_reconciliation': live_reconciliation,
        'synthetic_reconciliation': synthetic_reconciliation,
    }


def _default_evaluate_compliance_gate(
    service: Any,
    sku: str,
    market_id: str,
    *,
    category: str,
    fulfillment_mode: str,
    entity_type: str | None,
) -> dict[str, Any]:
    """Read-only ComplianceVault gate check; fails closed when vault is missing or unreadable."""
    vault = getattr(service, 'compliance_vault', None)
    eval_fn = getattr(vault, 'evaluate_gate', None) if vault is not None else None
    if not callable(eval_fn):
        return {'available': False, 'error': 'compliance_vault_unavailable'}
    try:
        result = eval_fn(
            sku,
            market_id,
            category=category,
            fulfillment_mode=fulfillment_mode,
            entity_type=entity_type,
        )
    except Exception:
        return {'available': False, 'error': 'compliance_vault_unavailable'}
    if not isinstance(result, dict) or result.get('status') not in ('PASS', 'BLOCKED'):
        return {'available': False, 'error': 'compliance_vault_unavailable'}
    return {**result, 'available': True}


def _collect_skus(
    service: Any,
    case_id: str,
    dossier: dict[str, Any] | None,
    submission: dict[str, Any] | None,
) -> list[str]:
    skus: list[str] = []
    if submission and submission.get('sku'):
        skus.append(str(submission['sku']).strip())
    ident_reg = getattr(service, 'product_identity', None)
    if ident_reg is not None:
        try:
            mapping = ident_reg.for_case(case_id)
            if isinstance(mapping, dict) and mapping.get('target_sku'):
                skus.append(str(mapping['target_sku']).strip())
        except Exception:
            pass
    if dossier:
        case = dossier.get('case') or {}
        scope = case.get('scope') or {}
        for key in ('sku', 'offer_id'):
            val = str(scope.get(key) or '').strip()
            if val:
                skus.append(val)
    return list(dict.fromkeys(s for s in skus if s))


def _evaluate_stage_1(dossier: dict[str, Any] | None) -> dict[str, Any]:
    sid, order, title, nav_tab = STAGE_DEFS[0]
    if not dossier:
        return _stage_row(sid, order, title, 'NOT_STARTED', '尚未建立商品证据档案。',
                          ['evidence_dossier_missing'], nav_tab)

    sources = [s for s in (dossier.get('sources') or []) if isinstance(s, dict) and not s.get('archived')]
    readiness = dossier.get('readiness') if isinstance(dossier.get('readiness'), dict) else {}
    comp_count = int(readiness.get('competitor_merchant_count') or 0)
    dossier_sha = dossier.get('dossier_sha256')

    if not sources:
        return _stage_row(sid, order, title, 'NOT_STARTED',
                          '尚未录入来源证据与竞品原图。',
                          ['no_evidence_sources', 'need_at_least_two_verified_competitors'],
                          nav_tab, dossier_sha, {'source_count': 0, 'competitor_merchant_count': 0})

    orig_image_merchants: set[str] = set()
    for src in sources:
        if src.get('kind') == 'competitor' and src.get('review_state') == 'checked' and src.get('fresh') and src.get('recent'):
            imgs = src.get('images') or []
            merchant = ' '.join(str(src.get('merchant') or '').split()).casefold()
            if merchant and any(isinstance(img, dict) and img.get('role') == 'original' and img.get('media_id') for img in imgs):
                orig_image_merchants.add(merchant)
    orig_image_competitors = len(orig_image_merchants)

    blockers: list[str] = []
    if comp_count < 2:
        blockers.append('need_at_least_two_verified_competitors')
    if orig_image_competitors < 2:
        blockers.append('competitor_original_images_incomplete')
    gaps = readiness.get('gaps') or []
    if any('真实需求数据' in str(g) for g in gaps):
        blockers.append('verified_demand_evidence_missing')

    if not blockers:
        return _stage_row(
            sid, order, title, 'READY',
            f'已核对 {comp_count} 家独立竞品价格、原图及需求窗口证据。',
            [], nav_tab, dossier_sha,
            {'source_count': len(sources), 'competitor_merchant_count': comp_count,
             'competitor_with_original_images': orig_image_competitors},
        )
    return _stage_row(
        sid, order, title, 'HOLD',
        f'当前有效独立竞品 {comp_count}/2 家（含原图 {orig_image_competitors}/2），尚需补齐证据。',
        blockers, nav_tab, dossier_sha,
        {'source_count': len(sources), 'competitor_merchant_count': comp_count,
         'competitor_with_original_images': orig_image_competitors},
    )


def _evaluate_stage_2(dossier: dict[str, Any] | None) -> dict[str, Any]:
    sid, order, title, nav_tab = STAGE_DEFS[1]
    if not dossier:
        return _stage_row(sid, order, title, 'NOT_STARTED', '尚未录入供应商书面报价与包装实测。',
                          ['quote_missing', 'packaging_measurement_missing'], nav_tab)

    quotes = dossier.get('quotes') or []
    trial_cost = dossier.get('trial_cost') if isinstance(dossier.get('trial_cost'), dict) else {}
    shipping_sample = trial_cost.get('shipping_sample') if isinstance(trial_cost.get('shipping_sample'), dict) else {}
    sample_status = str(shipping_sample.get('status') or 'shipping_evidence_pending')
    selected_quote_sha = trial_cost.get('quote_sha256')
    quote_row = next((r for r in (trial_cost.get('rows') or []) if r.get('topic') == 'quote'), None)
    quote_ready = bool(quote_row and quote_row.get('ready') and selected_quote_sha)

    if not quotes and not selected_quote_sha:
        return _stage_row(sid, order, title, 'NOT_STARTED', '尚未保存正式书面供应商报价。',
                          ['quote_missing', 'packaging_measurement_missing'], nav_tab)

    if sample_status == 'pack_count_mismatch':
        return _stage_row(
            sid, order, title, 'BLOCKED',
            '供货包装实测件数与所选报价声明整包数不一致，禁止继续试销。',
            ['packaging_pack_count_mismatch'], nav_tab, selected_quote_sha,
            {'quote_count': len(quotes), 'quote_ready': quote_ready, 'shipping_sample_status': sample_status},
        )

    blockers: list[str] = []
    if not quote_ready:
        blockers.append('active_written_quote_not_selected_or_expired')
    if sample_status != 'checked':
        blockers.append('measured_packaging_dimensions_weight_missing')

    if not blockers:
        return _stage_row(
            sid, order, title, 'READY',
            '已选用有效书面报价，且包装尺寸、毛重与整包数已实测核对一致。',
            [], nav_tab, selected_quote_sha,
            {'quote_count': len(quotes), 'quote_ready': True, 'shipping_sample_status': sample_status,
             'purchase_unit_price': trial_cost.get('purchase_unit_price')},
        )
    return _stage_row(
        sid, order, title, 'HOLD',
        '报价选用或包装实测尚有缺项，补齐后可进入成本与合规核对。',
        blockers, nav_tab, selected_quote_sha,
        {'quote_count': len(quotes), 'quote_ready': quote_ready, 'shipping_sample_status': sample_status},
    )


def _evaluate_stage_3(
    dossier: dict[str, Any] | None,
    *,
    market_id: str,
    category: str,
    fulfillment_mode: str,
    entity_type: str | None,
    primary_sku: str | None,
    vault_gate: dict[str, Any] | None,
    case_platform: str | None = None,
    case_market: str | None = None,
) -> tuple[dict[str, Any], Decimal | None, str | None]:
    sid, order, title, _default_tab = STAGE_DEFS[2]
    nav_tab = 'operations' if market_id == 'ozon_ru' else 'platforms'
    profile = market_profiles.MARKETS[market_id]

    baseline = market_profiles.compliance_preflight(
        market_id,
        category,
        fulfillment_mode,
        declared_certs=[],
        entity_type=entity_type,
    )
    baseline_status = baseline['status']

    # Evaluate authoritative Compliance Vault gate (fail-closed on unavailable / missing SKU / BLOCKED / expiring_soon)
    vault_hard_blockers: list[str] = []
    vault_hold_blockers: list[str] = []
    vault_status = 'UNAVAILABLE'
    preflight_status = baseline_status
    missing_certs: list[str] = list(baseline['missing_certifications'])
    active_certs: list[str] = []
    expired_certs: list[dict[str, Any]] = []
    revoked_certs: list[dict[str, Any]] = []
    not_yet_effective_certs: list[dict[str, Any]] = []
    expiring_soon: list[dict[str, Any]] = []
    expiring_reasons: list[str] = []
    vault_record_count = 0

    if isinstance(vault_gate, dict) and vault_gate.get('available') is False:
        vault_status = 'UNAVAILABLE'
        err_code = str(vault_gate.get('error') or 'compliance_vault_unavailable')
        vault_hard_blockers.append(err_code)
    elif primary_sku is None:
        vault_status = 'SKU_MISSING'
        if baseline_status == 'STOP':
            vault_hard_blockers.extend(baseline['blocking_reasons'] or ['compliance_preflight_stopped'])
        if dossier is not None:
            vault_hard_blockers.append('compliance_vault_sku_missing')
    elif not isinstance(vault_gate, dict) or vault_gate.get('status') not in ('PASS', 'BLOCKED'):
        vault_status = 'UNAVAILABLE'
        err_code = str((vault_gate or {}).get('error') or 'compliance_vault_unavailable')
        vault_hard_blockers.append(err_code)
    else:
        vault_status = str(vault_gate['status'])
        preflight_status = str(vault_gate.get('preflight_status') or baseline_status)
        missing_certs = list(vault_gate.get('missing_certs') or [])
        active_certs = list(vault_gate.get('active_certs') or [])
        expired_certs = list(vault_gate.get('expired_certs') or [])
        revoked_certs = list(vault_gate.get('revoked_certs') or [])
        not_yet_effective_certs = list(vault_gate.get('not_yet_effective_certs') or [])
        expiring_soon = list(vault_gate.get('expiring_soon') or [])
        expiring_reasons = list(vault_gate.get('expiring_reasons') or [])
        vault_record_count = int(vault_gate.get('vault_record_count') or 0)
        if expiring_soon and not expiring_reasons:
            for item in expiring_soon:
                ctype = str((item or {}).get('cert_type') or 'unknown')
                days = (item or {}).get('days_remaining')
                expiring_reasons.append(f'expiring_soon:{ctype}' if days is None else f'expiring_within_30d:{ctype}:{days}d')

        if vault_status == 'BLOCKED':
            reasons = list(vault_gate.get('blocking_reasons') or [])
            vault_hard_blockers.extend(reasons or ['compliance_vault_blocked'])
            if expiring_reasons:
                vault_hold_blockers.extend(expiring_reasons)
        elif preflight_status == 'STOP' or baseline_status == 'STOP':
            preflight_status = 'STOP'
            reasons = list(
                vault_gate.get('blocking_reasons')
                or baseline['blocking_reasons']
                or ['compliance_preflight_stopped']
            )
            vault_hard_blockers.extend(reasons)
            if expiring_reasons:
                vault_hold_blockers.extend(expiring_reasons)
        else:
            if missing_certs:
                vault_hard_blockers.extend(f'missing_cert:{c}' for c in missing_certs)
            # PASS in vault, but expiring_soon MUST HOLD (warning, not pass!)
            if expiring_reasons:
                vault_hold_blockers.extend(expiring_reasons)
            if preflight_status == 'HOLD':
                vault_hold_blockers.append('compliance_entity_or_review_pending')

    vault_meta = {
        'compliance_source': 'compliance_vault',
        'compliance_vault_status': vault_status,
        'compliance_sku': primary_sku,
        'compliance_status': preflight_status,
        'missing_certifications': missing_certs,
        'compliance_active_certs': active_certs,
        'compliance_expired_certs': expired_certs,
        'compliance_revoked_certs': revoked_certs,
        'compliance_not_yet_effective_certs': not_yet_effective_certs,
        'compliance_expiring_soon': expiring_soon,
        'compliance_expiring_reasons': expiring_reasons,
        'compliance_vault_record_count': vault_record_count,
    }

    if not dossier:
        if vault_hard_blockers:
            detail_msg = (
                '合规证照库不可用，已按失败关闭原则阻断合规预检。'
                if vault_status == 'UNAVAILABLE'
                else f'合规证照库门禁阻断（{vault_status}）：{", ".join(vault_hard_blockers)}。'
            )
            return (
                _stage_row(sid, order, title, 'BLOCKED', detail_msg,
                           vault_hard_blockers + vault_hold_blockers, nav_tab,
                           meta={'market_id': market_id, 'fulfillment_mode': fulfillment_mode, **vault_meta}),
                None, None,
            )
        return (
            _stage_row(sid, order, title, 'NOT_STARTED', '尚未完成单件单位经济测算与合规证照核验。',
                       ['economics_not_calculated', *(['compliance_vault_sku_missing'] if primary_sku is None else []), *vault_hold_blockers],
                       nav_tab, meta={'market_id': market_id, 'fulfillment_mode': fulfillment_mode, **vault_meta}),
            None, None,
        )

    economics = dossier.get('economics') if isinstance(dossier.get('economics'), dict) else {}
    trial_cost = dossier.get('trial_cost') if isinstance(dossier.get('trial_cost'), dict) else {}
    cost_handoff_current = bool(dossier.get('cost_handoff_current'))
    econ_status = str(economics.get('status') or 'HOLD')
    econ_stale = bool(economics.get('stale'))
    contribution = _opt_dec(economics.get('contribution'))
    floor_price = _opt_dec(trial_cost.get('minimum_price')) or _opt_dec(economics.get('break_even_price'))
    floor_currency = trial_cost.get('currency') or economics.get('currency')
    planned_check = trial_cost.get('planned_price_check') if isinstance(trial_cost.get('planned_price_check'), dict) else None
    planned_status = planned_check.get('status') if planned_check else None
    source_sha = dossier.get('source_sha256')

    hard_blockers: list[str] = []
    hold_blockers: list[str] = []

    if case_platform and case_platform != profile['platform']:
        hard_blockers.append(f'market_scope_mismatch:{case_platform}_vs_{profile["platform"]}')
    elif case_market and case_market not in profile['countries']:
        hard_blockers.append(f'market_scope_mismatch:{case_market}_vs_{market_id}')

    hard_blockers.extend(vault_hard_blockers)
    hold_blockers.extend(vault_hold_blockers)

    if econ_status != 'CALCULATED':
        hold_blockers.append('unit_economics_not_calculated')
    else:
        if econ_stale:
            hold_blockers.append('unit_economics_stale')
        if not cost_handoff_current:
            hold_blockers.append('cost_handoff_not_current')
        if contribution is None:
            hold_blockers.append('unit_economics_contribution_unknown')
        elif contribution <= Decimal('0'):
            hard_blockers.append('non_positive_net_contribution')

    if planned_status in ('below_floor', 'outside_fee_band', 'over_budget'):
        hard_blockers.append(f'planned_price_{planned_status}')
    elif trial_cost.get('status') == 'HOLD' and trial_cost.get('requires_original'):
        hold_blockers.append('trial_cost_basis_incomplete')

    meta = {
        'market_id': market_id,
        'fulfillment_mode': fulfillment_mode,
        'economics_status': econ_status,
        'economics_stale': econ_stale,
        'cost_handoff_current': cost_handoff_current,
        'net_contribution': None if contribution is None else format(contribution, 'f'),
        'currency': floor_currency,
        'minimum_price_floor': None if floor_price is None else format(floor_price, 'f'),
        **vault_meta,
    }

    if hard_blockers:
        if vault_status == 'UNAVAILABLE':
            blk_msg = '合规证照库不可用，已按失败关闭原则阻断放行。'
        elif vault_hard_blockers:
            blk_msg = '合规证照库门禁阻断（缺证、已过期、已吊销或禁售类目）或单位经济不达标。'
        else:
            blk_msg = '单件净贡献为负、售价低于底价或商品范围与目标市场不匹配。'
        return (
            _stage_row(sid, order, title, 'BLOCKED', blk_msg,
                       hard_blockers + hold_blockers, nav_tab, source_sha, meta),
            floor_price, floor_currency,
        )
    if econ_status != 'CALCULATED' and vault_record_count == 0 and not (dossier.get('cost_checkpoint') or {}).get('revision'):
        return (
            _stage_row(sid, order, title, 'NOT_STARTED',
                       '尚未提交单件成本测算与目标市场合规证照记录。',
                       hold_blockers, nav_tab, source_sha, meta),
            floor_price, floor_currency,
        )
    if hold_blockers:
        hold_msg = (
            '合规证照存在 30 天内即将到期预警，须续期核验后再放行。'
            if expiring_reasons and econ_status == 'CALCULATED' and cost_handoff_current and not econ_stale
            else '成本测算、试销依据或合规证照续期预警尚待处理。'
        )
        return (
            _stage_row(sid, order, title, 'HOLD', hold_msg,
                       hold_blockers, nav_tab, source_sha, meta),
            floor_price, floor_currency,
        )
    return (
        _stage_row(
            sid, order, title, 'READY',
            f'单件净贡献为正（{format(contribution, "f")} {floor_currency or ""}）且 {market_id} 合规证照库（SKU {primary_sku}）门禁 PASS。'.strip(),
            [], nav_tab, source_sha, meta,
        ),
        floor_price, floor_currency,
    )


def _evaluate_stage_4(owner_review: dict[str, Any] | None) -> dict[str, Any]:
    sid, order, title, nav_tab = STAGE_DEFS[3]
    if not owner_review:
        return _stage_row(sid, order, title, 'NOT_STARTED', '尚未发起经营负责人逐项签收。',
                          ['owner_signoff_missing'], nav_tab)

    status = str(owner_review.get('status') or 'pending')
    decision = str(owner_review.get('decision') or 'pending')
    current = bool(owner_review.get('current'))
    review_id = owner_review.get('review_id')
    sha = owner_review.get('review_sha256') or owner_review.get('binding_sha256')
    auto_checks = owner_review.get('automatic_checks') or []
    all_auto_ready = all(bool(c.get('ready')) for c in auto_checks) if auto_checks else True

    if decision == 'rejected' or status == 'rejected':
        return _stage_row(sid, order, title, 'BLOCKED', '经营负责人已退回当前商品上架核查包。',
                          ['owner_signoff_rejected'], nav_tab, sha,
                          {'decision': decision, 'review_status': status})

    if current and status == 'owner_confirmed' and all_auto_ready:
        return _stage_row(sid, order, title, 'READY',
                          '经营负责人已对当前版本与店铺范围完成逐项签收。',
                          [], nav_tab, sha,
                          {'decision': decision, 'review_status': status,
                           'reviewer': owner_review.get('reviewer', '')})

    if status == 'unavailable':
        return _stage_row(sid, order, title, 'HOLD',
                          '当前商品范围尚不满足负责人核查前提，请先保存店铺上架方案。',
                          [str(owner_review.get('error') or 'owner_signoff_unavailable')], nav_tab, sha,
                          {'review_status': status})

    if not review_id and decision == 'pending' and status == 'pending':
        return _stage_row(sid, order, title, 'NOT_STARTED', '尚未记录经营负责人签收结论。',
                          ['owner_signoff_missing'], nav_tab, sha,
                          {'decision': decision, 'review_status': status})

    blockers = []
    if status == 'stale':
        blockers.append('owner_signoff_stale_material_changed')
    elif status == 'withdrawn':
        blockers.append('owner_signoff_withdrawn')
    elif status == 'prerequisites_missing' or not all_auto_ready:
        blockers.append('owner_signoff_prerequisites_missing')
    else:
        blockers.append('owner_signoff_incomplete')
    return _stage_row(sid, order, title, 'HOLD',
                      f'负责人签收状态为 {status}，须基于当前版本重新确认。',
                      blockers, nav_tab, sha,
                      {'decision': decision, 'review_status': status})


def _evaluate_stage_5(submission: dict[str, Any] | None, *, platform: str) -> dict[str, Any]:
    sid, order, title, nav_tab = STAGE_DEFS[4]
    if not submission:
        return _stage_row(sid, order, title, 'NOT_STARTED', '尚未创建单品上架申请与提交计划。',
                          ['listing_submission_not_started'], nav_tab)

    if submission.get('integrity_error'):
        return _stage_row(sid, order, title, 'BLOCKED',
                          f'上架提交账本完整性校验失败（{submission["integrity_error"]}）。',
                          [str(submission['integrity_error'])], nav_tab,
                          submission.get('request_sha256'))

    has_request = bool(submission.get('has_request'))
    has_plan = bool(submission.get('has_plan'))
    type_id = submission.get('type_id')
    sub_status = str(submission.get('status') or '')
    sha = submission.get('event_sha256') or submission.get('plan_sha256') or submission.get('request_sha256')
    meta = {
        'has_request': has_request,
        'has_plan': has_plan,
        'submission_status': sub_status or None,
        'type_id': type_id,
        'sku': submission.get('sku') or None,
        'task_id': submission.get('task_id'),
    }

    if not has_request and not has_plan:
        blockers = ['listing_release_request_missing']
        if platform == 'ozon' and not (isinstance(type_id, int) and type_id > 0):
            blockers.append('ozon_type_id_missing')
        return _stage_row(sid, order, title, 'NOT_STARTED',
                          '尚未冻结本地发布申请与单品上架计划。',
                          blockers, nav_tab, sha, meta)

    if sub_status in ('unknown', 'submitting'):
        return _stage_row(
            sid, order, title, 'BLOCKED',
            '上次 Ozon 上架提交结果未知（unknown），禁止自动重发，须先在平台回读核对。',
            ['listing_submission_outcome_unknown'], nav_tab, sha, meta,
        )

    if sub_status in ('failed_rejected', 'import_rejected'):
        err = str(submission.get('error') or 'listing_submission_rejected')
        return _stage_row(
            sid, order, title, 'BLOCKED',
            f'单品上架提交被平台驳回（{sub_status}），须修复参数后另行审阅准备。',
            ['listing_submission_rejected', err], nav_tab, sha, meta,
        )

    blockers: list[str] = []
    if platform == 'ozon' and not (isinstance(type_id, int) and type_id > 0):
        blockers.append('ozon_type_id_missing')

    if not has_plan:
        blockers.append('listing_submit_plan_not_prepared')
        return _stage_row(sid, order, title, 'HOLD',
                          '已创建发布申请，尚未冻结单品提交计划与平台前值探针。',
                          blockers, nav_tab, sha, meta)

    if sub_status == 'owner_confirmed' and not blockers:
        return _stage_row(sid, order, title, 'READY',
                          '单品上架已完成平台回读与负责人核对确认（含有效 type_id）。',
                          [], nav_tab, sha, meta)

    if sub_status == 'imported_needs_review' and not blockers:
        return _stage_row(sid, order, title, 'READY',
                          '单品上架已提交并完成平台导入回读确认（含有效 type_id；最终在售状态以平台审核为准）。',
                          [], nav_tab, sha, meta)

    blockers.append(f'listing_submission_status:{sub_status or "pending"}')
    return _stage_row(sid, order, title, 'HOLD',
                      f'单品上架计划当前状态为 {sub_status or "draft"}，尚未完成最终回读确认。',
                      blockers, nav_tab, sha, meta)


def _evaluate_stage_6(
    guards: list[dict[str, Any]],
    *,
    platform: str,
    has_sku: bool,
    floor_price: Decimal | None,
    floor_currency: str | None,
) -> dict[str, Any]:
    sid, order, title, nav_tab = STAGE_DEFS[5]
    if platform != 'ozon':
        return _stage_row(
            sid, order, title, 'HOLD',
            f'防自动促底价锁（ozon_price_guards）仅适用于 Ozon；{platform or "当前平台"} 须按对应平台底价护栏核对。',
            ['price_floor_guard_platform_specific_review_required'], nav_tab,
            meta={'platform': platform, 'guard_count': len(guards)},
        )

    if not guards:
        return _stage_row(
            sid, order, title, 'HOLD' if has_sku else 'NOT_STARTED',
            '尚未在 ozon_price_guards 记录该 SKU 的防自动促底价锁，禁止放行以免被自动入促击穿底价。'
            if has_sku else '尚未生成绑定 SKU 的底价锁记录。',
            ['ozon_price_floor_guard_missing'], nav_tab,
            meta={'guard_count': 0, 'has_sku': has_sku},
        )

    latest = guards[0]
    g_status = str(latest.get('status') or '')
    auto_action = str(latest.get('auto_action_enabled') or 'UNKNOWN').upper()
    min_price = _opt_dec(latest.get('min_price'))
    price = _opt_dec(latest.get('price'))
    guard_currency = str(latest.get('currency_code') or '').upper() or None
    sha = latest.get('response_sha256') or latest.get('request_sha256')
    meta = {
        'guard_id': latest.get('id'),
        'offer_id': latest.get('offer_id'),
        'guard_status': g_status,
        'auto_action_enabled': auto_action,
        'price': None if price is None else format(price, 'f'),
        'min_price': None if min_price is None else format(min_price, 'f'),
        'currency_code': guard_currency,
    }

    if g_status in ('unknown', 'submitting'):
        return _stage_row(
            sid, order, title, 'BLOCKED',
            '防自动促底价锁写入结果未知（unknown），禁止自动重发，请先只读核对平台价格。',
            ['ozon_price_guard_outcome_unknown'], nav_tab, sha, meta,
        )

    if g_status in ('failed_rejected', 'failed_before_dispatch'):
        return _stage_row(
            sid, order, title, 'BLOCKED',
            f'防自动促底价锁写入未成功（{g_status}），SKU 仍面临自动入促击穿底价风险。',
            ['ozon_price_guard_failed', str(latest.get('error') or g_status)], nav_tab, sha, meta,
        )

    if g_status != 'accepted':
        return _stage_row(
            sid, order, title, 'HOLD',
            f'底价锁记录状态为 {g_status or "pending"}，尚未被平台受理。',
            ['ozon_price_guard_not_accepted'], nav_tab, sha, meta,
        )

    blockers: list[str] = []
    currency_mismatch = False
    if auto_action != 'DISABLED':
        blockers.append('ozon_auto_action_not_disabled')
    if latest.get('min_price_for_auto_actions_enabled') is False:
        blockers.append('ozon_min_price_auto_action_guard_disabled')
    if min_price is None or min_price <= Decimal('0'):
        blockers.append('ozon_min_price_missing_or_non_positive')
    if price is not None and min_price is not None and min_price > price:
        blockers.append('ozon_min_price_exceeds_price')
    if floor_price is not None and min_price is not None:
        if floor_currency and guard_currency and floor_currency != guard_currency:
            currency_mismatch = True
        elif min_price < floor_price:
            blockers.append('ozon_min_price_below_break_even_floor')

    if blockers:
        all_blockers = [*blockers, 'ozon_price_guard_currency_mismatch'] if currency_mismatch else blockers
        return _stage_row(
            sid, order, title, 'BLOCKED',
            '底价锁未满足 auto_action_enabled=DISABLED 或底价低于盈亏平衡底价。',
            all_blockers, nav_tab, sha, meta,
        )

    if currency_mismatch:
        return _stage_row(
            sid, order, title, 'HOLD',
            f'底价锁币种（{guard_currency}）与成本底价币种（{floor_currency}）不一致，请核对口径。',
            ['ozon_price_guard_currency_mismatch'], nav_tab, sha, meta,
        )

    return _stage_row(
        sid, order, title, 'READY',
        f'已锁定底价 {format(min_price, "f")} {guard_currency or ""} 且 auto_action_enabled=DISABLED。'.strip(),
        [], nav_tab, sha, meta,
    )


def _evaluate_stage_7(
    accrual_state: dict[str, Any] | None,
    *,
    platform: str,
    case_synthetic: bool,
) -> dict[str, Any]:
    sid, order, title, nav_tab = STAGE_DEFS[6]
    if not accrual_state:
        return _stage_row(sid, order, title, 'NOT_STARTED',
                          '尚未完成 2026 应计同步与结算净贡献对账。',
                          ['accrual_sync_missing', 'settlement_reconciliation_missing'], nav_tab,
                          meta={'reconciliation_mode': 'none', 'live_verified': False})

    if accrual_state.get('accrual_integrity_error'):
        return _stage_row(
            sid, order, title, 'BLOCKED',
            '2026 Ozon 应计快照完整性校验失败，请重新拉取只读应计快照。',
            [str(accrual_state['accrual_integrity_error'])], nav_tab,
            meta={'reconciliation_mode': 'none', 'live_verified': False},
        )

    snap = accrual_state.get('accrual_snapshot')
    live_rec = accrual_state.get('live_reconciliation')
    synth_rec = accrual_state.get('synthetic_reconciliation')

    has_accrual = bool(snap and (int(snap.get('accrual_count') or 0) > 0 or int(snap.get('settlement_line_count') or 0) > 0))
    accrual_sha = snap.get('snapshot_sha256') if isinstance(snap, dict) else None

    # Real (non-synthetic) cases NEVER accept synthetic batches as live proof
    if not case_synthetic:
        active_rec = live_rec
        rec_mode = 'live' if live_rec is not None else ('synthetic_only' if synth_rec is not None else 'none')
    else:
        active_rec = live_rec if live_rec is not None else synth_rec
        rec_mode = 'live' if live_rec is not None else ('synthetic' if synth_rec is not None else 'none')

    if not has_accrual and active_rec is None:
        if rec_mode == 'synthetic_only':
            return _stage_row(
                sid, order, title, 'HOLD',
                '当前仅存在合成/示例对账批次，尚无真实 live 应计同步与结算对账。',
                ['synthetic_reconciliation_only_no_live_proof'], nav_tab, accrual_sha,
                {'reconciliation_mode': 'synthetic_only', 'live_verified': False, 'has_accrual_sync': False},
            )
        return _stage_row(
            sid, order, title, 'NOT_STARTED',
            '尚未执行 Ozon 2026 应计同步或确认结算对账批次。',
            (['ozon_2026_accrual_sync_missing'] if platform == 'ozon' else []) + ['settlement_reconciliation_missing'],
            nav_tab, accrual_sha,
            {'reconciliation_mode': 'none', 'live_verified': False, 'has_accrual_sync': False},
        )

    blockers: list[str] = []
    if platform == 'ozon' and not has_accrual:
        blockers.append('ozon_2026_accrual_sync_missing')

    if active_rec is None:
        blockers.append('live_settlement_reconciliation_missing' if not case_synthetic else 'settlement_reconciliation_missing')
        return _stage_row(
            sid, order, title, 'HOLD',
            '已完成应计快照拉取，尚需完成已确认结算批次对账并核验真实净贡献。',
            blockers, nav_tab, accrual_sha,
            {'reconciliation_mode': rec_mode, 'live_verified': False, 'has_accrual_sync': has_accrual},
        )

    rec_status = str(active_rec.get('status') or 'HOLD')
    rec_sha = active_rec.get('basis_sha256') or active_rec.get('batch_sha256') or accrual_sha
    summaries = active_rec.get('summary_by_currency') or []
    contributions: list[Decimal] = []
    for row in summaries:
        if not isinstance(row, dict):
            continue
        val = _opt_dec(row.get('allocated_contribution'))
        if val is None:
            val = _opt_dec(row.get('net_contribution'))
        if val is None:
            val = _opt_dec(row.get('contribution'))
        if val is not None:
            contributions.append(val)

    meta = {
        'reconciliation_mode': rec_mode,
        'live_verified': rec_mode == 'live' and rec_status == 'RECONCILED',
        'has_accrual_sync': has_accrual,
        'batch_id': active_rec.get('batch_id'),
        'reconciliation_status': rec_status,
        'summary_by_currency': summaries,
    }

    if rec_status != 'RECONCILED':
        blockers.extend(active_rec.get('blockers') or ['settlement_reconciliation_hold'])
        return _stage_row(
            sid, order, title, 'HOLD',
            f'结算对账尚未完全闭环（{rec_status}，模式：{rec_mode}）。',
            blockers, nav_tab, rec_sha, meta,
        )

    if not contributions:
        blockers.append('reconciled_net_contribution_missing')
        return _stage_row(
            sid, order, title, 'HOLD',
            '结算对账未产出可核实的币种净贡献汇总。',
            blockers, nav_tab, rec_sha, meta,
        )

    if any(c <= Decimal('0') for c in contributions):
        return _stage_row(
            sid, order, title, 'BLOCKED',
            '已对账实收净贡献 <= 0，须立即暂停扩量并复盘费率与退货损益。',
            ['reconciled_net_contribution_non_positive', *blockers], nav_tab, rec_sha, meta,
        )

    if blockers:
        return _stage_row(
            sid, order, title, 'HOLD',
            '结算批次已对账为正净贡献，但尚未同步 2026 Ozon 应计快照。',
            blockers, nav_tab, rec_sha, meta,
        )

    mode_label = '真实 live' if rec_mode == 'live' else '合成示例（非外部实单）'
    ready_msg = (
        f'已完成 2026 应计同步与结算净贡献核验（{mode_label}，净贡献为正）。'
        if platform == 'ozon'
        else f'已完成 {platform} 结算批次实收净贡献核验（{mode_label}，净贡献为正）。'
    )
    return _stage_row(
        sid, order, title, 'READY',
        ready_msg,
        [], nav_tab, rec_sha, meta,
    )


def evaluate_m1_cockpit(
    service: Any = None,
    *,
    case_id: str | None = None,
    market_id: str = 'ozon_ru',
    fulfillment_mode: str | None = None,
    category: str = 'general',
    declared_certs: list[str] | None = None,
    entity_type: str | None = None,
    include_synthetic: bool = False,
    readers: Mapping[str, Callable[..., Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate deterministic 7-stage M1 first-SKU trial launch readiness (read-only)."""
    if type(include_synthetic) is not bool:
        raise ValueError('m1_cockpit_invalid_include_synthetic')
    profile = market_profiles._require_market(market_id)
    mid = profile['market_id']
    mode = fulfillment_mode if fulfillment_mode not in (None, '') else (
        'OGL' if mid == 'ozon_ru' else profile['fulfillment_modes'][0]
    )
    mode = _clean_text(mode, 'fulfillment_mode', 40)
    cat = _clean_text(category, 'category', 64).lower()

    # Validate fulfillment_mode, declared_certs, and entity_type upfront (even on NO_CANDIDATE).
    preflight_check = market_profiles.compliance_preflight(
        mid,
        cat,
        mode,
        declared_certs=declared_certs,
        entity_type=entity_type,
    )
    mode = preflight_check['fulfillment_mode']

    if case_id is not None:
        case_id = _clean_text(case_id, 'case_id', 160)

    r = dict(readers or {})
    list_cases_fn = r.get('list_cases') or (lambda: _default_list_cases(service))
    get_evidence_fn = r.get('get_evidence') or (lambda cid: _default_get_evidence(service, cid))
    get_owner_review_fn = r.get('get_owner_review') or (
        lambda cid, plat, sref, mkt: _default_get_owner_review(service, cid, plat, sref, mkt)
    )
    get_listing_submission_fn = r.get('get_listing_submission') or (
        lambda cid, plat, sref, mkt: _default_get_listing_submission(service, cid, plat, sref, mkt)
    )
    get_price_guards_fn = r.get('get_price_guards') or (lambda skus: _default_get_price_guards(service, skus))
    get_accrual_settlement_fn = r.get('get_accrual_and_settlement') or (
        lambda plat, sref, mkt, synth: _default_get_accrual_and_settlement(service, plat, sref, mkt, synth)
    )
    eval_compliance_gate_fn = r.get('evaluate_compliance_gate') or (
        lambda sku_val, market_val, *, category, fulfillment_mode, entity_type: _default_evaluate_compliance_gate(
            service,
            sku_val,
            market_val,
            category=category,
            fulfillment_mode=fulfillment_mode,
            entity_type=entity_type,
        )
    )

    candidates = list(list_cases_fn() or [])
    target_platform = profile['platform']
    target_countries = set(profile['countries'])

    selected: dict[str, Any] | None = None
    if case_id is not None:
        selected = next((c for c in candidates if c.get('case_id') == case_id), None)
        if selected is None:
            dossier_probe = get_evidence_fn(case_id)
            if dossier_probe is None:
                raise ValueError('m1_cockpit_case_not_found')
            scope = (dossier_probe.get('case') or {}).get('scope') or {}
            selected = {
                'case_id': case_id,
                'name': str(dossier_probe.get('name') or case_id),
                'platform': str(scope.get('platform') or target_platform),
                'market': str(scope.get('market') or profile['countries'][0]),
                'store_ref': str(scope.get('store_ref') or (_OZON_LIVE_STORE if target_platform == 'ozon' else '')),
                'candidate': scope.get('origin') == 'research_candidate_not_inventory',
                'synthetic': scope.get('synthetic') is True,
            }
            dossier = dossier_probe
        else:
            dossier = get_evidence_fn(selected['case_id'])
    else:
        real_candidates = [c for c in candidates if not c.get('synthetic')]
        matching_real = [
            c for c in real_candidates
            if c.get('platform') == target_platform and c.get('market') in target_countries
        ]
        if matching_real:
            selected = matching_real[0]
        elif real_candidates:
            selected = real_candidates[0]
        elif include_synthetic and candidates:
            matching_synth = [
                c for c in candidates
                if c.get('platform') == target_platform and c.get('market') in target_countries
            ]
            selected = matching_synth[0] if matching_synth else candidates[0]
        dossier = get_evidence_fn(selected['case_id']) if selected else None

    if selected is None:
        empty_stages = [
            _stage_row(
                sid, order, title, 'NOT_STARTED',
                '尚无真实候选商品；请先创建或导入候选商品工作项。',
                ['no_active_candidate_case'],
                ('operations' if mid == 'ozon_ru' else 'platforms') if sid == 'economics_and_compliance' else nav_tab,
            )
            for sid, order, title, nav_tab in STAGE_DEFS
        ]
        return {
            'schema': SCHEMA,
            'market_id': mid,
            'platform': target_platform,
            'region': profile['region'],
            'fulfillment_mode': mode,
            'category': cat,
            'case_id': None,
            'selected_case': None,
            'case_synthetic': None,
            'candidates': candidates,
            'overall_status': 'NO_CANDIDATE',
            'completed_stages': 0,
            'total_stages': TOTAL_STAGES,
            'stages': empty_stages,
            'next_action': {
                'stage_id': STAGE_DEFS[0][0],
                'title': STAGE_DEFS[0][2],
                'nav_tab': STAGE_DEFS[0][3],
                'reason': '先在商品工作区建立至少 1 个真实候选商品，再逐阶段推进 M1 试销就绪检查。',
            },
            'external_execution_allowed': False,
            'auto_executed': False,
        }

    sel_id = selected['case_id']
    sel_platform = str(selected.get('platform') or target_platform)
    sel_market = str(selected.get('market') or profile['countries'][0])
    sel_store_ref = str(selected.get('store_ref') or (_OZON_LIVE_STORE if sel_platform == 'ozon' else ''))
    case_synthetic = bool(selected.get('synthetic'))

    stage_1 = _evaluate_stage_1(dossier)
    stage_2 = _evaluate_stage_2(dossier)
    owner_review = get_owner_review_fn(sel_id, sel_platform, sel_store_ref, sel_market)
    stage_4 = _evaluate_stage_4(owner_review)
    submission = get_listing_submission_fn(sel_id, sel_platform, sel_store_ref, sel_market)
    stage_5 = _evaluate_stage_5(submission, platform=sel_platform)
    skus = _collect_skus(service, sel_id, dossier, submission)
    primary_sku = skus[0] if skus else None
    vault_wired = ('evaluate_compliance_gate' in r) or callable(
        getattr(getattr(service, 'compliance_vault', None), 'evaluate_gate', None)
    )
    if not vault_wired:
        vault_gate = {'available': False, 'error': 'compliance_vault_unavailable'}
    elif primary_sku is not None:
        try:
            vault_gate = eval_compliance_gate_fn(
                primary_sku,
                mid,
                category=cat,
                fulfillment_mode=mode,
                entity_type=entity_type,
            )
        except Exception:
            vault_gate = {'available': False, 'error': 'compliance_vault_unavailable'}
    else:
        vault_gate = None
    stage_3, floor_price, floor_currency = _evaluate_stage_3(
        dossier,
        market_id=mid,
        category=cat,
        fulfillment_mode=mode,
        entity_type=entity_type,
        primary_sku=primary_sku,
        vault_gate=vault_gate,
        case_platform=sel_platform,
        case_market=sel_market,
    )
    guards = list(get_price_guards_fn(skus) or [])
    stage_6 = _evaluate_stage_6(
        guards, platform=sel_platform, has_sku=bool(skus),
        floor_price=floor_price, floor_currency=floor_currency,
    )
    accrual_state = get_accrual_settlement_fn(sel_platform, sel_store_ref, sel_market, case_synthetic)
    stage_7 = _evaluate_stage_7(accrual_state, platform=sel_platform, case_synthetic=case_synthetic)

    stages = [stage_1, stage_2, stage_3, stage_4, stage_5, stage_6, stage_7]
    completed = sum(1 for s in stages if s['status'] == 'READY')
    blocked_stage = next((s for s in stages if s['status'] == 'BLOCKED'), None)
    first_incomplete = next((s for s in stages if s['status'] != 'READY'), None)

    if blocked_stage is not None:
        overall_status = 'BLOCKED'
        focus_stage = blocked_stage
    elif completed == TOTAL_STAGES:
        overall_status = 'READY_FOR_M1'
        focus_stage = None
    else:
        overall_status = 'IN_PROGRESS'
        focus_stage = first_incomplete

    next_action = None if focus_stage is None else {
        'stage_id': focus_stage['id'],
        'title': focus_stage['title'],
        'nav_tab': focus_stage['nav_tab'],
        'reason': focus_stage['detail'],
    }

    return {
        'schema': SCHEMA,
        'market_id': mid,
        'platform': sel_platform,
        'region': profile['region'],
        'fulfillment_mode': mode,
        'category': cat,
        'case_id': sel_id,
        'selected_case': {
            'case_id': sel_id,
            'name': selected.get('name', sel_id),
            'platform': sel_platform,
            'market': sel_market,
            'store_ref': sel_store_ref,
            'synthetic': case_synthetic,
        },
        'case_synthetic': case_synthetic,
        'candidates': candidates,
        'overall_status': overall_status,
        'completed_stages': completed,
        'total_stages': TOTAL_STAGES,
        'stages': stages,
        'next_action': next_action,
        'external_execution_allowed': False,
        'auto_executed': False,
    }


def invoke(service: Any, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """Dispatch Wave 2 MCP/service read-only calls for the M1 trial cockpit."""
    if name != 'commerce_m1_trial_cockpit_get':
        raise ValueError('unknown_m1_cockpit_tool')
    payload = {} if args is None else args
    if type(payload) is not dict or set(payload) - _ALLOWED_ARGS:
        raise ValueError('invalid_arguments')
    return evaluate_m1_cockpit(
        service,
        case_id=payload.get('case_id'),
        market_id=payload.get('market_id', 'ozon_ru'),
        fulfillment_mode=payload.get('fulfillment_mode'),
        category=payload.get('category', 'general'),
        declared_certs=payload.get('declared_certs'),
        entity_type=payload.get('entity_type'),
        include_synthetic=payload.get('include_synthetic', False),
    )


class M1TrialCockpit:
    """Service-bound read-only adapter for ``commerce_m1_trial_cockpit_get``."""

    def __init__(self, service: Any):
        self.service = service

    def get(self, **kwargs: Any) -> dict[str, Any]:
        return evaluate_m1_cockpit(self.service, **kwargs)

    def invoke(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        return invoke(self.service, name, args)
