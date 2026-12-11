"""stdio MCP adapter surface: tool catalogue, read-only classification and schema shape."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
import mcp_server
import service


class McpCatalogTests(unittest.TestCase):
    def catalog(self):
        return {name: (description, schema) for name, description, schema in service.TOOLS}

    def test_every_tool_is_namespaced_unique_and_documented(self):
        names = [name for name, _, _ in service.TOOLS]
        self.assertGreater(len(names), 450)
        self.assertEqual(len(names), len(set(names)))
        for name, description, schema in service.TOOLS:
            with self.subTest(tool=name):
                self.assertTrue(name.startswith('commerce_'))
                self.assertTrue(description.strip())
                self.assertEqual(schema['type'], 'object')
                self.assertIn('additionalProperties', schema)

    def test_ozon_wizard_tools_are_registered_read_only(self):
        catalog = self.catalog()
        for name in ('commerce_ozon_selection_preflight', 'commerce_ozon_dual_economics',
                     'commerce_ozon_candidate_pool', 'commerce_ozon_branch_contribution',
                     'commerce_ozon_receipt_states', 'commerce_ozon_trial_retrospect'):
            with self.subTest(tool=name):
                self.assertIn(name, catalog)
                self.assertIn(name, mcp_server.CONTROL_READ_ONLY)
                self.assertEqual(catalog[name][1]['required'], ['input'])
                self.assertEqual(catalog[name][1]['properties'], {'input': {'type': 'object'}})
        for name in ('commerce_listing_submission_submit', 'commerce_listing_action_submit',
                     'commerce_task_create', 'commerce_agent_start'):
            with self.subTest(tool=name):
                self.assertNotIn(name, mcp_server.CONTROL_READ_ONLY)

    def test_decision_and_lineage_read_sets_are_merged_into_the_read_only_contract(self):
        from decision_checks import READ_ONLY as DECISION_READ_ONLY
        from listing_lineage import READ_ONLY as LINEAGE_READ_ONLY
        self.assertTrue(DECISION_READ_ONLY <= mcp_server.CONTROL_READ_ONLY)
        self.assertTrue(LINEAGE_READ_ONLY <= mcp_server.EVIDENCE_READ_ONLY)
        self.assertFalse(set(DECISION_READ_ONLY) & mcp_server.EVIDENCE_READ_ONLY - LINEAGE_READ_ONLY)

    def test_alert_handling_is_a_local_write_with_exact_source_contract(self):
        catalog = self.catalog()
        name = 'commerce_ops_alert_handle'
        self.assertIn(name, catalog)
        self.assertNotIn(name, mcp_server.CONTROL_READ_ONLY)
        self.assertEqual(catalog[name][1]['required'],
                         ['alert_id', 'action', 'expected_revision', 'idempotency_key', 'source_event_id', 'source_sha256'])
        self.assertEqual(catalog[name][1]['properties']['action']['enum'], ['assign', 'takeover', 'defer', 'resolve'])

    def test_growth_experiment_reads_and_writes_are_separately_classified(self):
        catalog = self.catalog()
        for name in ('commerce_experiment_list', 'commerce_experiment_get', 'commerce_experiment_result'):
            with self.subTest(tool=name):
                self.assertIn(name, catalog)
                self.assertIn(name, mcp_server.CONTROL_READ_ONLY)
        for name in ('commerce_experiment_save', 'commerce_experiment_freeze', 'commerce_experiment_observe'):
            with self.subTest(tool=name):
                self.assertIn(name, catalog)
                self.assertNotIn(name, mcp_server.CONTROL_READ_ONLY)

    def test_sop_reads_and_writes_are_separately_classified(self):
        catalog = self.catalog()
        for name in ('commerce_sop_list', 'commerce_sop_get', 'commerce_sop_search'):
            with self.subTest(tool=name):
                self.assertIn(name, catalog)
                self.assertIn(name, mcp_server.CONTROL_READ_ONLY)
        for name in ('commerce_sop_save', 'commerce_sop_publish', 'commerce_sop_withdraw'):
            with self.subTest(tool=name):
                self.assertIn(name, catalog)
                self.assertNotIn(name, mcp_server.CONTROL_READ_ONLY)

    def test_adapter_does_not_import_a_write_transport(self):
        source = (ROOT / 'mcp_server.py').read_text()
        for forbidden in ('urlopen', 'requests.', 'http.client', 'subprocess'):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == '__main__':
    unittest.main()
