"""Offline unit & SQLite durability tests for Dual-Track Channel Content Policy & MENA Economics."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

COMMERCE_DIR = Path(__file__).resolve().parents[1]
if str(COMMERCE_DIR) not in sys.path:
    sys.path.insert(0, str(COMMERCE_DIR))

import channel_content_policy as ccp
from commerce_core import Core
import market_profiles


def _sqlite_snapshot(core: Core) -> tuple[int, dict[str, tuple[int, str]]]:
    with core.db() as db:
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


class ChannelContentPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.core = Core(Path(self.tmp.name) / 'commerce.sqlite')
        self.policy = ccp.ChannelContentPolicy(self.core)

    def tearDown(self):
        self.tmp.cleanup()

    def test_all_market_ids_classified_across_three_tracks_and_sea_deferred_blocked(self):
        # Verify complete partition of market_profiles.MARKET_IDS
        all_classified = (
            ccp.SHELF_SEARCH_MARKETS | ccp.CONTENT_COMMERCE_MARKETS | ccp.DEFERRED_MARKETS
        )
        self.assertEqual(all_classified, frozenset(market_profiles.MARKET_IDS))
        self.assertEqual(
            ccp.SHELF_SEARCH_MARKETS,
            frozenset({
                'ozon_ru', 'amazon_us', 'amazon_eu', 'amazon_me',
                'mercado_mx', 'mercado_br', 'mercado_cl', 'mercado_co',
            }),
        )
        self.assertEqual(
            ccp.CONTENT_COMMERCE_MARKETS,
            frozenset({'tiktok_us', 'tiktok_eu', 'tiktok_me'}),
        )
        self.assertEqual(ccp.DEFERRED_MARKETS, frozenset({'sea_deferred'}))

        for mid in ccp.SHELF_SEARCH_MARKETS:
            res = self.policy.evaluate(market_id=mid)
            self.assertEqual(res['policy_track'], 'shelf_search')
            self.assertEqual(res['trial_mode'], 'image_first_trial')
            self.assertFalse(res['day1_content_testing_allowed'])
            self.assertEqual(res['video_spend_status'], 'LOCKED')
            self.assertFalse(res['video_spend_allowed'])

        for mid in ccp.CONTENT_COMMERCE_MARKETS:
            res = self.policy.evaluate(market_id=mid)
            self.assertEqual(res['policy_track'], 'content_commerce')
            self.assertEqual(res['mena_off_platform'], mid == 'tiktok_me')
            self.assertEqual(res['policy_status'], 'BLOCKED')
            self.assertIn('budget_cap_missing', res['blocking_reasons'])

        sea = self.policy.evaluate(market_id='sea_deferred', canonical_sku='SKU-SEA-1')
        self.assertEqual(sea['policy_track'], 'sea_deferred')
        self.assertEqual(sea['policy_status'], 'DEFERRED_BLOCKED')
        self.assertEqual(sea['video_spend_status'], 'LOCKED')
        self.assertFalse(sea['video_spend_allowed'])
        self.assertFalse(sea['day1_content_testing_allowed'])
        self.assertEqual(sea['blocking_reasons'], ['sea_deferred_policy_blocked'])
        self.assertFalse(sea['plugin_interface']['business_logic_bundled'])
        self.assertTrue(sea['read_only'])
        self.assertFalse(sea['external_execution_allowed'])

        with self.assertRaisesRegex(ValueError, 'sea_deferred_policy_blocked'):
            self.policy.upsert_campaign(
                canonical_sku='SKU-SEA-1',
                market_id='sea_deferred',
                campaign_type='short_video',
                currency='USD',
                budget_cap='100',
                confirmed=True,
                idempotency_key='sea-block-1',
            )

    def test_shelf_search_image_first_and_video_unlock_requires_verified_orders_and_profit(self):
        # Missing delivery & settlement proof -> UNMEASURED / LOCKED (never fabricated 0)
        unmeasured = self.policy.evaluate(market_id='ozon_ru', canonical_sku='SKU-OZ-1')
        self.assertEqual(unmeasured['policy_status'], 'UNMEASURED')
        self.assertEqual(unmeasured['video_spend_status'], 'LOCKED')
        self.assertFalse(unmeasured['video_spend_allowed'])
        self.assertIn('delivered_orders_unmeasured', unmeasured['blocking_reasons'])
        self.assertIn('settlement_net_contribution_unmeasured', unmeasured['blocking_reasons'])

        # Settlement amount without currency stays UNMEASURED / LOCKED
        no_ccy = self.policy.evaluate(
            market_id='ozon_ru',
            delivered_orders=2,
            net_contribution_after_settlement='42.50',
        )
        self.assertEqual(no_ccy['policy_status'], 'UNMEASURED')
        self.assertFalse(no_ccy['video_spend_allowed'])
        self.assertIn('settlement_currency_missing', no_ccy['blocking_reasons'])

        # 0 delivered orders even with positive contribution -> BLOCKED / LOCKED
        zero_orders = self.policy.evaluate(
            market_id='amazon_us',
            delivered_orders=0,
            net_contribution_after_settlement='15.00',
            settlement_currency='USD',
            requested_video_spend='50.00',
        )
        self.assertEqual(zero_orders['policy_status'], 'BLOCKED')
        self.assertFalse(zero_orders['video_spend_allowed'])
        self.assertIn('delivered_orders_below_threshold', zero_orders['blocking_reasons'])
        self.assertIn('shelf_search_video_spend_locked', zero_orders['blocking_reasons'])

        # Zero or negative settled net contribution -> BLOCKED / LOCKED
        for bad_net in ('0', '-0.01', '-120.50'):
            with self.subTest(bad_net=bad_net):
                res = self.policy.evaluate(
                    market_id='mercado_mx',
                    delivered_orders=3,
                    net_contribution_after_settlement=bad_net,
                    settlement_currency='MXN',
                )
                self.assertEqual(res['policy_status'], 'BLOCKED')
                self.assertFalse(res['video_spend_allowed'])
                self.assertIn('net_contribution_non_positive', res['blocking_reasons'])

        # Currency mismatch between requested currency and settlement currency -> BLOCKED
        ccy_mis = self.policy.evaluate(
            market_id='ozon_ru',
            delivered_orders=2,
            net_contribution_after_settlement='100.00',
            settlement_currency='RUB',
            currency='CNY',
        )
        self.assertEqual(ccy_mis['policy_status'], 'BLOCKED')
        self.assertFalse(ccy_mis['video_spend_allowed'])
        self.assertIn('currency_mismatch', ccy_mis['blocking_reasons'])
        self.assertIsNone(ccy_mis['spend_summary'])
        self.assertEqual(ccy_mis['economics']['status'], 'blocked_currency_mismatch')

        # Verified delivered_orders >= 1 AND positive settled net contribution -> UNLOCKED
        unlocked = self.policy.evaluate(
            market_id='ozon_ru',
            canonical_sku='SKU-OZ-1',
            delivered_orders=1,
            net_contribution_after_settlement='18.75',
            settlement_currency='CNY',
            currency='CNY',
            budget_cap='200.00',
            requested_video_spend='120.00',
        )
        self.assertEqual(unlocked['policy_status'], 'UNLOCKED')
        self.assertEqual(unlocked['video_spend_status'], 'UNLOCKED')
        self.assertTrue(unlocked['video_spend_allowed'])
        self.assertEqual(unlocked['blocking_reasons'], [])
        self.assertEqual(unlocked['spend_summary']['committed_spend'], '120')
        self.assertEqual(unlocked['spend_summary']['remaining_budget'], '80')

        # Shelf-search campaign upsert enforces track & video unlock gate
        with self.assertRaisesRegex(ValueError, 'invalid_campaign_type_for_track'):
            self.policy.upsert_campaign(
                canonical_sku='SKU-OZ-1',
                market_id='ozon_ru',
                campaign_type='spark_ads',
                currency='CNY',
                budget_cap='100',
                confirmed=True,
                idempotency_key='oz-bad-type',
            )
        with self.assertRaisesRegex(ValueError, 'shelf_search_video_spend_locked'):
            self.policy.upsert_campaign(
                canonical_sku='SKU-OZ-1',
                market_id='ozon_ru',
                campaign_type='short_video',
                currency='CNY',
                budget_cap='100',
                confirmed=True,
                idempotency_key='oz-locked-video',
            )
        ok_video = self.policy.upsert_campaign(
            canonical_sku='SKU-OZ-1',
            market_id='ozon_ru',
            campaign_type='short_video',
            currency='CNY',
            budget_cap='200',
            ad_spend='50',
            delivered_orders=2,
            net_contribution_after_settlement='35.20',
            confirmed=True,
            idempotency_key='oz-unlocked-video',
        )
        self.assertEqual(ok_video['action'], 'created')
        self.assertEqual(ok_video['campaign']['checkout_channel'], 'marketplace_native')

    def test_content_commerce_day1_caps_and_mena_off_platform_bnpl_exact_decimal_economics(self):
        # TikTok US exact Decimal budget boundary (500.00 == 100.01 + 200.02 + 199.97)
        exact_ok = self.policy.evaluate(
            market_id='tiktok_us',
            checkout_channel='tiktok_shop_native',
            currency='USD',
            budget_cap='500.00',
            ad_spend='100.01',
            sample_cost='200.02',
            affiliate_commission='199.97',
        )
        self.assertEqual(exact_ok['policy_status'], 'ALLOWED')
        self.assertEqual(exact_ok['video_spend_status'], 'CAPPED_ALLOWED')
        self.assertTrue(exact_ok['day1_content_testing_allowed'])
        self.assertTrue(exact_ok['video_spend_allowed'])
        self.assertEqual(exact_ok['spend_summary']['committed_spend'], '500')
        self.assertEqual(exact_ok['spend_summary']['remaining_budget'], '0')
        self.assertTrue(exact_ok['spend_summary']['within_budget_cap'])
        # Economics must fail closed as unmeasured when revenue/cogs/fees omitted
        self.assertEqual(exact_ok['economics']['status'], 'unmeasured')
        self.assertEqual(
            exact_ok['economics']['missing_fields'],
            ['gross_revenue', 'cogs', 'platform_or_checkout_fee', 'bnpl_fee', 'shipping_and_returns'],
        )
        self.assertIsNone(exact_ok['economics']['net_contribution'])

        # Exceeding cap by 0.01 MUST block!
        over_cap = self.policy.evaluate(
            market_id='tiktok_us',
            checkout_channel='tiktok_shop_native',
            currency='USD',
            budget_cap='500.00',
            ad_spend='100.02',
            sample_cost='200.02',
            affiliate_commission='199.97',
        )
        self.assertEqual(over_cap['policy_status'], 'BLOCKED')
        self.assertFalse(over_cap['day1_content_testing_allowed'])
        self.assertFalse(over_cap['video_spend_allowed'])
        self.assertIn('budget_cap_exceeded', over_cap['blocking_reasons'])

        # Zero / negative budget cap blocked
        for bad_cap in ('0', '-50'):
            res_bad = self.policy.evaluate(market_id='tiktok_eu', currency='EUR', budget_cap=bad_cap)
            self.assertEqual(res_bad['policy_status'], 'BLOCKED')
            self.assertIn('budget_cap_must_be_positive', res_bad['blocking_reasons'])

        # MENA TikTok Spark Ads: native TikTok Shop checkout is unavailable -> BLOCKED
        me_native = self.policy.evaluate(
            market_id='tiktok_me',
            checkout_channel='tiktok_shop_native',
            currency='SAR',
            budget_cap='1000',
            ad_spend='200',
        )
        self.assertEqual(me_native['policy_status'], 'BLOCKED')
        self.assertFalse(me_native['day1_content_testing_allowed'])
        self.assertIn('tiktok_me_native_checkout_unavailable', me_native['blocking_reasons'])

        # MENA off-platform (Shopify / Salla / Zid + Tabby / Tamara) exact 8-term Decimal net contribution
        for storefront, bnpl in (('shopify', 'tabby'), ('salla', 'tamara'), ('zid', 'tabby')):
            with self.subTest(storefront=storefront, bnpl=bnpl):
                mena_ok = self.policy.evaluate(
                    market_id='tiktok_me',
                    checkout_channel=storefront,
                    bnpl_provider=bnpl,
                    currency='SAR',
                    budget_cap='1000.00',
                    gross_revenue='2450.50',
                    cogs='820.25',
                    platform_or_checkout_fee='73.52',
                    bnpl_fee='147.03',
                    ad_spend='420.10',
                    affiliate_commission='245.05',
                    sample_cost='115.40',
                    shipping_and_returns='189.15',
                )
                self.assertEqual(mena_ok['policy_status'], 'ALLOWED')
                self.assertEqual(mena_ok['trial_mode'], 'mena_off_platform_spark_ads_capped')
                self.assertTrue(mena_ok['mena_off_platform'])
                self.assertEqual(mena_ok['spend_summary']['committed_spend'], '780.55')
                self.assertEqual(mena_ok['spend_summary']['remaining_budget'], '219.45')
                self.assertEqual(mena_ok['economics']['status'], 'calculated')
                self.assertEqual(mena_ok['economics']['total_costs'], '2010.5')
                self.assertEqual(mena_ok['economics']['net_contribution'], '440')
                self.assertEqual(mena_ok['economics']['net_margin_pct'], '17.96')
                self.assertTrue(mena_ok['economics']['profitable'])

        # Omitting bnpl_fee MUST fail closed to unmeasured (never fabricated 0!)
        missing_bnpl = self.policy.evaluate(
            market_id='tiktok_me',
            checkout_channel='salla',
            bnpl_provider='tabby',
            currency='SAR',
            budget_cap='1000.00',
            gross_revenue='2450.50',
            cogs='820.25',
            platform_or_checkout_fee='73.52',
            ad_spend='420.10',
            affiliate_commission='245.05',
            sample_cost='115.40',
            shipping_and_returns='189.15',
        )
        self.assertEqual(missing_bnpl['economics']['status'], 'unmeasured')
        self.assertEqual(missing_bnpl['economics']['missing_fields'], ['bnpl_fee'])
        self.assertIsNone(missing_bnpl['economics']['net_contribution'])

        # Negative net contribution calculated honestly with warning
        mena_loss = self.policy.evaluate(
            market_id='tiktok_me',
            checkout_channel='shopify',
            bnpl_provider='tamara',
            currency='AED',
            budget_cap='1000',
            gross_revenue='800.00',
            cogs='350.00',
            platform_or_checkout_fee='25.00',
            bnpl_fee='48.00',
            ad_spend='300.00',
            affiliate_commission='80.00',
            sample_cost='60.00',
            shipping_and_returns='70.00',
        )
        self.assertEqual(mena_loss['economics']['status'], 'calculated')
        self.assertEqual(mena_loss['economics']['net_contribution'], '-133')
        self.assertFalse(mena_loss['economics']['profitable'])
        self.assertIn('content_campaign_net_contribution_non_positive', mena_loss['warnings'])

    def test_campaign_ledger_idempotency_optimistic_lock_concurrency_and_tamper_guards(self):
        # Fail-closed guards on upsert
        with self.assertRaisesRegex(ValueError, 'confirmation_required'):
            self.policy.upsert_campaign(
                canonical_sku='SKU-ME-1',
                market_id='tiktok_me',
                campaign_type='spark_ads_dtc',
                checkout_channel='salla',
                bnpl_provider='tabby',
                currency='SAR',
                budget_cap='1000',
                confirmed=False,
                idempotency_key='unconfirmed',
            )
        with self.assertRaisesRegex(ValueError, 'tiktok_me_native_checkout_unavailable'):
            self.policy.upsert_campaign(
                canonical_sku='SKU-ME-1',
                market_id='tiktok_me',
                campaign_type='spark_ads',
                checkout_channel='tiktok_shop_native',
                currency='SAR',
                budget_cap='1000',
                confirmed=True,
                idempotency_key='me-native-fail',
            )
        with self.assertRaisesRegex(ValueError, 'invalid_checkout_channel_for_campaign_type'):
            self.policy.upsert_campaign(
                canonical_sku='SKU-US-1',
                market_id='tiktok_us',
                campaign_type='spark_ads_dtc',
                checkout_channel='tiktok_shop_native',
                currency='USD',
                budget_cap='500',
                confirmed=True,
                idempotency_key='dtc-native-fail',
            )
        for bad_cap in (100.5, True, '1e2', 'NaN', 'Infinity'):
            with self.subTest(bad_cap=bad_cap), self.assertRaisesRegex(ValueError, 'invalid_budget_cap'):
                self.policy.upsert_campaign(
                    canonical_sku='SKU-ME-1',
                    market_id='tiktok_me',
                    campaign_type='spark_ads_dtc',
                    checkout_channel='shopify',
                    currency='SAR',
                    budget_cap=bad_cap,
                    confirmed=True,
                    idempotency_key=f'bad-cap-{bad_cap}',
                )
        with self.assertRaisesRegex(ValueError, 'invalid_currency'):
            self.policy.upsert_campaign(
                canonical_sku='SKU-ME-1',
                market_id='tiktok_me',
                campaign_type='spark_ads_dtc',
                checkout_channel='shopify',
                currency='ZZZ',
                budget_cap='100',
                confirmed=True,
                idempotency_key='bad-ccy-fail',
            )
        with self.assertRaisesRegex(ValueError, 'forbidden_metadata_key'):
            self.policy.upsert_campaign(
                canonical_sku='SKU-ME-1',
                market_id='tiktok_me',
                campaign_type='spark_ads_dtc',
                checkout_channel='shopify',
                currency='SAR',
                budget_cap='1000',
                metadata={'api_key': 'nope'},
                confirmed=True,
                idempotency_key='secret-meta-fail',
            )
        with self.assertRaisesRegex(ValueError, 'budget_cap_exceeded'):
            self.policy.upsert_campaign(
                canonical_sku='SKU-ME-1',
                market_id='tiktok_me',
                campaign_type='spark_ads_dtc',
                checkout_channel='shopify',
                currency='SAR',
                budget_cap='500',
                ad_spend='300',
                sample_cost='150',
                affiliate_commission='50.01',
                confirmed=True,
                idempotency_key='over-cap-write',
            )

        # Create + exact idempotent replay + conflict
        base = dict(
            campaign_id='camp-me-001',
            canonical_sku='SKU-ME-1',
            market_id='tiktok_me',
            campaign_type='spark_ads_dtc',
            checkout_channel='salla',
            bnpl_provider='tabby',
            currency='SAR',
            budget_cap='1000.00',
            ad_spend='300.00',
            sample_cost='100.00',
            affiliate_commission='80.00',
            status='active',
            metadata={'funnel': 'spark_to_salla'},
            confirmed=True,
            idempotency_key='me-create-1',
            actor='Synthetic Growth Owner',
        )
        created = self.policy.upsert_campaign(**base)
        self.assertEqual(created['action'], 'created')
        self.assertFalse(created['reused'])
        self.assertEqual(created['campaign']['revision'], 1)
        self.assertEqual(created['campaign']['committed_spend'], '480')
        self.assertEqual(created['campaign']['remaining_budget'], '520')

        replayed = self.policy.upsert_campaign(**base)
        self.assertTrue(replayed['reused'])
        self.assertEqual(replayed['campaign']['record_sha256'], created['campaign']['record_sha256'])

        with self.assertRaisesRegex(ValueError, 'idempotency_conflict'):
            self.policy.upsert_campaign(**{**base, 'ad_spend': '350.00'})

        # Optimistic lock required + immutability checks
        with self.assertRaisesRegex(ValueError, 'campaign_expected_record_sha256_required'):
            self.policy.upsert_campaign(**{**base, 'ad_spend': '350.00', 'idempotency_key': 'no-sha'})
        with self.assertRaisesRegex(ValueError, 'campaign_record_changed'):
            self.policy.upsert_campaign(
                **{**base, 'ad_spend': '350.00', 'expected_record_sha256': '0' * 64, 'idempotency_key': 'bad-sha'}
            )
        with self.assertRaisesRegex(ValueError, 'campaign_currency_immutable'):
            self.policy.upsert_campaign(
                **{
                    **base,
                    'currency': 'AED',
                    'expected_record_sha256': created['campaign']['record_sha256'],
                    'idempotency_key': 'ccy-change',
                }
            )

        # 6-thread concurrent optimistic-lock update race: exactly 1 succeeds, 5 fail with campaign_record_changed
        sha1 = created['campaign']['record_sha256']

        def _race(idx: int) -> str:
            try:
                self.policy.upsert_campaign(
                    **{
                        **base,
                        'ad_spend': str(310 + idx),
                        'expected_record_sha256': sha1,
                        'idempotency_key': f'race-{idx}',
                    }
                )
                return 'ok'
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(_race, range(6)))
        self.assertEqual(outcomes.count('ok'), 1)
        self.assertEqual(outcomes.count('campaign_record_changed'), 5)

        # Evaluate aggregates durable ledger spend + inline delta against cap
        agg_ok = self.policy.evaluate(
            market_id='tiktok_me',
            canonical_sku='SKU-ME-1',
            currency='SAR',
            ad_spend='100',
        )
        self.assertEqual(agg_ok['policy_status'], 'ALLOWED')
        self.assertEqual(len(agg_ok['campaigns']), 1)

        agg_over = self.policy.evaluate(
            market_id='tiktok_me',
            canonical_sku='SKU-ME-1',
            currency='SAR',
            ad_spend='600',
        )
        self.assertEqual(agg_over['policy_status'], 'BLOCKED')
        self.assertIn('budget_cap_exceeded', agg_over['blocking_reasons'])

        # Multi-currency ledger campaigns fail closed cleanly (never silently summed)
        self.policy.upsert_campaign(
            campaign_id='camp-me-002',
            canonical_sku='SKU-ME-1',
            market_id='tiktok_me',
            campaign_type='affiliate_sample',
            checkout_channel='zid',
            bnpl_provider='tamara',
            currency='AED',
            budget_cap='500',
            sample_cost='100',
            confirmed=True,
            idempotency_key='me-create-aed',
        )
        multi = self.policy.evaluate(market_id='tiktok_me', canonical_sku='SKU-ME-1')
        self.assertEqual(multi['policy_status'], 'BLOCKED')
        self.assertIn('campaign_currency_mismatch', multi['blocking_reasons'])
        self.assertIsNone(multi['spend_summary'])
        self.assertEqual(multi['economics']['status'], 'blocked_currency_mismatch')

        # Cancelling a campaign makes it terminal and blocks evaluation via campaign_id
        c2 = self.policy.evaluate(market_id='tiktok_me', campaign_id='camp-me-002')['campaigns'][0]
        cancelled = self.policy.upsert_campaign(
            campaign_id='camp-me-002',
            canonical_sku='SKU-ME-1',
            market_id='tiktok_me',
            campaign_type='affiliate_sample',
            checkout_channel='zid',
            bnpl_provider='tamara',
            currency='AED',
            budget_cap='500',
            status='cancelled',
            expected_record_sha256=c2['record_sha256'],
            confirmed=True,
            idempotency_key='me-cancel-2',
        )
        self.assertEqual(cancelled['campaign']['status'], 'cancelled')
        with self.assertRaisesRegex(ValueError, 'campaign_status_terminal'):
            self.policy.upsert_campaign(
                campaign_id='camp-me-002',
                canonical_sku='SKU-ME-1',
                market_id='tiktok_me',
                campaign_type='affiliate_sample',
                checkout_channel='zid',
                bnpl_provider='tamara',
                currency='AED',
                budget_cap='500',
                status='active',
                expected_record_sha256=cancelled['campaign']['record_sha256'],
                confirmed=True,
                idempotency_key='me-reopen-2',
            )
        eval_cancelled = self.policy.evaluate(market_id='tiktok_me', campaign_id='camp-me-002')
        self.assertEqual(eval_cancelled['policy_status'], 'BLOCKED')
        self.assertIn('campaign_cancelled', eval_cancelled['blocking_reasons'])

        # Direct SQLite tampering MUST fail closed (channel_campaign_corrupt_record)
        with self.core.atomic() as db:
            db.execute("UPDATE channel_content_campaigns SET ad_spend='0' WHERE campaign_id='camp-me-001'")
        with self.assertRaisesRegex(ValueError, 'channel_campaign_corrupt_record'):
            self.policy.evaluate(market_id='tiktok_me', campaign_id='camp-me-001')

    def test_read_only_evaluate_performs_zero_sqlite_writes_across_all_tracks(self):
        self.policy.upsert_campaign(
            campaign_id='camp-ro-1',
            canonical_sku='SKU-RO-1',
            market_id='tiktok_me',
            campaign_type='spark_ads_dtc',
            checkout_channel='shopify',
            bnpl_provider='tabby',
            currency='SAR',
            budget_cap='800',
            ad_spend='200',
            sample_cost='50',
            affiliate_commission='40',
            confirmed=True,
            idempotency_key='ro-seed-1',
        )
        ver_before, snap_before = _sqlite_snapshot(self.core)

        self.policy.evaluate(market_id='ozon_ru', canonical_sku='SKU-RO-1', delivered_orders=1, net_contribution_after_settlement='25', settlement_currency='CNY')
        self.policy.evaluate(market_id='tiktok_me', canonical_sku='SKU-RO-1', currency='SAR')
        self.policy.evaluate(market_id='tiktok_me', campaign_id='camp-ro-1')
        self.policy.evaluate(market_id='sea_deferred', canonical_sku='SKU-RO-1')

        ver_after, snap_after = _sqlite_snapshot(self.core)
        self.assertEqual(ver_before, ver_after)
        self.assertEqual(snap_before, snap_after)

    def test_mcp_tool_specs_annotations_definitions_and_invoke(self):
        self.assertEqual(ccp.READ_ONLY, frozenset({'commerce_channel_content_policy_evaluate'}))
        self.assertEqual(len(ccp.TOOL_SPECS), 2)
        self.assertEqual(
            ccp.MCP_ANNOTATIONS,
            {
                'commerce_channel_content_policy_evaluate': {
                    'readOnlyHint': True,
                    'destructiveHint': False,
                    'openWorldHint': False,
                },
                'commerce_channel_campaign_upsert': {
                    'readOnlyHint': False,
                    'destructiveHint': False,
                    'openWorldHint': False,
                },
            },
        )
        raw_defs = ccp.definitions()
        self.assertEqual(
            [name for name, _, _ in raw_defs],
            ['commerce_channel_content_policy_evaluate', 'commerce_channel_campaign_upsert'],
        )
        # Ensure deep copy (mutating returned schema does not mutate TOOL_SPECS)
        raw_defs[0][2]['properties']['extra'] = {'type': 'string'}
        self.assertNotIn('extra', ccp.TOOL_SPECS[0]['inputSchema']['properties'])

        wrapped = ccp.definitions(
            schema=lambda props, req: {'type': 'object', 'properties': props, 'required': req, 'additionalProperties': False}
        )
        self.assertEqual(len(wrapped), 2)

        # Invoke dispatch + unknown tool / extra arg fail-closed
        eval_res = self.policy.invoke(
            'commerce_channel_content_policy_evaluate',
            {'market_id': 'ozon_ru'},
        )
        self.assertEqual(eval_res['schema'], ccp.SCHEMA_EVALUATE)

        ups_res = self.policy.invoke(
            'commerce_channel_campaign_upsert',
            {
                'canonical_sku': 'SKU-MCP-1',
                'market_id': 'tiktok_us',
                'campaign_type': 'affiliate_sample',
                'currency': 'USD',
                'budget_cap': '300',
                'sample_cost': '75',
                'confirmed': True,
                'idempotency_key': 'mcp-ups-1',
            },
        )
        self.assertEqual(ups_res['schema'], ccp.SCHEMA_CAMPAIGN_UPSERT)

        class _FakeSvc:
            channel_content_policy = self.policy

        via_svc = ccp.invoke(_FakeSvc(), 'commerce_channel_content_policy_evaluate', {'market_id': 'sea_deferred'})
        self.assertEqual(via_svc['policy_status'], 'DEFERRED_BLOCKED')

        with self.assertRaisesRegex(ValueError, 'channel_content_policy_unavailable'):
            ccp.invoke(object(), 'commerce_channel_content_policy_evaluate', {'market_id': 'ozon_ru'})
        with self.assertRaisesRegex(ValueError, 'unknown_channel_content_policy_tool'):
            self.policy.invoke('commerce_unknown_tool', {})
        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            self.policy.invoke('commerce_channel_content_policy_evaluate', {'market_id': 'ozon_ru', 'bogus': 1})
        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            self.policy.invoke('commerce_channel_content_policy_evaluate', {})
        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            self.policy.invoke('commerce_channel_campaign_upsert', {'canonical_sku': 'SKU-1'})

    def test_verifier_regressions_terminal_cancelled_and_completed_paused_cap_isolation(self):
        # 1a. Cannot create a brand-new campaign directly in 'cancelled' status (nor bypass cap)
        with self.assertRaisesRegex(ValueError, 'invalid_campaign_status'):
            self.policy.upsert_campaign(
                canonical_sku='SKU-TERM-1',
                market_id='tiktok_us',
                campaign_type='short_video',
                currency='USD',
                budget_cap='100',
                ad_spend='99999',
                status='cancelled',
                confirmed=True,
                idempotency_key='create-cancelled-fail',
            )

        # 1b. Cancelling an existing campaign cannot sneak in over-cap spend
        c_act = self.policy.upsert_campaign(
            campaign_id='camp-term-1',
            canonical_sku='SKU-TERM-1',
            market_id='tiktok_us',
            campaign_type='short_video',
            currency='USD',
            budget_cap='100',
            ad_spend='50',
            status='active',
            confirmed=True,
            idempotency_key='term-create',
        )['campaign']
        with self.assertRaisesRegex(ValueError, 'budget_cap_exceeded'):
            self.policy.upsert_campaign(
                campaign_id='camp-term-1',
                canonical_sku='SKU-TERM-1',
                market_id='tiktok_us',
                campaign_type='short_video',
                currency='USD',
                budget_cap='100',
                ad_spend='999',
                status='cancelled',
                expected_record_sha256=c_act['record_sha256'],
                confirmed=True,
                idempotency_key='cancel-over-cap',
            )

        # 1c. Once cancelled, ANY further mutation (even keeping status='cancelled') raises campaign_status_terminal
        c_can = self.policy.upsert_campaign(
            campaign_id='camp-term-1',
            canonical_sku='SKU-TERM-1',
            market_id='tiktok_us',
            campaign_type='short_video',
            currency='USD',
            budget_cap='100',
            ad_spend='50',
            status='cancelled',
            expected_record_sha256=c_act['record_sha256'],
            confirmed=True,
            idempotency_key='cancel-ok',
        )['campaign']
        with self.assertRaisesRegex(ValueError, 'campaign_status_terminal'):
            self.policy.upsert_campaign(
                campaign_id='camp-term-1',
                canonical_sku='SKU-TERM-1',
                market_id='tiktok_us',
                campaign_type='short_video',
                currency='USD',
                budget_cap='500',
                ad_spend='400',
                status='cancelled',
                expected_record_sha256=c_can['record_sha256'],
                confirmed=True,
                idempotency_key='mutate-cancelled-fail',
            )

        # 2a. Completed campaign's unused budget_cap MUST NOT subsidize an active maxed-out campaign
        self.policy.upsert_campaign(
            campaign_id='camp-pool-done',
            canonical_sku='SKU-POOL',
            market_id='tiktok_us',
            campaign_type='short_video',
            currency='USD',
            budget_cap='500',
            ad_spend='50',
            status='completed',
            confirmed=True,
            idempotency_key='pool-done',
        )
        self.policy.upsert_campaign(
            campaign_id='camp-pool-active',
            canonical_sku='SKU-POOL',
            market_id='tiktok_us',
            campaign_type='short_video',
            currency='USD',
            budget_cap='100',
            ad_spend='100',
            status='active',
            confirmed=True,
            idempotency_key='pool-active',
        )
        pooled = self.policy.evaluate(
            market_id='tiktok_us',
            canonical_sku='SKU-POOL',
            currency='USD',
            requested_video_spend='300',
        )
        self.assertEqual(pooled['policy_status'], 'BLOCKED')
        self.assertFalse(pooled['day1_content_testing_allowed'])
        self.assertIn('budget_cap_exceeded', pooled['blocking_reasons'])
        self.assertEqual(pooled['spend_summary']['budget_cap'], '100')
        self.assertEqual(pooled['spend_summary']['committed_spend'], '400')

        # 2b. Paused-only SKU grants zero active cap headroom and rejects requested video spend by campaign_id
        self.policy.upsert_campaign(
            campaign_id='camp-paused-1',
            canonical_sku='SKU-PAUSED',
            market_id='tiktok_us',
            campaign_type='short_video',
            currency='USD',
            budget_cap='500',
            ad_spend='50',
            status='paused',
            confirmed=True,
            idempotency_key='paused-only',
        )
        paused_sku = self.policy.evaluate(market_id='tiktok_us', canonical_sku='SKU-PAUSED', currency='USD')
        self.assertEqual(paused_sku['policy_status'], 'BLOCKED')
        self.assertIn('budget_cap_missing', paused_sku['blocking_reasons'])

        paused_by_id = self.policy.evaluate(
            market_id='tiktok_us',
            campaign_id='camp-paused-1',
            requested_video_spend='10',
        )
        self.assertEqual(paused_by_id['policy_status'], 'BLOCKED')
        self.assertIn('campaign_not_active', paused_by_id['blocking_reasons'])

        # 3. Parity polish: ChannelContentPolicy accepts a service-like wrapper exposing .core
        class _Wrap:
            def __init__(self, core):
                self.core = core

        wrapped = ccp.ChannelContentPolicy(_Wrap(self.core))
        self.assertIs(wrapped.core, self.core)
        self.assertEqual(wrapped.evaluate(market_id='sea_deferred')['policy_status'], 'DEFERRED_BLOCKED')


if __name__ == '__main__':
    unittest.main()
