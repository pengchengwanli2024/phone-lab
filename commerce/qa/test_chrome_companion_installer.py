"""Offline unit tests for commerce/chrome_companion/install_native_host.py.

Zero network calls; never touches `.commerce-state/`.
"""
import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
COMPANION_DIR = ROOT / 'commerce/chrome_companion'
sys.path.insert(0, str(ROOT / 'commerce'))
sys.path.insert(0, str(COMPANION_DIR))

import install_native_host as installer

VALID_EXT_ID = 'abcdefghijklmnopabcdefghijklmnop'
VALID_EXT_ID_2 = 'ponmlkjihgfedcbaponmlkjihgfedcba'


class ChromeCompanionInstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def _make_fake_host(self, name='fake_native_host.py', mode=0o644):
        path = self.root / name
        path.write_text('#!/usr/bin/env python3\n', encoding='utf-8')
        path.chmod(mode)
        return path

    def test_extension_id_validation_rejects_invalid_and_wildcards(self):
        self.assertEqual(installer.validate_extension_id(VALID_EXT_ID), VALID_EXT_ID)
        self.assertEqual(installer.validate_extension_id(VALID_EXT_ID_2), VALID_EXT_ID_2)

        invalid_ids = (
            '',
            'a' * 31,
            'a' * 33,
            'A' * 32,
            'a' * 31 + 'q',  # 'q' is outside Chrome a-p alphabet
            '*' * 32,
            'chrome-extension://' + VALID_EXT_ID + '/',
            '../' * 10 + 'aa',
            VALID_EXT_ID + '\n',
            ' ' + VALID_EXT_ID,
            None,
            12345,
        )
        for bad in invalid_ids:
            with self.assertRaisesRegex(ValueError, 'invalid_extension_id'):
                installer.validate_extension_id(bad)

    def test_browser_manifest_dir_resolution_macos_linux_and_override(self):
        fake_home = Path('/synthetic-home/tester')
        expected_mac = {
            'chrome': fake_home / 'Library/Application Support/Google/Chrome/NativeMessagingHosts',
            'chromium': fake_home / 'Library/Application Support/Chromium/NativeMessagingHosts',
            'brave': fake_home / 'Library/Application Support/BraveSoftware/Brave-Browser/NativeMessagingHosts',
            'edge': fake_home / 'Library/Application Support/Microsoft Edge/NativeMessagingHosts',
        }
        expected_linux = {
            'chrome': fake_home / '.config/google-chrome/NativeMessagingHosts',
            'chromium': fake_home / '.config/chromium/NativeMessagingHosts',
            'brave': fake_home / '.config/BraveSoftware/Brave-Browser/NativeMessagingHosts',
            'edge': fake_home / '.config/microsoft-edge/NativeMessagingHosts',
        }
        for browser, exp in expected_mac.items():
            self.assertEqual(
                installer.resolve_manifest_dir(browser, system='Darwin', home=fake_home),
                exp,
            )
        for browser, exp in expected_linux.items():
            self.assertEqual(
                installer.resolve_manifest_dir(browser, system='Linux', home=fake_home),
                exp,
            )

        custom = self.root / 'custom-hosts'
        self.assertEqual(installer.resolve_manifest_dir('chrome', manifest_dir=str(custom)), custom)

        with self.assertRaisesRegex(ValueError, 'unsupported_browser'):
            installer.resolve_manifest_dir('safari', system='Darwin', home=fake_home)
        with self.assertRaisesRegex(ValueError, 'unsupported_platform'):
            installer.resolve_manifest_dir('chrome', system='Windows', home=fake_home)
        with self.assertRaisesRegex(ValueError, 'invalid_manifest_dir'):
            installer.resolve_manifest_dir('chrome', manifest_dir='   ')
        with self.assertRaisesRegex(ValueError, 'invalid_manifest_dir'):
            installer.resolve_manifest_dir('chrome', manifest_dir='/tmp/bad\x00path')

    def test_dry_run_makes_zero_writes_or_chmod_changes(self):
        fake_host = self._make_fake_host(mode=0o644)
        target_dir = self.root / 'not-created-yet'

        plan = installer.install_manifest(
            VALID_EXT_ID,
            manifest_dir=target_dir,
            host_path=fake_host,
            dry_run=True,
        )
        self.assertTrue(plan['ok'])
        self.assertTrue(plan['dry_run'])
        self.assertFalse(plan['written'])
        self.assertFalse(target_dir.exists())
        self.assertEqual(stat.S_IMODE(fake_host.stat().st_mode), 0o644)
        self.assertEqual(plan['manifest']['name'], installer.HOST_NAME)
        self.assertEqual(plan['manifest']['type'], 'stdio')
        self.assertEqual(plan['manifest']['allowed_origins'], [f'chrome-extension://{VALID_EXT_ID}/'])

    def test_atomic_install_idempotent_reinstall_and_symlink_rejections(self):
        fake_host = self._make_fake_host(mode=0o644)
        target_dir = self.root / 'hosts-dir'

        res1 = installer.install_manifest(VALID_EXT_ID, manifest_dir=target_dir, host_path=fake_host)
        self.assertTrue(res1['ok'])
        self.assertTrue(res1['written'])
        self.assertEqual(res1['manifest_mode'], '0o600')
        self.assertEqual(res1['host_mode'], '0o755')
        self.assertTrue(res1['host_executable'])

        manifest_file = target_dir / installer.MANIFEST_FILENAME
        self.assertTrue(manifest_file.is_file())
        self.assertEqual(stat.S_IMODE(manifest_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(fake_host.stat().st_mode), 0o755)

        loaded = json.loads(manifest_file.read_text(encoding='utf-8'))
        self.assertEqual(loaded, {
            'name': installer.HOST_NAME,
            'description': installer.HOST_DESCRIPTION,
            'path': str(fake_host.resolve()),
            'type': 'stdio',
            'allowed_origins': [f'chrome-extension://{VALID_EXT_ID}/'],
        })
        # Zero leftover temp files in target_dir.
        self.assertEqual([p.name for p in target_dir.iterdir()], [installer.MANIFEST_FILENAME])

        # Idempotent reinstall updates origin cleanly.
        res2 = installer.install_manifest(VALID_EXT_ID_2, manifest_dir=target_dir, host_path=fake_host)
        self.assertTrue(res2['ok'])
        loaded2 = json.loads(manifest_file.read_text(encoding='utf-8'))
        self.assertEqual(loaded2['allowed_origins'], [f'chrome-extension://{VALID_EXT_ID_2}/'])
        self.assertEqual(stat.S_IMODE(manifest_file.stat().st_mode), 0o600)

        # Reject symlinked host script.
        sym_host = self.root / 'sym_host.py'
        sym_host.symlink_to(fake_host)
        with self.assertRaisesRegex(ValueError, 'native_host_symlink_rejected'):
            installer.install_manifest(VALID_EXT_ID, manifest_dir=target_dir, host_path=sym_host)

        # Reject missing host script.
        with self.assertRaisesRegex(ValueError, 'native_host_not_found'):
            installer.install_manifest(VALID_EXT_ID, manifest_dir=target_dir, host_path=self.root / 'missing.py')

        # Reject symlinked manifest directory.
        real_other = self.root / 'real_other'
        real_other.mkdir()
        sym_dir = self.root / 'sym_manifest_dir'
        sym_dir.symlink_to(real_other)
        with self.assertRaisesRegex(ValueError, 'manifest_dir_symlink_rejected'):
            installer.install_manifest(VALID_EXT_ID, manifest_dir=sym_dir, host_path=fake_host)

        # Reject symlinked manifest file (including dangling symlink).
        sym_file_dir = self.root / 'sym_file_dir'
        sym_file_dir.mkdir()
        (sym_file_dir / installer.MANIFEST_FILENAME).symlink_to(self.root / 'nonexistent_target.json')
        with self.assertRaisesRegex(ValueError, 'manifest_file_symlink_rejected'):
            installer.install_manifest(VALID_EXT_ID, manifest_dir=sym_file_dir, host_path=fake_host)
        with self.assertRaisesRegex(ValueError, 'manifest_file_symlink_rejected'):
            installer.install_manifest(VALID_EXT_ID, manifest_dir=sym_file_dir, host_path=fake_host, dry_run=True)

    def test_uninstall_removes_only_companion_manifest_and_is_idempotent(self):
        fake_host = self._make_fake_host(mode=0o755)
        target_dir = self.root / 'uninstall-dir'
        target_dir.mkdir()
        sibling = target_dir / 'com.example.other.host.json'
        sibling.write_text('{"name":"other"}', encoding='utf-8')

        # Already absent -> idempotent OK.
        absent = installer.uninstall_manifest(manifest_dir=target_dir)
        self.assertTrue(absent['ok'])
        self.assertFalse(absent['removed'])
        self.assertTrue(absent['already_absent'])
        self.assertTrue(sibling.is_file())

        installer.install_manifest(VALID_EXT_ID, manifest_dir=target_dir, host_path=fake_host)
        manifest_file = target_dir / installer.MANIFEST_FILENAME
        self.assertTrue(manifest_file.is_file())

        # Dry-run uninstall does not delete.
        dry = installer.uninstall_manifest(manifest_dir=target_dir, dry_run=True)
        self.assertTrue(dry['ok'])
        self.assertTrue(dry['would_remove'])
        self.assertFalse(dry['removed'])
        self.assertTrue(manifest_file.is_file())

        # Real uninstall deletes ONLY companion manifest; sibling untouched.
        removed = installer.uninstall_manifest(manifest_dir=target_dir)
        self.assertTrue(removed['ok'])
        self.assertTrue(removed['removed'])
        self.assertFalse(manifest_file.exists())
        self.assertTrue(sibling.is_file())

        # Second uninstall is idempotent.
        again = installer.uninstall_manifest(manifest_dir=target_dir)
        self.assertTrue(again['ok'])
        self.assertFalse(again['removed'])
        self.assertTrue(again['already_absent'])

        # Reject symlink manifest on uninstall too.
        manifest_file.symlink_to(sibling)
        with self.assertRaisesRegex(ValueError, 'manifest_file_symlink_rejected'):
            installer.uninstall_manifest(manifest_dir=target_dir)
        self.assertTrue(sibling.is_file())

    def test_self_test_subprocess_roundtrip_isolated_from_commerce_state(self):
        script_path = COMPANION_DIR / 'install_native_host.py'
        # Check shebang rather than +x so tests remain green under scripts/verify.py's 0644 scratch copy.
        self.assertTrue(script_path.read_text(encoding='utf-8').startswith('#!/usr/bin/env python3\n'))

        # Snapshot .commerce-state/companion-captures (read-only) to prove self-test never touches it.
        live_captures = ROOT / '.commerce-state' / 'companion-captures'
        before_entries = sorted(p.name for p in live_captures.iterdir()) if live_captures.is_dir() else None

        # 1. Direct Python API call.
        res = installer.run_self_test()
        self.assertTrue(res['ok'])
        self.assertEqual(res['action'], 'self_test')
        self.assertEqual(res['host_name'], installer.HOST_NAME)
        self.assertEqual(res['file_mode'], '0o600')
        self.assertEqual(res['dir_mode'], '0o700')
        self.assertTrue(res['bridge_verified'])
        self.assertEqual(res['evidence_preview_kind'], 'supplier')
        self.assertTrue(res['temp_cleaned'])
        self.assertTrue(installer.SHA256_RE.fullmatch(res['capture_sha256']))

        # 2. Real CLI subprocess call with --self-test --json.
        done = subprocess.run(
            [sys.executable, str(script_path), '--self-test', '--json'],
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        cli_res = json.loads(done.stdout)
        self.assertTrue(cli_res['ok'])
        self.assertEqual(cli_res['file_mode'], '0o600')
        self.assertTrue(cli_res['bridge_verified'])
        self.assertTrue(cli_res['temp_cleaned'])

        after_entries = sorted(p.name for p in live_captures.iterdir()) if live_captures.is_dir() else None
        self.assertEqual(before_entries, after_entries)

    def test_cli_flag_validation_and_json_roundtrip(self):
        target_dir = self.root / 'cli-dir'

        def run_cli(*argv):
            out = io.StringIO()
            err = io.StringIO()
            with patch('sys.stdout', out), patch('sys.stderr', err):
                code = installer.main(list(argv))
            return code, out.getvalue(), err.getvalue()

        # Missing extension-id on install returns 1 with structured error under --json.
        code, out, _ = run_cli('--manifest-dir', str(target_dir), '--json')
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out), {'ok': False, 'error': 'extension_id_required'})

        # Conflicting modes rejected cleanly.
        code, out, _ = run_cli('--uninstall', '--self-test', '--json')
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)['error'], 'conflicting_modes')

        code, out, _ = run_cli('--self-test', '--dry-run', '--json')
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)['error'], 'dry_run_not_applicable_to_self_test')

        code, out, _ = run_cli('--self-test', '--manifest-dir', str(target_dir), '--json')
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)['error'], 'manifest_dir_not_applicable_to_self_test')

        # Dry-run install via CLI with --json succeeds without writing.
        code, out, _ = run_cli('--extension-id', VALID_EXT_ID, '--manifest-dir', str(target_dir), '--dry-run', '--json')
        self.assertEqual(code, 0)
        parsed = json.loads(out)
        self.assertTrue(parsed['ok'])
        self.assertTrue(parsed['dry_run'])
        self.assertFalse(target_dir.exists())


if __name__ == '__main__':
    unittest.main()
