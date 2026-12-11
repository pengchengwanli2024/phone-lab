"""Pure Ozon reader projections and validation; no network, no credentials."""
from pathlib import Path
import sys
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
from ozon_reader import ConnectionIssue, identifier, integer, moment, order_projection, stock_projection


class ReaderProjectionTests(unittest.TestCase):
    def good_order(self, **extra):
        return {'posting_number': 'P-1', 'order_number': 'O-1', 'status': 'awaiting_deliver',
                'in_process_at': '2026-11-01T10:00:00Z', 'shipment_date': None,
                'delivery_method': {'name': 'Courier', 'tpl_provider': 'Provider', 'warehouse_id': 42},
                'products': [{'sku': 111, 'offer_id': 'OF-1', 'quantity': 2, 'name': 'Warm pad'}], **extra}

    def test_order_projection_keeps_source_fields_and_never_invents_them(self):
        value = order_projection(self.good_order(), 'OGL')
        self.assertEqual(value['posting_number'], 'P-1')
        self.assertEqual(value['fulfillment'], 'OGL')
        self.assertEqual(value['warehouse_id'], '42')
        self.assertEqual(value['delivery_method_name'], 'Courier')
        self.assertEqual(value['delivery_provider'], 'Provider')
        self.assertIsNone(value['ship_by'])
        self.assertEqual(value['created_at'], '2026-11-01T10:00:00+00:00')
        self.assertEqual(value['products'], [{'sku': '111', 'offer_id': 'OF-1', 'quantity': 2, 'name': 'Warm pad'}])
        self.assertEqual(value['fulfillment_origin'], 'user_selected_mode_api_scope_requires_account_verification')

    def test_unexpected_order_shapes_raise_a_connection_issue_instead_of_defaulting(self):
        for bad, code in (
            (self.good_order(posting_number=''), 'missing_posting_number'),
            (self.good_order(status=None), 'missing_order_status'),
            (self.good_order(products=None), 'missing_order_products'),
            (self.good_order(products=[{'sku': 's', 'quantity': -1}]), 'invalid_numeric_quantity'),
            (self.good_order(products=[{'quantity': 1}]), 'missing_sku'),
            (self.good_order(products={'sku': 1}), 'missing_order_products'),
            (self.good_order(delivery_method='unexpected'), 'unexpected_delivery_schema'),
            (self.good_order(in_process_at='not-a-date'), 'invalid_order_time'),
            (self.good_order(products=[{'sku': 's', 'quantity': 1, 'offer_id': 5}]), 'invalid_offer_id'),
        ):
            with self.subTest(code=code), self.assertRaisesRegex(ConnectionIssue, code):
                order_projection(bad, 'OGL')
        with self.assertRaisesRegex(ConnectionIssue, 'unexpected_order_schema'):
            order_projection(None, 'OGL')

    def test_stock_projection_requires_identity_and_typed_stock_rows(self):
        value = stock_projection({'product_id': 7, 'offer_id': 'OF-1',
                                  'stocks': [{'type': 'FBO', 'present': 3, 'reserved': 1, 'sku': 9}]})
        self.assertEqual(value['product_id'], '7')
        self.assertEqual(value['offer_id'], 'OF-1')
        self.assertEqual(value['stocks'], [{'type': 'FBO', 'present': 3, 'reserved': 1, 'sku': '9'}])
        self.assertEqual(value['warehouse_scope'], 'fulfillment_aggregate_not_single_warehouse')
        for bad, code in (({'stocks': []}, 'missing_product_id'),
                          ({'product_id': 1, 'stocks': None}, 'missing_stocks'),
                          ({'product_id': 1, 'offer_id': 5, 'stocks': []}, 'invalid_offer_id'),
                          ({'product_id': 1, 'stocks': [{'present': 1}]}, 'unexpected_stock_schema')):
            with self.subTest(code=code), self.assertRaisesRegex(ConnectionIssue, code):
                stock_projection(bad)
        with self.assertRaisesRegex(ConnectionIssue, 'unexpected_stock_schema'):
            stock_projection(None)

    def test_scalar_validators_reject_coercion_and_require_offsets(self):
        self.assertEqual(integer(0, 'qty'), 0)
        for value in (True, 1.5, -1, '3'):
            with self.subTest(value=value), self.assertRaisesRegex(ConnectionIssue, 'invalid_numeric_qty'):
                integer(value, 'qty')
        self.assertEqual(identifier('abc', 'sku'), 'abc')
        self.assertEqual(identifier(5, 'sku'), '5')
        for value in ('', '   ', None, 'x' * 181):
            with self.subTest(value=value), self.assertRaisesRegex(ConnectionIssue, 'missing_sku'):
                identifier(value, 'sku')
        self.assertEqual(moment('2026-11-01T10:00:00+03:00', 't'), '2026-11-01T07:00:00+00:00')
        self.assertIsNone(moment(None, 't', optional=True))
        for value in ('2026-11-01T10:00:00', 'nope'):
            with self.subTest(value=value), self.assertRaisesRegex(ConnectionIssue, 'invalid_t'):
                moment(value, 't')
        with self.assertRaisesRegex(ConnectionIssue, 'missing_t'):
            moment(None, 't')


if __name__ == '__main__':
    unittest.main()
