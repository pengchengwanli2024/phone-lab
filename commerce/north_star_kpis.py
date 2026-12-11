"""Read-only North-Star KPIs (§5.1) and M1/M2/M3 Go/No-Go Scorecard (§5.2).

Computes all 8 North-Star KPIs strictly from existing Commerce SQLite ledgers
without writing any rows or performing external network calls, then evaluates
the M1/M2/M3 release gate matrix with deterministic one-vote veto rules.

Invariants:
- Strictly read-only: zero SQLite writes, zero external network calls,
  ``read_only=True``, ``external_execution_allowed=False``, ``auto_executed=False``.
- Fail-closed: missing or incomplete inputs yield ``unmeasured`` / ``UNMEASURED``
  (with explicit ``unmeasured_reason``) — never fabricated zeros, never fabricated
  dates, never silent currency conversion (``currency_conversion=False``).
- Exact ``Decimal`` arithmetic for all money, rate, ratio, and percentile values.
- Strict mode isolation: ``mode='live'`` never mixes ``synthetic=True`` / ``demo``
  records into live business metrics or release gates.
- Never leaks credentials, tokens, or host filesystem paths.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import re
from typing import Any, Callable, Mapping

import mcp_disclosure

SCHEMA = 'commerce-north-star-scorecard-v1'
KPI_TOTAL = 8
VALID_MODES = frozenset({'live', 'synthetic'})
KPI_STATUSES = frozenset({'measured', 'unmeasured', 'breached'})
GATE_STATUSES = frozenset({'GO', 'NO_GO', 'UNMEASURED'})
CHECK_STATUSES = frozenset({'PASS', 'FAIL', 'UNMEASURED'})

MCP_COMPACT_BUDGET_BYTES = 70 * 1024  # 70 KiB (§5.2 M1 threshold)
M1_ACCEPTANCE_TARGET = 20
M1_ACCEPTANCE_TOTAL = 24
M2_ACCEPTANCE_TARGET = 32
M2_MIN_ORDERS_FOR_ZERO_DUP = 100
M2_ON_TIME_FLOOR = Decimal('0.95')
M2_MTTD_CEILING_MINUTES = Decimal('30')
M2_HUMAN_DECISIONS_CEILING = Decimal('30')
M2_AI_COST_GMV_CEILING = Decimal('0.02')
M3_ON_TIME_FLOOR = Decimal('0.98')
M3_HUMAN_DECISIONS_CEILING = Decimal('10')
M3_AUTOMATION_FLOOR = Decimal('0.85')

_M1_PHASES = frozenset({'M0→M1', 'M1', 'M1→M2', 'M1→M3'})
_M2_EXTRA_PHASES = frozenset({'M0→M2', 'M2'})

_WRITE_ENDPOINTS = frozenset({
    '/v3/product/import',
    '/v1/product/import/prices',
    '/v1/product/pictures/import',
    '/v2/products/stocks',
    '/v3/posting/fbs/ship',
    '/v4/posting/fbs/ship',
})
_READ_ENDPOINT_TOKENS = (
    '/info', '/list', '/get', '/tree', '/attributes', '/values',
    '/status', '/postings', '/by-day', '/types', '/summaries',
    '/metrics', '/analytics', '/search',
)
_WRITE_ENDPOINT_TOKENS = (
    '/import', '/create', '/update', '/delete', '/cancel', '/ship', '/fulfill',
)

_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_CURRENCY_RE = re.compile(r'^[A-Z]{3}$')
_ZERO = Decimal('0')
_HUNDRED = Decimal('100')
_Q2 = Decimal('0.01')
_Q4 = Decimal('0.0001')

KPI_DEFS: tuple[tuple[str, int, str, str, bool], ...] = (
    ('net_contribution_after_settlement', 1, '结算后真实净贡献', 'finance', False),
    ('cash_tied_up', 2, '资金占用（预算敞口与未回款应收）', 'finance', False),
    ('e2e_automation_rate', 3, '端到端自动化率', 'tasks', False),
    ('human_decisions_per_100_shipments', 4, '每百单人工决策数', 'tasks', False),
    ('duplicate_external_actions', 5, '重复外部动作数（硬红线）', 'live', True),
    ('mttd_mttr', 6, '异常 MTTD / MTTR（P50 / P95）', 'alerts', False),
    ('fulfillment_on_time_and_returns_recovery', 7, '履约及时率与退货/索赔回收', 'orders', False),
    ('ai_token_cost_per_order', 8, '单单 AI Token 与成本', 'usage', False),
)

READ_ONLY = frozenset({'commerce_north_star_scorecard_get'})

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_north_star_scorecard_get',
        'description': (
            '只读计算 8 项北极星 KPI（结算后净贡献、资金占用、端到端自动化率、每百单人工决策数、'
            '重复外部动作硬红线、异常 MTTD/MTTR P50/P95、履约及时率与退货回收、单单 AI Token 与成本）'
            '及 M1/M2/M3 放行记分卡（含一票否决规则）；缺项标 unmeasured，绝不写库或编造零值。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'window_days': {'type': 'integer', 'minimum': 1, 'maximum': 365},
                'as_of': {'type': 'string', 'maxLength': 64},
                'mode': {'type': 'string', 'enum': ['live', 'synthetic']},
                'platform': {'type': 'string', 'maxLength': 40},
                'market': {'type': 'string', 'maxLength': 16},
                'store_ref': {'type': 'string', 'maxLength': 120},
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


def _clean_opt_text(value: Any, field: str, limit: int) -> str | None:
    if value is None:
        return None
    if type(value) is not str or len(value) > limit or _CONTROL_RE.search(value):
        raise ValueError(f'north_star_invalid_{field}')
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f'north_star_invalid_{field}')
    return cleaned


def _parse_iso_dt(value: Any) -> datetime | None:
    if type(value) is not str or not value.strip():
        return None
    raw = value.strip()
    try:
        if len(raw) == 10 and re.fullmatch(r'\d{4}-\d{2}-\d{2}', raw):
            d = date.fromisoformat(raw)
            return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            return None
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _parse_epoch_dt(value: Any) -> datetime | None:
    if type(value) in (int, float) and not isinstance(value, bool) and value > 0:
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    if type(value) is str:
        return _parse_iso_dt(value)
    return None


def _opt_dec(value: Any) -> Decimal | None:
    if type(value) is bool or value is None or value == '':
        return None
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return dec if dec.is_finite() else None


def _q2(val: Decimal) -> str:
    return format(val.quantize(_Q2, rounding=ROUND_HALF_UP), 'f')


def _q4(val: Decimal) -> str:
    return format(val.quantize(_Q4, rounding=ROUND_HALF_UP), 'f')


def _percentile(values: list[Decimal], p: int) -> Decimal | None:
    """Deterministic linear-interpolated Decimal percentile (R-7)."""
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    if n == 1:
        return ordered[0].quantize(_Q2, rounding=ROUND_HALF_UP)
    pos = (Decimal(p) / _HUNDRED) * Decimal(n - 1)
    lo = int(pos)
    hi = min(lo + 1, n - 1)
    frac = pos - Decimal(lo)
    interp = ordered[lo] + (ordered[hi] - ordered[lo]) * frac
    return interp.quantize(_Q2, rounding=ROUND_HALF_UP)


def _is_write_endpoint(endpoint: str) -> bool:
    ep = (endpoint or '').strip().lower()
    if not ep:
        return False
    if ep in _WRITE_ENDPOINTS:
        return True
    if any(tok in ep for tok in _READ_ENDPOINT_TOKENS):
        return False
    return any(tok in ep for tok in _WRITE_ENDPOINT_TOKENS)


def _all_items_have_valid_type_id(items: Any) -> bool:
    if not isinstance(items, list) or not items:
        return False
    return all(
        isinstance(item, dict) and type(item.get('type_id')) is int and item['type_id'] > 0
        for item in items
    )


def _existing_tables(db: Any) -> set[str]:
    return {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }


def _active_ozon_connection(service: Any) -> str:
    live = getattr(service, 'live', None)
    if live is None:
        return ''
    try:
        cfg = live.config()
        return str(cfg.get('connection_id') or '').strip()
    except Exception:
        return ''


def _scope_matches(
    scope: Mapping[str, Any] | None,
    *,
    platform: str | None,
    market: str | None,
    store_ref: str | None,
) -> bool:
    sc = scope or {}
    if platform is not None:
        p = str(sc.get('platform') or '').strip().lower()
        if p != platform.lower():
            return False
    if market is not None:
        m = str(sc.get('market') or '').strip().upper()
        if m != market.upper():
            return False
    if store_ref is not None:
        sr = str(sc.get('store_ref') or sc.get('store_id') or '').strip()
        if sr != store_ref:
            return False
    return True


def _kpi_row(
    kpi_def: tuple[str, int, str, str, bool],
    *,
    status: str,
    value: str | None,
    unit: str | None,
    breakdown: dict[str, Any],
    window: dict[str, Any],
    source_tables: list[str],
    unmeasured_reason: str | None = None,
) -> dict[str, Any]:
    kid, order, title, nav_tab, red_line = kpi_def
    if status not in KPI_STATUSES:
        raise ValueError(f'north_star_invalid_kpi_status:{status}')
    return {
        'id': kid,
        'order': order,
        'title': title,
        'status': status,
        'value': value,
        'unit': unit,
        'breakdown': breakdown,
        'window': dict(window),
        'source_tables': list(source_tables),
        'unmeasured_reason': unmeasured_reason,
        'red_line': red_line,
        'nav_tab': nav_tab,
    }


def _check_row(
    cid: str,
    label: str,
    dimension: str,
    status: str,
    *,
    veto: bool,
    observed: str | None,
    threshold: str,
    detail: str,
) -> dict[str, Any]:
    if status not in CHECK_STATUSES:
        raise ValueError(f'north_star_invalid_check_status:{status}')
    return {
        'id': cid,
        'label': label,
        'dimension': dimension,
        'status': status,
        'veto': veto,
        'observed': observed,
        'threshold': threshold,
        'detail': detail,
    }


def _in_window_dt(dt: datetime | None, start: datetime, end: datetime) -> bool:
    return dt is not None and start <= dt <= end


def _in_window_date(raw: Any, start_date: str, end_date: str) -> bool:
    if type(raw) is not str or len(raw.strip()) < 10:
        return False
    d = raw.strip()[:10]
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', d):
        return False
    return start_date <= d <= end_date


# ---------------------------------------------------------------------------
# Shared read-only data collectors over real Commerce SQLite tables
# ---------------------------------------------------------------------------

def _collect_orders_and_shipments(
    service: Any,
    *,
    mode: str,
    start: datetime,
    end: datetime,
    platform: str | None,
    market: str | None,
    store_ref: str | None,
) -> dict[str, Any]:
    core = getattr(service, 'core', None)
    is_synth = mode == 'synthetic'
    start_date = start.date().isoformat()
    end_date = end.date().isoformat()

    unique_orders: set[str] = set()
    unique_shipments: set[str] = set()
    gmv_by_currency: dict[str, Decimal] = {}
    live_orders_records: list[dict[str, Any]] = []
    live_orders_observed_at: datetime | None = None
    live_orders_integrity_error: str | None = None
    fulfillment_rows: list[dict[str, Any]] = []

    if core is None:
        return {
            'unique_orders': unique_orders,
            'unique_shipments': unique_shipments,
            'gmv_by_currency': gmv_by_currency,
            'live_orders_records': live_orders_records,
            'live_orders_observed_at': live_orders_observed_at,
            'live_orders_integrity_error': live_orders_integrity_error,
            'fulfillment_rows': fulfillment_rows,
            'tables_read': [],
        }

    tables_read: list[str] = []
    conn_id = _active_ozon_connection(service)

    with core.db() as db:
        tables = _existing_tables(db)

        # 1. Imported order batches + lines
        if {'order_import_batches', 'order_import_lines'} <= tables:
            tables_read.extend(['order_import_batches', 'order_import_lines'])
            batch_rows = db.execute(
                "SELECT id, document FROM order_import_batches WHERE status IN ('confirmed', 'partial')"
            ).fetchall()
            valid_batch_ids: set[str] = set()
            for bid, raw_doc in batch_rows:
                try:
                    doc = json.loads(raw_doc)
                except (TypeError, json.JSONDecodeError):
                    continue
                if bool(doc.get('synthetic')) != is_synth:
                    continue
                if not _scope_matches(doc.get('scope'), platform=platform, market=market, store_ref=store_ref):
                    continue
                valid_batch_ids.add(bid)

            if valid_batch_ids:
                placeholders = ','.join('?' for _ in valid_batch_ids)
                line_rows = db.execute(
                    f'SELECT document FROM order_import_lines WHERE batch_id IN ({placeholders})',
                    tuple(valid_batch_ids),
                ).fetchall()
                for (raw_line,) in line_rows:
                    try:
                        line = json.loads(raw_line)
                    except (TypeError, json.JSONDecodeError):
                        continue
                    if not _in_window_date(line.get('order_date'), start_date, end_date):
                        continue
                    oid = str(line.get('order_id') or '').strip()
                    if oid:
                        unique_orders.add(oid)
                        unique_shipments.add(oid)
                    qty = _opt_dec(line.get('quantity'))
                    unit_price = _opt_dec(line.get('unit_price'))
                    ccy = str(line.get('currency') or '').strip().upper()
                    if qty is not None and unit_price is not None and _CURRENCY_RE.fullmatch(ccy):
                        gmv_by_currency[ccy] = gmv_by_currency.get(ccy, _ZERO) + (qty * unit_price)

        # 2. Live Ozon orders snapshot (strictly mode=='live' and active connection_id)
        if not is_synth and 'live_snapshots' in tables and conn_id:
            if (platform is None or platform.lower() == 'ozon') and (market is None or market.upper() == 'RU'):
                if store_ref is None or store_ref in ('ozon-live', conn_id):
                    tables_read.append('live_snapshots')
                    snap = db.execute(
                        "SELECT payload, sha, observed FROM live_snapshots "
                        "WHERE connection=? AND kind='orders' ORDER BY observed DESC, rowid DESC LIMIT 1",
                        (conn_id,),
                    ).fetchone()
                    if snap:
                        raw_payload, sha_expected, observed_raw = snap
                        raw_str = raw_payload if isinstance(raw_payload, str) else ''
                        if hashlib.sha256(raw_str.encode('utf-8')).hexdigest() != sha_expected:
                            live_orders_integrity_error = 'live_orders_snapshot_integrity_failed'
                        else:
                            try:
                                doc = json.loads(raw_str)
                            except json.JSONDecodeError:
                                live_orders_integrity_error = 'live_orders_snapshot_integrity_failed'
                                doc = {}
                            if live_orders_integrity_error is None:
                                live_orders_observed_at = _parse_iso_dt(observed_raw) or _parse_iso_dt(doc.get('observed_at'))
                                for rec in doc.get('records') or []:
                                    if not isinstance(rec, dict):
                                        continue
                                    rec_dt = _parse_iso_dt(rec.get('created_at'))
                                    if rec_dt is not None and not _in_window_dt(rec_dt, start, end):
                                        continue
                                    if rec_dt is None:
                                        continue
                                    live_orders_records.append(rec)
                                    posting = str(rec.get('posting_number') or '').strip()
                                    if posting:
                                        if posting not in unique_orders:
                                            amt = _opt_dec(rec.get('amount'))
                                            ccy = str(rec.get('currency') or '').strip().upper()
                                            if amt is not None and _CURRENCY_RE.fullmatch(ccy):
                                                gmv_by_currency[ccy] = gmv_by_currency.get(ccy, _ZERO) + amt
                                        unique_orders.add(posting)
                                        unique_shipments.add(posting)

        # 3. Fulfillment shipments ledger (scope holds full JSON record; document holds timestamp)
        if 'fulfillment_shipments' in tables:
            tables_read.append('fulfillment_shipments')
            for (raw_scope,) in db.execute('SELECT scope FROM fulfillment_shipments').fetchall():
                try:
                    sc = json.loads(raw_scope)
                except (TypeError, json.JSONDecodeError):
                    continue
                if not isinstance(sc, dict):
                    continue
                if bool(sc.get('synthetic')) != is_synth:
                    continue
                if not _scope_matches(sc, platform=platform, market=market, store_ref=store_ref):
                    continue
                if not _in_window_date(sc.get('shipped_date'), start_date, end_date):
                    continue
                fulfillment_rows.append({'scope': sc})
                sref = str(sc.get('shipment_ref') or '').strip()
                if sref:
                    unique_shipments.add(sref)

    return {
        'unique_orders': unique_orders,
        'unique_shipments': unique_shipments,
        'gmv_by_currency': gmv_by_currency,
        'live_orders_records': live_orders_records,
        'live_orders_observed_at': live_orders_observed_at,
        'live_orders_integrity_error': live_orders_integrity_error,
        'fulfillment_rows': fulfillment_rows,
        'tables_read': list(dict.fromkeys(tables_read)),
    }


def _collect_settlement_state(
    service: Any,
    *,
    mode: str,
    start: datetime,
    end: datetime,
    platform: str | None,
    market: str | None,
    store_ref: str | None,
) -> dict[str, Any]:
    core = getattr(service, 'core', None)
    sr = getattr(service, 'settlement_reconciliation', None)
    is_synth = mode == 'synthetic'
    start_date = start.date().isoformat()
    end_date = end.date().isoformat()

    reconciled_batches: list[dict[str, Any]] = []
    hold_batches: list[dict[str, Any]] = []
    contribution_by_ccy: dict[str, Decimal] = {}
    platform_net_by_ccy: dict[str, Decimal] = {}
    payout_by_ccy: dict[str, Decimal] = {}
    unreconciled_receivable_by_ccy: dict[str, Decimal] = {}
    sales_by_ccy: dict[str, Decimal] = {}
    returns_refunds_by_ccy: dict[str, Decimal] = {}
    has_settlement_rows = False
    accrual_snapshot_verified = False
    accrual_count = 0
    accrual_integrity_error: str | None = None

    if core is None:
        return {
            'reconciled_batches': reconciled_batches,
            'hold_batches': hold_batches,
            'contribution_by_ccy': contribution_by_ccy,
            'platform_net_by_ccy': platform_net_by_ccy,
            'payout_by_ccy': payout_by_ccy,
            'unreconciled_receivable_by_ccy': unreconciled_receivable_by_ccy,
            'sales_by_ccy': sales_by_ccy,
            'returns_refunds_by_ccy': returns_refunds_by_ccy,
            'has_settlement_rows': has_settlement_rows,
            'accrual_snapshot_verified': accrual_snapshot_verified,
            'accrual_count': accrual_count,
            'accrual_integrity_error': accrual_integrity_error,
        }

    # Verify latest 2026 Ozon accrual snapshot (active connection only, live mode)
    conn_id = _active_ozon_connection(service)
    if not is_synth and conn_id:
        with core.db() as db:
            tables = _existing_tables(db)
            if 'live_snapshots' in tables:
                row = db.execute(
                    "SELECT payload, sha, observed FROM live_snapshots "
                    "WHERE connection=? AND kind='finance_accruals' ORDER BY observed DESC, rowid DESC LIMIT 1",
                    (conn_id,),
                ).fetchone()
                if row:
                    raw_payload, sha_expected, _obs = row
                    raw_str = raw_payload if isinstance(raw_payload, str) else ''
                    if hashlib.sha256(raw_str.encode('utf-8')).hexdigest() != sha_expected:
                        accrual_integrity_error = 'accrual_snapshot_integrity_failed'
                    else:
                        try:
                            doc = json.loads(raw_str)
                            accrual_count = int(doc.get('accrual_count') or 0)
                            line_count = len(doc.get('settlement_lines') or [])
                            accrual_snapshot_verified = accrual_count > 0 or line_count > 0
                        except (TypeError, ValueError, json.JSONDecodeError):
                            accrual_integrity_error = 'accrual_snapshot_integrity_failed'

    # Read confirmed settlement batches + lines in window
    with core.db() as db:
        tables = _existing_tables(db)
        if {'settlement_batches', 'settlement_lines'} <= tables:
            batch_rows = db.execute(
                "SELECT id, document, status FROM settlement_batches "
                "WHERE status IN ('confirmed', 'partial') ORDER BY created DESC, id DESC"
            ).fetchall()
            matching_batches: list[tuple[str, dict[str, Any]]] = []
            for bid, raw_doc, _st in batch_rows:
                try:
                    doc = json.loads(raw_doc)
                except (TypeError, json.JSONDecodeError):
                    continue
                if bool(doc.get('synthetic')) != is_synth:
                    continue
                if not _scope_matches(doc.get('scope'), platform=platform, market=market, store_ref=store_ref):
                    continue
                # Check whether this batch has any settlement lines in the requested window
                lines = db.execute(
                    'SELECT document FROM settlement_lines WHERE batch_id=?', (bid,)
                ).fetchall()
                in_win_lines = []
                for (raw_line,) in lines:
                    try:
                        line = json.loads(raw_line)
                    except (TypeError, json.JSONDecodeError):
                        continue
                    if _in_window_date(line.get('occurred_at'), start_date, end_date):
                        in_win_lines.append(line)
                if not in_win_lines:
                    continue
                has_settlement_rows = True
                for line in in_win_lines:
                    cat = str(line.get('category') or '').lower()
                    amt = _opt_dec(line.get('amount'))
                    ccy = str(line.get('currency') or '').strip().upper()
                    if amt is None or not _CURRENCY_RE.fullmatch(ccy):
                        continue
                    if cat == 'sale':
                        sales_by_ccy[ccy] = sales_by_ccy.get(ccy, _ZERO) + amt
                    elif cat in ('return', 'refund'):
                        returns_refunds_by_ccy[ccy] = returns_refunds_by_ccy.get(ccy, _ZERO) + abs(amt)
                matching_batches.append((bid, doc))

            # Reconcile per unique scope (latest confirmed batch per scope summarizes that scope's ledger)
            seen_scopes: set[str] = set()
            for bid, doc in matching_batches:
                scope_sig = json.dumps(doc.get('scope') or {}, sort_keys=True)
                if scope_sig in seen_scopes:
                    continue
                seen_scopes.add(scope_sig)
                if sr is None:
                    hold_batches.append({'batch_id': bid, 'blockers': ['settlement_reconciliation_unavailable']})
                    continue
                try:
                    rec = sr.reconcile(bid)
                except ValueError as exc:
                    hold_batches.append({'batch_id': bid, 'blockers': [str(exc)]})
                    continue
                rec_status = str(rec.get('status') or 'HOLD')
                summaries = rec.get('summary_by_currency') or []
                for srow in summaries:
                    if not isinstance(srow, dict):
                        continue
                    ccy = str(srow.get('currency') or '').strip().upper()
                    if not _CURRENCY_RE.fullmatch(ccy):
                        continue
                    pnet = _opt_dec(srow.get('platform_net'))
                    ptot = _opt_dec(srow.get('payout_total'))
                    if pnet is not None:
                        platform_net_by_ccy[ccy] = platform_net_by_ccy.get(ccy, _ZERO) + pnet
                    if ptot is not None:
                        payout_by_ccy[ccy] = payout_by_ccy.get(ccy, _ZERO) + ptot
                    if pnet is not None and ptot is not None and pnet > ptot:
                        unreconciled_receivable_by_ccy[ccy] = (
                            unreconciled_receivable_by_ccy.get(ccy, _ZERO) + (pnet - ptot)
                        )
                if rec_status == 'RECONCILED':
                    reconciled_batches.append({
                        'batch_id': bid,
                        'basis_sha256': rec.get('basis_sha256'),
                        'summary_by_currency': summaries,
                    })
                    for srow in summaries:
                        if not isinstance(srow, dict):
                            continue
                        ccy = str(srow.get('currency') or '').strip().upper()
                        contrib = _opt_dec(srow.get('allocated_contribution'))
                        if contrib is None:
                            contrib = _opt_dec(srow.get('net_contribution'))
                        if contrib is not None and _CURRENCY_RE.fullmatch(ccy):
                            contribution_by_ccy[ccy] = contribution_by_ccy.get(ccy, _ZERO) + contrib
                else:
                    hold_batches.append({
                        'batch_id': bid,
                        'status': rec_status,
                        'blockers': list(rec.get('blockers') or []),
                    })

    return {
        'reconciled_batches': reconciled_batches,
        'hold_batches': hold_batches,
        'contribution_by_ccy': contribution_by_ccy,
        'platform_net_by_ccy': platform_net_by_ccy,
        'payout_by_ccy': payout_by_ccy,
        'unreconciled_receivable_by_ccy': unreconciled_receivable_by_ccy,
        'sales_by_ccy': sales_by_ccy,
        'returns_refunds_by_ccy': returns_refunds_by_ccy,
        'has_settlement_rows': has_settlement_rows,
        'accrual_snapshot_verified': accrual_snapshot_verified,
        'accrual_count': accrual_count,
        'accrual_integrity_error': accrual_integrity_error,
    }


def _collect_budget_state(service: Any, *, mode: str) -> dict[str, Any]:
    core = getattr(service, 'core', None)
    if core is None:
        return {
            'configured': False,
            'record_count': 0,
            'held_cny': _ZERO,
            'gross_paid_cny': _ZERO,
            'refunded_cny': _ZERO,
            'net_paid_cny': _ZERO,
            'exposure_cny': _ZERO,
            'cap_cny': None,
            'over_cap_cny': _ZERO,
            'over_reservation_cny': _ZERO,
            'active_advertising_spend_cny': _ZERO,
            'halted': False,
        }
    with core.db() as db:
        tables = _existing_tables(db)
        policy = {'configured': False, 'cap_minor': None, 'halted': False}
        if 'operating_budget_policies' in tables:
            prow = db.execute(
                'SELECT document FROM operating_budget_policies WHERE mode=?', (mode,)
            ).fetchone()
            if prow:
                try:
                    policy = json.loads(prow[0])
                except (TypeError, json.JSONDecodeError):
                    pass
        records: list[dict[str, Any]] = []
        if 'operating_budget_records' in tables:
            for (raw_doc,) in db.execute(
                'SELECT document FROM operating_budget_records WHERE mode=?', (mode,)
            ).fetchall():
                try:
                    records.append(json.loads(raw_doc))
                except (TypeError, json.JSONDecodeError):
                    continue

    held_minor = sum(int(r.get('reserved_minor') or 0) for r in records if r.get('status') in ('RESERVED', 'INTENT', 'UNKNOWN'))
    paid_minor = sum(int(r.get('paid_minor') or 0) for r in records)
    refunded_minor = sum(int(r.get('refunded_minor') or 0) for r in records)
    over_res_minor = sum(max(0, int(r.get('paid_minor') or 0) - int(r.get('reserved_minor') or 0)) for r in records)
    ad_minor = sum(
        (int(r.get('reserved_minor') or 0) if r.get('status') in ('RESERVED', 'INTENT', 'UNKNOWN') else 0)
        + max(0, int(r.get('paid_minor') or 0) - int(r.get('refunded_minor') or 0))
        for r in records
        if r.get('kind') == 'advertising'
    )
    cap_minor = policy.get('cap_minor')
    exposure_minor = held_minor + paid_minor
    over_cap_minor = max(0, exposure_minor - cap_minor) if isinstance(cap_minor, int) else 0
    return {
        'configured': bool(policy.get('configured')),
        'halted': bool(policy.get('halted')),
        'record_count': len(records),
        'held_cny': Decimal(held_minor) / _HUNDRED,
        'gross_paid_cny': Decimal(paid_minor) / _HUNDRED,
        'refunded_cny': Decimal(refunded_minor) / _HUNDRED,
        'net_paid_cny': Decimal(paid_minor - refunded_minor) / _HUNDRED,
        'exposure_cny': Decimal(exposure_minor) / _HUNDRED,
        'cap_cny': None if not isinstance(cap_minor, int) else (Decimal(cap_minor) / _HUNDRED),
        'over_cap_cny': Decimal(over_cap_minor) / _HUNDRED,
        'over_reservation_cny': Decimal(over_res_minor) / _HUNDRED,
        'active_advertising_spend_cny': Decimal(ad_minor) / _HUNDRED,
    }


def _collect_automation_and_decisions(
    service: Any,
    *,
    mode: str,
    start: datetime,
    end: datetime,
) -> dict[str, Any]:
    core = getattr(service, 'core', None)
    is_synth = mode == 'synthetic'
    if core is None:
        return {
            'automated_completed': 0,
            'human_touched_or_failed': 0,
            'total_execution_units': 0,
            'order_linked_units': 0,
            'human_decisions': 0,
            'decisions_by_source': {},
            'tables_read': [],
        }

    tables_read: list[str] = []
    human_task_ids: set[str] = set()
    decisions_by_source: dict[str, int] = {
        'mobile_decisions': 0,
        'loop_mobile_decisions': 0,
        'feishu_longconn_events': 0,
        'ops_handling_audit': 0,
        'owner_and_listing_signoffs': 0,
        'product_evidence_reviews': 0,
    }
    automated_ids: set[str] = set()
    manual_or_failed_ids: set[str] = set()
    order_linked_ids: set[str] = set()

    with core.db() as db:
        tables = _existing_tables(db)

        # Build case synthetic map for mode filtering
        case_synth: dict[str, bool] = {}
        if 'org_cases' in tables:
            for cid, raw_scope in db.execute('SELECT id, scope FROM org_cases').fetchall():
                try:
                    sc = json.loads(raw_scope)
                    case_synth[cid] = sc.get('synthetic') is True
                except (TypeError, json.JSONDecodeError):
                    case_synth[cid] = False

        # Build task mode map
        task_demo: dict[str, bool | None] = {}
        task_has_order_link: dict[str, bool] = {}
        task_human_flag: dict[str, bool] = {}
        if 'tasks' in tables:
            tables_read.append('tasks')
            for tid, raw_payload, _status in db.execute('SELECT id, payload, status FROM tasks').fetchall():
                try:
                    p = json.loads(raw_payload)
                except (TypeError, json.JSONDecodeError):
                    continue
                inp = p.get('input') if isinstance(p.get('input'), dict) else {}
                demo_val = inp.get('demo')
                task_demo[tid] = demo_val if type(demo_val) is bool else None
                scope = inp.get('scope') if isinstance(inp.get('scope'), dict) else {}
                task_has_order_link[tid] = bool(
                    inp.get('order_id') or inp.get('posting_number') or scope.get('order_id') or scope.get('posting_number')
                )
                task_human_flag[tid] = bool(inp.get('human_touched'))

        def _task_matches_mode(tid: str) -> bool:
            dv = task_demo.get(tid)
            if dv is None:
                return not is_synth
            return dv == is_synth

        # Build operating loop grant/work mode map so loop_mobile_decisions respects live vs synthetic
        grant_mode: dict[str, bool] = {}
        if 'operating_loop_grants' in tables:
            for gid, raw_g in db.execute('SELECT id, document FROM operating_loop_grants').fetchall():
                try:
                    gdoc = json.loads(raw_g)
                    grant_mode[gid] = bool(gdoc.get('demo') or gdoc.get('synthetic'))
                except (TypeError, json.JSONDecodeError):
                    grant_mode[gid] = False
        work_mode: dict[str, bool] = {}
        if 'operating_loop_work' in tables:
            for wid, gid in db.execute('SELECT id, grant_id FROM operating_loop_work').fetchall():
                work_mode[wid] = grant_mode.get(gid, False)

        # Human decisions sources
        if 'mobile_decisions' in tables:
            tables_read.append('mobile_decisions')
            for did, tid, state, created in db.execute(
                'SELECT id, task_id, state, created FROM mobile_decisions'
            ).fetchall():
                if not _in_window_dt(_parse_epoch_dt(created), start, end):
                    continue
                if not _task_matches_mode(tid):
                    continue
                if state and state != 'pending':
                    decisions_by_source['mobile_decisions'] += 1
                    if tid:
                        human_task_ids.add(tid)

        if 'loop_mobile_decisions' in tables:
            tables_read.append('loop_mobile_decisions')
            for did, wid, state, created in db.execute(
                'SELECT id, work_id, state, created FROM loop_mobile_decisions'
            ).fetchall():
                if not _in_window_dt(_parse_epoch_dt(created), start, end):
                    continue
                if work_mode.get(wid, False) != is_synth:
                    continue
                if state and state != 'pending':
                    decisions_by_source['loop_mobile_decisions'] += 1
                    if wid:
                        human_task_ids.add('loop:' + wid)

        if 'feishu_longconn_events' in tables and not is_synth:
            tables_read.append('feishu_longconn_events')
            for eid, status, decision, received_at in db.execute(
                'SELECT event_id, status, decision, received_at FROM feishu_longconn_events'
            ).fetchall():
                if not _in_window_dt(_parse_iso_dt(received_at), start, end):
                    continue
                if decision or status in ('applied', 'confirmed', 'rejected'):
                    decisions_by_source['feishu_longconn_events'] += 1

        if 'ops_handling_audit' in tables:
            tables_read.append('ops_handling_audit')
            target_scope = 'demo' if is_synth else 'manual_import'
            for action, at in db.execute(
                'SELECT action, at FROM ops_handling_audit WHERE scope=?', (target_scope,)
            ).fetchall():
                if action in ('assign', 'takeover', 'defer', 'resolve') and _in_window_dt(_parse_iso_dt(at), start, end):
                    decisions_by_source['ops_handling_audit'] += 1

        if 'org_artifacts' in tables:
            tables_read.append('org_artifacts')
            for aid, cid, kind, created in db.execute(
                "SELECT id, case_id, kind, created FROM org_artifacts "
                "WHERE kind LIKE 'owner_review%' OR kind LIKE 'listing_release_event_%' "
                "OR kind LIKE 'listing_submit_event_%'"
            ).fetchall():
                if case_synth.get(cid, False) != is_synth:
                    continue
                if _in_window_dt(_parse_iso_dt(created), start, end):
                    decisions_by_source['owner_and_listing_signoffs'] += 1

        if 'product_evidence_reviews' in tables:
            tables_read.append('product_evidence_reviews')
            for cid, raw_doc in db.execute('SELECT case_id, document FROM product_evidence_reviews').fetchall():
                if case_synth.get(cid, False) != is_synth:
                    continue
                try:
                    doc = json.loads(raw_doc)
                except (TypeError, json.JSONDecodeError):
                    continue
                if _in_window_dt(_parse_iso_dt(doc.get('at')), start, end):
                    decisions_by_source['product_evidence_reviews'] += 1

        # Automated vs human-touched/failed execution units in window
        if {'tasks', 'task_runs'} <= tables:
            tables_read.append('task_runs')
            for tid, status, requested, finished, err in db.execute(
                'SELECT t.id, t.status, r.requested, r.finished, r.error '
                'FROM task_runs r JOIN tasks t ON t.id = r.task_id'
            ).fetchall():
                dt = _parse_epoch_dt(finished) or _parse_epoch_dt(requested)
                if not _in_window_dt(dt, start, end):
                    continue
                if not _task_matches_mode(tid):
                    continue
                unit_key = 'task:' + tid
                if task_has_order_link.get(tid):
                    order_linked_ids.add(unit_key)
                if status == 'completed' and not err and tid not in human_task_ids and not task_human_flag.get(tid):
                    automated_ids.add(unit_key)
                elif status in ('completed', 'failed', 'cancelled', 'interrupted', 'unknown') or tid in human_task_ids:
                    manual_or_failed_ids.add(unit_key)

        if 'extension_runs' in tables:
            tables_read.append('extension_runs')
            for rid, status, raw_doc, created in db.execute(
                'SELECT id, status, document, created FROM extension_runs'
            ).fetchall():
                if not _in_window_dt(_parse_epoch_dt(created), start, end):
                    continue
                try:
                    doc = json.loads(raw_doc)
                except (TypeError, json.JSONDecodeError):
                    continue
                if bool(doc.get('test')) != is_synth:
                    continue
                unit_key = 'ext:' + rid
                approvals = doc.get('approvals') or {}
                if status == 'completed' and not approvals and not doc.get('error'):
                    automated_ids.add(unit_key)
                elif status in ('completed', 'failed', 'cancelled', 'interrupted', 'unknown'):
                    manual_or_failed_ids.add(unit_key)

        if 'operating_loop_work' in tables:
            tables_read.append('operating_loop_work')
            for wid, gid, status, created in db.execute(
                'SELECT id, grant_id, status, created FROM operating_loop_work'
            ).fetchall():
                if not _in_window_dt(_parse_epoch_dt(created), start, end):
                    continue
                if grant_mode.get(gid, False) != is_synth:
                    continue
                unit_key = 'loop:' + wid
                if status == 'completed' and unit_key not in human_task_ids:
                    automated_ids.add(unit_key)
                elif status in ('completed', 'failed', 'unknown', 'interrupted', 'cancelled') or unit_key in human_task_ids:
                    manual_or_failed_ids.add(unit_key)

        if 'workflow_schedule_dispatches' in tables:
            tables_read.append('workflow_schedule_dispatches')
            for did, status, created, tid in db.execute(
                'SELECT id, status, created, task_id FROM workflow_schedule_dispatches'
            ).fetchall():
                if not _in_window_dt(_parse_epoch_dt(created), start, end):
                    continue
                if not _task_matches_mode(tid):
                    continue
                unit_key = 'sched:' + did
                if status in ('completed', 'dispatched') and tid not in human_task_ids:
                    automated_ids.add(unit_key)
                elif status in ('failed', 'blocked', 'unknown', 'cancelled'):
                    manual_or_failed_ids.add(unit_key)

    # Ensure disjoint sets (manual/failed overrides automated if both seen)
    automated_ids -= manual_or_failed_ids
    total_units = len(automated_ids) + len(manual_or_failed_ids)
    total_decisions = sum(decisions_by_source.values())
    return {
        'automated_completed': len(automated_ids),
        'human_touched_or_failed': len(manual_or_failed_ids),
        'total_execution_units': total_units,
        'order_linked_units': len(order_linked_ids),
        'human_decisions': total_decisions,
        'decisions_by_source': decisions_by_source,
        'tables_read': list(dict.fromkeys(tables_read)),
    }


def _collect_external_write_integrity(
    service: Any,
    *,
    mode: str,
    start: datetime,
    end: datetime,
) -> dict[str, Any]:
    """Audit KPI 5 (hard red line): duplicate external writes, open unknowns, and replayed unknowns."""
    core = getattr(service, 'core', None)
    is_synth = mode == 'synthetic'
    if core is None:
        return {
            'available': False,
            'duplicate_external_actions': None,
            'open_unknown_writes': None,
            'unknown_auto_replayed_count': 0,
            'total_write_attempts': 0,
            'has_verified_listing_submission': False,
            'active_submission_missing_type_id': False,
            'by_source': {},
            'tables_read': [],
        }

    conn_id = _active_ozon_connection(service)
    tables_read: list[str] = []
    # Map (ledger_group, dedup_key) -> excess count so a single duplicate write recorded
    # in both live_http and listing_submit_plan/ozon_price_guards is NOT double-counted.
    duplicate_excess_by_key: dict[tuple[str, str], int] = {}
    open_unknown_writes = 0
    unknown_auto_replayed_count = 0
    total_write_attempts = 0
    has_verified_listing_submission = False
    active_submission_missing_type_id = False
    by_source = {
        'live_http_write_duplicates': 0,
        'listing_submission_duplicates': 0,
        'price_guard_duplicates': 0,
        'outbox_duplicates': 0,
        'listing_open_unknowns': 0,
        'price_guard_open_unknowns': 0,
        'price_guard_unknown_replays': 0,
    }

    with core.db() as db:
        tables = _existing_tables(db)
        if not ({'live_http', 'org_artifacts', 'ozon_price_guards', 'live_outbox'} & tables):
            return {
                'available': False,
                'duplicate_external_actions': None,
                'open_unknown_writes': None,
                'unknown_auto_replayed_count': 0,
                'total_write_attempts': 0,
                'has_verified_listing_submission': False,
                'active_submission_missing_type_id': False,
                'by_source': by_source,
                'tables_read': [],
            }

        case_synth: dict[str, bool] = {}
        if 'org_cases' in tables:
            for cid, raw_scope in db.execute('SELECT id, scope FROM org_cases').fetchall():
                try:
                    case_synth[cid] = json.loads(raw_scope).get('synthetic') is True
                except (TypeError, json.JSONDecodeError):
                    case_synth[cid] = False

        # 1. live_http mutating write dispatches (live mode only; table has no synthetic column)
        if 'live_http' in tables and not is_synth:
            tables_read.append('live_http')
            http_counts: dict[tuple[str, str], int] = {}
            for ep, req_sha, err, at in db.execute(
                'SELECT endpoint, request_sha, error, at FROM live_http'
            ).fetchall():
                if not _is_write_endpoint(ep):
                    continue
                if err == 'ozon_connect_failed_before_write':
                    continue
                if not _in_window_dt(_parse_iso_dt(at), start, end):
                    continue
                total_write_attempts += 1
                if req_sha:
                    key = (ep.strip().lower(), req_sha)
                    http_counts[key] = http_counts.get(key, 0) + 1
            for (ep, req_sha), cnt in http_counts.items():
                if cnt > 1:
                    excess = cnt - 1
                    by_source['live_http_write_duplicates'] += excess
                    dedup_key = (ep, req_sha)
                    duplicate_excess_by_key[dedup_key] = max(duplicate_excess_by_key.get(dedup_key, 0), excess)

        # 2. ozon_price_guards (scoped by active connection_id in live mode, chronological order)
        if 'ozon_price_guards' in tables and (is_synth or conn_id):
            tables_read.append('ozon_price_guards')
            if not is_synth:
                rows = db.execute(
                    'SELECT id, connection, offer_id, request_sha256, status, created_at, updated_at '
                    'FROM ozon_price_guards WHERE connection=? ORDER BY created_at ASC, id ASC',
                    (conn_id,),
                ).fetchall()
            else:
                rows = db.execute(
                    'SELECT id, connection, offer_id, request_sha256, status, created_at, updated_at '
                    'FROM ozon_price_guards ORDER BY created_at ASC, id ASC'
                ).fetchall()
            pg_counts: dict[tuple[str, str], int] = {}
            pg_had_unresolved_unknown: dict[tuple[str, str], bool] = {}
            for _gid, conn, offer_id, req_sha, status, created_at, updated_at in rows:
                dt = _parse_iso_dt(updated_at) or _parse_iso_dt(created_at)
                if dt is None or dt > end:
                    continue
                in_win = dt >= start
                pg_key = (conn, str(offer_id or ''))
                dispatched_pg = status in ('accepted', 'unknown', 'submitting', 'failed_rejected')
                # Subsequent dispatched price lock after an unresolved unknown on the same (connection, offer_id)
                if dispatched_pg and in_win and pg_had_unresolved_unknown.get(pg_key):
                    unknown_auto_replayed_count += 1
                    by_source['price_guard_unknown_replays'] += 1
                # Open unknown writes are current unresolved risk even if opened before window start.
                if status in ('unknown', 'submitting'):
                    open_unknown_writes += 1
                    by_source['price_guard_open_unknowns'] += 1
                    pg_had_unresolved_unknown[pg_key] = True
                if not in_win:
                    continue
                if dispatched_pg:
                    total_write_attempts += 1
                if status in ('accepted', 'unknown', 'submitting') and req_sha:
                    k = (conn, req_sha)
                    pg_counts[k] = pg_counts.get(k, 0) + 1
            for (_conn, req_sha), cnt in pg_counts.items():
                if cnt > 1:
                    excess = cnt - 1
                    by_source['price_guard_duplicates'] += excess
                    dedup_key = ('/v1/product/import/prices', req_sha)
                    duplicate_excess_by_key[dedup_key] = max(duplicate_excess_by_key.get(dedup_key, 0), excess)

        # 3. Listing submission plans & events in org_artifacts
        if 'org_artifacts' in tables:
            tables_read.append('org_artifacts')
            plan_rows = db.execute(
                "SELECT id, case_id, payload, created FROM org_artifacts WHERE kind='listing_submit_plan' "
                "ORDER BY created ASC, id ASC"
            ).fetchall()
            dispatched_body_counts: dict[tuple[str, str], int] = {}
            # Track per-(store_identity, sku) unknown-before-subsequent-dispatch
            sku_had_unresolved_unknown: dict[tuple[str, str], bool] = {}

            for pid, cid, raw_payload, created in plan_rows:
                if case_synth.get(cid, False) != is_synth:
                    continue
                plan_dt = _parse_iso_dt(created)
                if plan_dt is None or plan_dt > end:
                    continue
                in_win = plan_dt >= start
                try:
                    pdata = json.loads(raw_payload)
                except (TypeError, json.JSONDecodeError):
                    continue
                ev_rows = db.execute(
                    'SELECT payload, created FROM org_artifacts WHERE case_id=? AND kind=? '
                    'ORDER BY created ASC, id ASC',
                    (cid, 'listing_submit_event_' + pid),
                ).fetchall()
                latest_state: dict[str, Any] = {'status': 'draft', 'dispatch_started': False}
                plan_dispatched_events = 0
                saw_unknown_then_redispatch = False
                saw_unknown = False
                for raw_ev, _ev_at in ev_rows:
                    try:
                        ev = json.loads(raw_ev)
                    except (TypeError, json.JSONDecodeError):
                        continue
                    st = ev.get('state') if isinstance(ev.get('state'), dict) else {}
                    op = ev.get('operation')
                    if op == 'dispatch_intent':
                        plan_dispatched_events += 1
                        if saw_unknown:
                            saw_unknown_then_redispatch = True
                    if st.get('status') in ('unknown', 'submitting'):
                        saw_unknown = True
                    elif st.get('status') == 'owner_confirmed':
                        saw_unknown = False
                    latest_state = st

                status = str(latest_state.get('status') or 'draft')
                dispatched = bool(latest_state.get('dispatch_started')) or plan_dispatched_events > 0
                body_items = ((pdata.get('body') or {}).get('items') or [])
                first_item = body_items[0] if body_items and isinstance(body_items[0], dict) else {}
                all_valid_type_id = _all_items_have_valid_type_id(body_items)
                store_ident = str(pdata.get('store_identity') or '')
                sku = str(pdata.get('sku') or first_item.get('offer_id') or '')
                body_sha = str(pdata.get('body_sha256') or '')

                if dispatched and in_win:
                    total_write_attempts += 1
                    if not all_valid_type_id:
                        active_submission_missing_type_id = True
                    if body_sha:
                        bk = (store_ident, body_sha)
                        dispatched_body_counts[bk] = dispatched_body_counts.get(bk, 0) + 1
                    if sku_had_unresolved_unknown.get((store_ident, sku)) or saw_unknown_then_redispatch:
                        unknown_auto_replayed_count += 1
                    if plan_dispatched_events > 1:
                        excess = plan_dispatched_events - 1
                        by_source['listing_submission_duplicates'] += excess
                        dk = ('/v3/product/import', body_sha or pid)
                        duplicate_excess_by_key[dk] = max(duplicate_excess_by_key.get(dk, 0), excess)

                if status in ('unknown', 'submitting'):
                    open_unknown_writes += 1
                    by_source['listing_open_unknowns'] += 1
                    sku_had_unresolved_unknown[(store_ident, sku)] = True
                elif status in ('owner_confirmed', 'imported_needs_review'):
                    sku_had_unresolved_unknown[(store_ident, sku)] = False
                    if in_win and all_valid_type_id:
                        has_verified_listing_submission = True
                elif status == 'accepted' and in_win:
                    # Check if listing_releases readback confirmed import
                    req_id = pdata.get('request_id')
                    if req_id:
                        rel_ev = db.execute(
                            'SELECT payload FROM org_artifacts WHERE case_id=? AND kind=? '
                            'ORDER BY created DESC, id DESC LIMIT 1',
                            (cid, 'listing_release_event_' + str(req_id)),
                        ).fetchone()
                        if rel_ev:
                            try:
                                rstate = (json.loads(rel_ev[0]).get('state') or {})
                                obs = rstate.get('observation') or {}
                                rread = rstate.get('read') or {}
                                if obs.get('import_confirmed') and rread.get('status') == 'succeeded':
                                    if all_valid_type_id:
                                        has_verified_listing_submission = True
                            except (TypeError, json.JSONDecodeError):
                                pass

            for (_store_ident, body_sha), cnt in dispatched_body_counts.items():
                if cnt > 1:
                    excess = cnt - 1
                    by_source['listing_submission_duplicates'] += excess
                    dk = ('/v3/product/import', body_sha)
                    duplicate_excess_by_key[dk] = max(duplicate_excess_by_key.get(dk, 0), excess)

        # 4. live_outbox duplicate sent messages (identical connection+channel+message within 60s)
        if 'live_outbox' in tables and not is_synth:
            tables_read.append('live_outbox')
            sent_times: dict[tuple[str, str, str], list[datetime]] = {}
            for conn, chan, status, msg, created in db.execute(
                "SELECT connection, channel, status, message, created FROM live_outbox WHERE status='sent'"
            ).fetchall():
                dt = _parse_iso_dt(created)
                if not _in_window_dt(dt, start, end):
                    continue
                total_write_attempts += 1
                msg_sha = hashlib.sha256((msg or '').encode('utf-8')).hexdigest()
                sent_times.setdefault((conn or '', chan or '', msg_sha), []).append(dt)
            for (conn, chan, msg_sha), times in sent_times.items():
                times.sort()
                dups = 0
                for idx in range(1, len(times)):
                    if (times[idx] - times[idx - 1]).total_seconds() <= 60:
                        dups += 1
                if dups:
                    by_source['outbox_duplicates'] += dups
                    dk = (f'outbox:{conn}:{chan}', msg_sha)
                    duplicate_excess_by_key[dk] = max(duplicate_excess_by_key.get(dk, 0), dups)

    total_duplicates = sum(duplicate_excess_by_key.values())
    return {
        'available': True,
        'duplicate_external_actions': total_duplicates,
        'open_unknown_writes': open_unknown_writes,
        'unknown_auto_replayed_count': unknown_auto_replayed_count,
        'total_write_attempts': total_write_attempts,
        'has_verified_listing_submission': has_verified_listing_submission,
        'active_submission_missing_type_id': active_submission_missing_type_id,
        'by_source': by_source,
        'tables_read': list(dict.fromkeys(tables_read)),
    }


def _collect_ops_mttd_mttr(
    service: Any,
    *,
    mode: str,
    start: datetime,
    end: datetime,
    platform: str | None = None,
    market: str | None = None,
    store_ref: str | None = None,
) -> dict[str, Any]:
    """Pure SELECT read of ops_alerts, ops_events, ops_alert_handling, ops_handling_audit."""
    core = getattr(service, 'core', None)
    scope = 'demo' if mode == 'synthetic' else 'manual_import'
    if core is None:
        return {
            'mttd_samples': [],
            'mttr_samples': [],
            'active_alerts': 0,
            'resolved_alerts': 0,
            'clock_skew_excluded': 0,
            'tables_read': [],
        }

    mttd_samples: list[Decimal] = []
    mttr_samples: list[Decimal] = []
    active_alerts = 0
    resolved_alerts = 0
    clock_skew_excluded = 0
    tables_read: list[str] = []

    with core.db() as db:
        tables = _existing_tables(db)
        if 'ops_alerts' not in tables:
            return {
                'mttd_samples': [],
                'mttr_samples': [],
                'active_alerts': 0,
                'resolved_alerts': 0,
                'clock_skew_excluded': 0,
                'tables_read': [],
            }
        tables_read.append('ops_alerts')

        events_observed: dict[str, datetime] = {}
        if 'ops_events' in tables:
            tables_read.append('ops_events')
            for eid, obs in db.execute(
                'SELECT event_id, observed FROM ops_events WHERE scope=?', (scope,)
            ).fetchall():
                dt = _parse_iso_dt(obs)
                if dt is not None:
                    events_observed[eid] = dt

        resolved_at_by_alert: dict[str, datetime] = {}
        if 'ops_handling_audit' in tables:
            tables_read.append('ops_handling_audit')
            for aid, at in db.execute(
                "SELECT alert_id, at FROM ops_handling_audit WHERE scope=? AND action='resolve' ORDER BY at ASC",
                (scope,),
            ).fetchall():
                dt = _parse_iso_dt(at)
                if dt is not None and aid not in resolved_at_by_alert:
                    resolved_at_by_alert[aid] = dt

        if 'ops_alert_handling' in tables:
            tables_read.append('ops_alert_handling')
            for aid, hstatus, updated_at in db.execute(
                "SELECT alert_id, status, updated_at FROM ops_alert_handling WHERE scope=? AND status='resolved'",
                (scope,),
            ).fetchall():
                dt = _parse_iso_dt(updated_at)
                if dt is not None and aid not in resolved_at_by_alert:
                    resolved_at_by_alert[aid] = dt

        for aid, status, raw_payload, created, updated in db.execute(
            'SELECT id, status, payload, created, updated FROM ops_alerts WHERE scope=?', (scope,)
        ).fetchall():
            created_dt = _parse_iso_dt(created)
            if not _in_window_dt(created_dt, start, end):
                continue
            try:
                payload = json.loads(raw_payload)
            except (TypeError, json.JSONDecodeError):
                payload = {}
            if not _scope_matches(payload if isinstance(payload, dict) else {}, platform=platform, market=market, store_ref=store_ref):
                continue
            if status in ('active', 'acknowledged'):
                active_alerts += 1
            elif status == 'resolved':
                resolved_alerts += 1
            obs_dt = _parse_iso_dt(payload.get('observed_at'))
            if obs_dt is None and payload.get('source_event_id'):
                obs_dt = events_observed.get(str(payload['source_event_id']))
            if obs_dt is not None and created_dt is not None:
                delta_sec = Decimal(str((created_dt - obs_dt).total_seconds()))
                if delta_sec >= _ZERO:
                    mttd_samples.append(delta_sec / Decimal('60'))
                else:
                    clock_skew_excluded += 1

            res_dt = resolved_at_by_alert.get(aid)
            if res_dt is None and status == 'resolved':
                res_dt = _parse_iso_dt(updated)
            if res_dt is not None and created_dt is not None:
                delta_sec = Decimal(str((res_dt - created_dt).total_seconds()))
                if delta_sec >= _ZERO:
                    mttr_samples.append(delta_sec / Decimal('60'))
                else:
                    clock_skew_excluded += 1

    return {
        'mttd_samples': mttd_samples,
        'mttr_samples': mttr_samples,
        'active_alerts': active_alerts,
        'resolved_alerts': resolved_alerts,
        'clock_skew_excluded': clock_skew_excluded,
        'tables_read': tables_read,
    }


def _collect_ai_usage(
    service: Any,
    *,
    mode: str,
    start: datetime,
    end: datetime,
) -> dict[str, Any]:
    core = getattr(service, 'core', None)
    is_synth = mode == 'synthetic'
    start_date = start.date().isoformat()
    end_date = end.date().isoformat()

    receipt_input_tokens = 0
    receipt_output_tokens = 0
    receipt_count = 0
    unknown_cost_receipts = 0
    known_cost_by_ccy: dict[str, Decimal] = {}
    runtime_tokens_total = 0
    runs_with_usage = 0
    runs_without_usage = 0
    tables_read: list[str] = []

    if core is None:
        return {
            'receipt_input_tokens': 0,
            'receipt_output_tokens': 0,
            'receipt_count': 0,
            'unknown_cost_receipts': 0,
            'known_cost_by_ccy': {},
            'runtime_tokens_total': 0,
            'runs_with_usage': 0,
            'runs_without_usage': 0,
            'tables_read': [],
        }

    with core.db() as db:
        tables = _existing_tables(db)
        if {'usage_receipt_batches', 'usage_receipt_lines'} <= tables:
            tables_read.extend(['usage_receipt_batches', 'usage_receipt_lines'])
            batch_ids: set[str] = set()
            for bid, raw_doc in db.execute(
                "SELECT id, document FROM usage_receipt_batches WHERE status IN ('confirmed', 'partial')"
            ).fetchall():
                try:
                    doc = json.loads(raw_doc)
                except (TypeError, json.JSONDecodeError):
                    continue
                if bool(doc.get('synthetic')) == is_synth:
                    batch_ids.add(bid)
            if batch_ids:
                placeholders = ','.join('?' for _ in batch_ids)
                for (raw_line,) in db.execute(
                    f'SELECT document FROM usage_receipt_lines WHERE batch_id IN ({placeholders})',
                    tuple(batch_ids),
                ).fetchall():
                    try:
                        line = json.loads(raw_line)
                    except (TypeError, json.JSONDecodeError):
                        continue
                    if not _in_window_date(line.get('observed_at'), start_date, end_date):
                        continue
                    receipt_count += 1
                    receipt_input_tokens += int(line.get('input_tokens') or 0)
                    receipt_output_tokens += int(line.get('output_tokens') or 0)
                    amt = _opt_dec(line.get('amount'))
                    ccy = str(line.get('currency') or '').strip().upper()
                    if amt is None or not _CURRENCY_RE.fullmatch(ccy):
                        unknown_cost_receipts += 1
                    else:
                        known_cost_by_ccy[ccy] = known_cost_by_ccy.get(ccy, _ZERO) + amt

        if 'agent_runs' in tables:
            tables_read.append('agent_runs')
            for raw_req, raw_payload, raw_res, created in db.execute(
                'SELECT request, payload, result, created FROM agent_runs'
            ).fetchall():
                if not _in_window_dt(_parse_epoch_dt(created), start, end):
                    continue
                demo_flag: bool | None = None
                for blob in (raw_req, raw_payload):
                    if not blob:
                        continue
                    try:
                        parsed = json.loads(blob)
                        if isinstance(parsed, dict) and type(parsed.get('demo')) is bool:
                            demo_flag = parsed['demo']
                            break
                    except (TypeError, json.JSONDecodeError):
                        pass
                if demo_flag is None:
                    if is_synth:
                        continue
                elif demo_flag != is_synth:
                    continue
                usage_obj = None
                if raw_res:
                    try:
                        res_doc = json.loads(raw_res)
                        if isinstance(res_doc, dict):
                            usage_obj = res_doc.get('usage')
                    except (TypeError, json.JSONDecodeError):
                        pass
                if isinstance(usage_obj, dict):
                    tot = usage_obj.get('total_tokens')
                    if type(tot) is int and tot >= 0:
                        runtime_tokens_total += tot
                        runs_with_usage += 1
                    else:
                        pt = usage_obj.get('prompt_tokens') or usage_obj.get('input_tokens') or 0
                        ct = usage_obj.get('completion_tokens') or usage_obj.get('output_tokens') or 0
                        if type(pt) is int and type(ct) is int and (pt + ct) > 0:
                            runtime_tokens_total += pt + ct
                            runs_with_usage += 1
                        else:
                            runs_without_usage += 1
                else:
                    runs_without_usage += 1

    return {
        'receipt_input_tokens': receipt_input_tokens,
        'receipt_output_tokens': receipt_output_tokens,
        'receipt_count': receipt_count,
        'unknown_cost_receipts': unknown_cost_receipts,
        'known_cost_by_ccy': known_cost_by_ccy,
        'runtime_tokens_total': runtime_tokens_total,
        'runs_with_usage': runs_with_usage,
        'runs_without_usage': runs_without_usage,
        'tables_read': tables_read,
    }


def _collect_governance_signals(
    service: Any,
    *,
    as_of: datetime,
    readers: Mapping[str, Callable[..., Any]],
) -> dict[str, Any]:
    """Read-only collection of acceptance, restore drill, MCP payload size, and snapshot health."""
    # 1. Acceptance index (read-only)
    acceptance_fn = readers.get('get_acceptance_summary')
    acceptance: dict[str, Any] | None = None
    if acceptance_fn is not None:
        acceptance = acceptance_fn()
    else:
        acc_svc = getattr(service, 'acceptance_index', None) or getattr(service, 'acceptance', None)
        if acc_svc is not None:
            try:
                idx = acc_svc.get()
                reqs = idx.get('requirements') or []
                by_id = {r['id']: r for r in reqs if isinstance(r, dict) and r.get('id')}
                m1_rows = [r for r in reqs if r.get('phase') in _M1_PHASES]
                m2_rows = [r for r in reqs if r.get('phase') in (_M1_PHASES | _M2_EXTRA_PHASES)]
                acceptance = {
                    'm1_total': len(m1_rows),
                    'm1_accepted': sum(1 for r in m1_rows if r.get('external_signoff') == 'recorded_accepted'),
                    'm1_m2_total': len(m2_rows),
                    'm1_m2_accepted': sum(1 for r in m2_rows if r.get('external_signoff') == 'recorded_accepted'),
                    'o01_accepted': (by_id.get('O01') or {}).get('external_signoff') == 'recorded_accepted',
                    'o04_accepted': (by_id.get('O04') or {}).get('external_signoff') == 'recorded_accepted',
                }
            except Exception:
                acceptance = None

    # 2. MCP compact wire payload bytes (< 70 KiB M1 threshold)
    mcp_fn = readers.get('get_mcp_payload_bytes')
    mcp_compact_bytes: int | None = None
    if mcp_fn is not None:
        mcp_compact_bytes = mcp_fn()
    else:
        try:
            import service as service_mod
            selected = mcp_disclosure.select_tools(service_mod.TOOLS, 'compact')
            wire_tools = [
                {'name': n, 'description': d, 'inputSchema': s}
                for n, d, s in selected
            ]
            mcp_compact_bytes = len(json.dumps({'tools': wire_tools}, ensure_ascii=False).encode('utf-8'))
        except Exception:
            mcp_compact_bytes = None

    # 3. Backup restore drill status (read-only JSON file check)
    restore_fn = readers.get('get_restore_drill')
    restore_drill: dict[str, Any] | None = None
    if restore_fn is not None:
        restore_drill = restore_fn()
    else:
        state_dir = getattr(service, 'state', None)
        if state_dir is not None:
            try:
                import backup_restore
                rec = backup_restore.last_record(state_dir)
                if isinstance(rec, dict):
                    rec_at = rec.get('recorded_at')
                    age_days = None
                    if type(rec_at) in (int, float) and rec_at > 0:
                        age_days = max(0.0, (as_of.timestamp() - float(rec_at)) / 86400.0)
                    restore_drill = {
                        'status': rec.get('status'),
                        'age_days': age_days,
                        'code': rec.get('code'),
                    }
            except Exception:
                restore_drill = None

    # 4. Snapshot self-lock & 7d live sync check (read-only live_jobs / live_snapshots)
    snap_fn = readers.get('get_snapshot_health')
    snapshot_health: dict[str, Any] | None = None
    if snap_fn is not None:
        snapshot_health = snap_fn()
    else:
        core = getattr(service, 'core', None)
        if core is not None:
            cutoff_7d = as_of - timedelta(days=7)
            with core.db() as db:
                tables = _existing_tables(db)
                if 'live_jobs' in tables:
                    jobs_7d = 0
                    self_lock_errors = 0
                    for status, started, finished, raw_res in db.execute(
                        'SELECT status, started, finished, result FROM live_jobs'
                    ).fetchall():
                        dt = _parse_iso_dt(finished) or _parse_iso_dt(started)
                        if not _in_window_dt(dt, cutoff_7d, as_of):
                            continue
                        jobs_7d += 1
                        res_str = str(raw_res or '').lower()
                        if 'snapshot' in res_str and ('lock' in res_str or 'stale' in res_str or 'expired' in res_str):
                            self_lock_errors += 1
                    if jobs_7d > 0:
                        snapshot_health = {
                            'jobs_7d': jobs_7d,
                            'self_lock_errors_7d': self_lock_errors,
                        }

    # 5. Remote auth / team access signals (O04 / M3)
    remote_fn = readers.get('get_remote_auth_status')
    remote_auth: dict[str, Any] | None = None
    if remote_fn is not None:
        remote_auth = remote_fn()
    else:
        core = getattr(service, 'core', None)
        if core is not None:
            with core.db() as db:
                tables = _existing_tables(db)
                active_member_ids: set[str] = set()
                active_grants = 0
                if 'team_members' in tables:
                    for mid, raw_doc in db.execute('SELECT id, document FROM team_members').fetchall():
                        try:
                            mdoc = json.loads(raw_doc)
                        except (TypeError, json.JSONDecodeError):
                            continue
                        if isinstance(mdoc, dict) and mdoc.get('state') == 'active':
                            active_member_ids.add(str(mid))
                if 'team_grants' in tables:
                    for mid, raw_doc in db.execute('SELECT member_id, document FROM team_grants').fetchall():
                        if str(mid) not in active_member_ids:
                            continue
                        try:
                            gdoc = json.loads(raw_doc)
                        except (TypeError, json.JSONDecodeError):
                            continue
                        if not isinstance(gdoc, dict):
                            continue
                        if gdoc.get('enabled') is not True or gdoc.get('revoked_reason'):
                            continue
                        exp_raw = gdoc.get('expires_at')
                        if exp_raw is not None:
                            exp_dt = _parse_iso_dt(exp_raw)
                            if exp_dt is None or exp_dt <= as_of:
                                continue
                        active_grants += 1
                remote_auth = {
                    'public_exposed_without_auth': False,
                    'team_members': len(active_member_ids),
                    'active_grants': active_grants,
                }

    # 6. Public mirror privacy status (optional injectable check for M1 veto)
    privacy_fn = readers.get('get_public_mirror_status')
    public_mirror: dict[str, Any] | None = privacy_fn() if privacy_fn is not None else None

    return {
        'acceptance': acceptance,
        'mcp_compact_bytes': mcp_compact_bytes,
        'restore_drill': restore_drill,
        'snapshot_health': snapshot_health,
        'remote_auth': remote_auth,
        'public_mirror': public_mirror,
    }


# ---------------------------------------------------------------------------
# KPI 1..8 evaluators
# ---------------------------------------------------------------------------

def _eval_kpi_1(settlement: dict[str, Any], window: dict[str, Any]) -> dict[str, Any]:
    tables = ['settlement_batches', 'settlement_lines', 'live_snapshots']
    contrib = settlement['contribution_by_ccy']
    rec_batches = settlement['reconciled_batches']
    hold_batches = settlement['hold_batches']
    accrual_err = settlement['accrual_integrity_error']

    breakdown = {
        'by_currency': {ccy: _q2(val) for ccy, val in sorted(contrib.items())},
        'platform_net_by_currency': {ccy: _q2(val) for ccy, val in sorted(settlement['platform_net_by_ccy'].items())},
        'payout_by_currency': {ccy: _q2(val) for ccy, val in sorted(settlement['payout_by_ccy'].items())},
        'reconciled_batch_count': len(rec_batches),
        'hold_batch_count': len(hold_batches),
        'hold_blockers': [b for hb in hold_batches for b in hb.get('blockers', [])][:10],
        'accrual_snapshot_verified': settlement['accrual_snapshot_verified'],
        'accrual_count': settlement['accrual_count'],
        'accrual_integrity_error': accrual_err,
        'all_currencies_positive': bool(contrib) and all(v > _ZERO for v in contrib.values()),
    }

    if accrual_err:
        return _kpi_row(
            KPI_DEFS[0], status='breached', value=None, unit=None,
            breakdown=breakdown, window=window, source_tables=tables,
            unmeasured_reason=accrual_err,
        )
    if not rec_batches or not contrib:
        reason = (
            'settlement_reconciliation_incomplete_hold'
            if hold_batches
            else 'no_confirmed_settlement_batches_in_window'
        )
        return _kpi_row(
            KPI_DEFS[0], status='unmeasured', value=None, unit=None,
            breakdown=breakdown, window=window, source_tables=tables,
            unmeasured_reason=reason,
        )
    if len(contrib) == 1:
        only_ccy, only_val = next(iter(contrib.items()))
        return _kpi_row(
            KPI_DEFS[0], status='measured', value=_q2(only_val), unit=only_ccy,
            breakdown=breakdown, window=window, source_tables=tables,
        )
    return _kpi_row(
        KPI_DEFS[0], status='measured', value=None, unit='MULTI_CURRENCY',
        breakdown=breakdown, window=window, source_tables=tables,
    )


def _eval_kpi_2(budget: dict[str, Any], settlement: dict[str, Any], window: dict[str, Any]) -> dict[str, Any]:
    tables = ['operating_budget_records', 'operating_budget_policies', 'settlement_batches', 'settlement_lines']
    receivables = settlement['unreconciled_receivable_by_ccy']
    has_budget = budget['record_count'] > 0
    has_settle = bool(settlement['platform_net_by_ccy'] or settlement['payout_by_ccy'])

    budget_cash = budget['held_cny'] + max(_ZERO, budget['net_paid_cny'])
    by_ccy: dict[str, Decimal] = {}
    if has_budget:
        by_ccy['CNY'] = budget_cash
    for ccy, amt in receivables.items():
        by_ccy[ccy] = by_ccy.get(ccy, _ZERO) + amt
    if not by_ccy and has_settle:
        # All platform_net has been paid out -> zero unreconciled receivable in settled currencies
        for ccy in settlement['platform_net_by_ccy']:
            by_ccy[ccy] = _ZERO

    within_cap: bool | None = None
    if budget['configured']:
        within_cap = budget['over_cap_cny'] == _ZERO and budget['over_reservation_cny'] == _ZERO

    breakdown = {
        'by_currency': {ccy: _q2(val) for ccy, val in sorted(by_ccy.items())},
        'budget_configured': budget['configured'],
        'budget_record_count': budget['record_count'],
        'budget_held_cny': _q2(budget['held_cny']),
        'budget_gross_paid_cny': _q2(budget['gross_paid_cny']),
        'budget_refunded_cny': _q2(budget['refunded_cny']),
        'budget_net_paid_cny': _q2(budget['net_paid_cny']),
        'budget_cap_cny': None if budget['cap_cny'] is None else _q2(budget['cap_cny']),
        'budget_over_cap_cny': _q2(budget['over_cap_cny']),
        'budget_over_reservation_cny': _q2(budget['over_reservation_cny']),
        'active_advertising_spend_cny': _q2(budget['active_advertising_spend_cny']),
        'unreconciled_receivables_by_currency': {ccy: _q2(val) for ccy, val in sorted(receivables.items())},
        'within_budget_cap': within_cap,
    }

    if not has_budget and not has_settle:
        return _kpi_row(
            KPI_DEFS[1], status='unmeasured', value=None, unit=None,
            breakdown=breakdown, window=window, source_tables=tables,
            unmeasured_reason='no_budget_or_settlement_cash_records',
        )
    if len(by_ccy) == 1:
        only_ccy, only_val = next(iter(by_ccy.items()))
        return _kpi_row(
            KPI_DEFS[1], status='measured', value=_q2(only_val), unit=only_ccy,
            breakdown=breakdown, window=window, source_tables=tables,
        )
    return _kpi_row(
        KPI_DEFS[1], status='measured', value=None, unit='MULTI_CURRENCY',
        breakdown=breakdown, window=window, source_tables=tables,
    )


def _eval_kpi_3(auto: dict[str, Any], window: dict[str, Any]) -> dict[str, Any]:
    tables = ['tasks', 'task_runs', 'extension_runs', 'operating_loop_work', 'workflow_schedule_dispatches']
    total = auto['total_execution_units']
    automated = auto['automated_completed']
    breakdown = {
        'automated_completed': automated,
        'human_touched_or_failed': auto['human_touched_or_failed'],
        'total_execution_units': total,
        'order_linked_units': auto['order_linked_units'],
        'external_executors_enabled': False,
    }
    if total <= 0:
        return _kpi_row(
            KPI_DEFS[2], status='unmeasured', value=None, unit='ratio',
            breakdown=breakdown, window=window, source_tables=tables,
            unmeasured_reason='no_scoped_execution_units_in_window',
        )
    rate = Decimal(automated) / Decimal(total)
    return _kpi_row(
        KPI_DEFS[2], status='measured', value=_q4(rate), unit='ratio',
        breakdown=breakdown, window=window, source_tables=tables,
    )


def _eval_kpi_4(auto: dict[str, Any], orders: dict[str, Any], window: dict[str, Any]) -> dict[str, Any]:
    tables = [
        'mobile_decisions', 'loop_mobile_decisions', 'feishu_longconn_events',
        'ops_handling_audit', 'org_artifacts', 'product_evidence_reviews',
        'fulfillment_shipments', 'order_import_lines', 'live_snapshots',
    ]
    decisions = auto['human_decisions']
    shipments = len(orders['unique_shipments'])
    breakdown = {
        'human_decisions': decisions,
        'unique_shipments': shipments,
        'by_source': dict(auto['decisions_by_source']),
    }
    if shipments <= 0:
        return _kpi_row(
            KPI_DEFS[3], status='unmeasured', value=None, unit='per_100_shipments',
            breakdown=breakdown, window=window, source_tables=tables,
            unmeasured_reason='no_shipments_in_window_denominator_zero',
        )
    per_100 = (Decimal(decisions) * _HUNDRED) / Decimal(shipments)
    return _kpi_row(
        KPI_DEFS[3], status='measured', value=_q2(per_100), unit='per_100_shipments',
        breakdown=breakdown, window=window, source_tables=tables,
    )


def _eval_kpi_5(writes: dict[str, Any], window: dict[str, Any]) -> dict[str, Any]:
    tables = ['live_http', 'org_artifacts', 'ozon_price_guards', 'live_outbox']
    if not writes['available']:
        return _kpi_row(
            KPI_DEFS[4], status='unmeasured', value=None, unit='count',
            breakdown={'by_source': writes['by_source']}, window=window, source_tables=tables,
            unmeasured_reason='external_write_audit_tables_unavailable',
        )
    dups = int(writes['duplicate_external_actions'])
    unknowns = int(writes['open_unknown_writes'])
    replayed = int(writes['unknown_auto_replayed_count'])
    breakdown = {
        'duplicate_external_actions': dups,
        'open_unknown_writes': unknowns,
        'unknown_auto_replayed_count': replayed,
        'total_write_attempts': writes['total_write_attempts'],
        'zero_writes_observed': writes['total_write_attempts'] == 0,
        'by_source': dict(writes['by_source']),
    }
    status = 'breached' if dups > 0 else 'measured'
    return _kpi_row(
        KPI_DEFS[4], status=status, value=str(dups), unit='count',
        breakdown=breakdown, window=window, source_tables=tables,
    )


def _eval_kpi_6(ops: dict[str, Any], window: dict[str, Any]) -> dict[str, Any]:
    tables = ['ops_events', 'ops_alerts', 'ops_alert_handling', 'ops_handling_audit']
    mttd_samples = ops['mttd_samples']
    mttr_samples = ops['mttr_samples']
    mttd_p50 = _percentile(mttd_samples, 50)
    mttd_p95 = _percentile(mttd_samples, 95)
    mttr_p50 = _percentile(mttr_samples, 50)
    mttr_p95 = _percentile(mttr_samples, 95)
    breakdown = {
        'mttd_sample_count': len(mttd_samples),
        'mttd_p50_minutes': None if mttd_p50 is None else _q2(mttd_p50),
        'mttd_p95_minutes': None if mttd_p95 is None else _q2(mttd_p95),
        'mttr_sample_count': len(mttr_samples),
        'mttr_p50_minutes': None if mttr_p50 is None else _q2(mttr_p50),
        'mttr_p95_minutes': None if mttr_p95 is None else _q2(mttr_p95),
        'active_alerts': ops['active_alerts'],
        'resolved_alerts': ops['resolved_alerts'],
        'clock_skew_excluded': ops['clock_skew_excluded'],
    }
    if mttd_p50 is None and mttr_p50 is None:
        return _kpi_row(
            KPI_DEFS[5], status='unmeasured', value=None, unit='minutes',
            breakdown=breakdown, window=window, source_tables=tables,
            unmeasured_reason='no_ops_alerts_in_window',
        )
    primary = mttd_p50 if mttd_p50 is not None else mttr_p50
    return _kpi_row(
        KPI_DEFS[5], status='measured', value=_q2(primary), unit='minutes',
        breakdown=breakdown, window=window, source_tables=tables,
    )


def _eval_kpi_7(
    orders: dict[str, Any],
    settlement: dict[str, Any],
    *,
    as_of: datetime,
    window: dict[str, Any],
) -> dict[str, Any]:
    tables = ['fulfillment_shipments', 'live_snapshots', 'settlement_lines']
    on_time = 0
    overdue = 0
    unclassified_missing_dispatch = 0
    claims_total = 0
    claims_recovered = 0

    # 1. Fulfillment shipments ledger
    for row in orders['fulfillment_rows']:
        sc = row['scope']
        milestones = sc.get('milestones') or []
        mtypes = [m.get('type') for m in milestones if isinstance(m, dict)]
        if 'exception' in mtypes:
            overdue += 1
        elif 'delivered' in mtypes or 'dispatched' in mtypes:
            on_time += 1
        else:
            unclassified_missing_dispatch += 1
        for claim in sc.get('claims') or []:
            if not isinstance(claim, dict):
                continue
            claims_total += 1
            cstate = str(claim.get('state') or claim.get('status') or '').strip().lower()
            if cstate in ('resolved', 'recovered', 'paid', 'approved', 'settled', 'closed_recovered'):
                claims_recovered += 1

    # 2. Live Ozon orders snapshot with explicit ship_by
    obs_at = orders['live_orders_observed_at']
    for rec in orders['live_orders_records']:
        ship_by = _parse_iso_dt(rec.get('ship_by'))
        if ship_by is None:
            continue
        st = str(rec.get('status') or '').lower()
        dispatched_at = _parse_iso_dt(rec.get('dispatched_at')) or _parse_iso_dt(rec.get('delivering_date'))
        if st in ('awaiting_packaging', 'awaiting_dispatch', 'awaiting_deliver', 'acceptance_in_progress'):
            if ship_by < as_of:
                overdue += 1
        elif st in ('delivered', 'delivering'):
            if dispatched_at is not None:
                if dispatched_at <= ship_by:
                    on_time += 1
                else:
                    overdue += 1
            elif obs_at is not None and obs_at <= ship_by:
                on_time += 1
            else:
                unclassified_missing_dispatch += 1

    evaluated_on_time = on_time + overdue
    on_time_rate = (Decimal(on_time) / Decimal(evaluated_on_time)) if evaluated_on_time > 0 else None

    returns_by_ccy: dict[str, dict[str, str | None]] = {}
    for ccy in sorted(set(settlement['sales_by_ccy']) | set(settlement['returns_refunds_by_ccy'])):
        sales = settlement['sales_by_ccy'].get(ccy, _ZERO)
        ret = settlement['returns_refunds_by_ccy'].get(ccy, _ZERO)
        ratio = _q4(ret / sales) if sales > _ZERO else None
        returns_by_ccy[ccy] = {
            'gross_sales': _q2(sales),
            'returns_and_refunds': _q2(ret),
            'return_refund_ratio': ratio,
        }

    claims_recovery_rate = (
        _q4(Decimal(claims_recovered) / Decimal(claims_total)) if claims_total > 0 else None
    )

    breakdown = {
        'on_time_count': on_time,
        'overdue_count': overdue,
        'on_time_evaluated_count': evaluated_on_time,
        'unclassified_missing_dispatch_timestamp': unclassified_missing_dispatch,
        'on_time_rate': None if on_time_rate is None else _q4(on_time_rate),
        'claims_total': claims_total,
        'claims_recovered': claims_recovered,
        'claims_recovery_rate': claims_recovery_rate,
        'returns_by_currency': returns_by_ccy,
        'live_orders_integrity_error': orders['live_orders_integrity_error'],
    }

    if orders['live_orders_integrity_error']:
        return _kpi_row(
            KPI_DEFS[6], status='breached', value=None, unit='ratio',
            breakdown=breakdown, window=window, source_tables=tables,
            unmeasured_reason=orders['live_orders_integrity_error'],
        )
    if on_time_rate is None:
        reason = (
            'on_time_dispatch_timestamps_missing'
            if (returns_by_ccy or claims_total > 0 or unclassified_missing_dispatch > 0)
            else 'no_fulfillment_or_returns_evidence_in_window'
        )
        return _kpi_row(
            KPI_DEFS[6], status='unmeasured', value=None, unit='ratio',
            breakdown=breakdown, window=window, source_tables=tables,
            unmeasured_reason=reason,
        )
    return _kpi_row(
        KPI_DEFS[6], status='measured', value=_q4(on_time_rate), unit='ratio',
        breakdown=breakdown, window=window, source_tables=tables,
    )


def _eval_kpi_8(
    ai: dict[str, Any],
    orders: dict[str, Any],
    window: dict[str, Any],
) -> dict[str, Any]:
    tables = ['usage_receipt_batches', 'usage_receipt_lines', 'agent_runs', 'order_import_lines', 'live_snapshots']
    order_count = len(orders['unique_orders'])
    receipt_tokens = ai['receipt_input_tokens'] + ai['receipt_output_tokens']
    total_tokens = receipt_tokens if receipt_tokens > 0 else ai['runtime_tokens_total']
    known_cost = ai['known_cost_by_ccy']
    gmv = orders['gmv_by_currency']

    cost_per_order_by_ccy: dict[str, str] = {}
    ai_cost_to_gmv_by_ccy: dict[str, str] = {}
    if order_count > 0:
        for ccy, amt in sorted(known_cost.items()):
            cost_per_order_by_ccy[ccy] = _q4(amt / Decimal(order_count))
            if ccy in gmv and gmv[ccy] > _ZERO:
                ai_cost_to_gmv_by_ccy[ccy] = _q4(amt / gmv[ccy])

    tokens_per_order = (
        _q2(Decimal(total_tokens) / Decimal(order_count))
        if (order_count > 0 and total_tokens > 0)
        else None
    )

    breakdown = {
        'unique_orders': order_count,
        'receipt_count': ai['receipt_count'],
        'receipt_input_tokens': ai['receipt_input_tokens'],
        'receipt_output_tokens': ai['receipt_output_tokens'],
        'runtime_tokens_total': ai['runtime_tokens_total'],
        'runs_with_usage': ai['runs_with_usage'],
        'runs_without_usage': ai['runs_without_usage'],
        'unknown_cost_receipts': ai['unknown_cost_receipts'],
        'known_cost_by_currency': {ccy: _q2(amt) for ccy, amt in sorted(known_cost.items())},
        'cost_per_order_by_currency': cost_per_order_by_ccy,
        'ai_cost_to_gmv_by_currency': ai_cost_to_gmv_by_ccy,
        'tokens_per_order': tokens_per_order,
        'cost_measured': bool(known_cost),
        'partial_cost_coverage': ai['unknown_cost_receipts'] > 0,
        'cost_inferred_from_tokens': False,
    }

    if order_count <= 0:
        return _kpi_row(
            KPI_DEFS[7], status='unmeasured', value=None, unit=None,
            breakdown=breakdown, window=window, source_tables=tables,
            unmeasured_reason='no_orders_in_window_denominator_zero',
        )
    if not known_cost and total_tokens <= 0:
        return _kpi_row(
            KPI_DEFS[7], status='unmeasured', value=None, unit=None,
            breakdown=breakdown, window=window, source_tables=tables,
            unmeasured_reason='no_ai_usage_or_cost_receipts_in_window',
        )
    if len(known_cost) == 1:
        only_ccy, only_amt = next(iter(known_cost.items()))
        return _kpi_row(
            KPI_DEFS[7], status='measured', value=_q4(only_amt / Decimal(order_count)),
            unit=f'{only_ccy}_per_order', breakdown=breakdown, window=window, source_tables=tables,
        )
    if len(known_cost) > 1:
        return _kpi_row(
            KPI_DEFS[7], status='measured', value=None, unit='MULTI_CURRENCY',
            breakdown=breakdown, window=window, source_tables=tables,
        )
    return _kpi_row(
        KPI_DEFS[7], status='measured', value=tokens_per_order, unit='tokens_per_order',
        breakdown=breakdown, window=window, source_tables=tables,
    )


# ---------------------------------------------------------------------------
# M1 / M2 / M3 Go/No-Go Gate Evaluator (§5.2) with One-Vote Veto Rules
# ---------------------------------------------------------------------------

def _finalize_gate(stage: str, title: str, checks: list[dict[str, Any]]) -> dict[str, Any]:
    veto_reasons = [c['id'] for c in checks if c['veto'] and c['status'] == 'FAIL']
    blocking_reasons = [c['id'] for c in checks if c['status'] == 'FAIL']
    unmeasured_reasons = [c['id'] for c in checks if c['status'] == 'UNMEASURED']
    veto_triggered = bool(veto_reasons)
    if veto_triggered or blocking_reasons:
        status = 'NO_GO'
    elif unmeasured_reasons:
        status = 'UNMEASURED'
    else:
        status = 'GO'
    return {
        'stage': stage,
        'title': title,
        'status': status,
        'veto_triggered': veto_triggered,
        'veto_reasons': veto_reasons,
        'blocking_reasons': blocking_reasons,
        'unmeasured_reasons': unmeasured_reasons,
        'checks': checks,
    }


def _evaluate_gates(
    *,
    kpis_by_id: dict[str, dict[str, Any]],
    orders: dict[str, Any],
    settlement: dict[str, Any],
    budget: dict[str, Any],
    writes: dict[str, Any],
    gov: dict[str, Any],
) -> list[dict[str, Any]]:
    k1 = kpis_by_id['net_contribution_after_settlement']
    k2 = kpis_by_id['cash_tied_up']
    k3 = kpis_by_id['e2e_automation_rate']
    k4 = kpis_by_id['human_decisions_per_100_shipments']
    k5 = kpis_by_id['duplicate_external_actions']
    k6 = kpis_by_id['mttd_mttr']
    k7 = kpis_by_id['fulfillment_on_time_and_returns_recovery']
    k8 = kpis_by_id['ai_token_cost_per_order']

    dup_avail = writes['available']
    dups = writes['duplicate_external_actions'] if dup_avail else None
    open_unknowns = writes['open_unknown_writes'] if dup_avail else None
    unknown_replayed = int(writes['unknown_auto_replayed_count'])
    order_count = len(orders['unique_orders'])

    acc = gov['acceptance']
    mcp_bytes = gov['mcp_compact_bytes']
    restore = gov['restore_drill']
    snap = gov['snapshot_health']
    remote = gov['remote_auth']
    mirror = gov['public_mirror']

    # --- M1 Gate ---
    m1_checks: list[dict[str, Any]] = []
    if dups is None:
        m1_checks.append(_check_row(
            'm1_duplicate_external_actions_zero', '重复外部动作 = 0（一票否决红线）', 'risk_red_line', 'UNMEASURED',
            veto=True, observed=None, threshold='== 0', detail='无法读取外部写入审计表。',
        ))
    else:
        m1_checks.append(_check_row(
            'm1_duplicate_external_actions_zero', '重复外部动作 = 0（一票否决红线）', 'risk_red_line',
            'PASS' if dups == 0 else 'FAIL', veto=True, observed=str(dups), threshold='== 0',
            detail='当前窗口重复外部动作为 0。' if dups == 0 else f'检测到 {dups} 次重复外部动作，触发一票否决。',
        ))

    if open_unknowns is None:
        m1_checks.append(_check_row(
            'm1_no_open_unknown_writes', '未核对 unknown 外部写入 = 0（一票否决）', 'risk_red_line', 'UNMEASURED',
            veto=True, observed=None, threshold='== 0', detail='无法读取外部写入审计表。',
        ))
    else:
        m1_checks.append(_check_row(
            'm1_no_open_unknown_writes', '未核对 unknown 外部写入 = 0（一票否决）', 'risk_red_line',
            'PASS' if open_unknowns == 0 else 'FAIL', veto=True, observed=str(open_unknowns), threshold='== 0',
            detail='当前无未核对 unknown 写入。' if open_unknowns == 0 else f'仍有 {open_unknowns} 笔 unknown 外部写入待回读闭环。',
        ))

    if not dup_avail:
        m1_checks.append(_check_row(
            'm1_type_id_lock_intact', 'Ozon 上架写入含有效 type_id（一票否决）', 'veto', 'UNMEASURED',
            veto=True, observed=None, threshold='no_missing_type_id',
            detail='无法读取外部写入审计表。',
        ))
    else:
        m1_checks.append(_check_row(
            'm1_type_id_lock_intact', 'Ozon 上架写入含有效 type_id（一票否决）', 'veto',
            'FAIL' if writes['active_submission_missing_type_id'] else 'PASS',
            veto=True, observed='missing' if writes['active_submission_missing_type_id'] else 'intact',
            threshold='no_missing_type_id',
            detail='存在缺失有效 type_id 的已派发上架记录，触发一票否决。'
            if writes['active_submission_missing_type_id']
            else '未发现缺失 type_id 的已派发上架记录。',
        ))

    if mirror is None:
        m1_checks.append(_check_row(
            'm1_public_mirror_privacy_clean', '公开镜像无私有文件（一票否决）', 'veto', 'UNMEASURED',
            veto=True, observed=None, threshold='findings == 0',
            detail='尚未接入本次公开镜像脱敏扫描结果。',
        ))
    else:
        clean = bool(mirror.get('clean')) and int(mirror.get('findings_count') or 0) == 0
        m1_checks.append(_check_row(
            'm1_public_mirror_privacy_clean', '公开镜像无私有文件（一票否决）', 'veto',
            'PASS' if clean else 'FAIL', veto=True,
            observed=str(int(mirror.get('findings_count') or 0)), threshold='findings == 0',
            detail='公开镜像隐私扫描通过。' if clean else '公开镜像存在私有文件或敏感项，触发一票否决。',
        ))

    if acc is None:
        m1_checks.append(_check_row(
            'm1_acceptance_closure', 'M1 验收闭环 ≥20/24 项', 'acceptance', 'UNMEASURED',
            veto=False, observed=None, threshold='>= 20/24', detail='未读取到验收索引。',
        ))
    else:
        m1_acc = int(acc.get('m1_accepted') or 0)
        m1_tot = int(acc.get('m1_total') or M1_ACCEPTANCE_TOTAL)
        m1_checks.append(_check_row(
            'm1_acceptance_closure', 'M1 验收闭环 ≥20/24 项', 'acceptance',
            'PASS' if m1_acc >= M1_ACCEPTANCE_TARGET else 'FAIL', veto=False,
            observed=f'{m1_acc}/{m1_tot}', threshold=f'>= {M1_ACCEPTANCE_TARGET}/{M1_ACCEPTANCE_TOTAL}',
            detail=f'当前 M1 已闭环 {m1_acc}/{m1_tot} 项。',
        ))

    if snap is None:
        m1_checks.append(_check_row(
            'm1_snapshot_zero_self_lock_7d', '连续 7 天 0 快照自锁', 'acceptance', 'UNMEASURED',
            veto=False, observed=None, threshold='0 self_lock_errors in 7d',
            detail='最近 7 天无店铺同步任务记录。',
        ))
    else:
        locks = int(snap.get('self_lock_errors_7d') or 0)
        m1_checks.append(_check_row(
            'm1_snapshot_zero_self_lock_7d', '连续 7 天 0 快照自锁', 'acceptance',
            'PASS' if locks == 0 else 'FAIL', veto=False,
            observed=str(locks), threshold='== 0',
            detail=f'最近 7 天共 {snap.get("jobs_7d", 0)} 次同步，快照自锁 {locks} 次。',
        ))

    # Real SKU + order + accrual + 0-blocker settlement reconciliation
    if k1['status'] == 'breached':
        m1_checks.append(_check_row(
            'm1_real_sku_settlement_loop', '≥1 SKU 上架 → ≥1 订单 → 实收对账闭环', 'unit_economics', 'FAIL',
            veto=False, observed='integrity_error', threshold='>=1 sku, >=1 order, reconciled',
            detail='2026 应计快照完整性校验失败。',
        ))
    elif writes['has_verified_listing_submission'] and order_count >= 1 and k1['status'] == 'measured' and settlement['accrual_snapshot_verified']:
        m1_checks.append(_check_row(
            'm1_real_sku_settlement_loop', '≥1 SKU 上架 → ≥1 订单 → 实收对账闭环', 'unit_economics', 'PASS',
            veto=False, observed=f'orders={order_count},batches={len(settlement["reconciled_batches"])}',
            threshold='>=1 sku, >=1 order, reconciled + accrual',
            detail='已验证单品上架回读、订单记录、2026 应计快照与结算对账闭环。',
        ))
    else:
        missing_parts = []
        if not writes['has_verified_listing_submission']:
            missing_parts.append('verified_listing_submission')
        if order_count < 1:
            missing_parts.append('orders_in_window')
        if not settlement['accrual_snapshot_verified']:
            missing_parts.append('accrual_snapshot')
        if k1['status'] != 'measured':
            missing_parts.append('reconciled_settlement')
        m1_checks.append(_check_row(
            'm1_real_sku_settlement_loop', '≥1 SKU 上架 → ≥1 订单 → 实收对账闭环', 'unit_economics', 'UNMEASURED',
            veto=False, observed=','.join(missing_parts), threshold='>=1 sku, >=1 order, reconciled + accrual',
            detail='尚缺闭环要素：' + '、'.join(missing_parts) + '。',
        ))

    if mcp_bytes is None:
        m1_checks.append(_check_row(
            'm1_mcp_payload_under_70kb', 'MCP 默认载荷 < 70 KiB', 'fulfillment_automation', 'UNMEASURED',
            veto=False, observed=None, threshold='< 71680 B', detail='未测得 MCP compact 载荷大小。',
        ))
    else:
        m1_checks.append(_check_row(
            'm1_mcp_payload_under_70kb', 'MCP 默认载荷 < 70 KiB', 'fulfillment_automation',
            'PASS' if mcp_bytes < MCP_COMPACT_BUDGET_BYTES else 'FAIL', veto=False,
            observed=f'{mcp_bytes} B', threshold=f'< {MCP_COMPACT_BUDGET_BYTES} B',
            detail=f'当前 compact MCP tools/list 载荷为 {mcp_bytes} 字节。',
        ))

    gate_m1 = _finalize_gate('M1', 'M1 放行（1 店 · 1–3 SKU · 图文试销）', m1_checks)

    # --- M2 Gate ---
    m2_checks: list[dict[str, Any]] = []
    if dups is None:
        m2_checks.append(_check_row(
            'm2_duplicate_external_actions_zero', '≥100 单期间重复外部动作 = 0（一票否决）', 'risk_red_line', 'UNMEASURED',
            veto=True, observed=None, threshold='== 0 (orders >= 100)', detail='无法读取外部写入审计表。',
        ))
    elif dups > 0:
        m2_checks.append(_check_row(
            'm2_duplicate_external_actions_zero', '≥100 单期间重复外部动作 = 0（一票否决）', 'risk_red_line', 'FAIL',
            veto=True, observed=f'dups={dups},orders={order_count}', threshold='== 0 (orders >= 100)',
            detail=f'检测到 {dups} 次重复外部动作，触发一票否决。',
        ))
    elif order_count < M2_MIN_ORDERS_FOR_ZERO_DUP:
        m2_checks.append(_check_row(
            'm2_duplicate_external_actions_zero', '≥100 单期间重复外部动作 = 0（一票否决）', 'risk_red_line', 'UNMEASURED',
            veto=True, observed=f'dups=0,orders={order_count}', threshold='== 0 (orders >= 100)',
            detail=f'重复外部动作为 0，但窗口订单数 {order_count} 尚未达到 100 单样本门槛。',
        ))
    else:
        m2_checks.append(_check_row(
            'm2_duplicate_external_actions_zero', '≥100 单期间重复外部动作 = 0（一票否决）', 'risk_red_line', 'PASS',
            veto=True, observed=f'dups=0,orders={order_count}', threshold='== 0 (orders >= 100)',
            detail=f'在 {order_count} 笔订单窗口内重复外部动作为 0。',
        ))

    if not dup_avail:
        m2_checks.append(_check_row(
            'm2_no_unknown_auto_replay', 'unknown 结果绝不被自动重发（一票否决）', 'veto', 'UNMEASURED',
            veto=True, observed=None, threshold='== 0', detail='无法读取外部写入审计表。',
        ))
    else:
        m2_checks.append(_check_row(
            'm2_no_unknown_auto_replay', 'unknown 结果绝不被自动重发（一票否决）', 'veto',
            'PASS' if unknown_replayed == 0 else 'FAIL', veto=True,
            observed=str(unknown_replayed), threshold='== 0',
            detail='未发现 unknown 未核对即重发事件。' if unknown_replayed == 0 else f'检测到 {unknown_replayed} 次 unknown 后重发，触发一票否决。',
        ))

    # 30d positive net contribution (+ one-vote veto if negative while advertising spend active)
    ad_spend_active = budget['active_advertising_spend_cny'] > _ZERO
    if k1['status'] == 'measured':
        all_pos = bool(k1['breakdown'].get('all_currencies_positive'))
        if all_pos:
            m2_checks.append(_check_row(
                'm2_net_contribution_positive_30d', '结算后真实净贡献 > 0（负贡献未停广告一票否决）', 'unit_economics', 'PASS',
                veto=False, observed=k1['value'] or 'all_positive', threshold='> 0',
                detail='窗口内全部已对账币种净贡献均为正。',
            ))
        else:
            m2_checks.append(_check_row(
                'm2_net_contribution_positive_30d', '结算后真实净贡献 > 0（负贡献未停广告一票否决）', 'unit_economics', 'FAIL',
                veto=ad_spend_active, observed=k1['value'] or 'non_positive', threshold='> 0',
                detail='真实净贡献 <= 0 且仍存在活跃广告预算消耗，触发一票否决。'
                if ad_spend_active else '已对账真实净贡献 <= 0，须暂停扩量并复盘。',
            ))
    elif k1['status'] == 'breached':
        m2_checks.append(_check_row(
            'm2_net_contribution_positive_30d', '结算后真实净贡献 > 0', 'unit_economics', 'FAIL',
            veto=False, observed='integrity_error', threshold='> 0', detail='应计快照完整性校验失败。',
        ))
    else:
        m2_checks.append(_check_row(
            'm2_net_contribution_positive_30d', '结算后真实净贡献 > 0', 'unit_economics', 'UNMEASURED',
            veto=False, observed=None, threshold='> 0', detail='尚无完整对账的真实净贡献记录。',
        ))

    # Zero unbudgeted spend
    within_cap = k2['breakdown'].get('within_budget_cap')
    if within_cap is None:
        m2_checks.append(_check_row(
            'm2_zero_unbudgeted_spend', '0 笔无预算/超上限支出', 'risk_red_line', 'UNMEASURED',
            veto=False, observed=None, threshold='configured & over_cap == 0',
            detail='尚未配置共享累计预算策略。',
        ))
    else:
        m2_checks.append(_check_row(
            'm2_zero_unbudgeted_spend', '0 笔无预算/超上限支出', 'risk_red_line',
            'PASS' if within_cap else 'FAIL', veto=False,
            observed=f'over_cap={k2["breakdown"]["budget_over_cap_cny"]}',
            threshold='over_cap == 0 & over_reservation == 0',
            detail='预算占用与实付均在上限内。' if within_cap else '存在超预算上限或超预占支出。',
        ))

    if acc is None:
        m2_checks.append(_check_row(
            'm2_acceptance_closure', 'M1+M2 验收闭环 32/32 项', 'acceptance', 'UNMEASURED',
            veto=False, observed=None, threshold='>= 32/32', detail='未读取到验收索引。',
        ))
    else:
        m2_acc = int(acc.get('m1_m2_accepted') or 0)
        m2_tot = int(acc.get('m1_m2_total') or M2_ACCEPTANCE_TARGET)
        m2_checks.append(_check_row(
            'm2_acceptance_closure', 'M1+M2 验收闭环 32/32 项', 'acceptance',
            'PASS' if m2_acc >= M2_ACCEPTANCE_TARGET else 'FAIL', veto=False,
            observed=f'{m2_acc}/{m2_tot}', threshold=f'>= {M2_ACCEPTANCE_TARGET}/{M2_ACCEPTANCE_TARGET}',
            detail=f'当前 M1+M2 已闭环 {m2_acc}/{m2_tot} 项。',
        ))

    if restore is None:
        m2_checks.append(_check_row(
            'm2_restore_drill_verified', '备份恢复演练通过（O01）', 'acceptance', 'UNMEASURED',
            veto=False, observed=None, threshold='passed within 7d', detail='尚无备份恢复演练记录。',
        ))
    elif restore.get('status') != 'passed':
        m2_checks.append(_check_row(
            'm2_restore_drill_verified', '备份恢复演练通过（O01）', 'acceptance', 'FAIL',
            veto=False, observed=str(restore.get('status')), threshold='passed within 7d',
            detail=f'最近一次恢复演练未通过（{restore.get("status")}）。',
        ))
    elif restore.get('age_days') is None:
        m2_checks.append(_check_row(
            'm2_restore_drill_verified', '备份恢复演练通过（O01）', 'acceptance', 'UNMEASURED',
            veto=False, observed='passed_missing_recorded_at', threshold='passed within 7d',
            detail='恢复演练记录缺少 recorded_at 时间戳，无法验证 7 天时效。',
        ))
    elif restore['age_days'] <= 7.0:
        m2_checks.append(_check_row(
            'm2_restore_drill_verified', '备份恢复演练通过（O01）', 'acceptance', 'PASS',
            veto=False, observed=f'passed ({restore["age_days"]:.1f}d)', threshold='passed within 7d',
            detail='最近 7 天内备份恢复演练通过。',
        ))
    else:
        m2_checks.append(_check_row(
            'm2_restore_drill_verified', '备份恢复演练通过（O01）', 'acceptance', 'FAIL',
            veto=False, observed=f'stale ({restore["age_days"]:.1f}d)', threshold='passed within 7d',
            detail=f'最近一次恢复演练距今 {restore["age_days"]:.1f} 天，已超过 7 天时效。',
        ))

    # Fulfillment on-time >= 95%
    ot_val = _opt_dec(k7['value']) if k7['status'] == 'measured' else None
    if ot_val is None:
        m2_checks.append(_check_row(
            'm2_fulfillment_on_time_95', '准时交寄率 ≥ 95%', 'fulfillment_automation', 'UNMEASURED',
            veto=False, observed=None, threshold='>= 0.95', detail='尚无完整履约交寄时效样本。',
        ))
    else:
        m2_checks.append(_check_row(
            'm2_fulfillment_on_time_95', '准时交寄率 ≥ 95%', 'fulfillment_automation',
            'PASS' if ot_val >= M2_ON_TIME_FLOOR else 'FAIL', veto=False,
            observed=_q4(ot_val), threshold='>= 0.9500',
            detail=f'窗口内准时交寄率为 {_q4(ot_val)}。',
        ))

    # MTTD P50 <= 30 min
    mttd_p50_val = _opt_dec(k6['breakdown'].get('mttd_p50_minutes'))
    if mttd_p50_val is None:
        m2_checks.append(_check_row(
            'm2_mttd_under_30m', '异常 MTTD（P50）≤ 30 分钟', 'fulfillment_automation', 'UNMEASURED',
            veto=False, observed=None, threshold='<= 30.00 min', detail='窗口内尚无 ops_alerts 发现耗时样本。',
        ))
    else:
        m2_checks.append(_check_row(
            'm2_mttd_under_30m', '异常 MTTD（P50）≤ 30 分钟', 'fulfillment_automation',
            'PASS' if mttd_p50_val <= M2_MTTD_CEILING_MINUTES else 'FAIL', veto=False,
            observed=f'{_q2(mttd_p50_val)} min', threshold='<= 30.00 min',
            detail=f'异常发现 P50 耗时 {_q2(mttd_p50_val)} 分钟。',
        ))

    # Human decisions per 100 shipments <= 30
    hd_val = _opt_dec(k4['value']) if k4['status'] == 'measured' else None
    if hd_val is None:
        m2_checks.append(_check_row(
            'm2_human_decisions_le_30', '每百单人工决策 ≤ 30 次', 'fulfillment_automation', 'UNMEASURED',
            veto=False, observed=None, threshold='<= 30.00', detail='窗口内尚无有效发货单分母。',
        ))
    else:
        m2_checks.append(_check_row(
            'm2_human_decisions_le_30', '每百单人工决策 ≤ 30 次', 'fulfillment_automation',
            'PASS' if hd_val <= M2_HUMAN_DECISIONS_CEILING else 'FAIL', veto=False,
            observed=_q2(hd_val), threshold='<= 30.00',
            detail=f'每百单人工决策 {_q2(hd_val)} 次。',
        ))

    # AI cost <= 2% GMV (exact same-currency ratio; never mix currencies or hide partial cost gaps)
    ai_ratios = k8['breakdown'].get('ai_cost_to_gmv_by_currency') or {}
    partial_ai_cost = bool(k8['breakdown'].get('partial_cost_coverage'))
    if not ai_ratios:
        m2_checks.append(_check_row(
            'm2_ai_cost_le_2pct_gmv', 'AI 成本 ≤ 2% GMV', 'fulfillment_automation', 'UNMEASURED',
            veto=False, observed=None, threshold='<= 0.0200',
            detail='缺少同币种 AI 账单金额与订单 GMV 对照数据。',
        ))
    else:
        parsed_ratios = [Decimal(v) for v in ai_ratios.values()]
        worst_ratio = max(parsed_ratios)
        if worst_ratio > M2_AI_COST_GMV_CEILING:
            m2_checks.append(_check_row(
                'm2_ai_cost_le_2pct_gmv', 'AI 成本 ≤ 2% GMV', 'fulfillment_automation', 'FAIL',
                veto=False, observed=_q4(worst_ratio), threshold='<= 0.0200',
                detail=f'最高单币种 AI 成本占 GMV 比例为 {_q4(worst_ratio)}，已超出 2% 上限。',
            ))
        elif partial_ai_cost:
            m2_checks.append(_check_row(
                'm2_ai_cost_le_2pct_gmv', 'AI 成本 ≤ 2% GMV', 'fulfillment_automation', 'UNMEASURED',
                veto=False, observed=_q4(worst_ratio), threshold='<= 0.0200 (full cost coverage)',
                detail='部分用量回执缺少明确金额，无法凭部分成本判定 AI 成本达标。',
            ))
        else:
            m2_checks.append(_check_row(
                'm2_ai_cost_le_2pct_gmv', 'AI 成本 ≤ 2% GMV', 'fulfillment_automation', 'PASS',
                veto=False, observed=_q4(worst_ratio), threshold='<= 0.0200',
                detail=f'最高单币种 AI 成本占 GMV 比例为 {_q4(worst_ratio)}。',
            ))

    gate_m2 = _finalize_gate('M2', 'M2 放行（10–30 SKU · 共享预算 · 飞书审批）', m2_checks)

    # --- M3 Gate ---
    m3_checks: list[dict[str, Any]] = []
    if dups is None:
        m3_checks.append(_check_row(
            'm3_duplicate_external_actions_zero', '并发下重复外部动作 = 0（一票否决）', 'risk_red_line', 'UNMEASURED',
            veto=True, observed=None, threshold='== 0', detail='无法读取外部写入审计表。',
        ))
    else:
        m3_checks.append(_check_row(
            'm3_duplicate_external_actions_zero', '并发下重复外部动作 = 0（一票否决）', 'risk_red_line',
            'PASS' if dups == 0 else 'FAIL', veto=True, observed=str(dups), threshold='== 0',
            detail='重复外部动作为 0。' if dups == 0 else f'检测到 {dups} 次重复外部动作，触发一票否决。',
        ))

    # Remote auth / O04 veto
    o04_accepted = bool(acc and acc.get('o04_accepted'))
    exposed_unauthed = bool(remote and remote.get('public_exposed_without_auth'))
    if exposed_unauthed and not o04_accepted:
        m3_checks.append(_check_row(
            'm3_remote_auth_verified', '跨网 TLS 与远程鉴权/撤权通过（O04 · 一票否决）', 'veto', 'FAIL',
            veto=True, observed='exposed_without_o04', threshold='O04 accepted & team grants verified',
            detail='未通过远程鉴权（O04）即存在公网暴露风险，触发一票否决。',
        ))
    elif o04_accepted and remote and int(remote.get('active_grants') or 0) > 0:
        m3_checks.append(_check_row(
            'm3_remote_auth_verified', '跨网 TLS 与远程鉴权/撤权通过（O04 · 一票否决）', 'veto', 'PASS',
            veto=True, observed=f'o04=accepted,grants={remote["active_grants"]}',
            threshold='O04 accepted & active_grants > 0',
            detail='O04 远程鉴权已验收且团队权限表有效。',
        ))
    else:
        m3_checks.append(_check_row(
            'm3_remote_auth_verified', '跨网 TLS 与远程鉴权/撤权通过（O04 · 一票否决）', 'veto', 'UNMEASURED',
            veto=True, observed='o04_pending', threshold='O04 accepted & active_grants > 0',
            detail='尚未完成 O04 跨网 TLS 与飞书 SSO/撤权签收。',
        ))

    # Off-host restore drill / O01 veto (strict freshness + non-null age_days)
    o01_accepted = bool(acc and acc.get('o01_accepted'))
    restore_failed = bool(restore and restore.get('status') not in ('passed', None))
    restore_fresh = bool(
        restore
        and restore.get('status') == 'passed'
        and restore.get('age_days') is not None
        and restore['age_days'] <= 7.0
    )
    if restore_failed:
        m3_checks.append(_check_row(
            'm3_offhost_restore_drill_verified', '异机全量恢复演练通过（O01 · 一票否决）', 'veto', 'FAIL',
            veto=True, observed=str(restore.get('status')), threshold='O01 accepted & drill passed within 7d',
            detail='最近一次恢复演练失败，触发一票否决。',
        ))
    elif o01_accepted and restore_fresh:
        m3_checks.append(_check_row(
            'm3_offhost_restore_drill_verified', '异机全量恢复演练通过（O01 · 一票否决）', 'veto', 'PASS',
            veto=True, observed=f'o01=accepted,drill=passed ({restore["age_days"]:.1f}d)',
            threshold='O01 accepted & drill passed within 7d',
            detail='O01 恢复验收与 7 天内恢复演练均已通过。',
        ))
    else:
        obs_label = (
            'missing_recorded_at'
            if (restore and restore.get('status') == 'passed' and restore.get('age_days') is None)
            else f'stale ({restore["age_days"]:.1f}d)'
            if (restore and restore.get('status') == 'passed' and restore.get('age_days') is not None and restore['age_days'] > 7.0)
            else 'pending'
        )
        m3_checks.append(_check_row(
            'm3_offhost_restore_drill_verified', '异机全量恢复演练通过（O01 · 一票否决）', 'veto', 'UNMEASURED',
            veto=True, observed=obs_label, threshold='O01 accepted & drill passed within 7d',
            detail='尚缺 7 天内有效时间戳的恢复演练或 O01 异机恢复闭环记录。',
        ))

    # Positive net contribution + within cash cap
    if k1['status'] == 'measured' and within_cap is not None:
        ok_econ = bool(k1['breakdown'].get('all_currencies_positive')) and bool(within_cap)
        m3_checks.append(_check_row(
            'm3_net_contribution_positive_within_cash_cap', '整体净贡献为正且资金占用在上限内', 'unit_economics',
            'PASS' if ok_econ else 'FAIL', veto=False,
            observed=f'positive={k1["breakdown"]["all_currencies_positive"]},within_cap={within_cap}',
            threshold='net_contribution > 0 & within_cap',
            detail='净贡献为正且资金占用在预算上限内。' if ok_econ else '净贡献非正或资金占用超出上限。',
        ))
    else:
        m3_checks.append(_check_row(
            'm3_net_contribution_positive_within_cash_cap', '整体净贡献为正且资金占用在上限内', 'unit_economics',
            'UNMEASURED', veto=False, observed=None, threshold='net_contribution > 0 & within_cap',
            detail='缺少已对账净贡献或预算上限配置。',
        ))

    # Fulfillment on-time >= 98%
    if ot_val is None:
        m3_checks.append(_check_row(
            'm3_fulfillment_on_time_98', '准时交寄率 ≥ 98%', 'fulfillment_automation', 'UNMEASURED',
            veto=False, observed=None, threshold='>= 0.9800', detail='尚无完整履约交寄时效样本。',
        ))
    else:
        m3_checks.append(_check_row(
            'm3_fulfillment_on_time_98', '准时交寄率 ≥ 98%', 'fulfillment_automation',
            'PASS' if ot_val >= M3_ON_TIME_FLOOR else 'FAIL', veto=False,
            observed=_q4(ot_val), threshold='>= 0.9800', detail=f'窗口内准时交寄率为 {_q4(ot_val)}。',
        ))

    # Human decisions per 100 shipments <= 10
    if hd_val is None:
        m3_checks.append(_check_row(
            'm3_human_decisions_le_10', '每百单人工决策 ≤ 10 次', 'fulfillment_automation', 'UNMEASURED',
            veto=False, observed=None, threshold='<= 10.00', detail='窗口内尚无有效发货单分母。',
        ))
    else:
        m3_checks.append(_check_row(
            'm3_human_decisions_le_10', '每百单人工决策 ≤ 10 次', 'fulfillment_automation',
            'PASS' if hd_val <= M3_HUMAN_DECISIONS_CEILING else 'FAIL', veto=False,
            observed=_q2(hd_val), threshold='<= 10.00', detail=f'每百单人工决策 {_q2(hd_val)} 次。',
        ))

    # Automation rate >= 85%
    auto_val = _opt_dec(k3['value']) if k3['status'] == 'measured' else None
    if auto_val is None:
        m3_checks.append(_check_row(
            'm3_automation_rate_ge_85', '日常授权内自动化率 ≥ 85%', 'fulfillment_automation', 'UNMEASURED',
            veto=False, observed=None, threshold='>= 0.8500', detail='窗口内尚无可执行自动化样本。',
        ))
    else:
        m3_checks.append(_check_row(
            'm3_automation_rate_ge_85', '日常授权内自动化率 ≥ 85%', 'fulfillment_automation',
            'PASS' if auto_val >= M3_AUTOMATION_FLOOR else 'FAIL', veto=False,
            observed=_q4(auto_val), threshold='>= 0.8500', detail=f'窗口内自动化率为 {_q4(auto_val)}。',
        ))

    gate_m3 = _finalize_gate('M3', 'M3 放行（多店 / 第二平台 / 多人团队）', m3_checks)
    return [gate_m1, gate_m2, gate_m3]


# ---------------------------------------------------------------------------
# Public API & Wave 2 MCP Entrypoints
# ---------------------------------------------------------------------------

def evaluate_north_star_scorecard(
    service: Any = None,
    *,
    window_days: int = 30,
    as_of: str | None = None,
    mode: str = 'live',
    platform: str | None = None,
    market: str | None = None,
    store_ref: str | None = None,
    readers: Mapping[str, Callable[..., Any]] | None = None,
) -> dict[str, Any]:
    """Compute the 8 North-Star KPIs and M1/M2/M3 Go/No-Go scorecard (strictly read-only)."""
    if type(window_days) is not int or not 1 <= window_days <= 365:
        raise ValueError('north_star_invalid_window_days')
    if type(mode) is not str or mode not in VALID_MODES:
        raise ValueError('north_star_invalid_mode')
    if as_of is None:
        end_dt = datetime.now(timezone.utc)
    else:
        if type(as_of) is not str or len(as_of) > 64 or _CONTROL_RE.search(as_of):
            raise ValueError('north_star_invalid_as_of')
        parsed_as_of = _parse_iso_dt(as_of)
        if parsed_as_of is None:
            raise ValueError('north_star_invalid_as_of')
        end_dt = parsed_as_of

    plat = _clean_opt_text(platform, 'platform', 40)
    if plat is not None:
        plat = plat.lower()
    mkt = _clean_opt_text(market, 'market', 16)
    if mkt is not None:
        mkt = mkt.upper()
    sref = _clean_opt_text(store_ref, 'store_ref', 120)

    start_dt = end_dt - timedelta(days=window_days)
    window = {
        'days': window_days,
        'start': start_dt.isoformat(),
        'end': end_dt.isoformat(),
    }

    r = dict(readers or {})
    orders = (
        r['collect_orders_and_shipments']()
        if 'collect_orders_and_shipments' in r
        else _collect_orders_and_shipments(
            service, mode=mode, start=start_dt, end=end_dt,
            platform=plat, market=mkt, store_ref=sref,
        )
    )
    settlement = (
        r['collect_settlement_state']()
        if 'collect_settlement_state' in r
        else _collect_settlement_state(
            service, mode=mode, start=start_dt, end=end_dt,
            platform=plat, market=mkt, store_ref=sref,
        )
    )
    budget = (
        r['collect_budget_state']()
        if 'collect_budget_state' in r
        else _collect_budget_state(service, mode=mode)
    )
    auto = (
        r['collect_automation_and_decisions']()
        if 'collect_automation_and_decisions' in r
        else _collect_automation_and_decisions(service, mode=mode, start=start_dt, end=end_dt)
    )
    writes = (
        r['collect_external_write_integrity']()
        if 'collect_external_write_integrity' in r
        else _collect_external_write_integrity(service, mode=mode, start=start_dt, end=end_dt)
    )
    ops = (
        r['collect_ops_mttd_mttr']()
        if 'collect_ops_mttd_mttr' in r
        else _collect_ops_mttd_mttr(
            service, mode=mode, start=start_dt, end=end_dt,
            platform=plat, market=mkt, store_ref=sref,
        )
    )
    ai = (
        r['collect_ai_usage']()
        if 'collect_ai_usage' in r
        else _collect_ai_usage(service, mode=mode, start=start_dt, end=end_dt)
    )
    gov = _collect_governance_signals(service, as_of=end_dt, readers=r)

    kpis = [
        _eval_kpi_1(settlement, window),
        _eval_kpi_2(budget, settlement, window),
        _eval_kpi_3(auto, window),
        _eval_kpi_4(auto, orders, window),
        _eval_kpi_5(writes, window),
        _eval_kpi_6(ops, window),
        _eval_kpi_7(orders, settlement, as_of=end_dt, window=window),
        _eval_kpi_8(ai, orders, window),
    ]
    kpis_by_id = {k['id']: k for k in kpis}
    gates = _evaluate_gates(
        kpis_by_id=kpis_by_id,
        orders=orders,
        settlement=settlement,
        budget=budget,
        writes=writes,
        gov=gov,
    )

    highest_go: str | None = None
    for gate in gates:
        if gate['status'] == 'GO':
            highest_go = gate['stage']
        else:
            break

    kpis_measured = sum(1 for k in kpis if k['status'] == 'measured')
    kpis_unmeasured = sum(1 for k in kpis if k['status'] == 'unmeasured')
    kpis_breached = sum(1 for k in kpis if k['status'] == 'breached')
    hard_red_line_breached = any(k['red_line'] and k['status'] == 'breached' for k in kpis) or any(
        g['veto_triggered'] for g in gates
    )

    return {
        'schema': SCHEMA,
        'mode': mode,
        'window': window,
        'filters': {'platform': plat, 'market': mkt, 'store_ref': sref},
        'kpis': kpis,
        'gates': gates,
        'summary': {
            'kpis_total': KPI_TOTAL,
            'kpis_measured': kpis_measured,
            'kpis_unmeasured': kpis_unmeasured,
            'kpis_breached': kpis_breached,
            'highest_go_stage': highest_go,
            'hard_red_line_breached': hard_red_line_breached,
            'duplicate_external_actions': writes['duplicate_external_actions'] if writes['available'] else None,
            'open_unknown_writes': writes['open_unknown_writes'] if writes['available'] else None,
        },
        'read_only': True,
        'currency_conversion': False,
        'external_execution_allowed': False,
        'auto_executed': False,
    }


def invoke(service: Any, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """Dispatch Wave 2 MCP/service read-only calls for the North-Star scorecard."""
    if name != 'commerce_north_star_scorecard_get':
        raise ValueError('unknown_north_star_tool')
    payload = {} if args is None else args
    if type(payload) is not dict or set(payload) - _ALLOWED_ARGS:
        raise ValueError('invalid_arguments')
    return evaluate_north_star_scorecard(
        service,
        window_days=payload.get('window_days', 30),
        as_of=payload.get('as_of'),
        mode=payload.get('mode', 'live'),
        platform=payload.get('platform'),
        market=payload.get('market'),
        store_ref=payload.get('store_ref'),
    )


class NorthStarScorecard:
    """Service-bound read-only adapter for ``commerce_north_star_scorecard_get``."""

    def __init__(self, service: Any):
        self.service = service

    def get(self, **kwargs: Any) -> dict[str, Any]:
        return evaluate_north_star_scorecard(self.service, **kwargs)

    def invoke(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        return invoke(self.service, name, args)
