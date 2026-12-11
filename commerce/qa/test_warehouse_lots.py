"""Offline unit tests for commerce/warehouse_lots.py (Multi-Warehouse Lot/FIFO & Inbound Shipments).

Zero network calls; synthetic SKUs/lots/costs only.
"""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'commerce'))

from commerce_core import Core
from warehouse_lots import (
    FBA_LOW_INVENTORY_THRESHOLD_DAYS,
    MCP_ANNOTATIONS,
    READ_ONLY,
    SCHEMA_FIFO_ALLOC,
    SCHEMA_GET,
    SCHEMA_LOT_UPSERT,
    SCHEMA_SHIPMENT_UPSERT,
    TOOL_SPECS,
    WAREHOUSE_TYPES,
    WarehouseLotsLedger,
    definitions,
)


class WarehouseLotsLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / 'commerce.sqlite'
        self.core = Core(self.db_path)
        self.ledger = WarehouseLotsLedger(self.core)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.core.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def _create_cn_lot(
        self,
        *,
        lot_id='LOT-CN-001',
        sku='SKU-WIDGET-01',
        qty=500,
        currency='USD',
        purchase='10.00',
        freight='0',
        duty='0',
        prep='0.50',
        received_at='2026-05-01',
        key='idem-cn-001',
    ):
        return self.ledger.upsert_lot(
            lot_id=lot_id,
            canonical_sku=sku,
            warehouse_code='CN-SZ-01',
            warehouse_type='cn_staging',
            market_id='cn_origin',
            qty_received=qty,
            unit_purchase_cost=purchase,
            unit_freight_cost=freight,
            unit_duty_cost=duty,
            unit_prep_cost=prep,
            cost_currency=currency,
            received_at=received_at,
            confirmed=True,
            idempotency_key=key,
        )

    def test_readonly_get_report_zero_writes_on_empty_and_populated_db(self):
        with self.core.db() as db:
            ver_before = db.execute('PRAGMA data_version').fetchone()[0]
            counts_before = {
                tbl: db.execute(f'SELECT COUNT(*) FROM {tbl}').fetchone()[0]
                for tbl in ('warehouse_lots', 'inbound_shipments', 'warehouse_lot_requests', 'warehouse_fifo_allocations')
            }

        empty = self.ledger.get_report()
        self.assertEqual(empty['schema'], SCHEMA_GET)
        self.assertTrue(empty['read_only'])
        self.assertFalse(empty['external_execution_allowed'])
        self.assertEqual(empty['warehouse_types'], list(WAREHOUSE_TYPES))
        self.assertEqual(empty['summary']['lot_count'], 0)
        self.assertEqual(empty['lots'], [])
        self.assertEqual(empty['shipments'], [])
        self.assertEqual(empty['inventory_health'], [])
        self.assertIsNone(empty['fifo_preview'])

        with self.core.db() as db:
            self.assertEqual(db.execute('PRAGMA data_version').fetchone()[0], ver_before)
            for tbl, cnt in counts_before.items():
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {tbl}').fetchone()[0], cnt)

        # Populate and confirm get_report with fifo_preview + velocity performs zero writes.
        self._create_cn_lot()
        with self.core.db() as db:
            counts_pop = {
                tbl: db.execute(f'SELECT COUNT(*) FROM {tbl}').fetchone()[0]
                for tbl in counts_before
            }
        rep = self.ledger.get_report(
            canonical_sku='SKU-WIDGET-01',
            daily_sales_velocity='10',
            fifo_preview_sku='SKU-WIDGET-01',
            fifo_preview_qty=50,
        )
        self.assertEqual(rep['summary']['lot_count'], 1)
        self.assertEqual(rep['fifo_preview']['total_landed_cost'], '525.0000')
        self.assertNotIn(str(self.root), json.dumps(rep, ensure_ascii=False))
        with self.core.db() as db:
            for tbl, cnt in counts_pop.items():
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {tbl}').fetchone()[0], cnt)

    def test_lot_upsert_exact_decimal_landed_cost_missing_cost_honesty_and_guards(self):
        # Complete exact Decimal cost computation.
        res = self.ledger.upsert_lot(
            lot_id='LOT-US-001',
            canonical_sku='SKU-COST-1',
            warehouse_code='US-ONT8',
            warehouse_type='fba',
            market_id='amazon_us',
            qty_received=200,
            unit_purchase_cost='12.345',
            unit_freight_cost='1.255',
            unit_duty_cost='0.4',
            unit_prep_cost='0.50',
            cost_currency='USD',
            received_at='2026-05-10',
            confirmed=True,
            idempotency_key='idem-cost-1',
        )
        self.assertEqual(res['schema'], SCHEMA_LOT_UPSERT)
        self.assertEqual(res['action'], 'created')
        self.assertFalse(res['reused'])
        lot = res['lot']
        self.assertEqual(lot['landed_unit_cost'], '14.5000')
        self.assertEqual(lot['landed_cost_status'], 'complete')
        self.assertEqual(lot['missing_cost_fields'], [])
        self.assertEqual(lot['qty_available'], 200)
        self.assertEqual(lot['qty_reserved'], 0)
        self.assertEqual(lot['qty_consumed'], 0)

        # Idempotent replay returns exact stored response with reused=True.
        replay = self.ledger.upsert_lot(
            lot_id='LOT-US-001',
            canonical_sku='SKU-COST-1',
            warehouse_code='US-ONT8',
            warehouse_type='fba',
            market_id='amazon_us',
            qty_received=200,
            unit_purchase_cost='12.345',
            unit_freight_cost='1.255',
            unit_duty_cost='0.4',
            unit_prep_cost='0.50',
            cost_currency='USD',
            received_at='2026-05-10',
            confirmed=True,
            idempotency_key='idem-cost-1',
        )
        self.assertTrue(replay['reused'])
        self.assertEqual(replay['lot']['record_sha256'], lot['record_sha256'])

        # Conflicting payload on same idempotency_key fails closed.
        with self.assertRaisesRegex(ValueError, 'idempotency_conflict'):
            self.ledger.upsert_lot(
                lot_id='LOT-US-001',
                canonical_sku='SKU-COST-1',
                warehouse_code='US-ONT8',
                warehouse_type='fba',
                market_id='amazon_us',
                qty_received=250,
                unit_purchase_cost='12.345',
                unit_freight_cost='1.255',
                unit_duty_cost='0.4',
                unit_prep_cost='0.50',
                cost_currency='USD',
                received_at='2026-05-10',
                confirmed=True,
                idempotency_key='idem-cost-1',
            )

        # Missing cost component MUST stay None (NEVER fabricated as 0!).
        inc = self.ledger.upsert_lot(
            lot_id='LOT-US-INC',
            canonical_sku='SKU-COST-1',
            warehouse_code='US-ONT8',
            warehouse_type='fba',
            market_id='amazon_us',
            qty_received=50,
            unit_purchase_cost='12.00',
            unit_freight_cost='2.00',
            unit_duty_cost=None,
            unit_prep_cost='0.50',
            cost_currency='USD',
            received_at='2026-05-11',
            confirmed=True,
            idempotency_key='idem-cost-inc',
        )
        self.assertIsNone(inc['lot']['landed_unit_cost'])
        self.assertEqual(inc['lot']['landed_cost_status'], 'incomplete')
        self.assertEqual(inc['lot']['missing_cost_fields'], ['unit_duty_cost'])

        # Fail-closed validation checks: confirmation, float/bool/negative costs, sea_deferred, market/warehouse mismatch.
        with self.assertRaisesRegex(ValueError, 'confirmation_required'):
            self.ledger.upsert_lot(
                canonical_sku='SKU-X', warehouse_code='US-1', warehouse_type='fba', market_id='amazon_us',
                qty_received=10, cost_currency='USD', received_at='2026-05-10', confirmed=False, idempotency_key='k1',
            )
        for bad_cost in (12.5, True, '-1.00', 'NaN', 'Infinity'):
            with self.assertRaisesRegex(ValueError, 'invalid_cost_value'):
                self.ledger.upsert_lot(
                    canonical_sku='SKU-X', warehouse_code='US-1', warehouse_type='fba', market_id='amazon_us',
                    qty_received=10, unit_purchase_cost=bad_cost, cost_currency='USD', received_at='2026-05-10',
                    confirmed=True, idempotency_key=f'k-bad-{bad_cost}',
                )
        with self.assertRaisesRegex(ValueError, 'market_deferred_sea_blocked'):
            self.ledger.upsert_lot(
                canonical_sku='SKU-X', warehouse_code='SG-1', warehouse_type='cn_staging', market_id='sea_deferred',
                qty_received=10, cost_currency='USD', received_at='2026-05-10', confirmed=True, idempotency_key='k-sea',
            )
        with self.assertRaisesRegex(ValueError, 'invalid_market_for_warehouse_type'):
            self.ledger.upsert_lot(
                canonical_sku='SKU-X', warehouse_code='RU-1', warehouse_type='ozon_fbp', market_id='amazon_us',
                qty_received=10, cost_currency='RUB', received_at='2026-05-10', confirmed=True, idempotency_key='k-mkt',
            )
        with self.assertRaisesRegex(ValueError, 'invalid_market_for_warehouse_type'):
            self.ledger.upsert_lot(
                canonical_sku='SKU-X', warehouse_code='CN-1', warehouse_type='fba', market_id='cn_origin',
                qty_received=10, cost_currency='USD', received_at='2026-05-10', confirmed=True, idempotency_key='k-cno',
            )

        # Optimistic lock + immutability + consumed-qty conservation on update.
        with self.assertRaisesRegex(ValueError, 'lot_expected_record_sha256_required'):
            self.ledger.upsert_lot(
                lot_id='LOT-US-001', canonical_sku='SKU-COST-1', warehouse_code='US-ONT8', warehouse_type='fba',
                market_id='amazon_us', qty_received=200, cost_currency='USD', received_at='2026-05-10',
                confirmed=True, idempotency_key='idem-upd-no-sha',
            )
        with self.assertRaisesRegex(ValueError, 'lot_record_changed'):
            self.ledger.upsert_lot(
                lot_id='LOT-US-001', canonical_sku='SKU-COST-1', warehouse_code='US-ONT8', warehouse_type='fba',
                market_id='amazon_us', qty_received=200, cost_currency='USD', received_at='2026-05-10',
                expected_record_sha256='0' * 64, confirmed=True, idempotency_key='idem-upd-bad-sha',
            )
        with self.assertRaisesRegex(ValueError, 'lot_sku_immutable'):
            self.ledger.upsert_lot(
                lot_id='LOT-US-001', canonical_sku='SKU-OTHER', warehouse_code='US-ONT8', warehouse_type='fba',
                market_id='amazon_us', qty_received=200, cost_currency='USD', received_at='2026-05-10',
                expected_record_sha256=lot['record_sha256'], confirmed=True, idempotency_key='idem-upd-sku',
            )
        with self.assertRaisesRegex(ValueError, 'lot_currency_immutable'):
            self.ledger.upsert_lot(
                lot_id='LOT-US-001', canonical_sku='SKU-COST-1', warehouse_code='US-ONT8', warehouse_type='fba',
                market_id='amazon_us', qty_received=200, cost_currency='EUR', received_at='2026-05-10',
                expected_record_sha256=lot['record_sha256'], confirmed=True, idempotency_key='idem-upd-ccy',
            )

        # Consume 40 units via FIFO, then prove update cannot resurrect consumed units!
        self.ledger.allocate_fifo(
            canonical_sku='SKU-COST-1', qty=40, warehouse_code='US-ONT8', dry_run=False, confirmed=True, idempotency_key='fifo-cons-1'
        )
        lot_after_fifo = next(l for l in self.ledger.get_report(canonical_sku='SKU-COST-1')['lots'] if l['lot_id'] == 'LOT-US-001')
        self.assertEqual(lot_after_fifo['qty_available'], 160)
        self.assertEqual(lot_after_fifo['qty_consumed'], 40)
        with self.assertRaisesRegex(ValueError, 'lot_consumed_qty_cannot_decrease'):
            self.ledger.upsert_lot(
                lot_id='LOT-US-001', canonical_sku='SKU-COST-1', warehouse_code='US-ONT8', warehouse_type='fba',
                market_id='amazon_us', qty_received=200, qty_available=180, cost_currency='USD', received_at='2026-05-10',
                expected_record_sha256=lot_after_fifo['record_sha256'], confirmed=True, idempotency_key='idem-resurrect',
            )

    def test_inbound_shipment_split_reserve_update_cancel_and_receive_proration(self):
        self._create_cn_lot(lot_id='LOT-CN-SPLIT', sku='SKU-SPLIT-1', qty=500, purchase='10.00', freight='0', duty='0', prep='0.50', key='idem-s-lot')

        # 1. Create planned shipment of 200 -> atomically reserves from origin lot.
        s1 = self.ledger.upsert_shipment(
            shipment_id='SHP-US-001',
            source_lot_id='LOT-CN-SPLIT',
            canonical_sku='SKU-SPLIT-1',
            dest_warehouse_code='US-ONT8',
            dest_warehouse_type='fba',
            dest_market_id='amazon_us',
            qty_shipped=200,
            freight_total='500.00',
            duty_total='150.00',
            cost_currency='USD',
            transit_days_est=24,
            status='planned',
            confirmed=True,
            idempotency_key='idem-shp-1',
        )
        self.assertEqual(s1['schema'], SCHEMA_SHIPMENT_UPSERT)
        self.assertEqual(s1['action'], 'created')
        self.assertEqual(s1['source_lot']['qty_available'], 300)
        self.assertEqual(s1['source_lot']['qty_reserved'], 200)
        self.assertIsNone(s1['destination_lot'])

        # 2. Adjust planned shipment down 200 -> 150 -> releases 50 back to origin lot.
        s1_adj = self.ledger.upsert_shipment(
            shipment_id='SHP-US-001',
            source_lot_id='LOT-CN-SPLIT',
            canonical_sku='SKU-SPLIT-1',
            dest_warehouse_code='US-ONT8',
            dest_warehouse_type='fba',
            dest_market_id='amazon_us',
            qty_shipped=150,
            cost_currency='USD',
            status='in_transit',
            dispatched_at='2026-06-01',
            eta_at='2026-06-25',
            expected_record_sha256=s1['shipment']['record_sha256'],
            confirmed=True,
            idempotency_key='idem-shp-1-transit',
        )
        self.assertEqual(s1_adj['action'], 'updated')
        self.assertEqual(s1_adj['source_lot']['qty_available'], 350)
        self.assertEqual(s1_adj['source_lot']['qty_reserved'], 150)
        # Carried forward omitted freight_total, duty_total, transit_days_est!
        self.assertEqual(s1_adj['shipment']['freight_total'], '500.0000')
        self.assertEqual(s1_adj['shipment']['duty_total'], '150.0000')
        self.assertEqual(s1_adj['shipment']['transit_days_est'], 24)

        # While in_transit: cannot regress to planned, change qty, or receive without received_at or before dispatched_at.
        with self.assertRaisesRegex(ValueError, 'invalid_shipment_transition'):
            self.ledger.upsert_shipment(
                shipment_id='SHP-US-001', source_lot_id='LOT-CN-SPLIT', canonical_sku='SKU-SPLIT-1',
                dest_warehouse_code='US-ONT8', dest_warehouse_type='fba', dest_market_id='amazon_us',
                qty_shipped=150, cost_currency='USD', status='planned',
                expected_record_sha256=s1_adj['shipment']['record_sha256'], confirmed=True, idempotency_key='idem-back',
            )
        with self.assertRaisesRegex(ValueError, 'shipment_qty_immutable_in_transit'):
            self.ledger.upsert_shipment(
                shipment_id='SHP-US-001', source_lot_id='LOT-CN-SPLIT', canonical_sku='SKU-SPLIT-1',
                dest_warehouse_code='US-ONT8', dest_warehouse_type='fba', dest_market_id='amazon_us',
                qty_shipped=140, cost_currency='USD', status='in_transit',
                expected_record_sha256=s1_adj['shipment']['record_sha256'], confirmed=True, idempotency_key='idem-qmut',
            )
        with self.assertRaisesRegex(ValueError, 'shipment_received_at_required'):
            self.ledger.upsert_shipment(
                shipment_id='SHP-US-001', source_lot_id='LOT-CN-SPLIT', canonical_sku='SKU-SPLIT-1',
                dest_warehouse_code='US-ONT8', dest_warehouse_type='fba', dest_market_id='amazon_us',
                qty_shipped=150, cost_currency='USD', status='received',
                expected_record_sha256=s1_adj['shipment']['record_sha256'], confirmed=True, idempotency_key='idem-norecv',
            )
        with self.assertRaisesRegex(ValueError, 'invalid_shipment_dates'):
            self.ledger.upsert_shipment(
                shipment_id='SHP-US-001', source_lot_id='LOT-CN-SPLIT', canonical_sku='SKU-SPLIT-1',
                dest_warehouse_code='US-ONT8', dest_warehouse_type='fba', dest_market_id='amazon_us',
                qty_shipped=150, cost_currency='USD', status='received', received_at='2026-05-30',
                expected_record_sha256=s1_adj['shipment']['record_sha256'], confirmed=True, idempotency_key='idem-badrecv',
            )

        # 3. Confirmed receipt -> consumes origin reservation & creates FBA destination lot with exact Decimal proration!
        s1_rcv = self.ledger.upsert_shipment(
            shipment_id='SHP-US-001',
            source_lot_id='LOT-CN-SPLIT',
            canonical_sku='SKU-SPLIT-1',
            dest_warehouse_code='US-ONT8',
            dest_warehouse_type='fba',
            dest_market_id='amazon_us',
            dest_lot_id='LOT-US-FBA-001',
            qty_shipped=150,
            cost_currency='USD',
            status='received',
            received_at='2026-06-24',
            expected_record_sha256=s1_adj['shipment']['record_sha256'],
            confirmed=True,
            idempotency_key='idem-shp-1-recv',
        )
        self.assertEqual(s1_rcv['action'], 'received')
        self.assertEqual(s1_rcv['source_lot']['qty_available'], 350)
        self.assertEqual(s1_rcv['source_lot']['qty_reserved'], 0)
        self.assertEqual(s1_rcv['source_lot']['qty_consumed'], 150)
        dlot = s1_rcv['destination_lot']
        self.assertIsNotNone(dlot)
        self.assertEqual(dlot['lot_id'], 'LOT-US-FBA-001')
        self.assertEqual(dlot['qty_received'], 150)
        self.assertEqual(dlot['qty_available'], 150)
        self.assertEqual(dlot['unit_purchase_cost'], '10.0000')
        self.assertEqual(dlot['unit_freight_cost'], '3.3333')  # 500 / 150
        self.assertEqual(dlot['unit_duty_cost'], '1.0000')     # 150 / 150
        self.assertEqual(dlot['unit_prep_cost'], '0.5000')
        self.assertEqual(dlot['landed_unit_cost'], '14.8333')
        self.assertEqual(dlot['source_shipment_id'], 'SHP-US-001')

        # Terminal immutability after received.
        with self.assertRaisesRegex(ValueError, 'shipment_status_terminal'):
            self.ledger.upsert_shipment(
                shipment_id='SHP-US-001', source_lot_id='LOT-CN-SPLIT', canonical_sku='SKU-SPLIT-1',
                dest_warehouse_code='US-ONT8', dest_warehouse_type='fba', dest_market_id='amazon_us',
                qty_shipped=150, cost_currency='USD', status='cancelled',
                expected_record_sha256=s1_rcv['shipment']['record_sha256'], confirmed=True, idempotency_key='idem-term',
            )

        # 4. Split Shipment 2 -> cancel releases reservation back to origin lot & locks terminal state.
        s2 = self.ledger.upsert_shipment(
            shipment_id='SHP-MX-001',
            source_lot_id='LOT-CN-SPLIT',
            canonical_sku='SKU-SPLIT-1',
            dest_warehouse_code='MX-MEX1',
            dest_warehouse_type='ml_full',
            dest_market_id='mercado_mx',
            qty_shipped=100,
            freight_total='200.00',
            duty_total=None,  # Unknown duty!
            cost_currency='USD',
            status='in_transit',
            confirmed=True,
            idempotency_key='idem-shp-2',
        )
        self.assertEqual(s2['source_lot']['qty_available'], 250)
        self.assertEqual(s2['source_lot']['qty_reserved'], 100)
        # Cancelled shipment must reject received_at, and non-received shipments reject dest_lot_id.
        with self.assertRaisesRegex(ValueError, 'invalid_dest_lot_id'):
            self.ledger.upsert_shipment(
                source_lot_id='LOT-CN-SPLIT', canonical_sku='SKU-SPLIT-1',
                dest_warehouse_code='MX-MEX1', dest_warehouse_type='ml_full', dest_market_id='mercado_mx',
                dest_lot_id='LOT-EARLY', qty_shipped=10, cost_currency='USD', status='planned',
                confirmed=True, idempotency_key='idem-early-dlot',
            )
        with self.assertRaisesRegex(ValueError, 'invalid_shipment_dates'):
            self.ledger.upsert_shipment(
                shipment_id='SHP-MX-001', source_lot_id='LOT-CN-SPLIT', canonical_sku='SKU-SPLIT-1',
                dest_warehouse_code='MX-MEX1', dest_warehouse_type='ml_full', dest_market_id='mercado_mx',
                qty_shipped=100, cost_currency='USD', status='cancelled', received_at='2026-06-20',
                expected_record_sha256=s2['shipment']['record_sha256'], confirmed=True, idempotency_key='idem-cancel-rcv',
            )
        s2_cancel = self.ledger.upsert_shipment(
            shipment_id='SHP-MX-001',
            source_lot_id='LOT-CN-SPLIT',
            canonical_sku='SKU-SPLIT-1',
            dest_warehouse_code='MX-MEX1',
            dest_warehouse_type='ml_full',
            dest_market_id='mercado_mx',
            qty_shipped=100,
            cost_currency='USD',
            status='cancelled',
            expected_record_sha256=s2['shipment']['record_sha256'],
            confirmed=True,
            idempotency_key='idem-shp-2-cancel',
        )
        self.assertEqual(s2_cancel['action'], 'cancelled')
        self.assertEqual(s2_cancel['source_lot']['qty_available'], 350)
        self.assertEqual(s2_cancel['source_lot']['qty_reserved'], 0)

        # 5. Missing duty_total on shipment keeps destination unit_duty_cost & landed_unit_cost None (never fabricated 0!).
        s3 = self.ledger.upsert_shipment(
            shipment_id='SHP-MX-002',
            source_lot_id='LOT-CN-SPLIT',
            canonical_sku='SKU-SPLIT-1',
            dest_warehouse_code='MX-MEX1',
            dest_warehouse_type='ml_full',
            dest_market_id='mercado_mx',
            qty_shipped=50,
            freight_total='100.00',
            duty_total=None,
            cost_currency='USD',
            status='in_transit',
            confirmed=True,
            idempotency_key='idem-shp-3',
        )
        s3_rcv = self.ledger.upsert_shipment(
            shipment_id='SHP-MX-002',
            source_lot_id='LOT-CN-SPLIT',
            canonical_sku='SKU-SPLIT-1',
            dest_warehouse_code='MX-MEX1',
            dest_warehouse_type='ml_full',
            dest_market_id='mercado_mx',
            qty_shipped=50,
            cost_currency='USD',
            status='received',
            received_at='2026-06-28',
            expected_record_sha256=s3['shipment']['record_sha256'],
            confirmed=True,
            idempotency_key='idem-shp-3-rcv',
        )
        self.assertEqual(s3_rcv['destination_lot']['unit_freight_cost'], '2.0000')
        self.assertIsNone(s3_rcv['destination_lot']['unit_duty_cost'])
        self.assertIsNone(s3_rcv['destination_lot']['landed_unit_cost'])
        self.assertEqual(s3_rcv['destination_lot']['landed_cost_status'], 'incomplete')

        # 6. Currency mismatch with source lot fails closed.
        with self.assertRaisesRegex(ValueError, 'currency_mismatch'):
            self.ledger.upsert_shipment(
                source_lot_id='LOT-CN-SPLIT', canonical_sku='SKU-SPLIT-1',
                dest_warehouse_code='EU-DE-01', dest_warehouse_type='eu_3pl', dest_market_id='amazon_eu',
                qty_shipped=10, cost_currency='EUR', status='planned', confirmed=True, idempotency_key='idem-ccy-err',
            )

    def test_exact_decimal_fifo_allocation_dry_run_confirmed_incomplete_and_multi_currency(self):
        # 3 lots in chronological FIFO order.
        for idx, (rec_at, qty, cost) in enumerate([
            ('2026-01-01', 30, '10.00'),
            ('2026-02-01', 50, '12.50'),
            ('2026-03-01', 40, '15.00'),
        ], start=1):
            self.ledger.upsert_lot(
                lot_id=f'LOT-FIFO-{idx}',
                canonical_sku='SKU-FIFO-1',
                warehouse_code='US-ONT8',
                warehouse_type='fba',
                market_id='amazon_us',
                qty_received=qty,
                unit_purchase_cost=cost,
                unit_freight_cost='0',
                unit_duty_cost='0',
                unit_prep_cost='0',
                cost_currency='USD',
                received_at=rec_at,
                confirmed=True,
                idempotency_key=f'idem-fifo-lot-{idx}',
            )

        # Dry-run preview: 30 @ 10 + 30 @ 12.5 = 675.0000, avg = 11.2500 (zero writes!).
        prev = self.ledger.allocate_fifo(canonical_sku='SKU-FIFO-1', qty=60, market_id='amazon_us', dry_run=True)
        self.assertEqual(prev['schema'], SCHEMA_FIFO_ALLOC)
        self.assertTrue(prev['dry_run'])
        self.assertFalse(prev['persisted'])
        self.assertTrue(prev['sufficient'])
        self.assertEqual(prev['total_landed_cost'], '675.0000')
        self.assertEqual(prev['weighted_avg_unit_cost'], '11.2500')
        self.assertEqual(prev['cost_status'], 'exact')
        self.assertEqual([(s['lot_id'], s['qty_allocated']) for s in prev['slices']], [('LOT-FIFO-1', 30), ('LOT-FIFO-2', 30)])

        # Confirmed deduction requires confirmed=True.
        with self.assertRaisesRegex(ValueError, 'confirmation_required'):
            self.ledger.allocate_fifo(canonical_sku='SKU-FIFO-1', qty=60, dry_run=False, confirmed=False, idempotency_key='fa-0')

        # Confirmed deduction deducts FIFO lots atomically.
        alloc = self.ledger.allocate_fifo(
            canonical_sku='SKU-FIFO-1', qty=60, market_id='amazon_us', dry_run=False, confirmed=True, idempotency_key='fa-1'
        )
        self.assertTrue(alloc['persisted'])
        self.assertFalse(alloc['reused'])
        self.assertEqual(alloc['total_landed_cost'], '675.0000')

        # Replay returns cached result with reused=True without double deduction.
        alloc_replay = self.ledger.allocate_fifo(
            canonical_sku='SKU-FIFO-1', qty=60, market_id='amazon_us', dry_run=False, confirmed=True, idempotency_key='fa-1'
        )
        self.assertTrue(alloc_replay['reused'])
        self.assertEqual(alloc_replay['allocation_id'], alloc['allocation_id'])

        # Next dry-run consumes remaining 20 of LOT-FIFO-2 + 10 of LOT-FIFO-3 = 250 + 150 = 400.0000.
        next_prev = self.ledger.allocate_fifo(canonical_sku='SKU-FIFO-1', qty=30, market_id='amazon_us', dry_run=True)
        self.assertEqual(next_prev['total_landed_cost'], '400.0000')
        self.assertEqual([(s['lot_id'], s['qty_allocated']) for s in next_prev['slices']], [('LOT-FIFO-2', 20), ('LOT-FIFO-3', 10)])

        # Insufficient inventory: dry-run reports shortfall; confirmed fails closed with zero deduction.
        short = self.ledger.allocate_fifo(canonical_sku='SKU-FIFO-1', qty=100, market_id='amazon_us', dry_run=True)
        self.assertFalse(short['sufficient'])
        self.assertEqual(short['shortfall_qty'], 40)
        with self.assertRaisesRegex(ValueError, 'insufficient_available_inventory'):
            self.ledger.allocate_fifo(
                canonical_sku='SKU-FIFO-1', qty=100, market_id='amazon_us', dry_run=False, confirmed=True, idempotency_key='fa-short'
            )

        # Multi-currency lots NEVER mix USD + EUR into one sum!
        self.ledger.upsert_lot(
            lot_id='LOT-MC-USD', canonical_sku='SKU-MULTI-CCY', warehouse_code='US-1', warehouse_type='fba',
            market_id='amazon_us', qty_received=10, unit_purchase_cost='10', unit_freight_cost='0', unit_duty_cost='0',
            unit_prep_cost='0', cost_currency='USD', received_at='2026-01-01', confirmed=True, idempotency_key='mc-1',
        )
        self.ledger.upsert_lot(
            lot_id='LOT-MC-EUR', canonical_sku='SKU-MULTI-CCY', warehouse_code='DE-1', warehouse_type='fba',
            market_id='amazon_eu', qty_received=10, unit_purchase_cost='8', unit_freight_cost='0', unit_duty_cost='0',
            unit_prep_cost='0', cost_currency='EUR', received_at='2026-02-01', confirmed=True, idempotency_key='mc-2',
        )
        mc_prev = self.ledger.allocate_fifo(canonical_sku='SKU-MULTI-CCY', qty=15, dry_run=True)
        self.assertEqual(mc_prev['cost_currency'], 'MULTI_CURRENCY')
        self.assertIsNone(mc_prev['total_landed_cost'])
        self.assertEqual(mc_prev['cost_status'], 'multi_currency')
        self.assertEqual(mc_prev['by_currency'], {'EUR': '40.0000', 'USD': '100.0000'})

    def test_inventory_health_safety_stock_fba_28d_threshold_stockout_and_unmeasured_honesty(self):
        # 1. Amazon US FBA lot (100 units) + inbound shipment (50 units, transit 25d)
        self._create_cn_lot(lot_id='LOT-CN-H1', sku='SKU-FBA-1', qty=200, key='h-cn-1')
        self.ledger.upsert_lot(
            lot_id='LOT-FBA-H1', canonical_sku='SKU-FBA-1', warehouse_code='US-ONT8', warehouse_type='fba',
            market_id='amazon_us', qty_received=100, unit_purchase_cost='10', unit_freight_cost='2', unit_duty_cost='1',
            unit_prep_cost='0.5', cost_currency='USD', received_at='2026-05-01', confirmed=True, idempotency_key='h-fba-1',
        )
        self.ledger.upsert_shipment(
            shipment_id='SHP-H1', source_lot_id='LOT-CN-H1', canonical_sku='SKU-FBA-1',
            dest_warehouse_code='US-ONT8', dest_warehouse_type='fba', dest_market_id='amazon_us',
            qty_shipped=50, cost_currency='USD', transit_days_est=25, status='in_transit', confirmed=True, idempotency_key='h-shp-1',
        )
        # 2. Amazon US mixed FBA (50 units) + US 3PL (200 units) -> FBA 10d < 28d MUST still trigger low_inventory_risk!
        self.ledger.upsert_lot(
            lot_id='LOT-MIX-FBA', canonical_sku='SKU-FBA-MIX', warehouse_code='US-ONT8', warehouse_type='fba',
            market_id='amazon_us', qty_received=50, unit_purchase_cost='10', unit_freight_cost='2', unit_duty_cost='1',
            unit_prep_cost='0.5', cost_currency='USD', received_at='2026-05-01', confirmed=True, idempotency_key='h-mix-1',
        )
        self.ledger.upsert_lot(
            lot_id='LOT-MIX-3PL', canonical_sku='SKU-FBA-MIX', warehouse_code='US-LA-3PL', warehouse_type='us_3pl',
            market_id='amazon_us', qty_received=200, unit_purchase_cost='10', unit_freight_cost='2', unit_duty_cost='1',
            unit_prep_cost='0.5', cost_currency='USD', received_at='2026-05-01', confirmed=True, idempotency_key='h-mix-2',
        )
        # 3. Mercado MX FULL lot (100 units) + inbound (transit 12d) -> 20d > 12d and non-FBA -> healthy!
        self._create_cn_lot(lot_id='LOT-CN-MX', sku='SKU-ML-1', qty=100, key='h-cn-mx')
        self.ledger.upsert_lot(
            lot_id='LOT-ML-H1', canonical_sku='SKU-ML-1', warehouse_code='MX-MEX1', warehouse_type='ml_full',
            market_id='mercado_mx', qty_received=100, unit_purchase_cost='10', unit_freight_cost='2', unit_duty_cost='1',
            unit_prep_cost='0.5', cost_currency='USD', received_at='2026-05-01', confirmed=True, idempotency_key='h-ml-1',
        )
        self.ledger.upsert_shipment(
            shipment_id='SHP-ML-H1', source_lot_id='LOT-CN-MX', canonical_sku='SKU-ML-1',
            dest_warehouse_code='MX-MEX1', dest_warehouse_type='ml_full', dest_market_id='mercado_mx',
            qty_shipped=40, cost_currency='USD', transit_days_est=12, status='in_transit', confirmed=True, idempotency_key='h-ml-shp-1',
        )

        # A. Without velocity -> ALL buckets strictly unmeasured (never fabricates velocity!).
        no_vel = self.ledger.get_report()
        self.assertEqual(no_vel['summary']['unmeasured_health_count'], len(no_vel['inventory_health']))
        for row in no_vel['inventory_health']:
            self.assertEqual(row['health_status'], 'unmeasured')
            self.assertIsNone(row['days_of_supply'])
            self.assertIsNone(row['low_inventory_risk'])
            self.assertIsNone(row['stockout_risk'])
            self.assertEqual(row['unmeasured_reason'], 'daily_sales_velocity_missing')

        # B. With velocity = 5/day -> verifies FBA < 28d, stockout <= transit_days_est, and non-FBA healthy.
        with_vel = self.ledger.get_report(daily_sales_velocity='5')
        by_key = {(h['canonical_sku'], h['market_id']): h for h in with_vel['inventory_health']}

        fba1 = by_key[('SKU-FBA-1', 'amazon_us')]
        self.assertEqual(fba1['days_of_supply'], '20.00')
        self.assertEqual(fba1['days_of_supply_with_inbound'], '30.00')
        self.assertEqual(fba1['fba_low_inventory_threshold_days'], FBA_LOW_INVENTORY_THRESHOLD_DAYS)
        self.assertTrue(fba1['low_inventory_risk'])   # 20 < 28
        self.assertTrue(fba1['stockout_risk'])        # 20 <= 25
        self.assertEqual(fba1['health_status'], 'stockout_risk')

        fba_mix = by_key[('SKU-FBA-MIX', 'amazon_us')]
        self.assertEqual(fba_mix['days_of_supply'], '50.00')
        self.assertEqual(fba_mix['fba_days_of_supply'], '10.00')
        self.assertTrue(fba_mix['low_inventory_risk'])  # FBA bin 10d < 28d NOT masked by US 3PL!
        self.assertEqual(fba_mix['health_status'], 'low_inventory_risk')

        ml1 = by_key[('SKU-ML-1', 'mercado_mx')]
        self.assertEqual(ml1['days_of_supply'], '20.00')
        self.assertFalse(ml1['has_fba'])
        self.assertFalse(ml1['low_inventory_risk'])
        self.assertFalse(ml1['stockout_risk'])  # 20 > 12
        self.assertEqual(ml1['health_status'], 'healthy')

        # C. Per-SKU velocity_by_sku overrides global velocity, and include_empty_lots=False still catches 0-stock stockout!
        self.ledger.upsert_lot(
            lot_id='LOT-ZERO-1', canonical_sku='SKU-ZERO', warehouse_code='US-ONT8', warehouse_type='fba',
            market_id='amazon_us', qty_received=10, qty_available=0, unit_purchase_cost='5', unit_freight_cost='1',
            unit_duty_cost='0', unit_prep_cost='0', cost_currency='USD', received_at='2026-05-01',
            confirmed=True, idempotency_key='h-zero-1',
        )
        per_sku = self.ledger.get_report(
            include_empty_lots=False,
            daily_sales_velocity='5',
            velocity_by_sku={'SKU-ML-1': '10', 'SKU-ZERO': '2'},
        )
        self.assertTrue(all(l['qty_available'] > 0 for l in per_sku['lots']))
        by_key_2 = {(h['canonical_sku'], h['market_id']): h for h in per_sku['inventory_health']}
        # SKU-ML-1 at velocity 10 -> 10d <= 12d transit -> stockout_risk!
        self.assertEqual(by_key_2[('SKU-ML-1', 'mercado_mx')]['days_of_supply'], '10.00')
        self.assertTrue(by_key_2[('SKU-ML-1', 'mercado_mx')]['stockout_risk'])
        # SKU-ZERO at 0 available -> stockout_risk=True even with include_empty_lots=False!
        self.assertEqual(by_key_2[('SKU-ZERO', 'amazon_us')]['days_of_supply'], '0.00')
        self.assertTrue(by_key_2[('SKU-ZERO', 'amazon_us')]['stockout_risk'])
        self.assertTrue(by_key_2[('SKU-ZERO', 'amazon_us')]['low_inventory_risk'])

        # Invalid velocities fail closed.
        for bad_vel in ('0', '-3', True, 5.5):
            with self.assertRaisesRegex(ValueError, 'invalid_daily_sales_velocity'):
                self.ledger.get_report(daily_sales_velocity=bad_vel)

    def test_concurrency_parallel_shipments_fifo_and_optimistic_locks_no_oversell(self):
        # 1. 6 parallel threads racing to ship 200 units each from a 350-unit lot -> EXACTLY 1 succeeds!
        lot_res = self._create_cn_lot(lot_id='LOT-RACE-SHP', sku='SKU-RACE-1', qty=350, key='race-lot-1')
        barrier_1 = threading.Barrier(6)

        def ship_worker(idx):
            barrier_1.wait(timeout=5.0)
            try:
                self.ledger.upsert_shipment(
                    source_lot_id='LOT-RACE-SHP',
                    canonical_sku='SKU-RACE-1',
                    dest_warehouse_code='US-ONT8',
                    dest_warehouse_type='fba',
                    dest_market_id='amazon_us',
                    qty_shipped=200,
                    cost_currency='USD',
                    status='in_transit',
                    confirmed=True,
                    idempotency_key=f'race-shp-{idx}',
                )
                return 'ok'
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes_1 = list(pool.map(ship_worker, range(6)))
        self.assertEqual(outcomes_1.count('ok'), 1)
        self.assertEqual(outcomes_1.count('insufficient_lot_available_qty'), 5)
        lot_after_1 = self.ledger.get_report(canonical_sku='SKU-RACE-1')['lots'][0]
        self.assertEqual(lot_after_1['qty_available'], 150)
        self.assertEqual(lot_after_1['qty_reserved'], 200)

        # 2. 6 parallel threads racing to FIFO-allocate 40 units each from 100-unit lot -> EXACTLY 2 succeed!
        self.ledger.upsert_lot(
            lot_id='LOT-RACE-FIFO', canonical_sku='SKU-RACE-FIFO', warehouse_code='US-ONT8', warehouse_type='fba',
            market_id='amazon_us', qty_received=100, unit_purchase_cost='10', unit_freight_cost='1', unit_duty_cost='0',
            unit_prep_cost='0', cost_currency='USD', received_at='2026-05-01', confirmed=True, idempotency_key='race-fifo-lot',
        )
        barrier_2 = threading.Barrier(6)

        def fifo_worker(idx):
            barrier_2.wait(timeout=5.0)
            try:
                self.ledger.allocate_fifo(
                    canonical_sku='SKU-RACE-FIFO', qty=40, dry_run=False, confirmed=True, idempotency_key=f'race-fa-{idx}'
                )
                return 'ok'
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes_2 = list(pool.map(fifo_worker, range(6)))
        self.assertEqual(outcomes_2.count('ok'), 2)
        self.assertEqual(outcomes_2.count('insufficient_available_inventory'), 4)
        self.assertEqual(self.ledger.get_report(canonical_sku='SKU-RACE-FIFO')['lots'][0]['qty_available'], 20)

        # 3. 6 parallel threads racing to update the SAME lot with the SAME expected_record_sha256 -> EXACTLY 1 wins!
        shared_sha = lot_res['lot']['record_sha256']
        # Re-read current sha after shipment reservation updated revision!
        current_sha = lot_after_1['record_sha256']
        self.assertNotEqual(shared_sha, current_sha)
        barrier_3 = threading.Barrier(6)

        def lock_worker(idx):
            barrier_3.wait(timeout=5.0)
            try:
                self.ledger.upsert_lot(
                    lot_id='LOT-RACE-SHP', canonical_sku='SKU-RACE-1', warehouse_code='CN-SZ-01',
                    warehouse_type='cn_staging', market_id='cn_origin', qty_received=350, cost_currency='USD',
                    received_at='2026-05-01', notes=f'note-{idx}', expected_record_sha256=current_sha,
                    confirmed=True, idempotency_key=f'race-lock-{idx}',
                )
                return 'ok'
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes_3 = list(pool.map(lock_worker, range(6)))
        self.assertEqual(outcomes_3.count('ok'), 1)
        self.assertEqual(outcomes_3.count('lot_record_changed'), 5)

    def test_mcp_tool_specs_annotations_definitions_and_invoke_dispatch(self):
        names = [spec['name'] for spec in TOOL_SPECS]
        self.assertEqual(names, [
            'commerce_warehouse_lots_get',
            'commerce_warehouse_lot_upsert',
            'commerce_inbound_shipment_upsert',
        ])
        self.assertEqual(READ_ONLY, frozenset({'commerce_warehouse_lots_get'}))
        self.assertEqual(MCP_ANNOTATIONS['commerce_warehouse_lots_get'], {
            'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False,
        })
        self.assertEqual(MCP_ANNOTATIONS['commerce_warehouse_lot_upsert'], {
            'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False,
        })
        self.assertEqual(MCP_ANNOTATIONS['commerce_inbound_shipment_upsert'], {
            'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False,
        })

        # definitions() deep-copy isolation.
        defs = definitions()
        self.assertEqual(len(defs), 3)
        defs[0][2]['properties']['warehouse_type']['enum'].append('mutated')
        self.assertNotIn('mutated', TOOL_SPECS[0]['input_schema']['properties']['warehouse_type']['enum'])

        # End-to-end invoke() across all 3 MCP tools.
        lot_out = self.ledger.invoke('commerce_warehouse_lot_upsert', {
            'lot_id': 'LOT-MCP-1',
            'canonical_sku': 'SKU-MCP-1',
            'warehouse_code': 'CN-SZ-01',
            'warehouse_type': 'cn_staging',
            'market_id': 'cn_origin',
            'qty_received': 100,
            'unit_purchase_cost': '8.00',
            'unit_freight_cost': '0',
            'unit_duty_cost': '0',
            'unit_prep_cost': '0.25',
            'cost_currency': 'USD',
            'received_at': '2026-06-01',
            'confirmed': True,
            'idempotency_key': 'mcp-lot-1',
        })
        self.assertEqual(lot_out['action'], 'created')

        shp_out = self.ledger.invoke('commerce_inbound_shipment_upsert', {
            'shipment_id': 'SHP-MCP-1',
            'source_lot_id': 'LOT-MCP-1',
            'canonical_sku': 'SKU-MCP-1',
            'dest_warehouse_code': 'US-ONT8',
            'dest_warehouse_type': 'fba',
            'dest_market_id': 'amazon_us',
            'qty_shipped': 60,
            'freight_total': '120.00',
            'duty_total': '30.00',
            'cost_currency': 'USD',
            'transit_days_est': 20,
            'status': 'in_transit',
            'confirmed': True,
            'idempotency_key': 'mcp-shp-1',
        })
        self.assertEqual(shp_out['action'], 'created')

        get_out = self.ledger.invoke('commerce_warehouse_lots_get', {
            'canonical_sku': 'SKU-MCP-1',
            'daily_sales_velocity': '3',
        })
        self.assertEqual(get_out['summary']['lot_count'], 1)
        self.assertEqual(get_out['summary']['in_transit_shipment_count'], 1)

        with self.assertRaisesRegex(ValueError, 'unknown_tool'):
            self.ledger.invoke('commerce_warehouse_lots_delete', {})
        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            self.ledger.invoke('commerce_warehouse_lots_get', {'unknown': 1})
        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            self.ledger.invoke('commerce_warehouse_lot_upsert', {'canonical_sku': 'SKU-1'})
        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            self.ledger.invoke('commerce_inbound_shipment_upsert', {'source_lot_id': 'LOT-1'})

        # Verify TOOL_SPECS properties all use plain scalar JSON Schema types (no union list types).
        for spec in TOOL_SPECS:
            for prop_name, prop_rule in spec['input_schema']['properties'].items():
                self.assertIsInstance(prop_rule['type'], str, f'{spec["name"]}.{prop_name} must use scalar type')

    def test_verifier_regressions_subquant_velocity_time_travel_qty_delta_and_iso_currency(self):
        # 1. Non-ISO currency rejected; valid ISO currency CAD accepted.
        with self.assertRaisesRegex(ValueError, 'invalid_cost_currency'):
            self.ledger.upsert_lot(
                canonical_sku='SKU-REG-1', warehouse_code='US-ONT8', warehouse_type='fba', market_id='amazon_us',
                qty_received=10, cost_currency='ZZZ', received_at='2026-06-20', confirmed=True, idempotency_key='reg-zzz',
            )
        cad_lot = self.ledger.upsert_lot(
            lot_id='LOT-REG-CAD', canonical_sku='SKU-REG-1', warehouse_code='CA-YYZ1', warehouse_type='fba',
            market_id='amazon_us', qty_received=100, unit_purchase_cost='10.00', unit_freight_cost='0',
            unit_duty_cost='0', unit_prep_cost='0', cost_currency='CAD', received_at='2026-06-20',
            confirmed=True, idempotency_key='reg-cad',
        )
        self.assertEqual(cad_lot['lot']['cost_currency'], 'CAD')

        # 2. Sub-quantization velocity ('0.00001') and scientific notation ('1e2', '1E-5') fail closed (no DivisionByZero).
        for bad_vel in ('0.00001', '0.00004', '1e2', '1E-5'):
            with self.assertRaisesRegex(ValueError, 'invalid_daily_sales_velocity'):
                self.ledger.get_report(daily_sales_velocity=bad_vel)
            with self.assertRaisesRegex(ValueError, 'invalid_daily_sales_velocity'):
                self.ledger.get_report(velocity_by_sku={'SKU-REG-1': bad_vel})
        for bad_cost in ('1e2', '1E-2'):
            with self.assertRaisesRegex(ValueError, 'invalid_cost_value'):
                self.ledger.upsert_lot(
                    canonical_sku='SKU-REG-1', warehouse_code='US-ONT8', warehouse_type='fba', market_id='amazon_us',
                    qty_received=10, unit_purchase_cost=bad_cost, cost_currency='USD', received_at='2026-06-20',
                    confirmed=True, idempotency_key=f'reg-sci-{bad_cost}',
                )

        # 3. Updating qty_received without qty_available preserves qty_consumed and adds delta to qty_available!
        self.ledger.allocate_fifo(
            canonical_sku='SKU-REG-1', qty=40, warehouse_code='CA-YYZ1', dry_run=False, confirmed=True, idempotency_key='reg-fifo-40'
        )
        after_fifo = next(l for l in self.ledger.get_report(canonical_sku='SKU-REG-1')['lots'] if l['lot_id'] == 'LOT-REG-CAD')
        self.assertEqual((after_fifo['qty_available'], after_fifo['qty_consumed']), (60, 40))

        recount = self.ledger.upsert_lot(
            lot_id='LOT-REG-CAD', canonical_sku='SKU-REG-1', warehouse_code='CA-YYZ1', warehouse_type='fba',
            market_id='amazon_us', qty_received=120, unit_purchase_cost='10.00', unit_freight_cost='0',
            unit_duty_cost='0', unit_prep_cost='0', cost_currency='CAD', received_at='2026-06-20',
            expected_record_sha256=after_fifo['record_sha256'], confirmed=True, idempotency_key='reg-recount-120',
        )
        self.assertEqual(recount['lot']['qty_received'], 120)
        self.assertEqual(recount['lot']['qty_available'], 80)   # 60 + 20 newly received!
        self.assertEqual(recount['lot']['qty_consumed'], 40)    # Preserved, NOT inflated to 60!

        # Shrinking qty_received below consumed + reserved (40) fails closed.
        with self.assertRaisesRegex(ValueError, 'lot_consumed_qty_cannot_decrease'):
            self.ledger.upsert_lot(
                lot_id='LOT-REG-CAD', canonical_sku='SKU-REG-1', warehouse_code='CA-YYZ1', warehouse_type='fba',
                market_id='amazon_us', qty_received=30, cost_currency='CAD', received_at='2026-06-20',
                expected_record_sha256=recount['lot']['record_sha256'], confirmed=True, idempotency_key='reg-shrink-30',
            )

        # 4. Time-travel inbound shipments dated before origin lot's received_at ('2026-06-20') are rejected!
        self._create_cn_lot(lot_id='LOT-CN-TT', sku='SKU-TT-1', qty=100, received_at='2026-06-20', key='reg-cn-tt')
        with self.assertRaisesRegex(ValueError, 'invalid_shipment_dates'):
            self.ledger.upsert_shipment(
                shipment_id='SHP-TT-BAD1', source_lot_id='LOT-CN-TT', canonical_sku='SKU-TT-1',
                dest_warehouse_code='US-ONT8', dest_warehouse_type='fba', dest_market_id='amazon_us',
                qty_shipped=20, cost_currency='USD', status='in_transit', dispatched_at='2026-06-01',
                confirmed=True, idempotency_key='reg-tt-disp',
            )
        with self.assertRaisesRegex(ValueError, 'invalid_shipment_dates'):
            self.ledger.upsert_shipment(
                shipment_id='SHP-TT-BAD2', source_lot_id='LOT-CN-TT', canonical_sku='SKU-TT-1',
                dest_warehouse_code='US-ONT8', dest_warehouse_type='fba', dest_market_id='amazon_us',
                qty_shipped=20, cost_currency='USD', status='planned', eta_at='2026-06-10',
                confirmed=True, idempotency_key='reg-tt-eta',
            )
        valid_shp = self.ledger.upsert_shipment(
            shipment_id='SHP-TT-OK', source_lot_id='LOT-CN-TT', canonical_sku='SKU-TT-1',
            dest_warehouse_code='US-ONT8', dest_warehouse_type='fba', dest_market_id='amazon_us',
            qty_shipped=20, cost_currency='USD', status='in_transit',
            confirmed=True, idempotency_key='reg-tt-ok',
        )
        with self.assertRaisesRegex(ValueError, 'invalid_shipment_dates'):
            self.ledger.upsert_shipment(
                shipment_id='SHP-TT-OK', source_lot_id='LOT-CN-TT', canonical_sku='SKU-TT-1',
                dest_warehouse_code='US-ONT8', dest_warehouse_type='fba', dest_market_id='amazon_us',
                qty_shipped=20, cost_currency='USD', status='received', received_at='2026-06-05',
                expected_record_sha256=valid_shp['shipment']['record_sha256'],
                confirmed=True, idempotency_key='reg-tt-recv',
            )


if __name__ == '__main__':
    unittest.main()
