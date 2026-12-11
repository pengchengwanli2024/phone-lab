"""Multi-region market compliance, tax, and exact-Decimal unit economics engine.

Declarative, zero-fabrication market catalog ranked by strategic priority:
- Tier 1 Active: Ozon Russia (``ozon_ru``)
- Tier 2 Core Global Expansion:
  - Amazon (``amazon_us``, ``amazon_eu``, ``amazon_me``)
  - TikTok Shop (``tiktok_us``, ``tiktok_eu``, ``tiktok_me``)
  - Mercado Libre LATAM (``mercado_mx``, ``mercado_br``, ``mercado_cl``, ``mercado_co``)
- Tier 4 Deferred (lowest priority): Southeast Asia (``sea_deferred``)

Invariants:
- Never fabricate unknown fees, tax rates, FX rates, or certifications as ``0``.
  Missing required inputs stay ``None`` and return explicit ``HOLD`` with
  ``missing_fields`` and ``FACT / ESTIMATE / ASSUMPTION / UNKNOWN`` tags.
- All monetary and rate calculations use exact ``Decimal`` arithmetic. Python
  ``float`` values, ``NaN``, ``Infinity``, booleans, and negative rates are
  rejected fail-closed.
- Never silently convert currencies without an explicit caller-supplied
  ``fx_rate``.
- Strictly read-only, stateless, offline; ``external_execution_allowed`` is
  always ``False``.
"""
from __future__ import annotations

import copy
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
import re
from typing import Any, Iterable, Mapping

LIST_SCHEMA = 'commerce-market-profiles-v1'
COMPLIANCE_SCHEMA = 'commerce-market-compliance-v1'
ECONOMICS_SCHEMA = 'commerce-market-unit-economics-v1'

EVIDENCE_TAGS = ('FACT', 'ESTIMATE', 'ASSUMPTION', 'UNKNOWN')
INPUT_TAG_CHOICES = frozenset({'FACT', 'ESTIMATE', 'ASSUMPTION'})

PRIORITY_TIERS = (
    'tier_1_active',
    'tier_2_core_global',
    'deferred_tier_4',
)

ENTITY_TYPES = frozenset({'cross_border', 'local_entity', 'individual'})
REPUTATION_LEVELS = frozenset({'green', 'yellow', 'red'})
FX_DIRECTIONS = frozenset({'target_per_cogs', 'cogs_per_target'})

PROHIBITED_CATEGORIES = frozenset({
    'prohibited_weapons',
    'hazardous_unclassified',
    'counterfeit_unlicensed',
    'prescription_drugs',
})

RECOGNIZED_CATEGORIES = frozenset({
    'general',
    'home_kitchen',
    'electronics',
    'battery_powered',
    'cosmetics_personal_care',
    'food_supplements',
    'toys_kids',
    'medical_health',
    'apparel_textiles',
    'wireless_rf',
})

_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_CURRENCY_RE = re.compile(r'^[A-Z]{3}$')
_CERT_RE = re.compile(r'^[A-Z0-9][A-Z0-9_.-]{0,63}$')
_ZERO = Decimal('0')
_ONE = Decimal('1')
_HUNDRED = Decimal('100')
_CENT = Decimal('0.01')
_MAX_AMOUNT = Decimal('1000000000000')
_MAX_FX = Decimal('1000000000')


MARKETS: dict[str, dict[str, Any]] = {
    'ozon_ru': {
        'market_id': 'ozon_ru',
        'name': 'Ozon Russia',
        'label': 'Ozon 俄罗斯',
        'platform': 'ozon',
        'region': 'RU',
        'countries': ('RU',),
        'currencies': ('RUB',),
        'default_currency': 'RUB',
        'priority_tier': 'tier_1_active',
        'priority_rank': 1,
        'recommended_now': True,
        'channel_mode': 'shelf_search',
        'fulfillment_modes': ('OGL', 'rFBS', 'FBP', 'FBO'),
        'tax_model': 'standard_tax',
        'compliance_highlights': (
            'EAC certification for regulated goods',
            'Chestny ZNAK (CRPT Data Matrix) pre-listing verification (mandatory for FBO/FBP and marked categories)',
            'EAEU EUR 200 / 31 kg duty-free threshold & 2026 Russia VAT agency shift',
            'Anti-auto-action price floor lock (auto_action_enabled=DISABLED + min_price)',
        ),
        'settlement_notes': (
            'Use 2026 /v1/finance/accrual/* APIs (legacy /v3 finance retired); '
            'track 4-branch PVZ return loss and RUB-to-CNY settlement FX explicitly.'
        ),
    },
    'amazon_us': {
        'market_id': 'amazon_us',
        'name': 'Amazon North America (US)',
        'label': 'Amazon 北美（美国）',
        'platform': 'amazon',
        'region': 'NA',
        'countries': ('US', 'CA'),
        'currencies': ('USD', 'CAD'),
        'default_currency': 'USD',
        'priority_tier': 'tier_2_core_global',
        'priority_rank': 2,
        'recommended_now': True,
        'channel_mode': 'shelf_search',
        'fulfillment_modes': ('FBA', 'FBM', 'NARF'),
        'tax_model': 'standard_tax',
        'compliance_highlights': (
            'Post-Section 321 mandatory 10-digit HTS + MFN + Section 301 tariff stack + MPF',
            'PGA gates: FDA (ingestibles/cosmetics/medical), CPSC/CPC (children), FCC (RF/electronics), UL/UN38.3 (batteries)',
            'FBA inbound placement, fuel surcharge, Q4 peak, low-inventory & aged storage fee tracking',
        ),
        'settlement_notes': (
            'SP-API orders v2026-01-01 (includedData=PROCEEDS) + Finances v2024-06-19 '
            '(48-hour transaction deferral window).'
        ),
    },
    'amazon_eu': {
        'market_id': 'amazon_eu',
        'name': 'Amazon Europe (DE/UK/FR/IT/ES)',
        'label': 'Amazon 欧洲（德/英/法/意/西）',
        'platform': 'amazon',
        'region': 'EU',
        'countries': ('DE', 'UK', 'FR', 'IT', 'ES'),
        'currencies': ('EUR', 'GBP'),
        'default_currency': 'EUR',
        'priority_tier': 'tier_2_core_global',
        'priority_rank': 3,
        'recommended_now': True,
        'channel_mode': 'shelf_search',
        'fulfillment_modes': ('FBA', 'Pan-EU', 'FBM'),
        'tax_model': 'eu_vat',
        'compliance_highlights': (
            'Mandatory VAT registration (per-country / OSS / IOSS)',
            'EPR packaging (e.g. Germany LUCID) + WEEE + battery EPR per destination country',
            'GPSR mandatory EU Responsible Person + local-language safety warnings',
            'CE (EU) / UKCA (UK) marking; post-2026-07-01 EUR 150 de minimis removal (EUR 3/HS transitional duty)',
        ),
        'settlement_notes': (
            'Retail prices are VAT-inclusive; Pan-EU FBA triggers VAT obligations in every storage country.'
        ),
    },
    'amazon_me': {
        'market_id': 'amazon_me',
        'name': 'Amazon Middle East (AE/SA)',
        'label': 'Amazon 中东（阿联酋/沙特）',
        'platform': 'amazon',
        'region': 'ME',
        'countries': ('AE', 'SA'),
        'currencies': ('AED', 'SAR'),
        'default_currency': 'AED',
        'priority_tier': 'tier_2_core_global',
        'priority_rank': 4,
        'recommended_now': True,
        'channel_mode': 'shelf_search',
        'fulfillment_modes': ('FBA', 'FBM'),
        'tax_model': 'me_vat',
        'compliance_highlights': (
            'Mandatory UAE VAT (5%) / Saudi ZATCA VAT (15%, zero registration threshold for non-resident FBA) + Fatoorah e-invoicing',
            'Saudi SABER / SASO conformity & SFDA (cosmetics/food/medical); UAE ESMA',
            'High COD refusal/return reserve risk in GCC markets',
        ),
        'settlement_notes': (
            'Served under Amazon EU SP-API regional endpoint; factor COD refusal rates into return reserve.'
        ),
    },
    'tiktok_us': {
        'market_id': 'tiktok_us',
        'name': 'TikTok Shop North America (US)',
        'label': 'TikTok Shop 北美（美国）',
        'platform': 'tiktok',
        'region': 'NA',
        'countries': ('US',),
        'currencies': ('USD',),
        'default_currency': 'USD',
        'priority_tier': 'tier_2_core_global',
        'priority_rank': 5,
        'recommended_now': True,
        'channel_mode': 'content_affiliate',
        'fulfillment_modes': ('FBT', '3PL', 'FBM'),
        'tax_model': 'standard_tax',
        'compliance_highlights': (
            'Post-Section 321 US local warehouse / FBT fulfillment with 10-digit HTS import clearance',
            'FDA / CPSC / CPC / FCC product safety gates',
            'Strict SPS (Shop Performance Score) & VTR (Valid Tracking Rate) SLA thresholds',
            'Creator affiliate commission + sample cost allocation + GMV Max ad spend required in unit economics',
        ),
        'settlement_notes': (
            'Content/affiliate-driven channel; reconcile Finance Settlement statements against '
            'affiliate payouts and sample burn explicitly.'
        ),
    },
    'tiktok_eu': {
        'market_id': 'tiktok_eu',
        'name': 'TikTok Shop Europe (UK/DE/FR/IT/ES/IE+)',
        'label': 'TikTok Shop 欧洲（英/德/法/意/西/爱等）',
        'platform': 'tiktok',
        'region': 'EU',
        'countries': ('UK', 'DE', 'FR', 'IT', 'ES', 'IE', 'AT', 'BE', 'NL', 'PL'),
        'currencies': ('EUR', 'GBP'),
        'default_currency': 'EUR',
        'priority_tier': 'tier_2_core_global',
        'priority_rank': 6,
        'recommended_now': True,
        'channel_mode': 'content_affiliate',
        'fulfillment_modes': ('FBT', '3PL', 'FBM'),
        'tax_model': 'eu_vat',
        'compliance_highlights': (
            'GPSR EU Responsible Person, CE/UKCA marking, EPR/LUCID & VAT compliance across Sell Across Europe',
            'Post-2026-07-01 EUR 3/HS customs duty on non-EU cross-border parcels',
            'SPS/VTR SLA monitoring + creator affiliate commission & sample burn',
        ),
        'settlement_notes': (
            'European TikTok Shop commissions are VAT-inclusive; share EU local inventory and compliance certs with Amazon EU.'
        ),
    },
    'tiktok_me': {
        'market_id': 'tiktok_me',
        'name': 'TikTok Middle East (SA/AE)',
        'label': 'TikTok 中东（沙特/阿联酋）',
        'platform': 'tiktok',
        'region': 'ME',
        'countries': ('SA', 'AE'),
        'currencies': ('SAR', 'AED'),
        'default_currency': 'SAR',
        'priority_tier': 'tier_2_core_global',
        'priority_rank': 7,
        'recommended_now': True,
        'channel_mode': 'content_affiliate',
        'fulfillment_modes': ('OFF_PLATFORM_DTC', '3PL', 'FBM'),
        'tax_model': 'me_vat',
        'compliance_highlights': (
            'Native UAE/KSA TikTok Shop checkout not yet publicly open as of 2026: execute via TikTok Ads/Spark Ads -> Shopify/Salla/Zid + local 3PL',
            'Mandatory Saudi SABER/SASO/SFDA & UAE ESMA + KSA 15% / UAE 5% VAT',
            'Elevated COD return rate risk & BNPL (Tabby/Tamara) payment fees',
        ),
        'settlement_notes': (
            'Track Spark Ads + creator fees + BNPL/COD refusal reserves explicitly until native TikTok Shop MENA launches.'
        ),
    },
    'mercado_mx': {
        'market_id': 'mercado_mx',
        'name': 'Mercado Libre Mexico',
        'label': 'Mercado Libre 墨西哥（MLM）',
        'platform': 'mercado',
        'region': 'LATAM',
        'countries': ('MX',),
        'currencies': ('MXN', 'USD'),
        'default_currency': 'MXN',
        'priority_tier': 'tier_2_core_global',
        'priority_rank': 8,
        'recommended_now': True,
        'channel_mode': 'shelf_search',
        'fulfillment_modes': ('FULL', 'CBT', 'FLEX'),
        'tax_model': 'mx_rfc_iva_isr',
        'compliance_highlights': (
            'Mexican RFC tax ID + IVA 16% + ISR withholding (missing RFC triggers punitive withholding)',
            'Non-USMCA Clave T1 simplified import tariff (33.5%) vs formal Clave A1 IOR for Mercado Envios Full',
            'Reputation thermometer (Green/Yellow/Red) governs shipping subsidy and BuyBox visibility',
            'Low-price (<MXN 299) fixed per-unit fee surcharge risk',
        ),
        'settlement_notes': (
            'Batch billing queries at max 60 order IDs per call; pass x-format-new: true on shipment reads.'
        ),
    },
    'mercado_br': {
        'market_id': 'mercado_br',
        'name': 'Mercado Libre Brazil',
        'label': 'Mercado Libre 巴西（MLB）',
        'platform': 'mercado',
        'region': 'LATAM',
        'countries': ('BR',),
        'currencies': ('BRL', 'USD'),
        'default_currency': 'BRL',
        'priority_tier': 'tier_2_core_global',
        'priority_rank': 9,
        'recommended_now': True,
        'channel_mode': 'shelf_search',
        'fulfillment_modes': ('CBT', 'FULL'),
        'tax_model': 'br_remessa_icms',
        'compliance_highlights': (
            'CPF/CNPJ registration (local CNPJ mandatory for Mercado Envios Full)',
            'Remessa Conforme federal import duty (sub-USD 50 regime vs >USD 50 60% minus USD 20 credit)',
            'State ICMS por dentro (tax-inclusive) cascading formula: Base = (CIF + Duty) / (1 - r_ICMS)',
            'ANATEL (telecom/RF), INMETRO (electrical/toys/safety), ANVISA (cosmetics/health) gates',
        ),
        'settlement_notes': (
            'Never sum federal import duty and ICMS additively: por dentro compounding raises 20%+20% nominal to 50% effective.'
        ),
    },
    'mercado_cl': {
        'market_id': 'mercado_cl',
        'name': 'Mercado Libre Chile',
        'label': 'Mercado Libre 智利（MLC）',
        'platform': 'mercado',
        'region': 'LATAM',
        'countries': ('CL',),
        'currencies': ('CLP', 'USD'),
        'default_currency': 'CLP',
        'priority_tier': 'tier_2_core_global',
        'priority_rank': 10,
        'recommended_now': True,
        'channel_mode': 'shelf_search',
        'fulfillment_modes': ('CBT', 'FULL'),
        'tax_model': 'standard_tax',
        'compliance_highlights': (
            'Chile 19% IVA + customs duty (6% general ad valorem when non-FTA)',
            'SEC electrical safety certification & ISP health/cosmetics clearance; local RUT required for Full',
            'Reputation thermometer Green floor',
        ),
        'settlement_notes': (
            'CBT USD parent listing synced to MLC child site_item; validate CLP FX spread explicitly.'
        ),
    },
    'mercado_co': {
        'market_id': 'mercado_co',
        'name': 'Mercado Libre Colombia',
        'label': 'Mercado Libre 哥伦比亚（MCO）',
        'platform': 'mercado',
        'region': 'LATAM',
        'countries': ('CO',),
        'currencies': ('COP', 'USD'),
        'default_currency': 'COP',
        'priority_tier': 'tier_2_core_global',
        'priority_rank': 11,
        'recommended_now': True,
        'channel_mode': 'shelf_search',
        'fulfillment_modes': ('CBT', 'FULL'),
        'tax_model': 'standard_tax',
        'compliance_highlights': (
            'Colombia 19% IVA + DIAN customs rules (USD 200 postal/courier nuances by origin)',
            'INVIMA (cosmetics/food/health), RETIE (electrical), CRC (RF); local RUT/NIT for Full',
            'Reputation thermometer Green floor',
        ),
        'settlement_notes': (
            'CBT USD parent listing synced to MCO child site_item; validate COP settlement FX explicitly.'
        ),
    },
    'sea_deferred': {
        'market_id': 'sea_deferred',
        'name': 'Southeast Asia (Shopee / Lazada / TikTok SEA — Deferred)',
        'label': '东南亚（Shopee / Lazada / TikTok SEA · 延后梯队）',
        'platform': 'sea_multi',
        'region': 'SEA',
        'countries': ('SG', 'MY', 'TH', 'VN', 'PH', 'ID'),
        'currencies': ('SGD', 'MYR', 'THB', 'VND', 'PHP', 'IDR', 'USD'),
        'default_currency': 'USD',
        'priority_tier': 'deferred_tier_4',
        'priority_rank': 99,
        'recommended_now': False,
        'channel_mode': 'mixed',
        'fulfillment_modes': ('LOCAL_3PL', 'SBS', 'CROSS_BORDER'),
        'tax_model': 'standard_tax',
        'compliance_highlights': (
            'Explicitly deferred Tier 4 lowest-priority market: NOT recommended before Ozon + NA/EU/ME/LATAM',
            'Compressed AOV with 15%-28%+ base take rate (25%-30%+ including ads/affiliates)',
            'Strict local import & entity barriers (e.g. Indonesia SNI/BPOM/low-value cross-border restrictions)',
        ),
        'settlement_notes': (
            'Re-evaluate only for differentiated branded SKUs with verified positive net contribution after >=28% take rate.'
        ),
    },
}

MARKET_IDS: tuple[str, ...] = tuple(
    market_id for market_id, _ in sorted(MARKETS.items(), key=lambda item: (item[1]['priority_rank'], item[0]))
)

READ_ONLY = frozenset({
    'commerce_market_profiles_list',
    'commerce_market_compliance_check',
    'commerce_market_unit_economics',
})

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_market_profiles_list',
        'description': (
            '只读列出按优先级排序的全球多区域市场档案（Tier 1 Ozon 俄区、Tier 2 Amazon/TikTok/Mercado Libre 欧美中东拉美、'
            '可选包含 Tier 4 延后东南亚），含履约模式、税制模型与合规要点。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'include_deferred': {'type': 'boolean'},
                'platform': {'type': 'string'},
                'region': {'type': 'string'},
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
        'name': 'commerce_market_compliance_check',
        'description': (
            '只读执行目标市场、品类与履约模式的合规预检，返回 READY / HOLD / STOP 状态、'
            '强制与条件证照门禁、缺失认证清单及区域风险提示；不执行任何外部提交。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'market_id': {'type': 'string', 'enum': list(MARKET_IDS)},
                'category': {'type': 'string'},
                'fulfillment_mode': {'type': 'string'},
                'declared_certs': {'type': 'array', 'items': {'type': 'string'}},
                'entity_type': {'type': 'string', 'enum': sorted(ENTITY_TYPES)},
                'order_value_usd': {'type': 'string'},
                'reputation_level': {'type': 'string', 'enum': sorted(REPUTATION_LEVELS)},
            },
            'required': ['market_id', 'category', 'fulfillment_mode'],
            'additionalProperties': False,
        },
        'annotations': {
            'readOnlyHint': True,
            'destructiveHint': False,
            'openWorldHint': False,
        },
    },
    {
        'name': 'commerce_market_unit_economics',
        'description': (
            '只读执行精确 Decimal 多区域单件单位经济测算（含巴西 Remessa Conforme + ICMS 价内级联、'
            '墨西哥 RFC/IVA/ISR、欧美中东 VAT、TikTok 达人分佣与寄样摊销、显式汇率校验）；'
            '拒绝 float/NaN/负费率，缺失必填费率一律 HOLD 不填零。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'market_id': {'type': 'string', 'enum': list(MARKET_IDS)},
                'currency': {'type': 'string'},
                'cogs_currency': {'type': 'string'},
                'fx_rate': {'type': 'string'},
                'fx_direction': {'type': 'string', 'enum': sorted(FX_DIRECTIONS)},
                'gross_price': {'type': 'string'},
                'cogs': {'type': 'string'},
                'referral_fee_rate': {'type': 'string'},
                'fulfillment_fee': {'type': 'string'},
                'storage_fee': {'type': 'string'},
                'return_rate': {'type': 'string'},
                'return_loss_per_return': {'type': 'string'},
                'ad_rate': {'type': 'string'},
                'affiliate_commission_rate': {'type': 'string'},
                'sample_cost_per_unit': {'type': 'string'},
                'sample_cost_total': {'type': 'string'},
                'expected_sample_attributed_units': {'type': 'integer'},
                'payment_fee_rate': {'type': 'string'},
                'fixed_platform_fee': {'type': 'string'},
                'tax_rate': {'type': 'string'},
                'vat_rate': {'type': 'string'},
                'price_includes_vat': {'type': 'boolean'},
                'iva_rate': {'type': 'string'},
                'price_includes_iva': {'type': 'boolean'},
                'isr_withholding_rate': {'type': 'string'},
                'import_duty_rate': {'type': 'string'},
                'import_duty_credit': {'type': 'string'},
                'icms_rate': {'type': 'string'},
                'cif_value': {'type': 'string'},
                'fixed_customs_duty': {'type': 'string'},
                'epr_gpsr_unit_fee': {'type': 'string'},
                'input_tags': {'type': 'object'},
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
)

MCP_ANNOTATIONS: dict[str, dict[str, bool]] = {
    spec['name']: dict(spec['annotations']) for spec in TOOL_SPECS
}

_ECONOMICS_ALLOWED_KEYS = frozenset(TOOL_SPECS[2]['inputSchema']['properties'].keys())
_COMPLIANCE_ALLOWED_KEYS = frozenset(TOOL_SPECS[1]['inputSchema']['properties'].keys())
_LIST_ALLOWED_KEYS = frozenset(TOOL_SPECS[0]['inputSchema']['properties'].keys())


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


def _clean_text(value: Any, field: str, limit: int = 120) -> str:
    if type(value) is not str or len(value) > limit or _CONTROL_RE.search(value):
        raise ValueError(f'market_invalid_{field}')
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f'market_invalid_{field}')
    return cleaned


def _require_market(market_id: Any) -> dict[str, Any]:
    mid = _clean_text(market_id, 'market_id', 64)
    profile = MARKETS.get(mid)
    if profile is None:
        raise ValueError(f'unknown_market_id:{mid}')
    return profile


def _parse_decimal(
    value: Any,
    field: str,
    *,
    minimum: Decimal | None = _ZERO,
    maximum: Decimal | None = _MAX_AMOUNT,
    strict_gt: Decimal | None = None,
    strict_lt: Decimal | None = None,
    allow_none: bool = True,
) -> Decimal | None:
    """Parse exact Decimal from str/int/Decimal; reject floats, bools, NaN, Inf."""
    if value is None or value == '':
        if allow_none:
            return None
        raise ValueError(f'market_missing_{field}')
    if isinstance(value, bool):
        raise ValueError(f'market_invalid_{field}:boolean_not_allowed')
    if isinstance(value, float):
        raise ValueError(f'market_invalid_{field}:float_not_allowed')
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text or len(text) > 64 or _CONTROL_RE.search(text) or ',' in text or 'e' in text or 'E' in text:
            raise ValueError(f'market_invalid_{field}')
        try:
            dec = Decimal(text)
        except InvalidOperation:
            raise ValueError(f'market_invalid_{field}') from None
    else:
        raise ValueError(f'market_invalid_{field}')
    if not dec.is_finite():
        raise ValueError(f'market_invalid_{field}:non_finite')
    exp = dec.as_tuple().exponent
    if isinstance(exp, int) and (exp < -12 or exp > 12):
        raise ValueError(f'market_invalid_{field}:scale_out_of_bounds')
    if minimum is not None and dec < minimum:
        raise ValueError(f'market_invalid_{field}:below_minimum')
    if maximum is not None and dec > maximum:
        raise ValueError(f'market_invalid_{field}:above_maximum')
    if strict_gt is not None and dec <= strict_gt:
        raise ValueError(f'market_invalid_{field}:must_be_positive')
    if strict_lt is not None and dec >= strict_lt:
        raise ValueError(f'market_invalid_{field}:must_be_below_upper_bound')
    return dec


def _fmt_money(value: Decimal, *, rounding: str = ROUND_HALF_UP) -> str:
    quantized = value.quantize(_CENT, rounding=rounding)
    if quantized == _ZERO:
        quantized = Decimal('0.00')
    return format(quantized, 'f')


def _fmt_rate_pct(value: Decimal) -> str:
    quantized = value.quantize(_CENT, rounding=ROUND_HALF_UP)
    if quantized == _ZERO:
        quantized = Decimal('0.00')
    return format(quantized, 'f')


def _serialize_market(profile: dict[str, Any]) -> dict[str, Any]:
    return {
        'market_id': profile['market_id'],
        'name': profile['name'],
        'label': profile['label'],
        'platform': profile['platform'],
        'region': profile['region'],
        'countries': list(profile['countries']),
        'currencies': list(profile['currencies']),
        'default_currency': profile['default_currency'],
        'priority_tier': profile['priority_tier'],
        'priority_rank': profile['priority_rank'],
        'recommended_now': profile['recommended_now'],
        'channel_mode': profile['channel_mode'],
        'fulfillment_modes': list(profile['fulfillment_modes']),
        'tax_model': profile['tax_model'],
        'compliance_highlights': list(profile['compliance_highlights']),
        'settlement_notes': profile['settlement_notes'],
        'evidence_tag': 'FACT',
    }


def list_markets(
    include_deferred: bool = False,
    *,
    platform: str | None = None,
    region: str | None = None,
) -> dict[str, Any]:
    """Return structured multi-region market catalog ordered strictly by priority tier."""
    if type(include_deferred) is not bool:
        raise ValueError('market_invalid_include_deferred')
    plat_filter = None if platform is None else _clean_text(platform, 'platform', 40).lower()
    reg_filter = None if region is None else _clean_text(region, 'region', 20).upper()

    ordered = [MARKETS[mid] for mid in MARKET_IDS]
    deferred_ids = [m['market_id'] for m in ordered if m['priority_tier'] == 'deferred_tier_4']

    items = []
    for profile in ordered:
        if not include_deferred and profile['priority_tier'] == 'deferred_tier_4':
            continue
        if plat_filter is not None and profile['platform'].lower() != plat_filter:
            continue
        if reg_filter is not None and profile['region'].upper() != reg_filter:
            continue
        items.append(_serialize_market(profile))

    return {
        'schema': LIST_SCHEMA,
        'include_deferred': include_deferred,
        'filters': {'platform': plat_filter, 'region': reg_filter},
        'count': len(items),
        'deferred_count': len(deferred_ids),
        'deferred_market_ids': deferred_ids,
        'markets': items,
        'external_execution_allowed': False,
    }


def _normalize_certs(declared_certs: Iterable[str] | None) -> list[str]:
    if declared_certs is None:
        return []
    if isinstance(declared_certs, (str, bytes, dict)):
        raise ValueError('market_invalid_declared_certs')
    seen: set[str] = set()
    normalized: list[str] = []
    for raw in declared_certs:
        code = _clean_text(raw, 'declared_cert', 64).upper()
        if not _CERT_RE.fullmatch(code):
            raise ValueError('market_invalid_declared_certs')
        if code not in seen:
            seen.add(code)
            normalized.append(code)
    return sorted(normalized)


def _gate(code: str, label: str, met: bool, requirement: str, *, blocked: bool = False) -> dict[str, Any]:
    if blocked:
        return {'code': code, 'label': label, 'status': 'BLOCKED', 'tag': 'FACT', 'requirement': requirement}
    return {
        'code': code,
        'label': label,
        'status': 'MET' if met else 'MISSING',
        'tag': 'FACT' if met else 'UNKNOWN',
        'requirement': requirement,
    }


def _cond_gate(code: str, label: str, status: str, condition: str, tag: str = 'ASSUMPTION') -> dict[str, Any]:
    return {'code': code, 'label': label, 'status': status, 'tag': tag, 'condition': condition}


def _warn(code: str, severity: str, message: str, tag: str = 'FACT') -> dict[str, Any]:
    return {'code': code, 'severity': severity, 'tag': tag, 'message': message}


def _has_any(certs: set[str], *codes: str) -> bool:
    return any(code in certs for code in codes)


def compliance_preflight(
    market_id: str,
    category: str,
    fulfillment_mode: str,
    declared_certs: Iterable[str] | None = None,
    entity_type: str | None = None,
    *,
    order_value_usd: Any = None,
    reputation_level: str | None = None,
) -> dict[str, Any]:
    """Evaluate mandatory and conditional compliance gates for a target market."""
    profile = _require_market(market_id)
    mid = profile['market_id']
    cat = _clean_text(category, 'category', 64).lower()
    raw_mode = _clean_text(fulfillment_mode, 'fulfillment_mode', 40)

    mode_lookup = {m.upper(): m for m in profile['fulfillment_modes']}
    mode = mode_lookup.get(raw_mode.upper())

    certs_list = _normalize_certs(declared_certs)
    certs = set(certs_list)

    if entity_type is not None:
        entity_type = _clean_text(entity_type, 'entity_type', 40).lower()
        if entity_type not in ENTITY_TYPES:
            raise ValueError('market_invalid_entity_type')

    if reputation_level is not None:
        reputation_level = _clean_text(reputation_level, 'reputation_level', 20).lower()
        if reputation_level not in REPUTATION_LEVELS:
            raise ValueError('market_invalid_reputation_level')

    order_usd = _parse_decimal(order_value_usd, 'order_value_usd', minimum=_ZERO, allow_none=True)

    mandatory: list[dict[str, Any]] = []
    conditional: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    blocking_reasons: list[str] = []
    assumptions: list[str] = [
        'Compliance preflight verifies caller-declared certificates only; it does not query external registries or legal counsel.',
        'Unknown or unverified category/entity attributes hold admission rather than assuming exemption.',
    ]

    # Hard STOP 1: prohibited categories
    if cat in PROHIBITED_CATEGORIES:
        blocking_reasons.append(f'prohibited_category:{cat}')
        mandatory.append(_gate(
            'CATEGORY_ELIGIBILITY',
            'Prohibited/restricted category check',
            False,
            f'Category "{cat}" is prohibited for cross-border marketplace listing.',
            blocked=True,
        ))

    # Hard STOP 2: TikTok ME native checkout attempted before official launch
    if mid == 'tiktok_me' and raw_mode.upper() in ('FBT', 'NATIVE_SHOP'):
        blocking_reasons.append('tiktok_me_native_shop_not_launched')
        mandatory.append(_gate(
            'TIKTOK_ME_CHANNEL_AVAILABILITY',
            'TikTok Shop MENA native availability',
            False,
            'Native TikTok Shop checkout in UAE/KSA is not publicly open; use OFF_PLATFORM_DTC or 3PL with TikTok Ads.',
            blocked=True,
        ))
        mode = raw_mode.upper()
    elif mode is None:
        raise ValueError(f'unsupported_fulfillment_mode:{raw_mode}')

    # Unrecognized custom category -> HOLD conditional review
    if cat not in RECOGNIZED_CATEGORIES and cat not in PROHIBITED_CATEGORIES:
        mandatory.append(_gate(
            'CATEGORY_COMPLIANCE_CLASSIFICATION',
            'Category regulatory classification',
            'CATEGORY_LEGAL_SIGN_OFF' in certs,
            f'Category "{cat}" is not in the built-in matrix; provide CATEGORY_LEGAL_SIGN_OFF after manual regulatory check.',
        ))

    # Entity type unknown warning/gate for local-warehouse modes
    local_warehouse_modes = {'FBA', 'Pan-EU', 'FBO', 'FBP', 'FBT', 'FULL', '3PL', 'LOCAL_3PL', 'SBS'}
    if entity_type is None and mode in local_warehouse_modes:
        conditional.append(_cond_gate(
            'ENTITY_TYPE_UNDECLARED',
            'Selling entity tax/IOR classification',
            'NEEDS_REVIEW',
            f'Fulfillment mode {mode} requires declaring entity_type (cross_border vs local_entity) to confirm IOR/VAT obligations.',
            tag='UNKNOWN',
        ))

    # --- Market-specific compliance gates ---
    if mid == 'ozon_ru':
        mandatory.append(_gate('HS_CODE', 'HS / TN VED customs code', 'HS_CODE' in certs,
                               'Verified HS / TN VED code matching CN/EN/RU product declaration.'))
        mandatory.append(_gate('RU_LABELING', 'Russian packaging & safety labeling', 'RU_LABELING' in certs,
                               'Russian-language label with manufacturer, composition, and usage warnings.'))
        needs_eac_znak = mode in ('FBO', 'FBP') or cat in (
            'apparel_textiles', 'cosmetics_personal_care', 'toys_kids', 'electronics', 'battery_powered', 'medical_health'
        )
        if needs_eac_znak:
            mandatory.append(_gate('EAC', 'EAEU EAC conformity certificate/declaration', 'EAC' in certs,
                                   'EAC certificate or declaration required for FBO/FBP and regulated categories.'))
            mandatory.append(_gate('CHESTNY_ZNAK', 'Chestny ZNAK (CRPT) Data Matrix marking', 'CHESTNY_ZNAK' in certs,
                                   'Pre-listing Chestny ZNAK / CRPT Data Matrix compliance required for FBO/FBP or marked categories.'))
        else:
            conditional.append(_cond_gate('CHESTNY_ZNAK', 'Chestny ZNAK category expansion check', 'NEEDS_REVIEW',
                                          'Verify whether SKU falls under expanding CRPT marking waves before shipment.'))
        warnings.append(_warn('ozon_auto_action_price_floor', 'high',
                              'Lock auto_action_enabled=DISABLED and min_price via /v1/product/import/prices before activation.'))
        warnings.append(_warn('ozon_eaeu_vat_and_pvz_returns', 'medium',
                              'Monitor EAEU EUR 200/31 kg threshold, 2026 Russia VAT agency proposals, and PVZ return branch losses.'))

    elif mid == 'amazon_us':
        mandatory.append(_gate('HTS_10', '10-digit US HTS & Section 301 tariff classification', 'HTS_10' in certs,
                               'Section 321 de minimis is suspended: 10-digit HTS + MFN + Section 301 + MPF clearance required.'))
        if cat in ('toys_kids',):
            mandatory.append(_gate('CPSC_CPC', 'CPSC Children Product Certificate (CPC)', _has_any(certs, 'CPSC_CPC', 'CPSC', 'CPC'),
                                   'Third-party CPSC-accepted lab test report and CPC required for children/toy SKUs.'))
        if cat in ('food_supplements', 'cosmetics_personal_care', 'medical_health'):
            mandatory.append(_gate('FDA', 'FDA facility/product compliance (MoCRA / FSVP / 510k)', 'FDA' in certs,
                                   'Applicable FDA registration, MoCRA listing, or medical-device clearance required.'))
        if cat in ('electronics', 'wireless_rf'):
            mandatory.append(_gate('FCC', 'FCC SDoC / FCC ID radio & EMC authorization', 'FCC' in certs,
                                   'FCC compliance required for electronic and RF-emitting devices.'))
        if cat == 'battery_powered':
            mandatory.append(_gate('UL_UN38_3', 'UL safety standard + UN38.3 lithium transport test', _has_any(certs, 'UL_UN38_3', 'UN38_3', 'UL'),
                                   'FBA/carrier hazmat review requires UL test report and UN38.3 summary.'))
        if mode == 'FBM' and entity_type == 'cross_border':
            warnings.append(_warn('us_section_321_ended', 'high',
                                  'Post-Section 321 cross-border FBM parcels incur full HTS+301+MPF duties and ACE brokerage costs; prefer FBA/US 3PL.'))
        warnings.append(_warn('amazon_fba_surcharges', 'medium',
                              'Include FBA inbound placement, 3.5% fuel, Q4 peak, low-inventory, and aged storage surcharges in unit economics.'))

    elif mid == 'amazon_eu':
        mandatory.append(_gate('EU_VAT', 'EU / UK VAT registration (or IOSS)', _has_any(certs, 'EU_VAT', 'UK_VAT', 'IOSS'),
                               'Valid VAT registration (and IOSS for sub-EUR 150 direct shipments) is mandatory.'))
        mandatory.append(_gate('EPR_PACKAGING', 'EPR packaging registration (e.g. Germany LUCID)',
                               _has_any(certs, 'EPR_PACKAGING', 'EPR_LUCID', 'LUCID'),
                               'Country-specific packaging EPR registration (e.g. DE LUCID, FR CITEO) is mandatory.'))
        mandatory.append(_gate('GPSR_EU_RP', 'EU GPSR Responsible Person & safety labeling',
                               _has_any(certs, 'GPSR_EU_RP', 'GPSR'),
                               'EU GPSR requires a designated EU Responsible Person and local-language safety info on listing & pack.'))
        if cat in ('electronics', 'battery_powered', 'wireless_rf', 'toys_kids', 'medical_health'):
            mandatory.append(_gate('CE_UKCA', 'CE (EU) and/or UKCA (UK) conformity marking', _has_any(certs, 'CE', 'UKCA', 'CE_UKCA'),
                                   'Declaration of Conformity and CE/UKCA marking mandatory for regulated categories.'))
        if cat in ('electronics', 'wireless_rf'):
            mandatory.append(_gate('EPR_WEEE', 'WEEE electronics EPR registration', _has_any(certs, 'EPR_WEEE', 'WEEE'),
                                   'WEEE registration number required per EU destination country for electronics.'))
        if cat == 'battery_powered':
            mandatory.append(_gate('EPR_BATTERY', 'EU Battery Regulation EPR registration', _has_any(certs, 'EPR_BATTERY', 'BATTERY_EPR'),
                                   'EU Battery Regulation registration & producer responsibility required.'))
        if cat == 'cosmetics_personal_care':
            mandatory.append(_gate('EU_CPNP', 'EU CPNP / UK SCPN cosmetic notification', _has_any(certs, 'EU_CPNP', 'UK_SCPN'),
                                   'Cosmetic Product Safety Report (CPSR) and CPNP/SCPN notification mandatory.'))
        if mode == 'Pan-EU':
            warnings.append(_warn('amazon_pan_eu_multi_vat', 'high',
                                  'Pan-EU FBA requires active VAT registration in every country where inventory is stored.'))
        warnings.append(_warn('eu_eur150_de_minimis_removed', 'high',
                              'Post-2026-07-01 EUR 150 customs de minimis removal adds EUR 3/HS transitional duty on cross-border parcels.'))

    elif mid == 'amazon_me':
        mandatory.append(_gate('ME_VAT', 'UAE VAT (5%) / Saudi ZATCA VAT (15%)',
                               _has_any(certs, 'UAE_VAT', 'KSA_VAT', 'ZATCA_VAT'),
                               'Non-resident FBA sellers in UAE/KSA have ZERO VAT registration threshold; ZATCA Fatoorah e-invoicing applies in KSA.'))
        mandatory.append(_gate('SABER_SASO_ESMA', 'Saudi SABER/SASO and/or UAE ESMA conformity',
                               _has_any(certs, 'SABER', 'SASO', 'SABER_SASO', 'ESMA'),
                               'Product Certificate of Conformity (PCoC/SCoC via SABER for KSA; ESMA/ECAS for UAE) required.'))
        if cat in ('cosmetics_personal_care', 'food_supplements', 'medical_health'):
            mandatory.append(_gate('SFDA', 'Saudi SFDA / UAE municipality health clearance', 'SFDA' in certs,
                                   'SFDA registration is strictly enforced for cosmetics, food, supplements, and health devices in KSA.'))
        if entity_type == 'individual' and mode == 'FBA':
            blocking_reasons.append('amazon_me_fba_requires_commercial_entity')
            mandatory.append(_gate('COMMERCIAL_ENTITY', 'Commercial business registration for MENA FBA', False,
                                   'Individual accounts cannot clear commercial FBA imports under SABER/ZATCA.', blocked=True))
        warnings.append(_warn('me_cod_return_risk', 'high',
                              'Middle East COD orders carry elevated delivery-refusal rates; fund return reserve explicitly.'))

    elif mid == 'tiktok_us':
        mandatory.append(_gate('HTS_10', '10-digit US HTS import clearance', 'HTS_10' in certs,
                               'Post-Section 321 US import requires 10-digit HTS + Section 301 duty clearance into US warehouse/FBT.'))
        if cat in ('toys_kids',):
            mandatory.append(_gate('CPSC_CPC', 'CPSC / CPC children product compliance', _has_any(certs, 'CPSC_CPC', 'CPSC', 'CPC'),
                                   'CPSC/CPC documentation required on TikTok Shop US for toys/children categories.'))
        if cat in ('food_supplements', 'cosmetics_personal_care', 'medical_health'):
            mandatory.append(_gate('FDA', 'FDA product/facility compliance', 'FDA' in certs,
                                   'FDA registration and TikTok category invite approval required for ingestibles/cosmetics/health.'))
        if cat in ('electronics', 'wireless_rf'):
            mandatory.append(_gate('FCC', 'FCC authorization', 'FCC' in certs,
                                   'FCC compliance required for electronic/wireless products.'))
        if cat == 'battery_powered':
            mandatory.append(_gate('UL_UN38_3', 'UL + UN38.3 battery safety dossier', _has_any(certs, 'UL_UN38_3', 'UN38_3', 'UL'),
                                   'FBT/3PL lithium battery shipment requires UL + UN38.3 documentation.'))
        warnings.append(_warn('tiktok_sps_vtr_sla', 'high',
                              'TikTok Shop enforces strict SPS (Shop Performance Score) and VTR (Valid Tracking Rate) SLAs; late dispatch risks account points/suspension.'))
        warnings.append(_warn('tiktok_affiliate_sample_burn', 'high',
                              'Model creator affiliate commission (typically 10%-25%), free sample burn, and GMV Max ad spend before launch.'))

    elif mid == 'tiktok_eu':
        mandatory.append(_gate('EU_VAT', 'EU / UK VAT registration', _has_any(certs, 'EU_VAT', 'UK_VAT', 'IOSS'),
                               'Active EU/UK VAT registration required for TikTok Shop Europe.'))
        mandatory.append(_gate('GPSR_EU_RP', 'EU GPSR Responsible Person & safety labeling',
                               _has_any(certs, 'GPSR_EU_RP', 'GPSR'),
                               'EU Responsible Person and GPSR labeling required for all non-EU manufacturers.'))
        mandatory.append(_gate('EPR_PACKAGING', 'EPR packaging registration (LUCID/local)',
                               _has_any(certs, 'EPR_PACKAGING', 'EPR_LUCID', 'LUCID'),
                               'Destination-country packaging EPR registration required.'))
        if cat in ('electronics', 'battery_powered', 'wireless_rf', 'toys_kids', 'medical_health'):
            mandatory.append(_gate('CE_UKCA', 'CE / UKCA conformity marking', _has_any(certs, 'CE', 'UKCA', 'CE_UKCA'),
                                   'CE/UKCA certification mandatory for regulated categories.'))
        if cat in ('electronics', 'wireless_rf'):
            mandatory.append(_gate('EPR_WEEE', 'WEEE electronics EPR', _has_any(certs, 'EPR_WEEE', 'WEEE'),
                                   'WEEE producer registration mandatory for electronics.'))
        if cat == 'battery_powered':
            mandatory.append(_gate('EPR_BATTERY', 'EU Battery EPR', _has_any(certs, 'EPR_BATTERY', 'BATTERY_EPR'),
                                   'Battery EPR registration mandatory.'))
        warnings.append(_warn('tiktok_eu_sps_and_affiliate', 'high',
                              'Enforce SPS/VTR dispatch SLAs, EUR 3/HS customs rule, and creator affiliate/sample budgets.'))

    elif mid == 'tiktok_me':
        mandatory.append(_gate('ME_VAT', 'Saudi ZATCA VAT (15%) / UAE VAT (5%)',
                               _has_any(certs, 'KSA_VAT', 'ZATCA_VAT', 'UAE_VAT'),
                               'GCC VAT compliance required for local 3PL/DTC fulfillment in SA/AE.'))
        mandatory.append(_gate('SABER_SASO_ESMA', 'Saudi SABER/SASO and/or UAE ESMA conformity',
                               _has_any(certs, 'SABER', 'SASO', 'SABER_SASO', 'ESMA'),
                               'SABER/SASO (KSA) or ESMA (UAE) conformity required for commercial import into MENA 3PL.'))
        mandatory.append(_gate('OFF_PLATFORM_DTC_STACK', 'Off-platform DTC storefront + GCC payment/BNPL',
                               _has_any(certs, 'DTC_STOREFRONT', 'OFF_PLATFORM_DTC_STACK', 'TABBY_TAMARA'),
                               'Native TikTok Shop MENA is not yet open; bind Shopify/Salla/Zid + Tabby/Tamara BNPL + local 3PL.'))
        if cat in ('cosmetics_personal_care', 'food_supplements', 'medical_health'):
            mandatory.append(_gate('SFDA', 'Saudi SFDA approval', 'SFDA' in certs,
                                   'SFDA clearance mandatory for cosmetics, food, supplements, and health goods.'))
        warnings.append(_warn('tiktok_me_native_unlaunched', 'high',
                              'UAE/KSA native TikTok Shop checkout is not yet open; operate via TikTok Spark Ads -> DTC storefront + local 3PL.'))
        warnings.append(_warn('tiktok_me_cod_return_risk', 'high',
                              'Model elevated GCC COD refusal/return rates and BNPL (Tabby/Tamara) merchant fees explicitly.'))

    elif mid == 'mercado_mx':
        if mode == 'FULL' and entity_type == 'individual':
            blocking_reasons.append('mercado_mx_full_requires_rfc_ior')
            mandatory.append(_gate('MX_RFC', 'Mexican RFC & Padrón de Importadores (IOR)', False,
                                   'Mercado Envios Full requires valid Mexican RFC and formal IOR customs import; individuals cannot use Full.',
                                   blocked=True))
        elif mode == 'FULL' or entity_type == 'local_entity':
            mandatory.append(_gate('MX_RFC', 'Mexican RFC tax ID + formal IOR (Clave A1)', _has_any(certs, 'MX_RFC', 'RFC'),
                                   'Valid Mexican RFC + IOR required for Mercado Envios Full and to avoid punitive ISR/IVA withholding.'))
        else:
            mandatory.append(_gate('MX_TAX_CLEARANCE', 'Mexican RFC or CBT Clave T1 33.5% simplified tariff declaration',
                                   _has_any(certs, 'MX_RFC', 'RFC', 'MX_CBT_T1_DECLARED'),
                                   'Provide MX_RFC (formal import) or MX_CBT_T1_DECLARED (acknowledging 33.5% non-USMCA simplified duty).'))
        if cat in ('electronics', 'battery_powered', 'wireless_rf', 'toys_kids'):
            mandatory.append(_gate('NOM_CERT', 'Mexican NOM safety/labeling certification', 'NOM_CERT' in certs,
                                   'Applicable NOM standard (e.g. NOM-001/019/024/015) required for customs and Full inbound.'))
        if cat in ('cosmetics_personal_care', 'food_supplements', 'medical_health'):
            mandatory.append(_gate('COFEPRIS', 'Mexico COFEPRIS health/sanitary registration', 'COFEPRIS' in certs,
                                   'COFEPRIS import permit/notice required for health, cosmetics, and ingestibles.'))
        if reputation_level == 'red':
            blocking_reasons.append('mercado_reputation_red_blocked')
            mandatory.append(_gate('REPUTATION_THERMOMETER', 'Mercado Libre Reputation Thermometer >= Green', False,
                                   'Red reputation thermometer blocks shipping subsidies and BuyBox competitiveness; remediate before scaling.',
                                   blocked=True))
        elif reputation_level == 'yellow':
            warnings.append(_warn('mercado_reputation_yellow', 'high',
                                  'Yellow reputation thermometer reduces shipping discounts and conversion; monitor claim/cancellation rates.'))
        elif reputation_level is None:
            conditional.append(_cond_gate('REPUTATION_THERMOMETER', 'Mercado Libre Reputation Thermometer check', 'NEEDS_REVIEW',
                                          'Provide reputation_level (green/yellow/red) once account history is synced.', tag='UNKNOWN'))
        if not _has_any(certs, 'MX_RFC', 'RFC'):
            warnings.append(_warn('mercado_mx_rfc_withholding', 'high',
                                  'Operating without a valid Mexican RFC triggers up to 16% IVA + 20% ISR platform withholding; non-USMCA CBT Clave T1 duty is 33.5%.'))
        warnings.append(_warn('mercado_mx_low_price_fee', 'medium',
                              'Orders under MXN 299 incur an additional fixed per-unit fee on Mercado Libre Mexico.'))

    elif mid == 'mercado_br':
        has_cnpj = _has_any(certs, 'BR_CNPJ', 'CNPJ')
        if mode == 'FULL' and (entity_type != 'local_entity' or not has_cnpj):
            if entity_type in ('cross_border', 'individual'):
                blocking_reasons.append('mercado_br_full_requires_local_cnpj')
                mandatory.append(_gate('BR_CNPJ', 'Brazilian CNPJ local entity for Mercado Envios Full', False,
                                       'Mercado Envios Full in Brazil requires a local CNPJ entity and formal RADAR import clearance.',
                                       blocked=True))
            else:
                mandatory.append(_gate('BR_CNPJ', 'Brazilian CNPJ local entity + RADAR import', has_cnpj,
                                       'Valid Brazilian CNPJ required for Mercado Envios Full.'))
        else:
            mandatory.append(_gate('BR_REMESSA_OR_TAX_ID', 'Brazil Remessa Conforme compliance or CPF/CNPJ registration',
                                   _has_any(certs, 'BR_REMESSA_CONFORME', 'REMESSA_CONFORME', 'BR_CNPJ', 'CNPJ', 'BR_CPF', 'CPF'),
                                   'CBT shipments must enroll in Remessa Conforme (and capture buyer CPF); local sellers need CNPJ/CPF.'))
        if cat in ('wireless_rf', 'electronics'):
            mandatory.append(_gate('ANATEL', 'Brazil ANATEL homologation (telecom/RF)', 'ANATEL' in certs,
                                   'ANATEL certification mandatory for RF/Bluetooth/Wi-Fi/telecom electronics in Brazil.'))
        if cat in ('electronics', 'battery_powered', 'toys_kids'):
            mandatory.append(_gate('INMETRO', 'Brazil INMETRO conformity certification', 'INMETRO' in certs,
                                   'INMETRO mark required for regulated toys, electrical appliances, and adapters.'))
        if cat in ('cosmetics_personal_care', 'food_supplements', 'medical_health'):
            mandatory.append(_gate('ANVISA', 'Brazil ANVISA sanitary registration', 'ANVISA' in certs,
                                   'ANVISA approval mandatory for cosmetics, supplements, and medical items.'))
        if reputation_level == 'red':
            blocking_reasons.append('mercado_reputation_red_blocked')
            mandatory.append(_gate('REPUTATION_THERMOMETER', 'Mercado Libre Reputation Thermometer >= Green', False,
                                   'Red reputation thermometer blocks BuyBox & scale.', blocked=True))
        elif reputation_level == 'yellow':
            warnings.append(_warn('mercado_reputation_yellow', 'high',
                                  'Yellow reputation thermometer impairs conversion and shipping subsidies.'))
        elif reputation_level is None:
            conditional.append(_cond_gate('REPUTATION_THERMOMETER', 'Mercado Libre Reputation Thermometer check', 'NEEDS_REVIEW',
                                          'Confirm Green reputation thermometer before scaling Brazil listings.', tag='UNKNOWN'))
        if order_usd is not None and order_usd > Decimal('50'):
            warnings.append(_warn('brazil_remessa_above_usd50', 'high',
                                  f'Order value USD {order_usd} exceeds Remessa Conforme USD 50 threshold: 60% federal import duty (minus USD 20 credit) + cascading ICMS por dentro applies.'))
        else:
            warnings.append(_warn('brazil_remessa_icms_por_dentro', 'high',
                                  'Brazil Remessa Conforme threshold (USD 50) + state ICMS por dentro ((CIF + Duty)/(1 - r_ICMS)) compounds effective tax sharply above nominal sum.'))

    elif mid == 'mercado_cl':
        if mode == 'FULL' or entity_type == 'local_entity':
            mandatory.append(_gate('CL_RUT', 'Chile RUT tax registration', 'CL_RUT' in certs,
                                   'Local Chilean RUT required for Mercado Envios Full and local VAT invoicing.'))
        else:
            mandatory.append(_gate('CL_CBT_CUSTOMS', 'Chile CBT customs & 19% IVA readiness',
                                   _has_any(certs, 'CL_CBT_CUSTOMS', 'CL_RUT'),
                                   'Confirm Chile CBT customs declaration (19% IVA + applicable 6% non-FTA tariff).'))
        if cat in ('electronics', 'battery_powered', 'wireless_rf'):
            mandatory.append(_gate('SEC_CL', 'Chile SEC electrical safety certification', 'SEC_CL' in certs,
                                   'SEC certification required for regulated electrical/powered goods in Chile.'))
        if cat in ('cosmetics_personal_care', 'food_supplements', 'medical_health'):
            mandatory.append(_gate('ISP_CL', 'Chile ISP sanitary registration', 'ISP_CL' in certs,
                                   'ISP approval required for cosmetics, supplements, and health devices.'))
        if reputation_level == 'red':
            blocking_reasons.append('mercado_reputation_red_blocked')
            mandatory.append(_gate('REPUTATION_THERMOMETER', 'Mercado Libre Reputation Thermometer >= Green', False,
                                   'Red reputation blocks scale.', blocked=True))
        elif reputation_level == 'yellow':
            warnings.append(_warn('mercado_reputation_yellow', 'high',
                                  'Yellow reputation thermometer reduces shipping discounts and conversion in Chile.'))
        elif reputation_level is None:
            conditional.append(_cond_gate('REPUTATION_THERMOMETER', 'Mercado Libre Reputation Thermometer check', 'NEEDS_REVIEW',
                                          'Confirm Green reputation thermometer before scaling Chile listings.', tag='UNKNOWN'))
        warnings.append(_warn('mercado_cl_iva_and_reputation', 'medium',
                              'Account for 19% IVA, 6% general customs duty (non-FTA), and Green reputation floor.'))

    elif mid == 'mercado_co':
        if mode == 'FULL' or entity_type == 'local_entity':
            mandatory.append(_gate('CO_RUT_NIT', 'Colombia RUT / NIT tax registration', 'CO_RUT_NIT' in certs,
                                   'Local Colombian RUT/NIT required for Mercado Envios Full.'))
        else:
            mandatory.append(_gate('CO_CBT_DIAN', 'Colombia CBT DIAN customs readiness',
                                   _has_any(certs, 'CO_CBT_DIAN', 'CO_RUT_NIT'),
                                   'Confirm Colombia DIAN customs declaration (19% IVA + duty rules).'))
        if cat in ('electronics', 'battery_powered'):
            mandatory.append(_gate('RETIE', 'Colombia RETIE electrical safety certification', 'RETIE' in certs,
                                   'RETIE certification required for regulated electrical goods.'))
        if cat == 'wireless_rf':
            mandatory.append(_gate('CRC_CO', 'Colombia CRC telecom homologation', 'CRC_CO' in certs,
                                   'CRC homologation required for wireless/cellular equipment.'))
        if cat in ('cosmetics_personal_care', 'food_supplements', 'medical_health'):
            mandatory.append(_gate('INVIMA', 'Colombia INVIMA sanitary registration', 'INVIMA' in certs,
                                   'INVIMA registration mandatory for cosmetics, food, supplements, and health devices.'))
        if reputation_level == 'red':
            blocking_reasons.append('mercado_reputation_red_blocked')
            mandatory.append(_gate('REPUTATION_THERMOMETER', 'Mercado Libre Reputation Thermometer >= Green', False,
                                   'Red reputation blocks scale.', blocked=True))
        elif reputation_level == 'yellow':
            warnings.append(_warn('mercado_reputation_yellow', 'high',
                                  'Yellow reputation thermometer reduces shipping discounts and conversion in Colombia.'))
        elif reputation_level is None:
            conditional.append(_cond_gate('REPUTATION_THERMOMETER', 'Mercado Libre Reputation Thermometer check', 'NEEDS_REVIEW',
                                          'Confirm Green reputation thermometer before scaling Colombia listings.', tag='UNKNOWN'))
        warnings.append(_warn('mercado_co_dian_and_reputation', 'medium',
                              'Account for 19% IVA, DIAN USD 200 origin-dependent rules, and Green reputation floor.'))

    elif mid == 'sea_deferred':
        mandatory.append(_gate('SEA_LOCAL_COMPLIANCE', 'Destination SEA local entity & product compliance (SNI/BPOM/SIRIM/FDA)',
                               'SEA_LOCAL_COMPLIANCE' in certs,
                               'Verify country-specific local registration and import restrictions (e.g. Indonesia SNI/BPOM).'))
        mandatory.append(_gate('POSITIVE_NET_CONTRIBUTION_GATE', 'Verified positive net contribution after >=28% take rate',
                               'POSITIVE_NET_CONTRIBUTION_GATE' in certs,
                               'Tier 4 deferred market requires explicit positive net contribution proof after 25%-30%+ take rate.'))
        warnings.append(_warn('deferred_tier_4_market', 'high',
                              'Southeast Asia (Shopee/Lazada/TikTok SEA) is deferred Tier 4 (lowest priority): compressed AOV and 15%-28%+ base take rate (25%-30%+ with ads/affiliates).'))

    missing_certs = [g['code'] for g in mandatory if g['status'] in ('MISSING', 'BLOCKED')]
    has_blocked = bool(blocking_reasons) or any(g['status'] == 'BLOCKED' for g in mandatory)
    has_missing = any(g['status'] == 'MISSING' for g in mandatory)
    has_unknown_conditional = any(g['status'] == 'NEEDS_REVIEW' and g['tag'] == 'UNKNOWN' for g in conditional)

    if has_blocked:
        status = 'STOP'
    elif has_missing or has_unknown_conditional:
        status = 'HOLD'
    else:
        status = 'READY'

    return {
        'schema': COMPLIANCE_SCHEMA,
        'market_id': mid,
        'platform': profile['platform'],
        'region': profile['region'],
        'priority_tier': profile['priority_tier'],
        'recommended_now': profile['recommended_now'],
        'category': cat,
        'fulfillment_mode': mode,
        'entity_type': entity_type,
        'status': status,
        'mandatory_gates': mandatory,
        'conditional_gates': conditional,
        'declared_certs': certs_list,
        'missing_certifications': missing_certs,
        'blocking_reasons': blocking_reasons,
        'risk_warnings': warnings,
        'assumptions': assumptions,
        'external_execution_allowed': False,
    }


def _parse_input_tags(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if type(raw) is not dict:
        raise ValueError('market_invalid_input_tags')
    out: dict[str, str] = {}
    for key, val in raw.items():
        k = _clean_text(key, 'input_tag_key', 64)
        v = _clean_text(val, 'input_tag_value', 24).upper()
        if v not in INPUT_TAG_CHOICES:
            raise ValueError(f'market_invalid_input_tag:{k}')
        out[k] = v
    return out


def _solve_break_even(
    fixed_cost: Decimal,
    proportional_rate: Decimal,
    *,
    tax_model: str,
    cif_is_fixed: bool,
    import_duty_rate: Decimal,
    import_duty_credit: Decimal,
    icms_rate: Decimal,
) -> tuple[Decimal | None, bool]:
    """Solve exact break-even gross price P > 0 (cent-quantized) where net_contribution(P) >= 0."""
    if tax_model == 'br_remessa_icms' and not cif_is_fixed:
        denom_icms = _ONE - icms_rate
        # Piecewise-linear concave net(P):
        # Segment 0 (duty == 0, i.e. import_duty_rate * P <= import_duty_credit)
        slope_zero = _ONE - proportional_rate - (icms_rate / denom_icms)
        if slope_zero <= _ZERO:
            return None, True
        p0_raw = _CENT if fixed_cost <= _ZERO else (fixed_cost / slope_zero)
        p0_ceil = max(_CENT, p0_raw.quantize(_CENT, rounding=ROUND_CEILING))
        # Check rounded cent price against the kink so cent-rounding never overshoots into Segment 1
        if import_duty_rate == _ZERO or p0_ceil * import_duty_rate <= import_duty_credit:
            return p0_ceil, False
        # Segment 1 (duty > 0, i.e. import_duty_rate * P > import_duty_credit)
        slope_active = _ONE - proportional_rate - ((import_duty_rate + icms_rate) / denom_icms)
        if slope_active <= _ZERO:
            return None, True
        adjusted_fixed = fixed_cost - (import_duty_credit / denom_icms)
        p1_raw = _CENT if adjusted_fixed <= _ZERO else (adjusted_fixed / slope_active)
        p1_ceil = max(_CENT, p1_raw.quantize(_CENT, rounding=ROUND_CEILING))
        return max(p0_ceil, p1_ceil), False

    retained = _ONE - proportional_rate
    if retained <= _ZERO:
        return None, True
    if fixed_cost <= _ZERO:
        return _CENT, False
    return max(_CENT, (fixed_cost / retained).quantize(_CENT, rounding=ROUND_CEILING)), False


def calculate_unit_economics(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Calculate exact-Decimal multi-region unit economics with zero fabrication.

    Rejects Python ``float``, ``NaN``, ``Infinity``, booleans, and negative rates.
    Missing required inputs yield ``status='HOLD'`` with ``missing_fields`` and
    ``None`` monetary outputs (never silently defaulted to ``0``).
    """
    if type(payload) is not dict:
        raise ValueError('market_invalid_economics_payload')
    unknown = set(payload) - _ECONOMICS_ALLOWED_KEYS
    if unknown:
        raise ValueError('market_unknown_economics_fields:' + ','.join(sorted(unknown)))

    profile = _require_market(payload.get('market_id'))
    mid = profile['market_id']
    tax_model = profile['tax_model']
    is_tiktok = profile['platform'] == 'tiktok'

    raw_currency = payload.get('currency')
    if raw_currency is None or raw_currency == '':
        currency = profile['default_currency']
    else:
        currency = _clean_text(raw_currency, 'currency', 8).upper()
        if not _CURRENCY_RE.fullmatch(currency) or currency not in profile['currencies']:
            raise ValueError(f'market_invalid_currency:{currency}')

    raw_cogs_currency = payload.get('cogs_currency')
    if raw_cogs_currency is None or raw_cogs_currency == '':
        cogs_currency = currency
    else:
        cogs_currency = _clean_text(raw_cogs_currency, 'cogs_currency', 8).upper()
        if not _CURRENCY_RE.fullmatch(cogs_currency):
            raise ValueError(f'market_invalid_cogs_currency:{cogs_currency}')

    fx_direction = payload.get('fx_direction', 'target_per_cogs')
    if fx_direction is None or fx_direction == '':
        fx_direction = 'target_per_cogs'
    else:
        fx_direction = _clean_text(fx_direction, 'fx_direction', 32)
        if fx_direction not in FX_DIRECTIONS:
            raise ValueError('market_invalid_fx_direction')

    caller_tags = _parse_input_tags(payload.get('input_tags'))

    # Parse all numeric fields strictly (float/NaN/Inf/negative rejected even on HOLD)
    gross_price = _parse_decimal(payload.get('gross_price'), 'gross_price', minimum=None, strict_gt=_ZERO)
    cogs = _parse_decimal(payload.get('cogs'), 'cogs', minimum=_ZERO)
    fx_rate = _parse_decimal(payload.get('fx_rate'), 'fx_rate', minimum=None, maximum=_MAX_FX, strict_gt=_ZERO)
    referral_fee_rate = _parse_decimal(payload.get('referral_fee_rate'), 'referral_fee_rate', minimum=_ZERO, maximum=_ONE, strict_lt=_ONE)
    fulfillment_fee = _parse_decimal(payload.get('fulfillment_fee'), 'fulfillment_fee', minimum=_ZERO)
    storage_fee = _parse_decimal(payload.get('storage_fee'), 'storage_fee', minimum=_ZERO)
    return_rate = _parse_decimal(payload.get('return_rate'), 'return_rate', minimum=_ZERO, maximum=_ONE, strict_lt=_ONE)
    return_loss_per_return = _parse_decimal(payload.get('return_loss_per_return'), 'return_loss_per_return', minimum=_ZERO)
    ad_rate = _parse_decimal(payload.get('ad_rate'), 'ad_rate', minimum=_ZERO, maximum=_ONE, strict_lt=_ONE)
    affiliate_commission_rate = _parse_decimal(
        payload.get('affiliate_commission_rate'), 'affiliate_commission_rate', minimum=_ZERO, maximum=_ONE, strict_lt=_ONE
    )
    sample_cost_per_unit = _parse_decimal(payload.get('sample_cost_per_unit'), 'sample_cost_per_unit', minimum=_ZERO)
    sample_cost_total = _parse_decimal(payload.get('sample_cost_total'), 'sample_cost_total', minimum=_ZERO)
    raw_sample_units = payload.get('expected_sample_attributed_units')
    if raw_sample_units is None or raw_sample_units == '':
        expected_sample_units: int | None = None
    elif type(raw_sample_units) is int and 1 <= raw_sample_units <= 10**9:
        expected_sample_units = raw_sample_units
    else:
        raise ValueError('market_invalid_expected_sample_attributed_units')

    payment_fee_rate = _parse_decimal(payload.get('payment_fee_rate'), 'payment_fee_rate', minimum=_ZERO, maximum=_ONE, strict_lt=_ONE)
    fixed_platform_fee = _parse_decimal(payload.get('fixed_platform_fee'), 'fixed_platform_fee', minimum=_ZERO)
    tax_rate = _parse_decimal(payload.get('tax_rate'), 'tax_rate', minimum=_ZERO, maximum=_ONE, strict_lt=_ONE)
    vat_rate = _parse_decimal(payload.get('vat_rate'), 'vat_rate', minimum=_ZERO, maximum=_ONE, strict_lt=_ONE)
    iva_rate = _parse_decimal(payload.get('iva_rate'), 'iva_rate', minimum=_ZERO, maximum=_ONE, strict_lt=_ONE)
    isr_withholding_rate = _parse_decimal(
        payload.get('isr_withholding_rate'), 'isr_withholding_rate', minimum=_ZERO, maximum=_ONE, strict_lt=_ONE
    )
    import_duty_rate = _parse_decimal(payload.get('import_duty_rate'), 'import_duty_rate', minimum=_ZERO, maximum=Decimal('5'))
    import_duty_credit = _parse_decimal(payload.get('import_duty_credit'), 'import_duty_credit', minimum=_ZERO)
    icms_rate = _parse_decimal(payload.get('icms_rate'), 'icms_rate', minimum=_ZERO, maximum=_ONE, strict_lt=_ONE)
    cif_value = _parse_decimal(payload.get('cif_value'), 'cif_value', minimum=_ZERO)
    fixed_customs_duty = _parse_decimal(payload.get('fixed_customs_duty'), 'fixed_customs_duty', minimum=_ZERO)
    epr_gpsr_unit_fee = _parse_decimal(payload.get('epr_gpsr_unit_fee'), 'epr_gpsr_unit_fee', minimum=_ZERO)

    price_includes_vat = payload.get('price_includes_vat', True)
    if type(price_includes_vat) is not bool:
        raise ValueError('market_invalid_price_includes_vat')
    price_includes_iva = payload.get('price_includes_iva', True)
    if type(price_includes_iva) is not bool:
        raise ValueError('market_invalid_price_includes_iva')

    # Same-currency FX consistency and mutual-exclusion checks run before HOLD
    if cogs_currency == currency and fx_rate is not None and fx_rate != _ONE:
        raise ValueError('market_invalid_fx_rate:same_currency_must_be_one')
    if sample_cost_per_unit is not None and sample_cost_total is not None:
        raise ValueError('market_invalid_sample_cost:provide_either_per_unit_or_total')

    # Identify missing required fields (ZERO FABRICATION)
    missing: list[str] = []
    core_required = (
        ('gross_price', gross_price),
        ('cogs', cogs),
        ('referral_fee_rate', referral_fee_rate),
        ('fulfillment_fee', fulfillment_fee),
        ('storage_fee', storage_fee),
        ('return_rate', return_rate),
        ('return_loss_per_return', return_loss_per_return),
        ('ad_rate', ad_rate),
    )
    for name, val in core_required:
        if val is None:
            missing.append(name)

    if cogs_currency != currency and fx_rate is None:
        missing.append('fx_rate')

    if is_tiktok and affiliate_commission_rate is None:
        missing.append('affiliate_commission_rate')
    if sample_cost_total is not None and expected_sample_units is None:
        missing.append('expected_sample_attributed_units')

    if tax_model == 'br_remessa_icms':
        if icms_rate is None:
            missing.append('icms_rate')
        if import_duty_rate is None:
            missing.append('import_duty_rate')
    elif tax_model == 'mx_rfc_iva_isr':
        if iva_rate is None:
            missing.append('iva_rate')
        if isr_withholding_rate is None:
            missing.append('isr_withholding_rate')
    elif tax_model in ('eu_vat', 'me_vat'):
        if vat_rate is None:
            missing.append('vat_rate')
    else:
        if tax_rate is None and vat_rate is None and import_duty_rate is None:
            missing.append('tax_rate')

    # Build explicit epistemic tags
    field_tags: dict[str, str] = {}
    tracked_fields = {
        'gross_price': gross_price,
        'cogs': cogs,
        'fx_rate': fx_rate if cogs_currency != currency else _ONE,
        'referral_fee_rate': referral_fee_rate,
        'fulfillment_fee': fulfillment_fee,
        'storage_fee': storage_fee,
        'return_rate': return_rate,
        'return_loss_per_return': return_loss_per_return,
        'ad_rate': ad_rate,
    }
    if is_tiktok or affiliate_commission_rate is not None:
        tracked_fields['affiliate_commission_rate'] = affiliate_commission_rate
    if tax_model == 'br_remessa_icms':
        tracked_fields['icms_rate'] = icms_rate
        tracked_fields['import_duty_rate'] = import_duty_rate
    elif tax_model == 'mx_rfc_iva_isr':
        tracked_fields['iva_rate'] = iva_rate
        tracked_fields['isr_withholding_rate'] = isr_withholding_rate
    elif tax_model in ('eu_vat', 'me_vat'):
        tracked_fields['vat_rate'] = vat_rate
    else:
        any_std_tax = False
        if tax_rate is not None:
            tracked_fields['tax_rate'] = tax_rate
            any_std_tax = True
        if vat_rate is not None:
            tracked_fields['vat_rate'] = vat_rate
            any_std_tax = True
        if import_duty_rate is not None:
            tracked_fields['import_duty_rate'] = import_duty_rate
            any_std_tax = True
        if not any_std_tax:
            tracked_fields['tax_rate'] = None

    for key, val in tracked_fields.items():
        if val is None:
            field_tags[key] = 'UNKNOWN'
        elif key == 'fx_rate' and cogs_currency == currency:
            field_tags[key] = 'FACT'
        else:
            field_tags[key] = caller_tags.get(key, 'ASSUMPTION')

    warnings: list[dict[str, Any]] = []
    if profile['priority_tier'] == 'deferred_tier_4':
        warnings.append(_warn('deferred_tier_4_market', 'high',
                              'Southeast Asia is deferred Tier 4; verify positive net contribution after 25%-30%+ take rate.'))

    assumptions: list[str] = [
        'Missing required inputs are never fabricated as 0; calculation returns HOLD until explicitly provided.',
        'Returned units forfeit gross revenue plus caller-supplied return_loss_per_return (reverse shipping/damage net of salvage).',
    ]

    if missing:
        return {
            'schema': ECONOMICS_SCHEMA,
            'market_id': mid,
            'platform': profile['platform'],
            'region': profile['region'],
            'priority_tier': profile['priority_tier'],
            'currency': currency,
            'cogs_currency': cogs_currency,
            'fx_rate': None if fx_rate is None else format(fx_rate, 'f'),
            'status': 'HOLD',
            'missing_fields': sorted(set(missing)),
            'field_tags': field_tags,
            'gross_price': None if gross_price is None else _fmt_money(gross_price),
            'referral_fee': None,
            'fulfillment_fee': None if fulfillment_fee is None else _fmt_money(fulfillment_fee),
            'storage_fee': None if storage_fee is None else _fmt_money(storage_fee),
            'tax_or_withholding': None,
            'affiliate_or_ad_fee': None,
            'return_reserve': None,
            'cogs_converted': None,
            'net_contribution': None,
            'contribution_margin_pct': None,
            'break_even_price': None,
            'breakdown': None,
            'assumptions': assumptions,
            'warnings': warnings,
            'external_execution_allowed': False,
        }

    # --- All required inputs present: exact Decimal calculation ---
    assert gross_price is not None and cogs is not None
    assert referral_fee_rate is not None and fulfillment_fee is not None
    assert storage_fee is not None and return_rate is not None
    assert return_loss_per_return is not None and ad_rate is not None

    if cogs_currency == currency:
        effective_fx = _ONE
        cogs_converted = cogs
    else:
        assert fx_rate is not None
        effective_fx = fx_rate
        if fx_direction == 'target_per_cogs':
            cogs_converted = cogs * fx_rate
        else:
            cogs_converted = cogs / fx_rate
        assumptions.append(
            f'Converted COGS from {cogs_currency} to {currency} using explicit caller fx_rate={format(fx_rate, "f")} ({fx_direction}).'
        )

    eff_payment_rate = payment_fee_rate if payment_fee_rate is not None else _ZERO
    eff_fixed_platform = fixed_platform_fee if fixed_platform_fee is not None else _ZERO
    eff_affiliate_rate = affiliate_commission_rate if affiliate_commission_rate is not None else _ZERO
    eff_fixed_customs = fixed_customs_duty if fixed_customs_duty is not None else _ZERO
    eff_epr_fee = epr_gpsr_unit_fee if epr_gpsr_unit_fee is not None else _ZERO

    if sample_cost_total is not None:
        assert expected_sample_units is not None
        eff_sample_per_unit = sample_cost_total / Decimal(expected_sample_units)
        assumptions.append(
            f'Amortized sample_cost_total ({format(sample_cost_total, "f")}) across {expected_sample_units} expected attributed units.'
        )
    elif sample_cost_per_unit is not None:
        eff_sample_per_unit = sample_cost_per_unit
    else:
        eff_sample_per_unit = _ZERO

    referral_fee = gross_price * referral_fee_rate + eff_fixed_platform
    payment_fee = gross_price * eff_payment_rate
    if eff_payment_rate > _ZERO:
        referral_fee += payment_fee

    ad_fee = gross_price * ad_rate
    affiliate_fee = gross_price * eff_affiliate_rate
    affiliate_or_ad_fee = ad_fee + affiliate_fee + eff_sample_per_unit

    return_reserve = return_rate * (gross_price + return_loss_per_return)

    # Regional tax / withholding calculation
    breakdown: dict[str, str | None] = {
        'referral_commission': _fmt_money(gross_price * referral_fee_rate),
        'fixed_platform_fee': _fmt_money(eff_fixed_platform),
        'payment_fee': _fmt_money(payment_fee),
        'ad_fee': _fmt_money(ad_fee),
        'affiliate_commission': _fmt_money(affiliate_fee),
        'sample_cost_per_unit': _fmt_money(eff_sample_per_unit),
        'fixed_customs_duty': _fmt_money(eff_fixed_customs),
        'epr_gpsr_unit_fee': _fmt_money(eff_epr_fee),
    }

    tax_prop_rate = _ZERO
    tax_fixed_extra = eff_fixed_customs + eff_epr_fee
    cif_is_fixed = cif_value is not None
    eff_duty_rate = import_duty_rate if import_duty_rate is not None else _ZERO
    eff_duty_credit = import_duty_credit if import_duty_credit is not None else _ZERO
    eff_icms_rate = icms_rate if icms_rate is not None else _ZERO

    if tax_model == 'br_remessa_icms':
        assert icms_rate is not None and import_duty_rate is not None
        base_cif = cif_value if cif_value is not None else gross_price
        if not cif_is_fixed:
            assumptions.append('Brazil Remessa Conforme CIF defaulted to gross_price because explicit cif_value was not supplied.')
        federal_duty = max(_ZERO, base_cif * import_duty_rate - eff_duty_credit)
        icms_base = (base_cif + federal_duty) / (_ONE - icms_rate)
        icms_amount = icms_base * icms_rate
        tax_or_withholding = federal_duty + icms_amount + tax_fixed_extra
        if cif_is_fixed:
            tax_fixed_extra = tax_or_withholding
        breakdown.update({
            'cif_value': _fmt_money(base_cif),
            'federal_import_duty': _fmt_money(federal_duty),
            'icms_por_dentro_base': _fmt_money(icms_base),
            'icms_amount': _fmt_money(icms_amount),
        })
        assumptions.append(
            f'Brazil ICMS por dentro cascading formula applied: Base = (CIF + Duty) / (1 - {format(icms_rate, "f")}).'
        )
    elif tax_model == 'mx_rfc_iva_isr':
        assert iva_rate is not None and isr_withholding_rate is not None
        if price_includes_iva:
            net_of_iva = gross_price / (_ONE + iva_rate)
            iva_amount = gross_price - net_of_iva
            isr_amount = net_of_iva * isr_withholding_rate
            tax_prop_rate = (iva_rate + isr_withholding_rate) / (_ONE + iva_rate)
            assumptions.append('Mexico retail gross_price treated as IVA-inclusive; ISR withholding computed on pre-IVA base.')
        else:
            iva_amount = gross_price * iva_rate
            isr_amount = gross_price * isr_withholding_rate
            tax_prop_rate = iva_rate + isr_withholding_rate
            assumptions.append('Mexico gross_price treated as pre-IVA; IVA and ISR applied directly to gross_price.')
        duty_amount = _ZERO
        if import_duty_rate is not None:
            if cif_is_fixed:
                assert cif_value is not None
                duty_amount = cif_value * import_duty_rate
                tax_fixed_extra += duty_amount
            else:
                duty_amount = gross_price * import_duty_rate
                tax_prop_rate += import_duty_rate
        tax_or_withholding = iva_amount + isr_amount + duty_amount + eff_fixed_customs + eff_epr_fee
        breakdown.update({
            'iva_amount': _fmt_money(iva_amount),
            'isr_withholding': _fmt_money(isr_amount),
            'import_duty': _fmt_money(duty_amount),
        })
        if isr_withholding_rate >= Decimal('0.15'):
            warnings.append(_warn('mx_high_isr_withholding', 'high',
                                  'ISR withholding rate >=15% indicates missing Mexican RFC; register RFC to reduce withholding.'))
    elif tax_model in ('eu_vat', 'me_vat'):
        assert vat_rate is not None
        if price_includes_vat:
            vat_amount = gross_price - (gross_price / (_ONE + vat_rate))
            tax_prop_rate = vat_rate / (_ONE + vat_rate)
            assumptions.append('Destination retail gross_price treated as VAT-inclusive.')
        else:
            vat_amount = gross_price * vat_rate
            tax_prop_rate = vat_rate
            assumptions.append('Destination gross_price treated as VAT-exclusive.')
        duty_amount = _ZERO
        if import_duty_rate is not None:
            if cif_is_fixed:
                assert cif_value is not None
                duty_amount = cif_value * import_duty_rate
                tax_fixed_extra += duty_amount
            else:
                duty_amount = gross_price * import_duty_rate
                tax_prop_rate += import_duty_rate
        tax_or_withholding = vat_amount + duty_amount + eff_fixed_customs + eff_epr_fee
        breakdown.update({
            'vat_amount': _fmt_money(vat_amount),
            'import_duty': _fmt_money(duty_amount),
        })
    else:
        # Standard tax model (ozon_ru, amazon_us, tiktok_us, mercado_cl, mercado_co, sea_deferred)
        tax_amount = _ZERO
        vat_amount = _ZERO
        duty_amount = _ZERO
        if tax_rate is not None:
            tax_amount = gross_price * tax_rate
            tax_prop_rate += tax_rate
        if vat_rate is not None:
            if price_includes_vat:
                vat_amount = gross_price - (gross_price / (_ONE + vat_rate))
                tax_prop_rate += vat_rate / (_ONE + vat_rate)
            else:
                vat_amount = gross_price * vat_rate
                tax_prop_rate += vat_rate
        if import_duty_rate is not None:
            if cif_is_fixed:
                assert cif_value is not None
                duty_amount = cif_value * import_duty_rate
                tax_fixed_extra += duty_amount
            else:
                duty_amount = gross_price * import_duty_rate
                tax_prop_rate += import_duty_rate
        tax_or_withholding = tax_amount + vat_amount + duty_amount + eff_fixed_customs + eff_epr_fee
        breakdown.update({
            'tax_amount': _fmt_money(tax_amount),
            'vat_amount': _fmt_money(vat_amount),
            'import_duty': _fmt_money(duty_amount),
        })

    effective_tax_rate_pct = (tax_or_withholding / gross_price) * _HUNDRED
    breakdown['effective_tax_rate_pct'] = _fmt_rate_pct(effective_tax_rate_pct)

    net_contribution = (
        gross_price
        - referral_fee
        - fulfillment_fee
        - storage_fee
        - tax_or_withholding
        - affiliate_or_ad_fee
        - return_reserve
        - cogs_converted
    )
    contribution_margin_pct = (net_contribution / gross_price) * _HUNDRED

    fixed_for_be = (
        cogs_converted
        + fulfillment_fee
        + storage_fee
        + eff_fixed_platform
        + eff_sample_per_unit
        + (return_rate * return_loss_per_return)
        + tax_fixed_extra
    )
    prop_for_be = referral_fee_rate + eff_payment_rate + ad_rate + eff_affiliate_rate + return_rate + tax_prop_rate
    break_even_dec, impossible_be = _solve_break_even(
        fixed_for_be,
        prop_for_be,
        tax_model=tax_model,
        cif_is_fixed=cif_is_fixed,
        import_duty_rate=eff_duty_rate,
        import_duty_credit=eff_duty_credit,
        icms_rate=eff_icms_rate,
    )

    if impossible_be:
        warnings.append(_warn('impossible_break_even_rate_exceeds_100_pct', 'high',
                              'Combined proportional fees, taxes, and return rate >= 100%; no finite break-even price exists.'))
    if net_contribution < _ZERO:
        warnings.append(_warn('negative_net_contribution', 'high',
                              f'Unit net contribution is negative ({_fmt_money(net_contribution)} {currency}); do not list at this price.'))

    output_tag = 'FACT' if all(v == 'FACT' for v in field_tags.values()) else (
        'ESTIMATE' if any(v == 'ESTIMATE' for v in field_tags.values()) and not any(v == 'ASSUMPTION' for v in field_tags.values())
        else 'ASSUMPTION'
    )
    field_tags['net_contribution'] = output_tag
    field_tags['break_even_price'] = 'UNKNOWN' if break_even_dec is None else output_tag

    return {
        'schema': ECONOMICS_SCHEMA,
        'market_id': mid,
        'platform': profile['platform'],
        'region': profile['region'],
        'priority_tier': profile['priority_tier'],
        'currency': currency,
        'cogs_currency': cogs_currency,
        'fx_rate': format(effective_fx, 'f'),
        'status': 'CALCULATED',
        'missing_fields': [],
        'field_tags': field_tags,
        'gross_price': _fmt_money(gross_price),
        'referral_fee': _fmt_money(referral_fee),
        'fulfillment_fee': _fmt_money(fulfillment_fee),
        'storage_fee': _fmt_money(storage_fee),
        'tax_or_withholding': _fmt_money(tax_or_withholding),
        'affiliate_or_ad_fee': _fmt_money(affiliate_or_ad_fee),
        'return_reserve': _fmt_money(return_reserve),
        'cogs_converted': _fmt_money(cogs_converted),
        'net_contribution': _fmt_money(net_contribution),
        'contribution_margin_pct': _fmt_rate_pct(contribution_margin_pct),
        'break_even_price': None if break_even_dec is None else _fmt_money(break_even_dec, rounding=ROUND_CEILING),
        'breakdown': breakdown,
        'assumptions': assumptions,
        'warnings': warnings,
        'external_execution_allowed': False,
    }


def invoke(name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """Dispatch Wave 2 MCP/service read-only calls for multi-region market profiles."""
    payload = {} if args is None else args
    if type(payload) is not dict:
        raise ValueError('invalid_arguments')

    if name == 'commerce_market_profiles_list':
        if set(payload) - _LIST_ALLOWED_KEYS:
            raise ValueError('invalid_arguments')
        return list_markets(
            include_deferred=payload.get('include_deferred', False),
            platform=payload.get('platform'),
            region=payload.get('region'),
        )

    if name == 'commerce_market_compliance_check':
        if set(payload) - _COMPLIANCE_ALLOWED_KEYS:
            raise ValueError('invalid_arguments')
        for req in ('market_id', 'category', 'fulfillment_mode'):
            if req not in payload:
                raise ValueError('invalid_arguments')
        return compliance_preflight(
            payload['market_id'],
            payload['category'],
            payload['fulfillment_mode'],
            declared_certs=payload.get('declared_certs'),
            entity_type=payload.get('entity_type'),
            order_value_usd=payload.get('order_value_usd'),
            reputation_level=payload.get('reputation_level'),
        )

    if name == 'commerce_market_unit_economics':
        return calculate_unit_economics(payload)

    raise ValueError('unknown_market_profiles_tool')
