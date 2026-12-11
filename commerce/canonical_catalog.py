"""Durable multi-site canonical product to market listing directory.

Maps one canonical SKU (``canonical_products``) to multiple marketplace & site
listings (``market_listings``) across single-site and multi-country topologies
(Amazon Pan-EU, TikTok Sell Across Europe, Mercado Libre CBT parent -> site
items, Ozon RU, Amazon US/ME, TikTok US/ME) with live read-only
``ComplianceVault`` readiness rollups.

Invariants:
- Market IDs, platforms, currencies, and fulfillment modes are validated
  authoritatively against ``commerce/market_profiles.py``.
- Tier 4 deferred SEA (``sea_deferred``) activation (``ready`` / ``active``)
  is rejected fail-closed.
- Exact ``Decimal`` strings for all costs and prices; unknown weight,
  dimensions, cost, or price remain ``None`` (never fabricated as ``0``).
- Every write runs inside ``Core.atomic()`` with strict ``confirmed is True``,
  optimistic concurrency (``expected_record_sha256`` required on updates), and
  strict ``idempotency_key`` replay/conflict protection.
- Read-only catalog & compliance readiness queries perform zero SQLite writes
  and fail closed if the Compliance Vault is unavailable or raises.
- Rejects secret-like keys in metadata; zero external network calls;
  ``external_execution_allowed`` is always ``False``.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hmac
import json
import re
import threading
from typing import Any, Mapping

from business_workflows.store import digest, encoded
import market_profiles
from order_imports import CURRENCIES

SCHEMA_CATALOG = 'commerce-canonical-catalog-v1'
SCHEMA_PRODUCT_UPSERT = 'commerce-canonical-product-upsert-v1'
SCHEMA_LISTING_UPSERT = 'commerce-market-listing-upsert-v1'

PRODUCT_STATUSES = ('draft', 'active', 'paused', 'archived')
LISTING_STATES = ('draft', 'ready', 'active', 'paused', 'blocked')
CHANNEL_TOPOLOGIES = (
    'single_site',
    'amazon_pan_eu',
    'tiktok_sell_across_europe',
    'mercado_cbt',
)

MARKET_SITE_CODES: dict[str, tuple[str, ...]] = {
    'ozon_ru': ('RU',),
    'amazon_us': ('US', 'CA'),
    'amazon_eu': ('DE', 'UK', 'FR', 'IT', 'ES'),
    'amazon_me': ('AE', 'SA'),
    'tiktok_us': ('US',),
    'tiktok_eu': ('UK', 'DE', 'FR', 'IT', 'ES', 'IE', 'AT', 'BE', 'NL', 'PL'),
    'tiktok_me': ('SA', 'AE'),
    'mercado_mx': ('MLM',),
    'mercado_br': ('MLB',),
    'mercado_cl': ('MLC',),
    'mercado_co': ('MCO',),
    'sea_deferred': ('SG', 'MY', 'TH', 'VN', 'PH', 'ID'),
}

_TOPOLOGY_MARKETS: dict[str, frozenset[str]] = {
    'single_site': frozenset(market_profiles.MARKETS.keys()),
    'amazon_pan_eu': frozenset({'amazon_eu'}),
    'tiktok_sell_across_europe': frozenset({'tiktok_eu'}),
    'mercado_cbt': frozenset({'mercado_mx', 'mercado_br', 'mercado_cl', 'mercado_co'}),
}
_TOPOLOGY_FULFILLMENT_MODES: dict[str, frozenset[str]] = {
    'amazon_pan_eu': frozenset({'Pan-EU', 'FBA'}),
    'tiktok_sell_across_europe': frozenset({'FBT', '3PL', 'FBM'}),
    'mercado_cbt': frozenset({'CBT', 'FULL'}),
}
_VALID_PLATFORMS: frozenset[str] = frozenset(
    profile['platform'].lower() for profile in market_profiles.MARKETS.values()
)

_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_CATEGORY_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,63}$')
_HS_CHARS_RE = re.compile(r'^[0-9][0-9.\s-]{4,19}[0-9]$')
_META_KEY_RE = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
_FORBIDDEN_META_TOKENS = (
    'secret',
    'password',
    'passwd',
    'token',
    'api_key',
    'apikey',
    'private_key',
    'authorization',
    'cookie',
    'credential',
)

_MAX_MONEY = Decimal('1000000000000')
MAX_METADATA_KEYS = 20
MAX_METADATA_BYTES = 4096

READ_ONLY = frozenset({
    'commerce_canonical_catalog_get',
})

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_canonical_catalog_get',
        'description': (
            '只读查询多站点标准商品目录（Canonical SKU -> 市场/站点上架映射、'
            'Amazon Pan-EU / TikTok 欧区 / Mercado Libre CBT 拓扑与实时合规金库就绪度汇总）；'
            '零写库、不发起外部调用。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'canonical_sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'market_id': {'type': 'string', 'enum': list(market_profiles.MARKET_IDS)},
                'platform': {'type': 'string', 'minLength': 1, 'maxLength': 40},
                'channel_topology': {'type': 'string', 'enum': list(CHANNEL_TOPOLOGIES)},
                'listing_state': {'type': 'string', 'enum': list(LISTING_STATES)},
                'product_status': {'type': 'string', 'enum': list(PRODUCT_STATUSES)},
                'include_compliance': {'type': 'boolean'},
                'as_of_date': {'type': 'string', 'minLength': 10, 'maxLength': 10},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 500},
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
    {
        'name': 'commerce_canonical_product_upsert',
        'description': (
            '按显式确认、幂等键与版本哈希防并发覆盖，原子创建或更新多站点标准商品主档'
            '（Canonical SKU、品类、HS 编码、精确重量/尺寸/采购成本）；仅写本机账本。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'canonical_sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'title': {'type': 'string', 'minLength': 1, 'maxLength': 200},
                'category': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'hs_code': {'type': 'string', 'minLength': 0, 'maxLength': 24},
                'weight_g': {'type': 'integer', 'minimum': 1, 'maximum': 1000000},
                'dimensions_mm': {'type': 'object'},
                'unit_cost_cny': {'type': 'string', 'minLength': 1, 'maxLength': 32},
                'currency': {'type': 'string', 'minLength': 3, 'maxLength': 3},
                'status': {'type': 'string', 'enum': list(PRODUCT_STATUSES)},
                'metadata': {'type': 'object'},
                'expected_record_sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64},
                'confirmed': {'type': 'boolean'},
                'idempotency_key': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'actor': {'type': 'string', 'minLength': 1, 'maxLength': 80},
            },
            'required': [
                'canonical_sku',
                'title',
                'category',
                'confirmed',
                'idempotency_key',
            ],
            'additionalProperties': False,
        },
        'annotations': {
            'readOnlyHint': False,
            'destructiveHint': False,
            'openWorldHint': False,
        },
    },
    {
        'name': 'commerce_market_listing_upsert',
        'description': (
            '按显式确认、幂等键与版本哈希防并发覆盖，原子维护 Canonical SKU 对应的目标市场/站点映射'
            '（含 Pan-EU/CBT 拓扑、履约模式、精确 Decimal 售价与东南亚延后拦截）；仅写本机账本。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'canonical_sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'market_id': {'type': 'string', 'enum': list(market_profiles.MARKET_IDS)},
                'site_code': {'type': 'string', 'minLength': 2, 'maxLength': 8},
                'fulfillment_mode': {'type': 'string', 'minLength': 1, 'maxLength': 40},
                'parent_external_id': {'type': 'string', 'minLength': 0, 'maxLength': 160},
                'site_external_id': {'type': 'string', 'minLength': 0, 'maxLength': 160},
                'channel_topology': {'type': 'string', 'enum': list(CHANNEL_TOPOLOGIES)},
                'listing_state': {'type': 'string', 'enum': list(LISTING_STATES)},
                'price_amount': {'type': 'string', 'minLength': 1, 'maxLength': 32},
                'price_currency': {'type': 'string', 'minLength': 3, 'maxLength': 3},
                'metadata': {'type': 'object'},
                'expected_record_sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64},
                'confirmed': {'type': 'boolean'},
                'idempotency_key': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'actor': {'type': 'string', 'minLength': 1, 'maxLength': 80},
            },
            'required': [
                'canonical_sku',
                'market_id',
                'site_code',
                'fulfillment_mode',
                'confirmed',
                'idempotency_key',
            ],
            'additionalProperties': False,
        },
        'annotations': {
            'readOnlyHint': False,
            'destructiveHint': False,
            'openWorldHint': False,
        },
    },
)

MCP_ANNOTATIONS: dict[str, dict[str, bool]] = {
    spec['name']: dict(spec['annotations']) for spec in TOOL_SPECS
}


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


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_utc() -> date:
    return datetime.now(timezone.utc).date()


def _clean_text(value: Any, *, max_len: int, err: str) -> str:
    if type(value) is not str or _CONTROL_RE.search(value):
        raise ValueError(err)
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len:
        raise ValueError(err)
    return cleaned


def _clean_optional_text(value: Any, *, max_len: int, err: str) -> str:
    if value is None:
        return ''
    if type(value) is not str or _CONTROL_RE.search(value):
        raise ValueError(err)
    cleaned = value.strip()
    if len(cleaned) > max_len:
        raise ValueError(err)
    return cleaned


def _validate_sha256(value: Any, *, err: str) -> str:
    if type(value) is not str or _CONTROL_RE.search(value):
        raise ValueError(err)
    cleaned = value.strip()
    if not _SHA256_RE.fullmatch(cleaned):
        raise ValueError(err)
    return cleaned


def _resolve_as_of_date(value: Any) -> date:
    if value is None:
        return _today_utc()
    if type(value) is not str or _CONTROL_RE.search(value):
        raise ValueError('invalid_as_of_date')
    cleaned = value.strip()
    if not _DATE_RE.fullmatch(cleaned):
        raise ValueError('invalid_as_of_date')
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        raise ValueError('invalid_as_of_date') from None


def _validate_market_id(value: Any) -> str:
    cleaned = _clean_text(value, max_len=64, err='invalid_market_id').lower()
    if cleaned not in market_profiles.MARKETS:
        raise ValueError(f'unknown_market_id:{cleaned}')
    return cleaned


def _validate_category(value: Any) -> str:
    cleaned = _clean_text(value, max_len=64, err='invalid_category').lower()
    if not _CATEGORY_RE.fullmatch(cleaned):
        raise ValueError('invalid_category')
    if cleaned in market_profiles.PROHIBITED_CATEGORIES:
        raise ValueError('canonical_prohibited_category')
    return cleaned


def _validate_hs_code(value: Any) -> str:
    cleaned = _clean_optional_text(value, max_len=24, err='invalid_hs_code')
    if not cleaned:
        return ''
    if not _HS_CHARS_RE.fullmatch(cleaned) or re.search(r'[.\s-]{2,}', cleaned):
        raise ValueError('invalid_hs_code')
    digits = re.sub(r'[.\s-]', '', cleaned)
    if not (6 <= len(digits) <= 10):
        raise ValueError('invalid_hs_code')
    return cleaned


def _validate_weight_g(value: Any) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not (1 <= value <= 1_000_000):
        raise ValueError('invalid_weight_g')
    return value


def _validate_dimensions_mm(value: Any) -> dict[str, int] | None:
    if value is None:
        return None
    if type(value) is not dict or set(value) != {'length', 'width', 'height'}:
        raise ValueError('invalid_dimensions_mm')
    out: dict[str, int] = {}
    for key in ('length', 'width', 'height'):
        dim = value[key]
        if type(dim) is not int or not (1 <= dim <= 10_000):
            raise ValueError('invalid_dimensions_mm')
        out[key] = dim
    return out


def _parse_positive_decimal(value: Any, *, err: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError(err)
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text or len(text) > 32 or _CONTROL_RE.search(text) or ',' in text or 'e' in text or 'E' in text:
            raise ValueError(err)
        try:
            dec = Decimal(text)
        except InvalidOperation:
            raise ValueError(err) from None
    else:
        raise ValueError(err)
    if not dec.is_finite() or dec <= Decimal('0') or dec > _MAX_MONEY:
        raise ValueError(err)
    exp = dec.as_tuple().exponent
    if not isinstance(exp, int) or exp < -4 or exp > 12:
        raise ValueError(err)
    return format(dec, 'f')


def _validate_currency(value: Any, *, err: str = 'invalid_currency') -> str:
    cleaned = _clean_text(value, max_len=8, err=err).upper()
    if cleaned not in CURRENCIES:
        raise ValueError(err)
    return cleaned


def _validate_metadata(metadata: Any) -> dict[str, Any]:
    if metadata is None:
        return {}
    if type(metadata) is not dict or len(metadata) > MAX_METADATA_KEYS:
        raise ValueError('invalid_metadata')
    cleaned: dict[str, Any] = {}
    for raw_key, raw_val in metadata.items():
        if type(raw_key) is not str or not _META_KEY_RE.fullmatch(raw_key):
            raise ValueError('invalid_metadata')
        lower_key = raw_key.lower()
        if any(tok in lower_key for tok in _FORBIDDEN_META_TOKENS):
            raise ValueError('canonical_metadata_secret_key_forbidden')
        if raw_val is None or type(raw_val) is bool:
            cleaned[raw_key] = raw_val
        elif type(raw_val) is int:
            if abs(raw_val) > 9_007_199_254_740_991:
                raise ValueError('invalid_metadata')
            cleaned[raw_key] = raw_val
        elif type(raw_val) is str:
            if len(raw_val) > 300 or _CONTROL_RE.search(raw_val):
                raise ValueError('invalid_metadata')
            cleaned[raw_key] = raw_val.strip()
        elif type(raw_val) is list:
            if len(raw_val) > 32:
                raise ValueError('invalid_metadata')
            items: list[str] = []
            for elem in raw_val:
                if type(elem) is not str or len(elem) > 120 or _CONTROL_RE.search(elem):
                    raise ValueError('invalid_metadata')
                items.append(elem.strip())
            cleaned[raw_key] = items
        else:
            raise ValueError('invalid_metadata')
    if len(encoded(cleaned).encode('utf-8')) > MAX_METADATA_BYTES:
        raise ValueError('invalid_metadata')
    return cleaned


def _validate_limit(value: Any) -> int:
    if type(value) is not int or not (1 <= value <= 500):
        raise ValueError('invalid_limit')
    return value


def _compute_product_sha256(
    *,
    canonical_sku: str,
    title: str,
    category: str,
    hs_code: str,
    weight_g: int | None,
    dimensions_mm: dict[str, int] | None,
    unit_cost_cny: str | None,
    currency: str,
    status: str,
    metadata: dict[str, Any],
    revision: int,
) -> str:
    return digest({
        'canonical_sku': canonical_sku,
        'title': title,
        'category': category,
        'hs_code': hs_code,
        'weight_g': weight_g,
        'dimensions_mm': dimensions_mm,
        'unit_cost_cny': unit_cost_cny,
        'currency': currency,
        'status': status,
        'metadata': metadata,
        'revision': revision,
    })


def _compute_listing_sha256(
    *,
    listing_id: str,
    canonical_sku: str,
    market_id: str,
    platform: str,
    site_code: str,
    parent_external_id: str,
    site_external_id: str,
    fulfillment_mode: str,
    channel_topology: str,
    listing_state: str,
    price_amount: str | None,
    price_currency: str | None,
    metadata: dict[str, Any],
    revision: int,
) -> str:
    return digest({
        'listing_id': listing_id,
        'canonical_sku': canonical_sku,
        'market_id': market_id,
        'platform': platform,
        'site_code': site_code,
        'parent_external_id': parent_external_id,
        'site_external_id': site_external_id,
        'fulfillment_mode': fulfillment_mode,
        'channel_topology': channel_topology,
        'listing_state': listing_state,
        'price_amount': price_amount,
        'price_currency': price_currency,
        'metadata': metadata,
        'revision': revision,
    })


class CanonicalCatalog:
    """Multi-site Canonical Product -> Market Listing directory with Compliance Vault rollups."""

    _PRODUCT_COLS = (
        'canonical_sku, title, category, hs_code, weight_g, dimensions_mm_json, '
        'unit_cost_cny, currency, status, revision, record_sha256, metadata_json, '
        'actor, updated_at'
    )
    _LISTING_COLS = (
        'listing_id, canonical_sku, market_id, platform, site_code, '
        'parent_external_id, site_external_id, fulfillment_mode, channel_topology, '
        'listing_state, price_amount, price_currency, revision, record_sha256, '
        'metadata_json, actor, updated_at'
    )

    def __init__(self, core, compliance_vault=None):
        if hasattr(core, 'core'):
            self.core = core.core
            self.compliance_vault = (
                compliance_vault
                if compliance_vault is not None
                else getattr(core, 'compliance_vault', None)
            )
        else:
            self.core = core
            self.compliance_vault = compliance_vault
        self._lock = threading.Lock()
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS canonical_products ('
                'canonical_sku TEXT PRIMARY KEY,'
                'title TEXT NOT NULL,'
                'category TEXT NOT NULL,'
                'hs_code TEXT NOT NULL DEFAULT "",'
                'weight_g INTEGER,'
                'dimensions_mm_json TEXT,'
                'unit_cost_cny TEXT,'
                'currency TEXT NOT NULL DEFAULT "CNY",'
                'status TEXT NOT NULL DEFAULT "draft",'
                'revision INTEGER NOT NULL DEFAULT 1,'
                'record_sha256 TEXT NOT NULL,'
                'metadata_json TEXT NOT NULL DEFAULT "{}",'
                'actor TEXT NOT NULL,'
                'updated_at TEXT NOT NULL'
                ')'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS market_listings ('
                'listing_id TEXT PRIMARY KEY,'
                'canonical_sku TEXT NOT NULL REFERENCES canonical_products(canonical_sku),'
                'market_id TEXT NOT NULL,'
                'platform TEXT NOT NULL,'
                'site_code TEXT NOT NULL,'
                'parent_external_id TEXT NOT NULL DEFAULT "",'
                'site_external_id TEXT NOT NULL DEFAULT "",'
                'fulfillment_mode TEXT NOT NULL,'
                'channel_topology TEXT NOT NULL DEFAULT "single_site",'
                'listing_state TEXT NOT NULL DEFAULT "draft",'
                'price_amount TEXT,'
                'price_currency TEXT,'
                'revision INTEGER NOT NULL DEFAULT 1,'
                'record_sha256 TEXT NOT NULL,'
                'metadata_json TEXT NOT NULL DEFAULT "{}",'
                'actor TEXT NOT NULL,'
                'updated_at TEXT NOT NULL,'
                'UNIQUE(canonical_sku, market_id, site_code)'
                ')'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_ml_canonical_sku '
                'ON market_listings(canonical_sku)'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_ml_market_state '
                'ON market_listings(market_id, listing_state)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS canonical_catalog_requests ('
                'idempotency_key TEXT PRIMARY KEY,'
                'action_kind TEXT NOT NULL,'
                'request_sha256 TEXT NOT NULL,'
                'target_id TEXT NOT NULL,'
                'response_json TEXT NOT NULL,'
                'created_at TEXT NOT NULL'
                ')'
            )

    @staticmethod
    def _row_to_product(row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            'canonical_sku': row[0],
            'title': row[1],
            'category': row[2],
            'hs_code': row[3],
            'weight_g': int(row[4]) if row[4] is not None else None,
            'dimensions_mm': json.loads(row[5]) if row[5] is not None else None,
            'unit_cost_cny': row[6],
            'currency': row[7],
            'status': row[8],
            'revision': int(row[9]),
            'record_sha256': row[10],
            'metadata': json.loads(row[11]),
            'actor': row[12],
            'updated_at': row[13],
        }

    @staticmethod
    def _row_to_listing(row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            'listing_id': row[0],
            'canonical_sku': row[1],
            'market_id': row[2],
            'platform': row[3],
            'site_code': row[4],
            'parent_external_id': row[5],
            'site_external_id': row[6],
            'fulfillment_mode': row[7],
            'channel_topology': row[8],
            'listing_state': row[9],
            'price_amount': row[10],
            'price_currency': row[11],
            'revision': int(row[12]),
            'record_sha256': row[13],
            'metadata': json.loads(row[14]),
            'actor': row[15],
            'updated_at': row[16],
        }

    def upsert_product(
        self,
        *,
        canonical_sku: str,
        title: str,
        category: str,
        confirmed: bool,
        idempotency_key: str,
        hs_code: str = '',
        weight_g: int | None = None,
        dimensions_mm: Mapping[str, Any] | None = None,
        unit_cost_cny: Any = None,
        currency: str = 'CNY',
        status: str = 'draft',
        metadata: Mapping[str, Any] | None = None,
        expected_record_sha256: str | None = None,
        actor: str = 'operator',
    ) -> dict[str, Any]:
        """Atomically create or update a canonical product record."""
        if confirmed is not True:
            raise ValueError('confirmation_required')

        clean_sku = _clean_text(canonical_sku, max_len=128, err='invalid_canonical_sku')
        clean_title = _clean_text(title, max_len=200, err='invalid_title')
        clean_category = _validate_category(category)
        clean_hs = _validate_hs_code(hs_code)
        clean_weight = _validate_weight_g(weight_g)
        clean_dims = _validate_dimensions_mm(dimensions_mm)
        clean_cost = _parse_positive_decimal(unit_cost_cny, err='invalid_unit_cost_cny')
        clean_currency = _validate_currency(currency, err='invalid_currency')
        if clean_cost is not None and clean_currency != 'CNY':
            raise ValueError('invalid_currency')
        clean_status = _clean_text(status, max_len=20, err='invalid_product_status').lower()
        if clean_status not in PRODUCT_STATUSES:
            raise ValueError('invalid_product_status')
        clean_meta = _validate_metadata(metadata)
        clean_expected = (
            None
            if expected_record_sha256 is None
            else _validate_sha256(expected_record_sha256, err='invalid_expected_record_sha256')
        )
        clean_key = _clean_text(idempotency_key, max_len=160, err='invalid_idempotency_key')
        clean_actor = _clean_text(actor, max_len=80, err='invalid_actor')

        request_sha = digest({
            'action_kind': 'product_upsert',
            'canonical_sku': clean_sku,
            'title': clean_title,
            'category': clean_category,
            'hs_code': clean_hs,
            'weight_g': clean_weight,
            'dimensions_mm': clean_dims,
            'unit_cost_cny': clean_cost,
            'currency': clean_currency,
            'status': clean_status,
            'metadata': clean_meta,
            'expected_record_sha256': clean_expected,
            'actor': clean_actor,
        })

        with self._lock:
            with self.core.atomic() as db:
                prev_req = db.execute(
                    'SELECT action_kind, request_sha256, response_json '
                    'FROM canonical_catalog_requests WHERE idempotency_key=?',
                    (clean_key,),
                ).fetchone()
                if prev_req is not None:
                    if prev_req[0] == 'product_upsert' and hmac.compare_digest(prev_req[1], request_sha):
                        stored = json.loads(prev_req[2])
                        return {**stored, 'reused': True}
                    raise ValueError('idempotency_conflict')

                existing = db.execute(
                    f'SELECT {self._PRODUCT_COLS} FROM canonical_products WHERE canonical_sku=?',
                    (clean_sku,),
                ).fetchone()

                if existing is None:
                    if clean_expected is not None:
                        raise ValueError('canonical_record_changed')
                    revision = 1
                    action = 'created'
                else:
                    if clean_expected is None:
                        raise ValueError('canonical_expected_record_sha256_required')
                    if not hmac.compare_digest(existing[10], clean_expected):
                        raise ValueError('canonical_record_changed')
                    revision = int(existing[9]) + 1
                    action = 'updated'

                now_ts = _now_iso()
                record_sha = _compute_product_sha256(
                    canonical_sku=clean_sku,
                    title=clean_title,
                    category=clean_category,
                    hs_code=clean_hs,
                    weight_g=clean_weight,
                    dimensions_mm=clean_dims,
                    unit_cost_cny=clean_cost,
                    currency=clean_currency,
                    status=clean_status,
                    metadata=clean_meta,
                    revision=revision,
                )
                dims_json = None if clean_dims is None else encoded(clean_dims)
                row = (
                    clean_sku,
                    clean_title,
                    clean_category,
                    clean_hs,
                    clean_weight,
                    dims_json,
                    clean_cost,
                    clean_currency,
                    clean_status,
                    revision,
                    record_sha,
                    encoded(clean_meta),
                    clean_actor,
                    now_ts,
                )
                if existing is None:
                    db.execute(
                        'INSERT INTO canonical_products VALUES '
                        '(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        row,
                    )
                else:
                    db.execute(
                        'UPDATE canonical_products SET '
                        'title=?, category=?, hs_code=?, weight_g=?, dimensions_mm_json=?, '
                        'unit_cost_cny=?, currency=?, status=?, revision=?, record_sha256=?, '
                        'metadata_json=?, actor=?, updated_at=? '
                        'WHERE canonical_sku=?',
                        (
                            clean_title,
                            clean_category,
                            clean_hs,
                            clean_weight,
                            dims_json,
                            clean_cost,
                            clean_currency,
                            clean_status,
                            revision,
                            record_sha,
                            encoded(clean_meta),
                            clean_actor,
                            now_ts,
                            clean_sku,
                        ),
                    )

                product = self._row_to_product(row)
                response = {
                    'schema': SCHEMA_PRODUCT_UPSERT,
                    'action': action,
                    'reused': False,
                    'idempotency_key': clean_key,
                    'product': product,
                    'persisted': True,
                    'external_execution_allowed': False,
                }
                db.execute(
                    'INSERT INTO canonical_catalog_requests VALUES (?,?,?,?,?,?)',
                    (clean_key, 'product_upsert', request_sha, clean_sku, encoded(response), now_ts),
                )
                return response

    def upsert_listing(
        self,
        *,
        canonical_sku: str,
        market_id: str,
        site_code: str,
        fulfillment_mode: str,
        confirmed: bool,
        idempotency_key: str,
        parent_external_id: str = '',
        site_external_id: str = '',
        channel_topology: str = 'single_site',
        listing_state: str = 'draft',
        price_amount: Any = None,
        price_currency: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        expected_record_sha256: str | None = None,
        actor: str = 'operator',
    ) -> dict[str, Any]:
        """Atomically create or update a market/site listing bound to a canonical product."""
        if confirmed is not True:
            raise ValueError('confirmation_required')

        clean_sku = _clean_text(canonical_sku, max_len=128, err='invalid_canonical_sku')
        clean_market = _validate_market_id(market_id)
        profile = market_profiles.MARKETS[clean_market]
        platform = profile['platform']

        clean_site = _clean_text(site_code, max_len=8, err='invalid_site_code_for_market').upper()
        allowed_sites = MARKET_SITE_CODES[clean_market]
        if clean_site not in allowed_sites:
            raise ValueError('invalid_site_code_for_market')

        raw_mode = _clean_text(fulfillment_mode, max_len=40, err='invalid_fulfillment_mode')
        mode_lookup = {m.upper(): m for m in profile['fulfillment_modes']}
        clean_mode = mode_lookup.get(raw_mode.upper())
        if clean_mode is None:
            raise ValueError(f'unsupported_fulfillment_mode:{raw_mode}')

        clean_topology = _clean_text(channel_topology, max_len=40, err='invalid_channel_topology').lower()
        if clean_topology not in CHANNEL_TOPOLOGIES:
            raise ValueError('invalid_channel_topology')
        if clean_market not in _TOPOLOGY_MARKETS[clean_topology]:
            raise ValueError('invalid_channel_topology_for_market')
        allowed_topo_modes = _TOPOLOGY_FULFILLMENT_MODES.get(clean_topology)
        if allowed_topo_modes is not None and clean_mode not in allowed_topo_modes:
            raise ValueError('invalid_fulfillment_mode_for_topology')

        clean_state = _clean_text(listing_state, max_len=20, err='invalid_listing_state').lower()
        if clean_state not in LISTING_STATES:
            raise ValueError('invalid_listing_state')

        # Tier 4 deferred SEA policy: fail-closed rejection on ready/active activation
        if clean_market == 'sea_deferred' and clean_state in ('ready', 'active'):
            raise ValueError('sea_deferred_activation_blocked')

        clean_parent_ext = _clean_optional_text(parent_external_id, max_len=160, err='invalid_parent_external_id')
        clean_site_ext = _clean_optional_text(site_external_id, max_len=160, err='invalid_site_external_id')

        clean_price = _parse_positive_decimal(price_amount, err='invalid_price_amount')
        clean_price_ccy: str | None = None
        if price_currency is not None:
            clean_price_ccy = _clean_text(price_currency, max_len=8, err='invalid_price_currency_for_market').upper()
            if clean_price_ccy not in profile['currencies']:
                raise ValueError('invalid_price_currency_for_market')

        if clean_price is not None and clean_price_ccy is None:
            raise ValueError('invalid_price_currency_for_market')
        if clean_price is None and clean_price_ccy is not None:
            raise ValueError('invalid_price_amount')
        if clean_state in ('ready', 'active') and (clean_price is None or clean_price_ccy is None):
            raise ValueError('listing_price_required_for_activation')

        clean_meta = _validate_metadata(metadata)
        clean_expected = (
            None
            if expected_record_sha256 is None
            else _validate_sha256(expected_record_sha256, err='invalid_expected_record_sha256')
        )
        clean_key = _clean_text(idempotency_key, max_len=160, err='invalid_idempotency_key')
        clean_actor = _clean_text(actor, max_len=80, err='invalid_actor')

        listing_id = 'mlst_' + digest([clean_sku, clean_market, clean_site])[:24]
        request_sha = digest({
            'action_kind': 'listing_upsert',
            'canonical_sku': clean_sku,
            'market_id': clean_market,
            'site_code': clean_site,
            'fulfillment_mode': clean_mode,
            'parent_external_id': clean_parent_ext,
            'site_external_id': clean_site_ext,
            'channel_topology': clean_topology,
            'listing_state': clean_state,
            'price_amount': clean_price,
            'price_currency': clean_price_ccy,
            'metadata': clean_meta,
            'expected_record_sha256': clean_expected,
            'actor': clean_actor,
        })

        with self._lock:
            with self.core.atomic() as db:
                prev_req = db.execute(
                    'SELECT action_kind, request_sha256, response_json '
                    'FROM canonical_catalog_requests WHERE idempotency_key=?',
                    (clean_key,),
                ).fetchone()
                if prev_req is not None:
                    if prev_req[0] == 'listing_upsert' and hmac.compare_digest(prev_req[1], request_sha):
                        stored = json.loads(prev_req[2])
                        return {**stored, 'reused': True}
                    raise ValueError('idempotency_conflict')

                parent_row = db.execute(
                    'SELECT canonical_sku, status FROM canonical_products WHERE canonical_sku=?',
                    (clean_sku,),
                ).fetchone()
                if parent_row is None:
                    raise ValueError('canonical_product_not_found')
                if parent_row[1] == 'archived' and clean_state in ('ready', 'active'):
                    raise ValueError('canonical_product_archived')

                existing = db.execute(
                    f'SELECT {self._LISTING_COLS} FROM market_listings '
                    'WHERE canonical_sku=? AND market_id=? AND site_code=?',
                    (clean_sku, clean_market, clean_site),
                ).fetchone()

                if existing is None:
                    if clean_expected is not None:
                        raise ValueError('canonical_record_changed')
                    revision = 1
                    action = 'created'
                else:
                    if clean_expected is None:
                        raise ValueError('canonical_expected_record_sha256_required')
                    if not hmac.compare_digest(existing[13], clean_expected):
                        raise ValueError('canonical_record_changed')
                    revision = int(existing[12]) + 1
                    action = 'updated'

                now_ts = _now_iso()
                record_sha = _compute_listing_sha256(
                    listing_id=listing_id,
                    canonical_sku=clean_sku,
                    market_id=clean_market,
                    platform=platform,
                    site_code=clean_site,
                    parent_external_id=clean_parent_ext,
                    site_external_id=clean_site_ext,
                    fulfillment_mode=clean_mode,
                    channel_topology=clean_topology,
                    listing_state=clean_state,
                    price_amount=clean_price,
                    price_currency=clean_price_ccy,
                    metadata=clean_meta,
                    revision=revision,
                )
                row = (
                    listing_id,
                    clean_sku,
                    clean_market,
                    platform,
                    clean_site,
                    clean_parent_ext,
                    clean_site_ext,
                    clean_mode,
                    clean_topology,
                    clean_state,
                    clean_price,
                    clean_price_ccy,
                    revision,
                    record_sha,
                    encoded(clean_meta),
                    clean_actor,
                    now_ts,
                )
                if existing is None:
                    db.execute(
                        'INSERT INTO market_listings VALUES '
                        '(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        row,
                    )
                else:
                    db.execute(
                        'UPDATE market_listings SET '
                        'platform=?, parent_external_id=?, site_external_id=?, '
                        'fulfillment_mode=?, channel_topology=?, listing_state=?, '
                        'price_amount=?, price_currency=?, revision=?, record_sha256=?, '
                        'metadata_json=?, actor=?, updated_at=? '
                        'WHERE listing_id=?',
                        (
                            platform,
                            clean_parent_ext,
                            clean_site_ext,
                            clean_mode,
                            clean_topology,
                            clean_state,
                            clean_price,
                            clean_price_ccy,
                            revision,
                            record_sha,
                            encoded(clean_meta),
                            clean_actor,
                            now_ts,
                            listing_id,
                        ),
                    )

                listing = self._row_to_listing(row)
                response = {
                    'schema': SCHEMA_LISTING_UPSERT,
                    'action': action,
                    'reused': False,
                    'idempotency_key': clean_key,
                    'listing': listing,
                    'persisted': True,
                    'external_execution_allowed': False,
                }
                db.execute(
                    'INSERT INTO canonical_catalog_requests VALUES (?,?,?,?,?,?)',
                    (clean_key, 'listing_upsert', request_sha, listing_id, encoded(response), now_ts),
                )
                return response

    def _eval_listing_compliance(
        self,
        *,
        canonical_sku: str,
        market_id: str,
        category: str,
        fulfillment_mode: str,
        as_of_iso: str,
    ) -> dict[str, Any]:
        vault = self.compliance_vault
        eval_fn = getattr(vault, 'evaluate_gate', None) if vault is not None else None
        if not callable(eval_fn):
            return {
                'vault_available': False,
                'status': 'UNAVAILABLE',
                'preflight_status': None,
                'missing_certs': [],
                'expired_count': 0,
                'revoked_count': 0,
                'expiring_soon_count': 0,
                'blocking_reasons': ['compliance_vault_unavailable'],
                'expiring_reasons': [],
                'as_of_date': as_of_iso,
            }
        try:
            gate = eval_fn(
                canonical_sku,
                market_id,
                category=category,
                fulfillment_mode=fulfillment_mode,
                as_of_date=as_of_iso,
            )
            if not isinstance(gate, Mapping) or gate.get('status') not in ('PASS', 'BLOCKED'):
                raise ValueError('invalid_compliance_gate_payload')
            return {
                'vault_available': True,
                'status': gate['status'],
                'preflight_status': gate.get('preflight_status'),
                'missing_certs': list(gate.get('missing_certs') or []),
                'expired_count': len(gate.get('expired_certs') or []),
                'revoked_count': len(gate.get('revoked_certs') or []),
                'expiring_soon_count': len(gate.get('expiring_soon') or []),
                'blocking_reasons': list(gate.get('blocking_reasons') or []),
                'expiring_reasons': list(gate.get('expiring_reasons') or []),
                'as_of_date': gate.get('as_of_date', as_of_iso),
            }
        except Exception:
            return {
                'vault_available': False,
                'status': 'UNAVAILABLE',
                'preflight_status': None,
                'missing_certs': [],
                'expired_count': 0,
                'revoked_count': 0,
                'expiring_soon_count': 0,
                'blocking_reasons': ['compliance_vault_unavailable'],
                'expiring_reasons': [],
                'as_of_date': as_of_iso,
            }

    @staticmethod
    def _compute_listing_readiness(
        product: dict[str, Any],
        listing: dict[str, Any],
        compliance_gate: dict[str, Any] | None,
        *,
        include_compliance: bool,
    ) -> tuple[str, list[str]]:
        blockers: list[str] = []
        holds: list[str] = []

        if listing['market_id'] == 'sea_deferred':
            blockers.append('sea_deferred_market')
        if product['status'] == 'archived':
            blockers.append('canonical_product_archived')
        if listing['listing_state'] == 'blocked':
            blockers.append('listing_state_blocked')
        if listing['price_amount'] is None or listing['price_currency'] is None:
            blockers.append('missing_listing_price')

        if include_compliance:
            if compliance_gate is None or not compliance_gate.get('vault_available'):
                blockers.append('compliance_vault_unavailable')
            elif (
                compliance_gate['status'] != 'PASS'
                or compliance_gate.get('preflight_status') == 'STOP'
                or bool(compliance_gate.get('missing_certs'))
            ):
                if compliance_gate.get('preflight_status') == 'STOP':
                    blockers.append('compliance_preflight_stop')
                for missing_code in compliance_gate.get('missing_certs') or []:
                    token = f'missing_cert:{missing_code}'
                    if token not in blockers:
                        blockers.append(token)
                for reason in compliance_gate.get('blocking_reasons') or []:
                    if reason not in blockers:
                        blockers.append(reason)
                if not any(
                    r not in ('sea_deferred_market', 'canonical_product_archived', 'listing_state_blocked', 'missing_listing_price')
                    for r in blockers
                ):
                    blockers.append('compliance_gate_blocked')
            elif compliance_gate.get('expiring_soon_count', 0) > 0:
                holds.append('compliance_cert_expiring_soon')
                for reason in compliance_gate.get('expiring_reasons') or []:
                    if reason not in holds:
                        holds.append(reason)
        else:
            holds.append('compliance_not_evaluated')

        if product['status'] not in ('active', 'archived'):
            holds.append('canonical_product_not_active')
        if listing['listing_state'] in ('draft', 'paused'):
            holds.append('listing_state_not_live')

        if blockers:
            return 'BLOCKED', blockers
        if holds:
            return 'HOLD', holds
        return 'READY', []

    def get_catalog(
        self,
        *,
        canonical_sku: str | None = None,
        market_id: str | None = None,
        platform: str | None = None,
        channel_topology: str | None = None,
        listing_state: str | None = None,
        product_status: str | None = None,
        include_compliance: bool = True,
        as_of_date: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Read-only catalog + cross-market compliance readiness rollup (zero SQLite writes)."""
        clean_sku = None if canonical_sku is None else _clean_text(canonical_sku, max_len=128, err='invalid_canonical_sku')
        clean_market = None if market_id is None else _validate_market_id(market_id)
        clean_platform: str | None = None
        if platform is not None:
            clean_platform = _clean_text(platform, max_len=40, err='unsupported_platform').lower()
            if clean_platform not in _VALID_PLATFORMS:
                raise ValueError('unsupported_platform')
        clean_topology: str | None = None
        if channel_topology is not None:
            clean_topology = _clean_text(channel_topology, max_len=40, err='invalid_channel_topology').lower()
            if clean_topology not in CHANNEL_TOPOLOGIES:
                raise ValueError('invalid_channel_topology')
        clean_lstate: str | None = None
        if listing_state is not None:
            clean_lstate = _clean_text(listing_state, max_len=20, err='invalid_listing_state').lower()
            if clean_lstate not in LISTING_STATES:
                raise ValueError('invalid_listing_state')
        clean_pstatus: str | None = None
        if product_status is not None:
            clean_pstatus = _clean_text(product_status, max_len=20, err='invalid_product_status').lower()
            if clean_pstatus not in PRODUCT_STATUSES:
                raise ValueError('invalid_product_status')
        if type(include_compliance) is not bool:
            raise ValueError('invalid_include_compliance')
        as_of_iso = _resolve_as_of_date(as_of_date).isoformat()
        max_rows = _validate_limit(limit)

        p_clauses: list[str] = []
        p_params: list[Any] = []
        if clean_sku is not None:
            p_clauses.append('canonical_sku=?')
            p_params.append(clean_sku)
        if clean_pstatus is not None:
            p_clauses.append('status=?')
            p_params.append(clean_pstatus)
        p_where = (' WHERE ' + ' AND '.join(p_clauses)) if p_clauses else ''

        l_clauses: list[str] = []
        l_params: list[Any] = []
        if clean_sku is not None:
            l_clauses.append('canonical_sku=?')
            l_params.append(clean_sku)
        if clean_market is not None:
            l_clauses.append('market_id=?')
            l_params.append(clean_market)
        if clean_platform is not None:
            l_clauses.append('platform=?')
            l_params.append(clean_platform)
        if clean_topology is not None:
            l_clauses.append('channel_topology=?')
            l_params.append(clean_topology)
        if clean_lstate is not None:
            l_clauses.append('listing_state=?')
            l_params.append(clean_lstate)
        l_where = (' WHERE ' + ' AND '.join(l_clauses)) if l_clauses else ''

        has_listing_filter = any(
            x is not None for x in (clean_market, clean_platform, clean_topology, clean_lstate)
        )

        with self.core.db() as db:
            p_rows = db.execute(
                f'SELECT {self._PRODUCT_COLS} FROM canonical_products{p_where} '
                'ORDER BY updated_at DESC, canonical_sku ASC',
                tuple(p_params),
            ).fetchall()
            l_rows = db.execute(
                f'SELECT {self._LISTING_COLS} FROM market_listings{l_where} '
                'ORDER BY canonical_sku ASC, market_id ASC, site_code ASC',
                tuple(l_params),
            ).fetchall()

        listings_by_sku: dict[str, list[dict[str, Any]]] = {}
        for row in l_rows:
            item = self._row_to_listing(row)
            listings_by_sku.setdefault(item['canonical_sku'], []).append(item)

        def _listing_sort_key(item: dict[str, Any]) -> tuple[int, str, str]:
            rank = market_profiles.MARKETS.get(item['market_id'], {}).get('priority_rank', 999)
            return (rank, item['market_id'], item['site_code'])

        enriched_products: list[dict[str, Any]] = []
        total_listings = 0
        ready_listings = 0
        hold_listings = 0
        blocked_listings = 0
        comp_pass = 0
        comp_blocked = 0
        comp_unavail = 0
        active_markets: set[str] = set()
        topologies: dict[str, int] = {}
        gate_cache: dict[tuple[str, str, str, str], dict[str, Any]] = {}

        for p_row in p_rows:
            product = self._row_to_product(p_row)
            raw_children = sorted(listings_by_sku.get(product['canonical_sku'], []), key=_listing_sort_key)
            if has_listing_filter and not raw_children:
                continue

            p_ready = p_hold = p_blocked = 0
            enriched_children: list[dict[str, Any]] = []
            for child in raw_children:
                comp_gate: dict[str, Any] | None = None
                if include_compliance:
                    cache_key = (
                        product['canonical_sku'],
                        child['market_id'],
                        product['category'],
                        child['fulfillment_mode'],
                    )
                    if cache_key not in gate_cache:
                        gate_cache[cache_key] = self._eval_listing_compliance(
                            canonical_sku=product['canonical_sku'],
                            market_id=child['market_id'],
                            category=product['category'],
                            fulfillment_mode=child['fulfillment_mode'],
                            as_of_iso=as_of_iso,
                        )
                    comp_gate = copy.deepcopy(gate_cache[cache_key])
                readiness, reasons = self._compute_listing_readiness(
                    product,
                    child,
                    comp_gate,
                    include_compliance=include_compliance,
                )
                enriched_children.append({
                    **child,
                    'compliance_gate': comp_gate,
                    'readiness': readiness,
                    'readiness_reasons': reasons,
                })
                total_listings += 1
                active_markets.add(child['market_id'])
                topo = child['channel_topology']
                topologies[topo] = topologies.get(topo, 0) + 1
                if readiness == 'READY':
                    ready_listings += 1
                    p_ready += 1
                elif readiness == 'HOLD':
                    hold_listings += 1
                    p_hold += 1
                else:
                    blocked_listings += 1
                    p_blocked += 1
                if comp_gate is not None:
                    if comp_gate['status'] == 'PASS':
                        comp_pass += 1
                    elif comp_gate['status'] == 'BLOCKED':
                        comp_blocked += 1
                    else:
                        comp_unavail += 1

            enriched_products.append({
                **product,
                'listing_count': len(enriched_children),
                'readiness_summary': {
                    'total': len(enriched_children),
                    'ready': p_ready,
                    'hold': p_hold,
                    'blocked': p_blocked,
                },
                'listings': enriched_children,
            })

        truncated = len(enriched_products) > max_rows
        page_products = enriched_products[:max_rows]

        return {
            'schema': SCHEMA_CATALOG,
            'as_of_date': as_of_iso,
            'include_compliance': include_compliance,
            'filters': {
                'canonical_sku': clean_sku,
                'market_id': clean_market,
                'platform': clean_platform,
                'channel_topology': clean_topology,
                'listing_state': clean_lstate,
                'product_status': clean_pstatus,
            },
            'count': len(page_products),
            'truncated': truncated,
            'summary': {
                'total_products': len(enriched_products),
                'total_listings': total_listings,
                'ready_listings': ready_listings,
                'hold_listings': hold_listings,
                'blocked_listings': blocked_listings,
                'compliance_pass_count': comp_pass,
                'compliance_blocked_count': comp_blocked,
                'compliance_unavailable_count': comp_unavail,
                'active_markets': sorted(
                    active_markets,
                    key=lambda mid: (market_profiles.MARKETS.get(mid, {}).get('priority_rank', 999), mid),
                ),
                'topologies': dict(sorted(topologies.items())),
            },
            'products': page_products,
            'market_site_codes': {k: list(v) for k, v in MARKET_SITE_CODES.items()},
            'channel_topologies': list(CHANNEL_TOPOLOGIES),
            'read_only': True,
            'external_execution_allowed': False,
        }

    def invoke(
        self,
        name: str,
        args: Mapping[str, Any] | None = None,
        *,
        actor: str = 'operator',
    ) -> dict[str, Any]:
        """Wave 2 MCP/service dispatcher for Canonical Catalog tools."""
        payload = {} if args is None else args
        if type(payload) is not dict:
            raise ValueError('invalid_arguments')

        if name == 'commerce_canonical_catalog_get':
            allowed = {
                'canonical_sku',
                'market_id',
                'platform',
                'channel_topology',
                'listing_state',
                'product_status',
                'include_compliance',
                'as_of_date',
                'limit',
            }
            if set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.get_catalog(
                canonical_sku=payload.get('canonical_sku'),
                market_id=payload.get('market_id'),
                platform=payload.get('platform'),
                channel_topology=payload.get('channel_topology'),
                listing_state=payload.get('listing_state'),
                product_status=payload.get('product_status'),
                include_compliance=payload.get('include_compliance', True),
                as_of_date=payload.get('as_of_date'),
                limit=payload.get('limit', 100),
            )

        if name == 'commerce_canonical_product_upsert':
            required = {
                'canonical_sku',
                'title',
                'category',
                'confirmed',
                'idempotency_key',
            }
            allowed = required | {
                'hs_code',
                'weight_g',
                'dimensions_mm',
                'unit_cost_cny',
                'currency',
                'status',
                'metadata',
                'expected_record_sha256',
                'actor',
            }
            if not required.issubset(payload) or set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.upsert_product(
                canonical_sku=payload['canonical_sku'],
                title=payload['title'],
                category=payload['category'],
                confirmed=payload['confirmed'],
                idempotency_key=payload['idempotency_key'],
                hs_code=payload.get('hs_code', ''),
                weight_g=payload.get('weight_g'),
                dimensions_mm=payload.get('dimensions_mm'),
                unit_cost_cny=payload.get('unit_cost_cny'),
                currency=payload.get('currency', 'CNY'),
                status=payload.get('status', 'draft'),
                metadata=payload.get('metadata'),
                expected_record_sha256=payload.get('expected_record_sha256'),
                actor=payload.get('actor', actor),
            )

        if name == 'commerce_market_listing_upsert':
            required = {
                'canonical_sku',
                'market_id',
                'site_code',
                'fulfillment_mode',
                'confirmed',
                'idempotency_key',
            }
            allowed = required | {
                'parent_external_id',
                'site_external_id',
                'channel_topology',
                'listing_state',
                'price_amount',
                'price_currency',
                'metadata',
                'expected_record_sha256',
                'actor',
            }
            if not required.issubset(payload) or set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.upsert_listing(
                canonical_sku=payload['canonical_sku'],
                market_id=payload['market_id'],
                site_code=payload['site_code'],
                fulfillment_mode=payload['fulfillment_mode'],
                confirmed=payload['confirmed'],
                idempotency_key=payload['idempotency_key'],
                parent_external_id=payload.get('parent_external_id', ''),
                site_external_id=payload.get('site_external_id', ''),
                channel_topology=payload.get('channel_topology', 'single_site'),
                listing_state=payload.get('listing_state', 'draft'),
                price_amount=payload.get('price_amount'),
                price_currency=payload.get('price_currency'),
                metadata=payload.get('metadata'),
                expected_record_sha256=payload.get('expected_record_sha256'),
                actor=payload.get('actor', actor),
            )

        raise ValueError('unknown_canonical_catalog_tool')


def invoke(
    name: str,
    args: Mapping[str, Any] | None = None,
    *,
    catalog: CanonicalCatalog,
    actor: str = 'operator',
) -> dict[str, Any]:
    """Module-level Wave 2 dispatcher delegating to a ``CanonicalCatalog``."""
    if not isinstance(catalog, CanonicalCatalog):
        raise ValueError('invalid_canonical_catalog')
    return catalog.invoke(name, args, actor=actor)
