"""Local Chrome Companion capture reader and idempotent ProductEvidence import bridge.

Reads validated `phone-lab-companion-capture-v1` captures from `<STATE>/companion-captures/`,
verifies file safety (no symlinks, no path traversal, <=512 KiB) and cryptographic `capture_sha256`
integrity on every read, maps captures deterministically into `product_evidence` source payloads
with `review_state='unreviewed'`, and tracks durable idempotent imports in SQLite table
`companion_capture_imports`.
"""
from datetime import datetime, timezone
import errno
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
from urllib.parse import parse_qsl, urlsplit

from research import canonical, digest

SCHEMA = 'commerce-companion-bridge-v1'
CAPTURE_SCHEMA = 'phone-lab-companion-capture-v1'
CAPTURES_DIRNAME = 'companion-captures'
MAX_CAPTURE_BYTES = 512 * 1024
MAX_METADATA_VALUE_LEN = 200

ALLOWED_SITES = frozenset({'1688', 'ozon', 'amazon', 'mercado', 'analytics', 'generic'})
ALLOWED_KINDS = frozenset({'supplier', 'competitor', 'market', 'document'})
SITE_DEFAULT_KIND = {
    '1688': 'supplier',
    'ozon': 'competitor',
    'amazon': 'competitor',
    'mercado': 'competitor',
    'analytics': 'market',
    'generic': 'market',
}
ALLOWED_TOP_KEYS = frozenset({
    'schema',
    'site',
    'url',
    'title',
    'price_text',
    'images',
    'observed_at',
    'case_id',
    'metadata',
    'capture_sha256',
})
ALLOWED_METADATA_KEYS = frozenset({
    'item_id',
    'market',
    'currency',
    'merchant',
    'moq_text',
    'rating_text',
    'fulfillment_hint',
    'analytics_source',
    'analytics_summary',
    'sold_text',
})

_HOST_MARKET_MAP = (
    ('1688.com', 'CN'),
    ('ozon.ru', 'RU'),
    ('ozon.com', 'RU'),
    ('amazon.com.mx', 'MX'),
    ('amazon.co.uk', 'UK'),
    ('amazon.com', 'US'),
    ('amazon.ca', 'CA'),
    ('amazon.de', 'DE'),
    ('amazon.fr', 'FR'),
    ('amazon.it', 'IT'),
    ('amazon.es', 'ES'),
    ('amazon.ae', 'AE'),
    ('amazon.sa', 'SA'),
    ('mercadolibre.com.mx', 'MX'),
    ('mercadolivre.com.br', 'BR'),
    ('mercadolibre.cl', 'CL'),
    ('mercadolibre.com.co', 'CO'),
    ('mercadolibre.com.ar', 'AR'),
)

_SHA256_RE = re.compile(r'^[a-f0-9]{64}$')
_MARKET_RE = re.compile(r'^(?:[A-Z]{2}|GLOBAL)$')
_CURRENCY_RE = re.compile(r'^[A-Z]{3}$')
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]+')
_FORBIDDEN_KEY_RE = re.compile(
    r'(?i)(cookie|token|secret|password|passwd|\bauth\b|auth[_-]|authorization|session|bearer|api[_-]?key|credential|\bheaders?\b|auth_header)'
)
_PRIVATE_VALUE_RE = re.compile(
    r'(?i)(?:bearer\s+[a-z0-9._-]{12,}|(?<![a-z0-9])sk-[a-z0-9_-]{20,}|^\s*cookie\s*:)'
)
_EVIDENCE_QUERY_FORBIDDEN_RE = re.compile(
    r'(?i)(token|secret|password|passwd|api.?key|authorization|session|cookie)'
)

READ_ONLY = frozenset({
    'commerce_companion_captures_list',
    'commerce_companion_capture_get',
})

TOOL_SPECS = (
    {
        'name': 'commerce_companion_captures_list',
        'description': '只读列出本机 Chrome Companion 采集队列摘要及导入状态；校验每份采集 SHA-256，绝不暴露宿主机路径',
        'read_only': True,
        'destructive': False,
        'open_world': False,
        'method': 'list_captures',
        'input_schema': {
            'type': 'object',
            'properties': {
                'site': {
                    'type': 'string',
                    'enum': ['all', '1688', 'ozon', 'amazon', 'mercado', 'analytics', 'generic'],
                },
                'imported': {'type': 'boolean'},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
            },
            'required': [],
            'additionalProperties': False,
        },
    },
    {
        'name': 'commerce_companion_capture_get',
        'description': '按精确 64 位 SHA-256 只读查看单份 Chrome Companion 采集详情、导入历史与证据映射预览；不修改状态',
        'read_only': True,
        'destructive': False,
        'open_world': False,
        'method': 'get_capture',
        'input_schema': {
            'type': 'object',
            'properties': {
                'capture_sha256': {'type': 'string', 'pattern': r'^[a-f0-9]{64}$'},
            },
            'required': ['capture_sha256'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'commerce_companion_capture_import',
        'description': '经操作者明确发起，将已校验完整性的 Chrome Companion 采集幂等导入指定商品工作项证据（状态为待人工复核，不执行采购或上架）',
        'read_only': False,
        'destructive': False,
        'open_world': False,
        'method': 'import_to_evidence',
        'input_schema': {
            'type': 'object',
            'properties': {
                'capture_sha256': {'type': 'string', 'pattern': r'^[a-f0-9]{64}$'},
                'case_id': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'expected_dossier_sha256': {'type': 'string', 'pattern': r'^[a-f0-9]{64}$'},
                'idempotency_key': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'actor': {'type': 'string', 'minLength': 1, 'maxLength': 120},
                'kind': {'type': 'string', 'enum': ['supplier', 'competitor', 'market', 'document']},
                'market': {'type': 'string', 'pattern': r'^(?:[A-Z]{2}|GLOBAL)$'},
            },
            'required': ['capture_sha256', 'case_id', 'expected_dossier_sha256', 'idempotency_key'],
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


def _compute_capture_sha256(capture):
    body = {k: v for k, v in capture.items() if k != 'capture_sha256'}
    return hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    ).hexdigest()


def _parse_iso_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
        if dt.tzinfo is None:
            return None
        return dt.timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def _clean_text(value, max_len, *, required=False, error_code='companion_invalid_text'):
    if not isinstance(value, str) or _CONTROL_RE.search(value.replace('\n', ' ').replace('\t', ' ')):
        raise ValueError(error_code)
    cleaned = value.strip()
    if len(cleaned) > max_len or _PRIVATE_VALUE_RE.search(cleaned):
        raise ValueError(error_code)
    if required and not cleaned:
        raise ValueError(error_code)
    return cleaned


def _validate_sha256(value, code='companion_invalid_sha256'):
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(code)
    return value


def _reject_json_constant(token):
    raise ValueError('companion_capture_corrupt')


def _has_forbidden_url_parts(parsed, raw_url):
    if _PRIVATE_VALUE_RE.search(raw_url):
        return True
    if any(_FORBIDDEN_KEY_RE.search(k) or _EVIDENCE_QUERY_FORBIDDEN_RE.search(k) for k, _ in parse_qsl(parsed.query, keep_blank_values=True)):
        return True
    frag = parsed.fragment or ''
    if frag:
        frag_query = frag.split('?', 1)[1] if '?' in frag else frag
        if any(_FORBIDDEN_KEY_RE.search(k) or _EVIDENCE_QUERY_FORBIDDEN_RE.search(k) for k, _ in parse_qsl(frag_query, keep_blank_values=True)):
            return True
        if any(_FORBIDDEN_KEY_RE.search(k) or _EVIDENCE_QUERY_FORBIDDEN_RE.search(k) for k, _ in parse_qsl(frag, keep_blank_values=True)):
            return True
    return False


def _is_safe_evidence_https_url(value):
    if not isinstance(value, str):
        return False
    val = value.strip()
    if not val or len(val) > 2000 or _CONTROL_RE.search(val) or _PRIVATE_VALUE_RE.search(val):
        return False
    try:
        parsed = urlsplit(val)
        host = (parsed.hostname or '').lower()
        if parsed.scheme != 'https' or not host or parsed.username or parsed.password or parsed.port not in (None, 443):
            return False
        if host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
            return False
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            addr = None
        if addr is not None and not addr.is_global:
            return False
        if _has_forbidden_url_parts(parsed, val):
            return False
        return True
    except ValueError:
        return False


def _infer_market_from_url(url_value):
    try:
        host = (urlsplit(url_value).hostname or '').lower()
    except ValueError:
        return ''
    for suffix, code in _HOST_MARKET_MAP:
        if host == suffix or host.endswith('.' + suffix):
            return code
    return ''


def _resolve_evidence_platform(site, url_value):
    """Return a platform ID accepted by product_evidence.validate_source for this URL host."""
    try:
        host = (urlsplit(url_value).hostname or '').lower()
    except ValueError:
        return 'other'
    try:
        import product_evidence
        platforms = product_evidence.PLATFORMS
    except Exception:
        platforms = (
            {'id': '1688', 'hosts': ['1688.com']},
            {'id': 'ozon', 'hosts': ['ozon.ru', 'ozon.com']},
            {'id': 'amazon', 'hosts': ['amazon.com', 'amazon.co.uk', 'amazon.de']},
            {'id': 'mercado', 'hosts': ['mercadolibre.com', 'mercadolibre.com.mx', 'mercadolivre.com.br']},
            {'id': 'other', 'hosts': []},
        )
    for row in platforms:
        if row['id'] == site and row['hosts']:
            if any(host == h or host.endswith('.' + h) for h in row['hosts']):
                return site
    return 'other'


def _verify_capture_dict(raw):
    """Strictly validate capture structure, forbidden fields, and cryptographic capture_sha256."""
    if not isinstance(raw, dict) or raw.get('schema') != CAPTURE_SCHEMA:
        raise ValueError('companion_capture_invalid_schema')
    for key in raw:
        if not isinstance(key, str):
            raise ValueError('companion_capture_invalid_schema')
        if _FORBIDDEN_KEY_RE.search(key):
            raise ValueError('companion_capture_forbidden_field')
        if key not in ALLOWED_TOP_KEYS:
            raise ValueError('companion_capture_invalid_schema')

    stored_sha = raw.get('capture_sha256')
    if not isinstance(stored_sha, str) or not _SHA256_RE.fullmatch(stored_sha):
        raise ValueError('companion_capture_integrity_mismatch')

    expected_sha = _compute_capture_sha256(raw)
    if not hmac.compare_digest(stored_sha, expected_sha):
        raise ValueError('companion_capture_integrity_mismatch')

    url_val = raw.get('url')
    if not isinstance(url_val, str) or not url_val.strip() or len(url_val) > 2000 or _CONTROL_RE.search(url_val):
        raise ValueError('companion_capture_invalid_url')
    parsed = urlsplit(url_val)
    if parsed.scheme not in ('https', 'http') or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError('companion_capture_invalid_url')
    if _has_forbidden_url_parts(parsed, url_val):
        raise ValueError('companion_capture_forbidden_field')

    site = raw.get('site')
    if not isinstance(site, str) or site not in ALLOWED_SITES:
        raise ValueError('companion_capture_invalid_schema')

    for str_field, limit in (('title', 300), ('price_text', 120), ('observed_at', 64)):
        val = raw.get(str_field)
        if not isinstance(val, str) or len(val) > limit or _CONTROL_RE.search(val) or _PRIVATE_VALUE_RE.search(val):
            raise ValueError('companion_capture_invalid_schema')

    case_id = raw.get('case_id')
    if case_id is not None:
        if not isinstance(case_id, str) or len(case_id) > 120 or _CONTROL_RE.search(case_id):
            raise ValueError('companion_capture_invalid_schema')
        if _PRIVATE_VALUE_RE.search(case_id):
            raise ValueError('companion_capture_forbidden_field')

    images = raw.get('images')
    if not isinstance(images, list) or len(images) > 12:
        raise ValueError('companion_capture_invalid_schema')
    for img in images:
        if not isinstance(img, str) or len(img) > 2000 or _CONTROL_RE.search(img):
            raise ValueError('companion_capture_invalid_schema')
        pi = urlsplit(img)
        if pi.scheme != 'https' or not pi.netloc or pi.username or pi.password:
            raise ValueError('companion_capture_invalid_schema')
        if _has_forbidden_url_parts(pi, img):
            raise ValueError('companion_capture_forbidden_field')

    meta = raw.get('metadata')
    clean_meta = {}
    if meta is not None:
        if not isinstance(meta, dict):
            raise ValueError('companion_capture_invalid_schema')
        for mk, mv in meta.items():
            if not isinstance(mk, str) or _FORBIDDEN_KEY_RE.search(mk) or mk not in ALLOWED_METADATA_KEYS:
                raise ValueError('companion_capture_forbidden_field')
            if not isinstance(mv, str) or len(mv) > MAX_METADATA_VALUE_LEN or _CONTROL_RE.search(mv) or _PRIVATE_VALUE_RE.search(mv):
                raise ValueError('companion_capture_invalid_schema')
            clean_meta[mk] = mv

    return {
        'schema': CAPTURE_SCHEMA,
        'capture_sha256': stored_sha,
        'site': site,
        'url': url_val,
        'title': raw['title'],
        'price_text': raw['price_text'],
        'images': list(images),
        'observed_at': raw['observed_at'],
        'case_id': case_id,
        'metadata': clean_meta,
    }


def build_evidence_payload_from_capture(capture, *, kind=None, market=None):
    """Deterministically map a verified capture dict into a product_evidence source payload."""
    if not isinstance(capture, dict):
        raise ValueError('companion_capture_invalid_schema')
    cap = _verify_capture_dict({
        **{k: v for k, v in capture.items() if k != 'metadata'},
        **({'metadata': capture['metadata']} if capture.get('metadata') else {}),
    })
    site = cap['site']
    meta = cap['metadata']

    resolved_kind = SITE_DEFAULT_KIND[site] if kind is None else kind
    if not isinstance(resolved_kind, str) or resolved_kind not in ALLOWED_KINDS:
        raise ValueError('companion_invalid_evidence_kind')

    if market is not None and market != '':
        if not isinstance(market, str) or not _MARKET_RE.fullmatch(market.strip().upper()):
            raise ValueError('companion_invalid_market')
        resolved_market = market.strip().upper()
    else:
        meta_market = str(meta.get('market') or '').strip().upper()
        inferred = _infer_market_from_url(cap['url'])
        if _MARKET_RE.fullmatch(meta_market):
            resolved_market = meta_market
        elif _MARKET_RE.fullmatch(inferred):
            resolved_market = inferred
        elif resolved_kind in ('competitor', 'market'):
            resolved_market = 'GLOBAL'
        else:
            resolved_market = ''

    if not _is_safe_evidence_https_url(cap['url']):
        raise ValueError('companion_evidence_url_unsafe')

    observed_ts = _parse_iso_timestamp(cap['observed_at'])
    if observed_ts is None:
        raise ValueError('companion_invalid_observed_at')
    if observed_ts > datetime.now(timezone.utc).timestamp() + 300:
        raise ValueError('companion_future_observed_at')

    host = (urlsplit(cap['url']).hostname or '').lower()
    platform = _resolve_evidence_platform(site, cap['url'])

    merchant = meta.get('merchant', '').strip()
    if resolved_kind == 'competitor' and not merchant:
        merchant = f'未提取商家（{host}）'

    label = cap['title'].strip() or f'{site} capture {cap["capture_sha256"][:12]}'
    model = meta.get('item_id', '')
    variant = meta.get('fulfillment_hint', '')

    note_lines = [
        'Chrome Companion 采集来源（待人工核对，未独立验证）',
        f'capture_sha256: {cap["capture_sha256"]}',
        f'site: {site}',
    ]
    if cap['price_text']:
        note_lines.append(f'price_text: {cap["price_text"]}')
    for key in (
        'item_id',
        'market',
        'currency',
        'merchant',
        'moq_text',
        'rating_text',
        'sold_text',
        'fulfillment_hint',
        'analytics_source',
        'analytics_summary',
    ):
        if meta.get(key):
            note_lines.append(f'{key}: {meta[key]}')
    notes = '\n'.join(note_lines)[:5000]

    image_role = 'document' if resolved_kind == 'market' else 'original'
    images = []
    for idx, img_url in enumerate(cap['images']):
        if _is_safe_evidence_https_url(img_url):
            images.append({
                'url': img_url,
                'media_id': '',
                'label': f'Chrome Companion 采集图 #{idx + 1}',
                'role': image_role,
            })
        if len(images) >= 12:
            break

    metrics = {}
    if resolved_kind != 'supplier':
        cur = str(meta.get('currency') or '').strip().upper()
        if _CURRENCY_RE.fullmatch(cur):
            metrics['currency'] = cur

    return {
        'kind': resolved_kind,
        'platform': platform,
        'market': resolved_market,
        'merchant': merchant,
        'label': label[:1000],
        'url': cap['url'],
        'model': model[:1000],
        'variant': variant[:1000],
        'observed_at': cap['observed_at'],
        'valid_until': '',
        'review_state': 'unreviewed',
        'verification_note': '',
        'rights_status': 'unknown',
        'rights_evidence': '',
        'notes': notes,
        'quote_ids': [],
        'images': images,
        'metrics': metrics,
        'archived': False,
    }


class ChromeCompanionBridge:
    """Verified reader and idempotent ProductEvidence importer for Chrome Companion captures."""

    def __init__(self, core, state, *, saver=None):
        self.core = core
        self.state = Path(state)
        self.captures_dir = self.state / CAPTURES_DIRNAME
        self._saver = saver
        self._import_lock = threading.Lock()
        self._init_db()

    def _init_db(self):
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS companion_capture_imports('
                'capture_sha256 TEXT NOT NULL, '
                'case_id TEXT NOT NULL, '
                'entry_id TEXT NOT NULL, '
                'entry_revision INTEGER NOT NULL DEFAULT 1, '
                'entry_sha256 TEXT NOT NULL DEFAULT "", '
                'idempotency_key TEXT NOT NULL, '
                'request_sha256 TEXT NOT NULL, '
                'kind TEXT NOT NULL, '
                'market TEXT NOT NULL DEFAULT "", '
                'actor TEXT NOT NULL, '
                'imported_at TEXT NOT NULL, '
                'PRIMARY KEY(capture_sha256, case_id), '
                'UNIQUE(case_id, idempotency_key))'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_companion_imports_case '
                'ON companion_capture_imports(case_id, imported_at DESC)'
            )

    def _ensure_safe_dir(self):
        if self.captures_dir.is_symlink():
            raise ValueError('companion_captures_symlink_rejected')
        if not self.captures_dir.exists():
            return None
        if not self.captures_dir.is_dir():
            raise ValueError('companion_captures_invalid_dir')
        return self.captures_dir.resolve()

    def _read_capture_file(self, path, resolved_dir):
        if path.is_symlink():
            raise ValueError('companion_capture_symlink_rejected')
        try:
            if path.parent.resolve() != resolved_dir:
                raise ValueError('companion_capture_path_outside_dir')
        except OSError:
            raise ValueError('companion_capture_path_outside_dir') from None

        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        try:
            fd = os.open(path, flags)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError('companion_capture_symlink_rejected') from None
            if exc.errno == errno.ENOENT:
                raise ValueError('companion_capture_not_found') from None
            raise ValueError('companion_capture_read_failed') from None

        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError('companion_capture_invalid_file')
            if st.st_size > MAX_CAPTURE_BYTES:
                raise ValueError('companion_capture_too_large')
            mtime = st.st_mtime
            with os.fdopen(fd, 'rb') as stream:
                fd = None
                raw_bytes = stream.read(MAX_CAPTURE_BYTES + 1)
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

        if len(raw_bytes) > MAX_CAPTURE_BYTES:
            raise ValueError('companion_capture_too_large')
        try:
            parsed = json.loads(raw_bytes.decode('utf-8'), parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            raise ValueError('companion_capture_corrupt') from None

        verified = _verify_capture_dict(parsed)
        return verified, mtime

    def _imports_by_capture(self, capture_sha256=None):
        with self.core.db() as db:
            if capture_sha256 is not None:
                rows = db.execute(
                    'SELECT capture_sha256, case_id, entry_id, entry_revision, entry_sha256, '
                    'idempotency_key, kind, market, actor, imported_at '
                    'FROM companion_capture_imports WHERE capture_sha256=? ORDER BY imported_at DESC',
                    (capture_sha256,),
                ).fetchall()
            else:
                rows = db.execute(
                    'SELECT capture_sha256, case_id, entry_id, entry_revision, entry_sha256, '
                    'idempotency_key, kind, market, actor, imported_at '
                    'FROM companion_capture_imports ORDER BY imported_at DESC'
                ).fetchall()
        grouped = {}
        for row in rows:
            grouped.setdefault(row[0], []).append({
                'capture_sha256': row[0],
                'case_id': row[1],
                'entry_id': row[2],
                'entry_revision': row[3],
                'entry_sha256': row[4],
                'idempotency_key': row[5],
                'kind': row[6],
                'market': row[7],
                'actor': row[8],
                'imported_at': row[9],
            })
        return grouped

    def list_captures(self, site=None, imported=None, limit=50):
        """List verified captures newest-first; never exposes host filesystem paths."""
        if site is not None and site != '' and site != 'all':
            if not isinstance(site, str) or site not in ALLOWED_SITES:
                raise ValueError('companion_invalid_site')
            site_filter = site
        else:
            site_filter = None

        if imported is not None and type(imported) is not bool:
            raise ValueError('companion_invalid_imported_filter')
        if type(limit) is not int or not (1 <= limit <= 100):
            raise ValueError('companion_invalid_limit')

        resolved_dir = self._ensure_safe_dir()
        if resolved_dir is None:
            return {
                'schema': SCHEMA,
                'captures': [],
                'total': 0,
                'returned': 0,
                'skipped_invalid_count': 0,
                'skipped_reasons': {},
                'site_filter': site_filter or 'all',
                'imported_filter': imported,
                'supported_sites': sorted(ALLOWED_SITES),
                'external_execution_allowed': False,
            }

        loaded = {}
        skipped_reasons = {}
        skipped_count = 0

        for child in self.captures_dir.iterdir():
            if not child.name.endswith('.json') or child.name.startswith('.'):
                continue
            try:
                cap, mtime = self._read_capture_file(child, resolved_dir)
            except ValueError as exc:
                skipped_count += 1
                reason = str(exc)
                skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1
                continue
            sha = cap['capture_sha256']
            obs_ts = _parse_iso_timestamp(cap['observed_at']) or 0.0
            sort_key = (obs_ts, mtime, sha)
            if sha not in loaded or sort_key > loaded[sha][0]:
                loaded[sha] = (sort_key, cap)

        imports_map = self._imports_by_capture()
        items = []
        for sort_key, cap in sorted(loaded.values(), key=lambda pair: pair[0], reverse=True):
            sha = cap['capture_sha256']
            cap_imports = imports_map.get(sha, [])
            is_imported = bool(cap_imports)
            if site_filter is not None and cap['site'] != site_filter:
                continue
            if imported is not None and is_imported is not imported:
                continue
            items.append({
                'capture_sha256': sha,
                'sha256_prefix': sha[:12],
                'site': cap['site'],
                'url': cap['url'],
                'title': cap['title'],
                'price_text': cap['price_text'],
                'image_count': len(cap['images']),
                'observed_at': cap['observed_at'],
                'suggested_case_id': cap['case_id'],
                'metadata': dict(cap['metadata']),
                'imported': is_imported,
                'import_count': len(cap_imports),
                'imports': [
                    {
                        'case_id': rec['case_id'],
                        'entry_id': rec['entry_id'],
                        'kind': rec['kind'],
                        'market': rec['market'],
                        'imported_at': rec['imported_at'],
                    }
                    for rec in cap_imports
                ],
                'integrity_verified': True,
            })

        page = items[:limit]
        return {
            'schema': SCHEMA,
            'captures': page,
            'total': len(items),
            'returned': len(page),
            'skipped_invalid_count': skipped_count,
            'skipped_reasons': skipped_reasons,
            'site_filter': site_filter or 'all',
            'imported_filter': imported,
            'supported_sites': sorted(ALLOWED_SITES),
            'external_execution_allowed': False,
        }

    def _load_verified_capture(self, capture_sha256):
        sha = _validate_sha256(capture_sha256, 'companion_invalid_capture_sha256')
        resolved_dir = self._ensure_safe_dir()
        if resolved_dir is None:
            raise ValueError('companion_capture_not_found')

        direct = self.captures_dir / (sha[:24] + '.json')
        if direct.exists() or direct.is_symlink():
            cap, _ = self._read_capture_file(direct, resolved_dir)
            if hmac.compare_digest(cap['capture_sha256'], sha):
                return cap

        for child in self.captures_dir.iterdir():
            if not child.name.endswith('.json') or child.name.startswith('.') or child == direct:
                continue
            try:
                cap, _ = self._read_capture_file(child, resolved_dir)
            except ValueError:
                continue
            if hmac.compare_digest(cap['capture_sha256'], sha):
                return cap

        raise ValueError('companion_capture_not_found')

    def get_capture(self, capture_sha256):
        """Return verified capture detail, import history, and evidence mapping preview."""
        cap = self._load_verified_capture(capture_sha256)
        sha = cap['capture_sha256']
        imports = self._imports_by_capture(sha).get(sha, [])
        preview = None
        preview_error = None
        try:
            preview = build_evidence_payload_from_capture(cap)
        except ValueError as exc:
            preview_error = str(exc)
        return {
            'schema': SCHEMA,
            'capture': cap,
            'integrity_verified': True,
            'imported': bool(imports),
            'imports': imports,
            'evidence_preview': preview,
            'evidence_preview_error': preview_error,
            'external_execution_allowed': False,
        }

    def build_evidence_payload(self, capture_sha256, kind=None, market=None):
        """Build a product_evidence source_save-compatible payload for one verified capture."""
        cap = self._load_verified_capture(capture_sha256)
        return build_evidence_payload_from_capture(cap, kind=kind, market=market)

    def _row_to_receipt(self, row, *, reused, already_imported):
        return {
            'schema': SCHEMA,
            'ok': True,
            'reused': reused,
            'already_imported': already_imported,
            'capture_sha256': row[0],
            'case_id': row[1],
            'entry_id': row[2],
            'entry_revision': row[3],
            'entry_sha256': row[4],
            'idempotency_key': row[5],
            'kind': row[7],
            'market': row[8],
            'actor': row[9],
            'imported_at': row[10],
            'external_execution_allowed': False,
        }

    def import_to_evidence(
        self,
        capture_sha256,
        case_id,
        *,
        expected_dossier_sha256,
        actor='companion-bridge',
        idempotency_key,
        kind=None,
        market=None,
        saver=None,
    ):
        """Idempotently import a verified capture into ProductEvidence via injected saver."""
        sha = _validate_sha256(capture_sha256, 'companion_invalid_capture_sha256')
        clean_case = _clean_text(case_id, 160, required=True, error_code='companion_invalid_case_id')
        clean_dossier_sha = _validate_sha256(expected_dossier_sha256, 'companion_invalid_dossier_sha256')
        clean_actor = _clean_text(actor, 120, required=True, error_code='companion_invalid_actor')
        clean_idem = _clean_text(idempotency_key, 160, required=True, error_code='companion_invalid_idempotency_key')

        # Always verify capture integrity & build deterministic payload first (fail-closed).
        payload = self.build_evidence_payload(sha, kind=kind, market=market)
        resolved_kind = payload['kind']
        resolved_market = payload['market']
        req_sha = digest(canonical({
            'capture_sha256': sha,
            'case_id': clean_case,
            'kind': resolved_kind,
            'market': resolved_market,
            'actor': clean_actor,
        }))

        with self._import_lock:
            with self.core.db() as db:
                by_idem = db.execute(
                    'SELECT capture_sha256, case_id, entry_id, entry_revision, entry_sha256, '
                    'idempotency_key, request_sha256, kind, market, actor, imported_at '
                    'FROM companion_capture_imports WHERE case_id=? AND idempotency_key=?',
                    (clean_case, clean_idem),
                ).fetchone()
                if by_idem is not None:
                    if by_idem[6] != req_sha:
                        raise ValueError('companion_import_idempotency_conflict')
                    return self._row_to_receipt(by_idem, reused=True, already_imported=True)

                by_pair = db.execute(
                    'SELECT capture_sha256, case_id, entry_id, entry_revision, entry_sha256, '
                    'idempotency_key, request_sha256, kind, market, actor, imported_at '
                    'FROM companion_capture_imports WHERE capture_sha256=? AND case_id=?',
                    (sha, clean_case),
                ).fetchone()
                if by_pair is not None:
                    if by_pair[7] != resolved_kind or by_pair[8] != resolved_market:
                        raise ValueError('companion_capture_already_imported_conflict')
                    return self._row_to_receipt(by_pair, reused=True, already_imported=True)

            target_saver = saver if saver is not None else self._saver
            if not callable(target_saver):
                raise ValueError('companion_evidence_saver_unavailable')

            saved = target_saver(
                case_id=clean_case,
                entry_id='',
                payload=payload,
                expected_revision=0,
                expected_dossier_sha256=clean_dossier_sha,
                idempotency_key=clean_idem,
                actor=clean_actor,
            )
            if not isinstance(saved, dict):
                raise ValueError('companion_evidence_save_invalid_response')
            entry = saved.get('entry') if isinstance(saved.get('entry'), dict) else {}
            entry_id = str(entry.get('id') or saved.get('entry_id') or '').strip()
            if not entry_id or len(entry_id) > 120:
                raise ValueError('companion_evidence_save_invalid_response')
            entry_rev = entry.get('revision', saved.get('entry_revision', 1))
            if type(entry_rev) is not int or entry_rev < 1:
                entry_rev = 1
            entry_sha = str(entry.get('sha256') or saved.get('entry_sha256') or '').strip()
            if entry_sha and not _SHA256_RE.fullmatch(entry_sha):
                entry_sha = ''

            stamp = now()
            row = (
                sha,
                clean_case,
                entry_id,
                entry_rev,
                entry_sha,
                clean_idem,
                req_sha,
                resolved_kind,
                resolved_market,
                clean_actor,
                stamp,
            )
            try:
                with self.core.atomic(reuse=True) as db:
                    db.execute(
                        'INSERT INTO companion_capture_imports VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                        row,
                    )
            except sqlite3.IntegrityError:
                with self.core.db() as db:
                    existing = db.execute(
                        'SELECT capture_sha256, case_id, entry_id, entry_revision, entry_sha256, '
                        'idempotency_key, request_sha256, kind, market, actor, imported_at '
                        'FROM companion_capture_imports WHERE (case_id=? AND idempotency_key=?) OR (capture_sha256=? AND case_id=?)',
                        (clean_case, clean_idem, sha, clean_case),
                    ).fetchone()
                if existing is not None:
                    if existing[5] == clean_idem and existing[6] != req_sha:
                        raise ValueError('companion_import_idempotency_conflict') from None
                    if existing[7] != resolved_kind or existing[8] != resolved_market:
                        raise ValueError('companion_capture_already_imported_conflict') from None
                    return self._row_to_receipt(existing, reused=True, already_imported=True)
                raise
            return self._row_to_receipt(row, reused=False, already_imported=False)

    def invoke(self, name, args):
        """MCP-ready dispatcher for Wave 2 service.py wiring."""
        if not isinstance(args, dict):
            raise ValueError('invalid_arguments')
        if name == 'commerce_companion_captures_list':
            if set(args) - {'site', 'imported', 'limit'}:
                raise ValueError('invalid_arguments')
            return self.list_captures(**args)
        if name == 'commerce_companion_capture_get':
            if set(args) != {'capture_sha256'}:
                raise ValueError('invalid_arguments')
            return self.get_capture(**args)
        if name == 'commerce_companion_capture_import':
            allowed = {
                'capture_sha256',
                'case_id',
                'expected_dossier_sha256',
                'idempotency_key',
                'actor',
                'kind',
                'market',
            }
            required = {'capture_sha256', 'case_id', 'expected_dossier_sha256', 'idempotency_key'}
            if not required.issubset(args) or set(args) - allowed:
                raise ValueError('invalid_arguments')
            return self.import_to_evidence(**args)
        raise ValueError('unknown_tool')
