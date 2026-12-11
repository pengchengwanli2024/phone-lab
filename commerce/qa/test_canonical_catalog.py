"""Offline unit tests for multi-site Canonical Product -> Market Listing directory."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import canonical_catalog as cc
from commerce_core import Core
import compliance_vault as cv
from service import S, schema


def _ev_sha(label: str) -> str:
    return hashlib.sha256(f'synthetic-canonical-ev-{label}'.encode('utf-8')).hexdigest()


class CanonicalCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.core = Core(Path(self.tmp.name) / 'catalog.sqlite')
        self.vault = cv.ComplianceVault(self.core)
        self.catalog = cc.CanonicalCatalog(self.core, compliance_vault=self.vault)
        self.counter = 0

    def tearDown(self):
        self.core.close()
        self.tmp.cleanup()

    def _key(self, prefix: str = 'cc') -> str:
        self.counter += 1
        return f'{prefix}-{self.counter}'

    def _add_cert(
        self,
        *,
        sku: str,
        market_id: str,
        cert_type: str,
        certificate_ref: str,
        expires_at: str | None = '2026-12-31',
        issued_at: str = '2026-01-01',
        revoked: bool = False,
        revocation_reason: str | None = None,
        expected_record_sha256: str | None = None,
    ) -> dict:
        return self.vault.upsert(
            sku=sku,
            market_id=market_id,
            cert_type=cert_type,
            certificate_ref=certificate_ref,
            evidence_sha256=_ev_sha(f'{sku}-{market_id}-{cert_type}-{certificate_ref}'),
            issuer='Synthetic Accredited Lab',
            issued_at=issued_at,
            expires_at=expires_at,
            revoked=revoked,
            revocation_reason=revocation_reason,
            expected_record_sha256=expected_record_sha256,
            confirmed=True,
            idempotency_key=self._key('cert'),
            as_of_date='2026-06-01',
        )

    def test_canonical_product_and_multi_topology_listings_lifecycle(self):
        # Product with full measured specs
        p1 = self.catalog.upsert_product(
            canonical_sku='SKU-GLOBAL-01',
            title='Synthetic Portable Desk Lamp',
            category='electronics',
            hs_code='8504.40.95.80',
            weight_g=240,
            dimensions_mm={'length': 120, 'width': 80, 'height': 45},
            unit_cost_cny='32.50',
            currency='CNY',
            status='active',
            confirmed=True,
            idempotency_key=self._key('prod'),
            actor='merch-lead',
        )
        self.assertEqual(p1['schema'], cc.SCHEMA_PRODUCT_UPSERT)
        self.assertEqual(p1['action'], 'created')
        self.assertFalse(p1['reused'])
        self.assertEqual(p1['product']['unit_cost_cny'], '32.50')
        self.assertEqual(p1['product']['dimensions_mm'], {'length': 120, 'width': 80, 'height': 45})

        # Draft product with unknown optional fields stays None (never fabricated 0)
        p2 = self.catalog.upsert_product(
            canonical_sku='SKU-DRAFT-02',
            title='Unmeasured Prototype Organizer',
            category='home_kitchen',
            confirmed=True,
            idempotency_key=self._key('prod'),
        )
        self.assertIsNone(p2['product']['weight_g'])
        self.assertIsNone(p2['product']['dimensions_mm'])
        self.assertIsNone(p2['product']['unit_cost_cny'])
        self.assertEqual(p2['product']['hs_code'], '')
        self.assertEqual(p2['product']['status'], 'draft')

        # Multi-topology child listings for SKU-GLOBAL-01
        specs = [
            ('mercado_br', 'MLB', 'CBT', 'mercado_cbt', 'active', '29.90', 'USD', '/global/items/CBT9001', 'MLB9001002'),
            ('mercado_mx', 'MLM', 'CBT', 'mercado_cbt', 'active', '27.90', 'USD', '/global/items/CBT9001', 'MLM9001001'),
            ('tiktok_eu', 'DE', 'FBT', 'tiktok_sell_across_europe', 'ready', '24.99', 'EUR', 'TT-EU-HOME-1', 'TT-DE-101'),
            ('tiktok_eu', 'UK', 'FBT', 'tiktok_sell_across_europe', 'ready', '21.99', 'GBP', 'TT-EU-HOME-1', 'TT-UK-102'),
            ('amazon_eu', 'FR', 'pan-eu', 'amazon_pan_eu', 'active', '25.99', 'EUR', 'B0SYNTH0001', 'AMZ-FR-01'),
            ('amazon_eu', 'DE', 'Pan-EU', 'amazon_pan_eu', 'active', '24.99', 'EUR', 'B0SYNTH0001', 'AMZ-DE-01'),
            ('amazon_us', 'US', 'FBA', 'single_site', 'active', '26.99', 'USD', 'B0SYNTH0001', 'AMZ-US-01'),
            ('ozon_ru', 'RU', 'OGL', 'single_site', 'active', '2490.00', 'RUB', '', 'OZ-991001'),
        ]
        for market_id, site, mode, topo, state, price, ccy, parent_ext, site_ext in specs:
            res = self.catalog.upsert_listing(
                canonical_sku='SKU-GLOBAL-01',
                market_id=market_id,
                site_code=site,
                fulfillment_mode=mode,
                channel_topology=topo,
                listing_state=state,
                price_amount=price,
                price_currency=ccy,
                parent_external_id=parent_ext,
                site_external_id=site_ext,
                confirmed=True,
                idempotency_key=self._key('lst'),
            )
            self.assertEqual(res['schema'], cc.SCHEMA_LISTING_UPSERT)
            self.assertEqual(res['action'], 'created')

        snap = self.catalog.get_catalog(canonical_sku='SKU-GLOBAL-01', as_of_date='2026-06-01')
        self.assertEqual(snap['schema'], cc.SCHEMA_CATALOG)
        self.assertEqual(snap['count'], 1)
        prod = snap['products'][0]
        self.assertEqual(prod['listing_count'], 8)
        # Verify priority_rank ordering from market_profiles (ozon_ru first, mercado_br last)
        ordered_pairs = [(l['market_id'], l['site_code']) for l in prod['listings']]
        self.assertEqual(
            ordered_pairs,
            [
                ('ozon_ru', 'RU'),
                ('amazon_us', 'US'),
                ('amazon_eu', 'DE'),
                ('amazon_eu', 'FR'),
                ('tiktok_eu', 'DE'),
                ('tiktok_eu', 'UK'),
                ('mercado_mx', 'MLM'),
                ('mercado_br', 'MLB'),
            ],
        )
        # Canonicalized fulfillment_mode casing ('pan-eu' -> 'Pan-EU')
        fr_listing = next(l for l in prod['listings'] if l['site_code'] == 'FR')
        self.assertEqual(fr_listing['fulfillment_mode'], 'Pan-EU')
        self.assertEqual(fr_listing['platform'], 'amazon')
        self.assertEqual(
            snap['summary']['topologies'],
            {
                'amazon_pan_eu': 2,
                'mercado_cbt': 2,
                'single_site': 2,
                'tiktok_sell_across_europe': 2,
            },
        )

    def test_compliance_vault_live_readiness_rollup_and_fail_closed_vault(self):
        sku = 'SKU-COMP-01'
        self.catalog.upsert_product(
            canonical_sku=sku,
            title='Synthetic Wireless Charger',
            category='electronics',
            hs_code='8504.40.95.80',
            status='active',
            confirmed=True,
            idempotency_key=self._key('p'),
        )
        self.catalog.upsert_listing(
            canonical_sku=sku,
            market_id='amazon_us',
            site_code='US',
            fulfillment_mode='FBA',
            listing_state='active',
            price_amount='29.99',
            price_currency='USD',
            confirmed=True,
            idempotency_key=self._key('l'),
        )

        # 1. Empty vault -> BLOCKED with missing HTS_10 + FCC
        cat0 = self.catalog.get_catalog(canonical_sku=sku, as_of_date='2026-06-01')
        l0 = cat0['products'][0]['listings'][0]
        self.assertEqual(l0['readiness'], 'BLOCKED')
        self.assertEqual(l0['compliance_gate']['status'], 'BLOCKED')
        self.assertEqual(set(l0['compliance_gate']['missing_certs']), {'HTS_10', 'FCC'})
        self.assertEqual(cat0['summary']['blocked_listings'], 1)
        self.assertEqual(cat0['summary']['compliance_blocked_count'], 1)

        # 2. Add HTS_10 + expiring FCC (15d) -> PASS in vault, HOLD in catalog readiness!
        self._add_cert(sku=sku, market_id='amazon_us', cert_type='HTS_10', certificate_ref='8504.40.95.80', expires_at=None)
        fcc = self._add_cert(sku=sku, market_id='amazon_us', cert_type='FCC', certificate_ref='FCC-2026-01', expires_at='2026-06-16')
        cat_exp = self.catalog.get_catalog(canonical_sku=sku, as_of_date='2026-06-01')
        l_exp = cat_exp['products'][0]['listings'][0]
        self.assertEqual(l_exp['compliance_gate']['status'], 'PASS')
        self.assertEqual(l_exp['compliance_gate']['expiring_soon_count'], 1)
        self.assertEqual(l_exp['readiness'], 'HOLD')
        self.assertIn('compliance_cert_expiring_soon', l_exp['readiness_reasons'])
        self.assertIn('expiring_within_30d:FCC:15d', l_exp['readiness_reasons'])

        # 3. Renew FCC -> READY!
        fcc2 = self._add_cert(
            sku=sku,
            market_id='amazon_us',
            cert_type='FCC',
            certificate_ref='FCC-2026-02',
            expires_at='2027-06-01',
            expected_record_sha256=fcc['item']['record_sha256'],
        )
        cat_ready = self.catalog.get_catalog(canonical_sku=sku, as_of_date='2026-06-01')
        l_ready = cat_ready['products'][0]['listings'][0]
        self.assertEqual(l_ready['readiness'], 'READY')
        self.assertEqual(l_ready['readiness_reasons'], [])
        self.assertEqual(cat_ready['summary']['ready_listings'], 1)

        # 4. include_compliance=False never claims READY -> HOLD (compliance_not_evaluated)
        cat_no_comp = self.catalog.get_catalog(canonical_sku=sku, include_compliance=False, as_of_date='2026-06-01')
        l_nc = cat_no_comp['products'][0]['listings'][0]
        self.assertIsNone(l_nc['compliance_gate'])
        self.assertEqual(l_nc['readiness'], 'HOLD')
        self.assertIn('compliance_not_evaluated', l_nc['readiness_reasons'])

        # 5. Revoke FCC -> BLOCKED!
        self._add_cert(
            sku=sku,
            market_id='amazon_us',
            cert_type='FCC',
            certificate_ref='FCC-2026-02',
            expires_at='2027-06-01',
            revoked=True,
            revocation_reason='lab_audit_failed',
            expected_record_sha256=fcc2['item']['record_sha256'],
        )
        cat_rev = self.catalog.get_catalog(canonical_sku=sku, as_of_date='2026-06-01')
        self.assertEqual(cat_rev['products'][0]['listings'][0]['readiness'], 'BLOCKED')
        self.assertIn('revoked_cert:FCC', cat_rev['products'][0]['listings'][0]['readiness_reasons'])

        # 6. Missing or raising ComplianceVault fails closed to UNAVAILABLE / BLOCKED
        unwired = cc.CanonicalCatalog(self.core, compliance_vault=None)
        cat_unwired = unwired.get_catalog(canonical_sku=sku, as_of_date='2026-06-01')
        l_u = cat_unwired['products'][0]['listings'][0]
        self.assertFalse(l_u['compliance_gate']['vault_available'])
        self.assertEqual(l_u['compliance_gate']['status'], 'UNAVAILABLE')
        self.assertEqual(l_u['readiness'], 'BLOCKED')
        self.assertIn('compliance_vault_unavailable', l_u['readiness_reasons'])
        self.assertEqual(cat_unwired['summary']['compliance_unavailable_count'], 1)

        class BrokenVault:
            def evaluate_gate(self, *args, **kwargs):
                raise RuntimeError('vault_db_down')

        broken = cc.CanonicalCatalog(self.core, compliance_vault=BrokenVault())
        cat_broken = broken.get_catalog(canonical_sku=sku, as_of_date='2026-06-01')
        self.assertEqual(cat_broken['products'][0]['listings'][0]['compliance_gate']['status'], 'UNAVAILABLE')
        self.assertEqual(cat_broken['products'][0]['listings'][0]['readiness'], 'BLOCKED')

        # 7. Defensive polish: mocked vault returning PASS with preflight STOP or missing_certs still BLOCKS
        class InconsistentVault:
            def evaluate_gate(self, *args, **kwargs):
                return {
                    'status': 'PASS',
                    'preflight_status': 'STOP',
                    'missing_certs': ['FCC'],
                    'expired_certs': [],
                    'revoked_certs': [],
                    'expiring_soon': [],
                    'blocking_reasons': [],
                    'expiring_reasons': [],
                }

        inconsistent = cc.CanonicalCatalog(self.core, compliance_vault=InconsistentVault())
        cat_inc = inconsistent.get_catalog(canonical_sku=sku, as_of_date='2026-06-01')
        l_inc = cat_inc['products'][0]['listings'][0]
        self.assertEqual(l_inc['readiness'], 'BLOCKED')
        self.assertIn('compliance_preflight_stop', l_inc['readiness_reasons'])
        self.assertIn('missing_cert:FCC', l_inc['readiness_reasons'])

    def test_sea_deferred_policy_market_topology_site_and_archived_guards(self):
        # Prohibited category rejected fail-closed
        with self.assertRaisesRegex(ValueError, '^canonical_prohibited_category$'):
            self.catalog.upsert_product(
                canonical_sku='SKU-BAD',
                title='Blocked',
                category='prohibited_weapons',
                confirmed=True,
                idempotency_key=self._key('p'),
            )

        # Listing for unknown canonical_sku rejected
        with self.assertRaisesRegex(ValueError, '^canonical_product_not_found$'):
            self.catalog.upsert_listing(
                canonical_sku='SKU-MISSING',
                market_id='ozon_ru',
                site_code='RU',
                fulfillment_mode='OGL',
                confirmed=True,
                idempotency_key=self._key('l'),
            )

        prod = self.catalog.upsert_product(
            canonical_sku='SKU-GUARD-1',
            title='Synthetic Mug',
            category='home_kitchen',
            status='active',
            confirmed=True,
            idempotency_key=self._key('p'),
        )

        # SEA deferred activation (ready / active) rejected fail-closed
        for bad_state in ('ready', 'active'):
            with self.assertRaisesRegex(ValueError, '^sea_deferred_activation_blocked$'):
                self.catalog.upsert_listing(
                    canonical_sku='SKU-GUARD-1',
                    market_id='sea_deferred',
                    site_code='SG',
                    fulfillment_mode='LOCAL_3PL',
                    listing_state=bad_state,
                    price_amount='12.00',
                    price_currency='SGD',
                    confirmed=True,
                    idempotency_key=self._key('l'),
                )

        # SEA deferred draft allowed for research, but ALWAYS evaluates readiness=BLOCKED
        self.catalog.upsert_listing(
            canonical_sku='SKU-GUARD-1',
            market_id='sea_deferred',
            site_code='SG',
            fulfillment_mode='LOCAL_3PL',
            listing_state='draft',
            price_amount='12.00',
            price_currency='SGD',
            confirmed=True,
            idempotency_key=self._key('l'),
        )
        sea_snap = self.catalog.get_catalog(canonical_sku='SKU-GUARD-1', market_id='sea_deferred', as_of_date='2026-06-01')
        self.assertEqual(sea_snap['products'][0]['listings'][0]['readiness'], 'BLOCKED')
        self.assertIn('sea_deferred_market', sea_snap['products'][0]['listings'][0]['readiness_reasons'])

        # Incompatible site_code / channel_topology / fulfillment_mode / currency / missing activation price
        with self.assertRaisesRegex(ValueError, '^invalid_site_code_for_market$'):
            self.catalog.upsert_listing(
                canonical_sku='SKU-GUARD-1', market_id='amazon_eu', site_code='US', fulfillment_mode='FBA', confirmed=True, idempotency_key=self._key('l')
            )
        with self.assertRaisesRegex(ValueError, '^invalid_channel_topology_for_market$'):
            self.catalog.upsert_listing(
                canonical_sku='SKU-GUARD-1', market_id='amazon_us', site_code='US', fulfillment_mode='FBA', channel_topology='amazon_pan_eu', confirmed=True, idempotency_key=self._key('l')
            )
        with self.assertRaisesRegex(ValueError, '^invalid_channel_topology_for_market$'):
            self.catalog.upsert_listing(
                canonical_sku='SKU-GUARD-1', market_id='ozon_ru', site_code='RU', fulfillment_mode='OGL', channel_topology='mercado_cbt', confirmed=True, idempotency_key=self._key('l')
            )
        # Contradictory channel_topology vs fulfillment_mode rejected fail-closed
        with self.assertRaisesRegex(ValueError, '^invalid_fulfillment_mode_for_topology$'):
            self.catalog.upsert_listing(
                canonical_sku='SKU-GUARD-1', market_id='amazon_eu', site_code='DE', fulfillment_mode='FBM', channel_topology='amazon_pan_eu', confirmed=True, idempotency_key=self._key('l')
            )
        with self.assertRaisesRegex(ValueError, '^invalid_fulfillment_mode_for_topology$'):
            self.catalog.upsert_listing(
                canonical_sku='SKU-GUARD-1', market_id='mercado_mx', site_code='MLM', fulfillment_mode='FLEX', channel_topology='mercado_cbt', confirmed=True, idempotency_key=self._key('l')
            )
        # unit_cost_cny cannot store non-CNY currency amounts
        with self.assertRaisesRegex(ValueError, '^invalid_currency$'):
            self.catalog.upsert_product(
                canonical_sku='SKU-CCY-MISMATCH', title='Bad Cost Ccy', category='general', unit_cost_cny='10.00', currency='USD', confirmed=True, idempotency_key=self._key('p')
            )
        with self.assertRaisesRegex(ValueError, '^unsupported_fulfillment_mode:FBT$'):
            self.catalog.upsert_listing(
                canonical_sku='SKU-GUARD-1', market_id='tiktok_me', site_code='SA', fulfillment_mode='FBT', confirmed=True, idempotency_key=self._key('l')
            )
        with self.assertRaisesRegex(ValueError, '^invalid_price_currency_for_market$'):
            self.catalog.upsert_listing(
                canonical_sku='SKU-GUARD-1', market_id='amazon_us', site_code='US', fulfillment_mode='FBA', price_amount='19.99', price_currency='RUB', confirmed=True, idempotency_key=self._key('l')
            )
        with self.assertRaisesRegex(ValueError, '^listing_price_required_for_activation$'):
            self.catalog.upsert_listing(
                canonical_sku='SKU-GUARD-1', market_id='amazon_us', site_code='US', fulfillment_mode='FBA', listing_state='active', confirmed=True, idempotency_key=self._key('l')
            )

        # Archive parent -> blocks activating child listing AND marks existing listings BLOCKED
        self.catalog.upsert_product(
            canonical_sku='SKU-GUARD-1',
            title='Synthetic Mug',
            category='home_kitchen',
            status='archived',
            expected_record_sha256=prod['product']['record_sha256'],
            confirmed=True,
            idempotency_key=self._key('p'),
        )
        with self.assertRaisesRegex(ValueError, '^canonical_product_archived$'):
            self.catalog.upsert_listing(
                canonical_sku='SKU-GUARD-1',
                market_id='ozon_ru',
                site_code='RU',
                fulfillment_mode='OGL',
                listing_state='active',
                price_amount='990.00',
                price_currency='RUB',
                confirmed=True,
                idempotency_key=self._key('l'),
            )
        arch_snap = self.catalog.get_catalog(canonical_sku='SKU-GUARD-1', as_of_date='2026-06-01')
        self.assertIn('canonical_product_archived', arch_snap['products'][0]['listings'][0]['readiness_reasons'])

    def test_fail_closed_write_guards_decimal_idempotency_optimistic_lock_and_concurrency(self):
        # Confirmation gate on product & listing
        for bad_conf in (False, 1, 'true', None):
            with self.assertRaisesRegex(ValueError, '^confirmation_required$'):
                self.catalog.upsert_product(
                    canonical_sku='SKU-W1', title='T', category='general', confirmed=bad_conf, idempotency_key='k1'
                )

        # Reject floats, bools, zero/negative, scientific notation, >4 decimals, secret metadata
        for bad_cost in (12.5, True, '0', '-5.00', '1e2', '10.12345'):
            with self.assertRaisesRegex(ValueError, '^invalid_unit_cost_cny$'):
                self.catalog.upsert_product(
                    canonical_sku='SKU-W1', title='T', category='general', unit_cost_cny=bad_cost, confirmed=True, idempotency_key=self._key('k')
                )
        with self.assertRaisesRegex(ValueError, '^invalid_hs_code$'):
            self.catalog.upsert_product(
                canonical_sku='SKU-W1', title='T', category='general', hs_code='85..0440', confirmed=True, idempotency_key=self._key('k')
            )
        with self.assertRaisesRegex(ValueError, '^invalid_dimensions_mm$'):
            self.catalog.upsert_product(
                canonical_sku='SKU-W1', title='T', category='general', dimensions_mm={'length': 10, 'width': 10}, confirmed=True, idempotency_key=self._key('k')
            )
        with self.assertRaisesRegex(ValueError, '^canonical_metadata_secret_key_forbidden$'):
            self.catalog.upsert_product(
                canonical_sku='SKU-W1', title='T', category='general', metadata={'api_key': 'x'}, confirmed=True, idempotency_key=self._key('k')
            )
        with self.assertRaisesRegex(ValueError, '^canonical_record_changed$'):
            self.catalog.upsert_product(
                canonical_sku='SKU-W1', title='T', category='general', expected_record_sha256='a' * 64, confirmed=True, idempotency_key=self._key('k')
            )

        # Product create + idempotent replay + conflict + optimistic lock
        p1 = self.catalog.upsert_product(
            canonical_sku='SKU-W1', title='Desk Mat', category='general', unit_cost_cny='15.00', confirmed=True, idempotency_key='prod-k1'
        )
        p1_replay = self.catalog.upsert_product(
            canonical_sku='SKU-W1', title='Desk Mat', category='general', unit_cost_cny='15.00', confirmed=True, idempotency_key='prod-k1'
        )
        self.assertTrue(p1_replay['reused'])
        self.assertEqual(p1_replay['product']['record_sha256'], p1['product']['record_sha256'])

        with self.assertRaisesRegex(ValueError, '^idempotency_conflict$'):
            self.catalog.upsert_product(
                canonical_sku='SKU-W1', title='Other Title', category='general', unit_cost_cny='15.00', confirmed=True, idempotency_key='prod-k1'
            )
        # Cross-action key reuse (product key reused on listing) -> idempotency_conflict
        with self.assertRaisesRegex(ValueError, '^idempotency_conflict$'):
            self.catalog.upsert_listing(
                canonical_sku='SKU-W1', market_id='ozon_ru', site_code='RU', fulfillment_mode='OGL', confirmed=True, idempotency_key='prod-k1'
            )

        with self.assertRaisesRegex(ValueError, '^canonical_expected_record_sha256_required$'):
            self.catalog.upsert_product(
                canonical_sku='SKU-W1', title='Desk Mat V2', category='general', confirmed=True, idempotency_key='prod-k2'
            )

        # Listing create + update + replay + 6-thread race
        l1 = self.catalog.upsert_listing(
            canonical_sku='SKU-W1',
            market_id='ozon_ru',
            site_code='RU',
            fulfillment_mode='OGL',
            listing_state='active',
            price_amount='1200.00',
            price_currency='RUB',
            confirmed=True,
            idempotency_key='lst-k1',
        )
        l2 = self.catalog.upsert_listing(
            canonical_sku='SKU-W1',
            market_id='ozon_ru',
            site_code='RU',
            fulfillment_mode='OGL',
            listing_state='active',
            price_amount='1250.00',
            price_currency='RUB',
            expected_record_sha256=l1['listing']['record_sha256'],
            confirmed=True,
            idempotency_key='lst-k2',
        )
        self.assertEqual(l2['action'], 'updated')
        self.assertEqual(l2['listing']['revision'], 2)
        l2_replay = self.catalog.upsert_listing(
            canonical_sku='SKU-W1',
            market_id='ozon_ru',
            site_code='RU',
            fulfillment_mode='OGL',
            listing_state='active',
            price_amount='1250.00',
            price_currency='RUB',
            expected_record_sha256=l1['listing']['record_sha256'],
            confirmed=True,
            idempotency_key='lst-k2',
        )
        self.assertTrue(l2_replay['reused'])
        self.assertEqual(l2_replay['listing']['revision'], 2)

        def race_listing(idx: int) -> str:
            try:
                self.catalog.upsert_listing(
                    canonical_sku='SKU-W1',
                    market_id='ozon_ru',
                    site_code='RU',
                    fulfillment_mode='OGL',
                    listing_state='active',
                    price_amount=f'{1300 + idx}.00',
                    price_currency='RUB',
                    expected_record_sha256=l2['listing']['record_sha256'],
                    confirmed=True,
                    idempotency_key=f'race-lst-{idx}',
                )
                return 'ok'
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(race_listing, range(6)))
        self.assertEqual(outcomes.count('ok'), 1)
        self.assertEqual(outcomes.count('canonical_record_changed'), 5)

    def test_filtering_pagination_and_zero_sqlite_writes_on_read(self):
        for i in range(1, 4):
            self.catalog.upsert_product(
                canonical_sku=f'SKU-F-{i}',
                title=f'Item {i}',
                category='general',
                status='active',
                confirmed=True,
                idempotency_key=self._key('fp'),
            )
        self.catalog.upsert_listing(
            canonical_sku='SKU-F-1', market_id='amazon_eu', site_code='DE', fulfillment_mode='Pan-EU', channel_topology='amazon_pan_eu', listing_state='active', price_amount='19.99', price_currency='EUR', confirmed=True, idempotency_key=self._key('fl')
        )
        self.catalog.upsert_listing(
            canonical_sku='SKU-F-2', market_id='mercado_mx', site_code='MLM', fulfillment_mode='CBT', channel_topology='mercado_cbt', listing_state='draft', confirmed=True, idempotency_key=self._key('fl')
        )

        def snapshot():
            with self.core.db() as db:
                return (
                    db.execute('PRAGMA data_version').fetchone()[0],
                    db.execute('SELECT * FROM canonical_products ORDER BY canonical_sku').fetchall(),
                    db.execute('SELECT * FROM market_listings ORDER BY listing_id').fetchall(),
                    db.execute('SELECT * FROM canonical_catalog_requests ORDER BY idempotency_key').fetchall(),
                )

        before = snapshot()
        all_cat = self.catalog.get_catalog(as_of_date='2026-06-01')
        self.assertEqual(all_cat['count'], 3)
        self.assertEqual(all_cat['summary']['total_products'], 3)
        self.assertEqual(all_cat['summary']['total_listings'], 2)

        paged = self.catalog.get_catalog(limit=2, as_of_date='2026-06-01')
        self.assertEqual(paged['count'], 2)
        self.assertTrue(paged['truncated'])
        self.assertEqual(paged['summary']['total_products'], 3)

        # Listing filter excludes products without matching listings
        eu_only = self.catalog.get_catalog(platform='amazon', channel_topology='amazon_pan_eu', as_of_date='2026-06-01')
        self.assertEqual([p['canonical_sku'] for p in eu_only['products']], ['SKU-F-1'])

        with self.assertRaisesRegex(ValueError, '^unsupported_platform$'):
            self.catalog.get_catalog(platform='ebay')
        with self.assertRaisesRegex(ValueError, '^invalid_limit$'):
            self.catalog.get_catalog(limit=0)

        after = snapshot()
        self.assertEqual(before, after)

    def test_mcp_tool_specs_annotations_definitions_and_invoke(self):
        expected_names = [
            'commerce_canonical_catalog_get',
            'commerce_canonical_product_upsert',
            'commerce_market_listing_upsert',
        ]
        self.assertEqual([spec['name'] for spec in cc.TOOL_SPECS], expected_names)
        self.assertEqual(cc.READ_ONLY, frozenset({'commerce_canonical_catalog_get'}))
        self.assertEqual(
            cc.MCP_ANNOTATIONS['commerce_canonical_catalog_get'],
            {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False},
        )
        for write_name in ('commerce_canonical_product_upsert', 'commerce_market_listing_upsert'):
            self.assertEqual(
                cc.MCP_ANNOTATIONS[write_name],
                {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': False},
            )

        defs_plain = cc.definitions()
        defs_service = cc.definitions(schema, S)
        self.assertEqual([d[0] for d in defs_plain], expected_names)
        self.assertEqual([d[0] for d in defs_service], expected_names)
        for _, desc, inp in defs_service:
            self.assertTrue(isinstance(desc, str) and desc)
            self.assertEqual(inp['type'], 'object')
            self.assertIs(inp['additionalProperties'], False)

        # Module-level invoke() round-trip
        p = cc.invoke(
            'commerce_canonical_product_upsert',
            {
                'canonical_sku': 'SKU-MCP-01',
                'title': 'MCP Lamp',
                'category': 'general',
                'hs_code': '8504409580',
                'unit_cost_cny': '22.00',
                'status': 'active',
                'confirmed': True,
                'idempotency_key': 'mcp-p-1',
            },
            catalog=self.catalog,
            actor='mcp-op',
        )
        self.assertEqual(p['product']['actor'], 'mcp-op')

        l = cc.invoke(
            'commerce_market_listing_upsert',
            {
                'canonical_sku': 'SKU-MCP-01',
                'market_id': 'ozon_ru',
                'site_code': 'RU',
                'fulfillment_mode': 'OGL',
                'listing_state': 'active',
                'price_amount': '1990.00',
                'price_currency': 'RUB',
                'confirmed': True,
                'idempotency_key': 'mcp-l-1',
            },
            catalog=self.catalog,
            actor='mcp-op',
        )
        self.assertEqual(l['listing']['platform'], 'ozon')

        got = cc.invoke(
            'commerce_canonical_catalog_get',
            {'canonical_sku': 'SKU-MCP-01', 'as_of_date': '2026-06-01'},
            catalog=self.catalog,
        )
        self.assertEqual(got['count'], 1)
        self.assertEqual(got['products'][0]['listing_count'], 1)

        with self.assertRaisesRegex(ValueError, '^invalid_arguments$'):
            self.catalog.invoke('commerce_canonical_catalog_get', {'bogus': 1})
        with self.assertRaisesRegex(ValueError, '^unknown_canonical_catalog_tool$'):
            self.catalog.invoke('commerce_canonical_nonexistent', {})


if __name__ == '__main__':
    unittest.main()
