"""Tests for Ozon selection-to-listing preflight: conflict detection, 3 admission gates, and dual economics."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import ozon_selection_preflight as preflight
import mcp_server
import service


def warm_pad_conflict_fixture():
    return {
        'now': '2026-11-23T12:00:00Z',
        'target': {
            'sku': 'TOE-WARMER-5PAIR',
            'product_kind': 'foot_warmer_5pair',
            'pack_count': 5,
            'pack_unit': 'pair',
            'variant': '3D彩袋五对装',
            'body_part': 'foot',
            'power_source': 'iron_oxidation',
        },
        'sources': [
            {
                'id': 'src_article_comp',
                'kind': 'article',
                'grade': 'source_shown',
                'label': '文章竞品（5片/8小时）',
                'specs': {'product_kind': 'foot_warmer_5pair', 'pack_count': 5, 'pack_unit': 'piece', 'duration_hours': 8, 'temperature_c': 52},
            },
            {
                'id': 'src_gen_main_image',
                'kind': 'generated_image',
                'grade': 'ai_extracted_unverified',
                'label': '生成主图（1片/10小时）',
                'specs': {'product_kind': 'foot_warmer_5pair', 'pack_count': 1, 'pack_unit': 'piece', 'duration_hours': 10, 'temperature_c': 52},
            },
            {
                'id': 'src_detail_draft',
                'kind': 'listing_draft',
                'grade': 'ai_extracted_unverified',
                'label': '详情页草稿（65℃）',
                'specs': {'product_kind': 'foot_warmer_5pair', 'pack_count': 5, 'pack_unit': 'pair', 'duration_hours': 8, 'temperature_c': 65},
            },
            {
                'id': 'src_body_warmer',
                'kind': 'competitor',
                'grade': 'source_shown',
                'label': '身体暖贴竞品',
                'specs': {'product_kind': 'body_warmer', 'pack_count': 10, 'pack_unit': 'piece', 'duration_hours': 12, 'temperature_c': 55},
            },
            {
                'id': 'src_powered_shawl',
                'kind': 'competitor',
                'grade': 'source_shown',
                'label': 'USB有源发热披肩',
                'specs': {'product_kind': 'powered_shawl', 'pack_count': 1, 'pack_unit': 'piece', 'duration_hours': 4, 'temperature_c': 45},
            },
        ],
        'claims': [
            {'id': 'CLM-DURATION', 'dimension': 'duration_hours', 'statement': '持续发热 10 小时', 'source_ids': ['src_gen_main_image']},
            {'id': 'CLM-TEMP', 'dimension': 'temperature_c', 'statement': '恒温 65℃ 暖足', 'source_ids': ['src_detail_draft']},
            {'id': 'CLM-CROSS', 'dimension': 'duration_hours', 'statement': '12 小时身体发热', 'source_ids': ['src_body_warmer']},
        ],
    }


def ready_fixture():
    return {
        'now': '2026-11-23T12:00:00Z',
        'target': {
            'sku': 'TOE-WARMER-5PAIR',
            'product_kind': 'foot_warmer_5pair',
            'pack_count': 5,
            'pack_unit': 'pair',
            'variant': '3D彩袋五对装',
            'body_part': 'foot',
            'power_source': 'iron_oxidation',
        },
        'sources': [
            {
                'id': 'src_pack_photo',
                'kind': 'packaging_photo',
                'grade': 'human_approved',
                'label': '本款五双彩袋实拍正背面',
                'variant': '3D彩袋五对装',
                'valid_until': '2027-06-01T00:00:00Z',
                'specs': {'product_kind': 'foot_warmer_5pair', 'pack_count': 5, 'pack_unit': 'pair', 'duration_hours': 8, 'temperature_c': 50, 'body_part': 'foot'},
            },
            {
                'id': 'src_lab_test',
                'kind': 'lab_test',
                'grade': 'human_approved',
                'label': '本款发热时长与温度实测记录',
                'variant': '3D彩袋五对装',
                'valid_until': '2027-06-01T00:00:00Z',
                'specs': {'product_kind': 'foot_warmer_5pair', 'pack_count': 5, 'pack_unit': 'pair', 'duration_hours': 8, 'temperature_c': 50, 'body_part': 'foot'},
            },
            {
                'id': 'src_quote_ok',
                'kind': 'supplier_quote',
                'grade': 'human_approved',
                'label': '义乌工厂五双装正式报价',
                'variant': '3D彩袋五对装',
                'valid_until': '2027-03-01T00:00:00Z',
                'specs': {'product_kind': 'foot_warmer_5pair', 'pack_count': 5, 'pack_unit': 'pair'},
            },
        ],
        'claims': [
            {'id': 'CLM-PACK', 'dimension': 'pack_count', 'statement': '每袋 5 双装', 'source_ids': ['src_pack_photo']},
            {'id': 'CLM-TEMP', 'dimension': 'temperature_c', 'statement': '平均温度 50℃ 持续 8 小时', 'source_ids': ['src_lab_test']},
        ],
        'admission': {
            'saleable': {'status': 'approved', 'basis': 'Ozon 类目 17028922 鞋垫与足部护理准售核对', 'valid_until': '2027-06-01T00:00:00Z', 'reviewer': 'compliance_lead', 'category_id': '17028922'},
            'importable': {'status': 'approved', 'basis': 'HS 3824999608 自发热袋免强制认证声明及俄文标签核准', 'valid_until': '2027-06-01T00:00:00Z', 'reviewer': 'customs_specialist', 'hs_code': '3824999608'},
            'shippable': {'status': 'approved', 'basis': '承运商陆运专线书面确认接收氧化铁暖足袋', 'valid_until': '2027-06-01T00:00:00Z', 'reviewer': 'logistics_lead', 'route_id': 'CN-RU-LAND-01', 'sku': 'TOE-WARMER-5PAIR', 'packaging_spec': '60袋/箱 防潮内袋', 'warehouse': '义乌集运仓'},
        },
    }


def dual_economics_fixture():
    return {
        'sku': 'TOE-WARMER-5PAIR',
        'settlement_currency': 'CNY',
        'pre_shipment_cancel_rate': 0.05,
        'inputs': {
            'fx_direction': 'rub_per_settlement',
            'sale_price_rub': 450,
            'settlement_fx_rate': 13.5,
            'purchase_cost_settlement': 3.2,
            'forward_shipping_rub': 110,
            'packaging_rub': 0,
            'commission_rate': 0.15,
            'acquiring_rate': 0.015,
            'last_mile_rub': 25,
            'ad_rate': 0.08,
            'unopened_reject_return_rub': 45,
            'unopened_goods_recoverable': True,
            'opened_rejected_supported': False,
            'post_return_reverse_rub': 65,
            'post_return_salvage_rub': 0,
            'stop_loss_rub': 50,
            'branch_rates': {
                'delivered': 0.90,
                'unopened_rejected': 0.06,
                'post_delivery_return': 0.04,
            },
        },
        'conservative_overrides': {
            'sale_price_rub': 410,
            'forward_shipping_rub': 125,
            'ad_rate': 0.12,
            'branch_rates': {
                'delivered': 0.82,
                'unopened_rejected': 0.10,
                'post_delivery_return': 0.08,
            },
        },
        'excel_rows': [
            {'row_key': 'SKU-001', 'packaging_rub': 0, 'custom_duty_rub': None, 'price_rub': 450},
            {'row_key': 'SKU-001', 'packaging_rub': '0.00', 'custom_duty_rub': '', 'price_rub': 450},
            {'row_key': 'SKU-002', 'packaging_rub': 5, 'custom_duty_rub': 0, 'price_rub': 480},
        ],
    }


class OzonSelectionPreflightTests(unittest.TestCase):
    def test_5piece_8h_vs_1piece_10h_and_temperature_conflicts_are_separated_and_block_publish(self):
        result = preflight.evaluate_preflight(warm_pad_conflict_fixture())
        self.assertEqual(result['status'], 'HOLD')
        self.assertFalse(result['external_publish_button_enabled'])
        self.assertTrue(result['missing_physical_packaging_or_test_evidence'])
        self.assertIn('缺实物包装与该款测试证据', result['diagnostic_summary'])
        dims = {c['dimension'] for c in result['conflicts'] if c['code'] == 'spec_value_conflict'}
        self.assertTrue({'pack_count', 'pack_unit', 'duration_hours', 'temperature_c'} <= dims)
        cross = [c for c in result['conflicts'] if c['code'] == 'cross_product_kind_inheritance_forbidden']
        self.assertEqual({c['source_ids'][0] for c in cross}, {'src_body_warmer', 'src_powered_shawl'})
        for claim in result['claims']:
            self.assertEqual(claim['status'], 'blocked')
            self.assertTrue(claim['excluded_from_listing'])
            self.assertEqual(claim['diagnostic'], '缺实物包装与该款测试证据')

    def test_variant_mismatch_quote_and_missing_admission_gates_hold_until_approved_and_invalidate_on_change(self):
        data = ready_fixture()
        # 1. Quote with same supplier/product name but different variant (1 pair vs 5 pair) is rejected
        bad_quote = deepcopy(data)
        bad_quote['sources'][2]['variant'] = '一对体验装'
        r_quote = preflight.evaluate_preflight(bad_quote)
        self.assertFalse(r_quote['external_publish_button_enabled'])
        self.assertIn('supplier_quote_variant_mismatch', {c['code'] for c in r_quote['conflicts']})

        # 2. Missing carrier / importable / saleable gate gives explicit action item without auto-checking
        for gate in ('saleable', 'importable', 'shippable'):
            missing_gate = deepcopy(data)
            missing_gate['admission'].pop(gate)
            res = preflight.evaluate_preflight(missing_gate)
            self.assertFalse(res['external_publish_button_enabled'])
            self.assertFalse(res['admission_gates'][gate]['ready'])
            self.assertTrue(res['admission_gates'][gate]['action_required'])

        # 3. Complete evidence + 3 approved gates + matching approval fingerprint enables publish button
        unapproved = preflight.evaluate_preflight(data)
        self.assertFalse(unapproved['external_publish_button_enabled'])
        fp = unapproved['material_fingerprint_sha256']
        approved_data = deepcopy(data)
        approved_data['approval'] = {'approved_fingerprint_sha256': fp, 'approver': 'owner_peng'}
        approved = preflight.evaluate_preflight(approved_data)
        self.assertEqual(approved['status'], 'READY_FOR_SUBMISSION')
        self.assertTrue(approved['external_publish_button_enabled'])
        self.assertEqual(approved['approval']['status'], 'valid_for_current_revision')

        # 4. Changing packaging or source specs invalidates the prior approval
        changed_pack = deepcopy(approved_data)
        changed_pack['admission']['shippable']['packaging_spec'] = '80袋/箱 改后外箱'
        after_change = preflight.evaluate_preflight(changed_pack)
        self.assertEqual(after_change['status'], 'HOLD')
        self.assertFalse(after_change['external_publish_button_enabled'])
        self.assertEqual(after_change['approval']['status'], 'invalidated_by_material_change')

    def test_dual_economics_distinguishes_null_from_zero_and_deduplicates_excel_rows(self):
        data = dual_economics_fixture()
        result = preflight.evaluate_dual_economics(data)
        self.assertEqual(result['status'], 'CALCULATED')
        self.assertIn('packaging_rub', result['explicit_zero_fields'])
        self.assertIn('post_return_salvage_rub', result['explicit_zero_fields'])
        self.assertEqual(result['intentional_null_fields'], [])
        self.assertEqual(result['baseline']['status'], 'CALCULATED')
        self.assertEqual(result['conservative']['status'], 'CALCULATED')
        self.assertGreater(result['baseline']['expected_contribution_rub'], result['conservative']['expected_contribution_rub'])
        self.assertEqual(set(result['baseline']['branches']), {'delivered', 'unopened_rejected', 'post_delivery_return'})
        self.assertLess(result['baseline']['branches']['unopened_rejected']['net_rub'], 0)
        self.assertLess(result['baseline']['branches']['post_delivery_return']['net_rub'],
                        result['baseline']['branches']['unopened_rejected']['net_rub'])
        # Idempotent Excel import: 3 rows with 2 identical SKU-001 -> 2 unique objects
        self.assertEqual(result['excel_import']['input_row_count'], 3)
        self.assertEqual(result['excel_import']['unique_object_count'], 2)
        first_row = result['excel_import']['deduplicated_rows'][0]
        self.assertEqual(first_row['null_fields'], ['custom_duty_rub'])
        self.assertEqual(first_row['zero_fields'], ['packaging_rub'])

        # Setting an intentional null on a required field yields HOLD (unlike explicit 0 which calculates)
        missing_shipping = deepcopy(data)
        missing_shipping['inputs']['forward_shipping_rub'] = None
        held = preflight.evaluate_dual_economics(missing_shipping)
        self.assertEqual(held['status'], 'HOLD')
        self.assertIn('forward_shipping_rub', held['intentional_null_fields'])
        self.assertIn('forward_shipping_rub', held['baseline']['missing'])

        # Conflicting duplicate Excel row with same row_key raises conflict error
        conflict_excel = deepcopy(data)
        conflict_excel['excel_rows'][1]['price_rub'] = 499
        with self.assertRaisesRegex(ValueError, 'economics_excel_row_conflict'):
            preflight.evaluate_dual_economics(conflict_excel)

    def test_service_and_mcp_expose_both_tools_as_read_only(self):
        names = {n for n, _, _ in service.TOOLS}
        self.assertTrue({'commerce_ozon_selection_preflight', 'commerce_ozon_dual_economics'} <= names)
        self.assertTrue({'commerce_ozon_selection_preflight', 'commerce_ozon_dual_economics'} <= mcp_server.CONTROL_READ_ONLY)
        with tempfile.TemporaryDirectory() as tmp:
            app = service.Commerce(tmp)
            try:
                res1 = app.invoke('commerce_ozon_selection_preflight', {'input': warm_pad_conflict_fixture()}, 'test')
                res2 = app.invoke('commerce_ozon_dual_economics', {'input': dual_economics_fixture()}, 'test')
                self.assertEqual(res1['status'], 'HOLD')
                self.assertEqual(res2['status'], 'CALCULATED')
            finally:
                app.autonomy.stop()


class OzonCandidateAndReceiptTests(unittest.TestCase):
    def test_candidate_pool_dedups_same_source_repost_and_keeps_unknown_dimension_unevaluated(self):
        data = {
            'now': '2026-11-23T12:00:00Z',
            'candidates': [
                {'id': 'c1', 'source': 'ozon_trending', 'title_ru': 'Грелка для ног', 'collected_at': '2026-11-20T00:00:00Z',
                 'region': 'RU', 'unit': 'pair', 'license_scope': 'public_register_only',
                 'metrics': {'ru_demand': 4, 'differentiation': 3}},
                {'id': 'c2', 'source': 'ozon_trending', 'title_ru': 'грелка  для ног', 'collected_at': '2026-11-21T00:00:00Z',
                 'region': 'RU', 'unit': 'pair', 'original_id': 'c1'},
                {'id': 'c3', 'source': 'domestic_new_arrival', 'title_ru': '五双装暖足贴', 'collected_at': '2026-11-22T00:00:00Z',
                 'region': 'CN', 'unit': 'set', 'domestic_only': True, 'license_scope': 'import_allowed',
                 'metrics': {'ru_demand': 2, 'differentiation': 2, 'supply_fulfilment': 4, 'stress_contribution': 3}},
                {'id': 'c4', 'source': 'authorized_report', 'title_ru': 'Отчёт по нише', 'collected_at': '2026-11-22T00:00:00Z',
                 'region': 'RU', 'unit': 'report', 'license_scope': 'no_external_use'},
            ],
        }
        result = preflight.evaluate_candidates(data)
        self.assertEqual(result['unique_count'], 3)
        self.assertEqual(result['deduplicated'], [{'dropped_id': 'c2', 'kept_id': 'c1'}])
        by_id = {c['id']: c for c in result['candidates']}
        self.assertEqual(by_id['c1']['score']['status'], '部分评估')
        self.assertEqual(by_id['c1']['score']['evaluated_weights'], 55)
        self.assertEqual(by_id['c1']['score']['missing_dimensions'], ['supply_fulfilment', 'stress_contribution'])
        self.assertIn('public_register_no_collect_cache_commercial_use', by_id['c1']['license_warnings'])
        self.assertTrue(by_id['c4']['license_blocked_for_external_use'])
        self.assertEqual(by_id['c4']['score']['status'], '未评估')
        self.assertIsNone(by_id['c4']['score']['score'])
        self.assertTrue(by_id['c3']['domestic_only'])
        self.assertEqual(by_id['c3']['score']['status'], '已评估')
        self.assertEqual(by_id['c3']['score']['coverage'], 1.0)
        self.assertFalse(result['external_collection_performed'])

    def test_branch_contribution_matches_documented_example_69_5_rub(self):
        data = {
            'currency': 'RUB', 'settlement_currency': 'RUB',
            'mature_batch': {'batch_id': 'B-001', 'period_start': '2026-10-01', 'period_end': '2026-10-31',
                             'fulfillment_route_id': 'CN-RU-LAND-01', 'store_ref': 'ozon-live'},
            'branches': [
                {'branch': 'delivered', 'rate': 0.85, 'net_settlement': 100, 'source_ref': 'synthetic-settlement'},
                {'branch': 'unopened_rejected', 'rate': 0.10, 'net_settlement': -80, 'source_ref': 'synthetic-settlement'},
                {'branch': 'post_delivery_return', 'rate': 0.05, 'net_settlement': -150, 'source_ref': 'synthetic-settlement'},
            ],
            'pre_shipment_cancelled_rate': 0.03,
            'note': '文档示例，仅测试',
        }
        result = preflight.branch_contribution(data)
        self.assertEqual(result['status'], 'CALCULATED')
        self.assertEqual(result['expected_contribution_per_shipped_order'], 69.5)
        self.assertEqual(result['pre_shipment_cancelled_rate_tracked_separately'], 0.03)
        self.assertFalse(result['returned_goods_assumed_resellable'])
        self.assertFalse(result['real_business_profit_claimed'])
        with self.assertRaisesRegex(ValueError, 'branch_rates_must_sum_to_one'):
            preflight.branch_contribution({**data, 'branches': [
                {'branch': 'delivered', 'rate': 0.85, 'net_settlement': 100, 'source_ref': 'synthetic-settlement'},
                {'branch': 'unopened_rejected', 'rate': 0.10, 'net_settlement': -80, 'source_ref': 'synthetic-settlement'},
            ]})

    def test_receipt_states_never_show_sellable_from_task_id_alone_and_flag_identity_mismatch(self):
        base = {'store_ref': 'ozon-live', 'sku': 'TOE-WARMER-5PAIR', 'now': '2026-11-23T12:00:00Z'}
        accepted_only = preflight.receipt_states({
            **base,
            'local_review': {'reviewed': True, 'fingerprint_sha256': 'a' * 64},
            'submission': {'plan_sha256': 'b' * 64, 'approved': True, 'store_ref': 'ozon-live', 'sku': 'TOE-WARMER-5PAIR'},
            'platform': {'task_id': 'task-123', 'http_status': 200, 'store_ref': base['store_ref'], 'sku': base['sku']},
        })
        self.assertEqual(accepted_only['states']['platform_accepted']['state'], 'accepted')
        self.assertFalse(accepted_only['can_show_sellable'])
        self.assertIn('import_result', accepted_only['blockers'])
        self.assertIn('sellable_in_region', accepted_only['blockers'])

        mismatched = preflight.receipt_states({
            **base,
            'submission': {'plan_sha256': 'b' * 64, 'approved': True, 'store_ref': 'other-store', 'sku': 'TOE-WARMER-5PAIR'},
        })
        self.assertEqual(mismatched['states']['ready_to_send']['state'], 'unknown')
        self.assertEqual(mismatched['states']['ready_to_send']['blocked_reason'], 'identity_mismatch')
        self.assertIn('ready_to_send', mismatched['blockers'])

        retried = preflight.receipt_states({
            **base,
            'submission': {'plan_sha256': 'b' * 64, 'approved': True, 'store_ref': 'ozon-live', 'sku': 'TOE-WARMER-5PAIR', 'attempts': 2},
        })
        self.assertEqual(retried['states']['sending']['state'], 'unknown')
        self.assertEqual(retried['states']['sending']['blocked_reason'], 'multiple_attempts_unknown')
        self.assertIn('sending', retried['blockers'])

    @staticmethod
    def complete_receipts():
        product = {'store_ref': 'ozon-live', 'sku': 'TOE-WARMER-5PAIR'}
        task = {**product, 'task_id': 'task-123'}
        item = {**task, 'product_id': '123'}
        return {
            **product, 'now': '2026-11-23T12:00:00Z',
            'local_review': {'reviewed': True, 'fingerprint_sha256': 'a' * 64},
            'submission': {**product, 'plan_sha256': 'b' * 64, 'approved': True, 'attempts': 1},
            'platform': {**task, 'received_at': '2026-11-23T09:00:00Z'},
            'import_result': {**task, 'status': 'completed', 'product_ids': ['123']},
            'review_result': {**item, 'status': 'approved', 'moderated_at': '2026-11-23T10:00:00Z'},
            'region_sellability': {**item, 'region': 'RU', 'status': 'purchasable',
                                   'observed_at': '2026-11-23T11:00:00Z', 'source_ref': 'synthetic-evidence-1'},
        }

    def test_sellability_requires_separately_scoped_receipts_and_retains_observation_basis(self):
        data = self.complete_receipts()
        stages = [('platform', 'platform_accepted', 'accepted'), ('import_result', 'import_result', 'completed'),
                  ('review_result', 'review_result', 'approved'),
                  ('region_sellability', 'sellable_in_region', 'purchasable')]
        for index, (key, stage, state) in enumerate(stages):
            with self.subTest(stage=stage):
                incomplete = {k: v for k, v in data.items() if k not in {x[0] for x in stages[index + 1:]}}
                result = preflight.receipt_states(incomplete)
                self.assertEqual(result['states'][stage]['state'], state)
                self.assertEqual(result['can_show_sellable'], index == 3)
        self.assertEqual(result['blockers'], [])
        self.assertFalse(result['platform_verified'])
        self.assertFalse(result['external_execution_allowed'])
        self.assertEqual(result['sellability_evidence']['source_ref'], 'synthetic-evidence-1')
        self.assertEqual(result['sellability_evidence']['observed_at'], '2026-11-23T11:00:00Z')
        self.assertEqual(result['sellability_evidence']['product_id'], '123')

    def test_wrong_identity_and_unscoped_legacy_evidence_cannot_show_sellable(self):
        cases = [
            ('platform', 'store_ref', 'other-store', 'platform_accepted', 'identity_mismatch'),
            ('platform', 'http_status', 503, 'platform_accepted', 'acceptance_http_failed'),
            ('import_result', 'sku', 'TOE-WARMER-5PAIR ', 'import_result', 'identity_mismatch'),
            ('import_result', 'error', 'synthetic error', 'import_result', 'import_conflicting_result'),
            ('review_result', 'task_id', 'another-task', 'review_result', 'identity_mismatch'),
            ('review_result', 'product_id', '999', 'review_result', 'identity_mismatch'),
            ('region_sellability', 'store_ref', 'other-store', 'sellable_in_region', 'identity_mismatch'),
            ('region_sellability', 'sku', 'different-sku', 'sellable_in_region', 'identity_mismatch'),
            ('region_sellability', 'product_id', '999', 'sellable_in_region', 'identity_mismatch'),
            ('region_sellability', 'region', 'CN', 'sellable_in_region', 'region_mismatch'),
            ('region_sellability', 'source_ref', None, 'sellable_in_region', 'sellability_evidence_missing'),
            ('region_sellability', 'observed_at', '2026-11-23T13:00:00Z', 'sellable_in_region', 'receipt_time_mismatch'),
            ('region_sellability', 'observed_at', '2026-11-23T09:30:00Z', 'sellable_in_region', 'receipt_time_mismatch'),
            ('import_result', 'product_ids', ['123', '999'], 'import_result', 'ambiguous_product_ids'),
            ('review_result', 'store_ref', None, 'review_result', 'receipt_scope_missing'),
            ('region_sellability', 'sku', None, 'sellable_in_region', 'receipt_scope_missing'),
        ]
        for key, field, value, stage, reason in cases:
            with self.subTest(key=key, field=field, value=value):
                data = self.complete_receipts()
                if value is None:
                    data[key].pop(field)
                else:
                    data[key][field] = value
                result = preflight.receipt_states(data)
                self.assertFalse(result['can_show_sellable'])
                self.assertEqual(result['states'][stage]['blocked_reason'], reason)
                self.assertFalse(result['platform_verified'])
        data = self.complete_receipts()
        data['review_result']['status'] = 'rejected'
        result = preflight.receipt_states(data)
        self.assertEqual(result['states']['review_result']['state'], 'rejected')
        self.assertEqual(result['states']['sellable_in_region']['state'], 'purchasable')
        self.assertFalse(result['can_show_sellable'])

class OzonTrialRetrospectTests(unittest.TestCase):
    def base(self):
        return {
            'store_ref': 'ozon-live', 'sku': 'TOE-WARMER-5PAIR', 'settlement_currency': 'RUB',
            'batch': {'batch_id': 'B-001', 'period_start': '2026-10-01', 'period_end': '2026-10-31',
                      'fulfillment_route_id': 'CN-RU-LAND-01', 'mature': True,
                      'orders_shipped': 120, 'orders_settled': 96},
            'predicted': {'per_shipped_order': 69.5, 'currency': 'RUB',
                          'branch_rates': {'delivered': 0.85, 'unopened_rejected': 0.10, 'post_delivery_return': 0.05},
                          'basis_note': 'synthetic-settlement'},
            'actual': {'per_shipped_order': 61.2, 'currency': 'RUB',
                       'branch_rates': {'delivered': 0.85, 'unopened_rejected': 0.10, 'post_delivery_return': 0.05},
                       'evidence_ref': 'synthetic-settlement'},
            'stop_loss': 50,
        }

    def test_mature_batch_compares_predicted_and_actual_on_the_same_basis(self):
        result = preflight.trial_retrospect(self.base())
        self.assertEqual(result['status'], 'MEASURED')
        self.assertTrue(result['sample_sufficient'])
        self.assertEqual(result['variance']['amount'], -8.3)
        self.assertEqual(result['variance']['currency'], 'RUB')
        self.assertAlmostEqual(result['variance']['percent'], -11.94)
        self.assertEqual(result['stop_loss_status'], 'within')
        self.assertEqual(result['recommendation'], 'REVIEW_BEFORE_SCALE')
        self.assertFalse(result['auto_scale_recommended'])
        self.assertFalse(result['pricing_or_restock_actions_executed'])

    def test_small_or_immature_sample_never_recommends_scaling(self):
        small = self.base()
        small['batch']['mature'] = False
        small['batch']['orders_settled'] = 12
        result = preflight.trial_retrospect(small)
        self.assertEqual(result['status'], 'HOLD')
        self.assertEqual(result['recommendation'], 'HOLD_INSUFFICIENT_EVIDENCE')
        self.assertEqual(result['sample_reasons'], ['batch_not_mature', 'settled_orders_below_minimum'])
        self.assertFalse(result['auto_scale_recommended'])
        self.assertIn('不建议据此扩量', result['recommendation_text'])

        enough = self.base()
        enough['min_mature_orders'] = 120
        self.assertEqual(preflight.trial_retrospect(enough)['recommendation'], 'HOLD_INSUFFICIENT_EVIDENCE')

    def test_currency_or_branch_mismatch_and_breached_stop_loss_are_not_comparable_or_ignored(self):
        mismatch_currency = self.base()
        mismatch_currency['actual']['currency'] = 'CNY'
        with self.assertRaisesRegex(ValueError, 'retro_currency_mismatch'):
            preflight.trial_retrospect(mismatch_currency)
        mismatch_branches = self.base()
        mismatch_branches['actual']['branch_rates'] = {'delivered': 1.0}
        with self.assertRaisesRegex(ValueError, 'retro_branch_set_mismatch'):
            preflight.trial_retrospect(mismatch_branches)
        breached = self.base()
        breached['actual']['per_shipped_order'] = -60
        result = preflight.trial_retrospect(breached)
        self.assertEqual(result['stop_loss_status'], 'breached')
        self.assertEqual(result['recommendation'], 'STOP_AND_REVIEW')

    def test_route_change_or_stockout_is_reported_as_a_sample_caveat(self):
        data = self.base()
        data['batch']['route_changed'] = True
        data['batch']['stockout_days'] = 3
        data['actual']['per_shipped_order'] = 80
        result = preflight.trial_retrospect(data)
        self.assertIn('fulfillment_route_changed', result['sample_reasons'])
        self.assertIn('stockout_in_batch', result['sample_reasons'])
        self.assertEqual(result['status'], 'MEASURED')
        self.assertFalse(result['comparison_ready'])
        self.assertEqual(result['recommendation'], 'HOLD_CONFOUNDED_BATCH')
        self.assertFalse(result['auto_scale_recommended'])
        data['actual']['per_shipped_order'] = -60
        self.assertEqual(preflight.trial_retrospect(data)['recommendation'], 'STOP_AND_REVIEW')

    def test_missing_counts_do_not_pass_and_impossible_counts_are_rejected(self):
        data = self.base()
        del data['batch']['orders_shipped']
        result = preflight.trial_retrospect(data)
        self.assertEqual(result['status'], 'HOLD')
        self.assertIsNone(result['batch']['orders_shipped'])
        self.assertIn('orders_shipped_missing', result['sample_reasons'])
        for field, value, code in (
            ('orders_shipped', 95, 'retro_settled_exceeds_shipped'),
            ('orders_shipped', False, 'invalid_orders_shipped'),
            ('orders_settled', -1, 'invalid_orders_settled'),
            ('route_changed', 'false', 'retro_invalid_route_changed'),
            ('stockout_days', -1, 'invalid_stockout_days'),
            ('period_start', '2026-11-01', 'invalid_batch_period'),
            ('period_end', '2026-10-32', 'invalid_batch_period'),
        ):
            with self.subTest(field=field, value=value):
                data = self.base()
                data['batch'][field] = value
                with self.assertRaisesRegex(ValueError, code):
                    preflight.trial_retrospect(data)

    def test_declared_settlement_currency_branch_rates_and_stop_loss_are_checked(self):
        data = self.base()
        data['settlement_currency'] = 'CNY'
        with self.assertRaisesRegex(ValueError, 'retro_settlement_currency_mismatch'):
            preflight.trial_retrospect(data)
        for value in (1.2, '0.1', float('nan')):
            with self.subTest(value=value):
                data = self.base()
                data['actual']['branch_rates'] = {
                    'delivered': value, 'unopened_rejected': -0.2, 'post_delivery_return': 0,
                }
                with self.assertRaisesRegex(ValueError, 'retro_invalid_branch_rates'):
                    preflight.trial_retrospect(data)
        data = self.base()
        data['stop_loss'] = float('inf')
        with self.assertRaisesRegex(ValueError, 'retro_invalid_stop_loss'):
            preflight.trial_retrospect(data)
        data = self.base()
        data['predicted']['per_shipped_order'] = 1e-320
        self.assertEqual(preflight.trial_retrospect(data)['variance'], {'amount': 61.2, 'currency': 'RUB', 'percent': None})


if __name__ == '__main__':
    unittest.main()
