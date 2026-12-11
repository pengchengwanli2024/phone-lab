"""Fail-closed read-only marketplace adapters & offline settlement export parsers.

Supports Amazon SP-API (NA/EU/ME), TikTok Shop Open API (NA/EU/ME), and
Mercado Libre API (LATAM: MX/BR/CL/CO).

Security and accounting invariants:
- Strictly read-only allowlisted HTTPS hosts, paths, and HTTP methods. Foreign
  hosts, non-HTTPS schemes, path traversal, query smuggling, and write/mutation
  methods or paths are rejected fail-closed.
- Zero buyer/seller PII is retained: canonical projections extract an explicit
  non-PII field allowlist so buyer names, emails, phones, addresses, and tax IDs
  are stripped completely.
- Exact ``Decimal`` arithmetic everywhere: unknown money or inventory fields
  remain ``None`` (never fabricated as ``0``).
- Offline settlement/statement parsers neutralize CSV formula injection
  (``=``, ``+``, ``-``, ``@``) on text cells without corrupting negative
  ``Decimal`` amounts, and reject oversized payloads (>5 MiB).
- No live network writes and no automatic DB persistence; every response carries
  ``external_execution_allowed=False``.
"""
from __future__ import annotations

import copy
import csv
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import io
import json
import re
from typing import Any, Callable, Mapping
from urllib.parse import parse_qsl, unquote, urlsplit

from order_imports import CURRENCIES
from research import canonical, digest

SCHEMA = 'commerce-marketplace-adapters-v1'
EXPORT_SCHEMA = 'commerce-marketplace-export-v1'
ORDER_SCHEMA = 'commerce-marketplace-order-v1'
INVENTORY_SCHEMA = 'commerce-marketplace-inventory-v1'
HEALTH_SCHEMA = 'commerce-marketplace-seller-health-v1'

MAX_EXPORT_BYTES = 5 * 1024 * 1024  # 5 MiB hard cap
MAX_EXPORT_ROWS = 50_000
MAX_TEXT_LEN = 300
MAX_ID_LEN = 128

_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_CURRENCY_RE = re.compile(r'^[A-Z]{3}$')
_MARKET_RE = re.compile(r'^[A-Z]{2}$')
_PARAM_KEY_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
_SEGMENT_RE = r'[A-Za-z0-9_-]{1,64}'
_AMOUNT_RE = re.compile(r'^-?[0-9]+(?:\.[0-9]{1,8})?$')
_FORMULA_PREFIXES = ('=', '+', '-', '@')

SETTLEMENT_CATEGORIES = frozenset({
    'sale',
    'discount',
    'commission',
    'fulfillment',
    'refund',
    'return',
    'advertising',
    'purchase',
    'inbound_shipping',
    'payout',
    'platform_accrual',
    'adjustment',
})

SETTLEMENT_REF_CATEGORIES = frozenset({
    'sale',
    'discount',
    'commission',
    'fulfillment',
    'refund',
    'return',
    'adjustment',
    'payout',
})

ADAPTERS: dict[str, dict[str, Any]] = {
    'amazon': {
        'id': 'amazon',
        'label': 'Amazon SP-API',
        'regions': ('NA', 'EU', 'ME'),
        'markets': ('US', 'CA', 'MX', 'DE', 'UK', 'FR', 'IT', 'ES', 'AE', 'SA'),
        'hosts': (
            'sellingpartnerapi-na.amazon.com',
            'sellingpartnerapi-eu.amazon.com',
        ),
        'region_hosts': {
            'NA': 'sellingpartnerapi-na.amazon.com',
            'EU': 'sellingpartnerapi-eu.amazon.com',
            'ME': 'sellingpartnerapi-eu.amazon.com',
        },
        'auth_requirements': (
            'lwa_client_id',
            'lwa_client_secret',
            'lwa_refresh_token',
            'marketplace_id',
        ),
        'export_formats': ('tsv', 'csv'),
        'endpoints': (
            {'method': 'GET', 'path': '/orders/v0/orders', 'regex': re.compile(r'^/orders/v0/orders$')},
            {'method': 'GET', 'path': '/finances/v0/financialEvents', 'regex': re.compile(r'^/finances/v0/financialEvents$')},
            {'method': 'GET', 'path': '/fba/inventory/v1/summaries', 'regex': re.compile(r'^/fba/inventory/v1/summaries$')},
        ),
    },
    'tiktok': {
        'id': 'tiktok',
        'label': 'TikTok Shop Open API',
        'regions': ('NA', 'EU', 'ME'),
        'markets': ('US', 'UK', 'DE', 'FR', 'IT', 'ES', 'IE', 'SA', 'AE'),
        'hosts': (
            'open-api.tiktokglobalshop.com',
        ),
        'region_hosts': {
            'NA': 'open-api.tiktokglobalshop.com',
            'EU': 'open-api.tiktokglobalshop.com',
            'ME': 'open-api.tiktokglobalshop.com',
        },
        'auth_requirements': (
            'app_key',
            'app_secret',
            'access_token',
            'shop_cipher',
        ),
        'export_formats': ('csv', 'json'),
        'endpoints': (
            {'method': 'POST', 'path': '/order/202309/orders/search', 'regex': re.compile(r'^/order/202309/orders/search$')},
            {'method': 'GET', 'path': '/finance/202309/statements', 'regex': re.compile(r'^/finance/202309/statements$')},
            {'method': 'POST', 'path': '/product/202309/products/search', 'regex': re.compile(r'^/product/202309/products/search$')},
        ),
    },
    'mercado': {
        'id': 'mercado',
        'label': 'Mercado Libre API',
        'regions': ('LATAM',),
        'markets': ('MX', 'BR', 'CL', 'CO'),
        'hosts': (
            'api.mercadolibre.com',
        ),
        'region_hosts': {
            'LATAM': 'api.mercadolibre.com',
        },
        'auth_requirements': (
            'client_id',
            'client_secret',
            'access_token',
            'seller_id',
        ),
        'export_formats': ('csv', 'json'),
        'endpoints': (
            {'method': 'GET', 'path': '/orders/search', 'regex': re.compile(r'^/orders/search$')},
            {'method': 'GET', 'path': '/users/{user_id}', 'regex': re.compile(rf'^/users/{_SEGMENT_RE}$')},
            {'method': 'GET', 'path': '/users/{user_id}/items/search', 'regex': re.compile(rf'^/users/{_SEGMENT_RE}/items/search$')},
            {'method': 'GET', 'path': '/shipments/{shipment_id}', 'regex': re.compile(rf'^/shipments/{_SEGMENT_RE}$')},
            {
                'method': 'GET',
                'path': '/billing/integration/periods/key/{key}/group/ML/details',
                'regex': re.compile(rf'^/billing/integration/periods/key/{_SEGMENT_RE}/group/ML/details$'),
            },
        ),
    },
}

TIKTOK_READONLY_PATHS = frozenset(ep['path'] for ep in ADAPTERS['tiktok']['endpoints'])

READ_ONLY = frozenset({
    'commerce_marketplace_adapters_status',
    'commerce_marketplace_export_preview',
    'commerce_marketplace_order_normalize',
})

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_marketplace_adapters_status',
        'description': (
            '只读查看多平台（Amazon SP-API、TikTok Shop、Mercado Libre）适配器支持区域、'
            '白名单只读接口与鉴权字段清单；绝不返回密钥或发起外网写操作。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'platform': {'type': 'string', 'enum': ['all', 'amazon', 'tiktok', 'mercado']},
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
        'name': 'commerce_marketplace_export_preview',
        'description': (
            '离线只读解析 Amazon TSV/CSV、TikTok Shop CSV/JSON、Mercado Libre CSV/JSON 结算导出，'
            '输出与对账模块兼容的精确 Decimal 明细与币种/分类汇总；防公式注入，不写库不发网。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'platform': {'type': 'string', 'enum': ['amazon', 'tiktok', 'mercado']},
                'market': {'type': 'string', 'pattern': r'^[A-Z]{2}$'},
                'content': {'type': 'string', 'minLength': 1, 'maxLength': MAX_EXPORT_BYTES},
                'format': {'type': 'string', 'enum': ['auto', 'tsv', 'csv', 'json']},
                'max_preview_lines': {'type': 'integer', 'minimum': 1, 'maximum': 500},
            },
            'required': ['platform', 'market', 'content'],
            'additionalProperties': False,
        },
        'annotations': {
            'readOnlyHint': True,
            'destructiveHint': False,
            'openWorldHint': False,
        },
    },
    {
        'name': 'commerce_marketplace_order_normalize',
        'description': (
            '离线只读规范化 Amazon/TikTok/Mercado Libre 原始订单载荷，彻底剥离买家姓名、'
            '邮箱、电话与收货地址等 PII，保留精确 Decimal 金额（缺失保持 null）。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'platform': {'type': 'string', 'enum': ['amazon', 'tiktok', 'mercado']},
                'market': {'type': 'string', 'pattern': r'^[A-Z]{2}$'},
                'raw': {'type': 'object'},
            },
            'required': ['platform', 'market', 'raw'],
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


def _require_platform(platform: Any) -> str:
    if type(platform) is not str:
        raise ValueError('unsupported_marketplace_platform')
    key = platform.strip().lower()
    if key not in ADAPTERS:
        raise ValueError('unsupported_marketplace_platform')
    return key


def _require_market(platform: str, market: Any) -> str:
    if type(market) is not str:
        raise ValueError('invalid_marketplace_market')
    code = market.strip().upper()
    if not _MARKET_RE.fullmatch(code) or code not in ADAPTERS[platform]['markets']:
        raise ValueError('invalid_marketplace_market')
    return code


def _clean_text(value: Any, *, max_len: int = MAX_TEXT_LEN) -> str:
    if value is None:
        return ''
    text = re.sub(r'[\r\n\t]+', ' ', str(value))
    text = _CONTROL_RE.sub('', text).strip()
    return text[:max_len]


def _sanitize_text_cell(value: Any, *, max_len: int = MAX_TEXT_LEN) -> tuple[str, bool]:
    """Sanitize an untrusted export text cell against CSV/Excel formula injection."""
    if value is None:
        return '', False
    raw = re.sub(r'[\r\n\t]+', ' ', str(value))
    raw = _CONTROL_RE.sub('', raw).strip()
    if not raw:
        return '', False
    sanitized = False
    if raw[0] in _FORMULA_PREFIXES:
        raw = "'" + raw
        sanitized = True
    return raw[:max_len], sanitized


def _safe_source_sha(raw: Mapping[str, Any]) -> str:
    try:
        return digest(canonical(dict(raw)))
    except (TypeError, ValueError):
        raise ValueError('invalid_payload_value') from None


def _decimal_str(value: Any) -> str | None:
    """Parse exact Decimal string; unknown/empty returns None (never fabricates 0)."""
    if value is None or type(value) is bool:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 64:
            return None
        # Allow standard thousands commas only when unambiguous (e.g. "1,234.56")
        if re.fullmatch(r'-?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,8})?', cleaned):
            cleaned = cleaned.replace(',', '')
    elif isinstance(value, (int, Decimal)):
        cleaned = str(value)
        if len(cleaned) > 64:
            return None
    elif isinstance(value, float):
        cleaned = repr(value)
        if len(cleaned) > 64:
            return None
    else:
        return None
    try:
        dec = Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite() or abs(dec) > Decimal('1000000000000'):
        return None
    exp = dec.as_tuple().exponent
    if not isinstance(exp, int) or abs(exp) > 12:
        return None
    return format(dec, 'f')


def _strict_decimal_str(raw: Any) -> str | None:
    """Strict settlement amount parser preserving negative Decimals; never uses formula escaping."""
    if raw is None or type(raw) is bool:
        return None
    if isinstance(raw, (int, Decimal)):
        try:
            dec = Decimal(raw)
        except InvalidOperation:
            return None
        exp = dec.as_tuple().exponent
        if not dec.is_finite() or abs(dec) > Decimal('1000000000000') or not isinstance(exp, int) or abs(exp) > 12:
            return None
        formatted = format(dec, 'f')
        return formatted if _AMOUNT_RE.fullmatch(formatted) else None
    if isinstance(raw, float):
        try:
            dec = Decimal(repr(raw))
        except InvalidOperation:
            return None
        exp = dec.as_tuple().exponent
        if not dec.is_finite() or abs(dec) > Decimal('1000000000000') or not isinstance(exp, int) or abs(exp) > 12:
            return None
        formatted = format(dec, 'f')
        return formatted if _AMOUNT_RE.fullmatch(formatted) else None
    if isinstance(raw, str):
        text = raw.strip()
        if not text or len(text) > 64:
            return None
        if re.fullmatch(r'-?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,8})?', text):
            text = text.replace(',', '')
    else:
        return None
    if not _AMOUNT_RE.fullmatch(text):
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    exp = dec.as_tuple().exponent
    if not dec.is_finite() or abs(dec) > Decimal('1000000000000') or not isinstance(exp, int) or abs(exp) > 8:
        return None
    return format(dec, 'f')


def _opt_int(value: Any, *, allow_negative: bool = False) -> int | None:
    if value is None or type(value) is bool:
        return None
    if isinstance(value, int):
        num = value
    elif isinstance(value, str) and value.strip():
        if not re.fullmatch(r'-?[0-9]{1,12}', value.strip()):
            return None
        num = int(value.strip())
    else:
        return None
    if not allow_negative and num < 0:
        return None
    if abs(num) > 10**12:
        return None
    return num


def _currency_code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    code = value.strip().upper()
    if _CURRENCY_RE.fullmatch(code) and code in CURRENCIES:
        return code
    return None


def _iso_time(value: Any) -> str | None:
    if value is None or type(value) is bool:
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (value != value or abs(value) == float('inf')):
            return None
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        if not (0 < ts < 4_102_444_800):
            return None
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if re.fullmatch(r'[0-9]{9,13}', raw):
        return _iso_time(int(raw))
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', raw):
        try:
            date.fromisoformat(raw)
        except ValueError:
            return None
        return raw
    candidate = raw
    if candidate.endswith(' UTC'):
        candidate = candidate[:-4].strip() + '+00:00'
    elif candidate.endswith('Z'):
        candidate = candidate[:-1] + '+00:00'
    candidate = candidate.replace(' ', 'T', 1) if re.match(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}', candidate) else candidate
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.date().isoformat()
    return dt.astimezone(timezone.utc).isoformat()


def _validate_path_safety(raw_path: str) -> str:
    if not isinstance(raw_path, str) or not raw_path:
        raise ValueError('endpoint_not_allowed')
    if _CONTROL_RE.search(raw_path) or '\\' in raw_path or ' ' in raw_path or '#' in raw_path:
        raise ValueError('path_traversal_rejected')
    if '?' in raw_path or ';' in raw_path:
        raise ValueError('query_injection_rejected')
    lowered = raw_path.lower()
    if '%2e' in lowered or '%2f' in lowered or '%5c' in lowered or '%00' in lowered or '%3f' in lowered or '%23' in lowered:
        raise ValueError('path_traversal_rejected')
    decoded = unquote(raw_path)
    if (
        not raw_path.startswith('/')
        or '//' in raw_path
        or '//' in decoded
        or '..' in raw_path.split('/')
        or '..' in decoded.split('/')
        or '\\' in decoded
        or '?' in decoded
        or '#' in decoded
        or _CONTROL_RE.search(decoded)
    ):
        raise ValueError('path_traversal_rejected')
    return raw_path


def _sanitize_params(params: Mapping[str, Any] | None) -> dict[str, str]:
    if params is None:
        return {}
    if not isinstance(params, Mapping):
        raise ValueError('invalid_query_params')
    clean: dict[str, str] = {}
    for key, value in params.items():
        if not isinstance(key, str) or not _PARAM_KEY_RE.fullmatch(key):
            raise ValueError('query_injection_rejected')
        if value is None:
            continue
        if isinstance(value, bool):
            val_str = 'true' if value else 'false'
        elif isinstance(value, (str, int, Decimal)):
            val_str = str(value)
        else:
            raise ValueError('query_injection_rejected')
        if _CONTROL_RE.search(val_str) or '#' in val_str or len(val_str) > 500:
            raise ValueError('query_injection_rejected')
        clean[key] = val_str
    return clean


def validate_readonly_request(
    platform: str,
    method: str,
    url_or_path: str,
    *,
    host: str | None = None,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Fail-closed validation of platform host, HTTPS scheme, path, query, and HTTP method."""
    plat = _require_platform(platform)
    adapter = ADAPTERS[plat]
    if not isinstance(method, str):
        raise ValueError('method_not_allowed')
    verb = method.strip().upper()
    if verb not in ('GET', 'POST'):
        raise ValueError('method_not_allowed')
    if not isinstance(url_or_path, str) or not url_or_path.strip():
        raise ValueError('endpoint_not_allowed')
    if host is not None:
        if type(host) is not str or not host.strip():
            raise ValueError('host_not_allowed')
    if _CONTROL_RE.search(url_or_path) or '\\' in url_or_path:
        raise ValueError('path_traversal_rejected')
    if '#' in url_or_path:
        raise ValueError('query_injection_rejected')

    parsed_query_params: dict[str, str] = {}
    if '://' in url_or_path or (not url_or_path.startswith('/') and ':' in url_or_path.split('/', 1)[0]):
        parsed = urlsplit(url_or_path)
        if parsed.scheme.lower() != 'https':
            raise ValueError('https_required')
        if parsed.username is not None or parsed.password is not None:
            raise ValueError('credentials_in_url_rejected')
        if parsed.fragment:
            raise ValueError('query_injection_rejected')
        try:
            port = parsed.port
        except ValueError:
            raise ValueError('port_not_allowed') from None
        if port not in (None, 443):
            raise ValueError('port_not_allowed')
        resolved_host = (parsed.hostname or '').strip().lower()
        if host is not None and host.strip().lower() != resolved_host:
            raise ValueError('host_not_allowed')
        path = _validate_path_safety(parsed.path)
        if parsed.query:
            if _CONTROL_RE.search(parsed.query) or '#' in parsed.query:
                raise ValueError('query_injection_rejected')
            for qk, qv in parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=False):
                parsed_query_params[qk] = qv
    else:
        path = _validate_path_safety(url_or_path)
        resolved_host = host.strip().lower() if host is not None else adapter['hosts'][0]

    if resolved_host not in adapter['hosts']:
        raise ValueError('host_not_allowed')

    merged_params = _sanitize_params(parsed_query_params)
    merged_params.update(_sanitize_params(params))

    matched_endpoints = [ep for ep in adapter['endpoints'] if ep['regex'].fullmatch(path)]
    if not matched_endpoints:
        raise ValueError('endpoint_not_allowed')
    if not any(ep['method'] == verb for ep in matched_endpoints):
        raise ValueError('method_not_allowed')

    return {
        'platform': plat,
        'method': verb,
        'host': resolved_host,
        'path': path,
        'url': f'https://{resolved_host}{path}',
        'params': merged_params,
        'read_only': True,
        'external_execution_allowed': False,
    }


_PLATFORM_AUTH_HEADERS: dict[str, tuple[str, str | None]] = {
    'amazon': ('x-amz-access-token', None),
    'mercado': ('Authorization', 'Bearer'),
    'tiktok': ('x-tts-access-token', None),
}


def prepare_authorized_readonly_request(
    platform: str,
    method: str,
    url_or_path: str,
    *,
    token_provider: Callable[[], Mapping[str, Any] | str],
    host: str | None = None,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a read-only marketplace request and attach a fresh OAuth header via `token_provider`.

    Validates host/method/path allowlists BEFORE invoking `token_provider` so invalid or write
    requests never trigger token refreshes. Intended for internal runtime HTTP callers only.
    """
    req = validate_readonly_request(platform, method, url_or_path, host=host, params=params)
    if not callable(token_provider):
        raise ValueError('oauth_token_provider_required')

    grant = token_provider()
    conn_id = None
    expires_at = None
    if isinstance(grant, Mapping):
        grant_plat = grant.get('platform')
        if grant_plat is not None and str(grant_plat).strip().lower() != req['platform']:
            raise ValueError('oauth_platform_mismatch')
        access_token = grant.get('access_token')
        conn_id = grant.get('connection_id')
        expires_at = grant.get('expires_at')
    elif isinstance(grant, str):
        access_token = grant
    else:
        raise ValueError('oauth_invalid_token_grant')

    if (
        not isinstance(access_token, str)
        or not access_token.strip()
        or len(access_token) > 4000
        or _CONTROL_RE.search(access_token)
    ):
        raise ValueError('oauth_invalid_token_grant')

    header_name, scheme = _PLATFORM_AUTH_HEADERS[req['platform']]
    header_val = f'{scheme} {access_token.strip()}' if scheme else access_token.strip()
    return {
        **req,
        'headers': {header_name: header_val},
        'auth_attached': True,
        'connection_id': conn_id,
        'token_expires_at': expires_at,
    }


def sign_tiktok_request(
    app_secret: str,
    path: str,
    params: Mapping[str, Any] | None,
    timestamp: int | str,
    body: str | bytes | Mapping[str, Any] = '',
) -> str:
    """Deterministic TikTok Shop Open API v202309 HMAC-SHA256 request signer.

    Follows the official TikTok Shop v202309 canonical signing procedure:
    1. Exclude ``sign`` and ``access_token`` from query parameters and bind ``timestamp``.
    2. Sort remaining parameter keys lexicographically and concatenate ``key + value``.
    3. Prepend allowlisted read-only API ``path`` and append raw non-empty JSON ``body``.
    4. Wrap with ``app_secret`` on both sides and compute lowercase HMAC-SHA256 hex.
    """
    if not isinstance(app_secret, str) or not app_secret or _CONTROL_RE.search(app_secret):
        raise ValueError('invalid_tiktok_app_secret')
    clean_path = _validate_path_safety(path)
    if clean_path not in TIKTOK_READONLY_PATHS:
        raise ValueError('endpoint_not_allowed')
    if type(timestamp) is bool:
        raise ValueError('invalid_tiktok_timestamp')
    if isinstance(timestamp, int):
        ts_val = timestamp
    elif isinstance(timestamp, str) and re.fullmatch(r'[0-9]{9,13}', timestamp.strip()):
        ts_val = int(timestamp.strip())
    else:
        raise ValueError('invalid_tiktok_timestamp')
    if ts_val <= 0:
        raise ValueError('invalid_tiktok_timestamp')
    ts_str = str(ts_val)

    clean_params = _sanitize_params(params)
    if 'timestamp' in clean_params and clean_params['timestamp'] != ts_str:
        raise ValueError('tiktok_timestamp_mismatch')
    filtered = {k: v for k, v in clean_params.items() if k not in ('sign', 'access_token')}
    filtered['timestamp'] = ts_str

    if isinstance(body, bytes):
        try:
            body_str = body.decode('utf-8')
        except UnicodeDecodeError:
            raise ValueError('invalid_tiktok_body') from None
    elif isinstance(body, Mapping):
        try:
            body_str = canonical(dict(body))
        except (TypeError, ValueError):
            raise ValueError('invalid_tiktok_body') from None
    elif isinstance(body, str):
        body_str = body
    else:
        raise ValueError('invalid_tiktok_body')

    sorted_kv = ''.join(f'{k}{filtered[k]}' for k in sorted(filtered))
    sign_input = f'{app_secret}{clean_path}{sorted_kv}{body_str}{app_secret}'
    return hmac.new(app_secret.encode('utf-8'), sign_input.encode('utf-8'), hashlib.sha256).hexdigest()


def _amazon_fulfillment(raw: Mapping[str, Any]) -> str:
    channel = _clean_text(raw.get('FulfillmentChannel') or raw.get('fulfillment_mode'), max_len=40).upper()
    if channel == 'AFN':
        return 'FBA'
    if channel == 'MFN':
        return 'FBM'
    return channel or 'UNKNOWN'


def _tiktok_fulfillment(raw: Mapping[str, Any]) -> str:
    ft = _clean_text(raw.get('fulfillment_type') or raw.get('fulfillment_mode'), max_len=60).upper()
    if ft in ('FULFILLMENT_BY_TIKTOK', 'FBT'):
        return 'FBT'
    if ft in ('FULFILLMENT_BY_SELLER', 'SELLER', 'FBS'):
        return 'SELLER'
    return ft or 'UNKNOWN'


def _mercado_fulfillment(raw: Mapping[str, Any]) -> str:
    shipping = raw.get('shipping') if isinstance(raw.get('shipping'), Mapping) else {}
    lt = _clean_text(shipping.get('logistic_type') or raw.get('fulfillment_mode'), max_len=60).lower()
    mapping = {
        'fulfillment': 'FULL',
        'full': 'FULL',
        'cross_docking': 'CROSS_DOCKING',
        'xd_drop_off': 'DROP_OFF',
        'drop_off': 'DROP_OFF',
        'self_service': 'FLEX',
        'cbt': 'CBT',
    }
    return mapping.get(lt, lt.upper() if lt else 'UNKNOWN')


def normalize_order(platform: str, market: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    """Project raw Amazon/TikTok/Mercado Libre order into canonical PII-stripped form."""
    plat = _require_platform(platform)
    mkt = _require_market(plat, market)
    if not isinstance(raw, Mapping):
        raise ValueError('invalid_order_payload')
    source_sha = _safe_source_sha(raw)

    items: list[dict[str, Any]] = []
    currency: str | None = None
    gross_amount: str | None = None
    payout_amount: str | None = None
    commission_amount: str | None = None
    tax_withheld: str | None = None
    created_at: str | None = None
    fulfillment_mode = 'UNKNOWN'

    if plat == 'amazon':
        order_id = _clean_text(raw.get('AmazonOrderId') or raw.get('order_id'), max_len=MAX_ID_LEN)
        status = _clean_text(raw.get('OrderStatus') or raw.get('status'), max_len=64)
        if not order_id or not status:
            raise ValueError('missing_order_identity')
        created_at = _iso_time(raw.get('PurchaseDate') or raw.get('created_at'))
        total = raw.get('OrderTotal') if isinstance(raw.get('OrderTotal'), Mapping) else {}
        currency = _currency_code(total.get('CurrencyCode') or raw.get('currency'))
        gross_amount = _decimal_str(total.get('Amount') if 'Amount' in total else raw.get('gross_amount'))
        fin = raw.get('FinancialSummary') if isinstance(raw.get('FinancialSummary'), Mapping) else {}
        payout_amount = _decimal_str(fin.get('PayoutAmount') if 'PayoutAmount' in fin else raw.get('payout_amount'))
        commission_amount = _decimal_str(fin.get('CommissionAmount') if 'CommissionAmount' in fin else raw.get('commission_amount'))
        tax_withheld = _decimal_str(
            fin.get('TaxWithheld')
            if 'TaxWithheld' in fin
            else raw.get('MarketplaceFacilitatorTax') if 'MarketplaceFacilitatorTax' in raw else raw.get('tax_withheld')
        )
        fulfillment_mode = _amazon_fulfillment(raw)
        raw_items = raw.get('OrderItems') if isinstance(raw.get('OrderItems'), list) else raw.get('items')
        for entry in raw_items or []:
            if not isinstance(entry, Mapping):
                continue
            sku = _clean_text(entry.get('SellerSKU') or entry.get('ASIN') or entry.get('sku'), max_len=MAX_ID_LEN)
            qty = _opt_int(entry.get('QuantityOrdered') if 'QuantityOrdered' in entry else entry.get('quantity'))
            if not sku or qty is None:
                continue
            unit_obj = entry.get('UnitPrice') if isinstance(entry.get('UnitPrice'), Mapping) else {}
            item_price_obj = entry.get('ItemPrice') if isinstance(entry.get('ItemPrice'), Mapping) else {}
            unit_price = _decimal_str(unit_obj.get('Amount') if 'Amount' in unit_obj else entry.get('unit_price'))
            if unit_price is None and 'Amount' in item_price_obj:
                line_amt = _decimal_str(item_price_obj.get('Amount'))
                if line_amt is not None and qty == 1:
                    unit_price = line_amt
                elif line_amt is not None and qty > 1:
                    unit_price = format((Decimal(line_amt) / Decimal(qty)).quantize(Decimal('0.0001')).normalize(), 'f')
            if currency is None:
                currency = _currency_code(item_price_obj.get('CurrencyCode') or unit_obj.get('CurrencyCode'))
            items.append({'sku': sku, 'quantity': qty, 'unit_price': unit_price})

    elif plat == 'tiktok':
        order_id = _clean_text(raw.get('id') or raw.get('order_id'), max_len=MAX_ID_LEN)
        status = _clean_text(raw.get('status') or raw.get('order_status'), max_len=64)
        if not order_id or not status:
            raise ValueError('missing_order_identity')
        created_at = _iso_time(raw.get('create_time') or raw.get('created_at'))
        pay = raw.get('payment') if isinstance(raw.get('payment'), Mapping) else {}
        currency = _currency_code(pay.get('currency') or raw.get('currency'))
        gross_amount = _decimal_str(
            pay.get('total_amount') if pay.get('total_amount') is not None else pay.get('sub_total')
        )
        payout_amount = _decimal_str(pay.get('seller_payout') if 'seller_payout' in pay else raw.get('payout_amount'))
        commission_amount = _decimal_str(
            pay.get('platform_commission') if 'platform_commission' in pay else raw.get('commission_amount')
        )
        tax_withheld = _decimal_str(pay.get('tax') if 'tax' in pay else raw.get('tax_withheld'))
        fulfillment_mode = _tiktok_fulfillment(raw)
        raw_items = raw.get('line_items') if isinstance(raw.get('line_items'), list) else raw.get('item_list')
        for entry in raw_items or []:
            if not isinstance(entry, Mapping):
                continue
            sku = _clean_text(
                entry.get('seller_sku') or entry.get('sku_id') or entry.get('product_id') or entry.get('sku'),
                max_len=MAX_ID_LEN,
            )
            qty = _opt_int(entry.get('quantity') if 'quantity' in entry else 1)
            if not sku or qty is None:
                continue
            unit_price = _decimal_str(
                entry.get('sale_price') if entry.get('sale_price') is not None else entry.get('original_price')
            )
            if currency is None:
                currency = _currency_code(entry.get('currency'))
            items.append({'sku': sku, 'quantity': qty, 'unit_price': unit_price})

    else:  # mercado
        order_id = _clean_text(raw.get('id') or raw.get('order_id'), max_len=MAX_ID_LEN)
        status = _clean_text(raw.get('status'), max_len=64)
        if not order_id or not status:
            raise ValueError('missing_order_identity')
        created_at = _iso_time(raw.get('date_created') or raw.get('created_at'))
        currency = _currency_code(raw.get('currency_id') or raw.get('currency'))
        gross_amount = _decimal_str(raw.get('total_amount') if 'total_amount' in raw else raw.get('gross_amount'))
        taxes = raw.get('taxes') if isinstance(raw.get('taxes'), Mapping) else {}
        tax_withheld = _decimal_str(taxes.get('amount') if 'amount' in taxes else raw.get('tax_withheld'))

        payout_amount = _decimal_str(raw.get('net_received_amount') if 'net_received_amount' in raw else raw.get('payout_amount'))
        if payout_amount is None and isinstance(raw.get('payments'), list):
            payout_parts: list[Decimal] = []
            for pmt in raw['payments']:
                if not isinstance(pmt, Mapping):
                    continue
                pmt_status = pmt.get('status')
                if pmt_status is not None and str(pmt_status).strip():
                    if str(pmt_status).strip().lower() not in ('approved', 'accredited'):
                        continue
                td = pmt.get('transaction_details') if isinstance(pmt.get('transaction_details'), Mapping) else {}
                val = _decimal_str(td.get('net_received_amount'))
                if val is not None:
                    payout_parts.append(Decimal(val))
            if payout_parts:
                payout_amount = format(sum(payout_parts, Decimal('0')), 'f')

        fulfillment_mode = _mercado_fulfillment(raw)
        raw_items = raw.get('order_items') if isinstance(raw.get('order_items'), list) else raw.get('items')
        fee_parts: list[Decimal] = []
        all_have_fee = bool(raw_items)
        for entry in raw_items or []:
            if not isinstance(entry, Mapping):
                all_have_fee = False
                continue
            item_meta = entry.get('item') if isinstance(entry.get('item'), Mapping) else {}
            sku = _clean_text(
                item_meta.get('seller_sku')
                or item_meta.get('seller_custom_field')
                or item_meta.get('id')
                or entry.get('sku'),
                max_len=MAX_ID_LEN,
            )
            qty = _opt_int(entry.get('quantity'))
            if not sku or qty is None:
                all_have_fee = False
                continue
            unit_price = _decimal_str(entry.get('unit_price'))
            fee_val = _decimal_str(entry.get('sale_fee'))
            if fee_val is not None:
                fee_parts.append(Decimal(fee_val) * Decimal(qty))
            else:
                all_have_fee = False
            if currency is None:
                currency = _currency_code(entry.get('currency_id'))
            items.append({'sku': sku, 'quantity': qty, 'unit_price': unit_price})

        explicit_comm = _decimal_str(raw.get('marketplace_fee') if 'marketplace_fee' in raw else raw.get('commission_amount'))
        if explicit_comm is not None:
            commission_amount = explicit_comm
        elif all_have_fee and fee_parts:
            commission_amount = format(sum(fee_parts, Decimal('0')), 'f')

    return {
        'schema': ORDER_SCHEMA,
        'platform': plat,
        'market': mkt,
        'order_id': order_id,
        'status': status,
        'created_at': created_at,
        'currency': currency,
        'gross_amount': gross_amount,
        'payout_amount': payout_amount,
        'commission_amount': commission_amount,
        'tax_withheld': tax_withheld,
        'items': items,
        'fulfillment_mode': fulfillment_mode,
        'source_sha256': source_sha,
        'pii_stripped': True,
        'external_execution_allowed': False,
    }


def normalize_inventory(platform: str, market: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize Amazon/TikTok/Mercado Libre inventory item without fabricating unknown stock."""
    plat = _require_platform(platform)
    mkt = _require_market(plat, market)
    if not isinstance(raw, Mapping):
        raise ValueError('invalid_inventory_payload')
    source_sha = _safe_source_sha(raw)

    sku = ''
    item_id = ''
    fulfillable: int | None = None
    reserved: int | None = None
    inbound: int | None = None
    fulfillment_mode = 'UNKNOWN'

    if plat == 'amazon':
        sku = _clean_text(raw.get('sellerSku') or raw.get('sku'), max_len=MAX_ID_LEN)
        item_id = _clean_text(raw.get('asin') or raw.get('fnSku') or raw.get('item_id'), max_len=MAX_ID_LEN)
        details = raw.get('inventoryDetails') if isinstance(raw.get('inventoryDetails'), Mapping) else {}
        fulfillable = _opt_int(details.get('fulfillableQuantity') if 'fulfillableQuantity' in details else raw.get('fulfillable'))
        res_raw = details.get('reservedQuantity')
        if isinstance(res_raw, Mapping):
            reserved = _opt_int(res_raw.get('totalReservedQuantity'))
        else:
            reserved = _opt_int(res_raw if res_raw is not None else raw.get('reserved'))
        inbound_vals = [
            _opt_int(details.get(k))
            for k in ('inboundWorkingQuantity', 'inboundShippedQuantity', 'inboundReceivingQuantity')
        ]
        present_inbound = [v for v in inbound_vals if v is not None]
        inbound = sum(present_inbound) if present_inbound else _opt_int(raw.get('inbound'))
        fulfillment_mode = _clean_text(raw.get('fulfillment_mode'), max_len=40).upper() or 'FBA'

    elif plat == 'tiktok':
        sku = _clean_text(raw.get('seller_sku') or raw.get('sku_id') or raw.get('sku'), max_len=MAX_ID_LEN)
        item_id = _clean_text(raw.get('product_id') or raw.get('id') or raw.get('item_id'), max_len=MAX_ID_LEN)
        inv_rows = raw.get('inventory') if isinstance(raw.get('inventory'), list) else raw.get('stock_infos')
        if isinstance(inv_rows, list) and inv_rows:
            qty_vals = [
                _opt_int(r.get('quantity') if 'quantity' in r else r.get('available_stock'))
                for r in inv_rows
                if isinstance(r, Mapping)
            ]
            valid_qty = [v for v in qty_vals if v is not None]
            fulfillable = sum(valid_qty) if valid_qty else None
        else:
            fulfillable = _opt_int(raw.get('available_stock') if 'available_stock' in raw else raw.get('fulfillable'))
        reserved = _opt_int(raw.get('reserved_stock') if 'reserved_stock' in raw else raw.get('reserved'))
        inbound = _opt_int(raw.get('inbound_stock') if 'inbound_stock' in raw else raw.get('inbound'))
        fulfillment_mode = _tiktok_fulfillment(raw)

    else:  # mercado
        item_id = _clean_text(raw.get('id') or raw.get('item_id'), max_len=MAX_ID_LEN)
        sku = _clean_text(raw.get('seller_sku') or raw.get('seller_custom_field') or item_id or raw.get('sku'), max_len=MAX_ID_LEN)
        fulfillable = _opt_int(raw.get('available_quantity') if 'available_quantity' in raw else raw.get('fulfillable'))
        reserved = _opt_int(raw.get('reserved_quantity') if 'reserved_quantity' in raw else raw.get('reserved'))
        inbound = _opt_int(raw.get('inbound_quantity') if 'inbound_quantity' in raw else raw.get('inbound'))
        fulfillment_mode = _mercado_fulfillment(raw)

    if not sku and not item_id:
        raise ValueError('missing_inventory_identity')

    return {
        'schema': INVENTORY_SCHEMA,
        'platform': plat,
        'market': mkt,
        'sku': sku or item_id,
        'item_id': item_id or sku,
        'fulfillable': fulfillable,
        'reserved': reserved,
        'inbound': inbound,
        'fulfillment_mode': fulfillment_mode,
        'source_sha256': source_sha,
        'external_execution_allowed': False,
    }


def normalize_seller_health(platform: str, market: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize reputation / SLA health metrics across Mercado Libre, TikTok, and Amazon."""
    plat = _require_platform(platform)
    mkt = _require_market(plat, market)
    if not isinstance(raw, Mapping):
        raise ValueError('invalid_seller_health_payload')
    source_sha = _safe_source_sha(raw)

    warnings: list[str] = []
    health_band = 'unknown'
    metrics: dict[str, Any] = {}

    if plat == 'mercado':
        rep = raw.get('seller_reputation') if isinstance(raw.get('seller_reputation'), Mapping) else raw
        level_id = _clean_text(rep.get('level_id'), max_len=32) or None
        power_status = _clean_text(rep.get('power_seller_status'), max_len=32) or None
        m = rep.get('metrics') if isinstance(rep.get('metrics'), Mapping) else {}
        claims = m.get('claims') if isinstance(m.get('claims'), Mapping) else {}
        delayed = m.get('delayed_handling_time') if isinstance(m.get('delayed_handling_time'), Mapping) else {}
        cancellations = m.get('cancellations') if isinstance(m.get('cancellations'), Mapping) else {}
        claims_rate = _decimal_str(claims.get('rate'))
        delayed_rate = _decimal_str(delayed.get('rate'))
        cancel_rate = _decimal_str(cancellations.get('rate'))

        metrics = {
            'level_id': level_id,
            'power_seller_status': power_status,
            'claims_rate': claims_rate,
            'delayed_handling_rate': delayed_rate,
            'cancellations_rate': cancel_rate,
        }
        if level_id in ('5_green', '4_light_green'):
            health_band = 'healthy'
        elif level_id == '3_yellow':
            health_band = 'warning'
            warnings.append('mercado_reputation_yellow')
        elif level_id in ('2_orange', '1_red'):
            health_band = 'critical'
            warnings.append('mercado_reputation_below_green')
        if claims_rate is not None and Decimal(claims_rate) > Decimal('0.02'):
            warnings.append('mercado_claims_rate_elevated')
            if health_band == 'healthy':
                health_band = 'warning'

    elif plat == 'tiktok':
        sps = _decimal_str(raw.get('shop_performance_score') if 'shop_performance_score' in raw else raw.get('sps'))
        ldr = _decimal_str(raw.get('late_dispatch_rate'))
        vtr = _decimal_str(raw.get('valid_tracking_rate') if 'valid_tracking_rate' in raw else raw.get('vtr'))
        cancel = _decimal_str(raw.get('seller_fault_cancellation_rate') if 'seller_fault_cancellation_rate' in raw else raw.get('cancellation_rate'))
        metrics = {
            'shop_performance_score': sps,
            'late_dispatch_rate': ldr,
            'valid_tracking_rate': vtr,
            'cancellation_rate': cancel,
        }
        any_present = any(v is not None for v in metrics.values())
        if any_present:
            health_band = 'healthy'
            if sps is not None and Decimal(sps) < Decimal('2.5'):
                health_band = 'critical'
                warnings.append('tiktok_sps_critical')
            elif sps is not None and Decimal(sps) < Decimal('4.0'):
                health_band = 'warning'
                warnings.append('tiktok_sps_below_target')
            if ldr is not None and Decimal(ldr) > Decimal('0.04'):
                health_band = 'critical'
                warnings.append('tiktok_late_dispatch_breach')
            if vtr is not None and Decimal(vtr) < Decimal('0.95'):
                health_band = 'critical' if health_band != 'critical' else health_band
                warnings.append('tiktok_vtr_below_95pct')

    else:  # amazon
        ahr = _decimal_str(raw.get('account_health_rating') if 'account_health_rating' in raw else raw.get('ahr'))
        odr = _decimal_str(raw.get('order_defect_rate') if 'order_defect_rate' in raw else raw.get('odr'))
        lsr = _decimal_str(raw.get('late_shipment_rate') if 'late_shipment_rate' in raw else raw.get('lsr'))
        vtr = _decimal_str(raw.get('valid_tracking_rate') if 'valid_tracking_rate' in raw else raw.get('vtr'))
        pfcr = _decimal_str(raw.get('pre_fulfillment_cancel_rate'))
        metrics = {
            'account_health_rating': ahr,
            'order_defect_rate': odr,
            'late_shipment_rate': lsr,
            'valid_tracking_rate': vtr,
            'pre_fulfillment_cancel_rate': pfcr,
        }
        any_present = any(v is not None for v in metrics.values())
        if any_present:
            health_band = 'healthy'
            if odr is not None and Decimal(odr) >= Decimal('0.01'):
                health_band = 'critical'
                warnings.append('amazon_odr_breach')
            if lsr is not None and Decimal(lsr) >= Decimal('0.04'):
                health_band = 'critical'
                warnings.append('amazon_lsr_breach')
            if vtr is not None and Decimal(vtr) < Decimal('0.95'):
                health_band = 'warning' if health_band == 'healthy' else health_band
                warnings.append('amazon_vtr_below_95pct')
            if ahr is not None and Decimal(ahr) < Decimal('100'):
                health_band = 'critical'
                warnings.append('amazon_ahr_critical')
            elif ahr is not None and Decimal(ahr) < Decimal('200'):
                if health_band == 'healthy':
                    health_band = 'warning'
                warnings.append('amazon_ahr_at_risk')

    return {
        'schema': HEALTH_SCHEMA,
        'platform': plat,
        'market': mkt,
        'health_band': health_band,
        'metrics': metrics,
        'warnings': warnings,
        'source_sha256': source_sha,
        'pii_stripped': True,
        'external_execution_allowed': False,
    }


def _classify_amazon_category(tx_type: str, amount_type: str, amount_desc: str) -> str:
    combined = f'{tx_type} {amount_type} {amount_desc}'.lower()
    if 'refund' in tx_type.lower() or 'refund' in amount_desc.lower():
        if 'commission' in combined or 'referral' in combined:
            return 'commission'
        return 'refund'
    if 'return' in combined:
        return 'return'
    if 'promotion' in combined or 'discount' in combined or 'coupon' in combined:
        return 'discount'
    if 'advertising' in combined or 'sponsored' in combined or 'cpc' in combined:
        return 'advertising'
    if 'commission' in combined or 'referral' in combined:
        return 'commission'
    if any(tok in combined for tok in ('fba', 'fulfillment', 'shipping', 'storage', 'pick', 'pack', 'weighthandling', 'transportation')):
        return 'fulfillment'
    if 'payout' in combined or 'transfer' in combined:
        return 'payout'
    if 'principal' in combined or ('itemprice' in combined and 'tax' not in combined):
        return 'sale'
    return 'adjustment'


def _norm_header(name: str) -> str:
    return re.sub(r'[^a-z0-9]+', '_', str(name or '').strip().lower()).strip('_')


def _read_tabular(text: str, delimiter: str) -> list[dict[str, str]]:
    if '\x00' in text:
        raise ValueError('export_invalid_csv')
    try:
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        rows_iter = iter(reader)
        header: list[str] | None = None
        for row in rows_iter:
            if any(cell.strip() for cell in row):
                header = [_norm_header(cell.lstrip('\ufeff')) for cell in row]
                break
        if not header:
            return []
        out: list[dict[str, str]] = []
        for row in rows_iter:
            if not any(cell.strip() for cell in row):
                continue
            if len(out) >= MAX_EXPORT_ROWS:
                raise ValueError('export_too_many_rows')
            record: dict[str, str] = {}
            for idx, col in enumerate(header):
                if col and col not in record:
                    record[col] = row[idx] if idx < len(row) else ''
            out.append(record)
        return out
    except csv.Error:
        raise ValueError('export_invalid_csv') from None


def _reject_json_constant(_value: str):
    raise ValueError('export_invalid_json')


def _read_json_records(text: str) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(text, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError):
        raise ValueError('export_invalid_json') from None
    if isinstance(parsed, list):
        raw_rows = parsed
    elif isinstance(parsed, dict):
        for key in ('statements', 'records', 'rows', 'items', 'results', 'details', 'data'):
            if isinstance(parsed.get(key), list):
                raw_rows = parsed[key]
                break
        else:
            raise ValueError('export_invalid_json_shape')
    else:
        raise ValueError('export_invalid_json_shape')
    if len(raw_rows) > MAX_EXPORT_ROWS:
        raise ValueError('export_too_many_rows')
    normalized_rows: list[dict[str, Any]] = []
    for item in raw_rows:
        if not isinstance(item, Mapping):
            continue
        normalized_rows.append({_norm_header(k): v for k, v in item.items()})
    return normalized_rows


def _detect_format(text: str, fmt: str) -> str:
    chosen = str(fmt or 'auto').strip().lower()
    if chosen not in ('auto', 'tsv', 'csv', 'json'):
        raise ValueError('export_unsupported_format')
    if chosen != 'auto':
        return chosen
    stripped = text.lstrip('\ufeff \t\r\n')
    if stripped.startswith('{') or stripped.startswith('['):
        return 'json'
    first_line = next((line for line in stripped.splitlines() if line.strip()), '')
    return 'tsv' if first_line.count('\t') >= first_line.count(',') and '\t' in first_line else 'csv'


def parse_settlement_export(
    platform: str,
    market: str,
    content: str | bytes,
    fmt: str = 'auto',
) -> dict[str, Any]:
    """Parse Amazon/TikTok/Mercado Libre offline settlement exports safely.

    Produces ``settlement_reconciliation.py``-compatible ``settlement_lines`` and
    exact ``Decimal`` totals grouped by ``(currency, category)``.
    """
    plat = _require_platform(platform)
    mkt = _require_market(plat, market)
    if isinstance(content, bytes):
        if len(content) > MAX_EXPORT_BYTES:
            raise ValueError('export_payload_too_large')
        try:
            text = content.decode('utf-8-sig')
        except UnicodeDecodeError:
            raise ValueError('export_invalid_utf8') from None
        raw_bytes = content
    elif isinstance(content, str):
        raw_bytes = content.encode('utf-8')
        if len(raw_bytes) > MAX_EXPORT_BYTES:
            raise ValueError('export_payload_too_large')
        text = content.lstrip('\ufeff')
    else:
        raise ValueError('export_content_invalid')

    if not text.strip():
        raise ValueError('export_content_empty')

    content_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    detected_fmt = _detect_format(text, fmt)

    if detected_fmt == 'json':
        rows = _read_json_records(text)
    elif detected_fmt == 'tsv':
        rows = _read_tabular(text, '\t')
    else:
        rows = _read_tabular(text, ',')

    settlement_lines: list[dict[str, Any]] = []
    skipped_rows = 0
    formula_sanitized = 0
    default_currency: str | None = None
    default_settlement_id = ''

    def clean_cell(val: Any, *, max_len: int = MAX_TEXT_LEN) -> str:
        nonlocal formula_sanitized
        cleaned, flagged = _sanitize_text_cell(val, max_len=max_len)
        if flagged:
            formula_sanitized += 1
        return cleaned

    def emit_line(
        *,
        row_index: int,
        component: str,
        order_id: str,
        sku: str,
        category: str,
        amount_str: str,
        currency: str,
        occurred_at: str,
        description: str,
        document_ref: str,
        settlement_ref: str,
    ) -> None:
        if category not in SETTLEMENT_CATEGORIES:
            category = 'adjustment'
        line_id = sku or order_id if order_id else ''
        entry_id = f'{plat}-{mkt.lower()}-{row_index}-{component}'
        line: dict[str, Any] = {
            'entry_id': entry_id[:MAX_ID_LEN],
            'order_id': order_id[:MAX_ID_LEN],
            'line_id': line_id[:MAX_ID_LEN],
            'sku': sku[:MAX_ID_LEN],
            'category': category,
            'occurred_at': occurred_at,
            'amount': amount_str,
            'currency': currency,
            'description': description[:MAX_TEXT_LEN],
            'document_ref': document_ref[:MAX_ID_LEN],
            'source': f'{plat}_settlement_export',
        }
        if settlement_ref and document_ref and category in SETTLEMENT_REF_CATEGORIES:
            line['settlement_ref'] = settlement_ref[:MAX_ID_LEN]
        settlement_lines.append(line)

    if plat == 'amazon':
        for idx, row in enumerate(rows, start=1):
            raw_curr = row.get('currency')
            raw_curr_text = str(raw_curr).strip() if raw_curr is not None else ''
            if raw_curr_text:
                row_curr = _currency_code(raw_curr_text)
                if row_curr is None:
                    skipped_rows += 1
                    continue
                default_currency = row_curr
                currency = row_curr
            else:
                currency = default_currency
            row_sid = clean_cell(row.get('settlement_id'), max_len=MAX_ID_LEN)
            if row_sid:
                default_settlement_id = row_sid
            amount_str = _strict_decimal_str(row.get('amount'))
            if amount_str is None or currency is None:
                skipped_rows += 1
                continue
            order_id = clean_cell(row.get('order_id'), max_len=MAX_ID_LEN)
            sku = clean_cell(row.get('sku'), max_len=MAX_ID_LEN)
            tx_type = clean_cell(row.get('transaction_type'), max_len=80)
            amt_type = clean_cell(row.get('amount_type'), max_len=80)
            amt_desc = clean_cell(row.get('amount_description'), max_len=200)
            occurred = _iso_time(
                row.get('posted_date_time') or row.get('posted_date') or row.get('settlement_end_date')
            ) or ''
            category = _classify_amazon_category(tx_type, amt_type, amt_desc)
            doc_ref = row_sid or default_settlement_id or f'amz-row-{idx}'
            desc = ' / '.join(part for part in (tx_type, amt_type, amt_desc) if part)
            emit_line(
                row_index=idx,
                component=category,
                order_id=order_id,
                sku=sku,
                category=category,
                amount_str=amount_str,
                currency=currency,
                occurred_at=occurred,
                description=desc,
                document_ref=doc_ref,
                settlement_ref=row_sid or default_settlement_id,
            )

    elif plat == 'tiktok':
        field_map = (
            ('gross_sales', ('gross_sales', 'order_amount', 'gross_amount', 'subtotal_after_seller_discounts'), 'sale'),
            ('settlement_amount', ('settlement_amount', 'net_settlement_amount', 'total_settlement_amount'), 'payout'),
            ('platform_commission', ('platform_commission', 'commission_fee', 'tiktok_shop_commission_fee'), 'commission'),
            ('affiliate_commission', ('affiliate_commission', 'creator_affiliate_commission', 'affiliate_fee'), 'advertising'),
            ('shipping_fee', ('shipping_fee', 'platform_shipping_fee', 'fbt_fulfillment_fee', 'fulfillment_fee'), 'fulfillment'),
            ('refund_amount', ('refund_amount', 'customer_refund', 'order_refund'), 'refund'),
            ('tax_withheld', ('tax_withheld', 'sales_tax', 'vat_withheld'), 'adjustment'),
        )
        for idx, row in enumerate(rows, start=1):
            currency = _currency_code(row.get('currency'))
            if currency is None:
                skipped_rows += 1
                continue
            order_id = clean_cell(
                row.get('order_adjustment_id') or row.get('order_id') or row.get('adjustment_id'),
                max_len=MAX_ID_LEN,
            )
            sku = clean_cell(row.get('sku') or row.get('seller_sku') or row.get('sku_id'), max_len=MAX_ID_LEN)
            stmt_id = clean_cell(row.get('statement_id') or row.get('settlement_id'), max_len=MAX_ID_LEN)
            occurred = _iso_time(
                row.get('order_settled_time')
                or row.get('settlement_time')
                or row.get('statement_time')
                or row.get('occurred_at')
                or row.get('order_created_time')
            ) or ''
            emitted_any = False
            for comp_name, aliases, category in field_map:
                raw_val = next((row[k] for k in aliases if k in row and row[k] is not None and str(row[k]).strip() != ''), None)
                amount_str = _strict_decimal_str(raw_val)
                if amount_str is None:
                    continue
                emit_line(
                    row_index=idx,
                    component=comp_name,
                    order_id=order_id,
                    sku=sku,
                    category=category,
                    amount_str=amount_str,
                    currency=currency,
                    occurred_at=occurred,
                    description=comp_name,
                    document_ref=stmt_id or order_id or f'tt-row-{idx}',
                    settlement_ref=stmt_id,
                )
                emitted_any = True
            if not emitted_any:
                skipped_rows += 1

    else:  # mercado
        field_map = (
            ('gross_amount', ('gross_amount', 'transaction_amount', 'total_amount'), 'sale'),
            ('net_received_amount', ('net_received_amount', 'net_amount', 'release_amount'), 'payout'),
            ('marketplace_fee', ('marketplace_fee', 'sale_fee', 'commission_amount'), 'commission'),
            ('shipping_cost', ('shipping_cost', 'mercado_envios_cost', 'fulfillment_cost'), 'fulfillment'),
            ('tax_withholding', ('tax_withholding', 'tax_withheld', 'withholding_amount', 'iva_isr_withholding'), 'adjustment'),
            ('refund_amount', ('refund_amount', 'chargeback_amount'), 'refund'),
        )
        for idx, row in enumerate(rows, start=1):
            currency = _currency_code(row.get('currency') or row.get('currency_id'))
            if currency is None:
                skipped_rows += 1
                continue
            order_id = clean_cell(row.get('order_id') or row.get('operation_id'), max_len=MAX_ID_LEN)
            sku = clean_cell(row.get('sku') or row.get('item_id') or row.get('seller_sku'), max_len=MAX_ID_LEN)
            period_ref = clean_cell(row.get('period_key') or row.get('settlement_id') or row.get('billing_period'), max_len=MAX_ID_LEN)
            occurred = _iso_time(
                row.get('release_date') or row.get('date_created') or row.get('occurred_at') or row.get('date')
            ) or ''
            emitted_any = False
            for comp_name, aliases, category in field_map:
                raw_val = next((row[k] for k in aliases if k in row and row[k] is not None and str(row[k]).strip() != ''), None)
                amount_str = _strict_decimal_str(raw_val)
                if amount_str is None:
                    continue
                emit_line(
                    row_index=idx,
                    component=comp_name,
                    order_id=order_id,
                    sku=sku,
                    category=category,
                    amount_str=amount_str,
                    currency=currency,
                    occurred_at=occurred,
                    description=comp_name,
                    document_ref=period_ref or order_id or f'ml-row-{idx}',
                    settlement_ref=period_ref,
                )
                emitted_any = True
            if not emitted_any:
                skipped_rows += 1

    grouped_sum: dict[tuple[str, str], Decimal] = {}
    grouped_count: dict[tuple[str, str], int] = {}
    for line in settlement_lines:
        key = (line['currency'], line['category'])
        grouped_sum[key] = grouped_sum.get(key, Decimal('0')) + Decimal(line['amount'])
        grouped_count[key] = grouped_count.get(key, 0) + 1

    totals_list = []
    totals_nested: dict[str, dict[str, str]] = {}
    for currency, category in sorted(grouped_sum):
        amt_fmt = format(grouped_sum[(currency, category)], 'f')
        totals_list.append({
            'currency': currency,
            'category': category,
            'amount': amt_fmt,
            'line_count': grouped_count[(currency, category)],
        })
        totals_nested.setdefault(currency, {})[category] = amt_fmt

    return {
        'schema': EXPORT_SCHEMA,
        'platform': plat,
        'market': mkt,
        'format': detected_fmt,
        'row_count': len(rows),
        'skipped_rows': skipped_rows,
        'line_count': len(settlement_lines),
        'settlement_lines': settlement_lines,
        'totals_by_currency_category': totals_list,
        'totals': totals_nested,
        'currencies': sorted(totals_nested.keys()),
        'formula_cells_sanitized': formula_sanitized,
        'content_sha256': content_sha256,
        'read_only': True,
        'persisted': False,
        'external_execution_allowed': False,
    }


def adapters_status(platform: str = 'all') -> dict[str, Any]:
    """Read-only adapter catalog listing regions, allowlisted endpoints, and auth fields (no secrets)."""
    if type(platform) is not str:
        raise ValueError('unsupported_marketplace_platform')
    choice = platform.strip().lower()
    if choice != 'all' and choice not in ADAPTERS:
        raise ValueError('unsupported_marketplace_platform')
    selected = list(ADAPTERS.keys()) if choice == 'all' else [choice]
    items = []
    for key in selected:
        spec = ADAPTERS[key]
        items.append({
            'id': spec['id'],
            'label': spec['label'],
            'regions': list(spec['regions']),
            'markets': list(spec['markets']),
            'hosts': list(spec['hosts']),
            'region_hosts': dict(spec['region_hosts']),
            'auth_requirements': list(spec['auth_requirements']),
            'export_formats': list(spec['export_formats']),
            'readonly_endpoints': [
                {'method': ep['method'], 'path': ep['path']}
                for ep in spec['endpoints']
            ],
            'writes_enabled': False,
        })
    return {
        'schema': SCHEMA,
        'platform_filter': choice,
        'adapters': items,
        'adapter_count': len(items),
        'read_only': True,
        'external_execution_allowed': False,
    }


def invoke(name: str, args: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Wave 2 MCP/service tool dispatcher for read-only marketplace adapters."""
    payload = {} if args is None else args
    if type(payload) is not dict:
        raise ValueError('invalid_arguments')

    if name == 'commerce_marketplace_adapters_status':
        if set(payload) - {'platform'}:
            raise ValueError('invalid_arguments')
        return adapters_status(payload.get('platform', 'all'))

    if name == 'commerce_marketplace_export_preview':
        allowed = {'platform', 'market', 'content', 'format', 'max_preview_lines'}
        if not {'platform', 'market', 'content'}.issubset(payload) or set(payload) - allowed:
            raise ValueError('invalid_arguments')
        if type(payload['content']) is not str:
            raise ValueError('export_content_invalid')
        fmt_val = payload.get('format', 'auto')
        if type(fmt_val) is not str:
            raise ValueError('export_unsupported_format')
        max_preview = payload.get('max_preview_lines', 200)
        if type(max_preview) is not int or not (1 <= max_preview <= 500):
            raise ValueError('invalid_max_preview_lines')
        parsed = parse_settlement_export(
            payload['platform'],
            payload['market'],
            payload['content'],
            fmt=fmt_val,
        )
        truncated = len(parsed['settlement_lines']) > max_preview
        return {
            **parsed,
            'settlement_lines': parsed['settlement_lines'][:max_preview],
            'preview_truncated': truncated,
        }

    if name == 'commerce_marketplace_order_normalize':
        if set(payload) != {'platform', 'market', 'raw'}:
            raise ValueError('invalid_arguments')
        return normalize_order(payload['platform'], payload['market'], payload['raw'])

    raise ValueError('unknown_marketplace_adapter_tool')
