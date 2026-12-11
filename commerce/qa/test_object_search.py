"""Exact read-only object lookup without cross-mode or payload leakage."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce


class ObjectSearchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.temp.name)
        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO org_cases VALUES(?,?,?,?,?,?)',
                (
                    'demo-product',
                    'ozon-demo',
                    'demo-row',
                    json.dumps(
                        {
                            'platform': 'ozon',
                            'market': 'RU',
                            'store_ref': 'store-demo',
                            'sku': 'DEMO-SKU',
                            'label': '演示保温杯',
                            'synthetic': True,
                        }
                    ),
                    'CNY',
                    '2026-11-29',
                ),
            )
            db.execute(
                'INSERT INTO org_cases VALUES(?,?,?,?,?,?)',
                (
                    'live-product',
                    'ozon-live',
                    'live-row',
                    json.dumps(
                        {
                            'platform': 'ozon',
                            'market': 'RU',
                            'store_ref': 'store-live',
                            'sku': 'LIVE-SKU',
                            'label': '真实收纳盒',
                        }
                    ),
                    'CNY',
                    '2026-11-29',
                ),
            )
        self.demo_task = self.app.invoke(
            'commerce_task_create',
            {
                'idempotency_key': 'object-search-demo-task',
                'kind': 'analysis',
                'input': {
                    'title': '演示任务：核对保温杯',
                    'organization_case': 'demo-product',
                    'demo': True,
                    'private_note': '不应进入检索摘要',
                },
            },
            'test',
        )
        self.live_task = self.app.invoke(
            'commerce_task_create',
            {
                'idempotency_key': 'object-search-live-task',
                'kind': 'analysis',
                'input': {
                    'title': '真实任务：核对收纳盒',
                    'organization_case': 'live-product',
                },
            },
            'test',
        )

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.temp.cleanup()

    def search(self, query, demo, limit=24):
        return self.app.invoke(
            'commerce_object_search',
            {'query': query, 'demo': demo, 'limit': limit},
            'test',
        )

    def access(self, store='store-demo', scopes=('summary',)):
        member = self.app.invoke(
            'commerce_team_member_save',
            {
                'member': {'label': 'synthetic-object-reader'},
                'expected_revision': 0,
                'confirmed': True,
                'idempotency_key': 'member',
            },
            'test',
        )['members'][0]
        member = self.app.invoke(
            'commerce_team_member_enable',
            {
                'member_id': member['id'],
                'expected_revision': member['revision'],
                'enabled': True,
                'confirmed': True,
                'idempotency_key': 'enable-member',
            },
            'test',
        )['members'][0]
        grant = self.app.invoke(
            'commerce_team_grant_save',
            {
                'grant': {
                    'member_id': member['id'],
                    'platform': 'ozon',
                    'store_ref': store,
                    'market': 'RU',
                    'actions': ['read'],
                    'data_scopes': list(scopes),
                },
                'expected_revision': 0,
                'confirmed': True,
                'idempotency_key': 'grant',
            },
            'test',
        )['grants'][0]
        grant = self.app.invoke(
            'commerce_team_grant_enable',
            {
                'grant_id': grant['id'],
                'expected_revision': grant['revision'],
                'enabled': True,
                'confirmed': True,
                'idempotency_key': 'enable-grant',
            },
            'test',
        )['grants'][0]
        return member, grant

    def test_exact_ids_open_original_task_and_product_without_payload(self):
        task_result = self.search(self.demo_task['id'], True)
        task = next(
            item
            for item in task_result['items']
            if item['source'] == 'task_ledger'
        )
        self.assertEqual(task['scope']['case_id'], 'demo-product')
        self.assertEqual(task['route']['tab'], 'tasks')
        self.assertFalse(task['actions_enabled'])
        self.assertNotIn('private_note', json.dumps(task_result, ensure_ascii=False))
        self.assertNotIn('不应进入检索摘要', json.dumps(task_result, ensure_ascii=False))

        product_result = self.search('DEMO-SKU', True)
        product = next(
            item
            for item in product_result['items']
            if item['kind'] == 'product'
        )
        self.assertEqual(product['id'], 'demo-product')
        self.assertEqual(product['route'], {'tab': 'workspace', 'case_id': 'demo-product'})
        self.assertEqual(product['scope']['store_ref'], 'store-demo')
        self.assertFalse(product_result['external_execution_allowed'])

    def test_demo_and_live_objects_never_cross_modes(self):
        demo = self.search('演示', True)
        self.assertEqual(
            {
                item['scope']['case_id']
                for item in demo['items']
                if item['kind'] in ('task', 'product')
            },
            {'demo-product'},
        )
        live = self.search('真实', False)
        self.assertEqual(
            {
                item['scope']['case_id']
                for item in live['items']
                if item['kind'] in ('task', 'product')
            },
            {'live-product'},
        )
        self.assertEqual(self.search('demo-product', False)['items'], [])
        self.assertEqual(self.search('SIM-1001', False)['items'], [])

    def test_order_number_returns_synthetic_original_route(self):
        result = self.search('SIM-1001', True)
        order = next(item for item in result['items'] if item['kind'] == 'order')
        self.assertEqual(order['route']['tab'], 'orders')
        self.assertEqual(order['route']['case_id'], 'SIM-1001')
        self.assertEqual(order['source'], 'synthetic')
        self.assertFalse(order['actions_enabled'])

    def test_query_validation_limit_and_truncation_are_explicit(self):
        for query in ('', 'x', 'bad\x00query', 'x' * 121):
            with self.assertRaisesRegex(
                ValueError,
                '(invalid_query|object_search_invalid_query)',
            ):
                self.search(query, True)
        with self.assertRaisesRegex(
            ValueError,
            '(invalid_demo|object_search_invalid_mode)',
        ):
            self.app.invoke(
                'commerce_object_search',
                {'query': '演示', 'demo': 'true'},
                'test',
            )
        result = self.search('演示', True, limit=1)
        self.assertLessEqual(len(result['items']), 1)
        self.assertTrue(result['truncated'])
        self.assertEqual(result['counts']['product'], 1)

    def test_tool_is_registered_read_only(self):
        import mcp_server
        from service import TOOLS

        self.assertIn('commerce_object_search', {item[0] for item in TOOLS})
        self.assertIn('commerce_object_search', mcp_server.CONTROL_READ_ONLY)

    def test_member_search_only_returns_exact_read_summary_store_scope(self):
        member, grant = self.access()
        result = self.app.invoke(
            'commerce_object_search',
            {'query': '演示', 'demo': True, 'member_id': member['id']},
            'test',
        )
        self.assertEqual(
            {item['scope']['store_ref'] for item in result['items']},
            {'store-demo'},
        )
        self.assertTrue(
            all(
                item['kind'] in ('task', 'product')
                and item['scope']['case_id'] == 'demo-product'
                for item in result['items']
            )
        )
        self.assertEqual(result['authorization']['member_id'], member['id'])
        self.assertEqual(result['authorization']['matching_grant_count'], 1)
        self.assertFalse(result['authorization']['remote_access_enabled'])
        self.assertFalse(result['authorization']['effective_allowed'])
        self.assertNotIn('store-live', json.dumps(result))

        live = self.app.invoke(
            'commerce_object_search',
            {'query': '真实', 'demo': False, 'member_id': member['id']},
            'test',
        )
        self.assertEqual(live['items'], [])

    def test_missing_summary_scope_blocks_member_search(self):
        member, _ = self.access(scopes=('evidence',))
        result = self.app.invoke(
            'commerce_object_search',
            {'query': '演示', 'demo': True, 'member_id': member['id']},
            'test',
        )
        self.assertEqual(result['items'], [])
        self.assertEqual(result['authorization']['matching_grant_count'], 0)

    def test_disabled_member_or_revoked_grant_fails_closed(self):
        member, grant = self.access()
        revoked = self.app.invoke(
            'commerce_team_grant_revoke',
            {
                'grant_id': grant['id'],
                'expected_revision': grant['revision'],
                'confirmed': True,
                'idempotency_key': 'revoke-grant',
            },
            'test',
        )['grants'][0]
        result = self.app.invoke(
            'commerce_object_search',
            {'query': '演示', 'demo': True, 'member_id': member['id']},
            'test',
        )
        self.assertEqual(result['items'], [])
        self.assertEqual(result['authorization']['matching_grant_count'], 0)
        current = next(item for item in self.app.team_access.get()['members'] if item['id'] == member['id'])
        self.app.invoke(
            'commerce_team_member_enable',
            {
                'member_id': member['id'],
                'expected_revision': current['revision'],
                'enabled': False,
                'confirmed': True,
                'idempotency_key': 'disable',
            },
            'test',
        )
        with self.assertRaisesRegex(ValueError, 'member_unavailable'):
            self.app.invoke(
                'commerce_object_search',
                {'query': '演示', 'demo': True, 'member_id': member['id']},
                'test',
            )


if __name__ == '__main__':
    unittest.main()
