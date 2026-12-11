#!/usr/bin/env python3
"""Cross-platform Chrome Native Messaging installer and isolated self-test CLI.

Installs, uninstalls, or self-tests the Phone-Lab Commerce Companion Native Messaging
host (`com.phonelab.commerce.companion`) for Chrome, Chromium, Brave, or Edge on
macOS and Linux without storing any bearer tokens or touching `.commerce-state/`.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import struct
import subprocess
import sys
import tempfile
import uuid

HOST_NAME = 'com.phonelab.commerce.companion'
MANIFEST_FILENAME = HOST_NAME + '.json'
HOST_DESCRIPTION = 'Phone-Lab Local Commerce Companion'
EXTENSION_ID_RE = re.compile(r'^[a-p]{32}$')
SHA256_RE = re.compile(r'^[a-f0-9]{64}$')
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')

SUPPORTED_BROWSERS = ('chrome', 'chromium', 'brave', 'edge')

_MACOS_PATHS = {
    'chrome': ('Library', 'Application Support', 'Google', 'Chrome', 'NativeMessagingHosts'),
    'chromium': ('Library', 'Application Support', 'Chromium', 'NativeMessagingHosts'),
    'brave': ('Library', 'Application Support', 'BraveSoftware', 'Brave-Browser', 'NativeMessagingHosts'),
    'edge': ('Library', 'Application Support', 'Microsoft Edge', 'NativeMessagingHosts'),
}

_LINUX_PATHS = {
    'chrome': ('.config', 'google-chrome', 'NativeMessagingHosts'),
    'chromium': ('.config', 'chromium', 'NativeMessagingHosts'),
    'brave': ('.config', 'BraveSoftware', 'Brave-Browser', 'NativeMessagingHosts'),
    'edge': ('.config', 'microsoft-edge', 'NativeMessagingHosts'),
}


def default_host_path():
    return Path(__file__).resolve().with_name('native_host.py')


def validate_extension_id(extension_id):
    if not isinstance(extension_id, str) or not EXTENSION_ID_RE.fullmatch(extension_id):
        raise ValueError('invalid_extension_id')
    return extension_id


def validate_host_script(host_path=None):
    path = default_host_path() if host_path is None else Path(host_path)
    if path.is_symlink():
        raise ValueError('native_host_symlink_rejected')
    if not path.exists():
        raise ValueError('native_host_not_found')
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError('native_host_not_regular_file')
    return path.resolve()


def resolve_manifest_dir(browser='chrome', *, system=None, home=None, manifest_dir=None):
    if manifest_dir is not None:
        raw = str(manifest_dir)
        if not raw.strip() or _CONTROL_RE.search(raw):
            raise ValueError('invalid_manifest_dir')
        return Path(raw).expanduser()
    if not isinstance(browser, str) or browser not in SUPPORTED_BROWSERS:
        raise ValueError('unsupported_browser')
    sys_name = platform.system() if system is None else system
    home_path = Path.home() if home is None else Path(home)
    if sys_name == 'Darwin':
        parts = _MACOS_PATHS[browser]
    elif sys_name == 'Linux':
        parts = _LINUX_PATHS[browser]
    else:
        raise ValueError('unsupported_platform')
    return home_path.joinpath(*parts)


def build_manifest(extension_id, host_path=None):
    ext_id = validate_extension_id(extension_id)
    resolved_host = validate_host_script(host_path)
    return {
        'name': HOST_NAME,
        'description': HOST_DESCRIPTION,
        'path': str(resolved_host),
        'type': 'stdio',
        'allowed_origins': [f'chrome-extension://{ext_id}/'],
    }


def _reject_json_constant(token):
    raise ValueError('selftest_invalid_json')


def install_manifest(
    extension_id,
    *,
    browser='chrome',
    manifest_dir=None,
    host_path=None,
    dry_run=False,
    system=None,
    home=None,
):
    ext_id = validate_extension_id(extension_id)
    resolved_host = validate_host_script(host_path)
    target_dir = resolve_manifest_dir(browser, system=system, home=home, manifest_dir=manifest_dir)

    if target_dir.is_symlink():
        raise ValueError('manifest_dir_symlink_rejected')
    if target_dir.exists() and not target_dir.is_dir():
        raise ValueError('manifest_dir_invalid')

    manifest_path = target_dir / MANIFEST_FILENAME
    if manifest_path.is_symlink():
        raise ValueError('manifest_file_symlink_rejected')
    if manifest_path.exists() and manifest_path.is_dir():
        raise ValueError('manifest_path_invalid')

    manifest = build_manifest(ext_id, resolved_host)
    encoded = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    manifest_sha = hashlib.sha256(encoded).hexdigest()

    if dry_run:
        return {
            'ok': True,
            'action': 'install',
            'dry_run': True,
            'written': False,
            'host_name': HOST_NAME,
            'browser': browser if manifest_dir is None else 'custom',
            'extension_id': ext_id,
            'manifest_path': str(manifest_path),
            'manifest_mode': '0o600',
            'manifest_sha256': manifest_sha,
            'host_path': str(resolved_host),
            'host_executable': bool(os.lstat(resolved_host).st_mode & 0o111),
            'manifest': manifest,
        }

    # Ensure native_host.py is executable (0755) for Chrome stdio launch (symlink-safe).
    if stat.S_IMODE(os.lstat(resolved_host).st_mode) != 0o755:
        host_fd = os.open(resolved_host, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        try:
            os.fchmod(host_fd, 0o755)
        finally:
            os.close(host_fd)

    target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target_dir.is_symlink():
        raise ValueError('manifest_dir_symlink_rejected')
    if manifest_path.is_symlink():
        raise ValueError('manifest_file_symlink_rejected')

    tmp = target_dir / f'.{HOST_NAME}.{uuid.uuid4().hex[:8]}.tmp'
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, 0o600)
        if manifest_path.is_symlink():
            raise ValueError('manifest_file_symlink_rejected')
        os.replace(tmp, manifest_path)
        os.chmod(manifest_path, 0o600)
    finally:
        if tmp.exists() or tmp.is_symlink():
            try:
                tmp.unlink()
            except OSError:
                pass

    return {
        'ok': True,
        'action': 'install',
        'dry_run': False,
        'written': True,
        'host_name': HOST_NAME,
        'browser': browser if manifest_dir is None else 'custom',
        'extension_id': ext_id,
        'manifest_path': str(manifest_path),
        'manifest_mode': oct(stat.S_IMODE(os.lstat(manifest_path).st_mode)),
        'manifest_sha256': manifest_sha,
        'host_path': str(resolved_host),
        'host_mode': oct(stat.S_IMODE(os.lstat(resolved_host).st_mode)),
        'host_executable': bool(os.lstat(resolved_host).st_mode & 0o111),
        'manifest': manifest,
    }


def uninstall_manifest(
    *,
    browser='chrome',
    manifest_dir=None,
    dry_run=False,
    system=None,
    home=None,
):
    target_dir = resolve_manifest_dir(browser, system=system, home=home, manifest_dir=manifest_dir)
    if target_dir.is_symlink():
        raise ValueError('manifest_dir_symlink_rejected')
    if target_dir.exists() and not target_dir.is_dir():
        raise ValueError('manifest_dir_invalid')

    manifest_path = target_dir / MANIFEST_FILENAME
    if manifest_path.is_symlink():
        raise ValueError('manifest_file_symlink_rejected')
    if not manifest_path.exists():
        return {
            'ok': True,
            'action': 'uninstall',
            'dry_run': bool(dry_run),
            'removed': False,
            'already_absent': True,
            'host_name': HOST_NAME,
            'manifest_path': str(manifest_path),
        }
    if manifest_path.is_dir():
        raise ValueError('manifest_path_invalid')

    if dry_run:
        return {
            'ok': True,
            'action': 'uninstall',
            'dry_run': True,
            'removed': False,
            'already_absent': False,
            'would_remove': True,
            'host_name': HOST_NAME,
            'manifest_path': str(manifest_path),
        }

    manifest_path.unlink()
    return {
        'ok': True,
        'action': 'uninstall',
        'dry_run': False,
        'removed': True,
        'already_absent': False,
        'host_name': HOST_NAME,
        'manifest_path': str(manifest_path),
    }


def run_self_test(*, host_path=None, timeout=15.0):
    """Run an isolated Native Messaging subprocess round-trip without touching `.commerce-state/`."""
    resolved_host = validate_host_script(host_path)
    commerce_dir = Path(__file__).resolve().parents[1]
    if str(commerce_dir) not in sys.path:
        sys.path.insert(0, str(commerce_dir))
    from chrome_companion_bridge import ChromeCompanionBridge
    from commerce_core import Core

    observed_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')
    sample = {
        'schema': 'phone-lab-companion-capture-v1',
        'site': '1688',
        'url': 'https://detail.1688.com/offer/999000111222.html',
        'title': 'Synthetic Self-Test Capture',
        'price_text': '¥12.50',
        'images': ['https://example.com/selftest.jpg'],
        'observed_at': observed_at,
        'case_id': None,
        'metadata': {
            'item_id': '999000111222',
            'market': 'CN',
            'currency': 'CNY',
            'merchant': 'Synthetic Self-Test Factory',
            'moq_text': '10 pcs',
        },
    }
    raw_msg = json.dumps(sample, ensure_ascii=False).encode('utf-8')
    framed_in = struct.pack('<I', len(raw_msg)) + raw_msg

    tmp_path_str = ''
    with tempfile.TemporaryDirectory(prefix='phonelab-companion-selftest-') as tmp_dir:
        tmp_path = Path(tmp_dir)
        tmp_path_str = str(tmp_path)
        env = dict(os.environ)
        env['COMMERCE_STATE'] = tmp_path_str

        done = subprocess.run(
            [sys.executable, str(resolved_host)],
            input=framed_in,
            capture_output=True,
            timeout=timeout,
            env=env,
        )
        if done.returncode != 0:
            raise ValueError(f'selftest_host_nonzero_exit:{done.returncode}')
        stdout = done.stdout
        if len(stdout) < 4:
            raise ValueError('selftest_truncated_response_header')
        resp_len = struct.unpack('<I', stdout[:4])[0]
        if resp_len == 0 or len(stdout) != 4 + resp_len:
            raise ValueError('selftest_invalid_response_framing')
        try:
            resp = json.loads(stdout[4:].decode('utf-8'), parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            raise ValueError('selftest_invalid_response_json') from None

        if not isinstance(resp, dict) or resp.get('ok') is not True:
            err = resp.get('error', 'unknown') if isinstance(resp, dict) else 'invalid'
            raise ValueError(f'selftest_host_rejected:{err}')

        sha = resp.get('capture_sha256', '')
        saved_name = resp.get('saved_name', '')
        if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
            raise ValueError('selftest_invalid_capture_sha256')
        if saved_name != sha[:24] + '.json':
            raise ValueError('selftest_unexpected_saved_name')

        captures_dir = tmp_path / 'companion-captures'
        saved_file = captures_dir / saved_name
        if not saved_file.is_file() or saved_file.is_symlink():
            raise ValueError('selftest_saved_file_missing')
        dir_mode = stat.S_IMODE(os.lstat(captures_dir).st_mode)
        file_mode = stat.S_IMODE(os.lstat(saved_file).st_mode)
        if dir_mode != 0o700:
            raise ValueError(f'selftest_unexpected_dir_mode:{oct(dir_mode)}')
        if file_mode != 0o600:
            raise ValueError(f'selftest_unexpected_file_mode:{oct(file_mode)}')

        core = Core(tmp_path / 'selftest.sqlite')
        try:
            bridge = ChromeCompanionBridge(core, tmp_path)
            detail = bridge.get_capture(sha)
            listed = bridge.list_captures(site='1688')
        finally:
            core.close()

        if detail.get('integrity_verified') is not True:
            raise ValueError('selftest_bridge_integrity_failed')
        preview = detail.get('evidence_preview')
        if not isinstance(preview, dict) or preview.get('review_state') != 'unreviewed':
            raise ValueError('selftest_evidence_preview_failed')
        if listed.get('total') != 1 or listed['captures'][0]['capture_sha256'] != sha:
            raise ValueError('selftest_bridge_list_failed')

    temp_cleaned = not Path(tmp_path_str).exists()
    if not temp_cleaned:
        raise ValueError('selftest_temp_cleanup_failed')

    return {
        'ok': True,
        'action': 'self_test',
        'host_name': HOST_NAME,
        'site': resp.get('site'),
        'capture_sha256': sha,
        'saved_name': saved_name,
        'dir_mode': oct(dir_mode),
        'file_mode': oct(file_mode),
        'host_executable': bool(os.lstat(resolved_host).st_mode & 0o111),
        'bridge_verified': True,
        'evidence_preview_kind': preview.get('kind'),
        'temp_cleaned': temp_cleaned,
    }


def _build_parser():
    parser = argparse.ArgumentParser(
        description='Install, uninstall, or self-test the Phone-Lab Chrome Companion Native Messaging host.',
    )
    parser.add_argument(
        '--extension-id',
        help='32-character Chrome extension ID (lowercase a-p) from chrome://extensions.',
    )
    parser.add_argument(
        '--browser',
        choices=SUPPORTED_BROWSERS,
        default='chrome',
        help='Target Chromium browser (default: chrome).',
    )
    parser.add_argument(
        '--manifest-dir',
        help='Explicit NativeMessagingHosts directory override (for isolated/CI testing).',
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Show planned manifest/action without modifying files or permissions.',
    )
    parser.add_argument(
        '--uninstall',
        action='store_true',
        help='Remove only com.phonelab.commerce.companion.json from the target directory.',
    )
    parser.add_argument(
        '--self-test',
        action='store_true',
        help='Run an isolated Native Messaging subprocess round-trip without touching .commerce-state/.',
    )
    parser.add_argument(
        '--json',
        action='store_true',
        help='Emit structured JSON output.',
    )
    return parser


def _format_human(result):
    action = result.get('action')
    if action == 'self_test':
        return (
            f"[OK] Chrome Companion self-test passed "
            f"(sha256={result['capture_sha256'][:12]}…, file_mode={result['file_mode']}, "
            f"bridge_verified={result['bridge_verified']}, temp_cleaned={result['temp_cleaned']})"
        )
    if action == 'uninstall':
        if result.get('dry_run'):
            state = 'would remove' if result.get('would_remove') else 'already absent'
            return f"[DRY-RUN] Uninstall ({state}): {result['manifest_path']}"
        state = 'removed' if result.get('removed') else 'already absent'
        return f"[OK] Uninstall ({state}): {result['manifest_path']}"
    if result.get('dry_run'):
        return (
            f"[DRY-RUN] Would write {result['manifest_path']} (mode 0o600)\n"
            + json.dumps(result['manifest'], ensure_ascii=False, indent=2)
        )
    return (
        f"[OK] Installed Native Messaging host {result['host_name']}\n"
        f"  manifest: {result['manifest_path']} ({result['manifest_mode']})\n"
        f"  host:     {result['host_path']} ({result['host_mode']})\n"
        f"  origin:   chrome-extension://{result['extension_id']}/"
    )


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.uninstall and args.self_test:
            raise ValueError('conflicting_modes')
        if (args.uninstall or args.self_test) and args.extension_id:
            raise ValueError('extension_id_only_for_install')
        if args.self_test and args.dry_run:
            raise ValueError('dry_run_not_applicable_to_self_test')
        if args.self_test and args.manifest_dir:
            raise ValueError('manifest_dir_not_applicable_to_self_test')

        if args.self_test:
            result = run_self_test()
        elif args.uninstall:
            result = uninstall_manifest(
                browser=args.browser,
                manifest_dir=args.manifest_dir,
                dry_run=args.dry_run,
            )
        else:
            if not args.extension_id:
                raise ValueError('extension_id_required')
            result = install_manifest(
                args.extension_id,
                browser=args.browser,
                manifest_dir=args.manifest_dir,
                dry_run=args.dry_run,
            )
    except Exception as exc:
        code = str(exc) if isinstance(exc, ValueError) else f'installer_error:{type(exc).__name__}'
        if args.json:
            print(json.dumps({'ok': False, 'error': code}, ensure_ascii=False))
        else:
            print(f'[ERROR] {code}', file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(_format_human(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
