"""Unit tests for Ozon 2026 accrual finance reads, live-order settlement bridge, and anti-auto-action price lock."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce
import ozon_reader
from ozon_finance_guard import (
    PRICE_WRITE_PATH,
    build_price_lock_body,
    classify_accrual_category,
    post_price_lock_once,
)
from research import canonical, digest

SECRET = 'synthetic-ozon-finance-key'


class OzonFinanceGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = Commerce(Path(self.tmp.name))
        self.app.live.configure({
            'fulfillment_modes': ['OGL'],
            'ozon_client_id': '123456',
            'ozon_api_key': SECRET,
        })

    def test_accrual_sync_paginates_2026_endpoints_and_projects_settlement_lines(self):
        calls = []

        def fake_reader(path, body, client_id, api_key):
            calls.append((path, dict(body)))
            if path == '/v1/finance/accrual/by-day':
                if not body.get('last_id'):
                    payload = {
                        'result': {
                            'accruals': [{
                                'accrual_id': 'ACC-1',
                                'posting_number': 'SYN-POST-1',
                                'operation_type': 'OperationAgentDeliveredToCustomer',
                                'accrual_date': '2026-12-01T10:00:00Z',
                                'currency_code': 'RUB',
                                'offer_id': 'XR0005',
                                'amount': '1990.00',
                                'services': [
                                    {'name': 'MarketplaceServiceItemFulfillment', 'price': '-185.50'},
                                    {'name': 'MarketplaceServiceCommission', 'price': '-298.50'},
                                ],
                            }],
                            'last_id': 'cursor-2',
                        }
                    }
                else:
                    payload = {'result': {'accruals': [], 'last_id': ''}}
                return payload, digest(canonical(payload))
            if path == '/v1/finance/accrual/types':
                payload = {'result': [{'type': 'OperationAgentDeliveredToCustomer', 'name': 'Delivery'}]}
                return payload, digest(canonical(payload))
            raise AssertionError('unexpected path ' + path)

        self.app.ozon_finance_guard.reader = fake_reader
        res = self.app.invoke('commerce_ozon_accrual_sync', {
            'date_from': '2026-12-01',
            'date_to': '2026-12-10',
        }, 'test')
        self.assertEqual(res['accrual_count'], 1)
        self.assertEqual(res['settlement_line_count'], 3)
        categories = [line['category'] for line in res['settlement_lines']]
        self.assertEqual(categories, ['sale', 'fulfillment', 'commission'])
        self.assertEqual([c[0] for c in calls], [
            '/v1/finance/accrual/by-day',
            '/v1/finance/accrual/by-day',
            '/v1/finance/accrual/types',
        ])
        self.assertEqual(classify_accrual_category('MarketplaceMarketingActionCost'), 'advertising')
        self.assertEqual(classify_accrual_category('ClientReturnAgentOperation'), 'return')

    def test_price_guard_read_detects_auto_action_risk(self):
        def fake_reader(path, body, client_id, api_key):
            self.assertEqual(path, '/v5/product/info/prices')
            payload = {
                'items': [
                    {'product_id': 10, 'offer_id': 'SAFE-1', 'price': {'price': '1500', 'min_price': '1200', 'currency_code': 'RUB', 'auto_action_enabled': 'DISABLED'}},
                    {'product_id': 11, 'offer_id': 'RISK-1', 'price': {'price': '1500', 'min_price': '0', 'currency_code': 'RUB', 'auto_action_enabled': 'ENABLED'}},
                ]
            }
            return payload, digest(canonical(payload))

        self.app.ozon_finance_guard.reader = fake_reader
        res = self.app.invoke('commerce_ozon_price_guard_read', {'offer_ids': ['SAFE-1', 'RISK-1']}, 'test')
        self.assertEqual(res['total'], 2)
        self.assertEqual(res['auto_action_risk_count'], 1)
        self.assertFalse(res['items'][0]['auto_action_risk'])
        self.assertTrue(res['items'][1]['auto_action_risk'])

    def test_price_guard_lock_enforces_floor_confirmation_idempotency_and_status_classification(self):
        with self.assertRaisesRegex(ValueError, 'price_below_floor'):
            build_price_lock_body(offer_id='XR0005', price='900', min_price='1200', currency_code='RUB')

        body = build_price_lock_body(offer_id='XR0005', price='1500', min_price='1200', currency_code='RUB')
        self.assertEqual(body['prices'][0]['auto_action_enabled'], 'DISABLED')
        self.assertTrue(body['prices'][0]['min_price_for_auto_actions_enabled'])

        for status, expected in ((400, 'ozon_write_rejected'), (403, 'ozon_auth_or_permission'), (429, 'ozon_rate_limited'), (502, 'ozon_write_outcome_unknown')):
            conn = MagicMock()
            resp = MagicMock(status=status)
            resp.read.return_value = b'{}'
            conn.getresponse.return_value = resp
            with patch('ozon_finance_guard.connection', return_value=conn):
                with self.assertRaisesRegex(ozon_reader.ConnectionIssue, expected):
                    post_price_lock_once(body, '123456', SECRET)
            self.assertEqual(conn.request.call_args.args[:2], ('POST', PRICE_WRITE_PATH))

        writes = []
        def fake_writer(payload, cid, key):
            writes.append(payload)
            return {'result': [{'offer_id': 'XR0005', 'updated': True, 'errors': []}]}, 'd' * 64

        self.app.ozon_finance_guard.writer = fake_writer
        with self.assertRaisesRegex(ValueError, 'confirmation_required'):
            self.app.invoke('commerce_ozon_price_guard_lock', {
                'offer_id': 'XR0005', 'price': '1500', 'min_price': '1200', 'currency_code': 'RUB',
                'operator': 'Owner', 'confirmed': False, 'idempotency_key': 'lock-1',
            }, 'test')
        first = self.app.invoke('commerce_ozon_price_guard_lock', {
            'offer_id': 'XR0005', 'price': '1500', 'min_price': '1200', 'currency_code': 'RUB',
            'operator': 'Owner', 'confirmed': True, 'idempotency_key': 'lock-1',
        }, 'test')
        self.assertEqual(first['status'], 'accepted')
        replay = self.app.invoke('commerce_ozon_price_guard_lock', {
            'offer_id': 'XR0005', 'price': '1500', 'min_price': '1200', 'currency_code': 'RUB',
            'operator': 'Owner', 'confirmed': True, 'idempotency_key': 'lock-1',
        }, 'test')
        self.assertEqual(replay['id'], first['id'])
        self.assertEqual(len(writes), 1)
        with self.assertRaisesRegex(ValueError, 'idempotency_conflict'):
            self.app.invoke('commerce_ozon_price_guard_lock', {
                'offer_id': 'XR0005', 'price': '1600', 'min_price': '1200', 'currency_code': 'RUB',
                'operator': 'Owner', 'confirmed': True, 'idempotency_key': 'lock-1',
            }, 'test')

    def test_settlement_reconciliation_bridges_live_synced_ozon_orders(self):
        cfg = self.app.live.config()
        raw = {
            'posting_number': 'SYN-LIVE-ORD-1',
            'status': 'delivered',
            'in_process_at': '2026-12-01T10:00:00+00:00',
            'products': [{'sku': 555, 'offer_id': 'XR0005', 'quantity': 2, 'name': 'Pen'}],
            'financial_data': {'products': [{'product_id': 555, 'price': 1000, 'currency_code': 'RUB', 'payout': 1600, 'commission_amount': -300}]},
            'delivery_method': {'warehouse_id': 1},
        }
        projected = ozon_reader.order_projection(raw, 'OGL')
        batch_doc = {
            'kind': 'orders', 'records': [projected],
            'evidence': [{'endpoint': ozon_reader.ENDPOINTS['OGL'], 'response_sha256': 'a' * 64, 'received_at': '2026-12-01T12:00:00+00:00', 'page': 0, 'count': 1}],
            'observed_at': '2026-12-01T12:00:00+00:00', 'complete': True,
            'privacy': 'projected_fields_only_no_buyer_identity', 'coverage_days': 30,
        }
        self.app.live._publish(cfg['connection_id'], 'orders', batch_doc, cfg, False)
        csv_text = (
            'entry_id,order_id,line_id,category,occurred_at,amount,currency,document_ref,description,settlement_ref\n'
            'E1,SYN-LIVE-ORD-1,XR0005,sale,2026-12-01,2000.00,RUB,DOC-1,Ozon sale,SET-1\n'
            'E2,SYN-LIVE-ORD-1,XR0005,commission,2026-12-01,-300.00,RUB,DOC-1,Ozon comm,SET-1\n'
            'E3,SYN-LIVE-ORD-1,XR0005,fulfillment,2026-12-01,-100.00,RUB,DOC-1,Ozon ship,SET-1\n'
            'E4,SYN-LIVE-ORD-1,XR0005,purchase,2026-12-01,-700.00,RUB,PO-1,Purchase,\n'
            'E5,SYN-LIVE-ORD-1,XR0005,inbound_shipping,2026-12-01,-100.00,RUB,SHIP-1,Inbound,\n'
            'E6,SYN-LIVE-ORD-1,XR0005,advertising,2026-12-01,-50.00,RUB,AD-1,Ozon Ads,\n'
            'E7,SYN-LIVE-ORD-1,XR0005,payout,2026-12-05,1600.00,RUB,PAY-1,Bank payout,SET-1\n'
        )
        mapping = {k: k for k in ('entry_id', 'order_id', 'line_id', 'category', 'occurred_at', 'amount', 'currency', 'document_ref', 'description', 'settlement_ref')}
        preview = self.app.invoke('commerce_settlement_preview', {
            'scope': {'platform': 'ozon', 'store_ref': 'ozon-live', 'market': 'RU'},
            'synthetic': False,
            'content': csv_text,
            'filename': 'accruals.csv',
            'field_mapping': mapping,
            'idempotency_key': 'preview-live-bridge',
        }, 'test')
        confirmed = self.app.invoke('commerce_settlement_confirm', {
            'batch_id': preview['id'],
            'expected_sha256': preview['sha256'],
            'idempotency_key': 'confirm-live-bridge',
            'confirmed': True,
        }, 'test')
        report = self.app.invoke('commerce_settlement_reconcile', {
            'batch_id': confirmed['id'],
        }, 'test')
        self.assertEqual(len(report['orders']), 1)
        self.assertEqual(report['orders'][0]['order_id'], 'SYN-LIVE-ORD-1')
        self.assertEqual(report['orders'][0]['status'], 'reconciled')
        self.assertEqual(report['orders'][0]['actual_contribution'], '750.00')


if __name__ == '__main__':
    unittest.main()
