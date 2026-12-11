"""Unit tests for progressive MCP tool disclosure and Chrome Native Messaging companion bridge."""
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'commerce'))
sys.path.insert(0, str(ROOT / 'commerce/chrome_companion'))

import mcp_disclosure
import mcp_server
import native_host
from service import TOOLS


class ProgressiveMcpDisclosureTests(unittest.TestCase):
    def test_compact_mode_slashes_wire_size_over_90_percent(self):
        full_wire = len(json.dumps([{'name': n, 'description': d, 'inputSchema': s} for n, d, s in TOOLS], ensure_ascii=False).encode('utf-8'))
        compact = mcp_disclosure.select_tools(TOOLS, 'compact')
        compact_wire = len(json.dumps([{'name': n, 'description': d, 'inputSchema': s} for n, d, s in compact], ensure_ascii=False).encode('utf-8'))
        self.assertGreater(full_wire, 250_000)
        self.assertLess(compact_wire, 20_000)
        self.assertLess(len(compact), 20)
        names = {n for n, _, _ in compact}
        self.assertIn('commerce_tool_search', names)
        self.assertIn('commerce_tool_invoke', names)
        self.assertIn('commerce_ozon_accrual_sync', names)

    def test_toolset_selection_and_on_demand_search(self):
        client, mode, toolset = mcp_disclosure.parse_mode(['mcp_server.py', 'codex', '--toolset=finance'], {})
        self.assertEqual((client, mode, toolset), ('codex', 'toolset', 'finance'))
        finance_tools = mcp_disclosure.select_tools(TOOLS, mode, toolset)
        names = {n for n, _, _ in finance_tools}
        self.assertIn('commerce_ozon_accrual_sync', names)
        self.assertIn('commerce_settlement_reconcile', names)
        self.assertNotIn('commerce_crawler_start', names)

        found = mcp_disclosure.search_tools(TOOLS, 'price guard', read_only_check=mcp_server._is_read_only)
        found_names = {item['name'] for item in found['tools']}
        self.assertIn('commerce_ozon_price_guard_read', found_names)
        self.assertIn('commerce_ozon_price_guard_lock', found_names)
        read_item = next(i for i in found['tools'] if i['name'] == 'commerce_ozon_price_guard_read')
        lock_item = next(i for i in found['tools'] if i['name'] == 'commerce_ozon_price_guard_lock')
        self.assertTrue(read_item['read_only'])
        self.assertFalse(lock_item['read_only'])

    def test_stdio_compact_profile_search_and_invoke_roundtrip(self):
        messages = [
            {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2024-11-05'}},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}},
            {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'commerce_tool_search', 'arguments': {'query': 'accrual'}}},
            {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'commerce_tool_invoke', 'arguments': {'tool_name': 'commerce_status', 'arguments': {}}}},
            {'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call', 'params': {'name': 'commerce_tool_invoke', 'arguments': {'tool_name': 'commerce_tool_invoke', 'arguments': {}}}},
        ]
        raw_in = io.BytesIO(('\n'.join(json.dumps(m) for m in messages) + '\n').encode('utf-8'))
        fake_stdin = type('FakeStdin', (), {'buffer': raw_in})()
        out = io.StringIO()
        with patch.object(mcp_server, 'ensure'), \
                patch.object(mcp_server, 'request', return_value={'version': '0.1.0', 'ok': True}) as req, \
                patch.object(sys, 'stdin', fake_stdin), \
                patch.object(sys, 'stdout', out), \
                patch.object(sys, 'argv', ['mcp_server.py', 'test', '--profile=compact']):
            mcp_server.main()
        replies = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(replies), 5)
        listed = replies[1]['result']['tools']
        self.assertLess(len(listed), 20)
        self.assertTrue(any(t['name'] == 'commerce_ozon_accrual_sync' for t in replies[2]['result']['structuredContent']['tools']))
        self.assertFalse(replies[3]['result']['isError'])
        req.assert_called_once_with('commerce_status', {}, 'test')
        # Recursive meta-tool invocation must be rejected.
        self.assertTrue(replies[4]['result']['isError'])

    def test_chrome_companion_native_messaging_framing_and_persistence(self):
        sample = {
            'schema': 'phone-lab-companion-capture-v1',
            'site': '1688',
            'url': 'https://detail.1688.com/offer/123456.html',
            'title': 'Synthetic Organizer',
            'price_text': '¥12.50',
            'images': ['https://example.com/a.jpg', 'javascript:alert(1)'],
            'observed_at': '2026-12-11T08:00:00Z',
            'case_id': 'case_123',
        }
        buf = io.BytesIO()
        native_host.write_native_message(buf, sample)
        buf.seek(0)
        decoded = native_host.read_native_message(buf)
        clean = native_host.validate_capture(decoded)
        self.assertEqual(clean['images'], ['https://example.com/a.jpg'])
        with tempfile.TemporaryDirectory() as folder:
            saved = native_host.persist_capture(clean, folder)
            self.assertTrue(saved['ok'])
            self.assertTrue((Path(folder) / 'companion-captures' / saved['saved_name']).is_file())
        with self.assertRaisesRegex(ValueError, 'companion_invalid_url'):
            native_host.validate_capture({**sample, 'url': 'file:///etc/passwd'})


if __name__ == '__main__':
    unittest.main()
