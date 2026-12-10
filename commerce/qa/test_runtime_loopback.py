"""Loopback client calls must ignore HTTP_PROXY/HTTPS_PROXY while remaining testable."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import runtime


class LoopbackProxyBypassTests(unittest.TestCase):
    def test_health_and_request_bypass_unreachable_http_proxy(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = json.dumps({'service': 'commerce-backend', 'version': '0.1.0', 'status': 'ready'}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                payload = json.loads(self.rfile.read(length) or b'{}')
                body = json.dumps({'ok': True, 'tool': payload.get('tool')}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            proxy_env = {
                'HTTP_PROXY': 'http://127.0.0.1:1',
                'HTTPS_PROXY': 'http://127.0.0.1:1',
                'http_proxy': 'http://127.0.0.1:1',
                'https_proxy': 'http://127.0.0.1:1',
                'NO_PROXY': '',
                'no_proxy': '',
            }
            with patch.dict(os.environ, proxy_env, clear=False), \
                 patch.object(runtime, 'PORT', server.server_address[1]), \
                 patch.object(runtime, 'token', return_value='synthetic-only'):
                self.assertEqual(runtime.health()['status'], 'ready')
                self.assertEqual(runtime.request('commerce_status', {}), {'ok': True, 'tool': 'commerce_status'})
        finally:
            server.shutdown()
            server.server_close()

    def test_patched_urlopen_is_still_respected(self):
        with patch('runtime.token', return_value='synthetic-only'), \
             patch('runtime.urllib.request.urlopen', return_value=io.BytesIO(b'{"ok":true}')) as opened:
            self.assertEqual(runtime.request('commerce_status', {}), {'ok': True})
            self.assertEqual(opened.call_args.kwargs['timeout'], 15)


if __name__ == '__main__':
    unittest.main()
