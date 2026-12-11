"""Offline unit and real-Commerce tests for North-Star KPIs (§5.1) & M1-M3 Scorecard (§5.2)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

COMMERCE_DIR = Path(__file__).resolve().parents[1]
QA_DIR = Path(__file__).resolve().parent
for _p in (str(COMMERCE_DIR), str(QA_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import north_star_kpis as nsk
import ozon_reader
from research import canonical, digest
from service import Commerce

SYNTH_API_KEY = 'synthetic-north-star-api-key-only'
AS_OF = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
AS_OF_ISO = AS_OF.isoformat()
SHA_A = 'a' * 64
SHA_B = 'b' * 64
SHA_C = 'c' * 64

EXPECTED_KPI_IDS = [
    'net_contribution_after_settlement',
    'cash_tied_up',
    'e2e_automation_rate',
    'human_decisions_per_100_shipments',
    'duplicate_external_actions',
    'mttd_mttr',
    'fulfillment_on_time_and_returns_recovery',
    'ai_token_cost_per_order',
]


def _valid_nav_tabs() -> set[str]:
    nav_path = COMMERCE_DIR / 'workbench' / 'src' / 'navigation.ts'
    text = nav_path.read_text(encoding='utf-8')
    match = re.search(r'export const labels:\s*Record<string,\s*string>\s*=\s*\{(.*?)\};', text, re.S)
    assert match is not None, 'labels map not found in navigation.ts'
    return {
        k1 or k2
        for k1, k2 in re.findall(r"(?:'([a-z0-9-]+)'|\b([a-z][a-z0-9-]*))\s*:", match.group(1))
    }


def _sqlite_snapshot(app: Commerce) -> tuple[int, dict[str, tuple[int, str]]]:
    """Capture SQLite data_version + table row counts & deterministic content hashes."""
    with app.core.db() as db:
        data_version = db.execute('PRAGMA data_version').fetchone()[0]
        tables = [
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        state: dict[str, tuple[int, str]] = {}
        for tbl in tables:
            rows = db.execute(f'SELECT * FROM "{tbl}"').fetchall()
            encoded = json.dumps(
                [[repr(col) for col in r] for r in rows],
                sort_keys=True,
                ensure_ascii=True,
            ).encode('utf-8')
            state[tbl] = (len(rows), hashlib.sha256(encoded).hexdigest())
    return data_version, state


def _full_go_bundle() -> dict:
    """Build deterministic reader payloads achieving GO across M1, M2, and M3."""
    order_ids = {f'ORD-{i:03d}' for i in range(120)}
    orders = {
        'unique_orders': set(order_ids),
        'unique_shipments': set(order_ids),
        'gmv_by_currency': {'CNY': Decimal('24000.00')},
        'live_orders_records': [
            {
                'posting_number': f'ORD-{i:03d}',
                'status': 'delivered',
                'created_at': (AS_OF - timedelta(days=5)).isoformat(),
                'ship_by': (AS_OF - timedelta(days=3)).isoformat(),
                'dispatched_at': (AS_OF - timedelta(days=4)).isoformat(),
            }
            for i in range(100)
        ],
        'live_orders_observed_at': AS_OF - timedelta(hours=1),
        'live_orders_integrity_error': None,
        'fulfillment_rows': [],
        'tables_read': ['order_import_batches', 'order_import_lines', 'live_snapshots'],
    }
    settlement = {
        'reconciled_batches': [{'batch_id': 'sb-1', 'basis_sha256': SHA_A, 'summary_by_currency': []}],
        'hold_batches': [],
        'contribution_by_ccy': {'CNY': Decimal('4200.00')},
        'platform_net_by_ccy': {'CNY': Decimal('18000.00')},
        'payout_by_ccy': {'CNY': Decimal('18000.00')},
        'unreconciled_receivable_by_ccy': {},
        'sales_by_ccy': {'CNY': Decimal('24000.00')},
        'returns_refunds_by_ccy': {'CNY': Decimal('240.00')},
        'has_settlement_rows': True,
        'accrual_snapshot_verified': True,
        'accrual_count': 120,
        'accrual_integrity_error': None,
    }
    budget = {
        'configured': True,
        'halted': False,
        'record_count': 4,
        'held_cny': Decimal('500.00'),
        'gross_paid_cny': Decimal('3000.00'),
        'refunded_cny': Decimal('200.00'),
        'net_paid_cny': Decimal('2800.00'),
        'exposure_cny': Decimal('3500.00'),
        'cap_cny': Decimal('10000.00'),
        'over_cap_cny': Decimal('0.00'),
        'over_reservation_cny': Decimal('0.00'),
        'active_advertising_spend_cny': Decimal('400.00'),
    }
    auto = {
        'automated_completed': 90,
        'human_touched_or_failed': 10,
        'total_execution_units': 100,
        'order_linked_units': 80,
        'human_decisions': 6,  # 6 / 120 * 100 = 5.00 per 100 shipments (<= 10 M3, <= 30 M2)
        'decisions_by_source': {'feishu_longconn_events': 6},
        'tables_read': ['tasks', 'task_runs'],
    }
    writes = {
        'available': True,
        'duplicate_external_actions': 0,
        'open_unknown_writes': 0,
        'unknown_auto_replayed_count': 0,
        'total_write_attempts': 12,
        'has_verified_listing_submission': True,
        'active_submission_missing_type_id': False,
        'by_source': {
            'live_http_write_duplicates': 0,
            'listing_submission_duplicates': 0,
            'price_guard_duplicates': 0,
            'outbox_duplicates': 0,
            'listing_open_unknowns': 0,
            'price_guard_open_unknowns': 0,
        },
        'tables_read': ['live_http', 'org_artifacts', 'ozon_price_guards'],
    }
    ops = {
        'mttd_samples': [Decimal('5'), Decimal('10'), Decimal('15'), Decimal('20')],
        'mttr_samples': [Decimal('12'), Decimal('24'), Decimal('30'), Decimal('45')],
        'active_alerts': 0,
        'resolved_alerts': 4,
        'clock_skew_excluded': 0,
        'tables_read': ['ops_events', 'ops_alerts'],
    }
    ai = {
        'receipt_input_tokens': 240000,
        'receipt_output_tokens': 60000,
        'receipt_count': 3,
        'unknown_cost_receipts': 0,
        'known_cost_by_ccy': {'CNY': Decimal('180.00')},  # 180 / 24000 = 0.0075 (<= 2% GMV)
        'runtime_tokens_total': 300000,
        'runs_with_usage': 50,
        'runs_without_usage': 0,
        'tables_read': ['usage_receipt_batches', 'usage_receipt_lines'],
    }
    gov = {
        'acceptance': {
            'm1_total': 24,
            'm1_accepted': 24,
            'm1_m2_total': 32,
            'm1_m2_accepted': 32,
            'o01_accepted': True,
            'o04_accepted': True,
        },
        'mcp_compact_bytes': 6600,
        'restore_drill': {'status': 'passed', 'age_days': 1.0, 'code': None},
        'snapshot_health': {'jobs_7d': 14, 'self_lock_errors_7d': 0},
        'remote_auth': {'public_exposed_without_auth': False, 'team_members': 3, 'active_grants': 2},
        'public_mirror': {'clean': True, 'findings_count': 0},
    }
    return {
        'orders': orders,
        'settlement': settlement,
        'budget': budget,
        'auto': auto,
        'writes': writes,
        'ops': ops,
        'ai': ai,
        'gov': gov,
    }


def _to_readers(bundle: dict) -> dict:
    return {
        'collect_orders_and_shipments': lambda: bundle['orders'],
        'collect_settlement_state': lambda: bundle['settlement'],
        'collect_budget_state': lambda: bundle['budget'],
        'collect_automation_and_decisions': lambda: bundle['auto'],
        'collect_external_write_integrity': lambda: bundle['writes'],
        'collect_ops_mttd_mttr': lambda: bundle['ops'],
        'collect_ai_usage': lambda: bundle['ai'],
        'get_acceptance_summary': lambda: bundle['gov']['acceptance'],
        'get_mcp_payload_bytes': lambda: bundle['gov']['mcp_compact_bytes'],
        'get_restore_drill': lambda: bundle['gov']['restore_drill'],
        'get_snapshot_health': lambda: bundle['gov']['snapshot_health'],
        'get_remote_auth_status': lambda: bundle['gov']['remote_auth'],
        'get_public_mirror_status': lambda: bundle['gov']['public_mirror'],
    }


class NorthStarKpisUnitTests(unittest.TestCase):
    def setUp(self):
        self.valid_tabs = _valid_nav_tabs()

    def test_empty_commerce_fails_closed_unmeasured_with_zero_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Commerce(Path(tmp))
            try:
                ver_before, snap_before = _sqlite_snapshot(app)
                result = nsk.evaluate_north_star_scorecard(app, as_of=AS_OF_ISO)
                ver_after, snap_after = _sqlite_snapshot(app)
                self.assertEqual(ver_before, ver_after)
                self.assertEqual(snap_before, snap_after)
            finally:
                app.autonomy.stop()

        self.assertEqual(result['schema'], 'commerce-north-star-scorecard-v1')
        self.assertEqual(result['mode'], 'live')
        self.assertTrue(result['read_only'])
        self.assertFalse(result['currency_conversion'])
        self.assertFalse(result['external_execution_allowed'])
        self.assertFalse(result['auto_executed'])
        self.assertEqual([k['id'] for k in result['kpis']], EXPECTED_KPI_IDS)
        self.assertEqual([k['order'] for k in result['kpis']], [1, 2, 3, 4, 5, 6, 7, 8])

        by_id = {k['id']: k for k in result['kpis']}
        for kid in EXPECTED_KPI_IDS:
            self.assertIn(by_id[kid]['nav_tab'], self.valid_tabs)
            if kid == 'duplicate_external_actions':
                self.assertEqual(by_id[kid]['status'], 'measured')
                self.assertEqual(by_id[kid]['value'], '0')
                self.assertTrue(by_id[kid]['red_line'])
                self.assertTrue(by_id[kid]['breakdown']['zero_writes_observed'])
            else:
                self.assertEqual(by_id[kid]['status'], 'unmeasured', kid)
                self.assertIsNone(by_id[kid]['value'], kid)
                self.assertTrue(by_id[kid]['unmeasured_reason'], kid)

        self.assertEqual(result['summary']['kpis_total'], 8)
        self.assertEqual(result['summary']['kpis_measured'], 1)
        self.assertEqual(result['summary']['kpis_unmeasured'], 7)
        self.assertEqual(result['summary']['kpis_breached'], 0)
        self.assertIsNone(result['summary']['highest_go_stage'])
        self.assertFalse(result['summary']['hard_red_line_breached'])

    def test_exact_decimal_percentiles_multicurrency_and_partial_ai_cost_honesty(self):
        self.assertEqual(nsk._percentile([Decimal('12')], 50), Decimal('12.00'))
        self.assertEqual(nsk._percentile([Decimal('12')], 95), Decimal('12.00'))
        self.assertEqual(nsk._percentile([Decimal('10'), Decimal('20')], 50), Decimal('15.00'))
        self.assertEqual(nsk._percentile([Decimal('10'), Decimal('20')], 95), Decimal('19.50'))
        seq = [Decimal(i) for i in range(1, 21)]
        self.assertEqual(nsk._percentile(seq, 50), Decimal('10.50'))
        self.assertEqual(nsk._percentile(seq, 95), Decimal('19.05'))

        # Multi-currency settlement never silently converts/sums across currencies
        bundle = _full_go_bundle()
        bundle['settlement']['contribution_by_ccy'] = {'CNY': Decimal('1000.50'), 'RUB': Decimal('50000.25')}
        bundle['settlement']['unreconciled_receivable_by_ccy'] = {'RUB': Decimal('12000.00')}
        res_mc = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(bundle))
        k1 = res_mc['kpis'][0]
        k2 = res_mc['kpis'][1]
        self.assertEqual(k1['status'], 'measured')
        self.assertIsNone(k1['value'])
        self.assertEqual(k1['unit'], 'MULTI_CURRENCY')
        self.assertEqual(k1['breakdown']['by_currency'], {'CNY': '1000.50', 'RUB': '50000.25'})
        self.assertEqual(k2['status'], 'measured')
        self.assertIsNone(k2['value'])
        self.assertEqual(k2['unit'], 'MULTI_CURRENCY')
        self.assertEqual(k2['breakdown']['by_currency'], {'CNY': '3300.00', 'RUB': '12000.00'})

        # Partial AI cost receipts cannot certify M2 <= 2% GMV, yet STILL fail if partial cost > 2%
        bundle_partial = _full_go_bundle()
        bundle_partial['ai']['unknown_cost_receipts'] = 2
        res_p = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(bundle_partial))
        m2_checks = {c['id']: c for c in res_p['gates'][1]['checks']}
        self.assertEqual(m2_checks['m2_ai_cost_le_2pct_gmv']['status'], 'UNMEASURED')

        bundle_partial['ai']['known_cost_by_ccy'] = {'CNY': Decimal('900.00')}  # 900/24000 = 3.75% > 2%
        res_p_fail = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(bundle_partial))
        m2_checks_fail = {c['id']: c for c in res_p_fail['gates'][1]['checks']}
        self.assertEqual(m2_checks_fail['m2_ai_cost_le_2pct_gmv']['status'], 'FAIL')

        # Token-only AI usage reports tokens_per_order without fabricating monetary cost
        bundle_tok = _full_go_bundle()
        bundle_tok['ai']['known_cost_by_ccy'] = {}
        res_tok = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(bundle_tok))
        k8 = res_tok['kpis'][7]
        self.assertEqual(k8['status'], 'measured')
        self.assertEqual(k8['unit'], 'tokens_per_order')
        self.assertEqual(k8['value'], '2500.00')
        self.assertFalse(k8['breakdown']['cost_measured'])
        self.assertFalse(k8['breakdown']['cost_inferred_from_tokens'])

    def test_m1_m2_m3_full_go_and_all_one_vote_veto_rules(self):
        # Full GO across M1, M2, M3
        bundle = _full_go_bundle()
        res_go = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(bundle))
        self.assertEqual([g['status'] for g in res_go['gates']], ['GO', 'GO', 'GO'])
        self.assertEqual(res_go['summary']['highest_go_stage'], 'M3')
        self.assertFalse(res_go['summary']['hard_red_line_breached'])
        self.assertEqual(res_go['summary']['kpis_measured'], 8)
        self.assertEqual(res_go['summary']['kpis_breached'], 0)

        # Veto 1: Duplicate external action > 0 vetoes ALL 3 stages (M1/M2/M3) and breaches hard red line
        b_dup = _full_go_bundle()
        b_dup['writes']['duplicate_external_actions'] = 1
        r_dup = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(b_dup))
        self.assertEqual(r_dup['kpis'][4]['status'], 'breached')
        self.assertTrue(r_dup['summary']['hard_red_line_breached'])
        self.assertIsNone(r_dup['summary']['highest_go_stage'])
        for gate in r_dup['gates']:
            self.assertEqual(gate['status'], 'NO_GO')
            self.assertTrue(gate['veto_triggered'])

        # Veto 2: Open unknown write vetoes M1
        b_unk = _full_go_bundle()
        b_unk['writes']['open_unknown_writes'] = 1
        r_unk = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(b_unk))
        self.assertEqual(r_unk['gates'][0]['status'], 'NO_GO')
        self.assertTrue(r_unk['gates'][0]['veto_triggered'])
        self.assertIn('m1_no_open_unknown_writes', r_unk['gates'][0]['veto_reasons'])
        self.assertIsNone(r_unk['summary']['highest_go_stage'])

        # Veto 3: Missing type_id vetoes M1
        b_tid = _full_go_bundle()
        b_tid['writes']['active_submission_missing_type_id'] = True
        r_tid = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(b_tid))
        self.assertEqual(r_tid['gates'][0]['status'], 'NO_GO')
        self.assertIn('m1_type_id_lock_intact', r_tid['gates'][0]['veto_reasons'])

        # Veto 4: Public mirror private files vetoes M1
        b_priv = _full_go_bundle()
        b_priv['gov']['public_mirror'] = {'clean': False, 'findings_count': 2}
        r_priv = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(b_priv))
        self.assertEqual(r_priv['gates'][0]['status'], 'NO_GO')
        self.assertIn('m1_public_mirror_privacy_clean', r_priv['gates'][0]['veto_reasons'])

        # Veto 5: Unknown replayed without resolution vetoes M2 (M1 still GO -> highest_go_stage == 'M1')
        b_rep = _full_go_bundle()
        b_rep['writes']['unknown_auto_replayed_count'] = 1
        r_rep = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(b_rep))
        self.assertEqual(r_rep['gates'][0]['status'], 'GO')
        self.assertEqual(r_rep['gates'][1]['status'], 'NO_GO')
        self.assertTrue(r_rep['gates'][1]['veto_triggered'])
        self.assertIn('m2_no_unknown_auto_replay', r_rep['gates'][1]['veto_reasons'])
        self.assertEqual(r_rep['summary']['highest_go_stage'], 'M1')

        # Veto 6: Negative net contribution while advertising spend active triggers M2 one-vote veto
        b_neg_ad = _full_go_bundle()
        b_neg_ad['settlement']['contribution_by_ccy'] = {'CNY': Decimal('-150.00')}
        b_neg_ad['budget']['active_advertising_spend_cny'] = Decimal('300.00')
        r_neg_ad = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(b_neg_ad))
        self.assertEqual(r_neg_ad['gates'][1]['status'], 'NO_GO')
        self.assertTrue(r_neg_ad['gates'][1]['veto_triggered'])
        self.assertIn('m2_net_contribution_positive_30d', r_neg_ad['gates'][1]['veto_reasons'])

        # Negative net contribution WITHOUT active ad spend fails M2 cleanly without triggering veto
        b_neg_noad = _full_go_bundle()
        b_neg_noad['settlement']['contribution_by_ccy'] = {'CNY': Decimal('-150.00')}
        b_neg_noad['budget']['active_advertising_spend_cny'] = Decimal('0.00')
        r_neg_noad = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(b_neg_noad))
        self.assertEqual(r_neg_noad['gates'][1]['status'], 'NO_GO')
        self.assertFalse(r_neg_noad['gates'][1]['veto_triggered'])

        # Veto 7: Exposed without verified O04 auth vetoes M3 (M1 & M2 still GO -> highest_go_stage == 'M2')
        b_auth = _full_go_bundle()
        b_auth['gov']['acceptance']['o04_accepted'] = False
        b_auth['gov']['remote_auth']['public_exposed_without_auth'] = True
        r_auth = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(b_auth))
        self.assertEqual(r_auth['gates'][2]['status'], 'NO_GO')
        self.assertTrue(r_auth['gates'][2]['veto_triggered'])
        self.assertIn('m3_remote_auth_verified', r_auth['gates'][2]['veto_reasons'])
        self.assertEqual(r_auth['summary']['highest_go_stage'], 'M2')

        # Veto 8: Failed off-host restore drill vetoes M3
        b_res = _full_go_bundle()
        b_res['gov']['restore_drill'] = {'status': 'failed', 'age_days': 0.5, 'code': 'integrity_failed'}
        r_res = nsk.evaluate_north_star_scorecard(as_of=AS_OF_ISO, readers=_to_readers(b_res))
        self.assertEqual(r_res['gates'][2]['status'], 'NO_GO')
        self.assertTrue(r_res['gates'][2]['veto_triggered'])
        self.assertIn('m3_offhost_restore_drill_verified', r_res['gates'][2]['veto_reasons'])

    def test_mcp_tool_specs_definitions_annotations_and_input_validation(self):
        self.assertEqual(nsk.READ_ONLY, frozenset({'commerce_north_star_scorecard_get'}))
        self.assertEqual(len(nsk.TOOL_SPECS), 1)
        spec = nsk.TOOL_SPECS[0]
        self.assertEqual(spec['name'], 'commerce_north_star_scorecard_get')
        self.assertEqual(
            nsk.MCP_ANNOTATIONS['commerce_north_star_scorecard_get'],
            {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
        )
        self.assertFalse(spec['inputSchema']['additionalProperties'])

        defs_raw = nsk.definitions()
        self.assertEqual(len(defs_raw), 1)
        self.assertEqual(defs_raw[0][0], 'commerce_north_star_scorecard_get')
        defs_wrapped = nsk.definitions(
            schema=lambda props, req: {'type': 'object', 'properties': props, 'required': req, 'additionalProperties': False}
        )
        self.assertEqual(defs_wrapped[0][0], 'commerce_north_star_scorecard_get')

        with tempfile.TemporaryDirectory() as tmp:
            app = Commerce(Path(tmp))
            try:
                adapter = nsk.NorthStarScorecard(app)
                via_adapter = adapter.invoke('commerce_north_star_scorecard_get', {'window_days': 7, 'as_of': AS_OF_ISO})
                self.assertEqual(via_adapter['window']['days'], 7)
                self.assertEqual(adapter.get(window_days=7, as_of=AS_OF_ISO), via_adapter)

                with self.assertRaisesRegex(ValueError, 'unknown_north_star_tool'):
                    nsk.invoke(app, 'commerce_unknown_tool', {})
                with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
                    nsk.invoke(app, 'commerce_north_star_scorecard_get', {'extra': 1})
                with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
                    nsk.invoke(app, 'commerce_north_star_scorecard_get', ['bad'])  # type: ignore[arg-type]
                for bad_days in (0, 366, -1, True, '30'):
                    with self.subTest(bad_days=bad_days), self.assertRaisesRegex(ValueError, 'north_star_invalid_window_days'):
                        nsk.invoke(app, 'commerce_north_star_scorecard_get', {'window_days': bad_days})
                with self.assertRaisesRegex(ValueError, 'north_star_invalid_mode'):
                    nsk.invoke(app, 'commerce_north_star_scorecard_get', {'mode': 'demo'})
                with self.assertRaisesRegex(ValueError, 'north_star_invalid_as_of'):
                    nsk.invoke(app, 'commerce_north_star_scorecard_get', {'as_of': '2026-12-10T12:00:00'})  # naive TZ
                with self.assertRaisesRegex(ValueError, 'north_star_invalid_platform'):
                    nsk.invoke(app, 'commerce_north_star_scorecard_get', {'platform': 'ozon\nru'})
            finally:
                app.autonomy.stop()


class NorthStarKpisRealCommerceIntegrationTests(unittest.TestCase):
    """End-to-end tests querying all 8 KPIs from REAL Commerce(temp_dir) SQLite tables."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Commerce(Path(self.tmp.name))
        self.app.live.configure({
            'ozon_client_id': '123456',
            'ozon_api_key': SYNTH_API_KEY,
            'fulfillment_modes': ['OGL'],
        })
        self.cfg = self.app.live.config()
        self.conn_id = self.cfg['connection_id']

    def tearDown(self):
        self.app.autonomy.stop()
        self.tmp.cleanup()

    def _seed_all_eight_kpis_in_real_tables(self) -> None:
        # 1. Live orders snapshot + reconciled live settlement (KPI 1, KPI 2, KPI 4/7/8 denominator)
        raw_orders = [
            {
                'posting_number': 'SYN-POST-101',
                'status': 'delivered',
                'in_process_at': '2026-12-02T08:00:00+00:00',
                'shipment_date': '2026-12-06T08:00:00+00:00',
                'products': [{'sku': 555, 'offer_id': 'SKU-M1', 'quantity': 2, 'name': 'Organizer'}],
                'financial_data': {'products': [{'product_id': 555, 'price': 100, 'currency_code': 'CNY', 'payout': 160, 'commission_amount': -20}]},
                'delivery_method': {'warehouse_id': 1},
            },
            {
                'posting_number': 'SYN-POST-102',
                'status': 'awaiting_packaging',
                'in_process_at': '2026-12-01T08:00:00+00:00',
                'shipment_date': '2026-12-03T08:00:00+00:00',  # Overdue vs AS_OF 2026-12-10
                'products': [{'sku': 555, 'offer_id': 'SKU-M1', 'quantity': 1, 'name': 'Organizer'}],
                'financial_data': {'products': [{'product_id': 555, 'price': 100, 'currency_code': 'CNY', 'payout': 80, 'commission_amount': -10}]},
                'delivery_method': {'warehouse_id': 1},
            },
        ]
        projected = [ozon_reader.order_projection(r, 'OGL') for r in raw_orders]
        orders_doc = {
            'kind': 'orders',
            'records': projected,
            'evidence': [{'endpoint': ozon_reader.ENDPOINTS['OGL'], 'response_sha256': SHA_A, 'received_at': '2026-12-05T10:00:00+00:00', 'page': 0, 'count': 2}],
            'observed_at': '2026-12-05T10:00:00+00:00',
            'complete': True,
            'privacy': 'projected_fields_only_no_buyer_identity',
            'coverage_days': 30,
        }
        self.app.live._publish(self.conn_id, 'orders', orders_doc, self.cfg, False)

        # Confirm live settlement batch with reconciled positive contribution for SYN-POST-101 & SYN-POST-102
        live_csv = (
            'entry_id,order_id,line_id,category,occurred_at,amount,currency,document_ref,description,settlement_ref\n'
            'E1,SYN-POST-101,SKU-M1,sale,2026-12-02,200.00,CNY,DOC-1,Sale,SET-1\n'
            'E2,SYN-POST-101,SKU-M1,commission,2026-12-02,-20.00,CNY,DOC-1,Comm,SET-1\n'
            'E3,SYN-POST-101,SKU-M1,fulfillment,2026-12-02,-20.00,CNY,DOC-1,Ship,SET-1\n'
            'E4,SYN-POST-101,SKU-M1,purchase,2026-12-02,-60.00,CNY,PO-1,Buy,\n'
            'E5,SYN-POST-101,SKU-M1,inbound_shipping,2026-12-02,-10.00,CNY,IN-1,In,\n'
            'E6,SYN-POST-101,SKU-M1,advertising,2026-12-02,-5.00,CNY,AD-1,Ad,\n'
            'E7,SYN-POST-101,SKU-M1,payout,2026-12-06,160.00,CNY,PAY-1,Bank,SET-1\n'
            'E8,SYN-POST-102,SKU-M1,sale,2026-12-01,100.00,CNY,DOC-2,Sale,SET-2\n'
            'E9,SYN-POST-102,SKU-M1,commission,2026-12-01,-10.00,CNY,DOC-2,Comm,SET-2\n'
            'E10,SYN-POST-102,SKU-M1,fulfillment,2026-12-01,-10.00,CNY,DOC-2,Ship,SET-2\n'
            'E11,SYN-POST-102,SKU-M1,purchase,2026-12-01,-30.00,CNY,PO-2,Buy,\n'
            'E12,SYN-POST-102,SKU-M1,inbound_shipping,2026-12-01,-5.00,CNY,IN-2,In,\n'
            'E13,SYN-POST-102,SKU-M1,advertising,2026-12-01,-5.00,CNY,AD-2,Ad,\n'
            'E14,SYN-POST-102,SKU-M1,payout,2026-12-06,80.00,CNY,PAY-2,Bank,SET-2\n'
        )
        mapping = {k: k for k in ('entry_id', 'order_id', 'line_id', 'category', 'occurred_at', 'amount', 'currency', 'document_ref', 'description', 'settlement_ref')}
        prev = self.app.invoke('commerce_settlement_preview', {
            'scope': {'platform': 'ozon', 'store_ref': 'ozon-live', 'market': 'RU'},
            'synthetic': False,
            'content': live_csv,
            'filename': 'live-dec.csv',
            'field_mapping': mapping,
            'idempotency_key': 'ns-set-p',
        }, 'test')
        self.app.invoke('commerce_settlement_confirm', {
            'batch_id': prev['id'],
            'expected_sha256': prev['sha256'],
            'confirmed': True,
            'idempotency_key': 'ns-set-c',
        }, 'test')

        # Also seed a synthetic settlement batch with huge negative loss to verify live isolation!
        syn_ord = self.app.invoke('commerce_order_import_preview', {
            'filename': 'syn-ord.csv',
            'content': 'order_id,line_id,sku,order_date,quantity,unit_price,currency\nSYN-99,1,S1,2026-12-03,1,10.00,CNY\n',
            'scope': {'platform': 'ozon', 'store_ref': 'ozon-live', 'market': 'RU'},
            'synthetic': True,
            'field_mapping': {k: k for k in ('order_id', 'line_id', 'sku', 'order_date', 'quantity', 'unit_price', 'currency')},
            'idempotency_key': 'syn-o-p',
        }, 'test')
        self.app.invoke('commerce_order_import_confirm', {
            'batch_id': syn_ord['id'], 'expected_sha256': syn_ord['sha256'], 'confirmed': True, 'idempotency_key': 'syn-o-c',
        }, 'test')
        syn_csv = (
            'entry_id,order_id,line_id,category,occurred_at,amount,currency,document_ref,description\n'
            'S1,SYN-99,1,sale,2026-12-03,10.00,CNY,D1,Sale\n'
            'S2,SYN-99,1,commission,2026-12-03,-2.00,CNY,D1,Comm\n'
            'S3,SYN-99,1,fulfillment,2026-12-03,-2.00,CNY,D1,Ship\n'
            'S4,SYN-99,1,purchase,2026-12-03,-900.00,CNY,P1,Huge synthetic loss\n'
            'S5,SYN-99,1,inbound_shipping,2026-12-03,-1.00,CNY,I1,In\n'
            'S6,SYN-99,1,advertising,2026-12-03,0.00,CNY,A1,Ad\n'
            'S7,SYN-99,1,payout,2026-12-05,6.00,CNY,PAY1,Bank\n'
        )
        syn_prev = self.app.invoke('commerce_settlement_preview', {
            'scope': {'platform': 'ozon', 'store_ref': 'ozon-live', 'market': 'RU'},
            'synthetic': True,
            'content': syn_csv,
            'filename': 'syn-dec.csv',
            'field_mapping': {k: k for k in ('entry_id', 'order_id', 'line_id', 'category', 'occurred_at', 'amount', 'currency', 'document_ref', 'description')},
            'idempotency_key': 'syn-s-p',
        }, 'test')
        self.app.invoke('commerce_settlement_confirm', {
            'batch_id': syn_prev['id'], 'expected_sha256': syn_prev['sha256'], 'confirmed': True, 'idempotency_key': 'syn-s-c',
        }, 'test')

        # 2. Operating budget policy + records (KPI 2: 250.00 held + 400.00 net paid = 650.00 CNY)
        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO operating_budget_policies VALUES (?,?)',
                ('live', canonical({'mode': 'live', 'configured': True, 'revision': 1, 'cap_minor': 500000, 'halted': False, 'currency': 'CNY'})),
            )
            db.execute(
                'INSERT INTO operating_budget_records VALUES (?,?,?,?,?)',
                ('rec-1', 'live', 't-1', 'a-1', canonical({'id': 'rec-1', 'status': 'RESERVED', 'kind': 'purchase', 'reserved_minor': 25000, 'paid_minor': 0, 'refunded_minor': 0})),
            )
            db.execute(
                'INSERT INTO operating_budget_records VALUES (?,?,?,?,?)',
                ('rec-2', 'live', 't-2', 'a-2', canonical({'id': 'rec-2', 'status': 'PAID', 'kind': 'advertising', 'reserved_minor': 50000, 'paid_minor': 45000, 'refunded_minor': 5000})),
            )

        # 3. Tasks + task_runs + human decisions (KPI 3 & KPI 4)
        ts_in_win = (AS_OF - timedelta(days=2)).timestamp()
        with self.app.core.db() as db:
            for idx in range(4):
                tid = f'task-auto-{idx}'
                db.execute(
                    'INSERT INTO tasks VALUES (?,?,?,?)',
                    (tid, f'idem-{tid}', canonical({'kind': 'analysis', 'input': {'demo': False, 'order_id': f'SYN-POST-10{idx}'}}), 'completed'),
                )
                db.execute(
                    'INSERT INTO task_runs VALUES (?,?,?,?,?,?,?,?,?,?)',
                    (tid, 'run', ts_in_win, ts_in_win, ts_in_win + 5, 'worker', ts_in_win + 60, '{}', None, 1),
                )
            # 1 human-touched task via mobile_decisions
            db.execute(
                'INSERT INTO tasks VALUES (?,?,?,?)',
                ('task-human-1', 'idem-th1', canonical({'kind': 'analysis', 'input': {'demo': False}}), 'completed'),
            )
            db.execute(
                'INSERT INTO task_runs VALUES (?,?,?,?,?,?,?,?,?,?)',
                ('task-human-1', 'run', ts_in_win, ts_in_win, ts_in_win + 5, 'worker', ts_in_win + 60, '{}', None, 1),
            )
            db.execute(
                'INSERT INTO mobile_decisions VALUES (?,?,?,?,?,?,?,?,?,?)',
                ('md-1', 'task-human-1', 'approve', SHA_A, SHA_B, ts_in_win + 3600, 'approved', 'ok', None, ts_in_win + 10),
            )
            # 1 Feishu decision in live mode
            db.execute(
                'INSERT INTO feishu_longconn_events VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                ('fe-1', 'card.action', 'approve', 'ou_syn', SHA_A, SHA_B, 'applied', 'approved', '{}', (AS_OF - timedelta(days=1)).isoformat(), (AS_OF - timedelta(days=1)).isoformat()),
            )
            # 1 synthetic loop_mobile_decision that MUST NOT leak into live mode!
            db.execute(
                'INSERT INTO operating_loop_grants VALUES (?,?)',
                ('g-syn', canonical({'demo': True, 'synthetic': True})),
            )
            db.execute(
                'INSERT INTO operating_loop_work VALUES (?,?,?,?,?,?,?)',
                ('w-syn', 'g-syn', 'S1', SHA_A, 'completed', ts_in_win, '{}'),
            )
            db.execute(
                'INSERT INTO loop_mobile_decisions VALUES (?,?,?,?,?,?,?,?,?,?)',
                ('lmd-syn', 'w-syn', 'p1', SHA_A, SHA_B, SHA_C, ts_in_win + 3600, 'approved', 'demo', ts_in_win + 5),
            )

        # 4. Real ops_alerts + ops_events + ops_handling_audit (KPI 6: MTTD=10m/20m, MTTR=30m/60m)
        t_obs_1 = (AS_OF - timedelta(hours=5)).isoformat()
        t_crt_1 = (AS_OF - timedelta(hours=5) + timedelta(minutes=10)).isoformat()
        t_res_1 = (AS_OF - timedelta(hours=5) + timedelta(minutes=40)).isoformat()
        t_obs_2 = (AS_OF - timedelta(hours=3)).isoformat()
        t_crt_2 = (AS_OF - timedelta(hours=3) + timedelta(minutes=20)).isoformat()
        t_res_2 = (AS_OF - timedelta(hours=3) + timedelta(minutes=80)).isoformat()
        with self.app.core.db() as db:
            for aid, eid, obs, crt, res in (
                ('alert-1', 'ev-1', t_obs_1, t_crt_1, t_res_1),
                ('alert-2', 'ev-2', t_obs_2, t_crt_2, t_res_2),
            ):
                db.execute(
                    'INSERT INTO ops_events VALUES (?,?,?,?,?,?,?)',
                    ('manual_import', eid, '{}', SHA_A, 'ent-1', obs, crt),
                )
                db.execute(
                    'INSERT INTO ops_alerts VALUES (?,?,?,?,?,?,?,?)',
                    (aid, 'manual_import', 'ent-1', 'dispatch_deadline', 'resolved', canonical({'observed_at': obs, 'source_event_id': eid}), crt, res),
                )
                db.execute(
                    'INSERT INTO ops_handling_audit(scope,alert_id,action,at,evidence_hash,detail) VALUES (?,?,?,?,?,?)',
                    ('manual_import', aid, 'resolve', res, SHA_A, '{}'),
                )

        # 5. Real fulfillment_shipments row via FulfillmentLedger.save (KPI 7: +1 on-time + 1 RESOLVED claim)
        self.app.invoke('commerce_fulfillment_save', {
            'idempotency_key': 'ful-save-1',
            'confirmed': True,
            'data': {
                'platform': 'ozon',
                'store_id': 'ozon-live',
                'market': 'RU',
                'warehouse': 'WH-1',
                'sku': 'SKU-M1',
                'shipment_ref': 'SHIP-REAL-1',
                'carrier_ref': 'CARRIER-A',
                'tracking_ref': 'TRK-001',
                'expected_quantity': 10,
                'shipped_date': '2026-12-02',
                'as_of': '2026-12-08',
                'events': [{'event_type': 'RECEIVED', 'quantity': 9, 'event_date': '2026-12-06', 'source': 'syn:wh'}],
                'claims': [{'claim_ref': 'CLM-1', 'claimed_quantity': 1, 'state': 'RESOLVED'}],
                'milestones': [
                    {'type': 'dispatched', 'event_date': '2026-12-02', 'source_ref': 'syn:disp'},
                    {'type': 'delivered', 'event_date': '2026-12-06', 'source_ref': 'syn:deliv'},
                ],
                'source_ref': 'syn:fulfillment',
                'synthetic': False,
            },
        }, 'test')

        # 6. Real usage_receipts CSV import (KPI 8: 6.00 CNY across 2 orders = 3.0000 CNY/order, 6/300 = 0.0200 GMV)
        usage_csv = (
            'receipt_id,provider,model,period_start,period_end,observed_at,input_tokens,output_tokens,amount,currency,source_ref,description\n'
            'U1,cloud,sonnet,2026-12-01,2026-12-09,2026-12-09,10000,2000,6.00,CNY,syn:bill,Dec usage\n'
        )
        u_prev = self.app.invoke('commerce_usage_preview', {
            'filename': 'usage.csv',
            'content': usage_csv,
            'synthetic': False,
            'field_mapping': {k: k for k in ('receipt_id', 'provider', 'model', 'period_start', 'period_end', 'observed_at', 'input_tokens', 'output_tokens', 'amount', 'currency', 'source_ref', 'description')},
            'idempotency_key': 'u-p-1',
        }, 'test')
        self.app.invoke('commerce_usage_confirm', {
            'batch_id': u_prev['id'], 'expected_sha256': u_prev['sha256'], 'confirmed': True, 'idempotency_key': 'u-c-1',
        }, 'test')

    def test_real_commerce_all_eight_kpis_zero_writes_and_duplicate_unknown_detection(self):
        self._seed_all_eight_kpis_in_real_tables()

        # ZERO DB WRITES PROOF
        ver_before, snap_before = _sqlite_snapshot(self.app)
        score = nsk.evaluate_north_star_scorecard(self.app, window_days=30, as_of=AS_OF_ISO, mode='live')
        score_repeat = nsk.NorthStarScorecard(self.app).invoke(
            'commerce_north_star_scorecard_get', {'window_days': 30, 'as_of': AS_OF_ISO, 'mode': 'live'}
        )
        ver_after, snap_after = _sqlite_snapshot(self.app)
        self.assertEqual(ver_before, ver_after)
        self.assertEqual(snap_before, snap_after)
        self.assertEqual(score, score_repeat)

        by_id = {k['id']: k for k in score['kpis']}

        # KPI 1: Net contribution = 85.00 + 40.00 = 125.00 CNY (synthetic -900 loss strictly excluded!)
        self.assertEqual(by_id['net_contribution_after_settlement']['status'], 'measured')
        self.assertEqual(by_id['net_contribution_after_settlement']['value'], '125.00')
        self.assertEqual(by_id['net_contribution_after_settlement']['unit'], 'CNY')

        # KPI 2: Cash tied up = 250.00 held + 400.00 net paid = 650.00 CNY (payout == platform_net -> 0 receivable)
        self.assertEqual(by_id['cash_tied_up']['status'], 'measured')
        self.assertEqual(by_id['cash_tied_up']['value'], '650.00')
        self.assertEqual(by_id['cash_tied_up']['unit'], 'CNY')

        # KPI 3: 4 automated / 5 total tasks = 0.8000
        self.assertEqual(by_id['e2e_automation_rate']['status'], 'measured')
        self.assertEqual(by_id['e2e_automation_rate']['value'], '0.8000')

        # KPI 4: 1 mobile + 1 feishu + 2 ops_handling_audit resolves = 4 human decisions (synthetic loop decision excluded!)
        # Shipments = SYN-POST-101, SYN-POST-102, SHIP-REAL-1 = 3 unique shipments -> 4 * 100 / 3 = 133.33
        self.assertEqual(by_id['human_decisions_per_100_shipments']['status'], 'measured')
        self.assertEqual(by_id['human_decisions_per_100_shipments']['breakdown']['human_decisions'], 4)
        self.assertEqual(by_id['human_decisions_per_100_shipments']['breakdown']['unique_shipments'], 3)
        self.assertEqual(by_id['human_decisions_per_100_shipments']['value'], '133.33')

        # KPI 5: 0 duplicates, 0 open unknowns
        self.assertEqual(by_id['duplicate_external_actions']['status'], 'measured')
        self.assertEqual(by_id['duplicate_external_actions']['value'], '0')

        # KPI 6: MTTD samples [10, 20] -> P50=15.00, P95=19.50; MTTR [30, 60] -> P50=45.00, P95=58.50
        self.assertEqual(by_id['mttd_mttr']['status'], 'measured')
        self.assertEqual(by_id['mttd_mttr']['value'], '15.00')
        self.assertEqual(by_id['mttd_mttr']['breakdown']['mttd_p50_minutes'], '15.00')
        self.assertEqual(by_id['mttd_mttr']['breakdown']['mttd_p95_minutes'], '19.50')
        self.assertEqual(by_id['mttd_mttr']['breakdown']['mttr_p50_minutes'], '45.00')
        self.assertEqual(by_id['mttd_mttr']['breakdown']['mttr_p95_minutes'], '58.50')

        # KPI 7: 2 on-time (SHIP-REAL-1 delivered + SYN-POST-101 observed <= ship_by), 1 overdue (SYN-POST-102) -> 2/3 = 0.6667
        # Claims: 1/1 recovered = 1.0000
        self.assertEqual(by_id['fulfillment_on_time_and_returns_recovery']['status'], 'measured')
        self.assertEqual(by_id['fulfillment_on_time_and_returns_recovery']['value'], '0.6667')
        self.assertEqual(by_id['fulfillment_on_time_and_returns_recovery']['breakdown']['claims_recovery_rate'], '1.0000')

        # KPI 8: 6.00 CNY / 2 unique orders = 3.0000 CNY_per_order; GMV = 300.00 CNY -> ratio = 0.0200
        self.assertEqual(by_id['ai_token_cost_per_order']['status'], 'measured')
        self.assertEqual(by_id['ai_token_cost_per_order']['value'], '3.0000')
        self.assertEqual(by_id['ai_token_cost_per_order']['unit'], 'CNY_per_order')
        self.assertEqual(by_id['ai_token_cost_per_order']['breakdown']['ai_cost_to_gmv_by_currency'], {'CNY': '0.0200'})

        # Zero secret / path leak check
        serialized = json.dumps(score, ensure_ascii=False)
        self.assertNotIn(SYNTH_API_KEY, serialized)
        self.assertNotRegex(serialized, r'/[Uu]sers/[^/]+/')

        # Now inject:
        # (a) a 45-day-old lingering unresolved unknown price guard (outside 30d window, STILL must count in open_unknown_writes!)
        # (b) a duplicate write in BOTH live_http AND ozon_price_guards with the SAME request_sha -> must count as 1 (not 2!)
        old_ts = (AS_OF - timedelta(days=45)).isoformat()
        recent_ts = (AS_OF - timedelta(days=1)).isoformat()
        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO ozon_price_guards VALUES (?,?,?,?,?,?,?,?,?)',
                ('pg-old-unk', 'idem-old-unk', self.conn_id, 'SKU-M1', SHA_C, 'unknown', '{}', old_ts, old_ts),
            )
            # Duplicate price lock write recorded in both ozon_price_guards and live_http with same SHA_B
            db.execute(
                'INSERT INTO ozon_price_guards VALUES (?,?,?,?,?,?,?,?,?)',
                ('pg-dup-1', 'idem-dup-1', self.conn_id, 'SKU-M1', SHA_B, 'accepted', '{}', recent_ts, recent_ts),
            )
            db.execute(
                'INSERT INTO ozon_price_guards VALUES (?,?,?,?,?,?,?,?,?)',
                ('pg-dup-2', 'idem-dup-2', self.conn_id, 'SKU-M1', SHA_B, 'accepted', '{}', recent_ts, recent_ts),
            )
            db.execute(
                'INSERT INTO live_http(job,endpoint,request_sha,response_sha,error,at) VALUES (?,?,?,?,?,?)',
                ('j1', '/v1/product/import/prices', SHA_B, SHA_A, None, recent_ts),
            )
            db.execute(
                'INSERT INTO live_http(job,endpoint,request_sha,response_sha,error,at) VALUES (?,?,?,?,?,?)',
                ('j2', '/v1/product/import/prices', SHA_B, SHA_A, None, recent_ts),
            )

        breached = nsk.evaluate_north_star_scorecard(self.app, window_days=30, as_of=AS_OF_ISO, mode='live')
        k5 = breached['kpis'][4]
        self.assertEqual(k5['status'], 'breached')
        self.assertEqual(k5['value'], '1')  # Deduplicated across live_http & ozon_price_guards!
        self.assertEqual(k5['breakdown']['open_unknown_writes'], 1)  # 45d old unresolved unknown still caught!
        self.assertTrue(breached['summary']['hard_red_line_breached'])
        self.assertEqual([g['status'] for g in breached['gates']], ['NO_GO', 'NO_GO', 'NO_GO'])
        self.assertTrue(all(g['veto_triggered'] for g in breached['gates']))

    def test_real_sql_pre_dispatch_failures_unknown_replay_agent_tokens_and_snapshot_tamper(self):
        recent_ts = (AS_OF - timedelta(days=1)).isoformat()
        recent_epoch = (AS_OF - timedelta(days=1)).timestamp()

        # Seed a real order import (2 orders) + agent_runs token usage (no usage receipts -> tokens_per_order)
        ord_prev = self.app.invoke('commerce_order_import_preview', {
            'filename': 'live-ord.csv',
            'content': (
                'order_id,line_id,sku,order_date,quantity,unit_price,currency\n'
                'LIVE-1,1,SKU-A,2026-12-08,1,50.00,CNY\n'
                'LIVE-2,1,SKU-A,2026-12-09,1,50.00,CNY\n'
            ),
            'scope': {'platform': 'ozon', 'store_ref': 'ozon-live', 'market': 'RU'},
            'synthetic': False,
            'field_mapping': {k: k for k in ('order_id', 'line_id', 'sku', 'order_date', 'quantity', 'unit_price', 'currency')},
            'idempotency_key': 'lo-p',
        }, 'test')
        self.app.invoke('commerce_order_import_confirm', {
            'batch_id': ord_prev['id'], 'expected_sha256': ord_prev['sha256'], 'confirmed': True, 'idempotency_key': 'lo-c',
        }, 'test')

        with self.app.core.db() as db:
            # Two pre-dispatch connection failures with same request_sha MUST NOT count as duplicate external writes!
            for idx in range(2):
                db.execute(
                    'INSERT INTO live_http(job,endpoint,request_sha,response_sha,error,at) VALUES (?,?,?,?,?,?)',
                    (f'pre-{idx}', '/v3/product/import', SHA_A, None, 'ozon_connect_failed_before_write', recent_ts),
                )
            # Agent run with token usage (no cost receipts -> KPI 8 measures tokens_per_order honestly)
            db.execute(
                'INSERT INTO agent_runs VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                ('run-tok-1', 'idem-tok-1', canonical({'demo': False}), canonical({'demo': False}), 'completed',
                 recent_epoch, recent_epoch + 2, 'worker', recent_epoch + 60,
                 canonical({'usage': {'prompt_tokens': 600, 'completion_tokens': 400}}), '[]'),
            )

        clean = nsk.evaluate_north_star_scorecard(self.app, window_days=30, as_of=AS_OF_ISO, mode='live')
        by_id = {k['id']: k for k in clean['kpis']}
        self.assertEqual(by_id['duplicate_external_actions']['status'], 'measured')
        self.assertEqual(by_id['duplicate_external_actions']['value'], '0')
        self.assertEqual(by_id['ai_token_cost_per_order']['status'], 'measured')
        self.assertEqual(by_id['ai_token_cost_per_order']['unit'], 'tokens_per_order')
        self.assertEqual(by_id['ai_token_cost_per_order']['value'], '500.00')
        self.assertFalse(by_id['ai_token_cost_per_order']['breakdown']['cost_measured'])

        # Inject a listing_submit_plan that hit unknown and then illegally re-dispatched -> M2 veto!
        # Also tamper live_snapshots finance_accruals & orders -> KPI 1 & KPI 7 breached!
        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO org_cases VALUES (?,?,?,?,?,?)',
                ('case-live-1', self.conn_id, 'rk-1', canonical({'platform': 'ozon', 'market': 'RU', 'synthetic': False}), 'CNY', recent_ts),
            )
            plan_payload = canonical({
                'request_id': 'req-1',
                'sku': 'SKU-A',
                'store_identity': 'store-1',
                'body': {'items': [{'offer_id': 'SKU-A', 'type_id': 20}]},
                'body_sha256': SHA_C,
            })
            db.execute(
                'INSERT INTO org_artifacts VALUES (?,?,?,?,?,?,?)',
                ('plan-unk-1', 'case-live-1', 'listing_submit_plan', 'idem-p1', plan_payload, digest(plan_payload), recent_ts),
            )
            ev1 = canonical({'operation': 'dispatch_intent', 'state': {'status': 'unknown', 'dispatch_started': True}})
            ev2 = canonical({'operation': 'dispatch_intent', 'state': {'status': 'accepted', 'dispatch_started': True}})
            db.execute(
                'INSERT INTO org_artifacts VALUES (?,?,?,?,?,?,?)',
                ('ev-u-1', 'case-live-1', 'listing_submit_event_plan-unk-1', 'idem-e1', ev1, digest(ev1), recent_ts),
            )
            db.execute(
                'INSERT INTO org_artifacts VALUES (?,?,?,?,?,?,?)',
                ('ev-u-2', 'case-live-1', 'listing_submit_event_plan-unk-1', 'idem-e2', ev2, digest(ev2), (AS_OF - timedelta(hours=2)).isoformat()),
            )
            db.execute(
                'INSERT INTO live_snapshots VALUES (?,?,?,?,?,?)',
                ('snap-bad-acc', self.conn_id, 'finance_accruals', '{"tampered":true}', SHA_A, recent_ts),
            )
            db.execute(
                'INSERT INTO live_snapshots VALUES (?,?,?,?,?,?)',
                ('snap-bad-ord', self.conn_id, 'orders', '{"tampered":true}', SHA_A, recent_ts),
            )

        bad = nsk.evaluate_north_star_scorecard(self.app, window_days=30, as_of=AS_OF_ISO, mode='live')
        bad_by_id = {k['id']: k for k in bad['kpis']}
        self.assertEqual(bad_by_id['net_contribution_after_settlement']['status'], 'breached')
        self.assertEqual(bad_by_id['fulfillment_on_time_and_returns_recovery']['status'], 'breached')
        self.assertEqual(bad_by_id['duplicate_external_actions']['status'], 'breached')
        self.assertEqual(bad_by_id['duplicate_external_actions']['breakdown']['unknown_auto_replayed_count'], 1)
        self.assertIn('m2_no_unknown_auto_replay', bad['gates'][1]['veto_reasons'])

    def test_verifier_regressions_acceptance_team_grants_bool_type_id_restore_freshness_and_pg_replay(self):
        recent_ts = (AS_OF - timedelta(days=1)).isoformat()

        # 1. Real Commerce.acceptance_index is read (not UNMEASURED!)
        base = nsk.evaluate_north_star_scorecard(self.app, window_days=30, as_of=AS_OF_ISO, mode='live')
        m1_checks = {c['id']: c for c in base['gates'][0]['checks']}
        m2_checks = {c['id']: c for c in base['gates'][1]['checks']}
        self.assertEqual(m1_checks['m1_acceptance_closure']['status'], 'FAIL')
        self.assertEqual(m1_checks['m1_acceptance_closure']['observed'], '0/24')
        self.assertEqual(m2_checks['m2_acceptance_closure']['status'], 'FAIL')
        self.assertEqual(m2_checks['m2_acceptance_closure']['observed'], '0/32')

        # 2. Revoked/disabled/expired team_members & team_grants must NOT count as active_grants
        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO team_members VALUES (?,?,?,?)',
                ('m-revoked', canonical({'id': 'm-revoked', 'label': 'Revoked', 'state': 'revoked'}), 2, 100.0),
            )
            db.execute(
                'INSERT INTO team_grants VALUES (?,?,?,?,?)',
                ('g-revoked', 'm-revoked', canonical({'id': 'g-revoked', 'enabled': False, 'revoked_reason': 'member_revoked'}), 2, 100.0),
            )
            db.execute(
                'INSERT INTO team_grants VALUES (?,?,?,?,?)',
                ('g-orphan-enabled', 'm-revoked', canonical({'id': 'g-orphan-enabled', 'enabled': True}), 1, 100.0),
            )
            db.execute(
                'INSERT INTO team_members VALUES (?,?,?,?)',
                ('m-active', canonical({'id': 'm-active', 'label': 'Active', 'state': 'active'}), 1, 100.0),
            )
            db.execute(
                'INSERT INTO team_grants VALUES (?,?,?,?,?)',
                ('g-expired', 'm-active', canonical({'id': 'g-expired', 'enabled': True, 'expires_at': (AS_OF - timedelta(days=1)).isoformat()}), 1, 100.0),
            )
        gov_before = nsk._collect_governance_signals(self.app, as_of=AS_OF, readers={})
        self.assertEqual(gov_before['remote_auth']['team_members'], 1)
        self.assertEqual(gov_before['remote_auth']['active_grants'], 0)

        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO team_grants VALUES (?,?,?,?,?)',
                ('g-valid', 'm-active', canonical({'id': 'g-valid', 'enabled': True, 'expires_at': (AS_OF + timedelta(days=30)).isoformat()}), 1, 100.0),
            )
        gov_after = nsk._collect_governance_signals(self.app, as_of=AS_OF, readers={})
        self.assertEqual(gov_after['remote_auth']['active_grants'], 1)

        # 3a. service=None (audit tables unavailable) -> m1_type_id_lock_intact & m2_no_unknown_auto_replay MUST be UNMEASURED
        no_svc = nsk.evaluate_north_star_scorecard(service=None, as_of=AS_OF_ISO)
        no_svc_m1 = {c['id']: c for c in no_svc['gates'][0]['checks']}
        no_svc_m2 = {c['id']: c for c in no_svc['gates'][1]['checks']}
        self.assertEqual(no_svc_m1['m1_type_id_lock_intact']['status'], 'UNMEASURED')
        self.assertEqual(no_svc_m2['m2_no_unknown_auto_replay']['status'], 'UNMEASURED')

        # 3b. Bool type_id=True, multi-item missing type_id, and empty items all fail closed
        self.assertFalse(nsk._all_items_have_valid_type_id([{'offer_id': 'A', 'type_id': True}]))
        self.assertFalse(nsk._all_items_have_valid_type_id([{'offer_id': 'A', 'type_id': 20}, {'offer_id': 'B', 'type_id': None}]))
        self.assertFalse(nsk._all_items_have_valid_type_id([]))
        self.assertTrue(nsk._all_items_have_valid_type_id([{'offer_id': 'A', 'type_id': 20}, {'offer_id': 'B', 'type_id': 21}]))

        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO org_cases VALUES (?,?,?,?,?,?)',
                ('case-bool-tid', self.conn_id, 'rk-bt', canonical({'platform': 'ozon', 'market': 'RU', 'synthetic': False}), 'CNY', recent_ts),
            )
            bad_plan = canonical({
                'request_id': 'req-bt',
                'sku': 'SKU-BT',
                'store_identity': 'store-bt',
                'body': {'items': [{'offer_id': 'SKU-BT', 'type_id': True}, {'offer_id': 'SKU-BT2', 'type_id': 0}]},
                'body_sha256': SHA_A,
            })
            db.execute(
                'INSERT INTO org_artifacts VALUES (?,?,?,?,?,?,?)',
                ('plan-bt', 'case-bool-tid', 'listing_submit_plan', 'idem-bt', bad_plan, digest(bad_plan), recent_ts),
            )
            ev_bt = canonical({'operation': 'dispatch_intent', 'state': {'status': 'accepted', 'dispatch_started': True}})
            db.execute(
                'INSERT INTO org_artifacts VALUES (?,?,?,?,?,?,?)',
                ('ev-bt', 'case-bool-tid', 'listing_submit_event_plan-bt', 'idem-ev-bt', ev_bt, digest(ev_bt), recent_ts),
            )
        bt_score = nsk.evaluate_north_star_scorecard(self.app, window_days=30, as_of=AS_OF_ISO, mode='live')
        self.assertIn('m1_type_id_lock_intact', bt_score['gates'][0]['veto_reasons'])

        # 4. Restore-drill missing recorded_at & stale (>7d) must NOT pass M2 or M3
        restore_file = Path(self.tmp.name) / 'backup-restore.json'
        o01_acc = lambda: {'m1_total': 24, 'm1_accepted': 24, 'm1_m2_total': 32, 'm1_m2_accepted': 32, 'o01_accepted': True, 'o04_accepted': True}

        restore_file.write_text(json.dumps({'status': 'passed'}), encoding='utf-8')
        s_undated = nsk.evaluate_north_star_scorecard(self.app, as_of=AS_OF_ISO, readers={'get_acceptance_summary': o01_acc})
        self.assertEqual({c['id']: c for c in s_undated['gates'][1]['checks']}['m2_restore_drill_verified']['status'], 'UNMEASURED')
        self.assertEqual({c['id']: c for c in s_undated['gates'][2]['checks']}['m3_offhost_restore_drill_verified']['status'], 'UNMEASURED')

        restore_file.write_text(json.dumps({'status': 'passed', 'recorded_at': (AS_OF - timedelta(days=10)).timestamp()}), encoding='utf-8')
        s_stale = nsk.evaluate_north_star_scorecard(self.app, as_of=AS_OF_ISO, readers={'get_acceptance_summary': o01_acc})
        self.assertEqual({c['id']: c for c in s_stale['gates'][1]['checks']}['m2_restore_drill_verified']['status'], 'FAIL')
        self.assertEqual({c['id']: c for c in s_stale['gates'][2]['checks']}['m3_offhost_restore_drill_verified']['status'], 'UNMEASURED')

        restore_file.write_text(json.dumps({'status': 'passed', 'recorded_at': (AS_OF - timedelta(days=2)).timestamp()}), encoding='utf-8')
        s_fresh = nsk.evaluate_north_star_scorecard(self.app, as_of=AS_OF_ISO, readers={'get_acceptance_summary': o01_acc})
        self.assertEqual({c['id']: c for c in s_fresh['gates'][1]['checks']}['m2_restore_drill_verified']['status'], 'PASS')
        self.assertEqual({c['id']: c for c in s_fresh['gates'][2]['checks']}['m3_offhost_restore_drill_verified']['status'], 'PASS')

        # 5. ozon_price_guards chronological unknown -> subsequent dispatch replay triggers M2 veto
        t1 = (AS_OF - timedelta(days=5)).isoformat()
        t2 = (AS_OF - timedelta(days=1)).isoformat()
        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO ozon_price_guards VALUES (?,?,?,?,?,?,?,?,?)',
                ('pg-rep-1', 'idem-pg-rep-1', self.conn_id, 'SKU-PG-REPLAY', SHA_A, 'unknown', '{}', t1, t1),
            )
            db.execute(
                'INSERT INTO ozon_price_guards VALUES (?,?,?,?,?,?,?,?,?)',
                ('pg-rep-2', 'idem-pg-rep-2', self.conn_id, 'SKU-PG-REPLAY', SHA_B, 'accepted', '{}', t2, t2),
            )
        pg_score = nsk.evaluate_north_star_scorecard(self.app, window_days=30, as_of=AS_OF_ISO, mode='live')
        self.assertEqual(pg_score['kpis'][4]['breakdown']['unknown_auto_replayed_count'], 1)
        self.assertEqual(pg_score['kpis'][4]['breakdown']['by_source']['price_guard_unknown_replays'], 1)
        self.assertEqual(pg_score['gates'][1]['status'], 'NO_GO')
        self.assertTrue(pg_score['gates'][1]['veto_triggered'])
        self.assertIn('m2_no_unknown_auto_replay', pg_score['gates'][1]['veto_reasons'])


if __name__ == '__main__':
    unittest.main()
