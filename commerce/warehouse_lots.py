"""Multi-warehouse lot/FIFO landed-cost ledger and inbound shipments manager.

Tracks procurement batches (origin staging through overseas 3PL / FBA / FBT /
Mercado FULL / Ozon OGL/FBP), atomic split head-haul inbound shipments with
per-unit freight & duty proration, exact-Decimal FIFO landed-cost allocation,
and read-only inventory health / safety-stock alerts.

Design invariants:
- Exact ``Decimal`` arithmetic for all unit costs, totals, prorations, values,
  and days-of-supply calculations; Python ``float``, ``bool``, ``NaN``,
  ``Infinity``, and negative costs are rejected fail-closed.
- Never fabricates missing cost components as ``0``: if any of
  ``unit_purchase_cost``, ``unit_freight_cost``, ``unit_duty_cost``, or
  ``unit_prep_cost`` is ``None``, ``landed_unit_cost`` stays ``None`` with
  ``landed_cost_status='incomplete'`` and explicit ``missing_cost_fields``.
- Never mixes currencies silently across lots, shipments, or FIFO rollups;
  multi-currency summaries emit ``cost_currency='MULTI_CURRENCY'`` with
  ``by_currency`` exact decimals and ``None`` aggregated totals.
- Never fabricates daily sales velocity: when velocity is absent, inventory
  health reports ``health_status='unmeasured'``, ``days_of_supply=None``, and
  ``unmeasured_reason='daily_sales_velocity_missing'``.
- Rejects deferred Southeast Asia (``sea_deferred``) markets fail-closed.
- Every write runs atomically inside ``Core.atomic()`` (``BEGIN IMMEDIATE``)
  with strict ``confirmed is True``, ``idempotency_key`` replay/conflict
  protection, and optimistic concurrency (``expected_record_sha256``).
- Strictly read-only queries perform zero SQLite writes; zero external network
  calls (``external_execution_allowed`` is always ``False``).
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hmac
import json
import re
import threading
from typing import Any, Mapping

from business_workflows.store import digest, encoded
import market_profiles
import order_imports

SCHEMA_GET = 'commerce-warehouse-lots-get-v1'
SCHEMA_LOT_UPSERT = 'commerce-warehouse-lot-upsert-v1'
SCHEMA_SHIPMENT_UPSERT = 'commerce-inbound-shipment-upsert-v1'
SCHEMA_FIFO_ALLOC = 'commerce-warehouse-fifo-allocation-v1'

WAREHOUSE_TYPES: tuple[str, ...] = (
    'cn_staging',
    'us_3pl',
    'fba',
    'fbt',
    'ml_full',
    'eu_3pl',
    'mena_3pl',
    'ozon_ogl',
    'ozon_fbp',
)
WAREHOUSE_TYPE_SET = frozenset(WAREHOUSE_TYPES)

SHIPMENT_STATUSES: tuple[str, ...] = ('planned', 'in_transit', 'received', 'cancelled')
SHIPMENT_STATUS_SET = frozenset(SHIPMENT_STATUSES)
TERMINAL_SHIPMENT_STATUSES = frozenset({'received', 'cancelled'})

FBA_LOW_INVENTORY_THRESHOLD_DAYS = 28
_FBA_THRESHOLD_DEC = Decimal(str(FBA_LOW_INVENTORY_THRESHOLD_DAYS))
_COST_QUANT = Decimal('0.0001')
_DAYS_QUANT = Decimal('0.01')
_ZERO = Decimal('0')
_MAX_MONEY = Decimal('1000000000000')
_MAX_VELOCITY = Decimal('10000000')
_MAX_QTY = 10_000_000
_MAX_TRANSIT_DAYS = 365
_MAX_LIMIT = 500
_MAX_VELOCITY_MAP = 100

_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_ID_RE = re.compile(r'^[A-Za-z0-9._:-]{2,80}$')
_WH_CODE_RE = re.compile(r'^[A-Za-z0-9._:-]{2,64}$')
_SKU_RE = re.compile(r'^[A-Za-z0-9._:/-]{1,128}$')
_CURRENCY_RE = re.compile(r'^[A-Z]{3}$')
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_PLAIN_DECIMAL_RE = re.compile(r'^[+-]?\d+(?:\.\d+)?$')

ALLOWED_CURRENCIES = frozenset(order_imports.CURRENCIES)
ACTIVE_MARKETS = frozenset(m for m in market_profiles.MARKETS if m != 'sea_deferred')

WAREHOUSE_TYPE_MARKETS: dict[str, frozenset[str]] = {
    'cn_staging': ACTIVE_MARKETS | {'cn_origin'},
    'us_3pl': frozenset({'amazon_us', 'tiktok_us'}),
    'fba': frozenset({'amazon_us', 'amazon_eu', 'amazon_me'}),
    'fbt': frozenset({'tiktok_us', 'tiktok_eu', 'tiktok_me'}),
    'ml_full': frozenset({'mercado_mx', 'mercado_br', 'mercado_cl', 'mercado_co'}),
    'eu_3pl': frozenset({'amazon_eu', 'tiktok_eu'}),
    'mena_3pl': frozenset({'amazon_me', 'tiktok_me'}),
    'ozon_ogl': frozenset({'ozon_ru'}),
    'ozon_fbp': frozenset({'ozon_ru'}),
}

READ_ONLY = frozenset({'commerce_warehouse_lots_get'})

MCP_ANNOTATIONS: dict[str, dict[str, bool]] = {
    'commerce_warehouse_lots_get': {
        'readOnlyHint': True,
        'destructiveHint': False,
        'openWorldHint': False,
    },
    'commerce_warehouse_lot_upsert': {
        'readOnlyHint': False,
        'destructiveHint': False,
        'openWorldHint': False,
    },
    'commerce_inbound_shipment_upsert': {
        'readOnlyHint': False,
        'destructiveHint': False,
        'openWorldHint': False,
    },
}

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_warehouse_lots_get',
        'description': (
            '只读查询多仓批次台账、在途头程货件、FIFO 精确到岸成本汇总与安全库存/Amazon FBA 28天低库存风险预警；'
            '绝不虚构日销速率或缺失成本，零写库'
        ),
        'read_only': True,
        'destructive': False,
        'open_world': False,
        'method': 'get_report',
        'input_schema': {
            'type': 'object',
            'properties': {
                'canonical_sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'market_id': {'type': 'string', 'minLength': 2, 'maxLength': 64},
                'warehouse_code': {'type': 'string', 'minLength': 2, 'maxLength': 64},
                'warehouse_type': {'type': 'string', 'enum': list(WAREHOUSE_TYPES)},
                'include_shipments': {'type': 'boolean'},
                'include_empty_lots': {'type': 'boolean'},
                'daily_sales_velocity': {'type': 'string', 'minLength': 1, 'maxLength': 32},
                'velocity_by_sku': {'type': 'object'},
                'fifo_preview_sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'fifo_preview_qty': {'type': 'integer', 'minimum': 1, 'maximum': _MAX_QTY},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': _MAX_LIMIT},
            },
            'required': [],
            'additionalProperties': False,
        },
        'annotations': dict(MCP_ANNOTATIONS['commerce_warehouse_lots_get']),
    },
    {
        'name': 'commerce_warehouse_lot_upsert',
        'description': (
            '经明确确认（confirmed=true）按幂等键与乐观锁写入或更新仓库采购批次及精确 Decimal 成本；'
            '仅更新本地台账，不执行外部平台写操作'
        ),
        'read_only': False,
        'destructive': False,
        'open_world': False,
        'method': 'upsert_lot',
        'input_schema': {
            'type': 'object',
            'properties': {
                'lot_id': {'type': 'string', 'minLength': 2, 'maxLength': 80},
                'canonical_sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'warehouse_code': {'type': 'string', 'minLength': 2, 'maxLength': 64},
                'warehouse_type': {'type': 'string', 'enum': list(WAREHOUSE_TYPES)},
                'market_id': {'type': 'string', 'minLength': 2, 'maxLength': 64},
                'qty_received': {'type': 'integer', 'minimum': 1, 'maximum': _MAX_QTY},
                'qty_available': {'type': 'integer', 'minimum': 0, 'maximum': _MAX_QTY},
                'unit_purchase_cost': {'type': 'string', 'minLength': 1, 'maxLength': 32},
                'unit_freight_cost': {'type': 'string', 'minLength': 1, 'maxLength': 32},
                'unit_duty_cost': {'type': 'string', 'minLength': 1, 'maxLength': 32},
                'unit_prep_cost': {'type': 'string', 'minLength': 1, 'maxLength': 32},
                'cost_currency': {'type': 'string', 'pattern': r'^[A-Z]{3}$'},
                'received_at': {'type': 'string', 'minLength': 10, 'maxLength': 40},
                'notes': {'type': 'string', 'maxLength': 500},
                'expected_record_sha256': {'type': 'string', 'pattern': r'^[0-9a-f]{64}$'},
                'confirmed': {'type': 'boolean'},
                'idempotency_key': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'actor': {'type': 'string', 'minLength': 1, 'maxLength': 80},
            },
            'required': [
                'canonical_sku',
                'warehouse_code',
                'warehouse_type',
                'market_id',
                'qty_received',
                'cost_currency',
                'received_at',
                'confirmed',
                'idempotency_key',
            ],
            'additionalProperties': False,
        },
        'annotations': dict(MCP_ANNOTATIONS['commerce_warehouse_lot_upsert']),
    },
    {
        'name': 'commerce_inbound_shipment_upsert',
        'description': (
            '经明确确认（confirmed=true）创建、更新、取消或签收拆分头程入仓货件；'
            '创建时原子预留源批次库存，签收时按精确 Decimal 分摊头程运费与关税并生成目的仓批次'
        ),
        'read_only': False,
        'destructive': False,
        'open_world': False,
        'method': 'upsert_shipment',
        'input_schema': {
            'type': 'object',
            'properties': {
                'shipment_id': {'type': 'string', 'minLength': 2, 'maxLength': 80},
                'source_lot_id': {'type': 'string', 'minLength': 2, 'maxLength': 80},
                'canonical_sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'dest_warehouse_code': {'type': 'string', 'minLength': 2, 'maxLength': 64},
                'dest_warehouse_type': {'type': 'string', 'enum': list(WAREHOUSE_TYPES)},
                'dest_market_id': {'type': 'string', 'minLength': 2, 'maxLength': 64},
                'dest_lot_id': {'type': 'string', 'minLength': 2, 'maxLength': 80},
                'qty_shipped': {'type': 'integer', 'minimum': 1, 'maximum': _MAX_QTY},
                'freight_total': {'type': 'string', 'minLength': 1, 'maxLength': 32},
                'duty_total': {'type': 'string', 'minLength': 1, 'maxLength': 32},
                'cost_currency': {'type': 'string', 'pattern': r'^[A-Z]{3}$'},
                'transit_days_est': {'type': 'integer', 'minimum': 1, 'maximum': _MAX_TRANSIT_DAYS},
                'status': {'type': 'string', 'enum': list(SHIPMENT_STATUSES)},
                'dispatched_at': {'type': 'string', 'minLength': 10, 'maxLength': 40},
                'eta_at': {'type': 'string', 'minLength': 10, 'maxLength': 40},
                'received_at': {'type': 'string', 'minLength': 10, 'maxLength': 40},
                'notes': {'type': 'string', 'maxLength': 500},
                'expected_record_sha256': {'type': 'string', 'pattern': r'^[0-9a-f]{64}$'},
                'confirmed': {'type': 'boolean'},
                'idempotency_key': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'actor': {'type': 'string', 'minLength': 1, 'maxLength': 80},
            },
            'required': [
                'source_lot_id',
                'canonical_sku',
                'dest_warehouse_code',
                'dest_warehouse_type',
                'dest_market_id',
                'qty_shipped',
                'cost_currency',
                'status',
                'confirmed',
                'idempotency_key',
            ],
            'additionalProperties': False,
        },
        'annotations': dict(MCP_ANNOTATIONS['commerce_inbound_shipment_upsert']),
    },
)


def definitions(schema=None, string=None):
    """Return service.TOOLS-compatible (name, description, input_schema) tuples."""
    out = []
    for spec in TOOL_SPECS:
        props = copy.deepcopy(spec['input_schema']['properties'])
        req = copy.deepcopy(spec['input_schema']['required'])
        built = schema(props, req) if callable(schema) else copy.deepcopy(spec['input_schema'])
        out.append((spec['name'], spec['description'], built))
    return out


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_text(value: Any, *, max_len: int, err: str, allow_empty: bool = False) -> str:
    if type(value) is not str or _CONTROL_RE.search(value):
        raise ValueError(err)
    cleaned = value.strip()
    if not cleaned:
        if allow_empty:
            return ''
        raise ValueError(err)
    if len(cleaned) > max_len:
        raise ValueError(err)
    return cleaned


def _validate_id(value: Any, *, err: str) -> str:
    cleaned = _clean_text(value, max_len=80, err=err)
    if not _ID_RE.fullmatch(cleaned):
        raise ValueError(err)
    return cleaned


def _validate_sku(value: Any) -> str:
    cleaned = _clean_text(value, max_len=128, err='invalid_canonical_sku')
    if not _SKU_RE.fullmatch(cleaned):
        raise ValueError('invalid_canonical_sku')
    return cleaned


def _validate_warehouse_code(value: Any, *, err: str = 'invalid_warehouse_code') -> str:
    cleaned = _clean_text(value, max_len=64, err=err)
    if not _WH_CODE_RE.fullmatch(cleaned):
        raise ValueError(err)
    return cleaned


def _validate_warehouse_type(value: Any, *, err: str = 'invalid_warehouse_type') -> str:
    cleaned = _clean_text(value, max_len=32, err=err).lower()
    if cleaned not in WAREHOUSE_TYPE_SET:
        raise ValueError(err)
    return cleaned


def _validate_market_id(value: Any, *, warehouse_type: str | None = None, err: str = 'invalid_market_id') -> str:
    cleaned = _clean_text(value, max_len=64, err=err).lower()
    if cleaned == 'sea_deferred':
        raise ValueError('market_deferred_sea_blocked')
    if cleaned != 'cn_origin' and cleaned not in ACTIVE_MARKETS:
        raise ValueError(f'unknown_market_id:{cleaned}')
    if warehouse_type is not None:
        allowed = WAREHOUSE_TYPE_MARKETS[warehouse_type]
        if cleaned not in allowed:
            raise ValueError('invalid_market_for_warehouse_type')
    elif cleaned == 'cn_origin':
        pass
    return cleaned


def _validate_currency(value: Any) -> str:
    cleaned = _clean_text(value, max_len=8, err='invalid_cost_currency').upper()
    if not _CURRENCY_RE.fullmatch(cleaned) or cleaned not in ALLOWED_CURRENCIES:
        raise ValueError('invalid_cost_currency')
    return cleaned


def _validate_sha256_opt(value: Any, *, err: str) -> str | None:
    if value is None or value == '':
        return None
    cleaned = _clean_text(value, max_len=64, err=err)
    if not _SHA256_RE.fullmatch(cleaned):
        raise ValueError(err)
    return cleaned


def _validate_qty(value: Any, *, minimum: int, err: str) -> int:
    if type(value) is not int or not (minimum <= value <= _MAX_QTY):
        raise ValueError(err)
    return value


def _validate_transit_days(value: Any) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not (1 <= value <= _MAX_TRANSIT_DAYS):
        raise ValueError('invalid_transit_days_est')
    return value


def _validate_limit(value: Any) -> int:
    if type(value) is not int or not (1 <= value <= _MAX_LIMIT):
        raise ValueError('invalid_limit')
    return value


def _parse_decimal(
    value: Any,
    *,
    allow_none: bool = True,
    allow_zero: bool = True,
    max_val: Decimal = _MAX_MONEY,
    quant: Decimal = _COST_QUANT,
    err: str = 'invalid_cost_value',
) -> Decimal | None:
    if value is None or (type(value) is str and value.strip() == ''):
        if allow_none:
            return None
        raise ValueError(err)
    if type(value) is bool or isinstance(value, float):
        raise ValueError(err)
    if isinstance(value, (int, Decimal)):
        if isinstance(value, Decimal) and not value.is_finite():
            raise ValueError(err)
        dec = Decimal(value) if isinstance(value, int) else value
    elif type(value) is str:
        if _CONTROL_RE.search(value):
            raise ValueError(err)
        raw = value.strip()
        if not _PLAIN_DECIMAL_RE.fullmatch(raw):
            raise ValueError(err)
        try:
            dec = Decimal(raw)
        except (InvalidOperation, ValueError):
            raise ValueError(err) from None
    else:
        raise ValueError(err)
    if not dec.is_finite():
        raise ValueError(err)
    if allow_zero:
        if dec < _ZERO:
            raise ValueError(err)
    else:
        if dec <= _ZERO:
            raise ValueError(err)
    if dec > max_val:
        raise ValueError(err)
    quantized = dec.quantize(quant, rounding=ROUND_HALF_UP)
    if not allow_zero and quantized <= _ZERO:
        raise ValueError(err)
    if quantized > max_val:
        raise ValueError(err)
    return quantized


def _fmt_dec(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value, 'f')


def _parse_timestamp_iso(value: Any, *, allow_none: bool, err: str) -> str | None:
    if value is None or (type(value) is str and value.strip() == ''):
        if allow_none:
            return None
        raise ValueError(err)
    cleaned = _clean_text(value, max_len=40, err=err)
    if _DATE_RE.fullmatch(cleaned):
        try:
            d = date.fromisoformat(cleaned)
        except ValueError:
            raise ValueError(err) from None
        return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).isoformat()
    try:
        dt = datetime.fromisoformat(cleaned.replace('Z', '+00:00'))
    except ValueError:
        raise ValueError(err) from None
    if dt.tzinfo is None:
        raise ValueError(err)
    return dt.astimezone(timezone.utc).isoformat()


def _compute_landed_cost(
    purchase: Decimal | None,
    freight: Decimal | None,
    duty: Decimal | None,
    prep: Decimal | None,
) -> tuple[Decimal | None, str, list[str]]:
    missing: list[str] = []
    if purchase is None:
        missing.append('unit_purchase_cost')
    if freight is None:
        missing.append('unit_freight_cost')
    if duty is None:
        missing.append('unit_duty_cost')
    if prep is None:
        missing.append('unit_prep_cost')
    if missing:
        return None, 'incomplete', missing
    assert purchase is not None and freight is not None and duty is not None and prep is not None
    total = (purchase + freight + duty + prep).quantize(_COST_QUANT, rounding=ROUND_HALF_UP)
    return total, 'complete', []


def _compute_lot_sha256(
    *,
    lot_id: str,
    canonical_sku: str,
    warehouse_code: str,
    warehouse_type: str,
    market_id: str,
    qty_received: int,
    qty_available: int,
    qty_reserved: int,
    unit_purchase_cost: str | None,
    unit_freight_cost: str | None,
    unit_duty_cost: str | None,
    unit_prep_cost: str | None,
    landed_unit_cost: str | None,
    cost_currency: str,
    source_shipment_id: str | None,
    received_at: str,
    notes: str,
    revision: int,
) -> str:
    return digest({
        'lot_id': lot_id,
        'canonical_sku': canonical_sku,
        'warehouse_code': warehouse_code,
        'warehouse_type': warehouse_type,
        'market_id': market_id,
        'qty_received': qty_received,
        'qty_available': qty_available,
        'qty_reserved': qty_reserved,
        'unit_purchase_cost': unit_purchase_cost,
        'unit_freight_cost': unit_freight_cost,
        'unit_duty_cost': unit_duty_cost,
        'unit_prep_cost': unit_prep_cost,
        'landed_unit_cost': landed_unit_cost,
        'cost_currency': cost_currency,
        'source_shipment_id': source_shipment_id,
        'received_at': received_at,
        'notes': notes,
        'revision': revision,
    })


def _compute_shipment_sha256(
    *,
    shipment_id: str,
    source_lot_id: str,
    canonical_sku: str,
    dest_warehouse_code: str,
    dest_warehouse_type: str,
    dest_market_id: str,
    dest_lot_id: str | None,
    qty_shipped: int,
    freight_total: str | None,
    duty_total: str | None,
    cost_currency: str,
    transit_days_est: int | None,
    status: str,
    dispatched_at: str | None,
    eta_at: str | None,
    received_at: str | None,
    notes: str,
    revision: int,
) -> str:
    return digest({
        'shipment_id': shipment_id,
        'source_lot_id': source_lot_id,
        'canonical_sku': canonical_sku,
        'dest_warehouse_code': dest_warehouse_code,
        'dest_warehouse_type': dest_warehouse_type,
        'dest_market_id': dest_market_id,
        'dest_lot_id': dest_lot_id,
        'qty_shipped': qty_shipped,
        'freight_total': freight_total,
        'duty_total': duty_total,
        'cost_currency': cost_currency,
        'transit_days_est': transit_days_est,
        'status': status,
        'dispatched_at': dispatched_at,
        'eta_at': eta_at,
        'received_at': received_at,
        'notes': notes,
        'revision': revision,
    })


class WarehouseLotsLedger:
    """Durable SQLite multi-warehouse lot/FIFO cost and inbound shipment ledger."""

    _LOT_COLS = (
        'lot_id, canonical_sku, warehouse_code, warehouse_type, market_id, '
        'qty_received, qty_available, qty_reserved, '
        'unit_purchase_cost, unit_freight_cost, unit_duty_cost, unit_prep_cost, '
        'landed_unit_cost, cost_currency, source_shipment_id, received_at, notes, '
        'revision, record_sha256, actor, updated_at'
    )

    _SHIP_COLS = (
        'shipment_id, source_lot_id, canonical_sku, dest_warehouse_code, '
        'dest_warehouse_type, dest_market_id, dest_lot_id, qty_shipped, '
        'freight_total, duty_total, cost_currency, transit_days_est, status, '
        'dispatched_at, eta_at, received_at, notes, revision, record_sha256, '
        'actor, updated_at'
    )

    def __init__(self, core: Any):
        self.core = core.core if hasattr(core, 'core') else core
        self._lock = threading.Lock()
        self._init_db()

    def _init_db(self) -> None:
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS warehouse_lots ('
                'lot_id TEXT PRIMARY KEY,'
                'canonical_sku TEXT NOT NULL,'
                'warehouse_code TEXT NOT NULL,'
                'warehouse_type TEXT NOT NULL,'
                'market_id TEXT NOT NULL,'
                'qty_received INTEGER NOT NULL,'
                'qty_available INTEGER NOT NULL,'
                'qty_reserved INTEGER NOT NULL DEFAULT 0,'
                'unit_purchase_cost TEXT,'
                'unit_freight_cost TEXT,'
                'unit_duty_cost TEXT,'
                'unit_prep_cost TEXT,'
                'landed_unit_cost TEXT,'
                'cost_currency TEXT NOT NULL,'
                'source_shipment_id TEXT,'
                'received_at TEXT NOT NULL,'
                'notes TEXT NOT NULL DEFAULT "",'
                'revision INTEGER NOT NULL DEFAULT 1,'
                'record_sha256 TEXT NOT NULL,'
                'actor TEXT NOT NULL,'
                'updated_at TEXT NOT NULL'
                ')'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_wl_sku_fifo '
                'ON warehouse_lots(canonical_sku, received_at ASC, lot_id ASC)'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_wl_market_wh '
                'ON warehouse_lots(market_id, warehouse_type, warehouse_code)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS inbound_shipments ('
                'shipment_id TEXT PRIMARY KEY,'
                'source_lot_id TEXT NOT NULL,'
                'canonical_sku TEXT NOT NULL,'
                'dest_warehouse_code TEXT NOT NULL,'
                'dest_warehouse_type TEXT NOT NULL,'
                'dest_market_id TEXT NOT NULL,'
                'dest_lot_id TEXT,'
                'qty_shipped INTEGER NOT NULL,'
                'freight_total TEXT,'
                'duty_total TEXT,'
                'cost_currency TEXT NOT NULL,'
                'transit_days_est INTEGER,'
                'status TEXT NOT NULL,'
                'dispatched_at TEXT,'
                'eta_at TEXT,'
                'received_at TEXT,'
                'notes TEXT NOT NULL DEFAULT "",'
                'revision INTEGER NOT NULL DEFAULT 1,'
                'record_sha256 TEXT NOT NULL,'
                'actor TEXT NOT NULL,'
                'updated_at TEXT NOT NULL'
                ')'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_is_sku_status '
                'ON inbound_shipments(canonical_sku, dest_market_id, status)'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_is_source_lot '
                'ON inbound_shipments(source_lot_id)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS warehouse_lot_requests ('
                'idempotency_key TEXT PRIMARY KEY,'
                'operation TEXT NOT NULL,'
                'request_sha256 TEXT NOT NULL,'
                'target_id TEXT NOT NULL,'
                'response_json TEXT NOT NULL,'
                'created_at TEXT NOT NULL'
                ')'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS warehouse_fifo_allocations ('
                'allocation_id TEXT PRIMARY KEY,'
                'idempotency_key TEXT UNIQUE NOT NULL,'
                'canonical_sku TEXT NOT NULL,'
                'warehouse_code TEXT,'
                'market_id TEXT,'
                'qty_requested INTEGER NOT NULL,'
                'cost_currency TEXT,'
                'total_landed_cost TEXT,'
                'weighted_avg_unit_cost TEXT,'
                'complete_cost_coverage INTEGER NOT NULL,'
                'slices_json TEXT NOT NULL,'
                'actor TEXT NOT NULL,'
                'created_at TEXT NOT NULL'
                ')'
            )

    @staticmethod
    def _lot_row_to_dict(row: tuple[Any, ...]) -> dict[str, Any]:
        qty_received = int(row[5])
        qty_available = int(row[6])
        qty_reserved = int(row[7])
        qty_consumed = qty_received - qty_available - qty_reserved
        missing_fields: list[str] = []
        if row[8] is None:
            missing_fields.append('unit_purchase_cost')
        if row[9] is None:
            missing_fields.append('unit_freight_cost')
        if row[10] is None:
            missing_fields.append('unit_duty_cost')
        if row[11] is None:
            missing_fields.append('unit_prep_cost')
        landed_status = 'complete' if (row[12] is not None and not missing_fields) else 'incomplete'
        return {
            'lot_id': row[0],
            'canonical_sku': row[1],
            'warehouse_code': row[2],
            'warehouse_type': row[3],
            'market_id': row[4],
            'qty_received': qty_received,
            'qty_available': qty_available,
            'qty_reserved': qty_reserved,
            'qty_consumed': qty_consumed,
            'unit_purchase_cost': row[8],
            'unit_freight_cost': row[9],
            'unit_duty_cost': row[10],
            'unit_prep_cost': row[11],
            'landed_unit_cost': row[12],
            'landed_cost_status': landed_status,
            'missing_cost_fields': missing_fields,
            'cost_currency': row[13],
            'source_shipment_id': row[14],
            'received_at': row[15],
            'notes': row[16],
            'revision': int(row[17]),
            'record_sha256': row[18],
            'actor': row[19],
            'updated_at': row[20],
        }

    @staticmethod
    def _ship_row_to_dict(row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            'shipment_id': row[0],
            'source_lot_id': row[1],
            'canonical_sku': row[2],
            'dest_warehouse_code': row[3],
            'dest_warehouse_type': row[4],
            'dest_market_id': row[5],
            'dest_lot_id': row[6],
            'qty_shipped': int(row[7]),
            'freight_total': row[8],
            'duty_total': row[9],
            'cost_currency': row[10],
            'transit_days_est': int(row[11]) if row[11] is not None else None,
            'status': row[12],
            'dispatched_at': row[13],
            'eta_at': row[14],
            'received_at': row[15],
            'notes': row[16],
            'revision': int(row[17]),
            'record_sha256': row[18],
            'actor': row[19],
            'updated_at': row[20],
        }

    def _check_idempotency(
        self,
        db: Any,
        *,
        idempotency_key: str,
        operation: str,
        request_sha: str,
    ) -> dict[str, Any] | None:
        prev = db.execute(
            'SELECT operation, request_sha256, response_json FROM warehouse_lot_requests WHERE idempotency_key=?',
            (idempotency_key,),
        ).fetchone()
        if prev is None:
            return None
        if prev[0] != operation or not hmac.compare_digest(prev[1], request_sha):
            raise ValueError('idempotency_conflict')
        stored = json.loads(prev[2])
        return {**stored, 'reused': True}

    def _save_lot_row(self, db: Any, row: tuple[Any, ...], *, is_insert: bool) -> dict[str, Any]:
        if is_insert:
            db.execute(
                'INSERT INTO warehouse_lots VALUES '
                '(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                row,
            )
        else:
            db.execute(
                'UPDATE warehouse_lots SET '
                'canonical_sku=?, warehouse_code=?, warehouse_type=?, market_id=?, '
                'qty_received=?, qty_available=?, qty_reserved=?, '
                'unit_purchase_cost=?, unit_freight_cost=?, unit_duty_cost=?, unit_prep_cost=?, '
                'landed_unit_cost=?, cost_currency=?, source_shipment_id=?, received_at=?, '
                'notes=?, revision=?, record_sha256=?, actor=?, updated_at=? '
                'WHERE lot_id=?',
                (*row[1:], row[0]),
            )
        return self._lot_row_to_dict(row)

    def _update_lot_quantities(
        self,
        db: Any,
        lot_row: tuple[Any, ...],
        *,
        new_available: int,
        new_reserved: int,
        actor: str,
        now_ts: str,
    ) -> dict[str, Any]:
        qty_received = int(lot_row[5])
        if new_available < 0 or new_reserved < 0 or (new_available + new_reserved) > qty_received:
            raise ValueError('lot_quantity_invariant_violation')
        new_rev = int(lot_row[17]) + 1
        new_sha = _compute_lot_sha256(
            lot_id=lot_row[0],
            canonical_sku=lot_row[1],
            warehouse_code=lot_row[2],
            warehouse_type=lot_row[3],
            market_id=lot_row[4],
            qty_received=qty_received,
            qty_available=new_available,
            qty_reserved=new_reserved,
            unit_purchase_cost=lot_row[8],
            unit_freight_cost=lot_row[9],
            unit_duty_cost=lot_row[10],
            unit_prep_cost=lot_row[11],
            landed_unit_cost=lot_row[12],
            cost_currency=lot_row[13],
            source_shipment_id=lot_row[14],
            received_at=lot_row[15],
            notes=lot_row[16],
            revision=new_rev,
        )
        updated_row = (
            lot_row[0],
            lot_row[1],
            lot_row[2],
            lot_row[3],
            lot_row[4],
            qty_received,
            new_available,
            new_reserved,
            lot_row[8],
            lot_row[9],
            lot_row[10],
            lot_row[11],
            lot_row[12],
            lot_row[13],
            lot_row[14],
            lot_row[15],
            lot_row[16],
            new_rev,
            new_sha,
            actor,
            now_ts,
        )
        return self._save_lot_row(db, updated_row, is_insert=False)

    def upsert_lot(
        self,
        *,
        canonical_sku: str,
        warehouse_code: str,
        warehouse_type: str,
        market_id: str,
        qty_received: int,
        cost_currency: str,
        received_at: str,
        confirmed: bool,
        idempotency_key: str,
        lot_id: str | None = None,
        qty_available: int | None = None,
        unit_purchase_cost: Any = None,
        unit_freight_cost: Any = None,
        unit_duty_cost: Any = None,
        unit_prep_cost: Any = None,
        notes: str = '',
        expected_record_sha256: str | None = None,
        actor: str = 'operator',
    ) -> dict[str, Any]:
        """Atomically create or update a warehouse procurement/inventory lot."""
        if confirmed is not True:
            raise ValueError('confirmation_required')

        clean_key = _clean_text(idempotency_key, max_len=160, err='invalid_idempotency_key')
        clean_sku = _validate_sku(canonical_sku)
        clean_wh_code = _validate_warehouse_code(warehouse_code)
        clean_wh_type = _validate_warehouse_type(warehouse_type)
        clean_market = _validate_market_id(market_id, warehouse_type=clean_wh_type)
        clean_qty_rec = _validate_qty(qty_received, minimum=1, err='invalid_qty_received')
        clean_qty_avail = (
            None
            if qty_available is None
            else _validate_qty(qty_available, minimum=0, err='invalid_qty_available')
        )
        clean_ccy = _validate_currency(cost_currency)
        clean_received_at = _parse_timestamp_iso(received_at, allow_none=False, err='invalid_received_at')
        assert clean_received_at is not None

        dec_purchase = _parse_decimal(unit_purchase_cost, err='invalid_cost_value')
        dec_freight = _parse_decimal(unit_freight_cost, err='invalid_cost_value')
        dec_duty = _parse_decimal(unit_duty_cost, err='invalid_cost_value')
        dec_prep = _parse_decimal(unit_prep_cost, err='invalid_cost_value')
        dec_landed, _, _ = _compute_landed_cost(dec_purchase, dec_freight, dec_duty, dec_prep)

        clean_notes = _clean_text(notes, max_len=500, err='invalid_notes', allow_empty=True)
        clean_expected_sha = _validate_sha256_opt(expected_record_sha256, err='invalid_expected_record_sha256')
        clean_actor = _clean_text(actor, max_len=80, err='invalid_actor')
        resolved_lot_id = (
            _validate_id(lot_id, err='invalid_lot_id')
            if lot_id is not None and lot_id != ''
            else ('lot_' + digest(clean_key)[:20])
        )

        request_sha = digest({
            'lot_id': resolved_lot_id,
            'canonical_sku': clean_sku,
            'warehouse_code': clean_wh_code,
            'warehouse_type': clean_wh_type,
            'market_id': clean_market,
            'qty_received': clean_qty_rec,
            'qty_available': clean_qty_avail,
            'unit_purchase_cost': _fmt_dec(dec_purchase),
            'unit_freight_cost': _fmt_dec(dec_freight),
            'unit_duty_cost': _fmt_dec(dec_duty),
            'unit_prep_cost': _fmt_dec(dec_prep),
            'cost_currency': clean_ccy,
            'received_at': clean_received_at,
            'notes': clean_notes,
            'expected_record_sha256': clean_expected_sha,
            'actor': clean_actor,
        })

        with self._lock:
            with self.core.atomic() as db:
                replayed = self._check_idempotency(
                    db,
                    idempotency_key=clean_key,
                    operation='lot_upsert',
                    request_sha=request_sha,
                )
                if replayed is not None:
                    return replayed

                existing = db.execute(
                    f'SELECT {self._LOT_COLS} FROM warehouse_lots WHERE lot_id=?',
                    (resolved_lot_id,),
                ).fetchone()

                now_ts = _now_iso()
                if existing is None:
                    if clean_expected_sha is not None:
                        raise ValueError('lot_record_changed')
                    final_reserved = 0
                    final_avail = clean_qty_rec if clean_qty_avail is None else clean_qty_avail
                    if final_avail > clean_qty_rec:
                        raise ValueError('qty_available_exceeds_received')
                    revision = 1
                    source_shipment_id = None
                    action = 'created'
                else:
                    if clean_expected_sha is None:
                        raise ValueError('lot_expected_record_sha256_required')
                    if not hmac.compare_digest(existing[18], clean_expected_sha):
                        raise ValueError('lot_record_changed')
                    if existing[1] != clean_sku:
                        raise ValueError('lot_sku_immutable')
                    if existing[13] != clean_ccy:
                        raise ValueError('lot_currency_immutable')
                    final_reserved = int(existing[7])
                    existing_consumed = int(existing[5]) - int(existing[6]) - final_reserved
                    if clean_qty_avail is None:
                        final_avail = clean_qty_rec - final_reserved - existing_consumed
                        if final_avail < 0:
                            raise ValueError('lot_consumed_qty_cannot_decrease')
                    else:
                        final_avail = clean_qty_avail
                    if final_avail + final_reserved > clean_qty_rec:
                        raise ValueError('qty_available_exceeds_received')
                    if (clean_qty_rec - final_avail - final_reserved) < existing_consumed:
                        raise ValueError('lot_consumed_qty_cannot_decrease')
                    revision = int(existing[17]) + 1
                    source_shipment_id = existing[14]
                    action = 'updated'

                str_purchase = _fmt_dec(dec_purchase)
                str_freight = _fmt_dec(dec_freight)
                str_duty = _fmt_dec(dec_duty)
                str_prep = _fmt_dec(dec_prep)
                str_landed = _fmt_dec(dec_landed)

                record_sha = _compute_lot_sha256(
                    lot_id=resolved_lot_id,
                    canonical_sku=clean_sku,
                    warehouse_code=clean_wh_code,
                    warehouse_type=clean_wh_type,
                    market_id=clean_market,
                    qty_received=clean_qty_rec,
                    qty_available=final_avail,
                    qty_reserved=final_reserved,
                    unit_purchase_cost=str_purchase,
                    unit_freight_cost=str_freight,
                    unit_duty_cost=str_duty,
                    unit_prep_cost=str_prep,
                    landed_unit_cost=str_landed,
                    cost_currency=clean_ccy,
                    source_shipment_id=source_shipment_id,
                    received_at=clean_received_at,
                    notes=clean_notes,
                    revision=revision,
                )
                row = (
                    resolved_lot_id,
                    clean_sku,
                    clean_wh_code,
                    clean_wh_type,
                    clean_market,
                    clean_qty_rec,
                    final_avail,
                    final_reserved,
                    str_purchase,
                    str_freight,
                    str_duty,
                    str_prep,
                    str_landed,
                    clean_ccy,
                    source_shipment_id,
                    clean_received_at,
                    clean_notes,
                    revision,
                    record_sha,
                    clean_actor,
                    now_ts,
                )
                lot_item = self._save_lot_row(db, row, is_insert=(existing is None))
                response = {
                    'schema': SCHEMA_LOT_UPSERT,
                    'action': action,
                    'reused': False,
                    'idempotency_key': clean_key,
                    'lot': lot_item,
                    'persisted': True,
                    'external_execution_allowed': False,
                }
                db.execute(
                    'INSERT INTO warehouse_lot_requests VALUES (?,?,?,?,?,?)',
                    (clean_key, 'lot_upsert', request_sha, resolved_lot_id, encoded(response), now_ts),
                )
                return response

    def upsert_shipment(
        self,
        *,
        source_lot_id: str,
        canonical_sku: str,
        dest_warehouse_code: str,
        dest_warehouse_type: str,
        dest_market_id: str,
        qty_shipped: int,
        cost_currency: str,
        status: str,
        confirmed: bool,
        idempotency_key: str,
        shipment_id: str | None = None,
        dest_lot_id: str | None = None,
        freight_total: Any = None,
        duty_total: Any = None,
        transit_days_est: int | None = None,
        dispatched_at: str | None = None,
        eta_at: str | None = None,
        received_at: str | None = None,
        notes: str = '',
        expected_record_sha256: str | None = None,
        actor: str = 'operator',
    ) -> dict[str, Any]:
        """Atomically create, update, cancel, or receive a split inbound head-haul shipment."""
        if confirmed is not True:
            raise ValueError('confirmation_required')

        clean_key = _clean_text(idempotency_key, max_len=160, err='invalid_idempotency_key')
        clean_src_lot = _validate_id(source_lot_id, err='invalid_source_lot_id')
        clean_sku = _validate_sku(canonical_sku)
        clean_dest_wh_code = _validate_warehouse_code(dest_warehouse_code, err='invalid_dest_warehouse_code')
        clean_dest_wh_type = _validate_warehouse_type(dest_warehouse_type, err='invalid_dest_warehouse_type')
        clean_dest_market = _validate_market_id(
            dest_market_id,
            warehouse_type=clean_dest_wh_type,
            err='invalid_dest_market_id',
        )
        clean_qty = _validate_qty(qty_shipped, minimum=1, err='invalid_qty_shipped')
        clean_ccy = _validate_currency(cost_currency)
        clean_status = _clean_text(status, max_len=32, err='invalid_shipment_status').lower()
        if clean_status not in SHIPMENT_STATUS_SET:
            raise ValueError('invalid_shipment_status')

        dec_freight_total = _parse_decimal(freight_total, err='invalid_cost_value')
        dec_duty_total = _parse_decimal(duty_total, err='invalid_cost_value')
        clean_transit = _validate_transit_days(transit_days_est)
        clean_dispatched = _parse_timestamp_iso(dispatched_at, allow_none=True, err='invalid_dispatched_at')
        clean_eta = _parse_timestamp_iso(eta_at, allow_none=True, err='invalid_eta_at')
        clean_received = _parse_timestamp_iso(received_at, allow_none=True, err='invalid_received_at')

        if clean_dispatched and clean_eta and clean_eta < clean_dispatched:
            raise ValueError('invalid_shipment_dates')
        if clean_dispatched and clean_received and clean_received < clean_dispatched:
            raise ValueError('invalid_shipment_dates')

        clean_notes = _clean_text(notes, max_len=500, err='invalid_notes', allow_empty=True)
        clean_expected_sha = _validate_sha256_opt(expected_record_sha256, err='invalid_expected_record_sha256')
        clean_actor = _clean_text(actor, max_len=80, err='invalid_actor')
        resolved_ship_id = (
            _validate_id(shipment_id, err='invalid_shipment_id')
            if shipment_id is not None and shipment_id != ''
            else ('shp_' + digest(clean_key)[:20])
        )
        clean_dest_lot_id = (
            None
            if dest_lot_id is None or dest_lot_id == ''
            else _validate_id(dest_lot_id, err='invalid_dest_lot_id')
        )
        if clean_dest_lot_id is not None and clean_status != 'received':
            raise ValueError('invalid_dest_lot_id')

        request_sha = digest({
            'shipment_id': resolved_ship_id,
            'source_lot_id': clean_src_lot,
            'canonical_sku': clean_sku,
            'dest_warehouse_code': clean_dest_wh_code,
            'dest_warehouse_type': clean_dest_wh_type,
            'dest_market_id': clean_dest_market,
            'dest_lot_id': clean_dest_lot_id,
            'qty_shipped': clean_qty,
            'freight_total': _fmt_dec(dec_freight_total),
            'duty_total': _fmt_dec(dec_duty_total),
            'cost_currency': clean_ccy,
            'transit_days_est': clean_transit,
            'status': clean_status,
            'dispatched_at': clean_dispatched,
            'eta_at': clean_eta,
            'received_at': clean_received,
            'notes': clean_notes,
            'expected_record_sha256': clean_expected_sha,
            'actor': clean_actor,
        })

        with self._lock:
            with self.core.atomic() as db:
                replayed = self._check_idempotency(
                    db,
                    idempotency_key=clean_key,
                    operation='shipment_upsert',
                    request_sha=request_sha,
                )
                if replayed is not None:
                    return replayed

                src_row = db.execute(
                    f'SELECT {self._LOT_COLS} FROM warehouse_lots WHERE lot_id=?',
                    (clean_src_lot,),
                ).fetchone()
                if src_row is None:
                    raise ValueError('source_lot_not_found')
                if src_row[1] != clean_sku:
                    raise ValueError('source_lot_sku_mismatch')
                if src_row[13] != clean_ccy:
                    raise ValueError('currency_mismatch')

                existing = db.execute(
                    f'SELECT {self._SHIP_COLS} FROM inbound_shipments WHERE shipment_id=?',
                    (resolved_ship_id,),
                ).fetchone()

                now_ts = _now_iso()
                destination_lot: dict[str, Any] | None = None
                final_dest_lot_id: str | None = None
                src_avail = int(src_row[6])
                src_res = int(src_row[7])
                src_received_at = src_row[15]
                final_freight_total = dec_freight_total
                final_duty_total = dec_duty_total
                final_transit = clean_transit
                final_dispatched = clean_dispatched
                final_eta = clean_eta
                final_received = clean_received

                if existing is None:
                    if clean_expected_sha is not None:
                        raise ValueError('shipment_record_changed')
                    if clean_status not in ('planned', 'in_transit'):
                        raise ValueError('invalid_initial_shipment_status')
                    if clean_received is not None:
                        raise ValueError('invalid_initial_shipment_status')
                    if (final_dispatched and final_dispatched < src_received_at) or (
                        final_eta and final_eta < src_received_at
                    ):
                        raise ValueError('invalid_shipment_dates')
                    if src_avail < clean_qty:
                        raise ValueError('insufficient_lot_available_qty')
                    source_lot_item = self._update_lot_quantities(
                        db,
                        src_row,
                        new_available=src_avail - clean_qty,
                        new_reserved=src_res + clean_qty,
                        actor=clean_actor,
                        now_ts=now_ts,
                    )
                    revision = 1
                    action = 'created'
                else:
                    if clean_expected_sha is None:
                        raise ValueError('shipment_expected_record_sha256_required')
                    if not hmac.compare_digest(existing[18], clean_expected_sha):
                        raise ValueError('shipment_record_changed')
                    prev_status = existing[12]
                    if prev_status in TERMINAL_SHIPMENT_STATUSES:
                        raise ValueError('shipment_status_terminal')
                    if existing[1] != clean_src_lot:
                        raise ValueError('shipment_source_immutable')
                    if existing[2] != clean_sku:
                        raise ValueError('shipment_sku_immutable')
                    if existing[10] != clean_ccy:
                        raise ValueError('currency_mismatch')
                    if (prev_status == 'in_transit' or clean_status == 'cancelled') and (
                        existing[3] != clean_dest_wh_code
                        or existing[4] != clean_dest_wh_type
                        or existing[5] != clean_dest_market
                    ):
                        raise ValueError('shipment_destination_immutable')

                    # Carry forward omitted optional metadata/cost fields from prior revision instead of wiping them.
                    if final_freight_total is None and existing[8] is not None:
                        final_freight_total = Decimal(existing[8])
                    if final_duty_total is None and existing[9] is not None:
                        final_duty_total = Decimal(existing[9])
                    if final_transit is None and existing[11] is not None:
                        final_transit = int(existing[11])
                    if final_dispatched is None and existing[13] is not None:
                        final_dispatched = existing[13]
                    if final_eta is None and existing[14] is not None:
                        final_eta = existing[14]

                    if final_dispatched and final_dispatched < src_received_at:
                        raise ValueError('invalid_shipment_dates')
                    if final_eta and final_eta < src_received_at:
                        raise ValueError('invalid_shipment_dates')
                    if final_received and final_received < src_received_at:
                        raise ValueError('invalid_shipment_dates')
                    if final_dispatched and final_eta and final_eta < final_dispatched:
                        raise ValueError('invalid_shipment_dates')
                    if final_dispatched and final_received and final_received < final_dispatched:
                        raise ValueError('invalid_shipment_dates')

                    prev_qty = int(existing[7])
                    revision = int(existing[17]) + 1

                    if clean_status == 'cancelled':
                        if clean_qty != prev_qty:
                            raise ValueError('shipment_qty_mismatch_on_cancel')
                        if final_received is not None:
                            raise ValueError('invalid_shipment_dates')
                        if src_res < prev_qty:
                            raise ValueError('lot_quantity_invariant_violation')
                        source_lot_item = self._update_lot_quantities(
                            db,
                            src_row,
                            new_available=src_avail + prev_qty,
                            new_reserved=src_res - prev_qty,
                            actor=clean_actor,
                            now_ts=now_ts,
                        )
                        action = 'cancelled'
                    elif clean_status == 'received':
                        if clean_qty != prev_qty:
                            raise ValueError('shipment_qty_mismatch_on_receive')
                        if final_received is None:
                            raise ValueError('shipment_received_at_required')
                        if src_res < prev_qty:
                            raise ValueError('lot_quantity_invariant_violation')

                        # Consume reservation from origin lot.
                        source_lot_item = self._update_lot_quantities(
                            db,
                            src_row,
                            new_available=src_avail,
                            new_reserved=src_res - prev_qty,
                            actor=clean_actor,
                            now_ts=now_ts,
                        )

                        # Create destination lot with exact Decimal per-unit freight+duty proration.
                        final_dest_lot_id = clean_dest_lot_id or ('lot_rcv_' + digest(resolved_ship_id)[:16])
                        dup_dest = db.execute(
                            'SELECT 1 FROM warehouse_lots WHERE lot_id=?',
                            (final_dest_lot_id,),
                        ).fetchone()
                        if dup_dest is not None:
                            raise ValueError('dest_lot_id_already_exists')

                        qty_dec = Decimal(clean_qty)
                        src_purchase = Decimal(src_row[8]) if src_row[8] is not None else None
                        src_freight = Decimal(src_row[9]) if src_row[9] is not None else None
                        src_duty = Decimal(src_row[10]) if src_row[10] is not None else None
                        src_prep = Decimal(src_row[11]) if src_row[11] is not None else None

                        if src_freight is not None and final_freight_total is not None:
                            dest_freight = (src_freight + (final_freight_total / qty_dec)).quantize(
                                _COST_QUANT, rounding=ROUND_HALF_UP
                            )
                        else:
                            dest_freight = None

                        if src_duty is not None and final_duty_total is not None:
                            dest_duty = (src_duty + (final_duty_total / qty_dec)).quantize(
                                _COST_QUANT, rounding=ROUND_HALF_UP
                            )
                        else:
                            dest_duty = None

                        dest_landed, _, _ = _compute_landed_cost(src_purchase, dest_freight, dest_duty, src_prep)
                        dest_sha = _compute_lot_sha256(
                            lot_id=final_dest_lot_id,
                            canonical_sku=clean_sku,
                            warehouse_code=clean_dest_wh_code,
                            warehouse_type=clean_dest_wh_type,
                            market_id=clean_dest_market,
                            qty_received=clean_qty,
                            qty_available=clean_qty,
                            qty_reserved=0,
                            unit_purchase_cost=_fmt_dec(src_purchase),
                            unit_freight_cost=_fmt_dec(dest_freight),
                            unit_duty_cost=_fmt_dec(dest_duty),
                            unit_prep_cost=_fmt_dec(src_prep),
                            landed_unit_cost=_fmt_dec(dest_landed),
                            cost_currency=clean_ccy,
                            source_shipment_id=resolved_ship_id,
                            received_at=final_received,
                            notes=clean_notes,
                            revision=1,
                        )
                        dest_row = (
                            final_dest_lot_id,
                            clean_sku,
                            clean_dest_wh_code,
                            clean_dest_wh_type,
                            clean_dest_market,
                            clean_qty,
                            clean_qty,
                            0,
                            _fmt_dec(src_purchase),
                            _fmt_dec(dest_freight),
                            _fmt_dec(dest_duty),
                            _fmt_dec(src_prep),
                            _fmt_dec(dest_landed),
                            clean_ccy,
                            resolved_ship_id,
                            final_received,
                            clean_notes,
                            1,
                            dest_sha,
                            clean_actor,
                            now_ts,
                        )
                        destination_lot = self._save_lot_row(db, dest_row, is_insert=True)
                        action = 'received'
                    else:
                        # planned -> planned/in_transit or in_transit -> in_transit
                        if prev_status == 'in_transit' and clean_status == 'planned':
                            raise ValueError('invalid_shipment_transition')
                        if prev_status == 'in_transit' and clean_qty != prev_qty:
                            raise ValueError('shipment_qty_immutable_in_transit')
                        if final_received is not None:
                            raise ValueError('invalid_shipment_dates')
                        delta = clean_qty - prev_qty
                        if delta > 0:
                            if src_avail < delta:
                                raise ValueError('insufficient_lot_available_qty')
                            source_lot_item = self._update_lot_quantities(
                                db,
                                src_row,
                                new_available=src_avail - delta,
                                new_reserved=src_res + delta,
                                actor=clean_actor,
                                now_ts=now_ts,
                            )
                        elif delta < 0:
                            release = -delta
                            if src_res < release:
                                raise ValueError('lot_quantity_invariant_violation')
                            source_lot_item = self._update_lot_quantities(
                                db,
                                src_row,
                                new_available=src_avail + release,
                                new_reserved=src_res - release,
                                actor=clean_actor,
                                now_ts=now_ts,
                            )
                        else:
                            source_lot_item = self._lot_row_to_dict(src_row)
                        action = 'updated'

                str_freight_total = _fmt_dec(final_freight_total)
                str_duty_total = _fmt_dec(final_duty_total)
                ship_sha = _compute_shipment_sha256(
                    shipment_id=resolved_ship_id,
                    source_lot_id=clean_src_lot,
                    canonical_sku=clean_sku,
                    dest_warehouse_code=clean_dest_wh_code,
                    dest_warehouse_type=clean_dest_wh_type,
                    dest_market_id=clean_dest_market,
                    dest_lot_id=final_dest_lot_id,
                    qty_shipped=clean_qty,
                    freight_total=str_freight_total,
                    duty_total=str_duty_total,
                    cost_currency=clean_ccy,
                    transit_days_est=final_transit,
                    status=clean_status,
                    dispatched_at=final_dispatched,
                    eta_at=final_eta,
                    received_at=final_received,
                    notes=clean_notes,
                    revision=revision,
                )
                ship_row = (
                    resolved_ship_id,
                    clean_src_lot,
                    clean_sku,
                    clean_dest_wh_code,
                    clean_dest_wh_type,
                    clean_dest_market,
                    final_dest_lot_id,
                    clean_qty,
                    str_freight_total,
                    str_duty_total,
                    clean_ccy,
                    final_transit,
                    clean_status,
                    final_dispatched,
                    final_eta,
                    final_received,
                    clean_notes,
                    revision,
                    ship_sha,
                    clean_actor,
                    now_ts,
                )
                if existing is None:
                    db.execute(
                        'INSERT INTO inbound_shipments VALUES '
                        '(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        ship_row,
                    )
                else:
                    db.execute(
                        'UPDATE inbound_shipments SET '
                        'source_lot_id=?, canonical_sku=?, dest_warehouse_code=?, dest_warehouse_type=?, '
                        'dest_market_id=?, dest_lot_id=?, qty_shipped=?, freight_total=?, duty_total=?, '
                        'cost_currency=?, transit_days_est=?, status=?, dispatched_at=?, eta_at=?, '
                        'received_at=?, notes=?, revision=?, record_sha256=?, actor=?, updated_at=? '
                        'WHERE shipment_id=?',
                        (*ship_row[1:], resolved_ship_id),
                    )
                shipment_item = self._ship_row_to_dict(ship_row)
                response = {
                    'schema': SCHEMA_SHIPMENT_UPSERT,
                    'action': action,
                    'reused': False,
                    'idempotency_key': clean_key,
                    'shipment': shipment_item,
                    'source_lot': source_lot_item,
                    'destination_lot': destination_lot,
                    'persisted': True,
                    'external_execution_allowed': False,
                }
                db.execute(
                    'INSERT INTO warehouse_lot_requests VALUES (?,?,?,?,?,?)',
                    (clean_key, 'shipment_upsert', request_sha, resolved_ship_id, encoded(response), now_ts),
                )
                return response

    def _compute_fifo_plan_from_rows(
        self,
        rows: list[tuple[Any, ...]],
        *,
        canonical_sku: str,
        qty: int,
    ) -> tuple[dict[str, Any], list[tuple[tuple[Any, ...], int]]]:
        remaining = qty
        slices: list[dict[str, Any]] = []
        plan_updates: list[tuple[tuple[Any, ...], int]] = []
        by_currency: dict[str, Decimal] = {}
        currencies_seen: set[str] = set()
        complete_cost = True

        for row in rows:
            if remaining <= 0:
                break
            avail = int(row[6])
            if avail <= 0:
                continue
            take = min(remaining, avail)
            remaining -= take
            ccy = row[13]
            currencies_seen.add(ccy)
            landed_str = row[12]
            if landed_str is not None:
                unit_dec = Decimal(landed_str)
                slice_dec = (unit_dec * Decimal(take)).quantize(_COST_QUANT, rounding=ROUND_HALF_UP)
                by_currency[ccy] = (by_currency.get(ccy, _ZERO) + slice_dec).quantize(_COST_QUANT, rounding=ROUND_HALF_UP)
                slice_cost_str = _fmt_dec(slice_dec)
            else:
                complete_cost = False
                slice_cost_str = None
            slices.append({
                'lot_id': row[0],
                'warehouse_code': row[2],
                'warehouse_type': row[3],
                'market_id': row[4],
                'received_at': row[15],
                'qty_allocated': take,
                'landed_unit_cost': landed_str,
                'slice_cost': slice_cost_str,
                'cost_currency': ccy,
            })
            plan_updates.append((row, take))

        sufficient = remaining == 0
        allocated_qty = qty - remaining

        if not sufficient:
            cost_currency = None
            total_landed = None
            weighted_avg = None
            cost_status = 'insufficient_inventory'
        elif not complete_cost:
            cost_currency = next(iter(currencies_seen)) if len(currencies_seen) == 1 else 'MULTI_CURRENCY'
            total_landed = None
            weighted_avg = None
            cost_status = 'incomplete_cost_data'
        elif len(currencies_seen) > 1:
            cost_currency = 'MULTI_CURRENCY'
            total_landed = None
            weighted_avg = None
            cost_status = 'multi_currency'
        else:
            cost_currency = next(iter(currencies_seen))
            total_dec = by_currency[cost_currency]
            total_landed = _fmt_dec(total_dec)
            weighted_avg = _fmt_dec((total_dec / Decimal(qty)).quantize(_COST_QUANT, rounding=ROUND_HALF_UP))
            cost_status = 'exact'

        summary = {
            'canonical_sku': canonical_sku,
            'qty_requested': qty,
            'qty_allocated': allocated_qty,
            'sufficient': sufficient,
            'shortfall_qty': remaining,
            'cost_currency': cost_currency,
            'total_landed_cost': total_landed,
            'weighted_avg_unit_cost': weighted_avg,
            'cost_status': cost_status,
            'by_currency': {k: _fmt_dec(v) for k, v in sorted(by_currency.items())},
            'slices': slices,
        }
        return summary, plan_updates

    def allocate_fifo(
        self,
        *,
        canonical_sku: str,
        qty: int,
        warehouse_code: str | None = None,
        warehouse_type: str | None = None,
        market_id: str | None = None,
        dry_run: bool = True,
        confirmed: bool = False,
        idempotency_key: str | None = None,
        actor: str = 'operator',
    ) -> dict[str, Any]:
        """Exact-Decimal FIFO landed-cost preview (read-only) or confirmed atomic deduction."""
        clean_sku = _validate_sku(canonical_sku)
        clean_qty = _validate_qty(qty, minimum=1, err='invalid_qty')
        clean_wh_code = None if warehouse_code is None else _validate_warehouse_code(warehouse_code)
        clean_wh_type = None if warehouse_type is None else _validate_warehouse_type(warehouse_type)
        clean_market = (
            None if market_id is None else _validate_market_id(market_id, warehouse_type=clean_wh_type)
        )
        if type(dry_run) is not bool:
            raise ValueError('invalid_dry_run')
        if type(confirmed) is not bool:
            raise ValueError('invalid_confirmed')
        clean_actor = _clean_text(actor, max_len=80, err='invalid_actor')

        clauses = ['canonical_sku=?', 'qty_available > 0']
        params: list[Any] = [clean_sku]
        if clean_wh_code is not None:
            clauses.append('warehouse_code=?')
            params.append(clean_wh_code)
        if clean_wh_type is not None:
            clauses.append('warehouse_type=?')
            params.append(clean_wh_type)
        if clean_market is not None:
            clauses.append('market_id=?')
            params.append(clean_market)
        where_sql = ' WHERE ' + ' AND '.join(clauses)

        if dry_run:
            with self.core.db() as db:
                rows = db.execute(
                    f'SELECT {self._LOT_COLS} FROM warehouse_lots{where_sql} '
                    'ORDER BY received_at ASC, lot_id ASC',
                    tuple(params),
                ).fetchall()
            plan, _ = self._compute_fifo_plan_from_rows(rows, canonical_sku=clean_sku, qty=clean_qty)
            return {
                'schema': SCHEMA_FIFO_ALLOC,
                'dry_run': True,
                'persisted': False,
                'reused': False,
                'allocation_id': None,
                'external_execution_allowed': False,
                **plan,
            }

        if confirmed is not True:
            raise ValueError('confirmation_required')
        clean_key = _clean_text(idempotency_key, max_len=160, err='invalid_idempotency_key')
        request_sha = digest({
            'canonical_sku': clean_sku,
            'qty': clean_qty,
            'warehouse_code': clean_wh_code,
            'warehouse_type': clean_wh_type,
            'market_id': clean_market,
            'actor': clean_actor,
        })

        with self._lock:
            with self.core.atomic() as db:
                replayed = self._check_idempotency(
                    db,
                    idempotency_key=clean_key,
                    operation='fifo_allocate',
                    request_sha=request_sha,
                )
                if replayed is not None:
                    return replayed

                rows = db.execute(
                    f'SELECT {self._LOT_COLS} FROM warehouse_lots{where_sql} '
                    'ORDER BY received_at ASC, lot_id ASC',
                    tuple(params),
                ).fetchall()
                plan, updates = self._compute_fifo_plan_from_rows(rows, canonical_sku=clean_sku, qty=clean_qty)
                if not plan['sufficient']:
                    raise ValueError('insufficient_available_inventory')

                now_ts = _now_iso()
                for lot_row, take in updates:
                    self._update_lot_quantities(
                        db,
                        lot_row,
                        new_available=int(lot_row[6]) - take,
                        new_reserved=int(lot_row[7]),
                        actor=clean_actor,
                        now_ts=now_ts,
                    )

                alloc_id = 'fifo_' + digest(clean_key)[:20]
                complete_flag = 1 if plan['cost_status'] == 'exact' else 0
                db.execute(
                    'INSERT INTO warehouse_fifo_allocations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        alloc_id,
                        clean_key,
                        clean_sku,
                        clean_wh_code,
                        clean_market,
                        clean_qty,
                        plan['cost_currency'],
                        plan['total_landed_cost'],
                        plan['weighted_avg_unit_cost'],
                        complete_flag,
                        encoded(plan['slices']),
                        clean_actor,
                        now_ts,
                    ),
                )
                response = {
                    'schema': SCHEMA_FIFO_ALLOC,
                    'dry_run': False,
                    'persisted': True,
                    'reused': False,
                    'idempotency_key': clean_key,
                    'allocation_id': alloc_id,
                    'external_execution_allowed': False,
                    **plan,
                }
                db.execute(
                    'INSERT INTO warehouse_lot_requests VALUES (?,?,?,?,?,?)',
                    (clean_key, 'fifo_allocate', request_sha, alloc_id, encoded(response), now_ts),
                )
                return response

    def get_report(
        self,
        *,
        canonical_sku: str | None = None,
        market_id: str | None = None,
        warehouse_code: str | None = None,
        warehouse_type: str | None = None,
        include_shipments: bool = True,
        include_empty_lots: bool = True,
        daily_sales_velocity: Any = None,
        velocity_by_sku: Mapping[str, Any] | None = None,
        fifo_preview_sku: str | None = None,
        fifo_preview_qty: int | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Strictly read-only query of lots, shipments, FIFO cost rollups, and inventory health."""
        clean_sku = None if canonical_sku is None else _validate_sku(canonical_sku)
        clean_wh_code = None if warehouse_code is None else _validate_warehouse_code(warehouse_code)
        clean_wh_type = None if warehouse_type is None else _validate_warehouse_type(warehouse_type)
        clean_market = (
            None if market_id is None else _validate_market_id(market_id, warehouse_type=clean_wh_type)
        )
        if type(include_shipments) is not bool:
            raise ValueError('invalid_include_shipments')
        if type(include_empty_lots) is not bool:
            raise ValueError('invalid_include_empty_lots')
        max_rows = _validate_limit(limit)

        global_vel = _parse_decimal(
            daily_sales_velocity,
            allow_none=True,
            allow_zero=False,
            max_val=_MAX_VELOCITY,
            quant=_COST_QUANT,
            err='invalid_daily_sales_velocity',
        )
        parsed_vel_map: dict[str, Decimal] = {}
        if velocity_by_sku is not None:
            if not isinstance(velocity_by_sku, Mapping) or len(velocity_by_sku) > _MAX_VELOCITY_MAP:
                raise ValueError('invalid_velocity_by_sku')
            for k, v in velocity_by_sku.items():
                sk = _validate_sku(k)
                dv = _parse_decimal(
                    v,
                    allow_none=False,
                    allow_zero=False,
                    max_val=_MAX_VELOCITY,
                    quant=_COST_QUANT,
                    err='invalid_daily_sales_velocity',
                )
                assert dv is not None
                parsed_vel_map[sk] = dv

        if (fifo_preview_sku is None) != (fifo_preview_qty is None):
            raise ValueError('invalid_fifo_preview_args')
        clean_fifo_sku = None if fifo_preview_sku is None else _validate_sku(fifo_preview_sku)
        clean_fifo_qty = (
            None if fifo_preview_qty is None else _validate_qty(fifo_preview_qty, minimum=1, err='invalid_fifo_preview_qty')
        )

        # Pure SELECT reads only (zero SQLite writes).
        lot_clauses: list[str] = []
        lot_params: list[Any] = []
        if clean_sku is not None:
            lot_clauses.append('canonical_sku=?')
            lot_params.append(clean_sku)
        if clean_market is not None:
            lot_clauses.append('market_id=?')
            lot_params.append(clean_market)
        if clean_wh_code is not None:
            lot_clauses.append('warehouse_code=?')
            lot_params.append(clean_wh_code)
        if clean_wh_type is not None:
            lot_clauses.append('warehouse_type=?')
            lot_params.append(clean_wh_type)
        lot_where = (' WHERE ' + ' AND '.join(lot_clauses)) if lot_clauses else ''

        ship_clauses: list[str] = []
        ship_params: list[Any] = []
        if clean_sku is not None:
            ship_clauses.append('canonical_sku=?')
            ship_params.append(clean_sku)
        if clean_market is not None:
            ship_clauses.append('dest_market_id=?')
            ship_params.append(clean_market)
        if clean_wh_code is not None:
            ship_clauses.append('dest_warehouse_code=?')
            ship_params.append(clean_wh_code)
        if clean_wh_type is not None:
            ship_clauses.append('dest_warehouse_type=?')
            ship_params.append(clean_wh_type)
        ship_where = (' WHERE ' + ' AND '.join(ship_clauses)) if ship_clauses else ''

        with self.core.db() as db:
            tables = {
                r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if 'warehouse_lots' in tables:
                all_lot_rows = db.execute(
                    f'SELECT {self._LOT_COLS} FROM warehouse_lots{lot_where} '
                    'ORDER BY received_at ASC, lot_id ASC',
                    tuple(lot_params),
                ).fetchall()
            else:
                all_lot_rows = []

            if 'inbound_shipments' in tables:
                all_ship_rows = db.execute(
                    f'SELECT {self._SHIP_COLS} FROM inbound_shipments{ship_where} '
                    'ORDER BY updated_at DESC, shipment_id ASC',
                    tuple(ship_params),
                ).fetchall()
            else:
                all_ship_rows = []

        all_lots = [self._lot_row_to_dict(r) for r in all_lot_rows]
        all_ships = [self._ship_row_to_dict(r) for r in all_ship_rows]

        visible_lots = all_lots if include_empty_lots else [l for l in all_lots if l['qty_available'] > 0]
        page_lots = visible_lots[:max_rows]
        page_ships = all_ships[:max_rows] if include_shipments else []

        # FIFO cost rollup per (canonical_sku, market_id) over active (qty_available > 0) lots.
        lots_by_bucket: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for lot in all_lots:
            key = (lot['canonical_sku'], lot['market_id'])
            lots_by_bucket.setdefault(key, []).append(lot)

        ships_by_bucket: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for shp in all_ships:
            if shp['status'] in ('planned', 'in_transit'):
                key = (shp['canonical_sku'], shp['dest_market_id'])
                ships_by_bucket.setdefault(key, []).append(shp)

        fifo_cost_summary: list[dict[str, Any]] = []
        for (sku_k, mkt_k) in sorted(lots_by_bucket):
            active_lots = [l for l in lots_by_bucket[(sku_k, mkt_k)] if l['qty_available'] > 0]
            if not active_lots:
                continue
            qty_avail_total = sum(l['qty_available'] for l in active_lots)
            ccys = {l['cost_currency'] for l in active_lots}
            by_ccy: dict[str, Decimal] = {}
            complete_all = True
            for l in active_lots:
                if l['landed_unit_cost'] is None:
                    complete_all = False
                else:
                    val = (Decimal(l['landed_unit_cost']) * Decimal(l['qty_available'])).quantize(
                        _COST_QUANT, rounding=ROUND_HALF_UP
                    )
                    by_ccy[l['cost_currency']] = (by_ccy.get(l['cost_currency'], _ZERO) + val).quantize(
                        _COST_QUANT, rounding=ROUND_HALF_UP
                    )
            fifo_next = active_lots[0]['landed_unit_cost']
            if not complete_all:
                ccy_out = next(iter(ccys)) if len(ccys) == 1 else 'MULTI_CURRENCY'
                inv_val = None
                w_avg = None
                c_status = 'incomplete_cost_data'
            elif len(ccys) > 1:
                ccy_out = 'MULTI_CURRENCY'
                inv_val = None
                w_avg = None
                c_status = 'multi_currency'
            else:
                ccy_out = next(iter(ccys))
                total_val_dec = by_ccy[ccy_out]
                inv_val = _fmt_dec(total_val_dec)
                w_avg = _fmt_dec((total_val_dec / Decimal(qty_avail_total)).quantize(_COST_QUANT, rounding=ROUND_HALF_UP))
                c_status = 'exact'
            fifo_cost_summary.append({
                'canonical_sku': sku_k,
                'market_id': mkt_k,
                'qty_available': qty_avail_total,
                'cost_currency': ccy_out,
                'fifo_next_unit_cost': fifo_next,
                'weighted_avg_unit_cost': w_avg,
                'inventory_value': inv_val,
                'cost_status': c_status,
                'by_currency': {k: _fmt_dec(v) for k, v in sorted(by_ccy.items())},
            })

        # Inventory health & safety-stock report per (canonical_sku, market_id).
        all_buckets = sorted(set(lots_by_bucket) | set(ships_by_bucket))
        inventory_health: list[dict[str, Any]] = []
        stockout_count = 0
        low_inv_count = 0
        unmeasured_count = 0

        for sku_k, mkt_k in all_buckets:
            b_lots = lots_by_bucket.get((sku_k, mkt_k), [])
            b_ships = ships_by_bucket.get((sku_k, mkt_k), [])
            qty_avail_b = sum(l['qty_available'] for l in b_lots)
            qty_res_b = sum(l['qty_reserved'] for l in b_lots)
            qty_transit_b = sum(s['qty_shipped'] for s in b_ships)
            wh_types = sorted({l['warehouse_type'] for l in b_lots} | {s['dest_warehouse_type'] for s in b_ships})
            has_fba = 'fba' in wh_types
            fba_qty_avail_b = sum(l['qty_available'] for l in b_lots if l['warehouse_type'] == 'fba')
            transit_vals = [s['transit_days_est'] for s in b_ships if s['transit_days_est'] is not None]
            transit_est = max(transit_vals) if transit_vals else None

            vel = parsed_vel_map.get(sku_k, global_vel)
            if vel is None:
                dos_str = None
                dos_inbound_str = None
                fba_dos_str = None
                low_inv_risk: bool | None = None
                stockout_risk: bool | None = None
                health_status = 'unmeasured'
                unmeasured_reason: str | None = 'daily_sales_velocity_missing'
                unmeasured_count += 1
            else:
                dos_dec = (Decimal(qty_avail_b) / vel).quantize(_DAYS_QUANT, rounding=ROUND_HALF_UP)
                dos_inbound_dec = (Decimal(qty_avail_b + qty_transit_b) / vel).quantize(
                    _DAYS_QUANT, rounding=ROUND_HALF_UP
                )
                dos_str = _fmt_dec(dos_dec)
                dos_inbound_str = _fmt_dec(dos_inbound_dec)
                if has_fba:
                    fba_dos_dec = (Decimal(fba_qty_avail_b) / vel).quantize(_DAYS_QUANT, rounding=ROUND_HALF_UP)
                    fba_dos_str = _fmt_dec(fba_dos_dec)
                    low_inv_risk = bool(fba_dos_dec < _FBA_THRESHOLD_DEC)
                else:
                    fba_dos_str = None
                    low_inv_risk = False
                if transit_est is not None:
                    stockout_risk = bool(dos_dec <= Decimal(transit_est))
                elif qty_avail_b == 0:
                    stockout_risk = True
                else:
                    stockout_risk = None
                unmeasured_reason = None
                if stockout_risk is True:
                    health_status = 'stockout_risk'
                    stockout_count += 1
                    if low_inv_risk:
                        low_inv_count += 1
                elif low_inv_risk:
                    health_status = 'low_inventory_risk'
                    low_inv_count += 1
                else:
                    health_status = 'healthy'

            inventory_health.append({
                'canonical_sku': sku_k,
                'market_id': mkt_k,
                'warehouse_types': wh_types,
                'has_fba': has_fba,
                'qty_available': qty_avail_b,
                'fba_qty_available': fba_qty_avail_b,
                'qty_reserved': qty_res_b,
                'qty_in_transit': qty_transit_b,
                'daily_sales_velocity': _fmt_dec(vel),
                'days_of_supply': dos_str,
                'fba_days_of_supply': fba_dos_str,
                'days_of_supply_with_inbound': dos_inbound_str,
                'transit_days_est': transit_est,
                'fba_low_inventory_threshold_days': FBA_LOW_INVENTORY_THRESHOLD_DAYS,
                'low_inventory_risk': low_inv_risk,
                'stockout_risk': stockout_risk,
                'health_status': health_status,
                'unmeasured_reason': unmeasured_reason,
            })

        fifo_preview = None
        if clean_fifo_sku is not None and clean_fifo_qty is not None:
            fifo_preview = self.allocate_fifo(
                canonical_sku=clean_fifo_sku,
                qty=clean_fifo_qty,
                warehouse_code=clean_wh_code,
                warehouse_type=clean_wh_type,
                market_id=clean_market,
                dry_run=True,
            )

        in_transit_ships = [s for s in all_ships if s['status'] in ('planned', 'in_transit')]
        return {
            'schema': SCHEMA_GET,
            'read_only': True,
            'external_execution_allowed': False,
            'warehouse_types': list(WAREHOUSE_TYPES),
            'filters': {
                'canonical_sku': clean_sku,
                'market_id': clean_market,
                'warehouse_code': clean_wh_code,
                'warehouse_type': clean_wh_type,
                'include_shipments': include_shipments,
                'include_empty_lots': include_empty_lots,
            },
            'summary': {
                'lot_count': len(all_lots),
                'active_lot_count': sum(1 for l in all_lots if l['qty_available'] > 0),
                'shipment_count': len(all_ships),
                'in_transit_shipment_count': len(in_transit_ships),
                'total_qty_available': sum(l['qty_available'] for l in all_lots),
                'total_qty_reserved': sum(l['qty_reserved'] for l in all_lots),
                'total_qty_in_transit': sum(s['qty_shipped'] for s in in_transit_ships),
                'stockout_risk_count': stockout_count,
                'low_inventory_risk_count': low_inv_count,
                'unmeasured_health_count': unmeasured_count,
                'incomplete_cost_lot_count': sum(1 for l in all_lots if l['landed_cost_status'] != 'complete'),
            },
            'lots': page_lots,
            'shipments': page_ships,
            'fifo_cost_summary': fifo_cost_summary,
            'fifo_preview': fifo_preview,
            'inventory_health': inventory_health,
        }

    def invoke(
        self,
        name: str,
        args: Mapping[str, Any] | None = None,
        *,
        actor: str = 'operator',
    ) -> dict[str, Any]:
        """Wave 2 MCP/service dispatcher for Multi-Warehouse Lots & Inbound Shipments tools."""
        payload = {} if args is None else args
        if type(payload) is not dict:
            raise ValueError('invalid_arguments')

        if name == 'commerce_warehouse_lots_get':
            allowed = {
                'canonical_sku',
                'market_id',
                'warehouse_code',
                'warehouse_type',
                'include_shipments',
                'include_empty_lots',
                'daily_sales_velocity',
                'velocity_by_sku',
                'fifo_preview_sku',
                'fifo_preview_qty',
                'limit',
            }
            if set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.get_report(
                canonical_sku=payload.get('canonical_sku'),
                market_id=payload.get('market_id'),
                warehouse_code=payload.get('warehouse_code'),
                warehouse_type=payload.get('warehouse_type'),
                include_shipments=payload.get('include_shipments', True),
                include_empty_lots=payload.get('include_empty_lots', True),
                daily_sales_velocity=payload.get('daily_sales_velocity'),
                velocity_by_sku=payload.get('velocity_by_sku'),
                fifo_preview_sku=payload.get('fifo_preview_sku'),
                fifo_preview_qty=payload.get('fifo_preview_qty'),
                limit=payload.get('limit', 100),
            )

        if name == 'commerce_warehouse_lot_upsert':
            required = {
                'canonical_sku',
                'warehouse_code',
                'warehouse_type',
                'market_id',
                'qty_received',
                'cost_currency',
                'received_at',
                'confirmed',
                'idempotency_key',
            }
            allowed = required | {
                'lot_id',
                'qty_available',
                'unit_purchase_cost',
                'unit_freight_cost',
                'unit_duty_cost',
                'unit_prep_cost',
                'notes',
                'expected_record_sha256',
                'actor',
            }
            if not required.issubset(payload) or set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.upsert_lot(
                lot_id=payload.get('lot_id'),
                canonical_sku=payload['canonical_sku'],
                warehouse_code=payload['warehouse_code'],
                warehouse_type=payload['warehouse_type'],
                market_id=payload['market_id'],
                qty_received=payload['qty_received'],
                qty_available=payload.get('qty_available'),
                unit_purchase_cost=payload.get('unit_purchase_cost'),
                unit_freight_cost=payload.get('unit_freight_cost'),
                unit_duty_cost=payload.get('unit_duty_cost'),
                unit_prep_cost=payload.get('unit_prep_cost'),
                cost_currency=payload['cost_currency'],
                received_at=payload['received_at'],
                notes=payload.get('notes', ''),
                expected_record_sha256=payload.get('expected_record_sha256'),
                confirmed=payload['confirmed'],
                idempotency_key=payload['idempotency_key'],
                actor=payload.get('actor', actor),
            )

        if name == 'commerce_inbound_shipment_upsert':
            required = {
                'source_lot_id',
                'canonical_sku',
                'dest_warehouse_code',
                'dest_warehouse_type',
                'dest_market_id',
                'qty_shipped',
                'cost_currency',
                'status',
                'confirmed',
                'idempotency_key',
            }
            allowed = required | {
                'shipment_id',
                'dest_lot_id',
                'freight_total',
                'duty_total',
                'transit_days_est',
                'dispatched_at',
                'eta_at',
                'received_at',
                'notes',
                'expected_record_sha256',
                'actor',
            }
            if not required.issubset(payload) or set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.upsert_shipment(
                shipment_id=payload.get('shipment_id'),
                source_lot_id=payload['source_lot_id'],
                canonical_sku=payload['canonical_sku'],
                dest_warehouse_code=payload['dest_warehouse_code'],
                dest_warehouse_type=payload['dest_warehouse_type'],
                dest_market_id=payload['dest_market_id'],
                dest_lot_id=payload.get('dest_lot_id'),
                qty_shipped=payload['qty_shipped'],
                freight_total=payload.get('freight_total'),
                duty_total=payload.get('duty_total'),
                cost_currency=payload['cost_currency'],
                transit_days_est=payload.get('transit_days_est'),
                status=payload['status'],
                dispatched_at=payload.get('dispatched_at'),
                eta_at=payload.get('eta_at'),
                received_at=payload.get('received_at'),
                notes=payload.get('notes', ''),
                expected_record_sha256=payload.get('expected_record_sha256'),
                confirmed=payload['confirmed'],
                idempotency_key=payload['idempotency_key'],
                actor=payload.get('actor', actor),
            )

        raise ValueError('unknown_tool')
