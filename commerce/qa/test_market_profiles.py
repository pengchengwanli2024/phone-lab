"""Offline unit tests for multi-region market compliance, tax, and exact-Decimal unit economics."""
from decimal import Decimal
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'commerce'))

import market_profiles as mp


class MarketCatalogTests(unittest.TestCase):
    def test_default_list_orders_by_priority_and_excludes_deferred_sea(self):
        result = mp.list_markets()
        self.assertEqual(result['schema'], mp.LIST_SCHEMA)
        self.assertFalse(result['include_deferred'])
        self.assertFalse(result['external_execution_allowed'])
        self.assertEqual(result['deferred_count'], 1)
        self.assertEqual(result['deferred_market_ids'], ['sea_deferred'])

        ids = [m['market_id'] for m in result['markets']]
        self.assertEqual(ids, [
            'ozon_ru',
            'amazon_us', 'amazon_eu', 'amazon_me',
            'tiktok_us', 'tiktok_eu', 'tiktok_me',
            'mercado_mx', 'mercado_br', 'mercado_cl', 'mercado_co',
        ])
        self.assertEqual(result['markets'][0]['priority_tier'], 'tier_1_active')
        self.assertTrue(all(m['recommended_now'] for m in result['markets']))

    def test_include_deferred_places_sea_last_with_tier_4_metadata(self):
        result = mp.list_markets(include_deferred=True)
        self.assertEqual(result['count'], 12)
        last = result['markets'][-1]
        self.assertEqual(last['market_id'], 'sea_deferred')
        self.assertEqual(last['priority_tier'], 'deferred_tier_4')
        self.assertFalse(last['recommended_now'])
        self.assertEqual(last['priority_rank'], 99)

    def test_platform_and_region_filters_and_invalid_inputs(self):
        latam = mp.list_markets(region='latam')
        self.assertEqual([m['market_id'] for m in latam['markets']],
                         ['mercado_mx', 'mercado_br', 'mercado_cl', 'mercado_co'])
        tiktok = mp.list_markets(platform='tiktok')
        self.assertEqual([m['market_id'] for m in tiktok['markets']],
                         ['tiktok_us', 'tiktok_eu', 'tiktok_me'])
        with self.assertRaises(ValueError):
            mp.list_markets(include_deferred='yes')  # type: ignore[arg-type]


class CompliancePreflightTests(unittest.TestCase):
    def test_ozon_ru_ogl_vs_fbp_and_regulated_category(self):
        hold = mp.compliance_preflight('ozon_ru', 'cosmetics_personal_care', 'FBP',
                                       declared_certs=['HS_CODE', 'RU_LABELING'], entity_type='cross_border')
        self.assertEqual(hold['status'], 'HOLD')
        self.assertIn('EAC', hold['missing_certifications'])
        self.assertIn('CHESTNY_ZNAK', hold['missing_certifications'])
        self.assertTrue(any(w['code'] == 'ozon_auto_action_price_floor' for w in hold['risk_warnings']))

        ready = mp.compliance_preflight('ozon_ru', 'cosmetics_personal_care', 'FBP',
                                        declared_certs=['hs_code', 'ru_labeling', 'eac', 'chestny_znak'],
                                        entity_type='cross_border')
        self.assertEqual(ready['status'], 'READY')
        self.assertEqual(ready['missing_certifications'], [])
        self.assertFalse(ready['external_execution_allowed'])

    def test_amazon_us_eu_me_compliance_gates(self):
        us_hold = mp.compliance_preflight('amazon_us', 'toys_kids', 'FBA', entity_type='cross_border')
        self.assertEqual(us_hold['status'], 'HOLD')
        self.assertEqual(set(us_hold['missing_certifications']), {'HTS_10', 'CPSC_CPC'})
        us_ready = mp.compliance_preflight('amazon_us', 'toys_kids', 'FBA',
                                           declared_certs=['HTS_10', 'CPC'], entity_type='cross_border')
        self.assertEqual(us_ready['status'], 'READY')

        eu_hold = mp.compliance_preflight('amazon_eu', 'electronics', 'Pan-EU',
                                          declared_certs=['EU_VAT'], entity_type='cross_border')
        self.assertEqual(eu_hold['status'], 'HOLD')
        self.assertEqual(set(eu_hold['missing_certifications']),
                         {'EPR_PACKAGING', 'GPSR_EU_RP', 'CE_UKCA', 'EPR_WEEE'})
        self.assertTrue(any(w['code'] == 'amazon_pan_eu_multi_vat' for w in eu_hold['risk_warnings']))
        self.assertTrue(any(w['code'] == 'eu_eur150_de_minimis_removed' for w in eu_hold['risk_warnings']))

        eu_ready = mp.compliance_preflight('amazon_eu', 'electronics', 'Pan-EU',
                                           declared_certs=['EU_VAT', 'LUCID', 'GPSR', 'CE', 'WEEE'],
                                           entity_type='cross_border')
        self.assertEqual(eu_ready['status'], 'READY')

        me_hold = mp.compliance_preflight('amazon_me', 'cosmetics_personal_care', 'FBA',
                                          declared_certs=['UAE_VAT'], entity_type='cross_border')
        self.assertEqual(me_hold['status'], 'HOLD')
        self.assertEqual(set(me_hold['missing_certifications']), {'SABER_SASO_ESMA', 'SFDA'})
        self.assertTrue(any(w['code'] == 'me_cod_return_risk' for w in me_hold['risk_warnings']))

        me_stop = mp.compliance_preflight('amazon_me', 'general', 'FBA',
                                          declared_certs=['ZATCA_VAT', 'SABER'], entity_type='individual')
        self.assertEqual(me_stop['status'], 'STOP')
        self.assertIn('amazon_me_fba_requires_commercial_entity', me_stop['blocking_reasons'])

    def test_tiktok_us_eu_me_compliance_and_me_native_stop(self):
        us = mp.compliance_preflight('tiktok_us', 'food_supplements', 'FBT',
                                     declared_certs=['HTS_10', 'FDA'], entity_type='cross_border')
        self.assertEqual(us['status'], 'READY')
        warn_codes = {w['code'] for w in us['risk_warnings']}
        self.assertIn('tiktok_sps_vtr_sla', warn_codes)
        self.assertIn('tiktok_affiliate_sample_burn', warn_codes)

        eu = mp.compliance_preflight('tiktok_eu', 'battery_powered', '3PL',
                                     declared_certs=['EU_VAT', 'GPSR_EU_RP', 'EPR_LUCID', 'CE', 'EPR_BATTERY'],
                                     entity_type='cross_border')
        self.assertEqual(eu['status'], 'READY')

        me_stop = mp.compliance_preflight('tiktok_me', 'general', 'FBT', entity_type='cross_border')
        self.assertEqual(me_stop['status'], 'STOP')
        self.assertIn('tiktok_me_native_shop_not_launched', me_stop['blocking_reasons'])

        me_dtc = mp.compliance_preflight('tiktok_me', 'cosmetics_personal_care', 'OFF_PLATFORM_DTC',
                                         declared_certs=['KSA_VAT', 'SABER', 'DTC_STOREFRONT', 'SFDA'],
                                         entity_type='cross_border')
        self.assertEqual(me_dtc['status'], 'READY')
        self.assertTrue(any(w['code'] == 'tiktok_me_cod_return_risk' for w in me_dtc['risk_warnings']))

    def test_mercado_libre_mx_br_cl_co_and_reputation_and_sea_deferred(self):
        mx_stop = mp.compliance_preflight('mercado_mx', 'general', 'FULL', entity_type='individual')
        self.assertEqual(mx_stop['status'], 'STOP')
        self.assertIn('mercado_mx_full_requires_rfc_ior', mx_stop['blocking_reasons'])

        mx_red = mp.compliance_preflight('mercado_mx', 'general', 'CBT',
                                         declared_certs=['MX_RFC'], entity_type='cross_border',
                                         reputation_level='red')
        self.assertEqual(mx_red['status'], 'STOP')
        self.assertIn('mercado_reputation_red_blocked', mx_red['blocking_reasons'])

        mx_cbt_no_rfc = mp.compliance_preflight('mercado_mx', 'general', 'CBT',
                                                declared_certs=['MX_CBT_T1_DECLARED'],
                                                entity_type='cross_border', reputation_level='green')
        self.assertEqual(mx_cbt_no_rfc['status'], 'READY')
        self.assertTrue(any(w['code'] == 'mercado_mx_rfc_withholding' for w in mx_cbt_no_rfc['risk_warnings']))

        br_stop = mp.compliance_preflight('mercado_br', 'general', 'FULL', entity_type='cross_border')
        self.assertEqual(br_stop['status'], 'STOP')
        self.assertIn('mercado_br_full_requires_local_cnpj', br_stop['blocking_reasons'])

        br_cbt_hold = mp.compliance_preflight('mercado_br', 'electronics', 'CBT',
                                              declared_certs=['REMESSA_CONFORME'],
                                              entity_type='cross_border', order_value_usd='65',
                                              reputation_level='green')
        self.assertEqual(br_cbt_hold['status'], 'HOLD')
        self.assertEqual(set(br_cbt_hold['missing_certifications']), {'ANATEL', 'INMETRO'})
        self.assertTrue(any(w['code'] == 'brazil_remessa_above_usd50' for w in br_cbt_hold['risk_warnings']))
        br_rf = mp.compliance_preflight('mercado_br', 'wireless_rf', 'CBT',
                                        declared_certs=['REMESSA_CONFORME', 'ANATEL'],
                                        entity_type='cross_border', reputation_level='green')
        self.assertEqual(br_rf['status'], 'READY')

        cl_hold = mp.compliance_preflight('mercado_cl', 'electronics', 'CBT',
                                          declared_certs=['CL_CBT_CUSTOMS'], entity_type='cross_border')
        self.assertEqual(cl_hold['status'], 'HOLD')
        self.assertIn('SEC_CL', cl_hold['missing_certifications'])
        self.assertTrue(any(g['code'] == 'REPUTATION_THERMOMETER' and g['tag'] == 'UNKNOWN'
                            for g in cl_hold['conditional_gates']))

        cl_yellow = mp.compliance_preflight('mercado_cl', 'general', 'CBT',
                                            declared_certs=['CL_CBT_CUSTOMS'], entity_type='cross_border',
                                            reputation_level='yellow')
        self.assertEqual(cl_yellow['status'], 'READY')
        self.assertTrue(any(w['code'] == 'mercado_reputation_yellow' for w in cl_yellow['risk_warnings']))

        co_hold = mp.compliance_preflight('mercado_co', 'cosmetics_personal_care', 'FULL',
                                          declared_certs=['CO_RUT_NIT'], entity_type='local_entity')
        self.assertEqual(co_hold['status'], 'HOLD')
        self.assertIn('INVIMA', co_hold['missing_certifications'])
        co_yellow = mp.compliance_preflight('mercado_co', 'general', 'CBT',
                                            declared_certs=['CO_CBT_DIAN'], entity_type='cross_border',
                                            reputation_level='yellow')
        self.assertTrue(any(w['code'] == 'mercado_reputation_yellow' for w in co_yellow['risk_warnings']))

        sea = mp.compliance_preflight('sea_deferred', 'general', 'CROSS_BORDER', entity_type='cross_border')
        self.assertEqual(sea['status'], 'HOLD')
        self.assertFalse(sea['recommended_now'])
        self.assertEqual(sea['priority_tier'], 'deferred_tier_4')
        self.assertTrue(any(w['code'] == 'deferred_tier_4_market' for w in sea['risk_warnings']))

    def test_prohibited_and_unrecognized_categories_and_undeclared_entity(self):
        stop = mp.compliance_preflight('amazon_us', 'prohibited_weapons', 'FBA',
                                       declared_certs=['HTS_10'], entity_type='local_entity')
        self.assertEqual(stop['status'], 'STOP')
        self.assertIn('prohibited_category:prohibited_weapons', stop['blocking_reasons'])

        custom = mp.compliance_preflight('amazon_us', 'custom_niche_device', 'FBA',
                                         declared_certs=['HTS_10'], entity_type='local_entity')
        self.assertEqual(custom['status'], 'HOLD')
        self.assertIn('CATEGORY_COMPLIANCE_CLASSIFICATION', custom['missing_certifications'])

        no_entity = mp.compliance_preflight('amazon_us', 'general', 'FBA', declared_certs=['HTS_10'])
        self.assertEqual(no_entity['status'], 'HOLD')
        self.assertTrue(any(g['code'] == 'ENTITY_TYPE_UNDECLARED' and g['tag'] == 'UNKNOWN'
                            for g in no_entity['conditional_gates']))


class UnitEconomicsTests(unittest.TestCase):
    def _assert_break_even_invariant(self, payload, result):
        """Plugging calculated break_even_price back in must yield non-negative net contribution."""
        be = result['break_even_price']
        self.assertIsNotNone(be)
        recheck = mp.calculate_unit_economics({**payload, 'gross_price': be})
        self.assertEqual(recheck['status'], 'CALCULATED')
        self.assertGreaterEqual(Decimal(recheck['net_contribution']), Decimal('0.00'))

    def test_missing_rates_return_hold_never_fabricated_zero(self):
        res = mp.calculate_unit_economics({
            'market_id': 'amazon_eu',
            'gross_price': '100',
            'cogs': '20',
            'referral_fee_rate': '0.15',
            'fulfillment_fee': '5',
            # storage_fee, return_rate, return_loss_per_return, ad_rate, vat_rate intentionally missing
        })
        self.assertEqual(res['status'], 'HOLD')
        self.assertEqual(set(res['missing_fields']),
                         {'storage_fee', 'return_rate', 'return_loss_per_return', 'ad_rate', 'vat_rate'})
        self.assertIsNone(res['net_contribution'])
        self.assertIsNone(res['tax_or_withholding'])
        self.assertIsNone(res['break_even_price'])
        self.assertEqual(res['field_tags']['vat_rate'], 'UNKNOWN')
        self.assertEqual(res['field_tags']['storage_fee'], 'UNKNOWN')

    def test_fx_conversion_guard_blocks_silent_conversion_and_supports_explicit_fx(self):
        hold = mp.calculate_unit_economics({
            'market_id': 'amazon_us',
            'currency': 'USD',
            'cogs_currency': 'CNY',
            'gross_price': '40',
            'cogs': '35',
            'referral_fee_rate': '0.15',
            'fulfillment_fee': '5',
            'storage_fee': '0.50',
            'return_rate': '0.05',
            'return_loss_per_return': '4',
            'ad_rate': '0.10',
            'tax_rate': '0.10',
        })
        self.assertEqual(hold['status'], 'HOLD')
        self.assertEqual(hold['missing_fields'], ['fx_rate'])
        self.assertIsNone(hold['cogs_converted'])

        calc_div = mp.calculate_unit_economics({
            'market_id': 'amazon_us',
            'currency': 'USD',
            'cogs_currency': 'CNY',
            'fx_rate': '7',
            'fx_direction': 'cogs_per_target',
            'gross_price': '40',
            'cogs': '35',
            'referral_fee_rate': '0.15',
            'fulfillment_fee': '5',
            'storage_fee': '0.50',
            'return_rate': '0.05',
            'return_loss_per_return': '4',
            'ad_rate': '0.10',
            'tax_rate': '0.10',
        })
        self.assertEqual(calc_div['status'], 'CALCULATED')
        self.assertEqual(calc_div['cogs_converted'], '5.00')
        # 40 - 6(ref) - 5(fulf) - 0.50(stor) - 4(tax) - 4(ad) - (0.05*44=2.20)(ret) - 5(cogs) = 13.30
        self.assertEqual(calc_div['net_contribution'], '13.30')
        self.assertEqual(calc_div['contribution_margin_pct'], '33.25')

        calc_mul = mp.calculate_unit_economics({
            'market_id': 'amazon_us',
            'currency': 'USD',
            'cogs_currency': 'CNY',
            'fx_rate': '0.14',
            'fx_direction': 'target_per_cogs',
            'gross_price': '40',
            'cogs': '35',
            'referral_fee_rate': '0.15',
            'fulfillment_fee': '5',
            'storage_fee': '0.50',
            'return_rate': '0.05',
            'return_loss_per_return': '4',
            'ad_rate': '0.10',
            'tax_rate': '0.10',
        })
        self.assertEqual(calc_mul['cogs_converted'], '4.90')
        self.assertEqual(calc_mul['net_contribution'], '13.40')

        with self.assertRaisesRegex(ValueError, 'same_currency_must_be_one'):
            mp.calculate_unit_economics({
                'market_id': 'amazon_us', 'currency': 'USD', 'cogs_currency': 'USD', 'fx_rate': '1.2',
            })

    def test_brazil_remessa_conforme_and_icms_por_dentro_cascading(self):
        # 20% federal duty + 20% ICMS por dentro => 50.00% exact effective tax (NOT 40%)
        payload = {
            'market_id': 'mercado_br',
            'currency': 'USD',
            'gross_price': '100',
            'cogs': '10',
            'referral_fee_rate': '0.12',
            'fulfillment_fee': '5',
            'storage_fee': '0',
            'return_rate': '0.05',
            'return_loss_per_return': '2',
            'ad_rate': '0.03',
            'import_duty_rate': '0.20',
            'icms_rate': '0.20',
        }
        res = mp.calculate_unit_economics(payload)
        self.assertEqual(res['status'], 'CALCULATED')
        self.assertEqual(res['breakdown']['federal_import_duty'], '20.00')
        self.assertEqual(res['breakdown']['icms_por_dentro_base'], '150.00')
        self.assertEqual(res['breakdown']['icms_amount'], '30.00')
        self.assertEqual(res['tax_or_withholding'], '50.00')
        self.assertEqual(res['breakdown']['effective_tax_rate_pct'], '50.00')
        # 100 - 12(ref) - 5(fulf) - 0(stor) - 50(tax) - 3(ad) - 5.10(ret) - 10(cogs) = 14.90
        self.assertEqual(res['net_contribution'], '14.90')
        self._assert_break_even_invariant(payload, res)

        # 0% federal duty + 20% ICMS por dentro => 25.00% exact effective tax
        zero_duty = mp.calculate_unit_economics({**payload, 'import_duty_rate': '0'})
        self.assertEqual(zero_duty['breakdown']['icms_por_dentro_base'], '125.00')
        self.assertEqual(zero_duty['tax_or_withholding'], '25.00')
        self.assertEqual(zero_duty['breakdown']['effective_tax_rate_pct'], '25.00')

        # > USD 50: 60% duty minus USD 20 credit + 17% ICMS por dentro
        # Duty = 40; ICMS base = 140/0.83 = 168.674698...; ICMS = 28.674698...; Total tax = 68.67
        over50 = {
            **payload,
            'import_duty_rate': '0.60',
            'import_duty_credit': '20',
            'icms_rate': '0.17',
        }
        over50_res = mp.calculate_unit_economics(over50)
        self.assertEqual(over50_res['breakdown']['federal_import_duty'], '40.00')
        self.assertEqual(over50_res['breakdown']['icms_por_dentro_base'], '168.67')
        self.assertEqual(over50_res['breakdown']['icms_amount'], '28.67')
        self.assertEqual(over50_res['tax_or_withholding'], '68.67')
        # Combined high-tier marginal rate = 0.12 + 0.03 + 0.05 + 0.77/0.83 > 100%,
        # yet at small fixed cost (15.10), segment 0 (P <= 33.33) DOES break even!
        self._assert_break_even_invariant(over50, over50_res)

        # When fixed cost exceeds segment 0 capacity AND segment 1 slope <= 0, no finite break-even exists
        impossible = mp.calculate_unit_economics({**over50, 'cogs': '35'})
        self.assertIsNone(impossible['break_even_price'])
        self.assertEqual(impossible['field_tags']['break_even_price'], 'UNKNOWN')
        self.assertTrue(any(w['code'] == 'impossible_break_even_rate_exceeds_100_pct'
                            for w in impossible['warnings']))

        # Regression: cent-rounding overshoot across the C/d kink into negative-slope Segment 1
        kink_overshoot = mp.calculate_unit_economics({
            'market_id': 'mercado_br',
            'currency': 'USD',
            'gross_price': '40',
            'cogs': '18.333',
            'referral_fee_rate': '0.12',
            'fulfillment_fee': '0',
            'storage_fee': '0',
            'return_rate': '0.05',
            'return_loss_per_return': '0',
            'ad_rate': '0.03',
            'import_duty_rate': '3.0',
            'import_duty_credit': '100',
            'icms_rate': '0.20',
        })
        self.assertIsNone(kink_overshoot['break_even_price'])
        self.assertTrue(any(w['code'] == 'impossible_break_even_rate_exceeds_100_pct'
                            for w in kink_overshoot['warnings']))

        # Regression: cent-rounding overshoot into POSITIVE-slope Segment 1 still obeys break-even invariant
        kink_pos = {
            'market_id': 'mercado_br',
            'currency': 'USD',
            'gross_price': '50',
            'cogs': '18.333',
            'referral_fee_rate': '0.12',
            'fulfillment_fee': '0',
            'storage_fee': '0',
            'return_rate': '0.05',
            'return_loss_per_return': '0',
            'ad_rate': '0.03',
            'import_duty_rate': '0.15',
            'import_duty_credit': '5',
            'icms_rate': '0.20',
        }
        kink_pos_res = mp.calculate_unit_economics(kink_pos)
        self._assert_break_even_invariant(kink_pos, kink_pos_res)

    def test_mexico_rfc_iva_isr_and_high_withholding_warning(self):
        payload = {
            'market_id': 'mercado_mx',
            'currency': 'MXN',
            'gross_price': '1160',
            'cogs': '300',
            'referral_fee_rate': '0.15',
            'fulfillment_fee': '90',
            'storage_fee': '10',
            'return_rate': '0.04',
            'return_loss_per_return': '50',
            'ad_rate': '0.05',
            'iva_rate': '0.16',
            'isr_withholding_rate': '0.01',
        }
        res = mp.calculate_unit_economics(payload)
        self.assertEqual(res['status'], 'CALCULATED')
        # IVA-inclusive: net = 1000, IVA = 160, ISR = 10, total tax = 170
        self.assertEqual(res['breakdown']['iva_amount'], '160.00')
        self.assertEqual(res['breakdown']['isr_withholding'], '10.00')
        self.assertEqual(res['tax_or_withholding'], '170.00')
        # 1160 - 174(ref) - 90(fulf) - 10(stor) - 170(tax) - 58(ad) - (0.04*1210=48.40)(ret) - 300(cogs) = 309.60
        self.assertEqual(res['net_contribution'], '309.60')
        self.assertFalse(any(w['code'] == 'mx_high_isr_withholding' for w in res['warnings']))
        self._assert_break_even_invariant(payload, res)

        no_rfc = mp.calculate_unit_economics({**payload, 'isr_withholding_rate': '0.20'})
        self.assertEqual(no_rfc['breakdown']['isr_withholding'], '200.00')
        self.assertTrue(any(w['code'] == 'mx_high_isr_withholding' for w in no_rfc['warnings']))

    def test_eu_vat_plus_customs_epr_and_me_saudi_vat(self):
        eu_payload = {
            'market_id': 'amazon_eu',
            'currency': 'EUR',
            'gross_price': '119',
            'cogs': '25',
            'referral_fee_rate': '0.15',
            'fulfillment_fee': '4.50',
            'storage_fee': '0.50',
            'return_rate': '0.05',
            'return_loss_per_return': '5',
            'ad_rate': '0.10',
            'vat_rate': '0.19',
            'fixed_customs_duty': '3.00',
            'epr_gpsr_unit_fee': '0.50',
        }
        eu = mp.calculate_unit_economics(eu_payload)
        self.assertEqual(eu['status'], 'CALCULATED')
        self.assertEqual(eu['breakdown']['vat_amount'], '19.00')
        self.assertEqual(eu['tax_or_withholding'], '22.50')
        self._assert_break_even_invariant(eu_payload, eu)

        me_payload = {
            'market_id': 'amazon_me',
            'currency': 'SAR',
            'gross_price': '115',
            'cogs': '30',
            'referral_fee_rate': '0.12',
            'fulfillment_fee': '12',
            'storage_fee': '1',
            'return_rate': '0.12',
            'return_loss_per_return': '15',
            'ad_rate': '0.05',
            'vat_rate': '0.15',
        }
        me = mp.calculate_unit_economics(me_payload)
        self.assertEqual(me['status'], 'CALCULATED')
        self.assertEqual(me['breakdown']['vat_amount'], '15.00')
        self.assertEqual(me['tax_or_withholding'], '15.00')
        self._assert_break_even_invariant(me_payload, me)

    def test_tiktok_affiliate_and_sample_budget_roi_and_ozon_ru(self):
        tt_payload = {
            'market_id': 'tiktok_us',
            'currency': 'USD',
            'gross_price': '50',
            'cogs': '8',
            'referral_fee_rate': '0.06',
            'fulfillment_fee': '5',
            'storage_fee': '0',  # verified zero (FBT 60-day free tier)
            'return_rate': '0.06',
            'return_loss_per_return': '5',
            'ad_rate': '0.10',
            'affiliate_commission_rate': '0.15',
            'sample_cost_total': '120',
            'expected_sample_attributed_units': 40,
            'tax_rate': '0.05',
            'input_tags': {
                'gross_price': 'FACT', 'cogs': 'FACT', 'referral_fee_rate': 'FACT',
                'fulfillment_fee': 'FACT', 'storage_fee': 'FACT', 'return_rate': 'ESTIMATE',
                'return_loss_per_return': 'ESTIMATE', 'ad_rate': 'ESTIMATE',
                'affiliate_commission_rate': 'FACT', 'tax_rate': 'FACT',
            },
        }
        tt = mp.calculate_unit_economics(tt_payload)
        self.assertEqual(tt['status'], 'CALCULATED')
        self.assertEqual(tt['breakdown']['affiliate_commission'], '7.50')
        self.assertEqual(tt['breakdown']['ad_fee'], '5.00')
        self.assertEqual(tt['breakdown']['sample_cost_per_unit'], '3.00')
        self.assertEqual(tt['affiliate_or_ad_fee'], '15.50')
        # 50 - 3(ref) - 5(fulf) - 0(stor) - 2.50(tax) - 15.50(aff+ad+sample) - (0.06*55=3.30)(ret) - 8(cogs) = 12.70
        self.assertEqual(tt['net_contribution'], '12.70')
        self.assertEqual(tt['field_tags']['net_contribution'], 'ESTIMATE')
        self._assert_break_even_invariant(tt_payload, tt)

        tt_missing_aff = {k: v for k, v in tt_payload.items() if k != 'affiliate_commission_rate'}
        self.assertEqual(mp.calculate_unit_economics(tt_missing_aff)['missing_fields'], ['affiliate_commission_rate'])

        tt_missing_units = {k: v for k, v in tt_payload.items() if k != 'expected_sample_attributed_units'}
        self.assertEqual(mp.calculate_unit_economics(tt_missing_units)['missing_fields'],
                         ['expected_sample_attributed_units'])

        ozon = mp.calculate_unit_economics({
            'market_id': 'ozon_ru',
            'currency': 'RUB',
            'cogs_currency': 'CNY',
            'fx_rate': '12.5',
            'gross_price': '1500',
            'cogs': '20',
            'referral_fee_rate': '0.18',
            'fulfillment_fee': '220',
            'storage_fee': '15',
            'return_rate': '0.10',
            'return_loss_per_return': '180',
            'ad_rate': '0.08',
            'tax_rate': '0.05',
        })
        self.assertEqual(ozon['status'], 'CALCULATED')
        self.assertEqual(ozon['cogs_converted'], '250.00')
        self.assertEqual(ozon['referral_fee'], '270.00')
        self.assertEqual(ozon['net_contribution'], '382.00')

    def test_rejects_floats_nan_infinity_booleans_and_negative_rates(self):
        base = {
            'market_id': 'amazon_us', 'gross_price': '50', 'cogs': '10',
            'referral_fee_rate': '0.15', 'fulfillment_fee': '5', 'storage_fee': '1',
            'return_rate': '0.05', 'return_loss_per_return': '3', 'ad_rate': '0.05',
            'tax_rate': '0.05',
        }
        bad_cases = [
            {'gross_price': 49.99},
            {'referral_fee_rate': 0.15},
            {'gross_price': float('nan')},
            {'gross_price': float('inf')},
            {'gross_price': 'NaN'},
            {'gross_price': 'Infinity'},
            {'fx_rate': '1e-5000', 'cogs_currency': 'CNY'},
            {'cogs': Decimal('1e-50')},
            {'gross_price': '1e5'},
            {'gross_price': '0'},
            {'gross_price': '-10'},
            {'referral_fee_rate': '-0.01'},
            {'referral_fee_rate': '1'},
            {'return_rate': '-0.05'},
            {'cogs': True},
            {'currency': 'EUR'},  # not valid for amazon_us
            {'unknown_extra': '1'},
        ]
        for override in bad_cases:
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    mp.calculate_unit_economics({**base, **override})

        # Regression: zero fixed cost with proportional rates >= 100% must report impossible break-even (not 0.00)
        zero_fixed_impossible = mp.calculate_unit_economics({
            'market_id': 'amazon_us', 'gross_price': '50', 'cogs': '0',
            'referral_fee_rate': '0.60', 'fulfillment_fee': '0', 'storage_fee': '0',
            'return_rate': '0.20', 'return_loss_per_return': '0', 'ad_rate': '0.25',
            'tax_rate': '0.10',
        })
        self.assertEqual(zero_fixed_impossible['net_contribution'], '-7.50')
        self.assertIsNone(zero_fixed_impossible['break_even_price'])
        self.assertTrue(any(w['code'] == 'impossible_break_even_rate_exceeds_100_pct'
                            for w in zero_fixed_impossible['warnings']))

        # Zero fixed cost with positive slope returns minimum positive cent (0.01) obeying gross_price > 0
        zero_fixed_ok = mp.calculate_unit_economics({
            'market_id': 'amazon_us', 'gross_price': '50', 'cogs': '0',
            'referral_fee_rate': '0.15', 'fulfillment_fee': '0', 'storage_fee': '0',
            'return_rate': '0.05', 'return_loss_per_return': '0', 'ad_rate': '0.10',
            'import_duty_rate': '0.10',
            'input_tags': {'import_duty_rate': 'FACT'},
        })
        self.assertEqual(zero_fixed_ok['break_even_price'], '0.01')
        self.assertEqual(zero_fixed_ok['field_tags']['import_duty_rate'], 'FACT')

        # Reject contradictory dual sample cost inputs even when other fields are missing (before HOLD)
        with self.assertRaisesRegex(ValueError, 'provide_either_per_unit_or_total'):
            mp.calculate_unit_economics({
                'market_id': 'tiktok_us',
                'sample_cost_per_unit': '1', 'sample_cost_total': '10',
                'expected_sample_attributed_units': 10,
            })


class McpContractTests(unittest.TestCase):
    def test_tool_specs_annotations_definitions_and_invoke(self):
        names = [spec['name'] for spec in mp.TOOL_SPECS]
        self.assertEqual(names, [
            'commerce_market_profiles_list',
            'commerce_market_compliance_check',
            'commerce_market_unit_economics',
        ])
        self.assertEqual(mp.READ_ONLY, frozenset(names))
        for name in names:
            ann = mp.MCP_ANNOTATIONS[name]
            self.assertTrue(ann['readOnlyHint'])
            self.assertFalse(ann['destructiveHint'])
            self.assertFalse(ann['openWorldHint'])

        defs = mp.definitions()
        self.assertEqual(len(defs), 3)
        self.assertEqual([d[0] for d in defs], names)

        wrapped = mp.definitions(schema=lambda props, req: {'type': 'object', 'properties': props, 'required': req})
        self.assertEqual(wrapped[1][2]['required'], ['market_id', 'category', 'fulfillment_mode'])

        listed = mp.invoke('commerce_market_profiles_list', {'include_deferred': True})
        self.assertEqual(listed['count'], 12)

        checked = mp.invoke('commerce_market_compliance_check', {
            'market_id': 'amazon_eu', 'category': 'general', 'fulfillment_mode': 'FBA',
            'declared_certs': ['EU_VAT', 'EPR_LUCID', 'GPSR_EU_RP'], 'entity_type': 'cross_border',
        })
        self.assertEqual(checked['status'], 'READY')

        econ = mp.invoke('commerce_market_unit_economics', {'market_id': 'mercado_br', 'gross_price': '100'})
        self.assertEqual(econ['status'], 'HOLD')
        self.assertIn('icms_rate', econ['missing_fields'])
        self.assertIn('import_duty_rate', econ['missing_fields'])

        with self.assertRaises(ValueError):
            mp.invoke('commerce_market_profiles_unknown', {})
        with self.assertRaises(ValueError):
            mp.invoke('commerce_market_profiles_list', {'bogus': True})
        with self.assertRaises(ValueError):
            mp.invoke('commerce_market_compliance_check', {'market_id': 'ozon_ru'})

    def test_service_and_mcp_wiring_for_market_profiles(self):
        import tempfile
        import mcp_disclosure
        import mcp_server
        from service import Commerce, TOOLS

        tool_names = {name for name, _, _ in TOOLS}
        expected = (
            'commerce_market_profiles_list',
            'commerce_market_compliance_check',
            'commerce_market_unit_economics',
        )
        for name in expected:
            self.assertIn(name, tool_names)
            ann = mcp_server._tool_annotations(name)
            self.assertTrue(ann['readOnlyHint'])
            self.assertFalse(ann['destructiveHint'])
            self.assertFalse(ann['openWorldHint'])

        sourcing_names = {row[0] for row in mcp_disclosure.select_tools(TOOLS, 'toolset', 'sourcing')}
        finance_names = {row[0] for row in mcp_disclosure.select_tools(TOOLS, 'toolset', 'finance')}
        for name in expected:
            self.assertIn(name, sourcing_names)
        self.assertIn('commerce_market_unit_economics', finance_names)

        with tempfile.TemporaryDirectory() as tmp:
            app = Commerce(Path(tmp))
            try:
                listed = app.invoke('commerce_market_profiles_list', {}, 'test')
                self.assertEqual(listed['count'], 11)
                checked = app.invoke(
                    'commerce_market_compliance_check',
                    {'market_id': 'ozon_ru', 'category': 'general', 'fulfillment_mode': 'OGL'},
                    'test',
                )
                self.assertEqual(checked['market_id'], 'ozon_ru')
                econ = app.invoke(
                    'commerce_market_unit_economics',
                    {'market_id': 'amazon_us', 'gross_price': '40'},
                    'test',
                )
                self.assertEqual(econ['status'], 'HOLD')
                self.assertFalse(econ['external_execution_allowed'])
            finally:
                app.feishu_longconn.stop()


if __name__ == '__main__':
    unittest.main()
