"""Verifier behavior tests: failures must survive orchestration and cleanup."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'verify.py'


def verifier():
    assert SCRIPT.is_file(), 'A runnable verification entry point is required'
    spec = importlib.util.spec_from_file_location('phone_lab_verify', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class VerifierTests(unittest.TestCase):
    def test_locked_dependency_markers_follow_the_selected_python(self):
        script = SCRIPT.parent / 'verification/dependencies.py'
        spec = importlib.util.spec_from_file_location('dependency_gate', script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'commerce/a2ui').mkdir(parents=True)
            (root / 'commerce/requirements.txt').write_text('-r a2ui/requirements.txt\nPyYAML==6.0.3\n')
            (root / 'commerce/a2ui/requirements.txt').write_text("typing-extensions==4.16.0; python_version < '3.13'\n")
            installed = {'PyYAML': '6.0.3', 'typing-extensions': '4.16.0'}
            with patch('importlib.metadata.version', side_effect=installed.__getitem__) as version:
                self.assertEqual(module.locked_packages(root, (3, 12)), installed)
                version.reset_mock()
                self.assertEqual(module.locked_packages(root, (3, 14)), {'PyYAML': '6.0.3'})
                version.assert_called_once_with('PyYAML')

    def test_nonzero_command_keeps_exit_code_and_failure_log(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            result = v.run_command('fails', [sys.executable, '-c', 'print("retained failure");raise SystemExit(7)'], root, dict(os.environ), root / 'failure.log', 10)
            self.assertEqual(result['exit_code'], 7)
            self.assertEqual(result['status'], 'failed')
            self.assertIn('retained failure', (root / 'failure.log').read_text())
            self.assertGreaterEqual(result['duration_seconds'], 0)

    def test_timeout_is_failed_and_has_a_log(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            result = v.run_command('slow', [sys.executable, '-c', 'import time;time.sleep(30)'], root, dict(os.environ), root / 'timeout.log', .1)
            self.assertEqual(result['status'], 'timed_out')
            self.assertEqual(result['exit_code'], 124)
            self.assertIn('timeout', (root / 'timeout.log').read_text().lower())

    def test_missing_executable_is_not_a_success(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            result = v.run_command('missing', [str(root / 'missing')], root, dict(os.environ), root / 'missing.log', 1)
            self.assertEqual(result['status'], 'blocked')
            self.assertEqual(result['exit_code'], 127)

    def test_changed_added_and_removed_sources_are_reported(self):
        v = verifier()
        self.assertEqual(v.changed_files({'a':'old','b':'gone'}, {'a':'new','c':'added'}), ['a', 'b', 'c'])

    def test_snapshot_copies_source_but_not_local_state_or_dependencies(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'
            for name, data in {'commerce/service.py':'VALUE = 1', 'commerce/.local/config.json':'private', 'commerce/qa/result.json':'private', 'commerce/workbench/node_modules/x/index.js':'dependency', 'commerce/ui/tokens.json':'{}'}.items():
                p = root / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(data)
            dest = Path(folder) / 'snapshot'
            manifest = v.copy_sources(root, dest)
            self.assertEqual(set(manifest), {'commerce/service.py', 'commerce/ui/tokens.json'})
            self.assertEqual((dest / 'commerce/service.py').read_text(), 'VALUE = 1')
            self.assertFalse((dest / 'commerce/.local').exists())

    def test_snapshot_rejects_source_symlink(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'; (root / 'commerce').mkdir(parents=True)
            (Path(folder) / 'secret.py').write_text('secret')
            (root / 'commerce/service.py').symlink_to(Path(folder) / 'secret.py')
            with self.assertRaisesRegex(ValueError, 'symlink'):
                v.copy_sources(root, Path(folder) / 'snapshot')

    def test_snapshot_excludes_generated_host_connections_but_keeps_integration_code(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'
            integration = root / 'commerce/integrations'
            integration.mkdir(parents=True)
            for name in ('mcp.json', 'hermes.json', 'codex.toml'):
                (integration / name).write_text('PRIVATE_CONNECTION_SENTINEL')
            (integration / 'adapter.py').write_text('VALUE = 1')
            (integration / 'provider').mkdir()
            (integration / 'provider/mcp.json').write_text('PUBLIC_SCHEMA')
            dest = Path(folder) / 'snapshot'
            manifest = v.copy_sources(root, dest)
            self.assertEqual(set(manifest), {'commerce/integrations/adapter.py', 'commerce/integrations/provider/mcp.json'})
            self.assertNotIn('PRIVATE_CONNECTION_SENTINEL', ''.join(p.read_text() for p in dest.rglob('*') if p.is_file()))

    def test_coordination_log_is_not_a_verified_source_but_other_documents_are(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'; (root / 'commerce/sub').mkdir(parents=True)
            (root / 'commerce/WORK_COORDINATION.md').write_text('session notes')
            (root / 'commerce/README.md').write_text('readme')
            (root / 'commerce/sub/WORK_COORDINATION.md').write_text('a different file with the same name')
            (root / 'commerce/service.py').write_text('VALUE = 1')
            before = v.source_hashes(root)
            self.assertEqual(set(before), {'commerce/README.md', 'commerce/service.py', 'commerce/sub/WORK_COORDINATION.md'})
            # Appending a session note must not void a receipt; changing code or a real document must.
            (root / 'commerce/WORK_COORDINATION.md').write_text('session notes\nanother session wrote here')
            self.assertEqual(v.source_hashes(root), before)
            (root / 'commerce/README.md').write_text('changed')
            self.assertNotEqual(v.source_hashes(root), before)
            dest = Path(folder) / 'snapshot';v.copy_sources(root, dest)
            self.assertFalse((dest / 'commerce/WORK_COORDINATION.md').exists())

    def test_snapshot_includes_service_public_source_registry(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'; (root / 'crawlers').mkdir(parents=True)
            (root / 'crawlers/sources.json').write_text('{"sources":[]}')
            manifest = v.copy_sources(root, Path(folder) / 'snapshot')
            self.assertIn('crawlers/sources.json', manifest)

    def test_skipped_required_unittest_is_not_a_success(self):
        verifier()
        gate = SCRIPT.parent / 'verification/unittest_gate.py'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'test_skips.py').write_text('import unittest\nclass T(unittest.TestCase):\n @unittest.skip("missing critical dependency")\n def test_required(self): pass\n')
            result = subprocess.run([sys.executable, str(gate), '--output', str(root / 'result.json'), 'test_skips'], cwd=root, env={**os.environ, 'PYTHONPATH':str(root)}, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            receipt = json.loads((root / 'result.json').read_text())
            self.assertEqual(receipt['skipped_count'], 1)
            self.assertEqual(receipt['status'], 'failed')

    def test_all_profiles_require_browser_interaction(self):
        v = verifier()
        for profile in ('fast', 'full'):
            with self.subTest(profile=profile):
                self.assertIn('browser-interaction', v.required_gate_ids(profile))

    def test_full_profile_requires_atomic_research_and_actual_stdio_contracts(self):
        v = verifier()
        for name in ('test_workspace_research', 'test_workspace_research_stdio'):
            with self.subTest(module=name):
                self.assertEqual(v.FULL_MODULES.count(name), 1)
                self.assertNotIn(name, v.FAST_MODULES)

    def test_full_profile_requires_decision_checks_and_their_stdio_contract(self):
        v = verifier()
        for name in ('test_decision_checks', 'test_decision_checks_mcp'):
            with self.subTest(module=name):
                self.assertEqual(v.FULL_MODULES.count(name), 1)
                self.assertNotIn(name, v.FAST_MODULES)

    def test_qa_fixtures_travel_with_the_suites_that_read_them(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'
            fixtures = root / 'commerce/qa/fixtures'; fixtures.mkdir(parents=True)
            (fixtures / 'screen.xml').write_text('<x/>')
            (fixtures / 'sample.json').write_text('{}')
            (fixtures / 'notes.md').write_text('# must not travel')
            (fixtures / 'blob.bin').write_bytes(b'\x00')
            (root / 'commerce/qa').mkdir(exist_ok=True)
            (root / 'commerce/qa/test_screen.py').write_text('VALUE = 1')
            (root / 'commerce/qa/other.json').write_text('{}')
            got = {str(p) for p in v.source_paths(root)}
            self.assertIn('commerce/qa/fixtures/screen.xml', got)
            self.assertIn('commerce/qa/fixtures/sample.json', got)
            self.assertIn('commerce/qa/test_screen.py', got)
            self.assertNotIn('commerce/qa/fixtures/notes.md', got)
            self.assertNotIn('commerce/qa/fixtures/blob.bin', got)
            self.assertNotIn('commerce/qa/other.json', got)

    def test_full_profile_covers_the_shared_extension_runtime(self):
        v = verifier()
        suites = ['test_extension_runtime', 'test_extension_runtime_agents', 'test_extension_runtime_cancellation',
                  'test_extension_runtime_deadlines', 'test_extension_runtime_media', 'test_extension_runtime_network',
                  'test_extension_runtime_output_contract', 'test_extension_runtime_schedules',
                  'test_attention', 'test_evidence_capacity', 'test_host_execution',
                  'test_intel_articles', 'test_supply_quotes', 'test_creative_readiness',
                  'test_ozon_selection_preflight', 'test_trial_cost', 'test_artifact_contracts',
                  'test_install_app', 'test_evidence_packs', 'test_manage', 'test_mcp_server',
                  'test_ozon_reader', 'test_react_page']
        for name in suites:
            with self.subTest(module=name):
                self.assertEqual(v.FULL_MODULES.count(name), 1, name + ' must run in the full profile exactly once')
                self.assertNotIn(name, v.FAST_MODULES)
        # Every listed module must exist and be discoverable, or python-unit fails on an import error.
        from pathlib import Path
        qa = Path(v.__file__).resolve().parents[1] / 'commerce/qa'
        for name in v.FULL_MODULES:
            with self.subTest(listed=name): self.assertTrue((qa / (name + '.py')).is_file(), name + ' is listed but missing')

    def test_full_profile_requires_real_ozon_wizard_interaction(self):
        v = verifier()
        self.assertIn('ozon-wizard-browser', v.required_gate_ids('full'))
        self.assertNotIn('ozon-wizard-browser', v.required_gate_ids('fast'))
        names = sorted(v.WIZARD_CHECKS)
        valid = {'checks': names, 'errors': [], 'external': [], 'read_only': True, 'store_writes': 0,
                 'calls': ['commerce_ozon_candidate_pool', 'commerce_ozon_selection_preflight',
                           'commerce_ozon_branch_contribution', 'commerce_ozon_trial_retrospect',
                           'commerce_listing_lineage_audit', 'commerce_ozon_receipt_states']}
        v.validate_wizard_report(valid)
        for changes in ({'checks': names[:-1]}, {'checks': names + ['extra']}, {'errors': ['boom']},
                        {'external': ['https://example.com']}, {'read_only': False}, {'store_writes': 1},
                        {'calls': []}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_wizard_report({**valid, **changes})

    def test_full_profile_requires_synthetic_read_only_live_setup_and_scope_review(self):
        v = verifier()
        self.assertIn('live-setup-browser', v.required_gate_ids('full'))
        self.assertNotIn('live-setup-browser', v.required_gate_ids('fast'))
        names = {
            'secure_private_setup_and_read_only_mcp',
            'complete_baseline_scope_and_secret_handling',
            'feishu_receipt_and_toggle_persistence',
            'private_wizard_responsive_keyboard',
            'scope_review_keyboard_download_and_privacy',
            'request_window_and_review_follow_complete_published_snapshots',
            'workbench_live_snapshot_alerts_and_restock_scope',
            'restock_draft_binding_export_and_recovery',
            'restock_review_basis_changes_preserve_input_and_history',
        }
        valid = {
            'schema': 'live-setup-browser-v1', 'status': 'passed', 'completed': True,
            'synthetic': True, 'sourceStable': True, 'sourceSha256': 'expected',
            'readOnly': True, 'externalExecutionAllowed': False,
            'externalMessagesSent': False, 'platformWrites': False, 'errors': [],
            'external': [], 'checks': [{'name': name, 'passed': True} for name in sorted(names)],
        }
        v.validate_live_setup_report(valid, 'expected')
        for changes in (
            {'checks': valid['checks'][:-1]},
            {'completed': False},
            {'sourceSha256': 'other'},
            {'readOnly': False},
            {'externalExecutionAllowed': True},
            {'externalMessagesSent': True},
            {'platformWrites': True},
            {'external': ['https://example.com']},
            {'errors': ['boom']},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_live_setup_report({**valid, **changes}, 'expected')

    def test_full_profile_requires_version_bound_business_completion_receipt(self):
        v = verifier()
        self.assertIn('business-completion-browser', v.required_gate_ids('full'))
        self.assertNotIn('business-completion-browser', v.required_gate_ids('fast'))
        names = {
            'quotation_save_and_select',
            'immutable_quote_versions',
            'quantity_and_moq_comparison',
            'edited_quantity_withdraws_results',
            'stale_quote_cannot_select',
            'late_reads_keep_dialog_closed_and_focus',
            'readable_comparison_widths',
            'selected_revision_invalidates_gate',
            'delivery_checklist_blocks_incomplete_review',
            'private_delivery_manifest',
            'historical_delivery_archive_matches_browser_and_mcp',
            'listing_request_freezes_delivery_receipt_and_reopens_archive',
            'delivery_recovers_original_receipt_or_retries_exact_request',
            'delivery_host_keeps_unconfirmed_review_in_original_frame',
            'delivery_restores_original_intent_in_fresh_context',
            'draft_cost_requires_handoff_and_new_delivery_review',
            'viewport_1440_390_light_dark',
        }
        valid = {
            'schema': 'business-completion-browser-v1', 'status': 'passed', 'completed': True,
            'sourceStable': True, 'sourceSha256': 'expected', 'readOnly': True,
            'externalExecutionAllowed': False, 'platformWrites': False, 'messagesSent': False,
            'errors': [], 'external': [],
            'checks': [{'name': name, 'passed': True} for name in sorted(names)],
        }
        v.validate_business_completion_report(valid, 'expected')
        for changes in (
            {'checks': valid['checks'][:-1]},
            {'completed': False},
            {'sourceSha256': 'other'},
            {'readOnly': False},
            {'externalExecutionAllowed': True},
            {'platformWrites': True},
            {'messagesSent': True},
            {'external': ['https://example.com']},
            {'errors': ['boom']},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_business_completion_report({**valid, **changes}, 'expected')

    def test_full_profile_requires_update_unknown_and_first_trial_submission_browser_receipts(self):
        v = verifier()
        for name in ('listing-submission-browser', 'listing-submission-unknown-browser', 'listing-submission-first-trial-browser'):
            self.assertIn(name, v.required_gate_ids('full'))
            self.assertNotIn(name, v.required_gate_ids('fast'))
        for mode in ('known', 'unknown', 'first-trial'):
            names = {
                'unknown_result_never_replays_and_requires_fresh_proof' if mode == 'unknown' else 'known_task_receipt_submits_once',
                'truthful_export_and_responsive_review',
                'older_service_hides_submission_controls',
            }
            if mode == 'unknown':
                names.add('owner_resolution_archives_original_capture')
            if mode == 'first-trial':
                names.add('first_trial_preserves_candidate_approvals_and_readback')
            valid = {
                'schema': 'listing-submission-browser-v1', 'mode': mode, 'status': 'Passed',
                'synthetic': True, 'candidate_manifest_sha256': 'expected',
                'platformSubmissionVerified': False, 'realExternalNetworkUsed': False,
                'page_errors': [], 'external_requests': [], 'before': {'tasks': 1},
                'after': {'tasks': 1}, 'qaSubmission': {'writes': 1, 'first_trial': mode == 'first-trial'},
                'checkDetails': [{'name': name, 'passed': True} for name in sorted(names)],
            }
            v.validate_submission_report(valid, 'expected', mode)
            if mode == 'first-trial':
                with self.assertRaises(ValueError):
                    v.validate_submission_report({**valid,'qaSubmission':{'writes':1,'first_trial':False}}, 'expected', mode)
            for changes in (
                {'mode': 'other'}, {'candidate_manifest_sha256': 'other'},
                {'platformSubmissionVerified': True}, {'realExternalNetworkUsed': True},
                {'qaSubmission': {'writes': 2}}, {'before': {'tasks': 0}},
                {'external_requests': ['https://example.com']}, {'page_errors': ['boom']},
                {'checkDetails': valid['checkDetails'][:-1]},
            ):
                with self.subTest(mode=mode, changes=changes), self.assertRaises(ValueError):
                    v.validate_submission_report({**valid, **changes}, 'expected', mode)

    def test_full_profile_requires_unified_acceptance_index_with_external_gap(self):
        v = verifier()
        self.assertIn('acceptance-index-browser', v.required_gate_ids('full'))
        self.assertNotIn('acceptance-index-browser', v.required_gate_ids('fast'))
        self.assertEqual(v.FULL_MODULES.count('test_acceptance_index'), 1)
        names = {
            'read_only_http_and_mcp_contract',
            'all_42_requirements_and_evidence_lanes_render',
            'source_drift_marks_historical_receipt_and_evidence_links',
            'external_handoff_is_template_not_acceptance',
            'external_evidence_is_version_bound_and_not_independent_certification',
            'ozon_snapshot_change_retires_signoff_and_keeps_history',
            'completed_handoff_previews_and_imports_atomically',
            'group_filter_counts_match_contract',
            'requirement_detail_exposes_local_and_external_boundaries',
            'responsive_stacked_table_and_dark_theme',
        }
        valid = {
            'schema': 'acceptance-index-browser-v1',
            'status': 'Passed',
            'completed': True,
            'synthetic': True,
            'indexReadOnly': True,
            'localEvidenceWriteOnly': True,
            'externalExecutionAllowed': False,
            'requirementsTotal': 42,
            'localEvidenceLinked': 42,
            'externalSignoffRecorded': 0,
            'syntheticExternalSignoffRecorded': 1,
            'syntheticExternalSignoffAfterBatch': 2,
            'syntheticBatchImportCount': 1,
            'syntheticExternalRecordId': 'ace_' + 'a' * 32,
            'receiptSynthetic': True,
            'sourceSha256': 'expected',
            'groupCounts': {
                'business': 12,
                'automation': 8,
                'interface': 8,
                'capabilities': 8,
                'operations': 6,
            },
            'checks': [
                {'name': name, 'passed': True}
                for name in sorted(names)
            ],
            'page_errors': [],
            'external_requests': [],
        }
        v.validate_acceptance_index_report(valid, 'expected')
        for changes in (
            {'status': 'Failed'},
            {'synthetic': False},
            {'indexReadOnly': False},
            {'localEvidenceWriteOnly': False},
            {'externalExecutionAllowed': True},
            {'requirementsTotal': 41},
            {'localEvidenceLinked': 41},
            {'externalSignoffRecorded': 1},
            {'syntheticExternalSignoffAfterBatch': 1},
            {'syntheticBatchImportCount': 2},
            {'sourceSha256': 'other'},
            {'groupCounts': {**valid['groupCounts'], 'business': 11}},
            {'checks': valid['checks'][:-1]},
            {'page_errors': ['boom']},
            {'external_requests': ['https://example.com']},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_acceptance_index_report({**valid, **changes}, 'expected')

    def test_full_profile_requires_real_operating_loop_interaction(self):
        v = verifier()
        self.assertIn('operating-loop-browser', v.required_gate_ids('full'))
        self.assertNotIn('operating-loop-browser', v.required_gate_ids('fast'))
        self.assertEqual(v.FULL_MODULES.count('test_operating_loop'), 1)
        names = ['saved_grant_is_disabled_and_idle', 'daily_parallel_and_expiry_fields_persist',
                 'stage_owner_proposal_waits_for_decision',
                 'approval_resumes_original_handoff_once', 'unchanged_evidence_stays_idle', 'disable_keeps_history',
                 'viewport_1440_light', 'viewport_390_dark', 'synthetic_does_not_leak_into_live',
                 'run_health_reads_real_checks_and_backup_setting_persists',
                 'consecutive_failures_halt_and_require_review', 'expired_grant_stops_new_dispatch']
        valid = {'completed': True, 'sourceStable': True, 'errors': [], 'external': [],
                 'sourceSha256': 'expected', 'checks': [{'name': name, 'passed': True} for name in names]}
        v.validate_loop_report(valid, 'expected')
        for changes in ({'checks': valid['checks'][1:]}, {'completed': False}, {'sourceSha256': 'other'},
                        {'external': ['https://example.com']}, {'fatal': 'x'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_loop_report({**valid, **changes}, 'expected')

    def test_full_profile_requires_team_access_browser_with_remote_disabled(self):
        v = verifier()
        self.assertIn('team-access-browser', v.required_gate_ids('full'))
        self.assertNotIn('team-access-browser', v.required_gate_ids('fast'))
        valid = {'completed': True, 'errors': [], 'external': [], 'remote_access_enabled': False,
                 'checks': ['page', 'member', 'grant', 'policy', 'revoke', 'audit', 'responsive'],
                 'calls': ['commerce_team_member_save', 'commerce_team_member_enable',
                           'commerce_team_grant_save', 'commerce_team_grant_enable',
                           'commerce_team_access_check', 'commerce_team_member_revoke']}
        v.validate_team_access_report(valid)
        for changes in ({'completed': False}, {'errors': ['render']}, {'external': ['https://example.com']},
                        {'remote_access_enabled': True}, {'checks': []}, {'calls': []}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_team_access_report({**valid, **changes})

    def test_full_profile_requires_mobile_pwa_with_minimal_scope(self):
        v = verifier()
        self.assertIn('mobile-pwa-browser', v.required_gate_ids('full'))
        self.assertNotIn('mobile-pwa-browser', v.required_gate_ids('fast'))
        valid = {
            'completed': True,
            'errors': [],
            'external': [],
            'remote_access_enabled': False,
            'business_data_exposed': True,
            'unrestricted_business_data_exposed': False,
            'object_payload_exposed': False,
            'actions_enabled': False,
            'checks': ['owner', 'pairing', 'device', 'offline', 'revoke'],
        }
        v.validate_mobile_pwa_report(valid)
        for changes in (
            {'completed': False},
            {'errors': ['render']},
            {'external': ['https://example.com']},
            {'remote_access_enabled': True},
            {'business_data_exposed': False},
            {'unrestricted_business_data_exposed': True},
            {'object_payload_exposed': True},
            {'actions_enabled': True},
            {'checks': []},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_mobile_pwa_report({**valid, **changes})

    def test_full_profile_requires_model_evaluation_review_interaction(self):
        v = verifier()
        self.assertIn('model-evaluation-browser', v.required_gate_ids('full'))
        self.assertNotIn('model-evaluation-browser', v.required_gate_ids('fast'))
        names = [
            'evaluation_list_and_pending_case_rendered',
            'evaluation_created_from_selected_terminal_run',
            'matching_terminal_run_listed_without_content_export',
            'explicit_run_evidence_read',
            'explicit_domain_and_human_review_recorded',
            'review_survives_reload',
            'viewport_1440_light',
            'viewport_390_dark',
            'narrow_controls_meet_44px',
        ]
        valid = {
            'completed': True,
            'sourceStable': True,
            'errors': [],
            'external': [],
            'sourceSha256': 'expected',
            'externalExecutionAllowed': False,
            'checks': [{'name': name, 'passed': True} for name in names],
        }
        v.validate_model_evaluation_report(valid, 'expected')
        for changes in (
            {'completed': False},
            {'sourceStable': False},
            {'sourceSha256': 'other'},
            {'errors': ['render']},
            {'external': ['https://example.com']},
            {'externalExecutionAllowed': True},
            {'checks': valid['checks'][:-1]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_model_evaluation_report({**valid, **changes}, 'expected')

    def test_full_profile_requires_local_fulfillment_evidence_interaction(self):
        v = verifier()
        self.assertIn('fulfillment-browser', v.required_gate_ids('full'))
        self.assertNotIn('fulfillment-browser', v.required_gate_ids('fast'))
        names = [
            'shipment_check_and_ledger_rendered',
            'local_record_saved_with_confirmation',
            'record_loaded_exact_revision',
            'delivery_milestone_saved_as_revision',
            'record_survives_reload',
            'original_exception_revision_read_only_after_delivery',
            'same_shipment_stays_separate_between_current_and_synthetic',
            'viewport_1440_light',
            'viewport_390_dark',
            'narrow_controls_meet_44px',
            'order_row_creates_explicit_stock_and_purchase_branches',
            'order_fulfillment_dialog_initial_focus',
            'order_fulfillment_plan_survives_reload',
            'exact_split_package_links_survive_with_original_receipt',
            'order_fulfillment_plan_narrow_dark_and_44px',
            'no_carrier_or_marketplace_write',
        ]
        valid = {
            'completed': True,
            'sourceStable': True,
            'errors': [],
            'external': [],
            'sourceSha256': 'expected',
            'externalExecutionAllowed': False,
            'checks': [{'name': name, 'passed': True} for name in names],
        }
        v.validate_fulfillment_report(valid, 'expected')
        for changes in (
            {'completed': False},
            {'sourceStable': False},
            {'sourceSha256': 'other'},
            {'errors': ['render']},
            {'external': ['https://example.com']},
            {'externalExecutionAllowed': True},
            {'checks': valid['checks'][:-1]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_fulfillment_report({**valid, **changes}, 'expected')

    def test_full_profile_requires_real_operating_control_interaction(self):
        v = verifier()
        self.assertIn('operating-control-browser', v.required_gate_ids('full'))
        self.assertNotIn('operating-control-browser', v.required_gate_ids('fast'))
        names = ['scope_and_budget', 'original_task_write_and_readback', 'refresh_preserves_original_task',
                 'viewport_1440_light', 'viewport_390_dark', 'synthetic_does_not_leak_into_live',
                 'ozon_account_save_and_switch', 'ozon_accounts_credentials_hidden', 'multi_platform_bind_and_readback']
        valid = {'completed': True, 'sourceStable': True, 'errors': [], 'external': [],
                 'sourceSha256': 'expected', 'checks': [{'name': name, 'passed': True} for name in names]}
        v.validate_control_report(valid, 'expected')
        for changes in ({'checks': []}, {'completed': False}, {'sourceSha256': 'other'},
                        {'errors': ['render error']}, {'fatal': 'failed'}, {'checks': [{'name': names[0], 'passed': False}]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_control_report({**valid, **changes}, 'expected')

    def test_catalog_browser_rejects_preparation_only_and_changed_or_unexpected_execution(self):
        v = verifier()
        expected = {key: 'sha' for key in ('commerce/web/workbench.bundle.js',
            'commerce/web/product-workspace.bundle.js', 'commerce/web/catalog-ui.js',
            'commerce/web/catalog-presentation.js', 'commerce/web/media-library-ui.js')}
        report = dict(status='passed', phase='browser', ui_verified=True, synthetic_fixture=True,
                      errors=[], external=[], unexpectedWrites=[], checks=['catalog', 'library', 'download', 'scope'],
                      startHashes=expected, endHashes=expected)
        v.validate_catalog_report(report, expected)
        for changes in ({'phase': 'fixture_prepare'}, {'ui_verified': False}, {'errors': ['CSP']},
                        {'unexpectedWrites': ['publish']}, {'checks': []}, {'endHashes': {}},
                        {'startHashes': {**expected, 'extra': 'sha'}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_catalog_report({**report, **changes}, expected)
        with self.assertRaises(ValueError):
            v.validate_catalog_report(report, {**expected, 'commerce/web/catalog-ui.js': 'changed'})

    def test_full_profile_requires_completed_candidate_bound_research_form_interactions(self):
        v = verifier()
        self.assertIn('product-research-browser', v.required_gate_ids('full'))
        self.assertNotIn('product-research-browser', v.required_gate_ids('fast'))
        expected = {name: 'a' * 64 for name in ('commerce/web/workbench.sources.json',
            'commerce/web/workbench.bundle.js', 'commerce/web/workbench.html',
            'commerce/web/product-workspace.bundle.js', 'commerce/web/product-research-editor.js')}
        names = ['same_page_edit_save_readback', 'refresh_preserves_saved_revision',
                 'changed_source_head_rejects_and_preserves_input', 'sparse_hold_record_opens',
                 'issue_link_focus_visible', 'inflight_mode_switch_keeps_original_editor',
                 'unknown_mode_switch_and_same_request_recovery', 'ordinary_dirty_can_be_discarded']
        report = dict(schema='product-research-browser-v1', status='passed', completed=True,
                      syntheticFixture=True, sourceStable=True, errors=[], external=[],
                      checks=[{'name': name, 'passed': True} for name in names],
                      startHashes=expected, endHashes=expected)
        v.validate_research_report(report, expected)
        for changes in ({'completed': False}, {'sourceStable': False}, {'syntheticFixture': False},
                        {'checks': []}, {'checks': report['checks'][:-1]},
                        {'checks': [{'name': name, 'passed': False} for name in names]},
                        {'checks': ['saved']}, {'errors': ['render error']}, {'external': ['unexpected']},
                        {'fatal': 'save failed'}, {'endHashes': {}}, {'startHashes': {}},
                        {'schema': 'preparation-only'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_research_report({**report, **changes}, expected)
        with self.assertRaises(ValueError):
            v.validate_research_report(report, {**expected, 'commerce/web/product-research-editor.js': 'b' * 64})

    def test_python3_on_child_path_preserves_selected_venv(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(root / 'venv')], check=True, capture_output=True)
            env = v.isolated_environment(root, root, str(root / 'venv/bin/python'), 'node', '', '')
            env.pop('NODE_OPTIONS')
            result = subprocess.run(['python3', '-c', 'import sys;print(sys.prefix)'], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(Path(result.stdout.strip()).resolve(), (root / 'venv').resolve())

    def test_child_environment_discards_provider_secrets_and_shared_state(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'OPENAI_API_KEY':'synthetic-private-sentinel', 'COMMERCE_STATE':'/synthetic/shared', 'HTTPS_PROXY':'https://synthetic.invalid', 'QA_INTEL_ONLY':'1'}):
            root = Path(folder)
            env = v.isolated_environment(root, root, sys.executable, 'node', '', '')
            for name in ('OPENAI_API_KEY', 'HTTPS_PROXY', 'QA_INTEL_ONLY'):
                self.assertNotIn(name, env)
            self.assertEqual(env['COMMERCE_STATE'], str(root / 'state'))

    def test_incomplete_or_wrong_candidate_browser_receipt_is_rejected(self):
        v = verifier()
        valid = {'completed':True,'sourceStable':True,'errors':[],'external':[], 'checks':[{'kind':'actual-interaction'}],
                 'requirements':[{'name':'interaction', 'passed':True}], 'startHashes':{'commerce/web/workbench.sources.json':'expected'}}
        v.validate_browser_report(valid, 'expected')
        for changes in ({'completed':False}, {'errors':['render error']}, {'external':['unexpected']}, {'checks':[]}, {'requirements':[{'passed':False}]}, {'startHashes':{}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                v.validate_browser_report({**valid, **changes}, 'expected')

    def test_skipped_node_tests_are_not_success(self):
        v = verifier()
        valid = 'ℹ tests 3\nℹ pass 3\nℹ fail 0\nℹ cancelled 0\nℹ skipped 0\nℹ todo 0\n'
        self.assertEqual(v.node_test_summary(valid)['tests'], 3)
        for output in ('', valid.replace('skipped 0','skipped 1'), valid.replace('tests 3','tests 0')):
            with self.subTest(output=output), self.assertRaises(ValueError):
                v.node_test_summary(output)

    def test_python_guard_denies_external_and_unregistered_local_connections(self):
        verifier()
        guard = SCRIPT.parent / 'verification'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = {**os.environ, 'PYTHONPATH':str(guard), 'VERIFY_PORTS_FILE':str(root / 'ports'), 'VERIFY_DENIALS_FILE':str(root / 'denials')}
            code = 'import socket\nfor address in [("203.0.113.1",443),("127.0.0.1",1)]:\n try: socket.socket().connect(address)\n except PermissionError: pass\n else: raise AssertionError("connection escaped guard")\n'
            result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len((root / 'denials').read_text().splitlines()), 2)

    def test_python_guard_allows_own_fixture_loopback(self):
        verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = {**os.environ, 'PYTHONPATH':str(SCRIPT.parent / 'verification'), 'VERIFY_PORTS_FILE':str(root / 'ports'), 'VERIFY_DENIALS_FILE':str(root / 'denials')}
            code = 'import socket\ns=socket.socket();s.bind(("127.0.0.1",0));s.listen(1)\nc=socket.create_connection(s.getsockname());peer,_=s.accept();peer.sendall(b"fixture");assert c.recv(7)==b"fixture"\n'
            result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((root / 'denials').exists())

    def test_node_guard_denies_external_and_unregistered_local_connections(self):
        verifier()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = {**os.environ, 'NODE_OPTIONS':'--require=' + str(SCRIPT.parent / 'verification/network_guard.cjs'), 'VERIFY_PORTS_FILE':str(root / 'ports'), 'VERIFY_DENIALS_FILE':str(root / 'denials')}
            code = 'const net=require("node:net");for(const host of ["203.0.113.1","127.0.0.1"]){let denied=false;try{net.connect(1,host)}catch(e){denied=e.message==="verification_network_denied"}if(!denied)process.exit(1)}'
            result = subprocess.run(['node', '-e', code], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len((root / 'denials').read_text().splitlines()), 2)

    def test_isolated_environment_supports_short_external_tmpdir_for_linux_sockets(self):
        v = verifier()
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory(prefix='plv-') as short_tmp:
            root = Path(folder)
            env = v.isolated_environment(root, root, sys.executable, 'node', '', '', temp=Path(short_tmp))
            self.assertEqual(env['TMPDIR'], str(Path(short_tmp)) + os.sep)


if __name__ == '__main__':
    unittest.main()
