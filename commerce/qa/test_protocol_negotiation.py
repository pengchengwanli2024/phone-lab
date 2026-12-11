"""Pinned protocol negotiation is explicit, bounded and never upgrades host claims to evidence."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce, TOOLS
from a2ui.cost import CATALOG_ID
from protocols import a2ui
import protocol_negotiation


class ProtocolNegotiationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.temp.name)

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.temp.cleanup()

    def call(self, **args):
        return self.app.invoke('commerce_protocol_status', args, 'test')

    def test_inventory_contains_exact_pinned_versions_and_unsupported_features(self):
        value = self.call()
        self.assertEqual(value['mcp']['supported_versions'], list(protocol_negotiation.MCP_VERSIONS))
        self.assertTrue(value['mcp']['subset']['tools'])
        self.assertFalse(value['mcp']['subset']['server_push'])
        self.assertEqual(len(value['a2ui']['supported']), 2)
        self.assertEqual(value['a2a']['supported_versions'], ['0.3.0'])
        self.assertFalse(value['a2a']['subset']['streaming'])
        self.assertFalse(value['a2a']['subset']['push_notifications'])
        self.assertFalse(value['external_execution_allowed'])

    def test_supported_declaration_selects_native_a2ui_without_claiming_native_rendering(self):
        value = self.call(client={
            'mcp_version': '2025-11-25',
            'a2ui_version': '1.0',
            'a2ui_catalog_id': CATALOG_ID,
            'a2a_version': '0.3.0',
            'native_rendering': True,
        })
        self.assertEqual(value['mcp']['selected_version'], '2025-11-25')
        self.assertEqual(value['a2ui']['selected']['mode'], 'native_cost_catalog')
        self.assertEqual(value['a2a']['selected_version'], '0.3.0')
        self.assertTrue(value['host_native_rendering']['declared'])
        self.assertEqual(value['host_native_rendering']['verification'], 'not_verified_by_declaration')

    def test_legacy_a2ui_standard_catalog_remains_an_explicit_subset(self):
        value = self.call(client={
            'a2ui_version': a2ui.VERSION,
            'a2ui_catalog_id': a2ui.CATALOG,
        })
        selected = value['a2ui']['selected']
        self.assertEqual(selected['mode'], 'legacy_standard_catalog_subset')
        self.assertIn('TextField', value['a2ui']['supported'][1]['subset'])
        self.assertFalse(selected['downgraded'])

    def test_unknown_versions_degrade_deterministically_and_do_not_substitute_protocols(self):
        value = self.call(client={
            'mcp_version': '2099-01-01',
            'a2ui_version': '9.0',
            'a2ui_catalog_id': 'https://invalid.example/catalog',
            'a2a_version': '9.0',
        })
        self.assertEqual(value['mcp']['selected_version'], '2024-11-05')
        self.assertTrue(value['mcp']['downgraded'])
        self.assertEqual(value['a2ui']['selected']['mode'], 'standard_cost_form')
        self.assertTrue(value['a2ui']['selected']['downgraded'])
        self.assertIsNone(value['a2a']['selected_version'])
        self.assertTrue(value['a2a']['downgraded'])
        self.assertEqual(value['a2a']['fallback'], 'text_or_standard_form_outside_a2a')

    def test_invalid_or_extra_client_declaration_is_rejected(self):
        for client in (
            {'mcp_version': ''},
            {'a2ui_version': '1.0'},
            {'native_rendering': 'yes'},
            {'capabilities': {'root': True}},
            {'mcp_version': 'x' * 50},
        ):
            with self.subTest(client=client), self.assertRaises(ValueError):
                self.call(client=client)
        with self.assertRaises(ValueError):
            self.app.invoke('commerce_protocol_status', {'unauthorized': True}, 'test')

    def test_tool_is_registered_and_read_only(self):
        self.assertIn('commerce_protocol_status', {row[0] for row in TOOLS})
        import mcp_server
        self.assertIn('commerce_protocol_status', mcp_server.CONTROL_READ_ONLY)


if __name__ == '__main__':
    unittest.main()
