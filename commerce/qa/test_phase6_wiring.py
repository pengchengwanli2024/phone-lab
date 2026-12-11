"""Service, MCP, toolset disclosure, and preflight wiring tests for Phase 6 modules."""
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

import canonical_catalog
import channel_content_policy
import mcp_disclosure
import mcp_server
import release_preflight
from service import Commerce, TOOLS
import verify
import warehouse_lots


PHASE6_TOOLS = (
    'commerce_canonical_catalog_get',
    'commerce_canonical_product_upsert',
    'commerce_market_listing_upsert',
    'commerce_warehouse_lots_get',
    'commerce_warehouse_lot_upsert',
    'commerce_inbound_shipment_upsert',
    'commerce_channel_content_policy_evaluate',
    'commerce_channel_campaign_upsert',
)


class Phase6WiringTests(unittest.TestCase):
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

    def test_all_phase6_tools_registered_with_exact_mcp_annotations(self):
        names = [n for n, _, _ in TOOLS]
        self.assertEqual(len(names), len(set(names)), 'service.TOOLS must not contain duplicate names')
        for tool_name in PHASE6_TOOLS:
            self.assertIn(tool_name, names)

        expected_annotations = {
            'commerce_canonical_catalog_get': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_canonical_product_upsert': {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_market_listing_upsert': {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_warehouse_lots_get': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_warehouse_lot_upsert': {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_inbound_shipment_upsert': {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_channel_content_policy_evaluate': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
            'commerce_channel_campaign_upsert': {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False},
        }
        for tool_name, expected in expected_annotations.items():
            self.assertEqual(mcp_server._tool_annotations(tool_name), expected, tool_name)
            self.assertEqual(mcp_server._is_read_only(tool_name), expected['readOnlyHint'], tool_name)

    def test_mcp_toolset_categorization_search_and_compact_budget(self):
        ops_names = {n for n, _, _ in mcp_disclosure.select_tools(TOOLS, 'toolset', 'ops')}
        listing_names = {n for n, _, _ in mcp_disclosure.select_tools(TOOLS, 'toolset', 'listing')}
        finance_names = {n for n, _, _ in mcp_disclosure.select_tools(TOOLS, 'toolset', 'finance')}
        sourcing_names = {n for n, _, _ in mcp_disclosure.select_tools(TOOLS, 'toolset', 'sourcing')}

        for tool_name in PHASE6_TOOLS:
            self.assertIn(tool_name, ops_names)
        for cat_tool in (
            'commerce_canonical_catalog_get',
            'commerce_canonical_product_upsert',
            'commerce_market_listing_upsert',
        ):
            self.assertIn(cat_tool, listing_names)

        self.assertIn('commerce_warehouse_lots_get', finance_names)
        self.assertIn('commerce_channel_content_policy_evaluate', finance_names)
        self.assertIn('commerce_channel_content_policy_evaluate', sourcing_names)

        compact = mcp_disclosure.select_tools(TOOLS, 'compact')
        compact_wire = len(
            json.dumps(
                [{'name': n, 'description': d, 'inputSchema': s} for n, d, s in compact],
                ensure_ascii=False,
            ).encode('utf-8')
        )
        self.assertEqual(len(compact), 14)
        self.assertLessEqual(compact_wire, 20_000)

        for query, expected_tool, expected_ro in (
            ('canonical_catalog', 'commerce_canonical_catalog_get', True),
            ('market_listing_upsert', 'commerce_market_listing_upsert', False),
            ('warehouse_lots', 'commerce_warehouse_lots_get', True),
            ('inbound_shipment', 'commerce_inbound_shipment_upsert', False),
            ('channel_content_policy', 'commerce_channel_content_policy_evaluate', True),
            ('channel_campaign', 'commerce_channel_campaign_upsert', False),
        ):
            found = mcp_disclosure.search_tools(TOOLS, query, read_only_check=mcp_server._is_read_only)
            hit = next((item for item in found['tools'] if item['name'] == expected_tool), None)
            self.assertIsNotNone(hit, f'expected {expected_tool} in search({query!r})')
            self.assertEqual(hit['read_only'], expected_ro)

    def test_end_to_end_service_invoke_across_all_three_phase6_modules(self):
        # 1. Canonical Catalog wired with live ComplianceVault
        prod = self.app.invoke(
            'commerce_canonical_product_upsert',
            {
                'canonical_sku': 'SKU-P6-1',
                'title': 'Synthetic Desk Organizer',
                'category': 'general',
                'hs_code': '8504.40.95.80',
                'weight_g': 300,
                'unit_cost_cny': '25.00',
                'status': 'active',
                'confirmed': True,
                'idempotency_key': 'p6-prod-1',
            },
            'test',
        )
        self.assertEqual(prod['schema'], canonical_catalog.SCHEMA_PRODUCT_UPSERT)
        self.assertEqual(prod['action'], 'created')

        lst = self.app.invoke(
            'commerce_market_listing_upsert',
            {
                'canonical_sku': 'SKU-P6-1',
                'market_id': 'amazon_us',
                'site_code': 'US',
                'fulfillment_mode': 'FBA',
                'listing_state': 'active',
                'price_amount': '29.99',
                'price_currency': 'USD',
                'confirmed': True,
                'idempotency_key': 'p6-lst-1',
            },
            'test',
        )
        self.assertEqual(lst['schema'], canonical_catalog.SCHEMA_LISTING_UPSERT)
        self.assertEqual(lst['listing']['platform'], 'amazon')

        # Compliance vault empty -> BLOCKED; after HTS_10 -> READY
        cat_blocked = self.app.invoke(
            'commerce_canonical_catalog_get',
            {'canonical_sku': 'SKU-P6-1', 'as_of_date': '2026-06-01'},
            'test',
        )
        self.assertEqual(cat_blocked['schema'], canonical_catalog.SCHEMA_CATALOG)
        self.assertTrue(cat_blocked['products'][0]['listings'][0]['compliance_gate']['vault_available'])
        self.assertEqual(cat_blocked['products'][0]['listings'][0]['readiness'], 'BLOCKED')

        self.app.invoke(
            'commerce_compliance_vault_upsert',
            {
                'sku': 'SKU-P6-1',
                'market_id': 'amazon_us',
                'cert_type': 'HTS_10',
                'certificate_ref': '8504.40.95.80',
                'evidence_sha256': hashlib.sha256(b'p6-hts').hexdigest(),
                'issuer': 'Synthetic Broker',
                'issued_at': '2026-01-01',
                'confirmed': True,
                'idempotency_key': 'p6-hts-1',
            },
            'test',
        )
        cat_ready = self.app.invoke(
            'commerce_canonical_catalog_get',
            {'canonical_sku': 'SKU-P6-1', 'as_of_date': '2026-06-01'},
            'test',
        )
        self.assertEqual(cat_ready['products'][0]['listings'][0]['readiness'], 'READY')

        # 2. Warehouse Lots & Inbound Shipments
        lot = self.app.invoke(
            'commerce_warehouse_lot_upsert',
            {
                'canonical_sku': 'SKU-P6-1',
                'warehouse_code': 'CN-SZ-01',
                'warehouse_type': 'cn_staging',
                'market_id': 'cn_origin',
                'qty_received': 100,
                'cost_currency': 'USD',
                'unit_purchase_cost': '4.00',
                'unit_freight_cost': '0.00',
                'unit_duty_cost': '0.00',
                'unit_prep_cost': '0.50',
                'received_at': '2026-05-01',
                'confirmed': True,
                'idempotency_key': 'p6-lot-1',
            },
            'test',
        )
        self.assertEqual(lot['schema'], warehouse_lots.SCHEMA_LOT_UPSERT)
        self.assertEqual(lot['action'], 'created')

        ship = self.app.invoke(
            'commerce_inbound_shipment_upsert',
            {
                'source_lot_id': lot['lot']['lot_id'],
                'canonical_sku': 'SKU-P6-1',
                'dest_warehouse_code': 'FBA-ONT8',
                'dest_warehouse_type': 'fba',
                'dest_market_id': 'amazon_us',
                'qty_shipped': 40,
                'cost_currency': 'USD',
                'freight_total': '80.00',
                'duty_total': '20.00',
                'transit_days_est': 18,
                'status': 'in_transit',
                'dispatched_at': '2026-05-10',
                'confirmed': True,
                'idempotency_key': 'p6-ship-1',
            },
            'test',
        )
        self.assertEqual(ship['schema'], warehouse_lots.SCHEMA_SHIPMENT_UPSERT)
        self.assertEqual(ship['source_lot']['qty_reserved'], 40)

        wl_report = self.app.invoke(
            'commerce_warehouse_lots_get',
            {'canonical_sku': 'SKU-P6-1', 'daily_sales_velocity': '2.00'},
            'test',
        )
        self.assertEqual(wl_report['schema'], warehouse_lots.SCHEMA_GET)
        self.assertEqual(wl_report['summary']['lot_count'], 1)
        self.assertEqual(wl_report['summary']['in_transit_shipment_count'], 1)

        # 3. Channel Content Policy & MENA Campaign Upsert
        camp = self.app.invoke(
            'commerce_channel_campaign_upsert',
            {
                'canonical_sku': 'SKU-P6-1',
                'market_id': 'tiktok_me',
                'campaign_type': 'spark_ads_dtc',
                'checkout_channel': 'salla',
                'bnpl_provider': 'tabby',
                'currency': 'SAR',
                'budget_cap': '500.00',
                'ad_spend': '120.00',
                'sample_cost': '50.00',
                'affiliate_commission': '30.00',
                'confirmed': True,
                'idempotency_key': 'p6-camp-1',
            },
            'test',
        )
        self.assertEqual(camp['schema'], channel_content_policy.SCHEMA_CAMPAIGN_UPSERT)
        self.assertEqual(camp['action'], 'created')

        pol = self.app.invoke(
            'commerce_channel_content_policy_evaluate',
            {
                'market_id': 'tiktok_me',
                'canonical_sku': 'SKU-P6-1',
                'checkout_channel': 'salla',
                'bnpl_provider': 'tabby',
                'currency': 'SAR',
                'budget_cap': '500.00',
                'ad_spend': '120.00',
                'sample_cost': '50.00',
                'affiliate_commission': '30.00',
            },
            'test',
        )
        self.assertEqual(pol['schema'], channel_content_policy.SCHEMA_EVALUATE)
        self.assertTrue(pol['read_only'])

    def test_release_preflight_owned_and_verify_full_modules_include_phase6(self):
        owned_set = set(release_preflight.OWNED)
        self.assertEqual(len(release_preflight.OWNED), len(owned_set), 'OWNED must not contain duplicates')
        for rel in (
            'commerce/canonical_catalog.py',
            'commerce/warehouse_lots.py',
            'commerce/channel_content_policy.py',
            'commerce/qa/test_canonical_catalog.py',
            'commerce/qa/test_warehouse_lots.py',
            'commerce/qa/test_channel_content_policy.py',
            'commerce/qa/test_phase6_wiring.py',
            'commerce/workbench/src/canonical-catalog-panel.tsx',
            'commerce/workbench/src/warehouse-lots-panel.tsx',
            'commerce/workbench/tests/canonical-catalog-panel.test.mjs',
            'commerce/workbench/tests/warehouse-lots-panel.test.mjs',
        ):
            self.assertIn(rel, owned_set, f'missing from release_preflight.OWNED: {rel}')
            self.assertTrue((ROOT / rel).is_file(), f'OWNED file missing on disk: {rel}')

        full_set = set(verify.FULL_MODULES)
        self.assertEqual(len(verify.FULL_MODULES), len(full_set), 'FULL_MODULES must not contain duplicates')
        for mod_name in (
            'test_canonical_catalog',
            'test_warehouse_lots',
            'test_channel_content_policy',
            'test_phase6_wiring',
        ):
            self.assertIn(mod_name, full_set, f'missing from verify.FULL_MODULES: {mod_name}')


if __name__ == '__main__':
    unittest.main()
