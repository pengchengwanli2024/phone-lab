"""Offline unit and real-Commerce integration tests for M1 First-SKU Trial Cockpit."""
from __future__ import annotations

import base64
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

COMMERCE_DIR = Path(__file__).resolve().parents[1]
QA_DIR = Path(__file__).resolve().parent
for _p in (str(COMMERCE_DIR), str(QA_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import m1_trial_cockpit as cockpit
import ozon_reader
from fixture_listing_submission import metadata as seed_submission_metadata
from fixture_listing_schema import seed as seed_listing_schema
from listing_action_protocol import READ_PATH as PHOTO_READ_PATH
from listing_release_reads import IMPORT_PATH, PRODUCT_PATH
from listing_submission_protocol import ATTR_PATH
from live_connections import now as live_now
from research import canonical, digest, template as research_template
from service import Commerce
from test_live_connections import batch as live_batch
from trial_cost import TITLES as COST_TITLES

SYNTH_API_KEY = 'synthetic-m1-cockpit-key-only'
SHA_A = 'a' * 64
SHA_B = 'b' * 64
SHA_C = 'c' * 64
SHA_D = 'd' * 64
SHA_E = 'e' * 64
SHA_F = 'f' * 64
SHA_1 = '1' * 64

EXPECTED_STAGE_IDS = [
    'evidence_and_competitors',
    'quote_and_packaging',
    'economics_and_compliance',
    'owner_signoff',
    'listing_submission',
    'price_floor_guard',
    'accrual_reconciliation',
]

MEASURED_PACKAGING = {
    'length_cm': 11,
    'width_cm': 8,
    'height_cm': 5,
    'weight_kg': 0.23,
    'units_per_pack': 1,
}


def _stamp(days: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _date_str(days: int = 0) -> str:
    return (datetime.now(timezone.utc).date() + timedelta(days=days)).isoformat()


def _valid_nav_tabs() -> set[str]:
    nav_path = COMMERCE_DIR / 'workbench' / 'src' / 'navigation.ts'
    text = nav_path.read_text(encoding='utf-8')
    match = re.search(r'export const labels:\s*Record<string,\s*string>\s*=\s*\{(.*?)\};', text, re.S)
    assert match is not None, 'labels map not found in navigation.ts'
    return set(re.findall(r"(?:'([a-z0-9-]+)'|\b([a-z][a-z0-9-]*))\s*:", match.group(1)) and [
        k1 or k2 for k1, k2 in re.findall(r"(?:'([a-z0-9-]+)'|\b([a-z][a-z0-9-]*))\s*:", match.group(1))
    ])


def _sqlite_snapshot(app: Commerce) -> tuple[int, dict[str, tuple[int, str]]]:
    """Capture table row counts and deterministic content hashes for zero-write proofs."""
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


def _make_ready_readers(
    *,
    case_synthetic: bool = False,
    platform: str = 'ozon',
    market: str = 'RU',
    store_ref: str = 'ozon-live',
    sku: str = 'SYN-SKU-001',
    submission_status: str = 'imported_needs_review',
    reconciliation_live: bool = True,
) -> dict:
    """Build deterministic mock readers yielding a 7/7 READY_FOR_M1 state."""
    case_row = {
        'case_id': 'case-syn-001',
        'name': 'Synthetic Desk Organizer',
        'platform': platform,
        'market': market,
        'store_ref': store_ref,
        'candidate': True,
        'synthetic': case_synthetic,
    }
    dossier = {
        'dossier_sha256': SHA_A,
        'source_sha256': SHA_B,
        'name': case_row['name'],
        'case': {
            'id': case_row['case_id'],
            'scope': {
                'platform': platform,
                'market': market,
                'store_ref': store_ref,
                'sku': sku,
                'synthetic': case_synthetic,
            },
        },
        'sources': [
            {
                'id': 'src-1',
                'kind': 'competitor',
                'merchant': 'Synthetic Comp Alpha',
                'review_state': 'checked',
                'fresh': True,
                'recent': True,
                'archived': False,
                'images': [{'role': 'original', 'media_id': 'media-1'}],
            },
            {
                'id': 'src-2',
                'kind': 'competitor',
                'merchant': 'Synthetic Comp Beta',
                'review_state': 'checked',
                'fresh': True,
                'recent': True,
                'archived': False,
                'images': [{'role': 'original', 'media_id': 'media-2'}],
            },
        ],
        'readiness': {'competitor_merchant_count': 2, 'gaps': []},
        'quotes': [{'quote_id': 'q1', 'sha256': SHA_C}],
        'trial_cost': {
            'status': 'READY',
            'requires_original': True,
            'quote_sha256': SHA_C,
            'purchase_unit_price': '30.00',
            'minimum_price': '78.50',
            'currency': 'CNY',
            'rows': [{'topic': 'quote', 'ready': True}],
            'shipping_sample': {'status': 'checked'},
            'planned_price_check': {'status': 'within_basis'},
        },
        'economics': {
            'status': 'CALCULATED',
            'stale': False,
            'contribution': '24.00',
            'break_even_price': '76.00',
            'currency': 'CNY',
        },
        'cost_handoff_current': True,
        'cost_checkpoint': {'revision': 1},
    }
    owner_review = {
        'review_id': 'rev-1',
        'status': 'owner_confirmed',
        'decision': 'owner_confirmed',
        'current': True,
        'reviewer': 'Synthetic Owner',
        'review_sha256': SHA_D,
        'automatic_checks': [{'id': 'cost', 'ready': True}],
    }
    submission = {
        'has_request': True,
        'request_id': 'req-1',
        'request_sha256': SHA_E,
        'has_plan': True,
        'plan_id': 'plan-1',
        'plan_sha256': SHA_E,
        'event_sha256': SHA_F,
        'status': submission_status,
        'type_id': 20,
        'sku': sku,
        'task_id': '999',
        'dispatch_started': True,
    }
    guards = [
        {
            'id': 'guard-1',
            'offer_id': sku,
            'status': 'accepted',
            'request_sha256': SHA_1,
            'response_sha256': SHA_1,
            'auto_action_enabled': 'DISABLED',
            'min_price_for_auto_actions_enabled': True,
            'price': '100.00',
            'min_price': '82.00',
            'currency_code': 'CNY',
        }
    ]
    rec_doc = {
        'batch_id': 'batch-1',
        'batch_sha256': SHA_B,
        'basis_sha256': SHA_B,
        'synthetic': not reconciliation_live,
        'status': 'RECONCILED',
        'blockers': [],
        'summary_by_currency': [
            {
                'currency': 'CNY',
                'order_lines': 2,
                'allocated_contribution': '48.00',
                'unallocated_contribution': '0.00',
                'platform_net': '160.00',
                'payout_total': '160.00',
                'cash_variance_against_platform_net': '0.00',
            }
        ],
    }
    accrual_state = {
        'accrual_snapshot': {
            'snapshot_id': 'snap-1',
            'snapshot_sha256': SHA_A,
            'observed_at': _stamp(),
            'accrual_count': 2,
            'settlement_line_count': 6,
            'date_from': '2026-12-01',
            'date_to': '2026-12-10',
        },
        'accrual_integrity_error': None,
        'live_reconciliation': rec_doc if reconciliation_live else None,
        'synthetic_reconciliation': None if reconciliation_live else rec_doc,
    }
    default_active = (
        ['HS_CODE', 'RU_LABELING']
        if platform == 'ozon'
        else ['EU_VAT', 'EPR_PACKAGING', 'GPSR_EU_RP']
    )
    vault_gate = {
        'available': True,
        'status': 'PASS',
        'preflight_status': 'READY',
        'active_certs': list(default_active),
        'missing_certs': [],
        'expired_certs': [],
        'revoked_certs': [],
        'not_yet_effective_certs': [],
        'expiring_soon': [],
        'blocking_reasons': [],
        'expiring_reasons': [],
        'vault_record_count': len(default_active),
    }
    return {
        'case_row': case_row,
        'dossier': dossier,
        'owner_review': owner_review,
        'submission': submission,
        'guards': guards,
        'accrual_state': accrual_state,
        'vault_gate': vault_gate,
    }


def _to_reader_fns(bundle: dict) -> dict:
    return {
        'list_cases': lambda: [bundle['case_row']],
        'get_evidence': lambda cid: bundle['dossier'] if cid == bundle['case_row']['case_id'] else None,
        'get_owner_review': lambda cid, plat, sref, mkt: bundle['owner_review'],
        'get_listing_submission': lambda cid, plat, sref, mkt: bundle['submission'],
        'get_price_guards': lambda skus: bundle['guards'],
        'get_accrual_and_settlement': lambda plat, sref, mkt, synth: bundle['accrual_state'],
        'evaluate_compliance_gate': (
            bundle['evaluate_compliance_gate']
            if 'evaluate_compliance_gate' in bundle
            else (lambda sku, market_id, *, category, fulfillment_mode, entity_type: bundle['vault_gate'])
        ),
    }


class M1TrialCockpitUnitTests(unittest.TestCase):
    def setUp(self):
        self.valid_tabs = _valid_nav_tabs()

    def test_empty_commerce_returns_no_candidate_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Commerce(Path(tmp))
            try:
                ver_before, snap_before = _sqlite_snapshot(app)

                result = cockpit.evaluate_m1_cockpit(app)

                ver_after, snap_after = _sqlite_snapshot(app)
                self.assertEqual(ver_before, ver_after)
                self.assertEqual(snap_before, snap_after)
            finally:
                app.autonomy.stop()

            self.assertEqual(result['schema'], 'commerce-m1-trial-cockpit-v1')
            self.assertEqual(result['market_id'], 'ozon_ru')
            self.assertEqual(result['fulfillment_mode'], 'OGL')
            self.assertEqual(result['overall_status'], 'NO_CANDIDATE')
            self.assertEqual(result['completed_stages'], 0)
            self.assertEqual(result['total_stages'], 7)
            self.assertIsNone(result['case_id'])
            self.assertIsNone(result['selected_case'])
            self.assertIsNone(result['case_synthetic'])
            self.assertEqual(result['candidates'], [])
            self.assertFalse(result['external_execution_allowed'])
            self.assertFalse(result['auto_executed'])
            self.assertEqual([s['id'] for s in result['stages']], EXPECTED_STAGE_IDS)
            self.assertEqual([s['order'] for s in result['stages']], [1, 2, 3, 4, 5, 6, 7])
            for stage in result['stages']:
                self.assertEqual(stage['status'], 'NOT_STARTED')
                self.assertIsNone(stage['evidence_sha256'])
                self.assertIn(stage['nav_tab'], self.valid_tabs)
            self.assertEqual(result['next_action']['stage_id'], 'evidence_and_competitors')
            self.assertEqual(result['next_action']['nav_tab'], 'workspace')

    def test_candidate_auto_selection_prefers_matching_real_and_isolates_synthetic(self):
        synth_only = [
            {
                'case_id': 'syn-1',
                'name': 'Synthetic Ozon Item',
                'platform': 'ozon',
                'market': 'RU',
                'store_ref': 'ozon-live',
                'candidate': True,
                'synthetic': True,
            }
        ]
        res_default = cockpit.evaluate_m1_cockpit(
            readers={'list_cases': lambda: synth_only}
        )
        self.assertEqual(res_default['overall_status'], 'NO_CANDIDATE')
        self.assertEqual(res_default['candidates'], synth_only)

        res_synth = cockpit.evaluate_m1_cockpit(
            include_synthetic=True,
            readers={
                'list_cases': lambda: synth_only,
                'get_evidence': lambda cid: None,
                'get_owner_review': lambda *a: None,
                'get_listing_submission': lambda *a: None,
                'get_price_guards': lambda skus: [],
                'get_accrual_and_settlement': lambda *a: None,
                'evaluate_compliance_gate': lambda *a, **kw: {'status': 'PASS', 'preflight_status': 'READY'},
            },
        )
        self.assertEqual(res_synth['case_id'], 'syn-1')
        self.assertTrue(res_synth['case_synthetic'])
        self.assertEqual(res_synth['overall_status'], 'IN_PROGRESS')

        # Without a compliance vault wired, Stage 3 MUST fail closed even when dossier/SKU is missing
        res_no_vault = cockpit.evaluate_m1_cockpit(
            include_synthetic=True,
            readers={
                'list_cases': lambda: synth_only,
                'get_evidence': lambda cid: None,
                'get_owner_review': lambda *a: None,
                'get_listing_submission': lambda *a: None,
                'get_price_guards': lambda skus: [],
                'get_accrual_and_settlement': lambda *a: None,
            },
        )
        self.assertEqual(res_no_vault['overall_status'], 'BLOCKED')
        self.assertEqual(res_no_vault['stages'][2]['status'], 'BLOCKED')
        self.assertIn('compliance_vault_unavailable', res_no_vault['stages'][2]['blockers'])

        mixed = [
            {
                'case_id': 'syn-ozon',
                'name': 'Synthetic Ozon',
                'platform': 'ozon',
                'market': 'RU',
                'store_ref': 'ozon-live',
                'candidate': True,
                'synthetic': True,
            },
            {
                'case_id': 'real-amz',
                'name': 'Real Amazon',
                'platform': 'amazon',
                'market': 'DE',
                'store_ref': 'amz-eu',
                'candidate': True,
                'synthetic': False,
            },
            {
                'case_id': 'real-ozon',
                'name': 'Real Ozon',
                'platform': 'ozon',
                'market': 'RU',
                'store_ref': 'ozon-live',
                'candidate': True,
                'synthetic': False,
            },
        ]
        res_pick = cockpit.evaluate_m1_cockpit(
            market_id='ozon_ru',
            readers={
                'list_cases': lambda: mixed,
                'get_evidence': lambda cid: None,
                'get_owner_review': lambda *a: None,
                'get_listing_submission': lambda *a: None,
                'get_price_guards': lambda skus: [],
                'get_accrual_and_settlement': lambda *a: None,
                'evaluate_compliance_gate': lambda *a, **kw: {'status': 'PASS', 'preflight_status': 'READY'},
            },
        )
        self.assertEqual(res_pick['case_id'], 'real-ozon')
        self.assertFalse(res_pick['case_synthetic'])

        with self.assertRaisesRegex(ValueError, 'm1_cockpit_case_not_found'):
            cockpit.evaluate_m1_cockpit(
                case_id='missing-case',
                readers={'list_cases': lambda: mixed, 'get_evidence': lambda cid: None},
            )

    def test_stage_1_deduplicates_merchants_and_checks_demand_gap(self):
        bundle = _make_ready_readers()
        # Same merchant with different spacing/casing must NOT count as 2 merchants.
        bundle['dossier']['sources'][0]['merchant'] = 'Shop  Alpha'
        bundle['dossier']['sources'][1]['merchant'] = ' shop alpha '
        res = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle),
        )
        s1 = res['stages'][0]
        self.assertEqual(s1['status'], 'HOLD')
        self.assertIn('competitor_original_images_incomplete', s1['blockers'])
        self.assertEqual(s1['meta']['competitor_with_original_images'], 1)

        bundle['dossier']['sources'][1]['merchant'] = 'Shop Beta'
        bundle['dossier']['readiness']['gaps'] = ['缺少近 30 天真实需求数据']
        res_gap = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle),
        )
        self.assertEqual(res_gap['stages'][0]['status'], 'HOLD')
        self.assertIn('verified_demand_evidence_missing', res_gap['stages'][0]['blockers'])

    def test_stage_2_quote_missing_pending_and_pack_mismatch_block(self):
        bundle = _make_ready_readers()
        bundle['dossier']['quotes'] = []
        bundle['dossier']['trial_cost']['quote_sha256'] = None
        res_ns = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle),
        )
        self.assertEqual(res_ns['stages'][1]['status'], 'NOT_STARTED')

        bundle = _make_ready_readers()
        bundle['dossier']['trial_cost']['shipping_sample'] = {'status': 'missing_measurement'}
        res_hold = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle),
        )
        self.assertEqual(res_hold['stages'][1]['status'], 'HOLD')
        self.assertIn('measured_packaging_dimensions_weight_missing', res_hold['stages'][1]['blockers'])

        bundle['dossier']['trial_cost']['shipping_sample'] = {'status': 'pack_count_mismatch'}
        res_blk = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle),
        )
        self.assertEqual(res_blk['stages'][1]['status'], 'BLOCKED')
        self.assertIn('packaging_pack_count_mismatch', res_blk['stages'][1]['blockers'])
        self.assertEqual(res_blk['overall_status'], 'BLOCKED')

    def test_stage_3_economics_compliance_and_scope_mismatch_guards(self):
        # Missing required ozon_ru certs in ComplianceVault -> BLOCKED even if caller passes declared_certs
        bundle = _make_ready_readers()
        bundle['vault_gate'] = {
            'available': True,
            'status': 'BLOCKED',
            'preflight_status': 'HOLD',
            'active_certs': [],
            'missing_certs': ['HS_CODE', 'RU_LABELING'],
            'expired_certs': [],
            'revoked_certs': [],
            'not_yet_effective_certs': [],
            'expiring_soon': [],
            'blocking_reasons': ['missing_cert:HS_CODE', 'missing_cert:RU_LABELING'],
            'expiring_reasons': [],
            'vault_record_count': 0,
        }
        res_cert = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle),
        )
        s3 = res_cert['stages'][2]
        self.assertEqual(s3['status'], 'BLOCKED')
        self.assertEqual(res_cert['overall_status'], 'BLOCKED')
        self.assertEqual(s3['nav_tab'], 'operations')
        self.assertIn('missing_cert:HS_CODE', s3['blockers'])
        self.assertIn('missing_cert:RU_LABELING', s3['blockers'])
        self.assertEqual(s3['meta']['compliance_source'], 'compliance_vault')
        self.assertEqual(s3['meta']['compliance_vault_status'], 'BLOCKED')
        self.assertEqual(s3['meta']['missing_certifications'], ['HS_CODE', 'RU_LABELING'])

        # Expired, revoked, and not-yet-effective certs in ComplianceVault -> BLOCKED with exact reasons
        for cert_case, patch_fields, expected_blocker, meta_key in (
            (
                'expired',
                {
                    'status': 'BLOCKED',
                    'preflight_status': 'HOLD',
                    'active_certs': ['RU_LABELING'],
                    'missing_certs': ['HS_CODE'],
                    'expired_certs': [{'cert_type': 'HS_CODE', 'expires_at': '2026-01-01', 'days_remaining': -5}],
                    'blocking_reasons': ['expired_cert:HS_CODE', 'missing_cert:HS_CODE'],
                },
                'expired_cert:HS_CODE',
                'compliance_expired_certs',
            ),
            (
                'revoked',
                {
                    'status': 'BLOCKED',
                    'preflight_status': 'HOLD',
                    'active_certs': ['HS_CODE'],
                    'missing_certs': ['RU_LABELING'],
                    'revoked_certs': [{'cert_type': 'RU_LABELING', 'revocation_reason': 'Synthetic recall'}],
                    'blocking_reasons': ['revoked_cert:RU_LABELING', 'missing_cert:RU_LABELING'],
                },
                'revoked_cert:RU_LABELING',
                'compliance_revoked_certs',
            ),
            (
                'not_yet_effective',
                {
                    'status': 'BLOCKED',
                    'preflight_status': 'HOLD',
                    'active_certs': ['RU_LABELING'],
                    'missing_certs': ['HS_CODE'],
                    'not_yet_effective_certs': [{'cert_type': 'HS_CODE', 'issued_at': '2099-01-01'}],
                    'blocking_reasons': ['not_yet_effective_cert:HS_CODE', 'missing_cert:HS_CODE'],
                },
                'not_yet_effective_cert:HS_CODE',
                'compliance_not_yet_effective_certs',
            ),
        ):
            with self.subTest(cert_case=cert_case):
                b_cert = _make_ready_readers()
                b_cert['vault_gate'].update(patch_fields)
                r_cert = cockpit.evaluate_m1_cockpit(readers=_to_reader_fns(b_cert))
                self.assertEqual(r_cert['stages'][2]['status'], 'BLOCKED')
                self.assertEqual(r_cert['overall_status'], 'BLOCKED')
                self.assertIn(expected_blocker, r_cert['stages'][2]['blockers'])
                self.assertEqual(len(r_cert['stages'][2]['meta'][meta_key]), 1)

        # expiring_soon warning in ComplianceVault -> HOLD (NEVER READY!)
        bundle_exp = _make_ready_readers()
        bundle_exp['vault_gate']['expiring_soon'] = [
            {'cert_type': 'RU_LABELING', 'expires_at': _date_str(12), 'days_remaining': 12}
        ]
        bundle_exp['vault_gate']['expiring_reasons'] = ['expiring_within_30d:RU_LABELING:12d']
        res_exp = cockpit.evaluate_m1_cockpit(readers=_to_reader_fns(bundle_exp))
        s3_exp = res_exp['stages'][2]
        self.assertEqual(s3_exp['status'], 'HOLD')
        self.assertEqual(res_exp['overall_status'], 'IN_PROGRESS')
        self.assertEqual(s3_exp['blockers'], ['expiring_within_30d:RU_LABELING:12d'])
        self.assertEqual(s3_exp['meta']['compliance_vault_status'], 'PASS')
        self.assertEqual(s3_exp['meta']['compliance_expiring_reasons'], ['expiring_within_30d:RU_LABELING:12d'])

        # Vault unavailable / exception / malformed response MUST fail closed (BLOCKED)
        for fail_case, make_readers in (
            (
                'missing_reader',
                lambda b: {k: v for k, v in _to_reader_fns(b).items() if k != 'evaluate_compliance_gate'},
            ),
            (
                'available_false',
                lambda b: {
                    **_to_reader_fns(b),
                    'evaluate_compliance_gate': lambda *a, **kw: {'available': False, 'error': 'compliance_vault_unavailable'},
                },
            ),
            (
                'raises_exception',
                lambda b: {
                    **_to_reader_fns(b),
                    'evaluate_compliance_gate': lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('vault_db_locked')),
                },
            ),
            (
                'malformed_status',
                lambda b: {
                    **_to_reader_fns(b),
                    'evaluate_compliance_gate': lambda *a, **kw: {'status': 'MAYBE'},
                },
            ),
        ):
            with self.subTest(fail_case=fail_case):
                b_fail = _make_ready_readers()
                r_fail = cockpit.evaluate_m1_cockpit(readers=make_readers(b_fail))
                self.assertEqual(r_fail['stages'][2]['status'], 'BLOCKED')
                self.assertEqual(r_fail['overall_status'], 'BLOCKED')
                self.assertIn('compliance_vault_unavailable', r_fail['stages'][2]['blockers'])
                self.assertEqual(r_fail['stages'][2]['meta']['compliance_vault_status'], 'UNAVAILABLE')

        # Missing SKU with dossier present -> fail closed BLOCKED (compliance_vault_sku_missing)
        bundle_nosku = _make_ready_readers(sku='')
        res_nosku = cockpit.evaluate_m1_cockpit(readers=_to_reader_fns(bundle_nosku))
        self.assertEqual(res_nosku['stages'][2]['status'], 'BLOCKED')
        self.assertIn('compliance_vault_sku_missing', res_nosku['stages'][2]['blockers'])
        self.assertEqual(res_nosku['stages'][2]['meta']['compliance_vault_status'], 'SKU_MISSING')

        # Vault PASS with preflight_status HOLD (e.g. undeclared entity_type) -> HOLD
        bundle_ent = _make_ready_readers()
        bundle_ent['vault_gate']['preflight_status'] = 'HOLD'
        res_ent = cockpit.evaluate_m1_cockpit(readers=_to_reader_fns(bundle_ent))
        self.assertEqual(res_ent['stages'][2]['status'], 'HOLD')
        self.assertIn('compliance_entity_or_review_pending', res_ent['stages'][2]['blockers'])

        # Negative net contribution -> BLOCKED
        bundle_neg = _make_ready_readers()
        bundle_neg['dossier']['economics']['contribution'] = '-5.00'
        res_neg = cockpit.evaluate_m1_cockpit(readers=_to_reader_fns(bundle_neg))
        self.assertEqual(res_neg['stages'][2]['status'], 'BLOCKED')
        self.assertIn('non_positive_net_contribution', res_neg['stages'][2]['blockers'])

        # Planned price below floor -> BLOCKED
        bundle_low = _make_ready_readers()
        bundle_low['dossier']['trial_cost']['planned_price_check'] = {'status': 'below_floor'}
        res_low = cockpit.evaluate_m1_cockpit(readers=_to_reader_fns(bundle_low))
        self.assertEqual(res_low['stages'][2]['status'], 'BLOCKED')
        self.assertIn('planned_price_below_floor', res_low['stages'][2]['blockers'])

        # Prohibited category triggers STOP -> BLOCKED even if vault mock returns PASS
        bundle_stop = _make_ready_readers()
        res_stop = cockpit.evaluate_m1_cockpit(
            category='prohibited_weapons',
            readers=_to_reader_fns(bundle_stop),
        )
        self.assertEqual(res_stop['stages'][2]['status'], 'BLOCKED')
        self.assertEqual(res_stop['stages'][2]['meta']['compliance_status'], 'STOP')

        # Cross-platform scope mismatch (amazon case vs ozon_ru market) -> BLOCKED
        bundle_mis = _make_ready_readers(platform='amazon', market='DE', store_ref='amz-eu')
        res_mis = cockpit.evaluate_m1_cockpit(
            market_id='ozon_ru',
            readers=_to_reader_fns(bundle_mis),
        )
        self.assertEqual(res_mis['stages'][2]['status'], 'BLOCKED')
        self.assertTrue(any(b.startswith('market_scope_mismatch:') for b in res_mis['stages'][2]['blockers']))

    def test_stage_4_owner_signoff_states(self):
        for review_patch, expected_status, expected_blocker in (
            ({'review_id': None, 'status': 'pending', 'decision': 'pending', 'current': False}, 'NOT_STARTED', 'owner_signoff_missing'),
            ({'status': 'stale', 'current': False}, 'HOLD', 'owner_signoff_stale_material_changed'),
            ({'status': 'withdrawn', 'decision': 'withdrawn', 'current': False}, 'HOLD', 'owner_signoff_withdrawn'),
            ({'status': 'prerequisites_missing', 'current': False}, 'HOLD', 'owner_signoff_prerequisites_missing'),
            ({'status': 'rejected', 'decision': 'rejected', 'current': False}, 'BLOCKED', 'owner_signoff_rejected'),
        ):
            with self.subTest(expected_blocker=expected_blocker):
                bundle = _make_ready_readers()
                bundle['owner_review'].update(review_patch)
                res = cockpit.evaluate_m1_cockpit(
                    declared_certs=['HS_CODE', 'RU_LABELING'],
                    readers=_to_reader_fns(bundle),
                )
                self.assertEqual(res['stages'][3]['status'], expected_status)
                self.assertIn(expected_blocker, res['stages'][3]['blockers'])

    def test_stage_5_unknown_submission_blocks_and_readback_statuses_pass(self):
        # unknown submission MUST BLOCK Stage 5 and force overall_status='BLOCKED'
        for blocking_status, expected_blocker in (
            ('unknown', 'listing_submission_outcome_unknown'),
            ('submitting', 'listing_submission_outcome_unknown'),
            ('failed_rejected', 'listing_submission_rejected'),
            ('import_rejected', 'listing_submission_rejected'),
        ):
            with self.subTest(blocking_status=blocking_status):
                bundle = _make_ready_readers(submission_status=blocking_status)
                res = cockpit.evaluate_m1_cockpit(
                    declared_certs=['HS_CODE', 'RU_LABELING'],
                    readers=_to_reader_fns(bundle),
                )
                s5 = res['stages'][4]
                self.assertEqual(s5['status'], 'BLOCKED')
                self.assertIn(expected_blocker, s5['blockers'])
                self.assertEqual(res['overall_status'], 'BLOCKED')
                self.assertEqual(res['next_action']['stage_id'], 'listing_submission')
                self.assertEqual(res['next_action']['nav_tab'], 'listing')

        # accepted without readback stays HOLD
        bundle_acc = _make_ready_readers(submission_status='accepted')
        res_acc = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle_acc),
        )
        self.assertEqual(res_acc['stages'][4]['status'], 'HOLD')
        self.assertIn('listing_submission_status:accepted', res_acc['stages'][4]['blockers'])

        # Missing Ozon type_id holds even on owner_confirmed
        bundle_notype = _make_ready_readers(submission_status='owner_confirmed')
        bundle_notype['submission']['type_id'] = None
        res_notype = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle_notype),
        )
        self.assertEqual(res_notype['stages'][4]['status'], 'HOLD')
        self.assertIn('ozon_type_id_missing', res_notype['stages'][4]['blockers'])

        # Both owner_confirmed and imported_needs_review reach READY
        for ready_status in ('owner_confirmed', 'imported_needs_review'):
            with self.subTest(ready_status=ready_status):
                bundle_ok = _make_ready_readers(submission_status=ready_status)
                res_ok = cockpit.evaluate_m1_cockpit(
                    declared_certs=['HS_CODE', 'RU_LABELING'],
                    readers=_to_reader_fns(bundle_ok),
                )
                self.assertEqual(res_ok['stages'][4]['status'], 'READY')
                self.assertEqual(res_ok['overall_status'], 'READY_FOR_M1')
                self.assertEqual(res_ok['completed_stages'], 7)
                self.assertIsNone(res_ok['next_action'])

    def test_stage_6_missing_guard_holds_and_auto_action_or_low_floor_blocks(self):
        # Missing ozon_price_guards when SKU exists MUST HOLD stage 6
        bundle = _make_ready_readers()
        bundle['guards'] = []
        res_missing = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle),
        )
        s6 = res_missing['stages'][5]
        self.assertEqual(s6['status'], 'HOLD')
        self.assertIn('ozon_price_floor_guard_missing', s6['blockers'])
        self.assertEqual(res_missing['overall_status'], 'IN_PROGRESS')
        self.assertEqual(res_missing['next_action']['stage_id'], 'price_floor_guard')
        self.assertEqual(res_missing['next_action']['nav_tab'], 'live')

        # No SKU yet & no guards -> NOT_STARTED
        bundle_nosku = _make_ready_readers(sku='')
        bundle_nosku['guards'] = []
        res_nosku = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle_nosku),
        )
        self.assertEqual(res_nosku['stages'][5]['status'], 'NOT_STARTED')

        # Auto-action ENABLED, min_price < break-even floor, unknown status -> BLOCKED
        for guard_patch, expected_blocker in (
            ({'auto_action_enabled': 'ENABLED'}, 'ozon_auto_action_not_disabled'),
            ({'min_price_for_auto_actions_enabled': False}, 'ozon_min_price_auto_action_guard_disabled'),
            ({'min_price': '60.00'}, 'ozon_min_price_below_break_even_floor'),
            ({'min_price': '120.00', 'price': '100.00'}, 'ozon_min_price_exceeds_price'),
            ({'status': 'unknown'}, 'ozon_price_guard_outcome_unknown'),
            ({'status': 'failed_rejected', 'error': 'ozon_write_rejected'}, 'ozon_price_guard_failed'),
        ):
            with self.subTest(expected_blocker=expected_blocker):
                b = _make_ready_readers()
                b['guards'][0].update(guard_patch)
                r = cockpit.evaluate_m1_cockpit(
                    declared_certs=['HS_CODE', 'RU_LABELING'],
                    readers=_to_reader_fns(b),
                )
                self.assertEqual(r['stages'][5]['status'], 'BLOCKED')
                self.assertIn(expected_blocker, r['stages'][5]['blockers'])

        # Currency mismatch alone -> HOLD
        b_cur = _make_ready_readers()
        b_cur['guards'][0]['currency_code'] = 'RUB'
        r_cur = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(b_cur),
        )
        self.assertEqual(r_cur['stages'][5]['status'], 'HOLD')
        self.assertEqual(r_cur['stages'][5]['blockers'], ['ozon_price_guard_currency_mismatch'])

        # Currency mismatch MUST NOT downgrade hard BLOCKED safety violations to HOLD
        for hard_patch, expected_hard in (
            ({'auto_action_enabled': 'ENABLED', 'currency_code': 'USD'}, 'ozon_auto_action_not_disabled'),
            ({'min_price_for_auto_actions_enabled': False, 'currency_code': 'USD'}, 'ozon_min_price_auto_action_guard_disabled'),
            ({'min_price': '0', 'currency_code': 'USD'}, 'ozon_min_price_missing_or_non_positive'),
            ({'min_price': '150.00', 'price': '100.00', 'currency_code': 'USD'}, 'ozon_min_price_exceeds_price'),
        ):
            with self.subTest(expected_hard=expected_hard):
                b_hard = _make_ready_readers()
                b_hard['guards'][0].update(hard_patch)
                r_hard = cockpit.evaluate_m1_cockpit(
                    declared_certs=['HS_CODE', 'RU_LABELING'],
                    readers=_to_reader_fns(b_hard),
                )
                self.assertEqual(r_hard['stages'][5]['status'], 'BLOCKED')
                self.assertEqual(r_hard['overall_status'], 'BLOCKED')
                self.assertIn(expected_hard, r_hard['stages'][5]['blockers'])
                self.assertIn('ozon_price_guard_currency_mismatch', r_hard['stages'][5]['blockers'])

    def test_stage_7_real_case_rejects_synthetic_only_and_detects_non_positive_or_tamper(self):
        # Real case with ONLY synthetic reconciliation MUST HOLD (never READY!)
        bundle = _make_ready_readers(case_synthetic=False, reconciliation_live=False)
        bundle['accrual_state']['accrual_snapshot'] = None
        res_synth_only = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle),
        )
        s7 = res_synth_only['stages'][6]
        self.assertEqual(s7['status'], 'HOLD')
        self.assertIn('synthetic_reconciliation_only_no_live_proof', s7['blockers'])
        self.assertFalse(s7['meta']['live_verified'])

        # Synthetic case CAN reach READY_FOR_M1 with synthetic reconciliation, transparently tagged
        bundle_syn = _make_ready_readers(case_synthetic=True, reconciliation_live=False)
        res_syn_ok = cockpit.evaluate_m1_cockpit(
            include_synthetic=True,
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(bundle_syn),
        )
        self.assertEqual(res_syn_ok['overall_status'], 'READY_FOR_M1')
        self.assertEqual(res_syn_ok['stages'][6]['status'], 'READY')
        self.assertEqual(res_syn_ok['stages'][6]['meta']['reconciliation_mode'], 'synthetic')
        self.assertFalse(res_syn_ok['stages'][6]['meta']['live_verified'])

        # Tampered accrual snapshot -> BLOCKED
        b_tamper = _make_ready_readers()
        b_tamper['accrual_state']['accrual_integrity_error'] = 'accrual_snapshot_integrity_failed'
        r_tamper = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(b_tamper),
        )
        self.assertEqual(r_tamper['stages'][6]['status'], 'BLOCKED')
        self.assertIn('accrual_snapshot_integrity_failed', r_tamper['stages'][6]['blockers'])

        # Non-positive reconciled contribution -> BLOCKED
        b_loss = _make_ready_readers()
        b_loss['accrual_state']['live_reconciliation']['summary_by_currency'][0]['allocated_contribution'] = '-12.50'
        r_loss = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(b_loss),
        )
        self.assertEqual(r_loss['stages'][6]['status'], 'BLOCKED')
        self.assertIn('reconciled_net_contribution_non_positive', r_loss['stages'][6]['blockers'])

        # Missing 2026 Ozon accrual sync snapshot -> HOLD
        b_noacc = _make_ready_readers()
        b_noacc['accrual_state']['accrual_snapshot'] = None
        r_noacc = cockpit.evaluate_m1_cockpit(
            declared_certs=['HS_CODE', 'RU_LABELING'],
            readers=_to_reader_fns(b_noacc),
        )
        self.assertEqual(r_noacc['stages'][6]['status'], 'HOLD')
        self.assertIn('ozon_2026_accrual_sync_missing', r_noacc['stages'][6]['blockers'])

    def test_non_ozon_global_market_routes_and_compliance(self):
        bundle = _make_ready_readers(
            platform='amazon',
            market='DE',
            store_ref='amz-eu-store',
            sku='AMZ-SYN-01',
        )
        bundle['accrual_state']['accrual_snapshot'] = None  # Non-Ozon does not require Ozon 2026 accrual snapshot
        res = cockpit.evaluate_m1_cockpit(
            market_id='amazon_eu',
            fulfillment_mode='FBA',
            entity_type='cross_border',
            declared_certs=['EU_VAT', 'EPR_PACKAGING', 'GPSR_EU_RP'],
            readers=_to_reader_fns(bundle),
        )
        self.assertEqual(res['market_id'], 'amazon_eu')
        self.assertEqual(res['fulfillment_mode'], 'FBA')
        self.assertEqual(res['stages'][2]['nav_tab'], 'platforms')
        self.assertEqual(res['stages'][2]['status'], 'READY')
        # Non-Ozon stage 6 explicitly holds for platform-specific price guard review
        self.assertEqual(res['stages'][5]['status'], 'HOLD')
        self.assertIn('price_floor_guard_platform_specific_review_required', res['stages'][5]['blockers'])
        # Non-Ozon stage 7 reaches READY directly from reconciled settlement
        self.assertEqual(res['stages'][6]['status'], 'READY')
        for stage in res['stages']:
            self.assertIn(stage['nav_tab'], self.valid_tabs)

    def test_mcp_tool_specs_definitions_annotations_and_input_validation(self):
        self.assertEqual(cockpit.READ_ONLY, frozenset({'commerce_m1_trial_cockpit_get'}))
        self.assertEqual(len(cockpit.TOOL_SPECS), 1)
        spec = cockpit.TOOL_SPECS[0]
        self.assertEqual(spec['name'], 'commerce_m1_trial_cockpit_get')
        self.assertEqual(
            cockpit.MCP_ANNOTATIONS['commerce_m1_trial_cockpit_get'],
            {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
        )
        self.assertEqual(spec['annotations'], cockpit.MCP_ANNOTATIONS['commerce_m1_trial_cockpit_get'])
        self.assertFalse(spec['inputSchema']['additionalProperties'])

        defs_raw = cockpit.definitions()
        self.assertEqual(len(defs_raw), 1)
        self.assertEqual(defs_raw[0][0], 'commerce_m1_trial_cockpit_get')
        defs_wrapped = cockpit.definitions(
            schema=lambda props, req: {'type': 'object', 'properties': props, 'required': req, 'additionalProperties': False}
        )
        self.assertEqual(defs_wrapped[0][0], 'commerce_m1_trial_cockpit_get')

        with tempfile.TemporaryDirectory() as tmp:
            app = Commerce(Path(tmp))
            try:
                adapter = cockpit.M1TrialCockpit(app)
                via_adapter = adapter.invoke('commerce_m1_trial_cockpit_get', {'market_id': 'ozon_ru'})
                self.assertEqual(via_adapter['overall_status'], 'NO_CANDIDATE')
                self.assertEqual(adapter.get(market_id='ozon_ru'), via_adapter)

                with self.assertRaisesRegex(ValueError, 'unknown_m1_cockpit_tool'):
                    cockpit.invoke(app, 'commerce_other_tool', {})
                with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
                    cockpit.invoke(app, 'commerce_m1_trial_cockpit_get', {'unexpected': True})
                with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
                    cockpit.invoke(app, 'commerce_m1_trial_cockpit_get', 'not-a-dict')  # type: ignore[arg-type]
                with self.assertRaisesRegex(ValueError, 'm1_cockpit_invalid_include_synthetic'):
                    cockpit.invoke(app, 'commerce_m1_trial_cockpit_get', {'include_synthetic': 'yes'})
                with self.assertRaisesRegex(ValueError, 'm1_cockpit_invalid_case_id'):
                    cockpit.invoke(app, 'commerce_m1_trial_cockpit_get', {'case_id': 'bad\nid'})
                with self.assertRaisesRegex(ValueError, 'unknown_market_id'):
                    cockpit.invoke(app, 'commerce_m1_trial_cockpit_get', {'market_id': 'unknown_xx'})
                # Upfront validation must reject invalid fulfillment_mode/entity_type/declared_certs even on NO_CANDIDATE
                with self.assertRaisesRegex(ValueError, 'unsupported_fulfillment_mode:TOTALLY_BOGUS'):
                    cockpit.invoke(app, 'commerce_m1_trial_cockpit_get', {'market_id': 'ozon_ru', 'fulfillment_mode': 'TOTALLY_BOGUS'})
                with self.assertRaisesRegex(ValueError, 'market_invalid_entity_type'):
                    cockpit.invoke(app, 'commerce_m1_trial_cockpit_get', {'market_id': 'ozon_ru', 'entity_type': 'bogus_entity'})
                with self.assertRaisesRegex(ValueError, 'market_invalid_declared_certs'):
                    cockpit.invoke(app, 'commerce_m1_trial_cockpit_get', {'market_id': 'ozon_ru', 'declared_certs': 'HS_CODE'})  # type: ignore[dict-item]
                with self.assertRaisesRegex(ValueError, 'market_invalid_declared_certs'):
                    cockpit.invoke(app, 'commerce_m1_trial_cockpit_get', {'market_id': 'ozon_ru', 'declared_certs': ['bad cert!']})
            finally:
                app.autonomy.stop()


class M1TrialCockpitRealCommerceIntegrationTests(unittest.TestCase):
    """End-to-end tests against a real isolated Commerce(temp_dir) SQLite ledger."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Commerce(Path(self.tmp.name))
        self.app.live.configure({
            'ozon_client_id': '123456',
            'ozon_api_key': SYNTH_API_KEY,
            'fulfillment_modes': ['OGL'],
        })
        self.cfg = self.app.live.config()
        for kind in ('orders', 'stock'):
            self.app.live._publish(self.cfg['connection_id'], kind, live_batch(kind), self.cfg, False)
        self.case = self.app.organization.import_inventory()['cases'][0]
        self.cid = self.case['id']
        self.sku = self.case['scope']['sku']
        self.pid = self.case['scope']['product_id']
        self.target = {'case_id': self.cid, 'platform': 'ozon', 'store_ref': 'ozon-live', 'market': 'RU'}
        self.observed = _stamp()

    def tearDown(self):
        self.app.listing_submissions.stop()
        self.app.agent_runtime.stop()
        self.app.autonomy.stop()
        self.tmp.cleanup()

    def _ev_call(self, op: str, **args):
        return self.app.invoke('commerce_product_evidence_' + op, {'case_id': self.cid, **args}, 'test')

    def _source_payload(self, **extra) -> dict:
        return {
            'kind': 'supplier',
            'platform': '1688',
            'market': 'RU',
            'merchant': 'Synthetic Supplier A',
            'label': 'Synthetic Supplier Offer',
            'url': 'https://detail.1688.com/offer/123456.html',
            'model': 'M1',
            'variant': 'Standard',
            'observed_at': self.observed,
            'valid_until': '',
            'review_state': 'checked',
            'verification_note': 'Synthetic verified',
            'rights_status': 'reference_only',
            'rights_evidence': '',
            'notes': 'Synthetic fixture',
            'quote_ids': [],
            'images': [],
            'metrics': {},
            'archived': False,
            **extra,
        }

    def _archive_competitor(self, n: int) -> None:
        img_url = f'https://example.com/comp/{n}.webp'
        dossier = self._ev_call('get')
        entry = self._ev_call(
            'source_save',
            entry_id='',
            payload=self._source_payload(
                kind='competitor',
                platform='other',
                market='RU',
                merchant=f'Synthetic Merchant {n}',
                url=f'https://example.com/competitor/{n}',
                label=f'Synthetic Competitor {n}',
                images=[{'url': img_url, 'media_id': '', 'label': 'Original', 'role': 'original'}],
                metrics={'price': 100, 'currency': 'CNY', 'sales_units': 15, 'window_days': 28, 'price_units': 1},
            ),
            expected_revision=0,
            expected_dossier_sha256=dossier['dossier_sha256'],
            idempotency_key=f'comp-{n}',
            actor='Synthetic Tester',
        )['entry']
        raw = b'RIFF' + (100).to_bytes(4, 'little') + b'WEBP' + b'VP8 ' + f'syn-comp-{n}'.encode()
        begin = self._ev_call(
            'upload_begin',
            entry_id=entry['id'],
            expected_entry_sha256=entry['sha256'],
            filename=f'comp-{n}.webp',
            size=len(raw),
            sha256=hashlib.sha256(raw).hexdigest(),
            source_url=img_url,
            role='original',
            actor='Synthetic Tester',
        )
        self._ev_call('upload_chunk', upload_id=begin['upload_id'], index=0, content_base64=base64.b64encode(raw).decode())
        with patch.object(self.app.creative, 'probe', return_value={'width': 100, 'height': 100, 'duration_seconds': 0, 'has_audio': False}):
            self._ev_call('upload_finish', upload_id=begin['upload_id'])

    def _seed_stages_1_to_4(self) -> None:
        # Research + currency + formal written quote + measured packaging + positive economics
        rec = research_template('ozon')['record']
        rec.update(
            market='RU',
            language='en',
            source_url='https://example.com/item',
            captured_at=live_now(),
            raw_excerpt='Synthetic item.',
            category_rules_url='https://example.com/rules',
            category_rules_checked=True,
        )
        for field in rec['fields'].values():
            field.update(original='Synthetic item.', zh='合成商品。', reviewed=True, locator='p1')
        self.app.organization.record(
            self.cid,
            'research',
            {'record': rec, 'sku': self.sku, 'row_key': self.case['scope']['row_key']},
            'res-1',
        )
        self.app.organization.set_currency(self.cid, 'CNY')

        ws = self.app.product_workspace
        quote_payload = {
            'supplier': 'Synthetic Primary Factory',
            'currency': 'CNY',
            'purchase_cost': 30,
            'lead_time_days': 14,
            'moq': 1,
            'source_ref': 'synthetic:formal-quote',
            'valid_until': _stamp(7),
            'packaging': {'length_cm': 10, 'width_cm': 8, 'height_cm': 5, 'weight_kg': 0.2, 'units_per_pack': 1},
        }
        q = ws.supply.save(self.cid, 'ready-quote', quote_payload, 0, ws.get(self.cid)['source_sha256'], 'save-q1')
        ws.supply.select(self.cid, 'ready-quote', q['sha256'], ws.get(self.cid)['source_sha256'], 'select-q1')
        ws.supply.save(
            self.cid,
            'alt-quote',
            dict(quote_payload, supplier='Synthetic Backup Factory', purchase_cost=34, source_ref='synthetic:alt-quote'),
            0,
            ws.get(self.cid)['source_sha256'],
            'save-q2',
        )

        econ = {
            'currency': 'CNY',
            'price': 100,
            'purchase_cost': 30,
            'domestic_shipping': 2,
            'packaging': 1,
            'fulfillment_cost': 10,
            'electronic_fee': 1,
            'commission_rate': 0.1,
            'payment_rate': 0.01,
            'return_rate': 0.02,
            'ad_rate': 0.05,
        }
        self.app.organization.record(self.cid, 'economics', econ, 'econ-1')

        # 2 independent verified competitors with original images
        self._archive_competitor(1)
        self._archive_competitor(2)

        # Proposal + trial cost documents (including measured packaging matching units_per_pack=1)
        self._ev_call(
            'proposal_save',
            payload={
                'customer_need': 'Desk organization',
                'selection_reason': 'Synthetic trial candidate',
                'differentiation': 'Compact design',
                'risks': 'Standard logistics',
                'currency': 'CNY',
                'trial_quantity': 10,
                'trial_budget': 2000,
                'max_loss': 200,
                'min_contribution_rate': 0.1,
                'conditions': 'Synthetic test conditions',
            },
            expected_revision=0,
            expected_dossier_sha256=self._ev_call('get')['dossier_sha256'],
            idempotency_key='prop-1',
            actor='Synthetic Tester',
        )
        common = {
            'currency': 'CNY',
            'quantity': 10,
            'scope': self._ev_call('get')['trial_cost']['scope'],
            'quote_sha256': q['sha256'],
        }
        for topic, values in (
            ('shipping', {**MEASURED_PACKAGING, 'direct': 12, 'pack': 1, 'other': 0}),
            ('fx', {'from_currency': 'CNY', 'rate': 1}),
            ('fees', {'percent': 20, 'fixed': 1, 'min_price': 1, 'max_price': 250}),
            ('returns', {'percent': 0, 'loss': 0}),
        ):
            self._ev_call(
                'source_save',
                entry_id='',
                payload=self._source_payload(
                    kind='document',
                    platform='other',
                    label=COST_TITLES[topic],
                    url=f'https://example.com/doc/{topic}',
                    valid_until=_stamp(7),
                    cost_basis={**common, 'topic': topic, **values},
                ),
                expected_revision=0,
                expected_dossier_sha256=self._ev_call('get')['dossier_sha256'],
                idempotency_key=f'doc-{topic}',
                actor='Synthetic Tester',
            )

        # Delivery content + creative asset + delivery review + listing plan + owner sign-off
        doc = self.app.business.template('listing')['document']
        doc.update(
            synthetic=False,
            scope={'platform': 'ozon', 'store_ref': self.cfg['connection_id'], 'subject_ref': self.cid},
        )
        for row in doc['records']:
            if row['key'] == 'price':
                row['value'] = '100.00'
            if row['key'] == 'currency':
                row['value'] = 'CNY'
        src = self.app.business.import_source(doc, 'listing-facts')
        w = ws.get(self.cid)
        saved = ws.save(
            self.cid,
            'content',
            {'source_id': src['source_id'], 'fields': {r['key']: r['value'] for r in doc['records']}},
            0,
            w['source_sha256'],
        )
        ws.submit_content(self.cid, saved['revision'], w['source_sha256'])
        proj = self.app.creative.create({'product': {'name': 'Synthetic item', 'verified_facts': []}}, 'proj-1')
        img_path = Path(self.tmp.name) / 'sample.png'
        img_path.write_bytes(b'\x89PNG\r\n\x1a\nSYNTHETIC-IMG')
        asset = self.app.creative.register(
            proj['id'], 'product_image', img_path, {'source_ref': 'synthetic:img', 'usage_scope': 'synthetic_only'}
        )
        self.app.organization.deliver(self.cid, proj['id'], [asset['id']], 'deliv-img')
        dview = self.app.invoke('commerce_workspace_delivery_get', {'case_id': self.cid}, 'test')
        self.app.invoke(
            'commerce_workspace_delivery_record',
            {
                'case_id': self.cid,
                'expected_package_sha256': dview['package_sha256'],
                'expected_source_sha256': dview['source_sha256'],
                'expected_review_sha256': '',
                'checks': {
                    k: {'status': 'confirmed', 'source_ref': f'synthetic:{k}', 'note': 'Synthetic'}
                    for k in ('facts', 'translation', 'media_rights', 'platform_rules')
                },
                'decision': 'reviewed',
                'confirmed': True,
                'idempotency_key': 'deliv-rev',
            },
            'test',
        )

        seed_listing_schema(self.app, self.app.listing_schema.connection(self.app.live.config()))
        seed_submission_metadata(self.app)
        plan = self.app.listings.get(**self.target)
        payload = copy.deepcopy(plan['payload'])
        payload.update(language='ru', fulfillment='OGL synthetic', rules_ref='synthetic:rules')
        payload['fields']['category_id'] = '10'
        payload['fields']['sku'] = self.sku
        payload['ozon'] = {
            'type_id': 20,
            'attributes': [
                {'id': 101, 'values': [{'dictionary_value_id': 8, 'value': 'Synthetic brand'}], 'source_ref': 'synthetic:brand'},
                {'id': 102, 'values': [{'dictionary_value_id': 0, 'value': '3'}], 'source_ref': 'synthetic:count'},
                {'id': 8229, 'values': [{'dictionary_value_id': 20, 'value': 'Synthetic type'}], 'source_ref': 'synthetic:type'},
                {'id': 4191, 'values': [{'dictionary_value_id': 0, 'value': payload['fields']['description']}], 'source_ref': 'synthetic:desc'},
            ],
            'publication': {
                'depth': 100,
                'width': 80,
                'height': 50,
                'dimension_unit': 'mm',
                'weight': 200,
                'weight_unit': 'g',
                'vat': '0.22',
                'source_ref': 'synthetic:pkg',
                'vat_source_ref': 'synthetic:tax',
                'description_attribute_id': 4191,
            },
        }
        self.app.listings.save(
            **self.target,
            payload=payload,
            expected_revision=plan['revision'],
            expected_source_sha256=plan['source_sha256'],
        )
        oview = self.app.invoke('commerce_owner_review_get', self.target, 'test')
        self.app.invoke(
            'commerce_owner_review_record',
            {
                **self.target,
                'expected_binding_sha256': oview['binding_sha256'],
                'expected_review_sha256': oview['review_sha256'],
                'checks': {
                    k: {'status': 'confirmed', 'source_ref': f'synthetic:{k}', 'note': 'Synthetic sign-off'}
                    for k in oview['requirements']
                },
                'decision': 'owner_confirmed',
                'reviewer': 'Synthetic Responsible Owner',
                'confirmed': True,
                'idempotency_key': 'owner-sign-1',
            },
            'test',
        )

    def _upsert_cert(
        self,
        cert_type: str,
        certificate_ref: str,
        *,
        issued_at: str,
        expires_at: str | None = None,
        revoked: bool = False,
        revocation_reason: str | None = None,
        expected_record_sha256: str | None = None,
        idem_key: str,
    ) -> dict:
        args: dict = {
            'sku': self.sku,
            'market_id': 'ozon_ru',
            'cert_type': cert_type,
            'certificate_ref': certificate_ref,
            'evidence_sha256': SHA_A,
            'issuer': 'Synthetic Compliance Authority',
            'issued_at': issued_at,
            'confirmed': True,
            'idempotency_key': idem_key,
            'actor': 'Synthetic Compliance Officer',
        }
        if expires_at is not None:
            args['expires_at'] = expires_at
        if revoked:
            args['revoked'] = True
            args['revocation_reason'] = revocation_reason or 'Synthetic revocation'
        if expected_record_sha256 is not None:
            args['expected_record_sha256'] = expected_record_sha256
        return self.app.invoke('commerce_compliance_vault_upsert', args, 'test')

    def test_full_real_commerce_progression_blocked_to_ready_and_zero_writes(self):
        self._seed_stages_1_to_4()

        # Before seeding ComplianceVault: Stage 3 MUST BLOCK even if declared_certs are passed!
        unseeded = cockpit.evaluate_m1_cockpit(
            self.app,
            market_id='ozon_ru',
            declared_certs=['HS_CODE', 'RU_LABELING'],
        )
        self.assertEqual(unseeded['overall_status'], 'BLOCKED')
        self.assertEqual(unseeded['stages'][2]['status'], 'BLOCKED')
        self.assertIn('missing_cert:HS_CODE', unseeded['stages'][2]['blockers'])
        self.assertIn('missing_cert:RU_LABELING', unseeded['stages'][2]['blockers'])
        self.assertEqual(unseeded['stages'][2]['meta']['compliance_source'], 'compliance_vault')
        self.assertEqual(unseeded['stages'][2]['meta']['compliance_vault_status'], 'BLOCKED')
        self.assertEqual(unseeded['next_action']['stage_id'], 'economics_and_compliance')

        # Expired HS_CODE + not-yet-effective RU_LABELING -> Stage 3 BLOCKED with exact vault reasons
        hs_exp = self._upsert_cert(
            'HS_CODE',
            '85044095',
            issued_at=_date_str(-90),
            expires_at=_date_str(-1),
            idem_key='cert-hs-expired',
        )['item']
        ru_future = self._upsert_cert(
            'RU_LABELING',
            'RU-LBL-SYN-001',
            issued_at=_date_str(15),
            expires_at=_date_str(365),
            idem_key='cert-ru-future',
        )['item']
        exp_view = cockpit.evaluate_m1_cockpit(self.app, market_id='ozon_ru')
        self.assertEqual(exp_view['overall_status'], 'BLOCKED')
        self.assertEqual(exp_view['stages'][2]['status'], 'BLOCKED')
        self.assertIn('expired_cert:HS_CODE', exp_view['stages'][2]['blockers'])
        self.assertIn('not_yet_effective_cert:RU_LABELING', exp_view['stages'][2]['blockers'])

        # Revoked RU_LABELING -> Stage 3 BLOCKED with revoked_cert:RU_LABELING
        ru_rev = self._upsert_cert(
            'RU_LABELING',
            'RU-LBL-SYN-001',
            issued_at=_date_str(-10),
            expires_at=_date_str(180),
            revoked=True,
            revocation_reason='Synthetic label template revoked',
            expected_record_sha256=ru_future['record_sha256'],
            idem_key='cert-ru-revoked',
        )['item']
        rev_view = cockpit.evaluate_m1_cockpit(self.app, market_id='ozon_ru')
        self.assertEqual(rev_view['overall_status'], 'BLOCKED')
        self.assertEqual(rev_view['stages'][2]['status'], 'BLOCKED')
        self.assertIn('revoked_cert:RU_LABELING', rev_view['stages'][2]['blockers'])
        self.assertIn('expired_cert:HS_CODE', rev_view['stages'][2]['blockers'])

        # Valid HS_CODE + expiring_soon (10d) RU_LABELING -> Stage 3 HOLD warning (NOT READY!)
        self._upsert_cert(
            'HS_CODE',
            '85044095',
            issued_at=_date_str(-10),
            expires_at=_date_str(180),
            expected_record_sha256=hs_exp['record_sha256'],
            idem_key='cert-hs-active',
        )
        ru_soon = self._upsert_cert(
            'RU_LABELING',
            'RU-LBL-SYN-002',
            issued_at=_date_str(-10),
            expires_at=_date_str(10),
            expected_record_sha256=ru_rev['record_sha256'],
            idem_key='cert-ru-expiring-soon',
        )['item']
        soon_view = cockpit.evaluate_m1_cockpit(self.app, market_id='ozon_ru')
        self.assertEqual(soon_view['overall_status'], 'IN_PROGRESS')
        self.assertEqual(soon_view['stages'][2]['status'], 'HOLD')
        self.assertIn('expiring_within_30d:RU_LABELING:10d', soon_view['stages'][2]['blockers'])
        self.assertEqual(soon_view['stages'][2]['meta']['compliance_vault_status'], 'PASS')

        # Renew RU_LABELING beyond 30d window -> Stage 3 flips to READY via ComplianceVault alone!
        self._upsert_cert(
            'RU_LABELING',
            'RU-LBL-SYN-003',
            issued_at=_date_str(-10),
            expires_at=_date_str(180),
            expected_record_sha256=ru_soon['record_sha256'],
            idem_key='cert-ru-active',
        )

        # Mid-flight: Stages 1-4 READY (from ComplianceVault without declared_certs), Stage 5 NOT_STARTED, Stage 6 HOLD, Stage 7 NOT_STARTED
        mid = cockpit.evaluate_m1_cockpit(self.app, market_id='ozon_ru')
        self.assertEqual(mid['case_id'], self.cid)
        self.assertFalse(mid['case_synthetic'])
        self.assertEqual(mid['overall_status'], 'IN_PROGRESS')
        self.assertEqual(mid['completed_stages'], 4)
        self.assertEqual([s['status'] for s in mid['stages'][:4]], ['READY', 'READY', 'READY', 'READY'])
        self.assertEqual(mid['stages'][2]['meta']['compliance_vault_status'], 'PASS')
        self.assertEqual(mid['stages'][2]['meta']['compliance_active_certs'], ['HS_CODE', 'RU_LABELING'])
        self.assertEqual(mid['stages'][4]['status'], 'NOT_STARTED')
        self.assertEqual(mid['stages'][5]['status'], 'HOLD')
        self.assertIn('ozon_price_floor_guard_missing', mid['stages'][5]['blockers'])
        self.assertEqual(mid['stages'][6]['status'], 'NOT_STARTED')
        self.assertEqual(mid['next_action']['stage_id'], 'listing_submission')

        # Stage 5: Create listing release, probe, prepare, hit real `unknown` submission -> BLOCKED!
        lview = self.app.listings.get(**self.target)
        req = self.app.listing_releases.create(
            **self.target,
            expected_preview_sha256=lview['preview_sha256'],
            note='Synthetic M1 release',
            confirmed=True,
            idempotency_key='rel-1',
        )
        rid = req['id']
        self.app.listing_releases.review(rid, '', 'acknowledged', 'Synthetic ack', True, 'ack-1')

        remote = {
            'id': int(self.pid),
            'offer_id': self.sku,
            'name': 'Original synthetic title',
            'price': '90.00',
            'currency_code': 'CNY',
            'old_price': '0',
            'statuses': {'is_created': True, 'is_failed': False},
        }
        attrs = {
            'id': int(self.pid),
            'offer_id': self.sku,
            'description_category_id': 10,
            'type_id': 20,
            'barcode': 'SYN-BAR',
            'attributes': [{'attribute_id': 999, 'complex_id': 0, 'values': [{'dictionary_value_id': 0, 'value': 'Optional'}]}],
            'complex_attributes': [],
        }
        urls = ['https://example.com/orig.jpg']

        def fake_listing_reader(path, body, *args):
            if path == PRODUCT_PATH:
                raw = {'items': [copy.deepcopy(remote)]}
            elif path == ATTR_PATH:
                raw = {'result': [copy.deepcopy(attrs)]}
            elif path == PHOTO_READ_PATH:
                raw = {'items': [{'product_id': int(self.pid), 'primary_photo': urls[:1], 'photo': urls[1:], 'color_photo': [], 'photo_360': [], 'errors': []}]}
            elif path == IMPORT_PATH:
                raw = {'result': {'items': [{'offer_id': self.sku, 'product_id': int(self.pid), 'status': 'imported', 'errors': []}]}}
            else:
                raise AssertionError(f'unexpected path {path}')
            return raw, SHA_B

        self.app.listing_submissions.reader = fake_listing_reader
        self.app.listing_releases.reader = fake_listing_reader

        def unknown_writer(body, *args):
            item = body['items'][0]
            remote.update(name=item['name'], price=item['price'], currency_code=item['currency_code'])
            urls[:] = item['images']
            attrs.update(
                attributes=copy.deepcopy(item['attributes']),
                **{k: item[k] for k in ('depth', 'width', 'height', 'weight', 'dimension_unit', 'weight_unit')},
            )
            raise ValueError('ozon_write_outcome_unknown')

        self.app.listing_submissions.writer = unknown_writer
        self.app.listing_submissions.probe(rid)
        self.app.listing_submissions.thread.join(5)
        sv = self.app.listing_submissions.get(rid)
        self.assertTrue(sv['ready_to_prepare'], sv)
        sub_plan = self.app.listing_submissions.prepare(rid, sv['request_sha256'], sv['before']['sha256'], 'prep-1')['plan']
        self.app.invoke(
            'commerce_listing_submission_submit',
            {
                'plan_id': sub_plan['id'],
                'expected_event_sha256': sub_plan['event_sha256'],
                'idempotency_key': 'sub-unknown',
                'expected_plan_sha256': sub_plan['sha256'],
                'operator': 'Synthetic Operator',
                'confirmed': True,
            },
            'test',
        )
        self.app.listing_submissions.thread.join(5)

        blocked_view = cockpit.evaluate_m1_cockpit(
            self.app,
            market_id='ozon_ru',
            declared_certs=['HS_CODE', 'RU_LABELING'],
        )
        self.assertEqual(blocked_view['overall_status'], 'BLOCKED')
        self.assertEqual(blocked_view['stages'][4]['status'], 'BLOCKED')
        self.assertIn('listing_submission_outcome_unknown', blocked_view['stages'][4]['blockers'])
        self.assertEqual(blocked_view['next_action']['stage_id'], 'listing_submission')

        # Recover unknown submission via bind + refresh + post-readback probe + owner finish -> READY
        rel_head = self.app.listing_releases.get(**self.target)['request']
        self.app.listing_releases.bind(rid, rel_head['event_sha256'], '999', 'Synthetic task ref', True, 'bind-999')
        rel_head = self.app.listing_releases.get(**self.target)['request']
        self.app.listing_releases.refresh(rid, rel_head['event_sha256'], 'refresh-999')
        self.app.listing_releases.thread.join(5)
        self.app.listing_submissions.probe(rid)
        self.app.listing_submissions.thread.join(5)
        sv2 = self.app.listing_submissions.get(rid)
        self.assertTrue(sv2['resolution_evidence_ready'], sv2)
        self.app.listing_submissions.finish(
            sub_plan['id'],
            sv2['plan']['event_sha256'],
            'finish-1',
            sv2['before']['sha256'],
            sv2['release_event_sha256'],
            'Synthetic Owner',
            'synthetic:platform-check',
            'Synthetic owner verified card on platform',
            True,
        )

        # Stage 6 connection scoping: an accepted lock from a DIFFERENT Ozon connection must NOT satisfy Stage 6!
        foreign_doc = json.dumps({
            'body': {'prices': [{'offer_id': self.sku, 'price': '100.00', 'min_price': '85.00', 'currency_code': 'CNY', 'auto_action_enabled': 'DISABLED', 'min_price_for_auto_actions_enabled': True}]},
            'response_sha256': SHA_C,
        })
        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO ozon_price_guards(id, idempotency_key, connection, offer_id, request_sha256, status, document, created_at, updated_at) '
                'VALUES (?,?,?,?,?,?,?,?,?)',
                ('foreign-guard-1', 'idem-foreign-1', 'foreign-switched-ozon-conn', self.sku, SHA_C, 'accepted', foreign_doc, self.observed, self.observed),
            )
        foreign_guard_view = cockpit.evaluate_m1_cockpit(
            self.app,
            market_id='ozon_ru',
            declared_certs=['HS_CODE', 'RU_LABELING'],
        )
        self.assertEqual(foreign_guard_view['stages'][5]['status'], 'HOLD')
        self.assertIn('ozon_price_floor_guard_missing', foreign_guard_view['stages'][5]['blockers'])
        self.assertEqual(cockpit._default_get_price_guards(self.app, [self.sku]), [])

        # Stage 6: Lock anti-auto-action price floor above break-even floor in matching currency (CNY)
        self.app.ozon_finance_guard.writer = lambda body, cid, key: (
            {'result': [{'offer_id': self.sku, 'updated': True, 'errors': []}]},
            SHA_D,
        )
        self.app.invoke(
            'commerce_ozon_price_guard_lock',
            {
                'offer_id': self.sku,
                'price': '100.00',
                'min_price': '85.00',
                'currency_code': 'CNY',
                'operator': 'Synthetic Owner',
                'confirmed': True,
                'idempotency_key': 'lock-m1-sku',
            },
            'test',
        )

        # Stage 7a: Confirm a synthetic settlement batch on this REAL case -> MUST stay HOLD!
        order_csv = f'order_id,line_id,sku,order_date,quantity,unit_price,currency\nSYN-FAKE-1,1,{self.sku},2026-12-01,1,100.00,CNY\n'
        ord_prev = self.app.invoke(
            'commerce_order_import_preview',
            {
                'filename': 'syn-orders.csv',
                'content': order_csv,
                'scope': {'platform': 'ozon', 'store_ref': 'ozon-live', 'market': 'RU'},
                'synthetic': True,
                'field_mapping': {k: k for k in ('order_id', 'line_id', 'sku', 'order_date', 'quantity', 'unit_price', 'currency')},
                'idempotency_key': 'syn-ord-p',
            },
            'test',
        )
        self.app.invoke(
            'commerce_order_import_confirm',
            {'batch_id': ord_prev['id'], 'expected_sha256': ord_prev['sha256'], 'confirmed': True, 'idempotency_key': 'syn-ord-c'},
            'test',
        )
        syn_set_csv = (
            'entry_id,order_id,line_id,category,occurred_at,amount,currency,document_ref,description\n'
            'SE1,SYN-FAKE-1,1,sale,2026-12-01,100.00,CNY,D1,Sale\n'
            'SE2,SYN-FAKE-1,1,commission,2026-12-01,-10.00,CNY,D1,Comm\n'
            'SE3,SYN-FAKE-1,1,fulfillment,2026-12-01,-10.00,CNY,D1,Ship\n'
            'SE4,SYN-FAKE-1,1,purchase,2026-12-01,-30.00,CNY,P1,Buy\n'
            'SE5,SYN-FAKE-1,1,inbound_shipping,2026-12-01,-5.00,CNY,S1,In\n'
            'SE6,SYN-FAKE-1,1,advertising,2026-12-01,0.00,CNY,A1,Ad\n'
            'SE7,SYN-FAKE-1,1,payout,2026-12-05,80.00,CNY,PAY1,Bank\n'
        )
        syn_prev = self.app.invoke(
            'commerce_settlement_preview',
            {
                'filename': 'syn-set.csv',
                'content': syn_set_csv,
                'scope': {'platform': 'ozon', 'store_ref': 'ozon-live', 'market': 'RU'},
                'synthetic': True,
                'field_mapping': {k: k for k in ('entry_id', 'order_id', 'line_id', 'category', 'occurred_at', 'amount', 'currency', 'document_ref', 'description')},
                'idempotency_key': 'syn-set-p',
            },
            'test',
        )
        self.app.invoke(
            'commerce_settlement_confirm',
            {'batch_id': syn_prev['id'], 'expected_sha256': syn_prev['sha256'], 'confirmed': True, 'idempotency_key': 'syn-set-c'},
            'test',
        )

        synth_guard_view = cockpit.evaluate_m1_cockpit(
            self.app,
            market_id='ozon_ru',
            declared_certs=['HS_CODE', 'RU_LABELING'],
        )
        self.assertEqual(synth_guard_view['completed_stages'], 6)
        self.assertEqual(synth_guard_view['overall_status'], 'IN_PROGRESS')
        self.assertEqual(synth_guard_view['stages'][6]['status'], 'HOLD')
        self.assertIn('synthetic_reconciliation_only_no_live_proof', synth_guard_view['stages'][6]['blockers'])

        # Stage 7b: Sync real 2026 Ozon accruals + confirm real (synthetic=False) live-bridged settlement
        def fake_accrual_reader(path, body, cid, key):
            if path == '/v1/finance/accrual/by-day':
                payload = {
                    'result': {
                        'accruals': [
                            {
                                'accrual_id': 'ACC-M1-1',
                                'posting_number': 'SYN-LIVE-POST-1',
                                'operation_type': 'OperationAgentDeliveredToCustomer',
                                'accrual_date': '2026-12-01T10:00:00Z',
                                'currency_code': 'CNY',
                                'offer_id': self.sku,
                                'amount': '200.00',
                                'services': [
                                    {'name': 'MarketplaceServiceCommission', 'price': '-20.00'},
                                    {'name': 'MarketplaceServiceItemFulfillment', 'price': '-20.00'},
                                ],
                            }
                        ],
                        'last_id': '',
                    }
                }
                return payload, digest(canonical(payload))
            if path == '/v1/finance/accrual/types':
                payload = {'result': [{'type': 'OperationAgentDeliveredToCustomer', 'name': 'Delivered'}]}
                return payload, digest(canonical(payload))
            raise AssertionError(f'unexpected accrual path {path}')

        self.app.ozon_finance_guard.reader = fake_accrual_reader
        self.app.invoke(
            'commerce_ozon_accrual_sync',
            {'date_from': '2026-12-01', 'date_to': '2026-12-10'},
            'test',
        )

        # Publish a live synced order matching our SKU and reconcile real (synthetic=False) settlement
        raw_order = {
            'posting_number': 'SYN-LIVE-POST-1',
            'status': 'delivered',
            'in_process_at': '2026-12-01T10:00:00+00:00',
            'products': [{'sku': int(self.pid), 'offer_id': self.sku, 'quantity': 2, 'name': 'Synthetic item'}],
            'financial_data': {'products': [{'product_id': int(self.pid), 'price': 100, 'currency_code': 'CNY', 'payout': 160, 'commission_amount': -20}]},
            'delivery_method': {'warehouse_id': 1},
        }
        projected = ozon_reader.order_projection(raw_order, 'OGL')
        orders_doc = {
            'kind': 'orders',
            'records': [projected],
            'evidence': [{'endpoint': ozon_reader.ENDPOINTS['OGL'], 'response_sha256': SHA_A, 'received_at': '2026-12-01T12:00:00+00:00', 'page': 0, 'count': 1}],
            'observed_at': '2026-12-01T12:00:00+00:00',
            'complete': True,
            'privacy': 'projected_fields_only_no_buyer_identity',
            'coverage_days': 30,
        }
        self.app.live._publish(self.cfg['connection_id'], 'orders', orders_doc, self.cfg, False)

        live_csv = (
            'entry_id,order_id,line_id,category,occurred_at,amount,currency,document_ref,description,settlement_ref\n'
            f'LE1,SYN-LIVE-POST-1,{self.sku},sale,2026-12-01,200.00,CNY,DOC-1,Sale,SET-1\n'
            f'LE2,SYN-LIVE-POST-1,{self.sku},commission,2026-12-01,-20.00,CNY,DOC-1,Comm,SET-1\n'
            f'LE3,SYN-LIVE-POST-1,{self.sku},fulfillment,2026-12-01,-20.00,CNY,DOC-1,Ship,SET-1\n'
            f'LE4,SYN-LIVE-POST-1,{self.sku},purchase,2026-12-01,-60.00,CNY,PO-1,Buy,\n'
            f'LE5,SYN-LIVE-POST-1,{self.sku},inbound_shipping,2026-12-01,-10.00,CNY,IN-1,In,\n'
            f'LE6,SYN-LIVE-POST-1,{self.sku},advertising,2026-12-01,-5.00,CNY,AD-1,Ad,\n'
            f'LE7,SYN-LIVE-POST-1,{self.sku},payout,2026-12-05,160.00,CNY,PAY-1,Bank,SET-1\n'
        )
        live_prev = self.app.invoke(
            'commerce_settlement_preview',
            {
                'scope': {'platform': 'ozon', 'store_ref': 'ozon-live', 'market': 'RU'},
                'synthetic': False,
                'content': live_csv,
                'filename': 'live-accruals.csv',
                'field_mapping': {k: k for k in ('entry_id', 'order_id', 'line_id', 'category', 'occurred_at', 'amount', 'currency', 'document_ref', 'description', 'settlement_ref')},
                'idempotency_key': 'live-set-p',
            },
            'test',
        )
        self.app.invoke(
            'commerce_settlement_confirm',
            {'batch_id': live_prev['id'], 'expected_sha256': live_prev['sha256'], 'confirmed': True, 'idempotency_key': 'live-set-c'},
            'test',
        )

        # ZERO DB WRITES PROOF while reading 7/7 READY_FOR_M1 (backed by real ComplianceVault)!
        ver_before, snap_before = _sqlite_snapshot(self.app)
        ready = cockpit.invoke(
            self.app,
            'commerce_m1_trial_cockpit_get',
            {'market_id': 'ozon_ru'},
        )
        ready_repeat = cockpit.M1TrialCockpit(self.app).get(market_id='ozon_ru')
        ver_after, snap_after = _sqlite_snapshot(self.app)
        self.assertEqual(ver_before, ver_after)
        self.assertEqual(snap_before, snap_after)
        self.assertEqual(ready, ready_repeat)

        # Assert full 7/7 READY_FOR_M1 contract + privacy
        self.assertEqual(ready['schema'], 'commerce-m1-trial-cockpit-v1')
        self.assertEqual(ready['overall_status'], 'READY_FOR_M1')
        self.assertEqual(ready['completed_stages'], 7)
        self.assertEqual(ready['total_stages'], 7)
        self.assertIsNone(ready['next_action'])
        self.assertFalse(ready['external_execution_allowed'])
        self.assertFalse(ready['auto_executed'])
        self.assertEqual([s['id'] for s in ready['stages']], EXPECTED_STAGE_IDS)
        valid_tabs = _valid_nav_tabs()
        for stage in ready['stages']:
            self.assertEqual(stage['status'], 'READY', stage)
            self.assertEqual(stage['blockers'], [])
            self.assertRegex(stage['evidence_sha256'] or '', r'^[a-f0-9]{64}$')
            self.assertIn(stage['nav_tab'], valid_tabs)
        self.assertEqual(ready['stages'][2]['meta']['compliance_source'], 'compliance_vault')
        self.assertEqual(ready['stages'][2]['meta']['compliance_vault_status'], 'PASS')
        self.assertEqual(ready['stages'][6]['meta']['reconciliation_mode'], 'live')
        self.assertTrue(ready['stages'][6]['meta']['live_verified'])

        serialized = json.dumps(ready, ensure_ascii=False)
        self.assertNotIn(SYNTH_API_KEY, serialized)
        self.assertNotRegex(serialized, r'/[Uu]sers/[^/]+/')

        # ComplianceVault unavailable or unreadable on real Commerce MUST fail closed (BLOCKED)
        orig_vault = self.app.compliance_vault
        try:
            self.app.compliance_vault = None
            no_vault = cockpit.evaluate_m1_cockpit(self.app, market_id='ozon_ru')
            self.assertEqual(no_vault['overall_status'], 'BLOCKED')
            self.assertEqual(no_vault['stages'][2]['status'], 'BLOCKED')
            self.assertIn('compliance_vault_unavailable', no_vault['stages'][2]['blockers'])
            self.assertEqual(no_vault['stages'][2]['meta']['compliance_vault_status'], 'UNAVAILABLE')
        finally:
            self.app.compliance_vault = orig_vault

        with patch.object(self.app.compliance_vault, 'evaluate_gate', side_effect=RuntimeError('vault_db_locked')):
            broken_vault = cockpit.evaluate_m1_cockpit(self.app, market_id='ozon_ru')
            self.assertEqual(broken_vault['overall_status'], 'BLOCKED')
            self.assertEqual(broken_vault['stages'][2]['status'], 'BLOCKED')
            self.assertIn('compliance_vault_unavailable', broken_vault['stages'][2]['blockers'])

        # Tampering with live_snapshots finance_accruals MUST flip Stage 7 to BLOCKED
        with self.app.core.db() as db:
            db.execute("UPDATE live_snapshots SET payload='{}' WHERE kind='finance_accruals'")
        tampered = cockpit.evaluate_m1_cockpit(self.app, market_id='ozon_ru')
        self.assertEqual(tampered['overall_status'], 'BLOCKED')
        self.assertEqual(tampered['stages'][6]['status'], 'BLOCKED')
        self.assertIn('accrual_snapshot_integrity_failed', tampered['stages'][6]['blockers'])

        # Switching active Ozon connection must immediately hide prior store's price guards
        self.assertEqual(len(cockpit._default_get_price_guards(self.app, [self.sku])), 1)
        self.app.live.configure({'ozon_client_id': '654321'})
        self.assertEqual(cockpit._default_get_price_guards(self.app, [self.sku]), [])

    def test_service_and_mcp_wiring_for_m1_trial_cockpit(self):
        import mcp_disclosure
        import mcp_server
        from service import TOOLS

        tool_names = {n for n, _, _ in TOOLS}
        self.assertIn('commerce_m1_trial_cockpit_get', tool_names)

        # Exact MCP annotations
        self.assertEqual(
            mcp_server._tool_annotations('commerce_m1_trial_cockpit_get'),
            {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
        )
        self.assertTrue(mcp_server._is_read_only('commerce_m1_trial_cockpit_get'))

        # Categorized in ops toolset while compact profile remains < 20 KiB
        ops_names = {n for n, _, _ in mcp_disclosure.select_tools(TOOLS, 'toolset', 'ops')}
        self.assertIn('commerce_m1_trial_cockpit_get', ops_names)
        compact = mcp_disclosure.select_tools(TOOLS, 'compact')
        compact_wire = len(
            json.dumps(
                [{'name': n, 'description': d, 'inputSchema': s} for n, d, s in compact],
                ensure_ascii=False,
            ).encode('utf-8')
        )
        self.assertLess(compact_wire, 20_000)

        found = mcp_disclosure.search_tools(
            TOOLS, 'm1_trial_cockpit', read_only_check=mcp_server._is_read_only
        )
        self.assertTrue(
            any(item['name'] == 'commerce_m1_trial_cockpit_get' and item['read_only'] for item in found['tools'])
        )

        # End-to-end dispatch via Commerce.invoke
        res = self.app.invoke(
            'commerce_m1_trial_cockpit_get',
            {'market_id': 'ozon_ru', 'include_synthetic': False},
            'test',
        )
        self.assertEqual(res['schema'], 'commerce-m1-trial-cockpit-v1')
        self.assertEqual(res['total_stages'], 7)
        self.assertFalse(res['external_execution_allowed'])
        self.assertFalse(res['auto_executed'])


if __name__ == '__main__':
    unittest.main()
