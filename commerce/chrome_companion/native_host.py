#!/usr/bin/env python3
"""Chrome Native Messaging bridge for Phone-Lab Commerce Companion.

Uses local host filesystem/loopback authentication without exposing any bearer
token to Chrome or weakening commerce/server.py's strict Origin allowlist.
"""
import hashlib
import json
from pathlib import Path
import struct
import sys
from urllib.parse import urlsplit

MAX_MESSAGE_BYTES = 512 * 1024
ALLOWED_SITES = frozenset({'1688', 'ozon', 'amazon', 'mercado', 'analytics', 'generic'})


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
    return json.loads(raw.decode('utf-8'))


def write_native_message(stream, payload):
    encoded = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    stream.write(struct.pack('<I', len(encoded)))
    stream.write(encoded)
    stream.flush()


def validate_capture(payload):
    if not isinstance(payload, dict) or payload.get('schema') != 'phone-lab-companion-capture-v1':
        raise ValueError('companion_invalid_schema')
    url = str(payload.get('url') or '').strip()
    parsed = urlsplit(url)
    if parsed.scheme not in ('https', 'http') or not parsed.netloc or len(url) > 2000:
        raise ValueError('companion_invalid_url')
    site = str(payload.get('site') or 'generic').strip().lower()
    if site not in ALLOWED_SITES:
        site = 'generic'
    title = str(payload.get('title') or '').strip()[:300]
    price_text = str(payload.get('price_text') or '').strip()[:120]
    raw_images = payload.get('images') if isinstance(payload.get('images'), list) else []
    images = [
        str(u).strip() for u in raw_images[:12]
        if isinstance(u, str) and urlsplit(u.strip()).scheme == 'https' and len(u.strip()) <= 2000
    ]
    observed_at = str(payload.get('observed_at') or '').strip()[:64]
    case_id = payload.get('case_id')
    if case_id is not None:
        case_id = str(case_id).strip()[:120] or None
    clean = {
        'schema': 'phone-lab-companion-capture-v1',
        'site': site,
        'url': url,
        'title': title,
        'price_text': price_text,
        'images': images,
        'observed_at': observed_at,
        'case_id': case_id,
    }
    clean['capture_sha256'] = hashlib.sha256(
        json.dumps(clean, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    ).hexdigest()
    return clean


def persist_capture(capture, state_dir):
    folder = Path(state_dir) / 'companion-captures'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / (capture['capture_sha256'][:24] + '.json')
    target.write_text(json.dumps(capture, ensure_ascii=False, indent=2), encoding='utf-8')
    target.chmod(0o600)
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
