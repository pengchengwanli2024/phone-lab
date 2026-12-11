"""Local operator commands: health exit codes, doctor degradation and backup safety."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import manage
import runtime


class ManageCommandTests(unittest.TestCase):
    def test_health_exit_maps_only_a_healthy_platform_to_zero(self):
        self.assertEqual(manage.health_exit('ok'), 0)
        for status in ('warning', 'unknown', ''):
            self.assertEqual(manage.health_exit(status), 1)
        self.assertEqual(manage.health_exit('critical'), 2)
        for status in ('OK', 'new_state', None, 0):
            with self.subTest(status=status):
                self.assertEqual(manage.health_exit(status), 1)

    def test_doctor_degrades_cleanly_when_the_service_is_unreachable(self):
        with patch.object(manage, 'health', side_effect=OSError('down')):
            report = manage.doctor()
        self.assertEqual(report['status'], 'unavailable')
        self.assertEqual(report['checks'], {'http': 'unavailable'})
        self.assertIn('next_action', report)
        self.assertNotIn('full_business_acceptance', report)

    def test_backup_refuses_without_a_database_and_never_leaves_a_partial_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(manage, 'STATE', root):
                with self.assertRaisesRegex(ValueError, 'database_not_initialized'):
                    manage.backup()
                self.assertEqual(list((root / 'backups').glob('*.sqlite')), [])
                source = root / 'commerce.sqlite'
                with sqlite3.connect(source) as db:
                    db.execute('CREATE TABLE sample(id INTEGER PRIMARY KEY, value TEXT)')
                    db.execute("INSERT INTO sample(value) VALUES ('synthetic')")
                result = manage.backup()
                self.assertEqual(result['status'], 'backed_up')
                self.assertEqual(result['integrity'], 'ok')
                self.assertFalse(result['credentials_and_knowledge_included'])
                copy = root / 'backups' / result['file']
                self.assertTrue(copy.is_file())
                self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
                with sqlite3.connect(copy) as db:
                    self.assertEqual(db.execute('SELECT value FROM sample').fetchone()[0], 'synthetic')

    def test_backup_drops_the_copy_when_integrity_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'commerce.sqlite'
            with sqlite3.connect(source) as db:
                db.execute('CREATE TABLE sample(id INTEGER PRIMARY KEY)')
            with patch.object(manage, 'STATE', root), \
                 patch.object(manage.sqlite3, 'connect') as connect:
                broken = unittest.mock.MagicMock()
                broken.__enter__.return_value = broken
                broken.backup.side_effect = None
                broken.execute.return_value.fetchone.return_value = ('corrupt',)
                connect.return_value = unittest.mock.MagicMock(__enter__=lambda self: broken, __exit__=lambda *a: False)
                with self.assertRaisesRegex(ValueError, 'backup_integrity_failed'):
                    manage.backup()
            self.assertEqual(list((root / 'backups').glob('*.sqlite')), [])

    def test_command_surface_is_explicit(self):
        source = (Path(__file__).resolve().parents[1] / 'manage.py').read_text()
        for command in ('start', 'serve', 'open', 'doctor', 'backup', 'restore-drill', 'health'):
            self.assertIn("'" + command + "'", source)

    def test_loopback_runtime_bypasses_http_proxy(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                body = json.dumps({'service': 'commerce-backend', 'version': '0.1.0', 'status': 'ready'}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(body)
            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                payload = json.loads(self.rfile.read(length) or b'{}')
                body = json.dumps({'ok': True, 'tool': payload.get('tool')}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(body)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            proxy_env = {'HTTP_PROXY': 'http://127.0.0.1:1', 'HTTPS_PROXY': 'http://127.0.0.1:1',
                         'http_proxy': 'http://127.0.0.1:1', 'https_proxy': 'http://127.0.0.1:1',
                         'NO_PROXY': '', 'no_proxy': ''}
            with patch.dict(os.environ, proxy_env, clear=False), \
                 patch.object(runtime, 'PORT', server.server_address[1]), \
                 patch.object(runtime, 'token', return_value='synthetic-only'):
                self.assertEqual(runtime.health()['status'], 'ready')
                self.assertEqual(runtime.request('commerce_status', {}), {'ok': True, 'tool': 'commerce_status'})
        finally:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    unittest.main()
