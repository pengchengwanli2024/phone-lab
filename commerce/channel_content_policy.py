"""Dual-track channel content policy, MENA off-platform funnel & affiliate economics.

Implements Roadmap §4.3 items #6 & #8 over ``commerce/market_profiles.MARKETS``:
1. Shelf-Search Track (``ozon_ru``, ``amazon_us``, ``amazon_eu``, ``amazon_me``,
   ``mercado_mx``, ``mercado_br``, ``mercado_cl``, ``mercado_co``):
   - Default ``image_first_trial``.
   - Video spend stays ``LOCKED`` until verified ``delivered_orders >= 1`` AND
     verified ``net_contribution_after_settlement > 0`` in the same currency.
     Missing settlement or delivery proof fails closed to ``UNMEASURED`` /
     ``LOCKED`` — never fabricated as ``0``.
2. Content-Commerce Track (``tiktok_us``, ``tiktok_eu``, ``tiktok_me`` —
   including MENA off-platform TikTok Spark Ads -> Shopify/Salla/Zid +
   Tabby/Tamara BNPL checkout):
   - Allows day-1 short-video, Affiliate sample/commission, and Spark Ads
     testing ONLY under an explicit positive ``budget_cap`` where committed
     spend (``ad_spend + sample_cost + affiliate_commission``) <= ``budget_cap``.
   - Computes exact ``Decimal`` net contribution:
     ``gross_revenue - cogs - platform_or_checkout_fee - bnpl_fee - ad_spend
     - affiliate_commission - sample_cost - shipping_and_returns``.
     Missing required cost inputs fail closed (``unmeasured``) and currencies
     are never mixed silently.
3. SEA Deferred Track (``sea_deferred``):
   - Explicitly returns ``DEFERRED_BLOCKED`` (``sea_deferred_policy_blocked``);
     zero Shopee/Lazada business code, plugin-compatible interface slot only.

Invariants:
- Strictly read-only evaluation: zero SQLite writes, zero external network
  calls, ``external_execution_allowed=False``.
- Every write runs inside ``Core.atomic()`` with ``confirmed is True``,
  optimistic concurrency (``expected_record_sha256`` required on updates),
  and strict ``idempotency_key`` replay/conflict protection.
- Rejects ``float``, ``bool``, ``NaN``, ``Infinity``, secret-like metadata
  keys, and host filesystem paths.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hmac
import json
import re
import threading
import uuid
from typing import Any, Mapping

from business_workflows.store import digest, encoded
import market_profiles
from order_imports import CURRENCIES

SCHEMA_EVALUATE = 'commerce-channel-content-policy-evaluate-v1'
SCHEMA_CAMPAIGN_UPSERT = 'commerce-channel-content-campaign-upsert-v1'

SHELF_SEARCH_MARKETS: frozenset[str] = frozenset(
    mid
    for mid, prof in market_profiles.MARKETS.items()
    if prof['priority_tier'] != 'deferred_tier_4' and prof['channel_mode'] == 'shelf_search'
)
CONTENT_COMMERCE_MARKETS: frozenset[str] = frozenset(
    mid
    for mid, prof in market_profiles.MARKETS.items()
    if prof['priority_tier'] != 'deferred_tier_4' and prof['channel_mode'] == 'content_affiliate'
)
DEFERRED_MARKETS: frozenset[str] = frozenset(
    mid
    for mid, prof in market_profiles.MARKETS.items()
    if prof['priority_tier'] == 'deferred_tier_4'
)

POLICY_TRACKS = ('shelf_search', 'content_commerce', 'sea_deferred')

CAMPAIGN_TYPES = (
    'image_trial',
    'short_video',
    'affiliate_sample',
    'spark_ads',
    'spark_ads_dtc',
)
SHELF_SEARCH_CAMPAIGN_TYPES = frozenset({'image_trial', 'short_video'})
CONTENT_COMMERCE_CAMPAIGN_TYPES = frozenset({
    'short_video',
    'affiliate_sample',
    'spark_ads',
    'spark_ads_dtc',
})

CHECKOUT_CHANNELS = (
    'marketplace_native',
    'tiktok_shop_native',
    'shopify',
    'salla',
    'zid',
)
MENA_OFF_PLATFORM_STOREFRONTS = frozenset({'shopify', 'salla', 'zid'})
BNPL_PROVIDERS = ('none', 'tabby', 'tamara')
CAMPAIGN_STATUSES = ('planned', 'active', 'paused', 'completed', 'cancelled')

VALID_CURRENCIES: frozenset[str] = frozenset(
    set(CURRENCIES)
    | {
        ccy
        for prof in market_profiles.MARKETS.values()
        for ccy in prof['currencies']
    }
    | {'USD', 'EUR', 'GBP', 'CNY', 'RUB', 'SAR', 'AED', 'MXN', 'BRL', 'CLP', 'COP', 'CAD'}
)

_ECONOMICS_FIELDS: tuple[str, ...] = (
    'gross_revenue',
    'cogs',
    'platform_or_checkout_fee',
    'bnpl_fee',
    'ad_spend',
    'affiliate_commission',
    'sample_cost',
    'shipping_and_returns',
)

_ZERO = Decimal('0')
_HUNDRED = Decimal('100')
_CENT = Decimal('0.01')
_MAX_AMOUNT = Decimal('1000000000000')
_MAX_META_KEYS = 32
_MAX_META_VAL_LEN = 500

_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_DECIMAL_STR_RE = re.compile(r'^-?\d+(?:\.\d{1,6})?$')
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_CURRENCY_RE = re.compile(r'^[A-Z]{3}$')
_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$')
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
_FORBIDDEN_VALUE_RE = re.compile(
    r'(/Users/[A-Za-z0-9._-]+|C:\\Users\\|sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})'
)

READ_ONLY = frozenset({'commerce_channel_content_policy_evaluate'})

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_channel_content_policy_evaluate',
        'description': (
            '只读评估三轨渠道内容策略与中东站外/达人净贡献：货架搜索默认图文试销且须实收正净贡献'
            '与已交付订单解锁视频预算；内容电商（含中东 TikTok Spark Ads -> Shopify/Salla/Zid + '
            'Tabby/Tamara BNPL）须设显式正预算上限并精确 Decimal 核算净贡献；东南亚保持延后阻断。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'market_id': {'type': 'string', 'enum': list(market_profiles.MARKET_IDS)},
                'canonical_sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'campaign_id': {'type': 'string', 'minLength': 1, 'maxLength': 96},
                'checkout_channel': {'type': 'string', 'enum': list(CHECKOUT_CHANNELS)},
                'bnpl_provider': {'type': 'string', 'enum': list(BNPL_PROVIDERS)},
                'currency': {'type': 'string', 'minLength': 3, 'maxLength': 3},
                'settlement_currency': {'type': 'string', 'minLength': 3, 'maxLength': 3},
                'delivered_orders': {'type': 'integer', 'minimum': 0},
                'net_contribution_after_settlement': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'budget_cap': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'ad_spend': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'sample_cost': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'affiliate_commission': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'requested_video_spend': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'gross_revenue': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'cogs': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'platform_or_checkout_fee': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'bnpl_fee': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'shipping_and_returns': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'include_ledger_campaigns': {'type': 'boolean'},
            },
            'required': ['market_id'],
            'additionalProperties': False,
        },
        'annotations': {
            'readOnlyHint': True,
            'destructiveHint': False,
            'openWorldHint': False,
        },
    },
    {
        'name': 'commerce_channel_campaign_upsert',
        'description': (
            '按显式确认、幂等键与版本锁原子登记或更新达人寄样、佣金与 Spark Ads 渠道内容投放预算'
            '上限与已投入账本；拒绝东南亚延后市场与超预算写入，不发起任何外部投放操作。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'campaign_id': {'type': 'string', 'minLength': 1, 'maxLength': 96},
                'canonical_sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'market_id': {'type': 'string', 'enum': list(market_profiles.MARKET_IDS)},
                'campaign_type': {'type': 'string', 'enum': list(CAMPAIGN_TYPES)},
                'checkout_channel': {'type': 'string', 'enum': list(CHECKOUT_CHANNELS)},
                'bnpl_provider': {'type': 'string', 'enum': list(BNPL_PROVIDERS)},
                'currency': {'type': 'string', 'minLength': 3, 'maxLength': 3},
                'budget_cap': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'ad_spend': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'sample_cost': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'affiliate_commission': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'status': {'type': 'string', 'enum': list(CAMPAIGN_STATUSES)},
                'delivered_orders': {'type': 'integer', 'minimum': 0},
                'net_contribution_after_settlement': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'metadata': {'type': 'object'},
                'expected_record_sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64},
                'confirmed': {'type': 'boolean'},
                'idempotency_key': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'actor': {'type': 'string', 'minLength': 1, 'maxLength': 80},
            },
            'required': [
                'canonical_sku',
                'market_id',
                'campaign_type',
                'currency',
                'budget_cap',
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

_ALLOWED_BY_TOOL: dict[str, frozenset[str]] = {
    spec['name']: frozenset(spec['inputSchema']['properties'].keys())
    for spec in TOOL_SPECS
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


def _fmt_dec(value: Decimal) -> str:
    normalized = value.normalize()
    if normalized == _ZERO:
        return '0'
    text = format(normalized, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text or '0'


def _clean_text(value: Any, *, max_len: int, err: str) -> str:
    if type(value) is not str or _CONTROL_RE.search(value):
        raise ValueError(err)
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len:
        raise ValueError(err)
    if _FORBIDDEN_VALUE_RE.search(cleaned):
        raise ValueError('forbidden_sensitive_value')
    return cleaned


def _validate_market_id(value: Any) -> str:
    cleaned = _clean_text(value, max_len=64, err='invalid_market_id').lower()
    if cleaned not in market_profiles.MARKETS:
        raise ValueError(f'unknown_market_id:{cleaned}')
    return cleaned


def _resolve_track(market_id: str) -> str:
    if market_id in DEFERRED_MARKETS:
        return 'sea_deferred'
    if market_id in CONTENT_COMMERCE_MARKETS:
        return 'content_commerce'
    if market_id in SHELF_SEARCH_MARKETS:
        return 'shelf_search'
    raise ValueError(f'unknown_market_id:{market_id}')


def _validate_currency(value: Any, *, err: str = 'invalid_currency') -> str:
    cleaned = _clean_text(value, max_len=8, err=err).upper()
    if not _CURRENCY_RE.fullmatch(cleaned) or cleaned not in VALID_CURRENCIES:
        raise ValueError(err)
    return cleaned


def _parse_decimal(
    value: Any,
    *,
    err: str,
    allow_zero: bool = True,
    allow_negative: bool = False,
) -> Decimal:
    if type(value) is bool or isinstance(value, float):
        raise ValueError(err)
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif type(value) is str:
        raw = value.strip()
        if not raw or len(raw) > 64 or _CONTROL_RE.search(raw) or not _DECIMAL_STR_RE.fullmatch(raw):
            raise ValueError(err)
        try:
            dec = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError(err) from exc
    else:
        raise ValueError(err)
    if not dec.is_finite():
        raise ValueError(err)
    if abs(dec) > _MAX_AMOUNT:
        raise ValueError(err)
    if not allow_negative and dec < _ZERO:
        raise ValueError(err)
    if not allow_zero and dec == _ZERO:
        raise ValueError(err)
    return dec


def _parse_non_neg_int(value: Any, *, err: str) -> int:
    if type(value) is not int or value < 0 or value > 10**9:
        raise ValueError(err)
    return value


def _validate_sha256(value: Any, *, err: str) -> str:
    cleaned = _clean_text(value, max_len=64, err=err)
    if not _SHA256_RE.fullmatch(cleaned):
        raise ValueError(err)
    return cleaned


def _validate_campaign_id(value: Any) -> str:
    cleaned = _clean_text(value, max_len=96, err='invalid_campaign_id')
    if not _ID_RE.fullmatch(cleaned):
        raise ValueError('invalid_campaign_id')
    return cleaned


def _validate_metadata(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if type(value) is not dict:
        raise ValueError('invalid_metadata')
    if len(value) > _MAX_META_KEYS:
        raise ValueError('metadata_too_many_keys')
    clean: dict[str, Any] = {}
    for k, v in value.items():
        if type(k) is not str or not _META_KEY_RE.fullmatch(k):
            raise ValueError('invalid_metadata_key')
        low = k.lower()
        if any(tok in low for tok in _FORBIDDEN_META_TOKENS):
            raise ValueError('forbidden_metadata_key')
        if v is None or type(v) is bool or type(v) is int:
            clean[k] = v
        elif type(v) is str:
            if _CONTROL_RE.search(v) or len(v) > _MAX_META_VAL_LEN:
                raise ValueError('invalid_metadata_value')
            if _FORBIDDEN_VALUE_RE.search(v):
                raise ValueError('forbidden_sensitive_value')
            clean[k] = v.strip()
        else:
            raise ValueError('invalid_metadata_value')
    return clean


def _validate_checkout_channel(
    value: Any,
    *,
    market_id: str,
    track: str,
    required: bool,
) -> str | None:
    if value is None:
        if not required:
            return None
        if track == 'shelf_search':
            return 'marketplace_native'
        if market_id == 'tiktok_me':
            raise ValueError('tiktok_me_checkout_channel_required')
        return 'tiktok_shop_native'
    cleaned = _clean_text(value, max_len=40, err='invalid_checkout_channel').lower()
    if cleaned not in CHECKOUT_CHANNELS:
        raise ValueError('invalid_checkout_channel')
    if track == 'shelf_search' and cleaned != 'marketplace_native':
        raise ValueError('invalid_checkout_channel_for_market')
    if track == 'content_commerce':
        if cleaned == 'marketplace_native':
            raise ValueError('invalid_checkout_channel_for_market')
        if market_id == 'tiktok_me' and cleaned == 'tiktok_shop_native':
            raise ValueError('tiktok_me_native_checkout_unavailable')
    return cleaned


def _validate_bnpl_provider(value: Any, *, market_id: str, track: str) -> str:
    if value is None:
        return 'none'
    cleaned = _clean_text(value, max_len=24, err='invalid_bnpl_provider').lower()
    if cleaned not in BNPL_PROVIDERS:
        raise ValueError('invalid_bnpl_provider')
    if cleaned in ('tabby', 'tamara') and market_id not in ('tiktok_me', 'amazon_me'):
        raise ValueError('invalid_bnpl_provider_for_market')
    if track == 'sea_deferred' and cleaned != 'none':
        raise ValueError('sea_deferred_policy_blocked')
    return cleaned


def _campaign_record_sha(payload: Mapping[str, Any]) -> str:
    return digest(encoded(dict(payload)))


class ChannelContentPolicy:
    """Durable campaign ledger + read-only dual-track channel content policy engine."""

    _SELECT_COLS = (
        'campaign_id, canonical_sku, market_id, policy_track, campaign_type, '
        'checkout_channel, bnpl_provider, currency, budget_cap, ad_spend, '
        'sample_cost, affiliate_commission, status, metadata_json, revision, '
        'record_sha256, actor, created_at, updated_at'
    )

    def __init__(self, core: Any):
        self.core = core.core if hasattr(core, 'core') else core
        self._write_lock = threading.Lock()
        self._ensure_tables()

    def _ensure_tables(self) -> None:
        with self.core.atomic() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS channel_content_campaigns (
                    campaign_id TEXT PRIMARY KEY,
                    canonical_sku TEXT NOT NULL,
                    market_id TEXT NOT NULL,
                    policy_track TEXT NOT NULL,
                    campaign_type TEXT NOT NULL,
                    checkout_channel TEXT NOT NULL,
                    bnpl_provider TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    budget_cap TEXT NOT NULL,
                    ad_spend TEXT NOT NULL,
                    sample_cost TEXT NOT NULL,
                    affiliate_commission TEXT NOT NULL,
                    status TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    record_sha256 TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_channel_campaigns_sku_market
                ON channel_content_campaigns (canonical_sku, market_id, status)
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS channel_content_requests (
                    idempotency_key TEXT PRIMARY KEY,
                    request_sha256 TEXT NOT NULL,
                    campaign_id TEXT NOT NULL,
                    response_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    @staticmethod
    def _row_to_campaign(row: tuple[Any, ...]) -> dict[str, Any]:
        (
            campaign_id,
            canonical_sku,
            market_id,
            policy_track,
            campaign_type,
            checkout_channel,
            bnpl_provider,
            currency,
            budget_cap_s,
            ad_spend_s,
            sample_cost_s,
            affiliate_commission_s,
            status,
            metadata_json,
            revision,
            record_sha256,
            actor,
            created_at,
            updated_at,
        ) = row
        cap = Decimal(budget_cap_s)
        ad = Decimal(ad_spend_s)
        sample = Decimal(sample_cost_s)
        aff = Decimal(affiliate_commission_s)
        committed = ad + sample + aff
        remaining = cap - committed
        try:
            metadata = json.loads(metadata_json) if isinstance(metadata_json, str) else {}
        except json.JSONDecodeError as exc:
            raise ValueError('channel_campaign_corrupt_record') from exc
        sha_basis = {
            'campaign_id': campaign_id,
            'canonical_sku': canonical_sku,
            'market_id': market_id,
            'policy_track': policy_track,
            'campaign_type': campaign_type,
            'checkout_channel': checkout_channel,
            'bnpl_provider': bnpl_provider,
            'currency': currency,
            'budget_cap': _fmt_dec(cap),
            'ad_spend': _fmt_dec(ad),
            'sample_cost': _fmt_dec(sample),
            'affiliate_commission': _fmt_dec(aff),
            'status': status,
            'metadata': metadata,
            'revision': int(revision),
        }
        if not hmac.compare_digest(_campaign_record_sha(sha_basis), str(record_sha256)):
            raise ValueError('channel_campaign_corrupt_record')
        return {
            'campaign_id': campaign_id,
            'canonical_sku': canonical_sku,
            'market_id': market_id,
            'policy_track': policy_track,
            'campaign_type': campaign_type,
            'checkout_channel': checkout_channel,
            'bnpl_provider': bnpl_provider,
            'currency': currency,
            'budget_cap': _fmt_dec(cap),
            'ad_spend': _fmt_dec(ad),
            'sample_cost': _fmt_dec(sample),
            'affiliate_commission': _fmt_dec(aff),
            'committed_spend': _fmt_dec(committed),
            'remaining_budget': _fmt_dec(remaining),
            'within_budget_cap': committed <= cap,
            'status': status,
            'metadata': metadata,
            'revision': int(revision),
            'record_sha256': record_sha256,
            'actor': actor,
            'created_at': created_at,
            'updated_at': updated_at,
        }

    def _read_campaigns_ro(
        self,
        *,
        campaign_id: str | None = None,
        canonical_sku: str | None = None,
        market_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Strictly read-only SELECT over ``channel_content_campaigns``."""
        with self.core.db() as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_content_campaigns'"
            ).fetchone()
            if not exists:
                return []
            if campaign_id is not None:
                rows = db.execute(
                    f'SELECT {self._SELECT_COLS} FROM channel_content_campaigns WHERE campaign_id=?',
                    (campaign_id,),
                ).fetchall()
            elif canonical_sku is not None and market_id is not None:
                rows = db.execute(
                    f'SELECT {self._SELECT_COLS} FROM channel_content_campaigns '
                    'WHERE canonical_sku=? AND market_id=? AND status!=? '
                    'ORDER BY created_at ASC, campaign_id ASC',
                    (canonical_sku, market_id, 'cancelled'),
                ).fetchall()
            else:
                return []
        return [self._row_to_campaign(r) for r in rows]

    def upsert_campaign(
        self,
        *,
        canonical_sku: str,
        market_id: str,
        campaign_type: str,
        currency: str,
        budget_cap: Any,
        confirmed: Any,
        idempotency_key: str,
        campaign_id: str | None = None,
        checkout_channel: str | None = None,
        bnpl_provider: str | None = None,
        ad_spend: Any = None,
        sample_cost: Any = None,
        affiliate_commission: Any = None,
        status: str | None = None,
        delivered_orders: Any = None,
        net_contribution_after_settlement: Any = None,
        metadata: Any = None,
        expected_record_sha256: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Atomically create or update a confirmed channel content campaign."""
        if type(confirmed) is not bool or confirmed is not True:
            raise ValueError('confirmation_required')
        clean_key = _clean_text(idempotency_key, max_len=160, err='invalid_idempotency_key')
        clean_sku = _clean_text(canonical_sku, max_len=128, err='invalid_canonical_sku')
        clean_market = _validate_market_id(market_id)
        track = _resolve_track(clean_market)
        if track == 'sea_deferred':
            raise ValueError('sea_deferred_policy_blocked')

        clean_type = _clean_text(campaign_type, max_len=40, err='invalid_campaign_type').lower()
        if clean_type not in CAMPAIGN_TYPES:
            raise ValueError('invalid_campaign_type')
        if track == 'shelf_search' and clean_type not in SHELF_SEARCH_CAMPAIGN_TYPES:
            raise ValueError('invalid_campaign_type_for_track')
        if track == 'content_commerce' and clean_type not in CONTENT_COMMERCE_CAMPAIGN_TYPES:
            raise ValueError('invalid_campaign_type_for_track')

        clean_checkout = _validate_checkout_channel(
            checkout_channel,
            market_id=clean_market,
            track=track,
            required=True,
        )
        assert clean_checkout is not None
        if clean_type == 'spark_ads_dtc' and clean_checkout not in MENA_OFF_PLATFORM_STOREFRONTS:
            raise ValueError('invalid_checkout_channel_for_campaign_type')
        clean_bnpl = _validate_bnpl_provider(bnpl_provider, market_id=clean_market, track=track)
        clean_currency = _validate_currency(currency)
        cap_dec = _parse_decimal(budget_cap, err='invalid_budget_cap', allow_zero=False, allow_negative=False)
        ad_dec = None if ad_spend is None else _parse_decimal(ad_spend, err='invalid_ad_spend')
        sample_dec = None if sample_cost is None else _parse_decimal(sample_cost, err='invalid_sample_cost')
        aff_dec = (
            None
            if affiliate_commission is None
            else _parse_decimal(affiliate_commission, err='invalid_affiliate_commission')
        )
        clean_status = (
            'planned'
            if status is None
            else _clean_text(status, max_len=24, err='invalid_campaign_status').lower()
        )
        if clean_status not in CAMPAIGN_STATUSES:
            raise ValueError('invalid_campaign_status')

        clean_delivered = (
            None
            if delivered_orders is None
            else _parse_non_neg_int(delivered_orders, err='invalid_delivered_orders')
        )
        clean_net = (
            None
            if net_contribution_after_settlement is None
            else _parse_decimal(
                net_contribution_after_settlement,
                err='invalid_net_contribution_after_settlement',
                allow_zero=True,
                allow_negative=True,
            )
        )
        clean_meta = _validate_metadata(metadata)
        clean_expected_sha = (
            None
            if expected_record_sha256 is None
            else _validate_sha256(expected_record_sha256, err='invalid_expected_record_sha256')
        )
        clean_actor = (
            'operator'
            if actor is None
            else _clean_text(actor, max_len=80, err='invalid_actor')
        )
        explicit_id = None if campaign_id is None else _validate_campaign_id(campaign_id)

        # Shelf-search short_video campaigns cannot be created/activated until verified profit + delivery!
        if track == 'shelf_search' and clean_type == 'short_video' and clean_status != 'cancelled':
            if clean_delivered is None or clean_net is None or clean_delivered < 1 or clean_net <= _ZERO:
                raise ValueError('shelf_search_video_spend_locked')

        request_fingerprint_obj = {
            'campaign_id': explicit_id,
            'canonical_sku': clean_sku,
            'market_id': clean_market,
            'campaign_type': clean_type,
            'checkout_channel': clean_checkout,
            'bnpl_provider': clean_bnpl,
            'currency': clean_currency,
            'budget_cap': _fmt_dec(cap_dec),
            'ad_spend': None if ad_dec is None else _fmt_dec(ad_dec),
            'sample_cost': None if sample_dec is None else _fmt_dec(sample_dec),
            'affiliate_commission': None if aff_dec is None else _fmt_dec(aff_dec),
            'status': clean_status,
            'delivered_orders': clean_delivered,
            'net_contribution_after_settlement': None if clean_net is None else _fmt_dec(clean_net),
            'metadata': clean_meta,
            'expected_record_sha256': clean_expected_sha,
            'actor': clean_actor,
        }
        request_sha = digest(encoded(request_fingerprint_obj))

        with self._write_lock:
            with self.core.atomic() as db:
                prior_req = db.execute(
                    'SELECT request_sha256, response_json FROM channel_content_requests WHERE idempotency_key=?',
                    (clean_key,),
                ).fetchone()
                if prior_req is not None:
                    if not hmac.compare_digest(prior_req[0], request_sha):
                        raise ValueError('idempotency_conflict')
                    saved_resp = json.loads(prior_req[1])
                    saved_resp['reused'] = True
                    return saved_resp

                existing_row = None
                if explicit_id is not None:
                    existing_row = db.execute(
                        f'SELECT {self._SELECT_COLS} FROM channel_content_campaigns WHERE campaign_id=?',
                        (explicit_id,),
                    ).fetchone()

                now_ts = _now_iso()
                if existing_row is not None:
                    existing = self._row_to_campaign(existing_row)
                    if clean_expected_sha is None:
                        raise ValueError('campaign_expected_record_sha256_required')
                    if not hmac.compare_digest(existing['record_sha256'], clean_expected_sha):
                        raise ValueError('campaign_record_changed')
                    if existing['status'] == 'cancelled':
                        raise ValueError('campaign_status_terminal')
                    if existing['canonical_sku'] != clean_sku or existing['market_id'] != clean_market:
                        raise ValueError('campaign_scope_immutable')
                    if existing['currency'] != clean_currency:
                        raise ValueError('campaign_currency_immutable')

                    final_ad = Decimal(existing['ad_spend']) if ad_dec is None else ad_dec
                    final_sample = Decimal(existing['sample_cost']) if sample_dec is None else sample_dec
                    final_aff = (
                        Decimal(existing['affiliate_commission']) if aff_dec is None else aff_dec
                    )
                    final_committed = final_ad + final_sample + final_aff
                    if final_committed > cap_dec:
                        raise ValueError('budget_cap_exceeded')

                    new_rev = existing['revision'] + 1
                    cid = existing['campaign_id']
                    created_at = existing['created_at']
                    action = 'updated'
                else:
                    if clean_expected_sha is not None:
                        raise ValueError('campaign_not_found')
                    if clean_status == 'cancelled':
                        raise ValueError('invalid_campaign_status')
                    final_ad = _ZERO if ad_dec is None else ad_dec
                    final_sample = _ZERO if sample_dec is None else sample_dec
                    final_aff = _ZERO if aff_dec is None else aff_dec
                    final_committed = final_ad + final_sample + final_aff
                    if final_committed > cap_dec:
                        raise ValueError('budget_cap_exceeded')

                    cid = explicit_id or f'cc_{uuid.uuid4().hex[:16]}'
                    new_rev = 1
                    created_at = now_ts
                    action = 'created'

                sha_basis = {
                    'campaign_id': cid,
                    'canonical_sku': clean_sku,
                    'market_id': clean_market,
                    'policy_track': track,
                    'campaign_type': clean_type,
                    'checkout_channel': clean_checkout,
                    'bnpl_provider': clean_bnpl,
                    'currency': clean_currency,
                    'budget_cap': _fmt_dec(cap_dec),
                    'ad_spend': _fmt_dec(final_ad),
                    'sample_cost': _fmt_dec(final_sample),
                    'affiliate_commission': _fmt_dec(final_aff),
                    'status': clean_status,
                    'metadata': clean_meta,
                    'revision': new_rev,
                }
                new_sha = _campaign_record_sha(sha_basis)
                meta_str = encoded(clean_meta)

                if action == 'created':
                    db.execute(
                        'INSERT INTO channel_content_campaigns VALUES '
                        '(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (
                            cid,
                            clean_sku,
                            clean_market,
                            track,
                            clean_type,
                            clean_checkout,
                            clean_bnpl,
                            clean_currency,
                            _fmt_dec(cap_dec),
                            _fmt_dec(final_ad),
                            _fmt_dec(final_sample),
                            _fmt_dec(final_aff),
                            clean_status,
                            meta_str,
                            new_rev,
                            new_sha,
                            clean_actor,
                            created_at,
                            now_ts,
                        ),
                    )
                else:
                    db.execute(
                        'UPDATE channel_content_campaigns SET '
                        'campaign_type=?, checkout_channel=?, bnpl_provider=?, '
                        'budget_cap=?, ad_spend=?, sample_cost=?, affiliate_commission=?, '
                        'status=?, metadata_json=?, revision=?, record_sha256=?, '
                        'actor=?, updated_at=? WHERE campaign_id=?',
                        (
                            clean_type,
                            clean_checkout,
                            clean_bnpl,
                            _fmt_dec(cap_dec),
                            _fmt_dec(final_ad),
                            _fmt_dec(final_sample),
                            _fmt_dec(final_aff),
                            clean_status,
                            meta_str,
                            new_rev,
                            new_sha,
                            clean_actor,
                            now_ts,
                            cid,
                        ),
                    )

                row_after = db.execute(
                    f'SELECT {self._SELECT_COLS} FROM channel_content_campaigns WHERE campaign_id=?',
                    (cid,),
                ).fetchone()
                campaign_obj = self._row_to_campaign(row_after)
                response = {
                    'schema': SCHEMA_CAMPAIGN_UPSERT,
                    'action': action,
                    'reused': False,
                    'idempotency_key': clean_key,
                    'campaign': campaign_obj,
                    'persisted': True,
                    'external_execution_allowed': False,
                }
                db.execute(
                    'INSERT INTO channel_content_requests VALUES (?,?,?,?,?)',
                    (clean_key, request_sha, cid, encoded(response), now_ts),
                )
                return response

    def evaluate(
        self,
        *,
        market_id: str,
        canonical_sku: str | None = None,
        campaign_id: str | None = None,
        checkout_channel: str | None = None,
        bnpl_provider: str | None = None,
        currency: str | None = None,
        settlement_currency: str | None = None,
        delivered_orders: Any = None,
        net_contribution_after_settlement: Any = None,
        budget_cap: Any = None,
        ad_spend: Any = None,
        sample_cost: Any = None,
        affiliate_commission: Any = None,
        requested_video_spend: Any = None,
        gross_revenue: Any = None,
        cogs: Any = None,
        platform_or_checkout_fee: Any = None,
        bnpl_fee: Any = None,
        shipping_and_returns: Any = None,
        include_ledger_campaigns: bool = True,
    ) -> dict[str, Any]:
        """Strictly read-only evaluation of dual-track content policy & MENA economics."""
        if type(include_ledger_campaigns) is not bool:
            raise ValueError('invalid_include_ledger_campaigns')
        clean_market = _validate_market_id(market_id)
        profile = market_profiles.MARKETS[clean_market]
        track = _resolve_track(clean_market)

        clean_sku = (
            None
            if canonical_sku is None
            else _clean_text(canonical_sku, max_len=128, err='invalid_canonical_sku')
        )
        clean_cid = None if campaign_id is None else _validate_campaign_id(campaign_id)
        clean_currency = None if currency is None else _validate_currency(currency)
        clean_set_ccy = (
            None
            if settlement_currency is None
            else _validate_currency(settlement_currency, err='invalid_settlement_currency')
        )
        clean_delivered = (
            None
            if delivered_orders is None
            else _parse_non_neg_int(delivered_orders, err='invalid_delivered_orders')
        )
        clean_set_net = (
            None
            if net_contribution_after_settlement is None
            else _parse_decimal(
                net_contribution_after_settlement,
                err='invalid_net_contribution_after_settlement',
                allow_zero=True,
                allow_negative=True,
            )
        )
        cap_dec = (
            None
            if budget_cap is None
            else _parse_decimal(budget_cap, err='invalid_budget_cap', allow_zero=True, allow_negative=True)
        )
        ad_dec = None if ad_spend is None else _parse_decimal(ad_spend, err='invalid_ad_spend')
        sample_dec = None if sample_cost is None else _parse_decimal(sample_cost, err='invalid_sample_cost')
        aff_dec = (
            None
            if affiliate_commission is None
            else _parse_decimal(affiliate_commission, err='invalid_affiliate_commission')
        )
        req_video_dec = (
            None
            if requested_video_spend is None
            else _parse_decimal(requested_video_spend, err='invalid_requested_video_spend')
        )
        gross_dec = None if gross_revenue is None else _parse_decimal(gross_revenue, err='invalid_gross_revenue')
        cogs_dec = None if cogs is None else _parse_decimal(cogs, err='invalid_cogs')
        fee_dec = (
            None
            if platform_or_checkout_fee is None
            else _parse_decimal(platform_or_checkout_fee, err='invalid_platform_or_checkout_fee')
        )
        bnpl_dec = None if bnpl_fee is None else _parse_decimal(bnpl_fee, err='invalid_bnpl_fee')
        ship_ret_dec = (
            None
            if shipping_and_returns is None
            else _parse_decimal(shipping_and_returns, err='invalid_shipping_and_returns')
        )

        # Track 3: SEA Deferred (explicitly DEFERRED_BLOCKED, plugin slot only)
        if track == 'sea_deferred':
            return {
                'schema': SCHEMA_EVALUATE,
                'market_id': clean_market,
                'platform': profile['platform'],
                'region': profile['region'],
                'priority_tier': profile['priority_tier'],
                'canonical_sku': clean_sku,
                'policy_track': 'sea_deferred',
                'trial_mode': 'deferred_blocked',
                'policy_status': 'DEFERRED_BLOCKED',
                'video_spend_status': 'LOCKED',
                'video_spend_allowed': False,
                'day1_content_testing_allowed': False,
                'blocking_reasons': ['sea_deferred_policy_blocked'],
                'warnings': [],
                'plugin_interface': {
                    'mode': 'deferred_plugin_slot_only',
                    'business_logic_bundled': False,
                    'supported_future_hook': 'commerce_channel_content_policy_plugin_v1',
                },
                'campaigns': [],
                'spend_summary': None,
                'economics': {
                    'status': 'not_applicable',
                    'reason': 'sea_deferred_policy_blocked',
                    'net_contribution': None,
                    'profitable': None,
                },
                'read_only': True,
                'external_execution_allowed': False,
            }

        # Validate checkout_channel & bnpl_provider gently so native TikTok ME returns BLOCKED cleanly
        blocking_reasons: list[str] = []
        warnings: list[str] = []

        clean_checkout: str | None = None
        if checkout_channel is not None:
            raw_cc = _clean_text(checkout_channel, max_len=40, err='invalid_checkout_channel').lower()
            if raw_cc not in CHECKOUT_CHANNELS:
                raise ValueError('invalid_checkout_channel')
            if track == 'shelf_search' and raw_cc != 'marketplace_native':
                raise ValueError('invalid_checkout_channel_for_market')
            if track == 'content_commerce' and raw_cc == 'marketplace_native':
                raise ValueError('invalid_checkout_channel_for_market')
            clean_checkout = raw_cc
            if clean_market == 'tiktok_me' and clean_checkout == 'tiktok_shop_native':
                blocking_reasons.append('tiktok_me_native_checkout_unavailable')

        clean_bnpl = _validate_bnpl_provider(bnpl_provider, market_id=clean_market, track=track)

        # Load durable campaigns strictly read-only
        campaigns: list[dict[str, Any]] = []
        if clean_cid is not None:
            campaigns = self._read_campaigns_ro(campaign_id=clean_cid)
            if not campaigns:
                raise ValueError('campaign_not_found')
            if campaigns[0]['market_id'] != clean_market:
                raise ValueError('campaign_market_mismatch')
            if clean_sku is not None and campaigns[0]['canonical_sku'] != clean_sku:
                raise ValueError('campaign_sku_mismatch')
            clean_sku = campaigns[0]['canonical_sku']
            if campaigns[0]['status'] == 'cancelled':
                blocking_reasons.append('campaign_cancelled')
            elif campaigns[0]['status'] in ('paused', 'completed'):
                warnings.append(f"campaign_{campaigns[0]['status']}")
                if req_video_dec is not None and req_video_dec > _ZERO:
                    blocking_reasons.append('campaign_not_active')
        elif clean_sku is not None and include_ledger_campaigns:
            campaigns = self._read_campaigns_ro(canonical_sku=clean_sku, market_id=clean_market)

        # Only planned/active campaigns grant budget headroom in SKU-level aggregation;
        # completed/paused campaigns must never subsidize active spend with unused caps.
        budget_campaigns = (
            campaigns
            if clean_cid is not None
            else [c for c in campaigns if c['status'] in ('planned', 'active')]
        )
        campaign_currencies = sorted({c['currency'] for c in budget_campaigns})
        if len(campaign_currencies) > 1:
            blocking_reasons.append('campaign_currency_mismatch')

        # Track 1: Shelf-Search (image_first_trial; video locked until verified profit + delivered order)
        if track == 'shelf_search':
            effective_ccy = clean_currency or clean_set_ccy or (
                campaign_currencies[0] if len(campaign_currencies) == 1 else None
            )
            if clean_currency and clean_set_ccy and clean_currency != clean_set_ccy:
                blocking_reasons.append('currency_mismatch')
            if len(campaign_currencies) == 1 and effective_ccy and campaign_currencies[0] != effective_ccy:
                blocking_reasons.append('campaign_currency_mismatch')

            unmeasured_reasons: list[str] = []
            if clean_delivered is None:
                unmeasured_reasons.append('delivered_orders_unmeasured')
            elif clean_delivered < 1:
                blocking_reasons.append('delivered_orders_below_threshold')

            if clean_set_net is None:
                unmeasured_reasons.append('settlement_net_contribution_unmeasured')
            else:
                if clean_set_ccy is None and clean_currency is None:
                    unmeasured_reasons.append('settlement_currency_missing')
                if clean_set_net <= _ZERO:
                    blocking_reasons.append('net_contribution_non_positive')

            # Check optional video budget cap if specified on shelf-search (planned/active campaigns only)
            ledger_cap = sum((Decimal(c['budget_cap']) for c in budget_campaigns), _ZERO) if len(campaign_currencies) == 1 else None
            ledger_ad = sum((Decimal(c['ad_spend']) for c in budget_campaigns), _ZERO) if len(campaign_currencies) == 1 else _ZERO
            ledger_sample = sum((Decimal(c['sample_cost']) for c in budget_campaigns), _ZERO) if len(campaign_currencies) == 1 else _ZERO
            ledger_aff = sum((Decimal(c['affiliate_commission']) for c in budget_campaigns), _ZERO) if len(campaign_currencies) == 1 else _ZERO

            eff_cap = cap_dec if cap_dec is not None else (ledger_cap if budget_campaigns and ledger_cap is not None else None)
            if eff_cap is not None and eff_cap <= _ZERO:
                blocking_reasons.append('budget_cap_must_be_positive')

            total_ad = ledger_ad + (ad_dec or _ZERO) + (req_video_dec or _ZERO)
            total_sample = ledger_sample + (sample_dec or _ZERO)
            total_aff = ledger_aff + (aff_dec or _ZERO)
            total_committed = total_ad + total_sample + total_aff
            if eff_cap is not None and eff_cap > _ZERO and total_committed > eff_cap:
                blocking_reasons.append('budget_cap_exceeded')

            if not blocking_reasons and not unmeasured_reasons:
                video_spend_allowed = True
                video_spend_status = 'UNLOCKED'
                policy_status = 'UNLOCKED'
            else:
                video_spend_allowed = False
                video_spend_status = 'LOCKED'
                if req_video_dec is not None and req_video_dec > _ZERO:
                    blocking_reasons.append('shelf_search_video_spend_locked')
                policy_status = 'BLOCKED' if blocking_reasons else 'UNMEASURED'

            shelf_currency_conflict = (
                'currency_mismatch' in blocking_reasons
                or 'campaign_currency_mismatch' in blocking_reasons
            )
            return {
                'schema': SCHEMA_EVALUATE,
                'market_id': clean_market,
                'platform': profile['platform'],
                'region': profile['region'],
                'priority_tier': profile['priority_tier'],
                'canonical_sku': clean_sku,
                'policy_track': 'shelf_search',
                'trial_mode': 'image_first_trial',
                'checkout_channel': clean_checkout or 'marketplace_native',
                'bnpl_provider': clean_bnpl,
                'policy_status': policy_status,
                'video_spend_status': video_spend_status,
                'video_spend_allowed': video_spend_allowed,
                'day1_content_testing_allowed': False,
                'unlock_criteria': {
                    'min_delivered_orders': 1,
                    'delivered_orders': clean_delivered,
                    'delivered_orders_met': clean_delivered is not None and clean_delivered >= 1,
                    'net_contribution_after_settlement': (
                        None if clean_set_net is None else _fmt_dec(clean_set_net)
                    ),
                    'settlement_currency': clean_set_ccy or clean_currency,
                    'positive_settlement_contribution_met': (
                        clean_set_net is not None
                        and clean_set_net > _ZERO
                        and (clean_set_ccy is not None or clean_currency is not None)
                        and not shelf_currency_conflict
                    ),
                },
                'blocking_reasons': list(dict.fromkeys(blocking_reasons + unmeasured_reasons)),
                'warnings': warnings,
                'campaigns': campaigns,
                'spend_summary': (
                    None
                    if shelf_currency_conflict
                    else {
                        'currency': effective_ccy,
                        'budget_cap': None if eff_cap is None else _fmt_dec(eff_cap),
                        'ad_spend': _fmt_dec(total_ad),
                        'sample_cost': _fmt_dec(total_sample),
                        'affiliate_commission': _fmt_dec(total_aff),
                        'committed_spend': _fmt_dec(total_committed),
                        'remaining_budget': (
                            None if (eff_cap is None or eff_cap <= _ZERO) else _fmt_dec(eff_cap - total_committed)
                        ),
                        'within_budget_cap': (
                            None if (eff_cap is None or eff_cap <= _ZERO) else (total_committed <= eff_cap)
                        ),
                    }
                ),
                'economics': {
                    'status': (
                        'blocked_currency_mismatch'
                        if shelf_currency_conflict
                        else ('verified_settlement' if (clean_set_net is not None and not unmeasured_reasons) else 'unmeasured')
                    ),
                    'currency': None if shelf_currency_conflict else (clean_set_ccy or clean_currency),
                    'net_contribution': None if (clean_set_net is None or shelf_currency_conflict) else _fmt_dec(clean_set_net),
                    'profitable': None if (clean_set_net is None or shelf_currency_conflict) else (clean_set_net > _ZERO),
                    'missing_fields': unmeasured_reasons,
                },
                'read_only': True,
                'external_execution_allowed': False,
            }

        # Track 2: Content-Commerce (tiktok_us, tiktok_eu, tiktok_me off-platform MENA funnel)
        mena_off_platform = clean_market == 'tiktok_me'
        trial_mode = (
            'mena_off_platform_spark_ads_capped'
            if mena_off_platform
            else 'content_affiliate_day1_capped'
        )
        effective_checkout = clean_checkout
        if effective_checkout is None and len(campaigns) == 1:
            effective_checkout = campaigns[0]['checkout_channel']
        if effective_checkout == 'tiktok_shop_native' and mena_off_platform:
            if 'tiktok_me_native_checkout_unavailable' not in blocking_reasons:
                blocking_reasons.append('tiktok_me_native_checkout_unavailable')

        effective_bnpl = clean_bnpl
        if effective_bnpl == 'none' and bnpl_provider is None and len(campaigns) == 1:
            effective_bnpl = campaigns[0]['bnpl_provider']

        # Currency consistency across caller currency, settlement_currency, and ledger campaigns
        ledger_ccy = campaign_currencies[0] if len(campaign_currencies) == 1 else None
        if clean_currency and clean_set_ccy and clean_currency != clean_set_ccy:
            blocking_reasons.append('currency_mismatch')
        if ledger_ccy and clean_currency and ledger_ccy != clean_currency:
            blocking_reasons.append('campaign_currency_mismatch')
        if ledger_ccy and clean_set_ccy and ledger_ccy != clean_set_ccy:
            blocking_reasons.append('campaign_currency_mismatch')
        effective_ccy = clean_currency or clean_set_ccy or ledger_ccy

        has_any_money = any(
            v is not None
            for v in (
                cap_dec, ad_dec, sample_dec, aff_dec, req_video_dec,
                gross_dec, cogs_dec, fee_dec, bnpl_dec, ship_ret_dec,
            )
        )
        if has_any_money and effective_ccy is None:
            blocking_reasons.append('currency_required')

        # Aggregate budget_cap & spend cleanly (never mixing currencies)
        currency_conflict = (
            'currency_mismatch' in blocking_reasons
            or 'campaign_currency_mismatch' in blocking_reasons
        )
        if not currency_conflict:
            if clean_cid is not None:
                # Specific campaign loaded: inline values override if passed, else stored values apply
                c0 = campaigns[0]
                eff_cap = cap_dec if cap_dec is not None else Decimal(c0['budget_cap'])
                eff_ad = Decimal(c0['ad_spend']) if ad_dec is None else ad_dec
                eff_sample = Decimal(c0['sample_cost']) if sample_dec is None else sample_dec
                eff_aff = Decimal(c0['affiliate_commission']) if aff_dec is None else aff_dec
                ad_provided = True
                sample_provided = True
                aff_provided = True
            elif budget_campaigns:
                # Aggregate ONLY planned/active campaigns for (sku, market) + inline deltas
                ledger_cap = sum((Decimal(c['budget_cap']) for c in budget_campaigns), _ZERO)
                ledger_ad = sum((Decimal(c['ad_spend']) for c in budget_campaigns), _ZERO)
                ledger_sample = sum((Decimal(c['sample_cost']) for c in budget_campaigns), _ZERO)
                ledger_aff = sum((Decimal(c['affiliate_commission']) for c in budget_campaigns), _ZERO)
                eff_cap = cap_dec if cap_dec is not None else ledger_cap
                eff_ad = ledger_ad + (ad_dec or _ZERO)
                eff_sample = ledger_sample + (sample_dec or _ZERO)
                eff_aff = ledger_aff + (aff_dec or _ZERO)
                ad_provided = True
                sample_provided = True
                aff_provided = True
            else:
                eff_cap = cap_dec
                eff_ad = _ZERO if ad_dec is None else ad_dec
                eff_sample = _ZERO if sample_dec is None else sample_dec
                eff_aff = _ZERO if aff_dec is None else aff_dec
                ad_provided = ad_dec is not None
                sample_provided = sample_dec is not None
                aff_provided = aff_dec is not None

            if req_video_dec is not None:
                eff_ad = eff_ad + req_video_dec
                ad_provided = True
            total_committed = eff_ad + eff_sample + eff_aff
        else:
            eff_cap = None
            eff_ad = _ZERO
            eff_sample = _ZERO
            eff_aff = _ZERO
            total_committed = _ZERO
            ad_provided = False
            sample_provided = False
            aff_provided = False

        if not currency_conflict:
            if eff_cap is None:
                blocking_reasons.append('budget_cap_missing')
            elif eff_cap <= _ZERO:
                blocking_reasons.append('budget_cap_must_be_positive')
            elif total_committed > eff_cap:
                blocking_reasons.append('budget_cap_exceeded')

        if mena_off_platform and effective_checkout is None:
            warnings.append('mena_storefront_not_specified_select_shopify_salla_or_zid')

        # Exact 8-term Decimal net contribution (fail closed 'unmeasured' if ANY required input omitted!)
        econ_inputs: dict[str, Decimal | None] = {
            'gross_revenue': gross_dec,
            'cogs': cogs_dec,
            'platform_or_checkout_fee': fee_dec,
            'bnpl_fee': bnpl_dec,
            'ad_spend': eff_ad if ad_provided else None,
            'affiliate_commission': eff_aff if aff_provided else None,
            'sample_cost': eff_sample if sample_provided else None,
            'shipping_and_returns': ship_ret_dec,
        }
        missing_econ = [name for name in _ECONOMICS_FIELDS if econ_inputs[name] is None]
        if effective_ccy is None:
            missing_econ.append('currency')

        if currency_conflict:
            economics: dict[str, Any] = {
                'status': 'blocked_currency_mismatch',
                'currency': None,
                'missing_fields': [],
                'formula': (
                    'gross_revenue - cogs - platform_or_checkout_fee - bnpl_fee '
                    '- ad_spend - affiliate_commission - sample_cost - shipping_and_returns'
                ),
                'components': None,
                'total_costs': None,
                'net_contribution': None,
                'net_margin_pct': None,
                'profitable': None,
            }
        elif missing_econ:
            economics = {
                'status': 'unmeasured',
                'currency': effective_ccy,
                'missing_fields': missing_econ,
                'formula': (
                    'gross_revenue - cogs - platform_or_checkout_fee - bnpl_fee '
                    '- ad_spend - affiliate_commission - sample_cost - shipping_and_returns'
                ),
                'components': {
                    k: (None if v is None else _fmt_dec(v)) for k, v in econ_inputs.items()
                },
                'total_costs': None,
                'net_contribution': None,
                'net_margin_pct': None,
                'profitable': None,
            }
        else:
            rev = econ_inputs['gross_revenue']
            assert rev is not None
            total_costs = (
                econ_inputs['cogs']  # type: ignore[operator]
                + econ_inputs['platform_or_checkout_fee']  # type: ignore[operator]
                + econ_inputs['bnpl_fee']  # type: ignore[operator]
                + econ_inputs['ad_spend']  # type: ignore[operator]
                + econ_inputs['affiliate_commission']  # type: ignore[operator]
                + econ_inputs['sample_cost']  # type: ignore[operator]
                + econ_inputs['shipping_and_returns']  # type: ignore[operator]
            )
            net_contrib = rev - total_costs
            margin_pct = (
                None
                if rev <= _ZERO
                else _fmt_dec((net_contrib * _HUNDRED / rev).quantize(_CENT, rounding=ROUND_HALF_UP))
            )
            profitable = net_contrib > _ZERO
            if not profitable:
                warnings.append('content_campaign_net_contribution_non_positive')
            economics = {
                'status': 'calculated',
                'currency': effective_ccy,
                'missing_fields': [],
                'formula': (
                    'gross_revenue - cogs - platform_or_checkout_fee - bnpl_fee '
                    '- ad_spend - affiliate_commission - sample_cost - shipping_and_returns'
                ),
                'components': {k: _fmt_dec(v) for k, v in econ_inputs.items() if v is not None},
                'total_costs': _fmt_dec(total_costs),
                'net_contribution': _fmt_dec(net_contrib),
                'net_margin_pct': margin_pct,
                'profitable': profitable,
            }

        allowed = len(blocking_reasons) == 0
        return {
            'schema': SCHEMA_EVALUATE,
            'market_id': clean_market,
            'platform': profile['platform'],
            'region': profile['region'],
            'priority_tier': profile['priority_tier'],
            'canonical_sku': clean_sku,
            'policy_track': 'content_commerce',
            'trial_mode': trial_mode,
            'mena_off_platform': mena_off_platform,
            'checkout_channel': effective_checkout,
            'allowed_checkout_channels': (
                sorted(MENA_OFF_PLATFORM_STOREFRONTS)
                if mena_off_platform
                else ['tiktok_shop_native', *sorted(MENA_OFF_PLATFORM_STOREFRONTS)]
            ),
            'bnpl_provider': effective_bnpl,
            'supported_bnpl_providers': ['tabby', 'tamara'] if mena_off_platform else ['none'],
            'policy_status': 'ALLOWED' if allowed else 'BLOCKED',
            'video_spend_status': 'CAPPED_ALLOWED' if allowed else 'LOCKED',
            'video_spend_allowed': allowed,
            'day1_content_testing_allowed': allowed,
            'blocking_reasons': list(dict.fromkeys(blocking_reasons)),
            'warnings': list(dict.fromkeys(warnings)),
            'campaigns': campaigns,
            'spend_summary': (
                None
                if currency_conflict
                else {
                    'currency': effective_ccy,
                    'budget_cap': None if eff_cap is None else _fmt_dec(eff_cap),
                    'ad_spend': _fmt_dec(eff_ad),
                    'sample_cost': _fmt_dec(eff_sample),
                    'affiliate_commission': _fmt_dec(eff_aff),
                    'committed_spend': _fmt_dec(total_committed),
                    'remaining_budget': (
                        None if (eff_cap is None or eff_cap <= _ZERO) else _fmt_dec(eff_cap - total_committed)
                    ),
                    'within_budget_cap': (
                        False if (eff_cap is None or eff_cap <= _ZERO) else (total_committed <= eff_cap)
                    ),
                }
            ),
            'economics': economics,
            'read_only': True,
            'external_execution_allowed': False,
        }

    def invoke(self, name: str, args: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Dispatch MCP/service calls with strict argument allow-listing."""
        if name not in _ALLOWED_BY_TOOL:
            raise ValueError('unknown_channel_content_policy_tool')
        payload = {} if args is None else args
        if type(payload) is not dict or set(payload) - _ALLOWED_BY_TOOL[name]:
            raise ValueError('invalid_arguments')
        if name == 'commerce_channel_content_policy_evaluate':
            if 'market_id' not in payload:
                raise ValueError('invalid_arguments')
            return self.evaluate(**payload)
        required = (
            'canonical_sku',
            'market_id',
            'campaign_type',
            'currency',
            'budget_cap',
            'confirmed',
            'idempotency_key',
        )
        if any(k not in payload for k in required):
            raise ValueError('invalid_arguments')
        return self.upsert_campaign(**payload)


def invoke(service: Any, name: str, args: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Service-level dispatcher helper for Wave 2 wiring."""
    policy = getattr(service, 'channel_content_policy', None)
    if policy is None:
        raise ValueError('channel_content_policy_unavailable')
    return policy.invoke(name, args)
