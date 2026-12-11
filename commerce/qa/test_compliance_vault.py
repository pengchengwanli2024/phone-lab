"""Offline unit tests for SKU x Market Compliance Vault and gate engine."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from commerce_core import Core
import compliance_vault as cv
from service import S, schema


def _ev_sha(label: str) -> str:
    return hashlib.sha256(f'synthetic-evidence-{label}'.encode('utf-8')).hexdigest()


class ComplianceVaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.core = Core(Path(self.tmp.name) / 'vault.sqlite')
        self.vault = cv.ComplianceVault(self.core)
        self.counter = 0

    def tearDown(self):
        self.core.close()
        self.tmp.cleanup()

    def _key(self, prefix: str = 'cv') -> str:
        self.counter += 1
        return f'{prefix}-{self.counter}'

    def _add(
        self,
        *,
        sku: str,
        market_id: str,
        cert_type: str,
        certificate_ref: str,
        issued_at: str = '2026-01-01',
        expires_at: str | None = '2026-12-31',
        issuer: str = 'Synthetic Accredited Lab',
        revoked: bool = False,
        revocation_reason: str | None = None,
        metadata: dict | None = None,
        expected_record_sha256: str | None = None,
        as_of_date: str = '2026-06-01',
        idempotency_key: str | None = None,
    ) -> dict:
        return self.vault.upsert(
            sku=sku,
            market_id=market_id,
            cert_type=cert_type,
            certificate_ref=certificate_ref,
            evidence_sha256=_ev_sha(f'{sku}-{market_id}-{cert_type}-{certificate_ref}'),
            issuer=issuer,
            issued_at=issued_at,
            expires_at=expires_at,
            revoked=revoked,
            revocation_reason=revocation_reason,
            metadata=metadata,
            expected_record_sha256=expected_record_sha256,
            confirmed=True,
            idempotency_key=idempotency_key or self._key('add'),
            actor='compliance-officer',
            as_of_date=as_of_date,
        )

    def test_amazon_us_hts10_and_pga_gates_battery_toys_electronics_cosmetics(self):
        # Empty vault -> BLOCKED missing HTS_10
        gate0 = self.vault.evaluate_gate('SKU-US-1', 'amazon_us', as_of_date='2026-06-01')
        self.assertEqual(gate0['schema'], cv.SCHEMA_GATE)
        self.assertEqual(gate0['status'], 'BLOCKED')
        self.assertEqual(gate0['missing_certs'], ['HTS_10'])
        self.assertEqual(gate0['blocking_reasons'], ['missing_cert:HTS_10'])
        self.assertTrue(gate0['read_only'])
        self.assertFalse(gate0['external_execution_allowed'])

        # Reject malformed 10-digit HTS codes
        for bad_hts in ('8504.40', '8504.40.95.80.1', '8504..40.95.80', 'ABCD123456'):
            with self.assertRaisesRegex(ValueError, '^invalid_hts_10_code$'):
                self._add(
                    sku='SKU-US-1',
                    market_id='amazon_us',
                    cert_type='HTS_10',
                    certificate_ref=bad_hts,
                    expires_at=None,
                )

        # Valid 10-digit HTS_10 (non-expiring) passes general category
        res_hts = self._add(
            sku='SKU-US-1',
            market_id='amazon_us',
            cert_type='HTS_10',
            certificate_ref='8504.40.95.80',
            expires_at=None,
        )
        self.assertEqual(res_hts['action'], 'created')
        self.assertEqual(res_hts['item']['status'], 'ACTIVE')
        self.assertIsNone(res_hts['item']['days_remaining'])

        gate_general = self.vault.evaluate_gate('SKU-US-1', 'amazon_us', as_of_date='2026-06-01')
        self.assertEqual(gate_general['status'], 'PASS')
        self.assertEqual(gate_general['missing_certs'], [])
        self.assertEqual(gate_general['blocking_reasons'], [])

        # Category-specific US PGA gates derived from market_profiles
        for category, required_gate, cert_type, ref in (
            ('battery_powered', 'UL_UN38_3', 'UL_UN38_3', 'UL-2054-UN383-001'),
            ('electronics', 'FCC', 'FCC', 'FCC-SDOC-2026-88'),
            ('toys_kids', 'CPSC_CPC', 'CPSC_CPC', 'CPC-2026-KID-12'),
            ('cosmetics_personal_care', 'FDA', 'FDA', 'FDA-MOCRA-2026-09'),
        ):
            blocked = self.vault.evaluate_gate(
                'SKU-US-1', 'amazon_us', category=category, as_of_date='2026-06-01'
            )
            self.assertEqual(blocked['status'], 'BLOCKED')
            self.assertIn(required_gate, blocked['missing_certs'])
            self._add(
                sku='SKU-US-1',
                market_id='amazon_us',
                cert_type=cert_type,
                certificate_ref=ref,
            )
            passed = self.vault.evaluate_gate(
                'SKU-US-1', 'amazon_us', category=category, as_of_date='2026-06-01'
            )
            self.assertEqual(passed['status'], 'PASS')

    def test_eu_gpsr_epr_packaging_weee_battery_and_strict_expiring(self):
        sku = 'SKU-EU-ELEC'
        # Missing all 5 mandatory certs for amazon_eu electronics
        g0 = self.vault.evaluate_gate(
            sku, 'amazon_eu', category='electronics', entity_type='cross_border', as_of_date='2026-06-01'
        )
        self.assertEqual(g0['status'], 'BLOCKED')
        self.assertEqual(
            set(g0['missing_certs']),
            {'EU_VAT', 'EPR_PACKAGING', 'GPSR_EU_RP', 'CE_UKCA', 'EPR_WEEE'},
        )

        self._add(sku=sku, market_id='amazon_eu', cert_type='EU_VAT', certificate_ref='DE123456789', expires_at=None)
        self._add(
            sku=sku,
            market_id='amazon_eu',
            cert_type='GPSR_EU_RP',
            certificate_ref='GPSR-RP-DE-2026-01',
            expires_at='2026-06-16',  # 15 days remaining from 2026-06-01
            metadata={'eu_rep_country': 'DE', 'safety_doc_languages': ['de', 'en', 'fr']},
        )
        self._add(sku=sku, market_id='amazon_eu', cert_type='EPR_PACKAGING', certificate_ref='DE-LUCID-99887766')
        self._add(sku=sku, market_id='amazon_eu', cert_type='EPR_WEEE', certificate_ref='DE-WEEE-11223344')
        self._add(sku=sku, market_id='amazon_eu', cert_type='CE_UKCA', certificate_ref='CE-DOC-2026-42')

        # Active (within 30d warning): PASS with explicit expiring_reasons
        g_pass = self.vault.evaluate_gate(
            sku, 'amazon_eu', category='electronics', entity_type='cross_border', as_of_date='2026-06-01'
        )
        self.assertEqual(g_pass['status'], 'PASS')
        self.assertEqual(g_pass['preflight_status'], 'READY')
        self.assertEqual(len(g_pass['expiring_soon']), 1)
        self.assertEqual(g_pass['expiring_soon'][0]['cert_type'], 'GPSR_EU_RP')
        self.assertEqual(g_pass['expiring_soon'][0]['days_remaining'], 15)
        self.assertTrue(g_pass['expiring_soon'][0]['required_for_gate'])
        self.assertEqual(g_pass['expiring_reasons'], ['expiring_within_30d:GPSR_EU_RP:15d'])

        # strict_expiring=True turns expiring required cert into BLOCKED
        g_strict = self.vault.evaluate_gate(
            sku,
            'amazon_eu',
            category='electronics',
            entity_type='cross_border',
            as_of_date='2026-06-01',
            strict_expiring=True,
        )
        self.assertEqual(g_strict['status'], 'BLOCKED')
        self.assertIn('expiring_within_30d:GPSR_EU_RP:15d', g_strict['blocking_reasons'])

        # battery_powered on tiktok_eu requires EPR_BATTERY
        g_bat = self.vault.evaluate_gate(
            sku, 'tiktok_eu', category='battery_powered', as_of_date='2026-06-01'
        )
        self.assertEqual(g_bat['status'], 'BLOCKED')
        self.assertIn('EPR_BATTERY', g_bat['missing_certs'])

    def test_me_saber_esma_latam_mx_rfc_and_ru_chestny_znak(self):
        # 1. Amazon ME: KSA_VAT + SABER_SASO / ESMA alias handling & group strict_expiring check
        sku_me = 'SKU-ME-01'
        self._add(sku=sku_me, market_id='amazon_me', cert_type='KSA_VAT', certificate_ref='300123456700003', expires_at=None)
        self._add(sku=sku_me, market_id='amazon_me', cert_type='SABER_SASO', certificate_ref='SABER-PCOC-2026-01', expires_at='2026-06-11')
        self._add(sku=sku_me, market_id='amazon_me', cert_type='ESMA', certificate_ref='ESMA-ECAS-2026-01', expires_at='2026-06-13')

        g_me = self.vault.evaluate_gate(sku_me, 'amazon_me', entity_type='cross_border', as_of_date='2026-06-01')
        self.assertEqual(g_me['status'], 'PASS')
        self.assertEqual(len(g_me['expiring_soon']), 2)

        # BOTH SABER_SASO (10d) and ESMA (12d) expiring -> strict_expiring MUST BLOCK (no non-expiring fallback!)
        g_me_strict = self.vault.evaluate_gate(
            sku_me, 'amazon_me', entity_type='cross_border', as_of_date='2026-06-01', strict_expiring=True
        )
        self.assertEqual(g_me_strict['status'], 'BLOCKED')
        self.assertIn('expiring_within_30d:SABER_SASO:10d', g_me_strict['blocking_reasons'])
        self.assertIn('expiring_within_30d:ESMA:12d', g_me_strict['blocking_reasons'])

        # Renew ESMA to 2026-12-31 -> strict_expiring now PASSES because ESMA covers SABER_SASO_ESMA!
        cur_esma = self.vault.list_certs(sku=sku_me, market_id='amazon_me', cert_type='ESMA')['items'][0]
        self._add(
            sku=sku_me,
            market_id='amazon_me',
            cert_type='ESMA',
            certificate_ref='ESMA-ECAS-2026-02',
            expires_at='2026-12-31',
            expected_record_sha256=cur_esma['record_sha256'],
        )
        g_me_strict_ok = self.vault.evaluate_gate(
            sku_me, 'amazon_me', entity_type='cross_border', as_of_date='2026-06-01', strict_expiring=True
        )
        self.assertEqual(g_me_strict_ok['status'], 'PASS')
        self.assertEqual(g_me_strict_ok['expiring_reasons'], ['expiring_within_30d:SABER_SASO:10d'])

        # 2. Mercado Libre MX: RFC + IOR + red reputation hard block
        sku_mx = 'SKU-MX-01'
        self._add(sku=sku_mx, market_id='mercado_mx', cert_type='MX_RFC', certificate_ref='XAXX010101000', expires_at=None)
        g_mx = self.vault.evaluate_gate(
            sku_mx, 'mercado_mx', fulfillment_mode='FULL', entity_type='local_entity', reputation_level='green', as_of_date='2026-06-01'
        )
        self.assertEqual(g_mx['status'], 'PASS')
        g_mx_red = self.vault.evaluate_gate(
            sku_mx, 'mercado_mx', fulfillment_mode='FULL', entity_type='local_entity', reputation_level='red', as_of_date='2026-06-01'
        )
        self.assertEqual(g_mx_red['status'], 'BLOCKED')
        self.assertIn('mercado_reputation_red_blocked', g_mx_red['blocking_reasons'])

        # 3. Ozon RU FBO: HS_CODE (6-10 digits) + RU_LABELING + EAC + CHESTNY_ZNAK
        sku_ru = 'SKU-RU-FBO'
        with self.assertRaisesRegex(ValueError, '^invalid_hs_code$'):
            self._add(sku=sku_ru, market_id='ozon_ru', cert_type='HS_CODE', certificate_ref='12345', expires_at=None)
        self._add(sku=sku_ru, market_id='ozon_ru', cert_type='HS_CODE', certificate_ref='850440', expires_at=None)
        self._add(sku=sku_ru, market_id='ozon_ru', cert_type='RU_LABELING', certificate_ref='RU-LBL-2026-01', expires_at=None)
        self.assertEqual(
            self.vault.evaluate_gate(sku_ru, 'ozon_ru', fulfillment_mode='OGL', as_of_date='2026-06-01')['status'],
            'PASS',
        )
        g_ru_fbo = self.vault.evaluate_gate(sku_ru, 'ozon_ru', fulfillment_mode='FBO', as_of_date='2026-06-01')
        self.assertEqual(g_ru_fbo['status'], 'BLOCKED')
        self.assertEqual(set(g_ru_fbo['missing_certs']), {'EAC', 'CHESTNY_ZNAK'})
        self._add(sku=sku_ru, market_id='ozon_ru', cert_type='EAC', certificate_ref='EAEU-RU-EAC-001')
        self._add(sku=sku_ru, market_id='ozon_ru', cert_type='CHESTNY_ZNAK', certificate_ref='CRPT-DM-2026-7788')
        self.assertEqual(
            self.vault.evaluate_gate(sku_ru, 'ozon_ru', fulfillment_mode='FBO', as_of_date='2026-06-01')['status'],
            'PASS',
        )

        # 4. Prohibited category always BLOCKED
        g_prohib = self.vault.evaluate_gate(sku_ru, 'ozon_ru', category='prohibited_weapons', as_of_date='2026-06-01')
        self.assertEqual(g_prohib['status'], 'BLOCKED')
        self.assertIn('prohibited_category:prohibited_weapons', g_prohib['blocking_reasons'])

    def test_latam_tax_ids_never_satisfy_safety_category_gates_and_distinct_catalog_codes(self):
        catalog_by_code = {item['code']: item for item in cv.CERT_CATALOG}
        # Tax IDs and product-safety/category certs MUST be separate catalog codes with zero cross-aliasing
        self.assertEqual(catalog_by_code['CL_RUT']['aliases'], ())
        self.assertEqual(catalog_by_code['CO_RUT_NIT']['aliases'], ())
        for safety_code in ('SEC_CL', 'ISP_CL', 'RETIE', 'CRC_CO', 'INVIMA'):
            self.assertIn(safety_code, catalog_by_code)
            self.assertTrue(catalog_by_code[safety_code]['expiry_recommended'])
            self.assertNotIn(safety_code, catalog_by_code['CL_RUT']['aliases'])
            self.assertNotIn(safety_code, catalog_by_code['CO_RUT_NIT']['aliases'])

        # Chile: CL_RUT alone NEVER satisfies SEC_CL (electronics) or ISP_CL (cosmetics_personal_care)
        sku_cl = 'SKU-CL-SAFE'
        self._add(sku=sku_cl, market_id='mercado_cl', cert_type='CL_RUT', certificate_ref='CL-RUT-76123456-K', expires_at=None)
        g_cl_elec = self.vault.evaluate_gate(
            sku_cl, 'mercado_cl', category='electronics', fulfillment_mode='FULL', entity_type='local_entity', reputation_level='green', as_of_date='2026-06-01'
        )
        self.assertEqual(g_cl_elec['status'], 'BLOCKED')
        self.assertEqual(g_cl_elec['missing_certs'], ['SEC_CL'])
        self.assertIn('missing_cert:SEC_CL', g_cl_elec['blocking_reasons'])

        g_cl_cos = self.vault.evaluate_gate(
            sku_cl, 'mercado_cl', category='cosmetics_personal_care', fulfillment_mode='FULL', entity_type='local_entity', reputation_level='green', as_of_date='2026-06-01'
        )
        self.assertEqual(g_cl_cos['status'], 'BLOCKED')
        self.assertEqual(g_cl_cos['missing_certs'], ['ISP_CL'])

        sec_res = self._add(sku=sku_cl, market_id='mercado_cl', cert_type='SEC_CL', certificate_ref='SEC-CL-2026-01')
        self.assertEqual(sec_res['item']['cert_label'], 'Chile SEC electrical safety certification')
        self.assertEqual(
            self.vault.evaluate_gate(
                sku_cl, 'mercado_cl', category='electronics', fulfillment_mode='FULL', entity_type='local_entity', reputation_level='green', as_of_date='2026-06-01'
            )['status'],
            'PASS',
        )

        # Colombia: CO_RUT_NIT alone NEVER satisfies RETIE, CRC_CO, or INVIMA
        sku_co = 'SKU-CO-SAFE'
        self._add(sku=sku_co, market_id='mercado_co', cert_type='CO_RUT_NIT', certificate_ref='NIT-900123456-7', expires_at=None)
        for cat, expected_missing in (
            ('electronics', 'RETIE'),
            ('wireless_rf', 'CRC_CO'),
            ('cosmetics_personal_care', 'INVIMA'),
        ):
            g_co = self.vault.evaluate_gate(
                sku_co, 'mercado_co', category=cat, fulfillment_mode='FULL', entity_type='local_entity', reputation_level='green', as_of_date='2026-06-01'
            )
            self.assertEqual(g_co['status'], 'BLOCKED')
            self.assertEqual(g_co['missing_certs'], [expected_missing])

        retie_res = self._add(sku=sku_co, market_id='mercado_co', cert_type='RETIE', certificate_ref='RETIE-2026-01')
        self.assertEqual(retie_res['item']['cert_label'], 'Colombia RETIE electrical safety certification')
        self.assertEqual(
            self.vault.evaluate_gate(
                sku_co, 'mercado_co', category='electronics', fulfillment_mode='FULL', entity_type='local_entity', reputation_level='green', as_of_date='2026-06-01'
            )['status'],
            'PASS',
        )

        # Brazil: BR_REMESSA_CONFORME alone NEVER satisfies FULL (BR_CNPJ)
        sku_br = 'SKU-BR-SAFE'
        self._add(sku=sku_br, market_id='mercado_br', cert_type='BR_REMESSA_CONFORME', certificate_ref='RC-2026-01', expires_at=None)
        g_br_full = self.vault.evaluate_gate(
            sku_br, 'mercado_br', fulfillment_mode='FULL', entity_type='local_entity', reputation_level='green', as_of_date='2026-06-01'
        )
        self.assertEqual(g_br_full['status'], 'BLOCKED')
        self.assertEqual(g_br_full['missing_certs'], ['BR_CNPJ'])

    def test_expired_revoked_and_not_yet_effective_fail_closed_and_renew(self):
        sku = 'SKU-LIFECYCLE'
        # 1. Expired cert -> BLOCKED with expired_cert + missing_cert
        created = self._add(
            sku=sku,
            market_id='ozon_ru',
            cert_type='HS_CODE',
            certificate_ref='8504.40.95.80',
            issued_at='2025-01-01',
            expires_at='2026-05-01',
            as_of_date='2026-06-01',
        )
        self._add(
            sku=sku,
            market_id='ozon_ru',
            cert_type='RU_LABELING',
            certificate_ref='RU-LBL-1',
            issued_at='2026-01-01',
            expires_at=None,
            as_of_date='2026-06-01',
        )
        g_exp = self.vault.evaluate_gate(sku, 'ozon_ru', fulfillment_mode='OGL', as_of_date='2026-06-01')
        self.assertEqual(g_exp['status'], 'BLOCKED')
        self.assertEqual(len(g_exp['expired_certs']), 1)
        self.assertEqual(g_exp['expired_certs'][0]['days_remaining'], -31)
        self.assertIn('expired_cert:HS_CODE', g_exp['blocking_reasons'])
        self.assertIn('missing_cert:HS_CODE', g_exp['blocking_reasons'])

        # 2. Update to future issued_at -> NOT_YET_EFFECTIVE still BLOCKED
        future_upd = self._add(
            sku=sku,
            market_id='ozon_ru',
            cert_type='HS_CODE',
            certificate_ref='8504.40.95.80',
            issued_at='2026-07-01',
            expires_at='2027-07-01',
            expected_record_sha256=created['item']['record_sha256'],
            as_of_date='2026-06-01',
        )
        self.assertEqual(future_upd['action'], 'updated')
        self.assertEqual(future_upd['item']['revision'], 2)
        self.assertEqual(future_upd['item']['status'], 'NOT_YET_EFFECTIVE')
        g_future = self.vault.evaluate_gate(sku, 'ozon_ru', fulfillment_mode='OGL', as_of_date='2026-06-01')
        self.assertEqual(g_future['status'], 'BLOCKED')
        self.assertEqual(len(g_future['not_yet_effective_certs']), 1)
        self.assertIn('not_yet_effective_cert:HS_CODE', g_future['blocking_reasons'])

        # 3. Make active -> PASS
        active_upd = self._add(
            sku=sku,
            market_id='ozon_ru',
            cert_type='HS_CODE',
            certificate_ref='8504.40.95.80',
            issued_at='2026-01-01',
            expires_at='2027-01-01',
            expected_record_sha256=future_upd['item']['record_sha256'],
            as_of_date='2026-06-01',
        )
        self.assertEqual(
            self.vault.evaluate_gate(sku, 'ozon_ru', fulfillment_mode='OGL', as_of_date='2026-06-01')['status'],
            'PASS',
        )

        # 4. Revoke -> BLOCKED with revoked_cert + missing_cert
        revoked = self._add(
            sku=sku,
            market_id='ozon_ru',
            cert_type='HS_CODE',
            certificate_ref='8504.40.95.80',
            issued_at='2026-01-01',
            expires_at='2027-01-01',
            revoked=True,
            revocation_reason='customs_ruling_superseded',
            expected_record_sha256=active_upd['item']['record_sha256'],
            as_of_date='2026-06-01',
        )
        self.assertEqual(revoked['action'], 'revoked')
        self.assertEqual(revoked['item']['status'], 'REVOKED')
        self.assertTrue(revoked['item']['revoked'])
        self.assertIsNotNone(revoked['item']['revoked_at'])

        g_rev = self.vault.evaluate_gate(sku, 'ozon_ru', fulfillment_mode='OGL', as_of_date='2026-06-01')
        self.assertEqual(g_rev['status'], 'BLOCKED')
        self.assertEqual(len(g_rev['revoked_certs']), 1)
        self.assertIn('revoked_cert:HS_CODE', g_rev['blocking_reasons'])
        self.assertIn('missing_cert:HS_CODE', g_rev['blocking_reasons'])

        # 5. Re-certify (revoked=False with updated expected_record_sha256) -> PASS again
        renewed = self._add(
            sku=sku,
            market_id='ozon_ru',
            cert_type='HS_CODE',
            certificate_ref='8504.40.95.90',
            issued_at='2026-05-15',
            expires_at='2028-05-15',
            revoked=False,
            expected_record_sha256=revoked['item']['record_sha256'],
            as_of_date='2026-06-01',
        )
        self.assertEqual(renewed['action'], 'updated')
        self.assertEqual(renewed['item']['revision'], 5)
        self.assertFalse(renewed['item']['revoked'])
        self.assertIsNone(renewed['item']['revoked_at'])
        self.assertEqual(
            self.vault.evaluate_gate(sku, 'ozon_ru', fulfillment_mode='OGL', as_of_date='2026-06-01')['status'],
            'PASS',
        )

    def test_expiring_alerts_ordering_filtering_and_boundary_days(self):
        as_of = '2026-06-01'
        self._add(sku='S1', market_id='amazon_eu', cert_type='CE_UKCA', certificate_ref='C-EXP', issued_at='2025-01-01', expires_at='2026-05-27', as_of_date=as_of)  # -5d
        self._add(sku='S2', market_id='amazon_eu', cert_type='GPSR_EU_RP', certificate_ref='C-TODAY', issued_at='2025-06-01', expires_at='2026-06-01', as_of_date=as_of)  # 0d
        self._add(sku='S3', market_id='amazon_me', cert_type='SABER_SASO', certificate_ref='C-10D', issued_at='2025-06-11', expires_at='2026-06-11', as_of_date=as_of)  # +10d
        self._add(sku='S4', market_id='amazon_us', cert_type='FCC', certificate_ref='C-30D', issued_at='2025-07-01', expires_at='2026-07-01', as_of_date=as_of)  # +30d boundary
        self._add(sku='S5', market_id='amazon_us', cert_type='FDA', certificate_ref='C-31D', issued_at='2025-07-02', expires_at='2026-07-02', as_of_date=as_of)  # +31d outside
        self._add(sku='S6', market_id='amazon_us', cert_type='HTS_10', certificate_ref='8504409580', issued_at='2025-01-01', expires_at=None, as_of_date=as_of)  # non-expiring
        self._add(sku='S7', market_id='amazon_eu', cert_type='EPR_WEEE', certificate_ref='C-REV', issued_at='2025-01-01', expires_at='2026-06-05', revoked=True, revocation_reason='replaced', as_of_date=as_of)  # revoked excluded
        self._add(sku='S8', market_id='amazon_eu', cert_type='EPR_BATTERY', certificate_ref='C-FUT', issued_at='2026-06-10', expires_at='2026-06-20', as_of_date=as_of)  # future-dated excluded

        res_all = self.vault.expiring(within_days=30, include_expired=True, as_of_date=as_of)
        self.assertEqual(res_all['schema'], cv.SCHEMA_EXPIRING)
        self.assertEqual([i['sku'] for i in res_all['items']], ['S1', 'S2', 'S3', 'S4'])
        self.assertEqual(res_all['count'], 4)
        self.assertEqual(res_all['expired_count'], 1)
        self.assertEqual(res_all['expiring_soon_count'], 3)
        self.assertFalse(res_all['truncated'])

        res_only_upcoming = self.vault.expiring(within_days=30, include_expired=False, as_of_date=as_of)
        self.assertEqual([i['sku'] for i in res_only_upcoming['items']], ['S2', 'S3', 'S4'])
        self.assertEqual(res_only_upcoming['expired_count'], 0)
        self.assertEqual(res_only_upcoming['expiring_soon_count'], 3)

        res_eu = self.vault.expiring(within_days=30, market_id='amazon_eu', as_of_date=as_of)
        self.assertEqual([i['sku'] for i in res_eu['items']], ['S1', 'S2'])

        res_paged = self.vault.expiring(within_days=30, as_of_date=as_of, limit=2)
        self.assertEqual(res_paged['count'], 2)
        self.assertTrue(res_paged['truncated'])
        self.assertEqual(res_paged['expired_count'], 1)
        self.assertEqual(res_paged['expiring_soon_count'], 3)

    def test_fail_closed_write_guards_idempotency_optimistic_lock_and_concurrency(self):
        base_kwargs = {
            'sku': 'SKU-GUARD',
            'market_id': 'amazon_us',
            'cert_type': 'FCC',
            'certificate_ref': 'FCC-ID-100',
            'evidence_sha256': _ev_sha('guard'),
            'issuer': 'Synthetic TCB',
            'issued_at': '2026-01-01',
            'expires_at': '2027-01-01',
            'idempotency_key': 'guard-k1',
        }

        # confirmed must be strictly True
        for bad_conf in (False, 1, 'true', None):
            with self.assertRaisesRegex(ValueError, '^confirmation_required$'):
                self.vault.upsert(**base_kwargs, confirmed=bad_conf)

        # Invalid SHA, invalid date, expiry < issued, revocation guards, forbidden secret metadata
        with self.assertRaisesRegex(ValueError, '^invalid_evidence_sha256$'):
            self.vault.upsert(**{**base_kwargs, 'evidence_sha256': 'bad'}, confirmed=True)
        with self.assertRaisesRegex(ValueError, '^invalid_issued_at$'):
            self.vault.upsert(**{**base_kwargs, 'issued_at': '2026-02-30'}, confirmed=True)
        with self.assertRaisesRegex(ValueError, '^compliance_expiry_before_issued$'):
            self.vault.upsert(**{**base_kwargs, 'expires_at': '2025-12-31'}, confirmed=True)
        with self.assertRaisesRegex(ValueError, '^revocation_reason_required$'):
            self.vault.upsert(**base_kwargs, revoked=True, confirmed=True)
        with self.assertRaisesRegex(ValueError, '^revocation_reason_requires_revoked$'):
            self.vault.upsert(**base_kwargs, revoked=False, revocation_reason='oops', confirmed=True)
        with self.assertRaisesRegex(ValueError, '^compliance_metadata_secret_key_forbidden$'):
            self.vault.upsert(**base_kwargs, metadata={'client_secret': 'nope'}, confirmed=True)
        with self.assertRaisesRegex(ValueError, '^invalid_metadata$'):
            self.vault.upsert(**base_kwargs, metadata={'weight': 1.5}, confirmed=True)
        with self.assertRaisesRegex(ValueError, '^compliance_record_changed$'):
            self.vault.upsert(**base_kwargs, expected_record_sha256='a' * 64, confirmed=True)

        # Create succeeds + exact replay returns reused=True without hitting optimistic lock
        c1 = self.vault.upsert(**base_kwargs, confirmed=True)
        self.assertFalse(c1['reused'])
        self.assertEqual(c1['action'], 'created')
        c1_replay = self.vault.upsert(**base_kwargs, confirmed=True)
        self.assertTrue(c1_replay['reused'])
        self.assertEqual(c1_replay['item']['record_sha256'], c1['item']['record_sha256'])

        # Conflicting payload on same idempotency_key -> idempotency_conflict
        with self.assertRaisesRegex(ValueError, '^idempotency_conflict$'):
            self.vault.upsert(**{**base_kwargs, 'certificate_ref': 'FCC-ID-DIFFERENT'}, confirmed=True)

        # Update without expected_record_sha256 -> required error
        with self.assertRaisesRegex(ValueError, '^compliance_expected_record_sha256_required$'):
            self.vault.upsert(**{**base_kwargs, 'idempotency_key': 'guard-k2', 'certificate_ref': 'FCC-ID-101'}, confirmed=True)

        # Update with stale expected_record_sha256 -> compliance_record_changed
        with self.assertRaisesRegex(ValueError, '^compliance_record_changed$'):
            self.vault.upsert(
                **{**base_kwargs, 'idempotency_key': 'guard-k2', 'certificate_ref': 'FCC-ID-101'},
                expected_record_sha256='b' * 64,
                confirmed=True,
            )

        # Valid update + replay of update with original expected_record_sha256 succeeds with reused=True
        u2 = self.vault.upsert(
            **{**base_kwargs, 'idempotency_key': 'guard-k2', 'certificate_ref': 'FCC-ID-101'},
            expected_record_sha256=c1['item']['record_sha256'],
            confirmed=True,
        )
        self.assertEqual(u2['action'], 'updated')
        self.assertEqual(u2['item']['revision'], 2)
        u2_replay = self.vault.upsert(
            **{**base_kwargs, 'idempotency_key': 'guard-k2', 'certificate_ref': 'FCC-ID-101'},
            expected_record_sha256=c1['item']['record_sha256'],
            confirmed=True,
        )
        self.assertTrue(u2_replay['reused'])
        self.assertEqual(u2_replay['item']['revision'], 2)

        # 6-thread concurrent race updating the same record with same expected_record_sha256 -> exactly 1 winner
        def race_update(idx: int) -> str:
            try:
                self.vault.upsert(
                    **{**base_kwargs, 'idempotency_key': f'race-{idx}', 'certificate_ref': f'FCC-RACE-{idx}'},
                    expected_record_sha256=u2['item']['record_sha256'],
                    confirmed=True,
                )
                return 'ok'
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(race_update, range(6)))
        self.assertEqual(outcomes.count('ok'), 1)
        self.assertEqual(outcomes.count('compliance_record_changed'), 5)

    def test_read_only_calls_make_zero_sqlite_writes(self):
        self._add(sku='SKU-RO', market_id='ozon_ru', cert_type='HS_CODE', certificate_ref='850440', expires_at='2026-06-15')

        def snapshot():
            with self.core.db() as db:
                ver = db.execute('PRAGMA data_version').fetchone()[0]
                certs = db.execute('SELECT * FROM compliance_vault_certs ORDER BY cert_id').fetchall()
                reqs = db.execute('SELECT * FROM compliance_vault_requests ORDER BY idempotency_key').fetchall()
            return ver, certs, reqs

        before = snapshot()
        self.vault.list_certs(sku='SKU-RO', as_of_date='2026-06-01')
        self.vault.expiring(within_days=30, as_of_date='2026-06-01')
        self.vault.evaluate_gate('SKU-RO', 'ozon_ru', as_of_date='2026-06-01')
        after = snapshot()
        self.assertEqual(before, after)

    def test_mcp_tool_specs_annotations_definitions_and_invoke(self):
        expected_names = [
            'commerce_compliance_vault_get',
            'commerce_compliance_vault_upsert',
            'commerce_compliance_gate_evaluate',
            'commerce_compliance_vault_expiring',
        ]
        self.assertEqual([spec['name'] for spec in cv.TOOL_SPECS], expected_names)
        self.assertEqual(
            cv.READ_ONLY,
            frozenset({
                'commerce_compliance_vault_get',
                'commerce_compliance_gate_evaluate',
                'commerce_compliance_vault_expiring',
            }),
        )
        self.assertEqual(
            cv.MCP_ANNOTATIONS['commerce_compliance_vault_upsert'],
            {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False},
        )
        for ro_name in cv.READ_ONLY:
            self.assertEqual(
                cv.MCP_ANNOTATIONS[ro_name],
                {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
            )

        defs_plain = cv.definitions()
        defs_service = cv.definitions(schema, S)
        self.assertEqual([d[0] for d in defs_plain], expected_names)
        self.assertEqual([d[0] for d in defs_service], expected_names)
        for _, desc, inp in defs_service:
            self.assertTrue(isinstance(desc, str) and desc)
            self.assertEqual(inp['type'], 'object')
            self.assertIs(inp['additionalProperties'], False)

        # Round-trip via module-level invoke()
        up = cv.invoke(
            'commerce_compliance_vault_upsert',
            {
                'sku': 'SKU-MCP-1',
                'market_id': 'amazon_us',
                'cert_type': 'HTS_10',
                'certificate_ref': '8504.40.95.80',
                'evidence_sha256': _ev_sha('mcp-hts'),
                'issuer': 'Synthetic Broker',
                'issued_at': '2026-01-10',
                'expires_at': '2026-06-20',
                'confirmed': True,
                'idempotency_key': 'mcp-cv-1',
                'as_of_date': '2026-06-01',
            },
            vault=self.vault,
            actor='mcp-tester',
        )
        self.assertEqual(up['item']['actor'], 'mcp-tester')
        self.assertEqual(up['item']['status'], 'EXPIRING_SOON')

        listed = cv.invoke('commerce_compliance_vault_get', {'sku': 'SKU-MCP-1', 'as_of_date': '2026-06-01'}, vault=self.vault)
        self.assertEqual(listed['count'], 1)
        self.assertEqual(listed['summary']['expiring_soon_count'], 1)

        gate = cv.invoke('commerce_compliance_gate_evaluate', {'sku': 'SKU-MCP-1', 'market_id': 'amazon_us', 'as_of_date': '2026-06-01'}, vault=self.vault)
        self.assertEqual(gate['status'], 'PASS')
        self.assertEqual(gate['expiring_reasons'], ['expiring_within_30d:HTS_10:19d'])

        exp = cv.invoke('commerce_compliance_vault_expiring', {'within_days': 30, 'as_of_date': '2026-06-01'}, vault=self.vault)
        self.assertEqual(exp['count'], 1)
        self.assertEqual(exp['items'][0]['sku'], 'SKU-MCP-1')

        with self.assertRaisesRegex(ValueError, '^invalid_arguments$'):
            self.vault.invoke('commerce_compliance_vault_get', {'bogus': 1})
        with self.assertRaisesRegex(ValueError, '^unknown_compliance_vault_tool$'):
            self.vault.invoke('commerce_compliance_unknown', {})


if __name__ == '__main__':
    unittest.main()
