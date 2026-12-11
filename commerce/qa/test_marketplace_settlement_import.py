"""Offline unit tests for confirmed multi-platform settlement import bridge."""
from __future__ import annotations

from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import marketplace_adapters
import marketplace_settlement_import as msi
from commerce_core import Core
from service import Commerce, S, schema


def _sha256(content: str | bytes) -> str:
    raw = content if isinstance(content, bytes) else content.encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _amazon_us_tsv(*, order_id: str = '111-2222222-3333333', settlement_id: str = 'AMZ-SET-202606', buyer_email: str = '') -> str:
    cols = [
        'settlement-id',
        'currency',
        'transaction-type',
        'order-id',
        'sku',
        'amount-type',
        'amount-description',
        'amount',
        'posted-date-time',
        'buyer-name',
        'buyer-email',
    ]
    rows = [
        [settlement_id, 'USD', '', '', '', '', '', '', '2026-06-02T00:00:00Z', '', ''],
        [settlement_id, '', 'Order', order_id, 'SKU-AMZ-1', 'ItemPrice', 'Principal', '50.00', '2026-06-02T12:00:00Z', 'Synthetic Buyer One', buyer_email],
        [settlement_id, '', 'Order', order_id, 'SKU-AMZ-1', 'ItemFees', 'Commission', '-7.50', '2026-06-02T12:00:00Z', 'Synthetic Buyer One', buyer_email],
        [settlement_id, '', 'Order', order_id, 'SKU-AMZ-1', 'ItemFees', 'FBAPerUnitFulfillmentFee', '-4.50', '2026-06-02T12:00:00Z', 'Synthetic Buyer One', buyer_email],
        [settlement_id, '', 'Transfer', '', '', 'Payout', 'Payout', '38.00', '2026-06-03T08:00:00Z', '', ''],
    ]
    return '\n'.join('\t'.join(r) for r in [cols, *rows]) + '\n'


def _tiktok_us_csv() -> str:
    return (
        'statement_id,order_id,sku,currency,order_settled_time,gross_sales,'
        'platform_commission,shipping_fee,affiliate_commission,settlement_amount,buyer_phone\n'
        'TT-STMT-01,TT-ORD-100,SKU-TT-1,USD,2026-06-05T10:00:00Z,40.00,-3.20,-2.80,-4.00,30.00,+1-555-0100\n'
    )


def _tiktok_uk_json() -> str:
    payload = {
        'statements': [
            {
                'statement_id': 'TT-UK-STMT-02',
                'order_id': 'TT-UK-ORD-200',
                'sku': 'SKU-TT-UK-1',
                'currency': 'GBP',
                'settlement_time': '2026-06-06T11:30:00Z',
                'gross_sales': '80.00',
                'platform_commission': '-6.40',
                'shipping_fee': '-3.60',
                'settlement_amount': '70.00',
            }
        ]
    }
    return json.dumps(payload, ensure_ascii=False)


def _mercado_mx_csv() -> str:
    return (
        'period_key,order_id,sku,currency,release_date,gross_amount,'
        'marketplace_fee,shipping_cost,tax_withholding,net_received_amount\n'
        'ML-2026-06,ML-ORD-200,MLM-SKU-1,MXN,2026-06-08T15:00:00Z,1000.00,-150.00,-80.00,-50.00,720.00\n'
    )


def _mercado_br_json() -> str:
    payload = {
        'results': [
            {
                'period_key': 'MLB-2026-06',
                'order_id': 'MLB-ORD-301',
                'sku': 'MLB-SKU-9',
                'currency_id': 'BRL',
                'release_date': '2026-06-09T14:00:00Z',
                'gross_amount': '250.00',
                'marketplace_fee': '-37.50',
                'shipping_cost': '-22.50',
                'net_received_amount': '190.00',
            }
        ]
    }
    return json.dumps(payload, ensure_ascii=False)


class MarketplaceSettlementImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.tmp.name)
        self.importer = msi.MarketplaceSettlementImporter(
            self.app.core,
            settlement_reconciliation=self.app.settlement_reconciliation,
        )

    def tearDown(self):
        try:
            self.app.autonomy.stop()
        finally:
            try:
                self.app.feishu_longconn.stop()
            finally:
                self.app.core.close()
                self.tmp.cleanup()

    def _import_order_line(
        self,
        *,
        platform: str,
        store_ref: str,
        market: str,
        order_id: str,
        sku: str,
        order_date: str,
        unit_price: str,
        currency: str,
        synthetic: bool = False,
        key_suffix: str = '1',
    ):
        content = (
            'order_id,line_id,sku,order_date,quantity,unit_price,currency\n'
            f'{order_id},{sku},{sku},{order_date},1,{unit_price},{currency}\n'
        )
        mapping = {
            k: k
            for k in ('order_id', 'line_id', 'sku', 'order_date', 'quantity', 'unit_price', 'currency')
        }
        scope = {'platform': platform, 'store_ref': store_ref, 'market': market}
        batch = self.app.invoke(
            'commerce_order_import_preview',
            {
                'filename': f'orders-{key_suffix}.csv',
                'content': content,
                'scope': scope,
                'synthetic': synthetic,
                'field_mapping': mapping,
                'idempotency_key': f'ord-prev-{key_suffix}',
            },
            'test',
        )
        return self.app.invoke(
            'commerce_order_import_confirm',
            {
                'batch_id': batch['id'],
                'expected_sha256': batch['sha256'],
                'confirmed': True,
                'idempotency_key': f'ord-conf-{key_suffix}',
            },
            'test',
        )

    def test_amazon_tsv_confirmed_import_and_real_reconciliation(self):
        buyer_email = 'synthetic.buyer' + '@' + 'example.invalid'
        tsv = _amazon_us_tsv(buyer_email=buyer_email)
        preview = marketplace_adapters.parse_settlement_export('amazon', 'US', tsv)

        self._import_order_line(
            platform='amazon',
            store_ref='amz-us-main',
            market='US',
            order_id='111-2222222-3333333',
            sku='SKU-AMZ-1',
            order_date='2026-06-01',
            unit_price='50.00',
            currency='USD',
            synthetic=False,
            key_suffix='amz-1',
        )

        receipt = self.importer.import_export(
            'amazon',
            'US',
            tsv,
            store_ref='amz-us-main',
            expected_content_sha256=preview['content_sha256'],
            confirmed=True,
            idempotency_key='amz-imp-001',
            actor='finance-op',
        )

        self.assertEqual(receipt['schema'], msi.SCHEMA)
        self.assertEqual(receipt['platform'], 'amazon')
        self.assertEqual(receipt['market'], 'US')
        self.assertEqual(receipt['store_ref'], 'amz-us-main')
        self.assertEqual(receipt['format'], 'tsv')
        self.assertEqual(receipt['content_sha256'], preview['content_sha256'])
        self.assertEqual(receipt['line_count'], 4)
        self.assertEqual(receipt['currencies'], ['USD'])
        self.assertEqual(
            receipt['totals'],
            {
                'USD': {
                    'commission': '-7.50',
                    'fulfillment': '-4.50',
                    'payout': '38.00',
                    'sale': '50.00',
                }
            },
        )
        self.assertFalse(receipt['reused'])
        self.assertFalse(receipt['already_imported'])
        self.assertIsNone(receipt['dedup_reason'])
        self.assertTrue(receipt['persisted'])
        self.assertFalse(receipt['external_execution_allowed'])
        self.assertFalse(receipt['currency_conversion'])
        self.assertEqual(receipt['actor'], 'finance-op')

        # Real SettlementReconciliation batch readback + reconciliation + report export
        batch = self.app.settlement_reconciliation.get(receipt['settlement_batch_id'])
        self.assertEqual(batch['status'], 'confirmed')
        self.assertEqual(batch['accepted_count'], 4)
        self.assertEqual(batch['quarantined_count'], 0)
        self.assertEqual(batch['content_sha256'], preview['content_sha256'])

        reconciled = self.app.settlement_reconciliation.reconcile(receipt['settlement_batch_id'])
        self.assertEqual(reconciled['scope'], {'platform': 'amazon', 'store_ref': 'amz-us-main', 'market': 'US'})
        self.assertEqual(len(reconciled['orders']), 1)
        self.assertEqual(reconciled['summary_by_currency'][0]['currency'], 'USD')
        self.assertEqual(reconciled['summary_by_currency'][0]['platform_net'], '38.00')
        self.assertEqual(reconciled['summary_by_currency'][0]['payout_total'], '38.00')
        self.assertEqual(reconciled['summary_by_currency'][0]['cash_variance_against_platform_net'], '0.00')
        self.assertEqual(reconciled['cash_allocations'][0]['basis'], 'period')
        self.assertEqual(reconciled['cash_allocations'][0]['variance'], '0.00')

        saved = self.app.settlement_reconciliation.save_report(
            receipt['settlement_batch_id'],
            reconciled['basis_sha256'],
            'amz-rep-001',
        )
        self.assertEqual(saved['version'], 1)
        exported = self.app.settlement_reconciliation.export(receipt['settlement_batch_id'], report_id=saved['id'])
        self.assertIn('AMZ-SET-202606', exported['content'])
        self.assertNotIn(buyer_email, exported['content'])
        self.assertNotIn('Synthetic Buyer One', exported['content'])

    def test_tiktok_csv_and_json_confirmed_imports(self):
        csv_text = _tiktok_us_csv()
        r_csv = self.importer.import_export(
            'tiktok',
            'US',
            csv_text,
            store_ref='tt-us-shop',
            expected_content_sha256=_sha256(csv_text),
            confirmed=True,
            idempotency_key='tt-csv-001',
        )
        self.assertEqual(r_csv['format'], 'csv')
        self.assertEqual(r_csv['line_count'], 5)
        self.assertEqual(r_csv['currencies'], ['USD'])
        self.assertEqual(
            r_csv['totals']['USD'],
            {
                'advertising': '-4.00',
                'commission': '-3.20',
                'fulfillment': '-2.80',
                'payout': '30.00',
                'sale': '40.00',
            },
        )
        batch_csv = self.app.settlement_reconciliation.get(r_csv['settlement_batch_id'])
        self.assertEqual(batch_csv['status'], 'confirmed')
        self.assertEqual(batch_csv['accepted_count'], 5)

        json_text = _tiktok_uk_json()
        r_json = self.importer.import_export(
            'tiktok',
            'UK',
            json_text,
            store_ref='tt-uk-shop',
            expected_content_sha256=_sha256(json_text),
            confirmed=True,
            idempotency_key='tt-json-001',
            fmt='json',
        )
        self.assertEqual(r_json['format'], 'json')
        self.assertEqual(r_json['line_count'], 4)
        self.assertEqual(r_json['currencies'], ['GBP'])
        self.assertEqual(
            r_json['totals']['GBP'],
            {
                'commission': '-6.40',
                'fulfillment': '-3.60',
                'payout': '70.00',
                'sale': '80.00',
            },
        )
        # Before order import: order-bound payout stays unmatched (HOLD), never fabricated as matched cash
        reconciled_uk_before = self.app.settlement_reconciliation.reconcile(r_json['settlement_batch_id'])
        self.assertEqual(reconciled_uk_before['status'], 'HOLD')
        self.assertEqual(len(reconciled_uk_before['unmatched_entries']), 4)

        # After importing matching TikTok UK order line: payout and platform_net reconcile to 0.00 variance
        self._import_order_line(
            platform='tiktok',
            store_ref='tt-uk-shop',
            market='UK',
            order_id='TT-UK-ORD-200',
            sku='SKU-TT-UK-1',
            order_date='2026-06-05',
            unit_price='80.00',
            currency='GBP',
            synthetic=False,
            key_suffix='tt-uk-1',
        )
        reconciled_uk = self.app.settlement_reconciliation.reconcile(r_json['settlement_batch_id'])
        self.assertEqual(reconciled_uk['summary_by_currency'][0]['currency'], 'GBP')
        self.assertEqual(reconciled_uk['summary_by_currency'][0]['platform_net'], '70.00')
        self.assertEqual(reconciled_uk['summary_by_currency'][0]['payout_total'], '70.00')
        self.assertEqual(reconciled_uk['summary_by_currency'][0]['cash_variance_against_platform_net'], '0.00')

    def test_mercado_csv_and_json_confirmed_imports_and_reconcile(self):
        mx_csv = _mercado_mx_csv()
        self._import_order_line(
            platform='mercado',
            store_ref='ml-mx-store',
            market='MX',
            order_id='ML-ORD-200',
            sku='MLM-SKU-1',
            order_date='2026-06-07',
            unit_price='1000.00',
            currency='MXN',
            synthetic=False,
            key_suffix='ml-mx-1',
        )
        r_mx = self.importer.import_export(
            'mercado',
            'MX',
            mx_csv,
            store_ref='ml-mx-store',
            expected_content_sha256=_sha256(mx_csv),
            confirmed=True,
            idempotency_key='ml-mx-001',
        )
        self.assertEqual(r_mx['format'], 'csv')
        self.assertEqual(r_mx['line_count'], 5)
        self.assertEqual(r_mx['currencies'], ['MXN'])
        self.assertEqual(
            r_mx['totals']['MXN'],
            {
                'adjustment': '-50.00',
                'commission': '-150.00',
                'fulfillment': '-80.00',
                'payout': '720.00',
                'sale': '1000.00',
            },
        )
        rec_mx = self.app.settlement_reconciliation.reconcile(r_mx['settlement_batch_id'])
        self.assertEqual(rec_mx['summary_by_currency'][0]['platform_net'], '720.00')
        self.assertEqual(rec_mx['summary_by_currency'][0]['payout_total'], '720.00')
        self.assertEqual(rec_mx['summary_by_currency'][0]['cash_variance_against_platform_net'], '0.00')

        br_json = _mercado_br_json()
        r_br = self.importer.import_export(
            'mercado',
            'BR',
            br_json,
            store_ref='ml-br-store',
            expected_content_sha256=_sha256(br_json),
            confirmed=True,
            idempotency_key='ml-br-001',
        )
        self.assertEqual(r_br['format'], 'json')
        self.assertEqual(r_br['currencies'], ['BRL'])
        self.assertEqual(r_br['totals']['BRL']['payout'], '190.00')

    def test_fail_closed_confirmation_hash_empty_oversize_and_dates(self):
        tsv = _amazon_us_tsv()
        sha = _sha256(tsv)

        # confirmed must be strictly True
        for bad_confirm in (False, 1, 'true', None):
            with self.assertRaisesRegex(ValueError, '^confirmation_required$'):
                self.importer.import_export(
                    'amazon',
                    'US',
                    tsv,
                    store_ref='amz-us',
                    expected_content_sha256=sha,
                    confirmed=bad_confirm,
                    idempotency_key='k-unconfirmed',
                )

        # SHA mismatch
        with self.assertRaisesRegex(ValueError, '^content_sha256_mismatch$'):
            self.importer.import_export(
                'amazon',
                'US',
                tsv,
                store_ref='amz-us',
                expected_content_sha256='0' * 64,
                confirmed=True,
                idempotency_key='k-mismatch',
            )

        # Malformed SHA
        with self.assertRaisesRegex(ValueError, '^invalid_expected_content_sha256$'):
            self.importer.import_export(
                'amazon',
                'US',
                tsv,
                store_ref='amz-us',
                expected_content_sha256='NOT-A-HEX-HASH',
                confirmed=True,
                idempotency_key='k-bad-sha',
            )

        # Invalid store_ref / idempotency_key / actor / synthetic
        with self.assertRaisesRegex(ValueError, '^invalid_store_ref$'):
            self.importer.import_export(
                'amazon', 'US', tsv, store_ref='   ', expected_content_sha256=sha, confirmed=True, idempotency_key='k-1'
            )
        with self.assertRaisesRegex(ValueError, '^invalid_store_ref$'):
            self.importer.import_export(
                'amazon', 'US', tsv, store_ref='bad\nstore', expected_content_sha256=sha, confirmed=True, idempotency_key='k-1'
            )
        with self.assertRaisesRegex(ValueError, '^invalid_idempotency_key$'):
            self.importer.import_export(
                'amazon', 'US', tsv, store_ref='amz-us', expected_content_sha256=sha, confirmed=True, idempotency_key=''
            )
        with self.assertRaisesRegex(ValueError, '^invalid_synthetic_mode$'):
            self.importer.import_export(
                'amazon', 'US', tsv, store_ref='amz-us', expected_content_sha256=sha, confirmed=True, idempotency_key='k-1', synthetic=1  # type: ignore[arg-type]
            )

        # Empty valid lines (header only)
        header_only = 'statement_id,order_id,sku,currency,gross_sales\n'
        with self.assertRaisesRegex(ValueError, '^export_no_valid_lines$'):
            self.importer.import_export(
                'tiktok',
                'US',
                header_only,
                store_ref='tt-us',
                expected_content_sha256=_sha256(header_only),
                confirmed=True,
                idempotency_key='k-empty-lines',
            )

        # Oversized (>5 MiB)
        oversized = 'x' * (marketplace_adapters.MAX_EXPORT_BYTES + 1)
        with self.assertRaisesRegex(ValueError, '^export_payload_too_large$'):
            self.importer.import_export(
                'tiktok',
                'US',
                oversized,
                store_ref='tt-us',
                expected_content_sha256='0' * 64,
                confirmed=True,
                idempotency_key='k-oversize',
            )

        # Missing occurred_at fails closed unless explicit occurred_at_fallback is provided
        dateless_csv = (
            'statement_id,order_id,sku,currency,gross_sales\n'
            'TT-NO-DATE,TT-ORD-99,SKU-99,USD,19.99\n'
        )
        with self.assertRaisesRegex(ValueError, '^export_missing_occurred_at$'):
            self.importer.import_export(
                'tiktok',
                'US',
                dateless_csv,
                store_ref='tt-us',
                expected_content_sha256=_sha256(dateless_csv),
                confirmed=True,
                idempotency_key='k-no-date',
            )
        with self.assertRaisesRegex(ValueError, '^invalid_occurred_at_fallback$'):
            self.importer.import_export(
                'tiktok',
                'US',
                dateless_csv,
                store_ref='tt-us',
                expected_content_sha256=_sha256(dateless_csv),
                confirmed=True,
                idempotency_key='k-bad-fallback',
                occurred_at_fallback='not-a-date',
            )
        ok_fallback = self.importer.import_export(
            'tiktok',
            'US',
            dateless_csv,
            store_ref='tt-us',
            expected_content_sha256=_sha256(dateless_csv),
            confirmed=True,
            idempotency_key='k-with-fallback',
            occurred_at_fallback='2026-06-15',
        )
        self.assertEqual(ok_fallback['line_count'], 1)
        self.assertEqual(ok_fallback['totals'], {'USD': {'sale': '19.99'}})

        # Invalid UTF-8 bytes
        bad_bytes = b'\x80\x81\x82'
        with self.assertRaisesRegex(ValueError, '^export_invalid_utf8$'):
            self.importer.import_export(
                'tiktok',
                'US',
                bad_bytes,
                store_ref='tt-us',
                expected_content_sha256=_sha256(bad_bytes),
                confirmed=True,
                idempotency_key='k-bad-utf8',
            )

        # Nothing unintended persisted (only ok_fallback)
        history = self.importer.list_imports()
        self.assertEqual(history['count'], 1)
        self.assertEqual(history['imports'][0]['idempotency_key'], 'k-with-fallback')

    def test_idempotent_replay_conflict_and_duplicate_content_prevention(self):
        tsv_a = _amazon_us_tsv(order_id='111-1111111-1111111', settlement_id='AMZ-A')
        tsv_b = _amazon_us_tsv(order_id='222-2222222-2222222', settlement_id='AMZ-B')
        sha_a = _sha256(tsv_a)
        sha_b = _sha256(tsv_b)

        first = self.importer.import_export(
            'amazon',
            'US',
            tsv_a,
            store_ref='amz-us-main',
            expected_content_sha256=sha_a,
            confirmed=True,
            idempotency_key='idem-key-1',
        )
        self.assertFalse(first['reused'])
        self.assertFalse(first['already_imported'])

        with self.app.core.db() as db:
            lines_after_first = db.execute('SELECT COUNT(*) FROM settlement_lines').fetchone()[0]
        self.assertEqual(lines_after_first, 4)

        # 1. Exact idempotent replay (same key, same payload) -> reused=True, zero double-posting
        replay = self.importer.import_export(
            'amazon',
            'US',
            tsv_a,
            store_ref='amz-us-main',
            expected_content_sha256=sha_a,
            confirmed=True,
            idempotency_key='idem-key-1',
        )
        self.assertTrue(replay['reused'])
        self.assertTrue(replay['already_imported'])
        self.assertEqual(replay['dedup_reason'], 'idempotency_key')
        self.assertEqual(replay['import_id'], first['import_id'])
        self.assertEqual(replay['settlement_batch_id'], first['settlement_batch_id'])

        # 2. Same idempotency_key with different content -> idempotency_conflict
        with self.assertRaisesRegex(ValueError, '^idempotency_conflict$'):
            self.importer.import_export(
                'amazon',
                'US',
                tsv_b,
                store_ref='amz-us-main',
                expected_content_sha256=sha_b,
                confirmed=True,
                idempotency_key='idem-key-1',
            )

        # 3. Same idempotency_key with different store_ref -> idempotency_conflict
        with self.assertRaisesRegex(ValueError, '^idempotency_conflict$'):
            self.importer.import_export(
                'amazon',
                'US',
                tsv_a,
                store_ref='amz-us-other',
                expected_content_sha256=sha_a,
                confirmed=True,
                idempotency_key='idem-key-1',
            )

        # 4. Same idempotency_key with different synthetic flag -> idempotency_conflict
        with self.assertRaisesRegex(ValueError, '^idempotency_conflict$'):
            self.importer.import_export(
                'amazon',
                'US',
                tsv_a,
                store_ref='amz-us-main',
                expected_content_sha256=sha_a,
                confirmed=True,
                idempotency_key='idem-key-1',
                synthetic=True,
            )

        # 5. Duplicate content for same (platform, market, store_ref, synthetic) under a DIFFERENT key
        dup = self.importer.import_export(
            'amazon',
            'US',
            tsv_a,
            store_ref='amz-us-main',
            expected_content_sha256=sha_a,
            confirmed=True,
            idempotency_key='idem-key-different',
        )
        self.assertTrue(dup['already_imported'])
        self.assertTrue(dup['reused'])
        self.assertEqual(dup['dedup_reason'], 'content_sha256')
        self.assertEqual(dup['import_id'], first['import_id'])
        self.assertEqual(dup['settlement_batch_id'], first['settlement_batch_id'])

        with self.app.core.db() as db:
            lines_after_dup = db.execute('SELECT COUNT(*) FROM settlement_lines').fetchone()[0]
            imports_after_dup = db.execute('SELECT COUNT(*) FROM marketplace_settlement_imports').fetchone()[0]
        self.assertEqual(lines_after_dup, 4)
        self.assertEqual(imports_after_dup, 1)

        # 6. Second DISTINCT export in the same scope succeeds with NO entry_id collision
        second = self.importer.import_export(
            'amazon',
            'US',
            tsv_b,
            store_ref='amz-us-main',
            expected_content_sha256=sha_b,
            confirmed=True,
            idempotency_key='idem-key-2',
        )
        self.assertFalse(second['reused'])
        self.assertNotEqual(second['import_id'], first['import_id'])
        self.assertNotEqual(second['settlement_batch_id'], first['settlement_batch_id'])

        with self.app.core.db() as db:
            lines_after_second = db.execute('SELECT COUNT(*) FROM settlement_lines').fetchone()[0]
        self.assertEqual(lines_after_second, 8)

        # Ledger reconciliation reflects BOTH batches with exact 2x sum (never double-counted from dup)
        reconciled = self.app.settlement_reconciliation.reconcile(second['settlement_batch_id'])
        self.assertEqual(Decimal(reconciled['summary_by_currency'][0]['payout_total']), Decimal('76.00'))

        # 7. Same content imported for a DIFFERENT store_ref succeeds independently
        other_store = self.importer.import_export(
            'amazon',
            'US',
            tsv_a,
            store_ref='amz-us-store-2',
            expected_content_sha256=sha_a,
            confirmed=True,
            idempotency_key='idem-key-store-2',
        )
        self.assertFalse(other_store['reused'])
        self.assertNotEqual(other_store['import_id'], first['import_id'])

    def test_atomic_rollback_on_downstream_error_and_invalid_batch_id(self):
        csv_text = _tiktok_us_csv()
        sha = _sha256(csv_text)

        with self.app.core.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS sentinel_writes (id TEXT PRIMARY KEY)')

        calls = {'count': 0}

        def failing_importer(payload):
            calls['count'] += 1
            with self.app.core.db() as db:
                db.execute('INSERT INTO sentinel_writes VALUES (?)', (payload['import_id'],))
            raise RuntimeError('downstream_ledger_failed')

        with self.assertRaisesRegex(RuntimeError, '^downstream_ledger_failed$'):
            self.importer.import_export(
                'tiktok',
                'US',
                csv_text,
                store_ref='tt-rollback',
                expected_content_sha256=sha,
                confirmed=True,
                idempotency_key='rollback-key-1',
                importer=failing_importer,
            )

        self.assertEqual(calls['count'], 1)
        with self.app.core.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sentinel_writes').fetchone()[0], 0)
            self.assertEqual(
                db.execute('SELECT COUNT(*) FROM marketplace_settlement_imports').fetchone()[0],
                0,
            )

        # Invalid batch_id returned by custom importer also rolls back its SQL writes
        def bad_batch_id_importer(payload):
            with self.app.core.db() as db:
                db.execute('INSERT INTO sentinel_writes VALUES (?)', ('should-rollback',))
            return {'settlement_batch_id': ''}

        with self.assertRaisesRegex(ValueError, '^invalid_settlement_batch_id$'):
            self.importer.import_export(
                'tiktok',
                'US',
                csv_text,
                store_ref='tt-rollback',
                expected_content_sha256=sha,
                confirmed=True,
                idempotency_key='rollback-key-2',
                importer=bad_batch_id_importer,
            )

        with self.app.core.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sentinel_writes').fetchone()[0], 0)
            self.assertEqual(
                db.execute('SELECT COUNT(*) FROM marketplace_settlement_imports').fetchone()[0],
                0,
            )

        # Real SettlementReconciliation mid-batch conflict rolls back settlement_batches + lines + imports
        from business_workflows.store import digest as _digest

        scope = {'platform': 'tiktok', 'store_ref': 'tt-conflict', 'market': 'US'}
        scope_key = _digest([scope, False])
        parsed_tt = marketplace_adapters.parse_settlement_export('tiktok', 'US', csv_text)
        second_line_id = msi._scoped_entry_id(parsed_tt['settlement_lines'][1]['entry_id'], sha)
        conflict_entry_key = _digest(second_line_id)
        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO settlement_lines VALUES (?,?,?,?)',
                (scope_key, conflict_entry_key, 'preexisting_batch', json.dumps({'entry_id': second_line_id, 'amount': '999.99'})),
            )

        with self.assertRaisesRegex(ValueError, '^settlement_existing_entry_conflict$'):
            self.importer.import_export(
                'tiktok',
                'US',
                csv_text,
                store_ref='tt-conflict',
                expected_content_sha256=sha,
                confirmed=True,
                idempotency_key='rollback-conflict-1',
            )

        with self.app.core.db() as db:
            self.assertEqual(
                db.execute('SELECT COUNT(*) FROM settlement_batches').fetchone()[0],
                0,
            )
            self.assertEqual(
                db.execute('SELECT COUNT(*) FROM settlement_lines WHERE scope_key=?', (scope_key,)).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute('SELECT COUNT(*) FROM marketplace_settlement_imports').fetchone()[0],
                0,
            )

        # Succeeding custom importer is NOT called again on replay
        good_calls = {'count': 0}

        def good_importer(payload):
            good_calls['count'] += 1
            return {'settlement_batch_id': 'custom_batch_001'}

        ok = self.importer.import_export(
            'tiktok',
            'US',
            csv_text,
            store_ref='tt-rollback',
            expected_content_sha256=sha,
            confirmed=True,
            idempotency_key='rollback-key-3',
            importer=good_importer,
        )
        self.assertEqual(ok['settlement_batch_id'], 'custom_batch_001')
        replay = self.importer.import_export(
            'tiktok',
            'US',
            csv_text,
            store_ref='tt-rollback',
            expected_content_sha256=sha,
            confirmed=True,
            idempotency_key='rollback-key-3',
            importer=good_importer,
        )
        self.assertTrue(replay['reused'])
        self.assertEqual(good_calls['count'], 1)

    def test_settlement_reconciliation_unavailable_and_duck_typed_adapter(self):
        standalone_core = Core(Path(self.tmp.name) / 'standalone.db')
        try:
            no_target = msi.MarketplaceSettlementImporter(standalone_core, settlement_reconciliation=None)
            csv_text = _tiktok_us_csv()
            with self.assertRaisesRegex(ValueError, '^settlement_reconciliation_unavailable$'):
                no_target.import_export(
                    'tiktok',
                    'US',
                    csv_text,
                    store_ref='tt-none',
                    expected_content_sha256=_sha256(csv_text),
                    confirmed=True,
                    idempotency_key='none-1',
                )

            class DuckSettlement:
                def __init__(self):
                    self.preview_calls = 0
                    self.confirm_calls = 0

                def preview(self, filename, content, scope, synthetic, field_mapping, idempotency_key):
                    self.preview_calls += 1
                    self.last_csv = content
                    return {'id': 'duck_batch_01', 'sha256': 'a' * 64}

                def confirm(self, batch_id, expected_sha256, confirmed, idempotency_key):
                    self.confirm_calls += 1
                    return {'id': batch_id, 'status': 'confirmed'}

            duck = DuckSettlement()
            duck_imp = msi.MarketplaceSettlementImporter(standalone_core, settlement_reconciliation=duck)
            res = duck_imp.import_export(
                'tiktok',
                'US',
                csv_text,
                store_ref='tt-duck',
                expected_content_sha256=_sha256(csv_text),
                confirmed=True,
                idempotency_key='duck-1',
            )
            self.assertEqual(res['settlement_batch_id'], 'duck_batch_01')
            self.assertEqual(duck.preview_calls, 1)
            self.assertEqual(duck.confirm_calls, 1)
            self.assertIn('entry_id,order_id,line_id', duck.last_csv)
        finally:
            standalone_core.close()

    def test_history_filtering_pagination_and_zero_pii_or_raw_csv(self):
        buyer_email = 'alice.synthetic' + '@' + 'buyer.invalid'
        amz_tsv = _amazon_us_tsv(buyer_email=buyer_email)
        tt_csv = _tiktok_us_csv()
        ml_csv = _mercado_mx_csv()

        self.importer.import_export(
            'amazon', 'US', amz_tsv, store_ref='amz-us', expected_content_sha256=_sha256(amz_tsv), confirmed=True, idempotency_key='h-1'
        )
        self.importer.import_export(
            'tiktok', 'US', tt_csv, store_ref='tt-us', expected_content_sha256=_sha256(tt_csv), confirmed=True, idempotency_key='h-2'
        )
        self.importer.import_export(
            'mercado', 'MX', ml_csv, store_ref='ml-mx', expected_content_sha256=_sha256(ml_csv), confirmed=True, idempotency_key='h-3'
        )

        all_hist = self.importer.list_imports()
        self.assertEqual(all_hist['schema'], msi.HISTORY_SCHEMA)
        self.assertEqual(all_hist['count'], 3)
        self.assertFalse(all_hist['truncated'])
        self.assertTrue(all_hist['read_only'])
        self.assertFalse(all_hist['external_execution_allowed'])

        serialized = json.dumps(all_hist, ensure_ascii=False)
        self.assertNotIn(buyer_email, serialized)
        self.assertNotIn('Synthetic Buyer One', serialized)
        self.assertNotIn('+1-555-0100', serialized)
        self.assertNotIn('settlement-id', serialized)
        self.assertNotIn('gross_sales', serialized)

        # Filter by platform / market / store_ref / limit
        amz_only = self.importer.list_imports(platform='amazon')
        self.assertEqual(amz_only['count'], 1)
        self.assertEqual(amz_only['imports'][0]['platform'], 'amazon')

        us_only = self.importer.list_imports(market='US')
        self.assertEqual(us_only['count'], 2)

        paged = self.importer.list_imports(limit=2)
        self.assertEqual(paged['count'], 2)
        self.assertTrue(paged['truncated'])

        with self.assertRaisesRegex(ValueError, '^unsupported_marketplace_platform$'):
            self.importer.list_imports(platform='ebay')
        with self.assertRaisesRegex(ValueError, '^unsupported_marketplace_market$'):
            self.importer.list_imports(platform='mercado', market='US')
        with self.assertRaisesRegex(ValueError, '^invalid_limit$'):
            self.importer.list_imports(limit=0)

    def test_mcp_tool_specs_annotations_definitions_and_invoke(self):
        names = [spec['name'] for spec in msi.TOOL_SPECS]
        self.assertEqual(
            names,
            ['commerce_marketplace_export_import', 'commerce_marketplace_export_history'],
        )
        self.assertEqual(msi.READ_ONLY, frozenset({'commerce_marketplace_export_history'}))
        self.assertEqual(
            msi.MCP_ANNOTATIONS['commerce_marketplace_export_import'],
            {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False},
        )
        self.assertEqual(
            msi.MCP_ANNOTATIONS['commerce_marketplace_export_history'],
            {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
        )

        # definitions() works standalone and with service.schema / service.S
        defs_plain = msi.definitions()
        defs_service = msi.definitions(schema, S)
        self.assertEqual([d[0] for d in defs_plain], names)
        self.assertEqual([d[0] for d in defs_service], names)
        for _, desc, inp in defs_service:
            self.assertTrue(isinstance(desc, str) and desc)
            self.assertEqual(inp['type'], 'object')
            self.assertIs(inp['additionalProperties'], False)

        # invoke() write + history readback via module-level helper
        csv_text = _tiktok_us_csv()
        res = msi.invoke(
            'commerce_marketplace_export_import',
            {
                'platform': 'tiktok',
                'market': 'US',
                'content': csv_text,
                'store_ref': 'tt-mcp-store',
                'expected_content_sha256': _sha256(csv_text),
                'confirmed': True,
                'idempotency_key': 'mcp-imp-001',
            },
            importer=self.importer,
            actor='mcp-operator',
        )
        self.assertEqual(res['actor'], 'mcp-operator')
        self.assertFalse(res['reused'])

        hist = msi.invoke(
            'commerce_marketplace_export_history',
            {'platform': 'tiktok', 'market': 'US', 'limit': 10},
            importer=self.importer,
        )
        self.assertEqual(hist['count'], 1)
        self.assertEqual(hist['imports'][0]['import_id'], res['import_id'])

        with self.assertRaisesRegex(ValueError, '^invalid_arguments$'):
            self.importer.invoke('commerce_marketplace_export_history', {'bogus': 1})
        with self.assertRaisesRegex(ValueError, '^unknown_marketplace_settlement_import_tool$'):
            self.importer.invoke('commerce_marketplace_nonexistent', {})

    def test_service_and_mcp_wiring_for_marketplace_settlement_import(self):
        import mcp_disclosure
        import mcp_server
        from service import TOOLS

        tool_names = {n for n, _, _ in TOOLS}
        self.assertIn('commerce_marketplace_export_import', tool_names)
        self.assertIn('commerce_marketplace_export_history', tool_names)

        # Exact MCP annotations
        self.assertEqual(
            mcp_server._tool_annotations('commerce_marketplace_export_import'),
            {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False},
        )
        self.assertEqual(
            mcp_server._tool_annotations('commerce_marketplace_export_history'),
            {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
        )
        self.assertFalse(mcp_server._is_read_only('commerce_marketplace_export_import'))
        self.assertTrue(mcp_server._is_read_only('commerce_marketplace_export_history'))

        # Categorized in finance toolset while compact profile stays < 20 KiB
        finance_names = {n for n, _, _ in mcp_disclosure.select_tools(TOOLS, 'toolset', 'finance')}
        self.assertIn('commerce_marketplace_export_import', finance_names)
        self.assertIn('commerce_marketplace_export_history', finance_names)
        compact = mcp_disclosure.select_tools(TOOLS, 'compact')
        compact_wire = len(
            json.dumps(
                [{'name': n, 'description': d, 'inputSchema': s} for n, d, s in compact],
                ensure_ascii=False,
            ).encode('utf-8')
        )
        self.assertLess(compact_wire, 20_000)

        found = mcp_disclosure.search_tools(
            TOOLS, 'marketplace_export', read_only_check=mcp_server._is_read_only
        )
        by_name = {item['name']: item for item in found['tools']}
        self.assertIn('commerce_marketplace_export_import', by_name)
        self.assertIn('commerce_marketplace_export_history', by_name)
        self.assertFalse(by_name['commerce_marketplace_export_import']['read_only'])
        self.assertTrue(by_name['commerce_marketplace_export_history']['read_only'])

        # End-to-end Commerce.invoke: preview -> confirmed import -> reconcile -> history
        mx_csv = _mercado_mx_csv()
        preview = self.app.invoke(
            'commerce_marketplace_export_preview',
            {'platform': 'mercado', 'market': 'MX', 'content': mx_csv},
            'test',
        )
        receipt = self.app.invoke(
            'commerce_marketplace_export_import',
            {
                'platform': 'mercado',
                'market': 'MX',
                'content': mx_csv,
                'store_ref': 'ml-mx-svc',
                'expected_content_sha256': preview['content_sha256'],
                'confirmed': True,
                'idempotency_key': 'svc-ml-mx-001',
                'actor': 'svc-tester',
            },
            'test',
        )
        self.assertEqual(receipt['schema'], msi.SCHEMA)
        self.assertEqual(receipt['line_count'], 5)
        self.assertFalse(receipt['reused'])
        self.assertTrue(receipt['persisted'])

        reconciled = self.app.invoke(
            'commerce_settlement_reconcile',
            {'batch_id': receipt['settlement_batch_id']},
            'test',
        )
        self.assertEqual(reconciled['batch_id'], receipt['settlement_batch_id'])

        history = self.app.invoke(
            'commerce_marketplace_export_history',
            {'platform': 'mercado', 'market': 'MX', 'store_ref': 'ml-mx-svc', 'limit': 10},
            'test',
        )
        self.assertEqual(history['count'], 1)
        self.assertEqual(history['imports'][0]['import_id'], receipt['import_id'])


if __name__ == '__main__':
    unittest.main()
