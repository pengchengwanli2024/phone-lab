"""Feishu self-built app WebSocket long-connection adapter and hash-bound approval router.

Design invariants:
- Zero secrets in source code; private app config lives in `<STATE>/feishu-app.json`
  (`0600` permissions, symlinks rejected) or environment variables.
- Status, audit logs, errors, and MCP views NEVER echo `app_secret`, `encrypt_key`,
  or `verification_token`.
- Credentials are accepted only via local `configure()` / env vars, never via MCP tools.
- Optional `lark_oapi` dependency is imported lazily; when missing, status reports
  `status='dependency_missing'` and `sdk_installed=False` without crashing imports.
- Durable SQLite table `feishu_longconn_events` enforces strict `event_id` deduplication,
  inbound audit logging, and crash/restart recovery.
- Inbound Feishu card clicks verify `allowed_open_ids` (fail-closed), explicit action
  allowlist, and exact `expected_sha256` / binding hash before recording verified owner
  approval intent or invoking bounded domain callbacks. Free text NEVER executes
  arbitrary shell/tool commands and NEVER bypasses explicit confirmation gates.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import errno
import hmac
import importlib
import json
import os
from pathlib import Path
import re
import stat
import threading
import uuid

from research import canonical, digest

SCHEMA = 'feishu-longconn-v1'
CARD_SCHEMA = 'feishu-approval-card-v1'
CONFIG_FILENAME = 'feishu-app.json'

SECRET_FIELDS = frozenset({'app_secret', 'encrypt_key', 'verification_token'})
CONFIG_FIELDS = frozenset({
    'app_id',
    'app_secret',
    'encrypt_key',
    'verification_token',
    'allowed_open_ids',
    'enabled',
    'app_label',
})

DEFAULTS = {
    'app_id': '',
    'app_secret': '',
    'encrypt_key': '',
    'verification_token': '',
    'allowed_open_ids': [],
    'enabled': False,
    'app_label': '',
}

ENV_KEYS = {
    'app_id': ('FEISHU_APP_ID', 'COMMERCE_FEISHU_APP_ID'),
    'app_secret': ('FEISHU_APP_SECRET', 'COMMERCE_FEISHU_APP_SECRET'),
    'encrypt_key': ('FEISHU_ENCRYPT_KEY', 'COMMERCE_FEISHU_ENCRYPT_KEY'),
    'verification_token': ('FEISHU_VERIFICATION_TOKEN', 'COMMERCE_FEISHU_VERIFICATION_TOKEN'),
    'allowed_open_ids': ('FEISHU_ALLOWED_OPEN_IDS', 'COMMERCE_FEISHU_ALLOWED_OPEN_IDS'),
    'enabled': ('FEISHU_LONGCONN_ENABLED', 'COMMERCE_FEISHU_LONGCONN_ENABLED'),
    'app_label': ('FEISHU_APP_LABEL', 'COMMERCE_FEISHU_APP_LABEL'),
}

ALLOWED_CARD_ACTIONS = frozenset({
    'ack_alert',
    'price_guard_approve',
    'listing_review_ack',
})

ACTION_META = {
    'ack_alert': {
        'title': '经营告警已阅确认',
        'button': '确认已阅告警',
        'template': 'orange',
        'confirm_title': '确认已阅当前告警？',
        'confirm_text': '仅记录负责人已阅当前绑定版本的告警，不修改店铺状态或自动重试任务。',
        'boundary': '仅记录告警已阅；不执行店铺写操作，不自动关闭后续新告警。',
        'default_decision': 'alert_acknowledged',
    },
    'price_guard_approve': {
        'title': 'Ozon 底价锁审批请求',
        'button': '确认底价锁审批意图',
        'template': 'red',
        'confirm_title': '确认记录底价锁审批意图？',
        'confirm_text': '将核验操作人白名单与精确参数哈希；不绕过底价下限或幂等确认门禁。',
        'boundary': '仅记录已核验的负责人底价锁审批意图或调用受门禁处理器；未知传输结果绝不自动重发。',
        'default_decision': 'price_guard_approval_recorded',
    },
    'listing_review_ack': {
        'title': '上架提交负责人确认预览',
        'button': '确认负责人审阅预览',
        'template': 'blue',
        'confirm_title': '确认当前绑定版本的上架预览？',
        'confirm_text': '仅记录负责人对当前绑定哈希版本的预览确认；不会直接向平台发布商品。',
        'boundary': '仅记录负责人预览确认；不代表独立认证，也不直接触发平台商品发布。',
        'default_decision': 'listing_review_ack_recorded',
    },
}

READONLY_TEXT_COMMANDS = frozenset({'/status', '/help'})
MAX_ENVELOPE_BYTES = 65536
MAX_RESULT_BYTES = 16384
MAX_ALLOWED_OPEN_IDS = 200

_SHA256_RE = re.compile(r'^[a-f0-9]{64}$')
_SAFE_ID_RE = re.compile(r'^[A-Za-z0-9._:-]{3,128}$')
_EVENT_ID_RE = re.compile(r'^[A-Za-z0-9._:@/-]{1,160}$')
_CURRENCY_RE = re.compile(r'^[A-Z]{3}$')
_CONTROL_CHAR_RE = re.compile(r'[\x00-\x1f\x7f]')

READ_ONLY = frozenset({
    'commerce_feishu_longconn_status',
    'commerce_feishu_longconn_events',
    'commerce_feishu_longconn_card_preview',
})

TOOL_SPECS = (
    {
        'name': 'commerce_feishu_longconn_status',
        'description': '只读查看飞书自建应用 WebSocket 长连接状态、依赖安装情况、白名单数量与事件统计；绝不回显密钥或令牌',
        'read_only': True,
        'destructive': False,
        'open_world': False,
        'method': 'status',
        'input_schema': {
            'type': 'object',
            'properties': {},
            'required': [],
            'additionalProperties': False,
        },
    },
    {
        'name': 'commerce_feishu_longconn_events',
        'description': '只读查看飞书长连接入站事件与交互卡片审计轨迹（含去重、拒收与重启恢复记录）；不含敏感凭据',
        'read_only': True,
        'destructive': False,
        'open_world': False,
        'method': 'recent_events',
        'input_schema': {
            'type': 'object',
            'properties': {
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                'status': {
                    'type': 'string',
                    'enum': ['all', 'processing', 'processed', 'rejected', 'ignored', 'failed', 'interrupted'],
                },
            },
            'required': [],
            'additionalProperties': False,
        },
    },
    {
        'name': 'commerce_feishu_longconn_card_preview',
        'description': '生成带精确 SHA-256 绑定哈希的飞书交互审批卡片预览（告警已阅/Ozon 底价锁审批/上架负责人预览）；不发网不执行写操作',
        'read_only': True,
        'destructive': False,
        'open_world': False,
        'method': 'build_approval_card',
        'input_schema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': sorted(ALLOWED_CARD_ACTIONS)},
                'target': {'type': 'object'},
                'title': {'type': 'string', 'maxLength': 120},
                'summary': {'type': 'string', 'maxLength': 800},
                'expected_sha256': {'type': 'string', 'pattern': r'^[a-f0-9]{64}$'},
            },
            'required': ['action', 'target'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'commerce_feishu_longconn_toggle',
        'description': '经明确确认后启停已在本机私密配置的飞书 WebSocket 长连接；不接收任何凭据或密钥',
        'read_only': False,
        'destructive': False,
        'open_world': True,
        'method': 'toggle',
        'input_schema': {
            'type': 'object',
            'properties': {
                'operation': {'type': 'string', 'enum': ['start', 'stop']},
                'confirmed': {'type': 'boolean'},
            },
            'required': ['operation', 'confirmed'],
            'additionalProperties': False,
        },
    },
)


def definitions(schema, string):
    """Return service.TOOLS-compatible (name, description, input_schema) tuples."""
    out = []
    for spec in TOOL_SPECS:
        props = spec['input_schema']['properties']
        req = spec['input_schema']['required']
        out.append((spec['name'], spec['description'], schema(props, req)))
    return out


def now():
    return datetime.now(timezone.utc).isoformat()


def _parse_bool_env(raw):
    val = str(raw).strip().lower()
    if val in ('1', 'true', 'yes', 'on'):
        return True
    if val in ('0', 'false', 'no', 'off', ''):
        return False
    raise ValueError('invalid_feishu_enabled_env')


def _validate_secret_str(value, field, *, min_len=1, max_len=500):
    if not isinstance(value, str):
        raise ValueError('invalid_' + field)
    if _CONTROL_CHAR_RE.search(value):
        raise ValueError('invalid_' + field)
    if value and not (min_len <= len(value) <= max_len):
        raise ValueError('invalid_' + field)
    return value


def _validate_open_ids(items):
    if not isinstance(items, list):
        raise ValueError('invalid_allowed_open_ids')
    if len(items) > MAX_ALLOWED_OPEN_IDS:
        raise ValueError('invalid_allowed_open_ids')
    seen = set()
    cleaned = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError('invalid_allowed_open_ids')
        val = item.strip()
        if not val or not _SAFE_ID_RE.fullmatch(val):
            raise ValueError('invalid_allowed_open_ids')
        if val not in seen:
            seen.add(val)
            cleaned.append(val)
    return cleaned


def _validate_sha256(value, code='invalid_expected_sha256'):
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(code)
    return value


def _validate_decimal_str(value, field):
    if type(value) is bool or value is None:
        raise ValueError('invalid_' + field)
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ValueError('invalid_' + field) from None
    if not dec.is_finite():
        raise ValueError('invalid_' + field)
    return dec


def normalize_card_target(action, target):
    """Validate and normalize target fields for one allowlisted approval card action."""
    if action not in ALLOWED_CARD_ACTIONS:
        raise ValueError('disallowed_card_action')
    if not isinstance(target, dict) or not target:
        raise ValueError('invalid_card_target')

    def req_str(key, max_len=160):
        val = target.get(key)
        if not isinstance(val, str) or not val.strip() or len(val.strip()) > max_len or _CONTROL_CHAR_RE.search(val):
            raise ValueError('invalid_target_' + key)
        return val.strip()

    def opt_str(key, max_len=240):
        val = target.get(key)
        if val is None or val == '':
            return None
        if not isinstance(val, str) or len(val.strip()) > max_len or _CONTROL_CHAR_RE.search(val):
            raise ValueError('invalid_target_' + key)
        return val.strip()

    if action == 'ack_alert':
        allowed = {'alert_id', 'source_sha256', 'kind', 'severity', 'sku', 'order_id', 'store_label'}
        if set(target) - allowed:
            raise ValueError('invalid_card_target_fields')
        out = {
            'alert_id': req_str('alert_id', 120),
            'source_sha256': _validate_sha256(target.get('source_sha256'), 'invalid_target_source_sha256'),
        }
        for opt in ('kind', 'severity', 'sku', 'order_id', 'store_label'):
            val = opt_str(opt, 120)
            if val is not None:
                out[opt] = val
        return out

    if action == 'price_guard_approve':
        allowed = {
            'offer_id',
            'product_id',
            'price',
            'min_price',
            'old_price',
            'currency_code',
            'auto_action_enabled',
            'idempotency_key',
            'snapshot_sha256',
            'store_label',
        }
        if set(target) - allowed:
            raise ValueError('invalid_card_target_fields')
        offer_id = req_str('offer_id', 160)
        currency = req_str('currency_code', 8).upper()
        if not _CURRENCY_RE.fullmatch(currency):
            raise ValueError('invalid_target_currency_code')
        price_dec = _validate_decimal_str(target.get('price'), 'target_price')
        min_dec = _validate_decimal_str(target.get('min_price'), 'target_min_price')
        if min_dec <= 0 or price_dec < min_dec:
            raise ValueError('price_guard_price_below_floor')
        auto_action = str(target.get('auto_action_enabled') or 'DISABLED').strip().upper()
        if auto_action not in ('DISABLED', 'UNKNOWN'):
            raise ValueError('price_guard_auto_action_not_locked')
        out = {
            'offer_id': offer_id,
            'price': format(price_dec, 'f'),
            'min_price': format(min_dec, 'f'),
            'currency_code': currency,
            'auto_action_enabled': auto_action,
            'idempotency_key': req_str('idempotency_key', 160),
        }
        if target.get('product_id') is not None:
            pid = target['product_id']
            if type(pid) is not int or not (0 < pid <= 2**53 - 1):
                raise ValueError('invalid_target_product_id')
            out['product_id'] = pid
        if target.get('old_price') is not None and str(target.get('old_price')).strip():
            old_dec = _validate_decimal_str(target['old_price'], 'target_old_price')
            if old_dec < price_dec:
                raise ValueError('price_guard_old_price_below_price')
            out['old_price'] = format(old_dec, 'f')
        if target.get('snapshot_sha256') is not None:
            out['snapshot_sha256'] = _validate_sha256(target['snapshot_sha256'], 'invalid_target_snapshot_sha256')
        store_label = opt_str('store_label', 120)
        if store_label is not None:
            out['store_label'] = store_label
        return out

    if action == 'listing_review_ack':
        allowed = {
            'case_id',
            'platform',
            'store_ref',
            'market',
            'binding_sha256',
            'plan_id',
            'request_id',
            'review_sha256',
            'sku',
        }
        if set(target) - allowed:
            raise ValueError('invalid_card_target_fields')
        out = {
            'case_id': req_str('case_id', 120),
            'platform': req_str('platform', 40),
            'store_ref': req_str('store_ref', 120),
            'market': req_str('market', 32),
            'binding_sha256': _validate_sha256(target.get('binding_sha256'), 'invalid_target_binding_sha256'),
        }
        for opt in ('plan_id', 'request_id', 'sku'):
            val = opt_str(opt, 120)
            if val is not None:
                out[opt] = val
        if target.get('review_sha256') is not None and target.get('review_sha256') != '':
            out['review_sha256'] = _validate_sha256(target['review_sha256'], 'invalid_target_review_sha256')
        return out

    raise ValueError('disallowed_card_action')


def compute_binding_sha256(action, target, *, domain_sha256=None):
    """Deterministic SHA-256 binding over (schema, action, normalized target[, domain_sha256])."""
    normalized = normalize_card_target(action, target)
    body = {'schema': CARD_SCHEMA, 'action': action, 'target': normalized}
    if domain_sha256 is not None:
        body['domain_sha256'] = _validate_sha256(domain_sha256)
    return digest(canonical(body))


def build_approval_card(action, target, *, title='', summary='', expected_sha256=None, card_id=None):
    """Build a Feishu interactive approval card bound to exact target & SHA-256 digest."""
    normalized = normalize_card_target(action, target)
    meta = ACTION_META[action]
    if not isinstance(title, str) or len(title) > 120 or _CONTROL_CHAR_RE.search(title):
        raise ValueError('invalid_card_title')
    if not isinstance(summary, str) or len(summary) > 800 or _CONTROL_CHAR_RE.search(summary.replace('\n', '')):
        raise ValueError('invalid_card_summary')

    domain_sha = None
    if expected_sha256 is not None:
        domain_sha = _validate_sha256(expected_sha256)
        card_expected_sha = domain_sha
        card_binding_sha = compute_binding_sha256(action, normalized, domain_sha256=domain_sha)
    else:
        card_binding_sha = compute_binding_sha256(action, normalized)
        card_expected_sha = card_binding_sha

    resolved_card_id = card_id or ('fcard_' + uuid.uuid4().hex[:20])
    if not isinstance(resolved_card_id, str) or not _SAFE_ID_RE.fullmatch(resolved_card_id):
        raise ValueError('invalid_card_id')

    action_value = {
        'schema': CARD_SCHEMA,
        'card_id': resolved_card_id,
        'action': action,
        'target': normalized,
        'expected_sha256': card_expected_sha,
        'binding_sha256': card_binding_sha,
    }

    heading = title.strip() or meta['title']
    template_color = meta['template']
    if action == 'ack_alert' and normalized.get('severity') == 'P0':
        template_color = 'red'

    detail_lines = [f'**动作类型**：`{action}`']
    for key, value in sorted(normalized.items()):
        shown = f'{value[:16]}…' if key.endswith('_sha256') and isinstance(value, str) and len(value) > 20 else str(value)
        detail_lines.append(f'**{key}**：`{shown}`')
    detail_lines.append(f'**绑定摘要**：`{card_expected_sha[:16]}…`')
    if summary.strip():
        detail_lines.append('')
        detail_lines.append(summary.strip())

    card = {
        'config': {
            'wide_screen_mode': True,
            'update_multi': False,
        },
        'header': {
            'title': {'tag': 'plain_text', 'content': heading},
            'template': template_color,
        },
        'elements': [
            {
                'tag': 'markdown',
                'content': '\n'.join(detail_lines),
            },
            {'tag': 'hr'},
            {
                'tag': 'action',
                'actions': [
                    {
                        'tag': 'button',
                        'text': {'tag': 'plain_text', 'content': meta['button']},
                        'type': 'primary' if action != 'price_guard_approve' else 'danger',
                        'value': action_value,
                        'confirm': {
                            'title': {'tag': 'plain_text', 'content': meta['confirm_title']},
                            'text': {'tag': 'plain_text', 'content': meta['confirm_text']},
                        },
                    }
                ],
            },
            {
                'tag': 'note',
                'elements': [
                    {'tag': 'plain_text', 'content': meta['boundary']},
                ],
            },
        ],
    }

    return {
        'schema': CARD_SCHEMA,
        'card_id': resolved_card_id,
        'action': action,
        'expected_sha256': card_expected_sha,
        'binding_sha256': card_binding_sha,
        'target': normalized,
        'action_value': action_value,
        'card': card,
        'external_execution_allowed': False,
    }


def _redact_result(value, secrets_to_scrub):
    """Deep-copy JSON-compatible structure while stripping secret keys & scrubbing secret substrings."""
    secret_vals = [s for s in secrets_to_scrub if isinstance(s, str) and len(s) >= 6]

    def scrub_str(text):
        cleaned = text
        for secret in secret_vals:
            if secret in cleaned:
                cleaned = cleaned.replace(secret, '[REDACTED]')
        return cleaned

    def walk(obj, depth=0):
        if depth > 8:
            return '[TRUNCATED]'
        if obj is None or isinstance(obj, (bool, int, float)):
            return obj
        if isinstance(obj, str):
            return scrub_str(obj)[:2000]
        if isinstance(obj, dict):
            out = {}
            for k, v in obj.items():
                ks = str(k)
                kl = ks.lower()
                if kl in SECRET_FIELDS or any(tok in kl for tok in ('secret', 'token', 'password', 'encrypt_key', 'api_key')):
                    out[ks] = '[REDACTED]'
                else:
                    out[ks] = walk(v, depth + 1)
            return out
        if isinstance(obj, (list, tuple)):
            return [walk(item, depth + 1) for item in obj[:100]]
        return scrub_str(str(obj))[:500]

    cleaned = walk(value)
    encoded = canonical(cleaned)
    if len(encoded.encode('utf-8')) > MAX_RESULT_BYTES:
        return {'truncated': True, 'result_sha256': digest(encoded)}
    return cleaned


def _extract_event_id(envelope):
    if not isinstance(envelope, dict):
        return ''
    header = envelope.get('header') if isinstance(envelope.get('header'), dict) else {}
    event = envelope.get('event') if isinstance(envelope.get('event'), dict) else {}
    for candidate in (
        header.get('event_id'),
        envelope.get('event_id'),
        event.get('event_id'),
        envelope.get('uuid'),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ''


def _extract_event_type(envelope):
    header = envelope.get('header') if isinstance(envelope.get('header'), dict) else {}
    for candidate in (
        header.get('event_type'),
        envelope.get('event_type'),
        envelope.get('type'),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    event = envelope.get('event') if isinstance(envelope.get('event'), dict) else {}
    if isinstance(event.get('action'), dict) or isinstance(envelope.get('action'), dict):
        return 'card.action.trigger'
    if isinstance(event.get('message'), dict):
        return 'im.message.receive_v1'
    return ''


def _extract_token(envelope):
    header = envelope.get('header') if isinstance(envelope.get('header'), dict) else {}
    for candidate in (header.get('token'), envelope.get('token')):
        if isinstance(candidate, str):
            return candidate
    return ''


def _extract_open_id(payload):
    event = payload.get('event') if isinstance(payload.get('event'), dict) else {}
    operator = event.get('operator') if isinstance(event.get('operator'), dict) else payload.get('operator')
    if isinstance(operator, dict):
        if isinstance(operator.get('open_id'), str) and operator['open_id'].strip():
            return operator['open_id'].strip()
        user_id = operator.get('user_id')
        if isinstance(user_id, dict) and isinstance(user_id.get('open_id'), str):
            return user_id['open_id'].strip()
    sender = event.get('sender') if isinstance(event.get('sender'), dict) else payload.get('sender')
    if isinstance(sender, dict):
        sender_id = sender.get('sender_id')
        if isinstance(sender_id, dict) and isinstance(sender_id.get('open_id'), str):
            return sender_id['open_id'].strip()
        if isinstance(sender.get('open_id'), str):
            return sender['open_id'].strip()
    if isinstance(payload.get('open_id'), str):
        return payload['open_id'].strip()
    return ''


def _extract_card_action_value(payload):
    event = payload.get('event') if isinstance(payload.get('event'), dict) else {}
    action_obj = event.get('action') if isinstance(event.get('action'), dict) else payload.get('action')
    if not isinstance(action_obj, dict):
        return None
    val = action_obj.get('value')
    if isinstance(val, str):
        try:
            val = json.loads(val)
        except ValueError:
            return None
    return val if isinstance(val, dict) else None


def _extract_message_text(envelope):
    event = envelope.get('event') if isinstance(envelope.get('event'), dict) else {}
    message = event.get('message') if isinstance(event.get('message'), dict) else envelope.get('message')
    if not isinstance(message, dict):
        return '', ''
    msg_type = str(message.get('message_type') or message.get('msg_type') or 'text').strip()
    content = message.get('content', '')
    if isinstance(content, dict):
        return msg_type, str(content.get('text') or '')
    if isinstance(content, str):
        stripped = content.strip()
        if stripped.startswith('{'):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict) and isinstance(parsed.get('text'), str):
                    return msg_type, parsed['text']
            except ValueError:
                pass
        return msg_type, content
    return msg_type, ''


def _normalize_sdk_object(raw_data, lark_mod=None):
    if isinstance(raw_data, dict):
        return raw_data
    if lark_mod is not None:
        json_helper = getattr(lark_mod, 'JSON', None)
        marshal = getattr(json_helper, 'marshal', None)
        if callable(marshal):
            try:
                dumped = marshal(raw_data)
                parsed = json.loads(dumped)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
    out = {}
    for attr in ('schema', 'token', 'type', 'event_id', 'event_type', 'open_id', 'header', 'event', 'action', 'operator'):
        if hasattr(raw_data, attr):
            val = getattr(raw_data, attr)
            if isinstance(val, (dict, str, int, float, bool, list)) or val is None:
                out[attr] = val
            elif hasattr(val, '__dict__'):
                out[attr] = {k: v for k, v in vars(val).items() if not k.startswith('_')}
    return out


class FeishuLongConn:
    """Feishu self-built app WebSocket long-connection manager & safe approval router."""

    def __init__(
        self,
        core,
        state,
        *,
        handlers=None,
        hash_resolver=None,
        sdk_loader=None,
        ws_client_factory=None,
        environ=None,
        reconnect_delay=5.0,
    ):
        self.core = core
        self.state = Path(state)
        self.path = self.state / CONFIG_FILENAME
        self._environ = environ
        self._sdk_loader = sdk_loader
        self._ws_client_factory = ws_client_factory
        self._hash_resolver = hash_resolver
        self._reconnect_delay = max(0.05, float(reconnect_delay))

        self._handlers = {}
        if handlers is not None:
            if not isinstance(handlers, dict):
                raise ValueError('invalid_feishu_handlers')
            unknown = set(handlers) - ALLOWED_CARD_ACTIONS
            if unknown:
                raise ValueError('disallowed_card_action')
            for name, fn in handlers.items():
                if not callable(fn):
                    raise ValueError('invalid_feishu_handlers')
                self._handlers[name] = fn

        self._config_lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None
        self._client = None
        self._runtime_state = 'stopped'
        self._last_error = None
        self._started_at = None
        self._last_connected_at = None

        self._init_db()

    def _init_db(self):
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS feishu_longconn_events('
                'event_id TEXT PRIMARY KEY, '
                'event_type TEXT NOT NULL, '
                'action TEXT NOT NULL DEFAULT "", '
                'actor_open_id TEXT NOT NULL DEFAULT "", '
                'binding_sha256 TEXT NOT NULL DEFAULT "", '
                'payload_sha256 TEXT NOT NULL, '
                'status TEXT NOT NULL, '
                'decision TEXT NOT NULL DEFAULT "", '
                'result TEXT NOT NULL DEFAULT "{}", '
                'received_at TEXT NOT NULL, '
                'updated_at TEXT NOT NULL)'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_feishu_longconn_events_received '
                'ON feishu_longconn_events(received_at DESC)'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_feishu_longconn_events_status '
                'ON feishu_longconn_events(status)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS feishu_longconn_cards('
                'card_id TEXT PRIMARY KEY, '
                'action TEXT NOT NULL, '
                'expected_sha256 TEXT NOT NULL, '
                'binding_sha256 TEXT NOT NULL, '
                'target_sha256 TEXT NOT NULL, '
                'created_at TEXT NOT NULL)'
            )
            db.execute(
                "UPDATE feishu_longconn_events "
                "SET status='interrupted', decision='interrupted_on_restart', "
                "result=json_set(CASE WHEN json_valid(result) THEN result ELSE '{}' END, "
                "'$.recovered_on_restart', 1, '$.code', 'interrupted_on_restart'), "
                "updated_at=? "
                "WHERE status='processing'",
                (now(),),
            )

    def _env_map(self):
        return os.environ if self._environ is None else self._environ

    def _load_env_overrides(self):
        env = self._env_map()
        loaded = {}
        for field, names in ENV_KEYS.items():
            for env_name in names:
                if env_name in env and env[env_name] != '':
                    raw = env[env_name]
                    if field == 'allowed_open_ids':
                        parts = [item.strip() for item in raw.split(',') if item.strip()]
                        loaded[field] = _validate_open_ids(parts)
                    elif field == 'enabled':
                        loaded[field] = _parse_bool_env(raw)
                    elif field == 'app_id':
                        val = raw.strip()
                        if not _SAFE_ID_RE.fullmatch(val):
                            raise ValueError('invalid_app_id')
                        loaded[field] = val
                    elif field == 'app_label':
                        if len(raw) > 100 or _CONTROL_CHAR_RE.search(raw):
                            raise ValueError('invalid_app_label')
                        loaded[field] = raw.strip()
                    else:
                        loaded[field] = _validate_secret_str(
                            raw,
                            field,
                            min_len=8 if field == 'app_secret' else 1,
                            max_len=500,
                        )
                    break
        return loaded

    def _read_file_config(self):
        if not self.path.exists() and not self.path.is_symlink():
            return None
        if self.path.is_symlink():
            raise ValueError('private_config_must_not_be_symlink')
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        try:
            fd = os.open(self.path, flags)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError('private_config_must_not_be_symlink') from None
            raise
        try:
            with os.fdopen(fd, 'r', encoding='utf-8') as stream:
                data = json.load(stream)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError('invalid_feishu_config_file') from None
        if not isinstance(data, dict):
            raise ValueError('invalid_feishu_config_file')
        return data

    def _config_with_source(self):
        with self._config_lock:
            env_cfg = self._load_env_overrides()
            file_cfg = self._read_file_config()
            merged = dict(DEFAULTS)
            merged.update(env_cfg)
            used_env = bool(env_cfg)
            used_file = False
            if file_cfg is not None:
                used_file = True
                for key in CONFIG_FIELDS:
                    if key not in file_cfg:
                        continue
                    val = file_cfg[key]
                    if key == 'enabled':
                        if type(val) is not bool:
                            raise ValueError('invalid_feishu_config_file')
                        merged[key] = val
                    elif key == 'allowed_open_ids':
                        validated_ids = _validate_open_ids(val)
                        if validated_ids or not env_cfg.get('allowed_open_ids'):
                            merged[key] = validated_ids
                    elif isinstance(val, str):
                        if val != '' or key not in env_cfg:
                            merged[key] = val
                    else:
                        raise ValueError('invalid_feishu_config_file')
            source = 'mixed' if (used_env and used_file) else 'file' if used_file else 'env' if used_env else 'none'
            return merged, source

    def config(self):
        cfg, _ = self._config_with_source()
        return cfg

    def _save_file_config(self, value):
        if self.path.is_symlink():
            raise ValueError('private_config_must_not_be_symlink')
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.state.chmod(0o700)
        except OSError:
            pass
        tmp = self.path.with_name(f'.{CONFIG_FILENAME}.{uuid.uuid4().hex[:8]}.tmp')
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(tmp, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            tmp.chmod(0o600)
            os.replace(tmp, self.path)
            self.path.chmod(0o600)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def configure(self, values):
        """Validate and persist private Feishu app settings (`0600`). Local-only, never MCP."""
        if not isinstance(values, dict) or set(values) - CONFIG_FIELDS:
            raise ValueError('invalid_feishu_config_fields')
        with self._config_lock:
            existing_file = self._read_file_config() or {}
            env_cfg = self._load_env_overrides()
            old = {**DEFAULTS, **existing_file}
            new = dict(old)
            for key, val in values.items():
                if key in SECRET_FIELDS:
                    if val is None:
                        new[key] = ''
                    elif val == '':
                        new[key] = old.get(key, '')
                    else:
                        new[key] = _validate_secret_str(val, key, min_len=8 if key == 'app_secret' else 1, max_len=500)
                elif key == 'app_id':
                    if val is None or val == '':
                        new[key] = '' if val is None else old.get(key, '')
                    else:
                        if not isinstance(val, str) or not _SAFE_ID_RE.fullmatch(val.strip()):
                            raise ValueError('invalid_app_id')
                        new[key] = val.strip()
                elif key == 'app_label':
                    if not isinstance(val, str) or len(val) > 100 or _CONTROL_CHAR_RE.search(val):
                        raise ValueError('invalid_app_label')
                    new[key] = val.strip()
                elif key == 'allowed_open_ids':
                    new[key] = _validate_open_ids(val)
                elif key == 'enabled':
                    if type(val) is not bool:
                        raise ValueError('invalid_feishu_enabled')
                    new[key] = val

            effective_app_id = new.get('app_id') or env_cfg.get('app_id', '')
            effective_app_secret = new.get('app_secret') or env_cfg.get('app_secret', '')
            if new['enabled'] and (not effective_app_id or not effective_app_secret):
                raise ValueError('feishu_credentials_required')

            self._save_file_config(new)
        if not new['enabled']:
            self.stop()
        return self.status()

    def _load_sdk(self):
        if self._sdk_loader is not None:
            try:
                return self._sdk_loader()
            except ImportError:
                return None
        try:
            return importlib.import_module('lark_oapi')
        except ImportError:
            return None

    def sdk_installed(self):
        return self._load_sdk() is not None

    def _file_mode_octal(self):
        if not self.path.exists() or self.path.is_symlink():
            return None
        return oct(stat.S_IMODE(self.path.stat().st_mode))

    def _secret_values(self, cfg=None):
        cfg = cfg if cfg is not None else self.config()
        return [cfg.get(k, '') for k in SECRET_FIELDS if cfg.get(k)]

    def _sanitize_error(self, exc, cfg=None):
        code = f'ws_client_error:{type(exc).__name__}'
        for secret in self._secret_values(cfg):
            if secret and secret in code:
                code = 'ws_client_error'
        return code

    def status(self):
        """Return safe status view; NEVER echoes app_secret, encrypt_key, or tokens."""
        cfg, config_source = self._config_with_source()
        sdk_mod = self._load_sdk()
        sdk_ok = sdk_mod is not None
        configured = bool(cfg.get('app_id') and cfg.get('app_secret'))
        enabled = bool(cfg.get('enabled'))

        with self._lifecycle_lock:
            thread_alive = bool(self._thread and self._thread.is_alive())
            rt_state = self._runtime_state
            last_error = self._last_error
            started_at = self._started_at
            last_connected_at = self._last_connected_at

        if not sdk_ok:
            overall = 'dependency_missing'
        elif thread_alive:
            overall = rt_state if rt_state in ('connecting', 'connected', 'reconnecting', 'stopping') else 'connecting'
        elif not configured:
            overall = 'not_configured'
        elif not enabled:
            overall = 'disabled'
        elif last_error and rt_state == 'error':
            overall = 'error'
        else:
            overall = 'stopped'

        with self.core.db() as db:
            counts = {
                row[0]: row[1]
                for row in db.execute('SELECT status, COUNT(*) FROM feishu_longconn_events GROUP BY status')
            }
            total_events = sum(counts.values())
            last_row = db.execute(
                'SELECT event_id, event_type, action, status, decision, updated_at '
                'FROM feishu_longconn_events ORDER BY rowid DESC LIMIT 1'
            ).fetchone()

        return {
            'schema': SCHEMA,
            'status': overall,
            'sdk_installed': sdk_ok,
            'sdk_package': 'lark-oapi',
            'configured': configured,
            'enabled': enabled,
            'connected': bool(sdk_ok and thread_alive and rt_state == 'connected'),
            'thread_running': thread_alive,
            'runtime_state': rt_state,
            'config_source': config_source,
            'config_file_present': self.path.exists() and not self.path.is_symlink(),
            'config_file_mode': self._file_mode_octal(),
            'app_label': cfg.get('app_label', ''),
            'credentials_present': {
                'app_id': bool(cfg.get('app_id')),
                'app_secret': bool(cfg.get('app_secret')),
                'encrypt_key': bool(cfg.get('encrypt_key')),
                'verification_token': bool(cfg.get('verification_token')),
            },
            'allowlist_configured': bool(cfg.get('allowed_open_ids')),
            'allowed_open_ids_count': len(cfg.get('allowed_open_ids') or []),
            'supported_card_actions': sorted(ALLOWED_CARD_ACTIONS),
            'events_total': total_events,
            'event_counts': counts,
            'last_event': (
                {
                    'event_id': last_row[0],
                    'event_type': last_row[1],
                    'action': last_row[2],
                    'status': last_row[3],
                    'decision': last_row[4],
                    'updated_at': last_row[5],
                }
                if last_row
                else None
            ),
            'started_at': started_at,
            'last_connected_at': last_connected_at,
            'last_error': last_error,
            'install_hint': None if sdk_ok else 'Install optional package `lark-oapi` to enable Feishu WebSocket long-connection.',
            'external_execution_allowed': False,
        }

    def recent_events(self, limit=50, status='all'):
        if type(limit) is not int or not (1 <= limit <= 100):
            raise ValueError('invalid_events_limit')
        valid_statuses = ('all', 'processing', 'processed', 'rejected', 'ignored', 'failed', 'interrupted')
        if status not in valid_statuses:
            raise ValueError('invalid_events_status')
        with self.core.db() as db:
            if status == 'all':
                rows = db.execute(
                    'SELECT event_id, event_type, action, actor_open_id, binding_sha256, payload_sha256, '
                    'status, decision, result, received_at, updated_at '
                    'FROM feishu_longconn_events ORDER BY rowid DESC LIMIT ?',
                    (limit,),
                ).fetchall()
            else:
                rows = db.execute(
                    'SELECT event_id, event_type, action, actor_open_id, binding_sha256, payload_sha256, '
                    'status, decision, result, received_at, updated_at '
                    'FROM feishu_longconn_events WHERE status=? ORDER BY rowid DESC LIMIT ?',
                    (status, limit),
                ).fetchall()
        events = []
        for row in rows:
            events.append({
                'event_id': row[0],
                'event_type': row[1],
                'action': row[2],
                'actor_open_id': row[3],
                'binding_sha256': row[4],
                'payload_sha256': row[5],
                'status': row[6],
                'decision': row[7],
                'result': json.loads(row[8]) if row[8] else {},
                'received_at': row[9],
                'updated_at': row[10],
            })
        return {'schema': SCHEMA, 'events': events, 'total': len(events)}

    def build_approval_card(self, action, target, *, title='', summary='', expected_sha256=None, card_id=None, persist=True):
        """Build a Feishu approval card; persists its immutable binding hash when persist=True."""
        built = build_approval_card(
            action,
            target,
            title=title,
            summary=summary,
            expected_sha256=expected_sha256,
            card_id=card_id,
        )
        if persist:
            target_sha = compute_binding_sha256(built['action'], built['target'])
            record = (
                built['action'],
                built['expected_sha256'],
                built['binding_sha256'],
                target_sha,
            )
            with self.core.atomic(reuse=True) as db:
                prior = db.execute(
                    'SELECT action, expected_sha256, binding_sha256, target_sha256 '
                    'FROM feishu_longconn_cards WHERE card_id=?',
                    (built['card_id'],),
                ).fetchone()
                if prior is not None:
                    if prior != record:
                        raise ValueError('card_id_conflict')
                else:
                    db.execute(
                        'INSERT INTO feishu_longconn_cards VALUES (?,?,?,?,?,?)',
                        (built['card_id'], *record, now()),
                    )
        return built

    def _build_sdk_event_handler(self, lark_mod, cfg):
        builder_cls = getattr(lark_mod, 'EventDispatcherHandler', None)
        if builder_cls is None or not hasattr(builder_cls, 'builder'):
            return None
        builder = builder_cls.builder(cfg.get('encrypt_key', ''), cfg.get('verification_token', ''))

        def on_message(data):
            envelope = _normalize_sdk_object(data, lark_mod)
            if 'event_type' not in envelope and not (isinstance(envelope.get('header'), dict) and envelope['header'].get('event_type')):
                envelope['event_type'] = 'im.message.receive_v1'
            return self.handle_event(envelope)

        def on_card(data):
            payload = _normalize_sdk_object(data, lark_mod)
            result = self.handle_card_action(payload)
            return self._format_sdk_card_response(result, lark_mod)

        if hasattr(builder, 'register_p2_im_message_receive_v1'):
            builder = builder.register_p2_im_message_receive_v1(on_message)
        if hasattr(builder, 'register_p2_card_action_trigger'):
            builder = builder.register_p2_card_action_trigger(on_card)
        return builder.build()

    @staticmethod
    def _format_sdk_card_response(result, lark_mod):
        toast_type = 'success' if result.get('ok') else 'error'
        toast_text = result.get('message') or ('操作已确认记录' if result.get('ok') else f"已拒绝：{result.get('code', 'rejected')}")
        raw_resp = {'toast': {'type': toast_type, 'content': toast_text}}
        try:
            callback_mod = importlib.import_module('lark_oapi.event.callback.model.p2_card_action_trigger')
            resp_cls = getattr(callback_mod, 'P2CardActionTriggerResponse', None)
            if resp_cls is not None:
                return resp_cls(raw_resp)
        except Exception:
            pass
        return raw_resp

    @staticmethod
    def _close_client(client):
        for method_name in ('stop', 'close', '_disconnect'):
            fn = getattr(client, method_name, None)
            if callable(fn):
                try:
                    fn()
                    return
                except Exception:
                    pass

    def _create_ws_client(self, lark_mod, cfg, event_handler):
        if self._ws_client_factory is not None:
            return self._ws_client_factory(
                cfg['app_id'],
                cfg['app_secret'],
                event_handler=event_handler,
            )
        ws_mod = getattr(lark_mod, 'ws', None)
        client_cls = getattr(ws_mod, 'Client', None)
        if client_cls is None:
            raise RuntimeError('lark_oapi_ws_client_missing')
        kwargs = {'event_handler': event_handler}
        log_level = getattr(getattr(lark_mod, 'LogLevel', None), 'WARNING', None)
        if log_level is not None:
            kwargs['log_level'] = log_level
        return client_cls(cfg['app_id'], cfg['app_secret'], **kwargs)

    def start(self):
        """Start background WebSocket long-connection worker cleanly."""
        sdk_mod = self._load_sdk()
        if sdk_mod is None:
            return self.status()
        cfg = self.config()
        if not (cfg.get('app_id') and cfg.get('app_secret')):
            return self.status()
        if not cfg.get('enabled'):
            return self.status()

        with self._lifecycle_lock:
            if not (self._thread and self._thread.is_alive() and not self._stop_event.is_set()):
                stop_event = threading.Event()
                self._stop_event = stop_event
                self._last_error = None
                self._runtime_state = 'connecting'
                self._started_at = now()
                self._client = None
                thread = threading.Thread(
                    target=self._run_ws_loop,
                    args=(sdk_mod, dict(cfg), stop_event),
                    daemon=True,
                    name='commerce-feishu-longconn',
                )
                self._thread = thread
                thread.start()
        return self.status()

    def _run_ws_loop(self, sdk_mod, cfg, stop_event):
        backoff = self._reconnect_delay
        current = threading.current_thread()
        try:
            while not stop_event.is_set():
                client = None
                registered = False
                try:
                    dispatcher = self._build_sdk_event_handler(sdk_mod, cfg)
                    client = self._create_ws_client(sdk_mod, cfg, dispatcher)
                    with self._lifecycle_lock:
                        if stop_event.is_set() or self._thread is not current:
                            break
                        self._client = client
                        registered = True
                        self._runtime_state = 'connected'
                        self._last_connected_at = now()
                        self._last_error = None
                    client.start()
                    backoff = self._reconnect_delay
                    if stop_event.is_set():
                        break
                    with self._lifecycle_lock:
                        if self._thread is not current:
                            break
                        if self._client is client:
                            self._client = None
                        self._runtime_state = 'reconnecting'
                    stop_event.wait(backoff)
                except Exception as exc:
                    err_code = self._sanitize_error(exc, cfg)
                    with self._lifecycle_lock:
                        if self._thread is not current:
                            break
                        if self._client is client:
                            self._client = None
                        self._last_error = err_code
                        if stop_event.is_set():
                            break
                        self._runtime_state = 'reconnecting'
                    if stop_event.wait(backoff):
                        break
                    backoff = min(backoff * 2.0, 30.0)
                finally:
                    close_target = None
                    with self._lifecycle_lock:
                        if self._thread is current and client is not None and self._client is client:
                            self._client = None
                            if stop_event.is_set():
                                close_target = client
                        elif client is not None and not registered and (stop_event.is_set() or self._thread is not current):
                            close_target = client
                    if close_target is not None:
                        self._close_client(close_target)
        finally:
            try:
                self.core.close()
            except Exception:
                pass
            with self._lifecycle_lock:
                if self._thread is current:
                    self._client = None
                    if stop_event.is_set():
                        self._runtime_state = 'stopped'
                    elif self._last_error:
                        self._runtime_state = 'error'
                    else:
                        self._runtime_state = 'stopped'
                    self._thread = None

    def stop(self, timeout=3.0):
        """Signal background WebSocket thread to stop and join cleanly."""
        with self._lifecycle_lock:
            self._stop_event.set()
            client = self._client
            self._client = None
            thread = self._thread
            if thread and thread.is_alive():
                self._runtime_state = 'stopping'
        if client is not None:
            self._close_client(client)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        with self._lifecycle_lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None
                self._client = None
                self._runtime_state = 'stopped'
        return self.status()

    def toggle(self, *, operation, confirmed):
        if confirmed is not True:
            raise ValueError('feishu_longconn_confirmation_required')
        if operation == 'start':
            return self.start()
        if operation == 'stop':
            return self.stop()
        raise ValueError('invalid_feishu_toggle_operation')

    def invoke(self, name, args):
        """MCP-ready dispatcher for Wave 2 service.py wiring."""
        if not isinstance(args, dict):
            raise ValueError('invalid_arguments')
        if name == 'commerce_feishu_longconn_status':
            if args:
                raise ValueError('invalid_arguments')
            return self.status()
        if name == 'commerce_feishu_longconn_events':
            if set(args) - {'limit', 'status'}:
                raise ValueError('invalid_arguments')
            return self.recent_events(**args)
        if name == 'commerce_feishu_longconn_card_preview':
            allowed = {'action', 'target', 'title', 'summary', 'expected_sha256'}
            if 'action' not in args or 'target' not in args or set(args) - allowed:
                raise ValueError('invalid_arguments')
            # Read-only MCP preview must not write to SQLite.
            return self.build_approval_card(**args, persist=False)
        if name == 'commerce_feishu_longconn_toggle':
            if set(args) != {'operation', 'confirmed'}:
                raise ValueError('invalid_arguments')
            return self.toggle(**args)
        raise ValueError('unknown_tool')

    def _claim_event(self, event_id, event_type, action, actor_open_id, binding_sha256, payload_sha256):
        """Atomically insert event_id or return prior record for strict idempotency."""
        stamp = now()
        with self.core.atomic(reuse=True) as db:
            prior = db.execute(
                'SELECT event_type, action, actor_open_id, binding_sha256, payload_sha256, '
                'status, decision, result, received_at, updated_at '
                'FROM feishu_longconn_events WHERE event_id=?',
                (event_id,),
            ).fetchone()
            if prior is not None:
                prior_result = json.loads(prior[7]) if prior[7] else {}
                conflict = prior[4] != payload_sha256
                return False, {
                    'ok': False if conflict else bool(prior_result.get('ok', prior[5] == 'processed')),
                    'duplicate': True,
                    'payload_conflict': conflict,
                    'code': 'duplicate_event_payload_conflict' if conflict else 'duplicate_event_ignored',
                    'event_id': event_id,
                    'event_type': prior[0],
                    'action': prior[1],
                    'status': prior[5],
                    'decision': prior[6],
                    'prior_result': prior_result,
                    'received_at': prior[8],
                    'updated_at': prior[9],
                    'executed': False,
                    'external_execution_allowed': False,
                }
            db.execute(
                'INSERT INTO feishu_longconn_events('
                'event_id, event_type, action, actor_open_id, binding_sha256, payload_sha256, '
                'status, decision, result, received_at, updated_at) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (
                    event_id,
                    event_type,
                    action,
                    actor_open_id,
                    binding_sha256,
                    payload_sha256,
                    'processing',
                    '',
                    '{}',
                    stamp,
                    stamp,
                ),
            )
        return True, stamp

    def _finalize_event(self, event_id, *, status, decision, result, action=None, actor_open_id=None, binding_sha256=None, cfg=None):
        sanitized = _redact_result(result, self._secret_values(cfg))
        encoded = canonical(sanitized)
        stamp = now()
        with self.core.db() as db:
            db.execute(
                'UPDATE feishu_longconn_events '
                'SET status=?, decision=?, result=?, updated_at=?, '
                'action=COALESCE(?, action), actor_open_id=COALESCE(?, actor_open_id), '
                'binding_sha256=COALESCE(?, binding_sha256) '
                'WHERE event_id=?',
                (status, decision, encoded, stamp, action, actor_open_id, binding_sha256, event_id),
            )
        return sanitized

    def _verify_token(self, envelope, cfg):
        expected_token = cfg.get('verification_token', '')
        if not expected_token:
            return True
        provided = _extract_token(envelope)
        return bool(provided) and hmac.compare_digest(provided, expected_token)

    def _verify_actor_allowed(self, open_id, cfg):
        allowed = cfg.get('allowed_open_ids') or []
        if not allowed:
            return False, 'allowlist_not_configured'
        if not open_id:
            return False, 'missing_actor_open_id'
        if not any(hmac.compare_digest(open_id, item) for item in allowed):
            return False, 'unauthorized_open_id'
        return True, None

    def handle_card_action(self, payload, *, expected_sha256=None):
        """Verify allowlist, action allowlist, and exact binding SHA-256 before handling card click."""
        if not isinstance(payload, dict):
            raise ValueError('invalid_feishu_card_payload')
        raw_canonical = canonical(payload)
        if len(raw_canonical.encode('utf-8')) > MAX_ENVELOPE_BYTES:
            raise ValueError('feishu_payload_too_large')

        event_id = _extract_event_id(payload)
        if not event_id or not _EVENT_ID_RE.fullmatch(event_id):
            raise ValueError('invalid_feishu_event_id')

        actor_open_id = _extract_open_id(payload)
        action_value = _extract_card_action_value(payload)
        raw_action = str(action_value.get('action') or '') if isinstance(action_value, dict) else ''
        raw_expected_sha = str(action_value.get('expected_sha256') or '') if isinstance(action_value, dict) else ''

        # Exclude verification token from payload digest so token rotation doesn't affect body hash.
        payload_sha = digest(canonical({
            'event_id': event_id,
            'event_type': 'card.action.trigger',
            'actor_open_id': actor_open_id,
            'action_value': action_value,
        }))

        # Load & validate private config before claiming event_id so corrupt config
        # fails cleanly without stranding an event in status='processing'.
        cfg = self.config()

        claimed, info = self._claim_event(
            event_id,
            'card.action.trigger',
            raw_action[:64],
            actor_open_id[:128],
            raw_expected_sha[:64],
            payload_sha,
        )
        if not claimed:
            return info

        received_at = info

        def reject(code, message, *, decision=None):
            res = {
                'ok': False,
                'duplicate': False,
                'event_id': event_id,
                'event_type': 'card.action.trigger',
                'action': raw_action,
                'actor_open_id': actor_open_id,
                'status': 'rejected',
                'decision': decision or code,
                'code': code,
                'message': message,
                'executed': False,
                'external_execution_allowed': False,
            }
            return self._finalize_event(
                event_id,
                status='rejected',
                decision=decision or code,
                result=res,
                cfg=cfg,
            )

        if not self._verify_token(payload, cfg):
            return reject('invalid_verification_token', '飞书回调校验令牌不匹配，已拒绝。')

        allowed_ok, allow_err = self._verify_actor_allowed(actor_open_id, cfg)
        if not allowed_ok:
            return reject(allow_err, '当前操作人不在允许的负责人 open_id 白名单内，已拒绝。')

        if not isinstance(action_value, dict):
            return reject('invalid_card_action_value', '卡片动作载荷缺失或格式无效，已拒绝。')

        if raw_action not in ALLOWED_CARD_ACTIONS:
            return reject('disallowed_card_action', '卡片动作不在显式允许白名单内，已拒绝。')

        if not _SHA256_RE.fullmatch(raw_expected_sha):
            return reject('invalid_expected_sha256', '卡片缺少有效的 SHA-256 绑定摘要，已拒绝。')

        try:
            normalized_target = normalize_card_target(raw_action, action_value.get('target'))
        except ValueError as exc:
            return reject(str(exc), '卡片目标参数校验未通过，已拒绝。')

        computed_target_sha = compute_binding_sha256(raw_action, normalized_target)
        card_id = str(action_value.get('card_id') or '').strip()
        provided_binding_sha = action_value.get('binding_sha256')

        stored_card = None
        if card_id:
            with self.core.db() as db:
                stored_card = db.execute(
                    'SELECT action, expected_sha256, binding_sha256, target_sha256 '
                    'FROM feishu_longconn_cards WHERE card_id=?',
                    (card_id,),
                ).fetchone()

        if stored_card is not None:
            stored_action, stored_expected, stored_binding, stored_target_sha = stored_card
            if (
                stored_action != raw_action
                or not hmac.compare_digest(stored_expected, raw_expected_sha)
                or not hmac.compare_digest(stored_target_sha, computed_target_sha)
                or (
                    provided_binding_sha is not None
                    and (
                        not isinstance(provided_binding_sha, str)
                        or not hmac.compare_digest(stored_binding, provided_binding_sha)
                    )
                )
            ):
                return reject('binding_hash_mismatch', '卡片内容或绑定哈希与签发版本不一致，已拒绝。')
        else:
            # Fail closed unless at least one server-side authority verifies expected_sha256.
            has_external_authority = expected_sha256 is not None or self._hash_resolver is not None
            if not has_external_authority:
                return reject('unissued_card_rejected', '卡片未在服务端签发且缺少外部期望哈希校验，已拒绝。')
            if provided_binding_sha is None:
                if not hmac.compare_digest(raw_expected_sha, computed_target_sha):
                    return reject('binding_hash_mismatch', '缺少目标绑定哈希 binding_sha256，已拒绝。')
            else:
                if not isinstance(provided_binding_sha, str) or not _SHA256_RE.fullmatch(provided_binding_sha):
                    return reject('binding_hash_mismatch', '卡片绑定哈希格式无效，已拒绝。')
                expected_binding_with_domain = compute_binding_sha256(
                    raw_action,
                    normalized_target,
                    domain_sha256=None if hmac.compare_digest(raw_expected_sha, computed_target_sha) else raw_expected_sha,
                )
                if not hmac.compare_digest(provided_binding_sha, expected_binding_with_domain):
                    return reject('binding_hash_mismatch', '卡片目标参数已被篡改，哈希校验失败。')

        if expected_sha256 is not None:
            if not isinstance(expected_sha256, str) or not _SHA256_RE.fullmatch(expected_sha256):
                return reject('binding_hash_mismatch', '调用方提供的期望哈希无效，已拒绝。')
            if not hmac.compare_digest(raw_expected_sha, expected_sha256):
                return reject('binding_hash_mismatch', '卡片绑定哈希与当前版本不匹配，已拒绝。')

        if self._hash_resolver is not None:
            try:
                resolved_sha = self._hash_resolver(raw_action, dict(normalized_target))
            except Exception:
                return reject('binding_hash_resolver_failed', '无法核对当前领域对象哈希，已安全拒绝。')
            if not isinstance(resolved_sha, str) or not _SHA256_RE.fullmatch(resolved_sha):
                return reject('binding_hash_mismatch', '领域对象绑定哈希缺失或失效，已拒绝。')
            if not hmac.compare_digest(raw_expected_sha, resolved_sha):
                return reject('binding_hash_mismatch', '领域对象状态已变化，旧卡片哈希已失效。')

        meta = ACTION_META[raw_action]
        context = {
            'event_id': event_id,
            'card_id': card_id or None,
            'action': raw_action,
            'actor_open_id': actor_open_id,
            'expected_sha256': raw_expected_sha,
            'binding_sha256': computed_target_sha,
            'target': normalized_target,
            'verified_owner': True,
            'explicit_confirmation_required': True,
            'received_at': received_at,
        }

        handler = self._handlers.get(raw_action)
        handler_result = None
        handler_invoked = False
        if handler is not None:
            try:
                handler_result = handler(context)
                handler_invoked = True
            except Exception as exc:
                err_code = str(exc) if isinstance(exc, ValueError) else f'handler_error:{type(exc).__name__}'
                fail_res = {
                    'ok': False,
                    'duplicate': False,
                    'event_id': event_id,
                    'event_type': 'card.action.trigger',
                    'action': raw_action,
                    'actor_open_id': actor_open_id,
                    'expected_sha256': raw_expected_sha,
                    'status': 'failed',
                    'decision': 'handler_failed',
                    'code': err_code,
                    'message': '受门禁领域处理器拒绝或失败，未绕过确认门禁。',
                    'executed': False,
                    'external_execution_allowed': False,
                }
                return self._finalize_event(
                    event_id,
                    status='failed',
                    decision='handler_failed',
                    result=fail_res,
                    binding_sha256=raw_expected_sha,
                    cfg=cfg,
                )

        ok_result = {
            'ok': True,
            'duplicate': False,
            'event_id': event_id,
            'event_type': 'card.action.trigger',
            'action': raw_action,
            'card_id': card_id or None,
            'actor_open_id': actor_open_id,
            'expected_sha256': raw_expected_sha,
            'binding_sha256': computed_target_sha,
            'target': normalized_target,
            'status': 'processed',
            'decision': meta['default_decision'],
            'code': 'ok',
            'message': meta['boundary'],
            'handler_invoked': handler_invoked,
            'handler_result': handler_result,
            'executed': handler_invoked,
            'external_execution_allowed': False,
        }
        return self._finalize_event(
            event_id,
            status='processed',
            decision=meta['default_decision'],
            result=ok_result,
            action=raw_action,
            actor_open_id=actor_open_id,
            binding_sha256=raw_expected_sha,
            cfg=cfg,
        )

    def handle_event(self, envelope):
        """Deduplicate and route inbound Feishu events safely; never execute free-text commands."""
        if not isinstance(envelope, dict):
            raise ValueError('invalid_feishu_event')
        raw_canonical = canonical(envelope)
        if len(raw_canonical.encode('utf-8')) > MAX_ENVELOPE_BYTES:
            raise ValueError('feishu_payload_too_large')

        event_type = _extract_event_type(envelope)
        if event_type == 'card.action.trigger' or _extract_card_action_value(envelope) is not None:
            return self.handle_card_action(envelope)

        event_id = _extract_event_id(envelope)
        if not event_id or not _EVENT_ID_RE.fullmatch(event_id):
            raise ValueError('invalid_feishu_event_id')

        actor_open_id = _extract_open_id(envelope)
        msg_type, raw_text = _extract_message_text(envelope)
        text_sha = digest(raw_text) if raw_text else ''
        payload_sha = digest(canonical({
            'event_id': event_id,
            'event_type': event_type,
            'actor_open_id': actor_open_id,
            'msg_type': msg_type,
            'text_sha256': text_sha,
            'text_length': len(raw_text),
        }))

        cfg = self.config()

        claimed, info = self._claim_event(
            event_id,
            event_type or 'unknown',
            '',
            actor_open_id[:128],
            '',
            payload_sha,
        )
        if not claimed:
            return info

        if not self._verify_token(envelope, cfg):
            res = {
                'ok': False,
                'duplicate': False,
                'event_id': event_id,
                'event_type': event_type or 'unknown',
                'actor_open_id': actor_open_id,
                'status': 'rejected',
                'decision': 'invalid_verification_token',
                'code': 'invalid_verification_token',
                'message': '飞书事件校验令牌不匹配，已拒绝。',
                'executed': False,
                'external_execution_allowed': False,
            }
            return self._finalize_event(event_id, status='rejected', decision='invalid_verification_token', result=res, cfg=cfg)

        if event_type in ('im.message.receive_v1', 'message'):
            allowed_ok, allow_err = self._verify_actor_allowed(actor_open_id, cfg)
            if not allowed_ok:
                res = {
                    'ok': False,
                    'duplicate': False,
                    'event_id': event_id,
                    'event_type': event_type,
                    'actor_open_id': actor_open_id,
                    'status': 'rejected',
                    'decision': allow_err,
                    'code': allow_err,
                    'message': '发送者不在允许的负责人 open_id 白名单内，已拒绝。',
                    'message_sha256': text_sha,
                    'message_length': len(raw_text),
                    'executed': False,
                    'external_execution_allowed': False,
                }
                return self._finalize_event(event_id, status='rejected', decision=allow_err, result=res, cfg=cfg)

            normalized_cmd = raw_text.strip().lower()
            if msg_type == 'text' and normalized_cmd in READONLY_TEXT_COMMANDS:
                st = self.status()
                reply = (
                    f"飞书长连接状态：{st['status']}｜已配置：{st['configured']}｜事件数：{st['events_total']}。"
                    "审批操作仅支持绑定哈希的交互卡片，不执行自由文本指令。"
                    if normalized_cmd == '/status'
                    else "仅支持只读 /status 与 /help；审批与确认请使用绑定 SHA-256 的交互卡片，自由文本不会执行任何命令。"
                )
                res = {
                    'ok': True,
                    'duplicate': False,
                    'event_id': event_id,
                    'event_type': event_type,
                    'actor_open_id': actor_open_id,
                    'status': 'processed',
                    'decision': 'readonly_command_replied',
                    'code': 'ok',
                    'reply_text': reply,
                    'message_sha256': text_sha,
                    'message_length': len(raw_text),
                    'executed': False,
                    'external_execution_allowed': False,
                }
                return self._finalize_event(event_id, status='processed', decision='readonly_command_replied', result=res, cfg=cfg)

            # CRITICAL SAFETY INVARIANT: NEVER execute arbitrary shell/tool commands or
            # bypass confirmation gates from free text (including prompt-injection attempts).
            res = {
                'ok': False,
                'duplicate': False,
                'event_id': event_id,
                'event_type': event_type,
                'actor_open_id': actor_open_id,
                'status': 'rejected',
                'decision': 'free_text_command_refused',
                'code': 'free_text_execution_refused',
                'message': '自由文本不可执行命令、调用工具或绕过确认门禁；请使用已绑定哈希的交互审批卡片。',
                'message_sha256': text_sha,
                'message_length': len(raw_text),
                'executed': False,
                'external_execution_allowed': False,
            }
            return self._finalize_event(event_id, status='rejected', decision='free_text_command_refused', result=res, cfg=cfg)

        res = {
            'ok': False,
            'duplicate': False,
            'event_id': event_id,
            'event_type': event_type or 'unknown',
            'actor_open_id': actor_open_id,
            'status': 'ignored',
            'decision': 'unsupported_event_type',
            'code': 'unsupported_event_type',
            'message': '不支持的事件类型，已记录审计并忽略。',
            'executed': False,
            'external_execution_allowed': False,
        }
        return self._finalize_event(event_id, status='ignored', decision='unsupported_event_type', result=res, cfg=cfg)
