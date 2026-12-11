"""Offline unit tests for commerce/marketplace_adapters.py.

Zero network calls; synthetic IDs, synthetic secrets, and synthetic PII only.
"""
from __future__ import annotations

from decimal import Decimal
import hashlib
import hmac
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'commerce'))

import marketplace_adapters
from marketplace_adapters import (
    ADAPTERS,
    EXPORT_SCHEMA,
    HEALTH_SCHEMA,
    INVENTORY_SCHEMA,
    MAX_EXPORT_BYTES,
    MCP_ANNOTATIONS,
    ORDER_SCHEMA,
    READ_ONLY,
    SCHEMA,
    TOOL_SPECS,
    adapters_status,
    definitions,
    invoke,
    normalize_inventory,
    normalize_order,
    normalize_seller_health,
    parse_settlement_export,
    sign_tiktok_request,
    validate_readonly_request,
)
from order_imports import CURRENCIES
from service import S as SERVICE_STRING, schema as service_schema
from settlement_reconciliation import CASH, CATEGORIES, PLATFORM_NET

SYN_BUYER_EMAIL = 'synthetic-buyer' + '@' + 'example.invalid'
SYN_SELLER_EMAIL = 'synthetic-seller' + '@' + 'example.invalid'
SYN_PHONE = '+1-555-0199-000'
SYN_STREET = '742 Synthetic Evergreen Terrace Apt 4B'
SYN_BUYER_NAME = 'Synthetic Buyer Person'


class MarketplaceAllowlistAndSigningTests(unittest.TestCase):
    def test_valid_readonly_endpoints_accepted_across_all_three_platforms(self):
        # Amazon NA & EU/ME hosts
        amz_na = validate_readonly_request(
            'amazon',
            'GET',
            'https://sellingpartnerapi-na.amazon.com/orders/v0/orders?CreatedAfter=2026-12-01T00:00:00Z',
        )
        self.assertEqual(amz_na['host'], 'sellingpartnerapi-na.amazon.com')
        self.assertEqual(amz_na['path'], '/orders/v0/orders')
        self.assertEqual(amz_na['params'], {'CreatedAfter': '2026-12-01T00:00:00Z'})
        self.assertTrue(amz_na['read_only'])
        self.assertFalse(amz_na['external_execution_allowed'])

        for path in ('/orders/v0/orders', '/finances/v0/financialEvents', '/fba/inventory/v1/summaries'):
            res = validate_readonly_request('amazon', 'GET', path, host='sellingpartnerapi-eu.amazon.com')
            self.assertEqual(res['url'], 'https://sellingpartnerapi-eu.amazon.com' + path)

        # TikTok read-only search (POST) and statements (GET)
        tt_orders = validate_readonly_request('tiktok', 'POST', '/order/202309/orders/search')
        self.assertEqual(tt_orders['host'], 'open-api.tiktokglobalshop.com')
        self.assertEqual(tt_orders['method'], 'POST')
        tt_fin = validate_readonly_request('tiktok', 'GET', '/finance/202309/statements')
        self.assertEqual(tt_fin['method'], 'GET')
        tt_prod = validate_readonly_request('tiktok', 'POST', '/product/202309/products/search')
        self.assertEqual(tt_prod['method'], 'POST')

        # Mercado Libre GET-only endpoints
        for path in (
            '/orders/search',
            '/users/123456789',
            '/users/123456789/items/search',
            '/shipments/40987654321',
            '/billing/integration/periods/key/2026-11-01/group/ML/details',
        ):
            ml = validate_readonly_request('mercado', 'GET', path)
            self.assertEqual(ml['host'], 'api.mercadolibre.com')
            self.assertEqual(ml['path'], path)

    def test_fail_closed_ssrf_foreign_host_scheme_traversal_query_and_write_rejection(self):
        # Foreign / SSRF hosts
        for bad_url in (
            'https://169.254.169.254/orders/v0/orders',
            'https://127.0.0.1/orders/v0/orders',
            'https://evil.invalid/orders/v0/orders',
            'https://sellingpartnerapi-na.amazon.com.evil.invalid/orders/v0/orders',
            'https://open-api.tiktokglobalshop.com/orders/v0/orders',  # cross-platform host
        ):
            with self.assertRaisesRegex(ValueError, 'host_not_allowed'):
                validate_readonly_request('amazon', 'GET', bad_url)

        # Non-HTTPS schemes, embedded credentials, non-443 ports
        for bad_scheme in (
            'http://sellingpartnerapi-na.amazon.com/orders/v0/orders',
            'file:///etc/passwd',
            'ftp://api.mercadolibre.com/orders/search',
        ):
            with self.assertRaisesRegex(ValueError, 'https_required'):
                validate_readonly_request('amazon', 'GET', bad_scheme)

        with self.assertRaisesRegex(ValueError, 'credentials_in_url_rejected'):
            validate_readonly_request('mercado', 'GET', 'https://api.mercadolibre.com' + '@' + 'evil.invalid/orders/search')
        with self.assertRaisesRegex(ValueError, 'port_not_allowed'):
            validate_readonly_request('mercado', 'GET', 'https://api.mercadolibre.com:8443/orders/search')

        # Path traversal & encoded traversal
        for bad_path in (
            '/users/../payments',
            '/users/%2e%2e/payments',
            '/users/123%2f..%2fpayments',
            '/orders//search',
            '/orders\\search',
            '/users/123\x00',
        ):
            with self.assertRaisesRegex(ValueError, 'path_traversal_rejected'):
                validate_readonly_request('mercado', 'GET', bad_path)

        # Query smuggling in path, trailing empty fragment, CRLF in params, and invalid host inputs
        with self.assertRaisesRegex(ValueError, 'query_injection_rejected'):
            validate_readonly_request('mercado', 'GET', '/users/123?admin=true')
        with self.assertRaisesRegex(ValueError, 'query_injection_rejected'):
            validate_readonly_request('mercado', 'GET', 'https://api.mercadolibre.com/orders/search#')
        with self.assertRaisesRegex(ValueError, 'query_injection_rejected'):
            validate_readonly_request('mercado', 'GET', '/orders/search', params={'seller': '123\r\nX-Evil: 1'})
        with self.assertRaisesRegex(ValueError, 'query_injection_rejected'):
            validate_readonly_request('mercado', 'GET', '/orders/search', params={'bad key': '1'})
        with self.assertRaisesRegex(ValueError, 'host_not_allowed'):
            validate_readonly_request('mercado', 'GET', '/orders/search', host=123)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, 'host_not_allowed'):
            validate_readonly_request('mercado', 'GET', '/orders/search', host='')

        # Write / mutation methods & non-allowlisted endpoints
        for verb in ('PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS'):
            with self.assertRaisesRegex(ValueError, 'method_not_allowed'):
                validate_readonly_request('amazon', verb, '/orders/v0/orders')
        with self.assertRaisesRegex(ValueError, 'method_not_allowed'):
            validate_readonly_request('amazon', 'POST', '/orders/v0/orders')
        with self.assertRaisesRegex(ValueError, 'method_not_allowed'):
            validate_readonly_request('tiktok', 'POST', '/finance/202309/statements')
        with self.assertRaisesRegex(ValueError, 'method_not_allowed'):
            validate_readonly_request('mercado', 'POST', '/orders/search')
        with self.assertRaisesRegex(ValueError, 'endpoint_not_allowed'):
            validate_readonly_request('tiktok', 'POST', '/product/202309/products')
        with self.assertRaisesRegex(ValueError, 'endpoint_not_allowed'):
            validate_readonly_request('amazon', 'GET', '/listings/2021-08-01/items/S1/SKU1')

    def test_tiktok_hmac_sha256_deterministic_vector_and_guards(self):
        secret = 'synthetic-tiktok-app-secret-v1'
        path = '/order/202309/orders/search'
        params = {
            'shop_cipher': 'CIPHER_SYN_01',
            'app_key': 'syn_app_key_01',
            'page_size': 20,
            'access_token': 'MUST_BE_EXCLUDED_TOKEN',
            'sign': 'MUST_BE_EXCLUDED_SIGN',
        }
        timestamp = 1765432100
        body = '{"order_status":"AWAITING_SHIPMENT"}'

        sig = sign_tiktok_request(secret, path, params, timestamp, body=body)
        # Independent reference computation matching TikTok Open API v202309 spec
        expected_base = (
            secret
            + path
            + 'app_keysyn_app_key_01page_size20shop_cipherCIPHER_SYN_01timestamp1765432100'
            + body
            + secret
        )
        expected_sig = hmac.new(secret.encode('utf-8'), expected_base.encode('utf-8'), hashlib.sha256).hexdigest()
        self.assertEqual(sig, expected_sig)
        self.assertEqual(len(sig), 64)
        # Changing excluded keys does not alter signature; changing body or timestamp does.
        sig_same = sign_tiktok_request(
            secret,
            path,
            {'app_key': 'syn_app_key_01', 'page_size': '20', 'shop_cipher': 'CIPHER_SYN_01'},
            str(timestamp),
            body=body,
        )
        self.assertEqual(sig, sig_same)
        self.assertNotEqual(sig, sign_tiktok_request(secret, path, params, timestamp + 1, body=body))
        self.assertNotEqual(sig, sign_tiktok_request(secret, path, params, timestamp, body='{}'))

        # Non-allowlisted write path and invalid inputs fail closed
        with self.assertRaisesRegex(ValueError, 'endpoint_not_allowed'):
            sign_tiktok_request(secret, '/product/202309/products', params, timestamp, body='{}')
        with self.assertRaisesRegex(ValueError, 'invalid_tiktok_timestamp'):
            sign_tiktok_request(secret, path, params, True)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, 'invalid_tiktok_app_secret'):
            sign_tiktok_request('', path, params, timestamp)
        with self.assertRaisesRegex(ValueError, 'tiktok_timestamp_mismatch'):
            sign_tiktok_request(secret, path, {'timestamp': '1700000001'}, timestamp)
        with self.assertRaisesRegex(ValueError, 'invalid_tiktok_body'):
            sign_tiktok_request(secret, path, params, timestamp, body=b'\xff\xfe')
        with self.assertRaisesRegex(ValueError, 'invalid_tiktok_body'):
            sign_tiktok_request(secret, path, params, timestamp, body={'bad': float('nan')})
        with self.assertRaisesRegex(ValueError, 'invalid_tiktok_body'):
            sign_tiktok_request(secret, path, params, timestamp, body={'bad': object()})


class CanonicalNormalizationAndPiiStrippingTests(unittest.TestCase):
    def _assert_no_pii(self, obj: dict):
        dumped = json.dumps(obj, ensure_ascii=False)
        for pii in (SYN_BUYER_EMAIL, SYN_SELLER_EMAIL, SYN_PHONE, SYN_STREET, SYN_BUYER_NAME):
            self.assertNotIn(pii, dumped)

    def test_normalize_order_strips_pii_and_preserves_none_across_all_platforms(self):
        # 1) Amazon SP-API (missing payout/commission/tax must remain None, never 0)
        amz_raw = {
            'AmazonOrderId': '111-2222222-3333333',
            'OrderStatus': 'Unshipped',
            'PurchaseDate': '2026-12-01T14:22:00Z',
            'FulfillmentChannel': 'AFN',
            'OrderTotal': {'CurrencyCode': 'USD', 'Amount': '59.98'},
            'BuyerInfo': {'BuyerEmail': SYN_BUYER_EMAIL, 'BuyerName': SYN_BUYER_NAME},
            'ShippingAddress': {'Name': SYN_BUYER_NAME, 'AddressLine1': SYN_STREET, 'Phone': SYN_PHONE},
            'OrderItems': [
                {'SellerSKU': 'AMZ-SKU-01', 'QuantityOrdered': 2, 'ItemPrice': {'CurrencyCode': 'USD', 'Amount': '59.98'}},
            ],
        }
        amz = normalize_order('amazon', 'US', amz_raw)
        self.assertEqual(amz['schema'], ORDER_SCHEMA)
        self.assertEqual(amz['order_id'], '111-2222222-3333333')
        self.assertEqual(amz['currency'], 'USD')
        self.assertEqual(amz['gross_amount'], '59.98')
        self.assertIsNone(amz['payout_amount'])
        self.assertIsNone(amz['commission_amount'])
        self.assertIsNone(amz['tax_withheld'])
        self.assertEqual(amz['fulfillment_mode'], 'FBA')
        self.assertEqual(amz['items'], [{'sku': 'AMZ-SKU-01', 'quantity': 2, 'unit_price': '29.99'}])
        self.assertTrue(amz['pii_stripped'])
        self.assertFalse(amz['external_execution_allowed'])
        self.assertEqual(len(amz['source_sha256']), 64)
        self._assert_no_pii(amz)

        # 2) TikTok Shop Open API
        tt_raw = {
            'id': 'TT-ORD-998877',
            'status': 'AWAITING_SHIPMENT',
            'create_time': 1764600000,
            'fulfillment_type': 'FULFILLMENT_BY_TIKTOK',
            'buyer_email': SYN_BUYER_EMAIL,
            'buyer_message': SYN_BUYER_NAME,
            'recipient_address': {'name': SYN_BUYER_NAME, 'phone_number': SYN_PHONE, 'full_address': SYN_STREET},
            'payment': {'currency': 'GBP', 'total_amount': '34.50', 'tax': '5.75'},
            'line_items': [
                {'seller_sku': 'TT-SKU-UK-1', 'quantity': 1, 'sale_price': '28.75'},
            ],
        }
        tt = normalize_order('tiktok', 'UK', tt_raw)
        self.assertEqual(tt['order_id'], 'TT-ORD-998877')
        self.assertEqual(tt['currency'], 'GBP')
        self.assertEqual(tt['gross_amount'], '34.50')
        self.assertEqual(tt['tax_withheld'], '5.75')
        self.assertIsNone(tt['payout_amount'])
        self.assertIsNone(tt['commission_amount'])
        self.assertEqual(tt['fulfillment_mode'], 'FBT')
        self.assertTrue(tt['created_at'].endswith('+00:00'))
        self.assertEqual(tt['items'], [{'sku': 'TT-SKU-UK-1', 'quantity': 1, 'unit_price': '28.75'}])
        self._assert_no_pii(tt)

        # 3) Mercado Libre API (MX)
        ml_raw = {
            'id': 200000998877,
            'status': 'paid',
            'date_created': '2026-12-02T10:15:00.000-06:00',
            'currency_id': 'MXN',
            'total_amount': 1490.5,
            'taxes': {'amount': 119.24},
            'buyer': {
                'id': 998877,
                'first_name': SYN_BUYER_NAME,
                'email': SYN_BUYER_EMAIL,
                'phone': {'number': SYN_PHONE},
            },
            'shipping': {
                'id': 40123456,
                'logistic_type': 'fulfillment',
                'receiver_address': {'street_name': SYN_STREET},
            },
            'payments': [
                {'transaction_details': {'net_received_amount': 1120.26}, 'payer': {'email': SYN_BUYER_EMAIL}},
            ],
            'order_items': [
                {'item': {'id': 'MLM123456', 'seller_sku': 'ML-SKU-01'}, 'quantity': 2, 'unit_price': 745.25, 'sale_fee': 125.5},
            ],
        }
        ml = normalize_order('mercado', 'MX', ml_raw)
        self.assertEqual(ml['order_id'], '200000998877')
        self.assertEqual(ml['currency'], 'MXN')
        self.assertEqual(ml['gross_amount'], '1490.5')
        self.assertEqual(ml['payout_amount'], '1120.26')
        self.assertEqual(ml['commission_amount'], '251.0')
        self.assertEqual(ml['tax_withheld'], '119.24')
        self.assertEqual(ml['fulfillment_mode'], 'FULL')
        self.assertEqual(ml['items'], [{'sku': 'ML-SKU-01', 'quantity': 2, 'unit_price': '745.25'}])
        self._assert_no_pii(ml)

        # NaN payload fails closed cleanly; extreme scientific exponents return None (no format DoS)
        with self.assertRaisesRegex(ValueError, 'invalid_payload_value'):
            normalize_order('amazon', 'US', {'AmazonOrderId': '1', 'OrderStatus': 'Pending', 'bad': float('nan')})
        extreme = normalize_order(
            'amazon',
            'US',
            {
                'AmazonOrderId': 'AMZ-EXP-1',
                'OrderStatus': 'Shipped',
                'OrderTotal': {'CurrencyCode': 'USD', 'Amount': '1e-10000000'},
                'FinancialSummary': {'PayoutAmount': '1e-5000'},
            },
        )
        self.assertIsNone(extreme['gross_amount'])
        self.assertIsNone(extreme['payout_amount'])

        # Mercado Libre rejected/cancelled payments must not double-count, and partial items must not return partial commission
        ml_edge = normalize_order(
            'mercado',
            'MX',
            {
                'id': 200000999999,
                'status': 'paid',
                'currency_id': 'MXN',
                'total_amount': '100.00',
                'payments': [
                    {'status': 'rejected', 'transaction_details': {'net_received_amount': '90.00'}},
                    {'status': 'cancelled', 'transaction_details': {'net_received_amount': '90.00'}},
                    {'status': 'approved', 'transaction_details': {'net_received_amount': '90.00'}},
                ],
                'order_items': [
                    {'item': {'seller_sku': 'ML-SKU-OK'}, 'quantity': 1, 'unit_price': '50.00', 'sale_fee': '10.00'},
                    {'item': {}, 'quantity': 1, 'unit_price': '50.00'},  # missing sku -> unmapped item
                ],
            },
        )
        self.assertEqual(ml_edge['payout_amount'], '90.00')
        self.assertIsNone(ml_edge['commission_amount'])

    def test_normalize_inventory_and_seller_health(self):
        amz_inv = normalize_inventory(
            'amazon',
            'DE',
            {
                'asin': 'B0SYNTHETIC',
                'sellerSku': 'DE-SKU-1',
                'inventoryDetails': {
                    'fulfillableQuantity': 42,
                    'reservedQuantity': {'totalReservedQuantity': 5},
                    'inboundWorkingQuantity': 10,
                    'inboundShippedQuantity': 20,
                },
            },
        )
        self.assertEqual(amz_inv['schema'], INVENTORY_SCHEMA)
        self.assertEqual((amz_inv['fulfillable'], amz_inv['reserved'], amz_inv['inbound']), (42, 5, 30))
        self.assertEqual(amz_inv['fulfillment_mode'], 'FBA')

        tt_inv = normalize_inventory(
            'tiktok',
            'SA',
            {'product_id': 'TT-P1', 'seller_sku': 'SA-SKU-1', 'fulfillment_type': 'FULFILLMENT_BY_SELLER', 'inventory': [{'quantity': 7}, {'quantity': 8}]},
        )
        self.assertEqual(tt_inv['fulfillable'], 15)
        self.assertIsNone(tt_inv['reserved'])
        self.assertIsNone(tt_inv['inbound'])

        ml_inv = normalize_inventory('mercado', 'BR', {'id': 'MLB999', 'available_quantity': 12, 'shipping': {'logistic_type': 'fulfillment'}})
        self.assertEqual((ml_inv['item_id'], ml_inv['fulfillable'], ml_inv['fulfillment_mode']), ('MLB999', 12, 'FULL'))
        self.assertIsNone(ml_inv['reserved'])

        # Seller health across all 3 platforms (PII stripped)
        ml_health = normalize_seller_health(
            'mercado',
            'MX',
            {
                'email': SYN_SELLER_EMAIL,
                'phone': {'number': SYN_PHONE},
                'seller_reputation': {
                    'level_id': '3_yellow',
                    'power_seller_status': 'silver',
                    'metrics': {'claims': {'rate': 0.031}, 'delayed_handling_time': {'rate': 0.01}},
                },
            },
        )
        self.assertEqual(ml_health['schema'], HEALTH_SCHEMA)
        self.assertEqual(ml_health['health_band'], 'warning')
        self.assertIn('mercado_reputation_yellow', ml_health['warnings'])
        self.assertIn('mercado_claims_rate_elevated', ml_health['warnings'])
        self._assert_no_pii(ml_health)

        tt_health = normalize_seller_health(
            'tiktok',
            'US',
            {'shop_performance_score': '2.1', 'late_dispatch_rate': '0.05', 'valid_tracking_rate': '0.92'},
        )
        self.assertEqual(tt_health['health_band'], 'critical')
        self.assertIn('tiktok_sps_critical', tt_health['warnings'])
        self.assertIn('tiktok_late_dispatch_breach', tt_health['warnings'])
        self.assertIn('tiktok_vtr_below_95pct', tt_health['warnings'])

        amz_health = normalize_seller_health(
            'amazon',
            'US',
            {'account_health_rating': '240', 'order_defect_rate': '0.002', 'late_shipment_rate': '0.01', 'valid_tracking_rate': '0.99'},
        )
        self.assertEqual(amz_health['health_band'], 'healthy')
        self.assertEqual(amz_health['warnings'], [])


class SettlementExportParserTests(unittest.TestCase):
    def _assert_reconciliation_compatible(self, result: dict):
        self.assertEqual(result['schema'], EXPORT_SCHEMA)
        self.assertTrue(result['read_only'])
        self.assertFalse(result['persisted'])
        self.assertFalse(result['external_execution_allowed'])
        self.assertEqual(len(result['content_sha256']), 64)
        for line in result['settlement_lines']:
            self.assertIn(line['category'], CATEGORIES)
            self.assertIn(line['currency'], CURRENCIES)
            self.assertEqual(bool(line['order_id']), bool(line['line_id']))
            self.assertTrue(line['entry_id'])
            self.assertFalse(any(ord(c) < 32 for c in line['entry_id'] + line['order_id'] + line['line_id']))
            Decimal(line['amount'])  # must parse cleanly as exact Decimal
            if 'settlement_ref' in line:
                self.assertIn(line['category'], PLATFORM_NET | CASH)
                self.assertTrue(line['document_ref'])

    def test_amazon_tsv_settlement_export_and_formula_neutralization(self):
        tsv = '\n'.join([
            'settlement-id\ttransaction-type\torder-id\tsku\tamount-type\tamount-description\tamount\tcurrency\tposted-date-time',
            'SET-AMZ-01\t\t\t\t\t\t\tUSD\t2026-12-01 00:00:00 UTC',  # header summary row -> skipped, seeds defaults
            'SET-AMZ-01\tOrder\t111-0001\t=HYPERLINK("https://evil.invalid")\tItemPrice\tPrincipal\t100.00\tUSD\t2026-12-01 10:00:00 UTC',
            'SET-AMZ-01\tOrder\t111-0001\tSKU-OK\tItemFees\tCommission\t-15.00\tUSD\t2026-12-01 10:00:00 UTC',
            'SET-AMZ-01\tOrder\t111-0001\tSKU-OK\tItemFees\tFBAPerUnitFulfillmentFee\t-5.25\tUSD\t2026-12-01 10:00:00 UTC',
            'SET-AMZ-01\tRefund\t111-0002\t+CMD|evil\tItemPrice\tPrincipal\t-20.00\tUSD\t2026-12-02 12:00:00 UTC',
            'SET-AMZ-01\tServiceFee\t\t\tCost of Advertising\t@SUM(A1:A2)\t-12.50\tUSD\t2026-12-02 12:00:00 UTC',
        ])
        res = parse_settlement_export('amazon', 'US', tsv)
        self._assert_reconciliation_compatible(res)
        self.assertEqual(res['format'], 'tsv')
        self.assertEqual(res['row_count'], 6)
        self.assertEqual(res['skipped_rows'], 1)
        self.assertEqual(res['line_count'], 5)
        self.assertEqual(res['totals'], {
            'USD': {
                'advertising': '-12.50',
                'commission': '-15.00',
                'fulfillment': '-5.25',
                'refund': '-20.00',
                'sale': '100.00',
            }
        })
        # Formula prefixes on text fields neutralized while negative Decimals stay untouched!
        self.assertGreaterEqual(res['formula_cells_sanitized'], 3)
        self.assertTrue(res['settlement_lines'][0]['sku'].startswith("'="))
        self.assertTrue(res['settlement_lines'][3]['sku'].startswith("'+"))
        self.assertEqual(res['settlement_lines'][1]['amount'], '-15.00')
        self.assertEqual(res['settlement_lines'][2]['amount'], '-5.25')
        self.assertEqual(res['settlement_lines'][3]['amount'], '-20.00')
        self.assertEqual(res['settlement_lines'][4]['amount'], '-12.50')
        self.assertNotIn('settlement_ref', res['settlement_lines'][4])  # advertising excluded from settlement_ref

        # Non-empty unsupported currency must be skipped (never misattributed to prior default_currency)
        cross_curr_tsv = '\n'.join([
            'settlement-id\ttransaction-type\torder-id\tsku\tamount-type\tamount-description\tamount\tcurrency',
            'SET-AMZ-02\tOrder\t111-1001\tSKU-1\tItemPrice\tPrincipal\t10.00\tUSD',
            'SET-AMZ-02\tOrder\t111-1002\tSKU-2\tItemPrice\tPrincipal\t5.00\t',  # blank -> inherits USD
            'SET-AMZ-02\tOrder\t111-1003\tSKU-3\tItemPrice\tPrincipal\t50000.00\tNGN',  # unsupported -> MUST skip
        ])
        cross_res = parse_settlement_export('amazon', 'US', cross_curr_tsv)
        self._assert_reconciliation_compatible(cross_res)
        self.assertEqual(cross_res['skipped_rows'], 1)
        self.assertEqual(cross_res['line_count'], 2)
        self.assertEqual(cross_res['totals'], {'USD': {'sale': '15.00'}})

    def test_tiktok_csv_and_json_statement_parsers(self):
        csv_text = '\n'.join([
            'Statement ID,Order/adjustment ID,SKU,Order settled time,Settlement amount,Platform commission,Affiliate commission,Shipping fee,Currency',
            'ST-TT-01,TT-ORD-1,-SKU-LEAD,2026-12-01T08:00:00Z,21.50,-2.40,-3.10,-3.00,USD',
            'ST-TT-01,TT-ORD-2,SKU-TWO,2026-12-01T09:00:00Z,10.00,-1.00,,0.00,USD',
        ])
        res_csv = parse_settlement_export('tiktok', 'US', csv_text)
        self._assert_reconciliation_compatible(res_csv)
        self.assertEqual(res_csv['format'], 'csv')
        self.assertEqual(res_csv['totals'], {
            'USD': {
                'advertising': '-3.10',
                'commission': '-3.40',
                'fulfillment': '-3.00',
                'payout': '31.50',
            }
        })
        self.assertEqual(res_csv['formula_cells_sanitized'], 1)
        self.assertEqual(res_csv['settlement_lines'][0]['sku'], "'-SKU-LEAD")

        json_text = json.dumps({
            'statements': [
                {
                    'statement_id': 'ST-TT-JSON-1',
                    'order_id': 'TT-ORD-9',
                    'sku': 'UK-SKU-9',
                    'settlement_amount': '42.00',
                    'platform_commission': '-4.20',
                    'affiliate_commission': None,
                    'shipping_fee': '-3.80',
                    'currency': 'GBP',
                    'statement_time': 1764600000,
                }
            ]
        })
        res_json = parse_settlement_export('tiktok', 'UK', json_text)
        self._assert_reconciliation_compatible(res_json)
        self.assertEqual(res_json['format'], 'json')
        self.assertEqual(res_json['totals'], {
            'GBP': {'commission': '-4.20', 'fulfillment': '-3.80', 'payout': '42.00'}
        })

    def test_mercado_libre_csv_and_json_parsers_and_limits(self):
        csv_text = '\n'.join([
            'order_id,item_id,net_received_amount,marketplace_fee,shipping_cost,tax_withholding,currency,release_date',
            'ML-1001,MLM-SKU-1,1120.26,-251.00,-95.00,-119.24,MXN,2026-12-03',
            'ML-1002,MLM-SKU-2,500.00,-100.00,-50.00,-40.00,MXN,2026-12-03',
        ])
        res_csv = parse_settlement_export('mercado', 'MX', csv_text)
        self._assert_reconciliation_compatible(res_csv)
        self.assertEqual(res_csv['totals'], {
            'MXN': {
                'adjustment': '-159.24',
                'commission': '-351.00',
                'fulfillment': '-145.00',
                'payout': '1620.26',
            }
        })

        json_text = json.dumps([
            {
                'order_id': 'MLB-5001',
                'item_id': 'MLB-ITEM-1',
                'net_received_amount': '310.40',
                'marketplace_fee': '-65.10',
                'shipping_cost': '-24.50',
                'tax_withholding': '-15.00',
                'currency': 'BRL',
                'date_created': '2026-12-04T12:00:00Z',
            }
        ])
        res_json = parse_settlement_export('mercado', 'BR', json_text)
        self._assert_reconciliation_compatible(res_json)
        self.assertEqual(res_json['totals'], {
            'BRL': {
                'adjustment': '-15.00',
                'commission': '-65.10',
                'fulfillment': '-24.50',
                'payout': '310.40',
            }
        })

        # Oversized payload (>5 MiB) and empty payloads rejected fail-closed
        with self.assertRaisesRegex(ValueError, 'export_payload_too_large'):
            parse_settlement_export('amazon', 'US', 'x' * (MAX_EXPORT_BYTES + 1))
        with self.assertRaisesRegex(ValueError, 'export_content_empty'):
            parse_settlement_export('amazon', 'US', '   \n  ')
        with self.assertRaisesRegex(ValueError, 'export_invalid_json'):
            parse_settlement_export('tiktok', 'US', '{broken json', fmt='json')
        with self.assertRaisesRegex(ValueError, 'export_invalid_json'):
            parse_settlement_export('mercado', 'MX', '[{"order_id": NaN, "currency": "MXN", "net_received_amount": 10}]', fmt='json')
        with self.assertRaisesRegex(ValueError, 'export_invalid_json'):
            parse_settlement_export('mercado', 'MX', '[{"order_id": "1", "currency": "MXN", "net_received_amount": Infinity}]', fmt='json')
        with self.assertRaisesRegex(ValueError, 'export_invalid_csv'):
            parse_settlement_export('amazon', 'US', 'settlement-id,amount,currency\nS1\x00bad,10.00,USD\n', fmt='csv')
        with self.assertRaisesRegex(ValueError, 'export_invalid_csv'):
            parse_settlement_export('amazon', 'US', 'settlement-id,amount,currency\n"' + ('A' * 140000) + '",10.00,USD\n', fmt='csv')


class MarketplaceAdapterMcpContractTests(unittest.TestCase):
    def test_tool_specs_annotations_definitions_and_invoke(self):
        names = [spec['name'] for spec in TOOL_SPECS]
        self.assertEqual(names, [
            'commerce_marketplace_adapters_status',
            'commerce_marketplace_export_preview',
            'commerce_marketplace_order_normalize',
        ])
        self.assertEqual(READ_ONLY, frozenset(names))
        for name in names:
            self.assertTrue(MCP_ANNOTATIONS[name]['readOnlyHint'])
            self.assertFalse(MCP_ANNOTATIONS[name]['destructiveHint'])
            self.assertFalse(MCP_ANNOTATIONS[name]['openWorldHint'])

        defs = definitions()
        self.assertEqual(defs, definitions(service_schema, SERVICE_STRING))
        self.assertEqual(set(ADAPTERS.keys()), {'amazon', 'tiktok', 'mercado'})

        st = invoke('commerce_marketplace_adapters_status', {})
        self.assertEqual(st['schema'], SCHEMA)
        self.assertEqual(st['adapter_count'], 3)
        self.assertTrue(st['read_only'])
        self.assertFalse(st['external_execution_allowed'])
        self.assertEqual(adapters_status('mercado')['adapter_count'], 1)

        preview = invoke('commerce_marketplace_export_preview', {
            'platform': 'mercado',
            'market': 'MX',
            'content': 'order_id,item_id,net_received_amount,marketplace_fee,currency\nML-1,SKU-1,100.00,-15.00,MXN\n',
            'max_preview_lines': 1,
        })
        self.assertTrue(preview['preview_truncated'])
        self.assertEqual(len(preview['settlement_lines']), 1)
        self.assertEqual(preview['line_count'], 2)
        self.assertFalse(preview['persisted'])

        norm = invoke('commerce_marketplace_order_normalize', {
            'platform': 'amazon',
            'market': 'AE',
            'raw': {
                'AmazonOrderId': 'AE-001',
                'OrderStatus': 'Shipped',
                'OrderTotal': {'CurrencyCode': 'AED', 'Amount': '199.00'},
                'BuyerInfo': {'BuyerEmail': SYN_BUYER_EMAIL},
            },
        })
        self.assertEqual(norm['currency'], 'AED')
        self.assertEqual(norm['gross_amount'], '199.00')
        self.assertNotIn(SYN_BUYER_EMAIL, json.dumps(norm))

        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            invoke('commerce_marketplace_adapters_status', {'unexpected': True})
        with self.assertRaisesRegex(ValueError, 'invalid_max_preview_lines'):
            invoke('commerce_marketplace_export_preview', {
                'platform': 'amazon',
                'market': 'US',
                'content': 'a,b\n1,2\n',
                'max_preview_lines': True,
            })
        with self.assertRaisesRegex(ValueError, 'unknown_marketplace_adapter_tool'):
            invoke('commerce_marketplace_write', {})
        self.assertIs(marketplace_adapters.invoke, invoke)

    def test_service_and_mcp_wiring_for_marketplace_adapters(self):
        import tempfile
        import mcp_disclosure
        import mcp_server
        from service import Commerce, TOOLS

        tool_names = {name for name, _, _ in TOOLS}
        expected = (
            'commerce_marketplace_adapters_status',
            'commerce_marketplace_export_preview',
            'commerce_marketplace_order_normalize',
        )
        for name in expected:
            self.assertIn(name, tool_names)
            ann = mcp_server._tool_annotations(name)
            self.assertTrue(ann['readOnlyHint'])
            self.assertFalse(ann['destructiveHint'])
            self.assertFalse(ann['openWorldHint'])

        ops_names = {row[0] for row in mcp_disclosure.select_tools(TOOLS, 'toolset', 'ops')}
        finance_names = {row[0] for row in mcp_disclosure.select_tools(TOOLS, 'toolset', 'finance')}
        self.assertIn('commerce_marketplace_adapters_status', ops_names)
        self.assertIn('commerce_marketplace_order_normalize', ops_names)
        self.assertIn('commerce_marketplace_export_preview', finance_names)

        with tempfile.TemporaryDirectory() as tmp:
            app = Commerce(Path(tmp))
            try:
                st = app.invoke('commerce_marketplace_adapters_status', {}, 'test')
                self.assertEqual(st['adapter_count'], 3)
                prev = app.invoke(
                    'commerce_marketplace_export_preview',
                    {
                        'platform': 'amazon',
                        'market': 'US',
                        'content': 'settlement-id,order-id,sku,amount-type,amount-description,amount,currency\nS1,O1,SKU1,ItemPrice,Principal,50.00,USD\n',
                    },
                    'test',
                )
                self.assertEqual(prev['totals'], {'USD': {'sale': '50.00'}})
                self.assertFalse(prev['persisted'])
                norm = app.invoke(
                    'commerce_marketplace_order_normalize',
                    {
                        'platform': 'tiktok',
                        'market': 'US',
                        'raw': {
                            'id': 'TT-SVC-1',
                            'status': 'DELIVERED',
                            'payment': {'currency': 'USD', 'total_amount': '29.99'},
                            'buyer_email': SYN_BUYER_EMAIL,
                        },
                    },
                    'test',
                )
                self.assertEqual(norm['order_id'], 'TT-SVC-1')
                self.assertNotIn(SYN_BUYER_EMAIL, json.dumps(norm))
            finally:
                app.feishu_longconn.stop()


if __name__ == '__main__':
    unittest.main()
