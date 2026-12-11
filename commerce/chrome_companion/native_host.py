#!/usr/bin/env python3
"""Chrome Native Messaging bridge for Phone-Lab Commerce Companion.

Uses local host filesystem/loopback authentication without exposing any bearer
token to Chrome or weakening commerce/server.py's strict Origin allowlist.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
from urllib.parse import parse_qsl, urlsplit
import uuid

MAX_MESSAGE_BYTES = 512 * 1024
MAX_METADATA_VALUE_LEN = 200
SCHEMA = 'phone-lab-companion-capture-v1'
ALLOWED_SITES = frozenset({'1688', 'ozon', 'amazon', 'mercado', 'analytics', 'generic'})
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
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]+')
_FORBIDDEN_KEY_RE = re.compile(
    r'(?i)(cookie|token|secret|password|passwd|\bauth\b|auth[_-]|authorization|session|bearer|api[_-]?key|credential|\bheaders?\b|auth_header)'
)
_PRIVATE_VALUE_RE = re.compile(
    r'(?i)(?:bearer\s+[a-z0-9._-]{12,}|(?<![a-z0-9])sk-[a-z0-9_-]{20,}|^\s*cookie\s*:)'
)


def _strip_controls(value, max_len):
    cleaned = _CONTROL_RE.sub(' ', value).strip()
    return cleaned[:max_len]


def compute_capture_sha256(capture):
    """Compute canonical SHA-256 over a cleaned capture dict (excluding capture_sha256)."""
    body = {k: v for k, v in capture.items() if k != 'capture_sha256'}
    return hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    ).hexdigest()


def _reject_json_constant(token):
    raise ValueError('companion_invalid_json')


def _has_forbidden_url_parts(parsed, raw_url):
    if _PRIVATE_VALUE_RE.search(raw_url):
        return True
    if any(_FORBIDDEN_KEY_RE.search(k) for k, _ in parse_qsl(parsed.query, keep_blank_values=True)):
        return True
    frag = parsed.fragment or ''
    if frag:
        frag_query = frag.split('?', 1)[1] if '?' in frag else frag
        if any(_FORBIDDEN_KEY_RE.search(k) for k, _ in parse_qsl(frag_query, keep_blank_values=True)):
            return True
        if any(_FORBIDDEN_KEY_RE.search(k) for k, _ in parse_qsl(frag, keep_blank_values=True)):
            return True
    return False


def read_native_message(stream):
    header = stream.read(4)
    if not header:
        return None
    if len(header) != 4:
        raise ValueError('native_message_truncated_header')
    length = struct.unpack('<I', header)[0]
    if length == 0 or length > MAX_MESSAGE_BYTES:
        raise ValueError('native_message_size_invalid')
    raw = stream.read(length)
    if len(raw) != length:
        raise ValueError('native_message_truncated_body')
    return json.loads(raw.decode('utf-8'), parse_constant=_reject_json_constant)


def write_native_message(stream, payload):
    encoded = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    stream.write(struct.pack('<I', len(encoded)))
    stream.write(encoded)
    stream.flush()


def _validate_metadata(raw_metadata):
    if raw_metadata is None:
        return None
    if not isinstance(raw_metadata, dict):
        raise ValueError('companion_invalid_metadata')
    clean_meta = {}
    for key, val in raw_metadata.items():
        if not isinstance(key, str):
            raise ValueError('companion_invalid_metadata')
        if _FORBIDDEN_KEY_RE.search(key):
            raise ValueError('companion_forbidden_metadata')
        if key not in ALLOWED_METADATA_KEYS:
            raise ValueError('companion_invalid_metadata')
        if val is None:
            continue
        if not isinstance(val, str):
            raise ValueError('companion_invalid_metadata')
        if _PRIVATE_VALUE_RE.search(val):
            raise ValueError('companion_forbidden_metadata')
        cleaned = _strip_controls(val, MAX_METADATA_VALUE_LEN)
        if not cleaned:
            continue
        if key in ('market', 'currency'):
            cleaned = cleaned.upper()
        clean_meta[key] = cleaned
    return clean_meta or None


def validate_capture(payload):
    if not isinstance(payload, dict) or payload.get('schema') != SCHEMA:
        raise ValueError('companion_invalid_schema')
    for key in payload:
        if not isinstance(key, str):
            raise ValueError('companion_invalid_schema')
        if _FORBIDDEN_KEY_RE.search(key):
            raise ValueError('companion_forbidden_field')
        if key not in ALLOWED_TOP_KEYS:
            raise ValueError('companion_invalid_schema')

    url = str(payload.get('url') or '').strip()
    if _CONTROL_RE.search(url):
        raise ValueError('companion_invalid_url')
    parsed = urlsplit(url)
    if (
        parsed.scheme not in ('https', 'http')
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or len(url) > 2000
    ):
        raise ValueError('companion_invalid_url')
    if _has_forbidden_url_parts(parsed, url):
        raise ValueError('companion_forbidden_url_param')

    site = str(payload.get('site') or 'generic').strip().lower()
    if site not in ALLOWED_SITES:
        site = 'generic'

    title = _strip_controls(str(payload.get('title') or ''), 300)
    price_text = _strip_controls(str(payload.get('price_text') or ''), 120)
    if _PRIVATE_VALUE_RE.search(title) or _PRIVATE_VALUE_RE.search(price_text):
        raise ValueError('companion_forbidden_field')

    raw_images = payload.get('images') if isinstance(payload.get('images'), list) else []
    images = []
    for raw_u in raw_images[:12]:
        if not isinstance(raw_u, str):
            continue
        u = raw_u.strip()
        if not u or len(u) > 2000 or _CONTROL_RE.search(u):
            continue
        pu = urlsplit(u)
        if pu.scheme != 'https' or not pu.netloc or pu.username or pu.password:
            continue
        if _has_forbidden_url_parts(pu, u):
            continue
        if u not in images:
            images.append(u)

    observed_at = _strip_controls(str(payload.get('observed_at') or ''), 64)
    case_id = payload.get('case_id')
    if case_id is not None:
        raw_case_id = str(case_id)
        if _PRIVATE_VALUE_RE.search(raw_case_id):
            raise ValueError('companion_forbidden_field')
        case_id = _strip_controls(raw_case_id, 120) or None

    clean_metadata = _validate_metadata(payload.get('metadata'))

    clean = {
        'schema': SCHEMA,
        'site': site,
        'url': url,
        'title': title,
        'price_text': price_text,
        'images': images,
        'observed_at': observed_at,
        'case_id': case_id,
    }
    if clean_metadata is not None:
        clean['metadata'] = clean_metadata
    clean['capture_sha256'] = compute_capture_sha256(clean)
    return clean


def persist_capture(capture, state_dir):
    sha = capture.get('capture_sha256') if isinstance(capture, dict) else None
    if not isinstance(sha, str) or not re.fullmatch(r'[a-f0-9]{64}', sha):
        raise ValueError('companion_invalid_sha256')
    folder = Path(state_dir) / 'companion-captures'
    if folder.is_symlink():
        raise ValueError('companion_captures_symlink_rejected')
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        folder.chmod(0o700)
    except OSError:
        pass
    target = folder / (sha[:24] + '.json')
    if target.is_symlink():
        raise ValueError('companion_capture_symlink_rejected')
    tmp = folder / f'.capture.{uuid.uuid4().hex[:8]}.tmp'
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(capture, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.chmod(0o600)
        os.replace(tmp, target)
        target.chmod(0o600)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return {'ok': True, 'capture_sha256': capture['capture_sha256'], 'site': capture['site'], 'saved_name': target.name}


def main():
    commerce_dir = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(commerce_dir))
    import runtime
    try:
        msg = read_native_message(sys.stdin.buffer)
        if msg is None:
            return
        clean = validate_capture(msg)
        result = persist_capture(clean, runtime.STATE)
        write_native_message(sys.stdout.buffer, result)
    except Exception as exc:
        code = str(exc) if isinstance(exc, ValueError) and str(exc).startswith(('companion_', 'native_')) else 'companion_bridge_failed'
        write_native_message(sys.stdout.buffer, {'ok': False, 'error': code})


if __name__ == '__main__':
    main()
