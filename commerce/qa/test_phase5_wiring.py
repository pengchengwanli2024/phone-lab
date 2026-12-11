"""Service, MCP, toolset disclosure, and preflight wiring tests for Phase 5 modules."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))

import compliance_vault
import mcp_disclosure
import mcp_server
import north_star_kpis
import phase5_alerts
import platform_oauth
import release_preflight
from service import Commerce, TOOLS
import verify


PHASE5_TOOLS = (
    'commerce_compliance_vault_get',
    'commerce_compliance_vault_upsert',
    'commerce_compliance_gate_evaluate',
    'commerce_compliance_vault_expiring',
    'commerce_platform_oauth_status',
    'commerce_north_star_scorecard_get',
    'commerce_phase5_alerts_preview',
    'commerce_phase5_alerts_sync',
)


class Phase5WiringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.tmp.name)

    def tearDown(self):
        try:
            self.app.autonomy.stop()
        finally:
            try:
                self.app.feishu_longconn.stop()
            finally:
                self.app.core.close()
                self.tmp.cleanup()

    def test_all_phase5_tools_registered_with_exact_mcp_annotations(self):
        names = [n for n, _, _ in TOOLS]
        self.assertEqual(len(names), len(set(names)), 'service.TOOLS must not contain duplicate names')
        for tool_name in PHASE5_TOOLS:
            self.assertIn(tool_name, names)

        expected_annotations = {
            'commerce_compliance_vault_get': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_compliance_vault_upsert': {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_compliance_gate_evaluate': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_compliance_vault_expiring': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_platform_oauth_status': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_north_star_scorecard_get': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_phase5_alerts_preview': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_phase5_alerts_sync': {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': True},
        }
        for tool_name, expected in expected_annotations.items():
            self.assertEqual(mcp_server._tool_annotations(tool_name), expected, tool_name)
            self.assertEqual(mcp_server._is_read_only(tool_name), expected['readOnlyHint'], tool_name)

    def test_mcp_toolset_categorization_search_and_compact_budget(self):
        ops_names = {n for n, _, _ in mcp_disclosure.select_tools(TOOLS, 'toolset', 'ops')}
        listing_names = {n for n, _, _ in mcp_disclosure.select_tools(TOOLS, 'toolset', 'listing')}
        finance_names = {n for n, _, _ in mcp_disclosure.select_tools(TOOLS, 'toolset', 'finance')}
        system_names = {n for n, _, _ in mcp_disclosure.select_tools(TOOLS, 'toolset', 'system')}

        for comp_tool in (
            'commerce_compliance_vault_get',
            'commerce_compliance_vault_upsert',
            'commerce_compliance_gate_evaluate',
            'commerce_compliance_vault_expiring',
        ):
            self.assertIn(comp_tool, ops_names)
            self.assertIn(comp_tool, listing_names)

        self.assertIn('commerce_platform_oauth_status', ops_names)
        self.assertIn('commerce_platform_oauth_status', system_names)

        self.assertIn('commerce_north_star_scorecard_get', ops_names)
        self.assertIn('commerce_north_star_scorecard_get', finance_names)

        self.assertIn('commerce_phase5_alerts_preview', ops_names)
        self.assertIn('commerce_phase5_alerts_sync', ops_names)

        compact = mcp_disclosure.select_tools(TOOLS, 'compact')
        compact_wire = len(
            json.dumps(
                [{'name': n, 'description': d, 'inputSchema': s} for n, d, s in compact],
                ensure_ascii=False,
            ).encode('utf-8')
        )
        self.assertLessEqual(compact_wire, 20_000)

        for query, expected_tool, expected_ro in (
            ('compliance_vault', 'commerce_compliance_vault_upsert', False),
            ('compliance_gate', 'commerce_compliance_gate_evaluate', True),
            ('platform_oauth', 'commerce_platform_oauth_status', True),
            ('north_star_scorecard', 'commerce_north_star_scorecard_get', True),
            ('phase5_alerts', 'commerce_phase5_alerts_preview', True),
            ('phase5_alerts', 'commerce_phase5_alerts_sync', False),
        ):
            found = mcp_disclosure.search_tools(TOOLS, query, read_only_check=mcp_server._is_read_only)
            hit = next((item for item in found['tools'] if item['name'] == expected_tool), None)
            self.assertIsNotNone(hit, f'expected {expected_tool} in search({query!r})')
            self.assertEqual(hit['read_only'], expected_ro)

    def test_end_to_end_service_invoke_across_all_three_phase5_modules(self):
        # 1. Compliance Vault: empty gate BLOCKED -> confirmed upsert -> gate PASS -> get & expiring
        gate_before = self.app.invoke(
            'commerce_compliance_gate_evaluate',
            {'sku': 'SKU-P5-1', 'market_id': 'amazon_us', 'as_of_date': '2026-06-01'},
            'test',
        )
        self.assertEqual(gate_before['schema'], compliance_vault.SCHEMA_GATE)
        self.assertEqual(gate_before['status'], 'BLOCKED')
        self.assertEqual(gate_before['missing_certs'], ['HTS_10'])

        ev_sha = hashlib.sha256(b'phase5-hts-evidence').hexdigest()
        up = self.app.invoke(
            'commerce_compliance_vault_upsert',
            {
                'sku': 'SKU-P5-1',
                'market_id': 'amazon_us',
                'cert_type': 'HTS_10',
                'certificate_ref': '8504.40.95.80',
                'evidence_sha256': ev_sha,
                'issuer': 'Synthetic Customs Broker',
                'issued_at': '2026-01-01',
                'expires_at': '2026-06-20',
                'confirmed': True,
                'idempotency_key': 'p5-wire-hts-1',
                'as_of_date': '2026-06-01',
            },
            'test',
        )
        self.assertEqual(up['schema'], compliance_vault.SCHEMA_UPSERT)
        self.assertEqual(up['action'], 'created')
        self.assertFalse(up['reused'])

        gate_after = self.app.invoke(
            'commerce_compliance_gate_evaluate',
            {'sku': 'SKU-P5-1', 'market_id': 'amazon_us', 'as_of_date': '2026-06-01'},
            'test',
        )
        self.assertEqual(gate_after['status'], 'PASS')
        self.assertEqual(gate_after['expiring_reasons'], ['expiring_within_30d:HTS_10:19d'])

        listed = self.app.invoke(
            'commerce_compliance_vault_get',
            {'sku': 'SKU-P5-1', 'as_of_date': '2026-06-01'},
            'test',
        )
        self.assertEqual(listed['count'], 1)
        self.assertEqual(listed['summary']['expiring_soon_count'], 1)

        expiring = self.app.invoke(
            'commerce_compliance_vault_expiring',
            {'within_days': 30, 'as_of_date': '2026-06-01'},
            'test',
        )
        self.assertEqual(expiring['count'], 1)
        self.assertEqual(expiring['items'][0]['sku'], 'SKU-P5-1')

        # 2. Platform OAuth Status: read-only, zero secrets, empty clean state
        oauth = self.app.invoke('commerce_platform_oauth_status', {}, 'test')
        self.assertEqual(oauth['schema'], 'commerce-platform-oauth-status-v1')
        self.assertTrue(oauth['read_only'])
        self.assertTrue(oauth['secrets_redacted'])
        self.assertFalse(oauth['external_execution_allowed'])
        self.assertEqual(oauth['summary']['total'], 0)

        # 3. North-Star KPI Scorecard: read-only, 8 KPIs + 3 M1/M2/M3 gates
        scorecard = self.app.invoke(
            'commerce_north_star_scorecard_get',
            {'window_days': 30, 'mode': 'live'},
            'test',
        )
        self.assertEqual(scorecard['schema'], north_star_kpis.SCHEMA)
        self.assertTrue(scorecard['read_only'])
        self.assertFalse(scorecard['external_execution_allowed'])
        self.assertEqual(len(scorecard['kpis']), 8)
        self.assertEqual([g['stage'] for g in scorecard['gates']], ['M1', 'M2', 'M3'])

        # 4. Phase 5 Alerts: zero-write preview + dry-run sync into ops_alerts
        with self.app.core.db() as db:
            ops_before = db.execute('SELECT COUNT(*) FROM ops_alerts').fetchone()[0]
        preview = self.app.invoke(
            'commerce_phase5_alerts_preview',
            {'within_days': 30, 'as_of_date': '2026-06-01'},
            'test',
        )
        self.assertEqual(preview['schema'], phase5_alerts.SCHEMA_PREVIEW)
        self.assertTrue(preview['read_only'])
        self.assertGreaterEqual(preview['summary']['active_candidates'], 1)
        with self.app.core.db() as db:
            ops_after_preview = db.execute('SELECT COUNT(*) FROM ops_alerts').fetchone()[0]
        self.assertEqual(ops_before, ops_after_preview)

        synced = self.app.invoke(
            'commerce_phase5_alerts_sync',
            {'within_days': 30, 'as_of_date': '2026-06-01', 'push_feishu': False},
            'test',
        )
        self.assertEqual(synced['schema'], phase5_alerts.SCHEMA_SYNC)
        self.assertEqual(len(synced['created']), 1)
        self.assertTrue(synced['dry_run_feishu'])
        self.assertFalse(synced['external_execution_performed'])

    def test_release_preflight_owned_and_verify_full_modules_include_phase5(self):
        owned_set = set(release_preflight.OWNED)
        self.assertEqual(len(release_preflight.OWNED), len(owned_set), 'OWNED must not contain duplicates')
        for rel in (
            'commerce/compliance_vault.py',
            'commerce/platform_oauth.py',
            'commerce/north_star_kpis.py',
            'commerce/phase5_alerts.py',
            'commerce/qa/test_compliance_vault.py',
            'commerce/qa/test_platform_oauth.py',
            'commerce/qa/test_north_star_kpis.py',
            'commerce/qa/test_phase5_alerts.py',
            'commerce/qa/test_phase5_wiring.py',
            'commerce/workbench/src/compliance-vault-panel.tsx',
            'commerce/workbench/src/north-star-scorecard-panel.tsx',
            'commerce/workbench/src/platform-oauth-status-panel.tsx',
            'commerce/workbench/tests/compliance-vault-panel.test.mjs',
            'commerce/workbench/tests/north-star-scorecard-panel.test.mjs',
            'commerce/workbench/tests/platform-oauth-status-panel.test.mjs',
        ):
            self.assertIn(rel, owned_set, f'missing from release_preflight.OWNED: {rel}')
            self.assertTrue((ROOT / rel).is_file(), f'OWNED file missing on disk: {rel}')

        full_set = set(verify.FULL_MODULES)
        self.assertEqual(len(verify.FULL_MODULES), len(full_set), 'FULL_MODULES must not contain duplicates')
        for mod_name in (
            'test_compliance_vault',
            'test_platform_oauth',
            'test_north_star_kpis',
            'test_phase5_alerts',
            'test_phase5_wiring',
        ):
            self.assertIn(mod_name, full_set, f'missing from verify.FULL_MODULES: {mod_name}')


if __name__ == '__main__':
    unittest.main()
