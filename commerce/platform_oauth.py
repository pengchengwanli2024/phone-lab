"""Private Platform OAuth auto-refresh vault for Amazon LWA, Mercado Libre, and TikTok Shop.

Security & concurrency invariants:
- Private credentials (`client_secret`, `refresh_token`, `access_token`) are stored ONLY in
  `<STATE>/platform-oauth-vault.json` (`0600` atomic `O_EXCL|O_NOFOLLOW` writes; symlinks rejected).
- SQLite table `platform_oauth_audit` and MCP tool `commerce_platform_oauth_status` NEVER store
  or echo plaintext tokens, secrets, raw client IDs, or host filesystem paths — only salted
  12-hex SHA-256 fingerprints and expiry/health metadata.
- Per-connection single-flight `threading.Lock` ensures N concurrent callers on one expiring
  connection trigger exactly 1 upstream token refresh without blocking other connections.
- Rotating `refresh_token` values (mandatory on Mercado Libre; supported on TikTok/Amazon) are
  persisted atomically before returning the refreshed access token.
- Fail-closed states (`expired`, `refresh_failed`, `revoked`) enforce bounded exponential backoff
  with no retry storms and zero automatic retries on deterministic revocation (`invalid_grant`).
- Credentials are configured strictly via local Python/setup APIs — never accepted over MCP.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time
from typing import Any, Callable, Mapping
import urllib.error
from urllib.parse import urlencode, urlsplit
import urllib.request
import uuid

from ozon_reader import NoRedirect

SCHEMA = 'commerce-platform-oauth-status-v1'
VAULT_SCHEMA = 'commerce-platform-oauth-vault-v1'
VAULT_FILENAME = 'platform-oauth-vault.json'
MAX_VAULT_BYTES = 2 * 1024 * 1024
MAX_HTTP_RESPONSE_BYTES = 256 * 1024
DEFAULT_HTTP_TIMEOUT_SECONDS = 15
DEFAULT_BASE_BACKOFF_SECONDS = 60
DEFAULT_MAX_BACKOFF_SECONDS = 3600

_CONN_ID_RE = re.compile(r'^[A-Za-z0-9._-]{2,120}$')
_MARKET_RE = re.compile(r'^[A-Z]{2}$')
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')

PLATFORMS: dict[str, dict[str, Any]] = {
    'amazon': {
        'id': 'amazon',
        'label': 'Amazon SP-API (LWA)',
        'token_url': 'https://api.amazon.com/auth/o2/token',
        'token_host': 'api.amazon.com',
        'token_method': 'POST',
        'default_access_ttl_seconds': 3600,
        'default_refresh_ahead_seconds': 300,
        'rotates_refresh_token': False,
        'auth_header': 'x-amz-access-token',
        'auth_scheme': None,
        'markets': ('US', 'CA', 'MX', 'DE', 'UK', 'FR', 'IT', 'ES', 'AE', 'SA'),
    },
    'mercado': {
        'id': 'mercado',
        'label': 'Mercado Libre OAuth',
        'token_url': 'https://api.mercadolibre.com/oauth/token',
        'token_host': 'api.mercadolibre.com',
        'token_method': 'POST',
        'default_access_ttl_seconds': 21600,
        'default_refresh_ahead_seconds': 900,
        'rotates_refresh_token': True,
        'auth_header': 'Authorization',
        'auth_scheme': 'Bearer',
        'markets': ('MX', 'BR', 'CL', 'CO', 'AR'),
    },
    'tiktok': {
        'id': 'tiktok',
        'label': 'TikTok Shop Open API',
        'token_url': 'https://auth.tiktok-shops.com/api/v2/token/refresh',
        'token_host': 'auth.tiktok-shops.com',
        'token_method': 'GET',
        'default_access_ttl_seconds': 86400,
        'default_refresh_ahead_seconds': 900,
        'rotates_refresh_token': False,
        'auth_header': 'x-tts-access-token',
        'auth_scheme': None,
        'markets': ('US', 'UK', 'DE', 'FR', 'IT', 'ES', 'IE', 'SA', 'AE'),
    },
}

ALLOWED_STATUSES = frozenset({
    'unconfigured',
    'valid',
    'expiring_soon',
    'expired',
    'refresh_failed',
    'revoked',
})

_REVOCATION_ERRORS = frozenset({
    'invalid_grant',
    'unauthorized_client',
    'invalid_client',
    'access_denied',
    'revoked',
    'invalid_refresh_token',
    'invalid_operator_user_id',
})

_TIKTOK_REVOCATION_CODES = frozenset({
    105002,
    105004,
    36004004,
    36004005,
    36004006,
    36009004,
})

READ_ONLY = frozenset({'commerce_platform_oauth_status'})

MCP_ANNOTATIONS: dict[str, dict[str, bool]] = {
    'commerce_platform_oauth_status': {
        'readOnlyHint': True,
        'destructiveHint': False,
        'openWorldHint': False,
    },
}

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_platform_oauth_status',
        'description': (
            '只读查看 Amazon LWA、Mercado Libre 与 TikTok Shop OAuth 凭据健康状态、到期时间、'
            '刷新轮换次数与脱敏指纹审计；绝不返回密钥或明文令牌，不写库不发网。'
        ),
        'read_only': True,
        'destructive': False,
        'open_world': False,
        'method': 'status',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'platform': {'type': 'string', 'enum': ['all', 'amazon', 'mercado', 'tiktok']},
                'connection_id': {'type': 'string', 'minLength': 1, 'maxLength': 120},
                'include_audit': {'type': 'boolean'},
            },
            'required': [],
            'additionalProperties': False,
        },
        'input_schema': {
            'type': 'object',
            'properties': {
                'platform': {'type': 'string', 'enum': ['all', 'amazon', 'mercado', 'tiktok']},
                'connection_id': {'type': 'string', 'minLength': 1, 'maxLength': 120},
                'include_audit': {'type': 'boolean'},
            },
            'required': [],
            'additionalProperties': False,
        },
        'annotations': dict(MCP_ANNOTATIONS['commerce_platform_oauth_status']),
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


def _reject_json_constant(token: str) -> None:
    raise ValueError('oauth_invalid_json')


def _ts_to_iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


MAX_UNIX_TIMESTAMP = 4_102_444_800.0  # 2100-01-01T00:00:00Z


def _parse_timestamp(value: Any, *, field: str) -> float | None:
    if value is None or value == '':
        return None
    if type(value) is bool:
        raise ValueError('oauth_invalid_' + field)
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or not (0 < value <= MAX_UNIX_TIMESTAMP):
            raise ValueError('oauth_invalid_' + field)
        return float(value)
    if isinstance(value, str):
        raw = value.strip()
        if not raw or _CONTROL_RE.search(raw):
            raise ValueError('oauth_invalid_' + field)
        try:
            dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
            if dt.tzinfo is None:
                raise ValueError()
            ts = dt.timestamp()
            if not (0 < ts <= MAX_UNIX_TIMESTAMP):
                raise ValueError()
            return ts
        except (ValueError, OverflowError):
            raise ValueError('oauth_invalid_' + field) from None
    raise ValueError('oauth_invalid_' + field)


def _validate_connection_id(connection_id: Any) -> str:
    if not isinstance(connection_id, str) or not _CONN_ID_RE.fullmatch(connection_id):
        raise ValueError('oauth_invalid_connection_id')
    return connection_id


def _validate_secret_value(value: Any, *, field: str, min_len: int = 6, max_len: int = 2000) -> str:
    if not isinstance(value, str) or _CONTROL_RE.search(value):
        raise ValueError('oauth_invalid_' + field)
    if not (min_len <= len(value) <= max_len):
        raise ValueError('oauth_invalid_' + field)
    return value


def _fingerprint(salt: str, secret_val: str) -> str:
    if not secret_val:
        return ''
    return hashlib.sha256(f'{salt}:{secret_val}'.encode('utf-8')).hexdigest()[:12]


def _default_https_transport(request: Mapping[str, Any]) -> dict[str, Any]:
    """Fail-closed HTTPS-only token refresh transport with no redirects and bounded response."""
    method = str(request.get('method') or 'POST').upper()
    url = str(request.get('url') or '')
    parsed = urlsplit(url)
    allowed_hosts = {spec['token_host'] for spec in PLATFORMS.values()}
    if parsed.scheme != 'https' or (parsed.hostname or '').lower() not in allowed_hosts or parsed.port not in (None, 443):
        raise ValueError('oauth_token_host_not_allowed')

    headers = dict(request.get('headers') or {})
    data = None
    final_url = url
    if method == 'POST':
        form = request.get('form') or {}
        data = urlencode(form).encode('utf-8')
        headers.setdefault('Content-Type', 'application/x-www-form-urlencoded')
    elif method == 'GET':
        params = request.get('params') or {}
        if params:
            final_url = url + ('&' if '?' in url else '?') + urlencode(params)
    else:
        raise ValueError('oauth_token_method_not_allowed')

    headers.setdefault('Accept', 'application/json')
    headers.setdefault('User-Agent', 'phone-lab-oauth-vault/0.1')
    req = urllib.request.Request(final_url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(req, timeout=DEFAULT_HTTP_TIMEOUT_SECONDS) as resp:
            raw = resp.read(MAX_HTTP_RESPONSE_BYTES + 1)
            if len(raw) > MAX_HTTP_RESPONSE_BYTES:
                raise ValueError('oauth_response_too_large')
            return {
                'status': int(resp.status),
                'body': raw,
                'headers': {k.lower(): v for k, v in resp.headers.items()},
            }
    except urllib.error.HTTPError as err:
        try:
            raw = err.read(MAX_HTTP_RESPONSE_BYTES + 1)
        except Exception:
            raw = b''
        finally:
            err.close()
        return {
            'status': int(err.code),
            'body': raw[:MAX_HTTP_RESPONSE_BYTES],
            'headers': {k.lower(): v for k, v in (err.headers.items() if err.headers else ())},
        }


def _parse_json_body(raw_body: Any) -> dict[str, Any]:
    if isinstance(raw_body, dict):
        return raw_body
    if isinstance(raw_body, (bytes, bytearray)):
        if len(raw_body) > MAX_HTTP_RESPONSE_BYTES:
            raise ValueError('oauth_response_too_large')
        text = raw_body.decode('utf-8')
    elif isinstance(raw_body, str):
        if len(raw_body.encode('utf-8')) > MAX_HTTP_RESPONSE_BYTES:
            raise ValueError('oauth_response_too_large')
        text = raw_body
    else:
        raise ValueError('oauth_invalid_response')
    parsed = json.loads(text, parse_constant=_reject_json_constant)
    if not isinstance(parsed, dict):
        raise ValueError('oauth_invalid_response')
    return parsed


def _parse_positive_ttl_or_epoch(value: Any, now_ts: float, *, max_ttl: int = 365 * 86400) -> float | None:
    if value is None or value == '':
        return None
    if type(value) is bool:
        raise ValueError('oauth_invalid_expiry')
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError('oauth_invalid_expiry') from None
    if not math.isfinite(num) or num <= 0:
        raise ValueError('oauth_invalid_expiry')
    # TikTok v2 returns unix epoch timestamps (>= 1e9); OAuth2 RFC 6749 returns relative TTL seconds.
    if num >= 1_000_000_000:
        if num > now_ts + 10 * 365 * 86400:
            raise ValueError('oauth_invalid_expiry')
        return num
    if num > max_ttl:
        raise ValueError('oauth_invalid_expiry')
    return now_ts + num


def _parse_retry_after_header(headers: Mapping[str, Any] | None, *, max_backoff: int) -> float | None:
    if not isinstance(headers, Mapping):
        return None
    val = None
    for k, v in headers.items():
        if isinstance(k, str) and k.lower() == 'retry-after':
            val = v
            break
    if val is None:
        return None
    try:
        secs = float(str(val).strip())
    except ValueError:
        return None
    if not math.isfinite(secs) or secs <= 0:
        return None
    return min(secs, float(max_backoff))


def _build_refresh_request(platform: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    spec = PLATFORMS[platform]
    if platform in ('amazon', 'mercado'):
        return {
            'platform': platform,
            'method': 'POST',
            'url': spec['token_url'],
            'headers': {'Content-Type': 'application/x-www-form-urlencoded'},
            'form': {
                'grant_type': 'refresh_token',
                'client_id': entry['client_id'],
                'client_secret': entry['client_secret'],
                'refresh_token': entry['refresh_token'],
            },
            'params': None,
        }
    if platform == 'tiktok':
        return {
            'platform': platform,
            'method': 'GET',
            'url': spec['token_url'],
            'headers': {},
            'form': None,
            'params': {
                'app_key': entry['client_id'],
                'app_secret': entry['client_secret'],
                'refresh_token': entry['refresh_token'],
                'grant_type': 'refresh_token',
            },
        }
    raise ValueError('oauth_unsupported_platform')


def _parse_refresh_response(platform: str, response: Mapping[str, Any], now_ts: float) -> dict[str, Any]:
    """Classify and parse upstream OAuth refresh response without echoing raw payloads."""
    if not isinstance(response, Mapping):
        return {'outcome': 'transient', 'error_code': 'oauth_invalid_response'}
    status_code = response.get('status')
    if type(status_code) is not int:
        return {'outcome': 'transient', 'error_code': 'oauth_invalid_response'}
    headers = response.get('headers') if isinstance(response.get('headers'), Mapping) else {}

    body: dict[str, Any] = {}
    parse_failed = False
    try:
        body = _parse_json_body(response.get('body'))
    except Exception:
        parse_failed = True

    if status_code != 200:
        err_token = str(body.get('error') or '').strip().lower()
        err_desc = str(body.get('error_description') or body.get('message') or '').strip().lower()
        if status_code in (400, 401, 403):
            if (
                err_token in _REVOCATION_ERRORS
                or 'invalid_grant' in err_desc
                or 'revoked' in err_desc
                or 'refresh token' in err_desc and ('invalid' in err_desc or 'expired' in err_desc)
                or status_code in (401, 403) and err_token not in ('temporarily_unavailable', 'rate_limit_exceeded')
            ):
                code = f'oauth_revoked:{err_token}' if err_token in _REVOCATION_ERRORS else f'oauth_revoked:http_{status_code}'
                return {'outcome': 'revoked', 'error_code': code}
        return {
            'outcome': 'transient',
            'error_code': f'oauth_http_{status_code}',
            'headers': headers,
        }

    if parse_failed:
        return {'outcome': 'transient', 'error_code': 'oauth_invalid_response', 'headers': headers}

    spec = PLATFORMS[platform]
    if platform == 'tiktok':
        code_val = body.get('code')
        if type(code_val) is not int:
            return {'outcome': 'transient', 'error_code': 'oauth_invalid_response'}
        if code_val != 0:
            msg = str(body.get('message') or '').lower()
            if code_val in _TIKTOK_REVOCATION_CODES or 'revok' in msg or ('refresh' in msg and ('invalid' in msg or 'expired' in msg)):
                return {'outcome': 'revoked', 'error_code': f'oauth_revoked:tiktok_{code_val}'}
            return {'outcome': 'transient', 'error_code': f'oauth_tiktok_code_{code_val}', 'headers': headers}
        data = body.get('data')
        if not isinstance(data, dict):
            return {'outcome': 'transient', 'error_code': 'oauth_invalid_response'}
        raw_access = data.get('access_token')
        raw_refresh = data.get('refresh_token')
        raw_access_exp = data.get('access_token_expire_in', data.get('expires_in'))
        raw_refresh_exp = data.get('refresh_token_expire_in')
    else:
        raw_access = body.get('access_token')
        raw_refresh = body.get('refresh_token')
        raw_access_exp = body.get('expires_in')
        raw_refresh_exp = body.get('refresh_token_expires_in')

    if not isinstance(raw_access, str) or not raw_access.strip() or len(raw_access) > 4000 or _CONTROL_RE.search(raw_access):
        return {'outcome': 'transient', 'error_code': 'oauth_missing_access_token'}

    rotated_refresh: str | None = None
    if raw_refresh is not None and raw_refresh != '':
        if not isinstance(raw_refresh, str) or not raw_refresh.strip() or len(raw_refresh) > 2000 or _CONTROL_RE.search(raw_refresh):
            return {'outcome': 'transient', 'error_code': 'oauth_invalid_rotated_refresh_token'}
        rotated_refresh = raw_refresh.strip()
    elif spec['rotates_refresh_token']:
        return {'outcome': 'transient', 'error_code': 'oauth_rotated_refresh_token_missing'}

    try:
        access_exp_ts = _parse_positive_ttl_or_epoch(raw_access_exp, now_ts)
        refresh_exp_ts = _parse_positive_ttl_or_epoch(raw_refresh_exp, now_ts)
    except ValueError:
        return {'outcome': 'transient', 'error_code': 'oauth_invalid_expiry'}

    if access_exp_ts is None:
        access_exp_ts = now_ts + spec['default_access_ttl_seconds']
    if access_exp_ts <= now_ts:
        return {'outcome': 'transient', 'error_code': 'oauth_invalid_expiry'}

    return {
        'outcome': 'ok',
        'access_token': raw_access.strip(),
        'rotated_refresh_token': rotated_refresh,
        'access_expires_ts': access_exp_ts,
        'refresh_expires_ts': refresh_exp_ts,
    }


class PlatformOAuthVault:
    """Private OAuth credential store with per-connection single-flight auto-refresh."""

    def __init__(
        self,
        core,
        state: str | Path,
        *,
        transport: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
        clock: Callable[[], float] | None = None,
        base_backoff_seconds: int = DEFAULT_BASE_BACKOFF_SECONDS,
        max_backoff_seconds: int = DEFAULT_MAX_BACKOFF_SECONDS,
    ):
        self.core = core
        self.state = Path(state)
        self.vault_path = self.state / VAULT_FILENAME
        self._transport = transport or _default_https_transport
        self._clock = clock or time.time
        self._base_backoff = max(1, int(base_backoff_seconds))
        self._max_backoff = max(self._base_backoff, int(max_backoff_seconds))

        # Strict lock hierarchy: per-connection lock -> _vault_lock -> core.db()
        self._conn_locks_guard = threading.Lock()
        self._conn_locks: dict[str, threading.Lock] = {}
        self._refresh_gens: dict[str, int] = {}
        self._vault_lock = threading.RLock()
        self._init_db()

    def _init_db(self) -> None:
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS platform_oauth_audit('
                'id INTEGER PRIMARY KEY AUTOINCREMENT, '
                'connection_id TEXT NOT NULL, '
                'platform TEXT NOT NULL, '
                'market TEXT NOT NULL, '
                'event_kind TEXT NOT NULL, '
                'status TEXT NOT NULL, '
                'access_token_fp TEXT NOT NULL DEFAULT "", '
                'refresh_token_fp TEXT NOT NULL DEFAULT "", '
                'rotation_count INTEGER NOT NULL DEFAULT 0, '
                'access_expires_at TEXT, '
                'refresh_expires_at TEXT, '
                'error_code TEXT NOT NULL DEFAULT "", '
                'retry_after TEXT, '
                'recorded_at TEXT NOT NULL)'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_platform_oauth_audit_conn '
                'ON platform_oauth_audit(connection_id, id DESC)'
            )

    def _now_ts(self) -> float:
        return float(self._clock())

    def _get_conn_lock(self, connection_id: str) -> threading.Lock:
        with self._conn_locks_guard:
            lock = self._conn_locks.get(connection_id)
            if lock is None:
                lock = threading.Lock()
                self._conn_locks[connection_id] = lock
            return lock

    def _read_vault_unlocked(self) -> dict[str, Any] | None:
        if not self.vault_path.exists() and not self.vault_path.is_symlink():
            return None
        if self.vault_path.is_symlink():
            raise ValueError('oauth_vault_symlink_rejected')
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        try:
            fd = os.open(self.vault_path, flags)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError('oauth_vault_symlink_rejected') from None
            if exc.errno == errno.ENOENT:
                return None
            raise ValueError('oauth_vault_unreadable') from None

        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_VAULT_BYTES:
                raise ValueError('oauth_vault_corrupt')
            with os.fdopen(fd, 'rb') as stream:
                fd = None
                raw_bytes = stream.read(MAX_VAULT_BYTES + 1)
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

        if len(raw_bytes) > MAX_VAULT_BYTES:
            raise ValueError('oauth_vault_corrupt')
        try:
            data = json.loads(raw_bytes.decode('utf-8'), parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            raise ValueError('oauth_vault_corrupt') from None

        if (
            not isinstance(data, dict)
            or data.get('schema') != VAULT_SCHEMA
            or not isinstance(data.get('vault_salt'), str)
            or len(data['vault_salt']) < 16
            or not isinstance(data.get('connections'), dict)
        ):
            raise ValueError('oauth_vault_corrupt')
        for cid, entry in data['connections'].items():
            if (
                not isinstance(cid, str)
                or not _CONN_ID_RE.fullmatch(cid)
                or not isinstance(entry, dict)
                or entry.get('connection_id') != cid
                or entry.get('platform') not in PLATFORMS
                or not isinstance(entry.get('market'), str)
                or entry['market'] not in PLATFORMS[entry['platform']]['markets']
            ):
                raise ValueError('oauth_vault_corrupt')
            st_val = entry.get('status')
            if st_val is not None and (type(st_val) is not str or st_val not in ALLOWED_STATUSES):
                raise ValueError('oauth_vault_corrupt')
            for str_key, max_len in (
                ('client_id', 200),
                ('client_secret', 500),
                ('refresh_token', 2000),
                ('access_token', 4000),
                ('label', 120),
                ('last_error_code', 160),
            ):
                sval = entry.get(str_key)
                if sval is not None and (type(sval) is not str or len(sval) > max_len or _CONTROL_RE.search(sval)):
                    raise ValueError('oauth_vault_corrupt')
            for ts_key in ('access_expires_ts', 'refresh_expires_ts', 'retry_after_ts', 'last_refreshed_ts', 'created_ts', 'updated_ts'):
                val = entry.get(ts_key)
                if val is not None and (type(val) is bool or not isinstance(val, (int, float)) or not math.isfinite(val) or not (0 < val <= MAX_UNIX_TIMESTAMP)):
                    raise ValueError('oauth_vault_corrupt')
            for int_key in ('rotation_count', 'failure_count', 'refresh_ahead_seconds'):
                val = entry.get(int_key)
                if val is not None and (type(val) is not int or val < 0):
                    raise ValueError('oauth_vault_corrupt')
        return data

    def _load_or_init_vault_unlocked(self) -> dict[str, Any]:
        existing = self._read_vault_unlocked()
        if existing is not None:
            return existing
        return {
            'schema': VAULT_SCHEMA,
            'vault_salt': secrets.token_hex(32),
            'connections': {},
        }

    def _write_vault_unlocked(self, vault: dict[str, Any]) -> None:
        if self.vault_path.is_symlink():
            raise ValueError('oauth_vault_symlink_rejected')
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.state.chmod(0o700)
        except OSError:
            pass
        tmp = self.vault_path.with_name(f'.{VAULT_FILENAME}.{uuid.uuid4().hex[:8]}.tmp')
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(tmp, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(vault, stream, ensure_ascii=False, indent=2, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(tmp, 0o600)
            if self.vault_path.is_symlink():
                raise ValueError('oauth_vault_symlink_rejected')
            os.replace(tmp, self.vault_path)
            os.chmod(self.vault_path, 0o600)
        finally:
            if tmp.exists() or tmp.is_symlink():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _record_audit(self, salt: str, entry: Mapping[str, Any], *, event_kind: str, effective_status: str, now_ts: float) -> None:
        """Persist strictly redacted metadata to SQLite — ZERO plaintext tokens or secrets."""
        with self.core.atomic(reuse=True) as db:
            db.execute(
                'INSERT INTO platform_oauth_audit('
                'connection_id, platform, market, event_kind, status, '
                'access_token_fp, refresh_token_fp, rotation_count, '
                'access_expires_at, refresh_expires_at, error_code, retry_after, recorded_at) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (
                    entry['connection_id'],
                    entry['platform'],
                    entry['market'],
                    event_kind,
                    effective_status,
                    _fingerprint(salt, entry.get('access_token', '')),
                    _fingerprint(salt, entry.get('refresh_token', '')),
                    int(entry.get('rotation_count') or 0),
                    _ts_to_iso(entry.get('access_expires_ts')),
                    _ts_to_iso(entry.get('refresh_expires_ts')),
                    str(entry.get('last_error_code') or ''),
                    _ts_to_iso(entry.get('retry_after_ts')),
                    _ts_to_iso(now_ts),
                ),
            )

    @staticmethod
    def _effective_status(entry: Mapping[str, Any], now_ts: float) -> str:
        stored_status = str(entry.get('status') or '')
        if stored_status == 'revoked':
            return 'revoked'
        if not (entry.get('client_id') and entry.get('client_secret') and entry.get('refresh_token')):
            return 'unconfigured'
        refresh_exp = entry.get('refresh_expires_ts')
        if refresh_exp is not None and now_ts >= float(refresh_exp):
            return 'expired'
        if stored_status == 'refresh_failed':
            return 'refresh_failed'
        access_tok = entry.get('access_token')
        access_exp = entry.get('access_expires_ts')
        if not access_tok or access_exp is None or now_ts >= float(access_exp):
            return 'expired'
        ahead = int(entry.get('refresh_ahead_seconds') or PLATFORMS[entry['platform']]['default_refresh_ahead_seconds'])
        if now_ts + ahead >= float(access_exp):
            return 'expiring_soon'
        return 'valid'

    def _project_connection(self, salt: str, entry: Mapping[str, Any], now_ts: float) -> dict[str, Any]:
        plat = entry['platform']
        spec = PLATFORMS[plat]
        eff = self._effective_status(entry, now_ts)
        access_exp = entry.get('access_expires_ts')
        refresh_exp = entry.get('refresh_expires_ts')
        retry_after = entry.get('retry_after_ts')

        access_in = int(math.floor(float(access_exp) - now_ts)) if access_exp is not None else None
        refresh_in = int(math.floor(float(refresh_exp) - now_ts)) if refresh_exp is not None else None
        retry_in = max(0, int(math.ceil(float(retry_after) - now_ts))) if retry_after is not None else 0
        reauth_needed = (
            eff in ('revoked', 'unconfigured')
            or (refresh_exp is not None and now_ts >= float(refresh_exp))
        )

        return {
            'connection_id': entry['connection_id'],
            'platform': plat,
            'platform_label': spec['label'],
            'market': entry['market'],
            'label': entry.get('label', ''),
            'status': eff,
            'credentials_present': {
                'client_id': bool(entry.get('client_id')),
                'client_secret': bool(entry.get('client_secret')),
                'refresh_token': bool(entry.get('refresh_token')),
                'access_token': bool(entry.get('access_token')),
            },
            'access_token_fingerprint': _fingerprint(salt, entry.get('access_token', '')),
            'refresh_token_fingerprint': _fingerprint(salt, entry.get('refresh_token', '')),
            'rotates_refresh_token': bool(spec['rotates_refresh_token']),
            'rotation_count': int(entry.get('rotation_count') or 0),
            'refresh_ahead_seconds': int(entry.get('refresh_ahead_seconds') or spec['default_refresh_ahead_seconds']),
            'access_expires_at': _ts_to_iso(access_exp),
            'access_expires_in_seconds': access_in,
            'refresh_expires_at': _ts_to_iso(refresh_exp),
            'refresh_expires_in_seconds': refresh_in,
            'last_refreshed_at': _ts_to_iso(entry.get('last_refreshed_ts')),
            'failure_count': int(entry.get('failure_count') or 0),
            'retry_after': _ts_to_iso(retry_after) if retry_in > 0 else None,
            'retry_after_seconds': retry_in,
            'last_error_code': str(entry.get('last_error_code') or ''),
            'reauthorization_required': reauth_needed,
            'updated_at': _ts_to_iso(entry.get('updated_ts')),
        }

    def configure_connection(
        self,
        connection_id: str,
        *,
        platform: str,
        market: str,
        client_id: str | None = None,
        client_secret: str | None = None,
        refresh_token: str | None = None,
        access_token: str | None = None,
        access_expires_at: float | str | None = None,
        refresh_expires_at: float | str | None = None,
        refresh_ahead_seconds: int | None = None,
        label: str = '',
    ) -> dict[str, Any]:
        """Store or rotate private OAuth connection credentials locally (`0600`). Never MCP."""
        cid = _validate_connection_id(connection_id)
        if not isinstance(platform, str) or platform.strip().lower() not in PLATFORMS:
            raise ValueError('oauth_unsupported_platform')
        plat = platform.strip().lower()
        spec = PLATFORMS[plat]

        if not isinstance(market, str) or not _MARKET_RE.fullmatch(market.strip().upper()):
            raise ValueError('oauth_invalid_market')
        mkt = market.strip().upper()
        if mkt not in spec['markets']:
            raise ValueError('oauth_unsupported_market')

        if not isinstance(label, str) or len(label) > 120 or _CONTROL_RE.search(label):
            raise ValueError('oauth_invalid_label')
        clean_label = label.strip()

        if refresh_ahead_seconds is not None:
            if type(refresh_ahead_seconds) is not int or not (10 <= refresh_ahead_seconds <= 7200):
                raise ValueError('oauth_invalid_refresh_ahead_seconds')
            ahead = refresh_ahead_seconds
        else:
            ahead = spec['default_refresh_ahead_seconds']

        access_exp_ts = _parse_timestamp(access_expires_at, field='access_expires_at')
        refresh_exp_ts = _parse_timestamp(refresh_expires_at, field='refresh_expires_at')

        conn_lock = self._get_conn_lock(cid)
        with conn_lock, self._vault_lock:
            now_ts = self._now_ts()
            vault = self._load_or_init_vault_unlocked()
            prior = vault['connections'].get(cid)
            if prior is not None and prior.get('platform') != plat:
                raise ValueError('oauth_platform_immutable')

            def resolve_secret(new_val: str | None, key: str, min_len: int, max_len: int) -> str:
                if new_val is None or new_val == '':
                    if prior and prior.get(key):
                        return str(prior[key])
                    raise ValueError('oauth_missing_' + key)
                return _validate_secret_value(new_val, field=key, min_len=min_len, max_len=max_len)

            final_client_id = resolve_secret(client_id, 'client_id', 2, 200)
            final_client_secret = resolve_secret(client_secret, 'client_secret', 6, 500)
            final_refresh_token = resolve_secret(refresh_token, 'refresh_token', 6, 2000)

            refresh_token_changed = prior is None or final_refresh_token != prior.get('refresh_token')
            creds_changed = prior is None or (
                final_client_id != prior.get('client_id')
                or final_client_secret != prior.get('client_secret')
                or refresh_token_changed
            )

            if access_token is None:
                if creds_changed:
                    final_access_token = ''
                    access_exp_ts = None
                else:
                    final_access_token = str(prior.get('access_token') or '') if prior else ''
                    if access_exp_ts is None and prior:
                        access_exp_ts = prior.get('access_expires_ts')
            elif access_token == '':
                final_access_token = ''
                access_exp_ts = None
            else:
                final_access_token = _validate_secret_value(access_token, field='access_token', min_len=6, max_len=4000)

            if refresh_expires_at is not None:
                final_refresh_exp_ts = refresh_exp_ts
            elif refresh_token_changed:
                final_refresh_exp_ts = None
            else:
                final_refresh_exp_ts = prior.get('refresh_expires_ts') if prior else None

            rotation_count = int(prior.get('rotation_count') or 0) if prior else 0
            if prior is not None and refresh_token_changed:
                rotation_count += 1

            entry = {
                'connection_id': cid,
                'platform': plat,
                'market': mkt,
                'label': clean_label if clean_label or prior is None else prior.get('label', ''),
                'client_id': final_client_id,
                'client_secret': final_client_secret,
                'refresh_token': final_refresh_token,
                'access_token': final_access_token,
                'access_expires_ts': access_exp_ts,
                'refresh_expires_ts': final_refresh_exp_ts,
                'refresh_ahead_seconds': ahead,
                'rotation_count': rotation_count,
                'status': 'valid' if creds_changed else (prior.get('status') if prior else 'valid'),
                'failure_count': 0 if creds_changed else int(prior.get('failure_count') or 0),
                'retry_after_ts': None if creds_changed else (prior.get('retry_after_ts') if prior else None),
                'last_error_code': '' if creds_changed else str(prior.get('last_error_code') or ''),
                'last_refreshed_ts': prior.get('last_refreshed_ts') if prior else None,
                'created_ts': prior.get('created_ts') if prior else now_ts,
                'updated_ts': now_ts,
            }
            eff = self._effective_status(entry, now_ts)
            if eff in ('valid', 'expiring_soon', 'expired'):
                entry['status'] = eff

            vault['connections'][cid] = entry
            self._write_vault_unlocked(vault)
            self._record_audit(
                vault['vault_salt'],
                entry,
                event_kind='configured' if prior is None else 'reauthorized',
                effective_status=eff,
                now_ts=now_ts,
            )
            return self._project_connection(vault['vault_salt'], entry, now_ts)

    def revoke_connection(self, connection_id: str, *, reason: str = 'operator_revoked') -> dict[str, Any]:
        """Mark a connection revoked locally and clear its cached access token."""
        cid = _validate_connection_id(connection_id)
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 80 or _CONTROL_RE.search(reason):
            raise ValueError('oauth_invalid_reason')
        clean_reason = reason.strip()

        conn_lock = self._get_conn_lock(cid)
        with conn_lock, self._vault_lock:
            now_ts = self._now_ts()
            vault = self._read_vault_unlocked()
            if vault is None or cid not in vault['connections']:
                raise ValueError('oauth_connection_not_found')
            entry = dict(vault['connections'][cid])
            entry['status'] = 'revoked'
            entry['access_token'] = ''
            entry['access_expires_ts'] = None
            entry['retry_after_ts'] = None
            entry['last_error_code'] = clean_reason
            entry['updated_ts'] = now_ts
            vault['connections'][cid] = entry
            self._write_vault_unlocked(vault)
            self._record_audit(
                vault['vault_salt'],
                entry,
                event_kind='manual_revoke',
                effective_status='revoked',
                now_ts=now_ts,
            )
            return self._project_connection(vault['vault_salt'], entry, now_ts)

    def get_access_token(self, connection_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
        """Return a valid access token grant, using per-connection single-flight refresh if needed."""
        cid = _validate_connection_id(connection_id)
        if type(force_refresh) is not bool:
            raise ValueError('oauth_invalid_force_refresh')

        # Fast path: valid non-expiring token without acquiring per-connection refresh lock.
        with self._vault_lock:
            now_ts = self._now_ts()
            seen_gen = self._refresh_gens.get(cid, 0)
            vault = self._read_vault_unlocked()
            if vault is None or cid not in vault['connections']:
                raise ValueError('oauth_connection_not_found')
            entry = vault['connections'][cid]
            eff = self._effective_status(entry, now_ts)
            if eff == 'revoked':
                raise ValueError('oauth_token_revoked')
            if eff == 'unconfigured':
                raise ValueError('oauth_connection_unconfigured')
            if not force_refresh and eff == 'valid':
                return self._make_grant(entry, refreshed=False)

        # Slow path: single-flight per-connection refresh lock.
        conn_lock = self._get_conn_lock(cid)
        with conn_lock:
            with self._vault_lock:
                now_ts = self._now_ts()
                vault = self._read_vault_unlocked()
                if vault is None or cid not in vault['connections']:
                    raise ValueError('oauth_connection_not_found')
                entry = dict(vault['connections'][cid])
                eff = self._effective_status(entry, now_ts)
                if eff == 'revoked':
                    raise ValueError('oauth_token_revoked')
                if eff == 'unconfigured':
                    raise ValueError('oauth_connection_unconfigured')
                coalesced = (
                    self._refresh_gens.get(cid, 0) > seen_gen
                    and eff in ('valid', 'expiring_soon')
                )
                if (not force_refresh and eff == 'valid') or coalesced:
                    # Another thread refreshed this connection while we waited (including short-TTL tokens).
                    return self._make_grant(entry, refreshed=False)

                refresh_exp = entry.get('refresh_expires_ts')
                if refresh_exp is not None and now_ts >= float(refresh_exp):
                    entry['status'] = 'expired'
                    entry['access_token'] = ''
                    entry['access_expires_ts'] = None
                    entry['last_error_code'] = 'oauth_refresh_token_expired'
                    entry['updated_ts'] = now_ts
                    vault['connections'][cid] = entry
                    self._write_vault_unlocked(vault)
                    self._record_audit(
                        vault['vault_salt'],
                        entry,
                        event_kind='refresh_expired',
                        effective_status='expired',
                        now_ts=now_ts,
                    )
                    raise ValueError('oauth_refresh_token_expired')

                retry_after = entry.get('retry_after_ts')
                if retry_after is not None and now_ts < float(retry_after):
                    raise ValueError('oauth_refresh_backoff')

                refresh_req = _build_refresh_request(entry['platform'], entry)
                plat = entry['platform']

            # Perform upstream HTTP refresh OUTSIDE _vault_lock so other connections never block.
            try:
                raw_resp = self._transport(refresh_req)
                parsed = _parse_refresh_response(plat, raw_resp, self._now_ts())
            except TimeoutError:
                parsed = {'outcome': 'transient', 'error_code': 'oauth_transport_timeout'}
            except Exception:
                # Never propagate or log raw transport exceptions (may contain secrets/URLs).
                parsed = {'outcome': 'transient', 'error_code': 'oauth_transport_error'}

            # Re-read latest vault under _vault_lock to avoid clobbering concurrent refreshes of other connections.
            with self._vault_lock:
                done_ts = self._now_ts()
                vault = self._read_vault_unlocked()
                if vault is None or cid not in vault['connections']:
                    raise ValueError('oauth_connection_not_found')
                current = dict(vault['connections'][cid])

                if parsed['outcome'] == 'ok':
                    current['access_token'] = parsed['access_token']
                    current['access_expires_ts'] = parsed['access_expires_ts']
                    rotated = False
                    if parsed['rotated_refresh_token'] is not None:
                        if parsed['rotated_refresh_token'] != current.get('refresh_token'):
                            current['rotation_count'] = int(current.get('rotation_count') or 0) + 1
                            rotated = True
                        current['refresh_token'] = parsed['rotated_refresh_token']
                    if parsed['refresh_expires_ts'] is not None:
                        current['refresh_expires_ts'] = parsed['refresh_expires_ts']
                    elif rotated:
                        current['refresh_expires_ts'] = None
                    current['status'] = 'valid'
                    current['failure_count'] = 0
                    current['retry_after_ts'] = None
                    current['last_error_code'] = ''
                    current['last_refreshed_ts'] = done_ts
                    current['updated_ts'] = done_ts
                    vault['connections'][cid] = current
                    self._write_vault_unlocked(vault)
                    self._refresh_gens[cid] = self._refresh_gens.get(cid, 0) + 1
                    self._record_audit(
                        vault['vault_salt'],
                        current,
                        event_kind='refresh_succeeded',
                        effective_status=self._effective_status(current, done_ts),
                        now_ts=done_ts,
                    )
                    return self._make_grant(current, refreshed=True)

                if parsed['outcome'] == 'revoked':
                    current['status'] = 'revoked'
                    current['access_token'] = ''
                    current['access_expires_ts'] = None
                    current['retry_after_ts'] = None
                    current['last_error_code'] = parsed['error_code']
                    current['updated_ts'] = done_ts
                    vault['connections'][cid] = current
                    self._write_vault_unlocked(vault)
                    self._record_audit(
                        vault['vault_salt'],
                        current,
                        event_kind='revoked',
                        effective_status='revoked',
                        now_ts=done_ts,
                    )
                    raise ValueError('oauth_token_revoked')

                failures = int(current.get('failure_count') or 0) + 1
                exp_delay = min(self._base_backoff * (2 ** min(failures - 1, 10)), self._max_backoff)
                hdr_delay = _parse_retry_after_header(parsed.get('headers'), max_backoff=self._max_backoff)
                delay = max(float(exp_delay), hdr_delay or 0.0)
                current['status'] = 'refresh_failed'
                current['failure_count'] = failures
                current['retry_after_ts'] = done_ts + delay
                current['last_error_code'] = parsed['error_code']
                # Fail closed: clear expired access_token so stale credentials cannot be reused.
                if current.get('access_expires_ts') is None or done_ts >= float(current['access_expires_ts']):
                    current['access_token'] = ''
                current['updated_ts'] = done_ts
                vault['connections'][cid] = current
                self._write_vault_unlocked(vault)
                self._record_audit(
                    vault['vault_salt'],
                    current,
                    event_kind='refresh_failed',
                    effective_status='refresh_failed',
                    now_ts=done_ts,
                )
                raise ValueError('oauth_refresh_failed')

    @staticmethod
    def _make_grant(entry: Mapping[str, Any], *, refreshed: bool) -> dict[str, Any]:
        spec = PLATFORMS[entry['platform']]
        return {
            'connection_id': entry['connection_id'],
            'platform': entry['platform'],
            'market': entry['market'],
            'access_token': entry['access_token'],
            'token_type': 'Bearer' if spec['auth_scheme'] == 'Bearer' else 'token',
            'auth_header': spec['auth_header'],
            'auth_scheme': spec['auth_scheme'],
            'expires_at': _ts_to_iso(entry.get('access_expires_ts')),
            'refreshed': refreshed,
        }

    def token_provider(self, connection_id: str) -> Callable[[], dict[str, Any]]:
        """Return a zero-arg callable for `marketplace_adapters` read-only request authorization."""
        cid = _validate_connection_id(connection_id)

        def _provide() -> dict[str, Any]:
            return self.get_access_token(cid)

        return _provide

    def _vault_mode_octal(self) -> str | None:
        if not self.vault_path.exists() or self.vault_path.is_symlink():
            return None
        return oct(stat.S_IMODE(os.lstat(self.vault_path).st_mode))

    def status(
        self,
        *,
        platform: str = 'all',
        connection_id: str | None = None,
        include_audit: bool = True,
    ) -> dict[str, Any]:
        """Read-only redacted status view (zero writes, zero network calls, zero secrets/paths)."""
        if type(platform) is not str:
            raise ValueError('oauth_unsupported_platform')
        plat_filter = platform.strip().lower()
        if plat_filter != 'all' and plat_filter not in PLATFORMS:
            raise ValueError('oauth_unsupported_platform')

        conn_filter = None
        if connection_id is not None:
            conn_filter = _validate_connection_id(connection_id)

        if type(include_audit) is not bool:
            raise ValueError('oauth_invalid_include_audit')

        with self._vault_lock:
            now_ts = self._now_ts()
            vault = self._read_vault_unlocked()
            vault_present = vault is not None
            vault_mode = self._vault_mode_octal()
            projected = []
            if vault is not None:
                salt = vault['vault_salt']
                for cid in sorted(vault['connections']):
                    entry = vault['connections'][cid]
                    if plat_filter != 'all' and entry.get('platform') != plat_filter:
                        continue
                    if conn_filter is not None and cid != conn_filter:
                        continue
                    projected.append(self._project_connection(salt, entry, now_ts))

        counts = {state: 0 for state in ('valid', 'expiring_soon', 'expired', 'refresh_failed', 'revoked', 'unconfigured')}
        for item in projected:
            st = item['status']
            if st in counts:
                counts[st] += 1
        needs_attention = counts['expiring_soon'] + counts['expired'] + counts['refresh_failed'] + counts['revoked'] + counts['unconfigured']

        recent_audit = []
        if include_audit:
            query = (
                'SELECT connection_id, platform, market, event_kind, status, '
                'access_token_fp, refresh_token_fp, rotation_count, error_code, retry_after, recorded_at '
                'FROM platform_oauth_audit'
            )
            clauses = []
            params: list[Any] = []
            if plat_filter != 'all':
                clauses.append('platform=?')
                params.append(plat_filter)
            if conn_filter is not None:
                clauses.append('connection_id=?')
                params.append(conn_filter)
            if clauses:
                query += ' WHERE ' + ' AND '.join(clauses)
            query += ' ORDER BY id DESC LIMIT 20'
            with self.core.db() as db:
                rows = db.execute(query, params).fetchall()
            for r in rows:
                recent_audit.append({
                    'connection_id': r[0],
                    'platform': r[1],
                    'market': r[2],
                    'event_kind': r[3],
                    'status': r[4],
                    'access_token_fingerprint': r[5],
                    'refresh_token_fingerprint': r[6],
                    'rotation_count': r[7],
                    'error_code': r[8],
                    'retry_after': r[9],
                    'recorded_at': r[10],
                })

        return {
            'schema': SCHEMA,
            'platform_filter': plat_filter,
            'connection_id_filter': conn_filter,
            'vault_present': vault_present,
            'vault_mode': vault_mode,
            'supported_platforms': [
                {
                    'id': spec['id'],
                    'label': spec['label'],
                    'default_access_ttl_seconds': spec['default_access_ttl_seconds'],
                    'default_refresh_ahead_seconds': spec['default_refresh_ahead_seconds'],
                    'rotates_refresh_token': spec['rotates_refresh_token'],
                    'markets': list(spec['markets']),
                }
                for spec in PLATFORMS.values()
            ],
            'summary': {
                'total': len(projected),
                **counts,
                'needs_attention': needs_attention,
            },
            'connections': projected,
            'recent_audit': recent_audit,
            'secrets_redacted': True,
            'read_only': True,
            'external_execution_allowed': False,
        }

    def invoke(self, name: str, args: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Wave 2 MCP/service dispatcher for read-only OAuth status."""
        payload = {} if args is None else args
        if type(payload) is not dict:
            raise ValueError('invalid_arguments')
        if name == 'commerce_platform_oauth_status':
            allowed = {'platform', 'connection_id', 'include_audit'}
            if set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.status(**payload)
        raise ValueError('unknown_tool')
