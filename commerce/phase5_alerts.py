"""Phase 5 expiry & credential alert pipeline into ops_alerts and optional Feishu cards.

Bridges two read-only Phase 5 domain sources into the shared local ``ops_alerts`` /
``ops_events`` / ``ops_audit`` pipeline and optional interactive Feishu ``ack_alert``
cards via ``commerce/feishu_longconn.py``:
- ``ComplianceVault.expiring(within_days=30, include_expired=True)`` (already expired
  and expiring-within-window SKU x Market certificates).
- ``PlatformOAuthVault.status(include_audit=False)`` (connections in ``revoked``,
  ``refresh_failed``, ``expired``, or ``expiring_soon``).

Design invariants:
- Stable, collision-free dedupe key per ``(source, sku x market x cert_type | connection_id,
  status, expiry_date)`` so repeated scans never create duplicate alerts or duplicate
  Feishu pushes.
- Auto-resolves previously open Phase 5 alerts in ``ops_alerts`` (and logs
  ``auto_resolved`` in ``ops_audit``) when a certificate is renewed/revoked or an OAuth
  connection is reauthorized/refreshed back to ``valid``.
- Never inserts into ``ops_latest`` (which ``OperationsAlerts.list()`` reserves for
  ``order`` / ``stock`` observations), while writing fully compatible ``ops_alerts``,
  ``ops_events``, and ``ops_audit`` rows under scope ``manual_import`` so
  ``OperationsAlerts.list(demo=False)``, ``OperationsAlerts.acknowledge()``,
  ``service._feishu_ack_alert()``, and ``north_star_kpis`` consume them seamlessly.
- Preserves operator ``acknowledged`` status across repeated scans of the same active
  dedupe key.
- Preview (``commerce_phase5_alerts_preview``) is strictly read-only (zero SQLite
  writes, zero network calls).
- Sync (``commerce_phase5_alerts_sync``) defaults to Feishu dry-run/preview; actual
  Feishu push requires ``push_feishu=True`` AND ``confirmed=True``, targets ONLY
  ``allowed_open_ids`` from ``FeishuLongConn``, claims ``(dedupe_key, recipient_open_id)``
  atomically inside SQLite ``BEGIN IMMEDIATE`` before sending, and never auto-retries
  ambiguous/uncertain deliveries.
- Never reads private OAuth vault files directly; alert rows and Feishu cards contain
  zero secrets, zero host paths, and no token fingerprints beyond what
  ``commerce_platform_oauth_status`` already exposes.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timezone
import json
import re
import threading
import time
from typing import Any, Callable, Mapping
import uuid

from feishu_longconn import build_approval_card as build_feishu_approval_card
import market_profiles
from research import canonical, digest

SCHEMA_PREVIEW = 'commerce-phase5-alerts-preview-v1'
SCHEMA_SYNC = 'commerce-phase5-alerts-sync-v1'

OPS_SCOPE = 'manual_import'
ENTITY_PREFIX = 'phase5_alert:'
ALERT_ID_PREFIX = 'p5a_'
EVENT_ID_PREFIX = 'p5ev_'
CARD_ID_PREFIX = 'fcard_'

VALID_SOURCES = frozenset({'all', 'compliance_vault', 'platform_oauth'})
COMPLIANCE_ALERT_STATUSES = frozenset({'EXPIRED', 'EXPIRING_SOON'})
OAUTH_ALERT_STATUSES = frozenset({'revoked', 'refresh_failed', 'expired', 'expiring_soon'})

_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_OPEN_ID_RE = re.compile(r'^[A-Za-z0-9._:-]{3,128}$')
_SAFE_CODE_RE = re.compile(r'^[A-Za-z0-9._:-]{1,80}$')

MAX_COMPLIANCE_SCAN = 500
MAX_PREVIEW_LIMIT = 200
MAX_RECIPIENTS = 50

READ_ONLY = frozenset({'commerce_phase5_alerts_preview'})

MCP_ANNOTATIONS: dict[str, dict[str, bool]] = {
    'commerce_phase5_alerts_preview': {
        'readOnlyHint': True,
        'destructiveHint': False,
        'openWorldHint': False,
    },
    'commerce_phase5_alerts_sync': {
        'readOnlyHint': False,
        'destructiveHint': False,
        'openWorldHint': True,
    },
}

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_phase5_alerts_preview',
        'description': (
            '只读预览合规证照 30 天内到期/已过期与平台 OAuth 令牌异常告警及飞书交互卡片草稿；'
            '零写库、不发网、不含任何密钥或本机路径'
        ),
        'read_only': True,
        'destructive': False,
        'open_world': False,
        'method': 'preview',
        'input_schema': {
            'type': 'object',
            'properties': {
                'within_days': {'type': 'integer', 'minimum': 0, 'maximum': 365},
                'sources': {
                    'type': 'string',
                    'enum': ['all', 'compliance_vault', 'platform_oauth'],
                },
                'as_of_date': {'type': 'string', 'pattern': r'^\d{4}-\d{2}-\d{2}$'},
                'include_cards': {'type': 'boolean'},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': MAX_PREVIEW_LIMIT},
            },
            'required': [],
            'additionalProperties': False,
        },
        'annotations': dict(MCP_ANNOTATIONS['commerce_phase5_alerts_preview']),
    },
    {
        'name': 'commerce_phase5_alerts_sync',
        'description': (
            '同步合规证照到期与平台 OAuth 异常告警至本地 ops_alerts（按去重键防重复、条件恢复自动解决）；'
            '默认仅预演飞书卡片，仅在 push_feishu=true 且 confirmed=true 时按去重键幂等推送至白名单飞书接收人'
        ),
        'read_only': False,
        'destructive': False,
        'open_world': True,
        'method': 'sync',
        'input_schema': {
            'type': 'object',
            'properties': {
                'within_days': {'type': 'integer', 'minimum': 0, 'maximum': 365},
                'sources': {
                    'type': 'string',
                    'enum': ['all', 'compliance_vault', 'platform_oauth'],
                },
                'as_of_date': {'type': 'string', 'pattern': r'^\d{4}-\d{2}-\d{2}$'},
                'push_feishu': {'type': 'boolean'},
                'confirmed': {'type': 'boolean'},
                'recipient_open_ids': {
                    'type': 'array',
                    'items': {'type': 'string', 'minLength': 3, 'maxLength': 128},
                    'maxItems': MAX_RECIPIENTS,
                },
                'include_cards': {'type': 'boolean'},
            },
            'required': [],
            'additionalProperties': False,
        },
        'annotations': dict(MCP_ANNOTATIONS['commerce_phase5_alerts_sync']),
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


def _sanitize_single_line(value: Any, max_len: int) -> str:
    text = '' if value is None else str(value)
    text = _CONTROL_RE.sub(' ', text).strip()
    if len(text) > max_len:
        return text[: max(1, max_len - 1)].rstrip() + '…'
    return text


def _sanitize_multiline(value: Any, max_len: int) -> str:
    text = '' if value is None else str(value)
    lines = [_CONTROL_RE.sub(' ', line).strip() for line in text.replace('\r\n', '\n').replace('\r', '\n').split('\n')]
    cleaned = '\n'.join(line for line in lines if line)
    if len(cleaned) > max_len:
        return cleaned[: max(1, max_len - 1)].rstrip() + '…'
    return cleaned


def _validate_within_days(value: Any) -> int:
    if type(value) is not int or not (0 <= value <= 365):
        raise ValueError('invalid_within_days')
    return value


def _validate_sources(value: Any) -> str:
    if type(value) is not str or value not in VALID_SOURCES:
        raise ValueError('invalid_sources')
    return value


def _validate_as_of_date(value: Any) -> str | None:
    if value is None:
        return None
    if type(value) is not str or _CONTROL_RE.search(value):
        raise ValueError('invalid_as_of_date')
    cleaned = value.strip()
    if not _DATE_RE.fullmatch(cleaned):
        raise ValueError('invalid_as_of_date')
    try:
        date.fromisoformat(cleaned)
    except ValueError:
        raise ValueError('invalid_as_of_date') from None
    return cleaned


def _validate_limit(value: Any) -> int:
    if type(value) is not int or not (1 <= value <= MAX_PREVIEW_LIMIT):
        raise ValueError('invalid_limit')
    return value


def _validate_recipient_open_ids(value: Any) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not value or len(value) > MAX_RECIPIENTS:
        raise ValueError('invalid_recipient_open_ids')
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in value:
        if type(item) is not str:
            raise ValueError('invalid_recipient_open_ids')
        oid = item.strip()
        if not _OPEN_ID_RE.fullmatch(oid):
            raise ValueError('invalid_recipient_open_ids')
        if oid not in seen:
            seen.add(oid)
            cleaned.append(oid)
    return cleaned


def _now_iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()


def _date_iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).date().isoformat()


def _dedupe_key_from_parts(parts: list[str]) -> str:
    return 'p5dk_' + digest(canonical(parts))[:32]


def _alert_id_for_dedupe(dedupe_key: str) -> str:
    return ALERT_ID_PREFIX + digest(dedupe_key)[:24]


def _card_id_for_alert(dedupe_key: str, source_sha256: str) -> str:
    return CARD_ID_PREFIX + digest(canonical([dedupe_key, source_sha256]))[:20]


def _event_id_for_alert(dedupe_key: str, source_sha256: str) -> str:
    return EVENT_ID_PREFIX + digest(canonical([dedupe_key, source_sha256]))[:24]


def _delivery_uuid(dedupe_key: str, recipient_open_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'phone-lab:phase5-alert:{dedupe_key}:{recipient_open_id}'))


def _compliance_candidate(item: Mapping[str, Any], *, within_days: int) -> dict[str, Any]:
    sku = _sanitize_single_line(item['sku'], 128)
    market_id = _sanitize_single_line(item['market_id'], 64)
    cert_type = _sanitize_single_line(item['cert_type'], 64)
    cert_label = _sanitize_single_line(item.get('cert_label') or cert_type, 120)
    cert_ref = _sanitize_single_line(item.get('certificate_ref') or '', 160)
    cert_id = _sanitize_single_line(item.get('cert_id') or '', 80)
    issuer = _sanitize_single_line(item.get('issuer') or '', 120)
    status = _sanitize_single_line(item['status'], 32)
    expires_at = _sanitize_single_line(item.get('expires_at') or 'none', 32)
    days_remaining = item.get('days_remaining')
    record_sha256 = _sanitize_single_line(item.get('record_sha256') or '', 64)

    profile = market_profiles.MARKETS.get(market_id, {})
    platform = _sanitize_single_line(profile.get('platform') or 'global', 40)
    region = _sanitize_single_line(profile.get('region') or market_id, 32)

    dedupe_key = _dedupe_key_from_parts(['compliance_vault', sku, market_id, cert_type, status, expires_at])
    alert_id = _alert_id_for_dedupe(dedupe_key)

    if status == 'EXPIRED':
        kind = 'compliance_cert_expired'
        severity = 'P0'
        title = _sanitize_single_line(f'合规证照已过期：{sku} / {cert_type}（{market_id}）', 118)
        detail = _sanitize_multiline(
            f'SKU {sku} 在市场 {market_id} 的证照 {cert_type}（{cert_label}，编号 {cert_ref}，发证机构 {issuer}）'
            f'已于 {expires_at} 过期。请立即续期并更新合规台账；本告警仅做本地与飞书预警，不自动修改商品状态。',
            600,
        )
        remediation = '请尽快上传新证照并通过合规证照台账更新有效期，更新后该告警将自动解决。'
    else:
        kind = 'compliance_cert_expiring'
        severity = 'P1'
        title = _sanitize_single_line(f'合规证照临期预警：{sku} / {cert_type}（{market_id}）', 118)
        detail = _sanitize_multiline(
            f'SKU {sku} 在市场 {market_id} 的证照 {cert_type}（{cert_label}，编号 {cert_ref}，发证机构 {issuer}）'
            f'将于 {expires_at} 到期（已进入临期预警窗口）。请提前安排续期，避免上架门禁阻断。',
            600,
        )
        remediation = '请在到期前完成续期并在合规证照台账提交新有效期，续期后该告警将自动解决。'

    stable_fact = {
        'source': 'compliance_vault',
        'dedupe_key': dedupe_key,
        'cert_id': cert_id,
        'sku': sku,
        'market_id': market_id,
        'cert_type': cert_type,
        'certificate_ref': cert_ref,
        'expires_at': expires_at,
        'status': status,
        'record_sha256': record_sha256,
    }
    source_sha256 = digest(canonical(stable_fact))

    card_summary = _sanitize_multiline(
        f'来源：合规证照台账\n'
        f'SKU：{sku}｜市场：{market_id}｜证照：{cert_type}\n'
        f'状态：{status}｜到期日：{expires_at}\n'
        f'建议：{remediation}',
        760,
    )

    return {
        'dedupe_key': dedupe_key,
        'dedupe_parts': {
            'source': 'compliance_vault',
            'sku': sku,
            'market_id': market_id,
            'cert_type': cert_type,
            'status': status,
            'expiry_date': expires_at,
        },
        'alert_id': alert_id,
        'entity': ENTITY_PREFIX + dedupe_key,
        'source': 'compliance_vault',
        'source_ref': f'compliance_vault:{cert_id or sku}',
        'source_status': status,
        'source_sha256': source_sha256,
        'kind': kind,
        'severity': severity,
        'title': title,
        'detail': detail,
        'remediation': remediation,
        'platform': platform,
        'market': region,
        'market_id': market_id,
        'store_id': f'compliance:{market_id}',
        'store_label': _sanitize_single_line(f'{platform}/{market_id}', 120),
        'sku': sku,
        'cert_id': cert_id,
        'cert_type': cert_type,
        'connection_id': None,
        'expires_at': expires_at,
        'days_remaining': days_remaining,
        'card_summary': card_summary,
    }


def _oauth_candidate(conn: Mapping[str, Any]) -> dict[str, Any]:
    connection_id = _sanitize_single_line(conn['connection_id'], 120)
    platform = _sanitize_single_line(conn['platform'], 40)
    platform_label = _sanitize_single_line(conn.get('platform_label') or platform, 80)
    market = _sanitize_single_line(conn.get('market') or 'GLOBAL', 32)
    label = _sanitize_single_line(conn.get('label') or connection_id, 120)
    status = _sanitize_single_line(conn['status'], 32)
    access_expires_at = conn.get('access_expires_at')
    refresh_expires_at = conn.get('refresh_expires_at')
    expiry_ref = _sanitize_single_line(access_expires_at or refresh_expires_at or 'none', 64)
    expiry_date = expiry_ref[:10] if len(expiry_ref) >= 10 and _DATE_RE.fullmatch(expiry_ref[:10]) else 'none'
    last_error_code = _sanitize_single_line(conn.get('last_error_code') or '', 120)
    failure_count = int(conn.get('failure_count') or 0)
    reauth_required = bool(conn.get('reauthorization_required'))
    retry_after = _sanitize_single_line(conn.get('retry_after') or '', 64) or None

    dedupe_key = _dedupe_key_from_parts(['platform_oauth', connection_id, status, expiry_ref])
    alert_id = _alert_id_for_dedupe(dedupe_key)

    meta_by_status = {
        'revoked': (
            'oauth_token_revoked',
            'P0',
            f'平台 OAuth 授权已吊销：{platform_label} / {connection_id}（{market}）',
            '令牌已被平台吊销或本地撤销，系统已停止自动重试。请重新完成 OAuth 授权后告警将自动解决。',
        ),
        'expired': (
            'oauth_token_expired',
            'P0',
            f'平台 OAuth 令牌已过期：{platform_label} / {connection_id}（{market}）',
            '访问令牌或刷新令牌已过期；若刷新令牌已失效请重新授权，恢复有效后告警将自动解决。',
        ),
        'refresh_failed': (
            'oauth_refresh_failed',
            'P1',
            f'平台 OAuth 自动刷新失败：{platform_label} / {connection_id}（{market}）',
            '上游刷新失败并已进入退避保护，避免重试风暴。请核对错误码并在必要时重新授权。',
        ),
        'expiring_soon': (
            'oauth_token_expiring_soon',
            'P1',
            f'平台 OAuth 令牌临近过期：{platform_label} / {connection_id}（{market}）',
            '令牌已进入提前刷新窗口，请确认自动刷新任务正常运行或及时完成续期。',
        ),
    }
    kind, severity, raw_title, remediation = meta_by_status[status]
    title = _sanitize_single_line(raw_title, 118)

    detail_parts = [
        f'连接 {connection_id}（{platform_label} / {market}，标签 {label}）当前 OAuth 状态为 {status}',
    ]
    if access_expires_at:
        detail_parts.append(f'访问令牌到期：{access_expires_at}')
    if refresh_expires_at:
        detail_parts.append(f'刷新令牌到期：{refresh_expires_at}')
    if failure_count > 0:
        detail_parts.append(f'连续失败次数：{failure_count}')
    if last_error_code:
        detail_parts.append(f'错误码：{last_error_code}')
    if retry_after:
        detail_parts.append(f'退避截止：{retry_after}')
    if reauth_required:
        detail_parts.append('需要人工重新授权')
    detail_parts.append('不含任何明文凭据；仅做本地与飞书预警。')
    detail = _sanitize_multiline('；'.join(detail_parts), 600)

    # Carry ONLY redacted status fingerprints already exposed by commerce_platform_oauth_status
    # in stable_fact, and NEVER put any secret or fingerprint into human-readable card text.
    access_fp = _sanitize_single_line(conn.get('access_token_fingerprint') or '', 24) or None
    refresh_fp = _sanitize_single_line(conn.get('refresh_token_fingerprint') or '', 24) or None

    stable_fact = {
        'source': 'platform_oauth',
        'dedupe_key': dedupe_key,
        'connection_id': connection_id,
        'platform': platform,
        'market': market,
        'status': status,
        'access_expires_at': access_expires_at,
        'refresh_expires_at': refresh_expires_at,
        'last_error_code': last_error_code,
        'reauthorization_required': reauth_required,
        'access_token_fingerprint': access_fp,
        'refresh_token_fingerprint': refresh_fp,
    }
    source_sha256 = digest(canonical(stable_fact))

    card_lines = [
        '来源：平台 OAuth 凭据保管库（脱敏状态）',
        f'平台：{platform_label}｜市场：{market}｜连接：{connection_id}',
        f'状态：{status}｜到期参考：{expiry_ref}',
    ]
    if last_error_code:
        card_lines.append(f'错误码：{last_error_code}')
    if reauth_required:
        card_lines.append('处置要求：需人工重新授权')
    card_lines.append(f'建议：{remediation}')
    card_summary = _sanitize_multiline('\n'.join(card_lines), 760)

    return {
        'dedupe_key': dedupe_key,
        'dedupe_parts': {
            'source': 'platform_oauth',
            'connection_id': connection_id,
            'platform': platform,
            'market': market,
            'status': status,
            'expiry_date': expiry_date,
            'expiry_ref': expiry_ref,
        },
        'alert_id': alert_id,
        'entity': ENTITY_PREFIX + dedupe_key,
        'source': 'platform_oauth',
        'source_ref': f'platform_oauth:{connection_id}',
        'source_status': status,
        'source_sha256': source_sha256,
        'kind': kind,
        'severity': severity,
        'title': title,
        'detail': detail,
        'remediation': remediation,
        'platform': platform,
        'market': market,
        'market_id': f'{platform}_{market.lower()}',
        'store_id': connection_id,
        'store_label': _sanitize_single_line(f'{platform}/{market}', 120),
        'sku': connection_id,
        'cert_id': None,
        'cert_type': None,
        'connection_id': connection_id,
        'expires_at': expiry_ref if expiry_ref != 'none' else None,
        'days_remaining': None,
        'access_token_fingerprint': access_fp,
        'refresh_token_fingerprint': refresh_fp,
        'last_error_code': last_error_code,
        'reauthorization_required': reauth_required,
        'card_summary': card_summary,
    }


def _build_ack_card_args(candidate: Mapping[str, Any]) -> dict[str, Any]:
    target: dict[str, Any] = {
        'alert_id': candidate['alert_id'],
        'source_sha256': candidate['source_sha256'],
        'kind': candidate['kind'],
        'severity': candidate['severity'],
        'sku': _sanitize_single_line(candidate['sku'], 120),
        'store_label': _sanitize_single_line(candidate['store_label'], 120),
    }
    return {
        'action': 'ack_alert',
        'target': target,
        'title': candidate['title'],
        'summary': candidate['card_summary'],
        'expected_sha256': candidate['source_sha256'],
        'card_id': _card_id_for_alert(candidate['dedupe_key'], candidate['source_sha256']),
    }


def _default_feishu_card_sender(req: Mapping[str, Any], feishu_longconn: Any) -> dict[str, Any]:
    """Send an interactive Feishu card via lazy-imported lark_oapi using FeishuLongConn's private app config."""
    if feishu_longconn is None:
        return {'outcome': 'not_configured', 'code': 'feishu_longconn_unavailable'}
    sdk_mod = feishu_longconn._load_sdk() if hasattr(feishu_longconn, '_load_sdk') else None
    if sdk_mod is None:
        return {'outcome': 'dependency_missing', 'code': 'lark_oapi_not_installed'}
    cfg = feishu_longconn.config()
    app_id = str(cfg.get('app_id') or '').strip()
    app_secret = str(cfg.get('app_secret') or '').strip()
    if not app_id or not app_secret:
        return {'outcome': 'not_configured', 'code': 'feishu_credentials_missing'}
    try:
        client = sdk_mod.Client.builder().app_id(app_id).app_secret(app_secret).build()
        im_v1 = sdk_mod.api.im.v1
        body = (
            im_v1.CreateMessageRequestBody.builder()
            .receive_id(req['recipient_open_id'])
            .msg_type('interactive')
            .content(json.dumps(req['card'], ensure_ascii=False))
            .uuid(req['idempotency_uuid'])
            .build()
        )
        sdk_req = (
            im_v1.CreateMessageRequest.builder()
            .receive_id_type('open_id')
            .request_body(body)
            .build()
        )
        resp = client.im.v1.message.create(sdk_req)
        ok = bool(resp.success()) if hasattr(resp, 'success') and callable(resp.success) else (getattr(resp, 'code', None) == 0)
        code = getattr(resp, 'code', None)
        if ok:
            msg_id = None
            data = getattr(resp, 'data', None)
            if data is not None:
                raw_mid = getattr(data, 'message_id', None)
                if isinstance(raw_mid, str) and raw_mid.strip() and not _CONTROL_RE.search(raw_mid):
                    msg_id = raw_mid.strip()[:120]
            return {'outcome': 'sent', 'code': '0', 'message_id': msg_id}
        if type(code) is int and code != 0:
            return {'outcome': 'rejected', 'code': f'feishu_api_{code}'}
        return {'outcome': 'uncertain', 'code': 'feishu_unknown_response'}
    except TimeoutError:
        return {'outcome': 'uncertain', 'code': 'feishu_push_timeout'}
    except Exception:
        # Never leak raw exception text (could reference credentials or internal URLs).
        return {'outcome': 'uncertain', 'code': 'feishu_push_uncertain'}


class Phase5Alerts:
    """Sync compliance expiry & platform OAuth alerts into ops_alerts and optional Feishu cards."""

    def __init__(
        self,
        core: Any,
        compliance_vault: Any,
        platform_oauth: Any,
        feishu_longconn: Any = None,
        *,
        ops_alerts: Any = None,
        clock: Callable[[], float] | None = None,
        feishu_sender: Callable[[dict[str, Any]], Mapping[str, Any]] | None = None,
    ):
        self.core = core.core if hasattr(core, 'core') else core
        self.compliance_vault = compliance_vault
        self.platform_oauth = platform_oauth
        self.feishu_longconn = feishu_longconn
        self.ops_alerts = ops_alerts
        self._clock = clock or time.time
        self._custom_clock = clock is not None
        self._feishu_sender = feishu_sender
        self._sync_lock = threading.Lock()
        self._init_db()

    @classmethod
    def from_service(cls, service: Any, **kwargs: Any) -> 'Phase5Alerts':
        return cls(
            service.core,
            service.compliance_vault,
            service.platform_oauth,
            getattr(service, 'feishu_longconn', None),
            ops_alerts=getattr(service, 'operations', None),
            **kwargs,
        )

    def _init_db(self) -> None:
        with self.core.db() as db:
            # Ensure ops_alerts pipeline tables exist identically to OperationsAlerts.__init__.
            db.execute(
                'CREATE TABLE IF NOT EXISTS ops_events '
                '(scope TEXT,event_id TEXT,payload TEXT,hash TEXT,entity TEXT,observed TEXT,created TEXT,'
                'PRIMARY KEY(scope,event_id))'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS ops_alerts '
                '(id TEXT PRIMARY KEY,scope TEXT,entity TEXT,kind TEXT,status TEXT,payload TEXT,created TEXT,updated TEXT)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS ops_audit '
                '(id INTEGER PRIMARY KEY AUTOINCREMENT,scope TEXT,alert_id TEXT,action TEXT,at TEXT,evidence_hash TEXT)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS phase5_alert_state ('
                'dedupe_key TEXT PRIMARY KEY,'
                'alert_id TEXT NOT NULL,'
                'source TEXT NOT NULL,'
                'entity TEXT NOT NULL,'
                'status TEXT NOT NULL,'
                'source_sha256 TEXT NOT NULL,'
                'first_seen_at TEXT NOT NULL,'
                'last_seen_at TEXT NOT NULL,'
                'resolved_at TEXT'
                ')'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_p5_alert_state_source_status '
                'ON phase5_alert_state(source, status)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS phase5_alert_deliveries ('
                'dedupe_key TEXT NOT NULL,'
                'recipient_open_id TEXT NOT NULL,'
                'alert_id TEXT NOT NULL,'
                'card_id TEXT NOT NULL,'
                'expected_sha256 TEXT NOT NULL,'
                'status TEXT NOT NULL,'
                'code TEXT NOT NULL DEFAULT "",'
                'message_id TEXT,'
                'claimed_at TEXT NOT NULL,'
                'updated_at TEXT NOT NULL,'
                'PRIMARY KEY(dedupe_key, recipient_open_id)'
                ')'
            )

    def _now_ts(self) -> float:
        return float(self._clock())

    def _collect_candidates(
        self,
        *,
        within_days: int,
        sources: str,
        as_of_date: str | None,
    ) -> dict[str, Any]:
        now_ts = self._now_ts()
        effective_as_of = as_of_date if as_of_date is not None else (_date_iso_from_ts(now_ts) if self._custom_clock else None)

        candidates: list[dict[str, Any]] = []
        source_meta: dict[str, Any] = {
            'compliance_vault': {'scanned': False, 'count': 0, 'expired': 0, 'expiring_soon': 0, 'truncated': False},
            'platform_oauth': {'scanned': False, 'count': 0, 'by_status': {}},
        }

        if sources in ('all', 'compliance_vault') and self.compliance_vault is not None:
            exp_resp = self.compliance_vault.expiring(
                within_days=within_days,
                include_expired=True,
                as_of_date=effective_as_of,
                limit=MAX_COMPLIANCE_SCAN,
            )
            items = exp_resp.get('items') or []
            matched_compliance = 0
            for item in items:
                if item.get('status') in COMPLIANCE_ALERT_STATUSES:
                    candidates.append(_compliance_candidate(item, within_days=within_days))
                    matched_compliance += 1
            source_meta['compliance_vault'] = {
                'scanned': True,
                'count': matched_compliance,
                'expired': int(exp_resp.get('expired_count') or 0),
                'expiring_soon': int(exp_resp.get('expiring_soon_count') or 0),
                'truncated': bool(exp_resp.get('truncated')),
                'as_of_date': exp_resp.get('as_of_date'),
            }

        if sources in ('all', 'platform_oauth') and self.platform_oauth is not None:
            oauth_resp = self.platform_oauth.status(include_audit=False)
            conns = oauth_resp.get('connections') or []
            by_status: dict[str, int] = {}
            matched_oauth = 0
            for conn in conns:
                st = conn.get('status')
                if st in OAUTH_ALERT_STATUSES:
                    candidates.append(_oauth_candidate(conn))
                    by_status[st] = by_status.get(st, 0) + 1
                    matched_oauth += 1
            source_meta['platform_oauth'] = {
                'scanned': True,
                'count': matched_oauth,
                'by_status': by_status,
                'vault_configured': bool(
                    oauth_resp['vault_present']
                    if 'vault_present' in oauth_resp
                    else oauth_resp.get('vault_configured')
                ),
            }

        # Deduplicate defensively if a source ever produced identical keys and sort deterministically.
        deduped: dict[str, dict[str, Any]] = {}
        for cand in candidates:
            deduped[cand['dedupe_key']] = cand
        ordered = sorted(
            deduped.values(),
            key=lambda c: (c['severity'], c['source'], c['expires_at'] or '9999-12-31', c['alert_id']),
        )
        return {
            'now_ts': now_ts,
            'now_iso': _now_iso_from_ts(now_ts),
            'as_of_date': source_meta['compliance_vault'].get('as_of_date') or _date_iso_from_ts(now_ts),
            'candidates': ordered,
            'sources': source_meta,
        }

    def _feishu_readiness(self) -> dict[str, Any]:
        if self.feishu_longconn is None:
            return {
                'available': False,
                'configured': False,
                'sdk_installed': False,
                'allowed_open_ids_count': 0,
                'allowed_open_ids': [],
                'has_custom_sender': self._feishu_sender is not None,
            }
        cfg = self.feishu_longconn.config()
        allowed_ids = list(cfg.get('allowed_open_ids') or [])
        configured = bool(cfg.get('app_id') and cfg.get('app_secret'))
        sdk_ok = bool(self.feishu_longconn.sdk_installed()) if hasattr(self.feishu_longconn, 'sdk_installed') else False
        return {
            'available': True,
            'configured': configured,
            'sdk_installed': sdk_ok,
            'allowed_open_ids_count': len(allowed_ids),
            'allowed_open_ids': allowed_ids,
            'has_custom_sender': self._feishu_sender is not None,
        }

    def _build_ops_payload(
        self,
        candidate: Mapping[str, Any],
        *,
        event_id: str,
        observed_at: str,
        within_days: int,
        delivery: str = 'workbench_only',
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            'kind': candidate['kind'],
            'title': candidate['title'],
            'severity': candidate['severity'],
            'detail': candidate['detail'],
            'platform': candidate['platform'],
            'store_id': candidate['store_id'],
            'market': candidate['market'],
            'warehouse': 'phase5_vault',
            'sku': candidate['sku'],
            'order_id': None,
            'observed_at': observed_at,
            'source_ref': candidate['source_ref'],
            'source_event_id': event_id,
            'source_sha256': candidate['source_sha256'],
            'source': candidate['source'],
            'rules': {'within_days': within_days},
            'delivery': delivery,
            'dedupe_key': candidate['dedupe_key'],
            'dedupe_parts': candidate['dedupe_parts'],
            'expires_at': candidate['expires_at'],
            'status_snapshot': candidate['source_status'],
            'remediation': candidate['remediation'],
        }
        if candidate['source'] == 'compliance_vault':
            payload['market_id'] = candidate['market_id']
            payload['cert_id'] = candidate['cert_id']
            payload['cert_type'] = candidate['cert_type']
        else:
            payload['connection_id'] = candidate['connection_id']
            payload['access_token_fingerprint'] = candidate['access_token_fingerprint']
            payload['refresh_token_fingerprint'] = candidate['refresh_token_fingerprint']
            payload['last_error_code'] = candidate['last_error_code']
            payload['reauthorization_required'] = candidate['reauthorization_required']
        return payload

    def _build_card_preview(self, candidate: Mapping[str, Any]) -> dict[str, Any]:
        args = _build_ack_card_args(candidate)
        return build_feishu_approval_card(
            args['action'],
            args['target'],
            title=args['title'],
            summary=args['summary'],
            expected_sha256=args['expected_sha256'],
            card_id=args['card_id'],
        )

    @staticmethod
    def _stored_alert_within_days(raw_payload: Any) -> int | None:
        if not isinstance(raw_payload, str) or not raw_payload:
            return None
        try:
            parsed = json.loads(raw_payload)
        except (ValueError, TypeError):
            return None
        if not isinstance(parsed, dict):
            return None
        rules = parsed.get('rules')
        if not isinstance(rules, dict):
            return None
        val = rules.get('within_days')
        return val if type(val) is int and val >= 0 else None

    @classmethod
    def _skip_auto_resolve_for_narrower_window(
        cls,
        source: str,
        kind: str | None,
        raw_payload: Any,
        scan_days: int,
    ) -> bool:
        if source != 'compliance_vault' or kind != 'compliance_cert_expiring':
            return False
        stored_days = cls._stored_alert_within_days(raw_payload)
        return stored_days is not None and stored_days > scan_days

    def _read_existing_state_readonly(self) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
        existing_alerts: dict[str, dict[str, Any]] = {}
        existing_deliveries: dict[str, list[dict[str, Any]]] = {}
        with self.core.db() as db:
            tables = {
                row[0]
                for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if 'phase5_alert_state' in tables and 'ops_alerts' in tables:
                for row in db.execute(
                    'SELECT s.dedupe_key, s.alert_id, s.source, s.status, s.source_sha256, '
                    'COALESCE(a.status, s.status), a.kind, a.payload '
                    'FROM phase5_alert_state s '
                    'LEFT JOIN ops_alerts a ON a.id = s.alert_id AND a.scope = ?',
                    (OPS_SCOPE,),
                ).fetchall():
                    existing_alerts[row[0]] = {
                        'dedupe_key': row[0],
                        'alert_id': row[1],
                        'source': row[2],
                        'state_status': row[3],
                        'source_sha256': row[4],
                        'ops_status': row[5],
                        'ops_kind': row[6],
                        'ops_payload': row[7],
                    }
            if 'phase5_alert_deliveries' in tables:
                for row in db.execute(
                    'SELECT dedupe_key, recipient_open_id, card_id, status, code, message_id, updated_at '
                    'FROM phase5_alert_deliveries ORDER BY dedupe_key ASC, recipient_open_id ASC'
                ).fetchall():
                    existing_deliveries.setdefault(row[0], []).append({
                        'recipient_open_id': row[1],
                        'card_id': row[2],
                        'status': row[3],
                        'code': row[4],
                        'message_id': row[5],
                        'updated_at': row[6],
                    })
        return existing_alerts, existing_deliveries

    def preview(
        self,
        *,
        within_days: int = 30,
        sources: str = 'all',
        as_of_date: str | None = None,
        include_cards: bool = True,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Strictly read-only preview of Phase 5 alerts, planned auto-resolves, and dry-run Feishu cards."""
        days = _validate_within_days(within_days)
        src = _validate_sources(sources)
        clean_as_of = _validate_as_of_date(as_of_date)
        if type(include_cards) is not bool:
            raise ValueError('invalid_include_cards')
        max_items = _validate_limit(limit)

        collected = self._collect_candidates(within_days=days, sources=src, as_of_date=clean_as_of)
        existing_alerts, existing_deliveries = self._read_existing_state_readonly()
        feishu_info = self._feishu_readiness()

        active_keys = {c['dedupe_key'] for c in collected['candidates']}
        scanned_sources = {
            name for name, meta in collected['sources'].items() if meta.get('scanned')
        }
        compliance_truncated = bool(collected['sources']['compliance_vault'].get('truncated'))

        would_auto_resolve: list[dict[str, Any]] = []
        for dk, rec in sorted(existing_alerts.items()):
            if rec['state_status'] != 'open' and rec['ops_status'] not in ('active', 'acknowledged'):
                continue
            if rec['source'] not in scanned_sources:
                continue
            if rec['source'] == 'compliance_vault' and compliance_truncated:
                continue
            if self._skip_auto_resolve_for_narrower_window(
                rec['source'], rec.get('ops_kind'), rec.get('ops_payload'), days
            ):
                continue
            if dk not in active_keys:
                would_auto_resolve.append({
                    'dedupe_key': dk,
                    'alert_id': rec['alert_id'],
                    'source': rec['source'],
                    'previous_status': rec['ops_status'],
                })

        items: list[dict[str, Any]] = []
        would_create = 0
        would_update = 0
        would_reopen = 0
        unchanged = 0
        for cand in collected['candidates']:
            dk = cand['dedupe_key']
            prev = existing_alerts.get(dk)
            if prev is None:
                planned = 'create'
                would_create += 1
            elif prev['ops_status'] == 'resolved':
                planned = 'reopen'
                would_reopen += 1
            elif prev['source_sha256'] != cand['source_sha256']:
                planned = 'update'
                would_update += 1
            else:
                planned = 'unchanged'
                unchanged += 1

            if len(items) < max_items:
                entry: dict[str, Any] = {
                    'dedupe_key': dk,
                    'dedupe_parts': cand['dedupe_parts'],
                    'alert_id': cand['alert_id'],
                    'source': cand['source'],
                    'kind': cand['kind'],
                    'severity': cand['severity'],
                    'title': cand['title'],
                    'detail': cand['detail'],
                    'platform': cand['platform'],
                    'market': cand['market'],
                    'store_id': cand['store_id'],
                    'sku': cand['sku'],
                    'expires_at': cand['expires_at'],
                    'days_remaining': cand['days_remaining'],
                    'source_status': cand['source_status'],
                    'source_sha256': cand['source_sha256'],
                    'planned_action': planned,
                    'existing_ops_status': prev['ops_status'] if prev else None,
                    'feishu_deliveries': existing_deliveries.get(dk, []),
                }
                if include_cards:
                    card_preview = self._build_card_preview(cand)
                    entry['feishu_card_preview'] = {
                        'card_id': card_preview['card_id'],
                        'action': card_preview['action'],
                        'expected_sha256': card_preview['expected_sha256'],
                        'binding_sha256': card_preview['binding_sha256'],
                        'card': card_preview['card'],
                    }
                items.append(entry)

        return {
            'schema': SCHEMA_PREVIEW,
            'read_only': True,
            'dry_run': True,
            'external_execution_allowed': False,
            'generated_at': collected['now_iso'],
            'as_of_date': collected['as_of_date'],
            'within_days': days,
            'sources_requested': src,
            'sources': collected['sources'],
            'feishu': {
                'available': feishu_info['available'],
                'configured': feishu_info['configured'],
                'sdk_installed': feishu_info['sdk_installed'],
                'allowed_open_ids_count': feishu_info['allowed_open_ids_count'],
                'dry_run_only': True,
            },
            'summary': {
                'active_candidates': len(collected['candidates']),
                'p0_count': sum(1 for c in collected['candidates'] if c['severity'] == 'P0'),
                'p1_count': sum(1 for c in collected['candidates'] if c['severity'] == 'P1'),
                'would_create': would_create,
                'would_update': would_update,
                'would_reopen': would_reopen,
                'unchanged': unchanged,
                'would_auto_resolve': len(would_auto_resolve),
                'truncated_preview': len(collected['candidates']) > max_items,
            },
            'items': items,
            'would_auto_resolve': would_auto_resolve[:max_items],
        }

    def sync(
        self,
        *,
        within_days: int = 30,
        sources: str = 'all',
        as_of_date: str | None = None,
        push_feishu: bool = False,
        confirmed: bool = False,
        recipient_open_ids: list[str] | None = None,
        include_cards: bool = False,
    ) -> dict[str, Any]:
        """Sync Phase 5 expiry/credential alerts into ops_alerts with optional confirmed Feishu card push."""
        days = _validate_within_days(within_days)
        src = _validate_sources(sources)
        clean_as_of = _validate_as_of_date(as_of_date)
        if type(push_feishu) is not bool:
            raise ValueError('invalid_push_feishu')
        if type(confirmed) is not bool:
            raise ValueError('invalid_confirmed')
        if type(include_cards) is not bool:
            raise ValueError('invalid_include_cards')
        requested_recipients = _validate_recipient_open_ids(recipient_open_ids)

        # Fail closed BEFORE any DB writes when Feishu push is requested without explicit confirmation or valid recipients.
        target_recipients: list[str] = []
        feishu_preflight_skip: tuple[str, str] | None = None
        if push_feishu:
            if confirmed is not True:
                raise ValueError('feishu_push_confirmation_required')
            if self.feishu_longconn is None:
                raise ValueError('feishu_longconn_unavailable')
            feishu_info = self._feishu_readiness()
            allowed_set = set(feishu_info['allowed_open_ids'])
            if not allowed_set:
                raise ValueError('feishu_recipients_not_configured')
            if requested_recipients is not None:
                if any(oid not in allowed_set for oid in requested_recipients):
                    raise ValueError('feishu_recipient_not_allowed')
                target_recipients = requested_recipients
            else:
                target_recipients = list(feishu_info['allowed_open_ids'])

            if self._feishu_sender is None:
                if not feishu_info['configured']:
                    feishu_preflight_skip = ('not_configured', 'feishu_credentials_missing')
                elif not feishu_info['sdk_installed']:
                    feishu_preflight_skip = ('dependency_missing', 'lark_oapi_not_installed')
        elif requested_recipients is not None:
            # Validate even on dry-run so callers don't pass un-allowlisted targets silently.
            if self.feishu_longconn is None:
                raise ValueError('feishu_longconn_unavailable')
            allowed_set = set(self._feishu_readiness()['allowed_open_ids'])
            if any(oid not in allowed_set for oid in requested_recipients):
                raise ValueError('feishu_recipient_not_allowed')

        created: list[dict[str, Any]] = []
        updated: list[dict[str, Any]] = []
        reopened: list[dict[str, Any]] = []
        unchanged: list[dict[str, Any]] = []
        auto_resolved: list[dict[str, Any]] = []
        pending_pushes: list[dict[str, Any]] = []
        feishu_results: list[dict[str, Any]] = []
        card_previews: list[dict[str, Any]] = []

        # Collect candidates & apply atomic DB sync under _sync_lock so a concurrent sync cannot
        # apply a stale pre-renewal snapshot after a newer sync already auto-resolved an alert.
        # External Feishu I/O stays strictly outside _sync_lock and outside DB transactions.
        with self._sync_lock:
            collected = self._collect_candidates(within_days=days, sources=src, as_of_date=clean_as_of)
            now_iso = collected['now_iso']
            candidates = collected['candidates']
            active_keys = {c['dedupe_key'] for c in candidates}
            scanned_sources = {
                name for name, meta in collected['sources'].items() if meta.get('scanned')
            }
            compliance_truncated = bool(collected['sources']['compliance_vault'].get('truncated'))

            with self.core.atomic() as db:
                for cand in candidates:
                    dk = cand['dedupe_key']
                    alert_id = cand['alert_id']
                    source_sha = cand['source_sha256']
                    event_id = _event_id_for_alert(dk, source_sha)

                    existing_alert = db.execute(
                        'SELECT status, payload, created FROM ops_alerts WHERE id=? AND scope=?',
                        (alert_id, OPS_SCOPE),
                    ).fetchone()
                    existing_state = db.execute(
                        'SELECT status, source_sha256, first_seen_at FROM phase5_alert_state WHERE dedupe_key=?',
                        (dk,),
                    ).fetchone()

                    prior_payload = json.loads(existing_alert[1]) if existing_alert else None
                    observed_at = (
                        str(prior_payload.get('observed_at'))
                        if isinstance(prior_payload, dict) and prior_payload.get('observed_at')
                        else now_iso
                    )
                    prior_delivery = (
                        str(prior_payload.get('delivery'))
                        if isinstance(prior_payload, dict) and prior_payload.get('delivery')
                        else 'workbench_only'
                    )
                    ops_payload = self._build_ops_payload(
                        cand,
                        event_id=event_id,
                        observed_at=observed_at,
                        within_days=days,
                        delivery=prior_delivery,
                    )
                    frozen_payload = canonical(ops_payload)

                    event_record = {
                        'event_id': event_id,
                        'source': cand['source'],
                        'kind': cand['kind'],
                        'dedupe_key': dk,
                        'alert_id': alert_id,
                        'platform': cand['platform'],
                        'market': cand['market'],
                        'store_id': cand['store_id'],
                        'sku': cand['sku'],
                        'status': cand['source_status'],
                        'expires_at': cand['expires_at'],
                        'observed_at': observed_at,
                        'source_ref': cand['source_ref'],
                    }
                    db.execute(
                        'INSERT OR IGNORE INTO ops_events VALUES (?,?,?,?,?,?,?)',
                        (OPS_SCOPE, event_id, canonical(event_record), source_sha, cand['entity'], observed_at, now_iso),
                    )

                    if existing_alert is None:
                        ops_status = 'active'
                        db.execute(
                            'INSERT INTO ops_alerts VALUES (?,?,?,?,?,?,?,?)',
                            (alert_id, OPS_SCOPE, cand['entity'], cand['kind'], ops_status, frozen_payload, now_iso, now_iso),
                        )
                        db.execute(
                            'INSERT INTO ops_audit(scope,alert_id,action,at,evidence_hash) VALUES (?,?,?,?,?)',
                            (OPS_SCOPE, alert_id, 'created', now_iso, source_sha),
                        )
                        action_taken = 'created'
                        created.append({'alert_id': alert_id, 'dedupe_key': dk, 'source': cand['source'], 'kind': cand['kind'], 'severity': cand['severity']})
                    elif existing_alert[0] == 'resolved':
                        ops_status = 'active'
                        db.execute(
                            'UPDATE ops_alerts SET status=?, payload=?, updated=? WHERE id=? AND scope=?',
                            (ops_status, frozen_payload, now_iso, alert_id, OPS_SCOPE),
                        )
                        db.execute(
                            'INSERT INTO ops_audit(scope,alert_id,action,at,evidence_hash) VALUES (?,?,?,?,?)',
                            (OPS_SCOPE, alert_id, 'reopened', now_iso, source_sha),
                        )
                        action_taken = 'reopened'
                        reopened.append({'alert_id': alert_id, 'dedupe_key': dk, 'source': cand['source'], 'kind': cand['kind'], 'severity': cand['severity']})
                    else:
                        ops_status = existing_alert[0]  # Preserve 'active' or 'acknowledged'!
                        prev_sha = prior_payload.get('source_sha256') if isinstance(prior_payload, dict) else None
                        if prev_sha != source_sha:
                            db.execute(
                                'UPDATE ops_alerts SET payload=?, updated=? WHERE id=? AND scope=?',
                                (frozen_payload, now_iso, alert_id, OPS_SCOPE),
                            )
                            db.execute(
                                'INSERT INTO ops_audit(scope,alert_id,action,at,evidence_hash) VALUES (?,?,?,?,?)',
                                (OPS_SCOPE, alert_id, 'updated', now_iso, source_sha),
                            )
                            action_taken = 'updated'
                            updated.append({'alert_id': alert_id, 'dedupe_key': dk, 'source': cand['source'], 'kind': cand['kind'], 'severity': cand['severity'], 'status': ops_status})
                        else:
                            action_taken = 'unchanged'
                            unchanged.append({'alert_id': alert_id, 'dedupe_key': dk, 'source': cand['source'], 'kind': cand['kind'], 'severity': cand['severity'], 'status': ops_status})

                    first_seen = existing_state[2] if existing_state else now_iso
                    db.execute(
                        'INSERT INTO phase5_alert_state '
                        '(dedupe_key, alert_id, source, entity, status, source_sha256, first_seen_at, last_seen_at, resolved_at) '
                        'VALUES (?,?,?,?,?,?,?,?,NULL) '
                        'ON CONFLICT(dedupe_key) DO UPDATE SET '
                        'alert_id=excluded.alert_id, source=excluded.source, entity=excluded.entity, '
                        'status=excluded.status, source_sha256=excluded.source_sha256, '
                        'last_seen_at=excluded.last_seen_at, resolved_at=NULL',
                        (dk, alert_id, cand['source'], cand['entity'], 'open', source_sha, first_seen, now_iso),
                    )

                    # Feishu card preview or atomic delivery claim.
                    if push_feishu and confirmed:
                        if ops_status == 'acknowledged':
                            feishu_results.append({
                                'dedupe_key': dk,
                                'alert_id': alert_id,
                                'status': 'skipped_acknowledged',
                                'code': 'alert_already_acknowledged',
                            })
                        elif feishu_preflight_skip is not None:
                            skip_status, skip_code = feishu_preflight_skip
                            feishu_results.append({
                                'dedupe_key': dk,
                                'alert_id': alert_id,
                                'status': skip_status,
                                'code': skip_code,
                            })
                        else:
                            card_args = _build_ack_card_args(cand)
                            card_bundle = None
                            for recipient in target_recipients:
                                prev_deliv = db.execute(
                                    'SELECT status, card_id, code, message_id FROM phase5_alert_deliveries '
                                    'WHERE dedupe_key=? AND recipient_open_id=?',
                                    (dk, recipient),
                                ).fetchone()
                                if prev_deliv is not None:
                                    st_prev = prev_deliv[0]
                                    skip_label = {
                                        'sent': 'skipped_already_sent',
                                        'claiming': 'skipped_in_flight',
                                        'uncertain': 'skipped_uncertain_no_auto_retry',
                                        'rejected': 'skipped_previously_rejected',
                                    }.get(st_prev, 'skipped_existing')
                                    feishu_results.append({
                                        'dedupe_key': dk,
                                        'alert_id': alert_id,
                                        'recipient_open_id': recipient,
                                        'card_id': prev_deliv[1],
                                        'status': skip_label,
                                        'code': prev_deliv[2],
                                        'message_id': prev_deliv[3],
                                    })
                                    continue

                                if card_bundle is None:
                                    # Persist card binding in feishu_longconn_cards inside this same atomic transaction!
                                    card_bundle = self.feishu_longconn.build_approval_card(
                                        card_args['action'],
                                        card_args['target'],
                                        title=card_args['title'],
                                        summary=card_args['summary'],
                                        expected_sha256=card_args['expected_sha256'],
                                        card_id=card_args['card_id'],
                                        persist=True,
                                    )
                                db.execute(
                                    'INSERT INTO phase5_alert_deliveries '
                                    '(dedupe_key, recipient_open_id, alert_id, card_id, expected_sha256, '
                                    'status, code, message_id, claimed_at, updated_at) '
                                    'VALUES (?,?,?,?,?,?,?,?,?,?)',
                                    (
                                        dk,
                                        recipient,
                                        alert_id,
                                        card_bundle['card_id'],
                                        card_bundle['expected_sha256'],
                                        'claiming',
                                        'claimed_for_delivery',
                                        None,
                                        now_iso,
                                        now_iso,
                                    ),
                                )
                                pending_pushes.append({
                                    'dedupe_key': dk,
                                    'alert_id': alert_id,
                                    'card_id': card_bundle['card_id'],
                                    'recipient_open_id': recipient,
                                    'receive_id_type': 'open_id',
                                    'msg_type': 'interactive',
                                    'expected_sha256': card_bundle['expected_sha256'],
                                    'binding_sha256': card_bundle['binding_sha256'],
                                    'card': card_bundle['card'],
                                    'idempotency_uuid': _delivery_uuid(dk, recipient),
                                })
                            if include_cards:
                                preview_for_out = card_bundle if card_bundle is not None else self._build_card_preview(cand)
                                card_previews.append({
                                    'dedupe_key': dk,
                                    'alert_id': alert_id,
                                    'card_id': preview_for_out['card_id'],
                                    'expected_sha256': preview_for_out['expected_sha256'],
                                    'binding_sha256': preview_for_out['binding_sha256'],
                                    'card': preview_for_out['card'],
                                    'planned_action': action_taken,
                                })
                    elif include_cards:
                        preview_bundle = self._build_card_preview(cand)
                        card_previews.append({
                            'dedupe_key': dk,
                            'alert_id': alert_id,
                            'card_id': preview_bundle['card_id'],
                            'expected_sha256': preview_bundle['expected_sha256'],
                            'binding_sha256': preview_bundle['binding_sha256'],
                            'card': preview_bundle['card'],
                            'planned_action': action_taken,
                        })

                # Auto-resolve previously tracked open alerts whose condition has cleared.
                open_rows = db.execute(
                    "SELECT s.dedupe_key, s.alert_id, s.source, s.source_sha256, a.status, a.kind, a.payload "
                    "FROM phase5_alert_state s "
                    "LEFT JOIN ops_alerts a ON a.id = s.alert_id AND a.scope = ? "
                    "WHERE s.status = 'open' OR a.status IN ('active', 'acknowledged')",
                    (OPS_SCOPE,),
                ).fetchall()
                for dk, aid, row_source, row_sha, ops_st, ops_kind, ops_payload in open_rows:
                    if dk in active_keys:
                        continue
                    if row_source not in scanned_sources:
                        continue
                    if row_source == 'compliance_vault' and compliance_truncated:
                        continue
                    if self._skip_auto_resolve_for_narrower_window(row_source, ops_kind, ops_payload, days):
                        continue
                    if ops_st != 'resolved':
                        db.execute(
                            "UPDATE ops_alerts SET status='resolved', updated=? WHERE id=? AND scope=?",
                            (now_iso, aid, OPS_SCOPE),
                        )
                        db.execute(
                            'INSERT INTO ops_audit(scope,alert_id,action,at,evidence_hash) VALUES (?,?,?,?,?)',
                            (OPS_SCOPE, aid, 'auto_resolved', now_iso, row_sha),
                        )
                    db.execute(
                        "UPDATE phase5_alert_state SET status='resolved', resolved_at=?, last_seen_at=? WHERE dedupe_key=?",
                        (now_iso, now_iso, dk),
                    )
                    auto_resolved.append({
                        'alert_id': aid,
                        'dedupe_key': dk,
                        'source': row_source,
                        'previous_status': ops_st,
                    })

        # Perform claimed Feishu deliveries OUTSIDE lock & DB transaction (zero SQLite contention during I/O).
        pushed_count = 0
        uncertain_count = 0
        rejected_count = 0
        sent_alert_ids: set[str] = set()
        for push_req in pending_pushes:
            try:
                if self._feishu_sender is not None:
                    raw_out = self._feishu_sender(copy.deepcopy(push_req))
                else:
                    raw_out = _default_feishu_card_sender(push_req, self.feishu_longconn)
            except TimeoutError:
                raw_out = {'outcome': 'uncertain', 'code': 'feishu_push_timeout'}
            except Exception:
                raw_out = {'outcome': 'uncertain', 'code': 'feishu_push_uncertain'}

            outcome = str(raw_out.get('outcome') or 'uncertain') if isinstance(raw_out, Mapping) else 'uncertain'
            raw_code = (
                raw_out.get('code')
                if isinstance(raw_out, Mapping) and raw_out.get('code') is not None
                else outcome
            )
            code_candidate = _sanitize_single_line(raw_code, 80)
            code = code_candidate if _SAFE_CODE_RE.fullmatch(code_candidate) else f'feishu_{outcome[:32]}'
            msg_id = None
            if isinstance(raw_out, Mapping) and isinstance(raw_out.get('message_id'), str):
                cleaned_mid = _sanitize_single_line(raw_out['message_id'], 120)
                if cleaned_mid and _OPEN_ID_RE.fullmatch(cleaned_mid):
                    msg_id = cleaned_mid

            done_iso = _now_iso_from_ts(self._now_ts())
            if outcome in ('dependency_missing', 'not_configured'):
                # Zero network call occurred: release claim so delivery can run once configured.
                with self._sync_lock, self.core.atomic() as db:
                    db.execute(
                        "DELETE FROM phase5_alert_deliveries WHERE dedupe_key=? AND recipient_open_id=? AND status='claiming'",
                        (push_req['dedupe_key'], push_req['recipient_open_id']),
                    )
                feishu_results.append({
                    'dedupe_key': push_req['dedupe_key'],
                    'alert_id': push_req['alert_id'],
                    'recipient_open_id': push_req['recipient_open_id'],
                    'card_id': push_req['card_id'],
                    'status': outcome,
                    'code': code,
                })
                continue

            if outcome in ('sent', 'confirmed', 'ok'):
                final_status = 'sent'
                pushed_count += 1
                sent_alert_ids.add(push_req['alert_id'])
            elif outcome == 'rejected':
                final_status = 'rejected'
                rejected_count += 1
            else:
                final_status = 'uncertain'
                uncertain_count += 1

            with self._sync_lock, self.core.atomic() as db:
                db.execute(
                    'UPDATE phase5_alert_deliveries SET status=?, code=?, message_id=?, updated_at=? '
                    'WHERE dedupe_key=? AND recipient_open_id=?',
                    (final_status, code, msg_id, done_iso, push_req['dedupe_key'], push_req['recipient_open_id']),
                )
                if final_status == 'sent':
                    row = db.execute(
                        'SELECT payload FROM ops_alerts WHERE id=? AND scope=?',
                        (push_req['alert_id'], OPS_SCOPE),
                    ).fetchone()
                    if row is not None:
                        parsed_payload = json.loads(row[0])
                        if parsed_payload.get('delivery') != 'feishu_card_pushed':
                            parsed_payload['delivery'] = 'feishu_card_pushed'
                            db.execute(
                                'UPDATE ops_alerts SET payload=?, updated=? WHERE id=? AND scope=?',
                                (canonical(parsed_payload), done_iso, push_req['alert_id'], OPS_SCOPE),
                            )

            feishu_results.append({
                'dedupe_key': push_req['dedupe_key'],
                'alert_id': push_req['alert_id'],
                'recipient_open_id': push_req['recipient_open_id'],
                'card_id': push_req['card_id'],
                'status': final_status,
                'code': code,
                'message_id': msg_id,
            })

        return {
            'schema': SCHEMA_SYNC,
            'synced_at': now_iso,
            'as_of_date': collected['as_of_date'],
            'within_days': days,
            'sources_requested': src,
            'sources': collected['sources'],
            'ops_scope': OPS_SCOPE,
            'dry_run_feishu': not (push_feishu and confirmed),
            'push_feishu_requested': push_feishu,
            'external_execution_performed': pushed_count > 0,
            'compliance_auto_resolve_skipped_due_to_truncation': compliance_truncated,
            'summary': {
                'active_candidates': len(candidates),
                'created': len(created),
                'updated': len(updated),
                'reopened': len(reopened),
                'unchanged': len(unchanged),
                'auto_resolved': len(auto_resolved),
                'feishu_pushed': pushed_count,
                'feishu_rejected': rejected_count,
                'feishu_uncertain': uncertain_count,
                'feishu_skipped': sum(1 for r in feishu_results if str(r.get('status', '')).startswith('skipped_')),
                'feishu_alerts_notified': len(sent_alert_ids),
            },
            'created': created,
            'updated': updated,
            'reopened': reopened,
            'unchanged': unchanged,
            'auto_resolved': auto_resolved,
            'feishu_deliveries': feishu_results,
            'feishu_cards': card_previews if include_cards else [],
        }

    def invoke(self, name: str, args: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Wave 2 MCP/service dispatcher for Phase 5 expiry & credential alert tools."""
        payload = {} if args is None else args
        if type(payload) is not dict:
            raise ValueError('invalid_arguments')

        if name == 'commerce_phase5_alerts_preview':
            allowed = {'within_days', 'sources', 'as_of_date', 'include_cards', 'limit'}
            if set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.preview(
                within_days=payload.get('within_days', 30),
                sources=payload.get('sources', 'all'),
                as_of_date=payload.get('as_of_date'),
                include_cards=payload.get('include_cards', True),
                limit=payload.get('limit', 100),
            )

        if name == 'commerce_phase5_alerts_sync':
            allowed = {
                'within_days',
                'sources',
                'as_of_date',
                'push_feishu',
                'confirmed',
                'recipient_open_ids',
                'include_cards',
            }
            if set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.sync(
                within_days=payload.get('within_days', 30),
                sources=payload.get('sources', 'all'),
                as_of_date=payload.get('as_of_date'),
                push_feishu=payload.get('push_feishu', False),
                confirmed=payload.get('confirmed', False),
                recipient_open_ids=payload.get('recipient_open_ids'),
                include_cards=payload.get('include_cards', False),
            )

        raise ValueError('unknown_tool')
